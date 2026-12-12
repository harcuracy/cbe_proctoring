"""HTTP coverage for operational routes and supplementary API read paths."""
from datetime import datetime, timedelta
import json
import os
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from test_helpers import ServiceCase
from test_context_rules import scene
from test_vlm import CONFIG, JPEG
from app.core.database import SessionLocal
from app.models.data_models import ProctorSession, VlmFrame
from app.core.evidence_storage import encrypt


class EndpointSmokeTests(ServiceCase):
    def test_browser_interruption_reports_work_without_vlm(self):
        session = self.create()
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        for event_type in ("tab_switch", "focus_lost", "fullscreen_exit", "window_minimized"):
            with self.subTest(event_type=event_type):
                response = self.client.post(path + "/violation", headers=auth,
                    json={"violation_type": event_type})
                self.assertEqual(response.status_code, 200, response.text)
                self.assertFalse(response.json()["terminate_exam"])
        events = self.client.get(path + "/events", headers=auth).json()
        self.assertEqual({event["event_type"] for event in events},
                         {"tab_switch", "focus_lost", "fullscreen_exit", "window_minimized"})
        self.assertTrue(all(event["snapshot_url"] is None for event in events))

    def test_laptops_do_not_create_flags_even_with_legacy_scoring_settings(self):
        session = self.create()
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        with SessionLocal() as db:
            db.get(ProctorSession, session["session_id"]).custom_scoring_json = json.dumps({"second_laptop_points": 999})
            db.commit()
        scoring = self.client.get(path + "/scoring-config", headers=self.admin)
        self.assertEqual(scoring.status_code, 200, scoring.text)
        self.assertNotIn("second_laptop_points", scoring.json())
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        boxes = [SimpleNamespace(cls=[63], conf=[0.9], xyxy=[np.array(coords)])
                 for coords in ((10, 30, 70, 90), (75, 30, 115, 90))]
        with scene(), patch.dict(os.environ, {"ENABLE_PHONE_DETECTION": "true"}), patch("app.ml.object_detection._get_model") as model:
            model.return_value.return_value = [SimpleNamespace(boxes=boxes)]
            response = self.client.post(path + "/analyze-frame",
                headers={**auth, "X-Frame-Challenge": challenge},
                files={"frame": ("laptops.jpg", JPEG.tobytes(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertNotIn("second_laptop_detected", response.json())
        self.assertEqual(response.json()["visual_proposals"], [])
        self.assertEqual(response.json()["suspicious_score"], 0)
        removed_setting = self.client.put(path + "/scoring-config", headers=self.admin,
            json={"second_laptop_points": 100})
        self.assertEqual(removed_setting.status_code, 422)

    def test_operational_endpoints_and_metrics_authentication(self):
        for path in ("/", "/health/live", "/health/ready", "/capabilities", "/openapi.json"):
            with self.subTest(path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200, response.text)
        for hidden_path in ("/docs", "/docs/oauth2-redirect", "/redoc"):
            with self.subTest(path=hidden_path):
                self.assertEqual(self.client.get(hidden_path).status_code, 404)
        self.assertIn("/sessions", self.client.get("/openapi.json").json()["paths"])
        self.assertEqual(self.client.get("/metrics").status_code, 401)
        response = self.client.get("/metrics", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("# HELP", response.text)

    def test_scalar_api_reference_is_dev_only_and_excluded_from_schema(self):
        import importlib.util
        if importlib.util.find_spec("scalar_fastapi") is None:
            self.skipTest("scalar-fastapi is not installed")
        response = self.client.get("/scalar")
        self.assertEqual(response.status_code, 200, response.text)
        self.assertIn("text/html", response.headers.get("content-type", ""))
        self.assertIn("/openapi.json", response.text)
        self.assertIn("scalar", response.text.lower())
        with patch("app.main.production", return_value=True):
            self.assertEqual(self.client.get("/scalar").status_code, 404)

    def test_access_logger_records_safe_route_metadata_without_credentials(self):
        session = self.create()
        token = session["session_token"]
        with self.assertLogs("proctor.access", level="INFO") as captured:
            response = self.client.get(
                f"/sessions/{session['session_id']}?secret=do-not-log",
                headers=self.token(session),
            )
            self.assertEqual(response.status_code, 200, response.text)
        joined = "\n".join(captured.output)
        self.assertIn("method=GET", joined)
        self.assertIn("route=/sessions/{session_id}", joined)
        self.assertIn("status=200", joined)
        self.assertIn("request_id=", joined)
        self.assertIn("duration_ms=", joined)
        self.assertNotIn(token, joined)
        self.assertNotIn("do-not-log", joined)
        with self.assertNoLogs("proctor.access", level="INFO"):
            self.assertEqual(self.client.get("/health/ready").status_code, 200)

    def test_session_config_events_and_original_evidence(self):
        session = self.create()
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        self.assertEqual(self.client.get(path + "/scoring-config", headers=auth).status_code, 401)
        self.assertEqual(self.client.get(path + "/scoring-config", headers=self.other_admin).status_code, 404)
        self.assertEqual(self.client.get(path + "/scoring-config", headers=self.admin).status_code, 200)
        self.assertEqual(self.client.get(path + "/events", headers=auth).json(), [])
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        with scene():
            response = self.client.post(path + "/analyze-frame",
                headers={**auth, "X-Frame-Challenge": challenge},
                files={"frame": ("synthetic.jpg", JPEG.tobytes(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        events = self.client.get(path + "/events", headers=auth)
        self.assertEqual(events.status_code, 200, events.text)
        evidence = [event for event in events.json() if event.get("snapshot_url")]
        self.assertTrue(evidence, events.text)
        snapshot_url = evidence[0]["snapshot_url"]
        snapshot = self.client.get(snapshot_url, headers=auth)
        self.assertEqual(snapshot.status_code, 200, snapshot.text)
        self.assertTrue(snapshot.content.startswith(b"\xff\xd8"))
        self.assertEqual(self.client.get(snapshot_url, headers=self.other_admin).status_code, 404)
        self.assertEqual(self.client.get(path + "/events/0/snapshot", headers=auth).status_code, 404)

    def test_manual_vlm_request_status_and_review_listing(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}/vlm-reviews"
        self.assertEqual(self.client.post(path, headers=self.admin).status_code, 503)
        self.assertEqual(self.client.get(path, headers=self.token(session)).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.other_admin).status_code, 404)
        self.assertEqual(self.client.get(path, headers=self.admin).json(), [])
        now = datetime.utcnow()
        with SessionLocal() as db:
            for age in (6, 3, 0):
                db.add(VlmFrame(session_id=session["session_id"],
                    image_encrypted=encrypt(JPEG.tobytes()).decode(),
                    created_at=now - timedelta(seconds=age)))
            db.commit()
        with patch("app.api.vlm_api.settings", return_value=CONFIG):
            response = self.client.post(path, headers=self.admin)
            self.assertEqual(response.status_code, 202, response.text)
            review = response.json()
            self.assertEqual(review["status"], "queued")
            self.assertEqual(review["frame_count"], 3)
            repeated = self.client.post(path, headers=self.admin)
            self.assertEqual(repeated.status_code, 202, repeated.text)
            self.assertEqual(repeated.json()["id"], review["id"])
            status = self.client.get("/vlm/status", headers=self.admin)
            self.assertEqual(status.status_code, 200, status.text)
            self.assertTrue(status.json()["enabled"])
            self.assertGreaterEqual(status.json()["pending"], 1)
        listing = self.client.get(path, headers=self.admin)
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual([item["id"] for item in listing.json()], [review["id"]])
        frame = self.client.get(review["frame_urls"][0], headers=self.admin)
        self.assertEqual(frame.status_code, 200, frame.text)
        self.assertEqual(frame.content, JPEG.tobytes())

    def test_preload_models_warms_enabled_ml_pipelines(self):
        from app.main import preload_models

        with (
            patch.dict(os.environ, {"ENABLE_GLASSES_DETECTION": "true", "ENABLE_PHONE_DETECTION": "true"}),
            patch("app.ml.face_analysis.warmup") as face_warm,
            patch("app.ml.glasses_detection.warmup") as glasses_warm,
            patch("app.ml.object_detection.warmup") as object_warm,
        ):
            preload_models()
        face_warm.assert_called_once_with()
        glasses_warm.assert_called_once_with()
        object_warm.assert_called_once_with()
