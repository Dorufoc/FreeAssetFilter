"""Styled Drawer component — slides in from right, left, or top edge.

Two physical layers: (1) backdrop QWidget covering the entire screen with
semi-transparent black fill faded via a painted opacity-property animation;
(2) drawer panel QWidget sliding via QPropertyAnimation on pos().

Signals: opened(), closed()
Close triggers: backdrop click, close (×) button, Escape key.
"""

from typing import Callable, Optional

from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QApplication,
)
from PySide6.QtCore import (
    Qt, Signal, Property, QPropertyAnimation, QEasingCurve, QPoint, QEvent,
)
from PySide6.QtGui import QFont, QMouseEvent, QPainter, QPaintEvent, QColor

# ── 打开态抽屉登记表 ────────────────────────────────────────────
#: 当前处于打开态的抽屉（按打开顺序，末尾为最顶层）。
#: 抽屉是**普通子控件**（不是 ``Qt.Popup`` 顶层窗口），
#: ``QApplication.activePopupWidget()`` 感知不到，必须自行登记。
_open_drawers: "list[StyledDrawer]" = []


def open_drawer_count() -> int:
    """返回当前处于打开态的抽屉数量。

    Returns:
        int: 打开态抽屉数量（含打开动画进行中的）。
    """
    return len(_open_drawers)


def close_top_drawer() -> bool:
    """关闭最顶层（最后打开）的抽屉。

    供快捷键派发器在 ``Esc`` 时优先消费：抽屉是普通子控件，焦点在抽屉内部
    列表时 ``Esc`` 会先被列表消费或根本传不到抽屉自身的事件过滤器，因此
    由派发器统一收口。

    Returns:
        bool: 有抽屉被关闭返回 True。
    """
    while _open_drawers:
        drawer = _open_drawers[-1]
        try:
            if drawer.is_open:
                drawer.close_drawer()
                return True
        except RuntimeError:
            pass
        # 已失效 / 已关闭的条目直接摘除后继续尝试下一个
        _open_drawers.pop()
    return False

from theme import tm
from components.paint_utils import render_soft_shadow, shadow_padding
from components.styled_icon_button import StyledIconButton
from components.styled_lineedit import styled_font
from sopeek.ui.theme.app_stylesheet import register_widget_qss

SIZE_CONFIG: dict[str, dict[str, int]] = {
    "sm": {"right": 280, "left": 280, "top": 240},
    "default": {"right": 400, "left": 400, "top": 300},
    "lg": {"right": 560, "left": 560, "top": 400},
}
VALID_ORIENTATIONS = ("right", "left", "top")
ANIM_MS = 250
#: 左右抽屉面板宽度限制的边缘间隙与最小值（``set_panel_width_limit`` 使用）。
PANEL_WIDTH_MARGIN = 4
PANEL_WIDTH_MIN = 60


class _DrawerBackdrop(QWidget):
    """Full-area backdrop: translucent fill plus the panel edge glow.

    ``backdrop_opacity`` (0.0–1.0) drives both the black fill alpha and
    the glow strength; the drawer open/close transitions animate it with
    the same duration/easing as before. The glow is a pre-baked
    soft-shadow bitmap drawn around the panel's *live* geometry, so it
    tracks the slide animation with one blit per frame — no effect
    pipeline on the paint path.
    """

    _GLOW_BLUR: int = 60
    # 位图留白必须覆盖模糊尾部（≈3σ），否则光晕会在位图边界被切成硬边。
    _GLOW_PAD: int = shadow_padding(_GLOW_BLUR, 24)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._backdrop_opacity: float = 0.0
        self._fill_base = tm.alpha_of(tm.black, 60 if tm.is_dark_theme() else 36)
        self._glow_color = tm.with_alpha(tm.black, 112 if tm.is_dark_theme() else 64)
        self._panel: Optional[QWidget] = None

    def set_panel(self, panel: QWidget) -> None:
        """Attach the panel whose silhouette the glow follows."""
        self._panel = panel

    def _get_backdrop_opacity(self) -> float:
        return self._backdrop_opacity

    def _set_backdrop_opacity(self, value: float) -> None:
        self._backdrop_opacity = max(0.0, min(1.0, float(value)))
        self.update()

    backdrop_opacity = Property(float, _get_backdrop_opacity, _set_backdrop_opacity)

    def set_backdrop_opacity(self, value: float) -> None:
        """Set the backdrop opacity directly (0.0 = invisible)."""
        self._set_backdrop_opacity(value)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        try:
            fill = QColor(self._fill_base)
            fill.setAlphaF(
                self._fill_base.alphaF() * self._backdrop_opacity
            )
            painter.fillRect(self.rect(), fill)
            if (
                self._panel is not None
                and self._backdrop_opacity > 0.01
                and self._panel.isVisible()
            ):
                geom = self._panel.geometry()
                glow = render_soft_shadow(
                    geom.width(), geom.height(), 0, self._GLOW_BLUR,
                    self._glow_color, self._GLOW_PAD,
                )
                if not glow.isNull():
                    painter.setOpacity(self._backdrop_opacity)
                    painter.drawPixmap(
                        geom.x() - self._GLOW_PAD,
                        geom.y() - self._GLOW_PAD + 10,
                        glow,
                    )
                    painter.setOpacity(1.0)
        finally:
            painter.end()


