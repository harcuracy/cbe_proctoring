"""Centralized default parameters for AI detection and runtime limits.

Secrets and environment-specific settings stay in environment variables (loaded
and validated by app.core.settings). Per-organization scoring and exam policy rules
are managed dynamically through the API.
"""
from dataclasses import dataclass


@dataclass(frozen=True)
class FaceDetectionConfig:
    cooldown_seconds: float = 3.0
    observation_cooldown_seconds: float = 30.0
    yaw_threshold_deg: float = 20.0
    pitch_threshold_deg: float = 18.0
    roll_threshold_deg: float = 18.0
    gaze_min_ratio: float = 0.32
    gaze_max_ratio: float = 0.68
    subtle_down_pitch_deg: float = 12.0
    vertical_gaze_down_ratio: float = 0.65
    silent_reading_mar_min: float = 0.12
    identity_similarity_threshold: float = 0.75
    foreground_face_area_ratio: float = 0.25


@dataclass(frozen=True)
class ObjectDetectionConfig:
    default_model: str = "yolo26n.pt"
    person_conf_threshold: float = 0.35
    min_phone_to_face_area_ratio: float = 0.03
    min_phone_to_face_width_ratio: float = 0.20
    max_horizontal_reach_factor: float = 2.5
    min_foreground_frame_area_ratio: float = 0.004


@dataclass(frozen=True)
class GlassesDetectionConfig:
    default_model: str = "glasses-shufflenet-v1.pth"
    default_score_threshold: float = 0.8
    default_min_face_pixels: int = 64


@dataclass(frozen=True)
class RuntimeConfig:
    default_requests_per_minute: int = 600
    default_frames_per_minute: int = 120
    frame_challenge_ttl_seconds: int = 30
    evidence_jpeg_quality: int = 75


@dataclass(frozen=True)
class AudioDetectionConfig:
    max_audio_bytes: int = 1_048_576
    min_duration_seconds: float = 0.25
    max_duration_seconds: float = 15.0
    target_sample_rate: int = 16000
    frame_ms: int = 30
    speech_rms_threshold: float = 0.015
    speech_band_ratio_min: float = 0.55
    min_voiced_ms: int = 350
    cooldown_seconds: float = 5.0


FACE_CONFIG = FaceDetectionConfig()
OBJECT_CONFIG = ObjectDetectionConfig()
GLASSES_CONFIG = GlassesDetectionConfig()
RUNTIME_CONFIG = RuntimeConfig()
AUDIO_CONFIG = AudioDetectionConfig()
