"""Windows Shell 缩略图缓存（``IThumbnailCache``）的纯 ctypes 桥接。

通过系统自带 ``thumbcache.dll`` / ``ole32.dll`` / ``shell32.dll`` / ``gdi32.dll``
查询与提取缩略图，零外部软件与第三方依赖。本模块**不 import Qt**，可独立在后台
线程与单测中使用。

分层模式（对应 ``WTS_FLAGS``）：

- ``"cache_only"`` → ``WTS_INCACHEONLY``：仅读取本机 ``thumbcache_*.db``，绝不访问网络。
- ``"fast"``       → ``WTS_FASTEXTRACT``：未命中时仅提取文件头内嵌缩略图（如 EXIF）。
- ``"extract"``    → ``WTS_EXTRACT``：允许系统代理进程（``dllhost.exe``）全量提取并写回缓存；
  网络盘 / 可移动盘可附加 ``WTS_SLOWRECLAIM`` 延长缓存寿命。

安全约定：

- 绝不传递 ``WTS_EXTRACTINPROC``（避免第三方扩展崩溃拖垮主进程）。
- ``ISharedBitmap::GetSharedBitmap`` 返回的 ``HBITMAP`` 归 ``ISharedBitmap`` 所有，
  **禁止**调用 ``DeleteObject``；本模块在 ``GetDIBits`` 拷贝像素后立即 ``Release()`` 接口。
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
import uuid
from dataclasses import dataclass
from typing import Dict, Optional

from sopeek.utils.app_logger import debug

__all__ = [
    "CLSID_LOCAL_THUMBNAIL_CACHE",
    "IID_ISHARED_BITMAP",
    "IID_ISHELL_ITEM",
    "IID_ITHUMBNAIL_CACHE",
    "SYSTEM_THUMBNAIL_SUFFIXES",
    "ThumbnailCacheResult",
    "WTS_ALPHATYPE_ARGB",
    "WTS_ALPHATYPE_RGB",
    "WTS_ALPHATYPE_UNKNOWN",
    "WTS_CACHED",
    "WTS_DEFAULT",
    "WTS_EXTRACT",
    "WTS_EXTRACTDONOTCACHE",
    "WTS_FASTEXTRACT",
    "WTS_FORCEEXTRACTION",
    "WTS_INCACHEONLY",
    "WTS_LOWQUALITY",
    "WTS_SCALETOREQUESTEDSIZE",
    "WTS_SLOWRECLAIM",
    "get_thumbnail",
    "is_network_path",
    "is_supported_platform",
    "is_system_thumbnail_suffix",
    "release_thread_cache",
    "select_thumbnail_bucket",
]

# ── COM GUID（来自 Windows SDK thumbcache.h）────────────────────────────────

CLSID_LOCAL_THUMBNAIL_CACHE: str = "{50EF4544-AC9F-4A8E-B21B-8A26180DB13F}"
IID_ITHUMBNAIL_CACHE: str = "{F676C15D-596A-4CE2-8234-33996F445DB1}"
IID_ISHARED_BITMAP: str = "{091162A4-BC96-411F-AAE8-C5122CD03363}"
IID_ISHELL_ITEM: str = "{43826D1E-E718-42EE-BC55-A1E261C37BFE}"

# ── WTS_FLAGS / WTS_CACHEFLAGS / WTS_ALPHATYPE ─────────────────────────────

WTS_EXTRACT: int = 0x00000000
WTS_INCACHEONLY: int = 0x00000001
WTS_FASTEXTRACT: int = 0x00000002
WTS_FORCEEXTRACTION: int = 0x00000004
WTS_SLOWRECLAIM: int = 0x00000008
WTS_EXTRACTDONOTCACHE: int = 0x00000020
WTS_SCALETOREQUESTEDSIZE: int = 0x00000040
# 禁止使用 WTS_EXTRACTINPROC (0x100)

WTS_DEFAULT: int = 0x00000000
WTS_LOWQUALITY: int = 0x00000001
WTS_CACHED: int = 0x00000002

WTS_ALPHATYPE_UNKNOWN: int = 0
WTS_ALPHATYPE_RGB: int = 1
WTS_ALPHATYPE_ARGB: int = 2

CLSCTX_INPROC_SERVER: int = 0x1
COINIT_MULTITHREADED: int = 0x0
S_OK: int = 0
S_FALSE: int = 1
RPC_E_CHANGED_MODE: int = -2147417850  # 0x80010106

DRIVE_REMOTE: int = 4
BI_RGB: int = 0
DIB_RGB_COLORS: int = 0

#: Windows Shell 原生支持较好的常见媒体扩展名（无点号、小写）。
#: 专业格式（psd/psb/dds/tga/qoi/icns/raw/svg/mxf/prores 等）不走系统提取，
#: 直接由 Sopeek 既有 Rust / FFmpeg / Python 引擎负责。
SYSTEM_THUMBNAIL_SUFFIXES: frozenset[str] = frozenset({
    "jpg", "jpeg", "jpe", "jfif",
    "png", "gif", "bmp", "dib",
    "webp", "tif", "tiff",
    "ico", "cur",
    "heic", "heif", "avif",
    "mp4", "mov", "avi", "wmv", "mkv", "m4v",
    "mpeg", "mpg", "3gp", "m2ts", "mts", "ts",
})

_MODE_TO_FLAGS: Dict[str, int] = {
    "cache_only": WTS_INCACHEONLY,
    "fast": WTS_FASTEXTRACT,
    "extract": WTS_EXTRACT,
    "force": WTS_FORCEEXTRACTION,
}

_IS_WINDOWS = sys.platform == "win32"
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_HRESULT = ctypes.c_long
_PTR_SIZE = ctypes.sizeof(ctypes.c_void_p)


@dataclass(frozen=True)
class ThumbnailCacheResult:
    """单次系统缩略图查询/提取的结果（BGRA 顶向下 32 位像素）。

    Attributes:
        bgra_bytes: 自顶向下 32 位 BGRA 像素缓冲（长度 == width * height * 4）。
        width: 实际返回位图宽度（像素）。
        height: 实际返回位图高度（像素）。
        is_cached: 是否直接命中系统缓存（``WTS_CACHED``）。
        is_low_quality: 返回位图是否小于请求尺寸（``WTS_LOWQUALITY``）。
        has_alpha: 位图是否包含有效透明通道（``WTSAT_ARGB``）。
    """

    bgra_bytes: bytes
    width: int
    height: int
    is_cached: bool
    is_low_quality: bool
    has_alpha: bool


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text.strip("{}")).bytes_le)


class _BITMAP(ctypes.Structure):
    _fields_ = [
        ("bmType", ctypes.c_long),
        ("bmWidth", ctypes.c_long),
        ("bmHeight", ctypes.c_long),
        ("bmWidthBytes", ctypes.c_long),
        ("bmPlanes", ctypes.c_ushort),
        ("bmBitsPixel", ctypes.c_ushort),
        ("bmBits", ctypes.c_void_p),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.c_uint32),
        ("biWidth", ctypes.c_int32),
        ("biHeight", ctypes.c_int32),
        ("biPlanes", ctypes.c_uint16),
        ("biBitCount", ctypes.c_uint16),
        ("biCompression", ctypes.c_uint32),
        ("biSizeImage", ctypes.c_uint32),
        ("biXPelsPerMeter", ctypes.c_int32),
        ("biYPelsPerMeter", ctypes.c_int32),
        ("biClrUsed", ctypes.c_uint32),
        ("biClrImportant", ctypes.c_uint32),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [
        ("bmiHeader", _BITMAPINFOHEADER),
        ("bmiColors", ctypes.c_uint32 * 1),
    ]


# ── 动态库与线程局部 COM 实例 ──────────────────────────────────────────────

_LIBS_LOCK = threading.Lock()
_ole32 = None
_shell32 = None
_gdi32 = None
_user32 = None
_kernel32 = None
_CLSID_CACHE = None
_IID_CACHE = None
_IID_SHELL_ITEM = None
_DRIVE_TYPE_CACHE: Dict[str, bool] = {}
_DRIVE_TYPE_LOCK = threading.Lock()
_THREAD_STATE = threading.local()


def _load_libraries() -> bool:
    """惰性加载系统 DLL 并声明原型（仅 Windows 执行一次）。"""
    global _ole32, _shell32, _gdi32, _user32, _kernel32
    global _CLSID_CACHE, _IID_CACHE, _IID_SHELL_ITEM
    if not _IS_WINDOWS:
        return False
    if _ole32 is not None:
        return True
    with _LIBS_LOCK:
        if _ole32 is not None:
            return True
        try:
            ole32 = ctypes.WinDLL("ole32", use_last_error=True)
            shell32 = ctypes.WinDLL("shell32", use_last_error=True)
            gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
            user32 = ctypes.WinDLL("user32", use_last_error=True)
            kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

            ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
            ole32.CoInitializeEx.restype = _HRESULT
            ole32.CoUninitialize.argtypes = []
            ole32.CoUninitialize.restype = None
            ole32.CoCreateInstance.argtypes = [
                ctypes.POINTER(_GUID),
                ctypes.c_void_p,
                ctypes.c_uint32,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            ole32.CoCreateInstance.restype = _HRESULT

            shell32.SHCreateItemFromParsingName.argtypes = [
                ctypes.c_wchar_p,
                ctypes.c_void_p,
                ctypes.POINTER(_GUID),
                ctypes.POINTER(ctypes.c_void_p),
            ]
            shell32.SHCreateItemFromParsingName.restype = _HRESULT

            gdi32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
            gdi32.GetObjectW.restype = ctypes.c_int
            gdi32.GetDIBits.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_void_p,
                ctypes.POINTER(_BITMAPINFO),
                ctypes.c_uint,
            ]
            gdi32.GetDIBits.restype = ctypes.c_int

            user32.GetDC.argtypes = [ctypes.c_void_p]
            user32.GetDC.restype = ctypes.c_void_p
            user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
            user32.ReleaseDC.restype = ctypes.c_int

            kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
            kernel32.GetDriveTypeW.restype = ctypes.c_uint

            _CLSID_CACHE = _GUID.from_string(CLSID_LOCAL_THUMBNAIL_CACHE)
            _IID_CACHE = _GUID.from_string(IID_ITHUMBNAIL_CACHE)
            _IID_SHELL_ITEM = _GUID.from_string(IID_ISHELL_ITEM)

            _ole32 = ole32
            _shell32 = shell32
            _gdi32 = gdi32
            _user32 = user32
            _kernel32 = kernel32
            return True
        except (OSError, AttributeError) as exc:
            debug(f"[win_thumbnail_cache] 加载系统 DLL 失败: {exc}")
            return False


def is_supported_platform() -> bool:
    """当前平台是否支持 Windows Shell 缩略图缓存 API。"""
    return _IS_WINDOWS and _load_libraries()


def is_system_thumbnail_suffix(suffix: str) -> bool:
    """判断扩展名（可带前导点、大小写不限）是否在系统缩略图白名单中。"""
    if not suffix:
        return False
    normalized = suffix.lstrip(".").lower()
    return normalized in SYSTEM_THUMBNAIL_SUFFIXES


def select_thumbnail_bucket(pixel_size: int) -> int:
    """将目标物理像素尺寸映射到 Windows 标准缩略图缓存桶。

    使用 96 / 256 两档匹配资源管理器 ``thumbcache_96.db`` 与
    ``thumbcache_256.db``，最大化跨应用缓存命中率。
    """
    return 256 if int(pixel_size) > 96 else 96


def is_network_path(path: str) -> bool:
    """判断路径是否位于网络驱动器或 UNC 共享上（带盘符级缓存）。"""
    if not path:
        return False
    text = str(path).replace("/", "\\")
    if text.startswith("\\\\?\\UNC\\"):
        return True
    if text.startswith("\\\\") and not text.startswith("\\\\?\\"):
        return True
    if len(text) >= 2 and text[1] == ":" and text[0].isalpha():
        drive_root = f"{text[0].upper()}:\\"
        with _DRIVE_TYPE_LOCK:
            cached = _DRIVE_TYPE_CACHE.get(drive_root)
        if cached is not None:
            return cached
        if not _IS_WINDOWS or not _load_libraries():
            return False
        try:
            is_remote = int(_kernel32.GetDriveTypeW(drive_root)) == DRIVE_REMOTE
        except Exception:  # noqa: BLE001 - 盘符探测失败按本地盘处理
            is_remote = False
        with _DRIVE_TYPE_LOCK:
            _DRIVE_TYPE_CACHE[drive_root] = is_remote
        return is_remote
    return False


def _vtable_func(com_ptr: ctypes.c_void_p, index: int, prototype):
    """按 vtable 索引绑定 COM 方法函数对象。"""
    vtable = ctypes.cast(com_ptr, ctypes.POINTER(ctypes.c_void_p)).contents.value
    if not vtable:
        raise RuntimeError("COM 对象 vtable 指针为空")
    fn_addr = ctypes.cast(
        vtable + index * _PTR_SIZE, ctypes.POINTER(ctypes.c_void_p)
    ).contents.value
    if not fn_addr:
        raise RuntimeError(f"COM vtable[{index}] 函数指针为空")
    return prototype(fn_addr)


def _com_release(com_ptr: Optional[ctypes.c_void_p]) -> None:
    """安全调用 ``IUnknown::Release``（索引 2）。"""
    if not com_ptr or not getattr(com_ptr, "value", None):
        return
    try:
        release = _vtable_func(
            com_ptr, 2, _FUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
        )
        release(com_ptr)
    except Exception:  # noqa: BLE001, S110 - COM 释放兜底
        pass


def _ensure_thread_cache() -> Optional[ctypes.c_void_p]:
    """获取当前线程的 ``IThumbnailCache`` 实例（按线程惰性初始化与复用）。"""
    if not _load_libraries():
        return None
    cache_ptr = getattr(_THREAD_STATE, "cache_ptr", None)
    if cache_ptr is not None and getattr(cache_ptr, "value", None):
        return cache_ptr

    co_init_owned = getattr(_THREAD_STATE, "co_init_owned", None)
    if co_init_owned is None:
        hr = int(_ole32.CoInitializeEx(None, COINIT_MULTITHREADED))
        if hr in (S_OK, S_FALSE):
            _THREAD_STATE.co_init_owned = True
        elif hr == RPC_E_CHANGED_MODE:
            # 当前线程已被初始化为 STA（如 UI 线程），容忍并继续复用。
            _THREAD_STATE.co_init_owned = False
        else:
            debug(f"[win_thumbnail_cache] CoInitializeEx 失败: hr=0x{hr & 0xFFFFFFFF:08X}")
            return None

    created = ctypes.c_void_p()
    hr = int(
        _ole32.CoCreateInstance(
            ctypes.byref(_CLSID_CACHE),
            None,
            CLSCTX_INPROC_SERVER,
            ctypes.byref(_IID_CACHE),
            ctypes.byref(created),
        )
    )
    if hr < 0 or not created.value:
        debug(f"[win_thumbnail_cache] CoCreateInstance 失败: hr=0x{hr & 0xFFFFFFFF:08X}")
        return None
    _THREAD_STATE.cache_ptr = created
    return created


def release_thread_cache() -> None:
    """释放当前线程持有的 ``IThumbnailCache`` 与 COM 初始化（如拥有）。"""
    cache_ptr = getattr(_THREAD_STATE, "cache_ptr", None)
    if cache_ptr is not None:
        _com_release(cache_ptr)
        _THREAD_STATE.cache_ptr = None
    co_init_owned = getattr(_THREAD_STATE, "co_init_owned", None)
    if co_init_owned and _ole32 is not None:
        try:
            _ole32.CoUninitialize()
        except Exception:  # noqa: BLE001, S110
            pass
    _THREAD_STATE.co_init_owned = None


def _read_shared_bitmap_bgra(
    shared_bitmap_ptr: ctypes.c_void_p,
) -> Optional[tuple[bytes, int, int, bool]]:
    """从 ``ISharedBitmap`` 拷贝自顶向下 32 位 BGRA 像素（不释放其 ``HBITMAP``）。"""
    # ISharedBitmap::GetSharedBitmap (index 3): HRESULT(this, HBITMAP* phbm)
    get_hbm = _vtable_func(
        shared_bitmap_ptr,
        3,
        _FUNCTYPE(_HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)),
    )
    hbm = ctypes.c_void_p()
    if int(get_hbm(shared_bitmap_ptr, ctypes.byref(hbm))) < 0 or not hbm.value:
        return None

    # ISharedBitmap::GetFormat (index 5): HRESULT(this, WTS_ALPHATYPE* pat)
    alpha_type = ctypes.c_int(WTS_ALPHATYPE_UNKNOWN)
    try:
        get_fmt = _vtable_func(
            shared_bitmap_ptr,
            5,
            _FUNCTYPE(_HRESULT, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)),
        )
        get_fmt(shared_bitmap_ptr, ctypes.byref(alpha_type))
    except Exception:  # noqa: BLE001
        alpha_type.value = WTS_ALPHATYPE_UNKNOWN

    bmp = _BITMAP()
    if int(_gdi32.GetObjectW(hbm, ctypes.sizeof(bmp), ctypes.byref(bmp))) == 0:
        return None
    width = int(bmp.bmWidth)
    height = abs(int(bmp.bmHeight))
    if width <= 0 or height <= 0:
        return None

    bmi = _BITMAPINFO()
    bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
    bmi.bmiHeader.biWidth = width
    bmi.bmiHeader.biHeight = -height  # 负高度 = 自顶向下扫描行，匹配 QImage
    bmi.bmiHeader.biPlanes = 1
    bmi.bmiHeader.biBitCount = 32
    bmi.bmiHeader.biCompression = BI_RGB
    bmi.bmiHeader.biSizeImage = width * height * 4

    buf_len = width * height * 4
    pixel_buf = ctypes.create_string_buffer(buf_len)
    hdc = _user32.GetDC(None)
    if not hdc:
        return None
    try:
        copied = int(
            _gdi32.GetDIBits(
                hdc,
                hbm,
                0,
                height,
                pixel_buf,
                ctypes.byref(bmi),
                DIB_RGB_COLORS,
            )
        )
    finally:
        _user32.ReleaseDC(None, hdc)

    if copied == 0:
        return None
    has_alpha = int(alpha_type.value) == WTS_ALPHATYPE_ARGB
    return pixel_buf.raw, width, height, has_alpha


def get_thumbnail(
    file_path: str,
    size: int = 256,
    *,
    mode: str = "cache_only",
    allow_slow_reclaim: bool = True,
    scale_to_requested: bool = False,
) -> Optional[ThumbnailCacheResult]:
    """通过 Windows ``IThumbnailCache`` 查询或提取文件缩略图。

    Args:
        file_path: 目标文件绝对路径。
        size: 期望缩略图尺寸（建议经 :func:`select_thumbnail_bucket` 对齐 96/256）。
        mode: ``"cache_only"`` | ``"fast"`` | ``"extract"`` | ``"force"``。
        allow_slow_reclaim: 提取时是否附加 ``WTS_SLOWRECLAIM``（建议网络盘开启）。
        scale_to_requested: 是否附加 ``WTS_SCALETOREQUESTEDSIZE``。

    Returns:
        命中或提取成功时返回 :class:`ThumbnailCacheResult`；未命中、不支持、
        系统禁用缩略图或平台非 Windows 时返回 ``None``（不抛异常）。
    """
    if not file_path or not _IS_WINDOWS:
        return None
    if mode not in _MODE_TO_FLAGS:
        return None
    cache_ptr = _ensure_thread_cache()
    if cache_ptr is None:
        return None

    norm_path = os.path.normpath(str(file_path))
    flags = _MODE_TO_FLAGS[mode]
    if allow_slow_reclaim and mode != "cache_only":
        flags |= WTS_SLOWRECLAIM
    if scale_to_requested:
        flags |= WTS_SCALETOREQUESTEDSIZE

    shell_item = ctypes.c_void_p()
    shared_bitmap = ctypes.c_void_p()
    try:
        hr = int(
            _shell32.SHCreateItemFromParsingName(
                norm_path,
                None,
                ctypes.byref(_IID_SHELL_ITEM),
                ctypes.byref(shell_item),
            )
        )
        if hr < 0 or not shell_item.value:
            return None

        # IThumbnailCache::GetThumbnail (index 3)
        get_thumb = _vtable_func(
            cache_ptr,
            3,
            _FUNCTYPE(
                _HRESULT,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_uint),
                ctypes.c_void_p,
            ),
        )
        out_flags = ctypes.c_uint(0)
        hr = int(
            get_thumb(
                cache_ptr,
                shell_item,
                max(16, int(size)),
                flags,
                ctypes.byref(shared_bitmap),
                ctypes.byref(out_flags),
                None,
            )
        )
        if hr < 0 or not shared_bitmap.value:
            return None

        bitmap_data = _read_shared_bitmap_bgra(shared_bitmap)
        if bitmap_data is None:
            return None
        bgra_bytes, width, height, has_alpha = bitmap_data
        raw_out = int(out_flags.value)
        return ThumbnailCacheResult(
            bgra_bytes=bgra_bytes,
            width=width,
            height=height,
            is_cached=bool(raw_out & WTS_CACHED),
            is_low_quality=bool(raw_out & WTS_LOWQUALITY),
            has_alpha=has_alpha,
        )
    except Exception as exc:  # noqa: BLE001 - COM 边界容错，降级为 None
        debug(f"[win_thumbnail_cache] get_thumbnail 异常 ({mode}): {norm_path}, {exc}")
        return None
    finally:
        # 必须先释放 ISharedBitmap（其内部持有 HBITMAP），再释放 IShellItem。
        _com_release(shared_bitmap)
        _com_release(shell_item)
