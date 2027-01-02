"""Styled Tooltip component — matches web tooltip exactly.

Attaches to any QWidget, shows on hover with a 300 ms delay and
fade-in animation.  Draws a rounded-rect bubble + a rotated-square
arrow pointing to the parent widget.  Auto-flips placement when
near a screen edge.
"""

from __future__ import annotations

import re
import time
import weakref
from typing import Optional

from PySide6.QtWidgets import QAbstractItemView, QApplication, QMenu, QWidget
from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    QObject,
)
from PySide6.QtGui import (
    QFont,
    QFontMetrics,
    QHelpEvent,
    QPainter,
    QPainterPath,
    QPen,
    QTextDocument,
    QTransform,
)

from sopeek.ui.components.paint_utils import render_soft_shadow, shadow_padding
from theme import tm

# ── Design constants (pure integers, not theme-derived) ──────────────
FONT_SIZE = 12
PADDING_H = 12
PADDING_V = 6
BORDER_RADIUS = 6
ARROW_SIZE = 8          # rotated-square side length
ARROW_OVERLAP = 2       # px the arrow sinks into the bubble
GAP = 8                 # px between bubble edge and parent
FADE_DURATION = 150      # ms
SHOW_DELAY = 300         # ms (avoid flicker on rapid hover)

# Half-diagonal of the rotated square: 8 × √2 / 2 ≈ 5.66 → 6
_ARROW_HALF = int(ARROW_SIZE * 2**0.5 / 2 + 0.5)

# ── WinUI 3 全局 Tooltip 设计常量 ─────────────────────────────────────
WINUI_FONT_SIZE = 12             # 正文字号（pt，优先跟随应用全局字体）
WINUI_PADDING_H = 10             # 水平内边距（px）
WINUI_PADDING_V = 6              # 垂直内边距（px）
WINUI_BORDER_RADIUS = 6          # 卡片圆角（px，与项目浮层体系契合）
WINUI_MAX_WIDTH = 360            # 单气泡最大文本宽度（px，超出自动换行）
WINUI_MIN_WIDTH = 28             # 最小气泡内容宽度（px）
WINUI_GAP = 6                    # 锚点与气泡边缘间距（px）
WINUI_CURSOR_OFFSET_X = 12       # 跟随鼠标时的水平偏移（px）
WINUI_CURSOR_OFFSET_Y = 20       # 跟随鼠标时的垂直偏移（px）
WINUI_SHOW_DELAY = 450           # 悬停延迟（ms）
WINUI_SWITCH_DELAY = 80          # 相邻控件快速切换时的短延迟（ms）
WINUI_SWITCH_GRACE_MS = 350      # 刚隐藏后滑向相邻控件的快切窗口（ms）
WINUI_FADE_IN_DURATION = 140     # 入场时长（ms）
WINUI_FADE_OUT_DURATION = 100    # 退场时长（ms）
WINUI_SLIDE_OFFSET = 6           # 入场微位移（px，OutCubic）
WINUI_SHADOW_BLUR = 10           # 预烘焙软阴影模糊直径（px）
WINUI_SHADOW_OFFSET_Y = 2        # 阴影垂直偏移（px）
WINUI_SHADOW_PAD = 4             # 传给 shadow_padding 的最小透明边距（px）
WINUI_SMALL_WIDGET_MAX_W = 120   # 判定为"小控件"的最大宽度（px）
WINUI_SMALL_WIDGET_MAX_H = 48    # 判定为"小控件"的最大高度（px）

#: 动态属性名：设为 True 的控件跳过全局 WinUI 3 Tooltip 拦截，保留原生行为。
NATIVE_TOOLTIP_PROPERTY = "spk_native_tooltip"

_HTML_TAG_RE = re.compile(r"<(?:/)?(?:a|b|br|div|em|font|i|li|ol|p|span|strong|table|td|tr|u|ul)\b[^>]*>", re.I)


