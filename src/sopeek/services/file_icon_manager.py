#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

FileIconManager — SVG 图标管线 + L1/L2 缓存 + 未知文件文字叠加
四层架构的服务层，负责所有文件类型图标的统一生成、缓存和分发。
"""

from __future__ import annotations

import os
import threading
from collections import OrderedDict
from typing import Optional

from PySide6.QtCore import QObject, Qt, QRectF, Signal
from PySide6.QtGui import (
    QPixmap,
    QPixmapCache,
    QPainter,
    QFont,
    QFontMetrics,
    QColor,
)

from sopeek.core.managers.thumbnail_manager import get_existing_thumbnail_path
from sopeek.core.preview.svg_renderer import SvgRenderer
from sopeek.ui.theme import tm
from sopeek.utils.async_icon_loader import AsyncIconLoader
from sopeek.utils.file_icon_helper import get_file_icon_path


class FileIconManager(QObject):
    """SVG 图标管线管理器（线程安全单例）。

    提供完整的 SVG 图标生成管线：
    - 基于文件信息（suffix、is_dir）获取对应图标 SVG 路径
    - 通过 SvgRenderer 渲染为 QPixmap（含主题色替换）
    - 未知文件/压缩包自动叠加文字标识
    - 双层缓存：L1 OrderedDict(256) + L2 QPixmapCache
    - 通用缓存键包含 5 个主题色，主题变更时自动失效；图片/视频的
      「无缩略图回退图标」与 exe/lnk/url 的主题化占位符同样按主题签名
      分键（真实缩略图与真实系统图标与主题无关，保持原键）

    Signals:
        system_icon_loaded(str): 系统图标异步加载完成通知（预留 Todo 2）
    """

    _instance: Optional[FileIconManager] = None
    _lock = threading.Lock()
    _initialized = False
    _ICON_CACHE_MAX_ENTRIES: int = 256
    _SYSTEM_ICON_CACHE_MAX_ENTRIES: int = 256
    _SYSTEM_ICON_PLACEHOLDER_CACHE_MAX_ENTRIES: int = 256
    #: P7.3 家族总预算：三套缓存共享同一个条目上限（同 key 去重后总量
    #: 从 3×256 收敛到 256，条目 −66%）。单项上限仍保留（兼容既有测试与
    #: 单价缓存语义），但三项之和超过本预算时按 LRU 跨缓存淘汰。
    _ICON_CACHE_FAMILY_BUDGET: int = 256

    system_icon_loaded = Signal(str)  # 系统图标异步加载完成通知
    thumbnail_loaded = Signal(str)  # 分层缩略图（系统缓存/快抽/高清升级）就绪通知

    # 缩略图质量等级（仅允许向上覆盖，防止低清图覆盖已就绪高清图）
    THUMB_QUALITY_NONE: int = 0
    THUMB_QUALITY_LOW: int = 1
    THUMB_QUALITY_HIGH: int = 2

    # 文件后缀常量集合（与 ThumbnailManager 全格式矩阵对齐，避免已生成缩略图不显示）
    _PHOTO_SUFFIXES = frozenset({
        "jpg", "jpeg", "png", "gif", "bmp", "webp", "tif", "tiff", "svg",
        "avif", "heic", "heif", "jp2", "ico", "cur", "icns", "dds", "tga",
        "qoi", "pbm", "pgm", "ppm", "pnm", "pam", "dib", "xcf", "jxr", "vp8",
        "cr2", "cr3", "nef", "arw", "dng", "orf", "raf", "rw2", "pef", "x3f",
        "psd", "psb",
    })
    _VIDEO_SUFFIXES = frozenset({
        "mp4", "mov", "avi", "mkv", "wmv", "flv", "webm", "m4v", "mpeg", "mpg",
        "mxf", "vob", "m2ts", "ts", "mts", "m2t", "dv", "prores", "3gp", "hevc", "h264",
    })
    _SYSTEM_ICON_SUFFIXES = frozenset({"lnk", "exe", "url"})

    # ------------------------------------------------------------------
    # Singleton
    # ------------------------------------------------------------------

    def __new__(cls, *args, parent=None) -> FileIconManager:
        with cls._lock:
            if cls._instance is None:
                cls._instance = super().__new__(cls, *args)
            return cls._instance

    def __init__(self, parent=None) -> None:
        with self._lock:
            if self._initialized:
                return
            super().__init__(parent)
            self._initialized = True
            # P7.2：构造期自应用内存预算档位。
            # 启动路径不能为了打补丁而提前导入本模块（冷导入 174–290ms），因此
            # 预算侧把它标为 pending，由这里在实例化时自己读档位。
            self._apply_budget_limits()
            self._icon_cache: OrderedDict = OrderedDict()
            # 缩略图键 -> 质量等级（LOW=1 / HIGH=2），与 _icon_cache 同锁保护
            self._thumb_quality: dict[tuple, int] = {}
            # 统一使用同一把 RLock 保护三套内存缓存，彻底消除跨缓存锁顺序反转
            # （AB-BA 死锁）及 _trim_cache_family 无锁修改 _icon_cache 的竞态。
            shared_cache_lock = threading.RLock()
            self._cache_lock = shared_cache_lock
            self._system_icon_cache: OrderedDict[str, QPixmap] = OrderedDict()
            self._system_icon_cache_lock = shared_cache_lock
            # 主题化占位符缓存：键为 (file_path, *主题签名)。真实系统图标
            # 与主题无关，单独放在 _system_icon_cache；占位符由 SVG 主题色
            # 渲染，配色变化后需按新签名重新渲染。
            self._system_icon_placeholder_cache: OrderedDict = OrderedDict()
            self._system_icon_placeholder_lock = shared_cache_lock
            # 缩略图右下角类型角标缓存（仅按类型/尺寸/DPR/主题分键，条目极少）。
            self._type_badge_cache: OrderedDict = OrderedDict()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    @classmethod
    def _apply_budget_limits(cls) -> bool:
        """按内存预算档位设置图标缓存上限（P7.2，构造期自应用）。

        Returns:
            bool: 是否已应用（预算模块不可用时保持类默认值）。
        """
        try:
            from sopeek.core.memory_budget import get_memory_budget

            tier = get_memory_budget().tier  # property，不是方法
        except Exception:  # noqa: BLE001 - 预算不可用时保持默认上限
            return False
        cls._ICON_CACHE_MAX_ENTRIES = tier.icon_cache_entries
        cls._SYSTEM_ICON_CACHE_MAX_ENTRIES = tier.icon_cache_entries
        cls._SYSTEM_ICON_PLACEHOLDER_CACHE_MAX_ENTRIES = tier.icon_cache_entries
        cls._ICON_CACHE_FAMILY_BUDGET = tier.icon_cache_entries
        return True

    def get_icon_pixmap(self, file_info: dict, icon_size: int, dpr: float) -> QPixmap:
        """获取文件图标 QPixmap（完整的 SVG 解析 → 缩略图 → 缓存管线）。

        优先级：
        1. 目录 → 文件夹 SVG 图标
        2. 照片/视频 → 优先返回已存在的缩略图
        3. 系统图标（exe/lnk/url）→ SVG 占位符 + 触发异步加载
        4. 其他 → SVG 图标（含未知文件文字叠加）

        Args:
            file_info: 文件信息字典（必须含 ``suffix``、``is_dir`` 等字段）。
            icon_size: 图标逻辑尺寸（物理像素 = icon_size × dpr）。
            dpr: 设备像素比。

        Returns:
            渲染完成的 QPixmap；失败时返回空 QPixmap。
        """
        return self._get_icon_pixmap_impl(file_info, icon_size, dpr, _trigger_async=True)

    def _get_icon_pixmap_impl(
        self,
        file_info: dict,
        icon_size: int,
        dpr: float,
        _trigger_async: bool = True,
    ) -> QPixmap:
        """``get_icon_pixmap`` 的内部实现，支持控制是否触发异步加载。

        Args:
            file_info: 文件信息字典。
            icon_size: 图标逻辑尺寸。
            dpr: 设备像素比。
            _trigger_async: 是否触发系统图标的异步加载（预加载时设为 False）。

        Returns:
            渲染完成的 QPixmap。
        """
        # 1. 确定 suffix
        is_dir = file_info.get("is_dir", False)
        if is_dir:
            suffix = "dir"
        else:
            suffix = str(file_info.get("suffix", "")).lower()

        file_path = file_info.get("path", "")

        # 3. 读取主题色
        base_color, auxiliary_color, normal_color, accent_color, secondary_color = (
            self._get_theme_colors()
        )

        # ── 图片 / 视频类型：完全走含文件路径的缩略图键体系 ────────────
        # NOTE: 图片/视频的图标内容按文件个体而定（磁盘缩略图或默认类型
        # 图标），绝不能使用按 suffix 共享的键——否则目录中任一「无缩略图」
        # 的同后缀文件先渲染默认图标后，会把共享键污染为默认图标，导致
        # 其余「已有缩略图」的同后缀文件在缓存命中时被劫持，滚动重渲染
        # 后缩略图消失回退默认图标（互串问题的镜像形态）。
        if not is_dir and (suffix in self._PHOTO_SUFFIXES or suffix in self._VIDEO_SUFFIXES):
            return self._get_media_icon_pixmap(
                file_info, file_path, icon_size, dpr,
            )

        # ── 系统图标（exe / lnk / url）：独立管线 ─────────────────────
        # 真实 Windows 图标（与主题无关，按路径缓存）优先；异步加载未就绪
        # 时返回主题化 SVG 占位符（按 (路径, 主题签名) 缓存，换色后自动
        # 重渲染）。两者都在通用 L1/L2 之前判定：旧实现把占位符写进后缀
        # 共享的通用键，同后缀所有文件的占位符互相污染，且异步真实图标
        # 到达后被通用键命中遮蔽，换色后占位符颜色也永久过期。
        if not is_dir and suffix in self._SYSTEM_ICON_SUFFIXES:
            return self._get_system_icon_pixmap(
                file_info, file_path, icon_size, dpr, _trigger_async,
            )

        # 4. 构建缓存键（含全部 5 个主题色 → 主题变更自动失效）
        cache_key = (
            "svg",
            suffix,
            icon_size,
            dpr,
            base_color,
            auxiliary_color,
            normal_color,
            accent_color,
            secondary_color,
        )

        # 5. L1 缓存查询（OrderedDict，线程安全）——命中时跳过下方全部
        #    icon_path 磁盘 stat 与渲染，这是 resize 重绘热路径的关键。
        #    注意行为变化：缓存命中不再实时 stat 图标文件，图标文件被删除后
        #    视觉上仍保留旧图标，直到缓存淘汰（256 项 LRU）或主题变化。
        with self._cache_lock:
            cached = self._icon_cache.get(cache_key)
            if cached is not None and not cached.isNull():
                self._icon_cache.move_to_end(cache_key)
                return cached

        # 6. L2 缓存查询（QPixmapCache）
        qp_cache_key = f"spk_fim_{hash(cache_key)}"
        qp_cached = QPixmap()
        if QPixmapCache.find(qp_cache_key, qp_cached) and not qp_cached.isNull():
            with self._cache_lock:
                self._icon_cache[cache_key] = qp_cached
                self._icon_cache.move_to_end(cache_key)
                self._trim_cache()
            return qp_cached

        # 7. 缓存 miss：此时才解析图标路径（磁盘 stat 每文件仅首次发生）
        icon_path = get_file_icon_path(file_info)
        if not icon_path or not os.path.exists(icon_path):
            return QPixmap()

        # 计算图标（SVG 管线）
        icon_path_lower = icon_path.replace("\\", "/")
        is_unknown = "未知底板" in icon_path_lower
        is_archive = "压缩文件" in icon_path_lower

        if is_dir:
            pixmap = SvgRenderer.render_svg_to_exact_pixmap(
                icon_path,
                icon_width=icon_size,
                icon_height=icon_size,
                replace_colors=True,
                device_pixel_ratio=dpr,
            )
        elif is_unknown or is_archive:
            if is_unknown:
                display_text = suffix.upper() if suffix else ""
                if not display_text or len(display_text) >= 5:
                    display_text = "FILE"
            else:
                display_text = f".{suffix}" if suffix else ""
                if not display_text or len(display_text) >= 5:
                    display_text = "FILE"
            pixmap = self._build_unknown_icon_pixmap(
                icon_path, display_text, icon_size, dpr,
            )
        else:
            pixmap = SvgRenderer.render_svg_to_exact_pixmap(
                icon_path,
                icon_width=icon_size,
                icon_height=icon_size,
                replace_colors=True,
                device_pixel_ratio=dpr,
            )

        # 8. 存入双层缓存
        if pixmap and not pixmap.isNull():
            with self._cache_lock:
                self._icon_cache[cache_key] = pixmap
                self._icon_cache.move_to_end(cache_key)
                self._trim_cache()
            QPixmapCache.insert(qp_cache_key, pixmap)
            return pixmap

        return QPixmap()

    def get_icon_path(self, file_info: dict) -> str:
        """获取文件对应的 SVG 图标路径（委托给 file_icon_helper）。"""
        return get_file_icon_path(file_info)

    @staticmethod
    def _norm_thumb_path(file_path: str) -> str:
        """统一缩略图缓存路径键（兼容混合斜杠、冗余分隔符与 Windows 大小写）。"""
        if not file_path:
            return ""
        return os.path.normcase(os.path.normpath(file_path))

    def clear_cache(self, file_path: str = None) -> None:
        """清除缓存。

        Args:
            file_path: 如果为 ``None``，清除全部缓存（L1 + L2 + 系统图标
                       + 系统图标主题化占位符）；如果提供，仅失效该文件
                       路径关联的缩略图/回退图标缓存条目（含路径键的
                       L1 + L2）。
        """
        with self._cache_lock:
            if file_path is None:
                self._icon_cache.clear()
                self._thumb_quality.clear()
                badge_cache = getattr(self, "_type_badge_cache", None)
                if badge_cache is not None:
                    badge_cache.clear()
                with self._system_icon_cache_lock:
                    self._system_icon_cache.clear()
                with self._system_icon_placeholder_lock:
                    self._system_icon_placeholder_cache.clear()
                QPixmapCache.clear()
            else:
                # 按 normcase(normpath) 路径精确失效缩略图键（thumb）与无缩略图
                # 回退图标键（thumb_icon）的 L1 + 对应 L2 条目。
                norm_path = self._norm_thumb_path(file_path)
                stale_keys = [
                    key
                    for key in self._icon_cache
                    if isinstance(key, tuple)
                    and len(key) >= 2
                    and key[0] in ("thumb", "thumb_icon")
                    and key[1] == norm_path
                ]
                for key in stale_keys:
                    self._icon_cache.pop(key, None)
                    self._thumb_quality.pop(key, None)
                    QPixmapCache.remove(f"spk_fim_thumb_{hash(key)}")
                stale_q_keys = [
                    key
                    for key in self._thumb_quality
                    if isinstance(key, tuple)
                    and len(key) >= 2
                    and key[0] == "thumb"
                    and key[1] == norm_path
                ]
                for key in stale_q_keys:
                    self._thumb_quality.pop(key, None)

    @classmethod
    def is_media_suffix(cls, suffix: str) -> bool:
        """判断扩展名是否属于图片或视频缩略图类型。"""
        normalized = str(suffix or "").lower()
        return normalized in cls._PHOTO_SUFFIXES or normalized in cls._VIDEO_SUFFIXES

    def is_thumbnail_loaded(
        self, file_info: dict, icon_size: int, dpr: float
    ) -> bool:
        """判断指定文件在当前尺寸/DPR 下是否已加载真实预览缩略图（非回退图标）。

        Args:
            file_info: 文件信息字典（含 ``path``、``suffix``、``is_dir``）。
            icon_size: 图标逻辑尺寸。
            dpr: 设备像素比。

        Returns:
            bool: 若当前已缓存并展示真实缩略图则返回 ``True``，否则返回 ``False``。
        """
        if file_info.get("is_dir", False):
            return False
        file_path = str(file_info.get("path", "") or "")
        suffix = str(file_info.get("suffix", "") or "").lower()
        if not file_path or not self.is_media_suffix(suffix):
            return False
        return self.get_thumbnail_quality(file_path, icon_size, dpr) > self.THUMB_QUALITY_NONE

    def get_type_icon_pixmap(
        self, file_info: dict, icon_size: int, dpr: float
    ) -> QPixmap:
        """获取文件对应的纯类型 SVG 图标（跳过缩略图，供预览图右下角角标使用）。

        图片/视频扩展名统一映射到现有的 ``图像 – 3.svg`` / ``视频 – 3.svg``
        （即使扩展名仅在 ``_PHOTO_SUFFIXES`` / ``_VIDEO_SUFFIXES`` 中登记，
        也不会误回退成未知文件底板）；其他类型复用 ``get_file_icon_path``。
        结果按 ``(icon_kind, icon_size, dpr, *主题签名)`` 缓存在轻量独立缓存中，
        不会挤占 256 条缩略图 L1 预算。

        Args:
            file_info: 文件信息字典。
            icon_size: 目标图标逻辑尺寸。
            dpr: 设备像素比。

        Returns:
            QPixmap: 渲染后的类型图标；失败时返回空 QPixmap。
        """
        is_dir = bool(file_info.get("is_dir", False))
        suffix = "dir" if is_dir else str(file_info.get("suffix", "") or "").lower()
        if is_dir:
            icon_kind = "dir"
            icon_query = file_info
        elif suffix in self._VIDEO_SUFFIXES:
            icon_kind = "video"
            icon_query = {"is_dir": False, "suffix": "mp4"}
        elif suffix in self._PHOTO_SUFFIXES:
            icon_kind = "photo"
            icon_query = {"is_dir": False, "suffix": "png"}
        else:
            icon_kind = suffix or "unknown"
            icon_query = file_info

        theme_sig = self._theme_signature()
        badge_key = (icon_kind, int(icon_size), round(float(dpr), 3)) + tuple(theme_sig)
        with self._cache_lock:
            badge_cache = getattr(self, "_type_badge_cache", None)
            if badge_cache is None:
                badge_cache = OrderedDict()
                self._type_badge_cache = badge_cache
            cached = badge_cache.get(badge_key)
            if cached is not None and not cached.isNull():
                badge_cache.move_to_end(badge_key)
                return cached

        icon_path = get_file_icon_path(icon_query)
        if not icon_path or not os.path.exists(icon_path):
            return QPixmap()
        pixmap = SvgRenderer.render_svg_to_exact_pixmap(
            icon_path,
            icon_width=int(icon_size),
            icon_height=int(icon_size),
            replace_colors=True,
            device_pixel_ratio=float(dpr),
        )
        if pixmap and not pixmap.isNull():
            with self._cache_lock:
                badge_cache[badge_key] = pixmap
                badge_cache.move_to_end(badge_key)
                while len(badge_cache) > 64:
                    badge_cache.popitem(last=False)
            return pixmap
        return QPixmap()

    def get_thumbnail_quality(
        self, file_path: str, icon_size: int, dpr: float
    ) -> int:
        """返回指定文件当前内存缓存中的缩略图质量等级（0=无 / 1=低清 / 2=高清）。"""
        if not file_path:
            return self.THUMB_QUALITY_NONE
        thumb_key = ("thumb", self._norm_thumb_path(file_path), icon_size, dpr)
        with self._cache_lock:
            if thumb_key not in self._icon_cache:
                return self.THUMB_QUALITY_NONE
            return int(self._thumb_quality.get(thumb_key, self.THUMB_QUALITY_HIGH))

    def has_high_quality_thumbnail(
        self, file_path: str, icon_size: int, dpr: float
    ) -> bool:
        """指定路径在当前尺寸/DPR 下是否已有高清内存缩略图。"""
        return (
            self.get_thumbnail_quality(file_path, icon_size, dpr)
            >= self.THUMB_QUALITY_HIGH
        )

    def store_thumbnail_pixmap(
        self,
        file_path: str,
        pixmap: QPixmap,
        icon_size: int,
        dpr: float,
        quality: int = THUMB_QUALITY_HIGH,
    ) -> bool:
        """写入分层缩略图（严格单调升级，禁止低清覆盖高清）。

        Args:
            file_path: 源文件路径。
            pixmap: 已在 UI 线程构造的非空 QPixmap。
            icon_size: 图标逻辑尺寸。
            dpr: 设备像素比。
            quality: 质量等级（``THUMB_QUALITY_LOW`` 或 ``THUMB_QUALITY_HIGH``）。

        Returns:
            bool: 实际写入并通知刷新返回 ``True``；无效或被更高质量拦截返回 ``False``。
        """
        if not file_path or pixmap is None or pixmap.isNull():
            return False
        norm_path = self._norm_thumb_path(file_path)
        target_quality = max(self.THUMB_QUALITY_LOW, int(quality))
        thumb_key = ("thumb", norm_path, icon_size, dpr)
        thumb_qp_key = f"spk_fim_thumb_{hash(thumb_key)}"
        with self._cache_lock:
            existing_quality = (
                int(self._thumb_quality.get(thumb_key, self.THUMB_QUALITY_NONE))
                if thumb_key in self._icon_cache
                else self.THUMB_QUALITY_NONE
            )
            if existing_quality >= target_quality and existing_quality != self.THUMB_QUALITY_NONE:
                self._icon_cache.move_to_end(thumb_key)
                return False
            self._icon_cache[thumb_key] = pixmap
            self._icon_cache.move_to_end(thumb_key)
            self._thumb_quality[thumb_key] = target_quality
            # 同步更新其他已有尺寸桶的同路径低清条目？不主动跨档覆盖，避免误缩放。
            self._trim_cache()
        QPixmapCache.insert(thumb_qp_key, pixmap)
        self.thumbnail_loaded.emit(file_path)
        return True

    def store_thumbnail_pixmap_any_tier(
        self,
        file_path: str,
        pixmap: QPixmap,
        icon_size: int,
        dpr: float,
        quality: int = THUMB_QUALITY_HIGH,
    ) -> bool:
        """写入缩略图并同时升级当前路径在任意尺寸档位的较低质量缓存。

        适用于文件选择器切换了缩放档位、或储存池（固定 48px）/ 悬浮池
        （固定 40px）与选择器（48px/96px）共用同一份系统缩略图的场景。
        """
        if not file_path or pixmap is None or pixmap.isNull():
            return False
        norm_path = self._norm_thumb_path(file_path)
        target_quality = max(self.THUMB_QUALITY_LOW, int(quality))
        updated = False
        thumb_key = ("thumb", norm_path, icon_size, dpr)
        thumb_qp_key = f"spk_fim_thumb_{hash(thumb_key)}"
        with self._cache_lock:
            existing_q = (
                int(self._thumb_quality.get(thumb_key, self.THUMB_QUALITY_NONE))
                if thumb_key in self._icon_cache
                else self.THUMB_QUALITY_NONE
            )
            if existing_q < target_quality:
                self._icon_cache[thumb_key] = pixmap
                self._icon_cache.move_to_end(thumb_key)
                self._thumb_quality[thumb_key] = target_quality
                QPixmapCache.insert(thumb_qp_key, pixmap)
                updated = True
            # 若储存池/悬浮池已缓存同路径但质量更低的条目，一并升级。
            for key in list(self._icon_cache.keys()):
                if (
                    key != thumb_key
                    and isinstance(key, tuple)
                    and len(key) == 4
                    and key[0] == "thumb"
                    and key[1] == norm_path
                ):
                    old_q = int(self._thumb_quality.get(key, self.THUMB_QUALITY_NONE))
                    if old_q < target_quality:
                        self._icon_cache[key] = pixmap
                        self._icon_cache.move_to_end(key)
                        self._thumb_quality[key] = target_quality
                        QPixmapCache.insert(f"spk_fim_thumb_{hash(key)}", pixmap)
                        updated = True
            self._trim_cache()
        if updated:
            self.thumbnail_loaded.emit(file_path)
        return updated

    def preload_icons(self, file_infos: list, icon_size: int, dpr: float) -> None:
        """预加载图标到缓存。

        遍历文件列表：
        - 系统图标（exe/lnk/url）：生成 SVG 占位符，分批（每 10 个）触发异步加载
        - 其他类型：直接调用 ``get_icon_pixmap`` 预热缓存

        Args:
            file_infos: 文件信息字典列表。
            icon_size: 图标尺寸。
            dpr: 设备像素比。
        """
        system_icon_batch: list[tuple[str, int, float]] = []

        for file_info in file_infos:
            suffix = str(file_info.get("suffix", "")).lower()
            is_dir = file_info.get("is_dir", False)

            if not is_dir and suffix in self._SYSTEM_ICON_SUFFIXES:
                file_path = file_info.get("path", "")
                with self._system_icon_cache_lock:
                    cached = self._system_icon_cache.get(file_path)
                if cached is not None and not cached.isNull():
                    continue

                # 生成 SVG 占位符（不触发单个异步）
                self._get_icon_pixmap_impl(
                    file_info, icon_size, dpr, _trigger_async=False,
                )
                system_icon_batch.append((file_path, icon_size, dpr))
            else:
                self._get_icon_pixmap_impl(
                    file_info, icon_size, dpr, _trigger_async=True,
                )

        # 分批提交异步加载请求（每批 10 个）
        for i in range(0, len(system_icon_batch), 10):
            batch = system_icon_batch[i:i + 10]
            for file_path, sz, dp in batch:
                self._request_async_system_icon(file_path, sz, dp)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _get_media_icon_pixmap(
        self,
        file_info: dict,
        file_path: str,
        icon_size: int,
        dpr: float,
    ) -> QPixmap:
        """图片/视频类型的图标获取（含路径的独立缓存键体系）。

        优先级：thumb 键 L1 → L2 → 磁盘缩略图 → 默认类型 SVG 图标。
        真实缩略图与默认图标分开缓存：真实缩略图与主题无关（thumb 键）；
        默认图标含主题色替换，键含主题签名（thumb_icon 键），明暗/强调色
        变化后自动重渲染。不同文件互不干扰；缩略图生成后经
        ``clear_cache(file_path)`` 按路径失效即可正确更新。

        Args:
            file_info: 文件信息字典。
            file_path: 文件路径。
            icon_size: 图标逻辑尺寸。
            dpr: 设备像素比。

        Returns:
            渲染完成的 QPixmap；失败时返回空 QPixmap。
        """
        if not file_path:
            return QPixmap()

        norm_path = self._norm_thumb_path(file_path)
        thumb_key = (
            "thumb",
            norm_path,
            icon_size,
            dpr,
        )
        thumb_qp_key = f"spk_fim_thumb_{hash(thumb_key)}"

        # 1. thumb 键 L1 / L2 查询（命中时跳过磁盘 stat 与解码）
        with self._cache_lock:
            thumb_cached = self._icon_cache.get(thumb_key)
            if thumb_cached is not None and not thumb_cached.isNull():
                self._icon_cache.move_to_end(thumb_key)
                return thumb_cached
        thumb_qp_cached = QPixmap()
        if QPixmapCache.find(thumb_qp_key, thumb_qp_cached) and not thumb_qp_cached.isNull():
            with self._cache_lock:
                self._icon_cache[thumb_key] = thumb_qp_cached
                self._icon_cache.move_to_end(thumb_key)
                self._trim_cache()
            return thumb_qp_cached

        # 2. 磁盘缩略图（get_existing_thumbnail_path 内部含短 TTL 存在性缓存）
        thumb_path = get_existing_thumbnail_path(file_path)
        if thumb_path and os.path.exists(thumb_path):
            pixmap = QPixmap(thumb_path)
            if pixmap and not pixmap.isNull():
                with self._cache_lock:
                    self._icon_cache[thumb_key] = pixmap
                    self._icon_cache.move_to_end(thumb_key)
                    self._thumb_quality[thumb_key] = self.THUMB_QUALITY_HIGH
                    self._trim_cache()
                QPixmapCache.insert(thumb_qp_key, pixmap)
                return pixmap

        # 2.5 跨档位/跨 DPR 复用内存缩略图：
        #     选择器（48/96）、储存池（48）、悬浮池（40）共享同一份系统
        #     缩略图内存缓存。仅当现有像素足以覆盖目标逻辑尺寸时保留原质量
        #     等级；若更小则仅以 LOW 缓存预览，不阻碍后续放大档位升级。
        best_cross_pix: Optional[QPixmap] = None
        best_cross_quality = self.THUMB_QUALITY_NONE
        best_cross_area = -1
        with self._cache_lock:
            for key, cached_pix in self._icon_cache.items():
                if (
                    key != thumb_key
                    and isinstance(key, tuple)
                    and len(key) == 4
                    and key[0] == "thumb"
                    and key[1] == norm_path
                    and cached_pix is not None
                    and not cached_pix.isNull()
                ):
                    q = int(self._thumb_quality.get(key, self.THUMB_QUALITY_HIGH))
                    area = int(cached_pix.width()) * int(cached_pix.height())
                    if (q > best_cross_quality) or (
                        q == best_cross_quality and area > best_cross_area
                    ):
                        best_cross_pix = cached_pix
                        best_cross_quality = q
                        best_cross_area = area
            if best_cross_pix is not None:
                req_px = max(1, int(round(float(icon_size) * float(dpr))))
                covers_target = max(best_cross_pix.width(), best_cross_pix.height()) >= req_px
                reuse_quality = (
                    best_cross_quality
                    if covers_target
                    else self.THUMB_QUALITY_LOW
                )
                self._icon_cache[thumb_key] = best_cross_pix
                self._icon_cache.move_to_end(thumb_key)
                self._thumb_quality[thumb_key] = reuse_quality
                self._trim_cache()
        if best_cross_pix is not None:
            QPixmapCache.insert(thumb_qp_key, best_cross_pix)
            return best_cross_pix

        # 3. 无缩略图：渲染默认类型 SVG 图标（含主题色替换）。
        #    与真实缩略图分开缓存：真实缩略图与主题无关，保持原 thumb 键
        #    （换肤后无需重读磁盘）；回退图标键含主题签名，明暗/强调色
        #    变化后自动重渲染（旧实现写入 thumb 键，换色后永久命中旧色）。
        fallback_key = (
            "thumb_icon",
            norm_path,
            icon_size,
            dpr,
        ) + tuple(self._theme_signature())
        fallback_qp_key = f"spk_fim_thumb_{hash(fallback_key)}"

        with self._cache_lock:
            fallback_cached = self._icon_cache.get(fallback_key)
            if fallback_cached is not None and not fallback_cached.isNull():
                self._icon_cache.move_to_end(fallback_key)
                return fallback_cached
        fallback_qp_cached = QPixmap()
        if (
            QPixmapCache.find(fallback_qp_key, fallback_qp_cached)
            and not fallback_qp_cached.isNull()
        ):
            with self._cache_lock:
                self._icon_cache[fallback_key] = fallback_qp_cached
                self._icon_cache.move_to_end(fallback_key)
                self._trim_cache()
            return fallback_qp_cached

        icon_path = get_file_icon_path(file_info)
        if not icon_path or not os.path.exists(icon_path):
            return QPixmap()
        pixmap = SvgRenderer.render_svg_to_exact_pixmap(
            icon_path,
            icon_width=icon_size,
            icon_height=icon_size,
            replace_colors=True,
            device_pixel_ratio=dpr,
        )
        if pixmap and not pixmap.isNull():
            with self._cache_lock:
                self._icon_cache[fallback_key] = pixmap
                self._icon_cache.move_to_end(fallback_key)
                self._trim_cache()
            QPixmapCache.insert(fallback_qp_key, pixmap)
        return pixmap

    def _theme_signature(self) -> tuple:
        """当前主题配色签名（5 色），供依赖主题的缓存键使用。

        与 ``_get_theme_colors()`` 同源：强调色/明暗变化都会改变签名，
        使主题化缓存条目自动失效而非永久命中旧色。
        """
        return self._get_theme_colors()

    def _get_system_icon_pixmap(
        self,
        file_info: dict,
        file_path: str,
        icon_size: int,
        dpr: float,
        _trigger_async: bool,
    ) -> QPixmap:
        """exe / lnk / url 图标：真实系统图标优先，未就绪时主题化占位符。

        优先级：
        1. ``_system_icon_cache``（异步加载完成的真实 Windows 图标，
           与主题无关，按路径缓存）；
        2. ``_system_icon_placeholder_cache``（SVG 占位符按
           ``(路径, 主题签名)`` 缓存，配色变化后自动按新签名重渲染）；
        3. 渲染占位符并按需触发异步加载。

        不走通用 L1/L2：占位符与真实图标的替换必须即时生效，不能被
        后缀共享的通用键命中遮蔽。

        Args:
            file_info: 文件信息字典。
            file_path: 文件路径。
            icon_size: 图标逻辑尺寸。
            dpr: 设备像素比。
            _trigger_async: 是否触发异步加载（预加载时设为 False）。

        Returns:
            渲染完成的 QPixmap；失败时返回空 QPixmap。
        """
        # 1. 真实系统图标（与主题无关，长期有效）
        if file_path:
            with self._system_icon_cache_lock:
                real_cached = self._system_icon_cache.get(file_path)
                if real_cached is not None and not real_cached.isNull():
                    self._system_icon_cache.move_to_end(file_path)
                    return real_cached

        # 2. 主题化占位符（键含尺寸与主题签名：放大切换档位或换色后重渲染）
        theme_sig = self._theme_signature()
        placeholder_key = (file_path, icon_size) + tuple(theme_sig)
        with self._system_icon_placeholder_lock:
            placeholder = self._system_icon_placeholder_cache.get(placeholder_key)
            if placeholder is not None and not placeholder.isNull():
                self._system_icon_placeholder_cache.move_to_end(placeholder_key)
                return placeholder

        # 3. 渲染占位符 + 触发异步加载
        icon_path = get_file_icon_path(file_info)
        if not icon_path or not os.path.exists(icon_path):
            return QPixmap()
        pixmap = SvgRenderer.render_svg_to_exact_pixmap(
            icon_path,
            icon_width=icon_size,
            icon_height=icon_size,
            replace_colors=True,
            device_pixel_ratio=dpr,
        )
        if not pixmap or pixmap.isNull():
            return QPixmap()
        with self._system_icon_placeholder_lock:
            self._system_icon_placeholder_cache[placeholder_key] = pixmap
            self._system_icon_placeholder_cache.move_to_end(placeholder_key)
            self._trim_system_icon_placeholder_cache()
        if _trigger_async and file_path:
            self._request_async_system_icon(file_path, icon_size, dpr)
        return pixmap

    def _get_theme_colors(self) -> tuple:
        """从新版主题令牌读取 5 个主题色（替代旧版 SettingsManager V1 配色）。

        语义映射（对齐旧版 5 色用途）：
          base_color      → tm.surface（背景基色）
          auxiliary_color → tm.fill   （次要表面）
          normal_color    → tm.mid    （次级内容色）
          accent_color    → tm.accent （强调色）
          secondary_color → tm.text   （主文本色）
        """
        return (
            tm.surface.name(),
            tm.fill.name(),
            tm.mid.name(),
            tm.accent.name(),
            tm.text.name(),
        )

    # ------------------------------------------------------------------
    # System icon async loading
    # ------------------------------------------------------------------

    def _request_async_system_icon(
        self, file_path: str, icon_size: int, dpr: float
    ) -> None:
        """触发系统图标异步加载（用于 exe/lnk/url）。

        通过 ``AsyncIconLoader`` 在后台线程中提取 Windows 系统图标，
        加载完成后存入 ``_system_icon_cache`` 并发射 ``system_icon_loaded`` 信号。

        Args:
            file_path: 文件路径。
            icon_size: 图标尺寸。
            dpr: 设备像素比（当前仅用于信号载荷，加载器以 icon_size 为准）。
        """
        loader = AsyncIconLoader.instance()
        # 至少按 128px 提取系统高分图标，避免卡片放大到 2.0× 时图标模糊
        extract_size = max(int(icon_size), 128)
        loader.load_icon(file_path, self._on_system_icon_loaded, icon_size=extract_size)

    def _on_system_icon_loaded(self, file_path: str, pixmap) -> None:
        """系统图标异步加载完成回调。

        真实 Windows 图标存入 ``_system_icon_cache``（按路径，与主题无关）；
        ``_get_system_icon_pixmap`` 取值时真实图标优先于主题化占位符，
        因此下次重绘即生效，无需失效其它缓存。

        Args:
            file_path: 文件路径。
            pixmap: 加载完成的 QPixmap（失败时可能为 None）。
        """
        if pixmap is None or pixmap.isNull():
            return

        with self._system_icon_cache_lock:
            self._system_icon_cache[file_path] = pixmap
            self._system_icon_cache.move_to_end(file_path)
            self._trim_system_icon_cache()

        # P7.3 同 key 去重：真实图标就位后，该路径的主题化占位符不再需要。
        with self._system_icon_placeholder_lock:
            stale = [
                key
                for key in self._system_icon_placeholder_cache
                if isinstance(key, tuple) and key and key[0] == file_path
            ]
            for key in stale:
                self._system_icon_placeholder_cache.pop(key, None)

        self.system_icon_loaded.emit(file_path)

    def _trim_cache(self) -> None:
        """裁剪 L1 缓存至最大条目数（LRU 淘汰），并收敛家族总预算。"""
        while len(self._icon_cache) > self._ICON_CACHE_MAX_ENTRIES:
            evicted_key, _ = self._icon_cache.popitem(last=False)
            self._thumb_quality.pop(evicted_key, None)
        self._trim_cache_family()

    def _trim_cache_family(self) -> None:
        """把三套图标缓存收敛到家族总预算内（P7.3，同 key 去重）。

        淘汰顺序：L1（``_icon_cache``，含缩略图/通用图标，最易重建）→
        占位符（可由真实图标替换）→ 真实系统图标（最贵，最后动）。
        锁序恒为 ``_cache_lock`` → 占位符锁 → 系统图标锁，不存在反向
        获取路径，不会死锁。
        """
        budget = max(1, self._ICON_CACHE_FAMILY_BUDGET)
        extra = (
            len(self._icon_cache)
            + len(self._system_icon_cache)
            + len(self._system_icon_placeholder_cache)
        ) - budget
        if extra <= 0:
            return
        while extra > 0 and self._icon_cache:
            evicted_key, _ = self._icon_cache.popitem(last=False)
            self._thumb_quality.pop(evicted_key, None)
            extra -= 1
        if extra <= 0:
            return
        with self._system_icon_placeholder_lock:
            while extra > 0 and self._system_icon_placeholder_cache:
                self._system_icon_placeholder_cache.popitem(last=False)
                extra -= 1
        if extra <= 0:
            return
        with self._system_icon_cache_lock:
            while extra > 0 and self._system_icon_cache:
                self._system_icon_cache.popitem(last=False)
                extra -= 1

    def _trim_system_icon_cache(self) -> None:
        """裁剪系统图标缓存，防止按路径无限增长。"""
        while len(self._system_icon_cache) > self._SYSTEM_ICON_CACHE_MAX_ENTRIES:
            self._system_icon_cache.popitem(last=False)

    def _trim_system_icon_placeholder_cache(self) -> None:
        """裁剪系统图标占位符缓存，防止按 (路径, 主题签名) 无限增长。"""
        while (
            len(self._system_icon_placeholder_cache)
            > self._SYSTEM_ICON_PLACEHOLDER_CACHE_MAX_ENTRIES
        ):
            self._system_icon_placeholder_cache.popitem(last=False)
        self._trim_cache_family()

    def _build_unknown_icon_pixmap(
        self,
        icon_path: str,
        text: str,
        icon_size: int,
        dpr: float = 1.0,
    ) -> QPixmap:
        """构建未知类型文件/压缩包的图标（SVG 底板 + 中央粗体文字叠加）。

        此方法从 ``FileBlockCard._build_unknown_icon_pixmap_static()`` 提取。
        # NOTE: extracted from FileBlockCard

        产品仅保留多彩 v3 图标（浅色底板），叠加文字统一使用黑色；
        历史上按图标样式（扁平/质感/统一/多彩）切换文字颜色的分支已移除。

        Args:
            icon_path: SVG 底板文件路径。
            text: 要叠加的文本（例如 "MP4"、".zip"）。
            icon_size: 逻辑尺寸。
            dpr: 设备像素比。

        Returns:
            合成完成的 QPixmap。
        """
        # NOTE: extracted from FileBlockCard._build_unknown_icon_pixmap_static()
        physical_canvas_size = max(1, int(round(icon_size * dpr)))
        base_pixmap = SvgRenderer.render_svg_to_exact_pixmap(
            icon_path,
            icon_width=icon_size,
            icon_height=icon_size,
            replace_colors=True,
            device_pixel_ratio=dpr,
        )

        final_pixmap = QPixmap(physical_canvas_size, physical_canvas_size)
        final_pixmap.fill(Qt.transparent)

        painter = QPainter(final_pixmap)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(
            QRectF(0.0, 0.0, float(physical_canvas_size), float(physical_canvas_size)),
            base_pixmap,
            QRectF(0.0, 0.0, float(base_pixmap.width()), float(base_pixmap.height())),
        )

        if text:
            font = QFont()
            font.setBold(True)
            base_font_pixel_size = max(1, int(physical_canvas_size * 0.234))
            min_font_pixel_size = max(1, int(physical_canvas_size * 0.15))
            font.setPixelSize(base_font_pixel_size)

            font_metrics = QFontMetrics(font)
            text_width = font_metrics.horizontalAdvance(text)
            text_height = font_metrics.height()

            while (
                (text_width > physical_canvas_size * 0.8 or text_height > physical_canvas_size * 0.8)
                and base_font_pixel_size > min_font_pixel_size
            ):
                base_font_pixel_size -= 1
                font.setPixelSize(base_font_pixel_size)
                font_metrics = QFontMetrics(font)
                text_width = font_metrics.horizontalAdvance(text)
                text_height = font_metrics.height()

            painter.setPen(QColor(0, 0, 0))
            painter.setFont(font)
            painter.drawText(
                QRectF(0.0, 0.0, float(physical_canvas_size), float(physical_canvas_size)),
                Qt.AlignCenter,
                text,
            )

        painter.end()
        final_pixmap.setDevicePixelRatio(dpr)
        return final_pixmap


__all__ = [
    "FileIconManager",
]
