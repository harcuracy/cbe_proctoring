from datetime import datetime
import json
import os
from pathlib import Path
import secrets
import uuid

import cv2
import numpy as np
from fastapi import (
    APIRouter,
    Depends,
    File,
    Header,
    HTTPException,
    Query,
    UploadFile,
    status,
)
from fastapi.responses import FileResponse
from sqlalchemy import func
from sqlalchemy.orm import Session

from app.ai.proctor_engine import (
    _build_spoken_warning,
    analyze_session_frame,
    extract_enrollment_embedding,
)
from app.ai.websocket_manager import manager
from app.database.database import get_db
from app.models.session import ProctorEvent, ProctorScoringConfig, ProctorSession
from app.schemas.proctor import (
    DEFAULT_SCORING_CONFIG,
    EventResponse,
    EventScoreUpdateRequest,
    FrameAnalysisResponse,
    HeartbeatCheckResponse,
    ManualOffenseRequest,
    ScoringConfigSchema,
    ScoringConfigUpdate,
    SessionCreateRequest,
    SessionDetailResponse,
    SessionStatusResponse,
    ViolationRequest,
)
from app.utils.risk_calculator import calculate_risk, calculate_warning_level

router = APIRouter(prefix="/sessions", tags=["Proctoring Sessions"])

EVIDENCE_DIR = Path(__file__).resolve().parents[2] / "evidence"
VIOLATION_RULES: dict[str, tuple[str, str]] = {
    "tab_switch": ("Tab Switching Detected", "tab_switch_points"),
    "window_minimized": ("Exam Window Minimized", "window_minimized_points"),
    "fullscreen_exit": ("Fullscreen Exit Detected", "fullscreen_exit_points"),
    "focus_lost": ("Window Focus Lost", "focus_lost_points"),
    "clipboard_attempt": ("Clipboard Copy/Paste Attempt", "clipboard_attempt_points"),
    "multiple_monitors": ("Secondary Monitor Detected", "multiple_monitors_points"),
    "split_screen": (
        "Split-Screen or Resized Exam Window Detected",
        "split_screen_points",
    ),
    "devtools_attempt": (
        "Browser Developer Tools Attempt Detected",
        "devtools_attempt_points",
    ),
    "background_audio": (
        "Background Voice or Room Audio Detected",
        "background_audio_points",
    ),
}


def verify_access(
    session: ProctorSession | None, x_api_key: str | None, x_session_token: str | None
) -> None:
    """Validate optional X-API-Key and per-session X-Session-Token headers."""
    configured_key = os.getenv("PROCTOR_API_KEY", "").strip()

    if x_api_key is not None:
        if not configured_key or not secrets.compare_digest(x_api_key, configured_key):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid API key"
            )

    if session is not None and x_session_token is not None:
        if not secrets.compare_digest(x_session_token, session.session_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid session token"
            )

    if configured_key:
        valid_api_key = x_api_key is not None and secrets.compare_digest(
            x_api_key, configured_key
        )
        valid_session_token = (
            session is not None
            and x_session_token is not None
            and secrets.compare_digest(x_session_token, session.session_token)
        )
        if not (valid_api_key or valid_session_token):
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Authentication required",
            )


def _get_session_or_404(db: Session, session_id: int) -> ProctorSession:
    """Fetch a proctoring session by ID or raise HTTP 404."""
    session = db.query(ProctorSession).filter(ProctorSession.id == session_id).first()
    if not session:
        raise HTTPException(status_code=404, detail="Proctoring session not found")
    return session


def _require_active_session(session: ProctorSession) -> None:
    """Ensure the session is active before accepting new frames or violations."""
    if session.status != "active":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Session is already {session.status}",
        )


