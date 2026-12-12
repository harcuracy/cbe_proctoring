"""Private configuration for an existing Qdrant course collection."""
from dataclasses import dataclass, field
import os
import re
from urllib.parse import urlparse

from app.core.settings import production


def flag(name, default=False):
    value = os.getenv(name, str(default)).lower()
    if value not in ("true", "false"):
        raise ValueError(name + " must be true or false")
    return value == "true"


def endpoint(value):
    parsed = urlparse(value)
    local = parsed.hostname in ("localhost", "127.0.0.1", "::1") and not production()
    if (parsed.scheme != "https" and not (local and parsed.scheme == "http")) or not parsed.hostname or parsed.username or parsed.password or parsed.query or parsed.fragment:
        raise ValueError("Knowledge endpoints require HTTPS (localhost HTTP is development only)")
    return value.rstrip("/")


@dataclass(frozen=True)
class KnowledgeSettings:
    enabled: bool
    qdrant_url: str
    collection: str
    embedding_model: str
    dimensions: int
    embedding_url: str = "https://api.openai.com/v1"
    qdrant_key: str = field(default="", repr=False)
    embedding_key: str = field(default="", repr=False)
    vector_name: str = ""
    text_key: str = "text"
    title_key: str = "title"
    organization_key: str = "organization_id"
    course_key: str = "course_id"
    lesson_key: str = "lesson_id"
    send_dimensions: bool = True
    pdf_upload_enabled: bool = False
    timeout_seconds: int = 30
    similarity_threshold: float = 0.92
    reuse_policy: str = "learner"
    question_collection: str = ""
    text_ingestion_enabled: bool = False

    @property
    def missing(self):
        return [name for name, value in (("QDRANT_URL", self.qdrant_url), ("QDRANT_COLLECTION", self.collection),
            ("RAG_EMBEDDING_MODEL", self.embedding_model), ("RAG_EMBEDDING_API_KEY or OPENAI_API_KEY", self.embedding_key),
            ("QDRANT_QUESTION_COLLECTION", self.question_collection if self.reuse_policy == "organization" else "unused")) if not value]


def settings():
    config = KnowledgeSettings(
        enabled=flag("COURSE_KNOWLEDGE_ENABLED"),
        qdrant_url=os.getenv("QDRANT_URL", "").strip(), collection=os.getenv("QDRANT_COLLECTION", "").strip(),
        embedding_model=os.getenv("RAG_EMBEDDING_MODEL", "").strip(), dimensions=int(os.getenv("RAG_EMBEDDING_DIMENSIONS", "1536")),
        embedding_url=os.getenv("RAG_EMBEDDING_BASE_URL", "https://api.openai.com/v1").strip(),
        qdrant_key=os.getenv("QDRANT_API_KEY", ""), embedding_key=os.getenv("RAG_EMBEDDING_API_KEY", "") or os.getenv("OPENAI_API_KEY", ""),
        vector_name=os.getenv("QDRANT_VECTOR_NAME", "").strip(),
        text_key=os.getenv("QDRANT_TEXT_KEY", "text"), title_key=os.getenv("QDRANT_TITLE_KEY", "title"),
        organization_key=os.getenv("QDRANT_ORGANIZATION_KEY", "organization_id"), course_key=os.getenv("QDRANT_COURSE_KEY", "course_id"),
        lesson_key=os.getenv("QDRANT_LESSON_KEY", "lesson_id"), send_dimensions=flag("RAG_EMBEDDING_SEND_DIMENSIONS", True),
        pdf_upload_enabled=flag("COURSE_PDF_UPLOAD_ENABLED"), timeout_seconds=int(os.getenv("RAG_TIMEOUT_SECONDS", "30")),
        similarity_threshold=float(os.getenv("EXAM_REPEAT_SIMILARITY", "0.92")),
        reuse_policy=os.getenv("EXAM_QUESTION_REUSE_POLICY", "learner").strip(),
        question_collection=os.getenv("QDRANT_QUESTION_COLLECTION", "").strip(),
        text_ingestion_enabled=flag("COURSE_TEXT_INGESTION_ENABLED"))
    if not 1 <= config.dimensions <= 4096 or not 5 <= config.timeout_seconds <= 60 or not 0.80 <= config.similarity_threshold <= 0.99:
        raise ValueError("Knowledge dimensions, timeout or similarity threshold is outside its supported range")
    if config.qdrant_url:
        endpoint(config.qdrant_url)
    endpoint(config.embedding_url)
    if config.reuse_policy not in ("organization", "learner"):
        raise ValueError("EXAM_QUESTION_REUSE_POLICY must be organization or learner")
    for name in (config.collection, config.question_collection):
        if name and not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", name):
            raise ValueError("Qdrant collections must have simple collection names")
    if config.question_collection and config.question_collection == config.collection:
        raise ValueError("Question history must use a separate Qdrant collection")
    keys = [config.text_key, config.title_key, config.organization_key, config.course_key, config.lesson_key]
    if len(set(keys)) != len(keys) or any(not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,63}", key) for key in keys):
        raise ValueError("Qdrant payload keys must be distinct top-level field names")
    return config


def validate_settings():
    config = settings()
    if config.enabled and config.missing:
        raise RuntimeError("Course knowledge is enabled but missing: " + ", ".join(config.missing))
