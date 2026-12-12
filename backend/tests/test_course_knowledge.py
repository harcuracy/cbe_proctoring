"""Real retrieval transport contracts, trusted scope, durable history and PDF ingestion."""
import copy
from dataclasses import replace
from datetime import datetime, timedelta
import io
import json
import os
import unittest
import uuid
from unittest.mock import AsyncMock, patch

import httpx
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject

from test_helpers import ServiceCase
from test_exam_generation import CONFIG, CONTENT, RESULT
from app.core.database import SessionLocal
from app.models.data_models import ExamGenerationLease, LearnerQuestionHistory, StoredCourseExam
from app.api.knowledge_api import lease, release, repeats
from app.services.knowledge_config import KnowledgeSettings, settings, validate_settings
from app.services.knowledge_provider import check_collection, embed, retrieve
from app.services.pdf_extract import extract
from app.services.vlm_provider import ProviderError

KNOWLEDGE = KnowledgeSettings(True, "https://vectors.example", "courses", "existing-embedding-model", 3,
    embedding_key="private-embedding-key", qdrant_key="private-vector-key", pdf_upload_enabled=True, reuse_policy="learner")
SCOPE = {"courses": [{"course_id": "python-intro", "title": "Introduction to Python", "lesson_ids": ["lists"]}]}
CHUNK = {"chunk_id": "123", "course_id": "python-intro", "lesson_id": "lists", "title": "Python", "text": CONTENT,
         "page": 1, "document_id": "test-document"}


def pdf(text=CONTENT, encrypted=False):
    writer = PdfWriter()
    page = writer.add_blank_page(width=595, height=842)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"), NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): writer._add_object(font)})})
    stream = DecodedStreamObject()
    stream.set_data(("BT /F1 10 Tf 30 800 Td (" + text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)") + ") Tj ET").encode())
    page[NameObject("/Contents")] = writer._add_object(stream)
    if encrypted:
        writer.encrypt("password")
    output = io.BytesIO(); writer.write(output)
    return output.getvalue()