def _get_global_scoring_config(db: Session) -> dict[str, int]:
    """Load the active global admin scoring configuration merged over defaults."""
    config = dict(DEFAULT_SCORING_CONFIG)
    row = db.query(ProctorScoringConfig).filter(ProctorScoringConfig.id == 1).first()
    if row and row.config_json:
        stored = json.loads(row.config_json)
        for key, value in stored.items():
            if key in config and value is not None:
                config[key] = int(value)
    return config


def _merge_session_scoring(
    base_config: dict[str, int], session: ProctorSession | None
) -> dict[str, int]:
    """Apply per-session scoring overrides onto a base scoring configuration."""
    config = dict(base_config)
    if session is not None and session.custom_scoring_json:
        overrides = json.loads(session.custom_scoring_json)
        for key, value in overrides.items():
            if key in config and value is not None:
                config[key] = int(value)
    return config


def _get_effective_scoring_config(
    db: Session, session: ProctorSession | None = None
) -> dict[str, int]:
    """Resolve effective scoring configuration for a session (global + per-session overrides)."""
    return _merge_session_scoring(_get_global_scoring_config(db), session)


def _save_global_scoring_config(
    db: Session, updates: ScoringConfigUpdate
) -> dict[str, int]:
    """Persist partial admin scoring configuration updates to the database."""
    config = _get_global_scoring_config(db)
    patch = updates.model_dump(exclude_unset=True, exclude_none=True)
    for key, value in patch.items():
        if key in config:
            config[key] = int(value)

    row = db.query(ProctorScoringConfig).filter(ProctorScoringConfig.id == 1).first()
    now = datetime.utcnow()
    if row is None:
        row = ProctorScoringConfig(
            id=1, config_json=json.dumps(config), updated_at=now
        )
        db.add(row)
    else:
        row.config_json = json.dumps(config)
        row.updated_at = now
    db.commit()
    return config


def _apply_termination_if_needed(
    session: ProctorSession,
    now: datetime,
    scoring: dict[str, int] | None = None,
) -> bool:
    """Terminate the session when score or tab-switch thresholds are exceeded."""
    cfg = scoring or DEFAULT_SCORING_CONFIG
    should_terminate = (
        session.suspicious_score >= cfg["max_score_threshold"]
        or session.tab_switch_count >= cfg["max_tab_switches"]
    )
    if should_terminate and session.status == "active":
        session.status = "terminated"
        session.ended_at = now
        session.look_away_since = None
    return session.status == "terminated"


def _to_status_response(
    session: ProctorSession,
    spoken_warning: str | None = None,
    max_score_threshold: int | None = None,
) -> SessionStatusResponse:
    """Convert a ProctorSession ORM row into a status response schema."""
    terminated = session.status == "terminated"
    threshold = (
        int(max_score_threshold)
        if max_score_threshold is not None
        else _merge_session_scoring(DEFAULT_SCORING_CONFIG, session)[
            "max_score_threshold"
        ]
    )
    display_name = session.candidate_name or session.candidate_id
    warning_text = spoken_warning
    if warning_text is None and session.concentration_status == "Not Concentrating":
        warning_text = _build_spoken_warning(
            candidate_name=display_name,
            concentration_status=session.concentration_status,
            face_count=session.face_count,
            head_status=session.head_status,
            eye_status=session.eye_status,
            mouth_status=session.mouth_status,
            phone_detected=session.phone_detected,
            identity_verified=session.identity_verified,
            seated_peer_count=1 if session.face_count > 1 else 0,
        )
    return SessionStatusResponse(
        session_id=session.id,
        candidate_id=session.candidate_id,
        candidate_name=display_name,
        external_exam_id=session.external_exam_id,
        session_token=session.session_token,
        status=session.status,
        suspicious_score=session.suspicious_score,
        risk_level=calculate_risk(session.suspicious_score, threshold),
        warning_level=calculate_warning_level(
            session.suspicious_score, terminated, threshold
        ),
        terminate_exam=terminated,
        tab_switch_count=session.tab_switch_count,
        face_count=session.face_count,
        eye_status=session.eye_status,
        head_status=session.head_status,
        mouth_status=session.mouth_status,
        concentration_status=session.concentration_status,
        spoken_warning=warning_text,
        phone_detected=session.phone_detected,
        face_enrolled=session.face_enrolled,
        identity_verified=session.identity_verified,
        latest_event=session.latest_event,
        started_at=session.started_at,
        last_heartbeat_at=session.last_heartbeat_at,
        ended_at=session.ended_at,
    )


