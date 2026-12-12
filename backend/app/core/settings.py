"""Explicit runtime settings; production configuration fails closed."""
import os
from pathlib import Path
from urllib.parse import urlparse

from dotenv import load_dotenv

SERVICE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(SERVICE_DIR / ".env")


def production() -> bool:
    return os.getenv("ENVIRONMENT", "development") == "production"


def integer(name: str, default: int, minimum: int = 1) -> int:
    value = int(os.getenv(name, str(default)))
    if value < minimum:
        raise ValueError(f"{name} must be >= {minimum}")
    return value


def origins() -> list[str]:
    return [item.strip() for item in os.getenv("CORS_ORIGINS", "http://127.0.0.1:5173,http://localhost:5173").split(",") if item.strip()]


def validate_settings() -> None:
    from app.services.vlm_config import validate as validate_vlm
    validate_vlm()
    from app.services.exam_generation import validate_settings as validate_exam_generation
    validate_exam_generation()
    from app.services.knowledge_config import validate_settings as validate_knowledge
    validate_knowledge()
    from app.core.access_control import admin_keys
    from app.core.evidence_storage import cipher
    keys = admin_keys()
    if not keys:
        raise RuntimeError("Configure PROCTOR_API_KEY or PROCTOR_ADMIN_KEYS before starting the service")
    if any(len(key) < 32 for key in keys.values()):
        raise RuntimeError("Admin keys must contain at least 32 characters")
    cipher()  # Required in development as well; never silently store biometric data in plaintext.
    for name, default in [("TOKEN_TTL_SECONDS", 14400), ("RETENTION_DAYS", 30), ("AUDIT_RETENTION_DAYS", 90), ("MAX_FRAME_BYTES", 2097152), ("MAX_IMAGE_PIXELS", 2073600), ("HEARTBEAT_TIMEOUT_SECONDS", 15)]:
        integer(name, default)
    if os.getenv("AUTO_TERMINATE", "false").lower() != "false":
        raise RuntimeError("Automatic adverse exam decisions are disabled; use the authenticated review endpoint")
    if production():
        if not os.getenv("DATABASE_URL", "").startswith(("postgresql://", "postgresql+psycopg2://")):
            raise RuntimeError("Production requires PostgreSQL")
        if not os.getenv("REDIS_URL"):
            raise RuntimeError("Production requires Redis for shared rate limits and event distribution")
        if not os.getenv("EVIDENCE_DIR") or not Path(os.environ["EVIDENCE_DIR"]).is_absolute():
            raise RuntimeError("Production requires an absolute EVIDENCE_DIR on durable shared storage")
        if not origins() or any(urlparse(origin).scheme != "https" or "*" in origin for origin in origins()):
            raise RuntimeError("Production requires explicit HTTPS CORS origins")
        if os.getenv("RELEASE_APPROVED", "false").lower() != "true":
            raise RuntimeError("Production release is blocked until the documented validation and privacy gates are approved")
        if os.getenv("ENABLE_PHONE_DETECTION", "true").lower() == "true":
            expected = os.getenv("YOLO_SHA256", "")
            if len(expected) != 64 or any(character not in "0123456789abcdefABCDEF" for character in expected):
                raise RuntimeError("Production requires the approved YOLO model SHA-256")
            if os.getenv("MODEL_LICENSE_APPROVED", "false").lower() != "true":
                raise RuntimeError("YOLO code/model license approval is required before production use")
