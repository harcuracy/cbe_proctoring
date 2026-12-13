"""Scoped learner delivery with explicit administrator-configured monitoring policy.

Browser reports are untrusted telemetry. A policy stop locks an attempt for
review; it never declares misconduct or automatically grades a candidate.
"""
from datetime import datetime, timedelta, timezone
import json
import secrets
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core.access_control import Principal, authorize, digest
from app.schemas.api_models import LAWFUL_BASIS_DESCRIPTION, PRIVACY_NOTICE_DESCRIPTION, ScoringConfigUpdate, UTCModel
from app.core.database import get_db
from app.models.data_models import CourseExamAttempt, ExamAttemptSignal, OrganizationExamPolicy, ProctorEvent, ProctorSession, StoredCourseExam
from app.api.exam_api import require_admin
from app.services.exam_generation import CandidateExam, CourseId, StrictModel
from app.api.knowledge_api import opened, sealed
from app.core.request_limits import allowed
from app.api.session_api import _audit, _finish
from app.services.spoken_warnings import build_spoken_warning

router = APIRouter(prefix="/exam-attempts", tags=["Controlled Exam Delivery"])
ClientId = Annotated[str, Field(pattern=r"^[a-f0-9-]{36}$")]


def now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


class ExamPolicy(StrictModel):
    detection_rules: ScoringConfigUpdate | None = Field(default=None,
        description="Detector, room and browser scoring overrides frozen into the issued session. Omitted settings inherit organization scoring.")
    second_camera_required: bool = False
    voice_monitoring: bool = True
    voice_warning_limit: Annotated[int, Field(ge=1, le=20)] = 3
    end_on_voice_limit: bool = True
    focus_warning_limit: Annotated[int, Field(ge=1, le=20)] = 3
    focus_monitoring: bool = True
    end_on_focus_limit: bool = True
    head_turn_monitoring: bool = False
    gaze_away_monitoring: bool = False
    voice_warning_points: Annotated[int, Field(ge=0, le=1000)] = 0
    focus_warning_points: Annotated[int, Field(ge=0, le=1000)] = 0
    head_turn_warning_points: Annotated[int, Field(ge=0, le=1000)] = 5
    gaze_away_warning_points: Annotated[int, Field(ge=0, le=1000)] = 3
    visual_sustain_seconds: Annotated[int, Field(ge=3, le=30)] = 6
    visual_cooldown_seconds: Annotated[int, Field(ge=10, le=300)] = 30
    score_limit_enabled: bool = False
    violation_score_limit: Annotated[int, Field(ge=1, le=10000)] = 20
    score_limit_action: Literal["stop", "submit"] = "submit"
    spoken_warning_after_violations: Annotated[int, Field(ge=1, le=50)] = 1


class IssueAttempt(StrictModel):
    exam_id: CourseId
    candidate_name: Annotated[str, Field(min_length=1, max_length=128)]
    privacy_notice_version: CourseId = Field(description=PRIVACY_NOTICE_DESCRIPTION)
    lawful_basis_reference: Annotated[str, Field(min_length=3, max_length=255)] = Field(description=LAWFUL_BASIS_DESCRIPTION)
    policy: ExamPolicy | None = None
    default_policy_version: Annotated[int, Field(ge=0)] | None = None


class DefaultPolicy(StrictModel):
    policy: ExamPolicy
    version: Annotated[int, Field(ge=0)]


class AttemptIssued(UTCModel):
    attempt_id: str = Field(description="Persist this ID on your platform server with the learner/exam assignment.")
    session_id: int = Field(description="Linked proctoring session; do not create another session for this attempt.")
    session_token: str = Field(description="Secret candidate credential returned at issuance. Deliver only to the authenticated assigned learner over HTTPS. Use X-Session-Token; never put it in URLs or logs.", json_schema_extra={"format": "password"})
    candidate_id: str
    candidate_url: str = Field(description="Optional supplied HTML client path. Your frontend may use its own exam route.")
    setup_deadline: datetime = Field(description="UTC deadline for completing preflight; the exam timer starts only after successful /start.")


