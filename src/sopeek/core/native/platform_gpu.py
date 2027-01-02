#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""W1 discrete-GPU launcher integration (performance-ceiling-optimization).

This module is the Python-side companion of ``packaging/launcher/SPK-Launcher.exe``,
a tiny C launcher whose PE export table carries::

    NvOptimusEnablement = 1
    AmdPowerXpressRequestHighPerformance = 1

The NVIDIA Optimus / AMD PowerXpress driver scans the *executable image's*
PE exports to decide on the high-performance adapter; a ctypes global
inside ``python.exe`` can never be an export, so the request must live in
the launcher EXE (two independent plan reviews confirmed this). The
launcher itself creates no GPU surfaces -- all Qt/D3D initialisation
happens in the spawned child (``python -m sopeek.app.main``),
which inherits the adapter selection.

Three-mode profile switch (todo 10 scope):

- ``performance``: launch via ``SPK-Launcher.exe`` (exports always on).
- ``balanced`` (default): same as performance -- the export itself is
  free and correct; power-throttling / core-pinning policy is W2's job
  (``platform_threads.py``, todo 11) and is NOT touched here.
- ``powersave``: accepted for API completeness; currently identical to
  balanced (no throttling changes owned by this module).

Only ``pathlib``/``struct``/``subprocess`` from the stdlib are used; no
third-party dependencies. Observation helpers never change driver state.
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass
import logging
import os
import struct
import subprocess
import sys
import uuid
from collections.abc import MutableMapping, Sequence
from pathlib import Path

from sopeek.core.native._diagnostics import gpu_diag_script

logger = logging.getLogger(__name__)

GPU_PROFILE_MODES: tuple[str, str, str] = (
    "performance",
    "balanced",
    "powersave",
)
"""Valid GPU profile modes."""

DEFAULT_GPU_PROFILE: str = "balanced"
"""Default profile: use the launcher, change no power policy."""

LAUNCHER_EXE_NAME: str = "SPK-Launcher.exe"
"""Launcher executable file name (built by ``launcher/build_launcher.ps1``)."""

REQUIRED_GPU_EXPORTS: tuple[str, str] = (
    "NvOptimusEnablement",
    "AmdPowerXpressRequestHighPerformance",
)
"""PE export names the launcher EXE must carry for W1 to work."""

_DIAG_SCRIPT: Path = gpu_diag_script()
"""task-3 诊断脚本路径（``SPK_GPU_DIAG_SCRIPT`` 可覆盖，审查 3.1#27）。

保留模块级常量以兼容测试的 ``_DIAG_SCRIPT.is_file()`` 探测；未设置环境
变量时解析为仓库内脚本（开发态默认），冻结态由调用方显式提供。
"""


def launcher_exe_path() -> Path:
    """Return the expected path of the built launcher EXE.

    Returns:
        Absolute path to ``packaging/launcher/SPK-Launcher.exe`` under the
        repo root (via :func:`sopeek._paths.launcher_dir`, never hardcoded to
        a drive).
    """
    from sopeek._paths import launcher_dir

    return launcher_dir() / LAUNCHER_EXE_NAME


def launcher_exists() -> bool:
    """Check whether the launcher EXE has been built.

    Returns:
        True when ``packaging/launcher/SPK-Launcher.exe`` exists on disk.
    """
    return launcher_exe_path().is_file()


