"""Model name resolver - converts simplified model names + generationConfig params to internal MODEL_CONFIG keys.

When upstream services (e.g. New API) send requests with a generic model name
along with generationConfig containing aspectRatio / imageSize, this module
resolves them to the specific internal model name used by flow2api.

Example:
    model = "gemini-3.0-pro-image"
    generationConfig.imageConfig.aspectRatio = "16:9"
    generationConfig.imageConfig.imageSize = "2k"
    → resolved to "gemini-3.0-pro-image-landscape-2k"
"""

import math
import re
from io import BytesIO
from typing import Optional, Dict, Any, Tuple
from ..core.logger import debug_logger

# ──────────────────────────────────────────────
# 简化模型名 → 基础模型名前缀 的映射
# ──────────────────────────────────────────────
IMAGE_BASE_MODELS = {
    # Nano Banana 3 (BELUGA_THINKING_MED / paper_volcano)
    "nano-banana-3": "nano-banana-3",
    "nanobanana-3": "nano-banana-3",
    "nano-banana3": "nano-banana-3",
    "nanobanana3": "nano-banana-3",
    "Nano Banana 3": "nano-banana-3",
    "Nano Banana3": "nano-banana-3",
    "paper-volcano": "nano-banana-3",
    "paper_volcano": "nano-banana-3",
    "Paper Volcano": "nano-banana-3",

    # Gemini 3.0 Pro (GEM_PIX_2)
    "gemini-3.0-pro-image": "gemini-3.0-pro-image",
    "nano-banana-pro": "gemini-3.0-pro-image",
    "nanobanana-pro": "gemini-3.0-pro-image",
    "Nano Banana Pro": "gemini-3.0-pro-image",

    # Gemini 3.1 Flash / Nano Banana 2.1 (BELUGA)
    "gemini-3.1-flash-image": "gemini-3.1-flash-image",
    "nano-banana-2.1": "gemini-3.1-flash-image",
    "nanobanana-2.1": "gemini-3.1-flash-image",
    "Nano Banana 2.1": "gemini-3.1-flash-image",
    "nano-banana-2": "gemini-3.1-flash-image",
    "nano-banana2": "gemini-3.1-flash-image",
    "nanobanana2": "gemini-3.1-flash-image",
    "Nano Banana 2": "gemini-3.1-flash-image",
    "Nano Banana2": "gemini-3.1-flash-image",
    "beluga": "gemini-3.1-flash-image",

    # Gemini 3.1 Flash Lite / Nano Banana 2 Lite (HARBOR_SEAL)
    "gemini-3.1-flash-lite-image": "gemini-3.1-flash-lite-image",
    "nano-banana-2-lite": "gemini-3.1-flash-lite-image",
    "nanobanana-2-lite": "gemini-3.1-flash-lite-image",
    "Nano Banana 2 Lite": "gemini-3.1-flash-lite-image",
    "nano-banana-lite": "gemini-3.1-flash-lite-image",
    "Nano Banana Lite": "gemini-3.1-flash-lite-image",
    "harbor-seal": "gemini-3.1-flash-lite-image",

    # Imagen 4.0 (IMAGEN_3_5)
    "imagen-4.0-generate-preview": "imagen-4.0-generate-preview",
    "imagen": "imagen-4.0-generate-preview",
    "Imagen 4": "imagen-4.0-generate-preview",
    "imagen-3.0-generate-002": "gemini-3.1-flash-image",
    "imagen-3.0-generate": "gemini-3.1-flash-image",
    "imagen-3": "gemini-3.1-flash-image",
    "gemini-2.5-flash-image": "gemini-3.1-flash-image",
}

IMAGE_ALIAS_DISPLAY_NAMES = {
    "nano-banana-3": "Nano Banana 3",
    "nanobanana-3": "Nano Banana 3",
    "nano-banana3": "Nano Banana 3",
    "nanobanana3": "Nano Banana 3",
    "Nano Banana 3": "Nano Banana 3",
    "Nano Banana3": "Nano Banana 3",
    "paper-volcano": "Nano Banana 3",
    "paper_volcano": "Nano Banana 3",
    "Paper Volcano": "Nano Banana 3",
    "nano-banana-pro": "Nano Banana Pro",
    "nanobanana-pro": "Nano Banana Pro",
    "Nano Banana Pro": "Nano Banana Pro",
    "nano-banana-2.1": "Nano Banana 2.1",
    "nanobanana-2.1": "Nano Banana 2.1",
    "Nano Banana 2.1": "Nano Banana 2.1",
    "nano-banana-2": "Nano Banana 2.1",
    "nano-banana2": "Nano Banana 2.1",
    "nanobanana2": "Nano Banana 2.1",
    "Nano Banana 2": "Nano Banana 2.1",
    "Nano Banana2": "Nano Banana 2.1",
    "nano-banana-2-lite": "Nano Banana 2 Lite",
    "nanobanana-2-lite": "Nano Banana 2 Lite",
    "Nano Banana 2 Lite": "Nano Banana 2 Lite",
    "nano-banana-lite": "Nano Banana 2 Lite",
    "Nano Banana Lite": "Nano Banana 2 Lite",
    "imagen": "Imagen",
    "Imagen 4": "Imagen 4",
}

# ──────────────────────────────────────────────
# aspectRatio 转换映射
# 支持 Gemini 原生格式 ("16:9") 和内部格式 ("landscape")
# ──────────────────────────────────────────────
ASPECT_RATIO_MAP = {
    # Gemini 标准 ratio 格式（14 种）
    "1:1": "square",
    "9:16": "portrait",
    "16:9": "landscape",
    "3:4": "three-four",
    "4:3": "four-three",
    "2:3": "two-three",
    "3:2": "three-two",
    "4:5": "four-five",
    "5:4": "five-four",
    "21:9": "ultrawide",
    "1:4": "one-four",
    "4:1": "four-one",
    "1:8": "one-eight",
    "8:1": "eight-one",
    # 英文 slug 与下划线形式
    "square": "square",
    "portrait": "portrait",
    "landscape": "landscape",
    "three-four": "three-four",
    "three_four": "three-four",
    "four-three": "four-three",
    "four_three": "four-three",
    "two-three": "two-three",
    "two_three": "two-three",
    "three-two": "three-two",
    "three_two": "three-two",
    "four-five": "four-five",
    "four_five": "four-five",
    "five-four": "five-four",
    "five_four": "five-four",
    "ultrawide": "ultrawide",
    "twenty-one-nine": "ultrawide",
    "twenty_one_nine": "ultrawide",
    "one-four": "one-four",
    "one_four": "one-four",
    "four-one": "four-one",
    "four_one": "four-one",
    "one-eight": "one-eight",
    "one_eight": "one-eight",
    "eight-one": "eight-one",
    "eight_one": "eight-one",
    # 前端短名与官方大写枚举
    "SQUARE": "square",
    "PORTRAIT": "portrait",
    "LANDSCAPE": "landscape",
    "PORTRAIT_3_4": "three-four",
    "LANDSCAPE_4_3": "four-three",
    "PORTRAIT_2_3": "two-three",
    "LANDSCAPE_3_2": "three-two",
    "PORTRAIT_4_5": "four-five",
    "LANDSCAPE_5_4": "five-four",
    "ULTRAWIDE": "ultrawide",
    "PORTRAIT_1_4": "one-four",
    "LANDSCAPE_4_1": "four-one",
    "PORTRAIT_1_8": "one-eight",
    "LANDSCAPE_8_1": "eight-one",
    "IMAGE_ASPECT_RATIO_SQUARE": "square",
    "IMAGE_ASPECT_RATIO_PORTRAIT": "portrait",
    "IMAGE_ASPECT_RATIO_LANDSCAPE": "landscape",
    "IMAGE_ASPECT_RATIO_16_9": "landscape",
    "IMAGE_ASPECT_RATIO_9_16": "portrait",
    "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR": "three-four",
    "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE": "four-three",
    "IMAGE_ASPECT_RATIO_PORTRAIT_TWO_THREE": "two-three",
    "IMAGE_ASPECT_RATIO_LANDSCAPE_THREE_TWO": "three-two",
    "IMAGE_ASPECT_RATIO_PORTRAIT_FOUR_FIVE": "four-five",
    "IMAGE_ASPECT_RATIO_LANDSCAPE_FIVE_FOUR": "five-four",
    "IMAGE_ASPECT_RATIO_ULTRAWIDE": "ultrawide",
    "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_FOUR": "one-four",
    "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_ONE": "four-one",
    "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_EIGHT": "one-eight",
    "IMAGE_ASPECT_RATIO_LANDSCAPE_EIGHT_ONE": "eight-one",
}

