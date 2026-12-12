"""A local self-test exam; no real enrollment, AI generation or hosted inference."""
from datetime import datetime, timedelta, timezone
import json
import os
import secrets
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response
from pydantic import Field
from sqlalchemy.orm import Session

from app.core.access_control import Principal, authorize, digest
from app.schemas.api_models import UTCModel
from app.core.database import get_db
from app.models.data_models import DemoAttempt, ProctorSession
from app.core.evidence_storage import decrypt, encrypt
from app.services.exam_generation import CandidateExam, CandidateQuestion, StrictModel
from app.core.request_limits import allowed
from app.api.session_api import _audit, _finish, _get_session_or_404
from app.core.settings import integer, production

EXAM_ID = "demo-python-fundamentals-v1"
QUESTIONS = [
    ("Which statement describes a Python list?", ["An ordered, mutable collection", "A collection that can never change", "A single number", "A function declaration"], 0,
     "Lists preserve item order and can be changed after creation."),
    ("What is the index of the first item in a Python list?", ["1", "-1", "0", "10"], 2,
     "Python list indexes start at zero."),
    ("Which method adds an item to the end of a list?", ["pop()", "append()", "clear()", "index()"], 1,
     "append() adds one item to the end of a list."),
    ("What does len(['red', 'green', 'blue']) return?", ["0", "2", "4", "3"], 3,
     "len() returns the number of items; this list contains three items."),
    ("Can a Python list contain duplicate values?", ["No, duplicates always cause an error", "Yes", "Only when sorted", "Only if it is empty"], 1,
     "Python lists can contain duplicate values."),
]


def demo_enabled(response: Response):
    if production() or os.getenv("DEMO_EXAMS_ENABLED", "false").lower() != "true":
        raise HTTPException(404, "Not found")
    response.headers["Cache-Control"] = "no-store"


router = APIRouter(prefix="/demo-exams", tags=["Local Demo Exam"], dependencies=[Depends(demo_enabled)])


class DemoStart(StrictModel):
    duration_minutes: Annotated[int, Field(ge=1, le=180)] = 3
    monitoring_mode: Literal["camera", "practice"] = "camera"


class DemoAnswers(StrictModel):
    answers: Annotated[dict[str, Annotated[int, Field(ge=0, le=3)]], Field(max_length=5)]
    answer_revision: Annotated[int, Field(ge=1)]


class DemoResult(StrictModel):
    score: int
    total_points: int
    correct_answers: dict[str, int]
    explanations: dict[str, str]


class DemoState(UTCModel):
    session_id: int
    status: Literal["active", "submitted", "timed_out", "stopped"]
    monitoring_mode: Literal["camera", "practice"]
    proctoring_status: str
    server_time: datetime
    deadline: datetime
    answer_revision: int
    answers: dict[str, int]
    exam: CandidateExam
    last_frame_at: datetime | None
    result: DemoResult | None


class DemoStarted(DemoState):
    session_token: str


def utcnow():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def saved_answers(attempt):
    return json.loads(decrypt(attempt.answers_encrypted.encode("ascii")))


def _state(session, attempt):
    answers = saved_answers(attempt)
    result = None
    if attempt.status != "active":
        result = DemoResult(score=sum(answers.get(f"q{i}") == question[2] for i, question in enumerate(QUESTIONS, 1)),
            total_points=len(QUESTIONS), correct_answers={f"q{i}": row[2] for i, row in enumerate(QUESTIONS, 1)},
            explanations={f"q{i}": row[3] for i, row in enumerate(QUESTIONS, 1)})
    return DemoState(session_id=session.id, status=attempt.status, monitoring_mode=attempt.monitoring_mode,
        proctoring_status=session.status, server_time=utcnow(), deadline=attempt.deadline,
        answer_revision=attempt.version_id, answers=answers, last_frame_at=session.last_frame_at, result=result,
        exam=CandidateExam(exam_id=EXAM_ID, candidate_id=session.candidate_id, exam_type="objective",
            title="Python Fundamentals Demo", difficulty="easy", duration_minutes=attempt.duration_minutes,
            total_points=len(QUESTIONS), questions=[CandidateQuestion(question_id=f"q{i}", question=row[0],
                options=row[1], points=1) for i, row in enumerate(QUESTIONS, 1)]))


