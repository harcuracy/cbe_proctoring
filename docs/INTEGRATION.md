# AI proctoring service handoff (API v3)

This service analyzes images, reports observations and review flags, and can
generate exams from studied course content supplied by the platform backend.
The platform team owns course enrollment/progress, login, exam storage,
delivery, grading and submission. This service does not query an LMS database.
The API v3 contract intentionally changes unsafe v2 behavior.

Controlled attempts can also require a QR-paired phone camera before starting.
See [SECOND_CAMERA.md](SECOND_CAMERA.md) for the replacement UI contract, consent
flow, camera-only credentials, WebRTC/photo delivery and server-enforced gates.

| Owner | Responsibility |
|---|---|
| AI service | Course-grounded exam generation, frame analysis, controlled identity reference, scores, camera gaps, encrypted evidence, authenticated proctoring APIs and notifications |
| Platform backend team | Authenticate real users/reviewers, authorize exam access, create sessions server-side, deliver each candidate's scoped token, verify status before accepting submissions, implement review/appeal workflows |
| Frontend team | Camera permissions, frame capture, browser telemetry collection, warnings, reconnects, consent/notice display, accessible accommodations |
| Deployment/institution | HTTPS/WSS, PostgreSQL/Redis and shared storage, backups, licensing, lawful basis and privacy notices, retention, approved accuracy and capacity targets |

## Qdrant course integration

For learner delivery, voice/focus warning policies and server-enforced attempts,
see [EXAM_DELIVERY.md](EXAM_DELIVERY.md). These controls use the production
`/exam.html` frontend and `/exam-attempts` APIs.

The admin UI uses durable `/knowledge/generation-jobs` requests, with server-owned
study scope, source locations and per-learner repeat checks. See
[the Qdrant integration guide](COURSE_KNOWLEDGE.md) for its API contract and setup.
It connects to an existing external collection; enrollment verification and learner
delivery remain platform responsibilities.

## Legacy trusted-text exam generation

The following `/exams/generate` flow remains stateless for compatibility. It does
not provide persistent repeat protection. Use `/knowledge/generate-exam` for retakes.

1. The platform backend authenticates the user and reads their course enrollments
   and progress from its database. Select content the user has actually studied;
   enrollment alone must not include future, unstudied material. A course may
   still be in progress: send only its studied sections in `content`.
2. Call `POST /exams/generate` server-side with `X-API-Key` and the request below.
   `completed_courses` means the studied course material selected in step 1.
   The service trusts this backend selection; a candidate's browser cannot
   choose or submit their own course scope through this API.
3. Store the complete response in your backend, associated with the real user
   and institution. Send **only `response.exam`** to the student. Keep
   `response.answer_key` private until your result/review policy permits access.
4. Apply the marking method for the admin-selected exam format below. Each
   question is worth one point. Store the generated exam before starting an
   attempt; do not regenerate it on page reload. Use `exam.exam_id` as
   `external_exam_id` when creating the existing proctoring session.

Example request:

```json
{
  "candidate_id": "your-platform-user-id",
  "completed_courses": [
    {
      "course_id": "python-intro",
      "title": "Introduction to Python",
      "content": "A Python list is an ordered, mutable collection. Lists can contain duplicate values. List indexes start at zero."
    }
  ],
  "question_count": 1,
  "difficulty": "easy",
  "duration_minutes": 15,
  "exam_type": "objective"
}
```

The response has `candidate_id`, `exam` and `answer_key`. The student-facing
`exam` contains `exam_id`, `candidate_id`, `exam_type`, `title`, `difficulty`,
`duration_minutes`, `total_points` and `questions`. Every question has
`question_id`, `question_type`, `question` and `points`; additional fields
depend on the format. Every answer key entry has the matching `question_id`,
`question_type`, `explanation`, `course_id` and an exact `source_quote`.

The admin selects one format per exam. `exam_type` defaults to `objective`
for existing integrations. The model is given a separate output schema for
the selected format; outputs of a different format are rejected.

| `exam_type` | Learner-facing question fields | Private marking fields | Platform marking |
|---|---|---|---|
| `objective` | Four `options` | Zero-based `correct_option_index` | Compare submitted option index |
| `theory` | Written question | `expected_answer`, `rubric` | Human reviewer uses the rubric |
| `fill_in_gap` | Exactly one `____` blank, `case_sensitive: false` | `accepted_answers` | Trim and case-fold the response and compare with the accepted alternatives |
| `coding_lab` | `language`, incomplete `starter_code`, public `sample_tests` | `reference_solution`, `private_tests`, `rubric` | Platform-owned isolated execution and reviewer workflow |

