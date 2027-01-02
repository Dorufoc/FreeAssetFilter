"""Tests for StyledScrollBar and StyledScrollArea physics scrolling,
elastic boundary overscroll + scrollbar compression, and non-linear
handle length tweening.
"""

from __future__ import annotations

import time

import pytest
from PySide6.QtCore import QEasingCurve, QPoint, QPointF, QPropertyAnimation, Qt
from PySide6.QtGui import QScrollEvent, QWheelEvent
from PySide6.QtWidgets import QScrollArea, QScroller, QScrollerProperties, QWidget

from sopeek.ui.components.styled_scroll_area import (
    StyledScrollArea,
    StyledScrollBar,
    _ContentOverscrollEffect,
    _WheelSmoothScrollFilter,
    _inverse_rubber_band,
    _rubber_band,
    _step_critically_damped_spring,
)


def _make_scrollable_area(
    qapp,
    *,
    viewport_h: int = 300,
    content_h: int = 1800,
) -> StyledScrollArea:
    area = StyledScrollArea()
    area.resize(260, viewport_h)
    content = QWidget()
    content.setFixedSize(240, content_h)
    area.setWidget(content)
    area.show()
    qapp.processEvents()
    return area


def _make_wheel_event(
    *,
    pixel_delta: QPoint = QPoint(0, 0),
    angle_delta: QPoint = QPoint(0, 0),
    phase: Qt.ScrollPhase = Qt.NoScrollPhase,
    source: Qt.MouseEventSource = Qt.MouseEventNotSynthesized,
    modifiers: Qt.KeyboardModifiers = Qt.NoModifier,
) -> QWheelEvent:
    return QWheelEvent(
        QPointF(50.0, 50.0),
        QPointF(50.0, 50.0),
        pixel_delta,
        angle_delta,
        Qt.NoButton,
        modifiers,
        phase,
        False,
        source,
    )


# ---------------------------------------------------------------------------
# 1. 物理数学基础测试
# ---------------------------------------------------------------------------


def test_rubber_band_monotonic_asymptotic_and_invertible() -> None:
    limit = 48.0
    prev = 0.0
    for d in (5.0, 15.0, 40.0, 120.0, 400.0):
        val = _rubber_band(d, limit)
        assert prev < val < limit
        assert _rubber_band(-d, limit) == pytest.approx(-val)
        assert _inverse_rubber_band(val, limit) == pytest.approx(d, rel=1e-3)
        prev = val


def test_critically_damped_spring_frame_rate_independent_and_no_overshoot() -> None:
    # 1 步 dt=0.1s 应与 10 步 dt=0.01s 完全一致（精确解析解）
    p_single, v_single = _step_critically_damped_spring(0.0, 100.0, 0.0, 16.5, 0.1)

    p_multi, v_multi = 0.0, 0.0
    for _ in range(10):
        p_multi, v_multi = _step_critically_damped_spring(p_multi, 100.0, v_multi, 16.5, 0.01)
        assert 0.0 <= p_multi <= 100.0  # 临界阻尼绝不内部过冲

    assert p_single == pytest.approx(p_multi, abs=1e-6)
    assert v_single == pytest.approx(v_multi, abs=1e-6)


# ---------------------------------------------------------------------------
# 2. StyledScrollBar：边界弹性压缩 + 长度变化非线性补间
# ---------------------------------------------------------------------------


