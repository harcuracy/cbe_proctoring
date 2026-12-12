"""Provisioned isolated tenants with independent organization scopes."""
from alembic import op
from app.models.data_models import Tenant

revision = "0015_tenants"
down_revision = "0014_managed_api_keys"
branch_labels = None
depends_on = None


def upgrade():
    Tenant.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    Tenant.__table__.drop(op.get_bind(), checkfirst=True)
