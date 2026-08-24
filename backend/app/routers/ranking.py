from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.auth import get_current_admin

from app.schemas.ranking import StudentRanking
from app.services.ranking_service import get_student_rankings

router = APIRouter(
    prefix="/ranking",
    tags=["Student Ranking"],
)


@router.get(
    "/",
    response_model=list[StudentRanking],
)
def ranking(
    db: Session = Depends(get_db),
    current_admin=Depends(get_current_admin),
):
    return get_student_rankings(db)