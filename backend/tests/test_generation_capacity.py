"""Used-question admission, leased workers and bounded bulk submission; no paid calls."""
import asyncio
import copy
from dataclasses import replace
from datetime import datetime, timedelta
import json
import importlib.util
import os
from types import SimpleNamespace
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from fastapi import HTTPException

from test_helpers import ServiceCase
from test_course_knowledge import KNOWLEDGE, SCOPE
import test_course_knowledge as knowledge_tests
from test_exam_generation import CONFIG, RESULT
from app.services import generation_jobs, question_registry
from app.core.database import SessionLocal
from app.models.data_models import (ExamGenerationJob, LearnerCourseProgress, LearnerQuestionHistory,
                             OrganizationQuestion, StoredCourseExam)
from app.api.knowledge_api import KnowledgeExamRequest, fingerprint, generate_and_save, sealed
from app.services.knowledge_provider import embedding_signature
from app.services.vlm_provider import ProviderError


class CapacityCase(ServiceCase):
    save_scope = knowledge_tests.KnowledgeApiTests.save_scope
    embeddings = knowledge_tests.KnowledgeApiTests.embeddings
    generate = knowledge_tests.KnowledgeApiTests.generate

    def setUp(self):
        self.organization = "capacity-" + uuid.uuid4().hex
        key = "capacity-key-" + uuid.uuid4().hex
        self.admin = {"X-API-Key": key}
        env = patch.dict(os.environ, {"PROCTOR_ADMIN_KEYS": json.dumps({self.organization: key})})
        env.start(); self.addCleanup(env.stop)
        knowledge_tests.KnowledgeApiTests.setUp(self)
        self.config = replace(KNOWLEDGE, reuse_policy="organization", question_collection="used_questions")
        self.mocks["app.api.knowledge_api.settings"].return_value = self.config
        self.points = {}
        contexts = [patch("app.services.question_registry.check_collection", new=AsyncMock(return_value={"connected": True})),
                    patch("app.services.question_registry.qdrant", new=AsyncMock(side_effect=self.remote)),
                    patch("app.services.generation_jobs.exam_settings", return_value=CONFIG)]
        for context in contexts:
            context.start(); self.addCleanup(context.stop)
        self.addCleanup(self.remove_jobs)

    def remove_jobs(self):
        with SessionLocal() as db:
            db.query(ExamGenerationJob).filter_by(organization_id=self.organization).delete()
            db.commit()

    async def remote(self, config, method, suffix="", body=None):
        self.assertEqual(config.collection, "used_questions")
        self.assertEqual(config.vector_name, "")
        if method == "PUT" and suffix.startswith("/points"):
            for point in body["points"]:
                self.assertNotIn("text", point["payload"])
                self.assertNotIn("candidate_id", point["payload"])
                self.points[point["id"]] = point
            return {"result": {"status": "completed"}}
        if suffix == "/points/query":
            self.assertTrue(body["params"]["exact"])
            org = body["filter"]["must"][0]["match"]["value"]
            signature = body["filter"]["must"][1]["match"]["value"]
            found = []
            for point in self.points.values():
                score = sum(a * b for a, b in zip(point["vector"], body["query"], strict=True))
                if point["payload"]["organization_id"] == org and point["payload"]["embedding_signature"] == signature and score >= body["score_threshold"]:
                    found.append({"payload": point["payload"], "score": score})
            return {"result": {"points": found[:1]}}
        raise AssertionError("Unexpected Qdrant operation")

    def request(self, key=None, **overrides):
        return {"request_key": key or uuid.uuid4().hex,
                "exam": {"candidate_id": self.candidate, "course_ids": ["python-intro"], "question_count": 1, **overrides}}

    def submit(self, body=None):
        response = self.client.post("/knowledge/generation-jobs", headers=self.admin, json=body or self.request())
        self.assertEqual(response.status_code, 202, response.text)
        return response.json()


