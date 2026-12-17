"""启动加载圆环的运动公式与自绘开关测试。"""

from __future__ import annotations

import pytest

from sopeek.ui.components.styled_loading import (
    StyledLoading,
    sample_spinner_phase_samples,
    sweep_state_at,
)


def test_phase_table_matches_shared_formula() -> None:
    """原生相位采样表必须与 Qt 绘制共用的公式逐点一致。"""
    samples = sample_spinner_phase_samples(64)
    assert len(samples) == 128
    for index in (0, 1, 17, 31, 63):
        head, sweep = sweep_state_at(index / 64)
        assert samples[index * 2] == pytest.approx(head)
        assert samples[index * 2 + 1] == pytest.approx(sweep)


def test_sweep_state_wraps_and_stays_in_range() -> None:
    """一个周期首尾无缝，扫角始终落在呼吸上下限内。"""
    head_zero, sweep_zero = sweep_state_at(0.0)
    head_one, sweep_one = sweep_state_at(1.0)
    assert head_zero == pytest.approx(head_one)
    assert sweep_zero == pytest.approx(sweep_one)
    for step in range(64):
        head, sweep = sweep_state_at(step / 64)
        assert 0.0 <= head < 360.0
        assert StyledLoading.MIN_SWEEP_DEG - 1e-6 <= sweep
        assert sweep <= StyledLoading.MAX_SWEEP_DEG + 1e-6


def test_spinner_can_be_disabled_while_keeping_backdrop(qapp) -> None:
    """原生接管时只关闭自绘圆环，遮罩控件本身保持显示能力。"""
    loading = StyledLoading(
        size="lg", overlay=True, backdrop="opaque", auto_start=False
    )
    try:
        assert loading.spinner_enabled
        loading.set_spinner_enabled(False)
        assert not loading.spinner_enabled
        assert loading.overlay
        assert loading.backdrop == "opaque"
        loading.set_spinner_enabled(True)
        assert loading.spinner_enabled
    finally:
        loading.deleteLater()
