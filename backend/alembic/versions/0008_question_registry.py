"""Organization-wide used questions and durable exam generation jobs."""
from alembic import op
from sqlalchemy import func, select
from app.models.data_models import (ExamGenerationJob, LearnerQuestionHistory,
                             OrganizationQuestion, QuestionPublicationLease)

revision = "0008_question_registry"
down_revision = "0007_exam_delivery"
branch_labels = None
depends_on = None


def upgrade():
    connection = op.get_bind()
    for model in (OrganizationQuestion, QuestionPublicationLease, ExamGenerationJob):
        model.__table__.create(connection, checkfirst=True)
    history, registry = LearnerQuestionHistory.__table__, OrganizationQuestion.__table__
    first = select(func.min(history.c.id)).group_by(history.c.organization_id, history.c.fingerprint)
    existing = select(registry.c.id).where(registry.c.organization_id == history.c.organization_id,
                                          registry.c.fingerprint == history.c.fingerprint).exists()
    columns = ["organization_id", "fingerprint", "embedding_signature", "payload_encrypted"]
    connection.execute(registry.insert().from_select(columns, select(*(history.c[key] for key in columns))
        .where(history.c.id.in_(first), ~existing)))


def downgrade():
    for model in (ExamGenerationJob, QuestionPublicationLease, OrganizationQuestion):
        model.__table__.drop(op.get_bind(), checkfirst=True)