class GlobalQuestionTests(CapacityCase):
    def test_different_learners_cannot_receive_same_question_and_index_contains_no_stems(self):
        self.assertEqual(self.generate().status_code, 200)
        self.candidate = "next-" + uuid.uuid4().hex
        self.save_scope()
        response = self.generate()
        self.assertEqual(response.status_code, 409, response.text)
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 1)
            row = db.query(OrganizationQuestion).filter_by(organization_id=self.organization).one()
            self.assertIsNotNone(row.indexed_at)
            self.assertNotIn(RESULT["questions"][0]["question"], row.payload_encrypted)
        self.assertEqual(len(self.points), 1)

    def test_historical_questions_are_backfilled_before_generation(self):
        with patch("app.api.knowledge_api.settings", return_value=KNOWLEDGE):
            self.assertEqual(self.generate().status_code, 200)
        self.candidate = "returning-" + uuid.uuid4().hex; self.save_scope()
        self.assertEqual(self.generate().status_code, 409)
        self.assertEqual(len(self.points), 1)
        with SessionLocal() as db:
            self.assertIsNotNone(db.query(OrganizationQuestion).filter_by(organization_id=self.organization).one().indexed_at)

    def test_semantic_match_outside_recent_prompt_window_is_rejected(self):
        vector = [0, 1, 0]
        payload = question_registry.point(self.config, self.organization, fingerprint("Earlier scenario"), vector)
        self.points[payload["id"]] = payload
        response = self.generate()
        self.assertEqual(response.status_code, 409, response.text)
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 0)

    def test_final_recheck_stops_race_and_unavailable_index_cannot_publish(self):
        with patch("app.services.question_registry.matches", new=AsyncMock(side_effect=[False, True])):
            response = self.generate()
            self.assertEqual(response.status_code, 409)
            self.assertEqual(response.headers["retry-after"], "3")
        with patch("app.services.question_registry.write", new=AsyncMock(side_effect=ProviderError("index_offline", True))):
            self.assertEqual(self.generate().status_code, 503)
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 0)
            self.assertEqual(db.query(LearnerQuestionHistory).filter_by(organization_id=self.organization).count(), 0)

    def test_parallel_generations_only_publish_one_matching_exam(self):
        other = "parallel-" + uuid.uuid4().hex
        with SessionLocal() as db:
            db.add(LearnerCourseProgress(organization_id=self.organization, candidate_id=other, scope_encrypted=sealed(SCOPE)))
            db.commit()

        async def run():
            barrier, arrived = asyncio.Event(), []
            from app.services.exam_generation import generate_exam as real_generate
            async def generate(*args, **kwargs):
                arrived.append(True)
                if len(arrived) == 2: barrier.set()
                await asyncio.wait_for(barrier.wait(), 5)
                return await real_generate(*args, **kwargs)
            async def one(candidate):
                with SessionLocal() as db:
                    return await generate_and_save(KnowledgeExamRequest(candidate_id=candidate,
                        course_ids=["python-intro"], question_count=1), SimpleNamespace(organization_id=self.organization), db)
            with patch("app.api.knowledge_api.generate_exam", new=AsyncMock(side_effect=generate)):
                return await asyncio.gather(one(self.candidate), one(other), return_exceptions=True)
        results = asyncio.run(run())
        self.assertEqual(sum(isinstance(result, HTTPException) and result.status_code == 409 for result in results), 1, repr(results))
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 1)

    def test_embedding_change_requires_explicit_migration_and_question_collection_is_separate(self):
        self.assertEqual(self.generate().status_code, 200)
        self.candidate = "new-" + uuid.uuid4().hex; self.save_scope()
        self.mocks["app.api.knowledge_api.settings"].return_value = replace(self.config, embedding_model="changed")
        self.assertEqual(self.generate().status_code, 409)
        with self.assertRaises(HTTPException):
            question_registry.index_config(replace(self.config, question_collection=self.config.collection))


