"""A timed demo must save answers, scope tokens and end the linked proctoring session."""
from datetime import datetime, timedelta
import os
from unittest.mock import patch

import cv2
import numpy as np

from test_helpers import ServiceCase
from app.models.data_models import DemoAttempt, ProctorSession
from app.core.database import SessionLocal
from app.api.demo_exam_api import EXAM_ID, QUESTIONS, expire_demo_attempts


class DemoExamTests(ServiceCase):
    def setUp(self):
        self.flags = patch.dict(os.environ, {"DEMO_EXAMS_ENABLED": "true"})
        self.flags.start()
        self.addCleanup(self.flags.stop)
        self.rate = patch("app.api.demo_exam_api.allowed", return_value=True)
        self.rate.start()
        self.addCleanup(self.rate.stop)

    def start(self, mode="practice", minutes=3):
        response = self.client.post("/demo-exams", json={"duration_minutes": minutes, "monitoring_mode": mode})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()

    def headers(self, demo):
        return {"X-Session-Token": demo["session_token"]}

    def save(self, demo, answers, revision=None, action="answers"):
        method = self.client.put if action == "answers" else self.client.post
        return method(f"/demo-exams/{demo['session_id']}/{action}", headers=self.headers(demo),
            json={"answers": answers, "answer_revision": revision or demo["answer_revision"]})

    def expire(self, demo):
        with SessionLocal() as db:
            attempt = db.get(DemoAttempt, demo["session_id"])
            attempt.deadline = datetime.utcnow() - timedelta(seconds=1)
            db.commit()

    def test_new_demo_has_five_public_questions_and_a_linked_scoped_session(self):
        demo = self.start("camera")
        self.assertEqual(demo["status"], "active")
        self.assertEqual(demo["monitoring_mode"], "camera")
        self.assertEqual(len(demo["exam"]["questions"]), 5)
        self.assertIsNone(demo["result"])
        self.assertNotIn("correct_option_index", str(demo["exam"]))
        self.assertNotIn("correct_answers", str(demo["exam"]))
        with SessionLocal() as db:
            session = db.get(ProctorSession, demo["session_id"])
            self.assertEqual(session.external_exam_id, EXAM_ID)
            self.assertEqual(session.organization_id, "demo-sandbox")
            self.assertNotEqual(session.session_token, demo["session_token"])
            attempt = db.get(DemoAttempt, session.id)
            self.assertEqual((attempt.deadline - session.started_at).total_seconds(), 180)

    def test_reload_preserves_deadline_and_encrypted_answers(self):
        demo = self.start()
        response = self.save(demo, {"q1": 0, "q2": 2})
        self.assertEqual(response.status_code, 200, response.text)
        resumed = self.client.get(f"/demo-exams/{demo['session_id']}", headers=self.headers(demo)).json()
        self.assertEqual(resumed["deadline"], demo["deadline"])
        self.assertEqual(resumed["answers"], {"q1": 0, "q2": 2})
        self.assertGreater(resumed["answer_revision"], demo["answer_revision"])
        self.assertIsNone(resumed["result"])
        with SessionLocal() as db:
            self.assertNotIn('"q1"', db.get(DemoAttempt, demo["session_id"]).answers_encrypted)

    def test_submit_marks_and_closes_proctoring_and_cannot_be_changed(self):
        demo = self.start()
        answers = {f"q{i}": row[2] for i, row in enumerate(QUESTIONS, 1)}
        response = self.save(demo, answers, action="submit")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "submitted")
        self.assertEqual(result["result"]["score"], 5)
        self.assertEqual(result["proctoring_status"], "completed")
        again = self.save(demo, {}, action="submit").json()
        self.assertEqual(again["answers"], answers)
        self.assertEqual(again["answer_revision"], result["answer_revision"])
        with SessionLocal() as db:
            self.assertIsNotNone(db.get(ProctorSession, demo["session_id"]).ended_at)
        self.assertEqual(self.client.post(f"/sessions/{demo['session_id']}/frame-challenge", headers=self.headers(demo)).status_code, 409)

    def test_expiry_uses_previously_saved_answers_and_rejects_late_changes(self):
        demo = self.start()
        saved = self.save(demo, {"q1": 0}).json()
        self.expire(demo)
        response = self.save(demo, {"q1": 1, "q2": 2}, saved["answer_revision"], "submit")
        self.assertEqual(response.status_code, 200, response.text)
        result = response.json()
        self.assertEqual(result["status"], "timed_out")
        self.assertEqual(result["answers"], {"q1": 0})
        self.assertEqual(result["result"]["score"], 1)
        self.assertEqual(result["proctoring_status"], "completed")

    def test_watchdog_closes_demo_even_if_browser_is_gone(self):
        demo = self.start()
        self.expire(demo)
        with SessionLocal() as db:
            expire_demo_attempts(db)
        with SessionLocal() as db:
            self.assertEqual(db.get(DemoAttempt, demo["session_id"]).status, "timed_out")
            self.assertEqual(db.get(ProctorSession, demo["session_id"]).status, "completed")

    def test_late_camera_challenge_is_rejected_before_watchdog_runs(self):
        demo = self.start("camera")
        self.expire(demo)
        response = self.client.post(f"/sessions/{demo['session_id']}/frame-challenge", headers=self.headers(demo))
        self.assertEqual(response.status_code, 409)

    def test_tokens_are_scoped_and_never_grant_admin_access(self):
        first, second = self.start(), self.start()
        path = f"/demo-exams/{first['session_id']}"
        self.assertEqual(self.client.get(path).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.headers(second)).status_code, 401)
        self.assertEqual(self.client.get("/sessions", headers=self.headers(first)).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.admin).status_code, 401)

    def test_bad_answers_and_stale_revisions_do_not_overwrite_work(self):
        demo = self.start()
        for answers in ({"q99": 0}, {"q1": 4}, {"q1": True}, {"q1": "1"}):
            self.assertEqual(self.save(demo, answers).status_code, 422)
        self.assertEqual(self.save(demo, {"q1": 0}).status_code, 200)
        self.assertEqual(self.save(demo, {"q1": 1}).status_code, 409)

    def test_demo_endpoints_are_disabled_in_production_and_without_opt_in(self):
        with patch("app.api.demo_exam_api.production", return_value=True):
            self.assertEqual(self.client.post("/demo-exams", json={}).status_code, 404)
        with patch.dict(os.environ, {"DEMO_EXAMS_ENABLED": "false"}):
            self.assertEqual(self.client.post("/demo-exams", json={}).status_code, 404)

    def test_camera_frame_runs_real_local_analysis_without_hosted_review(self):
        demo = self.start("camera")
        headers = self.headers(demo)
        path = f"/sessions/{demo['session_id']}"
        challenge = self.client.post(path + "/frame-challenge", headers=headers).json()["challenge"]
        _, image = cv2.imencode(".jpg", np.zeros((480, 640, 3), dtype=np.uint8))
        with patch("app.services.vlm_jobs.capture_for_review") as hosted:
            response = self.client.post(path + "/analyze-frame", headers={**headers, "X-Frame-Challenge": challenge},
                files={"frame": ("synthetic-dark.jpg", image.tobytes(), "image/jpeg")})
            self.assertEqual(response.status_code, 200, response.text)
            hosted.assert_not_called()
        self.assertTrue(response.json()["camera_obstructed"])
        self.assertEqual(response.json()["vlm_status"], "disabled")
        detail = self.client.get(f"/demo-exams/{demo['session_id']}", headers=headers).json()
        self.assertIsNotNone(detail["last_frame_at"])
