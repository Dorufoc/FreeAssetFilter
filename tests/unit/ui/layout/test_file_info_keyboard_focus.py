# -*- coding: utf-8 -*-
"""文件信息面板逐行键盘焦点测试。

文件信息看板除可复制的属性行外，还包含自绘的折叠胶囊和真实的
「计算哈希值」按钮。Tab 必须在这些条目之间按从上到下的顺序接力，
哈希按钮获得焦点时由真实按钮绘制描边，其余条目由画布绘制焦点框。
"""

from __future__ import annotations

from typing import Any, Iterator

import pytest
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import sopeek.ui.layout.preview.file_info_panel as fip_mod
from sopeek.ui.layout.preview.file_info_panel import FileInfoPanel

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


@pytest.fixture
def panel(qapp: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[FileInfoPanel]:
    """带真实文本文件、关闭折叠动画且不启动后台线程的信息面板。"""
    monkeypatch.setattr(fip_mod, "is_animation_enabled", lambda *_a, **_k: False)
    path = tmp_path / "sample.txt"
    path.write_text("hello", encoding="utf-8")
    widget = FileInfoPanel()
    widget._start_details_thread = lambda: None  # type: ignore[method-assign]
    widget._start_hash_thread = lambda: None  # type: ignore[method-assign]
    widget.show()
    widget.set_file({"path": str(path), "name": "sample.txt", "suffix": "txt"})
    widget.resize(600, 500)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.stop()
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def _move_to(panel: FileInfoPanel, kind: str, limit: int = 60) -> None:
    """用画布行移动 API 走到指定类型条目，防止测试卡死。"""
    canvas = panel._canvas
    for _ in range(limit):
        if canvas.focus_item() is not None and canvas.focus_item().kind == kind:
            return
        assert canvas.move_focus(1, ensure_focus=True)
    raise AssertionError(f"未能移动到 {kind} 条目")


def test_focusable_items_include_fold_and_visible_hash_button(
    panel: FileInfoPanel, qapp: Any
) -> None:
    """折叠胶囊可聚焦；哈希按钮仅在展开且可见后进入序列。"""
    canvas = panel._canvas
    canvas.reset_to_first_item()

    collapsed_kinds = [item.kind for item in canvas.focusable_items()]
    assert "fold_header" in collapsed_kinds
    assert "hash_button" not in collapsed_kinds
    assert all(
        item.is_field or item.kind == "fold_header"
        for item in canvas.focusable_items()
    )

    panel._toggle_fold()
    qapp.processEvents()
    expanded_kinds = [item.kind for item in canvas.focusable_items()]
    assert "fold_header" in expanded_kinds
    assert expanded_kinds[-1] == "hash_button"


def test_move_focus_walks_rows_and_transfers_hash_button_focus(
    panel: FileInfoPanel, qapp: Any
) -> None:
    """画布行移动可进入哈希按钮，返回画布后焦点索引不跳回首项。"""
    canvas = panel._canvas
    assert panel.focus_canvas()
    qapp.processEvents()
    assert QApplication.focusWidget() is canvas

    _move_to(panel, "fold_header")
    fold_item = canvas.focus_item()
    assert QApplication.focusWidget() is canvas

    assert canvas.activate_item_action() is True
    qapp.processEvents()
    assert panel._expanded is True
    assert canvas.focus_item() is not None
    assert canvas.focus_item().kind == "fold_header"
    assert fold_item.kind == "fold_header"
    assert QApplication.focusWidget() is canvas

    _move_to(panel, "hash_button")
    assert QApplication.focusWidget() is canvas._hash_button

    assert canvas.move_focus(1, ensure_focus=True)
    assert QApplication.focusWidget() is canvas
    assert canvas.focus_item() is canvas.focusable_items()[0]

    assert canvas.move_focus(-1, ensure_focus=True)
    assert canvas.focus_item().kind == "hash_button"
    assert QApplication.focusWidget() is canvas._hash_button


def test_focus_canvas_does_not_activate_first_row_before_navigation(
    panel: FileInfoPanel, qapp: Any
) -> None:
    """仅切换焦点到信息面板时，不应自动高亮首行文件名；按方向键/Tab 后才从首行起算。"""
    canvas = panel._canvas
    assert panel.focus_canvas()
    qapp.processEvents()
    assert QApplication.focusWidget() is canvas
    assert canvas.focus_item() is None

    assert canvas.move_focus(1) is True
    assert canvas.focus_item() is canvas.focusable_items()[0]

    # 离开焦点再切回：光标再次回到未激活态，不会残留或立即高亮首行
    canvas.clearFocus()
    qapp.processEvents()
    assert panel.focus_canvas()
    qapp.processEvents()
    assert QApplication.focusWidget() is canvas
    assert canvas.focus_item() is None

    assert canvas.move_focus(1) is True
    assert canvas.focus_item() is canvas.focusable_items()[0]


def test_mouse_click_fold_button_does_not_focus_first_row(
    panel: FileInfoPanel, qapp: Any
) -> None:
    """鼠标点击「展开更多信息」按钮时，不应把键盘焦点切到首行文件名。"""
    canvas = panel._canvas
    canvas.clearFocus()
    qapp.processEvents()

    fold_item = next(item for item in canvas._items if item.kind == "fold_header")
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=fold_item.rect.center())
    qapp.processEvents()
    assert panel._expanded is True
    assert canvas.focus_item() is None

    # 即使此前已用方向键激活了首行，再用鼠标点击折叠按钮后键盘焦点框也应清除
    assert canvas.move_focus(1) is True
    assert canvas.focus_item() is canvas.focusable_items()[0]
    fold_item = next(item for item in canvas._items if item.kind == "fold_header")
    QTest.mouseClick(canvas, Qt.MouseButton.LeftButton, pos=fold_item.rect.center())
    qapp.processEvents()
    assert panel._expanded is False
    assert canvas.focus_item() is None


