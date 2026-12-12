"""Local glasses inference, unknown results and organization-owned policy review."""
import asyncio
import math
import os
from pathlib import Path
import tempfile
from unittest.mock import Mock, patch
import unittest

import cv2
import numpy as np
import torch

from test_helpers import ServiceCase
from test_context_rules import scene
from test_vlm import CONFIG
from app.ml import glasses_detection as detector, face_analysis
from app.core.database import SessionLocal
from app.models.data_models import VlmReview, VlmFrame, VisualProposal
from app.services.vlm_jobs import process_one

IMAGE = np.full((180, 220, 3), 128, dtype=np.uint8)


class GlassesModelTests(unittest.TestCase):
    def test_bundled_weights_load_safely_and_real_cpu_inference_is_finite(self):
        with patch.dict(os.environ, {'ENABLE_GLASSES_DETECTION': 'true'}):
            model = detector._get_model()
            self.assertFalse(model.training)
            with torch.inference_mode():
                output = model(detector._tensor(IMAGE))
            self.assertEqual(tuple(output.shape), (1, 1))
            self.assertTrue(torch.isfinite(output).all())

    def test_checksum_and_local_path_are_enforced(self):
        with patch.dict(os.environ, {'GLASSES_SHA256': '0' * 64}):
            with self.assertRaisesRegex(RuntimeError, 'checksum'):
                detector.model_path()
        with tempfile.TemporaryDirectory() as folder:
            outside = Path(folder) / 'external.pth'
            outside.write_bytes(b'untrusted')
            with patch.dict(os.environ, {'GLASSES_MODEL': str(outside)}):
                with self.assertRaisesRegex(RuntimeError, 'local file'):
                    detector.model_path()

    def test_disabled_missing_small_and_offscreen_faces_do_not_run_model(self):
        with patch('app.ml.glasses_detection._get_model') as model:
            with patch.dict(os.environ, {'ENABLE_GLASSES_DETECTION': 'false'}):
                self.assertEqual(detector.detect_glasses(IMAGE, (0, 0, 100, 100))['glasses_detection_status'], 'disabled')
            with patch.dict(os.environ, {'ENABLE_GLASSES_DETECTION': 'true'}):
                for box, status in ((None, 'no_face'), ((0, 0, 30, 30), 'insufficient_face'), ((300, 300, 400, 400), 'insufficient_face')):
                    answer = detector.detect_glasses(IMAGE, box)
                    self.assertIsNone(answer['glasses_detected'])
                    self.assertEqual(answer['glasses_detection_status'], status)
            model.assert_not_called()

    def test_rgb_preprocessing_matches_upstream_normalization(self):
        crop = np.full((70, 80, 3), (0, 0, 255), dtype=np.uint8)
        tensor = detector._tensor(crop)
        self.assertEqual(tuple(tensor.shape), (1, 3, 256, 256))
        self.assertAlmostEqual(tensor[0, 0, 0, 0].item(), (1 - .485) / .229, places=5)
        self.assertAlmostEqual(tensor[0, 2, 0, 0].item(), -.406 / .225, places=5)

    def test_uncertain_invalid_and_failed_inference_cannot_be_positive(self):
        with patch.dict(os.environ, {'ENABLE_GLASSES_DETECTION': 'true'}):
            for logit, status, detected in ((10., 'detected', True), (-10., 'not_detected', False), (0., 'uncertain', None), (math.nan, 'unavailable', None)):
                with patch('app.ml.glasses_detection._get_model', return_value=Mock(return_value=torch.tensor([[logit]]))):
                    answer = detector.detect_glasses(IMAGE, (0, 0, 150, 150))
                    self.assertEqual(answer['glasses_detection_status'], status)
                    self.assertIs(answer['glasses_detected'], detected)
            with patch('app.ml.glasses_detection._get_model', side_effect=RuntimeError('failure')):
                self.assertEqual(detector.detect_glasses(IMAGE, (0, 0, 150, 150))['glasses_detection_status'], 'unavailable')


