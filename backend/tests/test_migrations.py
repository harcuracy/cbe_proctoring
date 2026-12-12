from datetime import datetime
from pathlib import Path
import tempfile
import unittest

from alembic import command
from alembic.config import Config
from sqlalchemy import Column, MetaData, Table, create_engine, inspect, text
from test_helpers import ServiceCase
from app.core.settings import SERVICE_DIR
from app.core.database import Base
from app.models.data_models import CourseExamAttempt, ProctorEvent, ProctorSession, ProctorScoringConfig


class MigrationTests(unittest.TestCase):
    def test_tenant_upgrade_preserves_v14_data_and_can_downgrade(self):
        with tempfile.TemporaryDirectory(prefix="proctor-tenant-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "v14.db").as_posix())
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE preserved_keys (id TEXT PRIMARY KEY)"))
                connection.execute(text("INSERT INTO preserved_keys VALUES ('existing-key')"))
                config = Config(str(SERVICE_DIR / "alembic.ini"))
                config.attributes["connection"] = connection
                command.stamp(config, "0014_managed_api_keys")
                command.upgrade(config, "head")
                columns = {item["name"] for item in inspect(connection).get_columns("tenants")}
                self.assertTrue({"id", "parent_organization_id", "slug", "name", "suspended_at", "version_id"} <= columns)
                self.assertEqual(connection.execute(text("SELECT id FROM preserved_keys")).scalar(), "existing-key")
                command.downgrade(config, "0014_managed_api_keys")
                self.assertNotIn("tenants", inspect(connection).get_table_names())
                self.assertEqual(connection.execute(text("SELECT COUNT(*) FROM preserved_keys")).scalar(), 1)
            engine.dispose()

    def test_key_upgrade_preserves_v13_data_and_can_downgrade(self):
        with tempfile.TemporaryDirectory(prefix="proctor-key-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "v13.db").as_posix())
            with engine.begin() as connection:
                connection.execute(text("CREATE TABLE preserved_data (value TEXT NOT NULL)"))
                connection.execute(text("INSERT INTO preserved_data VALUES ('existing-data')"))
                config = Config(str(SERVICE_DIR / "alembic.ini"))
                config.attributes["connection"] = connection
                command.stamp(config, "0013_learning_performance")
                command.upgrade(config, "head")
                columns = {item["name"] for item in inspect(connection).get_columns("managed_api_keys")}
                self.assertTrue({"secret_hash", "permissions_json", "revoked_at", "expires_at", "version_id"} <= columns)
                self.assertNotIn("api_key", columns)
                self.assertEqual(connection.execute(text("SELECT value FROM preserved_data")).scalar(), "existing-data")
                command.downgrade(config, "0013_learning_performance")
                self.assertNotIn("managed_api_keys", inspect(connection).get_table_names())
                self.assertEqual(connection.execute(text("SELECT COUNT(*) FROM preserved_data")).scalar(), 1)
            engine.dispose()

    def test_learning_upgrade_adds_tables_preserves_attempts_and_can_downgrade(self):
        with tempfile.TemporaryDirectory(prefix="proctor-learning-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "v12.db").as_posix())
            metadata = MetaData()
            Table("course_exam_attempts", metadata, *(Column(c.name, c.type, primary_key=c.primary_key, nullable=True)
                for c in CourseExamAttempt.__table__.columns))
            metadata.create_all(engine)
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO course_exam_attempts(id,status,answers_encrypted) VALUES('retained','submitted','unchanged-ciphertext')"))
                config = Config(str(SERVICE_DIR / "alembic.ini"))
                config.attributes["connection"] = connection
                command.stamp(config, "0012_reviewed_policy_points")
                command.upgrade(config, "head")
                self.assertTrue({"course_curricula", "attempt_academic_grades"} <= set(inspect(connection).get_table_names()))
                row = connection.execute(text("SELECT status,answers_encrypted FROM course_exam_attempts")).one()
                self.assertEqual(tuple(row), ("submitted", "unchanged-ciphertext"))
                command.downgrade(config, "0012_reviewed_policy_points")
                self.assertNotIn("course_curricula", inspect(connection).get_table_names())
                self.assertEqual(connection.execute(text("SELECT COUNT(*) FROM course_exam_attempts")).scalar(), 1)
            engine.dispose()

    def test_reviewed_points_upgrade_preserves_answers_and_does_not_backfill(self):
        with tempfile.TemporaryDirectory(prefix="proctor-reviewed-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "v11.db").as_posix())
            metadata = MetaData()
            for model, excluded in ((CourseExamAttempt, {"reviewed_violation_score"}),
                                    (ProctorEvent, {"exam_policy_points"})):
                Table(model.__tablename__, metadata, *(Column(c.name, c.type, primary_key=c.primary_key, nullable=True)
                    for c in model.__table__.columns if c.name not in excluded))
            metadata.create_all(engine)
            with engine.begin() as connection:
                connection.execute(text("INSERT INTO course_exam_attempts(id,status,violation_score,answers_encrypted) VALUES('existing','active',5,'unchanged-encrypted-answers')"))
                connection.execute(text("INSERT INTO proctor_events(id,event_type,points) VALUES(1,'phone_detected',10)"))
                config = Config(str(SERVICE_DIR / "alembic.ini"))
                config.attributes["connection"] = connection
                command.stamp(config, "0011_second_camera")
                command.upgrade(config, "head")
                attempt = connection.execute(text("SELECT * FROM course_exam_attempts")).mappings().one()
                self.assertEqual(attempt["status"], "active")
                self.assertEqual(attempt["violation_score"], 5)
                self.assertEqual(attempt["reviewed_violation_score"], 0)
                self.assertEqual(attempt["answers_encrypted"], "unchanged-encrypted-answers")
                event = connection.execute(text("SELECT * FROM proctor_events")).mappings().one()
                self.assertEqual(event["points"], 10)
                self.assertIsNone(event["exam_policy_points"])
            engine.dispose()

    def test_movement_upgrade_preserves_existing_session(self):
        with tempfile.TemporaryDirectory(prefix="proctor-movement-migration-") as directory:
            engine = create_engine("sqlite:///" + (Path(directory) / "v3.db").as_posix())
            metadata = MetaData()
            Table("proctor_sessions", metadata, *(Column(c.name, c.type, primary_key=c.primary_key, nullable=True)
                for c in ProctorSession.__table__.columns if c.name != "movement_warning_state"))
            # A stamped v3 database already has its event table. Later migrations
            # legitimately add columns there even when this test inserts no events.
            Table("proctor_events", metadata, *(Column(c.name, c.type, primary_key=c.primary_key, nullable=True)
                for c in ProctorEvent.__table__.columns if c.name != "exam_policy_points"))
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
