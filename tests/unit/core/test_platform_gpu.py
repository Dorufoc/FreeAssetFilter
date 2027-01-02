"""``sopeek.core.native.platform_gpu``：启动器定位与 PE 导出解析。"""

from __future__ import annotations

from pathlib import Path

import pytest

from sopeek.core.native import platform_gpu


pytestmark = pytest.mark.unit


def test_launcher_path_lives_in_packaging_launcher() -> None:
    """启动器路径随脚本迁移到 ``packaging/launcher/``（不再硬编码盘符）。"""
    path = platform_gpu.launcher_exe_path()
    assert isinstance(path, Path)
    assert path.name == platform_gpu.LAUNCHER_EXE_NAME
    assert path.parent.name == "launcher"
    assert path.parent.parent.name == "packaging"


def test_launcher_path_in_frozen_mode_uses_internal_launcher(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """冻结态（PyInstaller 6 onedir）与 packaging/build.py 投递的 _internal/launcher/ 对齐。"""
    import sopeek._paths as spk_paths

    fake_internal = tmp_path / "Sopeek" / "_internal"
    fake_pkg_dir = fake_internal / "sopeek"
    monkeypatch.setattr(spk_paths.os.sys, "frozen", True, raising=False)
    monkeypatch.setattr(spk_paths, "package_dir", lambda: fake_pkg_dir)

    path = platform_gpu.launcher_exe_path()
    assert path == fake_internal / "launcher" / platform_gpu.LAUNCHER_EXE_NAME


def test_launcher_exists_matches_filesystem() -> None:
    assert platform_gpu.launcher_exists() is platform_gpu.launcher_exe_path().is_file()


def test_required_exports_are_declared() -> None:
    assert platform_gpu.REQUIRED_GPU_EXPORTS == (
        "NvOptimusEnablement",
        "AmdPowerXpressRequestHighPerformance",
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("RENDER_GPU=NVIDIA GeForce RTX 4060\nADAPTERS=2\n", {"render_gpu": "NVIDIA GeForce RTX 4060", "adapters": 2}),
        ("RENDER_GPU=\nADAPTERS=abc\n", {"render_gpu": "unknown", "adapters": -1}),
        ("", {"render_gpu": "unknown", "adapters": -1}),
        ("  RENDER_GPU=Intel   \n  ADAPTERS=1  \n", {"render_gpu": "Intel", "adapters": 1}),
    ],
)
def test_parse_affinity_output(text: str, expected: dict) -> None:
    assert platform_gpu.parse_affinity_output(text) == expected


def test_read_pe_exports_on_non_pe_file_is_empty(tmp_path: Path) -> None:
    """非 PE 文件返回空列表而不是抛异常（调用方按“无导出”处理）。"""
    bogus = tmp_path / "bogus.exe"
    bogus.write_bytes(b"not a PE file at all")
    assert platform_gpu.read_pe_exports(bogus) == []


def test_launcher_has_gpu_exports_is_false_without_launcher(tmp_path: Path) -> None:
    missing = tmp_path / "SPK-Launcher.exe"
    assert platform_gpu.launcher_has_gpu_exports(missing) is False


# ──────────────────────────────────────────────────────────────
# DXGI 适配器分类与高性能独显选择测试
# ──────────────────────────────────────────────────────────────

_MB = 1024 * 1024
_GB = 1024 * _MB


def _adapter(
    index: int,
    description: str,
    *,
    vendor_id: int,
    vram_mb: int,
    luid: tuple[int, int] | None = None,
    flags: int = 0,
) -> platform_gpu.DxgiAdapterInfo:
    return platform_gpu.DxgiAdapterInfo(
        index=index,
        description=description,
        vendor_id=vendor_id,
        device_id=0x1000 + index,
        dedicated_vram_bytes=vram_mb * _MB,
        shared_sys_mem_bytes=8 * _GB,
        luid=luid or (0, 10000 + index),
        flags=flags,
    )


def test_select_gpu1_discrete_via_windows_high_perf_luid() -> None:
    """笔记本常见布局：GPU0 核显 + GPU1 独显，Windows 标注 GPU1 为高性能。"""
    adapters = [
        _adapter(0, "Intel(R) Graphics", vendor_id=0x8086, vram_mb=128, luid=(0, 86368)),
        _adapter(
            1,
            "NVIDIA GeForce RTX 5070 Ti Laptop GPU",
            vendor_id=0x10DE,
            vram_mb=11944,
            luid=(0, 90015),
        ),
        _adapter(
            2,
            "Microsoft Basic Render Driver",
            vendor_id=0x1414,
            vram_mb=0,
            luid=(0, 89870),
            flags=0x2,
        ),
    ]
    res = platform_gpu.select_preferred_adapter(
        adapters, high_performance_luid=(0, 90015)
    )
    assert res is not None
    assert res.adapter.index == 1
    assert res.adapter.description == "NVIDIA GeForce RTX 5070 Ti Laptop GPU"
    assert res.source == "dxgi_high_performance"


