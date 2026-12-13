from datetime import datetime, timedelta, timezone
from io import BytesIO
import json
import logging
import os
from pathlib import Path
import secrets
import threading
import uuid
from typing import Literal

import cv2
import numpy as np
from PIL import Image, UnidentifiedImageError
from PIL.JpegImagePlugin import JpegImageFile
from PIL.PngImagePlugin import PngImageFile
from fastapi import APIRouter, Depends, File, Form, Header, HTTPException, Query, UploadFile
from fastapi.responses import Response
from sqlalchemy import func, or_, and_
from sqlalchemy.orm import Session

from app.ml.audio_analysis import analyze_audio_samples, decode_audio, decode_audio_evidence, prepare_audio_evidence
from app.ml.face_analysis import analyze_session_frame, extract_enrollment_embedding
from app.core.access_control import authorize, digest
from app.core.config import AUDIO_CONFIG, RUNTIME_CONFIG
from app.core.request_limits import allowed
from app.core.settings import integer
from app.core.database import get_db
from app.models.data_models import AuditRecord, OutboxMessage, ProctorEvent, ProctorScoringConfig, ProctorSession, VisualProposal
from app.schemas.api_models import DEFAULT_SCORING_CONFIG, AudioAnalysisResponse, EventResponse, EventScoreUpdateRequest, FrameAnalysisResponse, HeartbeatCheckResponse, IdentityResetRequest, ManualOffenseRequest, ReviewRequest, ScoringConfigSchema, ScoringConfigUpdate, SessionCreateRequest, SessionCreatedResponse, SessionDetailResponse, SessionStatusResponse, ViolationRequest
from app.schemas.api_models import effective_scoring_config
from app.core.evidence_storage import decrypt, encrypt, evidence_root, safe_path, write_evidence
from app.ml.risk_scoring import calculate_risk, calculate_warning_level
from app.services.spoken_warnings import build_spoken_warning

router = APIRouter(prefix="/sessions", tags=["Proctoring Sessions"])
logger = logging.getLogger(__name__)
EVIDENCE_DIR = evidence_root()
_inference_slots = threading.BoundedSemaphore(integer("INFERENCE_CONCURRENCY", 2))
VIOLATION_RULES = {
    "tab_switch": ("Tab Switching Detected", "tab_switch_points"),
    "window_minimized": ("Exam Window Minimized", "window_minimized_points"),
    "fullscreen_exit": ("Fullscreen Exit Detected", "fullscreen_exit_points"),
    "focus_lost": ("Window Focus Lost", "focus_lost_points"),
    "clipboard_attempt": ("Clipboard Copy/Paste Attempt", "clipboard_attempt_points"),
    "multiple_monitors": ("Client Reported Secondary Monitor", "multiple_monitors_points"),
    "split_screen": ("Client Reported Resized Exam Window", "split_screen_points"),
    "devtools_attempt": ("Client Reported Developer Tools Attempt", "devtools_attempt_points"),
    "background_audio": ("Client Reported Background Audio", "background_audio_points"),
}


def verify_access(session, x_api_key, x_session_token, *, admin=False):
    return authorize(session, x_api_key, x_session_token, admin=admin)


def _get_session_or_404(db, session_id):
    session = db.query(ProctorSession).filter(ProctorSession.id == session_id).with_for_update().first()
    if not session:
        raise HTTPException(404, "Proctoring session not found")
    return session


def _require_active_session(session):
    if session.status != "active":
        raise HTTPException(409, f"Session is already {session.status}")
    if session.token_expires_at <= datetime.utcnow():
        raise HTTPException(409, "Session has expired")
    if session.demo_attempt and session.demo_attempt.deadline <= datetime.utcnow():
        raise HTTPException(409, "Demo exam time is up")


def _audit(db, principal, action, session_id=None, **details):
    db.add(AuditRecord(organization_id=principal.organization_id, session_id=session_id, actor=principal.actor, action=action, details_json=json.dumps(details)))


def _get_global_scoring_config(db, organization_id="default"):
    row = db.query(ProctorScoringConfig).filter_by(organization_id=organization_id).first()
    return effective_scoring_config(json.loads(row.config_json) if row else {})


def _get_effective_scoring_config(db, session):
    return effective_scoring_config({**_get_global_scoring_config(db, session.organization_id), **(json.loads(session.custom_scoring_json) if session.custom_scoring_json else {})})


def _apply_termination_if_needed(session, now, scoring=None):
    # Signals request human review. Only /review can terminate or reopen an exam.
    cfg = scoring or DEFAULT_SCORING_CONFIG
    if session.status == "active" and (session.suspicious_score >= cfg["max_score_threshold"] or session.tab_switch_count >= cfg["max_tab_switches"]):
        session.review_required = True
    return session.status == "terminated"


