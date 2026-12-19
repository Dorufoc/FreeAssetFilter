"""WinUI 3 全局右键菜单与全局 Tooltip 集成单元测试。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from PySide6.QtCore import QEvent, QPoint, Qt
from PySide6.QtGui import QContextMenuEvent, QHelpEvent, QPixmap
from PySide6.QtWidgets import (
    QApplication,
    QLineEdit,
    QPlainTextEdit,
    QSpinBox,
    QTextBrowser,
    QTextEdit,
)

from sopeek.ui.components.styled_context_menu import (
    ITEM_HEIGHT,
    NATIVE_CONTEXT_MENU_PROPERTY,
    SEP_HEIGHT,
    GlobalContextMenuManager,
    StyledContextMenu,
    create_standard_edit_menu,
    get_global_context_menu_manager,
    install_global_context_menu,
    uninstall_global_context_menu,
)
from sopeek.ui.components.styled_tooltip import (
    GlobalTooltipManager,
    install_global_tooltip,
    uninstall_global_tooltip,
)


@pytest.fixture()
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    yield app


@pytest.fixture(autouse=True)
def _cleanup_global_managers():
    yield
    uninstall_global_context_menu()
    uninstall_global_tooltip()


class _CustomTextBrowser(QTextBrowser):
    """模拟 _LinkTextBrowser：覆写 contextMenuEvent 的子类。"""

    def contextMenuEvent(self, event):  # noqa: N802
        event.accept()


def test_styled_context_menu_winui_attributes(qapp):
    menu = StyledContextMenu()
    try:
        flags = menu.windowFlags()
        assert flags & Qt.FramelessWindowHint
        assert flags & Qt.NoDropShadowWindowHint
        assert menu.testAttribute(Qt.WA_TranslucentBackground) is True
        assert menu.toolTipsVisible() is False
        assert menu.shadow_pad() > 0
    finally:
        menu.cleanup()


def test_add_item_callback_swallows_checked_bool(qapp):
    menu = StyledContextMenu()
    received = []
    try:
        action = menu.add_item(
            "排序方式",
            shortcut="Ctrl+L",
            checkable=True,
            checked=False,
            tooltip="切换排序方式",
            callback=lambda value="expected": received.append(value),
        )
        assert action.text() == "排序方式"
        assert action.toolTip() == "切换排序方式"
        assert action.shortcut().toString() == "Ctrl+L"
        assert action.isCheckable() is True
        assert action.icon().isNull() is True

        action.trigger()
        assert received == ["expected"]
    finally:
        menu.cleanup()


def test_add_separator_and_submenu_and_paint(qapp):
    menu = StyledContextMenu()
    sub = StyledContextMenu()
    try:
        menu.add_item("复制", shortcut="Ctrl+C")
        menu.add_separator()
        sub.add_item("子项一", checkable=True, checked=True)
        sub_act = menu.add_submenu("更多", sub)
        menu.add_item("删除", danger=True)

        assert sub_act.menu() is sub
        hint = menu.sizeHint()
        margins = menu.contentsMargins()
        expected_min_h = (
            margins.top() + margins.bottom() + ITEM_HEIGHT * 3 + SEP_HEIGHT
        )
        assert hint.height() >= expected_min_h

        # 浅色与深色主题均能无异常完成自绘
        menu.resize(hint)
        pm = QPixmap(hint)
        pm.fill(Qt.transparent)
        menu.render(pm)
    finally:
        sub.cleanup()
        menu.cleanup()


def test_standard_edit_menu_chinese_and_states(qapp):
    le = QLineEdit("hello")
    le.selectAll()
    menu = create_standard_edit_menu(le)
    assert menu is not None
    try:
        labels = [a.text() for a in menu.actions() if not a.isSeparator()]
        assert labels == ["撤销", "重做", "剪切", "复制", "粘贴", "删除", "全选"]
        assert all(a.icon().isNull() for a in menu.actions())
        by_text = {a.text(): a for a in menu.actions() if not a.isSeparator()}
        assert by_text["复制"].isEnabled() is True
        assert by_text["剪切"].isEnabled() is True
        assert by_text["删除"].isEnabled() is True
        assert by_text["全选"].isEnabled() is True
    finally:
        menu.cleanup()

    # 密码框禁止复制与剪切
    pw = QLineEdit("secret")
    pw.setEchoMode(QLineEdit.Password)
    pw.selectAll()
    pw_menu = create_standard_edit_menu(pw)
    assert pw_menu is not None
    try:
        by_text = {a.text(): a for a in pw_menu.actions() if not a.isSeparator()}
        assert by_text["复制"].isEnabled() is False
        assert by_text["剪切"].isEnabled() is False
    finally:
        pw_menu.cleanup()

    # 只读文本浏览器仅保留 复制 与 全选
    browser = QTextBrowser()
    browser.setPlainText("只读预览内容")
    ro_menu = create_standard_edit_menu(browser)
    assert ro_menu is not None
    try:
        labels = [a.text() for a in ro_menu.actions() if not a.isSeparator()]
        assert labels == ["复制", "全选"]
    finally:
        ro_menu.cleanup()

    # SpinBox 委托给内部 QLineEdit
    spin = QSpinBox()
    spin.setValue(42)
    spin_menu = create_standard_edit_menu(spin)
    assert spin_menu is not None
    try:
        labels = [a.text() for a in spin_menu.actions() if not a.isSeparator()]
        assert "复制" in labels and "全选" in labels
    finally:
        spin_menu.cleanup()


def test_global_context_menu_manager_filtering(qapp):
    mgr = install_global_context_menu(qapp)
    assert isinstance(mgr, GlobalContextMenuManager)
    assert get_global_context_menu_manager() is mgr
    assert install_global_context_menu(qapp) is mgr

    le = QLineEdit("abc")
    ev = QContextMenuEvent(QContextMenuEvent.Mouse, QPoint(5, 5), QPoint(50, 50))
    with patch(
        "sopeek.ui.components.styled_context_menu.show_context_menu",
        return_value=None,
    ) as mock_show:
        assert mgr.eventFilter(le, ev) is True
        mock_show.assert_called_once()

    # Opt-out 属性跳过拦截
    le_opt_out = QLineEdit("abc")
    le_opt_out.setProperty(NATIVE_CONTEXT_MENU_PROPERTY, True)
    assert mgr.eventFilter(le_opt_out, ev) is False

    # CustomContextMenu / NoContextMenu 跳过拦截
    le_custom = QLineEdit("abc")
    le_custom.setContextMenuPolicy(Qt.CustomContextMenu)
    assert mgr.eventFilter(le_custom, ev) is False

    le_none = QLineEdit("abc")
    le_none.setContextMenuPolicy(Qt.NoContextMenu)
    assert mgr.eventFilter(le_none, ev) is False

    # 覆写 contextMenuEvent 的子类跳过拦截（含 viewport）
    custom_browser = _CustomTextBrowser()
    assert mgr.eventFilter(custom_browser.viewport(), ev) is False

    # 普通只读 QTextEdit / QPlainTextEdit 均被拦截
    te = QTextEdit()
    pte = QPlainTextEdit()
    with patch(
        "sopeek.ui.components.styled_context_menu.show_context_menu",
        return_value=None,
    ) as mock_show:
        assert mgr.eventFilter(te.viewport(), ev) is True
        assert mgr.eventFilter(pte.viewport(), ev) is True
        assert mock_show.call_count == 2

    uninstall_global_context_menu()
    assert get_global_context_menu_manager() is None


def test_global_tooltip_extracts_qmenu_action_tooltip(qapp):
    tip_mgr = install_global_tooltip(qapp)
    assert isinstance(tip_mgr, GlobalTooltipManager)

    menu = StyledContextMenu()
    try:
        action = menu.add_item("导出", tooltip="导出当前选区为文件")
        menu.resize(menu.sizeHint())
        rect = menu.actionGeometry(action)
        center = rect.center()
        ev = QHelpEvent(QEvent.ToolTip, center, menu.mapToGlobal(center))
        assert tip_mgr._extract_tooltip_text(menu, ev) == "导出当前选区为文件"

        empty_ev = QHelpEvent(QEvent.ToolTip, QPoint(0, 0), menu.mapToGlobal(QPoint(0, 0)))
        assert tip_mgr._extract_tooltip_text(menu, empty_ev) == ""
    finally:
        menu.cleanup()
