"""Real LangGraph execution and durable VLM jobs; hosted calls are mocked."""
import asyncio
import base64
from dataclasses import replace
from datetime import datetime, timedelta
import json
import os
import unittest
from unittest.mock import AsyncMock, patch

import cv2
import httpx
import numpy as np

from test_helpers import ServiceCase
from test_context_rules import scene
from app.schemas.api_models import DEFAULT_SCORING_CONFIG
from app.core.database import SessionLocal
from app.models.data_models import ProctorSession, VlmFrame, VlmReview, VisualProposal
from app.core.evidence_storage import decrypt, encrypt
from app.services.vlm_config import VlmSettings, settings, validate
from app.services.vlm_graph import build_graph, run_graph, validate_result
from app.services.vlm_jobs import capture_for_review, claim_job, finish_job, maintain_jobs, process_one, queue_review
from app.services.vlm_provider import ProviderError, describe_frames

CONFIG = VlmSettings(True, "gemini", "test-vision", "https://generativelanguage.googleapis.com/v1beta/openai", "fake-test-key")
IMAGE = np.full((100, 120, 3), 128, dtype=np.uint8)
_, JPEG = cv2.imencode(".jpg", IMAGE)
ASSESSMENT = {
    "assessment": "review_recommended", "summary": "A phone-shaped object is visible near the foreground person's hand.",
    "findings": [{"kind": "visible_object", "description": "Phone-shaped object visible near the hand.", "attribution": "candidate", "frame_indices": [1, 2]}],
    "limitations": ["Sampled images cannot establish intent or activities outside the camera view."],
    "proposal_checks": [],
}


def packet():
    now = datetime.utcnow()
    return {
        "review_mode": "admin_requested",
        "frames": [{"timestamp": (now - timedelta(seconds=6 - 3 * i)).isoformat() + "Z", "image_base64": base64.b64encode(JPEG.tobytes()).decode()} for i in range(3)],
        "policy": {"shared_exam_room": True, "allow_scratch_paper": True, "allow_books": False},
        "signals": ["observation_head_orientation"],
    }


class GraphTests(unittest.IsolatedAsyncioTestCase):
    def test_laptop_verdict_cannot_validate_a_new_review(self):
        proposal_id = "a" * 32
        context = packet()
        context["proposals"] = [{"proposal_id": proposal_id, "event_type": "second_laptop_detected", "evidence_frame_index": 0}]
        verdict = {**ASSESSMENT, "proposal_checks": [{"proposal_id": proposal_id,
            "event_type": "second_laptop_detected", "verdict": "supported",
            "observed_fact": "two_laptops", "attribution": "candidate",
            "frame_indices": [0], "reason": "Two laptops visible"}]}
        self.assertFalse(validate_result({"raw": json.dumps(verdict), "packet": context})["valid"])

    async def test_real_graph_passes_frames_and_policy_to_provider(self):
        provider = AsyncMock(return_value=json.dumps(ASSESSMENT))
        graph = build_graph(CONFIG, provider)
        self.assertIn("validate_evidence", graph.get_graph().nodes)
        result = await graph.ainvoke({"packet": packet()})
        self.assertTrue(result["valid"])
        self.assertEqual(result["result"], ASSESSMENT)
        self.assertIn('"shared_exam_room": true', provider.call_args.args[1])
        self.assertIn("Mouth movement does not establish speech", provider.call_args.args[1])
        self.assertEqual(len(provider.call_args.args[2]), 3)

    async def test_invalid_json_extra_actions_and_invalid_frame_citations_become_uncertain(self):
        invalid_ref = {**ASSESSMENT, "findings": [{**ASSESSMENT["findings"][0], "frame_indices": [99]}]}
        for raw in ("not json", json.dumps({**ASSESSMENT, "terminate_exam": True}), json.dumps(invalid_ref)):
            with self.subTest(raw=raw):
                result = await build_graph(CONFIG, AsyncMock(return_value=raw)).ainvoke({"packet": packet()})
                self.assertEqual(result["result"]["assessment"], "insufficient_evidence")
                self.assertEqual(result["result"]["findings"], [])

    async def test_movement_and_background_people_cannot_alone_support_a_recommendation(self):
        for finding in ({"kind": "ordinary_movement", "attribution": "candidate"}, {"kind": "visible_object", "attribution": "other_person"}):
            raw = {**ASSESSMENT, "findings": [{**ASSESSMENT["findings"][0], **finding}]}
            result = await build_graph(CONFIG, AsyncMock(return_value=json.dumps(raw))).ainvoke({"packet": packet()})
            self.assertEqual(result["result"]["assessment"], "insufficient_evidence")

    async def test_tracing_is_disabled_and_graph_runs_without_external_checkpoints(self):
        with patch("app.services.vlm_graph.describe_frames", new=AsyncMock(return_value=json.dumps(ASSESSMENT))), patch("app.services.vlm_graph.tracing_context", wraps=__import__('langsmith').tracing_context) as tracing:
            result = await run_graph(CONFIG, packet())
        tracing.assert_called_once_with(enabled=False)
        self.assertEqual(result, ASSESSMENT)