def _to_event_response(event: ProctorEvent) -> EventResponse:
    """Serialize a ProctorEvent ORM row including its evidence snapshot URL."""
    snapshot_url = (
        f"/sessions/{event.session_id}/events/{event.id}/snapshot"
        if event.snapshot_path
        else None
    )
    return EventResponse(
        id=event.id,
        event_type=event.event_type,
        description=event.description,
        points=event.points,
        snapshot_url=snapshot_url,
        created_at=event.created_at,
    )


def _to_detail_response(
    session: ProctorSession,
    max_score_threshold: int | None = None,
) -> SessionDetailResponse:
    """Serialize a ProctorSession ORM row with its full violation event history."""
    base = _to_status_response(session, max_score_threshold=max_score_threshold)
    events = [_to_event_response(event) for event in session.events]
    return SessionDetailResponse(**base.model_dump(), events=events)


def _save_evidence_snapshot(session_id: int, image: np.ndarray, now: datetime) -> str:
    """Save a compressed JPEG evidence snapshot for a visual violation."""
    session_dir = EVIDENCE_DIR / f"session_{session_id}"
    session_dir.mkdir(parents=True, exist_ok=True)
    filename = f"frame_{now.strftime('%Y%m%d_%H%M%S_%f')}_{uuid.uuid4().hex[:8]}.jpg"
    file_path = session_dir / filename
    cv2.imwrite(str(file_path), image, [int(cv2.IMWRITE_JPEG_QUALITY), 75])
    return f"session_{session_id}/{filename}"


def check_session_heartbeat_gap(
    db: Session,
    session: ProctorSession,
    now: datetime,
    timeout_seconds: float | None = None,
    scoring: dict[str, int] | None = None,
) -> list[str]:
    """Record a violation when the camera stream stops reporting past timeout."""
    timeout = (
        timeout_seconds
        if timeout_seconds is not None
        else float(os.getenv("HEARTBEAT_TIMEOUT_SECONDS", "15"))
    )
    gap = (now - session.last_heartbeat_at).total_seconds()
    if gap <= timeout:
        return []

    cfg = scoring or _get_effective_scoring_config(db, session)
    points = cfg["heartbeat_gap_points"]
    if points <= 0:
        session.last_heartbeat_at = now
        return []

    description = f"Camera Stream Interrupted ({int(gap)}s gap)"
    db.add(
        ProctorEvent(
            session_id=session.id,
            event_type="heartbeat_gap",
            description=description,
            points=points,
            created_at=now,
        )
    )
    session.suspicious_score += points
    session.latest_event = description
    session.last_heartbeat_at = now
    _apply_termination_if_needed(session, now, cfg)
    return [description]


def _decode_uploaded_image(contents: bytes) -> np.ndarray:
    """Validate and decode uploaded image bytes into a BGR OpenCV array."""
    if not contents:
        raise HTTPException(status_code=400, detail="Empty camera frame received")
    np_array = np.frombuffer(contents, np.uint8)
    image = cv2.imdecode(np_array, cv2.IMREAD_COLOR)
    if image is None:
        raise HTTPException(status_code=400, detail="Unable to decode camera frame")
    return image


def _get_last_event_times(db: Session, session_id: int) -> dict[str, datetime]:
    """Load the most recent timestamp per event_type from the database for cooldowns."""
    rows = (
        db.query(ProctorEvent.event_type, func.max(ProctorEvent.created_at))
        .filter(ProctorEvent.session_id == session_id)
        .group_by(ProctorEvent.event_type)
        .all()
    )
    return {event_type: ts for event_type, ts in rows if ts is not None}


