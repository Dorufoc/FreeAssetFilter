"""真实原生加载圆环的 Windows 集成测试。

需要可用的桌面会话（``QT_QPA_PLATFORM=windows``）和已构建的 spk_core.dll；
离屏/无显示环境会自动跳过。测试在主线程同步休眠 1.5 秒，验证原生线程仍
持续出帧，并且淡出流程能正常收尾。
"""

from __future__ import annotations

import sys
import time
from typing import Any

import pytest
from PySide6.QtWidgets import QApplication, QWidget

from sopeek.core.native.bridges.spk_core_bridge import SpkCoreBridge
from sopeek.ui.components.styled_loading import sample_spinner_phase_samples

pytestmark = pytest.mark.skipif(
    sys.platform != "win32", reason="原生加载圆环仅支持 Windows"
)


def _pump(app: Any, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        app.processEvents()
        time.sleep(0.01)


def test_native_ring_renders_while_main_thread_blocks(
    qapp: QApplication,
) -> None:
    bridge = SpkCoreBridge()
    if not bridge.supports_loading_ring:
        pytest.skip("当前 spk_core.dll 未提供加载圆环导出")
    if QApplication.platformName() != "windows":
        pytest.skip("需要真实的 Windows QPA 平台才能创建宿主窗口")

    owner = QWidget()
    owner.resize(520, 380)
    owner.show()
    _pump(qapp, 0.15)
    handle = bridge.loading_ring_create(
        int(owner.winId()),
        64.0,
        5.0,
        0x3399FF,
        sample_spinner_phase_samples(512),
        1400.0,
    )
    assert handle, "原生加载圆环创建失败"
    try:
        deadline = time.monotonic() + 3.0
        while time.monotonic() < deadline:
            _pump(qapp, 0.02)
            if bridge.loading_ring_is_alive(handle):
                break
        assert bridge.loading_ring_is_alive(handle), "原生圆环未在宽限期内出帧"

        before = bridge.loading_ring_stats(handle)
        assert before is not None
        # 同步阻塞主线程：如果圆环仍依赖 Qt 事件/绘制，这里必然停帧。
        time.sleep(1.5)
        after = bridge.loading_ring_stats(handle)
        assert after is not None
        assert after["alive"] is True
        assert after["frames"] - before["frames"] >= 30
        assert after["max_gap_ns"] < 100_000_000

        assert bridge.loading_ring_fade_out(handle, 120)
        _pump(qapp, 0.35)
        assert bridge.loading_ring_wait(handle, 2000)
        finished = bridge.loading_ring_stats(handle)
        assert finished is not None
        assert finished["finished"] is True
        assert finished["alive"] is False
    finally:
        bridge.loading_ring_stop(handle)
        bridge.loading_ring_wait(handle, 1000)
        bridge.loading_ring_free(handle)
        _pump(qapp, 0.05)
        owner.close()
