#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分层渐进缩略图调度器（Windows ``IThumbnailCache`` + Sopeek 回退链）。

工作流（按可视区优先排序，切目录经世代 token 即时取消）：

1. **Stage 1（``cache_only``）**：在 ``io`` 池调用 ``IThumbnailCache(WTS_INCACHEONLY)``，
   零网络读取本机 ``thumbcache_*.db``。命中高清直接回填；命中 ``WTS_LOWQUALITY``
   先回填低清并入升级队列；未命中入 Stage 2。
2. **Stage 2（``fast``）**：网络盘走 ``net`` 池、本地盘走 ``io`` 池，调用
   ``WTS_FASTEXTRACT`` 仅读文件头内嵌预览图（如 EXIF）。命中后按实际尺寸判别
   低清/高清，低清继续入 Stage 3 升级；未命中入 Stage 3。
3. **Stage 3（``extract``）**：网络盘走 ``net`` 池（受限并发，防止拖垮 SMB）、
   本地盘走 ``decode`` 池：
   - 常见媒体格式先调 ``IThumbnailCache(WTS_EXTRACT | WTS_SLOWRECLAIM)``（代理进程隔离）；
   - 系统不支持的格式（PSD/PSB/DDS/TGA/QOI/ICNS/RAW/SVG/专业视频等）或系统提取
     失败时，无缝回退 Sopeek 既有 ``ThumbnailManager.create_thumbnail`` 引擎。