def test_scrollbar_handle_length_tweens_nonlinearly_on_range_change(qapp) -> None:
    bar = StyledScrollBar(orientation=Qt.Vertical)
    bar.resize(10, 300)
    bar.setPageStep(100)
    # 首次从不可滚变为可滚：直接落位，不从 0 开始动画
    bar.setRange(0, 200)
    bar.show()
    qapp.processEvents()

    initial_len = bar._get_effective_handle_size()
    assert initial_len == pytest.approx(100.0, abs=1.0)
    assert bar._handle_length_anim.state() != QPropertyAnimation.Running

    # 模拟条目激增（总长度突然变长 → 滑块应平滑缩短）
    bar.setRange(0, 900)
    assert bar._handle_length_anim.state() == QPropertyAnimation.Running
    assert bar._handle_length_anim.easingCurve().type() == QEasingCurve.OutCubic

    # 推进到动画中段：长度应严格位于初始值与目标值之间（非直接闪现）
    bar._handle_length_anim.setCurrentTime(bar._handle_length_anim.duration() // 2)
    mid_len = bar._get_effective_handle_size()
    target_short = bar._compute_target_handle_size()  # 300 * 100 / 1000 = 30
    assert target_short < mid_len < initial_len

    # 动画结束落到目标值，并结束前一轮防抖窗口以模拟独立的新一次范围变化
    bar._handle_length_anim.setCurrentTime(bar._handle_length_anim.duration())
    assert bar._get_effective_handle_size() == pytest.approx(target_short, abs=1.0)
    bar._clear_handle_debounce()

    # 模拟条目骤减（滑块从短到长非线性过渡）
    bar.setRange(0, 100)
    assert bar._handle_length_anim.state() == QPropertyAnimation.Running
    bar._handle_length_anim.setCurrentTime(bar._handle_length_anim.duration() // 2)
    grow_mid = bar._get_effective_handle_size()
    target_long = bar._compute_target_handle_size()  # 300 * 100 / 200 = 150
    assert target_short < grow_mid < target_long


def test_scrollbar_elastic_compression_at_top_and_bottom_boundaries(qapp) -> None:
    bar = StyledScrollBar(orientation=Qt.Vertical)
    bar.resize(10, 300)
    bar.setPageStep(100)
    bar.setRange(0, 200)
    bar.setValue(0)
    qapp.processEvents()

    normal_rect = bar._get_handle_rect()
    assert normal_rect.y() == pytest.approx(0.0, abs=0.5)
    assert normal_rect.height() == pytest.approx(100.0, abs=1.0)

    # 顶部越界（overscroll > 0）：贴顶锚定且长度弹性压缩
    bar.set_overscroll(36.0, limit=48.0)
    top_rect = bar._get_handle_rect()
    assert top_rect.y() == pytest.approx(0.0, abs=0.5)
    assert top_rect.height() < normal_rect.height() * 0.8

    # 底部越界（overscroll < 0）：贴底锚定且长度弹性压缩
    bar.setValue(bar.maximum())
    bar.set_overscroll(-36.0, limit=48.0)
    bottom_rect = bar._get_handle_rect()
    assert bottom_rect.height() < normal_rect.height() * 0.8
    assert bottom_rect.y() + bottom_rect.height() == pytest.approx(300.0, abs=0.5)

    # 恢复常态
    bar.set_overscroll(0.0, limit=48.0)
    restored_rect = bar._get_handle_rect()
    assert restored_rect.height() == pytest.approx(normal_rect.height(), abs=1.0)


# ---------------------------------------------------------------------------
# 3. 滚轮 / 触摸板 / 触摸三场景物理仿真与联动测试
# ---------------------------------------------------------------------------


def test_mouse_wheel_smooth_scroll_acceleration_and_boundary_bounce(qapp) -> None:
    area = _make_scrollable_area(qapp)
    vbar = area.verticalScrollBar()
    assert isinstance(vbar, StyledScrollBar)

    wf: _WheelSmoothScrollFilter = area.viewport()._smooth_wheel_filter
    assert wf is not None

    # 向下滚一格（angleDelta = -120）
    ev = _make_wheel_event(angle_delta=QPoint(0, -120))
    assert wf._handle_wheel_event(ev) is True
    assert wf._v_axis.mode == "wheel"
    assert wf._v_axis.target > 0.0

    # 步进若干帧：平滑推进到目标且无过冲
    now = time.perf_counter()
    for i in range(40):
        val, overscroll, _active = wf._v_axis.step(vbar, 42.0, 0.016, now + i * 0.016)
        if val is not None:
            vbar.setValue(val)
    assert vbar.value() > 0
    assert wf._v_axis.overscroll == pytest.approx(0.0, abs=0.2)

    # 回到顶部，继续向上滚轮 → 触发顶部弹性偏移并同步压缩滚动条
    vbar.setValue(0)
    wf._v_axis.stop()
    ev_top = _make_wheel_event(angle_delta=QPoint(0, 120))
    assert wf._handle_wheel_event(ev_top) is True
    now = time.perf_counter()
    max_overscroll = 0.0
    min_bar_len = vbar._get_handle_rect().height()
    for i in range(60):
        _val, ov, _active = wf._v_axis.step(vbar, 42.0, 0.016, now + i * 0.016)
        wf._sync_overscroll_visuals()
        max_overscroll = max(max_overscroll, ov)
        min_bar_len = min(min_bar_len, vbar._get_handle_rect().height())

    assert max_overscroll > 5.0
    assert min_bar_len < vbar._compute_target_handle_size() - 2.0
    # 最终平稳回弹到 0 且卸载 QGraphicsEffect
    assert wf._v_axis.overscroll == pytest.approx(0.0, abs=0.2)
    assert area.viewport().graphicsEffect() is None
    wf.stop()


def test_touchpad_direct_tracking_rubber_band_and_inertial_coast(qapp) -> None:
    area = _make_scrollable_area(qapp)
    vbar = area.verticalScrollBar()
    wf: _WheelSmoothScrollFilter = area.viewport()._smooth_wheel_filter

    # 触摸板 ScrollBegin + ScrollUpdate：应 1:1 即时响应
    ev1 = _make_wheel_event(pixel_delta=QPoint(0, -40), phase=Qt.ScrollBegin)
    assert wf._handle_wheel_event(ev1) is True
    assert vbar.value() == 40

    ev2 = _make_wheel_event(pixel_delta=QPoint(0, -45), phase=Qt.ScrollUpdate)
    assert wf._handle_wheel_event(ev2) is True
    assert vbar.value() == 85

    # ScrollEnd 离手 → 切入惯性滑行，值继续惯性增长
    before_coast = vbar.value()
    ev_end = _make_wheel_event(pixel_delta=QPoint(0, 0), phase=Qt.ScrollEnd)
    assert wf._handle_wheel_event(ev_end) is True
    assert wf._v_axis.mode == "touchpad_coast"

    now = time.perf_counter()
    for i in range(40):
        val, _ov, _active = wf._v_axis.step(vbar, 42.0, 0.016, now + i * 0.016)
        if val is not None:
            vbar.setValue(val)
    assert vbar.value() > before_coast

    # 在顶部用触摸板继续向上拉 → 实时橡皮筋拉出 & 滚动条压缩，松手回弹
    wf.stop()
    vbar.setValue(0)
    ev_pull = _make_wheel_event(pixel_delta=QPoint(0, 60), phase=Qt.ScrollUpdate)
    assert wf._handle_wheel_event(ev_pull) is True
    assert wf._v_axis.overscroll > 10.0
    assert vbar._overscroll_offset > 10.0
    assert isinstance(area.viewport().graphicsEffect(), _ContentOverscrollEffect)

    # 离手回弹
    ev_release = _make_wheel_event(pixel_delta=QPoint(0, 0), phase=Qt.ScrollEnd)
    wf._handle_wheel_event(ev_release)
    now = time.perf_counter()
    for i in range(60):
        _val, _ov, _active = wf._v_axis.step(vbar, 42.0, 0.016, now + i * 0.016)
        wf._sync_overscroll_visuals()
    assert wf._v_axis.overscroll == pytest.approx(0.0, abs=0.2)
    assert vbar._overscroll_offset == pytest.approx(0.0, abs=0.1)
    assert area.viewport().graphicsEffect() is None
    wf.stop()


def test_touch_scroller_profile_and_qscrollevent_overshoot_sync(qapp) -> None:
    area = _make_scrollable_area(qapp)
    vbar = area.verticalScrollBar()
    wf: _WheelSmoothScrollFilter = area.viewport()._smooth_wheel_filter

    # 验证 QScroller 已启用真实触摸边界弹性参数
    scroller = QScroller.scroller(area.viewport())
    props = scroller.scrollerProperties()
    assert props.scrollMetric(QScrollerProperties.OvershootDragDistanceFactor) > 0.0
    assert props.scrollMetric(QScrollerProperties.OvershootScrollDistanceFactor) > 0.0
    assert props.scrollMetric(QScrollerProperties.OvershootScrollTime) > 0.0

    # 模拟触摸拖拽越过顶部边界产生的 QScrollEvent（overshoot.y < 0 → 内容向下移、滑块贴顶压缩）
    scroll_ev = QScrollEvent(QPointF(0.0, 0.0), QPointF(0.0, -30.0), QScrollEvent.ScrollUpdated)
    wf.eventFilter(area.viewport(), scroll_ev)
    assert vbar._overscroll_offset > 5.0
    assert isinstance(area.viewport().graphicsEffect(), _ContentOverscrollEffect)

    # 触摸结束 → 弹性归零
    finish_ev = QScrollEvent(QPointF(0.0, 0.0), QPointF(0.0, 0.0), QScrollEvent.ScrollFinished)
    wf.eventFilter(area.viewport(), finish_ev)
    assert vbar._overscroll_offset == pytest.approx(0.0, abs=0.1)
    assert area.viewport().graphicsEffect() is None


def test_floating_external_scrollbar_receives_overscroll_sync(qapp) -> None:
    scroll = QScrollArea()
    scroll.resize(260, 300)
    content = QWidget()
    content.setFixedSize(240, 1500)
    scroll.setWidget(content)
    scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    scroll.show()
    qapp.processEvents()

    floating_bar = StyledScrollBar(orientation=Qt.Vertical)
    floating_bar.resize(10, 280)
    native_vbar = scroll.verticalScrollBar()
    floating_bar.setPageStep(native_vbar.pageStep())
    floating_bar.setRange(native_vbar.minimum(), native_vbar.maximum())
    qapp.processEvents()

    StyledScrollArea.apply_to(scroll, enable_mouse_drag=False, vertical_scrollbar=floating_bar)
    wf: _WheelSmoothScrollFilter = scroll.viewport()._smooth_wheel_filter

    # 在顶部用触摸板向上拉 → 浮动滚动条同步收到边界弹性压缩
    ev = _make_wheel_event(pixel_delta=QPoint(0, 50), phase=Qt.ScrollUpdate)
    assert wf._handle_wheel_event(ev) is True
    assert floating_bar._overscroll_offset > 8.0
    assert floating_bar._get_handle_rect().height() < floating_bar._compute_target_handle_size()
    wf.stop()
    assert floating_bar._overscroll_offset == pytest.approx(0.0, abs=0.1)


def test_reverse_wheel_during_bottom_overscroll_never_jumps_scrollbar_to_top(qapp) -> None:
    """回归：底部边界弹性回弹过程中立即反向向上滚轮，滚动条绝不闪现到顶部。"""
    area = _make_scrollable_area(qapp, viewport_h=300, content_h=1800)
    vbar = area.verticalScrollBar()
    assert isinstance(vbar, StyledScrollBar)
    wf: _WheelSmoothScrollFilter = area.viewport()._smooth_wheel_filter

    # 滚到底部并继续向下滚轮，进入底部弹性状态（overscroll < 0）
    vbar.setValue(vbar.maximum())
    wf._v_axis.stop()
    ev_down = _make_wheel_event(angle_delta=QPoint(0, -120))
    assert wf._handle_wheel_event(ev_down) is True

    # 推进若干帧使弹性已进入回弹阶段（overscroll < 0 且 overscroll_vel > 0）
    now = time.perf_counter()
    for i in range(10):
        _val, _ov, _active = wf._v_axis.step(vbar, 42.0, 0.016, now + i * 0.016)
        wf._sync_overscroll_visuals()
    assert wf._v_axis.overscroll < -1.0
    assert wf._v_axis.overscroll_vel > 0.0

    # 立即反向向上滚轮
    ev_up = _make_wheel_event(angle_delta=QPoint(0, 120))
    assert wf._handle_wheel_event(ev_up) is True
    assert wf._v_axis.overscroll == pytest.approx(0.0, abs=0.1)
    assert wf._v_axis.overscroll_vel == pytest.approx(0.0, abs=0.1)

    # 后续每一帧：overscroll 绝不能翻正，滑块 y 坐标始终停留在底部附近平滑上移（绝不闪现到 0）
    bottom_y_before = vbar._get_handle_rect().y()
    assert bottom_y_before > 180.0
    now2 = time.perf_counter()
    for i in range(40):
        val, ov, _active = wf._v_axis.step(vbar, 42.0, 0.016, now2 + i * 0.016)
        if val is not None:
            vbar.setValue(val)
        wf._sync_overscroll_visuals()
        assert ov <= 0.0
        assert vbar._get_handle_rect().y() > 150.0

    assert vbar.value() < vbar.maximum()
    wf.stop()

