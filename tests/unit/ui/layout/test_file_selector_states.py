# -*- coding: utf-8 -*-
"""文件选择器高分图标档位缓存与加载中/空目录状态回归测试。"""

from __future__ import annotations

import os
from typing import Any, Iterator

import pytest
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtTest import QTest

from sopeek.ui.components.file_list_model import (
    DEFAULT_ICON_SIZE,
    HIGH_RES_ICON_SIZE,
    IconPixmapRole,
    resolve_icon_size_tier,
)
from sopeek.ui.layout.file_selector_layout import FileSelectorLayout

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


def _make_ctrl_wheel_event(delta_y: int) -> QWheelEvent:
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


def _sample_entries(folder: str) -> list[dict]:
    return [
        {
            "name": "readme.txt",
            "path": os.path.join(folder, "readme.txt"),
            "is_dir": False,
            "size": 128,
            "modified": "2026-01-01 00:00",
            "created": "2026-01-01 00:00",
            "suffix": "txt",
        }
    ]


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


def test_icon_size_tier_switches_on_zoom(
    selector: FileSelectorLayout, tmp_path: Any
) -> None:
    """放大超过 1.0 时切到高分图标档位（96px），回到 <=1.0 时切回 48px。"""
    assert resolve_icon_size_tier(0.5) == DEFAULT_ICON_SIZE
    assert resolve_icon_size_tier(1.0) == DEFAULT_ICON_SIZE
    assert resolve_icon_size_tier(1.1) == HIGH_RES_ICON_SIZE
    assert resolve_icon_size_tier(2.0) == HIGH_RES_ICON_SIZE

    selector._apply_directory_entries(str(tmp_path), _sample_entries(str(tmp_path)))
    model = selector._file_model
    assert model._icon_size == DEFAULT_ICON_SIZE

    icon_changes: list[int] = []
    model.dataChanged.connect(
        lambda _tl, _br, roles: icon_changes.append(model._icon_size)
        if (not roles or IconPixmapRole in roles)
        else None
    )

    # 1.0 -> 1.1：跨档，切到 96px 并通知刷新图标
    selector._handle_card_zoom(_make_ctrl_wheel_event(120))
    assert model._icon_size == HIGH_RES_ICON_SIZE
    assert icon_changes == [HIGH_RES_ICON_SIZE]

    # 高分档位下获取到的图标逻辑尺寸应为 96px（而非 48px）
    pixmap = model.data(model.index(0, 0), IconPixmapRole)
    assert pixmap is not None and not pixmap.isNull()
    dpr = pixmap.devicePixelRatio() or 1.0
    assert round(pixmap.width() / dpr) == HIGH_RES_ICON_SIZE

    # 1.1 -> 1.2 -> ... -> 2.0：同档内不重复触发 IconPixmapRole 刷新
    for _ in range(9):
        selector._handle_card_zoom(_make_ctrl_wheel_event(120))
    assert selector._card_scale == selector._card_scale_max
    assert icon_changes == [HIGH_RES_ICON_SIZE]

    # 缩回 1.0：跨回默认档位 48px
    for _ in range(10):
        selector._handle_card_zoom(_make_ctrl_wheel_event(-120))
    assert selector._card_scale == 1.0
    assert model._icon_size == DEFAULT_ICON_SIZE
    assert icon_changes == [HIGH_RES_ICON_SIZE, DEFAULT_ICON_SIZE]


def test_loading_and_empty_folder_states(
    selector: FileSelectorLayout, tmp_path: Any
) -> None:
    """区分目录读取中（加载动画）与加载完成但为空（图标 + 提示文本）。"""
    empty_dir = str(tmp_path)

    # 1. 模拟目录加载完成且为空
    selector._apply_directory_entries(empty_dir, [])
    assert selector._loading_overlay.isHidden()
    assert not selector._empty_state_widget.isHidden()
    assert selector._empty_text_label.text() == "此文件夹为空"
    assert not selector._empty_icon_label.pixmap().isNull()

    # 2. 进入读取态：立即隐藏空目录提示；超时后显示加载动画且仍不显示空提示
    selector._async_load_token += 1
    token = selector._async_load_token
    selector._stream_active_token = token
    selector._reset_stream_pipeline(empty_dir)
    selector._start_loading_indicator()
    assert selector._empty_state_widget.isHidden()

    selector._on_loading_indicator_timeout()
    assert not selector._loading_overlay.isHidden()
    assert selector._empty_state_widget.isHidden()

    # 3. 流式空目录读取结束：隐藏加载动画，重新显示空目录提示
    selector._on_dir_batch_ready(empty_dir, [], token, True)
    assert selector._loading_overlay.isHidden()
    assert not selector._empty_state_widget.isHidden()
    assert selector._empty_text_label.text() == "此文件夹为空"

    # 4. 非空目录：加载动画与空目录提示均隐藏
    selector._apply_directory_entries(empty_dir, _sample_entries(empty_dir))
    assert selector._loading_overlay.isHidden()
    assert selector._empty_state_widget.isHidden()

    # 5. 非空目录经筛选无匹配：显示筛选无结果提示
    selector._filter_pattern = r"__no_match__"
    selector._apply_entries_in_memory()
    assert not selector._empty_state_widget.isHidden()
    assert selector._empty_text_label.text() == "没有匹配筛选条件的文件"
    assert not selector._empty_icon_label.pixmap().isNull()

    # 清除筛选：恢复显示列表，隐藏空提示
    selector._filter_pattern = ""
    selector._apply_entries_in_memory()
    assert selector._empty_state_widget.isHidden()
