"""One explicit permission registry shared by HTTP enforcement and OpenAPI.

Legacy operator keys remain unrestricted. Managed keys fail closed on any route
without a registered permission, including new routes added in future revisions.
"""
from contextvars import ContextVar
from starlette.requests import HTTPConnection

current_permission = ContextVar("integration_key_permission", default=None)

PERMISSIONS = {
    "keys:manage": "Create, list, rotate and revoke keys within your own permission/lifetime limits.",
    "exams:generate": "Generate/validate questions and create or inspect generation jobs (which can incur provider usage).",
    "exams:read": "Read private saved exams, answer keys, rubrics and source material.",
    "attempts:issue": "Issue saved exams and receive candidate session credentials.",
    "attempts:read": "Read attempt state, saved candidate answers and phone-pairing state.",
    "results:read": "Read academic performance reports without marking keys.",
    "grades:write": "Replace reviewed academic grades and read the resulting report.",
    "curriculum:read": "Read course/module/lesson metadata.",
    "curriculum:write": "Replace course/module/lesson metadata.",
    "knowledge:read": "Read course-knowledge status and verified learner scope.",
    "knowledge:write": "Index lesson/PDF content, update learner scope and initialize knowledge indexes.",
    "policy:read": "Read organization and session monitoring/scoring rules.",
    "policy:write": "Change organization defaults and session monitoring/scoring rules.",
    "sessions:read": "Read proctoring sessions/events/audits and monitoring WebSocket feeds.",
    "sessions:write": "Create/end sessions, rotate candidate credentials and send monitoring data.",
    "sessions:delete": "Delete a proctoring session and its linked evidence.",
    "identity:write": "Enroll or reset experimental face identity data.",
    "evidence:read": "Read camera/evidence images and private visual-review records.",
    "reviews:write": "Request hosted visual reviews and accept/reject proctoring observations.",
    "operations:read": "Read operator status and operational metrics.",
    "tenants:manage": "Create, list, suspend, reactivate and issue bootstrap admin keys for isolated child tenants.",
}
TENANT_PERMISSIONS = tuple(sorted(name for name in PERMISSIONS if name != "tenants:manage"))

ROUTES = {}


def register(permission, *operations):
    for operation in operations:
        method, path = operation.split(" ", 1)
        assert (method, path) not in ROUTES
        ROUTES[method, path] = permission


register("keys:manage", "GET /api-keys", "POST /api-keys", "GET /api-keys/permissions",
         "POST /api-keys/{key_id}/rotate", "POST /api-keys/{key_id}/revoke")
register("exams:generate", "GET /exams/generation-status", "POST /exams/generate", "POST /exams/validate-draft",
         "POST /knowledge/generate-exam", "POST /knowledge/generation-jobs", "GET /knowledge/generation-jobs",
         "POST /knowledge/generation-jobs/batch", "GET /knowledge/generation-jobs/{job_id}")
register("exams:read", "GET /knowledge/exams", "GET /knowledge/exams/{exam_id}")
register("attempts:issue", "POST /exam-attempts")
register("attempts:read", "GET /exam-attempts/{attempt_id}", "GET /exam-attempts/{attempt_id}/second-camera")
register("results:read", "GET /exam-attempts/{attempt_id}/performance")
register("grades:write", "PUT /exam-attempts/{attempt_id}/grades")
register("curriculum:read", "GET /knowledge/courses/{course_id}/curriculum")
register("curriculum:write", "PUT /knowledge/courses/{course_id}/curriculum")
register("knowledge:read", "GET /knowledge/status", "GET /knowledge/learners/{candidate_id}/progress")
register("knowledge:write", "POST /knowledge/connection-check", "POST /knowledge/question-index/initialize",
         "PUT /knowledge/learners/{candidate_id}/progress", "POST /knowledge/pdf", "PUT /knowledge/lessons")
register("policy:read", "GET /sessions/scoring-config", "GET /sessions/{session_id}/scoring-config", "GET /exam-attempts/default-policy")
register("policy:write", "PUT /sessions/scoring-config", "PUT /sessions/{session_id}/scoring-config", "PUT /exam-attempts/default-policy")
register("sessions:read", "GET /sessions", "GET /sessions/{session_id}", "GET /sessions/{session_id}/events", "GET /sessions/{session_id}/audit")
register("sessions:write", "POST /sessions", "POST /sessions/check-heartbeats", "POST /sessions/{session_id}/end",
         "POST /sessions/{session_id}/rotate-token", "POST /sessions/{session_id}/frame-challenge",
         "POST /sessions/{session_id}/analyze-frame", "POST /sessions/{session_id}/analyze-audio",
         "POST /sessions/{session_id}/violation")
register("sessions:delete", "DELETE /sessions/{session_id}")
register("identity:write", "POST /sessions/{session_id}/enroll-face", "POST /sessions/{session_id}/reset-identity")
register("evidence:read", "GET /exam-attempts/{attempt_id}/second-camera/frame",
         "GET /sessions/{session_id}/events/{event_id}/snapshot",
         "GET /sessions/{session_id}/events/{event_id}/audio",
         "GET /sessions/{session_id}/vlm-reviews",
         "GET /sessions/{session_id}/vlm-reviews/{review_id}", "GET /sessions/{session_id}/vlm-reviews/{review_id}/frames/{frame_index}",
         "GET /sessions/{session_id}/visual-proposals", "GET /sessions/{session_id}/visual-proposals/{proposal_id}/snapshot")
register("reviews:write", "POST /sessions/{session_id}/vlm-reviews", "POST /sessions/{session_id}/visual-proposals/{proposal_id}/review",
         "PATCH /sessions/{session_id}/events/{event_id}", "POST /sessions/{session_id}/manual-offense", "POST /sessions/{session_id}/review")
register("operations:read", "GET /metrics", "GET /vlm/status")
register("tenants:manage", "GET /tenants", "POST /tenants", "GET /tenants/{tenant_id}",
         "POST /tenants/{tenant_id}/keys", "POST /tenants/{tenant_id}/suspend", "POST /tenants/{tenant_id}/activate")


def permission_for(method, path):
    return ROUTES.get((method.upper(), path))


async def api_key_permission_context(connection: HTTPConnection):
    """An app dependency runs before route dependencies, including lazy routers.

    It must be async: sync dependencies run in separate worker-thread contexts.
    HTTP and WebSocket dependency graphs both accept HTTPConnection; WebSockets
    also specify their required permission explicitly when reauthenticating.
    """
    route = connection.scope.get("route")
    required = permission_for(connection.scope.get("method", ""), getattr(route, "path", ""))
    token = current_permission.set(required)
    try:
        yield
    finally:
        current_permission.reset(token)
