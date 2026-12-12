"""Trusted platform integration: Qdrant coursework -> grounded, non-repeating exam drafts."""
import asyncio
from datetime import datetime, timedelta
import hashlib
import json
import re
import sys
import unicodedata
import uuid
from difflib import SequenceMatcher
from typing import Annotated

from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from pydantic import Field, StringConstraints, model_validator
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.models.data_models import (ExamGenerationLease, ExamGenerationJob, LearnerCourseProgress,
                             LearnerQuestionHistory, OrganizationQuestion, StoredCourseExam)
from app.services import question_registry
from app.core.evidence_storage import decrypt, encrypt
from app.api.exam_api import require_admin
from app.services.exam_generation import (CodingLanguage, CourseId, Difficulty, ExamRequest, ExamResponse, ExamType,
                                 InvalidGeneratedExam, StrictModel, generate_exam, settings as exam_settings)
from app.services.knowledge_config import settings
from app.services.knowledge_provider import check_collection, embed, embedding_signature, qdrant, retrieve
from app.services.pdf_extract import MAX_PDF_BYTES
from app.services.lesson_text import chunks as text_chunks
from app.core.request_limits import allowed
from app.core.settings import SERVICE_DIR
from app.services.vlm_provider import ProviderError

router = APIRouter(prefix="/knowledge", tags=["Course Knowledge"])


class StudiedCourse(StrictModel):
    course_id: CourseId
    title: Annotated[str, Field(min_length=1, max_length=200)]
    lesson_ids: Annotated[list[CourseId], Field(min_length=1, max_length=100)]

    @model_validator(mode="after")
    def unique_lessons(self):
        if len(set(self.lesson_ids)) != len(self.lesson_ids):
            raise ValueError("Studied lesson IDs must be unique")
        return self


class StudyProgress(StrictModel):
    # Full replacement, including an empty list to revoke all exam scope.
    courses: Annotated[list[StudiedCourse], Field(max_length=4)]

    @model_validator(mode="after")
    def unique_courses(self):
        if len({course.course_id for course in self.courses}) != len(self.courses):
            raise ValueError("Course IDs must be unique")
        return self


class KnowledgeExamRequest(StrictModel):
    candidate_id: CourseId
    course_ids: Annotated[list[CourseId], Field(min_length=1, max_length=4)]
    question_count: Annotated[int, Field(ge=1, le=20)] = 10
    difficulty: Difficulty = "hard"
    duration_minutes: Annotated[int, Field(ge=1, le=180)] = 30
    exam_type: ExamType = "objective"
    coding_language: CodingLanguage = "python"
    focus: Annotated[str, Field(max_length=600)] = ""

    @model_validator(mode="after")
    def coverage(self):
        if len(set(self.course_ids)) != len(self.course_ids) or self.question_count < len(self.course_ids):
            raise ValueError("Select distinct courses and at least one question per course")
        return self


class LessonText(StrictModel):
    course_id: CourseId
    lesson_id: CourseId
    title: Annotated[str, Field(min_length=1, max_length=200)]
    content: Annotated[str, StringConstraints(strip_whitespace=False, min_length=40, max_length=250000)]

    @model_validator(mode="after")
    def usable_text(self):
        if len(self.content.strip()) < 40 or "\x00" in self.content:
            raise ValueError("Provide at least 40 characters of plain lesson text without null bytes")
        try:
            self.content.encode("utf-8")
        except UnicodeError:
            raise ValueError("Lesson text must be valid UTF-8") from None
        return self


class LessonIndexed(StrictModel):
    document_id: str
    course_id: str
    lesson_id: str
    chunks_indexed: int


def sealed(value):
    return encrypt(json.dumps(value, ensure_ascii=False, allow_nan=False).encode()).decode()


def opened(value):
    return json.loads(decrypt(value.encode()))


def configured():
    config = settings()
    if not config.enabled or config.missing:
        raise HTTPException(503, "Enable course knowledge and configure Qdrant and the matching embedding provider in backend/.env")
    return config


def remote_error(exc):
    return HTTPException(503 if exc.retryable else 502, "Course knowledge unavailable: " + exc.code)