def test_select_gpu1_discrete_via_heuristic_when_no_factory6() -> None:
    """无 IDXGIFactory6 时，启发式仍能从 GPU0 核显 / GPU1 独显中选中 GPU1。"""
    adapters = [
        _adapter(0, "Intel(R) Graphics", vendor_id=0x8086, vram_mb=128),
        _adapter(1, "NVIDIA GeForce RTX 5070 Ti Laptop GPU", vendor_id=0x10DE, vram_mb=11944),
    ]
    res = platform_gpu.select_preferred_adapter(adapters, high_performance_luid=None)
    assert res is not None
    assert res.adapter.index == 1
    assert res.source == "heuristic"


def test_select_gpu0_discrete_on_desktop_or_mux_laptop() -> None:
    """台式机/独显直连布局：GPU0 独显 + GPU1 核显，应选 GPU0。"""
    adapters = [
        _adapter(0, "NVIDIA GeForce RTX 4090", vendor_id=0x10DE, vram_mb=24564, luid=(0, 1)),
        _adapter(1, "Intel(R) UHD Graphics 770", vendor_id=0x8086, vram_mb=128, luid=(0, 2)),
    ]
    res_luid = platform_gpu.select_preferred_adapter(
        adapters, high_performance_luid=(0, 1)
    )
    assert res_luid is not None
    assert res_luid.adapter.index == 0
    assert res_luid.source == "dxgi_high_performance"

    res_heur = platform_gpu.select_preferred_adapter(adapters, high_performance_luid=None)
    assert res_heur is not None
    assert res_heur.adapter.index == 0
    assert res_heur.source == "heuristic"


def test_select_amd_discrete_over_amd_apu_integrated() -> None:
    """全 AMD 平台：GPU0 Radeon(TM) Graphics 核显 + GPU1 RX 7700S 独显，应选 GPU1。"""
    adapters = [
        _adapter(0, "AMD Radeon(TM) Graphics", vendor_id=0x1002, vram_mb=512),
        _adapter(1, "AMD Radeon RX 7700S", vendor_id=0x1002, vram_mb=8192),
    ]
    assert platform_gpu.classify_gpu_adapter(adapters[0]) == "integrated"
    assert platform_gpu.classify_gpu_adapter(adapters[1]) == "discrete"
    res = platform_gpu.select_preferred_adapter(adapters)
    assert res is not None
    assert res.adapter.index == 1


def test_intel_arc_integrated_vs_discrete() -> None:
    """Intel Arc 核显（128MB）与 Arc 独显（16GB）区分正确。"""
    arc_igpu = _adapter(0, "Intel(R) Arc(TM) Graphics", vendor_id=0x8086, vram_mb=128)
    arc_dgpu = _adapter(1, "Intel(R) Arc(TM) A770 Graphics", vendor_id=0x8086, vram_mb=16384)
    assert platform_gpu.classify_gpu_adapter(arc_igpu) == "integrated"
    assert platform_gpu.classify_gpu_adapter(arc_dgpu) == "discrete"
    res = platform_gpu.select_preferred_adapter([arc_igpu, arc_dgpu])
    assert res is not None
    assert res.adapter.index == 1


def test_software_and_virtual_adapters_skipped() -> None:
    """软件光栅与虚拟显示器不得压过真实硬件 GPU。"""
    adapters = [
        _adapter(0, "Microsoft Basic Render Driver", vendor_id=0x1414, vram_mb=0, flags=0x2),
        _adapter(1, "Parsec Virtual Display Adapter", vendor_id=0x0000, vram_mb=0, luid=(0, 77)),
        _adapter(2, "NVIDIA GeForce RTX 4060", vendor_id=0x10DE, vram_mb=8192, luid=(0, 88)),
    ]
    # 即便传入虚拟显示器的 LUID，也会跳过虚拟设备回退真实独显
    res = platform_gpu.select_preferred_adapter(
        adapters, high_performance_luid=(0, 77)
    )
    assert res is not None
    assert res.adapter.index == 2