For coding labs, send `coding_language` as `python` (default), `javascript`,
`java`, `cpp`, `csharp` or `go`. Each test has string `input` and
`expected_output` fields, whose whitespace is preserved. Tasks specify stdin
and stdout. At least one private test has a different input from all public
samples. This service generates code as text; it never executes code or grades
submissions. Review solutions and test cases before deploying them to your
platform's separately secured runner.

Every generation creates a new `exam_id` bound to the requested `candidate_id`
in both the response and standalone learner-facing exam. Different users can
receive different course selections, formats, settings and exam assignments.
This does not guarantee unique question wording across otherwise identical
requests. The platform must check that the logged-in learner matches the
stored exam's `candidate_id` and organization before delivering the exam or
accepting answers. A client-supplied learner ID is not proof of identity.
Never expose the full generation response or accept browser-supplied course
scope/format overrides as authorization.

The CBE development UI lives in `frontend/`. It shows the learner and format
in the preview and includes the learner ID in public exam exports. **Exams in
this page** switches between the last 20 exams held in memory. Reloading or
changing credentials clears the list. **Edit question** edits the public prompt,
marks and format-specific marking guide together. Generated questions initially
have one mark; reviewed drafts allow 1–100 marks per question.

`POST /exams/validate-draft` accepts the complete private response shape and
returns its validated form. It requires an admin key and makes no provider call,
database write or publication. It checks learner consistency, question/key IDs,
format constraints, unique questions and total marks. It does not verify draft
ownership against stored assignments or re-establish source grounding after an
edit. The platform must authorize changes to its own records; a reviewer must
check edited questions against the actual course material.

**Save private draft** downloads an encrypted `.cbedraft` file containing both
the exam and marking guide. Encryption uses AES-GCM-256 with a random 16-byte
salt, random 12-byte IV, and PBKDF2-SHA-256 (210,000 iterations) derived from the
admin key. Draft plaintext is capped at 512 KB. **Open private draft** needs
the same key, then validates the decrypted exam through the admin API before
replacing the preview. Keep that key available before rotating it. No plaintext
draft or key is saved in browser storage. **Export learner exam** exports only
`exam`. These are local review conveniences; the platform still owns persistent
assignments, student login, attempt delivery, grading and exam publication.

Limits: 1–20 courses, 40–10,000 content characters per course, 40,000 total
content characters, 1–20 questions, 1–180 minutes, and five generation calls
per minute per institution. Difficulty is `easy`, `medium` or `hard`.
Questions must cite submitted courses and exact course excerpts. Every course
must appear if the question count permits. Duplicate questions/options,
unrecognized courses, fabricated quotations, wrong counts and malformed
outputs are rejected. These checks establish source references and structure;
they do not prove the semantic correctness or quality of every generated
question. Review course exams before using them for consequential assessment.

`GET /exams/generation-status` reports enabled/configured state and model,
without credentials. All exam endpoints require an admin key; candidate session
tokens cannot access them. Generation is stateless: the AI service does not
persist course content, exams or answer keys. Course content is sent to the
configured hosted model, without candidate IDs. Provider retention follows
that provider's account settings (OpenAI requests set `store=false`).

Errors: `401` unauthenticated, `422` invalid request, `429` institution limit,
`503` disabled/missing provider or temporary provider failure, `502` rejected
provider request or invalid AI output. There is no fabricated fallback exam.

## Local timed exam demo

This separate development sandbox is enabled by `DEMO_EXAMS_ENABLED=true`.
It is not the platform's learner authentication, assignment or grading API.
It always returns 404 in production. The frontend entry is `frontend/demo.html`.

| Method and route | Behavior |
|---|---|
| `POST /demo-exams` | Start a fixed five-question Python demo and linked scoped proctoring session. Body: `duration_minutes` (1–180, default 3), `monitoring_mode` (`camera` or `practice`). Returns a one-time `session_token`. Rate limited to ten starts per minute per client. |
| `GET /demo-exams/{session_id}` | Resume saved questions, answers and the original deadline; enforce expiry before responding. |
| `PUT /demo-exams/{session_id}/answers` | Save `answers` (question ID to option index) with the current `answer_revision`. Stale revisions return 409. |
| `POST /demo-exams/{session_id}/submit` | Save and mark an on-time answer snapshot with `answer_revision`, lock the attempt and close its proctoring session. Repeated submission does not alter the result. |

