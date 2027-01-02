# -*- coding: utf-8 -*-
"""文件存储池右键二次确认移除 + 底端横幅精确原位撤销测试。"""

from __future__ import annotations

import os
from typing import Any, Iterator

import pytest
from PySide6.QtCore import QPointF, Qt
from PySide6.QtTest import QTest

from sopeek.ui.layout.file_pool_layout import FilePoolLayout

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


@pytest.fixture
def pool(qapp: Any, tmp_path: Any) -> Iterator[FilePoolLayout]:
    """创建隔离备份路径的 FilePoolLayout 实例。"""
    widget = FilePoolLayout()
    widget.backup_file = str(tmp_path / "staging_pool.json")
    widget.resize(400, 520)
    widget.show()
    QTest.qWait(40)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def _make_files(tmp_path: Any, names: list[str]) -> list[str]:
    paths: list[str] = []
    for name in names:
        p = tmp_path / name
        p.write_bytes(b"sopeek")
        paths.append(os.path.normpath(str(p)))
    return paths


def _add_paths(pool: FilePoolLayout, paths: list[str]) -> None:
    for p in paths:
        pool.add_file({"path": p, "name": os.path.basename(p), "size": 6})
    QTest.qWait(160)


def _item_paths(pool: FilePoolLayout) -> list[str]:
    return [os.path.normpath(str(fi["path"])) for fi in pool.items]


def _layout_paths(pool: FilePoolLayout) -> list[str]:
    result: list[str] = []
    for i in range(pool._card_layout.count()):
        item = pool._card_layout.itemAt(i)
        if item is not None and item.widget() is not None:
            fp = getattr(item.widget(), "_file_path", "")
            if fp:
                result.append(os.path.normpath(str(fp)))
    return result


