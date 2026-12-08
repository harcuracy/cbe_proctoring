param(
    [string]$Region = 'us-east-1',
    [ValidatePattern('^[a-z][a-z0-9-]{2,25}$')][string]$ProjectName = 'ai-proctor-staging',
    [ValidatePattern('^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$')][string]$GitHubRepository = 'harcuracy/cbe_proctoring',
    [ValidatePattern('^$|^repo:[A-Za-z0-9_.-]+@[0-9]+/[A-Za-z0-9_.-]+@[0-9]+$')][string]$GitHubSubjectPrefix = 'repo:harcuracy@93137814/cbe_proctoring@1487182724',
    [Parameter(Mandatory = $true)][string]$RuntimeSecretArn,
    [string]$FrontendOrigin = ''
)
$ErrorActionPreference = 'Stop'
$repoRoot = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path

function Invoke-AwsJson {
    param([string[]]$AwsArguments)
    $awsOutput = & aws --region $Region --no-cli-pager @AwsArguments --output json
    if ($LASTEXITCODE -ne 0) { throw "AWS operation failed: $($AwsArguments[0]) $($AwsArguments[1])" }
    return ($awsOutput | ConvertFrom-Json)
}

Push-Location $repoRoot
try {
    if ($GitHubSubjectPrefix -and ($GitHubSubjectPrefix.Substring(5) -replace '@[0-9]+', '') -ne $GitHubRepository) {
        throw 'GitHubSubjectPrefix must identify GitHubRepository. Use its exact OIDC sub_claim_prefix, or blank for legacy subjects.'
    }
    $identity = Invoke-AwsJson -AwsArguments @('sts', 'get-caller-identity')
    Write-Output "Using AWS account $($identity.Account), region $Region. Creating billable staging infrastructure."
    $null = Invoke-AwsJson -AwsArguments @('secretsmanager', 'describe-secret', '--secret-id', $RuntimeSecretArn)
    $providers = Invoke-AwsJson -AwsArguments @('iam', 'list-open-id-connect-providers')
    $existingOidc = @($providers.OpenIDConnectProviderList | Where-Object { $_.Arn -like '*/token.actions.githubusercontent.com' })
    $bootstrapParameters = @("ProjectName=$ProjectName", "GitHubRepository=$GitHubRepository", "GitHubSubjectPrefix=$GitHubSubjectPrefix")
    $stackList = Invoke-AwsJson -AwsArguments @('cloudformation', 'list-stacks')
    $existingBootstrap = @($stackList.StackSummaries | Where-Object { $_.StackName -eq "$ProjectName-bootstrap" -and $_.StackStatus -ne 'DELETE_COMPLETE' })
    if ($existingBootstrap.Count -gt 0) {
        $previousBootstrap = Invoke-AwsJson -AwsArguments @('cloudformation', 'describe-stacks', '--stack-name', "$ProjectName-bootstrap")
        $providerParameter = $previousBootstrap.Stacks[0].Parameters | Where-Object ParameterKey -eq 'ExistingOidcProviderArn'
        # A blank previous value means this stack owns the provider. Keep it managed.
        $bootstrapParameters += "ExistingOidcProviderArn=$($providerParameter.ParameterValue)"
    }
    elseif ($existingOidc.Count -gt 0) { $bootstrapParameters += "ExistingOidcProviderArn=$($existingOidc[0].Arn)" }
    & aws --region $Region --no-cli-pager cloudformation deploy --template-file deploy/aws/bootstrap.yaml --stack-name "$ProjectName-bootstrap" --capabilities CAPABILITY_NAMED_IAM --parameter-overrides @bootstrapParameters
    if ($LASTEXITCODE -ne 0) { throw 'Bootstrap stack deployment failed.' }
    $prefixLists = Invoke-AwsJson -AwsArguments @('ec2', 'describe-managed-prefix-lists', '--filters', 'Name=prefix-list-name,Values=com.amazonaws.global.cloudfront.origin-facing')
    $cloudFrontPrefix = @($prefixLists.PrefixLists)
    if ($cloudFrontPrefix.Count -ne 1) { throw 'Could not identify the regional CloudFront origin-facing prefix list.' }
    $runtimeParameters = @("ProjectName=$ProjectName", "RuntimeSecretArn=$RuntimeSecretArn", 'Stage=staging', "FrontendOrigin=$FrontendOrigin", "CloudFrontPrefixListId=$($cloudFrontPrefix[0].PrefixListId)")
    & aws --region $Region --no-cli-pager cloudformation deploy --template-file deploy/aws/runtime.yaml --stack-name "$ProjectName-runtime" --capabilities CAPABILITY_NAMED_IAM --parameter-overrides @runtimeParameters
    if ($LASTEXITCODE -ne 0) { throw 'Runtime stack deployment failed. Inspect CloudFormation events.' }
    $bootstrap = Invoke-AwsJson -AwsArguments @('cloudformation', 'describe-stacks', '--stack-name', "$ProjectName-bootstrap")
    $runtime = Invoke-AwsJson -AwsArguments @('cloudformation', 'describe-stacks', '--stack-name', "$ProjectName-runtime")
    $roleArn = ($bootstrap.Stacks[0].Outputs | Where-Object OutputKey -eq 'DeployRoleArn').OutputValue
    $apiUrl = ($runtime.Stacks[0].Outputs | Where-Object OutputKey -eq 'WebsiteUrl').OutputValue
    $variables = [ordered]@{ AWS_REGION = $Region; AWS_ROLE_ARN = $roleArn; ECR_REPOSITORY = $ProjectName; AWS_STACK_NAME = "$ProjectName-runtime" }
    $variables | ConvertTo-Json | Set-Content -LiteralPath (Join-Path $PSScriptRoot 'github-vars.local.json') -Encoding UTF8
    Write-Output 'Infrastructure is ready. Configure GitHub environment aws-staging with the variables in deploy/aws/github-vars.local.json.'
    Write-Output 'Restrict that environment to main. Set repository variable AWS_DEPLOY_ENABLED=true only after CI passes.'
    Write-Output "Website and API URL after the first successful Actions deployment: $apiUrl"
}
finally { Pop-Location }
