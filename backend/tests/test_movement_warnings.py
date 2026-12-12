"""Temporal name-based reminders stay isolated and never admit points."""
from datetime import datetime, timedelta
import json
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from test_helpers import ServiceCase
from test_context_rules import scene
from app.core.database import SessionLocal
from app.models.data_models import OutboxMessage, ProctorSession
from app.services.movement_warnings import update_movement_warning


class MovementWarningTests(unittest.TestCase):
    def setUp(self):
        self.session = SimpleNamespace(candidate_name="Ada", candidate_id="student-1", movement_warning_state=None)
        self.now = datetime.utcnow()

    def frame(self, seconds, direction, count=1, session=None, config=None):
        return update_movement_warning(session or self.session,
            {"head_status": direction, "face_count": count, "camera_obstructed": False}, self.now + timedelta(seconds=seconds), config)

    def test_disabled_policy_clears_history_and_custom_threshold_applies(self):
        disabled = {"movement_reminder_enabled": False}
        for index in range(8):
            self.assertIsNone(self.frame(index * 3, "Looking Left" if index % 2 == 0 else "Looking Right", config=disabled))
        self.assertIsNone(self.session.movement_warning_state)
        custom = {"movement_reminder_observations": 6, "movement_reminder_window_seconds": 30, "movement_reminder_cooldown_seconds": 15}
        for index in range(6):
            warning = self.frame(30 + index * 3, "Looking Left" if index % 2 == 0 else "Looking Right", config=custom)
            if index < 5:
                self.assertIsNone(warning)
            else:
                self.assertIn("Ada,", warning)
        for index in range(6):
            warning = self.frame(48 + index * 3, "Looking Left" if index % 2 == 0 else "Looking Right", config=custom)
        self.assertIn("Ada,", warning)

    def test_alternation_calls_name_and_respects_cooldown(self):
        for t, side in ((0, "Looking Left"), (3, "Looking Right"), (6, "Looking Left")):
            self.assertIsNone(self.frame(t, side))
        self.assertIn("Ada,", self.frame(9, "Looking Right"))
        for t in range(12, 72, 3):
            warning = self.frame(t, "Looking Left" if t % 6 == 0 else "Looking Right")
            if t < 69:
                self.assertIsNone(warning)
            else:
                self.assertIn("Ada,", warning)

    def test_single_glance_fixed_side_writing_and_fast_jitter_do_not_warn(self):
        sequences = [
            [(0, "Looking Left"), (3, "Straight"), (6, "Straight")],
            [(i * 3, "Looking Left") for i in range(10)],
            [(i * 3, "Looking Down") for i in range(10)],
            [(i / 10, "Looking Left" if i % 2 else "Looking Right") for i in range(20)],
            [(0, "Looking Left"), (3, "Looking Right"), (6, "Looking Down"), (9, "Looking Left"), (12, "Looking Right")],
        ]
        for sequence in sequences:
            self.session.movement_warning_state = None
            for t, side in sequence:
                self.assertIsNone(self.frame(t, side))

    def test_gaps_missing_faces_and_ambiguous_faces_break_pattern(self):
        for gap, face_count in ((15, 1), (6, 0), (6, 2)):
            self.session.movement_warning_state = None
            self.frame(0, "Looking Left")
            self.frame(3, "Looking Right")
            self.frame(gap, "Looking Left", count=face_count)
            self.assertIsNone(self.frame(gap + 3, "Looking Right"))

    def test_sessions_and_expired_windows_do_not_share_history(self):
        other = SimpleNamespace(candidate_name="Bola", candidate_id="student-2", movement_warning_state=None)
        for t, side in ((0, "Looking Left"), (3, "Looking Right"), (6, "Looking Left")):
            self.frame(t, side)
        self.assertIsNone(self.frame(9, "Looking Right", session=other))
        for t in range(9, 33, 3):
            self.assertIsNone(self.frame(t, "Straight"))
        self.assertIsNone(self.frame(33, "Looking Right"))
        self.assertLessEqual(len(json.loads(self.session.movement_warning_state)["turns"]), 1)


