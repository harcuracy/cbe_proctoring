"""Describe the existing authorization and middleware contract in OpenAPI.

Runtime authorization remains in access_control/route handlers. Header discovery
finds the accepted credential types; the explicit admin-only set narrows handlers
that accept a candidate header solely to return an authorization error.
"""
from copy import deepcopy

from fastapi.openapi.utils import get_openapi

from app.request_limits import DEFAULT_FRAMES_PER_MINUTE, DEFAULT_REQUESTS_PER_MINUTE
from app.api_permissions import permission_for

SCHEMES = {
    "AdminApiKey": {"type": "apiKey", "in": "header", "name": "X-API-Key",
        "description": "Private organization API key: operator environment keys have unrestricted access; managed integration keys are created using POST /api-keys and require the operation's x-required-permission (or '*'). Keep on your platform server; never expose to candidates or use an OpenAI/Gemini credential here. No public signup/key issuance."},
    "CandidateSessionToken": {"type": "apiKey", "in": "header", "name": "X-Session-Token",
        "description": "Scoped secret returned by POST /exam-attempts (or standalone POST /sessions). Your server authenticates the learner, checks assignment ownership and delivers only that learner's token. Not a platform login token; never put in URLs."},
    "PairedCameraToken": {"type": "apiKey", "in": "header", "name": "X-Camera-Token",
        "description": "Camera-only secret returned after claiming an unexpired QR code. Cannot read exam questions, change rules or submit answers."},
}
HEADER_SCHEMES = {value["name"].lower(): name for name, value in SCHEMES.items()}
ADMIN_ONLY = {
    ("put", "/sessions/{session_id}/scoring-config"),
    ("post", "/sessions/{session_id}/end"),
    ("post", "/sessions/{session_id}/enroll-face"),
    ("post", "/sessions/{session_id}/reset-identity"),
    ("post", "/sessions/{session_id}/rotate-token"),
    ("patch", "/sessions/{session_id}/events/{event_id}"),
    ("post", "/sessions/{session_id}/manual-offense"),
    ("post", "/sessions/{session_id}/review"),
    ("get", "/sessions/{session_id}/audit"),
    ("delete", "/sessions/{session_id}"),
}
EXEMPT = {"/", "/health/live", "/health/ready"}
ERRORS = {
    "400": ("Empty, malformed or undecodable uploaded image. A proxy/host rejection can instead return plain text.", "Unable to decode camera frame"),
    "401": ("Missing, invalid, expired or revoked credential (or invalid/expired QR claim code).", "Authentication required"),
    "403": ("Valid managed key lacks the required permission, candidate lacks admin access, delegation exceeds the caller's grant, feature is disabled, or requested courses are outside authorized scope.", "Credential does not permit this operation"),
    "404": ("Resource absent, outside the organization/session scope, deleted, or development route disabled. Cross-organization resources are hidden with 404.", "Resource not found"),
    "409": ("Stale version, conflicting write, invalid/reused challenge, expired pairing or an attempt/session state that does not allow this action. Refresh before retrying.", "Conflicting record; refresh state before retrying"),
    "413": ("Upload/request body exceeds configured size limits. Reduce size before retrying.", "Request body is too large"),
    "415": ("Unsupported uploaded media type.", "Unsupported image type"),
    "429": ("Request/frame/feature limit or generation queue capacity reached. Respect Retry-After when supplied; otherwise back off. Limits are shared across replicas with Redis.", "Request rate limit exceeded"),
    "502": ("Provider output or upstream operation failed validation; no successful generation is implied.", "AI output did not pass exam validation"),
    "503": ("Startup, database/Redis/storage/provider failure or unavailable inference capacity. Retry only when appropriate, honoring Retry-After when present.", "A required dependency is unavailable"),
}
DESCRIPTION = """Headless exam generation, controlled attempts and reviewed proctoring.

**Authentication:** the operator provisions an organization bootstrap AdminApiKey; authorized key managers create separate integration keys through POST /api-keys, with named permissions, optional expiry, rotation and revocation. Managed keys require the operation's x-required-permission or '*'; operator environment keys remain unrestricted. There is no platform-user login or public API-key issuance. Your server authenticates users and authorizes candidate assignments. It calls **POST /exam-attempts**, saves the returned IDs and securely delivers the CandidateSessionToken only to the assigned learner. Select one appropriate credential per request in Authorize; do not send all credentials together.

**Candidate flow:** create an attempt from a saved exam; perform camera/optional QR preflight; start; maintain heartbeats and fresh frame challenges/uploads; autosave answers; submit or handle server closure. Primary images may go directly from the browser with the candidate token. Different frontend origins require operator CORS configuration and an appropriate frontend connect-src policy. The admin key must never reach the candidate browser.

**Private answers:** generation/saved-assignment responses are server/admin data and include marking guides. Learner pages use candidate attempt responses, which exclude answer keys. Never forward a complete private generation response to a learner.

**Learning results:** sync course/module/lesson metadata before generating knowledge-based exams. GET /exam-attempts/{attempt_id}/performance returns weighted academic marks and module/lesson recommendations after closure. Objective and fill-in-gap marks are automatic; answered theory/coding questions await platform-reviewed grades through PUT /exam-attempts/{attempt_id}/grades. These are private platform-server routes: authenticate the learner and check assignment ownership before forwarding the safe report. Proctoring points do not reduce academic marks. Legacy exams without frozen module mappings remain unmapped.

**Updates:** no outbound webhooks. Poll generation-job status with backoff; session WebSockets provide monitoring updates, with HTTP state authoritative. Scheduled synchronization does not replace the live candidate heartbeat/frame loops. Performance reports are computed from saved answers and reviewed marks when requested; poll only while grading remains pending.

**Data handling:** privacy_notice_version and lawful_basis_reference identify your actual approved documents; the API does not establish consent or legal approval. Camera-derived signals can produce proctoring points and configured attempt closure; academic marks are unchanged. Do not promise that camera data is never scored. Retention, optional identity enrollment, under-18 handling, employer access and optional hosted-AI disclosure require an agreed product/operating policy before live use.

Limits below are implementation defaults, not a capacity guarantee or a declaration of this deployment's configured quota. Normal application errors use a detail string; 422 validation errors can use a detail array. Infrastructure/proxy errors may instead be HTML/text.
"""


