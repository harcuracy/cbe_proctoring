"""QR redemption, camera-only scope, encrypted evidence and server-enforced gates."""
from datetime import timedelta
import json
import secrets
import uuid
from urllib.parse import parse_qs, urlsplit
from unittest.mock import patch

import cv2
import numpy as np

from test_helpers import ServiceCase
import test_exam_delivery as delivery
from app.api.attempt_api import now, expire_attempts
from app.core.database import SessionLocal
from app.models.data_models import CourseExamAttempt, ProctorSession, SecondCamera, VlmReview
from app.core.evidence_storage import decrypt
from app.api.second_camera_api import ice_servers

_, JPEG = cv2.imencode('.jpg', np.full((200, 300, 3), 128, dtype=np.uint8))


class SecondCameraTests(ServiceCase):
    def setUp(self):
        delivery.ExamDeliveryTests.setUp(self)
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued['attempt_id'])
            attempt.policy_json = json.dumps({**json.loads(attempt.policy_json), 'second_camera_required': True})
            db.commit()
        self.root = self.base + '/second-camera'

    def pair(self):
        response = self.client.post(self.root + '/pair', headers=self.headers, json={'client_id': self.client_id})
        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        self.pair_id = result['pair_id']
        self.code = parse_qs(urlsplit(result['camera_path']).fragment)['code'][0]
        self.phone = '/second-cameras/' + self.pair_id
        return result

    def claim(self):
        self.claim_payload = {'code': self.code, 'claim_id': secrets.token_urlsafe(32)}
        response = self.client.post(self.phone + '/claim', json=self.claim_payload)
        self.assertEqual(response.status_code, 200, response.text)
        self.camera_headers = {'X-Camera-Token': response.json()['camera_token']}
        return response.json()

    def upload(self, challenge=None, image=JPEG.tobytes()):
        if challenge is None:
            response = self.client.post(self.phone + '/challenge', headers=self.camera_headers)
            self.assertEqual(response.status_code, 200, response.text)
            challenge = response.json()['challenge']
        return self.client.post(self.phone + '/frame', headers={**self.camera_headers, 'X-Camera-Challenge': challenge},
            files={'frame': ('phone.jpg', image, 'image/jpeg')})

    def connected(self):
        self.pair(); self.claim()
        self.assertEqual(self.upload().status_code, 200)
        response = self.client.post(self.root + '/confirm', headers=self.headers, json={'client_id': self.client_id})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertTrue(response.json()['connected'])
        delivery.ExamDeliveryTests.ready_camera(self)

    def start(self):
        response = self.client.post(self.base + '/start', headers=self.headers, json=self.monitor)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_required_camera_needs_fresh_image_and_explicit_laptop_confirmation(self):
        delivery.ExamDeliveryTests.ready_camera(self)
        self.assertEqual(self.client.post(self.base + '/start', headers=self.headers, json=self.monitor).status_code, 422)
        self.assertEqual(self.client.get(self.root, headers=self.headers).json()['status'], 'not_paired')
        self.pair(); self.claim()
        self.assertEqual(self.client.post(self.root + '/confirm', headers=self.headers, json={'client_id': self.client_id}).status_code, 409)
        self.assertEqual(self.upload().status_code, 200)
        self.assertEqual(self.client.post(self.base + '/start', headers=self.headers, json=self.monitor).status_code, 422)
        self.assertEqual(self.client.post(self.root + '/confirm', headers=self.headers, json={'client_id': str(uuid.uuid4())}).status_code, 409)
        self.assertEqual(self.client.post(self.root + '/confirm', headers=self.headers, json={'client_id': self.client_id}).status_code, 200)
        self.assertEqual(self.client.post(self.base + '/start', headers=self.headers, json={**self.monitor, 'client_id': str(uuid.uuid4())}).status_code, 422)
        self.assertEqual(self.start()['status'], 'active')
        with SessionLocal() as db:
            self.assertEqual(db.query(VlmReview).filter_by(session_id=self.issued['session_id']).count(), 0)
            self.assertEqual(db.get(ProctorSession, self.issued['session_id']).face_count, 1)

    def test_single_use_redemption_retry_and_camera_token_cannot_access_exam(self):
        self.pair()
        self.assertEqual(self.client.post(self.phone + '/claim', json={'code': 'x' * 43, 'claim_id': 'y' * 43}).status_code, 401)
        claimed = self.claim()
        self.assertEqual(self.client.post(self.phone + '/claim', json=self.claim_payload).json()['camera_token'], claimed['camera_token'])
        self.assertEqual(self.client.post(self.phone + '/claim', json={**self.claim_payload, 'claim_id': 'z' * 43}).status_code, 409)
        self.assertEqual(self.client.get(self.base, headers={'X-Session-Token': claimed['camera_token']}).status_code, 401)
        self.assertEqual(self.client.get(self.base, headers=self.camera_headers).status_code, 401)
        self.assertEqual(self.client.get(self.phone).status_code, 401)
        self.assertEqual(self.client.get(self.phone, headers=self.headers).status_code, 401)
        with SessionLocal() as db:
            row = db.get(SecondCamera, self.pair_id)
            self.assertNotIn(claimed['camera_token'], row.token_encrypted)
            self.assertNotEqual(row.code_hash, self.code)

    def test_qr_expiry_rotation_revocation_and_session_token_rotation(self):
        self.pair()
        with SessionLocal() as db:
            db.get(SecondCamera, self.pair_id).code_expires_at = now() - timedelta(seconds=1)
            db.commit()
        self.assertEqual(self.client.post(self.phone + '/claim', json={'code': self.code, 'claim_id': 'c' * 43}).status_code, 401)
        old_phone = self.phone
        self.pair(); self.claim()
        self.assertEqual(self.client.get(old_phone, headers=self.camera_headers).status_code, 404)
        rotated = self.client.post(f"/sessions/{self.issued['session_id']}/rotate-token", headers=self.admin)
        self.assertEqual(rotated.status_code, 200)
        self.assertEqual(self.client.get(self.phone, headers=self.camera_headers).status_code, 401)
        self.headers = {'X-Session-Token': rotated.json()['session_token']}
        self.pair(); self.claim()
        self.assertEqual(self.client.post(self.root + '/revoke', headers=self.headers).status_code, 200)
        self.assertEqual(self.client.get(self.phone, headers=self.camera_headers).status_code, 401)

    def test_frame_challenges_replay_invalid_images_and_scoped_encrypted_snapshot(self):
        self.pair(); self.claim()
        challenge = self.client.post(self.phone + '/challenge', headers=self.camera_headers).json()['challenge']
        self.assertEqual(self.upload(challenge, b'not an image').status_code, 400)
        challenge = self.client.post(self.phone + '/challenge', headers=self.camera_headers).json()['challenge']
        self.assertEqual(self.upload(challenge).status_code, 200)
        self.assertEqual(self.upload(challenge).status_code, 409)
        self.assertEqual(self.client.get(self.root + '/frame', headers=self.other_admin).status_code, 404)
        self.assertEqual(self.client.get(self.root + '/frame', headers=self.camera_headers).status_code, 401)
        for headers in (self.admin, self.headers):
            snapshot = self.client.get(self.root + '/frame', headers=headers)
            self.assertEqual(snapshot.status_code, 200)
            self.assertEqual(snapshot.headers['content-type'], 'image/jpeg')
        with SessionLocal() as db:
            row = db.get(SecondCamera, self.pair_id)
            self.assertFalse(row.image_encrypted.encode().startswith(b'\xff\xd8'))
            self.assertTrue(decrypt(row.image_encrypted.encode()).startswith(b'\xff\xd8'))
            session = db.get(ProctorSession, self.issued['session_id'])
            self.assertIsNone(session.last_frame_at)
            self.assertEqual(session.suspicious_score, 0)

    def test_signaling_is_bounded_encrypted_and_role_separated(self):
        self.pair(); self.claim()
        offer = {'type': 'offer', 'sdp': 'v=0\r\no=private-local-network\r\n'}
        answer = {'type': 'answer', 'sdp': 'v=0\r\no=private-receiver-network\r\n'}
        self.assertEqual(self.client.post(self.phone + '/offer', headers=self.camera_headers, json=offer).status_code, 200)
        self.assertEqual(self.client.get(self.root, headers=self.headers).json()['offer'], offer)
        self.assertEqual(self.client.post(self.root + '/answer', headers=self.camera_headers, json=answer).status_code, 401)
        self.assertEqual(self.client.post(self.root + '/answer', headers=self.headers, json=answer).status_code, 200)
        self.assertEqual(self.client.get(self.phone, headers=self.camera_headers).json()['answer'], answer)
        self.assertEqual(self.client.post(self.phone + '/offer', headers=self.camera_headers, json=answer).status_code, 422)
        self.assertEqual(self.client.post(self.phone + '/offer', headers=self.camera_headers, json={**offer, 'sdp': 'x'*32001}).status_code, 422)
        with SessionLocal() as db:
            self.assertNotIn('private-local-network', db.get(SecondCamera, self.pair_id).offer_encrypted)
        self.assertEqual(self.client.post(self.phone + '/disconnect', headers=self.camera_headers).status_code, 200)
        self.assertEqual(self.client.get(self.phone, headers=self.camera_headers).status_code, 401)

    def test_missing_phone_blocks_saving_and_existing_monitoring_watchdog_closes(self):
        self.connected(); self.start()
        with SessionLocal() as db:
            db.get(SecondCamera, self.pair_id).last_frame_at = now() - timedelta(seconds=16)
            db.commit()
        payload = {'client_id': self.client_id, 'answer_revision': 1, 'answers': {'q1': 0}}
        self.assertEqual(self.client.put(self.base + '/answers', headers=self.headers, json=payload).status_code, 409)
        self.assertEqual(self.client.post(self.base + '/heartbeat', headers=self.headers, json=self.monitor).status_code, 200)
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued['attempt_id'])
            self.assertIsNotNone(attempt.unhealthy_since)
            attempt.unhealthy_since = now() - timedelta(seconds=16)
            db.commit(); expire_attempts(db)
        self.assertEqual(self.client.get(self.base, headers=self.headers).json()['ended_reason'], 'monitoring_requirements_lost')
        self.assertEqual(self.client.get(self.phone, headers=self.camera_headers).status_code, 401)
        self.assertEqual(self.client.get(self.root + '/frame', headers=self.admin).status_code, 200)

    def test_session_delete_cascades_phone_credentials_and_images(self):
        self.connected()
        self.client.delete(f"/sessions/{self.issued['session_id']}?reason=Synthetic%20camera%20cleanup", headers=self.admin)
        with SessionLocal() as db:
            self.assertIsNone(db.get(SecondCamera, self.pair_id))

    def test_rate_limit_and_ephemeral_turn_credentials_do_not_expose_secret(self):
        with patch('app.api.second_camera_api.allowed', return_value=False):
            response = self.client.post(self.root + '/pair', headers=self.headers, json={'client_id': self.client_id})
        self.assertEqual(response.status_code, 429)
        with patch.dict('os.environ', {'SECOND_CAMERA_TURN_URLS': 'turns:relay.example:5349', 'SECOND_CAMERA_TURN_SECRET': 'private-turn-secret'}):
            ice = ice_servers('a' * 32)
        self.assertEqual(ice[1]['urls'], ['turns:relay.example:5349'])
        self.assertNotIn('private-turn-secret', json.dumps(ice))

    def test_second_camera_yolo_proposals_policy_gates_and_pipelined_challenge(self):
        fake_hits = {'phone_detected': True, 'book_detected': True, 'person_count': 2}
        self.pair(); self.claim()
        # Preflight upload while attempt is still ready never creates proposals.
        with (
            patch.dict('os.environ', {'ENABLE_PHONE_DETECTION': 'true'}),
            patch('app.api.second_camera_api.detect_second_camera_objects', return_value=fake_hits) as detector,
        ):
            preflight = self.upload()
        self.assertEqual(preflight.status_code, 200, preflight.text)
        detector.assert_not_called()
        next_challenge = preflight.json()['next_challenge']
        self.assertTrue(next_challenge)
        self.assertEqual(self.client.get(f"/sessions/{self.issued['session_id']}/visual-proposals", headers=self.admin).json(), [])

        self.assertEqual(self.client.post(self.root + '/confirm', headers=self.headers, json={'client_id': self.client_id}).status_code, 200)
        delivery.ExamDeliveryTests.ready_camera(self)
        self.start()
        session_path = f"/sessions/{self.issued['session_id']}"
        self.assertEqual(
            self.client.put(session_path + '/scoring-config', headers=self.admin, json={'allow_books': True, 'shared_exam_room': True}).status_code,
            200,
        )

        # Active exam upload reuses pipelined challenge without calling /challenge.
        with (
            patch.dict('os.environ', {'ENABLE_PHONE_DETECTION': 'true'}),
            patch('app.api.second_camera_api.detect_second_camera_objects', return_value=fake_hits),
        ):
            active_first = self.upload(challenge=next_challenge)
        self.assertEqual(active_first.status_code, 200, active_first.text)
        body1 = active_first.json()
        self.assertEqual([item['event_type'] for item in body1['visual_proposals']], ['phone_detected'])
        third_challenge = body1['next_challenge']
        self.assertNotEqual(third_challenge, next_challenge)
        # Replaying the consumed challenge fails with 409.
        self.assertEqual(self.upload(challenge=next_challenge).status_code, 409)

        # Disallowing books and shared exam rooms adds book_detected and multiple_faces proposals.
        self.assertEqual(
            self.client.put(session_path + '/scoring-config', headers=self.admin, json={'allow_books': False, 'shared_exam_room': False}).status_code,
            200,
        )
        with (
            patch.dict('os.environ', {'ENABLE_PHONE_DETECTION': 'true'}),
            patch('app.api.second_camera_api.detect_second_camera_objects', return_value=fake_hits),
        ):
            active_second = self.upload(challenge=third_challenge)
        self.assertEqual(active_second.status_code, 200, active_second.text)
        proposals = self.client.get(session_path + '/visual-proposals', headers=self.admin).json()
        self.assertEqual({item['event_type'] for item in proposals}, {'phone_detected', 'book_detected', 'multiple_faces'})
        for item in proposals:
            snapshot = self.client.get(item['snapshot_url'], headers=self.admin)
            self.assertEqual(snapshot.status_code, 200)
            self.assertTrue(snapshot.content.startswith(b'\xff\xd8'))
        with SessionLocal() as db:
            self.assertEqual(db.get(ProctorSession, self.issued['session_id']).suspicious_score, 0)
