"""Academic performance from saved answers and immutable lesson mappings; no hosted AI."""
from datetime import datetime
from typing import Annotated, Literal
import unicodedata

from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, model_validator
from sqlalchemy.orm import Session

from app.schemas.api_models import UTCModel
from app.core.database import get_db
from app.models.data_models import AttemptAcademicGrade, CourseExamAttempt, StoredCourseExam
from app.api.exam_api import require_admin
from app.services.exam_generation import CourseId, ExamResponse, StrictModel
from app.api.knowledge_api import opened, sealed

router = APIRouter(prefix="/exam-attempts", tags=["Learning Performance"])
Marks = Annotated[float, Field(ge=0, le=100, allow_inf_nan=False, multiple_of=0.01)]
EvidenceStatus = Literal["not_assessed", "pending_grading", "incomplete_attempt", "limited_evidence", "review_recommended", "on_track"]


class ReviewedQuestionGrade(StrictModel):
    question_id: CourseId
    earned_points: Marks
    feedback: Annotated[str, Field(max_length=1000)] | None = Field(default=None, description="Optional learner-visible feedback. Do not include private tests, reference solutions or answer keys.")


class GradeUpdate(StrictModel):
    expected_revision: Annotated[int, Field(ge=0)]
    grades: Annotated[list[ReviewedQuestionGrade], Field(max_length=20)] = Field(description="Full replacement of reviewed grades for answered theory/coding questions. Omitted answered questions return to pending grading; objective/gap grades are automatic.")

    @model_validator(mode="after")
    def distinct_questions(self):
        if len({grade.question_id for grade in self.grades}) != len(self.grades):
            raise ValueError("Supply each question grade once")
        return self


class QuestionPerformance(StrictModel):
    question_id: str
    question_type: str
    course_id: str
    module_id: str | None
    lesson_id: str | None
    mapping_status: Literal["mapped", "unmapped", "ambiguous_source"]
    possible_points: int
    earned_points: float | None
    grading_status: Literal["automatic", "reviewed", "pending"]
    outcome: Literal["correct", "partial", "incorrect", "unanswered", "pending"]
    feedback: str | None = None


class ScoreSummary(StrictModel):
    question_count: int
    answered_count: int
    graded_count: int
    earned_points: float
    possible_points: int
    graded_possible_points: int
    score_percent: float | None = Field(description="Null until all questions in this group are graded and the attempt was submitted or timed out. No proctoring-point deductions.")


class LessonPerformance(ScoreSummary):
    lesson_id: str
    title: str
    learning_url: str | None
    status: EvidenceStatus


class ModulePerformance(ScoreSummary):
    course_id: str
    course_title: str
    curriculum_version: int
    module_id: str
    title: str
    status: EvidenceStatus
    review_below_percent: int
    minimum_questions: int
    lessons: list[LessonPerformance]


class LearningRecommendation(StrictModel):
    course_id: str
    module_id: str
    module_title: str
    score_percent: float
    lessons: list[LessonPerformance]


class PerformanceReport(UTCModel):
    attempt_id: str
    exam_id: str
    candidate_id: str
    attempt_status: str
    ended_reason: str | None
    result_status: Literal["complete", "pending_grading", "not_completed"]
    grade_revision: int
    graded_at: datetime | None
    overall: ScoreSummary
    modules: list[ModulePerformance]
    unmapped: ScoreSummary
    questions: list[QuestionPerformance]
    recommendations: list[LearningRecommendation]


def records(db, attempt_id, organization):
    attempt = db.query(CourseExamAttempt).filter_by(id=attempt_id, organization_id=organization).first()
    if attempt is None:
        raise HTTPException(404, "Exam attempt not found")
    if attempt.status in {"ready", "active"}:
        raise HTTPException(409, "Performance is available after the attempt closes")
    stored = db.query(StoredCourseExam).filter_by(exam_id=attempt.exam_id, organization_id=organization).first()
    if stored is None:
        raise HTTPException(404, "Saved exam not found")
    return attempt, opened(stored.payload_encrypted)


