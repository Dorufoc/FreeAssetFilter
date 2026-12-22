# -*- coding: utf-8 -*-
"""文件选择器 / 储存池 Ctrl+滚轮卡片缩放边界防抖回归测试。

背景：缩放比例已达到最大（``_card_scale_max``）或最小（``_card_scale_min``）后，
继续按住 Ctrl 滚动滚轮时若不提前返回，会重复调用 ``set_card_scale`` /
``_update_grid_size``（及其内部的 ``QListView.setSpacing(0)`` 与重绘），
导致整个列表卡片原地不停闪烁；此外浮点连减 ``1.0 - 0.1 * 5`` 会得到
``0.5000000000000001``，还会多触发一次冗余刷新。
"""

from __future__ import annotations

from typing import Any, Iterator
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QEvent, QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from sopeek.ui.layout.file_pool_layout import FilePoolLayout
from sopeek.ui.layout.file_selector_layout import FileSelectorLayout

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


def _make_ctrl_wheel_event(delta_y: int) -> QWheelEvent:
    """构造带 Ctrl 修饰键的滚轮事件。"""
    return QWheelEvent(
        QPointF(20.0, 20.0),
        QPointF(20.0, 20.0),
        QPoint(0, 0),
        QPoint(0, delta_y),
        Qt.NoButton,
        Qt.ControlModifier,
        Qt.NoScrollPhase,
        False,
    )


@pytest.fixture
def selector(qapp: Any) -> Iterator[FileSelectorLayout]:
    widget = FileSelectorLayout()
    widget.resize(650, 800)
    widget.show()
    QTest.qWait(30)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


@pytest.fixture
def pool(qapp: Any) -> Iterator[FilePoolLayout]:
    widget = FilePoolLayout()
    widget.resize(450, 800)
    widget.show()
    QTest.qWait(30)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_selector_zoom_at_min_does_not_refresh(
    selector: FileSelectorLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """从默认 1.0 连缩 5 步到达最小值 0.5 后，继续缩小不触发任何刷新。"""
    # 从 1.0 连减 5 次 0.1，验证无浮点尾差（不会停在 0.5000000000000001）
    for _ in range(5):
        selector._handle_card_zoom(_make_ctrl_wheel_event(-120))
    assert selector._card_scale == selector._card_scale_min

    update_spy = MagicMock()
    delegate_spy = MagicMock()
    monkeypatch.setattr(selector, "_update_grid_size", update_spy)
    monkeypatch.setattr(selector._card_delegate, "set_card_scale", delegate_spy)

    # 到达最小值后继续 Ctrl+向下滚轮，事件仍应被消费，但不得触发刷新
    for _ in range(3):
        consumed = selector.eventFilter(
            selector._file_list.viewport(), _make_ctrl_wheel_event(-120)
        )
        assert consumed is True

    assert update_spy.call_count == 0
    assert delegate_spy.call_count == 0
    assert selector._card_scale == selector._card_scale_min

    # 反向放大一步应正常触发刷新
    selector._handle_card_zoom(_make_ctrl_wheel_event(120))
    assert selector._card_scale == pytest.approx(selector._card_scale_min + 0.1)
    assert update_spy.call_count == 1
    assert delegate_spy.call_count == 1


def test_selector_zoom_at_max_does_not_refresh(
    selector: FileSelectorLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """到达最大值 2.0 后继续放大，不触发任何刷新。"""
    for _ in range(10):
        selector._handle_card_zoom(_make_ctrl_wheel_event(120))
    assert selector._card_scale == selector._card_scale_max

    update_spy = MagicMock()
    delegate_spy = MagicMock()
    monkeypatch.setattr(selector, "_update_grid_size", update_spy)
    monkeypatch.setattr(selector._card_delegate, "set_card_scale", delegate_spy)

    for _ in range(3):
        consumed = selector.eventFilter(
            selector._file_list.viewport(), _make_ctrl_wheel_event(120)
        )
        assert consumed is True

    assert update_spy.call_count == 0
    assert delegate_spy.call_count == 0
    assert selector._card_scale == selector._card_scale_max

    # 反向缩小一步应正常触发刷新
    selector._handle_card_zoom(_make_ctrl_wheel_event(-120))
    assert selector._card_scale == pytest.approx(selector._card_scale_max - 0.1)
    assert update_spy.call_count == 1
    assert delegate_spy.call_count == 1


def test_pool_zoom_at_bounds_does_not_refresh(
    pool: FilePoolLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """储存池在最小/最大缩放边界继续滚轮时同样不触发重排与覆盖层刷新。"""
    pool._layout_mode = "workspace"

    # 缩至最小
    for _ in range(5):
        pool._handle_card_zoom(_make_ctrl_wheel_event(-120))
    assert pool._card_scale == pool._card_scale_min

    sync_spy = MagicMock()
    overlay_spy = MagicMock()
    monkeypatch.setattr(pool, "_sync_pool_card_geometry", sync_spy)
    monkeypatch.setattr(pool, "_refresh_all_card_overlays", overlay_spy)

    pool._handle_card_zoom(_make_ctrl_wheel_event(-120))
    assert sync_spy.call_count == 0
    assert overlay_spy.call_count == 0

    # 放至最大后再继续放大
    pool._card_scale = pool._card_scale_max
    pool._handle_card_zoom(_make_ctrl_wheel_event(120))
    assert sync_spy.call_count == 0
    assert overlay_spy.call_count == 0
