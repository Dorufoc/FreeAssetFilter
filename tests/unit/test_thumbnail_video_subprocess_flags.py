"""视频缩略图 FFmpeg 子进程窗口隐藏回归测试。

打包为 PyInstaller GUI 子系统（``console=False``）后，父进程没有控制台；
若 ffmpeg/ffprobe 子进程未带 ``CREATE_NO_WINDOW``，每个子进程都会新分配一个
可见控制台窗口——批量生成视频缩略图时表现为满屏黑窗。

本测试锁定 Python 侧两件事：

1. ``_get_subprocess_creationflags`` / ``_get_subprocess_startupinfo`` 确实产出
   隐藏窗口参数；
2. ``_create_video_thumbnail_ffmpeg`` 真正把这些参数透传给
   ``run_with_limited_output``（否则 facade 再正确也不会生效）。

Rust 侧（``native/thumbnail_rust``）的 ``hidden_command`` 由 ``cargo test`` 覆盖。
"""

from __future__ import annotations

import subprocess
import sys
from typing import Any

import pytest

from sopeek.core.managers import thumbnail_manager as tm_module
from sopeek.core.managers.thumbnail_manager import ThumbnailManager


def _write_fake_video(tmp_path) -> str:
    """写一个仅用于路径校验的占位视频文件（不会真的被解码）。"""
    video = tmp_path / "sample.mp4"
    video.write_bytes(b"\x00" * 32)
    return str(video)


@pytest.mark.skipif(sys.platform != "win32", reason="窗口隐藏标志仅 Windows 生效")
def test_subprocess_creationflags_hide_console_window() -> None:
    manager = ThumbnailManager()

    flags = manager._get_subprocess_creationflags()
    expected = int(getattr(subprocess, "CREATE_NO_WINDOW", 0))
    assert expected != 0, "Windows 上 subprocess 应提供 CREATE_NO_WINDOW"
    assert flags & expected, f"creationflags 缺少 CREATE_NO_WINDOW: {flags:#x}"


@pytest.mark.skipif(sys.platform != "win32", reason="窗口隐藏标志仅 Windows 生效")
def test_subprocess_startupinfo_hides_window() -> None:
    manager = ThumbnailManager()

    startupinfo = manager._get_subprocess_startupinfo()
    assert startupinfo is not None
    assert startupinfo.dwFlags & subprocess.STARTF_USESHOWWINDOW
    assert startupinfo.wShowWindow == subprocess.SW_HIDE


@pytest.mark.skipif(sys.platform != "win32", reason="窗口隐藏标志仅 Windows 生效")
def test_video_thumbnail_ffmpeg_passes_hidden_window_kwargs(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ffmpeg 调用必须携带 CREATE_NO_WINDOW + SW_HIDE（打包后不弹黑窗的关键）。"""
    manager = ThumbnailManager()
    video = _write_fake_video(tmp_path)
    thumbnail = str(tmp_path / "sample.jpg")

    captured: dict[str, Any] = {}

    def fake_run_with_limited_output(command, **kwargs):
        captured["command"] = command
        captured.update(kwargs)
        # 模拟 ffmpeg 失败：让被测函数走完所有 seek 候选后正常返回 None。
        return subprocess.CompletedProcess(command, 1, "", "")

    monkeypatch.setattr(tm_module, "run_with_limited_output", fake_run_with_limited_output)
    # 跳过真实 ffprobe 时长探测，直接固定一个候选时间点。
    monkeypatch.setattr(
        ThumbnailManager,
        "_get_ffmpeg_seek_candidates",
        lambda self, file_path: [0.0],
    )

    result = manager._create_video_thumbnail_ffmpeg(video, thumbnail)

    assert result is None
    assert captured.get("command"), "ffmpeg 子进程应被调用"

    flags = int(captured.get("creationflags") or 0)
    assert flags & int(subprocess.CREATE_NO_WINDOW), (
        f"ffmpeg 子进程缺少 CREATE_NO_WINDOW: {flags:#x}"
    )

    startupinfo = captured.get("startupinfo")
    assert startupinfo is not None, "ffmpeg 子进程缺少 startupinfo"
    assert startupinfo.wShowWindow == subprocess.SW_HIDE