All routes after creation require the matching `X-Session-Token`; it grants no
administrator access and cannot access another attempt. Results and correct
answers are returned only after the attempt has closed. Late submissions return
the result of previously saved answers and do not accept late changes. Demo
answers are encrypted in the database. A watchdog also closes expired attempts
when the browser is disconnected. The browser stores only the scoped demo token
and session ID in session storage, enabling reload without resetting the timer.

Camera mode sends fresh challenged frames through the existing session APIs
every three seconds and stops capture on submission/expiry. Hosted VLM review
is skipped for demo sessions. Practice mode sends no camera frames. Frame
observations do not affect the objective question score. The demo does not
establish identity or implement production exam delivery.

## Credentials and boundaries

`X-API-Key` is a server/admin credential. Never embed it in candidate browser
code. `PROCTOR_API_KEY` belongs to the default institution; optional
`PROCTOR_ADMIN_KEYS` is a JSON map of institution IDs to distinct secret keys.
The institution is derived from the key, not from user input.

`X-Session-Token` permits only the selected candidate's status/events/evidence,
frame challenge, frame analysis, and telemetry. Admin actions (including ending
monitoring, enrolling/resetting identity, scoring changes, review, deletion,
audit access and token rotation) require an institution admin key. The platform
backend must apply its own real-user/reviewer authorization before forwarding
those privileged actions; a shared service key is not a reviewer login.

Session tokens are hashed in the database and expire after `TOKEN_TTL_SECONDS`
(default four hours). Raw tokens appear only in session creation and rotation
responses. Lists, status responses, evidence metadata, and feeds exclude them.
Obtain a new token server-side using `POST /sessions/{id}/rotate-token` if it is
lost or compromised. Rotation invalidates outstanding frame challenges and
closes old candidate feed subscriptions.

## Integration sequence

1. The platform backend creates a session with its API key:

   ```json
   {
     "candidate_id": "your-opaque-candidate-id",
     "candidate_name": "Optional display name",
     "external_exam_id": "your-exam-id",
     "privacy_notice_version": "your-published-notice-version",
     "lawful_basis_reference": "your-approved-processing-record-reference"
   }
   ```

   `POST /sessions` returns `201`, `session_id`, `session_token`, and a UTC
   `token_expires_at`. These references record the institution's decision; they
   do not establish consent or a lawful basis by themselves.
2. A trusted identity workflow enrolls a reference via admin-only
   `POST /sessions/{id}/enroll-face`: multipart fields `frame` and
   `review_reference`. A supervisor/provider must actually verify the candidate
   and reference before this call. Enrollment is locked until an audited
   admin reset (`POST /sessions/{id}/reset-identity`, JSON `reason`). There is
   no automatic enrollment. The enrollment call records review, while
   `identity_verified` stays false until a subsequent frame matches.
3. Immediately before sending each frame, obtain
   `POST /sessions/{id}/frame-challenge` with the session token. Capture the
   frame after this request and upload using
   `POST /sessions/{id}/analyze-frame`, multipart `frame`, with
   `X-Frame-Challenge` and `X-Session-Token`. Challenges last 30 seconds and
   succeed once. A new challenge replaces the previous one. Do not run
   overlapping uploads for one session. Challenges prevent reuse of successful
   upload requests; they cannot prove that the pixels came from a physical,
   live camera. This service does not implement certified liveness detection.
4. Send JPEG/PNG frames sequentially, typically every 2–3 seconds. The default
   image limits are 2 MiB and 2,073,600 pixels. The default frame rate limit is
   120/minute per credential. Observe these settings rather than polling as
   fast as possible. Calibrate the interval with measured capacity.
5. For browser events, submit `POST /sessions/{id}/violation` with
   `{"violation_type":"tab_switch"}`. Accepted types are tab_switch,
   window_minimized, fullscreen_exit, focus_lost, clipboard_attempt,
   multiple_monitors, split_screen, devtools_attempt, background_audio.
   These are untrusted client reports. The AI service does not detect OS
   processes, arbitrary monitors, devtools, or audio merely by accepting a
   label. The frontend team must define what it can reliably observe.
   The local testing UI currently submits these events manually for testing;
   it does not automatically monitor exam navigation. The exam frontend can
   observe page visibility, window focus and fullscreen changes, including
   changes caused by keyboard shortcuts. These events do not identify the
   exact shortcut, destination application, or reliably distinguish minimizing
   from switching tabs. A webcam VLM cannot verify these browser/OS events.
6. Read the status and react to `review_required`. AI scores and the default
   third tab switch request review; they do not terminate exams. Only the
   platform's authorized human workflow can call
   `POST /sessions/{id}/review` with a decision (`clear`, `terminate`, `reopen`)
   and a nonempty `reason`. The platform backend must enforce the resulting
   state when grading/submitting the exam. A notification alone does not stop
   an exam in an external system.
