# Phone camera before an exam

The controlled exam page can require a second camera on a phone. Before starting,
the candidate scans the laptop's QR code, taps **Allow camera and connect** on the
phone, approves the browser permission, positions the rear camera to show their
desk, then confirms the picture on the laptop. The phone page must stay open.
The phone requests video only; it does not request microphone access.

Administrators control **Require a QR-paired phone camera** in the default exam
policy (`second_camera_required`). New organizations default to enabled. Existing
saved policies and issued attempts keep their original settings. Saving a default
affects future attempts, not those already issued. Issue an explicit policy with
the field set to false when an approved accommodation needs another arrangement.

## Delivery and monitoring

The QR points to `/camera.html` on the exam website. Its two-minute pairing secret
is in the URL fragment, removed immediately by the phone page. QR images are
generated locally, without a third-party QR service. Each code admits one phone;
retrying the same claim ID is idempotent until the code expires. Generating a new
QR revokes the previous phone. Do not share screenshots of an unused QR.

WebRTC sends live video directly to the laptop when connectivity permits. The
phone also uploads a JPEG every five seconds. The laptop uses those photos as a
fallback when direct video is unavailable. The interface identifies photo mode.
Only the latest phone image is retained, encrypted in the database, at a maximum
dimension of 640 pixels. Phone images do not run through the front-camera face,
gaze, phone or glasses detectors and do not create VLM requests or penalty points.
They are an additional view for the candidate and authorized human reviewer.

When required, the server rejects exam start until a fresh image and explicit
laptop confirmation exist for that exam window. A phone image older than 15
seconds is unavailable: answer saves are blocked and monitoring becomes unhealthy.
The existing monitoring-loss policy can then end the attempt for review. Re-pair
and confirm the replacement view during the reconnection window. This is not an
automatic misconduct finding. The primary webcam remains required separately.

Finishing the exam or revoking the pairing invalidates camera access. The phone
polls every two seconds and stops its media tracks when access ends. Closing its
page or tapping **Disconnect** also stops capture. The last encrypted image stays
with the proctoring session for review until session deletion/retention removes it;
database backups follow the operator's separate retention policy.

## Replacement UI contract

`A` below means `/exam-attempts/{attempt_id}/second-camera`; `P` means
`/second-cameras/{pair_id}`. Candidate routes use `X-Session-Token`. The phone's
separate `X-Camera-Token` cannot read questions, answers or administration APIs.

| Method and path | Request / behavior |
|---|---|
| `POST A/pair` | `{client_id}`; returns `pair_id`, `camera_path` and expiry. Render the absolute same-origin path as a QR. |
| `POST P/claim` | `{code, claim_id}`; no auth header; returns the camera-only token and ICE servers. Use a random stable claim ID of 32–128 URL-safe characters. |
| `GET A` | Pairing state, freshness, confirmation, ICE servers and phone offer; candidate or scoped admin. |
| `GET P` | Phone-only status and laptop answer. |
| `POST P/challenge` | Returns a single-use challenge valid for 15 seconds. |
| `POST P/frame` | Multipart `frame` JPEG/PNG, camera token plus `X-Camera-Challenge`; capture after obtaining the challenge. |
| `GET A/frame` | Latest JPEG; candidate or scoped admin; admin reads are audited. |
| `POST A/confirm` | `{client_id}`; requires a fresh phone image. |
| `POST P/offer` | Phone WebRTC `{type: "offer", sdp}` with gathered ICE candidates. |
| `POST A/answer` | Laptop WebRTC `{type: "answer", sdp}` with gathered ICE candidates. |
| `POST A/revoke` | Candidate revokes the phone credential. |
| `POST P/disconnect` | Phone revokes its own credential. |

Preserve SDP whitespace and line endings. Description bodies are limited to
32,000 characters. Get another challenge for each image; do not reuse challenges
after rejection or expiry. HTTP 401/404 means credentials/pairing are invalid;
409 can mean an ended exam, used pairing, stale image or conflicting update;
429 includes a retry delay. Keep all tokens private and out of query strings,
logs, analytics and shared Postman exports. HTTPS is required on actual phones.

The supplied page collects video after an explicit click and browser permission.
An API upload and QR pairing do not establish device identity, camera placement,
liveness or absence of hidden devices. Use the preview and human review for those
checks; a browser cannot prevent substituted media or sharing a pairing code.

## Network configuration

Direct WebRTC uses STUN by default. Restricted networks may need a TURN service
for continuous live video; five-second HTTPS photos continue without TURN.
Optional backend variables `SECOND_CAMERA_TURN_URLS` (comma-separated `turn:` or
`turns:` URLs) and `SECOND_CAMERA_TURN_SECRET` support TURN REST shared-secret
authentication. The server returns one-hour credentials, never the shared secret.
Configure these variables on the backend container through the deployment's
private environment/secret configuration; they are not frontend build variables.
No TURN server is provisioned by this feature. Consider relay traffic and image
upload/database costs when sizing concurrent exams. There are no hosted AI costs
from this phone-camera flow.

Verification covers isolated backend authorization, expiry, revocation, freshness,
encrypted storage, rate limits and both signaling roles, plus a Chromium browser
flow with simulated devices. Physical iOS/Android cameras and target networks need
a device pilot before requiring this feature for candidates.
