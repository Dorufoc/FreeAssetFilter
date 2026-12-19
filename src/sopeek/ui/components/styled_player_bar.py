"""Styled Player Bar component - matches web player-bar exactly."""

from PySide6.QtWidgets import (
    QWidget, QHBoxLayout, QVBoxLayout, QLabel,
    QApplication, QSizePolicy, QProgressBar, QLayout,
)
from PySide6.QtCore import (
    Qt, Signal, QRect, QRectF, QPoint, QPointF, QSize, QPropertyAnimation,
    QVariantAnimation, QAbstractAnimation, QEasingCurve, QTimer, QEvent,
)
from PySide6.QtGui import (
    QPainter, QPaintEvent, QFont, QFontMetrics, QMouseEvent, QKeyEvent,
    QPen, QCursor, QColor, QPixmap, QPainterPath,
)
from dataclasses import dataclass
from typing import Callable, Optional
import time

from components.styled_button import StyledButton
from components.styled_floating_panel import FloatingPanel
from components.paint_utils import render_soft_shadow, shadow_padding
from sopeek.ui.components.icon_utils import render_svg_icon
from components.styled_slider import StyledSlider
from theme import tm
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek._paths import icons_dir


# ═══════════════════════════════════════════════════════════════
#  Popup Helpers — WinUI 3 Flyout 风格
# ═══════════════════════════════════════════════════════════════
#
# 设计口径（对齐 WinUI 3 MenuFlyout / Flyout）：
# - 卡片：8px 圆角（OverlayCornerRadius）+ 1px 卡片描边 + 预烘焙柔和阴影，
#   背景与控制栏同为 surface 95%，浅深主题统一 alpha，仅反转亮度；
# - 菜单项：4px 圆角（ControlCornerRadius），悬停/按下为淡入的轻量填充，
#   选中项为「轻染底 + 左侧 3×16 强调色竖条」（WinUI ListView 选中态）；
# - 动画：打开 = 位移 12px + 淡入，250ms 减速曲线 cubic-bezier(0,0,0,1)；
#   关闭 = 回退 6px + 淡出，120ms 加速曲线 cubic-bezier(1,0,1,1)。
#   只动窗口位置与不透明度，不再逐帧改变窗口尺寸，避免布局抖动；
# - 行为：点击外部 / Esc 轻量关闭（light dismiss），菜单在按键释放时触发，
#   支持 ↑↓ / Home / End / Enter / Space 键盘导航，选择后自动收起。

_FONT_FAMILY = "Microsoft YaHei UI"
_FLYOUT_RADIUS = 8          # WinUI OverlayCornerRadius
_ITEM_RADIUS = 4            # WinUI ControlCornerRadius
_FLYOUT_PADDING = 4         # MenuFlyoutPresenter 内边距
_FLYOUT_GAP = 6             # 卡片与触发按钮的间距
_SHADOW_BLUR = 12
_SHADOW_OFFSET_Y = 2
_OPEN_SLIDE_PX = 12
_CLOSE_SLIDE_PX = 6
_OPEN_MS = 250
_FADE_IN_MS = 150
_CLOSE_MS = 120
_COLLAPSE_MS = 167
_HOVER_FADE_MS = 100


def _bezier_curve(x1: float, y1: float, x2: float, y2: float) -> QEasingCurve:
    """构造 CSS 风格 cubic-bezier 缓动曲线（WinUI KeySpline 等价）。"""
    curve = QEasingCurve(QEasingCurve.BezierSpline)
    curve.addCubicBezierSegment(QPointF(x1, y1), QPointF(x2, y2), QPointF(1.0, 1.0))
    return curve


def _decelerate_curve() -> QEasingCurve:
    """WinUI ControlFastOutSlowInKeySpline：cubic-bezier(0, 0, 0, 1)。"""
    return _bezier_curve(0.0, 0.0, 0.0, 1.0)


def _accelerate_curve() -> QEasingCurve:
    """WinUI 退出曲线：cubic-bezier(1, 0, 1, 1)。"""
    return _bezier_curve(1.0, 0.0, 1.0, 1.0)


def _font(point_size: float = 10, weight: QFont.Weight = QFont.Normal) -> QFont:
    """弹窗统一字体（与 StyledButton 的 10pt 正文字号保持一致）。"""
    font = QFont(_FONT_FAMILY)
    font.setPointSizeF(point_size)
    font.setWeight(weight)
    return font


def _flyout_fill() -> QColor:
    """浮层卡片底色（与控制栏背景同口径：surface 95%）。"""
    return tm.alpha_of(tm.surface, 95)


def _item_hover_fill() -> QColor:
    """菜单项悬停底（WinUI SubtleFillColorSecondary：中性轻盖，不与选中强调色混淆）。"""
    if tm.is_dark_theme():
        return tm.alpha_of(tm.fill, 60)
    return tm.alpha_of(tm.text, 7)


def _item_pressed_fill() -> QColor:
    """菜单项按下底（WinUI SubtleFillColorTertiary：比悬停略实一档）。"""
    if tm.is_dark_theme():
        return tm.alpha_of(tm.fill, 85)
    return tm.alpha_of(tm.text, 12)


def _item_selected_fill() -> QColor:
    """菜单项选中底（强调色轻染）。"""
    return tm.alpha_of(tm.accent, 16 if tm.is_dark_theme() else 12)


def _scaled_alpha(color: QColor, factor: float) -> QColor:
    """返回按 *factor* 缩放 alpha 后的颜色拷贝（不修改共享缓存对象）。"""
    c = QColor(color)
    c.setAlphaF(max(0.0, min(1.0, c.alphaF() * factor)))
    return c


def _paint_menu_item_background(
    p: QPainter,
    rect: QRectF,
    *,
    selected: bool = False,
    hover: float = 0.0,
    pressed: bool = False,
) -> None:
    """绘制 WinUI 风格菜单项底板（选中底 + 悬停/按下层 + 选中竖条）。"""
    p.save()
    p.setPen(Qt.NoPen)
    if selected:
        p.setBrush(_item_selected_fill())
        p.drawRoundedRect(rect, _ITEM_RADIUS, _ITEM_RADIUS)
    if pressed:
        p.setBrush(_item_pressed_fill())
        p.drawRoundedRect(rect, _ITEM_RADIUS, _ITEM_RADIUS)
    elif hover > 0.0:
        p.setBrush(_scaled_alpha(_item_hover_fill(), hover))
        p.drawRoundedRect(rect, _ITEM_RADIUS, _ITEM_RADIUS)
    if selected:
        pill_h = min(16.0, rect.height() - 12.0)
        pill = QRectF(rect.left(), rect.center().y() - pill_h / 2.0, 3.0, pill_h)
        p.setBrush(tm.accent)
        p.drawRoundedRect(pill, 1.5, 1.5)
    p.restore()


class _HoverFader:
    """按行 key 维护悬停进度（0→1 淡入 / 1→0 淡出），驱动自绘菜单的悬停动画。"""

    def __init__(self, widget: QWidget, duration_ms: int = _HOVER_FADE_MS):
        self._widget = widget
        self._duration = max(1, int(duration_ms))
        self._values: dict = {}
        self._target = None
        self._last_tick = 0.0
        self._timer = QTimer(widget)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)

    @property
    def target(self):
        """当前悬停（或键盘聚焦）的行 key。"""
        return self._target

    def value(self, key) -> float:
        """返回行 *key* 的悬停进度（0.0–1.0）。"""
        return self._values.get(key, 0.0)

    def set_target(self, key) -> None:
        """切换悬停目标（None 表示无悬停），启动过渡。"""
        if key == self._target:
            return
        self._target = key
        if key is not None:
            self._values.setdefault(key, 0.0)
        if not self._timer.isActive():
            self._last_tick = time.monotonic()
            self._timer.start()

    def stop(self) -> None:
        """停止过渡并清空状态（弹窗隐藏时调用）。"""
        self._timer.stop()
        self._values.clear()
        self._target = None

    def _tick(self) -> None:
        now = time.monotonic()
        step = (now - self._last_tick) * 1000.0 / self._duration
        self._last_tick = now
        settled = True
        for key in list(self._values):
            goal = 1.0 if key == self._target else 0.0
            cur = self._values[key]
            nxt = min(goal, cur + step) if goal > cur else max(goal, cur - step)
            if nxt <= 0.0 and key != self._target:
                del self._values[key]
                continue
            self._values[key] = nxt
            if nxt != goal:
                settled = False
        self._widget.update()
        if settled:
            self._timer.stop()


