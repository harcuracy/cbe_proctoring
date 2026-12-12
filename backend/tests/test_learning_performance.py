"""Learning results: weighted marks, scoped access, evidence and frozen course mappings."""
import asyncio
import copy
import json
import uuid
from unittest.mock import AsyncMock, patch

from test_helpers import ServiceCase
from test_exam_generation import CONFIG, CONTENT, REQUEST, RESULT
from test_exam_formats import FORMATS, request_for
from app.api.attempt_api import now
from app.services.curriculum import snapshot
from app.models.data_models import AttemptAcademicGrade, CourseCurriculum, CourseExamAttempt, ProctorSession, StoredCourseExam
from app.core.database import SessionLocal
from app.services.exam_generation import ExamRequest, generate_exam
from app.api.knowledge_api import opened, sealed


class LearningPerformanceTests(ServiceCase):
    def setUp(self):
        self.course = "course-" + uuid.uuid4().hex
        self.catalog_path = f"/knowledge/courses/{self.course}/curriculum"
        self.catalog = {"expected_version": 0, "course_title": "Python", "modules": [
            {"module_id": "basics", "title": "Python basics", "lessons": [
                {"lesson_id": "lists", "title": "Lists", "learning_url": "https://learn.example/python/lists"}]},
            {"module_id": "advanced", "title": "Advanced Python", "lessons": [
                {"lesson_id": "loops", "title": "Loops"}]},
            {"module_id": "unseen", "title": "Files", "lessons": [{"lesson_id": "files", "title": "Files"}]}]}
        self.assertEqual(self.client.put(self.catalog_path, headers=self.admin, json=self.catalog).status_code, 200)

    def attempt(self, kind="objective", weights=(1,), lessons=None, learning=True):
        raw = copy.deepcopy(FORMATS[kind])
        raw["questions"][0]["course_id"] = self.course
        request = request_for(kind, uuid.uuid4().hex)
        request["completed_courses"][0]["course_id"] = self.course
        with patch("app.services.exam_generation.complete_json", new=AsyncMock(return_value=json.dumps(raw))):
            assignment = asyncio.run(generate_exam(CONFIG, ExamRequest.model_validate(request))).model_dump()
        exam, key = assignment["exam"], assignment["answer_key"][0]
        template = exam["questions"][0]
        exam["questions"], assignment["answer_key"] = [], []
        for i, weight in enumerate(weights):
            qid = f"q{i}"
            exam["questions"].append({**copy.deepcopy(template), "question_id": qid,
                "question": f"{template['question']} (item {i})", "points": weight})
            assignment["answer_key"].append({**copy.deepcopy(key), "question_id": qid})
        exam["total_points"] = sum(weights)
        with SessionLocal() as db:
            sources = [{"question_id": f"q{i}", "course_id": self.course, "lesson_id": lesson}
                       for i, lesson in enumerate(lessons or ["lists"] * len(weights))]
            payload = {"assignment": assignment, "sources": sources}
            if learning:
                payload["learning_snapshot"] = snapshot(db, "default", {self.course}, sources)
            db.add(StoredCourseExam(exam_id=exam["exam_id"], organization_id="default", candidate_id=exam["candidate_id"],
                                   payload_encrypted=sealed(payload)))
            db.commit()
        issued = self.client.post("/exam-attempts", headers=self.admin, json={"exam_id": exam["exam_id"],
            "candidate_name": "Learner", "privacy_notice_version": "v1", "lawful_basis_reference": "test-record", "policy": {}})
        self.assertEqual(issued.status_code, 201, issued.text)
        self.issued = issued.json()
        self.path = f"/exam-attempts/{self.issued['attempt_id']}"
        return assignment

    def close(self, answers, status="submitted", points=0):
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued["attempt_id"])
            attempt.answers_encrypted, attempt.status = sealed(answers), status
            attempt.violation_score = points
            attempt.ended_reason = "candidate_submitted" if status == "submitted" else status
            db.get(ProctorSession, attempt.session_id).status = "completed"
            db.commit()

    def performance(self):
        response = self.client.get(self.path + "/performance", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_weighted_module_scores_links_recommendations_and_unassessed(self):
        self.attempt(weights=(1, 3, 6, 1, 1, 1), lessons=["lists"] * 3 + ["loops"] * 3)
        self.close({"q0": 1, "q1": 0, "q2": 2, "q3": 0, "q4": 0, "q5": 0}, points=1000)
        report = self.performance()
        self.assertEqual(report["overall"]["earned_points"], 6)
        self.assertEqual(report["overall"]["possible_points"], 13)
        self.assertEqual(report["overall"]["score_percent"], 46.15)
        self.assertEqual([row["status"] for row in report["modules"]], ["review_recommended", "on_track", "not_assessed"])
        recommendation = report["recommendations"][0]
        self.assertEqual(recommendation["module_id"], "basics")
        self.assertEqual(recommendation["score_percent"], 30)
        self.assertEqual(recommendation["lessons"][0]["learning_url"], "https://learn.example/python/lists")
        self.assertEqual(report["result_status"], "complete")
        self.assertEqual(report["unmapped"]["question_count"], 0)
        for private in ("correct_option_index", "source_quote", "reference_solution", "accepted_answers", "answer_key", "violation_score"):
            self.assertNotIn(private, json.dumps(report))

    def test_candidate_submit_makes_the_saved_answer_report_available(self):
        self.attempt()
        with SessionLocal() as db:
            session = db.get(ProctorSession, self.issued["session_id"])
            session.last_frame_at, session.face_count = now(), 1
            db.commit()
        headers = {"X-Session-Token": self.issued["session_token"]}
        client_id = str(uuid.uuid4())
        monitor = dict(client_id=client_id, desktop=True, camera=True, microphone=True,
                       fullscreen=True, visible=True, voice_monitor_ready=True)
        started = self.client.post(self.path + "/start", headers=headers, json=monitor)
        self.assertEqual(started.status_code, 200, started.text)
        submitted = self.client.post(self.path + "/submit", headers=headers,
            json={"client_id": client_id, "answer_revision": 1, "answers": {"q0": 0}})
        self.assertEqual(submitted.status_code, 200, submitted.text)
        self.assertEqual(self.performance()["overall"]["score_percent"], 100)

    def test_reports_and_grade_writes_require_platform_key_and_tenant_ownership(self):
        self.attempt()
        self.close({"q0": 0})
        for headers, expected in (({}, 401), ({"X-Session-Token": self.issued["session_token"]}, 401), (self.other_admin, 404)):
            self.assertEqual(self.client.get(self.path + "/performance", headers=headers).status_code, expected)
            self.assertEqual(self.client.put(self.path + "/grades", headers=headers,
                                            json={"expected_revision": 0, "grades": []}).status_code, expected)

    def test_active_attempts_have_no_report_or_grading_and_archived_results_still_work(self):
        self.attempt()
        self.assertEqual(self.client.get(self.path + "/performance", headers=self.admin).status_code, 409)
        self.assertEqual(self.client.put(self.path + "/grades", headers=self.admin,
            json={"expected_revision": 0, "grades": []}).status_code, 409)
        self.close({"q0": 0})
        with SessionLocal() as db:
            db.get(CourseExamAttempt, self.issued["attempt_id"]).session_id = None
            db.commit()
        self.assertEqual(self.performance()["overall"]["score_percent"], 100)

    def test_few_questions_aborted_and_unanswered_are_not_overstated(self):
        self.attempt()
        self.close({})
        report = self.performance()
        self.assertEqual(report["overall"]["score_percent"], 0)
        self.assertEqual(report["questions"][0]["outcome"], "unanswered")
        self.assertEqual(report["modules"][0]["status"], "limited_evidence")
        self.assertEqual(report["recommendations"], [])
        self.close({}, "policy_stopped")
        aborted = self.performance()
        self.assertEqual(aborted["result_status"], "not_completed")
        self.assertIsNone(aborted["overall"]["score_percent"])
        self.assertEqual(aborted["modules"][0]["status"], "incomplete_attempt")
        self.close({"q0": 0}, "timed_out")
        self.assertEqual(self.performance()["result_status"], "complete")

    def test_catalog_edits_do_not_relabel_issued_exams_and_legacy_is_unmapped(self):
        self.attempt()
        self.close({"q0": 0})
        edited = copy.deepcopy(self.catalog)
        edited["expected_version"] = 1
        edited["modules"][0]["module_id"] = "replacement"
        self.assertEqual(self.client.put(self.catalog_path, headers=self.admin, json=edited).status_code, 200)
        report = self.performance()
        self.assertEqual(report["modules"][0]["module_id"], "basics")
        self.assertEqual(report["modules"][0]["curriculum_version"], 1)
        self.attempt(learning=False)
        self.close({"q0": 0})
        legacy = self.performance()
        self.assertEqual(legacy["modules"], [])
        self.assertEqual(legacy["unmapped"]["question_count"], 1)

    def test_gap_marking_normalizes_case_unicode_and_trim_but_does_not_fuzzy_match(self):
        self.attempt(kind="fill_in_gap", weights=(2, 2, 2))
        self.close({"q0": "  MUTABLE  ", "q1": "ｍｕｔａｂｌｅ", "q2": "mutability"})
        report = self.performance()
        self.assertEqual(report["overall"]["earned_points"], 4)
        self.assertEqual([row["outcome"] for row in report["questions"]], ["correct", "correct", "incorrect"])

    def test_written_and_coding_marks_pending_review_partial_credit_and_stale_writes(self):
        for kind in ("theory", "coding_lab"):
            with self.subTest(kind=kind):
                self.attempt(kind=kind, weights=(10, 10, 10))
                self.close({"q0": "A submitted answer", "q1": "Another submitted answer"})
                before = self.performance()
                self.assertEqual(before["result_status"], "pending_grading")
                self.assertIsNone(before["overall"]["score_percent"])
                self.assertEqual(before["overall"]["graded_count"], 1)  # unanswered q2 = 0
                grades = {"expected_revision": 0, "grades": [
                    {"question_id": "q0", "earned_points": 7.5, "feedback": "Explain the reasoning more clearly."},
                    {"question_id": "q1", "earned_points": 5}]}
                response = self.client.put(self.path + "/grades", headers=self.admin, json=grades)
                self.assertEqual(response.status_code, 200, response.text)
                result = response.json()
                self.assertEqual(result["overall"]["score_percent"], 41.67)
                self.assertEqual(result["grade_revision"], 1)
                self.assertEqual(result["result_status"], "complete")
                self.assertEqual(result["questions"][0]["grading_status"], "reviewed")
                self.assertEqual(self.client.put(self.path + "/grades", headers=self.admin, json=grades).status_code, 409)
                with SessionLocal() as db:
                    row = db.get(AttemptAcademicGrade, self.issued["attempt_id"])
                    self.assertNotIn("Explain the reasoning", row.payload_encrypted)
                withdrawn = self.client.put(self.path + "/grades", headers=self.admin,
                    json={"expected_revision": 1, "grades": []}).json()
                self.assertEqual(withdrawn["grade_revision"], 2)
                self.assertEqual(withdrawn["result_status"], "pending_grading")

    def test_invalid_grades_cannot_change_objective_marks_or_exceed_possible(self):
        for kind in ("objective", "theory"):
            self.attempt(kind=kind, weights=(2, 2))
            self.close({"q0": 0 if kind == "objective" else "Submitted"})
            for grades in ([{"question_id": "q0", "earned_points": 3}],
                           [{"question_id": "q1", "earned_points": 1}],
                           [{"question_id": "unknown", "earned_points": 1}],
                           [{"question_id": "q0", "earned_points": -1}],
                           [{"question_id": "q0", "earned_points": 1.001}],
                           [{"question_id": "q0", "earned_points": 1}] * 2):
                response = self.client.put(self.path + "/grades", headers=self.admin,
                    json={"expected_revision": 0, "grades": grades})
                self.assertEqual(response.status_code, 422, response.text)

    def test_catalog_access_versions_validation_encryption_and_ambiguous_mapping(self):
        get = self.client.get(self.catalog_path, headers=self.admin)
        self.assertEqual(get.status_code, 200)
        self.assertEqual(get.json()["version"], 1)
        self.assertEqual(self.client.get(self.catalog_path, headers=self.other_admin).status_code, 404)
        self.assertEqual(self.client.get(self.catalog_path).status_code, 401)
        self.assertEqual(self.client.put(self.catalog_path, headers=self.admin, json=self.catalog).status_code, 409)
        for change in ("duplicate_module", "duplicate_lesson", "unsafe_url", "credential_url"):
            body = copy.deepcopy(self.catalog)
            body["expected_version"] = 1
            if change == "duplicate_module": body["modules"][1]["module_id"] = "basics"
            if change == "duplicate_lesson": body["modules"][1]["lessons"][0]["lesson_id"] = "lists"
            if change == "unsafe_url": body["modules"][0]["lessons"][0]["learning_url"] = "javascript:alert(1)"
            if change == "credential_url": body["modules"][0]["lessons"][0]["learning_url"] = "https://user:secret@learn.example/path"
            self.assertEqual(self.client.put(self.catalog_path, headers=self.admin, json=body).status_code, 422)
        with SessionLocal() as db:
            row = db.get(CourseCurriculum, ("default", self.course))
            self.assertNotIn("https://learn.example", row.payload_encrypted)
            learning = snapshot(db, "default", {self.course}, [{"course_id": self.course, "lesson_id": "lists",
                "question_id": "q0", "ambiguous_lesson_source": True}])
            self.assertIsNone(learning["questions"][0]["module_id"])
            self.assertEqual(learning["questions"][0]["mapping_status"], "ambiguous_source")