def normalized(value):
    # Gap grading is exact after Unicode normalization, case folding and outer trim.
    # No fuzzy/semantic marking that might silently accept a different answer.
    return unicodedata.normalize("NFKC", value).strip().casefold()


def question_results(assignment, answers, learning, reviewed):
    keys = {key.question_id: key for key in assignment.answer_key}
    mappings = {item["question_id"]: item for item in learning.get("questions", [])}
    results = []
    for question in assignment.exam.questions:
        key, value = keys[question.question_id], answers.get(question.question_id)
        mapping = mappings.get(question.question_id, {})
        answered = value is not None and (not isinstance(value, str) or bool(value.strip()))
        feedback, method = None, "automatic"
        if not answered:
            earned = 0.0
        elif question.question_type == "objective":
            earned = float(question.points) if type(value) is int and value == key.correct_option_index else 0.0
        elif question.question_type == "fill_in_gap":
            earned = float(question.points) if isinstance(value, str) and normalized(value) in {normalized(item) for item in key.accepted_answers} else 0.0
        elif question.question_id in reviewed:
            grade = reviewed[question.question_id]
            earned, feedback, method = grade["earned_points"], grade.get("feedback"), "reviewed"
        else:
            earned, method = None, "pending"
        outcome = ("unanswered" if not answered else "pending" if earned is None else
                   "correct" if earned == question.points else "partial" if earned > 0 else "incorrect")
        results.append(QuestionPerformance(question_id=question.question_id, question_type=question.question_type,
            course_id=key.course_id, module_id=mapping.get("module_id"), lesson_id=mapping.get("lesson_id"),
            mapping_status=mapping.get("mapping_status", "unmapped"), possible_points=question.points,
            earned_points=earned, grading_status=method, outcome=outcome, feedback=feedback))
    return results


def summary(questions, completed):
    possible = sum(item.possible_points for item in questions)
    graded = [item for item in questions if item.earned_points is not None]
    earned = round(sum(item.earned_points for item in graded), 2)
    return ScoreSummary(question_count=len(questions), answered_count=sum(item.outcome != "unanswered" for item in questions),
        graded_count=len(graded), earned_points=earned, possible_points=possible,
        graded_possible_points=sum(item.possible_points for item in graded),
        score_percent=round(100 * earned / possible, 2) if completed and possible and len(graded) == len(questions) else None)


def evidence_status(score, completed, threshold, minimum):
    if not score.question_count:
        return "not_assessed"
    if not completed:
        return "incomplete_attempt"
    if score.graded_count < score.question_count:
        return "pending_grading"
    if score.question_count < minimum:
        return "limited_evidence"
    # Classify with the unrounded ratio: a display rounding must not cross a threshold.
    return "review_recommended" if score.earned_points * 100 < threshold * score.possible_points else "on_track"