class _PlayerPopup(FloatingPanel):
    """在锚点上方弹出的播放器控制浮层基类（音量/倍速/设置弹窗共用）。

    基于公共 :class:`FloatingPanel`（frameless 半透明 Tool 窗口），在其上叠加
    WinUI 3 Flyout 外观：窗口四周预留透明阴影边距，真正的卡片区域由
    :meth:`card_rect` 给出；``show_animated`` / ``close_animated`` 改为
    「位移 + 淡入淡出」动画。尺寸相关接口（``set_card_size`` /
    ``card_size`` / ``show_animated`` 的宽高参数）一律指**卡片**尺寸，
    不含阴影边距。

    面板是独立 Tool 窗口且不抢焦点，外部点击与 Esc 由应用级事件过滤捕获
    并轻量关闭，不影响控制栏自身的点击/悬浮逻辑。
    """

    def __init__(self, parent=None):
        super().__init__(
            parent,
            radius=_FLYOUT_RADIUS,
            padding=_FLYOUT_PADDING,
            dismiss_on_outside_click=True,
            dismiss_on_escape=True,
        )
        self._margin = shadow_padding(_SHADOW_BLUR, 0)
        self._shadow_key = None
        self._shadow_pix = QPixmap()
        self._anchor_mode = "bottom-center"
        self._final_pos = QPoint()
        # 打开/关闭只动窗口位置，不再动画窗口尺寸（避免布局逐帧重排）
        self._slide.setPropertyName(b"pos")
        self.setMouseTracking(True)
        self.set_card_size(200, 100)
        tm.theme_changed.connect(self._on_theme_changed)

    # ── 卡片几何 ────────────────────────────────────────────────

    def card_rect(self) -> QRectF:
        """卡片在窗口内的矩形（窗口四周是透明阴影边距）。"""
        m = self._margin
        return QRectF(
            m, m, max(0, self.width() - 2 * m), max(0, self.height() - 2 * m)
        )

    def card_size(self) -> QSize:
        """卡片尺寸（不含阴影边距）。"""
        m = self._margin
        return QSize(max(0, self.width() - 2 * m), max(0, self.height() - 2 * m))

    def set_card_size(self, w: int, h: int) -> None:
        """按卡片尺寸设置窗口尺寸（自动加上阴影边距）。"""
        m = self._margin
        self.resize(int(w) + 2 * m, int(h) + 2 * m)

    def _slide_direction(self) -> int:
        """位移方向：+1 表示卡片在锚点上方（自下而上滑入），-1 反之。"""
        return -1 if self._anchor_mode.startswith("top") else 1

    def _card_target_rect(
        self, anchor_global: QPoint, w: int, h: int, anchor_mode: str
    ) -> QRect:
        """按锚点模式计算卡片目标矩形，并钳制到锚点所在屏幕的可用区域。"""
        ax, ay = anchor_global.x(), anchor_global.y()
        if anchor_mode == "bottom-right":
            x = ax - w
        elif anchor_mode == "bottom-left":
            x = ax
        else:
            x = ax - w // 2
        if anchor_mode.startswith("top"):
            y = ay + _FLYOUT_GAP
        else:
            y = ay - _FLYOUT_GAP - h
        screen = QApplication.screenAt(anchor_global) or QApplication.primaryScreen()
        if screen is not None:
            sg = screen.availableGeometry()
            x = max(sg.left() + 4, min(x, sg.right() + 1 - w - 4))
            y = max(sg.top() + 4, min(y, sg.bottom() + 1 - h - 4))
        return QRect(x, y, w, h)

    # ── 展开 / 关闭动画 ─────────────────────────────────────────

    def show_animated(
        self,
        anchor_global: QPoint,
        popup_w: int,
        popup_h: int,
        anchor_mode: str = "bottom-center",
    ):
        """位移 12px + 淡入展开（WinUI Flyout 打开动画）。

        Args:
            anchor_global: 全局坐标锚点（按钮上缘中点 / 右上角）。
            popup_w: 卡片宽度（不含阴影边距）。
            popup_h: 卡片高度（不含阴影边距）。
            anchor_mode: ``bottom-center`` / ``bottom-right`` /
                ``bottom-left`` / ``top-center``。
        """
        self._anchor_mode = anchor_mode
        card = self._card_target_rect(anchor_global, int(popup_w), int(popup_h), anchor_mode)
        m = self._margin
        final = QPoint(card.x() - m, card.y() - m)
        self._final_pos = final
        start = final + QPoint(0, _OPEN_SLIDE_PX * self._slide_direction())

        self._closing = False
        self._closed_notified = False
        self._fade.stop()
        self._slide.stop()
        self._detach_close_anim_handler()

        self.setGeometry(QRect(start, QSize(card.width() + 2 * m, card.height() + 2 * m)))
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()

        self._fade.setDuration(_FADE_IN_MS)
        self._fade.setEasingCurve(QEasingCurve.OutCubic)
        self._fade.setStartValue(0.0)
        self._fade.setEndValue(1.0)

        self._slide.setDuration(_OPEN_MS)
        self._slide.setEasingCurve(_decelerate_curve())
        self._slide.setStartValue(start)
        self._slide.setEndValue(final)

        self._fade.start()
        self._slide.start()

    def close_animated(self):
        """回退 6px + 淡出（120ms），完成后隐藏并发射 ``closed``。"""
        if self._closing:
            return
        if not self.isVisible():
            self._finalize_close()
            return

        self._closing = True
        self._fade.stop()
        self._fade.setDuration(_CLOSE_MS)
        self._fade.setEasingCurve(QEasingCurve.Linear)
        self._fade.setStartValue(self.windowOpacity())
        self._fade.setEndValue(0.0)

        self._slide.stop()
        self._slide.setDuration(_CLOSE_MS)
        self._slide.setEasingCurve(_accelerate_curve())
        self._slide.setStartValue(self.pos())
        self._slide.setEndValue(
            self.pos() + QPoint(0, _CLOSE_SLIDE_PX * self._slide_direction())
        )

        if not self._close_anim_connected:
            self._slide.finished.connect(self._on_close_anim_finished)
            self._close_anim_connected = True
        self._fade.start()
        self._slide.start()

    def _settle_open_slide(self) -> None:
        """打开位移动画仍在进行时立即落位（尺寸变化前调用，防止位置被动画覆盖）。"""
        if self._closing:
            return
        if self._slide.state() == QAbstractAnimation.Running:
            self._slide.stop()
            self.move(self._final_pos)

    # ── 外部点击 / 键盘 ─────────────────────────────────────────

    def _is_event_inside_panel(self, watched, event) -> bool:
        """只把**卡片区域**视为面板内部；点到透明阴影边距按外部点击处理。"""
        if isinstance(event, QMouseEvent):
            origin = self.mapToGlobal(QPoint(0, 0))
            card = self.card_rect().toRect().translated(origin)
            return card.contains(event.globalPosition().toPoint())
        return super()._is_event_inside_panel(watched, event)

    def _accepts_key(self, key: int) -> bool:
        """子类声明自己要处理的按键（弹窗打开期间截获，不再触发全局快捷键）。"""
        return False

    def _handle_key(self, key: int) -> bool:
        """处理子类声明的按键，返回 True 表示已消费。"""
        return False

    def eventFilter(self, watched, event) -> bool:
        """在基类外部点击/Esc 关闭之上，增加弹窗内键盘导航。

        ``ShortcutOverride`` 一并接受，保证打开期间方向键/回车/Esc 不会被
        全局 ``QShortcut``（如退出全屏、音量快捷键）抢走。
        """
        if self._dismiss_filter_installed and self.isVisible() and not self._closing:
            etype = event.type()
            if (
                etype in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress)
                and isinstance(event, QKeyEvent)
            ):
                key = event.key()
                if key == Qt.Key_Escape or self._accepts_key(key):
                    if etype == QEvent.Type.ShortcutOverride:
                        event.accept()
                        return True
                    if key == Qt.Key_Escape:
                        self.close_animated()
                        return True
                    if self._handle_key(key):
                        return True
        return super().eventFilter(watched, event)

    # ── 绘制 ────────────────────────────────────────────────────

    def _on_theme_changed(self, *_args) -> None:
        self._shadow_key = None
        self.update()

    def _paint_shadow(self, p: QPainter, card: QRectF) -> None:
        w, h = int(card.width()), int(card.height())
        dark = tm.is_dark_theme()
        key = (w, h, dark)
        if key != self._shadow_key:
            color = QColor(0, 0, 0, 96 if dark else 40)
            self._shadow_pix = render_soft_shadow(
                w, h, self._radius, _SHADOW_BLUR, color, self._margin
            )
            self._shadow_key = key
        pix = self._shadow_pix
        if pix.isNull():
            return
        pad = (pix.width() - w) // 2
        p.drawPixmap(QPointF(card.x() - pad, card.y() - pad + _SHADOW_OFFSET_Y), pix)

    def paintEvent(self, event: QPaintEvent):
        """阴影 + 卡片底 + 1px 描边，然后交给 :meth:`_paint_content` 绘制内容。"""
        p = QPainter(self)
        if not p.isActive():
            return
        try:
            p.setRenderHint(QPainter.Antialiasing)
            card = self.card_rect()
            if card.width() <= 0 or card.height() <= 0:
                return
            self._paint_shadow(p, card)
            r = self._radius
            p.setPen(Qt.NoPen)
            p.setBrush(_flyout_fill())
            p.drawRoundedRect(card, r, r)
            p.setPen(QPen(tm.card_border, 1))
            p.setBrush(Qt.NoBrush)
            p.drawRoundedRect(card.adjusted(0.5, 0.5, -0.5, -0.5), r, r)

            p.save()
            clip = QPainterPath()
            clip.addRoundedRect(card, r, r)
            p.setClipPath(clip)
            self._paint_content(p, card)
            p.restore()
        finally:
            p.end()

    def _paint_content(self, p: QPainter, card: QRectF) -> None:
        """子类绘制卡片内容（已裁剪到卡片圆角内）。"""


# ═══════════════════════════════════════════════════════════════
#  Flyout Menu（自绘菜单行基类）
# ═══════════════════════════════════════════════════════════════


@dataclass
class _Row:
    """自绘菜单中的一行（布局结果，供绘制与命中测试共用）。"""

    key: tuple
    kind: str                       # "item" | "header" | "separator" | "placeholder"
    rect: QRectF
    payload: object = None
    clip: Optional[QRectF] = None   # 可见裁剪区（折叠动画/滚动中）

    @property
    def focusable(self) -> bool:
        return self.kind in ("item", "header")


class _FlyoutMenu(_PlayerPopup):
    """WinUI MenuFlyout 风格的自绘菜单基类。

    子类实现 :meth:`_rows`（布局）、:meth:`_paint_row`（绘制单行）与
    :meth:`_activate`（触发）。基类负责：悬停淡入淡出、按下态、在**释放**
    时触发（与 WinUI 一致，按下后移出可取消）、键盘 ↑↓/Home/End/Enter/Space。
    """

    _NAV_KEYS = (
        Qt.Key_Up, Qt.Key_Down, Qt.Key_Home, Qt.Key_End,
        Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space,
    )

    def __init__(self, parent=None):
        super().__init__(parent)
        self._fader = _HoverFader(self)
        self._pressed_key = None

    # ── 子类接口 ────────────────────────────────────────────────

    def _rows(self) -> list:
        return []

    def _paint_row(self, p: QPainter, row: _Row) -> None:
        pass

    def _activate(self, row: _Row) -> None:
        pass

    def _initial_focus_key(self):
        """键盘首次导航时的起点（默认当前选中项）。"""
        return None

    # ── 命中测试 ────────────────────────────────────────────────

    def _row_at(self, pos: QPointF) -> Optional[_Row]:
        for row in self._rows():
            if not row.focusable:
                continue
            if row.clip is not None and not row.clip.contains(pos):
                continue
            if row.rect.contains(pos):
                return row
        return None

    def _find_row(self, key) -> Optional[_Row]:
        for row in self._rows():
            if row.key == key:
                return row
        return None

    def _refresh_hover_from_cursor(self) -> None:
        """布局变化（展开/滚动）后按当前光标位置重算悬停行。"""
        pos = QPointF(self.mapFromGlobal(QCursor.pos()))
        if not self.card_rect().contains(pos):
            # 光标不在卡片上：保留键盘焦点，不清空
            return
        row = self._row_at(pos)
        self._fader.set_target(row.key if row else None)

    # ── 绘制 ────────────────────────────────────────────────────

    def _paint_content(self, p: QPainter, card: QRectF) -> None:
        for row in self._rows():
            if row.clip is not None:
                p.save()
                p.setClipRect(row.clip, Qt.IntersectClip)
                self._paint_row(p, row)
                p.restore()
            else:
                self._paint_row(p, row)

    def _row_hover(self, row: _Row) -> float:
        return self._fader.value(row.key)

    def _row_pressed(self, row: _Row) -> bool:
        return row.key == self._pressed_key

    # ── 鼠标 ────────────────────────────────────────────────────

    def mouseMoveEvent(self, event: QMouseEvent):
        row = self._row_at(event.position())
        self._fader.set_target(row.key if row else None)
        if self._pressed_key is not None and (row is None or row.key != self._pressed_key):
            # 按下后移出：取消按下态（WinUI 行为：移出后释放不触发）
            self._pressed_key = None
            self.update()
        super().mouseMoveEvent(event)

    def leaveEvent(self, event):
        self._fader.set_target(None)
        self._pressed_key = None
        self.update()
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() != Qt.LeftButton:
            return super().mousePressEvent(event)
        if not self.card_rect().contains(event.position()):
            # 点到透明阴影边距：视为外部点击
            self.close_animated()
            return
        row = self._row_at(event.position())
        self._pressed_key = row.key if row else None
        self.update()
        event.accept()

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() != Qt.LeftButton:
            return super().mouseReleaseEvent(event)
        pressed = self._pressed_key
        self._pressed_key = None
        self.update()
        if pressed is None:
            return
        row = self._row_at(event.position())
        if row is not None and row.key == pressed:
            self._activate(row)
        event.accept()

    # ── 键盘 ────────────────────────────────────────────────────

    def _accepts_key(self, key: int) -> bool:
        return key in self._NAV_KEYS

    def _focusable_rows(self) -> list:
        return [r for r in self._rows() if r.focusable]

    def _handle_key(self, key: int) -> bool:
        rows = self._focusable_rows()
        if not rows:
            return True
        keys = [r.key for r in rows]
        current = self._fader.target
        if current not in keys:
            current = None

        if key in (Qt.Key_Return, Qt.Key_Enter, Qt.Key_Space):
            if current is not None:
                row = self._find_row(current)
                if row is not None:
                    self._activate(row)
            return True

        if current is None:
            start = self._initial_focus_key()
            if key in (Qt.Key_Up, Qt.Key_Down) and start in keys:
                self._focus_key(start)
                return True
            idx = 0 if key in (Qt.Key_Down, Qt.Key_Home) else len(keys) - 1
        elif key == Qt.Key_Home:
            idx = 0
        elif key == Qt.Key_End:
            idx = len(keys) - 1
        else:
            step = 1 if key == Qt.Key_Down else -1
            idx = (keys.index(current) + step) % len(keys)
        self._focus_key(keys[idx])
        return True

    def _focus_key(self, key) -> None:
        """把键盘焦点（以悬停态呈现）移到行 *key*。"""
        self._fader.set_target(key)
        self.update()

    def hideEvent(self, event) -> None:
        self._fader.stop()
        self._pressed_key = None
        super().hideEvent(event)