class KnowledgeTransportTests(unittest.IsolatedAsyncioTestCase):
    async def test_gemini_omitted_zero_index_preserves_order_and_rejects_other_missing_indexes(self):
        config = replace(KNOWLEDGE, embedding_url="https://generativelanguage.googleapis.com/v1beta/openai")
        envelope = {"data": [{"embedding": [2, 0, 0]}, {"index": 1, "embedding": [0, 3, 0]}]}
        with patch("app.services.knowledge_provider.request_json", new=AsyncMock(return_value=envelope)):
            self.assertEqual(await embed(config, ["first", "second"]), [[1, 0, 0], [0, 1, 0]])
            with self.assertRaises(ProviderError):
                await embed(KNOWLEDGE, ["first", "second"])
        for data in ([{"index": 0, "embedding": [1, 0, 0]}, {"embedding": [0, 1, 0]}],
                [{"embedding": [1, 0, 0]}, {"embedding": [0, 1, 0]}],
                [{"embedding": [1, 0, 0]}], [{"embedding": [1, 0]}, {"embedding": [0, 1]}]):
            with self.subTest(data=data), patch("app.services.knowledge_provider.request_json", new=AsyncMock(return_value={"data": data})):
                with self.assertRaises(ProviderError):
                    await embed(config, ["first", "second"])

    async def test_default_vector_accepts_single_and_empty_name_map_but_rejects_wrong_shape(self):
        for vector in ({"size": 3, "distance": "Cosine"}, {"": {"size": 3, "distance": "Cosine"}}):
            with self.subTest(vector=vector), patch("app.services.knowledge_provider.qdrant", new=AsyncMock(
                    return_value={"result": {"config": {"params": {"vectors": vector}}}})):
                self.assertTrue((await check_collection(KNOWLEDGE))["connected"])
        for vector in ({"": {"size": 2, "distance": "Cosine"}}, {"": {"size": 3, "distance": "Dot"}}):
            with self.subTest(vector=vector), patch("app.services.knowledge_provider.qdrant", new=AsyncMock(
                    return_value={"result": {"config": {"params": {"vectors": vector}}}})):
                with self.assertRaises(ProviderError):
                    await check_collection(KNOWLEDGE)

    async def test_embeddings_are_batched_ordered_normalized_and_private(self):
        original, calls = httpx.AsyncClient, []
        def handler(request):
            calls.append(request)
            body = json.loads(request.content)
            self.assertEqual(body["model"], KNOWLEDGE.embedding_model)
            self.assertEqual(body["dimensions"], 3)
            self.assertEqual(request.headers["authorization"], "Bearer private-embedding-key")
            return httpx.Response(200, json={"data": [{"index": i, "embedding": [0, i + 2, 0]} for i in reversed(range(len(body["input"])))]})
        with patch("app.services.knowledge_provider.httpx.AsyncClient", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)):
            vectors = await embed(KNOWLEDGE, ["source"] * 17)
        self.assertEqual(vectors, [[0, 1, 0]] * 17)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("private-", repr(KNOWLEDGE))

    async def test_bad_embedding_dimensions_nan_duplicate_indexes_and_http_errors_fail_closed(self):
        envelopes = [{"data": [{"index": 0, "embedding": vector}]} for vector in ([0, 0], [0, 0, 0], [True, 1, 0], [float("inf"), 1, 0])]
        envelopes += [{"data": [{"index": 1, "embedding": [1, 0, 0]}]}, {"data": []}]
        for envelope in envelopes:
            with self.subTest(envelope=envelope), patch("app.services.knowledge_provider.request_json", new=AsyncMock(return_value=envelope)):
                with self.assertRaises(ProviderError):
                    await embed(KNOWLEDGE, ["source"])
        original = httpx.AsyncClient
        with patch("app.services.knowledge_provider.httpx.AsyncClient", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(lambda request: httpx.Response(401, text="private-secret")), **kwargs)):
            with self.assertRaises(ProviderError) as raised:
                await embed(KNOWLEDGE, ["source"])
        self.assertNotIn("private-secret", str(raised.exception))

    async def test_qdrant_filters_use_trusted_org_course_and_lessons_and_named_vector(self):
        config = replace(KNOWLEDGE, vector_name="course_vector", text_key="content")
        original = httpx.AsyncClient
        def handler(request):
            self.assertEqual(str(request.url), "https://vectors.example/collections/courses/points/query")
            body = json.loads(request.content)
            self.assertEqual(body["using"], "course_vector")
            self.assertEqual(body["filter"]["must"], [
                {"key": "organization_id", "match": {"value": "school"}},
                {"key": "course_id", "match": {"value": "python-intro"}},
                {"key": "lesson_id", "match": {"any": ["lists"]}}])
            self.assertFalse(body["with_vector"])
            return httpx.Response(200, json={"result": {"points": [{"id": 1, "payload": {"organization_id": "school", "course_id": "python-intro", "lesson_id": "lists", "content": CONTENT}}]}})
        with patch("app.services.knowledge_provider.httpx.AsyncClient", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)):
            chunks = await retrieve(config, "school", "python-intro", ["lists"], [1, 0, 0])
        self.assertEqual(chunks[0]["text"], CONTENT)

    async def test_qdrant_wrong_scope_and_collection_dimensions_are_rejected(self):
        payload = {"organization_id": "another-school", "course_id": "python-intro", "lesson_id": "lists", "text": CONTENT}
        with patch("app.services.knowledge_provider.qdrant", new=AsyncMock(return_value={"result": {"points": [{"id": 1, "payload": payload}]}})):
            with self.assertRaises(ProviderError):
                await retrieve(KNOWLEDGE, "school", "python-intro", ["lists"], [1, 0, 0])
        payload["organization_id"] = "school"
        payload["embedding_model"] = "wrong-model"
        with patch("app.services.knowledge_provider.qdrant", new=AsyncMock(return_value={"result": {"points": [{"id": 1, "payload": payload}]}})):
            with self.assertRaises(ProviderError):
                await retrieve(KNOWLEDGE, "school", "python-intro", ["lists"], [1, 0, 0])
        for vector in ({"size": 2, "distance": "Cosine"}, {"size": 3, "distance": "Dot"}, {"named": {"size": 3, "distance": "Cosine"}}):
            with patch("app.services.knowledge_provider.qdrant", new=AsyncMock(return_value={"result": {"config": {"params": {"vectors": vector}}}})):
                with self.assertRaises(ProviderError):
                    await check_collection(KNOWLEDGE)


