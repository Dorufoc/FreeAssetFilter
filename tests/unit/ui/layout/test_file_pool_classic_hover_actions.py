# -*- coding: utf-8 -*-
"""经典布局下文件池卡片 hover 操作按钮（重命名 / 移除）回归测试。

验证点：
1. 经典列表视图（``list``）下卡片右侧操作栏对齐收藏夹弹窗样式：
   两个 ``sm`` 尺寸纯图标 ``StyledButton``（``edit.svg`` ghost + ``trash.svg`` danger），
   4px 间距，透明容器不叠加厚重遮罩；
2. 从默认 New 布局（``grid``）切换到经典布局（``list``）时，既有卡片正确启用
   ``overlay_enabled``、生成操作按钮栏并恢复副标题，切回 ``grid`` 时清理；
3. 鼠标 hover 进入/离开正确显隐按钮（离开无拖尾）、预览态不中断按钮显示、
   框选选中态不显示按钮；
4. 编辑按钮复用既有 ``rename_file_by_path`` / ``_apply_display_name`` 临时重命名逻辑
   （仅修改 ``display_name`` 与卡片标题，不修改原始磁盘文件名）；
   删除按钮复用 ``remove_file`` 仅从文件池移除（不删磁盘原文件）。
"""

from __future__ import annotations

import os
from typing import Any, Iterator

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest

from sopeek.ui.components.styled_button import StyledButton
from sopeek.ui.layout.file_pool_layout import FilePoolLayout

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


@pytest.fixture
def pool(qapp: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[FilePoolLayout]:
    """创建隔离备份路径的 FilePoolLayout 实例。"""
    widget = FilePoolLayout()
    widget.backup_file = str(tmp_path / "staging_pool.json")
    widget.resize(420, 500)
    widget.show()
    QTest.qWait(40)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def _create_sample_file(tmp_path: Any, name: str = "demo_asset.png") -> str:
    file_path = tmp_path / name
    file_path.write_bytes(b"hello sopeek")
    return os.path.normpath(str(file_path))


def _assert_favorites_style_actions(card: Any) -> tuple[StyledButton, StyledButton]:
    assert card._overlay_enabled is True
    assert card._overlay_widget is not None
    assert len(card._overlay_buttons) == 2

    edit_btn, delete_btn = card._overlay_buttons
    assert isinstance(edit_btn, StyledButton)
    assert isinstance(delete_btn, StyledButton)

    assert edit_btn.text() == ""
    assert edit_btn._variant == "ghost"
    assert edit_btn._size == "sm"
    assert str(edit_btn._svg_icon_path or "").endswith("edit.svg")
    assert edit_btn.toolTip() == "重命名"

    assert delete_btn.text() == ""
    assert delete_btn._variant == "danger"
    assert delete_btn._size == "sm"
    assert str(delete_btn._svg_icon_path or "").endswith("trash.svg")
    assert delete_btn.toolTip() == "从文件池移除"

    layout = card._overlay_widget.layout()
    assert layout is not None
    assert layout.spacing() == 4
    margins = layout.contentsMargins()
    assert margins.right() == 10
    assert layout.alignment() == (Qt.AlignRight | Qt.AlignVCenter)
    return edit_btn, delete_btn


def test_classic_list_card_has_favorites_style_action_buttons(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """经典布局下新增卡片应具备与收藏夹弹窗一致的编辑/删除图标按钮。"""
    pool.set_view_mode("list")
    path = _create_sample_file(tmp_path)
    pool.add_file({"path": path, "name": "demo_asset.png", "size": 12})
    QTest.qWait(150)
    qapp.processEvents()

    card = pool._card_widgets[path]
    _assert_favorites_style_actions(card)


def test_grid_to_list_switch_enables_overlay_and_restores_subtitle(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """New 布局下添加的卡片切回经典布局后应立即启用 hover 操作栏并恢复副标题。"""
    pool.set_view_mode("grid")
    path = _create_sample_file(tmp_path, "from_grid.txt")
    pool.add_file({"path": path, "name": "from_grid.txt", "size": 12})
    QTest.qWait(150)
    qapp.processEvents()

    card = pool._card_widgets[path]
    assert card._overlay_enabled is False
    assert card._overlay_widget is None
    assert card._subtitle == ""

    # 切到经典布局（list）
    pool.set_view_mode("list")
    QTest.qWait(60)
    qapp.processEvents()

    _assert_favorites_style_actions(card)
    assert path in card._subtitle

    # 切回 New 布局（grid）
    pool.set_view_mode("grid")
    QTest.qWait(60)
    qapp.processEvents()

    assert card._overlay_enabled is False
    assert card._overlay_widget is None
    assert card._overlay_buttons == []


def test_hover_enter_leave_preview_and_selection_states(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """悬停显示操作栏、离开立即隐藏不拖尾、预览态保持显示、框选态隐藏。"""
    pool.set_view_mode("list")
    path = _create_sample_file(tmp_path, "hover_case.png")
    pool.add_file({"path": path, "name": "hover_case.png", "size": 12})
    QTest.qWait(150)
    qapp.processEvents()

    card = pool._card_widgets[path]
    overlay = card._overlay_widget
    assert overlay is not None
    assert overlay.isVisible() is False

    # 鼠标移入：操作栏立即显示，文字右侧留出避让宽度
    enter_ev = QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10))
    card.enterEvent(enter_ev)
    qapp.processEvents()
    assert overlay.isVisible() is True
    assert card._horizontal_action_reserve() >= 66

    # 预览态不中断 hover 操作栏
    card.set_previewing(True)
    qapp.processEvents()
    assert overlay.isVisible() is True

    # 框选选中态收起操作栏
    card.set_selected(True)
    qapp.processEvents()
    assert overlay.isVisible() is False

    # 取消选中后再次 hover 恢复显示
    card.set_selected(False)
    card.enterEvent(enter_ev)
    qapp.processEvents()
    assert overlay.isVisible() is True

    # 鼠标离开：按钮立即隐藏不拖尾
    card.leaveEvent(QEvent(QEvent.Type.Leave))
    qapp.processEvents()
    assert overlay.isVisible() is False


def test_action_buttons_invoke_existing_rename_and_remove_logic(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """点击编辑复用 rename_file_by_path，点击删除从文件池移除且不删原文件。"""
    pool.set_view_mode("list")
    path = _create_sample_file(tmp_path, "origin_name.png")
    pool.add_file({"path": path, "name": "origin_name.png", "size": 12})
    QTest.qWait(150)
    qapp.processEvents()

    card = pool._card_widgets[path]
    edit_btn, delete_btn = _assert_favorites_style_actions(card)

    rename_calls: list[str] = []

    def _fake_rename(fp: str) -> None:
        rename_calls.append(fp)
        pool._apply_display_name(fp, "temp_display_name.png")

    monkeypatch.setattr(pool, "rename_file_by_path", _fake_rename)

    # 展开操作栏并点击编辑按钮
    card.enterEvent(QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10)))
    qapp.processEvents()
    edit_btn.click()
    qapp.processEvents()

    assert rename_calls == [path]
    assert pool.items[0]["display_name"] == "temp_display_name.png"
    assert pool.items[0]["original_name"] == "origin_name.png"
    assert card._title == "temp_display_name.png"
    # 磁盘原文件未被改名
    assert os.path.exists(path)
    assert not os.path.exists(str(tmp_path / "temp_display_name.png"))

    # 点击删除按钮从文件池移除，原文件保留
    delete_btn.click()
    QTest.qWait(400)
    qapp.processEvents()

    assert pool.has_file(path) is False
    assert os.path.exists(path)
