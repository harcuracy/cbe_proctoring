"""Institution-scoped, admin-only access to advisory VLM reviews and frames."""
import base64
from datetime import datetime
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.access_control import authorize
from app.core.database import get_db
from app.models.data_models import ProctorSession, VlmReview
from app.core.evidence_storage import decrypt
from app.api.session_api import _audit, _get_effective_scoring_config, _get_session_or_404, _require_active_session
from app.services.vlm_config import settings
from app.services.vlm_jobs import queue_review
from app.schemas.vlm_models import StoredVisualAssessment, VlmReviewResponse

router = APIRouter(tags=["VLM Advisory Review"])


def response_for(row):
    data = {name: getattr(row, name) for name in ("id", "session_id", "status", "provider", "model", "frame_count", "attempts", "error_code", "created_at", "completed_at")}
    result_data = json.loads(decrypt(row.result_encrypted.encode())) if row.result_encrypted else None
    if result_data is not None:
        result_data.setdefault("proposal_checks", [])  # Historic v3.2 context reviews remain readable.
    result = StoredVisualAssessment.model_validate(result_data) if result_data is not None else None
    packet = json.loads(decrypt(row.input_encrypted.encode()))
    return VlmReviewResponse(**data, result=result, advisory_only=not bool(packet.get("proposals")), verifies_visual_proposals=bool(packet.get("proposals")), frame_urls=[f"/sessions/{row.session_id}/vlm-reviews/{row.id}/frames/{i}" for i in range(row.frame_count)], frame_timestamps=[item["timestamp"] for item in packet["frames"]])


@router.get("/vlm/status")
def vlm_status(db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    principal = authorize(None, x_api_key, None, admin=True)
    config = settings()
    query = db.query(VlmReview).join(ProctorSession).filter(ProctorSession.organization_id == principal.organization_id)
    return {
        "enabled": config.enabled, "configured": not config.missing, "provider": config.provider, "model": config.model,
        "missing": config.missing, "advisory_only": False, "visual_verification_required": True, "human_decision_required": True, "orchestration": "langgraph",
        "review_mode": "admin_requested", "automatic_reviews_enabled": False, "vlm_required": False,
        "graph": ["prepare_context", "describe_frames", "validate_evidence", "insufficient_evidence (if invalid)", "persist_result_and_resolve_verified_proposals"],
        "pending": query.filter(VlmReview.status.in_(("queued", "running"))).count(),
        "completed": query.filter_by(status="completed").count(),
        "max_frames": config.max_frames, "review_interval_seconds": config.interval_seconds,
    }


def _admin_session(db, session_id, key):
    session = _get_session_or_404(db, session_id)
    principal = authorize(session, key, None, admin=True)
    return session, principal


@router.get("/sessions/{session_id}/vlm-reviews", response_model=list[VlmReviewResponse])
def list_reviews(session_id: int, limit: int = Query(20, ge=1, le=100), offset: int = Query(0, ge=0, le=100000), db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _admin_session(db, session_id, x_api_key)
    rows = db.query(VlmReview).filter_by(session_id=session.id).order_by(VlmReview.created_at.desc()).offset(offset).limit(limit).all()
    results = [response_for(row) for row in rows]
    _audit(db, principal, "vlm_reviews_accessed", session.id, count=len(rows))
    db.commit()
    return results


@router.post("/sessions/{session_id}/vlm-reviews", response_model=VlmReviewResponse, status_code=202,
             summary="Request optional AI review (may incur provider charges)")
def request_review(session_id: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _admin_session(db, session_id, x_api_key)
    _require_active_session(session)
    config = settings()
    if not config.enabled or config.missing:
        raise HTTPException(503, "Enable and configure the VLM provider in the private service environment first")
    queued = queue_review(db, session, config, datetime.utcnow(), _get_effective_scoring_config(db, session), ["manual_review_requested"])
    if queued["vlm_status"] not in ("queued", "running"):
        raise HTTPException(409, "Review unavailable: " + queued["vlm_status"])
    row = db.get(VlmReview, queued["vlm_review_id"])
    _audit(db, principal, "vlm_review_requested", session.id, review_id=row.id)
    session.version_id += 1
    db.commit()
    return response_for(row)


@router.get("/sessions/{session_id}/vlm-reviews/{review_id}", response_model=VlmReviewResponse)
def get_review(session_id: int, review_id: str, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _admin_session(db, session_id, x_api_key)
    row = db.query(VlmReview).filter_by(id=review_id, session_id=session.id).first()
    if not row:
        raise HTTPException(404, "VLM review not found")
    result = response_for(row)
    _audit(db, principal, "vlm_review_accessed", session.id, review_id=row.id)
    db.commit()
    return result


@router.get("/sessions/{session_id}/vlm-reviews/{review_id}/frames/{frame_index}")
def get_review_frame(session_id: int, review_id: str, frame_index: int, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _admin_session(db, session_id, x_api_key)
    row = db.query(VlmReview).filter_by(id=review_id, session_id=session.id).first()
    if not row or not 0 <= frame_index < row.frame_count:
        raise HTTPException(404, "VLM review frame not found")
    packet = json.loads(decrypt(row.input_encrypted.encode()))
    image = base64.b64decode(packet["frames"][frame_index]["image_base64"], validate=True)
    _audit(db, principal, "vlm_frame_accessed", session.id, review_id=row.id, frame_index=frame_index)
    db.commit()
    return Response(image, media_type="image/jpeg", headers={"Cache-Control": "no-store"})
