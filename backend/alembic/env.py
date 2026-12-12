from alembic import context
from app.core.database import engine, Base
from app.models.data_models import ProctorSession, ProctorEvent, ProctorScoringConfig, AuditRecord, OutboxMessage

def run(connection):
    context.configure(connection=connection, target_metadata=Base.metadata, compare_type=True)
    with context.begin_transaction():
        context.run_migrations()


provided = context.config.attributes.get("connection")
if provided is not None:
    run(provided)
else:
    with engine.connect() as connection:
        run(connection)
