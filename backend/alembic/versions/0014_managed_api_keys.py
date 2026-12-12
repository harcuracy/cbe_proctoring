"""Individually scoped, expiring and revocable integration keys."""
from alembic import op
from app.models.data_models import ManagedApiKey

revision = "0014_managed_api_keys"
down_revision = "0013_learning_performance"
branch_labels = None
depends_on = None


def upgrade():
    ManagedApiKey.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    ManagedApiKey.__table__.drop(op.get_bind(), checkfirst=True)
