"""Encrypted frame windows, bounded job admission, and leased background review."""
import asyncio
import base64
from datetime import datetime, timedelta
import json
import logging
import uuid

import cv2
import numpy as np
from sqlalchemy import and_, or_

from app.database import SessionLocal
from app.data_models import ProctorSession, VlmFrame, VlmReview, VisualProposal
from app.evidence_storage import decrypt, encrypt, safe_path
from app.vlm_config import settings
from app.vlm_provider import ProviderError
from app.visual_proposals import EXPECTED_FACTS

logger = logging.getLogger(__name__)


def _packet(db, session_id, config, now, policy, signals):
    # Original proposal evidence has priority over recent context. A current
    # review cannot approve an old proposal using unrelated later frames.
    waiting = db.query(VisualProposal).filter_by(session_id=session_id, status="pending", vlm_review_id=None).filter(VisualProposal.event_type.in_(EXPECTED_FACTS), VisualProposal.created_at >= now - timedelta(seconds=config.max_age_seconds)).order_by(VisualProposal.created_at).limit(8).all()
    frame_by_time, selected = {}, []
    for row in waiting:
        timestamp = row.created_at.isoformat() + "Z"
        if timestamp not in frame_by_time:
            if len(frame_by_time) >= config.max_frames:
                break
            image = cv2.imdecode(np.frombuffer(decrypt(safe_path(row.snapshot_path).read_bytes()), dtype=np.uint8), cv2.IMREAD_COLOR)
            if image is None:
                raise ValueError("proposal_evidence_decode_failed")
            frame_by_time[timestamp] = {"timestamp": timestamp, "image_base64": base64.b64encode(_thumbnail(image)).decode()}
        selected.append(row)
    recent = db.query(VlmFrame).filter(VlmFrame.session_id == session_id, VlmFrame.created_at >= now - timedelta(seconds=config.buffer_seconds)).order_by(VlmFrame.created_at.desc(), VlmFrame.id.desc()).limit(config.max_frames).all()
    for row in recent:
        timestamp = row.created_at.isoformat() + "Z"
        if timestamp not in frame_by_time and len(frame_by_time) < config.max_frames:
            frame_by_time[timestamp] = {"timestamp": timestamp, "image_base64": base64.b64encode(decrypt(row.image_encrypted.encode())).decode()}
    frames = sorted(frame_by_time.values(), key=lambda frame: frame["timestamp"])
    if not selected and len(frames) < 3:
        return None
    indices = {frame["timestamp"]: i for i, frame in enumerate(frames)}
    return {
        "frames": frames,
        "policy": {name: bool(policy[name]) for name in ("shared_exam_room", "allow_scratch_paper", "allow_books")},
        "signals": signals[:16],
        "proposals": [{"proposal_id": row.id, "event_type": row.event_type, "evidence_frame_index": indices[row.created_at.isoformat() + "Z"]} for row in selected],
        "graph_version": "exam-verification-v2",
    }


def _thumbnail(image):
    height, width = image.shape[:2]
    scale = min(1.0, 640 / max(height, width))
    thumbnail = cv2.resize(image, (max(1, int(width * scale)), max(1, int(height * scale)))) if scale < 1 else image
    ok, encoded = cv2.imencode(".jpg", thumbnail, [int(cv2.IMWRITE_JPEG_QUALITY), 70])
    if not ok:
        raise ValueError("vlm_frame_encoding_failed")
    return encoded.tobytes()


def queue_review(db, session, config, now, policy, signals):
    pending = db.query(VlmReview).filter_by(session_id=session.id).filter(VlmReview.status.in_(("queued", "running"))).first()
    if pending:
        return {"vlm_status": pending.status, "vlm_review_id": pending.id}
    last = db.query(VlmReview).filter_by(session_id=session.id).order_by(VlmReview.created_at.desc()).first()
    interval = config.interval_seconds if signals else max(config.interval_seconds, config.sample_seconds)
    if last and (now - last.created_at).total_seconds() < interval:
        return {"vlm_status": "cooldown", "vlm_review_id": last.id}
    if db.query(VlmReview).filter(VlmReview.status.in_(("queued", "running"))).count() >= config.max_pending:
        return {"vlm_status": "queue_full", "vlm_review_id": None}
    packet = _packet(db, session.id, config, now, policy, signals)
    if packet is None:
        return {"vlm_status": "buffering", "vlm_review_id": None}
    review = VlmReview(
        id=uuid.uuid4().hex, session_id=session.id, status="queued", provider=config.provider, model=config.model,
        config_fingerprint=config.fingerprint, input_encrypted=encrypt(json.dumps(packet).encode()).decode(),
        frame_count=len(packet["frames"]), attempts=0, created_at=now,
    )
    db.add(review)
    db.flush()
    for proposal in packet.get("proposals", []):
        db.query(VisualProposal).filter_by(id=proposal["proposal_id"], session_id=session.id, status="pending", vlm_review_id=None).update({"vlm_review_id": review.id}, synchronize_session=False)
    return {"vlm_status": "queued", "vlm_review_id": review.id, "vlm_queued_new": True}