ALL_IMAGE_ASPECTS = [
    "landscape",
    "portrait",
    "square",
    "four-three",
    "three-four",
    "three-two",
    "two-three",
    "five-four",
    "four-five",
    "ultrawide",
    "four-one",
    "one-four",
    "eight-one",
    "one-eight",
]

# 每个基础模型支持的 aspectRatio 列表
# 如果请求的 ratio 不在支持列表中，降级到默认值
MODEL_SUPPORTED_ASPECTS = {
    "nano-banana-3": list(ALL_IMAGE_ASPECTS),
    "gemini-3.0-pro-image": list(ALL_IMAGE_ASPECTS),
    "gemini-3.1-flash-image": list(ALL_IMAGE_ASPECTS),
    "gemini-3.1-flash-lite-image": list(ALL_IMAGE_ASPECTS),
    "imagen-4.0-generate-preview": ["landscape", "portrait"],
}

# 每个基础模型支持的 imageSize（分辨率）列表
MODEL_SUPPORTED_SIZES = {
    "nano-banana-3": ["2k", "4k"],
    "gemini-3.0-pro-image": ["2k", "4k"],
    "gemini-3.1-flash-image": ["2k", "4k"],
    "gemini-3.1-flash-lite-image": ["2k", "4k"],
    "imagen-4.0-generate-preview": [],  # 不支持放大
}

# imageSize 归一化映射
IMAGE_SIZE_MAP = {
    "1k": "1k",
    "1K": "1k",
    "2k": "2k",
    "2K": "2k",
    "4k": "4k",
    "4K": "4k",
    "1080p": "1080p",
    "1080P": "1080p",
    "": "",
}

# 默认 aspectRatio
DEFAULT_ASPECT = "landscape"

OPENAI_IMAGE_SIZE_RE = re.compile(r"^(?P<w>\d{2,5})\s*[xX*]\s*(?P<h>\d{2,5})$")

# OpenAI 常见 quality → imageSize 映射
OPENAI_QUALITY_MAP = {
    "low": "1k",
    "standard": "1k",
    "medium": "2k",
    "high": "4k",
    "hd": "4k",
    "ultra": "4k",
}

# 用于把 OpenAI size（如 1024x1792）映射到最接近的 flow2api aspect 选项
ASPECT_RATIO_FLOAT_MAP = {
    "landscape": 16 / 9,
    "portrait": 9 / 16,
    "square": 1.0,
    "four-three": 4 / 3,
    "three-four": 3 / 4,
    "three-two": 3 / 2,
    "two-three": 2 / 3,
    "five-four": 5 / 4,
    "four-five": 4 / 5,
    "ultrawide": 21 / 9,
    "four-one": 4.0,
    "one-four": 1 / 4,
    "eight-one": 8.0,
    "one-eight": 1 / 8,
}

IMAGE_ASPECT_SUFFIXES = sorted(
    [
        ("twenty-one-nine", "ultrawide"),
        ("twenty_one_nine", "ultrawide"),
        ("three-four", "three-four"),
        ("three_four", "three-four"),
        ("four-three", "four-three"),
        ("four_three", "four-three"),
        ("three-two", "three-two"),
        ("three_two", "three-two"),
        ("two-three", "two-three"),
        ("two_three", "two-three"),
        ("five-four", "five-four"),
        ("five_four", "five-four"),
        ("four-five", "four-five"),
        ("four_five", "four-five"),
        ("ultrawide", "ultrawide"),
        ("landscape", "landscape"),
        ("four-one", "four-one"),
        ("four_one", "four-one"),
        ("one-four", "one-four"),
        ("one_four", "one-four"),
        ("eight-one", "eight-one"),
        ("eight_one", "eight-one"),
        ("one-eight", "one-eight"),
        ("one_eight", "one-eight"),
        ("portrait", "portrait"),
        ("square", "square"),
        ("21-9", "ultrawide"),
        ("21_9", "ultrawide"),
        ("16-9", "landscape"),
        ("16_9", "landscape"),
        ("9-16", "portrait"),
        ("9_16", "portrait"),
        ("4-3", "four-three"),
        ("4_3", "four-three"),
        ("3-4", "three-four"),
        ("3_4", "three-four"),
        ("3-2", "three-two"),
        ("3_2", "three-two"),
        ("2-3", "two-three"),
        ("2_3", "two-three"),
        ("5-4", "five-four"),
        ("5_4", "five-four"),
        ("4-5", "four-five"),
        ("4_5", "four-five"),
        ("4-1", "four-one"),
        ("4_1", "four-one"),
        ("1-4", "one-four"),
        ("1_4", "one-four"),
        ("8-1", "eight-one"),
        ("8_1", "eight-one"),
        ("1-8", "one-eight"),
        ("1_8", "one-eight"),
        ("1-1", "square"),
        ("1_1", "square"),
    ],
    key=lambda item: len(item[0]),
    reverse=True,
)


def _decompose_image_model(model: str) -> Optional[Tuple[str, Optional[str], Optional[str]]]:
    """分解图片模型名，提取其 (base_model, aspect_ratio, image_size)。

    支持格式示例：
    - "gemini-3.0-pro-image" -> ("gemini-3.0-pro-image", None, None)
    - "gemini-3.0-pro-image-portrait" -> ("gemini-3.0-pro-image", "portrait", None)
    - "gemini-3.0-pro-image-portrait-2k" -> ("gemini-3.0-pro-image", "portrait", "2k")
    - "gemini-3.0-pro-image-2k" -> ("gemini-3.0-pro-image", None, "2k")
    - "Nano Banana Pro" -> ("gemini-3.0-pro-image", None, None)
    - "Nano Banana Pro 2K" -> ("gemini-3.0-pro-image", None, "2k")
    - "Nano Banana 2 2K" -> ("gemini-3.1-flash-image", None, "2k")
    - 其它非图片模型返回 None
    """
    raw = str(model or "").strip()
    if not raw:
        return None

    if raw in IMAGE_BASE_MODELS:
        return IMAGE_BASE_MODELS[raw], None, None, None

    lower = raw.lower()

    # 1. 检查末尾的分辨率后缀，例如 "-2k", "_2k", " 2k", " 2K", "-4k"
    detected_size = None
    for s in ("2k", "4k"):
        for sep in ("-", "_", " "):
            pattern = f"{sep}{s}"
            if lower.endswith(pattern):
                detected_size = s
                raw = raw[:-len(pattern)].strip()
                lower = raw.lower()
                break
        if detected_size:
            break

    if raw in IMAGE_BASE_MODELS:
        return IMAGE_BASE_MODELS[raw], None, detected_size, None

    for k, v in IMAGE_BASE_MODELS.items():
        if k.lower() == lower:
            return v, None, detected_size, None

    # 2. 检查方向后缀，例如 "-portrait", "-landscape", "-ultrawide", "-eight-one"
    detected_aspect = None
    for suffix, canonical in IMAGE_ASPECT_SUFFIXES:
        for sep in ("-", "_", " "):
            pattern = f"{sep}{suffix}"
            if lower.endswith(pattern):
                detected_aspect = canonical
                raw = raw[:-len(pattern)].strip()
                lower = raw.lower()
                break
        if detected_aspect:
            break

    # 3. 检查思考等级后缀，例如 "-thinking-high", "-thinking-med", "-thinking-low", "-thinking-minimal"
    detected_thinking = None
    for lvl in ("minimal", "low", "medium", "med", "high"):
        for sep in ("-", "_", " "):
            for prefix in ("thinking-", "thinking_", "thinking "):
                pattern = f"{sep}{prefix}{lvl}"
                if lower.endswith(pattern):
                    detected_thinking = "med" if lvl == "medium" else lvl
                    raw = raw[:-len(pattern)].strip()
                    lower = raw.lower()
                    break
            if detected_thinking:
                break
        if detected_thinking:
            break

    if raw in IMAGE_BASE_MODELS:
        return IMAGE_BASE_MODELS[raw], detected_aspect, detected_size, detected_thinking

    for k, v in IMAGE_BASE_MODELS.items():
        if k.lower() == lower:
            return v, detected_aspect, detected_size, detected_thinking

    return None


