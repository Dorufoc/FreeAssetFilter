"""Styled LineEdit component - matches web input exactly."""

from PySide6.QtWidgets import QLineEdit, QWidget, QHBoxLayout
from PySide6.QtCore import Qt
from PySide6.QtGui import QFont
from theme import tm
from sopeek.ui.theme.app_stylesheet import register_widget_qss, unregister_widget_qss

#: 项目 UI 统一字体族（与 StyledButton / StyledTextarea 等组件保持一致）。
FONT_FAMILY = "Microsoft YaHei UI"


def styled_font(size: int) -> QFont:
    """按 styled 组件的像素口径创建字体。

    ``SIZE_CONFIG`` 里的 ``font_size`` 是 QSS ``font-size`` 的像素值，
    自绘控件若用 ``QFont(family, size)``（点值）会随屏幕 DPI 放大，
    与 QSS 像素字号不一致，因此统一改用 :meth:`QFont.setPixelSize`。

    Args:
        size: 像素字号（取 ``SIZE_CONFIG[...]["font_size"]``）。

    Returns:
        使用统一字体族、像素字号的 QFont。
    """
    font = QFont(FONT_FAMILY)
    font.setPixelSize(int(size))
    return font


class StyledLineEdit(QLineEdit):
    """A styled line edit matching the web component exactly.
    
    Sizes: sm, default, lg
    States: default, error, disabled
    """

    SIZE_CONFIG = {
        "sm": {"padding_h": 10, "padding_v": 6, "font_size": 12, "radius": 6, "height": 30},
        "default": {"padding_h": 12, "padding_v": 8, "font_size": 13, "radius": 6, "height": 36},
        "lg": {"padding_h": 16, "padding_v": 12, "font_size": 15, "radius": 6, "height": 44},
    }

    def __init__(
        self,
        text: str = "",
        size: str = "default",
        error: bool = False,
        parent=None,
    ):
        super().__init__(text, parent)
        self._size = size if size in self.SIZE_CONFIG else "default"
        self._error = error
        self._focused = False
        self._hovered = False

        self.setAttribute(Qt.WA_Hover, True)
        self._apply_size()
        self._apply_stylesheet()
        # 主题切换时刷新配色（强调色单独变化只发 colors_updated，同样需刷新）
        tm.theme_changed.connect(self._on_theme_changed)
        tm.colors_updated.connect(self._on_theme_changed)

    def _apply_size(self):
        config = self.SIZE_CONFIG[self._size]
        # Set unique objectName to scope styles to this widget only (prevent inheritance)
        self.setObjectName(f"StyledLineEdit_{id(self)}")
        unregister_widget_qss(self)  # Clear any existing
        font = QFont(FONT_FAMILY, config["font_size"])
        self.setFont(font)
        # Set fixed height to match Web CSS exactly
        self.setFixedHeight(config["height"])
        # Use setTextMargins for proper text positioning (matches CSS padding)
        self.setTextMargins(
            config["padding_h"],
            config["padding_v"],
            config["padding_h"],
            config["padding_v"],
        )

    def _apply_stylesheet(self):
        config = self.SIZE_CONFIG[self._size]
        obj_name = self.objectName()
        # 输入框填充：浅色用通透纯白底（与淡灰底板 + 半透明面板保持通透感），
        # 深色沿用历史口径（surface 30%）。
        if tm.is_dark_theme():
            surf = tm.surface
            bg_fill = f"rgba({surf.red()},{surf.green()},{surf.blue()},0.3)"
        else:
            bg_fill = tm.qss_color(tm.alpha_of(tm.white, 55))

        if self._error:
            border_color = tm.danger.name()
            focus_border = tm.danger.name()
        else:
            border_color = tm.qss_color(tm.control_border)
            focus_border = tm.accent.name()

        # Disabled state colors (with alpha via rgba)
        disabled_color = tm.qss_color(tm.text_disabled)
        disabled_border = tm.qss_color(tm.alpha_of(tm.text, 8) if not tm.is_dark_theme() else tm.alpha_of(tm.mid, 20))

        register_widget_qss(self,(f"""
            #{obj_name} {{
                background-color: {bg_fill};
                color: {tm.text.name()};
                border: 1px solid {border_color};
                border-radius: {config["radius"]}px;
                font-size: {config["font_size"]}px;
                selection-background-color: {tm.accent.name()};
                selection-color: {tm.text.name()};
            }}
            #{obj_name}:hover {{
                background-color: {bg_fill};
                border-color: {tm.qss_color(tm.control_border_strong)};
            }}
            #{obj_name}:focus {{
                border-color: {focus_border};
                background-color: {bg_fill};
            }}
            #{obj_name}:disabled {{
                background-color: {bg_fill};
                color: {disabled_color};
                border-color: {disabled_border};
            }}
        """))

    def _on_theme_changed(self, theme: str) -> None:
        """主题切换时重新应用样式"""
        self._apply_stylesheet()

    @property
    def size_variant(self) -> str:
        return self._size

    @size_variant.setter
    def size_variant(self, value: str):
        if value not in self.SIZE_CONFIG:
            return
        self._size = value
        self._apply_size()
        self._apply_stylesheet()

    @property
    def error(self) -> bool:
        return self._error

    @error.setter
    def error(self, value: bool):
        self._error = value
        self._apply_stylesheet()

    def focusInEvent(self, event):
        self._focused = True
        self._apply_stylesheet()
        super().focusInEvent(event)

    def focusOutEvent(self, event):
        self._focused = False
        self._apply_stylesheet()
        super().focusOutEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._apply_stylesheet()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._apply_stylesheet()
        super().leaveEvent(event)


class InputWrapper(QWidget):
    """A wrapper that adds an icon to the left of a StyledLineEdit."""

    def __init__(
        self,
        placeholder: str = "",
        icon_svg_path: str = "",
        size: str = "default",
        parent=None,
    ):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        self._input = StyledLineEdit(size=size)
        self._input.setPlaceholderText(placeholder)
        layout.addWidget(self._input)

        self.setLayout(layout)

    @property
    def line_edit(self) -> StyledLineEdit:
        return self._input