def _to_status_response(session, spoken_warning=None, max_score_threshold=None):
    threshold = max_score_threshold or DEFAULT_SCORING_CONFIG["max_score_threshold"]
    data = {name: getattr(session, name) for name in SessionStatusResponse.model_fields if hasattr(session, name)}
    # Do not expose historic attention judgments as current assessments.
    data["concentration_status"] = "Not Assessed"
    if session.course_attempt:
        attempt = session.course_attempt
        data.update(exam_attempt_id=attempt.id, exam_attempt_status=attempt.status,
                    voice_warning_count=attempt.voice_warnings, focus_warning_count=attempt.focus_warnings,
                    head_turn_warning_count=attempt.head_turn_warnings, gaze_away_warning_count=attempt.gaze_away_warnings,
                    exam_violation_score=attempt.violation_score,
                    exam_reviewed_violation_score=attempt.reviewed_violation_score,
                    exam_policy_warning=json.loads(attempt.visual_state_json).get("latest_warning"))
    data.update(session_id=session.id, state_version=session.version_id, candidate_name=session.candidate_name or session.candidate_id, risk_level=calculate_risk(session.suspicious_score, threshold), warning_level=calculate_warning_level(session.suspicious_score, session.status == "terminated", threshold), terminate_exam=session.status == "terminated", spoken_warning=spoken_warning)
    return SessionStatusResponse(**data)


def _to_detail_response(db, session, threshold=None):
    events = db.query(ProctorEvent).filter_by(session_id=session.id).order_by(ProctorEvent.id.desc()).limit(100).all()
    count = db.query(func.count(ProctorEvent.id)).filter_by(session_id=session.id).scalar()
    return SessionDetailResponse(**_to_status_response(session, max_score_threshold=threshold).model_dump(), events=[_to_event_response(event) for event in events], event_count=count, has_more_events=count > len(events))


def _is_audio_evidence(path: str | None) -> bool:
    return bool(path and Path(path).name.startswith("audio_"))


def _session_violation_count(db, session_id: int) -> int:
    events_count = (
        db.query(func.count(ProctorEvent.id))
        .filter(
            ProctorEvent.session_id == session_id,
            ~ProctorEvent.event_type.startswith("observation_"),
            ProctorEvent.event_type != "heartbeat_gap",
        )
        .scalar()
    ) or 0
    proposals_count = (
        db.query(func.count(VisualProposal.id))
        .filter(
            VisualProposal.session_id == session_id,
            VisualProposal.accepted_event_id.is_(None),
        )
        .scalar()
    ) or 0
    return int(events_count) + int(proposals_count)


def _to_event_response(event):
    observation = event.event_type.startswith("observation_") or (event.event_type == "heartbeat_gap" and event.points == 0)
    is_audio = _is_audio_evidence(event.snapshot_path)
    return EventResponse(
        id=event.id,
        event_type=event.event_type,
        description=event.description,
        points=event.points,
        exam_policy_points=event.exam_policy_points,
        category="observation" if observation else "review_signal",
        snapshot_url=f"/sessions/{event.session_id}/events/{event.id}/snapshot" if event.snapshot_path and not is_audio else None,
        audio_url=f"/sessions/{event.session_id}/events/{event.id}/audio" if is_audio else None,
        created_at=event.created_at,
    )


def _enqueue(db, session, data, revoked=False):
    payload = {"organization_id": session.organization_id, "session_id": session.id, "revoked": revoked, "data": data}
    db.add(OutboxMessage(organization_id=session.organization_id, session_id=session.id, payload=json.dumps(payload)))


def _finish(db, session, *, revoked=False, spoken_warning=None):
    session.version_id += 1
    db.flush()
    threshold = _get_effective_scoring_config(db, session)["max_score_threshold"]
    response = _to_status_response(session, max_score_threshold=threshold, spoken_warning=spoken_warning)
    _enqueue(db, session, response.model_dump(mode="json"), revoked)
    db.commit()
    db.info.pop("new_evidence", None)
    db.refresh(session)
    return response


def _save_evidence_snapshot(session_id, image, now):
    ok, encoded = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), RUNTIME_CONFIG.evidence_jpeg_quality])
    if not ok:
        raise HTTPException(503, "Evidence encoding failed; frame was not recorded")
    relative = f"session_{session_id}/frame_{uuid.uuid4().hex}.jpg.enc"
    write_evidence(relative, encoded.tobytes(), EVIDENCE_DIR)
    return relative


