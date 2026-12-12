"""Trusted LMS hierarchy. Exam snapshots never depend on subsequent catalog edits."""
from datetime import datetime
from typing import Annotated
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, field_validator, model_validator
from sqlalchemy.orm import Session

from app.schemas.api_models import UTCModel
from app.core.database import get_db
from app.models.data_models import CourseCurriculum
from app.api.exam_api import require_admin
from app.services.exam_generation import CourseId, StrictModel

router = APIRouter(prefix="/knowledge/courses", tags=["Learning Performance"])
Title = Annotated[str, Field(min_length=1, max_length=200)]


class CurriculumLesson(StrictModel):
    lesson_id: CourseId
    title: Title
    learning_url: Annotated[str, Field(max_length=2048)] | None = None

    @field_validator("learning_url")
    @classmethod
    def secure_learning_url(cls, value):
        if value is not None:
            parsed = urlsplit(value)
            if (parsed.scheme != "https" or not parsed.hostname or parsed.username is not None
                    or parsed.password is not None or any(c.isspace() or ord(c) < 32 for c in value)
                    or "\\" in value):
                raise ValueError("Use an absolute HTTPS lesson URL without credentials or whitespace")
        return value


class CurriculumModule(StrictModel):
    module_id: CourseId
    title: Title
    lessons: Annotated[list[CurriculumLesson], Field(min_length=1, max_length=100)]


class Curriculum(StrictModel):
    course_title: Title
    modules: Annotated[list[CurriculumModule], Field(min_length=1, max_length=200)]
    review_below_percent: Annotated[int, Field(ge=1, le=100)] = 70
    minimum_questions: Annotated[int, Field(ge=1, le=20)] = 3

    @model_validator(mode="after")
    def unique_ids(self):
        module_ids = [module.module_id for module in self.modules]
        lessons = [lesson.lesson_id for module in self.modules for lesson in module.lessons]
        if len(set(module_ids)) != len(module_ids) or len(set(lessons)) != len(lessons):
            raise ValueError("Module IDs and lesson IDs must each be unique within the course")
        if len(lessons) > 2000:
            raise ValueError("A course catalog can contain at most 2000 lessons")
        return self


class CurriculumUpdate(Curriculum):
    expected_version: Annotated[int, Field(ge=0)] = Field(description="0 creates a catalog; updates require the last returned version. PUT replaces the whole catalog.")


class CurriculumState(UTCModel):
    course_id: str
    version: int
    updated_at: datetime
    curriculum: Curriculum


def catalog_state(row):
    from app.api.knowledge_api import opened
    return CurriculumState(course_id=row.course_id, version=row.version_id, updated_at=row.updated_at,
                           curriculum=Curriculum.model_validate(opened(row.payload_encrypted)))


@router.get("/{course_id}/curriculum", response_model=CurriculumState)
def get_curriculum(course_id: str, principal=Depends(require_admin), db: Session = Depends(get_db)):
    row = db.get(CourseCurriculum, (principal.organization_id, course_id))
    if row is None:
        raise HTTPException(404, "Course curriculum not found")
    return catalog_state(row)


@router.put("/{course_id}/curriculum", response_model=CurriculumState)
def put_curriculum(course_id: CourseId, payload: CurriculumUpdate, principal=Depends(require_admin), db: Session = Depends(get_db)):
    from app.api.knowledge_api import sealed
    row = db.get(CourseCurriculum, (principal.organization_id, course_id))
    if payload.expected_version != (row.version_id if row else 0):
        raise HTTPException(409, "Curriculum changed; reload its version before replacing it")
    if row is None:
        row = CourseCurriculum(organization_id=principal.organization_id, course_id=course_id)
        db.add(row)
    row.payload_encrypted = sealed(payload.model_dump(exclude={"expected_version"}))
    row.updated_at = datetime.utcnow()
    db.commit()
    return catalog_state(row)


def snapshot(db, organization, course_ids, sources):
    """Copy only trusted catalog data; never let the model invent a module assignment."""
    from app.api.knowledge_api import opened
    catalogs, lessons = [], {}
    rows = db.query(CourseCurriculum).filter_by(organization_id=organization).filter(CourseCurriculum.course_id.in_(course_ids)).all()
    for row in rows:
        catalog = Curriculum.model_validate(opened(row.payload_encrypted))
        catalogs.append({"course_id": row.course_id, "version": row.version_id, "curriculum": catalog.model_dump()})
        for module in catalog.modules:
            for lesson in module.lessons:
                lessons[row.course_id, lesson.lesson_id] = module.module_id
    mappings = []
    for source in sources:
        course_id, lesson_id = source["course_id"], source.get("lesson_id")
        module_id = lessons.get((course_id, lesson_id))
        ambiguous = source.get("ambiguous_lesson_source", False)
        mappings.append({"question_id": source["question_id"], "course_id": course_id,
            "lesson_id": None if ambiguous else lesson_id,
            "module_id": None if ambiguous else module_id,
            "mapping_status": "ambiguous_source" if ambiguous else "mapped" if module_id else "unmapped"})
    return {"courses": catalogs, "questions": mappings}
