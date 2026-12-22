"""WinUI 3 风格下拉菜单组件（StyledComboBox）。

特性：
- 触发器与弹层均采用纯 ``QPainter`` 自绘，契合项目内 ``StyledButton`` /
  ``StyledContextMenu`` 的 WinUI 3 视觉语言与动画节奏；
- 弹层配备预烘焙软阴影（``paint_utils.render_soft_shadow``）、1px 细腻边框、
  智能上下翻转定位与屏幕边界钳制；
- 选中项采用**整行强调色高亮背景**（配 ``tm.readable_on`` 自适应高对比度文字与
  右侧细腻勾选图标），不使用左侧垂直药丸指示器；
- 全量接入 ``theme.tm`` 语义配色与动态信号（``theme_changed`` / ``colors_updated``），
  深浅主题与自定义强调色切换即时生效；
- 超过最大可见条目时自动启用平滑滚动并复用 ``StyledScrollBar``，支持完整键盘导航
  （未展开 ``↑↓`` 直接步进，``Space``/``Enter`` 展开，展开后 ``↑↓``/``Home``/``End``/
  ``PageUp``/``PageDown``/``Enter``/``Esc``），修复含 ``---`` 分隔项时的索引对齐问题；
- 保留无框标题模式（``title`` + ``flat``）及全部公开 API，向后兼容现有调用方。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QParallelAnimationGroup,
    QPoint,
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
    QPainterPath,
    QPaintEvent,
    QPen,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from sopeek.ui.components.paint_utils import (
    draw_checkmark,
    render_soft_shadow,
    shadow_padding,
)
from sopeek.ui.components.styled_button import compute_press_inset, lerp_color
from sopeek.ui.components.styled_scroll_area import StyledScrollBar
from sopeek.utils.animation_settings import is_animation_enabled
from theme import tm


# ── WinUI 3 下拉菜单设计常量 ────────────────────────────────────────
_FONT_FAMILY = "Microsoft YaHei UI"

POPUP_RADIUS = 8           # 弹层卡片圆角（px）
ITEM_RADIUS = 5            # 选项胶囊圆角（px）
POPUP_PAD_X = 4            # 卡片内左右边距（px）
POPUP_PAD_Y = 4            # 卡片内上下边距（px）
ITEM_HEIGHT = 32           # 选项行高（px）
ITEM_SPACING = 2           # 选项间距（px）
ITEM_PAD_X = 10            # 选项文本左右内边距（px）
CHECK_SLOT_W = 22          # 右侧选中勾号预留槽宽（px）
DIVIDER_HEIGHT = 9         # 分隔线行总高度（px）
DIVIDER_MARGIN_X = 10      # 分隔线水平内缩（px）
MAX_VISIBLE_ITEMS = 8      # 弹层最多直接展示的选项数（超出滚动）
POPUP_GAP = 4              # 弹层与触发器之间的垂直间距（px）
SCREEN_MARGIN = 8          # 弹层距屏幕可用区边缘的最小留白（px）

SHADOW_BLUR = 14           # 预烘焙软阴影模糊直径（px）
SHADOW_OFFSET_Y = 4        # 软阴影垂直偏移（px）
SHADOW_PAD = 6             # 传给 shadow_padding 的最小透明边距（px）

OPEN_DURATION = 160        # 弹层展开动画时长（ms）
CLOSE_DURATION = 120       # 弹层收起动画时长（ms）
SLIDE_OFFSET_OPEN = 8      # 展开微位移（px）
SLIDE_OFFSET_CLOSE = 5     # 收起微位移（px）
HOVER_DURATION = 140       # 悬停过渡动画时长（ms）
PRESS_DURATION = 90        # 按压微缩动画时长（ms）
CHEVRON_DURATION = 200     # 箭头旋转动画时长（ms）

_KEYBOARD_FOCUS_REASONS = (
    Qt.FocusReason.TabFocusReason,
    Qt.FocusReason.BacktabFocusReason,
    Qt.FocusReason.ShortcutFocusReason,
)


def _make_font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """按像素口径构造统一字体，避免高 DPI 下点值字号漂移。"""
    font = QFont(_FONT_FAMILY)
    font.setPixelSize(max(9, int(pixel_size)))
    font.setWeight(weight)
    return font


def _animations_allowed() -> bool:
    """检查全局 UI 动画开关（读取失败时默认启用）。"""
    try:
        return bool(is_animation_enabled("ui_animations", True))
    except Exception:
        return True


def _draw_winui_chevron(
    painter: QPainter,
    cx: float,
    cy: float,
    half_w: float,
    half_h: float,
    color: QColor,
    angle_deg: float = 0.0,
    pen_width: float = 1.5,
) -> None:
    """绘制 WinUI 3 风格的细腻圆头 V 形下拉箭头，并支持围绕中心旋转。"""
    painter.save()
    painter.setRenderHint(QPainter.Antialiasing)
    painter.translate(cx, cy)
    if angle_deg:
        painter.rotate(angle_deg)
    pen = QPen(color, pen_width, Qt.SolidLine, Qt.RoundCap, Qt.RoundJoin)
    painter.setPen(pen)
    painter.setBrush(Qt.NoBrush)
    path = QPainterPath()
    path.moveTo(QPointF(-half_w, -half_h))
    path.lineTo(QPointF(0.0, half_h))
    path.lineTo(QPointF(half_w, -half_h))
    painter.drawPath(path)
    painter.restore()


# ── Popup item widget ────────────────────────────────────────

class _ComboItemWidget(QWidget):
    """下拉弹层中的单个条目。

    视觉规范：
    - 选中态：整行使用强调色背景（``tm.accent`` → 悬停 ``tm.accent_hover`` →
      按压 ``tm.accent_active``），文字与右侧勾选图标使用 ``tm.readable_on(bg)``
      保证深浅任意强调色下高对比度；不绘制左侧垂直小药丸指示器。
    - 未选中态：透明底，悬停时平滑浮现中性微高光圆角底，按压时略加深。
    """

    clicked = Signal()
    hovered = Signal()

    def __init__(self, text: str, selected: bool, font_size: float, parent=None):
        super().__init__(parent)
        self._text = text
        self._selected = bool(selected)
        self._font_size = int(font_size)
        self._hover_progress = 0.0
        self._press_progress = 0.0
        self._pressed = False

        self.setFixedHeight(ITEM_HEIGHT)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setCursor(Qt.PointingHandCursor)

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(HOVER_DURATION)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(PRESS_DURATION)
        self._press_anim.setEasingCurve(QEasingCurve.OutCubic)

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

    def set_selected(self, selected: bool) -> None:
        """更新选中态并重绘（键盘导航或点击切换时调用）。"""
        selected = bool(selected)
        if self._selected != selected:
            self._selected = selected
            self.update()

    def _animate_prop(self, anim: QPropertyAnimation, current: float, target: float) -> None:
        anim.stop()
        if not _animations_allowed():
            prop = bytes(anim.propertyName()).decode("ascii")
            setattr(self, prop, target)
            return
        anim.setStartValue(current)
        anim.setEndValue(target)
        anim.start()

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = float(self.width()), float(self.height())
        rect = QRectF(0.0, 0.0, w, h)
        is_dark = tm.is_dark_theme()

        # 1) 背景填充
        if self._selected:
            # 整行强调色高亮：常规 → 悬停微调 → 按压加深
            base_bg = tm.accent
            hover_bg = tm.accent_hover
            press_bg = tm.accent_active
            bg = lerp_color(base_bg, hover_bg, self._hover_progress)
            if self._press_progress > 0.0:
                bg = lerp_color(bg, press_bg, self._press_progress)

            p.setPen(Qt.NoPen)
            p.setBrush(bg)
            p.drawRoundedRect(rect, float(ITEM_RADIUS), float(ITEM_RADIUS))

            # 柔和内高光描边，提升 WinUI 3 强调胶囊质感
            edge_color = (
                tm.alpha_of(tm.white, 14) if is_dark else tm.alpha_of(tm.white, 22)
            )
            p.setPen(QPen(edge_color, 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(
                rect.adjusted(0.5, 0.5, -0.5, -0.5),
                float(ITEM_RADIUS) - 0.5,
                float(ITEM_RADIUS) - 0.5,
            )

            fg_color = tm.readable_on(bg)
        else:
            if self._hover_progress > 0.0 or self._press_progress > 0.0:
                if is_dark:
                    hover_target = tm.alpha_of(tm.fill, 72)
                    press_target = tm.alpha_of(tm.fill, 46)
                else:
                    hover_target = tm.alpha_of(tm.text, 6)
                    press_target = tm.alpha_of(tm.text, 10)
                bg = lerp_color(tm.transparent, hover_target, self._hover_progress)
                if self._press_progress > 0.0:
                    bg = lerp_color(bg, press_target, self._press_progress)
                p.setPen(Qt.NoPen)
                p.setBrush(bg)
                p.drawRoundedRect(rect, float(ITEM_RADIUS), float(ITEM_RADIUS))

            fg_color = tm.text

        # 2) 文本绘制（自动省略防止与右侧勾号重叠）
        font = _make_font(
            self._font_size,
            QFont.Weight.Medium if self._selected else QFont.Weight.Normal,
        )
        p.setFont(font)
        fm = QFontMetrics(font)

        right_reserve = CHECK_SLOT_W + ITEM_PAD_X if self._selected else ITEM_PAD_X
        text_w = max(0.0, w - ITEM_PAD_X - right_reserve)
        text_rect = QRectF(float(ITEM_PAD_X), 0.0, text_w, h)
        elided = fm.elidedText(self._text, Qt.ElideRight, int(text_w))

        p.setPen(fg_color)
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, elided)

        # 3) 选中态右侧细腻勾选图标
        if self._selected and w >= ITEM_PAD_X * 2 + CHECK_SLOT_W:
            check_size = 12.0
            check_rect = QRectF(
                w - ITEM_PAD_X - check_size - 2.0,
                (h - check_size) / 2.0,
                check_size,
                check_size,
            )
            draw_checkmark(p, check_rect, fg_color, pen_width=1.7)

        p.end()

    def enterEvent(self, event) -> None:
        self._animate_prop(self._hover_anim, self._hover_progress, 1.0)
        self.hovered.emit()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._pressed = False
        self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
        self._animate_prop(self._press_anim, self._press_progress, 0.0)
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self._animate_prop(self._press_anim, self._press_progress, 1.0)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton and self._pressed:
            self._pressed = False
            self._animate_prop(self._press_anim, self._press_progress, 0.0)
            if self.rect().contains(event.position().toPoint()):
                self.clicked.emit()
            event.accept()
            return
        super().mouseReleaseEvent(event)


# ── Popup divider widget ─────────────────────────────────────

class _ComboDivider(QWidget):
    """下拉弹层分隔线。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(DIVIDER_HEIGHT)
        self.setAttribute(Qt.WA_StyledBackground, False)

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        sep_color = (
            tm.alpha_of(tm.white, 10) if tm.is_dark_theme() else tm.alpha_of(tm.text, 10)
        )
        y = self.height() / 2.0
        p.setPen(QPen(sep_color, 1.0))
        p.drawLine(
            QPointF(float(DIVIDER_MARGIN_X), y),
            QPointF(float(self.width() - DIVIDER_MARGIN_X), y),
        )
        p.end()


