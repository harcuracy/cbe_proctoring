import asyncio
from contextlib import asynccontextmanager
from datetime import datetime
import os

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy import text

from app.ai.websocket_manager import manager
from app.database.database import Base, SessionLocal, engine
from app.models import ProctorEvent, ProctorScoringConfig, ProctorSession  # noqa: F401
from app.routers import proctor, websocket
from app.routers.proctor import _to_status_response, check_session_heartbeat_gap

load_dotenv()

HEARTBEAT_CHECK_INTERVAL_SECONDS = 10


async def _heartbeat_watchdog() -> None:
    """Periodically scan active sessions for stalled camera frame heartbeats."""
    while True:
        await asyncio.sleep(HEARTBEAT_CHECK_INTERVAL_SECONDS)
        db = SessionLocal()
        try:
            now = datetime.utcnow()
            active_sessions = (
                db.query(ProctorSession).filter(ProctorSession.status == "active").all()
            )
            affected: list[ProctorSession] = []
            for session in active_sessions:
                if check_session_heartbeat_gap(db, session, now):
                    affected.append(session)
            if affected:
                db.commit()
                for session in affected:
                    db.refresh(session)
                    await manager.broadcast(
                        _to_status_response(session).model_dump(mode="json"),
                        session_id=session.id,
                    )
        except asyncio.CancelledError:
            raise
        except Exception:
            db.rollback()
        finally:
            db.close()


def _ensure_proctor_session_columns() -> None:
    """Add newly introduced proctor_sessions columns to existing SQLite databases."""
    if engine.dialect.name != "sqlite":
        return
    migrations = {
        "candidate_name": "VARCHAR(128)",
        "mouth_status": "VARCHAR(64) NOT NULL DEFAULT 'Normal'",
        "concentration_status": "VARCHAR(64) NOT NULL DEFAULT 'Concentrating'",
        "custom_scoring_json": "TEXT",
    }
    with engine.begin() as conn:
        existing = {
            row[1]
            for row in conn.execute(text("PRAGMA table_info(proctor_sessions)")).fetchall()
        }
        if not existing:
            return
        for col_name, col_def in migrations.items():
            if col_name not in existing:
                conn.execute(
                    text(f"ALTER TABLE proctor_sessions ADD COLUMN {col_name} {col_def}")
                )


@asynccontextmanager
async def lifespan(app: FastAPI):
    """Initialize database tables and manage background heartbeat monitoring."""
    Base.metadata.create_all(bind=engine)
    _ensure_proctor_session_columns()
    watchdog_task = asyncio.create_task(_heartbeat_watchdog())
    try:
        yield
    finally:
        watchdog_task.cancel()
        try:
            await watchdog_task
        except asyncio.CancelledError:
            pass


cors_origins = os.getenv("CORS_ORIGINS", "http://localhost:5173")
allowed_origins = [
    origin.strip() for origin in cors_origins.split(",") if origin.strip()
]

app = FastAPI(
    title="AI Exam Proctoring Service",
    description="Headless computer-vision and telemetry proctoring API.",
    version="2.0.0",
    lifespan=lifespan,
)

# Allow external exam platforms or browser clients from configured origins.
app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(proctor.router)
app.include_router(websocket.router)


@app.get("/")
def root():
    """Health check endpoint confirming the headless proctoring service is online."""
    return {"message": "AI Exam Proctoring API is Running", "mode": "headless"}
