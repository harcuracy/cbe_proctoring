# Proctoring data handling for frontend integration

This records implementation behavior and decisions the platform and service
operator must agree before live use. It is not an approved privacy notice,
processing agreement, consent record or legal determination. No live policy,
retention configuration, employer access or age eligibility is changed by this
document.

## Data and recipients

| Data | Current behavior |
|---|---|
| Primary camera | Browser uploads sampled JPEG/PNG images over HTTPS to the proctoring backend. Local server models process them; this is not on-device-only processing or continuous-video storage. Encrypted observation/review snapshots may be retained. |
| Phone camera | QR pairing grants a separate camera-only credential. The latest uploaded desk image is stored encrypted and can be fetched by the scoped learner or an authorized organization administrator. WebRTC preview/signaling can also use configured STUN/TURN services. |
| Microphone | The supplied learner client runs voice activity detection locally and submits activity signals. This API does not upload raw microphone audio or identify the speaker. A replacement client must preserve that behavior or explicitly document its own different flow. |
| Identity enrollment | Optional admin-only, human-reviewed reference enrollment stores an encrypted experimental face descriptor and supports similarity checks. It is not required merely to issue an attempt, and does not establish liveness or independently validated identity assurance. |
| Optional hosted AI review | An explicit admin request can send selected proposal/context images to the configured external VLM provider. Uploads and detector flags alone do not enqueue these calls. Disabling hosted review does not disable local detection or evidence retention. |
| Lessons and generation | Course text/PDF excerpts are embedded/indexed and sent to the configured generation services as needed. Provider credentials stay on the backend. Generated private assignments contain marking guides; learner attempt responses exclude them. |
| Exam records | Candidate/exam/attempt identifiers, policy snapshots, saved answers, monitoring signals, review decisions and audit records are persisted. Browser/platform access must bind these to the authenticated assigned learner or authorized staff member. |

The deployment operator controls hosting region, storage/backups, encryption keys,
configured providers and administrative access. Confirm actual values and
provider-account data terms before writing customer promises. This implementation
does not certify a provider's retention, training settings or international
transfer arrangements.

## What camera scoring means here

Enabled sustained head/gaze warnings and human-approved visual incidents can add
proctoring points. They do not deduct academic marks. The combined policy total
can automatically submit saved answers or stop an attempt for review according to
its issued rules. VLM-only support can affect review-risk scoring; it cannot by
itself trigger the controlled attempt's submission limit. Neutral observations,
camera interruptions and movement reminders remain zero-point observations.

A product promise that camera data is **never scored** is incompatible with
enabled camera-derived proctoring points. The product/policy owner must reconcile
the disclosure and actual workflow. Setting selected point values to zero does
not by itself remove images, observations, flags or administrator review access.
Renaming a proctoring score does not change that processing behavior.

The service has organization-admin, candidate and paired-camera access; it has
no employer-specific role. Do not distribute an organization admin key to employer
users. The platform must enforce employer/staff permissions server-side and must
not forward evidence, descriptors, risk scores or review flags into employer
interfaces without the expressly approved access/disclosure policy. Generation
and private marking routes also belong behind platform authorization.

## References supplied at creation

Both session and attempt creation require:

- `privacy_notice_version`: the version/identifier of the actual notice shown to
  the learner, such as the organization's real `proctoring-notice-v2` document.
- `lawful_basis_reference`: an identifier for the actual approved processing
  record governing that assessment, provided by the responsible policy owner.

The API validates these as bounded strings and records them for traceability.
It does not retrieve the documents, determine their legal sufficiency, verify
consent/guardian authorization or prove that the notice was read. Keep personal,
medical and guardian details out of these reference fields. The platform must
implement the approved notice/acknowledgment and authorization workflow before
issuing a token.

## Retention boundaries

Implementation defaults are not signed retention terms; confirm deployed settings.

- `RETENTION_DAYS` defaults to 30 days after an ended proctoring session's
  `ended_at`. Hourly cleanup processes ended sessions and their linked evidence;
  active sessions are excluded. Cleanup is batched and failed storage cleanup is
  retried, so this is not an exact-time deletion guarantee.
- `AUDIT_RETENTION_DAYS` defaults to 90 days, with separate audit cleanup.
- The optional rolling VLM buffer defaults to a 20-second selection window and
  bounded frame count. It is distinct from retained proposal snapshots and
  completed review evidence; the buffer setting is not their retention deadline.
- Only the latest phone image is retained in its pairing record; ending/revoking
  pairing invalidates camera credentials but is not an immediate evidence-erasure
  promise. Session deletion/retention governs the linked retained record.
- Deleting a proctoring session revokes its access and removes linked evidence.
  Controlled attempt/answer records and academic grades are retained separately,
  with the attempt's session link removed. Course/module/lesson catalogs,
  generated-exam curriculum snapshots, course content, learner progress,
  generated exams and question history also do not use the proctor-session
  retention timer. The performance route remains accessible to the authorized
  platform server after the proctoring session is removed. There is no single
  candidate-wide erasure API covering all these stores.
- Backup, log, Qdrant and configured provider retention/deletion need separately
  agreed procedures. A successful session DELETE is not proof that third-party
  copies or backups were erased.

## Decisions to record before live use

Managed integration API keys store only a SHA-256 digest of a high-entropy random
credential, plus its organization, name, permissions, timestamps and rotation
links. Raw keys are returned only on creation/rotation; listing never returns the
secret or hash. Key lifecycle audit entries contain IDs and permission metadata,
not raw credentials. These records do not follow the proctor-session retention
timer. Revoking an integration key blocks its future authenticated requests; it
does not erase candidate records or revoke independently issued exam/phone tokens.

The responsible platform and operator should record the real notice and processing
references; enabled camera/voice/identity/AI features and accommodations; who may
review, appeal and receive data; actual hosting/providers; retention and deletion
across each store; and the support/incident process.

For under-18 candidates, the API has no age field, age gate or guardian workflow
and does not enforce an age-specific policy. The platform/policy owner must define
and implement the applicable eligibility, notice, authorization and safeguarding
flow before issuing credentials. This document does not invent a minimum age or
claim that an arbitrary guardian checkbox satisfies those decisions.

Capacity and detector accuracy also require representative validation. Passing
integration tests or receiving HTTP 200 does not establish suitability for a
particular institution or number of concurrent students.
