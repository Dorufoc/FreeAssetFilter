"""原生加载圆环桥接的能力探测与旧 DLL 回退测试。"""

from __future__ import annotations

from sopeek.core.native.bridges.spk_core_bridge import SpkCoreBridge


def _make_bridge(available: bool, supported: bool) -> SpkCoreBridge:
    bridge = SpkCoreBridge.__new__(SpkCoreBridge)
    bridge._available = available
    bridge._supports_loading_ring = supported
    return bridge


def test_supports_loading_ring_requires_library_and_exports() -> None:
    assert not _make_bridge(False, True).supports_loading_ring
    assert not _make_bridge(True, False).supports_loading_ring
    assert _make_bridge(True, True).supports_loading_ring


def test_loading_ring_methods_are_safe_when_unavailable() -> None:
    bridge = _make_bridge(False, False)
    assert bridge.loading_ring_create(1, 32.0, 3.0, 0xFFFFFF, [0, 0, 0, 0], 1400.0) == 0
    assert bridge.loading_ring_set_color(1, 0xFFFFFF) is False
    assert bridge.loading_ring_fade_out(1, 200) is False
    assert bridge.loading_ring_stop(1) is False
    assert bridge.loading_ring_free(1) is False
    assert bridge.loading_ring_is_alive(1) is False
    assert bridge.loading_ring_wait(1, 100) is False
    assert bridge.loading_ring_stats(1) is None
