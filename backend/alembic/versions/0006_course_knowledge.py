"""Persist trusted study scope, generated exams and learner question history."""
from alembic import op

from app.models.data_models import ExamGenerationLease, LearnerCourseProgress, LearnerQuestionHistory, StoredCourseExam

revision = "0006_course_knowledge"
down_revision = "0005_demo_attempts"
branch_labels = None
depends_on = None


def upgrade():
    # The initial migration creates current metadata on fresh installations.
    for model in (LearnerCourseProgress, ExamGenerationLease, StoredCourseExam, LearnerQuestionHistory):
        model.__table__.create(op.get_bind(), checkfirst=True)


def downgrade():
    for model in (LearnerQuestionHistory, StoredCourseExam, ExamGenerationLease, LearnerCourseProgress):
        model.__table__.drop(op.get_bind(), checkfirst=True)