def organization_policy(db, organization_id):
    row = db.get(OrganizationExamPolicy, organization_id)
    if row:
        return DefaultPolicy(policy=ExamPolicy.model_validate_json(row.policy_json), version=row.version_id)
    # Match the existing administrator UI's initial policy.
    return DefaultPolicy(policy=ExamPolicy(second_camera_required=True, voice_warning_points=5, focus_warning_points=5,
        end_on_voice_limit=False, end_on_focus_limit=False, score_limit_enabled=True), version=0)


@router.get("/default-policy", response_model=DefaultPolicy)
def get_default_policy(principal=Depends(require_admin), db: Session = Depends(get_db)):
    return organization_policy(db, principal.organization_id)


@router.put("/default-policy", response_model=DefaultPolicy)
def save_default_policy(payload: DefaultPolicy, principal=Depends(require_admin), db: Session = Depends(get_db)):
    row = db.query(OrganizationExamPolicy).filter_by(organization_id=principal.organization_id).with_for_update().first()
    current_version = row.version_id if row else 0
    if payload.version != current_version:
        raise HTTPException(409, "Default exam rules changed. Reload the current rules before saving again")
    if row is None:
        row = OrganizationExamPolicy(organization_id=principal.organization_id, policy_json=payload.policy.model_dump_json())
        db.add(row)
    else:
        row.policy_json = payload.policy.model_dump_json()
        row.updated_at = now()
        # Also advance the version when the same policy is deliberately saved.
        row.version_id += 1
    _audit(db, principal, "default_exam_policy_updated", policy=payload.policy.model_dump(), previous_version=current_version)
    db.commit()
    return DefaultPolicy(policy=payload.policy, version=row.version_id)


class MonitorState(StrictModel):
    client_id: ClientId
    desktop: bool
    camera: bool
    microphone: bool
    fullscreen: bool
    visible: bool
    voice_monitor_ready: bool


class AttemptAnswers(StrictModel):
    client_id: ClientId
    answer_revision: Annotated[int, Field(ge=1)]
    answers: Annotated[dict[CourseId, int | Annotated[str, Field(max_length=12000)]], Field(max_length=20)]


class AttemptSignal(StrictModel):
    client_id: ClientId
    event_id: ClientId
    kind: Literal["voice_activity", "attention_lost", "attention_restored"]


class AttemptState(UTCModel):
    attempt_id: str
    session_id: int | None
    candidate_id: str
    title: str
    duration_minutes: int
    question_count: int
    status: str
    ended_reason: str | None
    server_time: datetime
    setup_deadline: datetime
    deadline: datetime | None
    policy: ExamPolicy
    voice_warnings: int
    focus_warnings: int
    head_turn_warnings: int
    gaze_away_warnings: int
    violation_score: int
    reviewed_violation_score: int = 0
    latest_policy_warning: str | None
    spoken_warning: str | None = None
    answer_revision: int
    answers: dict
    exam: CandidateExam | None


def exam_for(db, attempt):
    return CandidateExam.model_validate(opened(db.get(StoredCourseExam, attempt.exam_id).payload_encrypted)["assignment"]["exam"])


def state(db, attempt):
    exam = exam_for(db, attempt)
    temporal_state = json.loads(attempt.visual_state_json)
    return AttemptState(attempt_id=attempt.id, session_id=attempt.session_id, candidate_id=attempt.candidate_id,
        title=exam.title, duration_minutes=exam.duration_minutes, question_count=len(exam.questions), status=attempt.status,
        ended_reason=attempt.ended_reason, server_time=now(), setup_deadline=attempt.setup_deadline, deadline=attempt.deadline,
        policy=ExamPolicy.model_validate_json(attempt.policy_json), voice_warnings=attempt.voice_warnings,
        focus_warnings=attempt.focus_warnings, answer_revision=attempt.answer_revision, answers=opened(attempt.answers_encrypted),
        head_turn_warnings=attempt.head_turn_warnings, gaze_away_warnings=attempt.gaze_away_warnings,
        violation_score=attempt.violation_score, latest_policy_warning=temporal_state.get("latest_warning"),
        spoken_warning=temporal_state.get("latest_spoken_warning"),
        reviewed_violation_score=attempt.reviewed_violation_score,
        exam=exam if attempt.client_id else None)


