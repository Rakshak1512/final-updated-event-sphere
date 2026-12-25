import asyncio
import json
import logging
from typing import Dict, Optional, Set
from fastapi import WebSocket

logger = logging.getLogger("app.websocket_manager")


class WebSocketManager:
    def __init__(self):
        self.active_connections: Set[WebSocket] = set()
        self.event_subscribers: Dict[str, Set[WebSocket]] = {}
        self.user_connections: Dict[str, Set[WebSocket]] = {}
        self.connection_users: Dict[WebSocket, str] = {}
        self.main_loop: Optional[asyncio.AbstractEventLoop] = None

    async def connect(self, websocket: WebSocket, user_id: Optional[str] = None):
        try:
            self.main_loop = asyncio.get_running_loop()
        except RuntimeError:
            pass
        await websocket.accept()
        self.active_connections.add(websocket)
        if user_id:
            uid = str(user_id)
            self.connection_users[websocket] = uid
            self.user_connections.setdefault(uid, set()).add(websocket)
        logger.info(
            "[WS] Client connected (user=%s). Total active: %s",
            user_id or "anonymous",
            len(self.active_connections),
        )

    def disconnect(self, websocket: WebSocket):
        self.active_connections.discard(websocket)
        for event_id, subscribers in list(self.event_subscribers.items()):
            subscribers.discard(websocket)
            if not subscribers:
                self.event_subscribers.pop(event_id, None)
        uid = self.connection_users.pop(websocket, None)
        if uid and uid in self.user_connections:
            self.user_connections[uid].discard(websocket)
            if not self.user_connections[uid]:
                self.user_connections.pop(uid, None)
        logger.info("[WS] Client disconnected. Total active: %s", len(self.active_connections))

    def subscribe(self, websocket: WebSocket, event_id: str):
        eid = str(event_id)
        if eid not in self.event_subscribers:
            self.event_subscribers[eid] = set()
        self.event_subscribers[eid].add(websocket)
        logger.info("[WS] Client subscribed to event %s", eid)

    def unsubscribe(self, websocket: WebSocket, event_id: str):
        eid = str(event_id)
        if eid in self.event_subscribers:
            self.event_subscribers[eid].discard(websocket)
            if not self.event_subscribers[eid]:
                del self.event_subscribers[eid]

    async def _send_to_targets(self, targets: Set[WebSocket], message: dict):
        if not targets:
            return
        payload = json.dumps(message)
        dead = []
        for connection in list(targets):
            try:
                await connection.send_text(payload)
            except Exception as e:
                logger.warning("[WS] Send failed, marking client dead: %s", e)
                dead.append(connection)
        for d in dead:
            self.disconnect(d)

    async def broadcast(self, message: dict):
        """Broadcast anonymized event/analytics signal to all connected clients."""
        await self._send_to_targets(set(self.active_connections), message)

    async def broadcast_to_event(self, event_id: str, message: dict):
        """Broadcast anonymized refresh signal to both event subscribers and connected dashboard listeners."""
        eid = str(event_id)
        safe_msg = {"type": message.get("type", "EVENT_UPDATED"), "event_id": eid}
        targets = set(self.event_subscribers.get(eid, set())) | set(self.active_connections)
        await self._send_to_targets(targets, safe_msg)

    async def send_to_user(self, user_id: str, message: dict):
        """Deliver a private real-time signal strictly to authenticated sockets belonging to user_id."""
        uid = str(user_id)
        targets = set(self.user_connections.get(uid, set()))
        await self._send_to_targets(targets, message)


ws_manager = WebSocketManager()


def _dispatch_coro(coro):
    """Safely schedule a WebSocket coroutine from either async routes or AnyIO sync worker threads."""
    try:
        try:
            running_loop = asyncio.get_running_loop()
            if running_loop.is_running():
                running_loop.create_task(coro)
                return
        except RuntimeError:
            pass

        target_loop = ws_manager.main_loop
        if target_loop and target_loop.is_running():
            asyncio.run_coroutine_threadsafe(coro, target_loop)
            return

        # Close unused coroutine gracefully if no active event loop exists (e.g. unit tests)
        coro.close()
    except Exception as e:
        try:
            coro.close()
        except Exception:
            pass
        logger.warning("[WS] Could not dispatch async broadcast: %s", e)


def notify_clients_sync(message: dict, event_id: str = None):
    """Dispatch an anonymized broadcast from synchronous or async FastAPI endpoints."""
    if event_id is not None:
        _dispatch_coro(ws_manager.broadcast_to_event(str(event_id), message))
    else:
        _dispatch_coro(ws_manager.broadcast(message))


def notify_user_sync(user_id: int | str, message: dict):
    """Dispatch a user-scoped real-time signal (such as NOTIFICATION_CREATED)."""
    if user_id is None:
        return
    _dispatch_coro(ws_manager.send_to_user(str(user_id), message))
