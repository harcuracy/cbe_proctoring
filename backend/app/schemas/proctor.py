from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

DEFAULT_SCORING_CONFIG: dict[str, int] = {
    "no_face_points": 5,
    "multiple_faces_points": 5,
    "head_pose_points": 2,
    "severe_head_pose_points": 4,
    "looking_away_points": 2,
    "talking_points": 3,
    "talking_with_person_points": 5,
    "silent_reading_points": 0,
    "supervisor_interaction_points": 0,
    "identity_mismatch_points": 15,
    "phone_detected_points": 10,
    "camera_obstructed_points": 10,
    "book_detected_points": 8,
    "second_laptop_points": 10,
    "heartbeat_gap_points": 10,
    "tab_switch_points": 5,
    "window_minimized_points": 5,
    "fullscreen_exit_points": 5,
    "focus_lost_points": 3,
    "clipboard_attempt_points": 5,
    "multiple_monitors_points": 10,
    "split_screen_points": 5,
    "devtools_attempt_points": 10,
    "background_audio_points": 5,
    "max_score_threshold": 100,
    "max_tab_switches": 3,
    "allow_scratch_paper": 0,
    "scratch_paper_grace_seconds": 12,
}


class ScoringConfigSchema(BaseModel):
    """Admin-configurable violation point values and termination thresholds."""

    no_face_points: int = Field(default=5, ge=0)
    multiple_faces_points: int = Field(default=5, ge=0)
    head_pose_points: int = Field(default=2, ge=0)
    severe_head_pose_points: int = Field(default=4, ge=0)
    looking_away_points: int = Field(default=2, ge=0)
    talking_points: int = Field(default=3, ge=0)
    talking_with_person_points: int = Field(default=5, ge=0)
    silent_reading_points: int = Field(default=0, ge=0)
    supervisor_interaction_points: int = Field(default=0, ge=0)
    identity_mismatch_points: int = Field(default=15, ge=0)
    phone_detected_points: int = Field(default=10, ge=0)
    camera_obstructed_points: int = Field(default=10, ge=0)
    book_detected_points: int = Field(default=8, ge=0)
    second_laptop_points: int = Field(default=10, ge=0)
    heartbeat_gap_points: int = Field(default=10, ge=0)
    tab_switch_points: int = Field(default=5, ge=0)
    window_minimized_points: int = Field(default=5, ge=0)
    fullscreen_exit_points: int = Field(default=5, ge=0)
    focus_lost_points: int = Field(default=3, ge=0)
    clipboard_attempt_points: int = Field(default=5, ge=0)
    multiple_monitors_points: int = Field(default=10, ge=0)
    split_screen_points: int = Field(default=5, ge=0)
    devtools_attempt_points: int = Field(default=10, ge=0)
    background_audio_points: int = Field(default=5, ge=0)
    max_score_threshold: int = Field(default=100, ge=1)
    max_tab_switches: int = Field(default=3, ge=1)
    allow_scratch_paper: bool = Field(default=False)
    scratch_paper_grace_seconds: int = Field(default=12, ge=2, le=60)


