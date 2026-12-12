"""Reviewed event deltas share the submission limit without changing answers."""
from datetime import timedelta
import json
from unittest.mock import patch

from test_helpers import ServiceCase
import test_exam_delivery as delivery
from app.api.attempt_api import now
from app.core.database import SessionLocal
from app.models.data_models import CourseExamAttempt, ProctorEvent, ProctorSession, VisualProposal
from app.api.session_api import _get_effective_scoring_config
from app.services.visual_proposals import accept_proposal, create_proposals


class ReviewedExamPointsTests(ServiceCase):
    ready_camera = delivery.ExamDeliveryTests.ready_camera
    start = delivery.ExamDeliveryTests.start
    answer = delivery.ExamDeliveryTests.answer
    signal = delivery.ExamDeliveryTests.signal

    def setUp(self):
        delivery.ExamDeliveryTests.setUp(self)
        self.session_path = '/sessions/' + str(self.issued['session_id'])
        self.policy()

    def policy(self, **overrides):
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued['attempt_id'])
            policy = json.loads(attempt.policy_json)
            policy.update(score_limit_enabled=True, violation_score_limit=20,
                          end_on_voice_limit=False, end_on_focus_limit=False,
                          voice_warning_points=5, focus_warning_points=5)
            policy.update(overrides)
            attempt.policy_json = json.dumps(policy)
            db.commit()

    def proposal(self, kind='phone_detected', points=10):
        with SessionLocal() as db:
            session = db.get(ProctorSession, self.issued['session_id'])
            session.custom_scoring_json = json.dumps({'allow_glasses': False, 'glasses_monitoring_enabled': True,
                                                      'allow_books': True, 'shared_exam_room': True})
            row = create_proposals(db, session.id, [(kind, 'Synthetic detector evidence', points)],
                                   'synthetic-unused-snapshot', now())[0]
            db.commit()
            return row.id

    def review(self, proposal_id, decision='accept', headers=None):
        return self.client.post(self.session_path + '/visual-proposals/' + proposal_id + '/review',
                                headers=headers or self.admin,
                                json={'decision': decision, 'reason': 'Human reviewed this synthetic evidence'})

    def state(self):
        response = self.client.get(self.base, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def adjust(self, event_id, points):
        return self.client.patch(self.session_path + '/events/' + str(event_id), headers=self.admin,
                                 json={'points': points, 'reason': 'Correcting the reviewed point value'})

    def manual(self, points, headers=None):
        return self.client.post(self.session_path + '/manual-offense', headers=headers or self.admin,
                                json={'description': 'Human-reviewed synthetic incident', 'points': points})

    def test_mixed_warnings_phone_and_glasses_submit_saved_answers(self):
        self.start()
        saved = self.answer().json()
        self.assertEqual(self.signal().json()['violation_score'], 5)
        phone, glasses = self.proposal(), self.proposal('glasses_detected', 5)
        self.assertEqual(self.state()['violation_score'], 5)  # pending flags do not count
        self.assertEqual(self.review(phone).status_code, 200)
        self.assertEqual(self.state()['violation_score'], 15)
        self.assertEqual(self.review(glasses).status_code, 200)
        result = self.state()
        self.assertEqual((result['status'], result['ended_reason']), ('submitted', 'violation_score_limit'))
        self.assertEqual((result['violation_score'], result['reviewed_violation_score']), (20, 15))
        self.assertEqual(result['answers'], saved['answers'])
        self.assertEqual(result['answer_revision'], saved['answer_revision'])
        self.assertNotIn('score', result)
        self.assertEqual(self.answer(revision=2, answers={'q1': 1}).json()['answers'], saved['answers'])
        detail = self.client.get(self.session_path, headers=self.admin).json()
        self.assertEqual(detail['suspicious_score'], 15)
        self.assertEqual(detail['exam_reviewed_violation_score'], 15)
        self.assertEqual(sum(e['exam_policy_points'] or 0 for e in detail['events']), 15)
        self.assertEqual(self.review(glasses).status_code, 409)
        self.assertEqual(self.state()['violation_score'], 20)

    def test_reviews_edits_rejections_and_reacceptance_apply_only_deltas(self):
        self.policy(violation_score_limit=100)
        self.start()
        proposal = self.proposal()
        event_id = self.review(proposal).json()['accepted_event_id']
        self.assertEqual(self.review(proposal).status_code, 200)
        self.assertEqual(self.state()['violation_score'], 10)
        self.assertEqual(self.adjust(event_id, 4).status_code, 200)
        self.assertEqual(self.adjust(event_id, 4).status_code, 200)
        self.assertEqual(self.state()['violation_score'], 4)
        self.assertEqual(self.review(proposal, 'reject').status_code, 200)
        self.assertEqual(self.review(proposal, 'reject').status_code, 200)
        self.assertEqual(self.state()['violation_score'], 0)
        self.assertEqual(self.review(proposal).status_code, 200)
        self.assertEqual(self.state()['reviewed_violation_score'], 10)

    def test_corrections_after_submission_never_reopen_or_rewrite_answers(self):
        self.policy(violation_score_limit=10)
        self.start()
        self.answer()
        proposal = self.proposal()
        event_id = self.review(proposal).json()['accepted_event_id']
        self.assertEqual(self.state()['status'], 'submitted')
        self.assertEqual(self.adjust(event_id, 3).status_code, 200)
        self.assertEqual(self.review(proposal, 'reject').status_code, 200)
        result = self.state()
        self.assertEqual((result['violation_score'], result['reviewed_violation_score']), (0, 0))
        self.assertEqual(result['status'], 'submitted')
        self.assertEqual(result['answers'], {'q1': 0})
        self.assertEqual(self.manual(10).status_code, 409)

    def test_vlm_support_is_not_human_acceptance(self):
        self.policy(violation_score_limit=10)
        self.start()
        proposal_id = self.proposal()
        with SessionLocal() as db:
            session = db.get(ProctorSession, self.issued['session_id'])
            proposal = db.get(VisualProposal, proposal_id)
            accept_proposal(db, session, proposal, _get_effective_scoring_config(db, session), now(), 'VLM-supported review signal')
            proposal.status = 'vlm_supported'
            db.commit()
            event_id = proposal.accepted_event_id
        self.assertEqual(self.state()['violation_score'], 0)
        self.assertEqual(self.adjust(event_id, 10).status_code, 200)
        self.assertEqual(self.state()['status'], 'active')
        self.assertEqual(self.review(proposal_id).status_code, 200)
        self.assertEqual(self.state()['status'], 'submitted')
        self.assertEqual(self.state()['violation_score'], 10)

    def test_manual_review_respects_disabled_limit(self):
        self.policy(score_limit_enabled=False, violation_score_limit=10)
        self.start()
        response = self.manual(12)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(self.state()['status'], 'active')
        self.assertEqual(self.state()['violation_score'], 12)

    def test_manual_review_supports_stop_action(self):
        self.policy(violation_score_limit=10, score_limit_action='stop')
        self.start()
        self.assertEqual(self.manual(13).status_code, 200)
        self.assertEqual(self.state()['status'], 'policy_stopped')
        self.assertEqual(self.state()['violation_score'], 13)

    def test_preflight_and_historical_events_are_not_backfilled(self):
        proposal = self.proposal()
        self.assertEqual(self.review(proposal).status_code, 200)
        self.assertEqual(self.state()['reviewed_violation_score'], 0)
        self.start()
        self.assertEqual(self.state()['violation_score'], 0)
        self.assertEqual(self.manual(2).status_code, 200)
        self.assertEqual(self.state()['violation_score'], 2)

    def test_deadline_precedes_late_review_and_new_points_are_not_counted(self):
        self.start()
        proposal = self.proposal()
        with SessionLocal() as db:
            db.get(CourseExamAttempt, self.issued['attempt_id']).deadline = now() - timedelta(seconds=1)
            db.commit()
        self.assertEqual(self.review(proposal).status_code, 200)
        result = self.state()
        self.assertEqual(result['status'], 'timed_out')
        self.assertEqual(result['violation_score'], 0)

    def test_failed_review_transaction_rolls_back_score_and_submission(self):
        self.policy(violation_score_limit=10)
        self.start()
        proposal = self.proposal()
        with patch('app.api.proposal_api._finish', side_effect=RuntimeError('Synthetic transaction failure')):
            with self.assertRaises(RuntimeError):
                self.review(proposal)
        result = self.state()
        self.assertEqual(result['status'], 'active')
        self.assertEqual(result['violation_score'], 0)
        with SessionLocal() as db:
            row = db.get(VisualProposal, proposal)
            self.assertEqual(row.status, 'pending')
            self.assertIsNone(row.accepted_event_id)
        self.assertEqual(self.review(proposal).status_code, 200)
        self.assertEqual(self.state()['status'], 'submitted')

    def test_zero_point_review_does_not_close_attempt(self):
        self.start()
        proposal = self.proposal(points=0)
        event_id = self.review(proposal).json()['accepted_event_id']
        self.assertEqual(self.state()['violation_score'], 0)
        self.assertEqual(self.state()['status'], 'active')
        events = self.client.get(self.session_path + '/events', headers=self.admin).json()
        self.assertEqual(next(e for e in events if e['id'] == event_id)['exam_policy_points'], 0)

    def test_permissions_and_permitted_detections_cannot_submit(self):
        self.start()
        proposal = self.proposal('book_detected', 8)
        self.assertEqual(self.review(proposal, headers=self.headers).status_code, 401)
        self.assertEqual(self.review(proposal, headers=self.other_admin).status_code, 404)
        self.assertEqual(self.manual(30, headers=self.headers).status_code, 403)
        # Existing shared-room and book permissions apply even to stale proposals.
        for kind in ('book_detected', 'multiple_faces'):
            row = self.proposal(kind, 8)
            self.assertEqual(self.review(row).status_code, 409)
        glasses = self.proposal('glasses_detected', 5)
        with SessionLocal() as db:
            session = db.get(ProctorSession, self.issued['session_id'])
            session.custom_scoring_json = json.dumps({'allow_glasses': True})
            db.commit()
        self.assertEqual(self.review(glasses).status_code, 409)
        self.assertEqual(self.state()['violation_score'], 0)

    def test_neutral_events_and_unreviewed_browser_reports_do_not_count(self):
        self.start()
        with SessionLocal() as db:
            events = [ProctorEvent(session_id=self.issued['session_id'], event_type=kind,
                                  description='Neutral synthetic observation', points=0)
                      for kind in ('observation_head_pose', 'heartbeat_gap')]
            db.add_all(events)
            db.commit()
            ids = [event.id for event in events]
        for event_id in ids:
            self.assertEqual(self.adjust(event_id, 5).status_code, 422)
            self.assertEqual(self.adjust(event_id, 0).status_code, 200)
        telemetry = self.client.post(self.session_path + '/violation', headers=self.headers,
                                     json={'violation_type': 'clipboard_attempt'})
        self.assertEqual(telemetry.status_code, 200, telemetry.text)
        self.assertEqual(self.state()['violation_score'], 0)
        events = self.client.get(self.session_path + '/events', headers=self.admin).json()
        event = next(e for e in events if e['event_type'] == 'clipboard_attempt')
        self.assertEqual(self.adjust(event['id'], 5).status_code, 200)
        self.assertEqual(self.state()['violation_score'], 5)
