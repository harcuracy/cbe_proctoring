import hashlib
import json
import os
import secrets
import re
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
    permissions: frozenset[str] = frozenset({"*"})
    key_id: str | None = None
    expires_at: datetime | None = None


def managed_principal(api_key, permission):
    from app.core.api_permissions import current_permission
    from app.core.database import SessionLocal
    from app.models.data_models import ManagedApiKey, Tenant
    match = re.fullmatch(r"f9k_([a-f0-9]{32})_([A-Za-z0-9_-]{43})", api_key)
    if not match:
        raise HTTPException(401, "Invalid API key")
    with SessionLocal() as db:
        row = db.get(ManagedApiKey, match[1])
        if (row is None or row.revoked_at is not None
                or (row.expires_at is not None and row.expires_at <= datetime.utcnow())
                or not secrets.compare_digest(digest(api_key), row.secret_hash)):
            raise HTTPException(401, "Invalid API key")
        tenant = db.get(Tenant, row.organization_id)
        if tenant is not None and tenant.suspended_at is not None:
            raise HTTPException(401, "Invalid API key")
        required = permission or current_permission.get()
        permissions = frozenset(json.loads(row.permissions_json))
        if required is None or ("*" not in permissions and required not in permissions):
            raise HTTPException(403, "API key does not permit this operation")
        return Principal(row.organization_id, "admin", "api-key:" + row.id, permissions, row.id, row.expires_at)


def managed_key_active(principal):
    """Recheck before socket event delivery; no cached revocation decisions."""
    if principal.key_id is None:
        return True
    from app.core.database import SessionLocal
    from app.models.data_models import ManagedApiKey, Tenant
    with SessionLocal() as db:
        row = db.get(ManagedApiKey, principal.key_id)
        if (row is None or row.organization_id != principal.organization_id or row.revoked_at is not None
                or (row.expires_at is not None and row.expires_at <= datetime.utcnow())):
            return False
        tenant = db.get(Tenant, principal.organization_id)
        return tenant is None or tenant.suspended_at is None


def authorize(session, api_key: str | None, token: str | None, *, admin: bool = False, permission: str | None = None) -> Principal:
    keys = admin_keys()
    if not keys:
        raise HTTPException(503, "Authentication is not configured")
    if api_key is not None:
        for organization, key in keys.items():
            if secrets.compare_digest(digest(api_key), digest(key)):
                if session is not None and session.organization_id != organization:
                    raise HTTPException(404, "Proctoring session not found")
                return Principal(organization, "admin", "admin:" + digest(key)[:16])
        principal = managed_principal(api_key, permission)
        if session is not None and session.organization_id != principal.organization_id:
            raise HTTPException(404, "Proctoring session not found")
        return principal
    if session is not None and token is not None:
        valid = secrets.compare_digest(digest(token), session.session_token)
        if not valid or session.token_expires_at is None or session.token_expires_at <= datetime.utcnow() or session.status in ("expired", "purging"):
            raise HTTPException(401, "Invalid or expired session token")
        if admin:
            raise HTTPException(403, "Administrator access required")
        return Principal(session.organization_id, "candidate", f"candidate:{session.id}", frozenset())
    raise HTTPException(401, "Authentication required")
