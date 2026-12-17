"""文件卡片预览态动效回归测试。

锁定预览态重构的关键约束：
1. 边缘流光使用以卡片中心为圆心的 QConicalGradient，透明度随整体淡变系数缩放；
2. 表面扫光只在 1.35s 扫光窗口内构造/绘制渐变，其余静默期完全跳过；
3. 圆角裁剪/描边路径按卡片几何缓存，重复绘制不重复创建；
4. 动效只在预览行可见时运行，单一帧订阅驱动；隐藏/最小化/滚出视口立即停表，
   非预览态不产生订阅与局部失效；退出时经 300ms OutCubic 淡出后自动停止。
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Tuple

import pytest
from PySide6.QtCore import (
    QEasingCurve,
    QPointF,
    QRect,
    QRectF,
    Qt,
)
from PySide6.QtGui import (
    QColor,
    QConicalGradient,
    QImage,
    QPainter,
    QStandardItem,
    QStandardItemModel,
)
from PySide6.QtWidgets import QListView

import sopeek.ui.components.file_card_delegate as delegate_module
from sopeek.ui.components.file_card_delegate import (
    FileCardDelegate,
    _PREVIEW_EDGE_FADE_MS,
    _PREVIEW_EDGE_PERIOD_S,
    _PREVIEW_EDGE_WIDTH,
    _PREVIEW_ISOLATION_RING_WIDTH_DARK,
    _PREVIEW_ISOLATION_RING_WIDTH_LIGHT,
    _PREVIEW_SHEEN_ALPHA_PEAK_DARK,
    _PREVIEW_SHEEN_ALPHA_PEAK_LIGHT,
    _PREVIEW_SHEEN_PERIOD_S,
    _PREVIEW_SHEEN_SWEEP_S,
    _STATE_BOX_SELECTED,
    _STATE_IN_POOL,
    _STATE_PREVIEWING,
    build_preview_palette,
    _get_preview_palette,
)
from sopeek.ui.components.file_card_core import PREVIEW_SELECTED_FILL_ALPHA_FACTOR


class _FakeScheduler:
    """记录订阅的回调表，替代真实帧调度器，避免测试等待真实时钟。"""

    def __init__(self) -> None:
        self.callbacks: Dict[str, Any] = {}
        self.unsubscribed: List[str] = []

    def subscribe(self, key: str, callback: Any, **_kwargs: Any) -> None:
        self.callbacks[key] = callback

    def unsubscribe(self, key: str) -> None:
        self.callbacks.pop(key, None)
        self.unsubscribed.append(key)


class _FakeTheme:
    accent = QColor("#3A7BD5")
    white = QColor("#FFFFFF")
    black = QColor("#000000")
    card_fill = QColor("#1A1A1A")
    card_border = QColor("#3A3A3A")
    text = QColor("#FFFFFF")
    text_secondary = QColor("#9A9A9A")
    text_hint = QColor("#808080")
    mid = QColor("#888888")
    hover_veil = QColor(255, 255, 255, 20)

    def __init__(self, dark: bool = True) -> None:
        self._dark = dark

    def is_dark_theme(self) -> bool:
        return self._dark

    @staticmethod
    def alpha_of(color: QColor, alpha: int) -> QColor:
        result = QColor(color)
        result.setAlpha(alpha)
        return result

    @staticmethod
    def with_alpha(color: QColor, alpha: int) -> QColor:
        result = QColor(color)
        result.setAlpha(alpha)
        return result


@pytest.fixture()
def scheduler(monkeypatch: pytest.MonkeyPatch) -> _FakeScheduler:
    fake = _FakeScheduler()
    monkeypatch.setattr(delegate_module, "frame_scheduler", lambda: fake)
    return fake


@pytest.fixture(autouse=True)
def _reset_card_theme_caches() -> Any:
    """每例前后清空按主题缓存的卡片配色，避免假主题污染其它测试。"""
    delegate_module._clear_colors_cache()
    yield
    delegate_module._clear_colors_cache()


def _make_view() -> Tuple[QListView, QStandardItemModel, FileCardDelegate]:
    view = QListView()
    model = QStandardItemModel(view)
    for name in ("alpha.png", "beta.png"):
        model.appendRow(QStandardItem(name))
    view.setModel(model)
    view.resize(360, 260)
    delegate = FileCardDelegate()
    delegate.set_view(view)
    return view, model, delegate


def _cleanup_view(
    qapp: Any, view: QListView, delegate: FileCardDelegate
) -> None:
    delegate._suspend_preview_anim()
    for anim in list(delegate._preview_fades.values()):
        anim.stop()
        anim.deleteLater()
    view.close()
    view.deleteLater()
    delegate.deleteLater()
    qapp.processEvents()


def test_preview_gradient_is_conical_and_scales_with_opacity(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """锥形渐变圆心在卡片中心，长拖尾色标来自缓存且随整体透明度缩放。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=True))
    delegate_module._refresh_preview_palette()
    rect = QRectF(10.0, 20.0, 200.0, 100.0)
    full = FileCardDelegate._make_preview_gradient(rect, 45.0, 1.0)
    half = FileCardDelegate._make_preview_gradient(rect, 45.0, 0.5)
    assert isinstance(full, QConicalGradient)
    assert full.center() == QPointF(110.0, 70.0)
    assert full.angle() == pytest.approx(45.0)
    full_stops = full.stops()
    half_stops = half.stops()
    assert len(full_stops) == len(half_stops) == 7
    assert [round(pos, 2) for pos, _color in full_stops] == [
        0.0, 0.15, 0.38, 0.64, 0.84, 0.93, 1.0
    ]
    full_alphas = [color.alpha() for _, color in full_stops]
    half_alphas = [color.alpha() for _, color in half_stops]
    assert full_alphas == [28, 28, 75, 135, 195, 245, 28]
    assert full_stops[-1][1].rgb() == full_stops[0][1].rgb()
    assert half_alphas == [int(round(alpha * 0.5)) for alpha in full_alphas]
    # 角度变化直接驱动光带绕圆心旋转。
    rotated = FileCardDelegate._make_preview_gradient(rect, 135.0, 1.0)
    assert rotated.angle() == pytest.approx(135.0)