def rate_limits(method, path):
    limits = [] if path in EXEMPT else [{"scope": "observed_client_ip", "window_seconds": 60,
        "default_limit": DEFAULT_REQUESTS_PER_MINUTE, "configuration": "REQUESTS_PER_MINUTE"}]
    if path.endswith("/analyze-frame"):
        limits.append({"scope": "credential", "window_seconds": 60, "default_limit": DEFAULT_FRAMES_PER_MINUTE,
                       "configuration": "FRAMES_PER_MINUTE"})
    fixed = {
        ("post", "/exam-attempts/{attempt_id}/signals"): ("attempt", 60),
        ("post", "/exam-attempts/{attempt_id}/second-camera/pair"): ("attempt", 5),
        ("post", "/second-cameras/{pair_id}/claim"): ("pair", 10),
        ("post", "/second-cameras/{pair_id}/challenge"): ("pair", 30),
        ("post", "/second-cameras/{pair_id}/frame"): ("pair", 20),
        ("post", "/second-cameras/{pair_id}/offer"): ("pair", 10),
        ("post", "/exam-attempts/{attempt_id}/second-camera/answer"): ("pair", 10),
        ("post", "/exams/generate"): ("organization:stateless_generation", 5),
        ("post", "/knowledge/generate-exam"): ("organization:knowledge_generation", 5),
        ("post", "/knowledge/pdf"): ("organization", 2),
        ("put", "/knowledge/lessons"): ("organization", 20),
        ("post", "/demo-exams"): ("client_ip:development_only", 10),
    }
    if (method, path) in fixed:
        scope, limit = fixed[(method, path)]
        limits.append({"scope": scope, "window_seconds": 60, "limit": limit})
    return limits


