# -*- coding: utf-8 -*-
"""视频预览预热期与进度条同步的单元/集成测试。

覆盖核心回归：
1. 视频冷启动/预热期间（加载动画尚未结束），提前到达的 ``stateChanged``、
   ``positionChanged`` 与 ``_heartbeat_sync`` 不得驱动进度条提前运动；
2. 从正在播放的视频切换到新视频时，旧进度立即归零停表，加载期间不再继续推进；
3. ``FILE_LOADED`` 后若 ``core-idle`` 仍为真（首帧/VO 仍在预热）或进入缓冲，
   平滑时钟保持冻结，直到真正起播（``core-idle=False``）才从真实位置对齐启动；
4. 心跳轮询在缓存位置未变化时不得重复覆盖平滑时钟锚点，避免回拉抖动；
5. ``MPVPlayerCore._handle_file_loaded_event`` 在所有属性查询完成后一次性按
   ``fileLoaded`` 先行的顺序入队信号，避免查询阻塞期间提前泄露位置信号。
"""

from __future__ import annotations

import ctypes
import queue
import time
from pathlib import Path
from typing import Any, List

import pytest
from PySide6.QtCore import QObject, QTimer, Signal

from sopeek._paths import native_bin_dir
from sopeek.core.managers.mpv_manager import MPVState
from sopeek.core.native.bridges.mpv_player_core import MPVPlayerCore
from sopeek.ui.components.styled_player_bar import StyledPlayerBar
from sopeek.ui.layout.preview.video_player_layout import VideoPlayerLayout

pytestmark = pytest.mark.unit


class _FakeMPVManager(QObject):
    """可控的假 MPVManager，用于精确模拟预热/切换/缓冲/起播时序。"""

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
        self._duration = 0.0
        self.load_calls: List[str] = []

    def register_component(self, component_id: str, component_type: str) -> None:
        pass

    def unregister_component(self, component_id: str) -> None:
        pass

    def is_initialized(self) -> bool:
        return self._initialized

    def is_core_operational(self) -> bool:
        return self._initialized

    def initialize(self, **_kwargs: Any) -> bool:
        self._initialized = True
        return True

    def set_window_id(self, _win_id: int, component_id: str = "") -> bool:
        return True

    def load_file(self, file_path: str, is_audio: bool = False, component_id: str = "") -> bool:
        self.load_calls.append(file_path)
        return True

    def play(self, component_id: str = "") -> bool:
        self._playing = True
        self._paused = False
        return True

    def pause(self, component_id: str = "") -> bool:
        self._playing = False
        self._paused = True
        return True

    def stop(self, component_id: str = "") -> bool:
        self._playing = False
        self._paused = False
        self._core_idle = True
        self._position = 0.0
        return True

    def seek(self, position: float, component_id: str = "") -> bool:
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


def _make_layout(monkeypatch: pytest.MonkeyPatch, fake_mgr: _FakeMPVManager) -> VideoPlayerLayout:
    """构造挂载假 MPVManager 的 VideoPlayerLayout（不启动后台加载线程）。"""
    import sopeek.ui.layout.preview.video_player_layout as vpl

    monkeypatch.setattr(vpl, "MPVManager", lambda: fake_mgr)
    # 屏蔽后台线程池任务，使所有信号顺序完全由测试精确驱动
    monkeypatch.setattr(vpl._MediaLoadTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._MediaTracksTask, "start", lambda self: None)

    layout = VideoPlayerLayout()
    layout.resize(640, 400)
    layout.show()
    return layout


# ── StyledPlayerBar 平滑时钟单元测试 ──────────────────────────────────


