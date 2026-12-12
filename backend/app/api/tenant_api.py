"""Partner-scoped multi-tenant provisioning with isolated organization boundaries."""
from datetime import datetime, timezone
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import Field, field_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.api.api_key_api import KeyIssued, KeyMetadata, earliest, issue_row, metadata as key_metadata
from app.schemas.api_models import UTCModel
from app.core.api_permissions import TENANT_PERMISSIONS
from app.core.database import get_db
from app.models.data_models import Tenant
from app.api.exam_api import require_admin
from app.services.exam_generation import StrictModel
from app.api.session_api import _audit

router = APIRouter(prefix="/tenants", tags=["Multi-Tenant Provisioning"])
TenantSlug = Annotated[str, Field(min_length=2, max_length=64, pattern=r"^[a-z0-9][a-z0-9_-]{1,63}$")]
_ALLOWED_TENANT_PERMISSIONS = frozenset(TENANT_PERMISSIONS)


def _normalize_utc_expiry(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("expires_at requires an explicit timezone")
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _validate_tenant_permissions(value: list[str] | None) -> list[str] | None:
    if value is None:
        return None
    if len(set(value)) != len(value):
        raise ValueError("Use distinct permission names from GET /api-keys/permissions")
    if "*" in value or "tenants:manage" in value or set(value) - _ALLOWED_TENANT_PERMISSIONS:
        raise ValueError("Tenant keys may only grant tenant-level permissions (excluding '*' and 'tenants:manage')")
    return value


class TenantCreate(StrictModel):
    slug: TenantSlug
    name: Annotated[str, Field(min_length=1, max_length=128)]
    admin_key_name: Annotated[str, Field(min_length=1, max_length=128)] = "Tenant Admin Key"
    permissions: Annotated[list[str], Field(min_length=1, max_length=32)] | None = None
    expires_at: Annotated[datetime, Field(strict=False)] | None = None

    @field_validator("expires_at")
    @classmethod
    def utc_expiry(cls, value):
        return _normalize_utc_expiry(value)

    @field_validator("permissions")
    @classmethod
    def valid_permissions(cls, value):
        return _validate_tenant_permissions(value)


class TenantBootstrapKey(StrictModel):
    name: Annotated[str, Field(min_length=1, max_length=128)]
    permissions: Annotated[list[str], Field(min_length=1, max_length=32)] | None = None
    expires_at: Annotated[datetime, Field(strict=False)] | None = None

    @field_validator("expires_at")
    @classmethod
    def utc_expiry(cls, value):
        return _normalize_utc_expiry(value)

    @field_validator("permissions")
    @classmethod
    def valid_permissions(cls, value):
        return _validate_tenant_permissions(value)


class TenantVersion(StrictModel):
    expected_version: Annotated[int, Field(ge=1)]


class TenantMetadata(UTCModel):
    tenant_id: str
    organization_id: str
    slug: str
    name: str
    status: Literal["active", "suspended"]
    version: int
    created_at: datetime
    suspended_at: datetime | None


class TenantCreated(UTCModel):
    tenant: TenantMetadata
    admin_key: KeyMetadata
    api_key: str = Field(
        json_schema_extra={"format": "password"},
        description="Bootstrap tenant admin API key returned once at creation. Store on the tenant's backend.",
    )


class TenantList(StrictModel):
    items: list[TenantMetadata]
    has_more: bool
    offset: int


def _tenant_view(row: Tenant) -> TenantMetadata:
    return TenantMetadata(
        tenant_id=row.id,
        organization_id=row.id,
        slug=row.slug,
        name=row.name,
        status="suspended" if row.suspended_at else "active",
        version=row.version_id,
        created_at=row.created_at,
        suspended_at=row.suspended_at,
    )


def _owned_tenant(db: Session, principal, tenant_id: str, *, for_update: bool = False) -> Tenant:
    query = db.query(Tenant).filter_by(id=tenant_id, parent_organization_id=principal.organization_id)
    if for_update:
        query = query.with_for_update()
    row = query.first()
    if row is None:
        raise HTTPException(404, "Tenant not found")
    return row


@router.post("", status_code=201, response_model=TenantCreated)
def create_tenant(payload: TenantCreate, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Provision an isolated tenant organization and return its one-time bootstrap admin key."""
    if payload.expires_at is not None and payload.expires_at <= datetime.utcnow():
        raise HTTPException(422, "API key expiry must be in the future")
    if db.query(Tenant.id).filter_by(parent_organization_id=principal.organization_id, slug=payload.slug).first():
        raise HTTPException(409, "A tenant with this slug already exists")
    tenant_id = "t_" + uuid.uuid4().hex[:16]
    granted = payload.permissions if payload.permissions is not None else list(TENANT_PERMISSIONS)
    expiry = earliest(payload.expires_at, principal.expires_at)
    tenant = Tenant(id=tenant_id, parent_organization_id=principal.organization_id, slug=payload.slug, name=payload.name)
    db.add(tenant)
    try:
        db.flush()
        key_row, secret = issue_row(db, tenant.id, payload.admin_key_name, granted, expiry)
        _audit(db, principal, "tenant_created", tenant_id=tenant.id, slug=tenant.slug, admin_key_id=key_row.id)
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A tenant with this slug already exists") from None
    return TenantCreated(tenant=_tenant_view(tenant), admin_key=key_metadata(key_row), api_key=secret)


@router.get("", response_model=TenantList)
def list_tenants(
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
    principal=Depends(require_admin),
    db: Session = Depends(get_db),
):
    rows = (
        db.query(Tenant)
        .filter_by(parent_organization_id=principal.organization_id)
        .order_by(Tenant.created_at.desc(), Tenant.id.desc())
        .offset(offset)
        .limit(limit + 1)
        .all()
    )
    return TenantList(items=[_tenant_view(row) for row in rows[:limit]], has_more=len(rows) > limit, offset=offset)


@router.get("/{tenant_id}", response_model=TenantMetadata)
def get_tenant(tenant_id: str, principal=Depends(require_admin), db: Session = Depends(get_db)):
    return _tenant_view(_owned_tenant(db, principal, tenant_id))


@router.post("/{tenant_id}/keys", status_code=201, response_model=KeyIssued)
def create_tenant_key(
    tenant_id: str,
    payload: TenantBootstrapKey,
    principal=Depends(require_admin),
    db: Session = Depends(get_db),
):
    """Issue a bootstrap or recovery API key scoped exclusively to this child tenant."""
    if payload.expires_at is not None and payload.expires_at <= datetime.utcnow():
        raise HTTPException(422, "API key expiry must be in the future")
    tenant = _owned_tenant(db, principal, tenant_id, for_update=True)
    if tenant.suspended_at is not None:
        raise HTTPException(409, "Suspended tenants cannot issue new API keys")
    granted = payload.permissions if payload.permissions is not None else list(TENANT_PERMISSIONS)
    expiry = earliest(payload.expires_at, principal.expires_at)
    key_row, secret = issue_row(db, tenant.id, payload.name, granted, expiry)
    _audit(db, principal, "tenant_key_created", tenant_id=tenant.id, key_id=key_row.id, permissions=granted)
    db.commit()
    return KeyIssued(key=key_metadata(key_row), api_key=secret)


@router.post("/{tenant_id}/suspend", response_model=TenantMetadata)
def suspend_tenant(
    tenant_id: str,
    payload: TenantVersion,
    principal=Depends(require_admin),
    db: Session = Depends(get_db),
):
    tenant = _owned_tenant(db, principal, tenant_id, for_update=True)
    if tenant.version_id != payload.expected_version:
        raise HTTPException(409, "Tenant changed; reload its version before retrying")
    if tenant.suspended_at is None:
        tenant.suspended_at = datetime.utcnow()
        _audit(db, principal, "tenant_suspended", tenant_id=tenant.id)
        db.commit()
    return _tenant_view(tenant)


@router.post("/{tenant_id}/activate", response_model=TenantMetadata)
def activate_tenant(
    tenant_id: str,
    payload: TenantVersion,
    principal=Depends(require_admin),
    db: Session = Depends(get_db),
):
    tenant = _owned_tenant(db, principal, tenant_id, for_update=True)
    if tenant.version_id != payload.expected_version:
        raise HTTPException(409, "Tenant changed; reload its version before retrying")
    if tenant.suspended_at is not None:
        tenant.suspended_at = None
        _audit(db, principal, "tenant_activated", tenant_id=tenant.id)
        db.commit()
    return _tenant_view(tenant)