def build_openapi(app):
    schema = get_openapi(title=app.title, version=app.version, description=DESCRIPTION, routes=app.routes, openapi_version=app.openapi_version)
    schema["components"]["securitySchemes"] = deepcopy(SCHEMES)
    schema["components"]["schemas"]["ApiError"] = {"type": "object", "required": ["detail"],
        "properties": {"detail": {"type": "string", "description": "Human-readable reason; use HTTP status and returned state for control flow."}}}
    schema["externalDocs"] = {"description": "Frontend integration handoff (also included in the offline handoff ZIP)",
        "url": "https://github.com/harcuracy/cbe_proctoring/blob/main/docs/api/FRONTEND_HANDOFF.md"}
    for path, methods in schema["paths"].items():
        for method, operation in methods.items():
            if method not in {"get", "post", "put", "patch", "delete"}:
                continue
            parameters = operation.get("parameters", [])
            schemes = [HEADER_SCHEMES[p["name"].lower()] for p in parameters
                       if p.get("in") == "header" and p["name"].lower() in HEADER_SCHEMES]
            if (method, path) in ADMIN_ONLY:
                schemes = ["AdminApiKey"]
            operation["security"] = [{name: []} for name in schemes]
            operation["x-access"] = " or ".join(schemes) or "Public"
            if "AdminApiKey" in schemes:
                required = permission_for(method, path)
                if required is None:
                    raise RuntimeError(f"Missing API-key permission for {method.upper()} {path}")
                operation["x-required-permission"] = required
            # Swagger Authorize supplies these headers; keep challenge headers as parameters.
            operation["parameters"] = [p for p in parameters if not (p.get("in") == "header" and p["name"].lower() in HEADER_SCHEMES)]
            for parameter in operation["parameters"]:
                if parameter.get("in") == "header" and parameter["name"].lower() in {"x-frame-challenge", "x-camera-challenge"}:
                    parameter["required"] = True
                    parameter["description"] = "Required single-use challenge. Request it before capturing this fresh image; expired/reused/missing challenges return 409."
            notes = ["Access: " + operation["x-access"] + ". Send only one appropriate credential."] if schemes else []
            if "AdminApiKey" in schemes:
                notes.append("Managed API key requires permission: " + operation["x-required-permission"] + ". Operator environment keys remain unrestricted. This does not change candidate/camera-token access.")
            if path == "/second-cameras/{pair_id}/claim":
                operation["x-access"] = "QR claim code in request body"
                notes.append("No header credential. Requires the unexpired QR code and stable random claim_id in the request body. The QR code is a secret, not a public invitation.")
            limits = rate_limits(method, path)
            operation["x-rate-limits"] = limits
            if limits:
                notes.append("Rate limits (60-second fixed windows; configurable entries show defaults): " + "; ".join(
                    f"{row.get('limit', row.get('default_limit'))} per {row['scope']}" for row in limits) + ". Observed IP can aggregate users behind proxies; confirm deployment settings with the operator.")
            codes = {"413", "503"}
            if limits:
                codes.add("429")
            if schemes or path.endswith("/claim"):
                codes.add("401")
            if "AdminApiKey" in schemes:
                codes.add("403")
            if "{" in path or path.startswith("/demo-exams"):
                codes.update(("404", "409"))
            if method in {"post", "put", "patch", "delete"} and schemes:
                codes.add("409")
            if "multipart/form-data" in operation.get("requestBody", {}).get("content", {}):
                codes.update(("400", "415"))
            if path in {"/exams/generate", "/knowledge/generate-exam", "/knowledge/pdf", "/knowledge/lessons",
                        "/knowledge/question-index/initialize"}:
                codes.add("502")
            responses = operation.setdefault("responses", {})
            if "422" in responses:
                responses["422"] = {"description": "Invalid request or rule value. detail is either a validation-error array or a human-readable string.",
                    "content": {"application/json": {"schema": {"anyOf": [
                        {"$ref": "#/components/schemas/HTTPValidationError"}, {"$ref": "#/components/schemas/ApiError"}]},
                        "examples": {"validation": {"value": {"detail": [{"loc": ["body", "candidate_name"], "msg": "Field required", "type": "missing"}]}},
                                     "rule": {"value": {"detail": "Request does not satisfy the exam rules"}}}}}}
            if method == "post" and path == "/exam-attempts":
                responses["201"]["content"]["application/json"]["example"] = {
                    "attempt_id": "00000000000000000000000000000000", "session_id": 123,
                    "session_token": "EXAMPLE_ONLY_NOT_A_VALID_SESSION_TOKEN", "candidate_id": "example-learner",
                    "candidate_url": "/exam.html", "setup_deadline": "2030-01-01T12:15:00Z"}
            if method == "get" and (path.endswith("/snapshot") or path == "/exam-attempts/{attempt_id}/second-camera/frame"
                                    or path == "/sessions/{session_id}/vlm-reviews/{review_id}/frames/{frame_index}"):
                responses["200"] = {"description": "Authorized evidence image; fetch with the appropriate credential and display a blob URL.",
                    "content": {"image/jpeg": {"schema": {"type": "string", "format": "binary"}}}}
            for code in sorted(codes):
                description, example = ERRORS[code]
                responses.setdefault(code, {"description": description, "content": {"application/json": {
                    "schema": {"$ref": "#/components/schemas/ApiError"}, "example": {"detail": example}}}})
                if code in {"429", "503", "409"}:
                    responses[code].setdefault("headers", {})["Retry-After"] = {"description": "Optional delay in seconds. When absent, use bounded backoff and inspect state before retrying writes.", "schema": {"type": "string", "pattern": "^[0-9]+$"}}
            for response in responses.values():
                response.setdefault("headers", {})["X-Request-ID"] = {"description": "Request identifier on normal application responses; include in support reports without credentials.", "schema": {"type": "string"}}
            if path in {"/exams/generate", "/exams/validate-draft", "/knowledge/generate-exam", "/knowledge/exams/{exam_id}"}:
                notes.append("PRIVATE MARKING DATA: response can contain answer_key, expected answers, rubrics or source excerpts. Keep server-side or in an authorized admin interface; never forward the whole response to a candidate browser.")
            operation["description"] = "\n\n".join(filter(None, [operation.get("description"), *notes]))
    return schema


def install_openapi(app):
    def contract():
        if app.openapi_schema is None:
            app.openapi_schema = build_openapi(app)
        return app.openapi_schema
    app.openapi = contract
