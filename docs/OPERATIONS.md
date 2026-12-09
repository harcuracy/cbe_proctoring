# Running the AI service

This guide covers the Python backend in `backend/`. The maintained local CBE
admin interface lives in `frontend/`. The platform still needs learner login,
enrollment, credential delivery and grading. Persistent controlled attempts and
submission enforcement are described in [EXAM_DELIVERY.md](EXAM_DELIVERY.md).
See [INTEGRATION.md](INTEGRATION.md) for the API v3 handoff.

## Local setup

Use Python 3.12. MediaPipe is pinned to its FaceMesh-compatible API.

```powershell
cd backend
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --require-hashes -r requirements.lock
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe scripts/setup_local.py
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --ws-max-size 1024
```

The setup script appends missing settings to ignored `backend/.env`; it never
prints or overwrites existing keys. Admin keys must have at least 32
characters. Do not commit `.env` or expose its admin/encryption keys to
candidate browser code. Local testing UI: http://127.0.0.1:8000/test-ui/ (development only, disabled in
production). Local Swagger docs: http://127.0.0.1:8000/docs. Teammates can use
the local testing UI, Swagger, and the exported `openapi.json` to test and
update their own frontend for API v3.

## Configuration

### Controlled examinations

Migration `0011_second_camera` adds encrypted, session-scoped phone-camera pairing,
signaling and one latest image. Run `alembic upgrade head` before starting the new
backend. It does not modify existing issued policies. HTTPS `/camera.html` must
route to the website container, while `/second-cameras/*` routes to the API.
See [SECOND_CAMERA.md](SECOND_CAMERA.md) for the default-policy switch, retention,
optional TURN configuration and physical-device pilot requirements.

Migration `0009_exam_policy_points` adds persisted timed camera-direction
warnings and separate administrator-assigned policy totals. Existing policies
retain their count limits. New limits and per-rule toggles are configured when
issuing an exam; see [exam delivery](EXAM_DELIVERY.md).

Migration `0008_question_registry` adds the permanent used-question registry
and durable generation queue, backfilling existing saved questions. Back up SQL
and encryption keys before upgrading. Worker concurrency is controlled by
`EXAM_GENERATION_WORKERS` per API process. Learner repeat protection remains the
default. See [course knowledge](COURSE_KNOWLEDGE.md) for queue and optional
organization-wide index setup and repair.

Migration `0007_exam_delivery` adds controlled learner attempts with encrypted
answers, monitoring policies and idempotent warning counters. Use **Saved exams →
Issue exam** and the production `/exam.html` learner page. Voice classification
runs locally; the frontend image includes pinned model/WASM assets and permits
same-origin microphone access. Use HTTPS and review the browser and retention
limits in [EXAM_DELIVERY.md](EXAM_DELIVERY.md). The existing `AUTO_TERMINATE=false`
setting continues to prevent visual/score-based automatic misconduct decisions;
explicit attempt policy closures are a separate configured lifecycle rule.

### Local timed demo

Set `DEMO_EXAMS_ENABLED=true` in `backend/.env` and restart the development
server. Open `/demo.html` on the Vite frontend, or `/test-ui/demo.html` on the
backend. The five-question demo defaults to three minutes and supports 1–180
minutes, camera proctoring, and practice without a camera. It uses prepared
questions and local frame analysis; no hosted generation/review is called.

Revision `0006_course_knowledge` adds encrypted learner study scope, exam records,
question history and per-learner generation leases. Back up the database and
encryption keys together before upgrading. Proctoring-session retention does not
delete these records; preserve history to maintain retake protection. See
[course integration](COURSE_KNOWLEDGE.md) for the external Qdrant contract.

Revision `0005_demo_attempts` adds persisted deadlines, encrypted answers and
answer revisions linked to proctor sessions. Existing sessions are preserved.
The watchdog closes expired attempts even if the browser has gone away; answer
APIs check deadlines immediately and reject late answer changes. Completed demo
sessions follow normal evidence/session retention. No real student account or
admin key is required for the opted-in development sandbox. These routes always
return 404 in production, regardless of the flag.

### Course exam generation

Set `EXAM_GENERATION_ENABLED=true` in the private `.env`, configure the existing
`VLM_PROVIDER` and its private provider key, then restart. Exam generation is
independent of `VLM_ENABLED`: text exams work with camera review disabled.
It reuses `VLM_MODEL` and `VLM_TIMEOUT_SECONDS`; optionally set
`EXAM_GENERATION_MODEL` to use a different text model. Provider credentials
never belong in the candidate frontend.