def test_player_bar_reset_playback_stops_clock_and_clears_state(qapp) -> None:
    bar = StyledPlayerBar()
    bar.resize(600, 52)
    bar.show()

    bar.set_playing(True)
    bar.set_current_time("00:30")
    bar.set_total_time("01:00")
    bar.sync_playback(30.0, 60.0, playing=True, force_snap=True)
    assert bar._smooth_timer.isActive()
    assert bar._progress == pytest.approx(0.5)

    bar.reset_playback()

    assert not bar._smooth_timer.isActive()
    assert bar._playing is False
    assert bar._smooth_clock_paused is False
    assert bar._smooth_duration == 0.0
    assert bar._smooth_pos == 0.0
    assert bar._progress == 0.0
    assert bar._progress_slider.value == 0.0
    assert bar._time_current.text() == "00:00"
    assert bar._time_total.text() == "00:00"
    bar.close()


def test_player_bar_clock_paused_prevents_extrapolation_and_reanchors_on_resume(qapp) -> None:
    bar = StyledPlayerBar()
    bar.resize(600, 52)
    bar.show()

    bar.set_clock_paused(True)
    bar.set_playing(True)
    bar.sync_playback(0.0, 10.0, playing=True, force_snap=True)

    # 逻辑播放态为 True，但时钟冻结期间定时器不得运行、滑块不得前进
    assert bar._playing is True
    assert not bar._smooth_timer.isActive()
    bar._smooth_anchor_ts = time.monotonic() - 2.0
    bar._on_smooth_tick()
    assert bar._smooth_pos == 0.0
    assert bar._progress == 0.0

    # 恢复时钟时必须重置锚点，不得把冻结期间的 2 秒一次性跳过去
    bar.set_clock_paused(False)
    assert bar._smooth_timer.isActive()
    bar._on_smooth_tick()
    assert bar._smooth_pos < 0.2
    assert bar._progress < 0.02
    bar.close()


def test_player_bar_sync_force_snap_aligns_small_drift(qapp) -> None:
    bar = StyledPlayerBar()
    bar.resize(600, 52)
    bar.show()

    bar.set_playing(True)
    bar.sync_playback(10.0, 100.0, playing=True, force_snap=True)
    assert bar._smooth_pos == pytest.approx(10.0)

    # 小于 jump_threshold(1.5s) 的漂移在 force_snap=True 时立即硬对齐
    bar.sync_playback(10.3, 100.0, force_snap=True)
    assert bar._smooth_pos == pytest.approx(10.3)
    assert bar._progress == pytest.approx(0.103)
    bar.close()


# ── VideoPlayerLayout 加载门控与同步测试 ──────────────────────────────


