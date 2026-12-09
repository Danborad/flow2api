import unittest
from types import SimpleNamespace

from src.core.model_resolver import resolve_model_name
from src.services.flow_frontend import FlowFrontendMixin
from src.services.generation_handler import MODEL_CONFIG


class _DummyFrontend(FlowFrontendMixin):
    pass


class TestNanoBanana3(unittest.TestCase):
    def test_resolve_model_name_aliases_and_sizes(self):
        for alias in ("Nano Banana 3", "nano-banana-3", "Paper Volcano", "paper_volcano"):
            for size, expected_res in ((None, "1k"), ("1k", "1k"), ("2k", "2k"), ("4k", "2k")):
                with self.subTest(alias=alias, size=size):
                    image_cfg = {"aspectRatio": "21:9"}
                    if size:
                        image_cfg["imageSize"] = size
                    req = SimpleNamespace(generationConfig={"imageConfig": image_cfg})
                    resolved = resolve_model_name(alias, req, MODEL_CONFIG)
                    expected_key = (
                        f"nano-banana-3-ultrawide-{size}"
                        if size in ("2k", "4k")
                        else "nano-banana-3-ultrawide"
                    )
                    self.assertEqual(resolved, expected_key)
                    self.assertIn(resolved, MODEL_CONFIG)
                    cfg = MODEL_CONFIG[resolved]
                    self.assertEqual(cfg["model_name"], "BELUGA_THINKING_MED")
                    self.assertEqual(cfg["aspect_ratio"], "IMAGE_ASPECT_RATIO_ULTRAWIDE")
                    self.assertEqual(cfg["native_image_resolution"], expected_res)

    def test_resolve_thinking_levels(self):
        for req_lvl, expected_lvl in (("low", "low"), ("med", "med"), ("high", "high"), ("minimal", "low")):
            with self.subTest(thinking=req_lvl):
                req = SimpleNamespace(
                    generationConfig={
                        "imageConfig": {"aspectRatio": "16:9", "imageSize": "2k"},
                        "thinkingConfig": {"thinkingLevel": req_lvl},
                    }
                )
                resolved = resolve_model_name("nano-banana-3", req, MODEL_CONFIG)
                self.assertEqual(resolved, f"nano-banana-3-thinking-{expected_lvl}-landscape-2k")
                self.assertIn(resolved, MODEL_CONFIG)
                self.assertEqual(MODEL_CONFIG[resolved]["model_name"], "BELUGA_THINKING_MED")
                self.assertEqual(MODEL_CONFIG[resolved]["thinking_level"], expected_lvl)
                self.assertEqual(MODEL_CONFIG[resolved]["native_image_resolution"], "2k")

    def test_frontend_argument_preserves_beluga_thinking_med_and_sets_resolution(self):
        dummy = _DummyFrontend()
        arg = dummy._build_frontend_image_generation_argument(
            project_id="proj-123",
            prompt="test prompt",
            model_name="BELUGA_THINKING_MED",
            aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
            recaptcha_token="rc-tok",
            session_id="sess-1",
            thinking_level="med",
            image_resolution="2k",
        )
        inner = arg[1][0]
        self.assertEqual(inner[4], 3)
        self.assertEqual(inner[5], "BELUGA_THINKING_MED")
        self.assertEqual(inner[14], 3)
        self.assertEqual(inner[17], 2)

        # Nano Banana 2.1 (BELUGA) 仍保持原有行为
        arg_nb21 = dummy._build_frontend_image_generation_argument(
            project_id="proj-123",
            prompt="test prompt",
            model_name="BELUGA",
            aspect_ratio="IMAGE_ASPECT_RATIO_LANDSCAPE",
            recaptcha_token="rc-tok",
            session_id="sess-2",
            thinking_level="high",
            image_resolution=None,
        )
        inner_nb21 = arg_nb21[1][0]
        self.assertEqual(inner_nb21[5], "BELUGA")
        self.assertEqual(inner_nb21[14], 4)
        self.assertEqual(len(inner_nb21), 15)


if __name__ == "__main__":
    unittest.main()
