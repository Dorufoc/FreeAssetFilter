# -*- coding: utf-8 -*-
"""文件选择器卡片网格跨批次提前换行回归测试。

背景：Qt ``QListView`` 在 ``IconMode + Batched`` 模式下，当 ``batchSize``
不能被每行列数整除时，批次边界会落在某行中间；``QIconModeViewBase`` 在续排
下一批时会把单元格居中留白重复叠加到 X 坐标上，导致该行后半段右偏且最后一格
溢出提前换行（出现中间行末尾空缺一格）。

本文件锁定以下契约：
* ``_aligned_batch_size`` 返回不小于基准值且为列数整数倍的批大小；
* 卡片模式下不同窗口宽度与缩放档位变更后，``batchSize`` 始终对齐为当前列数
  的整数倍，所有非末行均填满 ``_grid_cols`` 张卡片，且各列 X 坐标完全对齐；
* 流式分批追加（非列数整数倍批次）同样不产生行内提前换行或列错位。
"""

from __future__ import annotations

import os
from typing import Any, Iterator, List

import pytest
from PySide6.QtTest import QTest

from sopeek.ui.layout.file_selector_layout import (
    FileSelectorLayout,
    _BASE_LAYOUT_BATCH_SIZE,
)

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


def _make_entries(start: int, count: int) -> List[dict]:
    """构造与目录扫描产物同构的文件条目列表。"""
    return [
        {
            "name": f"file_{i:03d}.mp4",
            "path": os.path.join("C:\\grid_wrap_test", f"file_{i:03d}.mp4"),
            "is_dir": False,
            "size": 1024,
            "modified": "2026-01-01 00:00",
            "created": "2026-01-01 00:00",
            "suffix": "mp4",
        }
        for i in range(start, start + count)
    ]


@pytest.fixture
def selector(qapp: Any) -> Iterator[FileSelectorLayout]:
    """已初始化的文件选择器实例。"""
    widget = FileSelectorLayout()
    widget.resize(650, 800)
    widget.show()
    QTest.qWait(50)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def _drain_batched_layout(qapp: Any, rounds: int = 25) -> None:
    """推进事件循环让 QListView Batched 布局全部完成。"""
    for _ in range(rounds):
        qapp.processEvents()


def _assert_uniform_grid_rows(selector: FileSelectorLayout, context: str) -> None:
    """断言所有非末行卡片数量等于 _grid_cols，且各列 X 坐标严格对齐。"""
    view = selector._file_list
    model = selector._file_model
    cols = selector._grid_cols
    assert cols >= 1, f"{context}: 无效列数 {cols}"
    assert view.batchSize() % cols == 0, (
        f"{context}: batchSize={view.batchSize()} 未对齐为 cols={cols} 的整数倍"
    )

    row_ys: dict[int, list[tuple[int, int]]] = {}
    for row in range(model.rowCount()):
        rect = view.visualRect(model.index(row, 0))
        assert rect.isValid(), f"{context}: row={row} visualRect 无效"
        row_ys.setdefault(rect.y(), []).append((row, rect.x()))

    rows_sorted = sorted(row_ys.items())
    assert len(rows_sorted) >= 2, f"{context}: 行数不足以验证换行"

    # 非末行每行必须严格填满 cols 张卡片
    for line_idx, (_y, items) in enumerate(rows_sorted[:-1]):
        assert len(items) == cols, (
            f"{context}: 第 {line_idx} 行仅有 {len(items)} 张卡片（期望 {cols}），"
            f"行范围 {items[0][0]}..{items[-1][0]}"
        )

    # 所有行同一列的 X 坐标必须严格一致（无跨批次右偏）
    ref_xs = [x for _r, x in rows_sorted[0][1]]
    for line_idx, (_y, items) in enumerate(rows_sorted):
        for col_idx, (row, x) in enumerate(items):
            assert x == ref_xs[col_idx], (
                f"{context}: 第 {line_idx} 行第 {col_idx} 列（row={row}）"
                f"X={x} 与首行同列 X={ref_xs[col_idx]} 不一致"
            )


def test_aligned_batch_size_contract() -> None:
    """_aligned_batch_size 始终返回 >= base 且能被 cols 整除的值。"""
    for cols in range(1, 20):
        batch = FileSelectorLayout._aligned_batch_size(cols)
        assert batch >= _BASE_LAYOUT_BATCH_SIZE
        assert batch % cols == 0
        assert batch - cols < _BASE_LAYOUT_BATCH_SIZE
    assert FileSelectorLayout._aligned_batch_size(0) == _BASE_LAYOUT_BATCH_SIZE


def test_card_scale_changes_never_wrap_early(
    selector: FileSelectorLayout, qapp: Any
) -> None:
    """在多种窗口宽度下缩放卡片尺寸，所有非末行均不出现空缺提前换行。"""
    selector._current_path = "C:\\grid_wrap_test"
    selector._file_model.set_files(_make_entries(0, 200))

    for width in (450, 550, 650):
        selector.resize(width, 800)
        qapp.processEvents()
        for scale in (1.0, 0.8, 0.6, 0.5, 0.7, 0.9, 1.2, 1.5):
            selector._card_scale = scale
            selector._card_delegate.set_card_scale(scale)
            selector._update_grid_size()
            _drain_batched_layout(qapp)
            _assert_uniform_grid_rows(
                selector, f"width={width} scale={scale:.1f}"
            )


def test_streaming_append_keeps_grid_aligned(
    selector: FileSelectorLayout, qapp: Any
) -> None:
    """流式分批追加（非列数整数倍批次）不破坏网格行对齐。"""
    selector.resize(650, 800)
    qapp.processEvents()
    selector._card_scale = 0.6
    selector._card_delegate.set_card_scale(0.6)
    selector._update_grid_size()

    selector._current_path = "C:\\grid_wrap_test"
    selector._file_model.set_files(_make_entries(0, 17))
    _drain_batched_layout(qapp, rounds=10)

    for start, count in ((17, 23), (40, 31), (71, 47), (118, 63), (181, 19)):
        selector._file_model.append_files(_make_entries(start, count))
        _drain_batched_layout(qapp, rounds=10)

    _assert_uniform_grid_rows(selector, "streaming_append scale=0.6")
