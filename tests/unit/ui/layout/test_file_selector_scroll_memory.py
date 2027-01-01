# -*- coding: utf-8 -*-
"""文件选择器「本次运行期目录滚动位置临时记忆」单元测试。

验证契约：
- 离开当前路径跳转至下一路径时，自动记录当前路径的垂直滚动位置；
- 返回上一级或再次进入已访问目录时，恢复之前记住的滚动位置并同步浮动滚动条；
- 多级嵌套目录各自独立记忆；滚回顶部后离开应覆盖为 0；
- 刷新当前目录保持当前滚动位置；
- 路径大小写与斜杠差异命中同一缓存键；
- 目录内容变少时自动安全钳位，不越界；
- 缓存仅存在于当前实例内存中（新实例模拟程序重启即全部重置）；
- ``locate_file`` 定位优先于历史滚动缓存；
- 缓存遵守 LRU 上限淘汰。

验证命令：
    $env:QT_QPA_PLATFORM='offscreen'
    python -m pytest tests/unit/ui/layout/test_file_selector_scroll_memory.py -v
"""

from __future__ import annotations

import os
import time
from pathlib import Path
from typing import Any, Iterator

import pytest
from PySide6.QtTest import QTest

from sopeek.ui.layout.file_selector_layout import FileSelectorLayout

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


def _populate_dir(directory: Path, file_count: int = 80, prefix: str = "item") -> None:
    """在目标目录中创建足够多的文件以确保文件选择器出现垂直滚动条。"""
    directory.mkdir(parents=True, exist_ok=True)
    for idx in range(file_count):
        (directory / f"{prefix}_{idx:03d}.txt").write_text("x", encoding="utf-8")


def _wait_dir_settled(
    selector: FileSelectorLayout,
    qapp: Any,
    expected_path: str,
    timeout_s: float = 3.0,
) -> None:
    """等待异步目录流式加载落地并稳定。"""
    expected_key = selector._scroll_cache_key(expected_path)
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        qapp.processEvents()
        current_key = selector._scroll_cache_key(selector._current_path)
        if (
            current_key == expected_key
            and selector._stream_active_token == -1
            and selector._has_loaded_once
        ):
            # 再泵一轮确保延迟布局与信号同步完成
            QTest.qWait(20)
            qapp.processEvents()
            return
        QTest.qWait(15)
    raise AssertionError(
        f"等待目录加载超时: expected={expected_path!r}, "
        f"current={selector._current_path!r}, active_token={selector._stream_active_token}"
    )


def _scroll_to_fraction(selector: FileSelectorLayout, fraction: float) -> int:
    """将列表滚动到最大范围的指定比例，并返回实际滚动值。"""
    selector._file_list.flush_pending_layout()
    vbar = selector._file_list.verticalScrollBar()
    assert vbar.maximum() > 0, "测试目录条目不足以产生垂直滚动条"
    target = max(1, min(vbar.maximum(), int(vbar.maximum() * fraction)))
    vbar.setValue(target)
    QTest.qWait(15)
    return vbar.value()