class PdfAndConfigTests(unittest.TestCase):
    def test_text_pdf_keeps_page_and_quote_and_scanned_encrypted_malformed_are_rejected(self):
        chunks = extract(pdf())
        self.assertEqual(chunks[0]["page"], 1)
        self.assertIn(RESULT["questions"][0]["source_quote"], chunks[0]["text"])
        for content in (pdf(""), pdf(encrypted=True), b"not a PDF", b"%PDF-1.7 malformed", b"%PDF-" + b"x" * (2 * 1024 * 1024)):
            with self.subTest(length=len(content)), self.assertRaises(Exception):
                extract(content)

    def test_external_configuration_requires_model_and_secure_endpoints(self):
        with patch.dict(os.environ, {"COURSE_KNOWLEDGE_ENABLED": "true"}, clear=True):
            with self.assertRaises(RuntimeError): validate_settings()
        for override in ({"QDRANT_URL": "http://external.example"}, {"QDRANT_URL": "https://key:secret@external.example"},
                         {"QDRANT_COLLECTION": "../private"}, {"RAG_EMBEDDING_DIMENSIONS": "0"},
                         {"QDRANT_COURSE_KEY": "organization_id"}, {"EXAM_REPEAT_SIMILARITY": "nan"}):
            with patch.dict(os.environ, override, clear=True), self.subTest(override=override):
                with self.assertRaises(ValueError): settings()

    def test_repeat_checks_reject_paraphrases_semantic_matches_and_punctuation_changes(self):
        history = [{"text": "Explain how a Python list works.", "vector": [1, 0, 0]}]
        self.assertTrue(repeats("EXPLAIN how a Python list works!", [0, 1, 0], history, 0.92))
        self.assertTrue(repeats("Describe mutable ordered collections.", [1, 0, 0], history, 0.92))
        self.assertFalse(repeats("Design an index bounds validation function.", [0, 1, 0], history, 0.92))


