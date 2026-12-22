# -*- coding: utf-8 -*-
"""全屏浮动岛视频播放控制条单元测试。

覆盖：
1. 浮动岛视觉尺寸、水平居中、底边距、圆角与软阴影画布留白；
2. 位移 / 缩放 / 非线性透明度动画，以及中途反向接续与点击即刻落位；
3. 触发逻辑（画面移动防抖唤醒、底部热区唤醒、悬停常显锁定、拖动进度条锁定、
   主动唤醒与焦点守卫失焦收起）。
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QEasingCurve, QPoint, QRect, Qt
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QVBoxLayout, QWidget

pytestmark = pytest.mark.unit


def _make_embedded_bar(qapp: Any):
    """创建挂在父布局中的 StyledPlayerBar，便于进出浮动岛模式测试。"""
    from sopeek.ui.components.styled_player_bar import StyledPlayerBar

    host = QWidget()
    host.resize(800, 600)
    layout = QVBoxLayout(host)
    surface = QWidget(host)
    bar = StyledPlayerBar(host)
    layout.addWidget(surface, 1)
    layout.addWidget(bar)
    host.show()
    qapp.processEvents()
    return host, surface, bar


def test_floating_island_geometry_and_visual_mode(qapp: Any) -> None:
    """进入浮动模式后应以居中浮动岛形态定位，退出后完整还原内嵌布局。"""
    from sopeek.ui.components.styled_player_bar import (
        _ISLAND_BOTTOM_GAP,
        _ISLAND_MAX_WIDTH,
        _ISLAND_MIN_WIDTH,
        _ISLAND_RADIUS,
    )

    host, surface, bar = _make_embedded_bar(qapp)
    screen_geo = QRect(0, 0, 1920, 1080)
    try:
        assert bar._floating_mode is False

        bar.enter_floating_mode(surface, screen_geo)
        qapp.processEvents()

        container = bar._float_container
        assert container is not None
        assert bar._floating_mode is True
        assert container._radius == _ISLAND_RADIUS

        island_global = container.island_global_rect()
        # 居中悬浮岛，宽度在合理区间内而非撑满整屏
        assert _ISLAND_MIN_WIDTH <= island_global.width() <= _ISLAND_MAX_WIDTH
        assert island_global.width() < screen_geo.width() - 200
        # 水平居中（误差 <= 1px）
        assert abs(island_global.center().x() - screen_geo.center().x()) <= 1
        # 底边距屏幕底边精确为 _ISLAND_BOTTOM_GAP，容器底边不越屏
        screen_bottom = screen_geo.y() + screen_geo.height()
        island_bottom = island_global.y() + island_global.height()
        assert screen_bottom - island_bottom == _ISLAND_BOTTOM_GAP
        container_bottom = container.y() + container.height()
        assert container_bottom == screen_bottom

        # 验证过渡帧与落位帧渲染无异常
        container.revealProgress = 0.5
        mid_pix = container.grab()
        assert not mid_pix.isNull()
        container.settle_visible()
        qapp.processEvents()
        assert bar.isVisible()
        settled_pix = container.grab()
        assert not settled_pix.isNull()

        # 退出浮动模式后恢复原父布局与内嵌绘制模式
        bar.exit_floating_mode()
        qapp.processEvents()
        assert bar._float_container is None
        assert bar._floating_mode is False
        assert bar.parentWidget() is host
    finally:
        bar.exit_floating_mode()
        bar._osd_widget.close()
        bar._osd_widget.deleteLater()
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_floating_island_nonlinear_animation_and_smooth_reversal(qapp: Any) -> None:
    """验证非线性缓动曲线、透明度非线性映射、中途反向接续与点击即刻落位。"""
    host, surface, bar = _make_embedded_bar(qapp)
    screen_geo = QRect(0, 0, 1920, 1080)
    try:
        bar.enter_floating_mode(surface, screen_geo)
        container = bar._float_container
        assert container is not None

        # 入场动画应为 BezierSpline 非线性减速曲线
        assert container._reveal_anim.easingCurve().type() == QEasingCurve.BezierSpline
        assert container._anim_direction == 1
        enter_alpha = container._effective_opacity(0.5)

        # 模拟入场落位后开始出场，并检查加速非线性曲线与透明度曲线差异
        container.settle_visible()
        assert container.revealProgress == pytest.approx(1.0)
        assert bar.isVisible()

        container.hide_with_animation()
        assert container._reveal_anim.easingCurve().type() == QEasingCurve.BezierSpline
        assert container._anim_direction == -1
        exit_alpha = container._effective_opacity(0.5)
        assert enter_alpha > 0.5 > exit_alpha

        # 模拟隐藏到一半（0.55）时中途反向唤醒：不应归零闪跳，应从 0.55 向上接续
        container._reveal_anim.stop()
        container._reveal_progress = 0.55
        container.show_with_animation()
        assert container._reveal_anim.startValue() == pytest.approx(0.55)
        assert container._reveal_anim.endValue() == pytest.approx(1.0)
        assert container._target_visible is True
    finally:
        bar.exit_floating_mode()
        bar._osd_widget.close()
        bar._osd_widget.deleteLater()
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_floating_island_trigger_logic_and_interaction_locks(
    qapp: Any, monkeypatch: Any
) -> None:
    """验证画面移动防抖唤醒、底部热区唤醒、悬停/拖拽锁定与焦点守卫。"""
    host, surface, bar = _make_embedded_bar(qapp)
    screen_geo = QRect(0, 0, 1920, 1080)
    fake_cursor = [QPoint(960, 400)]
    monkeypatch.setattr(QCursor, "pos", staticmethod(lambda: fake_cursor[0]))

    try:
        bar.enter_floating_mode(surface, screen_geo)
        container = bar._float_container
        assert container is not None
        container.settle_visible()

        # 先手动进入隐藏态（光标静止在画面中央）
        bar._on_float_idle_timeout()
        assert bar._float_bar_visible is False
        container._reveal_anim.stop()
        container._reveal_progress = 0.0
        container.hide()

        # 1) 微小抖动（2px < 6px 阈值）不应误唤醒
        bar._float_last_cursor_pos = QPoint(960, 400)
        bar._float_move_accum = 0.0
        fake_cursor[0] = QPoint(962, 400)
        bar._check_float_mouse_position()
        assert bar._float_bar_visible is False

        # 2) 画面内有效鼠标移动（>= 6px）应立即唤醒浮动岛并启动空闲计时
        fake_cursor[0] = QPoint(980, 400)
        bar._check_float_mouse_position()
        assert bar._float_bar_visible is True
        assert bar._float_hide_timer is not None
        assert bar._float_hide_timer.isActive() is True

        # 3) 光标移到浮动岛卡片内部：停止隐藏定时器，空闲超时也不得隐藏
        container.settle_visible()
        island_center = container.island_global_rect().center()
        fake_cursor[0] = island_center
        bar._check_float_mouse_position()
        assert bar._float_hide_timer.isActive() is False
        bar._on_float_idle_timeout()
        assert bar._float_bar_visible is True

        # 4) 拖动进度条期间即使光标移到画面上方也不隐藏；松手后恢复倒计时
        fake_cursor[0] = QPoint(960, 200)
        bar._on_progress_pressed()
        bar._check_float_mouse_position()
        assert bar._float_hide_timer.isActive() is False
        bar._on_float_idle_timeout()
        assert bar._float_bar_visible is True

        bar._on_progress_released()
        assert bar._float_hide_timer.isActive() is True

        # 5) 底部热区进入唤醒
        bar._on_float_idle_timeout()
        assert bar._float_bar_visible is False
        container._reveal_anim.stop()
        container._reveal_progress = 0.0
        container.hide()

        bar._float_was_in_bottom_zone = False
        bar._float_last_cursor_pos = QPoint(300, 1050)
        fake_cursor[0] = QPoint(300, 1050)
        bar._check_float_mouse_position()
        assert bar._float_bar_visible is True

        # 6) 焦点守卫拒绝时：主动唤醒被拦截，且已显示的浮动岛自动收起
        bar.set_float_focus_guard(lambda: False)
        fake_cursor[0] = QPoint(200, 200)
        bar._check_float_mouse_position()
        assert bar._float_bar_visible is False

        bar.reveal_float_bar()
        assert bar._float_bar_visible is False

        # 恢复焦点守卫后主动唤醒生效
        bar.set_float_focus_guard(lambda: True)
        bar.reveal_float_bar()
        assert bar._float_bar_visible is True
    finally:
        bar.exit_floating_mode()
        bar._osd_widget.close()
        bar._osd_widget.deleteLater()
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_embedded_player_bar_background_is_transparent(qapp: Any) -> None:
    """非全屏内嵌模式下底部控制栏背景应保持透明，不绘制纯色背景填充。"""
    from PySide6.QtGui import QImage, QRegion
    from PySide6.QtWidgets import QWidget

    host, _surface, bar = _make_embedded_bar(qapp)
    try:
        assert bar._floating_mode is False
        assert bar.autoFillBackground() is False

        img = QImage(bar.size(), QImage.Format_ARGB32_Premultiplied)
        img.fill(Qt.transparent)
        bar.render(img, QPoint(0, 0), QRegion(), QWidget.RenderFlag.DrawChildren)

        # 避开顶部 1px 分隔线与内部按钮/滑块，采样左右留白底角像素应完全透明
        left_bottom = img.pixelColor(2, bar.height() - 2)
        right_bottom = img.pixelColor(bar.width() - 3, bar.height() - 2)
        assert left_bottom.alpha() == 0
        assert right_bottom.alpha() == 0
    finally:
        bar._osd_widget.close()
        bar._osd_widget.deleteLater()
        host.close()
        host.deleteLater()
        qapp.processEvents()
