import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any, Dict, Optional

from fastapi import WebSocket

from ..core.logger import debug_logger


@dataclass
class ExtensionConnection:
    websocket: WebSocket
    route_key: str = ""
    client_label: str = ""
    connected_at: float = field(default_factory=time.time)


class ExtensionCaptchaService:
    _instance: Optional["ExtensionCaptchaService"] = None
    _lock = asyncio.Lock()

    def __init__(self, db=None):
        self.db = db
        self.active_connections: list[ExtensionConnection] = []
        self.pending_requests: dict[str, tuple[asyncio.Future, WebSocket]] = {}

    @classmethod
    async def get_instance(cls, db=None) -> "ExtensionCaptchaService":
        if cls._instance is None:
            async with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(db=db)
        elif db is not None and cls._instance.db is None:
            cls._instance.db = db
        return cls._instance

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        conn = ExtensionConnection(
            websocket=websocket,
            route_key=(websocket.query_params.get("route_key") or "").strip().lower(),
            client_label=(websocket.query_params.get("client_label") or "").strip(),
        )
        self.active_connections.append(conn)
        debug_logger.log_info(
            f"[Extension Captcha] Client connected. Total: {len(self.active_connections)}, "
            f"route_key={conn.route_key or '-'}, label={conn.client_label or '-'}"
        )

    def register_existing_connection(
        self,
        websocket: WebSocket,
        route_key: str = "",
        client_label: str = "",
    ):
        """Register or update an already-accepted WebSocket connection (e.g. /api/plugin/ws)."""
        normalized_route = (route_key or "").strip().lower()
        normalized_label = (client_label or "").strip()
        existing = self._find_connection(websocket)
        if existing is not None:
            if normalized_route:
                existing.route_key = normalized_route
            if normalized_label:
                existing.client_label = normalized_label
            debug_logger.log_info(
                f"[Extension Captcha] Updated existing WS route: route_key={existing.route_key or '-'}, "
                f"label={existing.client_label or '-'}, total={len(self.active_connections)}"
            )
            return

        conn = ExtensionConnection(
            websocket=websocket,
            route_key=normalized_route,
            client_label=normalized_label,
        )
        self.active_connections.append(conn)
        debug_logger.log_info(
            f"[Extension Captcha] Registered plugin WS for captcha. Total: {len(self.active_connections)}, "
            f"route_key={conn.route_key or '-'}, label={conn.client_label or '-'}"
        )

    def has_any_connection(self) -> bool:
        return bool(self.active_connections)

    def disconnect(self, websocket: WebSocket):
        for conn in list(self.active_connections):
            if conn.websocket is websocket:
                self.active_connections.remove(conn)
                debug_logger.log_info(
                    f"[Extension Captcha] Client disconnected. Total: {len(self.active_connections)}, "
                    f"route_key={conn.route_key or '-'}, label={conn.client_label or '-'}"
                )
                return

    def _find_connection(self, websocket: WebSocket) -> Optional[ExtensionConnection]:
        for conn in self.active_connections:
            if conn.websocket is websocket:
                return conn
        return None

    def _select_connection(
        self,
        route_key: str,
        email: str = "",
    ) -> tuple[Optional[ExtensionConnection], bool]:
        if not self.active_connections:
            return None, False

        normalized_key = (route_key or "").strip().lower()
        if normalized_key:
            for conn in self.active_connections:
                if (conn.route_key or "").strip().lower() == normalized_key:
                    return conn, False

        normalized_email = (email or "").strip().lower()
        if normalized_email:
            for conn in self.active_connections:
                if (conn.route_key or "").strip().lower() == normalized_email:
                    return conn, False

        for conn in self.active_connections:
            if not (conn.route_key or "").strip():
                return conn, bool(normalized_key or normalized_email)

        # Fallback: borrow any online extension connection so single offline machine won't block others.
        return self.active_connections[0], True

    def _describe_routes(self) -> str:
        labels = []
        for conn in self.active_connections:
            label = conn.route_key or "(empty)"
            if conn.client_label:
                label = f"{label}:{conn.client_label}"
            labels.append(label)
        return ", ".join(labels)

    def describe_routes(self) -> str:
        return self._describe_routes()

    async def _send_ack(self, websocket: WebSocket, payload: Dict[str, Any]):
        try:
            await websocket.send_text(json.dumps(payload))
        except Exception:
            pass

    async def _resolve_token_route_targets(self, token_id: Optional[int]) -> tuple[str, str]:
        if not token_id or not self.db:
            return "", ""
        try:
            token = await self.db.get_token(token_id)
            if token:
                explicit_route = (getattr(token, "extension_route_key", None) or "").strip().lower()
                email = (getattr(token, "email", None) or "").strip().lower()
                return explicit_route, email
        except Exception as e:
            debug_logger.log_warning(
                f"[Extension Captcha] Failed to resolve route targets for token {token_id}: {e}"
            )
        return "", ""

    async def _resolve_route_key(self, token_id: Optional[int]) -> str:
        explicit_route, email = await self._resolve_token_route_targets(token_id)
        return explicit_route or email

    def _has_connection_for_route_key(self, route_key: str, email: str = "") -> bool:
        conn, _ = self._select_connection(route_key, email=email)
        return conn is not None

    async def has_connection_for_token(
        self, token_id: Optional[int]
    ) -> tuple[bool, str]:
        explicit_route, email = await self._resolve_token_route_targets(token_id)
        conn, _ = self._select_connection(explicit_route, email=email)
        return conn is not None, (explicit_route or email)

    async def handle_message(self, websocket: WebSocket, data: str):
        try:
            payload = json.loads(data)
            message_type = payload.get("type")

            if message_type == "register":
                conn = self._find_connection(websocket)
                if conn:
                    conn.route_key = (
                        payload.get("route_key") or conn.route_key or ""
                    ).strip().lower()
                    conn.client_label = (
                        payload.get("client_label") or conn.client_label or ""
                    ).strip()
                    debug_logger.log_info(
                        f"[Extension Captcha] Client registered route_key={conn.route_key or '-'}, "
                        f"label={conn.client_label or '-'}"
                    )
                    await self._send_ack(
                        websocket,
                        {
                            "type": "register_ack",
                            "route_key": conn.route_key,
                            "client_label": conn.client_label,
                        },
                    )
                return

            req_id = payload.get("req_id")
            if req_id and req_id in self.pending_requests:
                future, owner_websocket = self.pending_requests[req_id]
                if websocket is not owner_websocket:
                    debug_logger.log_warning(
                        f"[Extension Captcha] Ignoring response from non-owner connection: {req_id}"
                    )
                    return
                if not future.done():
                    future.set_result(payload)
        except Exception as e:
            debug_logger.log_error(f"[Extension Captcha] Error handling message: {e}")

    async def get_token(
        self,
        project_id: str,
        action: str = "IMAGE_GENERATION",
        timeout: int = 20,
        token_id: Optional[int] = None,
    ) -> Optional[str]:
        if not self.active_connections:
            debug_logger.log_warning(
                "[Extension Captcha] No active extension connections available."
            )
            raise RuntimeError("No active extension connections available")

        explicit_route, email = await self._resolve_token_route_targets(token_id)
        conn, used_shared_fallback = self._select_connection(explicit_route, email=email)
        if conn is None:
            available = self._describe_routes() or "none"
            raise RuntimeError(
                f"No Chrome Extension connection matches token_id={token_id} "
                f"route_key='{explicit_route or email}'. Available route keys: {available}"
            )

        selected_route = conn.route_key or explicit_route or email
        req_id = f"req_{uuid.uuid4().hex}"
        future = asyncio.get_running_loop().create_future()
        self.pending_requests[req_id] = (future, conn.websocket)

        request_data = {
            "type": "get_token",
            "req_id": req_id,
            "action": action,
            "project_id": project_id,
            "route_key": selected_route,
        }

        try:
            if used_shared_fallback:
                debug_logger.log_info(
                    f"[Extension Captcha] token_id={token_id} ({explicit_route or email or '-'}) "
                    f"未匹配到专属扩展，借用共享在线扩展连接: "
                    f"conn_route={conn.route_key or '-'}, label={conn.client_label or '-'}, "
                    f"project_id={project_id}, action={action}"
                )
            else:
                debug_logger.log_info(
                    f"[Extension Captcha] Dispatching token request via route_key={selected_route or '-'}, "
                    f"label={conn.client_label or '-'}, project_id={project_id}, action={action}"
                )
            await conn.websocket.send_text(json.dumps(request_data))
            result = await asyncio.wait_for(future, timeout=timeout)

            if result.get("status") == "success":
                return result.get("token")

            error_msg = result.get("error")
            debug_logger.log_error(
                f"[Extension Captcha] Error from extension: {error_msg}"
            )
            return None

        except asyncio.TimeoutError:
            debug_logger.log_error(
                f"[Extension Captcha] Timeout waiting for token (req_id: {req_id})"
            )
            return None
        except Exception as e:
            debug_logger.log_error(f"[Extension Captcha] Communication error: {e}")
            return None
        finally:
            self.pending_requests.pop(req_id, None)

    async def report_flow_error(
        self, project_id: str, error_reason: str, error_message: str = ""
    ):
        _ = project_id, error_message
        debug_logger.log_warning(
            f"[Extension Captcha] Flow error reported (ignoring): {error_reason}"
        )