def test_preview_motion_uses_independent_edge_and_sheen_periods(qapp: Any) -> None:
    """旋转 5s 匀速一周；扫光 5.5s 一周期，仅前 1.35s 处于激活态。"""
    delegate = FileCardDelegate()
    delegate._set_preview_motion(0.0)
    assert delegate._preview_angle == pytest.approx(0.0)
    assert delegate._preview_sheen_active is True
    assert delegate._preview_sheen_progress == pytest.approx(0.0)

    delegate._set_preview_motion(1.25)
    assert delegate._preview_angle == pytest.approx(
        1.25 * 360.0 / _PREVIEW_EDGE_PERIOD_S
    )
    assert delegate._preview_sheen_active is True
    assert delegate._preview_sheen_progress > 0.5

    delegate._set_preview_motion(0.675)
    # InOutSine 在扫光正中间（0.675/1.35=0.5）的缓动值恰为 0.5。
    assert delegate._preview_sheen_progress == pytest.approx(0.5, abs=1e-6)

    delegate._set_preview_motion(_PREVIEW_SHEEN_SWEEP_S)
    assert delegate._preview_sheen_active is False
    assert delegate._preview_sheen_progress == 0.0
    delegate._set_preview_motion(2.0)
    assert delegate._preview_sheen_active is False

    delegate._set_preview_motion(_PREVIEW_SHEEN_PERIOD_S)
    assert delegate._preview_angle == pytest.approx(
        (_PREVIEW_SHEEN_PERIOD_S * 360.0 / _PREVIEW_EDGE_PERIOD_S) % 360.0
    )
    assert delegate._preview_sheen_active is True
    assert delegate._preview_sheen_progress == pytest.approx(0.0)


def _render_effect(
    delegate: FileCardDelegate,
    rect: QRectF,
    radius: float,
    opacity: float,
    *,
    fill: bool = True,
) -> QImage:
    image = QImage(260, 170, QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor(5, 7, 9))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing, True)
        if fill:
            painter.fillRect(rect, QColor(20, 30, 40))
        delegate._paint_preview_effects(painter, rect, radius, opacity)
    finally:
        painter.end()
    return image


def _diff_coords(first: QImage, second: QImage) -> List[Tuple[int, int]]:
    return [
        (x, y)
        for y in range(first.height())
        for x in range(first.width())
        if first.pixel(x, y) != second.pixel(x, y)
    ]


def _inward_distance_to_rounded_card(
    x: float, y: float, rect: QRectF, radius: float
) -> float:
    """像素中心到圆角卡片边界的向内距离（负值表示在卡片外）。"""
    half_w = rect.width() / 2.0 - radius
    half_h = rect.height() / 2.0 - radius
    qx = abs(x - rect.center().x()) - half_w
    qy = abs(y - rect.center().y()) - half_h
    signed = (
        math.hypot(max(qx, 0.0), max(qy, 0.0))
        + min(max(qx, qy), 0.0)
        - radius
    )
    return -signed


