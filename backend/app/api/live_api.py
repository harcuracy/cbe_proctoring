import asyncio
import json

from fastapi import APIRouter, HTTPException, WebSocket, WebSocketDisconnect

from app.core.live_connections import manager
from app.core.access_control import authorize
from app.core.settings import origins
from app.core.database import SessionLocal
from app.models.data_models import ProctorSession
from app.core.request_limits import allowed
from redis.exceptions import RedisError

router = APIRouter(tags=["WebSocket"])


def credentials(session_id, api_key, token):
    with SessionLocal() as db:
        session = db.get(ProctorSession, session_id) if session_id is not None else None
        if session_id is not None and session is None:
            raise HTTPException(404, "Session not found")
        principal = authorize(session, api_key, token, admin=session_id is None, permission="sessions:read")
        expires = session.token_expires_at if session is not None and principal.role == "candidate" else None
        return principal, expires


async def serve(websocket: WebSocket, session_id=None):
    origin = websocket.headers.get("origin")
    if origin and origin not in origins():
        await websocket.close(code=1008)
        return
    ip = websocket.client.host if websocket.client else "unknown"
    try:
        if not await asyncio.to_thread(allowed, "websocket:" + ip, 30):
            await websocket.close(code=1013)
            return
    except RedisError:
        await websocket.close(code=1013)
        return
    api_key = websocket.headers.get("x-api-key")
    token = websocket.headers.get("x-session-token")
    accepted = False
    try:
        if not api_key and not token:
            await websocket.accept()
            accepted = True
            raw = await asyncio.wait_for(websocket.receive_text(), 5)
            if len(raw) > 1024:
                raise ValueError("Authentication message too large")
            message = json.loads(raw)
            if not isinstance(message, dict) or message.get("type") != "authenticate":
                raise ValueError("Authentication required")
            api_key, token = message.get("api_key"), message.get("session_token")
            if (api_key is not None and not isinstance(api_key, str)) or (token is not None and not isinstance(token, str)):
                raise ValueError("Invalid credentials")
        principal, expires = await asyncio.to_thread(credentials, session_id, api_key, token)
        if not manager.capacity_available(principal):
            await websocket.close(code=1013)
            return
        if not accepted:
            await websocket.accept()
        await websocket.send_json({"type": "authenticated"})
        manager.register(websocket, principal, session_id, expires)
        while True:
            try:
                raw = await asyncio.wait_for(websocket.receive_text(), 15)
                if len(raw) > 1024 or not await asyncio.to_thread(allowed, "ws-messages:" + principal.actor, 120):
                    await websocket.close(code=1008)
                    break
                if raw == "ping":
                    await websocket.send_text("pong")
            except asyncio.TimeoutError:
                pass
            await asyncio.to_thread(credentials, session_id, api_key, token)
    except (HTTPException, ValueError, TypeError, asyncio.TimeoutError):
        await websocket.close(code=1008)
    except WebSocketDisconnect:
        pass
    except RedisError:
        await websocket.close(code=1013)
    finally:
        manager.disconnect(websocket)


@router.websocket("/ws/sessions/{session_id}")
async def session_websocket_endpoint(websocket: WebSocket, session_id: int):
    await serve(websocket, session_id)


@router.websocket("/ws/proctor")
async def global_websocket_endpoint(websocket: WebSocket):
    await serve(websocket)
