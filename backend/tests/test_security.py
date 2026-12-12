import asyncio
from datetime import datetime, timedelta
import json
from pathlib import Path
from unittest.mock import patch

import cv2
import numpy as np
from fastapi import HTTPException
from sqlalchemy import func
from sqlalchemy.orm.exc import StaleDataError
from starlette.websockets import WebSocketDisconnect

from test_helpers import ADMIN_KEY, ServiceCase
from app.core.access_control import Principal, digest
from app.core.settings import validate_settings
from app.core.database import SessionLocal
from app.models.data_models import AuditRecord, OutboxMessage, ProctorEvent, ProctorSession
from app.api import session_api as proctor
from app.core.evidence_storage import decrypt, evidence_root


class SecurityTests(ServiceCase):
    def test_01_identity_unverified_before_enrollment(self):
        session = self.create()
        self.assertFalse(session["identity_verified"])
        self.assertFalse(session["identity_reviewed"])

    def test_02_configured_rest_authentication(self):
        self.assertEqual(self.client.get("/sessions").status_code, 401)

    def test_03_cross_session_token_rejected(self):
        first, second = self.create(), self.create()
        self.assertEqual(self.client.get(f"/sessions/{second['session_id']}", headers=self.token(first)).status_code, 401)

    def test_04_anonymous_websockets_rejected(self):
        session = self.create()
        for path in ("/ws/proctor", f"/ws/sessions/{session['session_id']}"):
            with self.client.websocket_connect(path) as ws:
                ws.send_json({"type": "authenticate"})
                with self.assertRaises(WebSocketDisconnect) as failure:
                    ws.receive_json()
                self.assertEqual(failure.exception.code, 1008)

    def test_05_tokens_never_in_reads_or_broadcasts(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        self.assertNotIn("session_token", self.client.get(path, headers=self.token(session)).json())
        listed = self.client.get("/sessions", headers=self.admin).json()
        self.assertTrue(all("session_token" not in item for item in listed))
        with self.client.websocket_connect(f"/ws/sessions/{session['session_id']}", headers=self.token(session)) as ws:
            ws.receive_json()
            self.client.post(path + "/violation", headers=self.token(session), json={"violation_type": "focus_lost"})
            self.assertNotIn("session_token", ws.receive_json())
        with SessionLocal() as db:
            self.assertEqual(db.get(ProctorSession, session["session_id"]).session_token, digest(session["session_token"]))
            for row in db.query(OutboxMessage).all():
                self.assertNotIn(session["session_token"], row.payload)

    def test_06_candidate_cannot_dismiss_event(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        result = self.client.post(path + "/manual-offense", headers=self.admin, json={"description": "Test event", "points": 5}).json()
        event = result["events"][0]
        response = self.client.patch(f"{path}/events/{event['id']}", headers=self.token(session), json={"points": 0, "reason": "Candidate attempted dismissal"})
        self.assertEqual(response.status_code, 403)

    def test_07_candidate_cannot_override_scoring(self):
        session = self.create()
        self.assertEqual(self.client.put(f"/sessions/{session['session_id']}/scoring-config", headers=self.token(session), json={"tab_switch_points": 0}).status_code, 403)

    def test_08_candidate_cannot_create_admin_offense(self):
        session = self.create()
        self.assertEqual(self.client.post(f"/sessions/{session['session_id']}/manual-offense", headers=self.token(session), json={"description": "Fake admin offense", "points": 5}).status_code, 403)

    def test_09_telemetry_cannot_hide_camera_gap(self):
        session = self.create()
        sid = session["session_id"]
        with SessionLocal() as db:
            row = db.get(ProctorSession, sid)
            row.started_at = row.last_heartbeat_at = datetime.utcnow() - timedelta(seconds=120)
            db.commit()
        self.client.post(f"/sessions/{sid}/violation", headers=self.token(session), json={"violation_type": "focus_lost"})
        detail = self.client.get(f"/sessions/{sid}", headers=self.token(session)).json()
        self.assertIsNone(detail["last_frame_at"])
        self.assertTrue(any(event["event_type"] == "heartbeat_gap" for event in detail["events"]))

    def test_10_interleaved_updates_reject_stale_write_and_retry(self):
        sid = self.create()["session_id"]
        with SessionLocal() as first, SessionLocal() as second:
            a, b = first.get(ProctorSession, sid), second.get(ProctorSession, sid)
            a.suspicious_score += 5
            first.add(ProctorEvent(session_id=sid, event_type="first", description="first", points=5))
            first.commit()
            b.suspicious_score += 3
            second.add(ProctorEvent(session_id=sid, event_type="second", description="second", points=3))
            with self.assertRaises(StaleDataError):
                second.commit()
            second.rollback()
            b = second.get(ProctorSession, sid)
            b.suspicious_score += 3
            second.add(ProctorEvent(session_id=sid, event_type="second", description="retry", points=3))
            second.commit()
        with SessionLocal() as db:
            self.assertEqual(db.get(ProctorSession, sid).suspicious_score, 8)
            self.assertEqual(db.query(func.sum(ProctorEvent.points)).filter_by(session_id=sid).scalar(), 8)

    def test_11_empty_candidate_rejected(self):
        response = self.client.post("/sessions", headers=self.admin, json={"candidate_id": " ", "privacy_notice_version": "v1", "lawful_basis_reference": "test-processing-record"})
        self.assertEqual(response.status_code, 422)

    def test_12_evidence_failures_detected_and_data_encrypted(self):
        image = np.zeros((48, 64, 3), dtype=np.uint8)
        with patch.object(proctor.cv2, "imencode", return_value=(False, None)):
            with self.assertRaises(HTTPException) as failure:
                proctor._save_evidence_snapshot(1, image, datetime.utcnow())
            self.assertEqual(failure.exception.status_code, 503)
        with patch.object(proctor.os, "replace", side_effect=OSError("disk failure")):
            with self.assertRaises(HTTPException):
                proctor._save_evidence_snapshot(1, image, datetime.utcnow())
        relative = proctor._save_evidence_snapshot(1, image, datetime.utcnow())
        encrypted = (evidence_root() / relative).read_bytes()
        self.assertFalse(encrypted.startswith(b"\xff\xd8"))
        self.assertTrue(decrypt(encrypted).startswith(b"\xff\xd8"))

    def test_13_missing_key_fails_closed(self):
        with patch.dict("os.environ", {"PROCTOR_API_KEY": "", "PROCTOR_ADMIN_KEYS": "{}"}):
            self.assertEqual(self.client.get("/sessions").status_code, 503)
            with self.assertRaises(RuntimeError):
                validate_settings()

    def test_token_expiry_and_rotation(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        changed = self.client.post(path + "/rotate-token", headers=self.admin).json()
        self.assertNotEqual(changed["session_token"], session["session_token"])
        self.assertEqual(self.client.get(path, headers=self.token(session)).status_code, 401)
        self.assertEqual(self.client.get(path, headers=self.token(changed)).status_code, 200)
        with SessionLocal() as db:
            db.get(ProctorSession, session["session_id"]).token_expires_at = datetime.utcnow() - timedelta(seconds=1)
            db.commit()
        self.assertEqual(self.client.get(path, headers=self.token(changed)).status_code, 401)

    def test_state_versions_and_utc_timestamps(self):
        session = self.create()
        self.assertTrue(session["token_expires_at"].endswith("Z"))
        response = self.client.post(f"/sessions/{session['session_id']}/violation", headers=self.token(session), json={"violation_type": "focus_lost"})
        self.assertGreater(response.json()["state_version"], session["state_version"])

    def test_organization_isolation_and_scoring(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        self.assertEqual(self.client.get(path, headers=self.other_admin).status_code, 404)
        self.assertTrue(all(item["organization_id"] == "other-school" for item in self.client.get("/sessions", headers=self.other_admin).json()))
        self.assertEqual(self.client.put("/sessions/scoring-config", headers=self.other_admin, json={"tab_switch_points": 9}).status_code, 200)
        self.assertEqual(self.client.get("/sessions/scoring-config", headers=self.admin).json()["tab_switch_points"], 5)

    def test_enrollment_is_admin_reviewed_locked_and_encrypted(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        _, image = cv2.imencode(".png", np.zeros((48, 64, 3), dtype=np.uint8))
        kwargs = {"data": {"review_reference": "supervisor-checked-identity"}, "files": {"frame": ("test.png", image.tobytes(), "image/png")}}
        self.assertEqual(self.client.post(path + "/enroll-face", headers=self.token(session), **kwargs).status_code, 403)
        with patch.object(proctor, "extract_enrollment_embedding", return_value=[0.1] * 272):
            response = self.client.post(path + "/enroll-face", headers=self.admin, **kwargs)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertFalse(response.json()["identity_verified"])
        self.assertTrue(response.json()["identity_reviewed"])
        with SessionLocal() as db:
            stored = db.get(ProctorSession, session["session_id"]).face_embedding
            self.assertFalse(stored.startswith("["))
            self.assertEqual(len(json.loads(decrypt(stored.encode()))), 272)
        self.assertEqual(self.client.post(path + "/enroll-face", headers=self.admin, **kwargs).status_code, 409)
        self.assertEqual(self.client.post(path + "/reset-identity", headers=self.admin, json={"reason": "Approved identity reset"}).status_code, 200)
        actions = self.client.get(path + "/audit", headers=self.admin).json()
        self.assertIn("identity_reset", [item["action"] for item in actions])

    def test_bounded_images_requests_and_rate_limits(self):
        with patch.dict("os.environ", {"MAX_FRAME_BYTES": "100"}):
            with self.assertRaises(HTTPException) as failure:
                proctor._decode_uploaded_image(b"x" * 101)
            self.assertEqual(failure.exception.status_code, 413)
            self.assertEqual(self.client.post("/sessions", headers=self.admin, content=b"x" * 70000).status_code, 413)
        _, large = cv2.imencode(".png", np.zeros((200, 200, 3), dtype=np.uint8))
        with patch.dict("os.environ", {"MAX_IMAGE_PIXELS": "100"}):
            with self.assertRaises(HTTPException):
                proctor._decode_uploaded_image(large.tobytes())
        with patch("app.core.request_limits.allowed", return_value=False):
            self.assertEqual(self.client.get("/sessions", headers=self.admin).status_code, 429)

    def test_camera_decoding_never_uses_runtime_format_installation(self):
        with patch.object(proctor.Image, 'open', side_effect=RuntimeError('Unexpected format discovery')) as discovery:
            for data in (b'not an image', b'\xff\xd8\xffbroken', b'\x89PNG\r\n\x1a\nbroken'):
                with self.assertRaises(HTTPException) as failure:
                    proctor._decode_uploaded_image(data)
                self.assertEqual(failure.exception.status_code, 400)
            for extension in ('.png', '.jpg'):
                _, encoded = cv2.imencode(extension, np.zeros((48, 64, 3), dtype=np.uint8))
                self.assertEqual(proctor._decode_uploaded_image(encoded.tobytes()).shape, (48, 64, 3))
            discovery.assert_not_called()

    def test_delete_purges_evidence_and_retains_minimal_audit(self):
        session = self.create()
        sid = session["session_id"]
        path = f"/sessions/{sid}"
        proctor._save_evidence_snapshot(sid, np.zeros((48, 64, 3), dtype=np.uint8), datetime.utcnow())
        self.assertEqual(self.client.delete(path + "?reason=Data%20subject%20request", headers=self.admin).status_code, 200)
        self.assertFalse((evidence_root() / f"session_{sid}").exists())
        self.assertEqual(self.client.get(path, headers=self.admin).status_code, 404)
        with SessionLocal() as db:
            self.assertTrue(db.query(AuditRecord).filter_by(session_id=sid, action="session_deleted").first())

    def test_review_and_end_are_admin_only(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        self.assertEqual(self.client.post(path + "/review", headers=self.token(session), json={"decision": "terminate", "reason": "Attempted candidate decision"}).status_code, 403)
        self.assertEqual(self.client.post(path + "/end", headers=self.token(session)).status_code, 403)

    def test_websocket_origin_and_organization_filter(self):
        with self.assertRaises(WebSocketDisconnect):
            with self.client.websocket_connect("/ws/proctor", headers={**self.admin, "origin": "https://untrusted.example"}):
                pass
        from app.core.live_connections import ConnectionManager
        class Socket:
            def __init__(self):
                self.messages = []
            async def send_json(self, message):
                self.messages.append(message)
        manager = ConnectionManager()
        first, second = Socket(), Socket()
        manager.register(first, Principal("default", "admin", "test"))
        manager.register(second, Principal("other-school", "admin", "test"))
        asyncio.run(manager.deliver({"organization_id": "default", "session_id": 1, "data": {"session_id": 1}}))
        self.assertEqual(len(first.messages), 1)
        self.assertEqual(len(second.messages), 0)
