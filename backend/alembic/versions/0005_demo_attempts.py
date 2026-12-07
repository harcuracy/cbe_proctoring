"""Add development-only timed demo attempts without changing existing sessions."""
from alembic import op
import sqlalchemy as sa

revision = "0005_demo_attempts"
down_revision = "0004_movement_warnings"
branch_labels = None
depends_on = None


def upgrade():
    # The legacy initial migration creates current metadata for fresh databases.
    if "demo_attempts" in sa.inspect(op.get_bind()).get_table_names():
        return
    op.create_table("demo_attempts",
        sa.Column("session_id", sa.Integer(), sa.ForeignKey("proctor_sessions.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("version_id", sa.Integer(), nullable=False),
        sa.Column("duration_minutes", sa.Integer(), nullable=False),
        sa.Column("deadline", sa.DateTime(), nullable=False),
        sa.Column("monitoring_mode", sa.String(16), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column("answers_encrypted", sa.Text(), nullable=False))
    op.create_index("ix_demo_attempts_deadline", "demo_attempts", ["deadline"])
    op.create_index("ix_demo_attempts_status", "demo_attempts", ["status"])


def downgrade():
    op.drop_table("demo_attempts")
