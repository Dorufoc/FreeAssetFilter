"""音频初次起播流畅度、错峰淡入背景与按需低优频谱调度的单元测试。"""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, List
from unittest.mock import MagicMock

import numpy as np
import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor
from PySide6.QtWidgets import QWidget

from sopeek.core.managers.mpv_manager import MPVManager
from sopeek.services.music_spectrum_service import (
    FFT_SIZE,
    MusicSpectrumService,
    SpectrumCancelled,
    compute_file_hash,
)
from sopeek.ui.components.styled_aurora_background import StyledAuroraBackground
from sopeek.ui.components.styled_fluid_background import StyledFluidBackground
from sopeek.ui.layout.preview import video_player_layout as vpl
from sopeek.ui.layout.preview.video_player_layout import VideoPlayerLayout

pytestmark = pytest.mark.unit


class _FakeMPVManager(QObject):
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
        self._core_idle = False
        self._duration = 180.0
        self._position = 0.0
        self.set_loop_async_calls: List[str] = []
        self.set_loop_sync_calls: List[str] = []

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
        return True

    def play(self, component_id: str = "") -> bool:
        self._playing = True
        return True

    def pause(self, component_id: str = "") -> bool:
        self._paused = True
        return True

    def stop(self, component_id: str = "") -> bool:
        self._playing = False
        return True

    def seek(self, position: float, component_id: str = "") -> bool:
        self._position = float(position)
        return True

    def set_volume(self, _v: int, component_id: str = "") -> bool:
        return True

    def set_speed(self, _s: float, component_id: str = "") -> bool:
        return True

    def set_muted(self, _m: bool, component_id: str = "") -> bool:
        return True

    def set_loop(self, loop_mode: str, component_id: str = "") -> bool:
        self.set_loop_sync_calls.append(loop_mode)
        return True

    def set_loop_async(self, loop_mode: str, component_id: str = "") -> None:
        self.set_loop_async_calls.append(loop_mode)

    def get_duration(self) -> float:
        return self._duration

    def get_position(self) -> float:
        return self._position

    def get_volume(self) -> int:
        return 70

    def get_speed(self) -> float:
        return 1.0

    def is_playing(self) -> bool:
        return self._playing

    def is_paused(self) -> bool:
        return self._paused

    def is_muted(self) -> bool:
        return False

    def is_core_idle(self) -> bool:
        return self._core_idle

    def get_audio_tracks(self) -> list:
        return []

    def get_subtitle_tracks(self) -> list:
        return []


def _make_layout(
    monkeypatch: pytest.MonkeyPatch, fake_mgr: Any
) -> VideoPlayerLayout:
    monkeypatch.setattr(vpl, "MPVManager", lambda: fake_mgr)
    monkeypatch.setattr(vpl._MediaLoadTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._MediaTracksTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._AudioMetadataTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._SpectrumPrepareTask, "start", lambda self: None)
    layout = VideoPlayerLayout()
    layout.resize(640, 400)
    layout.show()
    return layout


# ── 1. 非阻塞 MPV 核心异步初始化 ────────────────────────────────────────


