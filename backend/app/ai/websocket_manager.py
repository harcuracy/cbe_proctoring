from collections import defaultdict

from fastapi import WebSocket


class ConnectionManager:
    """Track per-session and global WebSocket subscribers for live proctoring feeds."""

    def __init__(self):
        self.session_connections: dict[int, list[WebSocket]] = defaultdict(list)
        self.global_connections: list[WebSocket] = []

    async def connect(
        self, websocket: WebSocket, session_id: int | None = None
    ) -> None:
        """Accept and register a WebSocket client for a session or the global feed."""
        await websocket.accept()
        if session_id is None:
            self.global_connections.append(websocket)
        else:
            self.session_connections[session_id].append(websocket)

    def disconnect(self, websocket: WebSocket, session_id: int | None = None) -> None:
        """Remove a closed WebSocket client from its subscription list."""
        if session_id is None:
            if websocket in self.global_connections:
                self.global_connections.remove(websocket)
        elif websocket in self.session_connections.get(session_id, []):
            self.session_connections[session_id].remove(websocket)

    async def broadcast(self, message: dict, session_id: int | None = None) -> None:
        """Push a JSON event payload to subscribers of the session and global feed."""
        targets: list[tuple[WebSocket, int | None]] = [
            (ws, None) for ws in self.global_connections
        ]
        if session_id is not None:
            targets.extend(
                (ws, session_id) for ws in self.session_connections.get(session_id, [])
            )

        for ws, target_session_id in targets:
            try:
                await ws.send_json(message)
            except Exception:
                self.disconnect(ws, target_session_id)


manager = ConnectionManager()
