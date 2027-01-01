# -*- coding: utf-8 -*-
"""Windows 10 (1809+) & Windows 11 原生矢量圆角亚克力背景引擎。

为什么不用顶层窗口 ``SetWindowCompositionAttribute(ACCENT_ENABLE_ACRYLICBLURBEHIND)`` +
``SetWindowRgn``？
实测在 Windows 11 (Build 22621 / 26100 / 26300) 上，DWM 合成器会忽略
``SetWindowRgn`` 与 ``DwmEnableBlurBehindWindow(hRgnBlur)``，导致模糊区域始终
铺满整个 HWND 矩形边界，在圆形或大圆角浮窗外侧露出丑陋的矩形模糊块。

本模块采用 WinUI 3 / Fluent Design 同源的 Windows 原生合成架构：

1. 为宿主窗口创建一个轻量的鼠标穿透伴生底层窗口（``WS_EX_NOREDIRECTIONBITMAP |
   WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW``），紧贴宿主窗口
   Z 序正下方（``SetWindowPos(backdrop, host, ...)``）。
2. 在该窗口上开启 ``ACCENT_ENABLE_HOSTBACKDROP (5)``，通过 ``combase.dll`` +
   ``CoreMessaging.dll`` 激活 ``Windows.UI.Composition.Compositor``。
3. 以 ``CreateHostBackdropBrush()`` 为源，套用 D2D1 硬件加速高斯模糊
   （``CLSID_D2D1GaussianBlur``），并用 ``CompositionRoundedRectangleGeometry`` +
   ``CompositionGeometricClip`` 做 **GPU 矢量抗锯齿圆角裁剪**。

优势：
* **零截屏、零 CPU 模糊开销**，100% DWM/GPU 硬件实时模糊背后任意桌面与窗口内容；
* **任意形状精确裁剪**：正圆、胶囊、任意圆角矩形以及动画逐帧形变全部严格钳制在
  轮廓之内，圆外 100% 透明干净；
* **零外部依赖**：纯 Python ``ctypes`` 调用系统内置 WinRT/COM，兼容 Win10 1809+
  与所有 Win11 版本；不支持的系统或测试环境自动返回 ``False`` 优雅降级。
"""

from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes
from typing import Optional

from sopeek.ui.mica.winapi import (
    IS_WINDOWS,
    WCA_ACCENT_POLICY,
    _ACCENT_POLICY,
    _WINDOWCOMPOSITIONATTRIBDATA,
    clear_window_region,
    set_window_acrylic,
    set_window_rounded_region,
    windows_build_number,
)
from sopeek.utils.app_logger import debug, warning

#: ``SetWindowCompositionAttribute`` 启用 HostBackdrop 通道的状态值。
ACCENT_ENABLE_HOSTBACKDROP: int = 5

#: 默认高斯模糊半径（D2D1 StandardDeviation，轻量柔和磨砂质感）。
DEFAULT_BLUR_AMOUNT: float = 9.0

_BACKDROP_WND_CLASS = "SopeekRoundedAcrylicBackdrop"
_WCA_BACKDROP_WND_CLASS = "SopeekWcaAcrylicBackdrop"
_WM_ERASEBKGND = 0x0014

if IS_WINDOWS:  # pragma: no cover - 仅 Windows 加载系统 DLL
    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
    _combase = ctypes.WinDLL("combase", use_last_error=True)
    try:
        _coremsg = ctypes.WinDLL("CoreMessaging", use_last_error=True)
    except OSError:
        _coremsg = None
else:  # pragma: no cover
    _user32 = _kernel32 = _ole32 = _combase = _coremsg = None  # type: ignore[assignment]


class _GUID(ctypes.Structure):
    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    def __init__(self, text: str = "") -> None:
        super().__init__()
        if text and _ole32 is not None:
            fn = _ole32.IIDFromString
            fn.argtypes = [ctypes.c_wchar_p, ctypes.POINTER(_GUID)]
            fn.restype = ctypes.c_long
            fn(text, ctypes.byref(self))


class _DispatcherQueueOptions(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("threadType", ctypes.c_int),
        ("apartmentType", ctypes.c_int),
    ]


class _Vec2(ctypes.Structure):
    _fields_ = [("X", ctypes.c_float), ("Y", ctypes.c_float)]


_WNDPROC_T = ctypes.WINFUNCTYPE(
    ctypes.c_ssize_t,
    wintypes.HWND,
    ctypes.c_uint,
    wintypes.WPARAM,
    wintypes.LPARAM,
)


class _WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", ctypes.c_uint),
        ("style", ctypes.c_uint),
        ("lpfnWndProc", _WNDPROC_T),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", ctypes.c_wchar_p),
        ("lpszClassName", ctypes.c_wchar_p),
        ("hIconSm", wintypes.HANDLE),
    ]


# ── WinRT / COM IID 常量（源自 Windows 10/11 SDK 头文件）─────────────

_IID_IUNKNOWN = "{00000000-0000-0000-C000-000000000046}"
_IID_IINSPECTABLE = "{AF86E2E0-B12D-4C6A-9C5A-D7AA65101E90}"
_IID_IGRAPHICS_EFFECT = "{CB51C0CE-8FE6-4636-B202-861FAA07D8F3}"
_IID_IGRAPHICS_EFFECT_SOURCE = "{2D8F9DDC-4339-4EB9-9216-F9DEB75658A2}"
_IID_IGRAPHICS_EFFECT_D2D1_INTEROP = "{2FC57384-A068-44D7-A331-30982FCF7177}"
_CLSID_D2D1_GAUSSIAN_BLUR = "{1FEB6D69-2FE6-4AC9-8C58-1D7F93E7A6A5}"