def test_cold_start_loading_blocks_premature_progress_movement(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "cold.mp4"
    video.write_bytes(b"fake-mp4")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        assert layout.set_file(str(video), is_audio=False) is True
        assert layout._media_ready is False
        assert layout._stack.currentIndex() == 1

        # 模拟预热期间提前到达的 stateChanged(True)、positionChanged 和心跳轮询
        fake_mgr._playing = True
        fake_mgr._paused = False
        fake_mgr._duration = 120.0
        fake_mgr._position = 0.0
        fake_mgr.stateChanged.emit(MPVState(is_initialized=True, is_playing=True, is_paused=False))
        fake_mgr.positionChanged.emit(0.0, 120.0)
        layout._heartbeat_sync()
        layout._player_bar._on_smooth_tick()

        assert layout._player_bar._playing is False
        assert not layout._player_bar._smooth_timer.isActive()
        assert layout._player_bar._progress == 0.0
        assert layout._player_bar._progress_slider.value == 0.0
        assert layout._player_bar._time_current.text() == "00:00"
        assert layout._player_bar._time_total.text() == "00:00"
    finally:
        layout.cleanup()
        layout.close()


def test_switching_video_resets_bar_and_blocks_stale_progress_until_loaded(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video_a = tmp_path / "a.mp4"
    video_b = tmp_path / "b.mp4"
    video_a.write_bytes(b"a")
    video_b.write_bytes(b"b")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        # 1. 视频 A 正常加载并播放到 50%
        layout.set_file(str(video_a), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._paused = False
        fake_mgr._core_idle = False
        fake_mgr._duration = 60.0
        fake_mgr._position = 30.0
        fake_mgr.fileLoaded.emit(str(video_a))

        assert layout._media_ready is True
        assert layout._player_bar._progress == pytest.approx(0.5)
        assert layout._player_bar._smooth_timer.isActive()

        # 2. 切换到视频 B：加载动画期间立即归零停表，忽略视频 A 尾随信号
        layout.set_file(str(video_b), is_audio=False)
        assert layout._media_ready is False
        assert layout._player_bar._progress == 0.0
        assert layout._player_bar._time_current.text() == "00:00"
        assert layout._player_bar._time_total.text() == "00:00"
        assert not layout._player_bar._smooth_timer.isActive()

        fake_mgr.positionChanged.emit(31.0, 60.0)
        fake_mgr.stateChanged.emit(MPVState(is_initialized=True, is_playing=True))
        layout._heartbeat_sync()
        assert layout._player_bar._progress == 0.0
        assert not layout._player_bar._smooth_timer.isActive()

        # 过期 fileLoaded(video_a) 同样被丢弃
        fake_mgr.fileLoaded.emit(str(video_a))
        assert layout._media_ready is False
        assert layout._player_bar._progress == 0.0

        # 3. 视频 B 就绪且起播：精准从 0.0 开始，不跳动
        fake_mgr._duration = 20.0
        fake_mgr._position = 0.0
        fake_mgr._core_idle = False
        fake_mgr.fileLoaded.emit(str(video_b))

        assert layout._media_ready is True
        assert layout._stack.currentIndex() == 0
        assert layout._player_bar._progress == 0.0
        assert layout._player_bar._time_total.text() == "00:20"
        assert layout._player_bar._smooth_timer.isActive()
    finally:
        layout.cleanup()
        layout.close()


def test_file_loaded_while_core_idle_waits_for_playback_start(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """FILE_LOADED 早于首帧/PLAYBACK_RESTART 时，进度条须等到 core-idle=False 才启动。"""
    video = tmp_path / "warmup_gap.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._paused = False
        fake_mgr._core_idle = True  # 首帧/VO 尚未完成预热
        fake_mgr._duration = 100.0
        fake_mgr._position = 0.0
        fake_mgr.fileLoaded.emit(str(video))

        assert layout._media_ready is True
        assert layout._player_bar._playing is True
        assert layout._player_bar._smooth_clock_paused is True
        assert not layout._player_bar._smooth_timer.isActive()
        assert layout._player_bar._progress == 0.0
        assert layout._player_bar._time_total.text() == "01:40"

        # 即使过了一段时间仍处于 core-idle，滑块仍停在 0.0
        layout._player_bar._smooth_anchor_ts = time.monotonic() - 1.5
        layout._player_bar._on_smooth_tick()
        assert layout._player_bar._progress == 0.0

        # PLAYBACK_RESTART → core-idle 翻为 False：从实际位置对齐并开始平滑推进
        fake_mgr._core_idle = False
        fake_mgr._position = 0.05
        fake_mgr.coreIdleChanged.emit(False)

        assert layout._player_bar._smooth_clock_paused is False
        assert layout._player_bar._smooth_timer.isActive()
        assert layout._player_bar._smooth_pos == pytest.approx(0.05)
        assert layout._player_bar._progress == pytest.approx(0.0005)
    finally:
        layout.cleanup()
        layout.close()


def test_buffering_freezes_smooth_clock_and_resumes_aligned(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "buf.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._core_idle = False
        fake_mgr._duration = 50.0
        fake_mgr._position = 10.0
        fake_mgr.fileLoaded.emit(str(video))
        assert layout._player_bar._smooth_timer.isActive()

        # 进入缓冲：停止墙钟外推
        fake_mgr.bufferingChanged.emit(True)
        assert layout._player_bar._smooth_clock_paused is True
        assert not layout._player_bar._smooth_timer.isActive()

        # 缓冲结束：对齐真实位置并恢复推进
        fake_mgr._position = 10.2
        fake_mgr.bufferingChanged.emit(False)
        assert layout._player_bar._smooth_clock_paused is False
        assert layout._player_bar._smooth_timer.isActive()
        assert layout._player_bar._smooth_pos == pytest.approx(10.2)
    finally:
        layout.cleanup()
        layout.close()


def test_heartbeat_sync_ignores_unchanged_cached_position(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "hb.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._core_idle = False
        fake_mgr._duration = 10.0
        fake_mgr._position = 1.0
        fake_mgr.fileLoaded.emit(str(video))

        anchor_before = layout._player_bar._smooth_anchor_ts
        # 缓存位置未变时心跳不应重置平滑锚点
        layout._heartbeat_sync()
        assert layout._player_bar._smooth_anchor_ts == anchor_before

        # 缓存位置推进后心跳正常兜底更新
        fake_mgr._position = 1.25
        layout._heartbeat_sync()
        assert layout._current_position == pytest.approx(1.25)
        assert layout._player_bar._smooth_target_pos == pytest.approx(1.25)
    finally:
        layout.cleanup()
        layout.close()


# ── MPVPlayerCore._handle_file_loaded_event 信号顺序测试 ──────────────


def test_handle_file_loaded_event_queries_all_props_before_enqueuing_file_loaded_first(
    qapp,
) -> None:
    """确认所有 mpv 属性查询先完成，且 ``fileLoaded`` 排在位置/状态信号之前。"""
    core = MPVPlayerCore()
    core._current_file = "sample.mp4"

    events_order: List[str] = []

    class _FakeDll:
        def mpv_get_property(self, _h, name: bytes, _fmt: int, out_ptr) -> int:
            prop = name.decode("utf-8")
            events_order.append(f"get:{prop}")
            if prop == "pause":
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_int)).contents.value = 0
                return 0
            if prop == "duration":
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_double)).contents.value = 12.5
                return 0
            if prop == "time-pos":
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_double)).contents.value = 0.0
                return 0
            if prop == "core-idle":
                ctypes.cast(out_ptr, ctypes.POINTER(ctypes.c_int)).contents.value = 1
                return 0
            return -10

        def mpv_set_property_string(self, _h, _name: bytes, _val: bytes) -> int:
            return 0

    core._dll_loader = type("_Loader", (), {"dll": _FakeDll()})()  # type: ignore[assignment]
    orig_enqueue = core._enqueue_signal

    def _record_enqueue(sig_name: str, *args: Any) -> None:
        events_order.append(f"emit:{sig_name}")
        orig_enqueue(sig_name, *args)

    core._enqueue_signal = _record_enqueue  # type: ignore[method-assign]
    core._schedule_immediate_pump = lambda: None  # type: ignore[method-assign]

    core._handle_file_loaded_event(ctypes.c_void_p(1))

    # 全部属性读取都发生在首个信号入队之前
    first_emit_idx = next(i for i, e in enumerate(events_order) if e.startswith("emit:"))
    assert all(e.startswith("get:") for e in events_order[:first_emit_idx])
    assert events_order[first_emit_idx] == "emit:fileLoaded"

    emitted_signals: List[str] = []
    while True:
        try:
            emitted_signals.append(core._signal_queue.get_nowait()[0])
        except queue.Empty:
            break
    assert emitted_signals[0] == "fileLoaded"
    assert "positionChanged" in emitted_signals
    assert "stateChanged" in emitted_signals
    assert "coreIdleChanged" in emitted_signals
    assert core.is_core_idle() is True