def read_pe_exports(exe_path: str | Path) -> list[str]:
    """List the PE export-table names of a Windows EXE/DLL (pure stdlib).

    Parses DOS header -> NT headers -> optional-header data directory[0]
    (export table) -> name pointer table. Returns an empty list for
    non-PE files instead of raising, so callers can treat "no exports"
    as a failed verification.

    Args:
        exe_path: Path to the image to inspect.

    Returns:
        Export names in table order (may be empty).
    """
    path = Path(exe_path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        logger.warning("read_pe_exports: cannot read %s: %s", path, exc)
        return []
    try:
        if len(data) < 0x40 or data[0:2] != b"MZ":
            return []
        (e_lfanew,) = struct.unpack_from("<I", data, 0x3C)
        if data[e_lfanew:e_lfanew + 4] != b"PE\x00\x00":
            return []
        coff = e_lfanew + 4
        (num_sections,) = struct.unpack_from("<H", data, coff + 2)
        (opt_size,) = struct.unpack_from("<H", data, coff + 16)
        _ = num_sections  # section scan is zero-entry terminated instead
        opt = coff + 20
        magic = struct.unpack_from("<H", data, opt)[0]
        if magic == 0x10B:  # PE32
            export_rva, _ = struct.unpack_from("<II", data, opt + 96)
        elif magic == 0x20B:  # PE32+
            export_rva, _ = struct.unpack_from("<II", data, opt + 112)
        else:
            return []
        if export_rva == 0:
            return []

        sections_off = opt + opt_size
        rva_to_file = _build_rva_map(data, sections_off)
        exp_off = _rva_to_offset(export_rva, rva_to_file)
        if exp_off is None:
            return []
        (_chars, _ts, _maj, _min, _name_rva, _base,
         _num_funcs, num_names, _addr_funcs, addr_names) = (
            struct.unpack_from("<IIHHIIIIIII", data, exp_off)[:10]
        )
        names_off = _rva_to_offset(addr_names, rva_to_file)
        if names_off is None:
            return []
        names: list[str] = []
        for i in range(num_names):
            (name_rva,) = struct.unpack_from("<I", data, names_off + 4 * i)
            str_off = _rva_to_offset(name_rva, rva_to_file)
            if str_off is None:
                continue
            end = data.index(b"\x00", str_off)
            names.append(data[str_off:end].decode("ascii", "replace"))
        return names
    except (struct.error, ValueError, IndexError, OverflowError) as exc:
        logger.warning("read_pe_exports: parse failed for %s: %s", path, exc)
        return []


def _build_rva_map(
    data: bytes, sections_off: int
) -> list[tuple[int, int, int]]:
    """Build (VirtualAddress, SizeOfRawData, PointerToRawData) section list.

    Args:
        data: Whole image bytes.
        sections_off: File offset of the first section header.

    Returns:
        List of section mapping triples.
    """
    return _section_table(data, sections_off)


def _section_table(
    data: bytes, sections_off: int
) -> list[tuple[int, int, int]]:
    """Read section headers starting at ``sections_off`` (best effort).

    The section count is recovered from the COFF header preceding the
    optional header; this helper scans at most 96 headers and stops at
    the first all-zero entry.

    Args:
        data: Whole image bytes.
        sections_off: File offset of the first section header.

    Returns:
        List of (VirtualAddress, SizeOfRawData, PointerToRawData) triples.
    """
    # COFF header sits 20 bytes before the optional header end anchor is
    # unknown here, so bound the scan instead: stop at zero entries.
    table: list[tuple[int, int, int]] = []
    for i in range(96):
        off = sections_off + 40 * i
        if off + 40 > len(data):
            break
        entry = data[off:off + 40]
        if entry == b"\x00" * 40:
            break
        vaddr, raw_size, raw_ptr = struct.unpack_from("<III", entry, 12)
        if raw_size == 0 or raw_ptr == 0:
            continue
        table.append((vaddr, raw_size, raw_ptr))
    return table


def _rva_to_offset(
    rva: int, sections: list[tuple[int, int, int]]
) -> int | None:
    """Map a Relative Virtual Address to a file offset via section table.

    Args:
        rva: Address to translate.
        sections: Section mapping triples from ``_section_table``.

    Returns:
        File offset, or None when no section contains the RVA.
    """
    for vaddr, raw_size, raw_ptr in sections:
        if vaddr <= rva < vaddr + raw_size:
            return raw_ptr + (rva - vaddr)
    return None


def launcher_has_gpu_exports(exe_path: str | Path | None = None) -> bool:
    """Verify the launcher EXE exports BOTH W1 GPU-request symbols.

    This is the fail-closed acceptance check: ``dumpbin /exports``
    output (or this pure-Python equivalent) must contain both names --
    "the build succeeded" alone proves nothing.

    Args:
        exe_path: Image to inspect (defaults to :func:`launcher_exe_path`).

    Returns:
        True only when both ``REQUIRED_GPU_EXPORTS`` names are present.
    """
    target = Path(exe_path) if exe_path is not None else launcher_exe_path()
    names = read_pe_exports(target)
    missing = [n for n in REQUIRED_GPU_EXPORTS if n not in names]
    if missing:
        logger.warning("launcher %s missing PE exports: %s", target, missing)
        return False
    return True


def parse_affinity_output(text: str) -> dict[str, object]:
    """Parse ``RENDER_GPU=``/``ADAPTERS=`` lines from diagnostic output.

    Args:
        text: Combined stdout of ``gpu_affinity_check.py``.

    Returns:
        Dict with ``render_gpu`` (str, ``"unknown"`` fallback) and
        ``adapters`` (int, ``-1`` when unparsable).
    """
    render_gpu = "unknown"
    adapters = -1
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("RENDER_GPU="):
            render_gpu = line.split("=", 1)[1].strip() or "unknown"
        elif line.startswith("ADAPTERS="):
            try:
                adapters = int(line.split("=", 1)[1].strip())
            except ValueError:
                adapters = -1
    return {"render_gpu": render_gpu, "adapters": adapters}


def current_gpu_affinity(
    samples: int = 3, interval: int = 1, timeout: int = 120
) -> dict[str, object]:
    """Run the task-3 diagnostic fresh and return the attribution.

    Always re-runs the script (no caching): pre/post comparisons must be
    same-session-comparable (stale-state probe).

    Args:
        samples: Number of GPU-engine counter samples.
        interval: Seconds between samples.
        timeout: Subprocess timeout in seconds.

    Returns:
        Dict with ``render_gpu``, ``adapters``, ``returncode`` and
        ``raw`` (full stdout). ``render_gpu`` is ``"unknown"`` when the
        script is missing or fails.
    """
    result: dict[str, object] = {
        "render_gpu": "unknown",
        "adapters": -1,
        "returncode": -1,
        "raw": "",
    }
    if not _DIAG_SCRIPT.is_file():
        logger.warning("GPU diagnostic script not found: %s", _DIAG_SCRIPT)
        return result
    try:
        proc = subprocess.run(
            [
                sys.executable,
                str(_DIAG_SCRIPT),
                "--samples",
                str(samples),
                "--interval",
                str(interval),
            ],
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("GPU diagnostic failed to run: %s", exc)
        return result
    result["returncode"] = proc.returncode
    result["raw"] = proc.stdout
    result.update(parse_affinity_output(proc.stdout))
    return result


def apply_gpu_profile(mode: str = DEFAULT_GPU_PROFILE) -> bool:
    """Apply a GPU profile (performance|balanced|powersave).

    W1 scope is deliberately thin: the discrete-GPU export itself is
    always on (it is free and correct), and power-throttling / affinity
    policy belongs to W2 (``platform_threads.py``, todo 11) -- so this
    function validates the mode, verifies the launcher EXE is present
    with both PE exports, and logs the effective routing. No window
    creation logic, no settings-schema writes, no driver calls.

    Args:
        mode: One of ``"performance"``, ``"balanced"`` (default),
            ``"powersave"``.

    Returns:
        True when the mode is accepted and the launcher is usable;
        False when the launcher EXE is missing or fails export
        verification (caller should fall back to a direct launch).

    Raises:
        ValueError: When ``mode`` is not a known profile name.
    """
    if mode not in GPU_PROFILE_MODES:
        raise ValueError(
            f"unknown GPU profile {mode!r}; "
            f"expected one of {list(GPU_PROFILE_MODES)}"
        )
    exe = launcher_exe_path()
    if not exe.is_file():
        logger.warning(
            "GPU profile %s: launcher not built at %s; "
            "run launcher/build_launcher.ps1",
            mode,
            exe,
        )
        return False
    if not launcher_has_gpu_exports(exe):
        logger.warning(
            "GPU profile %s: launcher %s lacks W1 PE exports", mode, exe
        )
        return False
    logger.info(
        "GPU profile %s: routing via %s (W1 exports verified)",
        mode,
        exe,
    )
    return True


def build_launcher_command(extra_args: list[str] | None = None) -> list[str]:
    """Build the launcher command line for spawning the app.

    Args:
        extra_args: Additional argv forwarded to the child app
            (appended after the launcher EXE path).

    Returns:
        Command list ``[launcher_exe, *extra_args]``.
    """
    cmd: list[str] = [str(launcher_exe_path())]
    if extra_args:
        cmd.extend(extra_args)
    return cmd


# ──────────────────────────────────────────────────────────────
# DXGI 图形适配器枚举与高性能独显选择（Qt QRhi / D3D11）
# ──────────────────────────────────────────────────────────────

#: Qt 6 QRhi D3D11 后端识别的 DXGI 适配器索引环境变量（对应 EnumAdapters1 序号）。
QT_D3D_ADAPTER_INDEX_ENV: str = "QT_D3D_ADAPTER_INDEX"

#: DXGI_GPU_PREFERENCE 常量（Win10 1803+ IDXGIFactory6）。
DXGI_GPU_PREFERENCE_UNSPECIFIED: int = 0
DXGI_GPU_PREFERENCE_MINIMUM_POWER: int = 1
DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE: int = 2

#: DXGI_ADAPTER_FLAG 位掩码。
_DXGI_ADAPTER_FLAG_REMOTE: int = 0x1
_DXGI_ADAPTER_FLAG_SOFTWARE: int = 0x2

#: 常见 PCI 厂商 ID。
_VENDOR_AMD: int = 0x1002
_VENDOR_NVIDIA: int = 0x10DE
_VENDOR_MICROSOFT: int = 0x1414
_VENDOR_INTEL: int = 0x8086

#: 判定独显显存阈值（2 GiB）：核显在 DXGI 中通常仅上报 128 MB ~ 512 MB 专用显存。
_DISCRETE_VRAM_THRESHOLD_BYTES: int = 2 * 1024 * 1024 * 1024

_SOFTWARE_KEYWORDS: tuple[str, ...] = (
    "microsoft basic render",
    "swiftshader",
    "llvmpipe",
    "software rasterizer",
)

_VIRTUAL_KEYWORDS: tuple[str, ...] = (
    "virtual display",
    "parsec virtual",
    "idd sample",
    "citrix",
    "vmware",
    "virtualbox",
    "spacedesk",
    "oray",
    "todesk",
    "sunlogin",
    "luminoncore",
)

_NVIDIA_DISCRETE_KEYWORDS: tuple[str, ...] = (
    "geforce",
    "rtx",
    "gtx",
    "quadro",
    "tesla",
    "titan",
    "mx",
    "nvidia",
)

_AMD_DISCRETE_KEYWORDS: tuple[str, ...] = (
    "radeon rx",
    "radeon(tm) rx",
    "radeon pro",
    "firepro",
    "radeon r9",
    "radeon r7",
    "radeon vii",
)

_AMD_INTEGRATED_KEYWORDS: tuple[str, ...] = (
    "radeon(tm) graphics",
    "radeon graphics",
    "radeon(tm) vega",
    "radeon vega",
    "610m",
    "660m",
    "680m",
    "740m",
    "760m",
    "780m",
    "880m",
    "890m",
)

_INTEL_INTEGRATED_KEYWORDS: tuple[str, ...] = (
    "uhd graphics",
    "hd graphics",
    "iris",
    "intel(r) graphics",
    "intel graphics",
)


@dataclass(frozen=True)
class DxgiAdapterInfo:
    """DXGI 适配器快照（序号与 ``IDXGIFactory1::EnumAdapters1`` 对齐）。

    Attributes:
        index: ``EnumAdapters1`` 枚举索引（即 ``QT_D3D_ADAPTER_INDEX`` 的取值空间）。
        description: 适配器设备名称（如 ``"NVIDIA GeForce RTX 5070 Ti Laptop GPU"``）。
        vendor_id: PCI Vendor ID（如 ``0x10DE`` / ``0x1002`` / ``0x8086``）。
        device_id: PCI Device ID。
        dedicated_vram_bytes: 专用显存字节数（``DedicatedVideoMemory``）。
        shared_sys_mem_bytes: 共享系统内存字节数（``SharedSystemMemory``）。
        luid: 适配器唯一 LUID ``(HighPart, LowPart)``。
        flags: ``DXGI_ADAPTER_DESC1.Flags`` 位掩码。
    """

    index: int
    description: str
    vendor_id: int
    device_id: int
    dedicated_vram_bytes: int
    shared_sys_mem_bytes: int
    luid: tuple[int, int]
    flags: int = 0

    @property
    def dedicated_vram_mb(self) -> int:
        """专用显存大小（MiB，向下取整）。"""
        return self.dedicated_vram_bytes // (1024 * 1024)

    @property
    def is_software(self) -> bool:
        """是否为软件光栅/远程渲染适配器（如 Microsoft Basic Render Driver）。"""
        if self.flags & (_DXGI_ADAPTER_FLAG_SOFTWARE | _DXGI_ADAPTER_FLAG_REMOTE):
            return True
        if self.vendor_id == _VENDOR_MICROSOFT:
            return True
        name = self.description.lower()
        return any(kw in name for kw in _SOFTWARE_KEYWORDS)


@dataclass(frozen=True)
class GpuSelectionResult:
    """DXGI 适配器选择结果。

    Attributes:
        adapter: 选中的 DXGI 适配器。
        source: 判定来源：``"dxgi_high_performance"``（Windows 高性能首选）、
            ``"dxgi_minimum_power"``（Windows 节能首选）、``"heuristic"``（名称/显存/厂商启发式）
            或 ``"single_hardware"``（仅存在单个硬件 GPU）。
        candidates: 枚举到的全部适配器列表。
    """

    adapter: DxgiAdapterInfo
    source: str
    candidates: tuple[DxgiAdapterInfo, ...]


class _Guid(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_uint32),
        ("Data2", ctypes.c_uint16),
        ("Data3", ctypes.c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]


class _Luid(ctypes.Structure):
    _fields_ = [
        ("LowPart", ctypes.c_uint32),
        ("HighPart", ctypes.c_int32),
    ]


class _DxgiAdapterDesc1(ctypes.Structure):
    _fields_ = [
        ("Description", ctypes.c_wchar * 128),
        ("VendorId", ctypes.c_uint32),
        ("DeviceId", ctypes.c_uint32),
        ("SubSysId", ctypes.c_uint32),
        ("Revision", ctypes.c_uint32),
        ("DedicatedVideoMemory", ctypes.c_size_t),
        ("DedicatedSystemMemory", ctypes.c_size_t),
        ("SharedSystemMemory", ctypes.c_size_t),
        ("AdapterLuid", _Luid),
        ("Flags", ctypes.c_uint32),
    ]


def _make_guid(guid_str: str) -> _Guid:
    """把标准 UUID 字符串构造为 Win32 ``GUID`` 结构体。"""
    return _Guid.from_buffer_copy(uuid.UUID(guid_str).bytes_le)


_IID_IDXGIFACTORY1 = _make_guid("770aae78-f26f-4dba-a829-253c83d1b387")
_IID_IDXGIFACTORY6 = _make_guid("c1b6694f-ff09-44a9-b03c-77900a0a1d17")
_IID_IDXGIADAPTER1 = _make_guid("29038f61-3839-4626-91fd-086879011a05")


def _com_vtable_fn(
    obj: ctypes.c_void_p,
    index: int,
    restype: object,
    *argtypes: object,
):
    """按 COM vtable 槽位构造可调用的 stdcall 方法包装。"""
    vtbl = ctypes.cast(
        obj, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))
    ).contents
    fn_type = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
    return fn_type(vtbl[index])