_IID_IPROPERTY_VALUE_STATICS = "{629BDBC8-D932-4FF4-96B9-8D96C5C1E858}"
_IID_ICOMPOSITOR = "{B403CA50-7F8C-4E83-985F-CC45060036D8}"
_IID_ICOMPOSITOR3 = "{C9DD8EF0-6EB1-4E3C-A658-675D9C64D4AB}"
_IID_ICOMPOSITOR5 = "{48EA31AD-7FCD-4076-A79C-90CC4B852C9B}"
_IID_ICOMPOSITOR6 = "{7A38B2BD-CEC8-4EEB-830F-D8D07AEDEBC3}"
_IID_ICOMPOSITOR_DESKTOP_INTEROP = "{29E691FA-4567-4DCA-B319-D0F207EB6807}"
_IID_ICOMPOSITION_TARGET = "{A1BEA8BA-D726-4663-8129-6B5E7927FFA6}"
_IID_IVISUAL = "{117E202D-A859-4C89-873B-C2AA566788E3}"
_IID_ISPRITE_VISUAL = "{08E05581-1AD1-4F97-9757-402D76E4233B}"
_IID_ICOMPOSITION_BRUSH = "{AB0D7608-30C0-40E9-B568-B60A6BD1FB46}"
_IID_ICOMPOSITION_GEOMETRY = "{E985217C-6A17-4207-ABD8-5FD3DD612A9D}"
_IID_ICOMPOSITION_CLIP = "{1CCD2A52-CFC7-4ACE-9983-146BB8EB6A3C}"
_IID_IROUNDED_RECT_GEOMETRY = "{8770C822-1D50-4B8B-B013-7C9A0E46935F}"
_IID_IEFFECT_SOURCE_PARAM_FACTORY = "{B3D9F276-ABA3-4724-ACF3-D0397464DB1C}"


def _succeeded(hr: int) -> bool:
    return int(hr) >= 0


def _make_hstring(text: str) -> ctypes.c_void_p:
    hs = ctypes.c_void_p()
    _combase.WindowsCreateString(text, len(text), ctypes.byref(hs))
    return hs


def _delete_hstring(hs: ctypes.c_void_p) -> None:
    if hs and hs.value and _combase is not None:
        _combase.WindowsDeleteString(hs)


def _qi(ptr: ctypes.c_void_p, iid: str) -> Optional[ctypes.c_void_p]:
    if not ptr or not ptr.value:
        return None
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
    fn = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    )(vtbl.contents[0])
    out = ctypes.c_void_p()
    g = _GUID(iid)
    hr = fn(ptr, ctypes.byref(g), ctypes.byref(out))
    return out if (_succeeded(hr) and out.value) else None


def _vcall(ptr: ctypes.c_void_p, idx: int, *argtypes):
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
    return ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *argtypes)(
        vtbl.contents[idx]
    )


def _addref(ptr: ctypes.c_void_p) -> None:
    if not ptr or not ptr.value:
        return
    vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
    ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl.contents[1])(ptr)


def _release(ptr: Optional[ctypes.c_void_p]) -> None:
    if not ptr or not ptr.value:
        return
    try:
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
        ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)(vtbl.contents[2])(ptr)
    except (OSError, ValueError):
        pass


# ── 纯 Python COM：D2D1 GaussianBlur 效果描述符 ──────────────────────

_QI_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)
)
_ADDREF_T = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_RELEASE_T = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
_GETIIDS_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_ulong), ctypes.POINTER(ctypes.c_void_p)
)
_GETNAME_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
)
_GETTL_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_int)
)
_PUTNAME_T = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, ctypes.c_void_p)
_GETEID_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(_GUID)
)
_GETNPM_T = ctypes.WINFUNCTYPE(
    ctypes.c_long,
    ctypes.c_void_p,
    ctypes.c_wchar_p,
    ctypes.POINTER(ctypes.c_uint),
    ctypes.POINTER(ctypes.c_int),
)
_GETCNT_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.POINTER(ctypes.c_uint)
)
_GETPROP_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)
)
_GETSRC_T = ctypes.WINFUNCTYPE(
    ctypes.c_long, ctypes.c_void_p, ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p)
)


