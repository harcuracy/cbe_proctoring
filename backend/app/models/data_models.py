from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import relationship

from app.core.database import Base


class Tenant(Base):
    """Provisioned isolated tenant; its id is the organization_id scoping all tenant records."""
    __tablename__ = "tenants"
    __table_args__ = (UniqueConstraint("parent_organization_id", "slug", name="uq_tenant_parent_slug"),)
    id = Column(String(128), primary_key=True)
    parent_organization_id = Column(String(128), nullable=False, index=True)
    slug = Column(String(64), nullable=False)
    name = Column(String(128), nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    suspended_at = Column(DateTime, nullable=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}


class ManagedApiKey(Base):
    """Random integration credentials: only the digest, metadata and permissions persist."""
    __tablename__ = "managed_api_keys"
    id = Column(String(32), primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    name = Column(String(128), nullable=False)
    secret_hash = Column(String(64), nullable=False, unique=True)
    permissions_json = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    expires_at = Column(DateTime, nullable=True)
    revoked_at = Column(DateTime, nullable=True)
    rotated_from_id = Column(String(32), nullable=True)
    rotated_to_id = Column(String(32), nullable=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}


class OrganizationExamPolicy(Base):
    """Defaults for future attempts; issued attempts retain their own snapshot."""
    __tablename__ = "organization_exam_policies"
    organization_id = Column(String(128), primary_key=True)
    policy_json = Column(Text, nullable=False)
    version_id = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __mapper_args__ = {"version_id_col": version_id}


class LearnerCourseProgress(Base):
    """Trusted LMS scope, never supplied by a candidate during generation."""
    __tablename__ = "learner_course_progress"
    organization_id = Column(String(128), primary_key=True)
    candidate_id = Column(String(128), primary_key=True)
    scope_encrypted = Column(Text, nullable=False)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class CourseCurriculum(Base):
    __tablename__ = "course_curricula"
    organization_id = Column(String(128), primary_key=True)
    course_id = Column(String(128), primary_key=True)
    payload_encrypted = Column(Text, nullable=False)
    version_id = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __mapper_args__ = {"version_id_col": version_id}


class AttemptAcademicGrade(Base):
    __tablename__ = "attempt_academic_grades"
    attempt_id = Column(String(32), ForeignKey("course_exam_attempts.id", ondelete="CASCADE"), primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    payload_encrypted = Column(Text, nullable=False)
    version_id = Column(Integer, nullable=False, default=1)
    updated_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    __mapper_args__ = {"version_id_col": version_id}


class ExamGenerationLease(Base):
    __tablename__ = "exam_generation_leases"
    organization_id = Column(String(128), primary_key=True)
    candidate_id = Column(String(128), primary_key=True)
    token = Column(String(32), nullable=True)
    expires_at = Column(DateTime, nullable=False)


class StoredCourseExam(Base):
    __tablename__ = "stored_course_exams"
    exam_id = Column(String(128), primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    candidate_id = Column(String(128), nullable=False, index=True)
    payload_encrypted = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)


class LearnerQuestionHistory(Base):
    __tablename__ = "learner_question_history"
    __table_args__ = (UniqueConstraint("organization_id", "candidate_id", "fingerprint", name="uq_learner_question"),)
    id = Column(Integer, primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    candidate_id = Column(String(128), nullable=False, index=True)
    exam_id = Column(String(128), ForeignKey("stored_course_exams.exam_id", ondelete="CASCADE"), nullable=False)
    fingerprint = Column(String(64), nullable=False)
    embedding_signature = Column(String(64), nullable=False)
    payload_encrypted = Column(Text, nullable=False)


class OrganizationQuestion(Base):
    """Permanent used-question registry; the vector index is a rebuildable mirror."""
    __tablename__ = "organization_questions"
    __table_args__ = (UniqueConstraint("organization_id", "fingerprint", name="uq_organization_question"),
                      {"sqlite_autoincrement": True})
    id = Column(Integer, primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    fingerprint = Column(String(64), nullable=False)
    embedding_signature = Column(String(64), nullable=False)
    payload_encrypted = Column(Text, nullable=False)
    indexed_at = Column(DateTime, nullable=True, index=True)


class QuestionPublicationLease(Base):
    __tablename__ = "question_publication_leases"
    organization_id = Column(String(128), primary_key=True)
    token = Column(String(32), nullable=True)
    expires_at = Column(DateTime, nullable=False)


class ExamGenerationJob(Base):
    __tablename__ = "exam_generation_jobs"
    __table_args__ = (UniqueConstraint("organization_id", "request_key", name="uq_exam_generation_request"),)
    id = Column(String(32), primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    candidate_id = Column(String(128), nullable=False, index=True)
    request_key = Column(String(128), nullable=False)
    request_fingerprint = Column(String(64), nullable=False)
    request_encrypted = Column(Text, nullable=False)
    status = Column(String(16), nullable=False, default="queued", index=True)
    attempts = Column(Integer, nullable=False, default=0)
    available_at = Column(DateTime, nullable=False, default=datetime.utcnow, index=True)
    lease_token = Column(String(32), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    exam_id = Column(String(128), ForeignKey("stored_course_exams.exam_id"), nullable=True)
    error_code = Column(String(64), nullable=True)
    error_message = Column(String(500), nullable=True)
    created_at = Column(DateTime, nullable=False, default=datetime.utcnow)
    completed_at = Column(DateTime, nullable=True)


class ProctorSession(Base):
    """Database model representing an isolated exam proctoring session."""

    __tablename__ = "proctor_sessions"
    __table_args__ = {"sqlite_autoincrement": True}

    id = Column(Integer, primary_key=True, index=True)
    organization_id = Column(String(128), nullable=False, default="default", index=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}
    candidate_id = Column(String(128), nullable=False, index=True)
    candidate_name = Column(String(128), nullable=True)
    external_exam_id = Column(String(128), nullable=True, index=True)
    session_token = Column(String(64), nullable=False)
    status = Column(String(32), default="active", nullable=False)
    suspicious_score = Column(Integer, default=0, nullable=False)
    tab_switch_count = Column(Integer, default=0, nullable=False)
    face_count = Column(Integer, default=0, nullable=False)
    eye_status = Column(String(64), default="Normal", nullable=False)
    head_status = Column(String(64), default="Straight", nullable=False)
    mouth_status = Column(String(64), default="Normal", nullable=False)
    concentration_status = Column(String(64), default="Not Assessed", nullable=False)
    phone_detected = Column(Boolean, default=False, nullable=False)
    face_enrolled = Column(Boolean, default=False, nullable=False)
    identity_verified = Column(Boolean, default=False, nullable=False)
    identity_reviewed = Column(Boolean, default=False, nullable=False)
    face_embedding = Column(Text, nullable=True)
    custom_scoring_json = Column(Text, nullable=True)
    look_away_since = Column(DateTime, nullable=True)
    movement_warning_state = Column(Text, nullable=True)
    latest_event = Column(String(128), default="None", nullable=False)
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_heartbeat_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_frame_at = Column(DateTime, nullable=True)
    last_gap_reported_at = Column(DateTime, nullable=True)
    token_expires_at = Column(DateTime, nullable=True)
    frame_challenge_hash = Column(String(64), nullable=True)
    frame_challenge_expires_at = Column(DateTime, nullable=True)
    review_required = Column(Boolean, default=False, nullable=False)
    privacy_notice_version = Column(String(128), nullable=True)
    lawful_basis_reference = Column(String(255), nullable=True)
    ended_at = Column(DateTime, nullable=True)

    events = relationship(
        "ProctorEvent",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ProctorEvent.id.desc()",
    )
    vlm_frames = relationship("VlmFrame", cascade="all, delete-orphan", passive_deletes=True)
    vlm_reviews = relationship("VlmReview", cascade="all, delete-orphan", passive_deletes=True)
    visual_proposals = relationship("VisualProposal", cascade="all, delete-orphan", passive_deletes=True)
    demo_attempt = relationship("DemoAttempt", uselist=False, cascade="all, delete-orphan", passive_deletes=True)
    course_attempt = relationship("CourseExamAttempt", uselist=False, passive_deletes=True)


class CourseExamAttempt(Base):
    __tablename__ = "course_exam_attempts"
    id = Column(String(32), primary_key=True)
    session_id = Column(Integer, ForeignKey("proctor_sessions.id", ondelete="SET NULL"), nullable=True, unique=True)
    exam_id = Column(String(128), ForeignKey("stored_course_exams.exam_id"), nullable=False, unique=True)
    organization_id = Column(String(128), nullable=False, index=True)
    candidate_id = Column(String(128), nullable=False, index=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}
    status = Column(String(24), nullable=False, default="ready", index=True)
    policy_json = Column(Text, nullable=False)
    answers_encrypted = Column(Text, nullable=False)
    answer_revision = Column(Integer, nullable=False, default=1)
    client_id = Column(String(36), nullable=True)
    voice_warnings = Column(Integer, nullable=False, default=0)
    focus_warnings = Column(Integer, nullable=False, default=0)
    head_turn_warnings = Column(Integer, nullable=False, default=0)
    gaze_away_warnings = Column(Integer, nullable=False, default=0)
    violation_score = Column(Integer, nullable=False, default=0)
    reviewed_violation_score = Column(Integer, nullable=False, default=0)
    visual_state_json = Column(Text, nullable=False, default="{}")
    last_voice_at = Column(DateTime, nullable=True)
    focus_away = Column(Boolean, nullable=False, default=False)
    last_monitor_at = Column(DateTime, nullable=True)
    unhealthy_since = Column(DateTime, nullable=True)
    setup_deadline = Column(DateTime, nullable=False)
    deadline = Column(DateTime, nullable=True, index=True)
    ended_reason = Column(String(64), nullable=True)


class ExamAttemptSignal(Base):
    __tablename__ = "exam_attempt_signals"
    id = Column(String(36), primary_key=True)
    attempt_id = Column(String(32), ForeignKey("course_exam_attempts.id", ondelete="CASCADE"), nullable=False, index=True)


class SecondCamera(Base):
    __tablename__ = "exam_second_cameras"
    id = Column(String(32), primary_key=True)
    attempt_id = Column(String(32), ForeignKey("course_exam_attempts.id", ondelete="CASCADE"), nullable=False, unique=True)
    session_id = Column(Integer, ForeignKey("proctor_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}
    desktop_client_id = Column(String(36), nullable=False)
    code_hash = Column(String(64), nullable=True)
    code_expires_at = Column(DateTime, nullable=False)
    claim_hash = Column(String(64), nullable=True)
    token_hash = Column(String(64), nullable=True)
    token_encrypted = Column(Text, nullable=True)
    session_token_hash = Column(String(64), nullable=False)
    challenge_hash = Column(String(64), nullable=True)
    challenge_expires_at = Column(DateTime, nullable=True)
    confirmed_at = Column(DateTime, nullable=True)
    last_frame_at = Column(DateTime, nullable=True)
    image_encrypted = Column(Text, nullable=True)
    offer_encrypted = Column(Text, nullable=True)
    answer_encrypted = Column(Text, nullable=True)


class DemoAttempt(Base):
    """Development-only timed practice attempt, linked to a scoped proctor session."""
    __tablename__ = "demo_attempts"
    session_id = Column(Integer, ForeignKey("proctor_sessions.id", ondelete="CASCADE"), primary_key=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}
    duration_minutes = Column(Integer, nullable=False)
    deadline = Column(DateTime, nullable=False, index=True)
    monitoring_mode = Column(String(16), nullable=False)
    status = Column(String(16), nullable=False, default="active", index=True)
    answers_encrypted = Column(Text, nullable=False)


class ProctorEvent(Base):
    """Database model storing a violation event recorded during a proctoring session."""

    __tablename__ = "proctor_events"

    id = Column(Integer, primary_key=True, index=True)
    session_id = Column(
        Integer,
        ForeignKey("proctor_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    event_type = Column(String(64), nullable=False)
    description = Column(String(255), nullable=False)
    points = Column(Integer, nullable=False)
    # None means this event has not contributed to a controlled exam's total.
    exam_policy_points = Column(Integer, nullable=True)
    snapshot_path = Column(String(512), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    session = relationship("ProctorSession", back_populates="events")


class ProctorScoringConfig(Base):
    """Database model storing global admin-configured violation point values."""

    __tablename__ = "proctor_scoring_config"

    id = Column(Integer, primary_key=True)
    organization_id = Column(String(128), nullable=False, default="default", unique=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}
    config_json = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)


class AuditRecord(Base):
    __tablename__ = "proctor_audit"
    id = Column(Integer, primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    session_id = Column(Integer, nullable=True, index=True)
    actor = Column(String(128), nullable=False)
    action = Column(String(64), nullable=False)
    details_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False, index=True)


class OutboxMessage(Base):
    __tablename__ = "proctor_outbox"
    id = Column(Integer, primary_key=True)
    organization_id = Column(String(128), nullable=False, index=True)
    session_id = Column(Integer, nullable=True, index=True)
    payload = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    delivered_at = Column(DateTime, nullable=True, index=True)


class VlmFrame(Base):
    """Bounded rolling image buffer; pixels are encrypted even in the database."""

    __tablename__ = "proctor_vlm_frames"
    id = Column(Integer, primary_key=True)
    session_id = Column(Integer, ForeignKey("proctor_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    image_encrypted = Column(Text, nullable=False)
    created_at = Column(DateTime, nullable=False, index=True)


class VlmReview(Base):
    """Durable leased context/verification jobs; models never choose points."""

    __tablename__ = "proctor_vlm_reviews"
    id = Column(String(32), primary_key=True)
    session_id = Column(Integer, ForeignKey("proctor_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    status = Column(String(24), nullable=False, default="queued", index=True)
    provider = Column(String(32), nullable=False)
    model = Column(String(160), nullable=False)
    config_fingerprint = Column(String(64), nullable=False)
    input_encrypted = Column(Text, nullable=False)
    result_encrypted = Column(Text, nullable=True)
    frame_count = Column(Integer, nullable=False)
    attempts = Column(Integer, nullable=False, default=0)
    error_code = Column(String(64), nullable=True)
    lease_token = Column(String(32), nullable=True)
    lease_expires_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, index=True)
    completed_at = Column(DateTime, nullable=True)


class VisualProposal(Base):
    """An unaccepted visual detection, tied to its original encrypted evidence."""

    __tablename__ = "proctor_visual_proposals"
    id = Column(String(32), primary_key=True)
    version_id = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version_id}
    session_id = Column(Integer, ForeignKey("proctor_sessions.id", ondelete="CASCADE"), nullable=False, index=True)
    event_type = Column(String(64), nullable=False)
    description = Column(String(255), nullable=False)
    proposed_points = Column(Integer, nullable=False)
    status = Column(String(32), nullable=False, default="pending", index=True)
    snapshot_path = Column(String(512), nullable=False)
    vlm_review_id = Column(String(32), nullable=True, index=True)
    accepted_event_id = Column(Integer, ForeignKey("proctor_events.id", ondelete="SET NULL"), nullable=True, unique=True)
    reason_encrypted = Column(Text, nullable=True)
    created_at = Column(DateTime, nullable=False, index=True)
    completed_at = Column(DateTime, nullable=True)