class StyledTooltip(QWidget):
    """A tooltip that attaches to any QWidget.

    新业务推荐直接调用 ``widget.setToolTip(...)``，由全局 WinUI 3 Tooltip
    管理器统一接管渲染；本类保留以兼容既有手动控制子类（如 ``_SearchResultTooltip``）。

    Shows on hover with a fade-in animation.  The tooltip is a
    top-level :attr:`Qt.ToolTip` window — it does not accept focus
    or mouse events, and has no taskbar entry.

    Parameters
    ----------
    parent_widget:
        The widget to attach the tooltip to.
    text:
        The tooltip label.
    placement:
        Preferred placement.  One of ``"top"`` (default),
        ``"bottom"``, ``"left"``, or ``"right"``.  The tooltip
        automatically flips to the opposite side if it would go
        off-screen.
    """

    def __init__(self, parent_widget: QWidget, text: str,
                 placement: str = "top") -> None:
        super().__init__(parent_widget.window())
        self._parent = parent_widget
        self._text = text
        self._requested = placement
        self._actual = placement
        self._visible = False

        # Window flags — no taskbar entry, no focus
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

        # Compute content / widget sizes
        self._compute_sizes()

        # Show timer (debounce rapid hover)
        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.timeout.connect(self._do_show)

        # Fade animation
        self._fade = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade.setDuration(FADE_DURATION)

        # Event filter on the parent widget
        parent_widget.installEventFilter(self)

        # Also listen to the top-level window for move/resize
        window = parent_widget.window()
        if window != parent_widget:
            window.installEventFilter(self)

    # ── Sizing ──────────────────────────────────────────────────────

    def _base_font(self) -> QFont:
        """返回跟随父控件字号的字体；父控件无有效字号时回退到全局字体或 FONT_SIZE。"""
        font = QFont(self._parent.font())
        if font.pointSize() > 0:
            return font

        app = QApplication.instance()
        base = QFont("Microsoft YaHei UI", FONT_SIZE)
        if app is not None:
            global_font = getattr(app, "global_font", None)
            base = QFont(global_font) if global_font is not None else QFont(app.font())
        font = QFont(base)
        if font.pointSize() <= 0:
            font.setPointSize(FONT_SIZE)
        return font

    def _compute_sizes(self) -> None:
        """Calculate bubble content size and total widget size."""
        font = self._base_font()
        fm = QFontMetrics(font)
        text_w = fm.horizontalAdvance(self._text) if self._text else 0
        text_h = fm.height()

        self._content_w = max(text_w + PADDING_H * 2, 30)
        self._content_h = text_h + PADDING_V * 2
        self._font = font

        # Extension of arrow beyond the bubble edge
        ext = _ARROW_HALF - ARROW_OVERLAP

        # Calculate size based on placement
        if self._requested in ("left", "right"):
            w = self._content_w + ext
            h = self._content_h
        else:
            w = self._content_w
            h = self._content_h + ext

        self._total_w = w
        self._total_h = h
        self.setFixedSize(int(w), int(h))

    # ── Event filter ───────────────────────────────────────────────

    def eventFilter(self, obj: QWidget, event: QEvent) -> bool:
        etype = event.type()

        if obj is self._parent:
            if etype == QEvent.Enter:
                self._show_timer.start(SHOW_DELAY)
            elif etype == QEvent.Leave:
                self._show_timer.stop()
                self.hide()
            elif etype in (QEvent.Hide, QEvent.Destroy):
                self._show_timer.stop()
                self.hide()
            elif etype in (QEvent.Move, QEvent.Resize) and self._visible:
                self._reposition()
        elif obj is self._parent.window():
            if etype in (QEvent.Move, QEvent.Resize) and self._visible:
                self._reposition()

        return super().eventFilter(obj, event)

    # ── Show / hide ────────────────────────────────────────────────

    def _do_show(self) -> None:
        """Compute position, place widget, start fade-in."""
        pos = self._calc_position()
        self.move(pos)
        self.setWindowOpacity(0.0)
        super().show()
        self._visible = True

        self._fade.stop()
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)
        self._fade.start()

    def hide(self) -> None:
        self._visible = False
        self._show_timer.stop()
        super().hide()

    def hideEvent(self, event: QEvent) -> None:
        self._visible = False
        self._show_timer.stop()
        super().hideEvent(event)

    # ── Positioning ────────────────────────────────────────────────

    def _calc_position(self) -> QPoint:
        """Return the global top-left position for the tooltip.

        Tries the requested placement first.  If the tooltip would
        extend beyond the available screen geometry, it flips to
        the opposite placement.
        """
        p = self._parent.mapToGlobal(QPoint(0, 0))
        pr = QRectF(float(p.x()), float(p.y()),
                    float(self._parent.width()), float(self._parent.height()))

        screen = QApplication.primaryScreen().availableGeometry()

        placements = [self._requested]
        flip = {"top": "bottom", "bottom": "top",
                "left": "right", "right": "left"}
        placements.append(flip[self._requested])

        for pl in placements:
            pos = self._pos_for(pl, pr)
            tr = QRectF(float(pos.x()), float(pos.y()),
                        float(self._total_w), float(self._total_h))
            if screen.contains(tr.toRect()):
                self._actual = pl
                return pos

        # Fallback — clamp to screen
        self._actual = self._requested
        pos = self._pos_for(self._requested, pr)
        return pos

    def _pos_for(self, placement: str, pr: QRectF) -> QPoint:
        """Return top-left widget position for a given placement."""
        cx = pr.center().x()
        cy = pr.center().y()
        ext = _ARROW_HALF - ARROW_OVERLAP

        # Calculate position based on placement
        if placement == "top":
            x = cx - self._total_w / 2
            y = pr.top() - GAP - self._content_h
        elif placement == "bottom":
            x = cx - self._total_w / 2
            y = pr.bottom() + GAP - ext
        elif placement == "left":
            x = pr.left() - GAP - self._content_w
            y = cy - self._total_h / 2
        else:  # right
            x = pr.right() + GAP - ext
            y = cy - self._total_h / 2

        return QPoint(int(x), int(y))

    def _reposition(self) -> None:
        if self._visible:
            self.move(self._calc_position())

    # ── Paint ──────────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        bubble_bg = (
            tm.alpha_of(tm.surface, 90) if tm.is_dark_theme()
            else tm.alpha_of(tm.white, 96)
        )
        # 浅色气泡在浅灰/白底窗口上使用统一的 12% 柔和细边
        bubble_border = (
            tm.alpha_of(tm.mid, 40) if tm.is_dark_theme()
            else tm.alpha_of(tm.text, 12)
        )
        text_color = tm.text

        ext = _ARROW_HALF - ARROW_OVERLAP
        cw = self._content_w
        ch = self._content_h

        # Bubble rect  /  arrow centre  (widget-local coords)
        if self._actual == "top":
            bubble = QRectF(0.0, 0.0, float(cw), float(ch))
            arrow_c = QPointF(float(cw) / 2, float(ch) - ARROW_OVERLAP)
        elif self._actual == "bottom":
            bubble = QRectF(0.0, float(ext), float(cw), float(ch))
            arrow_c = QPointF(float(cw) / 2, float(ext) + ARROW_OVERLAP)
        elif self._actual == "left":
            bubble = QRectF(0.0, 0.0, float(cw), float(ch))
            arrow_c = QPointF(float(cw) - ARROW_OVERLAP, float(ch) / 2)
        else:  # right
            bubble = QRectF(float(ext), 0.0, float(cw), float(ch))
            arrow_c = QPointF(float(ext) + ARROW_OVERLAP, float(ch) / 2)

        # ── Combined shape: rounded-rect bubble + rotated square ──
        path = QPainterPath()
        path.addRoundedRect(bubble, float(BORDER_RADIUS), float(BORDER_RADIUS))

        arrow_local = QPainterPath()
        hs = ARROW_SIZE / 2.0
        arrow_local.addRect(QRectF(-hs, -hs, float(ARROW_SIZE), float(ARROW_SIZE)))

        t = QTransform()
        t.translate(arrow_c.x(), arrow_c.y())
        t.rotate(45)
        path.addPath(t.map(arrow_local))

        # Fill + stroke
        painter.setPen(QPen(bubble_border, 1.0))
        painter.setBrush(bubble_bg)
        painter.drawPath(path)

        # ── Text ──────────────────────────────────────────────────
        if self._text:
            painter.setPen(text_color)
            painter.setFont(self._font)
            text_rect = QRectF(
                bubble.x() + PADDING_H,
                bubble.y() + PADDING_V,
                cw - PADDING_H * 2,
                ch - PADDING_V * 2,
            )
            painter.drawText(text_rect, Qt.AlignLeft | Qt.AlignVCenter,
                             self._text)


