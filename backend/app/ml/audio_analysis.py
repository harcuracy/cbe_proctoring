"""Local spectral voice activity detection and compressed speech-only evidence helpers."""
import gzip
from io import BytesIO
import subprocess
import wave

from fastapi import HTTPException
import numpy as np
from scipy.signal import resample_poly

from app.core.config import AUDIO_CONFIG

AUDIO_MEDIA_TYPES = {
    "wav": "audio/wav",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "mp4": "audio/mp4",
}


def detect_container(contents: bytes) -> str | None:
    """Identify supported audio container formats from magic bytes."""
    if len(contents) >= 12 and contents[:4] == b"RIFF" and contents[8:12] == b"WAVE":
        return "wav"
    if contents.startswith(b"\x1a\x45\xdf\xa3"):
        return "webm"
    if contents.startswith(b"OggS"):
        return "ogg"
    if len(contents) >= 12 and contents[4:8] == b"ftyp":
        return "mp4"
    return None


def _decode_wav(contents: bytes) -> tuple[np.ndarray, int]:
    try:
        with wave.open(BytesIO(contents), "rb") as reader:
            channels = reader.getnchannels()
            sampwidth = reader.getsampwidth()
            sample_rate = reader.getframerate()
            frame_count = reader.getnframes()
            raw = reader.readframes(frame_count)
    except (wave.Error, EOFError) as exc:
        raise HTTPException(400, "Unable to decode WAV audio clip") from exc
    if channels < 1 or sample_rate < 4000 or sampwidth not in (1, 2, 4):
        raise HTTPException(400, "Unsupported WAV audio parameters")
    if sampwidth == 1:
        pcm = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128.0) / 128.0
    elif sampwidth == 2:
        pcm = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    else:
        pcm = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648.0
    if channels > 1:
        usable = (len(pcm) // channels) * channels
        pcm = pcm[:usable].reshape(-1, channels).mean(axis=1)
    if sample_rate != AUDIO_CONFIG.target_sample_rate:
        pcm = resample_poly(pcm, AUDIO_CONFIG.target_sample_rate, sample_rate).astype(np.float32)
        sample_rate = AUDIO_CONFIG.target_sample_rate
    return np.clip(pcm, -1.0, 1.0), sample_rate


def _decode_compressed(contents: bytes) -> tuple[np.ndarray, int]:
    try:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-i",
                "pipe:0",
                "-ac",
                "1",
                "-ar",
                str(AUDIO_CONFIG.target_sample_rate),
                "-f",
                "s16le",
                "pipe:1",
            ],
            input=contents,
            capture_output=True,
            timeout=5,
            check=False,
        )
    except FileNotFoundError as exc:
        raise HTTPException(
            415,
            "Compressed container decoding requires ffmpeg; upload WAV audio or enable ffmpeg on the host",
        ) from exc
    except subprocess.TimeoutExpired as exc:
        raise HTTPException(400, "Unable to decode audio clip") from exc
    if proc.returncode != 0 or not proc.stdout:
        raise HTTPException(400, "Unable to decode audio clip")
    pcm = np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768.0
    return np.clip(pcm, -1.0, 1.0), AUDIO_CONFIG.target_sample_rate


def decode_audio(contents: bytes) -> tuple[np.ndarray, int, str]:
    """Validate uploaded audio size/container, decode to mono 16 kHz float32, and check duration."""
    if not contents:
        raise HTTPException(400, "Empty audio clip received")
    if len(contents) > AUDIO_CONFIG.max_audio_bytes:
        raise HTTPException(413, "Audio clip is too large")
    container = detect_container(contents)
    if container is None:
        raise HTTPException(415, "Only WAV, WebM, Ogg, or MP4 audio clips are accepted")
    samples, sample_rate = _decode_wav(contents) if container == "wav" else _decode_compressed(contents)
    duration_sec = len(samples) / float(sample_rate)
    if duration_sec < AUDIO_CONFIG.min_duration_seconds:
        raise HTTPException(400, "Audio clip is too short")
    if duration_sec > AUDIO_CONFIG.max_duration_seconds:
        raise HTTPException(413, "Audio clip exceeds maximum allowed duration")
    return samples, sample_rate, container