def _com_release(obj: ctypes.c_void_p | None) -> None:
    """安全调用 ``IUnknown::Release``（vtable[2]）。"""
    if obj is None or not obj.value:
        return
    try:
        release = _com_vtable_fn(obj, 2, ctypes.c_uint32)
        release(obj)
    except Exception:  # noqa: BLE001 - 释放阶段不抛出
        pass


def _read_adapter_desc1(adapter: ctypes.c_void_p, index: int) -> DxgiAdapterInfo | None:
    """调用 ``IDXGIAdapter1::GetDesc1``（vtable[10]）读取适配器信息。"""
    get_desc1 = _com_vtable_fn(
        adapter, 10, ctypes.c_long, ctypes.POINTER(_DxgiAdapterDesc1)
    )
    desc = _DxgiAdapterDesc1()
    hr = get_desc1(adapter, ctypes.byref(desc))
    if hr < 0:
        return None
    return DxgiAdapterInfo(
        index=index,
        description=str(desc.Description).strip(),
        vendor_id=int(desc.VendorId),
        device_id=int(desc.DeviceId),
        dedicated_vram_bytes=int(desc.DedicatedVideoMemory),
        shared_sys_mem_bytes=int(desc.SharedSystemMemory),
        luid=(int(desc.AdapterLuid.HighPart), int(desc.AdapterLuid.LowPart)),
        flags=int(desc.Flags),
    )


