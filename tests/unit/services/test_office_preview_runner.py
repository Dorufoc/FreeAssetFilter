# -*- coding: utf-8 -*-
"""``OfficePreviewRunner`` 单元测试：验证异步投递、令牌回传与收尾。

真实线程 + 假服务；不接触 Office，也不依赖真实处理器。
"""

from __future__ import annotations

import time
from typing import Any, List, Optional, Tuple

import pytest
from PySide6.QtCore import QCoreApplication, QEventLoop, QTimer
from PySide6.QtTest import QSignalSpy

from sopeek.core.native.bridges.office_preview_handler import PreviewHandlerError
from sopeek.services import office_preview_runner as runner_mod

pytestmark = pytest.mark.unit


class _FakeSession:
    """记录调用参数的假会话。"""

    def __init__(self) -> None:
        self.open_calls: List[Tuple[str, int, Tuple[int, int, int, int]]] = []
        self.resize_calls: List[Tuple[int, int, int, int]] = []
        self.key_calls: List[int] = []
        self.refresh_calls: int = 0
        self.focus_calls: int = 0
        self.closed: int = 0

    def open(self, path: str, parent_hwnd: int, rect: Tuple[int, int, int, int]) -> None:
        self.open_calls.append((path, parent_hwnd, rect))

    def resize(self, rect: Tuple[int, int, int, int]) -> None:
        self.resize_calls.append(rect)

    def dispatch_key(self, virtual_key: int, scancode: int = 0) -> bool:
        self.key_calls.append(virtual_key)
        return True

    def refresh_surface(self) -> int:
        self.refresh_calls += 1
        return 1

    def set_focus(self) -> bool:
        self.focus_calls += 1
        return True

    def apply_visuals(self, background_rgb: int, text_rgb: int) -> bool:
        return True

    def close(self) -> None:
        self.closed += 1


class _FakeService:
    """可注入失败/成功的假服务。"""

    def __init__(self, error: Optional[Exception] = None) -> None:
        self.session = _FakeSession()
        self.error = error

    def create_session(self) -> _FakeSession:
        if self.error is not None:
            raise self.error
        return self.session


class _NoopSuppressor:
    """替代真实白闪抑制线程，避免测试枚举系统窗口。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.hidden = 0

    def start(self) -> None:
        return None

    def stop(self) -> None:
        return None

    def is_alive(self) -> bool:
        return False


@pytest.fixture(autouse=True)
def _no_suppressor(monkeypatch: pytest.MonkeyPatch) -> None:
    """把抑制线程替换为空实现。"""
    monkeypatch.setattr(runner_mod, "_FrameSuppressor", _NoopSuppressor)


def _wait_signal(spy: QSignalSpy, timeout_ms: int = 5000) -> bool:
    """轮询等待信号（``QSignalSpy.wait`` 在本环境不派发跨线程排队信号）。"""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if spy.count():
            return True
        _spin(20)
    return bool(spy.count())


def test_open_waits_for_late_document_window(qapp: Any) -> None:
    """处理器返回时若子窗口尚未就绪，等待刷新成功再通知视图。"""
    class LateSession(_FakeSession):
        def refresh_surface(self) -> int:
            self.refresh_calls += 1
            return int(self.refresh_calls >= 3)

    service = _FakeService()
    service.session = LateSession()
    runner = runner_mod.OfficePreviewRunner(service)
    spy = QSignalSpy(runner.opened)
    try:
        runner.start(8, 'late.pptx', 123, (0, 0, 800, 600))
        assert _wait_signal(spy)
        assert service.session.refresh_calls >= 3
        assert spy.at(0) == [8, '']
    finally:
        runner.shutdown()


def test_start_opens_session_on_worker_thread(qapp: Any) -> None:
    service = _FakeService()
    runner = runner_mod.OfficePreviewRunner(service)
    spy = QSignalSpy(runner.opened)
    try:
        runner.start(7, r"D:\docs\a.docx", 123, (0, 0, 800, 600))
        assert _wait_signal(spy)
        token, error = spy.at(0)
        assert int(token) == 7
        assert error == ""
        assert service.session.open_calls == [(r"D:\docs\a.docx", 123, (0, 0, 800, 600))]
        assert service.session.focus_calls == 1
    finally:
        runner.shutdown()


def test_open_failure_reports_error_text(qapp: Any) -> None:
    service = _FakeService(
        error=PreviewHandlerError("dopreview", -2147467259, "预览组件返回失败")
    )
    runner = runner_mod.OfficePreviewRunner(service)
    spy = QSignalSpy(runner.opened)
    try:
        runner.start(3, r"D:\docs\b.pptx", 55, (0, 0, 10, 10))
        assert _wait_signal(spy)
        _token, error = spy.at(0)
        assert "0x80004005" in error
    finally:
        runner.shutdown()


def test_forwarded_commands_reach_session(qapp: Any) -> None:
    service = _FakeService()
    runner = runner_mod.OfficePreviewRunner(service)
    spy = QSignalSpy(runner.opened)
    try:
        runner.start(1, r"D:\docs\c.xlsx", 9, (0, 0, 100, 100))
        assert _wait_signal(spy)
        session = service.session
        runner.resize((0, 0, 200, 150))
        runner.dispatch_key(0x28)
        runner.focus()
        runner.refresh()
        assert _wait_until(lambda: bool(session.resize_calls))
        assert _wait_until(lambda: bool(session.key_calls))
        assert _wait_until(lambda: session.focus_calls >= 2)
        assert _wait_until(lambda: session.refresh_calls >= 1)
        assert session.resize_calls == [(0, 0, 200, 150)]
        assert session.key_calls == [0x28]
        runner.shutdown()
        assert _wait_until(lambda: session.closed >= 1)
    finally:
        runner.shutdown()


def test_shutdown_stops_thread(qapp: Any) -> None:
    service = _FakeService()
    runner = runner_mod.OfficePreviewRunner(service)
    spy = QSignalSpy(runner.opened)
    try:
        runner.start(1, r"D:\docs\d.docx", 1, (0, 0, 5, 5))
        assert _wait_signal(spy)
    finally:
        runner.shutdown()
    assert runner._thread.isRunning() is False


def test_close_before_open_finishes_does_not_raise(qapp: Any) -> None:
    service = _FakeService()
    runner = runner_mod.OfficePreviewRunner(service)
    try:
        runner.start(1, r"D:\docs\e.docx", 1, (0, 0, 5, 5))
        runner.close()
        runner.close()
        _spin(120)
        assert runner.is_started is False
    finally:
        runner.shutdown()


def _spin(duration_ms: int) -> None:
    """跑一小段事件循环，让排队信号有机会送达。"""
    loop = QEventLoop()
    QTimer.singleShot(int(duration_ms), loop.quit)
    loop.exec()
    QCoreApplication.processEvents()


def _wait_until(predicate: Any, timeout_ms: int = 3000) -> bool:
    """轮询条件直到成立或超时。"""
    deadline = time.monotonic() + timeout_ms / 1000.0
    while time.monotonic() < deadline:
        if predicate():
            return True
        _spin(20)
    return bool(predicate())