# ── Popup scroll container ───────────────────────────────────

class _ComboScrollArea(QScrollArea):
    """弹层内部透明滚动容器，复用项目 ``StyledScrollBar``。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFrameShape(QFrame.NoFrame)
        self.setWidgetResizable(True)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setFocusPolicy(Qt.NoFocus)

        self.setAutoFillBackground(False)
        self.viewport().setAutoFillBackground(False)
        self.setStyleSheet("background: transparent; border: none;")
        self.viewport().setStyleSheet("background: transparent; border: none;")

        vbar = StyledScrollBar(Qt.Vertical, self)
        self.setVerticalScrollBar(vbar)


# ── Popup window ─────────────────────────────────────────────

class _ComboPopup(QWidget):
    """WinUI 3 悬浮下拉弹层。

    - 带预烘焙软阴影与 1px 细腻描边；
    - 支持上下方向自动翻转与屏幕边界钳制；
    - 展开/收起采用纯淡入淡出 + 轻柔微位移，不挤压内部条目排版；
    - 内部索引与 ``items`` 真实下标严格一致（正确处理 ``---`` 分隔符）。
    """

    item_selected = Signal(int)

    def __init__(
        self,
        items: list,
        current_index: int,
        size: str,
        min_width: int,
        align_right: bool = False,
        parent=None,
    ):
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint,
        )
        self._items = list(items)
        self._current_index = current_index
        self._size = size
        self._min_width = int(min_width)
        self._align_right = bool(align_right)
        self._shadow_pad: int = shadow_padding(SHADOW_BLUR, SHADOW_PAD)
        self._opened_above: bool = False
        self._closing_internally: bool = False
        self._theme_connected: bool = False
        self._close_slot_connected: bool = False

        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_ShowWithoutActivating, True)
        self.setAttribute(Qt.WA_StyledBackground, False)

        font_size_map = {"sm": 12, "default": 13, "lg": 14}
        self._font_size = font_size_map.get(size, 13)

        # 外层布局：预留软阴影透明边距 + 卡片内边距
        pad = self._shadow_pad
        outer_layout = QVBoxLayout(self)
        outer_layout.setContentsMargins(
            pad + POPUP_PAD_X,
            pad + POPUP_PAD_Y,
            pad + POPUP_PAD_X,
            pad + POPUP_PAD_Y + SHADOW_OFFSET_Y,
        )
        outer_layout.setSpacing(0)

        # 滚动区域与内容容器
        self._scroll = _ComboScrollArea(self)
        self._content = QWidget()
        self._content.setAutoFillBackground(False)
        self._content.setStyleSheet("background: transparent;")
        content_layout = QVBoxLayout(self._content)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(ITEM_SPACING)

        # 真实 items 下标 → _ComboItemWidget 映射，彻底杜绝 "---" 导致的索引错位
        self._item_widgets: dict[int, _ComboItemWidget] = {}
        self._selectable_indices: list[int] = []

        for raw_idx, item in enumerate(self._items):
            if item == "---":
                divider = _ComboDivider(self._content)
                content_layout.addWidget(divider)
            else:
                w = _ComboItemWidget(
                    str(item),
                    raw_idx == self._current_index,
                    self._font_size,
                    self._content,
                )
                w.clicked.connect(lambda idx=raw_idx: self._on_item_clicked(idx))
                content_layout.addWidget(w)
                self._item_widgets[raw_idx] = w
                self._selectable_indices.append(raw_idx)

        self._scroll.setWidget(self._content)
        outer_layout.addWidget(self._scroll)

        # 计算卡片内容尺寸
        item_count = len(self._selectable_indices)
        divider_count = len(self._items) - item_count
        needs_scroll = item_count > MAX_VISIBLE_ITEMS

        if needs_scroll:
            # 超出最大可见项时，按最大可见项数限制高度并预留一点露出提示可滚动
            visible_rows = MAX_VISIBLE_ITEMS
            content_h = visible_rows * ITEM_HEIGHT + max(0, visible_rows - 1) * ITEM_SPACING + 8
        else:
            total_children = len(self._items)
            content_h = (
                item_count * ITEM_HEIGHT
                + divider_count * DIVIDER_HEIGHT
                + max(0, total_children - 1) * ITEM_SPACING
            )

        card_h = max(ITEM_HEIGHT + POPUP_PAD_Y * 2, content_h + POPUP_PAD_Y * 2)
        scrollbar_reserve = 10 if needs_scroll else 0
        estimated_w = self._estimate_width(self._items, self._font_size) + scrollbar_reserve
        card_w = max(self._min_width, estimated_w)

        self._card_w = card_w
        self._card_h = card_h
        self._target_w = card_w + pad * 2
        self._target_h = card_h + pad * 2 + SHADOW_OFFSET_Y
        self.resize(self._target_w, self._target_h)

        # 入场 / 退场动画组
        self._anim_group = QParallelAnimationGroup(self)
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self._anim_group)
        self._pos_anim = QPropertyAnimation(self, b"pos", self._anim_group)
        self._anim_group.addAnimation(self._fade_anim)
        self._anim_group.addAnimation(self._pos_anim)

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
        if self.isVisible():
            self.update()
            for w in self._item_widgets.values():
                w.update()

    # ── 尺寸估算与定位 ──────────────────────────────────────────

    def _estimate_width(self, items: list, font_size: int) -> int:
        font = _make_font(font_size, QFont.Weight.Medium)
        fm = QFontMetrics(font)
        max_text_w = 0
        for t in items:
            if t != "---":
                max_text_w = max(max_text_w, fm.horizontalAdvance(str(t)))
        return max_text_w + ITEM_PAD_X * 2 + CHECK_SLOT_W + POPUP_PAD_X * 2 + 8

    def card_global_rect(self) -> QRectF:
        """返回卡片可见本体（不含透明阴影边距）的全局矩形，用于外部点击命中测试。"""
        pad = self._shadow_pad
        top_left = self.mapToGlobal(QPoint(pad, pad))
        return QRectF(
            float(top_left.x()),
            float(top_left.y()),
            float(self._card_w),
            float(self._card_h),
        )

    def _compute_popup_pos(
        self,
        trigger_top_left: QPoint,
        trigger_size: QSize,
    ) -> tuple[QPoint, bool]:
        """计算弹层窗口最终左上角坐标与是否向上翻转。

        考虑触发器全局矩形、``align_right`` 偏好、阴影透明边距以及
        当前屏幕可用区域（自动上下翻转 + 左右钳制）。
        """
        pad = self._shadow_pad
        card_w = self._card_w
        card_h = self._card_h

        # 确定目标屏幕可用区
        trigger_center = QPoint(
            trigger_top_left.x() + trigger_size.width() // 2,
            trigger_top_left.y() + trigger_size.height() // 2,
        )
        screen = QApplication.screenAt(trigger_center) or QApplication.primaryScreen()
        avail = screen.availableGeometry() if screen is not None else None

        # 水平卡片起点
        if self._align_right:
            card_x = trigger_top_left.x() + trigger_size.width() - card_w
        else:
            card_x = trigger_top_left.x()

        # 垂直卡片起点：优先向下展开，下方不足且上方更宽裕则向上翻转
        below_y = trigger_top_left.y() + trigger_size.height() + POPUP_GAP
        above_y = trigger_top_left.y() - POPUP_GAP - card_h
        opened_above = False

        if avail is not None:
            space_below = avail.bottom() - SCREEN_MARGIN - below_y
            space_above = trigger_top_left.y() - POPUP_GAP - (avail.top() + SCREEN_MARGIN)
            if space_below < card_h and space_above > space_below:
                card_y = max(avail.top() + SCREEN_MARGIN, above_y)
                opened_above = True
            else:
                card_y = min(below_y, max(avail.top() + SCREEN_MARGIN, avail.bottom() - SCREEN_MARGIN - card_h))

            # 水平边界钳制
            min_x = avail.left() + SCREEN_MARGIN
            max_x = max(min_x, avail.right() - SCREEN_MARGIN - card_w)
            card_x = max(min_x, min(card_x, max_x))
        else:
            card_y = below_y

        # 窗口左上角需减去阴影透明边距，使卡片本体精确对齐目标位置
        return QPoint(card_x - pad, card_y - pad), opened_above

    # ── 绘制 ────────────────────────────────────────────────────

    def paintEvent(self, event: QPaintEvent) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        pad = self._shadow_pad
        card_rect = QRectF(
            float(pad),
            float(pad),
            float(self.width() - pad * 2),
            float(self.height() - pad * 2 - SHADOW_OFFSET_Y),
        )
        cw = max(1, int(round(card_rect.width())))
        ch = max(1, int(round(card_rect.height())))
        is_dark = tm.is_dark_theme()

        # 1) 预烘焙软阴影
        shadow_color = (
            tm.with_alpha(tm.black, 115) if is_dark else tm.with_alpha(tm.black, 42)
        )
        shadow_pm = render_soft_shadow(
            cw,
            ch,
            POPUP_RADIUS,
            SHADOW_BLUR,
            shadow_color,
            SHADOW_PAD,
        )
        if not shadow_pm.isNull():
            pad_eff = (shadow_pm.width() - cw) // 2
            p.drawPixmap(
                int(card_rect.x()) - pad_eff,
                int(card_rect.y()) - pad_eff + SHADOW_OFFSET_Y,
                shadow_pm,
            )

        # 2) WinUI 3 圆角卡片主体 + 1px 细腻边框（与 StyledContextMenu 统一）
        if is_dark:
            card_bg = tm.alpha_of(tm.surface, 97)
            card_border = tm.alpha_of(tm.white, 12)
        else:
            card_bg = tm.alpha_of(tm.white, 98)
            card_border = tm.alpha_of(tm.text, 12)

        p.setPen(QPen(card_border, 1.0))
        p.setBrush(card_bg)
        p.drawRoundedRect(
            card_rect.adjusted(0.5, 0.5, -0.5, -0.5),
            float(POPUP_RADIUS),
            float(POPUP_RADIUS),
        )
        p.end()

    # ── 展开 / 收起动画 ─────────────────────────────────────────

    def show_animated(
        self,
        anchor: QPoint,
        trigger_size: Optional[QSize] = None,
    ) -> None:
        """淡入 + 轻柔微位移滑入（向下弹出自上向下，向上弹出自下向上）。

        兼容旧签名 ``show_animated(anchor)``：未传 ``trigger_size`` 时将
        ``anchor`` 视为卡片左下锚点直接向下展开。
        """
        self._closing_internally = False
        self._anim_group.stop()
        if self._close_slot_connected:
            self._anim_group.finished.disconnect(self._finish_close)
            self._close_slot_connected = False

        if trigger_size is not None:
            final_pos, self._opened_above = self._compute_popup_pos(anchor, trigger_size)
        else:
            pad = self._shadow_pad
            if self._align_right:
                card_x = anchor.x() - self._card_w + self._min_width
            else:
                card_x = anchor.x()
            final_pos = QPoint(card_x - pad, anchor.y() - pad)
            self._opened_above = False

        self.resize(self._target_w, self._target_h)
        self._ensure_current_visible()

        if not _animations_allowed():
            self.move(final_pos)
            self.setWindowOpacity(1.0)
            super().show()
            return

        slide_dy = SLIDE_OFFSET_OPEN if self._opened_above else -SLIDE_OFFSET_OPEN
        start_pos = QPoint(final_pos.x(), final_pos.y() + slide_dy)

        self.move(start_pos)
        self.setWindowOpacity(0.0)
        super().show()

        self._fade_anim.setDuration(OPEN_DURATION)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._pos_anim.setDuration(OPEN_DURATION)
        self._pos_anim.setStartValue(start_pos)
        self._pos_anim.setEndValue(final_pos)
        self._pos_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._anim_group.start()

    def close_animated(self) -> None:
        """平滑淡出 + 微位移收起（不挤压内容尺寸）。"""
        if self._closing_internally:
            return
        self._closing_internally = True
        self._disconnect_theme_signals()
        self._anim_group.stop()
        if self._close_slot_connected:
            self._anim_group.finished.disconnect(self._finish_close)
            self._close_slot_connected = False

        if not _animations_allowed() or not self.isVisible():
            self.close()
            self.deleteLater()
            return

        cur_pos = QPoint(self.pos())
        slide_dy = SLIDE_OFFSET_CLOSE if self._opened_above else -SLIDE_OFFSET_CLOSE
        end_pos = QPoint(cur_pos.x(), cur_pos.y() + slide_dy)

        self._fade_anim.setDuration(CLOSE_DURATION)
        self._fade_anim.setStartValue(self.windowOpacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setEasingCurve(QEasingCurve.InCubic)

        self._pos_anim.setDuration(CLOSE_DURATION)
        self._pos_anim.setStartValue(cur_pos)
        self._pos_anim.setEndValue(end_pos)
        self._pos_anim.setEasingCurve(QEasingCurve.InCubic)

        self._anim_group.finished.connect(self._finish_close)
        self._close_slot_connected = True
        self._anim_group.start()

    def _finish_close(self) -> None:
        if self._close_slot_connected:
            self._anim_group.finished.disconnect(self._finish_close)
            self._close_slot_connected = False
        self.close()
        self.deleteLater()

    def _ensure_current_visible(self) -> None:
        """确保当前高亮项滚入可视区。"""
        widget = self._item_widgets.get(self._current_index)
        if widget is not None:
            self._scroll.ensureWidgetVisible(widget, 0, 12)

    def _on_item_clicked(self, index: int) -> None:
        self.item_selected.emit(index)

    # ── 键盘导航（由 StyledComboBox.keyPressEvent 转发） ─────────

    def handle_key(self, key: int) -> None:
        """处理弹层展开态下的按键。

        ``_ComboPopup`` 是 ``Qt.Tool`` + ``WA_ShowWithoutActivating`` 的
        顶层窗口，**键盘焦点始终留在触发器 ``StyledComboBox`` 上**，因此
        本方法由触发器转发调用，弹层自身不设焦点。
        """
        if key == Qt.Key.Key_Escape:
            self._on_item_clicked(-1)
            return
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
            self._on_item_clicked(self._current_index)
            return
        if key == Qt.Key.Key_Up:
            self._move_highlight(-1)
            return
        if key == Qt.Key.Key_Down:
            self._move_highlight(+1)
            return
        if key == Qt.Key.Key_Home:
            self._jump_highlight(first=True)
            return
        if key == Qt.Key.Key_End:
            self._jump_highlight(first=False)
            return
        if key == Qt.Key.Key_PageUp:
            self._move_highlight(-MAX_VISIBLE_ITEMS, wrap=False)
            return
        if key == Qt.Key.Key_PageDown:
            self._move_highlight(+MAX_VISIBLE_ITEMS, wrap=False)

    def _move_highlight(self, step: int, *, wrap: bool = True) -> None:
        """移动弹层内高亮（跳过 ``---`` 分隔项，可选环绕）。"""
        if not self._selectable_indices:
            return
        try:
            pos = self._selectable_indices.index(self._current_index)
        except ValueError:
            pos = 0
        count = len(self._selectable_indices)
        if wrap:
            new_pos = (pos + step) % count
        else:
            new_pos = max(0, min(count - 1, pos + step))
        self._current_index = self._selectable_indices[new_pos]
        self._refresh_item_states()
        self._ensure_current_visible()

    def _jump_highlight(self, *, first: bool) -> None:
        """跳转到首项或末项（跳过 ``---`` 分隔项）。"""
        if not self._selectable_indices:
            return
        self._current_index = (
            self._selectable_indices[0] if first else self._selectable_indices[-1]
        )
        self._refresh_item_states()
        self._ensure_current_visible()

    def _refresh_item_states(self) -> None:
        """按 ``_current_index``（真实 items 下标）刷新各项选中态。"""
        for raw_idx, widget in self._item_widgets.items():
            widget.set_selected(raw_idx == self._current_index)

    def hideEvent(self, event) -> None:
        """弹层被外部隐藏时通知触发器复位。"""
        super().hideEvent(event)
        self._disconnect_theme_signals()
        if not self._closing_internally:
            self.item_selected.emit(-1)


# ── Main combobox widget ─────────────────────────────────────

class StyledComboBox(QWidget):
    """WinUI 3 风格下拉菜单触发器与控制器。

    支持：
    - 尺寸档位：``sm`` / ``default`` / ``lg``；
    - 无框标题模式（``title`` + ``flat``）：初始仅显示标题与箭头，选择后双行居中显示；
    - 完整深浅主题与自定义强调色适配（监听 ``tm.theme_changed`` / ``tm.colors_updated``）；
    - 悬停、按压、展开、键盘焦点可见与禁用全状态视觉与动画。
    """

    selection_made = Signal(str)
    current_index_changed = Signal(int)

    SIZE_CONFIG = {
        "sm": {"h_pad": 10, "height": 30, "font_sz": 12, "rad": 6},
        "default": {"h_pad": 12, "height": 34, "font_sz": 13, "rad": 6},
        "lg": {"h_pad": 14, "height": 40, "font_sz": 14, "rad": 8},
    }

    _SIDE = 18  # 无框标题模式两侧留白（箭头与文字整体居中所需）

    def __init__(
        self,
        items: Optional[list] = None,
        size: str = "default",
        align_right: bool = False,
        parent=None,
        title: str = "",
        flat: bool = False,
    ):
        super().__init__(parent)
        self._size = size if size in self.SIZE_CONFIG else "default"
        self._items: list = list(items) if items else []
        self._current_index = self._first_selectable_index()
        self._open = False
        self._hovered = False
        self._pressed = False
        self._focus_visible = False
        self._hover_progress = 0.0
        self._press_progress = 0.0
        self._chevron_progress = 0.0  # 0.0 → 1.0 on open
        self._align_right = bool(align_right)
        self._app_filter_installed = False
        self._theme_connected = False

        # 标题模式：默认项仅显示 title（如“格式”）+ 下拉箭头；
        # 手动选择后双行显示 title / 当前项（如“格式” / “GBK”）。
        self._title = title
        # 无框模式：静态无边框背景，悬停/展开浮现 WinUI 3 ghost 胶囊底。
        self._flat = bool(flat)
        # 仅显示 title 的初始默认态：用户做过一次选择后不再自动退回。
        self._title_only = True

        cfg = self.SIZE_CONFIG[self._size]
        self.setFixedHeight(36 if self._title else cfg["height"])
        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, False)

        # 动画：悬停 / 按压微缩 / 箭头旋转
        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(HOVER_DURATION)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._press_anim = QPropertyAnimation(self, b"press_progress", self)
        self._press_anim.setDuration(PRESS_DURATION)
        self._press_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._chevron_anim = QPropertyAnimation(self, b"chevron_progress", self)
        self._chevron_anim.setDuration(CHEVRON_DURATION)
        self._chevron_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._popup: Optional[_ComboPopup] = None

        # 键盘支持：StrongFocus 才能被 Tab/setFocus 聚焦；sp_owns_keys 让全局
        # 快捷键派发器知道「本控件自己处理方向键」，避免区域层的 ↑↓ 被抢走。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setProperty("sp_owns_keys", True)

        self._connect_theme_signals()

    # ── 主题信号与生命周期 ──────────────────────────────────────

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
        """断开主题信号、移除事件过滤器并关闭弹层。"""
        self._remove_app_filter()
        self._disconnect_theme_signals()
        if self._popup is not None:
            try:
                self._popup.close()
                self._popup.deleteLater()
            except RuntimeError:
                pass
            self._popup = None

    def hideEvent(self, event) -> None:
        if self._open:
            self._close()
        super().hideEvent(event)

    def _install_app_filter(self) -> None:
        if self._app_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)
            self._app_filter_installed = True

    def _remove_app_filter(self) -> None:
        if not self._app_filter_installed:
            return
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass
        self._app_filter_installed = False

    # ── animated properties ────────────────────────────────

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

    @Property(float)
    def chevron_progress(self) -> float:
        return self._chevron_progress

    @chevron_progress.setter
    def chevron_progress(self, value: float) -> None:
        self._chevron_progress = value
        self.update()

    # ── internal helpers ───────────────────────────────────

    def _first_selectable_index(self) -> int:
        for i, item in enumerate(self._items):
            if item != "---":
                return i
        return 0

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

    # ── public API ─────────────────────────────────────────

    def addItems(self, items: list) -> None:
        self._items = list(items) if items else []
        if not (0 <= self._current_index < len(self._items)) or (
            self._items and self._items[self._current_index] == "---"
        ):
            self._current_index = self._first_selectable_index()
        self.update()

    def addItem(self, text: str) -> None:
        self._items.append(text)
        if len(self._items) == 1 and text != "---":
            self._current_index = 0
        self.update()

    def clear(self) -> None:
        self._close()
        self._items.clear()
        self._current_index = 0
        self.update()

    def currentIndex(self) -> int:
        return self._current_index

    def itemText(self, index: int) -> str:
        if 0 <= index < len(self._items):
            return str(self._items[index])
        return ""

    def setCurrentIndex(self, index: int) -> None:
        if not self._items:
            self._current_index = 0
            return
        clamped = max(0, min(int(index), len(self._items) - 1))
        if self._items[clamped] == "---":
            clamped = self._first_selectable_index()
        self._current_index = clamped
        self.current_index_changed.emit(self._current_index)
        self.update()

    def currentText(self) -> str:
        if 0 <= self._current_index < len(self._items):
            text = self._items[self._current_index]
            return "" if text == "---" else str(text)
        return ""

    def setCurrentText(self, text: str) -> None:
        if text in self._items and text != "---":
            self._current_index = self._items.index(text)
            self.current_index_changed.emit(self._current_index)
            self.update()

    def count(self) -> int:
        return len(self._items)

    def set_title_mode(self, title: str) -> None:
        """切换标题模式：非空 title 时默认项只显示 title，
        手动选择后双行显示 title / 当前项；传空串则恢复单行模式。"""
        self._title = title
        cfg = self.SIZE_CONFIG[self._size]
        self.setFixedHeight(36 if self._title else cfg["height"])
        self.update()

    def set_flat(self, flat: bool) -> None:
        """切换无框模式：True 时静态不绘制背景与边框（配合 title 模式）。"""
        self._flat = bool(flat)
        self.update()

    def reset_title_only(self) -> None:
        """恢复初始默认显示态（新预览文件）：默认项仅显示 title。"""
        self._title_only = True
        self.update()

    # ── 内容测量（无框标题模式专用）────────────────────────────

    @property
    def flat(self) -> bool:
        return self._flat

    def _fonts(self) -> tuple[QFont, QFont]:
        """返回 (title 小字, 值/主文本) 两组像素字号绘制字体。"""
        cfg = self.SIZE_CONFIG[self._size]
        title_font = _make_font(max(9, cfg["font_sz"] - 3), QFont.Weight.Normal)
        value_font = _make_font(cfg["font_sz"], QFont.Weight.Normal)
        return title_font, value_font

    def _chevron_gap(self) -> int:
        """箭头与文字之间的正常间距：约一个空格宽（4–8px）。"""
        _, value_font = self._fonts()
        fm = QFontMetrics(value_font)
        return max(4, min(int(fm.horizontalAdvance(" ")), 8))

    def showing_title_only(self) -> bool:
        """当前是否处于「仅显示 title」的初始默认态（默认项且未手动选择过）。"""
        return (
            bool(self._title)
            and self._title_only
            and self._current_index <= 0
        )

    def content_width(self) -> int:
        """无框标题模式下的紧凑宽度：较宽行文本宽 + 左右对称留白。"""
        title_font, value_font = self._fonts()
        if self._title:
            if self.showing_title_only():
                lines = [(value_font, self._title or "")]
            else:
                lines = [
                    (title_font, self._title or ""),
                    (value_font, self.currentText() or ""),
                ]
        else:
            lines = [(value_font, self.currentText() or "")]
        maxw = 0
        for font, t in lines:
            fm = QFontMetrics(font)
            maxw = max(maxw, fm.horizontalAdvance(t))
        return max(self._SIDE * 2 + maxw, 30)

    def update_size_to_content(self) -> None:
        """按当前内容自动设置紧凑宽度（仅无框标题模式生效）。"""
        if not self._title:
            return
        self.setFixedWidth(self.content_width())
        self.update()

    def sizeHint(self) -> QSize:
        cfg = self.SIZE_CONFIG[self._size]
        if self._title:
            return QSize(self.content_width(), self.height())
        _, value_font = self._fonts()
        fm = QFontMetrics(value_font)
        text = self.currentText() or "..."
        w = cfg["h_pad"] * 2 + fm.horizontalAdvance(text) + 32
        return QSize(w, cfg["height"])

    @property
    def size_variant(self) -> str:
        return self._size

    @size_variant.setter
    def size_variant(self, value: str) -> None:
        if value not in self.SIZE_CONFIG:
            return
        self._size = value
        self.setFixedHeight(36 if self._title else self.SIZE_CONFIG[value]["height"])
        self.update()

    # ── paint ──────────────────────────────────────────────

    def paintEvent(self, event: QPaintEvent) -> None:
        cfg = self.SIZE_CONFIG[self._size]
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = float(self.width()), float(self.height())
        rad = float(cfg["rad"])
        enabled = self.isEnabled()
        is_dark = tm.is_dark_theme()

        # 按压微缩内嵌量（最多 ~1.2px，提供轻巧物理按压感）
        inset = compute_press_inset(w, h, self._press_progress * 0.8) if enabled else 0.0
        box = QRectF(inset, inset, max(2.0, w - inset * 2.0), max(2.0, h - inset * 2.0))
        box_rad = max(2.0, rad - inset * 0.5)

        if not self._flat:
            self._paint_framed_background(p, box, box_rad, enabled=enabled, is_dark=is_dark)
        else:
            self._paint_flat_background(p, box, box_rad, enabled=enabled, is_dark=is_dark)

        # 文本与箭头布局
        text = self.currentText()
        title_font, value_font = self._fonts()
        chev_cx = box.right() - cfg["h_pad"] - 5.5

        text_color = tm.text if enabled else tm.text_disabled
        hint_color = tm.text_hint if enabled else tm.text_disabled

        if text and self._title:
            gap = self._chevron_gap()
            chev_half_w = 4.0
            title_fm = QFontMetrics(title_font)
            value_fm = QFontMetrics(value_font)
            if self.showing_title_only():
                maxw = value_fm.horizontalAdvance(self._title)
                p.setFont(value_font)
                p.setPen(text_color)
                p.drawText(
                    box,
                    Qt.AlignVCenter | Qt.AlignHCenter,
                    self._title,
                )
            else:
                maxw = max(
                    title_fm.horizontalAdvance(self._title),
                    value_fm.horizontalAdvance(text),
                )
                p.setFont(title_font)
                p.setPen(hint_color)
                p.drawText(
                    QRectF(box.left(), box.top(), box.width(), box.height() * 0.48),
                    Qt.AlignVCenter | Qt.AlignHCenter,
                    self._title,
                )
                p.setFont(value_font)
                p.setPen(text_color)
                p.drawText(
                    QRectF(
                        box.left(),
                        box.top() + box.height() * 0.46,
                        box.width(),
                        box.height() * 0.54,
                    ),
                    Qt.AlignVCenter | Qt.AlignHCenter,
                    text,
                )
            chev_cx = min(
                box.center().x() + maxw / 2.0 + gap + chev_half_w,
                box.right() - 5.0,
            )
        elif text:
            text_left = box.left() + cfg["h_pad"]
            text_right = chev_cx - 10.0
            tw = max(0.0, text_right - text_left)
            fm = QFontMetrics(value_font)
            elided = fm.elidedText(text, Qt.ElideRight, int(tw))
            p.setFont(value_font)
            p.setPen(text_color)
            p.drawText(
                QRectF(text_left, box.top(), tw, box.height()),
                Qt.AlignVCenter | Qt.AlignLeft,
                elided,
            )

        # WinUI 3 细腻圆头 V 形箭头（展开时平滑旋转 180°）
        if not enabled:
            chev_color = tm.text_disabled
        elif self._open:
            chev_color = tm.accent_text
        else:
            chev_color = lerp_color(tm.text_secondary, tm.text, self._hover_progress)

        _draw_winui_chevron(
            p,
            chev_cx,
            box.center().y(),
            half_w=4.0,
            half_h=2.2,
            color=chev_color,
            angle_deg=180.0 * self._chevron_progress,
            pen_width=1.5,
        )

        p.end()

    def _paint_framed_background(
        self,
        p: QPainter,
        box: QRectF,
        rad: float,
        *,
        enabled: bool,
        is_dark: bool,
    ) -> None:
        """绘制标准带框 WinUI 3 ComboBox 触发器底板与立体描边。"""
        if not enabled:
            bg = tm.alpha_of(tm.mid, 10) if is_dark else tm.alpha_of(tm.text, 4)
            border = tm.alpha_of(tm.white, 6) if is_dark else tm.alpha_of(tm.text, 8)
            p.setPen(QPen(border, 1.0))
            p.setBrush(bg)
            p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)
            return

        # 1) 背景填充：静默 → 悬停 → 展开/按压平滑插值
        if is_dark:
            bg_rest = tm.alpha_of(tm.fill, 52)
            bg_hover = tm.alpha_of(tm.fill, 78)
            bg_active = tm.alpha_of(tm.surface, 78)
        else:
            bg_rest = tm.alpha_of(tm.white, 82)
            bg_hover = tm.alpha_of(tm.white, 95)
            bg_active = tm.alpha_of(tm.surface, 86)

        bg = lerp_color(bg_rest, bg_hover, self._hover_progress)
        if self._open:
            bg = lerp_color(bg, bg_active, 0.65)
        if self._press_progress > 0.0:
            bg = lerp_color(bg, bg_active, min(1.0, self._press_progress))

        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(box, rad, rad)

        # 2) 四边均匀 1px 细腻描边（静默 → 悬停平滑过渡，展开/聚焦时呈现强调色）
        if is_dark:
            border_rest = tm.alpha_of(tm.white, 10)
            border_hover = tm.alpha_of(tm.white, 18)
        else:
            border_rest = tm.alpha_of(tm.text, 10)
            border_hover = tm.alpha_of(tm.text, 18)

        if self._open or self._focus_visible:
            border = tm.accent_alpha(190 if is_dark else 210)
        else:
            border = lerp_color(border_rest, border_hover, self._hover_progress)

        p.setPen(QPen(border, 1.0))
        p.setBrush(Qt.NoBrush)
        p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)

    def _paint_flat_background(
        self,
        p: QPainter,
        box: QRectF,
        rad: float,
        *,
        enabled: bool,
        is_dark: bool,
    ) -> None:
        """无框标题模式：静默透明，悬停/展开/聚焦时浮现柔和 WinUI 3 ghost 胶囊底。"""
        if not enabled:
            return
        active_t = max(self._hover_progress, 1.0 if self._open else 0.0)
        if active_t <= 0.0 and not self._focus_visible:
            return

        hover_fill = tm.alpha_of(tm.text, 10 if is_dark else 7)
        open_fill = tm.alpha_of(tm.text, 14 if is_dark else 10)
        bg = lerp_color(tm.transparent, hover_fill, active_t)
        if self._open:
            bg = open_fill

        p.setPen(Qt.NoPen)
        p.setBrush(bg)
        p.drawRoundedRect(box, rad, rad)

        if self._open or self._focus_visible:
            p.setPen(QPen(tm.accent_alpha(120 if is_dark else 140), 1.0))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(box.adjusted(0.5, 0.5, -0.5, -0.5), rad, rad)

    # ── mouse / wheel / focus / hover ──────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if not self.isEnabled():
            event.ignore()
            return
        if event.button() == Qt.LeftButton:
            self._pressed = True
            self._focus_visible = False
            self._animate_prop(self._press_anim, self._press_progress, 1.0, duration=PRESS_DURATION, curve=QEasingCurve.OutCubic)
            self._toggle()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._pressed:
            self._pressed = False
            self._animate_prop(self._press_anim, self._press_progress, 0.0, duration=140, curve=QEasingCurve.OutBack)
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
                self._close()
                self._hover_progress = 0.0
                self._press_progress = 0.0
                self.setCursor(Qt.ArrowCursor)
            else:
                self.setCursor(Qt.PointingHandCursor)
            self.update()
        super().changeEvent(event)

    def wheelEvent(self, event: QWheelEvent) -> None:
        # 展开时不抢占滚轮（交给弹层内部滚动）；未展开且未获焦时不误改值
        if self._open or not self.hasFocus() or not self.isEnabled():
            event.ignore()
            return
        delta = event.angleDelta().y()
        if delta > 0:
            self._step_index(-1)
            event.accept()
        elif delta < 0:
            self._step_index(+1)
            event.accept()
        else:
            event.ignore()

    # ── keyboard ───────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 虚函数名
        """键盘操作：↑↓ 切换值、Space/Enter 展开、展开后交给弹层导航。

        未展开时 ``↑`` / ``↓`` **直接在当前值上切换**（不展开弹层），
        ``Space`` / ``Enter`` / ``Alt+↓`` 展开；展开后 ``↑↓`` / ``Home`` /
        ``End`` / ``PageUp`` / ``PageDown`` 移动高亮、``Enter`` / ``Space``
        选中、``Esc`` 取消（不改变当前值）。
        """
        if not self.isEnabled():
            super().keyPressEvent(event)
            return

        key = event.key()
        if self._open:
            popup = self._popup
            if popup is not None:
                popup.handle_key(key)
                event.accept()
                return
        else:
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Space):
                self._open_popup()
                event.accept()
                return
            if key == Qt.Key.Key_Down and (event.modifiers() & Qt.KeyboardModifier.AltModifier):
                self._open_popup()
                event.accept()
                return
            if key == Qt.Key.Key_Up:
                self._step_index(-1)
                event.accept()
                return
            if key == Qt.Key.Key_Down:
                self._step_index(+1)
                event.accept()
                return
            if key == Qt.Key.Key_Escape:
                event.accept()
                return
        super().keyPressEvent(event)

    def _step_index(self, step: int) -> None:
        """在当前值上直接步进（跳过 ``---`` 分隔项并环绕）。"""
        n = len(self._items)
        if n <= 0:
            return
        idx = self._current_index
        for _ in range(n):
            idx = (idx + step) % n
            if self._items[idx] != "---":
                break
        else:
            return
        if idx == self._current_index:
            return
        self._current_index = idx
        self._title_only = False
        self.current_index_changed.emit(idx)
        self.selection_made.emit(self.currentText())
        self.update()

    def enterEvent(self, event) -> None:
        self._hovered = True
        if self.isEnabled():
            self._animate_prop(self._hover_anim, self._hover_progress, 1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hovered = False
        self._pressed = False
        self._animate_prop(self._hover_anim, self._hover_progress, 0.0)
        self._animate_prop(self._press_anim, self._press_progress, 0.0)
        super().leaveEvent(event)

    # ── popup management ───────────────────────────────────

    def _toggle(self) -> None:
        if self._open:
            self._close()
        else:
            self._open_popup()

    def _open_popup(self) -> None:
        if not self.isEnabled() or not self._items:
            return
        if self._popup is not None:
            self._popup.close_animated()
            self._popup = None

        self._open = True
        self._animate_chevron(1.0)
        self.update()

        popup = _ComboPopup(
            self._items,
            self._current_index,
            self._size,
            self.width(),
            self._align_right,
        )
        popup.item_selected.connect(self._on_item_selected)
        self._popup = popup

        self._install_app_filter()

        trigger_top_left = self.mapToGlobal(QPoint(0, 0))
        popup.show_animated(trigger_top_left, self.size())

    def _close(self) -> None:
        self._remove_app_filter()
        if self._popup is not None:
            popup = self._popup
            self._popup = None
            try:
                popup.close_animated()
            except RuntimeError:
                pass
        self._open = False
        self._animate_chevron(0.0)
        self.update()

    def _on_item_selected(self, index: int) -> None:
        if index == -1:
            # 弹层外部取消（点击外部 / Esc / 失活）
            self._close()
            return
        if not (0 <= index < len(self._items)) or self._items[index] == "---":
            self._close()
            return
        self._current_index = index
        # 用户在下拉中做出过选择（含再次选择默认项）后，
        # 不再退回“仅显示 title”的初始默认态。
        self._title_only = False
        self.current_index_changed.emit(index)
        self.selection_made.emit(self.currentText())
        self._close()

    def _animate_chevron(self, target: float) -> None:
        self._animate_prop(
            self._chevron_anim,
            self._chevron_progress,
            target,
            duration=CHEVRON_DURATION,
            curve=QEasingCurve.OutCubic,
        )

    def eventFilter(self, obj, event: QEvent) -> bool:
        """应用级事件过滤：点击外部或主窗口失活/移动时自动收起弹层。"""
        if not self._open or self._popup is None:
            return super().eventFilter(obj, event)

        ev_type = event.type()
        if ev_type == QEvent.ApplicationDeactivate:
            self._close()
            return False

        if ev_type == QEvent.Move and obj is self.window():
            self._close()
            return False

        if ev_type in (QEvent.MouseButtonPress, QEvent.TouchBegin):
            if isinstance(event, QMouseEvent):
                global_pos = event.globalPosition().toPoint()
                # 点击触发器自身：放行给 _toggle() 处理关闭
                if self.rect().contains(self.mapFromGlobal(global_pos)):
                    return False
                # 点击弹层卡片本体内部：放行给条目或滚动条处理
                if self._popup.card_global_rect().contains(QPointF(global_pos)):
                    return False
                # 点击两者之外（含透明阴影区）：关闭弹层
                self._close()
                return True
        return super().eventFilter(obj, event)
