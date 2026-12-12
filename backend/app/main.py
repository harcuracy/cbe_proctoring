import asyncio
from contextlib import asynccontextmanager
import logging
import os
import uuid

from alembic import command
from alembic.config import Config
from alembic.migration import MigrationContext
from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST, CollectorRegistry, generate_latest, multiprocess
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError, OperationalError
from sqlalchemy.orm.exc import StaleDataError
from starlette.middleware.trustedhost import TrustedHostMiddleware
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response

from app.core.settings import SERVICE_DIR, origins, production, validate_settings
from app.core.live_connections import manager
from app.core.access_control import authorize
from app.core.database import engine
from app.services.cleanup_jobs import heartbeat_tick, retention_tick
from app.api import session_api, live_api, vlm_api, proposal_api, exam_api, demo_exam_api, knowledge_api, attempt_api, second_camera_api
from app.services.vlm_jobs import worker as vlm_worker
from app.services.generation_jobs import router as generation_job_router, worker as exam_worker, worker_count
from app.core.request_limits import RuntimeMiddleware, redis_client
from app.core.evidence_storage import evidence_root
from app.core.openapi_contract import install_openapi
from app.services.curriculum import router as curriculum_router
from app.api.performance_api import router as performance_router
from app.api.api_key_api import router as api_key_router
from app.api.tenant_api import router as tenant_router
from app.core.api_permissions import api_key_permission_context

try:
    from scalar_fastapi import Theme, get_scalar_api_reference
except ImportError:
    Theme = None
    get_scalar_api_reference = None

logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(name)s %(message)s")
logger = logging.getLogger(__name__)
SCHEMA_VERSION = "0015_tenants"


class ProbeTrustedHostMiddleware(TrustedHostMiddleware):
    """ALB probes use task IP hosts; only the two public probes bypass host checks."""
    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("method") in ("GET", "HEAD") and scope.get("path") in ("/health/live", "/health/ready"):
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)


async def periodically(function, interval):
    while True:
        await asyncio.sleep(interval)
        try:
            await asyncio.to_thread(function)
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Background maintenance failed")


def preload_models():
    from app.ml.face_analysis import warmup as warmup_face
    warmup_face()
    from app.ml.glasses_detection import enabled as glasses_enabled, warmup as warmup_glasses
    if glasses_enabled():
        warmup_glasses()
    if os.getenv("ENABLE_PHONE_DETECTION", "true").lower() == "true":
        from app.ml.object_detection import warmup as warmup_objects
        warmup_objects()


@asynccontextmanager
async def lifespan(app):
    validate_settings()
    if not production():
        await asyncio.to_thread(command.upgrade, Config(str(SERVICE_DIR / "alembic.ini")), "head")
    with engine.connect() as connection:
        if MigrationContext.configure(connection).get_current_revision() != SCHEMA_VERSION:
            raise RuntimeError("Database migrations are pending; run alembic upgrade head")
    await asyncio.to_thread(preload_models)
    root = evidence_root()
    root.mkdir(parents=True, exist_ok=True)
    if production() and any(root.glob("session_*/*.jpg")):
        raise RuntimeError("Legacy plaintext evidence must be migrated before production startup")
    if redis_client():
        await asyncio.to_thread(redis_client().ping)
    jobs = []
    manager.broker_ready = asyncio.Event()
    if os.getenv("REDIS_URL"):
        jobs.append(asyncio.create_task(manager.subscribe()))
    try:
        if jobs:
            await asyncio.wait_for(manager.broker_ready.wait(), timeout=10)
        jobs.extend([asyncio.create_task(manager.dispatch()), asyncio.create_task(periodically(heartbeat_tick, 10)), asyncio.create_task(periodically(retention_tick, 3600))])
        jobs.append(asyncio.create_task(vlm_worker()))
        jobs.extend(asyncio.create_task(exam_worker()) for _ in range(worker_count()))
        app.state.ready = True
        yield
    finally:
        app.state.ready = False
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)
        for ws in list(manager.connections):
            try:
                await ws.close(code=1001)
            except Exception:
                pass
        manager.connections.clear()