def _decode_uploaded_image(contents):
    if not contents:
        raise HTTPException(400, "Empty camera frame received")
    if len(contents) > integer("MAX_FRAME_BYTES", 2097152):
        raise HTTPException(413, "Camera frame is too large")
    # Select only our approved decoders. Ultralytics replaces Image.open with a
    # fallback that attempts to install a HEIF plugin for unrecognized uploads.
    if contents.startswith(b"\x89PNG\r\n\x1a\n"):
        decoder = PngImageFile
    elif contents.startswith(b"\xff\xd8\xff"):
        decoder = JpegImageFile
    else:
        raise HTTPException(400, "Unable to decode camera frame; only JPEG and PNG images are accepted")
    try:
        with decoder(BytesIO(contents)) as image:
            if image.format not in ("JPEG", "PNG"):
                raise HTTPException(415, "Only JPEG and PNG images are accepted")
            width, height = image.size
            if width < 16 or height < 16 or width * height > integer("MAX_IMAGE_PIXELS", 2073600):
                raise HTTPException(413, "Camera frame dimensions are outside allowed limits")
            image.verify()
    except (UnidentifiedImageError, OSError, ValueError, SyntaxError, Image.DecompressionBombError) as exc:
        raise HTTPException(400, "Unable to decode camera frame") from exc
    decoded = cv2.imdecode(np.frombuffer(contents, np.uint8), cv2.IMREAD_COLOR)
    if decoded is None:
        raise HTTPException(400, "Unable to decode camera frame")
    return decoded


def _read_frame(frame):
    return _decode_uploaded_image(frame.file.read(integer("MAX_FRAME_BYTES", 2097152) + 1))


def check_session_heartbeat_gap(db, session, now, timeout_seconds=None):
    """Record camera connectivity warnings without changing scores or review state."""
    timeout = timeout_seconds or integer("HEARTBEAT_TIMEOUT_SECONDS", 15)
    gap = (now - (session.last_frame_at or session.started_at)).total_seconds()
    if gap <= timeout or (session.last_gap_reported_at and (now - session.last_gap_reported_at).total_seconds() < timeout):
        return []
    session.last_gap_reported_at = now
    description = f"Camera Stream Interrupted ({int(gap)}s gap)"
    db.add(ProctorEvent(session_id=session.id, event_type="heartbeat_gap", description=description, points=0, created_at=now))
    session.latest_event = description
    return [description]


