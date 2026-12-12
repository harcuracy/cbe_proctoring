"""Regressions for ordinary exam behaviour and neutral observation persistence."""
from contextlib import contextmanager, ExitStack
from datetime import datetime, timedelta
import os
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import cv2
import numpy as np

from test_helpers import ServiceCase
from app.ml import face_analysis as engine
from app.schemas.api_models import OBSERVATION_ONLY_POINT_FIELDS


@contextmanager
def scene(pose=(0, 45, 0, "Looking Right"), gaze=0.9, mouth=0.3, foreground=1, background=0, objects=None):
    face = SimpleNamespace(landmark=[SimpleNamespace(x=0.5, y=0.5, z=0) for _ in range(478)])
    front = [(face, (10 + i * 50, 20, 50 + i * 50, 70)) for i in range(foreground)]
    back = [(face, (150 + i * 20, 0, 160 + i * 20, 10)) for i in range(background)]
    with ExitStack() as stack:
        mesh = stack.enter_context(patch.object(engine, "_face_mesh"))
        mesh.process.return_value = SimpleNamespace(multi_face_landmarks=[face] * (foreground + background))
        for name, value in (("_partition_faces", (front, back)), ("extract_face_embedding", [0.1] * 272),
                            ("compare_embeddings", 0.95), ("_estimate_head_pose", pose),
                            ("_estimate_gaze", gaze), ("_estimate_vertical_gaze", 0.8), ("_estimate_mar", mouth)):
            stack.enter_context(patch.object(engine, name, return_value=value))
        stack.enter_context(patch.dict(os.environ, {"ENABLE_PHONE_DETECTION": "true" if objects else "false"}))
        if objects:
            stack.enter_context(patch("app.ml.object_detection.detect_prohibited_objects", return_value=objects))
        yield


class ContextRuleTests(unittest.TestCase):
    image = np.full((100, 220, 3), 128, dtype=np.uint8)

    def analyze(self, **kwargs):
        return engine.analyze_session_frame(self.image, [0.1] * 272, kwargs.pop("look_away_since", None),
                                            kwargs.pop("times", {}), kwargs.pop("now", datetime.utcnow()),
                                            scoring_config=kwargs.pop("config", None))

    def test_long_writing_and_all_head_directions_never_score_even_with_legacy_overrides(self):
        now = datetime.utcnow()
        legacy = {key: 999 for key in OBSERVATION_ONLY_POINT_FIELDS}
        for permission in (True, False):
            for pose in ((25, 0, 0, "Looking Down"), (0, 65, 0, "Looking Right"),
                         (0, -65, 0, "Looking Left"), (-40, 0, 0, "Looking Up"),
                         (0, 0, 40, "Head Tilted Right"), (0, 0, -40, "Head Tilted Left")):
                with self.subTest(permission=permission, pose=pose), scene(pose=pose):
                    result = self.analyze(now=now, look_away_since=now - timedelta(minutes=20),
                                          config={**legacy, "allow_scratch_paper": permission, "scratch_paper_grace_seconds": 2})
                    self.assertEqual(result["triggered_events"], [])
                    self.assertEqual(result["concentration_status"], "Not Assessed")
                    self.assertIsNone(result["spoken_warning"])
                    self.assertEqual(result["writing_permitted"], permission)
                    self.assertEqual(result["mouth_status"], "Mouth Movement Observed")
                    self.assertEqual(len([o for o in result["observations"] if o["event_type"] == "observation_head_orientation"]), 1)
                    self.assertFalse(any(o["event_type"] == "observation_gaze_direction" for o in result["observations"]))

    def test_gaze_alone_is_a_neutral_observation(self):
        with scene(pose=(0, 0, 0, "Straight"), mouth=0):
            result = self.analyze()
        self.assertEqual(result["triggered_events"], [])
        self.assertEqual([o["event_type"] for o in result["observations"]], ["observation_gaze_direction"])
        self.assertIsNone(result["spoken_warning"])

    def test_shared_room_people_are_not_assumed_to_be_lecturers_or_collaborators(self):
        with scene(foreground=2, background=1):
            result = self.analyze()
        self.assertFalse(result["supervisor_present"])
        self.assertEqual(result["additional_person_count"], 2)
        self.assertEqual(result["background_person_count"], 1)
        self.assertEqual(result["triggered_events"], [])
        self.assertIn("observation_additional_people", [o["event_type"] for o in result["observations"]])
        self.assertIsNone(result["spoken_warning"])

    def test_individual_room_reports_additional_people_without_guessing_their_role(self):
        with scene(background=1):
            result = self.analyze(config={"shared_exam_room": False})
        self.assertEqual([e[0] for e in result["triggered_events"]], ["multiple_faces"])
        self.assertIn("unconfirmed", result["triggered_events"][0][1])
        self.assertFalse(result["supervisor_present"])

    def test_shared_room_never_suppresses_candidate_phone_signal(self):
        objects = {"phone_detected": True, "book_detected": False}
        with scene(foreground=2, background=1, objects=objects):
            result = self.analyze()
        self.assertEqual([e[0] for e in result["triggered_events"]], ["phone_detected"])
        self.assertEqual(result["triggered_events"][0][2], 10)

    def test_book_policy_and_zero_point_signals_preserve_observations(self):
        objects = {"phone_detected": False, "book_detected": True}
        with scene(objects=objects):
            allowed = self.analyze(config={"allow_books": True})
            restricted = self.analyze(config={"allow_books": False, "book_detected_points": 0})
        self.assertEqual(allowed["triggered_events"], [])
        self.assertIn("observation_permitted_book", [o["event_type"] for o in allowed["observations"]])
        self.assertEqual(restricted["triggered_events"], [("book_detected", "Book Detected Near Candidate; Check Exam Rules", 0)])

    def test_observations_are_sampled_but_present_in_every_frame_response(self):
        now, times = datetime.utcnow(), {}
        with scene():
            first = self.analyze(times=times, now=now)
            second = self.analyze(times=times, now=now + timedelta(seconds=3))
            later = self.analyze(times=times, now=now + timedelta(seconds=30))
        self.assertTrue(first["observation_events"])
        self.assertEqual(second["observation_events"], [])
        self.assertEqual(first["observations"], second["observations"])
        self.assertTrue(later["observation_events"])
        self.assertTrue(all(e[2] == 0 for e in later["observation_events"]))