def test_cold_audio_uses_async_core_init_without_blocking_ui(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MPV 核心未就绪时，真实 MPVManager 走 initialize_async，绝不在 UI 线程阻塞。"""
    song_a = tmp_path / "a.mp3"
    song_b = tmp_path / "b.mp3"
    song_a.write_bytes(b"a")
    song_b.write_bytes(b"b")

    class _AsyncMPVManager(MPVManager):
        def __new__(cls, *args, **kwargs):
            return QObject.__new__(cls)

        def __init__(self) -> None:
            QObject.__init__(self)
            self._mpv_core = None
            self._operational = False
            self.sync_init_called = False
            self.async_callbacks: list = []

        def register_component(self, component_id: str, component_type: str) -> None:
            pass

        def unregister_component(self, component_id: str) -> None:
            pass

        def is_initialized(self) -> bool:
            return self._operational

        def is_core_operational(self) -> bool:
            return self._operational

        def initialize(self, **_kwargs: Any) -> bool:
            self.sync_init_called = True
            raise AssertionError("不得在 UI 线程调用同步 initialize()")

        def initialize_async(self, on_done, initial_window_id=None, timeout=10.0) -> None:
            self.async_callbacks.append(on_done)

        def stop(self, component_id: str = "") -> bool:
            return True

    launched: list[tuple[str, bool, int]] = []
    fake_real_mgr = _AsyncMPVManager()
    monkeypatch.setattr(vpl, "MPVManager", lambda: fake_real_mgr)
    monkeypatch.setattr(vpl._AudioMetadataTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._MediaTracksTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._SpectrumPrepareTask, "start", lambda self: None)
    monkeypatch.setattr(
        VideoPlayerLayout,
        "_launch_media_load_task",
        lambda self, fp, is_aud, tok: launched.append((fp, is_aud, tok)),
    )

    layout = VideoPlayerLayout()
    try:
        # 1) 首次打开 A：立即返回 True，发起异步初始化，未调用同步 initialize()
        assert layout.set_file(str(song_a), is_audio=True) is True
        assert fake_real_mgr.sync_init_called is False
        assert len(fake_real_mgr.async_callbacks) == 1
        assert launched == []

        # 2) 初始化尚未完成时用户切到 B：复用在途初始化、更新 pending 目标
        assert layout.set_file(str(song_b), is_audio=True) is True
        assert len(fake_real_mgr.async_callbacks) == 1

        # 3) 核心初始化完成：只加载最新的 B，绝不加载过期的 A
        fake_real_mgr._operational = True
        fake_real_mgr.async_callbacks[0](True)
        assert len(launched) == 1
        assert launched[0][0] == str(song_b)
        assert launched[0][1] is True
    finally:
        layout.cleanup()
        layout.close()


# ── 2. 错峰延迟加载 GPU 动态背景 + 渐进淡入 ──────────────────────────────


def test_audio_file_loaded_defers_gpu_background_and_uses_fade_in(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """音频 FILE_LOADED 时先立显封面文字与静态渐变，延迟后再以 fade_in=True 拉起 GPU 背景。"""
    song = tmp_path / "track.mp3"
    song.write_bytes(b"mp3")
    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    load_calls: list[dict] = []

    def _spy_fluid_load(*args, **kwargs) -> None:
        load_calls.append({"args": args, "kwargs": kwargs})

    monkeypatch.setattr(layout._fluid_background, "load", _spy_fluid_load)
    try:
        assert layout.set_file(str(song), is_audio=True) is True
        fake_mgr.fileLoaded.emit(str(song))

        # 起播瞬间：音频表面已可见、set_loop 走异步，但流体 GPU 尚未同步阻塞加载
        assert layout._stack.currentIndex() == layout._audio_surface_index
        assert fake_mgr.set_loop_async_calls == ["yes"]
        assert fake_mgr.set_loop_sync_calls == []
        assert layout._fluid_background_loaded is False
        assert load_calls == []
        assert layout._audio_bg_defer_timer.isActive() is True

        # 延迟到期：触发 load(fade_in=True)
        layout._audio_bg_defer_timer.stop()
        layout._on_deferred_audio_bg_timeout()
        assert layout._fluid_background_loaded is True
        assert len(load_calls) == 1
        assert load_calls[0]["kwargs"].get("fade_in") is True
    finally:
        layout.cleanup()
        layout.close()


def test_dynamic_backgrounds_fade_in_scrim_smoothly_reveals_and_hides(qapp) -> None:
    """流体与极光背景在 fade_in=True 就绪后通过纯 GPU overlay uniform 平滑淡入（零额外透明控件）。"""

    class _SpyGPU(QWidget):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.last_overlay: QColor | None = None

        def is_ready(self) -> bool:
            return True

        def update_uniforms(self, **kwargs) -> None:
            ov = kwargs.get("overlay_color")
            if isinstance(ov, QColor):
                self.last_overlay = QColor(ov)

    for cls in (StyledFluidBackground, StyledAuroraBackground):
        bg = cls()
        bg.resize(320, 200)
        bg.show()
        bg._loaded = True
        bg._renderer = "gpu"
        spy = _SpyGPU(bg)
        bg._gpu_widget = spy
        bg._palette = [QColor("#2040a0")] * 5

        bg._start_fade_in()
        assert bg._fade_in_active is True
        # 绝不创建/显示覆盖在 QRhiWidget 之上的全屏透明 QWidget（避免 CPU 软合成卡顿）
        assert bg._fade_scrim is None
        assert spy.last_overlay is not None
        assert spy.last_overlay.alpha() == 255

        # 推进到一半：overlay alpha 严格介于目标值与 255 之间
        bg._advance_fade_in(0.20)
        mid_ov = bg._gpu_overlay_color()
        target_ov = bg._overlay_color()
        assert bg._fade_in_active is True
        assert target_ov.alpha() < mid_ov.alpha() < 255

        # 推进超过总时长：淡入结束并精确回到目标压暗遮罩 alpha
        bg._advance_fade_in(0.40)
        assert bg._fade_in_active is False
        assert bg._gpu_overlay_color().alpha() == target_ov.alpha()

        bg.unload()


# ── 3. 频谱按需、延迟与低优先级 background 池调度 ────────────────────────


def test_spectrum_only_runs_for_aurora_and_defers_until_file_loaded(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """非极光模式绝不启动频谱；极光模式在 FILE_LOADED 后错峰延迟启动；切模式按需启停。"""
    song = tmp_path / "song.mp3"
    song.write_bytes(b"mp3")
    fake_mgr = _FakeMPVManager()
    started_paths: list[str] = []

    monkeypatch.setattr(vpl, "MPVManager", lambda: fake_mgr)
    monkeypatch.setattr(vpl._MediaLoadTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._MediaTracksTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._AudioMetadataTask, "start", lambda self: None)
    monkeypatch.setattr(
        vpl._SpectrumPrepareTask,
        "start",
        lambda self: started_paths.append(self._file_path),
    )

    layout = VideoPlayerLayout()
    layout.resize(640, 400)
    layout.show()
    try:
        # 1) fluid 模式：加载 + 起播均不触发频谱
        layout.set_audio_background_effect("fluid")
        layout.set_file(str(song), is_audio=True)
        fake_mgr.fileLoaded.emit(str(song))
        assert started_paths == []
        assert layout._spectrum_defer_timer.isActive() is False

        # 2) 播放中途切到 aurora：立即按需补启动频谱
        layout.set_audio_background_effect("aurora")
        assert started_paths == [str(song)]

        # 3) 切回 cover：取消并释放频谱
        layout.set_audio_background_effect("cover")
        assert layout._spectrum_task is None
        assert layout._spectrum_result is None

        # 4) aurora 模式下新打开音频：set_file 瞬间不抢跑，FILE_LOADED 后走延迟定时器
        layout.set_audio_background_effect("aurora")
        started_paths.clear()
        layout.set_file(str(song), is_audio=True)
        assert started_paths == []
        fake_mgr.fileLoaded.emit(str(song))
        assert started_paths == []
        assert layout._spectrum_defer_timer.isActive() is True

        # 延迟到期：正式启动频谱任务
        layout._spectrum_defer_timer.stop()
        layout._on_spectrum_defer_timeout()
        assert started_paths == [str(song)]
    finally:
        layout.cleanup()
        layout.close()


def test_spectrum_task_submits_to_low_priority_background_pool(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """频谱任务必须投递到 background 池且低优先级，避免饿死 interactive 交互池。"""
    calls: list[dict] = []

    def _spy_start(runnable, *, pool_name="interactive", priority=0):
        calls.append({"runnable": runnable, "pool_name": pool_name, "priority": priority})

    monkeypatch.setattr(vpl.thread_pools, "start", _spy_start)
    task = vpl._SpectrumPrepareTask("dummy.mp3", token=1)
    task.start()

    assert len(calls) == 1
    assert calls[0]["pool_name"] == "background"
    assert calls[0]["priority"] < 0


# ── 4. 频谱哈希与 STFT 取消检查 ──────────────────────────────────────────


def test_spectrum_hash_and_stft_respect_cancel_event(tmp_path: Path) -> None:
    """大文件哈希计算与 STFT 批处理在 cancel_event 置位时立即中止。"""
    sample = tmp_path / "big.bin"
    sample.write_bytes(b"\x01" * 8192)
    cancel = threading.Event()
    cancel.set()

    with pytest.raises(SpectrumCancelled):
        compute_file_hash(str(sample), chunk_size=1024, cancel_event=cancel)

    buf = np.zeros(FFT_SIZE * 2, dtype=np.float32)
    win = np.hanning(FFT_SIZE).astype(np.float32)
    weights = np.zeros((64, FFT_SIZE // 2 + 1), dtype=np.float32)
    with pytest.raises(SpectrumCancelled):
        MusicSpectrumService._analyze(buf, win, weights, 1.0, cancel_event=cancel)


# ── 5. MPVManager 纯音频切换跳过 0.5s GPU 管线排空等待 ────────────────────


def test_mpv_manager_skips_gpu_drain_wait_for_audio_to_audio(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """纯音频首次加载及纯音频之间热切换不触发 0.5s GPU 管线排空等待。"""
    mgr = MPVManager.__new__(MPVManager)
    mgr._mpv_core = MagicMock()
    mgr._mpv_core.load_file.return_value = True
    mgr._file_load_lock = threading.Lock()
    mgr._last_file_load_time = 0.0
    mgr._last_loaded_was_audio = False
    mgr._stop_event = threading.Event()
    mgr._gpu_drain_event = threading.Event()
    mgr._gpu_drain_event.set()
    mgr._gpu_drain_target = 0.0

    waits: list[float] = []
    orig_wait = mgr._gpu_drain_event.wait

    def _spy_wait(timeout=None):
        waits.append(timeout or 0.0)
        return orig_wait(timeout=0.0)

    monkeypatch.setattr(mgr._gpu_drain_event, "wait", _spy_wait)

    # 连续两次快速纯音频加载：均不等待 GPU drain
    assert mgr._do_load_file("a.mp3", is_audio=True) is True
    assert mgr._do_load_file("b.mp3", is_audio=True) is True
    assert waits == []

    # 紧接着加载视频（音频 → 视频）：触发 GPU drain 保护
    assert mgr._do_load_file("c.mp4", is_audio=False) is True
    assert len(waits) > 0
