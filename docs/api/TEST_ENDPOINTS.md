# Try the API

Base URL: `https://dewv42evtpuvi.cloudfront.net`

## Postman

1. Import `floor9.postman_collection.json` and `floor9.postman_environment.json`.
2. Select **Floor9 AWS — local values** as the active environment.
3. Set `api_key` to `PROCTOR_API_KEY` from AWS Secrets Manager in `us-east-1`,
   secret `ai-proctor-staging/runtime`. Keep it in your local/private Postman values.
   The exported files contain no credentials. Do not share an environment after
   adding credentials, session tokens, or private exam responses.
4. Send individual requests in the workflow order below. All 85 documented HTTP
   operations are included, with example bodies generated from the API schema.
   Replace sample identifiers and fields with the test data required by each flow.

Start with **GET /health/ready**, **GET /capabilities**, **GET /vlm/status** and
**GET /exam-attempts/default-policy**. Requests with successful responses have
Postman assertions; a rejection or unavailable dependency is not counted as success.

### Camera/proctoring workflow

Set `allow_writes=true` in the environment, then send these requests individually:

1. **POST /sessions** — creates a synthetic learner session. Its test script saves
   `session_id` and `session_token` automatically.
2. **POST /sessions/{session_id}/frame-challenge** — saves `frame_challenge`.
3. **POST /sessions/{session_id}/analyze-frame** — choose a JPEG/PNG in Body →
   form-data → `frame`. Capture the image after requesting the challenge. Send
   within 30 seconds; each upload needs a fresh challenge.
4. **GET /sessions/{session_id}** and **GET /sessions/{session_id}/events**.
5. Try telemetry, manual observations and review actions on this test session.
6. **POST /sessions/{session_id}/end** when finished. Set `allow_delete=true`
   only when ready to send **DELETE /sessions/{session_id}** for this test session.

The collection also supports these explicit environment switches:

| Variable | Enables |
|---|---|
| `allow_writes` | Non-GET requests; defaults to false |
| `allow_settings_changes` | Saving scoring/default-policy settings or course curricula; defaults to false |
| `allow_ai_calls` | Hosted generation and PDF/text embedding requests; defaults to false |
| `allow_delete` | Deleting the selected session; defaults to false |
| `allow_key_management` | Creating, rotating or revoking managed API keys; also requires `allow_writes`, defaults to false |

Disabled operations are skipped by the request's pre-request script. Reading
settings is always available. Shared settings affect future activity, so use the
isolated suite below to experiment with every setting without changing AWS rules.

For managed integration keys, see [API_KEYS.md](API_KEYS.md). Key-management
requests require a manager/operator credential in `api_key`. Successful writes
save only `key_id` and `key_version` in Postman; the newly returned secret is not
automatically substituted for your manager credential. Store that secret privately
on the integration server. Never share a populated environment or saved responses.

### Exam generation and controlled attempts

For direct text generation, enable `allow_ai_calls` and send **POST /exams/generate**.
This may incur provider usage charges. The response is saved as `exam_draft` for
**POST /exams/validate-draft**. Direct text generation does not save an exam for
controlled delivery.

The `/knowledge/*` generation, PDF and indexing operations need Qdrant and the
matching embedding configuration. Use **GET /knowledge/status** and
**POST /knowledge/connection-check** to check the deployed configuration.

For platform lesson text, enable `allow_writes` and `allow_ai_calls`, then send
**PUT /knowledge/lessons** with the course ID, lesson ID, title and full text.
This replaces that lesson's previous indexed content, including any PDF sources
tagged with those same IDs. Retry the same body to check stable document IDs;
change the text to test a replacement using a synthetic course. Text ingestion
must be enabled in the backend. No PDF is required.

Next send **PUT /knowledge/learners/{candidate_id}/progress** with the full set
of verified completed courses/lessons, then create a generation job. Content
sync alone does not mark any learner complete. See `../COURSE_KNOWLEDGE.md` for
the integration contract and limits.

For controlled delivery, first obtain a saved course exam and set `exam_id`.
Read **GET /exam-attempts/default-policy**, then **POST /exam-attempts**; the
collection saves the attempt ID and learner token. Send a valid one-face camera
check before **POST /exam-attempts/{attempt_id}/start**. The replacement UI must
provide real monitoring state, heartbeats and signals; JSON examples alone cannot
establish camera availability or monitor the browser. Use answer saves and submit
requests after starting. Already-issued exams retain their original rules.

If the issued policy has `second_camera_required: true`, use the QR phone-camera
workflow in [SECOND_CAMERA.md](../SECOND_CAMERA.md) before starting. The collection
captures `pair_id`, `camera_code`, `camera_token` and `camera_challenge` from their
responses and uses the phone-only headers on `/second-cameras/*`. Choose a new
random `camera_claim_id` for each phone. SDP examples are placeholders: actual
WebRTC offers/answers must come from a browser. Use the exam page for a complete
permission, QR and video test; Postman cannot provide those browser behaviors.

`/demo-exams/*` is a development-only flow, disabled on AWS.

### WebSockets

Create a separate WebSocket request in Postman:

```text
wss://dewv42evtpuvi.cloudfront.net/ws/sessions/{{session_id}}
```

Set the `Origin` header to `https://dewv42evtpuvi.cloudfront.net`. Immediately send:

```json
{"type":"authenticate","session_token":"{{session_token}}"}
```

After `authenticated`, send the plain text `ping`; expect `pong`. The organization
feed is `/ws/proctor`, authenticated with `{"type":"authenticate","api_key":"{{api_key}}"}`.
Credentials must not appear in the URL. If Postman sends a different Origin, use
the deployed origin above; another browser UI's actual origin must be allowed by
the backend's CORS/origin configuration before integration.

## Browser alternative

Open `https://dewv42evtpuvi.cloudfront.net/docs`, expand an endpoint, choose
**Try it out**, enter the required headers/body and select **Execute**. You need
to pass credentials and reuse returned IDs yourself. Do not use a real learner
session when trying deletion, identity reset, termination or token rotation.

## Isolated automated checks

From the repository root in PowerShell:

```powershell
.\backend\.venv\Scripts\python.exe backend/scripts/check_endpoints.py --output reports/endpoint-coverage.json
```

This uses a temporary SQLite database, synthetic credentials and test-specific
mocked hosted AI/Qdrant responses. It never uses the AWS database or real students.
The report distinguishes routes exercised, successful responses and rejection
responses, and lists both WebSocket routes. It does not certify hosted provider
connectivity or real-world detection accuracy.

Regenerate the Postman files after updating `backend/openapi.json`:

```powershell
.\backend\.venv\Scripts\python.exe backend/scripts/export_postman.py
```