class ObservationApiTests(ServiceCase):
    def test_neutral_observations_have_evidence_without_points_or_review_escalation(self):
        session = self.create(scoring_config={"head_pose_points": 999, "talking_points": 999})
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        _, image = cv2.imencode(".jpg", ContextRuleTests.image)
        with scene(background=1):
            responses = []
            for _ in range(2):
                challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
                response = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": challenge},
                                            files={"frame": ("writing.jpg", image.tobytes(), "image/jpeg")})
                self.assertEqual(response.status_code, 200, response.text)
                responses.append(response.json())
        self.assertTrue(responses[0]["observations_recorded"])
        self.assertFalse(responses[1]["observations_recorded"])
        self.assertTrue(responses[1]["observations"])
        self.assertEqual(responses[1]["events_triggered"], [])
        self.assertEqual(responses[1]["suspicious_score"], 0)
        self.assertFalse(responses[1]["review_required"])
        self.assertIsNone(responses[1]["spoken_warning"])
        detail = self.client.get(path, headers=auth).json()
        self.assertEqual(detail["concentration_status"], "Not Assessed")
        self.assertEqual(detail["event_count"], 3)
        for event in detail["events"]:
            self.assertEqual(event["category"], "observation")
            self.assertEqual(event["points"], 0)
            self.assertTrue(event["snapshot_url"])
        event = detail["events"][0]
        self.assertEqual(self.client.get(event["snapshot_url"], headers=auth).status_code, 200)
        scored = self.client.patch(f"{path}/events/{event['id']}", headers=self.admin,
                                   json={"points": 5, "reason": "Attempt to score neutral movement"})
        self.assertEqual(scored.status_code, 422)
        config = self.client.put(path + "/scoring-config", headers=self.admin, json={"looking_away_points": 999}).json()
        for key in OBSERVATION_ONLY_POINT_FIELDS:
            self.assertEqual(config[key], 0)
        spoofed = self.client.post(path + "/manual-offense", headers=self.admin,
                                  json={"event_type": "observation_head_orientation", "description": "Scored movement", "points": 5})
        self.assertEqual(spoofed.status_code, 422)

    def test_room_and_material_policy_can_be_configured_per_session(self):
        session = self.create(scoring_config={"shared_exam_room": False, "allow_books": True})
        response = self.client.put(f"/sessions/{session['session_id']}/scoring-config", headers=self.admin,
                                   json={"shared_exam_room": True, "allow_scratch_paper": True})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()["shared_exam_room"])
        self.assertTrue(response.json()["allow_books"])
        self.assertTrue(response.json()["allow_scratch_paper"])
