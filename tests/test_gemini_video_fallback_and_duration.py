import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

ROOT_DIR = Path(__file__).resolve().parents[1]
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))
if Path("/app/src").is_dir() and "/app" not in sys.path:
    sys.path.insert(0, "/app")

from src.services.generation_handler import GenerationHandler


def _build_handler():
    flow_client = MagicMock()
    flow_client.prefill_remote_browser_pool = AsyncMock()
    flow_client.upload_image = AsyncMock(return_value="media-1")
    flow_client.generate_video_text = AsyncMock()
    flow_client.generate_video_start_image = AsyncMock()
    flow_client.generate_video_start_end = AsyncMock()
    flow_client.generate_video_reference_images = AsyncMock()
    flow_client.check_video_status = AsyncMock()
    flow_client.clear_request_fingerprint = MagicMock()

    token_manager = MagicMock()
    token_manager.ensure_valid_token = AsyncMock(side_effect=lambda t: t)
    token_manager.ensure_project_exists = AsyncMock(return_value="proj-1")
    token_manager.record_error = AsyncMock()
    token_manager.record_usage = AsyncMock()
    token_manager.record_success = AsyncMock()

    load_balancer = MagicMock()
    load_balancer.select_token = AsyncMock()
    load_balancer.release_pending = AsyncMock()
    load_balancer.mark_risk_cooldown = MagicMock()
    load_balancer.mark_quota_cooldown = MagicMock()

    db = MagicMock()
    db.get_generation_config = AsyncMock(return_value=SimpleNamespace(video_fallback_attempts=1))
    db.create_task = AsyncMock(return_value=1)
    db.update_task = AsyncMock()
    db.get_task = AsyncMock()
    db.get_token = AsyncMock()
    db.add_request_log = AsyncMock(side_effect=[101, 102, 103, 104])
    db.update_request_log = AsyncMock()

    handler = GenerationHandler(
        flow_client=flow_client,
        token_manager=token_manager,
        load_balancer=load_balancer,
        db=db,
        concurrency_manager=None,
        proxy_manager=None,
    )
    handler._resolve_video_asset = AsyncMock(return_value={"video_url": "https://flow-content.google/video/op-1.mp4"})
    return handler, flow_client, token_manager, load_balancer, db


