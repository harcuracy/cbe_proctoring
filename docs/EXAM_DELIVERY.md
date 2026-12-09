# Monitored learner examinations

Saved Qdrant-generated exams can now be issued to their assigned learner at
`/exam.html`. This is separate from the retired development demo. Questions and
answers come from the server, with persisted deadlines, answer revisions and
administrator-configured monitoring limits.

## Administrator workflow

Use **Exam rules** in the sidebar to save organization-wide defaults for monitoring,
points, limits and the closure action. This page works before any exams exist and
does not require Qdrant. Each newly issued attempt takes a copy of the saved rules;
changing defaults never changes an already-issued attempt.

The same page includes detection points, glasses/books/room permissions,
scratch paper, browser-event scoring, neutral movement reminders and review
alerts. Use the expandable groups to keep the page compact. Detection scoring
toggles set points to zero; they do not disable evidence capture. Permitted
glasses/books/room occupants remain unscored. Reserved neutral observations and
camera interruptions cannot be assigned points.

1. Generate and review a course-grounded exam in **Exam studio**.
2. Open **Saved exams → Issue exam**.
3. Set the candidate name. **Use default rules** is selected automatically; uncheck
   it only when this exam needs different rules. You can set enabled warning rules, points per rule and a total
   policy-point limit, plus your approved processing references. In the UI,
   speech/focus warnings are enabled at five points each, the total limit is 20,
   and reaching it submits saved answers for review. Camera direction warnings
   are opt-in. Independent count limits are optional; the first enabled limit
   reached ends the attempt. Policy is fixed when the attempt is issued.
4. Deliver the candidate page URL, attempt ID and scoped access token privately to
   the assigned learner. Tokens are never put in URLs. The setup window is 15 minutes.

Each saved exam can be issued only once. A retake needs a newly generated exam,
so its questions pass the learner-history repeat checks. Editing an exported
review draft does not change the stored exam that will be delivered.

### Default-policy API

Organization administrators can `GET /exam-attempts/default-policy`. The response
is `{ "policy": { ... }, "version": 0 }` before the first save. Send the complete
policy and its returned version to `PUT /exam-attempts/default-policy` to save it.
Each save increments the version; a stale version returns 409 to prevent one
administrator overwriting another's changes. The operation is audited and scoped
to the authenticated administrator's organization.

`policy.detection_rules` accepts the supported `ScoringConfigUpdate` fields. The
admin page loads the effective detector defaults, then saves all editable fields
inside this object alongside monitoring rules in one versioned save. At issue,
these values become session overrides. Changing organization scoring later
does not alter those saved overrides. This lets shared-room and movement-reminder
choices replace the former fixed controlled-exam settings.

Existing clients may omit `detection_rules`. A custom monitoring policy inherits
the saved default detection rules; explicitly supplied detection fields override
those defaults. When both are absent, legacy behavior is unchanged: individual
room, movement reminders off, other scoring inherited from organization settings.
Fields omitted from a partial detection override continue inheriting shared
scoring. The admin page writes the complete set of active fields to freeze them.

Omit `policy` when posting to `/exam-attempts` to inherit the saved defaults.
Optionally send `default_policy_version` to require the version just reviewed
(409 if it changed). To override one exam, supply an explicit `policy` instead.
An organization's initial defaults match the former UI: voice/focus enabled at
five points each, a 20-point automatic-submit limit, and separate count stops off.

Learners must use a laptop or desktop, grant camera and microphone access, show
exactly one face during the camera check, acknowledge the rules, and enter
fullscreen before the server releases questions. The timer starts only when the
server accepts these checks. Phones/tablets are rejected by browser device signals
and mobile user-agent checks. A website cannot reliably distinguish a laptop from
a desktop or attest to physical hardware/camera authenticity.

The learner can answer objective, theory, fill-in-the-gap and coding questions.
Answers are autosaved and encrypted at rest. Submit locks the attempt. Coding
answers are text; there is no code execution or automatic grading in this flow.
Institution learner identity/enrollment, delivery channels, grading and appeals
still belong to the surrounding platform.

## Voice and focus rules

