"""Server-only exam generation; the platform owns course authorization and storage."""
import asyncio

from fastapi import APIRouter, Depends, Header, HTTPException

from app.core.access_control import authorize
from app.services.exam_generation import ExamRequest, ExamResponse, InvalidGeneratedExam, generate_exam, settings
from app.core.request_limits import allowed
from app.services.vlm_provider import ProviderError

router = APIRouter(prefix="/exams", tags=["AI Exam Generation"])


def require_admin(x_api_key: str | None = Header(None)):
    return authorize(None, x_api_key, None, admin=True)


@router.get("/generation-status")
def generation_status(principal=Depends(require_admin)):
    config = settings()
    return {"enabled": config.enabled, "configured": not config.missing,
            "provider": config.provider, "model": config.model, "missing": config.missing,
            "source": "completed_courses", "max_questions": 20, "max_courses": 20,
            "exam_types": ["objective", "theory", "coding_lab", "fill_in_gap"]}


@router.post("/validate-draft", response_model=ExamResponse)
def validate_draft(request: ExamResponse, principal=Depends(require_admin)):
    """Validate an edited local draft. No storage, provider call, or publication."""
    return request


@router.post("/generate", response_model=ExamResponse)
async def create_exam(request: ExamRequest, principal=Depends(require_admin)):
    config = settings()
    if not config.enabled or config.missing:
        raise HTTPException(503, "Enable EXAM_GENERATION_ENABLED and configure the private provider first")
    if not await asyncio.to_thread(allowed, "exam-generation:" + principal.organization_id, 5):
        raise HTTPException(429, "Exam generation rate limit exceeded", headers={"Retry-After": "60"})
    try:
        return await generate_exam(config, request)
    except InvalidGeneratedExam:
        raise HTTPException(502, "AI output did not pass exam validation; revise the course content or retry") from None
    except ProviderError as exc:
        raise HTTPException(503 if exc.retryable else 502, "Exam generation unavailable: " + exc.code) from None
