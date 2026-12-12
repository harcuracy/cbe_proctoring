"""Acceptance requires a per-proposal verdict tied to the triggering image."""
import asyncio
from dataclasses import replace
from datetime import datetime, timedelta
import json
from unittest.mock import AsyncMock, patch

import cv2

from test_helpers import ServiceCase
from test_context_rules import scene
from test_vlm import CONFIG, IMAGE, JPEG, ASSESSMENT, packet as context_packet
from app.ml import face_analysis
from app.core.database import SessionLocal
from app.models.data_models import ProctorSession, ProctorEvent, VisualProposal, VlmReview, VlmFrame
from app.core.evidence_storage import decrypt, encrypt
from app.services.vlm_jobs import claim_job, finish_job, process_one, maintain_jobs
from app.services.vlm_provider import ProviderError


class VisualVerificationTests(ServiceCase):
    def test_retired_laptop_proposal_cannot_be_accepted_or_queued(self):
        session = self.create()
        self.upload(session, enabled=False)
        proposal = self.proposals(session)[0]
        with SessionLocal() as db:
            db.get(VisualProposal, proposal["id"]).event_type = "second_laptop_detected"
            db.get(ProctorSession, session["session_id"]).custom_scoring_json = json.dumps({"second_laptop_points": 999})
            db.commit()
        path = f"/sessions/{session['session_id']}/visual-proposals/{proposal['id']}/review"
        response = self.client.post(path, headers=self.admin,
            json={"decision": "accept", "reason": "Reviewing a historical laptop detection"})
        self.assertEqual(response.status_code, 409, response.text)
        self.assertEqual(self.status(session)["suspicious_score"], 0)
        self.assertFalse(asyncio.run(process_one(CONFIG)))
        historical = self.proposals(session)[0]
        self.assertIsNone(historical["vlm_review_id"])
        self.assertEqual(self.client.get(historical["snapshot_url"], headers=self.admin).status_code, 200)
        response = self.client.post(path, headers=self.admin,
            json={"decision": "reject", "reason": "This detection has been removed"})
        self.assertEqual(response.status_code, 200, response.text)

    def setUp(self):
        with SessionLocal() as db:
            db.query(VisualProposal).delete(synchronize_session=False)
            db.query(VlmReview).delete(synchronize_session=False)
            db.query(VlmFrame).delete(synchronize_session=False)
            db.commit()

    def request_review(self, session, config=CONFIG, now=None):
        with patch("app.api.vlm_api.settings", return_value=config), patch("app.api.vlm_api.datetime", wraps=datetime) as clock:
            clock.utcnow.return_value = now or datetime.utcnow()
            return self.client.post(f"/sessions/{session['session_id']}/vlm-reviews", headers=self.admin)

    def upload(self, session, types=("phone_detected",), *, enabled=True, image=IMAGE, config=None, request_review=True):
        # Verification tests explicitly invoke the admin endpoint after upload;
        # production uploads themselves must never queue a paid review.
        objects = {name: name in types for name in ("phone_detected", "book_detected")}
        path, auth = f"/sessions/{session['session_id']}", self.token(session)
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        _, encoded = cv2.imencode(".jpg", image)
        with scene(pose=(0, 0, 0, "Straight"), gaze=0.5, mouth=0, objects=objects), patch("app.services.vlm_jobs.settings", return_value=config or replace(CONFIG, enabled=enabled)):
            response = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": challenge}, files={"frame": ("test.jpg", encoded.tobytes(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        data = response.json()
        if request_review and data["vlm_status"] == "manual_only":
            requested = self.request_review(session, config or replace(CONFIG, enabled=enabled))
            if requested.status_code == 202:
                data.update(vlm_status=requested.json()["status"], vlm_review_id=requested.json()["id"])
            else:
                self.assertEqual(requested.status_code, 409, requested.text)
                data["vlm_status"] = requested.json()["detail"].removeprefix("Review unavailable: ")
        return data

    def test_detector_evidence_needs_no_ai_call_and_human_can_accept_it(self):
        session = self.create()
        provider = AsyncMock()
        with patch("app.services.vlm_graph.describe_frames", new=provider):
            first = self.upload(session, request_review=False)
            with patch.object(face_analysis, "COOLDOWN_SECONDS", 0):
                second = self.upload(session, request_review=False)
            self.assertFalse(asyncio.run(process_one(CONFIG)))
        provider.assert_not_awaited()
        self.assertEqual(first["vlm_status"], "manual_only")
        self.assertEqual(first["visual_proposals"][0]["id"], second["visual_proposals"][0]["id"])
        with SessionLocal() as db:
            self.assertEqual(db.query(VlmReview).count(), 0)
        maintain_jobs(CONFIG, datetime.utcnow() + timedelta(minutes=6))
        proposal = self.proposals(session)[0]
        self.assertEqual(proposal["status"], "pending")
        requested = self.client.post(f"/sessions/{session['session_id']}/visual-proposals/{proposal['id']}/review",
            headers=self.admin, json={"decision": "accept", "reason": "Administrator reviewed the detector evidence"})
        self.assertEqual(requested.status_code, 200, requested.text)
        self.assertEqual(self.status(session)["suspicious_score"], 10)
        self.assertIsNone(requested.json()["vlm_review_id"])

    def status(self, session):
        return self.client.get(f"/sessions/{session['session_id']}", headers=self.token(session)).json()

    def proposals(self, session):
        response = self.client.get(f"/sessions/{session['session_id']}/visual-proposals", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def packet(self, review_id):
        with SessionLocal() as db:
            return json.loads(decrypt(db.get(VlmReview, review_id).input_encrypted.encode()))

    def result(self, packet, verdicts=None, **overrides):
        facts = {"phone_detected": "phone", "book_detected": "book", "multiple_faces": "additional_people", "no_face": "face_absent", "camera_obstructed": "dark_or_obstructed"}
        checks = []
        for item in packet.get("proposals", []):
            checks.append({"proposal_id": item["proposal_id"], "event_type": item["event_type"],
                           "verdict": (verdicts or {}).get(item["event_type"], "supported"),
                           "observed_fact": facts[item["event_type"]], "attribution": "candidate",
                           "frame_indices": [item["evidence_frame_index"]], "reason": "The specified visible fact is supported in the triggering frame."})
        return {**ASSESSMENT, "findings": [], "proposal_checks": checks, **overrides}

    def complete(self, packet, result=None, config=CONFIG):
        with patch("app.services.vlm_graph.describe_frames", new=AsyncMock(return_value=json.dumps(result or self.result(packet)))):
            self.assertTrue(asyncio.run(process_one(config)))

    def test_single_image_is_pending_until_its_own_check_then_scores_once(self):
        session = self.create(scoring_config={"max_score_threshold": 5})
        uploaded = self.upload(session)
        self.assertEqual(uploaded["suspicious_score"], 0)
        self.assertFalse(uploaded["review_required"])
        self.assertEqual(uploaded["events_triggered"], [])
        self.assertEqual(uploaded["visual_proposals"][0]["status"], "pending")
        packet = self.packet(uploaded["vlm_review_id"])
        self.assertEqual(len(packet["frames"]), 1)
        self.assertEqual(len(packet["proposals"]), 1)
        self.complete(packet)
        status = self.status(session)
        self.assertEqual(status["suspicious_score"], 10)
        self.assertTrue(status["review_required"])
        self.assertFalse(status["terminate_exam"])
        accepted = self.proposals(session)[0]
        self.assertEqual(accepted["status"], "vlm_supported")
        self.assertTrue(accepted["accepted_event_id"])
        self.assertEqual(len([event for event in status["events"] if event["event_type"] == "phone_detected"]), 1)
        # Completed jobs cannot be finalized twice, even with the same result.
        finish_job(uploaded["vlm_review_id"], "old-lease", CONFIG, result=self.result(packet))
        self.assertEqual(self.status(session)["suspicious_score"], 10)

    def test_disabled_or_unconfigured_vlm_never_falls_back_to_detector_points(self):
        session = self.create()
        uploaded = self.upload(session, enabled=False)
        self.assertEqual(uploaded["vlm_status"], "disabled")
        self.assertEqual(uploaded["suspicious_score"], 0)
        self.assertEqual(self.proposals(session)[0]["status"], "pending")
        with SessionLocal() as db:
            self.assertEqual(db.query(VlmReview).filter_by(session_id=session["session_id"]).count(), 0)
        session = self.create()
        uploaded = self.upload(session, config=replace(CONFIG, api_key=""))
        self.assertEqual(uploaded["vlm_status"], "not_configured")
        self.assertEqual(uploaded["suspicious_score"], 0)

    def test_identity_proposal_requires_human_verification_and_is_not_sent_to_vlm(self):
        session = self.create()
        with scene():
            analysis = face_analysis.analyze_session_frame(IMAGE, None, None, {}, datetime.utcnow())
        analysis.update(triggered_events=[("identity_mismatch", "Identity similarity below threshold", 15)], observations=[], observation_events=[])
        with patch("app.api.session_api.analyze_session_frame", return_value=analysis):
            uploaded = self.upload(session, ())
        self.assertEqual(uploaded["suspicious_score"], 0)
        self.assertEqual(self.proposals(session)[0]["status"], "human_required")
        with SessionLocal() as db:
            self.assertEqual(db.query(VlmReview).filter_by(session_id=session["session_id"]).count(), 0)

    def test_optional_queue_failure_leaves_visual_proposal_unscored_with_evidence(self):
        session = self.create()
        with patch("app.services.vlm_jobs.capture_for_review", side_effect=RuntimeError("queue unavailable")):
            uploaded = self.upload(session)
        self.assertEqual(uploaded["vlm_status"], "unavailable")
        self.assertEqual(uploaded["suspicious_score"], 0)
        proposal = self.proposals(session)[0]
        self.assertEqual(proposal["status"], "pending")
        self.assertEqual(self.client.get(proposal["snapshot_url"], headers=self.admin).status_code, 200)

    def test_duplicate_frames_do_not_duplicate_an_unresolved_proposal_or_evidence(self):
        session = self.create()
        first = self.upload(session, enabled=False)
        with patch.object(face_analysis, "COOLDOWN_SECONDS", 0):
            second = self.upload(session, enabled=False)
        self.assertEqual(first["visual_proposals"][0]["id"], second["visual_proposals"][0]["id"])
        self.assertFalse(second["snapshot_saved"])
        self.assertEqual(len(self.proposals(session)), 1)
        self.assertEqual(second["suspicious_score"], 0)

    def test_only_supported_proposal_scores_from_a_mixed_result(self):
        session = self.create()
        uploaded = self.upload(session, ("phone_detected", "book_detected"))
        packet = self.packet(uploaded["vlm_review_id"])
        self.complete(packet, self.result(packet, {"book_detected": "not_supported"}))
        self.assertEqual(self.status(session)["suspicious_score"], 10)
        proposals = {row["event_type"]: row for row in self.proposals(session)}
        self.assertEqual(proposals["phone_detected"]["status"], "vlm_supported")
        self.assertEqual(proposals["book_detected"]["status"], "vlm_rejected")
        self.assertIsNone(proposals["book_detected"]["accepted_event_id"])

    def test_general_positive_assessment_does_not_approve_any_proposal(self):
        session = self.create()
        uploaded = self.upload(session)
        packet = self.packet(uploaded["vlm_review_id"])
        self.complete(packet, {**ASSESSMENT, "findings": [{**ASSESSMENT["findings"][0], "frame_indices": [0]}]})
        self.assertEqual(self.proposals(session)[0]["status"], "inconclusive")
        self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_background_object_wrong_fact_and_uncertain_attribution_never_score(self):
        for change in ({"attribution": "other_person"}, {"attribution": "unclear"}, {"observed_fact": "book"}):
            with self.subTest(change=change):
                session = self.create()
                uploaded = self.upload(session)
                packet = self.packet(uploaded["vlm_review_id"])
                result = self.result(packet)
                result["proposal_checks"][0].update(change)
                self.complete(packet, result)
                self.assertEqual(self.proposals(session)[0]["status"], "inconclusive")
                self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_unrelated_frame_unknown_id_and_wrong_event_type_cannot_approve(self):
        changes = ({"frame_indices": [99]}, {"proposal_id": "f" * 32}, {"event_type": "book_detected"})
        for change in changes:
            with self.subTest(change=change):
                session = self.create()
                uploaded = self.upload(session)
                packet = self.packet(uploaded["vlm_review_id"])
                result = self.result(packet)
                result["proposal_checks"][0].update(change)
                self.complete(packet, result)
                self.assertEqual(self.proposals(session)[0]["status"], "inconclusive")
                self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_valid_context_frame_is_not_a_substitute_for_the_triggering_frame(self):
        session = self.create()
        now = datetime.utcnow()
        with SessionLocal() as db:
            for seconds in (9, 6):
                db.add(VlmFrame(session_id=session["session_id"], image_encrypted=encrypt(JPEG.tobytes()).decode(), created_at=now - timedelta(seconds=seconds)))
            db.commit()
        uploaded = self.upload(session)
        packet = self.packet(uploaded["vlm_review_id"])
        anchor = packet["proposals"][0]["evidence_frame_index"]
        self.assertNotEqual(anchor, 0)
        result = self.result(packet)
        result["proposal_checks"][0]["frame_indices"] = [0]
        self.complete(packet, result)
        self.assertEqual(self.proposals(session)[0]["status"], "inconclusive")
        self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_provider_failure_is_unavailable_and_unscored(self):
        session = self.create()
        uploaded = self.upload(session)
        with patch("app.services.vlm_graph.describe_frames", new=AsyncMock(side_effect=ProviderError("provider_timeout", True))):
            self.assertTrue(asyncio.run(process_one(replace(CONFIG, max_attempts=1))))
        self.assertEqual(self.proposals(session)[0]["status"], "unavailable")
        self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_queue_pressure_does_not_accept_and_worker_can_queue_saved_image_later(self):
        other = self.create()
        with SessionLocal() as db:
            db.add(VlmReview(id="e" * 32, session_id=other["session_id"], status="queued", provider=CONFIG.provider,
                             model=CONFIG.model, config_fingerprint=CONFIG.fingerprint,
                             input_encrypted=encrypt(json.dumps(context_packet()).encode()).decode(), frame_count=3,
                             created_at=datetime.utcnow(), attempts=0))
            db.commit()
        config = replace(CONFIG, max_pending=1)
        session = self.create()
        uploaded = self.upload(session, config=config)
        self.assertEqual(uploaded["vlm_status"], "queue_full")
        self.assertEqual(uploaded["suspicious_score"], 0)
        self.assertIsNone(self.proposals(session)[0]["vlm_review_id"])
        with SessionLocal() as db:
            db.get(VlmReview, "e" * 32).status = "completed"
            db.commit()
        self.assertFalse(asyncio.run(process_one(config)))
        self.assertIsNone(self.proposals(session)[0]["vlm_review_id"])
        self.assertEqual(self.request_review(session, config).status_code, 202)
        proposal = self.proposals(session)[0]
        self.assertTrue(proposal["vlm_review_id"])
        saved = self.packet(proposal["vlm_review_id"])
        check = saved["proposals"][0]
        self.assertEqual(saved["frames"][check["evidence_frame_index"]]["timestamp"], proposal["created_at"])
        self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_repeated_completion_with_the_same_lease_cannot_duplicate_points(self):
        session = self.create()
        uploaded = self.upload(session)
        packet = self.packet(uploaded["vlm_review_id"])
        job_id, token, _ = claim_job(CONFIG, datetime.utcnow())
        for _ in range(2):
            finish_job(job_id, token, CONFIG, result=self.result(packet))
        status = self.status(session)
        self.assertEqual(status["suspicious_score"], 10)
        self.assertEqual(len([event for event in status["events"] if event["event_type"] == "phone_detected"]), 1)

    def test_stale_proposal_update_cannot_overwrite_human_review(self):
        from sqlalchemy.orm.exc import StaleDataError
        session = self.create()
        self.upload(session, enabled=False)
        proposal_id = self.proposals(session)[0]["id"]
        with SessionLocal() as first, SessionLocal() as second:
            human = first.get(VisualProposal, proposal_id)
            stale = second.get(VisualProposal, proposal_id)
            human.status = "human_rejected"
            first.commit()
            stale.status = "vlm_supported"
            with self.assertRaises(StaleDataError):
                second.commit()
            second.rollback()
        self.assertEqual(self.proposals(session)[0]["status"], "human_rejected")

    def test_new_proposal_is_never_attached_to_an_already_frozen_review(self):
        session = self.create()
        first = self.upload(session)
        original = self.packet(first["vlm_review_id"])
        self.upload(session, ("book_detected",))
        proposals = {row["event_type"]: row for row in self.proposals(session)}
        self.assertIsNone(proposals["book_detected"]["vlm_review_id"])
        self.assertEqual([p["event_type"] for p in original["proposals"]], ["phone_detected"])
        self.complete(original)
        self.assertEqual(self.status(session)["suspicious_score"], 10)
        self.assertFalse(asyncio.run(process_one(CONFIG)))
        self.assertIsNone(next(row for row in self.proposals(session) if row["event_type"] == "book_detected")["vlm_review_id"])
        self.assertEqual(self.request_review(session, now=datetime.utcnow() + timedelta(seconds=61)).status_code, 202)
        proposals = {row["event_type"]: row for row in self.proposals(session)}
        book = proposals["book_detected"]
        self.assertTrue(book["vlm_review_id"])
        self.assertNotEqual(book["vlm_review_id"], first["vlm_review_id"])
        next_packet = self.packet(book["vlm_review_id"])
        check = next(p for p in next_packet["proposals"] if p["proposal_id"] == book["id"])
        self.assertEqual(next_packet["frames"][check["evidence_frame_index"]]["timestamp"], book["created_at"])

    def test_policy_change_and_point_reduction_are_respected_at_completion(self):
        session = self.create()
        uploaded = self.upload(session, ("book_detected",))
        packet = self.packet(uploaded["vlm_review_id"])
        self.client.put(f"/sessions/{session['session_id']}/scoring-config", headers=self.admin, json={"allow_books": True})
        self.complete(packet)
        self.assertEqual(self.status(session)["suspicious_score"], 0)
        self.assertEqual(self.proposals(session)[0]["status"], "inconclusive")
        session = self.create()
        uploaded = self.upload(session)
        packet = self.packet(uploaded["vlm_review_id"])
        self.client.put(f"/sessions/{session['session_id']}/scoring-config", headers=self.admin, json={"phone_detected_points": 0})
        self.complete(packet)
        self.assertEqual(self.status(session)["suspicious_score"], 0)
        self.assertEqual(self.proposals(session)[0]["status"], "vlm_supported")

    def test_human_override_is_explicit_audited_idempotent_and_not_overwritten(self):
        session = self.create()
        uploaded = self.upload(session)
        packet = self.packet(uploaded["vlm_review_id"])
        proposal = self.proposals(session)[0]
        path = f"/sessions/{session['session_id']}/visual-proposals/{proposal['id']}/review"
        body = {"decision": "reject", "reason": "Reviewer confirmed this belongs to a background person"}
        self.assertEqual(self.client.post(path, headers=self.other_admin, json=body).status_code, 404)
        self.assertIn(self.client.post(path, headers=self.token(session), json=body).status_code, (401, 403))
        self.assertEqual(self.client.post(path, headers=self.admin, json={"decision": "accept", "reason": "   "}).status_code, 422)
        rejected = self.client.post(path, headers=self.admin, json=body)
        self.assertEqual(rejected.status_code, 200, rejected.text)
        self.complete(packet)
        self.assertEqual(self.proposals(session)[0]["status"], "human_rejected")
        self.assertEqual(self.status(session)["suspicious_score"], 0)
        for _ in range(2):
            accepted = self.client.post(path, headers=self.admin, json={"decision": "accept", "reason": "Human reviewed the original image and exam rules"})
            self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(self.status(session)["suspicious_score"], 10)
        self.client.post(path, headers=self.admin, json=body)
        self.assertEqual(self.status(session)["suspicious_score"], 0)

    def test_proposal_evidence_is_admin_scoped_and_deleted_with_session(self):
        session = self.create()
        self.upload(session, enabled=False)
        proposal = self.proposals(session)[0]
        self.assertEqual(self.client.get(proposal["snapshot_url"], headers=self.admin).status_code, 200)
        self.assertIn(self.client.get(proposal["snapshot_url"], headers=self.token(session)).status_code, (401, 403))
        self.assertEqual(self.client.get(proposal["snapshot_url"], headers=self.other_admin).status_code, 404)
        self.client.delete(f"/sessions/{session['session_id']}?reason=Test%20cleanup", headers=self.admin)
        with SessionLocal() as db:
            self.assertIsNone(db.get(VisualProposal, proposal["id"]))
