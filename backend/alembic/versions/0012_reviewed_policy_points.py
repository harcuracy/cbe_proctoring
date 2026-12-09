"""Track human-reviewed event contributions to the exam submission threshold."""
from alembic import op
from sqlalchemy import Column, Integer, inspect

revision = "0012_reviewed_policy_points"
down_revision = "0011_second_camera"
branch_labels = None
depends_on = None


def upgrade():
    bind = op.get_bind()
    if "reviewed_violation_score" not in {c["name"] for c in inspect(bind).get_columns("course_exam_attempts")}:
        op.add_column("course_exam_attempts", Column("reviewed_violation_score", Integer, nullable=False, server_default="0"))
    if "exam_policy_points" not in {c["name"] for c in inspect(bind).get_columns("proctor_events")}:
        op.add_column("proctor_events", Column("exam_policy_points", Integer, nullable=True))


def downgrade():
    with op.batch_alter_table("proctor_events") as batch:
        batch.drop_column("exam_policy_points")
    with op.batch_alter_table("course_exam_attempts") as batch:
        batch.drop_column("reviewed_violation_score")
