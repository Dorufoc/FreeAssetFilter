"""WinUI 3 风格颜色选择器（StyledColorPicker / _ColorPanel）及设置页集成单元测试。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, Qt
from PySide6.QtGui import QKeyEvent, QMouseEvent, QPixmap, QWheelEvent
from PySide6.QtWidgets import QApplication

from sopeek.ui.components.styled_color_picker import (
    PRESET_COLORS,
    PRESET_SWATCHES,
    StyledColorPicker,
    _ColorPanel,
)
from sopeek.ui.components.styled_divider import StyledDivider
from sopeek.ui.components.styled_icon_button import StyledIconButton
from sopeek.ui.components.styled_lineedit import StyledLineEdit
from sopeek.ui.components.styled_segmented import StyledSegmented
from sopeek.ui.layout.settings_layout import (
    AppearanceSettingsPage,
    CustomAccentButton,
)
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache
from theme import tm


def _left_click(widget, pos: QPointF) -> None:
    press = QMouseEvent(
        QEvent.Type.MouseButtonPress,
        pos,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )
    release = QMouseEvent(
        QEvent.Type.MouseButtonRelease,
        pos,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.NoButton,
        Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(widget, press)
    QApplication.sendEvent(widget, release)


def test_color_panel_winui_attributes_and_styled_reuse(qapp) -> None:
    """验证 WinUI 3 窗口属性与现有 Styled 系列组件的充分复用。"""
    panel = _ColorPanel(alpha_enabled=False)
    try:
        flags = panel.windowFlags()
        assert flags & Qt.WindowType.Tool
        assert flags & Qt.WindowType.FramelessWindowHint
        assert flags & Qt.WindowType.NoDropShadowWindowHint
        # 允许点击输入框聚焦输入，不得禁用焦点接收
        assert not (flags & Qt.WindowType.WindowDoesNotAcceptFocus)
        assert panel.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground) is True
        assert panel.testAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating) is True
        assert panel.shadow_pad() > 0

        # 确认内部积极复用了项目既有的 Styled 组件
        assert isinstance(panel._hex_input, StyledLineEdit)
        assert isinstance(panel._sb_r, StyledLineEdit)
        assert isinstance(panel._sb_g, StyledLineEdit)
        assert isinstance(panel._sb_b, StyledLineEdit)
        assert isinstance(panel._mode_segmented, StyledSegmented)
        assert isinstance(panel._copy_btn, StyledIconButton)
        assert isinstance(panel._divider, StyledDivider)
        assert len(panel._swatches) == len(PRESET_SWATCHES) == len(PRESET_COLORS)
    finally:
        panel.hide()
        panel.deleteLater()


def test_color_panel_alpha_toggle_and_hex_precision(qapp) -> None:
    """验证透明度通道开关、精确色值往返与无彩色色相保留。"""
    panel = _ColorPanel(alpha_enabled=False)
    try:
        assert panel.alpha_enabled is False
        assert panel._alpha_slider.isHidden() is True
        assert panel._spin_a.isHidden() is True

        # 禁用 alpha 时应忽略 8 位 hex 的透明度并保持精确 #007AFF
        panel.set_color("#007AFF80")
        assert panel.current_hex() == "#007AFF"
        assert panel._sb_r.value() == 0
        assert panel._sb_g.value() == 122
        assert panel._sb_b.value() == 255

        # 切到纯黑时保留原有色相，不突然跳回 0°
        prev_hue = panel._hue
        assert prev_hue > 180.0
        panel.set_color("#000000")
        assert panel.current_hex() == "#000000"
        assert abs(panel._hue - prev_hue) < 1.0

        # 开启 alpha 后可输出 #RRGGBBAA
        panel.set_alpha_enabled(True)
        assert panel._alpha_slider.isHidden() is False
        assert panel._spin_a.isHidden() is False
        panel.set_color("#11223380")
        assert panel.current_hex() == "#11223380"
        assert panel._sb_a.value() == 0x80
    finally:
        panel.hide()
        panel.deleteLater()


def test_color_panel_rgb_hsv_mode_hex_swatch_and_revert(qapp) -> None:
    """验证 RGB/HSV 切换、Hex 校验、推荐色板、原色还原与一键复制。"""
    panel = _ColorPanel(alpha_enabled=False)
    emitted: list[str] = []
    panel.color_selected.connect(emitted.append)
    try:
        panel.set_color("#007AFF")
        panel.set_initial_color("#007AFF")

        # 切换至 HSV 模式
        panel._mode_segmented.set_current_index(1, animate=False)
        assert panel._lbl_r.text() == "H"
        assert panel._lbl_g.text() == "S"
        assert panel._lbl_b.text() == "V"
        assert 209 <= panel._sb_r.value() <= 213
        assert panel._sb_g.value() == 100
        assert panel._sb_b.value() == 100

        # 在 HSV 模式下调整 H → 0（正红）
        panel._sb_r.setValue(0)
        assert panel.current_hex() == "#FF0000"
        assert emitted[-1] == "#FF0000"

        # 切回 RGB 模式
        panel._mode_segmented.set_current_index(0, animate=False)
        assert panel._lbl_r.text() == "R"
        assert panel._sb_r.value() == 255
        assert panel._sb_g.value() == 0
        assert panel._sb_b.value() == 0

        # 点击推荐色板（翡翠绿 #07C160）
        green_swatch = next(sw for sw in panel._swatches if sw.hex_color == "#07C160")
        _left_click(green_swatch, QPointF(green_swatch.width() / 2, green_swatch.height() / 2))
        assert panel.current_hex() == "#07C160"
        assert green_swatch.active is True

        # Hex 输入合法与非法回滚
        panel._hex_input.setText("ZZZ999")
        panel._on_hex_text_edited("ZZZ999")
        assert panel._hex_input.error is True
        panel._on_hex_edited()
        assert panel._hex_input.error is False
        assert panel._hex_input.text() == "#07C160"

        panel._hex_input.setText("#744DA9")
        panel._on_hex_edited()
        assert panel.current_hex() == "#744DA9"

        # 点击预览条下半部一键还原原始色 #007AFF
        bar = panel._preview_bar
        _left_click(bar, QPointF(bar.width() / 2, bar.height() * 0.85))
        assert panel.current_hex() == "#007AFF"

        # 点击复制按钮写入剪贴板并切换对勾图标
        panel._copy_btn.click()
        assert QApplication.clipboard().text() == "#007AFF"
        assert panel._copy_btn.icon_name() == "checkmark"
    finally:
        panel.hide()
        panel.deleteLater()


def test_color_panel_spectrum_slider_and_paint_dark_light(qapp) -> None:
    """验证 2D 色板/滑动条交互、滚轮微调以及深浅双主题无异常渲染。"""
    panel = _ColorPanel(alpha_enabled=True)
    orig_theme = tm.effective_theme()
    try:
        # 2D 色板四角可精准命中纯白/纯黑
        sv = panel._sat_val
        _left_click(sv, QPointF(1.0, 1.0))
        assert panel.current_hex() == "#FFFFFF"

        _left_click(sv, QPointF(1.0, float(sv.height() - 1)))
        assert panel.current_hex() == "#000000"

        # 色相滑块滚轮微调
        panel.set_color("#FF0000")
        wheel = QWheelEvent(
            QPointF(50.0, 10.0),
            QPointF(50.0, 10.0),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        QApplication.sendEvent(panel._hue_slider, wheel)
        assert round(panel._hue) == 3

        # 深浅双主题离屏渲染验证
        for mode in ("dark", "light"):
            tm.set_theme(mode)
            panel.refresh_theme()
            panel.adjustSize()
            pm = QPixmap(panel.size())
            pm.fill(Qt.GlobalColor.transparent)
            panel.render(pm)
            assert not pm.isNull()
            card = panel.card_rect()
            assert card.width() > 0 and card.height() > 0
    finally:
        tm.set_theme(orig_theme)
        panel.hide()
        panel.deleteLater()


def test_color_panel_animation_reopen_clamping_and_escape(qapp) -> None:
    """验证弹层边界钳制、关闭可逆 reopen、阴影边距点击与 Esc 关闭。"""
    panel = _ColorPanel(alpha_enabled=False)
    closed_hits: list[int] = []
    panel.closed.connect(lambda: closed_hits.append(1))
    try:
        # 传入超大越界坐标，验证可见卡片被钳制到屏幕可用区域内
        with patch(
            "sopeek.ui.components.styled_color_picker.is_animation_enabled",
            return_value=True,
        ):
            panel.show_animated(
                QPoint(99999, 99999),
                placement="right",
                anchor_rect=QRect(99900, 99900, 40, 40),
            )
            assert panel.isVisible() is True
            assert panel.is_closing is False

            screen = QApplication.primaryScreen()
            if screen is not None:
                sg = screen.availableGeometry()
                card_g = panel.card_global_rect()
                assert card_g.right() <= sg.right() + 2
                assert card_g.bottom() <= sg.bottom() + 2

            # 启动关闭动画后立刻 reopen，应取消关闭并保持可见
            panel.close_animated()
            assert panel.is_closing is True
            panel.reopen()
            assert panel.is_closing is False
            assert panel.isVisible() is True

            # Esc 触发关闭
            esc = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Escape,
                Qt.KeyboardModifier.NoModifier,
            )
            QApplication.sendEvent(panel, esc)
            assert panel.is_closing is True

        # 禁用动画时立即关闭并只发射一次 closed
        panel.reopen()
        with patch(
            "sopeek.ui.components.styled_color_picker.is_animation_enabled",
            return_value=False,
        ):
            panel.close_animated()
            assert panel.isVisible() is False
            assert len(closed_hits) == 1
    finally:
        panel.hide()
        panel.deleteLater()


def test_styled_color_picker_standalone_api(qapp) -> None:
    """验证 StyledColorPicker 独立控件的读写、禁用与 Hex 输入联动。"""
    picker = StyledColorPicker(color="#0078D4", alpha_enabled=False)
    changes: list[str] = []
    picker.color_changed.connect(changes.append)
    try:
        assert isinstance(picker._hex_input, StyledLineEdit)
        assert picker.color == "#0078D4"

        picker.color = "#E3008C"
        assert picker.color == "#E3008C"
        assert picker._hex_input.text() == "#E3008C"
        assert changes[-1] == "#E3008C"

        # 非法文本输入自动还原
        picker._hex_input.setText("not-a-color")
        picker._on_hex_edited()
        assert picker._hex_input.text() == "#E3008C"

        # 禁用状态阻止弹层展开
        picker.enabled = False
        picker._toggle_panel()
        assert picker._panel.isVisible() is False
    finally:
        picker.close()
        picker.deleteLater()


def test_settings_custom_accent_integration_and_staging_isolation(qapp) -> None:
    """验证设置页自定义主题色按钮与 WinUI 3 颜色面板的暂存隔离集成。"""
    staging = SettingsStagingCache()
    staging.begin(
        {
            "appearance": {
                "theme_mode": "dark",
                "theme": "dark",
                "accent_color": "#007AFF",
                "background": {"mode": "mica", "image": "", "ambient": True},
            },
            "performance": {"profile": "balanced", "hardware_acceleration": False},
        }
    )
    page = AppearanceSettingsPage(staging_cache=staging)
    orig_accent = tm.accent.name().upper()
    try:
        assert isinstance(page._custom_btn, CustomAccentButton)
        assert page._custom_btn.selected is False

        with patch(
            "sopeek.ui.components.styled_color_picker.is_animation_enabled",
            return_value=False,
        ):
            page._on_custom_color_clicked()
            assert page._custom_panel is not None
            assert page._custom_panel.alpha_enabled is False
            assert page._custom_panel.isVisible() is True

            # 在面板中选色仅写入暂存缓存，不直接改动 tm.accent
            page._custom_panel._on_swatch_clicked("#744DA9")
            assert staging.get("appearance.accent_color") == "#744DA9"
            assert page._custom_btn.selected is True
            assert page._custom_btn.custom_color == "#744DA9"
            assert tm.accent.name().upper() == orig_accent

            # 离屏绘制 CustomAccentButton 与刷新主题
            pm = QPixmap(page._custom_btn.size())
            pm.fill(Qt.GlobalColor.transparent)
            page._custom_btn.render(pm)
            page.refresh_theme()

            # 再次点击关闭面板
            page._on_custom_color_clicked()
            assert page._custom_panel.isVisible() is False
    finally:
        page.close()
        page.deleteLater()
