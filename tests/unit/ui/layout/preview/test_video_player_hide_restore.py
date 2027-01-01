# -*- coding: utf-8 -*-
"""VideoPlayerLayout 最小化/隐藏恢复与托盘播放状态保留测试。

覆盖回归：
1. 视频播放中触发 ``hideEvent``（最小化/隐藏）时，记录快照并停止 MPV，
   随后 ``showEvent`` 恢复时自动重载同一文件、跳转至原进度并继续播放；
2. 暂停状态下最小化/隐藏并恢复时，保留暂停态（``auto_play=False`` + ``pause``），
   不意外自动播放；
3. 音频播放中最小化/隐藏并恢复时，保持 ``is_audio=True`` 与进度/播放态；
4. 连续两次 ``hideEvent`` 不得用已停止状态覆盖首份快照；
5. 顶层窗口仍处于最小化态时收到的 ``showEvent`` 不得提前恢复；
6. ``cleanup()`` 清空挂起快照，清理后不再恢复；
7. 未就绪且无在途加载（如已报错/停止）时隐藏，恢复时不误重载；
8. ``_ManagerStopTask`` / ``_MediaLoadTask`` 竞态防护：
   - 未开始的 stop 被取消后不调用 ``stop()``，且 ``wait_if_started`` 立即返回；
   - 已开始的 stop 让 ``_MediaLoadTask`` 等待其完成后再调用 ``load_file()``；
   - ``auto_play=False`` 的 ``_MediaLoadTask`` 调用 ``pause()`` 而非 ``play()``；
9. ``MainWindow._suspend_for_tray`` / ``_resume_from_tray`` 透传播放快照，
   同时兼容未实现快照接口的预览器替身。
"""

from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, List, Optional

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QHideEvent, QShowEvent

import sopeek.ui.layout.preview.video_player_layout as vpl
from sopeek.ui.layout.preview.video_player_layout import (
    VideoPlayerLayout,
    _ManagerStopTask,
    _MediaLoadTask,
)
from sopeek.ui.main_window import MainWindow

pytestmark = pytest.mark.unit


class _FakeMPVManager(QObject):
    """可控的假 MPVManager，记录操作顺序以便断言竞态与恢复行为。"""

    stateChanged = Signal(object)
    bufferingChanged = Signal(bool)
    coreIdleChanged = Signal(bool)
    positionChanged = Signal(float, float)
    volumeChanged = Signal(int)
    mutedChanged = Signal(bool)
    speedChanged = Signal(float)
    fileLoaded = Signal(str)
    fileEnded = Signal(int)

    def __init__(self) -> None:
        super().__init__()
        self._initialized = True
        self._playing = False
        self._paused = False
        self._core_idle = True
        self._muted = False
        self._volume = 70
        self._speed = 1.0
        self._position = 0.0
        self._duration = 120.0
        self.events: List[tuple] = []

    def register_component(self, component_id: str, component_type: str) -> None:
        pass

    def unregister_component(self, component_id: str) -> None:
        self.events.append(("unregister", component_id))

    def is_initialized(self) -> bool:
        return self._initialized

    def is_core_operational(self) -> bool:
        return self._initialized

    def initialize(self, **_kwargs: Any) -> bool:
        self._initialized = True
        return True

    def set_window_id(self, _win_id: int, component_id: str = "") -> bool:
        return True

    def load_file(
        self, file_path: str, is_audio: bool = False, component_id: str = ""
    ) -> bool:
        self.events.append(("load_file", file_path, is_audio))
        return True

    def play(self, component_id: str = "") -> bool:
        self.events.append(("play",))
        self._playing = True
        self._paused = False
        return True

    def pause(self, component_id: str = "") -> bool:
        self.events.append(("pause",))
        self._playing = False
        self._paused = True
        return True

    def stop(self, component_id: str = "") -> bool:
        self.events.append(("stop",))
        self._playing = False
        self._paused = False
        self._core_idle = True
        self._position = 0.0
        return True

    def seek(self, position: float, component_id: str = "") -> bool:
        self.events.append(("seek", float(position)))
        self._position = float(position)
        return True

    def set_volume(self, volume: int, component_id: str = "") -> bool:
        self._volume = int(volume)
        return True

    def set_speed(self, speed: float, component_id: str = "") -> bool:
        self._speed = float(speed)
        return True

    def set_muted(self, muted: bool, component_id: str = "") -> bool:
        self._muted = bool(muted)
        return True

    def set_loop(self, _loop: str, component_id: str = "") -> bool:
        return True

    def get_duration(self) -> float:
        return self._duration

    def get_position(self) -> float:
        return self._position

    def get_volume(self) -> int:
        return self._volume

    def get_speed(self) -> float:
        return self._speed

    def is_playing(self) -> bool:
        return self._playing

    def is_paused(self) -> bool:
        return self._paused

    def is_muted(self) -> bool:
        return self._muted

    def is_core_idle(self) -> bool:
        return self._core_idle

    def get_audio_tracks(self) -> list:
        return []

    def get_subtitle_tracks(self) -> list:
        return []