@router.post(
    "", response_model=SessionStatusResponse, status_code=status.HTTP_201_CREATED
)
def create_session(
    payload: SessionCreateRequest,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
):
    """Create and start a new headless proctoring session for a candidate."""
    verify_access(None, x_api_key, None)
    now = datetime.utcnow()
    candidate_name = (payload.candidate_name or payload.candidate_id).strip()
    custom_scoring_json: str | None = None
    if payload.scoring_config is not None:
        overrides = payload.scoring_config.model_dump(
            exclude_unset=True, exclude_none=True
        )
        if overrides:
            custom_scoring_json = json.dumps(overrides)

    session = ProctorSession(
        candidate_id=payload.candidate_id,
        candidate_name=candidate_name,
        external_exam_id=payload.external_exam_id,
        custom_scoring_json=custom_scoring_json,
        session_token=secrets.token_urlsafe(24),
        started_at=now,
        last_heartbeat_at=now,
    )
    db.add(session)
    db.commit()
    db.refresh(session)
    max_threshold = _get_effective_scoring_config(db, session)["max_score_threshold"]
    return _to_status_response(session, max_score_threshold=max_threshold)


@router.get("/scoring-config", response_model=ScoringConfigSchema)
def get_scoring_config(
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
):
    """Return the active admin-configured violation point values and thresholds."""
    verify_access(None, x_api_key, None)
    return ScoringConfigSchema(**_get_global_scoring_config(db))


@router.put("/scoring-config", response_model=ScoringConfigSchema)
def update_scoring_config(
    payload: ScoringConfigUpdate,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
):
    """Update the global admin violation point values and termination thresholds."""
    verify_access(None, x_api_key, None)
    updated = _save_global_scoring_config(db, payload)
    return ScoringConfigSchema(**updated)


@router.get("", response_model=list[SessionStatusResponse])
def list_sessions(
    status_filter: str | None = Query(default=None, alias="status"),
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
):
    """List proctoring sessions ordered from newest to oldest."""
    verify_access(None, x_api_key, None)
    query = db.query(ProctorSession)
    if status_filter:
        query = query.filter(ProctorSession.status == status_filter)
    sessions = query.order_by(ProctorSession.id.desc()).all()
    global_cfg = _get_global_scoring_config(db)
    return [
        _to_status_response(
            session,
            max_score_threshold=_merge_session_scoring(global_cfg, session)[
                "max_score_threshold"
            ],
        )
        for session in sessions
    ]


@router.post("/check-heartbeats", response_model=HeartbeatCheckResponse)
async def check_heartbeats(
    timeout_seconds: float | None = Query(default=None, gt=0),
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
):
    """Scan active sessions and log violations for timed-out camera heartbeats."""
    verify_access(None, x_api_key, None)
    now = datetime.utcnow()
    active_sessions = (
        db.query(ProctorSession).filter(ProctorSession.status == "active").all()
    )
    global_cfg = _get_global_scoring_config(db)

    affected_sessions: list[ProctorSession] = []
    violations_logged = 0
    for session in active_sessions:
        session_cfg = _merge_session_scoring(global_cfg, session)
        gap_events = check_session_heartbeat_gap(
            db, session, now, timeout_seconds, scoring=session_cfg
        )
        if gap_events:
            affected_sessions.append(session)
            violations_logged += len(gap_events)

    if affected_sessions:
        db.commit()
        for session in affected_sessions:
            db.refresh(session)
            max_threshold = _merge_session_scoring(global_cfg, session)[
                "max_score_threshold"
            ]
            await manager.broadcast(
                _to_status_response(
                    session, max_score_threshold=max_threshold
                ).model_dump(mode="json"),
                session_id=session.id,
            )

    return HeartbeatCheckResponse(
        checked_sessions=len(active_sessions),
        violations_logged=violations_logged,
        affected_session_ids=[session.id for session in affected_sessions],
    )