class GenerationJobTests(CapacityCase):
    def test_idempotency_conflict_and_tenant_isolation(self):
        payload = self.request()
        first, second = self.submit(payload), self.submit(payload)
        self.assertEqual(first["job_id"], second["job_id"])
        payload["exam"]["duration_minutes"] = 77
        conflict = self.client.post("/knowledge/generation-jobs", headers=self.admin, json=payload)
        self.assertEqual(conflict.status_code, 409)
        from test_helpers import ADMIN_KEY
        self.assertEqual(self.client.get("/knowledge/generation-jobs/" + first["job_id"], headers={"X-API-Key": ADMIN_KEY}).status_code, 404)
        self.assertEqual(self.client.get("/knowledge/generation-jobs").status_code, 401)

    def test_worker_publishes_exam_and_completion_atomically_once(self):
        job = self.submit()
        self.assertTrue(asyncio.run(generation_jobs.process_one()))
        result = self.client.get("/knowledge/generation-jobs/" + job["job_id"], headers=self.admin).json()
        self.assertEqual(result["status"], "completed", result)
        self.assertIsNotNone(result["exam_id"])
        self.assertFalse(asyncio.run(generation_jobs.process_one()))
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 1)

    def test_expired_job_lease_cannot_publish_and_is_recoverable(self):
        job = self.submit()
        with SessionLocal() as db:
            claimed = generation_jobs.claim_one(db)
            self.assertEqual(claimed[0], job["job_id"])
            db.query(ExamGenerationJob).filter_by(id=job["job_id"]).update({"lease_expires_at": datetime.utcnow() - timedelta(seconds=1)})
            db.commit()
            with self.assertRaises(HTTPException):
                asyncio.run(generate_and_save(KnowledgeExamRequest.model_validate(claimed[4]),
                    SimpleNamespace(organization_id=self.organization), db, job=(claimed[0], claimed[1])))
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 0)
            recovered = generation_jobs.claim_one(db)
            self.assertEqual(recovered[0], claimed[0])
            self.assertNotEqual(recovered[1], claimed[1])
            self.assertEqual(recovered[3], 2)
            generation_jobs.record_failure(db, claimed[0], claimed[1], 1, "old_worker", "stale", False)
            db.expire_all()
            self.assertEqual(db.get(ExamGenerationJob, claimed[0]).lease_token, recovered[1])

    def test_transient_failure_retries_and_insufficient_content_fails_without_exam(self):
        job = self.submit()
        with patch("app.services.generation_jobs.generate_and_save", new=AsyncMock(side_effect=HTTPException(503, "Temporary outage"))):
            asyncio.run(generation_jobs.process_one())
        with SessionLocal() as db:
            row = db.get(ExamGenerationJob, job["job_id"])
            self.assertEqual(row.status, "queued")
            self.assertGreater(row.available_at, datetime.utcnow())
            row.available_at = datetime.utcnow() - timedelta(seconds=1); db.commit()
        with patch("app.services.generation_jobs.generate_and_save", new=AsyncMock(side_effect=HTTPException(409, "Add more approved material"))):
            asyncio.run(generation_jobs.process_one())
        result = self.client.get("/knowledge/generation-jobs/" + job["job_id"], headers=self.admin).json()
        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["error_code"], "fresh_questions_unavailable")
        self.assertIsNone(result["exam_id"])

    def test_bulk_admission_for_one_thousand_learners_and_queue_backpressure(self):
        candidates = ["bulk-" + uuid.uuid4().hex for _ in range(1000)]
        with SessionLocal() as db:
            encrypted = sealed(SCOPE)
            db.add_all([LearnerCourseProgress(organization_id=self.organization, candidate_id=candidate,
                                             scope_encrypted=encrypted) for candidate in candidates])
            db.commit()
        ids = set()
        for start in range(0, 1000, 100):
            payload = {"items": [self.request(candidate_id=candidate) for candidate in candidates[start:start + 100]]}
            response = self.client.post("/knowledge/generation-jobs/batch", headers=self.admin, json=payload)
            self.assertEqual(response.status_code, 202, response.text)
            ids.update(item["job_id"] for item in response.json()["items"])
        self.assertEqual(len(ids), 1000)
        self.mocks["app.services.exam_generation.complete_json"].assert_not_awaited()
        with patch("app.services.generation_jobs.MAX_PENDING_PER_ORGANIZATION", 1000):
            full = self.client.post("/knowledge/generation-jobs", headers=self.admin, json=self.request())
            self.assertEqual(full.status_code, 429)
        out_of_scope = self.request(course_ids=["unearned-course"])
        self.assertEqual(self.client.post("/knowledge/generation-jobs", headers=self.admin, json=out_of_scope).status_code, 403)


