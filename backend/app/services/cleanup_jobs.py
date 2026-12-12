from datetime import datetime, timedelta
import logging

from app.core.access_control import Principal
from app.core.settings import integer
from app.core.database import SessionLocal
from app.models.data_models import AuditRecord, ProctorSession
from app.api.session_api import purge_session, scan_heartbeats

logger = logging.getLogger(__name__)


def heartbeat_tick():
    with SessionLocal() as db:
        from app.api.demo_exam_api import expire_demo_attempts
        expire_demo_attempts(db)
        from app.api.attempt_api import expire_attempts
        expire_attempts(db)
        scan_heartbeats(db)


def retention_tick():
    cutoff = datetime.utcnow() - timedelta(days=integer("RETENTION_DAYS", 30))
    with SessionLocal() as db:
        rows = db.query(ProctorSession).filter((ProctorSession.status == "purging") | ((ProctorSession.status != "active") & (ProctorSession.ended_at < cutoff))).with_for_update(skip_locked=True).limit(100).all()
        identifiers = [row.id for row in rows]
        db.rollback()
    for identifier in identifiers:
        try:
            with SessionLocal() as db:
                row = db.query(ProctorSession).filter_by(id=identifier).with_for_update(skip_locked=True).first()
                if row:
                    purge_session(db, row, Principal(row.organization_id, "admin", "retention-job"), "Configured retention period elapsed")
        except Exception:
            logger.exception("Retention cleanup failed; it will be retried")
    with SessionLocal() as db:
        db.query(AuditRecord).filter(AuditRecord.created_at < datetime.utcnow() - timedelta(days=integer("AUDIT_RETENTION_DAYS", 90))).delete(synchronize_session=False)
        db.commit()