def test_preview_effect_only_paints_inside_card_and_sheen_is_clipped(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """流光/扫光只在卡片矩形内叠加；静默期中心不变，扫光激活时中心被提亮且圆角裁剪生效。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=True))
    delegate = FileCardDelegate()
    rect = QRectF(30.0, 20.0, 200.0, 120.0)
    radius = 16.0
    baseline = _render_effect(delegate, rect, radius, 0.0, fill=True)

    # 静默期：跳过扫光渐变，只有贴边 8px 内的流光描边改变像素。
    delegate._preview_angle = 0.0
    delegate._preview_sheen_active = False
    silent = _render_effect(delegate, rect, radius, 1.0, fill=True)
    silent_diff = _diff_coords(baseline, silent)
    assert silent_diff, "边缘流光必须产生可见像素变化"
    assert all(rect.contains(QPointF(x + 0.5, y + 0.5)) for x, y in silent_diff)
    # 卡片中心与远离边缘的内容区完全不受流光影响。
    assert baseline.pixel(130, 80) == silent.pixel(130, 80)
    # 宽光晕（最宽 8px）向内衰减，最远像素仍在圆角轮廓向内 ~8px 的抗锯齿覆盖范围内；
    # 贴着轮廓的描边只允许 <0.5px 的常规抗锯齿边缘覆盖，不允许模糊外溢。
    assert all(
        # 圆角抗锯齿最多允许约半个像素的覆盖率差异（新配色下可能相差 1 个 RGB 级）。
        -0.6
        < _inward_distance_to_rounded_card(x + 0.5, y + 0.5, rect, radius)
        <= 8.5
        for x, y in silent_diff
    )

    # 扫光激活：卡片中心被白带提亮，圆角以外的矩形角落被 QPainterPath 裁剪保护，
    # 卡片矩形之外（无模糊溢出）保持原背景。
    delegate._set_preview_motion(0.675)
    assert delegate._preview_sheen_active is True
    sheen = _render_effect(delegate, rect, radius, 1.0, fill=True)
    assert sheen.pixel(130, 80) != baseline.pixel(130, 80)
    # 圆角外的角落像素：位于卡片外接矩形内、圆角路径外，必须保持底色未被照亮。
    corner = (int(rect.left()) + 1, int(rect.top()) + 1)
    assert sheen.pixel(*corner) == baseline.pixel(*corner)
    sheen_diff = _diff_coords(baseline, sheen)
    assert all(rect.contains(QPointF(x + 0.5, y + 0.5)) for x, y in sheen_diff)
    # 内部大面（远离 8px 边缘带）在扫光时被柔和提亮，证明光带是宽而羽化的。
    assert sheen.pixel(130, 60) != baseline.pixel(130, 60)
    assert sheen.pixel(130, 100) != baseline.pixel(130, 100)

    # opacity=0 完全不绘制（淡入起点/淡出终点不残留）。
    empty = _render_effect(delegate, rect, radius, 0.0, fill=True)
    assert _diff_coords(baseline, empty) == []


def test_sheen_gradient_is_not_constructed_during_silence(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """静默期不执行扫光渐变计算；激活期每次绘制只构造一条光带。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=True))
    delegate = FileCardDelegate()
    rect = QRectF(20.0, 20.0, 180.0, 110.0)
    calls: List[float] = []
    original = delegate._make_preview_sheen

    def spy(local_rect: QRectF, progress: float) -> Any:
        calls.append(progress)
        return original(local_rect, progress)

    monkeypatch.setattr(delegate, "_make_preview_sheen", spy)
    delegate._set_preview_motion(2.0)
    assert delegate._preview_sheen_active is False
    _render_effect(delegate, rect, 14.0, 1.0, fill=True)
    assert calls == []
    # 静默帧仍绘制边缘流光，但路径缓存命中不重建。
    cached_clip = delegate._preview_clip_path
    _render_effect(delegate, rect, 14.0, 1.0, fill=True)
    assert delegate._preview_clip_path is cached_clip

    delegate._set_preview_motion(0.45)
    assert delegate._preview_sheen_active is True
    _render_effect(delegate, rect, 14.0, 1.0, fill=True)
    assert len(calls) == 1
    assert calls[0] == pytest.approx(delegate._preview_sheen_progress)

    delegate._set_preview_motion(1.5)
    _render_effect(delegate, rect, 14.0, 1.0, fill=True)
    assert len(calls) == 1


def test_preview_paths_are_cached_until_geometry_changes(qapp: Any) -> None:
    """圆角裁剪与双环路径只在几何/环宽变化时重建；不再有多层内光晕。"""
    delegate = FileCardDelegate()
    delegate._ensure_preview_paths(200.0, 120.0, 16.0)
    clip = delegate._preview_clip_path
    outer = delegate._preview_edge_path
    inner = delegate._preview_isolation_ring_path
    assert clip is not None and outer is not None and inner is not None
    assert clip.boundingRect() == QRectF(0.0, 0.0, 200.0, 120.0)
    assert _PREVIEW_EDGE_WIDTH == 2.0
    # 外环主环：中心线半径位于笔宽 2px 的中点（距外缘 1px）。
    assert outer.boundingRect().x() == pytest.approx(1.0, abs=0.01)
    assert outer.boundingRect().y() == pytest.approx(1.0, abs=0.01)
    assert outer.boundingRect().width() == pytest.approx(200.0 - 2.0, abs=0.02)
    assert outer.boundingRect().height() == pytest.approx(120.0 - 2.0, abs=0.02)
    # 内环隔离环紧贴外环内侧：明暗模式统一 1.5px。
    iso_width = _get_preview_palette()["isolation_ring_width"]
    assert iso_width in (
        _PREVIEW_ISOLATION_RING_WIDTH_LIGHT,
        _PREVIEW_ISOLATION_RING_WIDTH_DARK,
    )
    inset = _PREVIEW_EDGE_WIDTH + iso_width / 2.0
    assert inner.boundingRect().x() == pytest.approx(inset, abs=0.01)
    assert inner.boundingRect().y() == pytest.approx(inset, abs=0.01)
    assert inner.boundingRect().width() == pytest.approx(200.0 - inset * 2, abs=0.02)
    assert inner.boundingRect().height() == pytest.approx(120.0 - inset * 2, abs=0.02)

    for _ in range(5):
        delegate._ensure_preview_paths(200.0, 120.0, 16.0)
    assert delegate._preview_clip_path is clip
    assert delegate._preview_edge_path is outer
    assert delegate._preview_isolation_ring_path is inner

    delegate._ensure_preview_paths(220.0, 120.0, 16.0)
    assert delegate._preview_clip_path is not clip
    delegate._ensure_preview_paths(220.0, 120.0, 20.0)
    assert delegate._preview_clip_path is not clip