class LearnerRetakeTests(CapacityCase):
    def setUp(self):
        super().setUp()
        self.mocks["app.api.knowledge_api.settings"].return_value = KNOWLEDGE

    def test_retake_after_two_weeks_requires_new_question_and_other_learners_can_overlap(self):
        first = self.submit()
        asyncio.run(generation_jobs.process_one())
        with SessionLocal() as db:
            exam = db.query(StoredCourseExam).filter_by(organization_id=self.organization).one()
            original_id = exam.exam_id
            exam.created_at = datetime.utcnow() - timedelta(days=15)
            db.commit()
        fresh = copy.deepcopy(RESULT)
        fresh["questions"][0].update(question="Which index bounds starting value is taught for a nonempty list?",
            options=["Zero", "One", "Two", "Minus one"], correct_option_index=0,
            explanation="List indexes start at zero.", source_quote="List indexes start at zero.")
        self.mocks["app.services.exam_generation.complete_json"].return_value = json.dumps(fresh)
        retake = self.submit()
        asyncio.run(generation_jobs.process_one())
        result = self.client.get("/knowledge/generation-jobs/" + retake["job_id"], headers=self.admin).json()
        self.assertEqual(result["status"], "completed", result)
        self.assertNotEqual(result["exam_id"], original_id)
        duplicate = self.submit()
        asyncio.run(generation_jobs.process_one())
        failed = self.client.get("/knowledge/generation-jobs/" + duplicate["job_id"], headers=self.admin).json()
        self.assertEqual(failed["status"], "failed")
        self.assertEqual(failed["error_code"], "fresh_questions_unavailable")
        self.candidate = "different-" + uuid.uuid4().hex; self.save_scope()
        other = self.submit()
        asyncio.run(generation_jobs.process_one())
        shared = self.client.get("/knowledge/generation-jobs/" + other["job_id"], headers=self.admin).json()
        self.assertEqual(shared["status"], "completed", shared)
        self.assertEqual(len(self.points), 0)
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(organization_id=self.organization).count(), 3)
            self.assertEqual(db.query(LearnerQuestionHistory).filter_by(organization_id=self.organization).count(), 3)

    def test_default_configuration_protects_each_learner_without_requiring_global_index(self):
        from app.services.knowledge_config import settings
        with patch.dict(os.environ, {}, clear=True):
            config = settings()
        self.assertEqual(config.reuse_policy, "learner")
        self.assertNotIn("QDRANT_QUESTION_COLLECTION", config.missing)


class RegistryTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_unscoped_vector_result_is_rejected(self):
        config = replace(KNOWLEDGE, question_collection="used_questions")
        payload = {"organization_id": "wrong-school", "embedding_signature": embedding_signature(config)}
        with patch("app.services.question_registry.qdrant", new=AsyncMock(return_value={"result": {"points": [{"score": .99, "payload": payload}]}})):
            with self.assertRaises(ProviderError):
                await question_registry.matches(config, "expected-school", [[1, 0, 0]])

    async def test_initialization_only_creates_dedicated_history_collection(self):
        config = replace(KNOWLEDGE, question_collection="used_questions")
        calls = AsyncMock(return_value={"result": {"status": "completed"}})
        check = AsyncMock(side_effect=[ProviderError("not_found", status_code=404), {"connected": True}])
        with patch("app.services.question_registry.qdrant", new=calls), patch("app.services.question_registry.check_collection", new=check):
            self.assertTrue((await question_registry.initialize(config))["ready"])
        self.assertEqual(calls.await_count, 3)
        for call in calls.call_args_list:
            self.assertEqual(call.args[0].collection, "used_questions")


class RegistryMigrationTests(unittest.TestCase):
    def test_existing_learner_history_backfills_once_per_organization_and_question(self):
        from pathlib import Path
        from sqlalchemy import create_engine, select
        from app.api.knowledge_api import opened
        engine = create_engine("sqlite://")
        with engine.begin() as connection:
            StoredCourseExam.__table__.create(connection)
            LearnerQuestionHistory.__table__.create(connection)
            connection.execute(StoredCourseExam.__table__.insert(), [{"exam_id": "old-exam", "organization_id": "school",
                "candidate_id": "one", "payload_encrypted": "unused"}])
            vector = {"text": "Previously used question?", "vector": [0, 1, 0]}
            history = {"organization_id": "school", "exam_id": "old-exam", "fingerprint": fingerprint(vector["text"]),
                "embedding_signature": embedding_signature(KNOWLEDGE), "payload_encrypted": sealed(vector)}
            connection.execute(LearnerQuestionHistory.__table__.insert(), [{**history, "candidate_id": "one"}, {**history, "candidate_id": "two"}])
            path = Path(__file__).resolve().parents[1] / "alembic/versions/0008_question_registry.py"
            spec = importlib.util.spec_from_file_location("registry_migration", path)
            module = importlib.util.module_from_spec(spec); spec.loader.exec_module(module)
            with patch.object(module.op, "get_bind", return_value=connection):
                module.upgrade()
                module.upgrade()
            rows = connection.execute(select(OrganizationQuestion.__table__)).mappings().all()
            self.assertEqual(len(rows), 1)
            self.assertEqual(opened(rows[0]["payload_encrypted"]), vector)
            self.assertIsNone(rows[0]["indexed_at"])
        engine.dispose()
