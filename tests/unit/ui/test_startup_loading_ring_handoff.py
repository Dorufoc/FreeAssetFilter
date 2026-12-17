"""启动圆环交接逻辑（不创建真实窗口）的单元测试。"""

from __future__ import annotations

import sys
from typing import Any

from sopeek.ui.main_window import MainWindow


class _FakeOverlay:
    size_variant = "lg"

    def __init__(self) -> None:
        self.spinner_enabled = True
        self.spinner_changes: list[bool] = []

    def set_spinner_enabled(self, enabled: bool) -> None:
        self.spinner_enabled = bool(enabled)
        self.spinner_changes.append(self.spinner_enabled)


class _FakeBridge:
    supports_loading_ring = True

    def __init__(self) -> None:
        self.alive = True
        self.created: tuple[Any, ...] | None = None

    def loading_ring_create(self, *args: Any) -> int:
        self.created = args
        return 4242

    def loading_ring_is_alive(self, handle: int) -> bool:
        return bool(handle) and self.alive


class _FakeHost:
    STARTUP_NATIVE_RING_WARMUP_ATTEMPTS = 4

    def __init__(self) -> None:
        self._startup_native_ring = 0
        self._startup_native_ring_attempted = False
        self._startup_native_ring_hiding = False
        self._startup_native_ring_started_at = 0.0
        self._startup_native_ring_warmup_attempts = 0
        self._startup_overlay = _FakeOverlay()
        self.bridge = _FakeBridge()
        self.warmups = 0
        self.polls = 0
        self.releases: list[int] = []

    def _loading_ring_bridge(self) -> _FakeBridge:
        return self.bridge

    def winId(self) -> int:
        return 0x12345

    def _startup_ring_color_rgb(self) -> int:
        return 0x336699

    def _start_startup_native_ring_warmup(self) -> None:
        self.warmups += 1

    def _start_startup_native_ring_poll(self) -> None:
        self.polls += 1

    def _stop_startup_native_ring_poll(self) -> None:
        self.polls = 0

    def _release_startup_native_ring(self, wait_ms: int = 0) -> None:
        self.releases.append(wait_ms)
        self._startup_native_ring = 0


def test_create_keeps_qt_spinner_until_native_has_a_frame(
    monkeypatch: Any,
) -> None:
    """原生句柄创建后先等首帧存活确认，避免两只环同时闪一下。"""
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.delenv("SPK_DISABLE_NATIVE_LOADING_RING", raising=False)
    host = _FakeHost()

    MainWindow._ensure_startup_native_ring(host)  # type: ignore[arg-type]

    assert host._startup_native_ring == 4242
    assert host.bridge.created is not None
    owner, diameter, stroke, color, samples, cycle = host.bridge.created
    assert owner == int(0x12345)
    assert diameter == 32.0
    assert stroke == 3.0
    assert color == 0x336699
    assert len(samples) == 1024
    assert cycle == 1400.0
    assert host._startup_overlay.spinner_enabled is True
    assert host.warmups == 1
    assert host.polls == 1


def test_native_alive_disables_qt_spinner() -> None:
    host = _FakeHost()
    host._startup_native_ring = 4242
    host._startup_overlay.spinner_enabled = True

    MainWindow._check_startup_native_ring_started(host)  # type: ignore[arg-type]

    assert host._startup_overlay.spinner_enabled is False
    assert host._startup_overlay.spinner_changes == [False]
    assert host._startup_native_ring == 4242


def test_native_never_alive_falls_back_to_qt_spinner() -> None:
    host = _FakeHost()
    host._startup_native_ring = 4242
    host.bridge.alive = False
    host._startup_overlay.spinner_enabled = True

    for _ in range(host.STARTUP_NATIVE_RING_WARMUP_ATTEMPTS):
        MainWindow._check_startup_native_ring_started(host)  # type: ignore[arg-type]

    assert host._startup_native_ring == 0
    assert host.releases == [0]
    assert host._startup_overlay.spinner_enabled is True
    assert host._startup_overlay.spinner_changes == [True]
