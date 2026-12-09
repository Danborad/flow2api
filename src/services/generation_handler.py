"""Generation handler for Flow2API"""
import asyncio
import base64
from datetime import datetime, timezone
import json
import time
from pathlib import Path
from typing import Optional, AsyncGenerator, List, Dict, Any
from ..core.logger import debug_logger
from ..core.config import config
from ..core.monitoring import record_generation_result
from ..core.models import Task, RequestLog
from ..core.account_tiers import (
    PAYGATE_TIER_NOT_PAID,
    PAYGATE_TIER_ONE,
    PAYGATE_TIER_TWO,
    get_paygate_tier_label,
    get_required_paygate_tier_for_model,
    normalize_user_paygate_tier,
    supports_model_for_tier,
)
from .file_cache import FileCache
from .image_upscaler import ImageUpscaler


_IMAGE_ASPECT_ENUM_MAP = {
    "landscape": "IMAGE_ASPECT_RATIO_LANDSCAPE",
    "portrait": "IMAGE_ASPECT_RATIO_PORTRAIT",
    "square": "IMAGE_ASPECT_RATIO_SQUARE",
    "four-three": "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_THREE",
    "three-four": "IMAGE_ASPECT_RATIO_PORTRAIT_THREE_FOUR",
    "three-two": "IMAGE_ASPECT_RATIO_LANDSCAPE_THREE_TWO",
    "two-three": "IMAGE_ASPECT_RATIO_PORTRAIT_TWO_THREE",
    "five-four": "IMAGE_ASPECT_RATIO_LANDSCAPE_FIVE_FOUR",
    "four-five": "IMAGE_ASPECT_RATIO_PORTRAIT_FOUR_FIVE",
    "ultrawide": "IMAGE_ASPECT_RATIO_ULTRAWIDE",
    "four-one": "IMAGE_ASPECT_RATIO_LANDSCAPE_FOUR_ONE",
    "one-four": "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_FOUR",
    "eight-one": "IMAGE_ASPECT_RATIO_LANDSCAPE_EIGHT_ONE",
    "one-eight": "IMAGE_ASPECT_RATIO_PORTRAIT_ONE_EIGHT",
}


# Model configuration
MODEL_CONFIG = {
    # 图片生成 - IMAGEN_3_5 (Imagen 4.0)
    "imagen-4.0-generate-preview-landscape": {
        "type": "image",
        "model_name": "IMAGEN_3_5",
        "aspect_ratio": "IMAGE_ASPECT_RATIO_LANDSCAPE"
    },
    "imagen-4.0-generate-preview-portrait": {
        "type": "image",
        "model_name": "IMAGEN_3_5",
        "aspect_ratio": "IMAGE_ASPECT_RATIO_PORTRAIT"
    },

    # ========== 文生视频 (T2V - Text to Video) ==========
    # 不支持上传图片，只使用文本提示词生成

    # veo_3_1_t2v_fast_portrait (竖屏)
    # 上游模型名: veo_3_1_t2v_fast_portrait
    "veo_3_1_t2v_fast_portrait": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "use_v2_model_config": True,
    },
    # veo_3_1_t2v_fast_landscape (横屏)
    # 上游模型名: veo_3_1_t2v_fast
    "veo_3_1_t2v_fast_landscape": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "use_v2_model_config": True,
    },

    # veo_3_1_t2v_fast_ultra (横竖屏)
    "veo_3_1_t2v_fast_portrait_ultra": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "use_v2_model_config": True,
    },
    "veo_3_1_t2v_fast_ultra": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "use_v2_model_config": True,
    },

    # veo_3_1_t2v_fast_ultra_relaxed (横竖屏)
    "veo_3_1_t2v_fast_portrait_ultra_relaxed": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait_ultra_relaxed",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "use_v2_model_config": True,
    },
    "veo_3_1_t2v_fast_ultra_relaxed": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_ultra_relaxed",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "use_v2_model_config": True,
    },

    # veo_3_1_t2v (横竖屏)
    "veo_3_1_t2v_portrait": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "use_v2_model_config": True,
    },
    "veo_3_1_t2v_landscape": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "use_v2_model_config": True,
    },
    # veo_3_1_t2v_lite (横竖屏，来自 labs.google.har)
    "veo_3_1_t2v_lite_portrait": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_lite",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False
    },
    "veo_3_1_t2v_lite_landscape": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_lite",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False
    },

    # ========== 首尾帧模型 (I2V - Image to Video) ==========
    # 支持1-2张图片：1张作为首帧，2张作为首尾帧

    # veo_3_1_i2v_s_fast_fl (需要新增横竖屏)
    "veo_3_1_i2v_s_fast_portrait_fl": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_portrait_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },
    "veo_3_1_i2v_s_fast_fl": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },

    # veo_3_1_i2v_s_fast_ultra (横竖屏)
    "veo_3_1_i2v_s_fast_portrait_ultra_fl": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_portrait_ultra_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },
    "veo_3_1_i2v_s_fast_ultra_fl": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_ultra_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },

    # veo_3_1_i2v_s_fast_ultra_relaxed (需要新增横竖屏)
    "veo_3_1_i2v_s_fast_portrait_ultra_relaxed": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_portrait_ultra_relaxed",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },
    "veo_3_1_i2v_s_fast_ultra_relaxed": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_ultra_relaxed",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },

    # veo_3_1_i2v_s (需要新增横竖屏)
    "veo_3_1_i2v_s_portrait": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },
    "veo_3_1_i2v_s_landscape": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2
    },
    # veo_3_1_i2v_lite (横竖屏，仅首帧，来自 labs.google.har)
    "veo_3_1_i2v_lite_portrait": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_lite",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 1,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False
    },
    "veo_3_1_i2v_lite_landscape": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_lite",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 1,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False
    },
    # veo_3_1_interpolation_lite (横竖屏，首尾帧，来自 labs.google.har)
    "veo_3_1_interpolation_lite_portrait": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_interpolation_lite",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 2,
        "max_images": 2,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False
    },
    "veo_3_1_interpolation_lite_landscape": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_interpolation_lite",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 2,
        "max_images": 2,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False
    },

    # ========== 多图生成 (R2V - Reference Images to Video) ==========
    # 当前上游协议最多支持 3 张参考图

    # veo_3_1_r2v_fast (横竖屏)
    "veo_3_1_r2v_fast_portrait": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_portrait",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3
    },
    "veo_3_1_r2v_fast": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_landscape",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3
    },

    # veo_3_1_r2v_fast_ultra (横竖屏)
    "veo_3_1_r2v_fast_portrait_ultra": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3
    },
    "veo_3_1_r2v_fast_ultra": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_landscape_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3
    },

    # veo_3_1_r2v_fast_ultra_relaxed (横竖屏)
    "veo_3_1_r2v_fast_portrait_ultra_relaxed": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_portrait_ultra_relaxed",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3
    },
    "veo_3_1_r2v_fast_ultra_relaxed": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_landscape_ultra_relaxed",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3
    },

    # ========== 视频放大 (Video Upsampler) ==========
    # 仅 3.1 支持，需要先生成视频后再放大，可能需要 30 分钟

    # T2V 4K 放大版
    "veo_3_1_t2v_fast_portrait_4k": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },
    "veo_3_1_t2v_fast_4k": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },
    "veo_3_1_t2v_fast_portrait_ultra_4k": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },
    "veo_3_1_t2v_fast_ultra_4k": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },

    # T2V 1080P 放大版
    "veo_3_1_t2v_fast_portrait_1080p": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },
    "veo_3_1_t2v_fast_1080p": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },
    "veo_3_1_t2v_fast_portrait_ultra_1080p": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },
    "veo_3_1_t2v_fast_ultra_1080p": {
        "type": "video",
        "video_type": "t2v",
        "model_key": "veo_3_1_t2v_fast_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },

    # I2V 4K 放大版
    "veo_3_1_i2v_s_fast_portrait_ultra_fl_4k": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_portrait_ultra_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },
    "veo_3_1_i2v_s_fast_ultra_fl_4k": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_ultra_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },

    # I2V 1080P 放大版
    "veo_3_1_i2v_s_fast_portrait_ultra_fl_1080p": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_portrait_ultra_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },
    "veo_3_1_i2v_s_fast_ultra_fl_1080p": {
        "type": "video",
        "video_type": "i2v",
        "model_key": "veo_3_1_i2v_s_fast_ultra_fl",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 1,
        "max_images": 2,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },

    # R2V 4K 放大版
    "veo_3_1_r2v_fast_portrait_ultra_4k": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },
    "veo_3_1_r2v_fast_ultra_4k": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_landscape_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3,
        "upsample": {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
    },

    # R2V 1080P 放大版
    "veo_3_1_r2v_fast_portrait_ultra_1080p": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },
    "veo_3_1_r2v_fast_ultra_1080p": {
        "type": "video",
        "video_type": "r2v",
        "model_key": "veo_3_1_r2v_fast_landscape_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3,
        "upsample": {"resolution": "VIDEO_RESOLUTION_1080P", "model_key": "veo_3_1_upsampler_1080p"}
    },

    # ========== 视频续写 (Extend - Video Continuation) ==========
    # 基于已生成的视频续写7秒，最多续写20次（最长148秒）
    # 需要提供源视频的 mediaGenerationId

    # VEO 3.1 Extend (横竖屏)
    "veo_3_1_extend_portrait": {
        "type": "video",
        "video_type": "extend",
        "model_key": "veo_3_1_extend_fast_portrait_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": False,
        "requires_video_id": True,
    },
    "veo_3_1_extend": {
        "type": "video",
        "video_type": "extend",
        "model_key": "veo_3_1_extend_fast_ultra",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": False,
        "requires_video_id": True,
    },
    # ========== Gemini Omni 1.1 Flash ==========
    # 2026-05-26 实测上游真实请求：
    # - 纯文本 -> video:batchAsyncGenerateVideoText, videoModelKey=abra_t2v_8s
    # - 参考图 -> video:batchAsyncGenerateVideoReferenceImages, videoModelKey=abra_r2v_8s
    "omni": {
        "type": "video",
        "video_type": "omni",
        "model_key": "abra_t2v_8s",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False,
        "first_frame_model_key": "abra_i2v_8s",
        "start_end_model_key": "abra_i2v_8s",
        "reference_model_key": "abra_r2v_8s",
        "reference_duration": 8,
        "reference_model_display_name": "Omni 1.1 Flash",
    },
    "omni_portrait": {
        "type": "video",
        "video_type": "omni",
        "model_key": "abra_t2v_8s",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 3,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False,
        "first_frame_model_key": "abra_i2v_8s",
        "start_end_model_key": "abra_i2v_8s",
        "reference_model_key": "abra_r2v_8s",
        "reference_duration": 8,
        "reference_model_display_name": "Omni 1.1 Flash",
    },
    # ========== Gemini Omni 1.2 Flash (macaron_cookie) ==========
    "omni_1_2": {
        "type": "video",
        "video_type": "omni",
        "model_key": "macaron_cookie_t2v_8s",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_LANDSCAPE",
        "supports_images": True,
        "min_images": 0,
        "max_images": 10,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False,
        "first_frame_model_key": "macaron_cookie_i2v_8s",
        "start_end_model_key": "macaron_cookie_i2v_fl_8s",
        "reference_model_key": "macaron_cookie_r2v_8s",
        "extend_model_key": "macaron_cookie_extend_8s",
        "reference_duration": 8,
        "reference_model_display_name": "Omni 1.2 Flash",
    },
    "omni_1_2_portrait": {
        "type": "video",
        "video_type": "omni",
        "model_key": "macaron_cookie_t2v_8s",
        "aspect_ratio": "VIDEO_ASPECT_RATIO_PORTRAIT",
        "supports_images": True,
        "min_images": 0,
        "max_images": 10,
        "use_v2_model_config": True,
        "allow_tier_upgrade": False,
        "first_frame_model_key": "macaron_cookie_i2v_8s",
        "start_end_model_key": "macaron_cookie_i2v_fl_8s",
        "reference_model_key": "macaron_cookie_r2v_8s",
        "extend_model_key": "macaron_cookie_extend_8s",
        "reference_duration": 8,
        "reference_model_display_name": "Omni 1.2 Flash",
    },
}


for _duration in (4, 6, 8, 10):
    for _base_key, _new_key in (("omni", f"omni_{_duration}s"), ("omni_portrait", f"omni_{_duration}s_portrait")):
        _cfg = dict(MODEL_CONFIG[_base_key])
        _cfg["model_key"] = f"abra_t2v_{_duration}s"
        _cfg["first_frame_model_key"] = f"abra_i2v_{_duration}s"
        _cfg["start_end_model_key"] = f"abra_i2v_{_duration}s"
        _cfg["reference_model_key"] = f"abra_r2v_{_duration}s"
        _cfg["reference_duration"] = _duration
        _cfg["reference_model_display_name"] = "Omni 1.1 Flash"
        MODEL_CONFIG[_new_key] = _cfg


for _duration in range(3, 16):
    for _base_key, _aspect_name in (("omni_1_2", "landscape"), ("omni_1_2_portrait", "portrait")):
        _suffix = "_portrait" if _aspect_name == "portrait" else ""
        _fl_duration = min(10, _duration)

        # 720p 默认画质
        _cfg = dict(MODEL_CONFIG[_base_key])
        _cfg["model_key"] = f"macaron_cookie_t2v_{_duration}s"
        _cfg["first_frame_model_key"] = f"macaron_cookie_i2v_{_duration}s"
        _cfg["start_end_model_key"] = f"macaron_cookie_i2v_fl_{_fl_duration}s"
        _cfg["reference_model_key"] = f"macaron_cookie_r2v_{_duration}s"
        _cfg["extend_model_key"] = f"macaron_cookie_extend_{_fl_duration}s"
        _cfg["reference_duration"] = _duration
        _cfg["resolution"] = "720p"
        _cfg["reference_model_display_name"] = "Omni 1.2 Flash"

        MODEL_CONFIG[f"omni_1_2_{_duration}s{_suffix}"] = _cfg
        MODEL_CONFIG[f"omni-1.2-flash-{_duration}s-{_aspect_name}"] = _cfg
        if _aspect_name == "landscape":
            MODEL_CONFIG[f"omni_1_2_{_duration}s"] = _cfg
            MODEL_CONFIG[f"omni-1.2-flash-{_duration}s"] = _cfg
            MODEL_CONFIG[f"omni-1.2-{_duration}s"] = _cfg

        # 360p 省流画质
        _cfg_360p = dict(_cfg)
        _cfg_360p["model_key"] = f"macaron_cookie_t2v_{_duration}s_360p"
        _cfg_360p["first_frame_model_key"] = f"macaron_cookie_i2v_{_duration}s_360p"
        _cfg_360p["start_end_model_key"] = f"macaron_cookie_i2v_fl_{_fl_duration}s_360p"
        _cfg_360p["reference_model_key"] = f"macaron_cookie_r2v_{_duration}s_360p"
        _cfg_360p["extend_model_key"] = f"macaron_cookie_extend_{_fl_duration}s_360p"
        _cfg_360p["resolution"] = "360p"

        MODEL_CONFIG[f"omni_1_2_360p_{_duration}s{_suffix}"] = _cfg_360p
        MODEL_CONFIG[f"omni-1.2-flash-360p-{_duration}s-{_aspect_name}"] = _cfg_360p
        if _aspect_name == "landscape":
            MODEL_CONFIG[f"omni_1_2_360p_{_duration}s"] = _cfg_360p
            MODEL_CONFIG[f"omni-1.2-flash-360p-{_duration}s"] = _cfg_360p
            MODEL_CONFIG[f"omni-1.2-360p-{_duration}s"] = _cfg_360p

# Omni 1.2 默认别名
MODEL_CONFIG["omni-1.2-flash"] = MODEL_CONFIG["omni_1_2"]
MODEL_CONFIG["omni-1.2-flash-landscape"] = MODEL_CONFIG["omni_1_2"]
MODEL_CONFIG["omni-1.2-flash-portrait"] = MODEL_CONFIG["omni_1_2_portrait"]
MODEL_CONFIG["omni-1.2"] = MODEL_CONFIG["omni_1_2"]
MODEL_CONFIG["omni-1.2-landscape"] = MODEL_CONFIG["omni_1_2"]
MODEL_CONFIG["omni-1.2-portrait"] = MODEL_CONFIG["omni_1_2_portrait"]
MODEL_CONFIG["Omni 1.2 Flash"] = MODEL_CONFIG["omni_1_2"]

# 图片模型家族（全部 14 种宽高比 × 原版/2K/4K）
for _base_prefix, _upstream_model in (
    ("gemini-3.0-pro-image", "GEM_PIX_2"),
    ("gemini-3.1-flash-image", "BELUGA"),
    ("gemini-3.1-flash-lite-image", "HARBOR_SEAL"),
):
    for _aspect_slug, _aspect_enum in _IMAGE_ASPECT_ENUM_MAP.items():
        _base_key = f"{_base_prefix}-{_aspect_slug}"
        MODEL_CONFIG[_base_key] = {
            "type": "image",
            "model_name": _upstream_model,
            "aspect_ratio": _aspect_enum,
        }
        MODEL_CONFIG[f"{_base_key}-2k"] = {
            "type": "image",
            "model_name": _upstream_model,
            "aspect_ratio": _aspect_enum,
            "upsample": "UPSAMPLE_IMAGE_RESOLUTION_2K",
        }
        MODEL_CONFIG[f"{_base_key}-4k"] = {
            "type": "image",
            "model_name": _upstream_model,
            "aspect_ratio": _aspect_enum,
            "upsample": "UPSAMPLE_IMAGE_RESOLUTION_4K",
        }

# Nano Banana 3 (BELUGA_THINKING_MED / paper_volcano，支持原生 1K/2K + 14 种比例 + 思考等级)
for _aspect_slug, _aspect_enum in _IMAGE_ASPECT_ENUM_MAP.items():
    _base_key = f"nano-banana-3-{_aspect_slug}"
    MODEL_CONFIG[_base_key] = {
        "type": "image",
        "model_name": "BELUGA_THINKING_MED",
        "aspect_ratio": _aspect_enum,
        "thinking_level": "med",
        "native_image_resolution": "1k",
    }
    MODEL_CONFIG[f"{_base_key}-2k"] = {
        "type": "image",
        "model_name": "BELUGA_THINKING_MED",
        "aspect_ratio": _aspect_enum,
        "thinking_level": "med",
        "native_image_resolution": "2k",
        "upsample": "UPSAMPLE_IMAGE_RESOLUTION_2K",
    }
    MODEL_CONFIG[f"{_base_key}-4k"] = {
        "type": "image",
        "model_name": "BELUGA_THINKING_MED",
        "aspect_ratio": _aspect_enum,
        "thinking_level": "med",
        "native_image_resolution": "2k",
        "upsample": "UPSAMPLE_IMAGE_RESOLUTION_4K",
    }