def enumerate_dxgi_adapters() -> list[DxgiAdapterInfo]:
    """通过 ``IDXGIFactory1::EnumAdapters1`` 枚举本机所有 DXGI 适配器。

    返回列表的 ``index`` 字段与 Qt 6 ``QRhiD3D11`` 的 ``QT_D3D_ADAPTER_INDEX``
    完全对应。非 Windows 平台或 DXGI 不可用时返回空列表。

    Returns:
        按 ``EnumAdapters1`` 顺序排列的 :class:`DxgiAdapterInfo` 列表。
    """
    if sys.platform != "win32":
        return []
    factory1 = ctypes.c_void_p()
    try:
        dxgi = ctypes.windll.dxgi
        hr = dxgi.CreateDXGIFactory1(
            ctypes.byref(_IID_IDXGIFACTORY1), ctypes.byref(factory1)
        )
        if hr < 0 or not factory1.value:
            return []

        enum_adapters1 = _com_vtable_fn(
            factory1,
            12,
            ctypes.c_long,
            wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p),
        )
        adapters: list[DxgiAdapterInfo] = []
        idx = 0
        while idx < 64:
            adapter = ctypes.c_void_p()
            hr = enum_adapters1(factory1, idx, ctypes.byref(adapter))
            if hr < 0 or not adapter.value:
                break
            try:
                info = _read_adapter_desc1(adapter, idx)
                if info is not None:
                    adapters.append(info)
            finally:
                _com_release(adapter)
            idx += 1
        return adapters
    except Exception as exc:  # noqa: BLE001 - DXGI 探测失败安全回退
        logger.debug("enumerate_dxgi_adapters failed: %s", exc)
        return []
    finally:
        _com_release(factory1)


