"""Reviewer access to pending visual claims and explicit human overrides."""
from datetime import datetime

from fastapi import APIRouter, Depends, Header, HTTPException, Query
from fastapi.responses import Response
from sqlalchemy.orm import Session

from app.core.access_control import authorize
from app.core.database import get_db
from app.models.data_models import ProctorEvent, VisualProposal
from app.core.evidence_storage import decrypt, encrypt, safe_path
from app.api.session_api import _audit, _enqueue, _finish, _get_effective_scoring_config, _get_session_or_404, _require_active_session, _apply_termination_if_needed
from app.services.visual_proposals import accept_proposal, response_for
from app.schemas.vlm_models import ProposalReviewRequest, VisualProposalResponse
from app.api.attempt_api import sync_reviewed_event_points

router = APIRouter(tags=["Visual Offense Verification"])


def _access(db, session_id, key):
    session = _get_session_or_404(db, session_id)
    return session, authorize(session, key, None, admin=True)


def _proposal(db, session_id, proposal_id):
    row = db.query(VisualProposal).filter_by(id=proposal_id, session_id=session_id).with_for_update().first()
    if not row:
        raise HTTPException(404, "Visual proposal not found")
    return row


@router.get("/sessions/{session_id}/visual-proposals", response_model=list[VisualProposalResponse])
def list_proposals(session_id: int, limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=100000), db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _access(db, session_id, x_api_key)
    rows = db.query(VisualProposal).filter_by(session_id=session.id).order_by(VisualProposal.created_at.desc()).offset(offset).limit(limit).all()
    results = [response_for(row) for row in rows]
    _audit(db, principal, "visual_proposals_accessed", session.id, count=len(rows))
    db.commit()
    return results


@router.get("/sessions/{session_id}/visual-proposals/{proposal_id}/snapshot")
def proposal_snapshot(session_id: int, proposal_id: str, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _access(db, session_id, x_api_key)
    row = _proposal(db, session.id, proposal_id)
    try:
        content = decrypt(safe_path(row.snapshot_path).read_bytes())
    except FileNotFoundError:
        raise HTTPException(404, "Proposal evidence missing") from None
    except OSError:
        raise HTTPException(503, "Proposal evidence storage unavailable") from None
    _audit(db, principal, "visual_proposal_evidence_accessed", session.id, proposal_id=row.id)
    db.commit()
    return Response(content, media_type="image/jpeg", headers={"Cache-Control": "no-store"})


@router.post("/sessions/{session_id}/visual-proposals/{proposal_id}/review", response_model=VisualProposalResponse)
def review_proposal(session_id: int, proposal_id: str, payload: ProposalReviewRequest, db: Session = Depends(get_db), x_api_key: str | None = Header(None)):
    session, principal = _access(db, session_id, x_api_key)
    row = _proposal(db, session.id, proposal_id)
    if len(payload.reason.strip()) < 3:
        raise HTTPException(422, "A human review reason is required")
    now = datetime.utcnow()
    if payload.decision == "accept":
        _require_active_session(session)
        event = accept_proposal(db, session, row, _get_effective_scoring_config(db, session), now, "Human-reviewed signal")
        row.status = "human_accepted"
        sync_reviewed_event_points(db, session, event, event.points, now)
    else:
        if row.accepted_event_id:
            event = db.get(ProctorEvent, row.accepted_event_id)
            if event:
                session.suspicious_score -= event.points
                event.points = 0
                sync_reviewed_event_points(db, session, event, 0, now)
        row.status = "human_rejected"
    row.completed_at = now
    row.reason_encrypted = encrypt(payload.reason.strip().encode()).decode()
    _audit(db, principal, "visual_proposal_reviewed", session.id, proposal_id=row.id, decision=payload.decision, reason=payload.reason.strip())
    _enqueue(db, session, {"type": "visual_proposals_updated", "session_id": session.id, "proposal_id": row.id, "status": row.status})
    _apply_termination_if_needed(session, now, _get_effective_scoring_config(db, session))
    _finish(db, session)
    return response_for(row)
