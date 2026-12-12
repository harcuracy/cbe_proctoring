"""Scoped delivery, immutable policy, server-side deadlines and monitoring closure."""
import asyncio
from datetime import timedelta
import uuid

from test_helpers import ServiceCase
from test_exam_generation import CONFIG, REQUEST, RESULT
from unittest.mock import AsyncMock, patch
import json

from app.api.attempt_api import expire_attempts, now
from app.core.database import SessionLocal
from app.models.data_models import CourseExamAttempt, ProctorSession, StoredCourseExam
from app.services.exam_generation import ExamRequest, generate_exam
from app.api.knowledge_api import opened, sealed


class ExamDeliveryTests(ServiceCase):
    def setUp(self):
        with patch('app.services.exam_generation.complete_json', new=AsyncMock(return_value=json.dumps(RESULT))):
            assignment = asyncio.run(generate_exam(CONFIG, ExamRequest.model_validate({**REQUEST, 'candidate_id': uuid.uuid4().hex})))
        self.exam_id = assignment.exam.exam_id
        with SessionLocal() as db:
            db.add(StoredCourseExam(exam_id=self.exam_id, organization_id='default', candidate_id=assignment.candidate_id,
                payload_encrypted=sealed({'assignment': assignment.model_dump(), 'sources': []})))
            db.commit()
        self.payload = {'exam_id': self.exam_id, 'candidate_name': 'Candidate', 'privacy_notice_version': 'v1',
            'lawful_basis_reference': 'institution-approved-policy', 'policy': {'voice_monitoring': True,
            'voice_warning_limit': 2, 'focus_warning_limit': 2, 'end_on_voice_limit': True}}
        response = self.client.post('/exam-attempts', headers=self.admin, json=self.payload)
        self.assertEqual(response.status_code, 201, response.text)
        self.issued = response.json()
        self.base = '/exam-attempts/' + self.issued['attempt_id']
        self.headers = {'X-Session-Token': self.issued['session_token']}
        self.client_id = str(uuid.uuid4())
        self.monitor = dict(client_id=self.client_id, desktop=True, camera=True, microphone=True,
            fullscreen=True, visible=True, voice_monitor_ready=True)

    def ready_camera(self):
        with SessionLocal() as db:
            row = db.get(ProctorSession, self.issued['session_id'])
            row.last_frame_at, row.face_count = now(), 1
            db.commit()

    def start(self):
        self.ready_camera()
        response = self.client.post(self.base + '/start', headers=self.headers, json=self.monitor)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def signal(self, kind='voice_activity', event_id=None):
        return self.client.post(self.base + '/signals', headers=self.headers,
            json={'client_id': self.client_id, 'event_id': event_id or str(uuid.uuid4()), 'kind': kind})

    def answer(self, revision=1, answers=None, suffix='/answers'):
        return self.client.request('POST' if suffix == '/submit' else 'PUT', self.base + suffix, headers=self.headers,
            json={'client_id': self.client_id, 'answer_revision': revision, 'answers': answers or {'q1': 0}})

    def test_preflight_gates_questions_and_tokens_and_single_issue(self):
        before = self.client.get(self.base, headers=self.headers).json()
        self.assertIsNone(before['exam'])
        self.assertEqual(before['status'], 'ready')
        self.assertEqual(self.client.get(self.base).status_code, 401)
        self.assertEqual(self.client.get(self.base, headers=self.other_admin).status_code, 404)
        self.assertEqual(self.client.post('/exam-attempts', headers=self.admin, json=self.payload).status_code, 409)
        self.assertEqual(self.client.post('/exam-attempts', headers=self.headers, json=self.payload).status_code, 401)
        for field in ('desktop', 'camera', 'microphone', 'fullscreen', 'visible', 'voice_monitor_ready'):
            self.assertEqual(self.client.post(self.base + '/start', headers=self.headers, json={**self.monitor, field: False}).status_code, 422)
        self.assertEqual(self.client.post(self.base + '/start', headers=self.headers, json=self.monitor).status_code, 422)
        self.ready_camera()
        self.assertEqual(self.client.post(self.base + '/start', headers={**self.headers, 'User-Agent': 'Android Mobile'}, json=self.monitor).status_code, 422)
        started = self.start()
        self.assertIsNotNone(started['exam'])
        self.assertNotIn('answer_key', json.dumps(started))
        self.assertNotIn('correct_option_index', json.dumps(started))
        again = self.client.post(self.base + '/start', headers=self.headers, json=self.monitor).json()
        self.assertEqual(started['deadline'], again['deadline'])
        self.assertEqual(self.client.post(self.base + '/start', headers=self.headers, json={**self.monitor, 'client_id': str(uuid.uuid4())}).status_code, 409)

    def test_voice_limit_is_durable_deduplicated_and_does_not_assign_failure(self):
        self.start()
        self.assertEqual(self.answer().status_code, 200)
        event_id = str(uuid.uuid4())
        self.assertEqual(self.signal(event_id=event_id).json()['voice_warnings'], 1)
        self.assertEqual(self.signal(event_id=event_id).json()['voice_warnings'], 1)
        self.assertEqual(self.signal().json()['voice_warnings'], 1)  # server cooldown
        with SessionLocal() as db:
            db.get(CourseExamAttempt, self.issued['attempt_id']).last_voice_at = now() - timedelta(seconds=6)
            db.commit()
        closed = self.signal().json()
        self.assertEqual(closed['status'], 'policy_stopped')
        self.assertEqual(closed['ended_reason'], 'voice_warning_limit')
        self.assertEqual(closed['answers'], {'q1': 0})
        self.assertNotIn('score', closed)
        self.assertEqual(self.answer(revision=2, answers={'q1': 1}).json()['answers'], {'q1': 0})
        with SessionLocal() as db:
            session = db.get(ProctorSession, self.issued['session_id'])
            self.assertEqual(session.status, 'completed')
            self.assertTrue(session.review_required)

    def test_focus_episodes_count_once_and_limit_closes(self):
        self.start()
        self.assertEqual(self.signal('attention_lost').json()['focus_warnings'], 1)
        self.assertEqual(self.signal('attention_lost').json()['focus_warnings'], 1)
        self.signal('attention_restored')
        response = self.signal('attention_lost').json()
        self.assertEqual(response['status'], 'policy_stopped')
        self.assertEqual(response['ended_reason'], 'focus_warning_limit')

    def test_monitoring_loss_blocks_answers_then_watchdog_closes_without_client(self):
        self.start()
        self.client.post(self.base + '/heartbeat', headers=self.headers, json={**self.monitor, 'microphone': False})
        self.assertEqual(self.answer().status_code, 409)
        with SessionLocal() as db:
            row = db.get(CourseExamAttempt, self.issued['attempt_id'])
            row.unhealthy_since = now() - timedelta(seconds=16)
            db.commit(); expire_attempts(db)
        response = self.client.get(self.base, headers=self.headers).json()
        self.assertEqual(response['ended_reason'], 'monitoring_requirements_lost')

    def test_deadline_and_disconnected_monitoring_cannot_be_reset(self):
        self.start()
        with SessionLocal() as db:
            row = db.get(CourseExamAttempt, self.issued['attempt_id'])
            row.deadline = now() - timedelta(seconds=1)
            db.commit()
        result = self.answer().json()
        self.assertEqual(result['status'], 'timed_out')
        self.assertEqual(result['answers'], {})

    def test_answers_are_encrypted_validated_and_final_after_submission(self):
        self.start()
        self.assertEqual(self.answer(answers={'q1': True}).status_code, 422)
        self.assertEqual(self.answer(answers={'other': 0}).status_code, 422)
        self.assertEqual(self.answer().status_code, 200)
        self.assertEqual(self.answer().status_code, 409)
        with SessionLocal() as db:
            encrypted = db.get(CourseExamAttempt, self.issued['attempt_id']).answers_encrypted
            self.assertNotIn('"q1":', encrypted)
            self.assertEqual(opened(encrypted), {'q1': 0})
        submitted = self.answer(revision=2, suffix='/submit').json()
        self.assertEqual(submitted['status'], 'submitted')
        self.assertEqual(self.signal().json()['voice_warnings'], 0)

    def test_warn_only_policy_and_monitoring_recovery(self):
        with SessionLocal() as db:
            row = db.get(CourseExamAttempt, self.issued['attempt_id'])
            policy = json.loads(row.policy_json); policy['end_on_voice_limit'] = False; policy['voice_warning_limit'] = 1
            row.policy_json = json.dumps(policy); db.commit()
        self.start()
        result = self.signal().json()
        self.assertEqual(result['status'], 'active')
        summary = self.client.get('/sessions/' + str(self.issued['session_id']), headers=self.admin).json()
        self.assertTrue(summary['review_required'])
        self.assertEqual(summary['voice_warning_count'], 1)
        self.client.post(self.base + '/heartbeat', headers=self.headers, json={**self.monitor, 'fullscreen': False})
        self.assertEqual(self.answer().status_code, 409)
        self.client.post(self.base + '/heartbeat', headers=self.headers, json=self.monitor)
        self.assertEqual(self.answer().status_code, 200)
        with SessionLocal() as db:
            db.get(ProctorSession, self.issued['session_id']).last_frame_at = now() - timedelta(seconds=31)
            db.commit()
        self.assertEqual(self.answer(revision=2).status_code, 409)

    def test_disconnected_watchdog_and_archived_record_after_session_deletion(self):
        self.start()
        with SessionLocal() as db:
            db.get(CourseExamAttempt, self.issued['attempt_id']).last_monitor_at = now() - timedelta(seconds=31)
            db.commit(); expire_attempts(db)
        self.assertEqual(self.client.get(self.base, headers=self.headers).json()['ended_reason'], 'monitoring_disconnected')
        deleted = self.client.delete('/sessions/' + str(self.issued['session_id']), headers=self.admin, params={'reason': 'Approved test retention cleanup'})
        self.assertEqual(deleted.status_code, 200, deleted.text)
        self.assertEqual(self.client.get(self.base, headers=self.headers).status_code, 404)
        self.assertEqual(self.client.get(self.base, headers=self.other_admin).status_code, 404)
        archived = self.client.get(self.base, headers=self.admin)
        self.assertEqual(archived.status_code, 200, archived.text)
        self.assertIsNone(archived.json()['session_id'])
        self.assertEqual(self.client.post('/exam-attempts', headers=self.admin, json=self.payload).status_code, 409)
