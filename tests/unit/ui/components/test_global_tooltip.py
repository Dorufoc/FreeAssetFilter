# -*- coding: utf-8 -*-
"""WinUI 3 全局 Hover Tooltip 组件与拦截器单元测试。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QHelpEvent, QImage, QMouseEvent, QPainter, QWheelEvent
from PySide6.QtWidgets import QApplication, QPushButton, QWidget

from sopeek.ui.components import (
    GlobalTooltipManager,
    NATIVE_TOOLTIP_PROPERTY,
    StyledTooltip,
    WinUITooltipPopup,
    get_global_tooltip_manager,
    install_global_tooltip,
    uninstall_global_tooltip,
)
from sopeek.ui.components.styled_tooltip import (
    WINUI_MAX_WIDTH,
    WINUI_PADDING_H,
    _normalize_tooltip_text,
)
from theme import tm


@pytest.fixture
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture
def tooltip_mgr(qapp):
    uninstall_global_tooltip()
    mgr = install_global_tooltip(qapp)
    assert mgr is not None
    yield mgr
    uninstall_global_tooltip()


def _make_help_event(widget: QWidget, local_pos: QPoint | None = None) -> QHelpEvent:
    lp = local_pos if local_pos is not None else QPoint(widget.width() // 2, widget.height() // 2)
    gp = widget.mapToGlobal(lp)
    return QHelpEvent(QEvent.ToolTip, lp, gp)


def test_install_uninstall_idempotent(qapp):
    uninstall_global_tooltip()
    assert get_global_tooltip_manager() is None

    m1 = install_global_tooltip(qapp)
    m2 = install_global_tooltip(qapp)
    assert m1 is m2
    assert isinstance(m1, GlobalTooltipManager)
    assert get_global_tooltip_manager() is m1

    uninstall_global_tooltip()
    assert get_global_tooltip_manager() is None


def test_intercepts_tooltip_event_and_shows_popup(qapp, tooltip_mgr):
    host = QWidget()
    host.resize(300, 200)
    btn = QPushButton("OK", host)
    btn.setGeometry(40, 40, 60, 28)
    btn.setToolTip("测试提示文案")
    host.show()
    qapp.processEvents()

    ev = _make_help_event(btn)
    handled = tooltip_mgr.eventFilter(btn, ev)
    assert handled is True
    assert ev.isAccepted()
    assert tooltip_mgr._show_timer.isActive()

    # 直接触发定时器回调，验证浮层显示且内容正确
    tooltip_mgr._on_show_timeout()
    assert tooltip_mgr.popup.isVisible()
    assert tooltip_mgr.popup.text() == "测试提示文案"
    # 不破坏原有 toolTip() 属性语义
    assert btn.toolTip() == "测试提示文案"

    host.close()


def test_empty_tooltip_and_native_opt_out(qapp, tooltip_mgr):
    host = QWidget()
    btn_empty = QPushButton("", host)
    btn_native = QPushButton("Native", host)
    btn_native.setToolTip("原生提示")
    btn_native.setProperty(NATIVE_TOOLTIP_PROPERTY, True)
    host.show()
    qapp.processEvents()

    # 空文本拦截但不启动定时器
    ev_empty = _make_help_event(btn_empty)
    assert tooltip_mgr.eventFilter(btn_empty, ev_empty) is True
    assert not tooltip_mgr._show_timer.isActive()

    # 显式逃生舱不拦截
    ev_native = _make_help_event(btn_native)
    assert tooltip_mgr.eventFilter(btn_native, ev_native) is False

    host.close()


def test_hide_on_leave_press_and_deactivate(qapp, tooltip_mgr):
    host = QWidget()
    btn = QPushButton("Action", host)
    btn.setGeometry(20, 20, 60, 28)
    btn.setToolTip("点击执行")
    host.show()
    qapp.processEvents()

    tooltip_mgr.eventFilter(btn, _make_help_event(btn))
    tooltip_mgr._on_show_timeout()
    assert tooltip_mgr.popup.isVisible()

    # 模拟离开
    tooltip_mgr.eventFilter(btn, QEvent(QEvent.Leave))
    assert tooltip_mgr.popup._hiding is True
    assert not tooltip_mgr._show_timer.isActive()

    # 重新显示后模拟窗口失活立即隐藏
    tooltip_mgr.eventFilter(btn, _make_help_event(btn))
    tooltip_mgr._on_show_timeout()
    assert tooltip_mgr.popup.isVisible()
    tooltip_mgr.eventFilter(host, QEvent(QEvent.WindowDeactivate))
    assert not tooltip_mgr.popup.isVisible()

    # 模拟鼠标按下取消挂起定时器
    tooltip_mgr.eventFilter(btn, _make_help_event(btn))
    assert tooltip_mgr._show_timer.isActive()
    press_ev = QMouseEvent(
        QEvent.MouseButtonPress,
        QPoint(5, 5),
        btn.mapToGlobal(QPoint(5, 5)),
        Qt.LeftButton,
        Qt.LeftButton,
        Qt.NoModifier,
    )
    tooltip_mgr.eventFilter(btn, press_ev)
    assert not tooltip_mgr._show_timer.isActive()

    # 模拟滚轮取消挂起定时器
    tooltip_mgr.eventFilter(btn, _make_help_event(btn))
    assert tooltip_mgr._show_timer.isActive()
    wheel_ev = QWheelEvent(
        QPoint(5, 5),
        btn.mapToGlobal(QPoint(5, 5)),
        QPoint(0, 0),
        QPoint(0, -120),
        Qt.NoButton,
        Qt.NoModifier,
        Qt.NoScrollPhase,
        False,
    )
    tooltip_mgr.eventFilter(btn, wheel_ev)
    assert not tooltip_mgr._show_timer.isActive()

    host.close()


def test_tooltip_change_updates_visible_popup(qapp, tooltip_mgr):
    host = QWidget()
    btn = QPushButton("Play", host)
    btn.setGeometry(20, 20, 40, 28)
    btn.setToolTip("播放")
    host.show()
    qapp.processEvents()

    tooltip_mgr.eventFilter(btn, _make_help_event(btn))
    tooltip_mgr._on_show_timeout()
    assert tooltip_mgr.popup.text() == "播放"

    btn.setToolTip("暂停")
    tooltip_mgr.eventFilter(btn, QEvent(QEvent.ToolTipChange))
    assert tooltip_mgr.popup.text() == "暂停"

    host.close()


def test_html_normalization_and_multiline_wrap(qapp):
    assert _normalize_tooltip_text("<b>加粗</b> 提示") == "加粗 提示"
    # 非 HTML 的尖括号应保留
    assert _normalize_tooltip_text("<未命名>") == "<未命名>"

    popup = WinUITooltipPopup()
    long_text = "这是一段非常非常长的测试提示文本，" * 15
    popup.set_content(long_text)
    cw, ch = popup.content_size()
    assert cw <= WINUI_MAX_WIDTH + WINUI_PADDING_H * 2 + 2
    assert ch > 32
    popup.cleanup()
    popup.deleteLater()


def test_smart_positioning_small_vs_large_widget(qapp):
    host = QWidget()
    host.setGeometry(200, 200, 800, 600)
    small_btn = QPushButton("S", host)
    small_btn.setGeometry(100, 100, 32, 28)
    large_box = QWidget(host)
    large_box.setGeometry(200, 200, 400, 300)
    host.show()
    qapp.processEvents()

    popup = WinUITooltipPopup()
    popup.set_content("定位测试", small_btn)
    pad = popup.shadow_pad()

    # 小控件：优先锚定在正下方居中
    small_cursor = small_btn.mapToGlobal(QPoint(16, 14))
    small_pos, _ = popup.calc_popup_pos(small_btn, small_cursor)
    small_global = small_btn.mapToGlobal(QPoint(0, 0))
    assert small_pos.y() + pad >= small_global.y() + small_btn.height()

    # 大控件：跟随鼠标附近
    large_cursor = large_box.mapToGlobal(QPoint(150, 120))
    large_pos, _ = popup.calc_popup_pos(large_box, large_cursor)
    assert abs((large_pos.x() + pad) - large_cursor.x()) <= 100
    assert abs((large_pos.y() + pad) - large_cursor.y()) <= 100

    popup.cleanup()
    popup.deleteLater()
    host.close()


def test_paint_under_dark_and_light_theme(qapp):
    popup = WinUITooltipPopup()
    popup.set_content("主题配色绘制测试")
    orig_dark = tm._dark_mode
    try:
        for mode in (True, False):
            tm._dark_mode = mode
            tm.theme_changed.emit("dark" if mode else "light")
            img = QImage(popup.size(), QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            painter = QPainter(img)
            popup.render(painter, QPoint(0, 0))
            painter.end()
    finally:
        tm._dark_mode = orig_dark
        tm.theme_changed.emit("dark" if orig_dark else "light")
        popup.cleanup()
        popup.deleteLater()


def test_legacy_styled_tooltip_still_works(qapp):
    host = QWidget()
    btn = QPushButton("Legacy", host)
    tip = StyledTooltip(btn, "旧版兼容", placement="top")
    assert tip._text == "旧版兼容"
    tip.deleteLater()
    host.close()


def test_file_info_card_unified_tooltip(qapp):
    from sopeek.ui.components.file_card_core import format_card_tooltip
    from sopeek.ui.components.file_list_model import FileListModel
    from sopeek.ui.components.styled_info_card import StyledInfoCard

    # 统一格式化函数：过滤空值、去重、换行拼接
    assert format_card_tooltip("  长文件名.txt  ", "", "长文件名.txt", "1.2 MB", "描述") == (
        "长文件名.txt\n1.2 MB\n描述"
    )

    # StyledInfoCard 自动同步所有非空文本字段
    card = StyledInfoCard(
        title="这是一个非常非常长的文件名示例_20261219.docx",
        subtitle="2.4 MB · 2026-12-19",
        desc="文档备注",
    )
    assert card.toolTip() == (
        "这是一个非常非常长的文件名示例_20261219.docx\n2.4 MB · 2026-12-19\n文档备注"
    )
    card.set_title("新文件名.pdf")
    assert card.toolTip() == "新文件名.pdf\n2.4 MB · 2026-12-19\n文档备注"
    card.set_subtitle("512 KB")
    assert card.toolTip() == "新文件名.pdf\n512 KB\n文档备注"
    card.set_desc("")
    assert card.toolTip() == "新文件名.pdf\n512 KB"
    card.deleteLater()

    # FileListModel 提供 Qt.ToolTipRole 供全局 WinUI 3 Tooltip 消费
    model = FileListModel()
    model.set_files([
        {
            "name": "超长视频文件名_final_v2.mp4",
            "path": "C:/Videos/超长视频文件名_final_v2.mp4",
            "is_dir": False,
            "size": 2048,
            "modified": "2026-12-19 20:00",
        },
        {
            "name": "示例文件夹",
            "path": "C:/Videos/示例文件夹",
            "is_dir": True,
            "size": 0,
            "modified": "2026-12-18 10:00",
        },
    ])
    file_tip = model.data(model.index(0, 0), Qt.ItemDataRole.ToolTipRole)
    assert file_tip == "超长视频文件名_final_v2.mp4\n2.0 KB\n2026-12-19 20:00"
    dir_tip = model.data(model.index(1, 0), Qt.ItemDataRole.ToolTipRole)
    assert dir_tip == "示例文件夹\n2026-12-18 10:00"