@router.put("/{session_id}/scoring-config", response_model=ScoringConfigSchema)
def update_session_scoring_config(
    session_id: int,
    payload: ScoringConfigUpdate,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Set or update admin-configured violation point overrides for a single session."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)
    existing_overrides = (
        json.loads(session.custom_scoring_json) if session.custom_scoring_json else {}
    )
    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    existing_overrides.update(patch)
    session.custom_scoring_json = json.dumps(existing_overrides)
    db.commit()
    db.refresh(session)
    return ScoringConfigSchema(**_get_effective_scoring_config(db, session))


@router.get("/{session_id}", response_model=SessionDetailResponse)
def get_session(
    session_id: int,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Retrieve current status, risk metrics, and violation history for a session."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)
    max_threshold = _get_effective_scoring_config(db, session)["max_score_threshold"]
    return _to_detail_response(session, max_score_threshold=max_threshold)


@router.post("/{session_id}/end", response_model=SessionStatusResponse)
def end_session(
    session_id: int,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Mark an active proctoring session as completed."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)
    if session.status == "active":
        session.status = "completed"
        session.ended_at = datetime.utcnow()
        session.look_away_since = None
        db.commit()
        db.refresh(session)
    max_threshold = _get_effective_scoring_config(db, session)["max_score_threshold"]
    return _to_status_response(session, max_score_threshold=max_threshold)


@router.post("/{session_id}/enroll-face", response_model=SessionStatusResponse)
async def enroll_face(
    session_id: int,
    frame: UploadFile = File(...),
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Enroll or update a candidate's reference face embedding for identity matching."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)
    _require_active_session(session)

    image = _decode_uploaded_image(await frame.read())
    try:
        embedding = extract_enrollment_embedding(image)
    except ValueError as err:
        raise HTTPException(status_code=400, detail=str(err))

    session.face_embedding = json.dumps(embedding)
    session.face_enrolled = True
    session.identity_verified = True
    db.commit()
    db.refresh(session)
    max_threshold = _get_effective_scoring_config(db, session)["max_score_threshold"]
    return _to_status_response(session, max_score_threshold=max_threshold)


@router.get("/{session_id}/events/{event_id}/snapshot")
def get_event_snapshot(
    session_id: int,
    event_id: int,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Stream the saved JPEG evidence snapshot for a recorded violation event."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)

    event = (
        db.query(ProctorEvent)
        .filter(ProctorEvent.id == event_id, ProctorEvent.session_id == session_id)
        .first()
    )
    if not event or not event.snapshot_path:
        raise HTTPException(status_code=404, detail="Evidence snapshot not found")

    evidence_root = EVIDENCE_DIR.resolve()
    file_path = (evidence_root / event.snapshot_path).resolve()
    if not file_path.is_relative_to(evidence_root) or not file_path.is_file():
        raise HTTPException(status_code=404, detail="Evidence snapshot file missing")

    return FileResponse(str(file_path), media_type="image/jpeg")


@router.post("/{session_id}/analyze-frame", response_model=FrameAnalysisResponse)
async def analyze_frame(
    session_id: int,
    frame: UploadFile = File(...),
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Analyze an uploaded webcam frame and update the session's proctoring state."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)
    _require_active_session(session)

    image = _decode_uploaded_image(await frame.read())
    now = datetime.utcnow()
    scoring = _get_effective_scoring_config(db, session)
    candidate_name = session.candidate_name or session.candidate_id

    gap_events = check_session_heartbeat_gap(db, session, now, scoring=scoring)
    last_event_times = _get_last_event_times(db, session_id)
    ref_embedding = (
        json.loads(session.face_embedding) if session.face_embedding else None
    )

    analysis = analyze_session_frame(
        frame=image,
        ref_embedding=ref_embedding,
        look_away_since=session.look_away_since,
        last_event_times=last_event_times,
        now=now,
        candidate_name=candidate_name,
        scoring_config=scoring,
    )

    snapshot_path: str | None = None
    snapshot_saved = False
    if analysis["triggered_events"]:
        snapshot_path = _save_evidence_snapshot(session.id, image, now)
        snapshot_saved = True

    triggered_descriptions: list[str] = list(gap_events)
    for event_type, description, points in analysis["triggered_events"]:
        db.add(
            ProctorEvent(
                session_id=session.id,
                event_type=event_type,
                description=description,
                points=points,
                snapshot_path=snapshot_path,
                created_at=now,
            )
        )
        session.suspicious_score += points
        session.latest_event = description
        triggered_descriptions.append(description)

    if analysis["auto_enrolled_embedding"] is not None:
        session.face_embedding = json.dumps(analysis["auto_enrolled_embedding"])
        session.face_enrolled = True

    session.face_count = analysis["face_count"]
    session.eye_status = analysis["eye_status"]
    session.head_status = analysis["head_status"]
    session.mouth_status = analysis["mouth_status"]
    session.concentration_status = analysis["concentration_status"]
    session.phone_detected = analysis["phone_detected"]
    session.identity_verified = analysis["identity_verified"]
    session.look_away_since = analysis["look_away_since"]
    session.last_heartbeat_at = now
    terminated = _apply_termination_if_needed(session, now, scoring)

    db.commit()
    db.refresh(session)

    response = FrameAnalysisResponse(
        session_id=session.id,
        candidate_name=candidate_name,
        face_count=session.face_count,
        eye_status=session.eye_status,
        head_status=session.head_status,
        mouth_status=session.mouth_status,
        concentration_status=session.concentration_status,
        spoken_warning=analysis["spoken_warning"],
        supervisor_present=analysis["supervisor_present"],
        phone_detected=session.phone_detected,
        camera_obstructed=analysis["camera_obstructed"],
        book_detected=analysis["book_detected"],
        second_laptop_detected=analysis["second_laptop_detected"],
        face_enrolled=session.face_enrolled,
        identity_verified=session.identity_verified,
        identity_similarity=analysis["identity_similarity"],
        snapshot_saved=snapshot_saved,
        yaw_deg=analysis["yaw_deg"],
        pitch_deg=analysis["pitch_deg"],
        roll_deg=analysis["roll_deg"],
        gaze_ratio=analysis["gaze_ratio"],
        mar=analysis["mar"],
        events_triggered=triggered_descriptions,
        suspicious_score=session.suspicious_score,
        risk_level=calculate_risk(
            session.suspicious_score, scoring["max_score_threshold"]
        ),
        warning_level=calculate_warning_level(
            session.suspicious_score, terminated, scoring["max_score_threshold"]
        ),
        terminate_exam=terminated,
        latest_event=session.latest_event,
    )
    await manager.broadcast(response.model_dump(mode="json"), session_id=session.id)
    return response


@router.post("/{session_id}/violation", response_model=SessionStatusResponse)
async def record_violation(
    session_id: int,
    payload: ViolationRequest,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Record a client-reported browser violation and re-evaluate session risk."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)
    _require_active_session(session)

    rule = VIOLATION_RULES.get(payload.violation_type)
    if rule is None:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid violation type. Allowed: {', '.join(VIOLATION_RULES)}",
        )

    description, points_key = rule
    scoring = _get_effective_scoring_config(db, session)
    points = scoring[points_key]
    now = datetime.utcnow()

    if points > 0:
        db.add(
            ProctorEvent(
                session_id=session.id,
                event_type=payload.violation_type,
                description=description,
                points=points,
                created_at=now,
            )
        )
        session.suspicious_score += points
        session.latest_event = description

    if payload.violation_type == "tab_switch":
        session.tab_switch_count += 1
    session.last_heartbeat_at = now
    _apply_termination_if_needed(session, now, scoring)

    db.commit()
    db.refresh(session)

    candidate_name = session.candidate_name or session.candidate_id
    spoken_warning = (
        f"{candidate_name}, {description.lower()}. Please concentrate on your exam."
        if points > 0
        else None
    )
    response = _to_status_response(
        session,
        spoken_warning=spoken_warning,
        max_score_threshold=scoring["max_score_threshold"],
    )
    await manager.broadcast(response.model_dump(mode="json"), session_id=session.id)
    return response


@router.patch("/{session_id}/events/{event_id}", response_model=SessionDetailResponse)
async def update_event_score(
    session_id: int,
    event_id: int,
    payload: EventScoreUpdateRequest,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Allow an admin to dismiss or adjust points on a recorded violation event."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)

    event = (
        db.query(ProctorEvent)
        .filter(ProctorEvent.id == event_id, ProctorEvent.session_id == session_id)
        .first()
    )
    if not event:
        raise HTTPException(status_code=404, detail="Proctoring event not found")

    event.points = payload.points
    if payload.description is not None:
        cleaned_desc = payload.description.strip()
        if cleaned_desc:
            event.description = cleaned_desc
    db.flush()

    total_points = (
        db.query(func.coalesce(func.sum(ProctorEvent.points), 0))
        .filter(ProctorEvent.session_id == session_id)
        .scalar()
    )
    session.suspicious_score = int(total_points or 0)

    scoring = _get_effective_scoring_config(db, session)
    now = datetime.utcnow()
    if (
        session.status == "terminated"
        and session.suspicious_score < scoring["max_score_threshold"]
        and session.tab_switch_count < scoring["max_tab_switches"]
    ):
        session.status = "active"
        session.ended_at = None
    else:
        _apply_termination_if_needed(session, now, scoring)

    db.commit()
    db.refresh(session)

    max_threshold = scoring["max_score_threshold"]
    await manager.broadcast(
        _to_status_response(session, max_score_threshold=max_threshold).model_dump(
            mode="json"
        ),
        session_id=session.id,
    )
    return _to_detail_response(session, max_score_threshold=max_threshold)


@router.post("/{session_id}/manual-offense", response_model=SessionDetailResponse)
async def record_manual_offense(
    session_id: int,
    payload: ManualOffenseRequest,
    db: Session = Depends(get_db),
    x_api_key: str | None = Header(default=None),
    x_session_token: str | None = Header(default=None),
):
    """Allow a human proctor/admin to manually log a custom offense and assign points."""
    session = _get_session_or_404(db, session_id)
    verify_access(session, x_api_key, x_session_token)

    event_type = payload.event_type.strip() or "manual_admin_flag"
    description = payload.description.strip()
    if not description:
        raise HTTPException(status_code=400, detail="Offense description is required")

    scoring = _get_effective_scoring_config(db, session)
    now = datetime.utcnow()

    db.add(
        ProctorEvent(
            session_id=session.id,
            event_type=event_type,
            description=description,
            points=payload.points,
            created_at=now,
        )
    )
    session.suspicious_score += payload.points
    session.latest_event = description
    _apply_termination_if_needed(session, now, scoring)

    db.commit()
    db.refresh(session)

    candidate_name = session.candidate_name or session.candidate_id
    spoken_warning = (
        f"{candidate_name}, {description.lower()}. Please concentrate on your exam."
        if payload.points > 0 and session.status == "active"
        else None
    )
    max_threshold = scoring["max_score_threshold"]
    await manager.broadcast(
        _to_status_response(
            session,
            spoken_warning=spoken_warning,
            max_score_threshold=max_threshold,
        ).model_dump(mode="json"),
        session_id=session.id,
    )
    return _to_detail_response(session, max_score_threshold=max_threshold)
