# Floor9 website and API: GitHub Actions to AWS

This deploys the administration website, learner exam page and Python API
together. The website and API share one CloudFront HTTPS address. The ALB
routes `/`, `/index.html`, `/exam.html`, `/assets/*` and `/monitor-assets/*`
to an Nginx container; API and WebSocket paths go to the Python container.
Both run in one private ECS task. Teammates can also integrate directly using
the same HTTPS/WSS URL and `docs/INTEGRATION.md`.

The new setup defaults to engineering **staging in us-east-1**. A purchased
domain is not required: CloudFront supplies `https://…cloudfront.net` and
routes to an internal ALB through a VPC origin. WebSocket headers and all API
methods are forwarded; API responses and errors are not cached. Regional
traffic between the VPC origin, ALB and task uses HTTP inside the private VPC;
this does not claim end-to-end TLS for that internal leg.

```mermaid
flowchart LR
  G[GitHub Actions: tests + two images] --> E[ECR: immutable images]
  E --> A[ECS Fargate: API + website]
  C[Administrator / learner / platform] --> F[CloudFront HTTPS + WSS]
  F --> L[Private ALB]
  L --> A
  A --> D[Private PostgreSQL]
  A --> R[Private Valkey / Redis protocol]
  A --> S[Encrypted shared EFS evidence]
  A --> V[OpenAI VLM]
```

## What is included

- `.github/workflows/ai-service.yml`: PR/main checks, container regressions,
  model loading, workflow/template validation, and optional deployment on main.
- `bootstrap.yaml`: immutable ECR repository and a repository/environment-scoped
  GitHub OIDC role. No AWS access keys belong in GitHub secrets.
- `runtime.yaml`: a new VPC, two private subnets, NAT egress, internal ALB,
  CloudFront VPC origin, ECS cluster, PostgreSQL, TLS/authenticated Valkey,
  EFS access point for UID/GID 10001, server-only Secrets Manager references,
  CloudWatch logs and container roles.
- `deploy_service.py`: register both tested images by digest, stop old writers,
  run/check a one-off migration task, create/update the ECS service, wait for
  healthy tasks, verify the intended revision, then check API readiness and
  website pages/assets over HTTPS.
- `check_web_image.py` and `check_site.py`: verify the Nginx image locally in CI,
  then verify the published site after deployment, including browser monitoring
  asset MIME types and exclusion of demo/source/secret files.
- `requirements-linux-cpu.lock`: hash-pinned Linux CPU dependencies. Windows
  local development continues to use `requirements.lock`.

The workflow copies the two images that passed CI into deployment; it does not
rebuild different images with AWS credentials. Actions are pinned by commit.
VLM calls in regressions are mocked and CI receives no candidate data or keys.

## One-time setup on your computer

Install/use AWS CLI v2 and sign in locally. For an IAM Identity Center account:

```powershell
aws configure sso
aws sso login
aws sts get-caller-identity
```

For a console account with AWS CLI 2.32 or later, use a dedicated profile:

```powershell
aws login --profile floor9 --region us-east-1
$env:AWS_PROFILE = 'floor9'
aws sts get-caller-identity
```

Keep that profile selected in the terminal running the setup helpers. Verify
the account returned is the one intended for deployment.

Use your account's supported login method if it does not use Identity Center.
Do not paste AWS credentials into chat or commit them. Setup requires an AWS
identity allowed to provision the resources and IAM roles in these templates.
Select the intended profile explicitly and inspect existing stacks before
provisioning. Resource status is recorded in AWS CloudFormation and deployment
results are recorded in GitHub Actions.

Create the runtime secret using your private OpenAI key. The helper checks
your AWS login, prompts without echoing the key, creates fresh admin/encryption
keys, and prints only the secret ARN. OpenAI input enables visual review and
exam generation independently through secret JSON flags `VLM_ENABLED` and
`EXAM_GENERATION_ENABLED`. Blank input disables both in staging.
`uv` runs the helper in an isolated environment. The Boto3 CRT extra is needed
for the console-based `aws login` credential provider. Reuse the verified key
from the local private file without printing it or copying local admin/data keys:

```powershell
uv run --with "boto3[crt]" --with python-dotenv python deploy/aws/create_secret.py --region us-east-1 --profile floor9 --env-file backend/.env
```