@pytest.fixture
def selector(qapp: Any) -> Iterator[FileSelectorLayout]:
    """创建已显示并稳定下来的文件选择器实例。"""
    widget = FileSelectorLayout()
    widget.resize(420, 320)
    widget.show()
    QTest.qWait(50)
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_restore_scroll_position_after_enter_and_go_back(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """进入子目录后再返回上级，应恢复进入前的滚动位置并同步浮动滚动条。"""
    parent_dir = tmp_path / "parent"
    child_dir = parent_dir / "000_sub"
    _populate_dir(parent_dir, 90, prefix="p")
    _populate_dir(child_dir, 90, prefix="c")

    assert selector._navigate_to(str(parent_dir), transition=False)
    _wait_dir_settled(selector, qapp, str(parent_dir))

    saved_parent_pos = _scroll_to_fraction(selector, 0.5)
    assert saved_parent_pos > 0

    # 进入子目录：子目录首次进入应位于顶部 0
    assert selector._navigate_to(str(child_dir), transition=True)
    _wait_dir_settled(selector, qapp, str(child_dir))
    assert selector._file_list.verticalScrollBar().value() == 0
    assert selector._file_scrollbar.value() == 0

    # 返回上一级：恢复原滚动位置
    selector._go_back()
    _wait_dir_settled(selector, qapp, str(parent_dir))
    assert selector._file_list.verticalScrollBar().value() == saved_parent_pos
    assert selector._file_scrollbar.value() == saved_parent_pos


def test_nested_directories_remember_independent_positions(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """多级嵌套目录 A -> B -> C 各自独立记忆滚动位置，来回切换互不干扰。"""
    dir_a = tmp_path / "dir_a"
    dir_b = dir_a / "000_dir_b"
    dir_c = dir_b / "000_dir_c"
    _populate_dir(dir_a, 90, prefix="a")
    _populate_dir(dir_b, 90, prefix="b")
    _populate_dir(dir_c, 90, prefix="c")

    assert selector._navigate_to(str(dir_a), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    pos_a = _scroll_to_fraction(selector, 0.35)

    assert selector._navigate_to(str(dir_b), transition=True)
    _wait_dir_settled(selector, qapp, str(dir_b))
    pos_b = _scroll_to_fraction(selector, 0.65)

    assert selector._navigate_to(str(dir_c), transition=True)
    _wait_dir_settled(selector, qapp, str(dir_c))
    pos_c = _scroll_to_fraction(selector, 0.85)

    # C -> B -> A
    selector._go_back()
    _wait_dir_settled(selector, qapp, str(dir_b))
    assert selector._file_list.verticalScrollBar().value() == pos_b

    selector._go_back()
    _wait_dir_settled(selector, qapp, str(dir_a))
    assert selector._file_list.verticalScrollBar().value() == pos_a

    # 再次直接进入 B、C 也能恢复
    assert selector._navigate_to(str(dir_b), transition=True)
    _wait_dir_settled(selector, qapp, str(dir_b))
    assert selector._file_list.verticalScrollBar().value() == pos_b

    assert selector._navigate_to(str(dir_c), transition=True)
    _wait_dir_settled(selector, qapp, str(dir_c))
    assert selector._file_list.verticalScrollBar().value() == pos_c


def test_scroll_back_to_top_overwrites_cached_position(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """用户手动滚回顶部后再离开目录，下次返回应停留在顶部（0）而非旧位置。"""
    dir_a = tmp_path / "top_a"
    dir_b = dir_a / "000_top_b"
    _populate_dir(dir_a, 90, prefix="a")
    _populate_dir(dir_b, 90, prefix="b")

    assert selector._navigate_to(str(dir_a), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    pos_a = _scroll_to_fraction(selector, 0.5)

    assert selector._navigate_to(str(dir_b), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_b))

    selector._go_back()
    _wait_dir_settled(selector, qapp, str(dir_a))
    assert selector._file_list.verticalScrollBar().value() == pos_a

    # 手动滚回顶部再离开
    selector._file_list.verticalScrollBar().setValue(0)
    QTest.qWait(15)
    assert selector._navigate_to(str(dir_b), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_b))

    selector._go_back()
    _wait_dir_settled(selector, qapp, str(dir_a))
    assert selector._file_list.verticalScrollBar().value() == 0


def test_reload_directory_preserves_scroll_position(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """刷新当前目录应保留当前滚动位置，不弹回顶部。"""
    target_dir = tmp_path / "reload_dir"
    _populate_dir(target_dir, 90, prefix="r")

    assert selector._navigate_to(str(target_dir), transition=False)
    _wait_dir_settled(selector, qapp, str(target_dir))
    saved_pos = _scroll_to_fraction(selector, 0.6)

    selector._reload_directory()
    _wait_dir_settled(selector, qapp, str(target_dir))
    assert selector._file_list.verticalScrollBar().value() == saved_pos


def test_path_case_and_separator_normalization_hits_same_cache(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """路径大小写与尾部斜杠差异在 Windows 下应命中同一个缓存键。"""
    dir_a = tmp_path / "MixedCaseDir"
    dir_b = tmp_path / "OtherDir"
    _populate_dir(dir_a, 90, prefix="m")
    _populate_dir(dir_b, 90, prefix="o")

    assert selector._navigate_to(str(dir_a), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    saved_pos = _scroll_to_fraction(selector, 0.5)

    assert selector._navigate_to(str(dir_b), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_b))

    # 以不同大小写 + 尾部斜杠重新进入 dir_a
    variant_path = str(dir_a).lower() + os.sep
    assert selector._navigate_to(variant_path, transition=False)
    _wait_dir_settled(selector, qapp, variant_path)
    assert selector._file_list.verticalScrollBar().value() == saved_pos


def test_restore_clamps_when_directory_shrinks(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """离开期间目录文件大量减少时，恢复滚动位置应安全钳位至新最大范围。"""
    dir_a = tmp_path / "shrink_a"
    dir_b = tmp_path / "shrink_b"
    _populate_dir(dir_a, 100, prefix="s")
    _populate_dir(dir_b, 30, prefix="b")

    assert selector._navigate_to(str(dir_a), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    old_pos = _scroll_to_fraction(selector, 0.95)
    assert old_pos > 0

    assert selector._navigate_to(str(dir_b), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_b))

    # 删除大部分文件，仅保留 2 个（不再需要滚动）
    for f in sorted(dir_a.iterdir())[2:]:
        f.unlink()

    selector._go_back()
    _wait_dir_settled(selector, qapp, str(dir_a))
    vbar = selector._file_list.verticalScrollBar()
    assert 0 <= vbar.value() <= vbar.maximum()
    assert vbar.value() == min(old_pos, vbar.maximum())


def test_new_instance_resets_scroll_cache_like_app_restart(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """新建 FileSelectorLayout 实例（模拟程序重启）时，临时滚动缓存应为空并从 0 开始。"""
    dir_a = tmp_path / "restart_a"
    dir_b = tmp_path / "restart_b"
    _populate_dir(dir_a, 90, prefix="a")
    _populate_dir(dir_b, 30, prefix="b")

    assert selector._navigate_to(str(dir_a), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    _scroll_to_fraction(selector, 0.7)
    assert selector._navigate_to(str(dir_b), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_b))
    assert selector._scroll_positions

    fresh = FileSelectorLayout()
    fresh.resize(420, 320)
    fresh.show()
    QTest.qWait(50)
    qapp.processEvents()
    try:
        assert fresh._scroll_positions == {}
        assert fresh._navigate_to(str(dir_a), transition=False)
        _wait_dir_settled(fresh, qapp, str(dir_a))
        assert fresh._file_list.verticalScrollBar().value() == 0
    finally:
        fresh.close()
        fresh.deleteLater()
        qapp.processEvents()


def test_locate_file_takes_precedence_over_cached_scroll(
    selector: FileSelectorLayout, qapp: Any, tmp_path: Path
) -> None:
    """通过 locate_file 跳转时，应优先定位目标文件而不被历史滚动缓存覆盖。"""
    dir_a = tmp_path / "locate_a"
    dir_b = tmp_path / "locate_b"
    _populate_dir(dir_a, 100, prefix="f")
    _populate_dir(dir_b, 30, prefix="b")

    assert selector._navigate_to(str(dir_a), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    # 先把 dir_a 缓存到接近底部
    bottom_pos = _scroll_to_fraction(selector, 0.95)
    assert bottom_pos > 0

    assert selector._navigate_to(str(dir_b), transition=False)
    _wait_dir_settled(selector, qapp, str(dir_b))

    # 定位到 dir_a 的第一个文件（位于顶部）
    first_file = dir_a / "f_000.txt"
    selector.locate_file({"path": str(first_file)}, preview=False)
    _wait_dir_settled(selector, qapp, str(dir_a))
    # 等待 _handle_pending_locate 的 180ms 定位定时回调完成
    QTest.qWait(240)
    qapp.processEvents()

    assert selector._file_list.verticalScrollBar().value() < bottom_pos


def test_scroll_cache_enforces_lru_limit(
    selector: FileSelectorLayout, monkeypatch: pytest.MonkeyPatch
) -> None:
    """内存缓存超出上限时应按 LRU 顺序淘汰最久未使用的路径。"""
    monkeypatch.setattr(selector, "_SCROLL_POSITION_CACHE_LIMIT", 3)
    selector._has_loaded_once = True

    for idx in range(4):
        selector._current_path = f"C:\\lru_dir_{idx}"
        selector._scroll_positions.pop(selector._scroll_cache_key(selector._current_path), None)
        selector._save_current_scroll_position()

    assert len(selector._scroll_positions) == 3
    assert selector._scroll_cache_key("C:\\lru_dir_0") not in selector._scroll_positions
    assert selector._scroll_cache_key("C:\\lru_dir_3") in selector._scroll_positions
