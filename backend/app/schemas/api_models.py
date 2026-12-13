from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, StringConstraints, field_serializer
from typing import Annotated, Literal

Identifier = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=128)]
PRIVACY_NOTICE_DESCRIPTION = "Version/identifier of the actual proctoring privacy notice shown to this candidate. A reference only; the API does not create a notice or establish consent."
LAWFUL_BASIS_DESCRIPTION = "Reference to your organization's approved processing record for this assessment. A reference only; supplying a string does not establish a lawful basis or authorize processing."


class UTCModel(BaseModel):
    @field_serializer("*", check_fields=False, when_used="json")
    def serialize_utc(self, value):
        if isinstance(value, datetime):
            return value.replace(tzinfo=timezone.utc).isoformat().replace("+00:00", "Z")
        return value

DEFAULT_SCORING_CONFIG: dict[str, int] = {
    "no_face_points": 5,
    "multiple_faces_points": 5,
    "head_pose_points": 0,
    "severe_head_pose_points": 0,
    "looking_away_points": 0,
    "talking_points": 0,
    "talking_with_person_points": 0,
    "silent_reading_points": 0,
    "supervisor_interaction_points": 0,
    "identity_mismatch_points": 15,
    "phone_detected_points": 10,
    "camera_obstructed_points": 10,
    "book_detected_points": 8,
    "glasses_detected_points": 5,
    "heartbeat_gap_points": 0,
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
    "allow_scratch_paper": 1,
    "shared_exam_room": 1,
    "allow_books": 0,
    "allow_glasses": 1,
    "glasses_monitoring_enabled": 1,
    "scratch_paper_grace_seconds": 12,
    "movement_reminder_enabled": 1,
    "movement_reminder_observations": 4,
    "movement_reminder_window_seconds": 20,
    "movement_reminder_cooldown_seconds": 60,
    "spoken_warning_after_violations": 1,
}


OBSERVATION_ONLY_POINT_FIELDS = (
    "head_pose_points", "severe_head_pose_points", "looking_away_points",
    "talking_points", "talking_with_person_points", "silent_reading_points",
    "supervisor_interaction_points", "heartbeat_gap_points",
)


def effective_scoring_config(config=None):
    """Movement and camera interruptions remain unscored, including old settings."""
    # Ignore retired settings that can remain in historical database JSON.
    result = {name: (config or {}).get(name, default) for name, default in DEFAULT_SCORING_CONFIG.items()}
    result.update({name: 0 for name in OBSERVATION_ONLY_POINT_FIELDS})
    return result