# Nano Banana 3 思考等级图片模型 (low/med/high)
for _lvl in ("low", "med", "high"):
    for _aspect, _aspect_enum in _IMAGE_ASPECT_ENUM_MAP.items():
        _key = f"nano-banana-3-thinking-{_lvl}-{_aspect}"
        MODEL_CONFIG[_key] = {
            "type": "image",
            "model_name": "BELUGA_THINKING_MED",
            "aspect_ratio": _aspect_enum,
            "thinking_level": _lvl,
            "native_image_resolution": "1k",
        }
        MODEL_CONFIG[f"{_key}-2k"] = {
            "type": "image",
            "model_name": "BELUGA_THINKING_MED",
            "aspect_ratio": _aspect_enum,
            "thinking_level": _lvl,
            "native_image_resolution": "2k",
            "upsample": "UPSAMPLE_IMAGE_RESOLUTION_2K",
        }
        MODEL_CONFIG[f"{_key}-4k"] = {
            "type": "image",
            "model_name": "BELUGA_THINKING_MED",
            "aspect_ratio": _aspect_enum,
            "thinking_level": _lvl,
            "native_image_resolution": "2k",
            "upsample": "UPSAMPLE_IMAGE_RESOLUTION_4K",
        }

# Nano Banana 2.1 思考等级图片模型 (Thinking Level)
for _lvl in ("low", "med", "high", "minimal"):
    for _aspect, _aspect_enum in _IMAGE_ASPECT_ENUM_MAP.items():
        _key = f"gemini-3.1-flash-image-thinking-{_lvl}-{_aspect}"
        MODEL_CONFIG[_key] = {
            "type": "image",
            "model_name": "BELUGA",
            "aspect_ratio": _aspect_enum,
            "thinking_level": _lvl,
        }
        MODEL_CONFIG[f"{_key}-2k"] = {
            "type": "image",
            "model_name": "BELUGA",
            "aspect_ratio": _aspect_enum,
            "upsample": "UPSAMPLE_IMAGE_RESOLUTION_2K",
            "thinking_level": _lvl,
        }
        MODEL_CONFIG[f"{_key}-4k"] = {
            "type": "image",
            "model_name": "BELUGA",
            "aspect_ratio": _aspect_enum,
            "upsample": "UPSAMPLE_IMAGE_RESOLUTION_4K",
            "thinking_level": _lvl,
        }


def _estimate_video_credit_cost_for_log(model: str, model_config: Dict[str, Any]) -> int:
    """Return Flow point cost for successful video request logging."""
    if model_config.get("type") != "video":
        return 0
    model_text = f"{model} {model_config.get('model_key', '')}".lower()
    if "macaron_cookie" in model_text or "omni_1_2" in model_text or "omni-1.2" in model_text:
        duration = int(model_config.get("reference_duration") or 8)
        is_360p = "360p" in model_text or model_config.get("resolution") == "360p"
        # 360p: ~1.5 - 2 点/秒; 720p: ~3 - 4 点/秒
        return int(duration * (2 if is_360p else 3.5))
    if "veo_3_1" in model_text and "lite" in model_text:
        return 10
    if model_config.get("video_type") == "omni" or "abra_" in model_text:
        duration = int(model_config.get("reference_duration") or 8)
        return {4: 7, 6: 10, 8: 12, 10: 15}.get(duration, 12)
    return 0