Omit `--env-file` to enter the OpenAI key at a hidden terminal prompt. If using
a different AWS profile, change `--profile` and select the same `AWS_PROFILE`
when running `setup_aws.ps1`.

This helper is create-only. Never overwrite `DATA_ENCRYPTION_KEYS` casually:
existing evidence requires the original key ring. The platform backend team
retrieves the server/admin key through your approved AWS secret access process;
candidates receive only scoped tokens from that backend.

If reusing a secret made by an older helper, add `EXAM_GENERATION_ENABLED`
(`"true"` with a valid OpenAI key, otherwise `"false"`) while preserving all
existing key values before deploying. Secrets are never baked into either image.

Pass the ARN returned above to the setup script:

```powershell
.\deploy\aws\setup_aws.ps1 -Region us-east-1 -RuntimeSecretArn 'YOUR_SECRET_ARN'
```

It reuses an existing GitHub OIDC provider if the account already has one.
It also discovers the region's CloudFront origin-facing managed prefix list
and allows that source on the private load balancer. When deploying the
template directly, pass its ID as `CloudFrontPrefixListId`.
CloudFront/VPC origins and database creation can take several minutes. The
stack initially has no running AI task: the first Actions deployment creates
the service only after its database migration succeeds.

These resources incur AWS charges while running, even without student traffic.
Defaults are one 2-vCPU/4-GiB task containing the API and website, a single NAT gateway, a small PostgreSQL
instance, a small cache node, ALB, EFS, CloudFront, secrets and logs. This is
an initial staging topology; capacity and availability are not yet measured.

## Connect the GitHub repository

Repository: `harcuracy/cbe_proctoring`.

1. Push a review branch containing the complete frontend/API source, Linux
   lockfile, deployment files and workflow. Merge after CI passes. Local
   secrets, evidence, databases and backups must stay ignored. The current
   workspace includes earlier uncommitted restructuring, so publishing only
   the deployment scripts is insufficient.
2. Create or verify GitHub environment **aws-staging**, restricted to **main**.
   Configure your team's approval policy there if desired.
3. Add these environment variables from the generated, ignored
   `deploy/aws/github-vars.local.json`:

   | Variable | Value |
   |---|---|
   | `AWS_REGION` | `us-east-1` |
   | `AWS_ROLE_ARN` | Bootstrap stack's `DeployRoleArn` |
   | `ECR_REPOSITORY` | `ai-proctor-staging` |
   | `AWS_STACK_NAME` | `ai-proctor-staging-runtime` |

4. Keep `AWS_DEPLOY_ENABLED` **false** while provisioning AWS and setting
   the role ARN. After CI passes, set the **repository variable**
   `AWS_DEPLOY_ENABLED=true`. It must be a repository variable because the
   image-export job does not enter the deployment environment.
5. Run **Floor9 website and API deployment** from main, or push a new main commit.
   Pull requests and non-main manual runs cannot deploy.

OIDC trust is scoped to
`repo:harcuracy@93137814/cbe_proctoring@1487182724:environment:aws-staging`.
GitHub repositories created after July 15, 2026 use immutable owner/repository
IDs in their subject. The setup defaults match this repository's verified
`sub_claim_prefix` from `GET /repos/harcuracy/cbe_proctoring/actions/oidc/customization/sub`.
For another repository, pass its `-GitHubRepository` and exact
`-GitHubSubjectPrefix`; use an empty prefix only for a legacy subject. Keep
the `aws-staging` suffix and main-only environment restriction. If you rename
the repo or environment, update these settings together. Re-running setup
preserves whether the bootstrap stack owns or reuses the OIDC provider.
The runtime keys remain in Secrets Manager and are injected by the ECS
execution role. The GitHub role cannot read their plaintext values.

## Teammate handoff and operations

After deployment, open the runtime stack's `WebsiteUrl` to use the administration
site. `/exam.html` is the learner page. `ApiUrl` is the same address. The ALB
routes website assets separately from API/WebSocket traffic, and CloudFront
does not cache responses. The deploy role can publish both images to the same
ECR repository using separate immutable tags. No extra website service is needed.

Administrators sign in with `PROCTOR_API_KEY` from the
`ai-proctor-staging/runtime` secret in AWS Secrets Manager. Retrieve it through
your authorized AWS console/session; the deployment workflow never prints it.
Learners use the scoped credentials issued for their exam attempts.

