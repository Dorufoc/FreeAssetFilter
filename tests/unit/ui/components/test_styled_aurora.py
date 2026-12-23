"""Unit tests for StyledAuroraBackground, _AuroraGPUShaderWidget and _SpectrumSmoother."""

from __future__ import annotations

import os
import struct

import numpy as np
import pytest
from PySide6.QtGui import QColor, QShader

from sopeek._paths import shaders_dir
from sopeek.ui.components._styled_aurora_gpu import (
    _AuroraGPUShaderWidget,
    _QSB_FRAG_NAME,
    _QSB_VERT_NAME,
)
from sopeek.ui.components.styled_aurora_background import (
    StyledAuroraBackground,
    _SpectrumSmoother,
)


def test_aurora_qsb_shaders_exist_and_deserialize() -> None:
    """编译后的 .qsb 着色器存在、可反序列化，且内嵌预编译 DXBC（避免运行期 D3DCompile 卡死）。"""
    from PySide6.QtGui import QShaderKey

    from sopeek.ui.components._styled_fluid_gpu import (
        _QSB_FRAG_NAME as _FLUID_FRAG_NAME,
        _QSB_VERT_NAME as _FLUID_VERT_NAME,
    )

    for name in (_QSB_VERT_NAME, _QSB_FRAG_NAME, _FLUID_VERT_NAME, _FLUID_FRAG_NAME):
        path = shaders_dir() / name
        assert path.is_file(), f"缺少着色器产物: {path}"
        shader = QShader.fromSerialized(path.read_bytes())
        assert shader.isValid(), f"着色器反序列化失败: {path}"
        sources = {k.source() for k in shader.availableShaders()}
        assert QShader.Source.DxbcShader in sources, (
            f"{name} 缺少预编译 DXBC 字节码，请使用 pyside6-qsb --hlsl 50 -c 重新编译"
        )


def test_aurora_uniform_packing_matches_std140_size(qapp) -> None:
    """std140 uniform block 打包长度必须精确为 208 字节（52 floats）。"""
    widget = _AuroraGPUShaderWidget()
    try:
        palette = [
            QColor("#112233"),
            QColor("#445566"),
            QColor("#778899"),
            QColor("#0a0b0c"),
            QColor("#aabbcc"),
        ]
        spectrum = [i / 15.0 for i in range(16)]
        widget.update_uniforms(
            time=12.5,
            noise_offset=(0.25, -0.5),
            flow_phase=3.75,
            activity=0.8,
            overlay_color=QColor(0, 0, 0, 64),
            audio_metrics=(0.6, 0.4, 0.2, 0.5),
            palette=palette,
            spectrum=spectrum,
        )
        raw = widget._pack_uniforms(1920, 1080)
        assert len(raw) == _AuroraGPUShaderWidget._UNIFORM_BLOCK_SIZE == 208
        floats = struct.unpack("52f", raw)
        assert floats[0] == pytest.approx(1920.0)
        assert floats[1] == pytest.approx(1080.0)
        assert floats[2] == pytest.approx(12.5)
        assert floats[6] == pytest.approx(3.75)
        assert floats[7] == pytest.approx(0.8)
        assert floats[12:16] == pytest.approx((0.6, 0.4, 0.2, 0.5))
        assert floats[36:52] == pytest.approx(spectrum, abs=1e-5)
    finally:
        widget.deleteLater()


def test_spectrum_smoother_downsamples_and_decays() -> None:
    """64 频段正确聚合并在无输入时平滑衰减回 0。"""
    smoother = _SpectrumSmoother()
    frame = np.zeros(64, dtype=np.float32)
    frame[0:16] = 0.85   # 低频能量强
    frame[16:44] = 0.55  # 中频适中
    frame[44:64] = 0.35  # 高频较轻

    bins, metrics, activity = smoother.update(frame, dt=0.05)
    assert len(bins) == 16
    bass, mid, treble, pulse = metrics
    assert bass > mid > treble > 0.0
    assert pulse > 0.0
    assert activity > 0.0

    # 连续暂停（None）时平滑回落
    for _ in range(40):
        bins, metrics, activity = smoother.update(None, dt=0.05)
    assert max(bins) < 0.02
    assert max(metrics) < 0.02
    assert activity < 0.02