The browser runs the pinned Silero VAD v5 model through `@ricky0123/vad-web` and
ONNX Runtime Web. Worklet, model and WASM assets are served from the application
origin; there is no speech-service/CDN request at exam time. Audio is processed
on the device, discarded and never uploaded or transcribed. Camera frames still
use the existing authenticated proctoring API.

Speech must persist for at least one second to count. Sustained speech can report
another warning after 5.2 seconds; the server also enforces a five-second cooldown.
The detector identifies voice activity, not the speaker. Nearby speech can cause
warnings. Evaluate it with the intended exam rooms and explain the configured
policy to candidates before use.

The implementation classifies speech; it does not turn a loudness/RMS threshold
into a talking warning. Browser checks with the real local model detected a
synthetic spoken passage and produced zero voice warnings for a 16-second fixture
of fan-like hum, hiss and short typing-like bursts. This is a regression check,
not a measured false-positive rate across real exam environments.

The server stores counters and idempotent event IDs; retries cannot count the
same event twice. At the configured limit, the attempt becomes `policy_stopped`,
saved answers are locked, capture stops in the supplied frontend, and the proctor
session is closed with review required. It does not assign a failing grade or
declare misconduct. If the voice count limit is off, speech can still contribute
to an enabled total-point limit. Disabling
voice monitoring disables voice classification; microphone availability remains
a prerequisite.

Leaving fullscreen, hiding the tab or losing focus counts once per interruption.
The administrator can disable focus warnings/points while keeping the required
fullscreen and monitoring checks.
Answers lock immediately in the frontend and the candidate must explicitly
restore monitoring. The server rejects saves while a reported monitoring fault
is unresolved. The exam timer continues during interruptions.

Heartbeats run about every four seconds; camera analysis runs about every three
seconds. A reported monitoring fault lasting 15 seconds closes the attempt. No
heartbeat for 30 seconds also closes it. The background watchdog checks every
ten seconds, and every attempt request checks deadlines/faults immediately.
Refresh/resume cannot extend a deadline or clear counters. Candidates retain
their scoped token/client ID in session storage solely to restore their own tab.
Web Locks prevents the supplied UI from monitoring the same attempt in two tabs
of the same browser profile. A different client ID cannot submit answers or
monitoring events once the attempt is bound at start.

## Camera direction and policy points

Admins can independently enable sustained sideways head turns and estimated
gaze-away warnings. These are estimates of visible direction, **not a measure
of concentration, attention, intent or cheating**. The camera cannot establish
which screen or object someone is viewing. Configure accommodations and evaluate
the estimates with the actual room, camera position and learners before use.

The default observation duration is six seconds (configurable 3–30), with a
30-second cooldown per rule (configurable 10–300). A gap over eight seconds,
obstruction, multiple/missing faces or a return to normal resets the sustained
observation. Head-turn warnings apply only to left/right orientation. Gaze-away
warnings require a straight head position, avoiding double counting the same
orientation. Downward writing posture, closed eyes and mouth movement are not
scored by these rules. Camera-rule events come from server analysis of uploaded
frames; clients cannot submit `head_turn` or `gaze_away` signals. Uploaded camera
images still do not attest to a physical camera or identity.

Each enabled warning adds the administrator's points (0–1,000). Human-accepted
detector proposals, reviewed manual incidents and eligible administrator event
point edits also contribute to the attempt's `violation_score` while active.
This combined proctoring total never changes academic marks or saved answers.
`reviewed_violation_score` identifies the reviewed-event portion of that total;
the session's `suspicious_score` remains a review-risk total, not an exam grade.
Pending detections, VLM-only support, neutral observations and unreviewed browser
telemetry do not contribute to the attempt total. Controlled browser warnings
use the attempt's `/signals` endpoint; do not send duplicate browser reports.
The total
limit (1–10,000) can be disabled, or configured to **stop and lock** the attempt
(`policy_stopped`) or **submit saved answers for review** (`submitted`). Both
actions use `ended_reason=violation_score_limit` and require human review. They
do not mark the learner as failed. Camera/focus/voice counts, total points and
the current warning are visible to the candidate and administrator.

