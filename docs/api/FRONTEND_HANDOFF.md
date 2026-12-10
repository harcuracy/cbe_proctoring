# Floor9 backend API handoff for frontend developers

Updated 10 December 2026. Use this contract to build a replacement learner UI and
administrator dashboard against the deployed backend. It covers all 85 HTTP
operations in the exported OpenAPI schema, the operational metrics route, and
both WebSocket feeds. Development-only routes are identified separately.

Build your own admin UI, learner exam UI and phone-camera pairing page. None of
these interfaces has to reuse the supplied Floor9 HTML, CSS, routing or framework.
The integration contract is the backend API and WebSocket feeds below.

The current AWS host is an engineering staging deployment. Its backend is
available for integration and synthetic/approved testing; deployment health is
separate from production approval and measured detector accuracy.

## Connection and credentials

HTTP base URL:

```text
https://dewv42evtpuvi.cloudfront.net
```

WebSocket base URL:

```text
wss://dewv42evtpuvi.cloudfront.net
```

Append the paths below directly; there is no `/api` prefix. Responses are JSON
unless a route returns an image, website HTML, or metrics text.

Live interactive reference: [Swagger API docs](https://dewv42evtpuvi.cloudfront.net/docs).
Live schema: [OpenAPI JSON](https://dewv42evtpuvi.cloudfront.net/openapi.json).

Operators can create, rotate and revoke integration keys in the supplied
[API keys page](https://dewv42evtpuvi.cloudfront.net/#keys). It requires an existing
operator credential or `keys:manage` access; it does not offer public key issuance.
See [API key management](API_KEYS.md) for permissions and server integration.

## What to build for the admin UI

The admin UI talks to your platform server. That server authenticates the actual
administrator, checks their permissions, and calls this API using its private
admin key. A framework server route or an existing platform backend can provide
this layer. The shared admin key is not an administrator login session.

| Admin screen or action | Backend routes to connect |
|---|---|
| Sessions dashboard and monitoring details | `GET /sessions`, `GET /sessions/{session_id}`, `GET /sessions/{session_id}/events`; relay `/ws/proctor` updates through the platform server. |
| All default exam rules, warning/detection points, room permissions and auto-submit limits | `GET` and `PUT /exam-attempts/default-policy`; detector settings go in `policy.detection_rules`. Read `/sessions/scoring-config` for initial fallback values. |
| Shared standalone-session detector defaults and session overrides | `GET` and `PUT /sessions/scoring-config`; use `/sessions/{session_id}/scoring-config` for per-session overrides. Issued exam detection overrides take priority. |
| Course content and verified learner progress | `/knowledge/lessons`, `/knowledge/pdf`, `/knowledge/learners/{candidate_id}/progress`. |
| Generate exams and show generation progress | `POST /knowledge/generation-jobs`, `GET /knowledge/generation-jobs/{job_id}`; batch/list routes are available. |
| List, inspect and issue saved exams | `GET /knowledge/exams`, `GET /knowledge/exams/{exam_id}`, `POST /exam-attempts`. Keep answer keys private. |
| Review detector flags and evidence | Session `/visual-proposals`, proposal `/snapshot` and `/review`, event `/snapshot`, session `/review`, and `/audit`. |
| Inspect the extra phone-camera image | `GET /exam-attempts/{attempt_id}/second-camera/frame`. |
| Optional manually requested AI review | `/vlm/status` and session `/vlm-reviews` routes. No automatic call per frame or detector flag. |
| End monitoring or manage candidate access | Session `/end`, `/rotate-token`, `/reset-identity` and `/enroll-face`, subject to the administrator's permissions. |

The route inventory later in this handoff specifies the HTTP method, request
shape and access requirement for each operation, including destructive actions.

## What to build for the exam UI

The learner UI receives only the assigned attempt's scoped session token from
your platform server. It can call Candidate routes directly when its origin is
allowed, or through an appropriately authorized platform proxy.

| Exam screen or behavior | API or browser work required |
|---|---|
| Open the learner's assigned exam | `GET /exam-attempts/{attempt_id}`; show policy and setup deadline before questions are released. |
| Laptop equipment checks | Browser camera/microphone permission, live-track checks, desktop support, and front-camera `/frame-challenge` then `/analyze-frame`. |
| Phone QR setup | Attempt `/second-camera/pair`, status polling, locally rendered QR, a phone page implementing `/second-cameras/*`, and laptop `/second-camera/confirm`. |
| Start and display questions | Enter fullscreen, send `/start`, then render the returned `exam` according to each question type. |
| Timer and monitoring | Use server deadline/time; keep `/heartbeat` and primary-camera uploads running throughout the exam. |
| Voice warnings | Implement local voice activity classification in the browser and send `voice_activity` through `/signals`. The backend has no microphone-stream endpoint. |
| Focus and fullscreen warnings | Use browser listeners, lock editing during interruptions, send `attention_lost` / `attention_restored` through `/signals`, and report real heartbeat state. |
| Head and gaze warnings | Continue uploading primary-camera frames; the backend applies enabled sustained-direction rules. Do not invent client `head_turn` or `gaze_away` signal kinds. |
| Save and submit answers | `PUT /answers` and `POST /submit` under the attempt, using the complete answer map, stable client ID and current revision. |
| Show warnings and final state | Read returned counters, `latest_policy_warning`, `status`, `ended_reason`; stop capture and polling on terminal state. |

There is no single “start all proctoring” API that replaces this browser work.
Keep camera capture, local voice detection, QR rendering, WebRTC, focus listeners,
permissions and media shutdown in your own UI. The server validates requests,
analyzes images, persists state/evidence and enforces its configured attempt rules.

## Use your own routes and phone page

The response fields `candidate_url: "/exam.html"` and
`camera_path: "/camera.html#pair=...&code=..."` are convenience links for the
supplied UI. They do not require your new frontend to use those pages.

For exam delivery, open your own learner route after authenticating the learner
and supplying their authorized attempt ID and scoped token privately. For phone
pairing, read `pair_id` and the `code` fragment from the returned pairing data,
then construct a link to your own HTTPS phone page. Preserve the pairing values
and expiry, remove the fragment after reading it, and implement the Camera
credential routes listed below. Never put the candidate session token or admin
key into the QR. Your phone page requests its own explicit camera permission.

The phone interface can be a small mobile page within the same frontend project.
Add both the exam/admin origin and any different phone-page origin to the backend
allowlist. REST requests still target the API base, irrespective of your UI routes.

The surrounding platform supplies user/admin login, learner enrollment and
authorization, delivery of candidate access, and the learner results page.
The backend supplies objective/gap marking and module performance reports;
the platform supplies reviewed theory/coding marks and controls result release
and retake eligibility. Academic marks remain separate from proctoring points.

## Credential requirements

| Access label | Header | Where it belongs |
|---|---|---|
| Public | None | Browser or platform server. |
| Admin | `X-API-Key: <ADMIN_KEY>` | Your trusted platform server only. The admin UI calls your own authenticated server, which authorizes the reviewer and forwards the request. |
| Candidate | `X-Session-Token: <SESSION_TOKEN>` | The assigned learner's browser, scoped to one proctoring session and its exam attempt. |
| Camera | `X-Camera-Token: <CAMERA_TOKEN>` | The paired phone page only; cannot read exam questions or submit answers. |
| Candidate or Admin | Either credential above | Candidate reads their own data; platform server performs authorized administrative reads. |

Do not embed the admin key, Gemini/OpenAI keys, Qdrant keys, or encryption keys
in frontend code or public build variables. There is no learner login or reviewer
login endpoint here: the surrounding platform owns those accounts and access
checks. Organization scope follows the admin key; client-supplied candidate IDs
are not proof of identity. Send one appropriate credential type per request.
OpenAPI defines `AdminApiKey`, `CandidateSessionToken` and `PairedCameraToken`
security schemes. Swagger's **Authorize** dialog supplies the appropriate header.
`AdminApiKey` accepts either an unrestricted operator environment key or a managed
integration key. Each managed-key operation also requires its documented
`x-required-permission` (or `*`). A key is for a server integration, not a website
user login; your platform still checks learner ownership and staff roles.
Alternative entries mean **either** credential is sufficient, not both. Select
one appropriate credential per request; challenge headers remain separate.

### Provisioning access and issuing candidate tokens

1. The backend operator provisions a distinct private key for each organization
   in `PROCTOR_ADMIN_KEYS`; the default organization can use `PROCTOR_API_KEY`.
   The deployed service reads these from its private runtime configuration.
   There is no public signup or administrator login. An authorized operator can
   use `POST /api-keys` to create managed keys for individual integrations.
2. Transfer the organization's admin key privately to the operator of your
   platform server and store it in that server's secret store. This key is not
   a Gemini/OpenAI key. Never put it in public build variables, browser storage,
   analytics, chat, URLs or the shared Postman export.
3. Your platform authenticates its administrator and checks permissions before
   forwarding admin operations. Before issuance, verify that the saved exam and
   candidate ID belong to the authenticated learner and organization. Knowing
   a candidate ID is not authorization.
4. Your server sends `POST /exam-attempts` with `X-API-Key` and the issuance body.
   Its **201 `AttemptIssued`** response includes `attempt_id`, `session_id`,
   `session_token`, `candidate_id`, `candidate_url` and `setup_deadline`.
5. Persist the assignment/attempt/session mapping on your platform server and
   deliver only the assigned learner's scoped token through your authenticated
   HTTPS application. The candidate browser sends `X-Session-Token` for candidate
   operations. It does not call the admin issuance endpoint.

Candidate tokens are returned at issuance and are not returned by ordinary state
reads. A token is not a learner account login. The controlled token lifetime is
exam duration plus 75 minutes from issuance, with a separate 15-minute setup
deadline; this does not extend the exam deadline. Standalone sessions instead use
the operator's `TOKEN_TTL_SECONDS` (default four hours). Admin token rotation
returns a replacement token, invalidates the old token and its phone-camera
binding, and does not restart a controlled exam. The platform must arrange secure
replacement delivery. Reissuing the same saved exam returns 409; keep the initial
response rather than blindly retrying issuance.

A different frontend domain must be added to the backend's `CORS_ORIGINS` before
browser integration, including its exact scheme and port. The same origin check
applies to WebSockets. Browsers set the Origin header themselves. Camera,
microphone and fullscreen require an appropriate secure browser context; use
HTTPS and current desktop Chrome or Edge for controlled exams.

### Primary-camera routing and browser policy

The intended candidate path is **learner browser → proctoring API** using its
scoped token. The platform server handles issuance and other privileged calls;
it does not need to relay every image. First request `/frame-challenge`, then
capture the new JPEG/PNG and upload multipart `frame` with `X-Frame-Challenge`.
The microphone voice detector runs on the learner's device; raw microphone audio
is not uploaded by this API. Phone-camera uploads use their separate camera
credential and challenge.

Give the backend operator the exact UI origin, including scheme and any port, to
allow in `CORS_ORIGINS`; an unapproved origin will fail browser access. Origin
checks are not a substitute for authentication. If the frontend's CSP restricts
outbound connections, merge the API origin into its existing `connect-src`
directive, plus the `wss:` origin if using WebSockets. For this staging host the
relevant sources are `https://dewv42evtpuvi.cloudfront.net` and
`wss://dewv42evtpuvi.cloudfront.net`. Preserve the rest of the frontend's CSP.
Authorized image previews should use authenticated fetches and blob URLs rather
than credentials in image URLs.

A server relay is also possible, but it adds image traffic and latency to your
platform. It must bind requests to the authenticated learner, preserve candidate
scope and challenge handling, and avoid logging image bodies/tokens. Proxy/IP
aggregation also affects the IP limiter described below. The admin key still
does not belong in the candidate browser.

## Identifiers and response handling

| Identifier | Meaning |
|---|---|
| `candidate_id` | Your platform's learner identifier. |
| `exam_id` | A saved generated exam assigned to that candidate. |
| `attempt_id` | The controlled attempt created when an exam is issued. |
| `session_id` | Numeric proctoring session ID; returned by attempt issuance. |
| `client_id` | Browser-generated UUID, kept stable across that attempt's reloads. |
| `event_id` | UUID for idempotent attempt signals; event-log IDs are separate numeric IDs. |
| `pair_id` | Phone-camera pairing ID. |
| `job_id`, `proposal_id`, `review_id` | Generation job, detector proposal, or optional AI review ID. |

Use actual returned IDs, never sample IDs from this handoff. JSON requests use
`Content-Type: application/json`. For multipart uploads, let the browser supply
the Content-Type and boundary. Many list routes accept `limit` and `offset`;
saved-exam lists also accept `candidate_id`, and session lists accept `status`.
Parameter constraints, credential requirements, documented errors and available
response schemas are in [openapi.json](../../backend/openapi.json). Attempt
issuance/state, camera-token issuance and generation-job responses have named
schemas. Some ancillary setup/status/pairing responses remain freeform objects;
use their workflow descriptions/examples rather than assuming every response
has a generated SDK type. Evidence-image responses are documented as binary JPEG.
Use JSON numbers/booleans rather than their string equivalents. Strict request
models reject unknown properties; do not post an entire response back to a route
that expects a smaller request body.

Errors normally contain `detail`, which can be a string or validation array:

| HTTP status | Frontend behavior |
|---|---|
| `200`, `201`, `202` | Read the response state. `201` creates a resource; `202` queues work and is not a completed result. |
| `400`, `415`, `422` | Show the validation or media error and correct the request. |
| `401`, `403` | Credential expired/invalid, missing authentication, or insufficient permission. |
| `404` | Resource is absent, hidden by organization scope, or a development-only route is unavailable. |
| `409` | Refresh state and resolve the conflict. Examples: stale answers/policy, used QR, invalid frame challenge, ended attempt, or missing monitoring. |
| `413` | Reduce uploaded bytes or image dimensions. |
| `429` | Honor `Retry-After`; avoid tight retry loops. |
| `502`, `503` | Provider/dependency failure or unavailable capacity; show a retry state and respect any retry delay. |

Some attempt writes return HTTP 200 with an already-closed attempt. Always inspect
`status`, `answer_revision` and returned `answers` before displaying “saved”.

### Limits, retries and request tracing

These are **implementation defaults**, not a statement of the live deployment's
quota or throughput. The service operator must confirm actual configuration and
proxy behavior before integration/load testing. OpenAPI operations include
`x-rate-limits` with default/configurable values and limiter scope.

| Operation or traffic | Limit and scope |
|---|---|
| Most HTTP requests | Default 600/minute per client IP observed by the service; `REQUESTS_PER_MINUTE`. `/`, `/health/live` and `/health/ready` are exempt from this counter. |
| Primary `/analyze-frame` | Also default 120/minute per credential; `FRAMES_PER_MINUTE`. |
| Attempt `/signals` | Also 60/minute per attempt. |
| QR pair / claim | Also 5/minute per attempt for pairing; 10/minute per pair for claims. |
| Phone challenge / frame | Also 30/minute and 20/minute respectively per pair. |
| WebRTC offer / answer | Also 10/minute each per pair. |
| `/exams/generate`, `/knowledge/generate-exam` | Each has a separate 5/minute organization counter. |
| PDF ingestion / lesson sync | Also 2/minute and 20/minute respectively per organization. |
| Queued generation | Maximum 5,000 pending/running jobs per organization; batch size 100. Queue-full 429 uses a 30-second retry delay. Other request limits still apply. |
| Optional AI review | Default 60-second per-session admission cooldown and 100 pending/running reviews across the service database; configurable. Cooldown/full/buffering can return 409; disabled/unconfigured returns 503. |
| WebSocket connections/messages | 30 connection attempts/minute per observed IP; 120 messages/minute per authenticated principal; additional connection-capacity limits can close a feed. |

HTTP minute limits use fixed windows and shared Redis counters on a multi-replica
deployment. They are not per-student allowances: NAT, a platform relay or proxy
configuration can combine many students under one observed IP. Confirm the
forwarded-client-IP/trusted-proxy setup and load-test it; do not assume that
setting a large limit creates inference capacity. No remaining-quota headers
or guaranteed per-student request budget are currently supplied.

On 429, use `Retry-After` when present (current HTTP limiters return seconds).
Otherwise use bounded backoff. Retry only appropriate operations: GETs are safe;
reuse the same `event_id` for a retried attempt signal and `request_key` for a
generation job. For a 409, refresh and reconcile first. Do not blindly replay
non-idempotent issuance or manual scoring writes. A failed/expired frame challenge
needs a fresh challenge and freshly captured image. HTTP 202 means queued work,
not a completed exam or final result.

Normal application responses include `X-Request-ID`. Cross-origin responses
expose `Retry-After` and `X-Request-ID` so browser JavaScript can read them. Include
the request ID, HTTP status and operation in support reports; exclude credentials,
image bodies and marking guides. Proxy/host failures can return HTML/text rather
than the normal `{ "detail": "reason" }` JSON; 422 validation uses a detail array.

### Webhooks and synchronization

There is **no webhook registration, outbound result callback or delivery-retry
contract**. Poll `GET /knowledge/generation-jobs/{job_id}` until `completed` or
`failed`, with bounded backoff (for example 2–10 seconds) and a client timeout.
Retrieve the completed private assignment on your server using its `exam_id`.
Session WebSockets provide monitoring updates, with reconnect/resync through HTTP.
They are not a durable generation-result webhook. A platform scheduled job can
reconcile saved attempt/review states, but must not replace the live candidate
heartbeat, monitoring or answer-save loops. After closure, read the performance
endpoint below. It marks objective/gap answers automatically; answered theory
and coding questions remain pending until reviewed marks are supplied.

## Managed API keys and scoped permissions

Use a separate managed key for each integration server or development team.
The organization operator uses its existing environment key to create them;
managed key managers need `keys:manage` and cannot grant permissions or a lifetime
beyond their own. These keys do not replace your website's user login or role checks.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api-keys/permissions` | Read supported permission names, descriptions and HTTP operations. |
| POST | `/api-keys` | Create `{name, permissions, expires_at?}`. Returns 201 with `key` metadata and the raw `api_key` **once**. |
| GET | `/api-keys` | List this organization's key metadata, including revoked/expired keys, with `limit`, `offset`, `has_more`. Never returns secrets or stored hashes. |
| POST | `/api-keys/{key_id}/rotate` | Supply `{expected_version, overlap_seconds?}`. Returns a replacement secret once; the old key works for at most the overlap (default 300 seconds, maximum 86400). |
| POST | `/api-keys/{key_id}/revoke` | Supply `{expected_version}` to permanently disable one managed key. Does not disable other integrations or independently issued candidate/camera tokens. |

All five routes require `keys:manage` (or an unrestricted operator key). HTTP
requests with expired/revoked/invalid keys return 401; a valid key missing the
required permission returns 403. Every protected HTTP operation documents its
managed-key requirement as `x-required-permission`. Managed keys fail closed if
a future operation lacks a permission mapping. WebSocket monitoring requires
`sessions:read`; `/metrics` requires `operations:read`.

See [API_KEYS.md](API_KEYS.md) for payloads, example grants, safe handover,
delegation, rotation, revocation and differences from website JWT authentication.

### Privacy references and launch decisions

`privacy_notice_version` is the identifier/version of the real proctoring notice
shown to that learner. `lawful_basis_reference` points to the institution's actual
approved assessment-processing record. Use real references supplied by the
responsible policy owner, not sample strings from Postman. For example, a notice
could be identified as `proctoring-notice-v2`; the matching document must actually
exist and describe the enabled workflow. These fields record references, not
consent verification, legal approval or an age check.

Read [Data handling and outstanding product decisions](DATA_HANDLING.md) with your
platform/policy team. This covers camera-derived scores, optional identity and
hosted AI, retention boundaries, employer access and under-18 handling. The API
currently has no age/guardian authorization workflow. Do not promise that camera
data is never scored: enabled camera warnings and human-reviewed detections can
produce proctoring points and configured closure, while academic marks remain
unchanged. A promise of no employer sharing requires access restrictions in the
platform and operating agreement; there is no employer-specific authorization
role in this service.

## Main learner workflow

1. The platform server syncs lesson text/PDFs and verified study progress, then
   generates a saved exam. These are Admin operations.
2. The server reads default exam policy and issues the saved exam using
   `POST /exam-attempts`. Do not also create a separate `/sessions` resource:
   issuance already creates the linked proctoring session.
3. Deliver `attempt_id`, `session_id` and the returned candidate `session_token`
   privately to the correct logged-in learner. Store the token only as needed
   for their attempt; keep tokens out of query strings, analytics and logs.
4. The browser gets attempt state. `exam` is null until preflight succeeds.
   Show the returned immutable policy and ask the learner to acknowledge it.
5. Get explicit camera/microphone permission. Obtain a front-camera challenge,
   capture a frame, and upload it. Exactly one visible face and a recent frame
   are required before starting. Identity enrollment is a separate admin process.
6. If `policy.second_camera_required`, complete QR pairing, receive a fresh phone
   image, and confirm the desk view from the same `client_id` before starting.
7. Enter fullscreen and send `/start` with real monitoring state. The backend
   binds the client, starts its deadline, and releases questions.
8. Keep heartbeats running about every 4 seconds and front-camera analysis about
   every 3 seconds. Capture a new image after each new frame challenge. Implement
   local voice activity detection and browser focus/fullscreen listeners.
9. Autosave the complete answer map with the current revision. Send signals with
   stable event IDs for retries. Resync state after conflicts or reconnects.
10. Submit the current answer map and revision. Stop camera/microphone tracks,
    peer connections, timers and listeners when the attempt ends.

The setup window is 15 minutes. The exam duration starts on successful `/start`.
Use `deadline` with `server_time` to account for clock differences; reloading must
not restart or extend the timer. Required monitoring faults lasting 15 seconds,
or a missing heartbeat for 30 seconds, can close the attempt for review. The
timer continues during interruptions. Lock answers while monitoring is missing.

## Controlled exams and default policy

| Method | Path | Access | Purpose and request |
|---|---|---|---|
| GET | `/exam-attempts/default-policy` | Admin | Read organization-wide default exam rules and optimistic `version`. |
| PUT | `/exam-attempts/default-policy` | Admin | Save `{policy, version}` using the current version. Affects future attempts; stale versions return 409. |
| POST | `/exam-attempts` | Admin | Issue a saved exam. Body: `exam_id`, `candidate_name`, `privacy_notice_version`, `lawful_basis_reference`, and optional `policy` or `default_policy_version`. Returns candidate access and setup deadline. |
| GET | `/exam-attempts/{attempt_id}` | Candidate or Admin | Read attempt state, policy, counters, answers and server time. Questions are withheld before start. Admins can also read archived attempts. |
| POST | `/exam-attempts/{attempt_id}/start` | Candidate | Start after preflight. Body: `MonitorState` below. The client ID becomes bound to this attempt. |
| POST | `/exam-attempts/{attempt_id}/heartbeat` | Candidate | Report current monitoring health using the same `MonitorState`. Returns authoritative attempt state. |
| POST | `/exam-attempts/{attempt_id}/signals` | Candidate | Report `{client_id, event_id, kind}`. Kinds: `voice_activity`, `attention_lost`, `attention_restored`. Retries reuse the same event ID. |
| PUT | `/exam-attempts/{attempt_id}/answers` | Candidate | Save `{client_id, answer_revision, answers}`. The full map replaces previous answers. |
| POST | `/exam-attempts/{attempt_id}/submit` | Candidate | Save the same answer-body shape and close the active attempt. Read academic marks separately through the platform-server performance endpoint. |

Example issuance body; replace the sample version with the one actually read:

```json
{
  "exam_id": "<SAVED_EXAM_ID>",
  "candidate_name": "Test learner",
  "privacy_notice_version": "your-notice-version",
  "lawful_basis_reference": "your-approved-processing-reference",
  "default_policy_version": 0
}
```

The returned access has this shape; all values here are placeholders:

```json
{
  "attempt_id": "<ATTEMPT_ID>",
  "session_id": 123,
  "session_token": "<SESSION_TOKEN>",
  "candidate_id": "<CANDIDATE_ID>",
  "candidate_url": "/exam.html",
  "setup_deadline": "<UTC_TIMESTAMP>"
}
```

`MonitorState` for `/start` and `/heartbeat`:

```json
{
  "client_id": "11111111-1111-4111-8111-111111111111",
  "desktop": true,
  "camera": true,
  "microphone": true,
  "fullscreen": true,
  "visible": true,
  "voice_monitor_ready": true
}
```

Those booleans are an example shape, not values to hardcode. Derive them from
the actual browser, live media tracks, fullscreen/focus state and voice detector.
Microphone availability is required even when voice warnings are disabled.
Maintain a stable client UUID and prevent duplicate exam tabs where supported.

Example objective answer save:

```json
{
  "client_id": "11111111-1111-4111-8111-111111111111",
  "answer_revision": 1,
  "answers": {"q1": 0, "q2": 2}
}
```

Use actual question IDs and the revision returned by the previous response.
Objective answers are zero-based option indexes 0–3. Theory, fill-in-gap and
coding answers are strings. Serialize saves; on 409, fetch the current state
and reconcile unsaved edits. Keep answers acknowledged by the server distinct
from edits still waiting to save.

Attempt states include `ready`, `active`, `submitted`, `timed_out`,
`policy_stopped` and `expired`. Show `ended_reason` and stop monitoring when
terminal. The attempt's `violation_score` is the combined proctoring total:
enabled voice/focus/head/gaze warning points plus human-reviewed event points.
`reviewed_violation_score` shows the reviewed-event portion. Neither field
deducts academic marks. The session's `suspicious_score` is a separate review-risk
total and must not be used as the controlled attempt's submission threshold.

Human acceptance through the visual-proposal review endpoint, manual incidents
and eligible administrator event point edits contribute while the attempt is
active. Pending detections and VLM-only support do not auto-submit. VLM-supported
proposals require explicit human acceptance to contribute; editing their event
points alone does not accept the proposal. Unreviewed standalone browser reports
do not contribute: use attempt `/signals` for controlled voice/focus warnings.
Neutral observations and heartbeat gaps never contribute.

Event `exam_policy_points` records its contribution (`null` means not included).
Session/frame status includes `exam_reviewed_violation_score`. Repeated proposal
acceptance is deduplicated; rejection or point edits apply only the difference.
Corrections after closure do not reopen the attempt. New contributions require
an active attempt; historical event points are not backfilled automatically.
Refresh attempt state after a human scoring action. When the enabled limit is
reached with `score_limit_action="submit"`, the server returns terminal
`status="submitted"`, `ended_reason="violation_score_limit"` and locks the last
answers acknowledged by the server. Unsaved browser edits are not guaranteed.

Exam policy controls phone-camera requirements; voice/focus/head-turn/gaze
monitoring; points per warning; voice/focus count limits; sustained-visual timing;
and a total-point limit with `stop` or `submit` action. Read the actual returned
policy rather than assuming schema defaults. Issued policies are fixed; editing
default rules never changes an existing attempt. Each saved exam is issued once;
a retake needs a fresh generated exam.

Use optional `policy.detection_rules` for detector points, room/glasses/book
permissions, scratch paper, browser-event scoring, movement reminders and review
alerts. It accepts `ScoringConfigUpdate` fields. The admin Exam rules page saves
all active fields here in the same versioned `PUT /exam-attempts/default-policy`.
At issue these become session overrides, preserving the saved choices if shared
scoring changes later. An explicit per-exam detection field overrides the saved
default; a custom warning policy that omits it retains default detection rules.
Fields absent from both detection objects inherit shared scoring. Without either
object, legacy controlled exams keep individual-room and reminders-off defaults.
An off scoring toggle means zero points, with evidence still available. Movement
reminders, camera interruptions and other neutral observations remain unscored.

## Primary camera and proctoring sessions

| Method | Path | Access | Purpose and request |
|---|---|---|---|
| POST | `/sessions` | Admin | Create standalone proctoring without a controlled exam. Body includes `candidate_id`, `privacy_notice_version`, `lawful_basis_reference`; optional name, external exam ID and `scoring_config`. Returns scoped candidate access. |
| GET | `/sessions` | Admin | List organization sessions; optional `status`, `limit`, `offset`. |
| GET | `/sessions/scoring-config` | Admin | Read organization-wide detector/review scoring and room rules. |
| PUT | `/sessions/scoring-config` | Admin | Update selected shared detector/review settings. Sessions without overrides inherit shared settings; this is separate from immutable attempt policy. |
| POST | `/sessions/check-heartbeats` | Admin | Scan camera/heartbeat gaps across organization sessions; optional `timeout_seconds` query. Normal clients still send controlled-attempt heartbeats. |
| PUT | `/sessions/{session_id}/scoring-config` | Admin | Set selected detector/review overrides for one session, such as `allow_glasses`, `glasses_monitoring_enabled`, `shared_exam_room`, `allow_books` and point values. |
| GET | `/sessions/{session_id}/scoring-config` | Admin | Read that session's effective shared settings plus overrides. |
| GET | `/sessions/{session_id}` | Candidate or Admin | Read latest detector status, scores, review state and recent events. |
| DELETE | `/sessions/{session_id}` | Admin | Delete session access and evidence. Required query: `reason`. Controlled assessment records are retained separately; this is not a full exam-record deletion API. |
| GET | `/sessions/{session_id}/events` | Candidate or Admin | Paginate observations and scored review events using `limit` and `offset`. |
| POST | `/sessions/{session_id}/end` | Admin | End proctoring. A linked active attempt then closes through its state/watchdog checks. |
| POST | `/sessions/{session_id}/enroll-face` | Admin | Multipart `frame` plus `review_reference`; establish an administrator-reviewed reference for subsequent similarity checks. Does not implement liveness. |
| POST | `/sessions/{session_id}/reset-identity` | Admin | Clear the stored identity reference with `{reason}` so an administrator can enroll a replacement. |
| POST | `/sessions/{session_id}/rotate-token` | Admin | Return a replacement candidate session token; old access and phone-camera binding become invalid. |
| POST | `/sessions/{session_id}/frame-challenge` | Candidate or Admin | Get a single-use, 30-second challenge before capturing/uploading the next front-camera frame. |
| GET | `/sessions/{session_id}/events/{event_id}/snapshot` | Candidate or Admin | Read the event's supporting JPEG. Fetch with an auth header, then display a blob URL. |
| POST | `/sessions/{session_id}/analyze-frame` | Candidate or Admin | Multipart `frame` JPEG/PNG plus `X-Frame-Challenge`. Runs local front-camera analysis and returns observations/proposals/status. |
| POST | `/sessions/{session_id}/violation` | Candidate or Admin | Record standalone client-reported browser telemetry as `{violation_type}`. For controlled voice/focus, use attempt `/signals` instead of sending duplicate reports. |
| PATCH | `/sessions/{session_id}/events/{event_id}` | Admin | Adjust `{points, reason}` and optional `description` after review. Neutral observations cannot be converted into penalties. |
| POST | `/sessions/{session_id}/manual-offense` | Admin | Record a reviewed incident with `{description, points}` and optional `event_type`. |
| POST | `/sessions/{session_id}/review` | Admin | `{decision, reason}` where decision is `clear`, `terminate` or `reopen`. Reopening a proctor session does not reset a controlled exam's deadline or reopen a terminal attempt. |
| GET | `/sessions/{session_id}/audit` | Admin | Paginate administrator and access audit records. |

Standalone `violation_type` values are `tab_switch`, `window_minimized`,
`fullscreen_exit`, `focus_lost`, `clipboard_attempt`, `multiple_monitors`,
`split_screen`, `devtools_attempt` and `background_audio`. These are client reports,
not trusted proof that a browser can detect each condition reliably.

Frame analysis can return `face_count`, `phone_detected`, `book_detected`,
`camera_obstructed`, `glasses_detected`, `glasses_detection_status`, head/eye
observations, identity fields, `visual_proposals`, `observations`, counters and
review state. Display uncertain/unavailable/null values as such. Glasses
detection does not distinguish ordinary glasses from smart glasses. Single-frame
gaze/head/mouth observations do not establish misconduct or concentration.

Phone, book, glasses and additional-face visual proposals require evidence
review before their review points are accepted. Neutral observations have zero
points. Controlled, sustained head/gaze warnings are a separate opt-in policy
mechanism. The replacement frontend must implement local voice activity
classification; uploading images alone does not detect audio. Keep microphone
audio on the device rather than posting it to this image API.

Example candidate upload; capture `frameBlob` after getting the challenge:

```js
const API_BASE = 'https://dewv42evtpuvi.cloudfront.net';
const headers = {'X-Session-Token': sessionToken};
const challengeResponse = await fetch(
  `${API_BASE}/sessions/${sessionId}/frame-challenge`,
  {method: 'POST', headers}
);
if (!challengeResponse.ok) throw new Error('Camera challenge unavailable');
const {challenge} = await challengeResponse.json();
const frameBlob = await captureCurrentFrameAsJpeg(); // implement from live video
const form = new FormData();
form.append('frame', frameBlob, 'frame.jpg');
const result = await fetch(`${API_BASE}/sessions/${sessionId}/analyze-frame`, {
  method: 'POST',
  headers: {...headers, 'X-Frame-Challenge': challenge},
  body: form
});
if (!result.ok) throw new Error(`Frame upload rejected (${result.status})`);
const analysis = await result.json();
```

Use one upload at a time per camera. A front-camera challenge is not a
phone-camera challenge. Defaults bound primary uploads to 2 MiB and 2,073,600
pixels; compress/downsize frames. Obtain a new challenge after rejection/expiry.

## QR phone camera and WebRTC

| Method | Path | Access | Purpose and request |
|---|---|---|---|
| POST | `/exam-attempts/{attempt_id}/second-camera/pair` | Candidate | Create/replace pairing with `{client_id}`. Returns `pair_id`, `camera_path`, status and a two-minute expiry. Replacing revokes the previous phone. |
| GET | `/exam-attempts/{attempt_id}/second-camera` | Candidate or Admin | Poll pairing status, freshness, confirmation, ICE servers and phone SDP offer. |
| POST | `/second-cameras/{pair_id}/claim` | Pairing code | Phone sends `{code, claim_id}` to redeem the QR for a camera-only token and ICE settings. No candidate/admin header. |
| GET | `/second-cameras/{pair_id}` | Camera | Phone polls exam status, confirmation and the laptop's SDP answer. |
| POST | `/second-cameras/{pair_id}/challenge` | Camera | Obtain a single-use image challenge valid for 15 seconds. |
| POST | `/second-cameras/{pair_id}/frame` | Camera | Multipart `frame` plus `X-Camera-Challenge`; upload a fresh desk-camera image about every five seconds. |
| GET | `/exam-attempts/{attempt_id}/second-camera/frame` | Candidate or Admin | Get the latest phone JPEG for preview or authorized review. |
| POST | `/exam-attempts/{attempt_id}/second-camera/confirm` | Candidate | Laptop sends `{client_id}` to confirm a fresh desk view before start. |
| POST | `/exam-attempts/{attempt_id}/second-camera/revoke` | Candidate | Revoke the paired phone's access. |
| POST | `/second-cameras/{pair_id}/offer` | Camera | Phone sends WebRTC `{type: "offer", sdp}` after gathering ICE candidates. |
| POST | `/exam-attempts/{attempt_id}/second-camera/answer` | Candidate | Laptop posts `{type: "answer", sdp}` after gathering ICE candidates. |
| POST | `/second-cameras/{pair_id}/disconnect` | Camera | Phone disconnects and revokes its own access. |

Render your own phone-page link locally as a QR using the returned pairing ID and
secret. If deliberately reusing the supplied phone page instead, resolve the
returned `camera_path` against the API base above. A replacement frontend must
implement its chosen phone route before pointing QR links at its own host.
The pairing secret is in the URL fragment; remove it after the phone reads it.
Generate a random, stable `claim_id` of 32–128 URL-safe characters. One phone can
claim each QR; retries with the same claim ID are idempotent until expiry.

The phone asks for explicit rear-camera permission, not microphone permission.
Keep its page open. Poll status about every two seconds. Desktop receives the
phone offer, creates a peer connection with returned `ice_servers`, adds the
remote offer, and posts its answer. Phone receives the answer on its status poll.
Preserve SDP whitespace/CRLF; descriptions are limited to 32,000 characters.
Gather candidates before posting: there is no separate trickle-ICE endpoint.

Maintain the five-second JPEG uploads even when WebRTC works. They supply server
freshness and a preview fallback. Only the latest encrypted phone image is kept;
desk images are not fed into the front-camera detection/VLM pipeline. A phone
image older than 15 seconds is unavailable. When required, missing phone access
blocks start and answer saves and makes monitoring unhealthy. Show reconnection
and confirmation controls. Stop media and polling when revoked or the exam ends.

Direct WebRTC may need TURN on restrictive networks; the HTTPS photo fallback
works without it. No TURN server is provisioned by the current camera feature.

## Lesson content and saved exam generation

These routes are Admin operations performed by the trusted platform server.
Keep saved private exam responses and answer keys out of learner browser state.

| Method | Path | Purpose and request |
|---|---|---|
| GET | `/knowledge/status` | Read knowledge/vector-store configuration and availability information. |
| POST | `/knowledge/connection-check` | Check Qdrant connectivity and collection compatibility. |
| POST | `/knowledge/question-index/initialize` | Provision/repair the separate used-question index. Administrative setup operation, not an exam-page request. |
| PUT | `/knowledge/learners/{candidate_id}/progress` | Replace verified study scope with `{courses: [{course_id, title, lesson_ids}]}`. Empty `courses` revokes scope. The LMS must verify enrollment/completion first. |
| GET | `/knowledge/learners/{candidate_id}/progress` | Read stored verified course/lesson scope. |
| POST | `/knowledge/generate-exam` | Synchronously retrieve eligible content, generate questions and save an assigned exam. Body: `KnowledgeExamRequest`; may incur provider usage. Prefer queued jobs for UI requests. |
| GET | `/knowledge/exams/{exam_id}` | Read the saved private assignment, source references and marking data. Admin review only. |
| GET | `/knowledge/exams` | List saved exam summaries with optional `candidate_id`, `limit`, `offset`; response includes `items` and `has_more`. |
| POST | `/knowledge/pdf` | Multipart `course_id`, `lesson_id`, `title`, `file` PDF. Extract, embed and index lesson source material when PDF ingestion is enabled. |
| PUT | `/knowledge/lessons` | `{course_id, lesson_id, title, content}`. Index complete lesson text and replace that lesson's previous sources when text ingestion is enabled. Does not mark a learner complete. |

Queued generation routes also use Admin authentication:

| Method | Path | Purpose and request |
|---|---|---|
| POST | `/knowledge/generation-jobs` | Queue `{request_key, exam}`; returns 202 and `job_id`. Repeat the same key/body to recover the same job; a key reused for different settings returns 409. |
| GET | `/knowledge/generation-jobs` | List organization jobs with `limit` and `offset`. |
| POST | `/knowledge/generation-jobs/batch` | Queue `{items: [{request_key, exam}, ...]}`. Request keys must be distinct within the batch. |
| GET | `/knowledge/generation-jobs/{job_id}` | Poll `queued`, `running`, `completed` or `failed`; completed jobs expose `exam_id`, failures expose error information. |

Example job body, after the platform has saved that learner's progress:

```json
{
  "request_key": "unique-platform-request-id",
  "exam": {
    "candidate_id": "your-learner-id",
    "course_ids": ["your-course-id"],
    "question_count": 5,
    "difficulty": "easy",
    "duration_minutes": 10,
    "exam_type": "objective"
  }
}
```

Poll GET by job ID every few seconds through your platform server. Do not repeat
generation POSTs as polling. Once completed, review the saved exam, then issue
its `exam_id`. The four exam types are `objective`, `theory`, `fill_in_gap` and
`coding_lab`. Coding additionally supports `coding_language` values `python`,
`javascript`, `java`, `cpp`, `csharp`, `go`. This service stores coding answers as
text; the platform owns any isolated execution and reviewed grading. Submit
reviewed marks through the grades endpoint; the backend does not execute code.

## Learning performance after an exam

All four new operations use **AdminApiKey on the platform server**. The learner
browser calls your own authenticated results route. Your server verifies that
the attempt belongs to that learner, reads the report, then forwards it. Never
send the admin key or the saved private assignment to the browser.

| Method | Path | Purpose |
|---|---|---|
| PUT | `/knowledge/courses/{course_id}/curriculum` | Replace trusted course/module/lesson metadata, lesson URLs and recommendation settings. Create with `expected_version: 0`; subsequent writes require the returned version. Does not upload lesson text or authorize study progress. |
| GET | `/knowledge/courses/{course_id}/curriculum` | Read the current catalog and version for editing/synchronization. |
| GET | `/exam-attempts/{attempt_id}/performance` | Read weighted academic marks, per-question outcomes, module/lesson breakdown and revisit recommendations after closure. Returns 409 while ready/active. Contains no marking key or submitted answer text. |
| PUT | `/exam-attempts/{attempt_id}/grades` | Replace reviewed marks for answered theory/coding questions using `expected_revision` from the report. Returns the updated report. Objective/gap marks cannot be overwritten here. |

See [LEARNING_PERFORMANCE.md](LEARNING_PERFORMANCE.md) for payloads, release flow,
evidence statuses, grading rules and retakes. Sync the curriculum **before**
generating an exam: new knowledge-generated exams freeze the module mapping
from each question's source lesson. Later catalog edits do not change old exams.
Legacy exams and missing/ambiguous lesson mappings are explicitly unmapped;
the service does not guess a module from question wording. Modules omitted by
retrieval/question selection are `not_assessed`; generation does not guarantee
every module or lesson will be tested.

## Direct text generation and draft review

All three routes require Admin authentication.

| Method | Path | Purpose and request |
|---|---|---|
| GET | `/exams/generation-status` | Check direct-generation provider/model configuration without exposing credentials. |
| POST | `/exams/generate` | Generate a private exam draft from supplied `completed_courses` text plus `candidate_id`, format, count, difficulty and duration. Hosted AI usage; this stateless route does not save an exam for controlled issuance. |
| POST | `/exams/validate-draft` | Validate an edited full private exam response. No AI call, persistent write or publication. Does not update an existing saved assignment. |

For controlled delivery, use saved knowledge exams rather than assuming a direct
draft's `exam_id` exists in persistent storage. There is no API here that imports
an arbitrary edited draft as a saved controlled exam.

## Detector evidence and human review

All routes in this section require Admin authentication and must pass through
your authorized platform server. Automatic hosted VLM calls are disabled.

| Method | Path | Purpose and request |
|---|---|---|
| GET | `/sessions/{session_id}/visual-proposals` | List pending/resolved detector proposals, their review status and supporting metadata. |
| GET | `/sessions/{session_id}/visual-proposals/{proposal_id}/snapshot` | Get the proposal's evidence JPEG. |
| POST | `/sessions/{session_id}/visual-proposals/{proposal_id}/review` | Human `{decision: "accept" or "reject", reason}`. Accept can apply predefined review points; rejection can remove previously accepted points. No hosted AI request. |
| GET | `/vlm/status` | Read optional hosted visual-review configuration, manual mode and queue counts. |
| GET | `/sessions/{session_id}/vlm-reviews` | List optional AI review jobs/results, with pagination. |
| POST | `/sessions/{session_id}/vlm-reviews` | Explicitly request optional hosted visual review; returns 202, may incur provider charges, and needs available buffered evidence. Never call automatically for every frame or detector flag. |
| GET | `/sessions/{session_id}/vlm-reviews/{review_id}` | Read review job status, validated result and evidence frame URLs. |
| GET | `/sessions/{session_id}/vlm-reviews/{review_id}/frames/{frame_index}` | Get the selected review input JPEG for authorized inspection. |

Keep “observed”, “needs review”, “accepted/rejected”, and academic results separate
in the UI. A detector or VLM result is not an automatic cheating verdict. Identity
checks require a trusted reviewed reference; liveness and smart-glasses
identification are not implemented.

## WebSocket status updates

These two feeds are additional to the HTTP inventory:

| Path | Access | Purpose |
|---|---|---|
| `/ws/sessions/{session_id}` | Candidate or Admin | Updates for one authorized session. |
| `/ws/proctor` | Admin | Organization-wide proctor updates; relay through your platform server for admin dashboards. |

Candidate browser WebSockets cannot set arbitrary auth headers. Send the first JSON
authentication message within five seconds of connection, then wait for
`{"type":"authenticated"}`. Never put credentials in the WebSocket URL.

```js
const socket = new WebSocket(
  `wss://dewv42evtpuvi.cloudfront.net/ws/sessions/${sessionId}`
);
socket.addEventListener('open', () => {
  socket.send(JSON.stringify({type: 'authenticate', session_token: sessionToken}));
});
// After authenticated, send plain text "ping" periodically; expect "pong".
// Other messages are JSON updates. Refetch HTTP state/events after reconnect.
```

Server-side admin connections authenticate with
`{"type":"authenticate","api_key":"<ADMIN_KEY>"}`. Code 1008 indicates an
authentication/origin/policy rejection; 1013 indicates temporary capacity or
broker unavailability. Reconnect with backoff. Notifications are not an
exactly-once event log; HTTP state and event endpoints remain authoritative.

## Public health and operational routes

| Method | Path | Access | Purpose |
|---|---|---|---|
| GET | `/health/live` | Public | Lightweight API liveness/version response. |
| GET | `/health/ready` | Public | Readiness check for required dependencies; returns `{"ready": true}` when ready. |
| GET | `/capabilities` | Public | Read implemented features, modes and detector limitations. |
| GET | `/` | Public | At the public CloudFront address this opens the website. The direct backend defines a health alias here; use `/health/live` for JSON through CloudFront. |
| GET | `/metrics` | Admin | Prometheus metrics text for server-side monitoring. Additional operational route, intentionally omitted from OpenAPI and the 76-operation Postman export. |

The website entry points `/exam.html` and `/camera.html` are HTML pages, not JSON
APIs. Production disables interactive `/docs`, `/redoc`, `/openapi.json` and the
backend `/test-ui` developer pages. The current staging host serves `/docs` and
`/openapi.json`; the supplied schema also works offline and remains available
when an eventual production profile disables those public reference routes.

## Development demo routes

These four operations are present in the exported development schema but return
404 on AWS. Use a synthetic saved exam plus `/exam-attempts` for a live demo.

| Method | Path | Access in local development | Purpose |
|---|---|---|---|
| POST | `/demo-exams` | Public when explicitly enabled | Start the fixed local Python demo with `{duration_minutes, monitoring_mode}`. |
| GET | `/demo-exams/{session_id}` | Candidate | Read local demo state, deadline and questions. |
| PUT | `/demo-exams/{session_id}/answers` | Candidate | Save `{answers, answer_revision}` for the local demo. |
| POST | `/demo-exams/{session_id}/submit` | Candidate | Save and end the local demo; this local-only demo can return its fixed-question result. |

## Files to send together

- This handoff: `docs/api/FRONTEND_HANDOFF.md`.
- [OpenAPI schema](../../backend/openapi.json): all operations, security requirements, error contracts and available request/response schemas.
- [Data handling](DATA_HANDLING.md): implementation behavior and outstanding product/policy decisions.
- [Learning performance](LEARNING_PERFORMANCE.md): curriculum sync, marking, module reports and retake integration.
- [API keys](API_KEYS.md): scoped integration access, one-time secrets, rotation and revocation.
- [Postman collection](floor9.postman_collection.json): all 85 documented HTTP operations and placeholder examples.
- [Postman environment](floor9.postman_environment.json): empty credential fields and opt-in write/AI/settings/delete switches.

Postman examples are shapes to adapt; browser-generated SDP, real monitoring
state and fresh camera captures must come from the frontend. Import both Postman
files and send operations in workflow order. The export's write guards default
to false. Supply any required private admin credential separately to the platform
server operator, never inside this shared package.