class ProviderTests(unittest.IsolatedAsyncioTestCase):
    async def request_with(self, config, handler):
        original = httpx.AsyncClient
        with patch("app.services.vlm_provider.httpx.AsyncClient", side_effect=lambda **kwargs: original(transport=httpx.MockTransport(handler), **kwargs)):
            return await describe_frames(config, "Describe visible evidence", packet()["frames"])

    async def test_providers_have_ordered_images_and_structured_schema(self):
        for config in (CONFIG, replace(CONFIG, provider="runpod", base_url="https://api.runpod.ai/v2/test/openai/v1"), replace(CONFIG, provider="openai", model="gpt-5.4-mini", base_url="https://api.openai.com/v1")):
            def handler(request):
                body = json.loads(request.content)
                self.assertEqual(str(request.url), config.base_url + "/chat/completions")
                self.assertEqual(request.headers["authorization"], "Bearer fake-test-key")
                self.assertFalse(request.url.query)
                self.assertEqual(body["response_format"]["type"], "json_schema")
                images = [p for p in body["messages"][1]["content"] if p["type"] == "image_url"]
                self.assertEqual(len(images), 3)
                self.assertTrue(all(p["image_url"]["url"].startswith("data:image/jpeg;base64,") for p in images))
                self.assertNotIn("tools", body)
                if config.provider == "openai":
                    self.assertFalse(body["store"])
                    self.assertEqual(body["max_completion_tokens"], 2048)
                    self.assertEqual(body["reasoning_effort"], "none")
                    self.assertNotIn("max_tokens", body)
                    self.assertNotIn("temperature", body)
                return httpx.Response(200, json={"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(ASSESSMENT)}}]})
            self.assertEqual(await self.request_with(config, handler), json.dumps(ASSESSMENT))

    async def test_provider_errors_do_not_expose_bodies_or_credentials(self):
        for status, code, retryable in ((429, "provider_rate_limited", True), (503, "provider_unavailable", True), (401, "provider_rejected_request", False), (302, "provider_rejected_request", False)):
            with self.subTest(status=status), self.assertRaises(ProviderError) as failure:
                await self.request_with(CONFIG, lambda _request: httpx.Response(status, text="private-provider-content fake-test-key"))
            self.assertEqual(str(failure.exception), code)
            self.assertEqual(failure.exception.retryable, retryable)
            self.assertEqual(failure.exception.status_code, status)

    async def test_truncated_output_and_oversize_response_are_rejected(self):
        responses = [
            httpx.Response(200, json={"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}),
            httpx.Response(200, text="x" * 131073),
        ]
        for response in responses:
            with self.assertRaises(ProviderError):
                await self.request_with(CONFIG, lambda _request: response)


class ConfigTests(unittest.TestCase):
    def test_openai_uses_private_key_and_fixed_official_endpoint(self):
        env = {"VLM_ENABLED": "true", "VLM_PROVIDER": "openai", "OPENAI_API_KEY": "fake-openai-key", "VLM_BASE_URL": "https://untrusted.example/v1"}
        with patch.dict(os.environ, env, clear=True):
            config = settings()
            self.assertEqual(config.base_url, "https://api.openai.com/v1")
            self.assertEqual(config.model, "gpt-5.4-mini")
            self.assertEqual(config.api_key, "fake-openai-key")
            self.assertEqual(config.missing, [])
            self.assertNotIn("fake-openai-key", repr(config))
            validate()
        with patch.dict(os.environ, {"VLM_ENABLED": "true", "VLM_PROVIDER": "openai"}, clear=True):
            with self.assertRaises(RuntimeError):
                validate()

    def test_enabled_provider_requires_a_key_and_endpoint_uses_https(self):
        with patch.dict(os.environ, {"VLM_ENABLED": "true", "VLM_PROVIDER": "gemini", "VLM_API_KEY": "", "GEMINI_API_KEY": "", "GOOGLE_API_KEY": ""}):
            with self.assertRaises(RuntimeError):
                validate()
        with patch.dict(os.environ, {"VLM_PROVIDER": "runpod", "VLM_BASE_URL": "http://insecure.example/v1"}):
            with self.assertRaises(ValueError):
                settings()


class VlmJobTests(ServiceCase):
    def test_historical_laptop_review_remains_readable(self):
        session = self.create()
        review_id = self.seed(session, status="completed")
        result = {**ASSESSMENT, "proposal_checks": [{"proposal_id": "a" * 32,
            "event_type": "second_laptop_detected", "verdict": "supported",
            "observed_fact": "two_laptops", "attribution": "candidate",
            "frame_indices": [0], "reason": "Historical laptop review"}]}
        with SessionLocal() as db:
            db.get(VlmReview, review_id).result_encrypted = encrypt(json.dumps(result).encode()).decode()
            db.commit()
        response = self.client.get(f"/sessions/{session['session_id']}/vlm-reviews/{review_id}", headers=self.admin)
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["result"]["proposal_checks"], result["proposal_checks"])

    def setUp(self):
        # This database is the disposable test_helpers database. Independent
        # cases must not claim jobs left by another test's synthetic session.
        with SessionLocal() as db:
            db.query(VisualProposal).delete(synchronize_session=False)
            db.query(VlmReview).delete(synchronize_session=False)
            db.query(VlmFrame).delete(synchronize_session=False)
            db.commit()

    def seed(self, session, *, config=CONFIG, status="queued"):
        now = datetime.utcnow()
        import uuid
        row = VlmReview(id=uuid.uuid4().hex, session_id=session["session_id"], status=status, provider=config.provider, model=config.model,
                        config_fingerprint=config.fingerprint, input_encrypted=encrypt(json.dumps(packet()).encode()).decode(), frame_count=3,
                        created_at=now, attempts=0)
        with SessionLocal() as db:
            db.add(row)
            db.commit()
            return row.id

    def test_only_admin_request_queues_encrypted_frames_and_context_review_is_advisory(self):
        session = self.create()
        sid, now = session["session_id"], datetime.utcnow()
        with SessionLocal() as db:
            for seconds in (7, 4):
                db.add(VlmFrame(session_id=sid, image_encrypted=encrypt(JPEG.tobytes()).decode(), created_at=now - timedelta(seconds=seconds)))
            db.commit()
        auth, path = self.token(session), f"/sessions/{sid}"
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        provider = AsyncMock(return_value=json.dumps(ASSESSMENT))
        with scene(), patch("app.services.vlm_jobs.settings", return_value=CONFIG), patch("app.services.vlm_graph.describe_frames", new=provider):
            response = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": challenge}, files={"frame": ("sample.jpg", JPEG.tobytes(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["vlm_status"], "manual_only")
        self.assertFalse(response.json()["vlm_required"])
        with patch("app.services.vlm_graph.describe_frames", new=provider):
            self.assertFalse(asyncio.run(process_one(CONFIG)))
        provider.assert_not_awaited()
        for headers in (auth, {}, self.other_admin):
            self.assertIn(self.client.post(path + "/vlm-reviews", headers=headers).status_code, (401, 403, 404))
        with patch("app.api.vlm_api.settings", return_value=CONFIG):
            requested = self.client.post(path + "/vlm-reviews", headers=self.admin)
        self.assertEqual(requested.status_code, 202, requested.text)
        review_id = requested.json()["id"]
        with SessionLocal() as db:
            row = db.get(VlmReview, review_id)
            self.assertNotIn("image_base64", row.input_encrypted)
            self.assertEqual(len(json.loads(decrypt(row.input_encrypted.encode()))["frames"]), 3)
        with patch("app.services.vlm_graph.describe_frames", new=provider):
            self.assertTrue(asyncio.run(process_one(CONFIG)))
        provider.assert_awaited_once()
        result = self.client.get(path + "/vlm-reviews/" + review_id, headers=self.admin)
        self.assertEqual(result.status_code, 200, result.text)
        self.assertEqual(result.json()["result"]["assessment"], "review_recommended")
        self.assertTrue(result.json()["advisory_only"])
        detail = self.client.get(path, headers=auth).json()
        self.assertEqual(detail["suspicious_score"], 0)
        self.assertFalse(detail["review_required"])
        self.assertFalse(detail["terminate_exam"])
        self.assertTrue(detail["last_frame_at"])
        with SessionLocal() as db:
            self.assertNotIn("phone-shaped", db.get(VlmReview, review_id).result_encrypted)

    def test_buffer_is_bounded_and_each_session_has_at_most_one_pending_job(self):
        session = self.create()
        now = datetime.utcnow()
        with SessionLocal() as db, patch("app.services.vlm_jobs.settings", return_value=CONFIG):
            stored = db.get(ProctorSession, session["session_id"])
            for i in range(8):
                result = capture_for_review(db, stored, IMAGE, {"triggered_events": [], "observations": []}, DEFAULT_SCORING_CONFIG, now + timedelta(seconds=3 * i))
            db.commit()
            self.assertLessEqual(db.query(VlmFrame).filter_by(session_id=stored.id).count(), CONFIG.max_frames)
            self.assertEqual(db.query(VlmReview).filter_by(session_id=stored.id).count(), 0)
            self.assertEqual(result["vlm_status"], "manual_only")
            first = queue_review(db, stored, CONFIG, now + timedelta(seconds=22), DEFAULT_SCORING_CONFIG, ["manual_review_requested"])
            second = queue_review(db, stored, CONFIG, now + timedelta(seconds=23), DEFAULT_SCORING_CONFIG, ["manual_review_requested"])
            self.assertEqual(first["vlm_review_id"], second["vlm_review_id"])
            self.assertEqual(db.query(VlmReview).filter_by(session_id=stored.id).count(), 1)
            db.commit()

    def test_legacy_automatic_job_is_cancelled_without_calling_provider(self):
        session = self.create()
        review_id = self.seed(session)
        with SessionLocal() as db:
            row = db.get(VlmReview, review_id)
            legacy = json.loads(decrypt(row.input_encrypted.encode()))
            legacy.pop("review_mode")
            row.input_encrypted = encrypt(json.dumps(legacy).encode()).decode()
            db.commit()
        provider = AsyncMock()
        with patch("app.services.vlm_graph.describe_frames", new=provider):
            self.assertFalse(asyncio.run(process_one(CONFIG)))
        provider.assert_not_awaited()
        with SessionLocal() as db:
            row = db.get(VlmReview, review_id)
            self.assertEqual(row.status, "skipped")
            self.assertEqual(row.error_code, "automatic_review_disabled")

    def test_lease_recovery_and_stale_completion_cannot_overwrite_new_claim(self):
        session, now = self.create(), datetime.utcnow()
        job_id = self.seed(session)
        first = claim_job(CONFIG, now + timedelta(seconds=1))
        self.assertFalse(claim_job(CONFIG, now + timedelta(seconds=2)))
        second = claim_job(CONFIG, now + timedelta(seconds=CONFIG.timeout_seconds + 32))
        self.assertEqual(first[0], second[0])
        self.assertNotEqual(first[1], second[1])
        finish_job(job_id, first[1], CONFIG, result=ASSESSMENT)
        with SessionLocal() as db:
            self.assertEqual(db.get(VlmReview, job_id).status, "running")
        finish_job(job_id, second[1], CONFIG, result=ASSESSMENT)
        with SessionLocal() as db:
            self.assertEqual(db.get(VlmReview, job_id).status, "completed")

    def test_retryable_error_is_bounded_and_configuration_changes_block_old_jobs(self):
        session = self.create()
        job_id = self.seed(session)
        first = claim_job(CONFIG, datetime.utcnow())
        finish_job(job_id, first[1], CONFIG, error=ProviderError("provider_timeout", True))
        with SessionLocal() as db:
            row = db.get(VlmReview, job_id)
            self.assertEqual(row.status, "queued")
            next_attempt = row.lease_expires_at + timedelta(seconds=1)
        second = claim_job(CONFIG, next_attempt)
        finish_job(job_id, second[1], CONFIG, error=ProviderError("provider_timeout", True))
        with SessionLocal() as db:
            self.assertEqual(db.get(VlmReview, job_id).status, "failed")
        changed_job = self.seed(self.create())
        self.assertIsNone(claim_job(replace(CONFIG, model="changed-model"), datetime.utcnow()))
        with SessionLocal() as db:
            self.assertEqual(db.get(VlmReview, changed_job).status, "failed")

    def test_admin_and_tenant_access_and_session_deletion_cover_vlm_evidence(self):
        session = self.create()
        job_id = self.seed(session)
        path = f"/sessions/{session['session_id']}/vlm-reviews/{job_id}"
        self.assertEqual(self.client.get(path, headers=self.other_admin).status_code, 404)
        self.assertIn(self.client.get(path, headers=self.token(session)).status_code, (401, 403))
        self.assertEqual(self.client.get(path).status_code, 401)
        result = self.client.get(path, headers=self.admin)
        self.assertEqual(result.status_code, 200)
        frame = self.client.get(result.json()["frame_urls"][0], headers=self.admin)
        self.assertTrue(frame.content.startswith(b"\xff\xd8"))
        self.assertEqual(self.client.get(path + "/frames/99", headers=self.admin).status_code, 404)
        self.assertEqual(self.client.get("/vlm/status", headers=self.token(session)).status_code, 401)
        self.assertEqual(self.client.delete(f"/sessions/{session['session_id']}?reason=Remove%20test%20data", headers=self.admin).status_code, 200)
        with SessionLocal() as db:
            self.assertIsNone(db.get(VlmReview, job_id))
        self.assertFalse(asyncio.run(process_one(CONFIG)))

    def test_expired_jobs_are_skipped_and_buffer_failure_does_not_break_frame_upload(self):
        session, now = self.create(), datetime.utcnow()
        job_id = self.seed(session)
        maintain_jobs(CONFIG, now + timedelta(seconds=CONFIG.max_age_seconds + 2))
        with SessionLocal() as db:
            self.assertEqual(db.get(VlmReview, job_id).status, "skipped")
        auth, path = self.token(session), f"/sessions/{session['session_id']}"
        challenge = self.client.post(path + "/frame-challenge", headers=auth).json()["challenge"]
        with scene(), patch("app.services.vlm_jobs.capture_for_review", side_effect=RuntimeError("private error")):
            response = self.client.post(path + "/analyze-frame", headers={**auth, "X-Frame-Challenge": challenge}, files={"frame": ("sample.jpg", JPEG.tobytes(), "image/jpeg")})
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["vlm_status"], "unavailable")
        self.assertTrue(self.client.get(path, headers=auth).json()["last_frame_at"])
        self.assertNotIn("private error", response.text)
