"""Persist timed camera warnings and administrator-assigned exam policy points."""
from alembic import op
from sqlalchemy import Column, Integer, Text, inspect

revision = "0009_exam_policy_points"
down_revision = "0008_question_registry"
branch_labels = None
depends_on = None


def upgrade():
    existing = {column["name"] for column in inspect(op.get_bind()).get_columns("course_exam_attempts")}
    for name in ("head_turn_warnings", "gaze_away_warnings", "violation_score"):
        if name not in existing:
            op.add_column("course_exam_attempts", Column(name, Integer, nullable=False, server_default="0"))
    if "visual_state_json" not in existing:
        op.add_column("course_exam_attempts", Column("visual_state_json", Text, nullable=False, server_default="{}"))


def downgrade():
    with op.batch_alter_table("course_exam_attempts") as batch:
        for name in ("visual_state_json", "violation_score", "gaze_away_warnings", "head_turn_warnings"):
            batch.drop_column(name)
