from fastapi import APIRouter
from app.ai.suspicious_score import get_score

router = APIRouter(
    prefix="/proctor",
    tags=["AI Proctor"]
)

@router.get("/status")
def proctor_status():
    score = get_score()

    return {
        "suspicious_score": score,
        "terminate_exam": score >= 100
    }