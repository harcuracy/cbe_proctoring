# Where to change code

The FastAPI service lives in `backend/`; the browser interface lives in
`frontend/`. Guides are in `docs/`, infrastructure is in `deploy/`, and local
generated checks belong in ignored `reports/`. Run both apps from the root with
`npm run dev` after the setup in the root README.

| File | What it does |
|---|---|
| [exam_generation.py](../backend/app/exam_generation.py) | AI questions grounded in studied course content, request/output validation and separate answer keys |
| [exam_api.py](../backend/app/exam_api.py) | Legacy stateless trusted-text generation and draft validation |
| [knowledge_api.py](../backend/app/knowledge_api.py) | Trusted study scope, Qdrant retrieval, PDF ingestion, encrypted exams and learner repeat history |
| [knowledge_provider.py](../backend/app/knowledge_provider.py) | Bounded Qdrant REST and embedding requests |
| [face_analysis.py](../backend/app/face_analysis.py) | Face count, head angles, eye gaze, mouth movement, identity similarity and visual event rules |
| [movement_warnings.py](../backend/app/movement_warnings.py) | Per-session repeated left/right movement reminders and spoken text; admin rules come from the existing scoring configuration |
| [object_detection.py](../backend/app/object_detection.py) | YOLO phones and books; local model loading and checksum |
| [api_models.py](../backend/app/api_models.py) | Request/response shapes, default violation points and validation rules |
| [risk_scoring.py](../backend/app/risk_scoring.py) | Converts points into risk and warning levels |
| [session_api.py](../backend/app/session_api.py) | Session, enrollment, frame, event, evidence and review endpoints |
| [access_control.py](../backend/app/access_control.py) | Admin/candidate access, institution scope, token hashes and expiry |
| [evidence_storage.py](../backend/app/evidence_storage.py) | Encrypts/decrypts descriptors and evidence; safe atomic file writes |
| [data_models.py](../backend/app/data_models.py) | Internal session/event/audit/outbox database records |
| [database.py](../backend/app/database.py) | Database connection and request transaction cleanup |
| [live_api.py](../backend/app/live_api.py) | Authenticates WebSocket connections and checks allowed origins |
| [live_connections.py](../backend/app/live_connections.py) | Sends scoped updates, Redis fanout and durable outbox retries |
| [request_limits.py](../backend/app/request_limits.py) | Request/image bounds, rate limiting and operational metrics |
| [cleanup_jobs.py](../backend/app/cleanup_jobs.py) | Camera watchdog and retention cleanup jobs |
| [settings.py](../backend/app/settings.py) | Reads configuration and rejects unsafe production settings |
| [vlm_config.py](../backend/app/vlm_config.py) | Private Gemini/RunPod settings and bounded review limits |
| [vlm_graph.py](../backend/app/vlm_graph.py) | Finite LangGraph workflow: context, multimodal description, evidence validation and uncertain-output branch |
| [vlm_provider.py](../backend/app/vlm_provider.py) | Bounded HTTPS multimodal requests and safe provider errors |
| [vlm_jobs.py](../backend/app/vlm_jobs.py) | Encrypted rolling frame buffer, durable admission, worker leases, retries and advisory result persistence |
| [vlm_api.py](../backend/app/vlm_api.py) | Admin-only review results, frame evidence and provider status |
| [vlm_models.py](../backend/app/vlm_models.py) | Strict context/per-proposal check schemas; no model-selected scores or exam actions |
| [visual_proposals.py](../backend/app/visual_proposals.py) | Pending visual claims, exact-evidence validation, attribution/policy checks and idempotent point admission |
| [proposal_api.py](../backend/app/proposal_api.py) | Admin-only proposal timeline, original evidence and explicit human accept/reject decisions |
| [main.py](../backend/app/main.py) | Starts the service, wires routes/jobs, health probes and error handling |
| [frontend/](../frontend/index.html) | Administrator application; Vite production build and separate Nginx hosting container |
| [main.js](../frontend/src/main.js) | CBE wizard, question editing, draft files, proctoring and review interactions |
| [api-client.mjs](../frontend/src/lib/api-client.mjs) | Request helpers, authenticated draft encryption and movement reminder speech |
| [main.css](../frontend/src/styles/main.css) | White and sky-blue theme, readable typography and responsive layout |

## Common updates

**Change detection sensitivity:** edit named thresholds near the top of
`face_analysis.py`, then add a focused test in `tests/test_ai_rules.py` and
rerun a representative labelled evaluation. Examples include gaze ratios,
head angles, mouth aspect ratio and event cooldowns. A threshold change is
not evidence of improved accuracy until measured.

Head/gaze/mouth results are neutral observations, never scored offenses.
`effective_scoring_config` in `api_models.py` neutralizes legacy movement
point overrides. Observation records use the reserved `observation_` prefix,
zero points, and a separate 30-second sampling cooldown. Keep live
observations independent of event persistence and scoring. Context regressions
live in `tests/test_context_rules.py`. Exam room, writing and book permissions
are configurable through the existing admin scoring APIs and local test UI.

**Change points for an exam:** your platform backend team can call the
admin scoring endpoints. Default values live in `api_models.py`. Do not edit
unrelated detection thresholds merely to change scoring.

**Add a detection:** implement it in `face_analysis.py` or
`object_detection.py`, define its scoring fields and response fields in
`api_models.py`, map its state/evidence in `session_api.py`, then update
the integration guide and tests. Describe any new camera/model limitations.
Visual detector hits must enter `VisualProposal`, not the scored event log.
VLM-supported types and required visible facts are explicitly mapped in
`visual_proposals.py`; unknown/identity claims require human review. Never
approve proposals using a general model assessment or unrelated later frames.
Verification regressions are in `tests/test_visual_verification.py`.

**Change API inputs/outputs:** edit `api_models.py` and `session_api.py`.
Update `INTEGRATION.md` before teammates adopt the change. Keep service admin
keys separate from candidate tokens.

**Change database records:** edit `data_models.py` and add an Alembic revision
under `alembic/versions`. Do not rewrite a migration already applied to a
shared/staging/production database. Back up and test an upgrade first.

**Change service settings:** edit your ignored `backend/.env` locally,
and the deployment secret/config store in production. Public examples go in
`.env.example`. Never put real keys, candidate photos or evidence into Git.

## Run checks

From `backend`:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/check_readiness.py --output ../reports/backend/production-readiness.json
```

Measure detection on lawful labelled data using
`scripts/evaluate_ai.py manifest.json --output evaluation.json`. Keep private
datasets in ignored `backend/datasets/`. Share only approved aggregate reports.

## Helpers

- `scripts/setup_local.py`: creates missing local settings without printing secrets.
- `scripts/check_readiness.py`: runs automated regressions and writes their report.
- `scripts/evaluate_ai.py`: measures detection results against labelled frames.
- `scripts/encrypt_old_evidence.py`: converts indexed legacy JPEG evidence to encrypted files.

The maintained CBE interface lives in `frontend/`, and the Python API lives in
`backend/`. Legacy LMS code remains in the external archive; enrollment,
student login, attempts and grading still need a platform implementation.
