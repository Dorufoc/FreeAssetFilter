# -*- coding: utf-8 -*-
"""全屏宿主键盘转发回归测试。

历史缺陷：宿主把按键 ``sendEvent`` 给内容控件；内容不处理时事件沿父链
冒泡回宿主，再次进入 ``keyPressEvent`` → 无限递归 → 原生栈溢出崩溃。
"""

from __future__ import annotations

from typing import Any

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget

pytestmark = pytest.mark.unit


def test_fullscreen_host_key_forward_does_not_recurse(qapp: Any) -> None:
    """内容控件不消费按键时，宿主转发一次后必须正常返回。"""
    from sopeek.ui.layout.preview.fullscreen_host import PreviewFullscreenHost

    host = PreviewFullscreenHost()
    content = QWidget()
    content.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    assert host.attach(content) is True
    host.show()
    qapp.processEvents()
    try:
        event = QKeyEvent(
            QEvent.Type.KeyPress,
            Qt.Key.Key_Backslash,
            Qt.KeyboardModifier.ControlModifier,
        )
        # 直接投递到宿主：修复前这里会栈溢出崩溃
        QApplication.sendEvent(host, event)
        assert host.content is content
    finally:
        host.exit_fullscreen()
        host.close()
        content.deleteLater()
        host.deleteLater()
        qapp.processEvents()


def test_fullscreen_host_lowers_and_restores_floating_pool_zorder(
    qapp: Any, monkeypatch: Any
) -> None:
    """进入分离全屏时全局浮窗应叠在宿主之下，退出后恢复全局置顶。"""
    from sopeek.ui.floating_pool_window import FloatingPoolWindow
    from sopeek.ui.layout.preview.fullscreen_host import (
        PreviewFullscreenHost,
        active_fullscreen_host,
    )

    zorder_calls: list[tuple[int, int]] = []
    monkeypatch.setattr(
        FloatingPoolWindow,
        "_win32_set_window_zorder",
        staticmethod(lambda hwnd, after: zorder_calls.append((hwnd, after)) or True),
    )

    floating = FloatingPoolWindow()
    host = PreviewFullscreenHost()
    content = QWidget()
    floating.show()
    qapp.processEvents()
    zorder_calls.clear()

    try:
        assert floating.is_under_fullscreen is False
        assert host.attach(content) is True
        host.show_fullscreen()
        qapp.processEvents()

        assert active_fullscreen_host() is host
        assert floating.is_under_fullscreen is True
        # Windows 上应先移除 TOPMOST (-2) 再插在全屏宿主句柄之后
        if zorder_calls:
            insert_afters = [after for _, after in zorder_calls]
            assert -2 in insert_afters
            host_hwnd = FloatingPoolWindow._native_hwnd(host)
            if host_hwnd is not None:
                assert host_hwnd in insert_afters

        zorder_calls.clear()
        host.exit_fullscreen()
        qapp.processEvents()

        assert active_fullscreen_host() is None
        assert floating.is_under_fullscreen is False
        if zorder_calls:
            assert any(after == -1 for _, after in zorder_calls)
    finally:
        host.exit_fullscreen()
        host.close()
        for attr in ("_theme_conn", "_colors_conn"):
            conn = getattr(floating, attr, None)
            if conn is not None:
                from PySide6.QtCore import QObject
                try:
                    QObject.disconnect(conn)
                except (RuntimeError, TypeError):
                    pass
        floating.close()
        content.deleteLater()
        host.deleteLater()
        floating.deleteLater()
        qapp.processEvents()


def test_floating_pool_shown_during_fullscreen_starts_under_host(
    qapp: Any, monkeypatch: Any
) -> None:
    """分离全屏已开启后才延迟创建的全局浮窗，显示时应立即叠在全屏宿主之下。"""
    from sopeek.ui.floating_pool_window import FloatingPoolWindow
    from sopeek.ui.layout.preview.fullscreen_host import PreviewFullscreenHost

    monkeypatch.setattr(
        FloatingPoolWindow,
        "_win32_set_window_zorder",
        staticmethod(lambda hwnd, after: True),
    )

    host = PreviewFullscreenHost()
    content = QWidget()
    floating: Any = None
    try:
        assert host.attach(content) is True
        host.show_fullscreen()
        qapp.processEvents()

        floating = FloatingPoolWindow()
        floating.show()
        qapp.processEvents()

        assert floating.is_under_fullscreen is True

        host.exit_fullscreen()
        qapp.processEvents()
        assert floating.is_under_fullscreen is False
    finally:
        host.exit_fullscreen()
        host.close()
        if floating is not None:
            for attr in ("_theme_conn", "_colors_conn"):
                conn = getattr(floating, attr, None)
                if conn is not None:
                    from PySide6.QtCore import QObject
                    try:
                        QObject.disconnect(conn)
                    except (RuntimeError, TypeError):
                        pass
            floating.close()
            floating.deleteLater()
        content.deleteLater()
        host.deleteLater()
        qapp.processEvents()
