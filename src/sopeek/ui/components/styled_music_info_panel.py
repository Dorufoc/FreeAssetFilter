"""Styled music info panel for audio preview mode.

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
from dataclasses import dataclass

from PySide6.QtCore import QEvent, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QImage,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QSizePolicy, QWidget

from sopeek._paths import icons_dir
from sopeek.core.managers.heartbeat_manager import HeartbeatManager
from sopeek.core.preview.svg_renderer import SvgRenderer
from theme import tm


def _ease_out_cubic(t: float) -> float:
    t = max(0.0, min(1.0, float(t)))
    inv = 1.0 - t
    return 1.0 - inv * inv * inv


class _CriticallyDampedSpring:
    """临界阻尼弹簧（闭式解析解，ζ=1.0，零回弹过冲、C1 连续可随时打断）。

    用于驱动封面卡片坐标与文本区定位在歌名长短变化、有/无专辑名切换或
    连续快速切歌时的物理平滑滑行，杜绝任何突然跳位。
    """

    __slots__ = ("value", "velocity", "target", "omega")

    def __init__(self, initial: float = 0.0, response_s: float = 0.46) -> None:
        self.value = float(initial)
        self.velocity = 0.0
        self.target = float(initial)
        self.omega = (2.0 * math.pi) / max(0.08, float(response_s))

    def snap(self, value: float) -> None:
        """立即对齐到指定位置并清零速度（冷启动/首次布局使用）。"""
        v = float(value)
        self.value = v
        self.target = v
        self.velocity = 0.0

    def set_target(self, target: float) -> None:
        """更新目标值（保持当前位置与速度连续，无跳变）。"""
        self.target = float(target)

    def is_settled(self, pos_eps: float = 0.15, vel_eps: float = 0.8) -> bool:
        """弹簧是否已收敛到位。"""
        return (
            abs(self.value - self.target) <= pos_eps
            and abs(self.velocity) <= vel_eps
        )

    def step(self, dt: float) -> float:
        """按真实时间步长推进闭式解，返回新位置。"""
        dt = max(0.0, min(0.12, float(dt)))
        if dt <= 0.0:
            return self.value
        d = self.value - self.target
        if abs(d) <= 1e-4 and abs(self.velocity) <= 1e-3:
            self.value = self.target
            self.velocity = 0.0
            return self.value

        w = self.omega
        exp_term = math.exp(-w * dt)
        c1 = d
        c2 = self.velocity + w * d
        self.value = self.target + (c1 + c2 * dt) * exp_term
        self.velocity = (c2 - w * (c1 + c2 * dt)) * exp_term

        if self.is_settled():
            self.value = self.target
            self.velocity = 0.0
        return self.value


def _wrap_elided_lines(
    text: str,
    metrics: QFontMetrics,
    max_width: int,
    max_lines: int = 2,
) -> list[str]:
    """将文本智能折行至最多 ``max_lines`` 行，末行超宽时右侧省略。

    同时兼容英文单词边界与中日韩无空格字符。
    """
    text = (text or "").strip()
    if not text:
        return []
    if max_width <= 8 or max_lines <= 1:
        return [metrics.elidedText(text, Qt.TextElideMode.ElideRight, max(8, max_width))]
    if metrics.horizontalAdvance(text) <= max_width:
        return [text]

    lines: list[str] = []
    remaining = text
    for line_idx in range(max_lines):
        is_last = line_idx == max_lines - 1
        if is_last:
            lines.append(metrics.elidedText(remaining, Qt.TextElideMode.ElideRight, max_width))
            break
        if metrics.horizontalAdvance(remaining) <= max_width:
            lines.append(remaining)
            break

        lo, hi = 1, len(remaining)
        best = 1
        while lo <= hi:
            mid = (lo + hi) // 2
            if metrics.horizontalAdvance(remaining[:mid]) <= max_width:
                best = mid
                lo = mid + 1
            else:
                hi = mid - 1

        cut = best
        if cut < len(remaining) and not remaining[cut].isspace():
            space_pos = remaining.rfind(" ", 0, cut)
            if space_pos >= max(1, int(cut * 0.52)):
                cut = space_pos

        lines.append(remaining[:cut].rstrip())
        remaining = remaining[cut:].lstrip()
        if not remaining:
            break

    return lines


def _bake_rounded_cover(
    source: QPixmap,
    cover_px: int,
    dpr: float,
    radius_logical: float,
    is_dark: bool,
) -> QPixmap:
    """将封面图裁切缩放为正方形圆角卡片并叠加 1px 细腻玻璃内描边。"""
    phys = max(1, int(round(cover_px * dpr)))
    radius_phys = max(2.0, radius_logical * dpr)

    if source.width() == phys and source.height() == phys:
        scaled = QPixmap(source)
    else:
        scaled = source.scaled(
            phys,
            phys,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
    # canvas 为物理像素画布（dpr=1.0）；必须抹平源图自身 DPR 并显式指定
    # target/source 物理矩形，否则带 dpr>1 的源图（如 SVG 占位图）会被 Qt
    # 按 1/dpr 缩绘在左上角而无法完整覆盖封面区域。
    scaled.setDevicePixelRatio(1.0)
    sx = max(0, (scaled.width() - phys) // 2)
    sy = max(0, (scaled.height() - phys) // 2)

    canvas = QImage(phys, phys, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(QRectF(0.0, 0.0, float(phys), float(phys)), radius_phys, radius_phys)
        painter.setClipPath(clip_path)
        painter.drawPixmap(
            QRectF(0.0, 0.0, float(phys), float(phys)),
            scaled,
            QRectF(float(sx), float(sy), float(phys), float(phys)),
        )

        painter.setClipping(False)
        inset = max(0.5, 0.5 * dpr)
        border_rect = QRectF(inset, inset, phys - 2.0 * inset, phys - 2.0 * inset)
        border_r = max(1.0, radius_phys - inset)
        stroke = QColor(255, 255, 255, 52) if is_dark else QColor(255, 255, 255, 136)
        pen = QPen(stroke, max(1.0, dpr))
        painter.setPen(pen)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(border_rect, border_r, border_r)
    finally:
        painter.end()

    pm = QPixmap.fromImage(canvas)
    pm.setDevicePixelRatio(dpr)
    return pm


def _bake_cover_shadow(
    cover_px: int,
    pad_px: int,
    dpr: float,
    radius_logical: float,
    is_dark: bool,
) -> QPixmap:
    """预烘焙封面卡片的柔和双层环境投影（缓存复用，每帧绘制零计算）。"""
    total_logical = cover_px + 2 * pad_px
    total_phys = max(4, int(round(total_logical * dpr)))
    pad_phys = int(round(pad_px * dpr))
    cover_phys = max(2, int(round(cover_px * dpr)))
    radius_phys = max(2.0, radius_logical * dpr)

    try:
        from PIL import Image, ImageDraw, ImageFilter

        img = Image.new("RGBA", (total_phys, total_phys), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)

        ambient_alpha = 78 if is_dark else 58
        dy1 = max(2, int(round(cover_phys * 0.035)))
        r_box1 = [
            pad_phys,
            pad_phys + dy1,
            pad_phys + cover_phys,
            pad_phys + cover_phys + dy1,
        ]
        draw.rounded_rectangle(r_box1, radius=radius_phys, fill=(0, 0, 0, ambient_alpha))
        # 控制 sigma1 ≈ 0.23 * pad_phys，使 3σ（约 0.69 * pad_phys）与偏移 dy1 之和
        # 仍小于 pad_phys（底部余量约 0.78 * pad_phys），四边柔羽化至 0 且绝不裁切。
        sigma1 = max(3.0, pad_phys * 0.23)
        layer1 = img.filter(ImageFilter.GaussianBlur(radius=sigma1))

        img2 = Image.new("RGBA", (total_phys, total_phys), (0, 0, 0, 0))
        draw2 = ImageDraw.Draw(img2)
        contact_alpha = 52 if is_dark else 38
        dy2 = max(1, int(round(cover_phys * 0.012)))
        r_box2 = [
            pad_phys + max(1, int(round(dpr))),
            pad_phys + dy2,
            pad_phys + cover_phys - max(1, int(round(dpr))),
            pad_phys + cover_phys + dy2,
        ]
        draw2.rounded_rectangle(r_box2, radius=radius_phys, fill=(0, 0, 0, contact_alpha))
        sigma2 = max(1.5, pad_phys * 0.11)
        layer2 = img2.filter(ImageFilter.GaussianBlur(radius=sigma2))

        merged = Image.alpha_composite(layer1, layer2)
        raw = merged.tobytes("raw", "RGBA")
        qimg = QImage(raw, total_phys, total_phys, total_phys * 4, QImage.Format.Format_RGBA8888)
        pm = QPixmap.fromImage(qimg.copy())
        pm.setDevicePixelRatio(dpr)
        return pm
    except Exception:
        pass

    canvas = QImage(total_phys, total_phys, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(Qt.GlobalColor.transparent)
    painter = QPainter(canvas)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setPen(Qt.PenStyle.NoPen)
        base_alpha = 14 if is_dark else 10
        for step in range(5, 0, -1):
            spread = step * (pad_phys * 0.10)
            dy = step * (pad_phys * 0.04)
            alpha = int(base_alpha * (6 - step) / 5)
            painter.setBrush(QColor(0, 0, 0, alpha))
            rect = QRectF(
                pad_phys - spread * 0.35,
                pad_phys + dy,
                cover_phys + spread * 0.70,
                cover_phys + spread * 0.45,
            )
            painter.drawRoundedRect(rect, radius_phys + spread * 0.3, radius_phys + spread * 0.3)
    finally:
        painter.end()

    pm = QPixmap.fromImage(canvas)
    pm.setDevicePixelRatio(dpr)
    return pm


@dataclass
class _TrackSnapshot:
    """切歌动画期间缓存的旧曲目渲染快照（含旧文本定位，淡出时不漂移变形）。"""

    title_lines: list[str]
    artist_text: str
    album_text: str
    cover_pixmap: QPixmap | None
    text_rect: QRectF


class StyledMusicInfoPanel(QWidget):
    """Apple Music 风格音频信息展示面板（圆角投影封面 + 三级排版 + 弹簧联动定位）。

    设计要点：
    - **纯 ``QPainter`` 高性能绘制**：预烘焙封面圆角卡片与双层柔和环境投影，
      无 ``QGraphicsEffect`` 重绘卡顿，动画期间每帧开销 < 2ms。
    - **外框固定 + 内部临界阻尼弹簧定位**：面板外框仅跟随父音频区域缩放，
      切歌时父布局零重排；内部封面 ``(cover_x, cover_y)`` 与文本区
      ``(text_x, text_w)`` 由临界阻尼弹簧（``ζ=1.0``，零过冲、C¹ 连续可打断）
      平滑滑行，歌名从 2 字切到 20 字或极速连切多首时，封面与文字丝滑协同移位，
      绝不出现突然跳变。
    - **两段式纯净切歌动效**：旧文字在前 38% 时长内沿旧位置轻退淡出，封面同步
      平滑滑行并无虚影交叉淡入，新文字在后 56% 时长内紧随封面新右侧位置轻盈上浮
      落位。过渡与弹簧全部收敛后自动注销心跳，静止时零 CPU 消耗。
    - **主题自适应可读性**：自动随深/浅主题切换高对比文本色与细腻底衬柔影。
    """

    # ── 基准尺寸与响应式比例 ──
    COVER_SIZE: int = 132
    _AREA_RATIO: float = 0.066
    _COVER_MIN_SIDE_RATIO: float = 0.25
    _COVER_MAX_SIDE_RATIO: float = 0.54
    _COVER_MIN_PX: int = 68
    _COVER_MAX_PX: int = 400

    _PANEL_WIDTH_PER_COVER: float = 3.55
    _H_SPACING_PER_COVER: float = 0.22
    _V_SPACING_PER_COVER: float = 0.14
    _TITLE_SIZE_PER_COVER: float = 0.182
    _ARTIST_SIZE_PER_COVER: float = 0.128
    _ALBUM_SIZE_PER_COVER: float = 0.104
    _MIN_TITLE_PX: int = 13
    _MAX_TITLE_PX: int = 44
    _MIN_ARTIST_PX: int = 11
    _MAX_ARTIST_PX: int = 28
    _MIN_ALBUM_PX: int = 10
    _MAX_ALBUM_PX: int = 22

    # 切歌内容淡入淡出时长 & 弹簧响应时长（秒）
    _TRANSITION_DURATION_S: float = 0.40
    _LAYOUT_SPRING_RESPONSE_S: float = 0.48

    def __init__(self, parent: QWidget | None = None) -> None:
        """初始化音频信息面板。

        Args:
            parent: 父控件（音频渲染表面）。提供时监听其 resize 作为缩放参考。
        """
        super().__init__(parent)

        self._raw_title: str = ""
        self._raw_artist: str = ""
        self._raw_album: str = ""
        self._has_displayed_track: bool = False

        self._use_placeholder: bool = True
        self._cover_source: QPixmap | None = None
        self._placeholder_pixmap: QPixmap = QPixmap()
        self._baked_cover: QPixmap | None = None
        self._baked_dpr: float = 0.0
        self._shadow_pixmap: QPixmap | None = None
        self._shadow_key: tuple[int, int, int, bool] | None = None

        # 当前生效的几何参数（面板外框仅由父容器尺寸决定，不随歌名长度抖动）
        self._cover_px: int = self.COVER_SIZE
        self._shadow_pad: int = 22
        self._portrait: bool = False
        self._text_width: int = 240
        self._panel_width: int = int(self.COVER_SIZE * self._PANEL_WIDTH_PER_COVER)
        self._panel_height: int = self.COVER_SIZE + 2 * self._shadow_pad

        # 排版缓存（仅在文本/字体/尺寸变化时重算）
        self._title_font = QFont("Microsoft YaHei UI")
        self._artist_font = QFont("Microsoft YaHei UI")
        self._album_font = QFont("Microsoft YaHei UI")
        self._title_lines: list[str] = []
        self._artist_elided: str = "未知艺术家"
        self._album_elided: str = ""
        self._content_text_width: int = 160

        # 临界阻尼弹簧布局坐标（封面左上角 + 文本宽度平滑联动）
        self._spring_cover_x = _CriticallyDampedSpring(0.0, self._LAYOUT_SPRING_RESPONSE_S)
        self._spring_cover_y = _CriticallyDampedSpring(0.0, self._LAYOUT_SPRING_RESPONSE_S)
        self._spring_text_w = _CriticallyDampedSpring(160.0, self._LAYOUT_SPRING_RESPONSE_S)
        self._springs_initialized: bool = False

        # 切歌内容交叉过渡 + 统一心跳驱动
        self._prev_snapshot: _TrackSnapshot | None = None
        self._transition_start: float = 0.0
        self._transition_progress: float = 1.0
        self._content_animating: bool = False
        self._tick_active: bool = False
        self._last_tick_wall: float = 0.0

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Ignored)

        self._apply_scale()

        tm.theme_changed.connect(self._on_theme_changed)
        tm.colors_updated.connect(self._on_theme_changed)

        if parent is not None:
            parent.installEventFilter(self)
            self._apply_reference_size(parent.width(), parent.height())

    # ------------------------------------------------------------------
    # 公共 API
    # ------------------------------------------------------------------

    def set_track_info(
        self,
        title: str,
        artist: str,
        album: str = "",
        cover_pixmap: QPixmap | None = None,
        *,
        animate: bool = True,
    ) -> None:
        """原子更新曲目封面与全部元信息，并平滑协调封面/文本定位与过渡动效。

        Args:
            title: 曲目标题。
            artist: 艺术家名称（空串展示为 ``未知艺术家``）。
            album: 专辑名称（空串或与标题相同时自动隐藏）。
            cover_pixmap: 封面图像；``None`` 或 null 时显示主题占位图。
            animate: 为 True 且面板已展示过上一首内容且当前可见时，触发
                封面交叉淡入、文字两段式接力与弹簧布局滑行。
        """
        new_title = str(title or "")
        new_artist = str(artist or "")
        new_album = str(album or "")

        should_animate = (
            animate
            and self._has_displayed_track
            and self.isVisible()
        )
        if should_animate:
            # 捕获当前实时视觉定位快照：连续快切时也从当前弹簧位置无缝接续
            prev_cx = self._spring_cover_x.value
            prev_cy = self._spring_cover_y.value
            prev_tw = self._spring_text_w.value
            self._prev_snapshot = _TrackSnapshot(
                title_lines=list(self._title_lines),
                artist_text=self._artist_elided,
                album_text=self._album_elided,
                cover_pixmap=QPixmap(self._baked_cover)
                if self._baked_cover is not None and not self._baked_cover.isNull()
                else None,
                text_rect=self._build_text_rect((prev_cx, prev_cy), prev_tw),
            )
        else:
            self._prev_snapshot = None
            self._content_animating = False
            self._transition_progress = 1.0

        self._raw_title = new_title
        self._raw_artist = new_artist
        self._raw_album = new_album

        if cover_pixmap is not None and not cover_pixmap.isNull():
            self._use_placeholder = False
            self._cover_source = QPixmap(cover_pixmap)
        else:
            self._use_placeholder = True
            self._cover_source = None

        self._has_displayed_track = True
        self._rebuild_baked_cover()
        self._refresh_text_layout()
        self._sync_layout_targets(animate=should_animate)

        if should_animate:
            self._start_content_transition()
        else:
            self._stop_animation_if_idle()
            self.update()

    def set_title(self, title: str) -> None:
        """Set the track title（若已显示内容则弹簧平滑调整布局定位）。"""
        animate_layout = self._has_displayed_track and self.isVisible()
        self._raw_title = str(title or "")
        self._has_displayed_track = True
        self._refresh_text_layout()
        self._sync_layout_targets(animate=animate_layout)
        self.update()

    def set_artist(self, artist: str) -> None:
        """Set the artist name（若已显示内容则弹簧平滑调整布局定位）。"""
        animate_layout = self._has_displayed_track and self.isVisible()
        self._raw_artist = str(artist or "")
        self._has_displayed_track = True
        self._refresh_text_layout()
        self._sync_layout_targets(animate=animate_layout)
        self.update()

    def set_album(self, album: str) -> None:
        """Set the album name (hidden when empty or identical to title)."""
        animate_layout = self._has_displayed_track and self.isVisible()
        self._raw_album = str(album or "")
        self._refresh_text_layout()
        self._sync_layout_targets(animate=animate_layout)
        self.update()

    def set_cover_pixmap(self, pixmap: QPixmap | None) -> None:
        """Set the cover pixmap, or restore the placeholder when ``None``."""
        if pixmap is not None and not pixmap.isNull():
            self._use_placeholder = False
            self._cover_source = QPixmap(pixmap)
        else:
            self._use_placeholder = True
            self._cover_source = None
        self._has_displayed_track = True
        self._rebuild_baked_cover()
        self.update()

    def set_placeholder(self) -> None:
        """Restore the default SVG placeholder cover."""
        self._use_placeholder = True
        self._cover_source = None
        self._rebuild_baked_cover()
        self.update()

    def clear(self) -> None:
        """Reset title, artist, album and cover back to their initial states."""
        self._stop_all_animations()
        self._raw_title = ""
        self._raw_artist = ""
        self._raw_album = ""
        self._has_displayed_track = False
        self._use_placeholder = True
        self._cover_source = None
        self._rebuild_baked_cover()
        self._refresh_text_layout()
        self._sync_layout_targets(animate=False)
        self.update()

    # ------------------------------------------------------------------
    # 弹簧布局协调与统一动画驱动（仅动画期挂载心跳，静止时 0 CPU）
    # ------------------------------------------------------------------

    def _compute_target_layout(self) -> tuple[float, float, float]:
        """计算当前曲目与面板尺寸下的目标 ``(cover_x, cover_y, text_w)``。"""
        if self._portrait:
            cx = (self.width() - self._cover_px) * 0.5
            cy = float(self._shadow_pad)
            tw = float(max(48, self.width() - 2 * self._shadow_pad))
            return (cx, cy, tw)
        h_spacing = max(16, int(round(self._cover_px * self._H_SPACING_PER_COVER)))
        tw = float(self._content_text_width)
        content_w = self._cover_px + h_spacing + tw
        cx = max(float(self._shadow_pad), (self.width() - content_w) * 0.5)
        cy = (self.height() - self._cover_px) * 0.5
        return (cx, cy, tw)

    def _sync_layout_targets(self, *, animate: bool) -> None:
        """更新布局弹簧目标；首次/不可见/禁用动画时直接瞬时对齐。"""
        tx, ty, tw = self._compute_target_layout()
        if not animate or not self._springs_initialized:
            self._spring_cover_x.snap(tx)
            self._spring_cover_y.snap(ty)
            self._spring_text_w.snap(tw)
            self._springs_initialized = True
            return

        self._spring_cover_x.set_target(tx)
        self._spring_cover_y.set_target(ty)
        self._spring_text_w.set_target(tw)
        if not self._springs_settled():
            self._ensure_tick_running()

    def _springs_settled(self) -> bool:
        return (
            self._spring_cover_x.is_settled()
            and self._spring_cover_y.is_settled()
            and self._spring_text_w.is_settled()
        )

    def _tick_id(self) -> str:
        return f"styled_music_info_transition_{id(self)}"

    def _start_content_transition(self) -> None:
        self._transition_start = time.monotonic()
        self._transition_progress = 0.0
        self._content_animating = True
        self._ensure_tick_running()
        self.update()

    def _ensure_tick_running(self) -> None:
        if self._tick_active:
            return
        self._tick_active = True
        self._last_tick_wall = time.monotonic()
        try:
            HeartbeatManager().register_tick_callback(
                self._tick_id(),
                self._on_animation_tick,
                priority=2,
                every_n_ticks=1,
                owner=self,
                use_fast_tick=True,
            )
        except ValueError:
            pass

    def _stop_animation_if_idle(self) -> None:
        if self._content_animating or not self._springs_settled():
            return
        if self._tick_active:
            self._tick_active = False
            try:
                HeartbeatManager().unregister_tick_callback(self._tick_id())
            except Exception:  # noqa: BLE001
                pass

    def _stop_all_animations(self) -> None:
        self._content_animating = False
        self._prev_snapshot = None
        self._transition_progress = 1.0
        tx, ty, tw = self._compute_target_layout()
        self._spring_cover_x.snap(tx)
        self._spring_cover_y.snap(ty)
        self._spring_text_w.snap(tw)
        self._stop_animation_if_idle()

    def _on_animation_tick(self) -> None:
        now = time.monotonic()
        dt = now - self._last_tick_wall if self._last_tick_wall > 0.0 else 0.016
        self._last_tick_wall = now
        self._advance_animations(dt, now=now)
        self.update()

    def _advance_animations(self, dt: float, *, now: float | None = None) -> None:
        """推进内容淡入与布局弹簧（可由心跳回调或确定性测试直接驱动）。"""
        if self._content_animating:
            wall = time.monotonic() if now is None else now
            p = (wall - self._transition_start) / max(0.05, self._TRANSITION_DURATION_S)
            if p >= 1.0:
                self._content_animating = False
                self._prev_snapshot = None
                self._transition_progress = 1.0
            else:
                self._transition_progress = max(0.0, p)

        if not self._springs_settled():
            self._spring_cover_x.step(dt)
            self._spring_cover_y.step(dt)
            self._spring_text_w.step(dt)

        self._stop_animation_if_idle()

    # ------------------------------------------------------------------
    # 自适应缩放与排版计算
    # ------------------------------------------------------------------

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        """不向父布局传递硬性最小尺寸，防止小预览区时反向挤压主窗口比例。"""
        return QSize(0, 0)

    def eventFilter(self, watched, event) -> bool:
        """父控件（音频区域）尺寸变化时重新计算封面/字号与居中位置。"""
        if watched is self.parentWidget() and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._apply_reference_size(watched.width(), watched.height())
            self._recenter_in_parent()
        return super().eventFilter(watched, event)

    def _recenter_in_parent(self) -> None:
        """当作为浮动覆盖子控件挂载时，在父控件内保持居中定位。"""
        parent = self.parentWidget()
        if parent is None:
            return
        pw = parent.width()
        ph = parent.height()
        if pw <= 0 or ph <= 0:
            return
        layout = parent.layout()
        if layout is not None and layout.indexOf(self) != -1:
            return
        x = (pw - self.width()) // 2
        y = (ph - self.height()) // 2
        if self.x() != x or self.y() != y:
            self.move(x, y)

    def _apply_reference_size(self, width: int, height: int) -> None:
        if width <= 0 or height <= 0:
            return

        short_side = min(width, height)
        portrait = width < int(height * 0.92) and width < 360

        area_ratio = self._AREA_RATIO * (0.92 if portrait else 1.0)
        cover = math.sqrt(area_ratio * width * height)
        cover = max(cover, short_side * self._COVER_MIN_SIDE_RATIO)
        cover = min(cover, short_side * self._COVER_MAX_SIDE_RATIO)
        if portrait:
            cover = min(cover, width * 0.62)
        cover_px = int(round(max(self._COVER_MIN_PX, min(self._COVER_MAX_PX, cover))))
        # 极端小预览区时允许封面进一步缩小，避免面板尺寸超出父容器
        cover_px = max(16, min(cover_px, max(16, short_side - 16)))
        shadow_pad = max(4, min(42, int(round(cover_px * 0.16))))

        if portrait:
            raw_w = max(cover_px + 2 * shadow_pad, int(width * 0.88))
            panel_width = max(1, min(width, raw_w))
            text_width = max(1, panel_width - 2 * shadow_pad)
            v_gap = max(6, int(round(cover_px * self._V_SPACING_PER_COVER)))
            text_block_h = max(40, int(round(cover_px * 0.74)))
            panel_height = max(
                1,
                min(
                    height,
                    int(height * 0.92),
                    shadow_pad + cover_px + v_gap + text_block_h + shadow_pad,
                ),
            )
        else:
            h_spacing = max(8, int(round(cover_px * self._H_SPACING_PER_COVER)))
            ideal_w = int(round(cover_px * self._PANEL_WIDTH_PER_COVER)) + 2 * shadow_pad
            max_w = max(1, min(width, int(width * 0.82)))
            min_w = cover_px + h_spacing + 2 * shadow_pad + 88
            panel_width = max(1, min(width, max(min(min_w, max_w), min(ideal_w, max_w))))
            text_width = max(1, panel_width - cover_px - h_spacing - 2 * shadow_pad)
            panel_height = max(1, min(height, cover_px + 2 * shadow_pad))

        new_state = (cover_px, shadow_pad, portrait, panel_width, panel_height, text_width)
        old_state = (
            self._cover_px,
            self._shadow_pad,
            self._portrait,
            self._panel_width,
            self._panel_height,
            self._text_width,
        )
        if new_state == old_state:
            return

        self._cover_px = cover_px
        self._shadow_pad = shadow_pad
        self._portrait = portrait
        self._panel_width = panel_width
        self._panel_height = panel_height
        self._text_width = text_width
        self._apply_scale()

    def _cover_radius(self) -> float:
        return max(8.0, min(24.0, self._cover_px * 0.092))

    def _apply_scale(self) -> None:
        cover = self._cover_px
        title_px = max(
            self._MIN_TITLE_PX,
            min(self._MAX_TITLE_PX, int(round(cover * self._TITLE_SIZE_PER_COVER))),
        )
        artist_px = max(
            self._MIN_ARTIST_PX,
            min(self._MAX_ARTIST_PX, int(round(cover * self._ARTIST_SIZE_PER_COVER))),
        )
        album_px = max(
            self._MIN_ALBUM_PX,
            min(self._MAX_ALBUM_PX, int(round(cover * self._ALBUM_SIZE_PER_COVER))),
        )

        self._title_font = QFont("Microsoft YaHei UI")
        self._title_font.setPixelSize(title_px)
        self._title_font.setWeight(QFont.Weight.Bold)

        self._artist_font = QFont("Microsoft YaHei UI")
        self._artist_font.setPixelSize(artist_px)
        self._artist_font.setWeight(QFont.Weight.Medium)

        self._album_font = QFont("Microsoft YaHei UI")
        self._album_font.setPixelSize(album_px)
        self._album_font.setWeight(QFont.Weight.Normal)

        self.resize(max(1, self._panel_width), max(1, self._panel_height))
        self._recenter_in_parent()

        self._load_placeholder()
        self._rebuild_baked_cover()
        self._ensure_shadow()
        self._refresh_text_layout()
        # 窗口尺寸变化直接紧跟新几何（避免拖拽窗口缩放时滞后漂移）
        self._sync_layout_targets(animate=False)
        self.update()

    def _load_placeholder(self) -> None:
        placeholder_path = icons_dir() / "音乐_playing.svg"
        dpr = max(1.0, float(self.devicePixelRatioF()))
        logical_size = max(1, int(self._cover_px))
        pixmap = QPixmap()
        if placeholder_path.exists():
            # render_svg_to_exact_pixmap 接收逻辑尺寸并按 device_pixel_ratio 渲染，
            # 直接传 logical_size + dpr 避免重复乘以 DPR 或多屏下误用主屏 DPR。
            pixmap = SvgRenderer.render_svg_to_exact_pixmap(
                str(placeholder_path),
                icon_width=logical_size,
                icon_height=logical_size,
                device_pixel_ratio=dpr,
            )
        if pixmap.isNull():
            phys_size = max(1, int(round(logical_size * dpr)))
            pixmap = QPixmap(phys_size, phys_size)
            pixmap.fill(tm.track_fill)
            pixmap.setDevicePixelRatio(dpr)
        self._placeholder_pixmap = pixmap

    def _rebuild_baked_cover(self) -> None:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        source = (
            self._placeholder_pixmap
            if self._use_placeholder or self._cover_source is None or self._cover_source.isNull()
            else self._cover_source
        )
        if source is None or source.isNull():
            self._baked_cover = None
            self._baked_dpr = 0.0
            return
        self._baked_cover = _bake_rounded_cover(
            source,
            self._cover_px,
            dpr,
            self._cover_radius(),
            True,
        )
        self._baked_dpr = dpr

    def _ensure_shadow(self) -> None:
        dpr = max(1.0, float(self.devicePixelRatioF()))
        is_dark = True
        key = (self._cover_px, self._shadow_pad, round(dpr * 100), is_dark)
        if key == self._shadow_key and self._shadow_pixmap is not None:
            return
        self._shadow_pixmap = _bake_cover_shadow(
            self._cover_px,
            self._shadow_pad,
            dpr,
            self._cover_radius(),
            is_dark,
        )
        self._shadow_key = key

    def _refresh_text_layout(self) -> None:
        avail = max(48, self._text_width)
        title_metrics = QFontMetrics(self._title_font)
        artist_metrics = QFontMetrics(self._artist_font)
        album_metrics = QFontMetrics(self._album_font)

        title = self._raw_title.strip()
        self._title_lines = _wrap_elided_lines(title, title_metrics, avail, max_lines=2)

        artist = self._raw_artist.strip() or "未知艺术家"
        self._artist_elided = artist_metrics.elidedText(
            artist, Qt.TextElideMode.ElideRight, avail
        )

        album = self._raw_album.strip()
        if album and album.lower() != title.lower():
            self._album_elided = album_metrics.elidedText(
                album, Qt.TextElideMode.ElideRight, avail
            )
        else:
            self._album_elided = ""

        measured_w = 0
        for line in self._title_lines:
            measured_w = max(measured_w, title_metrics.horizontalAdvance(line))
        if self._artist_elided:
            measured_w = max(measured_w, artist_metrics.horizontalAdvance(self._artist_elided))
        if self._album_elided:
            measured_w = max(measured_w, album_metrics.horizontalAdvance(self._album_elided))
        min_text_w = min(avail, max(96, int(round(self._cover_px * 0.85))))
        self._content_text_width = max(min_text_w, min(avail, measured_w + 6))

    # ------------------------------------------------------------------
    # 主题与生命周期事件
    # ------------------------------------------------------------------

    def _on_theme_changed(self, *_args) -> None:
        self._load_placeholder()
        self._rebuild_baked_cover()
        self._ensure_shadow()
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        dpr = max(1.0, float(self.devicePixelRatioF()))
        if abs(dpr - self._baked_dpr) > 1e-3:
            self._load_placeholder()
            self._rebuild_baked_cover()
            self._ensure_shadow()
            self.update()

    def hideEvent(self, event) -> None:
        self._stop_all_animations()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:
        self._stop_all_animations()
        super().closeEvent(event)

    def changeEvent(self, event) -> None:
        dpr_change = getattr(QEvent.Type, "DevicePixelRatioChange", None)
        if dpr_change is not None and event is not None and event.type() == dpr_change:
            self._load_placeholder()
            self._rebuild_baked_cover()
            self._ensure_shadow()
            self.update()
        super().changeEvent(event)

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------

    def _build_text_rect(
        self,
        cover_origin: tuple[float, float],
        content_text_w: float,
    ) -> QRectF:
        cx, cy = cover_origin
        if self._portrait:
            v_gap = max(10, int(round(self._cover_px * self._V_SPACING_PER_COVER)))
            top = cy + self._cover_px + v_gap
            return QRectF(
                float(self._shadow_pad),
                top,
                float(max(48, self.width() - 2 * self._shadow_pad)),
                float(max(40, self.height() - top - 6)),
            )
        h_spacing = max(16, int(round(self._cover_px * self._H_SPACING_PER_COVER)))
        left = cx + self._cover_px + h_spacing
        # 保留足够绘制宽度（取实际内容与弹簧宽度较大值，防止滑行收缩期误裁剪新文本）
        draw_w = max(content_text_w, float(self._content_text_width)) + 6.0
        return QRectF(
            left,
            cy,
            float(max(48.0, min(draw_w, self.width() - left - self._shadow_pad))),
            float(self._cover_px),
        )

    def _draw_cover_layer(
        self,
        painter: QPainter,
        pixmap: QPixmap | None,
        cx: float,
        cy: float,
        scale: float,
        opacity: float,
    ) -> None:
        if pixmap is None or pixmap.isNull() or opacity <= 0.004:
            return
        painter.save()
        painter.setOpacity(max(0.0, min(1.0, opacity)))
        center_x = cx + self._cover_px * 0.5
        center_y = cy + self._cover_px * 0.5
        if abs(scale - 1.0) > 1e-4:
            painter.translate(center_x, center_y)
            painter.scale(scale, scale)
            painter.translate(-center_x, -center_y)
        target = QRectF(cx, cy, float(self._cover_px), float(self._cover_px))
        painter.drawPixmap(target, pixmap, QRectF(pixmap.rect()))
        painter.restore()

    def _draw_text_block(
        self,
        painter: QPainter,
        title_lines: list[str],
        artist_text: str,
        album_text: str,
        rect: QRectF,
        y_offset: float,
        opacity: float,
    ) -> None:
        if opacity <= 0.004:
            return
        # 音频动态背景统一采用深色压暗方案：无论深/浅主题均使用高对比白色字体与轻柔暗影。
        title_color = QColor(255, 255, 255, 246)
        artist_color = QColor(255, 255, 255, 200)
        album_color = QColor(255, 255, 255, 142)
        shadow_color = QColor(0, 0, 0, 78)
        shadow_dy = 1.5

        t_fm = QFontMetrics(self._title_font)
        a_fm = QFontMetrics(self._artist_font)
        al_fm = QFontMetrics(self._album_font)

        title_line_h = int(round(t_fm.height() * 1.18))
        artist_h = a_fm.height()
        album_h = al_fm.height()
        gap_ta = max(5, int(round(self._cover_px * 0.068)))
        gap_aa = max(3, int(round(self._cover_px * 0.042)))

        total_h = 0
        if title_lines:
            total_h += len(title_lines) * title_line_h
        if artist_text:
            if total_h > 0:
                total_h += gap_ta
            total_h += artist_h
        if album_text:
            if total_h > 0:
                total_h += gap_aa
            total_h += album_h

        start_y = (
            rect.top()
            if self._portrait
            else rect.top() + max(0.0, (rect.height() - total_h) * 0.5)
        ) + y_offset

        align = (
            Qt.AlignmentFlag.AlignHCenter | Qt.AlignmentFlag.AlignVCenter
            if self._portrait
            else Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter
        )

        painter.save()
        painter.setOpacity(max(0.0, min(1.0, opacity)))

        def _draw_line(
            text: str,
            font: QFont,
            color: QColor,
            top_y: float,
            line_h: float,
        ) -> None:
            painter.setFont(font)
            line_rect = QRectF(rect.left(), top_y, rect.width(), line_h)
            painter.setPen(shadow_color)
            painter.drawText(line_rect.translated(QPointF(0.0, shadow_dy)), align, text)
            painter.setPen(color)
            painter.drawText(line_rect, align, text)

        cursor_y = start_y
        for line in title_lines:
            _draw_line(line, self._title_font, title_color, cursor_y, float(title_line_h))
            cursor_y += title_line_h

        if artist_text:
            if title_lines:
                cursor_y += gap_ta
            _draw_line(artist_text, self._artist_font, artist_color, cursor_y, float(artist_h))
            cursor_y += artist_h

        if album_text:
            cursor_y += gap_aa
            _draw_line(album_text, self._album_font, album_color, cursor_y, float(album_h))

        painter.restore()

    def paintEvent(self, event: QPaintEvent | None = None) -> None:
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)

            if not self._springs_initialized:
                self._sync_layout_targets(animate=False)

            cx = self._spring_cover_x.value
            cy = self._spring_cover_y.value
            tw = self._spring_text_w.value
            self._ensure_shadow()

            # 1) 柔和双层环境投影跟随弹簧坐标平稳滑行
            if self._shadow_pixmap is not None and not self._shadow_pixmap.isNull():
                shadow_rect = QRectF(
                    cx - self._shadow_pad,
                    cy - self._shadow_pad,
                    float(self._cover_px + 2 * self._shadow_pad),
                    float(self._cover_px + 2 * self._shadow_pad),
                )
                painter.drawPixmap(
                    shadow_rect,
                    self._shadow_pixmap,
                    QRectF(self._shadow_pixmap.rect()),
                )

            text_rect = self._build_text_rect((cx, cy), tw)
            prev = self._prev_snapshot if self._content_animating else None

            if prev is not None and self._transition_progress < 1.0:
                p = self._transition_progress
                eased = _ease_out_cubic(p)

                # 2) 封面随弹簧平顺移动，同时完成无虚影交叉淡入与微幅呼吸缩放
                old_cover_scale = 1.0 - 0.022 * eased
                new_cover_scale = 1.024 - 0.024 * eased
                self._draw_cover_layer(
                    painter, prev.cover_pixmap, cx, cy, old_cover_scale, 1.0 - 0.35 * eased
                )
                self._draw_cover_layer(
                    painter, self._baked_cover, cx, cy, new_cover_scale, eased
                )

                # 3) 两段式纯净文字接力：
                #    - 旧文字锚定在原位置轻柔淡出（不被封面位移生硬拉扯）
                #    - 新文字紧跟当前弹簧 text_rect 优雅上浮淡入，与封面协同落位
                if p < 0.38:
                    out_t = _ease_out_cubic(p / 0.38)
                    self._draw_text_block(
                        painter,
                        prev.title_lines,
                        prev.artist_text,
                        prev.album_text,
                        prev.text_rect,
                        y_offset=-5.0 * out_t,
                        opacity=1.0 - out_t,
                    )
                elif p > 0.42:
                    in_t = _ease_out_cubic((p - 0.42) / 0.58)
                    self._draw_text_block(
                        painter,
                        self._title_lines,
                        self._artist_elided,
                        self._album_elided,
                        text_rect,
                        y_offset=7.0 * (1.0 - in_t),
                        opacity=in_t,
                    )
            else:
                self._draw_cover_layer(painter, self._baked_cover, cx, cy, 1.0, 1.0)
                self._draw_text_block(
                    painter,
                    self._title_lines,
                    self._artist_elided,
                    self._album_elided,
                    text_rect,
                    y_offset=0.0,
                    opacity=1.0,
                )
        finally:
            painter.end()