def query_dxgi_preferred_luid(
    preference: int = DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE,
) -> tuple[int, int] | None:
    """通过 ``IDXGIFactory6::EnumAdapterByGpuPreference`` 查询 Windows 标注的首选 GPU LUID。

    会跳过软件光栅/远程渲染适配器，返回首个硬件适配器的 ``(HighPart, LowPart)``。
    旧版 Windows（无 ``IDXGIFactory6``）或非 Windows 平台返回 ``None``。

    Args:
        preference: ``DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE`` (2) 或
            ``DXGI_GPU_PREFERENCE_MINIMUM_POWER`` (1)。

    Returns:
        首选硬件适配器的 LUID 元组，不可用时返回 ``None``。
    """
    if sys.platform != "win32":
        return None
    factory1 = ctypes.c_void_p()
    factory6 = ctypes.c_void_p()
    try:
        dxgi = ctypes.windll.dxgi
        hr = dxgi.CreateDXGIFactory1(
            ctypes.byref(_IID_IDXGIFACTORY1), ctypes.byref(factory1)
        )
        if hr < 0 or not factory1.value:
            return None

        qi = _com_vtable_fn(
            factory1,
            0,
            ctypes.c_long,
            ctypes.POINTER(_Guid),
            ctypes.POINTER(ctypes.c_void_p),
        )
        hr = qi(factory1, ctypes.byref(_IID_IDXGIFACTORY6), ctypes.byref(factory6))
        if hr < 0 or not factory6.value:
            return None

        enum_by_pref = _com_vtable_fn(
            factory6,
            29,
            ctypes.c_long,
            wintypes.UINT,
            wintypes.UINT,
            ctypes.POINTER(_Guid),
            ctypes.POINTER(ctypes.c_void_p),
        )
        idx = 0
        while idx < 64:
            adapter = ctypes.c_void_p()
            hr = enum_by_pref(
                factory6,
                idx,
                int(preference),
                ctypes.byref(_IID_IDXGIADAPTER1),
                ctypes.byref(adapter),
            )
            if hr < 0 or not adapter.value:
                break
            try:
                info = _read_adapter_desc1(adapter, idx)
                if info is not None and not info.is_software:
                    return info.luid
            finally:
                _com_release(adapter)
            idx += 1
        return None
    except Exception as exc:  # noqa: BLE001 - IDXGIFactory6 不可用时回退启发式
        logger.debug("query_dxgi_preferred_luid(%s) failed: %s", preference, exc)
        return None
    finally:
        _com_release(factory6)
        _com_release(factory1)


def classify_gpu_adapter(adapter: DxgiAdapterInfo) -> str:
    """结合标志位、设备名称、厂商 ID 与专用显存对适配器分类。

    Args:
        adapter: DXGI 适配器信息。

    Returns:
        ``"software"``、``"virtual"``、``"discrete"``、``"integrated"`` 或 ``"unknown"``。
    """
    if adapter.is_software:
        return "software"

    name = adapter.description.lower()
    if any(kw in name for kw in _VIRTUAL_KEYWORDS):
        return "virtual"

    vram = adapter.dedicated_vram_bytes

    # NVIDIA 桌面/移动 GPU 均为独显
    if adapter.vendor_id == _VENDOR_NVIDIA or any(
        kw in name for kw in _NVIDIA_DISCRETE_KEYWORDS
    ):
        return "discrete"

    # AMD：先识别独显型号或 >=2GB 专用显存，再识别 APU 核显
    if adapter.vendor_id == _VENDOR_AMD or "amd" in name or "radeon" in name:
        if any(kw in name for kw in _AMD_DISCRETE_KEYWORDS):
            return "discrete"
        if vram >= _DISCRETE_VRAM_THRESHOLD_BYTES:
            return "discrete"
        if any(kw in name for kw in _AMD_INTEGRATED_KEYWORDS):
            return "integrated"
        return "integrated" if vram < _DISCRETE_VRAM_THRESHOLD_BYTES else "discrete"

    # Intel：Arc 独显（A770/A750/B580/Arc Pro 等）具备 >=2GB 专用显存；
    # Core Ultra 核显虽可能带 "Arc(TM) Graphics" 字样，但专用显存通常仅 128MB。
    if adapter.vendor_id == _VENDOR_INTEL or "intel" in name:
        if "arc" in name and vram >= _DISCRETE_VRAM_THRESHOLD_BYTES:
            return "discrete"
        if any(kw in name for kw in _INTEL_INTEGRATED_KEYWORDS) or "arc" in name:
            return "integrated"
        return "discrete" if vram >= _DISCRETE_VRAM_THRESHOLD_BYTES else "integrated"

    if vram >= _DISCRETE_VRAM_THRESHOLD_BYTES:
        return "discrete"
    if "integrated" in name or "apu" in name:
        return "integrated"
    return "unknown"


