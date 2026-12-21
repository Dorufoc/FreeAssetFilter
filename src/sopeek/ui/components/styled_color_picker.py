"""WinUI 3 风格颜色选择器组件（StyledColorPicker / _ColorPanel）。

积极复用项目现有的 Styled 系列组件（``StyledLineEdit`` / ``StyledSegmented`` /
``StyledIconButton`` / ``StyledDivider``）与共享绘制/动效原语（``paint_utils`` /
``icon_utils`` / ``styled_button``），提供符合 Windows 11 WinUI 3 设计语言与
Sopeek 视觉体系的颜色选择体验：
  - 预烘焙软阴影 + 12px 圆角高程浮层卡片 + 1px 细腻描边（深浅主题自适应）
  - 2D 饱和度/明度色板（边缘留白防裁切、悬停/拖拽微缩放光环）+ 纵向实时/原色对比预览条
  - WinUI 3 色相/透明度滑动条（悬停扩张、按压缩小的实心色点手柄 + 滚轮微调）
  - 复用 ``StyledLineEdit`` 的 Hex 输入 + ``StyledIconButton`` 一键复制 + ``StyledSegmented`` RGB/HSV 切换
  - 基于 ``StyledLineEdit`` 派生的通道数值框，支持键盘编辑、方向键与滚轮步进
  - 复用 ``StyledDivider`` 分隔 + 2×8 Fluent 推荐色板网格（悬停缩放 + 选中对勾 + 中文提示）
  - 多屏安全钳制、自动方向翻转与淡入微位移/退场可逆动画，遵循全局动画开关
"""

from __future__ import annotations

from colorsys import hsv_to_rgb, rgb_to_hsv
from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    Property,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QIntValidator,
    QKeyEvent,
    QLinearGradient,
    QMouseEvent,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
    QPixmap,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QVBoxLayout,
    QWidget,
)

from sopeek.ui.components.icon_utils import render_icon
from sopeek.ui.components.paint_utils import (
    draw_checkmark,
    render_soft_shadow,
    shadow_padding,
)
from sopeek.ui.components.styled_button import (
    compute_press_inset,
    lerp_color,
    lerp_float,
)
from sopeek.ui.components.styled_divider import StyledDivider
from sopeek.ui.components.styled_icon_button import StyledIconButton
from sopeek.ui.components.styled_lineedit import StyledLineEdit, styled_font
from sopeek.ui.components.styled_segmented import StyledSegmented
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.animation_settings import is_animation_enabled
from theme import tm

# ── WinUI 3 设计常量（严格 4px/8px 栅格） ───────────────────────────────
FONT_FAMILY = "Microsoft YaHei UI"

PANEL_RADIUS = 12
PANEL_PAD_X = 16
PANEL_PAD_Y = 14
CONTENT_WIDTH = 280           # 内容列净宽：所有分区严格对齐 280px

SPECTRUM_WIDTH = 236          # 236 + 10 + 34 = 280px
SPECTRUM_HEIGHT = 176
SPECTRUM_RADIUS = 8
SPECTRUM_EDGE_PAD = 8.0       # 渐变起止内缩，确保四角可精准命中且取色环永不裁切
PREVIEW_BAR_WIDTH = 34
SPECTRUM_PREVIEW_GAP = 10

SLIDER_HEIGHT = 24
SLIDER_TRACK_HEIGHT = 12
SLIDER_THUMB_OUTER_R = 9.0
SLIDER_THUMB_PAD = 10.0

SWATCH_SIZE = 28              # 8 * 28 + 7 * 8 = 280px
SWATCH_GAP = 8
SWATCH_RADIUS = 6
SWATCH_COLUMNS = 8

SHADOW_BLUR = 20
SHADOW_OFFSET_Y = 5
SHADOW_PAD = 10

ENTER_DURATION = 170
EXIT_DURATION = 120
ENTER_SLIDE_OFFSET = 8
EXIT_SLIDE_OFFSET = 4
SCREEN_EDGE_MARGIN = 8

# 精选 Windows 11 / Fluent Design 主题色板（2 行 × 8 列 = 16 色）
PRESET_SWATCHES: list[tuple[str, str]] = [
    ("#0078D4", "Fluent 蓝"),
    ("#007AFF", "活力蓝"),
    ("#2B88D8", "天际蓝"),
    ("#0099BC", "青碧"),
    ("#00B294", "薄荷青"),
    ("#07C160", "翡翠绿"),
    ("#107C10", "森林绿"),
    ("#4F6BED", "靛青"),
    ("#744DA9", "薰衣紫"),
    ("#881798", "兰花紫"),
    ("#E3008C", "洋红"),
    ("#E74856", "珊瑚红"),
    ("#DD5940", "热情红"),
    ("#F7630C", "日落橙"),
    ("#FFB900", "琥珀金"),
    ("#69797E", "石板灰"),
]
PRESET_COLORS: list[str] = [hex_code for hex_code, _ in PRESET_SWATCHES]

# 棋盘格缓存：(tile_size, is_dark) -> QPixmap
_CHECKER_CACHE: dict[tuple[int, bool], QPixmap] = {}


def BG_INPUT() -> QColor:
    """延迟读取主题输入底色（兼容旧符号引用）。"""
    return tm.fill


def _font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """复用 ``styled_font`` 像素字号口径并设置字重与抗锯齿。"""
    font = styled_font(pixel_size)
    font.setWeight(weight)
    font.setStyleStrategy(QFont.StyleStrategy.PreferAntialias)
    return font


def _hex_from_rgba(
    r: int,
    g: int,
    b: int,
    a: int = 255,
    *,
    include_alpha: bool = True,
) -> str:
    """将 RGBA 分量格式化为大写十六进制色值。"""
    r = max(0, min(255, int(r)))
    g = max(0, min(255, int(g)))
    b = max(0, min(255, int(b)))
    a = max(0, min(255, int(a)))
    if include_alpha and a < 255:
        return f"#{r:02X}{g:02X}{b:02X}{a:02X}"
    return f"#{r:02X}{g:02X}{b:02X}"


def _try_rgba_from_hex(hex_str: str) -> Optional[tuple[int, int, int, int]]:
    """尝试解析 #RGB / #RRGGBB / #RRGGBBAA，非法格式返回 None。"""
    if not isinstance(hex_str, str):
        return None
    h = hex_str.strip().lstrip("#")
    if len(h) == 3:
        h = "".join(c * 2 for c in h)
    if len(h) not in (6, 8):
        return None
    try:
        r = int(h[0:2], 16)
        g = int(h[2:4], 16)
        b = int(h[4:6], 16)
        a = int(h[6:8], 16) if len(h) == 8 else 255
    except ValueError:
        return None
    return (r, g, b, a)


def _rgba_from_hex(hex_str: str) -> tuple[int, int, int, int]:
    """解析十六进制色值，非法时回退纯白（保留历史兼容行为）。"""
    parsed = _try_rgba_from_hex(hex_str)
    if parsed is not None:
        return parsed
    return (255, 255, 255, 255)


def _checker_pixmap(size: int = 6, is_dark: Optional[bool] = None) -> QPixmap:
    """获取按主题自适应的透明背景棋盘格纹理（带缓存）。"""
    dark = tm.is_dark_theme() if is_dark is None else bool(is_dark)
    key = (int(size), dark)
    cached = _CHECKER_CACHE.get(key)
    if cached is not None:
        return cached
    pm = QPixmap(size * 2, size * 2)
    c_a = QColor("#363636") if dark else QColor("#E2E2E2")
    c_b = QColor("#282828") if dark else QColor("#FFFFFF")
    pm.fill(c_a)
    painter = QPainter(pm)
    try:
        painter.fillRect(0, 0, size, size, c_b)
        painter.fillRect(size, size, size, size, c_b)
    finally:
        painter.end()
    _CHECKER_CACHE[key] = pm
    return pm


def _subtle_rim_color() -> QColor:
    """色块/色板内部 1px 微弱内描边色，防止极亮或极暗色与卡片底融为一体。"""
    if tm.is_dark_theme():
        return tm.alpha_of(tm.white, 16)
    return tm.alpha_of(tm.black, 14)


def _draw_winui_slider_thumb(
    painter: QPainter,
    cx: float,
    cy: float,
    inner_color: QColor,
    hover_progress: float,
    press_progress: float,
    *,
    is_dark: bool,
) -> None:
    """绘制 WinUI 3 Fluent 滑动条手柄（柔和外影 + 外环 + 动效实心色点）。"""
    outer_r = SLIDER_THUMB_OUTER_R
    shadow_alpha = 88 if is_dark else 52
    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(QColor(0, 0, 0, shadow_alpha))
    painter.drawEllipse(QPointF(cx, cy + 1.0), outer_r + 0.6, outer_r + 0.6)

    # 外环底盘（与 WinUI 3 ColorPickerSlider 及上方 2D 取色环保持一致的洁白高对比环）
    ring_bg = QColor("#F5F5F5") if is_dark else QColor("#FFFFFF")
    ring_border = QColor(0, 0, 0, 58) if is_dark else QColor(0, 0, 0, 36)
    painter.setBrush(ring_bg)
    painter.setPen(QPen(ring_border, 1.0))
    painter.drawEllipse(QPointF(cx, cy), outer_r, outer_r)

    # WinUI 3 标志性内圆动效：悬停放大、按压缩小
    rest_r = 4.9
    hover_r = 6.1
    press_r = 3.8
    r_hovered = lerp_float(rest_r, hover_r, hover_progress)
    inner_r = lerp_float(r_hovered, press_r, press_progress)

    if inner_color.alpha() < 255:
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#282828") if is_dark else QColor("#E4E4E4"))
        painter.drawEllipse(QPointF(cx, cy), inner_r, inner_r)

    painter.setPen(Qt.PenStyle.NoPen)
    painter.setBrush(inner_color)
    painter.drawEllipse(QPointF(cx, cy), inner_r, inner_r)


