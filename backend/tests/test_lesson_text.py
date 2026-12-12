"""Direct lesson sync: exact source text, tenant isolation, retries and replacement."""
from dataclasses import replace
from datetime import datetime, timedelta
import unittest
import uuid
from unittest.mock import AsyncMock, patch

from test_helpers import ServiceCase
from test_course_knowledge import KNOWLEDGE, pdf
from app.core.database import SessionLocal
from app.models.data_models import ExamGenerationLease, LearnerCourseProgress
from app.api.knowledge_api import lease, release, source_lease_key
from app.services.lesson_text import chunks
from app.services.vlm_provider import ProviderError

TEXT = 'A Python list is an ordered, mutable collection. Lists can contain duplicates. Indexes start at zero.'


class LessonChunkTests(unittest.TestCase):
    def test_text_chunks_preserve_code_quotes_and_all_material(self):
        content = ("A complete worked example follows.\r\nfor value in values:\r\n    print(value)\r\n\r\n" * 70) + 'The final explanation is important and must remain available for assessment.'
        normalized, result = chunks(content)
        self.assertNotIn('\r', normalized)
        self.assertGreater(len(result), 1)
        self.assertTrue(all(40 <= len(c['text']) <= 1600 and c['page'] is None for c in result))
        self.assertIn('for value in values:\n    print(value)', result[0]['text'])
        self.assertTrue(result[-1]['text'].endswith('available for assessment.'))
        for previous, current in zip(result, result[1:]):
            self.assertEqual(previous['text'][-150:], current['text'][:150])


