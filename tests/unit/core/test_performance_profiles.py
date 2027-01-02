#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""性能档位三档真实差异与默认开启硬件加速回归测试。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest

from sopeek.core.managers.heartbeat_manager import HeartbeatManager
from sopeek.core.managers.settings_manager_v2 import (
    DEFAULT_SETTINGS_V2,
    SettingsManagerV2,
)
from sopeek.core.native import platform_gpu, platform_threads, platform_timing
from sopeek.core.workers.system_thumbnail_scheduler import (
    STAGE_CACHE_ONLY,
    STAGE_EXTRACT,
    STAGE_FAST,
    SystemThumbnailScheduler,
)


def test_default_settings_balanced_perf_and_hw_accel_on() -> None:
    assert DEFAULT_SETTINGS_V2["performance"]["profile"] == "balanced"
    assert DEFAULT_SETTINGS_V2["performance"]["hardware_acceleration"] is True
    assert DEFAULT_SETTINGS_V2["performance"]["gpu_preference"] == "auto"
    assert platform_timing.get_profile_worker_factor("performance") == 1.0
    assert platform_timing.get_profile_worker_factor("balanced") == 0.75
    assert platform_timing.get_profile_worker_factor("powersave") == 0.5
    assert platform_threads.DEFAULT_PROFILE == "balanced"
    assert platform_gpu.DEFAULT_GPU_PROFILE == "balanced"


def test_merge_with_defaults_invalid_values_fallback_to_new_defaults() -> None:
    mgr = SettingsManagerV2()
    merged = mgr._merge_with_defaults(
        {
            "performance": {
                "profile": "ultra",
                "hardware_acceleration": "yes",
                "gpu_preference": "",
            }
        }
    )
    assert merged["performance"]["profile"] == "balanced"
    assert merged["performance"]["hardware_acceleration"] is True
    assert merged["performance"]["gpu_preference"] == "auto"

    kept = mgr._merge_with_defaults(
        {
            "performance": {
                "profile": "powersave",
                "hardware_acceleration": False,
                "gpu_preference": "adapter:1:10de:2f18:NVIDIA GeForce RTX 5070 Ti Laptop GPU",
            }
        }
    )
    assert kept["performance"]["profile"] == "powersave"
    assert kept["performance"]["hardware_acceleration"] is False
    assert (
        kept["performance"]["gpu_preference"]
        == "adapter:1:10de:2f18:NVIDIA GeForce RTX 5070 Ti Laptop GPU"
    )


def test_process_power_policy_powersave_resets_control_mask() -> None:
    captured: list[tuple[int, int]] = []

    class _FakeKernel32:
        def GetCurrentProcess(self):
            return 123

        def SetProcessInformation(self, handle, info_class, state_ptr, size):
            state = state_ptr._obj
            captured.append((int(state.ControlMask), int(state.StateMask)))
            return 1

    with (
        patch.object(platform_threads, "_ensure_bindings", return_value=True),
        patch.object(platform_threads, "_kernel32", _FakeKernel32()),
    ):
        assert platform_threads.apply_process_power_policy("performance") is True
        assert platform_threads.apply_process_power_policy("powersave") is True

    expected_mask = (
        platform_threads.POWER_THROTTLING_PROCESS_EXECUTION_SPEED
        | platform_threads.POWER_THROTTLING_PROCESS_IGNORE_TIMER_RESOLUTION
    )
    assert captured == [(expected_mask, 0), (0, 0)]


def test_heartbeat_highres_timer_tracks_performance_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("SPK_HIGHRES_TIMER", raising=False)
    hm = HeartbeatManager()
    try:
        platform_timing.set_active_profile("performance")
        assert hm._highres_timer_allowed() is True

        platform_timing.set_active_profile("balanced")
        assert hm._highres_timer_allowed() is False

        platform_timing.set_active_profile("powersave")
        assert hm._highres_timer_allowed() is False

        # 显式环境变量=0 时，即使在性能档也强制禁用（CI/基准隔离）
        monkeypatch.setenv("SPK_HIGHRES_TIMER", "0")
        platform_timing.set_active_profile("performance")
        assert hm._highres_timer_allowed() is False

        # 显式环境变量=1 时，balanced 也允许，但 powersave 仍禁止
        monkeypatch.setenv("SPK_HIGHRES_TIMER", "1")
        platform_timing.set_active_profile("balanced")
        assert hm._highres_timer_allowed() is True
        platform_timing.set_active_profile("powersave")
        assert hm._highres_timer_allowed() is False
    finally:
        platform_timing.set_active_profile("balanced")


def test_scheduler_stage_limits_scale_across_three_profiles(qapp) -> None:
    scheduler = SystemThumbnailScheduler()
    try:
        platform_timing.set_active_profile("performance")
        assert scheduler._stage_limit(STAGE_CACHE_ONLY, False) == 8
        assert scheduler._stage_limit(STAGE_EXTRACT, False) == 3
        assert scheduler._stage_limit(STAGE_FAST, True) == 2

        platform_timing.set_active_profile("balanced")
        assert scheduler._stage_limit(STAGE_CACHE_ONLY, False) == 4
        assert scheduler._stage_limit(STAGE_EXTRACT, False) == 2
        assert scheduler._stage_limit(STAGE_FAST, True) == 1

        platform_timing.set_active_profile("powersave")
        assert scheduler._stage_limit(STAGE_CACHE_ONLY, False) == 2
        assert scheduler._stage_limit(STAGE_EXTRACT, False) == 1
        assert scheduler._stage_limit(STAGE_FAST, True) == 1
    finally:
        platform_timing.set_active_profile("balanced")