def capture_for_review(db, session, image, analysis, policy, now):
    config = settings()
    if not config.enabled:
        return {"vlm_status": "disabled", "vlm_review_id": None}
    if config.missing:
        return {"vlm_status": "not_configured", "vlm_review_id": None}
    last = db.query(VlmFrame).filter_by(session_id=session.id).order_by(VlmFrame.created_at.desc()).first()
    if last is None or (now - last.created_at).total_seconds() >= config.frame_interval_seconds:
        db.add(VlmFrame(session_id=session.id, image_encrypted=encrypt(_thumbnail(image)).decode(), created_at=now))
        db.flush()
    # A session row lock (or optimistic version check on SQLite) serializes its
    # admission. No provider request occurs in this transaction.
    retained = db.query(VlmFrame.id).filter_by(session_id=session.id).order_by(VlmFrame.created_at.desc(), VlmFrame.id.desc()).limit(config.max_frames).all()
    keep_ids = [item.id for item in retained]
    db.query(VlmFrame).filter(VlmFrame.session_id == session.id, or_(VlmFrame.id.notin_(keep_ids), VlmFrame.created_at < now - timedelta(seconds=config.buffer_seconds))).delete(synchronize_session=False)
    signals = sorted({event[0] for event in analysis["triggered_events"]} | {item["event_type"] for item in analysis.get("observations", [])})
    return queue_review(db, session, config, now, policy, signals)


def maintain_jobs(config, now):
    from app.visual_proposals import mark_unavailable
    with SessionLocal() as db:
        db.query(VlmFrame).filter(VlmFrame.created_at < now - timedelta(seconds=config.buffer_seconds)).delete(synchronize_session=False)
        inactive = db.query(ProctorSession.id).filter(or_(ProctorSession.status != "active", ProctorSession.token_expires_at <= now))
        db.query(VlmFrame).filter(VlmFrame.session_id.in_(inactive)).delete(synchronize_session=False)
        expired = db.query(VlmReview).filter(VlmReview.status.in_(("queued", "running")), or_(VlmReview.session_id.in_(inactive), VlmReview.created_at < now - timedelta(seconds=config.max_age_seconds))).all()
        for row in expired:
            row.status, row.completed_at, row.error_code = "skipped", now, "session_inactive_or_job_expired"
            row.lease_token = row.lease_expires_at = None
            mark_unavailable(db, row.id, now, "VLM verification expired or the session became inactive; no points applied.")
        db.query(VisualProposal).filter(VisualProposal.status == "pending", or_(VisualProposal.session_id.in_(inactive), VisualProposal.created_at < now - timedelta(seconds=config.max_age_seconds))).update({"status": "unavailable", "completed_at": now, "reason_encrypted": encrypt(b"Verification unavailable or expired; human review is required. No points applied.").decode()}, synchronize_session=False)
        db.commit()


def queue_waiting_proposals(config, now):
    """Queue exact saved evidence even if a one-image client sends no more frames."""
    if not config.enabled or config.missing:
        return
    with SessionLocal() as db:
        waiting = db.query(VisualProposal.session_id).filter_by(status="pending", vlm_review_id=None).filter(VisualProposal.event_type.in_(EXPECTED_FACTS))
        session_ids = [row.id for row in db.query(ProctorSession.id).filter(ProctorSession.id.in_(waiting), ProctorSession.status == "active", ProctorSession.token_expires_at > now).order_by(ProctorSession.id).limit(10).all()]
    from app.session_api import _get_effective_scoring_config
    for session_id in session_ids:
        try:
            with SessionLocal() as db:
                session = db.query(ProctorSession).filter_by(id=session_id, status="active").with_for_update(skip_locked=True).first()
                if not session or session.token_expires_at <= now:
                    continue
                result = queue_review(db, session, config, now, _get_effective_scoring_config(db, session), ["visual_verification_requested"])
                if result.get("vlm_queued_new"):
                    # Enforce the same optimistic-session concurrency control as
                    # uploads on SQLite, where FOR UPDATE is unavailable.
                    session.version_id += 1
                    db.commit()
        except Exception:
            logger.warning("Pending visual proposal could not be queued; it remains unscored")