def _aspect_from_dimensions(width: int, height: int, *, video_mode: bool = False) -> Optional[str]:
    if width <= 0 or height <= 0:
        return None

    ratio = width / height
    log_ratio = math.log(ratio)
    inferred = min(
        ASPECT_RATIO_FLOAT_MAP.items(),
        key=lambda item: abs(log_ratio - math.log(item[1])),
    )[0]

    if video_mode and inferred not in {"landscape", "portrait"}:
        return "portrait" if height > width else "landscape"
    return inferred


def _infer_aspect_ratio_from_images(
    images: Any,
    *,
    video_mode: bool = False,
) -> Optional[str]:
    if not isinstance(images, (list, tuple)):
        return None

    source_bytes = next(
        (bytes(item) for item in images if isinstance(item, (bytes, bytearray)) and item),
        None,
    )
    if not source_bytes:
        return None

    try:
        from PIL import Image, ImageOps

        with Image.open(BytesIO(source_bytes)) as image:
            normalized = ImageOps.exif_transpose(image)
            width, height = normalized.size
    except Exception as exc:
        debug_logger.log_warning(f"[MODEL_RESOLVER] 参考图尺寸解析失败，跳过自动比例跟随: {exc}")
        return None

    inferred = _aspect_from_dimensions(width, height, video_mode=video_mode)
    if inferred:
        debug_logger.log_info(
            f"[MODEL_RESOLVER] 未显式指定 aspectRatio，已按参考图尺寸自动推断: {width}x{height} -> {inferred}"
        )
    return inferred


