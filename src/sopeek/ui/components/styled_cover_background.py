"""Styled cover-art blurred background for audio preview mode.

Sopeek - 多功能文件预览与管理工具
Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.
"""

from __future__ import annotations

import math
import time
from typing import Optional

from PySide6.QtCore import QEvent, QRect, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QImage,
    QLinearGradient,
    QPaintEvent,
    QPainter,
    QPixmap,
    QResizeEvent,
)
from PySide6.QtWidgets import QWidget

from components.custom_background import blur_pixmap, compute_cover_geometry
from sopeek.core.managers.heartbeat_manager import HeartbeatManager
from theme import tm

#: 遮罩整体不透明度（0~1）。取主色后叠加半透明层，保留封面色彩氛围
#: 的同时让上层音乐信息文字保持可读。
_OVERLAY_ALPHA = 0.58

#: 模糊强度（沿用旧 ``blur_pixmap`` 的半径单位）：短边比例 + 上下限。
#: 该值不直接作为高斯半径使用，而是经 ``_SIGMA_PER_UNIT`` 换算为等效
#: 高斯 sigma，保持与旧实现相同的视觉模糊强度。
_BLUR_RATIO = 0.40
_BLUR_MIN = 96.0
_BLUR_MAX = 384.0

#: 旧 ``blur_pixmap`` 的下采样块宽 W=(12+r)/12，等效高斯 sigma≈W/√12，
#: 因此 sigma/强度 ≈ 1/(12√12)。用它把历史半径换算成真实 sigma。
_SIGMA_PER_UNIT = 1.0 / (12.0 * math.sqrt(12.0))

#: 高斯模糊的工作分辨率上限（长边逻辑像素）。先在中等分辨率做真实
#: 高斯模糊再平滑放大，既避免低分辨率放大的块状伪影，也避免全尺寸
#: 模糊的高昂 CPU 开销。
_WORK_MAX = 512

#: 主色向主题背景色混合的比例：深色主题混黑、浅色主题混白，保证文字对比度。
_DARK_MIX = 0.35
_LIGHT_MIX = 0.34


def _mix(a: QColor, b: QColor, t: float) -> QColor:
    """在 RGB 空间线性插值两个颜色（保留 a 的 alpha）。

    Args:
        a: 起始颜色。
        b: 目标颜色。
        t: 插值比例，0 = 全 a，1 = 全 b。

    Returns:
        QColor: 插值结果。
    """
    inv = 1.0 - t
    return QColor(
        round(a.red() * inv + b.red() * t),
        round(a.green() * inv + b.green() * t),
        round(a.blue() * inv + b.blue() * t),
        a.alpha(),
    )


