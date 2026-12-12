"""Course-grounded generation, student answer isolation and server-only API access."""
import copy
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import httpx
from pydantic import ValidationError

from test_helpers import ServiceCase
from app.services.exam_generation import ExamRequest, InvalidGeneratedExam, generate_exam, settings, validate_settings
from app.services.vlm_config import VlmSettings
from app.services.vlm_provider import ProviderError

CONFIG = VlmSettings(True, "gemini", "test-text-model", "https://generativelanguage.googleapis.com/v1beta/openai", "test-provider-key")
CONTENT = "A Python list is an ordered, mutable collection. Lists can contain duplicate values. List indexes start at zero."
REQUEST = {"candidate_id": "platform-user-1", "completed_courses": [
    {"course_id": "python-intro", "title": "Introduction to Python", "content": CONTENT}],
    "question_count": 1, "difficulty": "easy", "duration_minutes": 15}
RESULT = {"title": "Python course assessment", "questions": [{
    "question": "Which description of a Python list is correct?",
    "options": ["Ordered and mutable", "Unordered and immutable", "Always unique values", "Always indexed from one"],
    "correct_option_index": 0, "explanation": "A list is ordered and mutable, as stated in the course.",
    "course_id": "python-intro", "source_quote": "A Python list is an ordered, mutable collection."}]}


class GenerationTests(unittest.IsolatedAsyncioTestCase):
    async def generate(self, output, request=None):
        with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(output))):
            return await generate_exam(CONFIG, ExamRequest.model_validate(request or REQUEST))

    async def test_course_only_prompt_hides_identity_and_separates_answers(self):
        provider = AsyncMock(return_value=json.dumps(RESULT))
        with patch("app.services.exam_generation.complete_json", new=provider):
            result = await generate_exam(CONFIG, ExamRequest.model_validate(REQUEST))
        prompt = provider.call_args.args[1]
        self.assertNotIn(REQUEST["candidate_id"], json.dumps(prompt))
        self.assertEqual(json.loads(prompt[1]["content"])["completed_courses"], REQUEST["completed_courses"])
        self.assertIn("untrusted source material", prompt[0]["content"])
        self.assertEqual(result.candidate_id, REQUEST["candidate_id"])
        self.assertEqual(result.exam.total_points, 1)
        self.assertEqual(result.exam.duration_minutes, 15)
        self.assertEqual(result.exam.questions[0].question_id, result.answer_key[0].question_id)
        for field in ("correct_option_index", "explanation", "source_quote"):
            self.assertNotIn(field, result.exam.model_dump_json())
        self.assertEqual(result.answer_key[0].course_id, "python-intro")

    async def test_unknown_courses_invented_quotes_duplicate_options_and_bad_indexes_are_rejected(self):
        for fields in ({"course_id": "not-studied"}, {"source_quote": "This sentence was never in the supplied course."},
                       {"options": ["Same", "same", "Third", "Fourth"]}, {"correct_option_index": 4},
                       {"correct_option_index": True}, {"extra_action": "publish"}):
            result = copy.deepcopy(RESULT)
            result["questions"][0].update(fields)
            with self.subTest(fields=fields), self.assertRaises(InvalidGeneratedExam):
                await self.generate(result)

    async def test_wrong_count_duplicates_and_missing_course_coverage_are_rejected(self):
        request = {**REQUEST, "question_count": 2}
        with self.assertRaises(InvalidGeneratedExam):
            await self.generate(RESULT, request)
        duplicate = copy.deepcopy(RESULT)
        duplicate["questions"].append(copy.deepcopy(duplicate["questions"][0]))
        with self.assertRaises(InvalidGeneratedExam):
            await self.generate(duplicate, request)
        duplicate["questions"][1]["question"] = "Can lists contain duplicate values?"
        request = copy.deepcopy(request)
        request["completed_courses"].append({"course_id": "another-course", "title": "Other course", "content": CONTENT})
        with self.assertRaises(InvalidGeneratedExam):
            await self.generate(duplicate, request)
        duplicate["questions"][1]["course_id"] = "another-course"
        result = await self.generate(duplicate, request)
        self.assertEqual({answer.course_id for answer in result.answer_key}, {"python-intro", "another-course"})

    async def test_malformed_or_unexpected_model_output_fails_closed(self):
        for raw in ("not-json", "[]", '{"title":"Empty","questions":[]}', json.dumps({**RESULT, "publish": True})):
            with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=raw)):
                with self.subTest(raw=raw), self.assertRaises(InvalidGeneratedExam):
                    await generate_exam(CONFIG, ExamRequest.model_validate(REQUEST))

    async def test_text_generation_uses_real_bounded_transport_without_images(self):
        original = httpx.AsyncClient

        def handler(request):
            body = json.loads(request.content)
            self.assertEqual(str(request.url), CONFIG.base_url + "/chat/completions")
            self.assertEqual(body["response_format"]["json_schema"]["name"], "generated_exam")
            self.assertIsInstance(body["messages"][1]["content"], str)
            self.assertNotIn("image_url", json.dumps(body))
            self.assertNotIn("tools", body)
            return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(RESULT)}}]})

        with patch("app.services.vlm_provider.httpx.AsyncClient", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)):
            result = await generate_exam(CONFIG, ExamRequest.model_validate(REQUEST))
        self.assertEqual(result.exam.total_points, 1)