# ═══════════════════════════════════════════════════════════════
#  Speed Popup
# ═══════════════════════════════════════════════════════════════


_SPEED_OPTIONS = ["0.5x", "0.75x", "1.0x", "1.25x", "1.5x", "2.0x", "3.0x"]


class _SpeedPopup(_FlyoutMenu):
    """倍速选择菜单（WinUI RadioMenuFlyout 风格）。"""

    speed_selected = Signal(str)

    _ITEM_H = 32
    _CARD_W = 96

    def __init__(self, current_speed: str = "1.0x", parent=None):
        super().__init__(parent)
        self._current_speed = current_speed
        self.set_card_size(
            self._CARD_W, len(_SPEED_OPTIONS) * self._ITEM_H + _FLYOUT_PADDING * 2
        )

    def set_current_speed(self, speed: str) -> None:
        """外部倍速变化时同步选中项。"""
        self._current_speed = speed
        self.update()

    def _rows(self) -> list:
        card = self.card_rect()
        pad = _FLYOUT_PADDING
        x, w = card.left() + pad, card.width() - pad * 2
        y = card.top() + pad
        rows = []
        for i, speed in enumerate(_SPEED_OPTIONS):
            rows.append(_Row(("speed", i), "item", QRectF(x, y, w, self._ITEM_H), speed))
            y += self._ITEM_H
        return rows

    def _initial_focus_key(self):
        if self._current_speed in _SPEED_OPTIONS:
            return ("speed", _SPEED_OPTIONS.index(self._current_speed))
        return None

    def _paint_row(self, p: QPainter, row: _Row) -> None:
        speed = row.payload
        selected = speed == self._current_speed
        _paint_menu_item_background(
            p, row.rect,
            selected=selected,
            hover=self._row_hover(row),
            pressed=self._row_pressed(row),
        )
        text_rect = row.rect.adjusted(12, 0, -10, 0)
        p.setFont(_font(10, QFont.DemiBold if selected else QFont.Normal))
        p.setPen(tm.text)
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft, speed)

    def _activate(self, row: _Row) -> None:
        self._current_speed = row.payload
        self.speed_selected.emit(self._current_speed)
        self.update()
        self.close_animated()


# ═══════════════════════════════════════════════════════════════
#  Volume Popup
# ═══════════════════════════════════════════════════════════════


class _VolumePopup(_PlayerPopup):
    """音量浮层（WinUI 竖向音量 Flyout 风格）。

    纵向布局：数值（顶）| 竖向滑块（中）| 静音按钮（底）。
    支持滚轮与方向键 ±5% 调节；点击静音按钮在 0% 与静音前音量间切换。
    """

    volume_changed = Signal(float)   # 0.0-1.0
    mute_toggled = Signal(bool)

    _CARD_W = 48
    _BTN_SIZE = 32
    _SLIDER_H = 92
    _VALUE_H = 22
    _TOP_PAD = 8
    _BOTTOM_PAD = 8
    _GAP = 6
    _STEP = 0.05
    _ADJUST_KEYS = (Qt.Key_Up, Qt.Key_Down, Qt.Key_Left, Qt.Key_Right,
                    Qt.Key_PageUp, Qt.Key_PageDown, Qt.Key_Home, Qt.Key_End)

    def __init__(self, volume: float = 0.7, muted: bool = False, parent=None):
        super().__init__(parent)
        vol = max(0.0, min(1.0, float(volume)))
        self._volume = 0.0 if muted else vol
        # 取消静音时恢复的音量（外部静音时 volume 仍是静音前的值）
        self._restore_volume = vol if vol > 0.01 else 1.0
        icons = str(icons_dir())
        self._icon_on = f"{icons}/speaker.svg"
        self._icon_off = f"{icons}/speaker_slash.svg"

        self._slider = StyledSlider(
            value=self._volume, size="sm", orientation=Qt.Vertical
        )
        self._slider.setFixedHeight(self._SLIDER_H)
        self._slider.value_changed.connect(self._on_slider_changed)

        self._mute_btn = StyledButton(
            icon=self._icon_for_volume(), variant="ghost", size="sm"
        )
        self._mute_btn.setFixedSize(self._BTN_SIZE, self._BTN_SIZE)
        self._mute_btn.setToolTip("取消静音" if self._volume <= 0.01 else "静音")
        self._mute_btn.clicked.connect(self._on_mute_clicked)

        m = self._margin
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            m,
            m + self._TOP_PAD + self._VALUE_H + self._GAP,
            m,
            m + self._BOTTOM_PAD,
        )
        layout.setSpacing(self._GAP)
        layout.addWidget(self._slider, 0, Qt.AlignHCenter)
        layout.addWidget(self._mute_btn, 0, Qt.AlignHCenter)

        card_h = (
            self._TOP_PAD
            + self._VALUE_H
            + self._GAP
            + self._SLIDER_H
            + self._GAP
            + self._BTN_SIZE
            + self._BOTTOM_PAD
        )
        self.set_card_size(self._CARD_W, card_h)

    def _icon_for_volume(self) -> str:
        return self._icon_off if self._volume <= 0.001 else self._icon_on

    def _sync_visuals(self) -> None:
        self._mute_btn.set_svg_icon(self._icon_for_volume())
        self._mute_btn.setToolTip("取消静音" if self._volume <= 0.01 else "静音")
        self.update()

    def _paint_content(self, p: QPainter, card: QRectF) -> None:
        rect = QRectF(card.left(), card.top() + self._TOP_PAD, card.width(), self._VALUE_H)
        p.setFont(_font(10))
        p.setPen(tm.text)
        p.drawText(rect, Qt.AlignCenter, str(int(round(self._volume * 100))))

    def _on_slider_changed(self, value: float):
        self._volume = value
        if value > 0.01:
            self._restore_volume = value
        self._sync_visuals()
        self.volume_changed.emit(value)

    def _on_mute_clicked(self):
        """有声 → 静音到 0%；静音 → 恢复静音前的音量。"""
        if self._volume > 0:
            self._restore_volume = self._volume
            self.set_volume(0.0)
            self.mute_toggled.emit(True)
            self.volume_changed.emit(0.0)
        else:
            restore = self._restore_volume if self._restore_volume > 0.01 else 1.0
            self.set_volume(restore)
            self.mute_toggled.emit(False)
            self.volume_changed.emit(restore)

    def _adjust(self, delta: float) -> None:
        """按增量调节音量（滚轮 / 方向键共用），跨越 0 时同步静音状态。"""
        old = self._volume
        new = max(0.0, min(1.0, round((old + delta) / self._STEP) * self._STEP))
        if abs(new - old) < 1e-6:
            return
        self._slider.value = new
        self._on_slider_changed(new)
        if old <= 0.001 < new:
            self.mute_toggled.emit(False)
        elif new <= 0.001 < old:
            self.mute_toggled.emit(True)

    def wheelEvent(self, event):
        steps = event.angleDelta().y() / 120.0
        if steps:
            self._adjust(steps * self._STEP)
        event.accept()

    def _accepts_key(self, key: int) -> bool:
        return key in self._ADJUST_KEYS

    def _handle_key(self, key: int) -> bool:
        if key in (Qt.Key_Up, Qt.Key_Right):
            self._adjust(self._STEP)
        elif key in (Qt.Key_Down, Qt.Key_Left):
            self._adjust(-self._STEP)
        elif key == Qt.Key_PageUp:
            self._adjust(self._STEP * 4)
        elif key == Qt.Key_PageDown:
            self._adjust(-self._STEP * 4)
        elif key == Qt.Key_Home:
            self._adjust(-1.0)
        elif key == Qt.Key_End:
            self._adjust(1.0)
        return True

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton and not self.card_rect().contains(event.position()):
            self.close_animated()
            return
        super().mousePressEvent(event)

    def set_volume(self, value: float):
        self._volume = max(0.0, min(1.0, float(value)))
        self._slider.value = self._volume
        self._sync_visuals()

    def set_muted(self, muted: bool):
        """外部静音状态同步：静音显示 0%，取消静音恢复静音前的音量。"""
        if muted:
            if self._volume > 0.01:
                self._restore_volume = self._volume
            self.set_volume(0.0)
        elif self._volume <= 0.001:
            self.set_volume(self._restore_volume if self._restore_volume > 0.01 else 1.0)


# ═══════════════════════════════════════════════════════════════
#  Settings Popup
# ═══════════════════════════════════════════════════════════════


