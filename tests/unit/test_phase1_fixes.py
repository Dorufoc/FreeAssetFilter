#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 1（P0 崩溃止血、高刷主链与高危安全）专项回归测试。"""

from __future__ import annotations

import ctypes
import sys
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QUrl
from PySide6.QtGui import QColor


def test_frame_scheduler_idle_wakeup_resets_achieved_ms_and_behind() -> None:
    """空闲 30Hz 唤醒切回高刷时，必须立刻升频且重置 _achieved_ms/_behind，避免起手跳帧。"""
    from sopeek.core.managers.frame_scheduler import FrameScheduler

    scheduler = FrameScheduler()
    scheduler._panel_hz = 240.0
    scheduler._idle = True
    scheduler._cadence_hz = 30.0
    scheduler._interval_ms = 1000.0 / 30.0
    scheduler._achieved_ms = 33.3
    scheduler._behind = True
    scheduler._overload_streak = 15

    # 注册一个满帧订阅，使退出空闲后目标回到 240Hz
    scheduler.subscribe("test_wakeup", lambda: None, hz=None)
    try:
        scheduler.note_user_activity()
        assert scheduler._idle is False
        assert scheduler._cadence_hz == pytest.approx(240.0, rel=0.05)
        assert scheduler._achieved_ms <= scheduler._interval_ms + 0.01
        assert scheduler._behind is False
        assert scheduler._overload_streak == 0
    finally:
        scheduler.unsubscribe("test_wakeup")


def test_wheel_smooth_scroll_subscribes_frame_scheduler(qapp) -> None:
    """_WheelSmoothScrollFilter 必须调用 frame_scheduler().subscribe 而非对工厂函数调方法。"""
    from PySide6.QtWidgets import QScrollArea

    from sopeek.ui.components import styled_scroll_area as ssa

    area = QScrollArea()
    filt = ssa._WheelSmoothScrollFilter(area, area.viewport())
    mock_sched = MagicMock()

    with patch.object(ssa, "_frame_scheduler", return_value=mock_sched):
        filt._ensure_ticking()
        mock_sched.request_high_rate.assert_called_once_with(filt)
        mock_sched.subscribe.assert_called_once()
        assert filt._fallback_timer is None

        filt._stop_ticking()
        mock_sched.unsubscribe.assert_called_once_with(filt._tick_id)
        mock_sched.release_high_rate.assert_called_once_with(filt)

    area.deleteLater()


def test_render_soft_shadow_caches_qpixmap_instance(qapp) -> None:
    """render_soft_shadow 同参数二次调用应直接命中 QPixmap LRU 缓存（零分配）。"""
    from sopeek.ui.components.paint_utils import (
        clear_soft_shadow_cache,
        render_soft_shadow,
    )

    clear_soft_shadow_cache()
    color = QColor(0, 0, 0, 90)
    p1 = render_soft_shadow(80, 32, 8, 12, color, 8)
    p2 = render_soft_shadow(80, 32, 8, 12, color, 8)
    assert not p1.isNull()
    assert p1 is p2
    clear_soft_shadow_cache()


def test_mpv_unregister_luajit_veh_skips_virtualfree_when_remove_fails() -> None:
    """RemoveVectoredExceptionHandler 返回 0 时绝不能 VirtualFree，避免悬空 VEH 引发 UAF。"""
    from sopeek.core.managers.mpv_manager import MPVManager

    from types import SimpleNamespace

    mgr = SimpleNamespace(
        _luajit_veh_handle=0x00007FF812345678,
        _luajit_veh_fn=0x0000020000010000,
    )

    fake_kernel32 = MagicMock()
    fake_kernel32.RemoveVectoredExceptionHandler.return_value = 0

    with patch("ctypes.WinDLL", return_value=fake_kernel32):
        MPVManager._unregister_luajit_veh(mgr)

    assert fake_kernel32.RemoveVectoredExceptionHandler.argtypes == [ctypes.c_void_p]
    fake_kernel32.RemoveVectoredExceptionHandler.assert_called_once_with(0x00007FF812345678)
    fake_kernel32.VirtualFree.assert_not_called()
    assert mgr._luajit_veh_handle == 0x00007FF812345678
    assert mgr._luajit_veh_fn == 0x0000020000010000


