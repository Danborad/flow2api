import unittest
from types import SimpleNamespace

from src.core.model_resolver import (
    _aspect_from_dimensions,
    _decompose_image_model,
    resolve_model_name,
)
from src.services.flow_frontend import FlowFrontendMixin
from src.services.generation_handler import MODEL_CONFIG


EXPECTED_14_RATIOS = [
    ("1:1", "square", "IMAGE_ASPECT_RATIO_SQUARE", 1),
    ("9:16", "portrait", "IMAGE_ASPECT_RATIO_PORTRAIT", 2),
    ("16:9", "landscape", "IMAGE_ASPECT_RATIO_LANDSCAPE", 3),
    ("3:4", "three-four", "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR", 4),
    ("4:3", "four-three", "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE", 5),
    ("2:3", "two-three", "IMAGE_ASPECT_RATIO_PORTRAIT_TWO_THREE", 6),
    ("3:2", "three-two", "IMAGE_ASPECT_RATIO_LANDSCAPE_THREE_TWO", 7),
    ("4:5", "four-five", "IMAGE_ASPECT_RATIO_PORTRAIT_FOUR_FIVE", 8),
    ("5:4", "five-four", "IMAGE_ASPECT_RATIO_LANDSCAPE_FIVE_FOUR", 9),
    ("21:9", "ultrawide", "IMAGE_ASPECT_RATIO_ULTRAWIDE", 10),
    ("1:4", "one-four", "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_FOUR", 11),
    ("4:1", "four-one", "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_ONE", 12),
    ("1:8", "one-eight", "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_EIGHT", 13),
    ("8:1", "eight-one", "IMAGE_ASPECT_RATIO_LANDSCAPE_EIGHT_ONE", 14),
]


class TestImageAspectRatios14(unittest.TestCase):
    def test_frontend_aspect_ratio_enum_mapping_all_14(self):
        for ratio_text, _slug, enum_name, expected_int in EXPECTED_14_RATIOS:
            with self.subTest(ratio=ratio_text):
                self.assertEqual(
                    FlowFrontendMixin._map_frontend_image_aspect_ratio(ratio_text),
                    expected_int,
                )
                self.assertEqual(
                    FlowFrontendMixin._map_frontend_image_aspect_ratio(enum_name),
                    expected_int,
                )

    def test_resolve_model_name_all_14_ratios_and_sizes(self):
        for model_alias, expected_base in (
            ("nano-banana-2.1", "gemini-3.1-flash-image"),
            ("nano-banana-pro", "gemini-3.0-pro-image"),
            ("nano-banana-2-lite", "gemini-3.1-flash-lite-image"),
        ):
            for ratio_text, slug, enum_name, expected_int in EXPECTED_14_RATIOS:
                for size in (None, "2k", "4k"):
                    with self.subTest(model=model_alias, ratio=ratio_text, size=size):
                        image_cfg = {"aspectRatio": ratio_text}
                        if size:
                            image_cfg["imageSize"] = size
                        req = SimpleNamespace(generationConfig={"imageConfig": image_cfg})
                        resolved = resolve_model_name(model_alias, req, MODEL_CONFIG)
                        expected_key = (
                            f"{expected_base}-{slug}-{size}"
                            if size
                            else f"{expected_base}-{slug}"
                        )
                        self.assertEqual(resolved, expected_key)
                        self.assertIn(resolved, MODEL_CONFIG)
                        self.assertEqual(MODEL_CONFIG[resolved]["aspect_ratio"], enum_name)
                        self.assertEqual(
                            FlowFrontendMixin._map_frontend_image_aspect_ratio(
                                MODEL_CONFIG[resolved]["aspect_ratio"]
                            ),
                            expected_int,
                        )

    def test_resolve_beluga_thinking_with_all_14_ratios(self):
        for ratio_text, slug, enum_name, expected_int in EXPECTED_14_RATIOS:
            with self.subTest(ratio=ratio_text):
                req = SimpleNamespace(
                    generationConfig={
                        "imageConfig": {"aspectRatio": ratio_text, "imageSize": "2k"},
                        "thinkingConfig": {"thinkingLevel": "high"},
                    }
                )
                resolved = resolve_model_name("nano-banana-2.1", req, MODEL_CONFIG)
                self.assertEqual(
                    resolved, f"gemini-3.1-flash-image-thinking-high-{slug}-2k"
                )
                self.assertIn(resolved, MODEL_CONFIG)
                self.assertEqual(MODEL_CONFIG[resolved]["aspect_ratio"], enum_name)
                self.assertEqual(
                    FlowFrontendMixin._map_frontend_image_aspect_ratio(
                        MODEL_CONFIG[resolved]["aspect_ratio"]
                    ),
                    expected_int,
                )

    def test_decompose_image_model_suffixes(self):
        self.assertEqual(
            _decompose_image_model("gemini-3.1-flash-image-ultrawide-2k"),
            ("gemini-3.1-flash-image", "ultrawide", "2k", None),
        )
        self.assertEqual(
            _decompose_image_model("nano-banana-2.1-eight-one-4k"),
            ("gemini-3.1-flash-image", "eight-one", "4k", None),
        )
        self.assertEqual(
            _decompose_image_model("nano-banana-pro-21-9"),
            ("gemini-3.0-pro-image", "ultrawide", None, None),
        )

    def test_aspect_from_dimensions_and_video_mode(self):
        cases = [
            (1024, 1024, "square"),
            (1080, 1920, "portrait"),
            (1920, 1080, "landscape"),
            (900, 1200, "three-four"),
            (1200, 900, "four-three"),
            (1000, 1500, "two-three"),
            (1500, 1000, "three-two"),
            (1000, 1250, "four-five"),
            (1250, 1000, "five-four"),
            (2560, 1080, "ultrawide"),
            (400, 1600, "one-four"),
            (1600, 400, "four-one"),
            (400, 3200, "one-eight"),
            (3200, 400, "eight-one"),
        ]
        for w, h, expected in cases:
            with self.subTest(w=w, h=h):
                self.assertEqual(_aspect_from_dimensions(w, h), expected)

        self.assertEqual(_aspect_from_dimensions(1000, 1250, video_mode=True), "portrait")
        self.assertEqual(_aspect_from_dimensions(2560, 1080, video_mode=True), "landscape")
        self.assertEqual(_aspect_from_dimensions(400, 3200, video_mode=True), "portrait")
        self.assertEqual(_aspect_from_dimensions(3200, 400, video_mode=True), "landscape")

    def test_imagen_4_fallback_for_unsupported_ratio(self):
        req = SimpleNamespace(generationConfig={"imageConfig": {"aspectRatio": "21:9"}})
        resolved = resolve_model_name("imagen-4.0-generate-preview", req, MODEL_CONFIG)
        self.assertEqual(resolved, "imagen-4.0-generate-preview-landscape")


if __name__ == "__main__":
    unittest.main()
