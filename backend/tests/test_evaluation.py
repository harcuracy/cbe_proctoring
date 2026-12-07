import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import cv2
import numpy as np
from test_helpers import ServiceCase


class EvaluationTests(unittest.TestCase):
    def test_evaluator_runs_real_dark_frame_and_reports_missing_denominators(self):
        with tempfile.TemporaryDirectory(prefix="detector-eval-") as directory:
            root = Path(directory)
            cv2.imwrite(str(root / "dark.jpg"), np.zeros((48, 64, 3), dtype=np.uint8))
            (root / "manifest.json").write_text(json.dumps({"samples": [{"image": "dark.jpg", "labels": {"face_count": 0, "camera_obstructed": True, "phone_detected": False}}]}), encoding="utf-8")
            result = subprocess.run([sys.executable, "scripts/evaluate_ai.py", str(root / "manifest.json"), "--output", str(root / "evaluation.json")], capture_output=True, text=True, timeout=60)
            self.assertEqual(result.returncode, 0, result.stderr)
            report = json.loads((root / "evaluation.json").read_text())
            self.assertEqual(report["binary_metrics"]["all/camera_obstructed"]["tp"], 1)
            self.assertIsNone(report["binary_metrics"]["all/phone_detected"]["precision"])
            self.assertEqual(report["categorical_metrics"]["all/face_count"]["accuracy"], 1)
            self.assertNotIn("dark.jpg", (root / "evaluation.json").read_text())
