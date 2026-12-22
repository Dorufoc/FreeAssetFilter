"""StyledComboBox（WinUI 3 风格下拉菜单）单元测试。"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QPoint, QSize, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget


@pytest.fixture()
def host(qapp: Any):
    w = QWidget()
    w.resize(400, 300)
    w.show()
    qapp.processEvents()
    try:
        yield w
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def _render_widget(widget: QWidget) -> QImage:
    """将控件离屏渲染为 QImage 以便做像素断言与绘制冒烟测试。"""
    img = QImage(widget.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    widget.render(img)
    return img


def test_selected_item_uses_full_accent_background(host: QWidget, qapp: Any) -> None:
    """选中项整行使用强调色背景（而非仅左侧垂直小药丸指示器）。"""
    from sopeek.ui.components.styled_combobox import _ComboItemWidget
    from sopeek.ui.theme import tm

    prev_theme = tm.effective_theme()
    try:
        for mode in ("dark", "light"):
            tm.set_theme(mode)
            item = _ComboItemWidget("选项 A", selected=True, font_size=13, parent=host)
            item.resize(200, 32)
            img = _render_widget(item)

            # 采样中间偏左与右侧区域（避开文字与右侧勾号）
            accent = tm.accent
            sample_mid = img.pixelColor(100, 4)
            sample_right = img.pixelColor(160, 4)
            for px in (sample_mid, sample_right):
                assert px.alpha() >= 240
                assert abs(px.red() - accent.red()) <= 12
                assert abs(px.green() - accent.green()) <= 12
                assert abs(px.blue() - accent.blue()) <= 12

            item.deleteLater()
            qapp.processEvents()
    finally:
        tm.set_theme(prev_theme)


def test_unselected_item_is_transparent_at_rest(host: QWidget, qapp: Any) -> None:
    """未选中项在静默态下背景透明（不绘制填充底色）。"""
    from sopeek.ui.components.styled_combobox import _ComboItemWidget

    from PySide6.QtGui import QRegion

    item = _ComboItemWidget("普通项", selected=False, font_size=13, parent=host)
    item.resize(200, 32)
    img = QImage(item.size(), QImage.Format.Format_ARGB32_Premultiplied)
    img.fill(Qt.GlobalColor.transparent)
    item.render(img, QPoint(), QRegion(), QWidget.RenderFlag.DrawChildren)
    # 采样远离文字的区域，应保持透明（无填充底）
    assert img.pixelColor(180, 4).alpha() == 0
    item.deleteLater()
    qapp.processEvents()


def test_divider_click_index_alignment(host: QWidget, qapp: Any) -> None:
    """含 ``---`` 分隔符时，点击分隔符之后的条目索引与文本严格对齐。"""
    from sopeek.ui.components.styled_combobox import StyledComboBox

    combo = StyledComboBox(items=["Alpha", "---", "Beta", "Gamma"], parent=host)
    combo.show()
    qapp.processEvents()

    picked: list[tuple[int, str]] = []
    combo.current_index_changed.connect(lambda idx: picked.append((idx, combo.currentText())))

    try:
        combo._open_popup()
        qapp.processEvents()
        popup = combo._popup
        assert popup is not None
        assert 2 in popup._item_widgets
        assert 3 in popup._item_widgets

        # 直接点击真实下标为 3 的 "Gamma"
        gamma_widget = popup._item_widgets[3]
        QTest.mouseClick(gamma_widget, Qt.MouseButton.LeftButton)
        qapp.processEvents()

        assert combo.currentIndex() == 3
        assert combo.currentText() == "Gamma"
        assert picked[-1] == (3, "Gamma")
    finally:
        combo._close()
        combo.deleteLater()


def test_popup_scrolling_and_extended_keyboard_nav(host: QWidget, qapp: Any) -> None:
    """超过最大可见条目时启用滚动容器，支持 Home/End/PageDown/PageUp 导航。"""
    from sopeek.ui.components.styled_combobox import MAX_VISIBLE_ITEMS, StyledComboBox

    items = [f"编码-{i}" for i in range(MAX_VISIBLE_ITEMS + 6)]
    combo = StyledComboBox(items=items, parent=host)
    combo.show()
    combo.setFocus()
    qapp.processEvents()

    try:
        combo._open_popup()
        qapp.processEvents()
        popup = combo._popup
        assert popup is not None
        assert popup._scroll.verticalScrollBar().maximum() > 0

        # End 跳到末项，Home 回到首项
        QTest.keyClick(combo, Qt.Key.Key_End)
        qapp.processEvents()
        assert popup._current_index == len(items) - 1

        QTest.keyClick(combo, Qt.Key.Key_Home)
        qapp.processEvents()
        assert popup._current_index == 0

        # PageDown 向下翻页，Enter 确认选中
        QTest.keyClick(combo, Qt.Key.Key_PageDown)
        qapp.processEvents()
        expected = popup._current_index
        assert expected > 0

        QTest.keyClick(combo, Qt.Key.Key_Return)
        qapp.processEvents()
        assert combo._open is False
        assert combo.currentIndex() == expected
        assert combo.currentText() == items[expected]
    finally:
        combo._close()
        combo.deleteLater()


def test_flat_title_mode_and_content_width(host: QWidget, qapp: Any) -> None:
    """无框标题模式：默认仅显示标题，选择后切为双行并保留紧凑宽度计算。"""
    from sopeek.ui.components.styled_combobox import StyledComboBox

    combo = StyledComboBox(
        items=["自动识别", "UTF-8", "GB18030"],
        size="sm",
        title="格式",
        flat=True,
        parent=host,
    )
    combo.show()
    qapp.processEvents()

    try:
        assert combo.flat is True
        assert combo.showing_title_only() is True
        w_title_only = combo.content_width()

        combo._on_item_selected(2)
        assert combo.showing_title_only() is False
        assert combo.currentText() == "GB18030"
        assert combo.content_width() >= w_title_only

        combo.reset_title_only()
        combo.setCurrentIndex(0)
        assert combo.showing_title_only() is True

        # 渲染冒烟：无框模式静默态与展开态均无异常
        _render_widget(combo)
    finally:
        combo._close()
        combo.deleteLater()


def test_disabled_state_and_filter_cleanup(host: QWidget, qapp: Any) -> None:
    """禁用态不展开弹层；弹层关闭后正确卸载应用级事件过滤器。"""
    from sopeek.ui.components.styled_combobox import StyledComboBox

    combo = StyledComboBox(items=["一", "二"], parent=host)
    combo.show()
    qapp.processEvents()

    try:
        combo._open_popup()
        qapp.processEvents()
        assert combo._open is True
        assert combo._app_filter_installed is True

        combo.setEnabled(False)
        qapp.processEvents()
        assert combo._open is False
        assert combo._app_filter_installed is False

        # 禁用时点击不会再展开
        QTest.mouseClick(combo, Qt.MouseButton.LeftButton)
        qapp.processEvents()
        assert combo._open is False
        _render_widget(combo)
    finally:
        combo._close()
        combo.deleteLater()


def test_popup_flips_above_when_near_screen_bottom(qapp: Any) -> None:
    """触发器靠近屏幕底部时，弹层自动向上翻转弹出。"""
    from sopeek.ui.components.styled_combobox import _ComboPopup

    screen = qapp.primaryScreen()
    assert screen is not None
    avail = screen.availableGeometry()

    popup = _ComboPopup(
        items=[f"项 {i}" for i in range(6)],
        current_index=0,
        size="default",
        min_width=160,
    )
    try:
        near_bottom = QPoint(avail.left() + 80, avail.bottom() - 40)
        pos, opened_above = popup._compute_popup_pos(near_bottom, QSize(160, 34))
        assert opened_above is True
        assert pos.y() + popup._shadow_pad + popup._card_h <= near_bottom.y()
    finally:
        popup.close()
        popup.deleteLater()


def test_theme_and_accent_render_smoke(host: QWidget, qapp: Any) -> None:
    """深浅主题与强调色切换时，触发器与弹层均能正常重绘。"""
    from sopeek.ui.components.styled_combobox import StyledComboBox
    from sopeek.ui.theme import tm

    prev_theme = tm.effective_theme()
    prev_colors = tm.snapshot_colors()
    combo = StyledComboBox(items=["低", "中", "高"], size="default", parent=host)
    combo.resize(180, 34)
    combo.show()
    qapp.processEvents()

    try:
        for mode, accent_hex in (("dark", "#3A9DCB"), ("light", "#E0A800")):
            tm.set_theme(mode)
            tm.set_color("accent.primary", accent_hex)
            qapp.processEvents()
            img_trigger = _render_widget(combo)
            assert not img_trigger.isNull()

            combo._open_popup()
            qapp.processEvents()
            assert combo._popup is not None
            img_popup = _render_widget(combo._popup)
            assert not img_popup.isNull()
            combo._close()
            qapp.processEvents()
    finally:
        combo._close()
        combo.deleteLater()
        tm.replace_colors(prev_colors)
        tm.set_theme(prev_theme)


def test_trigger_top_and_bottom_borders_are_uniform(host: QWidget, qapp: Any) -> None:
    """带框触发器顶边与底边描边均匀对称，不存在额外更厚的底边。"""
    from sopeek.ui.components.styled_combobox import StyledComboBox
    from sopeek.ui.theme import tm

    prev_theme = tm.effective_theme()
    combo = StyledComboBox(items=["30 FPS", "60 FPS"], size="sm", parent=host)
    combo.resize(160, 30)
    combo.show()
    qapp.processEvents()

    try:
        for mode in ("dark", "light"):
            tm.set_theme(mode)
            qapp.processEvents()
            img = _render_widget(combo)
            cx = combo.width() // 2
            top_edge = img.pixelColor(cx, 0)
            bottom_edge = img.pixelColor(cx, combo.height() - 1)
            assert top_edge == bottom_edge

            # 底边内侧第 2 像素应与顶边内侧第 2 像素一致（无 2px 加粗底线）
            top_inner = img.pixelColor(cx, 1)
            bottom_inner = img.pixelColor(cx, combo.height() - 2)
            assert top_inner == bottom_inner
    finally:
        combo.deleteLater()
        tm.set_theme(prev_theme)
