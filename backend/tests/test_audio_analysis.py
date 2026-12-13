"""Spectral voice detection, compressed audio evidence, and deletion cleanup tests."""
from io import BytesIO
import os
from pathlib import Path
import wave
from unittest.mock import patch

import numpy as np

from test_helpers import ServiceCase
import test_exam_delivery as delivery
from app.api.attempt_api import ExamPolicy
from app.core.database import SessionLocal
from app.models.data_models import CourseExamAttempt, ProctorEvent


def _make_wav(samples: np.ndarray, sample_rate: int = 16000) -> bytes:
    pcm16 = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    buf = BytesIO()
    with wave.open(buf, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(sample_rate)
        writer.writeframes(pcm16.tobytes())
    return buf.getvalue()


def _speech_wav(duration_sec: float = 0.9, sample_rate: int = 16000) -> bytes:
    t = np.linspace(0, duration_sec, int(sample_rate * duration_sec), endpoint=False)
    signal = (
        0.18 * np.sin(2 * np.pi * 440.0 * t)
        + 0.14 * np.sin(2 * np.pi * 880.0 * t)
        + 0.10 * np.sin(2 * np.pi * 1320.0 * t)
    )
    return _make_wav(signal, sample_rate)


def _silence_wav(duration_sec: float = 0.8, sample_rate: int = 16000) -> bytes:
    return _make_wav(np.zeros(int(sample_rate * duration_sec), dtype=np.float32), sample_rate)


def _non_speech_tone_wav(freq: float = 6500.0, duration_sec: float = 0.8, sample_rate: int = 16000) -> bytes:
    t = np.linspace(0, duration_sec, int(sample_rate * duration_sec), endpoint=False)
    return _make_wav(0.25 * np.sin(2 * np.pi * freq * t), sample_rate)


class AudioAnalysisTests(ServiceCase):
    def test_clean_or_non_speech_audio_is_not_stored_and_speech_saves_compressed_clip(self):
        session = self.create(candidate_name="Tunde")
        path = f"/sessions/{session['session_id']}"
        auth = self.token(session)

        silent = self.client.post(
            path + "/analyze-audio",
            headers=auth,
            files={"audio": ("silent.wav", _silence_wav(), "audio/wav")},
        )
        self.assertEqual(silent.status_code, 200, silent.text)
        self.assertFalse(silent.json()["speech_detected"])
        self.assertFalse(silent.json()["audio_saved"])
        self.assertIsNone(silent.json()["audio_url"])
        self.assertEqual(silent.json()["suspicious_score"], 0)

        out_of_band = self.client.post(
            path + "/analyze-audio",
            headers=auth,
            files={"audio": ("whistle.wav", _non_speech_tone_wav(6500.0), "audio/wav")},
        )
        self.assertEqual(out_of_band.status_code, 200, out_of_band.text)
        self.assertFalse(out_of_band.json()["speech_detected"])
        self.assertFalse(out_of_band.json()["audio_saved"])

        # Evidence folder must remain empty for clean audio.
        evidence_dir = Path(os.environ["EVIDENCE_DIR"]) / f"session_{session['session_id']}"
        self.assertFalse(evidence_dir.exists() and list(evidence_dir.iterdir()))

        raw_speech = _speech_wav()
        spoken = self.client.post(
            path + "/analyze-audio",
            headers=auth,
            files={"audio": ("speech.wav", raw_speech, "audio/wav")},
        )
        self.assertEqual(spoken.status_code, 200, spoken.text)
        body = spoken.json()
        self.assertTrue(body["speech_detected"])
        self.assertTrue(body["audio_saved"])
        self.assertGreater(body["confidence"], 0.5)
        self.assertIsNotNone(body["event_id"])
        self.assertEqual(body["suspicious_score"], 5)
        self.assertIn("Tunde,", body["spoken_warning"])
        self.assertIn("submit your attempt", body["spoken_warning"])

        audio_url = body["audio_url"]
        self.assertTrue(audio_url.endswith("/audio"))

        # Events list exposes audio_url and keeps snapshot_url null for audio events.
        events = self.client.get(path + "/events", headers=auth).json()
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["audio_url"], audio_url)
        self.assertIsNone(events[0]["snapshot_url"])
        self.assertEqual(self.client.get(f"{path}/events/{events[0]['id']}/snapshot", headers=self.admin).status_code, 404)

        # Stored file on EFS is encrypted and smaller than raw 16kHz WAV.
        files = list(evidence_dir.iterdir())
        self.assertEqual(len(files), 1)
        stored_bytes = files[0].read_bytes()
        self.assertFalse(stored_bytes.startswith(b"RIFF"))
        self.assertTrue(files[0].name.endswith(".wav.gz.enc"))

        # Playback requires authorized admin in the same org.
        self.assertEqual(self.client.get(audio_url, headers=auth).status_code, 403)
        self.assertEqual(self.client.get(audio_url, headers=self.other_admin).status_code, 404)
        clip = self.client.get(audio_url, headers=self.admin)
        self.assertEqual(clip.status_code, 200)
        self.assertEqual(clip.headers["content-type"], "audio/wav")
        self.assertTrue(clip.content.startswith(b"RIFF"))
        self.assertEqual(clip.content[8:12], b"WAVE")

        # Cooldown prevents duplicate event/clip spam within 5s.
        cooldown_hit = self.client.post(
            path + "/analyze-audio",
            headers=auth,
            files={"audio": ("speech2.wav", raw_speech, "audio/wav")},
        )
        self.assertEqual(cooldown_hit.status_code, 200)
        self.assertTrue(cooldown_hit.json()["speech_detected"])
        self.assertFalse(cooldown_hit.json()["audio_saved"])
        self.assertEqual(cooldown_hit.json()["suspicious_score"], 5)

        # Deleting the session removes encrypted audio evidence too.
        deleted = self.client.delete(f"{path}?reason=Test%20audio%20cleanup", headers=self.admin)
        self.assertEqual(deleted.status_code, 200)
        self.assertFalse(evidence_dir.exists())

    def test_invalid_oversized_and_unsupported_audio_rejections(self):
        session = self.create()
        path = f"/sessions/{session['session_id']}"
        auth = self.token(session)

        self.assertEqual(
            self.client.post(path + "/analyze-audio", headers=auth, files={"audio": ("empty.wav", b"", "audio/wav")}).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(path + "/analyze-audio", headers=auth, files={"audio": ("bad.bin", b"not-audio", "application/octet-stream")}).status_code,
            415,
        )
        self.assertEqual(
            self.client.post(
                path + "/analyze-audio",
                headers=auth,
                files={"audio": ("tiny.wav", _make_wav(np.zeros(800, dtype=np.float32)), "audio/wav")},
            ).status_code,
            400,
        )
        self.assertEqual(
            self.client.post(
                path + "/analyze-audio",
                headers=auth,
                files={"audio": ("huge.wav", b"RIFF" + b"0" * 1_100_000, "audio/wav")},
            ).status_code,
            413,
        )
        with patch("app.ml.audio_analysis.subprocess.run", side_effect=FileNotFoundError()):
            webm = self.client.post(
                path + "/analyze-audio",
                headers=auth,
                files={"audio": ("clip.webm", b"\x1a\x45\xdf\xa3" + b"\x00" * 64, "audio/webm")},
            )
            self.assertEqual(webm.status_code, 415)

    def test_active_exam_attempt_records_voice_warning_and_respects_policy_toggle(self):
        delivery.ExamDeliveryTests.setUp(self)
        delivery.ExamDeliveryTests.ready_camera(self)
        start = self.client.post(self.base + "/start", headers=self.headers, json=self.monitor)
        self.assertEqual(start.status_code, 200, start.text)
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued["attempt_id"])
            policy = ExamPolicy.model_validate_json(attempt.policy_json)
            policy.voice_warning_points = 5
            policy.voice_warning_limit = 2
            policy.end_on_voice_limit = True
            attempt.policy_json = policy.model_dump_json()
            db.commit()

        session_path = f"/sessions/{self.issued['session_id']}"
        spoken = self.client.post(
            session_path + "/analyze-audio",
            headers=self.headers,
            files={"audio": ("speech.wav", _speech_wav(), "audio/wav")},
        )
        self.assertEqual(spoken.status_code, 200, spoken.text)
        data = spoken.json()
        self.assertTrue(data["speech_detected"])
        self.assertTrue(data["audio_saved"])
        self.assertEqual(data["voice_warning_count"], 1)
        self.assertEqual(data["exam_violation_score"], 5)
        self.assertIsNotNone(data["audio_url"])
        self.assertIn("Final warning,", data["spoken_warning"])
        self.assertIn("submit your attempt", data["spoken_warning"])

        # Disabling voice_monitoring prevents saving clips or adding warnings.
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued["attempt_id"])
            policy = ExamPolicy.model_validate_json(attempt.policy_json)
            policy.voice_monitoring = False
            attempt.policy_json = policy.model_dump_json()
            db.query(ProctorEvent).filter_by(session_id=self.issued["session_id"]).delete()
            db.commit()

        ignored = self.client.post(
            session_path + "/analyze-audio",
            headers=self.headers,
            files={"audio": ("speech.wav", _speech_wav(), "audio/wav")},
        )
        self.assertEqual(ignored.status_code, 200)
        self.assertTrue(ignored.json()["speech_detected"])
        self.assertFalse(ignored.json()["audio_saved"])
        self.assertEqual(ignored.json()["voice_warning_count"], 1)

    def test_exam_attempt_spoken_warning_respects_violation_count_threshold(self):
        delivery.ExamDeliveryTests.setUp(self)
        delivery.ExamDeliveryTests.ready_camera(self)
        self.client.post(self.base + "/start", headers=self.headers, json=self.monitor)
        with SessionLocal() as db:
            attempt = db.get(CourseExamAttempt, self.issued["attempt_id"])
            policy = ExamPolicy.model_validate_json(attempt.policy_json)
            policy.spoken_warning_after_violations = 2
            attempt.policy_json = policy.model_dump_json()
            db.commit()

        session_path = f"/sessions/{self.issued['session_id']}"
        first = self.client.post(
            session_path + "/analyze-audio",
            headers=self.headers,
            files={"audio": ("speech1.wav", _speech_wav(), "audio/wav")},
        )
        self.assertEqual(first.status_code, 200)
        self.assertEqual(first.json()["voice_warning_count"], 1)
        self.assertIsNone(first.json()["spoken_warning"])

        # Clear audio cooldown on the first warning row so the 2nd warning counts immediately.
        with SessionLocal() as db:
            row = db.query(ProctorEvent).filter_by(session_id=self.issued["session_id"], event_type="observation_exam_policy_voice").first()
            row.created_at = row.created_at.replace(year=2020)
            db.commit()

        second = self.client.post(
            session_path + "/analyze-audio",
            headers=self.headers,
            files={"audio": ("speech2.wav", _speech_wav(), "audio/wav")},
        )
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.json()["voice_warning_count"], 2)
        self.assertIn("submit your attempt", second.json()["spoken_warning"])