def test_preview_lifecycle_visibility_fade_and_scroll_stop(
    qapp: Any,
    scheduler: _FakeScheduler,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """隐藏直接满亮度不订阅；可见时淡入 300ms OutCubic；隐藏/退出/滚出立即停表。"""
    view, _model, delegate = _make_view()
    try:
        # 1) 未显示（不可见）：直接满亮度显示，不启动淡入、不订阅帧时钟。
        delegate._sync_preview_glow(0, True)
        assert delegate._preview_opacity.get(0) == 1.0
        assert delegate._preview_anim_active is False
        assert delegate._preview_fades == {}
        assert delegate._state_anim_active is False
        assert scheduler.callbacks == {}
        # 非预览且无残留透明度：完全不产生状态。
        delegate2 = FileCardDelegate()
        delegate2._sync_preview_glow(1, False)
        assert delegate2._preview_opacity == {}
        assert delegate2._preview_anim_active is False

        # 2) 显示后进入预览：QVariantAnimation 300ms OutCubic，单帧订阅仅一条。
        view.show()
        qapp.processEvents()
        assert delegate._preview_can_animate() is True
        delegate._last_state[0] = _STATE_PREVIEWING
        delegate._preview_opacity.pop(0, None)
        delegate._sync_preview_glow(0, True)
        assert delegate._preview_anim_active is True
        assert delegate._state_anim_active is True
        assert list(scheduler.callbacks) == [f"delegate.state:{id(delegate)}"]
        fade_in = delegate._preview_fades[0]
        assert fade_in.duration() == _PREVIEW_EDGE_FADE_MS == 300
        assert fade_in.easingCurve().type() == QEasingCurve.OutCubic
        assert fade_in.startValue() == pytest.approx(0.0)
        assert fade_in.endValue() == pytest.approx(1.0)
        delegate._on_preview_fade_value(0, 0.6)
        assert delegate._preview_opacity[0] == pytest.approx(0.6)
        delegate._on_preview_fade_finished(0, fade_in)
        assert delegate._preview_opacity[0] == 1.0
        assert delegate._preview_fades == {}
        assert delegate._preview_anim_active is True
        assert len(scheduler.callbacks) == 1

        # 3) 单帧推进：流光角度/扫光进度一起更新，仅合并提交一次局部失效。
        delegate._preview_clock_origin = time.perf_counter() - 0.675
        invalidations: List[List[int]] = []
        monkeypatch.setattr(
            delegate, "_invalidate_rows", lambda rows: invalidations.append(list(rows))
        )
        delegate._advance_state_transitions()
        assert len(invalidations) == 1
        assert set(invalidations[0]) == {0}
        assert delegate._preview_angle == pytest.approx(
            0.675 * 360.0 / _PREVIEW_EDGE_PERIOD_S, abs=0.5
        )
        assert delegate._preview_sheen_active is True
        assert delegate._preview_sheen_progress > 0.0

        # 4) 退出预览：先淡出至 0（OutCubic），收敛后移除透明度并停表/退订。
        delegate._sync_preview_glow(0, False)
        fade_out = delegate._preview_fades[0]
        assert fade_out.easingCurve().type() == QEasingCurve.OutCubic
        assert fade_out.endValue() == pytest.approx(0.0)
        delegate._on_preview_fade_value(0, 0.35)
        assert delegate._preview_opacity[0] == pytest.approx(0.35)
        delegate._on_preview_fade_finished(0, fade_out)
        assert 0 not in delegate._preview_opacity
        assert delegate._preview_anim_active is False
        assert delegate._state_anim_active is False
        assert scheduler.callbacks == {}

        # 5) 再次进入预览后立即隐藏（切页/关闭）：停掉淡入与时钟，不派发重绘。
        delegate._sync_preview_glow(0, True)
        assert delegate._preview_fades
        view.hide()
        qapp.processEvents()
        assert delegate._preview_can_animate() is False
        assert delegate._preview_anim_active is False
        assert delegate._preview_fades == {}
        assert delegate._preview_fade_targets == {}
        assert delegate._preview_opacity.get(0) == 1.0
        assert scheduler.callbacks == {}

        # 重新显示：直接满亮度续播，不补播隐藏期间的淡入。
        view.show()
        qapp.processEvents()
        assert delegate._preview_anim_active is True
        assert delegate._preview_opacity[0] == 1.0
        assert delegate._preview_fades == {}
        assert len(scheduler.callbacks) == 1

        # 6) 最小化判定：windowState 含 WindowMinimized 时不允许运行动画。
        assert delegate._preview_can_animate() is True
        original_state = delegate._view.windowState
        monkeypatch.setattr(
            delegate._view,
            "windowState",
            lambda: original_state() | Qt.WindowMinimized,
        )
        assert delegate._preview_can_animate() is False
        monkeypatch.undo()
        # 恢复为独立假时钟/订阅（上面的 undo 会恢复默认 frame_scheduler）。
        monkeypatch.setattr(delegate_module, "frame_scheduler", lambda: scheduler)
        scheduler.callbacks[f"delegate.state:{id(delegate)}"] = (
            delegate._advance_state_transitions
        )
        delegate._state_anim_active = True
        # 预览行全部滚出视口：本帧直接停表，不产生整视口 update。
        monkeypatch.setattr(delegate, "_is_row_visible", lambda row: False)
        invalidations.clear()
        delegate._advance_state_transitions()
        assert delegate._preview_anim_active is False
        assert delegate._state_anim_active is False
        assert scheduler.callbacks == {}
        assert invalidations == []
    finally:
        _cleanup_view(qapp, view, delegate)


def test_row_reuse_resets_preview_state_and_stops_idle_clock(
    qapp: Any,
    scheduler: _FakeScheduler,
) -> None:
    """虚拟化滚动换行：清除该行旧文件的流光透明度/动画，空闲时退订时钟。"""
    delegate = FileCardDelegate()
    delegate._last_state[0] = _STATE_PREVIEWING
    delegate._last_path[0] = "C:/tmp/old.png"
    delegate._preview_opacity[0] = 0.4
    anim = delegate_module.QVariantAnimation(delegate)
    anim.setDuration(300)
    delegate._preview_fades[0] = anim
    delegate._preview_fade_targets[0] = 0.0
    delegate._preview_anim_active = True
    delegate._state_anim_active = True
    scheduler.callbacks[f"delegate.state:{id(delegate)}"] = lambda: None

    class _Index:
        def row(self) -> int:
            return 0

    delegate._sync_state_transition(
        _Index(), {"path": "C:/tmp/new.png"}, False, False, False
    )
    assert 0 not in delegate._preview_opacity
    assert 0 not in delegate._preview_fades
    assert 0 not in delegate._preview_fade_targets
    assert delegate._preview_anim_active is False
    assert delegate._state_anim_active is False
    assert scheduler.callbacks == {}
    assert delegate._last_state[0] & _STATE_PREVIEWING == 0


@pytest.mark.parametrize(
    ("dark", "body", "sheen_peak", "base_sl_alpha", "peak_pos"),
    [
        (
            True,
            [
                (0.38, 0.10, 0.72, 0.60, 75),
                (0.64, 0.0, 0.78, 0.64, 135),
                (0.84, 0.0, 0.65, 0.78, 195),
            ],
            _PREVIEW_SHEEN_ALPHA_PEAK_DARK,
            (0.40, 0.75, 28),
            0.93,
        ),
        (
            False,
            [
                (0.38, 0.13, 0.78, 0.52, 135),
                (0.65, 0.05, 0.85, 0.45, 200),
                (0.85, 0.0, 0.90, 0.38, 250),
                (0.94, 0.0, 0.80, 0.78, 255),
            ],
            _PREVIEW_SHEEN_ALPHA_PEAK_LIGHT,
            (0.60, 0.48, 65),
            0.94,
        ),
    ],
)
def test_build_preview_palette_locks_hsl_and_long_trail(
    dark: bool,
    body: List[Tuple[float, float, float, float, int]],
    sheen_peak: int,
    base_sl_alpha: Tuple[float, float, int],
    peak_pos: float,
) -> None:
    """预览色板只用强调色色相：浅色极光反差/强色散，暗色冰透尾。"""
    accent = QColor("#3A7BD5")
    hue = accent.hslHueF()
    palette = build_preview_palette(accent, dark)
    stops = palette["edge_stops"]
    positions = [pos for pos, _color in stops]
    expected_positions = [0.0, 0.15] + [row[0] for row in body]
    if dark:
        expected_positions.append(peak_pos)
    expected_positions.append(1.0)
    assert positions == expected_positions
    base_sat, base_light, base_alpha = base_sl_alpha
    base = QColor.fromHslF(hue, base_sat, base_light, base_alpha / 255.0)
    assert stops[0][1].rgba() == stops[1][1].rgba() == stops[-1][1].rgba() == base.rgba()
    # 极短基底间隔仅占 15%，0.15 → 1.0 为 85% 活跃长拖尾。
    assert stops[1][0] == 0.15
    assert 1.0 - stops[1][0] == pytest.approx(0.85)
    # 每个中间色标（含浅色 0.94 冰白尖端）都严格由 H+offset 与锁定 S/L/A 生成；
    # 浅色 0.94 的 alpha=255 但不是纯白 (255,255,255)，不能拿来直接顶替白核。
    for (pos, color), (expected_pos, offset, sat, light, alpha) in zip(stops[2:-2], body):
        expected = QColor.fromHslF((hue + offset) % 1.0, sat, light, alpha / 255.0)
        assert pos == expected_pos
        assert color.rgba() == expected.rgba()
    stored_peak_pos, peak = stops[-2]
    assert stored_peak_pos == peak_pos
    if dark:
        assert peak.rgba() == QColor(255, 255, 255, 245).rgba()
        assert palette["preview_bg"] is None
        # 暗色 0.38 处色相偏移 +0.10（约 +36°）形成层次。
        tail = stops[2][1]
        assert tail.hslHueF() == pytest.approx((hue + 0.10) % 1.0, abs=0.03)
    else:
        # 浅色峰值步进到 0.94 冰白尖端（S .80, L .78, A 255）。
        assert peak.lightnessF() > 0.74
        assert (peak.red(), peak.green(), peak.blue()) != (255, 255, 255)
        high_energy = stops[-3][1]
        assert high_energy.lightnessF() == pytest.approx(0.38, abs=0.03)
        assert high_energy.alpha() == 250
        expected_bg = QColor.fromHslF(hue, 0.35, 0.96, 1.0)
        assert palette["preview_bg"].rgba() == expected_bg.rgba()
    sheen_alphas = [color.alpha() for _pos, color in palette["sheen_stops"]]
    assert sheen_alphas == [0, sheen_peak, 0]
    assert all(color.red() == color.green() == color.blue() == 255
               for _pos, color in palette["sheen_stops"])
    # 双环锁定的隔离环：明暗均 1.5px；浅色 alpha235，暗色 alpha45。
    assert palette["isolation_ring_width"] == 1.5
    expected_isolation = QColor(255, 255, 255, 45 if dark else 235)
    assert palette["isolation_ring_color"].rgba() == expected_isolation.rgba()
    # 预览 + 选中：底色只降低 alpha（保持 accent 原始 RGB），比仅选中更通透。
    accent = QColor("#3A7BD5")
    for key, base_alpha in (
        ("preview_selected_bg", 40 if dark else 32),
        ("preview_box_selected_bg", 25 if dark else 20),
    ):
        expected_fill = QColor(accent)
        expected_fill.setAlpha(int(round(base_alpha * PREVIEW_SELECTED_FILL_ALPHA_FACTOR)))
        assert palette[key].rgba() == expected_fill.rgba()
        assert palette[key].alpha() < base_alpha


@pytest.mark.parametrize("dark", [True, False])
def test_preview_palette_uses_only_accent_hue(dark: bool) -> None:
    """同色相、不同饱和度/明度的强调色得到完全相同的安全色板。"""
    vivid = QColor.fromHslF(132 / 360.0, 1.0, 0.5)
    muted = QColor.fromHslF(132 / 360.0, 0.12, 0.39)
    vivid_palette = build_preview_palette(vivid, dark)
    muted_palette = build_preview_palette(muted, dark)
    assert [
        (pos, color.rgba()) for pos, color in vivid_palette["edge_stops"]
    ] == [(pos, color.rgba()) for pos, color in muted_palette["edge_stops"]]
    assert [
        (pos, color.rgba()) for pos, color in vivid_palette["sheen_stops"]
    ] == [(pos, color.rgba()) for pos, color in muted_palette["sheen_stops"]]
    vivid_bg = vivid_palette["preview_bg"]
    muted_bg = muted_palette["preview_bg"]
    assert (vivid_bg is None) == (muted_bg is None)
    if vivid_bg is not None:
        assert vivid_bg.rgba() == muted_bg.rgba()

    shifted = build_preview_palette(QColor.fromHslF(300 / 360.0, 0.9, 0.5), dark)
    shifted_tail = shifted["edge_stops"][2][1]
    vivid_tail = vivid_palette["edge_stops"][2][1]
    assert shifted_tail.rgba() != vivid_tail.rgba()
    shifted_base_hue = shifted["edge_stops"][0][1].hslHueF()
    # 8-bit RGB 往返会让 Qt 色相有少量量化误差；长尾起势 0.38 处
    # 相对基底偏 +0.13（约 +47°）浅色 / +0.10（约 +36°）暗色。
    expected_tail_offset = 0.10 if dark else 0.13
    assert (shifted_tail.hslHueF() - shifted_base_hue) % 1.0 == pytest.approx(
        expected_tail_offset, abs=0.03
    )
    if not dark:
        # 浅色模式普通预览态使用微染底色；暗色模式不改变原有卡片底色。
        assert vivid_palette["preview_bg"].hslHueF() == pytest.approx(132 / 360.0, abs=0.005)
        assert vivid_palette["preview_bg"].hslSaturationF() == pytest.approx(0.35, abs=0.01)
        assert vivid_palette["preview_bg"].lightnessF() == pytest.approx(0.96, abs=0.01)
    else:
        assert vivid_palette["preview_bg"] is None


@pytest.mark.parametrize("dark", [True, False])
@pytest.mark.parametrize(
    "accent",
    [
        QColor(255, 255, 255),
        QColor(0, 0, 0),
        QColor(119, 119, 119),
        QColor.fromHslF(0.3, 0.07, 0.5),
    ],
)
def test_build_preview_palette_achromatic_fallback_is_neutral(
    dark: bool, accent: QColor
) -> None:
    """纯黑/白/灰或饱和度 < 0.08 时所有派生色 S=0，不走无效色相的红色。"""
    palette = build_preview_palette(accent, dark)
    for _pos, color in palette["edge_stops"] + palette["sheen_stops"]:
        assert color.red() == color.green() == color.blue()
    preview_bg = palette["preview_bg"]
    if preview_bg is not None:
        assert preview_bg.red() == preview_bg.green() == preview_bg.blue()
        assert preview_bg.rgba() == QColor.fromHslF(0.0, 0.0, 0.96, 1.0).rgba()
    # 锁定 alpha 不受无彩色兜底影响。
    alphas = [color.alpha() for _pos, color in palette["edge_stops"]]
    assert alphas == ([28, 28, 75, 135, 195, 245, 28] if dark else [65, 65, 135, 200, 250, 255, 65])


def test_preview_palette_is_cached_until_theme_or_accent_signal(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """只在初始化/主题或强调色信号到达时构建色板，绘制热路径只读缓存。"""
    original_builder = delegate_module.build_preview_palette
    calls: List[Tuple[int, bool]] = []

    def counting_builder(accent: QColor, is_dark: bool) -> Dict[str, Any]:
        calls.append((accent.rgba(), is_dark))
        return original_builder(accent, is_dark)

    monkeypatch.setattr(delegate_module, "build_preview_palette", counting_builder)
    reset = delegate_module._clear_colors_cache
    # _clear_colors_cache 本体引用的是模块全局名 build_preview_palette（已被计数包装）。
    delegate_module._clear_colors_cache()
    assert len(calls) == 1
    rect = QRectF(0.0, 0.0, 180.0, 120.0)
    for index in range(12):
        FileCardDelegate._make_preview_gradient(rect, index * 11.0, 0.6)
        delegate_module._get_preview_palette()
        if index < 6:
            FileCardDelegate._make_preview_sheen(rect, index / 6.0)
    assert len(calls) == 1
    reset()
    assert len(calls) == 2
    delegate_module._get_preview_palette()
    FileCardDelegate._make_preview_gradient(rect, 30.0, 1.0)
    assert len(calls) == 2


@pytest.mark.parametrize("dark", [True, False])
def test_preview_sheen_gradient_is_white_three_stop_and_quiet_outside_sweep(
    monkeypatch: pytest.MonkeyPatch,
    dark: bool,
) -> None:
    """扫光为透明白→白色峰值→透明白三色标；静默期不构造扫光渐变。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=dark))
    delegate_module._refresh_preview_palette()
    rect = QRectF(0.0, 0.0, 180.0, 120.0)
    expected_peak = _PREVIEW_SHEEN_ALPHA_PEAK_DARK if dark else _PREVIEW_SHEEN_ALPHA_PEAK_LIGHT
    for progress in (0.0, 0.25, 0.5, 0.75, 1.0):
        gradient = FileCardDelegate._make_preview_sheen(rect, progress)
        stops = gradient.stops()
        assert [round(pos, 2) for pos, _color in stops] == [0.0, 0.5, 1.0]
        assert [color.alpha() for _pos, color in stops] == [0, expected_peak, 0]
        assert all(color.red() == color.green() == color.blue() == 255 for _pos, color in stops)

    delegate = FileCardDelegate()
    calls: List[float] = []

    def spy_sheen(rect_inner: QRectF, progress: float) -> Any:
        calls.append(progress)
        return FileCardDelegate._make_preview_sheen(rect_inner, progress)

    monkeypatch.setattr(delegate, "_make_preview_sheen", spy_sheen)
    # 扫光激活窗内会构建渐变；静默期在调用渐变函数前直接跳过。
    delegate._set_preview_motion(0.2)
    target = QImage(300, 220, QImage.Format_ARGB32_Premultiplied)
    target.fill(QColor(0, 0, 0, 0))
    painter = QPainter(target)
    try:
        delegate._paint_preview_effects(painter, QRectF(20.0, 20.0, 250.0, 170.0), 16.0, 1.0)
        assert len(calls) == 1
        calls.clear()
        delegate._set_preview_motion(_PREVIEW_SHEEN_SWEEP_S + 0.4)
        assert delegate._preview_sheen_active is False
        delegate._paint_preview_effects(painter, QRectF(20.0, 20.0, 250.0, 170.0), 16.0, 1.0)
        assert calls == []
    finally:
        painter.end()
        delegate._suspend_preview_anim()


@pytest.mark.parametrize("dark", [True, False])
def test_double_ring_focus_has_no_wide_inward_halo(
    qapp: Any, monkeypatch: pytest.MonkeyPatch, dark: bool
) -> None:
    """双环焦点：2px 外环 + 紧贴内侧的 1.5px 隔离环；其内侧不再有宽内发光。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=dark))
    delegate_module._refresh_preview_palette()
    delegate = FileCardDelegate()
    rect = QRectF(30.0, 20.0, 200.0, 120.0)
    delegate._preview_angle = 90.0
    delegate._preview_sheen_active = False
    image = _render_effect(delegate, rect, 16.0, 1.0, fill=True)
    fill = QColor(20, 30, 40)
    # 左缘中点：距外缘 0..2px 为外流光主环，2..3.5px 为隔离环。
    # 外环确实落在卡片外缘且不再透明消失。
    outer_pixel = image.pixelColor(31, 80)
    assert outer_pixel.rgb() != fill.rgb()
    # 隔离环中心距外缘 2.75px（浅色与暗色统一 1.5px 环宽），其像素明显亮于内部
    # 填充，证明锐利隔离线存在而非宽模糊内光。
    isolation_pixel = image.pixelColor(32, 80)
    assert isolation_pixel.green() > fill.green() + 10
    assert isolation_pixel.red() > fill.red() + 10
    # 新结构最远只到距外缘 3.5px（2.0 + 1.5）；从 x=34 起直到卡片中心
    # 全部是原填充色（旧的多环径向光晕会一直扩散到约 8px 并带渐变）。
    for x in range(34, 121):
        assert image.pixelColor(x, 80) == fill, f"内发光残留 at x={x}"
    # 圆角区域同样只有两层锐利描边：内缩 8px 的卡片角落像素保持填充色。
    assert image.pixelColor(44, 34) == fill
    # 卡片外邻域保持纯背景色，不存在外侧模糊/投影。
    assert image.pixelColor(28, 80).red() == 5