class GlassesPolicyTests(ServiceCase):
    def setUp(self):
        # Job claims are global: isolate synthetic work from other test modules.
        with SessionLocal() as db:
            db.query(VisualProposal).delete(synchronize_session=False)
            db.query(VlmReview).delete(synchronize_session=False)
            db.query(VlmFrame).delete(synchronize_session=False)
            db.commit()

    def upload(self, session, result=None):
        _, jpeg = cv2.imencode('.jpg', IMAGE)
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        challenge = self.client.post(path + '/frame-challenge', headers=auth).json()['challenge']
        with scene(pose=(0, 0, 0, 'Straight'), gaze=.5, mouth=0), patch('app.ml.glasses_detection.detect_glasses',
            return_value=result or detector.result('detected', True, .95)) as model, patch('app.services.vlm_jobs.settings', return_value=CONFIG):
            response = self.client.post(path + '/analyze-frame', headers={**auth, 'X-Frame-Challenge': challenge},
                files={'frame': ('synthetic.jpg', jpeg.tobytes(), 'image/jpeg')})
        self.assertEqual(response.status_code, 200, response.text)
        return response.json(), model

    def test_allowed_glasses_are_zero_point_observations_and_can_be_disabled(self):
        session = self.create()
        answer, model = self.upload(session)
        self.assertTrue(answer['glasses_detected'])
        self.assertEqual(model.call_args.args[1], (10, 20, 50, 70))
        self.assertEqual(answer['suspicious_score'], 0)
        self.assertEqual(answer['visual_proposals'], [])
        self.assertIn('observation_glasses', [x['event_type'] for x in answer['observations']])
        self.assertIsNone(answer['vlm_review_id'])
        self.client.put(f"/sessions/{session['session_id']}/scoring-config", headers=self.admin, json={'glasses_monitoring_enabled': False})
        disabled, model = self.upload(session)
        model.assert_not_called()
        self.assertEqual(disabled['glasses_detection_status'], 'disabled')
        self.assertIsNone(disabled['glasses_detected'])

    def test_restricted_glasses_require_human_review_without_ai_and_points_are_idempotent(self):
        session = self.create(scoring_config={'allow_glasses': False, 'glasses_detected_points': 7})
        first, _ = self.upload(session)
        proposal = first['visual_proposals'][0]
        self.assertEqual(proposal['status'], 'human_required')
        self.assertEqual(proposal['event_type'], 'glasses_detected')
        self.assertEqual(first['suspicious_score'], 0)
        self.assertFalse(asyncio.run(process_one(CONFIG)))
        with SessionLocal() as db:
            self.assertEqual(db.query(VlmReview).filter_by(session_id=session['session_id']).count(), 0)
        path = f"/sessions/{session['session_id']}/visual-proposals/{proposal['id']}/review"
        body = {'decision': 'accept', 'reason': 'Human reviewed synthetic glasses evidence and institution rules'}
        self.assertIn(self.client.post(path, headers=self.token(session), json=body).status_code, (401, 403))
        self.assertEqual(self.client.post(path, headers=self.other_admin, json=body).status_code, 404)
        for _ in range(2):
            self.assertEqual(self.client.post(path, headers=self.admin, json=body).status_code, 200)
        self.assertEqual(self.client.get(f"/sessions/{session['session_id']}", headers=self.admin).json()['suspicious_score'], 7)
        self.client.put(f"/sessions/{session['session_id']}/scoring-config", headers=self.admin, json={'allow_glasses': True})
        self.assertEqual(self.client.post(path, headers=self.admin, json=body).status_code, 409)

    def test_uncertainty_stays_unscored_and_organization_defaults_are_tenant_scoped(self):
        path = '/sessions/scoring-config'
        previous = self.client.get(path, headers=self.admin).json()
        fields = ('allow_glasses', 'glasses_monitoring_enabled', 'glasses_detected_points')
        try:
            updated = self.client.put(path, headers=self.admin,
                json={'allow_glasses': False, 'glasses_monitoring_enabled': True, 'glasses_detected_points': 9})
            self.assertEqual(updated.status_code, 200)
            self.assertTrue(self.client.get(path, headers=self.other_admin).json()['allow_glasses'])
            answer, _ = self.upload(self.create(), detector.result('uncertain', None, .55))
            self.assertEqual(answer['visual_proposals'], [])
            self.assertEqual(answer['suspicious_score'], 0)
        finally:
            self.client.put(path, headers=self.admin, json={key: previous[key] for key in fields})
