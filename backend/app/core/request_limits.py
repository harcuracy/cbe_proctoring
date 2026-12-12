"""Bounded requests, shared rate limits, and operational metrics."""
import asyncio
import hashlib
import logging
import os
import threading
import time
import uuid

from prometheus_client import Counter, Histogram
from redis import Redis
from redis.exceptions import RedisError
from starlette.responses import JSONResponse

from app.core.config import RUNTIME_CONFIG
from app.core.settings import integer, production

REQUESTS = Counter("proctor_http_requests_total", "HTTP requests", ["method", "route", "status"])
LATENCY = Histogram("proctor_http_request_seconds", "HTTP request latency", ["method", "route"])
_redis = None
_buckets = {}
_lock = threading.Lock()
DEFAULT_REQUESTS_PER_MINUTE = RUNTIME_CONFIG.default_requests_per_minute
DEFAULT_FRAMES_PER_MINUTE = RUNTIME_CONFIG.default_frames_per_minute
access_logger = logging.getLogger("proctor.access")
access_logger.setLevel(logging.INFO)


def redis_client():
    global _redis
    url = os.getenv("REDIS_URL")
    if not url:
        return None
    if _redis is None:
        _redis = Redis.from_url(url, socket_connect_timeout=2, socket_timeout=2, decode_responses=True)
    return _redis


def allowed(bucket: str, limit: int, window: int = 60) -> bool:
    current = int(time.time() // window)
    key = "proctor:limit:" + hashlib.sha256(bucket.encode()).hexdigest() + ":" + str(current)
    client = redis_client()
    if client:
        count = client.eval("local n=redis.call('INCR',KEYS[1]); if n==1 then redis.call('EXPIRE',KEYS[1],ARGV[1]) end; return n", 1, key, window + 1)
        return count <= limit
    if production():
        raise RedisError("Shared limiter unavailable")
    with _lock:
        if len(_buckets) > 5000:
            for stale in [item for item in _buckets if not item.endswith(":" + str(current))]:
                _buckets.pop(stale, None)
            if len(_buckets) > 5000:
                return False
        _buckets[key] = _buckets.get(key, 0) + 1
        return _buckets[key] <= limit


class RuntimeMiddleware:
    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        started = time.monotonic()
        request_id = uuid.uuid4().hex
        status = 500

        async def wrapped_send(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message["status"]
                headers = list(message.get("headers", []))
                headers.extend([(b"x-request-id", request_id.encode()), (b"x-content-type-options", b"nosniff"), (b"referrer-policy", b"no-referrer"), (b"cache-control", b"no-store")])
                if production():
                    headers.append((b"strict-transport-security", b"max-age=31536000; includeSubDomains"))
                message["headers"] = headers
            await send(message)

        try:
            path = scope["path"]
            if path not in ("/", "/health/live", "/health/ready"):
                headers = dict(scope.get("headers", []))
                identity = headers.get(b"x-session-token") or headers.get(b"x-api-key") or b"anonymous"
                ip = (scope.get("client") or ("unknown",))[0]
                if not await asyncio.to_thread(allowed, "ip:" + ip, integer("REQUESTS_PER_MINUTE", DEFAULT_REQUESTS_PER_MINUTE)):
                    return await JSONResponse({"detail": "Request rate limit exceeded"}, 429, headers={"Retry-After": "60"})(scope, receive, wrapped_send)
                if path.endswith("/analyze-frame") and not await asyncio.to_thread(allowed, "frames:" + hashlib.sha256(identity).hexdigest(), integer("FRAMES_PER_MINUTE", DEFAULT_FRAMES_PER_MINUTE)):
                    return await JSONResponse({"detail": "Frame rate limit exceeded"}, 429, headers={"Retry-After": "60"})(scope, receive, wrapped_send)
            maximum = integer("MAX_FRAME_BYTES", 2097152) + 65536
            chunks, size = [], 0
            while True:
                message = await receive()
                if message["type"] == "http.disconnect":
                    return
                chunk = message.get("body", b"")
                size += len(chunk)
                if size > maximum:
                    return await JSONResponse({"detail": "Request body is too large"}, 413)(scope, receive, wrapped_send)
                chunks.append(chunk)
                if not message.get("more_body", False):
                    break
            body, sent = b"".join(chunks), False

            async def replay_receive():
                nonlocal sent
                if not sent:
                    sent = True
                    return {"type": "http.request", "body": body, "more_body": False}
                return await receive()

            await self.app(scope, replay_receive, wrapped_send)
        except RedisError:
            await JSONResponse({"detail": "Request limiter unavailable"}, 503)(scope, receive, wrapped_send)
        finally:
            elapsed = time.monotonic() - started
            route = getattr(scope.get("route"), "path", "unmatched")
            REQUESTS.labels(scope["method"], route, str(status)).inc()
            LATENCY.labels(scope["method"], route).observe(elapsed)
            if route not in ("/health/live", "/health/ready") or status >= 400:
                access_logger.info(
                    "request_id=%s method=%s route=%s status=%s duration_ms=%.1f",
                    request_id, scope["method"], route, status, elapsed * 1000,
                )