def _make_t2v_config(
    model_key: str,
    aspect_ratio: str,
    *,
    use_v2_model_config: bool = False,
    allow_tier_upgrade: bool = True,
    upsample: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {
        "type": "video",
        "video_type": "t2v",
        "model_key": model_key,
        "aspect_ratio": aspect_ratio,
        "supports_images": False,
    }
    if use_v2_model_config:
        cfg["use_v2_model_config"] = True
    if not allow_tier_upgrade:
        cfg["allow_tier_upgrade"] = False
    if upsample:
        cfg["upsample"] = upsample
    return cfg


def _make_i2v_config(
    model_key: str,
    aspect_ratio: str,
    *,
    min_images: int = 1,
    max_images: int = 2,
    use_v2_model_config: bool = False,
    allow_tier_upgrade: bool = True,
    upsample: Optional[Dict[str, str]] = None,
) -> Dict[str, Any]:
    cfg: Dict[str, Any] = {
        "type": "video",
        "video_type": "i2v",
        "model_key": model_key,
        "aspect_ratio": aspect_ratio,
        "supports_images": True,
        "min_images": min_images,
        "max_images": max_images,
    }
    if use_v2_model_config:
        cfg["use_v2_model_config"] = True
    if not allow_tier_upgrade:
        cfg["allow_tier_upgrade"] = False
    if upsample:
        cfg["upsample"] = upsample
    return cfg


def _apply_veo_3_1_model_updates():
    """Keep the public aliases aligned with the current Veo 3.1 model families."""
    landscape = "VIDEO_ASPECT_RATIO_LANDSCAPE"
    portrait = "VIDEO_ASPECT_RATIO_PORTRAIT"

    def add_alias(alias: str, target: str):
        MODEL_CONFIG[alias] = dict(MODEL_CONFIG[target])

    def add_default_duration_aliases(
        base_alias: str,
        landscape_target: str,
        portrait_target: str,
        *,
        fl_suffix: bool = False,
    ):
        if fl_suffix:
            add_alias(f"{base_alias}_8s_fl", landscape_target)
            add_alias(f"{base_alias}_portrait_8s_fl", portrait_target)
            add_alias(f"{base_alias}_landscape_8s_fl", landscape_target)
            return

        add_alias(f"{base_alias}_8s", landscape_target)
        add_alias(f"{base_alias}_portrait_8s", portrait_target)
        add_alias(f"{base_alias}_landscape_8s", landscape_target)

    def add_default_duration_upsample_aliases(
        base_alias: str,
        resolution_name: str,
        landscape_target: str,
        portrait_target: str,
    ):
        add_alias(f"{base_alias}_8s_{resolution_name}", landscape_target)
        add_alias(f"{base_alias}_portrait_8s_{resolution_name}", portrait_target)
        add_alias(f"{base_alias}_landscape_8s_{resolution_name}", landscape_target)

    # Non-fast/non-lite Veo 3.1 aliases must call Quality upstream keys.
    MODEL_CONFIG["veo_3_1_t2v_landscape"].update({"model_key": "veo_3_1_t2v"})
    MODEL_CONFIG["veo_3_1_t2v_portrait"].update({"model_key": "veo_3_1_t2v_portrait"})
    MODEL_CONFIG["veo_3_1_i2v_s_landscape"].update({"model_key": "veo_3_1_i2v_s_fl"})
    MODEL_CONFIG["veo_3_1_i2v_s_portrait"].update({"model_key": "veo_3_1_i2v_s_portrait_fl"})
    MODEL_CONFIG["veo_3_1_extend"].update({"model_key": "veo_3_1_extend_landscape"})
    MODEL_CONFIG["veo_3_1_extend_portrait"].update({"model_key": "veo_3_1_extend_portrait"})

    for seconds in (4, 6):
        suffix = f"{seconds}s"

        # T2V duration variants.
        MODEL_CONFIG[f"veo_3_1_t2v_fast_{suffix}"] = _make_t2v_config(
            f"veo_3_1_t2v_fast_{suffix}", landscape
        )
        MODEL_CONFIG[f"veo_3_1_t2v_fast_portrait_{suffix}"] = _make_t2v_config(
            f"veo_3_1_t2v_fast_{suffix}", portrait
        )
        MODEL_CONFIG[f"veo_3_1_t2v_lite_{suffix}_landscape"] = _make_t2v_config(
            f"veo_3_1_t2v_lite_{suffix}",
            landscape,
            use_v2_model_config=True,
            allow_tier_upgrade=False,
        )
        MODEL_CONFIG[f"veo_3_1_t2v_lite_{suffix}_portrait"] = _make_t2v_config(
            f"veo_3_1_t2v_lite_{suffix}",
            portrait,
            use_v2_model_config=True,
            allow_tier_upgrade=False,
        )
        MODEL_CONFIG[f"veo_3_1_t2v_{suffix}"] = _make_t2v_config(
            f"veo_3_1_t2v_quality_{suffix}", landscape
        )
        MODEL_CONFIG[f"veo_3_1_t2v_portrait_{suffix}"] = _make_t2v_config(
            f"veo_3_1_t2v_quality_{suffix}", portrait
        )

        # I2V duration variants. FL keys are used for 2 images; the single-image path strips "_fl".
        MODEL_CONFIG[f"veo_3_1_i2v_s_fast_{suffix}_fl"] = _make_i2v_config(
            f"veo_3_1_i2v_s_fast_{suffix}_fl", landscape
        )
        MODEL_CONFIG[f"veo_3_1_i2v_s_fast_portrait_{suffix}_fl"] = _make_i2v_config(
            f"veo_3_1_i2v_s_fast_{suffix}_fl", portrait
        )
        MODEL_CONFIG[f"veo_3_1_i2v_lite_{suffix}_landscape"] = _make_i2v_config(
            f"veo_3_1_i2v_s_lite_{suffix}",
            landscape,
            min_images=1,
            max_images=1,
            use_v2_model_config=True,
            allow_tier_upgrade=False,
        )
        MODEL_CONFIG[f"veo_3_1_i2v_lite_{suffix}_portrait"] = _make_i2v_config(
            f"veo_3_1_i2v_s_lite_{suffix}",
            portrait,
            min_images=1,
            max_images=1,
            use_v2_model_config=True,
            allow_tier_upgrade=False,
        )
        MODEL_CONFIG[f"veo_3_1_interpolation_lite_{suffix}_landscape"] = _make_i2v_config(
            f"veo_3_1_i2v_s_lite_{suffix}_fl",
            landscape,
            min_images=2,
            max_images=2,
            use_v2_model_config=True,
            allow_tier_upgrade=False,
        )
        MODEL_CONFIG[f"veo_3_1_interpolation_lite_{suffix}_portrait"] = _make_i2v_config(
            f"veo_3_1_i2v_s_lite_{suffix}_fl",
            portrait,
            min_images=2,
            max_images=2,
            use_v2_model_config=True,
            allow_tier_upgrade=False,
        )
        MODEL_CONFIG[f"veo_3_1_i2v_s_{suffix}"] = _make_i2v_config(
            f"veo_3_1_i2v_s_quality_{suffix}_fl", landscape
        )
        MODEL_CONFIG[f"veo_3_1_i2v_s_portrait_{suffix}"] = _make_i2v_config(
            f"veo_3_1_i2v_s_quality_{suffix}_fl", portrait
        )

        for resolution_name, resolution, upsampler_model_key in (
            ("4k", "VIDEO_RESOLUTION_4K", "veo_3_1_upsampler_4k"),
            ("1080p", "VIDEO_RESOLUTION_1080P", "veo_3_1_upsampler_1080p"),
        ):
            upsample = {"resolution": resolution, "model_key": upsampler_model_key}
            MODEL_CONFIG[f"veo_3_1_t2v_{suffix}_{resolution_name}"] = _make_t2v_config(
                f"veo_3_1_t2v_quality_{suffix}", landscape, upsample=upsample
            )
            MODEL_CONFIG[f"veo_3_1_t2v_portrait_{suffix}_{resolution_name}"] = _make_t2v_config(
                f"veo_3_1_t2v_quality_{suffix}", portrait, upsample=upsample
            )
            MODEL_CONFIG[f"veo_3_1_i2v_s_{suffix}_{resolution_name}"] = _make_i2v_config(
                f"veo_3_1_i2v_s_quality_{suffix}_fl", landscape, upsample=upsample
            )
            MODEL_CONFIG[f"veo_3_1_i2v_s_portrait_{suffix}_{resolution_name}"] = _make_i2v_config(
                f"veo_3_1_i2v_s_quality_{suffix}_fl", portrait, upsample=upsample
            )

    for resolution_name, resolution, upsampler_model_key in (
        ("4k", "VIDEO_RESOLUTION_4K", "veo_3_1_upsampler_4k"),
        ("1080p", "VIDEO_RESOLUTION_1080P", "veo_3_1_upsampler_1080p"),
    ):
        upsample = {"resolution": resolution, "model_key": upsampler_model_key}
        MODEL_CONFIG[f"veo_3_1_t2v_{resolution_name}"] = _make_t2v_config(
            "veo_3_1_t2v", landscape, upsample=upsample
        )
        MODEL_CONFIG[f"veo_3_1_t2v_portrait_{resolution_name}"] = _make_t2v_config(
            "veo_3_1_t2v_portrait", portrait, upsample=upsample
        )
        MODEL_CONFIG[f"veo_3_1_i2v_s_{resolution_name}"] = _make_i2v_config(
            "veo_3_1_i2v_s_fl", landscape, upsample=upsample
        )
        MODEL_CONFIG[f"veo_3_1_i2v_s_portrait_{resolution_name}"] = _make_i2v_config(
            "veo_3_1_i2v_s_portrait_fl", portrait, upsample=upsample
        )

    for seconds in (4, 6):
        suffix = f"{seconds}s"

        # Explicit landscape names for /v1/models; short landscape names remain compatible.
        add_alias(f"veo_3_1_t2v_fast_landscape_{suffix}", f"veo_3_1_t2v_fast_{suffix}")
        add_alias(f"veo_3_1_t2v_landscape_{suffix}", f"veo_3_1_t2v_{suffix}")
        add_alias(f"veo_3_1_i2v_s_fast_landscape_{suffix}_fl", f"veo_3_1_i2v_s_fast_{suffix}_fl")
        add_alias(f"veo_3_1_i2v_s_landscape_{suffix}", f"veo_3_1_i2v_s_{suffix}")

        add_alias(f"veo_3_1_t2v_lite_landscape_{suffix}", f"veo_3_1_t2v_lite_{suffix}_landscape")
        add_alias(f"veo_3_1_t2v_lite_portrait_{suffix}", f"veo_3_1_t2v_lite_{suffix}_portrait")
        add_alias(f"veo_3_1_i2v_lite_landscape_{suffix}", f"veo_3_1_i2v_lite_{suffix}_landscape")
        add_alias(f"veo_3_1_i2v_lite_portrait_{suffix}", f"veo_3_1_i2v_lite_{suffix}_portrait")
        add_alias(
            f"veo_3_1_interpolation_lite_landscape_{suffix}",
            f"veo_3_1_interpolation_lite_{suffix}_landscape",
        )
        add_alias(
            f"veo_3_1_interpolation_lite_portrait_{suffix}",
            f"veo_3_1_interpolation_lite_{suffix}_portrait",
        )

        for resolution_name in ("4k", "1080p"):
            add_alias(
                f"veo_3_1_t2v_landscape_{suffix}_{resolution_name}",
                f"veo_3_1_t2v_{suffix}_{resolution_name}",
            )
            add_alias(
                f"veo_3_1_i2v_s_landscape_{suffix}_{resolution_name}",
                f"veo_3_1_i2v_s_{suffix}_{resolution_name}",
            )

    for resolution_name in ("4k", "1080p"):
        add_alias(f"veo_3_1_t2v_landscape_{resolution_name}", f"veo_3_1_t2v_{resolution_name}")
        add_alias(f"veo_3_1_i2v_s_landscape_{resolution_name}", f"veo_3_1_i2v_s_{resolution_name}")

    add_alias("veo_3_1_r2v_fast_landscape", "veo_3_1_r2v_fast")
    add_alias("veo_3_1_r2v_fast_landscape_ultra", "veo_3_1_r2v_fast_ultra")
    add_alias("veo_3_1_r2v_fast_landscape_ultra_relaxed", "veo_3_1_r2v_fast_ultra_relaxed")
    add_alias("veo_3_1_r2v_fast_landscape_ultra_4k", "veo_3_1_r2v_fast_ultra_4k")
    add_alias("veo_3_1_r2v_fast_landscape_ultra_1080p", "veo_3_1_r2v_fast_ultra_1080p")

    add_default_duration_aliases(
        "veo_3_1_t2v_fast",
        "veo_3_1_t2v_fast_landscape",
        "veo_3_1_t2v_fast_portrait",
    )
    add_default_duration_aliases(
        "veo_3_1_t2v",
        "veo_3_1_t2v_landscape",
        "veo_3_1_t2v_portrait",
    )
    add_default_duration_aliases(
        "veo_3_1_i2v_s_fast",
        "veo_3_1_i2v_s_fast_fl",
        "veo_3_1_i2v_s_fast_portrait_fl",
        fl_suffix=True,
    )
    add_default_duration_aliases(
        "veo_3_1_i2v_s",
        "veo_3_1_i2v_s_landscape",
        "veo_3_1_i2v_s_portrait",
    )
    add_default_duration_aliases(
        "veo_3_1_r2v_fast",
        "veo_3_1_r2v_fast",
        "veo_3_1_r2v_fast_portrait",
    )
    add_alias("veo_3_1_r2v_fast_ultra_8s", "veo_3_1_r2v_fast_ultra")
    add_alias("veo_3_1_r2v_fast_portrait_ultra_8s", "veo_3_1_r2v_fast_portrait_ultra")
    add_alias("veo_3_1_r2v_fast_landscape_ultra_8s", "veo_3_1_r2v_fast_ultra")
    add_alias(
        "veo_3_1_r2v_fast_ultra_relaxed_8s",
        "veo_3_1_r2v_fast_ultra_relaxed",
    )
    add_alias(
        "veo_3_1_r2v_fast_portrait_ultra_relaxed_8s",
        "veo_3_1_r2v_fast_portrait_ultra_relaxed",
    )
    add_alias(
        "veo_3_1_r2v_fast_landscape_ultra_relaxed_8s",
        "veo_3_1_r2v_fast_ultra_relaxed",
    )

    add_alias("veo_3_1_t2v_lite_8s_landscape", "veo_3_1_t2v_lite_landscape")
    add_alias("veo_3_1_t2v_lite_8s_portrait", "veo_3_1_t2v_lite_portrait")
    add_alias("veo_3_1_t2v_lite_landscape_8s", "veo_3_1_t2v_lite_landscape")
    add_alias("veo_3_1_t2v_lite_portrait_8s", "veo_3_1_t2v_lite_portrait")
    add_alias("veo_3_1_i2v_lite_8s_landscape", "veo_3_1_i2v_lite_landscape")
    add_alias("veo_3_1_i2v_lite_8s_portrait", "veo_3_1_i2v_lite_portrait")
    add_alias("veo_3_1_i2v_lite_landscape_8s", "veo_3_1_i2v_lite_landscape")
    add_alias("veo_3_1_i2v_lite_portrait_8s", "veo_3_1_i2v_lite_portrait")
    add_alias(
        "veo_3_1_interpolation_lite_8s_landscape",
        "veo_3_1_interpolation_lite_landscape",
    )
    add_alias(
        "veo_3_1_interpolation_lite_8s_portrait",
        "veo_3_1_interpolation_lite_portrait",
    )
    add_alias(
        "veo_3_1_interpolation_lite_landscape_8s",
        "veo_3_1_interpolation_lite_landscape",
    )
    add_alias(
        "veo_3_1_interpolation_lite_portrait_8s",
        "veo_3_1_interpolation_lite_portrait",
    )

    for resolution_name in ("4k", "1080p"):
        add_default_duration_upsample_aliases(
            "veo_3_1_t2v",
            resolution_name,
            f"veo_3_1_t2v_{resolution_name}",
            f"veo_3_1_t2v_portrait_{resolution_name}",
        )
        add_default_duration_upsample_aliases(
            "veo_3_1_i2v_s",
            resolution_name,
            f"veo_3_1_i2v_s_{resolution_name}",
            f"veo_3_1_i2v_s_portrait_{resolution_name}",
        )


_apply_veo_3_1_model_updates()


def _known_video_model_keys() -> set[str]:
    return {
        cfg["model_key"]
        for cfg in MODEL_CONFIG.values()
        if cfg.get("type") == "video" and cfg.get("model_key")
    }


def _resolve_tier_two_model_key(model_key: str) -> str:
    """Only upgrade to an ultra key when that exact upstream key is known valid."""
    if "ultra" in model_key:
        return model_key
    if "_fl" in model_key:
        candidate = model_key.replace("_fl", "_ultra_fl")
    else:
        candidate = model_key + "_ultra"
    return candidate if candidate in _known_video_model_keys() else model_key


class GenerationHandler:
    """统一生成处理器"""

    def __init__(self, flow_client, token_manager, load_balancer, db, concurrency_manager, proxy_manager):
        cache_dir = Path(__file__).resolve().parents[2] / "tmp"
        self.flow_client = flow_client
        self.token_manager = token_manager
        self.load_balancer = load_balancer
        self.db = db
        self.concurrency_manager = concurrency_manager
        self.file_cache = FileCache(
            cache_dir=str(cache_dir),
            default_timeout=config.cache_timeout,
            proxy_manager=proxy_manager,
            flow_client=flow_client,
        )

    @staticmethod
    def _parse_utc_timestamp(value: Any) -> Optional[float]:
        """将 SQLite CURRENT_TIMESTAMP（UTC naive datetime/ISO str）或 unix 时间戳统一转为 UTC epoch 秒。"""
        if value is None:
            return None
        if isinstance(value, (int, float)):
            return float(value)
        if isinstance(value, datetime):
            dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        if isinstance(value, str):
            text = value.strip()
            if not text:
                return None
            try:
                return float(text)
            except ValueError:
                pass
            try:
                dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
                return dt.timestamp()
            except ValueError:
                return None
        return None

    @classmethod
    def _compute_task_duration(cls, task: Any, end_ts: Optional[float] = None) -> float:
        """计算异步任务耗时：统一按 UTC 解析 created_at，优先使用 completed_at 防止二次轮询导致耗时漂移。"""
        start_ts = cls._parse_utc_timestamp(getattr(task, "created_at", None))
        if start_ts is None:
            return 0.0
        resolved_end = end_ts
        if resolved_end is None:
            resolved_end = cls._parse_utc_timestamp(getattr(task, "completed_at", None))
        if resolved_end is None:
            resolved_end = time.time()
        return max(0.0, resolved_end - start_ts)

    async def _submit_gemini_video_attempt(
        self,
        token: Any,
        model: str,
        model_config: Dict[str, Any],
        prompt: str,
        ref_imgs: List[bytes],
        frame_imgs: List[bytes],
        active_log_state: Dict[str, Any],
    ) -> tuple[str, str, str, Dict[str, Any]]:
        """使用单个账号执行一次异步视频提交，返回 (operation_id, task_model_key, project_id, operation_dict)。"""
        token = await self.token_manager.ensure_valid_token(token)
        if not token:
            raise RuntimeError("Video access token is invalid")
        if not supports_model_for_tier(model, token.user_paygate_tier):
            raise RuntimeError("Account tier does not support this video model")
        project_id = await self.token_manager.ensure_project_exists(token.id)
        await self.flow_client.prefill_remote_browser_pool(
            project_id=project_id, action="VIDEO_GENERATION", token_id=token.id,
        )
        model_key, _ = self._resolve_video_model_key_for_tier(
            model_config, normalize_user_paygate_tier(token.user_paygate_tier),
        )
        task_model_key = model_key
        kwargs = dict(
            at=token.at, project_id=project_id, prompt=prompt,
            aspect_ratio=model_config["aspect_ratio"],
            user_paygate_tier=normalize_user_paygate_tier(token.user_paygate_tier),
            token_id=token.id, token_video_concurrency=token.video_concurrency,
        )
        if ref_imgs:
            ref_count = len(ref_imgs)
            await self._update_request_log_progress(
                active_log_state,
                token_id=token.id,
                status_text=f"正在上传参考素材({ref_count}张)",
                progress=12,
            )
            media_ids = [
                await self.flow_client.upload_image(
                    token.at, image, model_config["aspect_ratio"], project_id=project_id,
                    token_id=token.id, google_cookies=token.google_cookies,
                )
                for image in ref_imgs
            ]
            uploaded_refs = [
                {"imageUsageType": "IMAGE_USAGE_TYPE_ASSET", "mediaId": media_id}
                for media_id in media_ids
            ]
            await self._update_request_log_progress(
                active_log_state,
                token_id=token.id,
                status_text="获取验证码并提交",
                progress=18,
            )
            if model_config["video_type"] == "omni":
                task_model_key = model_config.get("reference_model_key", "macaron_cookie_r2v_8s")
            result = await self.flow_client.generate_video_reference_images(
                **kwargs,
                model_key=task_model_key,
                reference_images=uploaded_refs,
                google_cookies=token.google_cookies,
            )
        elif frame_imgs:
            image_count = len(frame_imgs)
            await self._update_request_log_progress(
                active_log_state,
                token_id=token.id,
                status_text=f"正在上传帧图片({image_count}张)",
                progress=12,
            )
            media_ids = [
                await self.flow_client.upload_image(
                    token.at, image, model_config["aspect_ratio"], project_id=project_id,
                    token_id=token.id, google_cookies=token.google_cookies,
                )
                for image in frame_imgs
            ]
            await self._update_request_log_progress(
                active_log_state,
                token_id=token.id,
                status_text="获取验证码并提交",
                progress=18,
            )
            if image_count == 2:
                if model_config["video_type"] == "omni":
                    task_model_key = model_config.get("start_end_model_key", "macaron_cookie_i2v_fl_8s")
                result = await self.flow_client.generate_video_start_end(
                    **kwargs, model_key=task_model_key, start_media_id=media_ids[0], end_media_id=media_ids[1],
                    use_v2_model_config=bool(model_config.get("use_v2_model_config", False)),
                )
            else:
                if model_config["video_type"] == "omni":
                    task_model_key = model_config.get("first_frame_model_key", "macaron_cookie_i2v_8s")
                else:
                    task_model_key = model_key.replace("_fl_", "_")
                    if task_model_key.endswith("_fl"):
                        task_model_key = task_model_key[:-3]
                result = await self.flow_client.generate_video_start_image(
                    **kwargs, model_key=task_model_key, start_media_id=media_ids[0], use_v2_model_config=True,
                )
        else:
            await self._update_request_log_progress(
                active_log_state,
                token_id=token.id,
                status_text="获取验证码并提交",
                progress=18,
            )
            result = await self.flow_client.generate_video_text(
                **kwargs, model_key=task_model_key,
                use_v2_model_config=bool(model_config.get("use_v2_model_config", False)),
            )
        operations = result.get("operations") or []
        if not operations:
            raise RuntimeError("Video submission returned no operation")
        operation = operations[0]
        operation_id = (operation.get("operation") or {}).get("name")
        if not operation_id:
            raise RuntimeError("Video submission returned no operation ID")
        return operation_id, task_model_key, project_id, operation

    async def submit_gemini_video(
        self,
        model: str,
        prompt: str,
        images: List[bytes],
        reference_images: Optional[List[bytes]] = None,
    ) -> str:
        start_time = time.time()
        model_config = MODEL_CONFIG[model]
        ref_imgs = list(reference_images or [])
        frame_imgs = list(images or [])
        video_mode = "references" if ref_imgs else ("frames" if frame_imgs else "text")
        request_payload = {
            "model": model,
            "prompt": prompt,
            "has_images": bool(ref_imgs or frame_imgs),
            "video_mode": video_mode,
            "image_count": len(ref_imgs) if ref_imgs else len(frame_imgs),
            "protocol": "gemini_predictLongRunning",
        }
        video_fallback_attempts = 1
        try:
            generation_config = await self.db.get_generation_config()
            if generation_config is not None:
                video_fallback_attempts = max(0, int(getattr(generation_config, "video_fallback_attempts", 1)))
        except Exception as exc:
            debug_logger.log_warning(f"[GEMINI VIDEO] 读取视频兜底配置失败，使用默认值 1: {exc}")
        request_payload["video_fallback_attempts"] = video_fallback_attempts

        request_log_state: Dict[str, Any] = {
            "id": None,
            "operation": "generate_video",
            "request_data": request_payload,
            "start_time": start_time,
            "token_id": None,
            "progress": 0,
        }
        request_log_state["id"] = await self._log_request(
            token_id=None,
            operation="generate_video",
            request_data=request_payload,
            response_data={"status": "processing", "status_text": "已接收请求", "progress": 0},
            status_code=102,
            duration=0.0,
            status_text="已接收请求",
            progress=0,
        )

        # 与账号无关的模型入参校验前置，不触发兜底切号
        if ref_imgs:
            if model_config.get("video_type") not in {"r2v", "omni"} or not 1 <= len(ref_imgs) <= model_config.get("max_images", 0):
                exc = ValueError("Model does not support this number of reference images")
                await self._log_request(
                    token_id=None, operation="generate_video", request_data=request_payload,
                    response_data={"error": str(exc)}, status_code=503, duration=time.time() - start_time,
                    log_id=request_log_state.get("id"), status_text="failed", progress=0,
                )
                raise exc
        elif frame_imgs:
            if model_config.get("video_type") not in {"i2v", "omni"} or not 1 <= len(frame_imgs) <= min(2, model_config.get("max_images", 0)):
                exc = ValueError("Model does not support this number of input images")
                await self._log_request(
                    token_id=None, operation="generate_video", request_data=request_payload,
                    response_data={"error": str(exc)}, status_code=503, duration=time.time() - start_time,
                    log_id=request_log_state.get("id"), status_text="failed", progress=0,
                )
                raise exc
        elif model_config.get("video_type") not in {"t2v", "omni"}:
            exc = ValueError("Model requires an input image")
            await self._log_request(
                token_id=None, operation="generate_video", request_data=request_payload,
                response_data={"error": str(exc)}, status_code=503, duration=time.time() - start_time,
                log_id=request_log_state.get("id"), status_text="failed", progress=0,
            )
            raise exc

        attempted_token_ids: set[int] = set()
        fallback_attempt = 0
        primary_log_id = request_log_state.get("id")
        primary_token_id: Optional[int] = None
        primary_token_email: Optional[str] = None
        last_error: Optional[Exception] = None

        while True:
            attempt_start_time = time.time() if fallback_attempt > 0 else start_time
            if fallback_attempt == 0:
                await self._update_request_log_progress(
                    request_log_state,
                    status_text="正在选择账号",
                    progress=3,
                )

            select_kwargs: Dict[str, Any] = {
                "for_video_generation": True,
                "model": model,
                "reserve": False,
                "enforce_concurrency_filter": False,
                "track_pending": True,
            }
            if attempted_token_ids:
                select_kwargs["exclude_token_ids"] = set(attempted_token_ids)
            token = await self.load_balancer.select_token(**select_kwargs)

            if not token:
                if fallback_attempt == 0:
                    exc = ValueError("No available video token")
                    try:
                        await self._log_request(
                            token_id=None,
                            operation="generate_video",
                            request_data=request_payload,
                            response_data={"error": str(exc)},
                            status_code=503,
                            duration=time.time() - start_time,
                            log_id=primary_log_id,
                            status_text="failed",
                            progress=request_log_state.get("progress", 0),
                        )
                    except Exception as log_err:
                        debug_logger.log_warning(f"[GEMINI VIDEO] 记录提交失败日志失败: {log_err}")
                    raise exc

                debug_logger.log_warning("[GEMINI VIDEO FALLBACK] 无其他可用备用账号")
                try:
                    await self._update_request_log_progress(
                        request_log_state,
                        token_id=primary_token_id,
                        status_text="failed",
                        progress=request_log_state.get("progress", 0),
                        response_extra={
                            "fallback_unavailable": True,
                            "fallback_attempt": fallback_attempt,
                        },
                    )
                except Exception:
                    pass
                assert last_error is not None
                raise last_error

            current_token_id = token.id
            attempted_token_ids.add(current_token_id)

            if fallback_attempt == 0:
                primary_token_id = token.id
                primary_token_email = token.email
                active_operation = "generate_video"
                active_request_data = dict(request_payload)
                active_log_state = request_log_state
                await self._update_request_log_progress(
                    active_log_state,
                    token_id=current_token_id,
                    status_text="校验账号与项目",
                    progress=8,
                    response_extra={"token_email": token.email},
                )
            else:
                active_operation = "视频兜底"
                active_request_data = {
                    **request_payload,
                    "fallback_attempt": fallback_attempt,
                    "primary_token_id": primary_token_id,
                    "primary_token_email": primary_token_email,
                }
                fallback_log_id = await self._log_request(
                    token_id=current_token_id,
                    operation="视频兜底",
                    request_data=active_request_data,
                    response_data={
                        "status": "processing",
                        "status_text": "fallback_started",
                        "progress": 8,
                        "fallback_of": primary_log_id,
                        "fallback_attempt": fallback_attempt,
                        "primary_token_id": primary_token_id,
                        "primary_token_email": primary_token_email,
                        "token_email": token.email,
                    },
                    status_code=102,
                    duration=0.0,
                    status_text="fallback_started",
                    progress=8,
                )
                active_log_state = {
                    "id": fallback_log_id,
                    "operation": "视频兜底",
                    "request_data": active_request_data,
                    "start_time": attempt_start_time,
                    "token_id": current_token_id,
                    "progress": 8,
                }

            try:
                operation_id, task_model_key, project_id, operation = await self._submit_gemini_video_attempt(
                    token=token,
                    model=model,
                    model_config=model_config,
                    prompt=prompt,
                    ref_imgs=ref_imgs,
                    frame_imgs=frame_imgs,
                    active_log_state=active_log_state,
                )
                active_request_data["operation_name"] = f"operations/{operation_id}"
                response_payload = {
                    "status": "processing",
                    "status_text": "video_submitting",
                    "progress": 25,
                    "name": f"operations/{operation_id}",
                }
                if fallback_attempt > 0:
                    response_payload.update({
                        "fallback_of": primary_log_id,
                        "fallback_attempt": fallback_attempt,
                        "primary_token_id": primary_token_id,
                        "primary_token_email": primary_token_email,
                    })
                active_log_id = await self._log_request(
                    token_id=current_token_id,
                    operation=active_operation,
                    request_data=active_request_data,
                    response_data=response_payload,
                    status_code=102,
                    duration=time.time() - attempt_start_time,
                    log_id=active_log_state.get("id"),
                    status_text="video_submitting",
                    progress=25,
                )
                await self.db.create_task(Task(
                    task_id=operation_id, token_id=current_token_id, model=task_model_key, prompt=prompt,
                    status="processing", scene_id=operation.get("sceneId"), project_id=project_id,
                    media_name=operation.get("mediaName") or operation_id,
                    request_log_id=active_log_id,
                ))
                return f"operations/{operation_id}"
            except Exception as exc:
                submission_uncertain = any(
                    getattr(exc, flag, False) for flag in (
                        "submission_uncertain", "submission_unknown", "outcome_unknown",
                    )
                )
                can_fallback = (
                    not submission_uncertain
                    and not isinstance(exc, ValueError)
                    and fallback_attempt < video_fallback_attempts
                )
                err_response: Dict[str, Any] = {"error": str(exc)}
                if fallback_attempt > 0:
                    err_response.update({
                        "fallback_of": primary_log_id,
                        "fallback_attempt": fallback_attempt,
                        "primary_token_id": primary_token_id,
                        "primary_token_email": primary_token_email,
                    })
                if can_fallback:
                    err_response["fallback_triggered"] = True
                try:
                    err_code = 503 if isinstance(exc, ValueError) else 502
                    await self._log_request(
                        token_id=current_token_id,
                        operation=active_operation,
                        request_data=active_request_data,
                        response_data=err_response,
                        status_code=err_code,
                        duration=time.time() - attempt_start_time,
                        log_id=active_log_state.get("id"),
                        status_text="failed",
                        progress=active_log_state.get("progress", 0),
                    )
                except Exception as log_err:
                    debug_logger.log_warning(f"[GEMINI VIDEO] 记录提交失败日志失败: {log_err}")

                await self._mark_failed_account_cooldown(token, "video", exc)
                if self._should_count_token_error(exc):
                    await self.token_manager.record_error(current_token_id)

                last_error = exc
                if not can_fallback:
                    raise

                fallback_attempt += 1
                if hasattr(self.flow_client, "clear_request_fingerprint"):
                    self.flow_client.clear_request_fingerprint()
                debug_logger.log_warning(
                    f"[GEMINI VIDEO FALLBACK] Token {current_token_id} 提交失败，切换备用账号重试 "
                    f"({fallback_attempt}/{video_fallback_attempts}): {exc}"
                )
            finally:
                await self.load_balancer.release_pending(current_token_id, for_video_generation=True)

    async def get_gemini_video_operation(self, name: str) -> Optional[Dict[str, Any]]:
        operation_id = name.removeprefix("operations/")
        task = await self.db.get_task(operation_id)
        if not task:
            return None
        token = await self.db.get_token(task.token_id)
        if not token:
            raise ValueError("Video account is no longer available")
        project_id = getattr(task, "project_id", None) or token.current_project_id
        if not project_id:
            return None

        request_log_id = getattr(task, "request_log_id", None)
        if not request_log_id:
            try:
                async with self.db._connect() as sdb:
                    cur = await sdb.execute(
                        "SELECT id FROM request_logs WHERE request_body LIKE ? ORDER BY id DESC LIMIT 1",
                        (f"%{operation_id}%",),
                    )
                    log_row = await cur.fetchone()
                    if log_row:
                        request_log_id = log_row[0]
            except Exception:
                pass

        if task.status == "processing":
            should_refresh = False
            if hasattr(self.token_manager, "_should_refresh_at"):
                should_refresh = self.token_manager._should_refresh_at(token)
            elif hasattr(self.token_manager, "should_refresh_at"):
                should_refresh = self.token_manager.should_refresh_at(token)
            if not token.at or should_refresh:
                token = await self.token_manager.ensure_valid_token(token)
                if not token:
                    raise ValueError("Video access token is invalid")
            operation = {
                "operation": {"name": task.task_id},
                "mediaName": getattr(task, "media_name", None) or task.task_id,
                "projectId": project_id,
            }
            result = await self.flow_client.check_video_status(
                token.at,
                [operation],
                token_id=token.id,
                google_cookies=token.google_cookies,
            )
            checked = result.get("operations") or []
            if checked:
                checked_operation = checked[0]
                status = checked_operation.get("status") or ""
                request_log_id = getattr(task, "request_log_id", None)
                if status == "MEDIA_GENERATION_STATUS_ACTIVE":
                    if request_log_id:
                        await self.db.update_request_log(
                            request_log_id,
                            status_text="video_polling",
                            progress=50,
                        )
                elif status == "MEDIA_GENERATION_STATUS_SUCCESSFUL":
                    media_name = checked_operation.get("mediaName") or getattr(task, "media_name", None) or operation_id
                    try:
                        video = await self._resolve_video_asset(token, checked_operation)
                        video_url = video["video_url"]
                    except Exception as exc:
                        debug_logger.log_warning(f"[GEMINI VIDEO] Media redirect pending: {exc}")
                        video_url = ""
                    if not video_url:
                        try:
                            media = await self.flow_client.get_media(
                                token.at,
                                media_name,
                                token_id=token.id,
                                google_cookies=token.google_cookies,
                                project_id=project_id,
                            )
                            encoded = (media.get("video") or {}).get("encodedVideo") or ""
                            if encoded:
                                filename = await self.file_cache.cache_base64_video(encoded)
                                video_url = f"/tmp/{filename}"
                        except Exception as exc:
                            debug_logger.log_warning(f"[GEMINI VIDEO] Fallback get_media failed: {exc}")
                    if video_url:
                        completed_at = time.time()
                        await self.db.update_task(
                            operation_id, status="completed", progress=100,
                            media_name=media_name, result_urls=[video_url], completed_at=completed_at,
                        )
                        await self.token_manager.record_usage(token.id, is_video=True)
                        await self.token_manager.record_success(token.id)

                        if request_log_id:
                            duration = self._compute_task_duration(task, end_ts=completed_at)
                            response_payload = {
                                "status": "success",
                                "model": task.model,
                                "prompt": task.prompt,
                                "url": video_url,
                                "generated_assets": {
                                    "type": "video",
                                    "final_video_url": video_url,
                                    "mediaGenerationId": media_name,
                                    "mediaName": media_name,
                                    "model": task.model,
                                },
                            }
                            await self._log_request(
                                token_id=token.id,
                                operation="generate_video",
                                request_data={
                                    "model": task.model,
                                    "prompt": task.prompt,
                                    "protocol": "gemini_predictLongRunning",
                                    "operation_name": name,
                                },
                                response_data=response_payload,
                                status_code=200,
                                duration=duration,
                                status_text="completed",
                                progress=100,
                                log_id=request_log_id,
                            )
                elif status == "MEDIA_GENERATION_STATUS_FAILED" or status.startswith("MEDIA_GENERATION_STATUS_ERROR"):
                    error = (checked_operation.get("operation") or {}).get("error") or {}
                    error_msg = error.get("message") or status
                    completed_at = time.time()
                    await self.db.update_task(
                        operation_id, status="failed", completed_at=completed_at,
                        error_message=error_msg,
                    )
                    request_log_id = getattr(task, "request_log_id", None)
                    if request_log_id:
                        duration = self._compute_task_duration(task, end_ts=completed_at)
                        await self._log_request(
                            token_id=task.token_id,
                            operation="generate_video",
                            request_data={
                                "model": task.model,
                                "prompt": task.prompt,
                                "protocol": "gemini_predictLongRunning",
                                "operation_name": name,
                            },
                            response_data={"error": error_msg, "status": "failed"},
                            status_code=500,
                            duration=duration,
                            status_text="failed",
                            progress=0,
                            log_id=request_log_id,
                        )
            task = await self.db.get_task(operation_id)
        if task.status == "completed" and task.result_urls:
            video_url = task.result_urls[0]
            if video_url.startswith("/tmp/") and not (self.file_cache.cache_dir / Path(video_url).name).is_file():
                token = await self.db.get_token(task.token_id)
                token = await self.token_manager.ensure_valid_token(token) if token else None
                media_name = getattr(task, "media_name", None) or operation_id
                if not token or not media_name:
                    raise ValueError("Video cache expired and account is unavailable")
                media = await self.flow_client.get_media(
                    token.at, media_name, token_id=token.id, google_cookies=token.google_cookies, project_id=getattr(task, "project_id", None) or token.current_project_id
                )
                encoded = (media.get("video") or {}).get("encodedVideo") or ""
                if not encoded:
                    raise RuntimeError("Video cache expired and upstream media is unavailable")
                filename = await self.file_cache.cache_base64_video(encoded)
                await self.db.update_task(operation_id, result_urls=[f"/tmp/{filename}"])
                task = await self.db.get_task(operation_id)
        if task.status == "failed":
            return {"name": name, "done": True, "error": {"code": 500, "message": task.error_message or "Video generation failed"}}
        if task.status == "completed" and task.result_urls:
            request_log_id = request_log_id or getattr(task, "request_log_id", None)
            if request_log_id:
                try:
                    duration = self._compute_task_duration(task)
                    await self._log_request(
                        token_id=task.token_id,
                        operation="generate_video",
                        request_data={
                            "model": task.model,
                            "prompt": task.prompt,
                            "protocol": "gemini_predictLongRunning",
                            "operation_name": name,
                        },
                        response_data={
                            "status": "success",
                            "model": task.model,
                            "prompt": task.prompt,
                            "url": task.result_urls[0],
                            "generated_assets": {
                                "type": "video",
                                "final_video_url": task.result_urls[0],
                                "mediaGenerationId": getattr(task, "media_name", None) or operation_id,
                                "mediaName": getattr(task, "media_name", None) or operation_id,
                                "model": task.model,
                            },
                        },
                        status_code=200,
                        duration=duration,
                        status_text="completed",
                        progress=100,
                        log_id=request_log_id,
                    )
                except Exception as exc:
                    debug_logger.log_warning(f"[GEMINI VIDEO] Sync request_log failed: {exc}")
            return {"name": name, "done": True, "response": {"generateVideoResponse": {
                "generatedSamples": [{"video": {"uri": task.result_urls[0]}}],
            }}}
        return {"name": name, "done": False}

    def _create_generation_result(self) -> Dict[str, Any]:
        """????????????????"""
        return dict(success=False, error_message=None, error_emitted=False)

    def _create_response_state(self) -> Dict[str, Any]:
        """为单次请求创建独立的响应状态，避免并发请求互相污染。"""
        return {
            "url": None,
            "generated_assets": None,
            "base_url": None,
        }

    def _mark_generation_failed(self, generation_result: Optional[Dict[str, Any]], error_message: str):
        """????????????????????"""
        if isinstance(generation_result, dict):
            generation_result["success"] = False
            generation_result["error_message"] = error_message
            generation_result["error_emitted"] = True

    def _mark_generation_succeeded(self, generation_result: Optional[Dict[str, Any]]):
        """???????"""
        if isinstance(generation_result, dict):
            generation_result["success"] = True
            generation_result["error_message"] = None
            generation_result["error_emitted"] = False

    async def _resolve_video_asset(
        self,
        token,
        operation: Dict[str, Any],
    ) -> Dict[str, Any]:
        """按当前上游逻辑解析视频资产：状态由 media 决定，URL 通过 redirect 二段获取。"""
        metadata = (operation.get("operation") or {}).get("metadata", {}) or {}
        video_info = metadata.get("video", {}) if isinstance(metadata.get("video"), dict) else {}
        media_name = (
            operation.get("mediaName")
            or video_info.get("mediaName")
            or video_info.get("mediaGenerationId")
            or operation.get("name")
            or (operation.get("operation") or {}).get("name")
        )

        video_url = str(video_info.get("fifeUrl") or video_info.get("url") or "").strip()
        if (not video_url or not getattr(token, "google_cookies", None)) and media_name and getattr(token, "st", None):
            try:
                redirected = await self.flow_client.get_media_url_redirect(
                    token.st,
                    media_name,
                    media_url_type="MEDIA_URL_TYPE_FULL_MEDIA",
                ) or ""
                if redirected:
                    video_url = redirected
            except Exception:
                if not video_url:
                    raise

        import re as _re
        uuid_match = _re.search(r"/video/([0-9a-f-]{36})", video_url or "")
        video_media_id = (
            uuid_match.group(1)
            if uuid_match
            else str(media_name or video_info.get("mediaGenerationId") or "")
        )

        return {
            "media_name": media_name,
            "video_url": video_url,
            "video_media_id": video_media_id,
            "aspect_ratio": video_info.get("aspectRatio", "VIDEO_ASPECT_RATIO_LANDSCAPE"),
            "model": video_info.get("model"),
            "duration": video_info.get("duration"),
            "metadata": metadata,
            "video_info": video_info,
        }

    def _normalize_error_message(self, error_message: Any, max_length: int = 1000) -> str:
        """归一化错误文本，避免写入超长内容。"""
        text = str(error_message or "").strip() or "未知错误"
        if len(text) <= max_length:
            return text
        return f"{text[:max_length - 3]}..."

    def _resolve_video_model_key_for_tier(self, model_config: Dict[str, Any], user_tier: str) -> tuple[str, Optional[str]]:
        """根据账号层级调整视频模型 key。"""
        model_key = model_config["model_key"]
        allow_tier_upgrade = bool(model_config.get("allow_tier_upgrade", True))

        if user_tier == "PAYGATE_TIER_TWO":
            if allow_tier_upgrade and "ultra" not in model_key:
                upgraded_model_key = _resolve_tier_two_model_key(model_key)
                if upgraded_model_key != model_key:
                    return upgraded_model_key, f"TIER_TWO 账号自动切换到 ultra 模型: {upgraded_model_key}"
            return model_key, None

        if user_tier == "PAYGATE_TIER_ONE" and "ultra" in model_key:
            model_key = model_key.replace("_ultra_fl", "_fl").replace("_ultra", "")
            return model_key, f"TIER_ONE 账号自动切换到标准模型: {model_key}"

        return model_key, None

    async def _fail_video_task(self, operations: Optional[List[Dict[str, Any]]], error_message: str):
        """将视频任务收口到失败态，避免残留 processing。"""
        if not operations:
            return

        operation = operations[0] if operations else {}
        task_id = (operation.get("operation") or {}).get("name")
        if not task_id:
            return

        try:
            await self.db.update_task(
                task_id,
                status="failed",
                error_message=self._normalize_error_message(error_message),
                completed_at=time.time()
            )
        except Exception as exc:
            debug_logger.log_error(f"[VIDEO] 更新任务失败状态失败: {exc}")

    async def check_token_availability(self, is_image: bool, is_video: bool) -> bool:
        """检查Token可用性

        Args:
            is_image: 是否检查图片生成Token
            is_video: 是否检查视频生成Token

        Returns:
            True表示有可用Token, False表示无可用Token
        """
        token_obj = await self.load_balancer.select_token(
            for_image_generation=is_image,
            for_video_generation=is_video
        )
        return token_obj is not None

    async def handle_generation(
        self,
        model: str,
        prompt: str,
        images: Optional[List[bytes]] = None,
        stream: bool = False,
        base_url_override: Optional[str] = None,
        video_media_id: Optional[str] = None,
        target_token_id: Optional[int] = None,
    ) -> AsyncGenerator:
        """统一生成入口

        Args:
            model: 模型名称
            prompt: 提示词
            images: 图片列表 (bytes格式)
            stream: 是否流式输出
        """
        start_time = time.time()
        token = None
        generation_type = None
        pending_token_state = {"active": False}
        request_id = f"gen-{int(start_time * 1000)}-{id(asyncio.current_task())}"
        perf_trace: Dict[str, Any] = {
            "request_id": request_id,
            "model": model,
            "status": "processing",
        }
        generation_result = self._create_generation_result()
        response_state = self._create_response_state()
        response_state["base_url"] = (base_url_override or "").strip().rstrip("/") or None
        request_log_state: Dict[str, Any] = {"id": None, "progress": 0}

        # 防止并发链路复用到上一次请求的指纹上下文
        if hasattr(self.flow_client, "clear_request_fingerprint"):
            self.flow_client.clear_request_fingerprint()

        # 1. 验证模型
        if model not in MODEL_CONFIG:
            error_msg = f"不支持的模型: {model}"
            debug_logger.log_error(error_msg)
            record_generation_result("unknown", "invalid", time.time() - start_time)
            yield self._create_error_response(error_msg, status_code=400)
            return

        model_config = MODEL_CONFIG[model]
        generation_type = model_config["type"]
        video_type_for_op = model_config.get("video_type", "")
        request_operation = "extend_video" if video_type_for_op == "extend" else f"generate_{generation_type}"
        prompt_for_log = prompt if len(prompt) <= 2000 else f"{prompt[:2000]}...(truncated)"
        request_payload = {
            "model": model,
            "prompt": prompt_for_log,
            "has_images": images is not None and len(images) > 0,
        }
        if generation_type == "video":
            request_payload["video_duration_seconds"] = model_config.get("reference_duration")
            request_payload["video_credit_cost"] = _estimate_video_credit_cost_for_log(model, model_config)
            video_fallback_attempts = 1
            try:
                generation_config = await self.db.get_generation_config()
                video_fallback_attempts = max(0, int(getattr(generation_config, "video_fallback_attempts", 1)))
            except Exception as exc:
                debug_logger.log_warning(f"[GENERATION] 读取视频兜底配置失败，使用默认值 1: {exc}")
            request_payload["video_fallback_attempts"] = video_fallback_attempts
        image_fallback_attempts = 1
        if generation_type == "image":
            try:
                generation_config = await self.db.get_generation_config()
                image_fallback_attempts = max(0, int(getattr(generation_config, "image_fallback_attempts", 1)))
            except Exception as exc:
                debug_logger.log_warning(f"[GENERATION] 读取图片兜底配置失败，使用默认值 1: {exc}")
            request_payload["image_fallback_attempts"] = image_fallback_attempts
        debug_logger.log_info(f"[GENERATION] 开始生成 - 模型: {model}, 类型: {generation_type}, Prompt: {prompt[:50]}...")

        # Create the log before any network work so non-streaming requests are
        # visible in the admin panel while they are still running.
        request_log_state["id"] = await self._log_request(
            token_id=None,
            operation=request_operation,
            request_data=request_payload,
            response_data={"status": "processing", "status_text": "started", "progress": 0, "request_id": request_id},
            status_code=102,
            duration=0,
            status_text="started",
            progress=0,
        )

        # 向用户展示开始信息
        if stream:
            yield self._create_stream_chunk(
                f"✨ {'视频' if generation_type == 'video' else '图片'}生成任务已启动\n",
                role="assistant"
            )

        # 2. 选择Token (支持指定账号测试)
        debug_logger.log_info(f"[GENERATION] 正在选择可用Token (target_token_id={target_token_id})...")
        token_select_started_at = time.time()

        if target_token_id:
            token = await self.token_manager.get_token(target_token_id)
            if not token:
                error_msg = f"指定的测试账号 (ID: {target_token_id}) 不存在"
                debug_logger.log_error(f"[GENERATION] {error_msg}")
                if stream:
                    yield self._create_stream_chunk(f"错误: {error_msg}\n")
                yield self._create_error_response(error_msg, status_code=400)
                return
            if not token.is_active:
                error_msg = f"指定的测试账号 ({token.email}) 已被禁用"
                debug_logger.log_error(f"[GENERATION] {error_msg}")
                if stream:
                    yield self._create_stream_chunk(f"错误: {error_msg}\n")
                yield self._create_error_response(error_msg, status_code=400)
                return

            is_cookie_valid = bool(token.google_cookies and ("OSID" in token.google_cookies or "__Secure-OSID" in token.google_cookies))
            if not is_cookie_valid:
                error_msg = f"指定的测试账号 ({token.email}) 缺少 Flow 会话凭据 OSID (需同步)"
                debug_logger.log_error(f"[GENERATION] {error_msg}")
                if stream:
                    yield self._create_stream_chunk(f"错误: {error_msg}\n")
                yield self._create_error_response(error_msg, status_code=400)
                return

            debug_logger.log_info(f"[GENERATION] ✅ 已指定账号测试: ID={token.id}, Email={token.email}")
        else:
            if generation_type == "image":
                token = await self.load_balancer.select_token(
                    for_image_generation=True,
                    model=model,
                    reserve=False,
                    enforce_concurrency_filter=False,
                    track_pending=True,
                )
            else:
                token = await self.load_balancer.select_token(
                    for_video_generation=True,
                    model=model,
                    reserve=False,
                    enforce_concurrency_filter=False,
                    track_pending=True,
                )
        perf_trace["token_select_ms"] = int((time.time() - token_select_started_at) * 1000)

        if not token:
            error_msg = None
            if self.load_balancer and hasattr(self.load_balancer, "get_unavailable_reason"):
                error_msg = await self.load_balancer.get_unavailable_reason(
                    for_image_generation=(generation_type == "image"),
                    for_video_generation=(generation_type == "video"),
                    model=model,
                )
            if not error_msg:
                error_msg = self._get_no_token_error_message(generation_type)
            debug_logger.log_error(f"[GENERATION] {error_msg}")
            record_generation_result(generation_type, "no_token", time.time() - start_time)
            await self._log_request(
                token_id=None,
                operation=request_operation,
                request_data=request_payload,
                response_data={"error": error_msg, "performance": perf_trace},
                status_code=503,
                duration=time.time() - start_time,
                log_id=request_log_state.get("id"),
                status_text="failed",
                progress=request_log_state.get("progress", 0),
            )
            if stream:
                yield self._create_stream_chunk(f"错误: {error_msg}\n")
            yield self._create_error_response(error_msg, status_code=503)
            return

        debug_logger.log_info(f"[GENERATION] 已选择Token: {token.id} ({token.email})")
        pending_token_state["active"] = True
        await self._update_request_log_progress(
            request_log_state,
            token_id=token.id,
            status_text="token_selected",
            progress=8,
            response_extra={"token_email": token.email},
        )

        try:
            # 3. 确保AT有效
            debug_logger.log_info(f"[GENERATION] 检查Token AT有效性...")
            if stream:
                yield self._create_stream_chunk("初始化生成环境...\n")

            await self._update_request_log_progress(
                request_log_state,
                token_id=token.id,
                status_text="token_ready",
                progress=15,
            )
            ensure_at_started_at = time.time()
            token = await self.token_manager.ensure_valid_token(token)
            perf_trace["ensure_at_ms"] = int((time.time() - ensure_at_started_at) * 1000)
            if not token:
                error_msg = "Token AT无效或刷新失败"
                debug_logger.log_error(f"[GENERATION] {error_msg}")
                record_generation_result(generation_type, "failed", time.time() - start_time)
                if stream:
                    yield self._create_stream_chunk(f"错误: {error_msg}\n")
                yield self._create_error_response(error_msg, status_code=503)
                return

            # 4. 确保Project存在
            debug_logger.log_info(f"[GENERATION] 检查/创建Project...")

            gen_cfg = await self.db.get_generation_config() if self.db else None
            auto_upscale = getattr(gen_cfg, "auto_upscale_enabled", True) if gen_cfg else True

            if not supports_model_for_tier(model, token.user_paygate_tier):
                if not (generation_type == "image" and auto_upscale):
                    required_tier = get_required_paygate_tier_for_model(model)
                    error_msg = "当前模型需要 " + get_paygate_tier_label(required_tier) + " 账号: " + model
                    debug_logger.log_error(f"[GENERATION] {error_msg}")
                    record_generation_result(generation_type, "failed", time.time() - start_time)
                    if stream:
                        yield self._create_stream_chunk(f"错误: {error_msg}\n")
                    yield self._create_error_response(error_msg, status_code=403)
                    return

            ensure_project_started_at = time.time()
            project_id = await self.token_manager.ensure_project_exists(token.id)
            perf_trace["ensure_project_ms"] = int((time.time() - ensure_project_started_at) * 1000)
            debug_logger.log_info(f"[GENERATION] Project ID: {project_id}")
            await self._update_request_log_progress(
                request_log_state,
                token_id=token.id,
                status_text="project_ready",
                progress=22,
                response_extra={"project_id": project_id},
            )
            prefill_action = "IMAGE_GENERATION" if generation_type == "image" else "VIDEO_GENERATION"
            await self.flow_client.prefill_remote_browser_pool(
                project_id=project_id,
                action=prefill_action,
                token_id=token.id,
            )

            # 5. 根据类型处理（支持账号失败自动兜底切换）
            primary_token = token
            primary_token_id = token.id
            primary_token_email = token.email
            current_token = token
            current_project_id = project_id
            attempted_tokens_info = [{"token_id": token.id, "email": token.email, "role": "primary"}]

            generation_pipeline_started_at = time.time()
            if generation_type == "image":
                debug_logger.log_info(f"[GENERATION] 开始图片生成流程...")
                attempted_token_ids = {primary_token_id}
                fallback_attempt = 0
                fallback_log_state = None
                if target_token_id:
                    image_fallback_attempts = 0
                while True:
                    generation_result = self._create_generation_result()
                    response_state = self._create_response_state()
                    response_state["base_url"] = (base_url_override or "").strip().rstrip("/") or None
                    try:
                        async for chunk in self._handle_image_generation(
                            current_token, current_project_id, model_config, prompt, images, stream,
                            perf_trace=perf_trace,
                            generation_result=generation_result,
                            response_state=response_state,
                            request_log_state=fallback_log_state or request_log_state,
                            pending_token_state=pending_token_state,
                            emit_error_response=fallback_attempt >= image_fallback_attempts,
                        ):
                            yield chunk
                    except Exception as attempt_error:
                        generation_result["error_message"] = f"生成失败: {attempt_error}"
                        generation_result["submission_uncertain"] = any(
                            getattr(attempt_error, flag, False) for flag in (
                                "submission_uncertain", "submission_unknown", "outcome_unknown",
                            )
                        )
                        debug_logger.log_warning(
                            f"[IMAGE FALLBACK] Token {current_token.id} 生成失败，兜底尝试 {fallback_attempt}/"
                            f"{image_fallback_attempts}: {attempt_error}"
                        )

                    if fallback_log_state and not generation_result.get("success"):
                        fallback_error = generation_result.get("error_message") or "图片兜底生成失败"
                        await self._log_request(
                            current_token.id,
                            "图片兜底",
                            {
                                **request_payload,
                                "fallback_attempt": fallback_attempt,
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            {
                                "error": fallback_error,
                                "fallback_of": request_log_state.get("id"),
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            500,
                            time.time() - fallback_log_state.get("started_at", start_time),
                            log_id=fallback_log_state.get("id"),
                            status_text="failed",
                            progress=fallback_log_state.get("progress", 0),
                        )
                        fallback_log_state = None

                    if generation_result.get("success"):
                        if fallback_log_state:
                            await self._log_request(
                                current_token.id,
                                "图片兜底",
                                {
                                    **request_payload,
                                    "fallback_attempt": fallback_attempt,
                                    "primary_token_id": primary_token_id,
                                    "primary_token_email": primary_token_email,
                                },
                                {
                                    "status": "success",
                                    "fallback_of": request_log_state.get("id"),
                                    "url": response_state.get("url"),
                                    "primary_token_id": primary_token_id,
                                    "primary_token_email": primary_token_email,
                                },
                                200,
                                time.time() - fallback_log_state.get("started_at", start_time),
                                log_id=fallback_log_state.get("id"),
                                status_text="completed",
                                progress=100,
                            )
                            fallback_log_state = None
                        break

                    error_msg = generation_result.get("error_message") or "图片生成失败"
                    attempted_tokens_info[-1]["error"] = self._normalize_error_message(error_msg, 240)
                    await self._mark_failed_account_cooldown(current_token, "image", error_msg)
                    if generation_result.get("submission_uncertain"):
                        break
                    if fallback_attempt >= image_fallback_attempts:
                        break

                    if self._should_count_token_error(Exception(error_msg)):
                        await self.token_manager.record_error(current_token.id)
                    attempted_token_ids.add(current_token.id)
                    if pending_token_state.get("active") and self.load_balancer:
                        await self.load_balancer.release_pending(current_token.id, for_image_generation=True)
                        pending_token_state["active"] = False

                    fallback_attempt += 1
                    # 不把前一个账号的打码 UA、代理和运行时 Cookie 带入备用账号。
                    if hasattr(self.flow_client, "clear_request_fingerprint"):
                        self.flow_client.clear_request_fingerprint()
                    await self._update_request_log_progress(
                        request_log_state,
                        token_id=primary_token_id,
                        status_text="image_fallback_switching",
                        progress=4,
                        response_extra={
                            "fallback_attempt": fallback_attempt,
                            "fallback_max_attempts": image_fallback_attempts,
                            "primary_token_email": primary_token_email,
                            "previous_token_id": current_token.id,
                            "previous_token_email": current_token.email,
                            "error": error_msg,
                        },
                    )
                    if stream:
                        yield self._create_stream_chunk(
                            f"⚠️ 当前账号生成失败，正在切换其他账号重试 ({fallback_attempt}/{image_fallback_attempts})...\n"
                        )
                    next_token = await self.load_balancer.select_token(
                        for_image_generation=True,
                        model=model,
                        reserve=False,
                        enforce_concurrency_filter=False,
                        track_pending=True,
                        exclude_token_ids=attempted_token_ids,
                    )
                    if not next_token:
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=primary_token_id,
                            status_text="image_fallback_unavailable",
                            progress=4,
                            response_extra={"fallback_attempt": fallback_attempt, "error": "没有其他可用账号"},
                        )
                        generation_result["error_message"] = "图片兜底重试失败：没有其他可用账号"
                        break

                    current_token = next_token
                    current_token = await self.token_manager.ensure_valid_token(current_token)
                    if not current_token:
                        await self.load_balancer.release_pending(next_token.id, for_image_generation=True)
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=primary_token_id,
                            status_text="image_fallback_token_invalid",
                            progress=8,
                            response_extra={"fallback_attempt": fallback_attempt, "error": "备用账号 Token 无效"},
                        )
                        generation_result["error_message"] = "图片兜底重试失败：备用账号 Token 无效"
                        break
                    attempted_token_ids.add(current_token.id)
                    attempted_tokens_info.append({
                        "token_id": current_token.id,
                        "email": current_token.email,
                        "role": f"fallback_{fallback_attempt}"
                    })
                    pending_token_state["active"] = True
                    try:
                        current_project_id = await self.token_manager.ensure_project_exists(current_token.id)
                        await self.flow_client.prefill_remote_browser_pool(
                            project_id=current_project_id,
                            action="IMAGE_GENERATION",
                            token_id=current_token.id,
                        )
                    except Exception as project_error:
                        if pending_token_state.get("active") and self.load_balancer:
                            await self.load_balancer.release_pending(current_token.id, for_image_generation=True)
                            pending_token_state["active"] = False
                        generation_result["error_message"] = f"图片兜底账号项目初始化失败: {project_error}"
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=primary_token_id,
                            status_text="image_fallback_project_failed",
                            progress=22,
                            response_extra={"fallback_attempt": fallback_attempt, "error": str(project_error)},
                        )
                        break

                    fallback_log_state = {
                        "id": await self._log_request(
                            current_token.id,
                            "图片兜底",
                            {
                                **request_payload,
                                "fallback_attempt": fallback_attempt,
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            {
                                "status": "processing",
                                "status_text": "fallback_started",
                                "progress": 22,
                                "fallback_of": request_log_state.get("id"),
                                "fallback_attempt": fallback_attempt,
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            102,
                            0,
                            status_text="fallback_started",
                            progress=22,
                        ),
                        "progress": 22,
                        "started_at": time.time(),
                    }
            else:  # video
                debug_logger.log_info(f"[GENERATION] 开始视频生成流程...")
                attempted_token_ids = {primary_token_id}
                fallback_attempt = 0
                fallback_log_state = None
                while True:
                    generation_result = self._create_generation_result()
                    response_state = self._create_response_state()
                    response_state["base_url"] = (base_url_override or "").strip().rstrip("/") or None
                    try:
                        async for chunk in self._handle_video_generation(
                            current_token, current_project_id, model_config, prompt, images, stream,
                            perf_trace=perf_trace,
                            generation_result=generation_result,
                            response_state=response_state,
                            request_log_state=fallback_log_state or request_log_state,
                            pending_token_state=pending_token_state,
                            video_media_id=video_media_id,
                            emit_error_response=fallback_attempt >= video_fallback_attempts,
                        ):
                            yield chunk
                    except Exception as attempt_error:
                        generation_result["error_message"] = f"生成失败: {attempt_error}"
                        generation_result["submission_uncertain"] = any(
                            getattr(attempt_error, flag, False) for flag in (
                                "submission_uncertain", "submission_unknown", "outcome_unknown",
                            )
                        )
                        debug_logger.log_warning(
                            f"[VIDEO FALLBACK] Token {current_token.id} 生成失败，兜底尝试 {fallback_attempt}/"
                            f"{video_fallback_attempts}: {attempt_error}"
                        )

                    if fallback_log_state and not generation_result.get("success"):
                        fallback_error = generation_result.get("error_message") or "视频兜底生成失败"
                        await self._log_request(
                            current_token.id,
                            "视频兜底",
                            {
                                **request_payload,
                                "fallback_attempt": fallback_attempt,
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            {
                                "error": fallback_error,
                                "fallback_of": request_log_state.get("id"),
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            500,
                            time.time() - fallback_log_state.get("started_at", start_time),
                            log_id=fallback_log_state.get("id"),
                            status_text="failed",
                            progress=fallback_log_state.get("progress", 0),
                        )
                        fallback_log_state = None

                    if generation_result.get("success"):
                        if fallback_log_state:
                            await self._log_request(
                                current_token.id,
                                "视频兜底",
                                {
                                    **request_payload,
                                    "fallback_attempt": fallback_attempt,
                                    "primary_token_id": primary_token_id,
                                    "primary_token_email": primary_token_email,
                                },
                                {
                                    "status": "success",
                                    "fallback_of": request_log_state.get("id"),
                                    "url": response_state.get("url"),
                                    "primary_token_id": primary_token_id,
                                    "primary_token_email": primary_token_email,
                                },
                                200,
                                time.time() - fallback_log_state.get("started_at", start_time),
                                log_id=fallback_log_state.get("id"),
                                status_text="completed",
                                progress=100,
                            )
                            fallback_log_state = None
                        break

                    error_msg = generation_result.get("error_message") or "视频生成失败"
                    attempted_tokens_info[-1]["error"] = self._normalize_error_message(error_msg, 240)
                    await self._mark_failed_account_cooldown(current_token, "video", error_msg)
                    # 已创建任务或收到媒体结果后，不换号重提，避免重复生成和扣费。
                    if generation_result.get("submission_uncertain") or response_state.get("generated_assets"):
                        break
                    if fallback_attempt >= video_fallback_attempts:
                        break

                    if self._should_count_token_error(Exception(error_msg)):
                        await self.token_manager.record_error(current_token.id)
                    attempted_token_ids.add(current_token.id)
                    if pending_token_state.get("active") and self.load_balancer:
                        await self.load_balancer.release_pending(current_token.id, for_video_generation=True)
                        pending_token_state["active"] = False

                    fallback_attempt += 1
                    if hasattr(self.flow_client, "clear_request_fingerprint"):
                        self.flow_client.clear_request_fingerprint()
                    await self._update_request_log_progress(
                        request_log_state,
                        token_id=primary_token_id,
                        status_text="video_fallback_switching",
                        progress=4,
                        response_extra={
                            "fallback_attempt": fallback_attempt,
                            "fallback_max_attempts": video_fallback_attempts,
                            "primary_token_email": primary_token_email,
                            "previous_token_id": current_token.id,
                            "previous_token_email": current_token.email,
                            "error": error_msg,
                        },
                    )
                    if stream:
                        yield self._create_stream_chunk(
                            f"⚠️ 当前账号视频生成失败，正在切换其他账号重试 ({fallback_attempt}/{video_fallback_attempts})...\n"
                        )
                    next_token = await self.load_balancer.select_token(
                        for_video_generation=True,
                        model=model,
                        reserve=False,
                        enforce_concurrency_filter=False,
                        track_pending=True,
                        exclude_token_ids=attempted_token_ids,
                    )
                    if not next_token:
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=primary_token_id,
                            status_text="video_fallback_unavailable",
                            progress=4,
                            response_extra={"fallback_attempt": fallback_attempt, "error": "没有其他可用账号"},
                        )
                        generation_result["error_message"] = "视频兜底重试失败：没有其他可用账号"
                        break

                    current_token = next_token
                    current_token = await self.token_manager.ensure_valid_token(current_token)
                    if not current_token:
                        await self.load_balancer.release_pending(next_token.id, for_video_generation=True)
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=primary_token_id,
                            status_text="video_fallback_token_invalid",
                            progress=8,
                            response_extra={"fallback_attempt": fallback_attempt, "error": "备用账号 Token 无效"},
                        )
                        generation_result["error_message"] = "视频兜底重试失败：备用账号 Token 无效"
                        break
                    attempted_token_ids.add(current_token.id)
                    attempted_tokens_info.append({
                        "token_id": current_token.id,
                        "email": current_token.email,
                        "role": f"fallback_{fallback_attempt}"
                    })
                    pending_token_state["active"] = True
                    try:
                        current_project_id = await self.token_manager.ensure_project_exists(current_token.id)
                        await self.flow_client.prefill_remote_browser_pool(
                            project_id=current_project_id,
                            action="VIDEO_GENERATION",
                            token_id=current_token.id,
                        )
                    except Exception as project_error:
                        if pending_token_state.get("active") and self.load_balancer:
                            await self.load_balancer.release_pending(current_token.id, for_video_generation=True)
                            pending_token_state["active"] = False
                        generation_result["error_message"] = f"视频兜底账号项目初始化失败: {project_error}"
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=primary_token_id,
                            status_text="video_fallback_project_failed",
                            progress=22,
                            response_extra={"fallback_attempt": fallback_attempt, "error": str(project_error)},
                        )
                        break

                    fallback_log_state = {
                        "id": await self._log_request(
                            current_token.id,
                            "视频兜底",
                            {
                                **request_payload,
                                "fallback_attempt": fallback_attempt,
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            {
                                "status": "processing",
                                "status_text": "fallback_started",
                                "progress": 22,
                                "fallback_of": request_log_state.get("id"),
                                "fallback_attempt": fallback_attempt,
                                "primary_token_id": primary_token_id,
                                "primary_token_email": primary_token_email,
                            },
                            102,
                            0,
                            status_text="fallback_started",
                            progress=22,
                        ),
                        "progress": 22,
                        "started_at": time.time(),
                    }
            perf_trace["generation_pipeline_ms"] = int((time.time() - generation_pipeline_started_at) * 1000)

            # 6. 记录使用
            if not generation_result.get("success"):
                error_msg = generation_result.get("error_message") or "生成未成功完成"
                debug_logger.log_warning(f"[GENERATION] 生成未成功，不扣次数: {error_msg}")
                if current_token and self._should_count_token_error(error_msg):
                    await self.token_manager.record_error(current_token.id)
                duration = time.time() - start_time
                record_generation_result(generation_type, "failed", duration)
                perf_trace["status"] = "failed"
                perf_trace["total_ms"] = int(duration * 1000)
                perf_trace["error"] = error_msg
                prompt_for_log = prompt if len(prompt) <= 2000 else f"{prompt[:2000]}...(truncated)"

                final_error_body = {"error": error_msg, "performance": perf_trace}
                if fallback_attempt > 0:
                    final_error_body["fallback_attempted"] = fallback_attempt
                    final_error_body["attempted_tokens"] = attempted_tokens_info

                await self._log_request(
                    primary_token_id,
                    request_operation,
                    request_payload,
                    final_error_body,
                    500,
                    duration,
                    log_id=request_log_state.get("id"),
                    status_text="failed",
                    progress=request_log_state.get("progress", 0),
                )
                if not generation_result.get("error_emitted"):
                    if stream:
                        yield self._create_stream_chunk(f"错误: {error_msg}\n")
                    yield self._create_error_response(error_msg, status_code=500)
                return

            is_video = (generation_type == "video")
            await self.token_manager.record_usage(current_token.id, is_video=is_video)

            # 重置错误计数 (请求成功时清空连续错误计数)
            await self.token_manager.record_success(current_token.id)
            self.load_balancer.clear_quota_cooldown(current_token.id, generation_type)

            debug_logger.log_info(f"[GENERATION] ✅ 生成成功完成")

            # 7. 记录成功日志
            duration = time.time() - start_time
            record_generation_result(generation_type, "success", duration)
            perf_trace["status"] = "success"
            perf_trace["total_ms"] = int(duration * 1000)
            # 日志中保留更完整的 prompt，避免管理页只看到过短内容
            prompt_for_log = prompt if len(prompt) <= 2000 else f"{prompt[:2000]}...(truncated)"

            # 构建响应数据，包含生成的URL
            response_data = {
                "status": "success",
                "model": model,
                "prompt": prompt_for_log,
                "performance": perf_trace
            }

            # 添加生成的URL（如果有）
            if response_state.get("url"):
                response_data["url"] = response_state["url"]
            if response_state.get("generated_assets"):
                response_data["generated_assets"] = response_state["generated_assets"]
            if fallback_attempt > 0:
                response_data["fallback_success"] = True
                response_data["fallback_token_id"] = current_token.id
                response_data["fallback_token_email"] = current_token.email
                response_data["attempted_tokens"] = attempted_tokens_info

            image_perf = perf_trace.get("image_generation", {}) if isinstance(perf_trace, dict) else {}
            video_perf = perf_trace.get("video_generation", {}) if isinstance(perf_trace, dict) else {}
            debug_logger.log_info(
                f"[PERF] [{request_id}] total={perf_trace.get('total_ms', 0)}ms, "
                f"select={perf_trace.get('token_select_ms', 0)}ms, "
                f"ensure_at={perf_trace.get('ensure_at_ms', 0)}ms, "
                f"project={perf_trace.get('ensure_project_ms', 0)}ms, "
                f"pipeline={perf_trace.get('generation_pipeline_ms', 0)}ms, "
                f"slot_wait={image_perf.get('slot_wait_ms', 0)}ms, "
                f"launch_queue={image_perf.get('launch_queue_wait_ms', 0)}ms, "
                f"launch_stagger={image_perf.get('launch_stagger_wait_ms', 0)}ms, "
                f"video_slot_wait={video_perf.get('slot_wait_ms', 0)}ms"
            )

            await self._log_request(
                primary_token_id,
                request_operation,
                request_payload,
                response_data,
                200,
                duration,
                log_id=request_log_state.get("id"),
                status_text="completed",
                progress=100,
            )
            return

        except asyncio.CancelledError:
            error_msg = "生成已取消: 客户端连接已断开"
            debug_logger.log_warning(f"[GENERATION] ⚠️ {error_msg}")
            duration = time.time() - start_time
            record_generation_result(generation_type or "unknown", "cancelled", duration)
            perf_trace["status"] = "failed"
            perf_trace["total_ms"] = int(duration * 1000)
            perf_trace["error"] = error_msg
            prompt_for_log = prompt if len(prompt) <= 2000 else f"{prompt[:2000]}...(truncated)"
            await self._log_request(
                primary_token_id if 'primary_token_id' in locals() else (token.id if token else None),
                request_operation if generation_type else "generate_unknown",
                request_payload if 'request_payload' in locals() else {"model": model},
                {"error": error_msg, "performance": perf_trace},
                499,
                duration,
                log_id=request_log_state.get("id"),
                status_text="failed",
                progress=request_log_state.get("progress", 0),
            )
            raise
        except Exception as e:
            error_msg = f"生成失败: {str(e)}"
            debug_logger.log_error(f"[GENERATION] 生成失败: {error_msg}")
            current_active_token = current_token if 'current_token' in locals() else token
            if current_active_token:
                if self._should_count_token_error(e):
                    await self.token_manager.record_error(current_active_token.id)
                else:
                    debug_logger.log_info(
                        f"[GENERATION] 跳过 token 错误计数: token_id={current_active_token.id}, reason={str(e)[:200]}"
                    )

            # 先将最终失败状态落库，再返回错误响应，避免日志停在 102。
            duration = time.time() - start_time
            record_generation_result(generation_type or "unknown", "failed", duration)
            perf_trace["status"] = "failed"
            perf_trace["total_ms"] = int(duration * 1000)
            perf_trace["error"] = error_msg
            prompt_for_log = prompt if len(prompt) <= 2000 else f"{prompt[:2000]}...(truncated)"
            await self._log_request(
                primary_token_id if 'primary_token_id' in locals() else (token.id if token else None),
                request_operation if generation_type else "generate_unknown",
                request_payload if 'request_payload' in locals() else {"model": model},
                {"error": error_msg, "performance": perf_trace},
                500,
                duration,
                log_id=request_log_state.get("id"),
                status_text="failed",
                progress=request_log_state.get("progress", 0),
            )
            if stream:
                yield self._create_stream_chunk(f"错误: {error_msg}\n")
            yield self._create_error_response(error_msg, status_code=500)
        finally:
            active_tok = current_token if 'current_token' in locals() else token
            if pending_token_state.get("active") and active_tok and self.load_balancer:
                await self.load_balancer.release_pending(
                    active_tok.id,
                    for_image_generation=(generation_type == "image"),
                    for_video_generation=(generation_type == "video"),
                )
                pending_token_state["active"] = False


    def _get_no_token_error_message(self, generation_type: str) -> str:
        """获取无可用Token时的详细错误信息"""
        if generation_type == "image":
            return "没有可用的Token进行图片生成。所有Token都处于禁用、冷却、锁定或已过期状态。"
        else:
            return "没有可用的Token进行视频生成。所有Token都处于禁用、冷却、配额耗尽或已过期状态。"

    async def _mark_failed_account_cooldown(self, token, scope: str, error) -> None:
        """移植上游风控/配额降优先级策略，保留本地可配置兜底次数。"""
        error_text = str(error).lower()
        if "public_error_unusual_activity" in error_text:
            self.load_balancer.mark_risk_cooldown(token.id, scope)
        elif "public_error_user_quota_reached" in error_text:
            credits = token.credits
            try:
                credits = await self.token_manager.refresh_credits(token.id, raise_on_error=True)
            except Exception as exc:
                debug_logger.log_warning(f"[QUOTA] 刷新额度失败，保留已知余额: {exc}")
            self.load_balancer.mark_quota_cooldown(token.id, scope, credits=credits)

    def _should_count_token_error(self, error: Exception) -> bool:
        """判断失败是否应计入 token 连续错误。

        reCAPTCHA 获取失败、验证码供应商错误、打码资源不足等问题通常不是账号本身异常；
        若将其纳入连续错误，会在回归测试或代理波动时把 token 自动打成 inactive。
        """
        error_text = str(error or "").strip().lower()
        if not error_text:
            return True

        non_token_fault_markers = (
            "failed to obtain recaptcha token",
            "recaptcha evaluation failed",
            "recaptcha 验证失败",
            "recaptcha 错误",
            "public_error_unusual_activity",
            "public_error_user_quota_reached",
            "too much traffic",
            "error_no_slot_available",
            "打码服务资源不足",
            "打码服务资源阻塞",
            "yescaptcha",
            "capsolver",
            "capmonster",
            "ezcaptcha",
            "public_error_unsafe_generation",
            "invalid argument",
            "invalid_argument",
            "http error 400",
            "safety policy",
            "content policy",
            "project-scoped image upload failed",
            "uploadimage",
            "uploaduserimage",
            "failed to perform, curl",
            "ssl_error_syscall",
        )
        if any(marker in error_text for marker in non_token_fault_markers):
            return False

        if "没有可用的token进行" in error_text:
            return False

        return True

    async def _handle_image_generation(
        self,
        token,
        project_id: str,
        model_config: dict,
        prompt: str,
        images: Optional[List[bytes]],
        stream: bool,
        perf_trace: Optional[Dict[str, Any]] = None,
        generation_result: Optional[Dict[str, Any]] = None,
        response_state: Optional[Dict[str, Any]] = None,
        request_log_state: Optional[Dict[str, Any]] = None,
        pending_token_state: Optional[Dict[str, bool]] = None,
        emit_error_response: bool = True
    ) -> AsyncGenerator:
        """处理图片生成 (同步返回)"""

        if response_state is None:
            response_state = self._create_response_state()

        image_trace: Optional[Dict[str, Any]] = None
        if isinstance(perf_trace, dict):
            image_trace = perf_trace.setdefault("image_generation", {})
            image_trace["input_image_count"] = len(images) if images else 0

        # 不在本地等待图片硬并发槽位；请求一到就直接向上游提交。
        normalized_tier = normalize_user_paygate_tier(token.user_paygate_tier)

        if image_trace is not None:
            image_trace["slot_wait_ms"] = 0

        if images and len(images) > 0:
            await self._update_request_log_progress(request_log_state, token_id=token.id, status_text="uploading_images", progress=28)
        else:
            await self._update_request_log_progress(request_log_state, token_id=token.id, status_text="submitting_image", progress=28)

        try:
            # 上传图片 (如果有)
            upload_started_at = time.time()
            image_inputs = []
            if images and len(images) > 0:
                if stream:
                    yield self._create_stream_chunk(f"上传 {len(images)} 张参考图片...\n")

                # 支持多图输入
                for idx, image_bytes in enumerate(images):
                    media_id = await self.flow_client.upload_image(
                        token.at,
                        image_bytes,
                        model_config["aspect_ratio"],
                        project_id=project_id,
                        token_id=token.id,
                        google_cookies=token.google_cookies,
                    )
                    image_inputs.append({
                        "name": media_id,
                        "imageInputType": "IMAGE_INPUT_TYPE_REFERENCE"
                    })
                    if stream:
                        yield self._create_stream_chunk(f"已上传第 {idx + 1}/{len(images)} 张图片\n")
            if image_trace is not None:
                image_trace["upload_images_ms"] = int((time.time() - upload_started_at) * 1000)

            # 调用生成API
            if stream:
                if images and len(images) > 0:
                    yield self._create_stream_chunk("参考图片上传完成，正在进行打码验证...\n")
                else:
                    yield self._create_stream_chunk("正在进行打码验证并提交图片生成请求...\n")

            async def _image_progress_callback(status_text: str, progress: int):
                await self._update_request_log_progress(
                    request_log_state,
                    token_id=token.id,
                    status_text=status_text,
                    progress=progress,
                )

            native_res_cfg = model_config.get("native_image_resolution")
            can_native_2k = (native_res_cfg == "2k") and (
                normalized_tier in (PAYGATE_TIER_ONE, PAYGATE_TIER_TWO)
            )
            effective_image_resolution = (
                "2k" if can_native_2k else ("1k" if native_res_cfg else None)
            )

            generate_started_at = time.time()
            result, generation_session_id, upstream_trace = await self.flow_client.generate_image(
                at=token.at,
                project_id=project_id,
                prompt=prompt,
                model_name=model_config["model_name"],
                aspect_ratio=model_config["aspect_ratio"],
                image_inputs=image_inputs,
                token_id=token.id,
                token_image_concurrency=token.image_concurrency,
                progress_callback=_image_progress_callback,
                thinking_level=model_config.get("thinking_level"),
                image_resolution=effective_image_resolution,
            )
            if image_trace is not None:
                image_trace["generate_api_ms"] = int((time.time() - generate_started_at) * 1000)
                image_trace["upstream_trace"] = upstream_trace
                attempts = upstream_trace.get("generation_attempts") if isinstance(upstream_trace, dict) else None
                if isinstance(attempts, list) and attempts:
                    first_attempt = attempts[0] if isinstance(attempts[0], dict) else {}
                    image_trace["launch_queue_wait_ms"] = int(first_attempt.get("launch_queue_ms") or 0)
                    image_trace["launch_stagger_wait_ms"] = int(first_attempt.get("launch_stagger_ms") or 0)
            await self._update_request_log_progress(
                request_log_state,
                token_id=token.id,
                status_text="image_generated",
                progress=72,
            )

            # 提取URL和mediaId
            media = result.get("media", [])
            if not media:
                self._mark_generation_failed(generation_result, "\u751f\u6210\u7ed3\u679c\u4e3a\u7a7a")
                if emit_error_response:
                    yield self._create_error_response("生成结果为空", status_code=502)
                else:
                    generation_result["error_emitted"] = False
                return

            image_url = media[0]["image"]["generatedImage"]["fifeUrl"]
            media_id = media[0].get("name")  # 用于 upsample
            response_state["generated_assets"] = {
                "type": "image",
                "origin_image_url": image_url
            }

            # 检查是否需要 upsample
            upsample_resolution = model_config.get("upsample")
            if can_native_2k and upsample_resolution == "UPSAMPLE_IMAGE_RESOLUTION_2K":
                debug_logger.log_info("[IMAGE] Nano Banana 3 原生 2K 直出完成，跳过二次放大")
                if stream:
                    yield self._create_stream_chunk("✅ Nano Banana 3 原生 2K 直出完成\n")
                upsample_resolution = None
            if upsample_resolution and media_id:
                upsample_started_at = time.time()
                resolution_name = "4K" if "4K" in upsample_resolution else "2K"
                await self._update_request_log_progress(request_log_state, token_id=token.id, status_text=f"upsampling_{resolution_name.lower()}", progress=82)

                # 读取超分配置
                gen_cfg = await self.db.get_generation_config() if self.db else None
                auto_upscale = getattr(gen_cfg, "auto_upscale_enabled", True) if gen_cfg else True
                engine = getattr(gen_cfg, "upscale_engine", "lanczos3") if gen_cfg else "lanczos3"

                is_4k = "4K" in upsample_resolution
                is_ultra = (normalized_tier == PAYGATE_TIER_TWO)
                is_pro = (normalized_tier == PAYGATE_TIER_ONE)

                # 4K/2K 分级执行策略：
                # 1. 4K 请求:
                #    - Ultra 账号 -> 调用原生 4K (不软超分)
                #    - Pro 账号   -> 调用原生 2K 底图 -> 本地 Lanczos3 软超分 2x 至 4K
                #    - Free 账号  -> 无法调用官方原生放大，直接下载 1K 原图 -> 本地 Lanczos3 软超分 4x 至 4K
                # 2. 2K 请求:
                #    - Ultra/Pro 账号 -> 调用原生 2K (不软超分)
                #    - Free 账号      -> 直接下载 1K 原图 -> 本地 Lanczos3 软超分 2x 至 2K

                upstream_target_resolution = None
                need_local_super_res = False
                super_res_scale = 2.0

                if is_4k:
                    if is_ultra:
                        upstream_target_resolution = "UPSAMPLE_IMAGE_RESOLUTION_4K"
                        need_local_super_res = False
                    elif is_pro and can_native_2k:
                        upstream_target_resolution = None
                        need_local_super_res = True
                        super_res_scale = 2.0
                    elif is_pro:
                        upstream_target_resolution = "UPSAMPLE_IMAGE_RESOLUTION_2K"
                        need_local_super_res = True
                        super_res_scale = 2.0
                    else:
                        upstream_target_resolution = None
                        need_local_super_res = True
                        super_res_scale = 4.0
                else:
                    if is_ultra or is_pro:
                        upstream_target_resolution = "UPSAMPLE_IMAGE_RESOLUTION_2K"
                        need_local_super_res = False
                    else:
                        upstream_target_resolution = None
                        need_local_super_res = True
                        super_res_scale = 2.0

                encoded_image = None

                if upstream_target_resolution:
                    action_label = "4K 原生放大" if upstream_target_resolution == "UPSAMPLE_IMAGE_RESOLUTION_4K" else "2K 原生放大"
                    if stream:
                        yield self._create_stream_chunk(f"正在进行 Google Flow {action_label}...\n")

                    max_retries = config.flow_max_retries
                    for retry_attempt in range(max_retries):
                        try:
                            encoded_image = await self.flow_client.upsample_image(
                                at=token.at,
                                project_id=project_id,
                                media_id=media_id,
                                target_resolution=upstream_target_resolution,
                                user_paygate_tier=normalized_tier,
                                session_id=generation_session_id,
                                token_id=token.id
                            )
                            if encoded_image:
                                break
                        except Exception as e:
                            error_str = str(e)
                            debug_logger.log_error(f"[UPSAMPLE] 上游放大失败 (尝试 {retry_attempt + 1}/{max_retries}): {error_str}")
                            retry_reason = self.flow_client._get_retry_reason(error_str)
                            if retry_reason and retry_attempt < max_retries - 1:
                                if stream:
                                    yield self._create_stream_chunk(f"⚠️ 放大遇到{retry_reason}，正在重试 ({retry_attempt + 2}/{max_retries})...\n")
                                await asyncio.sleep(1)
                                continue
                            else:
                                break

                    if encoded_image and need_local_super_res and auto_upscale:
                        if stream:
                            yield self._create_stream_chunk(f"✅ 2K 原生底图就绪，正在进行本地 4K 高清超分 ({engine})...\n")
                        try:
                            if str(encoded_image).startswith("http://") or str(encoded_image).startswith("https://"):
                                dl_name = await self.file_cache.download_and_cache(encoded_image, "image")
                                raw_bytes = (self.file_cache.cache_dir / dl_name).read_bytes()
                                upscaled_bytes = ImageUpscaler.upscale_bytes(raw_bytes, scale=super_res_scale, engine=engine)
                                encoded_image = base64.b64encode(upscaled_bytes).decode("ascii")
                            else:
                                encoded_image = ImageUpscaler.upscale_base64(encoded_image, scale=super_res_scale, engine=engine)
                            debug_logger.log_info(f"[UPSAMPLE] 2K 原生底图已通过 {engine} 超分至 4K")
                        except Exception as up_err:
                            debug_logger.log_error(f"[UPSAMPLE] 2K -> 4K 超分失败: {up_err}")

                # 如果无需上游或上游失败，由本地软超分补齐
                if not encoded_image and need_local_super_res and auto_upscale:
                    fallback_label = "4K" if is_4k else "2K"
                    debug_logger.log_info(f"[UPSAMPLE] 启用本地 1K -> {fallback_label} 超分补齐 ({engine})")
                    if stream:
                        yield self._create_stream_chunk(f"正在下载 1K 底图并进行本地 {fallback_label} 超分补齐 ({engine})...\n")
                    try:
                        cached_filename = await self.file_cache.download_and_cache(image_url, "image")
                        origin_bytes = (self.file_cache.cache_dir / cached_filename).read_bytes()
                        upscaled_bytes = ImageUpscaler.upscale_bytes(origin_bytes, scale=super_res_scale, engine=engine)
                        encoded_image = base64.b64encode(upscaled_bytes).decode("ascii")
                    except Exception as e:
                        debug_logger.log_error(f"[UPSAMPLE] 1K 底图软超分失败: {e}")

                if encoded_image:
                    debug_logger.log_info(f"[UPSAMPLE] 图片已放大到 {resolution_name}")
                    if stream:
                        yield self._create_stream_chunk(f"✅ 图片已完成 {resolution_name} 交付\n")

                    # 2K/4K 图片统一落盘为真实文件，日志里只保留链接。
                    response_state["generated_assets"] = {
                        "type": "image",
                        "origin_image_url": image_url,
                        "upscaled_image": {
                            "resolution": resolution_name
                        }
                    }

                    try:
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=token.id,
                            status_text="caching_image",
                            progress=90,
                        )
                        if stream:
                            yield self._create_stream_chunk(f"缓存 {resolution_name} 图片中...\n")
                        if str(encoded_image).startswith("http://") or str(encoded_image).startswith("https://"):
                            dl_name = await self.file_cache.download_and_cache(encoded_image, "image")
                            raw_bytes = (self.file_cache.cache_dir / dl_name).read_bytes()
                            encoded_image = base64.b64encode(raw_bytes).decode("ascii")
                        cached_filename = await self.file_cache.cache_base64_image(encoded_image, resolution_name)
                        local_url = f"{self._get_base_url(response_state)}/tmp/{cached_filename}"
                        response_state["url"] = local_url
                        response_state["generated_assets"]["upscaled_image"]["local_url"] = local_url
                        response_state["generated_assets"]["upscaled_image"]["url"] = local_url
                        self._mark_generation_succeeded(generation_result)
                        if stream:
                            yield self._create_stream_chunk(f"✅ {resolution_name} 图片缓存成功\n")
                            yield self._create_stream_chunk(
                                f"![Generated Image]({local_url})",
                                finish_reason="stop"
                            )
                        else:
                            yield self._create_completion_response(
                                local_url,
                                media_type="image"
                            )
                        if image_trace is not None:
                            image_trace["upsample_ms"] = int((time.time() - upsample_started_at) * 1000)
                        return
                    except Exception as e:
                        debug_logger.log_error(f"Failed to cache {resolution_name} image: {str(e)}")
                        response_state["url"] = image_url
                        response_state["generated_assets"]["upscaled_image"]["local_url"] = None
                        response_state["generated_assets"]["upscaled_image"]["url"] = image_url
                        response_state["generated_assets"]["upscaled_image"]["delivery_mode"] = "inline_base64_fallback"
                        self._mark_generation_succeeded(generation_result)
                        base64_url = f"data:image/jpeg;base64,{encoded_image}"
                        if stream:
                            cache_error = self._normalize_error_message(e, max_length=120)
                            yield self._create_stream_chunk(f"⚠️ 缓存失败: {cache_error}，返回内联图片...\n")
                            yield self._create_stream_chunk(
                                f"![Generated Image]({base64_url})",
                                finish_reason="stop"
                            )
                        else:
                            yield self._create_completion_response(
                                base64_url,
                                media_type="image"
                            )
                        if image_trace is not None:
                            image_trace["upsample_ms"] = int((time.time() - upsample_started_at) * 1000)
                        return
                else:
                    debug_logger.log_warning("[UPSAMPLE] 放大失败，未能获取放大图像，回退到原图")
                    if stream:
                        yield self._create_stream_chunk("⚠️ 放大失败，准备交付原图...\n")

                if image_trace is not None:
                    image_trace["upsample_ms"] = int((time.time() - upsample_started_at) * 1000)

            local_url = image_url
            cache_started_at = time.time()
            if config.cache_enabled:
                await self._update_request_log_progress(
                    request_log_state,
                    token_id=token.id,
                    status_text="caching_image",
                    progress=90,
                )
                if stream:
                    yield self._create_stream_chunk("正在缓存 1K 图片文件...\n")
                try:
                    cached_filename = await self.file_cache.download_and_cache(image_url, "image")
                    local_url = f"{self._get_base_url(response_state)}/tmp/{cached_filename}"
                    if stream:
                        yield self._create_stream_chunk("✅ 1K 图片缓存成功,准备返回缓存地址...\n")
                except Exception as e:
                    debug_logger.log_error(f"Failed to cache 1K image: {str(e)}")
                    local_url = image_url
                    if stream:
                        cache_error = self._normalize_error_message(e, max_length=120)
                        yield self._create_stream_chunk(f"⚠️ 缓存失败: {cache_error}\n正在返回源链接...\n")
            elif stream:
                yield self._create_stream_chunk("缓存已关闭,正在返回官方图片链接...\n")
            if image_trace is not None:
                image_trace["cache_image_ms"] = int((time.time() - cache_started_at) * 1000)

            # 返回结果
            # 存储URL用于日志记录
            response_state["url"] = local_url
            response_state["generated_assets"] = {
                "type": "image",
                "origin_image_url": image_url,
                "final_image_url": local_url
            }
            self._mark_generation_succeeded(generation_result)

            if stream:
                yield self._create_stream_chunk(
                    f"![Generated Image]({local_url})",
                    finish_reason="stop"
                )
            else:
                yield self._create_completion_response(
                    local_url,  # 直接传URL,让方法内部格式化
                    media_type="image"
                )

        finally:
            pass

    async def _handle_video_generation(
        self,
        token,
        project_id: str,
        model_config: dict,
        prompt: str,
        images: Optional[List[bytes]],
        stream: bool,
        perf_trace: Optional[Dict[str, Any]] = None,
        generation_result: Optional[Dict[str, Any]] = None,
        response_state: Optional[Dict[str, Any]] = None,
        request_log_state: Optional[Dict[str, Any]] = None,
        pending_token_state: Optional[Dict[str, bool]] = None,
        video_media_id: Optional[str] = None,
        emit_error_response: bool = True,
    ) -> AsyncGenerator:
        """处理视频生成 (异步轮询)"""

        if response_state is None:
            response_state = self._create_response_state()

        video_trace: Optional[Dict[str, Any]] = None
        if isinstance(perf_trace, dict):
            video_trace = perf_trace.setdefault("video_generation", {})
            video_trace["input_image_count"] = len(images) if images else 0

        # 不在本地等待视频硬并发槽位；请求一到就直接向上游提交。
        normalized_tier = normalize_user_paygate_tier(token.user_paygate_tier)

        if video_trace is not None:
            video_trace["slot_wait_ms"] = 0

        await self._update_request_log_progress(request_log_state, token_id=token.id, status_text="preparing_video", progress=24)

        try:
            # 获取模型类型和配置
            video_type = model_config.get("video_type")
            supports_images = model_config.get("supports_images", False)
            min_images = model_config.get("min_images", 0)
            max_images = model_config.get("max_images", 0)
            use_v2_model_config = bool(model_config.get("use_v2_model_config", False))

            # 根据账号tier自动调整模型 key
            user_tier = normalized_tier

            original_model_key = model_config["model_key"]
            model_key, tier_message = self._resolve_video_model_key_for_tier(model_config, user_tier)
            if tier_message:
                if stream:
                    yield self._create_stream_chunk(f"{tier_message}\n")
                debug_logger.log_info(f"[VIDEO] 账号层级模型调整: {original_model_key} -> {model_key}")
            elif user_tier == "PAYGATE_TIER_TWO" and original_model_key == model_key:
                debug_logger.log_info(f"[VIDEO] TIER_TWO 账号，未找到有效 ultra 变体，保持模型: {model_key}")

            # 更新 model_config 中的 model_key
            model_config = dict(model_config)  # 创建副本避免修改原配置
            model_config["model_key"] = model_key

            # 图片数量
            image_count = len(images) if images else 0

            # ========== 验证和处理图片 ==========

            # T2V: 文生视频 - 不支持图片
            if video_type == "t2v":
                if image_count > 0:
                    if stream:
                        yield self._create_stream_chunk("⚠️ 文生视频模型不支持上传图片,将忽略图片仅使用文本提示词生成\n")
                    debug_logger.log_warning(f"[T2V] 模型 {model_config['model_key']} 不支持图片,已忽略 {image_count} 张图片")
                images = None  # 清空图片
                image_count = 0

            # Omni: 无图走 T2V，有图走当前上游 Reference Images 直连链路
            elif video_type == "omni":
                if max_images is not None and image_count > max_images:
                    error_msg = f"Omni 模型最多支持 {max_images} 张参考图，当前提供了 {image_count} 张"
                    if stream and emit_error_response:
                        yield self._create_stream_chunk(f"{error_msg}\n")
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        yield self._create_error_response(error_msg, status_code=400)
                    else:
                        generation_result["error_emitted"] = False
                    return

            # I2V: 首尾帧模型 - 需要1-2张图片
            elif video_type == "i2v":
                if image_count < min_images or image_count > max_images:
                    error_msg = f"首尾帧模型需要 {min_images}-{max_images} 张图片，当前提供了 {image_count} 张"
                    if stream and emit_error_response:
                        yield self._create_stream_chunk(f"{error_msg}\n")
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        yield self._create_error_response(error_msg, status_code=400)
                    else:
                        generation_result["error_emitted"] = False
                    return

            # R2V: 多图生成 - 当前上游协议最多 3 张参考图
            elif video_type == "r2v":
                if max_images is not None and image_count > max_images:
                    error_msg = f"多图视频模型最多支持 {max_images} 张参考图，当前提供了 {image_count} 张"
                    if stream and emit_error_response:
                        yield self._create_stream_chunk(f"{error_msg}\n")
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        yield self._create_error_response(error_msg, status_code=400)
                    else:
                        generation_result["error_emitted"] = False
                    return

            # ========== 上传图片 ==========
            start_media_id = None
            end_media_id = None
            reference_images = []

            # I2V: 首尾帧处理
            if video_type == "i2v" and images:
                if image_count == 1:
                    # 只有1张图: 仅作为首帧
                    if stream:
                        yield self._create_stream_chunk("上传首帧图片...\n")
                    start_media_id = await self.flow_client.upload_image(
                        token.at, images[0], model_config["aspect_ratio"], project_id=project_id,
                        token_id=token.id, google_cookies=token.google_cookies,
                    )
                    debug_logger.log_info(f"[I2V] 仅上传首帧: {start_media_id}")

                elif image_count == 2:
                    # 2张图: 首帧+尾帧
                    if stream:
                        yield self._create_stream_chunk("上传首帧和尾帧图片...\n")
                    start_media_id = await self.flow_client.upload_image(
                        token.at, images[0], model_config["aspect_ratio"], project_id=project_id,
                        token_id=token.id, google_cookies=token.google_cookies,
                    )
                    end_media_id = await self.flow_client.upload_image(
                        token.at, images[1], model_config["aspect_ratio"], project_id=project_id,
                        token_id=token.id, google_cookies=token.google_cookies,
                    )
                    debug_logger.log_info(f"[I2V] 上传首尾帧: {start_media_id}, {end_media_id}")

            # R2V: 多图处理
            elif video_type == "r2v" and images:
                if stream:
                    yield self._create_stream_chunk(f"上传 {image_count} 张参考图片...\n")

                for img in images:
                    media_id = await self.flow_client.upload_image(
                        token.at, img, model_config["aspect_ratio"], project_id=project_id,
                        token_id=token.id, google_cookies=token.google_cookies,
                    )
                    reference_images.append({
                        "imageUsageType": "IMAGE_USAGE_TYPE_ASSET",
                        "mediaId": media_id
                    })
                debug_logger.log_info(f"[R2V] 上传了 {len(reference_images)} 张参考图片")

            # Omni 1.1: 1 张为首帧，2 张为首尾帧，3 张以上才走参考图模式。
            elif video_type == "omni" and images:
                if stream:
                    yield self._create_stream_chunk(f"上传 {image_count} 张 Omni 1.1 参考图片...\n")

                uploaded_ids = []
                for img in images[:2] if image_count <= 2 else images:
                    media_id = await self.flow_client.upload_image(
                        token.at, img, model_config["aspect_ratio"], project_id=project_id,
                        token_id=token.id, google_cookies=token.google_cookies,
                    )
                    uploaded_ids.append(media_id)
                if image_count <= 2:
                    start_media_id = uploaded_ids[0]
                    end_media_id = uploaded_ids[1] if image_count == 2 else None
                    debug_logger.log_info(
                        f"[VIDEO OMNI-I2V] 上传首帧{'+尾帧' if end_media_id else ''}: {uploaded_ids}"
                    )
                else:
                    reference_images = [
                        {
                            "imageUsageType": "IMAGE_USAGE_TYPE_ASSET",
                            "mediaId": media_id,
                        }
                        for media_id in uploaded_ids
                    ]
                    debug_logger.log_info(f"[VIDEO OMNI-R2V] 上传了 {len(reference_images)} 张参考图片")

            # ========== 调用生成API ==========
            if stream:
                yield self._create_stream_chunk("提交视频生成任务...\n")
            submit_started_at = time.time()

            # I2V: 首尾帧生成
            if video_type == "i2v" and start_media_id:
                if end_media_id:
                    # 有首尾帧
                    result = await self.flow_client.generate_video_start_end(
                        at=token.at,
                        project_id=project_id,
                        prompt=prompt,
                        model_key=model_config["model_key"],
                        aspect_ratio=model_config["aspect_ratio"],
                        start_media_id=start_media_id,
                        end_media_id=end_media_id,
                        use_v2_model_config=use_v2_model_config,
                        user_paygate_tier=normalized_tier,
                        token_id=token.id,
                        token_video_concurrency=token.video_concurrency,
                    )
                else:
                    # 只有首帧 - 需要去掉 model_key 中的 _fl
                    # 情况1: _fl_ 在中间 (如 veo_3_1_i2v_s_fast_fl_ultra_relaxed -> veo_3_1_i2v_s_fast_ultra_relaxed)
                    # 情况2: _fl 在结尾 (如 veo_3_1_i2v_s_fast_ultra_fl -> veo_3_1_i2v_s_fast_ultra)
                    actual_model_key = model_config["model_key"].replace("_fl_", "_")
                    if actual_model_key.endswith("_fl"):
                        actual_model_key = actual_model_key[:-3]
                    debug_logger.log_info(f"[I2V] 单帧模式，model_key: {model_config['model_key']} -> {actual_model_key}")
                    result = await self.flow_client.generate_video_start_image(
                        at=token.at,
                        project_id=project_id,
                        prompt=prompt,
                        model_key=actual_model_key,
                        aspect_ratio=model_config["aspect_ratio"],
                        start_media_id=start_media_id,
                        use_v2_model_config=use_v2_model_config,
                        user_paygate_tier=normalized_tier,
                        token_id=token.id,
                        token_video_concurrency=token.video_concurrency,
                    )

            # R2V: 多图生成
            elif video_type == "r2v" and reference_images:
                result = await self.flow_client.generate_video_reference_images(
                    at=token.at,
                    project_id=project_id,
                    prompt=prompt,
                    model_key=model_config["model_key"],
                    aspect_ratio=model_config["aspect_ratio"],
                    reference_images=reference_images,
                    user_paygate_tier=normalized_tier,
                    token_id=token.id,
                    token_video_concurrency=token.video_concurrency,
                )

            # Omni: 单图首帧，双图首尾帧
            elif video_type == "omni" and start_media_id:
                disp_name = model_config.get("reference_model_display_name", "Omni")
                if stream:
                    yield self._create_stream_chunk(
                        f"提交 {disp_name} 首尾帧视频任务...\n" if end_media_id
                        else f"提交 {disp_name} 首帧视频任务...\n"
                    )
                if end_media_id:
                    result = await self.flow_client.generate_video_start_end(
                        at=token.at,
                        project_id=project_id,
                        prompt=prompt,
                        model_key=model_config.get("start_end_model_key", "macaron_cookie_i2v_fl_8s"),
                        aspect_ratio=model_config["aspect_ratio"],
                        start_media_id=start_media_id,
                        end_media_id=end_media_id,
                        use_v2_model_config=True,
                        user_paygate_tier=normalized_tier,
                        token_id=token.id,
                        token_video_concurrency=token.video_concurrency,
                    )
                else:
                    result = await self.flow_client.generate_video_start_image(
                        at=token.at,
                        project_id=project_id,
                        prompt=prompt,
                        model_key=model_config.get("first_frame_model_key", "macaron_cookie_i2v_8s"),
                        aspect_ratio=model_config["aspect_ratio"],
                        start_media_id=start_media_id,
                        use_v2_model_config=True,
                        user_paygate_tier=normalized_tier,
                        token_id=token.id,
                        token_video_concurrency=token.video_concurrency,
                    )

            # Omni: 参考图生成
            elif video_type == "omni" and reference_images:
                disp_name = model_config.get("reference_model_display_name", "Omni")
                if stream:
                    yield self._create_stream_chunk(f"提交 {disp_name} 多参考图视频任务...\n")
                result = await self.flow_client.generate_video_reference_images(
                    at=token.at,
                    project_id=project_id,
                    prompt=prompt,
                    model_key=model_config.get("reference_model_key", "macaron_cookie_r2v_8s"),
                    aspect_ratio=model_config["aspect_ratio"],
                    reference_images=reference_images,
                    user_paygate_tier=normalized_tier,
                    token_id=token.id,
                    token_video_concurrency=token.video_concurrency,
                )

            # Extend: 视频续写
            elif video_type == "extend":
                if not video_media_id:
                    error_msg = "视频续写需要提供源视频的 mediaGenerationId，请在 image_url 中传入 extend://VIDEO_MEDIA_ID"
                    if stream and emit_error_response:
                        yield self._create_stream_chunk(f"{error_msg}\n")
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        yield self._create_error_response(error_msg, status_code=400)
                    else:
                        generation_result["error_emitted"] = False
                    return

                debug_logger.log_info(f"[EXTEND] 续写视频: {video_media_id}")
                if stream:
                    yield self._create_stream_chunk(f"视频续写任务提交中，源视频: {video_media_id[:8]}...\n")
                result = await self.flow_client.generate_video_extend(
                    at=token.at,
                    project_id=project_id,
                    prompt=prompt,
                    video_media_id=video_media_id,
                    model_key=model_config["model_key"],
                    aspect_ratio=model_config["aspect_ratio"],
                    user_paygate_tier=normalized_tier,
                    token_id=token.id,
                    token_video_concurrency=token.video_concurrency,
                )

            # T2V 或 R2V无图: 纯文本生成
            else:
                result = await self.flow_client.generate_video_text(
                    at=token.at,
                    project_id=project_id,
                    prompt=prompt,
                    model_key=model_config["model_key"],
                    aspect_ratio=model_config["aspect_ratio"],
                    use_v2_model_config=use_v2_model_config,
                    user_paygate_tier=normalized_tier,
                    token_id=token.id,
                    token_video_concurrency=token.video_concurrency,
                )
            if video_trace is not None:
                video_trace["submit_generation_ms"] = int((time.time() - submit_started_at) * 1000)

            # 获取task_id和operations
            operations = result.get("operations", [])
            if not operations:
                self._mark_generation_failed(generation_result, "生成任务创建失败")
                if emit_error_response:
                    yield self._create_error_response("生成任务创建失败", status_code=502)
                else:
                    generation_result["error_emitted"] = False
                return

            operation = operations[0]
            task_id = operation["operation"]["name"]
            scene_id = operation.get("sceneId")

            # 保存Task到数据库
            task = Task(
                task_id=task_id,
                token_id=token.id,
                model=model_config["model_key"],
                prompt=prompt,
                status="processing",
                scene_id=scene_id
            )
            await self.db.create_task(task)
            await self._update_request_log_progress(
                request_log_state,
                token_id=token.id,
                status_text="video_submitted",
                progress=45,
                response_extra={"task_id": task_id, "scene_id": scene_id},
            )

            # 轮询结果
            if stream:
                yield self._create_stream_chunk(f"视频生成中...\n")

            # 检查是否需要放大
            upsample_config = model_config.get("upsample")

            # 如果是 extend，传入源视频 media_id 用于后续拼接
            extend_source_id = video_media_id if video_type == "extend" else None
            async for chunk in self._poll_video_result(
                token,
                project_id,
                operations,
                stream,
                upsample_config,
                generation_result,
                response_state,
                request_log_state,
                extend_source_media_id=extend_source_id,
                emit_error_response=emit_error_response,
            ):
                yield chunk

        finally:
            pass

    async def _poll_video_result(
        self,
        token,
        project_id: str,
        operations: List[Dict],
        stream: bool,
        upsample_config: Optional[Dict] = None,
        generation_result: Optional[Dict[str, Any]] = None,
        response_state: Optional[Dict[str, Any]] = None,
        request_log_state: Optional[Dict[str, Any]] = None,
        extend_source_media_id: Optional[str] = None,
        emit_error_response: bool = True,
    ) -> AsyncGenerator:
        """轮询视频生成结果
        
        Args:
            upsample_config: 放大配置 {"resolution": "VIDEO_RESOLUTION_4K", "model_key": "veo_3_1_upsampler_4k"}
        """

        if response_state is None:
            response_state = self._create_response_state()

        max_attempts = config.max_poll_attempts
        poll_interval = config.poll_interval
        
        # 如果需要放大，轮询次数加倍（放大可能需要 30 分钟）
        if upsample_config:
            max_attempts = max_attempts * 3  # 放大需要更长时间

        consecutive_poll_errors = 0
        last_poll_error: Optional[Exception] = None
        max_consecutive_poll_errors = 3
        successful_without_url_count = 0
        max_successful_without_url_count = 40

        for attempt in range(max_attempts):
            await asyncio.sleep(poll_interval)

            try:
                result = await self.flow_client.check_video_status(
                    token.at, operations, token_id=token.id, google_cookies=token.google_cookies
                )
                checked_operations = result.get("operations", [])
                consecutive_poll_errors = 0
                last_poll_error = None

                if not checked_operations:
                    continue

                operation = checked_operations[0]
                status = operation.get("status")

                # 状态更新 - 每20秒报告一次 (poll_interval=3秒, 20秒约7次轮询)
                progress_update_interval = 7  # 每7次轮询 = 21秒
                if stream and attempt % progress_update_interval == 0:  # 每20秒报告一次
                    progress = min(int((attempt / max_attempts) * 100), 95)
                    await self._update_request_log_progress(request_log_state, token_id=token.id, status_text="video_polling", progress=max(45, progress), response_extra={"upstream_status": status})
                    yield self._create_stream_chunk(f"生成进度: {progress}%\n")

                # 检查状态
                if status == "MEDIA_GENERATION_STATUS_SUCCESSFUL":
                    try:
                        resolved_video = await self._resolve_video_asset(token, operation)
                    except Exception as redirect_error:
                        media_name = (
                            operation.get("mediaName")
                            or operation.get("name")
                            or operation["operation"].get("name")
                        )
                        error_msg = f"视频生成成功但获取媒体地址失败: {self._normalize_error_message(redirect_error)}"
                        debug_logger.log_warning(
                            f"[VIDEO POLL] 获取视频URL失败: media={media_name}, error={redirect_error}"
                        )
                        successful_without_url_count += 1
                        await self._update_request_log_progress(
                            request_log_state,
                            token_id=token.id,
                            status_text="video_waiting_url",
                            progress=min(95, 45 + successful_without_url_count),
                            response_extra={
                                "upstream_status": status,
                                "successful_without_url_count": successful_without_url_count,
                            },
                        )
                        if stream and successful_without_url_count == 1:
                            yield self._create_stream_chunk("视频已生成，正在等待上游返回下载地址...\n")
                        if successful_without_url_count < max_successful_without_url_count:
                            continue

                        await self._fail_video_task(checked_operations, error_msg)
                        self._mark_generation_failed(generation_result, error_msg)
                        yield self._create_error_response(error_msg, status_code=502)
                        return

                    video_url = resolved_video["video_url"]
                    video_media_id = resolved_video["video_media_id"]
                    aspect_ratio = resolved_video["aspect_ratio"]
                    media_name = resolved_video["media_name"]
                    metadata = resolved_video["metadata"]
                    video_info = resolved_video["video_info"]

                    if not video_url:
                        media_name_for_fetch = (
                            operation.get("mediaName")
                            or operation["operation"].get("name", "")
                        )
                        if media_name_for_fetch:
                            if stream:
                                yield self._create_stream_chunk("视频生成完成，正在下载视频文件...\n")
                            try:
                                media_result = await self.flow_client.get_media(
                                    token.at, media_name_for_fetch
                                )
                                encoded_video = (
                                    media_result.get("video", {}).get("encodedVideo", "")
                                )
                                if encoded_video:
                                    cached_filename = await self.file_cache.cache_base64_video(
                                        encoded_video
                                    )
                                    video_url = f"{self._get_base_url(response_state)}/tmp/{cached_filename}"
                                    video_info["fifeUrl"] = video_url
                                    debug_logger.log_info(
                                        f"[VIDEO] Video fetched via get_media and cached: {cached_filename}"
                                    )
                                else:
                                    debug_logger.log_error(
                                        "[VIDEO] get_media returned empty encodedVideo"
                                    )
                            except Exception as fetch_err:
                                debug_logger.log_error(
                                    f"[VIDEO] Failed to fetch video via get_media: {fetch_err}"
                                )

                    if not video_url:
                        error_msg = "视频生成成功但未获取到媒体地址"
                        await self._fail_video_task(checked_operations, error_msg)
                        self._mark_generation_failed(generation_result, error_msg)
                        if emit_error_response:
                            yield self._create_error_response(error_msg, status_code=502)
                        else:
                            generation_result["error_emitted"] = False
                        return

                    video_info["url"] = video_url
                    video_info["mediaName"] = media_name
                    video_info["mediaGenerationId"] = video_media_id
                    metadata.setdefault("video", video_info)
                    operation["operation"]["metadata"] = metadata

                    # ========== 视频放大处理 ==========
                    if upsample_config and video_media_id:
                        if stream:
                            resolution_name = "4K" if "4K" in upsample_config["resolution"] else "1080P"
                            yield self._create_stream_chunk(f"\n视频生成完成，开始 {resolution_name} 放大处理...（可能需要 30 分钟）\n")
                        
                        try:
                            # 提交放大任务
                            upsample_result = await self.flow_client.upsample_video(
                                at=token.at,
                                project_id=project_id,
                                video_media_id=video_media_id,
                                aspect_ratio=aspect_ratio,
                                resolution=upsample_config["resolution"],
                                model_key=upsample_config["model_key"],
                                user_paygate_tier=normalized_tier,
                                token_id=token.id,
                                token_video_concurrency=token.video_concurrency,
                            )
                            
                            upsample_operations = upsample_result.get("operations", [])
                            if upsample_operations:
                                if stream:
                                    yield self._create_stream_chunk("放大任务已提交，继续轮询...\n")
                                
                                # 递归轮询放大结果（不再放大）
                                async for chunk in self._poll_video_result(
                                    token,
                                    project_id,
                                    upsample_operations,
                                    stream,
                                    None,
                                    generation_result,
                                    response_state,
                                    request_log_state,
                                ):
                                    yield chunk
                                return
                            else:
                                if stream:
                                    yield self._create_stream_chunk("⚠️ 放大任务创建失败，返回原始视频\n")
                        except Exception as e:
                            debug_logger.log_error(f"Video upsample failed: {str(e)}")
                            if stream:
                                yield self._create_stream_chunk(f"⚠️ 放大失败: {str(e)}，返回原始视频\n")

                    # ========== Extend 视频拼接 ==========
                    if extend_source_media_id and video_media_id:
                        try:
                            if stream:
                                yield self._create_stream_chunk("\n视频续写完成，正在拼接完整视频...\n")
                            debug_logger.log_info(f"[CONCAT] 开始拼接: original={extend_source_media_id[:12]}..., extend={video_media_id[:12]}...")
                            
                            # 提交拼接任务
                            concat_result = await self.flow_client.run_concatenation(
                                at=token.at,
                                original_media_id=extend_source_media_id,
                                extend_media_id=video_media_id,
                            )
                            
                            # 获取 operation name
                            concat_op = concat_result.get("operation", {}).get("operation", {}).get("name", "")
                            if concat_op:
                                if stream:
                                    yield self._create_stream_chunk("拼接任务已提交，等待完成...\n")
                                
                                # 轮询拼接状态
                                concat_status = await self.flow_client.poll_concatenation_status(
                                    at=token.at,
                                    operation_name=concat_op,
                                    timeout=300,
                                    poll_interval=3,
                                )
                                
                                concat_url = concat_status.get("outputUri", "")
                                if concat_url:
                                    # 如果是本地路径（/tmp/xxx.mp4），构造完整 URL
                                    if concat_url.startswith("/tmp/"):
                                        server_host = config.server_host or "0.0.0.0"
                                        server_port = config.server_port or 8000
                                        # 对外使用 localhost
                                        host = "localhost" if server_host == "0.0.0.0" else server_host
                                        concat_url = f"http://{host}:{server_port}{concat_url}"
                                    video_url = concat_url  # 替换为拼接后的完整视频 URL
                                    if stream:
                                        yield self._create_stream_chunk("✅ 视频拼接完成！返回 16s 完整视频\n")
                                    debug_logger.log_info(f"[CONCAT] 拼接成功: {concat_url[:80]}...")
                                else:
                                    if stream:
                                        yield self._create_stream_chunk("⚠️ 拼接完成但无 URL，返回续写片段\n")
                            else:
                                debug_logger.log_warning("[CONCAT] 拼接任务创建失败，返回续写片段")
                                if stream:
                                    yield self._create_stream_chunk("⚠️ 拼接任务创建失败，返回续写片段\n")
                        except Exception as e:
                            import traceback
                            debug_logger.log_error(f"[CONCAT] 拼接失败: {str(e)}")
                            debug_logger.log_error(f"[CONCAT] traceback: {traceback.format_exc()}")
                            if stream:
                                yield self._create_stream_chunk(f"⚠️ 拼接失败: {str(e)}，返回续写片段\n")
                            # 拼接失败不影响返回，继续使用 extend 片段的 URL

                    # 缓存视频 (如果启用)
                    local_url = video_url
                    if config.cache_enabled:
                        await self._update_request_log_progress(request_log_state, token_id=token.id, status_text="caching_video", progress=92)
                        try:
                            if stream:
                                yield self._create_stream_chunk("正在缓存视频文件...\n")
                            cached_filename = await self.file_cache.download_and_cache(video_url, "video")
                            local_url = f"{self._get_base_url(response_state)}/tmp/{cached_filename}"
                            if stream:
                                yield self._create_stream_chunk("✅ 视频缓存成功,准备返回缓存地址...\n")
                        except Exception as e:
                            debug_logger.log_error(f"Failed to cache video: {str(e)}")
                            # 缓存失败不影响结果返回,使用原始URL
                            local_url = video_url
                            if stream:
                                cache_error = self._normalize_error_message(e, max_length=120)
                                yield self._create_stream_chunk(f"⚠️ 缓存失败: {cache_error}\n正在返回源链接...\n")
                    else:
                        if stream:
                            yield self._create_stream_chunk("缓存已关闭,正在返回源链接...\n")

                    # 更新数据库
                    task_id = operation["operation"]["name"]
                    await self.db.update_task(
                        task_id,
                        status="completed",
                        progress=100,
                        result_urls=[local_url],
                        completed_at=time.time()
                    )

                    # 存储URL用于日志记录
                    response_state["url"] = local_url
                    response_state["generated_assets"] = {
                        "type": "video",
                        "final_video_url": local_url,
                        "mediaGenerationId": video_media_id,
                        "mediaName": media_name,
                        "aspectRatio": aspect_ratio,
                        "model": resolved_video.get("model"),
                        "duration": resolved_video.get("duration"),
                    }

                    # 返回结果
                    self._mark_generation_succeeded(generation_result)

                    if stream:
                        yield self._create_stream_chunk(
                            f"<video src='{local_url}' data-media-id='{video_media_id}' controls style='max-width:100%'></video>",
                            finish_reason="stop"
                        )

                    else:
                        yield self._create_completion_response(
                            local_url,  # 直接传URL,让方法内部格式化
                            media_type="video"
                        )
                    return

                elif status == "MEDIA_GENERATION_STATUS_FAILED":
                    # 生成失败 - 提取错误信息
                    error_info = operation.get("operation", {}).get("error", {})
                    error_code = error_info.get("code", "unknown")
                    error_message = error_info.get("message", "未知错误")
                    
                    # 更新数据库任务状态
                    await self._fail_video_task(
                        checked_operations,
                        f"{error_message} (code: {error_code})"
                    )
                    
                    # 返回友好的错误消息，提示用户重试
                    friendly_error = f"视频生成失败: {error_message}，请重试"
                    self._mark_generation_failed(generation_result, friendly_error)
                    if emit_error_response:
                        if stream:
                            yield self._create_stream_chunk(f"错误: {friendly_error}\n")
                        yield self._create_error_response(friendly_error, status_code=502)
                    else:
                        generation_result["error_emitted"] = False
                    return

                elif status.startswith("MEDIA_GENERATION_STATUS_ERROR"):
                    # ??????
                    error_msg = f"视频生成失败: {status}"
                    await self._fail_video_task(checked_operations, error_msg)
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        yield self._create_error_response(error_msg, status_code=502)
                    else:
                        generation_result["error_emitted"] = False
                    return
                    
                elif status == "MEDIA_GENERATION_STATUS_ACTIVE" and attempt > 80:
                    # 如果持续4分钟（80次 * 3秒 = 240秒）依然是 ACTIVE 状态，则判定为卡死
                    error_msg = "视频生成超时 (上游卡顿超过4分钟，已自动取消)"
                    await self._fail_video_task(checked_operations, error_msg)
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        if stream:
                            yield self._create_stream_chunk(f"错误: {error_msg}\n")
                        yield self._create_error_response(error_msg, status_code=504)
                    else:
                        generation_result["error_emitted"] = False
                    return

            except Exception as e:
                last_poll_error = e
                consecutive_poll_errors += 1
                debug_logger.log_error(f"Poll error: {str(e)}")
                if consecutive_poll_errors >= max_consecutive_poll_errors:
                    error_msg = f"视频状态查询失败: {self._normalize_error_message(e)}"
                    await self._fail_video_task(operations, error_msg)
                    self._mark_generation_failed(generation_result, error_msg)
                    if emit_error_response:
                        if stream:
                            yield self._create_stream_chunk(f"错误: {error_msg}\n")
                        yield self._create_error_response(error_msg, status_code=502)
                    else:
                        generation_result["error_emitted"] = False
                    return
                continue

        # 超时
        if last_poll_error is not None:
            error_msg = f"视频状态查询持续失败: {self._normalize_error_message(last_poll_error)}"
        else:
            error_msg = f"视频生成超时 (已轮询 {max_attempts} 次)"
        await self._fail_video_task(operations, error_msg)
        self._mark_generation_failed(generation_result, error_msg)
        if emit_error_response:
            yield self._create_error_response(error_msg, status_code=504)
        else:
            generation_result["error_emitted"] = False

    # ========== 响应格式化 ==========

    def _create_stream_chunk(self, content: str, role: str = None, finish_reason: str = None) -> str:
        """创建流式响应chunk"""
        import json
        import time

        chunk = {
            "id": f"chatcmpl-{int(time.time())}",
            "object": "chat.completion.chunk",
            "created": int(time.time()),
            "model": "flow2api",
            "choices": [{
                "index": 0,
                "delta": {},
                "finish_reason": finish_reason
            }]
        }

        if role:
            chunk["choices"][0]["delta"]["role"] = role

        if finish_reason:
            chunk["choices"][0]["delta"]["content"] = content
        else:
            chunk["choices"][0]["delta"]["reasoning_content"] = content

        return f"data: {json.dumps(chunk, ensure_ascii=False)}\n\n"

    def _create_completion_response(self, content: str, media_type: str = "image", is_availability_check: bool = False) -> str:
        """创建非流式响应

        Args:
            content: 媒体URL或纯文本消息
            media_type: 媒体类型 ("image" 或 "video")
            is_availability_check: 是否为可用性检查响应 (纯文本消息)

        Returns:
            JSON格式的响应
        """
        import json
        import time

        # 可用性检查: 返回纯文本消息
        if is_availability_check:
            formatted_content = content
        else:
            # 媒体生成: 根据媒体类型格式化内容为Markdown
            if media_type == "video":
                formatted_content = f"```html\n<video src='{content}' controls></video>\n```"
            else:  # image
                formatted_content = f"![Generated Image]({content})"

        response = {
            "id": f"chatcmpl-{int(time.time())}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": "flow2api",
            "choices": [{
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": formatted_content
                },
                "finish_reason": "stop"
            }]
        }

        return json.dumps(response, ensure_ascii=False)

    def _create_error_response(self, error_message: str, status_code: int = 500) -> str:
        """创建错误响应"""
        import json

        error = {
            "error": {
                "message": error_message,
                "type": "server_error" if status_code >= 500 else "invalid_request_error",
                "code": "generation_failed",
                "status_code": status_code,
            }
        }

        return json.dumps(error, ensure_ascii=False)

    def _get_base_url(self, response_state: Optional[Dict[str, Any]] = None) -> str:
        """获取基础URL用于缓存文件访问"""
        # 已配置缓存访问域名时，始终优先使用它，避免被请求 Host/IP 覆盖。
        if config.cache_base_url:
            return config.cache_base_url.rstrip("/")

        request_base_url = ""
        if isinstance(response_state, dict):
            request_base_url = (response_state.get("base_url") or "").strip().rstrip("/")
        if request_base_url:
            return request_base_url

        # 回退到服务地址，避免把监听地址 0.0.0.0 / :: 直接返回给客户端
        server_host = (config.server_host or "").strip()
        if server_host in {"", "0.0.0.0", "::", "[::]"}:
            server_host = "127.0.0.1"

        return f"http://{server_host}:{config.server_port}"

    async def _update_request_log_progress(
        self,
        request_log_state: Optional[Dict[str, Any]],
        *,
        token_id: Optional[int] = None,
        status_text: str,
        progress: int,
        response_extra: Optional[Dict[str, Any]] = None,
    ):
        """?????????????"""
        if not isinstance(request_log_state, dict):
            return
        log_id = request_log_state.get("id")
        if not log_id:
            return

        safe_progress = max(0, min(100, int(progress)))
        now = time.time()
        last_status_text = str(request_log_state.get("last_status_text") or "").strip()
        last_progress = int(request_log_state.get("last_progress") or 0)
        last_updated_at = float(request_log_state.get("last_progress_update_at") or 0)

        request_log_state["progress"] = safe_progress
        request_log_state["last_status_text"] = status_text
        request_log_state["last_progress"] = safe_progress
        payload = {
            "status": "processing",
            "status_text": status_text,
            "progress": safe_progress,
        }
        if isinstance(response_extra, dict):
            payload.update(response_extra)

        should_write = (
            safe_progress in (0, 100)
            or status_text != last_status_text
            or safe_progress >= last_progress + 5
            or (now - last_updated_at) >= 1.0
        )
        if not should_write:
            return

        request_log_state["last_progress_update_at"] = now

        try:
            await self.db.update_request_log(
                log_id,
                token_id=token_id,
                response_body=json.dumps(payload, ensure_ascii=False),
                status_code=102,
                duration=0,
                status_text=status_text,
                progress=safe_progress,
            )
        except Exception as e:
            debug_logger.log_error(f"Failed to update request log progress: {e}")

    async def _log_request(
        self,
        token_id: Optional[int],
        operation: str,
        request_data: Dict[str, Any],
        response_data: Dict[str, Any],
        status_code: int,
        duration: float,
        log_id: Optional[int] = None,
        status_text: Optional[str] = None,
        progress: Optional[int] = None,
    ):
        """???????????? log_id ????????"""
        try:
            effective_status_text = status_text or (
                "completed" if status_code == 200 else "failed" if status_code >= 400 else "processing"
            )
            effective_progress = progress
            if effective_progress is None:
                effective_progress = 100 if status_code == 200 else 0 if status_code >= 400 else 0
            effective_progress = max(0, min(100, int(effective_progress)))

            request_body = json.dumps(request_data, ensure_ascii=False)
            response_body = json.dumps(response_data, ensure_ascii=False)

            if log_id:
                await self.db.update_request_log(
                    log_id,
                    token_id=token_id,
                    operation=operation,
                    request_body=request_body,
                    response_body=response_body,
                    status_code=status_code,
                    duration=duration,
                    status_text=effective_status_text,
                    progress=effective_progress,
                )
                return log_id

            log = RequestLog(
                token_id=token_id,
                operation=operation,
                request_body=request_body,
                response_body=response_body,
                status_code=status_code,
                duration=duration,
                status_text=effective_status_text,
                progress=effective_progress,
            )
            return await self.db.add_request_log(log)
        except Exception as e:
            debug_logger.log_error(f"Failed to log request: {e}")
            return None