def test_copy_focus_only_copies_property_rows(
    panel: FileInfoPanel, qapp: Any
) -> None:
    """复制动作只针对属性行，折叠胶囊与哈希按钮不会被 Ctrl+C 触发。"""
    canvas = panel._canvas
    assert panel.focus_canvas()
    qapp.processEvents()
    assert canvas.focus_item() is None
    assert canvas.move_focus(1) is True

    first = canvas.focus_item()
    assert first is not None and first.is_field
    QApplication.clipboard().setText("sentinel")
    assert canvas.copy_focus() is True
    assert QApplication.clipboard().text() == first.value

    _move_to(panel, "fold_header")
    QApplication.clipboard().setText("sentinel")
    assert canvas.copy_focus() is False
    assert QApplication.clipboard().text() == "sentinel"


def test_hash_button_disappearance_returns_focus_to_previous_row(
    panel: FileInfoPanel, qapp: Any
) -> None:
    """哈希按钮启动计算后隐藏，焦点应回到其上一个条目而不是逃出面板。"""
    canvas = panel._canvas
    assert panel.focus_canvas()
    qapp.processEvents()
    _move_to(panel, "fold_header")
    assert canvas.activate_item_action() is True
    qapp.processEvents()
    assert panel._expanded is True
    _move_to(panel, "hash_button")
    assert QApplication.focusWidget() is canvas._hash_button
    previous_kind = canvas.focusable_items()[-2].kind

    # 与键盘 Enter 触发按钮后进入 _on_hash_button_clicked 的路径一致：
    # 点击信号发出时按钮仍持焦，随后 _request_hashes 会把状态切到 loading。
    canvas._hash_button.click()
    qapp.processEvents()

    assert panel._hash.get("status") == "loading"
    assert QApplication.focusWidget() is canvas
    assert canvas.focus_item() is not None
    assert canvas.focus_item().kind == previous_kind
