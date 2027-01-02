# -*- coding: utf-8 -*-
"""文件选择器「详细条形卡片（list_detail）」模式单元测试。"""

from __future__ import annotations

import os
from typing import Any, Iterator, List
from unittest.mock import patch

import pytest
from PySide6.QtCore import QModelIndex, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QPainter, QPixmap
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QStyleOptionViewItem

from sopeek._paths import icons_dir
from sopeek.ui.components import file_card_delegate as delegate_module
from sopeek.ui.components.file_card_core import format_file_size, get_card_font_metrics
from sopeek.ui.components.file_card_delegate import (
    FileCardDelegate,
    LIST_CONFIG,
    _ROW_KEY_HOVER_PROGRESS_INDEX,
    _format_detail_meta,
)
from sopeek.ui.components.file_list_model import (
    FileListModel,
    FileSizeRole,
    SizeCalculatingRole,
)
from sopeek.ui.layout.file_selector_layout import FileSelectorLayout

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


@pytest.fixture
def selector(qapp: Any) -> Iterator[FileSelectorLayout]:
    widget = FileSelectorLayout()
    widget.resize(520, 720)
    widget.show()
    QTest.qWait(30)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget._cancel_folder_size_tasks(clear_cache=True)
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_list_detail_icon_exists() -> None:
    icon_path = icons_dir() / "list_detail.svg"
    assert icon_path.is_file()
    content = icon_path.read_text(encoding="utf-8")
    assert "<svg" in content and "viewBox=\"0 0 256 256\"" in content


def test_toggle_view_mode_cycles_three_states(selector: FileSelectorLayout, qapp: Any) -> None:
    assert selector._view_mode == "card"
    assert selector._card_delegate._layout_mode == "card"
    assert selector._card_btn.toolTip() == "切换为列表视图"
    assert not selector._is_list_view_mode()

    # card -> list
    selector._toggle_view_mode()
    qapp.processEvents()
    assert selector._view_mode == "list"
    assert selector._card_delegate._layout_mode == "list"
    assert selector._card_btn.toolTip() == "切换为详细列表视图"
    assert selector._is_list_view_mode()
    assert selector._nav_cols() == 1

    # list -> list_detail
    selector._toggle_view_mode()
    qapp.processEvents()
    assert selector._view_mode == "list_detail"
    assert selector._card_delegate._layout_mode == "list_detail"
    assert selector._card_btn.toolTip() == "切换为卡片视图"
    assert selector._is_list_view_mode()
    assert selector._nav_cols() == 1

    # list_detail -> card
    selector._toggle_view_mode()
    qapp.processEvents()
    assert selector._view_mode == "card"
    assert selector._card_delegate._layout_mode == "card"
    assert selector._card_btn.toolTip() == "切换为列表视图"
    assert not selector._is_list_view_mode()


def test_format_file_size_matches_pool_convention() -> None:
    assert format_file_size(None) == ""
    assert format_file_size(True) == ""
    assert format_file_size(-1) == ""
    assert format_file_size(0) == "0 B"
    assert format_file_size(512) == "512 B"
    assert format_file_size(1024) == "1.00 KB"
    assert format_file_size(1536) == "1.50 KB"
    assert format_file_size(1024 ** 2 * 2) == "2.00 MB"
    assert format_file_size(1024 ** 3 * 1.25) == "1.25 GB"


