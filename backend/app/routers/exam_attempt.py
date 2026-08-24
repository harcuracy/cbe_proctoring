from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.models import (
    Exam,
    ExamAttempt,
    Question,
    StudentAnswer
)
from app.schemas import (
    StartExamRequest,
    ExamAttemptResponse,
    SubmitExamRequest,
    ResultResponse
)
from app.auth import (
    get_current_student,
    get_current_admin
)

import app.ai.current_attempt as current_attempt

router = APIRouter(
    prefix="/attempts",
    tags=["Exam Attempts"]
)


@router.post(
    "/start",
    response_model=ExamAttemptResponse,
    status_code=status.HTTP_201_CREATED
)
def start_exam(
    request: StartExamRequest,
    db: Session = Depends(get_db),
    current_student=Depends(get_current_student)
):
    exam = db.query(Exam).filter(
        Exam.id == request.exam_id
    ).first()

    if not exam:
        raise HTTPException(
            status_code=404,
            detail="Exam not found"
        )

    attempt = ExamAttempt(
        student_id=current_student["id"],
        exam_id=request.exam_id
    )

    db.add(attempt)
    db.commit()
    db.refresh(attempt)
    current_attempt.current_attempt_id = attempt.id
    print("Current Attempt ID:", current_attempt.current_attempt_id)

    return attempt

@router.post("/submit")
def submit_exam(
    request: SubmitExamRequest,
    db: Session = Depends(get_db),
    current_student=Depends(get_current_student)
):
    attempt = db.query(ExamAttempt).filter(
        ExamAttempt.id == request.attempt_id,
        ExamAttempt.student_id == current_student["id"]
    ).first()

    if not attempt:
        raise HTTPException(
            status_code=404,
            detail="Exam attempt not found"
        )

    score = 0

    for answer in request.answers:

        question = db.query(Question).filter(
            Question.id == answer.question_id
        ).first()

        if not question:
            continue

        student_answer = StudentAnswer(
            attempt_id=attempt.id,
            question_id=answer.question_id,
            selected_answer=answer.selected_answer
        )

        db.add(student_answer)

        if answer.selected_answer.upper() == question.correct_answer.upper():
            score += 1

    attempt.score = score

    db.commit()
    current_attempt.current_attempt_id = None

    return {
        "message": "Exam submitted successfully",
        "score": score
    }

# -------------------------
# Student View Result
# -------------------------
@router.get(
    "/result/{attempt_id}",
    response_model=ResultResponse
)
def get_result(
    attempt_id: int,
    db: Session = Depends(get_db),
    current_student=Depends(get_current_student)
):
    attempt = db.query(ExamAttempt).filter(
        ExamAttempt.id == attempt_id,
        ExamAttempt.student_id == current_student["id"]
    ).first()

    if not attempt:
        raise HTTPException(
            status_code=404,
            detail="Result not found"
        )

    return attempt

@router.get("/review/{attempt_id}")
def review_exam(
    attempt_id: int,
    db: Session = Depends(get_db),
    current_student=Depends(get_current_student)
):
    attempt = db.query(ExamAttempt).filter(
        ExamAttempt.id == attempt_id,
        ExamAttempt.student_id == current_student["id"]
    ).first()

    if not attempt:
        raise HTTPException(
            status_code=404,
            detail="Attempt not found"
        )

    answers = (
        db.query(StudentAnswer, Question)
        .join(
            Question,
            StudentAnswer.question_id == Question.id
        )
        .filter(StudentAnswer.attempt_id == attempt_id)
        .all()
    )

    result = []

    for student_answer, question in answers:
        result.append({
            "question": question.question,
            "selected_answer": student_answer.selected_answer,
            "correct_answer": question.correct_answer,
            "is_correct": (
                student_answer.selected_answer.upper()
                == question.correct_answer.upper()
            )
        })

    return result

# -------------------------
# Admin View All Attempts
# -------------------------
@router.get(
    "/all",
    response_model=list[ResultResponse]
)
def get_all_attempts(
    db: Session = Depends(get_db),
    current_admin=Depends(get_current_admin)
):
    return db.query(ExamAttempt).all()