# ──────────────────────────────────────────────
# 视频模型简化名映射
# ──────────────────────────────────────────────
VIDEO_BASE_MODELS = {
    # T2V models
    "veo_3_1_t2v_fast": {
        "landscape": "veo_3_1_t2v_fast_landscape",
        "portrait": "veo_3_1_t2v_fast_portrait",
    },
    "veo_3_1_t2v_fast_4s": {
        "landscape": "veo_3_1_t2v_fast_4s",
        "portrait": "veo_3_1_t2v_fast_portrait_4s",
    },
    "veo_3_1_t2v_fast_6s": {
        "landscape": "veo_3_1_t2v_fast_6s",
        "portrait": "veo_3_1_t2v_fast_portrait_6s",
    },
    "veo_3_1_t2v_fast_8s": {
        "landscape": "veo_3_1_t2v_fast_8s",
        "portrait": "veo_3_1_t2v_fast_portrait_8s",
    },
    "veo_3_1_t2v_fast_ultra": {
        "landscape": "veo_3_1_t2v_fast_ultra",
        "portrait": "veo_3_1_t2v_fast_portrait_ultra",
    },
    "veo_3_1_t2v_fast_ultra_relaxed": {
        "landscape": "veo_3_1_t2v_fast_ultra_relaxed",
        "portrait": "veo_3_1_t2v_fast_portrait_ultra_relaxed",
    },
    "veo_3_1_t2v": {
        "landscape": "veo_3_1_t2v_landscape",
        "portrait": "veo_3_1_t2v_portrait",
    },
    "veo_3_1_t2v_4s": {
        "landscape": "veo_3_1_t2v_4s",
        "portrait": "veo_3_1_t2v_portrait_4s",
    },
    "veo_3_1_t2v_6s": {
        "landscape": "veo_3_1_t2v_6s",
        "portrait": "veo_3_1_t2v_portrait_6s",
    },
    "veo_3_1_t2v_8s": {
        "landscape": "veo_3_1_t2v_8s",
        "portrait": "veo_3_1_t2v_portrait_8s",
    },
    "veo_3_1_t2v_4s_4k": {
        "landscape": "veo_3_1_t2v_4s_4k",
        "portrait": "veo_3_1_t2v_portrait_4s_4k",
    },
    "veo_3_1_t2v_4s_1080p": {
        "landscape": "veo_3_1_t2v_4s_1080p",
        "portrait": "veo_3_1_t2v_portrait_4s_1080p",
    },
    "veo_3_1_t2v_6s_4k": {
        "landscape": "veo_3_1_t2v_6s_4k",
        "portrait": "veo_3_1_t2v_portrait_6s_4k",
    },
    "veo_3_1_t2v_6s_1080p": {
        "landscape": "veo_3_1_t2v_6s_1080p",
        "portrait": "veo_3_1_t2v_portrait_6s_1080p",
    },
    "veo_3_1_t2v_8s_4k": {
        "landscape": "veo_3_1_t2v_8s_4k",
        "portrait": "veo_3_1_t2v_portrait_8s_4k",
    },
    "veo_3_1_t2v_8s_1080p": {
        "landscape": "veo_3_1_t2v_8s_1080p",
        "portrait": "veo_3_1_t2v_portrait_8s_1080p",
    },
    "veo_3_1_t2v_4k": {
        "landscape": "veo_3_1_t2v_4k",
        "portrait": "veo_3_1_t2v_portrait_4k",
    },
    "veo_3_1_t2v_1080p": {
        "landscape": "veo_3_1_t2v_1080p",
        "portrait": "veo_3_1_t2v_portrait_1080p",
    },
    "veo_3_1_t2v_lite": {
        "landscape": "veo_3_1_t2v_lite_landscape",
        "portrait": "veo_3_1_t2v_lite_portrait",
    },
    "veo_3_1_t2v_lite_4s": {
        "landscape": "veo_3_1_t2v_lite_4s_landscape",
        "portrait": "veo_3_1_t2v_lite_4s_portrait",
    },
    "veo_3_1_t2v_lite_6s": {
        "landscape": "veo_3_1_t2v_lite_6s_landscape",
        "portrait": "veo_3_1_t2v_lite_6s_portrait",
    },
    "veo_3_1_t2v_lite_8s": {
        "landscape": "veo_3_1_t2v_lite_8s_landscape",
        "portrait": "veo_3_1_t2v_lite_8s_portrait",
    },
    "omni": {
        "landscape": "omni",
        "portrait": "omni_portrait",
    },
    "omni_4s": {
        "landscape": "omni_4s",
        "portrait": "omni_4s_portrait",
    },
    "omni_6s": {
        "landscape": "omni_6s",
        "portrait": "omni_6s_portrait",
    },
    "omni_8s": {
        "landscape": "omni_8s",
        "portrait": "omni_8s_portrait",
    },
    "omni_10s": {
        "landscape": "omni_10s",
        "portrait": "omni_10s_portrait",
    },
    # Omni 1.2 Flash (macaron_cookie)
    "omni_1_2": {
        "landscape": "omni_1_2",
        "portrait": "omni_1_2_portrait",
    },
    "omni_1_2_360p": {
        "landscape": "omni_1_2_360p",
        "portrait": "omni_1_2_360p_portrait",
    },
    # I2V models
    "veo_3_1_i2v_s_fast_fl": {
        "landscape": "veo_3_1_i2v_s_fast_fl",
        "portrait": "veo_3_1_i2v_s_fast_portrait_fl",
    },
    "veo_3_1_i2v_s_fast_4s_fl": {
        "landscape": "veo_3_1_i2v_s_fast_4s_fl",
        "portrait": "veo_3_1_i2v_s_fast_portrait_4s_fl",
    },
    "veo_3_1_i2v_s_fast_6s_fl": {
        "landscape": "veo_3_1_i2v_s_fast_6s_fl",
        "portrait": "veo_3_1_i2v_s_fast_portrait_6s_fl",
    },
    "veo_3_1_i2v_s_fast_8s_fl": {
        "landscape": "veo_3_1_i2v_s_fast_8s_fl",
        "portrait": "veo_3_1_i2v_s_fast_portrait_8s_fl",
    },
    "veo_3_1_i2v_s_fast_ultra_fl": {
        "landscape": "veo_3_1_i2v_s_fast_ultra_fl",
        "portrait": "veo_3_1_i2v_s_fast_portrait_ultra_fl",
    },
    "veo_3_1_i2v_s_fast_ultra_relaxed": {
        "landscape": "veo_3_1_i2v_s_fast_ultra_relaxed",
        "portrait": "veo_3_1_i2v_s_fast_portrait_ultra_relaxed",
    },
    "veo_3_1_i2v_s": {
        "landscape": "veo_3_1_i2v_s_landscape",
        "portrait": "veo_3_1_i2v_s_portrait",
    },
    "veo_3_1_i2v_s_4s": {
        "landscape": "veo_3_1_i2v_s_4s",
        "portrait": "veo_3_1_i2v_s_portrait_4s",
    },
    "veo_3_1_i2v_s_6s": {
        "landscape": "veo_3_1_i2v_s_6s",
        "portrait": "veo_3_1_i2v_s_portrait_6s",
    },
    "veo_3_1_i2v_s_8s": {
        "landscape": "veo_3_1_i2v_s_8s",
        "portrait": "veo_3_1_i2v_s_portrait_8s",
    },
    "veo_3_1_i2v_s_4s_4k": {
        "landscape": "veo_3_1_i2v_s_4s_4k",
        "portrait": "veo_3_1_i2v_s_portrait_4s_4k",
    },
    "veo_3_1_i2v_s_4s_1080p": {
        "landscape": "veo_3_1_i2v_s_4s_1080p",
        "portrait": "veo_3_1_i2v_s_portrait_4s_1080p",
    },
    "veo_3_1_i2v_s_6s_4k": {
        "landscape": "veo_3_1_i2v_s_6s_4k",
        "portrait": "veo_3_1_i2v_s_portrait_6s_4k",
    },
    "veo_3_1_i2v_s_6s_1080p": {
        "landscape": "veo_3_1_i2v_s_6s_1080p",
        "portrait": "veo_3_1_i2v_s_portrait_6s_1080p",
    },
    "veo_3_1_i2v_s_8s_4k": {
        "landscape": "veo_3_1_i2v_s_8s_4k",
        "portrait": "veo_3_1_i2v_s_portrait_8s_4k",
    },
    "veo_3_1_i2v_s_8s_1080p": {
        "landscape": "veo_3_1_i2v_s_8s_1080p",
        "portrait": "veo_3_1_i2v_s_portrait_8s_1080p",
    },
    "veo_3_1_i2v_s_4k": {
        "landscape": "veo_3_1_i2v_s_4k",
        "portrait": "veo_3_1_i2v_s_portrait_4k",
    },
    "veo_3_1_i2v_s_1080p": {
        "landscape": "veo_3_1_i2v_s_1080p",
        "portrait": "veo_3_1_i2v_s_portrait_1080p",
    },
    "veo_3_1_i2v_lite": {
        "landscape": "veo_3_1_i2v_lite_landscape",
        "portrait": "veo_3_1_i2v_lite_portrait",
    },
    "veo_3_1_i2v_lite_4s": {
        "landscape": "veo_3_1_i2v_lite_4s_landscape",
        "portrait": "veo_3_1_i2v_lite_4s_portrait",
    },
    "veo_3_1_i2v_lite_6s": {
        "landscape": "veo_3_1_i2v_lite_6s_landscape",
        "portrait": "veo_3_1_i2v_lite_6s_portrait",
    },
    "veo_3_1_i2v_lite_8s": {
        "landscape": "veo_3_1_i2v_lite_8s_landscape",
        "portrait": "veo_3_1_i2v_lite_8s_portrait",
    },
    "veo_3_1_interpolation_lite": {
        "landscape": "veo_3_1_interpolation_lite_landscape",
        "portrait": "veo_3_1_interpolation_lite_portrait",
    },
    "veo_3_1_interpolation_lite_4s": {
        "landscape": "veo_3_1_interpolation_lite_4s_landscape",
        "portrait": "veo_3_1_interpolation_lite_4s_portrait",
    },
    "veo_3_1_interpolation_lite_6s": {
        "landscape": "veo_3_1_interpolation_lite_6s_landscape",
        "portrait": "veo_3_1_interpolation_lite_6s_portrait",
    },
    "veo_3_1_interpolation_lite_8s": {
        "landscape": "veo_3_1_interpolation_lite_8s_landscape",
        "portrait": "veo_3_1_interpolation_lite_8s_portrait",
    },
    # R2V models
    "veo_3_1_r2v_fast": {
        "landscape": "veo_3_1_r2v_fast",
        "portrait": "veo_3_1_r2v_fast_portrait",
    },
    "veo_3_1_r2v_fast_8s": {
        "landscape": "veo_3_1_r2v_fast_8s",
        "portrait": "veo_3_1_r2v_fast_portrait_8s",
    },
    "veo_3_1_r2v_fast_ultra": {
        "landscape": "veo_3_1_r2v_fast_ultra",
        "portrait": "veo_3_1_r2v_fast_portrait_ultra",
    },
    "veo_3_1_r2v_fast_ultra_8s": {
        "landscape": "veo_3_1_r2v_fast_ultra_8s",
        "portrait": "veo_3_1_r2v_fast_portrait_ultra_8s",
    },
    "veo_3_1_r2v_fast_ultra_relaxed": {
        "landscape": "veo_3_1_r2v_fast_ultra_relaxed",
        "portrait": "veo_3_1_r2v_fast_portrait_ultra_relaxed",
    },
    "veo_3_1_r2v_fast_ultra_relaxed_8s": {
        "landscape": "veo_3_1_r2v_fast_ultra_relaxed_8s",
        "portrait": "veo_3_1_r2v_fast_portrait_ultra_relaxed_8s",
    },
    # Extend models (视频续写)
    "veo_3_1_extend": {
        "landscape": "veo_3_1_extend",
        "portrait": "veo_3_1_extend_portrait",
    },
}

for _d in range(3, 16):
    VIDEO_BASE_MODELS[f"omni_1_2_{_d}s"] = {
        "landscape": f"omni_1_2_{_d}s",
        "portrait": f"omni_1_2_{_d}s_portrait",
    }
    VIDEO_BASE_MODELS[f"omni_1_2_360p_{_d}s"] = {
        "landscape": f"omni_1_2_360p_{_d}s",
        "portrait": f"omni_1_2_360p_{_d}s_portrait",
    }


