"""Scoped QR pairing and bounded second-camera evidence."""
from alembic import op
from app.models.data_models import SecondCamera

revision = "0011_second_camera"
down_revision = "0010_default_exam_policy"
branch_labels = None
depends_on = None


def upgrade():
    SecondCamera.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    SecondCamera.__table__.drop(op.get_bind(), checkfirst=True)
