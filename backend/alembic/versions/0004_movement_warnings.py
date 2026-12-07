"""Persist bounded movement-reminder history per session."""
from alembic import op
import sqlalchemy as sa

revision = "0004_movement_warnings"
down_revision = "0003_visual_proposals"
branch_labels = None
depends_on = None


def upgrade():
    columns = {column["name"] for column in sa.inspect(op.get_bind()).get_columns("proctor_sessions")}
    if "movement_warning_state" not in columns:
        op.add_column("proctor_sessions", sa.Column("movement_warning_state", sa.Text(), nullable=True))


def downgrade():
    op.drop_column("proctor_sessions", "movement_warning_state")