7. End monitoring server-side using `POST /sessions/{id}/end` after the exam
   is finalized. Candidate requests cannot end monitoring. Non-active sessions
   reject frame uploads/telemetry with `409`; expired candidate tokens return
   `401`. Use a session lifetime appropriate for the exam duration.

## Camera heartbeat and notifications

`last_frame_at` changes only after a successful frame analysis. Browser events
and WebSocket pings do not refresh it. After the default 15-second gap, the
watchdog checks every 10 seconds and can record a camera-gap event. A separate
cooldown suppresses duplicate reports. Camera gaps are monitoring warnings:
`heartbeat_gap` events are retained with zero points and `category=observation`.
They update the event history and live status without increasing the score or
setting `review_required`. A successful resumed frame resets the camera timer;
any newly recorded gap also appears in that frame's `observations`, with
`observations_recorded=true`, rather than `events_triggered`.

`heartbeat_gap_points` remains an ignored compatibility field and always reads
as zero, including for older saved settings. Administrators cannot add points
to these events through event editing or manual-offense creation. Historical
scores are preserved; an authorized reviewer can dismiss an old scored gap by
setting its points to zero. `/sessions/check-heartbeats` retains the legacy
field name `violations_logged`, which now counts monitoring warnings. The
default timeout is configured by `HEARTBEAT_TIMEOUT_SECONDS`; the admin check
endpoint also accepts `timeout_seconds` for an individual scan.

Use WSS in production. Connect to `/ws/sessions/{id}` for one candidate, or
`/ws/proctor` for the admin institution feed. Browser clients must immediately
send one message within five seconds:

```json
{"type":"authenticate","session_token":"candidate-token"}
```

Only a trusted admin client may instead send `api_key`. Native server clients
can use credential headers. Never put credentials in WebSocket URLs. The
server responds `{"type":"authenticated"}` before notifications. There is
no initial status snapshot: fetch `GET /sessions/{id}` on connect/reconnect.
Anonymous/expired/unapproved-origin connections are closed with `1008`.
Connections and inbound messages are bounded. Feeds are not a durable client
event log: outbox/Redis retries can duplicate messages, and disconnected
clients must resync state. Treat the session database as the source of truth.
Status/frame messages include `state_version`; ignore an older or repeated
version for that session and fetch current state after reconnecting.

Status details include the latest 100 events, `event_count`, and
`has_more_events`. Use `GET /sessions/{id}/events?limit=100&offset=100` for
additional events. Lists also accept bounded `limit` and `offset`.

## Other admin operations and errors

- `GET/PUT /sessions/scoring-config`: institution scoring rules.
- `PUT /sessions/{id}/scoring-config`: institution-owned session overrides.
- `POST /sessions/{id}/manual-offense`: description, event_type, points.
- `PATCH /sessions/{id}/events/{event_id}`: points, optional description,
  required audit reason. This does not automatically reopen a terminated exam.
- `GET /sessions/{id}/audit`: paginated record of privileged actions.
- `DELETE /sessions/{id}?reason=...`: remove candidate data and evidence;
  retain a minimal audit entry under its separate retention policy.
- `GET /sessions/{id}/events/{event_id}/snapshot`: authenticated decrypted JPEG.
- `GET /capabilities`: explicit detector and trust limitations.
- `GET /health/live`, `GET /health/ready`: process/dependency probes.
- `GET /metrics`: admin-authenticated operational metrics.

`401` invalid/expired credential; `403` insufficient role; `404` unavailable
or another institution's record; `409` inactive session, stale write, locked
enrollment, or invalid/used frame challenge; `413` oversize input; `415`
unsupported image format; `422` invalid payload; `429` rate limit; `503`
unavailable storage, database, limiter, or inference capacity. Respect
`Retry-After`. After a `409`, read state and obtain a new challenge. Retry
only after establishing whether a mutation committed; arbitrary retries of
telemetry/manual offenses can add duplicate points.

## Detection validation belongs to the AI team

### Detector evidence and optional AI review

**Visual detector hits are proposals, not accepted offenses.** An image or a
frame sampled from video first produces an unscored `VisualProposal`. Only a
validated per-proposal VLM verdict, or an explicit authorized human review,
can admit it to the existing scored review-event log. This supersedes v3.2's
immediate detector scoring and advisory-only VLM behavior. Historical scores
and events are preserved, without retroactive acceptance/rejection.