class _SettingsPopup(_FlyoutMenu):
    """「更多」设置菜单：音轨 / 字幕两个可折叠分组（WinUI Expander 式手风琴）。

    - 分组标题：图标 + 名称 + 当前值 + 旋转的 chevron；
    - 展开/折叠：高度平滑过渡（底边固定向上生长），内容同步淡移；
    - 轨道项：选中为 WinUI 竖条样式，过多时组内滚轮滚动；
    - 选择轨道或「添加字幕」后菜单自动收起（WinUI MenuFlyout 行为）。
    """

    setting_changed = Signal(str, str)  # section ("audio"|"subtitle"), track_id
    add_subtitle_requested = Signal()

    _CARD_W = 252
    _HEADER_H = 40
    _SUB_H = 32
    _SEP_H = 9
    _MAX_VISIBLE = 7
    _CONTENT_BOTTOM = 4
    _TEXT_INDENT = 40
    _SECTION_ICONS = {"audio": "audio", "subtitle": "subtitle"}
    _EMPTY_TEXT = {"audio": "暂无可用音轨", "subtitle": "暂无可用字幕"}

    def __init__(self, parent=None):
        super().__init__(parent)
        # Dynamic sections: audio track (index 0) and subtitle track (index 1)
        self._sections = [
            {"label": "音轨", "type": "audio", "items": [], "selected_id": None, "selected_label": ""},
            {"label": "字幕", "type": "subtitle", "items": [], "selected_id": None, "selected_label": ""},
        ]
        self._open_index: Optional[int] = None
        self._progress = [0.0 for _ in self._sections]
        self._scroll = [0.0 for _ in self._sections]
        self._anims = []
        for idx in range(len(self._sections)):
            anim = QVariantAnimation(self)
            anim.valueChanged.connect(lambda v, i=idx: self._on_section_progress(i, v))
            self._anims.append(anim)
        self.set_card_size(self._CARD_W, int(round(self._compute_card_height())))

    def show_animated(
        self,
        anchor_global: QPoint,
        popup_w: int,
        popup_h: int,
        anchor_mode: str = "bottom-right",
    ):
        """设置弹窗以锚点为右边缘水平右对齐、上方弹出。"""
        super().show_animated(anchor_global, popup_w, popup_h, anchor_mode=anchor_mode)

    # ── 数据 ────────────────────────────────────────────────────

    def _apply_tracks(self, index: int, tracks: list[dict]) -> None:
        section = self._sections[index]
        section["items"] = list(tracks or [])
        section["selected_id"] = None
        section["selected_label"] = ""
        for t in section["items"]:
            if t.get("selected"):
                section["selected_id"] = t["id"]
                section["selected_label"] = t["label"]
                break
        self._clamp_scroll(index)
        if self.isVisible():
            self._apply_card_height()
        self.update()

    def set_audio_tracks(self, tracks: list[dict]) -> None:
        """设置音轨列表

        tracks = [{"id": 1, "label": "中文 2.0", "selected": True}, ...]
        """
        self._apply_tracks(0, tracks)

    def set_subtitle_tracks(self, tracks: list[dict]) -> None:
        """设置字幕列表

        tracks = [{"id": 1, "label": "中文", "selected": True}, ...,
                  {"id": "add", "label": "+ 添加…", "is_add": True}]
        """
        self._apply_tracks(1, tracks)

    # ── 布局 ────────────────────────────────────────────────────

    def _row_count(self, index: int) -> int:
        return max(1, len(self._sections[index]["items"]))

    def _content_full_height(self, index: int) -> float:
        visible = min(self._row_count(index), self._MAX_VISIBLE)
        return visible * self._SUB_H + self._CONTENT_BOTTOM

    def _max_scroll(self, index: int) -> float:
        overflow = self._row_count(index) - self._MAX_VISIBLE
        return max(0, overflow) * self._SUB_H

    def _clamp_scroll(self, index: int) -> None:
        self._scroll[index] = max(0.0, min(self._scroll[index], self._max_scroll(index)))

    def _compute_card_height(self) -> float:
        h = _FLYOUT_PADDING * 2 + self._SEP_H * (len(self._sections) - 1)
        for i in range(len(self._sections)):
            h += self._HEADER_H + self._progress[i] * self._content_full_height(i)
        return h

    def _rows(self) -> list:
        card = self.card_rect()
        pad = _FLYOUT_PADDING
        x, w = card.left() + pad, card.width() - pad * 2
        y = card.top() + pad
        rows: list[_Row] = []
        for i, section in enumerate(self._sections):
            if i > 0:
                rows.append(_Row(("sep", i), "separator", QRectF(x, y, w, self._SEP_H)))
                y += self._SEP_H
            rows.append(_Row(("hdr", i), "header", QRectF(x, y, w, self._HEADER_H), i))
            y += self._HEADER_H

            prog = self._progress[i]
            if prog <= 0.0:
                continue
            full = self._content_full_height(i)
            visible_h = full * prog
            clip = QRectF(x, y, w, min(visible_h, full - self._CONTENT_BOTTOM))
            # 展开时内容自上方轻微滑入（WinUI Expander 内容过渡）
            slide = -(1.0 - prog) * 12.0
            items = section["items"]
            if not items:
                rows.append(_Row(("ph", i), "placeholder",
                                 QRectF(x, y + slide, w, self._SUB_H), i, clip))
            else:
                top = y + slide - self._scroll[i]
                for j, _item in enumerate(items):
                    r = QRectF(x, top + j * self._SUB_H, w, self._SUB_H)
                    if r.bottom() <= clip.top() or r.top() >= clip.bottom():
                        continue
                    rows.append(_Row(("item", i, j), "item", r, (i, j), clip))
            y += visible_h
        return rows

    def _initial_focus_key(self):
        if self._open_index is not None:
            section = self._sections[self._open_index]
            for j, item in enumerate(section["items"]):
                if item["id"] == section["selected_id"]:
                    return ("item", self._open_index, j)
        return ("hdr", 0)

    # ── 展开 / 折叠 ─────────────────────────────────────────────

    def _toggle_section(self, index: int) -> None:
        self._open_index = None if self._open_index == index else index
        for k in range(len(self._sections)):
            self._animate_section(k, 1.0 if k == self._open_index else 0.0)

    def _animate_section(self, index: int, target: float) -> None:
        anim = self._anims[index]
        current = self._progress[index]
        if abs(current - target) < 1e-4 and anim.state() != QAbstractAnimation.Running:
            return
        anim.stop()
        opening = target > current
        anim.setDuration(_OPEN_MS if opening else _COLLAPSE_MS)
        anim.setEasingCurve(_decelerate_curve() if opening else QEasingCurve.OutCubic)
        anim.setStartValue(float(current))
        anim.setEndValue(float(target))
        anim.start()

    def _on_section_progress(self, index: int, value) -> None:
        self._progress[index] = float(value)
        self._apply_card_height()
        self._refresh_hover_from_cursor()
        self.update()

    def _apply_card_height(self) -> None:
        """按当前展开进度调整窗口高度：上方弹出时底边固定、向上生长。"""
        new_h = int(round(self._compute_card_height()))
        if new_h == self.card_size().height():
            return
        self._settle_open_slide()
        g = self.geometry()
        new_win_h = new_h + 2 * self._margin
        if self._anchor_mode.startswith("top"):
            y = g.y()
        else:
            y = g.y() + g.height() - new_win_h
        self.setGeometry(g.x(), y, g.width(), new_win_h)
        if not self._closing:
            self._final_pos = QPoint(g.x(), y)

    # ── 绘制 ────────────────────────────────────────────────────

    def _paint_row(self, p: QPainter, row: _Row) -> None:
        if row.kind == "separator":
            y = row.rect.center().y()
            p.setPen(QPen(tm.divider, 1))
            p.drawLine(QPointF(row.rect.left() - _FLYOUT_PADDING, y),
                       QPointF(row.rect.right() + _FLYOUT_PADDING, y))
        elif row.kind == "header":
            self._paint_header(p, row)
        elif row.kind == "placeholder":
            section = self._sections[row.payload]
            p.setFont(_font(10))
            p.setPen(tm.text_disabled)
            p.drawText(row.rect.adjusted(self._TEXT_INDENT, 0, -12, 0),
                       Qt.AlignVCenter | Qt.AlignLeft,
                       self._EMPTY_TEXT.get(section["type"], "暂无可用项"))
        elif row.kind == "item":
            self._paint_item(p, row)
            self._paint_scrollbar(p, row)

    def _paint_header(self, p: QPainter, row: _Row) -> None:
        index = row.payload
        section = self._sections[index]
        rect = row.rect
        _paint_menu_item_background(
            p, rect, hover=self._row_hover(row), pressed=self._row_pressed(row)
        )
        # 图标
        icon_rect = QRectF(rect.left() + 12, rect.center().y() - 8, 16, 16)
        render_svg_icon(p, self._SECTION_ICONS.get(section["type"], ""), icon_rect, tm.text)

        # chevron（折叠 ↓ / 展开 ↑，随进度旋转）
        chev_c = QPointF(rect.right() - 18, rect.center().y())
        p.save()
        p.translate(chev_c)
        p.rotate(180.0 * self._progress[index])
        pen = QPen(tm.text_secondary, 1.4)
        pen.setCapStyle(Qt.RoundCap)
        pen.setJoinStyle(Qt.RoundJoin)
        p.setPen(pen)
        p.setBrush(Qt.NoBrush)
        chevron = QPainterPath()
        chevron.moveTo(-4.5, -2.0)
        chevron.lineTo(0.0, 2.5)
        chevron.lineTo(4.5, -2.0)
        p.drawPath(chevron)
        p.restore()

        # 名称
        label_font = _font(10)
        p.setFont(label_font)
        p.setPen(tm.text)
        label_x = rect.left() + self._TEXT_INDENT
        label_w = QFontMetrics(label_font).horizontalAdvance(section["label"])
        p.drawText(QRectF(label_x, rect.top(), label_w + 2, rect.height()),
                   Qt.AlignVCenter | Qt.AlignLeft, section["label"])

        # 当前值（右对齐，超长省略）
        value = section["selected_label"] or ("关闭" if section["type"] == "subtitle" else "默认")
        value_font = _font(9)
        value_right = chev_c.x() - 14
        value_left = label_x + label_w + 16
        avail = int(value_right - value_left)
        if avail > 12:
            fm = QFontMetrics(value_font)
            p.setFont(value_font)
            p.setPen(tm.text_secondary)
            p.drawText(QRectF(value_left, rect.top(), avail, rect.height()),
                       Qt.AlignVCenter | Qt.AlignRight,
                       fm.elidedText(value, Qt.ElideRight, avail))

    def _paint_item(self, p: QPainter, row: _Row) -> None:
        i, j = row.payload
        section = self._sections[i]
        item = section["items"][j]
        is_add = bool(item.get("is_add"))
        selected = (not is_add) and item["id"] == section["selected_id"]
        right_inset = -6 if self._max_scroll(i) > 0 else 0
        rect = row.rect.adjusted(0, 1, right_inset, -1)
        _paint_menu_item_background(
            p, rect, selected=selected,
            hover=self._row_hover(row), pressed=self._row_pressed(row),
        )
        font = _font(10, QFont.DemiBold if selected else QFont.Normal)
        text_rect = rect.adjusted(self._TEXT_INDENT, 0, -14, 0)
        fm = QFontMetrics(font)
        p.setFont(font)
        p.setPen(tm.accent_text if is_add else tm.text)
        p.drawText(text_rect, Qt.AlignVCenter | Qt.AlignLeft,
                   fm.elidedText(str(item["label"]), Qt.ElideRight, int(text_rect.width())))

    def _paint_scrollbar(self, p: QPainter, row: _Row) -> None:
        """溢出分组的细滚动指示条（只在该组首个可见行绘制一次）。"""
        i, _j = row.payload
        max_scroll = self._max_scroll(i)
        if max_scroll <= 0 or row.clip is None:
            return
        first = next((r for r in self._rows() if r.kind == "item" and r.payload[0] == i), None)
        if first is None or first.key != row.key:
            return
        clip = row.clip
        full = self._MAX_VISIBLE * self._SUB_H
        total = full + max_scroll
        thumb_h = max(16.0, full * full / total)
        travel = full - thumb_h
        thumb_y = clip.top() + travel * (self._scroll[i] / max_scroll)
        p.save()
        p.setPen(Qt.NoPen)
        p.setBrush(tm.alpha_of(tm.text, 35))
        p.drawRoundedRect(QRectF(clip.right() - 2, thumb_y + 2, 2, thumb_h - 4), 1, 1)
        p.restore()

    # ── 交互 ────────────────────────────────────────────────────

    def _activate(self, row: _Row) -> None:
        if row.kind == "header":
            self._toggle_section(row.payload)
            return
        if row.kind != "item":
            return
        i, j = row.payload
        section = self._sections[i]
        item = section["items"][j]
        if item.get("is_add"):
            self.add_subtitle_requested.emit()
            self.close_animated()
            return
        section["selected_id"] = item["id"]
        section["selected_label"] = item["label"]
        self.update()
        self.setting_changed.emit(section["type"], str(item["id"]))
        self.close_animated()

    def wheelEvent(self, event):
        pos = event.position()
        for i in range(len(self._sections)):
            if self._max_scroll(i) <= 0 or self._progress[i] <= 0:
                continue
            clip = next((r.clip for r in self._rows()
                         if r.kind == "item" and r.payload[0] == i), None)
            if clip is not None and clip.contains(pos):
                delta = -event.angleDelta().y() / 120.0 * self._SUB_H
                self._scroll[i] += delta
                self._clamp_scroll(i)
                self._refresh_hover_from_cursor()
                self.update()
                break
        event.accept()

    _EXPAND_KEYS = (Qt.Key_Left, Qt.Key_Right)

    def _accepts_key(self, key: int) -> bool:
        return key in self._NAV_KEYS or key in self._EXPAND_KEYS

    def _focusable_rows(self) -> list:
        # 折叠动画中的组不参与键盘导航；展开组的全部轨道均可达（配合滚动）
        rows = []
        for i, section in enumerate(self._sections):
            rows.append(_Row(("hdr", i), "header", QRectF(), i))
            if self._open_index == i:
                for j in range(len(section["items"])):
                    rows.append(_Row(("item", i, j), "item", QRectF(), (i, j)))
        return rows

    def _find_row(self, key) -> Optional[_Row]:
        for row in self._focusable_rows():
            if row.key == key:
                return row
        return None

    def _handle_key(self, key: int) -> bool:
        current = self._fader.target
        if key in self._EXPAND_KEYS:
            if current and current[0] == "hdr":
                i = current[1]
                want_open = key == Qt.Key_Right
                if (self._open_index == i) != want_open:
                    self._toggle_section(i)
            elif current and current[0] == "item" and key == Qt.Key_Left:
                i = current[1]
                self._toggle_section(i)
                self._focus_key(("hdr", i))
            return True
        return super()._handle_key(key)

    def _focus_key(self, key) -> None:
        if key and key[0] == "item":
            # 键盘移动到组内被滚出视野的轨道时，自动滚动使其可见
            _tag, i, j = key
            top = j * self._SUB_H
            view = self._MAX_VISIBLE * self._SUB_H
            if top < self._scroll[i]:
                self._scroll[i] = top
            elif top + self._SUB_H > self._scroll[i] + view:
                self._scroll[i] = top + self._SUB_H - view
            self._clamp_scroll(i)
        super()._focus_key(key)


