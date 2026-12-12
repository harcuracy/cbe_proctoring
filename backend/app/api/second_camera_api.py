"""Single-use QR pairing, camera-only credentials and optional WebRTC signaling."""
import base64
import calendar
from datetime import timedelta
import hashlib
import hmac
import os
import secrets
from typing import Annotated, Literal
import uuid

import cv2
from fastapi import APIRouter, Depends, File, Header, HTTPException, UploadFile
from fastapi.responses import Response
from pydantic import ConfigDict, Field
from sqlalchemy.orm import Session

from app.core.access_control import Principal, authorize, digest
from app.api.attempt_api import ClientId, client, exam_for, load, now, refresh
from app.core.database import get_db
from app.models.data_models import CourseExamAttempt, ProctorSession, SecondCamera
from app.core.evidence_storage import decrypt, encrypt, safe_path
from app.ml.object_detection import detect_second_camera_objects
from app.services.exam_generation import StrictModel
from app.api.knowledge_api import opened, sealed
from app.core.request_limits import allowed
from app.services.visual_proposals import create_proposals, split_detections, summary as proposal_summary
from app.api.session_api import EVIDENCE_DIR, _audit, _get_effective_scoring_config, _inference_slots, _read_frame, _save_evidence_snapshot

router = APIRouter(tags=["Second Camera"])
Secret = Annotated[str, Field(min_length=32, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]


class PairRequest(StrictModel):
    client_id: ClientId


class ClaimRequest(StrictModel):
    code: Secret
    claim_id: Secret


class CameraClaimed(StrictModel):
    pair_id: str
    camera_token: str = Field(description="Secret camera-only credential. Keep on the paired phone; send as X-Camera-Token, never in URLs/logs.", json_schema_extra={"format": "password"})
    exam_title: str
    ice_servers: list[dict]
    frame_interval_seconds: int


class Description(StrictModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=False)
    type: Literal["offer", "answer"]
    sdp: Annotated[str, Field(min_length=5, max_length=32000)]


def ice_servers(pair_id):
    servers = [{"urls": "stun:stun.l.google.com:19302"}]
    urls = [x.strip() for x in os.getenv("SECOND_CAMERA_TURN_URLS", "").split(",") if x.strip()]
    secret = os.getenv("SECOND_CAMERA_TURN_SECRET", "")
    if urls and secret:
        if any(not x.startswith(("turn:", "turns:")) for x in urls):
            raise HTTPException(503, "Second-camera relay configuration is invalid")
        username = f"{calendar.timegm(now().timetuple()) + 3600}:{pair_id}"
        credential = base64.b64encode(hmac.new(secret.encode(), username.encode(), hashlib.sha1).digest()).decode()
        servers.append({"urls": urls, "username": username, "credential": credential})
    return servers


def available(row, session, current=None):
    current = current or now()
    return bool(row and row.token_hash and row.session_token_hash == session.session_token
        and row.confirmed_at and row.last_frame_at and current - row.last_frame_at <= timedelta(seconds=15))


def ready(db, attempt, session, client_id=None):
    row = db.query(SecondCamera).filter_by(attempt_id=attempt.id).first()
    return available(row, session) and row.desktop_client_id == (client_id or attempt.client_id)


def end_pair(db, attempt):
    row = db.query(SecondCamera).filter_by(attempt_id=attempt.id).first()
    if row:
        row.token_hash = row.token_encrypted = row.code_hash = None
        row.offer_encrypted = row.answer_encrypted = row.challenge_hash = None


def owner(db, attempt_id, key, token, *, active=False):
    attempt, session = load(db, attempt_id, key, token)
    if active and attempt.status not in ("ready", "active"):
        raise HTTPException(409, "This examination has ended")
    row = db.query(SecondCamera).filter_by(attempt_id=attempt.id).with_for_update().first()
    return attempt, session, row


def camera(db, pair_id, token, *, claiming=False):
    candidate = db.get(SecondCamera, pair_id)
    if not candidate:
        raise HTTPException(404, "Camera pairing not found")
    attempt = db.get(CourseExamAttempt, candidate.attempt_id)
    session = db.query(ProctorSession).filter_by(id=candidate.session_id).with_for_update().first()
    if not attempt or not session:
        raise HTTPException(404, "Camera pairing not found")
    db.refresh(attempt, with_for_update=True)
    db.refresh(candidate, with_for_update=True)
    if not claiming and (not token or not candidate.token_hash or not secrets.compare_digest(candidate.token_hash, digest(token))):
        raise HTTPException(401, "Camera access is invalid or revoked")
    if not session or candidate.session_token_hash != session.session_token or session.token_expires_at <= now():
        raise HTTPException(401, "Camera access is invalid or revoked")
    refresh(db, attempt, session)
    if attempt.status not in ("ready", "active") or session.status != "active":
        raise HTTPException(409, "This examination has ended")
    return attempt, session, candidate


def limited(key, count):
    if not allowed("second-camera:" + key, count):
        raise HTTPException(429, "Camera request limit exceeded", headers={"Retry-After": "60"})


def owner_state(row, attempt, session):
    if row is None:
        return {"pair_id": None, "status": "not_paired", "connected": False, "confirmed": False}
    ended = attempt.status not in ("ready", "active") or session.status != "active"
    fresh = bool(row.token_hash and row.last_frame_at and now() - row.last_frame_at <= timedelta(seconds=15))
    return {"pair_id": row.id, "status": "ended" if ended else "connected" if fresh else "paired" if row.token_hash else "waiting" if row.code_expires_at > now() else "expired",
        "connected": available(row, session) and not ended, "confirmed": bool(row.confirmed_at),
        "last_frame_at": row.last_frame_at.isoformat() + "Z" if row.last_frame_at else None,
        "offer": opened(row.offer_encrypted) if row.offer_encrypted and not ended else None,
        "ice_servers": ice_servers(row.id), "pairing_expires_at": row.code_expires_at.isoformat() + "Z"}


@router.post("/exam-attempts/{attempt_id}/second-camera/pair", status_code=201)
def pair(attempt_id: str, payload: PairRequest, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session, old = owner(db, attempt_id, None, x_session_token, active=True)
    if attempt.client_id:
        client(attempt, payload.client_id)
    limited("pair:" + attempt.id, 5)
    if old:
        db.delete(old); db.flush()
    code = secrets.token_urlsafe(32)
    row = SecondCamera(id=uuid.uuid4().hex, attempt_id=attempt.id, session_id=session.id,
        desktop_client_id=payload.client_id, code_hash=digest(code), code_expires_at=now() + timedelta(seconds=120),
        session_token_hash=session.session_token)
    db.add(row)
    _audit(db, Principal(session.organization_id, "candidate", f"candidate:{session.id}"), "second_camera_pairing_created", session.id)
    db.commit()
    return {**owner_state(row, attempt, session), "camera_path": f"/camera.html#pair={row.id}&code={code}"}


@router.get("/exam-attempts/{attempt_id}/second-camera")
def status(attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None), x_api_key: str | None = Header(None)):
    attempt, session, row = owner(db, attempt_id, x_api_key, x_session_token)
    return owner_state(row, attempt, session)


@router.post("/second-cameras/{pair_id}/claim", response_model=CameraClaimed)
def claim(pair_id: str, payload: ClaimRequest, db: Session = Depends(get_db)):
    attempt, session, row = camera(db, pair_id, None, claiming=True)
    limited("claim:" + pair_id, 10)
    if not row.code_hash or row.code_expires_at <= now() or not secrets.compare_digest(row.code_hash, digest(payload.code)):
        raise HTTPException(401, "QR code is invalid or expired. Generate a new code on the laptop")
    if row.claim_hash:
        if not secrets.compare_digest(row.claim_hash, digest(payload.claim_id)) or not row.token_hash:
            raise HTTPException(409, "This QR code has already been used")
        token = decrypt(row.token_encrypted.encode()).decode()
    else:
        token = secrets.token_urlsafe(32)
        row.claim_hash, row.token_hash = digest(payload.claim_id), digest(token)
        row.token_encrypted = encrypt(token.encode()).decode()
        _audit(db, Principal(session.organization_id, "candidate", f"camera:{row.id}"), "second_camera_paired", session.id)
        db.commit()
    return {"pair_id": row.id, "camera_token": token, "exam_title": exam_for(db, attempt).title,
        "ice_servers": ice_servers(row.id), "frame_interval_seconds": 3}


def _issue_camera_challenge(row, current):
    value = secrets.token_urlsafe(32)
    row.challenge_hash, row.challenge_expires_at = digest(value), current + timedelta(seconds=15)
    return value


@router.get("/second-cameras/{pair_id}")
def camera_status(pair_id: str, db: Session = Depends(get_db), x_camera_token: str | None = Header(None)):
    attempt, _, row = camera(db, pair_id, x_camera_token)
    return {"status": attempt.status, "answer": opened(row.answer_encrypted) if row.answer_encrypted else None,
        "confirmed": bool(row.confirmed_at)}


@router.post("/second-cameras/{pair_id}/challenge")
def challenge(pair_id: str, db: Session = Depends(get_db), x_camera_token: str | None = Header(None)):
    _, _, row = camera(db, pair_id, x_camera_token)
    limited("challenge:" + pair_id, 60)
    value = _issue_camera_challenge(row, now())
    db.commit()
    return {"challenge": value}


@router.post("/second-cameras/{pair_id}/frame")
def frame(pair_id: str, frame: UploadFile = File(...), db: Session = Depends(get_db), x_camera_token: str | None = Header(None), x_camera_challenge: str | None = Header(None)):
    attempt, session, row = camera(db, pair_id, x_camera_token)
    current = now()
    if not x_camera_challenge or not row.challenge_hash or not row.challenge_expires_at or row.challenge_expires_at <= current or not secrets.compare_digest(row.challenge_hash, digest(x_camera_challenge)):
        raise HTTPException(409, "Get a fresh camera challenge before uploading")
    limited("frame:" + pair_id, 40)
    image = _read_frame(frame)
    height, width = image.shape[:2]
    scale = min(1., 640 / max(height, width))
    if scale < 1:
        image = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale))))
    ok, jpeg = cv2.imencode('.jpg', image, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
    if not ok:
        raise HTTPException(422, "Unable to encode the camera image")
    row.image_encrypted = encrypt(jpeg.tobytes()).decode()
    row.last_frame_at = current
    row.challenge_hash = row.challenge_expires_at = None

    detected: dict[str, bool | int] = {"phone_detected": False, "book_detected": False, "person_count": 0}
    proposals = []
    if attempt.status == "active" and os.getenv("ENABLE_PHONE_DETECTION", "true").lower() == "true":
        if _inference_slots.acquire(blocking=False):
            try:
                detected = detect_second_camera_objects(image)
            finally:
                _inference_slots.release()
            scoring = _get_effective_scoring_config(db, session)
            triggered = []
            if detected["phone_detected"]:
                triggered.append(("phone_detected", "Mobile phone detected on second camera", scoring["phone_detected_points"]))
            if detected["book_detected"] and not scoring["allow_books"]:
                triggered.append(("book_detected", "Book detected on second camera", scoring["book_detected_points"]))
            if int(detected["person_count"]) > 1 and not scoring["shared_exam_room"]:
                triggered.append(("multiple_faces", f"Multiple people ({detected['person_count']}) detected on second camera", scoring["multiple_faces_points"]))
            new_detections, proposals = split_detections(db, session.id, triggered)
            if new_detections:
                snapshot = _save_evidence_snapshot(session.id, image, current)
                db.info.setdefault("new_evidence", []).append(safe_path(snapshot, EVIDENCE_DIR))
                proposals.extend(create_proposals(db, session.id, new_detections, snapshot, current))

    next_challenge = _issue_camera_challenge(row, current)
    db.commit()
    db.info.pop("new_evidence", None)
    return {"received": True, "next_challenge": next_challenge, "detections": detected, "visual_proposals": [proposal_summary(item) for item in proposals]}


@router.get("/exam-attempts/{attempt_id}/second-camera/frame")
def image(attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None), x_api_key: str | None = Header(None)):
    _, session, row = owner(db, attempt_id, x_api_key, x_session_token)
    if not row or not row.image_encrypted:
        raise HTTPException(404, "No phone-camera image is available")
    if x_api_key:
        principal = authorize(session, x_api_key, None, admin=True)
        _audit(db, principal, "second_camera_image_accessed", session.id)
        db.commit()
    return Response(decrypt(row.image_encrypted.encode()), media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/exam-attempts/{attempt_id}/second-camera/confirm")
def confirm(attempt_id: str, payload: PairRequest, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session, row = owner(db, attempt_id, None, x_session_token, active=True)
    if not row or row.desktop_client_id != payload.client_id:
        raise HTTPException(409, "Pair the camera from this exam window")
    if not row.token_hash or not row.last_frame_at or now() - row.last_frame_at > timedelta(seconds=15):
        raise HTTPException(409, "Wait for a live phone-camera image before confirming")
    row.confirmed_at = now()
    _audit(db, Principal(session.organization_id, "candidate", f"candidate:{session.id}"), "second_camera_view_confirmed", session.id)
    db.commit()
    return owner_state(row, attempt, session)


@router.post("/exam-attempts/{attempt_id}/second-camera/revoke")
def revoke(attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session, _ = owner(db, attempt_id, None, x_session_token)
    end_pair(db, attempt)
    _audit(db, Principal(session.organization_id, "candidate", f"candidate:{session.id}"), "second_camera_revoked", session.id)
    db.commit()
    return {"disconnected": True}


@router.post("/second-cameras/{pair_id}/offer")
def offer(pair_id: str, payload: Description, db: Session = Depends(get_db), x_camera_token: str | None = Header(None)):
    _, _, row = camera(db, pair_id, x_camera_token)
    if payload.type != 'offer' or not payload.sdp.startswith('v=0'):
        raise HTTPException(422, "Expected a WebRTC offer")
    limited("offer:" + pair_id, 10)
    row.offer_encrypted, row.answer_encrypted = sealed(payload.model_dump()), None
    db.commit()
    return {"received": True}


@router.post("/exam-attempts/{attempt_id}/second-camera/answer")
def answer(attempt_id: str, payload: Description, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    _, _, row = owner(db, attempt_id, None, x_session_token, active=True)
    if not row or not row.offer_encrypted:
        raise HTTPException(409, "Wait for the phone-camera offer")
    if payload.type != 'answer' or not payload.sdp.startswith('v=0'):
        raise HTTPException(422, "Expected a WebRTC answer")
    limited("answer:" + row.id, 10)
    row.answer_encrypted = sealed(payload.model_dump())
    db.commit()
    return {"received": True}


@router.post("/second-cameras/{pair_id}/disconnect")
def disconnect(pair_id: str, db: Session = Depends(get_db), x_camera_token: str | None = Header(None)):
    attempt, _, row = camera(db, pair_id, x_camera_token)
    end_pair(db, attempt)
    row.confirmed_at = None
    db.commit()
    return {"disconnected": True}
