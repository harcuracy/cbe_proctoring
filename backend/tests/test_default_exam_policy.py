"""Defaults are scoped, versioned and frozen into each issued attempt."""
import asyncio
import json
import uuid
from unittest.mock import AsyncMock, patch

from test_helpers import ServiceCase
from test_exam_generation import CONFIG, REQUEST, RESULT
from app.database import SessionLocal
from app.data_models import AuditRecord, OrganizationExamPolicy, StoredCourseExam
from app.exam_generation import ExamRequest, generate_exam
from app.knowledge_api import sealed


class DefaultExamPolicyTests(ServiceCase):
    path = '/exam-attempts/default-policy'

    def setUp(self):
        with SessionLocal() as db:
            db.query(OrganizationExamPolicy).delete()
            db.commit()

    def tearDown(self):
        with SessionLocal() as db:
            db.query(OrganizationExamPolicy).delete()
            db.commit()

    def defaults(self, headers=None):
        response = self.client.get(self.path, headers=headers or self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def save(self, current, **changes):
        return self.client.put(self.path, headers=self.admin,
            json={**current, 'policy': {**current['policy'], **changes}})

    def issue(self, **overrides):
        with patch('app.exam_generation.complete_json', new=AsyncMock(return_value=json.dumps(RESULT))):
            assignment = asyncio.run(generate_exam(CONFIG, ExamRequest.model_validate({**REQUEST, 'candidate_id': uuid.uuid4().hex})))
        with SessionLocal() as db:
            db.add(StoredCourseExam(exam_id=assignment.exam.exam_id, organization_id='default', candidate_id=assignment.candidate_id,
                payload_encrypted=sealed({'assignment': assignment.model_dump(), 'sources': []})))
            db.commit()
        return self.client.post('/exam-attempts', headers=self.admin, json={
            'exam_id': assignment.exam.exam_id, 'candidate_name': 'Synthetic candidate',
            'privacy_notice_version': 'v1', 'lawful_basis_reference': 'synthetic-policy-test', **overrides})

    def attempt(self, response):
        self.assertEqual(response.status_code, 201, response.text)
        issued = response.json()
        return self.client.get('/exam-attempts/' + issued['attempt_id'], headers=self.admin).json()

    def test_admin_only_validation_and_organization_isolation(self):
        self.assertEqual(self.client.get(self.path).status_code, 401)
        token = self.token(self.create())
        self.assertEqual(self.client.get(self.path, headers=token).status_code, 401)
        current = self.defaults()
        self.assertEqual(current['version'], 0)
        self.assertTrue(current['policy']['score_limit_enabled'])
        self.assertFalse(current['policy']['end_on_voice_limit'])
        saved = self.save(current, violation_score_limit=42, head_turn_monitoring=True)
        self.assertEqual(saved.status_code, 200, saved.text)
        self.assertEqual(saved.json()['version'], 1)
        self.assertEqual(self.defaults()['policy']['violation_score_limit'], 42)
        self.assertEqual(self.defaults(self.other_admin)['policy']['violation_score_limit'], 20)
        self.assertEqual(self.client.put(self.path, headers=token, json=saved.json()).status_code, 401)
        self.assertEqual(self.save(saved.json(), violation_score_limit=0).status_code, 422)
        self.assertEqual(self.save(saved.json(), score_limit_action='fail').status_code, 422)
        self.assertEqual(self.save(saved.json(), voice_warning_points=-1).status_code, 422)
        with SessionLocal() as db:
            audit = db.query(AuditRecord).filter_by(action='default_exam_policy_updated', organization_id='default').order_by(AuditRecord.id.desc()).first()
            self.assertEqual(json.loads(audit.details_json)['policy']['violation_score_limit'], 42)

    def test_stale_saves_do_not_overwrite_another_admin(self):
        original = self.defaults()
        first = self.save(original, violation_score_limit=30).json()
        self.assertEqual(self.save(original, violation_score_limit=99).status_code, 409)
        self.assertEqual(self.defaults()['policy']['violation_score_limit'], 30)
        next_saved = self.save(first, violation_score_limit=40)
        self.assertEqual(next_saved.status_code, 200, next_saved.text)
        self.assertEqual(next_saved.json()['version'], 2)

    def test_inheritance_overrides_and_existing_attempts_are_immutable(self):
        saved = self.save(self.defaults(), voice_monitoring=False, violation_score_limit=37).json()
        first = self.attempt(self.issue(default_policy_version=saved['version']))
        self.assertEqual(first['policy'], saved['policy'])
        changed = self.save(saved, voice_monitoring=True, violation_score_limit=51).json()
        second = self.attempt(self.issue())
        self.assertEqual(second['policy'], changed['policy'])
        existing = self.client.get('/exam-attempts/' + first['attempt_id'], headers=self.admin).json()
        self.assertEqual(existing['policy'], saved['policy'])
        override = {**changed['policy'], 'violation_score_limit': 88, 'gaze_away_monitoring': True}
        custom = self.attempt(self.issue(policy=override))
        self.assertEqual(custom['policy'], override)
        self.assertEqual(self.defaults(), changed)
        self.assertEqual(self.issue(default_policy_version=saved['version']).status_code, 409)
