"""The downloadable contract must agree with runtime auth and candidate delivery."""
import json
from unittest.mock import patch

from test_helpers import ServiceCase
import test_exam_delivery as delivery
from app.api.attempt_api import AttemptIssued
from app.main import app
from app.core.openapi_contract import ADMIN_ONLY
from app.core.settings import origins


class OpenAPIContractTests(ServiceCase):
    ready_camera = delivery.ExamDeliveryTests.ready_camera

    def test_security_schemes_cover_every_protected_operation_and_keep_or_semantics(self):
        spec = app.openapi()
        schemes = spec['components']['securitySchemes']
        self.assertEqual({value['name'] for value in schemes.values()}, {'X-API-Key', 'X-Session-Token', 'X-Camera-Token'})
        public = set()
        for path, methods in spec['paths'].items():
            for method, operation in methods.items():
                if not operation['security']:
                    public.add((method, path))
                for requirement in operation['security']:
                    self.assertEqual(len(requirement), 1)  # OR, never require both secrets
                    self.assertTrue(set(requirement) <= schemes.keys())
                headers = {p['name'].lower() for p in operation.get('parameters', []) if p['in'] == 'header'}
                self.assertFalse(headers & {'x-api-key', 'x-session-token', 'x-camera-token'})
        self.assertEqual(public, {('get', '/'), ('get', '/health/live'), ('get', '/health/ready'),
                                 ('get', '/capabilities'), ('post', '/demo-exams'),
                                 ('post', '/second-cameras/{pair_id}/claim')})
        for method, path in ADMIN_ONLY:
            self.assertEqual(spec['paths'][path][method]['security'], [{'AdminApiKey': []}])
        self.assertEqual({next(iter(r)) for r in spec['paths']['/sessions/{session_id}']['get']['security']},
                         {'AdminApiKey', 'CandidateSessionToken'})
        self.assertEqual(spec['paths']['/exam-attempts/{attempt_id}/start']['post']['security'], [{'CandidateSessionToken': []}])
        self.assertEqual(spec['paths']['/second-cameras/{pair_id}/frame']['post']['security'], [{'PairedCameraToken': []}])

    def test_error_contract_limits_and_evidence_media_are_documented(self):
        spec = app.openapi()
        for path, methods in spec['paths'].items():
            for operation in methods.values():
                self.assertIn('503', operation['responses'])
                if operation['security']:
                    self.assertIn('401', operation['responses'])
                if path not in {'/', '/health/live', '/health/ready'}:
                    self.assertIn('429', operation['responses'])
                    self.assertIn('Retry-After', operation['responses']['429']['headers'])
                    self.assertTrue(operation['x-rate-limits'])
        upload = spec['paths']['/sessions/{session_id}/analyze-frame']['post']
        self.assertTrue({'400', '409', '413', '415', '422', '429', '503'} <= upload['responses'].keys())
        self.assertIn('x-frame-challenge', {p['name'].lower() for p in upload['parameters']})
        self.assertTrue(next(p for p in upload['parameters'] if p['name'].lower() == 'x-frame-challenge')['required'])
        self.assertEqual(len(upload['responses']['422']['content']['application/json']['schema']['anyOf']), 2)
        self.assertEqual(upload['x-rate-limits'][0]['default_limit'], 600)  # not test env override 100000
        self.assertEqual(upload['x-rate-limits'][1]['default_limit'], 120)
        for path in ['/sessions/{session_id}/events/{event_id}/snapshot',
                     '/sessions/{session_id}/visual-proposals/{proposal_id}/snapshot',
                     '/exam-attempts/{attempt_id}/second-camera/frame']:
            self.assertEqual(set(spec['paths'][path]['get']['responses']['200']['content']), {'image/jpeg'})
        for path, method, status in [('/exam-attempts', 'post', '201'),
                                    ('/second-cameras/{pair_id}/claim', 'post', '200'),
                                    ('/knowledge/generation-jobs', 'post', '202'),
                                    ('/knowledge/generation-jobs/{job_id}', 'get', '200')]:
            self.assertIn('$ref', spec['paths'][path][method]['responses'][status]['content']['application/json']['schema'])

    def test_issued_credentials_match_typed_contract_and_candidate_never_gets_private_key(self):
        delivery.ExamDeliveryTests.setUp(self)
        issued = AttemptIssued.model_validate(self.issued)
        self.assertEqual(issued.candidate_id, self.issued['candidate_id'])
        self.assertGreaterEqual(len(issued.session_token), 32)
        private = self.client.get('/knowledge/exams/' + self.exam_id, headers=self.admin)
        self.assertEqual(private.status_code, 200, private.text)
        self.assertIn('answer_key', private.text)
        started = delivery.ExamDeliveryTests.start(self)
        self.assertNotIn('answer_key', json.dumps(started))
        self.assertNotIn('correct_option_index', json.dumps(started))
        self.assertEqual(self.client.get('/sessions/scoring-config', headers=self.headers).status_code, 401)
        self.assertEqual(self.client.get('/sessions/' + str(issued.session_id) + '/audit', headers=self.headers).status_code, 403)

    def test_cross_origin_retry_headers_and_preflight_support_direct_frame_uploads(self):
        origin = origins()[0]
        preflight = self.client.options('/sessions/123/analyze-frame', headers={
            'Origin': origin, 'Access-Control-Request-Method': 'POST',
            'Access-Control-Request-Headers': 'x-session-token,x-frame-challenge,content-type'})
        self.assertEqual(preflight.status_code, 200, preflight.text)
        self.assertEqual(preflight.headers['access-control-allow-origin'], origin)
        with patch('app.core.request_limits.allowed', return_value=False):
            limited = self.client.get('/capabilities', headers={'Origin': origin})
        self.assertEqual(limited.status_code, 429)
        self.assertEqual(limited.json(), {'detail': 'Request rate limit exceeded'})
        self.assertEqual(limited.headers['retry-after'], '60')
        exposed = limited.headers['access-control-expose-headers'].lower()
        self.assertIn('retry-after', exposed)
        self.assertIn('x-request-id', exposed)
        self.assertIn('x-request-id', limited.headers)
        blocked = self.client.options('/sessions/123/analyze-frame', headers={
            'Origin': 'https://unapproved.example', 'Access-Control-Request-Method': 'POST'})
        self.assertNotIn('access-control-allow-origin', blocked.headers)

    def test_attempt_signal_rate_limit_includes_retry_after(self):
        delivery.ExamDeliveryTests.setUp(self)
        delivery.ExamDeliveryTests.start(self)
        with patch('app.api.attempt_api.allowed', return_value=False):
            result = delivery.ExamDeliveryTests.signal(self)
        self.assertEqual(result.status_code, 429)
        self.assertEqual(result.headers['retry-after'], '60')