class ScoringConfigUpdate(BaseModel):
    """Partial update payload for global or per-session scoring configuration."""

    no_face_points: int | None = Field(default=None, ge=0)
    multiple_faces_points: int | None = Field(default=None, ge=0)
    head_pose_points: int | None = Field(default=None, ge=0)
    severe_head_pose_points: int | None = Field(default=None, ge=0)
    looking_away_points: int | None = Field(default=None, ge=0)
    talking_points: int | None = Field(default=None, ge=0)
    talking_with_person_points: int | None = Field(default=None, ge=0)
    silent_reading_points: int | None = Field(default=None, ge=0)
    supervisor_interaction_points: int | None = Field(default=None, ge=0)
    identity_mismatch_points: int | None = Field(default=None, ge=0)
    phone_detected_points: int | None = Field(default=None, ge=0)
    camera_obstructed_points: int | None = Field(default=None, ge=0)
    book_detected_points: int | None = Field(default=None, ge=0)
    second_laptop_points: int | None = Field(default=None, ge=0)
    heartbeat_gap_points: int | None = Field(default=None, ge=0)
    tab_switch_points: int | None = Field(default=None, ge=0)
    window_minimized_points: int | None = Field(default=None, ge=0)
    fullscreen_exit_points: int | None = Field(default=None, ge=0)
    focus_lost_points: int | None = Field(default=None, ge=0)
    clipboard_attempt_points: int | None = Field(default=None, ge=0)
    multiple_monitors_points: int | None = Field(default=None, ge=0)
    split_screen_points: int | None = Field(default=None, ge=0)
    devtools_attempt_points: int | None = Field(default=None, ge=0)
    background_audio_points: int | None = Field(default=None, ge=0)
    max_score_threshold: int | None = Field(default=None, ge=1)
    max_tab_switches: int | None = Field(default=None, ge=1)
    allow_scratch_paper: bool | None = Field(default=None)
    scratch_paper_grace_seconds: int | None = Field(default=None, ge=2, le=60)


class SessionCreateRequest(BaseModel):
    """Request payload for starting a new headless proctoring session."""

    candidate_id: str
    candidate_name: str | None = None
    external_exam_id: str | None = None
    scoring_config: ScoringConfigUpdate | None = None


class ViolationRequest(BaseModel):
    """Request payload for reporting a client-side browser or telemetry violation."""

    violation_type: str


class EventScoreUpdateRequest(BaseModel):
    """Admin payload for dismissing or adjusting points on a recorded violation event."""

    points: int = Field(..., ge=0)
    description: str | None = Field(default=None, max_length=255)


class ManualOffenseRequest(BaseModel):
    """Admin payload for manually logging a custom offense against a session."""

    event_type: str = Field(default="manual_admin_flag", min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=255)
    points: int = Field(..., ge=0)


class EventResponse(BaseModel):
    """Serialized violation event recorded during a proctoring session."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: str
    description: str
    points: int
    snapshot_url: str | None = None
    created_at: datetime


class SessionStatusResponse(BaseModel):
    """Summary status and risk metrics for a proctoring session."""

    session_id: int
    candidate_id: str
    candidate_name: str | None = None
    external_exam_id: str | None
    session_token: str
    status: str
    suspicious_score: int
    risk_level: str
    warning_level: str
    terminate_exam: bool
    tab_switch_count: int
    face_count: int
    eye_status: str
    head_status: str
    mouth_status: str = "Normal"
    concentration_status: str = "Concentrating"
    spoken_warning: str | None = None
    phone_detected: bool
    face_enrolled: bool
    identity_verified: bool
    latest_event: str
    started_at: datetime
    last_heartbeat_at: datetime
    ended_at: datetime | None


class SessionDetailResponse(SessionStatusResponse):
    """Detailed proctoring session state including full violation event history."""

    events: list[EventResponse]


class FrameAnalysisResponse(BaseModel):
    """Result returned after analyzing an uploaded camera frame for a session."""

    session_id: int
    candidate_name: str | None = None
    face_count: int
    eye_status: str
    head_status: str
    mouth_status: str = "Normal"
    concentration_status: str = "Concentrating"
    spoken_warning: str | None = None
    supervisor_present: bool = False
    phone_detected: bool
    camera_obstructed: bool = False
    book_detected: bool = False
    second_laptop_detected: bool = False
    face_enrolled: bool
    identity_verified: bool
    identity_similarity: float | None = None
    snapshot_saved: bool = False
    yaw_deg: float
    pitch_deg: float
    roll_deg: float = 0.0
    gaze_ratio: float
    mar: float = 0.0
    events_triggered: list[str]
    suspicious_score: int
    risk_level: str
    warning_level: str
    terminate_exam: bool
    latest_event: str


class HeartbeatCheckResponse(BaseModel):
    """Summary returned after checking active sessions for missing camera heartbeats."""

    checked_sessions: int
    violations_logged: int
    affected_session_ids: list[int]