The default flow is `detector -> pending proposal + original evidence ->
authorized human review`. No hosted AI call is needed to detect an object,
save evidence, or accept/reject a proposal. An admin can optionally request a
LangGraph VLM check for selected evidence. A supported visible fact is not proof of
cheating. No VLM output can terminate an exam or choose arbitrary points.
Human review and the existing `/review` decision endpoint remain necessary
for adverse exam decisions.

Frame responses use `vlm_required=false`, `vlm_review_mode=admin_requested`,
and `vlm_status=manual_only` when optional AI review is configured.
`visual_verification_required=true` means evidence still needs review before
points are accepted; it does not require a VLM. Responses include
`visual_proposals` summaries (`id`, `event_type`, `status`, `proposed_points`,
`vlm_review_id`). Use each proposal's own review link, not the frame-level
review ID, which may identify another job already in progress.
Proposed points have **not** been applied. `events_triggered` excludes pending
visual detections. Camera heartbeat/browser telemetry remain separate from
pixel-based verification; a VLM cannot validate an OS/browser event from
these images. Identity mismatch proposals use `human_required`: the VLM is
not an identity or liveness verifier. Normal head/gaze/mouth movement remains
zero-point observation data and never becomes an automatic offense proposal.

Phone and book detection use the local YOLO model. Face presence, additional
faces, head/gaze estimates and image-quality checks also run locally. The current
COCO model has no glasses class, so glasses use a separate local ShuffleNet
classifier on the selected foreground face. It makes no VLM calls. Ordinary
glasses alone do not establish a policy violation; see the glasses contract below.

Supported optional AI visual checks are phone, book,
additional faces in an individual room, no visible face, and a dark/obstructed
image. Each check must match a supplied proposal ID and event type, identify
the specific visible fact, and cite the exact original triggering frame.
Candidate-object claims also require candidate attribution. Background people
in shared rooms and permitted books cannot pass a prohibited-activity check.
Uncertain candidate attribution cannot support a candidate-object proposal.
The model receives exam policy and detector types as unverified hints, without
candidate names, IDs, identity reference images or service credentials.
Visible identifying information can still be present in the images.

Additional-laptop detection has been removed from frame analysis, VLM checks,
evaluation labels and scoring. New frame responses omit `second_laptop_detected`;
scoring responses omit `second_laptop_points`, and new requests that set it
return `422`. Old stored settings are ignored. Existing events, proposals,
review results and evidence remain readable. Old laptop proposals are not
queued for verification or accepted for new points; they can still be rejected
by an authorized reviewer. Historical scores are not recalculated.

The finite graph prepares context, calls the hosted VLM, and validates output.
Malformed output, invented/duplicate IDs, wrong event types or unrelated frame
citations are discarded as insufficient evidence. An overall
`review_recommended` assessment never approves all proposals: every proposal
needs its own `proposal_checks` entry. Missing or unclear checks apply zero
points. Shape, citation and policy validation cannot guarantee semantic
correctness; reviewers must inspect the actual evidence.

A proposal can be verified from a **single triggering image**, limited to
visible facts. Recent sampled frames can provide context. General context
reviews without proposals still require three frames. There is no raw-video
upload endpoint or audio analysis; the platform samples video into the
existing image-upload API. Sparse samples cannot establish sustained behavior
or what occurred between frames.

With `VLM_ENABLED=true` and valid private provider settings, uploads keep a
small encrypted local frame buffer for optional context. **Uploads, detector
signals, periodic timers and background scans never enqueue hosted AI reviews.**
Only an authenticated admin `POST /sessions/{id}/vlm-reviews` can enqueue one.
Neither candidate tokens nor API request bodies can enable automatic review.
Pending detector evidence stays available for direct human review; it does not
expire after five minutes while the session remains active. A successful AI
review can resolve only proposals frozen into that specific request. New
proposals wait for human review or a separate explicit admin request.

Supported providers are OpenAI, Gemini and RunPod. Provider configuration is
private; no browser receives credentials. Default limits are four frames resized
to at most 640 pixels on the long edge, three-second rolling-buffer sampling,
twenty-second buffer expiry, a sixty-second cooldown between admin requests,
100 pending jobs, two total attempts, a 45-second request deadline and five-minute
job expiry. `VLM_SAMPLE_INTERVAL_SECONDS` is a legacy ignored setting; there are
no periodic AI reviews. Concurrent admissions on separate replicas may briefly
exceed the global queue count. These limits are not a hard monetary budget.

On upgrade, queued/reclaimed jobs without the new server-owned
`review_mode=admin_requested` marker are skipped without calling the provider;
linked pending proposals return to direct review. A provider call already in
flight on an older process can still complete during rollout. Historical scores,
completed reviews and evidence remain readable.

