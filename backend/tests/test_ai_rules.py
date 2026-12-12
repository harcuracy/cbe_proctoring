from datetime import datetime
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from test_helpers import ServiceCase
from app.ml import face_analysis as engine


class AiRuleTests(unittest.TestCase):
    def test_no_face_is_never_identity_verified(self):
        with patch.object(engine, "_face_mesh") as mesh:
            mesh.process.return_value = SimpleNamespace(multi_face_landmarks=[])
            result = engine.analyze_session_frame(np.zeros((48, 64, 3), dtype=np.uint8), None, None, {}, datetime.utcnow())
        self.assertEqual(result["face_count"], 0)
        self.assertFalse(result["identity_verified"])
        self.assertIsNone(result["auto_enrolled_embedding"])

    def test_single_face_does_not_auto_enroll(self):
        face = SimpleNamespace(landmark=[SimpleNamespace(x=0.5, y=0.5, z=0) for _ in range(478)])
        with patch.object(engine, "_face_mesh") as mesh, patch.object(engine, "_partition_faces", return_value=([(face, (10, 10, 50, 40))], [])), patch.object(engine, "extract_face_embedding", return_value=[0.1] * 272), patch.object(engine, "_estimate_head_pose", return_value=(0, 0, 0, "Straight")), patch.object(engine, "_estimate_gaze", return_value=0.5), patch.object(engine, "_estimate_vertical_gaze", return_value=0.5), patch.object(engine, "_estimate_mar", return_value=0):
            mesh.process.return_value = SimpleNamespace(multi_face_landmarks=[face])
            result = engine.analyze_session_frame(np.zeros((48, 64, 3), dtype=np.uint8), None, None, {}, datetime.utcnow())
        self.assertFalse(result["identity_verified"])
        self.assertIsNone(result["auto_enrolled_embedding"])

    def test_laptops_are_ignored_while_phone_and_book_detection_remain(self):
        from app.ml import object_detection as object_detector
        class Box:
            def __init__(self, class_id, coords):
                self.cls = [class_id]
                self.conf = [0.9]
                self.xyxy = [np.array(coords)]
        image = np.zeros((480, 640, 3), dtype=np.uint8)
        with patch.object(object_detector, "_get_model") as model:
            laptops = [Box(63, (100, 200, 250, 400)), Box(63, (300, 200, 500, 400))]
            model.return_value.return_value = [SimpleNamespace(boxes=laptops)]
            self.assertEqual(object_detector.detect_prohibited_objects(image),
                             {"phone_detected": False, "book_detected": False})
            model.return_value.return_value = [SimpleNamespace(boxes=laptops +
                [Box(67, (100, 200, 250, 400)), Box(73, (300, 200, 500, 400))])]
            self.assertEqual(object_detector.detect_prohibited_objects(image),
                             {"phone_detected": True, "book_detected": True})
