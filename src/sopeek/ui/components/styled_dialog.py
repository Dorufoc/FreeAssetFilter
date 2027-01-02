"""Styled Dialog component - matches web dialog exactly.

Provides:
  - StyledDialog: standalone frameless top-level dialog window
  - DialogIconCircle: icon circle for success/danger variants
  - Factory functions for all dialog variants
"""

from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractItemView,
    QAbstractSlider,
    QAbstractSpinBox,
    QScrollBar,
    QWidget, QVBoxLayout, QHBoxLayout, QLabel,
    QPushButton, QLineEdit, QComboBox, QTextEdit, QPlainTextEdit,
    QApplication,
)
from PySide6.QtCore import (
    QEvent,
    Qt, Signal, QObject, QEventLoop, QPropertyAnimation, QEasingCurve, Property, QRect, QRectF, QPoint,
    QTimer,
)
from PySide6.QtGui import (
    QPainter,
    QPainterPath,
    QColor,
    QPaintEvent,
    QFont,
    QCursor,
    QMouseEvent,
    QPixmap,
    QKeyEvent,
)
from typing import Dict, List, Optional

from theme import tm

from components.styled_button import StyledButton
from components.styled_icon_button import StyledIconButton
from components.styled_lineedit import StyledLineEdit, styled_font
from components.styled_progress import StyledProgress
from components.paint_utils import render_soft_shadow, shadow_padding
from components.modal_guard import get_modal_guard
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.ui.components.icon_utils import render_icon


# ── Constants ──────────────────────────────────────────────────────

FOOTER_RIGHT = "right"
FOOTER_CENTER = "center"
FOOTER_LEFT = "left"
FOOTER_STACKED = "stacked"
FOOTER_THREE = "three"
FOOTER_WITH_HELP = "with_help"
FOOTER_NO_BORDER = "no_border"
FOOTER_NONE = "none"  # No footer at all

# Web CSS 尺寸值
SIZE_CONFIG = {
    "sm": {"width": 320},
    "default": {"width": 400},
    "lg": {"width": 560},
}

# ── 弹窗排版统一 token（4px 基准网格，与 SettingsCard / StyledDrawer 对齐） ──
DIALOG_PAD_X = 24
DIALOG_HEADER_TOP = 20
#: 关闭按钮为 32×32（图标内缩约 8px），右侧留 16px 使图标右缘与 24px 内容右缘对齐。
DIALOG_HEADER_CLOSE_RIGHT = 16
DIALOG_HEADER_ICON_GAP = 10
DIALOG_HEADER_CLOSE_GAP = 12
DIALOG_ICON_BADGE_SIZE = 28
DIALOG_ICON_GLYPH_SIZE = 16
DIALOG_ICON_RADIUS = 7
DIALOG_BODY_TOP = 12
DIALOG_BODY_BOTTOM = 16
DIALOG_BODY_BOTTOM_NO_FOOTER = 20
DIALOG_FOOTER_TOP = 8
DIALOG_FOOTER_BOTTOM = 20
DIALOG_FOOTER_BTN_GAP = 10
DIALOG_FOOTER_STACKED_GAP = 8
DIALOG_FOOTER_BTN_MIN_W = 76
DIALOG_TITLE_FONT_PX = 16
DIALOG_BODY_FONT_PX = 13
DIALOG_CORNER_RADIUS = 12

#: 判定「纯按键」时忽略的修饰位。
#:
#: - ``KeypadModifier``：小键盘 Enter / 方向键只表示按键来源，不改变语义；
#: - ``GroupSwitchModifier``：输入法组字切换键，与弹窗操作无关。
_IGNORED_MODIFIERS = (
    int(Qt.KeyboardModifier.KeypadModifier.value)
    | int(Qt.KeyboardModifier.GroupSwitchModifier.value)
)


def _is_plain_key(event: QKeyEvent) -> bool:
    """按键是否未携带 Ctrl / Alt / Shift / Meta 等语义修饰键。

    小键盘按键会带 ``KeypadModifier``，若用「修饰键必须为 0」严格判断，
    小键盘 Enter / 方向键会完全失效。这里与快捷键注册表（``bindings.py``）
    保持同一口径：只忽略「不改变语义」的修饰位。

    Args:
        event: 键盘事件。

    Returns:
        bool: 只有无意义修饰位（或无修饰键）时返回 True。
    """
    return (int(event.modifiers().value) & ~_IGNORED_MODIFIERS) == 0


class DialogAnimationEffect(QObject):
    """Opacity/scale state for the dialog enter/exit animation.

    Previously a graphics-effect subclass that composited the whole
    dialog through an offscreen pixmap; now a plain :class:`QObject`
    holding the same ``opacity``/``scale`` properties (clamped, kept for
    backward compatibility). Opacity reaches the screen via the
    dialog's ``windowOpacity``; ``draw()`` only applies painter opacity
    so existing callers keep working. The paint path uses no effect.
    """

    def __init__(self, dialog: QWidget):
        super().__init__(dialog)
        self._dialog = dialog
        self._opacity = 1.0
        self._scale = 1.0

    @Property(float)
    def opacity(self) -> float:
        return self._opacity

    @opacity.setter
    def opacity(self, value: float) -> None:
        self._opacity = max(0.0, min(1.0, value))

    @Property(float)
    def scale(self) -> float:
        return self._scale

    @scale.setter
    def scale(self, value: float) -> None:
        self._scale = max(0.0, value)

    def draw(self, painter: QPainter) -> None:
        """Apply the stored opacity to *painter* (compat shim)."""
        painter.save()
        try:
            painter.setOpacity(self._opacity)
        finally:
            painter.restore()


# ── StyledDialog ───────────────────────────────────────────────────