def _close(db, session, attempt, status):
    attempt.status = status
    if session.status == "active":
        session.status, session.ended_at, session.look_away_since = "completed", utcnow(), None
    _audit(db, Principal(session.organization_id, "candidate", f"demo:{session.id}"), "demo_" + status, session.id)
    _finish(db, session)


def _refresh(db, session, attempt):
    if attempt.status == "active":
        if session.status != "active":
            _close(db, session, attempt, "stopped")
        elif utcnow() >= attempt.deadline:
            _close(db, session, attempt, "timed_out")


def _load(db, session_id, token):
    session = _get_session_or_404(db, session_id)
    authorize(session, None, token)
    attempt = db.query(DemoAttempt).filter_by(session_id=session_id).with_for_update().first()
    if attempt is None:
        raise HTTPException(404, "Demo attempt not found")
    _refresh(db, session, attempt)
    return session, attempt


def _save(attempt, payload):
    if not set(payload.answers).issubset({f"q{i}" for i in range(1, len(QUESTIONS) + 1)}):
        raise HTTPException(422, "Unknown question ID")
    if payload.answer_revision != attempt.version_id:
        raise HTTPException(409, "Answers changed in another tab. Reload this demo to recover the latest saved answers.")
    attempt.answers_encrypted = encrypt(json.dumps(payload.answers).encode()).decode("ascii")


@router.post("", response_model=DemoStarted, status_code=201)
def start_demo(payload: DemoStart, request: Request, db: Session = Depends(get_db)):
    if not allowed("demo-exams:" + (request.client.host if request.client else "local"), 10):
        raise HTTPException(429, "Please wait a minute before starting another demo", headers={"Retry-After": "60"})
    now, token = utcnow(), secrets.token_urlsafe(32)
    session = ProctorSession(organization_id="demo-sandbox", candidate_id="demo-" + uuid.uuid4().hex,
        candidate_name="Demo learner", external_exam_id=EXAM_ID, session_token=digest(token), started_at=now,
        last_heartbeat_at=now, token_expires_at=now + timedelta(seconds=max(integer("TOKEN_TTL_SECONDS", 14400), payload.duration_minutes * 60 + 3600)),
        privacy_notice_version="local-self-test-v1", lawful_basis_reference="local-demo-not-for-real-exam-use")
    db.add(session)
    db.flush()
    attempt = DemoAttempt(session_id=session.id, duration_minutes=payload.duration_minutes,
        deadline=now + timedelta(minutes=payload.duration_minutes), monitoring_mode=payload.monitoring_mode,
        answers_encrypted=encrypt(b"{}").decode("ascii"))
    db.add(attempt)
    _audit(db, Principal("demo-sandbox", "candidate", f"demo:{session.id}"), "demo_started", session.id)
    db.commit()
    return DemoStarted(**_state(session, attempt).model_dump(), session_token=token)


@router.get("/{session_id}", response_model=DemoState)
def get_demo(session_id: int, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    return _state(*_load(db, session_id, x_session_token))


@router.put("/{session_id}/answers", response_model=DemoState)
def save_demo(payload: DemoAnswers, session_id: int, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    session, attempt = _load(db, session_id, x_session_token)
    if attempt.status == "active":
        _save(attempt, payload)
        db.commit()
    return _state(session, attempt)


@router.post("/{session_id}/submit", response_model=DemoState)
def submit_demo(payload: DemoAnswers, session_id: int, db: Session = Depends(get_db), x_session_token: str | None = Header(None)):
    session, attempt = _load(db, session_id, x_session_token)
    if attempt.status == "active":
        _save(attempt, payload)
        _close(db, session, attempt, "submitted")
    return _state(session, attempt)


def expire_demo_attempts(db):
    # Called by the watchdog even if the browser closes or loses its connection.
    ids = [row.session_id for row in db.query(DemoAttempt).filter(
        DemoAttempt.status == "active", DemoAttempt.deadline <= utcnow()).order_by(DemoAttempt.session_id).limit(200).all()]
    for session_id in ids:
        session = _get_session_or_404(db, session_id)
        attempt = db.query(DemoAttempt).filter_by(session_id=session_id).with_for_update().first()
        if attempt:
            _refresh(db, session, attempt)
