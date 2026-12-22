"""StyledSegmented（WinUI 3 风格分段按钮）单元测试。"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QPoint, Qt
from PySide6.QtGui import QImage
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget


@pytest.fixture()
def host(qapp: Any):
    w = QWidget()
    w.resize(480, 240)
    w.show()
    qapp.processEvents()
    try:
        yield w
    finally:
        w.close()
        w.deleteLater()
        qapp.processEvents()


def _render_widget(widget: QWidget) -> QImage:
    img = QImage(
        widget.width(),
        widget.height(),
        QImage.Format.Format_ARGB32_Premultiplied,
    )
    img.fill(Qt.GlobalColor.transparent)
    widget.render(img)
    return img


def test_segmented_basic_api_and_width_pin(host: QWidget, qapp: Any) -> None:
    """添加分段后自动钳制内容宽度，切换索引发射 current_changed 信号。"""
    from sopeek.ui.components.styled_segmented import StyledSegmented

    seg = StyledSegmented(variant="pill", size="sm", parent=host)
    seg.add_segment("浅色")
    seg.add_segment("深色")
    seg.add_segment("跟随系统")
    seg.show()
    qapp.processEvents()

    events: list[int] = []
    seg.current_changed.connect(events.append)

    try:
        assert seg.segment_count() == 3
        assert seg.current_index == 0
        assert seg.minimumWidth() == seg.maximumWidth()
        assert seg.minimumWidth() == int(seg._header.content_width)
        assert seg.height() == 30

        seg.set_current_index(2, animate=False)
        assert seg.current_index == 2
        assert events == [2]

        # 重复设置当前项不重复发信号
        seg.set_current_index(2, animate=False)
        assert events == [2]

        seg.clear()
        assert seg.segment_count() == 0
        assert seg.current_index == 0
    finally:
        seg.cleanup()
        seg.deleteLater()


def test_segmented_mouse_click_and_disabled_item(host: QWidget, qapp: Any) -> None:
    """点击可用分段可切换；点击单项禁用或整控件禁用时忽略。"""
    from sopeek.ui.components.styled_segmented import StyledSegmented

    seg = StyledSegmented(variant="pill", size="default", parent=host)
    seg.add_segment("性能")
    seg.add_segment("均衡", disabled=True)
    seg.add_segment("省电")
    seg.show()
    qapp.processEvents()

    try:
        rects = seg._header._seg_rects
        # 点击禁用项（index 1）不切换
        r1 = rects[1].center().toPoint()
        QTest.mouseClick(seg._header, Qt.MouseButton.LeftButton, pos=r1)
        qapp.processEvents()
        assert seg.current_index == 0

        # 点击可用项（index 2）成功切换
        r2 = rects[2].center().toPoint()
        QTest.mouseClick(seg._header, Qt.MouseButton.LeftButton, pos=r2)
        qapp.processEvents()
        assert seg.current_index == 2

        # 整控件禁用后点击 index 0 不再切换
        seg.setEnabled(False)
        qapp.processEvents()
        r0 = rects[0].center().toPoint()
        QTest.mouseClick(seg._header, Qt.MouseButton.LeftButton, pos=r0)
        qapp.processEvents()
        assert seg.current_index == 2
    finally:
        seg.cleanup()
        seg.deleteLater()


def test_segmented_keyboard_navigation_skips_disabled(host: QWidget, qapp: Any) -> None:
    """← / → / Home / End 键盘导航跳过禁用分段。"""
    from sopeek.ui.components.styled_segmented import StyledSegmented

    seg = StyledSegmented(variant="pill", size="sm", parent=host)
    seg.add_segment("A")
    seg.add_segment("B", disabled=True)
    seg.add_segment("C")
    seg.add_segment("D")
    seg.show()
    seg.setFocus()
    qapp.processEvents()

    try:
        QTest.keyClick(seg._header, Qt.Key.Key_Right)
        assert seg.current_index == 2  # 跳过禁用的 B

        QTest.keyClick(seg._header, Qt.Key.Key_End)
        assert seg.current_index == 3

        QTest.keyClick(seg._header, Qt.Key.Key_Home)
        assert seg.current_index == 0
    finally:
        seg.cleanup()
        seg.deleteLater()


def test_segmented_pill_accent_and_uniform_border(host: QWidget, qapp: Any) -> None:
    """pill 激活滑块使用强调色填充，且容器顶边与底边描边均匀对称。"""
    from sopeek.ui.components.styled_segmented import StyledSegmented
    from sopeek.ui.theme import tm

    prev_theme = tm.effective_theme()
    seg = StyledSegmented(variant="pill", size="sm", parent=host)
    seg.add_segment("模式一")
    seg.add_segment("模式二")
    seg.show()
    qapp.processEvents()

    try:
        for mode in ("dark", "light"):
            tm.set_theme(mode)
            qapp.processEvents()
            img = _render_widget(seg._header)

            # 1) 验证容器顶边与底边在未激活分段中点处像素完全一致（四边均匀 1px 描边）
            r1 = seg._header._seg_rects[1]
            cx_unselected = int(r1.center().x())
            assert img.pixelColor(cx_unselected, 0) == img.pixelColor(
                cx_unselected, seg._header.height() - 1
            )

            # 2) 验证激活滑块上沿内部像素接近 tm.accent
            r0 = seg._header._seg_rects[0]
            accent = tm.accent
            px = img.pixelColor(int(r0.center().x()), 5)
            assert px.alpha() >= 230
            assert abs(px.red() - accent.red()) <= 16
            assert abs(px.green() - accent.green()) <= 16
            assert abs(px.blue() - accent.blue()) <= 16
    finally:
        seg.cleanup()
        seg.deleteLater()
        tm.set_theme(prev_theme)


def test_segmented_variants_sizes_and_theme_render_smoke(host: QWidget, qapp: Any) -> None:
    """pill / underline 变体、三档尺寸及深浅主题与自定义强调色渲染均正常。"""
    from sopeek.ui.components.styled_segmented import StyledSegmented
    from sopeek.ui.theme import tm

    prev_theme = tm.effective_theme()
    prev_colors = tm.snapshot_colors()
    seg = StyledSegmented(variant="pill", size="sm", parent=host)
    seg.add_segment("RGB")
    seg.add_segment("HSV")
    seg.show()
    qapp.processEvents()

    try:
        expected_heights = {"sm": 30, "default": 34, "lg": 40}
        for variant in ("pill", "underline"):
            seg.variant = variant
            for size_key, expected_h in expected_heights.items():
                seg.size = size_key
                qapp.processEvents()
                assert seg.height() == expected_h

        for mode, accent_hex in (("dark", "#3A9DCB"), ("light", "#E0A800")):
            tm.set_theme(mode)
            tm.set_color("accent.primary", accent_hex)
            qapp.processEvents()
            seg.set_current_index(1, animate=False)
            img = _render_widget(seg)
            assert not img.isNull()
            seg.set_current_index(0, animate=False)
    finally:
        seg.cleanup()
        seg.deleteLater()
        tm.replace_colors(prev_colors)
        tm.set_theme(prev_theme)