def _heuristic_sort_key(adapter: DxgiAdapterInfo) -> tuple[int, int, int, int, int]:
    """生成高性能优先排序键（值越大优先级越高）。"""
    kind = classify_gpu_adapter(adapter)
    not_virtual = 0 if kind == "virtual" else 1
    is_discrete = 1 if kind == "discrete" else 0
    if adapter.vendor_id == _VENDOR_NVIDIA:
        vendor_rank = 3
    elif adapter.vendor_id in (_VENDOR_AMD, _VENDOR_INTEL) and is_discrete:
        vendor_rank = 2
    else:
        vendor_rank = 1
    return (
        not_virtual,
        is_discrete,
        adapter.dedicated_vram_bytes,
        vendor_rank,
        -adapter.index,
    )


def select_preferred_adapter(
    adapters: Sequence[DxgiAdapterInfo],
    *,
    high_performance_luid: tuple[int, int] | None = None,
    minimum_power_luid: tuple[int, int] | None = None,
    preference: str = "high_performance",
) -> GpuSelectionResult | None:
    """从 DXGI 适配器列表中选出目标 GPU（纯函数，无副作用）。

    判定策略（``preference == "high_performance"``）：
    1. 过滤掉软件光栅与远程适配器；无硬件适配器返回 ``None``。
    2. 仅存在单个硬件适配器时直接选中（``source="single_hardware"``）。
    3. 优先采用 Windows ``IDXGIFactory6::EnumAdapterByGpuPreference(HIGH_PERFORMANCE)``
       返回的 LUID 匹配对应 ``EnumAdapters1`` 索引（``source="dxgi_high_performance"``）；
       若该设备为虚拟显示器则跳过并回退启发式。
    4. 回退启发式：综合设备名称、厂商 ID 与专用显存大小（独显 > 核显 > 虚拟，
       显存更大优先，同分优先较小索引）（``source="heuristic"``）。

    Args:
        adapters: ``EnumAdapters1`` 枚举得到的适配器序列。
        high_performance_luid: Windows 标注的高性能 GPU LUID（可选）。
        minimum_power_luid: Windows 标注的节能 GPU LUID（可选）。
        preference: ``"high_performance"``（默认）或 ``"minimum_power"``。

    Returns:
        :class:`GpuSelectionResult`，无可用硬件适配器时返回 ``None``。
    """
    all_adapters = tuple(adapters)
    hardware = [a for a in all_adapters if not a.is_software]
    if not hardware:
        return None

    if len(hardware) == 1:
        return GpuSelectionResult(
            adapter=hardware[0],
            source="single_hardware",
            candidates=all_adapters,
        )

    if preference == "minimum_power":
        if minimum_power_luid is not None:
            for a in hardware:
                if a.luid == minimum_power_luid and classify_gpu_adapter(a) != "virtual":
                    return GpuSelectionResult(
                        adapter=a,
                        source="dxgi_minimum_power",
                        candidates=all_adapters,
                    )
        # 节能回退：优先非虚拟核显、显存较小者
        chosen = min(
            hardware,
            key=lambda a: (
                1 if classify_gpu_adapter(a) == "virtual" else 0,
                1 if classify_gpu_adapter(a) == "discrete" else 0,
                a.dedicated_vram_bytes,
                a.index,
            ),
        )
        return GpuSelectionResult(
            adapter=chosen,
            source="heuristic",
            candidates=all_adapters,
        )

    # 高性能优先：先尊重 Windows IDXGIFactory6 标注
    if high_performance_luid is not None:
        for a in hardware:
            if a.luid == high_performance_luid and classify_gpu_adapter(a) != "virtual":
                return GpuSelectionResult(
                    adapter=a,
                    source="dxgi_high_performance",
                    candidates=all_adapters,
                )

    chosen = max(hardware, key=_heuristic_sort_key)
    return GpuSelectionResult(
        adapter=chosen,
        source="heuristic",
        candidates=all_adapters,
    )


#: 默认 GPU 偏好值（自动：优先选择高性能独显）。
GPU_PREFERENCE_AUTO: str = "auto"

#: 单个指定 GPU 偏好值前缀（格式：``adapter:<index>:<vendor:04x>:<device:04x>:<description>``）。
_GPU_PREF_ADAPTER_PREFIX: str = "adapter:"


@dataclass(frozen=True)
class GpuChoiceOption:
    """设置页「图形设备」下拉菜单条目。

    Attributes:
        value: 写入设置的持久值（``"auto"`` 或 ``"adapter:..."``）。
        label: 下拉菜单展示文本（含 GPU 序号、设备名与高性能/节能标签）。
        adapter: 关联的 DXGI 适配器；``"auto"`` 条目为 ``None``。
    """

    value: str
    label: str
    adapter: DxgiAdapterInfo | None = None


