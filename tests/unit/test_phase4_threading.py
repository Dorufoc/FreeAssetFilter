#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 4（全链路多线程与 GIL 解放）专项回归测试。"""

from __future__ import annotations

import threading
import time
from unittest.mock import MagicMock, patch


def test_platform_threads_decode_never_uses_time_critical() -> None:
    """performance 档下 decode 后台线程绝不能被设为 TIME_CRITICAL(15)，应降为 BELOW_NORMAL(-1)。"""
    from sopeek.core.native import platform_threads as pt

    priorities: list[int] = []
    with (
        patch.object(pt, "get_current_thread_handle", return_value=123),
        patch.object(pt, "set_thread_throttling", return_value=True),
        patch.object(
            pt,
            "detect_cpu_topology",
            return_value={"available": True, "p_core_ids": [1], "e_core_ids": [2]},
        ),
        patch.object(pt, "pin_thread_to_cpu_set", return_value=True),
        patch.object(pt, "register_mmcss", return_value=None) as mock_mmcss,
        patch.object(
            pt,
            "set_thread_priority",
            side_effect=lambda _h, p: (priorities.append(p), True)[1],
        ),
    ):
        pt.configure_worker_thread(role="decode", mode="performance")

    assert priorities == [-1]
    mock_mmcss.assert_not_called()


def test_office_preview_runner_close_stops_suppressor_non_blocking(qapp) -> None:
    """OfficePreviewRunner.close() 必须以 wait=False 停止抑制线程，防止主线程阻塞 1s。"""
    from sopeek.services.office_preview_runner import OfficePreviewRunner

    runner = OfficePreviewRunner(MagicMock())
    calls: list[bool] = []
    runner._stop_suppressor = lambda *, wait=True: calls.append(wait)
    try:
        runner.close()
        assert calls == [False]
    finally:
        runner.shutdown(timeout_ms=200)


def test_mpv_manager_gpu_drain_does_not_register_permanent_heartbeat() -> None:
    """MPVManager._register_gpu_drain_callback 不再向 HeartbeatManager 注册常驻回调。"""
    from sopeek.core.managers.heartbeat_manager import HeartbeatManager
    from sopeek.core.managers.mpv_manager import MPVManager

    hm = HeartbeatManager()
    mgr = MPVManager()
    mgr._register_gpu_drain_callback()
    assert "mpv_gpu_drain" not in hm._callbacks


def test_heartbeat_drain_pending_queue_respects_frame_time_budget() -> None:
    """_drain_pending_queue 超过单帧 4ms 时间预算时应将剩余回调留待下一帧。"""
    from sopeek.core.managers.heartbeat_manager import HeartbeatManager

    hm = HeartbeatManager()
    executed: list[int] = []

    def slow_cb(i: int) -> None:
        executed.append(i)
        time.sleep(0.005)

    for idx in range(4):
        hm.request_main_thread(lambda i=idx: slow_cb(i), priority=2)

    hm._drain_pending_queue()
    assert 1 <= len(executed) < 4
    # 排空剩余回调
    while hm._pending_calls:
        hm._drain_pending_queue()
    assert len(executed) == 4


def test_pools_snapshot_reports_inflight_and_shutdown_clears_inflight() -> None:
    """pools.snapshot() 应上报 inflight 计数，shutdown() 应清空 _INFLIGHT。"""
    from sopeek.core import pools

    pools.pool("io")
    snap = pools.snapshot()
    assert "io" in snap["pools"]
    assert "inflight" in snap["pools"]["io"]
    pools.shutdown(timeout_ms=500)
    assert len(pools._INFLIGHT) == 0


def test_ui_watchdog_attribute_stacks_safe_under_concurrent_append() -> None:
    """_attribute_stacks 快照迭代在并发 append 时不得抛出 RuntimeError。"""
    from sopeek.utils.ui_watchdog import UiWatchdog

    wd = UiWatchdog()
    stop = threading.Event()

    def writer() -> None:
        i = 0
        while not stop.is_set():
            wd._stack_ring.append((time.monotonic(), ((i, 1),)))
            i += 1

    t = threading.Thread(target=writer, daemon=True)
    t.start()
    try:
        for _ in range(30):
            now = time.monotonic()
            wd._attribute_stacks(now - 0.1, now + 0.1, 20.0)
    finally:
        stop.set()
        t.join(timeout=1.0)