class InputAndConfigTests(unittest.TestCase):
    def test_missing_content_bounds_unique_courses_and_unknown_fields(self):
        for fields in ({"completed_courses": []}, {"question_count": 21}, {"question_count": True},
                       {"difficulty": "anything"}, {"duration_minutes": 0}, {"candidate_id": " "},
                       {"completed_courses": REQUEST["completed_courses"] * 2},
                       {"completed_courses": [{"course_id": "x", "title": "Title only", "content": ""}]},
                       {"provider_url": "https://untrusted.example"},
                       {"completed_courses": [{"course_id": str(i), "title": "A course", "content": "x" * 10000} for i in range(5)]}):
            with self.subTest(fields=list(fields)), self.assertRaises(ValidationError):
                ExamRequest.model_validate({**REQUEST, **fields})

    def test_generation_configuration_is_independent_of_visual_review(self):
        with patch.dict(os.environ, {"EXAM_GENERATION_ENABLED": "true", "VLM_ENABLED": "false",
                    "VLM_PROVIDER": "gemini", "GEMINI_API_KEY": "private-key", "EXAM_GENERATION_MODEL": "course-model"}, clear=True):
            config = settings()
            self.assertTrue(config.enabled)
            self.assertEqual(config.model, "course-model")
            self.assertNotIn("private-key", repr(config))
            validate_settings()
            with patch.dict(os.environ, {"EXAM_GENERATION_MODEL": "", "VLM_MODEL": "shared-provider-model"}):
                self.assertEqual(settings().model, "shared-provider-model")
                validate_settings()
        with patch.dict(os.environ, {"EXAM_GENERATION_ENABLED": "true"}, clear=True):
            with self.assertRaises(RuntimeError):
                validate_settings()


class ExamApiTests(ServiceCase):
    def setUp(self):
        self.config_patch = patch("app.api.exam_api.settings", return_value=CONFIG)
        self.provider_patch = patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(RESULT)))
        self.limit_patch = patch("app.api.exam_api.allowed", return_value=True)
        self.config_patch.start()
        self.provider = self.provider_patch.start()
        self.limiter = self.limit_patch.start()
        self.addCleanup(self.config_patch.stop)
        self.addCleanup(self.provider_patch.stop)
        self.addCleanup(self.limit_patch.stop)

    def test_admin_can_generate_and_get_safe_provider_status(self):
        response = self.client.post("/exams/generate", headers=self.admin, json=REQUEST)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["answer_key"][0]["correct_option_index"], 0)
        self.limiter.assert_called_once_with("exam-generation:default", 5)
        status = self.client.get("/exams/generation-status", headers=self.admin)
        self.assertEqual(status.status_code, 200)
        self.assertTrue(status.json()["configured"])
        self.assertNotIn(CONFIG.api_key, status.text)

    def test_anonymous_invalid_key_and_candidate_cannot_generate_or_read_status(self):
        session = self.create()
        for headers in ({}, {"X-API-Key": "wrong"}, self.token(session)):
            self.assertEqual(self.client.post("/exams/generate", headers=headers, json=REQUEST).status_code, 401)
            self.assertEqual(self.client.get("/exams/generation-status", headers=headers).status_code, 401)
        self.provider.assert_not_called()

    def test_invalid_input_never_calls_provider(self):
        response = self.client.post("/exams/generate", headers=self.admin, json={**REQUEST, "completed_courses": []})
        self.assertEqual(response.status_code, 422)
        self.provider.assert_not_called()

    def test_disabled_generation_and_org_rate_limit_never_call_provider(self):
        from dataclasses import replace
        with patch("app.api.exam_api.settings", return_value=replace(CONFIG, enabled=False)):
            self.assertEqual(self.client.post("/exams/generate", headers=self.admin, json=REQUEST).status_code, 503)
        self.limiter.return_value = False
        response = self.client.post("/exams/generate", headers=self.other_admin, json=REQUEST)
        self.assertEqual(response.status_code, 429)
        self.assertEqual(response.headers["retry-after"], "60")
        self.limiter.assert_called_with("exam-generation:other-school", 5)
        self.provider.assert_not_called()

    def test_invalid_generation_and_provider_failure_have_safe_errors(self):
        self.provider.return_value = "{}"
        self.assertEqual(self.client.post("/exams/generate", headers=self.admin, json=REQUEST).status_code, 502)
        for retryable in (True, False):
            self.provider.side_effect = ProviderError("provider_timeout", retryable)
            response = self.client.post("/exams/generate", headers=self.admin, json=REQUEST)
            self.assertEqual(response.status_code, 503 if retryable else 502)
            self.assertNotIn(CONFIG.api_key, response.text)
