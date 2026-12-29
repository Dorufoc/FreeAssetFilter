#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 2（图形渲染与核显 60/120/240Hz 优化）专项回归测试。"""

from __future__ import annotations

from PySide6.QtCore import QPoint, QSize
from PySide6.QtGui import QColor, QImage, QPixmap
from PySide6.QtWidgets import QWidget


def test_fluid_and_aurora_gpu_texture_cap_limits_igpu_load(qapp) -> None:
    """流体与极光 GPU 颜色缓冲长边应受 ≤720 / ≤960 上限约束，避免 2.5K/4K 满分辨率压垮核显。"""
    from sopeek.ui.components._styled_aurora_gpu import _AuroraGPUShaderWidget
    from sopeek.ui.components._styled_fluid_gpu import _FluidGPUShaderWidget

    fluid = _FluidGPUShaderWidget()
    aurora = _AuroraGPUShaderWidget()
    try:
        fluid.resize(2560, 1440)
        aurora.resize(2560, 1440)

        captured_fluid: list[QSize] = []
        captured_aurora: list[QSize] = []
        fluid.setFixedColorTextureSize = lambda s: captured_fluid.append(s)
        aurora.setFixedColorTextureSize = lambda s: captured_aurora.append(s)

        fluid._apply_texture_cap()
        aurora._apply_texture_cap()

        assert captured_fluid and max(captured_fluid[-1].width(), captured_fluid[-1].height()) <= 720
        assert captured_aurora and max(captured_aurora[-1].width(), captured_aurora[-1].height()) <= 960
    finally:
        fluid.deleteLater()
        aurora.deleteLater()


def test_player_bar_smooth_timer_uses_60hz_without_high_rate_lock(qapp) -> None:
    """播放条平滑定时器不应永久持有 240Hz 硬高刷令牌，且应以 60Hz 驱动。"""
    from sopeek.ui.components.styled_player_bar import StyledPlayerBar

    bar = StyledPlayerBar()
    try:
        assert bar._smooth_timer._hz == 60.0
        assert bar._smooth_timer._high_rate is False
    finally:
        bar.deleteLater()


def test_custom_background_xfade_caches_new_frame(qapp) -> None:
    """CustomImageBackgroundWidget 交叉过渡期间不应每帧重复分配新帧缓冲。"""
    from sopeek.ui.components.custom_background import CustomImageBackgroundWidget

    bg = CustomImageBackgroundWidget()
    bg.resize(200, 120)
    try:
        backdrop = QPixmap(200, 120)
        backdrop.fill(QColor(20, 20, 20))
        bg._start_xfade(backdrop)
        bg._xfade_t = 0.3

        render_calls = 0
        orig_render = bg._render_current_frame

        def _counting_render():
            nonlocal render_calls
            render_calls += 1
            return orig_render()

        bg._render_current_frame = _counting_render
        bg.grab()
        bg.grab()
        assert render_calls == 1
        bg._finish_xfade()
        assert bg._xfade_new_frame is None
    finally:
        bg.deleteLater()


def test_theme_transition_overlay_reveal_does_not_mutate_snapshot(qapp) -> None:
    """径向揭示改用 QPainterPath 差集裁剪，不修改只读快照位图。"""
    from sopeek.ui.components.theme_transition_overlay import _SnapshotTransitionOverlay

    parent = QWidget()
    parent.resize(120, 120)
    snap = QPixmap(120, 120)
    snap.fill(QColor(30, 40, 50))
    overlay = _SnapshotTransitionOverlay(parent, snap, 300)
    overlay.resize(120, 120)
    try:
        overlay._reveal_center = QPoint(60, 60)
        overlay._revealed_radius = 40.0
        before = snap.toImage().pixel(60, 60)
        overlay.grab()
        after = overlay._snapshot.toImage().pixel(60, 60)
        assert before == after
    finally:
        overlay.deleteLater()
        parent.deleteLater()


def test_mpv_manager_state_emit_interval_is_50ms() -> None:
    """MPVManager 状态锚点节流应稳定在 50ms，避免 240Hz 屏每 4ms 跨线程刷信号。"""
    from sopeek.core.managers.mpv_manager import MPVManager

    mgr = MPVManager()
    assert mgr._state_emit_interval_ms == 50


def test_pdf_render_worker_outputs_32bit_rgb32() -> None:
    """_RenderTask 后台线程应输出 32-bit Format_RGB32，避免主线程每帧 24->32bpp 转码。"""
    from sopeek.services.pdf_renderer import RenderRequest, _RenderTask

    class FakePixmap:
        alpha = False
        width = 4
        height = 4
        stride = 12
        samples = bytes([128] * (4 * 4 * 3))

    class FakeRect:
        width = 100.0
        height = 100.0

    class FakePage:
        rect = FakeRect()

        def get_pixmap(self, matrix, alpha=False):
            return FakePixmap()

    class FakeDoc:
        def __len__(self):
            return 1

        def load_page(self, idx):
            return FakePage()

        def close(self):
            pass

    results: list[tuple[RenderRequest, QImage | None]] = []
    req = RenderRequest(path="dummy.pdf", page=0, zoom=1.0, dpr=1.0)
    worker = _RenderTask(
        request=req,
        callback=lambda r, img: results.append((r, img)),
        acquire_doc=lambda _p: (FakeDoc(), 1),
        release_doc=lambda _p, d, _g: d.close(),
    )
    worker.run()
    assert len(results) == 1
    img = results[0][1]
    assert img is not None
    assert img.format() == QImage.Format_RGB32


def test_file_card_delegate_drop_hover_pixmaps_safe_with_decoupled_key(qapp) -> None:
    """Hover 与静态底图缓存解耦后，_drop_hover_pixmaps 不得因键长变化抛出 IndexError。"""
    from PySide6.QtCore import QModelIndex, QRectF
    from PySide6.QtGui import QPainter

    from sopeek.ui.components.file_card_delegate import FileCardDelegate

    delegate = FileCardDelegate()
    canvas = QImage(320, 100, QImage.Format_ARGB32_Premultiplied)
    canvas.fill(QColor(0, 0, 0, 0))
    painter = QPainter(canvas)
    try:
        info = {
            "path": "C:/test/a.jpg",
            "name": "a.jpg",
            "size": 1024,
            "modified": "2026-12-29",
            "suffix": ".jpg",
            "is_drive": False,
            "usage_ratio": None,
            "icon_pixmap": QPixmap(),
        }
        ok = delegate._paint_row_cached(
            painter,
            QRectF(0, 0, 200, 64),
            QModelIndex(),
            info,
            is_hovered=True,
            is_selected=False,
            is_previewing=False,
            is_in_pool=False,
            transition=None,
            hover_overlay_progress=0.5,
        )
        assert ok is True
        # 触发 _drop_hover_pixmaps 不得抛 IndexError
        delegate._drop_hover_pixmaps(-1)
    finally:
        painter.end()