def test_format_detail_meta_order_and_special_entries() -> None:
    # 普通文件：日期 · 文件体积 · 格式
    file_meta = _format_detail_meta(
        {
            "is_dir": False,
            "is_drive": False,
            "modified": "2026-10-12 14:30",
            "size": 1024 * 1024,
            "suffix": "png",
        }
    )
    assert file_meta == "2026-10-12 14:30  ·  1.00 MB  ·  PNG 图像"

    # 未知后缀 / 无后缀
    assert (
        _format_detail_meta(
            {"is_dir": False, "modified": "2026-01-02 03:04", "size": 10, "suffix": "qqq"}
        )
        == "2026-01-02 03:04  ·  10 B  ·  QQQ 文件"
    )
    assert (
        _format_detail_meta(
            {"is_dir": False, "modified": "", "size": 0, "suffix": ""}
        )
        == "0 B  ·  文件"
    )

    # 文件夹计算中
    assert (
        _format_detail_meta(
            {
                "is_dir": True,
                "is_drive": False,
                "modified": "2026-10-12 14:30",
                "size": None,
                "size_calculating": True,
                "suffix": "",
            }
        )
        == "2026-10-12 14:30  ·  计算中  ·  文件夹"
    )

    # 文件夹计算完成（含 0 B 空文件夹）
    assert (
        _format_detail_meta(
            {
                "is_dir": True,
                "is_drive": False,
                "modified": "2026-10-12 14:30",
                "size": 2048,
                "size_calculating": False,
                "suffix": "",
            }
        )
        == "2026-10-12 14:30  ·  2.00 KB  ·  文件夹"
    )
    assert (
        _format_detail_meta(
            {
                "is_dir": True,
                "is_drive": False,
                "modified": "2026-10-12 14:30",
                "size": 0,
                "size_calculating": False,
                "suffix": "",
            }
        )
        == "2026-10-12 14:30  ·  0 B  ·  文件夹"
    )

    # 文件夹计算失败（size=None 且不在计算中）：不误显示为 0 B
    assert (
        _format_detail_meta(
            {
                "is_dir": True,
                "is_drive": False,
                "modified": "2026-10-12 14:30",
                "size": None,
                "size_calculating": False,
                "suffix": "",
            }
        )
        == "2026-10-12 14:30  ·  文件夹"
    )

    # 盘符：不显示递归体积
    assert (
        _format_detail_meta(
            {
                "is_dir": True,
                "is_drive": True,
                "modified": "2026-10-12 14:30",
                "size": 0,
                "size_calculating": False,
                "suffix": "",
            }
        )
        == "2026-10-12 14:30  ·  本地磁盘"
    )


def test_list_detail_size_and_cache_isolation(qapp: Any) -> None:
    delegate = FileCardDelegate()
    try:
        delegate.set_list_mode()
        list_w, list_h = delegate._calc_list_size(LIST_CONFIG, 1.0)
        list_hint = delegate.sizeHint(QStyleOptionViewItem(), QModelIndex())
        assert list_hint == QSize(list_w, list_h)

        delegate.set_list_detail_mode()
        detail_w, detail_h = delegate._calc_list_detail_size(LIST_CONFIG, 1.0)
        detail_hint = delegate.sizeHint(QStyleOptionViewItem(), QModelIndex())
        assert detail_hint == QSize(detail_w, detail_h)

        title_h = get_card_font_metrics(
            "Microsoft YaHei UI", LIST_CONFIG["title_size"], LIST_CONFIG["title_weight"]
        ).height()
        sub_h = get_card_font_metrics(
            "Microsoft YaHei UI",
            LIST_CONFIG["subtitle_size"],
            LIST_CONFIG["subtitle_weight"],
        ).height()
        padding = int(LIST_CONFIG["padding"])
        assert detail_h >= padding * 2 + title_h + 3 + sub_h + 4

        # 确认 _LIST_DETAIL_SIZE_CACHE 与 _LIST_SIZE_CACHE 互不污染
        assert id(delegate_module._LIST_DETAIL_SIZE_CACHE) != id(
            delegate_module._LIST_SIZE_CACHE
        )
        # 切换回 list 后仍返回普通条形高度
        delegate.set_list_mode()
        assert delegate.sizeHint(QStyleOptionViewItem(), QModelIndex()) == QSize(
            list_w, list_h
        )
    finally:
        delegate.deleteLater()
        qapp.processEvents()


