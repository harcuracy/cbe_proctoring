"""Organization-wide defaults for newly issued exams."""
from alembic import op
from app.models.data_models import OrganizationExamPolicy

revision = "0010_default_exam_policy"
down_revision = "0009_exam_policy_points"
branch_labels = None
depends_on = None


def upgrade():
    OrganizationExamPolicy.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    OrganizationExamPolicy.__table__.drop(op.get_bind(), checkfirst=True)
