"""Add encrypted frame windows and leased VLM advisory jobs."""
from alembic import op
from app.models.data_models import VlmFrame, VlmReview

revision = "0002_vlm_reviews"
down_revision = "0001_secure_sessions"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    VlmFrame.__table__.create(connection, checkfirst=True)
    VlmReview.__table__.create(connection, checkfirst=True)


def downgrade():
    VlmReview.__table__.drop(op.get_bind())
    VlmFrame.__table__.drop(op.get_bind())
