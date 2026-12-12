"""Persist controlled exam attempts and idempotent monitoring signals."""
from alembic import op
from app.models.data_models import CourseExamAttempt, ExamAttemptSignal

revision = "0007_exam_delivery"
down_revision = "0006_course_knowledge"
branch_labels = None
depends_on = None


def upgrade():
    for model in (CourseExamAttempt, ExamAttemptSignal):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    for model in (ExamAttemptSignal, CourseExamAttempt):
        model.__table__.drop(op.get_bind(), checkfirst=True)