@router.post("", response_model=SessionCreatedResponse, status_code=201)
def create_session(payload: SessionCreateRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    principal = authorize(None, x_api_key, None, admin=True)
    now, token = datetime.utcnow(), secrets.token_urlsafe(32)
    session = ProctorSession(organization_id=principal.organization_id, candidate_id=payload.candidate_id, candidate_name=payload.candidate_name or payload.candidate_id, external_exam_id=payload.external_exam_id, session_token=digest(token), token_expires_at=now + timedelta(seconds=integer("TOKEN_TTL_SECONDS", 14400)), started_at=now, last_heartbeat_at=now, privacy_notice_version=payload.privacy_notice_version, lawful_basis_reference=payload.lawful_basis_reference, custom_scoring_json=json.dumps(payload.scoring_config.model_dump(exclude_none=True, exclude_unset=True)) if payload.scoring_config else None)
    db.add(session)
    db.flush()
    _audit(db, principal, "session_created", session.id, privacy_notice_version=payload.privacy_notice_version, lawful_basis_reference=payload.lawful_basis_reference)
    db.commit()
    db.refresh(session)
    return SessionCreatedResponse(**_to_status_response(session, max_score_threshold=_get_effective_scoring_config(db, session)["max_score_threshold"]).model_dump(), session_token=token)


@router.get("/scoring-config", response_model=ScoringConfigSchema)
def get_scoring_config(db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    principal = authorize(None, x_api_key, None, admin=True)
    return _get_global_scoring_config(db, principal.organization_id)


@router.put("/scoring-config", response_model=ScoringConfigSchema)
def update_scoring_config(payload: ScoringConfigUpdate, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    principal = authorize(None, x_api_key, None, admin=True)
    row = db.query(ProctorScoringConfig).filter_by(organization_id=principal.organization_id).with_for_update().first()
    config = _get_global_scoring_config(db, principal.organization_id)
    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    config.update(patch)
    config = effective_scoring_config(config)
    if row is None:
        row = ProctorScoringConfig(organization_id=principal.organization_id)
        db.add(row)
    row.config_json, row.updated_at = json.dumps(config), datetime.utcnow()
    _audit(db, principal, "global_scoring_updated", changes=patch)
    db.commit()
    return config


@router.get("", response_model=list[SessionStatusResponse])
def list_sessions(status_filter: Literal["active", "completed", "terminated", "expired", "purging"] | None = Query(None, alias="status"), limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000), db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    principal = authorize(None, x_api_key, None, admin=True)
    query = db.query(ProctorSession).filter_by(organization_id=principal.organization_id)
    if status_filter:
        query = query.filter_by(status=status_filter)
    return [_to_status_response(item, max_score_threshold=_get_effective_scoring_config(db, item)["max_score_threshold"]) for item in query.order_by(ProctorSession.id.desc()).offset(offset).limit(limit).all()]


def scan_heartbeats(db, organization_id=None, timeout_seconds=None):
    now = datetime.utcnow()
    timeout = timeout_seconds or integer("HEARTBEAT_TIMEOUT_SECONDS", 15)
    due = now - timedelta(seconds=timeout)
    query = db.query(ProctorSession).filter_by(status="active")
    if organization_id is not None:
        query = query.filter_by(organization_id=organization_id)
    query = query.filter(or_(ProctorSession.token_expires_at <= now, and_(func.coalesce(ProctorSession.last_frame_at, ProctorSession.started_at) < due, or_(ProctorSession.last_gap_reported_at.is_(None), ProctorSession.last_gap_reported_at < due))))
    sessions = query.order_by(ProctorSession.id).with_for_update(skip_locked=True).limit(200).all()
    affected = []
    for session in sessions:
        if session.token_expires_at <= now:
            session.status, session.ended_at = "expired", now
            _enqueue(db, session, {"type": "session_expired", "session_id": session.id}, revoked=True)
        elif check_session_heartbeat_gap(db, session, now, timeout_seconds):
            affected.append(session.id)
            db.flush()
            _enqueue(db, session, _to_status_response(session, max_score_threshold=_get_effective_scoring_config(db, session)["max_score_threshold"]).model_dump(mode="json"))
    db.commit()
    return HeartbeatCheckResponse(checked_sessions=len(sessions), violations_logged=len(affected), affected_session_ids=affected)


@router.post("/check-heartbeats", response_model=HeartbeatCheckResponse)
def check_heartbeats(timeout_seconds: float | None = Query(None, gt=0), db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    principal = authorize(None, x_api_key, None, admin=True)
    return scan_heartbeats(db, principal.organization_id, timeout_seconds)


@router.put("/{session_id}/scoring-config", response_model=ScoringConfigSchema)
def update_session_scoring_config(session_id: int, payload: ScoringConfigUpdate, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    patch = payload.model_dump(exclude_unset=True, exclude_none=True)
    overrides = json.loads(session.custom_scoring_json or "{}")
    overrides.update(patch)
    session.custom_scoring_json = json.dumps(overrides)
    if any(key.startswith("movement_reminder_") for key in patch):
        session.movement_warning_state = None
    _audit(db, principal, "session_scoring_updated", session.id, changes=patch)
    _finish(db, session)
    return _get_effective_scoring_config(db, session)


@router.get("/{session_id}/scoring-config", response_model=ScoringConfigSchema)
def get_session_scoring_config(session_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, None, admin=True)
    return _get_effective_scoring_config(db, session)


@router.get("/{session_id}", response_model=SessionDetailResponse)
def get_session(session_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token)
    return _to_detail_response(db, session, _get_effective_scoring_config(db, session)["max_score_threshold"])


@router.get("/{session_id}/events", response_model=list[EventResponse])
def list_events(session_id: int, limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0), db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token)
    return [_to_event_response(event) for event in db.query(ProctorEvent).filter_by(session_id=session.id).order_by(ProctorEvent.id.desc()).offset(offset).limit(limit).all()]


@router.post("/{session_id}/end", response_model=SessionStatusResponse)
def end_session(session_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    if session.status == "active":
        session.status, session.ended_at, session.look_away_since = "completed", datetime.utcnow(), None
    _audit(db, principal, "session_ended", session.id)
    return _finish(db, session)


@router.post("/{session_id}/enroll-face", response_model=SessionStatusResponse)
def enroll_face(session_id: int, review_reference: str = Form(..., min_length=3, max_length=128), frame: UploadFile = File(...), db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    _require_active_session(session)
    if not review_reference.strip():
        raise HTTPException(422, "Identity review reference is required")
    if session.face_enrolled:
        raise HTTPException(409, "Enrollment is locked; an administrator must reset it with an audit reason")
    image = _read_frame(frame)
    if not _inference_slots.acquire(blocking=False):
        raise HTTPException(503, "Inference capacity is busy; retry shortly", headers={"Retry-After": "1"})
    try:
        embedding = extract_enrollment_embedding(image)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    finally:
        _inference_slots.release()
    session.face_embedding = encrypt(json.dumps(embedding).encode()).decode()
    session.face_enrolled, session.identity_reviewed = True, True
    session.identity_verified = False  # A subsequent live frame must match the trusted reference.
    _audit(db, principal, "identity_enrolled", session.id, review_reference=review_reference)
    return _finish(db, session)


@router.post("/{session_id}/reset-identity", response_model=SessionStatusResponse)
def reset_identity(session_id: int, payload: IdentityResetRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    session.face_embedding = None
    session.face_enrolled = session.identity_reviewed = session.identity_verified = False
    session.frame_challenge_hash = session.frame_challenge_expires_at = None
    _audit(db, principal, "identity_reset", session.id, reason=payload.reason)
    return _finish(db, session)


@router.post("/{session_id}/rotate-token", response_model=SessionCreatedResponse)
def rotate_token(session_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    _require_active_session(session)
    token = secrets.token_urlsafe(32)
    session.session_token = digest(token)
    session.token_expires_at = datetime.utcnow() + timedelta(seconds=integer("TOKEN_TTL_SECONDS", 14400))
    session.frame_challenge_hash = session.frame_challenge_expires_at = None
    _audit(db, principal, "token_rotated", session.id)
    response = _finish(db, session, revoked=True)
    return SessionCreatedResponse(**response.model_dump(), session_token=token)


def _issue_frame_challenge(session, now):
    nonce = secrets.token_urlsafe(24)
    expires_at = now + timedelta(seconds=RUNTIME_CONFIG.frame_challenge_ttl_seconds)
    session.frame_challenge_hash = digest(nonce)
    session.frame_challenge_expires_at = expires_at
    return nonce, expires_at


@router.post("/{session_id}/frame-challenge")
def frame_challenge(session_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token)
    _require_active_session(session)
    nonce, expires_at = _issue_frame_challenge(session, datetime.utcnow())
    db.commit()
    return {"challenge": nonce, "expires_at": expires_at.replace(tzinfo=timezone.utc)}


@router.get("/{session_id}/events/{event_id}/snapshot")
def get_event_snapshot(session_id: int, event_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token)
    event = db.query(ProctorEvent).filter_by(id=event_id, session_id=session_id).first()
    if not event or not event.snapshot_path or _is_audio_evidence(event.snapshot_path):
        raise HTTPException(404, "Evidence snapshot not found")
    path = safe_path(event.snapshot_path, EVIDENCE_DIR)
    try:
        contents = decrypt(path.read_bytes())
    except FileNotFoundError as exc:
        raise HTTPException(404, "Evidence snapshot file missing") from exc
    except OSError as exc:
        raise HTTPException(503, "Evidence storage unavailable") from exc
    _audit(db, principal, "evidence_accessed", session.id, event_id=event_id)
    db.commit()
    return Response(contents, media_type="image/jpeg")


@router.get("/{session_id}/events/{event_id}/audio")
def get_event_audio(session_id: int, event_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    event = db.query(ProctorEvent).filter_by(id=event_id, session_id=session_id).first()
    if not event or not _is_audio_evidence(event.snapshot_path):
        raise HTTPException(404, "Audio evidence not found")
    path = safe_path(event.snapshot_path, EVIDENCE_DIR)
    try:
        stored = decrypt(path.read_bytes())
    except FileNotFoundError as exc:
        raise HTTPException(404, "Audio evidence file missing") from exc
    except OSError as exc:
        raise HTTPException(503, "Evidence storage unavailable") from exc
    payload, media_type = decode_audio_evidence(stored, event.snapshot_path)
    _audit(db, principal, "audio_evidence_accessed", session.id, event_id=event_id)
    db.commit()
    return Response(payload, media_type=media_type, headers={"Cache-Control": "no-store"})


@router.post("/{session_id}/analyze-frame", response_model=FrameAnalysisResponse)
def analyze_frame(session_id: int, frame: UploadFile = File(...), x_frame_challenge: str | None = Header(None), db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token)
    _require_active_session(session)
    now = datetime.utcnow()
    if not x_frame_challenge or not session.frame_challenge_hash or not secrets.compare_digest(digest(x_frame_challenge), session.frame_challenge_hash) or not session.frame_challenge_expires_at or session.frame_challenge_expires_at <= now:
        raise HTTPException(409, "Get a fresh frame challenge before uploading; each challenge is single-use")
    image = _read_frame(frame)
    if not _inference_slots.acquire(blocking=False):
        raise HTTPException(503, "Inference capacity is busy; retry shortly", headers={"Retry-After": "1"})
    try:
        scoring = _get_effective_scoring_config(db, session)
        times = dict(db.query(ProctorEvent.event_type, func.max(ProctorEvent.created_at)).filter_by(session_id=session_id).group_by(ProctorEvent.event_type).all())
        proposal_times = db.query(VisualProposal.event_type, func.max(VisualProposal.created_at)).filter_by(session_id=session_id).group_by(VisualProposal.event_type).all()
        for event_type, created_at in proposal_times:
            times[event_type] = max(times.get(event_type, created_at), created_at)
        reference = json.loads(decrypt(session.face_embedding.encode())) if session.face_embedding else None
        analysis = analyze_session_frame(image, reference, session.look_away_since, times, now, session.candidate_name, scoring)
    finally:
        _inference_slots.release()
    gap_warnings = check_session_heartbeat_gap(db, session, now)
    analysis["observations"].extend({"event_type": "heartbeat_gap", "description": warning} for warning in gap_warnings)
    from app.services.movement_warnings import update_movement_warning
    movement_warning = update_movement_warning(session, analysis, now, scoring)
    if movement_warning:
        analysis["spoken_warning"] = movement_warning
        description = "Repeated left/right head turns; a neutral reminder was issued"
        analysis["observations"].append({"event_type": "observation_movement_reminder", "description": description})
        analysis["observation_events"].append(("observation_movement_reminder", description, 0))
    from app.services.visual_proposals import split_detections, create_proposals, summary as proposal_summary
    from app.api.attempt_api import camera_policy
    policy_warning = camera_policy(db, session, analysis, now)
    if policy_warning:
        analysis["spoken_warning"] = policy_warning
        analysis["observation_events"].append(("observation_exam_camera_warning", policy_warning, 0))
    new_detections, proposals = split_detections(db, session.id, analysis["triggered_events"])
    observation_events = analysis.get("observation_events", [])
    snapshot = _save_evidence_snapshot(session.id, image, now) if new_detections or observation_events else None
    if snapshot:
        db.info.setdefault("new_evidence", []).append(safe_path(snapshot, EVIDENCE_DIR))
    proposals.extend(create_proposals(db, session.id, new_detections, snapshot, now))
    warning_threshold = int(scoring["spoken_warning_after_violations"])
    if new_detections and not policy_warning:
        analysis["spoken_warning"] = (
            build_spoken_warning(session, new_detections[0][0])
            if _session_violation_count(db, session.id) >= warning_threshold
            else None
        )
    elif not policy_warning and not movement_warning and warning_threshold > 1:
        if _session_violation_count(db, session.id) < warning_threshold:
            analysis["spoken_warning"] = None
    for event_type, description, _ in observation_events:
        db.add(ProctorEvent(session_id=session.id, event_type=event_type, description=description, points=0, snapshot_path=snapshot, created_at=now))
    for field in ("face_count", "eye_status", "head_status", "mouth_status", "concentration_status", "phone_detected", "identity_verified", "look_away_since"):
        setattr(session, field, analysis[field])
    session.identity_verified = bool(session.identity_reviewed and session.face_enrolled and analysis["identity_verified"])
    session.last_frame_at = session.last_heartbeat_at = now
    session.frame_challenge_hash = session.frame_challenge_expires_at = None
    from app.services.vlm_jobs import capture_for_review
    try:
        with db.begin_nested():
            vlm = ({"vlm_status": "disabled", "vlm_review_id": None} if session.demo_attempt else
                   capture_for_review(db, session, image, analysis, scoring, now))
    except Exception:
        logger.warning("VLM frame admission failed; primary frame analysis continues")
        vlm = {"vlm_status": "unavailable", "vlm_review_id": None}
    _apply_termination_if_needed(session, now, scoring)
    next_challenge, next_expires = _issue_frame_challenge(session, now) if session.status == "active" else (None, None)
    status = _finish(db, session, spoken_warning=analysis["spoken_warning"])
    data = {**analysis, **status.model_dump(), **vlm, "snapshot_saved": bool(snapshot), "events_triggered": [], "visual_proposals": [proposal_summary(row) for row in proposals], "spoken_warning": analysis["spoken_warning"], "spoken_warning_cooldown_seconds": scoring["movement_reminder_cooldown_seconds"], "observations_recorded": bool(observation_events or gap_warnings), "next_frame_challenge": next_challenge, "next_frame_challenge_expires_at": next_expires}
    return FrameAnalysisResponse(**data)


@router.post("/{session_id}/analyze-audio", response_model=AudioAnalysisResponse)
def analyze_audio(session_id: int, audio: UploadFile = File(...), db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    """Run server-side spectral voice detection; store compressed audio evidence only when speech triggers."""
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token)
    _require_active_session(session)
    if not allowed("audio:" + str(session.id), 60):
        raise HTTPException(429, "Audio rate limit exceeded", headers={"Retry-After": "60"})
    raw = audio.file.read(AUDIO_CONFIG.max_audio_bytes + 1)
    samples, sample_rate, container = decode_audio(raw)
    analysis = analyze_audio_samples(samples, sample_rate)
    now = datetime.utcnow()
    session.last_heartbeat_at = now
    scoring = _get_effective_scoring_config(db, session)
    audio_saved, event_id, audio_url, spoken_warning = False, None, None, None
    committed_via_finish = False

    if analysis["speech_detected"]:
        latest_voice = (
            db.query(ProctorEvent)
            .filter(
                ProctorEvent.session_id == session.id,
                ProctorEvent.event_type.in_(("background_audio", "observation_exam_policy_voice")),
            )
            .order_by(ProctorEvent.created_at.desc(), ProctorEvent.id.desc())
            .first()
        )
        in_cooldown = bool(
            latest_voice and (now - latest_voice.created_at).total_seconds() < AUDIO_CONFIG.cooldown_seconds
        )
        if not in_cooldown:
            attempt = session.course_attempt if session.course_attempt and session.course_attempt.status == "active" else None
            if attempt is not None:
                from app.api.attempt_api import ExamPolicy, apply_policy_limits, record_policy_warning

                policy = ExamPolicy.model_validate_json(attempt.policy_json)
                if policy.voice_monitoring:
                    encoded, suffix = prepare_audio_evidence(samples, sample_rate, raw, container)
                    rel_path = f"session_{session.id}/audio_{uuid.uuid4().hex}.{suffix}"
                    write_evidence(rel_path, encoded, EVIDENCE_DIR)
                    db.info.setdefault("new_evidence", []).append(safe_path(rel_path, EVIDENCE_DIR))
                    attempt.last_voice_at = now
                    record_policy_warning(db, attempt, session, policy, "voice", now)
                    spoken_warning = json.loads(attempt.visual_state_json).get("latest_spoken_warning")
                    db.flush()
                    event = (
                        db.query(ProctorEvent)
                        .filter_by(session_id=session.id, event_type="observation_exam_policy_voice", created_at=now)
                        .order_by(ProctorEvent.id.desc())
                        .first()
                    )
                    if event is not None:
                        event.snapshot_path = rel_path
                        event_id = event.id
                        audio_url = f"/sessions/{session.id}/events/{event.id}/audio"
                    apply_policy_limits(db, attempt, session, policy, commit=False)
                    status = _finish(db, session, spoken_warning=spoken_warning)
                    audio_saved = True
                    committed_via_finish = True
            else:
                encoded, suffix = prepare_audio_evidence(samples, sample_rate, raw, container)
                rel_path = f"session_{session.id}/audio_{uuid.uuid4().hex}.{suffix}"
                write_evidence(rel_path, encoded, EVIDENCE_DIR)
                db.info.setdefault("new_evidence", []).append(safe_path(rel_path, EVIDENCE_DIR))
                points = scoring["background_audio_points"]
                description = f"Speech detected ({analysis['voiced_ms']}ms)"
                event = ProctorEvent(
                    session_id=session.id,
                    event_type="background_audio",
                    description=description,
                    points=points,
                    snapshot_path=rel_path,
                    created_at=now,
                )
                db.add(event)
                db.flush()
                event_id = event.id
                audio_url = f"/sessions/{session.id}/events/{event.id}/audio"
                final_warning = points > 0 and session.suspicious_score < scoring["max_score_threshold"] and (session.suspicious_score + points) >= scoring["max_score_threshold"]
                session.suspicious_score += points
                session.latest_event = description
                if _session_violation_count(db, session.id) >= int(scoring["spoken_warning_after_violations"]):
                    spoken_warning = build_spoken_warning(session, "background_audio", final_warning=final_warning)
                _apply_termination_if_needed(session, now, scoring)
                status = _finish(db, session, spoken_warning=spoken_warning)
                audio_saved = True
                committed_via_finish = True

    if not committed_via_finish:
        db.commit()
        db.refresh(session)
        status = _to_status_response(session, max_score_threshold=scoring["max_score_threshold"])

    data = {
        **status.model_dump(),
        "speech_detected": analysis["speech_detected"],
        "confidence": analysis["confidence"],
        "duration_ms": analysis["duration_ms"],
        "voiced_ms": analysis["voiced_ms"],
        "audio_saved": audio_saved,
        "event_id": event_id,
        "audio_url": audio_url,
        "spoken_warning": spoken_warning,
        "spoken_warning_cooldown_seconds": scoring["movement_reminder_cooldown_seconds"],
    }
    return AudioAnalysisResponse(**data)


@router.post("/{session_id}/violation", response_model=SessionStatusResponse)
def record_violation(session_id: int, payload: ViolationRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token)
    _require_active_session(session)
    description, key = VIOLATION_RULES[payload.violation_type]
    scoring, now = _get_effective_scoring_config(db, session), datetime.utcnow()
    check_session_heartbeat_gap(db, session, now)
    points = scoring[key]
    spoken_warning = None
    if points:
        db.add(ProctorEvent(session_id=session_id, event_type=payload.violation_type, description=description, points=points, created_at=now))
        db.flush()
        session.suspicious_score += points
        session.latest_event = description
    if payload.violation_type == "tab_switch":
        session.tab_switch_count += 1
    if (points or payload.violation_type == "tab_switch") and _session_violation_count(db, session.id) >= int(scoring["spoken_warning_after_violations"]):
        score_near_limit = points > 0 and session.suspicious_score < scoring["max_score_threshold"] and (session.suspicious_score + points) >= scoring["max_score_threshold"]
        tabs_near_limit = payload.violation_type == "tab_switch" and session.tab_switch_count == max(1, scoring["max_tab_switches"] - 1)
        spoken_warning = build_spoken_warning(session, payload.violation_type, final_warning=bool(score_near_limit or tabs_near_limit))
    _apply_termination_if_needed(session, now, scoring)
    return _finish(db, session, spoken_warning=spoken_warning)


@router.patch("/{session_id}/events/{event_id}", response_model=SessionDetailResponse)
def update_event_score(session_id: int, event_id: int, payload: EventScoreUpdateRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    event = db.query(ProctorEvent).filter_by(id=event_id, session_id=session_id).first()
    if not event:
        raise HTTPException(404, "Proctoring event not found")
    if (event.event_type.startswith("observation_") or event.event_type == "heartbeat_gap") and payload.points:
        raise HTTPException(422, "Neutral observations and camera interruptions cannot receive points; record a separate reviewed incident with a reason")
    _audit(db, principal, "event_points_adjusted", session.id, event_id=event_id, old_points=event.points, new_points=payload.points, reason=payload.reason)
    event.points = payload.points
    if payload.description and payload.description.strip():
        event.description = payload.description.strip()
    db.flush()
    session.suspicious_score = int(db.query(func.coalesce(func.sum(ProctorEvent.points), 0)).filter_by(session_id=session_id).scalar())
    from app.api.attempt_api import sync_reviewed_event_points
    proposal = db.query(VisualProposal).filter_by(accepted_event_id=event.id).first()
    reviewed_points = event.points if not proposal or proposal.status == "human_accepted" else 0
    sync_reviewed_event_points(db, session, event, reviewed_points, datetime.utcnow())
    _apply_termination_if_needed(session, datetime.utcnow(), _get_effective_scoring_config(db, session))
    _finish(db, session)
    return _to_detail_response(db, session, _get_effective_scoring_config(db, session)["max_score_threshold"])


@router.post("/{session_id}/manual-offense", response_model=SessionDetailResponse)
def record_manual_offense(session_id: int, payload: ManualOffenseRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    _require_active_session(session)
    if not payload.description.strip():
        raise HTTPException(422, "Description is required")
    if payload.event_type.strip().startswith("observation_") or payload.event_type.strip() == "heartbeat_gap":
        raise HTTPException(422, "Neutral observation event types are reserved for automated observations")
    event = ProctorEvent(session_id=session_id, event_type=payload.event_type.strip(), description=payload.description.strip(), points=payload.points)
    db.add(event)
    db.flush()
    session.suspicious_score += payload.points
    session.latest_event = payload.description.strip()
    from app.api.attempt_api import sync_reviewed_event_points
    sync_reviewed_event_points(db, session, event, event.points, datetime.utcnow())
    _audit(db, principal, "manual_offense_added", session.id, points=payload.points, event_type=payload.event_type)
    _apply_termination_if_needed(session, datetime.utcnow(), _get_effective_scoring_config(db, session))
    _finish(db, session)
    return _to_detail_response(db, session, _get_effective_scoring_config(db, session)["max_score_threshold"])


@router.post("/{session_id}/review", response_model=SessionStatusResponse)
def review_session(session_id: int, payload: ReviewRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    if payload.decision == "terminate":
        _require_active_session(session)
        session.status, session.ended_at = "terminated", datetime.utcnow()
    elif payload.decision == "reopen":
        if session.status != "terminated" or session.token_expires_at <= datetime.utcnow():
            raise HTTPException(409, "Only a non-expired terminated session can be reopened")
        session.status, session.ended_at = "active", None
    session.review_required = False
    _audit(db, principal, "human_review", session.id, decision=payload.decision, reason=payload.reason)
    return _finish(db, session)


@router.get("/{session_id}/audit")
def session_audit(session_id: int, limit: int = Query(100, ge=1, le=100), offset: int = Query(0, ge=0), db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    authorize(session, x_api_key, x_session_token, admin=True)
    rows = db.query(AuditRecord).filter_by(organization_id=session.organization_id, session_id=session.id).order_by(AuditRecord.id.desc()).offset(offset).limit(limit).all()
    return [{"id": row.id, "actor": row.actor, "action": row.action, "details": json.loads(row.details_json), "created_at": row.created_at.replace(tzinfo=timezone.utc)} for row in rows]


def purge_session(db, session, principal, reason):
    if session.course_attempt and session.course_attempt.status in ("ready", "active"):
        session.course_attempt.status = "policy_stopped"
        session.course_attempt.ended_reason = "proctor_session_deleted"
    session.status, session.ended_at = "purging", session.ended_at or datetime.utcnow()
    _enqueue(db, session, {"type": "session_deleted", "session_id": session.id}, revoked=True)
    db.commit()
    # Only paths belonging to this session may be removed. Retain the tombstone
    # if storage fails, so the retention job can retry rather than lose the index.
    directory = safe_path(f"session_{session.id}", EVIDENCE_DIR)
    try:
        if directory.exists():
            for path in directory.iterdir():
                if path.is_symlink() or not path.is_file():
                    raise OSError("Unexpected evidence directory entry")
                safe_path(str(path.relative_to(EVIDENCE_DIR)), EVIDENCE_DIR).unlink()
            directory.rmdir()
    except OSError as exc:
        raise HTTPException(503, "Deletion is pending; storage cleanup will be retried") from exc
    _audit(db, principal, "session_deleted", session.id, reason=reason)
    db.query(OutboxMessage).filter_by(session_id=session.id).filter(OutboxMessage.delivered_at.is_(None)).delete(synchronize_session=False)
    _enqueue(db, session, {"type": "session_deleted", "session_id": session.id}, revoked=True)
    db.delete(session)
    db.commit()


@router.delete("/{session_id}")
def delete_session(session_id: int, reason: str = Query(..., min_length=3, max_length=255), db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, x_api_key, x_session_token, admin=True)
    purge_session(db, session, principal, reason)
    return {"deleted_session_id": session_id}