FRIENDLY_VIDEO_ALIASES = {
    # Text to video
    "veo": "veo_3_1_t2v",
    "veo-fast": "veo_3_1_t2v_fast",
    "veo-lite": "veo_3_1_t2v_lite",
    "Omni Flash": "omni_1_2",
    "Omni 1.1 Flash": "omni",
    "Omni 1.2 Flash": "omni_1_2",
    "Omni 1.2": "omni_1_2",
    "omni-1.2-flash": "omni_1_2",
    "omni-1.2": "omni_1_2",
    "omni1.2": "omni_1_2",
    "omni_1.2": "omni_1_2",
    "Veo 3.1 - Quality": "veo_3_1_t2v",
    "Veo 3.1 - Fast": "veo_3_1_t2v_fast",
    "Veo 3.1 - Lite": "veo_3_1_t2v_lite",
    "veo-ultra": "veo_3_1_t2v_fast_ultra",
    "veo-relaxed": "veo_3_1_t2v_fast_ultra_relaxed",
    # Image to video / first-last-frame video
    "veo-i2v": "veo_3_1_i2v_s",
    "veo-i2v-fast": "veo_3_1_i2v_s_fast_fl",
    "veo-i2v-lite": "veo_3_1_i2v_lite",
    "veo-interpolate": "veo_3_1_interpolation_lite",
    "veo-i2v-ultra": "veo_3_1_i2v_s_fast_ultra_fl",
    "veo-i2v-relaxed": "veo_3_1_i2v_s_fast_ultra_relaxed",
    # Reference images to video / extend
    "veo-r2v": "veo_3_1_r2v_fast",
    "veo-r2v-ultra": "veo_3_1_r2v_fast_ultra",
    "veo-r2v-relaxed": "veo_3_1_r2v_fast_ultra_relaxed",
    "veo-extend": "veo_3_1_extend",
}

for _d in range(3, 16):
    FRIENDLY_VIDEO_ALIASES[f"omni-1.2-flash-{_d}s"] = f"omni_1_2_{_d}s"
    FRIENDLY_VIDEO_ALIASES[f"omni-1.2-{_d}s"] = f"omni_1_2_{_d}s"
    FRIENDLY_VIDEO_ALIASES[f"omni-1.2-flash-360p-{_d}s"] = f"omni_1_2_360p_{_d}s"
    FRIENDLY_VIDEO_ALIASES[f"omni-1.2-360p-{_d}s"] = f"omni_1_2_360p_{_d}s"

VIDEO_ALIAS_DISPLAY_NAMES = {
    "veo": "Veo 3.1 Quality T2V",
    "veo-fast": "Veo 3.1 Fast T2V",
    "veo-lite": "Veo 3.1 Lite T2V",
    "Omni Flash": "Omni 1.2 Flash",
    "Omni 1.1 Flash": "Omni 1.1 Flash",
    "Omni 1.2 Flash": "Omni 1.2 Flash",
    "omni-1.2-flash": "Omni 1.2 Flash",
    "omni-1.2": "Omni 1.2 Flash",
    "Veo 3.1 - Quality": "Veo 3.1 - Quality",
    "Veo 3.1 - Fast": "Veo 3.1 - Fast",
    "Veo 3.1 - Lite": "Veo 3.1 - Lite",
    "veo-ultra": "Veo 3.1 Fast Ultra T2V",
    "veo-relaxed": "Veo 3.1 Fast Ultra Relaxed T2V",
    "veo-i2v": "Veo 3.1 I2V",
    "veo-i2v-fast": "Veo 3.1 Fast I2V",
    "veo-i2v-lite": "Veo 3.1 Lite I2V",
    "veo-interpolate": "Veo 3.1 First/Last Frame Lite",
    "veo-i2v-ultra": "Veo 3.1 Fast Ultra I2V",
    "veo-i2v-relaxed": "Veo 3.1 Fast Ultra Relaxed I2V",
    "veo-r2v": "Veo 3.1 R2V",
    "veo-r2v-ultra": "Veo 3.1 R2V Ultra",
    "veo-r2v-relaxed": "Veo 3.1 R2V Ultra Relaxed",
    "veo-extend": "Veo 3.1 Extend",
}

VIDEO_ALIASES_ALLOW_DURATION = {
    "Omni Flash",
    "Omni 1.1 Flash",
    "Omni 1.2 Flash",
    "Omni 1.2",
    "omni-1.2-flash",
    "omni-1.2",
    "omni1.2",
    "omni_1_2",
    "omni",
    "omni-flash",
    "veo",
    "veo-fast",
    "veo-lite",
    "veo-i2v",
    "veo-i2v-fast",
    "veo-i2v-lite",
    "veo-interpolate",
    "veo-r2v",
    "veo-r2v-ultra",
    "veo-r2v-relaxed",
}