def test_list_detail_draws_two_lines_and_keeps_hover_key_index(qapp: Any) -> None:
    assert _ROW_KEY_HOVER_PROGRESS_INDEX == 17
    delegate = FileCardDelegate()
    delegate.set_list_detail_mode()
    pixmap = QPixmap(800, 100)
    pixmap.fill(Qt.transparent)
    captured: List[str] = []
    orig_draw_text = QPainter.drawText

    def _spy_draw_text(self, *args, **kwargs):
        if args and isinstance(args[-1], str):
            captured.append(args[-1])
        return orig_draw_text(self, *args, **kwargs)

    painter = QPainter(pixmap)
    try:
        file_info = {
            "name": "photo_sample.png",
            "path": "C:\\demo\\photo_sample.png",
            "is_dir": False,
            "is_drive": False,
            "size": 1536,
            "size_calculating": False,
            "modified": "2026-10-12 14:30",
            "suffix": "png",
            "icon_pixmap": None,
        }
        with patch.object(QPainter, "drawText", _spy_draw_text):
            delegate._draw_list_detail_text(
                painter, QRectF(0, 0, 760, 64), LIST_CONFIG, file_info
            )
    finally:
        painter.end()
        delegate.deleteLater()
        qapp.processEvents()

    assert captured == [
        "photo_sample.png",
        "2026-10-12 14:30  ·  1.50 KB  ·  PNG 图像",
    ]


def test_folder_size_async_calculating_and_cached_on_toggle(
    selector: FileSelectorLayout, tmp_path, qapp: Any
) -> None:
    sub_dir = tmp_path / "assets"
    sub_dir.mkdir()
    (sub_dir / "a.bin").write_bytes(b"x" * 2048)
    (sub_dir / "b.bin").write_bytes(b"y" * 512)
    sample_file = tmp_path / "note.txt"
    sample_file.write_text("hello", encoding="utf-8")

    entries = [
        {
            "name": sub_dir.name,
            "path": str(sub_dir),
            "is_dir": True,
            "is_drive": False,
            "size": 0,
            "modified": "2026-10-12 14:30",
            "created": "2026-10-12 14:30",
            "suffix": "",
        },
        {
            "name": sample_file.name,
            "path": str(sample_file),
            "is_dir": False,
            "is_drive": False,
            "size": 5,
            "modified": "2026-10-12 14:30",
            "created": "2026-10-12 14:30",
            "suffix": "txt",
        },
    ]
    selector._current_path = str(tmp_path)
    selector._file_model.set_files(entries)

    # 先切到 list（不触发文件夹体积计算）
    selector._toggle_view_mode()
    qapp.processEvents()
    folder_row = selector._file_model.get_row(str(sub_dir))
    assert selector._file_model.data(
        selector._file_model.index(folder_row, 0), SizeCalculatingRole
    ) is False

    # 模拟后台启动：拦截 pool.start 以先断言「计算中」状态，再手动执行 runnable
    captured_tasks: List[Any] = []
    with patch(
        "sopeek.ui.layout.file_selector_layout.thread_pools.pool"
    ) as mock_pool:
        mock_pool.return_value.start.side_effect = captured_tasks.append
        selector._toggle_view_mode()  # list -> list_detail
        qapp.processEvents()

    assert selector._view_mode == "list_detail"
    idx = selector._file_model.index(folder_row, 0)
    assert selector._file_model.data(idx, SizeCalculatingRole) is True
    assert selector._file_model.data(idx, FileSizeRole) is None
    assert len(captured_tasks) == 1

    # 执行计算任务并派发事件
    captured_tasks[0].run()
    qapp.processEvents()
    assert selector._file_model.data(idx, SizeCalculatingRole) is False
    assert selector._file_model.data(idx, FileSizeRole) == 2560

    # 过期 token 结果必须被丢弃
    selector._on_folder_size_ready(str(sub_dir), 999999, selector._folder_size_token - 1)
    assert selector._file_model.data(idx, FileSizeRole) == 2560

    # 切回 card 再循环回 list_detail：直接复用缓存，不重复提交计算任务
    selector._toggle_view_mode()  # list_detail -> card
    selector._toggle_view_mode()  # card -> list
    with patch(
        "sopeek.ui.layout.file_selector_layout.thread_pools.pool"
    ) as mock_pool:
        selector._toggle_view_mode()  # list -> list_detail
        qapp.processEvents()
        mock_pool.assert_not_called()

    assert selector._file_model.data(idx, SizeCalculatingRole) is False
    assert selector._file_model.data(idx, FileSizeRole) == 2560


