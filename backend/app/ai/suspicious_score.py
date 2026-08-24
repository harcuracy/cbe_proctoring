from datetime import datetime
import asyncio
from app.ai.websocket_manager import broadcast
from app.database.database import SessionLocal
from app.models.ai_event import AIEvent
from app.ai import status
from app.ai.status_db import update_status
import app.ai.current_attempt as current_attempt

suspicious_events = []
suspicious_score = 0


def log_event(event: str, points: int = 10):
    global suspicious_score

    print("=" * 50)
    print("log_event() called")
    print("Current Attempt:", current_attempt.current_attempt_id)
    print("Event:", event)
    print("=" * 50)

    suspicious_events.append({
        "time": datetime.now().strftime("%H:%M:%S"),
        "event": event,
        "points": points
    })

    suspicious_score += points

    update_status(
        face_count=status.face_count,
        eye_status=status.eye_status,
        head_status=status.head_status,
        phone_detected=status.phone_detected,
        suspicious_score=suspicious_score,
        latest_event=event
    )

    message = {
        "face_count": status.face_count,
        "eye_status": status.eye_status,
        "head_status": status.head_status,
        "phone_detected": status.phone_detected,
        "suspicious_score": suspicious_score,
        "latest_event": event,
        "points": points,
        "time": datetime.now().strftime("%H:%M:%S")
    }

    try:
        asyncio.create_task(broadcast(message))
    except RuntimeError:
        pass
    
    db = SessionLocal()

    try:
        if current_attempt.current_attempt_id is not None:
            print("Creating AIEvent...")
            ai_event = AIEvent(
                attempt_id=current_attempt.current_attempt_id,
                event=event,
                points=points
            )
            print("Adding to session...")

            db.add(ai_event)
            print("Committing...")
            db.commit()
            
            print("Refreshing...")
            db.refresh(ai_event)

            print("AIEvent saved successfully!")

    except Exception as e:
        db.rollback()
        print("Failed to save AI event:", e)

    finally:
        db.close()

def get_events():
    return suspicious_events


def get_score():
    return suspicious_score


def reset_score():
    global suspicious_score

    suspicious_events.clear()
    suspicious_score = 0