class StyledDialog(QWidget):
    """Standalone frameless top-level dialog window.

    Sizes: sm (320px), default (400px), lg (560px)
    Types: default, success, danger, info
    Footer layouts: right, center, left, stacked, three, with_help, no_border
    """

    # 阴影留白：模糊核的尾部（≈3σ）必须完整落在位图与窗口内，否则渐变会
    # 在被切掉的位置形成一圈肉眼可见的隐形矩形硬边（旧值 20px 远小于
    # blur=60 所需的 ~92px，正是弹窗阴影被裁切的根因）。SHADOW_MARGIN 由
    # blur 推导，窗口尺寸再据此预留；OFFSET_Y 让阴影略向下沉。
    SHADOW_BLUR = 32
    SHADOW_OFFSET_Y = 10
    SHADOW_MARGIN = shadow_padding(SHADOW_BLUR, 20)

    # 入场/退场动效：内容从略小、略低的状态非线性上浮放大到稳态，
    # 与窗口透明度淡入/淡出并行；退场沿同一条曲线反向播放。
    ANIM_DURATION = 180
    ANIM_START_SCALE = 0.96
    ANIM_START_OFFSET_Y = 12

    finished = Signal(int)
    #: 关闭动作**开始**时发射（退场动画之前）。``finished`` 要等动画播完，
    #: 期间窗口仍可见；需要「点了关闭就算关掉」的语义（弹窗占位释放、
    #: 模态解除、存活表反登记）必须挂这个信号。
    closing = Signal(int)

    @staticmethod
    def _get_type_colors() -> dict[str, dict[str, str]]:
        # 图标底色统一取语义色 15%（浅色下同样成立），不再写死 RGB，
        # 避免修改强调色/语义色后标题与图标底色不一致。
        return {
            "default": {
                "title": tm.text.name(),
                "icon_bg": tm.qss_color(tm.alpha_of(tm.mid, 12)),
                "icon_color": tm.mid.name(),
            },
            "success": {
                "title": tm.accent_text.name(),
                "icon_bg": tm.qss_color(tm.alpha_of(tm.accent, 15)),
                "icon_color": tm.accent.name(),
            },
            "danger": {
                "title": tm.danger.name(),
                "icon_bg": tm.qss_color(tm.alpha_of(tm.danger, 15)),
                "icon_color": tm.danger.name(),
            },
            "info": {
                "title": tm.info.name(),
                "icon_bg": tm.qss_color(tm.alpha_of(tm.info, 15)),
                "icon_color": tm.info.name(),
            },
        }

    def __init__(
        self,
        size: str = "default",
        dialog_type: str = "default",
        title: str = "",
        body_widget: QWidget = None,
        footer_type: str = FOOTER_RIGHT,
        show_close: bool = True,
        animate: bool = True,
        parent=None,
        modal: bool = False,
    ):
        # 有 parent 时作为其 owned 顶层窗口（Qt.Dialog）：弹窗不进任务栏、
        # 始终浮在宿主之上、随宿主最小化/销毁；无 parent 时保持历史行为
        # （纯顶层窗口）。注意只加 FramelessWindowHint 而不加 Qt.Dialog 会让
        # 窗口退化成宿主内的**子控件**，故两者必须同时给。
        super().__init__(parent)
        if parent is not None:
            self.setWindowFlags(Qt.Dialog | Qt.FramelessWindowHint)
        self._size = size if size in SIZE_CONFIG else "default"
        self._dialog_type = dialog_type if dialog_type in self._get_type_colors() else "default"
        self._footer_type = footer_type
        self._result = 0
        self._animate = animate
        self._modal = bool(modal)
        self._is_closing = False
        self._closing_emitted = False
        self._shown_once = False
        # Public footer API state: initialized before any footer/show path so
        # ``add_footer_button`` never raises ``AttributeError`` on a dialog
        # whose footer was never built (FOOTER_NONE) or that was never shown.
        self._footer_layout = None
        self._show_started = False
        #: 应用级方向键过滤器是否已安装（打开期间安装，关闭时卸下）
        self._nav_filter_installed = False
        #: 显式指定弹窗首次落焦控件（如收藏列表）；设置后优先于自动推断
        self._preferred_focus_widget: Optional[QWidget] = None
        #: 标题栏右上角关闭按钮（``show_close=True`` 时创建，复用 StyledIconButton）
        self._close_btn: Optional[StyledIconButton] = None

        # Drag support
        self._drag_pos: QPoint = None

        # Frameless top-level window（有 parent 时保留上面设置的 Qt.Dialog）
        if parent is None:
            self.setWindowFlags(Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_TranslucentBackground)

        # Register the OS-level window title with the dialog's own title so
        # taskbars / Win32 tools (Alt+Tab, Spy++, accessibility) don't show
        # the generic "python" placeholder. The visual header is built later
        # via _build_header(), so we capture the title here and sync it then.
        self._registered_title: str = ""

        # Animation: windowOpacity fade runs in parallel with the
        # scale/rise motion (painted from a captured content bitmap).
        self._anim_effect: Optional[DialogAnimationEffect] = None
        self._enter_opacity_anim: Optional[QPropertyAnimation] = None
        self._exit_opacity_anim: Optional[QPropertyAnimation] = None
        self._enter_motion_anim: Optional[QPropertyAnimation] = None
        self._exit_motion_anim: Optional[QPropertyAnimation] = None
        self._anim_progress: float = 1.0
        self._animating: bool = False
        self._anim_content_pixmap: Optional[QPixmap] = None
        self._enter_start_timer: Optional[QTimer] = None
        if self._animate:
            self._setup_animations()

        self.setObjectName("StyledDialog")
        # Window is larger than content to accommodate shadow
        content_width = SIZE_CONFIG[self._size]["width"]
        self.setFixedWidth(content_width + self.SHADOW_MARGIN * 2)

        # Create content container with shadow
        self._content_widget = QWidget(self)
        self._content_widget.setObjectName("DialogContent")
        register_widget_qss(self._content_widget,(f"""
            #DialogContent {{
                background-color: {tm.surface.name() if tm.is_dark_theme() else tm.qss_color(tm.alpha_of(tm.white, 96))};
                border: 1px solid {tm.qss_color(tm.alpha_of(tm.mid, 40) if tm.is_dark_theme() else tm.alpha_of(tm.text, 12))};
                border-radius: {DIALOG_CORNER_RADIUS}px;
            }}
        """))

        # Web CSS: box-shadow: var(--shadow-lg) — pre-baked soft shadow,
        # painted in paintEvent via render_soft_shadow (single drawPixmap,
        # no graphics effect on the paint path).
        # 浅色下 50% 黑阴影过重（灰晕），降到约 22%；深色保持历史 50%。
        self._shadow_color = (
            tm.alpha_of(tm.black, 50)
            if tm.is_dark_theme()
            else tm.alpha_of(tm.black, 22)
        )

        # Layout for content container
        content_layout = QVBoxLayout(self._content_widget)
        content_layout.setContentsMargins(0, 0, 0, 0)
        content_layout.setSpacing(0)

        if title or show_close:
            self._registered_title = title or "Dialog"
            self.setWindowTitle(self._registered_title)
            self._build_header(title, show_close, content_layout)
        else:
            # 没有 header（FOOTER_NONE 等场景）也要设置窗口标题，否则
            # Alt+Tab/Spy++ 会显示默认的 "python"。
            self._registered_title = "Dialog"
            self.setWindowTitle(self._registered_title)

        if body_widget:
            self._build_body(body_widget, content_layout)

        if footer_type != FOOTER_NONE:
            self._build_footer(footer_type, content_layout)

        # Position content widget with shadow margin
        self._content_widget.setGeometry(
            self.SHADOW_MARGIN, self.SHADOW_MARGIN,
            content_width, 100  # height will be adjusted
        )

    # ── Header ─────────────────────────────────────────────────────

    def _build_header(self, title: str, show_close: bool, parent_layout):
        header_frame = QWidget()
        header_frame.setObjectName("DialogHeader")
        register_widget_qss(header_frame, "background: transparent; border: none;")
        right_pad = DIALOG_HEADER_CLOSE_RIGHT if show_close else DIALOG_PAD_X
        header_frame.setContentsMargins(DIALOG_PAD_X, DIALOG_HEADER_TOP, right_pad, 0)
        header_layout = QHBoxLayout(header_frame)
        header_layout.setContentsMargins(0, 0, 0, 0)
        header_layout.setSpacing(0)

        colors = self._get_type_colors()[self._dialog_type]

        # 所有类型统一采用单行水平排布：[语义图标徽章] + 标题（stretch=1）+ [关闭按钮]
        # 消除旧版图标纵向独占一行导致的大片留白，并让关闭按钮始终严格靠右对齐。
        if self._dialog_type in ("success", "danger", "info"):
            icon_circle = DialogIconCircle(
                icon_type=self._dialog_type,
                bg_color=colors["icon_bg"],
                icon_color=colors["icon_color"],
            )
            header_layout.addWidget(icon_circle, 0, Qt.AlignmentFlag.AlignVCenter)
            header_layout.addSpacing(DIALOG_HEADER_ICON_GAP)

        title_label = self._make_label(
            title, DIALOG_TITLE_FONT_PX, QFont.Weight.DemiBold, colors["title"]
        )
        header_layout.addWidget(title_label, 1, Qt.AlignmentFlag.AlignVCenter)

        if show_close:
            header_layout.addSpacing(DIALOG_HEADER_CLOSE_GAP)
            self._close_btn = self._make_close_button()
            header_layout.addWidget(self._close_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        parent_layout.addWidget(header_frame)

    # ── Body ───────────────────────────────────────────────────────

    def _build_body(self, content: QWidget, parent_layout):
        body_frame = QWidget()
        register_widget_qss(body_frame, "background: transparent; border: none;")
        bottom_pad = (
            DIALOG_BODY_BOTTOM_NO_FOOTER
            if self._footer_type == FOOTER_NONE
            else DIALOG_BODY_BOTTOM
        )
        body_frame.setContentsMargins(DIALOG_PAD_X, DIALOG_BODY_TOP, DIALOG_PAD_X, bottom_pad)
        body_layout = QVBoxLayout(body_frame)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)
        body_layout.addWidget(content)
        parent_layout.addWidget(body_frame)

    # ── Footer ─────────────────────────────────────────────────────

    def _build_footer(self, footer_type: str, parent_layout):
        # WinUI 3 ContentDialog 风格：内容区与按钮区之间不绘制硬分割线，靠留白区分层级。
        footer_frame = QWidget()
        footer_frame.setObjectName("footer_frame")
        # Use object name selector to prevent style inheritance to child widgets
        register_widget_qss(footer_frame, "#footer_frame { background: transparent; border: none; }")
        footer_frame.setContentsMargins(
            DIALOG_PAD_X, DIALOG_FOOTER_TOP, DIALOG_PAD_X, DIALOG_FOOTER_BOTTOM
        )

        if footer_type == FOOTER_RIGHT:
            layout = QHBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            layout.addStretch()
            self._footer_layout = layout

        elif footer_type == FOOTER_CENTER:
            layout = QHBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            layout.addStretch()
            self._footer_layout = layout

        elif footer_type == FOOTER_LEFT:
            layout = QHBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            self._footer_layout = layout

        elif footer_type == FOOTER_STACKED:
            layout = QVBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_STACKED_GAP)
            self._footer_layout = layout

        elif footer_type == FOOTER_THREE:
            layout = QHBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            self._left_footer_widget = QWidget()
            register_widget_qss(self._left_footer_widget, "background: transparent;")
            self._left_footer_layout = QHBoxLayout(self._left_footer_widget)
            self._left_footer_layout.setContentsMargins(0, 0, 0, 0)
            self._left_footer_layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            layout.addWidget(self._left_footer_widget)
            layout.addStretch()
            self._right_footer_widget = QWidget()
            register_widget_qss(self._right_footer_widget, "background: transparent;")
            self._right_footer_layout = QHBoxLayout(self._right_footer_widget)
            self._right_footer_layout.setContentsMargins(0, 0, 0, 0)
            self._right_footer_layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            layout.addWidget(self._right_footer_widget)
            self._footer_layout = layout

        elif footer_type == FOOTER_WITH_HELP:
            layout = QHBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            # 复用 StyledButton（ghost / sm）替代裸 QPushButton，保持交互与主题一致。
            self._help_link = StyledButton("查看完整协议 →", variant="ghost", size="sm")
            self._help_link.setCursor(QCursor(Qt.PointingHandCursor))
            layout.addWidget(self._help_link, 0, Qt.AlignmentFlag.AlignVCenter)
            layout.addStretch()
            self._right_footer_widget = QWidget()
            register_widget_qss(self._right_footer_widget, "background: transparent;")
            self._right_footer_layout = QHBoxLayout(self._right_footer_widget)
            self._right_footer_layout.setContentsMargins(0, 0, 0, 0)
            self._right_footer_layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            layout.addWidget(self._right_footer_widget)
            self._footer_layout = layout

        elif footer_type == FOOTER_NO_BORDER:
            layout = QHBoxLayout(footer_frame)
            layout.setContentsMargins(0, 0, 0, 0)
            layout.setSpacing(DIALOG_FOOTER_BTN_GAP)
            layout.addStretch()
            self._footer_layout = layout

        parent_layout.addWidget(footer_frame)

    # ── Helpers ───────────────────────────────────────────────────

    def _make_close_button(self) -> StyledIconButton:
        """创建标题栏右上角关闭按钮（使用 Style UI 的 ``StyledIconButton``）。

        Returns:
            StyledIconButton: 32×32 的 ghost 方形关闭图标按钮。
        """
        btn = StyledIconButton(
            "close",
            size="lg",
            shape="square",
            variant="ghost",
            tooltip="关闭",
        )
        btn.setObjectName("DialogCloseButton")
        btn.setAccessibleName("关闭")
        # 保留键盘可达性：不作为初始落焦或默认按钮，但用户主动移焦上去时
        # Enter 仍可执行关闭。
        btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        btn.clicked.connect(lambda: self.close_dialog(0))
        return btn

    @property
    def close_button(self) -> Optional[StyledIconButton]:
        """返回标题栏右上角关闭按钮（``show_close=False`` 时为 ``None``）。"""
        return self._close_btn

    @staticmethod
    def _make_label(text: str, font_size: int, weight, color: str) -> QLabel:
        label = QLabel(text)
        font = styled_font(font_size)
        font.setWeight(weight)
        label.setFont(font)
        register_widget_qss(label, f"color: {color}; background: transparent; border: none;")
        return label

    # ── Public API ─────────────────────────────────────────────────

    def set_initial_focus_widget(self, widget: Optional[QWidget]) -> None:
        """指定弹窗首次获得焦点的控件（优先级高于自动推断）。

        Args:
            widget: 弹窗内的目标控件；``None`` 恢复自动选择。
        """
        self._preferred_focus_widget = widget

    def close_dialog(self, result: int = 0):
        """Close the dialog with a result code."""
        self._result = result
        self._emit_closing(result)
        self.close()

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt 虚函数名
        """弹窗键盘处理：``Esc`` 关闭、``Enter`` 执行焦点按钮、方向键空间导航。

        ``StyledDialog`` 继承 ``QWidget`` 而非 ``QDialog``，因此**没有**
        ``QDialog`` 自带的 ``Esc → reject()`` / ``Enter → 默认按钮`` 行为，
        这几类语义都必须在此显式补齐：

        - ``Esc``（无修饰键）：关闭弹窗，``result=0``；
        - ``Enter`` / ``Return``：**优先执行当前拥有焦点的按钮**；只有焦点
          不在任何按钮上（输入框 / 弹窗自身）时，才回退到默认按钮（首个
          ``primary`` / ``danger``，或唯一按钮）；
        - ``↑↓←→``：按**几何邻近**移动焦点（见 ``spatial_focus_nav``），
          使「按 ↓ 到下方按钮、按 ←→ 切横向按钮、按 ↑ 回输入框」成立。

        ``Ctrl+Esc`` 等带修饰键的组合不处理，避免与系统 / 输入法冲突；
        小键盘 Enter / 方向键携带的 ``KeypadModifier`` 不算语义修饰键。

        Args:
            event: 键盘事件。
        """
        # 焦点在列表 / 表格内时，未消费而冒泡上来的按键不应再触发弹窗的
        # 默认按钮或空间焦点导航（例如收藏夹列表末项继续按 ↓、列表按 Enter
        # 激活条目后的事件冒泡）。
        focused = QApplication.focusWidget()
        if (
            isinstance(focused, QAbstractItemView)
            and focused is not self
            and self.isAncestorOf(focused)
        ):
            super().keyPressEvent(event)
            return

        key = event.key()
        plain_key = _is_plain_key(event)

        if key == Qt.Key.Key_Escape and plain_key:
            self.close_dialog(0)
            event.accept()
            return

        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter) and plain_key:
            if self._activate_focused_button():
                event.accept()
                return
            if self._activate_default_button():
                event.accept()
                return

        if key in (
            Qt.Key.Key_Up,
            Qt.Key.Key_Down,
            Qt.Key.Key_Left,
            Qt.Key.Key_Right,
        ) and plain_key:
            from . import spatial_focus_nav

            direction = {
                Qt.Key.Key_Up: "up",
                Qt.Key.Key_Down: "down",
                Qt.Key.Key_Left: "left",
                Qt.Key.Key_Right: "right",
            }[key]
            if spatial_focus_nav.move_focus(self, direction):
                event.accept()
                return

        super().keyPressEvent(event)

    def _install_nav_filter(self) -> None:
        """安装应用级方向键过滤器（幂等；打开期间生效）。"""
        if self._nav_filter_installed:
            return
        app = QApplication.instance()
        if app is None:
            return
        app.installEventFilter(self)
        self._nav_filter_installed = True

    def _remove_nav_filter(self) -> None:
        """卸下应用级方向键过滤器（幂等）。"""
        if not self._nav_filter_installed:
            return
        self._nav_filter_installed = False
        app = QApplication.instance()
        if app is not None:
            try:
                app.removeEventFilter(self)
            except RuntimeError:
                pass

    def eventFilter(self, obj: QObject, event) -> bool:  # noqa: N802
        """应用级按键拦截：让弹窗的空间焦点导航与焦点按钮优先。

        ``QLineEdit`` 默认把 ``↑↓`` 当作历史导航，可能阻止「按 ↓ 到下方
        按钮」；同时按钮获得焦点后，Enter 也不能再绕过它去触发默认主按钮。
        这里在应用级抢先处理：只要焦点在本弹窗内，就按「焦点按钮 → 默认按钮」
        的顺序派发 Enter，方向键交给 :mod:`spatial_focus_nav`（其中单行
        输入框的 ``←→`` 会原样放行以移动插入光标）。

        Args:
            obj: 事件目标对象。
            event: 待过滤事件。

        Returns:
            bool: True 表示事件已被消费。
        """
        if event.type() != QEvent.Type.KeyPress:
            return False
        if not self._nav_filter_installed:
            return False
        # 下拉框 / 菜单弹出时按键归弹层所有
        if QApplication.activePopupWidget() is not None:
            return False
        if not _is_plain_key(event):
            return False

        focused = QApplication.focusWidget()
        if focused is None:
            # 首次按键早于延时落焦：立即补一次，保证按键不丢
            self._focus_initial_widget()
            focused = QApplication.focusWidget()
        try:
            owns_keyboard = bool(self.isActiveWindow()) or (
                focused is not None
                and (focused is self or self.isAncestorOf(focused))
            )
        except RuntimeError:
            return False
        if not owns_keyboard:
            return False

        key = event.key()

        # Esc：即使焦点停在按钮/输入框上，也必须关闭弹窗
        if key == Qt.Key.Key_Escape:
            self.close_dialog(0)
            event.accept()
            return True

        # Enter：焦点按钮优先；无按钮焦点时才回退到默认主按钮。
        # 多行文本编辑保留换行语义，不在这里拦截。
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            if isinstance(focused, (QTextEdit, QPlainTextEdit)):
                return False
            if isinstance(focused, QAbstractItemView):
                # 列表 / 表格自行处理 Enter（收藏夹按回车跳转）
                return False
            if self._activate_focused_button():
                event.accept()
                return True
            if self._activate_default_button():
                event.accept()
                return True
            return False

        direction = {
            Qt.Key.Key_Up: "up",
            Qt.Key.Key_Down: "down",
            Qt.Key.Key_Left: "left",
            Qt.Key.Key_Right: "right",
        }.get(key)
        if direction is None:
            return False
        if isinstance(focused, QAbstractItemView):
            # 列表 / 表格自行消费方向键（如收藏夹 ↑↓ 选择条目）
            return False
        from . import spatial_focus_nav

        if spatial_focus_nav.move_focus(self, direction):
            event.accept()
            return True
        return False

    def _enable_footer_button_focus(self) -> None:
        """让弹窗内的操作按钮可被键盘聚焦。

        ``StyledButton`` 全局是 ``NoFocus``（自绘按钮、鼠标专用）。但弹窗
        需要「按 ↓ 到按钮、按 ←→ 切按钮、按 Enter 触发」，因此仅对本弹窗
        内的按钮放开焦点。标题栏 ✕ 保持 Qt 默认策略：它不会被选为初始
        落焦或默认按钮，但用户主动把焦点移上去时，Enter 仍会执行它。

        注意：不能只遍历 ``_footer_layout``——部分构造路径（``footer_type``
        为 ``FOOTER_NONE`` 后惰性建 footer）在 ``showEvent`` 时该属性仍为
        ``None``，必须遍历整个子树。
        """
        for button in self.findChildren(QAbstractButton):
            try:
                if self._is_close_button(button):
                    continue
                button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
            except (AttributeError, RuntimeError):
                continue

    def _focus_initial_widget(self) -> None:
        """把键盘焦点显式交给弹窗内的首个合理控件。

        优先级：正文里的输入控件 → 主按钮 / 危险按钮 → 其它非关闭按钮。
        真实窗口下 Qt 不保证自动落焦（实测 ``focusWidget()`` 为 ``None``），
        而弹窗的 Enter / 方向键都依赖「焦点在弹窗内」，故必须显式设置。

        如果焦点已经在本弹窗的可见子控件上，则**不再重设**：``showEvent``
        会安排 0 / 80 / 200 / 350ms 多次延时落焦，入场动画结束也会再调一次；
        若无条件重设，用户刚用方向键移到的按钮会被后续调用抢回输入框。
        """
        try:
            if self._is_closing or not self.isVisible():
                return
        except RuntimeError:
            return

        focused = QApplication.focusWidget()
        if focused is not None:
            try:
                if (
                    focused is not self
                    and self.isAncestorOf(focused)
                    and focused.isVisible()
                ):
                    return
            except RuntimeError:
                return

        preferred = self._preferred_focus_widget
        if preferred is not None:
            try:
                if (
                    preferred.isVisible()
                    and preferred.isEnabled()
                    and preferred.focusPolicy() != Qt.FocusPolicy.NoFocus
                    and self.isAncestorOf(preferred)
                ):
                    preferred.setFocus(Qt.FocusReason.OtherFocusReason)
                    return
            except RuntimeError:
                self._preferred_focus_widget = None

        def _usable(widget: QWidget) -> bool:
            try:
                return (
                    widget.isVisible()
                    and widget.isEnabled()
                    and widget.focusPolicy() != Qt.FocusPolicy.NoFocus
                )
            except RuntimeError:
                return False

        # 1) 正文输入控件
        for cls in (QLineEdit, QTextEdit, QPlainTextEdit, QComboBox):
            for widget in self.findChildren(cls):
                if _usable(widget):
                    widget.setFocus(Qt.FocusReason.OtherFocusReason)
                    return

        # 2) footer 主按钮 / 危险按钮
        buttons = []
        for button in self.findChildren(QAbstractButton):
            if self._is_close_button(button) or not _usable(button):
                continue
            buttons.append(button)
        preferred = [
            b for b in buttons
            if getattr(b, "_variant", "") in ("primary", "danger")
        ]
        target = preferred[0] if preferred else (buttons[0] if buttons else None)
        if target is not None:
            try:
                target.setFocus(Qt.FocusReason.OtherFocusReason)
                return
            except RuntimeError:
                pass

        # 3) 兜底：弹窗自身接键
        try:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        except RuntimeError:
            pass

    def _is_close_button(self, button: QAbstractButton) -> bool:
        """判断是否为标题栏的关闭按钮。

        Args:
            button: 待判定按钮。

        Returns:
            bool: 是关闭按钮返回 True。
        """
        try:
            if self._close_btn is not None and button is self._close_btn:
                return True
            if button.objectName() == "DialogCloseButton":
                return True
            return button.text().strip() == "✕"
        except RuntimeError:
            return False

    def _activate_focused_button(self) -> bool:
        """执行当前拥有焦点的按钮（Enter 的第一优先级）。

        焦点在 footer 操作按钮、正文内按钮或标题栏 ✕ 上都算：用户既然把
        焦点移到了某个按钮，Enter 就必须执行它，而不是绕过去点默认主按钮。

        Returns:
            bool: 找到并触发了焦点按钮返回 True。
        """
        try:
            focused = QApplication.focusWidget()
        except RuntimeError:
            return False
        if not isinstance(focused, QAbstractButton):
            return False
        try:
            if not focused.isEnabled():
                return False
            # 应用级过滤器理论上只在弹窗拥有键盘时生效；这里再兜底一次，
            # 避免把事件目标窗口里的按钮误当成弹窗按钮。
            if not self.isAncestorOf(focused):
                return False
            focused.click()
        except RuntimeError:
            return False
        return True

    def _activate_default_button(self) -> bool:
        """触发默认按钮（首个 primary / danger，或唯一按钮）。

        仅在焦点**不在任何按钮上**（输入框 / 弹窗自身）时作为回退调用；
        焦点按钮由 :meth:`_activate_focused_button` 优先处理。

        Returns:
            bool: 找到并触发了按钮返回 True。
        """
        candidates = []
        for button in self.findChildren(QAbstractButton):
            try:
                # 入场动画期间内容层被 setVisible(False) 暂存为快照，
                # 按钮 isVisible() 为 False 但仍可点击；用 isHidden() 判断。
                if button.isHidden() or not button.isEnabled():
                    continue
            except RuntimeError:
                continue
            if self._is_close_button(button):
                continue
            candidates.append(button)
        if not candidates:
            return False
        if len(candidates) == 1:
            target = candidates[0]
        else:
            preferred = [
                b
                for b in candidates
                if getattr(b, "_variant", "") in ("primary", "danger")
            ]
            if not preferred:
                return False
            target = preferred[0]
        try:
            target.click()
        except RuntimeError:
            return False
        return True

    def _emit_closing(self, result: int) -> None:
        """发射 ``closing`` 一次（幂等；非动画路径由 closeEvent 补发）。"""
        if self._closing_emitted:
            return
        self._closing_emitted = True
        self.closing.emit(result)

    def add_footer_button(self, text: str, variant: str = "primary") -> StyledButton:
        """Append a styled button to the dialog footer.

        Must be called before the dialog is shown for the first time. If the
        dialog was built without a footer (``FOOTER_NONE``), a right-aligned
        footer is created lazily from the content layout.

        Args:
            text: Button label.
            variant: StyledButton variant (primary/secondary/ghost/danger/info).

        Returns:
            StyledButton: The created button, already added to the footer.

        Raises:
            RuntimeError: If called after the first ``show()`` (including
                after ``hide()``); footer composition is frozen once shown.
        """
        if self._show_started:
            raise RuntimeError(
                "add_footer_button() cannot be called after the dialog has "
                "been shown; add footer buttons before calling show()."
            )
        if self._footer_layout is None:
            # FOOTER_NONE dialogs have no footer container; build the default
            # right-aligned footer lazily on the existing content layout.
            self._build_footer(FOOTER_RIGHT, self._content_widget.layout())
            self._footer_type = FOOTER_RIGHT
        is_stacked = self._footer_type == FOOTER_STACKED
        button = StyledButton(text, variant=variant, block=is_stacked)
        if not is_stacked:
            button.setMinimumWidth(DIALOG_FOOTER_BTN_MIN_W)
        self._footer_layout.addWidget(button)
        return button

    def show_dialog(self) -> None:
        """Show the dialog using the shared centered/fixed-size helper."""
        _show_dialog(self)

    def remeasure(self, *, anchor_top: bool = False) -> None:
        """Recompute the window size after the body content changed.

        Dialogs are sized once by :func:`_show_dialog` and then kept at a
        fixed size, so a runtime state switch (for example a progress view
        replaced by a details view) must explicitly re-run the measurement.

        Args:
            anchor_top: When True, keep the dialog top-left position fixed
                (clamped to the current screen's bottom edge) so expanding or
                collapsing controls never shifts the header/preview vertically.
                When False (default), preserve the window center.
        """
        old_pos = self.pos()
        center = self.frameGeometry().center()
        _measure_and_apply(self)
        if anchor_top:
            nx, ny = old_pos.x(), old_pos.y()
            screen = QApplication.screenAt(center) or QApplication.primaryScreen()
            if screen is not None:
                sg = screen.availableGeometry()
                if ny + self.height() > sg.bottom():
                    ny = max(sg.top(), sg.bottom() - self.height())
            self.move(nx, ny)
        else:
            self.move(
                center.x() - self.width() // 2,
                center.y() - self.height() // 2,
            )

    def _on_finished(self, result: int):
        self.finished.emit(result)

    # ── Animation ──────────────────────────────────────────────────

    def _get_anim_progress(self) -> float:
        return self._anim_progress

    def _set_anim_progress(self, value: float) -> None:
        self._anim_progress = max(0.0, min(1.0, float(value)))
        if self._animating:
            self.update()

    #: 0.0 = 缩小且下沉的起始态，1.0 = 稳态；入场/退场共用同一属性。
    anim_progress = Property(float, _get_anim_progress, _set_anim_progress)

    def _setup_animations(self) -> None:
        """Wire the fade and the scale/rise motion to parallel animations.

        Opacity goes through ``windowOpacity`` (WM-composited), while the
        scale/rise part animates :attr:`anim_progress` and is turned into
        a painter transform in ``paintEvent``. Enter uses OutCubic (fast
        start, gentle settle); exit mirrors it with InCubic.
        """
        self._anim_effect = DialogAnimationEffect(self)
        self._anim_effect.opacity = 1.0
        self._anim_effect.scale = 1.0

        self._enter_opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._enter_opacity_anim.setDuration(self.ANIM_DURATION)
        self._enter_opacity_anim.setStartValue(0.0)
        self._enter_opacity_anim.setEndValue(1.0)
        self._enter_opacity_anim.setEasingCurve(QEasingCurve.OutCubic)

        self._exit_opacity_anim = QPropertyAnimation(self, b"windowOpacity", self)
        self._exit_opacity_anim.setDuration(self.ANIM_DURATION)
        self._exit_opacity_anim.setStartValue(1.0)
        self._exit_opacity_anim.setEndValue(0.0)
        self._exit_opacity_anim.setEasingCurve(QEasingCurve.InCubic)

        # Motion (scale + rise). The exit animation owns the close hand-off
        # so finished() cannot fire twice when both animations end together.
        self._enter_motion_anim = QPropertyAnimation(self, b"anim_progress", self)
        self._enter_motion_anim.setDuration(self.ANIM_DURATION)
        self._enter_motion_anim.setStartValue(0.0)
        self._enter_motion_anim.setEndValue(1.0)
        self._enter_motion_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._enter_motion_anim.finished.connect(self._end_motion)

        # Child timer: the deferred start is dropped automatically if the
        # dialog is destroyed before the first tick (QTimer.singleShot(0,
        # bound_method) would fire into a deleted C++ object).
        self._enter_start_timer = QTimer(self)
        self._enter_start_timer.setSingleShot(True)
        self._enter_start_timer.setInterval(0)
        self._enter_start_timer.timeout.connect(self._start_enter_motion)

        self._exit_motion_anim = QPropertyAnimation(self, b"anim_progress", self)
        self._exit_motion_anim.setDuration(self.ANIM_DURATION)
        self._exit_motion_anim.setStartValue(1.0)
        self._exit_motion_anim.setEndValue(0.0)
        self._exit_motion_anim.setEasingCurve(QEasingCurve.InCubic)
        self._exit_motion_anim.finished.connect(self._finish_close)

    def _begin_motion(self) -> None:
        """Capture the content bitmap and switch to the transformed paint path.

        The real content widget is hidden for the duration of the motion so
        the scaled copy can be drawn with a painter transform; the steady
        path stays untouched (one shadow blit, no extra pixmap). Re-entrant
        calls (closing mid-enter) reuse the already captured bitmap.
        """
        if self._animating and self._anim_content_pixmap is not None:
            return
        if self._content_widget is None or not self._content_widget.isVisible():
            return
        if self._content_widget.width() <= 0 or self._content_widget.height() <= 0:
            return
        self._anim_content_pixmap = self._content_widget.grab()
        # Flip the paint path before hiding the widget so the very next
        # repaint already draws the snapshot (no blank frame in between).
        self._animating = True
        self._content_widget.setVisible(False)
        self.update()

    def _end_motion(self) -> None:
        """Restore the steady paint path once the motion is over."""
        self._animating = False
        self._anim_content_pixmap = None
        self._anim_progress = 1.0
        if self._content_widget is not None:
            self._content_widget.setVisible(True)
        # 入场动画结束、内容层恢复可见后，把焦点落到首个控件
        self._focus_initial_widget()
        self.update()

    def _start_enter_motion(self) -> None:
        """Start the enter fade + motion once the first frame is laid out."""
        if (
            self._is_closing
            or not self.isVisible()
            or self._enter_opacity_anim is None
            or self._enter_motion_anim is None
        ):
            return
        self._begin_motion()
        self._anim_progress = 0.0
        self._enter_opacity_anim.start()
        self._enter_motion_anim.start()
        self.update()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        # 登记到存活弹窗表：供快捷键派发器做上下文阻断。
        # 放在 showEvent 而非仅 _show_dialog，是为了覆盖直接 ``dialog.show()``
        # 的调用方（如储存池重命名弹窗）。
        try:
            _register_dialog(self)
        except Exception:  # noqa: BLE001 - 登记失败不影响弹窗显示
            pass
        # 应用级方向键过滤器：输入框（QLineEdit）会自己消费 ↑↓←→，
        # 必须在应用级抢先拦截，弹窗内的空间焦点导航才生效。
        self._install_nav_filter()
        # footer 按钮放开焦点（StyledButton 全局 NoFocus，弹窗需要键盘可达）
        self._enable_footer_button_focus()
        # 入场动画会把内容层临时隐藏成快照，子控件此时无法聚焦；先把焦点
        # 收到弹窗自身，保证动画期间 Enter / Esc 也能被应用级过滤器处理。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFocus(Qt.FocusReason.OtherFocusReason)
        # 真实窗口下 Qt 常常不会自动把焦点交给弹窗子控件（实测 focusWidget
        # 为 None，导致 Enter / 方向键全部失效）。下一轮事件循环显式落焦；
        # 再补一次延时落焦，覆盖入场动画 / 窗口激活晚于首次 showEvent 的情况。
        QTimer.singleShot(0, self._focus_initial_widget)
        QTimer.singleShot(80, self._focus_initial_widget)
        QTimer.singleShot(200, self._focus_initial_widget)
        QTimer.singleShot(350, self._focus_initial_widget)
        # Gate for the public footer API: once the dialog has been shown,
        # footer composition is frozen. Independent of animation state and
        # never reset by hide(), unlike ``_shown_once`` / isVisible().
        self._show_started = True
        if (
            self._animate
            and self._enter_opacity_anim is not None
            and not self._shown_once
        ):
            self._shown_once = True
            self.setWindowOpacity(0.0)
            # Defer one tick so the content widget is polished and laid out
            # before grab(); the window is already fully transparent here.
            if self._enter_start_timer is not None:
                self._enter_start_timer.start()

    def closeEvent(self, event) -> None:
        # 关闭动作开始即通知观察方（占位释放/模态解除/存活表反登记）：
        # 退场动画期间窗口仍可见，等到 finished 就太晚了。
        self._emit_closing(self._result)
        # 卸下应用级方向键过滤器（避免弹窗关闭后仍在拦截其它控件）
        self._remove_nav_filter()
        if (
            self._animate
            and not self._is_closing
            and self._exit_opacity_anim is not None
            and self._exit_motion_anim is not None
        ):
            self._is_closing = True
            event.ignore()
            # Reverse from whatever state the enter animation reached.
            self._begin_motion()
            if self._enter_motion_anim is not None:
                self._enter_motion_anim.stop()
            self._enter_opacity_anim.stop()
            self._exit_motion_anim.stop()
            self._exit_motion_anim.setStartValue(float(self._anim_progress))
            self._exit_opacity_anim.stop()
            self._exit_opacity_anim.setStartValue(float(self.windowOpacity()))
            self._exit_opacity_anim.start()
            self._exit_motion_anim.start()
            return
        self._is_closing = False
        self.setWindowOpacity(1.0)
        self._on_finished(self._result)
        super().closeEvent(event)

    def _finish_close(self) -> None:
        self._end_motion()
        self.close()

    # ── Drag support ───────────────────────────────────────────────

    def _is_draggable_press(self, pos: QPoint) -> bool:
        """判断点击位置是否落在弹窗内容区的空白/非交互区域（允许拖拽窗口）。

        排除内容卡片外侧的透明阴影留白，以及按钮、输入框、列表、滚动条、
        可选中文本与带点击/输入光标的交互控件，保证交互控件不被拖拽劫持。

        Args:
            pos: 相对本窗口的逻辑坐标。

        Returns:
            bool: 允许拖拽返回 True，否则返回 False。
        """
        if (
            self._content_widget is None
            or not self._content_widget.geometry().contains(pos)
        ):
            return False
        widget = self.childAt(pos)
        while (
            widget is not None
            and widget is not self._content_widget
            and widget is not self
        ):
            if isinstance(
                widget,
                (
                    QAbstractButton,
                    QLineEdit,
                    QTextEdit,
                    QPlainTextEdit,
                    QComboBox,
                    QAbstractSlider,
                    QAbstractSpinBox,
                    QAbstractItemView,
                    QScrollBar,
                ),
            ):
                return False
            if isinstance(widget, QLabel):
                # QLabel 默认自带 LinksAccessibleByMouse，只排除真正可选中文本或
                # 开启外链跳转的标签，避免标题与说明文案无法拖拽弹窗。
                flags = widget.textInteractionFlags()
                if (
                    bool(flags & Qt.TextInteractionFlag.TextSelectableByMouse)
                    or widget.openExternalLinks()
                ):
                    return False
            if widget.cursor().shape() in (
                Qt.CursorShape.PointingHandCursor,
                Qt.CursorShape.IBeamCursor,
            ):
                return False
            widget = widget.parentWidget()
        return True

    def mousePressEvent(self, event: QMouseEvent):
        """在弹窗内容区的空白/非交互区域按住左键即可拖拽移动窗口。"""
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            if self._is_draggable_press(pos):
                self._drag_pos = (
                    event.globalPosition().toPoint() - self.frameGeometry().topLeft()
                )
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent):
        """Drag the window."""
        if self._drag_pos is not None and event.buttons() & Qt.LeftButton:
            new_pos = event.globalPosition().toPoint() - self._drag_pos
            self.move(new_pos)
            event.accept()
        else:
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        self._drag_pos = None
        super().mouseReleaseEvent(event)

    def _paint_shadow(self, painter: QPainter, geom: QRect) -> None:
        """Composite the pre-baked content shadow at its steady position."""
        shadow = render_soft_shadow(
            geom.width(), geom.height(), DIALOG_CORNER_RADIUS, self.SHADOW_BLUR,
            self._shadow_color, self.SHADOW_MARGIN,
        )
        if shadow.isNull():
            return
        # 位图内边距可能大于 SHADOW_MARGIN（由 blur 推导），按实际
        # 尺寸反推偏移，保证阴影与内容框同心且不被 pixmap 边界裁断。
        pad = (shadow.width() - geom.width()) // 2
        painter.drawPixmap(
            geom.x() - pad,
            geom.y() - pad + self.SHADOW_OFFSET_Y,
            shadow,
        )

    def _paint_motion_frame(self, painter: QPainter, geom: QRect) -> None:
        """Draw shadow + captured content under the entry/exit transform.

        The transform is anchored at the content centre: progress 0.0 sits
        slightly smaller and lower (``ANIM_START_SCALE`` /
        ``ANIM_START_OFFSET_Y``), progress 1.0 is the steady state, so the
        exit animation reverses the enter motion for free.
        """
        progress = self._anim_progress
        scale = self.ANIM_START_SCALE + (1.0 - self.ANIM_START_SCALE) * progress
        offset_y = self.ANIM_START_OFFSET_Y * (1.0 - progress)
        center_x = geom.x() + geom.width() / 2.0
        center_y = geom.y() + geom.height() / 2.0
        painter.save()
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.translate(center_x, center_y + offset_y)
            painter.scale(scale, scale)
            painter.translate(-center_x, -center_y)
            self._paint_shadow(painter, geom)
            if self._anim_content_pixmap is not None:
                # ``_content_widget.grab()`` 会先按矩形填充 QSS background-color，
                # 导致 border-radius 外侧的四个角像素不透明；动画帧按同半径
                # 圆角路径裁切，消除入场/退场期间的四角直角闪现。
                clip = QPainterPath()
                clip.addRoundedRect(
                    QRectF(geom),
                    float(DIALOG_CORNER_RADIUS),
                    float(DIALOG_CORNER_RADIUS),
                )
                painter.save()
                try:
                    painter.setClipPath(clip)
                    painter.drawPixmap(geom.topLeft(), self._anim_content_pixmap)
                finally:
                    painter.restore()
        finally:
            painter.restore()

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint the shadow (and the animated content copy during transitions).

        The root stays transparent (``WA_TranslucentBackground``); in the
        steady state the shadow bitmap is composited with one ``drawPixmap``
        before the children paint themselves on top. While the enter/exit
        motion runs, the children are hidden and a captured copy is drawn
        under the same transform instead.
        """
        painter = QPainter(self)
        try:
            geom = self._content_widget.geometry()
            if self._animating and self._anim_content_pixmap is not None:
                self._paint_motion_frame(painter, geom)
                return
            self._paint_shadow(painter, geom)
        finally:
            painter.end()

    def resizeEvent(self, event):
        """Resize content widget to fit within shadow margins."""
        super().resizeEvent(event)
        if self._content_widget:
            content_width = self.width() - self.SHADOW_MARGIN * 2
            content_height = max(
                0,
                self.height() - self.SHADOW_MARGIN * 2 - self.SHADOW_OFFSET_Y,
            )
            self._content_widget.setGeometry(
                self.SHADOW_MARGIN, self.SHADOW_MARGIN,
                content_width, content_height
            )


# ── DialogIconCircle ───────────────────────────────────────────────

class DialogIconCircle(QWidget):
    """Semantic icon badge for success / danger / info dialog headers.

    统一使用 ``icon_utils.render_icon`` 矢量路径绘制，替代旧版混合的
    ``Segoe UI Symbol`` 字符与超大实心 SVG，保证各弹窗类型线宽、尺寸与
    视觉重量一致。
    """

    _ICON_NAME_MAP: Dict[str, str] = {
        "success": "checkmark",
        "danger": "warning",
        "info": "info",
    }

    def __init__(self, icon_type: str = "success",
                 bg_color: str = None, icon_color: str = None, parent=None):
        if bg_color is None:
            bg_color = tm.qss_color(tm.alpha_of(tm.mid, 12))
        if icon_color is None:
            icon_color = tm.mid.name()
        super().__init__(parent)
        self._icon_type = icon_type
        self._bg_color = QColor(bg_color) if not bg_color.startswith("rgba") else self._parse_rgba(bg_color)
        self._icon_color = QColor(icon_color)
        self.setFixedSize(DIALOG_ICON_BADGE_SIZE, DIALOG_ICON_BADGE_SIZE)

    @staticmethod
    def _parse_rgba(rgba: str) -> QColor:
        parts = rgba.replace("rgba(", "").replace(")", "").split(",")
        return QColor(int(parts[0]), int(parts[1]), int(parts[2]), int(float(parts[3]) * 255))

    def paintEvent(self, event: QPaintEvent):
        del event
        painter = QPainter(self)
        if not painter.isActive():
            return
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            w = float(self.width())
            h = float(self.height())
            badge_rect = QRectF(0.5, 0.5, w - 1.0, h - 1.0)
            border_color = QColor(self._icon_color)
            border_color.setAlpha(46)
            painter.setPen(border_color)
            painter.setBrush(self._bg_color)
            painter.drawRoundedRect(badge_rect, DIALOG_ICON_RADIUS, DIALOG_ICON_RADIUS)

            glyph = float(DIALOG_ICON_GLYPH_SIZE)
            icon_rect = QRectF((w - glyph) / 2.0, (h - glyph) / 2.0, glyph, glyph)
            icon_name = self._ICON_NAME_MAP.get(self._icon_type, "info")
            render_icon(painter, icon_name, icon_rect, self._icon_color)
        finally:
            painter.end()


# ══════════════════════════════════════════════════════════════════
#  Factory Functions
# ══════════════════════════════════════════════════════════════════

def _make_body_label(text: str) -> QWidget:
    w = QWidget()
    register_widget_qss(w, "background: transparent;")
    lbl = QLabel(text)
    lbl.setWordWrap(True)
    lbl.setFont(styled_font(DIALOG_BODY_FONT_PX))
    register_widget_qss(
        lbl,
        f"font-size: {DIALOG_BODY_FONT_PX}px; color: {tm.qss_color(tm.text_secondary)}; background: transparent;",
    )
    lay = QVBoxLayout(w)
    lay.setContentsMargins(0, 0, 0, 0)
    lay.addWidget(lbl)
    return w


def _invalidate_layout_tree(widget: QWidget) -> None:
    """Recursively invalidate and activate nested layouts bottom-up."""
    layout = widget.layout()
    if layout is None:
        return
    for i in range(layout.count()):
        item = layout.itemAt(i)
        child = item.widget()
        if child is not None and child.layout() is not None:
            _invalidate_layout_tree(child)
    layout.invalidate()
    layout.activate()


def _measure_and_apply(dialog: StyledDialog) -> tuple[int, int]:
    """Measure the dialog content and apply the resulting fixed size.

    Args:
        dialog: Dialog whose body/footer content is already populated.

    Returns:
        tuple[int, int]: ``(content_width, content_height)`` in pixels.
    """
    content_width = SIZE_CONFIG[dialog._size]["width"]

    # Set content widget fixed width so layout can compute height properly
    dialog._content_widget.setFixedWidth(content_width)

    # Force bottom-up layout calculation before measuring (handles deeply
    # nested panels such as collapsible option grids inside body widgets).
    dialog._content_widget.ensurePolished()
    _invalidate_layout_tree(dialog._content_widget)
    content_layout = dialog._content_widget.layout()

    # Calculate content height by summing all layout items
    content_height = 0
    margins = content_layout.contentsMargins()
    content_height += margins.top() + margins.bottom()

    for i in range(content_layout.count()):
        item = content_layout.itemAt(i)
        if item.widget():
            _invalidate_layout_tree(item.widget())
            content_height += item.widget().sizeHint().height()
        elif item.layout():
            content_height += item.layout().totalSizeHint().height()
        content_height += content_layout.spacing()

    # Remove last spacing
    if content_layout.count() > 0:
        content_height -= content_layout.spacing()

    if content_height < 80:
        content_height = 80

    dialog.setFixedSize(
        content_width + dialog.SHADOW_MARGIN * 2,
        # 底部额外预留阴影下沉量，避免 +OFFSET_Y 后的位图被窗口底边裁掉。
        content_height + dialog.SHADOW_MARGIN * 2 + dialog.SHADOW_OFFSET_Y,
    )
    dialog._content_widget.setGeometry(
        dialog.SHADOW_MARGIN,
        dialog.SHADOW_MARGIN,
        content_width,
        content_height,
    )
    content_layout.activate()
    return content_width, content_height


#: 当前存活的弹窗（``_show_dialog`` 登记，``finished``/``destroyed`` 反登记）。
#: 用于主窗口关闭时统一回收，避免「主界面没了、弹窗还浮在桌面上」。
_live_dialogs: List[StyledDialog] = []


def _forget_dialog(dialog: StyledDialog) -> None:
    """从存活弹窗表中移除 ``dialog``（身份比较，幂等，可安全重入）。"""
    global _live_dialogs
    if not _live_dialogs:
        return
    _live_dialogs = [d for d in _live_dialogs if d is not dialog]


def live_dialog_count() -> int:
    """返回当前存活的 ``StyledDialog`` 数量（供快捷键派发器做上下文阻断）。

    ``StyledDialog`` 继承 ``QWidget``（非 ``QDialog``），且用的是
    ``Qt.Dialog`` 标志而非 ``Qt.Popup``，因此既不命中
    ``QApplication.activePopupWidget()`` 也不命中
    ``QApplication.activeModalWidget()``。派发器必须通过本计数判断。

    关闭动画期间弹窗仍在 ``_live_dialogs`` 内，但语义上已关闭——这里保持
    「计入」，即宁可多阻断约 180ms，也不抢弹窗内的按键。

    Returns:
        int: 存活弹窗数量。
    """
    return len(_live_dialogs)


def _register_dialog(dialog: StyledDialog) -> None:
    """登记弹窗到存活表，并在关闭/销毁时自动反登记。

    监听 ``closing``（关闭动作开始）而非 ``finished``（退场动画结束）：
    动画期间窗口仍可见，但语义上已经关闭——统一回收与占位释放都必须
    立刻生效。
    """
    _forget_dialog(dialog)
    _live_dialogs.append(dialog)
    closing = getattr(dialog, "closing", None)
    if closing is not None:
        try:
            closing.connect(lambda *_: _forget_dialog(dialog))
        except (RuntimeError, TypeError):
            pass
    try:
        dialog.finished.connect(lambda *_: _forget_dialog(dialog))
    except (RuntimeError, TypeError):
        pass
    try:
        dialog.destroyed.connect(lambda *_: _forget_dialog(dialog))
    except (RuntimeError, TypeError):
        pass


def active_dialogs() -> List[StyledDialog]:
    """返回当前存活的弹窗快照（已剔除销毁/已关闭/关闭中的实例）。

    Returns:
        List[StyledDialog]: 存活弹窗列表（调用方持有的独立副本）。
    """
    alive: List[StyledDialog] = []
    for dialog in _live_dialogs:
        try:
            if getattr(dialog, "_is_closing", False):
                continue
            if dialog.isVisible():
                alive.append(dialog)
        except RuntimeError:
            continue
    return alive


def close_active_dialogs(owner_window: Optional[QWidget] = None) -> int:
    """关闭当前存活的弹窗（主窗口/设置窗口关闭、程序退出时统一回收）。

    刻意跳过退场动画（``_animate=False``）：退出路径不能被 180ms 的视觉
    过渡拖住，也避免动画定时器在窗口销毁后回调。

    Args:
        owner_window: 只关闭该窗口拥有的弹窗；``None`` 关闭全部。

    Returns:
        int: 实际尝试关闭的弹窗数量。
    """
    targets: List[StyledDialog] = []
    for dialog in list(_live_dialogs):
        try:
            if not dialog.isVisible() and not getattr(dialog, "_is_closing", False):
                continue
        except RuntimeError:
            continue
        targets.append(dialog)
    if owner_window is not None:
        filtered: List[StyledDialog] = []
        for dialog in targets:
            try:
                if dialog.parentWidget() is owner_window:
                    filtered.append(dialog)
            except RuntimeError:
                continue
        targets = filtered
    closed = 0
    for dialog in targets:
        try:
            dialog._animate = False
            dialog.close_dialog(0)
            closed += 1
        except (RuntimeError, AttributeError):
            continue
        finally:
            _forget_dialog(dialog)
    return closed


def _show_dialog(dialog: StyledDialog):
    """Position dialog at screen center (where mouse is) and show it."""
    content_width, content_height = _measure_and_apply(dialog)

    # Owned dialogs center over their owner so a modal prompt always covers
    # the window it blocks; standalone dialogs keep centering on the cursor's
    # screen (multi-monitor aware).
    owner = dialog.parentWidget()
    anchor = None
    if owner is not None:
        try:
            if owner.isVisible():
                anchor = owner.window()
        except RuntimeError:
            anchor = None

    if anchor is not None:
        anchor_geom = anchor.frameGeometry()
        cx = anchor_geom.x() + (anchor_geom.width() - content_width) // 2 - dialog.SHADOW_MARGIN
        cy = anchor_geom.y() + (anchor_geom.height() - content_height) // 2 - dialog.SHADOW_MARGIN
        screen_geom = QApplication.screenAt(anchor_geom.center())
        if screen_geom is not None:
            screen_geom = screen_geom.availableGeometry()
    else:
        # Move to screen center (cursor's screen so multi-monitor setups are honored)
        cursor_pos = QCursor.pos()
        screen = QApplication.screenAt(cursor_pos)
        if not screen:
            screen = QApplication.primaryScreen()
        screen_geom = screen.availableGeometry()
        # Center the visible content area (excluding the shadow margin) on the
        # screen. Computing the offset from the content's own center prevents the
        # visual drift caused by the shadow margin being double-counted.
        cx = screen_geom.x() + (screen_geom.width() - content_width) // 2 - dialog.SHADOW_MARGIN
        cy = screen_geom.y() + (screen_geom.height() - content_height) // 2 - dialog.SHADOW_MARGIN

    if screen_geom is not None:
        cx = max(screen_geom.x(), cx)
        cy = max(screen_geom.y(), cy)
    dialog.move(cx, cy)

    # Show at correct size and position
    dialog.show()
    dialog.raise_()
    dialog.activateWindow()

    _register_dialog(dialog)
    if getattr(dialog, "_modal", False):
        try:
            get_modal_guard().push(dialog, owner.window() if owner is not None else None)
        except (RuntimeError, AttributeError):
            pass



def create_basic_dialog(
    title: str = "确认删除",
    message: str = "确定要删除这个项目吗？此操作无法撤销。",
    cancel_text: str = "取消",
    confirm_text: str = "确认",
    animate: bool = True,
    parent: Optional[QWidget] = None,
    modal: bool = False,
) -> StyledDialog:
    """Basic confirmation dialog.

    Args:
        title: 弹窗标题。
        message: 主体文本。
        cancel_text: 取消按钮文案（空串表示不显示）。
        confirm_text: 确认按钮文案。
        animate: 是否启用入场/出场动画。
        parent: 宿主控件；传入后弹窗为宿主拥有的顶层窗口（``Qt.Dialog``），
            关闭宿主时随之销毁。
        modal: True 时以自定义模态遮挡宿主窗口（见 ``components.modal_guard``）。
    """
    body = _make_body_label(message)
    dialog = StyledDialog(
        animate=animate, title=title, body_widget=body, parent=parent, modal=modal
    )
    if cancel_text:
        cancel_btn = dialog.add_footer_button(cancel_text, variant="secondary")
        cancel_btn.clicked.connect(lambda: dialog.close_dialog(0))
    confirm_btn = dialog.add_footer_button(confirm_text, variant="primary")
    confirm_btn.clicked.connect(lambda: dialog.close_dialog(1))
    _show_dialog(dialog)
    return dialog


# Maps CustomMessageBox style names to StyledButton variants.
_VARIANT_MAP: Dict[str, str] = {
    "primary": "primary",
    "secondary": "secondary",
    "ghost": "ghost",
    "danger": "danger",
    "info": "info",
    "normal": "ghost",
}


def create_custom_dialog(
    title: str,
    message: str,
    buttons: List[str],
    variants: Optional[List[str]] = None,
    vertical: bool = False,
    dialog_type: str = "default",
    show_close: bool = False,
    animate: bool = True,
    parent: Optional[QWidget] = None,
    modal: bool = False,
) -> StyledDialog:
    """兼容 CustomMessageBox 接口的多按钮弹窗。

    Args:
        title: 弹窗标题。
        message: 主体文本。
        buttons: 按钮文案列表（从左到右/从上到下）。
        variants: 与 buttons 一一对应的变体名（primary/secondary/ghost/danger/info/normal）。
        vertical: True 则按钮纵向排列，否则横向。
        dialog_type: 弹窗类型（default/success/danger/info），影响图标。
        show_close: 是否显示右上角关闭按钮。
        animate: 是否启用入场/出场动画。
        parent: 宿主控件（owned 顶层窗口，随宿主销毁）。
        modal: True 时以自定义模态遮挡宿主窗口。
    """
    body = _make_body_label(message)
    footer_type = FOOTER_STACKED if vertical else FOOTER_RIGHT
    dialog = StyledDialog(
        animate=animate,
        dialog_type=dialog_type if dialog_type in ("success", "danger", "info", "default") else "default",
        title=title,
        body_widget=body,
        footer_type=footer_type,
        show_close=show_close,
        parent=parent,
        modal=modal,
    )
    for idx, text in enumerate(buttons):
        variant_name = variants[idx] if variants and idx < len(variants) else "primary"
        variant = _VARIANT_MAP.get(variant_name, "primary")
        btn = dialog.add_footer_button(text, variant=variant)
        btn.clicked.connect(lambda *args, i=idx, d=dialog: d.close_dialog(i))
    _show_dialog(dialog)
    return dialog




def ask_custom_dialog(
    title: str,
    message: str,
    buttons: List[str],
    variants: Optional[List[str]] = None,
    vertical: bool = False,
    dialog_type: str = "default",
    show_close: bool = False,
    animate: bool = True,
    parent: Optional[QWidget] = None,
    modal: bool = False,
) -> int:
    """同步阻塞的多按钮弹窗：返回被点击按钮的索引（0-based）。

    ``StyledDialog`` 继承自 QWidget（无 ``exec()``），本助手以
    ``QEventLoop`` 阻塞当前调用直至用户点击按钮 / 关闭对话框；
    ``finished`` 未发射（ESC/关闭按钮）时兜底返回 0。

    Args:
        title: 弹窗标题。
        message: 主体文本。
        buttons: 按钮文案列表。
        variants: 与 buttons 一一对应的变体名（primary/secondary/ghost/danger/info/normal）。
        vertical: True 则按钮纵向排列，否则横向。
        dialog_type: 弹窗类型（default/success/danger/info），影响图标。
        show_close: 是否显示右上角关闭按钮。
        animate: 是否启用入场/出场动画。
        parent: 宿主控件（owned 顶层窗口，随宿主销毁）。
        modal: True 时以自定义模态遮挡宿主窗口。

    Returns:
        int: 被点击按钮的索引；关闭路径兜底返回 0。
    """
    dialog = create_custom_dialog(
        title=title,
        message=message,
        buttons=buttons,
        variants=variants,
        vertical=vertical,
        dialog_type=dialog_type,
        show_close=show_close,
        animate=animate,
        parent=parent,
        modal=modal,
    )
    result: List[int] = [0]
    loop = QEventLoop()

    def _on_finished(idx: int) -> None:
        result[0] = idx
        loop.quit()

    dialog.finished.connect(_on_finished)
    # 兜底：用户用 ESC / 关闭按钮时 finished 可能不发射
    dialog.destroyed.connect(loop.quit)
    loop.exec()
    return result[0]


def create_danger_dialog(
    title: str = "确认永久删除",
    message: str = "此操作将永久删除该项目及其所有关联数据，无法恢复。请确认是否继续？",
    cancel_text: str = "取消",
    confirm_text: str = "确认删除",
    animate: bool = True,
    parent: Optional[QWidget] = None,
    modal: bool = False,
) -> StyledDialog:
    """Danger dialog with warning icon and red confirm button.

    Args:
        title: 弹窗标题。
        message: 主体文本。
        cancel_text: 取消按钮文案（空串表示不显示）。
        confirm_text: 确认按钮文案。
        animate: 是否启用入场/出场动画。
        parent: 宿主控件（owned 顶层窗口，随宿主销毁）。
        modal: True 时以自定义模态遮挡宿主窗口。
    """
    body = _make_body_label(message)
    dialog = StyledDialog(
        animate=animate,
        dialog_type="danger",
        title=title,
        body_widget=body,
        parent=parent,
        modal=modal,
    )
    if cancel_text:
        cancel_btn = dialog.add_footer_button(cancel_text, variant="secondary")
        cancel_btn.clicked.connect(lambda: dialog.close_dialog(0))
    confirm_btn = dialog.add_footer_button(confirm_text, variant="danger")
    confirm_btn.clicked.connect(lambda: dialog.close_dialog(1))
    _show_dialog(dialog)
    return dialog


def create_input_dialog(
    title: str = "重命名",
    message: str = "请输入新的名称：",
    placeholder: str = "输入新名称...",
    cancel_text: str = "取消",
    confirm_text: str = "确认",
    show_close: bool = False,
    animate: bool = True,
    parent: Optional[QWidget] = None,
    modal: bool = False,
) -> StyledDialog:
    """Input dialog with a text field.

    Args:
        title: 弹窗标题。
        message: 输入框上方的说明文本。
        placeholder: 输入框占位文案。
        cancel_text: 取消按钮文案（空串表示不显示）。
        confirm_text: 确认按钮文案。
        show_close: 是否显示右上角关闭按钮。
        animate: 是否启用入场/出场动画。
        parent: 宿主控件（owned 顶层窗口，随宿主销毁）。
        modal: True 时以自定义模态遮挡宿主窗口。
    """
    body = QWidget()
    register_widget_qss(body, "background: transparent;")
    body_layout = QVBoxLayout(body)
    body_layout.setContentsMargins(0, 0, 0, 0)
    body_layout.setSpacing(12)

    msg_label = QLabel(message)
    msg_label.setWordWrap(True)
    msg_label.setFont(styled_font(DIALOG_BODY_FONT_PX))
    register_widget_qss(
        msg_label,
        f"font-size: {DIALOG_BODY_FONT_PX}px; color: {tm.qss_color(tm.text_secondary)}; background: transparent;",
    )
    body_layout.addWidget(msg_label)

    # 复用项目 StyledLineEdit（继承 QLineEdit，保持全部接口与键盘测试兼容）
    input_field = StyledLineEdit(size="default")
    input_field.setPlaceholderText(placeholder)
    body_layout.addWidget(input_field)

    dialog = StyledDialog(
        animate=animate,
        title=title,
        body_widget=body,
        show_close=show_close,
        parent=parent,
        modal=modal,
    )
    dialog._input_field = input_field

    if cancel_text:
        cancel_btn = dialog.add_footer_button(cancel_text, variant="secondary")
        cancel_btn.clicked.connect(lambda: dialog.close_dialog(0))
    confirm_btn = dialog.add_footer_button(confirm_text, variant="primary")
    confirm_btn.clicked.connect(lambda: dialog.close_dialog(1))
    _show_dialog(dialog)
    return dialog


# ── Progress dialogs ───────────────────────────────────────────────


class StyledProgressDialog(StyledDialog):
    """基于统一 Styled 组件的无边框进度弹窗（替代原生 ``QProgressDialog``）。

    复用 :class:`StyledDialog`、:class:`StyledProgress` 与
    :class:`StyledButton`，保持与项目其余弹窗一致的阴影、圆角、主题配色、
    模态守卫与快捷键行为。
    """

    canceled = Signal()

    def __init__(
        self,
        title: str = "处理进度",
        label: str = "正在处理…",
        cancel_text: str = "取消",
        minimum: int = 0,
        maximum: int = 100,
        animate: bool = True,
        parent: Optional[QWidget] = None,
        modal: bool = True,
        show_close: bool = False,
    ) -> None:
        self._label_text = str(label)
        self._minimum = int(minimum)
        self._maximum = int(maximum)
        self._value = self._minimum
        self._canceled = False
        self._completed = False
        self._exec_loop: Optional[QEventLoop] = None

        body = QWidget()
        register_widget_qss(body, "background: transparent;")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(0)

        is_indeterminate = self._maximum <= self._minimum
        initial_value_label = (
            "" if is_indeterminate else f"{self._minimum} / {self._maximum}"
        )
        self._progress = StyledProgress(
            value=1.0 if is_indeterminate else 0.0,
            size="default",
            striped=is_indeterminate,
            label_title=self._label_text,
            label_value=initial_value_label,
            label_inline=not is_indeterminate,
        )
        body_layout.addWidget(self._progress)

        super().__init__(
            size="default",
            dialog_type="default",
            title=title,
            body_widget=body,
            footer_type=FOOTER_RIGHT if cancel_text else FOOTER_NONE,
            show_close=show_close,
            animate=animate,
            parent=parent,
            modal=modal,
        )

        self._cancel_button: Optional[StyledButton] = None
        if cancel_text:
            self._cancel_button = self.add_footer_button(
                cancel_text, variant="secondary"
            )
            self._cancel_button.clicked.connect(lambda: self.close_dialog(0))

    @property
    def progress_bar(self) -> StyledProgress:
        """返回内部 ``StyledProgress`` 控件。"""
        return self._progress

    @property
    def cancel_button(self) -> Optional[StyledButton]:
        """返回取消按钮（无取消按钮时为 ``None``）。"""
        return self._cancel_button

    def was_canceled(self) -> bool:
        """返回用户是否取消了该进度弹窗。"""
        return self._canceled

    def minimum(self) -> int:
        """返回进度最小值。"""
        return self._minimum

    def maximum(self) -> int:
        """返回进度最大值。"""
        return self._maximum

    def value(self) -> int:
        """返回当前整数进度值。"""
        return self._value

    def setValue(self, value: int) -> None:  # noqa: N802 - 兼容 Qt 进度弹窗命名
        """更新当前进度值与显示文案。

        Args:
            value: 新的整数进度值（会被钳制到 ``[minimum, maximum]``）。
        """
        if self._maximum <= self._minimum:
            return
        clamped = max(self._minimum, min(self._maximum, int(value)))
        self._value = clamped
        ratio = (clamped - self._minimum) / (self._maximum - self._minimum)
        self._progress.value = ratio
        self._progress.set_label(
            self._label_text, f"{clamped} / {self._maximum}"
        )

    def set_label_text(self, text: str) -> None:
        """更新进度条上方左侧提示文案。

        Args:
            text: 新的提示文案。
        """
        self._label_text = str(text)
        value_text = (
            ""
            if self._maximum <= self._minimum
            else f"{self._value} / {self._maximum}"
        )
        self._progress.set_label(self._label_text, value_text)

    def close_dialog(self, result: int = 0) -> None:
        """关闭弹窗；若尚未完成且 ``result == 0``，触发一次 ``canceled``。

        Args:
            result: 结束码（``0`` 表示取消/关闭，非 ``0`` 表示完成）。
        """
        if result == 0 and not self._completed and not self._canceled:
            self._canceled = True
            self.canceled.emit()
        super().close_dialog(result)

    def finish(self) -> None:
        """任务结束时立即关闭进度弹窗（不触发 ``canceled``、不播放退场动画）。"""
        if self._completed:
            return
        self._completed = True
        try:
            self._animate = False
            if self._is_closing or self.isVisible():
                super().close_dialog(1)
        except RuntimeError:
            pass
        self._quit_exec_loop()

    def _quit_exec_loop(self) -> None:
        """退出 ``exec()`` 创建的局部事件循环（幂等）。"""
        loop = self._exec_loop
        if loop is not None and loop.isRunning():
            loop.quit()

    def exec(self) -> int:
        """以局部事件循环阻塞至用户取消或任务调用 :meth:`finish`。

        Returns:
            int: ``0`` 表示取消，``1`` 表示完成。
        """
        if self._completed:
            return 1
        if self._canceled:
            return 0
        if not self.isVisible() and not self._is_closing:
            self.show_dialog()
        loop = QEventLoop(self)
        self._exec_loop = loop
        self.closing.connect(self._quit_exec_loop)
        self.finished.connect(self._quit_exec_loop)
        self.destroyed.connect(self._quit_exec_loop)
        try:
            loop.exec()
        finally:
            self._exec_loop = None
        return 1 if self._completed else 0


def create_progress_dialog(
    title: str = "处理进度",
    label: str = "正在处理…",
    cancel_text: str = "取消",
    minimum: int = 0,
    maximum: int = 100,
    animate: bool = True,
    parent: Optional[QWidget] = None,
    modal: bool = True,
    show_close: bool = False,
) -> StyledProgressDialog:
    """创建并显示统一的 Styled 进度弹窗。

    Args:
        title: 弹窗标题。
        label: 进度条上方提示文案。
        cancel_text: 取消按钮文案（空串表示不显示取消按钮）。
        minimum: 进度最小值。
        maximum: 进度最大值（``<= minimum`` 时显示不确定态条纹）。
        animate: 是否启用入场/退场动画。
        parent: 宿主控件（owned 顶层窗口，随宿主销毁）。
        modal: True 时以自定义模态遮挡宿主窗口（标题栏 ✕ 仍可关闭宿主）。
        show_close: 是否显示标题栏右上角关闭按钮。

    Returns:
        StyledProgressDialog: 已居中显示的进度弹窗实例。
    """
    dialog = StyledProgressDialog(
        title=title,
        label=label,
        cancel_text=cancel_text,
        minimum=minimum,
        maximum=maximum,
        animate=animate,
        parent=parent,
        modal=modal,
        show_close=show_close,
    )
    _show_dialog(dialog)
    return dialog


# ── Button-layout variants ─────────────────────────────────────────
