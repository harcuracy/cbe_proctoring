"""Visual detections remain unscored until their own evidence is supported."""
import uuid

from fastapi import HTTPException

from app.models.data_models import ProctorEvent, VisualProposal
from app.core.evidence_storage import decrypt, encrypt

UNRESOLVED = ("pending", "inconclusive", "unavailable", "human_required")
POINT_KEYS = {
    "phone_detected": "phone_detected_points", "book_detected": "book_detected_points",
    "multiple_faces": "multiple_faces_points",
    "no_face": "no_face_points", "camera_obstructed": "camera_obstructed_points",
    "identity_mismatch": "identity_mismatch_points",
    "glasses_detected": "glasses_detected_points",
}
EXPECTED_FACTS = {
    "phone_detected": "phone", "book_detected": "book",
    "multiple_faces": "additional_people", "no_face": "face_absent", "camera_obstructed": "dark_or_obstructed",
}


def split_detections(db, session_id, detections):
    """Keep one unresolved proposal per detection type instead of a frame flood."""
    rows = db.query(VisualProposal).filter(VisualProposal.session_id == session_id, VisualProposal.status.in_(UNRESOLVED)).order_by(VisualProposal.created_at.desc()).all()
    by_type = {row.event_type: row for row in rows}
    new, existing = [], []
    for event in detections:
        if event[0] in by_type:
            existing.append(by_type[event[0]])
        else:
            new.append(event)
    return new, existing


def create_proposals(db, session_id, detections, snapshot, now):
    rows = []
    for event_type, description, points in detections:
        # Identity comparison requires the trusted reference/human workflow;
        # an ordinary VLM is not an identity or liveness verifier.
        status = "pending" if event_type in EXPECTED_FACTS else "human_required"
        row = VisualProposal(id=uuid.uuid4().hex, session_id=session_id, event_type=event_type,
                             description=description, proposed_points=points, snapshot_path=snapshot,
                             status=status, created_at=now)
        db.add(row)
        rows.append(row)
    db.flush()
    return rows


def summary(row):
    return {"id": row.id, "event_type": row.event_type, "status": row.status, "proposed_points": row.proposed_points, "vlm_review_id": row.vlm_review_id}


def policy_allows_signal(event_type, policy):
    return not ((event_type == "book_detected" and policy["allow_books"]) or
                (event_type == "multiple_faces" and policy["shared_exam_room"]))


def validate_check(check, proposal, policy):
    """Validate linkage and narrow fact/attribution, not semantic truthfulness."""
    if check.event_type != proposal["event_type"] or proposal["evidence_frame_index"] not in check.frame_indices:
        raise ValueError("proposal_evidence_mismatch")
    if check.verdict == "supported":
        candidate_object = check.event_type in ("phone_detected", "book_detected")
        supported = check.observed_fact == EXPECTED_FACTS.get(check.event_type)
        supported = supported and (not candidate_object or check.attribution == "candidate")
        supported = supported and policy_allows_signal(check.event_type, policy)
        if not supported:
            check.verdict = "unclear"
            check.reason = "The proposed signal is not supported by the required fact, candidate attribution and exam policy."
    return check


def accept_proposal(db, session, proposal, policy, now, source):
    """Use institution-owned points exactly once; never points supplied by a model."""
    if proposal.event_type not in POINT_KEYS:
        raise HTTPException(409, "This visual detection has been removed; its historical record can only be rejected")
    if not policy_allows_signal(proposal.event_type, policy):
        raise HTTPException(409, "Current rules permit this observation; no points may be applied")
    if proposal.event_type == "glasses_detected" and (policy.get("allow_glasses", True) or not policy.get("glasses_monitoring_enabled", True)):
        raise HTTPException(409, "Current rules permit glasses or disable glasses monitoring; no points may be applied")
    points = max(0, min(proposal.proposed_points, int(policy.get(POINT_KEYS.get(proposal.event_type, ""), 0))))
    event = db.get(ProctorEvent, proposal.accepted_event_id) if proposal.accepted_event_id else None
    if event is None:
        event = ProctorEvent(session_id=session.id, event_type=proposal.event_type,
                             description=f"{source}: {proposal.description}"[:255], points=points,
                             snapshot_path=proposal.snapshot_path, created_at=now)
        db.add(event)
        db.flush()
        proposal.accepted_event_id = event.id
        session.suspicious_score += points
    else:
        session.suspicious_score += points - event.points
        event.points = points
    session.latest_event = event.description
    return event


def resolve_from_vlm(db, session, review, packet, result, policy, now):
    checks = {check["proposal_id"]: check for check in result.get("proposal_checks", [])}
    scored = False
    for row in db.query(VisualProposal).filter_by(session_id=session.id, vlm_review_id=review.id, status="pending").all():
        check = checks.get(row.id)
        if row.event_type not in POINT_KEYS:
            row.status = "unavailable"
            reason = "This visual detection has been removed; no points were applied."
        elif check is None:
            row.status = "inconclusive"
            reason = "The model did not supply a validated verdict for this exact proposal."
        elif not policy_allows_signal(row.event_type, policy):
            row.status = "inconclusive"
            reason = "The current exam policy permits this observation; no points were applied."
        elif check["verdict"] == "supported":
            row.status = "vlm_supported"
            reason = check["reason"]
            accept_proposal(db, session, row, policy, now, "VLM-supported review signal")
            scored = True
        else:
            row.status = "vlm_rejected" if check["verdict"] == "not_supported" else "inconclusive"
            reason = check["reason"]
        row.reason_encrypted = encrypt(reason.encode()).decode()
        row.completed_at = now
    return scored


def mark_unavailable(db, review_id, now, reason):
    encrypted = encrypt(reason.encode()).decode()
    db.query(VisualProposal).filter_by(vlm_review_id=review_id, status="pending").update(
        {"status": "unavailable", "completed_at": now, "reason_encrypted": encrypted}, synchronize_session=False)


def response_for(row):
    from app.schemas.vlm_models import VisualProposalResponse
    names = ("id", "session_id", "event_type", "description", "proposed_points", "status", "vlm_review_id", "accepted_event_id", "created_at", "completed_at")
    return VisualProposalResponse(**{name: getattr(row, name) for name in names},
        reason=decrypt(row.reason_encrypted.encode()).decode() if row.reason_encrypted else None,
        snapshot_url=f"/sessions/{row.session_id}/visual-proposals/{row.id}/snapshot")