**Disabled/unconfigured VLM, timeout, provider failure, malformed results,
queue pressure and expired jobs never fall back to accepting detector points.**
Proposal evidence remains available for explicit human review. One unresolved
proposal per detection type is retained per session to prevent repeated-frame
floods. Inconclusive/unavailable proposals need human resolution, rather than
silently retrying until a positive answer appears. Job leases permit bounded
recovery after a worker restart; a crash can repeat a provider request and
incur another charge. LangGraph has no agent tools or external checkpointer;
external LangSmith tracing is disabled. Database persistence occurs at job
boundaries.

Proposal states are:

| State | Meaning | Automatic points |
|---|---|---|
| `pending` | Awaiting a valid check | None |
| `vlm_supported` | This proposal's visible evidence passed validation | Institution-configured points admitted once |
| `vlm_rejected` | The model did not support this claim | None |
| `inconclusive` | Missing/unclear/invalid check or policy now permits it | None |
| `unavailable` | Verification failed, expired or session became inactive | None |
| `human_required` | Identity or another unsupported visual claim | None |
| `human_accepted` / `human_rejected` | Explicit audited reviewer decision | Accepted points / zero |

The service owns point values. Completion uses the lower of the original
proposed value and current configured value, and rechecks current book/room
permissions. Model text cannot supply scores or new event types. Accepted
signals may set `review_required` at the existing review-risk threshold.
VLM-only support never closes a controlled exam. Human acceptance, manual
incidents and eligible administrator point edits also contribute to an active
controlled attempt's `violation_score`. Its enabled total limit can submit
saved answers or stop for review according to the issued exam policy. These
points never deduct academic marks. Duplicate completions cannot add points twice. Human
review is explicit and requires a reason; it can accept/reject a proposal or
withdraw previously accepted points. Clearing the session's review flag still
uses the existing session review workflow.

The attempt's `reviewed_violation_score` shows the human-reviewed portion of
its combined total. Session/frame status exposes it as
`exam_reviewed_violation_score`; event responses expose `exam_policy_points`
(`null` means not included). Rejections and edits apply only the contribution
delta, including corrections after closure, without reopening the attempt.
New contributions require an active attempt; existing historical scores are
not automatically backfilled. Neutral events and unreviewed browser telemetry
remain outside this total. For controlled voice/focus warnings use attempt
`/signals`, not duplicate standalone telemetry.

All endpoints below require the institution admin key and the platform's
existing reviewer authorization. Candidate tokens cannot retrieve full model
results or pending proposal evidence:

- `GET /vlm/status`: redacted provider setup and institution queue counts;
  includes `review_mode=admin_requested`, `automatic_reviews_enabled=false`,
  `vlm_required=false`, and `human_decision_required=true`.
- `GET /sessions/{id}/visual-proposals?limit=50&offset=0`: proposal states,
  original proposed points, verification reason, linked `vlm_review_id`,
  `accepted_event_id`, and authenticated original `snapshot_url`.
- `GET /sessions/{id}/visual-proposals/{proposal_id}/snapshot`: original
  triggering JPEG, with evidence-access audit.
- `POST /sessions/{id}/visual-proposals/{proposal_id}/review`: explicit
  human decision, JSON `{"decision":"accept","reason":"Reviewed the cited evidence"}`
  (or `decision=reject`).
  Acceptance requires an active, unexpired session. Repeating the decision
  cannot duplicate points. Human decisions are not overwritten by late VLM
  responses.
- `GET /sessions/{id}/vlm-reviews?limit=20&offset=0`: review jobs/results.
- `POST /sessions/{id}/vlm-reviews`: request pending-proposal verification or
  a general context review (`202`). This explicit request can incur provider
  charges, including bounded retries. It respects existing pending jobs/admission
  limits. `409` indicates buffering/cooldown/full queue/inactive session;
  `503` indicates disabled/unconfigured provider.
- `GET /sessions/{id}/vlm-reviews/{review_id}`: result and job status.
- `GET /sessions/{id}/vlm-reviews/{review_id}/frames/{index}`: supporting
  resized JPEG. Frame indices are zero-based.

Model results retain `assessment`, `summary`, `findings`, `limitations`, plus
`proposal_checks`: `proposal_id`, `event_type`, `verdict` (`supported`,
`not_supported`, `unclear`), `observed_fact`, `attribution`, `frame_indices`,
`reason`. A context-only job returns an empty check list. Responses identify
provider/model, attempts, timestamps and frame URLs; verification jobs set
`verifies_visual_proposals=true`, `advisory_only=false`, while context-only
jobs remain advisory. All jobs set `human_decision_required=true`.
Provider errors expose safe codes rather than response bodies or unvalidated
model text. Historic v3.2 context results remain readable.

