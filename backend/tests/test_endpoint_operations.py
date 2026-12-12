"""Administrative status, connection checks and tenant-scoped index maintenance."""
from dataclasses import replace
from datetime import datetime
import json
import uuid
from unittest.mock import AsyncMock, patch

from test_helpers import ServiceCase
from test_course_knowledge import KNOWLEDGE
from app.core.database import SessionLocal
from app.models.data_models import ExamGenerationJob, OrganizationQuestion
from app.services.vlm_provider import ProviderError


class EndpointOperationsTests(ServiceCase):
    def test_status_hides_provider_credentials_and_connection_checks_both_indexes(self):
        config = replace(KNOWLEDGE, reuse_policy='organization', question_collection='used-questions')
        with patch('app.api.knowledge_api.settings', return_value=config), patch(
            'app.api.knowledge_api.check_collection', new=AsyncMock(return_value={'connected': True})) as transport:
            status = self.client.get('/knowledge/status', headers=self.admin)
            self.assertEqual(status.status_code, 200)
            self.assertTrue(status.json()['configured'])
            self.assertNotIn(config.embedding_key, status.text)
            self.assertNotIn(config.qdrant_key, status.text)
            self.assertEqual(self.client.post('/knowledge/connection-check').status_code, 401)
            transport.assert_not_awaited()
            response = self.client.post('/knowledge/connection-check', headers=self.admin)
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual([call.args[0].collection for call in transport.await_args_list], ['courses', 'used-questions'])

    def test_disabled_connection_and_provider_errors_fail_without_exposing_credentials(self):
        with patch('app.api.knowledge_api.settings', return_value=replace(KNOWLEDGE, enabled=False)), patch(
            'app.api.knowledge_api.check_collection', new=AsyncMock()) as transport:
            self.assertEqual(self.client.post('/knowledge/connection-check', headers=self.admin).status_code, 503)
            self.assertEqual(self.client.post('/knowledge/question-index/initialize', headers=self.admin).status_code, 503)
            transport.assert_not_awaited()
        with patch('app.api.knowledge_api.settings', return_value=KNOWLEDGE), patch(
            'app.api.knowledge_api.check_collection', new=AsyncMock(side_effect=ProviderError('collection_unavailable', True))):
            response = self.client.post('/knowledge/connection-check', headers=self.admin)
            self.assertEqual(response.status_code, 503)
            self.assertEqual(response.json()['detail'], 'Course knowledge unavailable: collection_unavailable')

    def test_index_repair_only_resets_authenticated_organization(self):
        identity = uuid.uuid4().hex
        with SessionLocal() as db:
            for organization in ('default', 'other-school'):
                db.add(OrganizationQuestion(organization_id=organization, fingerprint=identity,
                    embedding_signature=identity, payload_encrypted='synthetic-not-read-by-mocked-sync', indexed_at=datetime.utcnow()))
            db.commit()
        try:
            with patch('app.api.knowledge_api.settings', return_value=replace(KNOWLEDGE, question_collection='used-questions')), patch(
                'app.api.knowledge_api.question_registry.initialize', new=AsyncMock(return_value={'ready': True})) as initialize, patch(
                'app.api.knowledge_api.question_registry.sync', new=AsyncMock()) as sync:
                self.assertEqual(self.client.post('/knowledge/question-index/initialize').status_code, 401)
                initialize.assert_not_awaited()
                response = self.client.post('/knowledge/question-index/initialize', headers=self.admin)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertTrue(response.json()['ready'])
                self.assertEqual(sync.await_args.args[2], 'default')
            with SessionLocal() as db:
                own = db.query(OrganizationQuestion).filter_by(fingerprint=identity, organization_id='default').one()
                other = db.query(OrganizationQuestion).filter_by(fingerprint=identity, organization_id='other-school').one()
                self.assertIsNone(own.indexed_at)
                self.assertIsNotNone(other.indexed_at)
        finally:
            with SessionLocal() as db:
                db.query(OrganizationQuestion).filter_by(fingerprint=identity).delete()
                db.commit()

    def test_generation_job_list_is_tenant_scoped_and_excludes_private_request(self):
        candidate = 'endpoint-check-' + uuid.uuid4().hex
        ids = {}
        with SessionLocal() as db:
            for organization in ('default', 'other-school'):
                ids[organization] = uuid.uuid4().hex
                db.add(ExamGenerationJob(id=ids[organization], organization_id=organization, candidate_id=candidate,
                    request_key=uuid.uuid4().hex, request_fingerprint='a' * 64, request_encrypted='private-request-not-for-list'))
            db.commit()
        try:
            for organization, header in [('default', self.admin), ('other-school', self.other_admin)]:
                response = self.client.get('/knowledge/generation-jobs?limit=100', headers=header)
                self.assertEqual(response.status_code, 200, response.text)
                items = [row for row in response.json()['items'] if row['candidate_id'] == candidate]
                self.assertEqual([row['job_id'] for row in items], [ids[organization]])
                self.assertNotIn('private-request-not-for-list', json.dumps(items))
        finally:
            with SessionLocal() as db:
                db.query(ExamGenerationJob).filter_by(candidate_id=candidate).delete()
                db.commit()
