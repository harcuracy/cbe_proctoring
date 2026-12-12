"""Encrypt indexed legacy JPEGs; no unindexed files are removed."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.core.settings import validate_settings
from app.core.database import SessionLocal
from app.models.data_models import ProctorEvent
from app.core.evidence_storage import evidence_root, safe_path, write_evidence

validate_settings()
count = 0
with SessionLocal() as db:
    paths = [item[0] for item in db.query(ProctorEvent.snapshot_path).filter(ProctorEvent.snapshot_path.is_not(None)).distinct()]
for relative in paths:
    if relative.endswith(".enc"):
        continue
    old = safe_path(relative)
    replacement = relative + ".enc"
    write_evidence(replacement, old.read_bytes())
    with SessionLocal() as db:
        db.query(ProctorEvent).filter_by(snapshot_path=relative).update({"snapshot_path": replacement})
        db.commit()
    old.unlink()
    count += 1
print(f"Encrypted {count} legacy evidence files. Unindexed files require a separate retention review.")