class ScoringConfigSchema(UTCModel):
    """Admin-configurable violation point values and termination thresholds."""

    no_face_points: int = Field(default=5, ge=0, le=1000)
    multiple_faces_points: int = Field(default=5, ge=0, le=1000)
    head_pose_points: int = Field(default=0, ge=0, le=1000, deprecated=True)
    severe_head_pose_points: int = Field(default=0, ge=0, le=1000, deprecated=True)
    looking_away_points: int = Field(default=0, ge=0, le=1000, deprecated=True)
    talking_points: int = Field(default=0, ge=0, le=1000, deprecated=True)
    talking_with_person_points: int = Field(default=0, ge=0, le=1000, deprecated=True)
    silent_reading_points: int = Field(default=0, ge=0, le=1000)
    supervisor_interaction_points: int = Field(default=0, ge=0, le=1000)
    identity_mismatch_points: int = Field(default=15, ge=0, le=1000)
    phone_detected_points: int = Field(default=10, ge=0, le=1000)
    camera_obstructed_points: int = Field(default=10, ge=0, le=1000)
    book_detected_points: int = Field(default=8, ge=0, le=1000)
    glasses_detected_points: int = Field(default=5, ge=0, le=1000)
    heartbeat_gap_points: int = Field(default=0, ge=0, le=1000, deprecated=True, description="Compatibility field; camera interruptions are always recorded with zero points.")
    tab_switch_points: int = Field(default=5, ge=0, le=1000)
    window_minimized_points: int = Field(default=5, ge=0, le=1000)
    fullscreen_exit_points: int = Field(default=5, ge=0, le=1000)
    focus_lost_points: int = Field(default=3, ge=0, le=1000)
    clipboard_attempt_points: int = Field(default=5, ge=0, le=1000)
    multiple_monitors_points: int = Field(default=10, ge=0, le=1000)
    split_screen_points: int = Field(default=5, ge=0, le=1000)
    devtools_attempt_points: int = Field(default=10, ge=0, le=1000)
    background_audio_points: int = Field(default=5, ge=0, le=1000)
    max_score_threshold: int = Field(default=100, ge=1, le=100000)
    max_tab_switches: int = Field(default=3, ge=1, le=100000)
    allow_scratch_paper: bool = Field(default=True, description="Writing is permitted for the entire exam; head movement is never scored.")
    shared_exam_room: bool = Field(default=True, description="Other people are expected; their presence alone does not add points.")
    allow_books: bool = Field(default=False)
    allow_glasses: bool = Field(default=True, description="Glasses are permitted by default; detections remain neutral observations.")
    glasses_monitoring_enabled: bool = Field(default=True)
    movement_reminder_enabled: bool = Field(default=True, description="Enable neutral repeated left/right movement reminders; never adds points.")
    movement_reminder_observations: int = Field(default=4, ge=4, le=10, description="Alternating side-facing observations required, including the first observation.")
    movement_reminder_window_seconds: int = Field(default=20, ge=20, le=120)
    movement_reminder_cooldown_seconds: int = Field(default=60, ge=15, le=600)
    spoken_warning_after_violations: int = Field(default=1, ge=1, le=50, description="Number of violations or warnings required before the spoken voice warning calls the candidate by name.")
    scratch_paper_grace_seconds: int = Field(default=12, ge=2, le=60, deprecated=True, description="Legacy compatibility field; no writing time limit is enforced.")


class ScoringConfigUpdate(UTCModel):
    model_config = ConfigDict(extra="forbid")
    """Partial update payload for global or per-session scoring configuration."""

    no_face_points: int | None = Field(default=None, ge=0, le=1000)
    multiple_faces_points: int | None = Field(default=None, ge=0, le=1000)
    head_pose_points: int | None = Field(default=None, ge=0, le=1000)
    severe_head_pose_points: int | None = Field(default=None, ge=0, le=1000)
    looking_away_points: int | None = Field(default=None, ge=0, le=1000)
    talking_points: int | None = Field(default=None, ge=0, le=1000)
    talking_with_person_points: int | None = Field(default=None, ge=0, le=1000)
    silent_reading_points: int | None = Field(default=None, ge=0, le=1000)
    supervisor_interaction_points: int | None = Field(default=None, ge=0, le=1000)
    identity_mismatch_points: int | None = Field(default=None, ge=0, le=1000)
    phone_detected_points: int | None = Field(default=None, ge=0, le=1000)
    camera_obstructed_points: int | None = Field(default=None, ge=0, le=1000)
    book_detected_points: int | None = Field(default=None, ge=0, le=1000)
    glasses_detected_points: int | None = Field(default=None, ge=0, le=1000)
    heartbeat_gap_points: int | None = Field(default=None, ge=0, le=1000, deprecated=True, description="Ignored compatibility field; camera interruptions never add points.")
    tab_switch_points: int | None = Field(default=None, ge=0, le=1000)
    window_minimized_points: int | None = Field(default=None, ge=0, le=1000)
    fullscreen_exit_points: int | None = Field(default=None, ge=0, le=1000)
    focus_lost_points: int | None = Field(default=None, ge=0, le=1000)
    clipboard_attempt_points: int | None = Field(default=None, ge=0, le=1000)
    multiple_monitors_points: int | None = Field(default=None, ge=0, le=1000)
    split_screen_points: int | None = Field(default=None, ge=0, le=1000)
    devtools_attempt_points: int | None = Field(default=None, ge=0, le=1000)
    background_audio_points: int | None = Field(default=None, ge=0, le=1000)
    max_score_threshold: int | None = Field(default=None, ge=1, le=100000)
    max_tab_switches: int | None = Field(default=None, ge=1, le=100000)
    allow_scratch_paper: bool | None = Field(default=None)
    shared_exam_room: bool | None = Field(default=None)
    allow_books: bool | None = Field(default=None)
    allow_glasses: bool | None = Field(default=None)
    glasses_monitoring_enabled: bool | None = Field(default=None)
    movement_reminder_enabled: bool | None = Field(default=None)
    movement_reminder_observations: int | None = Field(default=None, ge=4, le=10)
    movement_reminder_window_seconds: int | None = Field(default=None, ge=20, le=120)
    movement_reminder_cooldown_seconds: int | None = Field(default=None, ge=15, le=600)
    spoken_warning_after_violations: int | None = Field(default=None, ge=1, le=50)
    scratch_paper_grace_seconds: int | None = Field(default=None, ge=2, le=60, deprecated=True)