def close(db, attempt, session, reason, status="policy_stopped", *, commit=True):
    attempt.status, attempt.ended_reason = status, reason
    from app.api.second_camera_api import end_pair
    end_pair(db, attempt)
    if session.status == "active":
        session.status, session.ended_at = "completed", now()
    if status == "policy_stopped" or reason == "violation_score_limit":
        session.review_required = True
    session.latest_event = "Exam attempt closed: " + reason
    _audit(db, Principal(session.organization_id, "system", "exam-policy"), "exam_attempt_closed", session.id,
           attempt_id=attempt.id, reason=reason, status=status, violation_score=attempt.violation_score,
           reviewed_violation_score=attempt.reviewed_violation_score)
    if commit:
        _finish(db, session)


def record_policy_warning(db, attempt, session, policy, kind, current):
    counters = {"voice": "voice_warnings", "focus": "focus_warnings",
                "head_turn": "head_turn_warnings", "gaze_away": "gaze_away_warnings"}
    descriptions = {"voice": "Speech activity was reported. Please follow the exam's speaking rules.",
                    "focus": "The exam view was left. Please return to fullscreen.",
                    "head_turn": "A sustained sideways head turn was detected. Please face your exam screen.",
                    "gaze_away": "Sustained gaze away from the camera was estimated. Please check your screen position."}
    field = counters[kind]
    setattr(attempt, field, getattr(attempt, field) + 1)
    points = getattr(policy, kind + "_warning_points")
    attempt.violation_score += points
    message = descriptions[kind] + f" Policy points: +{points}; total {attempt.violation_score}."
    voice_near_limit = policy.end_on_voice_limit and kind == "voice" and attempt.voice_warnings == max(1, policy.voice_warning_limit - 1)
    focus_near_limit = policy.end_on_focus_limit and kind == "focus" and attempt.focus_warnings == max(1, policy.focus_warning_limit - 1)
    score_near_limit = policy.score_limit_enabled and points > 0 and attempt.violation_score < policy.violation_score_limit and (attempt.violation_score + points) >= policy.violation_score_limit
    total_warnings = attempt.voice_warnings + attempt.focus_warnings + attempt.head_turn_warnings + attempt.gaze_away_warnings
    spoken = (
        build_spoken_warning(session, kind, final_warning=bool(voice_near_limit or focus_near_limit or score_near_limit))
        if total_warnings >= policy.spoken_warning_after_violations
        else None
    )
    temporal = json.loads(attempt.visual_state_json)
    temporal["latest_warning"] = message
    temporal["latest_spoken_warning"] = spoken
    attempt.visual_state_json = json.dumps(temporal)
    session.latest_event = "Exam policy warning: " + kind
    # Exam policy points are separate from academic marks and the review-risk score.
    db.add(ProctorEvent(session_id=session.id, event_type="observation_exam_policy_" + kind,
        description=message, points=0, created_at=current))
    _audit(db, Principal(session.organization_id, "system", "exam-policy"), "exam_policy_warning", session.id,
        attempt_id=attempt.id, kind=kind, policy_points=points, total_policy_points=attempt.violation_score)
    return message


def apply_policy_limits(db, attempt, session, policy, *, commit=True):
    if policy.score_limit_enabled and attempt.violation_score >= policy.violation_score_limit:
        close(db, attempt, session, "violation_score_limit",
              "submitted" if policy.score_limit_action == "submit" else "policy_stopped", commit=commit)
        return True
    if policy.voice_monitoring and attempt.voice_warnings >= policy.voice_warning_limit:
        session.review_required = True
        if policy.end_on_voice_limit:
            close(db, attempt, session, "voice_warning_limit", commit=commit)
            return True
    if policy.focus_monitoring and policy.end_on_focus_limit and attempt.focus_warnings >= policy.focus_warning_limit:
        close(db, attempt, session, "focus_warning_limit", commit=commit)
        return True
    return False