class LessonSyncTests(ServiceCase):
    def setUp(self):
        self.config = replace(KNOWLEDGE, text_ingestion_enabled=True)
        self.body = {'course_id': 'text-' + uuid.uuid4().hex, 'lesson_id': 'lesson-1', 'title': 'Python lists', 'content': TEXT}
        self.limiter = patch('app.api.knowledge_api.allowed', return_value=True).start()
        self.settings = patch('app.api.knowledge_api.settings', return_value=self.config).start()
        self.collection = patch('app.api.knowledge_api.check_collection', new=AsyncMock(return_value={'connected': True})).start()
        self.embedding = patch('app.api.knowledge_api.embed', new=AsyncMock(side_effect=lambda config, texts: [[0, 1, 0] for _ in texts])).start()
        self.remote = patch('app.api.knowledge_api.qdrant', new=AsyncMock(return_value={'result': {'status': 'completed'}})).start()
        self.addCleanup(patch.stopall)

    def sync(self, **overrides):
        return self.client.put('/knowledge/lessons', headers=self.admin, json={**self.body, **overrides})

    def test_idempotent_content_preserves_indentation_and_progress_is_unchanged(self):
        with SessionLocal() as db:
            before = db.query(LearnerCourseProgress).count()
        content = TEXT + '\nfor item in items:\n    print(item)\n'
        first, second = self.sync(content=content), self.sync(content=content.replace('\n', '\r\n'))
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), second.json())
        upserts = [c.args[3]['points'] for c in self.remote.call_args_list if c.args[1] == 'PUT']
        self.assertEqual(upserts[0], upserts[1])
        payload = upserts[0][0]['payload']
        self.assertEqual(payload['organization_id'], 'default')
        self.assertEqual(payload['text'], content)
        self.assertIsNone(payload['page'])
        self.assertNotIn('content', first.json())
        with SessionLocal() as db:
            self.assertEqual(db.query(LearnerCourseProgress).count(), before)

    def test_replacing_a_lesson_removes_old_chunks_and_preserves_all_other_scopes(self):
        points = {'old': {'payload': {'organization_id': 'default', 'course_id': self.body['course_id'], 'lesson_id': 'lesson-1'}}}
        foreign = {
            'other-tenant': {'organization_id': 'other-school', 'course_id': self.body['course_id'], 'lesson_id': 'lesson-1'},
            'other-course': {'organization_id': 'default', 'course_id': 'unrelated', 'lesson_id': 'lesson-1'},
            'other-lesson': {'organization_id': 'default', 'course_id': self.body['course_id'], 'lesson_id': 'lesson-2'},
        }
        points.update({key: {'payload': value} for key, value in foreign.items()})
        async def transport(config, method, suffix, body):
            if method == 'PUT':
                points.update({p['id']: p for p in body['points']})
            else:
                scope = body['filter']
                self.assertEqual(scope['must'], [
                    {'key': 'organization_id', 'match': {'value': 'default'}},
                    {'key': 'course_id', 'match': {'value': self.body['course_id']}},
                    {'key': 'lesson_id', 'match': {'value': 'lesson-1'}}])
                keep = set(scope['must_not'][0]['has_id'])
                for identity, point in list(points.items()):
                    if identity not in keep and all(point['payload'].get(c['key']) == c['match']['value'] for c in scope['must']):
                        del points[identity]
            return {'result': {'status': 'completed'}}
        self.remote.side_effect = transport
        self.assertEqual(self.sync(content=TEXT * 40).status_code, 200)
        self.assertGreater(len(points), len(foreign) + 1)
        response = self.sync()
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(len(points), len(foreign) + 1)
        self.assertTrue(set(foreign).issubset(points))
        self.assertNotIn('old', points)
        self.assertEqual(response.json()['chunks_indexed'], 1)

    def test_auth_configuration_validation_and_rate_limits_block_writes(self):
        for headers in ({}, {'X-API-Key': 'wrong'}, self.token(self.create())):
            self.assertEqual(self.client.put('/knowledge/lessons', headers=headers, json=self.body).status_code, 401)
        for override in ({'content': ' ' * 50}, {'content': 'short'}, {'content': 'x' * 250001},
                {'content': 'x' * 50 + '\x00'}, {'organization_id': 'other-school'}, {'title': ''}):
            self.assertEqual(self.sync(**override).status_code, 422)
        self.settings.return_value = replace(self.config, text_ingestion_enabled=False)
        self.assertEqual(self.sync().status_code, 403)
        self.settings.return_value = self.config
        self.limiter.return_value = False
        self.assertEqual(self.sync().status_code, 429)
        self.collection.assert_not_awaited()
        self.remote.assert_not_awaited()

    def test_embedding_failure_preserves_sources_and_releases_lease(self):
        self.embedding.side_effect = ProviderError('embedding_unavailable', True)
        self.assertEqual(self.sync().status_code, 503)
        self.remote.assert_not_awaited()
        self.embedding.side_effect = lambda config, texts: [[0, 1, 0] for _ in texts]
        self.assertEqual(self.sync().status_code, 200)

    def test_text_sync_works_with_pdf_uploads_disabled(self):
        self.settings.return_value = replace(self.config, pdf_upload_enabled=False)
        with patch('app.api.knowledge_api.extract_pdf', new=AsyncMock()) as extract_pdf:
            response = self.sync()
        self.assertEqual(response.status_code, 200, response.text)
        extract_pdf.assert_not_awaited()

    def test_incomplete_upsert_never_retires_existing_sources_and_cleanup_can_be_retried(self):
        self.remote.return_value = {'result': {'status': 'acknowledged'}}
        self.assertEqual(self.sync().status_code, 503)
        self.assertEqual(len(self.remote.await_args_list), 1)
        self.assertEqual(self.remote.await_args.args[1], 'PUT')
        self.remote.reset_mock()
        self.remote.side_effect = [{'result': {'status': 'completed'}}, ProviderError('cleanup_failed', True)]
        self.assertEqual(self.sync().status_code, 503)
        first_ids = [p['id'] for p in self.remote.await_args_list[0].args[3]['points']]
        self.remote.side_effect = None
        self.remote.return_value = {'result': {'status': 'completed'}}
        self.assertEqual(self.sync().status_code, 200)
        self.assertEqual(first_ids, [p['id'] for p in self.remote.await_args_list[2].args[3]['points']])

    def test_pdf_and_text_writers_share_a_lock_and_expired_owners_cannot_write(self):
        identity = source_lease_key(self.body['course_id'], self.body['lesson_id'])
        with SessionLocal() as db:
            token = lease(db, 'default', identity)
        try:
            self.assertEqual(self.sync().status_code, 409)
            response = self.client.post('/knowledge/pdf', headers=self.admin,
                data={k: self.body[k] for k in ('course_id', 'lesson_id', 'title')}, files={'file': ('test.pdf', pdf(), 'application/pdf')})
            self.assertEqual(response.status_code, 409)
        finally:
            with SessionLocal() as db: release(db, 'default', identity, token)
        async def expired(config, texts):
            with SessionLocal() as db:
                db.query(ExamGenerationLease).filter_by(organization_id='default', candidate_id=identity).update(
                    {'expires_at': datetime.utcnow() - timedelta(seconds=1)})
                db.commit()
            return [[0, 1, 0] for _ in texts]
        self.embedding.side_effect = expired
        self.assertEqual(self.sync().status_code, 409)
        self.remote.assert_not_awaited()

    def test_named_vector_custom_payload_keys_and_chunk_batches(self):
        self.settings.return_value = replace(self.config, vector_name='dense', organization_key='org', course_key='course', lesson_key='lesson')
        response = self.sync(content=TEXT * 450)
        self.assertEqual(response.status_code, 200, response.text)
        calls = self.remote.await_args_list
        self.assertGreater(len([c for c in calls if c.args[1] == 'PUT']), 1)
        self.assertTrue(all(len(c.args[3]['points']) <= 24 for c in calls if c.args[1] == 'PUT'))
        point = calls[0].args[3]['points'][0]
        self.assertEqual(point['vector'], {'dense': [0, 1, 0]})
        self.assertEqual(point['payload']['org'], 'default')
        self.assertEqual([c['key'] for c in calls[-1].args[3]['filter']['must']], ['org', 'course', 'lesson'])