def test_styled_aurora_background_palette_and_cpu_lifecycle(qapp, monkeypatch) -> None:
    """验证调色板接口、频谱回调注入及 CPU 降级路径的完整生命周期。"""
    monkeypatch.setenv("SPK_FORCE_FLUID_CPU", "1")
    bg = StyledAuroraBackground()
    bg.resize(320, 180)

    custom = [
        QColor("#2255ff"),
        QColor("#33ddaa"),
        QColor("#ff99dd"),
        QColor("#0a0e1a"),
        QColor("#6688cc"),
    ]
    bg.set_custom_colors(custom, animate=False)
    assert [c.name() for c in bg.colors()] == [c.name() for c in custom]

    # 2 色输入扩展为 5 色
    bg.set_custom_colors([QColor("#112233"), QColor("#ccddeeff")], animate=False)
    assert len(bg.colors()) == 5

    # 非法输入回退主题强调色
    bg.set_custom_colors([], animate=False)
    assert len(bg.colors()) == 5

    called = {"count": 0}

    def _provider():
        called["count"] += 1
        return np.full(64, 0.5, dtype=np.float32)

    bg.set_spectrum_provider(_provider)
    bg.load()
    assert bg.renderer() == "cpu"
    assert bg._static_pixmap is not None and not bg._static_pixmap.isNull()

    bg.suspend()
    assert bg._suspended is True
    bg.resume(force=True)
    assert bg._suspended is False
    bg.unload()
    assert bg.renderer() is None


def test_settings_and_previewer_accept_aurora_effect(qapp) -> None:
    """设置页与预览器宿主均正确识别 aurora 背景效果并保持非法值回退 fluid。"""
    from sopeek.ui.layout.settings_layout import AppearanceSettingsPage
    from sopeek.ui.layout.unified_previewer_layout import UnifiedPreviewerLayout

    assert "aurora" in AppearanceSettingsPage.AUDIO_EFFECT_MODES
    assert AppearanceSettingsPage.AUDIO_EFFECT_INDEX["aurora"] == 1
    assert AppearanceSettingsPage.AUDIO_EFFECT_LABELS[1] == "极光"

    host = UnifiedPreviewerLayout()
    try:
        host.set_audio_background_effect("aurora")
        assert host._audio_background_effect == "aurora"
        host.set_audio_background_effect("cover")
        assert host._audio_background_effect == "cover"
        host.set_audio_background_effect("invalid_mode")
        assert host._audio_background_effect == "fluid"
    finally:
        host.deleteLater()


def test_aurora_and_fluid_cpu_static_renderers_produce_rich_frames(qapp) -> None:
    """极光与流体 CPU 降级渲染器均能产出与目标尺寸一致、色彩丰富的静态图。"""
    from sopeek.ui.components._styled_aurora_cpu import render_aurora_static_frame
    from sopeek.ui.components._styled_fluid_cpu import render_static_frame

    palette = [
        QColor("#2060ff"),
        QColor("#18d8a8"),
        QColor("#ff90e0"),
        QColor("#0a1024"),
        QColor("#6050c0"),
    ]
    overlay = QColor(0, 0, 0, 56)

    aurora_pm = render_aurora_static_frame(
        240, 160, palette, time=2.5, flow_phase=1.2, overlay_color=overlay
    )
    assert not aurora_pm.isNull()
    assert aurora_pm.width() == 240 and aurora_pm.height() == 160

    fluid_pm = render_static_frame(
        240, 160, palette, noise_seed=0, time=2.5, overlay_color=overlay
    )
    assert not fluid_pm.isNull()
    assert fluid_pm.width() == 240 and fluid_pm.height() == 160

    # 验证两张图视觉有明显差异（极光不再误用流体图）
    a_img = aurora_pm.toImage()
    f_img = fluid_pm.toImage()
    diff_pixels = sum(
        1
        for x in range(0, 240, 20)
        for y in range(0, 160, 20)
        if a_img.pixel(x, y) != f_img.pixel(x, y)
    )
    assert diff_pixels > 20