def claim_job(config, now):
    eligible = or_(
        and_(VlmReview.status == "queued", or_(VlmReview.lease_expires_at.is_(None), VlmReview.lease_expires_at <= now)),
        and_(VlmReview.status == "running", VlmReview.lease_expires_at <= now),
    )
    with SessionLocal() as db:
        row = db.query(VlmReview).join(ProctorSession).filter(eligible, ProctorSession.status == "active", ProctorSession.token_expires_at > now).order_by(VlmReview.created_at).with_for_update(skip_locked=True).first()
        if row is None:
            return None
        if row.config_fingerprint != config.fingerprint or row.attempts >= config.max_attempts:
            row.status, row.error_code, row.completed_at = "failed", "configuration_changed_or_attempts_exhausted", now
            from app.visual_proposals import mark_unavailable
            mark_unavailable(db, row.id, now, "VLM configuration changed or retries were exhausted; no points applied.")
            db.commit()
            return None
        token = uuid.uuid4().hex
        updated = db.query(VlmReview).filter(VlmReview.id == row.id, eligible).update({"status": "running", "attempts": VlmReview.attempts + 1, "lease_token": token, "lease_expires_at": now + timedelta(seconds=config.timeout_seconds + 30)}, synchronize_session=False)
        if not updated:
            db.rollback()
            return None
        job_id, encrypted = row.id, row.input_encrypted
        db.commit()
        return job_id, token, encrypted


def finish_job(job_id, token, config, result=None, error=None):
    from app.session_api import _enqueue, _get_effective_scoring_config, _apply_termination_if_needed, _finish
    from app.visual_proposals import resolve_from_vlm, mark_unavailable
    now = datetime.utcnow()
    with SessionLocal() as db:
        row = db.query(VlmReview).filter_by(id=job_id, status="running", lease_token=token).with_for_update().first()
        if row is None:
            return  # Deleted, expired or reclaimed work cannot resurrect a result.
        session = db.query(ProctorSession).filter_by(id=row.session_id).with_for_update().first()
        if not session or session.status != "active" or session.token_expires_at <= now:
            row.status, row.error_code = "skipped", "session_inactive"
        elif error is not None:
            row.error_code = error.code
            row.status = "queued" if error.retryable and row.attempts < config.max_attempts else "failed"
        else:
            from app.vlm_graph import validate_result, uncertain
            packet = json.loads(decrypt(row.input_encrypted.encode()))
            checked = validate_result({"raw": json.dumps(result), "packet": packet})
            result = checked["result"] if checked["valid"] else uncertain({})["result"]
            row.status = "completed"
            row.error_code = None
            row.result_encrypted = encrypt(json.dumps(result).encode()).decode()
        packet = json.loads(decrypt(row.input_encrypted.encode()))
        updates = {
            "status": row.status, "error_code": row.error_code, "result_encrypted": row.result_encrypted,
            "lease_token": None,
            "lease_expires_at": now + timedelta(seconds=30 * row.attempts) if row.status == "queued" else None,
            "completed_at": None if row.status == "queued" else now,
        }
        # Do not let the ORM flush a stale row by primary key before the lease
        # comparison. SQLite has no FOR UPDATE, so completion needs a CAS too.
        db.expire(row)
        updated = db.query(VlmReview).filter_by(id=job_id, status="running", lease_token=token).update(updates, synchronize_session=False)
        scored = False
        if updated and updates["status"] == "completed":
            scored = resolve_from_vlm(db, session, row, packet, result, _get_effective_scoring_config(db, session), now)
        elif updated and updates["status"] in ("failed", "skipped"):
            mark_unavailable(db, job_id, now, "VLM verification failed or was skipped; no points applied.")
        if updated and session:
            _enqueue(db, session, {"type": "vlm_review_updated", "session_id": session.id, "review_id": job_id, "status": updates["status"], "advisory_only": not bool(packet.get("proposals")), "visual_proposals_updated": bool(packet.get("proposals"))})
        if scored:
            _apply_termination_if_needed(session, now, _get_effective_scoring_config(db, session))
            _finish(db, session)
        else:
            db.commit()


async def process_one(config=None):
    config = config or settings()
    if not config.enabled or config.missing:
        return False
    await asyncio.to_thread(maintain_jobs, config, datetime.utcnow())
    await asyncio.to_thread(queue_waiting_proposals, config, datetime.utcnow())
    claimed = await asyncio.to_thread(claim_job, config, datetime.utcnow())
    if not claimed:
        return False
    job_id, token, encrypted = claimed
    try:
        from app.vlm_graph import run_graph
        packet = json.loads(decrypt(encrypted.encode()))
        # Loading and provider inference happen after the claim transaction ends.
        result = await run_graph(config, packet)
        await asyncio.to_thread(finish_job, job_id, token, config, result=result)
    except asyncio.CancelledError:
        # Leave the lease to expire; another worker can recover after shutdown.
        raise
    except ProviderError as error:
        await asyncio.to_thread(finish_job, job_id, token, config, error=error)
    except Exception:
        logger.warning("VLM job failed; input and provider error bodies were not logged")
        await asyncio.to_thread(finish_job, job_id, token, config, error=ProviderError("review_processing_failed"))
    return True


async def worker():
    while True:
        try:
            config = settings()
            if config.enabled:
                await process_one(config)
            else:
                # Disabled means no uploads or queued jobs are sent externally.
                await asyncio.to_thread(maintain_jobs, config, datetime.utcnow())
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("VLM worker unavailable; frame monitoring remains active")
        await asyncio.sleep(2)