class _GaussianBlurEffectCOM:
    """实现 ``IGraphicsEffect`` + ``IGraphicsEffectD2D1Interop`` 的最小 COM 对象。"""

    def __init__(
        self,
        pv_factory: ctypes.c_void_p,
        source_param: ctypes.c_void_p,
        blur_amount: float = DEFAULT_BLUR_AMOUNT,
    ) -> None:
        self._ref = 1
        self._source = source_param
        _addref(self._source)

        # D2D1_GAUSSIANBLUR_PROP:
        # 0 = StandardDeviation (float)
        # 1 = Optimization (uint32: 0=Speed/Balanced)
        # 2 = BorderMode (uint32: 1=Hard, 防止边缘黑边渗入)
        p0 = ctypes.c_void_p()
        p1 = ctypes.c_void_p()
        p2 = ctypes.c_void_p()
        _vcall(pv_factory, 14, ctypes.c_float, ctypes.POINTER(ctypes.c_void_p))(
            pv_factory, float(blur_amount), ctypes.byref(p0)
        )
        _vcall(pv_factory, 11, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))(
            pv_factory, 0, ctypes.byref(p1)
        )
        _vcall(pv_factory, 11, ctypes.c_uint32, ctypes.POINTER(ctypes.c_void_p))(
            pv_factory, 1, ctypes.byref(p2)
        )
        self._props = [p0, p1, p2]

        iid_ge_set = {
            bytes(_GUID(_IID_IUNKNOWN)),
            bytes(_GUID(_IID_IINSPECTABLE)),
            bytes(_GUID(_IID_IGRAPHICS_EFFECT)),
            bytes(_GUID(_IID_IGRAPHICS_EFFECT_SOURCE)),
        }
        iid_d2d = bytes(_GUID(_IID_IGRAPHICS_EFFECT_D2D1_INTEROP))
        clsid_blur = _GUID(_CLSID_D2D1_GAUSSIAN_BLUR)

        self._ge_vtbl = (ctypes.c_void_p * 8)()
        self._d2d_vtbl = (ctypes.c_void_p * 9)()
        self._obj = (ctypes.c_void_p * 2)()
        self._obj[0] = ctypes.addressof(self._ge_vtbl)
        self._obj[1] = ctypes.addressof(self._d2d_vtbl)
        self._cbs: list[object] = []

        def _reg(proto, fn):
            cb = proto(fn)
            self._cbs.append(cb)
            return ctypes.cast(cb, ctypes.c_void_p).value

        def _qi_impl(_this, riid, ppv):
            raw = bytes(riid.contents)
            if raw in iid_ge_set:
                self._ref += 1
                ppv[0] = ctypes.addressof(self._obj)
                return 0
            if raw == iid_d2d:
                self._ref += 1
                ppv[0] = ctypes.addressof(self._obj) + ctypes.sizeof(ctypes.c_void_p)
                return 0
            ppv[0] = 0
            return -2147467262  # E_NOINTERFACE

        def _addref_impl(_this):
            self._ref += 1
            return self._ref

        def _release_impl(_this):
            self._ref -= 1
            return self._ref

        def _getiids(_this, cnt, iids):
            cnt[0] = 0
            iids[0] = 0
            return 0

        def _getname(_this, out):
            out[0] = _make_hstring("SopeekAcrylicBlur").value
            return 0

        def _gettl(_this, out):
            out[0] = 0
            return 0

        def _putname(_this, _val):
            return 0

        def _geteid(_this, out_guid):
            ctypes.memmove(out_guid, ctypes.byref(clsid_blur), ctypes.sizeof(_GUID))
            return 0

        def _getnpm(_this, name, idx, mapping):
            if name == "BlurAmount":
                idx[0] = 0
                mapping[0] = 1  # GRAPHICS_EFFECT_PROPERTY_MAPPING_DIRECT
                return 0
            return -2147024809  # E_INVALIDARG

        def _getpcnt(_this, cnt):
            cnt[0] = 3
            return 0

        def _getprop(_this, idx, out):
            if idx < 3 and self._props[idx].value:
                _addref(self._props[idx])
                out[0] = self._props[idx].value
                return 0
            return -2147024809

        def _getsrc(_this, idx, out):
            if idx == 0 and self._source.value:
                _addref(self._source)
                out[0] = self._source.value
                return 0
            return -2147024809

        def _getscnt(_this, cnt):
            cnt[0] = 1
            return 0

        for i, (t, f) in enumerate(
            [
                (_QI_T, _qi_impl),
                (_ADDREF_T, _addref_impl),
                (_RELEASE_T, _release_impl),
                (_GETIIDS_T, _getiids),
                (_GETNAME_T, _getname),
                (_GETTL_T, _gettl),
                (_GETNAME_T, _getname),
                (_PUTNAME_T, _putname),
            ]
        ):
            self._ge_vtbl[i] = _reg(t, f)
        for i, (t, f) in enumerate(
            [
                (_QI_T, _qi_impl),
                (_ADDREF_T, _addref_impl),
                (_RELEASE_T, _release_impl),
                (_GETEID_T, _geteid),
                (_GETNPM_T, _getnpm),
                (_GETCNT_T, _getpcnt),
                (_GETPROP_T, _getprop),
                (_GETSRC_T, _getsrc),
                (_GETCNT_T, _getscnt),
            ]
        ):
            self._d2d_vtbl[i] = _reg(t, f)

    @property
    def ptr(self) -> ctypes.c_void_p:
        return ctypes.c_void_p(ctypes.addressof(self._obj))

    def release_resources(self) -> None:
        for p in self._props:
            _release(p)
        self._props.clear()
        _release(self._source)
        self._source = ctypes.c_void_p()


# ── 模块级线程共享 WinRT Compositor 运行时 ────────────────────────────

_runtime_initialized = False
_runtime_available = False
_dq_controller: Optional[ctypes.c_void_p] = None
_compositor: Optional[ctypes.c_void_p] = None
_comp1: Optional[ctypes.c_void_p] = None
_comp3: Optional[ctypes.c_void_p] = None
_comp5: Optional[ctypes.c_void_p] = None
_comp6: Optional[ctypes.c_void_p] = None
_comp_interop: Optional[ctypes.c_void_p] = None
_pv_factory: Optional[ctypes.c_void_p] = None
_sp_factory: Optional[ctypes.c_void_p] = None
_wndclass_registered = False
_wndproc_ref: Optional[object] = None
_set_window_pos_fn: Optional[object] = None