def test_freeze_frame_suspend_captures_gpu_frame_and_preserves_phase(
    qapp, monkeypatch
) -> None:
    """失焦冻结直接抽取 GPU 当前帧、不拉起 CPU 重绘，且保留动画相位；最小化时彻底释放。"""
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QWidget

    from sopeek.ui.components.styled_fluid_background import StyledFluidBackground

    class _FakeGPUWidget(QWidget):
        def __init__(self, color: QColor, parent=None) -> None:
            super().__init__(parent)
            self._color = color

        def is_ready(self) -> bool:
            return True

        def grabFramebuffer(self) -> QImage:
            img = QImage(32, 24, QImage.Format.Format_RGBA8888)
            img.fill(self._color)
            return img

        def update_uniforms(self, **kwargs) -> None:
            pass

    # 1) 测试极光背景失焦冻结 + 相位保持
    aurora = StyledAuroraBackground()
    aurora.resize(160, 100)
    aurora.show()
    aurora._loaded = True
    aurora._renderer = "gpu"
    aurora._time = 7.5
    aurora._flow_phase = 3.25
    aurora._gpu_widget = _FakeGPUWidget(QColor(12, 34, 56, 255), aurora)

    bake_called = {"count": 0}
    orig_bake = aurora._bake_static_frame

    def _spy_bake() -> None:
        bake_called["count"] += 1
        orig_bake()

    monkeypatch.setattr(aurora, "_bake_static_frame", _spy_bake)
    aurora.suspend(freeze_frame=True)
    assert bake_called["count"] == 0, "失焦冻结不应拉起 CPU 静态烘焙"
    assert aurora._gpu_widget is None
    assert aurora._frozen_pixmap is not None and not aurora._frozen_pixmap.isNull()
    assert aurora._frozen_pixmap.toImage().pixelColor(0, 0) == QColor(12, 34, 56, 255)
    assert aurora._time == pytest.approx(7.5)
    assert aurora._flow_phase == pytest.approx(3.25)

    # 先失焦冻结、随后最小化：suspend_all(freeze_frame=False) 应清掉静帧彻底释放
    StyledAuroraBackground.suspend_all(freeze_frame=False)
    assert aurora._frozen_pixmap is None
    aurora.unload()

    # 2) 测试流体背景失焦冻结 + _time_state 相位保持（resume 后不归零）
    fluid = StyledFluidBackground()
    fluid.resize(160, 100)
    fluid.show()
    fluid._loaded = True
    fluid._renderer = "gpu"
    fluid._time_state = fluid._advance_time_state(fluid._create_time_state(), 0.2)
    saved_time = fluid._time_state.time
    fluid._gpu_widget = _FakeGPUWidget(QColor(65, 43, 21, 255), fluid)

    fluid.suspend(freeze_frame=True)
    assert fluid._gpu_widget is None
    assert fluid._frozen_pixmap is not None and not fluid._frozen_pixmap.isNull()
    assert fluid._frozen_pixmap.toImage().pixelColor(0, 0) == QColor(65, 43, 21, 255)
    assert fluid._time_state is not None and fluid._time_state.time == pytest.approx(
        saved_time
    )

    # 验证 _start_animation 不会把 _time_state 重置回 0
    fluid._start_animation()
    assert fluid._time_state.time == pytest.approx(saved_time)
    fluid._stop_animation()
    fluid.unload()


def test_dynamic_background_fps_throttling_and_static_mode(qapp, monkeypatch) -> None:
    """验证动态背景帧率选项（限速节流 + 静止模式）在流体与极光上均生效。"""
    from PySide6.QtWidgets import QWidget

    from sopeek.ui.components.styled_fluid_background import StyledFluidBackground
    from sopeek.ui.layout.settings_layout import AppearanceSettingsPage
    from sopeek.ui.layout.unified_previewer_layout import UnifiedPreviewerLayout

    # 1) 验证设置页下拉选项文案与顺序完全符合要求
    assert AppearanceSettingsPage.AUDIO_FPS_LABELS == (
        "跟随屏幕刷新率",
        "120FPS",
        "60FPS",
        "45FPS",
        "30FPS",
        "15FPS",
        "静止",
    )
    assert AppearanceSettingsPage.AUDIO_FPS_MODES == (
        "auto",
        "120",
        "60",
        "45",
        "30",
        "15",
        "static",
    )

    # 2) 验证预览器宿主接受所有合法帧率并拒绝非法值
    host = UnifiedPreviewerLayout()
    try:
        for mode in ("120", "60", "45", "30", "15", "static", "auto"):
            host.set_audio_background_fps(mode)
            assert host._audio_background_fps == mode
        host.set_audio_background_fps("999")
        assert host._audio_background_fps == "auto"
    finally:
        host.deleteLater()

    # 3) 验证 30FPS 节流与静止模式
    class _SpyGPUWidget(QWidget):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.uploads = 0

        def is_ready(self) -> bool:
            return True

        def update_uniforms(self, **kwargs) -> None:
            self.uploads += 1

    fake_clock = {"t": 100.0}
    monkeypatch.setattr(
        "sopeek.ui.components.styled_aurora_background.time.monotonic",
        lambda: fake_clock["t"],
    )
    monkeypatch.setattr(
        "sopeek.ui.components.styled_fluid_background.time.monotonic",
        lambda: fake_clock["t"],
    )

    for cls in (StyledAuroraBackground, StyledFluidBackground):
        bg = cls()
        bg.resize(160, 100)
        bg.show()
        bg._loaded = True
        bg._renderer = "gpu"
        spy = _SpyGPUWidget(bg)
        bg._gpu_widget = spy
        if hasattr(bg, "_time_state"):
            bg._time_state = bg._create_time_state()

        bg.set_target_fps("30")
        assert bg.target_fps_mode() == "30"
        bg._last_tick_wall = fake_clock["t"]
        uploads_before = spy.uploads

        # 间隔仅 10ms（< 33.3ms * 0.96）：应被节流跳过
        fake_clock["t"] += 0.010
        bg._on_tick()
        assert spy.uploads == uploads_before

        # 累计 35ms（>= 33.3ms）：应渲染一帧
        fake_clock["t"] += 0.025
        bg._on_tick()
        assert spy.uploads == uploads_before + 1

        # 切换为静止模式：不再响应 tick
        bg.set_target_fps("static")
        assert bg.target_fps_mode() == "static"
        uploads_static = spy.uploads
        fake_clock["t"] += 0.100
        bg._on_tick()
        assert spy.uploads == uploads_static

        bg.unload()