The scoped feed emits `vlm_review_updated` with `session_id`, `review_id`,
`status`, `advisory_only`, `visual_proposals_updated`. Human proposal decisions
emit `visual_proposals_updated`. These are separate notifications, not
versioned session-status objects: refresh the proposal/review lists instead of
merging them into exam status. Acceptance also emits a versioned session
update for the new score/review flag. Candidate subscribers can receive
notifications, but cannot fetch the admin-only result/evidence endpoints.

Frames, provider results and verification reasons are encrypted. Proposal and
review evidence follow session retention and deletion. The short-lived rolling
buffer is distinct from retained triggering evidence. Ending a session before
verification completes leaves unaccepted proposals unscored/unavailable;
the platform backend must account for pending verification before finalizing
its own exam workflow. See OPERATIONS.md to configure OpenAI, Gemini or RunPod.

### Local glasses detection

`POST /sessions/{id}/analyze-frame` also returns:

- `glasses_detected`: `true`, `false`, or `null` when not assessed/uncertain.
- `glasses_score`: nullable, uncalibrated positive-class score in [0, 1].
- `glasses_detection_status`: `detected`, `not_detected`, `uncertain`,
  `no_face`, `insufficient_face`, `disabled`, or `unavailable`.

The bundled model classifies visible eyewear on a face crop, including transparent
and dark glasses. It cannot identify smart glasses, electronics, intent, or use.
Only the selected foreground face is classified, not background people's eyewear.
A face crop must be at least 64 pixels in both dimensions after clipping. The
positive threshold defaults to 0.8; scores between 0.2 and 0.8 remain unknown.
A missing face, small crop, or inference failure never becomes a positive result.
These thresholds are initial operating settings, not calibrated probabilities or
proof of accuracy on your camera population.

Administrators use the existing organization defaults or per-session
`PUT /sessions[/<id>]/scoring-config` endpoints:

```json
{"glasses_monitoring_enabled": true, "allow_glasses": true, "glasses_detected_points": 5}
```

Detection is enabled and glasses are permitted by default. Permitted detections
are `observation_glasses` events with zero points. Disabling monitoring skips
inference. If `allow_glasses=false`, a positive hit saves a `glasses_detected`
proposal with `human_required` status. It never starts an AI review or adds points
on its own. An authorized human can accept/reject the original evidence through
the existing visual-proposal review API. Acceptance uses institution-owned points
and requires monitoring to remain enabled and glasses to remain restricted.
Existing accepted scores are not retroactively recalculated when rules change.
The UI exposes these controls under **Live proctoring ? Camera rules**; choose
organization defaults to avoid configuring each session.

The artifact and model provenance are recorded in [GLASSES_DETECTION.md](GLASSES_DETECTION.md).

### Context-aware observations (v3.1)

Normal head turns, head tilts, estimated gaze and mouth movement never add
points or trigger spoken misconduct warnings. Writing permission lasts for
the whole exam. The legacy `scratch_paper_grace_seconds` field is accepted
but ignored. The old head/gaze/talking/silent-reading/supervisor point fields
remain accepted for compatibility and always resolve to zero, including in
previously saved configurations. Existing historical events and scores are
preserved for authorized review; this update does not retrospectively dismiss
them. The deprecated `concentration_status` always returns `Not Assessed`.

Repeated side-to-side movement produces a **neutral reminder**, not a misconduct
warning. By default, four alternating left/right head observations (three
direction changes) within 20 seconds trigger `spoken_warning`, prefixed with `candidate_name`
(or `candidate_id` when no name is provided). Counted turns must be at least
two seconds apart; gaps over eight seconds, missing/ambiguous faces, and other
head orientations reset the pattern. Straight-facing frames can occur between
turns. Reminders default to a 60-second per-session cooldown, persist across workers,
and record a zero-point `observation_movement_reminder` with evidence. They never
create visual proposals, change scores, require review or terminate the exam.
VLM verification is not required for this immediate reminder.

The frame response and corresponding WebSocket status carry `spoken_warning`.
The frontend should display it and speak it using browser speech synthesis,
deduplicating by session/state version when consuming both channels. The local
testing UI includes **Speak reminders** and **Test voice** controls, uses the
frame response for speech, and honors `spoken_warning_cooldown_seconds`.
The API sends text only; no audio generation provider is involved. Browser
support, user interaction and audio output settings can affect playback.

