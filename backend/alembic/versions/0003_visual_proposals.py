"""Keep visual detections pending until their own evidence is checked."""
from alembic import op
from app.models.data_models import VisualProposal

revision = "0003_visual_proposals"
down_revision = "0002_vlm_reviews"
branch_labels = None
depends_on = None


def upgrade():
    VisualProposal.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    VisualProposal.__table__.drop(op.get_bind())
