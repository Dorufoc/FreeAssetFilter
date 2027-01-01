#!/usr/bin/env python3
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；
2. 商业使用：需联系 dorufoc@outlook.com 获取书面授权；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

缩略图生成管理模块
统一处理文件选择器和文件储存池的缩略图生成需求
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from PIL import Image

from sopeek.core.native.bridges.media_probe import (
    get_ffmpeg_path,
    get_ffprobe_path,
)
from sopeek.core.native.bridges.rust_thumbnail_bridge import (
    STATUS_BRIDGE_UNAVAILABLE,
    STATUS_DECODE_FAILED,
    STATUS_INTERNAL,
    STATUS_OK,
    STATUS_TOO_LARGE,
)
from sopeek.core.managers.thumbnail_alpha import has_alpha_source
from sopeek.core.preview.image_color_utils import (
    load_raw_image,
    normalize_pil_image,
)

# 导入日志模块
from sopeek.utils.app_logger import debug, error, info, warning
from sopeek.utils.path_utils import (
    contains_injection_chars,
    validate_safe_path,
)
from sopeek._paths import thumbnails_dir
from sopeek.utils.perf_metrics import (
    increment_perf_counter,
    set_perf_metadata,
    track_perf,
)
from sopeek.utils.subprocess_utils import run_with_limited_output

# 惰性导入 PIL（启动时不再加载）
_PIL_AVAILABLE = None

def _ensure_pil():
    global _PIL_AVAILABLE
    if _PIL_AVAILABLE is None:
        try:
            import importlib.util

            _PIL_AVAILABLE = importlib.util.find_spec("PIL.Image") is not None
        except ImportError:
            _PIL_AVAILABLE = False
    return _PIL_AVAILABLE


@dataclass
class FrameCacheEntry:
    """帧缓存条目"""
    frame: any  # numpy array
    timestamp: float
    position: int
    estimated_bytes: int = 0


@dataclass
class VideoFrameCache:
    """视频帧缓存管理器"""
    max_entries: int = 5
    max_bytes: int = 32 * 1024 * 1024
    cache: dict[int, FrameCacheEntry] = None
    last_accessed: float = 0
    current_bytes: int = 0

    def __post_init__(self):
        if self.cache is None:
            self.cache = {}
        self.last_accessed = time.time()

    def _estimate_frame_bytes(self, frame) -> int:
        """估算帧占用字节数"""
        if frame is None:
            return 0
        try:
            if hasattr(frame, 'nbytes'):
                return int(frame.nbytes)
            if hasattr(frame, 'itemsize') and hasattr(frame, 'size'):
                return int(frame.itemsize * frame.size)
            if hasattr(frame, '__len__'):
                return len(frame)
        except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
            pass
        return 0

    def _evict_oldest(self):
        """移除最旧条目"""
        if not self.cache:
            return
        oldest_pos = min(self.cache.keys(), key=lambda k: self.cache[k].timestamp)
        oldest_entry = self.cache.pop(oldest_pos)
        self.current_bytes = max(0, self.current_bytes - int(oldest_entry.estimated_bytes or 0))
        if oldest_entry.frame is not None:
            oldest_entry.frame = None

    def get(self, position: int) -> Optional:
        """获取缓存的帧"""
        self.last_accessed = time.time()
        if position in self.cache:
            self.cache[position].timestamp = time.time()
            return self.cache[position].frame
        return None

    def put(self, position: int, frame):
        """缓存帧"""
        self.last_accessed = time.time()
        if position in self.cache:
            old_entry = self.cache.pop(position)
            self.current_bytes = max(0, self.current_bytes - int(old_entry.estimated_bytes or 0))
            if old_entry.frame is not None:
                old_entry.frame = None

        estimated_bytes = self._estimate_frame_bytes(frame)
        self.cache[position] = FrameCacheEntry(
            frame=frame,
            timestamp=time.time(),
            position=position,
            estimated_bytes=estimated_bytes
        )
        self.current_bytes += estimated_bytes

        while len(self.cache) > self.max_entries or self.current_bytes > self.max_bytes:
            self._evict_oldest()

    def clear(self):
        """清空缓存，显式释放帧数据"""
        for entry in self.cache.values():
            if entry.frame is not None:
                entry.frame = None
        self.cache.clear()
        self.current_bytes = 0


@dataclass
class SvgRenderCacheEntry:
    """SVG 渲染缓存条目"""
    image: any
    mtime: float
    last_validated_at: float


