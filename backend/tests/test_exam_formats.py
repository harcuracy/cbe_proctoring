"""Admin-selected formats, learner assignment, and isolation of private marking data."""
import copy
import json
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from test_helpers import ServiceCase
from test_exam_generation import CONFIG, CONTENT, REQUEST, RESULT
from app.services.exam_generation import CodeTestCase, ExamRequest, InvalidGeneratedExam, generate_exam

BASE = {"explanation": "The course describes lists as ordered, mutable collections.",
        "course_id": "python-intro", "source_quote": "A Python list is an ordered, mutable collection."}
FORMATS = {
    "objective": RESULT,
    "theory": {"title": "Python theory", "questions": [{**BASE,
        "question": "Explain what mutable means for a Python list.",
        "expected_answer": "A mutable list can be changed after creation.",
        "rubric": ["Explains that the collection can change after creation."]}]},
    "fill_in_gap": {"title": "Python terminology", "questions": [{**BASE,
        "question": "A Python list is ordered and ____.", "accepted_answers": ["mutable"]}]},
    "coding_lab": {"title": "Python lab", "questions": [{**BASE,
        "question": "Read a nonempty comma-separated line from stdin. Print the number of items to stdout.",
        "starter_code": "values = input().split(',')\n# Print the item count.\n",
        "reference_solution": "values = input().split(',')\nprint(len(values))\n",
        "sample_tests": [{"input": "a,b\n", "expected_output": "2\n"}],
        "private_tests": [{"input": "a,b,c\n", "expected_output": "3\n"}],
        "rubric": ["Counts the items in the list correctly."]}]},
}


def request_for(kind, candidate="learner-a"):
    return {**REQUEST, "candidate_id": candidate, "exam_type": kind,
            "completed_courses": [{**REQUEST["completed_courses"][0], "content": CONTENT +
                " The len function counts a list. Read comma-separated values from stdin, "
                "split them into a list and print the number of items."}]}


class FormatGenerationTests(unittest.IsolatedAsyncioTestCase):
    async def test_every_format_has_a_matching_schema_and_private_marking_data(self):
        private_fields = {"correct_option_index", "expected_answer", "accepted_answers", "rubric",
                          "reference_solution", "private_tests", "source_quote", "explanation"}
        for kind, raw in FORMATS.items():
            with self.subTest(kind=kind):
                provider = AsyncMock(return_value=json.dumps(raw))
                with patch("app.services.exam_generation.complete_json", new=provider):
                    result = await generate_exam(CONFIG, ExamRequest.model_validate(request_for(kind)))
                exam = result.exam.model_dump()
                self.assertEqual(exam["exam_type"], kind)
                self.assertEqual(exam["candidate_id"], "learner-a")
                self.assertEqual(exam["questions"][0]["question_type"], kind)
                self.assertFalse(private_fields.intersection(exam["questions"][0]))
                self.assertEqual(result.answer_key[0].question_type, kind)
                messages = provider.call_args.args[1]
                context = json.loads(messages[1]["content"])
                self.assertNotIn("candidate_id", context)
                self.assertEqual(context["exam_type"], kind)
                self.assertEqual("coding_language" in context, kind == "coding_lab")
                schema = provider.call_args.args[2]
                fields = schema["$defs"][next(name for name in schema["$defs"] if name.startswith("Generated"))]["properties"]
                self.assertEqual("options" in fields, kind == "objective")
                if kind == "coding_lab":
                    self.assertEqual(exam["questions"][0]["language"], "python")
                    self.assertTrue(exam["questions"][0]["starter_code"].endswith("\n"))
                    self.assertEqual(exam["questions"][0]["sample_tests"][0]["expected_output"], "2\n")

    async def test_each_learner_receives_a_separate_exam_identifier(self):
        with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(FORMATS["theory"]))):
            first = await generate_exam(CONFIG, ExamRequest.model_validate(request_for("theory", "learner-a")))
            second = await generate_exam(CONFIG, ExamRequest.model_validate(request_for("theory", "learner-b")))
        self.assertNotEqual(first.exam.exam_id, second.exam.exam_id)
        self.assertEqual(first.exam.candidate_id, "learner-a")
        self.assertEqual(second.exam.candidate_id, "learner-b")

    async def test_wrong_format_output_is_rejected(self):
        for kind in ("theory", "fill_in_gap", "coding_lab"):
            with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(RESULT))):
                with self.subTest(kind=kind), self.assertRaises(InvalidGeneratedExam):
                    await generate_exam(CONFIG, ExamRequest.model_validate(request_for(kind)))

    async def test_invalid_format_specific_answers_are_rejected(self):
        cases = [
            ("theory", {"rubric": []}),
            ("fill_in_gap", {"question": "There is no blank here."}),
            ("fill_in_gap", {"question": "A ____ and ____ list."}),
            ("fill_in_gap", {"question": "A _____ list."}),
            ("fill_in_gap", {"accepted_answers": ["mutable", "MUTABLE"]}),
            ("coding_lab", {"reference_solution": FORMATS["coding_lab"]["questions"][0]["starter_code"]}),
            ("coding_lab", {"private_tests": FORMATS["coding_lab"]["questions"][0]["sample_tests"]}),
            ("coding_lab", {"starter_code": "   "}),
            ("coding_lab", {"private_tests": [{"input": "a,b\n", "expected_output": "99\n"}]}),
        ]
        for kind, fields in cases:
            raw = copy.deepcopy(FORMATS[kind])
            raw["questions"][0].update(fields)
            with self.subTest(kind=kind, fields=list(fields)):
                with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(raw))):
                    with self.assertRaises(InvalidGeneratedExam):
                        await generate_exam(CONFIG, ExamRequest.model_validate(request_for(kind)))


class FormatValidationTests(unittest.TestCase):
    def test_unsupported_types_languages_and_blank_learner_are_rejected(self):
        for fields in ({"exam_type": "anything"}, {"coding_language": "shell"}, {"candidate_id": " "}):
            with self.subTest(fields=fields), self.assertRaises(ValidationError):
                ExamRequest.model_validate({**REQUEST, **fields})

    def test_test_case_whitespace_is_preserved(self):
        case = CodeTestCase(input="  two spaces\n", expected_output="two spaces  \n")
        self.assertEqual(case.input, "  two spaces\n")
        self.assertEqual(case.expected_output, "two spaces  \n")


class FormatApiTests(ServiceCase):
    def test_admin_can_select_each_format_for_a_different_learner(self):
        identifiers = set()
        for kind, raw in FORMATS.items():
            candidate = "learner-" + kind
            with self.subTest(kind=kind), patch("app.api.exam_api.settings", return_value=CONFIG), \
                    patch("app.api.exam_api.allowed", return_value=True), \
                    patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(raw))):
                response = self.client.post("/exams/generate", headers=self.admin, json=request_for(kind, candidate))
                self.assertEqual(response.status_code, 200, response.text)
                data = response.json()
                self.assertEqual(data["candidate_id"], candidate)
                self.assertEqual(data["exam"]["candidate_id"], candidate)
                self.assertEqual(data["exam"]["questions"][0]["question_type"], kind)
                identifiers.add(data["exam"]["exam_id"])
        self.assertEqual(len(identifiers), 4)

    def test_candidate_cannot_choose_an_exam_for_another_learner(self):
        session = self.create()
        response = self.client.post("/exams/generate", headers=self.token(session), json=request_for("coding_lab", "another-learner"))
        self.assertEqual(response.status_code, 401)