# ──────────────────────────────────────────────────────────────────────
# WinUI 3 全局 Hover Tooltip 实现
# ──────────────────────────────────────────────────────────────────────

def _normalize_tooltip_text(raw: str) -> str:
    """规范化 tooltip 文本；若包含常见 HTML 标签则提取纯文本。"""
    if not raw:
        return ""
    text = str(raw)
    if _HTML_TAG_RE.search(text):
        doc = QTextDocument()
        doc.setHtml(text)
        text = doc.toPlainText()
    return text.strip()


def _resolve_tooltip_font(target: Optional[QWidget] = None) -> QFont:
    """解析跟随应用全局字体的 tooltip 字体，统一为常规字重。"""
    app = QApplication.instance()
    font: Optional[QFont] = None
    if app is not None:
        global_font = getattr(app, "global_font", None)
        if isinstance(global_font, QFont) and global_font.pointSize() > 0:
            font = QFont(global_font)
        else:
            app_font = app.font()
            if app_font.pointSize() > 0:
                font = QFont(app_font)
    if font is None and target is not None:
        try:
            tf = target.font()
            if tf.pointSize() > 0:
                font = QFont(tf)
        except RuntimeError:
            pass
    if font is None:
        font = QFont("Microsoft YaHei UI", WINUI_FONT_SIZE)
    if font.pointSize() <= 0:
        font.setPointSize(WINUI_FONT_SIZE)
    font.setWeight(QFont.Normal)
    return font


