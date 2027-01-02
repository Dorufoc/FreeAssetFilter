# -*- coding: utf-8 -*-
"""StyledToast 与 ToastHost 组件单元测试。"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QEvent, QPointF
from PySide6.QtGui import QEnterEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QWidget

from sopeek.ui.components.styled_toast import StyledToast, ToastHost

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


def test_toast_action_button_triggers_callback_and_dismiss(
    qapp: Any,
) -> None:
    """点击操作按钮应触发一次 action_clicked 与 on_action，并关闭通知（不触发 on_dismiss）。"""
    host = QWidget()
    host.resize(360, 480)
    host.show()
    qapp.processEvents()
    try:
        actions: list[str] = []
        dismisses: list[str] = []
        toast = StyledToast(
            '已移除 "demo.png"',
            variant="danger",
            duration_ms=5000,
            action_text="撤回",
            on_action=lambda: actions.append("undo"),
            on_dismiss=lambda: dismisses.append("expired"),
            parent=host,
        )
        toast.action_clicked.connect(lambda: actions.append("signal"))
        toast.setFixedWidth(340)
        toast.show()
        toast.start_countdown()
        qapp.processEvents()

        btn = toast.action_button()
        assert btn is not None
        assert btn.text() == "撤回"
        btn.click()
        # 二次点击幂等保护
        btn.click()
        QTest.qWait(260)
        qapp.processEvents()

        assert actions == ["signal", "undo"]
        assert dismisses == []
        assert toast.is_closing() is True
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_toast_hover_pauses_and_resumes_countdown(qapp: Any) -> None:
    """鼠标悬停时暂停倒计时，移出后继续倒计时。"""
    host = QWidget()
    host.resize(360, 480)
    host.show()
    qapp.processEvents()
    try:
        toast = StyledToast(
            "测试暂停",
            duration_ms=2000,
            pause_on_hover=True,
            parent=host,
        )
        toast.setFixedWidth(340)
        toast.show()
        toast.start_countdown()
        QTest.qWait(120)
        qapp.processEvents()

        enter_ev = QEnterEvent(QPointF(10, 10), QPointF(10, 10), QPointF(10, 10))
        toast.enterEvent(enter_ev)
        assert toast.is_paused() is True
        paused_rem = toast.remaining_ms()
        QTest.qWait(180)
        qapp.processEvents()
        # 暂停期间剩余时间不应继续减少
        assert abs(toast.remaining_ms() - paused_rem) < 5.0

        toast.leaveEvent(QEvent(QEvent.Type.Leave))
        assert toast.is_paused() is False
        QTest.qWait(150)
        qapp.processEvents()
        assert toast.remaining_ms() < paused_rem - 60.0
        toast.dismiss(animated=False)
    finally:
        host.close()
        host.deleteLater()
        qapp.processEvents()


def test_toast_host_banner_mode_positions_at_bottom_and_caps_stack(
    qapp: Any,
) -> None:
    """banner 模式应贴合宿主底端居中铺宽，并按 max_visible 淘汰最旧通知。"""
    parent = QWidget()
    parent.resize(380, 500)
    parent.show()
    qapp.processEvents()
    try:
        host = ToastHost(
            parent,
            mode="banner",
            max_visible=2,
            margin_x=10,
            margin_bottom=10,
            gap=6,
        )
        t1 = host.show_toast("第一条", duration_ms=0, action_text="撤回")
        t2 = host.show_toast("第二条", duration_ms=0, action_text="撤回")
        t3 = host.show_toast("第三条", duration_ms=0, action_text="撤回")
        QTest.qWait(260)
        qapp.processEvents()

        active = host.active_toasts()
        assert len(active) == 2
        assert t1 not in active
        assert t2 in active and t3 in active
        # 最新一条（t3）应在最底部，t2 在其上方
        assert t3.y() > t2.y()
        # 宽度应铺满父容器减去左右边距（考虑阴影留白）
        assert t3.width() >= parent.width() - 20
        host.dismiss_all(animated=False)
    finally:
        parent.close()
        parent.deleteLater()
        qapp.processEvents()


def test_toast_countdown_expires_and_fires_on_dismiss(qapp: Any) -> None:
    """倒计时归零后自动收起并回调 on_dismiss。"""
    parent = QWidget()
    parent.resize(360, 480)
    parent.show()
    qapp.processEvents()
    try:
        dismissed: list[bool] = []
        toast = StyledToast(
            "短倒计时",
            duration_ms=160,
            pause_on_hover=False,
            on_dismiss=lambda: dismissed.append(True),
            parent=parent,
        )
        toast.setFixedWidth(320)
        toast.show()
        toast.start_countdown()
        QTest.qWait(500)
        qapp.processEvents()

        assert toast.is_closing() is True, (
            f"paused={toast.is_paused()} rem={toast.remaining_ms()} "
            f"timer={toast._expiry_timer.isActive()}"
        )
        assert dismissed == [True]
    finally:
        parent.close()
        parent.deleteLater()
        qapp.processEvents()