# ── 基于 StyledLineEdit 复用的紧凑整数通道输入框 ─────────────────────────

class _ChannelInput(StyledLineEdit):
    """复用 ``StyledLineEdit`` 的紧凑整数通道输入（支持键盘输入、↑↓ 键与滚轮步进）。

    样式、主题实时同步与报错态完全继承自 ``StyledLineEdit``，仅叠加整数校验与
    步进交互，避免重复编写输入框 QSS。
    """

    valueChanged = Signal(int)  # noqa: N815 - 对齐 QSpinBox 信号签名

    def __init__(
        self,
        minimum: int = 0,
        maximum: int = 255,
        value: int = 255,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(text=str(value), size="sm", parent=parent)
        self._min = int(minimum)
        self._max = int(maximum)
        self._value = max(self._min, min(self._max, int(value)))
        self._validator = QIntValidator(self._min, self._max, self)
        self.setValidator(self._validator)
        self.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.setTextMargins(4, 2, 4, 2)
        self.setText(str(self._value))

        self.textEdited.connect(self._on_text_edited)
        self.editingFinished.connect(self._on_editing_finished)

    def value(self) -> int:
        return self._value

    def setValue(self, value: int) -> None:  # noqa: N802 - 对齐 QSpinBox 方法签名
        clamped = max(self._min, min(self._max, int(value)))
        changed = clamped != self._value
        self._value = clamped
        if not self.hasFocus():
            self.setText(str(clamped))
        elif self.text() != str(clamped):
            self.setText(str(clamped))
        if changed and not self.signalsBlocked():
            self.valueChanged.emit(clamped)

    def setRange(self, minimum: int, maximum: int) -> None:  # noqa: N802
        self._min = int(minimum)
        self._max = int(maximum)
        self._validator.setRange(self._min, self._max)
        if self._value < self._min or self._value > self._max:
            self.setValue(self._value)

    def _step_by(self, delta: int) -> None:
        new_val = max(self._min, min(self._max, self._value + int(delta)))
        if new_val != self._value:
            self._value = new_val
            self.setText(str(new_val))
            self.valueChanged.emit(new_val)

    def _on_text_edited(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            return
        try:
            parsed = int(stripped)
        except ValueError:
            return
        clamped = max(self._min, min(self._max, parsed))
        if clamped != self._value:
            self._value = clamped
            self.valueChanged.emit(clamped)

    def _on_editing_finished(self) -> None:
        stripped = self.text().strip()
        if not stripped:
            self.setText(str(self._value))
            return
        try:
            parsed = int(stripped)
        except ValueError:
            self.setText(str(self._value))
            return
        clamped = max(self._min, min(self._max, parsed))
        self.setText(str(clamped))
        if clamped != self._value:
            self._value = clamped
            self.valueChanged.emit(clamped)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        step = 10 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
        if event.key() == Qt.Key.Key_Up:
            self._step_by(step)
            event.accept()
            return
        if event.key() == Qt.Key.Key_Down:
            self._step_by(-step)
            event.accept()
            return
        super().keyPressEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta != 0:
            step = 5 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 1
            self._step_by(step if delta > 0 else -step)
            event.accept()
            return
        super().wheelEvent(event)


# ── 2D 饱和度 / 明度取色板 ───────────────────────────────────────────────

class _SatValWidget(QWidget):
    """2D 饱和度/明度色板：X 轴为饱和度（左白→右纯色），Y 轴为明度（上亮→下黑）。"""

    sat_val_changed = Signal(int, int)  # saturation 0-255, value 0-255

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(SPECTRUM_WIDTH, SPECTRUM_HEIGHT)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        self._hue: float = 211.0
        self._saturation: int = 255
        self._value: int = 255
        self._dragging: bool = False
        self._hover_progress: float = 0.0
        self._press_progress: float = 0.0
        self._spectrum_cache: Optional[QPixmap] = None
        self._spectrum_cache_key: Optional[tuple[int, int, int]] = None

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(120)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(value)))
        self.update()

    def _animate_prop(
        self, anim: QPropertyAnimation, current: float, target: float
    ) -> None:
        anim.stop()
        if not is_animation_enabled("hover", True):
            if anim is self._hover_anim:
                self._hover_progress = target
            else:
                self._press_progress = target
            self.update()
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def set_hue(self, hue: float) -> None:
        self._hue = float(hue) % 360.0
        self.update()

    def set_sat_val(self, sat: int, val: int) -> None:
        self._saturation = max(0, min(255, int(sat)))
        self._value = max(0, min(255, int(val)))
        self.update()

    def set_color(self, hue: float, sat: int, val: int) -> None:
        self._hue = float(hue) % 360.0
        self._saturation = max(0, min(255, int(sat)))
        self._value = max(0, min(255, int(val)))
        self.update()

    def cursor_pos(self) -> tuple[float, float]:
        """返回当前取色点在控件坐标系中的中心位置 (x, y)。"""
        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            return (0.0, 0.0)
        pad = SPECTRUM_EDGE_PAD
        span_w = max(1.0, w - pad * 2.0)
        span_h = max(1.0, h - pad * 2.0)
        x = pad + (self._saturation / 255.0) * span_w
        y = pad + (1.0 - self._value / 255.0) * span_h
        return (x, y)

    def _pos_to_sat_val(self, pos: QPointF) -> tuple[int, int]:
        w, h = float(self.width()), float(self.height())
        if w <= 0 or h <= 0:
            return (0, 0)
        pad = SPECTRUM_EDGE_PAD
        span_w = max(1.0, w - pad * 2.0)
        span_h = max(1.0, h - pad * 2.0)
        norm_x = max(0.0, min(1.0, (pos.x() - pad) / span_w))
        norm_y = max(0.0, min(1.0, 1.0 - (pos.y() - pad) / span_h))
        return (int(round(norm_x * 255.0)), int(round(norm_y * 255.0)))

    def _get_spectrum_pixmap(self, w: int, h: int) -> QPixmap:
        """按 (色相, 宽, 高) 缓存 2D 色板位图：消除圆角抗锯齿渗色并加速拖拽重绘。"""
        hue_key = int(round(self._hue * 10.0))
        key = (hue_key, w, h)
        if self._spectrum_cache is not None and self._spectrum_cache_key == key:
            return self._spectrum_cache
        pm = QPixmap(w, h)
        p = QPainter(pm)
        try:
            pad = SPECTRUM_EDGE_PAD
            hue_color = QColor.fromHsvF(self._hue / 360.0, 1.0, 1.0)
            p.fillRect(0, 0, w, h, hue_color)

            w_grad = QLinearGradient(pad, 0.0, float(w) - pad, 0.0)
            w_grad.setColorAt(0.0, QColor(255, 255, 255, 255))
            w_grad.setColorAt(1.0, QColor(255, 255, 255, 0))
            p.fillRect(0, 0, w, h, w_grad)

            b_grad = QLinearGradient(0.0, pad, 0.0, float(h) - pad)
            b_grad.setColorAt(0.0, QColor(0, 0, 0, 0))
            b_grad.setColorAt(1.0, QColor(0, 0, 0, 255))
            p.fillRect(0, 0, w, h, b_grad)
        finally:
            p.end()
        self._spectrum_cache = pm
        self._spectrum_cache_key = key
        return pm

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        iw, ih = self.width(), self.height()
        w, h = float(iw), float(ih)

        clip_path = QPainterPath()
        clip_path.addRoundedRect(
            QRectF(0.0, 0.0, w, h), SPECTRUM_RADIUS, SPECTRUM_RADIUS
        )
        painter.save()
        painter.setClipPath(clip_path)
        painter.drawPixmap(0, 0, self._get_spectrum_pixmap(iw, ih))
        painter.restore()

        # 4) 细腻 1px 内描边
        painter.setPen(QPen(_subtle_rim_color(), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(0.5, 0.5, w - 1.0, h - 1.0),
            SPECTRUM_RADIUS,
            SPECTRUM_RADIUS,
        )

        # 5) WinUI 3 取色圆环（含当前选色实心内点 + 柔和投影）
        cx, cy = self.cursor_pos()
        radius = 6.5 + 0.9 * self._hover_progress + 1.3 * self._press_progress
        picked = QColor.fromHsvF(
            self._hue / 360.0,
            self._saturation / 255.0,
            self._value / 255.0,
        )
        painter.setPen(QPen(QColor(0, 0, 0, 105), 2.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawEllipse(QPointF(cx, cy + 0.5), radius + 0.8, radius + 0.8)

        painter.setBrush(picked)
        painter.setPen(QPen(QColor("#FFFFFF"), 2.2))
        painter.drawEllipse(QPointF(cx, cy), radius, radius)

        if picked.lightness() > 210:
            painter.setPen(QPen(QColor(0, 0, 0, 55), 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawEllipse(
                QPointF(cx, cy),
                max(1.0, radius - 1.4),
                max(1.0, radius - 1.4),
            )

        painter.end()

    def enterEvent(self, event: QEvent) -> None:  # noqa: N802
        self._animate_prop(self._hover_anim, self._hover_progress, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        if not self._dragging:
            self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._animate_prop(self._press_anim, self._press_progress, 1.0)
            sat, val = self._pos_to_sat_val(event.position())
            self._saturation = sat
            self._value = val
            self.update()
            self.sat_val_changed.emit(sat, val)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            sat, val = self._pos_to_sat_val(event.position())
            if sat != self._saturation or val != self._value:
                self._saturation = sat
                self._value = val
                self.update()
                self.sat_val_changed.emit(sat, val)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._animate_prop(self._press_anim, self._press_progress, 0.0)
            if not self.rect().contains(event.position().toPoint()):
                self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
            event.accept()
            return
        super().mouseReleaseEvent(event)


# ── WinUI 3 纵向颜色预览与原色对比条 ─────────────────────────────────────

class _ColorPreviewBar(QWidget):
    """WinUI 3 纵向色块预览条（上半当前色，下半原始色，点击下半可一键还原）。"""

    revert_requested = Signal()

    _SPLIT_RATIO = 0.66

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(PREVIEW_BAR_WIDTH, SPECTRUM_HEIGHT)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        self._current_color = QColor(tm.accent)
        self._initial_color = QColor(tm.accent)
        self._revert_hovered = False
        self._revert_hover_progress = 0.0

        self._revert_anim = QPropertyAnimation(self, b"revert_hover_progress", self)
        self._revert_anim.setDuration(140)
        self._revert_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._update_tooltip()

    @Property(float)
    def revert_hover_progress(self) -> float:
        return self._revert_hover_progress

    @revert_hover_progress.setter
    def revert_hover_progress(self, value: float) -> None:
        self._revert_hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    def _has_diff(self) -> bool:
        return self._current_color.rgba() != self._initial_color.rgba()

    def set_color(self, color: QColor) -> None:
        self._current_color = QColor(color)
        if not self._has_diff() and self._revert_hovered:
            self._set_revert_hover(False)
        self._update_tooltip()
        self.update()

    def set_initial_color(self, color: QColor) -> None:
        self._initial_color = QColor(color)
        if not self._has_diff() and self._revert_hovered:
            self._set_revert_hover(False)
        self._update_tooltip()
        self.update()

    def _split_y(self) -> float:
        return float(self.height()) * self._SPLIT_RATIO

    def _set_revert_hover(self, hovered: bool) -> None:
        if hovered == self._revert_hovered:
            return
        self._revert_hovered = hovered
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if hovered
            else Qt.CursorShape.ArrowCursor
        )
        target = 1.0 if hovered else 0.0
        self._revert_anim.stop()
        if not is_animation_enabled("hover", True):
            self._revert_hover_progress = target
            self.update()
        else:
            self._revert_anim.setStartValue(self._revert_hover_progress)
            self._revert_anim.setEndValue(target)
            self._revert_anim.start()
        self._update_tooltip()

    def _update_tooltip(self) -> None:
        cur_hex = _hex_from_rgba(
            self._current_color.red(),
            self._current_color.green(),
            self._current_color.blue(),
            self._current_color.alpha(),
        )
        if self._has_diff() and self._revert_hovered:
            init_hex = _hex_from_rgba(
                self._initial_color.red(),
                self._initial_color.green(),
                self._initial_color.blue(),
                self._initial_color.alpha(),
            )
            self.setToolTip(f"点击还原原始颜色 ({init_hex})")
        else:
            self.setToolTip(f"当前颜色 ({cur_hex})")

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0.0, 0.0, w, h), SPECTRUM_RADIUS, SPECTRUM_RADIUS)

        painter.save()
        painter.setClipPath(clip)

        if self._current_color.alpha() < 255 or self._initial_color.alpha() < 255:
            painter.fillRect(self.rect(), QBrush(_checker_pixmap(6)))

        if not self._has_diff():
            painter.fillRect(self.rect(), self._current_color)
        else:
            split_y = self._split_y()
            painter.fillRect(QRectF(0.0, 0.0, w, split_y), self._current_color)
            bottom_rect = QRectF(0.0, split_y, w, h - split_y)
            painter.fillRect(bottom_rect, self._initial_color)

            painter.setPen(QPen(QColor(255, 255, 255, 95), 1.0))
            painter.drawLine(QPointF(0.0, split_y), QPointF(w, split_y))

            if self._revert_hover_progress > 0.01:
                veil = QColor(0, 0, 0, int(36 * self._revert_hover_progress))
                painter.fillRect(bottom_rect, veil)
                icon_color = QColor(tm.readable_on(self._initial_color))
                icon_color.setAlpha(int(235 * self._revert_hover_progress))
                icon_sz = 14.0
                icon_rect = QRectF(
                    (w - icon_sz) / 2.0,
                    split_y + (h - split_y - icon_sz) / 2.0,
                    icon_sz,
                    icon_sz,
                )
                render_icon(painter, "refresh", icon_rect, icon_color, stroke_width=1.8)

        painter.restore()

        painter.setPen(QPen(_subtle_rim_color(), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            QRectF(0.5, 0.5, w - 1.0, h - 1.0),
            SPECTRUM_RADIUS,
            SPECTRUM_RADIUS,
        )
        painter.end()

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        in_bottom = self._has_diff() and event.position().y() >= self._split_y()
        self._set_revert_hover(in_bottom)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._set_revert_hover(False)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if (
            event.button() == Qt.MouseButton.LeftButton
            and self._has_diff()
            and event.position().y() >= self._split_y()
        ):
            self.revert_requested.emit()
            event.accept()
            return
        super().mousePressEvent(event)


# ── WinUI 3 色相滑动条 ───────────────────────────────────────────────────

class _HueSlider(QWidget):
    """WinUI 3 水平全色谱色相滑动条（支持拖拽与滚轮微调）。"""

    hue_changed = Signal(int)  # 0-359

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(SLIDER_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip("色相（滚轮可微调）")

        self._hue: float = 211.0
        self._dragging: bool = False
        self._hover_progress: float = 0.0
        self._press_progress: float = 0.0
        self._spectrum_cache: Optional[QPixmap] = None
        self._spectrum_cache_key: Optional[tuple[int, int, int]] = None

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(110)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(value)))
        self.update()

    def _animate_prop(
        self, anim: QPropertyAnimation, current: float, target: float
    ) -> None:
        anim.stop()
        if not is_animation_enabled("hover", True):
            if anim is self._hover_anim:
                self._hover_progress = target
            else:
                self._press_progress = target
            self.update()
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def set_hue(self, hue: float) -> None:
        self._hue = float(hue) % 360.0
        self.update()

    def _hue_from_pos(self, x: float) -> int:
        w = float(self.width())
        span = max(1.0, w - SLIDER_THUMB_PAD * 2.0)
        t = max(0.0, min(1.0, (x - SLIDER_THUMB_PAD) / span))
        return int(round(t * 359.0))

    def _thumb_x(self) -> float:
        w = float(self.width())
        span = max(1.0, w - SLIDER_THUMB_PAD * 2.0)
        return SLIDER_THUMB_PAD + (self._hue / 359.0) * span

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        track_y = (h - SLIDER_TRACK_HEIGHT) / 2.0
        track_rect = QRectF(1.0, track_y, w - 2.0, SLIDER_TRACK_HEIGHT)
        track_r = SLIDER_TRACK_HEIGHT / 2.0

        gradient = QLinearGradient(SLIDER_THUMB_PAD, 0.0, w - SLIDER_THUMB_PAD, 0.0)
        stops = (
            (0.00, QColor("#FF0000")),
            (1.0 / 6.0, QColor("#FFFF00")),
            (2.0 / 6.0, QColor("#00FF00")),
            (3.0 / 6.0, QColor("#00FFFF")),
            (4.0 / 6.0, QColor("#0000FF")),
            (5.0 / 6.0, QColor("#FF00FF")),
            (1.00, QColor("#FF0000")),
        )
        for pos, color in stops:
            gradient.setColorAt(pos, color)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(gradient))
        painter.drawRoundedRect(track_rect, track_r, track_r)

        painter.setPen(QPen(_subtle_rim_color(), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            track_rect.adjusted(0.5, 0.5, -0.5, -0.5),
            max(0.0, track_r - 0.5),
            max(0.0, track_r - 0.5),
        )

        inner_color = QColor.fromHsvF(self._hue / 360.0, 1.0, 1.0)
        _draw_winui_slider_thumb(
            painter,
            self._thumb_x(),
            h / 2.0,
            inner_color,
            self._hover_progress,
            self._press_progress,
            is_dark=tm.is_dark_theme(),
        )
        painter.end()

    def enterEvent(self, event: QEvent) -> None:  # noqa: N802
        self._animate_prop(self._hover_anim, self._hover_progress, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        if not self._dragging:
            self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._animate_prop(self._press_anim, self._press_progress, 1.0)
            hue = self._hue_from_pos(event.position().x())
            self._hue = float(hue)
            self.update()
            self.hue_changed.emit(hue)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            hue = self._hue_from_pos(event.position().x())
            if int(round(self._hue)) != hue:
                self._hue = float(hue)
                self.update()
                self.hue_changed.emit(hue)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._animate_prop(self._press_anim, self._press_progress, 0.0)
            if not self.rect().contains(event.position().toPoint()):
                self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta != 0:
            step = 3 if delta > 0 else -3
            hue = int(round(self._hue + step)) % 360
            self._hue = float(hue)
            self.update()
            self.hue_changed.emit(hue)
            event.accept()
            return
        super().wheelEvent(event)


# ── WinUI 3 透明度滑动条 ─────────────────────────────────────────────────

class _AlphaSlider(QWidget):
    """WinUI 3 水平透明度滑动条（棋盘格底纹 + 渐变 + 滚轮微调）。"""

    alpha_changed = Signal(int)  # 0-255

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedHeight(SLIDER_HEIGHT)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setMouseTracking(True)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip("不透明度（滚轮可微调）")

        self._color = QColor(tm.accent)
        self._alpha: int = 255
        self._dragging: bool = False
        self._hover_progress: float = 0.0
        self._press_progress: float = 0.0
        self._spectrum_cache: Optional[QPixmap] = None
        self._spectrum_cache_key: Optional[tuple[int, int, int]] = None

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(110)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(value)))
        self.update()

    def _animate_prop(
        self, anim: QPropertyAnimation, current: float, target: float
    ) -> None:
        anim.stop()
        if not is_animation_enabled("hover", True):
            if anim is self._hover_anim:
                self._hover_progress = target
            else:
                self._press_progress = target
            self.update()
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def set_color(self, color: QColor) -> None:
        self._color = QColor(color)
        self.update()

    def set_alpha(self, alpha: int) -> None:
        self._alpha = max(0, min(255, int(alpha)))
        self.update()

    def _alpha_from_pos(self, x: float) -> int:
        w = float(self.width())
        span = max(1.0, w - SLIDER_THUMB_PAD * 2.0)
        t = max(0.0, min(1.0, (x - SLIDER_THUMB_PAD) / span))
        return int(round(t * 255.0))

    def _thumb_x(self) -> float:
        w = float(self.width())
        span = max(1.0, w - SLIDER_THUMB_PAD * 2.0)
        return SLIDER_THUMB_PAD + (self._alpha / 255.0) * span

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        track_y = (h - SLIDER_TRACK_HEIGHT) / 2.0
        track_rect = QRectF(1.0, track_y, w - 2.0, SLIDER_TRACK_HEIGHT)
        track_r = SLIDER_TRACK_HEIGHT / 2.0

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QBrush(_checker_pixmap(5)))
        painter.drawRoundedRect(track_rect, track_r, track_r)

        base = QColor(self._color)
        grad = QLinearGradient(SLIDER_THUMB_PAD, 0.0, w - SLIDER_THUMB_PAD, 0.0)
        grad.setColorAt(0.0, QColor(base.red(), base.green(), base.blue(), 0))
        grad.setColorAt(1.0, QColor(base.red(), base.green(), base.blue(), 255))
        painter.setBrush(QBrush(grad))
        painter.drawRoundedRect(track_rect, track_r, track_r)

        painter.setPen(QPen(_subtle_rim_color(), 1.0))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            track_rect.adjusted(0.5, 0.5, -0.5, -0.5),
            max(0.0, track_r - 0.5),
            max(0.0, track_r - 0.5),
        )

        inner_color = QColor(base.red(), base.green(), base.blue(), self._alpha)
        _draw_winui_slider_thumb(
            painter,
            self._thumb_x(),
            h / 2.0,
            inner_color,
            self._hover_progress,
            self._press_progress,
            is_dark=tm.is_dark_theme(),
        )
        painter.end()

    def enterEvent(self, event: QEvent) -> None:  # noqa: N802
        self._animate_prop(self._hover_anim, self._hover_progress, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        if not self._dragging:
            self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._dragging = True
            self._animate_prop(self._press_anim, self._press_progress, 1.0)
            alpha = self._alpha_from_pos(event.position().x())
            self._alpha = alpha
            self.update()
            self.alpha_changed.emit(alpha)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if self._dragging:
            alpha = self._alpha_from_pos(event.position().x())
            if alpha != self._alpha:
                self._alpha = alpha
                self.update()
                self.alpha_changed.emit(alpha)
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._dragging:
            self._dragging = False
            self._animate_prop(self._press_anim, self._press_progress, 0.0)
            if not self.rect().contains(event.position().toPoint()):
                self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        delta = event.angleDelta().y()
        if delta != 0:
            step = 5 if delta > 0 else -5
            alpha = max(0, min(255, self._alpha + step))
            if alpha != self._alpha:
                self._alpha = alpha
                self.update()
                self.alpha_changed.emit(alpha)
            event.accept()
            return
        super().wheelEvent(event)


# ── 预设色块 ──────────────────────────────────────────────────────────────

class _ColorSwatch(QWidget):
    """WinUI 3 推荐色块（悬停微放大、按压内缩、选中描边与对比色对勾）。"""

    clicked = Signal(str)

    def __init__(
        self,
        hex_color: str,
        name: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._hex = hex_color.upper()
        self._color = QColor(self._hex)
        self._name = name
        self._active = False
        self._hover_progress = 0.0
        self._press_progress = 0.0

        self.setFixedSize(SWATCH_SIZE, SWATCH_SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setToolTip(f"{name} ({self._hex})" if name else self._hex)

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(150)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(100)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @property
    def hex_color(self) -> str:
        return self._hex

    @property
    def active(self) -> bool:
        return self._active

    @active.setter
    def active(self, value: bool) -> None:
        val = bool(value)
        if self._active != val:
            self._active = val
            self.update()

    def _animate(self, anim: QPropertyAnimation, current: float, target: float) -> None:
        anim.stop()
        if not is_animation_enabled("hover", True):
            if anim is self._hover_anim:
                self._hover_progress = target
            else:
                self._press_progress = target
            self.update()
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())

        base_inset = 2.5 - 1.2 * self._hover_progress
        press_in = compute_press_inset(w, h, self._press_progress, allow_overshoot=False)
        inset = max(0.8, base_inset + press_in)
        tile_rect = QRectF(inset, inset, w - inset * 2.0, h - inset * 2.0)

        if self._active:
            ring_rect = QRectF(1.0, 1.0, w - 2.0, h - 2.0)
            painter.setPen(QPen(tm.accent, 1.8))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(ring_rect, SWATCH_RADIUS + 1.0, SWATCH_RADIUS + 1.0)
            inner_rect = QRectF(3.5, 3.5, w - 7.0, h - 7.0)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._color)
            painter.drawRoundedRect(inner_rect, SWATCH_RADIUS - 1.5, SWATCH_RADIUS - 1.5)
            check_rect = QRectF(w * 0.27, h * 0.27, w * 0.46, h * 0.46)
            draw_checkmark(
                painter,
                check_rect,
                tm.readable_on(self._color),
                pen_width=1.8,
            )
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self._color)
            painter.drawRoundedRect(tile_rect, SWATCH_RADIUS, SWATCH_RADIUS)

            rim = lerp_color(
                _subtle_rim_color(),
                tm.alpha_of(tm.white if tm.is_dark_theme() else tm.black, 36),
                self._hover_progress,
            )
            painter.setPen(QPen(rim, 1.0))
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.drawRoundedRect(
                tile_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                SWATCH_RADIUS,
                SWATCH_RADIUS,
            )
        painter.end()

    def enterEvent(self, event: QEvent) -> None:  # noqa: N802
        self._animate(self._hover_anim, self._hover_progress, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._animate(self._hover_anim, self._hover_progress, 0.0)
        self._animate(self._press_anim, self._press_progress, 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._animate(self._press_anim, self._press_progress, 1.0)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._animate(self._press_anim, self._press_progress, 0.0)
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit(self._hex)
            event.accept()
            return
        super().mouseReleaseEvent(event)


# ── WinUI 3 颜色选择浮层面板 ──────────────────────────────────────────────

class _ColorPanel(QFrame):
    """WinUI 3 风格浮动颜色选择面板。

    采用无原生边框的 ``Qt.Tool`` 半透明窗口，预烘焙软阴影 + 12px 圆角卡片；
    内部直接复用 ``StyledLineEdit`` / ``StyledSegmented`` / ``StyledIconButton`` /
    ``StyledDivider``，支持淡入微位移展开、可逆淡出收起、多屏边界自动钳制与翻转、
    键盘输入编辑以及 Esc 关闭。
    """

    color_selected = Signal(str)  # "#RRGGBB" 或 "#RRGGBBAA"
    closed = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        *,
        alpha_enabled: bool = True,
    ) -> None:
        super().__init__(
            parent,
            Qt.WindowType.Tool
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setObjectName("colorPanel")
        self.setFrameShape(QFrame.Shape.NoFrame)
        register_widget_qss(self, "#colorPanel { background: transparent; border: none; }")

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        # 显示时不抢主窗口焦点；用户主动点击输入框后仍可正常获得键盘焦点输入
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)

        self._parent_ref = parent
        self._shadow_pad: int = shadow_padding(SHADOW_BLUR, SHADOW_PAD)
        self._alpha_enabled: bool = bool(alpha_enabled)
        self._color_mode: str = "rgb"  # "rgb" | "hsv"

        init_color = QColor(tm.accent)
        self._color = QColor(init_color)
        self._initial_color = QColor(init_color)
        h, s, v = rgb_to_hsv(
            init_color.red() / 255.0,
            init_color.green() / 255.0,
            init_color.blue() / 255.0,
        )
        self._hue: float = h * 360.0
        self._saturation: int = int(round(s * 255.0))
        self._value: int = int(round(v * 255.0))
        self._alpha: int = 255

        self._closed_emitted: bool = False
        self._closing: bool = False
        self._theme_connected: bool = False
        self._target_pos: QPoint = QPoint(0, 0)
        self._slide_vector: QPoint = QPoint(0, ENTER_SLIDE_OFFSET)

        # 入场 / 退场并行动画组（透明度 + 轻微位移）
        self._anim_group = QParallelAnimationGroup(self)
        self._opacity_anim = QPropertyAnimation(self, b"windowOpacity", self._anim_group)
        self._opacity_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._pos_anim = QPropertyAnimation(self, b"pos", self._anim_group)
        self._pos_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._anim_group.addAnimation(self._opacity_anim)
        self._anim_group.addAnimation(self._pos_anim)
        self._anim_group.finished.connect(self._on_anim_group_finished)

        # 复制成功图标复位定时器（挂在 self 下，销毁自动清理）
        self._copy_reset_timer = QTimer(self)
        self._copy_reset_timer.setSingleShot(True)
        self._copy_reset_timer.setInterval(1200)
        self._copy_reset_timer.timeout.connect(self._reset_copy_icon)

        self._channel_labels: list[QLabel] = []
        self._swatches: list[_ColorSwatch] = []
        self._swatches_header: Optional[QLabel] = None
        self._label_theme_key: Optional[bool] = None

        self._build_ui()
        self._connect_signals()
        self._connect_theme_signals()
        self._apply_alpha_visibility()
        self._sync_all()
        self._apply_fixed_panel_width()

    # ── 主题属性与连接 ────────────────────────────────────────

    @property
    def _border_color(self) -> QColor:
        return tm.control_border

    @property
    def _bg_card(self) -> QColor:
        return tm.surface

    @property
    def _accent_primary(self) -> QColor:
        return tm.accent

    @property
    def _text_primary(self) -> QColor:
        return tm.text

    @property
    def _text_tertiary(self) -> QColor:
        return tm.text_hint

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
        for sig in (tm.theme_changed, tm.colors_updated):
            try:
                sig.disconnect(self._on_theme_changed)
            except Exception:
                pass
        self._theme_connected = False

    def _on_theme_changed(self, *_args) -> None:
        self.refresh_theme()

    def refresh_theme(self) -> None:
        """响应深浅主题与强调色变更，轻量刷新样式并重绘。"""
        try:
            # StyledLineEdit / StyledIconButton / StyledSegmented / StyledDivider
            # 均自行响应主题；此处仅同步纯 QLabel 提示色并触发自绘子控件重绘。
            is_dark = tm.is_dark_theme()
            if is_dark != self._label_theme_key:
                self._label_theme_key = is_dark
                hint_css = (
                    f"color: {tm.qss_color(tm.text_hint)}; background: transparent; border: none;"
                )
                for lbl in self._channel_labels:
                    register_widget_qss(lbl, hint_css)
                if self._swatches_header is not None:
                    register_widget_qss(self._swatches_header, hint_css)

            self._mode_segmented.update()
            self._divider.update()
            self._sat_val.update()
            self._preview_bar.update()
            self._hue_slider.update()
            self._alpha_slider.update()
            for sw in self._swatches:
                sw.update()
            self.update()
        except RuntimeError:
            self._disconnect_theme_signals()

    # ── UI 构建 ───────────────────────────────────────────────

    def _build_ui(self) -> None:
        pad = self._shadow_pad
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            pad + PANEL_PAD_X,
            pad + PANEL_PAD_Y,
            pad + PANEL_PAD_X,
            pad + PANEL_PAD_Y + SHADOW_OFFSET_Y,
        )
        layout.setSpacing(12)

        # 1) 色板 + 纵向实时/原色预览条
        top_row = QHBoxLayout()
        top_row.setContentsMargins(0, 0, 0, 0)
        top_row.setSpacing(SPECTRUM_PREVIEW_GAP)

        self._sat_val = _SatValWidget(self)
        self._preview_bar = _ColorPreviewBar(self)
        top_row.addWidget(self._sat_val)
        top_row.addWidget(self._preview_bar)
        layout.addLayout(top_row)

        # 2) 色相 + 可选透明度滑动条
        sliders_box = QVBoxLayout()
        sliders_box.setContentsMargins(0, 0, 0, 0)
        sliders_box.setSpacing(6)
        self._hue_slider = _HueSlider(self)
        self._alpha_slider = _AlphaSlider(self)
        sliders_box.addWidget(self._hue_slider)
        sliders_box.addWidget(self._alpha_slider)
        layout.addLayout(sliders_box)

        # 3) Hex 输入（StyledLineEdit）+ 复制按钮（StyledIconButton）+ RGB/HSV 切换（StyledSegmented）
        hex_row = QHBoxLayout()
        hex_row.setContentsMargins(0, 0, 0, 0)
        hex_row.setSpacing(8)

        self._mode_segmented = StyledSegmented(variant="pill", size="sm", parent=self)
        self._mode_segmented.add_segment("RGB")
        self._mode_segmented.add_segment("HSV")
        seg_h = max(30, self._mode_segmented.sizeHint().height())

        self._hex_input = StyledLineEdit(size="sm", parent=self)
        self._hex_input.setFixedHeight(seg_h)
        self._hex_input.setMaxLength(9)
        self._hex_input.setTextMargins(8, 2, 8, 2)
        self._hex_input.setToolTip("十六进制色值（支持 #RRGGBB）")

        self._copy_btn = StyledIconButton(
            "copy",
            size="default",
            shape="square",
            variant="ghost",
            tooltip="复制色值",
            parent=self,
        )

        hex_row.addWidget(self._hex_input, stretch=1)
        hex_row.addWidget(self._copy_btn, alignment=Qt.AlignmentFlag.AlignVCenter)
        hex_row.addWidget(self._mode_segmented, alignment=Qt.AlignmentFlag.AlignVCenter)
        layout.addLayout(hex_row)

        # 4) 通道数值区（复用 StyledLineEdit 派生的 _ChannelInput）
        channels_row = QHBoxLayout()
        channels_row.setContentsMargins(0, 0, 0, 0)
        channels_row.setSpacing(8)

        self._spin_r = self._make_channel_box("r", "R")
        self._spin_g = self._make_channel_box("g", "G")
        self._spin_b = self._make_channel_box("b", "B")
        self._spin_a = self._make_channel_box("a", "A")

        channels_row.addWidget(self._spin_r, stretch=1)
        channels_row.addWidget(self._spin_g, stretch=1)
        channels_row.addWidget(self._spin_b, stretch=1)
        channels_row.addWidget(self._spin_a, stretch=1)
        layout.addLayout(channels_row)

        # 5) 分隔线（复用 StyledDivider）+ 推荐色板
        self._divider = StyledDivider(orientation="horizontal", parent=self)
        layout.addWidget(self._divider)

        swatch_section = QVBoxLayout()
        swatch_section.setContentsMargins(0, 0, 0, 0)
        swatch_section.setSpacing(6)

        self._swatches_header = QLabel("推荐颜色", self)
        self._swatches_header.setFont(_font(11, QFont.Weight.Medium))
        swatch_section.addWidget(self._swatches_header)

        swatch_grid = QGridLayout()
        swatch_grid.setContentsMargins(0, 0, 0, 0)
        swatch_grid.setHorizontalSpacing(SWATCH_GAP)
        swatch_grid.setVerticalSpacing(SWATCH_GAP)

        for idx, (hex_code, name) in enumerate(PRESET_SWATCHES):
            sw = _ColorSwatch(hex_code, name=name, parent=self)
            sw.clicked.connect(self._on_swatch_clicked)
            swatch_grid.addWidget(sw, idx // SWATCH_COLUMNS, idx % SWATCH_COLUMNS)
            self._swatches.append(sw)

        swatch_section.addLayout(swatch_grid)
        layout.addLayout(swatch_section)
        self.refresh_theme()

    def _make_channel_box(self, key: str, caption: str) -> QWidget:
        wrapper = QWidget(self)
        box_layout = QVBoxLayout(wrapper)
        box_layout.setContentsMargins(0, 0, 0, 0)
        box_layout.setSpacing(3)

        sb = _ChannelInput(0, 255, 255, parent=wrapper)

        lbl = QLabel(caption, wrapper)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setFont(_font(11))

        box_layout.addWidget(sb)
        box_layout.addWidget(lbl)

        setattr(self, f"_sb_{key}", sb)
        setattr(self, f"_lbl_{key}", lbl)
        self._channel_labels.append(lbl)
        return wrapper

    def _apply_fixed_panel_width(self) -> None:
        total_w = CONTENT_WIDTH + PANEL_PAD_X * 2 + self._shadow_pad * 2
        self.setFixedWidth(total_w)
        self.adjustSize()

    def _apply_alpha_visibility(self) -> None:
        self._alpha_slider.setVisible(self._alpha_enabled)
        self._spin_a.setVisible(self._alpha_enabled)
        if not self._alpha_enabled:
            self._alpha = 255
            self._color.setAlpha(255)
        self._apply_fixed_panel_width()

    # ── 信号连接与交互联动 ────────────────────────────────────

    def _connect_signals(self) -> None:
        self._sat_val.sat_val_changed.connect(self._on_sat_val_changed)
        self._hue_slider.hue_changed.connect(self._on_hue_changed)
        self._alpha_slider.alpha_changed.connect(self._on_alpha_changed)
        self._preview_bar.revert_requested.connect(self._on_revert_clicked)
        self._hex_input.textEdited.connect(self._on_hex_text_edited)
        self._hex_input.editingFinished.connect(self._on_hex_edited)
        self._copy_btn.clicked.connect(self._on_copy_clicked)
        self._mode_segmented.current_changed.connect(self._on_mode_changed)

        for key in ("r", "g", "b", "a"):
            sb: _ChannelInput = getattr(self, f"_sb_{key}")
            sb.valueChanged.connect(self._on_channel_changed)

    def _on_mode_changed(self, index: int) -> None:
        new_mode = "hsv" if index == 1 else "rgb"
        if new_mode == self._color_mode:
            return
        self._color_mode = new_mode
        # 切换量程前先阻塞信号，避免旧通道值越界钳制触发 _on_channel_changed 污染色值
        for sb in (self._sb_r, self._sb_g, self._sb_b):
            sb.blockSignals(True)
        try:
            if new_mode == "hsv":
                self._lbl_r.setText("H")
                self._lbl_g.setText("S")
                self._lbl_b.setText("V")
                self._sb_r.setRange(0, 359)
                self._sb_g.setRange(0, 100)
                self._sb_b.setRange(0, 100)
            else:
                self._lbl_r.setText("R")
                self._lbl_g.setText("G")
                self._lbl_b.setText("B")
                self._sb_r.setRange(0, 255)
                self._sb_g.setRange(0, 255)
                self._sb_b.setRange(0, 255)
        finally:
            for sb in (self._sb_r, self._sb_g, self._sb_b):
                sb.blockSignals(False)
        self._sync_spinboxes()

    def _on_sat_val_changed(self, sat: int, val: int) -> None:
        self._saturation = sat
        self._value = val
        self._update_from_hsv()

    def _on_hue_changed(self, hue: int) -> None:
        self._hue = float(hue)
        self._sat_val.set_hue(self._hue)
        self._update_from_hsv()

    def _on_alpha_changed(self, alpha: int) -> None:
        if not self._alpha_enabled:
            return
        self._alpha = alpha
        self._color.setAlpha(alpha)
        self._sb_a.blockSignals(True)
        self._sb_a.setValue(alpha)
        self._sb_a.blockSignals(False)
        self._preview_bar.set_color(self._color)
        self._sync_hex_input()
        self._emit_color()

    def _on_channel_changed(self) -> None:
        if self._color_mode == "rgb":
            r = self._sb_r.value()
            g = self._sb_g.value()
            b = self._sb_b.value()
            a = self._sb_a.value() if self._alpha_enabled else 255
            self._color = QColor(r, g, b, a)
            self._alpha = a
            h, s, v = rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
            # 无彩色（黑/灰/白）时保留当前色相，避免色相滑块突然跳回 0°
            if s > 0.0 and v > 0.0:
                self._hue = h * 360.0
            self._saturation = int(round(s * 255.0))
            self._value = int(round(v * 255.0))
        else:
            self._hue = float(self._sb_r.value() % 360)
            self._saturation = int(round(self._sb_g.value() * 255.0 / 100.0))
            self._value = int(round(self._sb_b.value() * 255.0 / 100.0))
            a = self._sb_a.value() if self._alpha_enabled else 255
            self._alpha = a
            r_f, g_f, b_f = hsv_to_rgb(
                self._hue / 360.0,
                self._saturation / 255.0,
                self._value / 255.0,
            )
            self._color = QColor(
                int(round(r_f * 255.0)),
                int(round(g_f * 255.0)),
                int(round(b_f * 255.0)),
                a,
            )

        self._sat_val.set_color(self._hue, self._saturation, self._value)
        self._hue_slider.set_hue(self._hue)
        self._alpha_slider.set_color(self._color)
        self._alpha_slider.set_alpha(self._alpha)
        self._preview_bar.set_color(self._color)
        self._sync_hex_input()
        self._sync_swatches()
        self._emit_color()

    def _on_hex_text_edited(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            self._hex_input.error = False
            return
        # 输入满 6/8 位或 3 位合法值时清错，明显非法字符时启用 StyledLineEdit.error 提示
        raw = stripped.lstrip("#")
        invalid_chars = any(ch not in "0123456789abcdefABCDEF" for ch in raw)
        self._hex_input.error = invalid_chars or len(raw) > (8 if self._alpha_enabled else 6)

    def _on_hex_edited(self) -> None:
        raw = self._hex_input.text().strip()
        parsed = _try_rgba_from_hex(raw)
        self._hex_input.error = False
        if parsed is None:
            self._sync_hex_input(force=True)
            return
        r, g, b, a = parsed
        if not self._alpha_enabled:
            a = 255
        self._apply_rgba(r, g, b, a, emit=True)
        self._sync_hex_input(force=True)

    def _on_swatch_clicked(self, hex_color: str) -> None:
        r, g, b, a = _rgba_from_hex(hex_color)
        if not self._alpha_enabled:
            a = 255
        self._apply_rgba(r, g, b, a, emit=True)

    def _on_revert_clicked(self) -> None:
        c = self._initial_color
        a = c.alpha() if self._alpha_enabled else 255
        self._apply_rgba(c.red(), c.green(), c.blue(), a, emit=True)

    def _on_copy_clicked(self) -> None:
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.current_hex())
        self._copy_btn.set_icon("checkmark")
        self._copy_btn.set_tooltip("已复制")
        self._copy_reset_timer.start()

    def _reset_copy_icon(self) -> None:
        try:
            self._copy_btn.set_icon("copy")
            self._copy_btn.set_tooltip("复制色值")
        except RuntimeError:
            pass

    def _apply_rgba(
        self, r: int, g: int, b: int, a: int, *, emit: bool
    ) -> None:
        self._color = QColor(r, g, b, a)
        self._alpha = a
        h, s, v = rgb_to_hsv(r / 255.0, g / 255.0, b / 255.0)
        if s > 0.0 and v > 0.0:
            self._hue = h * 360.0
        self._saturation = int(round(s * 255.0))
        self._value = int(round(v * 255.0))
        self._sync_all()
        if emit:
            self._emit_color()

    def _update_from_hsv(self) -> None:
        r_f, g_f, b_f = hsv_to_rgb(
            self._hue / 360.0,
            self._saturation / 255.0,
            self._value / 255.0,
        )
        self._color = QColor(
            int(round(r_f * 255.0)),
            int(round(g_f * 255.0)),
            int(round(b_f * 255.0)),
            self._alpha,
        )
        self._alpha_slider.set_color(self._color)
        self._preview_bar.set_color(self._color)
        self._sync_spinboxes()
        self._sync_hex_input()
        self._sync_swatches()
        self._emit_color()

    def _sync_all(self) -> None:
        self._sat_val.set_color(self._hue, self._saturation, self._value)
        self._hue_slider.set_hue(self._hue)
        self._alpha_slider.set_color(self._color)
        self._alpha_slider.set_alpha(self._alpha)
        self._preview_bar.set_color(self._color)
        self._sync_spinboxes()
        self._sync_hex_input()
        self._sync_swatches()

    def _sync_spinboxes(self) -> None:
        for sb in (self._sb_r, self._sb_g, self._sb_b, self._sb_a):
            sb.blockSignals(True)
        if self._color_mode == "rgb":
            self._sb_r.setValue(self._color.red())
            self._sb_g.setValue(self._color.green())
            self._sb_b.setValue(self._color.blue())
        else:
            self._sb_r.setValue(int(round(self._hue)) % 360)
            self._sb_g.setValue(int(round(self._saturation * 100.0 / 255.0)))
            self._sb_b.setValue(int(round(self._value * 100.0 / 255.0)))
        self._sb_a.setValue(self._alpha)
        for sb in (self._sb_r, self._sb_g, self._sb_b, self._sb_a):
            sb.blockSignals(False)

    def _sync_hex_input(self, *, force: bool = False) -> None:
        if not force and self._hex_input.hasFocus():
            return
        self._hex_input.blockSignals(True)
        self._hex_input.error = False
        self._hex_input.setText(self.current_hex())
        self._hex_input.blockSignals(False)

    def _sync_swatches(self) -> None:
        hex_rgb = _hex_from_rgba(
            self._color.red(),
            self._color.green(),
            self._color.blue(),
            255,
            include_alpha=False,
        )
        for sw in self._swatches:
            sw.active = (sw.hex_color == hex_rgb)

    def _emit_color(self) -> None:
        self.color_selected.emit(self.current_hex())

    # ── 公开 API ──────────────────────────────────────────────

    @property
    def alpha_enabled(self) -> bool:
        """是否启用透明度通道调节。"""
        return self._alpha_enabled

    def set_alpha_enabled(self, enabled: bool) -> None:
        """切换透明度通道开关并同步布局尺寸。"""
        flag = bool(enabled)
        if flag == self._alpha_enabled:
            return
        self._alpha_enabled = flag
        self._apply_alpha_visibility()
        self._sync_all()

    def shadow_pad(self) -> int:
        """返回窗口四周预留的透明阴影留白（px）。"""
        return self._shadow_pad

    def card_rect(self) -> QRectF:
        """返回可见圆角卡片在本地坐标系中的矩形。"""
        pad = float(self._shadow_pad)
        return QRectF(
            pad,
            pad,
            float(self.width()) - pad * 2.0,
            float(self.height()) - pad * 2.0 - float(SHADOW_OFFSET_Y),
        )

    def card_global_rect(self) -> QRectF:
        """返回可见圆角卡片在全局屏幕坐标系中的矩形（不含透明阴影边距）。"""
        local = self.card_rect()
        top_left = self.mapToGlobal(QPoint(int(round(local.x())), int(round(local.y()))))
        return QRectF(float(top_left.x()), float(top_left.y()), local.width(), local.height())

    def set_color(self, hex_color: str) -> None:
        """以十六进制字符串设置当前颜色（不发射 color_selected）。"""
        r, g, b, a = _rgba_from_hex(hex_color)
        if not self._alpha_enabled:
            a = 255
        self._apply_rgba(r, g, b, a, emit=False)

    def set_initial_color(self, hex_color: str) -> None:
        """设置预览对比条的原始颜色基准。"""
        r, g, b, a = _rgba_from_hex(hex_color)
        if not self._alpha_enabled:
            a = 255
        self._initial_color = QColor(r, g, b, a)
        self._preview_bar.set_initial_color(self._initial_color)

    def current_hex(self) -> str:
        """返回当前颜色的大写十六进制字符串。"""
        return _hex_from_rgba(
            self._color.red(),
            self._color.green(),
            self._color.blue(),
            self._alpha,
            include_alpha=self._alpha_enabled,
        )

    @property
    def is_closing(self) -> bool:
        """面板是否正处于退场动画阶段。"""
        return self._closing

    def reopen(self) -> None:
        """取消进行中的关闭动画，平滑回弹至完全可见。"""
        if not self._closing:
            return
        self._anim_group.stop()
        self._closing = False
        self._closed_emitted = False

        if not is_animation_enabled("popup", True):
            self.move(self._target_pos)
            self.setWindowOpacity(1.0)
            return

        self._opacity_anim.setDuration(ENTER_DURATION)
        self._opacity_anim.setStartValue(self.windowOpacity())
        self._opacity_anim.setEndValue(1.0)

        self._pos_anim.setDuration(ENTER_DURATION)
        self._pos_anim.setStartValue(self.pos())
        self._pos_anim.setEndValue(self._target_pos)

        self._anim_group.start()

    # ── 定位与入场/退场动画 ───────────────────────────────────

    def _compute_target_pos(
        self,
        anchor: QPoint,
        placement: str,
        anchor_rect: Optional[QRect],
    ) -> tuple[QPoint, QPoint]:
        """计算窗口目标坐标（对齐可见卡片边界）与入场微位移向量。

        Returns:
            ``(window_top_left, slide_vector)``；入场从
            ``window_top_left - slide_vector`` 滑向 ``window_top_left``。
        """
        pad = self._shadow_pad
        card_w = self.width() - pad * 2
        card_h = self.height() - pad * 2 - SHADOW_OFFSET_Y

        screen = QApplication.screenAt(anchor) or QApplication.primaryScreen()
        sg = (
            screen.availableGeometry()
            if screen is not None
            else QRect(0, 0, 1920, 1080)
        )

        if placement == "right":
            card_x = anchor.x()
            card_y = anchor.y()
            slide = QPoint(ENTER_SLIDE_OFFSET, 0)
            if card_x + card_w > sg.right() - SCREEN_EDGE_MARGIN:
                if anchor_rect is not None:
                    card_x = anchor_rect.left() - card_w - 8
                    slide = QPoint(-ENTER_SLIDE_OFFSET, 0)
        else:
            card_x = anchor.x()
            card_y = anchor.y()
            slide = QPoint(0, ENTER_SLIDE_OFFSET)
            if card_y + card_h > sg.bottom() - SCREEN_EDGE_MARGIN:
                if anchor_rect is not None:
                    card_y = anchor_rect.top() - card_h - 6
                    slide = QPoint(0, -ENTER_SLIDE_OFFSET)

        min_x = sg.x() + SCREEN_EDGE_MARGIN
        max_x = max(min_x, sg.right() - card_w - SCREEN_EDGE_MARGIN)
        min_y = sg.y() + SCREEN_EDGE_MARGIN
        max_y = max(min_y, sg.bottom() - card_h - SCREEN_EDGE_MARGIN)

        card_x = max(min_x, min(card_x, max_x))
        card_y = max(min_y, min(card_y, max_y))

        win_pos = QPoint(card_x - pad, card_y - pad)
        return win_pos, slide

    def show_animated(
        self,
        anchor: QPoint,
        *,
        placement: str = "auto",
        anchor_rect: Optional[QRect] = None,
    ) -> None:
        """淡入 + 轻微位移展开面板。

        Args:
            anchor: 期望可见卡片左上角对应的全局坐标锚点。
            placement: 展开方向提示（``"auto"`` / ``"bottom"`` / ``"right"``）。
            anchor_rect: 可选触发器全局矩形，空间不足时用于自动镜像翻转。
        """
        self._closed_emitted = False
        self._closing = False
        self._initial_color = QColor(self._color)
        self._preview_bar.set_initial_color(self._initial_color)

        self.refresh_theme()
        self._apply_fixed_panel_width()

        target_pos, slide = self._compute_target_pos(anchor, placement, anchor_rect)
        self._target_pos = target_pos
        self._slide_vector = slide

        self._anim_group.stop()

        if not is_animation_enabled("popup", True):
            self.move(target_pos)
            self.setWindowOpacity(1.0)
            super().show()
            self.raise_()
            return

        start_pos = QPoint(
            target_pos.x() - slide.x(),
            target_pos.y() - slide.y(),
        )
        self.move(start_pos)
        self.setWindowOpacity(0.0)
        super().show()
        self.raise_()

        self._opacity_anim.setDuration(ENTER_DURATION)
        self._opacity_anim.setStartValue(0.0)
        self._opacity_anim.setEndValue(1.0)

        self._pos_anim.setDuration(ENTER_DURATION)
        self._pos_anim.setStartValue(start_pos)
        self._pos_anim.setEndValue(target_pos)

        self._anim_group.start()

    def close_animated(self) -> None:
        """淡出 + 轻微回撤关闭面板（幂等安全）。"""
        if not self.isVisible():
            return
        if self._closing:
            return

        self._anim_group.stop()
        self._closing = True

        if not is_animation_enabled("popup", True):
            self.hide()
            self._closing = False
            self._emit_closed()
            return

        cur_pos = self.pos()
        dx = int(round(self._slide_vector.x() * (EXIT_SLIDE_OFFSET / max(1, ENTER_SLIDE_OFFSET))))
        dy = int(round(self._slide_vector.y() * (EXIT_SLIDE_OFFSET / max(1, ENTER_SLIDE_OFFSET))))
        end_pos = QPoint(cur_pos.x() - dx, cur_pos.y() - dy)

        self._opacity_anim.setDuration(EXIT_DURATION)
        self._opacity_anim.setStartValue(self.windowOpacity())
        self._opacity_anim.setEndValue(0.0)

        self._pos_anim.setDuration(EXIT_DURATION)
        self._pos_anim.setStartValue(cur_pos)
        self._pos_anim.setEndValue(end_pos)

        self._anim_group.start()

    def _on_anim_group_finished(self) -> None:
        if self._closing:
            self.hide()
            self._closing = False
            self._emit_closed()

    def _emit_closed(self) -> None:
        if not self._closed_emitted:
            self._closed_emitted = True
            self.closed.emit()

    # ── 事件处理与绘制 ────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802
        if event.key() == Qt.Key.Key_Escape:
            self.close_animated()
            event.accept()
            return
        super().keyPressEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        # 点击落在透明阴影边距（卡片外）时视同外部点击并关闭
        if not self.card_rect().contains(event.position()):
            self.close_animated()
            event.accept()
            return
        super().mousePressEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        if self._anim_group.state() != QParallelAnimationGroup.State.Stopped:
            self._anim_group.stop()
        self._copy_reset_timer.stop()
        self._closing = False
        self._emit_closed()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._emit_closed()
        super().closeEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)

        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_Source)
        painter.fillRect(self.rect(), Qt.GlobalColor.transparent)
        painter.setCompositionMode(QPainter.CompositionMode.CompositionMode_SourceOver)

        card = self.card_rect()
        cw = max(1, int(round(card.width())))
        ch = max(1, int(round(card.height())))
        is_dark = tm.is_dark_theme()

        # 1) 预烘焙软阴影
        shadow_color = (
            tm.with_alpha(tm.black, 118)
            if is_dark
            else tm.with_alpha(tm.black, 36)
        )
        shadow_pm = render_soft_shadow(
            cw,
            ch,
            PANEL_RADIUS,
            SHADOW_BLUR,
            shadow_color,
            SHADOW_PAD,
        )
        if not shadow_pm.isNull():
            pad_eff = (shadow_pm.width() - cw) // 2
            painter.drawPixmap(
                int(round(card.x())) - pad_eff,
                int(round(card.y())) - pad_eff + SHADOW_OFFSET_Y,
                shadow_pm,
            )

        # 2) WinUI 3 高程浮层卡片表面 + 1px 柔和边框
        if is_dark:
            card_bg = tm.alpha_of(tm.surface, 98)
            card_border = tm.alpha_of(tm.white, 13)
        else:
            card_bg = tm.alpha_of(tm.white, 99)
            card_border = tm.alpha_of(tm.text, 12)

        painter.setPen(QPen(card_border, 1.0))
        painter.setBrush(card_bg)
        painter.drawRoundedRect(
            card.adjusted(0.5, 0.5, -0.5, -0.5),
            float(PANEL_RADIUS),
            float(PANEL_RADIUS),
        )
        painter.end()