def test_all_drive_view_skips_folder_size_calculation(
    selector: FileSelectorLayout, qapp: Any
) -> None:
    selector._current_path = "All"
    selector._file_model.set_files(
        [
            {
                "name": "C:",
                "path": "C:\\",
                "is_dir": True,
                "is_drive": True,
                "usage_ratio": 0.5,
                "size": 0,
                "modified": "2026-10-12 14:30",
                "created": "2026-10-12 14:30",
                "suffix": "",
            }
        ]
    )
    selector._toggle_view_mode()  # card -> list
    with patch(
        "sopeek.ui.layout.file_selector_layout.thread_pools.pool"
    ) as mock_pool:
        selector._toggle_view_mode()  # list -> list_detail
        qapp.processEvents()
        mock_pool.assert_not_called()
    idx = selector._file_model.index(0, 0)
    assert selector._file_model.data(idx, SizeCalculatingRole) is False


def test_model_set_folder_size_emits_minimal_roles(qapp: Any) -> None:
    model = FileListModel()
    model.set_files(
        [
            {
                "name": "docs",
                "path": "C:\\tmp\\docs",
                "is_dir": True,
                "size": 0,
                "modified": "2026-10-12 14:30",
                "created": "2026-10-12 14:30",
                "suffix": "",
            }
        ]
    )
    emitted: List[List[int]] = []
    model.dataChanged.connect(lambda _t, _b, roles: emitted.append(list(roles)))
    assert model.set_folder_size("C:\\tmp\\docs", None, calculating=True) is True
    assert emitted[-1] == [FileSizeRole, SizeCalculatingRole]
    assert model.set_folder_size("C:\\tmp\\docs", 4096, calculating=False) is True
    assert emitted[-1] == [FileSizeRole, SizeCalculatingRole]
    # 相同值幂等，不重复发射
    count = len(emitted)
    assert model.set_folder_size("C:\\tmp\\docs", 4096, calculating=False) is True
    assert len(emitted) == count


def test_toggle_card_to_list_updates_visual_rect_without_refresh(
    selector: FileSelectorLayout, qapp: Any
) -> None:
    """回归：卡片视图切到普通条形列表视图后，visualRect 立即铺满行宽，不再滞留卡片方块宽度。"""
    entries = [
        {
            "name": f"Folder_{i}",
            "path": f"D:\\Folder_{i}",
            "is_dir": True,
            "is_drive": False,
            "size": 0,
            "modified": "2026-10-12 14:30",
            "created": "2026-10-12 14:30",
            "suffix": "",
        }
        for i in range(10)
    ]
    selector._current_path = "D:\\"
    selector._file_model.set_files(entries)
    selector._update_grid_size()
    QTest.qWait(30)
    qapp.processEvents()

    idx0 = selector._file_model.index(0, 0)
    card_rect = selector._file_list.visualRect(idx0)
    card_hint = selector._card_delegate.sizeHint(QStyleOptionViewItem(), idx0)
    assert card_rect.size() == card_hint

    # card -> list：无需刷新，visualRect 宽度必须立即等于列表实际可视宽度（不溢出视口）
    selector._toggle_view_mode()
    QTest.qWait(30)
    qapp.processEvents()
    list_rect = selector._file_list.visualRect(idx0)
    list_hint = selector._card_delegate.sizeHint(QStyleOptionViewItem(), idx0)
    viewport_w = selector._file_list.viewport().width()
    assert list_hint.width() == viewport_w
    assert list_hint.width() <= viewport_w
    assert list_rect.width() == list_hint.width()
    assert list_rect.height() == list_hint.height()

    # list -> list_detail -> card：回到卡片视图后，visualRect 也立即恢复卡片宽度
    selector._toggle_view_mode()
    selector._toggle_view_mode()
    QTest.qWait(30)
    qapp.processEvents()
    back_card_rect = selector._file_list.visualRect(idx0)
    back_card_hint = selector._card_delegate.sizeHint(QStyleOptionViewItem(), idx0)
    assert back_card_rect.size() == back_card_hint