Give teammates the runtime stack's `ApiUrl`. The backend
creates AI sessions and sends exam rules; the frontend sends frames, displays
results and speaks the returned reminder text. Add the actual frontend HTTPS
origin using the runtime stack's `FrontendOrigin` parameter before browser
integration. CORS is not authentication; API keys stay in server code.

Public probes are `/health/live` and `/health/ready`; the website target has
its own `/index.html` probe. ALB readiness probes use
task-IP Host headers, so only those two GET/HEAD paths bypass host validation;
other endpoints still enforce the explicit allowed hosts. Non-production
OpenAPI docs are available in staging; the local testing UI is omitted from
the deployable image. Use your local testing UI against the local service.

Every deployment has a maintenance interval while old writers are stopped and
the new image runs Alembic. Do not deploy during an active exam. A failed
migration prevents rollout. A failed service rollout requests the prior task
revision/count, but **does not downgrade the database**. An old image can only
recover when it supports the migrated schema; otherwise restore the approved
database/evidence backup or deploy a compatible fix. ECS circuit-breaker
rollback is detected as a failed deployment, even if ECS becomes stable again.

RDS has encrypted backups and deletion protection. EFS has encryption, TLS
mounts and automatic backup enabled; evidence payloads are also encrypted by
the service. ECR, evidence and secrets are retained on stack deletion, while
RDS uses snapshots. Deleting a stack therefore does not remove all stored data
or stop all storage charges. Define and test the institution's backup/restore,
retention, secret rotation, alerting and cleanup procedures.

`Stage=staging` runs the application in development mode for engineering tests;
it does not certify real-exam readiness. Production mode requires
`Stage=production`, legitimate release/model-license approvals, representative
accuracy evaluation, privacy approval, and PostgreSQL/Redis load/recovery
validation from `docs/OPERATIONS.md`. The deployment script checks the
approval flags before stopping an existing production service. Do not set
approval flags merely to bypass the gates.

## Validate locally

```powershell
uvx --from cfn-lint cfn-lint deploy/aws/bootstrap.yaml deploy/aws/runtime.yaml
.\backend\.venv\Scripts\python.exe -m unittest discover -s deploy/aws/tests -v
node --test frontend/tests/warning-audio.test.mjs
docker build -t ai-proctor:check backend
docker build -f frontend/Dockerfile -t floor9-web:check .
.\backend\.venv\Scripts\python.exe deploy/aws/check_web_image.py --image floor9-web:check
```

After deployment, `python deploy/aws/check_site.py --url https://YOUR.cloudfront.net`
can recheck public site content without credentials. Coursework retrieval still
requires the separate Qdrant connection in `docs/COURSE_KNOWLEDGE.md`; this stack
does not create a source course collection or transfer local course data.

To configure an existing deployment for coursework, first prepare the private
knowledge settings and collection using `docs/COURSE_KNOWLEDGE.md`. Run
`python deploy/aws/update_knowledge_secret.py --profile floor9 --region us-east-1 --env-file backend/.env`
before deploying the updated task definition. Add `--include-provider-settings`
when deliberately switching the hosted generation/review provider, such as to
Gemini. The helper merges selected fields without rotating admin credentials or
the evidence encryption key ring. Provider and knowledge values are injected
only into the backend container from Secrets Manager.

To regenerate the CPU lock after a reviewed dependency update:

```powershell
cd backend
uv pip compile requirements.txt --python-version 3.12 --python-platform x86_64-manylinux_2_28 --torch-backend cpu --generate-hashes --no-emit-index-url --output-file requirements-linux-cpu.lock
```

Install it using the CPU extra index and `--require-hashes`, as the Dockerfile
does. Re-run container regressions and model loading before releasing it.

References: [GitHub OIDC to AWS](https://docs.github.com/en/actions/how-tos/secure-your-work/security-harden-deployments/oidc-in-aws),
[CloudFront VPC origins](https://docs.aws.amazon.com/AmazonCloudFront/latest/DeveloperGuide/private-content-vpc-origins.html),
[VPC-origin WebSockets](https://aws.amazon.com/about-aws/whats-new/2026/05/amazon-cloudfront-websockets-vpc-origins/),
[ECS shared EFS](https://docs.aws.amazon.com/AmazonECS/latest/developerguide/efs-volumes.html),
[uv CPU PyTorch](https://docs.astral.sh/uv/guides/integration/pytorch/).