class KnowledgeApiTests(ServiceCase):
    def setUp(self):
        self.candidate = "knowledge-" + uuid.uuid4().hex
        patches = {
            "app.api.knowledge_api.settings": {"return_value": KNOWLEDGE},
            "app.api.knowledge_api.exam_settings": {"return_value": CONFIG},
            "app.api.knowledge_api.allowed": {"return_value": True},
            "app.api.knowledge_api.check_collection": {"new": AsyncMock(return_value={"connected": True})},
            "app.api.knowledge_api.retrieve": {"new": AsyncMock(return_value=[CHUNK])},
            "app.api.knowledge_api.embed": {"new": AsyncMock(side_effect=self.embeddings)},
            "app.services.exam_generation.complete_json": {"new": AsyncMock(return_value=json.dumps(RESULT))},
        }
        self.mocks = {}
        for name, options in patches.items():
            context = patch(name, **options); self.mocks[name] = context.start(); self.addCleanup(context.stop)
        self.save_scope()

    async def embeddings(self, config, texts):
        return [[0, 0, 1] if "bounds" in text else [0, 1, 0] for text in texts]

    def save_scope(self, headers=None):
        response = self.client.put(f"/knowledge/learners/{self.candidate}/progress", headers=headers or self.admin, json=SCOPE)
        self.assertEqual(response.status_code, 200, response.text)

    def generate(self, **overrides):
        body = {"candidate_id": self.candidate, "course_ids": ["python-intro"], "question_count": 1, **overrides}
        return self.client.post("/knowledge/generate-exam", headers=self.admin, json=body)

    def test_grounded_exam_persists_private_answers_source_and_history(self):
        response = self.generate()
        self.assertEqual(response.status_code, 200, response.text)
        body = response.json()
        self.assertNotIn("correct_option_index", json.dumps(body["exam"]))
        saved = self.client.get('/knowledge/exams/' + body["exam"]["exam_id"], headers=self.admin)
        self.assertEqual(saved.json()["assignment"], body)
        self.assertEqual(saved.json()["sources"][0]["lesson_id"], "lists")
        self.assertEqual(self.client.get('/knowledge/exams/' + body["exam"]["exam_id"], headers=self.other_admin).status_code, 404)
        listing = self.client.get('/knowledge/exams', headers=self.admin, params={"candidate_id": self.candidate}).json()
        self.assertEqual(len(listing["items"]), 1)
        self.assertNotIn("answer_key", json.dumps(listing))
        with SessionLocal() as db:
            row = db.get(StoredCourseExam, body["exam"]["exam_id"])
            self.assertNotIn(RESULT["questions"][0]["question"], row.payload_encrypted)
            self.assertEqual(db.query(LearnerQuestionHistory).filter_by(candidate_id=self.candidate).count(), 1)

    def test_generation_freezes_trusted_module_mapping_and_marks_ambiguous_quotes(self):
        catalog = {"expected_version": 0, "course_title": "Python", "modules": [
            {"module_id": "python-basics", "title": "Basics", "lessons": [{"lesson_id": "lists", "title": "Lists"}]}]}
        path = "/knowledge/courses/python-intro/curriculum"
        existing = self.client.get(path, headers=self.admin)
        if existing.status_code == 200:
            catalog["expected_version"] = existing.json()["version"]
        created = self.client.put(path, headers=self.admin, json=catalog)
        self.assertEqual(created.status_code, 200, created.text)
        response = self.generate()
        self.assertEqual(response.status_code, 200, response.text)
        saved = self.client.get("/knowledge/exams/" + response.json()["exam"]["exam_id"], headers=self.admin).json()
        self.assertEqual(saved["learning_snapshot"]["questions"][0]["module_id"], "python-basics")
        self.assertEqual(saved["learning_snapshot"]["courses"][0]["version"], created.json()["version"])
        # The same quote in different lessons is insufficient evidence for assigning a module.
        self.mocks["app.api.knowledge_api.retrieve"].return_value = [CHUNK, {**CHUNK, "lesson_id": "another-lesson"}]
        fresh = copy.deepcopy(RESULT)
        fresh["questions"][0]["question"] = "Design a bounds check for an index before accessing a list element."
        self.mocks["app.services.exam_generation.complete_json"].return_value = json.dumps(fresh)
        second = self.generate()
        self.assertEqual(second.status_code, 200, second.text)
        ambiguous = self.client.get("/knowledge/exams/" + second.json()["exam"]["exam_id"], headers=self.admin).json()
        self.assertEqual(ambiguous["learning_snapshot"]["questions"][0]["mapping_status"], "ambiguous_source")
        self.assertIsNone(ambiguous["learning_snapshot"]["questions"][0]["module_id"])

    def test_retake_rejects_repeats_then_accepts_fresh_question_without_resetting_history(self):
        self.assertEqual(self.generate().status_code, 200)
        repeated = self.generate()
        self.assertEqual(repeated.status_code, 409, repeated.text)
        fresh = copy.deepcopy(RESULT)
        fresh["questions"][0]["question"] = "Design a bounds check for an index before accessing a list element."
        self.mocks["app.services.exam_generation.complete_json"].return_value = json.dumps(fresh)
        self.assertEqual(self.generate().status_code, 200)
        scope = self.client.get(f'/knowledge/learners/{self.candidate}/progress', headers=self.admin).json()
        self.assertEqual(scope["reserved_questions"], 2)

    def test_scope_and_authorization_cannot_be_supplied_by_learner(self):
        self.assertEqual(self.generate(course_ids=["untaught"]).status_code, 403)
        self.assertEqual(self.generate(completed_courses=[{"content": CONTENT}]).status_code, 422)
        self.assertEqual(self.generate(candidate_id="not-enrolled").status_code, 403)
        self.mocks["app.api.knowledge_api.retrieve"].assert_not_called()
        session = self.create()
        for headers in ({}, self.token(session), {"X-API-Key": "wrong"}):
            self.assertEqual(self.client.get('/knowledge/status', headers=headers).status_code, 401)
            self.assertEqual(self.client.put(f'/knowledge/learners/{self.candidate}/progress', headers=headers, json=SCOPE).status_code, 401)
            self.assertEqual(self.client.post('/knowledge/generate-exam', headers=headers, json={"candidate_id": self.candidate, "course_ids": ["python-intro"]}).status_code, 401)
        other = self.client.get(f'/knowledge/learners/{self.candidate}/progress', headers=self.other_admin).json()
        self.assertEqual(other["courses"], [])

    def test_model_change_empty_retrieval_provider_failure_and_revocation_fail_closed(self):
        self.assertEqual(self.generate().status_code, 200)
        with patch('app.api.knowledge_api.settings', return_value=replace(KNOWLEDGE, embedding_model="different-model")):
            self.assertEqual(self.generate().status_code, 409)
        self.mocks['app.api.knowledge_api.retrieve'].return_value = []
        self.assertEqual(self.generate().status_code, 422)
        self.mocks['app.api.knowledge_api.retrieve'].side_effect = ProviderError("test_remote_offline", True)
        self.assertEqual(self.generate().status_code, 503)
        self.client.put(f'/knowledge/learners/{self.candidate}/progress', headers=self.admin, json={"courses": []})
        self.assertEqual(self.generate().status_code, 403)

    def test_database_lease_rejects_overlap_and_recovers_after_expiry(self):
        with SessionLocal() as first, SessionLocal() as second:
            token = lease(first, "default", self.candidate)
            with self.assertRaises(Exception) as raised:
                lease(second, "default", self.candidate)
            self.assertEqual(raised.exception.status_code, 409)
            self.assertEqual(self.generate().status_code, 409)
            self.assertEqual(self.client.put(f'/knowledge/learners/{self.candidate}/progress', headers=self.admin, json=SCOPE).status_code, 409)
            first.query(ExamGenerationLease).filter_by(organization_id="default", candidate_id=self.candidate).update({"expires_at": datetime.utcnow() - timedelta(seconds=1)})
            first.commit()
            replacement = lease(second, "default", self.candidate)
            release(first, "default", self.candidate, token)
            self.assertEqual(second.get(ExamGenerationLease, ("default", self.candidate)).token, replacement)
            release(second, "default", self.candidate, replacement)
        self.assertEqual(self.generate().status_code, 200)

    def test_expired_generation_cannot_publish_and_other_candidates_have_independent_history(self):
        from app.services.exam_generation import generate_exam

        async def expired(*args, **kwargs):
            result = await generate_exam(*args, **kwargs)
            with SessionLocal() as db:
                db.query(ExamGenerationLease).filter_by(organization_id="default", candidate_id=self.candidate).update(
                    {"expires_at": datetime.utcnow() - timedelta(seconds=1)})
                db.commit()
            return result

        with patch('app.api.knowledge_api.generate_exam', new=AsyncMock(side_effect=expired)):
            self.assertEqual(self.generate().status_code, 409)
        with SessionLocal() as db:
            self.assertEqual(db.query(StoredCourseExam).filter_by(candidate_id=self.candidate).count(), 0)
            self.assertEqual(db.query(LearnerQuestionHistory).filter_by(candidate_id=self.candidate).count(), 0)
        self.assertEqual(self.generate().status_code, 200)
        self.candidate = 'another-' + uuid.uuid4().hex
        self.save_scope()
        self.assertEqual(self.generate().status_code, 200)

    def test_pdf_ingestion_uses_real_extraction_and_idempotent_tenant_scoped_points(self):
        remote = AsyncMock(return_value={"result": {"status": "completed"}})
        with patch('app.api.knowledge_api.qdrant', new=remote):
            for _ in range(2):
                response = self.client.post('/knowledge/pdf', headers=self.admin,
                    data={"course_id": "python-intro", "lesson_id": "lists", "title": "Python lists"}, files={"file": ("course.pdf", pdf(), "application/pdf")})
                self.assertEqual(response.status_code, 201, response.text)
        points = [call.args[3]["points"] for call in remote.call_args_list]
        self.assertEqual(points[0], points[1])
        self.assertEqual(points[0][0]["payload"]["organization_id"], "default")
        self.assertIn(CONTENT, points[0][0]["payload"]["text"])
        with patch('app.api.knowledge_api.settings', return_value=replace(KNOWLEDGE, pdf_upload_enabled=False)):
            response = self.client.post('/knowledge/pdf', headers=self.admin,
                data={"course_id": "python-intro", "lesson_id": "lists", "title": "Python lists"}, files={"file": ("course.pdf", pdf())})
            self.assertEqual(response.status_code, 403)
