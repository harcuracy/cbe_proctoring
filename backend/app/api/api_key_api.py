"""Operator-authenticated API key lifecycle. Raw credentials are returned once."""
from datetime import datetime, timezone
import json
import secrets
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.core.access_control import digest
from app.schemas.api_models import UTCModel
from app.core.api_permissions import PERMISSIONS, ROUTES
from app.core.database import get_db
from app.models.data_models import ManagedApiKey
from app.api.exam_api import require_admin
from app.services.exam_generation import StrictModel
from app.api.session_api import _audit

router = APIRouter(prefix="/api-keys", tags=["API Key Management"])


class KeyCreate(StrictModel):
    name: Annotated[str, Field(min_length=1, max_length=128)]
    permissions: Annotated[list[str], Field(min_length=1, max_length=32)]
    expires_at: Annotated[datetime, Field(strict=False)] | None = None

    @field_validator("expires_at")
    @classmethod
    def utc_expiry(cls, value):
        if value is not None:
            if value.tzinfo is None or value.utcoffset() is None:
                raise ValueError("expires_at requires an explicit timezone")
            return value.astimezone(timezone.utc).replace(tzinfo=None)
        return value

    @model_validator(mode="after")
    def known_permissions(self):
        if len(set(self.permissions)) != len(self.permissions) or set(self.permissions) - (PERMISSIONS.keys() | {"*"}):
            raise ValueError("Use distinct permission names from GET /api-keys/permissions")
        if "*" in self.permissions and len(self.permissions) != 1:
            raise ValueError("Use '*' alone for unrestricted access")
        return self


class KeyVersion(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]


class KeyRotation(KeyVersion):
    overlap_seconds: Annotated[int, Field(ge=0, le=86400)] = 300


class KeyMetadata(UTCModel):
    key_id: str
    name: str
    permissions: list[str]
    version: int
    status: Literal["active", "retiring", "expired", "revoked"]
    created_at: datetime
    expires_at: datetime | None
    revoked_at: datetime | None
    rotated_from_id: str | None
    rotated_to_id: str | None


class KeyIssued(UTCModel):
    key: KeyMetadata
    api_key: str = Field(json_schema_extra={"format": "password"}, description="Secret returned only in this creation/rotation response. Store on your integration server. Cannot be retrieved later.")


class KeyList(StrictModel):
    items: list[KeyMetadata]
    has_more: bool
    offset: int


class KeyRotated(KeyIssued):
    previous_key: KeyMetadata


class PermissionOperation(StrictModel):
    method: str
    path: str


class PermissionDescription(StrictModel):
    permission: str
    description: str
    operations: list[PermissionOperation]


class KeyCaller(UTCModel):
    key_id: str | None
    permissions: list[str]
    expires_at: datetime | None


class PermissionList(StrictModel):
    items: list[PermissionDescription]
    unrestricted_permission: str = "*"
    caller: KeyCaller


def metadata(row):
    status = ("revoked" if row.revoked_at else "expired" if row.expires_at and row.expires_at <= datetime.utcnow()
              else "retiring" if row.rotated_to_id else "active")
    return KeyMetadata(key_id=row.id, name=row.name, permissions=json.loads(row.permissions_json), version=row.version_id,
        status=status, created_at=row.created_at, expires_at=row.expires_at, revoked_at=row.revoked_at,
        rotated_from_id=row.rotated_from_id, rotated_to_id=row.rotated_to_id)


def within_grants(principal, permissions):
    if "*" not in principal.permissions and not set(permissions) <= principal.permissions:
        raise HTTPException(403, "Cannot manage a key with permissions beyond your own")


def earliest(*dates):
    values = [value for value in dates if value is not None]
    return min(values) if values else None


def issue_row(db, organization, name, permissions, expires_at, rotated_from=None):
    key_id = uuid.uuid4().hex
    secret = "f9k_" + key_id + "_" + secrets.token_urlsafe(32)
    row = ManagedApiKey(id=key_id, organization_id=organization, name=name, secret_hash=digest(secret),
        permissions_json=json.dumps(sorted(permissions)), expires_at=expires_at, rotated_from_id=rotated_from)
    db.add(row)
    return row, secret