def test_single_hardware_gpu_returns_single_hardware() -> None:
    adapters = [
        _adapter(0, "Intel(R) Iris(R) Xe Graphics", vendor_id=0x8086, vram_mb=128),
        _adapter(1, "Microsoft Basic Render Driver", vendor_id=0x1414, vram_mb=0, flags=0x2),
    ]
    res = platform_gpu.select_preferred_adapter(adapters)
    assert res is not None
    assert res.adapter.index == 0
    assert res.source == "single_hardware"


def test_configure_qt_d3d_adapter_sets_and_respects_override(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """configure_qt_d3d_adapter 正确写入环境变量、尊重手动覆盖并在关闭时不生效。"""
    fake_adapters = [
        _adapter(0, "Intel(R) Graphics", vendor_id=0x8086, vram_mb=128, luid=(0, 10)),
        _adapter(1, "NVIDIA GeForce RTX 5070 Ti Laptop GPU", vendor_id=0x10DE, vram_mb=11944, luid=(0, 20)),
    ]
    monkeypatch.setattr(platform_gpu, "enumerate_dxgi_adapters", lambda: fake_adapters)
    monkeypatch.setattr(
        platform_gpu, "query_dxgi_preferred_luid", lambda _pref=2: (0, 20)
    )
    monkeypatch.setattr(platform_gpu.sys, "platform", "win32")

    # 关闭硬件加速：不写环境变量
    env_off: dict[str, str] = {}
    assert platform_gpu.configure_qt_d3d_adapter(enabled=False, env=env_off) is None
    assert platform_gpu.QT_D3D_ADAPTER_INDEX_ENV not in env_off

    # 开启硬件加速：自动写入独显索引 1
    env_on: dict[str, str] = {}
    res = platform_gpu.configure_qt_d3d_adapter(enabled=True, env=env_on)
    assert res is not None
    assert res.adapter.index == 1
    assert env_on[platform_gpu.QT_D3D_ADAPTER_INDEX_ENV] == "1"

    # 外部已手动指定：保持原值不覆盖
    env_manual = {platform_gpu.QT_D3D_ADAPTER_INDEX_ENV: "0"}
    assert platform_gpu.configure_qt_d3d_adapter(enabled=True, env=env_manual) is None
    assert env_manual[platform_gpu.QT_D3D_ADAPTER_INDEX_ENV] == "0"


def test_real_dxgi_enumeration_on_windows() -> None:
    """Windows 实机冒烟测试：DXGI 枚举不抛错且能选出非软件硬件适配器。"""
    import sys as _sys

    if _sys.platform != "win32":
        pytest.skip("Windows-only DXGI probe")
    adapters = platform_gpu.enumerate_dxgi_adapters()
    assert len(adapters) >= 1
    high_luid = platform_gpu.query_dxgi_preferred_luid(
        platform_gpu.DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE
    )
    res = platform_gpu.select_preferred_adapter(
        adapters, high_performance_luid=high_luid
    )
    assert res is not None
    assert not res.adapter.is_software


def test_list_selectable_gpu_options_deduplicates_and_tags() -> None:
    """下拉选项去重同型号核显、过滤软件光栅，并标注高性能/节能标签。"""
    igpu0 = platform_gpu.DxgiAdapterInfo(
        index=0,
        description="Intel(R) Graphics",
        vendor_id=0x8086,
        device_id=0x7D67,
        dedicated_vram_bytes=128 * _MB,
        shared_sys_mem_bytes=16 * _GB,
        luid=(0, 86368),
    )
    dgpu1 = platform_gpu.DxgiAdapterInfo(
        index=1,
        description="NVIDIA GeForce RTX 5070 Ti Laptop GPU",
        vendor_id=0x10DE,
        device_id=0x2F18,
        dedicated_vram_bytes=11944 * _MB,
        shared_sys_mem_bytes=16 * _GB,
        luid=(0, 90015),
    )
    igpu_dup = platform_gpu.DxgiAdapterInfo(
        index=2,
        description="Intel(R) Graphics",
        vendor_id=0x8086,
        device_id=0x7D67,
        dedicated_vram_bytes=128 * _MB,
        shared_sys_mem_bytes=16 * _GB,
        luid=(0, 137996),
    )
    sw = _adapter(3, "Microsoft Basic Render Driver", vendor_id=0x1414, vram_mb=0, flags=0x2)

    options = platform_gpu.list_selectable_gpu_options(
        [igpu0, dgpu1, igpu_dup, sw],
        high_performance_luid=(0, 90015),
        minimum_power_luid=(0, 86368),
    )
    assert len(options) == 3
    assert options[0].value == "auto"
    assert "自动" in options[0].label
    assert options[1].adapter == igpu0
    assert "节能" in options[1].label
    assert options[2].adapter == dgpu1
    assert "高性能" in options[2].label


def test_select_adapter_for_user_preference_and_index_shift() -> None:
    """手动指定显卡支持精确命中、序号漂移后按指纹找回、以及硬件移除后自动回退。"""
    igpu = platform_gpu.DxgiAdapterInfo(
        index=0,
        description="Intel(R) Graphics",
        vendor_id=0x8086,
        device_id=0x7D67,
        dedicated_vram_bytes=128 * _MB,
        shared_sys_mem_bytes=16 * _GB,
        luid=(0, 10),
    )
    dgpu = platform_gpu.DxgiAdapterInfo(
        index=1,
        description="NVIDIA GeForce RTX 5070 Ti Laptop GPU",
        vendor_id=0x10DE,
        device_id=0x2F18,
        dedicated_vram_bytes=11944 * _MB,
        shared_sys_mem_bytes=16 * _GB,
        luid=(0, 20),
    )

    # 1) 用户手动指定核显 GPU0
    igpu_pref = platform_gpu.make_adapter_preference_value(igpu)
    res_igpu = platform_gpu.select_adapter_for_preference(
        [igpu, dgpu],
        gpu_preference=igpu_pref,
        high_performance_luid=(0, 20),
    )
    assert res_igpu is not None
    assert res_igpu.adapter.index == 0
    assert res_igpu.source == "user_selected"

    # 2) 重启/MUX 切换后独显变成 GPU0，仍能按 PCI 指纹找回
    dgpu_pref = platform_gpu.make_adapter_preference_value(dgpu)
    dgpu_at_0 = platform_gpu.DxgiAdapterInfo(
        index=0,
        description=dgpu.description,
        vendor_id=dgpu.vendor_id,
        device_id=dgpu.device_id,
        dedicated_vram_bytes=dgpu.dedicated_vram_bytes,
        shared_sys_mem_bytes=dgpu.shared_sys_mem_bytes,
        luid=(0, 99),
    )
    igpu_at_1 = platform_gpu.DxgiAdapterInfo(
        index=1,
        description=igpu.description,
        vendor_id=igpu.vendor_id,
        device_id=igpu.device_id,
        dedicated_vram_bytes=igpu.dedicated_vram_bytes,
        shared_sys_mem_bytes=igpu.shared_sys_mem_bytes,
        luid=(0, 88),
    )
    res_shifted = platform_gpu.select_adapter_for_preference(
        [dgpu_at_0, igpu_at_1],
        gpu_preference=dgpu_pref,
    )
    assert res_shifted is not None
    assert res_shifted.adapter.index == 0
    assert res_shifted.source == "user_selected"

    # 3) 指定显卡已移除（例如拔掉外接显卡坞），自动回退高性能
    res_missing = platform_gpu.select_adapter_for_preference(
        [igpu, dgpu],
        gpu_preference="adapter:5:1002:744c:AMD Radeon RX 7900 XTX",
        high_performance_luid=(0, 20),
    )
    assert res_missing is not None
    assert res_missing.adapter.index == 1
    assert res_missing.source == "dxgi_high_performance"


def test_configure_qt_d3d_adapter_honors_user_gpu_preference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """configure_qt_d3d_adapter 按用户选择的显卡写入对应的 QT_D3D_ADAPTER_INDEX。"""
    igpu = _adapter(0, "Intel(R) Graphics", vendor_id=0x8086, vram_mb=128, luid=(0, 10))
    dgpu = _adapter(1, "NVIDIA GeForce RTX 5070 Ti Laptop GPU", vendor_id=0x10DE, vram_mb=11944, luid=(0, 20))
    monkeypatch.setattr(platform_gpu, "enumerate_dxgi_adapters", lambda: [igpu, dgpu])
    monkeypatch.setattr(platform_gpu, "query_dxgi_preferred_luid", lambda _pref=2: (0, 20))
    monkeypatch.setattr(platform_gpu.sys, "platform", "win32")

    env: dict[str, str] = {}
    res = platform_gpu.configure_qt_d3d_adapter(
        enabled=True,
        gpu_preference=platform_gpu.make_adapter_preference_value(igpu),
        env=env,
    )
    assert res is not None
    assert res.adapter.index == 0
    assert res.source == "user_selected"
    assert env[platform_gpu.QT_D3D_ADAPTER_INDEX_ENV] == "0"
