"""Deploy tested website/API images, with stopped writers and a checked migration task."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile
import urllib.request

from check_site import check_site
from knowledge_runtime import RUNTIME_DEFAULTS


class DeployError(RuntimeError):
    pass


class AwsCli:
    def __init__(self, region):
        self.region = region

    def __call__(self, *arguments, document=None):
        command = ['aws', '--region', self.region, '--no-cli-pager', '--output', 'json', *arguments]
        with tempfile.TemporaryDirectory(prefix='ai-deployment-') as directory:
            if document is not None:
                request = Path(directory) / 'request.json'
                request.write_text(json.dumps(document), encoding='utf-8')
                command += ['--cli-input-json', 'file://' + str(request)]
            result = subprocess.run(command, capture_output=True, text=True, timeout=1200)
        if result.returncode:
            # CLI documents contain secret ARNs only, never plaintext runtime secrets.
            raise DeployError(f"AWS {' '.join(arguments[:2])} failed: {result.stderr.strip()}")
        return json.loads(result.stdout) if result.stdout.strip() else {}


def task_definition(outputs, region, image, web_image):
    if any('@sha256:' not in value for value in (image, web_image)):
        raise DeployError('Deploy immutable ECR image digests for both containers, not mutable tags.')
    environment = {
        'ENVIRONMENT': outputs['AppEnvironment'], 'EVIDENCE_DIR': '/evidence',
        'ALLOWED_HOSTS': outputs['AllowedHosts'], 'CORS_ORIGINS': outputs['CorsOrigins'],
        'RELEASE_APPROVED': outputs['ReleaseApproved'], 'MODEL_LICENSE_APPROVED': outputs['ModelLicenseApproved'],
        'AUTO_TERMINATE': 'false',
        'ENABLE_PHONE_DETECTION': 'true', 'YOLO_MODEL': '/service/yolo26n.pt',
        'YOLO_SHA256': (Path(__file__).resolve().parents[2] / 'backend/models.sha256').read_text().split()[0],
        'LOG_LEVEL': 'WARNING', 'INFERENCE_CONCURRENCY': '2',
    }
    secrets = [
        {'name': name, 'valueFrom': outputs['RuntimeSecret'] + ':' + name + '::'}
        for name in ('PROCTOR_API_KEY', 'DATA_ENCRYPTION_KEYS', 'OPENAI_API_KEY', 'VLM_ENABLED')
    ] + [
        {'name': 'EXAM_GENERATION_ENABLED', 'valueFrom': outputs['RuntimeSecret'] + ':EXAM_GENERATION_ENABLED::'},
    ] + [
        {'name': name, 'valueFrom': outputs['RuntimeSecret'] + ':' + name + '::'}
        for name in RUNTIME_DEFAULTS
    ] + [
        {'name': name, 'valueFrom': outputs['ConnectionsSecret'] + ':' + name + '::'}
        for name in ('DATABASE_URL', 'REDIS_URL')
    ]
    return {
        'family': outputs['ProjectName'], 'networkMode': 'awsvpc', 'requiresCompatibilities': ['FARGATE'],
        'cpu': '2048', 'memory': '4096', 'executionRoleArn': outputs['ExecutionRole'], 'taskRoleArn': outputs['TaskRole'],
        'runtimePlatform': {'cpuArchitecture': 'X86_64', 'operatingSystemFamily': 'LINUX'},
        'containerDefinitions': [{
            'name': 'ai-service', 'image': image, 'essential': True, 'user': '10001:10001',
            'readonlyRootFilesystem': True, 'linuxParameters': {'capabilities': {'drop': ['ALL']}},
            'portMappings': [{'containerPort': 8000, 'protocol': 'tcp'}],
            'environment': [{'name': name, 'value': value} for name, value in environment.items()],
            'secrets': secrets,
            'mountPoints': [{'sourceVolume': 'evidence', 'containerPath': '/evidence', 'readOnly': False},
                            {'sourceVolume': 'scratch', 'containerPath': '/tmp', 'readOnly': False}],
            'logConfiguration': {'logDriver': 'awslogs', 'options': {
                'awslogs-group': outputs['LogGroup'], 'awslogs-region': region, 'awslogs-stream-prefix': 'ai'}},
            'healthCheck': {'command': ['CMD-SHELL', 'python -c "import urllib.request; urllib.request.urlopen(\'http://127.0.0.1:8000/health/ready\', timeout=3)"'],
                            'interval': 30, 'timeout': 5, 'retries': 3, 'startPeriod': 120},
        }, {
            'name': 'website', 'image': web_image, 'essential': True,
            'portMappings': [{'containerPort': 80, 'protocol': 'tcp'}],
            'environment': [{'name': 'BACKEND_UPSTREAM', 'value': '127.0.0.1:8000'}],
            'logConfiguration': {'logDriver': 'awslogs', 'options': {
                'awslogs-group': outputs['LogGroup'], 'awslogs-region': region, 'awslogs-stream-prefix': 'web'}},
            'healthCheck': {'command': ['CMD-SHELL', 'wget -q -O /dev/null http://127.0.0.1/index.html || exit 1'],
                            'interval': 30, 'timeout': 5, 'retries': 3, 'startPeriod': 30},
        }],
        'volumes': [{'name': 'evidence', 'efsVolumeConfiguration': {
            'fileSystemId': outputs['EvidenceFileSystem'], 'transitEncryption': 'ENABLED',
            'authorizationConfig': {'accessPointId': outputs['EvidenceAccessPoint'], 'iam': 'ENABLED'}}}, {'name': 'scratch'}],
    }


def deploy(aws, outputs, region, image, web_image):
    if outputs['AppEnvironment'] == 'production' and (
        outputs['ReleaseApproved'] != 'true' or outputs['ModelLicenseApproved'] != 'true'
    ):
        raise DeployError('Production release/model approvals are missing. Existing service was not changed.')
    cluster = outputs['Cluster']
    service = outputs['ProjectName']
    network = {'awsvpcConfiguration': {'subnets': outputs['Subnets'].split(','),
        'securityGroups': [outputs['SecurityGroup']], 'assignPublicIp': 'DISABLED'}}
    load_balancers = [
        {'targetGroupArn': outputs['TargetGroup'], 'containerName': 'ai-service', 'containerPort': 8000},
        {'targetGroupArn': outputs['WebTargetGroup'], 'containerName': 'website', 'containerPort': 80},
    ]
    registered = aws('ecs', 'register-task-definition', document=task_definition(outputs, region, image, web_image))
    definition = registered['taskDefinition']['taskDefinitionArn']
    described = aws('ecs', 'describe-services', '--cluster', cluster, '--services', service)
    if any(f.get('reason') != 'MISSING' for f in described.get('failures', [])):
        raise DeployError('Could not inspect the existing ECS service.')
    previous = next((s for s in described.get('services', []) if s['status'] == 'ACTIVE'), None)
    desired = previous['desiredCount'] if previous else 1
    migration_task = None
    service_created = False
    try:
        if previous:
            print('Stopping AI writers before the migration; this deployment has a maintenance interval.')
            aws('ecs', 'update-service', document={'cluster': cluster, 'service': service, 'desiredCount': 0})
            aws('ecs', 'wait', 'services-stable', '--cluster', cluster, '--services', service)
        migration = aws('ecs', 'run-task', document={
            'cluster': cluster, 'taskDefinition': definition, 'launchType': 'FARGATE', 'platformVersion': '1.4.0',
            'count': 1, 'networkConfiguration': network,
            'overrides': {'containerOverrides': [{'name': 'ai-service', 'command': ['python', '-m', 'alembic', 'upgrade', 'head']}]},
        })
        if migration.get('failures') or len(migration.get('tasks', [])) != 1:
            raise DeployError('Migration task could not start; no new service revision was deployed.')
        migration_task = migration['tasks'][0]['taskArn']
        aws('ecs', 'wait', 'tasks-stopped', '--cluster', cluster, '--tasks', migration_task)
        stopped = aws('ecs', 'describe-tasks', '--cluster', cluster, '--tasks', migration_task)
        containers = stopped.get('tasks', [{}])[0].get('containers', [])
        app = next((c for c in containers if c.get('name') == 'ai-service'), {})
        if app.get('exitCode') != 0:
            raise DeployError('Database migration failed. Inspect the private CloudWatch log; no database downgrade was attempted.')
        migration_task = None
        deployment_config = {'minimumHealthyPercent': 100, 'maximumPercent': 200,
                             'deploymentCircuitBreaker': {'enable': True, 'rollback': True}}
        if previous:
            aws('ecs', 'update-service', document={
                'cluster': cluster, 'service': service, 'taskDefinition': definition,
                'desiredCount': desired, 'deploymentConfiguration': deployment_config,
                'loadBalancers': load_balancers,
            })
        else:
            aws('ecs', 'create-service', document={
                'cluster': cluster, 'serviceName': service, 'taskDefinition': definition, 'desiredCount': desired,
                'launchType': 'FARGATE', 'platformVersion': '1.4.0', 'networkConfiguration': network,
                'loadBalancers': load_balancers,
                'healthCheckGracePeriodSeconds': 180, 'deploymentConfiguration': deployment_config,
            })
            service_created = True
        aws('ecs', 'wait', 'services-stable', '--cluster', cluster, '--services', service)
        current = aws('ecs', 'describe-services', '--cluster', cluster, '--services', service)['services'][0]
        if current['taskDefinition'] != definition or current['runningCount'] != desired:
            raise DeployError('ECS did not converge to the tested image revision; a circuit-breaker rollback may have occurred.')
        return definition
    except Exception:
        if previous:
            print('Requesting the previous task revision/count. Database schema is not automatically rolled back.')
            aws('ecs', 'update-service', document={
                'cluster': cluster, 'service': service, 'taskDefinition': previous['taskDefinition'], 'desiredCount': desired,
                'loadBalancers': previous.get('loadBalancers', [])})
        elif service_created:
            aws('ecs', 'update-service', document={'cluster': cluster, 'service': service, 'desiredCount': 0})
        raise
    finally:
        if migration_task:
            aws('ecs', 'stop-task', '--cluster', cluster, '--task', migration_task, '--reason', 'Deployment migration did not complete successfully')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stack', required=True)
    parser.add_argument('--region', required=True)
    parser.add_argument('--image', required=True)
    parser.add_argument('--web-image', required=True)
    args = parser.parse_args()
    aws = AwsCli(args.region)
    stack = aws('cloudformation', 'describe-stacks', '--stack-name', args.stack)['Stacks'][0]
    if stack['StackStatus'] not in ('CREATE_COMPLETE', 'UPDATE_COMPLETE', 'UPDATE_ROLLBACK_COMPLETE'):
        raise DeployError('Infrastructure stack is not ready for deployment.')
    outputs = {item['OutputKey']: item['OutputValue'] for item in stack['Outputs']}
    revision = deploy(aws, outputs, args.region, args.image, args.web_image)
    if outputs['AppEnvironment'] == 'development':
        print('Deployed engineering staging: use synthetic/approved test data only; production readiness is not certified.')
    with urllib.request.urlopen(outputs['ApiUrl'] + '/health/ready', timeout=30) as response:
        if response.status != 200:
            raise DeployError('External HTTPS readiness check failed.')
    check_site(outputs['WebsiteUrl'])
    print('Website and API ready:', outputs['WebsiteUrl'], '\nTask revision:', revision)


if __name__ == '__main__':
    try:
        main()
    except (DeployError, subprocess.TimeoutExpired) as error:
        raise SystemExit(str(error)) from None
