"""Timed direction observations and separate admin-configured policy points."""
from datetime import datetime, timedelta
import json
from unittest.mock import patch

import cv2
import numpy as np

from test_helpers import ServiceCase
import test_exam_delivery as delivery
from test_context_rules import scene
from app.api.attempt_api import camera_policy, now
from app.core.database import SessionLocal
from app.models.data_models import CourseExamAttempt, ProctorSession


class ExamPolicyTests(ServiceCase):
    ready_camera = delivery.ExamDeliveryTests.ready_camera
    start = delivery.ExamDeliveryTests.start
    signal = delivery.ExamDeliveryTests.signal
    answer = delivery.ExamDeliveryTests.answer

    def setUp(self):
        delivery.ExamDeliveryTests.setUp(self)
        self.start()
        self.origin = now()

    def policy(self, **values):
        with SessionLocal() as db:
            row = db.get(CourseExamAttempt, self.issued['attempt_id'])
            policy = json.loads(row.policy_json)
            policy.update(values)
            row.policy_json = json.dumps(policy)
            db.commit()

    def observe(self, seconds, head="Looking Left", gaze="Looking Away", faces=1, obstructed=False):
        with SessionLocal() as db:
            session = db.get(ProctorSession, self.issued['session_id'])
            message = camera_policy(db, session, {'head_status': head, 'eye_status': gaze,
                'face_count': faces, 'camera_obstructed': obstructed}, self.origin + timedelta(seconds=seconds))
            db.commit()
        return message

    def current(self):
        return self.client.get(self.base, headers=self.headers).json()

    def test_camera_warnings_are_opt_in_sustained_and_do_not_double_count_gaze(self):
        for seconds in (0, 3, 6): self.assertIsNone(self.observe(seconds))
        self.assertEqual(self.current()['violation_score'], 0)
        self.policy(head_turn_monitoring=True, gaze_away_monitoring=True)
        for seconds in (9, 12): self.assertIsNone(self.observe(seconds))
        self.assertIn('head turn', self.observe(15))
        self.assertIsNone(self.observe(15))
        for seconds in (18, 21): self.assertIsNone(self.observe(seconds))
        state = self.current()
        self.assertEqual(state['head_turn_warnings'], 1)
        self.assertEqual(state['gaze_away_warnings'], 0)
        self.assertEqual(state['violation_score'], 5)
        with SessionLocal() as db:
            self.assertEqual(db.get(ProctorSession, self.issued['session_id']).suspicious_score, 0)

    def test_long_gaps_multiple_faces_and_downward_writing_reset_observation(self):
        self.policy(head_turn_monitoring=True, gaze_away_monitoring=True)
        for seconds, options in [(0, {}), (3, {}), (6, {'faces': 2}), (9, {}), (12, {}),
            (15, {'head': 'Looking Down'}), (18, {}), (30, {}), (33, {})]:
            self.assertIsNone(self.observe(seconds, **options))
        self.assertEqual(self.current()['violation_score'], 0)
        self.assertIsNotNone(self.observe(36))

    def test_gaze_away_has_separate_toggle_and_cooldown(self):
        self.policy(gaze_away_monitoring=True, gaze_away_warning_points=4, visual_cooldown_seconds=10)
        self.observe(0, head='Straight'); self.observe(3, head='Straight')
        self.assertIsNotNone(self.observe(6, head='Straight'))
        for seconds in (9, 12, 15): self.assertIsNone(self.observe(seconds, head='Straight'))
        self.assertIsNotNone(self.observe(18, head='Straight'))
        self.assertEqual(self.current()['gaze_away_warnings'], 2)
        self.assertEqual(self.current()['violation_score'], 8)

    def test_point_limit_can_auto_submit_saved_answers_from_mixed_rules(self):
        self.policy(voice_warning_points=2, focus_warning_points=3, score_limit_enabled=True,
            violation_score_limit=5, score_limit_action='submit', end_on_voice_limit=False, end_on_focus_limit=False)
        self.answer()
        first = self.signal().json()
        self.assertEqual(first['violation_score'], 2)
        closed = self.signal('attention_lost').json()
        self.assertEqual(closed['violation_score'], 5)
        self.assertEqual(closed['status'], 'submitted')
        self.assertEqual(closed['ended_reason'], 'violation_score_limit')
        self.assertEqual(closed['answers'], {'q1': 0})
        self.assertEqual(self.answer(revision=2, answers={'q1': 1}).json()['answers'], {'q1': 0})
        with SessionLocal() as db:
            self.assertTrue(db.get(ProctorSession, self.issued['session_id']).review_required)

    def test_point_limit_can_stop_from_camera_observations_and_cannot_recount(self):
        self.policy(head_turn_monitoring=True, score_limit_enabled=True, violation_score_limit=5, score_limit_action='stop')
        self.answer()
        for seconds in (0, 3, 6): self.observe(seconds)
        closed = self.current()
        self.assertEqual(closed['status'], 'policy_stopped')
        self.assertEqual(closed['violation_score'], 5)
        self.assertEqual(closed['answers'], {'q1': 0})
        self.assertIsNone(self.observe(12))
        self.assertEqual(self.current()['violation_score'], 5)

    def test_disabled_browser_rules_add_no_points_and_camera_events_cannot_be_forged(self):
        self.policy(voice_monitoring=False, focus_monitoring=False, voice_warning_points=50, focus_warning_points=50)
        self.signal(); self.signal('attention_lost')
        state = self.current()
        self.assertEqual(state['violation_score'], 0)
        self.assertEqual(state['focus_warnings'], 0)
        self.assertEqual(state['voice_warnings'], 0)
        self.assertEqual(self.signal('head_turn').status_code, 422)

    def test_frame_endpoint_applies_camera_policy_and_broadcasts_points(self):
        self.policy(head_turn_monitoring=True)
        _, image = cv2.imencode('.jpg', np.full((100, 220, 3), 128, dtype=np.uint8))
        path = f"/sessions/{self.issued['session_id']}"
        for seconds in (0, 3, 6):
            with patch('app.api.session_api.datetime', wraps=datetime) as clock, scene(pose=(0, -35, 0, 'Looking Left'), mouth=0):
                clock.utcnow.return_value = self.origin + timedelta(seconds=seconds)
                challenge = self.client.post(path + '/frame-challenge', headers=self.headers).json()['challenge']
                response = self.client.post(path + '/analyze-frame', headers={**self.headers, 'X-Frame-Challenge': challenge},
                    files={'frame': ('frame.jpg', image.tobytes(), 'image/jpeg')})
            self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()['head_turn_warning_count'], 1)
        self.assertEqual(response.json()['exam_violation_score'], 5)
        self.assertIn('head turn', response.json()['spoken_warning'])
        self.assertEqual(response.json()['concentration_status'], 'Not Assessed')

    def test_policy_validation_rejects_invalid_thresholds(self):
        for policy in ({'visual_sustain_seconds': 0}, {'visual_cooldown_seconds': 1},
            {'voice_warning_points': -1}, {'violation_score_limit': 0}, {'score_limit_action': 'fail'}):
            response = self.client.post('/exam-attempts', headers=self.admin, json={**self.payload, 'policy': policy})
            self.assertEqual(response.status_code, 422)
