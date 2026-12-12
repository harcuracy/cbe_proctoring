"""Camera interruptions remain visible without penalizing connection failures."""
from datetime import datetime, timedelta
import json
from unittest.mock import patch

from test_helpers import ServiceCase
from app.core.database import SessionLocal
from app.models.data_models import OutboxMessage, ProctorSession
from test_vlm import JPEG


class HeartbeatWarningTests(ServiceCase):
    def age_camera(self, session, now):
        with SessionLocal() as db:
            stored = db.get(ProctorSession, session["session_id"])
            stored.last_frame_at = now - timedelta(seconds=120)
            db.commit()

    def test_gaps_record_zero_point_observations_even_with_old_settings(self):
        now = datetime.utcnow()
        for configured_points in (0, 10, 999):
            with self.subTest(configured_points=configured_points):
                session = self.create(scoring_config={"heartbeat_gap_points": configured_points,
                                                     "max_score_threshold": 8})
                path = f"/sessions/{session['session_id']}"
                self.client.post(path + "/manual-offense", headers=self.admin,
                    json={"description": "Independent reviewed test incident", "points": 7})
                self.age_camera(session, now)
                result = self.client.post("/sessions/check-heartbeats", headers=self.admin)
                self.assertEqual(result.status_code, 200, result.text)
                self.assertIn(session["session_id"], result.json()["affected_session_ids"])
                detail = self.client.get(path, headers=self.token(session)).json()
                gaps = [event for event in detail["events"] if event["event_type"] == "heartbeat_gap"]
                self.assertEqual(len(gaps), 1)
                self.assertEqual(gaps[0]["points"], 0)
                self.assertEqual(gaps[0]["category"], "observation")
                self.assertIsNone(gaps[0]["snapshot_url"])
                self.assertEqual(detail["suspicious_score"], 7)
                self.assertFalse(detail["review_required"])
                self.assertFalse(detail["terminate_exam"])
                self.assertEqual(detail["status"], "active")
                config = self.client.get(path + "/scoring-config", headers=self.admin).json()
                self.assertEqual(config["heartbeat_gap_points"], 0)
                with SessionLocal() as db:
                    messages = [json.loads(row.payload)["data"] for row in
                                db.query(OutboxMessage).filter_by(session_id=session["session_id"]).all()]
                self.assertTrue(any("Camera Stream Interrupted" in message.get("latest_event", "")
                                    for message in messages))
                repeated = self.client.post("/sessions/check-heartbeats", headers=self.admin).json()
                self.assertNotIn(session["session_id"], repeated["affected_session_ids"])

    def test_recovered_frame_exposes_gap_as_observation_and_resets_camera_timer(self):
        session = self.create(scoring_config={"heartbeat_gap_points": 0})
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        self.age_camera(session, datetime.utcnow())
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        response = self.client.post(path + "/analyze-frame",
            headers={**auth, "X-Frame-Challenge": challenge},
            files={"frame": ("synthetic.jpg", JPEG.tobytes(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(any(item["event_type"] == "heartbeat_gap" for item in response.json()["observations"]))
        self.assertTrue(response.json()["observations_recorded"])
        self.assertEqual(response.json()["events_triggered"], [])
        self.assertEqual(response.json()["suspicious_score"], 0)
        self.assertFalse(response.json()["review_required"])
        scanned = self.client.post("/sessions/check-heartbeats", headers=self.admin).json()
        self.assertNotIn(session["session_id"], scanned["affected_session_ids"])
        with SessionLocal() as db:
            self.assertGreater(db.get(ProctorSession, session["session_id"]).last_frame_at,
                               datetime.utcnow() - timedelta(seconds=10))

    def test_gap_observations_cannot_be_converted_into_scored_offenses(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        self.age_camera(session, datetime.utcnow())
        self.client.post("/sessions/check-heartbeats", headers=self.admin)
        events = self.client.get(path + "/events", headers=self.token(session)).json()
        gap = next(event for event in events if event["event_type"] == "heartbeat_gap")
        adjusted = self.client.patch(f"{path}/events/{gap['id']}", headers=self.admin,
            json={"points": 5, "reason": "Attempt to score a connection interruption"})
        self.assertEqual(adjusted.status_code, 422, adjusted.text)
        manual = self.client.post(path + "/manual-offense", headers=self.admin,
            json={"event_type": "heartbeat_gap", "description": "Scored interruption", "points": 5})
        self.assertEqual(manual.status_code, 422, manual.text)

    def test_timeout_and_repeat_cooldown_still_bound_warning_frequency(self):
        session = self.create(scoring_config={"heartbeat_gap_points": 0})
        now = datetime.utcnow()
        self.age_camera(session, now)
        with patch("app.api.session_api.datetime", wraps=datetime) as clock:
            clock.utcnow.return_value = now
            first = self.client.post("/sessions/check-heartbeats?timeout_seconds=30", headers=self.admin).json()
            self.assertIn(session["session_id"], first["affected_session_ids"])
            clock.utcnow.return_value = now + timedelta(seconds=29)
            second = self.client.post("/sessions/check-heartbeats?timeout_seconds=30", headers=self.admin).json()
            self.assertNotIn(session["session_id"], second["affected_session_ids"])
            clock.utcnow.return_value = now + timedelta(seconds=31)
            third = self.client.post("/sessions/check-heartbeats?timeout_seconds=30", headers=self.admin).json()
            self.assertIn(session["session_id"], third["affected_session_ids"])
        detail = self.client.get(f"/sessions/{session['session_id']}", headers=self.token(session)).json()
        self.assertEqual(len([event for event in detail["events"] if event["event_type"] == "heartbeat_gap"]), 2)
        self.assertEqual(detail["suspicious_score"], 0)