def sync_reviewed_event_points(db, session, event, points, current):
    """Apply a reviewed event's delta exactly once; the session is locked by caller.

    New contributions require an active attempt. Corrections to previously
    counted events remain possible after closure but never reopen an attempt.
    """
    if event.event_type.startswith("observation_") or event.event_type == "heartbeat_gap":
        return
    attempt = db.query(CourseExamAttempt).filter_by(session_id=session.id).with_for_update().first()
    if not attempt:
        return
    refresh(db, attempt, session, commit=False, current=current)
    if event.exam_policy_points is None and attempt.status != "active":
        return
    previous = event.exam_policy_points or 0
    points = max(0, int(points))
    delta = points - previous
    event.exam_policy_points = points
    if not delta:
        return
    attempt.reviewed_violation_score += delta
    attempt.violation_score += delta
    message = f"Reviewed proctoring points: {event.event_type} {delta:+d}; total {attempt.violation_score}."
    temporal = json.loads(attempt.visual_state_json)
    temporal["latest_warning"] = message
    attempt.visual_state_json = json.dumps(temporal)
    _audit(db, Principal(session.organization_id, "system", "exam-policy"), "exam_reviewed_points_updated", session.id,
           attempt_id=attempt.id, event_id=event.id, previous_points=previous, points=points,
           delta=delta, total_policy_points=attempt.violation_score,
           reviewed_violation_score=attempt.reviewed_violation_score)
    if attempt.status == "active":
        apply_policy_limits(db, attempt, session, ExamPolicy.model_validate_json(attempt.policy_json), commit=False)


def camera_policy(db, session, analysis, current):
    """Temporal observations, never a concentration/intent assessment. Caller commits."""
    attempt = db.query(CourseExamAttempt).filter_by(session_id=session.id).first()
    if not attempt or attempt.status != "active":
        return None
    if current >= attempt.deadline:
        close(db, attempt, session, "deadline_reached", "timed_out", commit=False)
        return None
    policy = ExamPolicy.model_validate_json(attempt.policy_json)
    temporal = json.loads(attempt.visual_state_json)
    timestamp = current.replace(tzinfo=timezone.utc).timestamp()
    valid = analysis["face_count"] == 1 and not analysis.get("camera_obstructed")
    head = analysis.get("head_status")
    conditions = {
        "head_turn": policy.head_turn_monitoring and valid and head in ("Looking Left", "Looking Right"),
        # Do not double count one orientation, or penalize downward writing posture.
        "gaze_away": policy.gaze_away_monitoring and valid and head == "Straight" and analysis.get("eye_status") == "Looking Away",
    }
    counted = None
    for kind, observed in conditions.items():
        tracking = temporal.get(kind, {})
        previous = tracking.get("last")
        if previous is not None and timestamp <= previous:
            continue
        if not observed:
            tracking.pop("since", None)
        else:
            if previous is None or timestamp - previous > 8 or "since" not in tracking:
                tracking["since"] = timestamp
            if (timestamp - tracking["since"] >= policy.visual_sustain_seconds
                and timestamp - tracking.get("last_count", float("-inf")) >= policy.visual_cooldown_seconds):
                tracking["last_count"], tracking["since"] = timestamp, timestamp
                counted = kind
        tracking["last"] = timestamp
        temporal[kind] = tracking
    attempt.visual_state_json = json.dumps(temporal)
    if counted:
        record_policy_warning(db, attempt, session, policy, counted, current)
        apply_policy_limits(db, attempt, session, policy, commit=False)
        return json.loads(attempt.visual_state_json).get("latest_spoken_warning")
    return None


def refresh(db, attempt, session, *, commit=True, current=None):
    if attempt.status not in ("ready", "active"):
        return
    current = current or now()
    if session.status != "active":
        close(db, attempt, session, "proctor_session_ended", commit=commit)
    elif attempt.status == "ready" and current >= attempt.setup_deadline:
        close(db, attempt, session, "setup_expired", "expired", commit=commit)
    elif attempt.status == "active":
        if current >= attempt.deadline:
            close(db, attempt, session, "deadline_reached", "timed_out", commit=commit)
        elif not attempt.last_monitor_at or current - attempt.last_monitor_at > timedelta(seconds=30):
            close(db, attempt, session, "monitoring_disconnected", commit=commit)
        elif attempt.unhealthy_since and current - attempt.unhealthy_since >= timedelta(seconds=15):
            close(db, attempt, session, "monitoring_requirements_lost", commit=commit)