# ═══════════════════════════════════════════════════════════════
#  OSD Widget
# ═══════════════════════════════════════════════════════════════


class _OSDWidget(QWidget):
    """浮动 OSD 叠加层（用于显示播放状态消息和进度信息）"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(
            Qt.Tool
            | Qt.FramelessWindowHint
            | Qt.WindowStaysOnTopHint
            | Qt.WindowDoesNotAcceptFocus
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)

        # OSD 容器布局
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)

        # 文本模式（显示纯文本消息，如"播放"、"暂停"、"1.0x"）
        self._label = QLabel(self)
        self._label.setAlignment(Qt.AlignCenter)
        register_widget_qss(self._label,("""
            QLabel {
                background-color: rgba(0, 0, 0, 180);
                color: white;
                padding: 8px 16px;
                border-radius: 6px;
                font-size: 16px;
                font-weight: 500;
            }
        """))
        layout.addWidget(self._label)

        # 进度模式（显示 seek 进度：时间 + 进度条 + 总时长）
        self._progress_widget = QWidget(self)
        register_widget_qss(self._progress_widget,("""
            QWidget {
                background-color: rgba(0, 0, 0, 180);
                border-radius: 6px;
            }
        """))
        self._progress_widget.hide()
        progress_layout = QHBoxLayout(self._progress_widget)
        progress_layout.setContentsMargins(12, 8, 12, 8)
        progress_layout.setSpacing(10)

        self._time_label = QLabel(self._progress_widget)
        register_widget_qss(self._time_label,("color: white; font-size: 14px; background: transparent;"))
        self._time_label.setMinimumWidth(60)
        progress_layout.addWidget(self._time_label)

        # 进度条（QProgressBar 简化版）
        self._progress_bar = QProgressBar(self._progress_widget)
        self._progress_bar.setRange(0, 1000)
        self._progress_bar.setFixedHeight(4)
        self._progress_bar.setTextVisible(False)
        register_widget_qss(self._progress_bar,("""
            QProgressBar {
                background-color: rgba(255, 255, 255, 128);
                border: none;
                border-radius: 2px;
            }
            QProgressBar::chunk {
                background-color: white;
                border-radius: 2px;
            }
        """))
        progress_layout.addWidget(self._progress_bar, 1)

        self._duration_label = QLabel(self._progress_widget)
        register_widget_qss(self._duration_label,("color: white; font-size: 14px; background: transparent;"))
        self._duration_label.setMinimumWidth(60)
        self._duration_label.setAlignment(Qt.AlignRight)
        progress_layout.addWidget(self._duration_label)

        layout.addWidget(self._progress_widget)

        # 自动隐藏定时器
        self._hide_timer = QTimer(self)
        self._hide_timer.setSingleShot(True)
        self._hide_timer.timeout.connect(self._hide)

        # 目标控件（OSD 相对于此控件定位）
        self._target_widget: Optional[QWidget] = None

        # 顶层化：OSD 必须**脱离**浮动控制栏的父子关系，否则控制栏 3~6 秒
        # 自动隐藏时会把作为其子窗口的 OSD 一起带走（音频模式实测：
        # 长按倍速标签会自己消失）。改为无父顶层窗口，由 StyledPlayerBar
        # 持引用防 GC，显示前按目标控件重新定位。
        self.setParent(None)
        self.adjustSize()

    def set_target_widget(self, widget: QWidget):
        """设置 OSD 定位的目标控件"""
        self._target_widget = widget

    def show_message(self, message: str, duration: int = 2000):
        """显示纯文本 OSD 消息

        Args:
            message: 显示文本，如"播放"、"暂停"、"1.0x"、"音量 70%"
            duration: 显示时间（毫秒）
        """
        self._progress_widget.hide()
        self._label.setText(message)
        self._label.show()
        self._reposition_and_show(duration)

    def show_seek(self, current_time: float, total_duration: float, direction: str, duration: int = 2000):
        """显示跳转进度 OSD

        Args:
            current_time: 当前播放位置（秒）
            total_duration: 总时长（秒）
            direction: "forward" 或 "backward"
            duration: 显示时间（毫秒）
        """
        self._label.hide()

        current_str = self._format_time(current_time)
        duration_str = self._format_time(total_duration)

        direction_text = "+5s" if direction == "forward" else "-5s"
        self._time_label.setText(f"{direction_text}  {current_str}")
        self._duration_label.setText(duration_str)

        if total_duration > 0:
            progress = int((current_time / total_duration) * 1000)
            self._progress_bar.setValue(progress)
        else:
            self._progress_bar.setValue(0)

        self._progress_widget.show()
        self._reposition_and_show(duration)

    def _reposition_and_show(self, duration: int):
        """根据目标控件重新定位 OSD 并显示"""
        self.adjustSize()

        if self._target_widget:
            # 相对于目标控件顶部居中（使用全局坐标）
            global_pos = self._target_widget.mapToGlobal(QPoint(0, 0))
            target_size = self._target_widget.size()
            x = global_pos.x() + (target_size.width() - self.width()) // 2
            y = global_pos.y() + int(30 * getattr(self._target_widget, '_dpi_scale', 1.0))
        else:
            # 备用：屏幕居中
            screen = QApplication.primaryScreen()
            if screen:
                screen_geo = screen.geometry()
                x = (screen_geo.width() - self.width()) // 2
                y = int(30 * getattr(self, '_dpi_scale', 1.0))
            else:
                x, y = 0, 30

        self.move(x, y)
        self.show()
        # 顶层窗口必须显式提升，否则会被全屏预览宿主等其它顶层窗口压住
        self.raise_()
        if duration > 0:
            self._hide_timer.start(duration)
        else:
            # duration <= 0：常显，等调用方显式 hide_now()
            self._hide_timer.stop()

    def hide_now(self) -> None:
        """立即隐藏 OSD（用于常显消息的收尾）。"""
        self._hide_timer.stop()
        self._hide()

    def _hide(self):
        """隐藏 OSD"""
        self.hide()
        self._label.show()
        self._progress_widget.hide()

    @staticmethod
    def _format_time(seconds: float) -> str:
        if seconds <= 0:
            return "00:00"
        hours = int(seconds // 3600)
        minutes = int((seconds % 3600) // 60)
        secs = int(seconds % 60)
        if hours > 0:
            return f"{hours:02d}:{minutes:02d}:{secs:02d}"
        else:
            return f"{minutes:02d}:{secs:02d}"


# ═══════════════════════════════════════════════════════════════
#  Float Container
# ═══════════════════════════════════════════════════════════════


class _FloatContainer(QWidget):
    """轻量浮动容器——包裹 StyledPlayerBar 实现底部悬浮"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setFocusPolicy(Qt.NoFocus)

        self._content: Optional[QWidget] = None

        # 淡入淡出动画
        self._fade_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._fade_anim.setDuration(200)
        self._fade_anim.finished.connect(self._on_fade_finished)
        self._fade_pending_hide = False

        # 布局
        self._layout = QVBoxLayout(self)
        self._layout.setContentsMargins(0, 0, 0, 0)
        self._layout.setAlignment(Qt.AlignBottom)

    def set_content(self, widget: QWidget) -> None:
        """设置容器内容"""
        if self._content:
            self._layout.removeWidget(self._content)
        self._content = widget
        widget.setParent(self)
        self._layout.addWidget(widget)

    def clear_content(self) -> None:
        """移除内容"""
        if self._content:
            self._content.setParent(None)
            self._content = None

    def _on_fade_finished(self) -> None:
        """动画完成回调：根据标志执行操作"""
        if self._fade_pending_hide:
            self._fade_pending_hide = False
            self.hide()

    def show_with_animation(self) -> None:
        """淡入显示"""
        self._fade_pending_hide = False
        self.setWindowOpacity(0.0)
        self.show()
        self.raise_()
        self._fade_anim.stop()
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.start()

    def hide_with_animation(self) -> None:
        """淡出隐藏"""
        self._fade_pending_hide = True
        self._fade_anim.stop()
        self._fade_anim.setStartValue(1.0)
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.start()


# ═══════════════════════════════════════════════════════════════
#  Player Bar
# ═══════════════════════════════════════════════════════════════