class MovementWarningApiTests(ServiceCase):
    def test_admin_policy_scope_validation_and_student_permissions(self):
        original = self.client.get('/sessions/scoring-config', headers=self.admin).json()
        try:
            updated = self.client.put('/sessions/scoring-config', headers=self.admin,
                json={'movement_reminder_enabled': False, 'movement_reminder_observations': 6})
            self.assertEqual(updated.status_code, 200)
            session = self.create()
            path = f"/sessions/{session['session_id']}/scoring-config"
            current = self.client.get(path, headers=self.admin).json()
            self.assertFalse(current['movement_reminder_enabled'])
            self.assertEqual(current['movement_reminder_observations'], 6)
            denied = self.client.put(path, headers=self.token(session), json={'movement_reminder_enabled': True})
            self.assertEqual(denied.status_code, 403)
            self.assertIn(self.client.get(path, headers=self.token(session)).status_code, (401, 403))
            self.assertEqual(self.client.get(path, headers=self.other_admin).status_code, 404)
            saved = self.client.put(path, headers=self.admin, json={'movement_reminder_enabled': True, 'movement_reminder_cooldown_seconds': 30})
            self.assertEqual(saved.status_code, 200)
            self.assertTrue(self.client.get(path, headers=self.admin).json()['movement_reminder_enabled'])
            self.assertFalse(self.client.get('/sessions/scoring-config', headers=self.admin).json()['movement_reminder_enabled'])
            for invalid in ({'movement_reminder_observations': 2}, {'movement_reminder_window_seconds': 1}, {'movement_reminder_cooldown_seconds': 0}):
                self.assertEqual(self.client.put(path, headers=self.admin, json=invalid).status_code, 422)
        finally:
            self.client.put('/sessions/scoring-config', headers=self.admin, json=original)

    def test_frame_warning_is_named_persisted_broadcast_and_unscored(self):
        session = self.create(candidate_name="Ada", scoring_config={"heartbeat_gap_points": 0,
            "movement_reminder_observations": 5, "movement_reminder_cooldown_seconds": 30})
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        _, image = cv2.imencode('.jpg', np.full((100, 220, 3), 128, dtype=np.uint8))
        start = datetime.utcnow()
        for index, side in enumerate(("Looking Left", "Looking Right", "Looking Left", "Looking Right", "Looking Left", "Looking Right")):
            with patch("app.api.session_api.datetime", wraps=datetime) as clock, scene(pose=(0, -35 if side == "Looking Left" else 35, 0, side), mouth=0):
                clock.utcnow.return_value = start + timedelta(seconds=index * 3)
                challenge = self.client.post(path + '/frame-challenge', headers=auth).json()['challenge']
                response = self.client.post(path + '/analyze-frame', headers={**auth, 'X-Frame-Challenge': challenge},
                    files={'frame': ('frame.jpg', image.tobytes(), 'image/jpeg')})
            self.assertEqual(response.status_code, 200, response.text)
            result = response.json()
            if index == 4:
                self.assertIn('Ada,', result['spoken_warning'])
            else:
                self.assertIsNone(result['spoken_warning'])
            self.assertEqual(result['suspicious_score'], 0)
            self.assertEqual(result['spoken_warning_cooldown_seconds'], 30)
            self.assertFalse(result['review_required'])
            self.assertFalse(result['terminate_exam'])
            self.assertEqual(result['visual_proposals'], [])
        events = self.client.get(path + '/events', headers=auth).json()
        reminders = [e for e in events if e['event_type'] == 'observation_movement_reminder']
        self.assertEqual(len(reminders), 1)
        self.assertEqual(reminders[0]['points'], 0)
        with SessionLocal() as db:
            self.assertTrue(db.get(ProctorSession, session['session_id']).movement_warning_state)
            messages = [json.loads(m.payload)['data'] for m in db.query(OutboxMessage).filter_by(session_id=session['session_id']).all()]
            self.assertEqual(len([m for m in messages if (m.get('spoken_warning') or '').startswith('Ada,')]), 1)
