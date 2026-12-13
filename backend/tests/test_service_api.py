"""Real CV and API integration walkthrough; exclusively temporary data."""
from unittest.mock import patch

import cv2
import numpy as np

from test_helpers import ServiceCase


class ApiWalkthroughTests(ServiceCase):
    def test_ip_host_health_probes_do_not_bypass_other_host_checks(self):
        headers = {"Host": "10.42.10.20:8000"}
        self.assertEqual(self.client.get('/health/live', headers=headers).status_code, 200)
        self.assertEqual(self.client.get('/health/ready', headers=headers).status_code, 200)
        for path in ('/sessions', '/capabilities', '/health/ready/extra'):
            self.assertEqual(self.client.get(path, headers=headers).status_code, 400)

    def test_testing_ui_assets_and_production_guard(self):
        self.assertEqual(self.client.get("/test-ui", follow_redirects=False).status_code, 307)
        for asset in ("", "index.html", "demo.html", "src/styles/main.css", "src/styles/demo.css",
                      "src/main.js", "src/demo.js", "src/lib/api-client.mjs"):
            response = self.client.get(f"/test-ui/{asset}")
            self.assertEqual(response.status_code, 200, asset)
            self.assertIn("default-src 'self'", response.headers.get("content-security-policy", ""))
        self.assertEqual(self.client.get("/test-ui/.env").status_code, 404)
        self.assertEqual(self.client.get("/test-ui/../.env").status_code, 404)
        self.assertEqual(self.client.get("/test-ui/package.json").status_code, 404)
        self.assertEqual(self.client.get("/test-ui/tests/warning-audio.test.mjs").status_code, 404)
        with patch("app.main.production", return_value=True):
            self.assertEqual(self.client.get("/test-ui/").status_code, 404)
            self.assertEqual(self.client.get("/test-ui/src/main.js").status_code, 404)

    def test_endpoint_walkthrough(self):
        self.assertEqual(self.client.get("/").status_code, 200)
        self.assertEqual(self.client.get("/health/ready").status_code, 200)
        session = self.create(candidate_name="Test Candidate")
        path = f"/sessions/{session['session_id']}"
        auth = self.token(session)
        self.assertEqual(self.client.get(path, headers=auth).status_code, 200)
        self.assertEqual(self.client.get("/sessions?status=active", headers=self.admin).status_code, 200)
        self.assertEqual(self.client.get("/sessions/scoring-config", headers=self.admin).status_code, 200)
        rules = self.client.put(path + "/scoring-config", headers=self.admin, json={"focus_lost_points": 4, "allow_scratch_paper": True})
        self.assertEqual(rules.status_code, 200)
        with self.client.websocket_connect(f"/ws/sessions/{session['session_id']}", headers=auth) as scoped, self.client.websocket_connect("/ws/proctor", headers=self.admin) as monitor:
            self.assertEqual(scoped.receive_json()["type"], "authenticated")
            self.assertEqual(monitor.receive_json()["type"], "authenticated")
            response = self.client.post(path + "/violation", headers=auth, json={"violation_type": "focus_lost"})
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["suspicious_score"], 4)
            # Earlier outbox rows can be delivered after subscribing. Read to the matching state.
            for feed in (scoped, monitor):
                while True:
                    message = feed.receive_json()
                    self.assertNotIn("session_token", message)
                    if message.get("session_id") == session["session_id"] and message.get("suspicious_score") == 4:
                        break
        manual = self.client.post(path + "/manual-offense", headers=self.admin, json={"description": "Test observation", "points": 7})
        self.assertEqual(manual.status_code, 200)
        event = next(item for item in manual.json()["events"] if item["event_type"] == "manual_admin_flag")
        adjusted = self.client.patch(f"{path}/events/{event['id']}", headers=self.admin, json={"points": 0, "reason": "Reviewed test observation"})
        self.assertEqual(adjusted.status_code, 200)
        self.assertEqual(adjusted.json()["suspicious_score"], 4)
        _, frame = cv2.imencode(".jpg", np.zeros((480, 640, 3), dtype=np.uint8))
        upload = {"frame": ("dark.jpg", frame.tobytes(), "image/jpeg")}
        enrollment = self.client.post(path + "/enroll-face", headers=self.admin, data={"review_reference": "test-supervised-check"}, files=upload)
        self.assertEqual(enrollment.status_code, 400)
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        analyzed = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": challenge}, files=upload)
        self.assertEqual(analyzed.status_code, 200, analyzed.text)
        self.assertTrue(analyzed.json()["camera_obstructed"])
        self.assertFalse(analyzed.json()["identity_verified"])
        detail = self.client.get(path, headers=auth).json()
        self.assertEqual(detail["suspicious_score"], 4)
        self.assertFalse(any(item["event_type"] == "camera_obstructed" for item in detail["events"]))
        proposals = self.client.get(path + "/visual-proposals", headers=self.admin).json()
        evidence = next(item for item in proposals if item["event_type"] == "camera_obstructed")
        self.assertEqual(evidence["status"], "pending")
        snapshot = self.client.get(evidence["snapshot_url"], headers=self.admin)
        self.assertEqual(snapshot.status_code, 200)
        self.assertTrue(snapshot.content.startswith(b"\xff\xd8"))
        self.assertEqual(self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": challenge}, files=upload).status_code, 409)
        self.assertEqual(self.client.post("/sessions/check-heartbeats", headers=self.admin).status_code, 200)
        self.assertEqual(self.client.post(path + "/end", headers=self.admin).json()["status"], "completed")
        self.assertEqual(self.client.post(path + "/violation", headers=auth, json={"violation_type": "tab_switch"}).status_code, 409)

    def test_threshold_requests_human_review(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        for _ in range(3):
            response = self.client.post(path + "/violation", headers=self.token(session), json={"violation_type": "tab_switch"})
            self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["review_required"])
        self.assertFalse(response.json()["terminate_exam"])
        self.assertEqual(response.json()["status"], "active")
        review = self.client.post(path + "/review", headers=self.admin, json={"decision": "terminate", "reason": "Human reviewed the test evidence"})
        self.assertEqual(review.status_code, 200)
        self.assertTrue(review.json()["terminate_exam"])
        self.assertEqual(self.client.post(path + "/review", headers=self.admin, json={"decision": "reopen", "reason": "Approved accommodation after review"}).json()["status"], "active")

    def test_analyze_frame_pipelines_single_use_next_challenge(self):
        import json
        from app.models.data_models import OutboxMessage
        from app.core.database import SessionLocal

        session = self.create()
        path = f"/sessions/{session['session_id']}"
        auth = self.token(session)
        _, frame = cv2.imencode(".jpg", np.zeros((480, 640, 3), dtype=np.uint8))
        upload = {"frame": ("dark.jpg", frame.tobytes(), "image/jpeg")}

        first_challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        first = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": first_challenge}, files=upload)
        self.assertEqual(first.status_code, 200, first.text)
        body1 = first.json()
        next_challenge = body1["next_frame_challenge"]
        self.assertTrue(next_challenge)
        self.assertTrue(body1["next_frame_challenge_expires_at"])
        self.assertNotEqual(next_challenge, first_challenge)

        # Consumed initial challenge cannot be replayed.
        self.assertEqual(
            self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": first_challenge}, files=upload).status_code,
            409,
        )

        # Second frame uses pipelined challenge without an extra /frame-challenge call.
        second = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": next_challenge}, files=upload)
        self.assertEqual(second.status_code, 200, second.text)
        third_challenge = second.json()["next_frame_challenge"]
        self.assertTrue(third_challenge)
        self.assertNotEqual(third_challenge, next_challenge)

        # Pipeline challenge must not appear in GET /sessions/{id} or WebSocket outbox payloads.
        detail = self.client.get(path, headers=auth).json()
        self.assertNotIn("next_frame_challenge", detail)
        with SessionLocal() as db:
            rows = db.query(OutboxMessage).filter_by(session_id=session["session_id"]).all()
            self.assertTrue(rows)
            for row in rows:
                data = json.loads(row.payload)["data"]
                self.assertNotIn("next_frame_challenge", data)

        # Explicit /frame-challenge still works and supersedes the pipelined challenge.
        explicit = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        self.assertEqual(
            self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": third_challenge}, files=upload).status_code,
            409,
        )
        self.assertEqual(
            self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": explicit}, files=upload).status_code,
            200,
        )

    def test_personalized_spoken_warning_names_candidate_on_frame_and_tab_violations(self):
        session = self.create(candidate_name="Chidi")
        path = f"/sessions/{session['session_id']}"
        auth = self.token(session)

        tab1 = self.client.post(path + "/violation", headers=auth, json={"violation_type": "tab_switch"})
        self.assertEqual(tab1.status_code, 200)
        self.assertIn("Chidi,", tab1.json()["spoken_warning"])
        self.assertIn("submit your attempt", tab1.json()["spoken_warning"])

        tab2 = self.client.post(path + "/violation", headers=auth, json={"violation_type": "tab_switch"})
        self.assertEqual(tab2.status_code, 200)
        self.assertIn("Final warning, Chidi", tab2.json()["spoken_warning"])

        _, frame = cv2.imencode(".jpg", np.zeros((480, 640, 3), dtype=np.uint8))
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        analyzed = self.client.post(
            path + "/analyze-frame",
            headers={**auth, "X-Frame-Challenge": challenge},
            files={"frame": ("dark.jpg", frame.tobytes(), "image/jpeg")},
        )
        self.assertEqual(analyzed.status_code, 200)
        self.assertIn("Chidi,", analyzed.json()["spoken_warning"])
        self.assertIn("submit your attempt", analyzed.json()["spoken_warning"])

    def test_spoken_warning_waits_for_configured_violation_threshold(self):
        session = self.create(candidate_name="Ngozi", scoring_config={"spoken_warning_after_violations": 3})
        path = f"/sessions/{session['session_id']}"
        auth = self.token(session)

        v1 = self.client.post(path + "/violation", headers=auth, json={"violation_type": "tab_switch"})
        self.assertEqual(v1.status_code, 200)
        self.assertIsNone(v1.json()["spoken_warning"])

        v2 = self.client.post(path + "/violation", headers=auth, json={"violation_type": "focus_lost"})
        self.assertEqual(v2.status_code, 200)
        self.assertIsNone(v2.json()["spoken_warning"])

        v3 = self.client.post(path + "/violation", headers=auth, json={"violation_type": "fullscreen_exit"})
        self.assertEqual(v3.status_code, 200)
        self.assertIn("Ngozi,", v3.json()["spoken_warning"])
        self.assertIn("submit your attempt", v3.json()["spoken_warning"])
