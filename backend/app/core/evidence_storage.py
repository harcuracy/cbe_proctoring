"""Authenticated encryption for biometric descriptors and evidence, with atomic writes."""
import os
from pathlib import Path
import uuid

from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from fastapi import HTTPException

from app.core.settings import SERVICE_DIR


def cipher() -> MultiFernet:
    keys = [key.strip() for key in os.getenv("DATA_ENCRYPTION_KEYS", "").split(",") if key.strip()]
    if not keys:
        raise RuntimeError("DATA_ENCRYPTION_KEYS is required; generate a Fernet key with scripts/setup_local.py")
    return MultiFernet([Fernet(key.encode("ascii")) for key in keys])


def encrypt(data: bytes) -> bytes:
    return cipher().encrypt(data)


def decrypt(data: bytes) -> bytes:
    try:
        return cipher().decrypt(data)
    except InvalidToken as exc:
        raise HTTPException(503, "Stored evidence could not be authenticated") from exc


def evidence_root() -> Path:
    return Path(os.getenv("EVIDENCE_DIR", str(SERVICE_DIR / "evidence"))).resolve()


def safe_path(relative: str, root: Path | None = None) -> Path:
    root = (root or evidence_root()).resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path == root:
        raise HTTPException(404, "Evidence not found")
    return path


def write_evidence(relative: str, data: bytes, root: Path | None = None) -> None:
    target = safe_path(relative, root)
    temp = target.with_name(target.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        with temp.open("xb") as output:
            output.write(encrypt(data))
            output.flush()
            os.fsync(output.fileno())
        os.replace(temp, target)
    except OSError as exc:
        temp.unlink(missing_ok=True)
        raise HTTPException(503, "Evidence storage is unavailable; frame was not recorded") from exc
