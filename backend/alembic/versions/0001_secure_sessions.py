"""Version the schema and revoke legacy unscoped credentials/enrollments."""
from datetime import datetime
import secrets
from alembic import op
import sqlalchemy as sa

revision = "0001_secure_sessions"
down_revision = None
branch_labels = None
depends_on = None


def upgrade():
    from app.core.database import Base
    import app.models.data_models
    from app.core.access_control import digest
    connection = op.get_bind()
    existing_tables = sa.inspect(connection).get_table_names()
    Base.metadata.create_all(bind=connection)
    if "proctor_sessions" not in existing_tables:
        return
    columns = {column["name"] for column in sa.inspect(connection).get_columns("proctor_sessions")}
    additions = [
        sa.Column("organization_id", sa.String(128), nullable=False, server_default="default"),
        sa.Column("version_id", sa.Integer(), nullable=False, server_default="1"),
        sa.Column("candidate_name", sa.String(128)),
        sa.Column("mouth_status", sa.String(64), nullable=False, server_default="Normal"),
        sa.Column("concentration_status", sa.String(64), nullable=False, server_default="Concentrating"),
        sa.Column("custom_scoring_json", sa.Text()),
        sa.Column("identity_reviewed", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_frame_at", sa.DateTime()),
        sa.Column("last_gap_reported_at", sa.DateTime()),
        sa.Column("token_expires_at", sa.DateTime()),
        sa.Column("frame_challenge_hash", sa.String(64)),
        sa.Column("frame_challenge_expires_at", sa.DateTime()),
        sa.Column("review_required", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("privacy_notice_version", sa.String(128)),
        sa.Column("lawful_basis_reference", sa.String(255)),
    ]
    for column in additions:
        if column.name not in columns:
            op.add_column("proctor_sessions", column)
    connection.execute(sa.text("UPDATE proctor_sessions SET session_token=:token, token_expires_at=:now, face_embedding=NULL, face_enrolled=:no, identity_verified=:no, identity_reviewed=:no, status=CASE WHEN status='active' THEN 'expired' ELSE status END, ended_at=COALESCE(ended_at,:now)"), {"token": digest(secrets.token_urlsafe(32)), "now": datetime.utcnow(), "no": False})
    config_columns = {column["name"] for column in sa.inspect(connection).get_columns("proctor_scoring_config")}
    if "organization_id" not in config_columns:
        op.add_column("proctor_scoring_config", sa.Column("organization_id", sa.String(128), nullable=False, server_default="default"))
        op.create_index("uq_proctor_scoring_organization", "proctor_scoring_config", ["organization_id"], unique=True)
    if "version_id" not in config_columns:
        op.add_column("proctor_scoring_config", sa.Column("version_id", sa.Integer(), nullable=False, server_default="1"))


def downgrade():
    raise RuntimeError("Security migration is forward-only. Restore an encrypted backup to roll back.")