线程约定：后台线程只构造线程安全的 ``QImage``（且立即 ``.copy()`` 脱离 ctypes
缓冲），``QPixmap`` 转换与 ``FileIconManager`` 写入一律在 UI 线程槽内执行。
"""

from __future__ import annotations

import os
import threading
from collections import deque
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from PySide6.QtCore import QObject, QRunnable, Signal
from PySide6.QtGui import QImage, QPixmap

from sopeek.core import pools as thread_pools
from sopeek.core.managers.thumbnail_manager import (
    get_existing_thumbnail_path,
    get_thumbnail_manager,
    is_media_file,
)
from sopeek.core.native.bridges import win_thumbnail_cache as win_tc
from sopeek.services.file_icon_manager import FileIconManager
from sopeek.utils.app_logger import debug

# 阶段标识
STAGE_CACHE_ONLY: str = "cache_only"
STAGE_FAST: str = "fast"
STAGE_EXTRACT: str = "extract"


def _bgra_result_to_qimage(result: win_tc.ThumbnailCacheResult) -> Optional[QImage]:
    """将 ``ThumbnailCacheResult`` 的顶向下 32 位 BGRA 字节转为独立 ``QImage``。"""
    w = int(result.width)
    h = int(result.height)
    expected = w * h * 4
    if w <= 0 or h <= 0 or len(result.bgra_bytes) < expected:
        return None
    fmt = (
        QImage.Format.Format_ARGB32
        if result.has_alpha
        else QImage.Format.Format_RGB32
    )
    img = QImage(result.bgra_bytes, w, h, w * 4, fmt)
    if img.isNull():
        return None
    return img.copy()


class _BridgeSignals(QObject):
    """后台任务 → UI 线程的跨线程信号桥梁。"""

    image_ready = Signal(int, str, object, int, int, float, bool)
    task_done = Signal(int, str, str, bool)


class _LayeredThumbTask(QRunnable):
    """单文件单阶段任务（保持粒度=1，避免慢速网络文件拖死整批）。"""

    def __init__(
        self,
        scheduler: "SystemThumbnailScheduler",
        signals: _BridgeSignals,
        token: int,
        cancel_event: threading.Event,
        file_path: str,
        stage: str,
        bucket_size: int,
        icon_size: int,
        dpr: float,
        is_network: bool,
        allow_system: bool,
        allow_fallback: bool,
    ) -> None:
        super().__init__()
        self.setAutoDelete(False)
        self._scheduler = scheduler
        self._signals = signals
        self._token = token
        self._cancel_event = cancel_event
        self._file_path = file_path
        self._stage = stage
        self._bucket_size = bucket_size
        self._icon_size = icon_size
        self._dpr = dpr
        self._is_network = is_network
        self._allow_system = allow_system
        self._allow_fallback = allow_fallback

    def _is_cancelled(self) -> bool:
        return self._cancel_event.is_set() or not self._scheduler._token_is_current(
            self._token
        )

    def _safe_emit_done(self, need_next: bool) -> None:
        """安全发射 task_done：宿主销毁后静默忽略 RuntimeError。"""
        try:
            self._signals.task_done.emit(
                self._token, self._file_path, self._stage, need_next
            )
        except RuntimeError:
            pass

    def _safe_emit_image(
        self,
        image: QImage,
        quality: int,
        is_low: bool,
    ) -> None:
        """安全发射 image_ready：宿主销毁后静默忽略 RuntimeError。"""
        try:
            self._signals.image_ready.emit(
                self._token,
                self._file_path,
                image,
                quality,
                self._icon_size,
                self._dpr,
                is_low,
            )
        except RuntimeError:
            pass

    def run(self) -> None:
        if self._is_cancelled():
            self._safe_emit_done(False)
            return

        need_next = False
        try:
            if self._stage == STAGE_CACHE_ONLY:
                need_next = self._run_cache_only()
            elif self._stage == STAGE_FAST:
                need_next = self._run_fast()
            elif self._stage == STAGE_EXTRACT:
                self._run_extract()
        except Exception as exc:  # noqa: BLE001 - 后台容错，不向外泄漏异常
            debug(f"[SystemThumb] 任务异常 ({self._stage}): {self._file_path}, {exc}")
        finally:
            self._safe_emit_done(need_next)

    def _emit_result(
        self,
        result: win_tc.ThumbnailCacheResult,
        *,
        force_low: bool = False,
    ) -> bool:
        """发射 QImage 并返回是否仍需更高质量升级。"""
        image = _bgra_result_to_qimage(result)
        if image is None or image.isNull():
            return True
        is_low = bool(force_low or result.is_low_quality)
        if max(result.width, result.height) < min(self._bucket_size, 128):
            is_low = True
        quality = (
            FileIconManager.THUMB_QUALITY_LOW
            if is_low
            else FileIconManager.THUMB_QUALITY_HIGH
        )
        self._safe_emit_image(image, quality, is_low)
        return is_low

    def _run_cache_only(self) -> bool:
        if not self._allow_system:
            return True
        result = win_tc.get_thumbnail(
            self._file_path,
            self._bucket_size,
            mode="cache_only",
            allow_slow_reclaim=False,
            scale_to_requested=True,
        )
        if result is None:
            return True
        if self._is_cancelled():
            return False
        return self._emit_result(result)

    def _run_fast(self) -> bool:
        if not self._allow_system:
            return True
        result = win_tc.get_thumbnail(
            self._file_path,
            self._bucket_size,
            mode="fast",
            allow_slow_reclaim=self._is_network,
            scale_to_requested=True,
        )
        if result is None:
            return True
        if self._is_cancelled():
            return False
        return self._emit_result(result)

    def _run_extract(self) -> None:
        if self._allow_system:
            result = win_tc.get_thumbnail(
                self._file_path,
                self._bucket_size,
                mode="extract",
                allow_slow_reclaim=True,
                scale_to_requested=True,
            )
            if self._is_cancelled():
                return
            if result is not None:
                self._emit_result(result, force_low=False)
                return

        if not self._allow_fallback or self._is_cancelled():
            return

        # 回退 Sopeek 既有 Rust / FFmpeg / Python 管线（保住 100+ 格式全覆盖）
        thumb_path = get_thumbnail_manager().create_thumbnail(self._file_path)
        if not thumb_path or self._is_cancelled():
            return
        image = QImage(thumb_path)
        if image.isNull():
            return
        self._safe_emit_image(image, FileIconManager.THUMB_QUALITY_HIGH, False)


class SystemThumbnailScheduler(QObject):
    """可视区优先的分层缩略图调度器。"""

    # 同时在途任务上限（按池再受 core.pools 预算约束）
    _MAX_INFLIGHT_CACHE: int = 8
    _MAX_INFLIGHT_FAST_LOCAL: int = 4
    _MAX_INFLIGHT_FAST_NET: int = 2
    _MAX_INFLIGHT_EXTRACT_LOCAL: int = 3
    _MAX_INFLIGHT_EXTRACT_NET: int = 2

    def __init__(self, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self._lock = threading.Lock()
        self._token: int = 0
        self._cancel_event = threading.Event()
        self._cancel_holder: List[threading.Event] = [self._cancel_event]
        self._enabled: bool = True
        self._icon_size: int = 48
        self._dpr: float = 1.0
        self._bucket_size: int = 96

        # 三个阶段队列（deque 支持将可视区条目提到队头）
        self._queues: Dict[str, deque[str]] = {
            STAGE_CACHE_ONLY: deque(),
            STAGE_FAST: deque(),
            STAGE_EXTRACT: deque(),
        }
        self._queued_sets: Dict[str, Set[str]] = {
            STAGE_CACHE_ONLY: set(),
            STAGE_FAST: set(),
            STAGE_EXTRACT: set(),
        }
        self._inflight: Dict[str, Set[str]] = {
            STAGE_CACHE_ONLY: set(),
            STAGE_FAST: set(),
            STAGE_EXTRACT: set(),
        }
        # 已达成最高质量（或不再升级）的 normcase 路径集合
        self._completed: Set[str] = set()
        # 路径元数据缓存（避免重复判断盘符类型与后缀）
        self._meta: Dict[str, Tuple[bool, bool]] = {}  # path -> (is_network, allow_system)

        self._signals = _BridgeSignals(self)
        self._signals.image_ready.connect(self._on_image_ready)
        self._signals.task_done.connect(self._on_task_done)
        cancel_holder = self._cancel_holder
        self.destroyed.connect(lambda *_args, h=cancel_holder: h[0].set())

    # ── 公共控制接口 ────────────────────────────────────────────────────────

    def is_enabled(self) -> bool:
        return self._enabled

    def set_enabled(self, enabled: bool) -> None:
        flag = bool(enabled)
        if self._enabled == flag:
            return
        self._enabled = flag
        if not flag:
            self.cancel()

    @staticmethod
    def _norm_key(file_path: str) -> str:
        """统一调度器内部路径去重键（兼容混合斜杠与 Windows 大小写）。"""
        if not file_path:
            return ""
        return os.path.normcase(os.path.normpath(file_path))

    def start_preheat(
        self,
        file_paths: Sequence[str],
        *,
        visible_paths: Optional[Sequence[str]] = None,
        icon_size: int = 48,
        dpr: float = 1.0,
    ) -> int:
        """开启一轮目录级分层预热（取消旧目录在途任务）。

        Returns:
            int: 实际入队的媒体文件数量。
        """
        self.cancel()
        if not self._enabled or not file_paths:
            return 0
        if not win_tc.is_supported_platform():
            return 0

        icon_size = max(16, int(icon_size))
        dpr = max(1.0, float(dpr or 1.0))
        bucket_size = win_tc.select_thumbnail_bucket(int(round(icon_size * dpr * 1.15)))

        ordered = self._order_visible_first(file_paths, visible_paths)
        with self._lock:
            token = self._token
            self._icon_size = icon_size
            self._dpr = dpr
            self._bucket_size = bucket_size

        return self._enqueue_ordered_paths(ordered, token, icon_size, dpr)

    def enqueue_paths(
        self,
        file_paths: Sequence[str],
        *,
        icon_size: int = 48,
        dpr: float = 1.0,
    ) -> int:
        """增量入队待预热路径（不取消已在途任务，供储存池逐项/批量加入使用）。

        Returns:
            int: 实际新增入队的媒体文件数量。
        """
        if not self._enabled or not file_paths:
            return 0
        if not win_tc.is_supported_platform():
            return 0

        icon_size = max(16, int(icon_size))
        dpr = max(1.0, float(dpr or 1.0))
        bucket_size = win_tc.select_thumbnail_bucket(int(round(icon_size * dpr * 1.15)))
        with self._lock:
            token = self._token
            if not self._meta:
                self._icon_size = icon_size
                self._dpr = dpr
                self._bucket_size = bucket_size
            else:
                eff_icon_size = self._icon_size
                eff_dpr = self._dpr
                icon_size = eff_icon_size
                dpr = eff_dpr
        return self._enqueue_ordered_paths(file_paths, token, icon_size, dpr)

    def _enqueue_ordered_paths(
        self,
        ordered: Sequence[str],
        token: int,
        icon_size: int,
        dpr: float,
    ) -> int:
        """过滤并将媒体路径入队到初始阶段（去重、跳过已有高清/磁盘缩略图）。"""
        icon_manager = FileIconManager()
        enqueued = 0
        for file_path in ordered:
            if not file_path or not is_media_file(file_path):
                continue
            norm = self._norm_key(file_path)
            if icon_manager.has_high_quality_thumbnail(file_path, icon_size, dpr):
                with self._lock:
                    self._completed.add(norm)
                continue
            # Sopeek 本地磁盘已有缩略图时直接视为高清就绪，不重复走系统提取
            if get_existing_thumbnail_path(file_path):
                with self._lock:
                    self._completed.add(norm)
                continue

            suffix = os.path.splitext(file_path)[1].lower()
            allow_system = win_tc.is_system_thumbnail_suffix(suffix)
            is_net = win_tc.is_network_path(file_path)

            with self._lock:
                if token != self._token:
                    return 0
                if norm in self._completed:
                    continue
                if any(
                    norm == self._norm_key(p)
                    for st in (STAGE_CACHE_ONLY, STAGE_FAST, STAGE_EXTRACT)
                    for p in (self._queued_sets[st] | self._inflight[st])
                ):
                    continue
                self._meta[file_path] = (is_net, allow_system)
                initial_stage = STAGE_CACHE_ONLY if allow_system else STAGE_EXTRACT
                self._queues[initial_stage].append(file_path)
                self._queued_sets[initial_stage].add(file_path)
                enqueued += 1

        if enqueued > 0:
            self._dispatch()
        return enqueued

    def invalidate_paths(self, file_paths: Optional[Sequence[str]] = None) -> None:
        """失效指定路径的已完成/排队状态（``None`` 或空序列表示全部取消）。"""
        if not file_paths:
            self.cancel()
            return
        target_norms = {self._norm_key(p) for p in file_paths if p}
        if not target_norms:
            return
        with self._lock:
            self._completed.difference_update(target_norms)
            for stage in (STAGE_CACHE_ONLY, STAGE_FAST, STAGE_EXTRACT):
                queue = self._queues[stage]
                qset = self._queued_sets[stage]
                if queue:
                    kept = [p for p in queue if self._norm_key(p) not in target_norms]
                    queue.clear()
                    queue.extend(kept)
                    qset.intersection_update(kept)
            for path in list(self._meta.keys()):
                if self._norm_key(path) in target_norms:
                    self._meta.pop(path, None)

    def update_visible_paths(self, visible_paths: Iterable[str]) -> None:
        """滚动后将当前可视区内的待处理路径提到各队列最前端。"""
        if not self._enabled:
            return
        targets = [p for p in visible_paths if p]
        if not targets:
            return
        target_set = set(targets)
        with self._lock:
            for stage in (STAGE_CACHE_ONLY, STAGE_FAST, STAGE_EXTRACT):
                queue = self._queues[stage]
                if not queue:
                    continue
                qset = self._queued_sets[stage]
                if not (qset & target_set):
                    continue
                front: List[str] = []
                rest: List[str] = []
                for path in queue:
                    if path in target_set:
                        front.append(path)
                    else:
                        rest.append(path)
                queue.clear()
                queue.extend(front)
                queue.extend(rest)
        self._dispatch()

    def cancel(self) -> None:
        """取消当前世代全部排队任务（旧在途回调会被世代 token 丢弃）。"""
        with self._lock:
            self._token += 1
            self._cancel_event.set()
            self._cancel_event = threading.Event()
            self._cancel_holder[0] = self._cancel_event
            for stage in (STAGE_CACHE_ONLY, STAGE_FAST, STAGE_EXTRACT):
                self._queues[stage].clear()
                self._queued_sets[stage].clear()
                self._inflight[stage].clear()
            self._completed.clear()
            self._meta.clear()

    # ── 内部调度 ────────────────────────────────────────────────────────────

    @staticmethod
    def _order_visible_first(
        file_paths: Sequence[str],
        visible_paths: Optional[Sequence[str]],
    ) -> List[str]:
        """去重并把可视区路径提前。"""
        seen: Set[str] = set()
        ordered: List[str] = []
        if visible_paths:
            all_set = set(file_paths)
            for p in visible_paths:
                if p and p in all_set and p not in seen:
                    seen.add(p)
                    ordered.append(p)
        for p in file_paths:
            if p and p not in seen:
                seen.add(p)
                ordered.append(p)
        return ordered

    def _token_is_current(self, token: int) -> bool:
        return token == self._token

    def _stage_limit(self, stage: str, is_network: bool) -> int:
        from sopeek.core.native.platform_timing import get_active_profile

        profile = get_active_profile()
        if profile == "powersave":
            if stage == STAGE_CACHE_ONLY:
                return 2
            if stage == STAGE_FAST:
                return 1
            return 1
        if profile == "balanced":
            if stage == STAGE_CACHE_ONLY:
                return 4
            if stage == STAGE_FAST:
                return 1 if is_network else 2
            return 1 if is_network else 2
        if stage == STAGE_CACHE_ONLY:
            return self._MAX_INFLIGHT_CACHE
        if stage == STAGE_FAST:
            return (
                self._MAX_INFLIGHT_FAST_NET
                if is_network
                else self._MAX_INFLIGHT_FAST_LOCAL
            )
        return (
            self._MAX_INFLIGHT_EXTRACT_NET
            if is_network
            else self._MAX_INFLIGHT_EXTRACT_LOCAL
        )

    def _pool_for_stage(self, stage: str, is_network: bool) -> str:
        if stage == STAGE_CACHE_ONLY:
            return "io"
        if stage == STAGE_FAST:
            return "net" if is_network else "io"
        return "net" if is_network else "decode"

    def _dispatch(self) -> None:
        """按 Stage 1 → Stage 2 → Stage 3 优先级尽量填满各阶段并发槽位。"""
        to_launch: List[Tuple[_LayeredThumbTask, str, int]] = []
        with self._lock:
            token = self._token
            cancel_event = self._cancel_event
            icon_size = self._icon_size
            dpr = self._dpr
            bucket_size = self._bucket_size

            for stage, priority in (
                (STAGE_CACHE_ONLY, 10),
                (STAGE_FAST, 5),
                (STAGE_EXTRACT, 0),
            ):
                queue = self._queues[stage]
                qset = self._queued_sets[stage]
                inflight = self._inflight[stage]
                # 按本阶段队列首个待处理项判断网络/本地并发上限
                skipped: List[str] = []
                while queue:
                    candidate = queue[0]
                    is_net, allow_system = self._meta.get(candidate, (False, True))
                    limit = self._stage_limit(stage, is_net)
                    if len(inflight) >= limit:
                        # 若队头是网络盘占满，尝试后面可运行的本地项不阻塞，避免复杂性仅跳有限次
                        break
                    queue.popleft()
                    qset.discard(candidate)
                    norm = self._norm_key(candidate)
                    if norm in self._completed or candidate in inflight:
                        continue
                    inflight.add(candidate)
                    pool_name = self._pool_for_stage(stage, is_net)
                    task = _LayeredThumbTask(
                        scheduler=self,
                        signals=self._signals,
                        token=token,
                        cancel_event=cancel_event,
                        file_path=candidate,
                        stage=stage,
                        bucket_size=bucket_size,
                        icon_size=icon_size,
                        dpr=dpr,
                        is_network=is_net,
                        allow_system=allow_system,
                        allow_fallback=True,
                    )
                    to_launch.append((task, pool_name, priority))
                if skipped:
                    queue.extendleft(reversed(skipped))

        for task, pool_name, priority in to_launch:
            thread_pools.start(task, pool_name=pool_name, priority=priority)

    # ── UI 线程槽 ───────────────────────────────────────────────────────────

    def _on_image_ready(
        self,
        token: int,
        file_path: str,
        image: object,
        quality: int,
        icon_size: int,
        dpr: float,
        is_low: bool,
    ) -> None:
        if token != self._token:
            return
        if not isinstance(image, QImage) or image.isNull():
            return
        pixmap = QPixmap.fromImage(image)
        if pixmap.isNull():
            return
        if dpr > 0:
            pixmap.setDevicePixelRatio(1.0)
        FileIconManager().store_thumbnail_pixmap_any_tier(
            file_path, pixmap, icon_size, dpr, quality=quality
        )
        if not is_low:
            with self._lock:
                self._completed.add(self._norm_key(file_path))

    def _on_task_done(
        self, token: int, file_path: str, stage: str, need_next: bool
    ) -> None:
        if token != self._token:
            return
        with self._lock:
            self._inflight[stage].discard(file_path)
            norm = self._norm_key(file_path)
            if need_next and norm not in self._completed:
                if stage == STAGE_CACHE_ONLY:
                    next_stage = STAGE_FAST
                elif stage == STAGE_FAST:
                    next_stage = STAGE_EXTRACT
                else:
                    next_stage = ""
                if (
                    next_stage
                    and file_path not in self._queued_sets[next_stage]
                    and file_path not in self._inflight[next_stage]
                ):
                    self._queues[next_stage].append(file_path)
                    self._queued_sets[next_stage].add(file_path)
            elif not need_next and stage == STAGE_EXTRACT:
                self._completed.add(norm)
        self._dispatch()


__all__ = [
    "STAGE_CACHE_ONLY",
    "STAGE_EXTRACT",
    "STAGE_FAST",
    "SystemThumbnailScheduler",
]