class SessionCreateRequest(UTCModel):
    """Request payload for starting a new headless proctoring session."""

    model_config = ConfigDict(extra="forbid")
    candidate_id: Identifier
    candidate_name: Identifier | None = None
    external_exam_id: Identifier | None = None
    scoring_config: ScoringConfigUpdate | None = None
    privacy_notice_version: Identifier = Field(description=PRIVACY_NOTICE_DESCRIPTION)
    lawful_basis_reference: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)] = Field(description=LAWFUL_BASIS_DESCRIPTION)


class ViolationRequest(UTCModel):
    """Request payload for reporting a client-side browser or telemetry violation."""

    model_config = ConfigDict(extra="forbid")
    violation_type: Literal["tab_switch", "window_minimized", "fullscreen_exit", "focus_lost", "clipboard_attempt", "multiple_monitors", "split_screen", "devtools_attempt", "background_audio"]


class EventScoreUpdateRequest(UTCModel):
    """Admin payload for dismissing or adjusting points on a recorded violation event."""

    points: int = Field(..., ge=0, le=1000)
    description: str | None = Field(default=None, max_length=255)
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]


class ManualOffenseRequest(UTCModel):
    """Admin payload for manually logging a custom offense against a session."""

    event_type: str = Field(default="manual_admin_flag", min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=255)
    points: int = Field(..., ge=0, le=1000)