class ThumbnailManager:
    """
    缩略图管理器
    统一管理缩略图的生成、缓存和清理
    """

    # ------------------------------------------------------------------
    # 三级格式矩阵（与 Rust infra/registry.rs FORMAT_SPECS、ffmpeg 视频
    # 全集、Python 回退链对齐；扩展名统一小写、含点号）
    # ------------------------------------------------------------------
    # T1 native 桶：Rust 原生注册表 14 组格式的扩展名全集（魔数嗅探优先、
    # 扩展名兜底，见 native/thumbnail_rust/src/infra/registry.rs）。
    NATIVE_IMAGE_FORMATS: tuple[str, ...] = (
        # pnm 族
        '.pbm', '.pgm', '.ppm', '.pnm', '.pam',
        # qoi
        '.qoi',
        # bmp 族
        '.bmp', '.dib',
        # tga 族
        '.tga', '.icb', '.vda', '.vst', '.tpic',
        # ico/cursor
        '.ico', '.cur',
        '.gif',
        '.png',
        # jpeg 族
        '.jpg', '.jpeg', '.jpe', '.jfif',
        # tiff 族
        '.tif', '.tiff',
        '.webp',
        '.vp8',
        '.psd',
        '.dds',
        '.icns',
    )
    # T2 ffmpeg 桶：视频扩展名全集（常见 + 专业 + 移动设备容器）。
    VIDEO_FORMATS: tuple[str, ...] = (
        '.mp4', '.mov', '.avi', '.mkv', '.wmv', '.flv', '.webm', '.m4v',
        '.mpeg', '.mpg', '.mxf', '.vob', '.m2ts', '.ts', '.mts', '.m2t',
        '.dv', '.prores', '.3gp', '.hevc', '.h264',
    )
    # T2 能力门控图像容器：依赖 ffmpeg demuxer 能力（bundled 最小构建无
    # avif/heic/heif demuxer），原生失败经状态路由落 Python 回退链。
    GATED_IMAGE_FORMATS: tuple[str, ...] = ('.avif', '.heic', '.heif', '.jp2')
    # T3 Python 桶——RAW 系：Rust 扩展名路由快速 -6 后交 Python（rawpy），
    # 与 Rust t3/skip.rs 的 T3_SKIP_EXTS RAW 段对齐。
    RAW_FORMATS: tuple[str, ...] = (
        '.cr2', '.cr3', '.nef', '.arw', '.dng', '.orf',
        '.raf', '.rw2', '.pef', '.x3f',
    )
    # T3 Python 桶——无原生解码器的专业格式（svg 走专用渲染器；xcf/jxr
    # 在 Rust 侧属 T3 跳过清单，manager 层保持"可尝试"不被排除）。
    PYTHON_ONLY_IMAGE_FORMATS: tuple[str, ...] = ('.svg', '.xcf', '.jxr')
    # T3 Python 桶——PSD 系：仅保留 .psb 的 Python 专用链路（psb 在 Rust
    # 侧属 T3 跳过清单，语义一致）。.psd 已归属 T1 NATIVE_IMAGE_FORMATS，
    # 走原生解码器（原生解码器提取 resource 1036 内嵌预览），
    # 不再进入 PYTHON_DEDICATED_FORMATS，避免被强制走 Python 链路。
    PSD_FORMATS: tuple[str, ...] = ('.psb',)
    # Python 专用链路聚合（分桶判定用）：T3 全部扩展名。
    PYTHON_DEDICATED_FORMATS: tuple[str, ...] = (
        RAW_FORMATS + PYTHON_ONLY_IMAGE_FORMATS + PSD_FORMATS
    )
    # 聚合派生表（既有公共属性，向后兼容）：图片 = T1 ∪ T2 门控 ∪ T3；
    # 媒体 = 图片 ∪ 视频。
    IMAGE_FORMATS: tuple[str, ...] = (
        NATIVE_IMAGE_FORMATS + GATED_IMAGE_FORMATS + PYTHON_DEDICATED_FORMATS
    )

    # 缩略图基础尺寸
    BASE_SIZE = 128

    # 缩略图质量
    QUALITY = 85

    # Rust 原生批量生成配置
    NATIVE_BATCH_SIZE_IMAGE = 16
    NATIVE_BATCH_SIZE_VIDEO = 6
    DEFAULT_NATIVE_BATCH_WORKERS_IMAGE = 3
    DEFAULT_NATIVE_BATCH_WORKERS_VIDEO = 1
    DEFAULT_PYTHON_BATCH_WORKERS_VIDEO = 2

    # 缩略图缓存格式（优先 JPG，兼容历史 PNG）
    THUMB_EXT_PRIMARY = '.jpg'
    THUMB_EXT_LEGACY = '.png'
    # 透明缩略图写 PNG 的压缩级别：1 = 最快（默认 6 慢一个量级，而缩略图尺寸下
    # 体积差异可忽略）。透明素材生成时宁可多占几十 KB，也不要拖慢批量。
    THUMB_PNG_COMPRESS_LEVEL = 1

    # 视频帧读取最大重试次数
    MAX_FRAME_READ_RETRIES = 3

    # 视频帧缓存过期时间（秒）
    # P7.3：60s → 10s——帧组只在预览可见期间有意义，停止拖拽 10s 后
    # 保留它们只占内存（每组最大 32MB）。
    FRAME_CACHE_EXPIRY = 10

    # 视频处理超时时间（秒）
    VIDEO_PROCESSING_TIMEOUT = 30
    BATCH_VIDEO_SUBPROCESS_TIMEOUT = 45
    FFPROBE_TIMEOUT = 8
    FFMPEG_SOFT_TIMEOUT = 12
    MAX_SUBPROCESS_OUTPUT_BYTES = 2 * 1024 * 1024

    # 缩略图磁盘缓存限制
    MAX_THUMB_CACHE_SIZE = 500 * 1024 * 1024  # 500MB
    MAX_THUMB_CACHE_FILES = 10000
    THUMB_CACHE_TARGET_SIZE = int(MAX_THUMB_CACHE_SIZE * 0.8)
    THUMB_CACHE_TARGET_FILES = int(MAX_THUMB_CACHE_FILES * 0.8)

    # 视频帧缓存全局限制
    # P7.3：组数 128 → 16（切文件即释放上一组，同时同时预览的视频数
    # 实际不会超过个位数；配合 10s 过期，峰值内存从 256MB 降到可控区间）。
    MAX_FRAME_CACHE_GROUPS = 16
    MAX_FRAME_CACHE_BYTES = 256 * 1024 * 1024
    MAX_FRAME_CACHE_BYTES_PER_GROUP = 32 * 1024 * 1024

    # SVG 渲染缓存限制
    MAX_SVG_CACHE_ENTRIES = 256
    SVG_CACHE_REVALIDATE_INTERVAL_SECONDS = 1.0
    PATH_EXISTS_CACHE_TTL_SECONDS = 1.0
    PATH_EXISTS_CACHE_MAX_ENTRIES = 8192

    # 最大图像尺寸限制（防止内存溢出）
    MAX_IMAGE_DIMENSION = 8192
    MAX_IMAGE_PIXELS = MAX_IMAGE_DIMENSION * MAX_IMAGE_DIMENSION

    _instance = None
    _initialized = False
    _instance_lock = threading.Lock()

    def __new__(cls, *args, **kwargs):
        """单例模式（线程安全）"""
        if cls._instance is None:
            with cls._instance_lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance

    def __init__(self, dpi_scale: float = 1.0):
        """
        初始化缩略图管理器

        Args:
            dpi_scale: DPI缩放因子，默认为1.0
        """
        with ThumbnailManager._instance_lock:
            if ThumbnailManager._initialized:
                # 更新DPI缩放因子
                self.dpi_scale = dpi_scale
                return

            ThumbnailManager._initialized = True
        self.dpi_scale = dpi_scale

        # 缩略图缓存目录
        self._thumb_dir = str(thumbnails_dir())
        os.makedirs(self._thumb_dir, exist_ok=True)

        # 视频帧缓存：文件路径 -> VideoFrameCache
        self._frame_caches: dict[str, VideoFrameCache] = {}
        self._frame_cache_lock = threading.Lock()

        # Rust 原生缩略图引擎（延迟加载，首次使用时初始化）
        self._rust_bridge = None
        try:
            from sopeek.core.memory_budget import get_memory_budget

            self._native_cache_limit = (
                get_memory_budget().tier.rust_thumb_cache_bytes
            )
        except Exception:  # noqa: BLE001 - 预算不可用时退回既有默认值
            self._native_cache_limit = 200 * 1024 * 1024
        self._available_hwaccels: list[str] = []
        # P5：线程预算收敛——图片批不再取 ``cpu_count``（24），而是复用
        # ``core.pools`` 的 decode 预算；视频槽位取预算的一半（防止硬解
        # 会话与图片批互相抢核，同时把 57 线程降到 <=32）。
        self._native_batch_workers_image = self._get_native_batch_workers_image()
        self._native_batch_workers_video = self.DEFAULT_NATIVE_BATCH_WORKERS_VIDEO
        self._python_batch_workers_video = self._get_python_batch_workers_video()

        # 父进程聚合子进程 stderr 中的解码路径日志，
        # 解决“批量视频在子进程执行而父进程内 Rust decode_stats 为 0”的统计缺口。
        self._subprocess_decode_stats_lock = threading.Lock()
        self._subprocess_decode_stats = self._make_empty_subprocess_decode_stats()

        # SVG 渲染缓存：file_path -> SvgRenderCacheEntry
        self._svg_render_cache: OrderedDict[str, SvgRenderCacheEntry] = OrderedDict()
        self._svg_cache_lock = threading.Lock()
        self._path_exists_cache: OrderedDict[str, tuple[bool, float]] = OrderedDict()
        self._path_exists_cache_lock = threading.Lock()
        # 透明通道嗅探结果：file_path -> (mtime_ns, 是否带 alpha)。
        # 生成批处理会对同一文件多次询问（入队、批量失败回退、单张补算），
        # 缓存避免重复读文件头。
        self._alpha_source_cache: dict[str, tuple[int, bool]] = {}
        self._alpha_source_cache_lock = threading.Lock()
        set_perf_metadata("thumbnail.load_svg_image", "max_entries", self.MAX_SVG_CACHE_ENTRIES)
        set_perf_metadata(
            "thumbnail.load_svg_image",
            "revalidate_interval_ms",
            int(self.SVG_CACHE_REVALIDATE_INTERVAL_SECONDS * 1000),
        )

        # 正在处理的视频文件集合（用于请求去重）
        self._processing_videos: set[str] = set()
        self._processing_lock = threading.Lock()

        # 进程内直连视频解码限流：批量模式已有队列调度，仅限制非批量直连路径
        self._video_semaphore = threading.Semaphore(1)

        # 单次缩略图创建轻量级缓存限制计数器，每 N 次触发一次完整检查
        self._thumbnail_create_counter = 0
        self._thumbnail_create_check_threshold = 50

        # 是否优先使用 Windows 系统缩略图缓存（与 general.system_thumbnail_cache 同步）
        self._system_thumbnail_cache_enabled: bool = self._load_system_thumb_setting()

        # 前一批缩略图的线程池引用，确保新批次前旧池已关闭
        self._prev_batch_executor: ThreadPoolExecutor | None = None

        debug(
            f"初始化完成: thumb_dir={self._thumb_dir}, "
            f"img_workers={self._native_batch_workers_image}, "
            f"video_workers={self._native_batch_workers_video}"
        )

    @staticmethod
    def _load_system_thumb_setting() -> bool:
        """读取 general.system_thumbnail_cache（默认 True，失败按开启处理）。"""
        try:
            from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2

            val = SettingsManagerV2().get("general.system_thumbnail_cache", True)
            return val if isinstance(val, bool) else True
        except Exception:  # noqa: BLE001
            return True

    def set_system_thumbnail_cache_enabled(self, enabled: bool) -> None:
        """同步「优先使用系统缩略图缓存」开关状态。"""
        self._system_thumbnail_cache_enabled = bool(enabled)

    def is_system_thumbnail_cache_enabled(self) -> bool:
        """返回当前是否优先使用系统缩略图缓存。"""
        return bool(getattr(self, "_system_thumbnail_cache_enabled", True))

    def _ensure_rust_bridge(self):
        """延迟加载 Rust 原生引擎，首次实际使用时才初始化"""
        if self._rust_bridge is None:
            # P6.2：rayon 全局池只在 DLL 首次建池时读一次 RAYON_NUM_THREADS；
            # 必须在任何 bridge 调用之前设置（spk_core + thumbnail_rust 各一份）。
            try:
                from sopeek.core.pools import RAYON_PER_POOL

                os.environ.setdefault("RAYON_NUM_THREADS", str(RAYON_PER_POOL))
            except Exception:  # noqa: BLE001 - 预算不可用时交给 rayon 默认值
                pass
            from sopeek.core.native.bridges.rust_thumbnail_bridge import (
                RustThumbnailBridge,
            )
            self._rust_bridge = RustThumbnailBridge()
            if self._is_native_available():
                self._native_batch_workers_video = self._get_native_batch_workers_video()
                self._available_hwaccels = self._rust_bridge.get_available_hwaccels()
                self._rust_bridge.set_cache_limit(self._native_cache_limit)
                self._rust_bridge.set_max_concurrent_hw_video_decodes(self._native_batch_workers_video)
                debug(
                    f"Rust 原生引擎延迟加载完成: "
                    f"hwaccels={self._available_hwaccels}, "
                    f"img_workers={self._native_batch_workers_image}, "
                    f"video_workers={self._native_batch_workers_video}"
                )
        return self._rust_bridge

    def _is_native_available(self) -> bool:
        """检查 Rust 原生引擎是否可用（首次检查时触发延迟加载）"""
        if self._rust_bridge is None:
            self._ensure_rust_bridge()
        return self._rust_bridge is not None and self._rust_bridge.available

    def _get_cpu_count_safe(self) -> int:
        """安全获取 CPU 核心数"""
        return max(1, int(os.cpu_count() or 1))

    def _get_native_batch_workers_image(self) -> int:
        """图片批并发：取 ``core.pools`` 的 decode 预算（P5）。"""
        try:
            from sopeek.core.pools import budget

            return max(1, int(budget("decode")))
        except Exception:  # noqa: BLE001 - 预算不可用时退回安全小值
            return max(1, min(4, self._get_cpu_count_safe() // 4 or 1))

    def _get_native_batch_workers_video(self) -> int:
        """按硬解后端数量做更积极的启发式估算，避免仅按后端类型数导致硬件利用率偏低"""
        cpu_count = self._get_cpu_count_safe()

        try:
            from sopeek.core.pools import budget

            budget_cap = max(1, int(budget("decode")) // 2)
        except Exception:  # noqa: BLE001
            budget_cap = max(1, min(3, cpu_count // 8 or 1))

        if not self._is_native_available():
            return min(self.DEFAULT_NATIVE_BATCH_WORKERS_VIDEO, budget_cap)

        try:
            hwaccels = self._rust_bridge.get_available_hwaccels()
        except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            hwaccels = []

        detected_count = len([name for name in hwaccels if name])
        if detected_count <= 0:
            return self.DEFAULT_NATIVE_BATCH_WORKERS_VIDEO

        # “可用硬解后端数”通常小于“可承载的并行硬解会话数”，
        # 因此这里使用更积极的估算：以后端数 * 2 作为基础并发，
        # 再受 CPU 核数与安全上限共同约束，避免保守到吃不满硬件。
        estimated_workers = detected_count * 2
        cpu_cap = max(1, cpu_count - 1)
        safe_cap = 8
        return max(1, min(estimated_workers, cpu_cap, safe_cap, budget_cap))

    def _get_python_batch_workers_video(self) -> int:
        """软解并发：取 decode 预算的一半（P5：原为 cpu-1 = 23）。"""
        try:
            from sopeek.core.pools import budget

            return max(1, int(budget("decode")) // 2)
        except Exception:  # noqa: BLE001
            return max(1, min(3, self._get_cpu_count_safe() // 8 or 1))

    def _make_empty_subprocess_decode_stats(self) -> dict[str, int]:
        """创建父进程侧的子进程视频解码路径聚合统计结构"""
        return {
            "submitted": 0,
            "decode_path_lines": 0,
            "hw_verified": 0,
            "hw_unverified": 0,
            "software": 0,
            "software_fallback": 0,
            "d3d11va": 0,
            "dxva2": 0,
            "qsv": 0,
            "unknown_hw_mode": 0,
        }

    @staticmethod
    def _close_pil_image_quietly(image) -> None:
        """安静关闭 PIL 图像对象。"""
        if image is None:
            return
        try:
            image.close()
        except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
            pass

    def _get_cached_path_exists(self, path: str, force_refresh: bool = False) -> bool:
        """带短 TTL 的存在性缓存，减少热路径重复查盘。"""
        if not path:
            return False

        now = time.monotonic()
        ttl = max(0.0, float(self.PATH_EXISTS_CACHE_TTL_SECONDS))

        if not force_refresh:
            with self._path_exists_cache_lock:
                cached_entry = self._path_exists_cache.get(path)
            if cached_entry is not None:
                exists, cached_at = cached_entry
                if ttl <= 0 or (now - cached_at) <= ttl:
                    return exists

        exists = os.path.exists(path)
        with self._path_exists_cache_lock:
            self._path_exists_cache[path] = (exists, now)
            self._path_exists_cache.move_to_end(path)
            while len(self._path_exists_cache) > self.PATH_EXISTS_CACHE_MAX_ENTRIES:
                self._path_exists_cache.popitem(last=False)
        return exists

    def _set_cached_path_exists(self, path: str, exists: bool) -> None:
        """显式更新存在性缓存。"""
        if not path:
            return
        with self._path_exists_cache_lock:
            self._path_exists_cache[path] = (exists, time.monotonic())
            self._path_exists_cache.move_to_end(path)
            while len(self._path_exists_cache) > self.PATH_EXISTS_CACHE_MAX_ENTRIES:
                self._path_exists_cache.popitem(last=False)

    def _clear_path_exists_cache(self) -> None:
        """清空存在性缓存。"""
        with self._path_exists_cache_lock:
            self._path_exists_cache.clear()

    def _get_existing_thumbnail_path_from_paths(
        self,
        thumbnail_path: str,
        legacy_thumbnail_path: str,
    ) -> str | None:
        """返回当前存在的缩略图路径，优先主格式，其次兼容旧格式。"""
        if self._get_cached_path_exists(thumbnail_path):
            return thumbnail_path
        if self._get_cached_path_exists(legacy_thumbnail_path):
            return legacy_thumbnail_path
        return None

    def _set_svg_cache_metadata_locked(self) -> None:
        """更新 SVG 缓存当前容量指标。调用方需持有 SVG 缓存锁。"""
        set_perf_metadata("thumbnail.load_svg_image", "current_entries", len(self._svg_render_cache))

    def _pop_svg_cache_entry_locked(self, file_path: str) -> SvgRenderCacheEntry | None:
        """弹出 SVG 缓存条目并释放缓存图像。调用方需持有 SVG 缓存锁。"""
        entry = self._svg_render_cache.pop(file_path, None)
        if entry is not None:
            self._close_pil_image_quietly(entry.image)
        return entry

    def _get_cached_svg_image(self, file_path: str):
        """优先走热缓存命中，仅在冷命中时重新校验 mtime。"""
        event_name = "thumbnail.load_svg_image"
        now = time.monotonic()

        with self._svg_cache_lock:
            entry = self._svg_render_cache.get(file_path)
            if entry is None:
                increment_perf_counter(event_name, "cache_miss")
                self._set_svg_cache_metadata_locked()
                return None

            if now - entry.last_validated_at < self.SVG_CACHE_REVALIDATE_INTERVAL_SECONDS:
                self._svg_render_cache.move_to_end(file_path)
                increment_perf_counter(event_name, "cache_hit")
                increment_perf_counter(event_name, "hot_cache_hit")
                self._set_svg_cache_metadata_locked()
                return entry.image.copy()

        try:
            current_mtime = os.path.getmtime(file_path)
        except OSError:
            increment_perf_counter(event_name, "stat_failure")
            with self._svg_cache_lock:
                if self._pop_svg_cache_entry_locked(file_path) is not None:
                    increment_perf_counter(event_name, "stat_invalidated")
                increment_perf_counter(event_name, "cache_miss")
                self._set_svg_cache_metadata_locked()
            return None

        with self._svg_cache_lock:
            entry = self._svg_render_cache.get(file_path)
            if entry is None:
                increment_perf_counter(event_name, "cache_miss")
                self._set_svg_cache_metadata_locked()
                return None

            if entry.mtime != current_mtime:
                self._pop_svg_cache_entry_locked(file_path)
                increment_perf_counter(event_name, "stale_invalidated")
                increment_perf_counter(event_name, "cache_miss")
                self._set_svg_cache_metadata_locked()
                return None

            entry.last_validated_at = now
            self._svg_render_cache.move_to_end(file_path)
            increment_perf_counter(event_name, "cache_hit")
            increment_perf_counter(event_name, "revalidated_cache_hit")
            self._set_svg_cache_metadata_locked()
            return entry.image.copy()

    def _store_svg_cache_image(self, file_path: str, img) -> None:
        """缓存 SVG 渲染结果，并维护 LRU 淘汰。"""
        event_name = "thumbnail.load_svg_image"

        try:
            file_mtime = os.path.getmtime(file_path)
        except OSError:
            increment_perf_counter(event_name, "store_stat_failure")
            return

        cached_copy = img.copy()
        now = time.monotonic()

        with self._svg_cache_lock:
            self._pop_svg_cache_entry_locked(file_path)
            self._svg_render_cache[file_path] = SvgRenderCacheEntry(
                image=cached_copy,
                mtime=file_mtime,
                last_validated_at=now,
            )

            while len(self._svg_render_cache) > self.MAX_SVG_CACHE_ENTRIES:
                _, evicted_entry = self._svg_render_cache.popitem(last=False)
                self._close_pil_image_quietly(evicted_entry.image)
                increment_perf_counter(event_name, "cache_eviction")

            self._set_svg_cache_metadata_locked()

    def _shutdown_thumbnail_batch_executor_async(
        self,
        executor: ThreadPoolExecutor,
        *,
        cancel_futures: bool,
        reason: str,
    ) -> None:
        """在守护线程中回收线程池，避免当前调用线程卡在 shutdown(wait=True)。"""

        def _shutdown() -> None:
            try:
                executor.shutdown(wait=True, cancel_futures=cancel_futures)
            except Exception as exc:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                warning(f"异步关闭缩略图线程池失败({reason}): {exc}")

        cleanup_thread = threading.Thread(
            target=_shutdown,
            name=f"thumb_batch_shutdown_{reason}",
            daemon=True,
        )
        cleanup_thread.start()

    def _reset_subprocess_decode_stats(self) -> None:
        """重置父进程聚合的子进程视频解码路径统计"""
        with self._subprocess_decode_stats_lock:
            self._subprocess_decode_stats = self._make_empty_subprocess_decode_stats()

    def _get_subprocess_decode_stats(self) -> dict[str, int]:
        """获取父进程聚合的子进程视频解码路径统计快照"""
        with self._subprocess_decode_stats_lock:
            return dict(self._subprocess_decode_stats)

    def _record_subprocess_decode_stats(self, stderr_text: str) -> str:
        """解析子进程 stderr 中的 decode path 日志并累加统计。

        Returns:
            str: 过滤掉 decode path 行后的剩余 stderr 文本
        """
        if not stderr_text:
            return ""

        remaining_lines: list[str] = []
        decode_path_detected = False

        for raw_line in stderr_text.splitlines():
            line = raw_line.strip()
            if not line:
                continue

            if "[thumbnail_generator] decode path " not in line:
                remaining_lines.append(raw_line)
                continue

            decode_path_detected = True

            mode_match = re.search(r"\bmode=([^\s]+)", line)
            verified_match = re.search(r"\bverified_hw=([^\s]+)", line)
            fallback_match = re.search(r"\bsoftware_fallback=([^\s]+)", line)

            mode = mode_match.group(1).strip().lower() if mode_match else "software"
            verified_hw = verified_match.group(1).strip().lower() == "true" if verified_match else False
            software_fallback = fallback_match.group(1).strip().lower() == "true" if fallback_match else False

            with self._subprocess_decode_stats_lock:
                self._subprocess_decode_stats["decode_path_lines"] += 1

                if software_fallback:
                    self._subprocess_decode_stats["software_fallback"] += 1

                if mode == "software":
                    self._subprocess_decode_stats["software"] += 1
                    continue

                if verified_hw:
                    self._subprocess_decode_stats["hw_verified"] += 1
                else:
                    self._subprocess_decode_stats["hw_unverified"] += 1

                if mode == "d3d11va":
                    self._subprocess_decode_stats["d3d11va"] += 1
                elif mode == "dxva2":
                    self._subprocess_decode_stats["dxva2"] += 1
                elif mode == "qsv":
                    self._subprocess_decode_stats["qsv"] += 1
                else:
                    self._subprocess_decode_stats["unknown_hw_mode"] += 1

        if decode_path_detected:
            return "\n".join(line for line in remaining_lines if line.strip())

        return stderr_text

    def set_dpi_scale(self, dpi_scale: float):
        """
        设置DPI缩放因子

        Args:
            dpi_scale: DPI缩放因子
        """
        self.dpi_scale = dpi_scale

    def get_thumbnail_dir(self) -> str:
        """
        获取缩略图缓存目录路径

        Returns:
            str: 缩略图目录路径
        """
        return self._thumb_dir

    def _get_thumbnail_hash(self, file_path: str) -> str:
        """
        获取文件路径对应的缩略图哈希名
        """
        md5_hash = hashlib.md5(file_path.encode('utf-8'))
        return md5_hash.hexdigest()[:16]

    def get_thumbnail_path(self, file_path: str) -> str:
        """
        获取文件的主缩略图路径（优先格式）

        Args:
            file_path: 原始文件路径

        Returns:
            str: 缩略图文件路径
        """
        file_hash = self._get_thumbnail_hash(file_path)
        return os.path.join(self._thumb_dir, f"{file_hash}{self.THUMB_EXT_PRIMARY}")

    def get_legacy_thumbnail_path(self, file_path: str) -> str:
        """
        获取历史 PNG 缩略图路径（兼容旧缓存）
        """
        file_hash = self._get_thumbnail_hash(file_path)
        return os.path.join(self._thumb_dir, f"{file_hash}{self.THUMB_EXT_LEGACY}")

    def _has_alpha_source(self, file_path: str) -> bool:
        """判断源文件是否需要保留透明通道（结果按 mtime 缓存）。

        Args:
            file_path: 源文件绝对路径。

        Returns:
            bool: True 表示缩略图应以 PNG 落盘，False 表示走既有 JPEG 主线。
        """
        try:
            mtime_ns = os.stat(file_path).st_mtime_ns
        except OSError:
            return False

        with self._alpha_source_cache_lock:
            cached = self._alpha_source_cache.get(file_path)
            if cached is not None and cached[0] == mtime_ns:
                return cached[1]

        result = has_alpha_source(file_path)
        with self._alpha_source_cache_lock:
            if len(self._alpha_source_cache) > 4096:
                self._alpha_source_cache.clear()
            self._alpha_source_cache[file_path] = (mtime_ns, result)
        return result

    @staticmethod
    def _alpha_is_used(image) -> bool:
        """判断 RGBA 图里是否真的存在半透明/全透明像素。"""
        try:
            alpha = image.getchannel("A")
        except (ValueError, AttributeError):
            return False
        try:
            return alpha.getextrema()[0] < 255
        finally:
            close = getattr(alpha, "close", None)
            if close is not None:
                try:
                    close()
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline
                    pass

    def _discard_thumbnail_file(self, path: str) -> None:
        """删除同一文件的另一种格式缩略图，避免主/兼容格式并存导致读错。"""
        try:
            if os.path.exists(path):
                os.remove(path)
            self._set_cached_path_exists(path, False)
        except OSError:
            pass

    def _save_alpha_thumbnail(self, image, file_path: str) -> str | None:
        """把带透明通道的缩略图落盘。

        PNG 走 ``THUMB_EXT_LEGACY``（``.png``）路径 —— 读取侧本就 JPG/PNG 双查，
        无需改缓存查找逻辑；写 PNG 时顺手删掉同哈希的旧 JPG，避免读到不透明的
        历史结果。整张图完全不透明时回退 JPEG，不白付 PNG 编码成本。

        Args:
            image: PIL 图像（RGBA 或可转换的任意模式）。
            file_path: 源文件绝对路径（用于推导缩略图路径）。

        Returns:
            Optional[str]: 实际落盘路径；失败返回 None。
        """
        from PIL import Image  # noqa: F401  # 仅为类型/编码器可用性兜底

        png_path = self.get_legacy_thumbnail_path(file_path)
        jpg_path = self.get_thumbnail_path(file_path)
        try:
            if image.mode != "RGBA":
                image = image.convert("RGBA")
            os.makedirs(os.path.dirname(png_path), exist_ok=True)

            if not self._alpha_is_used(image):
                if image.mode != "RGB":
                    image = image.convert("RGB")
                image.save(jpg_path, format="JPEG", quality=self.QUALITY)
                self._set_cached_path_exists(jpg_path, True)
                self._discard_thumbnail_file(png_path)
                return jpg_path

            image.save(
                png_path,
                format="PNG",
                compress_level=self.THUMB_PNG_COMPRESS_LEVEL,
                optimize=False,
            )
            self._set_cached_path_exists(png_path, True)
            self._discard_thumbnail_file(jpg_path)
            return png_path
        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            warning(f"透明缩略图落盘失败: {file_path}, {e}")
            return None

    def get_existing_thumbnail_path(self, file_path: str) -> str | None:
        """
        获取当前实际存在的缩略图路径。
        优先返回主格式 JPG；若不存在则回退到历史/兼容 PNG。
        """
        with track_perf("thumbnail.get_existing_thumbnail_path"):
            thumbnail_path = self.get_thumbnail_path(file_path)
            legacy_path = self.get_legacy_thumbnail_path(file_path)
            existing = self._get_existing_thumbnail_path_from_paths(thumbnail_path, legacy_path)
            if existing:
                increment_perf_counter("thumbnail.get_existing_thumbnail_path", "cache_hit")
                return existing

            increment_perf_counter("thumbnail.get_existing_thumbnail_path", "cache_miss")
            return None

    def has_thumbnail(self, file_path: str) -> bool:
        """
        检查文件是否已有缩略图

        Args:
            file_path: 原始文件路径

        Returns:
            bool: 是否存在缩略图
        """
        with track_perf("thumbnail.has_thumbnail"):
            exists = self.get_existing_thumbnail_path(file_path) is not None
            increment_perf_counter(
                "thumbnail.has_thumbnail",
                "cache_hit" if exists else "cache_miss",
            )
            return exists

    def _update_file_access_time(self, file_path: str):
        """
        更新文件访问时间（LRU语义）
        """
        try:
            now = time.time()
            os.utime(file_path, (now, now))
        except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
            pass

    def is_media_file(self, file_path: str) -> bool:
        """
        判断文件是否为媒体文件（三级矩阵任一桶均算媒体）

        Args:
            file_path: 文件路径

        Returns:
            bool: 是否为媒体文件
        """
        suffix = os.path.splitext(file_path)[1].lower()
        return suffix in self.IMAGE_FORMATS or suffix in self.VIDEO_FORMATS

    def scan_thumbnail_names(self) -> set[str]:
        """扫描缩略图缓存目录，返回现有缩略图文件名集合（小写）。

        以单次 ``os.scandir`` 建立目录索引，供批量存在性判断复用，避免
        逐文件 ``os.path.exists`` 的 O(N) 磁盘探测。目录不存在或读取失败
        时返回已收集到的部分集合（等价于「未命中」），不抛异常。

        Returns:
            set[str]: 主格式（``THUMB_EXT_PRIMARY``）与兼容格式
                （``THUMB_EXT_LEGACY``）缩略图文件名的小写集合。
        """
        names: set[str] = set()
        try:
            with os.scandir(self._thumb_dir) as entries:
                for entry in entries:
                    lowered_name = entry.name.lower()
                    if lowered_name.endswith(
                        (self.THUMB_EXT_PRIMARY, self.THUMB_EXT_LEGACY)
                    ):
                        names.add(lowered_name)
        except OSError as exc:
            debug(f"扫描缩略图目录失败 {self._thumb_dir}: {exc}")
        return names

    def _thumbnail_file_names(self, file_path: str) -> tuple[str, str]:
        """计算文件对应的主格式 / 兼容格式缩略图文件名（每路径仅 1 次 md5）。

        Args:
            file_path: 原始文件路径。

        Returns:
            tuple[str, str]: (主格式文件名, 兼容格式文件名)。
        """
        file_hash = self._get_thumbnail_hash(file_path)
        return (
            f"{file_hash}{self.THUMB_EXT_PRIMARY}",
            f"{file_hash}{self.THUMB_EXT_LEGACY}",
        )

    def has_thumbnail_in_names(
        self, file_path: str, thumbnail_names: set[str]
    ) -> bool:
        """基于缩略图文件名索引判断单文件是否已有缩略图。

        与 :meth:`has_thumbnail` 语义等价：主格式优先、兼容格式兜底；区别
        在于使用预扫描索引而非逐文件磁盘探测与 perf 埋点，适合批量场景。

        Args:
            file_path: 原始文件路径。
            thumbnail_names: :meth:`scan_thumbnail_names` 返回的文件名集合。

        Returns:
            bool: 索引中存在对应缩略图文件返回 True。
        """
        if not file_path:
            return False
        primary_name, legacy_name = self._thumbnail_file_names(file_path)
        return primary_name in thumbnail_names or legacy_name in thumbnail_names

    def filter_pending_media(self, file_paths: Iterable[str]) -> list[str]:
        """批量过滤出尚需生成缩略图的媒体文件（保序去重）。

        以单次 ``os.scandir`` 建立缩略图目录索引，每个路径仅计算 1 次
        md5，替代逐文件 ``is_media_file + has_thumbnail`` 的重复哈希与
        多次磁盘探测；批量路径不逐文件写 perf 埋点（整批统一记录一次）。

        Args:
            file_paths: 候选文件路径集合（可含重复项、空串与非媒体文件）。

        Returns:
            list[str]: 按输入顺序去重后、仍无缩略图的媒体文件路径列表。
        """
        with track_perf("thumbnail.filter_pending_media"):
            thumbnail_names = self.scan_thumbnail_names()
            seen: set[str] = set()
            pending: list[str] = []
            candidate_count = 0
            for file_path in file_paths:
                if not file_path or file_path in seen:
                    continue
                seen.add(file_path)
                candidate_count += 1
                if not self.is_media_file(file_path):
                    continue
                primary_name, legacy_name = self._thumbnail_file_names(file_path)
                if primary_name in thumbnail_names or legacy_name in thumbnail_names:
                    continue
                pending.append(file_path)
            set_perf_metadata(
                "thumbnail.filter_pending_media", "candidates", candidate_count
            )
            set_perf_metadata(
                "thumbnail.filter_pending_media", "indexed", len(thumbnail_names)
            )
            set_perf_metadata(
                "thumbnail.filter_pending_media", "pending", len(pending)
            )
            return pending

    def is_image_file(self, file_path: str) -> bool:
        """
        判断文件是否为图片文件（T1 native / T2 门控容器 / T3 Python 全部图片桶）

        Args:
            file_path: 文件路径

        Returns:
            bool: 是否为图片文件
        """
        suffix = os.path.splitext(file_path)[1].lower()
        return suffix in self.IMAGE_FORMATS

    def is_video_file(self, file_path: str) -> bool:
        """
        判断文件是否为视频文件

        Args:
            file_path: 文件路径

        Returns:
            bool: 是否为视频文件
        """
        suffix = os.path.splitext(file_path)[1].lower()
        return suffix in self.VIDEO_FORMATS

    def _check_image_size_limit(self, img: Image.Image) -> bool:
        """
        检查图像尺寸是否在限制范围内

        Args:
            img: PIL Image对象

        Returns:
            bool: 是否在限制范围内
        """
        width, height = img.size
        if width > self.MAX_IMAGE_DIMENSION or height > self.MAX_IMAGE_DIMENSION:
            warning(f"图像尺寸超限: {width}x{height}")
            return False
        if width * height > self.MAX_IMAGE_PIXELS:
            warning(f"图像像素超限: {width * height}")
            return False
        return True

    def _check_and_enforce_limits_before_create(self):
        """
        在创建新缩略图前检查并强制执行缓存限制

        同时按照总大小与文件数量双阈值控制缓存目录，
        一旦超过任一限制，则按最近最少访问（LRU）清理到安全水位。
        """
        try:
            import glob

            if not os.path.exists(self._thumb_dir):
                return

            thumbnail_files = glob.glob(os.path.join(self._thumb_dir, f"*{self.THUMB_EXT_PRIMARY}"))
            thumbnail_files.extend(glob.glob(os.path.join(self._thumb_dir, f"*{self.THUMB_EXT_LEGACY}")))

            total_size = 0
            file_info_list = []

            for file_path in thumbnail_files:
                try:
                    stat = os.stat(file_path)
                    file_info_list.append((file_path, stat.st_atime, stat.st_size))
                    total_size += stat.st_size
                except OSError:
                    continue

            current_file_count = len(file_info_list)
            if (
                total_size < self.MAX_THUMB_CACHE_SIZE
                and current_file_count < self.MAX_THUMB_CACHE_FILES
            ):
                return

            file_info_list.sort(key=lambda x: x[1])

            deleted_count = 0
            remaining_size = total_size
            remaining_count = current_file_count

            for file_path, _, file_size in file_info_list:
                if (
                    remaining_size <= self.THUMB_CACHE_TARGET_SIZE
                    and remaining_count <= self.THUMB_CACHE_TARGET_FILES
                ):
                    break

                try:
                    os.remove(file_path)
                    self._set_cached_path_exists(file_path, False)
                    deleted_count += 1
                    remaining_size -= file_size
                    remaining_count -= 1
                except OSError as e:
                    debug(f"删除缓存文件失败 {file_path}: {e}")

            if deleted_count > 0:
                debug(f"缓存清理: 删除{deleted_count}个, 剩余{max(remaining_count, 0)}个")

        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            warning(f"检查缓存限制失败: {e}")

    def _create_system_thumbnail(
        self,
        file_path: str,
        thumbnail_path: str,
        legacy_thumbnail_path: str,
        *,
        force: bool = False,
    ) -> str | None:
        """优先通过 Windows ``IThumbnailCache`` 获取或生成缩略图并落盘。

        相比为每个视频拉起独立 Python + FFmpeg 子进程，或对网络盘大图执行
        全量 ``fs::read``，系统通道直接复用 ``thumbcache_*.db`` 与系统代理进程
        （``dllhost.exe``），实测 1080p MP4 提取仅 ~170–300ms、命中缓存 <5ms。

        Returns:
            成功落盘的缩略图路径；不可用、未命中或失败返回 ``None``（调用方回退内置引擎）。
        """
        if not self.is_system_thumbnail_cache_enabled():
            return None
        try:
            from sopeek.core.native.bridges import win_thumbnail_cache as win_tc
        except Exception:  # noqa: BLE001
            return None
        if not win_tc.is_supported_platform():
            return None
        suffix = os.path.splitext(file_path)[1].lower()
        if not win_tc.is_system_thumbnail_suffix(suffix):
            return None
        if not _ensure_pil():
            return None

        target_max = max(int(self.BASE_SIZE * self.dpi_scale), 256)
        bucket = win_tc.select_thumbnail_bucket(target_max)
        result = win_tc.get_thumbnail(
            file_path,
            bucket,
            mode="force" if force else "extract",
            allow_slow_reclaim=True,
            scale_to_requested=True,
        )
        if result is None:
            return None

        from PIL import Image
        import io as _io

        img = None
        try:
            img = Image.frombuffer(
                "RGBA",
                (int(result.width), int(result.height)),
                result.bgra_bytes,
                "raw",
                "BGRA",
                0,
                1,
            ).copy()
            if max(img.size) > target_max:
                img.thumbnail((target_max, target_max), Image.Resampling.LANCZOS)

            if result.has_alpha and self._alpha_is_used(img):
                saved = self._save_alpha_thumbnail(img, file_path)
                if saved:
                    increment_perf_counter("thumbnail.create_system_thumbnail", "alpha_png")
                    return saved

            rgb = img.convert("RGB")
            try:
                buf = _io.BytesIO()
                rgb.save(buf, format="JPEG", quality=self.QUALITY)
                self._write_bytes_atomic(thumbnail_path, buf.getvalue())
                self._discard_thumbnail_file(legacy_thumbnail_path)
                self._set_cached_path_exists(thumbnail_path, True)
                increment_perf_counter("thumbnail.create_system_thumbnail", "jpg")
                return thumbnail_path
            finally:
                self._close_pil_image_quietly(rgb)
        except Exception as exc:  # noqa: BLE001
            debug(f"系统缩略图落盘失败，回退内置引擎: {file_path}, {exc}")
            return None
        finally:
            self._close_pil_image_quietly(img)

    def create_thumbnail(self, file_path: str, force_regenerate: bool = False) -> str | None:
        """
        为文件创建缩略图

        Args:
            file_path: 文件路径
            force_regenerate: 是否强制重新生成，即使缩略图已存在

        Returns:
            Optional[str]: 缩略图路径，生成失败返回None
        """
        with track_perf("thumbnail.create_thumbnail"):
            if not self._get_cached_path_exists(file_path):
                increment_perf_counter("thumbnail.create_thumbnail", "missing_source")
                warning(f"文件不存在: {file_path}")
                return None

            thumbnail_path = self.get_thumbnail_path(file_path)
            legacy_thumbnail_path = self.get_legacy_thumbnail_path(file_path)

            # 如果缩略图已存在且不强制重新生成，优先返回 JPG，其次兼容历史 PNG
            if not force_regenerate:
                existing = self._get_existing_thumbnail_path_from_paths(thumbnail_path, legacy_thumbnail_path)
                if existing:
                    increment_perf_counter("thumbnail.create_thumbnail", "cache_hit")
                    self._update_file_access_time(existing)
                    return existing

            increment_perf_counter("thumbnail.create_thumbnail", "cache_miss")

            # 检查是否为媒体文件
            if not self.is_media_file(file_path):
                increment_perf_counter("thumbnail.create_thumbnail", "non_media_skipped")
                return None

            # 在创建新缩略图前检查缓存限制（轻量版）
            # 使用计数器避免每次调用都执行 glob+stat+sort 磁盘扫描，
            # 仅在累计达到阈值时执行一次完整检查。
            self._thumbnail_create_counter += 1
            if self._thumbnail_create_counter >= self._thumbnail_create_check_threshold:
                self._thumbnail_create_counter = 0
                self._check_and_enforce_limits_before_create()

            # 生成缩略图
            try:
                suffix = os.path.splitext(file_path)[1].lower()
                use_python_dedicated = suffix in self.PYTHON_DEDICATED_FORMATS

                # 优先走 Windows 系统缩略图缓存（常见图片与视频极速出图并落盘）
                result = None
                if not use_python_dedicated:
                    result = self._create_system_thumbnail(
                        file_path,
                        thumbnail_path,
                        legacy_thumbnail_path,
                        force=force_regenerate,
                    )

                # 次选使用 Rust 原生引擎（RAW/SVG 保留 Python 专用链路；PSD 走原生解码器）。
                # 经由 _create_native_thumbnail 旧名进入（兼容既有 spy/patch 打点，
                # 其内部即 with_status 实现）；成功路径在此短路。
                python_fallback_allowed = True
                if result is None and not use_python_dedicated:
                    result = self._create_native_thumbnail(file_path, thumbnail_path, legacy_thumbnail_path)
                    if result is None:
                        # 失败路径补状态判定：仅 TOO_LARGE(-7) 跳过 Python 解码重试
                        # （确定性维度超限已在原生预检判定；此处二次链查询仅发生在失败侧，
                        # Rust 预检为微秒级嗅探，不构成有效开销）
                        native_status: int = STATUS_BRIDGE_UNAVAILABLE
                        result, native_status = self._create_native_thumbnail_with_status(
                            file_path, thumbnail_path, legacy_thumbnail_path
                        )
                        if native_status == STATUS_TOO_LARGE:
                            python_fallback_allowed = False

                # 回退到 Python 实现（TOO_LARGE 时跳过）
                if result is None and python_fallback_allowed:
                    increment_perf_counter("thumbnail.create_thumbnail", "python_fallback")
                    if self.is_image_file(file_path):
                        result = self._create_image_thumbnail(file_path, thumbnail_path)
                    elif self.is_video_file(file_path):
                        result = self._create_video_thumbnail(file_path, thumbnail_path)
                    else:
                        result = None

                # 如果成功生成，更新访问时间
                if result and self._get_cached_path_exists(result, force_refresh=True):
                    self._set_cached_path_exists(result, True)
                    increment_perf_counter("thumbnail.create_thumbnail", "success")
                    self._update_file_access_time(result)
                else:
                    increment_perf_counter("thumbnail.create_thumbnail", "failure")

                return result
            except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                increment_perf_counter("thumbnail.create_thumbnail", "failure")
                error(f"[ThumbnailManager] 生成缩略图失败: {file_path}, 错误: {e}")

            return None

    def create_thumbnails_batch(
        self,
        files_to_generate: list[str | dict],
        progress_callback: Callable[[int, int, str | dict, bool], None] | None = None,
        cancel_check: Callable[[], bool] | None = None
    ) -> tuple[int, int]:
        """
        批量创建缩略图（异步多队列 + 原生批处理版）。

        Args:
            files_to_generate: 待生成缩略图的文件列表
            progress_callback: 进度回调（当前完成数，总数，文件项，是否成功）
            cancel_check: 取消检查函数

        Returns:
            Tuple[int, int]: 成功数量与已处理数量

        优先使用 Rust 批量接口，RAW/PSD/SVG 走 Python 专用链路。
        """
        total_count = len(files_to_generate)
        if total_count == 0:
            return 0, 0

        set_perf_metadata("thumbnail.create_thumbnails_batch", "native_bridge_available", self._is_native_available())
        increment_perf_counter("thumbnail.create_thumbnails_batch", "batch_invocations")

        success_count = 0
        processed_count = 0

        # 缓存限制检查：批量创建前执行一次完整的 glob+stat 扫描，
        # 避免对每个文件都重复调用（create_thumbnail 中的 O(N²) 问题）。
        self._check_and_enforce_limits_before_create()
        # 重置单次创建计数器，防止紧跟着的单次创建再次触发全量检查
        self._thumbnail_create_counter = 0

        native_stats_enabled = self._is_native_available()
        video_decode_submitted_count = 0
        self._reset_subprocess_decode_stats()
        if native_stats_enabled:
            self._rust_bridge.reset_decode_stats()

        # 读取当前性能档位（启动/设置提交已同步至 platform_timing；环境变量显式存在时可覆写）。
        try:
            from sopeek.core.native.platform_timing import (
                get_active_profile,
                get_profile_worker_factor,
            )

            _decode_thread_profile = (
                os.environ.get("SPK_PERF_PROFILE") or get_active_profile()
            )
            _worker_factor = get_profile_worker_factor(_decode_thread_profile)
        except Exception:  # noqa: BLE001
            _decode_thread_profile = os.environ.get("SPK_PERF_PROFILE", "balanced")
            _worker_factor = 1.0

        def _scaled_workers(base: int) -> int:
            return max(1, int(round(max(1, int(base)) * _worker_factor)))

        try:
            from sopeek.core.native.bridges import win_thumbnail_cache as win_tc

            system_cache_available = (
                self.is_system_thumbnail_cache_enabled()
                and win_tc.is_supported_platform()
            )
        except Exception:  # noqa: BLE001
            win_tc = None
            system_cache_available = False

        queue_limits = {
            # Windows 系统缩略图通道（零子进程，直接复用 thumbcache_*.db + 代理进程）
            "system_cache": _scaled_workers(max(2, min(8, self._get_cpu_count_safe() // 2))),
            "native_image": _scaled_workers(self._native_batch_workers_image),
            # 视频任务并发基于已探测到的可用硬解后端数量做启发式估算，
            # 并同步下发到 Rust 原生层的硬解槽位限制中，避免过度保守。
            "native_video": _scaled_workers(self._native_batch_workers_video),
            "python_image": _scaled_workers(max(1, min(2, self._get_cpu_count_safe() // 2 or 1))),
            # 软解并发按 CPU 核心数 - 1，为 UI / 主线程保留一个核心。
            "python_video": _scaled_workers(self._python_batch_workers_video),
        }
        queue_batch_sizes = {
            # 系统通道保持单文件粒度，每张完成立即回调刷新 UI
            "system_cache": 1,
            "native_image": max(4, self.NATIVE_BATCH_SIZE_IMAGE),
            # 视频任务保持单文件粒度，确保单个坏文件可被独立超时并跳过。
            "native_video": 1,
            "python_image": 1,
            "python_video": 1,
        }
        queue_order = ["system_cache", "native_video", "python_video", "python_image", "native_image"]

        task_queues = {
            "system_cache": deque(),
            "native_image": deque(),
            "native_video": deque(),
            "python_image": deque(),
            "python_video": deque(),
        }
        queue_active_counts = {name: 0 for name in task_queues}
        queue_avg_duration = {
            "system_cache": 0.08,
            "native_image": 0.35,
            "native_video": 1.8,
            "python_image": 0.35,
            "python_video": 2.0,
        }
        def _run_single_task(queue_name: str, item: dict) -> tuple[str, list[tuple[dict, bool, str | None]], float]:
            start_time = time.perf_counter()
            file_path = item["file_path"]
            thumbnail_path = item["thumbnail_path"]
            legacy_thumbnail_path = item["legacy_thumbnail_path"]

            result_path = None
            success = False

            try:
                if queue_name == "system_cache":
                    result_path = self._create_system_thumbnail(
                        file_path, thumbnail_path, legacy_thumbnail_path
                    )
                    if result_path is None:
                        # 系统缓存/代理提取失败，无缝回退 Sopeek 内置管线
                        if self.is_video_file(file_path):
                            result_path = self._create_video_thumbnail_batch_safe(
                                file_path,
                                thumbnail_path,
                                legacy_thumbnail_path,
                                prefer_native=self._is_native_available(),
                            )
                        else:
                            item_status = STATUS_BRIDGE_UNAVAILABLE
                            result_path, item_status = self._create_native_thumbnail_with_status(
                                file_path, thumbnail_path, legacy_thumbnail_path
                            )
                            if result_path is None and item_status != STATUS_TOO_LARGE:
                                result_path = self._create_image_thumbnail(
                                    file_path, legacy_thumbnail_path
                                )
                elif queue_name == "native_image":
                    item_status: int = STATUS_BRIDGE_UNAVAILABLE
                    result_path, item_status = self._create_native_thumbnail_with_status(
                        file_path, thumbnail_path, legacy_thumbnail_path
                    )
                    # TOO_LARGE(-7)：跳过 Python 解码重试（与单张路径路由一致）
                    if result_path is None and item_status != STATUS_TOO_LARGE:
                        result_path = self._create_image_thumbnail(file_path, legacy_thumbnail_path)
                elif queue_name == "native_video":
                    result_path = self._create_video_thumbnail_batch_safe(
                        file_path, thumbnail_path, legacy_thumbnail_path, prefer_native=True
                    )
                elif queue_name == "python_image":
                    result_path = self._create_image_thumbnail(file_path, thumbnail_path)
                elif queue_name == "python_video":
                    result_path = self._create_video_thumbnail_batch_safe(
                        file_path, thumbnail_path, legacy_thumbnail_path, prefer_native=False
                    )

                success = bool(result_path and self._get_cached_path_exists(result_path, force_refresh=True))
                if success:
                    self._set_cached_path_exists(result_path, True)
                    self._update_file_access_time(result_path)
            except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                success = False

            duration = time.perf_counter() - start_time
            return queue_name, [(item, success, result_path)], duration

        def _run_native_batch_task(queue_name: str, items: list[dict]) -> tuple[str, list[tuple[dict, bool, str | None]], float]:
            start_time = time.perf_counter()
            outputs: list[tuple[dict, bool, str | None]] = []

            dpi_scaled_size = int(self.BASE_SIZE * self.dpi_scale)
            file_paths = [item["file_path"] for item in items]
            # 透明素材不能走原生 JPEG 批量（透明像素会被压成黑底）：先按嗅探结果
            # 分流，批量接口只处理其余项，透明项单独走 RGBA + PNG 通道。
            alpha_flags = [self._has_alpha_source(path) for path in file_paths]
            batch_indexes = [i for i, is_alpha in enumerate(alpha_flags) if not is_alpha]
            batch_jpgs: list[bytes | None] = []
            batch_statuses: list[int] | None = None

            try:
                if self._is_native_available() and batch_indexes:
                    # P4.1：优先让 Rust 直接落盘（字节不回传、不在 Python 逐张写）。
                    batch_statuses = self._rust_bridge.generate_batch_to_paths(
                        [file_paths[i] for i in batch_indexes],
                        [items[i]["thumbnail_path"] for i in batch_indexes],
                        dpi_scaled_size,
                        dpi_scaled_size,
                    )
                    if batch_statuses is None:
                        batch_jpgs = self._rust_bridge.generate_jpg_batch(
                            [file_paths[i] for i in batch_indexes],
                            dpi_scaled_size,
                            dpi_scaled_size,
                        )
            except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                warning(f"Rust批量生成失败，逐项回退: {e}")
                batch_statuses = None
                batch_jpgs = [None for _ in batch_indexes]

            # 批量结果按原始下标对齐回填；透明项留 None，由单发通道处理。
            full_statuses: list[int] | None = None
            if batch_statuses is not None:
                full_statuses = [int(STATUS_BRIDGE_UNAVAILABLE)] * len(items)
                for slot, index in enumerate(batch_indexes):
                    if slot < len(batch_statuses):
                        full_statuses[index] = batch_statuses[slot]

            full_jpgs: list[bytes | None] = [None] * len(items)
            for slot, index in enumerate(batch_indexes):
                if slot < len(batch_jpgs):
                    full_jpgs[index] = batch_jpgs[slot]

            for index, item in enumerate(items):
                file_path = item["file_path"]
                thumbnail_path = item["thumbnail_path"]
                legacy_thumbnail_path = item["legacy_thumbnail_path"]

                result_path = None
                success = False

                try:
                    if alpha_flags[index]:
                        # 透明素材：原生 RGBA 回传 + PNG 落盘（decode 仍在 Rust 内）
                        item_status = STATUS_BRIDGE_UNAVAILABLE
                        result_path, item_status = self._create_native_thumbnail_with_status(
                            file_path, thumbnail_path, legacy_thumbnail_path
                        )
                        if result_path is None and item_status != STATUS_TOO_LARGE:
                            result_path = self._create_image_thumbnail(
                                file_path, legacy_thumbnail_path
                            )
                    elif full_statuses is not None:
                        status = (
                            full_statuses[index]
                            if index < len(full_statuses)
                            else -5
                        )
                        if status == 0:
                            result_path = thumbnail_path
                            self._set_cached_path_exists(thumbnail_path, True)
                        elif status != STATUS_TOO_LARGE:
                            if queue_name == "native_video":
                                result_path = self._create_video_thumbnail_ffmpeg(
                                    file_path, thumbnail_path
                                )
                            else:
                                result_path = self._create_image_thumbnail(
                                    file_path, legacy_thumbnail_path
                                )
                    else:
                        jpg_bytes = full_jpgs[index] if index < len(full_jpgs) else None
                        if jpg_bytes:
                            with open(thumbnail_path, "wb") as f:
                                f.write(jpg_bytes)
                            result_path = thumbnail_path
                            self._set_cached_path_exists(thumbnail_path, True)
                        else:
                            # 批量通道失败项统一落单发 with_status 获取状态。
                            item_status: int = STATUS_BRIDGE_UNAVAILABLE
                            result_path, item_status = (
                                self._create_native_thumbnail_with_status(
                                    file_path, thumbnail_path, legacy_thumbnail_path
                                )
                            )
                            if result_path is None and item_status != STATUS_TOO_LARGE:
                                if queue_name == "native_video":
                                    result_path = self._create_video_thumbnail_ffmpeg(
                                        file_path, thumbnail_path
                                    )
                                else:
                                    result_path = self._create_image_thumbnail(
                                        file_path, legacy_thumbnail_path
                                    )

                    success = bool(
                        result_path
                        and self._get_cached_path_exists(result_path, force_refresh=True)
                    )
                    if success:
                        self._set_cached_path_exists(result_path, True)
                        self._update_file_access_time(result_path)
                except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                    success = False
                    result_path = None

                outputs.append((item, success, result_path))

            duration = time.perf_counter() - start_time
            return queue_name, outputs, duration

        # W2/W3/W4/W8 工作线程入口钩子（platform_threads，调用线程内生效）：
        # 包裹提交给 ThreadPoolExecutor 的任务体，MMCSS 注册/恢复在工作线程
        # 内成对（worker_thread_scope 的 try/finally）。档位已于上方与
        # platform_timing / SettingsManagerV2 同步。

        def _run_single_task_scoped(queue_name: str, item: dict):
            from sopeek.core.native.platform_threads import worker_thread_scope

            with worker_thread_scope(role="decode", mode=_decode_thread_profile):  # type: ignore[arg-type]
                return _run_single_task(queue_name, item)

        def _run_native_batch_task_scoped(queue_name: str, items: list[dict]):
            from sopeek.core.native.platform_threads import worker_thread_scope

            with worker_thread_scope(role="decode", mode=_decode_thread_profile):  # type: ignore[arg-type]
                return _run_native_batch_task(queue_name, items)

        def _normalize_batch_file_data(file_data: str | dict) -> tuple[str, str | dict]:
            """标准化批量任务输入，统一提取文件路径并保留原始回调对象。"""
            if isinstance(file_data, str):
                return file_data, file_data
            if isinstance(file_data, dict):
                file_path = file_data.get("path") or file_data.get("file_path") or ""
                return file_path, file_data
            return "", file_data

        info(f"开始批量生成缩略图: total={total_count}")
        with track_perf("thumbnail.create_thumbnails_batch"):
            for file_data in files_to_generate:
                if cancel_check and cancel_check():
                    break

                file_path, callback_file_data = _normalize_batch_file_data(file_data)
                if not file_path or not self._get_cached_path_exists(file_path):
                    increment_perf_counter("thumbnail.create_thumbnails_batch", "missing_source")
                    processed_count += 1
                    if progress_callback:
                        progress_callback(processed_count, total_count, callback_file_data, False)
                    continue

                thumbnail_path = self.get_thumbnail_path(file_path)
                legacy_thumbnail_path = self.get_legacy_thumbnail_path(file_path)
                existing = self._get_existing_thumbnail_path_from_paths(thumbnail_path, legacy_thumbnail_path)

                if existing:
                    increment_perf_counter("thumbnail.create_thumbnails_batch", "cache_hit")
                    self._update_file_access_time(existing)
                    success_count += 1
                    processed_count += 1
                    if progress_callback:
                        progress_callback(processed_count, total_count, callback_file_data, True)
                    continue

                increment_perf_counter("thumbnail.create_thumbnails_batch", "cache_miss")

                suffix = os.path.splitext(file_path)[1].lower()
                is_video_file = suffix in self.VIDEO_FORMATS
                use_python_dedicated = suffix in self.PYTHON_DEDICATED_FORMATS

                item = {
                    "file_data": callback_file_data,
                    "file_path": file_path,
                    "thumbnail_path": thumbnail_path,
                    "legacy_thumbnail_path": legacy_thumbnail_path,
                }

                if (
                    system_cache_available
                    and win_tc is not None
                    and not use_python_dedicated
                    and win_tc.is_system_thumbnail_suffix(suffix)
                ):
                    increment_perf_counter("thumbnail.create_thumbnails_batch", "queue_system_cache")
                    task_queues["system_cache"].append(item)
                elif is_video_file:
                    increment_perf_counter("thumbnail.create_thumbnails_batch", "video_submitted")
                    video_decode_submitted_count += 1
                    if self._is_native_available():
                        native_load = len(task_queues["native_video"]) / max(1, queue_limits["native_video"])
                        python_load = len(task_queues["python_video"]) / max(1, queue_limits["python_video"])
                        if native_load <= python_load:
                            increment_perf_counter("thumbnail.create_thumbnails_batch", "queue_native_video")
                            task_queues["native_video"].append(item)
                        else:
                            increment_perf_counter("thumbnail.create_thumbnails_batch", "queue_python_video")
                            task_queues["python_video"].append(item)
                    else:
                        increment_perf_counter("thumbnail.create_thumbnails_batch", "queue_python_video")
                        task_queues["python_video"].append(item)
                elif self._is_native_available() and not use_python_dedicated:
                    increment_perf_counter("thumbnail.create_thumbnails_batch", "queue_native_image")
                    task_queues["native_image"].append(item)
                else:
                    increment_perf_counter("thumbnail.create_thumbnails_batch", "queue_python_image")
                    task_queues["python_image"].append(item)

        max_workers = min(
            sum(queue_limits.values()),
            max(4, int(self._get_native_batch_workers_image()) * 2),
        )

        def _has_pending_tasks() -> bool:
            return any(task_queues[name] for name in task_queues)

        def _get_effective_queue_limit(queue_name: str) -> int:
            """获取队列当前可用的动态上限。

            - native_video 保持硬上限，避免突破 Rust 原生硬解槽位；
            - 其他队列可借用“当前无待处理任务”的空闲队列额度，
              避免高效队列等待低效队列释放基础配额。
            """
            base_limit = max(1, queue_limits[queue_name])

            if queue_name == "native_video":
                return base_limit

            borrowed_capacity = 0
            for other_name, other_limit in queue_limits.items():
                if other_name == queue_name:
                    continue
                if task_queues[other_name]:
                    continue
                idle_slots = max(0, other_limit - queue_active_counts[other_name])
                borrowed_capacity += idle_slots

            return max(1, min(max_workers, base_limit + borrowed_capacity))

        def _get_dispatch_backlog(queue_name: str) -> int:
            """获取调度视角下的有效 backlog。

            - python_video 可接管 native_video 的积压任务，避免软解线程空转；
            - native_video 在自身空闲时，也可接管 python_video 的待处理任务，
              避免硬解线程提前跑空后闲置。
            """
            backlog = len(task_queues[queue_name])

            if queue_name == "python_video" and backlog == 0:
                native_video_backlog = len(task_queues["native_video"])
                native_video_capacity = max(1, queue_limits["native_video"])
                native_video_overflow = max(0, native_video_backlog - native_video_capacity)
                backlog += native_video_overflow

            if queue_name == "native_video" and backlog == 0:
                backlog += len(task_queues["python_video"])

            return backlog

        def _select_queue_for_dispatch() -> str | None:
            candidate_name = None
            candidate_score = None
            total_active = sum(queue_active_counts.values())

            for name in queue_order:
                backlog = _get_dispatch_backlog(name)
                if backlog <= 0:
                    continue

                effective_limit = _get_effective_queue_limit(name)
                if queue_active_counts[name] >= effective_limit:
                    continue
                if total_active >= max_workers:
                    continue

                active = queue_active_counts[name]
                avg_duration = max(queue_avg_duration[name], 0.05)
                batch_size = max(1, queue_batch_sizes.get(name, 1))

                score = ((backlog * batch_size) / (active + 1)) * (1.0 + min(avg_duration, 5.0))

                if name in ("native_video", "python_video"):
                    score *= 1.25

                # 对能够借用空闲额度的队列给予轻微倾斜，减少“快队列等待慢队列”。
                if effective_limit > queue_limits[name]:
                    score *= 1.1

                # 当 python_video 正在接管 native_video 积压任务时，进一步提升其优先级，
                # 避免出现“软解线程空闲但仍等待硬解队列慢速消费”的情况。
                if name == "python_video" and not task_queues["python_video"] and len(task_queues["native_video"]) > queue_limits["native_video"]:
                    score *= 1.2

                # 当 native_video 自身已空，但 python_video 仍有积压时，
                # 允许硬解线程主动继续吃任务，避免“硬解先完成后空闲”。
                if name == "native_video" and not task_queues["native_video"] and task_queues["python_video"]:
                    score *= 1.15

                if candidate_score is None or score > candidate_score:
                    candidate_name = name
                    candidate_score = score

            return candidate_name

        def _pop_batch_items_for_queue(queue_name: str, batch_size: int) -> list[dict]:
            """按调度策略为目标队列取出待执行任务。"""
            batch_items: list[dict] = []

            while task_queues[queue_name] and len(batch_items) < batch_size:
                batch_items.append(task_queues[queue_name].popleft())

            # python_video 允许从 native_video 中接管超出硬解并发能力的积压任务
            if queue_name == "python_video" and len(batch_items) < batch_size:
                native_video_capacity = max(1, queue_limits["native_video"])
                while (
                    len(batch_items) < batch_size
                    and len(task_queues["native_video"]) > native_video_capacity
                ):
                    batch_items.append(task_queues["native_video"].popleft())

            # native_video 在自身队列耗尽时，允许继续接管 python_video 的待处理任务，
            # 避免硬解线程提前空闲。
            if queue_name == "native_video" and len(batch_items) < batch_size:
                while task_queues["python_video"] and len(batch_items) < batch_size:
                    batch_items.append(task_queues["python_video"].popleft())

            return batch_items

        info(
            f"队列统计: system_cache={len(task_queues['system_cache'])}, "
            f"native_video={len(task_queues['native_video'])}, "
            f"python_video={len(task_queues['python_video'])}, "
            f"native_image={len(task_queues['native_image'])}, "
            f"python_image={len(task_queues['python_image'])}"
        )

        future_to_queue = {}
        completed_signal = threading.Event()
        cancelled = False

        def _mark_future_completed(_future) -> None:
            completed_signal.set()

        def _consume_completed_futures(done_futures) -> None:
            nonlocal success_count, processed_count

            consumed_any = False
            for future in done_futures:
                queue_name = future_to_queue.pop(future, None)
                if queue_name is None:
                    continue

                consumed_any = True
                if queue_active_counts[queue_name] > 0:
                    queue_active_counts[queue_name] -= 1

                try:
                    result_queue_name, result_items, duration = future.result()
                    prev_avg = queue_avg_duration[result_queue_name]
                    queue_avg_duration[result_queue_name] = prev_avg * 0.7 + duration * 0.3
                except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                    result_items = []

                for item, success, result_path in result_items:
                    if success:
                        success_count += 1

                    processed_count += 1
                    if progress_callback:
                        progress_callback(processed_count, total_count, item["file_data"], success)

            if consumed_any and not future_to_queue:
                completed_signal.clear()

        # 确保前一批线程池已关闭，避免快速连续调用时累积多个 ThreadPoolExecutor
        if self._prev_batch_executor is not None:
            try:
                self._prev_batch_executor.shutdown(wait=False, cancel_futures=True)
            except RuntimeError:
                pass  # 池已关闭
            self._prev_batch_executor = None

        executor = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="thumb_batch")
        try:
            while True:
                if cancel_check and cancel_check():
                    cancelled = True
                    break

                dispatched = False
                while True:
                    queue_name = _select_queue_for_dispatch()
                    if not queue_name:
                        break

                    batch_size = max(1, queue_batch_sizes.get(queue_name, 1))
                    # 网络盘图像按单文件粒度派发，防止单张慢图拖死整批 16 张的回调显示
                    if queue_name == "native_image" and task_queues[queue_name]:
                        try:
                            from sopeek.core.native.bridges.win_thumbnail_cache import (
                                is_network_path,
                            )

                            if is_network_path(task_queues[queue_name][0]["file_path"]):
                                batch_size = 1
                        except Exception:  # noqa: BLE001
                            pass
                    batch_items = _pop_batch_items_for_queue(queue_name, batch_size)

                    if not batch_items:
                        break

                    if queue_name.startswith("native_") and len(batch_items) > 1:
                        future = executor.submit(_run_native_batch_task_scoped, queue_name, batch_items)
                    else:
                        future = executor.submit(_run_single_task_scoped, queue_name, batch_items[0])

                    future.add_done_callback(_mark_future_completed)
                    future_to_queue[future] = queue_name
                    queue_active_counts[queue_name] += 1
                    dispatched = True

                if not future_to_queue:
                    if not _has_pending_tasks():
                        break
                    continue

                done_now = [future for future in list(future_to_queue.keys()) if future.done()]
                if done_now:
                    _consume_completed_futures(done_now)
                    continue

                if dispatched:
                    continue

                completed_signal.wait(timeout=0.1)
                completed_signal.clear()

                done_now = [future for future in list(future_to_queue.keys()) if future.done()]
                if done_now:
                    _consume_completed_futures(done_now)

            if not cancelled:
                while future_to_queue:
                    done_now = [future for future in list(future_to_queue.keys()) if future.done()]
                    if done_now:
                        _consume_completed_futures(done_now)
                        continue

                    completed_signal.wait(timeout=0.1)
                    completed_signal.clear()
            else:
                done_now = [future for future in list(future_to_queue.keys()) if future.done()]
                if done_now:
                    _consume_completed_futures(done_now)
        finally:
            remaining_futures = list(future_to_queue.keys())
            if cancelled:
                for future in remaining_futures:
                    future.cancel()
                if remaining_futures:
                    debug(f"批量生成取消后转异步关闭线程池: remaining={len(remaining_futures)}")
                    self._shutdown_thumbnail_batch_executor_async(
                        executor,
                        cancel_futures=True,
                        reason="cancelled",
                    )
                    self._prev_batch_executor = executor
                else:
                    executor.shutdown(wait=False, cancel_futures=True)
                    self._prev_batch_executor = None
            else:
                if remaining_futures:
                    warning(f"批量生成结束时仍有未完成任务，转异步关闭线程池: remaining={len(remaining_futures)}")
                    self._shutdown_thumbnail_batch_executor_async(
                        executor,
                        cancel_futures=False,
                        reason="drain",
                    )
                    self._prev_batch_executor = executor
                else:
                    executor.shutdown(wait=False)
                    self._prev_batch_executor = None

        increment_perf_counter("thumbnail.create_thumbnails_batch", "processed", processed_count)
        increment_perf_counter("thumbnail.create_thumbnails_batch", "success", success_count)
        increment_perf_counter("thumbnail.create_thumbnails_batch", "failure", max(0, processed_count - success_count))
        if cancelled:
            increment_perf_counter("thumbnail.create_thumbnails_batch", "cancelled")
        set_perf_metadata("thumbnail.create_thumbnails_batch", "last_total_count", total_count)
        set_perf_metadata("thumbnail.create_thumbnails_batch", "last_processed_count", processed_count)
        set_perf_metadata("thumbnail.create_thumbnails_batch", "last_success_count", success_count)

        info(f"批量生成结束: success={success_count}, processed={processed_count}")

        subprocess_stats = self._get_subprocess_decode_stats()
        subprocess_stats["submitted"] = int(video_decode_submitted_count)

        if video_decode_submitted_count > 0:
            total_hw_modes = (
                int(subprocess_stats.get("d3d11va", 0))
                + int(subprocess_stats.get("dxva2", 0))
                + int(subprocess_stats.get("qsv", 0))
                + int(subprocess_stats.get("unknown_hw_mode", 0))
            )
            total_soft_modes = int(subprocess_stats.get("software", 0))
            total_decode_path_lines = int(subprocess_stats.get("decode_path_lines", 0))
            total_decode_events = total_hw_modes + total_soft_modes
            verified_hw = int(subprocess_stats.get("hw_verified", 0))
            fallback_count = int(subprocess_stats.get("software_fallback", 0))
            subprocess_hw_hit_rate = (verified_hw / total_decode_events * 100.0) if total_decode_events > 0 else 0.0

            info(
                f"子进程解码统计: hw={verified_hw}, "
                f"hw_rate={subprocess_hw_hit_rate:.1f}%, "
                f"sw={total_soft_modes}, fallback={fallback_count}"
            )

            if total_decode_path_lines == 0:
                info("子进程未采集到decode path日志")

        if native_stats_enabled:
            stats = self._rust_bridge.get_decode_stats() or {}
            hw_attempts = (
                int(stats.get("d3d11va_attempts", 0))
                + int(stats.get("dxva2_attempts", 0))
                + int(stats.get("qsv_attempts", 0))
            )
            hw_hits = (
                int(stats.get("d3d11va_hits", 0))
                + int(stats.get("dxva2_hits", 0))
                + int(stats.get("qsv_hits", 0))
            )
            sw_attempts = int(stats.get("software_attempts", 0))
            sw_hits = int(stats.get("software_hits", 0))
            sw_fallbacks = int(stats.get("software_fallbacks", 0))
            hw_hit_rate = (hw_hits / hw_attempts * 100.0) if hw_attempts > 0 else 0.0

            info(
                f"Rust解码统计: hw={hw_hits}/{hw_attempts}, "
                f"hw_rate={hw_hit_rate:.1f}%, sw={sw_hits}/{sw_attempts}, fallback={sw_fallbacks}"
            )

            if video_decode_submitted_count > 0 and hw_attempts == 0 and sw_attempts == 0:
                info("批量视频在子进程执行，父进程Rust统计为0")

        return success_count, processed_count

    def _create_native_thumbnail(self, file_path: str, thumbnail_path: str, legacy_thumbnail_path: str) -> str | None:
        """
        使用 Rust 原生引擎生成缩略图

        Args:
            file_path: 文件路径
            thumbnail_path: 缩略图保存路径

        Returns:
            Optional[str]: 成功返回缩略图路径，失败返回None
        """
        result, _status = self._create_native_thumbnail_with_status(
            file_path, thumbnail_path, legacy_thumbnail_path
        )
        return result

    def _create_native_thumbnail_with_status(
        self, file_path: str, thumbnail_path: str, legacy_thumbnail_path: str
    ) -> tuple[str | None, int]:
        """原生缩略图生成 + 状态码透传路由（状态通道核心入口）。

        三级 native 链（JPG 直出 → JPEG 别名 → RGBA+PIL 落盘）全部改走桥的
        ``*_with_status`` 入口，任一环节拿到确定性失败状态（非 -4 接口缺失）
        即提前终止链条并按状态路由：

        * ``STATUS_TOO_LARGE(-7)``：维度超限为解码前预检的确定性判定，写
          app_logger 告警（含路径与状态码）后直接返回，调用方据此跳过
          Python 解码重试；
        * 其余失败状态（-2/-3/-6 等）：调用方走既有 Python 回退链。

        Args:
            file_path: 源文件路径。
            thumbnail_path: 缩略图输出路径。
            legacy_thumbnail_path: 兼容路径（本方法未使用，保持既有签名）。

        Returns:
            Tuple[Optional[str], int]: ``(缩略图路径或 None, 最终原生状态码)``。
            成功时状态码恒为 0；失败时为聚合后的首个确定性失败码
            （全为接口降级时返回 -4）。
        """
        with track_perf("thumbnail.create_native_thumbnail"):
            if not self._is_native_available():
                increment_perf_counter("thumbnail.create_native_thumbnail", "bridge_unavailable")
                return None, STATUS_BRIDGE_UNAVAILABLE

            result, status = self._run_native_generation_chain(file_path, thumbnail_path)
            if result is None and status == STATUS_TOO_LARGE:
                warning(f"图像尺寸超限，跳过缩略图生成且不重试Python解码: {file_path}, status={status}")
            return result, status

    @staticmethod
    def _first_deterministic_failure_status(*statuses: int) -> int:
        """返回第一个非桥降级(-4)的状态码；全为降级时返回 STATUS_BRIDGE_UNAVAILABLE。

        同一文件的三条 native 导出共享同一解码管线，失败状态一致，
        取首个非 -4 的状态即代表整条链的确定性判定结果。

        Args:
            *statuses: 三级链各环节返回的状态码（按调用顺序）。

        Returns:
            int: 首个确定性失败状态码；无则返回 -4。
        """
        for status in statuses:
            if status != STATUS_BRIDGE_UNAVAILABLE:
                return status
        return STATUS_BRIDGE_UNAVAILABLE

    def _run_native_alpha_chain(self, file_path: str, size: int) -> tuple[str | None, int]:
        """原生解码 + RGBA 回传 + PNG 落盘（仅透明素材走这条链）。

        解码与缩放仍在 Rust 内完成，Python 只做一次 ``frombytes`` 与 PNG 编码，
        相比「整文件回退到 PIL 解码」省掉最贵的一步。

        Args:
            file_path: 源文件绝对路径。
            size: 目标长边像素数。

        Returns:
            Tuple[Optional[str], int]: ``(缩略图路径或 None, 状态码)``。
        """
        try:
            from PIL import Image  # noqa: PLC0415  # 惰性导入，避免启动期加载

            generated, status = self._rust_bridge.generate_rgba_with_status(
                file_path, size, size
            )
            if not generated:
                increment_perf_counter("thumbnail.create_native_thumbnail", "alpha_rgba_miss")
                return None, status

            raw, width, height, channels = generated
            if channels not in (3, 4):
                increment_perf_counter("thumbnail.create_native_thumbnail", "invalid_channels")
                return None, STATUS_DECODE_FAILED

            expected_len: int = width * height * channels
            if len(raw) != expected_len:
                increment_perf_counter(
                    "thumbnail.create_native_thumbnail", "rgba_shape_mismatch"
                )
                warning(
                    f"RGBA 缓冲长度与维度不一致，回退Python解码: {file_path}, "
                    f"len={len(raw)}, expect={expected_len} ({width}x{height}x{channels})"
                )
                return None, STATUS_DECODE_FAILED

            image = None
            try:
                mode = "RGBA" if channels == 4 else "RGB"
                image = Image.frombytes(mode, (width, height), raw)
                saved = self._save_alpha_thumbnail(image, file_path)
            finally:
                if image is not None:
                    try:
                        image.close()
                    except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline
                        pass

            if saved is None:
                return None, STATUS_INTERNAL
            increment_perf_counter("thumbnail.create_native_thumbnail", "alpha_png")
            return saved, STATUS_OK
        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            warning(f"透明缩略图原生链路失败: {file_path}, {e}")
            return None, STATUS_INTERNAL

    @staticmethod
    def _write_bytes_atomic(target_path: str, data: bytes) -> None:
        """原子写入缩略图字节（同目录临时文件 + os.replace），防止并发读到半截损坏缓存。"""
        import tempfile

        parent = os.path.dirname(target_path) or "."
        os.makedirs(parent, exist_ok=True)
        fd, tmp_path = tempfile.mkstemp(prefix=".spk_thumb_", suffix=".tmp", dir=parent)
        try:
            with os.fdopen(fd, "wb") as fh:
                fh.write(data)
            os.replace(tmp_path, target_path)
        except Exception:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass
            raise

    def _run_native_generation_chain(self, file_path: str, thumbnail_path: str) -> tuple[str | None, int]:
        """执行三级原生生成链并透传最终状态码。

        Returns:
            Tuple[Optional[str], int]: ``(缩略图路径或 None, 最终状态码)``。
        """
        try:
            dpi_scaled_size = int(self.BASE_SIZE * self.dpi_scale)

            # 带透明通道的源（SVG/PNG/WebP/GIF/ICO…）先走 RGBA 通道：
            # 原生 JPEG 直出会把透明像素压成黑底，必须由 Python 侧落 PNG。
            # 这里只多一次 RGBA 回传 + PNG 编码，解码与缩放仍在 Rust 内完成。
            if self._has_alpha_source(file_path) and _ensure_pil():
                alpha_status: int = STATUS_OK
                alpha_path, alpha_status = self._run_native_alpha_chain(
                    file_path, dpi_scaled_size
                )
                if alpha_path is not None:
                    return alpha_path, STATUS_OK
                if alpha_status == STATUS_TOO_LARGE:
                    return None, STATUS_TOO_LARGE

            # 优先使用 Rust 直接 JPG 输出，降低磁盘 IO 与批量预览开销
            jpg_bytes, jpg_status = self._rust_bridge.generate_jpg_with_status(
                file_path, dpi_scaled_size, dpi_scaled_size
            )
            if jpg_bytes:
                increment_perf_counter("thumbnail.create_native_thumbnail", "jpg_direct")
                self._write_bytes_atomic(thumbnail_path, jpg_bytes)
                return thumbnail_path, STATUS_OK

            # 确定性失败（-1 非法参数 / -2 解码失败 / -3 不存在 / -6 不支持 / -7 超限）立即短路，
            # 避免对同一坏文件重复触发 generate_jpeg（同函数）与 generate_rgba（3x 浪费）。
            if jpg_status in (-1, -2, -3, -6, -7):
                return None, jpg_status

            # 回退到 Rust JPEG 输出（仅在瞬时/内部错误时兼容别名接口）
            jpeg_bytes, jpeg_status = self._rust_bridge.generate_jpeg_with_status(
                file_path, dpi_scaled_size, dpi_scaled_size
            )
            if jpeg_bytes:
                increment_perf_counter("thumbnail.create_native_thumbnail", "jpeg_direct")
                self._write_bytes_atomic(thumbnail_path, jpeg_bytes)
                return thumbnail_path, STATUS_OK

            # 回退到 RGBA 路径
            if not _ensure_pil():
                increment_perf_counter("thumbnail.create_native_thumbnail", "pil_unavailable")
                return None, self._first_deterministic_failure_status(jpg_status, jpeg_status)
            from PIL import Image

            generated, rgba_status = self._rust_bridge.generate_rgba_with_status(
                file_path, dpi_scaled_size, dpi_scaled_size
            )
            if not generated:
                increment_perf_counter("thumbnail.create_native_thumbnail", "rgba_fallback_miss")
                return None, self._first_deterministic_failure_status(jpg_status, jpeg_status, rgba_status)

            raw, width, height, channels = generated
            if channels not in (3, 4):
                increment_perf_counter("thumbnail.create_native_thumbnail", "invalid_channels")
                return None, STATUS_DECODE_FAILED

            # 形状守卫：frombytes 要求缓冲长度恰为 w*h*channels，不匹配会在
            # PIL 内部抛 "not enough image data" 并被下方 except 吞成 -5，
            # 掩盖真实根因（历史 bug：native 维度放大而数据截断）。此处显式
            # 校验并以 DECODE_FAILED(-2) 路由 Python 回退链，日志保留精确诊断。
            expected_len: int = width * height * channels
            if len(raw) != expected_len:
                increment_perf_counter(
                    "thumbnail.create_native_thumbnail", "rgba_shape_mismatch"
                )
                warning(
                    f"RGBA 缓冲长度与维度不一致，回退Python解码: {file_path}, "
                    f"len={len(raw)}, expect={expected_len} ({width}x{height}x{channels})"
                )
                return None, STATUS_DECODE_FAILED

            increment_perf_counter("thumbnail.create_native_thumbnail", "rgba_fallback")
            mode = "RGBA" if channels == 4 else "RGB"
            img = Image.frombytes(mode, (width, height), raw)
            if mode == "RGB":
                img = img.convert("RGBA")
            img = img.convert("RGB")
            img.save(thumbnail_path, format='JPEG', quality=self.QUALITY)
            try:
                img.close()
            except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                pass

            return thumbnail_path, STATUS_OK
        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            increment_perf_counter("thumbnail.create_native_thumbnail", "failure")
            warning(f"Rust生成失败，回退Python: {file_path}, {e}")
            return None, STATUS_INTERNAL

    def _create_image_thumbnail(self, file_path: str, thumbnail_path: str) -> str | None:
        """
        为图片文件创建缩略图

        Args:
            file_path: 图片文件路径
            thumbnail_path: 缩略图保存路径

        Returns:
            Optional[str]: 缩略图路径，失败返回None
        """
        if not _ensure_pil():
            warning("PIL未安装，无法生成图片缩略图")
            return None
        from PIL import Image

        img = None
        thumbnail = None
        img_converted = None

        try:
            suffix = os.path.splitext(file_path)[1].lower()

            # 加载图像
            img, success = self._load_image(file_path, suffix)
            if not success or img is None:
                return None

            # 检查图像尺寸限制
            if not self._check_image_size_limit(img):
                return None

            # 计算缩略图尺寸
            dpi_scaled_size = int(self.BASE_SIZE * self.dpi_scale)

            # 使用thumbnail方法生成缩略图，保持宽高比
            img.thumbnail((dpi_scaled_size, dpi_scaled_size), Image.Resampling.LANCZOS)

            # 透明素材（SVG/PNG/WebP/GIF/ICO…）写 PNG 保留 alpha：
            # JPEG 没有透明通道，会把透明区压成黑底。全不透明时该方法内部
            # 会自动回退 JPEG，不会为“名义带 alpha”的图白付 PNG 编码成本。
            if self._has_alpha_source(file_path):
                alpha_saved = self._save_alpha_thumbnail(img, file_path)
                if alpha_saved is not None:
                    return alpha_saved

            # 直接输出保持原始比例的缩略图，避免补白后在 JPEG 中显示为白边
            if img.mode == 'RGBA':
                thumbnail = img.convert("RGB")
            elif img.mode == 'P':
                img_converted = img.convert('RGBA')
                thumbnail = img_converted.convert("RGB")
            else:
                thumbnail = img.convert("RGB")

            thumbnail.save(thumbnail_path, format='JPEG', quality=self.QUALITY)

            return thumbnail_path

        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            warning(f"生成图片缩略图失败: {file_path}, {e}")
            return None
        finally:
            # 确保所有Image对象都被关闭
            if img_converted is not None:
                try:
                    img_converted.close()
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                    pass
            if img is not None:
                try:
                    img.close()
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                    pass
            if thumbnail is not None:
                try:
                    thumbnail.close()
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                    pass

    def _get_total_frame_cache_bytes(self) -> int:
        """获取所有视频帧缓存的总内存占用"""
        return sum(cache.current_bytes for cache in self._frame_caches.values())

    def _enforce_global_frame_cache_limit(self):
        """按内存预算清理全局视频帧缓存"""
        while (
            len(self._frame_caches) > self.MAX_FRAME_CACHE_GROUPS
            or self._get_total_frame_cache_bytes() > self.MAX_FRAME_CACHE_BYTES
        ):
            if not self._frame_caches:
                break
            oldest_key = min(
                self._frame_caches.keys(),
                key=lambda k: self._frame_caches[k].last_accessed
            )
            oldest_cache = self._frame_caches.pop(oldest_key, None)
            if oldest_cache is not None:
                oldest_cache.clear()

    def release_caches(self) -> None:
        """释放视频帧、SVG 渲染与 Rust 缩略图原生内存缓存（内存压力兜底，P7.3）。"""
        with self._frame_cache_lock:
            for cache in self._frame_caches.values():
                cache.clear()
            self._frame_caches.clear()
        try:
            with self._svg_cache_lock:
                for entry in self._svg_render_cache.values():
                    img = getattr(entry, "image", None)
                    if img is not None:
                        try:
                            img.close()
                        except Exception:  # noqa: BLE001
                            pass
                self._svg_render_cache.clear()
        except Exception:  # noqa: BLE001 - 缓存结构缺失时跳过
            pass
        # 同步清理 200~320 MiB 的 Rust 原生缩略图内存缓存
        bridge = getattr(self, "_rust_bridge", None)
        if bridge is not None:
            try:
                bridge.clear_cache()
            except Exception:  # noqa: BLE001
                pass

    def release_frame_cache(self, keep_path: str = "") -> int:
        """释放除 ``keep_path`` 外的全部视频帧组（P7.3，切文件即释放上一组）。

        Args:
            keep_path: 需要保留的视频路径（当前正在预览的那一个）；
                空串表示全部释放。

        Returns:
            int: 实际释放的组数。
        """
        released = 0
        with self._frame_cache_lock:
            for key in [k for k in self._frame_caches if k != keep_path]:
                cache = self._frame_caches.pop(key, None)
                if cache is not None:
                    cache.clear()
                    released += 1
        if released:
            set_perf_metadata("thumbnail.frame_cache.release", "groups", released)
        return released

    def shrink_caches(self, reason: str = "") -> dict:
        """主动收缩缓存（P7.3，切目录/退出预览时调用）。

        与 :meth:`release_caches`（压力兜底，全清）不同，本方法只**收缩**：

        * 视频帧：先丢过期组，再把组数收缩到上限的一半（至少保留 1 组）；
        * SVG：收缩到上限的一半；
        * Rust 缩略图缓存：把上限临时降到一半（Rust 侧 ``set_cache_limit``
          立即按新预算淘汰），随后恢复原上限。

        Args:
            reason: 触发原因（仅用于性能元数据）。

        Returns:
            dict: ``{"frames": 释放组数, "svg": 释放条目数, "rust": 是否执行}``。
        """
        released_frames = 0
        now = time.time()
        with self._frame_cache_lock:
            target_groups = max(1, self.MAX_FRAME_CACHE_GROUPS // 2)
            for key in [
                k
                for k, v in self._frame_caches.items()
                if now - v.last_accessed > self.FRAME_CACHE_EXPIRY
            ]:
                cache = self._frame_caches.pop(key, None)
                if cache is not None:
                    cache.clear()
                    released_frames += 1
            while len(self._frame_caches) > target_groups:
                oldest_key = min(
                    self._frame_caches,
                    key=lambda k: self._frame_caches[k].last_accessed,
                )
                cache = self._frame_caches.pop(oldest_key, None)
                if cache is None:
                    break
                cache.clear()
                released_frames += 1

        released_svg = 0
        try:
            with self._svg_cache_lock:
                target_svg = max(0, self.MAX_SVG_CACHE_ENTRIES // 2)
                while len(self._svg_render_cache) > target_svg:
                    self._svg_render_cache.popitem(last=False)
                    released_svg += 1
        except Exception:  # noqa: BLE001 - 缓存结构缺失时跳过
            pass

        rust_shrunk = False
        bridge = getattr(self, "_rust_bridge", None)
        # 缩略图缓存只在**确实有东西被腾掉**时才做一次 FFI：Rust 侧
        # ``set_cache_limit`` 会当场按预算淘汰，代价是遍历整个缓存——
        # 每次导航都无条件跑两遍会变成 UI 线程上的固定开销。
        if (released_frames or released_svg) and bridge is not None and getattr(
            bridge, "available", False
        ):
            limit = int(getattr(self, "_native_cache_limit", 0) or 0)
            if limit > 16 * 1024 * 1024:
                try:
                    bridge.set_cache_limit(limit // 2)
                    bridge.set_cache_limit(limit)
                    rust_shrunk = True
                except Exception:  # noqa: BLE001 - 收缩失败不影响调用
                    rust_shrunk = False

        result = {
            "frames": released_frames,
            "svg": released_svg,
            "rust": rust_shrunk,
        }
        if reason:
            set_perf_metadata("thumbnail.cache.shrink", "reason", reason)
        return result

    def _get_or_create_frame_cache(self, file_path: str) -> VideoFrameCache:
        """获取或创建视频帧缓存"""
        with self._frame_cache_lock:
            # 清理过期缓存
            current_time = time.time()
            expired_keys = [
                k for k, v in self._frame_caches.items()
                if current_time - v.last_accessed > self.FRAME_CACHE_EXPIRY
            ]
            for k in expired_keys:
                cache = self._frame_caches.pop(k, None)
                if cache is not None:
                    cache.clear()

            # 获取或创建缓存
            if file_path not in self._frame_caches:
                self._enforce_global_frame_cache_limit()
                self._frame_caches[file_path] = VideoFrameCache(
                    max_bytes=self.MAX_FRAME_CACHE_BYTES_PER_GROUP
                )

            self._enforce_global_frame_cache_limit()
            return self._frame_caches[file_path]

    def _try_acquire_video_lock(self, file_path: str) -> bool:
        """尝试获取视频处理锁（请求去重）"""
        with self._processing_lock:
            if file_path in self._processing_videos:
                return False
            self._processing_videos.add(file_path)
            return True

    def _release_video_lock(self, file_path: str):
        """释放视频处理锁"""
        with self._processing_lock:
            self._processing_videos.discard(file_path)

    def _create_video_thumbnail(self, file_path: str, thumbnail_path: str) -> str | None:
        """
        为视频文件创建缩略图

        仅使用 Rust 原生链路 / FFmpeg 软解链路，不再依赖 OpenCV。
        """
        # 请求去重：检查是否已有相同视频正在处理
        if not self._try_acquire_video_lock(file_path):
            return None

        try:
            with self._video_semaphore:
                result = self._create_video_thumbnail_ffmpeg(file_path, thumbnail_path)
                if result is not None:
                    return result

                warning("FFmpeg软解失败，无法生成视频缩略图")
                return None
        finally:
            self._release_video_lock(file_path)

    def _get_subprocess_creationflags(self) -> int:
        """获取子进程创建标志（P5：追加低优先级，避免抢占 UI）。"""
        flags = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
        flags |= int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
        return flags

    def _get_subprocess_startupinfo(self):
        """获取适用于当前平台的子进程启动信息，用于隐藏窗口"""
        startupinfo = None
        if sys.platform == "win32":
            try:
                startupinfo = subprocess.STARTUPINFO()
                startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW
                startupinfo.wShowWindow = subprocess.SW_HIDE
            except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                pass
        return startupinfo

    def _get_video_duration_ffprobe(self, file_path: str) -> float | None:
        """使用 ffprobe 获取视频时长（秒）"""
        try:
            file_path = validate_safe_path(file_path)
        except ValueError:
            return None

        if contains_injection_chars(file_path):
            return None

        command = [
            get_ffprobe_path(),
            "-v",
            "quiet",
            "-print_format",
            "json",
            "-show_entries",
            "format=duration:stream=codec_type,duration",
            "-show_streams",
            file_path,
        ]

        try:
            completed = run_with_limited_output(
                command,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self.FFPROBE_TIMEOUT,
                max_stdout_bytes=self.MAX_SUBPROCESS_OUTPUT_BYTES,
                max_stderr_bytes=self.MAX_SUBPROCESS_OUTPUT_BYTES,
                creationflags=self._get_subprocess_creationflags(),
                startupinfo=self._get_subprocess_startupinfo(),
            )
        except FileNotFoundError:
            warning("ffprobe未找到")
            return None
        except subprocess.TimeoutExpired:
            return None
        except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            return None

        if completed.returncode != 0:
            return None
        if getattr(completed, "stdout_truncated", False):
            return None

        try:
            payload = json.loads(completed.stdout or "{}")
        except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            return None

        duration_candidates: list[float] = []

        format_info = payload.get("format") or {}
        format_duration = format_info.get("duration")
        if format_duration is not None:
            try:
                duration_candidates.append(float(format_duration))
            except (TypeError, ValueError):
                pass

        for stream in payload.get("streams") or []:
            if stream.get("codec_type") != "video":
                continue
            stream_duration = stream.get("duration")
            if stream_duration is None:
                continue
            try:
                duration_candidates.append(float(stream_duration))
            except (TypeError, ValueError):
                continue

        duration_candidates = [value for value in duration_candidates if value > 0]
        if not duration_candidates:
            return None

        return max(duration_candidates)

    def _get_ffmpeg_seek_candidates(self, file_path: str) -> list[float]:
        """生成 FFmpeg 抽帧的候选时间点（秒）"""
        duration = self._get_video_duration_ffprobe(file_path)
        if duration is None or duration <= 0:
            return [0.0]

        base_ratios = [0.15, 0.5, 0.03, 0.75, 0.9, 0.0]
        candidates: list[float] = []
        max_seek = max(0.0, duration - 0.05)

        for ratio in base_ratios:
            seek_seconds = duration * ratio
            seek_seconds = min(max(seek_seconds, 0.0), max_seek)
            seek_seconds = round(seek_seconds, 3)

            if any(abs(existing - seek_seconds) < 0.05 for existing in candidates):
                continue
            candidates.append(seek_seconds)

        if not candidates:
            return [0.0]
        return candidates

    def _create_video_thumbnail_ffmpeg(self, file_path: str, thumbnail_path: str) -> str | None:
        """使用 FFmpeg 软解抽帧生成视频缩略图"""
        with track_perf("thumbnail.create_video_thumbnail_ffmpeg"):
            try:
                file_path = validate_safe_path(file_path)
            except ValueError:
                increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "invalid_path")
                return None

            if contains_injection_chars(file_path):
                increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "injection_blocked")
                return None

            dpi_scaled_size = int(self.BASE_SIZE * self.dpi_scale)
            temp_output_path = f"{thumbnail_path}.ffmpeg.tmp.jpg"
            scale_filter = f"scale={dpi_scaled_size}:{dpi_scaled_size}:force_original_aspect_ratio=decrease:flags=lanczos"

            seek_candidates = self._get_ffmpeg_seek_candidates(file_path)
            increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "seek_candidates", len(seek_candidates))

            for seek_seconds in seek_candidates:
                try:
                    if os.path.exists(temp_output_path):
                        os.remove(temp_output_path)
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                    pass

                command = [
                    get_ffmpeg_path(),
                    "-y",
                    "-hide_banner",
                    "-loglevel",
                    "error",
                    "-nostdin",
                    "-threads",
                    "2",
                ]

                if seek_seconds > 0:
                    command.extend(["-ss", f"{seek_seconds:.3f}"])

                command.extend([
                    "-i",
                    file_path,
                    "-map",
                    "0:v:0",
                    "-an",
                    "-sn",
                    "-dn",
                    "-frames:v",
                    "1",
                    "-vf",
                    scale_filter,
                    "-q:v",
                    "4",
                    temp_output_path,
                ])

                try:
                    completed = run_with_limited_output(
                        command,
                        text=True,
                        encoding="utf-8",
                        errors="replace",
                        timeout=self.FFMPEG_SOFT_TIMEOUT,
                        max_stdout_bytes=self.MAX_SUBPROCESS_OUTPUT_BYTES,
                        max_stderr_bytes=self.MAX_SUBPROCESS_OUTPUT_BYTES,
                        creationflags=self._get_subprocess_creationflags(),
                        startupinfo=self._get_subprocess_startupinfo(),
                    )
                except FileNotFoundError:
                    increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "ffmpeg_missing")
                    warning("ffmpeg未找到")
                    return None
                except subprocess.TimeoutExpired:
                    increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "timeout")
                    continue
                except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                    increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "subprocess_error")
                    continue

                if completed.returncode == 0 and os.path.exists(temp_output_path) and os.path.getsize(temp_output_path) > 0:
                    try:
                        os.replace(temp_output_path, thumbnail_path)
                        increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "success")
                        return thumbnail_path
                    except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                        increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "replace_error")
                else:
                    increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "attempt_failed")

            try:
                if os.path.exists(temp_output_path):
                    os.remove(temp_output_path)
            except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                pass

            increment_perf_counter("thumbnail.create_video_thumbnail_ffmpeg", "failure")
            warning(f"FFmpeg未能生成视频缩略图: {file_path}")
            return None

    def _build_video_thumbnail_subprocess_command(
        self,
        file_path: str,
        prefer_native: bool
    ) -> list[str]:
        """
        构建视频缩略图工作子进程命令。

        - 打包态：直接调用当前 exe，并通过内部参数进入 worker 模式
        - 开发态：通过 `python -m sopeek.app.main` 进入同一入口
        """
        prefer_native_arg = "1" if prefer_native else "0"
        dpi_scale_arg = str(float(self.dpi_scale))

        if getattr(sys, "frozen", False):
            return [
                sys.executable,
                "--spk-thumbnail-worker",
                file_path,
                dpi_scale_arg,
                prefer_native_arg,
            ]

        return [
            sys.executable,
            "-m",
            "sopeek.app.main",
            "--spk-thumbnail-worker",
            file_path,
            dpi_scale_arg,
            prefer_native_arg,
        ]

    def _create_video_thumbnail_batch_safe(
        self,
        file_path: str,
        thumbnail_path: str,
        legacy_thumbnail_path: str,
        prefer_native: bool = True
    ) -> str | None:
        """批量模式下的视频缩略图生成入口

        通过独立子进程隔离底层阻塞风险：
        - 硬解队列：子进程内走 Rust 原生链路，失败后回退 FFmpeg 软解；
        - 软解队列：子进程内强制走 FFmpeg 软解；
        - 父进程使用真实超时控制；
        - 超时后直接跳过当前文件，避免整个批量任务被卡死。
        """
        with track_perf("thumbnail.create_video_thumbnail_batch_safe"):
            increment_perf_counter(
                "thumbnail.create_video_thumbnail_batch_safe",
                "prefer_native" if prefer_native else "prefer_python",
            )
            timeout = max(int(self.BATCH_VIDEO_SUBPROCESS_TIMEOUT), int(self.VIDEO_PROCESSING_TIMEOUT) + 5)
            from sopeek._paths import src_dir

            project_root = str(src_dir())

            command = self._build_video_thumbnail_subprocess_command(
                file_path,
                prefer_native,
            )

            try:
                completed = run_with_limited_output(
                    command,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=timeout,
                    max_stdout_bytes=self.MAX_SUBPROCESS_OUTPUT_BYTES,
                    max_stderr_bytes=self.MAX_SUBPROCESS_OUTPUT_BYTES,
                    cwd=project_root,
                    creationflags=self._get_subprocess_creationflags(),
                    startupinfo=self._get_subprocess_startupinfo(),
                )
            except subprocess.TimeoutExpired:
                increment_perf_counter("thumbnail.create_video_thumbnail_batch_safe", "timeout")
                warning(f"视频缩略图生成超时，已跳过: {file_path}")
                return None
            except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
                increment_perf_counter("thumbnail.create_video_thumbnail_batch_safe", "subprocess_error")
                warning(f"启动视频缩略图子进程失败，已跳过: {file_path}, {e}")
                return None

            stderr_text = (completed.stderr or "").strip()
            filtered_stderr_text = self._record_subprocess_decode_stats(stderr_text)
            if getattr(completed, "stdout_truncated", False) or getattr(completed, "stderr_truncated", False):
                increment_perf_counter("thumbnail.create_video_thumbnail_batch_safe", "output_truncated")
                warning(f"视频缩略图子进程输出超过安全限制，已跳过: {file_path}")
                return None

            if completed.returncode == 0:
                increment_perf_counter("thumbnail.create_video_thumbnail_batch_safe", "success")
                if filtered_stderr_text:
                    debug(f"视频缩略图子进程输出: {filtered_stderr_text}")
                if self._get_cached_path_exists(thumbnail_path, force_refresh=True):
                    self._set_cached_path_exists(thumbnail_path, True)
                    return thumbnail_path
                if self._get_cached_path_exists(legacy_thumbnail_path, force_refresh=True):
                    self._set_cached_path_exists(legacy_thumbnail_path, True)
                    return legacy_thumbnail_path
                increment_perf_counter("thumbnail.create_video_thumbnail_batch_safe", "missing_output")
                output_tail = filtered_stderr_text[-400:] if filtered_stderr_text else ""
                warning(
                    f"视频缩略图子进程正常退出但未产出文件，已跳过: {file_path}"
                    + (f"，输出: {output_tail}" if output_tail else "")
                )
                return None

            increment_perf_counter("thumbnail.create_video_thumbnail_batch_safe", "failure")
            error_tail = filtered_stderr_text[-400:] if filtered_stderr_text else ""
            warning(
                f"视频缩略图子进程失败(returncode={completed.returncode})，已跳过: {file_path}"
                + (f"，异常输出: {error_tail}" if error_tail else "")
            )

            return None

    def _load_image(self, file_path: str, suffix: str) -> tuple[Image.Image | None, bool]:
        """
        加载图像文件（带尺寸限制和下采样）

        Args:
            file_path: 图像文件路径
            suffix: 文件后缀名

        Returns:
            Tuple[Optional[Image.Image], bool]: (图像对象, 是否成功)
        """
        if not _ensure_pil():
            return None, False
        from PIL import Image

        img = None

        try:
            if suffix in self.RAW_FORMATS:
                # RAW 快路径：优先提取相机内嵌 JPEG 预览（2~5ms，比全量 Demosaic 快 50~100x），
                # 无内嵌预览或失败时再回退 rawpy.postprocess(half_size=True)。
                try:
                    import io as _io
                    import rawpy as _rawpy

                    with _rawpy.imread(file_path) as _raw:
                        try:
                            thumb = _raw.extract_thumb()
                            if thumb.format == _rawpy.ThumbFormat.JPEG and thumb.data:
                                with Image.open(_io.BytesIO(thumb.data)) as _thumb_img:
                                    img = normalize_pil_image(_thumb_img)
                        except Exception:  # noqa: BLE001
                            img = None
                except ImportError:
                    warning(f"rawpy未安装，无法加载RAW: {file_path}")
                    return None, False
                except Exception:  # noqa: BLE001
                    img = None

                if img is None:
                    try:
                        img = load_raw_image(
                            file_path,
                            half_size=True,
                            use_camera_wb=True,
                            no_auto_bright=True,
                            output_bps=8,
                        )
                    except ImportError:
                        warning(f"rawpy未安装，无法加载RAW: {file_path}")
                        return None, False
            elif suffix in ('.avif', '.heic', '.heif'):
                # AVIF/HEIC/HEIF 格式（T2 门控容器；jp2 由 Pillow 原生支持走通用分支）
                try:
                    import pillow_avif  # noqa: F401  # side-effect: registers AVIF opener with Pillow
                except ImportError:
                    pass
                try:
                    import pillow_heif
                    pillow_heif.register_heif_opener()
                except ImportError:
                    pass
                with Image.open(file_path) as _pil_img:
                    img = normalize_pil_image(_pil_img)
            elif suffix in self.PSD_FORMATS:
                # PSD格式
                try:
                    from psd_tools import PSDImage
                    psd = PSDImage.open(file_path)
                    img = normalize_pil_image(psd.composite())
                except ImportError:
                    warning(f"psd-tools未安装，无法加载PSD: {file_path}")
                    return None, False
            elif suffix == '.svg':
                # SVG格式
                return self._load_svg_image(file_path)
            else:
                # 普通图像格式
                with Image.open(file_path) as _pil_img:
                    img = normalize_pil_image(_pil_img)

            # 检查图像尺寸并应用下采样
            img = self._apply_image_size_limit(img, file_path)

            return img, True

        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            warning(f"加载图像失败: {file_path}, {e}")
            if img is not None:
                try:
                    img.close()
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                    pass
            return None, False

    def _apply_image_size_limit(self, img: Image.Image, file_path: str) -> Image.Image:
        """
        应用图像尺寸限制，对超大图像进行下采样

        Args:
            img: PIL图像对象
            file_path: 文件路径（用于日志）

        Returns:
            Image.Image: 处理后的图像
        """
        from PIL import Image

        width, height = img.size
        total_pixels = width * height

        # 检查是否超过像素总数限制
        if total_pixels > self.MAX_IMAGE_PIXELS:
            scale = (self.MAX_IMAGE_PIXELS / total_pixels) ** 0.5
            new_width = int(width * scale)
            new_height = int(height * scale)
            img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)
            width, height = new_width, new_height

        # 检查是否超过尺寸限制
        if width > self.MAX_IMAGE_DIMENSION or height > self.MAX_IMAGE_DIMENSION:
            # 计算缩放比例
            scale = min(
                self.MAX_IMAGE_DIMENSION / width,
                self.MAX_IMAGE_DIMENSION / height
            )

            new_width = int(width * scale)
            new_height = int(height * scale)

            # 使用LANCZOS重采样（高质量）
            img = img.resize((new_width, new_height), Image.Resampling.LANCZOS)

        return img

    def _load_svg_image(self, file_path: str) -> tuple[Image.Image | None, bool]:
        """
        加载SVG图像

        Args:
            file_path: SVG文件路径

        Returns:
            Tuple[Optional[Image.Image], bool]: (图像对象, 是否成功)
        """
        if not _ensure_pil():
            return None, False
        from PIL import Image

        img = None
        qimage = None
        painter = None
        renderer = None
        event_name = "thumbnail.load_svg_image"

        try:
            with track_perf(event_name):
                from PySide6.QtCore import QRectF, Qt
                from PySide6.QtGui import QImage, QPainter
                from PySide6.QtSvg import QSvgRenderer

                cached_img = self._get_cached_svg_image(file_path)
                if cached_img is not None:
                    return cached_img, True

                # 直接使用QSvgRenderer渲染SVG，不经过SvgRenderer的复杂处理
                renderer = QSvgRenderer(file_path)

                if not renderer.isValid():
                    increment_perf_counter(event_name, "invalid_svg")
                    warning(f"无效SVG文件: {file_path}")
                    return None, False

                # 获取SVG的默认尺寸
                default_size = renderer.defaultSize()

                # 如果SVG没有设置尺寸，使用默认尺寸 256x256
                if default_size.width() <= 0 or default_size.height() <= 0:
                    render_width, render_height = 256, 256
                else:
                    # 保持原始比例，最大边为256
                    max_size = 256
                    scale = min(max_size / default_size.width(), max_size / default_size.height())
                    render_width = int(default_size.width() * scale)
                    render_height = int(default_size.height() * scale)

                    # 确保最小尺寸为1
                    render_width = max(1, render_width)
                    render_height = max(1, render_height)

                # 检查尺寸限制
                if render_width > self.MAX_IMAGE_DIMENSION or render_height > self.MAX_IMAGE_DIMENSION:
                    increment_perf_counter(event_name, "oversized_dimensions")
                    warning(f"SVG尺寸超限: {render_width}x{render_height}")
                    return None, False

                # 检查像素总数限制
                render_pixels = render_width * render_height
                if render_pixels > self.MAX_IMAGE_PIXELS:
                    increment_perf_counter(event_name, "oversized_pixels")
                    warning(f"SVG像素超限: {render_pixels}")
                    return None, False

                # 创建QImage用于渲染 - 直接使用计算好的保持比例的尺寸
                qimage = QImage(render_width, render_height, QImage.Format_ARGB32_Premultiplied)
                qimage.fill(Qt.transparent)

                # 创建画家并渲染
                painter = QPainter(qimage)
                painter.setRenderHint(QPainter.Antialiasing, True)
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)

                # 注意：不要再用 painter.scale() 手工缩放。QSvgRenderer.render(painter)
                # 会把 SVG 的 viewBox 按比例映射到画笔的 viewport（这里就是整张
                # 256×256 的 qimage），再叠加一次 painter.scale 就是双重放大：
                # 200×200 的 SVG 实测圆直径 232px（应为 112px）并越过右／下边界被裁掉。
                renderer.render(painter, QRectF(0.0, 0.0, float(render_width), float(render_height)))
                # 必须在 convertToFormat 之前结束画笔：转换会新建 QImage 并覆盖
                # `qimage` 变量，旧 QImage 的引用计数立刻归零被销毁，而画笔仍指
                # 着它 —— Qt 会打印「Cannot destroy paint device that is being
                # painted」，随后的 painter.end() 作用在已释放的设备上直接 abort
                # （实测批量生成 SVG 缩略图时崩溃）。
                painter.end()
                painter = None
                if qimage.format() != QImage.Format_RGBA8888:
                    qimage = qimage.convertToFormat(QImage.Format_RGBA8888)

                # 获取图像数据
                width = qimage.width()
                height = qimage.height()
                ptr = qimage.constBits()

                # 处理不同版本的PySide6
                if hasattr(ptr, 'tobytes'):
                    img_data = ptr.tobytes()
                elif hasattr(ptr, 'asstring'):
                    img_data = ptr.asstring()
                else:
                    img_data = bytes(ptr)

                # 验证数据长度
                expected_len = width * height * 4  # RGBA = 4 bytes per pixel
                if len(img_data) < expected_len:
                    increment_perf_counter(event_name, "short_image_data")
                    warning(f"SVG数据长度不足: {len(img_data)} < {expected_len}")
                    return None, False

                # 创建PIL图像
                img = Image.frombytes("RGBA", (width, height), img_data)
                self._store_svg_cache_image(file_path, img)
                increment_perf_counter(event_name, "render_success")
                return img, True

        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            increment_perf_counter(event_name, "failure")
            warning(f"加载SVG失败: {file_path}, {e}")
            return None, False
        finally:
            # 清理Qt资源
            if painter is not None:
                try:
                    painter.end()
                except Exception:  # noqa: BLE001, S110  # broad catch intentional at thumbnail pipeline; ignore intentional (thumbnail pipeline)
                    pass
            qimage = None
            renderer = None
            # 这里原来每张 SVG 都 gc.collect()，是为了掩盖「设备被提前销毁」的
            # 生命周期错误；根因已在转换前结束画笔修掉，不再需要全量 GC ——
            # 缩略图是并发批处理，每个文件一次全量回收会长时间占用 GIL，
            # 让主线程掉帧。

    def clear_thumbnails_for(self, file_paths) -> int:
        """按文件路径**精确**清除对应缩略图缓存（不触碰其它文件）。

        与 :meth:`clear_all_thumbnails` 的区别：本方法用
        ``get_thumbnail_path`` 的 md5 规则逐文件定位，**不做 glob 通配**，
        因此不会误删同名/同前缀缓存。

        Args:
            file_paths: 目标源文件路径可迭代对象。

        Returns:
            int: 实际删除的缓存文件数。
        """
        deleted = 0
        for file_path in file_paths or ():
            if not file_path:
                continue
            candidates = []
            try:
                candidates.append(self.get_thumbnail_path(str(file_path)))
                candidates.append(self.get_legacy_thumbnail_path(str(file_path)))
            except Exception as exc:  # noqa: BLE001 - 路径异常跳过该文件
                debug(f"[ThumbnailManager] 计算缩略图路径失败 {file_path}: {exc}")
                continue
            for candidate in candidates:
                try:
                    if os.path.isfile(candidate):
                        os.remove(candidate)
                        self._set_cached_path_exists(candidate, False)
                        deleted += 1
                except OSError as exc:
                    debug(f"[ThumbnailManager] 删除缩略图失败 {candidate}: {exc}")

        # 清掉内存里的帧缓存（键是**源文件路径**，不是缩略图路径）。
        with self._frame_cache_lock:
            for file_path in file_paths or ():
                cache = self._frame_caches.pop(str(file_path), None)
                if cache is not None:
                    cache.clear()
        return deleted

    def clear_all_thumbnails(self) -> int:
        """
        清理所有缩略图缓存

        Returns:
            int: 删除的文件数量
        """
        try:
            import glob

            if not os.path.exists(self._thumb_dir):
                return 0

            thumbnail_files = glob.glob(os.path.join(self._thumb_dir, f"*{self.THUMB_EXT_PRIMARY}"))
            thumbnail_files.extend(glob.glob(os.path.join(self._thumb_dir, f"*{self.THUMB_EXT_LEGACY}")))
            deleted_count = 0

            for file_path in thumbnail_files:
                if os.path.isfile(file_path):
                    try:
                        os.remove(file_path)
                        self._set_cached_path_exists(file_path, False)
                        deleted_count += 1
                    except OSError as e:
                        debug(f"[ThumbnailManager] 删除缩略图文件失败 {file_path}: {e}")

            with self._frame_cache_lock:
                for cache in self._frame_caches.values():
                    cache.clear()
                self._frame_caches.clear()

            with self._svg_cache_lock:
                for entry in self._svg_render_cache.values():
                    self._close_pil_image_quietly(entry.image)
                self._svg_render_cache.clear()
                self._set_svg_cache_metadata_locked()

            if self._is_native_available():
                self._rust_bridge.clear_cache()

            self._clear_path_exists_cache()

            info(f"已清理 {deleted_count} 个缩略图缓存")
            return deleted_count

        except Exception as e:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            error(f"清理缩略图缓存失败: {e}")
            return 0

    def get_thumbnail_count(self) -> int:
        """
        获取当前缩略图数量

        Returns:
            int: 缩略图文件数量
        """
        try:
            import glob

            if not os.path.exists(self._thumb_dir):
                return 0

            thumbnail_files = glob.glob(os.path.join(self._thumb_dir, f"*{self.THUMB_EXT_PRIMARY}"))
            thumbnail_files.extend(glob.glob(os.path.join(self._thumb_dir, f"*{self.THUMB_EXT_LEGACY}")))
            return len(thumbnail_files)

        except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
            return 0

    def _get_all_thumbnail_files(self) -> list[tuple[str, float]]:
        """
        获取所有缩略图文件及其时间戳

        Returns:
            List[Tuple[str, float]]: [(文件路径, 时间戳)]
        """
        thumbnail_files: list[tuple[str, float]] = []

        try:
            if not os.path.exists(self._thumb_dir):
                return thumbnail_files

            for filename in os.listdir(self._thumb_dir):
                if filename.endswith((self.THUMB_EXT_PRIMARY, self.THUMB_EXT_LEGACY)):
                    file_path = os.path.join(self._thumb_dir, filename)
                    try:
                        file_time = os.path.getctime(file_path)
                    except OSError:
                        try:
                            file_time = os.path.getmtime(file_path)
                        except OSError:
                            continue
                    thumbnail_files.append((file_path, file_time))
        except OSError:
            pass

        return thumbnail_files

    def clean_thumbnails(self, cleanup_period_days: int | None = None, max_cache_size: int = 2000) -> tuple[int, int]:
        """
        清理缩略图缓存，删除超过最大数量的旧文件，或删除超过指定天数的文件

        Args:
            cleanup_period_days: 缓存清理周期（天），如果提供则删除超过此天数的文件
            max_cache_size: 按数量清理时允许保留的最大文件数

        Returns:
            Tuple[int, int]: (删除的文件数量, 剩余的文件数量)
        """
        thumbnail_files = self._get_all_thumbnail_files()
        total_files = len(thumbnail_files)
        files_to_delete_paths: list[str] = []

        if cleanup_period_days:
            current_time = time.time()
            cutoff_time = current_time - (cleanup_period_days * 86400)
            for file_path, file_time in thumbnail_files:
                if file_time < cutoff_time:
                    files_to_delete_paths.append(file_path)
        else:
            if total_files <= max_cache_size:
                return 0, total_files

            files_to_delete = total_files - max_cache_size
            thumbnail_files.sort(key=lambda x: x[1])
            files_to_delete_paths = [file_path for file_path, _ in thumbnail_files[:files_to_delete]]

        deleted_count = 0
        for file_path in files_to_delete_paths:
            try:
                if os.path.exists(file_path):
                    os.remove(file_path)
                    self._set_cached_path_exists(file_path, False)
                    deleted_count += 1
            except OSError:
                pass

        return deleted_count, total_files - deleted_count

    def is_thumbnail_exists(self, file_path: str) -> bool:
        """
        检查指定文件的缩略图是否存在

        Args:
            file_path: 原始文件路径

        Returns:
            bool: 如果缩略图存在返回True，否则返回False
        """
        return self.has_thumbnail(file_path)

    def get_cache_statistics(self, max_cache_size: int = 2000) -> dict[str, float | None]:
        """
        获取缓存统计信息

        Args:
            max_cache_size: 用于计算占用比例的最大文件数阈值

        Returns:
            Dict[str, Optional[float]]: 缓存统计信息
        """
        thumbnail_files = self._get_all_thumbnail_files()
        total_files = len(thumbnail_files)

        if total_files == 0:
            return {
                "total_files": 0,
                "max_files": max_cache_size,
                "usage_percentage": 0,
                "oldest_file_time": None,
                "newest_file_time": None,
            }

        file_times = [file_time for _, file_time in thumbnail_files]
        oldest_time = min(file_times)
        newest_time = max(file_times)
        usage_percentage = (total_files / max_cache_size) * 100 if max_cache_size > 0 else 0

        return {
            "total_files": total_files,
            "max_files": max_cache_size,
            "usage_percentage": usage_percentage,
            "oldest_file_time": oldest_time,
            "newest_file_time": newest_time,
        }


def _run_batch_video_thumbnail_subprocess(file_path: str, dpi_scale: float, prefer_native: bool = True) -> int:
    """批量视频缩略图子进程入口"""
    try:
        manager = get_thumbnail_manager(dpi_scale)
        thumbnail_path = manager.get_thumbnail_path(file_path)
        legacy_thumbnail_path = manager.get_legacy_thumbnail_path(file_path)

        result = None
        skip_python_retry = False
        if prefer_native:
            native_status: int = STATUS_BRIDGE_UNAVAILABLE
            result, native_status = manager._create_native_thumbnail_with_status(
                file_path, thumbnail_path, legacy_thumbnail_path
            )
            # TOO_LARGE(-7)：跳过 ffmpeg 解码重试（告警已在 with_status 内部写入）
            skip_python_retry = native_status == STATUS_TOO_LARGE

        if result is None and not skip_python_retry:
            result = manager._create_video_thumbnail_ffmpeg(file_path, thumbnail_path)

        if result and os.path.exists(result):
            return 0
        return 2
    except Exception:  # noqa: BLE001  # broad catch intentional at thumbnail pipeline
        return 1


# 全局缩略图管理器实例
_thumbnail_manager = None


def get_thumbnail_manager(dpi_scale: float | None = None) -> ThumbnailManager:
    """
    获取全局缩略图管理器实例

    Args:
        dpi_scale: 可选 DPI 缩放因子；传 ``None`` 时保持现有实例已配置的缩放，
            防止无参调用把高分屏 DPR 重置回 ``1.0``。

    Returns:
        ThumbnailManager: 缩略图管理器实例
    """
    global _thumbnail_manager
    if _thumbnail_manager is None:
        _thumbnail_manager = ThumbnailManager(1.0 if dpi_scale is None else dpi_scale)
    elif dpi_scale is not None:
        _thumbnail_manager.set_dpi_scale(dpi_scale)
    return _thumbnail_manager


def create_thumbnail(file_path: str, dpi_scale: float = 1.0, force_regenerate: bool = False) -> str | None:
    """
    便捷函数：为文件创建缩略图

    Args:
        file_path: 文件路径
        dpi_scale: DPI缩放因子
        force_regenerate: 是否强制重新生成

    Returns:
        Optional[str]: 缩略图路径，失败返回None
    """
    manager = get_thumbnail_manager(dpi_scale)
    return manager.create_thumbnail(file_path, force_regenerate)


def get_thumbnail_path(file_path: str) -> str:
    """
    便捷函数：获取文件主缩略图路径

    Args:
        file_path: 文件路径

    Returns:
        str: 主缩略图路径
    """
    manager = get_thumbnail_manager()
    return manager.get_thumbnail_path(file_path)


def get_existing_thumbnail_path(file_path: str) -> str | None:
    """
    便捷函数：获取当前实际存在的缩略图路径。
    优先返回 JPG；若不存在则回退 PNG。
    """
    manager = get_thumbnail_manager()
    return manager.get_existing_thumbnail_path(file_path)


def has_thumbnail(file_path: str) -> bool:
    """
    便捷函数：检查文件是否已有缩略图

    Args:
        file_path: 文件路径

    Returns:
        bool: 是否存在缩略图
    """
    manager = get_thumbnail_manager()
    return manager.has_thumbnail(file_path)


def is_media_file(file_path: str) -> bool:
    """
    便捷函数：判断文件是否为媒体文件

    Args:
        file_path: 文件路径

    Returns:
        bool: 是否为媒体文件
    """
    manager = get_thumbnail_manager()
    return manager.is_media_file(file_path)


def is_image_file(file_path: str) -> bool:
    """
    便捷函数：判断文件是否为图片文件

    Args:
        file_path: 文件路径

    Returns:
        bool: 是否为图片文件
    """
    manager = get_thumbnail_manager()
    return manager.is_image_file(file_path)


def is_video_file(file_path: str) -> bool:
    """
    便捷函数：判断文件是否为视频文件

    Args:
        file_path: 文件路径

    Returns:
        bool: 是否为视频文件
    """
    manager = get_thumbnail_manager()
    return manager.is_video_file(file_path)


def clear_all_thumbnails() -> int:
    """
    便捷函数：清理所有缩略图缓存

    Returns:
        int: 删除的文件数量
    """
    manager = get_thumbnail_manager()
    return manager.clear_all_thumbnails()


def clean_thumbnails(cleanup_period_days: int | None = None, max_cache_size: int = 2000) -> tuple[int, int]:
    """
    便捷函数：清理缩略图缓存

    Args:
        cleanup_period_days: 缓存清理周期（天）
        max_cache_size: 按数量清理时允许保留的最大文件数

    Returns:
        Tuple[int, int]: (删除数量, 剩余数量)
    """
    manager = get_thumbnail_manager()
    return manager.clean_thumbnails(cleanup_period_days=cleanup_period_days, max_cache_size=max_cache_size)


def get_cache_statistics(max_cache_size: int = 2000) -> dict[str, float | None]:
    """
    便捷函数：获取缩略图缓存统计信息
    """
    manager = get_thumbnail_manager()
    return manager.get_cache_statistics(max_cache_size=max_cache_size)


# 模块导出
__all__ = [
    'ThumbnailManager',
    'clean_thumbnails',
    'clear_all_thumbnails',
    'create_thumbnail',
    'get_cache_statistics',
    'get_existing_thumbnail_path',
    'get_thumbnail_manager',
    'get_thumbnail_path',
    'has_thumbnail',
    'is_image_file',
    'is_media_file',
    'is_video_file',
]
