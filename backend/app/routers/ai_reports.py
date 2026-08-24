from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database.database import get_db
from app.models.ai_event import AIEvent
from app.auth import get_current_admin
from app.utils.risk_calculator import calculate_risk
from sqlalchemy import func
from app.models.user import User

router = APIRouter(
    prefix="/ai-reports",
    tags=["AI Reports"]
)


@router.get("/")
def get_ai_reports(
    db: Session = Depends(get_db),
    current_admin=Depends(get_current_admin)
):
    events = (
        db.query(AIEvent)
        .order_by(AIEvent.created_at.desc())
        .all()
    )

    return [
        {
            "id": event.id,
            "event": event.event,
            "points": event.points,
            "created_at": event.created_at,
            "risk": calculate_risk(event.points),
        }
        for event in events
    ]

@router.get("/summary")
def get_ai_report_summary(
    db: Session = Depends(get_db),
    current_admin=Depends(get_current_admin)
):
    events = (
        db.query(AIEvent)
        .order_by(AIEvent.created_at.desc())
        .all()
    )

    total_events = len(events)
    total_points = sum(event.points for event in events)

    latest_event = None
    latest_time = None

    if events:
        latest_event = events[0].event
        latest_time = events[0].created_at

    return {
        "total_events": total_events,
        "total_points": total_points,
        "latest_event": latest_event,
        "latest_time": latest_time,
    }

@router.get("/students")
def get_student_ai_summary(
    db: Session = Depends(get_db),
    current_admin=Depends(get_current_admin)
):
    results = (
        db.query(
            User.id,
            User.name,
            func.count(AIEvent.id).label("total_events"),
            func.coalesce(func.sum(AIEvent.points), 0).label("total_points"),
        )
        .outerjoin(AIEvent, AIEvent.user_id == User.id)
        .filter(User.role == "student")
        .group_by(User.id, User.name)
        .all()
    )

    return [
        {
            "student_id": row.id,
            "student_name": row.name,
            "total_events": row.total_events,
            "total_points": row.total_points,
        }
        for row in results
    ]