def _gaussian_blur_pixmap(
    source: QPixmap,
    width: int,
    height: int,
    sigma: float,
) -> Optional[QPixmap]:
    """用 Pillow 在指定工作分辨率执行真实高斯模糊。

    与 ``custom_background.blur_pixmap`` 的「极小缩略图放大」近似不同，
    这里使用 ``ImageFilter.GaussianBlur``，放大回目标尺寸后不会出现
    块状像素边界。

    Args:
        source: 原始封面 pixmap。
        width: 工作图宽度（像素）。
        height: 工作图高度（像素）。
        sigma: 高斯 sigma（工作图坐标系）。

    Returns:
        Optional[QPixmap]: 模糊后的 pixmap；Pillow 缺失或转换失败时返回
        ``None``，由调用方回退到 ``blur_pixmap``。
    """
    try:
        from PIL import Image, ImageFilter
    except Exception:
        return None
    try:
        image = source.toImage().scaled(
            max(1, width),
            max(1, height),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if image.isNull():
            return None
        image = image.convertToFormat(QImage.Format.Format_RGBA8888)
        image_w, image_h = image.width(), image.height()
        if image_w <= 0 or image_h <= 0:
            return None
        stride = image.bytesPerLine()
        raw = bytes(image.constBits())
        pil_image = Image.frombytes(
            "RGBA", (image_w, image_h), raw, "raw", "RGBA", stride, 1
        )
        pil_image = pil_image.filter(ImageFilter.GaussianBlur(radius=max(0.0, sigma)))
        packed = pil_image.tobytes()
        result = QImage(
            packed,
            image_w,
            image_h,
            image_w * 4,
            QImage.Format.Format_RGBA8888,
        )
        if result.isNull():
            return None
        # QImage 直接引用 packed 缓冲；copy() 断开对 Python bytes 的依赖。
        return QPixmap.fromImage(result.copy())
    except Exception:
        return None


class StyledCoverBackground(QWidget):
    """音频封面高斯模糊背景层。

    绘制顺序：

    1. 封面图按 cover 等比铺满控件（不拉伸、居中裁切）；
    2. 对缩放后的封面做高斯模糊（烘焙进缓存，绘制期零成本）；
    3. 叠加一层取自主色调/主色系的半透明渐变遮罩，保证音乐信息可读。

    无封面时退化为静态主题色渐变（``tm.accent`` 与 ``tm.surface`` 混合），
    不启动任何动画，也不创建 GPU 资源。

    该控件为纯 CPU 绘制，可安全参与全屏宿主（``PreviewFullscreenHost``）
    的顶层窗口迁移；主题切换时仅重绘遮罩，不重新解码封面。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """初始化封面背景层。

        Args:
            parent: 父控件（音频渲染表面）。
        """
        super().__init__(parent)

        self._cover_source: Optional[QPixmap] = None
        self._palette: list[QColor] = []

        # 模糊缓存：尺寸 / DPR / 模糊半径任一变化即重建。
        self._cached_pixmap: Optional[QPixmap] = None
        self._cached_rect: QRect = QRect()
        self._cache_key: tuple[int, int, int, int] | None = None
        # 工作分辨率（≤512px）模糊图缓存：窗口缩放时直接复用，避免每帧重跑 Pillow 高斯模糊
        self._blurred_work_pixmap: Optional[QPixmap] = None
        self._blurred_work_key: tuple[int, int, int, float] | None = None

        # 切歌平滑交叉淡入淡出状态（仅过渡期 480ms 内启用心跳，静止 0 开销）
        self._prev_pixmap: Optional[QPixmap] = None
        self._prev_rect: QRect = QRect()
        self._prev_palette: list[QColor] = []
        self._transition_start: float = 0.0
        self._transition_duration: float = 0.48
        self._transition_progress: float = 1.0
        self._animating: bool = False

        # 背景层只做视觉呈现，不拦截音频表面上的鼠标事件。
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        # 始终铺满绘制，允许 Qt 跳过底层重绘。
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)

        tm.theme_changed.connect(self._on_theme_changed)
        tm.colors_updated.connect(self._on_theme_changed)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def has_cover(self) -> bool:
        """当前是否持有有效封面图。

        Returns:
            bool: 封面 pixmap 存在且非 null 时返回 True。
        """
        return self._cover_source is not None and not self._cover_source.isNull()

    def set_cover_pixmap(self, pixmap: Optional[QPixmap]) -> None:
        """设置封面图（无封面时自动回退主题色渐变）。

        Args:
            pixmap: 封面图像；``None`` 或无效 pixmap 等价于清空封面。
        """
        if pixmap is None or pixmap.isNull():
            self._cover_source = None
        else:
            self._cover_source = QPixmap(pixmap)
        self._invalidate_cache()
        self.update()

    def set_palette(self, colors: list[QColor]) -> None:
        """设置遮罩取色用的主色调列表。

        Args:
            colors: 从封面提取的主色（按出现频率排序）；空列表回退主题强调色。
        """
        valid = [
            QColor(color)
            for color in colors
            if isinstance(color, QColor) and color.isValid()
        ]
        if [c.rgba() for c in valid] == [c.rgba() for c in self._palette]:
            return
        self._palette = valid
        self.update()

    def set_track_visuals(
        self,
        pixmap: Optional[QPixmap],
        colors: list[QColor],
        *,
        animate: bool = True,
    ) -> None:
        """原子更新封面模糊背景与主色遮罩，可选启用平滑交叉过渡。"""
        can_animate = (
            animate
            and self.isVisible()
            and self.width() > 0
            and self.height() > 0
            and (self._cached_pixmap is not None or bool(self._palette))
        )
        if can_animate:
            self._prev_pixmap = (
                QPixmap(self._cached_pixmap)
                if self._cached_pixmap is not None and not self._cached_pixmap.isNull()
                else None
            )
            self._prev_rect = QRect(self._cached_rect)
            self._prev_palette = [QColor(c) for c in self._palette]
        else:
            self._stop_transition()

        valid = [
            QColor(color)
            for color in colors
            if isinstance(color, QColor) and color.isValid()
        ]
        self._palette = valid
        if pixmap is None or pixmap.isNull():
            self._cover_source = None
        else:
            self._cover_source = QPixmap(pixmap)
        self._invalidate_cache()

        if can_animate:
            self._start_transition()
        else:
            self.update()

    def clear(self) -> None:
        """清空封面与遮罩取色，回到主题色静态渐变。"""
        self._stop_transition()
        self._cover_source = None
        self._palette = []
        self._invalidate_cache()
        self.update()

    def _tick_id(self) -> str:
        return f"styled_cover_bg_transition_{id(self)}"

    def _start_transition(self) -> None:
        self._transition_start = time.monotonic()
        self._transition_progress = 0.0
        self._animating = True
        try:
            HeartbeatManager().register_tick_callback(
                self._tick_id(),
                self._on_transition_tick,
                priority=3,
                every_n_ticks=1,
                owner=self,
                use_fast_tick=True,
            )
        except ValueError:
            pass
        self.update()

    def _stop_transition(self) -> None:
        if self._animating:
            self._animating = False
            try:
                HeartbeatManager().unregister_tick_callback(self._tick_id())
            except Exception:  # noqa: BLE001
                pass
        self._prev_pixmap = None
        self._prev_rect = QRect()
        self._prev_palette = []
        self._transition_progress = 1.0

    def _on_transition_tick(self) -> None:
        if not self._animating:
            return
        p = (time.monotonic() - self._transition_start) / max(0.05, self._transition_duration)
        if p >= 1.0:
            self._stop_transition()
            self.update()
            return
        self._transition_progress = p
        self.update()

    # ------------------------------------------------------------------
    # 主题信号
    # ------------------------------------------------------------------

    def _on_theme_changed(self, *_args) -> None:
        """主题/配色变化：遮罩与兜底渐变在绘制期动态读取，仅触发重绘。

        Args:
            *_args: 信号附带参数（未使用）。
        """
        self.update()

    # ------------------------------------------------------------------
    # 缓存
    # ------------------------------------------------------------------

    def _invalidate_cache(self) -> None:
        """清空模糊缓存（封面 / 尺寸 / DPR 变化时调用）。"""
        self._cached_pixmap = None
        self._cached_rect = QRect()
        self._cache_key = None

    def _blur_strength(self) -> float:
        """按控件短边换算模糊强度（旧 ``blur_pixmap`` 半径单位）。

        Returns:
            float: 钳制在 ``_BLUR_MIN``~``_BLUR_MAX`` 的模糊强度。
        """
        short_side = float(min(self.width(), self.height()))
        return max(_BLUR_MIN, min(_BLUR_MAX, short_side * _BLUR_RATIO))

    def _blur_sigma(self) -> float:
        """把模糊强度换算为等效真实高斯 sigma（逻辑像素）。

        旧实现用 ``W=(12+r)/12`` 的块状下采样近似模糊，其等效高斯
        ``sigma≈W/√12``；用同一映射可在换成真实高斯后保持视觉强度一致。

        Returns:
            float: 真实高斯 sigma，至少 1.0。
        """
        return max(1.0, (12.0 + self._blur_strength()) * _SIGMA_PER_UNIT)

    def _ensure_cache(self) -> None:
        """按当前尺寸/DPR 重建并缓存模糊封面（绘制期零额外计算）。"""
        if not self.has_cover():
            self._cached_pixmap = None
            self._cached_rect = QRect()
            self._cache_key = None
            return

        width = self.width()
        height = self.height()
        if width <= 0 or height <= 0:
            return

        dpr = max(1.0, float(self.devicePixelRatioF()))
        sigma = self._blur_sigma()
        key = (width, height, round(dpr, 3), round(sigma, 2))
        if key == self._cache_key and self._cached_pixmap is not None:
            return

        assert self._cover_source is not None  # has_cover() 已保证
        x, y, target_w, target_h = compute_cover_geometry(
            self._cover_source.width(),
            self._cover_source.height(),
            width,
            height,
        )
        target_w = max(1, target_w)
        target_h = max(1, target_h)

        # 真实高斯在中等工作分辨率上烘焙，再平滑放大到物理像素：
        # 避免旧实现「缩到几十分之一再放大」造成的块状伪影。
        # 按 (封面 cacheKey, 工作尺寸, sigma) 复用工作模糊图，窗口缩放不重复跑 Pillow 高斯。
        work_factor = min(1.0, _WORK_MAX / float(max(target_w, target_h)))
        work_w = max(1, int(round(target_w * work_factor)))
        work_h = max(1, int(round(target_h * work_factor)))
        work_sigma = round(sigma * work_factor, 2)
        work_key = (int(self._cover_source.cacheKey()), work_w, work_h, work_sigma)
        if work_key == self._blurred_work_key and self._blurred_work_pixmap is not None:
            blurred = self._blurred_work_pixmap
        else:
            blurred = _gaussian_blur_pixmap(
                self._cover_source,
                work_w,
                work_h,
                sigma * work_factor,
            )
            if blurred is not None and not blurred.isNull():
                self._blurred_work_pixmap = blurred
                self._blurred_work_key = work_key

        physical_w = max(1, int(round(target_w * dpr)))
        physical_h = max(1, int(round(target_h * dpr)))
        if blurred is None:
            # Pillow 不可用时的兜底：沿用旧的轻量近似（可能出现块状，
            # 但不影响功能；正常运行环境始终走真实高斯路径）。
            blurred = self._cover_source.scaled(
                physical_w,
                physical_h,
                Qt.AspectRatioMode.IgnoreAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            if blurred.isNull():
                self._cached_pixmap = None
                self._cache_key = None
                return
            blurred = blur_pixmap(blurred, self._blur_strength() * dpr)

        final = blurred.scaled(
            physical_w,
            physical_h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        if final.isNull():
            self._cached_pixmap = None
            self._cache_key = None
            return
        final.setDevicePixelRatio(dpr)

        self._cached_pixmap = final
        self._cached_rect = QRect(x, y, target_w, target_h)
        self._cache_key = key

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------

    def _overlay_colors(self, palette_override: Optional[list[QColor]] = None) -> list[QColor]:
        """生成遮罩渐变用的半透明颜色列表。

        颜色取自已提取的主色调/主色系（最多 3 个），并分别向主题背景色
        混合，避免浅色主题下文字与遮罩对比不足。

        Returns:
            list[QColor]: 1~3 个带 alpha 的遮罩颜色。
        """
        src = palette_override if palette_override is not None else self._palette
        palette = src or [QColor(tm.accent)]
        dark = tm.is_dark_theme()
        backdrop = QColor(0, 0, 0) if dark else QColor(255, 255, 255)
        mix_ratio = _DARK_MIX if dark else _LIGHT_MIX

        colors: list[QColor] = []
        for color in palette[:3]:
            tint = _mix(QColor(color), backdrop, mix_ratio)
            tint.setAlphaF(_OVERLAY_ALPHA)
            colors.append(tint)
        return colors

    def _paint_fallback(self, painter: QPainter) -> None:
        """无封面时绘制静态主题色渐变。

        Args:
            painter: 调用方的画笔。
        """
        width = max(1, self.width())
        height = max(1, self.height())
        surface = QColor(tm.surface)
        accent = QColor(tm.accent)
        gradient = QLinearGradient(0.0, 0.0, float(width), float(height))
        gradient.setColorAt(0.0, _mix(surface, accent, 0.52))
        gradient.setColorAt(0.55, _mix(surface, accent, 0.32))
        gradient.setColorAt(1.0, _mix(surface, accent, 0.18))
        painter.fillRect(self.rect(), QBrush(gradient))

    def _paint_overlay(
        self,
        painter: QPainter,
        palette_override: Optional[list[QColor]] = None,
    ) -> None:
        """在主色遮罩上按对角方向铺渐变。

        Args:
            painter: 调用方的画笔。
        """
        colors = self._overlay_colors(palette_override)
        if not colors:
            return
        if len(colors) == 1:
            painter.fillRect(self.rect(), colors[0])
            return
        gradient = QLinearGradient(
            0.0, 0.0, float(max(1, self.width())), float(max(1, self.height()))
        )
        step = 1.0 / (len(colors) - 1)
        for index, color in enumerate(colors):
            gradient.setColorAt(index * step, color)
        painter.fillRect(self.rect(), QBrush(gradient))

    def paintEvent(self, event: QPaintEvent | None = None) -> None:
        """绘制模糊封面 + 主色半透明遮罩；支持切歌平滑交叉淡入淡出。

        Args:
            event: Qt 绘制事件。
        """
        painter = QPainter(self)
        try:
            if self._animating and self._transition_progress < 1.0:
                # 先画旧封面/底色作为底层，再按缓动透明度叠画新封面
                if self._prev_pixmap is not None and not self._prev_pixmap.isNull():
                    painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
                    painter.drawPixmap(self._prev_rect.topLeft(), self._prev_pixmap)
                    self._paint_overlay(painter, self._prev_palette)
                else:
                    self._paint_fallback(painter)

                p = max(0.0, min(1.0, self._transition_progress))
                eased = p * p * (3.0 - 2.0 * p)
                painter.setOpacity(eased)

            if not self.has_cover():
                self._paint_fallback(painter)
                return
            self._ensure_cache()
            pixmap = self._cached_pixmap
            if pixmap is None or pixmap.isNull():
                self._paint_fallback(painter)
                return
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, False)
            painter.drawPixmap(self._cached_rect.topLeft(), pixmap)
            self._paint_overlay(painter)
        finally:
            painter.end()

    def hideEvent(self, event) -> None:
        self._stop_transition()
        super().hideEvent(event)

    def resizeEvent(self, event: QResizeEvent | None = None) -> None:
        """尺寸变化：使模糊缓存失效并重绘。

        Args:
            event: Qt 尺寸事件。
        """
        super().resizeEvent(event)
        self._invalidate_cache()
        self.update()

    def changeEvent(self, event: QEvent | None = None) -> None:
        """DPI 变化（跨屏拖动）时按新 DPR 重建模糊缓存。

        Args:
            event: Qt 变更事件。
        """
        dpr_change = getattr(QEvent.Type, "DevicePixelRatioChange", None)
        if dpr_change is not None and event is not None and event.type() == dpr_change:
            self._invalidate_cache()
            self.update()
        super().changeEvent(event)