app = FastAPI(title="AI Exam Proctoring Service", version="3.3.0", lifespan=lifespan, dependencies=[Depends(api_key_permission_context)], docs_url=None, redoc_url=None, openapi_url=None if production() else "/openapi.json")
install_openapi(app)
app.add_middleware(RuntimeMiddleware)
app.add_middleware(ProbeTrustedHostMiddleware, allowed_hosts=[host.strip() for host in os.getenv("ALLOWED_HOSTS", "localhost,127.0.0.1,testserver").split(",")])
app.add_middleware(CORSMiddleware, allow_origins=origins(), allow_credentials=False, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"], allow_headers=["Content-Type", "X-API-Key", "X-Session-Token", "X-Frame-Challenge", "X-Camera-Token", "X-Camera-Challenge"], expose_headers=["Retry-After", "X-Request-ID"])
app.include_router(session_api.router)
app.include_router(second_camera_api.router)
app.include_router(live_api.router)
app.include_router(vlm_api.router)
app.include_router(proposal_api.router)
app.include_router(exam_api.router)
app.include_router(knowledge_api.router)
app.include_router(generation_job_router)
app.include_router(attempt_api.router)
app.include_router(curriculum_router)
app.include_router(performance_router)
app.include_router(api_key_router)
app.include_router(tenant_router)
app.include_router(demo_exam_api.router)


@app.get("/test-ui", include_in_schema=False)
def testing_ui_redirect():
    if production():
        raise HTTPException(404, "Not found")
    return RedirectResponse("/test-ui/")


@app.get("/scalar", include_in_schema=False)
def scalar_docs():
    if production() or get_scalar_api_reference is None or not app.openapi_url:
        raise HTTPException(404, "Not found")
    return get_scalar_api_reference(
        openapi_url=app.openapi_url,
        title="Floor9 — AI Exam Proctoring API",
        dark_mode=True,
        show_sidebar=True,
        default_open_all_tags=True,
        theme=Theme.BLUE_PLANET,
        telemetry=False,
        persist_auth=False,
    )


@app.get("/test-ui/{asset:path}", include_in_schema=False)
def testing_ui(asset: str):
    # Only these public developer assets are served. Never expose .env or evidence.
    if production() or asset not in {"", "index.html", "demo.html", "src/styles/main.css", "src/styles/demo.css", "src/main.js", "src/demo.js", "src/lib/api-client.mjs", "src/lib/api-key-manager.mjs", "src/lib/generation-jobs.mjs", "src/lib/detection-rules.mjs"}:
        raise HTTPException(404, "Not found")
    path = SERVICE_DIR.parent / "frontend" / (asset or "index.html")
    if not path.is_file():
        raise HTTPException(404, "Not found")
    return FileResponse(path, headers={
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",
        "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' blob:; media-src 'self' blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
    })


@app.exception_handler(StaleDataError)
async def stale_write(request: Request, exc):
    return JSONResponse({"detail": "Session changed concurrently; refresh state and retry the operation"}, 409)


@app.exception_handler(IntegrityError)
async def duplicate_write(request: Request, exc):
    return JSONResponse({"detail": "Conflicting record; refresh state before retrying"}, 409)


@app.exception_handler(OperationalError)
async def unavailable_database(request: Request, exc):
    logger.error("Database operation unavailable")
    return JSONResponse({"detail": "Database unavailable; retry shortly"}, 503, headers={"Retry-After": "2"})


@app.get("/")
@app.get("/health/live")
def root():
    return {"message": "AI Exam Proctoring API is Running", "mode": "headless", "version": "3.3.0"}


@app.get("/health/ready")
def ready():
    if not getattr(app.state, "ready", False):
        raise HTTPException(503, "Service is starting")
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
        if redis_client():
            redis_client().ping()
            if not manager.broker_ready or not manager.broker_ready.is_set():
                raise RuntimeError("Event subscription is reconnecting")
        path = evidence_root() / (".ready-" + uuid.uuid4().hex)
        with path.open("xb") as probe:
            probe.write(b"ready")
        path.unlink()
    except Exception as exc:
        raise HTTPException(503, "A required dependency is unavailable") from exc
    return {"ready": True}


@app.get("/metrics", include_in_schema=False)
def metrics(x_api_key: str | None = Header(None)):
    authorize(None, x_api_key, None, admin=True)
    if os.getenv("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)
        data = generate_latest(registry)
    else:
        data = generate_latest()
    return Response(data, media_type=CONTENT_TYPE_LATEST)


@app.get("/capabilities")
def capabilities():
    from app.services.vlm_config import settings as vlm_settings
    vlm = vlm_settings()
    from app.ml.glasses_detection import enabled as glasses_enabled, parameters as glasses_parameters
    glasses_threshold, glasses_minimum = glasses_parameters()
    vlm_info = {"enabled": vlm.enabled, "review_mode": "admin_requested", "automatic_reviews_enabled": False, "vlm_required": False, "orchestration": "langgraph", "visual_verification_required": True, "human_decision_required": True, "providers": ["gemini", "runpod", "openai"], "inputs": "exact visual proposal images with optional sampled context; no audio or continuous video", "limits": "VLM support can admit predefined visual review points, never determine cheating or terminate an exam; uncertain/failed checks remain unscored; identity requires human review"}
    return {"controlled_exam_delivery": {"entry": "/exam.html", "api": "/exam-attempts", "policy": "admin-configured voice/focus counts, sustained direction warnings, policy-point limits and monitoring deadlines can close or submit saved answers for review without grading", "voice": "local browser Silero VAD; no microphone audio uploaded; speaker identity not established", "browser_limits": "no OS lockdown or attestation; phone/tablet checks are heuristic"}, "vlm": vlm_info, "glasses_detection": {"enabled": glasses_enabled(), "local_inference": True, "model": "glasses-detector/anyglasses-shufflenet-v1.0.0", "score_threshold": glasses_threshold, "minimum_face_pixels": glasses_minimum, "scope": "selected foreground face", "smart_glasses_identification": False, "default_allowed": True, "requires_vlm": False}, "decision_mode": "human_review", "identity": "admin-reviewed enrollment plus experimental geometric/image similarity", "liveness_detection": False, "mouth_and_gaze": "single-frame observations stay neutral; opt-in sustained direction warnings can add separate admin-assigned exam policy points; concentration and intent are not established; mouth movement never scores", "exam_policy": "shared rooms and writing permitted by default; books configurable; no writing time limit", "person_roles": "not inferred from face position, size or appearance", "observations": "separate zero-point observation_ events sampled at most once per type per 30 seconds; frame responses include current observations", "upload_replay_protection": "single-use 30-second challenges; does not attest to physical camera origin", "browser_telemetry": "untrusted client reports; controlled attempts monitor local voice activity and focus/fullscreen; no OS lockdown, speaker attribution or reliable monitor/devtools detection", "evidence": "encrypted observation/review-signal JPEG snapshots and opt-in VLM frame sequences; not continuous video", "detection_validation": "requires representative field evaluation before real exam decisions"}
