import json
import asyncio
import os
from pathlib import Path
import tempfile
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from cryptography.fernet import Fernet

# Automated tests never upload images to a real model, even if local .env enables it.
os.environ["VLM_ENABLED"] = "false"
os.environ["ENABLE_GLASSES_DETECTION"] = "false"
os.environ["EXAM_GENERATION_ENABLED"] = "false"
os.environ["DEMO_EXAMS_ENABLED"] = "false"
os.environ["COURSE_KNOWLEDGE_ENABLED"] = "false"
os.environ["COURSE_PDF_UPLOAD_ENABLED"] = "false"
os.environ["COURSE_TEXT_INGESTION_ENABLED"] = "false"

temporary = tempfile.TemporaryDirectory(prefix="proctor-tests-")
ADMIN_KEY = "test-administrator-" + "a" * 40
OTHER_KEY = "other-administrator-" + "b" * 40
os.environ.update(ENVIRONMENT="development", DATABASE_URL="sqlite:///" + (Path(temporary.name) / "test.db").as_posix(), PROCTOR_API_KEY=ADMIN_KEY, PROCTOR_ADMIN_KEYS=json.dumps({"other-school": OTHER_KEY}), DATA_ENCRYPTION_KEYS=Fernet.generate_key().decode(), EVIDENCE_DIR=str(Path(temporary.name) / "evidence"), ENABLE_PHONE_DETECTION="false", REDIS_URL="", AUTO_TERMINATE="false", REQUESTS_PER_MINUTE="100000", RELEASE_APPROVED="false")

from fastapi.testclient import TestClient
from app.main import app


async def idle_vlm_worker():
    # Job tests explicitly invoke process_one with mocked responses. A daemon
    # must not race those invocations or inherit a temporary settings patch.
    await asyncio.Event().wait()


class ServiceCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.worker_patch = patch("app.main.vlm_worker", idle_vlm_worker)
        cls.worker_patch.start()
        cls.exam_worker_patch = patch("app.main.exam_worker", idle_vlm_worker)
        cls.exam_worker_patch.start()
        cls.provider_guard = patch("app.services.vlm_graph.describe_frames", new=AsyncMock(side_effect=AssertionError("Tests must explicitly mock hosted inference")))
        cls.provider_guard.start()
        cls.context = TestClient(app)
        cls.client = cls.context.__enter__()
        cls.admin = {"X-API-Key": ADMIN_KEY}
        cls.other_admin = {"X-API-Key": OTHER_KEY}

    @classmethod
    def tearDownClass(cls):
        cls.context.__exit__(None, None, None)
        cls.provider_guard.stop()
        cls.worker_patch.stop()
        cls.exam_worker_patch.stop()
        from app.core.database import engine
        engine.dispose()

    def create(self, **overrides):
        payload = {"candidate_id": "test-" + uuid.uuid4().hex, "privacy_notice_version": "test-notice-v1", "lawful_basis_reference": "test-institution-processing-record"}
        payload.update(overrides)
        response = self.client.post("/sessions", headers=self.admin, json=payload)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    @staticmethod
    def token(session):
        return {"X-Session-Token": session["session_token"]}