class StyledDrawer(QWidget):
    """Drawer component that slides in from right, left, or top edge.

    Orientation: ``'right'``, ``'left'``, ``'top'`` (no ``'bottom'``).
    Sizes: ``'sm'``, ``'default'``, ``'lg'``.
    Right/left drawers vary in *width*; top drawers vary in *height*.
    """

    opened = Signal()
    closed = Signal()

    def __init__(
        self,
        orientation: str = "right",
        size: str = "default",
        title: str = "",
        body_widget: Optional[QWidget] = None,
        parent: Optional[QWidget] = None,
        bare: bool = False,
    ) -> None:
        """If *bare* is True, the drawer contains no header, body scroll-area,
        or footer — only the raw *body_widget* (if any) is placed directly
        in the panel.  Backdrop, animations, and Escape-key close still work."""
        super().__init__(parent)

        self._orientation = orientation if orientation in VALID_ORIENTATIONS else "right"
        self._size = size if size in SIZE_CONFIG else "default"
        self._is_open = False
        self._animating = False
        self._bare = bare
        #: 抽屉头部右上角关闭按钮（``bare=False`` 时创建，复用 StyledIconButton）
        self._close_btn: Optional[StyledIconButton] = None
        #: 左右面板宽度上限的动态提供者（见 set_panel_width_limit）。
        self._panel_width_limit_provider: Optional[Callable[[], int]] = None

        self.setObjectName("StyledDrawer")
        self.installEventFilter(self)
        #: 打开期间是否已把过滤器挂到 QApplication（关闭时卸下）。
        #: 抽屉是普通子控件，焦点落在内部列表时按键到不了抽屉自身，
        #: 必须挂在应用级才能收口 Esc 与方向键。
        self._app_filter_installed = False
        #: 打开前拥有焦点的控件：关闭后把焦点还回去（避免落到路径框）。
        self._focus_before_open: Optional[QWidget] = None

        # When no parent, behave as a full-screen overlay window
        if parent is None:
            self.setWindowFlags(Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint)
            self.setAttribute(Qt.WA_TranslucentBackground)

        # Container geometry (parent widget or full-screen fallback)
        self._update_container_geom()
        self.setGeometry(0, 0, self._cw, self._ch)

        # ── Layer 1: Backdrop (self-painted fill + panel glow) ──
        self._backdrop = _DrawerBackdrop(self)
        self._backdrop.setObjectName("DrawerBackdrop")
        self._backdrop.setGeometry(0, 0, self._cw, self._ch)
        self._backdrop.mousePressEvent = self._on_backdrop_clicked  # type: ignore[method-assign]

        # ── Layer 2: Drawer panel ──
        pw, ph = self._get_panel_size()
        self._panel = QWidget(self)
        self._panel.setObjectName("DrawerPanel")

        _border_clr = tm.qss_color(tm.control_border)
        _border_map = {
            "right": f"border-left: 1px solid {_border_clr};",
            "left": f"border-right: 1px solid {_border_clr};",
            "top": f"border-bottom: 1px solid {_border_clr};",
        }
        _panel_bg = (
            tm.surface.name()
            if tm.is_dark_theme()
            else tm.qss_color(tm.alpha_of(tm.white, 96))
        )
        register_widget_qss(self._panel,(
            f"#DrawerPanel {{ background-color: {_panel_bg}; {_border_map.get(self._orientation, '')}}}"
        ))

        # Panel edge glow is painted by the backdrop around the panel's
        # live geometry (pre-baked bitmap, no graphics effect).
        self._backdrop.set_panel(self._panel)

        self._start_pos, self._end_pos = self._get_anim_positions(pw, ph)
        self._panel.setGeometry(self._start_pos.x(), self._start_pos.y(), pw, ph)

        panel_layout = QVBoxLayout(self._panel)
        panel_layout.setContentsMargins(0, 0, 0, 0)
        panel_layout.setSpacing(0)

        if bare:
            if body_widget is not None:
                body_widget.setParent(self._panel)
                panel_layout.addWidget(body_widget)
        else:
            self._build_header(title, panel_layout)
            self._build_body(body_widget, panel_layout)
            self._build_footer(panel_layout)
        self._panel.raise_()

        # ── Animations ──
        self._backdrop_anim = QPropertyAnimation(self._backdrop, b"backdrop_opacity")
        self._backdrop_anim.setDuration(ANIM_MS)
        self._backdrop_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._backdrop_anim.valueChanged.connect(lambda _v: self._backdrop.update())

        self._slide_anim = QPropertyAnimation(self._panel, b"pos")
        self._slide_anim.setDuration(ANIM_MS)
        self._slide_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_anim.finished.connect(self._on_slide_finished)
        self._slide_anim.valueChanged.connect(lambda _v: self._backdrop.update())

    # ── Container geometry (parent widget, or full-screen fallback) ──

    def _update_container_geom(self) -> None:
        """Sync self._cw / self._ch from parent widget or primary screen."""
        parent = self.parent()
        if parent is not None and parent.isWidgetType():
            self._cw = parent.width()
            self._ch = parent.height()
        else:
            screen = QApplication.primaryScreen()
            geom = screen.geometry()
            self._cw = geom.width()
            self._ch = geom.height()

    # ── Sizing ──

    def _get_panel_size(self) -> tuple[int, int]:
        dim = SIZE_CONFIG[self._size]
        if self._orientation in ("right", "left"):
            pw = dim[self._orientation]
            provider = self._panel_width_limit_provider
            if provider is not None:
                available = int(provider())
                pw = min(pw, max(available - PANEL_WIDTH_MARGIN, PANEL_WIDTH_MIN))
            return pw, self._ch
        return self._cw, dim["top"]

    def _get_anim_positions(self, pw: int, ph: int) -> tuple[QPoint, QPoint]:
        cw = self._cw
        if self._orientation == "right":
            return QPoint(cw, 0), QPoint(cw - pw, 0)
        if self._orientation == "left":
            return QPoint(-pw, 0), QPoint(0, 0)
        return QPoint(0, -ph), QPoint(0, 0)

    # ── Header ──

    def _build_header(self, title: str, parent_layout: QVBoxLayout) -> None:
        header = QWidget()
        header.setObjectName("DrawerHeader")
        header.setContentsMargins(0, 0, 0, 0)
        register_widget_qss(header,(f"#DrawerHeader {{ background: transparent; border-bottom: 1px solid {tm.qss_color(tm.divider)}; }}"))

        hdr_layout = QHBoxLayout(header)
        hdr_layout.setContentsMargins(24, 20, 12, 20)
        hdr_layout.setSpacing(0)

        if title:
            label = QLabel(title)
            font = styled_font(16)
            font.setWeight(QFont.Weight.DemiBold)
            label.setFont(font)
            register_widget_qss(label,(f"color: {tm.text.name()}; background: transparent; border: none;"))
            hdr_layout.addWidget(label, stretch=1)
        else:
            hdr_layout.addStretch(1)

        hdr_layout.addSpacing(12)

        self._close_btn = self._make_close_button()
        hdr_layout.addWidget(self._close_btn, alignment=Qt.AlignTop)

        parent_layout.addWidget(header)

    def _make_close_button(self) -> StyledIconButton:
        """创建抽屉头部右上角关闭按钮（使用 Style UI 的 ``StyledIconButton``）。

        Returns:
            StyledIconButton: 32×32 的 ghost 方形关闭图标按钮。
        """
        close_btn = StyledIconButton(
            "close",
            size="lg",
            shape="square",
            variant="ghost",
            tooltip="关闭",
        )
        close_btn.setObjectName("DrawerCloseButton")
        close_btn.setAccessibleName("关闭")
        close_btn.clicked.connect(self.close_drawer)
        return close_btn

    @property
    def close_button(self) -> Optional[StyledIconButton]:
        """返回抽屉头部右上角关闭按钮（``bare=True`` 时为 ``None``）。"""
        return self._close_btn

    # ── Body ──

    def _build_body(self, content: Optional[QWidget], parent_layout: QVBoxLayout) -> None:
        scroll = QScrollArea()
        scroll.setObjectName("DrawerBody")
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        register_widget_qss(scroll,("#DrawerBody { border: none; background: transparent; }"))
        register_widget_qss(scroll.viewport(),("background: transparent;"))

        wrapper = QWidget()
        register_widget_qss(wrapper,("background: transparent;"))
        wrapper_layout = QVBoxLayout(wrapper)
        wrapper_layout.setContentsMargins(24, 16, 24, 16)
        wrapper_layout.setSpacing(0)
        if content is not None:
            content.setParent(wrapper)
            wrapper_layout.addWidget(content)
        wrapper_layout.addStretch()

        scroll.setWidget(wrapper)
        parent_layout.addWidget(scroll, stretch=1)

    # ── Footer ──

    def _build_footer(self, parent_layout: QVBoxLayout) -> None:
        footer = QWidget()
        footer.setObjectName("DrawerFooter")
        footer.setContentsMargins(0, 0, 0, 0)
        register_widget_qss(footer,(f"#DrawerFooter {{ background: transparent; border-top: 1px solid {tm.qss_color(tm.divider)}; }}"))

        self._footer_layout = QHBoxLayout(footer)
        self._footer_layout.setContentsMargins(24, 16, 24, 16)
        self._footer_layout.setSpacing(10)
        self._footer_layout.addStretch()
        parent_layout.addWidget(footer)

    @property
    def footer_layout(self) -> QHBoxLayout:
        return self._footer_layout

    # ── Backdrop click ──

    def _on_backdrop_clicked(self, event: QMouseEvent) -> None:
        if self._is_open and not self._animating:
            self.close_drawer()

    # ── Event filter (Escape) ──

    def eventFilter(self, obj: QWidget, event: QEvent) -> bool:  # type: ignore[override]
        """``Esc`` 关闭抽屉 + 打开期间的方向键空间导航。

        ``Esc`` 主路径由快捷键派发器统一收口（见
        ``dispatcher._close_top_drawer_if_any``），因为焦点落在抽屉内部列表时
        事件可能到不了本过滤器。此处保留兜底，覆盖「派发器未安装」的场景。

        方向键：抽屉内的搜索框 / 列表 / 按钮之间按**几何邻近**移动焦点，
        使「搜索框按 ↓ 到结果列表、按 ↑ 回搜索框」成立。仅当焦点确实在抽屉
        内部且按键无修饰键时接管。
        """
        if event.type() == QEvent.KeyPress and self._is_open:
            ke = event  # type: QKeyEvent
            # 下拉框 / 菜单弹出时方向键归弹层所有
            if QApplication.activePopupWidget() is not None:
                return super().eventFilter(obj, event)
            # 只处理焦点确实落在抽屉内部的按键：应用级过滤器会看到全应用的
            # 按键，若不判断归属，抽屉打开动画期间会把别处的 Esc 也吃掉。
            focused = QApplication.focusWidget()
            inside = False
            if focused is not None:
                try:
                    inside = (
                        focused is self.panel or self.panel.isAncestorOf(focused)
                    )
                except RuntimeError:
                    inside = False
            if not inside:
                return super().eventFilter(obj, event)
            if (
                ke.key() == Qt.Key_Escape
                and ke.modifiers() == Qt.KeyboardModifier.NoModifier
            ):
                self.close_drawer()
                return True
            if ke.modifiers() == Qt.KeyboardModifier.NoModifier:
                direction = {
                    Qt.Key.Key_Up: "up",
                    Qt.Key.Key_Down: "down",
                    Qt.Key.Key_Left: "left",
                    Qt.Key.Key_Right: "right",
                }.get(ke.key())
                if direction is not None:
                    from . import spatial_focus_nav

                    if spatial_focus_nav.move_focus(self.panel, direction):
                        return True
        return super().eventFilter(obj, event)

    # ── Public API ──

    @property
    def panel(self) -> QWidget:
        """抽屉面板控件（供调用方设置样式与内容布局）。"""
        return self._panel

    @property
    def is_open(self) -> bool:
        """抽屉是否处于打开状态（含打开动画进行中）。"""
        return self._is_open

    def set_panel_width_limit(self, provider: Optional[Callable[[], int]]) -> None:
        """设置左右抽屉面板宽度的动态上限（公开扩展点）。

        ``provider`` 返回当前可用宽度（像素），每次计算面板尺寸时调用；
        面板宽度被钳制到 ``max(provider() - 4, 60)`` 以内。传 ``None``
        取消限制。仅对 left/right 抽屉生效，top 抽屉忽略。

        Args:
            provider: 可用宽度提供者；或 ``None`` 取消限制。
        """
        self._panel_width_limit_provider = provider

    def refresh_geometry(self) -> None:
        """按当前父容器尺寸重建容器/遮罩/面板几何（窗口 resize 后调用）。

        仅在抽屉处于打开态时生效——与各预览器既有 resizeEvent 行为一致；
        关闭态无需处理：下次 :meth:`open_drawer` 会重新计算并动画。
        """
        if not self._is_open:
            return
        self._update_container_geom()
        self.setGeometry(0, 0, self._cw, self._ch)
        self._backdrop.setGeometry(0, 0, self._cw, self._ch)
        pw, ph = self._get_panel_size()
        self._panel.resize(pw, ph)
        # 重算动画起止点：窗口变化后关闭/再打开的滑出目标必须同步刷新。
        self._start_pos, self._end_pos = self._get_anim_positions(pw, ph)
        self._panel.move(self._end_pos)

    def open_drawer(self) -> None:
        if self._is_open or self._animating:
            return
        # 记录打开前的焦点，关闭后还回去（否则会落到主窗口默认落点=路径框）
        try:
            focused = QApplication.focusWidget()
        except RuntimeError:
            focused = None
        if focused is not None and not self.isAncestorOf(focused):
            self._focus_before_open = focused
        self._is_open = True
        if self not in _open_drawers:
            _open_drawers.append(self)
        self._animating = True

        self._update_container_geom()
        self.setGeometry(0, 0, self._cw, self._ch)
        self._backdrop.setGeometry(0, 0, self._cw, self._ch)

        pw, ph = self._get_panel_size()
        self._start_pos, self._end_pos = self._get_anim_positions(pw, ph)
        self._panel.resize(pw, ph)
        self._panel.move(self._start_pos)
        self._panel.raise_()
        self.show()
        self.raise_()
        self._install_app_filter()

        self._backdrop_anim.setStartValue(0.0)
        self._backdrop_anim.setEndValue(1.0)
        self._backdrop_anim.start()

        self._slide_anim.setStartValue(self._start_pos)
        self._slide_anim.setEndValue(self._end_pos)
        self._slide_anim.start()

    def close_drawer(self) -> None:
        if not self._is_open or self._animating:
            return
        self._is_open = False
        try:
            _open_drawers.remove(self)
        except ValueError:
            pass
        self._animating = True

        self._backdrop_anim.setStartValue(1.0)
        self._backdrop_anim.setEndValue(0.0)
        self._backdrop_anim.start()

        self._slide_anim.setStartValue(self._panel.pos())
        self._slide_anim.setEndValue(self._start_pos)
        self._slide_anim.start()

    # ── Application-level filter ──

    def _install_app_filter(self) -> None:
        """把事件过滤器挂到 ``QApplication``（幂等，打开期间生效）。"""
        if self._app_filter_installed:
            return
        app = QApplication.instance()
        if app is None:
            return
        app.installEventFilter(self)
        self._app_filter_installed = True

    def _remove_app_filter(self) -> None:
        """从 ``QApplication`` 卸下事件过滤器（幂等）。"""
        if not self._app_filter_installed:
            return
        self._app_filter_installed = False
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass

    # ── Animation callback ──

    def _on_slide_finished(self) -> None:
        self._animating = False
        if self._is_open:
            self.opened.emit()
        else:
            self._remove_app_filter()
            self.hide()
            self._restore_focus_after_close()
            self.closed.emit()

    def _restore_focus_after_close(self) -> None:
        """关闭后把焦点还给打开前的控件（无效时交给调用方默认逻辑）。"""
        target = self._focus_before_open
        self._focus_before_open = None
        if target is None:
            return
        try:
            from shiboken6 import isValid

            if not isValid(target) or not target.isVisible():
                return
            target.setFocus(Qt.FocusReason.OtherFocusReason)
        except Exception:  # noqa: BLE001 - 焦点恢复失败不影响关闭
            pass
