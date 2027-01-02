"""Windows 原生采集原语 —— COM/DXGI/GDI/SystemParametersInfo 的薄封装。

本模块只做三件事，且**不依赖 Qt / numpy**，可在无显示环境下安全导入：

1. :class:`DesktopWallpaperCom` —— ``IDesktopWallpaper``（Win8+ Shell COM，
   **不是 DWM**）：按显示器读取壁纸路径、纯色背景色与放置方式。这是
   Win11 下唯一能正确拿到"每显示器异图"与"纯色壁纸"的官方 API。
2. :func:`capture_desktop_dxgi` —— DXGI 桌面复制（``IDXGIOutputDuplication``
   + D3D11 暂存纹理回读）：抓取屏幕**实际呈现的像素**，用于 Windows 焦点 /
   幻灯片 / 动态壁纸 / 纯色等拿不到壁纸文件的场景。
3. :func:`capture_desktop_gdi` —— GDI ``BitBlt`` 抓屏兜底：零 COM 风险，
   任何 Windows 版本可用。

稳定性约定
----------
* 所有 COM 调用都走 :class:`ComPtr` + HRESULT 校验，任一环节失败即抛出
  :class:`CaptureError`，由上层降级到下一个后端。
* DXGI / D3D11 的 vtable 索引全部以常量集中声明并注明来源，便于审计。
* 模块导入不执行任何 COM 初始化；:func:`ensure_com` 惰性且幂等。

非 Windows 平台（或 32/64 位缺失 DLL）下所有探测函数返回不可用，不会抛异常。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Callable, List, Optional, Tuple

from sopeek.utils.app_logger import debug

# ---------------------------------------------------------------------------
# 平台守卫
# ---------------------------------------------------------------------------

IS_WINDOWS: bool = sys.platform == "win32"


class CaptureError(RuntimeError):
    """采集后端失败（COM 调用返回失败 HRESULT / DLL 缺失 / 超时等）。"""


if IS_WINDOWS:  # pragma: no cover - 仅在 Windows 下定义
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
else:  # pragma: no cover - 非 Windows 占位，保证模块可导入
    _ole32 = _user32 = _gdi32 = _kernel32 = None  # type: ignore[assignment]


# ---------------------------------------------------------------------------
# COM 基础
# ---------------------------------------------------------------------------

S_OK: int = 0
S_FALSE: int = 1
E_FAIL: int = -2147467259          # 0x80004005
E_INVALIDARG: int = -2147024809    # 0x80070057
E_OUTOFMEMORY: int = -2147024882   # 0x8007000E
CLSCTX_LOCAL_SERVER: int = 0x4
CLSCTX_INPROC_SERVER: int = 0x1

# 注意：ctypes 在 ``restype`` 为真正的 ``HRESULT`` 时会对失败码**自动抛出 OSError**，
# 这会打断依赖 "hr != S_OK 即终止" 的枚举循环（如 EnumOutputs / AcquireNextFrame），
# 使上层误判为崩溃而非"取完了"。因此本模块统一用带符号 32 位整数接收 HRESULT
# （64 位 Windows 上 HRESULT 本就是 32 位 LONG），由调用方显式 succeeded() 判断。
#
# 必须在下面的 ``argtypes/restype`` 声明之前定义，否则模块导入即 NameError。
_HRESULT = ctypes.c_long


class GUID(ctypes.Structure):
    """COM ``GUID`` 结构，支持由 ``"{...}"`` 字符串构造。"""

    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    def __init__(self, text: str = "") -> None:
        super().__init__()
        if text:
            _ole32.IIDFromString(text, ctypes.byref(self))

    def __str__(self) -> str:  # pragma: no cover - 仅调试用
        return "{%08X-%04X-%04X-%s}" % (
            self.Data1,
            self.Data2,
            self.Data3,
            "".join("%02X" % b for b in self.Data4),
        )


if IS_WINDOWS:  # pragma: no cover
    _ole32.IIDFromString.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(GUID)]
    _ole32.IIDFromString.restype = _HRESULT
    _ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    _ole32.CoTaskMemFree.restype = None
    _ole32.CoInitialize.argtypes = [ctypes.c_void_p]
    _ole32.CoInitialize.restype = _HRESULT
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(GUID),
        ctypes.c_void_p,
        ctypes.c_ulong,
        ctypes.POINTER(GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = _HRESULT


def succeeded(hr: int) -> bool:
    """判断 HRESULT 是否成功（``SUCCEEDED`` 宏等价物）。"""
    return int(hr) >= 0


def ensure_com() -> bool:
    """幂等初始化调用线程的 COM（单线程套间）。

    Returns:
        成功（含"本线程已初始化"的 ``S_FALSE``）返回 True；非 Windows 或
        初始化失败返回 False。
    """
    if not IS_WINDOWS:
        return False
    try:
        hr = _ole32.CoInitialize(None)
        return succeeded(hr)
    except (AttributeError, OSError):
        return False


def _co_task_mem_free(ptr: int) -> None:
    """释放 COM 任务分配器分配的内存（``GetWallpaper`` 返回的字符串）。"""
    if ptr and IS_WINDOWS:
        _ole32.CoTaskMemFree(ctypes.c_void_p(ptr))


class ComPtr:
    """极简 COM 接口指针包装：vtable 索引调用 + ``Release`` 生命周期。

    只实现本项目所需的调用能力（无 AddRef 语义、不做引用计数转移），
    析构时释放。所有 vtable 索引由调用方以具名常量传入。
    """

    __slots__ = ("_ptr", "_released")

    def __init__(self, ptr: Optional[int]) -> None:
        self._ptr = ctypes.c_void_p(ptr or 0)
        self._released = not bool(ptr)

    @property
    def ptr(self) -> Optional[ctypes.c_void_p]:
        """底层接口指针（已释放时为 ``None``）。"""
        return None if self._released else self._ptr

    def valid(self) -> bool:
        """接口指针是否有效。"""
        return not self._released and bool(self._ptr.value)

    def method(self, index: int, restype, *argtypes):
        """取出第 ``index`` 号虚方法并绑定为可调用对象。

        Args:
            index: vtable 索引（0/1/2 为 IUnknown 的 QI/AddRef/Release）。
            restype: 返回值 ctypes 类型。
            *argtypes: 除 ``this`` 之外的参数类型。

        Returns:
            可直接调用的 ctypes 函数对象（首参为 ``this``）。
        """
        if not self.valid():
            raise CaptureError("COM 接口指针已释放")
        vtbl = ctypes.cast(self._ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
        addr = vtbl.contents[index]
        if not addr:
            raise CaptureError(f"vtable[{index}] 为空")
        proto = ctypes.WINFUNCTYPE(restype, ctypes.c_void_p, *argtypes)
        return proto(addr)

    def query_interface(self, iid: "GUID") -> "ComPtr":
        """``IUnknown::QueryInterface``（vtable 索引 0）。

        Args:
            iid: 目标接口 IID。

        Returns:
            新的 :class:`ComPtr`；失败时其 ``valid()`` 为 False。
        """
        out = ctypes.c_void_p()
        fn = self.method(0, _HRESULT, ctypes.POINTER(GUID), ctypes.POINTER(ctypes.c_void_p))
        hr = fn(self._ptr, ctypes.byref(iid), ctypes.byref(out))
        if not succeeded(hr) or not out.value:
            return ComPtr(None)
        return ComPtr(out.value)

    def release(self) -> None:
        """``IUnknown::Release``（vtable 索引 2），幂等。"""
        if self._released:
            return
        try:
            if self._ptr.value:
                # 先通过有效指针取出 Release；过早设置 _released 会让
                # self.method() 拒绝访问，导致 COM 引用实际无法释放。
                fn = self.method(2, ctypes.c_ulong)
                fn(self._ptr)
        except (CaptureError, OSError, ValueError):
            pass
        finally:
            self._released = True
            self._ptr = ctypes.c_void_p(0)

    def __del__(self) -> None:  # pragma: no cover - 析构路径
        try:
            self.release()
        except Exception as exc:
            debug(f"释放桌面采集资源失败：{exc}")


# ---------------------------------------------------------------------------
# IDesktopWallpaper（Shell COM，非 DWM）
# ---------------------------------------------------------------------------

CLSID_DESKTOP_WALLPAPER: str = "{C2CF3110-460E-4FC1-B9D0-8A1C0C9CC4BD}"
IID_DESKTOP_WALLPAPER: str = "{B92B56A9-8B55-4E14-9A89-0199BBB6F93B}"

# vtable 索引（IUnknown 占 0/1/2，其后按 shobjidl_core.h 中的声明顺序）
_DW_GET_WALLPAPER = 4
_DW_GET_MONITOR_DEVICE_PATH_AT = 5
_DW_GET_MONITOR_DEVICE_PATH_COUNT = 6
_DW_GET_MONITOR_RECT = 7
_DW_GET_BACKGROUND_COLOR = 9
_DW_GET_POSITION = 11

#: ``DESKTOP_WALLPAPER_POSITION`` 枚举 → 可读放置方式。
_WALLPAPER_POSITIONS: Tuple[str, ...] = (
    "Center",    # 0 DWPOS_CENTER
    "Tile",      # 1 DWPOS_TILE
    "Stretch",   # 2 DWPOS_STRETCH
    "Fit",       # 3 DWPOS_FIT
    "Fill",      # 4 DWPOS_FILL
    "Span",      # 5 DWPOS_SPAN
)


def _colorref_to_rgb(colorref: int) -> Tuple[int, int, int]:
    """``COLORREF``（0x00BBGGRR）→ ``(r, g, b)``。"""
    return (
        int(colorref) & 0xFF,
        (int(colorref) >> 8) & 0xFF,
        (int(colorref) >> 16) & 0xFF,
    )


class DesktopWallpaperCom:
    """``IDesktopWallpaper`` 封装：每显示器壁纸路径 / 背景色 / 放置方式。

    典型用法::

        dw = DesktopWallpaperCom.create()
        if dw:
            for i in range(dw.monitor_count()):
                mid = dw.monitor_id(i)
                path = dw.wallpaper(mid)
                rect = dw.monitor_rect(mid)
    """

    __slots__ = ("_itf",)

    def __init__(self, itf: ComPtr) -> None:
        self._itf = itf

    @classmethod
    def create(cls) -> Optional["DesktopWallpaperCom"]:
        """创建 COM 实例；不可用（非 Win8+ / COM 失败）时返回 ``None``。

        Returns:
            实例或 ``None``。
        """
        if not IS_WINDOWS or not ensure_com():
            return None
        try:
            clsid = GUID(CLSID_DESKTOP_WALLPAPER)
            iid = GUID(IID_DESKTOP_WALLPAPER)
            out = ctypes.c_void_p()
            hr = _ole32.CoCreateInstance(
                ctypes.byref(clsid),
                None,
                CLSCTX_LOCAL_SERVER,
                ctypes.byref(iid),
                ctypes.byref(out),
            )
            if not succeeded(hr) or not out.value:
                return None
            return cls(ComPtr(out.value))
        except (OSError, ValueError, CaptureError):
            return None

    def close(self) -> None:
        """释放底层接口。"""
        self._itf.release()

    # -- 显示器枚举 ---------------------------------------------------------

    def monitor_count(self) -> int:
        """显示器数量；失败返回 0。"""
        try:
            fn = self._itf.method(
                _DW_GET_MONITOR_DEVICE_PATH_COUNT, _HRESULT, ctypes.POINTER(ctypes.c_uint)
            )
            count = ctypes.c_uint(0)
            hr = fn(self._itf.ptr, ctypes.byref(count))
            return int(count.value) if succeeded(hr) else 0
        except (CaptureError, OSError):
            return 0

    def monitor_id(self, index: int) -> str:
        """第 ``index`` 台显示器的设备路径（``IDesktopWallpaper`` 的 monitorID）。

        Args:
            index: 0 基索引。

        Returns:
            设备路径字符串；失败返回空串。
        """
        try:
            fn = self._itf.method(
                _DW_GET_MONITOR_DEVICE_PATH_AT,
                _HRESULT,
                ctypes.c_uint,
                ctypes.POINTER(ctypes.c_void_p),
            )
            out = ctypes.c_void_p()
            hr = fn(self._itf.ptr, ctypes.c_uint(int(index)), ctypes.byref(out))
            if not succeeded(hr) or not out.value:
                return ""
            text = ctypes.wstring_at(out.value)
            _co_task_mem_free(out.value)
            return text
        except (CaptureError, OSError):
            return ""

    def monitor_rect(self, monitor_id: str) -> Optional[Tuple[int, int, int, int]]:
        """显示器的虚拟桌面矩形 ``(left, top, right, bottom)``（**物理像素**）。

        Args:
            monitor_id: :meth:`monitor_id` 返回的设备路径。

        Returns:
            ``(l, t, r, b)``；失败返回 ``None``。
        """
        try:
            fn = self._itf.method(
                _DW_GET_MONITOR_RECT, _HRESULT, ctypes.c_wchar_p, ctypes.POINTER(wintypes.RECT)
            )
            rect = wintypes.RECT()
            hr = fn(self._itf.ptr, monitor_id, ctypes.byref(rect))
            if not succeeded(hr):
                return None
            return (int(rect.left), int(rect.top), int(rect.right), int(rect.bottom))
        except (CaptureError, OSError):
            return None

    # -- 壁纸与背景 ---------------------------------------------------------

    def wallpaper(self, monitor_id: str = "") -> str:
        """指定显示器（或全局）的壁纸文件路径。

        Args:
            monitor_id: 设备路径；空串表示全局默认。

        Returns:
            文件路径；无壁纸（纯色）或失败时返回空串。
        """
        try:
            fn = self._itf.method(
                _DW_GET_WALLPAPER,
                _HRESULT,
                ctypes.c_wchar_p,
                ctypes.POINTER(ctypes.c_void_p),
            )
            out = ctypes.c_void_p()
            hr = fn(self._itf.ptr, monitor_id or None, ctypes.byref(out))
            if not succeeded(hr) or not out.value:
                return ""
            text = ctypes.wstring_at(out.value)
            _co_task_mem_free(out.value)
            return text
        except (CaptureError, OSError):
            return ""

    def background_color(self) -> Optional[Tuple[int, int, int]]:
        """纯色壁纸的背景色 ``(r, g, b)``；失败返回 ``None``。"""
        try:
            fn = self._itf.method(
                _DW_GET_BACKGROUND_COLOR, _HRESULT, ctypes.POINTER(wintypes.DWORD)
            )
            value = wintypes.DWORD(0)
            hr = fn(self._itf.ptr, ctypes.byref(value))
            return _colorref_to_rgb(value.value) if succeeded(hr) else None
        except (CaptureError, OSError):
            return None

    def position(self) -> str:
        """壁纸放置方式；失败时回退 ``"Fill"``。"""
        try:
            # GetPosition 的原生签名是 HRESULT GetPosition(out POSITION*)，
            # 不能按无参数函数调用，否则会破坏 Win64 调用约定。
            fn = self._itf.method(
                _DW_GET_POSITION, _HRESULT, ctypes.POINTER(ctypes.c_int)
            )
            value = ctypes.c_int(0)
            hr = fn(self._itf.ptr, ctypes.byref(value))
            if succeeded(hr) and 0 <= value.value < len(_WALLPAPER_POSITIONS):
                return _WALLPAPER_POSITIONS[value.value]
        except (CaptureError, OSError):
            pass
        return "Fill"


# ---------------------------------------------------------------------------
# GDI 抓屏（零 COM 风险兜底）
# ---------------------------------------------------------------------------

SRCCOPY: int = 0x00CC0020
CAPTUREBLT: int = 0x40000000
DIB_RGB_COLORS: int = 0
SM_XVIRTUALSCREEN: int = 76
SM_YVIRTUALSCREEN: int = 77
SM_CXVIRTUALSCREEN: int = 78
SM_CYVIRTUALSCREEN: int = 79


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", wintypes.DWORD * 3)]


def virtual_screen_rect() -> Tuple[int, int, int, int]:
    """虚拟桌面矩形 ``(x, y, w, h)``（物理像素，进程 DPI 感知下的取值）。"""
    if not IS_WINDOWS:
        return (0, 0, 0, 0)
    x = _user32.GetSystemMetrics(SM_XVIRTUALSCREEN)
    y = _user32.GetSystemMetrics(SM_YVIRTUALSCREEN)
    w = _user32.GetSystemMetrics(SM_CXVIRTUALSCREEN)
    h = _user32.GetSystemMetrics(SM_CYVIRTUALSCREEN)
    return (int(x), int(y), int(w), int(h))


if IS_WINDOWS:  # pragma: no cover
    _user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetWindowRect.restype = ctypes.c_int
    _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _user32.GetClientRect.restype = ctypes.c_int
    _user32.ClientToScreen.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.POINT)]
    _user32.ClientToScreen.restype = ctypes.c_int


def window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """取得窗口的外矩形 ``(x, y, w, h)``（物理像素，与 :func:`virtual_screen_rect` 同坐标系）。

    壁纸源画布以 Win32 虚拟桌面物理像素为坐标基准，因此采样窗口矩形必须同样取自
    Win32（``GetWindowRect``），而**不能**用 Qt 的逻辑像素几何（二者在 DPI 感知进程里
    相差一个 devicePixelRatio）。两者同属 Win32 坐标系，无论进程是否开启 DPI 感知都
    严格对齐。失败时返回 ``(0, 0, 0, 0)``。

    Args:
        hwnd: 窗口句柄（``QWidget.winId()``）。

    Returns:
        ``(x, y, w, h)`` 物理像素矩形。
    """
    if not IS_WINDOWS or not hwnd:
        return (0, 0, 0, 0)
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(int(hwnd), ctypes.byref(rect)):
        return (0, 0, 0, 0)
    return (
        int(rect.left),
        int(rect.top),
        int(rect.right - rect.left),
        int(rect.bottom - rect.top),
    )


def client_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """取得窗口客户区的屏幕矩形 ``(x, y, w, h)``（物理像素）。

    与 :func:`window_rect` 不同，本函数排除非客户区边框。调用方可只传顶层
    ``HWND``，避免为普通 Qt 子控件调用 ``winId()`` 而把内容树原生化。

    Args:
        hwnd: 顶层窗口句柄。

    Returns:
        客户区在虚拟桌面中的物理像素矩形；失败返回 ``(0, 0, 0, 0)``。
    """
    if not IS_WINDOWS or not hwnd:
        return (0, 0, 0, 0)
    rect = wintypes.RECT()
    origin = wintypes.POINT(0, 0)
    if not _user32.GetClientRect(int(hwnd), ctypes.byref(rect)):
        return (0, 0, 0, 0)
    if not _user32.ClientToScreen(int(hwnd), ctypes.byref(origin)):
        return (0, 0, 0, 0)
    return (
        int(origin.x),
        int(origin.y),
        int(rect.right - rect.left),
        int(rect.bottom - rect.top),
    )


def capture_desktop_gdi(
    rect: Optional[Tuple[int, int, int, int]] = None,
) -> Optional[bytes]:
    """以 GDI ``BitBlt`` 抓取桌面区域，返回 BGRA 原始字节（自顶向下）。

    Args:
        rect: ``(x, y, w, h)`` 物理像素矩形；``None`` 表示整个虚拟桌面。

    Returns:
        长度 ``w * h * 4`` 的 ``bytes``（BGRA，首行为顶行）；失败返回 ``None``。

    Raises:
        CaptureError: 非 Windows 平台。
    """
    if not IS_WINDOWS:
        raise CaptureError("GDI 抓屏仅支持 Windows")
    vx, vy, vw, vh = virtual_screen_rect()
    if rect is None:
        rect = (vx, vy, vw, vh)
    x, y, w, h = (int(v) for v in rect)
    w = max(1, min(w, vw))
    h = max(1, min(h, vh))

    screen_dc = _user32.GetDC(None)
    if not screen_dc:
        raise CaptureError("GetDC(NULL) 失败")
    mem_dc = None
    bitmap = None
    try:
        mem_dc = _gdi32.CreateCompatibleDC(screen_dc)
        if not mem_dc:
            raise CaptureError("CreateCompatibleDC 失败")
        bitmap = _gdi32.CreateCompatibleBitmap(screen_dc, w, h)
        if not bitmap:
            raise CaptureError("CreateCompatibleBitmap 失败")
        old = _gdi32.SelectObject(mem_dc, bitmap)
        try:
            if not _gdi32.BitBlt(mem_dc, 0, 0, w, h, screen_dc, x, y, SRCCOPY | CAPTUREBLT):
                raise CaptureError("BitBlt 失败")
        finally:
            if old:
                _gdi32.SelectObject(mem_dc, old)

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        # 负高度 ⇒ 自顶向下 DIB，省去逐行翻转
        bmi.bmiHeader.biHeight = -h
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        lines = _gdi32.GetDIBits(
            mem_dc, bitmap, 0, h, buf, ctypes.byref(bmi), DIB_RGB_COLORS
        )
        if lines != h:
            raise CaptureError(f"GetDIBits 返回 {lines} 行，期望 {h} 行")
        return bytes(buf)
    finally:
        if bitmap:
            _gdi32.DeleteObject(bitmap)
        if mem_dc:
            _gdi32.DeleteDC(mem_dc)
        _user32.ReleaseDC(None, screen_dc)


# ---------------------------------------------------------------------------
# DXGI 桌面复制（可选后端）
# ---------------------------------------------------------------------------

IID_IDXGIFACTORY1: str = "{770AAE78-F26F-4DBA-A829-253C83D1B387}"
IID_IDXGIOUTPUT1: str = "{00CDDEA8-939B-4B83-A340-A685226666CC}"
IID_ID3D11TEXTURE2D: str = "{6F15AAF2-D208-4E89-9AB4-489535D34F9C}"

# IDXGIFactory1 vtable：IUnknown(0-2) + IDXGIObject(3-6) + IDXGIFactory(7-11)
_XGI_FACTORY1_ENUM_ADAPTERS1 = 12
# IDXGIAdapter1 vtable：IUnknown(0-2) + IDXGIObject(3-6) + IDXGIAdapter(7-9)
_XGI_ADAPTER1_ENUM_OUTPUTS = 7
# IDXGIOutput1 vtable：IUnknown(0-2) + IDXGIObject(3-6) + IDXGIOutput(7-17)
_XGI_OUTPUT1_DUPLICATE_OUTPUT = 21
# IDXGIOutputDuplication vtable：IUnknown(0-2) + IDXGIObject(3-6)
_XGI_DUP_ACQUIRE_NEXT_FRAME = 8
_XGI_DUP_RELEASE_FRAME = 14
# ID3D11Device vtable（IUnknown 之后）
_D3D11_CREATE_TEXTURE2D = 5
_D3D11_GET_IMMEDIATE_CONTEXT = 40
# ID3D11DeviceContext vtable（IUnknown + ID3D11DeviceChild 之后）
_D3D11_CTX_MAP = 14
_D3D11_CTX_UNMAP = 15
_D3D11_CTX_COPY_RESOURCE = 47

DXGI_FORMAT_B8G8R8A8_UNORM: int = 87
D3D11_USAGE_STAGING: int = 3
D3D11_CPU_ACCESS_READ: int = 0x20000
D3D11_MAP_READ: int = 1
D3D11_CREATE_DEVICE_BGRA_SUPPORT: int = 0x20
D3D_FEATURE_LEVEL_11_0: int = 0xB000
D3D11_SDK_VERSION: int = 7
D3D_DRIVER_TYPE_HARDWARE: int = 1

DXGI_ERROR_WAIT_TIMEOUT: int = 0x887A0027
DXGI_ERROR_ACCESS_LOST: int = 0x887A0026
DXGI_ERROR_UNSUPPORTED: int = 0x887A0004
DXGI_ERROR_NOT_CURRENTLY_AVAILABLE: int = 0x887A0022


class _DXGI_OUTPUT_DESC(ctypes.Structure):
    _fields_ = [
        ("DeviceName", ctypes.c_wchar * 32),
        ("DesktopCoordinates", wintypes.RECT),
        ("AttachedToDesktop", wintypes.BOOL),
        ("Rotation", ctypes.c_uint),
        ("Monitor", wintypes.HMONITOR),
    ]


class _DXGI_OUTDUPL_FRAME_INFO(ctypes.Structure):
    _fields_ = [
        ("LastPresentTime", ctypes.c_longlong),
        ("LastMouseUpdateTime", ctypes.c_longlong),
        ("AccumulatedFrames", ctypes.c_uint),
        ("RectsCoalesced", wintypes.BOOL),
        ("ProtectedContentMaskedOut", wintypes.BOOL),
        ("PointerPosition", wintypes.POINT),
        ("TotalMetadataBufferSize", ctypes.c_uint),
        ("PointerShapeBufferSize", ctypes.c_uint),
    ]


class _D3D11_TEXTURE2D_DESC(ctypes.Structure):
    _fields_ = [
        ("Width", ctypes.c_uint),
        ("Height", ctypes.c_uint),
        ("MipLevels", ctypes.c_uint),
        ("ArraySize", ctypes.c_uint),
        ("Format", ctypes.c_uint),
        ("SampleCount", ctypes.c_uint),
        ("SampleQuality", ctypes.c_uint),
        ("Usage", ctypes.c_uint),
        ("BindFlags", ctypes.c_uint),
        ("CPUAccessFlags", ctypes.c_uint),
        ("MiscFlags", ctypes.c_uint),
    ]


class _D3D11_MAPPED_SUBRESOURCE(ctypes.Structure):
    _fields_ = [
        ("pData", ctypes.c_void_p),
        ("RowPitch", ctypes.c_uint),
        ("DepthPitch", ctypes.c_uint),
    ]


def _dxgi_error_name(hr: int) -> str:
    """把常见 DXGI 错误码翻译为可读文本（便于日志诊断）。"""
    hr = int(hr)
    names = {
        DXGI_ERROR_WAIT_TIMEOUT: "DXGI_ERROR_WAIT_TIMEOUT",
        DXGI_ERROR_ACCESS_LOST: "DXGI_ERROR_ACCESS_LOST",
        DXGI_ERROR_UNSUPPORTED: "DXGI_ERROR_UNSUPPORTED",
        DXGI_ERROR_NOT_CURRENTLY_AVAILABLE: "DXGI_ERROR_NOT_CURRENTLY_AVAILABLE",
    }
    return names.get(hr, f"HRESULT(0x{hr & 0xFFFFFFFF:08X})")


class _DxgiSession:
    """DXGI 桌面复制会话：D3D11 设备 + 每台显示器的 ``IDXGIOutputDuplication``。

    生命周期内持有 COM 对象，用完必须 :meth:`close`（本类也实现了
    上下文管理器协议）。
    """

    def __init__(self) -> None:
        self._device: Optional[ComPtr] = None
        self._context: Optional[ComPtr] = None
        self._factory: Optional[ComPtr] = None
        self._duplications: List[ComPtr] = []
        self._descs: List[Tuple[int, int, int, int]] = []

    # -- 建立 ---------------------------------------------------------------

    def open(self) -> None:
        """建立 D3D11 设备与全部显示器的桌面复制通道。

        Raises:
            CaptureError: DLL 缺失、COM 初始化失败、设备创建失败或没有任何
                可用输出。
        """
        if not IS_WINDOWS:
            raise CaptureError("DXGI 桌面复制仅支持 Windows")
        if not ensure_com():
            raise CaptureError("COM 初始化失败")

        try:
            d3d11 = ctypes.WinDLL("d3d11", use_last_error=True)
            dxgi = ctypes.WinDLL("dxgi", use_last_error=True)
        except OSError as exc:
            raise CaptureError(f"加载 d3d11/dxgi 失败: {exc}") from exc

        device = ctypes.c_void_p()
        feature_level = ctypes.c_uint(0)
        context = ctypes.c_void_p()
        create = d3d11.D3D11CreateDevice
        create.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_uint),
            ctypes.c_uint,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
            ctypes.POINTER(ctypes.c_uint),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        create.restype = _HRESULT
        level = ctypes.c_uint(D3D_FEATURE_LEVEL_11_0)
        hr = create(
            None,
            D3D_DRIVER_TYPE_HARDWARE,
            None,
            D3D11_CREATE_DEVICE_BGRA_SUPPORT,
            ctypes.byref(level),
            1,
            D3D11_SDK_VERSION,
            ctypes.byref(device),
            ctypes.byref(feature_level),
            ctypes.byref(context),
        )
        if not succeeded(hr) or not device.value:
            raise CaptureError(f"D3D11CreateDevice 失败: {_dxgi_error_name(hr)}")
        self._device = ComPtr(device.value)
        self._context = ComPtr(context.value) if context.value else None
        if self._context is None:
            raise CaptureError("无法获取 D3D11 即时上下文")

        factory = ctypes.c_void_p()
        hr = dxgi.CreateDXGIFactory1(
            ctypes.byref(GUID(IID_IDXGIFACTORY1)), ctypes.byref(factory)
        )
        if not succeeded(hr) or not factory.value:
            raise CaptureError(f"CreateDXGIFactory1 失败: {_dxgi_error_name(hr)}")
        self._factory = ComPtr(factory.value)

        self._enum_outputs()

    def _enum_outputs(self) -> None:
        """枚举全部适配器的输出，为已连接的显示器建立复制通道。"""
        assert self._factory is not None
        enum_adapters = self._factory.method(
            _XGI_FACTORY1_ENUM_ADAPTERS1,
            _HRESULT,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
        )
        adapter_index = 0
        while True:
            adapter_ptr = ctypes.c_void_p()
            hr = enum_adapters(
                self._factory.ptr, ctypes.c_uint(adapter_index), ctypes.byref(adapter_ptr)
            )
            adapter_index += 1
            if hr != S_OK or not adapter_ptr.value:
                break
            adapter = ComPtr(adapter_ptr.value)
            try:
                self._enum_adapter_outputs(adapter)
            finally:
                adapter.release()

        if not self._duplications:
            raise CaptureError("未找到任何可复制的显示输出")

    def _enum_adapter_outputs(self, adapter: ComPtr) -> None:
        """枚举单个适配器的输出并逐个建立桌面复制。"""
        enum_outputs = adapter.method(
            _XGI_ADAPTER1_ENUM_OUTPUTS,
            _HRESULT,
            ctypes.c_uint,
            ctypes.POINTER(ctypes.c_void_p),
        )
        output_index = 0
        while True:
            output_ptr = ctypes.c_void_p()
            hr = enum_outputs(
                adapter.ptr, ctypes.c_uint(output_index), ctypes.byref(output_ptr)
            )
            output_index += 1
            if hr != S_OK or not output_ptr.value:
                break
            output = ComPtr(output_ptr.value)
            try:
                desc = _DXGI_OUTPUT_DESC()
                get_desc = output.method(
                    7, _HRESULT, ctypes.POINTER(_DXGI_OUTPUT_DESC)
                )
                if not succeeded(get_desc(output.ptr, ctypes.byref(desc))):
                    continue
                if not desc.AttachedToDesktop:
                    continue
                output1 = output.query_interface(GUID(IID_IDXGIOUTPUT1))
                if not output1.valid():
                    continue
                try:
                    dup_ptr = ctypes.c_void_p()
                    duplicate = output1.method(
                        _XGI_OUTPUT1_DUPLICATE_OUTPUT,
                        _HRESULT,
                        ctypes.c_void_p,
                        ctypes.POINTER(ctypes.c_void_p),
                    )
                    hr = duplicate(
                        output1.ptr, self._device.ptr, ctypes.byref(dup_ptr)
                    )
                    if not succeeded(hr) or not dup_ptr.value:
                        continue
                finally:
                    output1.release()
                r = desc.DesktopCoordinates
                self._duplications.append(ComPtr(dup_ptr.value))
                self._descs.append(
                    (int(r.left), int(r.top), int(r.right - r.left), int(r.bottom - r.top))
                )
            finally:
                output.release()

    # -- 抓取 ---------------------------------------------------------------

    @property
    def output_descs(self) -> List[Tuple[int, int, int, int]]:
        """已建立复制通道的显示器矩形列表 ``(x, y, w, h)``（物理像素）。"""
        return list(self._descs)

    def grab(self, index: int, timeout_ms: int = 200, attempts: int = 3) -> Optional[bytes]:
        """抓取第 ``index`` 台显示器的一帧，返回 BGRA 原始字节（自顶向下）。

        Args:
            index: 显示器索引（对应 :attr:`output_descs` 顺序）。
            timeout_ms: ``AcquireNextFrame`` 单次超时（毫秒）。
            attempts: 超时后的重试次数（桌面未更新时会超时，需重试）。

        Returns:
            ``(w, h, bytes)`` 语义见下；失败返回 ``None``。

        Raises:
            CaptureError: 会话未打开或索引越界。
        """
        if not self._duplications:
            raise CaptureError("DXGI 会话未打开")
        if not 0 <= index < len(self._duplications):
            raise CaptureError(f"显示器索引越界: {index}")
        dup = self._duplications[index]
        width, height = self._descs[index][2], self._descs[index][3]

        frame_info = _DXGI_OUTDUPL_FRAME_INFO()
        resource_ptr = ctypes.c_void_p()
        acquire = dup.method(
            _XGI_DUP_ACQUIRE_NEXT_FRAME,
            _HRESULT,
            ctypes.c_uint,
            ctypes.POINTER(_DXGI_OUTDUPL_FRAME_INFO),
            ctypes.POINTER(ctypes.c_void_p),
        )
        release_frame = dup.method(_XGI_DUP_RELEASE_FRAME, _HRESULT)

        hr = DXGI_ERROR_WAIT_TIMEOUT
        for _ in range(max(1, attempts)):
            hr = acquire(
                dup.ptr,
                ctypes.c_uint(timeout_ms),
                ctypes.byref(frame_info),
                ctypes.byref(resource_ptr),
            )
            if succeeded(hr) and resource_ptr.value:
                break
            if hr == DXGI_ERROR_ACCESS_LOST:
                raise CaptureError("DXGI 桌面复制访问丢失（会话需重建）")
        if not succeeded(hr) or not resource_ptr.value:
            return None

        resource = ComPtr(resource_ptr.value)
        try:
            return self._read_texture(resource, width, height)
        finally:
            resource.release()
            release_frame(dup.ptr)

    def _read_texture(self, resource: ComPtr, width: int, height: int) -> Optional[bytes]:
        """把桌面纹理拷到暂存纹理并回读到 CPU（BGRA，自顶向下）。"""
        assert self._device is not None and self._context is not None
        texture = resource.query_interface(GUID(IID_ID3D11TEXTURE2D))
        if not texture.valid():
            return None
        staging = None
        try:
            desc = _D3D11_TEXTURE2D_DESC()
            desc.Width = width
            desc.Height = height
            desc.MipLevels = 1
            desc.ArraySize = 1
            desc.Format = DXGI_FORMAT_B8G8R8A8_UNORM
            desc.SampleCount = 1
            desc.SampleQuality = 0
            desc.Usage = D3D11_USAGE_STAGING
            desc.BindFlags = 0
            desc.CPUAccessFlags = D3D11_CPU_ACCESS_READ
            desc.MiscFlags = 0

            staging_ptr = ctypes.c_void_p()
            create_tex = self._device.method(
                _D3D11_CREATE_TEXTURE2D,
                _HRESULT,
                ctypes.POINTER(_D3D11_TEXTURE2D_DESC),
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
            )
            hr = create_tex(
                self._device.ptr, ctypes.byref(desc), None, ctypes.byref(staging_ptr)
            )
            if not succeeded(hr) or not staging_ptr.value:
                return None
            staging = ComPtr(staging_ptr.value)

            copy = self._context.method(
                _D3D11_CTX_COPY_RESOURCE, None, ctypes.c_void_p, ctypes.c_void_p
            )
            copy(self._context.ptr, staging.ptr, texture.ptr)

            mapped = _D3D11_MAPPED_SUBRESOURCE()
            do_map = self._context.method(
                _D3D11_CTX_MAP,
                _HRESULT,
                ctypes.c_void_p,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.c_uint,
                ctypes.POINTER(_D3D11_MAPPED_SUBRESOURCE),
            )
            hr = do_map(
                self._context.ptr,
                staging.ptr,
                0,
                D3D11_MAP_READ,
                0,
                ctypes.byref(mapped),
            )
            if not succeeded(hr) or not mapped.pData:
                return None
            try:
                row_bytes = width * 4
                out = bytearray(row_bytes * height)
                # 必须拿到 bytearray 自身的可写视图；对 bytes(out) 做 memmove 会
                # 写进一个立刻被丢弃的临时不可变副本（结果全 0）。
                dst = (ctypes.c_char * len(out)).from_buffer(out)
                base = int(mapped.pData)
                row_pitch = int(mapped.RowPitch)
                if row_pitch == row_bytes:
                    ctypes.memmove(dst, ctypes.c_void_p(base), row_bytes * height)
                else:
                    for row in range(height):  # 行距含对齐填充，逐行拷贝
                        ctypes.memmove(
                            ctypes.byref(dst, row * row_bytes),
                            ctypes.c_void_p(base + row * row_pitch),
                            row_bytes,
                        )
                del dst  # 解除导出，否则 bytes(out) 会因缓冲区被导出而报错
                return bytes(out)
            finally:
                unmap = self._context.method(
                    _D3D11_CTX_UNMAP, None, ctypes.c_void_p, ctypes.c_uint
                )
                unmap(self._context.ptr, staging.ptr, 0)
        finally:
            texture.release()
            if staging is not None:
                staging.release()

    # -- 生命周期 -----------------------------------------------------------

    def close(self) -> None:
        """释放全部 COM 对象（幂等）。"""
        for dup in self._duplications:
            dup.release()
        self._duplications = []
        self._descs = []
        if self._context is not None:
            self._context.release()
            self._context = None
        if self._device is not None:
            self._device.release()
            self._device = None
        if self._factory is not None:
            self._factory.release()
            self._factory = None

    def __enter__(self) -> "_DxgiSession":
        self.open()
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()


def capture_desktop_dxgi(
    rect: Optional[Tuple[int, int, int, int]] = None,
    timeout_ms: int = 200,
) -> Optional[bytes]:
    """以 DXGI 桌面复制抓取指定屏幕区域，返回 BGRA 原始字节（自顶向下）。

    一次性会话（抓取后立即释放全部 COM 对象），适合低频快照场景。

    Args:
        rect: ``(x, y, w, h)`` 物理像素矩形；``None`` 表示整个虚拟桌面。
            跨显示器时按各显示器矩形分别抓取后拼接。
        timeout_ms: ``AcquireNextFrame`` 超时（毫秒）。

    Returns:
        ``bytes``（BGRA，首行为顶行）；任何失败返回 ``None``。
    """
    try:
        session = _DxgiSession()
    except CaptureError:
        return None
    try:
        session.open()
    except CaptureError:
        session.close()
        return None

    try:
        descs = session.output_descs
        if not descs:
            return None
        if rect is None:
            frames = []
            for i in range(len(descs)):
                data = session.grab(i, timeout_ms)
                if data is None:
                    return None
                frames.append((descs[i], data))
            return _stitch_frames(frames)

        x, y, w, h = (int(v) for v in rect)
        pieces = []
        for i, (mx, my, mw, mh) in enumerate(descs):
            ix0, iy0 = max(x, mx), max(y, my)
            ix1, iy1 = min(x + w, mx + mw), min(y + h, my + mh)
            if ix1 <= ix0 or iy1 <= iy0:
                continue
            data = session.grab(i, timeout_ms)
            if data is None:
                return None
            pieces.append(((ix0, iy0, ix1 - ix0, iy1 - iy0), (mx, my), data, (mw, mh)))
        if not pieces:
            return None
        return _compose_pieces(pieces, w, h)
    except CaptureError:
        return None
    finally:
        session.close()


def _stitch_frames(frames: List[Tuple[Tuple[int, int, int, int], bytes]]) -> bytes:
    """把各显示器的帧按虚拟桌面坐标拼接为一整幅图（BGRA）。

    Args:
        frames: ``((mx, my, mw, mh), data)`` 列表。

    Returns:
        拼接后的 BGRA 字节；无帧时返回空 ``bytes``。
    """
    if not frames:
        return b""
    min_x = min(f[0][0] for f in frames)
    min_y = min(f[0][1] for f in frames)
    max_x = max(f[0][0] + f[0][2] for f in frames)
    max_y = max(f[0][1] + f[0][3] for f in frames)
    out_w, out_h = max_x - min_x, max_y - min_y
    out = bytearray(out_w * out_h * 4)
    for (mx, my, mw, mh), data in frames:
        for row in range(mh):
            dst = ((my - min_y) + row) * out_w * 4 + (mx - min_x) * 4
            src = row * mw * 4
            out[dst : dst + mw * 4] = data[src : src + mw * 4]
    return bytes(out)


def _compose_pieces(
    pieces: List[Tuple[Tuple[int, int, int, int], Tuple[int, int], bytes, Tuple[int, int]]],
    out_w: int,
    out_h: int,
) -> bytes:
    """把多显示器裁切块按请求矩形拼接到同一输出缓冲（BGRA）。

    Args:
        pieces: ``((ix, iy, iw, ih), (mx, my), data, (mw, mh))`` 列表。
        out_w: 输出宽度。
        out_h: 输出高度。

    Returns:
        拼接后的 BGRA 字节。
    """
    out = bytearray(out_w * out_h * 4)
    x0 = min(p[0][0] for p in pieces)
    y0 = min(p[0][1] for p in pieces)
    for (ix, iy, iw, ih), (mx, my), data, (mw, _mh) in pieces:
        for row in range(ih):
            src_row = (iy - my) + row
            dst_row = (iy - y0) + row
            src = src_row * mw * 4 + (ix - mx) * 4
            dst = dst_row * out_w * 4 + (ix - x0) * 4
            out[dst : dst + iw * 4] = data[src : src + iw * 4]
    return bytes(out)


# ---------------------------------------------------------------------------
# SystemParametersInfo / 注册表兜底
# ---------------------------------------------------------------------------

SPI_GETDESKWALLPAPER: int = 0x0073
MAX_PATH: int = 260


def wallpaper_path_spi() -> str:
    """通过 ``SystemParametersInfoW(SPI_GETDESKWALLPAPER)`` 读取壁纸路径。

    Returns:
        文件路径；失败返回空串。
    """
    if not IS_WINDOWS:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(MAX_PATH)
        if _user32.SystemParametersInfoW(SPI_GETDESKWALLPAPER, MAX_PATH, buffer, 0):
            return buffer.value or ""
    except (OSError, ValueError):
        pass
    return ""


def registry_desktop_values() -> Tuple[str, str, str]:
    """读取 ``Control Panel\\Desktop`` 的壁纸路径 / 放置方式 / 平铺标记。

    Returns:
        ``(path, wallpaper_style, tile_wallpaper)``；读取失败时返回空串。
    """
    if not IS_WINDOWS:
        return ("", "", "")
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return ("", "", "")
    values = {"WallPaper": "", "WallpaperStyle": "", "TileWallpaper": ""}
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Desktop")
        try:
            for name in values:
                try:
                    values[name] = str(winreg.QueryValueEx(key, name)[0])
                except OSError:
                    values[name] = ""
        finally:
            winreg.CloseKey(key)
    except OSError:
        return ("", "", "")
    return (values["WallPaper"], values["WallpaperStyle"], values["TileWallpaper"])


def registry_background_color() -> Optional[Tuple[int, int, int]]:
    """读取注册表里"桌面背景纯色"（``Control Panel\\Colors\\Background``）。

    该值是 ``"r g b"`` 形式的字符串（如 ``"0 0 0"``）。

    Returns:
        ``(r, g, b)``；读取或解析失败返回 ``None``。
    """
    if not IS_WINDOWS:
        return None
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return None
    try:
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Control Panel\Colors")
        try:
            raw = str(winreg.QueryValueEx(key, "Background")[0])
        finally:
            winreg.CloseKey(key)
    except OSError:
        return None
    parts = raw.split()
    if len(parts) < 3:
        return None
    try:
        return tuple(max(0, min(255, int(p))) for p in parts[:3])  # type: ignore[return-value]
    except ValueError:
        return None


# ---------------------------------------------------------------------------
# DWM 原生云母桥接（实验性）
# ---------------------------------------------------------------------------
#
# Windows 11 起 ``dwmapi.dll`` 暴露了「系统背景类型」（System Backdrop）能力，
# 通过 ``DwmSetWindowAttribute(DWMWA_SYSTEMBACKDROP_TYPE=38, ...)`` 让 DWM 在
# 窗口客户区直接绘制原生 Mica / Acrylic。本项目自研了一套纯 CPU 的云母实现
# （见 :mod:`ui.mica.engine` / :mod:`ui.mica.material`），但原生路径在正确性
# （与系统主题、圆角、标题栏完全一致）与零开销上无可替代，因此提供一个
# 「实验性原生 DWM 开关」：开启时隐藏自研层并委托 DWM 绘制。
#
# 该桥接是**最佳努力**的：
# * 非 Windows / ``dwmapi.dll`` 缺失 / 函数不存在（Win10 及更早）/ 调用失败，
#   一律返回 ``False``，上层据此回退到自研层，绝不抛异常。
# * ``DWMWA_SYSTEMBACKDROP_TYPE`` 是 Win11 才有的属性，老系统上
#   ``DwmSetWindowAttribute`` 会返回 ``E_INVALIDARG``，这里静默失败即可。

#: ``DwmSetWindowAttribute`` 的 ``dwAttribute`` 取值：系统背景类型（Win11+）。
DWMWA_SYSTEMBACKDROP_TYPE: int = 38

#: ``DwmSetWindowAttribute`` 的 ``dwAttribute`` 取值：窗口深浅色模式。
#: Windows 10 1809–1909（Build 17763–18984）为 19；
#: Windows 10 20H1+（Build >= 18985）与 Windows 11 为 20。
DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1: int = 19
DWMWA_USE_IMMERSIVE_DARK_MODE: int = 20

#: ``DWMSBT_*`` 背景类型枚举（``DwmSetWindowAttribute`` 的 ``pvAttribute`` 值）。
DWMSBT_DISABLED: int = 0
DWMSBT_MAINWINDOW: int = 2          # 主窗口云母（Mica）
DWMSBT_TRANSIENTWINDOW: int = 3     # 瞬态窗口（Mica Alt）
DWMSBT_TABBEDWINDOW: int = 4       # 标签窗口（Mica Alt）


class _MARGINS(ctypes.Structure):
    """``DwmExtendFrameIntoClientArea`` 的 ``MARGINS`` 结构。"""

    _fields_ = [
        ("cxLeftWidth", ctypes.c_int),
        ("cxRightWidth", ctypes.c_int),
        ("cyTopHeight", ctypes.c_int),
        ("cyBottomHeight", ctypes.c_int),
    ]


_dwmapi = None  # type: ignore[var-annotated]


def _get_dwmapi() -> Optional[object]:
    """惰性、幂等地取得 ``dwmapi.dll`` 的 ctypes 句柄；缺失时缓存 ``None``。

    Returns:
        ``ctypes.WinDLL("dwmapi")`` 句柄；非 Windows 或加载失败返回 ``None``。
    """
    global _dwmapi
    if _dwmapi is not None:
        return _dwmapi  # 可能是 None（已探测过缺失）
    if not IS_WINDOWS:
        _dwmapi = None
        return None
    try:
        _dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)
    except OSError:
        _dwmapi = None
    return _dwmapi


def dwm_set_system_backdrop(hwnd: int, backdrop_type: int) -> bool:
    """``DwmSetWindowAttribute(DWMWA_SYSTEMBACKDROP_TYPE, ...)`` 薄封装。

    Args:
        hwnd: 窗口句柄（``QWidget.winId()``）。
        backdrop_type: ``DWMSBT_*`` 之一（如 :data:`DWMSBT_MAINWINDOW`）。

    Returns:
        调用成功（``SUCCEEDED``）返回 True；否则 False（含非 Windows / 缺失
        / 旧系统不支持该属性）。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    lib = _get_dwmapi()
    if lib is None:
        return False
    fn = getattr(lib, "DwmSetWindowAttribute", None)
    if fn is None:
        return False
    fn.argtypes = [wintypes.HWND, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    fn.restype = _HRESULT
    value = ctypes.c_uint(int(backdrop_type))
    hr = fn(
        int(hwnd),
        ctypes.c_uint(DWMWA_SYSTEMBACKDROP_TYPE),
        ctypes.byref(value),
        ctypes.c_uint(ctypes.sizeof(value)),
    )
    return succeeded(hr)


def dwm_use_dark_mode(hwnd: int, dark: bool) -> bool:
    """``DwmSetWindowAttribute(DWMWA_USE_IMMERSIVE_DARK_MODE, ...)`` 薄封装。

    按微软 Windows 10 / 11 版本规范自动选择属性 ID：
    * Build >= 18985（Win10 20H1+ / Win11）：优先使用 ``20``，失败时回退 ``19``；
    * 17763 <= Build < 18985（Win10 1809–1909）：使用 ``19``；
    * Build < 17763（更早 Win10）：不支持，直接返回 ``False``。

    Args:
        hwnd: 窗口句柄。
        dark: 是否深色模式。

    Returns:
        调用成功返回 True；否则 False（含非 Windows / 缺失 / 旧系统不支持）。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    lib = _get_dwmapi()
    if lib is None:
        return False
    fn = getattr(lib, "DwmSetWindowAttribute", None)
    if fn is None:
        return False
    fn.argtypes = [wintypes.HWND, ctypes.c_uint, ctypes.c_void_p, ctypes.c_uint]
    fn.restype = _HRESULT
    build = windows_build_number()
    if 0 < build < 17763:
        return False
    attrs = (
        (DWMWA_USE_IMMERSIVE_DARK_MODE, DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1)
        if (build == 0 or build >= 18985)
        else (DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1,)
    )
    value = ctypes.c_uint(1 if dark else 0)
    for attr in attrs:
        hr = fn(
            int(hwnd),
            ctypes.c_uint(attr),
            ctypes.byref(value),
            ctypes.c_uint(ctypes.sizeof(value)),
        )
        if succeeded(hr):
            return True
    return False


def is_dwm_composition_enabled() -> bool:
    """查询桌面窗口管理器（DWM）合成是否已启用（``DwmIsCompositionEnabled``）。

    Windows 8/10/11 正常桌面环境下返回 ``True``；若处于禁用 DWM 合成的
    远程会话或异常图形环境则返回 ``False``。
    """
    if not IS_WINDOWS:
        return False
    lib = _get_dwmapi()
    if lib is None:
        return False
    fn = getattr(lib, "DwmIsCompositionEnabled", None)
    if fn is None:
        return False
    try:
        fn.argtypes = [ctypes.POINTER(wintypes.BOOL)]
        fn.restype = _HRESULT
        enabled = wintypes.BOOL(0)
        hr = fn(ctypes.byref(enabled))
        return succeeded(hr) and bool(enabled.value)
    except OSError:
        return False


def dwm_extend_frame_into_client_area(hwnd: int, extend: bool) -> bool:
    """``DwmExtendFrameIntoClientArea`` 薄封装：把客户区帧扩展到窗内。

    开启（``extend=True``）时四边 margin 设为 ``-1``，使整个客户区都成为
    「可透出系统背景」的区域，原生 Mica 才能铺满；关闭（``extend=False``）
    时四边归零，恢复正常客户区。

    Args:
        hwnd: 窗口句柄。
        extend: 是否扩展帧到客户区。

    Returns:
        调用成功返回 True；否则 False（含非 Windows / 缺失）。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    lib = _get_dwmapi()
    if lib is None:
        return False
    fn = getattr(lib, "DwmExtendFrameIntoClientArea", None)
    if fn is None:
        return False
    fn.argtypes = [wintypes.HWND, ctypes.POINTER(_MARGINS)]
    fn.restype = _HRESULT
    margins = _MARGINS(-1, -1, -1, -1) if extend else _MARGINS(0, 0, 0, 0)
    hr = fn(int(hwnd), ctypes.byref(margins))
    return succeeded(hr)


def set_native_mica(hwnd: int, enabled: bool) -> bool:
    """开启 / 关闭原生 DWM 云母（实验性开关的底层入口，最佳努力）。

    开启时：把系统背景类型设为 :data:`DWMSBT_MAINWINDOW`（Mica），并把帧
    扩展到整个客户区，使 DWM 绘制的云母铺满窗口；同时上层应**隐藏自研云母
    层**以避免双重绘制。关闭时：把背景类型置回 :data:`DWMSBT_DISABLED` 并
    收回帧扩展，恢复普通客户区（自研层重新接管）。

    Args:
        hwnd: 窗口句柄。
        enabled: 是否启用原生 DWM 云母。

    Returns:
        两步均成功返回 True；任一失败返回 False（上层据此回退自研层）。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    backdrop = DWMSBT_MAINWINDOW if enabled else DWMSBT_DISABLED
    ok_backdrop = dwm_set_system_backdrop(hwnd, backdrop)
    ok_extend = dwm_extend_frame_into_client_area(hwnd, enabled)
    return ok_backdrop and ok_extend


# ---------------------------------------------------------------------------
# DWM 原生亚克力模糊与窗口圆角区域（Windows 10 1803+ / Windows 11 通用）
# ---------------------------------------------------------------------------
#
# ``user32.SetWindowCompositionAttribute(WCA_ACCENT_POLICY=19)`` 下的
# ``ACCENT_ENABLE_ACRYLICBLURBEHIND=4`` 在 Windows 10 (1803+) 与 Windows 11
# 上均可直接由 DWM 合成器对窗口背后任意内容进行硬件加速实时模糊，无需截屏。
# 对于圆形 / 胶囊 / 动态圆角形变浮窗，配合 ``SetWindowRgn`` 把 DWM 模糊区域
# 精确裁切到当前圆角轮廓内，再用上层 Qt 抗锯齿描边封边，即可兼顾零截屏开销
# 与任意形状的平滑亚克力观感。

WCA_ACCENT_POLICY: int = 19

ACCENT_DISABLED: int = 0
ACCENT_ENABLE_BLURBEHIND: int = 3
ACCENT_ENABLE_ACRYLICBLURBEHIND: int = 4

GWL_EXSTYLE: int = -20
WS_EX_LAYERED: int = 0x00080000


def is_window_layered(hwnd: int) -> bool:
    """检测目标窗口是否设置了 ``WS_EX_LAYERED`` 扩展样式。

    在 Windows 10 上，采用 ``UpdateLayeredWindow`` 的 ``WS_EX_LAYERED``
    分层窗口与 ``ACCENT_ENABLE_ACRYLICBLURBEHIND`` 互斥（DWM 会跳过其
    Accent 模糊通道），需改由无 ``WS_EX_LAYERED`` 的伴生底层窗口承载。
    """
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return False
    fn = getattr(_user32, "GetWindowLongPtrW", None) or getattr(
        _user32, "GetWindowLongW", None
    )
    if fn is None:
        return False
    try:
        fn.argtypes = [wintypes.HWND, ctypes.c_int]
        fn.restype = ctypes.c_ssize_t
        ex_style = int(fn(int(hwnd), GWL_EXSTYLE))
        return bool(ex_style & WS_EX_LAYERED)
    except (OSError, TypeError, ValueError):
        return False


class _ACCENT_POLICY(ctypes.Structure):
    """``SetWindowCompositionAttribute`` 的 ``ACCENT_POLICY`` 结构。"""

    _fields_ = [
        ("AccentState", ctypes.c_int),
        ("AccentFlags", ctypes.c_uint),
        ("GradientColor", ctypes.c_uint),
        ("AnimationId", ctypes.c_int),
    ]


class _WINDOWCOMPOSITIONATTRIBDATA(ctypes.Structure):
    """``SetWindowCompositionAttribute`` 的属性数据包结构。"""

    _fields_ = [
        ("Attribute", ctypes.c_int),
        ("Data", ctypes.c_void_p),
        ("SizeOfData", ctypes.c_size_t),
    ]


def windows_build_number() -> int:
    """返回当前 Windows 内部版本号（如 Win10 22H2=19045、Win11 22H2=22621）；非 Windows 返回 0。"""
    if not IS_WINDOWS:
        return 0
    try:
        return int(sys.getwindowsversion().build)
    except (AttributeError, OSError, ValueError):
        return 0


def dwm_supports_system_backdrop() -> bool:
    """当前系统是否支持 ``DWMWA_SYSTEMBACKDROP_TYPE``（Windows 11 22H2 Build 22621+）。"""
    return windows_build_number() >= 22621


def is_battery_saver_enabled() -> bool:
    """查询 Windows 是否处于「节能模式 / 省电模式」（开启时 DWM 会自动关闭亚克力模糊）。"""
    if not IS_WINDOWS:
        return False
    try:
        class _SYSTEM_POWER_STATUS(ctypes.Structure):
            _fields_ = [
                ("ACLineStatus", ctypes.c_ubyte),
                ("BatteryFlag", ctypes.c_ubyte),
                ("BatteryLifePercent", ctypes.c_ubyte),
                ("SystemStatusFlag", ctypes.c_ubyte),
                ("BatteryLifeTime", wintypes.DWORD),
                ("BatteryFullLifeTime", wintypes.DWORD),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.GetSystemPowerStatus.argtypes = [ctypes.POINTER(_SYSTEM_POWER_STATUS)]
        k32.GetSystemPowerStatus.restype = wintypes.BOOL
        status = _SYSTEM_POWER_STATUS()
        if k32.GetSystemPowerStatus(ctypes.byref(status)):
            return bool(status.SystemStatusFlag & 1)
    except (OSError, AttributeError, ValueError):
        pass
    return False


#: 进程级亚克力运行时故障原因（任一窗口检测到亚克力异常时记录，供全局浮窗等联动回退）。
_acrylic_runtime_fault: Optional[str] = None
_acrylic_fault_listeners: List[Callable[[str], None]] = []


def report_acrylic_fault(reason: str) -> None:
    """上报当前设备亚克力运行时故障，并通知已注册的全局浮窗等监听器即时回退。"""
    global _acrylic_runtime_fault
    text = str(reason or "亚克力渲染异常").strip() or "亚克力渲染异常"
    _acrylic_runtime_fault = text
    for listener in list(_acrylic_fault_listeners):
        try:
            listener(text)
        except Exception as exc:  # noqa: BLE001 - 单个监听器异常不阻断其它回调
            debug(f"[winapi] 亚克力故障监听器回调失败：{exc}")


def clear_acrylic_fault() -> None:
    """清除进程级亚克力故障标记（用于 DWM 状态恢复重新探测或单元测试复位）。"""
    global _acrylic_runtime_fault
    _acrylic_runtime_fault = None


def get_acrylic_fault() -> Optional[str]:
    """返回当前记录的设备亚克力运行时故障原因；无故障时返回 ``None``。"""
    return _acrylic_runtime_fault


def register_acrylic_fault_listener(callback: Callable[[str], None]) -> None:
    """注册设备亚克力故障回调（幂等）。"""
    if callback not in _acrylic_fault_listeners:
        _acrylic_fault_listeners.append(callback)


def unregister_acrylic_fault_listener(callback: Callable[[str], None]) -> None:
    """注销设备亚克力故障回调（幂等）。"""
    try:
        _acrylic_fault_listeners.remove(callback)
    except ValueError:
        pass


def is_acrylic_available_for_device() -> Tuple[bool, str]:
    """综合检测当前设备是否具备正常显示原生亚克力的条件。

    Returns:
        ``(available, reason)``：可用时返回 ``(True, "")``；不可用时返回
        ``(False, 原因描述)``（含故障熔断、DWM 未启用、系统透明关闭、节能模式）。
    """
    if not IS_WINDOWS:
        return False, "非 Windows 平台"
    if _acrylic_runtime_fault:
        return False, f"设备亚克力已触发故障熔断（{_acrylic_runtime_fault}）"
    if not is_dwm_composition_enabled():
        return False, "DWM 合成未启用"
    if not is_system_transparency_enabled():
        return False, "Windows 系统「透明效果」已关闭（EnableTransparency=0）"
    if is_battery_saver_enabled():
        return False, "Windows 处于节能模式（Battery Saver），DWM 会停用亚克力模糊"
    return True, ""


def acrylic_environment_diagnostics(hwnd: int = 0) -> dict:
    """返回当前系统的亚克力环境诊断信息，便于排查跨机不生效原因。"""
    build = windows_build_number()
    info = {
        "build": build,
        "dwm_composition": is_dwm_composition_enabled(),
        "transparency_enabled": is_system_transparency_enabled(),
        "battery_saver": is_battery_saver_enabled(),
        "supports_system_backdrop": build >= 22621,
        "supports_host_backdrop": build >= 22000,
        "supports_wca_acrylic": build >= 17134,
        "runtime_fault": _acrylic_runtime_fault,
    }
    if hwnd:
        info["is_layered"] = is_window_layered(hwnd)
    return info


def is_system_transparency_enabled() -> bool:
    """查询 Windows 系统设置中的「透明效果」总开关。

    读取 ``HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Themes\\Personalize``
    下的 ``EnableTransparency``。非 Windows 返回 ``False``；注册表项缺失或
    读取失败时默认返回 ``True``（Windows 默认开启透明效果）。

    Returns:
        系统是否允许透明 / 亚克力效果。
    """
    if not IS_WINDOWS:
        return False
    try:
        import winreg
    except ImportError:  # pragma: no cover
        return True
    try:
        key = winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize",
        )
        try:
            value, _ = winreg.QueryValueEx(key, "EnableTransparency")
            return bool(int(value))
        finally:
            winreg.CloseKey(key)
    except (OSError, ValueError, TypeError):
        return True


def rgba_to_abgr(r: int, g: int, b: int, a: int) -> int:
    """将 ``(r, g, b, a)`` 通道编码为 Win32 ``GradientColor`` 的 ``0xAABBGGRR``。"""
    rc = max(0, min(255, int(r)))
    gc = max(0, min(255, int(g)))
    bc = max(0, min(255, int(b)))
    ac = max(0, min(255, int(a)))
    return (ac << 24) | (bc << 16) | (gc << 8) | rc


def set_window_acrylic(
    hwnd: int,
    enabled: bool,
    *,
    tint_rgba: Tuple[int, int, int, int] = (32, 32, 32, 160),
    dark: Optional[bool] = None,
    fallback_blur: bool = True,
) -> bool:
    """为指定窗口开启 / 关闭 Windows 10 & 11 通用 DWM 原生亚克力模糊。

    优先使用 ``ACCENT_ENABLE_ACRYLICBLURBEHIND``（Win10 1803+ / Win11），
    调用失败且 ``fallback_blur=True`` 时自动降级为 ``ACCENT_ENABLE_BLURBEHIND``
    （兼容早期 Win10）。所有错误一律安全返回 ``False``，不抛异常。

    Args:
        hwnd: 顶层窗口句柄。
        enabled: True 开启亚克力模糊，False 关闭。
        tint_rgba: 亚克力染色与不透明度 ``(r, g, b, a)``（0–255）；开启时
            alpha 自动下限钳制到 1（Win11 下 alpha=0 会导致亚克力失效）。
        dark: 可选，同步设置 ``DWMWA_USE_IMMERSIVE_DARK_MODE``。
        fallback_blur: 亚克力调用失败时是否降级尝试基础毛玻璃模糊。

    Returns:
        调用成功返回 True；否则 False。
    """
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return False
    fn = getattr(_user32, "SetWindowCompositionAttribute", None)
    if fn is None:
        return False
    try:
        fn.argtypes = [wintypes.HWND, ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA)]
        fn.restype = wintypes.BOOL
    except (AttributeError, TypeError):
        return False

    if dark is not None:
        dwm_use_dark_mode(hwnd, bool(dark))

    if not enabled:
        policy = _ACCENT_POLICY(ACCENT_DISABLED, 0, 0, 0)
        data = _WINDOWCOMPOSITIONATTRIBDATA(
            WCA_ACCENT_POLICY,
            ctypes.addressof(policy),
            ctypes.sizeof(policy),
        )
        try:
            return bool(fn(int(hwnd), ctypes.byref(data)))
        except OSError:
            return False

    if not is_dwm_composition_enabled():
        debug("[winapi] DWM 合成未启用，跳过 WCA 亚克力设置")
        return False

    build = windows_build_number()
    # Windows 10 上，WS_EX_LAYERED（UpdateLayeredWindow）分层窗口与
    # ACCENT_ENABLE_ACRYLICBLURBEHIND 互斥：DWM 会忽略其模糊通道，但 API
    # 仍可能返回 TRUE 误导调用方。此处主动拒绝并返回 False，由上层使用
    # 伴生底层窗口或降级渲染。
    if 0 < build < 22000 and is_window_layered(hwnd):
        debug(
            f"[winapi] Win10 (Build {build}) 上目标窗口 0x{int(hwnd):X} 带有 "
            "WS_EX_LAYERED，拒绝直接施加 WCA 亚克力以避免失效"
        )
        return False

    r, g, b, a = tint_rgba
    # ACCENT_ENABLE_ACRYLICBLURBEHIND 始于 Windows 10 1803 (Build 17134)；
    # Build 10240–16299（1507–1709）不支持状态 4，直接走 ACCENT_ENABLE_BLURBEHIND。
    if build == 0 or build >= 17134:
        # Win11 下 GradientColor 的 alpha=0 会使 ACCENT_ENABLE_ACRYLICBLURBEHIND
        # 失效变为全透明，因此开启时至少保留 1；AccentFlags=2 是 Win10 1803–22H2
        # 启用亚克力渐变染色与模糊的关键标志位。
        gradient_color = rgba_to_abgr(r, g, b, max(1, int(a)))
        policy = _ACCENT_POLICY(ACCENT_ENABLE_ACRYLICBLURBEHIND, 2, gradient_color, 0)
        data = _WINDOWCOMPOSITIONATTRIBDATA(
            WCA_ACCENT_POLICY,
            ctypes.addressof(policy),
            ctypes.sizeof(policy),
        )
        try:
            if bool(fn(int(hwnd), ctypes.byref(data))):
                return True
        except OSError:
            pass

    if not fallback_blur:
        return False

    # ACCENT_ENABLE_BLURBEHIND (3) 的标准规范参数为 AccentFlags=0, GradientColor=0
    blur_policy = _ACCENT_POLICY(ACCENT_ENABLE_BLURBEHIND, 0, 0, 0)
    blur_data = _WINDOWCOMPOSITIONATTRIBDATA(
        WCA_ACCENT_POLICY,
        ctypes.addressof(blur_policy),
        ctypes.sizeof(blur_policy),
    )
    try:
        return bool(fn(int(hwnd), ctypes.byref(blur_data)))
    except OSError:
        return False


def set_window_rounded_region(
    hwnd: int,
    x: int,
    y: int,
    width: int,
    height: int,
    radius: int,
) -> bool:
    """用 Win32 ``SetWindowRgn`` 把窗口裁切为圆角矩形或正圆（物理像素坐标）。

    配合 :func:`set_window_acrylic` 使用，使 DWM 模糊层精确贴合圆形、胶囊
    或展开/收拢动画中的圆角卡片轮廓，避免四角溢出直角模糊块。

    Args:
        hwnd: 窗口句柄。
        x: 区域左上角 X（物理像素）。
        y: 区域左上角 Y（物理像素）。
        width: 区域宽度（物理像素）。
        height: 区域高度（物理像素）。
        radius: 圆角半径（物理像素）。

    Returns:
        设置成功返回 True；否则 False。
    """
    if not IS_WINDOWS or not hwnd or _user32 is None or _gdi32 is None:
        return False
    w = max(1, int(width))
    h = max(1, int(height))
    r = max(0, int(radius))
    x1 = int(x)
    y1 = int(y)
    # GDI CreateRoundRectRgn / CreateEllipticRgn 的右/下边界为 exclusive，
    # 加 1 使区域完整覆盖目标像素尺寸。
    x2 = x1 + w + 1
    y2 = y1 + h + 1

    try:
        _user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        _user32.SetWindowRgn.restype = ctypes.c_int

        if w == h and r * 2 >= w:
            _gdi32.CreateEllipticRgn.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            _gdi32.CreateEllipticRgn.restype = wintypes.HRGN
            hrgn = _gdi32.CreateEllipticRgn(x1, y1, x2, y2)
        else:
            _gdi32.CreateRoundRectRgn.argtypes = [
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
            ]
            _gdi32.CreateRoundRectRgn.restype = wintypes.HRGN
            diameter = min(r * 2, w, h)
            hrgn = _gdi32.CreateRoundRectRgn(x1, y1, x2, y2, diameter, diameter)

        if not hrgn:
            return False

        # SetWindowRgn 成功后系统接管 hrgn 所有权，绝不能再 DeleteObject；
        # 仅失败时手动释放，防止 GDI 句柄泄漏。
        ok = bool(_user32.SetWindowRgn(int(hwnd), hrgn, True))
        if not ok:
            _gdi32.DeleteObject(hrgn)
        return ok
    except OSError:
        return False


def clear_window_region(hwnd: int) -> bool:
    """清除窗口自定义区域（恢复默认矩形区域）。"""
    if not IS_WINDOWS or not hwnd or _user32 is None:
        return False
    try:
        _user32.SetWindowRgn.argtypes = [wintypes.HWND, wintypes.HRGN, wintypes.BOOL]
        _user32.SetWindowRgn.restype = ctypes.c_int
        return bool(_user32.SetWindowRgn(int(hwnd), None, True))
    except OSError:
        return False


def clear_window_gdi_surface(hwnd: int) -> bool:
    """将窗口 GDI 重定向表面清空为全零（透明黑色 RGBA=0）。

    主窗口因 ``prewarm_top_level_rhi()`` 运行在 D3D11 ``Direct3DSurface`` 上，
    若建窗或从非亚克力模式切回时 GDI 表面曾被 ``WM_ERASEBKGND`` 填为不透明
    底色，切换后吞掉 ``WM_ERASEBKGND`` 会导致旧尺寸的不透明 GDI 矩形残留，
    缩小时被裁剪、放大时新区域露出正常亚克力。此处用 ``PatBlt(BLACKNESS)``
    一次性清零整个客户区 GDI 位图（不影响 DirectComposition / QRhi 视觉层）。
    """
    if not IS_WINDOWS or not hwnd or _user32 is None or _gdi32 is None:
        return False
    try:
        _user32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
        _user32.GetClientRect.restype = wintypes.BOOL
        _user32.GetDC.argtypes = [wintypes.HWND]
        _user32.GetDC.restype = wintypes.HDC
        _user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
        _user32.ReleaseDC.restype = ctypes.c_int
        _gdi32.PatBlt.argtypes = [
            wintypes.HDC,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            wintypes.DWORD,
        ]
        _gdi32.PatBlt.restype = wintypes.BOOL

        rect = wintypes.RECT()
        if not _user32.GetClientRect(int(hwnd), ctypes.byref(rect)):
            return False
        w = int(rect.right - rect.left)
        h = int(rect.bottom - rect.top)
        if w <= 0 or h <= 0:
            return False
        hdc = _user32.GetDC(int(hwnd))
        if not hdc:
            return False
        try:
            # BLACKNESS (0x00000042) 将 RGB 与 Alpha 全部清零。
            return bool(_gdi32.PatBlt(hdc, 0, 0, w, h, 0x00000042))
        finally:
            _user32.ReleaseDC(int(hwnd), hdc)
    except OSError:
        return False


def set_native_acrylic(
    hwnd: int,
    enabled: bool,
    *,
    dark: Optional[bool] = None,
    tint_rgba: Tuple[int, int, int, int] = (32, 32, 32, 160),
) -> bool:
    """为标准无边框圆角窗口（主窗口 / 设置窗口）开启或关闭原生 DWM 亚克力。

    * **Windows 11**：优先使用官方 ``DWMWA_SYSTEMBACKDROP_TYPE = DWMSBT_TRANSIENTWINDOW (3)``
      与 ``DwmExtendFrameIntoClientArea(-1)``，零双窗口开销、完美跟随圆角与阴影；
    * **Windows 10 (1803+)**：自动回退到 ``SetWindowCompositionAttribute(ACCENT_ENABLE_ACRYLICBLURBEHIND)``；
    * 关闭时置回 ``DWMSBT_DISABLED`` 与 ``ACCENT_DISABLED``，同时保留
      ``ExpandedClientAreaHint`` 所需的帧扩展以维护原生圆角与阴影。
    """
    if not IS_WINDOWS or not hwnd:
        return False
    if dark is not None:
        dwm_use_dark_mode(hwnd, bool(dark))
    if not enabled:
        # Win11 (Build >= 22621) 开启亚克力仅走 DWMWA_SYSTEMBACKDROP_TYPE，
        # 关闭时只需复位该属性；不再额外调用未文档化的 WCA ACCENT_DISABLED，
        # 避免与 DirectComposition / QRhiWidget 合成竞争导致局部透明或纯白。
        if dwm_supports_system_backdrop():
            if dwm_set_system_backdrop(hwnd, DWMSBT_DISABLED):
                return True
        return set_window_acrylic(hwnd, False)

    if not is_dwm_composition_enabled():
        return False

    if dwm_supports_system_backdrop():
        dwm_extend_frame_into_client_area(hwnd, True)
        if dwm_set_system_backdrop(hwnd, DWMSBT_TRANSIENTWINDOW):
            return True
    dwm_extend_frame_into_client_area(hwnd, True)
    return set_window_acrylic(
        hwnd,
        True,
        tint_rgba=tint_rgba,
        dark=dark,
        fallback_blur=True,
    )
