"""Transactional outbox -> Redis fanout -> bounded authenticated local sockets."""
import asyncio
from datetime import datetime, timedelta
import json
import logging
import os

from fastapi import WebSocket
from redis.asyncio import Redis as AsyncRedis

from app.core.database import SessionLocal
from app.models.data_models import OutboxMessage
from app.core.request_limits import redis_client

logger = logging.getLogger(__name__)


class ConnectionManager:
    def __init__(self):
        self.connections = {}
        self.broker_ready = None

    def register(self, websocket: WebSocket, principal, session_id=None, expires_at=None):
        self.connections[websocket] = (principal, session_id, expires_at)

    def capacity_available(self, principal):
        if len(self.connections) >= 1000:
            return False
        limit = 2 if principal.role == "candidate" else 20
        return sum(context[0].organization_id == principal.organization_id and context[0].actor == principal.actor for context in self.connections.values()) < limit

    def disconnect(self, websocket: WebSocket):
        self.connections.pop(websocket, None)

    async def deliver(self, message: dict):
        payload = message["data"]
        payload.pop("session_token", None)

        async def send_one(ws, context):
            principal, sid, expires = context
            if principal.organization_id != message["organization_id"] or (sid is not None and sid != message["session_id"]):
                return
            try:
                from app.core.access_control import managed_key_active
                if principal.key_id is not None and not await asyncio.to_thread(managed_key_active, principal):
                    await asyncio.wait_for(ws.close(code=1008), 2)
                    self.disconnect(ws)
                    return
                if (expires and expires <= datetime.utcnow()) or (message.get("revoked") and principal.role == "candidate" and sid == message["session_id"]):
                    await asyncio.wait_for(ws.close(code=1008), 2)
                    self.disconnect(ws)
                    return
                await asyncio.wait_for(ws.send_json(payload), 2)
            except Exception:
                self.disconnect(ws)
                try:
                    await asyncio.wait_for(ws.close(code=1013), 1)
                except Exception:
                    pass
        await asyncio.gather(*(send_one(ws, context) for ws, context in list(self.connections.items())))

    def drain(self):
        local = []
        with SessionLocal() as db:
            rows = db.query(OutboxMessage).filter(OutboxMessage.delivered_at.is_(None)).order_by(OutboxMessage.id).with_for_update(skip_locked=True).limit(100).all()
            client = redis_client()
            for row in rows:
                message = json.loads(row.payload)
                if client:
                    client.publish("proctor:events", row.payload)
                else:
                    local.append(message)
                row.delivered_at = datetime.utcnow()
            db.query(OutboxMessage).filter(OutboxMessage.delivered_at < datetime.utcnow() - timedelta(days=1)).delete(synchronize_session=False)
            db.commit()
        return local

    async def dispatch(self):
        while True:
            try:
                for message in await asyncio.to_thread(self.drain):
                    await self.deliver(message)
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("Outbox dispatch failed; pending events will be retried")
            await asyncio.sleep(0.2)

    async def subscribe(self):
        while True:
            try:
                async with AsyncRedis.from_url(os.environ["REDIS_URL"], decode_responses=True, socket_connect_timeout=2) as client:
                    async with client.pubsub() as channel:
                        await channel.subscribe("proctor:events")
                        async for message in channel.listen():
                            if message["type"] == "subscribe":
                                self.broker_ready.set()
                            if message["type"] == "message":
                                await self.deliver(json.loads(message["data"]))
            except asyncio.CancelledError:
                raise
            except Exception:
                self.broker_ready.clear()
                logger.exception("Redis subscription failed; reconnecting")
                await asyncio.sleep(1)


manager = ConnectionManager()