Administrators control these rules through organization defaults
(`GET/PUT /sessions/scoring-config`) or per-session overrides
(`GET/PUT /sessions/{id}/scoring-config`). Both require the organization admin
key; candidates cannot read or change configuration through these endpoints.
Session overrides take precedence; organization changes affect sessions that
inherit those fields. The same fields are accepted in the server-side session
creation request's `scoring_config`:

```json
{
  "movement_reminder_enabled": true,
  "movement_reminder_observations": 4,
  "movement_reminder_window_seconds": 20,
  "movement_reminder_cooldown_seconds": 60
}
```

Allowed ranges are 4-10 observations, a 20-120 second window, and a 15-600
second cooldown. Policy changes start a fresh movement observation window.
Settings are persisted and audited. The testing UI's admin-only **Movement
reminder rules** panel can load/save either scope. **Speak reminders** controls
local audio playback only; it does not change the administrator's detection rules.

Use `scoring_config` when creating a session, or the existing admin scoring
endpoints, to configure these institution/session rules:

```json
{
  "shared_exam_room": true,
  "allow_scratch_paper": true,
  "allow_books": false
}
```

These are the defaults. In a shared room, additional people are neutral
observations; their presence does not suppress candidate phone/book/laptop
signals. In an individual room, any additional detected face, including a
background face, requests review according to `multiple_faces_points`.
Writing permission records exam policy, not proof that writing is taking
place. Head movement remains unscored even when writing is not permitted.
Permitted books are neutral observations. A detected book is not evidence of
handwritten notes. Face count and object attribution remain experimental;
candidate selection is not reliable multi-person tracking.

Frame responses include `observations` (`event_type`, `description`),
`background_person_count`, `additional_person_count`, `shared_exam_room`,
`writing_permitted`, and `observations_recorded`. Counts cover detected faces
only. No face-position/size rule assigns lecturer or student roles.
The deprecated `supervisor_present` always returns false; it does not mean
an authorized supervisor is absent. Mouth status can be
`Mouth Movement Observed`; it does not establish speech or its recipient.
Head roll labels now use `Head Tilted Left/Right` rather than neck labels.

Neutral observations are returned on every analyzed frame and sampled into
the existing event log at most once per observation type per 30 seconds,
with zero points and an encrypted snapshot. Event responses add `category`:
`observation` for reserved `observation_` event types, otherwise
`review_signal`. Observation events do not change the latest review signal,
score or review threshold, and cannot be assigned points using PATCH.
Record a separate reasoned manual incident after human review when needed.
The `observation_` prefix is reserved and rejected for manual incidents.
Detected review signals are recorded even when configured for zero points;
zero points no longer disable detection/evidence for visual signals.
`events_triggered` excludes neutral observations and unaccepted visual proposals; accepted visual signals arrive asynchronously in the scored event log.
Clients should refresh the event list when `observations_recorded` is true,
and must not treat event count or a snapshot alone as evidence of misconduct.
The status WebSocket still sends summaries; fetch events after a state update
when the review UI needs the observation timeline.

Spoken prompts now provide camera/visibility guidance only. Adverse exam
decisions remain with authorized human reviewers. These v3.1 rules do not
depend on a VLM. The v3.3 visual-verification gate is described above; audio analysis
is not implemented.

The face descriptor and mouth/gaze/head-pose rules are experimental
heuristics, not measured identity assurance or proof of cheating. A visible
laptop is not flagged: additional-laptop detection has been removed. A webcam
cannot establish whether a phone/monitor is outside its
field of view. The server visual-analysis pipeline has no microphone analysis or
continuous video recording. The controlled learner frontend separately runs local
speech classification, as described in [EXAM_DELIVERY.md](EXAM_DELIVERY.md).

Use a lawful, consented labelled dataset and run:

```powershell
.\.venv\Scripts\python.exe scripts/evaluate_ai.py dataset/manifest.json --output evaluation.json
```

Example manifest (paths are relative to its directory):

```json
{"samples":[{"image":"example.jpg","cohort":"test-condition","labels":{"face_count":1,"camera_obstructed":false,"phone_detected":false}}]}
```

Identity samples also require `reference_image` and an `identity_verified`
ground-truth label. The tool reports precision/recall, false-positive and
false-negative rates, cohort counts, and latency, without copying photos or
candidate names into the report. Missing denominators are reported as null;
one dark test image is not an accuracy validation. Agree minimum sample
sizes, confidence intervals and acceptance targets before collecting data.
Cover lighting, cameras, skin tones, glasses, head coverings, legitimate
reading/writing, accommodations, bystanders, phones/books/laptops, different
people and replay/spoof attempts. Track temporal behavior in separate video
tests. Human review and appeals are necessary operational safeguards.