Open **Exam studio** in the local `/test-ui/`. Use **Connect workspace** to
verify your admin key, then add studied course content and a learner ID.
**Add another course** supports exams across multiple courses. Select
**Continue to settings** to choose an exam format (objective, theory, coding
lab, or fill in the gap), question count, difficulty, duration and learner.
Coding labs also have a programming language selector. Each generated exam
has its own ID and assigned learner. The preview supports each question type,
and the page can switch between its last 20 generated exams in memory.
Code is not executed here; theory and coding marking workflows belong to the
platform. You can return to course material using **Back**.
No proctoring
session is needed. Review generated questions and the collapsed private answer
key in the preview. **Edit question** opens format-specific fields and validates
changes before applying them. **Export learner exam** exports only the public
exam. **Save private draft** downloads an encrypted exam and answer key;
**Open private draft** reopens it with the original admin key. Validation checks
structure; manually verify edited content against the course. Retain the original
admin key before rotating it if you need to reopen older drafts.
Live proctoring, Review center and Developer tools have separate navigation.
The entire testing workspace remains disabled in production. The integration contract is in
[INTEGRATION.md](INTEGRATION.md#exams-based-on-the-users-courses).

Check configuration with `.\.venv\Scripts\python.exe scripts/check_exam_generation.py`.
Add `--live` to generate two questions from synthetic course content in one
billable provider call. Errors include a safe code and provider HTTP status;
credentials and provider error bodies are never printed.

### Proctoring configuration

Exam rules use the admin scoring APIs rather than environment variables.
Defaults permit shared rooms and writing for the entire exam. Books require
review unless permitted. Movement/gaze/mouth point overrides are ignored,
including saved legacy overrides. Restart service workers after installing
the update and applying the additive VLM/proposal migrations described below.
Historical scores/events are preserved. Read the v3.1 observation and v3.3 verification contracts in INTEGRATION.md and update
review clients to distinguish observations from review signals. Sampled
neutral observations also store encrypted evidence under existing retention
and access controls; account for this in storage capacity estimates.

| Variable | Meaning |
|---|---|
| `ENVIRONMENT` | `development` or `production` |
| `PROCTOR_API_KEY` | Default institution's server/admin secret, >=32 characters |
| `PROCTOR_ADMIN_KEYS` | Optional JSON object of institution ID -> distinct admin secret |
| `DATA_ENCRYPTION_KEYS` | Comma-separated Fernet keys; first encrypts, all can decrypt |
| `DATABASE_URL` | SQLite locally; PostgreSQL required in production |
| `REDIS_URL` | Required in production; shared limiter, fanout; use TLS/auth appropriate to your network |
| `EVIDENCE_DIR` | Absolute durable shared volume in production, writable by UID 10001 |
| `CORS_ORIGINS` | Explicit comma-separated allowed UI origins; HTTPS in production |
| `ALLOWED_HOSTS` | Explicit allowed API/probe hostnames, no URL schemes |
| `TOKEN_TTL_SECONDS` | Candidate token/session lifetime, default 14400 |
| `HEARTBEAT_TIMEOUT_SECONDS` | Camera-gap threshold, default 15 |
| `MAX_FRAME_BYTES`, `MAX_IMAGE_PIXELS` | Default 2097152 and 2073600 |
| `FRAMES_PER_MINUTE`, `REQUESTS_PER_MINUTE` | Default 120 per credential and 600 per IP; size for approved traffic |
| `INFERENCE_CONCURRENCY` | Per-process admitted inference requests, default 2; model calls are locked |
| `RETENTION_DAYS`, `AUDIT_RETENTION_DAYS` | Default 30 and 90; institution must approve appropriate policies |
| `ENABLE_PHONE_DETECTION` | Enables YOLO phone/book heuristics; default true |
| `ENABLE_GLASSES_DETECTION` | Local CPU glasses classifier; default true; no hosted API calls |
| `GLASSES_MODEL`, `GLASSES_SHA256` | Bundled local ShuffleNet weights and pinned checksum; no runtime download |
| `GLASSES_SCORE_THRESHOLD`, `GLASSES_MIN_FACE_PIXELS` | Defaults 0.8 and 64; uncertain/small faces stay unassessed |
| `YOLO_MODEL`, `YOLO_SHA256` | Approved local weight file and verified SHA-256; no runtime download |
| `MODEL_LICENSE_APPROVED` | Must be true for production YOLO use after licensing review |
| `AUTO_TERMINATE` | Must remain false; human review makes adverse exam decisions |
| `RELEASE_APPROVED` | False by default; operator records release approval only after completing gates below |

The bundled weight checksum is in `models.sha256`. Check approval for the exact
model/code distribution, not only the weight filename. Dependency versions and
hashes are captured in `requirements.lock`; update them through a reviewed
dependency change and rerun the tests. Do not set approval flags merely to make
startup succeed. They are operator attestations, not evidence of compliance.

## Production rollout

### Hosted VLM setup (Gemini first; RunPod alternative)

The LangGraph verification module is installed by the hashed requirements lock.
Local detection runs without hosted AI. Uploads never queue AI reviews. Only
an authenticated admin `POST /sessions/{id}/vlm-reviews` starts optional hosted
review; each request may incur provider charges. Every visual detector hit
remains an unscored proposal until its own
evidence is VLM-supported or explicitly human-reviewed. Disabled/missing/failed
verification does not fall back to automatic detector points. General context
reviews remain advisory, while accepted visual proposals may add the existing
institution-owned review points. Neither flow makes final misconduct decisions.
In the private `backend/.env`, configure Gemini:

```dotenv
VLM_PROVIDER=gemini
VLM_MODEL=gemini-3.8-flash
GEMINI_API_KEY=your_private_key
VLM_ENABLED=true
```

The model name is configurable; choose an image-capable model available to
your Google account. The adapter uses Google's documented compatibility
endpoint over HTTPS with JSON-schema output. No OpenAI account or key is used.
To use OpenAI instead, configure the private server environment:

```dotenv
VLM_PROVIDER=openai
VLM_MODEL=gpt-5.4-mini
OPENAI_API_KEY=your_private_key
VLM_ENABLED=true
```

OpenAI uses the fixed `https://api.openai.com/v1` endpoint, image inputs,
strict JSON-schema output and `store=false`. The key never goes to the testing
UI or candidate browser. Restart after changing providers. Review provider
data handling and institution approval before sending real candidate images.
See [OpenAI vision](https://developers.openai.com/api/docs/guides/images-vision)
and [structured outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

For RunPod, deploy an image-capable model behind its vLLM compatible endpoint
and change the private settings:

```dotenv
VLM_PROVIDER=runpod
VLM_MODEL=your_deployed_vision_model_name
VLM_BASE_URL=https://api.runpod.ai/v2/YOUR_ENDPOINT_ID/openai/v1
RUNPOD_API_KEY=your_private_key
VLM_ENABLED=true
```

The RunPod model/worker must support multiple image inputs and `json_schema`
response format. `VLM_API_KEY`, if set, overrides the provider-specific key.
Do not set it to a different provider's key. No automatic provider fallback
occurs. Keys belong only in the private environment, never the browser.

Back up the database, stop old writers, and run the additive migration
`python -m alembic upgrade head` before restarting workers. Revision
`0002_vlm_reviews` adds encrypted buffer/review tables and
`0003_visual_proposals` adds pending visual claims, without rewriting
historical scores or revoking current sessions. Test on a copy first.
Revision `0004_movement_warnings` adds nullable per-session reminder history;
existing credentials, identity references and scores are preserved. Back up
and upgrade before running this version. Timing thresholds and reminder text
are in `app/movement_warnings.py`; UI audio checks run with
`npm run test:frontend` from the repository root.

From `backend`, check configuration without sending any images:

```powershell
.\.venv\Scripts\python.exe scripts/check_vlm.py
```

Optionally verify the actual provider/schema with one billable synthetic-image
call: `python scripts/check_vlm.py --live`. It uses three blank generated
images and no exam data. An unvalidated response is discarded as insufficient
evidence. After restarting, check `GET /vlm/status` with the admin key. The
local testing UI's **Review center** shows configuration, review
results, individual proposal checks and original evidence. One triggering
image is enough to request a visible-fact check. General context reviews
without proposals require at least three spaced frames.

Limits are documented in `.env.example`: default 45-second request deadline,
four frames, three-second local buffer sampling, 60-second admin-request
cooldown, 100 pending jobs, two total attempts, and five-minute job
expiry. One background hosted request runs at a time per service process.
Retries use a bounded delay; a process crash can repeat a provider call.
There are no periodic or detector-triggered hosted reviews. The legacy
`VLM_SAMPLE_INTERVAL_SECONDS` setting is ignored. Queue and retry limits are
not a monetary spending cap. Size worker counts against measured usage.
No VLM network request holds the frame-upload database transaction open.
Provider response bodies, prompts, pixels and keys are not logged; external
LangSmith tracing is disabled around graph execution.

References: [LangGraph Graph API](https://docs.langchain.com/oss/python/langgraph/graph-api),
[Gemini compatibility](https://aistudio.google.com/docs/openai),
[Gemini models](https://aistudio.google.com/docs/models),
[RunPod compatibility](https://docs.runpod.io/serverless/vllm/openai-compatibility).

### Deployment steps

1. Provision private PostgreSQL, Redis and encrypted backups. Enforce network
   ACLs, TLS/authentication and least-privilege credentials. All AI replicas
   must share the evidence volume and the same encryption key ring. Do not
   expose PostgreSQL/Redis or the container directly to the public internet.
2. Snapshot the database and evidence and test restore into a separate
   environment. Keep encryption keys in a secret manager with separate backup;
   losing the keys loses evidence. Do not place database URLs or secrets in logs.
3. Stop old writers during the v2-to-v3 migration. Run once as a controlled
   migration job: `python -m alembic upgrade head`. This revokes legacy session
   credentials, expires active legacy sessions, and clears old unreviewed face
   references. It does not claim that old references were verified. If needed,
   run `python scripts/encrypt_old_evidence.py` before changing the
   environment to production. Indexed legacy JPEGs are encrypted and paths
   updated; unindexed files must be reviewed under the retention policy.
   Production refuses to start while plaintext legacy JPEG evidence remains.
   This migration is forward-only: rollback requires the pre-migration backup.
4. Run an AI-service container behind an HTTPS/WSS reverse proxy. Build from
   `backend`: `docker build -t proctor-ai:3 .`. The image runs as a non-root
   user and uses one process per container. Scale replicas only after testing
   PostgreSQL row locking, Redis outbox fanout and shared storage on that
   topology. Configure proxy body limits/timeouts and WebSocket upgrades; do
   not trust client-supplied forwarding headers from outside the proxy network.
5. Configure health probes `/health/live` and `/health/ready`, and a private
   admin-authenticated `/metrics` scraper. Alert on frame latency, 429/503
   responses, zero-point camera-gap warnings, storage usage, outbox backlog/retry errors, Redis
   disconnects and database failures. Readiness tests database, model startup,
   Redis subscription and evidence storage. Default library logs are not a full
   institution incident-response system; forward service logs to your monitoring.
6. Run agreed concurrency/soak and failure-recovery tests using synthetic
   candidate IDs and consented test frames. Confirm tail latency at the chosen
   upload interval, no cross-session or cross-institution leakage, consistent
   scores, reconnect/resync behavior, token rotation and restored evidence.
   Hardware capacity is unmeasured until these tests pass on the target host.

The app serializes mutations per session with PostgreSQL row locks and uses
optimistic version checks to reject stale writes. Conflicts return `409`;
refresh state before retrying. A transactionally written outbox retries
notification publication. Redis fans out to the correct local subscriptions;
this is not an exactly-once client stream. Multiple watchdogs use locked rows
and a distinct camera-gap cooldown. Retention runs hourly, removes ended
sessions/evidence, retries pending deletions, and separately expires audit
records. Database/evidence/Redis snapshots still need their own approved
retention and deletion procedures. No application can erase third-party backups
without the operator's storage policy.

## Privacy, accuracy and release gates

The AI team must provide a representative labelled evaluation report and
document detector limits, thresholds, false positives/negatives, cohorts,
accommodations, temporal behavior and latency. Use
`scripts/evaluate_ai.py`; it cannot invent a representative dataset or
validate liveness. The 272-value face descriptor is experimental and must not
be marketed as independently validated biometric assurance.

The institution/platform owner must approve notices, an appropriate lawful
basis, identity verification/liveness workflow, reviewer access, retention,
appeals, data-subject requests, incident response, child/student safeguards,
and hosting/cross-border arrangements for each launch country. For Nigeria,
review the NDPA and NDPC GAID with an appropriate privacy professional. Code
does not provide legal certification. The institution also must approve the
Ultralytics/model licensing terms for its intended use.

Use human-reviewed pilots after engineering checks; activate production only
after the evidence above is approved. Changing a boolean is not validation.
See the [AWS guide](../deploy/aws/README.md) for engineering staging deployments.

## Repeatable checks

Schema `0012_reviewed_policy_points` adds the reviewed portion of the attempt
total and a nullable per-event contribution ledger. Apply migrations before
starting the updated service; readiness checks the schema revision. No existing
event scores are backfilled and no historical exam is automatically submitted.
New human scoring actions on active attempts now share the issued total-point
limit with policy warnings. Corrections remain possible after closure without
reopening an exam. Academic marks and saved answers are unchanged.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/check_readiness.py --output ../reports/backend/production-readiness.json
```

Tests use temporary SQLite databases, isolated keys and synthetic images, not
the running service's sessions. Audit success means automated regressions pass;
its `production_ready` field deliberately remains false while external gates
are outstanding. PostgreSQL/Redis integration, container execution and capacity
must be verified on a running staging stack. GitHub Actions runs isolated
regressions and CPU model-loading checks inside the deployable Linux image.