def make_adapter_preference_value(adapter: DxgiAdapterInfo) -> str:
    """把 DXGI 适配器编码为稳定的设置持久值。

    同时携带序号、PCI Vendor/Device ID 与设备名，既可在显卡顺序变化后按
    设备指纹找回，也能在双同型号显卡场景下按序号消歧。
    """
    desc = adapter.description.strip()
    return (
        f"{_GPU_PREF_ADAPTER_PREFIX}{adapter.index}:"
        f"{adapter.vendor_id:04x}:{adapter.device_id:04x}:{desc}"
    )


def parse_adapter_preference_value(
    value: str,
) -> tuple[int | None, int | None, int | None, str] | None:
    """解析设置中的 ``performance.gpu_preference`` 值。

    支持：
    - ``"adapter:<index>:<vendor_hex>:<device_hex>:<description>"``
    - 兼容纯数字索引（如 ``"1"``）

    Returns:
        ``(index, vendor_id, device_id, description)``；若为 ``"auto"`` 或无法解析则返回 ``None``。
    """
    raw = str(value or "").strip()
    if not raw or raw.lower() == GPU_PREFERENCE_AUTO:
        return None
    if raw.isdigit():
        return (int(raw), None, None, "")
    if not raw.startswith(_GPU_PREF_ADAPTER_PREFIX):
        return None
    body = raw[len(_GPU_PREF_ADAPTER_PREFIX):]
    parts = body.split(":", 3)
    if len(parts) < 4:
        return None
    try:
        idx = int(parts[0])
        vendor_id = int(parts[1], 16)
        device_id = int(parts[2], 16)
    except ValueError:
        return None
    return (idx, vendor_id, device_id, parts[3].strip())


def deduplicate_hardware_adapters(
    adapters: Sequence[DxgiAdapterInfo],
) -> list[DxgiAdapterInfo]:
    """过滤软件/虚拟适配器并按 ``(vendor_id, device_id, description)`` 去重。

    部分双显卡笔记本（如 Intel 核显）会在 ``EnumAdapters1`` 中列出多条同型号
    核显实例；保留首次（最小索引）条目可避免下拉菜单出现重复项。
    """
    seen: set[tuple[int, int, str]] = set()
    result: list[DxgiAdapterInfo] = []
    for adapter in adapters:
        kind = classify_gpu_adapter(adapter)
        if kind in ("software", "virtual"):
            continue
        key = (adapter.vendor_id, adapter.device_id, adapter.description.lower())
        if key in seen:
            continue
        seen.add(key)
        result.append(adapter)
    return result


def list_selectable_gpu_options(
    adapters: Sequence[DxgiAdapterInfo] | None = None,
    *,
    high_performance_luid: tuple[int, int] | None = None,
    minimum_power_luid: tuple[int, int] | None = None,
) -> list[GpuChoiceOption]:
    """生成设置页「图形设备」下拉菜单的可选列表。

    首项恒为 ``自动（高性能优先）``，随后按 ``EnumAdapters1`` 顺序列出去重后的
    真实硬件显卡，并在多卡环境下标注「高性能」/「节能」。

    Args:
        adapters: 可选预设适配器列表（测试注入）；为 ``None`` 时实时调用 DXGI 枚举。
        high_performance_luid: 可选高性能 LUID（为 ``None`` 且 ``adapters`` 为 ``None`` 时实时查询）。
        minimum_power_luid: 可选节能 LUID（为 ``None`` 且 ``adapters`` 为 ``None`` 时实时查询）。

    Returns:
        :class:`GpuChoiceOption` 列表（至少包含 ``"auto"`` 一项）。
    """
    live_probe = adapters is None
    actual_adapters = enumerate_dxgi_adapters() if live_probe else list(adapters)
    hp_luid = (
        query_dxgi_preferred_luid(DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE)
        if live_probe and high_performance_luid is None
        else high_performance_luid
    )
    mp_luid = (
        query_dxgi_preferred_luid(DXGI_GPU_PREFERENCE_MINIMUM_POWER)
        if live_probe and minimum_power_luid is None
        else minimum_power_luid
    )

    options: list[GpuChoiceOption] = [
        GpuChoiceOption(
            value=GPU_PREFERENCE_AUTO,
            label="自动（高性能优先）",
            adapter=None,
        )
    ]
    unique_hw = deduplicate_hardware_adapters(actual_adapters)
    multi_gpu = len(unique_hw) > 1

    # 多卡环境下确定哪个条目对应高性能/节能标签
    hp_res = (
        select_preferred_adapter(
            unique_hw, high_performance_luid=hp_luid, preference="high_performance"
        )
        if multi_gpu
        else None
    )
    mp_res = (
        select_preferred_adapter(
            unique_hw, minimum_power_luid=mp_luid, preference="minimum_power"
        )
        if multi_gpu
        else None
    )
    hp_index = hp_res.adapter.index if hp_res is not None else None
    mp_index = mp_res.adapter.index if mp_res is not None else None
    if mp_index == hp_index:
        mp_index = None

    for adapter in unique_hw:
        name = adapter.description or f"GPU {adapter.index}"
        tag = ""
        if multi_gpu:
            if adapter.index == hp_index:
                tag = "（高性能）"
            elif adapter.index == mp_index:
                tag = "（节能）"
        label = f"GPU{adapter.index} · {name}{tag}"
        options.append(
            GpuChoiceOption(
                value=make_adapter_preference_value(adapter),
                label=label,
                adapter=adapter,
            )
        )
    return options