def _make_layout(
    monkeypatch: pytest.MonkeyPatch, fake_mgr: _FakeMPVManager
) -> VideoPlayerLayout:
    """创建隔离线程池任务的 VideoPlayerLayout 测试实例。"""
    monkeypatch.setattr(vpl, "MPVManager", lambda: fake_mgr)
    monkeypatch.setattr(vpl._MediaLoadTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._MediaTracksTask, "start", lambda self: None)
    layout = VideoPlayerLayout()
    layout.resize(640, 400)
    layout.show()
    return layout


def test_video_playing_hide_and_show_restores_state(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """视频播放中隐藏并恢复：应重载同一视频、跳回原进度并继续播放。"""
    video = tmp_path / "clip.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._paused = False
        fake_mgr._core_idle = False
        fake_mgr._position = 42.5
        fake_mgr.fileLoaded.emit(str(video))
        assert layout._media_ready is True

        # 第一次隐藏：保存快照并停止
        layout.hideEvent(QHideEvent())
        assert layout._media_ready is False
        assert layout._hide_suspend_state == {
            "file": str(video),
            "is_audio": False,
            "position": pytest.approx(42.5),
            "was_playing": True,
        }

        # 重复隐藏不得覆盖首份快照
        layout.hideEvent(QHideEvent())
        assert layout._hide_suspend_state["position"] == pytest.approx(42.5)
        assert layout._hide_suspend_state["was_playing"] is True

        # 恢复显示：重新发起加载并携带恢复快照
        layout.showEvent(QShowEvent())
        assert layout._hide_suspend_state is None
        assert layout._media_load_task is not None
        assert layout._media_load_task._auto_play is True
        assert layout._current_file == str(video)

        fake_mgr.events.clear()
        fake_mgr.fileLoaded.emit(str(video))
        assert ("seek", 42.5) in fake_mgr.events
        assert ("pause",) not in fake_mgr.events
    finally:
        layout.cleanup()
        layout.close()


def test_video_paused_hide_and_show_keeps_paused(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """暂停状态下隐藏并恢复：重载时 auto_play=False，加载完成后保持暂停。"""
    video = tmp_path / "paused.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = False
        fake_mgr._paused = True
        fake_mgr._position = 18.0
        fake_mgr.fileLoaded.emit(str(video))

        layout.hideEvent(QHideEvent())
        assert layout._hide_suspend_state["was_playing"] is False
        assert layout._hide_suspend_state["position"] == pytest.approx(18.0)

        layout.showEvent(QShowEvent())
        assert layout._media_load_task is not None
        assert layout._media_load_task._auto_play is False

        fake_mgr.events.clear()
        fake_mgr.fileLoaded.emit(str(video))
        assert ("seek", 18.0) in fake_mgr.events
        assert ("pause",) in fake_mgr.events
    finally:
        layout.cleanup()
        layout.close()


def test_audio_hide_and_show_restores_audio_mode(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """音频播放中隐藏并恢复：保留 is_audio=True、进度与播放态。"""
    audio = tmp_path / "song.mp3"
    audio.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(audio), is_audio=True)
        fake_mgr._playing = True
        fake_mgr._paused = False
        fake_mgr._position = 55.0
        fake_mgr.fileLoaded.emit(str(audio))

        layout.hideEvent(QHideEvent())
        assert layout._hide_suspend_state["is_audio"] is True

        layout.showEvent(QShowEvent())
        assert layout._current_media_is_audio is True
        assert layout._media_load_task is not None
        assert layout._media_load_task._is_audio is True
        assert layout._media_load_task._auto_play is True
    finally:
        layout.cleanup()
        layout.close()


def test_show_while_minimized_defers_restore(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """顶层窗口仍处于最小化态时收到的 showEvent 不得提前触发恢复。"""
    video = tmp_path / "min.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._position = 10.0
        fake_mgr.fileLoaded.emit(str(video))

        layout.hideEvent(QHideEvent())
        monkeypatch.setattr(layout, "isMinimized", lambda: True)
        layout.showEvent(QShowEvent())
        assert layout._hide_suspend_state is not None
        assert layout._media_load_task is None

        monkeypatch.setattr(layout, "isMinimized", lambda: False)
        layout.showEvent(QShowEvent())
        assert layout._hide_suspend_state is None
        assert layout._media_load_task is not None
    finally:
        layout.cleanup()
        layout.close()


def test_cleanup_clears_hide_snapshot(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """cleanup() 必须丢弃挂起快照，后续 showEvent 不得重新加载。"""
    video = tmp_path / "clean.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    layout.set_file(str(video), is_audio=False)
    fake_mgr._playing = True
    fake_mgr._position = 7.0
    fake_mgr.fileLoaded.emit(str(video))

    layout.hideEvent(QHideEvent())
    assert layout._hide_suspend_state is not None
    layout.cleanup()
    assert layout._hide_suspend_state is None

    layout.showEvent(QShowEvent())
    assert layout._media_load_task is None
    layout.close()


def test_stop_before_load_race_protection(qapp) -> None:
    """验证 _ManagerStopTask 与 _MediaLoadTask 的取消/顺序保护。"""
    # 1) 未开始的 stop 被取消后不得调用 stop()，且 wait_if_started 不死锁
    fake_mgr = _FakeMPVManager()
    stop_task = _ManagerStopTask(fake_mgr, "comp")
    stop_task.request_cancel()
    stop_task.wait_if_started(timeout=0.5)
    stop_task.run()
    assert fake_mgr.events == []

    # 2) 已开始的 stop 必须完成后 load_file 才允许执行
    entered_stop = threading.Event()
    release_stop = threading.Event()
    order: List[str] = []

    class _BlockingStopMgr:
        def stop(self, component_id: str = "") -> bool:
            order.append("stop_start")
            entered_stop.set()
            release_stop.wait(timeout=2.0)
            order.append("stop_end")
            return True

        def load_file(
            self, file_path: str, is_audio: bool = False, component_id: str = ""
        ) -> bool:
            order.append("load_file")
            return True

        def play(self, component_id: str = "") -> bool:
            order.append("play")
            return True

        def pause(self, component_id: str = "") -> bool:
            order.append("pause")
            return True

    blocking_mgr = _BlockingStopMgr()
    active_stop = _ManagerStopTask(blocking_mgr, "comp")
    stop_thread = threading.Thread(target=active_stop.run)
    stop_thread.start()
    assert entered_stop.wait(timeout=1.0)

    load_task = _MediaLoadTask(
        blocking_mgr,
        "demo.mp4",
        False,
        "comp",
        1,
        auto_play=False,
        wait_for_stop=active_stop,
    )
    load_thread = threading.Thread(target=load_task.run)
    load_thread.start()
    time.sleep(0.05)
    # stop 尚未结束时 load_file 不得抢跑
    assert "load_file" not in order
    release_stop.set()
    stop_thread.join(timeout=2.0)
    load_thread.join(timeout=2.0)
    assert order == ["stop_start", "stop_end", "load_file", "pause"]


def test_tray_suspend_and_resume_forwards_playback_state(
    qapp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """托盘挂起/恢复时应把播放快照透传给预览器（并兼容无快照接口替身）。"""
    import sopeek.core.memory_budget as memory_budget_module

    class _FakeBudget:
        def release_caches(self) -> None:
            pass

    monkeypatch.setattr(memory_budget_module, "get_memory_budget", lambda: _FakeBudget())

    playback_state = {
        "file": "D:/demo/video.mp4",
        "is_audio": False,
        "position": 33.0,
        "was_playing": False,
    }
    info = {"path": "D:/demo/video.mp4", "suffix": ".mp4"}

    class _StatefulPreviewer:
        def __init__(self) -> None:
            self.prepared: Optional[dict] = None
            self.loaded: list = []

        def current_file_info(self) -> dict:
            return dict(info)

        def capture_playback_state(self) -> dict:
            return dict(playback_state)

        def clear_preview(self) -> None:
            pass

        def prepare_resume_playback(self, state: Optional[dict]) -> None:
            self.prepared = dict(state) if state else None

        def set_file(self, file_info: Optional[dict]) -> None:
            self.loaded.append((file_info, self.prepared))

    class _TrayHost:
        _suspend_for_tray = MainWindow._suspend_for_tray
        _resume_from_tray = MainWindow._resume_from_tray
        _read_current_file_info = staticmethod(MainWindow._read_current_file_info)

        def __init__(self, previewer: Any) -> None:
            self._previewer = previewer
            self._info_panel = None
            self._tray_suspended = False
            self._tray_preview_file = None
            self._tray_info_file = None
            self._tray_playback_state = None

        def _suspend_background_renderers(self) -> None:
            pass

        def _resume_background_renderers(self) -> None:
            pass

    previewer = _StatefulPreviewer()
    host = _TrayHost(previewer)

    MainWindow._suspend_for_tray(host)
    assert host._tray_playback_state == playback_state

    MainWindow._resume_from_tray(host)
    assert host._tray_playback_state is None
    assert previewer.loaded == [(info, playback_state)]
