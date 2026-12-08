"""Exercise rollout ordering and failure paths without AWS credentials."""
import importlib.util
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
spec = importlib.util.spec_from_file_location('deploy_service', Path(__file__).resolve().parents[1] / 'deploy_service.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)

OUTPUTS = {
    'AppEnvironment': 'development', 'ReleaseApproved': 'false', 'ModelLicenseApproved': 'false',
    'Cluster': 'ai-test', 'ProjectName': 'ai-test', 'Subnets': 'subnet-a,subnet-b',
    'SecurityGroup': 'sg-test', 'TargetGroup': 'target-test', 'WebTargetGroup': 'web-target-test', 'ExecutionRole': 'execution-role', 'TaskRole': 'task-role',
    'RuntimeSecret': 'arn:aws:secretsmanager:eu-north-1:123456789012:secret:runtime',
    'ConnectionsSecret': 'arn:aws:secretsmanager:eu-north-1:123456789012:secret:connections',
    'EvidenceFileSystem': 'fs-test', 'EvidenceAccessPoint': 'fsap-test', 'LogGroup': '/ecs/ai-test',
    'AllowedHosts': 'example.cloudfront.net,127.0.0.1', 'CorsOrigins': 'https://example.cloudfront.net',
}
IMAGE = '123456789012.dkr.ecr.eu-north-1.amazonaws.com/ai-test@sha256:' + 'a' * 64
WEB_IMAGE = '123456789012.dkr.ecr.eu-north-1.amazonaws.com/ai-test@sha256:' + 'b' * 64
OLD_LOAD_BALANCERS = [{'targetGroupArn': 'target-test', 'containerName': 'ai-service', 'containerPort': 8000}]


class FakeAws:
    def __init__(self, existing=False, migration_exit=0, rolled_back=False):
        self.calls = []
        self.existing, self.migration_exit, self.rolled_back = existing, migration_exit, rolled_back
        self.descriptions = 0

    def __call__(self, *args, document=None):
        self.calls.append((args, document))
        operation = args[:2]
        if operation == ('ecs', 'register-task-definition'):
            return {'taskDefinition': {'taskDefinitionArn': 'new-task:2'}}
        if operation == ('ecs', 'describe-services'):
            self.descriptions += 1
            if self.descriptions == 1:
                return {'services': [{'status': 'ACTIVE', 'taskDefinition': 'old-task:1', 'desiredCount': 2,
                                      'loadBalancers': OLD_LOAD_BALANCERS}]} if self.existing else {'services': [], 'failures': [{'reason': 'MISSING'}]}
            return {'services': [{'status': 'ACTIVE', 'taskDefinition': 'old-task:1' if self.rolled_back else 'new-task:2', 'runningCount': 2 if self.existing else 1}]}
        if operation == ('ecs', 'run-task'):
            return {'tasks': [{'taskArn': 'migration-task'}]}
        if operation == ('ecs', 'describe-tasks'):
            return {'tasks': [{'containers': [{'name': 'ai-service', 'exitCode': self.migration_exit}]}]}
        return {}


class DeploymentTests(unittest.TestCase):
    def test_first_service_starts_only_after_successful_migration(self):
        aws = FakeAws()
        self.assertEqual(module.deploy(aws, OUTPUTS, 'eu-north-1', IMAGE, WEB_IMAGE), 'new-task:2')
        operations = [args[:2] for args, _ in aws.calls]
        self.assertLess(operations.index(('ecs', 'describe-tasks')), operations.index(('ecs', 'create-service')))
        create = next(doc for args, doc in aws.calls if args[:2] == ('ecs', 'create-service'))
        self.assertEqual(create['networkConfiguration']['awsvpcConfiguration']['assignPublicIp'], 'DISABLED')
        self.assertTrue(create['deploymentConfiguration']['deploymentCircuitBreaker']['rollback'])
        self.assertEqual({entry['containerName'] for entry in create['loadBalancers']}, {'ai-service', 'website'})

    def test_failed_migration_does_not_create_a_service(self):
        aws = FakeAws(migration_exit=1)
        with self.assertRaises(module.DeployError):
            module.deploy(aws, OUTPUTS, 'eu-north-1', IMAGE, WEB_IMAGE)
        self.assertFalse(any(args[:2] == ('ecs', 'create-service') for args, _ in aws.calls))

    def test_failed_migration_restores_previous_count_and_revision(self):
        aws = FakeAws(existing=True, migration_exit=1)
        with self.assertRaises(module.DeployError):
            module.deploy(aws, OUTPUTS, 'eu-north-1', IMAGE, WEB_IMAGE)
        updates = [doc for args, doc in aws.calls if args[:2] == ('ecs', 'update-service')]
        self.assertEqual(updates[0]['desiredCount'], 0)
        self.assertEqual(updates[-1]['desiredCount'], 2)
        self.assertEqual(updates[-1]['taskDefinition'], 'old-task:1')
        self.assertEqual(updates[-1]['loadBalancers'], OLD_LOAD_BALANCERS)
        operations = [args[:2] for args, _ in aws.calls]
        self.assertLess(operations.index(('ecs', 'update-service')), operations.index(('ecs', 'run-task')))

    def test_circuit_breaker_rollback_is_reported_as_failure(self):
        with self.assertRaisesRegex(module.DeployError, 'did not converge'):
            module.deploy(FakeAws(existing=True, rolled_back=True), OUTPUTS, 'eu-north-1', IMAGE, WEB_IMAGE)

    def test_production_gate_checks_happen_before_any_aws_mutation(self):
        aws = FakeAws()
        with self.assertRaises(module.DeployError):
            module.deploy(aws, {**OUTPUTS, 'AppEnvironment': 'production'}, 'eu-north-1', IMAGE, WEB_IMAGE)
        self.assertEqual(aws.calls, [])

    def test_task_uses_secret_references_and_shared_encrypted_evidence(self):
        definition = module.task_definition(OUTPUTS, 'eu-north-1', IMAGE, WEB_IMAGE)
        container = definition['containerDefinitions'][0]
        env = {entry['name']: entry['value'] for entry in container['environment']}
        self.assertNotIn('PROCTOR_API_KEY', env)
        self.assertNotIn('OPENAI_API_KEY', env)
        self.assertNotIn('DATABASE_URL', env)
        private_names = {entry['name'] for entry in container['secrets']}
        self.assertIn('QDRANT_API_KEY', private_names)
        self.assertIn('RAG_EMBEDDING_API_KEY', private_names)
        self.assertTrue(set(module.RUNTIME_DEFAULTS).issubset(private_names))
        self.assertFalse(set(module.RUNTIME_DEFAULTS).intersection(env))
        self.assertEqual(definition['volumes'][0]['efsVolumeConfiguration']['transitEncryption'], 'ENABLED')
        self.assertEqual(container['user'], '10001:10001')
        self.assertTrue(any(entry['name'] == 'EXAM_GENERATION_ENABLED' for entry in container['secrets']))
        website = definition['containerDefinitions'][1]
        self.assertEqual(website['image'], WEB_IMAGE)
        self.assertNotIn('secrets', website)
        self.assertNotIn('mountPoints', website)
        self.assertEqual(website['environment'], [{'name': 'BACKEND_UPSTREAM', 'value': '127.0.0.1:8000'}])
        with self.assertRaises(module.DeployError):
            module.task_definition(OUTPUTS, 'eu-north-1', 'repo:latest', WEB_IMAGE)
        with self.assertRaises(module.DeployError):
            module.task_definition(OUTPUTS, 'eu-north-1', IMAGE, 'repo:latest')

    def test_existing_service_attaches_both_target_groups(self):
        aws = FakeAws(existing=True)
        module.deploy(aws, OUTPUTS, 'eu-north-1', IMAGE, WEB_IMAGE)
        updates = [doc for args, doc in aws.calls if args[:2] == ('ecs', 'update-service')]
        rollout = updates[-1]
        self.assertEqual(rollout['taskDefinition'], 'new-task:2')
        self.assertEqual({entry['containerName'] for entry in rollout['loadBalancers']}, {'ai-service', 'website'})