class TestGeminiVideoFallbackAndDuration(unittest.IsolatedAsyncioTestCase):
    def test_compute_task_duration_handles_utc_naive_and_completed_at(self):
        now_utc = datetime.now(timezone.utc)
        created_naive_utc = (now_utc - timedelta(seconds=38)).replace(tzinfo=None)
        task = SimpleNamespace(created_at=created_naive_utc, completed_at=None)

        duration = GenerationHandler._compute_task_duration(task, end_ts=now_utc.timestamp())
        self.assertGreaterEqual(duration, 37.5)
        self.assertLessEqual(duration, 38.5)

        # 已存在 completed_at 时，后续轮询不会因为 time.time() 推进而漂移
        locked_end = now_utc.timestamp()
        task_completed = SimpleNamespace(created_at=created_naive_utc, completed_at=locked_end)
        self.assertAlmostEqual(GenerationHandler._compute_task_duration(task_completed), 38.0, delta=0.2)

        # 字符串形式的 UTC CURRENT_TIMESTAMP 同样按 UTC 解析
        task_str = SimpleNamespace(
            created_at=(now_utc - timedelta(seconds=42)).strftime("%Y-%m-%d %H:%M:%S"),
            completed_at=now_utc.timestamp(),
        )
        str_dur = GenerationHandler._compute_task_duration(task_str)
        self.assertGreaterEqual(str_dur, 41.0)
        self.assertLessEqual(str_dur, 43.0)

    async def test_get_gemini_video_operation_logs_accurate_duration_without_8h_offset(self):
        handler, flow_client, _, _, db = _build_handler()
        now_utc = datetime.now(timezone.utc)
        created_naive_utc = (now_utc - timedelta(seconds=37.9)).replace(tzinfo=None)

        processing_task = SimpleNamespace(
            task_id="op-duration-1",
            token_id=1,
            model="macaron_cookie_r2v_5s",
            prompt="test",
            status="processing",
            project_id="proj-1",
            media_name="media-1",
            request_log_id=829,
            created_at=created_naive_utc,
            completed_at=None,
            result_urls=None,
            error_message=None,
        )
        completed_task = SimpleNamespace(
            task_id="op-duration-1",
            token_id=1,
            model="macaron_cookie_r2v_5s",
            prompt="test",
            status="completed",
            project_id="proj-1",
            media_name="media-1",
            request_log_id=829,
            created_at=created_naive_utc,
            completed_at=now_utc.timestamp(),
            result_urls=["https://flow-content.google/video/op-1.mp4"],
            error_message=None,
        )
        db.get_task = AsyncMock(side_effect=[processing_task, completed_task, completed_task])
        db.get_token = AsyncMock(return_value=SimpleNamespace(id=1, at="at-1", google_cookies="c1", current_project_id="proj-1"))
        flow_client.check_video_status = AsyncMock(return_value={
            "operations": [{"status": "MEDIA_GENERATION_STATUS_SUCCESSFUL", "mediaName": "media-1"}]
        })

        result = await handler.get_gemini_video_operation("operations/op-duration-1")
        self.assertTrue(result["done"])
        self.assertGreaterEqual(db.update_request_log.await_count, 1)
        for call in db.update_request_log.await_args_list:
            dur = call.kwargs.get("duration")
            if dur is not None:
                self.assertGreaterEqual(dur, 35.0)
                self.assertLessEqual(dur, 45.0)

    async def test_submit_gemini_video_fallback_switches_token_on_risk_error(self):
        handler, flow_client, token_manager, load_balancer, db = _build_handler()
        token1 = SimpleNamespace(id=6, email="primary@example.com", at="at-6", google_cookies="c6", user_paygate_tier="PAYGATE_TIER_ONE", video_concurrency=1)
        token2 = SimpleNamespace(id=7, email="backup@example.com", at="at-7", google_cookies="c7", user_paygate_tier="PAYGATE_TIER_ONE", video_concurrency=1)
        load_balancer.select_token = AsyncMock(side_effect=[token1, token2])

        flow_client.generate_video_text = AsyncMock(side_effect=[
            RuntimeError("Flow frontend RPC rejected: rpc=MZZa6b, error=PUBLIC_ERROR_UNUSUAL_ACTIVITY"),
            {"operations": [{"operation": {"name": "op-fallback-ok"}, "sceneId": "sc-2", "mediaName": "m-2"}]},
        ])

        op_name = await handler.submit_gemini_video("omni-1.2-flash", "sunset beach", [])
        self.assertEqual(op_name, "operations/op-fallback-ok")

        # 主账号触发风控冷却，且不计入连续错误
        load_balancer.mark_risk_cooldown.assert_called_once_with(6, "video")
        token_manager.record_error.assert_not_awaited()
        self.assertEqual(load_balancer.release_pending.await_count, 2)
        self.assertEqual(load_balancer.select_token.await_args_list[1].kwargs["exclude_token_ids"], {6})

        # 创建了视频兜底日志并绑定到 Task
        operations_logged = [call.args[0].operation for call in db.add_request_log.await_args_list]
        self.assertIn("generate_video", operations_logged)
        self.assertIn("视频兜底", operations_logged)
        created_task = db.create_task.await_args.args[0]
        self.assertEqual(created_task.token_id, 7)
        self.assertEqual(created_task.request_log_id, 102)

    async def test_submit_gemini_video_stops_fallback_when_submission_uncertain(self):
        handler, flow_client, _, load_balancer, _ = _build_handler()
        token1 = SimpleNamespace(id=6, email="primary@example.com", at="at-6", google_cookies="c6", user_paygate_tier="PAYGATE_TIER_ONE", video_concurrency=1)
        load_balancer.select_token = AsyncMock(return_value=token1)

        uncertain_err = RuntimeError("Upstream read timeout after submit")
        uncertain_err.submission_uncertain = True
        flow_client.generate_video_text = AsyncMock(side_effect=uncertain_err)

        with self.assertRaises(RuntimeError):
            await handler.submit_gemini_video("omni-1.2-flash", "sunset beach", [])

        self.assertEqual(load_balancer.select_token.await_count, 1)
        self.assertEqual(load_balancer.release_pending.await_count, 1)

    async def test_submit_gemini_video_respects_zero_fallback_attempts(self):
        handler, flow_client, _, load_balancer, db = _build_handler()
        db.get_generation_config = AsyncMock(return_value=SimpleNamespace(video_fallback_attempts=0))
        token1 = SimpleNamespace(id=6, email="primary@example.com", at="at-6", google_cookies="c6", user_paygate_tier="PAYGATE_TIER_ONE", video_concurrency=1)
        load_balancer.select_token = AsyncMock(return_value=token1)
        flow_client.generate_video_text = AsyncMock(side_effect=RuntimeError("rpc error"))

        with self.assertRaises(RuntimeError):
            await handler.submit_gemini_video("omni-1.2-flash", "sunset beach", [])

        self.assertEqual(load_balancer.select_token.await_count, 1)
        self.assertEqual(load_balancer.release_pending.await_count, 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
