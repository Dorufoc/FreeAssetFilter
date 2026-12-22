"""WinUI 3 风格分段按钮组件（StyledSegmented）。

视觉与动效语言与 ``StyledComboBox`` / ``StyledButton`` 保持统一：
- ``pill`` 变体：圆角半透明轨道 + 四边均匀 1px 细腻描边；激活滑块胶囊采用强调色实底
  （``tm.accent`` → 悬停 ``tm.accent_hover`` → 按压 ``tm.accent_active``）与柔和内高光描边，
  文字/图标通过 ``tm.readable_on`` 自动保证深浅任意强调色下的高对比度；
- ``underline`` 变体：轻量基线轨道 + 圆角悬停胶囊 + 2.5px 圆头强调色滑动底条；
- 流畅动效：滑块位置与宽度通过并行 ``OutCubic`` 动画同步平滑过渡，未选中项支持
  逐项悬停淡入淡出过渡，按压时带轻巧内缩回弹反馈，并尊重全局动画开关
  ``is_animation_enabled``；
- 全量接入 ``theme.tm`` 配色并监听 ``theme_changed`` / ``colors_updated`` 实时重绘；
- 保持内容自适应宽度钳制、图标支持、单项禁用、整控件禁用与完整键盘导航（``←`` / ``→`` /
  ``Home`` / ``End``），100% 向后兼容现有公共 API。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QParallelAnimationGroup,
    QPointF,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Property,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFocusEvent,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import QVBoxLayout, QWidget

from components.icon_utils import render_icon
from sopeek.ui.components.styled_button import compute_press_inset, lerp_color
from sopeek.utils.animation_settings import is_animation_enabled
from theme import tm


# ── WinUI 3 分段按钮设计常量（与 StyledComboBox 尺寸档位对齐） ───────
_FONT_FAMILY = "Microsoft YaHei UI"

SIZE_CONFIG = {
    "sm": {"pad_v": 5, "pad_h": 11, "font": 12, "icon": 13, "radius": 6, "height": 30},
    "default": {"pad_v": 7, "pad_h": 14, "font": 13, "icon": 14, "radius": 6, "height": 34},
    "lg": {"pad_v": 9, "pad_h": 18, "font": 14, "icon": 16, "radius": 8, "height": 40},
}

_VALID_VARIANTS = frozenset({"pill", "underline"})
_VALID_SIZES = frozenset(SIZE_CONFIG)

_SLIDE_DURATION = 220       # 滑块平滑切换时长（ms）
_HOVER_DURATION = 140       # 选项悬停淡入/淡出时长（ms）
_PRESS_DURATION = 90        # 按压微缩时长（ms）
_RELEASE_DURATION = 150     # 松手回弹时长（ms）

_ICON_TEXT_GAP = 5          # 图标与文字间距（px）
_INDICATOR_INSET = 3        # pill 滑块距轨道边缘内缩（px）
_UNDERLINE_INSET = 8        # underline 底条水平内缩（px）
_UNDERLINE_HEIGHT = 2.5     # underline 强调底条厚度（px）

_KEYBOARD_FOCUS_REASONS = (
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
)


def _make_font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """按像素口径创建统一字体，避免高 DPI 下点值字号漂移。"""
    font = QFont(_FONT_FAMILY)
    font.setPixelSize(max(10, int(pixel_size)))
    font.setWeight(weight)
    return font


def _animations_allowed() -> bool:
    """读取全局 UI 动画开关（异常时默认启用）。"""
    try:
        return bool(is_animation_enabled("ui_animations", True))
    except Exception:
        return True


class _SegmentsHeader(QWidget):
    """分段按钮核心自绘与交互层。

    完全使用 ``QPainter`` 绘制，确保滑块可在任意亚像素位置平滑滑动且无布局抖动。
    支持鼠标悬停渐变、按压微缩反馈、键盘导航（``←`` / ``→`` / ``Home`` / ``End``）
    以及深浅主题与强调色实时刷新。
    """

    segment_clicked = Signal(int)

    def __init__(self, parent, variant: str, size: str):
        super().__init__(parent)
        self._variant = variant
        self._segments: list[dict] = []       # {"label": str, "icon": str, "disabled": bool}
        self._seg_rects: list[QRectF] = []    # precomputed rects in header coords
        self._current_index = 0
        self._hover_index = -1
        self._pressed_index = -1
        self._focus_visible = False
        self._header_height = 0
        self._theme_connected = False

        cfg = SIZE_CONFIG.get(size, SIZE_CONFIG["default"])
        self._pad_v = cfg["pad_v"]
        self._pad_h = cfg["pad_h"]
        self._font_size = cfg["font"]
        self._icon_size = cfg["icon"]
        self._radius = cfg["radius"]
        self._min_height = cfg["height"]

        # ── 动画属性状态 ────────────────────────────────────────
        self._indicator_pos = 0.0
        self._indicator_width = 0.0
        self._hover_progress = 0.0
        self._hover_visual_index = -1  # 记录淡出期间的最后一个悬停项
        self._press_progress = 0.0

        # ── 滑块并行动画（位置 + 宽度同步 OutCubic） ─────────────
        self._slide_group = QParallelAnimationGroup(self)
        self._pos_anim = QPropertyAnimation(self, b"indicator_pos", self._slide_group)
        self._pos_anim.setDuration(_SLIDE_DURATION)
        self._pos_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._width_anim = QPropertyAnimation(self, b"indicator_width", self._slide_group)
        self._width_anim.setDuration(_SLIDE_DURATION)
        self._width_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._slide_group.addAnimation(self._pos_anim)
        self._slide_group.addAnimation(self._width_anim)

        # ── 悬停与按压动画 ──────────────────────────────────────
        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(_HOVER_DURATION)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(_PRESS_DURATION)
        self._press_anim.setEasingCurve(QEasingCurve.OutCubic)

        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setProperty("sp_owns_keys", True)

        self._connect_theme_signals()

    # ── 主题信号 ────────────────────────────────────────────────

    def _connect_theme_signals(self) -> None:
        if self._theme_connected:
            return
        try:
            tm.theme_changed.connect(self._on_theme_changed)
            tm.colors_updated.connect(self._on_theme_changed)
            self._theme_connected = True
        except Exception:
            pass

    def _disconnect_theme_signals(self) -> None:
        if not self._theme_connected:
            return
        try:
            tm.theme_changed.disconnect(self._on_theme_changed)
        except Exception:
            pass
        try:
            tm.colors_updated.disconnect(self._on_theme_changed)
        except Exception:
            pass
        self._theme_connected = False

    def _on_theme_changed(self, *_args) -> None:
        self.update()

    def cleanup(self) -> None:
        """停止动画并断开主题信号。"""
        self._slide_group.stop()
        self._hover_anim.stop()
        self._press_anim.stop()
        self._disconnect_theme_signals()

    # ── Theme helpers ──────────────────────────────────────────

    @property
    def _container_bg(self) -> QColor:
        """pill 轨道背景：与 StyledComboBox 同源的 WinUI 3 通透半透明底板。"""
        if tm.is_dark_theme():
            return tm.alpha_of(tm.fill, 44)
        return tm.alpha_of(tm.text, 5)

    @property
    def _container_bg_underline(self) -> QColor:
        if tm.is_dark_theme():
            return tm.alpha_of(tm.fill, 26)
        return tm.alpha_of(tm.text, 4)

    @property
    def _container_border(self) -> QColor:
        if self._focus_visible and self.isEnabled():
            return tm.accent_alpha(190 if tm.is_dark_theme() else 210)
        if tm.is_dark_theme():
            return tm.alpha_of(tm.white, 10)
        return tm.alpha_of(tm.text, 10)

    @property
    def _text_secondary(self) -> QColor:
        return tm.text_secondary

    @property
    def _text_primary(self) -> QColor:
        return tm.text

    @property
    def _accent(self) -> QColor:
        return tm.accent

    @property
    def _accent_text(self) -> QColor:
        return tm.accent_text

    @property
    def _disabled_color(self) -> QColor:
        return tm.text_disabled

    # ── Q_PROPERTYs for animation ───────────────────────────────

    @Property(float)
    def indicator_pos(self) -> float:
        return self._indicator_pos

    @indicator_pos.setter
    def indicator_pos(self, value: float) -> None:
        self._indicator_pos = value
        self.update()

    @Property(float)
    def indicator_width(self) -> float:
        return self._indicator_width

    @indicator_width.setter
    def indicator_width(self, value: float) -> None:
        self._indicator_width = value
        self.update()

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = value
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = value
        self.update()

    # ── Animation helper ────────────────────────────────────────

    def _animate_prop(
        self,
        anim: QPropertyAnimation,
        current: float,
        target: float,
        *,
        duration: Optional[int] = None,
        curve: Optional[QEasingCurve.Type] = None,
    ) -> None:
        anim.stop()
        if not _animations_allowed():
            prop = bytes(anim.propertyName()).decode("ascii")
            setattr(self, prop, target)
            return
        if duration is not None:
            anim.setDuration(duration)
        if curve is not None:
            anim.setEasingCurve(curve)
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    # ── Public helpers called by StyledSegmented ────────────────

    def update_segments(self, segments: list[dict]) -> None:
        """Replace the segment list and recalculate layout geometry."""
        self._segments = segments
        if self._hover_index >= len(segments):
            self._hover_index = -1
        if self._hover_visual_index >= len(segments):
            self._hover_visual_index = -1
        if self._pressed_index >= len(segments):
            self._pressed_index = -1
        self._recalc_geometry()

    def set_current(self, index: int, animate: bool = True) -> None:
        """Mark *index* as active and slide the indicator to match."""
        if index < 0 or index >= len(self._seg_rects):
            return
        self._current_index = index
        target = self._seg_rects[index]
        pos, width = self._indicator_rect_for(target)

        self._slide_group.stop()
        if animate and _animations_allowed() and self._indicator_width > 0.0:
            self._pos_anim.setStartValue(self._indicator_pos)
            self._pos_anim.setEndValue(pos)
            self._width_anim.setStartValue(self._indicator_width)
            self._width_anim.setEndValue(width)
            self._slide_group.start()
        else:
            self._indicator_pos = pos
            self._indicator_width = width
            self.update()

    def reconfigure(self, variant: str, size: str) -> None:
        """Update variant / size tokens and recalculate geometry."""
        self._variant = variant
        cfg = SIZE_CONFIG.get(size, SIZE_CONFIG["default"])
        self._pad_v = cfg["pad_v"]
        self._pad_h = cfg["pad_h"]
        self._font_size = cfg["font"]
        self._icon_size = cfg["icon"]
        self._radius = cfg["radius"]
        self._min_height = cfg["height"]
        self._recalc_geometry()

    # ── Geometry ────────────────────────────────────────────────

    @property
    def content_width(self) -> float:
        """Total width of all segments (container content extent, 0 when empty)."""
        if not self._seg_rects:
            return 0.0
        last = self._seg_rects[-1]
        return last.x() + last.width()

    def _make_font(self, *, active: bool = False) -> QFont:
        weight = QFont.Weight.Medium if active else QFont.Weight.Normal
        return _make_font(self._font_size, weight)

    def _segment_content_width(self, fm: QFontMetrics, seg: dict) -> float:
        """Total content width (icon + gap + label) for *seg*."""
        icon_w = self._icon_size if seg.get("icon") else 0.0
        gap = _ICON_TEXT_GAP if seg.get("icon") else 0.0
        return icon_w + gap + fm.horizontalAdvance(seg["label"])

    def _recalc_geometry(self) -> None:
        """Measure every segment and build the rect array + header height."""
        # 以 Medium 字重测宽，避免激活态切换字重时文字发生横向微抖
        measure_font = self._make_font(active=True)
        fm = QFontMetrics(measure_font)
        text_height = fm.height()
        header_h = max(self._min_height, text_height + self._pad_v * 2)

        rects: list[QRectF] = []
        x = 0.0
        for seg in self._segments:
            content_w = self._segment_content_width(fm, seg)
            seg_w = content_w + self._pad_h * 2
            rects.append(QRectF(x, 0.0, seg_w, float(header_h)))
            x += seg_w

        self._seg_rects = rects
        self._header_height = header_h
        self.setMinimumHeight(header_h)
        self.setMaximumHeight(header_h)

        if self._seg_rects and 0 <= self._current_index < len(self._seg_rects):
            pos, width = self._indicator_rect_for(self._seg_rects[self._current_index])
            self._indicator_pos = pos
            self._indicator_width = width
        else:
            self._indicator_pos = 0.0
            self._indicator_width = 0.0

        self.update()

    def _indicator_rect_for(self, rect: QRectF) -> tuple[float, float]:
        """Return (x, width) of the indicator for a segment rect."""
        if self._variant == "underline":
            width = max(rect.width() - _UNDERLINE_INSET * 2, 10.0)
        else:
            width = max(rect.width() - _INDICATOR_INSET * 2, 10.0)
        pos = rect.x() + (rect.width() - width) / 2.0
        return pos, width

    # ── Hit-testing ─────────────────────────────────────────────

    def _segment_at(self, x: float) -> int:
        """Return the index of the segment containing *x*, or -1."""
        for i, r in enumerate(self._seg_rects):
            if r.x() <= x < r.x() + r.width():
                return i
        # 兼容正好落在最右边界上的点击
        if self._seg_rects and x == self._seg_rects[-1].right():
            return len(self._seg_rects) - 1
        return -1

    def _is_seg_enabled(self, idx: int) -> bool:
        return (
            self.isEnabled()
            and 0 <= idx < len(self._segments)
            and not self._segments[idx].get("disabled", False)
        )

    # ── Mouse / Focus / State events ────────────────────────────

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if not self.isEnabled():
            self.setCursor(Qt.ArrowCursor)
            super().mouseMoveEvent(event)
            return

        idx = self._segment_at(event.position().x())
        if idx != self._hover_index:
            self._hover_index = idx
            if self._is_seg_enabled(idx):
                self._hover_visual_index = idx
                self.setCursor(Qt.PointingHandCursor)
                self._animate_prop(self._hover_anim, self._hover_progress, 1.0)
            else:
                self.setCursor(Qt.ArrowCursor)
                self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover_index = -1
        self._pressed_index = -1
        self.setCursor(Qt.ArrowCursor)
        self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
        self._animate_prop(
            self._press_anim,
            self._press_progress,
            0.0,
            duration=_RELEASE_DURATION,
            curve=QEasingCurve.OutCubic,
        )
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.isEnabled():
            event.ignore()
            return
        if event.button() == Qt.LeftButton:
            self._focus_visible = False
            self.setFocus(Qt.MouseFocusReason)
            idx = self._segment_at(event.position().x())
            if self._is_seg_enabled(idx):
                self._pressed_index = idx
                self._animate_prop(
                    self._press_anim,
                    self._press_progress,
                    1.0,
                    duration=_PRESS_DURATION,
                    curve=QEasingCurve.OutCubic,
                )
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() != Qt.LeftButton or not self.isEnabled():
            super().mouseReleaseEvent(event)
            return

        pressed_idx = self._pressed_index
        self._pressed_index = -1
        self._animate_prop(
            self._press_anim,
            self._press_progress,
            0.0,
            duration=_RELEASE_DURATION,
            curve=QEasingCurve.OutBack,
        )

        idx = self._segment_at(event.position().x())
        if self._is_seg_enabled(idx) and (pressed_idx < 0 or pressed_idx == idx):
            self.segment_clicked.emit(idx)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def focusInEvent(self, event: QFocusEvent) -> None:
        self._focus_visible = event.reason() in _KEYBOARD_FOCUS_REASONS
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event: QFocusEvent) -> None:
        self._focus_visible = False
        self.update()
        super().focusOutEvent(event)

    def changeEvent(self, event: QEvent) -> None:
        if event.type() == QEvent.EnabledChange:
            if not self.isEnabled():
                self._hover_index = -1
                self._pressed_index = -1
                self._hover_progress = 0.0
                self._press_progress = 0.0
                self.setCursor(Qt.ArrowCursor)
            self.update()
        super().changeEvent(event)

    # ── Keyboard navigation ─────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:
        if not self.isEnabled():
            super().keyPressEvent(event)
            return
        key = event.key()
        if key == Qt.Key_Left:
            self._move_focus(-1)
            event.accept()
        elif key == Qt.Key_Right:
            self._move_focus(1)
            event.accept()
        elif key == Qt.Key_Home:
            self._jump_to(0, forward=True)
            event.accept()
        elif key == Qt.Key_End:
            self._jump_to(len(self._segments) - 1, forward=False)
            event.accept()
        else:
            super().keyPressEvent(event)

    def _move_focus(self, step: int) -> None:
        """Move the active index by *step*, skipping disabled segments."""
        n = len(self._segments)
        if n == 0:
            return
        idx = self._current_index + step
        while 0 <= idx < n:
            if not self._segments[idx].get("disabled", False):
                self.segment_clicked.emit(idx)
                return
            idx += step

    def _jump_to(self, start: int, forward: bool) -> None:
        """Jump to the nearest enabled segment starting at *start*."""
        n = len(self._segments)
        if n == 0:
            return
        idx = start
        while 0 <= idx < n:
            if not self._segments[idx].get("disabled", False):
                self.segment_clicked.emit(idx)
                return
            idx += 1 if forward else -1

    # ── Paint ───────────────────────────────────────────────────

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self._seg_rects:
            return

        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.Antialiasing)
            w = float(self.width())
            h = float(self._header_height)
            enabled = self.isEnabled()
            is_dark = tm.is_dark_theme()

            # ── 1. 容器轨道 + 四边均匀 1px 细腻描边 ────────────
            cw = self.content_width
            container_w = w if self._variant == "underline" else cw
            if container_w > 0.0:
                track_rect = QRectF(0.0, 0.0, container_w, h)
                if not enabled:
                    track_bg = tm.alpha_of(tm.mid, 10) if is_dark else tm.alpha_of(tm.text, 4)
                    track_border = tm.alpha_of(tm.white, 6) if is_dark else tm.alpha_of(tm.text, 7)
                else:
                    track_bg = (
                        self._container_bg_underline
                        if self._variant == "underline"
                        else self._container_bg
                    )
                    track_border = self._container_border

                painter.setPen(Qt.NoPen)
                painter.setBrush(track_bg)
                painter.drawRoundedRect(track_rect, float(self._radius), float(self._radius))

                # 四边均匀 1px 描边（与 StyledComboBox 视觉严格统一）
                painter.setPen(QPen(track_border, 1.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(
                    track_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                    float(self._radius),
                    float(self._radius),
                )

            # ── 2. 相邻非激活项之间的极淡竖向微分隔线（仅 pill）──
            if self._variant == "pill" and len(self._seg_rects) > 1:
                sep_color = (
                    tm.alpha_of(tm.white, 8) if is_dark else tm.alpha_of(tm.text, 8)
                )
                sep_h = h * 0.42
                sep_y1 = (h - sep_h) / 2.0
                sep_y2 = sep_y1 + sep_h
                painter.setPen(QPen(sep_color, 1.0))
                for i in range(len(self._seg_rects) - 1):
                    # 若左右任一项为当前激活项或正处于悬停高亮，则隐藏分隔线
                    left_busy = (i == self._current_index) or (
                        i == self._hover_visual_index and self._hover_progress > 0.1
                    )
                    right_busy = (i + 1 == self._current_index) or (
                        i + 1 == self._hover_visual_index and self._hover_progress > 0.1
                    )
                    if left_busy or right_busy:
                        continue
                    sep_x = self._seg_rects[i].right()
                    painter.drawLine(QPointF(sep_x, sep_y1), QPointF(sep_x, sep_y2))

            # ── 3. 未选中项悬停 / 按压平滑高亮胶囊 ─────────────
            hv_idx = self._hover_visual_index
            if (
                enabled
                and 0 <= hv_idx < len(self._seg_rects)
                and hv_idx != self._current_index
                and not self._segments[hv_idx].get("disabled", False)
                and self._hover_progress > 0.0
            ):
                hv_rect = self._seg_rects[hv_idx].adjusted(
                    float(_INDICATOR_INSET),
                    float(_INDICATOR_INSET),
                    float(-_INDICATOR_INSET),
                    float(-_INDICATOR_INSET),
                )
                if is_dark:
                    hv_target = tm.alpha_of(tm.fill, 64)
                    hv_press = tm.alpha_of(tm.fill, 42)
                else:
                    hv_target = tm.alpha_of(tm.white, 82)
                    hv_press = tm.alpha_of(tm.text, 7)

                hv_bg = lerp_color(tm.transparent, hv_target, self._hover_progress)
                if self._pressed_index == hv_idx and self._press_progress > 0.0:
                    hv_bg = lerp_color(hv_bg, hv_press, self._press_progress)

                hv_rad = max(float(self._radius) - 2.0, 4.0)
                painter.setPen(Qt.NoPen)
                painter.setBrush(hv_bg)
                painter.drawRoundedRect(hv_rect, hv_rad, hv_rad)

            # ── 4. 滑动指示器（pill 强调色胶囊 / underline 圆头底条）──
            pill_bg = self._accent
            if self._indicator_width > 0.0:
                if not enabled:
                    pill_bg = tm.alpha_of(tm.mid, 40) if is_dark else tm.alpha_of(tm.text, 18)
                elif self._variant == "pill":
                    active_hover = (
                        self._hover_progress
                        if self._hover_visual_index == self._current_index
                        else 0.0
                    )
                    pill_bg = lerp_color(tm.accent, tm.accent_hover, active_hover)
                    if self._pressed_index == self._current_index and self._press_progress > 0.0:
                        pill_bg = lerp_color(pill_bg, tm.accent_active, self._press_progress)

                if self._variant == "underline":
                    indicator_y = h - _UNDERLINE_HEIGHT - 1.0
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(pill_bg)
                    painter.drawRoundedRect(
                        QRectF(
                            self._indicator_pos,
                            indicator_y,
                            self._indicator_width,
                            _UNDERLINE_HEIGHT,
                        ),
                        _UNDERLINE_HEIGHT / 2.0,
                        _UNDERLINE_HEIGHT / 2.0,
                    )
                else:
                    # 激活项按压时轻巧微缩（最多 ~1px）
                    press_t = (
                        self._press_progress
                        if (enabled and self._pressed_index == self._current_index)
                        else 0.0
                    )
                    inset = compute_press_inset(
                        self._indicator_width,
                        h - _INDICATOR_INSET * 2,
                        press_t * 0.7,
                    )
                    pill_rect = QRectF(
                        self._indicator_pos + inset,
                        float(_INDICATOR_INSET) + inset,
                        max(4.0, self._indicator_width - inset * 2.0),
                        max(4.0, h - _INDICATOR_INSET * 2 - inset * 2.0),
                    )
                    pill_rad = max(float(self._radius) - 2.0 - inset * 0.5, 3.5)

                    painter.setPen(Qt.NoPen)
                    painter.setBrush(pill_bg)
                    painter.drawRoundedRect(pill_rect, pill_rad, pill_rad)

                    # 柔和内高光描边（与 StyledComboBox 选中条目同源质感）
                    if enabled:
                        edge_color = (
                            tm.alpha_of(tm.white, 14)
                            if is_dark
                            else tm.alpha_of(tm.white, 22)
                        )
                        painter.setPen(QPen(edge_color, 1.0))
                        painter.setBrush(Qt.NoBrush)
                        painter.drawRoundedRect(
                            pill_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                            max(2.0, pill_rad - 0.5),
                            max(2.0, pill_rad - 0.5),
                        )

            # ── 5. 逐项绘制图标与标签文字 ──────────────────────
            active_font = self._make_font(active=True)
            normal_font = self._make_font(active=False)
            fm_active = QFontMetrics(active_font)
            fm_normal = QFontMetrics(normal_font)

            for i, rect in enumerate(self._seg_rects):
                if i >= len(self._segments):
                    break
                seg = self._segments[i]
                is_active = (i == self._current_index)
                is_disabled = (not enabled) or seg.get("disabled", False)
                hover_t = (
                    self._hover_progress
                    if (enabled and i == self._hover_visual_index and not is_disabled)
                    else 0.0
                )

                if is_disabled:
                    color = self._disabled_color
                elif is_active and self._variant == "pill":
                    color = tm.readable_on(pill_bg)
                elif is_active:
                    color = self._accent_text
                elif hover_t > 0.0:
                    color = lerp_color(self._text_secondary, self._text_primary, hover_t)
                else:
                    color = self._text_secondary

                seg_font = active_font if is_active else normal_font
                seg_fm = fm_active if is_active else fm_normal

                content_w = self._segment_content_width(seg_fm, seg)
                cx = rect.x() + (rect.width() - content_w) / 2.0
                cy = rect.center().y()

                icon_w = self._icon_size if seg.get("icon") else 0.0
                if icon_w > 0:
                    icon_rect = QRectF(
                        cx,
                        cy - icon_w / 2.0,
                        icon_w,
                        icon_w,
                    )
                    render_icon(painter, seg["icon"], icon_rect, color, 1.7)
                    cx += icon_w + _ICON_TEXT_GAP

                painter.setFont(seg_font)
                painter.setPen(color)
                painter.drawText(
                    QRectF(cx, rect.y(), rect.x() + rect.width() - cx, rect.height()),
                    Qt.AlignVCenter | Qt.AlignLeft,
                    seg["label"],
                )

    # ── Size hint ───────────────────────────────────────────────

    def sizeHint(self) -> QSize:
        total_w = sum(r.width() for r in self._seg_rects) if self._seg_rects else 0
        return QSize(int(total_w), self._header_height)


class StyledSegmented(QWidget):
    """WinUI 3 风格分段按钮控件（pill / underline）。

    通过 :meth:`add_segment` 添加互斥选项，激活项通过平滑滑动指示器高亮展示，
    切换时发射 :attr:`current_changed` 信号。

    默认内容自适应：每次内容变化时将控件宽度钳制为选项总宽（min == max），
    保证在 ``QVBoxLayout`` / ``QGridLayout`` 中始终紧贴内容长度。需要显式拉宽的
    宿主可自行解除钳制（``setMinimumWidth(0)`` / ``setMaximumWidth(QWIDGETSIZE_MAX)``）。

    Signals:
        current_changed(int) — 激活分段切换时发射。
    """

    current_changed = Signal(int)

    def __init__(
        self,
        variant: str = "pill",
        size: str = "default",
        parent=None,
    ):
        super().__init__(parent)

        self._variant = variant if variant in _VALID_VARIANTS else "pill"
        self._size = size if size in _VALID_SIZES else "default"
        self._segments: list[dict] = []       # {"label": str, "icon": str, "disabled": bool}
        self._current_index = 0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._header = _SegmentsHeader(self, self._variant, self._size)
        layout.addWidget(self._header)

        self.setFocusProxy(self._header)
        self.setProperty("sp_owns_keys", True)

        self._header.segment_clicked.connect(self._on_segment_clicked)

    # ── 内容自适应：宽度钳制 ───────────────────────────────────

    def _sync_content_width(self) -> None:
        """把控件宽度钳制为选项内容总宽（min=max=内容宽），并同步高度通知父布局。"""
        w = int(self._header.content_width)
        h = int(self._header._header_height)
        self.setMinimumWidth(w)
        self.setMaximumWidth(w)
        if h > 0:
            self.setFixedHeight(h)
        self.updateGeometry()

    # ── Public API ──────────────────────────────────────────────

    def add_segment(self, label: str, icon: str = "", disabled: bool = False) -> int:
        """Append a segment and return its index."""
        index = len(self._segments)
        self._segments.append({"label": label, "icon": icon, "disabled": disabled})
        self._header.update_segments(self._segments)
        self._sync_content_width()

        if index == 0 and not disabled:
            self._current_index = 0
            self._header.set_current(0, animate=False)
        return index

    @property
    def current_index(self) -> int:
        """The index of the currently active segment."""
        return self._current_index

    def set_current_index(self, index: int, animate: bool = True) -> None:
        """Switch the active segment to *index*."""
        if index < 0 or index >= len(self._segments):
            return
        if self._segments[index].get("disabled", False):
            return
        if index == self._current_index:
            return

        self._current_index = index
        self._header.set_current(index, animate=animate)
        self.current_changed.emit(index)

    def segment_count(self) -> int:
        """Return the number of segments."""
        return len(self._segments)

    def clear(self) -> None:
        """Remove all segments and reset to the default state."""
        self._segments.clear()
        self._current_index = 0
        self._header.update_segments([])
        self._header.set_current(0, animate=False)
        self._sync_content_width()

    def set_segment_disabled(self, index: int, disabled: bool) -> None:
        """Enable or disable the segment at *index*."""
        if 0 <= index < len(self._segments):
            self._segments[index]["disabled"] = disabled
            self._header.update()

    @property
    def variant(self) -> str:
        return self._variant

    @variant.setter
    def variant(self, value: str) -> None:
        if value not in _VALID_VARIANTS:
            return
        self._variant = value
        self._header.reconfigure(value, self._size)
        self._sync_content_width()

    @property
    def size(self) -> str:
        return self._size

    @size.setter
    def size(self, value: str) -> None:
        if value not in _VALID_SIZES:
            return
        self._size = value
        self._header.reconfigure(self._variant, value)
        self._sync_content_width()

    def cleanup(self) -> None:
        """停止内部动画并断开主题信号。"""
        self._header.cleanup()

    # ── Internal slots ──────────────────────────────────────────

    def _on_segment_clicked(self, index: int) -> None:
        self.set_current_index(index)

    # ── Size hint ───────────────────────────────────────────────

    def sizeHint(self) -> QSize:
        return self._header.sizeHint()
