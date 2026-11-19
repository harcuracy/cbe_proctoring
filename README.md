# Headless AI Exam Proctoring Service

A lightweight, headless computer-vision and telemetry proctoring service built with **FastAPI, SQLAlchemy, OpenCV, MediaPipe FaceMesh, and YOLO26 (`yolo26n.pt`)**.

Designed to integrate into any external exam platform or LMS via REST and WebSockets, without bundling a separate frontend UI or LMS user/question management layer.

---

## Key Capabilities

- **Stateless, Thread-Safe CV Engine**: Uses MediaPipe `FaceMesh(static_image_mode=True, refine_landmarks=True)` protected by a lock so concurrent HTTP frame uploads across sessions never bleed temporal state.
- **Database-Backed Session Isolation**: Cooldown timestamps, sustained gaze timers, and reference face embeddings are stored per `session_id` in SQLite/PostgreSQL so multiple workers or restarts remain consistent.
- **Face Identity Verification**: Enroll a candidate via `POST /sessions/{session_id}/enroll-face` (or auto-enroll on the first straight single-face frame) and flag impersonation (`Face Identity Mismatch Detected`, `+15` points).
- **Computer Vision Checks**:
  - **Missing Face Detection** (`face_count == 0`): `+5` points (admin-configurable)
  - **Multiple Faces Detection** (`face_count > 1`): `+5` points (filters out distant background invigilators using foreground face scale and differentiates standing supervisors from seated peers)
  - **3D Head & Neck Pose Estimation (`cv2.solvePnP` + eye-axis roll)**: Computes `yaw_deg`, `pitch_deg`, and neck tilt `roll_deg` in degrees (`Looking Left/Right/Up/Down`, `Neck Tilted Left/Right`, `+2` points or `+4` points for severe turns)
  - **Iris Gaze Tracking**: Uses MediaPipe refined iris landmarks (`468`, `473`) to compute normalized gaze ratio (`Looking Away`, `+2` points)
  - **Context-Aware Mouth & Talking Detection (`mar`)**: Computes Mouth Aspect Ratio to detect talking while looking away or sustained talking (`+3` to `+5` points) while ignoring silent question reading (`Silent Reading`, `0` points) and standing-supervisor interactions (`0` points)
  - **Personalized Spoken Warnings**: Tracks `concentration_status` and generates name-addressed `spoken_warning` prompts (`"<Name>, you are not concentrating..."`) spoken aloud in the browser
  - **YOLO26 Mobile Phone Detection** (`ENABLE_PHONE_DETECTION=true`, `YOLO_MODEL=yolo26n.pt`): `+10` points (uses student-workspace ROI and person-to-phone attribution to ignore phones held by lecturers or bystanders)
- **Admin-Configurable Scoring**: Customize all violation points and termination thresholds via `GET /sessions/scoring-config`, `PUT /sessions/scoring-config`, or per-session `PUT /sessions/{session_id}/scoring-config`.
- **Heartbeat Gap Watchdog**: Detects stalled camera frame streams exceeding `HEARTBEAT_TIMEOUT_SECONDS` (default `15`s) both during frame uploads and via a background watchdog / `POST /sessions/check-heartbeats` (`Camera Stream Interrupted`, `+10` points).
- **Violation Evidence Snapshots**: Saves compressed JPEG frames on visual violations under `backend/evidence/session_{id}/` and serves them via `GET /sessions/{session_id}/events/{event_id}/snapshot`.
- **Client Telemetry Violations**:
  - `tab_switch` (`+5` points; auto-terminates on the 3rd switch)
  - `fullscreen_exit` (`+5` points)
  - `focus_lost` (`+3` points)
  - `clipboard_attempt` (`+5` points)
- **Session Token & API Key Security**: Generates a unique `session_token` per session (`X-Session-Token` header) alongside optional global `PROCTOR_API_KEY` (`X-API-Key` header).
- **Real-Time WebSocket Feeds**:
  - Session-scoped feed: `WS /ws/sessions/{session_id}`
  - Global monitor feed: `WS /ws/proctor`

---

## API Endpoints

| Method | Path | Description |
|---|---|---|
| `GET` | `/` | Service health check |
| `POST` | `/sessions` | Start a new proctoring session (returns `session_token`) |
| `GET` | `/sessions` | List proctoring sessions (optional `?status=active\|completed\|terminated`) |
| `GET` | `/sessions/scoring-config` | Get admin-configured violation point values and thresholds |
| `PUT` | `/sessions/scoring-config` | Update global admin violation point values and thresholds |
| `PUT` | `/sessions/{session_id}/scoring-config` | Set per-session violation point overrides |
| `POST` | `/sessions/check-heartbeats` | Scan active sessions for camera stream timeouts |
| `GET` | `/sessions/{session_id}` | Get session status, risk level, and recorded violation events |
| `POST` | `/sessions/{session_id}/enroll-face` | Enroll or update candidate reference face embedding |
| `POST` | `/sessions/{session_id}/analyze-frame` | Analyze an uploaded webcam image frame (`multipart/form-data`) |
| `POST` | `/sessions/{session_id}/violation` | Record a browser violation (`tab_switch`, `fullscreen_exit`, `focus_lost`, `clipboard_attempt`) |
| `GET` | `/sessions/{session_id}/events/{event_id}/snapshot` | Download JPEG evidence snapshot for a visual violation |
| `POST` | `/sessions/{session_id}/end` | End an active session as `completed` |
| `WS` | `/ws/sessions/{session_id}` | Live WebSocket stream for a single session |
| `WS` | `/ws/proctor` | Live WebSocket stream across all sessions |

Interactive OpenAPI / Swagger docs are served at `http://127.0.0.1:8000/docs`.

---

## Local Setup & Run

```bash
cd backend
python -m venv venv
venv\Scripts\activate
pip install -r requirements.txt
uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Environment variables (`backend/.env`):

```env
DATABASE_URL=sqlite:///./proctoring.db
CORS_ORIGINS=http://localhost:5173
ENABLE_PHONE_DETECTION=true
YOLO_MODEL=yolo26n.pt
HEARTBEAT_TIMEOUT_SECONDS=15
PROCTOR_API_KEY=
```