def lease(db, organization, candidate):
    """Database-wide lease serializes history publication across processes, without long transactions."""
    now, token = datetime.utcnow(), uuid.uuid4().hex
    filters = {"organization_id": organization, "candidate_id": candidate}
    changed = db.query(ExamGenerationLease).filter_by(**filters).filter(ExamGenerationLease.expires_at <= now).update(
        {"token": token, "expires_at": now + timedelta(minutes=10)}, synchronize_session=False)
    if not changed:
        try:
            db.add(ExamGenerationLease(**filters, token=token, expires_at=now + timedelta(minutes=10)))
            db.commit()
            return token
        except IntegrityError:
            db.rollback()
            raise HTTPException(409, "This learner already has a generation or progress update in progress; retry shortly",
                                headers={"Retry-After": "5"}) from None
    db.commit()
    return token


def release(db, organization, candidate, token):
    db.rollback()
    db.query(ExamGenerationLease).filter_by(organization_id=organization, candidate_id=candidate, token=token).update(
        {"token": None, "expires_at": datetime.utcnow()}, synchronize_session=False)
    db.commit()


def progress(db, organization, candidate):
    row = db.get(LearnerCourseProgress, (organization, candidate))
    return StudyProgress.model_validate(opened(row.scope_encrypted)) if row else StudyProgress(courses=[])


@router.get("/status")
def status(principal=Depends(require_admin)):
    config = settings()
    return {"enabled": config.enabled, "configured": not config.missing, "missing": config.missing,
            "provider": "qdrant", "collection": config.collection, "vector_name": config.vector_name,
            "embedding_model": config.embedding_model, "dimensions": config.dimensions,
            "pdf_upload_enabled": config.pdf_upload_enabled, "repeat_similarity_threshold": config.similarity_threshold,
            "text_ingestion_enabled": config.text_ingestion_enabled,
            "question_reuse_policy": config.reuse_policy, "question_collection": config.question_collection,
            "payload_keys": {"text": config.text_key, "title": config.title_key, "organization": config.organization_key,
                             "course": config.course_key, "lesson": config.lesson_key}}


@router.post("/connection-check")
async def connection_check(principal=Depends(require_admin)):
    config = configured()
    try:
        # Read-only collection check; does not create or modify an existing collection.
        result = await check_collection(config)
        if config.reuse_policy == "organization":
            await check_collection(question_registry.index_config(config))
        return result
    except ProviderError as exc:
        raise remote_error(exc) from None


