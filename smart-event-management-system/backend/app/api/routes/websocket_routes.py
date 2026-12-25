import json
import logging
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, status
from app.core.security import decode_token
from app.services.websocket_manager import ws_manager

logger = logging.getLogger("app.websocket_routes")
router = APIRouter(tags=["WebSocket"])

MAX_WS_CONNECTIONS = 500
MAX_WS_MESSAGE_BYTES = 2048


@router.websocket("/api/ws")
async def websocket_endpoint(websocket: WebSocket):
    if len(ws_manager.active_connections) >= MAX_WS_CONNECTIONS:
        await websocket.close(code=status.WS_1013_TRY_AGAIN_LATER)
        return

    # Optional token validation (reject malformed/expired tokens if supplied)
    user_id = None
    token = websocket.query_params.get("token")
    if token:
        payload = decode_token(token)
        if not payload or payload.get("type") != "access":
            await websocket.close(code=status.WS_1008_POLICY_VIOLATION)
            return
        user_id = payload.get("sub")

    await ws_manager.connect(websocket, user_id=user_id)
    try:
        while True:
            data = await websocket.receive_text()
            if len(data) > MAX_WS_MESSAGE_BYTES:
                continue
            try:
                msg = json.loads(data)
                if not isinstance(msg, dict):
                    continue
                action = msg.get("action")
                event_id = msg.get("event_id")

                if action == "subscribe" and event_id and str(event_id).isdigit():
                    ws_manager.subscribe(websocket, str(event_id))
                    await websocket.send_text(json.dumps({
                        "type": "SUBSCRIPTION_CONFIRMED",
                        "event_id": str(event_id),
                    }))
                elif action == "unsubscribe" and event_id:
                    ws_manager.unsubscribe(websocket, str(event_id))
                elif action == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
            except Exception as e:
                logger.warning(f"[WS] Error processing inbound message: {e}")
    except WebSocketDisconnect:
        ws_manager.disconnect(websocket)
    except Exception as e:
        logger.warning(f"[WS] Unexpected disconnect: {e}")
        ws_manager.disconnect(websocket)