def _render_state_surface(
    delegate: FileCardDelegate,
    *,
    is_in_pool: bool,
    is_selected: bool,
    transition: Any = None,
    is_previewing: bool = True,
) -> QImage:
    image = QImage(200, 160, QImage.Format_ARGB32_Premultiplied)
    image.fill(QColor(5, 7, 9))
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing, True)
        delegate._paint_state_surface(
            painter,
            QRectF(11.0, 11.0, 178.0, 138.0),
            16,
            is_previewing,
            is_in_pool,
            transition,
            is_selected=is_selected,
        )
    finally:
        painter.end()
    return image


def test_preview_keeps_pool_and_box_selection_tint_and_accent_marker(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """预览动效叠加在选中样式之上：池中底色/实线与框选底色/虚线不被抹掉。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=True))
    delegate = FileCardDelegate()
    plain = _render_state_surface(delegate, is_in_pool=False, is_selected=False)
    pooled = _render_state_surface(delegate, is_in_pool=True, is_selected=False)
    boxed = _render_state_surface(delegate, is_in_pool=False, is_selected=True)

    for selected in (pooled, boxed):
        interior = selected.pixelColor(30, 80)
        assert interior.blue() > interior.red()  # accent 底色透出
        assert interior.rgb() != plain.pixelColor(30, 80).rgb()
        border_blue = max(
            selected.pixelColor(x, y).blue()
            for x in range(40, 160)
            for y in (10, 11, 12)
        )
        assert border_blue > interior.blue() + 30  # accent 标记仍在边缘

    # 池中 → 预览中的过渡期间也保留池中标记，不因边框层交叉淡化而消失。
    transition = delegate_module._StateTransition(
        delegate._resolve_visual(_STATE_IN_POOL),
        delegate._resolve_visual(_STATE_IN_POOL | _STATE_PREVIEWING),
    )
    transition.t = 0.5
    transitioning = _render_state_surface(
        delegate, is_in_pool=True, is_selected=False, transition=transition
    )
    interior = transitioning.pixelColor(30, 80)
    assert max(
        transitioning.pixelColor(x, y).blue()
        for x in range(40, 160)
        for y in (10, 11, 12)
    ) > interior.blue() + 30

    # 整卡渲染：扫光/流光在内容之上叠加后，池中与框选底色仍明显可见。
    def render_card(is_in_pool: bool, is_selected: bool) -> QImage:
        image = QImage(200, 180, QImage.Format_ARGB32_Premultiplied)
        image.fill(QColor(5, 7, 9))
        painter = QPainter(image)
        try:
            painter.setRenderHint(QPainter.Antialiasing, True)
            delegate._preview_angle = 90.0
            delegate._preview_sheen_active = False
            delegate._paint_card(
                painter,
                QRect(10, 10, 180, 150),
                {"name": "sample.png", "suffix": ".png", "is_dir": False},
                False,
                is_selected,
                True,
                is_in_pool=is_in_pool,
                hover_overlay_progress=0.0,
                preview_opacity=1.0,
            )
        finally:
            painter.end()
        return image

    plain_card = render_card(False, False)
    for is_in_pool, is_selected in ((True, False), (False, True)):
        selected_card = render_card(is_in_pool, is_selected)
        sample = selected_card.pixelColor(20, 80)
        assert sample.blue() > sample.red()
        assert sample.rgb() != plain_card.pixelColor(20, 80).rgb()


@pytest.mark.parametrize("dark", [True, False])
def test_preview_background_palette_only_tints_plain_light_preview(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
    dark: bool,
) -> None:
    """浅色普通预览态用主题微染底色；暗色与池中/框选预览底色保持原状。"""
    monkeypatch.setattr(delegate_module, "tm", _FakeTheme(dark=dark))
    delegate_module._clear_colors_cache()
    delegate = FileCardDelegate()
    palette = _get_preview_palette()
    colors = delegate_module._get_colors()

    plain_preview = delegate._resolve_visual(_STATE_PREVIEWING)
    if dark:
        assert palette["preview_bg"] is None
        assert plain_preview.bg.rgba() == colors["bg"].rgba()
    else:
        assert plain_preview.bg.rgba() == palette["preview_bg"].rgba()
        assert plain_preview.bg.rgba() != colors["bg"].rgba()
    # 非预览态的默认卡片底色不被浅色预览微染污染。
    assert delegate._resolve_visual(0).bg.rgba() == colors["bg"].rgba()
    # 预览叠加层下，池中/框选仍保留各自 accent 填充优先级；透明度进一步降低，
    # 但 RGB 仍来自主题强调色，让双环从底色中凸显。
    pooled_preview = delegate._resolve_visual(_STATE_PREVIEWING | _STATE_IN_POOL)
    boxed_preview = delegate._resolve_visual(_STATE_PREVIEWING | _STATE_BOX_SELECTED)
    assert pooled_preview.bg.rgba() == palette["preview_selected_bg"].rgba()
    assert boxed_preview.bg.rgba() == palette["preview_box_selected_bg"].rgba()
    assert pooled_preview.bg.alpha() < colors["selected_bg"].alpha()
    assert boxed_preview.bg.alpha() < colors["box_selected_bg"].alpha()
    for preview_bg, selected_bg in (
        (pooled_preview.bg, colors["selected_bg"]),
        (boxed_preview.bg, colors["box_selected_bg"]),
    ):
        assert (preview_bg.red(), preview_bg.green(), preview_bg.blue()) == (
            selected_bg.red(),
            selected_bg.green(),
            selected_bg.blue(),
        )
    assert pooled_preview.bg.rgba() != plain_preview.bg.rgba()
    assert boxed_preview.bg.rgba() != plain_preview.bg.rgba()

    rendered = _render_state_surface(delegate, is_in_pool=False, is_selected=False)
    assert rendered.pixelColor(120, 80).rgba() == plain_preview.bg.rgba()
    rendered_pooled = _render_state_surface(delegate, is_in_pool=True, is_selected=False)
    assert rendered_pooled.pixelColor(120, 80).rgba() != rendered.pixelColor(120, 80).rgba()
    # 实际填充层也按预计算色板绘制：预览 + 选中比仅选中更接近透明背景。
    transparent_bg = QColor(5, 7, 9)
    selected_pool_only = _render_state_surface(
        delegate, is_in_pool=True, is_selected=False, is_previewing=False
    )
    selected_box_only = _render_state_surface(
        delegate, is_in_pool=False, is_selected=True, is_previewing=False
    )
    preview_boxed = _render_state_surface(
        delegate, is_in_pool=False, is_selected=True
    )
    for shown, selected in (
        (rendered_pooled, selected_pool_only),
        (preview_boxed, selected_box_only),
    ):
        shown_pixel, selected_pixel = shown.pixelColor(120, 80), selected.pixelColor(120, 80)
        assert shown_pixel.rgb() != selected_pixel.rgb()
        def tint_distance(pixel: QColor) -> int:
            return sum(
                abs(getattr(pixel, channel)() - getattr(transparent_bg, channel)())
                for channel in ("red", "green", "blue")
            )

        # 只做小范围透明度调整，单个通道可能因 8bit 取整相同，比较整体染色强度。
        assert tint_distance(shown_pixel) < tint_distance(selected_pixel)