def test_mpv_unregister_luajit_veh_frees_when_remove_succeeds() -> None:
    """RemoveVectoredExceptionHandler 返回非 0 时才释放 VirtualAlloc 页并清空句柄。"""
    from sopeek.core.managers.mpv_manager import MPVManager

    from types import SimpleNamespace

    mgr = SimpleNamespace(
        _luajit_veh_handle=0x00007FF812345678,
        _luajit_veh_fn=0x0000020000010000,
    )

    fake_kernel32 = MagicMock()
    fake_kernel32.RemoveVectoredExceptionHandler.return_value = 1

    with patch("ctypes.WinDLL", return_value=fake_kernel32):
        MPVManager._unregister_luajit_veh(mgr)

    fake_kernel32.VirtualFree.assert_called_once_with(0x0000020000010000, 0, 0x8000)
    assert mgr._luajit_veh_handle is None
    assert mgr._luajit_veh_fn is None


def test_markdown_link_browser_blocks_file_unc_smb_leak(qapp, tmp_path: Path) -> None:
    """file://attacker/share/x.png 必须在调用 Path.resolve() 之前被拦截，防止零点击 SMB 外连。"""
    from sopeek.ui.layout.preview.text_previewer_layout import _LinkTextBrowser

    md_file = tmp_path / "doc.md"
    md_file.write_text("# hi", encoding="utf-8")

    browser = _LinkTextBrowser()
    browser._current_file = str(md_file)
    try:
        for evil in (
            "file://attacker.invalid/share/leak.png",
            "//attacker.invalid/share/leak.png",
            r"\\attacker.invalid\share\leak.png",
            "https://attacker.invalid/pixel.png",
        ):
            assert browser.loadResource(2, QUrl(evil)) is None
    finally:
        browser.deleteLater()


def test_office_configure_app_macro_disable_is_fail_closed() -> None:
    """无法设置 AutomationSecurity=3 时必须抛错中止 COM 转换（Fail-Closed）。"""
    from sopeek.services.office_converter import OfficeConverter

    class BrokenMacroApp:
        Visible = True
        DisplayAlerts = True

        @property
        def AutomationSecurity(self) -> int:
            return 1

        @AutomationSecurity.setter
        def AutomationSecurity(self, _value: int) -> None:
            raise OSError("COM AutomationSecurity unsupported")

    with pytest.raises(RuntimeError, match="AutomationSecurity"):
        OfficeConverter._configure_office_app(BrokenMacroApp(), "docx", owned=True)


def test_mpv_dll_loader_skips_msys2_when_frozen(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """冻结生产态下绝不能将 SPK_MSYS2_BIN / C:\\msys64\\mingw64\\bin 加入 DLL 搜索目录。"""
    from sopeek.core.native.bridges.mpv_player_core import MPVDLLLoader

    evil_dir = tmp_path / "msys2_fake"
    evil_dir.mkdir()
    monkeypatch.setenv("SPK_MSYS2_BIN", str(evil_dir))
    monkeypatch.setattr(sys, "frozen", True, raising=False)

    added_dirs: list[str] = []

    def fake_add_dll_directory(path: str):
        added_dirs.append(path)
        return MagicMock()

    loader = MPVDLLLoader()
    loader._initialized = False
    loader._dll = None

    with (
        patch("os.add_dll_directory", side_effect=fake_add_dll_directory),
        patch.object(loader, "_get_dll_paths", return_value=[]),
    ):
        loader.load_dll()

    assert str(evil_dir) not in added_dirs