def _available_screen_geometry(global_pos: QPoint) -> QRect:
    """返回包含 global_pos 的屏幕可用区域，兜底为主屏幕。"""
    screen = QApplication.screenAt(global_pos)
    if screen is None:
        screen = QApplication.primaryScreen()
    if screen is None:
        return QRect(0, 0, 1920, 1080)
    return screen.availableGeometry()


class WinUITooltipPopup(QWidget):
    """WinUI 3 风格无箭头圆角卡片 Tooltip 浮层（全局共享实例）。

    特性：
    - 无箭头圆角矩形 + 1px 细边框 + 预烘焙软阴影（``paint_utils.render_soft_shadow``）；
    - 所有配色在绘制时从 :data:`theme.tm` 现取，监听 ``theme_changed`` / ``colors_updated`` 实时刷新；
    - 支持多行自动换行与最大宽度约束；
    - 入场淡入 + 6px 微位移（140ms OutCubic），退场淡出（100ms OutCubic）。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setWindowFlags(Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TransparentForMouseEvents)

        self._text: str = ""
        self._font: QFont = _resolve_tooltip_font()
        self._shadow_pad: int = shadow_padding(WINUI_SHADOW_BLUR, WINUI_SHADOW_PAD)
        self._content_w: int = WINUI_MIN_WIDTH
        self._content_h: int = 24
        self._text_rect = QRectF()
        self._last_hidden_ts: float = 0.0
        self._hiding: bool = False
        self._target_pos: Optional[QPoint] = None
        self._slide_dir: int = -1  # -1: 从上方落入, +1: 从下方升起

        # 入场并行动画（透明 + 位移）
        self._enter_group = QParallelAnimationGroup(self)
        self._fade_in = QPropertyAnimation(self, b"windowOpacity", self._enter_group)
        self._fade_in.setDuration(WINUI_FADE_IN_DURATION)
        self._fade_in.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_in = QPropertyAnimation(self, b"pos", self._enter_group)
        self._slide_in.setDuration(WINUI_FADE_IN_DURATION)
        self._slide_in.setEasingCurve(QEasingCurve.OutCubic)
        self._enter_group.addAnimation(self._fade_in)
        self._enter_group.addAnimation(self._slide_in)

        # 退场动画（淡出）
        self._fade_out = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_out.setDuration(WINUI_FADE_OUT_DURATION)
        self._fade_out.setEasingCurve(QEasingCurve.OutCubic)
        self._fade_out.finished.connect(self._on_fade_out_finished)

        # 监听主题变化，实时刷新颜色
        self._theme_connected = False
        self._connect_theme_signals()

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
        if self.isVisible():
            self.update()

    # ── 尺寸与排版 ────────────────────────────────────────────────

    def content_size(self) -> tuple[int, int]:
        """返回不含阴影留白的气泡本体尺寸 ``(w, h)``。"""
        return self._content_w, self._content_h

    def shadow_pad(self) -> int:
        """返回透明阴影边距像素数。"""
        return self._shadow_pad

    def text(self) -> str:
        """返回当前显示的 tooltip 文本。"""
        return self._text

    def set_content(self, text: str, target: Optional[QWidget] = None) -> None:
        """设置文本并重新计算气泡及窗口尺寸。"""
        self._text = text
        self._font = _resolve_tooltip_font(target)
        fm = QFontMetrics(self._font)

        if text:
            wrap_rect = fm.boundingRect(
                QRect(0, 0, WINUI_MAX_WIDTH, 0),
                Qt.TextWordWrap | Qt.TextWrapAnywhere | Qt.AlignLeft,
                text,
            )
            text_w = min(max(wrap_rect.width() + 2, 1), WINUI_MAX_WIDTH)
            text_h = max(wrap_rect.height(), fm.height())
        else:
            text_w = 0
            text_h = fm.height()

        self._content_w = max(text_w + WINUI_PADDING_H * 2, WINUI_MIN_WIDTH)
        self._content_h = text_h + WINUI_PADDING_V * 2

        pad = self._shadow_pad
        total_w = self._content_w + pad * 2
        total_h = self._content_h + pad * 2 + WINUI_SHADOW_OFFSET_Y
        self._text_rect = QRectF(
            float(pad + WINUI_PADDING_H),
            float(pad + WINUI_PADDING_V),
            float(self._content_w - WINUI_PADDING_H * 2),
            float(self._content_h - WINUI_PADDING_V * 2),
        )
        self.setFixedSize(int(total_w), int(total_h))
        self.update()

    # ── 定位 ──────────────────────────────────────────────────────

    def calc_popup_pos(
        self,
        target: QWidget,
        cursor_global: QPoint,
    ) -> tuple[QPoint, int]:
        """根据智能混合策略计算气泡窗口左上角位置及微位移方向。

        - 小控件（宽 <= 120 且高 <= 48）：优先锚定在控件正下方居中，不足时翻转到正上方；
        - 大控件 / 列表视图：跟随鼠标指针右下方，不足时翻转到左侧 / 上方。

        Returns:
            ``(window_top_left, slide_dir)``，其中 ``slide_dir`` 为 ``-1``（从上向下落入）
            或 ``+1``（从下向上升起）。
        """
        pad = self._shadow_pad
        cw, ch = self._content_w, self._content_h
        is_item_view = isinstance(target, QAbstractItemView) or (
            isinstance(target.parentWidget(), QAbstractItemView)
            and target is target.parentWidget().viewport()
        )
        is_small = (
            not is_item_view
            and target.width() <= WINUI_SMALL_WIDGET_MAX_W
            and target.height() <= WINUI_SMALL_WIDGET_MAX_H
        )

        if is_small:
            top_left = target.mapToGlobal(QPoint(0, 0))
            tr = QRect(top_left.x(), top_left.y(), target.width(), target.height())
            screen = _available_screen_geometry(tr.center())

            bx = tr.center().x() - cw // 2
            by_below = tr.bottom() + WINUI_GAP
            by_above = tr.top() - WINUI_GAP - ch

            if by_below + ch <= screen.bottom():
                by = by_below
                slide_dir = -1
            elif by_above >= screen.top():
                by = by_above
                slide_dir = 1
            else:
                by = by_below
                slide_dir = -1
        else:
            screen = _available_screen_geometry(cursor_global)
            bx = cursor_global.x() + WINUI_CURSOR_OFFSET_X
            by = cursor_global.y() + WINUI_CURSOR_OFFSET_Y
            slide_dir = -1

            if bx + cw > screen.right():
                bx = cursor_global.x() - cw - WINUI_GAP
            if by + ch > screen.bottom():
                by = cursor_global.y() - ch - WINUI_GAP
                slide_dir = 1

        # 边界钳制（以气泡本体不超出 availableGeometry 为准）
        if bx + cw > screen.right():
            bx = screen.right() - cw
        if bx < screen.left():
            bx = screen.left()
        if by + ch > screen.bottom():
            by = screen.bottom() - ch
        if by < screen.top():
            by = screen.top()

        return QPoint(int(bx - pad), int(by - pad)), slide_dir

    # ── 动画显隐 ──────────────────────────────────────────────────

    def show_at(self, target_pos: QPoint, slide_dir: int = -1, *, animate: bool = True) -> None:
        """在指定位置显示气泡并播放入场动画。"""
        self._fade_out.stop()
        self._enter_group.stop()
        self._hiding = False
        self._target_pos = QPoint(target_pos)
        self._slide_dir = slide_dir

        if not animate:
            self.move(target_pos)
            self.setWindowOpacity(1.0)
            super().show()
            self.raise_()
            return

        start_pos = QPoint(target_pos.x(), target_pos.y() + slide_dir * WINUI_SLIDE_OFFSET)
        start_opacity = self.windowOpacity() if self.isVisible() else 0.0

        self.move(start_pos)
        self.setWindowOpacity(start_opacity)
        if not self.isVisible():
            super().show()
        self.raise_()

        self._fade_in.setStartValue(start_opacity)
        self._fade_in.setEndValue(1.0)
        self._slide_in.setStartValue(start_pos)
        self._slide_in.setEndValue(target_pos)
        self._enter_group.start()

    def hide_animated(self) -> None:
        """播放淡出动画后隐藏气泡。"""
        if not self.isVisible() or self._hiding:
            return
        self._enter_group.stop()
        self._hiding = True
        self._fade_out.stop()
        self._fade_out.setStartValue(max(0.0, self.windowOpacity()))
        self._fade_out.setEndValue(0.0)
        self._fade_out.start()

    def hide_immediate(self) -> None:
        """立即停止动画并隐藏气泡。"""
        was_visible = self.isVisible()
        self._enter_group.stop()
        self._fade_out.stop()
        self._hiding = False
        if was_visible:
            self._last_hidden_ts = time.monotonic()
        super().hide()

    def _on_fade_out_finished(self) -> None:
        if not self._hiding:
            return
        self._hiding = False
        self._last_hidden_ts = time.monotonic()
        super().hide()

    def recently_hidden(self, grace_ms: int = WINUI_SWITCH_GRACE_MS) -> bool:
        """判断是否刚隐藏不久（用于相邻控件快切）。"""
        if self._last_hidden_ts <= 0.0:
            return False
        return (time.monotonic() - self._last_hidden_ts) * 1000.0 <= grace_ms

    def cleanup(self) -> None:
        """断开主题信号并隐藏。"""
        self._disconnect_theme_signals()
        self.hide_immediate()

    # ── 绘制 ──────────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802 (Qt override)
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        pad = self._shadow_pad
        cw = self._content_w
        ch = self._content_h
        is_dark = tm.is_dark_theme()

        # 1) 预烘焙软阴影（无 QGraphicsDropShadowEffect）
        shadow_color = (
            tm.with_alpha(tm.black, 95)
            if is_dark
            else tm.with_alpha(tm.black, 36)
        )
        shadow_pm = render_soft_shadow(
            cw,
            ch,
            WINUI_BORDER_RADIUS,
            WINUI_SHADOW_BLUR,
            shadow_color,
            WINUI_SHADOW_PAD,
        )
        if not shadow_pm.isNull():
            pad_eff = (shadow_pm.width() - cw) // 2
            painter.drawPixmap(
                pad - pad_eff,
                pad - pad_eff + WINUI_SHADOW_OFFSET_Y,
                shadow_pm,
            )

        # 2) WinUI 3 圆角卡片主体 + 1px 细边框
        bubble = QRectF(float(pad), float(pad), float(cw), float(ch))
        if is_dark:
            bubble_bg = tm.alpha_of(tm.surface, 95)
            bubble_border = tm.alpha_of(tm.mid, 45)
        else:
            bubble_bg = tm.alpha_of(tm.white, 96)
            bubble_border = tm.alpha_of(tm.text, 12)

        painter.setPen(QPen(bubble_border, 1.0))
        painter.setBrush(bubble_bg)
        painter.drawRoundedRect(
            bubble.adjusted(0.5, 0.5, -0.5, -0.5),
            float(WINUI_BORDER_RADIUS),
            float(WINUI_BORDER_RADIUS),
        )

        # 3) 文本绘制（自动换行）
        if self._text:
            painter.setPen(tm.text)
            painter.setFont(self._font)
            painter.drawText(
                self._text_rect,
                Qt.TextWordWrap | Qt.TextWrapAnywhere | Qt.AlignLeft | Qt.AlignVCenter,
                self._text,
            )


class GlobalTooltipManager(QObject):
    """应用级 WinUI 3 Hover Tooltip 拦截与调度管理器。

    通过安装在 ``QApplication`` 上的事件过滤器拦截 ``QEvent.ToolTip``，
    无缝接管全项目既有 ``widget.setToolTip(...)`` 与 ``QAbstractItemView`` 的
    ``Qt.ToolTipRole`` 提示，不破坏任何原有 ``toolTip()`` 读取语义或自定义
    ``delegate.helpEvent`` 处理逻辑。
    """

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self._popup: Optional[WinUITooltipPopup] = None
        self._target_ref: Optional[weakref.ReferenceType[QWidget]] = None
        self._pending_text: str = ""
        self._pending_cursor: QPoint = QPoint()
        self._shown_text: str = ""
        self._shown_ref: Optional[weakref.ReferenceType[QWidget]] = None
        self._installed: bool = False

        self._show_timer = QTimer(self)
        self._show_timer.setSingleShot(True)
        self._show_timer.timeout.connect(self._on_show_timeout)

        try:
            app.applicationStateChanged.connect(self._on_app_state_changed)
        except Exception:
            pass

    @property
    def popup(self) -> WinUITooltipPopup:
        """延迟创建并返回共享气泡浮层实例。"""
        if self._popup is None:
            self._popup = WinUITooltipPopup()
        return self._popup

    def install(self) -> None:
        """安装应用级事件过滤器（幂等）。"""
        if self._installed:
            return
        self._app.installEventFilter(self)
        self._installed = True

    def uninstall(self) -> None:
        """卸载事件过滤器并清理气泡资源。"""
        self._show_timer.stop()
        if self._installed:
            try:
                self._app.removeEventFilter(self)
            except RuntimeError:
                pass
            self._installed = False
        try:
            self._app.applicationStateChanged.disconnect(self._on_app_state_changed)
        except Exception:
            pass
        if self._popup is not None:
            self._popup.cleanup()
            self._popup.deleteLater()
            self._popup = None
        self._target_ref = None
        self._shown_ref = None
        self._pending_text = ""
        self._shown_text = ""

    def _get_target(self, ref: Optional[weakref.ReferenceType[QWidget]]) -> Optional[QWidget]:
        if ref is None:
            return None
        widget = ref()
        if widget is None:
            return None
        try:
            # 探测底层 C++ 对象是否仍有效
            _ = widget.isVisible()
        except RuntimeError:
            return None
        return widget

    def _extract_tooltip_text(self, widget: QWidget, event: QHelpEvent) -> str:
        """从控件、``QMenu`` 菜单项或 ``QAbstractItemView`` 当前索引中提取 tooltip 文本。"""
        if isinstance(widget, QMenu):
            action = widget.actionAt(event.pos())
            if action is not None:
                return _normalize_tooltip_text(action.toolTip())
            return ""
        parent = widget.parentWidget()
        if isinstance(parent, QAbstractItemView) and widget is parent.viewport():
            index = parent.indexAt(event.pos())
            if index.isValid():
                role_data = index.data(Qt.ToolTipRole)
                if role_data:
                    return _normalize_tooltip_text(str(role_data))
        return _normalize_tooltip_text(widget.toolTip())

    def _is_native_opt_out(self, widget: QWidget) -> bool:
        """检查控件是否显式标记跳过全局 WinUI 3 Tooltip。"""
        try:
            if widget.property(NATIVE_TOOLTIP_PROPERTY):
                return True
            parent = widget.parentWidget()
            if isinstance(parent, QAbstractItemView) and widget is parent.viewport():
                if parent.property(NATIVE_TOOLTIP_PROPERTY):
                    return True
        except RuntimeError:
            return True
        return False

    def _on_app_state_changed(self, state: Qt.ApplicationState) -> None:
        if state != Qt.ApplicationActive:
            self._cancel_and_hide(immediate=True)

    def _cancel_and_hide(self, *, immediate: bool = False) -> None:
        self._show_timer.stop()
        self._pending_text = ""
        self._target_ref = None
        if self._popup is not None:
            if immediate:
                self._popup.hide_immediate()
            else:
                self._popup.hide_animated()
        self._shown_ref = None
        self._shown_text = ""

    def _on_show_timeout(self) -> None:
        target = self._get_target(self._target_ref)
        text = self._pending_text
        if target is None or not text:
            self._cancel_and_hide(immediate=False)
            return
        if not target.isVisible():
            self._cancel_and_hide(immediate=True)
            return

        popup = self.popup
        popup.set_content(text, target)
        pos, slide_dir = popup.calc_popup_pos(target, self._pending_cursor)
        popup.show_at(pos, slide_dir, animate=True)
        self._shown_ref = self._target_ref
        self._shown_text = text

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        etype = event.type()

        if etype == QEvent.ToolTip:
            if not isinstance(obj, QWidget) or not isinstance(event, QHelpEvent):
                return False
            if self._popup is not None and obj is self._popup:
                return False
            if obj.windowFlags() & Qt.ToolTip:
                return False
            if self._is_native_opt_out(obj):
                return False

            text = self._extract_tooltip_text(obj, event)
            if not text:
                if self._get_target(self._shown_ref) is obj:
                    self._cancel_and_hide(immediate=False)
                return True

            # 已在当前控件显示相同文本时跳过重复启动
            if (
                self._popup is not None
                and self._popup.isVisible()
                and not self._popup._hiding
                and self._get_target(self._shown_ref) is obj
                and self._shown_text == text
            ):
                event.accept()
                return True

            try:
                self._target_ref = weakref.ref(obj)
            except TypeError:
                return False

            self._pending_text = text
            self._pending_cursor = event.globalPos()

            # 若刚刚隐藏或正在切换相邻控件，使用短延迟消除迟滞感
            quick_switch = (
                self._popup is not None
                and (self._popup.isVisible() or self._popup.recently_hidden())
            )
            delay = WINUI_SWITCH_DELAY if quick_switch else WINUI_SHOW_DELAY
            self._show_timer.start(delay)
            event.accept()
            return True

        # 以下交互/生命周期事件负责取消挂起或隐藏当前气泡
        if etype in (
            QEvent.MouseButtonPress,
            QEvent.MouseButtonDblClick,
            QEvent.Wheel,
            QEvent.KeyPress,
            QEvent.ContextMenu,
        ):
            if self._show_timer.isActive() or (
                self._popup is not None and self._popup.isVisible()
            ):
                self._cancel_and_hide(immediate=False)
            return False

        if etype == QEvent.WindowDeactivate:
            self._cancel_and_hide(immediate=True)
            return False

        if etype == QEvent.MouseMove and isinstance(obj, QMenu):
            if self._get_target(self._shown_ref) is obj or self._get_target(self._target_ref) is obj:
                action = obj.actionAt(event.position().toPoint()) if hasattr(event, "position") else obj.actionAt(event.pos())
                act_tip = _normalize_tooltip_text(action.toolTip()) if action is not None else ""
                if act_tip != (self._shown_text or self._pending_text):
                    self._cancel_and_hide(immediate=False)
            return False

        if etype in (QEvent.Leave, QEvent.Hide, QEvent.Destroy):
            if self._get_target(self._target_ref) is obj or self._get_target(self._shown_ref) is obj:
                self._cancel_and_hide(immediate=(etype != QEvent.Leave))
            return False

        if etype == QEvent.ToolTipChange:
            if isinstance(obj, QWidget) and self._get_target(self._shown_ref) is obj:
                new_text = _normalize_tooltip_text(obj.toolTip())
                if not new_text:
                    self._cancel_and_hide(immediate=False)
                elif new_text != self._shown_text and self._popup is not None and self._popup.isVisible():
                    self._shown_text = new_text
                    self._pending_text = new_text
                    self._popup.set_content(new_text, obj)
                    pos, _ = self._popup.calc_popup_pos(obj, self._pending_cursor)
                    self._popup.move(pos)
            return False

        return False


_global_tooltip_manager: Optional[GlobalTooltipManager] = None


def install_global_tooltip(app: Optional[QApplication] = None) -> Optional[GlobalTooltipManager]:
    """为应用安装 WinUI 3 全局 Hover Tooltip 管理器（幂等）。

    Args:
        app: 目标 ``QApplication``；为空时自动取 ``QApplication.instance()``。

    Returns:
        已安装的 :class:`GlobalTooltipManager` 实例；若无可用应用实例则返回 ``None``。
    """
    global _global_tooltip_manager
    target_app = app if app is not None else QApplication.instance()
    if target_app is None:
        return None
    if _global_tooltip_manager is not None:
        if _global_tooltip_manager._app is target_app:
            _global_tooltip_manager.install()
            return _global_tooltip_manager
        _global_tooltip_manager.uninstall()
    manager = GlobalTooltipManager(target_app)
    manager.install()
    _global_tooltip_manager = manager
    return manager


def uninstall_global_tooltip() -> None:
    """卸载并释放全局 WinUI 3 Hover Tooltip 管理器。"""
    global _global_tooltip_manager
    if _global_tooltip_manager is not None:
        _global_tooltip_manager.uninstall()
        _global_tooltip_manager = None


def get_global_tooltip_manager() -> Optional[GlobalTooltipManager]:
    """返回当前已安装的全局 tooltip 管理器实例（未安装时为 ``None``）。"""
    return _global_tooltip_manager