def _extract_generation_params(request, raw_request=None) -> Tuple[Optional[str], Optional[str], Optional[int]]:
    """从请求中提取 aspectRatio、imageSize 和 durationSeconds 参数。

    优先级：
    1. request.generationConfig / generation_config 下的 imageConfig / image_config (Gemini 官方标准)
    2. request 顶层 imageConfig / image_config
    3. extra fields 中的 generationConfig / generation_config (extra_body 透传)
    4. OpenAI 风格字段（size / quality）兼容：可在 generationConfig/imageConfig 或顶层 extra 中出现
    5. raw_request 中的 query_params 兼容

    Returns:
        (aspect_ratio, image_size, duration_seconds) 归一化后的值
    """
    def _normalize_str(value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return str(value)
        if not isinstance(value, str):
            return None
        text = value.strip()
        return text if text else None

    def _read_value(obj: Any, *keys: str) -> Any:
        if obj is None:
            return None
        if isinstance(obj, dict):
            for key in keys:
                if key in obj and obj.get(key) is not None:
                    return obj.get(key)
            return None

        for key in keys:
            if hasattr(obj, key):
                value = getattr(obj, key, None)
                if value is not None:
                    return value

        extra = getattr(obj, "__pydantic_extra__", None) or {}
        for key in keys:
            if key in extra and extra.get(key) is not None:
                return extra.get(key)
        return None

    def _normalize_aspect_ratio(value: Any) -> Optional[str]:
        raw = _normalize_str(value)
        if not raw:
            return None

        token = (
            raw.replace("：", ":")
            .replace("/", ":")
            .replace("x", ":")
            .replace("X", ":")
            .replace(" ", "")
            .strip()
        )

        mapped = ASPECT_RATIO_MAP.get(token)
        if mapped:
            return mapped
        mapped = ASPECT_RATIO_MAP.get(token.lower())
        if mapped:
            return mapped
        mapped = ASPECT_RATIO_MAP.get(token.upper())
        if mapped:
            return mapped
        return token

    def _normalize_image_size(value: Any) -> Optional[str]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            val = int(value)
            if val >= 3000:
                return "4k"
            elif val >= 1500:
                return "2k"
            elif val >= 500:
                return "1k"
            return None

        raw = _normalize_str(value)
        if not raw:
            return None

        token = raw.replace(" ", "").strip()
        mapped = IMAGE_SIZE_MAP.get(token)
        if mapped is not None:
            return mapped or None
        mapped = IMAGE_SIZE_MAP.get(token.lower())
        if mapped is not None:
            return mapped or None
        mapped = IMAGE_SIZE_MAP.get(token.upper())
        if mapped is not None:
            return mapped or None

        lower = token.lower()
        if "360p" in lower or "360" in lower:
            return "360p"
        if "720p" in lower or "720" in lower:
            return "720p"
        if "4k" in lower or "4096" in lower or "ultra" in lower or "high" in lower or "hd" in lower:
            return "4k"
        if "2k" in lower or "2048" in lower or "1440p" in lower or "medium" in lower:
            return "2k"
        if "1080p" in lower:
            return "1080p"
        if "1k" in lower or "1024" in lower or "standard" in lower or "low" in lower:
            return "1k"

        nums = re.findall(r"\d+", lower)
        if nums:
            max_num = max(int(n) for n in nums)
            if max_num >= 3000:
                return "4k"
            elif max_num >= 1500:
                return "2k"
            elif max_num >= 500:
                return "1k"

        return lower

    def _normalize_duration(value: Any) -> Optional[int]:
        if value is None:
            return None
        if isinstance(value, (int, float)):
            duration = int(value)
        elif isinstance(value, str):
            token = value.strip().lower().replace("秒", "s").replace("seconds", "s").replace("second", "s")
            if token.endswith("s"):
                token = token[:-1]
            if not token.isdigit():
                return None
            duration = int(token)
        else:
            return None

        return duration if 3 <= duration <= 15 else None

    def _normalize_thinking_level(value: Any) -> Optional[str]:
        raw = _normalize_str(value)
        if not raw:
            return None
        token = raw.lower().replace("thinking", "").replace("_", "").replace("-", "").strip()
        if token in ("low", "2", "低"):
            return "low"
        if token in ("med", "medium", "3", "中"):
            return "med"
        if token in ("high", "4", "高"):
            return "high"
        if token in ("minimal", "min", "1", "最低", "off"):
            return "minimal"
        return None

    def _aspect_from_openai_size(value: Any) -> Optional[str]:
        raw = _normalize_str(value)
        if not raw:
            return None

        match = OPENAI_IMAGE_SIZE_RE.match(raw)
        if not match:
            return None

        try:
            width = int(match.group("w"))
            height = int(match.group("h"))
        except Exception:
            return None

        return _aspect_from_dimensions(width, height)

    def _image_size_from_openai_quality(value: Any) -> Optional[str]:
        raw = _normalize_str(value)
        if not raw:
            return None

        token = raw.strip().lower()
        if token in IMAGE_SIZE_MAP:
            return _normalize_image_size(token)

        mapped = OPENAI_QUALITY_MAP.get(token)
        if mapped:
            return mapped
        return _normalize_image_size(token)

    def _apply_image_config(image_config: Any, aspect_ratio: Optional[str], image_size: Optional[str]) -> Tuple[Optional[str], Optional[str]]:
        if not aspect_ratio:
            aspect_ratio = _normalize_aspect_ratio(
                _read_value(image_config, "aspectRatio", "aspect_ratio", "aspect")
            )
        if not image_size:
            image_size = _normalize_image_size(
                _read_value(image_config, "imageSize", "image_size", "resolution")
            )

        # 检查 size 字段（可能包含 2k/4k，或 1024x1792）
        size_val = _read_value(image_config, "size")
        if not aspect_ratio and size_val:
            aspect_ratio = _aspect_from_openai_size(size_val)
        if not image_size and size_val:
            image_size = _normalize_image_size(size_val)

        quality_size = _image_size_from_openai_quality(
            _read_value(image_config, "quality", "imageQuality", "image_quality")
        )
        if quality_size in ("4k", "2k") or not image_size:
            if quality_size:
                image_size = quality_size

        return aspect_ratio, image_size

    aspect_ratio: Optional[str] = None
    image_size: Optional[str] = None
    duration_seconds: Optional[int] = None
    thinking_level: Optional[str] = None

    # 1) 从 request.generationConfig 或 generation_config 解析
    gen_config = getattr(request, "generationConfig", None) or getattr(request, "generation_config", None)
    if gen_config is None and hasattr(request, "__pydantic_extra__"):
        extra = request.__pydantic_extra__ or {}
        gen_config = extra.get("generationConfig") or extra.get("generation_config")

    if gen_config is not None:
        image_config = _read_value(gen_config, "imageConfig", "image_config")
        if image_config is not None:
            aspect_ratio, image_size = _apply_image_config(
                image_config, aspect_ratio, image_size
            )

        thinking_cfg = _read_value(gen_config, "thinkingConfig", "thinking_config")
        if thinking_cfg is not None:
            thinking_level = _normalize_thinking_level(
                _read_value(thinking_cfg, "thinkingLevel", "thinking_level", "level")
            )
        if not thinking_level:
            thinking_level = _normalize_thinking_level(
                _read_value(gen_config, "thinkingLevel", "thinking_level")
            )

        video_cfg = _read_value(gen_config, "videoConfig", "video_config")
        if video_cfg is not None:
            if duration_seconds is None:
                duration_seconds = _normalize_duration(
                    _read_value(video_cfg, "durationSeconds", "duration_seconds", "duration")
                )
            if not image_size:
                image_size = _normalize_image_size(
                    _read_value(video_cfg, "resolution", "imageSize", "image_size")
                )
            if not aspect_ratio:
                aspect_ratio = _normalize_aspect_ratio(
                    _read_value(video_cfg, "aspectRatio", "aspect_ratio")
                )

        # 字段直接在 generationConfig 顶层
        if not aspect_ratio:
            aspect_ratio = _normalize_aspect_ratio(
                _read_value(gen_config, "aspectRatio", "aspect_ratio")
            )
        if not image_size:
            image_size = _normalize_image_size(
                _read_value(gen_config, "imageSize", "image_size", "resolution")
            )
        if duration_seconds is None:
            duration_seconds = _normalize_duration(
                _read_value(gen_config, "durationSeconds", "duration_seconds", "duration")
            )

        size_val = _read_value(gen_config, "size")
        if not aspect_ratio and size_val:
            aspect_ratio = _aspect_from_openai_size(size_val)
        if not image_size and size_val:
            image_size = _normalize_image_size(size_val)

        if not image_size:
            image_size = _image_size_from_openai_quality(_read_value(gen_config, "quality"))

    # 2) 顶层 imageConfig / thinkingConfig / videoConfig 兼容
    top_image_config = getattr(request, "imageConfig", None) or getattr(request, "image_config", None)
    if top_image_config is None and hasattr(request, "__pydantic_extra__"):
        extra = request.__pydantic_extra__ or {}
        top_image_config = extra.get("imageConfig") or extra.get("image_config")
    if top_image_config is not None:
        aspect_ratio, image_size = _apply_image_config(top_image_config, aspect_ratio, image_size)

    top_thinking_cfg = getattr(request, "thinkingConfig", None) or getattr(request, "thinking_config", None)
    if top_thinking_cfg is None and hasattr(request, "__pydantic_extra__"):
        extra = request.__pydantic_extra__ or {}
        top_thinking_cfg = extra.get("thinkingConfig") or extra.get("thinking_config")
    if top_thinking_cfg is not None and not thinking_level:
        thinking_level = _normalize_thinking_level(
            _read_value(top_thinking_cfg, "thinkingLevel", "thinking_level", "level")
        )

    # 3) extra fields (extra_body) 中透传的 generationConfig
    if hasattr(request, "__pydantic_extra__"):
        extra = request.__pydantic_extra__ or {}
        extra_body = extra.get("extra_body") or extra.get("extraBody")
        if isinstance(extra_body, dict):
            extra_gen_config = extra_body.get("generationConfig") or extra_body.get("generation_config")
            if isinstance(extra_gen_config, dict):
                image_config_raw = (
                    extra_gen_config.get("imageConfig")
                    or extra_gen_config.get("image_config")
                    or {}
                )
                if image_config_raw:
                    aspect_ratio, image_size = _apply_image_config(
                        image_config_raw, aspect_ratio, image_size
                    )

                if thinking_level is None:
                    extra_thinking_cfg = extra_gen_config.get("thinkingConfig") or extra_gen_config.get("thinking_config")
                    if extra_thinking_cfg:
                        thinking_level = _normalize_thinking_level(
                            _read_value(extra_thinking_cfg, "thinkingLevel", "thinking_level", "level")
                        )
                    if not thinking_level:
                        thinking_level = _normalize_thinking_level(
                            extra_gen_config.get("thinkingLevel") or extra_gen_config.get("thinking_level")
                        )

                if aspect_ratio is None:
                    aspect_ratio = _normalize_aspect_ratio(
                        extra_gen_config.get("aspectRatio") or extra_gen_config.get("aspect_ratio")
                    )
                if image_size is None:
                    image_size = _normalize_image_size(
                        extra_gen_config.get("imageSize") or extra_gen_config.get("image_size") or extra_gen_config.get("resolution")
                    )
                if duration_seconds is None:
                    duration_seconds = _normalize_duration(
                        extra_gen_config.get("durationSeconds")
                        or extra_gen_config.get("duration_seconds")
                        or extra_gen_config.get("duration")
                    )
                if aspect_ratio is None:
                    aspect_ratio = _aspect_from_openai_size(extra_gen_config.get("size"))
                if image_size is None and extra_gen_config.get("size"):
                    image_size = _normalize_image_size(extra_gen_config.get("size"))
                if image_size is None:
                    image_size = _image_size_from_openai_quality(extra_gen_config.get("quality"))

    # 4) 顶层直接字段 (OpenAI 或其它客户端直传)
    target_dict = request.__pydantic_extra__ if hasattr(request, "__pydantic_extra__") and request.__pydantic_extra__ else {}
    if aspect_ratio is None:
        aspect_ratio = _aspect_from_openai_size(target_dict.get("size") or getattr(request, "size", None))
    if aspect_ratio is None:
        aspect_ratio = _normalize_aspect_ratio(
            target_dict.get("aspect_ratio") or target_dict.get("aspectRatio") or getattr(request, "aspectRatio", None) or getattr(request, "aspect_ratio", None)
        )
    if image_size is None:
        image_size = _normalize_image_size(
            target_dict.get("image_size") or target_dict.get("imageSize") or target_dict.get("resolution") or getattr(request, "imageSize", None) or getattr(request, "image_size", None)
        )
    if image_size is None:
        size_val = target_dict.get("size") or getattr(request, "size", None)
        if size_val:
            image_size = _normalize_image_size(size_val)
    quality_size = _image_size_from_openai_quality(target_dict.get("quality") or getattr(request, "quality", None))
    if quality_size in ("4k", "2k") or image_size is None:
        if quality_size:
            image_size = quality_size
    if duration_seconds is None:
        duration_seconds = _normalize_duration(
            target_dict.get("durationSeconds") or target_dict.get("duration_seconds") or target_dict.get("duration") or getattr(request, "durationSeconds", None) or getattr(request, "duration", None)
        )
    if thinking_level is None:
        thinking_level = _normalize_thinking_level(
            target_dict.get("thinking_level") or target_dict.get("thinkingLevel") or getattr(request, "thinking_level", None) or getattr(request, "thinkingLevel", None)
        )

    # 5) raw_request query params 兼容
    if raw_request is not None and hasattr(raw_request, "query_params"):
        qp = raw_request.query_params
        if aspect_ratio is None:
            aspect_ratio = _normalize_aspect_ratio(qp.get("aspectRatio") or qp.get("aspect_ratio"))
        if aspect_ratio is None and qp.get("size"):
            aspect_ratio = _aspect_from_openai_size(qp.get("size"))
        if image_size is None:
            image_size = _normalize_image_size(qp.get("imageSize") or qp.get("image_size") or qp.get("resolution"))
        if image_size is None and qp.get("size"):
            image_size = _normalize_image_size(qp.get("size"))
        if image_size is None and qp.get("quality"):
            image_size = _image_size_from_openai_quality(qp.get("quality"))
        if duration_seconds is None:
            duration_seconds = _normalize_duration(qp.get("durationSeconds") or qp.get("duration_seconds") or qp.get("duration"))
        if thinking_level is None:
            thinking_level = _normalize_thinking_level(qp.get("thinkingLevel") or qp.get("thinking_level") or qp.get("thinking"))

    return aspect_ratio, image_size, duration_seconds, thinking_level


def _count_input_images(request: Any) -> int:
    """Best-effort count of input images from OpenAI/Gemini style requests."""
    if request is None:
        return 0

    count = 0

    messages = getattr(request, "messages", None) or []
    if isinstance(messages, list):
        for message in messages:
            content = getattr(message, "content", None)
            if isinstance(message, dict):
                content = message.get("content")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and item.get("type") == "image_url":
                        count += 1

    contents = getattr(request, "contents", None) or []
    if isinstance(contents, list):
        for content in contents:
            parts = getattr(content, "parts", None)
            if isinstance(content, dict):
                parts = content.get("parts")
            if isinstance(parts, list):
                for part in parts:
                    if isinstance(part, dict):
                        if part.get("inlineData") or part.get("fileData"):
                            count += 1
                        continue
                    if getattr(part, "inlineData", None) is not None or getattr(part, "fileData", None) is not None:
                        count += 1

    direct_image = getattr(request, "image", None)
    if direct_image:
        count += 1

    return count


def _resolve_friendly_video_alias(model: str, request=None, images: Any = None) -> Optional[str]:
    if model not in FRIENDLY_VIDEO_ALIASES:
        return None

    aspect_ratio, image_size, duration_seconds, _thinking = (
        _extract_generation_params(request) if request else (None, None, None, None)
    )
    image_count = _count_input_images(request)
    if isinstance(images, (list, tuple)):
        image_count = max(image_count, len(images))

    if model in ("Omni 1.2 Flash", "Omni 1.2", "omni-1.2-flash", "omni-1.2", "omni1.2", "omni_1_2"):
        base = "omni_1_2_360p" if image_size == "360p" else "omni_1_2"
    elif model in ("Omni Flash", "omni"):
        base = "omni_1_2_360p" if image_size == "360p" else "omni_1_2"
    elif model == "Omni 1.1 Flash":
        base = "omni"
    elif model == "Veo 3.1 - Fast":
        base = "veo_3_1_t2v_fast"
        if image_count == 1:
            base = "veo_3_1_i2v_s_fast_fl"
        elif image_count == 2:
            base = "veo_3_1_i2v_s_fast_fl"
        elif image_count >= 3:
            base = "veo_3_1_r2v_fast"
    elif model == "Veo 3.1 - Lite":
        base = "veo_3_1_t2v_lite"
        if image_count == 1:
            base = "veo_3_1_i2v_lite"
        elif image_count >= 2:
            base = "veo_3_1_interpolation_lite"
    elif model == "Veo 3.1 - Quality":
        base = "veo_3_1_t2v"
        if image_count >= 1:
            base = "veo_3_1_i2v_s"
    else:
        base = FRIENDLY_VIDEO_ALIASES.get(model)

    candidate = base
    if "omni_1_2" in candidate:
        dur = duration_seconds if duration_seconds is not None else (
            15 if "15s" in model else (8 if "8s" in model else 8)
        )
        if 3 <= dur <= 15:
            duration_candidate = f"{candidate}_{dur}s"
            if duration_candidate in VIDEO_BASE_MODELS:
                candidate = duration_candidate
    elif model in VIDEO_ALIASES_ALLOW_DURATION and duration_seconds in (4, 6, 8, 10):
        if candidate.endswith("_fl"):
            duration_candidate = f"{candidate[:-3]}_{duration_seconds}s_fl"
        else:
            duration_candidate = f"{candidate}_{duration_seconds}s"
        if duration_candidate in VIDEO_BASE_MODELS:
            candidate = duration_candidate

    if image_size in ("4k", "1080p"):
        resolution_candidate = f"{candidate}_{image_size}"
        if resolution_candidate in VIDEO_BASE_MODELS:
            candidate = resolution_candidate

    return candidate


def resolve_model_name(
    model: str,
    request=None,
    model_config: Dict[str, Any] = None,
    images: Any = None,
    raw_request: Any = None,
) -> str:
    """将简化模型名 + generationConfig 参数解析为内部 MODEL_CONFIG key。

    如果 model 已经是有效的 MODEL_CONFIG key，但用户在 generationConfig 中指定了 2K/4K 等更高分辨率，
    或者改变了比例，会将其动态升级为对应的带分辨率/比例的 key。

    如果 model 是简化名（基础模型名），则根据 generationConfig 中的
    aspectRatio / imageSize 拼接出完整的内部模型名。

    Args:
        model: 请求中的模型名
        request: 请求实例（GeminiGenerateContentRequest 或 ChatCompletionRequest）
        model_config: MODEL_CONFIG 字典（用于验证解析后的模型名）
        images: 伴随的图片列表（用于推断画面宽高比）
        raw_request: 原始 FastAPI Request 实例（可选，用于读取 query_params）

    Returns:
        解析后的内部模型名
    """
    # ────── 图片模型解析 ──────
    image_model_info = _decompose_image_model(model)
    if image_model_info is not None:
        base, model_aspect, model_size, model_thinking = image_model_info
        aspect_ratio, image_size, _duration_seconds, thinking_level = (
            _extract_generation_params(request, raw_request=raw_request)
            if request or raw_request
            else (None, None, None, None)
        )
        effective_thinking = thinking_level or model_thinking

        aspect_ratio = aspect_ratio or model_aspect
        if not aspect_ratio:
            aspect_ratio = _infer_aspect_ratio_from_images(images)

        # 默认 aspect ratio
        if not aspect_ratio:
            aspect_ratio = DEFAULT_ASPECT

        # 检查支持的 aspect ratio
        supported_aspects = MODEL_SUPPORTED_ASPECTS.get(base, [])
        if aspect_ratio not in supported_aspects and supported_aspects:
            debug_logger.log_warning(
                f"[MODEL_RESOLVER] 模型 {base} 不支持 aspectRatio={aspect_ratio}，"
                f"降级到 {DEFAULT_ASPECT}"
            )
            aspect_ratio = DEFAULT_ASPECT

        # 拼接基础模型+思考等级+方向
        if base == "nano-banana-3" and effective_thinking:
            normalized_nb3_thinking = "low" if effective_thinking == "minimal" else effective_thinking
            resolved = f"{base}-thinking-{normalized_nb3_thinking}-{aspect_ratio}"
        elif base == "gemini-3.1-flash-image" and effective_thinking:
            resolved = f"{base}-thinking-{effective_thinking}-{aspect_ratio}"
        else:
            resolved = f"{base}-{aspect_ratio}"

        # 确定最终 imageSize (优先使用请求参数显式指定的，其次是模型自带的)
        final_size = image_size or model_size
        if final_size and final_size != "1k":
            supported_sizes = MODEL_SUPPORTED_SIZES.get(base, [])
            if final_size in supported_sizes:
                resolved = f"{resolved}-{final_size}"
            else:
                debug_logger.log_warning(
                    f"[MODEL_RESOLVER] 模型 {base} 不支持 imageSize={final_size}，忽略"
                )

        # 最终验证
        if model_config and resolved in model_config:
            debug_logger.log_info(
                f"[MODEL_RESOLVER] 模型名转换: {model} → {resolved} "
                f"(aspectRatio={aspect_ratio}, imageSize={final_size or 'default'}, thinking={effective_thinking or 'default'})"
            )
            return resolved

        if model_config and model in model_config:
            return model

        debug_logger.log_warning(
            f"[MODEL_RESOLVER] 解析后的模型名 {resolved} 不在 MODEL_CONFIG 中，"
            f"回退到原始模型名 {model}"
        )
        return model

    # ────── 视频模型解析 ──────
    friendly_video_alias = _resolve_friendly_video_alias(model, request, images=images)
    if friendly_video_alias:
        debug_logger.log_info(
            f"[MODEL_RESOLVER] 视频短别名转换: {model} → {friendly_video_alias}"
        )
        model = friendly_video_alias

    if model in VIDEO_BASE_MODELS:
        aspect_ratio, image_size, _duration_seconds, _thinking = (
            _extract_generation_params(request, raw_request=raw_request)
            if request or raw_request
            else (None, None, None, None)
        )

        if not aspect_ratio:
            aspect_ratio = _infer_aspect_ratio_from_images(images, video_mode=True)

        # 视频默认横屏
        if not aspect_ratio or aspect_ratio not in ("landscape", "portrait"):
            aspect_ratio = "landscape"

        if image_size in ("4k", "1080p") and f"{model}_{image_size}" in VIDEO_BASE_MODELS:
            model = f"{model}_{image_size}"

        orientation_map = VIDEO_BASE_MODELS[model]
        resolved = orientation_map.get(aspect_ratio)

        if resolved and model_config and resolved in model_config:
            debug_logger.log_info(
                f"[MODEL_RESOLVER] 视频模型名转换: {model} → {resolved} "
                f"(aspectRatio={aspect_ratio})"
            )
            return resolved

        debug_logger.log_warning(
            f"[MODEL_RESOLVER] 视频模型 {model} 解析失败 (aspect={aspect_ratio})，"
            f"使用原始模型名"
        )
        return model

    # 如果已经是有效的 MODEL_CONFIG key，直接返回
    if model_config and model in model_config:
        return model

    # 未知模型名，原样返回（由下游 MODEL_CONFIG 校验报错）
    return model


def get_base_model_aliases() -> Dict[str, str]:
    """返回所有简化模型名（别名）及其描述，用于 /v1/models 接口展示。"""
    aliases = {}

    for alias, base in IMAGE_BASE_MODELS.items():
        aspects = MODEL_SUPPORTED_ASPECTS.get(base, [])
        sizes = MODEL_SUPPORTED_SIZES.get(base, [])
        display_name = IMAGE_ALIAS_DISPLAY_NAMES.get(alias, alias)
        desc_parts = [f"{display_name}; aspects: {', '.join(aspects)}"]
        if sizes:
            desc_parts.append(f"sizes: {', '.join(sizes)}")
        aliases[alias] = f"Image generation (alias) - {'; '.join(desc_parts)}"

    for alias in VIDEO_BASE_MODELS:
        aliases[alias] = (
            "Video generation (alias) - supports landscape/portrait via generationConfig"
        )

    for alias, base in FRIENDLY_VIDEO_ALIASES.items():
        display_name = VIDEO_ALIAS_DISPLAY_NAMES.get(alias, alias)
        aliases[alias] = (
            f"Video generation (friendly alias) - {display_name}; base: {base}; "
            "supports aspectRatio landscape/portrait, durationSeconds 4/6 where available, "
            "and imageSize 1080p/4k where available"
        )

    return aliases


def get_friendly_model_aliases() -> Dict[str, str]:
    """Return the compact public model list that client apps should display."""
    aliases: Dict[str, str] = {}

    for alias in ("Nano Banana 3", "Nano Banana Pro", "Nano Banana 2.1", "Nano Banana 2 Lite", "Nano Banana 2", "Imagen 4"):
        base = IMAGE_BASE_MODELS[alias]
        aspects = MODEL_SUPPORTED_ASPECTS.get(base, [])
        sizes = MODEL_SUPPORTED_SIZES.get(base, [])
        display_name = IMAGE_ALIAS_DISPLAY_NAMES.get(alias, alias)
        desc_parts = [f"{display_name}; aspects: {', '.join(aspects)}"]
        if sizes:
            desc_parts.append(f"sizes: {', '.join(sizes)}")
        aliases[alias] = f"Image generation - {'; '.join(desc_parts)}"

    for alias in ("Omni 1.2 Flash", "omni-1.2-flash", "Omni 1.1 Flash", "Veo 3.1 - Lite", "Veo 3.1 - Fast", "Veo 3.1 - Quality"):
        base = FRIENDLY_VIDEO_ALIASES[alias]
        display_name = VIDEO_ALIAS_DISPLAY_NAMES.get(alias, alias)
        if "1.2" in alias:
            parameter_hint = "use generationConfig for aspectRatio, durationSeconds (3-15s), and resolution (720p/360p); supports 0-10 images"
        elif alias == "Omni 1.1 Flash":
            parameter_hint = "use generationConfig for aspectRatio and durationSeconds (4/6/8/10); 1/2/3+ images select first/last/reference modes"
        elif alias == "Veo 3.1 - Quality":
            parameter_hint = "use generationConfig for aspectRatio and imageSize (1080p/4k); durationSeconds is ignored"
        else:
            parameter_hint = "use generationConfig for aspectRatio; durationSeconds and imageSize are ignored"
        aliases[alias] = (
            f"Video generation - {display_name}; base: {base}; "
            f"{parameter_hint}"
        )

    return aliases
