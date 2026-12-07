"""Plugin Sync Coordinator - manages WebSocket and polling sync commands for Token Updater extensions."""

import asyncio
import time
from typing import Any, Dict, List, Optional, Set
from fastapi import WebSocket

from ..core.logger import debug_logger

# 同一账号自动触发同步指令的冷却时间（秒），防止浏览器端账号真失效时无限弹窗
AUTO_SYNC_COOLDOWN_SECONDS = 600  # 10 分钟
# 待同步指令在未拉取前的保留有效期（秒）
PENDING_COMMAND_TTL_SECONDS = 1800  # 30 分钟
# 心跳在线超时判定（秒）
CLIENT_ONLINE_TTL_SECONDS = 150


class PluginSyncCoordinator:
    """协调后端与各客户端浏览器 Token Updater 扩展之间的同步指令联动"""

    def __init__(self) -> None:
        # email(lowercase) -> Set[WebSocket]
        self._ws_clients: Dict[str, Set[WebSocket]] = {}
        # email(lowercase) -> {"last_seen": float, "client_ip": str, "via": str}
        self._client_presence: Dict[str, Dict[str, Any]] = {}
        # email(lowercase) -> {"requested_at": float, "reason": str, "manual": bool}
        self._pending_commands: Dict[str, Dict[str, Any]] = {}
        # email(lowercase) -> last auto trigger timestamp
        self._auto_cooldowns: Dict[str, float] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def _norm_email(email: Optional[str]) -> str:
        return str(email or "").strip().lower()

    async def register_ws(self, email: str, ws: WebSocket, client_ip: str = "") -> None:
        norm = self._norm_email(email)
        if not norm:
            return
        async with self._lock:
            self._ws_clients.setdefault(norm, set()).add(ws)
            self._client_presence[norm] = {
                "last_seen": time.time(),
                "client_ip": client_ip,
                "via": "websocket",
            }
        debug_logger.log_info(f"[PLUGIN_SYNC] 扩展 WebSocket 已上线: email={norm}, ip={client_ip}")

    async def unregister_ws(self, email: str, ws: WebSocket) -> None:
        norm = self._norm_email(email)
        if not norm:
            return
        async with self._lock:
            conns = self._ws_clients.get(norm)
            if conns:
                conns.discard(ws)
                if not conns:
                    self._ws_clients.pop(norm, None)

    async def touch_presence(self, email: str, client_ip: str = "", via: str = "heartbeat") -> None:
        norm = self._norm_email(email)
        if not norm:
            return
        async with self._lock:
            self._client_presence[norm] = {
                "last_seen": time.time(),
                "client_ip": client_ip,
                "via": via,
            }

    async def request_sync(
        self,
        email: Optional[str],
        reason: str = "cookie_expired",
        manual: bool = False,
    ) -> Dict[str, Any]:
        """请求对应邮箱的浏览器插件立即执行一次同步"""
        norm = self._norm_email(email)
        if not norm:
            return {"queued": False, "pushed_ws": False, "skipped": "empty_email"}

        now = time.time()
        ws_targets: List[WebSocket] = []

        async with self._lock:
            if not manual:
                last_auto = self._auto_cooldowns.get(norm, 0.0)
                if now - last_auto < AUTO_SYNC_COOLDOWN_SECONDS:
                    remain = int(AUTO_SYNC_COOLDOWN_SECONDS - (now - last_auto))
                    return {
                        "queued": False,
                        "pushed_ws": False,
                        "skipped": f"cooldown ({remain}s remaining)",
                    }
                self._auto_cooldowns[norm] = now

            self._pending_commands[norm] = {
                "requested_at": now,
                "reason": reason,
                "manual": manual,
            }
            ws_targets = list(self._ws_clients.get(norm, set()))

        pushed_ws = False
        dead_sockets: List[WebSocket] = []
        payload = {
            "action": "sync_now",
            "email": norm,
            "reason": reason,
            "manual": manual,
            "timestamp": now,
        }
        for ws in ws_targets:
            try:
                await ws.send_json(payload)
                pushed_ws = True
            except Exception:
                dead_sockets.append(ws)

        if dead_sockets:
            async with self._lock:
                conns = self._ws_clients.get(norm)
                if conns:
                    for ws in dead_sockets:
                        conns.discard(ws)
                    if not conns:
                        self._ws_clients.pop(norm, None)

        debug_logger.log_info(
            f"[PLUGIN_SYNC] 已下发同步指令: email={norm}, reason={reason}, manual={manual}, pushed_ws={pushed_ws}"
        )
        return {
            "queued": True,
            "pushed_ws": pushed_ws,
            "email": norm,
            "reason": reason,
        }

    async def consume_pending_sync(
        self, email: Optional[str], client_ip: str = ""
    ) -> Optional[Dict[str, Any]]:
        """供插件心跳/重连时检查并消费一次待同步指令"""
        norm = self._norm_email(email)
        if not norm:
            return None
        now = time.time()
        async with self._lock:
            self._client_presence[norm] = {
                "last_seen": now,
                "client_ip": client_ip,
                "via": "polling",
            }
            cmd = self._pending_commands.pop(norm, None)
            if not cmd:
                return None
            if now - cmd["requested_at"] > PENDING_COMMAND_TTL_SECONDS:
                return None
            return cmd

    async def mark_synced(self, email: Optional[str]) -> None:
        """账号成功同步回新凭据后，清除未消费的指令与自动触发冷却"""
        norm = self._norm_email(email)
        if not norm:
            return
        async with self._lock:
            self._pending_commands.pop(norm, None)
            self._auto_cooldowns.pop(norm, None)

    async def get_online_clients(self) -> List[Dict[str, Any]]:
        now = time.time()
        async with self._lock:
            result = []
            for email, info in self._client_presence.items():
                age = now - float(info.get("last_seen", 0.0))
                ws_count = len(self._ws_clients.get(email, set()))
                if ws_count > 0 or age <= CLIENT_ONLINE_TTL_SECONDS:
                    result.append(
                        {
                            "email": email,
                            "ws_connected": ws_count > 0,
                            "ws_connections": ws_count,
                            "last_seen_seconds_ago": int(max(0, age)),
                            "client_ip": info.get("client_ip", ""),
                            "via": info.get("via", ""),
                            "pending_sync": email in self._pending_commands,
                        }
                    )
            return result


plugin_sync_coordinator = PluginSyncCoordinator()
