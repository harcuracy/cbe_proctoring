"""Durable bounded generation queue. Exam publication and job completion are atomic."""
import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import logging
import os
from types import SimpleNamespace
from typing import Annotated, Literal
import uuid

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field
from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.core.database import get_db, SessionLocal
from app.models.data_models import ExamGenerationJob
from app.api.exam_api import require_admin
from app.services.exam_generation import StrictModel
from app.schemas.api_models import UTCModel
from app.api.knowledge_api import (KnowledgeExamRequest, configured, exam_settings, generate_and_save,
                               opened, progress, sealed)
from app.services import question_registry

router = APIRouter(prefix="/knowledge/generation-jobs", tags=["Exam Generation Jobs"])
logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 4
MAX_PENDING_PER_ORGANIZATION = 5000


def worker_count():
    value = int(os.getenv("EXAM_GENERATION_WORKERS", "2"))
    if not 1 <= value <= 4:
        raise ValueError("EXAM_GENERATION_WORKERS must be between 1 and 4 per process")
    return value


class JobRequest(StrictModel):
    request_key: Annotated[str, Field(min_length=8, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")]
    exam: KnowledgeExamRequest


class BatchRequest(StrictModel):
    items: Annotated[list[JobRequest], Field(min_length=1, max_length=100)]


class GenerationJobStatus(UTCModel):
    job_id: str
    candidate_id: str
    status: Literal['queued', 'running', 'completed', 'failed']
    attempts: int = Field(ge=0)
    exam_id: str | None = Field(description="Set on completion; retrieve the private assignment server-side through GET /knowledge/exams/{exam_id}.")
    error_code: str | None
    error_message: str | None
    created_at: datetime
    completed_at: datetime | None


class GenerationJobBatch(UTCModel):
    items: list[GenerationJobStatus]


class GenerationJobList(GenerationJobBatch):
    has_more: bool


def view(row):
    return {"job_id": row.id, "candidate_id": row.candidate_id, "status": row.status,
            "attempts": row.attempts, "exam_id": row.exam_id, "error_code": row.error_code,
            "error_message": row.error_message, "created_at": row.created_at.isoformat() + "Z",
            "completed_at": row.completed_at.isoformat() + "Z" if row.completed_at else None}


def enqueue(items, principal, db):
    organization = principal.organization_id
    if len({item.request_key for item in items}) != len(items):
        raise HTTPException(422, "Each request key in a batch must be distinct")
    token = question_registry.acquire(db, organization)
    try:
        rows, new = [], []
        for item in items:
            payload = item.exam.model_dump()
            digest = hashlib.sha256(json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
            existing = db.query(ExamGenerationJob).filter_by(organization_id=organization, request_key=item.request_key).first()
            if existing:
                if existing.request_fingerprint != digest:
                    raise HTTPException(409, "This request key already belongs to different exam settings")
                rows.append(existing)
                continue
            scope = {course.course_id for course in progress(db, organization, item.exam.candidate_id).courses}
            if any(course_id not in scope for course_id in item.exam.course_ids):
                raise HTTPException(403, "Selected courses are outside a learner's stored studied scope")
            row = ExamGenerationJob(id=uuid.uuid4().hex, organization_id=organization,
                candidate_id=item.exam.candidate_id, request_key=item.request_key, request_fingerprint=digest,
                request_encrypted=sealed(payload), status="queued", attempts=0, created_at=datetime.utcnow(),
                available_at=datetime.utcnow())
            rows.append(row)
            new.append(row)
        if new:
            configured()
            model = exam_settings()
            if not model.enabled or model.missing:
                raise HTTPException(503, "Configure and enable the private exam generation provider first")
            pending = db.query(ExamGenerationJob).filter_by(organization_id=organization).filter(
                ExamGenerationJob.status.in_(("queued", "running"))).count()
            if pending + len(new) > MAX_PENDING_PER_ORGANIZATION:
                raise HTTPException(429, "Exam generation queue is full; retry after jobs finish", headers={"Retry-After": "30"})
            question_registry.claim(db, organization, token)
            db.add_all(new)
        db.commit()
        return [view(row) for row in rows]
    finally:
        question_registry.release(db, organization, token)


@router.post("", status_code=202, response_model=GenerationJobStatus)
def submit(request: JobRequest, principal=Depends(require_admin), db: Session = Depends(get_db)):
    return enqueue([request], principal, db)[0]


@router.post("/batch", status_code=202, response_model=GenerationJobBatch)
def submit_batch(request: BatchRequest, principal=Depends(require_admin), db: Session = Depends(get_db)):
    return {"items": enqueue(request.items, principal, db)}


@router.get("", response_model=GenerationJobList)
def list_jobs(limit: Annotated[int, Field(ge=1, le=100)] = 20,
              offset: Annotated[int, Field(ge=0)] = 0,
              principal=Depends(require_admin), db: Session = Depends(get_db)):
    rows = db.query(ExamGenerationJob).filter_by(organization_id=principal.organization_id).order_by(
        ExamGenerationJob.created_at.desc(), ExamGenerationJob.id.desc()).offset(offset).limit(limit + 1).all()
    return {"items": [view(row) for row in rows[:limit]], "has_more": len(rows) > limit}


@router.get("/{job_id}", response_model=GenerationJobStatus)
def get_job(job_id: str, principal=Depends(require_admin), db: Session = Depends(get_db)):
    row = db.query(ExamGenerationJob).filter_by(id=job_id, organization_id=principal.organization_id).first()
    if not row:
        raise HTTPException(404, "Generation job not found")
    return view(row)


def claim_one(db):
    now = datetime.utcnow()
    available = or_(and_(ExamGenerationJob.status == "queued", ExamGenerationJob.available_at <= now),
                    and_(ExamGenerationJob.status == "running", ExamGenerationJob.lease_expires_at <= now))
    db.query(ExamGenerationJob).filter(available, ExamGenerationJob.attempts >= MAX_ATTEMPTS).update(
        {"status": "failed", "error_code": "retry_limit", "error_message": "Generation stopped after repeated interruptions; submit a new request.",
         "completed_at": now, "lease_token": None, "lease_expires_at": None}, synchronize_session=False)
    db.commit()
    row = db.query(ExamGenerationJob).filter(available, ExamGenerationJob.attempts < MAX_ATTEMPTS).order_by(
        ExamGenerationJob.available_at, ExamGenerationJob.id).first()
    if not row:
        db.commit()
        return None
    identity, token = row.id, uuid.uuid4().hex
    changed = db.query(ExamGenerationJob).filter(ExamGenerationJob.id == identity, available,
        ExamGenerationJob.attempts < MAX_ATTEMPTS).update(
            {"status": "running", "lease_token": token, "lease_expires_at": now + timedelta(minutes=10),
             "attempts": ExamGenerationJob.attempts + 1}, synchronize_session=False)
    db.commit()
    if changed != 1:
        return None
    db.expire_all()
    row = db.get(ExamGenerationJob, identity)
    claim = (row.id, token, row.organization_id, row.attempts, opened(row.request_encrypted))
    db.commit()
    return claim


def record_failure(db, job_id, token, attempts, code, message, retry):
    db.rollback()
    now = datetime.utcnow()
    busy = code == "generation_busy"
    again = retry and (busy or attempts < MAX_ATTEMPTS)
    db.query(ExamGenerationJob).filter_by(id=job_id, status="running", lease_token=token).filter(
        ExamGenerationJob.lease_expires_at > now).update({
            "status": "queued" if again else "failed", "error_code": code, "error_message": message[:500],
            "attempts": attempts - 1 if busy else attempts,
            "available_at": now + timedelta(seconds=min(60, 5 * 3 ** (attempts - 1))),
            "completed_at": None if again else now, "lease_token": None, "lease_expires_at": None}, synchronize_session=False)
    db.commit()


async def process_one():
    with SessionLocal() as db:
        claimed = claim_one(db)
        if not claimed:
            return False
        identity, token, organization, attempts, payload = claimed
        try:
            async with asyncio.timeout(480):
                await generate_and_save(KnowledgeExamRequest.model_validate(payload),
                    SimpleNamespace(organization_id=organization), db, job=(identity, token))
        except HTTPException as exc:
            retry = exc.status_code in (429, 503, 504) or bool(exc.headers and exc.headers.get("Retry-After"))
            busy = exc.status_code == 409 and ("already has a generation" in str(exc.detail) or "publication is busy" in str(exc.detail))
            code = "generation_busy" if busy else "retryable_generation_error" if retry else "fresh_questions_unavailable" if exc.status_code == 409 else "generation_rejected"
            record_failure(db, identity, token, attempts, code, str(exc.detail), retry)
        except TimeoutError:
            record_failure(db, identity, token, attempts, "generation_timeout", "Generation timed out; no exam was released.", True)
        except asyncio.CancelledError:
            # A replacement worker recovers the lease. Never report a cancelled publication as completed.
            raise
        except Exception as exc:
            logger.error("Exam generation job interrupted (%s)", type(exc).__name__)
            record_failure(db, identity, token, attempts, "worker_error", "Generation was interrupted; no exam was released.", True)
        return True


async def worker():
    while True:
        try:
            if not await process_one():
                await asyncio.sleep(1)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.error("Exam queue unavailable (%s)", type(exc).__name__)
            await asyncio.sleep(3)
