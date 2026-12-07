from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from alembic import command
from alembic.config import Config
from sqlalchemy import Column, MetaData, Table, create_engine, inspect, text
from test_helpers import ServiceCase
from app.settings import SERVICE_DIR
from app.database import Base
from app.data_models import ProctorSession, ProctorScoringConfig


class MigrationTests(unittest.TestCase):
    def test_movement_upgrade_preserves_existing_session(self):
        with tempfile.TemporaryDirectory(prefix="proctor-movement-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "v3.db").as_posix())
            metadata = MetaData()
            Table("proctor_sessions", metadata, *(Column(c.name, c.type, primary_key=c.primary_key, nullable=True)
                for c in ProctorSession.__table__.columns if c.name != "movement_warning_state"))
            metadata.create_all(engine)
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO proctor_sessions(id,session_token,status,suspicious_score) VALUES(1,'existing-token','active',7)"))
                config = Config(str(SERVICE_DIR / "alembic.ini"))
                config.attributes["connection"] = connection
                command.stamp(config, "0003_visual_proposals")
                command.upgrade(config, "head")
                row = connection.execute(text("SELECT * FROM proctor_sessions WHERE id=1")).mappings().one()
                self.assertEqual(row["session_token"], "existing-token")
                self.assertEqual(row["status"], "active")
                self.assertEqual(row["suspicious_score"], 7)
                self.assertIsNone(row["movement_warning_state"])
            engine.dispose()

    def test_legacy_schema_upgrade_revokes_unscoped_credentials_and_identity(self):
        added = {"organization_id", "version_id", "identity_reviewed", "last_frame_at", "last_gap_reported_at", "token_expires_at", "frame_challenge_hash", "frame_challenge_expires_at", "review_required", "privacy_notice_version", "lawful_basis_reference"}
        with tempfile.TemporaryDirectory(prefix="proctor-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "legacy.db").as_posix())
            metadata = MetaData()
            for model in (ProctorSession, ProctorScoringConfig):
                Table(model.__tablename__, metadata, *(Column(column.name, column.type, primary_key=column.primary_key, nullable=True) for column in model.__table__.columns if column.name not in added))
            metadata.create_all(engine)
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO proctor_sessions(id,session_token,face_embedding,face_enrolled,identity_verified,status) VALUES(1,'old-bearer-token','[0.1]',1,1,'active')"))
                connection.execute(text("INSERT INTO proctor_scoring_config(id,config_json) VALUES(1,'{}')"))
                config = Config(str(SERVICE_DIR / "alembic.ini"))
                config.attributes["connection"] = connection
                command.upgrade(config, "head")
            with engine.connect() as connection:
                row = connection.execute(text("SELECT * FROM proctor_sessions WHERE id=1")).mappings().one()
                self.assertEqual(row["status"], "expired")
                self.assertNotEqual(row["session_token"], "old-bearer-token")
                self.assertIsNone(row["face_embedding"])
                self.assertFalse(row["identity_verified"])
                self.assertEqual(row["organization_id"], "default")
                self.assertTrue(added.issubset({column["name"] for column in inspect(connection).get_columns("proctor_sessions")}))
            engine.dispose()
