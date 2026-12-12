"""Private provider settings; no client-supplied endpoints or credentials."""
from dataclasses import dataclass, field
import hashlib
import os
from urllib.parse import urlparse


@dataclass(frozen=True)
class VlmSettings:
    enabled: bool
    provider: str
    model: str
    base_url: str
    api_key: str = field(repr=False)
    timeout_seconds: int = 45
    interval_seconds: int = 60
    sample_seconds: int = 120
    buffer_seconds: int = 20
    frame_interval_seconds: int = 3
    max_frames: int = 4
    max_pending: int = 100
    max_attempts: int = 2
    max_age_seconds: int = 300

    @property
    def fingerprint(self):
        return hashlib.sha256(f"{self.provider}|{self.model}|{self.base_url}".encode()).hexdigest()

    @property
    def missing(self):
        return [name for name, value in (("api_key", self.api_key), ("model", self.model), ("base_url", self.base_url)) if not value]


def settings():
    def bounded(name, default, low, high):
        value = int(os.getenv(name, str(default)))
        if not low <= value <= high:
            raise ValueError(f"{name} must be between {low} and {high}")
        return value

    enabled = os.getenv("VLM_ENABLED", "false").lower()
    if enabled not in ("true", "false"):
        raise ValueError("VLM_ENABLED must be true or false")
    provider = os.getenv("VLM_PROVIDER", "gemini").lower()
    if provider not in ("gemini", "runpod", "openai"):
        raise ValueError("VLM_PROVIDER must be gemini, runpod or openai")
    hosted_bases = {"gemini": "https://generativelanguage.googleapis.com/v1beta/openai", "openai": "https://api.openai.com/v1"}
    base = hosted_bases.get(provider, os.getenv("VLM_BASE_URL", "").rstrip("/"))
    if base:
        parsed = urlparse(base)
        if parsed.scheme != "https" or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("VLM endpoint must be an HTTPS base URL without credentials or query parameters")
    provider_key = {"gemini": os.getenv("GEMINI_API_KEY", "") or os.getenv("GOOGLE_API_KEY", ""),
                    "runpod": os.getenv("RUNPOD_API_KEY", ""), "openai": os.getenv("OPENAI_API_KEY", "")}
    key = os.getenv("VLM_API_KEY", "") or provider_key[provider]
    config = VlmSettings(
        enabled=enabled == "true", provider=provider,
        model=os.getenv("VLM_MODEL", {"gemini": "gemini-3.8-flash", "openai": "gpt-5.4-mini"}.get(provider, "")).strip(),
        base_url=base, api_key=key.strip(),
        timeout_seconds=bounded("VLM_TIMEOUT_SECONDS", 45, 5, 120),
        interval_seconds=bounded("VLM_REVIEW_INTERVAL_SECONDS", 60, 15, 3600),
        sample_seconds=bounded("VLM_SAMPLE_INTERVAL_SECONDS", 120, 15, 3600),
        buffer_seconds=bounded("VLM_BUFFER_SECONDS", 20, 10, 120),
        frame_interval_seconds=bounded("VLM_FRAME_INTERVAL_SECONDS", 3, 1, 10),
        max_frames=bounded("VLM_MAX_FRAMES", 4, 3, 8),
        max_pending=bounded("VLM_MAX_PENDING", 100, 1, 1000),
        max_attempts=bounded("VLM_MAX_ATTEMPTS", 2, 1, 3),
        max_age_seconds=bounded("VLM_MAX_JOB_AGE_SECONDS", 300, 60, 3600),
    )
    if config.buffer_seconds < (config.max_frames - 1) * config.frame_interval_seconds:
        raise ValueError("VLM_BUFFER_SECONDS is too short for the configured frame window")
    return config


def validate():
    config = settings()
    if config.enabled and config.missing:
        raise RuntimeError("VLM is enabled but missing configuration: " + ", ".join(config.missing))
