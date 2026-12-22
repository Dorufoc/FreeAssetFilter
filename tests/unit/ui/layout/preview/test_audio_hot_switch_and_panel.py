"""Unit tests for audio hot-switch, spring-coordinated music panel, and smooth fluid transition."""

from __future__ import annotations

from pathlib import Path
from typing import Any, List

import pytest
from PySide6.QtCore import QBuffer, QIODevice, QObject, Signal
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QWidget

from sopeek.ui.components.styled_fluid_background import StyledFluidBackground
from sopeek.ui.components.styled_music_info_panel import (
    StyledMusicInfoPanel,
    _CriticallyDampedSpring,
    _bake_rounded_cover,
    _wrap_elided_lines,
)
from sopeek.ui.layout.preview import video_player_layout as vpl
from sopeek.ui.layout.preview.video_player_layout import VideoPlayerLayout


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

    def set_loop(self, _loop: str, component_id: str = "") -> bool:
        return True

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


def _make_layout(monkeypatch: pytest.MonkeyPatch, fake_mgr: _FakeMPVManager) -> VideoPlayerLayout:
    monkeypatch.setattr(vpl, "MPVManager", lambda: fake_mgr)
    monkeypatch.setattr(vpl._MediaLoadTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._MediaTracksTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._AudioMetadataTask, "start", lambda self: None)
    monkeypatch.setattr(vpl._SpectrumPrepareTask, "start", lambda self: None)
    layout = VideoPlayerLayout()
    layout.resize(640, 400)
    layout.show()
    return layout


def _png_bytes(w: int, h: int, color: QColor) -> bytes:
    img = QImage(w, h, QImage.Format.Format_RGBA8888)
    img.fill(color)
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


# ── 1. 音频热切换不闪回加载动画 ────────────────────────────────────────