def test_static_mode_switches_palette_immediately_and_gpu_pending_does_not_block_cpu(
    qapp, monkeypatch
) -> None:
    """回归：静止模式切歌必须立即切换背景色；gpu_pending 启动期不得同步拉起 CPU 烘焙。"""
    from PySide6.QtWidgets import QWidget

    from sopeek.ui.components.styled_fluid_background import StyledFluidBackground

    class _CapturePaletteGPU(QWidget):
        def __init__(self, parent=None) -> None:
            super().__init__(parent)
            self.last_palette: list[QColor] = []

        def is_ready(self) -> bool:
            return True

        def update_uniforms(self, **kwargs) -> None:
            pal = kwargs.get("palette")
            if pal is not None:
                self.last_palette = [QColor(c) for c in pal]

    old_pal = [
        QColor("#112233"),
        QColor("#223344"),
        QColor("#334455"),
        QColor("#0a0b0c"),
        QColor("#445566"),
    ]
    new_pal = [
        QColor("#ff3366"),
        QColor("#ffaa22"),
        QColor("#ffee44"),
        QColor("#220011"),
        QColor("#cc4488"),
    ]

    for cls in (StyledFluidBackground, StyledAuroraBackground):
        # 1) 静止模式下切歌（animate=True）应立即上传新配色，不能卡在旧配色过渡第 0 帧
        bg = cls()
        bg.resize(160, 100)
        bg.show()
        bg._loaded = True
        bg._renderer = "gpu"
        gpu = _CapturePaletteGPU(bg)
        bg._gpu_widget = gpu
        bg.set_custom_colors(old_pal, animate=False)
        bg.set_target_fps("static")

        bg.set_custom_colors(new_pal, animate=True)
        assert bg._transition_from is None
        assert len(gpu.last_palette) == 5
        # 新配色首色红色通道远高于旧配色（#ff3366 vs #112233）
        assert gpu.last_palette[0].red() > 200
        bg.unload()

        # 2) gpu_pending 阶段 load() 不得同步调用 _bake_static_frame() 阻塞 UI 线程
        bg2 = cls()
        bg2.resize(160, 100)
        bake_calls = {"n": 0}
        monkeypatch.setattr(
            bg2, "_choose_renderer", lambda: "gpu_pending"
        )
        monkeypatch.setattr(
            bg2, "_bake_static_frame", lambda: bake_calls.__setitem__("n", bake_calls["n"] + 1)
        )
        bg2.set_target_fps("static")
        bg2.load()
        assert bg2.renderer() == "gpu_pending"
        assert bake_calls["n"] == 0
        bg2.unload()