def _ensure_composition_runtime() -> bool:
    """惰性初始化当前 UI 线程的 ``Windows.UI.Composition`` 运行时（幂等）。"""
    global _runtime_initialized, _runtime_available
    global _dq_controller, _compositor, _comp1, _comp3, _comp5, _comp6
    global _comp_interop, _pv_factory, _sp_factory
    global _wndclass_registered, _wndproc_ref

    if _runtime_initialized:
        return _runtime_available
    _runtime_initialized = True

    if not IS_WINDOWS or _combase is None or _coremsg is None or _user32 is None:
        return False

    # Windows 10 (Build < 22000) 上，非 UWP Win32 桌面窗口调用
    # ACCENT_ENABLE_HOSTBACKDROP + CreateHostBackdropBrush() 虽返回 S_OK，
    # 但 DWM 会将其渲染为完全无模糊透明层；仅在 Windows 11 (Build >= 22000)
    # 启用 HostBackdrop 矢量引擎，Windows 10 交由调用方回退原生 WCA 亚克力。
    build = windows_build_number()
    if build < 22000:
        debug(
            f"[acrylic_backdrop] 检测到 Windows Build {build} (<22000)，"
            "跳过 HostBackdrop 矢量引擎以启用 Win10 原生 WCA 亚克力回退"
        )
        return False

    try:
        _combase.RoInitialize.argtypes = [ctypes.c_int]
        _combase.RoInitialize.restype = ctypes.c_long
        _combase.RoInitialize(0)  # RO_INIT_SINGLETHREADED (已初始化返回 S_FALSE / RPC_E_CHANGED_MODE 均继续)

        _combase.WindowsCreateString.argtypes = [
            ctypes.c_wchar_p,
            ctypes.c_uint32,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        _combase.WindowsCreateString.restype = ctypes.c_long
        _combase.WindowsDeleteString.argtypes = [ctypes.c_void_p]
        _combase.WindowsDeleteString.restype = ctypes.c_long
        _combase.RoActivateInstance.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        _combase.RoActivateInstance.restype = ctypes.c_long
        _combase.RoGetActivationFactory.argtypes = [
            ctypes.c_void_p,
            ctypes.POINTER(_GUID),
            ctypes.POINTER(ctypes.c_void_p),
        ]
        _combase.RoGetActivationFactory.restype = ctypes.c_long

        # 为当前线程绑定 DispatcherQueue（若线程已存在则会返回失败但仍可激活 Compositor）
        _coremsg.CreateDispatcherQueueController.argtypes = [
            _DispatcherQueueOptions,
            ctypes.POINTER(ctypes.c_void_p),
        ]
        _coremsg.CreateDispatcherQueueController.restype = ctypes.c_long
        dq_opt = _DispatcherQueueOptions(ctypes.sizeof(_DispatcherQueueOptions), 2, 0)
        dq = ctypes.c_void_p()
        if _succeeded(_coremsg.CreateDispatcherQueueController(dq_opt, ctypes.byref(dq))):
            _dq_controller = dq

        # 激活 Compositor
        hs = _make_hstring("Windows.UI.Composition.Compositor")
        comp = ctypes.c_void_p()
        hr = _combase.RoActivateInstance(hs, ctypes.byref(comp))
        _delete_hstring(hs)
        if not _succeeded(hr) or not comp.value:
            return False

        _compositor = comp
        _comp_interop = _qi(comp, _IID_ICOMPOSITOR_DESKTOP_INTEROP)
        _comp1 = _qi(comp, _IID_ICOMPOSITOR)
        _comp3 = _qi(comp, _IID_ICOMPOSITOR3)
        _comp5 = _qi(comp, _IID_ICOMPOSITOR5)
        _comp6 = _qi(comp, _IID_ICOMPOSITOR6)
        if not all((_comp_interop, _comp1, _comp3, _comp5, _comp6)):
            return False

        hs_pv = _make_hstring("Windows.Foundation.PropertyValue")
        pv = ctypes.c_void_p()
        hr_pv = _combase.RoGetActivationFactory(
            hs_pv, ctypes.byref(_GUID(_IID_IPROPERTY_VALUE_STATICS)), ctypes.byref(pv)
        )
        _delete_hstring(hs_pv)
        if not _succeeded(hr_pv) or not pv.value:
            return False
        _pv_factory = pv

        hs_sp = _make_hstring("Windows.UI.Composition.CompositionEffectSourceParameter")
        sp = ctypes.c_void_p()
        hr_sp = _combase.RoGetActivationFactory(
            hs_sp,
            ctypes.byref(_GUID(_IID_IEFFECT_SOURCE_PARAM_FACTORY)),
            ctypes.byref(sp),
        )
        _delete_hstring(hs_sp)
        if not _succeeded(hr_sp) or not sp.value:
            return False
        _sp_factory = sp

        # 注册伴生窗口类
        if not _wndclass_registered:
            _user32.DefWindowProcW.argtypes = [
                wintypes.HWND,
                ctypes.c_uint,
                wintypes.WPARAM,
                wintypes.LPARAM,
            ]
            _user32.DefWindowProcW.restype = ctypes.c_ssize_t
            _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
            _user32.RegisterClassExW.restype = wintypes.ATOM
            hinst = None
            if _kernel32 is not None:
                _kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
                _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
                hinst = _kernel32.GetModuleHandleW(None)
            _wndproc_ref = _WNDPROC_T(
                lambda h, m, w, l: _user32.DefWindowProcW(h, m, w, l)
            )
            wc = _WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
            wc.lpfnWndProc = _wndproc_ref
            wc.hInstance = hinst
            wc.lpszClassName = _BACKDROP_WND_CLASS
            _user32.RegisterClassExW(ctypes.byref(wc))
            _wndclass_registered = True

        # 预绑定 SetWindowPos 原型，消除高频拖动热路径上的重复 ctypes 签名赋值开销。
        global _set_window_pos_fn
        swp = _user32.SetWindowPos
        swp.argtypes = [
            wintypes.HWND,
            wintypes.HWND,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        swp.restype = ctypes.c_int
        _set_window_pos_fn = swp

        _runtime_available = True
        return True
    except Exception as exc:  # noqa: BLE001 - 任意平台异常优雅降级
        warning(f"[acrylic_backdrop] 初始化 Windows.UI.Composition 失败：{exc}")
        return False


class RoundedAcrylicBackdrop:
    """贴附在宿主窗口正下方的 GPU 矢量圆角原生亚克力背景层。"""

    def __init__(self, blur_amount: float = DEFAULT_BLUR_AMOUNT) -> None:
        self._blur_amount = float(blur_amount)
        self._hwnd: int = 0
        self._active: bool = False
        self._visible: bool = False

        # COM 对象句柄（destroy 时释放）
        self._target: Optional[ctypes.c_void_p] = None
        self._comp_target: Optional[ctypes.c_void_p] = None
        self._sprite: Optional[ctypes.c_void_p] = None
        self._visual: Optional[ctypes.c_void_p] = None
        self._sprite_if: Optional[ctypes.c_void_p] = None
        self._geom: Optional[ctypes.c_void_p] = None
        self._rr: Optional[ctypes.c_void_p] = None
        self._clip: Optional[ctypes.c_void_p] = None
        self._clip_base: Optional[ctypes.c_void_p] = None
        self._eff_factory: Optional[ctypes.c_void_p] = None
        self._eff_brush: Optional[ctypes.c_void_p] = None
        self._host_brush: Optional[ctypes.c_void_p] = None
        self._blur_com: Optional[_GaussianBlurEffectCOM] = None

        # 变更去重缓存，静止帧零 Win32/COM 调用
        self._last_pos_key: Optional[tuple[int, int, int, int, int, bool]] = None
        self._last_xy: Optional[tuple[int, int, int]] = None
        self._last_geom_key: Optional[tuple[int, int, int, int, int, int, int]] = None
        self._last_opacity: Optional[int] = None

    @property
    def is_active(self) -> bool:
        """当前矢量圆角亚克力底层是否已成功建立并运行。"""
        return self._active and self._hwnd != 0

    @property
    def hwnd(self) -> int:
        """底层伴生窗口句柄（未创建时为 0）。"""
        return self._hwnd

    def attach(self, host_hwnd: int) -> bool:
        """创建并绑定底层亚克力伴生窗口（幂等；失败返回 False）。"""
        if self._active and self._hwnd:
            return True
        if not IS_WINDOWS or not host_hwnd or not _ensure_composition_runtime():
            return False

        try:
            # WS_EX_NOREDIRECTIONBITMAP | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW
            ex_style = 0x00200000 | 0x00000020 | 0x08000000 | 0x00000080
            ws_popup = 0x80000000
            _user32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            _user32.CreateWindowExW.restype = wintypes.HWND
            hinst = None
            if _kernel32 is not None:
                _kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
                _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
                hinst = _kernel32.GetModuleHandleW(None)
            hwnd = _user32.CreateWindowExW(
                ex_style,
                _BACKDROP_WND_CLASS,
                "",
                ws_popup,
                0,
                0,
                1,
                1,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                warning(
                    f"[acrylic_backdrop] CreateWindowExW 失败: last_error={ctypes.get_last_error()}"
                )
                return False
            self._hwnd = int(hwnd)

            # 启用 DWM HostBackdrop 通道（让 HostBackdropBrush 读取窗口背后内容）
            _user32.SetWindowCompositionAttribute.argtypes = [
                wintypes.HWND,
                ctypes.POINTER(_WINDOWCOMPOSITIONATTRIBDATA),
            ]
            _user32.SetWindowCompositionAttribute.restype = wintypes.BOOL
            pol = _ACCENT_POLICY(ACCENT_ENABLE_HOSTBACKDROP, 0, 0, 0)
            wcad = _WINDOWCOMPOSITIONATTRIBDATA(
                WCA_ACCENT_POLICY, ctypes.addressof(pol), ctypes.sizeof(pol)
            )
            if not _user32.SetWindowCompositionAttribute(
                self._hwnd, ctypes.byref(wcad)
            ):
                self.destroy()
                return False

            # 构建 HostBackdropBrush → D2D1 GaussianBlur → SpriteVisual → RoundedRect GeometricClip
            assert _comp_interop is not None and _comp1 is not None
            assert _comp3 is not None and _comp5 is not None and _comp6 is not None
            assert _pv_factory is not None and _sp_factory is not None

            hs_name = _make_hstring("backdrop")
            src_param = ctypes.c_void_p()
            hr_sp = _vcall(
                _sp_factory, 6, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_sp_factory, hs_name, ctypes.byref(src_param))
            if not _succeeded(hr_sp) or not src_param.value:
                _delete_hstring(hs_name)
                self.destroy()
                return False
            src_param_ge = _qi(src_param, _IID_IGRAPHICS_EFFECT_SOURCE)
            _release(src_param)
            if src_param_ge is None:
                _delete_hstring(hs_name)
                self.destroy()
                return False

            self._blur_com = _GaussianBlurEffectCOM(
                _pv_factory, src_param_ge, blur_amount=self._blur_amount
            )
            _release(src_param_ge)

            eff_factory = ctypes.c_void_p()
            hr_ef = _vcall(
                _comp1, 11, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_comp1, self._blur_com.ptr, ctypes.byref(eff_factory))
            if not _succeeded(hr_ef) or not eff_factory.value:
                _delete_hstring(hs_name)
                self.destroy()
                return False
            self._eff_factory = eff_factory

            eff_brush = ctypes.c_void_p()
            hr_eb = _vcall(eff_factory, 6, ctypes.POINTER(ctypes.c_void_p))(
                eff_factory, ctypes.byref(eff_brush)
            )
            if not _succeeded(hr_eb) or not eff_brush.value:
                _delete_hstring(hs_name)
                self.destroy()
                return False
            self._eff_brush = eff_brush

            host_brush = ctypes.c_void_p()
            hr_hb = _vcall(_comp3, 6, ctypes.POINTER(ctypes.c_void_p))(
                _comp3, ctypes.byref(host_brush)
            )
            if not _succeeded(hr_hb) or not host_brush.value:
                _delete_hstring(hs_name)
                self.destroy()
                return False
            self._host_brush = host_brush
            host_brush_base = _qi(host_brush, _IID_ICOMPOSITION_BRUSH)
            if host_brush_base is None:
                _delete_hstring(hs_name)
                self.destroy()
                return False

            hr_set = _vcall(eff_brush, 7, ctypes.c_void_p, ctypes.c_void_p)(
                eff_brush, hs_name, host_brush_base
            )
            _release(host_brush_base)
            _delete_hstring(hs_name)
            if not _succeeded(hr_set):
                self.destroy()
                return False

            eff_brush_base = _qi(eff_brush, _IID_ICOMPOSITION_BRUSH)
            if eff_brush_base is None:
                self.destroy()
                return False

            target = ctypes.c_void_p()
            hr_t = _vcall(
                _comp_interop,
                3,
                wintypes.HWND,
                wintypes.BOOL,
                ctypes.POINTER(ctypes.c_void_p),
            )(_comp_interop, self._hwnd, False, ctypes.byref(target))
            if not _succeeded(hr_t) or not target.value:
                _release(eff_brush_base)
                self.destroy()
                return False
            self._target = target
            self._comp_target = _qi(target, _IID_ICOMPOSITION_TARGET)

            sprite = ctypes.c_void_p()
            hr_s = _vcall(_comp1, 22, ctypes.POINTER(ctypes.c_void_p))(
                _comp1, ctypes.byref(sprite)
            )
            if not _succeeded(hr_s) or not sprite.value or self._comp_target is None:
                _release(eff_brush_base)
                self.destroy()
                return False
            self._sprite = sprite
            self._visual = _qi(sprite, _IID_IVISUAL)
            self._sprite_if = _qi(sprite, _IID_ISPRITE_VISUAL)
            if self._visual is None or self._sprite_if is None:
                _release(eff_brush_base)
                self.destroy()
                return False

            _vcall(self._sprite_if, 7, ctypes.c_void_p)(
                self._sprite_if, eff_brush_base
            )
            _release(eff_brush_base)

            geom = ctypes.c_void_p()
            hr_g = _vcall(_comp5, 20, ctypes.POINTER(ctypes.c_void_p))(
                _comp5, ctypes.byref(geom)
            )
            if not _succeeded(hr_g) or not geom.value:
                self.destroy()
                return False
            self._geom = geom
            self._rr = _qi(geom, _IID_IROUNDED_RECT_GEOMETRY)
            geom_base = _qi(geom, _IID_ICOMPOSITION_GEOMETRY)
            if self._rr is None or geom_base is None:
                _release(geom_base)
                self.destroy()
                return False

            clip = ctypes.c_void_p()
            hr_c = _vcall(
                _comp6, 7, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)
            )(_comp6, geom_base, ctypes.byref(clip))
            _release(geom_base)
            if not _succeeded(hr_c) or not clip.value:
                self.destroy()
                return False
            self._clip = clip
            self._clip_base = _qi(clip, _IID_ICOMPOSITION_CLIP)
            if self._clip_base is None:
                self.destroy()
                return False

            _vcall(self._visual, 15, ctypes.c_void_p)(self._visual, self._clip_base)
            _vcall(self._comp_target, 7, ctypes.c_void_p)(
                self._comp_target, self._visual
            )

            self._active = True
            return True
        except Exception as exc:  # noqa: BLE001 - 任意异常安全降级
            warning(f"[acrylic_backdrop] attach 失败：{exc}")
            self.destroy()
            return False

    def sync_pos(self, host_hwnd: int, screen_x: int, screen_y: int) -> None:
        """高频拖动专用零分配快路径：仅同步伴生窗口物理位置。

        跳过全部 COM 几何 / 透明度 / DPR 计算，并使用 ``SWP_NOSIZE |
        SWP_NOACTIVATE | SWP_NOOWNERZORDER | SWP_NOSENDCHANGING | SWP_NOREDRAW``
        （在已可见且宿主未变时附加 ``SWP_NOZORDER``），把双窗移动压到单次
        同步 Win32 ``SetWindowPos`` 调用内。
        """
        if not self._active or not self._hwnd or not host_hwnd or not self._visible:
            return
        swp = _set_window_pos_fn
        if swp is None:
            return
        hh = int(host_hwnd)
        sx = int(screen_x)
        sy = int(screen_y)
        xy_key = (hh, sx, sy)
        if xy_key == self._last_xy:
            return
        # SWP_NOSIZE(0x1) | SWP_NOACTIVATE(0x10) | SWP_NOREDRAW(0x8)
        # | SWP_NOOWNERZORDER(0x200) | SWP_NOSENDCHANGING(0x400)
        flags = 0x0001 | 0x0008 | 0x0010 | 0x0200 | 0x0400
        if self._last_xy is not None and self._last_xy[0] == hh:
            # 同一宿主连续移动期间无需重排 Z 序，避免打断 DWM 合成快路径。
            flags |= 0x0004  # SWP_NOZORDER
        swp(self._hwnd, hh, sx, sy, 0, 0, flags)
        self._last_xy = xy_key
        if self._last_pos_key is not None:
            self._last_pos_key = (
                hh,
                sx,
                sy,
                self._last_pos_key[3],
                self._last_pos_key[4],
                self._last_pos_key[5],
            )

    def sync(
        self,
        host_hwnd: int,
        screen_x: int,
        screen_y: int,
        win_w: int,
        win_h: int,
        clip_x: float,
        clip_y: float,
        clip_w: float,
        clip_h: float,
        radius: float,
        *,
        opacity: float = 1.0,
        visible: bool = True,
    ) -> None:
        """把伴生亚克力窗口的几何、Z 序、矢量圆角裁剪与透明度同步到宿主窗口（物理像素）。"""
        if not self._active or not self._hwnd or not host_hwnd:
            return
        if self._visual is None or self._rr is None:
            return

        win_w = max(1, int(win_w))
        win_h = max(1, int(win_h))
        cw = max(1.0, float(clip_w))
        ch = max(1.0, float(clip_h))
        cr = max(0.0, min(float(radius), min(cw, ch) / 2.0))
        op = max(0.0, min(1.0, float(opacity)))

        # 1) 同步 GPU 矢量圆角裁剪几何（0.5px 量化去重）
        geom_key = (
            win_w,
            win_h,
            int(round(clip_x * 2)),
            int(round(clip_y * 2)),
            int(round(cw * 2)),
            int(round(ch * 2)),
            int(round(cr * 2)),
        )
        if geom_key != self._last_geom_key:
            _vcall(self._visual, 36, _Vec2)(self._visual, _Vec2(float(win_w), float(win_h)))
            _vcall(self._rr, 9, _Vec2)(self._rr, _Vec2(float(clip_x), float(clip_y)))
            _vcall(self._rr, 11, _Vec2)(self._rr, _Vec2(cw, ch))
            _vcall(self._rr, 7, _Vec2)(self._rr, _Vec2(cr, cr))
            self._last_geom_key = geom_key

        # 2) 同步 GPU 透明度
        op_key = int(round(op * 255))
        if op_key != self._last_opacity:
            _vcall(self._visual, 23, ctypes.c_float)(self._visual, op)
            self._last_opacity = op_key

        # 3) 同步窗口位置、尺寸、可见性与 Z 序（紧贴 host_hwnd 正下方）
        show_now = bool(visible) and op > 0.01
        hh = int(host_hwnd)
        sx = int(screen_x)
        sy = int(screen_y)
        pos_key = (hh, sx, sy, win_w, win_h, show_now)
        if pos_key != self._last_pos_key:
            swp = _set_window_pos_fn or _user32.SetWindowPos
            # SWP_NOACTIVATE(0x10) | SWP_NOOWNERZORDER(0x200) | SWP_NOSENDCHANGING(0x400)
            flags = 0x0010 | 0x0200 | 0x0400
            if show_now != self._visible:
                flags |= 0x0040 if show_now else 0x0080  # SWP_SHOWWINDOW / SWP_HIDEWINDOW
            elif show_now:
                flags |= 0x0008  # SWP_NOREDRAW
            swp(self._hwnd, hh, sx, sy, win_w, win_h, flags)
            self._visible = show_now
            self._last_pos_key = pos_key
            self._last_xy = (hh, sx, sy) if show_now else None

    def hide(self) -> None:
        """隐藏底层伴生窗口。"""
        if not self._hwnd or not _user32:
            return
        if self._visible:
            _user32.ShowWindow(self._hwnd, 0)  # SW_HIDE
            self._visible = False
            self._last_pos_key = None
            self._last_xy = None

    def destroy(self) -> None:
        """销毁伴生窗口并释放全部 COM 资源（幂等）。"""
        self._active = False
        self._visible = False
        self._last_pos_key = None
        self._last_xy = None
        self._last_geom_key = None
        self._last_opacity = None

        for attr in (
            "_clip_base",
            "_clip",
            "_rr",
            "_geom",
            "_sprite_if",
            "_visual",
            "_sprite",
            "_comp_target",
            "_target",
            "_host_brush",
            "_eff_brush",
            "_eff_factory",
        ):
            _release(getattr(self, attr, None))
            setattr(self, attr, None)

        if self._blur_com is not None:
            self._blur_com.release_resources()
            self._blur_com = None

        if self._hwnd and _user32 is not None:
            try:
                _user32.DestroyWindow(self._hwnd)
            except OSError:
                pass
            self._hwnd = 0


# ── Windows 10 WCA 伴生圆角亚克力底层（绕开 WS_EX_LAYERED 互斥）────────

_wca_wndclass_registered = False
_wca_wndproc_ref: Optional[object] = None


def _ensure_wca_backdrop_class() -> bool:
    """惰性注册 Win10 WCA 伴生窗口类（幂等）。"""
    global _wca_wndclass_registered, _wca_wndproc_ref, _set_window_pos_fn

    if not IS_WINDOWS or _user32 is None:
        return False
    if _wca_wndclass_registered:
        return True
    try:
        _user32.DefWindowProcW.argtypes = [
            wintypes.HWND,
            ctypes.c_uint,
            wintypes.WPARAM,
            wintypes.LPARAM,
        ]
        _user32.DefWindowProcW.restype = ctypes.c_ssize_t
        _user32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]
        _user32.RegisterClassExW.restype = wintypes.ATOM
        hinst = None
        if _kernel32 is not None:
            _kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
            _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
            hinst = _kernel32.GetModuleHandleW(None)

        def _wndproc(h, m, w, l):
            # 吞掉 WM_ERASEBKGND，避免 GDI 刷出不透明白/黑底色遮挡 WCA 模糊
            if m == _WM_ERASEBKGND:
                return 1
            return _user32.DefWindowProcW(h, m, w, l)

        _wca_wndproc_ref = _WNDPROC_T(_wndproc)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = _wca_wndproc_ref
        wc.hInstance = hinst
        wc.hbrBackground = None
        wc.lpszClassName = _WCA_BACKDROP_WND_CLASS
        _user32.RegisterClassExW(ctypes.byref(wc))
        _wca_wndclass_registered = True

        if _set_window_pos_fn is None:
            swp = _user32.SetWindowPos
            swp.argtypes = [
                wintypes.HWND,
                wintypes.HWND,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            swp.restype = ctypes.c_int
            _set_window_pos_fn = swp
        return True
    except Exception as exc:  # noqa: BLE001
        warning(f"[acrylic_backdrop] 注册 Win10 WCA 伴生窗口类失败：{exc}")
        return False


class WcaAcrylicBackdrop:
    """Windows 10 专用伴生圆角亚克力底层窗口（无 ``WS_EX_LAYERED``）。

    用于承载 ``FloatingPoolWindow`` 等自带 ``WA_TranslucentBackground``
    （``WS_EX_LAYERED`` / ``UpdateLayeredWindow``）的异形浮窗：
    * 伴生窗口本身仅设 ``WS_POPUP`` + ``WS_EX_TRANSPARENT | WS_EX_NOACTIVATE |
      WS_EX_TOOLWINDOW``（**不带 ``WS_EX_LAYERED`` 与 ``WS_EX_NOREDIRECTIONBITMAP``**）；
    * 通过 ``SetWindowCompositionAttribute(ACCENT_ENABLE_ACRYLICBLURBEHIND)``
      （1803+）或 ``ACCENT_ENABLE_BLURBEHIND``（1507–1709）由 DWM 提供实时硬件模糊；
    * 通过 ``SetWindowRgn`` 对伴生窗口做精确圆角/正圆裁剪（Win10 DWM 严格尊重
      ``SetWindowRgn``，且不裁切前景浮窗的抗锯齿描边与柔和外投影）。

    对外接口与 :class:`RoundedAcrylicBackdrop` 保持一致。
    """

    def __init__(
        self,
        tint_rgba: tuple[int, int, int, int] = (16, 16, 18, 175),
        *,
        dark: Optional[bool] = None,
    ) -> None:
        self._tint_rgba = tuple(int(c) for c in tint_rgba)
        self._dark = dark
        self._hwnd: int = 0
        self._active: bool = False
        self._visible: bool = False
        self._last_pos_key: Optional[tuple[int, int, int, int, int, bool]] = None
        self._last_xy: Optional[tuple[int, int, int]] = None
        self._last_geom_key: Optional[tuple[int, int, int, int, int]] = None

    @property
    def is_active(self) -> bool:
        """当前 Win10 WCA 伴生底层是否已成功建立并运行。"""
        return self._active and self._hwnd != 0

    @property
    def hwnd(self) -> int:
        """伴生窗口句柄（未创建时为 0）。"""
        return self._hwnd

    def set_tint_rgba(
        self,
        tint_rgba: tuple[int, int, int, int],
        *,
        dark: Optional[bool] = None,
    ) -> bool:
        """更新亚克力染色与深浅色属性（已激活时立即下发到伴生窗口）。"""
        self._tint_rgba = tuple(int(c) for c in tint_rgba)
        if dark is not None:
            self._dark = dark
        if not self._active or not self._hwnd:
            return False
        return set_window_acrylic(
            self._hwnd,
            True,
            tint_rgba=self._tint_rgba,
            dark=self._dark,
            fallback_blur=True,
        )

    def attach(self, host_hwnd: int) -> bool:
        """创建并绑定 Win10 WCA 伴生底层窗口（幂等；失败返回 False）。"""
        if self._active and self._hwnd:
            return True
        if not IS_WINDOWS or not host_hwnd or not _ensure_wca_backdrop_class():
            return False
        try:
            # 绝不添加 WS_EX_LAYERED / WS_EX_NOREDIRECTIONBITMAP，确保 Win10 DWM
            # 正常渲染 ACCENT_ENABLE_ACRYLICBLURBEHIND。
            ex_style = 0x00000020 | 0x08000000 | 0x00000080  # TRANSPARENT | NOACTIVATE | TOOLWINDOW
            ws_popup = 0x80000000
            _user32.CreateWindowExW.argtypes = [
                wintypes.DWORD,
                ctypes.c_wchar_p,
                ctypes.c_wchar_p,
                wintypes.DWORD,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                wintypes.HWND,
                wintypes.HMENU,
                wintypes.HINSTANCE,
                wintypes.LPVOID,
            ]
            _user32.CreateWindowExW.restype = wintypes.HWND
            hinst = None
            if _kernel32 is not None:
                _kernel32.GetModuleHandleW.argtypes = [ctypes.c_wchar_p]
                _kernel32.GetModuleHandleW.restype = wintypes.HMODULE
                hinst = _kernel32.GetModuleHandleW(None)
            hwnd = _user32.CreateWindowExW(
                ex_style,
                _WCA_BACKDROP_WND_CLASS,
                "",
                ws_popup,
                0,
                0,
                1,
                1,
                None,
                None,
                hinst,
                None,
            )
            if not hwnd:
                warning(
                    f"[acrylic_backdrop] WCA 伴生窗口 CreateWindowExW 失败: "
                    f"last_error={ctypes.get_last_error()}"
                )
                return False
            self._hwnd = int(hwnd)
            if not set_window_acrylic(
                self._hwnd,
                True,
                tint_rgba=self._tint_rgba,
                dark=self._dark,
                fallback_blur=True,
            ):
                self.destroy()
                return False
            self._active = True
            return True
        except Exception as exc:  # noqa: BLE001
            warning(f"[acrylic_backdrop] WcaAcrylicBackdrop.attach 失败：{exc}")
            self.destroy()
            return False

    def sync_pos(self, host_hwnd: int, screen_x: int, screen_y: int) -> None:
        """高频拖动快路径：仅同步伴生窗口物理位置。"""
        if not self._active or not self._hwnd or not host_hwnd or not self._visible:
            return
        swp = _set_window_pos_fn
        if swp is None:
            return
        hh = int(host_hwnd)
        sx = int(screen_x)
        sy = int(screen_y)
        xy_key = (hh, sx, sy)
        if xy_key == self._last_xy:
            return
        flags = 0x0001 | 0x0008 | 0x0010 | 0x0200 | 0x0400
        if self._last_xy is not None and self._last_xy[0] == hh:
            flags |= 0x0004  # SWP_NOZORDER
        swp(self._hwnd, hh, sx, sy, 0, 0, flags)
        self._last_xy = xy_key
        if self._last_pos_key is not None:
            self._last_pos_key = (
                hh,
                sx,
                sy,
                self._last_pos_key[3],
                self._last_pos_key[4],
                self._last_pos_key[5],
            )

    def sync(
        self,
        host_hwnd: int,
        screen_x: int,
        screen_y: int,
        win_w: int,
        win_h: int,
        clip_x: float,
        clip_y: float,
        clip_w: float,
        clip_h: float,
        radius: float,
        *,
        opacity: float = 1.0,
        visible: bool = True,
    ) -> None:
        """同步伴生窗口的位置、尺寸、Z 序与硬件圆角裁剪区域（物理像素）。"""
        if not self._active or not self._hwnd or not host_hwnd:
            return

        win_w = max(1, int(win_w))
        win_h = max(1, int(win_h))
        rx = int(round(clip_x))
        ry = int(round(clip_y))
        rw = max(1, int(round(clip_w)))
        rh = max(1, int(round(clip_h)))
        rr = max(0, int(round(min(float(radius), min(rw, rh) / 2.0))))
        op = max(0.0, min(1.0, float(opacity)))

        # 1) 同步窗口位置、尺寸、可见性与 Z 序（紧贴 host_hwnd 正下方）
        show_now = bool(visible) and op > 0.01
        hh = int(host_hwnd)
        sx = int(screen_x)
        sy = int(screen_y)
        pos_key = (hh, sx, sy, win_w, win_h, show_now)
        if pos_key != self._last_pos_key:
            swp = _set_window_pos_fn or _user32.SetWindowPos
            flags = 0x0010 | 0x0200 | 0x0400  # NOACTIVATE | NOOWNERZORDER | NOSENDCHANGING
            if show_now != self._visible:
                flags |= 0x0040 if show_now else 0x0080  # SHOWWINDOW / HIDEWINDOW
            elif show_now:
                flags |= 0x0008  # NOREDRAW
            swp(self._hwnd, hh, sx, sy, win_w, win_h, flags)
            self._visible = show_now
            self._last_pos_key = pos_key
            self._last_xy = (hh, sx, sy) if show_now else None

        # 2) 同步 SetWindowRgn 硬件圆角/正圆裁剪（不裁切前景浮窗）
        geom_key = (rx, ry, rw, rh, rr)
        if show_now and geom_key != self._last_geom_key:
            set_window_rounded_region(self._hwnd, rx, ry, rw, rh, rr)
            self._last_geom_key = geom_key

    def hide(self) -> None:
        """隐藏伴生窗口。"""
        if not self._hwnd or _user32 is None:
            return
        if self._visible:
            _user32.ShowWindow(self._hwnd, 0)  # SW_HIDE
            self._visible = False
            self._last_pos_key = None
            self._last_xy = None

    def destroy(self) -> None:
        """销毁伴生窗口并清理 WCA 与区域（幂等）。"""
        self._active = False
        self._visible = False
        self._last_pos_key = None
        self._last_xy = None
        self._last_geom_key = None
        if self._hwnd and _user32 is not None:
            try:
                set_window_acrylic(self._hwnd, False)
                clear_window_region(self._hwnd)
                _user32.DestroyWindow(self._hwnd)
            except OSError:
                pass
            self._hwnd = 0