def report(db, attempt, payload):
    assignment = ExamResponse.model_validate(payload["assignment"])
    learning = payload.get("learning_snapshot", {})
    row = db.get(AttemptAcademicGrade, attempt.id)
    reviewed = {grade["question_id"]: grade for grade in opened(row.payload_encrypted)} if row else {}
    questions = question_results(assignment, opened(attempt.answers_encrypted), learning, reviewed)
    completed = attempt.status in {"submitted", "timed_out"}
    overall = summary(questions, completed)
    modules, recommendations = [], []
    for course in learning.get("courses", []):
        catalog, course_id = course["curriculum"], course["course_id"]
        threshold, minimum = catalog["review_below_percent"], catalog["minimum_questions"]
        for module in catalog["modules"]:
            selected = [item for item in questions if item.mapping_status == "mapped"
                        and item.course_id == course_id and item.module_id == module["module_id"]]
            score = summary(selected, completed)
            lessons = []
            for lesson in module["lessons"]:
                lesson_score = summary([item for item in selected if item.lesson_id == lesson["lesson_id"]], completed)
                lessons.append(LessonPerformance(**lesson_score.model_dump(), **lesson,
                    status=evidence_status(lesson_score, completed, threshold, minimum)))
            status = evidence_status(score, completed, threshold, minimum)
            modules.append(ModulePerformance(**score.model_dump(), course_id=course_id, course_title=catalog["course_title"],
                curriculum_version=course["version"], module_id=module["module_id"], title=module["title"],
                status=status, review_below_percent=threshold, minimum_questions=minimum, lessons=lessons))
            if status == "review_recommended":
                revisit = [lesson for lesson in lessons if lesson.graded_count == lesson.question_count
                           and lesson.possible_points and lesson.earned_points < lesson.possible_points]
                recommendations.append(LearningRecommendation(course_id=course_id, module_id=module["module_id"],
                    module_title=module["title"], score_percent=score.score_percent, lessons=revisit))
    recommendations.sort(key=lambda item: (item.score_percent, item.course_id, item.module_id))
    return PerformanceReport(attempt_id=attempt.id, exam_id=attempt.exam_id, candidate_id=attempt.candidate_id,
        attempt_status=attempt.status, ended_reason=attempt.ended_reason,
        result_status="not_completed" if not completed else "pending_grading" if overall.graded_count < overall.question_count else "complete",
        grade_revision=row.version_id if row else 0, graded_at=row.updated_at if row else None,
        overall=overall, modules=modules, unmapped=summary([item for item in questions if item.mapping_status != "mapped"], completed),
        questions=questions, recommendations=recommendations)


@router.get("/{attempt_id}/performance", response_model=PerformanceReport)
def get_performance(attempt_id: str, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Server-to-server result. Your platform must authenticate the learner and check candidate ownership before forwarding this answer-key-free report. Legacy exams without a snapshot remain unmapped."""
    attempt, payload = records(db, attempt_id, principal.organization_id)
    return report(db, attempt, payload)


@router.put("/{attempt_id}/grades", response_model=PerformanceReport)
def put_grades(attempt_id: str, payload: GradeUpdate, principal=Depends(require_admin), db: Session = Depends(get_db)):
    """Replace reviewed marks for answered theory/coding questions; never execute submitted code. Platform graders own rubric application. Changes are versioned; no proctoring score is read or modified."""
    attempt, stored = records(db, attempt_id, principal.organization_id)
    assignment = ExamResponse.model_validate(stored["assignment"])
    answers = opened(attempt.answers_encrypted)
    questions = {question.question_id: question for question in assignment.exam.questions}
    for grade in payload.grades:
        question = questions.get(grade.question_id)
        answer = answers.get(grade.question_id)
        if (question is None or question.question_type not in {"theory", "coding_lab"}
                or not isinstance(answer, str) or not answer.strip()):
            raise HTTPException(422, "Reviewed grades require an answered theory or coding question from this exam")
        if grade.earned_points > question.points:
            raise HTTPException(422, "Earned points cannot exceed the question's possible points")
    row = db.get(AttemptAcademicGrade, attempt.id)
    if payload.expected_revision != (row.version_id if row else 0):
        raise HTTPException(409, "Grades changed; reload the performance report before replacing them")
    if row is None:
        row = AttemptAcademicGrade(attempt_id=attempt.id, organization_id=principal.organization_id)
        db.add(row)
    row.payload_encrypted = sealed([grade.model_dump() for grade in payload.grades])
    row.updated_at = datetime.utcnow()
    from app.api.session_api import _audit
    _audit(db, principal, "academic_grades_replaced", attempt.session_id, attempt_id=attempt.id,
           previous_revision=payload.expected_revision, reviewed_question_count=len(payload.grades))
    db.commit()
    return report(db, attempt, stored)
