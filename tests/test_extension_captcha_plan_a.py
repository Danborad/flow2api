import asyncio
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if Path("/app/src").is_dir() and "/app" not in sys.path:
    sys.path.insert(0, "/app")

from src.core.config import FLOW2API_TEAM_CAPTCHA_METHOD, config
from src.services.browser_captcha_extension import ExtensionCaptchaService
from src.services.flow_client import FlowClient
from src.services.load_balancer import LoadBalancer


class TestExtensionCaptchaPlanA(unittest.IsolatedAsyncioTestCase):
    async def test_register_existing_connection_routes_by_email_and_borrows_online(self):
        fake_db = MagicMock()

        async def fake_get_token(token_id: int):
            if token_id == 1:
                return SimpleNamespace(id=1, email="Alice@gmail.com", extension_route_key="")
            if token_id == 2:
                return SimpleNamespace(id=2, email="Bob@gmail.com", extension_route_key="")
            return None

        fake_db.get_token = AsyncMock(side_effect=fake_get_token)
        svc = ExtensionCaptchaService(db=fake_db)

        ws_alice = MagicMock()
        ws_bob = MagicMock()

        async def send_alice(raw: str):
            msg = json.loads(raw)
            asyncio.get_running_loop().create_task(
                svc.handle_message(
                    ws_alice,
                    json.dumps({"type": "captcha_result", "req_id": msg["req_id"], "status": "success", "token": "tok-alice"}),
                )
            )

        async def send_bob(raw: str):
            msg = json.loads(raw)
            asyncio.get_running_loop().create_task(
                svc.handle_message(
                    ws_bob,
                    json.dumps({"type": "captcha_result", "req_id": msg["req_id"], "status": "success", "token": "tok-bob"}),
                )
            )

        ws_alice.send_text = AsyncMock(side_effect=send_alice)
        ws_bob.send_text = AsyncMock(side_effect=send_bob)

        svc.register_existing_connection(ws_alice, route_key="alice@gmail.com", client_label="192.168.31.54")
        svc.register_existing_connection(ws_bob, route_key="bob@gmail.com", client_label="192.168.31.63")

        # 精确命中同邮箱扩展
        tok_a = await svc.get_token("proj-1", action="IMAGE_GENERATION", timeout=5, token_id=1)
        self.assertEqual(tok_a, "tok-alice")

        # 断连 alice 后，alice 账号自动借用在线的 bob 扩展
        svc.disconnect(ws_alice)
        tok_borrowed = await svc.get_token("proj-1", action="IMAGE_GENERATION", timeout=5, token_id=1)
        self.assertEqual(tok_borrowed, "tok-bob")

        # 全部断连后，has_any_connection 为 False 且 get_token 快速抛错触发外部兜底
        svc.disconnect(ws_bob)
        self.assertFalse(svc.has_any_connection())
        with self.assertRaises(RuntimeError):
            await svc.get_token("proj-1", action="IMAGE_GENERATION", timeout=5, token_id=1)

    async def test_load_balancer_does_not_block_when_extension_offline(self):
        old_method = config.captcha_method
        try:
            config.set_captcha_method("extension")
            fake_db = MagicMock()
            fake_db.get_token = AsyncMock(return_value=SimpleNamespace(id=10, email="user@gmail.com", extension_route_key=""))
            lb = LoadBalancer(concurrency_manager=None, token_manager=SimpleNamespace(db=fake_db))
            fake_svc = ExtensionCaptchaService(db=fake_db)

            with patch(
                "src.services.browser_captcha_extension.ExtensionCaptchaService.get_instance",
                AsyncMock(return_value=fake_svc),
            ):
                ok, reason = await lb._check_extension_route(SimpleNamespace(id=10))
            self.assertTrue(ok)
            self.assertEqual(reason, "")
        finally:
            config.set_captcha_method(old_method)

    async def test_get_recaptcha_token_falls_back_to_team_when_extension_offline(self):
        client = FlowClient.__new__(FlowClient)
        client.db = MagicMock()
        client.proxy_manager = None
        client._get_captcha_request_context = MagicMock(return_value={})
        client._set_captcha_request_context = MagicMock()
        client._set_request_fingerprint = MagicMock()
        client.get_request_fingerprint = MagicMock(return_value={})
        client._merge_request_fingerprint = MagicMock()
        client._generate_user_agent = MagicMock(return_value="Mozilla/5.0")
        client._get_primary_accept_language = MagicMock(return_value="zh-CN,zh;q=0.9")
        client._build_fingerprint_from_user_agent = MagicMock(return_value={"user_agent": "Mozilla/5.0"})
        client._build_flow_project_page_url = MagicMock(return_value="https://flow.google.com/project/p-1")
        client._get_api_captcha_token = AsyncMock(return_value=("team-fallback-tok", None))

        old_method = config.captcha_method
        try:
            config.set_captcha_method("extension")
            fake_svc = ExtensionCaptchaService(db=client.db)
            with patch(
                "src.services.browser_captcha_extension.ExtensionCaptchaService.get_instance",
                AsyncMock(return_value=fake_svc),
            ):
                token, browser_id = await client._get_recaptcha_token(
                    project_id="p-1",
                    action="IMAGE_GENERATION",
                    token_id=1,
                )
            self.assertEqual(token, "team-fallback-tok")
            self.assertIsNone(browser_id)
            client._get_api_captcha_token.assert_awaited_once()
            self.assertEqual(
                client._get_api_captcha_token.await_args.args[0],
                FLOW2API_TEAM_CAPTCHA_METHOD,
            )
        finally:
            config.set_captcha_method(old_method)

    async def test_retry_override_uses_team_fallback_on_last_retry_for_extension(self):
        client = FlowClient.__new__(FlowClient)
        runtime_cfg = SimpleNamespace(captcha_method="extension", video_captcha_method=None)
        client._get_runtime_config = MagicMock(return_value=runtime_cfg)

        self.assertIsNone(
            client._resolve_retry_captcha_method_override(
                action="IMAGE_GENERATION",
                retry_attempt=0,
                max_retries=3,
                unusual_activity_hits=0,
            )
        )
        self.assertIsNone(
            client._resolve_retry_captcha_method_override(
                action="IMAGE_GENERATION",
                retry_attempt=1,
                max_retries=3,
                unusual_activity_hits=0,
            )
        )
        self.assertEqual(
            client._resolve_retry_captcha_method_override(
                action="IMAGE_GENERATION",
                retry_attempt=2,
                max_retries=3,
                unusual_activity_hits=1,
            ),
            FLOW2API_TEAM_CAPTCHA_METHOD,
        )


if __name__ == "__main__":
    unittest.main()