def test_stop_playback_resets_progress_bar_and_blocks_late_signals(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = tmp_path / "stop.mp4"
    video.write_bytes(b"fake")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        layout.set_file(str(video), is_audio=False)
        fake_mgr._playing = True
        fake_mgr._core_idle = False
        fake_mgr._duration = 40.0
        fake_mgr._position = 20.0
        fake_mgr.fileLoaded.emit(str(video))
        assert layout._player_bar._progress == pytest.approx(0.5)

        layout.stop_playback()
        assert layout._media_ready is False
        assert layout._player_bar._progress == 0.0
        assert layout._player_bar._time_current.text() == "00:00"
        assert layout._player_bar._time_total.text() == "00:00"
        assert not layout._player_bar._smooth_timer.isActive()

        # 停止后迟到的位置/状态信号不得再次驱动进度条
        fake_mgr.positionChanged.emit(21.0, 40.0)
        fake_mgr.stateChanged.emit(MPVState(is_initialized=True, is_playing=True))
        layout._heartbeat_sync()
        assert layout._player_bar._progress == 0.0
        assert not layout._player_bar._smooth_timer.isActive()
    finally:
        layout.cleanup()
        layout.close()


# ── 真实 libmpv 端到端集成测试 ───────────────────────────────────────


_SAMPLE_MP4 = Path(__file__).resolve().parents[4] / "fixtures" / "media" / "sample_h264.mp4"
_SAMPLE_WEBM = Path(__file__).resolve().parents[4] / "fixtures" / "media" / "sample_vp9.webm"


@pytest.mark.skipif(
    not ((native_bin_dir() / "libmpv-2.dll").is_file() and _SAMPLE_MP4.is_file() and _SAMPLE_WEBM.is_file()),
    reason="需要 libmpv-2.dll 与媒体测试样例",
)
def test_real_mpv_cold_start_and_switch_have_no_premature_progress_or_jump(qapp) -> None:
    """实机 libmpv：冷启动与切换视频期间不得在加载动画结束前推进，也不得回跳。"""
    if qapp.platformName().strip().lower() in ("offscreen", "minimal"):
        pytest.skip("offscreen 平台无真实原生 HWND，libmpv wid 嵌入需在真实 Windows 平台执行")

    from sopeek.core.managers.mpv_manager import MPVManager

    # 保证干净的单例状态
    MPVManager._instance = None
    layout = VideoPlayerLayout()
    layout.resize(480, 320)
    layout.show()

    bar = layout._player_bar
    violations: List[str] = []
    loaded_files: List[str] = []

    orig_tick = bar._on_smooth_tick

    def _checked_tick() -> None:
        before = bar._progress
        orig_tick()
        after = bar._progress
        if abs(after - before) > 1e-5:
            if not layout._media_ready:
                violations.append(f"加载期间滑块抢跑: {before:.4f} -> {after:.4f}")
            elif after < before - 0.02 and before < 0.85:
                violations.append(f"播放期间滑块异常回跳: {before:.4f} -> {after:.4f}")

    bar._on_smooth_tick = _checked_tick  # type: ignore[method-assign]
    layout._mpv_manager.fileLoaded.connect(lambda p: loaded_files.append(p))

    try:
        assert layout.set_file(str(_SAMPLE_MP4), is_audio=False) is True
        deadline = time.monotonic() + 5.0
        while len(loaded_files) < 1 and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert len(loaded_files) >= 1, "首个视频未在超时内完成加载"

        # 播放约 0.45s，确认进度正常前进
        wait_until = time.monotonic() + 0.45
        while time.monotonic() < wait_until:
            qapp.processEvents()
            time.sleep(0.01)
        assert bar._progress > 0.05

        # 切换到第二个视频：加载期间必须归零且不抢跑
        assert layout.set_file(str(_SAMPLE_WEBM), is_audio=False) is True
        assert bar._progress == 0.0
        assert not bar._smooth_timer.isActive()

        deadline = time.monotonic() + 5.0
        while len(loaded_files) < 2 and time.monotonic() < deadline:
            qapp.processEvents()
            time.sleep(0.01)
        assert len(loaded_files) >= 2, "第二个视频未在超时内完成加载"

        wait_until = time.monotonic() + 0.35
        while time.monotonic() < wait_until:
            qapp.processEvents()
            time.sleep(0.01)
        assert bar._progress > 0.03
        assert violations == [], f"检测到进度同步违规: {violations}"
    finally:
        layout._suppress_hide_stop = True
        layout.cleanup()
        if layout._mpv_manager is not None:
            layout._mpv_manager.close(async_mode=False)
        MPVManager._instance = None
        layout.close()