# ── 内联颜色预览触发块 ────────────────────────────────────────────────────

class _PreviewWidget(QWidget):
    """WinUI 3 颜色预览触发块（圆角纯色块 + 悬停高亮描边 + 按压内缩）。"""

    clicked = Signal()

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFixedSize(36, 36)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self._color = QColor(tm.accent)
        self._enabled = True
        self._hovered = False
        self._hover_progress = 0.0
        self._press_progress = 0.0

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(140)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(100)
        self._press_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = max(0.0, min(1.0, float(value)))
        self.update()

    def _animate(self, anim: QPropertyAnimation, current: float, target: float) -> None:
        anim.stop()
        if not is_animation_enabled("hover", True):
            if anim is self._hover_anim:
                self._hover_progress = target
            else:
                self._press_progress = target
            self.update()
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def set_color(self, color: QColor) -> None:
        self._color = QColor(color)
        self.setToolTip(
            _hex_from_rgba(
                self._color.red(),
                self._color.green(),
                self._color.blue(),
                self._color.alpha(),
            )
        )
        self.update()

    def set_enabled(self, enabled: bool) -> None:
        self._enabled = bool(enabled)
        self.setCursor(
            Qt.CursorShape.PointingHandCursor
            if self._enabled
            else Qt.CursorShape.ForbiddenCursor
        )
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        w, h = float(self.width()), float(self.height())
        inset = compute_press_inset(w, h, self._press_progress, allow_overshoot=False)
        rect = QRectF(inset, inset, w - inset * 2.0, h - inset * 2.0)
        radius = 6.0

        clip = QPainterPath()
        clip.addRoundedRect(rect, radius, radius)
        painter.save()
        painter.setClipPath(clip)
        if not self._enabled:
            painter.setOpacity(0.45)
        if self._color.alpha() < 255:
            painter.fillRect(rect, QBrush(_checker_pixmap(5)))
        painter.fillRect(rect, self._color if self._enabled else tm.fill)
        painter.restore()

        border = lerp_color(
            tm.control_border,
            tm.accent if self._enabled else tm.control_border,
            self._hover_progress,
        )
        painter.setPen(QPen(border, 1.0 + 0.5 * self._hover_progress))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(
            rect.adjusted(0.5, 0.5, -0.5, -0.5),
            radius,
            radius,
        )
        painter.end()

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton and self._enabled:
            self._animate(self._press_anim, self._press_progress, 1.0)
            self.clicked.emit()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.MouseButton.LeftButton:
            self._animate(self._press_anim, self._press_progress, 0.0)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def enterEvent(self, event: QEvent) -> None:  # noqa: N802
        self._hovered = True
        if self._enabled:
            self._animate(self._hover_anim, self._hover_progress, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        self._hovered = False
        self._animate(self._hover_anim, self._hover_progress, 0.0)
        self._animate(self._press_anim, self._press_progress, 0.0)
        super().leaveEvent(event)


# ── 主控件：StyledColorPicker ─────────────────────────────────────────────

class StyledColorPicker(QWidget):
    """WinUI 3 风格内联颜色选择器（色块预览 + StyledLineEdit + 浮动调色板）。"""

    color_changed = Signal(str)  # "#RRGGBB" 或 "#RRGGBBAA"

    def __init__(
        self,
        color: Optional[str] = None,
        enabled: bool = True,
        alpha_enabled: bool = True,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._enabled: bool = bool(enabled)
        self._alpha_enabled: bool = bool(alpha_enabled)
        initial_hex = color if color else tm.accent.name()
        r, g, b, a = _rgba_from_hex(initial_hex)
        if not self._alpha_enabled:
            a = 255
        self._color = QColor(r, g, b, a)
        self._outside_filter_installed = False

        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)

        # 颜色预览触发块（与 default 尺寸 StyledLineEdit 36px 等高对齐）
        self._preview = _PreviewWidget(self)
        self._preview.set_color(self._color)
        self._preview.set_enabled(self._enabled)
        self._preview.clicked.connect(self._toggle_panel)
        layout.addWidget(self._preview)

        # Hex 文本输入框（直接复用 StyledLineEdit）
        self._hex_input = StyledLineEdit(
            text=self._format_color(), size="default", parent=self
        )
        self._hex_input.setFixedWidth(100)
        self._hex_input.setMaxLength(9)
        self._hex_input.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._hex_input.setEnabled(self._enabled)
        self._hex_input.textEdited.connect(self._on_hex_text_edited)
        self._hex_input.editingFinished.connect(self._on_hex_edited)
        layout.addWidget(self._hex_input)

        # 浮动选色面板
        self._panel = _ColorPanel(self, alpha_enabled=self._alpha_enabled)
        self._panel.color_selected.connect(self._on_panel_color)
        self._panel.closed.connect(self._on_panel_closed)
        self._panel.hide()

        tm.theme_changed.connect(self._on_theme_changed)
        tm.colors_updated.connect(self._on_theme_changed)

    def _format_color(self) -> str:
        return _hex_from_rgba(
            self._color.red(),
            self._color.green(),
            self._color.blue(),
            self._color.alpha(),
            include_alpha=self._alpha_enabled,
        )

    def _on_theme_changed(self, *_args) -> None:
        try:
            self._preview.update()
        except RuntimeError:
            pass

    # ── 公开 API ──────────────────────────────────────────────

    @property
    def color(self) -> str:
        return self._format_color()

    @color.setter
    def color(self, value: str) -> None:
        r, g, b, a = _rgba_from_hex(value)
        if not self._alpha_enabled:
            a = 255
        self._color = QColor(r, g, b, a)
        formatted = self._format_color()
        self._preview.set_color(self._color)
        self._hex_input.error = False
        self._hex_input.setText(formatted)
        self._panel.set_color(formatted)
        self.color_changed.emit(formatted)

    @property
    def enabled(self) -> bool:
        return self._enabled

    @enabled.setter
    def enabled(self, value: bool) -> None:
        self._enabled = bool(value)
        self._preview.set_enabled(self._enabled)
        self._hex_input.setEnabled(self._enabled)
        if not self._enabled and self._panel.isVisible():
            self._panel.close_animated()

    @property
    def alpha_enabled(self) -> bool:
        return self._alpha_enabled

    @alpha_enabled.setter
    def alpha_enabled(self, value: bool) -> None:
        flag = bool(value)
        if flag == self._alpha_enabled:
            return
        self._alpha_enabled = flag
        self._panel.set_alpha_enabled(flag)
        if not flag:
            self._color.setAlpha(255)
            self._preview.set_color(self._color)
            self._hex_input.setText(self._format_color())

    # ── 内部联动 ──────────────────────────────────────────────

    def _toggle_panel(self) -> None:
        if not self._enabled:
            return
        if self._panel.is_closing:
            self._panel.reopen()
            return
        if self._panel.isVisible():
            self._panel.close_animated()
            return

        self._close_other_panels()
        self._panel.set_color(self._format_color())
        anchor_rect = QRect(self.mapToGlobal(QPoint(0, 0)), self.size())
        pos = self.mapToGlobal(QPoint(0, self.height() + 6))
        self._panel.show_animated(pos, placement="bottom", anchor_rect=anchor_rect)
        self._install_outside_filter()

    def _close_other_panels(self) -> None:
        for w in QApplication.topLevelWidgets():
            if isinstance(w, _ColorPanel) and w is not self._panel and w.isVisible():
                w.close_animated()

    def _install_outside_filter(self) -> None:
        if self._outside_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._outside_filter_installed = True

    def _remove_outside_filter(self) -> None:
        if not self._outside_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass
        self._outside_filter_installed = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:  # noqa: N802
        if (
            self._outside_filter_installed
            and event.type() == QEvent.Type.MouseButtonPress
            and self._panel.isVisible()
        ):
            global_pos = event.globalPosition().toPoint()
            if self._panel.card_global_rect().contains(QPointF(global_pos)):
                return False
            self_rect = QRectF(
                QPointF(self.mapToGlobal(QPoint(0, 0))),
                self.size(),
            )
            if self_rect.contains(QPointF(global_pos)):
                return False
            self._panel.close_animated()
        return False

    def _on_hex_text_edited(self, text: str) -> None:
        stripped = text.strip()
        if not stripped:
            self._hex_input.error = False
            return
        raw = stripped.lstrip("#")
        invalid_chars = any(ch not in "0123456789abcdefABCDEF" for ch in raw)
        self._hex_input.error = invalid_chars or len(raw) > (8 if self._alpha_enabled else 6)

    def _on_hex_edited(self) -> None:
        raw = self._hex_input.text().strip()
        parsed = _try_rgba_from_hex(raw)
        self._hex_input.error = False
        if parsed is None:
            self._hex_input.setText(self._format_color())
            return
        r, g, b, a = parsed
        if not self._alpha_enabled:
            a = 255
        self._color = QColor(r, g, b, a)
        formatted = self._format_color()
        self._preview.set_color(self._color)
        self._hex_input.setText(formatted)
        self._panel.set_color(formatted)
        self.color_changed.emit(formatted)

    def _on_panel_color(self, hex_color: str) -> None:
        r, g, b, a = _rgba_from_hex(hex_color)
        if not self._alpha_enabled:
            a = 255
        self._color = QColor(r, g, b, a)
        formatted = self._format_color()
        self._preview.set_color(self._color)
        self._hex_input.error = False
        self._hex_input.setText(formatted)
        self.color_changed.emit(formatted)

    def _on_panel_closed(self) -> None:
        """弹层关闭：以面板最终色同步控件（幂等：无差异不发信号）。"""
        self._remove_outside_filter()
        try:
            final_hex = self._panel.current_hex()
        except (RuntimeError, AttributeError):
            return
        if final_hex.upper() == self._hex_input.text().upper():
            return
        r, g, b, a = _rgba_from_hex(final_hex)
        if not self._alpha_enabled:
            a = 255
        self._color = QColor(r, g, b, a)
        formatted = self._format_color()
        self._preview.set_color(self._color)
        self._hex_input.error = False
        self._hex_input.setText(formatted)
        self.color_changed.emit(formatted)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._remove_outside_filter()
        self._panel.hide()
        super().closeEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._remove_outside_filter()
        self._panel.hide()
        super().hideEvent(event)