def target_key(db, principal, key_id, version):
    row = db.query(ManagedApiKey).filter_by(id=key_id, organization_id=principal.organization_id).first()
    if row is None:
        raise HTTPException(404, "API key not found")
    within_grants(principal, json.loads(row.permissions_json))
    if row.version_id != version:
        raise HTTPException(409, "API key changed; reload its version before retrying")
    return row


@router.get("/permissions", response_model=PermissionList)
def permission_catalog(principal=Depends(require_admin)):
    return PermissionList(caller=KeyCaller(key_id=principal.key_id, permissions=sorted(principal.permissions),
        expires_at=principal.expires_at), items=[PermissionDescription(permission=permission, description=description,
        operations=[PermissionOperation(method=method, path=path) for (method, path), required in sorted(ROUTES.items()) if required == permission])
        for permission, description in PERMISSIONS.items()])


@router.get("", response_model=KeyList)
def list_keys(limit: Annotated[int, Query(ge=1, le=100)] = 20, offset: Annotated[int, Query(ge=0, le=100000)] = 0,
              principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Metadata only, including expired/revoked/retiring keys. Operator environment keys are not listed."""
    rows = db.query(ManagedApiKey).filter_by(organization_id=principal.organization_id).order_by(
        ManagedApiKey.created_at.desc(), ManagedApiKey.id.desc()).offset(offset).limit(limit + 1).all()
    return KeyList(items=[metadata(row) for row in rows[:limit]], has_more=len(rows) > limit, offset=offset)


@router.post("", status_code=201, response_model=KeyIssued)
def create_key(payload: KeyCreate, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Return the new integration secret once. Caller cannot grant permissions or a lifetime beyond its own."""
    within_grants(principal, payload.permissions)
    if payload.expires_at is not None and payload.expires_at <= datetime.utcnow():
        raise HTTPException(422, "API key expiry must be in the future")
    expiry = earliest(payload.expires_at, principal.expires_at)
    row, secret = issue_row(db, principal.organization_id, payload.name, payload.permissions, expiry)
    _audit(db, principal, "api_key_created", key_id=row.id, permissions=payload.permissions)
    db.commit()
    return KeyIssued(key=metadata(row), api_key=secret)


@router.post("/{key_id}/rotate", response_model=KeyRotated)
def rotate_key(key_id: str, payload: KeyRotation, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Create a replacement with the same permissions; old key expires after the overlap (0–86400 seconds). Only one rotation per key."""
    from datetime import timedelta
    row = target_key(db, principal, key_id, payload.expected_version)
    current = datetime.utcnow()
    if row.revoked_at or (row.expires_at and row.expires_at <= current) or row.rotated_to_id:
        raise HTTPException(409, "Only an active, unrotated API key can be rotated")
    replacement, secret = issue_row(db, principal.organization_id, row.name, json.loads(row.permissions_json),
        earliest(row.expires_at, principal.expires_at), rotated_from=row.id)
    row.expires_at = earliest(row.expires_at, current + timedelta(seconds=payload.overlap_seconds))
    row.rotated_to_id = replacement.id
    _audit(db, principal, "api_key_rotated", key_id=row.id, replacement_key_id=replacement.id, overlap_seconds=payload.overlap_seconds)
    db.commit()
    return KeyRotated(key=metadata(replacement), api_key=secret, previous_key=metadata(row))


@router.post("/{key_id}/revoke", response_model=KeyMetadata)
def revoke_key(key_id: str, payload: KeyVersion, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Permanently disable this managed key. Does not revoke independently issued candidate/camera credentials or child keys."""
    row = target_key(db, principal, key_id, payload.expected_version)
    if row.revoked_at is None:
        row.revoked_at = datetime.utcnow()
        _audit(db, principal, "api_key_revoked", key_id=row.id)
        db.commit()
    return metadata(row)
