import asyncio
import json
import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, PropertyMock, patch

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if Path("/app/src").is_dir() and "/app" not in sys.path:
    sys.path.insert(0, "/app")

from src.services.flow_client import FlowClient


def _build_client(captcha_method: str = "flow2api_team", max_retries: int = 3):
    client = FlowClient.__new__(FlowClient)
    runtime_cfg = SimpleNamespace(
        captcha_method=captcha_method,
        video_captcha_method=None,
        flow_max_retries=max_retries,
        flow_image_request_timeout=90,
        upsample_timeout=300,
    )
    client._get_runtime_config = MagicMock(return_value=runtime_cfg)
    client._frontend_cookie = AsyncMock(return_value="cookie=1")
    client._resolve_flow_frontend_cookie_storage = AsyncMock(return_value="cookie=1")
    client._build_flow_frontend_project_page_url = MagicMock(return_value="https://flow.google.com/project/p1")
    client._notify_browser_captcha_request_finished = AsyncMock()
    client._notify_browser_captcha_error = AsyncMock()
    client._handle_retryable_generation_error = AsyncMock(return_value=True)
    client.clear_request_fingerprint = MagicMock()
    client._get_video_submit_timeout = MagicMock(return_value=90)
    return client


class TestPersonalCaptchaRetryFallback(unittest.IsolatedAsyncioTestCase):
    async def test_image_switches_to_personal_after_risk_reject(self):
        client = _build_client(captcha_method="flow2api_team", max_retries=3)
        client._get_recaptcha_token = AsyncMock(side_effect=[
            ("team-tok-1", None),
            ("team-tok-2", None),
            ("personal-tok-3", "personal:slot-1"),
        ])
        client._current_rpc = AsyncMock(side_effect=[
            RuntimeError("Flow frontend RPC rejected: rpc=ogiZ0b, error=PUBLIC_ERROR_UNUSUAL_ACTIVITY"),
            RuntimeError("Flow frontend RPC rejected: rpc=ogiZ0b, error=PUBLIC_ERROR_UNUSUAL_ACTIVITY"),
            {"ok": True},
        ])
        client._normalize_frontend_image_generation_response = MagicMock(return_value={"media": [{"url": "https://img/1.png"}]})

        result, _, trace = await client.generate_image(
            at="at-1",
            project_id="p1",
            prompt="sunset",
            model_name="BELUGA",
            aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
            token_id=6,
            google_cookies="cookie=1",
        )
        self.assertEqual(result["media"][0]["url"], "https://img/1.png")
        self.assertEqual(client._get_recaptcha_token.await_count, 3)
        self.assertIsNone(client._get_recaptcha_token.await_args_list[0].kwargs.get("method_override"))
        self.assertIsNone(client._get_recaptcha_token.await_args_list[1].kwargs.get("method_override"))
        self.assertEqual(client._get_recaptcha_token.await_args_list[2].kwargs.get("method_override"), "personal")
        self.assertEqual(trace["generation_attempts"][2]["captcha_method_override"], "personal")
        client.clear_request_fingerprint.assert_called_once()

    async def test_image_switches_to_personal_on_last_retry_for_generic_error(self):
        client = _build_client(captcha_method="flow2api_team", max_retries=3)
        client._get_recaptcha_token = AsyncMock(side_effect=[
            (None, None),
            (None, None),
            ("personal-tok-3", "personal:slot-2"),
        ])
        client._current_rpc = AsyncMock(return_value={"ok": True})
        client._normalize_frontend_image_generation_response = MagicMock(return_value={"media": [{"url": "https://img/2.png"}]})

        result, _, trace = await client.generate_image(
            at="at-1",
            project_id="p1",
            prompt="sunset",
            model_name="BELUGA",
            aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
            token_id=6,
            google_cookies="cookie=1",
        )
        self.assertEqual(result["media"][0]["url"], "https://img/2.png")
        self.assertEqual(client._get_recaptcha_token.await_count, 3)
        self.assertIsNone(client._get_recaptcha_token.await_args_list[0].kwargs.get("method_override"))
        self.assertIsNone(client._get_recaptcha_token.await_args_list[1].kwargs.get("method_override"))
        self.assertEqual(client._get_recaptcha_token.await_args_list[2].kwargs.get("method_override"), "personal")
        self.assertEqual(trace["final_success_attempt"], 3)

    async def test_already_personal_does_not_pass_method_override(self):
        client = _build_client(captcha_method="personal", max_retries=3)
        client._get_recaptcha_token = AsyncMock(side_effect=[
            (None, None),
            ("personal-tok-2", "personal:slot-1"),
        ])
        client._current_rpc = AsyncMock(return_value={"ok": True})
        client._normalize_frontend_image_generation_response = MagicMock(return_value={"media": [{"url": "https://img/3.png"}]})

        await client.generate_image(
            at="at-1",
            project_id="p1",
            prompt="sunset",
            model_name="BELUGA",
            aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
            token_id=6,
            google_cookies="cookie=1",
        )
        for call in client._get_recaptcha_token.await_args_list:
            self.assertNotIn("method_override", call.kwargs)

    async def test_video_switches_to_personal_after_risk_reject(self):
        client = _build_client(captcha_method="flow2api_team", max_retries=3)
        client._get_recaptcha_token = AsyncMock(side_effect=[
            ("team-tok-1", None),
            ("team-tok-2", None),
            ("personal-tok-3", "personal:slot-1"),
        ])
        client._build_frontend_video_generation_argument = MagicMock(return_value=("MZZa6b", []))
        client._current_rpc = AsyncMock(side_effect=[
            RuntimeError("Flow frontend RPC rejected: rpc=MZZa6b, error=PUBLIC_ERROR_UNUSUAL_ACTIVITY"),
            RuntimeError("Flow frontend RPC rejected: rpc=MZZa6b, error=PUBLIC_ERROR_UNUSUAL_ACTIVITY"),
            {"operations": [{"operation": {"name": "op-1"}}]},
        ])
        client._normalize_frontend_video_submission = MagicMock(return_value={"operations": [{"operation": {"name": "op-1"}}]})

        res = await client._current_generate_video(
            project_id="p1",
            prompt="cat",
            model_key="macaron_cookie_t2v_5s",
            aspect_ratio="VIDEO_ASPECT_RATIO_LANDSCAPE",
            mode="text",
            token_id=6,
            token_video_concurrency=1,
            google_cookies="cookie=1",
        )
        self.assertEqual(res["operations"][0]["operation"]["name"], "op-1")
        self.assertIsNone(client._get_recaptcha_token.await_args_list[0].kwargs.get("method_override"))
        self.assertIsNone(client._get_recaptcha_token.await_args_list[1].kwargs.get("method_override"))
        self.assertEqual(client._get_recaptcha_token.await_args_list[2].kwargs.get("method_override"), "personal")

    async def test_get_recaptcha_token_does_not_hijack_via_local_cdp_for_external_method(self):
        from src.core.config import config as global_config
        from src.services import local_cdp_generator

        client = FlowClient(proxy_manager=None, db=MagicMock())
        fake_session = MagicMock()
        fake_session.post = AsyncMock(side_effect=RuntimeError("mocked_http_stop"))
        fake_session.__aenter__ = AsyncMock(return_value=fake_session)
        fake_session.__aexit__ = AsyncMock(return_value=False)

        with patch.object(type(global_config), "captcha_method", new=PropertyMock(return_value="flow2api_team")), \
             patch.object(local_cdp_generator, "mint_clean_recaptcha_via_local_cdp", new=AsyncMock()) as mock_cdp, \
             patch("src.services.flow_client.AsyncSession", return_value=fake_session):
            tok, browser_ref = await client._get_recaptcha_token("proj-1", action="IMAGE_GENERATION", token_id=6)

        mock_cdp.assert_not_awaited()
        self.assertEqual(fake_session.post.await_count, 2)
        self.assertIsNone(tok)
        self.assertIsNone(browser_ref)

    async def test_get_recaptcha_token_personal_skips_local_cdp_by_default(self):
        from src.services import browser_captcha_personal, local_cdp_generator

        client = FlowClient.__new__(FlowClient)
        client.db = MagicMock()
        client.proxy_manager = None
        client._get_captcha_request_context = MagicMock(return_value={})
        client._set_captcha_request_context = MagicMock()
        client._set_request_fingerprint = MagicMock()
        client._build_flow_project_page_url = MagicMock(return_value="https://flow.google.com/project/proj-1")

        fake_service = MagicMock()
        fake_service.get_token_bundle = AsyncMock(return_value={
            "token": "personal-tok",
            "session_id": "s1",
            "fingerprint": {"user_agent": "Mozilla/5.0 Test"},
        })

        with patch.dict(os.environ, {}, clear=False), \
             patch.object(local_cdp_generator, "mint_clean_recaptcha_via_local_cdp", new=AsyncMock()) as mock_cdp, \
             patch.object(browser_captcha_personal.BrowserCaptchaService, "get_instance", new=AsyncMock(return_value=fake_service)):
            os.environ.pop("FLOW_ENABLE_LOCAL_CDP", None)
            tok, browser_ref = await client._get_recaptcha_token(
                "proj-1", action="IMAGE_GENERATION", token_id=6, method_override="personal"
            )

        mock_cdp.assert_not_awaited()
        self.assertEqual(tok, "personal-tok")
        self.assertEqual(browser_ref, "personal:s1")

    async def test_cdp_call_times_out_instead_of_hanging(self):
        from src.services.local_cdp_generator import _cdp_call

        class _SilentWS:
            async def send(self, _msg):
                return None

            async def recv(self):
                await asyncio.sleep(0.05)
                return json.dumps({"method": "Network.loadingFinished"})

        with self.assertRaises(asyncio.TimeoutError):
            await _cdp_call(_SilentWS(), 1, "Runtime.evaluate", {}, timeout=0.15)

    def test_personal_cookie_targets_preserves_flow_osid_cookies(self):
        from src.services.browser_captcha_personal import BrowserCaptchaService

        raw = json.dumps([
            {"name": "__Secure-1PSID", "value": "psid-val", "domain": ".google.com", "path": "/", "secure": True, "httpOnly": True},
            {"name": "OSID", "value": "osid-val", "domain": "flow.google.com", "path": "/", "secure": True, "httpOnly": True},
            {"name": "__Secure-OSID", "value": "sosid-val", "domain": "flow.google.com", "path": "/", "secure": True, "httpOnly": True},
        ])
        targets = BrowserCaptchaService._build_personal_cookie_targets(raw)
        has_flow_osid = any(
            t.get("name") == "OSID" and (t.get("url") == "https://flow.google.com/" or t.get("domain") == "flow.google.com")
            for t in targets
        )
        has_flow_sosid = any(
            t.get("name") == "__Secure-OSID" and (t.get("url") == "https://flow.google.com/" or t.get("domain") == "flow.google.com")
            for t in targets
        )
        self.assertTrue(has_flow_osid, f"Missing flow.google.com OSID in targets: {targets}")
        self.assertTrue(has_flow_sosid, f"Missing flow.google.com __Secure-OSID in targets: {targets}")

    async def test_image_total_timeout_stops_retry_promptly(self):
        client = _build_client(captcha_method="flow2api_team", max_retries=5)

        async def _slow_captcha(project_id, **kwargs):
            await asyncio.sleep(0.18)
            return "tok", None

        client._get_recaptcha_token = AsyncMock(side_effect=_slow_captcha)

        with patch.dict(
            os.environ,
            {
                "FLOW_IMAGE_TOTAL_TIMEOUT": "0.28",
                "FLOW_SINGLE_CAPTCHA_TIMEOUT": "0.12",
            },
            clear=False,
        ):
            t0 = asyncio.get_running_loop().time()
            with self.assertRaises(RuntimeError) as ctx:
                await client.generate_image(
                    at="at",
                    project_id="proj-1",
                    prompt="test",
                    model_name="BELUGA_THINKING_MED",
                    aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
                    token_id=6,
                )
            elapsed = asyncio.get_running_loop().time() - t0

        self.assertIn("超时", str(ctx.exception))
        self.assertLess(elapsed, 0.8)
        self.assertLessEqual(client._get_recaptcha_token.await_count, 3)

    def test_bootstrap_urls_include_trustedtypes_and_google_first(self):
        from src.services.browser_captcha_personal import BrowserCaptchaService

        svc = BrowserCaptchaService.__new__(BrowserCaptchaService)
        urls = svc._get_recaptcha_bootstrap_candidate_urls(
            "recaptcha/enterprise.js", website_key="6LdsFiUsAAAA"
        )
        self.assertEqual(
            urls[0],
            "https://www.google.com/recaptcha/enterprise.js?trustedtypes=true&render=6LdsFiUsAAAA",
        )
        self.assertEqual(
            urls[1],
            "https://www.recaptcha.net/recaptcha/enterprise.js?trustedtypes=true&render=6LdsFiUsAAAA",
        )

    def test_execute_script_uses_empty_host_div_not_document_element(self):
        from src.services.recaptcha_runtime import build_recaptcha_execute_script

        script = build_recaptcha_execute_script("site-key-1", "IMAGE_GENERATION", 15000)
        self.assertIn("__flow2apiRecaptchaHost", script)
        self.assertNotIn("render(\n                            document.documentElement", script)
        self.assertIn("size: 'invisible'", script)
        self.assertIn("recaptcha_interactive_challenge", script)


if __name__ == "__main__":
    unittest.main(verbosity=2)