Each reviewed event records its included `exam_policy_points` (`null` means not
included). Repeated proposal acceptance does not add points twice. Rejections
and point corrections apply only the difference, including after closure;
they never reopen an attempt or change its saved answers. New contributions
are ignored before starting or after closure. Existing event points are not
backfilled during migration. Deadline and monitoring-loss closure take
precedence over a late review. A VLM-only proposal must be explicitly accepted
through the human proposal-review endpoint before contributing.

The candidate sees policy and point values before starting. Warnings are shown
visually; the candidate UI does not play speech back into its own voice detector.
The client tries to flush pending answers before camera checks and browser
signals. Auto-submission retains the last answers acknowledged by the server;
input still in flight or disconnected cannot be guaranteed saved.

## Browser limits and supported controls

Use current desktop Chrome or Edge over HTTPS. The frontend requires secure
camera/microphone access, fullscreen and Web Locks. Keyboard Lock is requested
where supported and common browser shortcuts are intercepted when delivered to
the page. Escape and operating-system safety shortcuts remain available.

A normal website **cannot** enumerate or close existing tabs/apps, prevent every
new tab/window, block OS minimize/app-switch keys, detect every external device,
or prove that browser telemetry is truthful. The preflight checklist asks the
candidate to close other tabs and applications; it does not pretend to verify
that. Hard OS restrictions require a separately deployed managed kiosk/exam
browser with its own trusted integration. No kiosk attestation is implemented.

## API and records

`POST /exam-attempts` is administrator-only and accepts `exam_id`,
`candidate_name`, `privacy_notice_version`, `lawful_basis_reference` and:

```json
{"policy":{
  "voice_monitoring":true,"voice_warning_limit":3,"end_on_voice_limit":false,
  "focus_monitoring":true,"focus_warning_limit":3,"end_on_focus_limit":false,
  "head_turn_monitoring":true,"gaze_away_monitoring":false,
  "voice_warning_points":5,"focus_warning_points":5,
  "head_turn_warning_points":5,"gaze_away_warning_points":3,
  "visual_sustain_seconds":6,"visual_cooldown_seconds":30,
  "score_limit_enabled":true,"violation_score_limit":20,"score_limit_action":"submit"
}}
```

The response supplies the attempt ID, proctor session ID, one-time-displayed
scoped session token and candidate URL. This is a bearer access token, not a
single-use claim code; protect it as a credential. Authentication uses the
existing `X-Session-Token` header on candidate requests.

| Endpoint suffix after `/exam-attempts/{id}` | Method | Purpose |
| --- | --- | --- |
| (none) | GET | Read state; questions withheld before successful preflight |
| `/start` | POST | Bind client ID and establish the server deadline |
| `/heartbeat` | POST | Report camera, microphone, device, fullscreen, focus and detector health |
| `/signals` | POST | Idempotent `voice_activity`, `attention_lost`, `attention_restored` reports |
| `/answers` | PUT | Save typed answers with the current `answer_revision` |
| `/submit` | POST | Save and close an active attempt |

An administrator in the same organization can read state through GET using
`X-API-Key`. Answer keys and reference solutions never appear in attempt state.
The policy is snapshotted at issuance and has no candidate update endpoint.
API compatibility defaults preserve the original count-based behavior when
new fields are omitted: camera rules and the point limit are disabled, speech/
focus warning points are zero, and count-limit closure is enabled.
Browser checks/reports remain untrusted; this is enforcement for the provided
client, not protection against a modified client.

Migration `0007_exam_delivery` adds attempts and signal IDs. Migration
`0009_exam_policy_points` adds direction-warning counters, the policy total and
temporal state without changing existing attempt policies. Back up the database
and encryption keys before upgrading. Proctoring-session deletion/retention
revokes candidate access and removes session evidence; encrypted exam answers,
policy, counters and issuance records remain separately in the attempt table.
Same-organization administrators can still read archived attempt records. Define
an institutional retention/deletion schedule for these assessment records; the
proctor-session retention task does not delete them automatically.

References: [VAD browser integration](https://docs.vad.ricky0123.com/user-guide/browser/),
[VAD API](https://docs.vad.ricky0123.com/user-guide/api/),
[browser keyboard-lock limits](https://developer.mozilla.org/en-US/docs/Web/API/Keyboard/lock).