def analyze_audio_samples(samples: np.ndarray, sample_rate: int) -> dict:
    """Detect human speech activity using short-time RMS, ZCR, and 300-3400 Hz energy ratio."""
    frame_len = max(1, int(sample_rate * AUDIO_CONFIG.frame_ms / 1000))
    window = np.hanning(frame_len).astype(np.float32)
    freqs = np.fft.rfftfreq(frame_len, d=1.0 / sample_rate)
    speech_mask = (freqs >= 300.0) & (freqs <= 3400.0)

    voiced_frames = 0
    peak_rms = 0.0
    voiced_ratios: list[float] = []
    all_ratios: list[float] = []

    for start in range(0, len(samples) - frame_len + 1, frame_len):
        frame = samples[start : start + frame_len]
        rms = float(np.sqrt(np.mean(frame**2)))
        if rms > peak_rms:
            peak_rms = rms
        zcr = float(np.mean((frame[:-1] * frame[1:]) < 0))
        spectrum = np.abs(np.fft.rfft(frame * window)) ** 2
        total_energy = float(np.sum(spectrum)) + 1e-12
        band_ratio = float(np.sum(spectrum[speech_mask]) / total_energy)
        all_ratios.append(band_ratio)
        if (
            rms >= AUDIO_CONFIG.speech_rms_threshold
            and band_ratio >= AUDIO_CONFIG.speech_band_ratio_min
            and 0.005 <= zcr <= 0.35
        ):
            voiced_frames += 1
            voiced_ratios.append(band_ratio)

    duration_ms = int(round(len(samples) * 1000.0 / sample_rate))
    voiced_ms = voiced_frames * AUDIO_CONFIG.frame_ms
    speech_band_ratio = round(
        float(np.mean(voiced_ratios if voiced_ratios else (all_ratios or [0.0]))),
        3,
    )
    speech_detected = voiced_ms >= AUDIO_CONFIG.min_voiced_ms
    confidence = (
        round(
            min(
                1.0,
                0.5 * min(1.0, voiced_ms / max(AUDIO_CONFIG.min_voiced_ms, 1))
                + 0.5 * speech_band_ratio,
            ),
            3,
        )
        if speech_detected
        else 0.0
    )
    return {
        "speech_detected": speech_detected,
        "confidence": confidence,
        "duration_ms": duration_ms,
        "voiced_ms": voiced_ms,
        "peak_rms": round(peak_rms, 4),
        "speech_band_ratio": speech_band_ratio,
    }


def prepare_audio_evidence(
    samples: np.ndarray, sample_rate: int, raw_bytes: bytes, container: str
) -> tuple[bytes, str]:
    """Return compressed speech evidence bytes and the encrypted storage extension."""
    if container in ("webm", "ogg", "mp4"):
        return raw_bytes, f"{container}.enc"
    if sample_rate == 16000:
        downsampled = resample_poly(samples, 1, 2)
        target_rate = 8000
    else:
        downsampled = samples
        target_rate = sample_rate
    pcm16 = (np.clip(downsampled, -1.0, 1.0) * 32767.0).astype("<i2")
    buffer = BytesIO()
    with wave.open(buffer, "wb") as writer:
        writer.setnchannels(1)
        writer.setsampwidth(2)
        writer.setframerate(target_rate)
        writer.writeframes(pcm16.tobytes())
    return gzip.compress(buffer.getvalue(), compresslevel=6), "wav.gz.enc"


def decode_audio_evidence(stored_bytes: bytes, filename: str) -> tuple[bytes, str]:
    """Convert decrypted stored audio evidence back to playable HTTP media bytes + MIME type."""
    if filename.endswith(".wav.gz.enc"):
        return gzip.decompress(stored_bytes), AUDIO_MEDIA_TYPES["wav"]
    for ext, media_type in AUDIO_MEDIA_TYPES.items():
        if filename.endswith(f".{ext}.enc"):
            return stored_bytes, media_type
    raise HTTPException(404, "Audio evidence not found")