def select_adapter_for_preference(
    adapters: Sequence[DxgiAdapterInfo],
    *,
    gpu_preference: str = GPU_PREFERENCE_AUTO,
    high_performance_luid: tuple[int, int] | None = None,
    minimum_power_luid: tuple[int, int] | None = None,
) -> GpuSelectionResult | None:
    """按用户设置（自动或指定某块显卡）选出目标 DXGI 适配器。

    当 ``gpu_preference`` 指定了某块显卡时按以下优先级匹配：
    1. ``(index, vendor_id, device_id, description)`` 全匹配；
    2. ``(vendor_id, device_id, description)`` 匹配（容忍显卡顺序变动）；
    3. ``description`` 忽略大小写匹配；
    4. 仅当设置值为纯数字索引时按 ``index`` 匹配。
    若指定的设备在当前机器上已不存在，则自动回退到「高性能优先」策略。

    Args:
        adapters: ``EnumAdapters1`` 枚举得到的适配器序列。
        gpu_preference: ``"auto"`` 或 :func:`make_adapter_preference_value` 生成的值。
        high_performance_luid: Windows 标注的高性能 GPU LUID。
        minimum_power_luid: Windows 标注的节能 GPU LUID。

    Returns:
        :class:`GpuSelectionResult`，无可用硬件适配器时返回 ``None``。
    """
    all_adapters = tuple(adapters)
    hardware = [a for a in all_adapters if not a.is_software]
    if not hardware:
        return None

    parsed = parse_adapter_preference_value(gpu_preference)
    if parsed is not None:
        pref_idx, pref_vendor, pref_device, pref_desc = parsed
        pref_desc_lower = pref_desc.lower()

        matched: DxgiAdapterInfo | None = None
        if pref_vendor is not None and pref_device is not None and pref_desc_lower:
            # 1) 全字段匹配（含序号）
            for a in hardware:
                if (
                    a.index == pref_idx
                    and a.vendor_id == pref_vendor
                    and a.device_id == pref_device
                    and a.description.lower() == pref_desc_lower
                ):
                    matched = a
                    break
            # 2) 设备指纹匹配（容忍重启/MUX 切换后 GPU0/GPU1 互换）
            if matched is None:
                for a in hardware:
                    if (
                        a.vendor_id == pref_vendor
                        and a.device_id == pref_device
                        and a.description.lower() == pref_desc_lower
                    ):
                        matched = a
                        break
            # 3) 设备名称匹配
            if matched is None:
                for a in hardware:
                    if a.description.lower() == pref_desc_lower:
                        matched = a
                        break
        elif pref_idx is not None and not pref_desc_lower:
            # 4) 纯数字索引匹配
            for a in hardware:
                if a.index == pref_idx:
                    matched = a
                    break

        if matched is not None:
            return GpuSelectionResult(
                adapter=matched,
                source="user_selected",
                candidates=all_adapters,
            )

    return select_preferred_adapter(
        all_adapters,
        high_performance_luid=high_performance_luid,
        minimum_power_luid=minimum_power_luid,
        preference="high_performance",
    )


def configure_qt_d3d_adapter(
    *,
    enabled: bool = True,
    gpu_preference: str = GPU_PREFERENCE_AUTO,
    env: MutableMapping[str, str] | None = None,
) -> GpuSelectionResult | None:
    """在创建 ``QApplication`` 前配置 ``QT_D3D_ADAPTER_INDEX`` 以路由到目标 GPU。

    Qt 6 的 ``QRhiD3D11`` 后端默认使用 ``EnumAdapters1(0)``；在双显卡笔记本上
    GPU0 通常是核显、GPU1 才是独显，导致流体/极光等 QRhi 背景始终压在核显上。
    本函数根据 ``gpu_preference``（``"auto"`` 时按 Windows ``IDXGIFactory6``
    高性能首选 + 启发式自动选择，或路由到用户指定的某块显卡）定位其在
    ``EnumAdapters1`` 中的真实序号并写入 ``QT_D3D_ADAPTER_INDEX``。

    若调用方或用户已手动设置了 ``QT_D3D_ADAPTER_INDEX``，本函数尊重该覆盖不做修改。

    Args:
        enabled: 是否启用硬件加速（``False`` 时不强制切卡，直接返回 ``None``）。
        gpu_preference: ``"auto"``（默认高性能优先）或用户指定的显卡标识。
        env: 目标环境变量映射，默认 ``os.environ``。

    Returns:
        命中并配置时返回 :class:`GpuSelectionResult`；未配置或跳过时返回 ``None``。
    """
    if not enabled or sys.platform != "win32":
        return None
    target_env = os.environ if env is None else env
    existing = target_env.get(QT_D3D_ADAPTER_INDEX_ENV, "").strip()
    if existing:
        logger.debug(
            "%s already set to %r; skipping auto GPU selection",
            QT_D3D_ADAPTER_INDEX_ENV,
            existing,
        )
        return None

    adapters = enumerate_dxgi_adapters()
    if not adapters:
        return None
    high_perf_luid = query_dxgi_preferred_luid(DXGI_GPU_PREFERENCE_HIGH_PERFORMANCE)
    result = select_adapter_for_preference(
        adapters,
        gpu_preference=gpu_preference,
        high_performance_luid=high_perf_luid,
    )
    if result is None:
        return None

    target_env[QT_D3D_ADAPTER_INDEX_ENV] = str(result.adapter.index)
    return result
