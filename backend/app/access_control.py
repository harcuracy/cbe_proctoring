import hashlib
import json
import os
import secrets
from dataclasses import dataclass
from datetime import datetime

from fastapi import HTTPException


def digest(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def admin_keys() -> dict[str, str]:
    keys = json.loads(os.getenv("PROCTOR_ADMIN_KEYS", "{}"))
    if not isinstance(keys, dict) or any(not isinstance(org, str) or not org or not isinstance(key, str) or not key for org, key in keys.items()):
        raise RuntimeError("PROCTOR_ADMIN_KEYS must map organization IDs to secret keys")
    default = os.getenv("PROCTOR_API_KEY", "").strip()
    if default:
        keys["default"] = default
    if len(set(keys.values())) != len(keys):
        raise RuntimeError("Each organization requires a distinct admin key")
    return keys


@dataclass(frozen=True)
class Principal:
    organization_id: str
    role: str
    actor: str


def authorize(session, api_key: str | None, token: str | None, *, admin: bool = False) -> Principal:
    keys = admin_keys()
    if not keys:
        raise HTTPException(503, "Authentication is not configured")
    if api_key is not None:
        for organization, key in keys.items():
            if secrets.compare_digest(digest(api_key), digest(key)):
                if session is not None and session.organization_id != organization:
                    raise HTTPException(404, "Proctoring session not found")
                return Principal(organization, "admin", "admin:" + digest(key)[:16])
        raise HTTPException(401, "Invalid API key")
    if session is not None and token is not None:
        valid = secrets.compare_digest(digest(token), session.session_token)
        if not valid or session.token_expires_at is None or session.token_expires_at <= datetime.utcnow() or session.status in ("expired", "purging"):
            raise HTTPException(401, "Invalid or expired session token")
        if admin:
            raise HTTPException(403, "Administrator access required")
        return Principal(session.organization_id, "candidate", f"candidate:{session.id}")
    raise HTTPException(401, "Authentication required")