def test_audio_hot_switch_stays_on_audio_surface_without_loading_flash(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    song_a = tmp_path / "a.mp3"
    song_b = tmp_path / "b.mp3"
    song_c = tmp_path / "c.mp3"
    for p in (song_a, song_b, song_c):
        p.write_bytes(b"fake-mp3")

    fake_mgr = _FakeMPVManager()
    layout = _make_layout(monkeypatch, fake_mgr)
    try:
        # 1) 冷启动 A：进入加载遮罩页
        assert layout.set_file(str(song_a), is_audio=True) is True
        assert layout._stack.currentIndex() == 1
        assert layout._loading_spinner.isVisible() is True
        assert layout._audio_hot_switching is False

        # A 加载完成 → 进入音频表面
        fake_mgr.fileLoaded.emit(str(song_a))
        assert layout._media_ready is True
        assert layout._stack.currentIndex() == layout._audio_surface_index
        assert layout._loading_spinner.isVisible() is False

        # 2) 热切换 A → B：绝不回到加载动画页，也不清空旧封面背景
        clear_called = False
        orig_clear = layout._cover_background.clear

        def _spy_clear() -> None:
            nonlocal clear_called
            clear_called = True
            orig_clear()

        monkeypatch.setattr(layout._cover_background, "clear", _spy_clear)

        assert layout.set_file(str(song_b), is_audio=True) is True
        assert layout._audio_hot_switching is True
        assert layout._stack.currentIndex() == layout._audio_surface_index
        assert layout._loading_spinner.isVisible() is False
        assert clear_called is False
        # 进度条仍受保护（禁止未就绪前抢跑）
        assert layout._media_ready is False

        # 3) 连续快速热切换 B → C（B 尚未 FILE_LOADED）：依然平静停留在音频表面
        assert layout.set_file(str(song_c), is_audio=True) is True
        assert layout._audio_hot_switching is True
        assert layout._stack.currentIndex() == layout._audio_surface_index
        assert layout._loading_spinner.isVisible() is False

        # C 加载完成 → 复位热切换标志
        fake_mgr.fileLoaded.emit(str(song_c))
        assert layout._media_ready is True
        assert layout._audio_hot_switching is False
        assert layout._stack.currentIndex() == layout._audio_surface_index

        # 4) 热切换遇到损坏文件失败 → 退出热切换并提示错误页
        assert layout.set_file(str(song_b), is_audio=True) is True
        layout._on_media_load_done(layout._media_load_token, False, "音频解码失败")
        assert layout._audio_hot_switching is False
        assert layout._stack.currentIndex() == 1
    finally:
        layout.cleanup()
        layout.close()


def test_audio_metadata_task_downscales_large_cover_off_ui_thread(
    qapp, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    song = tmp_path / "NoTagTrack.mp3"
    song.write_bytes(b"fake-mp3")
    big_cover = _png_bytes(1600, 1200, QColor(45, 125, 210))

    class _FakeMetaService:
        def initialize(self) -> None:
            pass

        def dispose(self) -> None:
            pass

        def extract_audio_metadata(self, _path: str) -> dict:
            return {
                "title": "",
                "artist": "Tester",
                "album": "Big Cover Album",
                "cover_data": big_cover,
            }

    monkeypatch.setattr(vpl, "MediaMetadataService", _FakeMetaService)

    captured: list[tuple[int, dict]] = []
    task = vpl._AudioMetadataTask(str(song), token=7, animate=True)
    task.done.connect(lambda tok, res: captured.append((tok, res)))
    task.run()

    assert len(captured) == 1
    tok, res = captured[0]
    assert tok == 7
    assert res["animate"] is True
    assert res["title"] == "NoTagTrack"  # 无标签时用文件名兜底
    assert res["album"] == "Big Cover Album"
    assert len(res["palette"]) == 5
    cover_img = res["cover_image"]
    assert isinstance(cover_img, QImage) and not cover_img.isNull()
    assert max(cover_img.width(), cover_img.height()) <= vpl._AudioMetadataTask._MAX_COVER_EDGE_PX


# ── 2. 流体背景平滑调色板过渡 ──────────────────────────────────────────


def test_fluid_background_smooth_palette_crossfade(qapp) -> None:
    class _SpyGPU:
        def __init__(self) -> None:
            self.last_palette: list[QColor] = []

        def is_ready(self) -> bool:
            return True

        def update_uniforms(self, **kwargs: Any) -> None:
            self.last_palette = list(kwargs.get("palette", []))

        def update(self) -> None:
            pass

    bg = StyledFluidBackground()
    bg.resize(320, 200)
    bg.show()
    spy = _SpyGPU()
    bg._loaded = True
    bg._renderer = "gpu"
    bg._gpu_widget = spy  # type: ignore[assignment]
    bg._time_state = bg._create_time_state()

    red_pal = [QColor(200, 40, 40)] * 5
    blue_pal = [QColor(40, 80, 220)] * 5

    # 冷启动直接就位
    bg.set_custom_colors(red_pal, animate=False)
    assert bg._transition_from is None
    assert bg._display_palette()[0] == QColor(200, 40, 40)

    # 热切歌触发平滑过渡
    bg.set_custom_colors(blue_pal, animate=True)
    assert bg._transition_from is not None
    assert bg.colors()[0] == QColor(40, 80, 220)  # colors() 始终返回目标调色板

    # 中途（t=0.40s，50%）应为平滑中间色，既非纯红也非纯蓝
    bg._transition_elapsed = 0.40
    mid = bg._display_palette()[0]
    assert 60 < mid.red() < 180
    assert 60 < mid.blue() < 200

    # 过渡完成后精准收敛到目标调色板并释放过渡状态
    bg._transition_elapsed = 0.85
    end = bg._display_palette()[0]
    assert end == QColor(40, 80, 220)
    assert bg._transition_from is None

    bg._gpu_widget = None
    bg.unload()


# ── 3. StyledMusicInfoPanel 临界阻尼弹簧布局联动 ───────────────────────


def test_critically_damped_spring_converges_monotonically_without_overshoot() -> None:
    spring = _CriticallyDampedSpring(initial=100.0, response_s=0.45)
    spring.set_target(20.0)
    prev = spring.value
    for _ in range(90):
        val = spring.step(0.016)
        assert val <= prev + 1e-6  # 单调平滑递减
        assert val >= 20.0 - 1e-3  # 零过冲
        prev = val
    assert spring.is_settled()
    assert spring.value == pytest.approx(20.0)


def test_music_info_panel_spring_slides_smoothly_on_title_length_change(qapp) -> None:
    host = QWidget()
    host.resize(640, 400)
    panel = StyledMusicInfoPanel(host)
    host.show()

    pm_a = QPixmap(128, 128)
    pm_a.fill(QColor(180, 40, 50))
    pm_b = QPixmap(128, 128)
    pm_b.fill(QColor(40, 120, 200))

    # 首次展示短歌名（直接对齐，无滑入）
    panel.set_track_info("紅蓮華", "LiSA", "", pm_a, animate=False)
    initial_size = panel.size()
    short_cx = panel._spring_cover_x.value

    # 切到超长歌名：面板外框尺寸不动（零父布局重排），封面目标向左移动且当前坐标不瞬移
    panel.set_track_info(
        "オン・ザ・フロントライン — Extended Symphony Version",
        "ヒトリエ",
        "HOWLS",
        pm_b,
        animate=True,
    )
    assert panel.size() == initial_size
    long_target_cx = panel._spring_cover_x.target
    assert long_target_cx < short_cx - 25.0
    # 切换瞬间封面仍在旧位置，绝不突然跳变
    assert panel._spring_cover_x.value == pytest.approx(short_cx)

    # 逐步推进动画，封面单调丝滑滑向新坐标并最终自动停表
    base_wall = panel._transition_start
    positions: list[float] = [panel._spring_cover_x.value]
    for step in range(1, 80):
        panel._advance_animations(0.016, now=base_wall + step * 0.016)
        positions.append(panel._spring_cover_x.value)

    assert positions[10] < short_cx - 5.0
    assert positions[10] > long_target_cx + 5.0
    assert positions[-1] == pytest.approx(long_target_cx, abs=0.2)
    assert panel._tick_active is False  # 收敛后自动注销心跳，静止零 CPU

    host.close()


def test_music_info_panel_adapts_portrait_on_narrow_host(qapp) -> None:
    from PySide6.QtCore import QCoreApplication

    host = QWidget()
    host.resize(240, 460)
    panel = StyledMusicInfoPanel(host)
    host.show()
    QCoreApplication.processEvents()
    assert panel._portrait is True

    host.resize(680, 420)
    QCoreApplication.processEvents()
    assert panel._portrait is False
    host.close()


def test_wrap_elided_lines_respects_max_lines(qapp) -> None:
    panel = StyledMusicInfoPanel()
    fm = panel.fontMetrics()
    lines = _wrap_elided_lines(
        "This is a very long song title that should gracefully wrap onto at most two lines with ellipsis",
        fm,
        max_width=140,
        max_lines=2,
    )
    assert len(lines) == 2
    assert fm.horizontalAdvance(lines[0]) <= 140
    assert fm.horizontalAdvance(lines[1]) <= 140
    panel.close()


@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
def test_bake_rounded_cover_fills_full_area_with_hidpi_source(qapp, dpr: float) -> None:
    """带 DPR>1 的源图（如 SVG 占位图）烘焙后必须完整覆盖整个封面卡片区域。"""
    cover_px = 140
    phys = int(round(cover_px * dpr))

    src = QPixmap(phys, phys)
    src.fill(QColor(30, 110, 230, 255))
    src.setDevicePixelRatio(dpr)

    baked = _bake_rounded_cover(src, cover_px, dpr, radius_logical=12.0, is_dark=True)
    assert baked.width() == phys
    assert baked.height() == phys
    assert baked.devicePixelRatio() == pytest.approx(dpr)

    img = baked.toImage()
    # 检查中心与右下象限（过去 DPR>1 时右下角会留白透明）
    for rx, ry in [(0.5, 0.5), (0.8, 0.8), (0.85, 0.2), (0.2, 0.85)]:
        px = int(phys * rx)
        py = int(phys * ry)
        assert img.pixelColor(px, py).alpha() == 255


@pytest.mark.parametrize("dpr", [1.0, 1.5, 2.0])
def test_music_info_panel_placeholder_fills_cover_at_hidpi(
    qapp, monkeypatch: pytest.MonkeyPatch, dpr: float
) -> None:
    """无封面音频在任意 DPI 下加载默认 SVG 占位图：不重复放大，且铺满整个封面区域。"""
    host = QWidget()
    host.resize(640, 400)
    panel = StyledMusicInfoPanel(host)
    monkeypatch.setattr(panel, "devicePixelRatioF", lambda: dpr)

    panel._load_placeholder()
    panel.set_placeholder()

    expected_phys = int(round(panel._cover_px * dpr))
    assert panel._placeholder_pixmap.width() == expected_phys
    assert panel._placeholder_pixmap.height() == expected_phys

    baked = panel._baked_cover
    assert baked is not None and not baked.isNull()
    assert baked.width() == expected_phys
    assert baked.height() == expected_phys

    img = baked.toImage()
    for rx, ry in [(0.5, 0.5), (0.8, 0.8), (0.85, 0.2), (0.2, 0.85)]:
        px = int(expected_phys * rx)
        py = int(expected_phys * ry)
        assert img.pixelColor(px, py).alpha() == 255

    host.close()