def load(db, attempt_id, api_key, token):
    attempt = db.query(CourseExamAttempt).filter_by(id=attempt_id).first()
    if not attempt or attempt.session_id is None:
        raise HTTPException(404, "Exam attempt not found")
    session = db.query(ProctorSession).filter_by(id=attempt.session_id).with_for_update().first()
    authorize(session, api_key, token)
    db.refresh(attempt, with_for_update=True)
    refresh(db, attempt, session)
    return attempt, session


def client(attempt, client_id):
    if attempt.client_id != client_id:
        raise HTTPException(409, "This attempt belongs to another browser session. Return to the original exam window")


def healthy(payload, policy):
    return all((payload.desktop, payload.camera, payload.microphone, payload.fullscreen, payload.visible,
                payload.voice_monitor_ready or not policy.voice_monitoring))


@router.post("", status_code=201, response_model=AttemptIssued,
             summary="Issue a saved exam and return scoped candidate access")
def issue(payload: IssueAttempt, principal=Depends(require_admin), db: Session = Depends(get_db)):
    stored = db.query(StoredCourseExam).filter_by(exam_id=payload.exam_id, organization_id=principal.organization_id).first()
    if not stored:
        raise HTTPException(404, "Saved exam not found")
    if db.query(CourseExamAttempt).filter_by(exam_id=stored.exam_id).first():
        raise HTTPException(409, "This saved exam has already been issued. Generate a fresh exam for a retake")
    exam = CandidateExam.model_validate(opened(stored.payload_encrypted)["assignment"]["exam"])
    defaults = organization_policy(db, principal.organization_id)
    if payload.policy is None and payload.default_policy_version is not None and payload.default_policy_version != defaults.version:
        raise HTTPException(409, "Default exam rules changed. Reopen Issue exam to review the current rules")
    policy = payload.policy if payload.policy is not None else defaults.policy
    if payload.policy is not None and defaults.policy.detection_rules is not None:
        inherited = defaults.policy.detection_rules.model_dump(exclude_unset=True, exclude_none=True)
        if policy.detection_rules is not None:
            inherited.update(policy.detection_rules.model_dump(exclude_unset=True, exclude_none=True))
        policy = policy.model_copy(update={"detection_rules": ScoringConfigUpdate.model_validate(inherited)})
    detection_rules = {"shared_exam_room": False, "movement_reminder_enabled": False, "spoken_warning_after_violations": policy.spoken_warning_after_violations}
    if policy.detection_rules is not None:
        detection_rules.update(policy.detection_rules.model_dump(exclude_unset=True, exclude_none=True))
    if detection_rules.get("spoken_warning_after_violations") != policy.spoken_warning_after_violations:
        policy = policy.model_copy(update={"spoken_warning_after_violations": int(detection_rules["spoken_warning_after_violations"])})
    current, token = now(), secrets.token_urlsafe(32)
    session = ProctorSession(organization_id=principal.organization_id, candidate_id=exam.candidate_id,
        candidate_name=payload.candidate_name, external_exam_id=exam.exam_id, session_token=digest(token),
        token_expires_at=current + timedelta(minutes=exam.duration_minutes + 75), started_at=current,
        last_heartbeat_at=current, privacy_notice_version=payload.privacy_notice_version,
        lawful_basis_reference=payload.lawful_basis_reference,
        custom_scoring_json=json.dumps(detection_rules))
    db.add(session); db.flush()
    attempt = CourseExamAttempt(id=uuid.uuid4().hex, session_id=session.id, exam_id=exam.exam_id,
        organization_id=principal.organization_id, candidate_id=exam.candidate_id, status="ready",
        policy_json=policy.model_dump_json(), answers_encrypted=sealed({}), setup_deadline=current + timedelta(minutes=15))
    db.add(attempt)
    _audit(db, principal, "exam_attempt_issued", session.id, attempt_id=attempt.id, policy=policy.model_dump(),
           policy_source="override" if payload.policy is not None else "organization_default",
           default_policy_version=defaults.version)
    db.commit()
    return {"attempt_id": attempt.id, "session_id": session.id, "session_token": token,
            "candidate_id": exam.candidate_id, "candidate_url": "/exam.html", "setup_deadline": attempt.setup_deadline.isoformat() + "Z"}


