from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Text
from sqlalchemy.orm import relationship

from app.database.database import Base


class ProctorSession(Base):
    """Database model representing an isolated exam proctoring session."""

    __tablename__ = "proctor_sessions"

    id = Column(Integer, primary_key=True, index=True)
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
    concentration_status = Column(String(64), default="Concentrating", nullable=False)
    phone_detected = Column(Boolean, default=False, nullable=False)
    face_enrolled = Column(Boolean, default=False, nullable=False)
    identity_verified = Column(Boolean, default=True, nullable=False)
    face_embedding = Column(Text, nullable=True)
    custom_scoring_json = Column(Text, nullable=True)
    look_away_since = Column(DateTime, nullable=True)
    latest_event = Column(String(128), default="None", nullable=False)
    started_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    last_heartbeat_at = Column(DateTime, default=datetime.utcnow, nullable=False)
    ended_at = Column(DateTime, nullable=True)

    events = relationship(
        "ProctorEvent",
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ProctorEvent.id.desc()",
    )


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
    snapshot_path = Column(String(512), nullable=True)
    created_at = Column(DateTime, default=datetime.utcnow, nullable=False)

    session = relationship("ProctorSession", back_populates="events")


class ProctorScoringConfig(Base):
    """Database model storing global admin-configured violation point values."""

    __tablename__ = "proctor_scoring_config"

    id = Column(Integer, primary_key=True, default=1)
    config_json = Column(Text, nullable=False)
    updated_at = Column(DateTime, default=datetime.utcnow, nullable=False)