class StyledPlayerBar(QWidget):
    """Styled player control bar matching the web component.

    Features:
    - Play/pause toggle
    - Progress slider with time labels
    - Volume popup (mute + slider)
    - Speed popup (flat speed list)
    - Settings popup (track/subtitle submenus)
    - Fullscreen toggle
    - Floating auto-hide mode (fullscreen)
    """

    # Signals for external integration
    play_paused = Signal(bool)          # True=playing
    progress_changed = Signal(float)    # 0.0-1.0
    progress_pressed = Signal()         # 用户开始拖动进度条
    progress_released = Signal()        # 用户结束拖动进度条
    volume_changed = Signal(float)      # 0.0-1.0
    mute_changed = Signal(bool)
    speed_changed = Signal(str)
    fullscreen_toggled = Signal(bool)
    setting_changed = Signal(str, str)  # section, value
    add_subtitle_requested = Signal()

    # Floating mode signals (fullscreen auto-hide)
    floating_bar_shown = Signal()
    floating_bar_hidden = Signal()

    # Appearance constants
    # 说明：颜色类约束在绘制期现取（类属性会在导入期冻结主题色，切主题后不刷新）
    BORDER_RADIUS = 0

    def __init__(
        self,
        parent=None,
        current_time: str = "00:00",
        total_time: str = "00:00",
        progress: float = 0.0,
        volume: float = 0.7,
        muted: bool = False,
        current_speed: str = "1.0x",
        playing: bool = False,
    ):
        super().__init__(parent)

        self._playing = playing
        self._current_time = current_time
        self._total_time = total_time
        self._progress = progress
        self._volume = volume
        self._muted = muted
        self._current_speed = current_speed
        self._fullscreen = False

        # Popup references
        self._volume_popup = None
        self._speed_popup = None
        self._settings_popup = None

        # 缓存音轨/字幕数据（用于新弹窗创建时填充）
        self._last_audio_tracks: list[dict] = []
        self._last_subtitle_tracks: list[dict] = []

        # ── 浮动模式状态（全屏自动隐藏） ──
        self._float_container: Optional[_FloatContainer] = None
        self._float_target_widget: Optional[QWidget] = None
        self._float_target_rect: Optional[QRect] = None
        self._float_parent: Optional[QWidget] = None
        self._float_parent_layout = None
        self._float_hide_timer: Optional[QTimer] = None
        self._float_mouse_timer: Optional[QTimer] = None
        self._float_bar_visible = True
        self._float_popup_open = False
        self._float_popup_widgets: set[QWidget] = set()
        self._float_focus_guard: Optional[Callable[[], bool]] = None  # 浮动模式可见性守卫

        # ── 平滑进度时钟（纯 UI 墙钟外推，与 mpv seek 解耦，零额外 IPC） ──
        self._smooth_duration: float = 0.0
        self._smooth_speed: float = self._parse_speed(current_speed)
        self._smooth_pos: float = 0.0
        self._smooth_target_pos: float = 0.0
        self._smooth_anchor_ts: float = 0.0
        self._smooth_interacting: bool = False
        self._seek_guard_target: Optional[float] = None
        self._seek_guard_until: float = 0.0
        self._smooth_timer = QTimer(self)
        self._smooth_timer.setInterval(16)
        self._smooth_timer.timeout.connect(self._on_smooth_tick)

        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setFixedHeight(52)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        self._setup_ui()

        # Regenerate icons on theme change（强调色单独变化同样需重建）
        tm.theme_changed.connect(self._on_theme_changed_icons)
        tm.colors_updated.connect(self._on_theme_changed_icons)

        # OSD overlay
        # 无父顶层窗口：不随控制栏隐藏（控制栏 3~6 秒自动隐藏时 OSD 仍可见）。
        # 由本组件持引用防止被 GC 回收。
        self._osd_widget = _OSDWidget(None)

    @property
    def _icons_dir(self) -> str:
        return str(icons_dir())

    def _setup_ui(self):
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(4)

        # ===== Left Group =====
        left_group = QWidget()
        left_group.setAttribute(Qt.WA_StyledBackground, False)
        left_layout = QHBoxLayout(left_group)
        left_layout.setContentsMargins(0, 0, 0, 0)
        left_layout.setSpacing(8)

        # Play/Pause
        self._play_btn = StyledButton(icon=f"{self._icons_dir}/play.svg", variant="ghost", size="default")
        self._play_btn.setToolTip("暂停" if self._playing else "播放")
        self._play_btn.clicked.connect(self._on_play_clicked)
        left_layout.addWidget(self._play_btn)

        # Progress area
        progress_wrap = QWidget()
        progress_wrap.setAttribute(Qt.WA_StyledBackground, False)
        prog_layout = QHBoxLayout(progress_wrap)
        prog_layout.setContentsMargins(0, 0, 0, 0)
        prog_layout.setSpacing(8)

        # Current time
        time_color = tm.qss_color(tm.text_secondary)
        self._time_current = QLabel(self._current_time)
        register_widget_qss(self._time_current,(
            f"color: {time_color}; font-size: 12px; font-family: 'Consolas', 'Courier New', monospace;"
            "background: transparent; min-width: 40px;"
        ))
        self._time_current.setAlignment(Qt.AlignRight | Qt.AlignVCenter)

        # Progress slider（自适应宽度）
        self._progress_slider = StyledSlider(value=self._progress, size="sm")
        self._progress_slider.value_changed.connect(self._on_progress_changed)
        self._progress_slider.pressed.connect(self._on_progress_pressed)
        self._progress_slider.released.connect(self._on_progress_released)

        # Total time
        self._time_total = QLabel(self._total_time)
        register_widget_qss(self._time_total,(
            f"color: {time_color}; font-size: 12px; font-family: 'Consolas', 'Courier New', monospace;"
            "background: transparent; min-width: 40px;"
        ))
        self._time_total.setAlignment(Qt.AlignLeft | Qt.AlignVCenter)

        prog_layout.addWidget(self._time_current)
        prog_layout.addWidget(self._progress_slider, stretch=1)  # 滑动条自适应拉伸
        prog_layout.addWidget(self._time_total)

        left_layout.addWidget(progress_wrap, stretch=1)

        layout.addWidget(left_group, stretch=1)

        # ===== Right Group =====
        right_group = QWidget()
        right_group.setAttribute(Qt.WA_StyledBackground, False)
        right_layout = QHBoxLayout(right_group)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.setSpacing(2)

        # Volume
        self._vol_btn = StyledButton(icon=f"{self._icons_dir}/speaker.svg", variant="ghost", size="default")
        self._vol_btn.setToolTip("音量")
        self._vol_btn.clicked.connect(self._on_volume_clicked)
        right_layout.addWidget(self._vol_btn)

        # Speed
        self._speed_btn = StyledButton(icon=f"{self._icons_dir}/speed.svg", variant="ghost", size="default")
        self._speed_btn.setToolTip("倍速")
        self._speed_btn.clicked.connect(self._on_speed_clicked)
        right_layout.addWidget(self._speed_btn)

        # Settings
        self._settings_btn = StyledButton(icon=f"{self._icons_dir}/more.svg", variant="ghost", size="default")
        self._settings_btn.setToolTip("更多设置")
        self._settings_btn.clicked.connect(self._on_settings_clicked)
        right_layout.addWidget(self._settings_btn)

        # Fullscreen
        self._fs_btn = StyledButton(icon=f"{self._icons_dir}/maxsize.svg", variant="ghost", size="default")
        self._fs_btn.setToolTip("退出全屏" if self._fullscreen else "全屏")
        self._fs_btn.clicked.connect(self._on_fullscreen_clicked)
        right_layout.addWidget(self._fs_btn)

        layout.addWidget(right_group)

    # ── Event handlers ─────────────────────────────────────────

    @staticmethod
    def _popup_just_dismissed(popup, window_s: float = 0.35) -> bool:
        """弹窗是否刚被外部点击关闭（同一物理点击的释放不应重新打开）。

        播放器弹窗启用了外部点击自动收起：按下按钮（面板外）会先收起
        旧弹窗。慢速点击时释放可能晚于 120ms 关闭动画，此时按钮回调
        若按常规逻辑会立刻重建弹窗——用关闭时间戳守卫跳过这次重建。
        """
        if popup is None:
            return False
        closed_at = getattr(popup, "_closed_at", 0.0)
        return (time.monotonic() - closed_at) < window_s

    def _on_play_clicked(self):
        self._playing = not self._playing
        self._play_btn.set_svg_icon(f"{self._icons_dir}/{'pause.svg' if self._playing else 'play.svg'}")
        self._play_btn.setToolTip("暂停" if self._playing else "播放")
        self.play_paused.emit(self._playing)

    def _on_progress_changed(self, value: float):
        self._progress = value
        if self._smooth_duration > 0:
            self._smooth_pos = max(0.0, min(self._smooth_duration, value * self._smooth_duration))
        self.progress_changed.emit(value)

    def _on_progress_pressed(self):
        self._smooth_interacting = True
        self._seek_guard_target = None
        self._smooth_timer.stop()
        self.progress_pressed.emit()

    def _on_progress_released(self):
        self._smooth_interacting = False
        self._update_smooth_timer()
        self.progress_released.emit()

    @staticmethod
    def _parse_speed(speed_str: str) -> float:
        try:
            v = float(str(speed_str).strip().rstrip("xX"))
            return v if v > 0 else 1.0
        except (TypeError, ValueError):
            return 1.0

    def _settle_smooth_anchor(self, now: float) -> None:
        """把当前墙钟外推位置结算为新的基准锚点（切换播放态/倍速前调用）。"""
        if self._playing and self._smooth_anchor_ts > 0 and self._smooth_duration > 0:
            projected = self._smooth_target_pos + (now - self._smooth_anchor_ts) * self._smooth_speed
            self._smooth_target_pos = max(0.0, min(self._smooth_duration, projected))
        self._smooth_anchor_ts = now

    def _update_smooth_timer(self) -> None:
        should_run = (
            self._playing
            and not self._smooth_interacting
            and self._smooth_duration > 0
            and self.isVisible()
        )
        if should_run:
            if not self._smooth_timer.isActive():
                self._smooth_timer.start()
        elif self._smooth_timer.isActive():
            self._smooth_timer.stop()

    def _on_smooth_tick(self) -> None:
        if (
            not self._playing
            or self._smooth_interacting
            or self._smooth_duration <= 0
            or not self.isVisible()
        ):
            self._smooth_timer.stop()
            return
        now = time.monotonic()
        if self._seek_guard_target is not None and now >= self._seek_guard_until:
            self._seek_guard_target = None
        expected = self._smooth_target_pos + (now - self._smooth_anchor_ts) * self._smooth_speed
        expected = max(0.0, min(self._smooth_duration, expected))
        err = expected - self._smooth_pos
        if abs(err) < 0.002:
            self._smooth_pos = expected
        else:
            # 指数追赶：吸收 mpv 上报与墙钟外推之间的微小漂移，不抖动、不回退
            self._smooth_pos += err * 0.35
        self._smooth_pos = max(0.0, min(self._smooth_duration, self._smooth_pos))
        ratio = self._smooth_pos / self._smooth_duration
        if abs(ratio - self._progress) >= 1e-4:
            self._progress = ratio
            self._progress_slider.value = ratio

    def _on_volume_clicked(self):
        self._close_other_popups("volume")
        if self._volume_popup and self._volume_popup.isVisible():
            self._volume_popup.close_animated()
            return
        if self._popup_just_dismissed(self._volume_popup):
            # 上一次弹窗刚被本次按下的外部点击收起，释放不再重新打开
            return

        self._volume_popup = _VolumePopup(
            volume=self._volume,
            muted=self._muted,
        )
        self._volume_popup.volume_changed.connect(self._on_volume_slider)
        self._volume_popup.mute_toggled.connect(self._on_mute_toggle)

        btn_global = self._vol_btn.mapToGlobal(QPoint(0, 0))
        card = self._volume_popup.card_size()
        pw, ph = card.width(), card.height()

        # 打开弹窗时通知浮动模式（防止在浮动模式下控制栏被自动隐藏）
        self._float_popup_open = True
        if self._float_hide_timer:
            self._float_hide_timer.stop()
        self._float_popup_widgets.add(self._volume_popup)
        # 以音量按钮底边中点为锚点，使纵向弹窗居中显示
        anchor = QPoint(btn_global.x() + self._vol_btn.width() // 2, btn_global.y())
        self._volume_popup.show_animated(anchor, pw, ph)

    def _on_speed_clicked(self):
        self._close_other_popups("speed")
        if self._speed_popup and self._speed_popup.isVisible():
            self._speed_popup.close_animated()
            return
        if self._popup_just_dismissed(self._speed_popup):
            return

        self._speed_popup = _SpeedPopup(current_speed=self._current_speed)
        self._speed_popup.speed_selected.connect(self._on_speed_selected)

        btn_global = self._speed_btn.mapToGlobal(QPoint(0, 0))
        card = self._speed_popup.card_size()
        pw, ph = card.width(), card.height()

        self._float_popup_open = True
        if self._float_hide_timer:
            self._float_hide_timer.stop()
        self._float_popup_widgets.add(self._speed_popup)
        # 以倍速按钮底边中点为锚点，使弹窗居中显示
        anchor = QPoint(btn_global.x() + self._speed_btn.width() // 2, btn_global.y())
        self._speed_popup.show_animated(anchor, pw, ph)

    def _on_settings_clicked(self):
        self._close_other_popups("settings")
        if self._settings_popup and self._settings_popup.isVisible():
            self._settings_popup.close_animated()
            return
        if self._popup_just_dismissed(self._settings_popup):
            return

        self._settings_popup = _SettingsPopup()
        self._settings_popup.setting_changed.connect(self._on_popup_setting)
        self._settings_popup.add_subtitle_requested.connect(self.add_subtitle_requested.emit)
        # 用缓存数据填充新弹窗
        if self._last_audio_tracks:
            self._settings_popup.set_audio_tracks(self._last_audio_tracks)
        if self._last_subtitle_tracks:
            self._settings_popup.set_subtitle_tracks(self._last_subtitle_tracks)

        btn_global = self._settings_btn.mapToGlobal(QPoint(0, 0))
        card = self._settings_popup.card_size()
        pw, ph = card.width(), card.height()

        self._float_popup_open = True
        if self._float_hide_timer:
            self._float_hide_timer.stop()
        self._float_popup_widgets.add(self._settings_popup)
        # 以设置按钮右下角为锚点，使弹窗右对齐显示
        anchor = QPoint(btn_global.x() + self._settings_btn.width(), btn_global.y())
        self._settings_popup.show_animated(anchor, pw, ph)

    def set_fullscreen(self, fullscreen: bool):
        """同步全屏状态与按钮图标（供外部全屏切换链路调用，如 Esc 退出全屏）。

        与点击按钮（``_on_fullscreen_clicked``）的图标切换逻辑保持一致，
        但不重新发出 ``fullscreen_toggled`` 信号，避免与调用方形成循环。

        Args:
            fullscreen: True 表示处于全屏状态（显示还原图标 minisize.svg），
                False 表示内嵌状态（显示全屏图标 maxsize.svg）。
        """
        fullscreen = bool(fullscreen)
        if fullscreen == self._fullscreen:
            return
        self._fullscreen = fullscreen
        self._fs_btn.set_svg_icon(
            f"{self._icons_dir}/{'minisize.svg' if fullscreen else 'maxsize.svg'}"
        )
        self._fs_btn.setToolTip("退出全屏" if fullscreen else "全屏")

    def _on_fullscreen_clicked(self):
        self._fullscreen = not self._fullscreen
        self._fs_btn.set_svg_icon(f"{self._icons_dir}/{'minisize.svg' if self._fullscreen else 'maxsize.svg'}")
        self._fs_btn.setToolTip("退出全屏" if self._fullscreen else "全屏")
        self.fullscreen_toggled.emit(self._fullscreen)

    # ── Popup callbacks ────────────────────────────────────────

    def _on_volume_slider(self, value: float):
        self._volume = value
        self.volume_changed.emit(value)
        self._muted = (value < 0.01)
        self._vol_btn.set_svg_icon(f"{self._icons_dir}/{'speaker_slash.svg' if self._muted else 'speaker.svg'}")

    def _on_mute_toggle(self, muted: bool):
        self._muted = muted
        self._vol_btn.set_svg_icon(f"{self._icons_dir}/{'speaker_slash.svg' if muted else 'speaker.svg'}")
        self.mute_changed.emit(muted)

    def _on_speed_selected(self, speed: str):
        self._current_speed = speed
        self.speed_changed.emit(speed)

    def _on_popup_setting(self, section: str, value: str):
        self.setting_changed.emit(section, value)

    def _close_other_popups(self, exclude: str = ""):
        if exclude != "volume" and self._volume_popup and self._volume_popup.isVisible():
            self._volume_popup.close_animated()
        if exclude != "speed" and self._speed_popup and self._speed_popup.isVisible():
            self._speed_popup.close_animated()
        if exclude != "settings" and self._settings_popup and self._settings_popup.isVisible():
            self._settings_popup.close_animated()

    def _on_theme_changed_icons(self):
        """Theme changed → clear SVG caches and repaint all StyledButtons"""
        for btn in [self._play_btn, self._vol_btn, self._speed_btn, self._settings_btn, self._fs_btn]:
            btn._svg_content_cache.clear()
            btn.update()

    # ── Event overrides ───────────────────────────────────────

    def enterEvent(self, event):
        """鼠标进入控制栏 → 重置空闲定时器"""
        super().enterEvent(event)
        if self._float_container is not None:
            if not self._float_popup_open:
                if self._float_hide_timer:
                    self._float_hide_timer.start(6000)

    def leaveEvent(self, event):
        """鼠标离开控制栏 → 可能移到了弹窗上"""
        super().leaveEvent(event)
        if self._float_container is not None:
            if not self._is_float_cursor_in_bar_area() and not self._float_popup_open:
                if self._float_hide_timer and self._float_container.isVisible():
                    self._float_hide_timer.start(3000)

    def showEvent(self, event):
        super().showEvent(event)
        if self._playing and self._smooth_duration > 0:
            self._smooth_anchor_ts = time.monotonic()
            self._smooth_target_pos = self._smooth_pos
        self._update_smooth_timer()

    def hideEvent(self, event):
        self._smooth_timer.stop()
        super().hideEvent(event)

    # ── Paint ──────────────────────────────────────────────────

    def paintEvent(self, event: QPaintEvent):
        painter = QPainter(self)
        if not painter.isActive():
            return

        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setPen(Qt.NoPen)
            painter.setBrush(tm.alpha_of(tm.surface, 95))
            painter.drawRoundedRect(
                QRectF(0, 0, self.width(), self.height()),
                self.BORDER_RADIUS,
                self.BORDER_RADIUS,
            )

            # Top border line：浅深模式使用相同 alpha，仅按主题反转颜色亮度。
            painter.setPen(QPen(tm.divider, 1))
            painter.drawLine(0, 0, int(self.width()), 0)

        finally:
            if painter.isActive():
                painter.end()

    # ── Public API ─────────────────────────────────────────────

    def set_current_time(self, text: str):
        self._current_time = text
        self._time_current.setText(text)

    def set_total_time(self, text: str):
        self._total_time = text
        self._time_total.setText(text)

    def set_progress(self, value: float):
        clamped = max(0.0, min(1.0, float(value)))
        self._progress = clamped
        self._progress_slider.value = clamped
        if self._smooth_duration > 0:
            self._smooth_pos = clamped * self._smooth_duration
            self._smooth_target_pos = self._smooth_pos
            self._smooth_anchor_ts = time.monotonic()

    def sync_playback(
        self,
        position: float,
        duration: float,
        playing: Optional[bool] = None,
        speed: Optional[float] = None,
    ) -> None:
        """同步 mpv 权威播放锚点，交由本地 ~60fps 墙钟平滑推进。

        - 与实际 seek 解耦：seek 护城河期间忽略尚未到达目标的过期回包，
          彻底避免松手/快进后进度条弹回旧位置；
        - 小漂移交给 ``_on_smooth_tick`` 指数追赶，大跳变（seek/切章/暂停）
          立即硬对齐。
        """
        if duration is None or duration <= 0:
            return
        now = time.monotonic()
        pos = max(0.0, min(float(duration), float(position or 0.0)))
        if playing is not None:
            self._playing = bool(playing)
        if speed is not None and speed > 0:
            self._smooth_speed = float(speed)

        # seek 护城河：忽略 seek 完成前仍停留在旧位置的过期回调
        if self._seek_guard_target is not None:
            if now < self._seek_guard_until:
                if abs(pos - self._seek_guard_target) <= 0.6:
                    self._seek_guard_target = None
                else:
                    return
            else:
                self._seek_guard_target = None

        self._smooth_duration = float(duration)
        self._smooth_target_pos = pos
        self._smooth_anchor_ts = now

        if self._smooth_interacting:
            return

        jump_threshold = max(0.5, self._smooth_duration * 0.015)
        if not self._playing or abs(pos - self._smooth_pos) > jump_threshold:
            self._smooth_pos = pos
            ratio = pos / self._smooth_duration
            self._progress = ratio
            self._progress_slider.value = ratio

        self._update_smooth_timer()

    def notify_seek_target(self, position: float, duration: float, guard_s: float = 0.9) -> None:
        """通知进度条已向 mpv 提交 seek 目标：立即落位并开启过期回包护城河。"""
        if duration is None or duration <= 0:
            return
        now = time.monotonic()
        dur = float(duration)
        target = max(0.0, min(dur, float(position)))
        self._smooth_duration = dur
        self._smooth_pos = target
        self._smooth_target_pos = target
        self._smooth_anchor_ts = now
        self._seek_guard_target = target
        self._seek_guard_until = now + max(0.0, float(guard_s))
        ratio = target / dur
        self._progress = ratio
        self._progress_slider.value = ratio
        self._update_smooth_timer()

    def set_volume(self, value: float):
        self._volume = value
        if self._volume_popup:
            self._volume_popup.set_volume(value)

    def set_muted(self, muted: bool):
        self._muted = muted
        self._vol_btn.set_svg_icon(f"{self._icons_dir}/{'speaker_slash.svg' if muted else 'speaker.svg'}")
        if self._volume_popup:
            self._volume_popup.set_muted(muted)

    def set_audio_tracks(self, tracks: list[dict]) -> None:
        """设置音轨列表并缓存（弹窗已打开时立即更新）"""
        self._last_audio_tracks = tracks
        if self._settings_popup and self._settings_popup.isVisible():
            self._settings_popup.set_audio_tracks(tracks)

    def set_subtitle_tracks(self, tracks: list[dict]) -> None:
        """设置字幕列表并缓存（弹窗已打开时立即更新）"""
        self._last_subtitle_tracks = tracks
        if self._settings_popup and self._settings_popup.isVisible():
            self._settings_popup.set_subtitle_tracks(tracks)

    def set_osd_target(self, target_widget: QWidget) -> None:
        """设置 OSD 定位目标控件

        Args:
            target_widget: OSD 相对于此控件顶部居中
        """
        if not hasattr(self, '_osd_widget'):
            return
        self._osd_widget.set_target_widget(target_widget)

    def show_osd(self, message: str, duration: int = 2000) -> None:
        """显示 OSD 文本消息

        Args:
            message: 文本消息，如"播放"、"暂停"、"1.0x"
            duration: 显示时间（毫秒）
        """
        if not hasattr(self, '_osd_widget'):
            return
        self._osd_widget.show_message(message, duration)

    def show_osd_sticky(self, message: str) -> None:
        """显示常显 OSD（长按临时倍速期间保持可见）。

        Args:
            message: 文本消息，如 ``"2.0x"``。
        """
        if not hasattr(self, '_osd_widget'):
            return
        self._osd_widget.show_message(message, 0)

    def hide_osd(self) -> None:
        """立即隐藏常显 OSD。"""
        if not hasattr(self, '_osd_widget'):
            return
        self._osd_widget.hide_now()

    def show_seek_osd(self, current_time: float, total_duration: float, direction: str, duration: int = 2000) -> None:
        """显示 OSD seek 进度

        Args:
            current_time: 当前播放位置（秒）
            total_duration: 总时长（秒）
            direction: "forward" 或 "backward"
            duration: 显示时间（毫秒）
        """
        if not hasattr(self, '_osd_widget'):
            return
        self._osd_widget.show_seek(current_time, total_duration, direction, duration)

    def set_speed(self, speed_str: str) -> None:
        """从外部同步播放速度显示

        Args:
            speed_str: 速度字符串，如 "1.0x", "1.5x", "2.0x"
        """
        self._settle_smooth_anchor(time.monotonic())
        self._current_speed = speed_str
        self._smooth_speed = self._parse_speed(speed_str)
        if hasattr(self, '_speed_popup') and self._speed_popup and self._speed_popup.isVisible():
            self._speed_popup.set_current_speed(speed_str)

    def set_playing(self, playing: bool):
        playing = bool(playing)
        if playing != self._playing:
            self._settle_smooth_anchor(time.monotonic())
        self._playing = playing
        self._play_btn.set_svg_icon(f"{self._icons_dir}/{'pause.svg' if playing else 'play.svg'}")
        self._play_btn.setToolTip("暂停" if playing else "播放")
        self._update_smooth_timer()

    # ── 浮动模式（全屏自动隐藏控制栏） ──────────────────────────

    def enter_floating_mode(self, target_widget: QWidget, screen_geometry: QRect) -> None:
        """进入浮动模式（全屏时调用）

        Args:
            target_widget: 鼠标检测目标控件（全屏视频表面）
            screen_geometry: 屏幕几何尺寸（用于定位和底部区域检测）
        """
        if self._float_container is not None:
            return

        # 1. 记下当前父控件，用于退出时恢复
        self._float_parent = self.parentWidget()
        self._float_parent_layout = None
        parent = self._float_parent
        if parent and parent.layout():
            self._float_parent_layout = parent.layout()

        # 2. 从当前 layout 移除
        if self._float_parent_layout:
            self._float_parent_layout.removeWidget(self)

        # 3. 创建浮动容器
        self._float_container = _FloatContainer()
        self._float_container.set_content(self)

        # 4. 设置位置：底部居中，margin=30，底部留 20px 间距
        bar_height = self.height()
        margin = 30
        container_width = screen_geometry.width() - margin * 2
        container_x = screen_geometry.x() + margin
        container_y = screen_geometry.bottom() - bar_height - 20
        self._float_container.setGeometry(
            container_x, container_y, container_width, bar_height + 10
        )

        # 5. 设置目标区域（用于鼠标检测）
        self._float_target_widget = target_widget
        self._float_target_rect = screen_geometry

        # 6. 启动自动隐藏
        self._start_float_auto_hide()

        # 7. 淡入显示
        self._float_container.show_with_animation()

    def exit_floating_mode(self) -> None:
        """退出浮动模式，恢复正常布局"""
        if self._float_container is None:
            return

        # 1. 停止自动隐藏
        self._stop_float_auto_hide()

        # 2. 清理焦点守卫
        self._float_focus_guard = None

        # 3. 从容器中取出内容
        self._float_container.clear_content()

        # 4. 销毁容器
        self._float_container.hide()
        self._float_container.deleteLater()
        self._float_container = None

        # 5. 恢复到原父控件
        if self._float_parent_layout:
            self.setParent(self._float_parent)
            self._float_parent_layout.addWidget(self)
        elif self._float_parent:
            self.setParent(self._float_parent)

        self._float_parent = None
        self._float_parent_layout = None
        self._float_target_widget = None
        self.show()

    def _start_float_auto_hide(self) -> None:
        """启动自动隐藏：鼠标跟踪 + 空闲定时器"""
        # 空闲检测定时器（3秒无鼠标到底部则隐藏）
        self._float_hide_timer = QTimer(self)
        self._float_hide_timer.setSingleShot(True)
        self._float_hide_timer.setInterval(3000)
        self._float_hide_timer.timeout.connect(self._on_float_idle_timeout)

        # 显示状态（默认显示）
        self._float_bar_visible = True

        # 启动鼠标检测定时器（每 200ms 检测一次鼠标位置）
        self._float_mouse_timer = QTimer(self)
        self._float_mouse_timer.setInterval(200)
        self._float_mouse_timer.timeout.connect(self._check_float_mouse_position)
        self._float_mouse_timer.start()

        # 先显示控制栏，启动隐藏计时
        self._float_hide_timer.start()

        # 跟踪控制栏弹出菜单可见性（防止菜单打开时隐藏）
        self._float_popup_open = False

    def _stop_float_auto_hide(self) -> None:
        """停止自动隐藏"""
        if self._float_mouse_timer:
            self._float_mouse_timer.stop()
            self._float_mouse_timer.deleteLater()
            self._float_mouse_timer = None
        if self._float_hide_timer:
            self._float_hide_timer.stop()
            self._float_hide_timer.deleteLater()
            self._float_hide_timer = None
        self._float_bar_visible = True
        self._float_popup_open = False

    def set_float_focus_guard(self, guard: Optional[Callable[[], bool]]) -> None:
        """设置浮动控制栏可见性守卫。

        守卫返回 False 时：鼠标移动/底部区域检测不会唤出控制栏；
        已显示的控制栏（光标不在控制栏或弹窗上）会在下一次鼠标
        检测轮询中立即隐藏。guard 为 None 时恢复默认行为（无焦点限制）。

        Args:
            guard: 无参可调用对象，返回 True 表示允许显示，False 表示禁止显示
        """
        self._float_focus_guard = guard

    def is_float_cursor_in_bar_area(self) -> bool:
        """检查光标是否在浮动控制栏自身或已注册弹窗上。

        Returns:
            bool: 光标是否在控制栏区域内
        """
        return self._is_float_cursor_in_bar_area()

    def hide_float_bar(self) -> None:
        """立即隐藏浮动控制栏（用于全屏宿主失焦等场景）。

        若音量/速度/设置弹窗打开会一并关闭，避免悬浮弹窗残留在
        全屏画面上。
        """
        if self._float_container is None:
            return
        if self._float_popup_open:
            self._close_other_popups()
        if self._float_bar_visible:
            self._float_bar_visible = False
            self._float_container.hide_with_animation()
            self.floating_bar_hidden.emit()

    def _is_float_cursor_in_bar_area(self) -> bool:
        """检查光标是否在控制栏自身或已注册弹窗上"""
        if not self._float_container or not self._float_container.isVisible():
            return False
        cursor_pos = QCursor.pos()

        # 检查控制栏自身（通过 _FloatContainer 的全局几何）
        container_geo = self._float_container.frameGeometry()
        if container_geo.contains(cursor_pos):
            return True

        # 检查所有已注册弹窗
        for popup in list(self._float_popup_widgets):
            try:
                if popup and popup.isVisible():
                    if popup.frameGeometry().contains(cursor_pos):
                        return True
            except RuntimeError:
                self._float_popup_widgets.discard(popup)

        return False

    def _update_float_popup_state(self) -> bool:
        """轮询所有已注册弹窗的可见性，更新 _float_popup_open"""
        for popup in list(self._float_popup_widgets):
            try:
                if popup and popup.isVisible():
                    return True
            except RuntimeError:
                self._float_popup_widgets.discard(popup)
        return False

    def _check_float_mouse_position(self) -> None:
        """检查鼠标位置：控制栏区域或底部 100px → 显示/保持控制栏"""
        if not self._float_container or not self._float_target_widget:
            return

        # 焦点守卫：全屏宿主失焦时禁止唤出控制栏；
        # 已显示的控制栏（光标不在控制栏/弹窗上）在此立即隐藏
        if self._float_focus_guard is not None and not self._float_focus_guard():
            if self._float_bar_visible and not self._is_float_cursor_in_bar_area():
                self._float_bar_visible = False
                self._float_container.hide_with_animation()
                self.floating_bar_hidden.emit()
            return

        cursor_pos = QCursor.pos()
        target_geo = self._float_target_rect
        if target_geo is None:
            return

        # 轮询弹窗可见性（替代不存在的 visibilityChanged 信号）
        popup_open = self._update_float_popup_state()
        if popup_open:
            self._float_popup_open = True
            # 弹窗打开时暂停隐藏
            if self._float_hide_timer:
                self._float_hide_timer.stop()
            return

        # 弹窗全部关闭后重置状态
        if self._float_popup_open:
            self._float_popup_open = False

        # 光标是否在控制栏自身或弹窗上
        is_in_bar = self._is_float_cursor_in_bar_area()

        # 底部检测区域：底部 100px（用于从外部唤醒控制栏）
        bottom_zone_bottom = target_geo.bottom()
        bottom_zone_top = bottom_zone_bottom - 100
        is_in_bottom_zone = (
            cursor_pos.x() >= target_geo.left()
            and cursor_pos.x() <= target_geo.right()
            and cursor_pos.y() >= bottom_zone_top
            and cursor_pos.y() <= bottom_zone_bottom
        )

        if is_in_bar or is_in_bottom_zone:
            # 显示控制栏（如果隐藏）
            if not self._float_bar_visible:
                self._float_bar_visible = True
                self._float_container.show_with_animation()
                self.floating_bar_shown.emit()

            # 根据位置决定超时策略
            if is_in_bar:
                self._float_hide_timer.start(6000)   # 光标在栏上 → 6s 后隐藏
            else:
                self._float_hide_timer.start(3000)   # 光标在底部区域但不在栏上 → 3s
        # 光标既不在栏也不在底部 → 让空闲定时器到期后隐藏

    def _on_float_idle_timeout(self) -> None:
        """空闲超时 → 隐藏控制栏"""
        if self._float_popup_open:
            # 有弹出菜单打开，延迟隐藏
            self._float_hide_timer.start(1000)
            return
        self._float_bar_visible = False
        self._float_container.hide_with_animation()
        self.floating_bar_hidden.emit()