@router.get("/{attempt_id}", response_model=AttemptState)
def get_attempt(attempt_id: str, db: Session = Depends(get_db), x_api_key: str | None = Header(None), x_session_token: str | None = Header(None)):
    if x_api_key is not None:
        principal = authorize(None, x_api_key, None, admin=True)
        archived = db.query(CourseExamAttempt).filter_by(id=attempt_id, organization_id=principal.organization_id).first()
        if archived and archived.session_id is None:
            return state(db, archived)
    attempt, _ = load(db, attempt_id, x_api_key, x_session_token)
    return state(db, attempt)


@router.post("/{attempt_id}/start", response_model=AttemptState)
def start(payload: MonitorState, attempt_id: str, request: Request, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session = load(db, attempt_id, None, x_session_token)
    if attempt.status != "ready":
        client(attempt, payload.client_id)
        return state(db, attempt)
    ua = request.headers.get("user-agent", "").lower()
    if any(name in ua for name in ("android", "iphone", "ipad", "ipod", "mobile")) or not healthy(payload, ExamPolicy.model_validate_json(attempt.policy_json)):
        raise HTTPException(422, "Use a laptop or desktop with a working camera, microphone and active fullscreen monitoring")
    if not session.last_frame_at or now() - session.last_frame_at > timedelta(seconds=30) or session.face_count != 1:
        raise HTTPException(422, "Run the camera check with exactly one visible face before starting")
    from app.api.second_camera_api import ready as second_camera_ready
    if ExamPolicy.model_validate_json(attempt.policy_json).second_camera_required and not second_camera_ready(db, attempt, session, payload.client_id):
        raise HTTPException(422, "Scan the QR code and confirm the phone-camera view before starting")
    attempt.client_id, attempt.status = payload.client_id, "active"
    attempt.deadline = now() + timedelta(minutes=exam_for(db, attempt).duration_minutes)
    attempt.last_monitor_at = now()
    _audit(db, Principal(session.organization_id, "candidate", f"candidate:{session.id}"), "exam_attempt_started", session.id, attempt_id=attempt.id)
    db.commit()
    return state(db, attempt)


@router.post("/{attempt_id}/heartbeat", response_model=AttemptState)
def heartbeat(payload: MonitorState, attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session = load(db, attempt_id, None, x_session_token)
    client(attempt, payload.client_id)
    if attempt.status == "active":
        attempt.last_monitor_at = session.last_heartbeat_at = now()
        from app.api.second_camera_api import ready as second_camera_ready
        policy = ExamPolicy.model_validate_json(attempt.policy_json)
        phone_ready = not policy.second_camera_required or second_camera_ready(db, attempt, session)
        if phone_ready and healthy(payload, policy) and session.last_frame_at and now() - session.last_frame_at <= timedelta(seconds=30):
            attempt.unhealthy_since = None
        elif not attempt.unhealthy_since:
            attempt.unhealthy_since = now()
        db.commit()
    return state(db, attempt)


@router.post("/{attempt_id}/signals", response_model=AttemptState)
def signal(payload: AttemptSignal, attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session = load(db, attempt_id, None, x_session_token)
    client(attempt, payload.client_id)
    if attempt.status != "active" or db.query(ExamAttemptSignal).filter_by(id=payload.event_id, attempt_id=attempt.id).first():
        return state(db, attempt)
    if not allowed("exam-signals:" + attempt.id, 60):
        raise HTTPException(429, "Monitoring signal rate limit exceeded", headers={"Retry-After": "60"})
    policy = ExamPolicy.model_validate_json(attempt.policy_json)
    db.add(ExamAttemptSignal(id=payload.event_id, attempt_id=attempt.id))
    counted = False
    kind = None
    if payload.kind == "voice_activity" and policy.voice_monitoring and (not attempt.last_voice_at or now() - attempt.last_voice_at >= timedelta(seconds=5)):
        kind = "voice"
        attempt.last_voice_at, counted = now(), True
    elif payload.kind == "attention_lost" and policy.focus_monitoring and not attempt.focus_away:
        kind = "focus"
        attempt.focus_away, counted = True, True
    elif payload.kind == "attention_restored":
        attempt.focus_away = False
    spoken = None
    if counted:
        record_policy_warning(db, attempt, session, policy, kind, now())
        spoken = json.loads(attempt.visual_state_json).get("latest_spoken_warning")
    if apply_policy_limits(db, attempt, session, policy):
        pass
    elif counted:
        _finish(db, session, spoken_warning=spoken)
    else:
        db.commit()
    return state(db, attempt)


def save(db, attempt, payload):
    session = db.get(ProctorSession, attempt.session_id)
    from app.api.second_camera_api import ready as second_camera_ready
    if ExamPolicy.model_validate_json(attempt.policy_json).second_camera_required and not second_camera_ready(db, attempt, session):
        raise HTTPException(409, "Restore the phone camera before saving answers")
    if (attempt.unhealthy_since or not attempt.last_monitor_at or now() - attempt.last_monitor_at > timedelta(seconds=15)
            or not session.last_frame_at or now() - session.last_frame_at > timedelta(seconds=30)):
        raise HTTPException(409, "Restore camera, microphone, focus and fullscreen monitoring before saving answers")
    if payload.answer_revision != attempt.answer_revision:
        raise HTTPException(409, "Answers changed; refresh the current attempt before retrying")
    questions = {question.question_id: question for question in exam_for(db, attempt).questions}
    if set(payload.answers) - set(questions):
        raise HTTPException(422, "Unknown question ID")
    for key, value in payload.answers.items():
        if questions[key].question_type == "objective":
            if type(value) is not int or not 0 <= value <= 3:
                raise HTTPException(422, "Objective answers require an option index from 0 to 3")
        elif not isinstance(value, str):
            raise HTTPException(422, "Written and coding answers require text")
    attempt.answers_encrypted, attempt.answer_revision = sealed(payload.answers), attempt.answer_revision + 1


@router.put("/{attempt_id}/answers", response_model=AttemptState)
def answers(payload: AttemptAnswers, attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, _ = load(db, attempt_id, None, x_session_token)
    client(attempt, payload.client_id)
    if attempt.status == "active":
        save(db, attempt, payload)
        db.commit()
    return state(db, attempt)


@router.post("/{attempt_id}/submit", response_model=AttemptState)
def submit(payload: AttemptAnswers, attempt_id: str, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    attempt, session = load(db, attempt_id, None, x_session_token)
    client(attempt, payload.client_id)
    if attempt.status == "active":
        save(db, attempt, payload)
        close(db, attempt, session, "candidate_submitted", "submitted")
    return state(db, attempt)


def expire_attempts(db):
    current = now()
    rows = db.query(CourseExamAttempt).filter(CourseExamAttempt.status.in_(("ready", "active")),
        CourseExamAttempt.session_id.is_not(None)).join(ProctorSession, ProctorSession.id == CourseExamAttempt.session_id).filter(or_(
            ProctorSession.status != "active",
            and_(CourseExamAttempt.status == "ready", CourseExamAttempt.setup_deadline <= current),
            and_(CourseExamAttempt.status == "active", or_(CourseExamAttempt.deadline <= current,
                CourseExamAttempt.last_monitor_at <= current - timedelta(seconds=30),
                CourseExamAttempt.unhealthy_since <= current - timedelta(seconds=15)))
        )).order_by(CourseExamAttempt.setup_deadline).limit(200).all()
    for attempt in rows:
        session = db.query(ProctorSession).filter_by(id=attempt.session_id).with_for_update().first()
        if session:
            db.refresh(attempt, with_for_update=True)
            refresh(db, attempt, session)
