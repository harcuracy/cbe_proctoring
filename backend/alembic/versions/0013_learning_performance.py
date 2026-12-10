"""Course hierarchy and platform-reviewed academic marks, separate from proctoring."""
from alembic import op
import sqlalchemy as sa

revision = "0013_learning_performance"
down_revision = "0012_reviewed_policy_points"
branch_labels = None
depends_on = None


def upgrade():
    # The baseline creates current metadata on a fresh database. Existing v12
    # databases still need these tables, so match the earlier additive revisions.
    existing = set(sa.inspect(op.get_bind()).get_table_names())
    if "course_curricula" not in existing:
        op.create_table("course_curricula",
            sa.Column("organization_id", sa.String(128), primary_key=True),
            sa.Column("course_id", sa.String(128), primary_key=True),
            sa.Column("payload_encrypted", sa.Text(), nullable=False),
            sa.Column("version_id", sa.Integer(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False))
    if "attempt_academic_grades" not in existing:
        op.create_table("attempt_academic_grades",
            sa.Column("attempt_id", sa.String(32), sa.ForeignKey("course_exam_attempts.id", ondelete="CASCADE"), primary_key=True),
            sa.Column("organization_id", sa.String(128), nullable=False),
            sa.Column("payload_encrypted", sa.Text(), nullable=False),
            sa.Column("version_id", sa.Integer(), nullable=False),
            sa.Column("updated_at", sa.DateTime(), nullable=False))
        op.create_index("ix_attempt_academic_grades_organization_id", "attempt_academic_grades", ["organization_id"])


def downgrade():
    op.drop_index("ix_attempt_academic_grades_organization_id", table_name="attempt_academic_grades")
    op.drop_table("attempt_academic_grades")
    op.drop_table("course_curricula")