class EventResponse(UTCModel):
    """Serialized violation event recorded during a proctoring session."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    event_type: str
    description: str
    points: int
    category: Literal["observation", "review_signal"] = "review_signal"
    exam_policy_points: int | None = Field(default=None, description="Human-reviewed points included in the controlled attempt total; null means not included.")
    snapshot_url: str | None = None
    audio_url: str | None = None
    created_at: datetime


class SessionStatusResponse(UTCModel):
    """Summary status and risk metrics for a proctoring session."""

    session_id: int
    state_version: int
    candidate_id: str
    candidate_name: str | None = None
    external_exam_id: str | None
    organization_id: str
    token_expires_at: datetime
    last_frame_at: datetime | None
    identity_reviewed: bool
    review_required: bool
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
    concentration_status: str = Field(default="Not Assessed", deprecated=True)
    spoken_warning: str | None = None
    exam_attempt_id: str | None = None
    exam_attempt_status: str | None = None
    voice_warning_count: int = 0
    focus_warning_count: int = 0
    head_turn_warning_count: int = 0
    gaze_away_warning_count: int = 0
    exam_violation_score: int = 0
    exam_reviewed_violation_score: int = 0
    exam_policy_warning: str | None = None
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
    event_count: int = 0
    has_more_events: bool = False


class SessionCreatedResponse(SessionStatusResponse):
    session_token: str


class ReviewRequest(UTCModel):
    decision: Literal["clear", "terminate", "reopen"]
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]


class IdentityResetRequest(UTCModel):
    reason: Annotated[str, StringConstraints(strip_whitespace=True, min_length=3, max_length=255)]


class FrameObservation(UTCModel):
    event_type: str
    description: str


class VisualProposalSummary(UTCModel):
    id: str
    event_type: str
    status: str
    proposed_points: int
    vlm_review_id: str | None = None


class FrameAnalysisResponse(UTCModel):
    """Result returned after analyzing an uploaded camera frame for a session."""

    session_id: int
    exam_attempt_id: str | None = None
    exam_attempt_status: str | None = None
    voice_warning_count: int = 0
    focus_warning_count: int = 0
    head_turn_warning_count: int = 0
    gaze_away_warning_count: int = 0
    exam_violation_score: int = 0
    exam_reviewed_violation_score: int = 0
    exam_policy_warning: str | None = None
    state_version: int
    candidate_name: str | None = None
    face_count: int
    eye_status: str
    head_status: str
    mouth_status: str = "Normal"
    concentration_status: str = Field(default="Not Assessed", deprecated=True)
    spoken_warning: str | None = None
    spoken_warning_cooldown_seconds: int = 60
    supervisor_present: bool = Field(default=False, deprecated=True, description="Always false; visual position does not establish a person's role.")
    background_person_count: int = 0
    additional_person_count: int = 0
    shared_exam_room: bool = True
    writing_permitted: bool = True
    observations: list[FrameObservation] = Field(default_factory=list)
    observations_recorded: bool = False
    vlm_status: str = "disabled"
    vlm_review_id: str | None = None
    visual_proposals: list[VisualProposalSummary] = Field(default_factory=list)
    visual_verification_required: bool = Field(default=True, description="Detector proposals require evidence review before points; a human reviewer can resolve them without VLM.")
    vlm_required: bool = False
    vlm_review_mode: str = "admin_requested"
    phone_detected: bool
    camera_obstructed: bool = False
    book_detected: bool = False
    glasses_detected: bool | None = None
    glasses_score: float | None = Field(default=None, ge=0, le=1, description="Uncalibrated positive-class model score, not proof of smart glasses or misconduct.")
    glasses_detection_status: Literal["disabled", "no_face", "insufficient_face", "unavailable", "uncertain", "detected", "not_detected"] = "disabled"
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
    review_required: bool = False
    latest_event: str
    spoken_warning: str | None = None
    spoken_warning_cooldown_seconds: int = 60
    next_frame_challenge: str | None = Field(
        default=None,
        description="Fresh single-use challenge for the next frame upload when the session remains active; avoids an extra /frame-challenge round-trip.",
    )
    next_frame_challenge_expires_at: datetime | None = None


class AudioAnalysisResponse(UTCModel):
    """Result returned after running spectral voice detection on an uploaded audio clip."""

    session_id: int
    state_version: int
    speech_detected: bool
    confidence: float
    duration_ms: int
    voiced_ms: int
    audio_saved: bool = False
    event_id: int | None = None
    audio_url: str | None = None
    exam_attempt_id: str | None = None
    exam_attempt_status: str | None = None
    voice_warning_count: int = 0
    exam_violation_score: int = 0
    suspicious_score: int
    risk_level: str
    warning_level: str
    terminate_exam: bool
    review_required: bool = False
    latest_event: str
    spoken_warning: str | None = None
    spoken_warning_cooldown_seconds: int = 60


class HeartbeatCheckResponse(UTCModel):
    """Summary returned after checking active sessions for missing camera heartbeats."""

    checked_sessions: int
    violations_logged: int = Field(description="Legacy field name: number of zero-point camera-interruption warnings recorded.")
    affected_session_ids: list[int]