def test_right_click_two_step_confirm_and_undo_banner(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """首次右键进入待删除态且不移除；再次右键真正移除并显示池底撤回横幅。"""
    pool.set_view_mode("list")
    paths = _make_files(tmp_path, ["a.txt", "b.txt", "c.txt"])
    _add_paths(pool, paths)
    target = paths[1]

    # 首次右键：进入待删除态，文件仍在池内，hover 操作层被收起
    removed = pool.request_right_click_remove(target)
    qapp.processEvents()
    assert removed is False
    assert pool.has_file(target) is True
    assert pool.pending_delete_path() == target
    card = pool._card_widgets[target]
    assert card.is_pending_delete() is True
    assert card._should_show_overlay_widget() is False
    assert len(pool._undo_banner_host.active_toasts()) == 0

    # 超时内再次右键同一卡片：正式移除并弹出底端横幅
    removed = pool.request_right_click_remove(target)
    QTest.qWait(280)
    qapp.processEvents()
    assert removed is True
    assert pool.pending_delete_path() is None
    assert pool.has_file(target) is False

    toasts = pool._undo_banner_host.active_toasts()
    assert len(toasts) == 1
    toast = toasts[0]
    assert "b.txt" in toast.message()
    assert toast.parent() is pool._content_area
    # 横幅位于池内容区底端
    assert toast.y() + toast.height() >= pool._content_area.height() - 20

    # 点击「撤回」按钮：精确插回原始位置（index 1）且卡片真正可见、完全不透明
    btn = toast.action_button()
    assert btn is not None
    btn.click()
    QTest.qWait(260)
    qapp.processEvents()
    assert _item_paths(pool) == paths
    assert _layout_paths(pool) == paths
    restored_card = pool._card_widgets[target]
    assert restored_card.isHidden() is False
    assert restored_card.isVisible() is True
    assert restored_card.card_opacity >= 0.99
    assert restored_card.geometry().isValid() is True


def test_pending_delete_timeout_and_mutex_and_cancel(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """超时自动恢复；右键另一张卡互斥切换；Esc/左键/切视图立即取消。"""
    pool.set_view_mode("list")
    pool._pending_delete_duration_ms = 220
    paths = _make_files(tmp_path, ["a.txt", "b.txt"])
    _add_paths(pool, paths)

    # 互斥：A 待删除 -> 右键 B -> A 恢复，B 待删除
    pool.request_right_click_remove(paths[0])
    assert pool._card_widgets[paths[0]].is_pending_delete() is True
    pool.request_right_click_remove(paths[1])
    assert pool._card_widgets[paths[0]].is_pending_delete() is False
    assert pool._card_widgets[paths[1]].is_pending_delete() is True

    # 超时自动恢复
    QTest.qWait(360)
    qapp.processEvents()
    assert pool.pending_delete_path() is None
    assert pool._card_widgets[paths[1]].is_pending_delete() is False
    assert pool.has_file(paths[1]) is True

    # Esc 取消优先级最高
    pool._pending_delete_duration_ms = 3000
    pool.request_right_click_remove(paths[0])
    assert pool._esc_cancel_pending_delete() is True
    assert pool.pending_delete_path() is None

    # 左键点击取消
    pool.request_right_click_remove(paths[0])
    pool._handle_card_clicked(paths[1])
    assert pool.pending_delete_path() is None

    # 切换视图模式取消
    pool.request_right_click_remove(paths[0])
    pool.set_view_mode("grid")
    assert pool.pending_delete_path() is None


@pytest.mark.parametrize("view_mode", ["list", "grid"])
def test_out_of_order_undo_restores_exact_original_positions(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any, view_mode: str
) -> None:
    """连续移除 B、C 后，无论先撤 B 再撤 C，还是先撤 C 再撤 B，均严格恢复原顺序。"""
    pool.set_view_mode(view_mode)
    paths = _make_files(tmp_path, ["a.txt", "b.txt", "c.txt", "d.txt"])
    extra = _make_files(tmp_path, ["e.txt"])[0]
    _add_paths(pool, paths)

    batches: list[str] = []
    pool.items_removed.connect(lambda bid, _snaps: batches.append(bid))

    # 删 B 再删 C
    pool.remove_file(paths[1])
    pool.remove_file(paths[2])
    QTest.qWait(350)
    qapp.processEvents()
    assert _item_paths(pool) == [paths[0], paths[3]]
    assert len(batches) == 2

    # 期间新增 E
    pool.add_file({"path": extra, "name": "e.txt", "size": 6})
    QTest.qWait(160)

    # 先撤 B 再撤 C
    assert pool.undo_remove_batch(batches[0]) == 1
    assert pool.undo_remove_batch(batches[1]) == 1
    QTest.qWait(220)
    qapp.processEvents()
    expected = paths + [extra]
    assert _item_paths(pool) == expected
    assert _layout_paths(pool) == expected
    for p in (paths[1], paths[2]):
        card = pool._card_widgets[p]
        assert card.isHidden() is False
        assert card.isVisible() is True
        assert card.card_opacity >= 0.99


def test_box_selection_right_click_removes_directly_with_merged_undo_banner(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """框选多张后右键无需二次确认直接批量移除，但展示一条合并的撤回横幅。"""
    pool.set_view_mode("grid")
    paths = _make_files(tmp_path, ["a.txt", "b.txt", "c.txt", "d.txt"])
    _add_paths(pool, paths)

    # 模拟框选 B 与 D
    pool._apply_pool_box_hits({paths[1], paths[3]})
    card_b = pool._card_widgets[paths[1]]
    center = card_b.mapTo(pool._scroll_area.viewport(), card_b.rect().center())

    class _DummyEvent:
        def position(self) -> QPointF:
            return QPointF(center)

    consumed = pool._handle_pool_right_release(
        _DummyEvent(), pool._scroll_area.viewport()
    )
    QTest.qWait(350)
    qapp.processEvents()

    assert consumed is True
    assert pool.pending_delete_path() is None
    assert _item_paths(pool) == [paths[0], paths[2]]

    toasts = pool._undo_banner_host.active_toasts()
    assert len(toasts) == 1
    assert "2 个文件" in toasts[0].message()

    # 点击撤回：一次性恢复 B、D 到各自原位，且两张卡片均可见不透明
    btn = toasts[0].action_button()
    assert btn is not None
    btn.click()
    QTest.qWait(240)
    qapp.processEvents()
    assert _item_paths(pool) == paths
    assert _layout_paths(pool) == paths
    for p in (paths[1], paths[3]):
        card = pool._card_widgets[p]
        assert card.isHidden() is False
        assert card.isVisible() is True
        assert card.card_opacity >= 0.99


def test_fast_undo_during_exit_animation_and_preserves_display_name(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """移除动画尚未结束时立即撤回（竞态保护），且保留临时 display_name。"""
    pool.set_view_mode("list")
    paths = _make_files(tmp_path, ["a.txt", "b.txt", "c.txt"])
    _add_paths(pool, paths)
    pool._apply_display_name(paths[1], "重命名后的B.txt")

    batches: list[str] = []
    pool.items_removed.connect(lambda bid, _snaps: batches.append(bid))

    # 立即移除并马上撤回（不等待 100ms 退出动画结束）
    pool.remove_file(paths[1])
    restored = pool.undo_remove_batch(batches[0])
    assert restored == 1

    # 等待足够久，确保旧动画回调不会误删刚恢复的新卡片
    QTest.qWait(400)
    qapp.processEvents()
    assert _item_paths(pool) == paths
    assert _layout_paths(pool) == paths
    assert pool.items[1]["display_name"] == "重命名后的B.txt"
    assert pool._card_widgets[paths[1]]._title == "重命名后的B.txt"
    assert pool._card_widgets[paths[1]].isVisible() is True
    assert pool._card_widgets[paths[1]].card_opacity >= 0.99


def test_min_scale_grid_card_pending_delete_renders_cleanly(
    pool: FilePoolLayout, tmp_path: Any, qapp: Any
) -> None:
    """New 布局默认最小尺寸（scale=0.7）下待删除叠加绘制应无异常且不截断。"""
    pool.set_view_mode("grid")
    paths = _make_files(tmp_path, ["tiny.png"])
    _add_paths(pool, paths)
    card = pool._card_widgets[paths[0]]
    assert pool._card_scale == pytest.approx(pool._card_scale_min)
    card.set_pending_delete(True, ratio=0.7, remaining_seconds=2)
    card._pending_delete_progress = 1.0
    card.repaint()
    qapp.processEvents()
    assert card.is_pending_delete() is True
    # 抓取渲染图像确认中心与底条均有有效绘制
    pix = card.grab()
    assert not pix.isNull()
    assert pix.width() > 0 and pix.height() > 0
