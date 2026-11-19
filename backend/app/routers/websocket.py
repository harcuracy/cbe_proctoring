from fastapi import APIRouter, WebSocket, WebSocketDisconnect

from app.ai.websocket_manager import manager

router = APIRouter(tags=["WebSocket"])


@router.websocket("/ws/sessions/{session_id}")
async def session_websocket_endpoint(websocket: WebSocket, session_id: int):
    """Stream real-time proctoring events and risk updates for a single session."""
    await manager.connect(websocket, session_id=session_id)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket, session_id=session_id)


@router.websocket("/ws/proctor")
async def global_websocket_endpoint(websocket: WebSocket):
    """Stream real-time proctoring updates across all active sessions."""
    await manager.connect(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        manager.disconnect(websocket)