def test_fluid_blob_orbits_have_no_periodic_jumps(qapp) -> None:
    """回归：流体色团相位不得在回绕边界处因非整数 freq_y 产生单帧瞬移。"""
    import math

    from sopeek.ui.components.styled_fluid_background import StyledFluidBackground

    class _CaptureCentersGPU:
        def __init__(self) -> None:
            self.centers: list[tuple[float, float]] = []

        def update_uniforms(self, **kwargs) -> None:
            self.centers = list(kwargs.get("blob_centers", []))

    bg = StyledFluidBackground()
    gpu = _CaptureCentersGPU()
    bg._gpu_widget = gpu  # type: ignore[assignment]
    bg._palette = [QColor("#336699")] * 5
    state = bg._create_time_state()
    dt = 1.0 / 60.0
    prev: list[tuple[float, float]] | None = None
    max_step = 0.0

    # 覆盖全部 4 个旧回绕周期（19.2s / 20.8s / 22.7s / 25.6s）及二次回绕
    for _ in range(int(60 * 60)):
        state = bg._advance_time_state(state, dt)
        bg._time_state = state
        bg._sync_gpu_widget()
        if prev is not None:
            for (px, py), (cx, cy) in zip(prev, gpu.centers):
                step = math.hypot(cx - px, cy - py)
                if step > max_step:
                    max_step = step
        prev = gpu.centers

    # 修复前在 19.23s~25.65s 处会出现 0.17~0.31 的单帧瞬移；修复后 60fps 步长应 < 0.005
    assert max_step < 0.005, f"检测到色团轨道瞬移: max_step={max_step:.4f}"
    bg._gpu_widget = None
    bg.unload()


def test_dynamic_backgrounds_decelerate_on_pause_and_resume_smoothly(qapp) -> None:
    """播放→暂停时背景流速平滑减速到极慢漂移，恢复播放时平滑回到正常速度，相位绝不回跳。"""
    from sopeek.ui.components.styled_fluid_background import StyledFluidBackground

    for cls in (StyledAuroraBackground, StyledFluidBackground):
        bg = cls()
        assert bg.playback_speed_scale() == pytest.approx(1.0)

        # 暂停：单步平滑下降（不瞬跳）
        bg.set_playback_active(False)
        first_step = bg._step_speed_scale(0.05)
        scale_after_one = bg.playback_speed_scale()
        assert bg._PAUSED_SPEED_SCALE < scale_after_one < 1.0
        assert 0.0 < first_step < 0.05

        # 持续约 3 秒后收敛到 _PAUSED_SPEED_SCALE（极慢漂移）
        for _ in range(60):
            bg._step_speed_scale(0.05)
        assert bg.playback_speed_scale() == pytest.approx(bg._PAUSED_SPEED_SCALE, abs=1e-3)

        # 恢复播放：单步平滑回升，约 2 秒后回到 1.0
        bg.set_playback_active(True)
        bg._step_speed_scale(0.05)
        assert bg._PAUSED_SPEED_SCALE < bg.playback_speed_scale() < 1.0
        for _ in range(50):
            bg._step_speed_scale(0.05)
        assert bg.playback_speed_scale() == pytest.approx(1.0, abs=1e-3)

        bg.unload()


def test_dynamic_backgrounds_defer_gpu_rebuild_during_reparent(qapp) -> None:
    """全屏切换 reparent 期间：prepare_for_reparent 卸载 GPU 且 showEvent 不提前同步重建。"""
    from sopeek.ui.components.styled_fluid_background import StyledFluidBackground

    for cls in (StyledAuroraBackground, StyledFluidBackground):
        bg = cls()
        bg.resize(240, 160)
        bg._loaded = True
        bg._renderer = "gpu"
        bg._palette = [QColor("#204080")] * 5

        bg.prepare_for_reparent()
        assert bg._reparent_defer_resume is True
        assert bg._suspended is True
        assert bg._gpu_widget is None
        assert bg.renderer() is None

        # 模拟 showFullScreen() 期间触发 showEvent：不得同步恢复/重建 GPU
        bg.show()
        assert bg._reparent_defer_resume is True
        assert bg._suspended is True
        assert bg._gpu_widget is None

        # 模拟 MainWindow ActivationChange 触发 resume_all()：同样不得抢跑绕过过渡态
        cls.resume_all()
        assert bg._reparent_defer_resume is True
        assert bg._suspended is True
        assert bg._gpu_widget is None

        # 迁移完成后显式恢复：标志清除并触发重建流程
        bg.resume_after_reparent(fade_in=True)
        assert bg._reparent_defer_resume is False
        assert bg._suspended is False
        bg.unload()
