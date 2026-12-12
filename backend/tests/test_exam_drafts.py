"""Edited and reopened drafts must preserve a consistent public/private contract."""
import asyncio
import copy
from functools import lru_cache
import json
from unittest.mock import AsyncMock, patch

from test_helpers import ServiceCase
from test_exam_formats import CONFIG, FORMATS, request_for
from app.services.exam_generation import ExamRequest, generate_exam


@lru_cache
def fixture(kind):
    async def generate():
        with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(FORMATS[kind]))):
            return (await generate_exam(CONFIG, ExamRequest.model_validate(request_for(kind)))).model_dump()
    return asyncio.run(generate())


class DraftApiTests(ServiceCase):
    def validate(self, draft, headers=None):
        return self.client.post("/exams/validate-draft", headers=headers if headers is not None else self.admin, json=draft)

    def test_edits_to_every_format_validate_without_provider_calls(self):
        for kind in FORMATS:
            draft = copy.deepcopy(fixture(kind))
            draft["exam"]["title"] = "Reviewed course exam"
            draft["exam"]["questions"][0]["points"] = 5
            draft["exam"]["total_points"] = 5
            draft["answer_key"][0]["explanation"] = "Reviewed against the original course material."
            with self.subTest(kind=kind), patch("app.services.exam_generation.complete_json") as provider:
                response = self.validate(draft)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual(response.json(), draft)
                provider.assert_not_called()

    def test_assignment_keys_types_and_marks_must_match(self):
        def missing_key(draft): draft["answer_key"].clear()
        def duplicate_key(draft): draft["answer_key"].append(copy.deepcopy(draft["answer_key"][0]))
        def wrong_learner(draft): draft["exam"].update(candidate_id="another-learner")
        def wrong_key_id(draft): draft["answer_key"][0].update(question_id="q2")
        def wrong_format(draft): draft["exam"].update(exam_type="theory")
        def wrong_marks(draft): draft["exam"].update(total_points=2)
        def negative_marks(draft): draft["exam"]["questions"][0].update(points=-1)
        def secret_in_public(draft): draft["exam"]["questions"][0].update(correct_option_index=0)
        def duplicate_question(draft):
            draft["exam"]["questions"].append(copy.deepcopy(draft["exam"]["questions"][0]))
            draft["exam"]["total_points"] = 2
        for mutate in (missing_key, duplicate_key, wrong_learner, wrong_key_id, wrong_format,
                       wrong_marks, negative_marks, secret_in_public, duplicate_question):
            draft = copy.deepcopy(fixture("objective"))
            mutate(draft)
            with self.subTest(case=mutate.__name__):
                self.assertEqual(self.validate(draft).status_code, 422)

    def test_format_specific_invalid_edits_are_rejected(self):
        cases = [
            ("objective", "question", {"options": ["a", "A", "c", "d"]}),
            ("objective", "answer", {"correct_option_index": 4}),
            ("theory", "answer", {"rubric": []}),
            ("theory", "answer", {"expected_answer": " "}),
            ("fill_in_gap", "question", {"question": "A question with no blank."}),
            ("fill_in_gap", "question", {"case_sensitive": True}),
            ("fill_in_gap", "answer", {"accepted_answers": ["mutable", "MUTABLE"]}),
            ("coding_lab", "question", {"sample_tests": []}),
            ("coding_lab", "answer", {"reference_solution": FORMATS["coding_lab"]["questions"][0]["starter_code"]}),
            ("coding_lab", "answer", {"private_tests": FORMATS["coding_lab"]["questions"][0]["sample_tests"]}),
        ]
        for kind, target, fields in cases:
            draft = copy.deepcopy(fixture(kind))
            (draft["exam"]["questions"][0] if target == "question" else draft["answer_key"][0]).update(fields)
            with self.subTest(kind=kind, fields=fields):
                self.assertEqual(self.validate(draft).status_code, 422)

    def test_candidate_and_anonymous_cannot_read_or_validate_private_drafts(self):
        session = self.create()
        draft = copy.deepcopy(fixture("coding_lab"))
        for headers in ({}, self.token(session)):
            with self.subTest(headers=list(headers)):
                self.assertEqual(self.validate(draft, headers=headers).status_code, 401)

    def test_code_and_test_whitespace_survive_draft_round_trip(self):
        draft = copy.deepcopy(fixture("coding_lab"))
        draft["exam"]["questions"][0]["starter_code"] = "# Start here\n\n"
        draft["answer_key"][0]["private_tests"][0]["input"] = "  a,b,c  \n"
        response = self.validate(draft)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json(), draft)