@router.post("/question-index/initialize")
async def initialize_question_index(principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Provision the separate used-question index and repair this tenant's mirror."""
    config, organization = configured(), principal.organization_id
    token = question_registry.acquire(db, organization)
    try:
        result = await question_registry.initialize(config)
        db.query(OrganizationQuestion).filter_by(organization_id=organization).update(
            {"indexed_at": None}, synchronize_session=False)
        db.commit()
        await question_registry.sync(db, config, organization, token)
        return result
    except ProviderError as exc:
        raise remote_error(exc) from None
    finally:
        question_registry.release(db, organization, token)


@router.put("/learners/{candidate_id}/progress")
def save_progress(candidate_id: Annotated[str, Field(min_length=1, max_length=128)], request: StudyProgress,
                  principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Call only from your trusted LMS after verifying enrollment and studied lessons."""
    organization = principal.organization_id
    token = lease(db, organization, candidate_id)
    try:
        row = db.get(LearnerCourseProgress, (organization, candidate_id))
        if not row:
            row = LearnerCourseProgress(organization_id=organization, candidate_id=candidate_id)
            db.add(row)
        row.scope_encrypted, row.updated_at = sealed(request.model_dump()), datetime.utcnow()
        db.commit()
        return {"candidate_id": candidate_id, **request.model_dump()}
    finally:
        release(db, organization, candidate_id, token)


@router.get("/learners/{candidate_id}/progress")
def get_progress(candidate_id: Annotated[str, Field(min_length=1, max_length=128)],
                 principal=Depends(require_admin), db: Session = Depends(get_db)):
    organization = principal.organization_id
    count = db.query(LearnerQuestionHistory).filter_by(organization_id=organization, candidate_id=candidate_id).count()
    return {"candidate_id": candidate_id, **progress(db, organization, candidate_id).model_dump(), "reserved_questions": count}


def normalized(text):
    return " ".join(re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold()))


def fingerprint(text):
    return hashlib.sha256(normalized(text).encode()).hexdigest()


def repeats(text, vector, history, threshold):
    words = normalized(text)
    for previous in history:
        old = normalized(previous["text"])
        if old == words or SequenceMatcher(None, words, old, autojunk=False).ratio() >= 0.85:
            return True
        if sum(a * b for a, b in zip(vector, previous["vector"], strict=True)) >= threshold:
            return True
    return False


@router.post("/generate-exam", response_model=ExamResponse)
async def create_exam(request: KnowledgeExamRequest, principal=Depends(require_admin), db: Session = Depends(get_db)):
    return await generate_and_save(request, principal, db)


async def generate_and_save(request, principal, db, *, job=None):
    config, model = configured(), exam_settings()
    if not model.enabled or model.missing:
        raise HTTPException(503, "Configure and enable the private exam generation provider first")
    organization, candidate = principal.organization_id, request.candidate_id
    if job is None and not await asyncio.to_thread(allowed, "knowledge-generation:" + organization, 5):
        raise HTTPException(429, "Exam generation rate limit exceeded", headers={"Retry-After": "60"})
    token = lease(db, organization, candidate)
    try:
        scope = {course.course_id: course for course in progress(db, organization, candidate).courses}
        if any(course_id not in scope for course_id in request.course_ids):
            raise HTTPException(403, "Selected courses are outside this learner's stored studied scope")
        signature = embedding_signature(config)
        rows = db.query(LearnerQuestionHistory).filter_by(organization_id=organization, candidate_id=candidate).order_by(LearnerQuestionHistory.id).limit(5001).all()
        if len(rows) + request.question_count > 5000:
            raise HTTPException(409, "Learner question history requires archival support before another exam can be generated")
        if any(row.embedding_signature != signature for row in rows):
            raise HTTPException(409, "The embedding model changed; migrate existing question-history embeddings before generating exams")
        history = [opened(row.payload_encrypted) for row in rows]
        # End the database read transaction before remote work.
        db.commit()
        organization_history = []
        if config.reuse_policy == "organization":
            publication = question_registry.acquire(db, organization)
            try:
                await question_registry.sync(db, config, organization, publication)
                recent = db.query(OrganizationQuestion).filter_by(organization_id=organization).order_by(
                    OrganizationQuestion.id.desc()).limit(50).all()
                organization_history = [opened(row.payload_encrypted) for row in recent]
                db.commit()
            finally:
                question_registry.release(db, organization, publication)
        await check_collection(config)
        selected = [scope[course_id] for course_id in request.course_ids]
        queries = [f"{course.title}. {request.focus or 'Apply and reason about the key concepts taught in these lessons.'}" for course in selected]
        query_vectors = await embed(config, queries)
        courses, source_chunks = [], []
        for course, vector in zip(selected, query_vectors, strict=True):
            chunks = await retrieve(config, organization, course.course_id, course.lesson_ids, vector)
            chosen, size = [], 0
            for chunk in chunks:
                # Keep each course within the existing validated generation context budget.
                if size + len(chunk["text"]) + 2 <= 9900:
                    chosen.append(chunk)
                    size += len(chunk["text"]) + 2
            if not chosen:
                raise HTTPException(422, "No usable indexed material found for a selected course's studied lessons")
            source_chunks.extend(chosen)
            courses.append({"course_id": course.course_id, "title": course.title,
                            "content": "\n\n".join(chunk["text"] for chunk in chosen)})
        generation = ExamRequest.model_validate({**request.model_dump(exclude={"course_ids", "focus"}), "completed_courses": courses})
        blocked = [item["text"] for item in (history[-25:] + organization_history)[-50:]]
        # Two attempts only. Never fall back to repeated questions when material is exhausted.
        for attempt in range(2):
            try:
                result = await generate_exam(model, generation, excluded_questions=blocked, variation=uuid.uuid4().hex)
            except InvalidGeneratedExam:
                if attempt == 0:
                    continue
                raise HTTPException(502, "AI output failed source or question validation; no exam was saved") from None
            texts = [question.question for question in result.exam.questions]
            vectors = await embed(config, texts)
            accepted = []
            for text, vector in zip(texts, vectors, strict=True):
                if repeats(text, vector, history + organization_history + accepted, config.similarity_threshold):
                    break
                accepted.append({"text": text, "vector": vector})
            if len(accepted) == len(texts):
                if config.reuse_policy != "organization" or not await question_registry.matches(config, organization, vectors):
                    break
            blocked = (blocked + texts)[-50:]
        else:
            raise HTTPException(409, "Fresh questions could not be produced from the studied material. Add more approved course content or revise the exam scope")
        sources = []
        for answer in result.answer_key:
            matches = [chunk for chunk in source_chunks if chunk["course_id"] == answer.course_id and answer.source_quote in chunk["text"]]
            chunk = matches[0] if matches else None
            if not chunk:
                # A quote spanning artificial chunk boundaries has no valid source location.
                raise HTTPException(502, "A generated question could not be traced to an indexed source chunk")
            source = {"question_id": answer.question_id, **{key: value for key, value in chunk.items() if key != "text"}}
            if len({item.get("lesson_id") for item in matches}) > 1:
                source["ambiguous_lesson_source"] = True
            sources.append(source)
        publication = question_registry.acquire(db, organization)
        try:
            if config.reuse_policy == "organization":
                await question_registry.sync(db, config, organization, publication)
                hashes = [fingerprint(item["text"]) for item in accepted]
                duplicate = db.query(OrganizationQuestion.id).filter_by(organization_id=organization).filter(
                    OrganizationQuestion.fingerprint.in_(hashes)).first()
                db.commit()
                if duplicate or await question_registry.matches(config, organization, vectors):
                    raise HTTPException(409, "Another exam reserved a similar question; retry generation", headers={"Retry-After": "3"})
                # Acknowledged index write precedes SQL publication. Failure never releases an exam.
                await question_registry.write(config, organization,
                    [{**item, "fingerprint": fingerprint(item["text"])} for item in accepted])
            _publish_exam(db, config, organization, candidate, token, publication, result, sources, accepted, signature, job)
        finally:
            question_registry.release(db, organization, publication)
        return result
    except ProviderError as exc:
        raise remote_error(exc) from None
    except IntegrityError:
        db.rollback()
        raise HTTPException(409, "A question was already reserved; no exam was saved") from None
    finally:
        release(db, organization, candidate, token)


def _publish_exam(db, config, organization, candidate, token, publication, result, sources, accepted, signature, job):
    # Both leases and job completion are fenced in the publication transaction.
    question_registry.claim(db, organization, publication)
    claimed = db.query(ExamGenerationLease).filter_by(organization_id=organization, candidate_id=candidate, token=token).filter(
        ExamGenerationLease.expires_at > datetime.utcnow()).update({"expires_at": datetime.utcnow() + timedelta(minutes=1)}, synchronize_session=False)
    if claimed != 1:
        db.rollback()
        raise HTTPException(409, "Generation lease expired; no exam was saved")
    from app.services.curriculum import snapshot
    learning = snapshot(db, organization, {answer.course_id for answer in result.answer_key}, sources)
    db.add(StoredCourseExam(exam_id=result.exam.exam_id, organization_id=organization, candidate_id=candidate,
        payload_encrypted=sealed({"assignment": result.model_dump(), "sources": sources, "learning_snapshot": learning})))
    db.flush()
    for item in accepted:
        db.add(LearnerQuestionHistory(organization_id=organization, candidate_id=candidate, exam_id=result.exam.exam_id,
            fingerprint=fingerprint(item["text"]), embedding_signature=signature, payload_encrypted=sealed(item)))
        if not db.query(OrganizationQuestion.id).filter_by(organization_id=organization, fingerprint=fingerprint(item["text"])).first():
            db.add(OrganizationQuestion(organization_id=organization, fingerprint=fingerprint(item["text"]),
                embedding_signature=signature, payload_encrypted=sealed(item),
                indexed_at=datetime.utcnow() if config.reuse_policy == "organization" else None))
    if job:
        job_id, job_token = job
        changed = db.query(ExamGenerationJob).filter_by(id=job_id, organization_id=organization,
            status="running", lease_token=job_token).filter(ExamGenerationJob.lease_expires_at > datetime.utcnow()).update(
                {"status": "completed", "exam_id": result.exam.exam_id, "completed_at": datetime.utcnow(),
                 "lease_token": None, "lease_expires_at": None, "error_code": None, "error_message": None}, synchronize_session=False)
        if changed != 1:
            db.rollback()
            raise HTTPException(409, "Generation job lease expired; no exam was saved", headers={"Retry-After": "3"})
    db.commit()


@router.get("/exams/{exam_id}")
def saved_exam(exam_id: str, principal=Depends(require_admin), db: Session = Depends(get_db)):
    row = db.query(StoredCourseExam).filter_by(exam_id=exam_id, organization_id=principal.organization_id).first()
    if not row:
        raise HTTPException(404, "Exam not found")
    return {**opened(row.payload_encrypted), "created_at": row.created_at.isoformat() + "Z"}


@router.get("/exams")
def list_exams(candidate_id: str | None = None, limit: Annotated[int, Field(ge=1, le=50)] = 20,
               offset: Annotated[int, Field(ge=0)] = 0, principal=Depends(require_admin), db: Session = Depends(get_db)):
    query = db.query(StoredCourseExam).filter_by(organization_id=principal.organization_id)
    if candidate_id:
        query = query.filter_by(candidate_id=candidate_id)
    rows = query.order_by(StoredCourseExam.created_at.desc(), StoredCourseExam.exam_id.desc()).offset(offset).limit(limit + 1).all()
    items = []
    for row in rows[:limit]:
        exam = opened(row.payload_encrypted)["assignment"]["exam"]
        items.append({key: exam[key] for key in ("exam_id", "candidate_id", "title", "exam_type", "difficulty", "duration_minutes", "total_points")}
                     | {"question_count": len(exam["questions"]), "created_at": row.created_at.isoformat() + "Z"})
    return {"items": items, "has_more": len(rows) > limit, "offset": offset}


async def extract_pdf(data):
    process = await asyncio.create_subprocess_exec(sys.executable, "-m", "app.services.pdf_extract", cwd=str(SERVICE_DIR),
        stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.DEVNULL)
    try:
        output, _ = await asyncio.wait_for(process.communicate(data), timeout=15)
    except (TimeoutError, asyncio.CancelledError):
        process.kill()
        await process.wait()
        raise HTTPException(422, "PDF extraction exceeded its time limit; split the PDF by lesson") from None
    if process.returncode or len(output) > 2000000:
        raise HTTPException(422, "PDF extraction failed; use a smaller text PDF")
    result = json.loads(output)
    if "error" in result:
        raise HTTPException(422, result["error"])
    return result["chunks"]


@router.post("/pdf", status_code=201)
async def upload_pdf(course_id: Annotated[str, Form(min_length=1, max_length=128)],
                     lesson_id: Annotated[str, Form(min_length=1, max_length=128)],
                     title: Annotated[str, Form(min_length=1, max_length=200)],
                     file: UploadFile = File(...), principal=Depends(require_admin), db: Session = Depends(get_db)):
    config = configured()
    if not config.pdf_upload_enabled:
        raise HTTPException(403, "PDF ingestion is disabled. Enable COURSE_PDF_UPLOAD_ENABLED only for a collection this service may write to")
    if not all(value.strip() for value in (course_id, lesson_id, title)):
        raise HTTPException(422, "Course, lesson and title must not be blank")
    course_id, lesson_id, title = course_id.strip(), lesson_id.strip(), title.strip()
    if not await asyncio.to_thread(allowed, "knowledge-upload:" + principal.organization_id, 2):
        raise HTTPException(429, "PDF upload rate limit exceeded", headers={"Retry-After": "60"})
    data = await file.read(MAX_PDF_BYTES + 1)
    if len(data) > MAX_PDF_BYTES:
        raise HTTPException(413, "PDFs must be at most 2 MB")
    if not data.startswith(b"%PDF-"):
        raise HTTPException(422, "Select a valid PDF")
    chunks = await extract_pdf(data)
    indexed = await index_source(config, principal.organization_id, course_id, lesson_id, title,
        chunks, hashlib.sha256(data).hexdigest(), db)
    return {**indexed, "pages_with_text": len({chunk["page"] for chunk in chunks})}


@router.put("/lessons", response_model=LessonIndexed)
async def sync_lesson(request: LessonText, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Index plain text from a trusted learning platform, replacing this lesson's previous sources.

    Identical retries use stable point IDs. Publish the full current lesson and wait
    for success before requesting an exam. This does not mark any learner complete.
    """
    config = configured()
    if not config.text_ingestion_enabled:
        raise HTTPException(403, "Text ingestion is disabled. Enable COURSE_TEXT_INGESTION_ENABLED for a writable collection")
    if not await asyncio.to_thread(allowed, "knowledge-text:" + principal.organization_id, 20):
        raise HTTPException(429, "Lesson sync rate limit exceeded", headers={"Retry-After": "60"})
    try:
        text, chunks = text_chunks(request.content)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    return await index_source(config, principal.organization_id, request.course_id, request.lesson_id,
        request.title, chunks, hashlib.sha256(text.encode("utf-8")).hexdigest(), db, replace_lesson=True)


def source_lease_key(course_id, lesson_id):
    return "content:" + hashlib.sha256(json.dumps([course_id, lesson_id], ensure_ascii=False).encode()).hexdigest()


def renew_source_lease(db, organization, identity, token):
    current = datetime.utcnow()
    changed = db.query(ExamGenerationLease).filter_by(organization_id=organization, candidate_id=identity,
        token=token).filter(ExamGenerationLease.expires_at > current).update(
            {"expires_at": current + timedelta(minutes=10)}, synchronize_session=False)
    db.commit()
    if changed != 1:
        raise HTTPException(409, "Lesson sync lease expired; retry the current lesson", headers={"Retry-After": "5"})


def completed_write(result):
    if not isinstance(result, dict) or not isinstance(result.get("result"), dict) or result["result"].get("status") != "completed":
        raise ProviderError("qdrant_write_not_completed", True)


async def index_source(config, organization, course_id, lesson_id, title, chunks, document_id, db, *, replace_lesson=False):
    # Serialize both PDF and text writers for a lesson across service processes.
    identity = source_lease_key(course_id, lesson_id)
    try:
        token = lease(db, organization, identity)
    except HTTPException as exc:
        if exc.status_code == 409:
            raise HTTPException(409, "This lesson is already being indexed; retry shortly", headers={"Retry-After": "5"}) from None
        raise
    try:
        await check_collection(config)
        vectors = await embed(config, [chunk["text"] for chunk in chunks])
        # Prepare every embedding before writing; existing content survives embedding failures.
        points = []
        for index, (chunk, vector) in enumerate(zip(chunks, vectors, strict=True)):
            point_identity = json.dumps([organization, course_id, lesson_id, document_id, index], ensure_ascii=False)
            point_id = str(uuid.uuid5(uuid.NAMESPACE_URL, point_identity))
            points.append({"id": point_id, "vector": {config.vector_name: vector} if config.vector_name else vector,
                "payload": {config.organization_key: organization, config.course_key: course_id,
                    config.lesson_key: lesson_id, config.title_key: title, config.text_key: chunk["text"],
                    "document_id": document_id, "page": chunk["page"], "embedding_model": config.embedding_model}})
        for start in range(0, len(points), 24):
            renew_source_lease(db, organization, identity, token)
            completed_write(await qdrant(config, "PUT", "/points?wait=true&ordering=strong", {"points": points[start:start + 24]}))
        if replace_lesson:
            renew_source_lease(db, organization, identity, token)
            # Retire old revisions only after all new chunks are confirmed stored.
            # These three scope predicates are mandatory even when IDs are stable.
            scope = {"must": [
                {"key": config.organization_key, "match": {"value": organization}},
                {"key": config.course_key, "match": {"value": course_id}},
                {"key": config.lesson_key, "match": {"value": lesson_id}},
            ], "must_not": [{"has_id": [point["id"] for point in points]}]}
            completed_write(await qdrant(config, "POST", "/points/delete?wait=true&ordering=strong", {"filter": scope}))
        return {"document_id": document_id, "course_id": course_id, "lesson_id": lesson_id,
                "chunks_indexed": len(points)}
    except ProviderError as exc:
        raise remote_error(exc) from None
    finally:
        release(db, organization, identity, token)
