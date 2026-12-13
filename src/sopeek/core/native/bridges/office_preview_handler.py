"""Windows Shell 预览处理器（``IPreviewHandler``）的 ctypes 宿主桥。

Office（Word / Excel / PowerPoint）与 WPS 都通过 Shell 注册「预览处理器」，
让其他应用在自己的窗口里渲染文档：注册表位置是
``HKCR\\.<ext>\\ShellEx\\{8895B1C6-B41F-4C1C-A562-0D564250836F}``，值是该处理器
的 CLSID；``HKCR\\CLSID\\{CLSID}\\LocalServer32`` 指向 ``WINWORD.EXE`` /
``EXCEL.EXE`` / ``POWERPNT.EXE``（WPS 则是各自的可执行文件）。

**必须是外进程（LocalServer）**：Office 的预览处理器只注册了
``LocalServer32``，没有 ``InProcServer32``、也没有 ``AppID\\DllSurrogate``，
因此 :func:`PreviewHandlerSession.open` 固定使用 ``CLSCTX_LOCAL_SERVER``；
用默认的 ``CLSCTX_SERVER`` 或强制 InProc 会得到 ``E_FAIL``。

职责边界（本模块不 import Qt）：

1. 注册表探测 —— 按扩展名解析 CLSID、可执行文件、显示名，产出
   :class:`HandlerRegistration`；纯读取，不启动 Office。
2. COM 生命周期 —— ``OleInitialize`` → ``CoCreateInstance`` →
   ``IInitializeWithItem`` / ``IInitializeWithFile`` → ``SetWindow`` →
   ``SetRect`` → ``DoPreview``；关闭时逆序 ``Unload`` + 释放全部指针。
3. 错误转译 —— 所有失败抛 :class:`PreviewHandlerError`，携带阶段名与
   HRESULT；绝不吞异常，也绝不弹窗。

线程约定
--------
处理器是 STA 外进程对象，必须在**创建宿主窗口的 GUI 线程**上激活与使用；
本模块不做任何跨线程调度。调用方（``OfficeNativeView``）负责保证同一时刻
只有一个活动会话，并在 ``close()`` 之后才能销毁宿主窗口。
"""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import uuid
from typing import Dict, Optional, Tuple

__all__ = [
    "HandlerRegistration",
    "PreviewHandlerError",
    "PreviewHandlerSession",
    "is_handler_available",
    "is_supported_platform",
    "resolve_handler",
]

_LOG = logging.getLogger(__name__)

#: 预览处理器在 ShellEx 下的固定接口 GUID（也是 ``IID_IPreviewHandler``）。
SHELLEX_PREVIEW_HANDLER_GUID: str = "{8895B1C6-B41F-4C1C-A562-0D564250836F}"
IID_IPREVIEWHANDLER: str = SHELLEX_PREVIEW_HANDLER_GUID
#: ``IInitializeWithItem``：Explorer 初始化预览处理器的首选接口。
IID_IINITIALIZEWITHITEM: str = "{7F73BE3F-FB79-493C-A6C7-7EE14E245841}"
#: ``IInitializeWithFile``：部分（第三方 / 旧版）处理器只支持按路径初始化。
IID_IINITIALIZEWITHFILE: str = "{B7D14566-0509-4CCE-A71F-0A554233BD9B}"
#: ``IPreviewHandlerVisuals``：可选的主题配色接口（背景/前景/字体）。
IID_IPREVIEWHANDLERVISUALS: str = "{196BF9A5-B346-4EFE-AA1E-5DCDB76768B1}"
IID_ISHELLITEM: str = "{43826D1E-E718-42EE-BC55-A1E261C37BFE}"

CLSCTX_LOCAL_SERVER: int = 0x4
STGM_READ: int = 0x00000000
WM_KEYDOWN: int = 0x0100
#: ``WM_SIZE`` / ``SIZE_RESTORED``：Word 预览在 ``DoPreview`` 后必须收到一次尺寸
#: 通知才会真正绘制（其文档窗口已按 ``SetRect`` 铺满，但首帧是空白）。
WM_SIZE: int = 0x0005
SIZE_RESTORED: int = 0

S_OK: int = 0
S_FALSE: int = 1
RPC_E_CHANGED_MODE: int = -2147417850  # 0x80010106
REGDB_E_CLASSNOTREG: int = -2147221164  # 0x80040154
CO_E_SERVER_EXEC_FAILURE: int = -2146959355  # 0x80080005

#: 扩展名 → 已知 CLSID 兜底表。仅在 ShellEx 未登记该扩展名时使用，且仍要求
#: 对应 CLSID 已在注册表中注册（避免把不存在的东西当成能力）。
_KNOWN_CLSIDS: Dict[str, str] = {
    ".doc": "{84F66100-FF7C-4fb4-B0C0-02CD7FB668FE}",
    ".docx": "{84F66100-FF7C-4fb4-B0C0-02CD7FB668FE}",
    ".xls": "{00020827-0000-0000-C000-000000000046}",
    ".xlsx": "{00020827-0000-0000-C000-000000000046}",
    ".ppt": "{65235197-874B-4A07-BDC5-E65EA825B718}",
    ".pptx": "{65235197-874B-4A07-BDC5-E65EA825B718}",
}

#: 支持探测的后缀（与 ``previewer_registry`` 的 Office 映射一致）。
SUPPORTED_SUFFIXES: Tuple[str, ...] = (".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx")

#: 注册表探测结果缓存：后缀 → 注册信息（``refresh=True`` 时重查）。
_REGISTRATION_CACHE: Dict[str, "HandlerRegistration"] = {}
_REGISTRATION_LOCK = threading.Lock()


class HandlerRegistration:
    """一个扩展名对应的预览处理器注册信息（不可变值对象）。

    Attributes:
        suffix: 归一化扩展名（带前导点、小写），如 ``".docx"``。
        clsid: 处理器 CLSID（带花括号）；未登记时为 ``None``。
        server_path: 处理器可执行文件 / DLL 路径（已去掉命令行参数）；
            未登记时为 ``None``。
        display_name: 注册表里的可读名称，如 ``"Microsoft Word Previewer"``。
        is_inproc: True 表示 ``InProcServer32``（进程内 DLL），否则为外进程。
        available: 该处理器当前是否可用（CLSID 与可执行文件都存在）。
        reason: 不可用时的中文原因；可用时为空字符串。
    """

    __slots__ = (
        "suffix",
        "clsid",
        "server_path",
        "display_name",
        "is_inproc",
        "available",
        "reason",
    )

    def __init__(
        self,
        suffix: str,
        clsid: Optional[str] = None,
        server_path: Optional[str] = None,
        display_name: Optional[str] = None,
        is_inproc: bool = False,
        available: bool = False,
        reason: str = "",
    ) -> None:
        self.suffix = suffix
        self.clsid = clsid
        self.server_path = server_path
        self.display_name = display_name
        self.is_inproc = is_inproc
        self.available = available
        self.reason = reason

    def __repr__(self) -> str:  # pragma: no cover - 仅调试展示
        return (
            f"HandlerRegistration(suffix={self.suffix!r}, clsid={self.clsid!r}, "
            f"server_path={self.server_path!r}, available={self.available!r}, "
            f"reason={self.reason!r})"
        )


class PreviewHandlerError(RuntimeError):
    """预览处理器宿主失败（携带阶段名与 HRESULT，便于排障与测试断言）。

    Attributes:
        stage: 失败阶段，取值 ``"platform"`` / ``"lookup"`` / ``"coinit"`` /
            ``"create"`` / ``"initialize"`` / ``"setwindow"`` / ``"dopreview"``。
        hresult: 原始 HRESULT（有符号 32 位整数；本地错误用 ``-1``）。
        detail: 额外上下文（路径、CLSID 等），可为空。
    """

    def __init__(self, stage: str, hresult: int, message: str, detail: str = "") -> None:
        self.stage = stage
        self.hresult = int(hresult)
        self.detail = detail
        text = f"{message}（阶段={stage}"
        if self.hresult not in (-1, 0):
            text += f"，HRESULT=0x{self.hresult & 0xFFFFFFFF:08X}"
        text += "）"
        if detail:
            text += f"：{detail}"
        super().__init__(text)


# ---------------------------------------------------------------------------
# 平台 / ctypes 绑定
# ---------------------------------------------------------------------------

_HRESULT = ctypes.c_long
_DWORD = ctypes.c_ulong
_FUNCTYPE = getattr(ctypes, "WINFUNCTYPE", ctypes.CFUNCTYPE)
_IS_WINDOWS = sys.platform == "win32"

_ole32 = None
_shell32 = None
_user32 = None
_kernel32 = None


class _GUID(ctypes.Structure):
    """Win32 ``GUID`` / ``IID`` / ``CLSID`` 的内存布局（16 字节）。"""

    _fields_ = [
        ("Data1", ctypes.c_ulong),
        ("Data2", ctypes.c_ushort),
        ("Data3", ctypes.c_ushort),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_string(cls, text: str) -> "_GUID":
        """把 ``"{XXXXXXXX-XXXX-...}"`` 解析为 GUID 结构。"""
        return cls.from_buffer_copy(uuid.UUID(text.strip("{}")).bytes_le)


class _RECT(ctypes.Structure):
    """Win32 ``RECT``（``SetWindow`` / ``SetRect`` 的矩形参数）。"""

    _fields_ = [
        ("left", ctypes.c_long),
        ("top", ctypes.c_long),
        ("right", ctypes.c_long),
        ("bottom", ctypes.c_long),
    ]


class _POINT(ctypes.Structure):
    """Win32 ``POINT``（``MSG`` 的 ``pt`` 字段）。"""

    _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]


#: ``EnumChildWindows`` 回调签名（返回非 0 继续枚举）。
_WNDENUMPROC = _FUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_ssize_t)


class _MSG(ctypes.Structure):
    """Win32 ``MSG``（``IPreviewHandler::TranslateAccelerator`` 的入参）。"""

    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("message", ctypes.c_uint),
        ("wParam", ctypes.c_size_t),
        ("lParam", ctypes.c_ssize_t),
        ("time", ctypes.c_uint),
        ("pt", _POINT),
        ("lPrivate", ctypes.c_uint),
    ]


def _load_libraries() -> None:
    """加载 ole32 / shell32 / user32 并声明函数原型（仅 Windows 执行一次）。"""
    global _ole32, _shell32, _user32, _kernel32
    if not _IS_WINDOWS or _ole32 is not None:
        return
    try:
        _ole32 = ctypes.WinDLL("ole32", use_last_error=True)
        _shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        _user32 = ctypes.WinDLL("user32", use_last_error=True)
        _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    except (OSError, AttributeError):  # pragma: no cover - 非 Windows / 残缺环境
        _ole32 = None
        _shell32 = None
        _user32 = None
        _kernel32 = None
        return

    _ole32.OleInitialize.argtypes = [ctypes.c_void_p]
    _ole32.OleInitialize.restype = _HRESULT
    _ole32.OleUninitialize.argtypes = []
    _ole32.OleUninitialize.restype = None
    _ole32.CoCreateInstance.argtypes = [
        ctypes.POINTER(_GUID),
        ctypes.c_void_p,
        _DWORD,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _ole32.CoCreateInstance.restype = _HRESULT
    _shell32.SHCreateItemFromParsingName.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _shell32.SHCreateItemFromParsingName.restype = _HRESULT
    _user32.PostMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _user32.PostMessageW.restype = ctypes.c_int
    _user32.SendMessageW.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_size_t,
        ctypes.c_ssize_t,
    ]
    _user32.SendMessageW.restype = ctypes.c_ssize_t
    _user32.EnumChildWindows.argtypes = [
        ctypes.c_void_p,
        _WNDENUMPROC,
        ctypes.c_ssize_t,
    ]
    _user32.EnumChildWindows.restype = ctypes.c_int
    _user32.GetParent.argtypes = [ctypes.c_void_p]
    _user32.GetParent.restype = ctypes.c_void_p
    _user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    _user32.GetClientRect.restype = ctypes.c_int
    _user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
    _user32.IsWindowVisible.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = [
        ctypes.c_void_p,
        ctypes.POINTER(_DWORD),
    ]
    _user32.GetWindowThreadProcessId.restype = _DWORD
    _user32.EnumWindows.argtypes = [_WNDENUMPROC, ctypes.c_ssize_t]
    _user32.EnumWindows.restype = ctypes.c_int
    _user32.GetClassNameW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowTextLengthW.argtypes = [ctypes.c_void_p]
    _user32.GetWindowTextLengthW.restype = ctypes.c_int
    _user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
    _user32.ShowWindow.restype = ctypes.c_int
    _user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(_RECT)]
    _user32.GetWindowRect.restype = ctypes.c_int
    _user32.GetWindowTextW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p, ctypes.c_int]
    _user32.GetWindowTextW.restype = ctypes.c_int
    _user32.GetSystemMetrics.argtypes = [ctypes.c_int]
    _user32.GetSystemMetrics.restype = ctypes.c_int
    _kernel32.GetCurrentProcessId.argtypes = []
    _kernel32.GetCurrentProcessId.restype = _DWORD


_load_libraries()


def is_supported_platform() -> bool:
    """当前平台是否具备预览处理器托管能力（Windows + 可用的 COM 库）。"""
    return bool(_IS_WINDOWS and _ole32 is not None and _shell32 is not None)


def _fp(ptr: int) -> int:
    """把 c_void_p / int / None 归一化为整数指针值。"""
    if not ptr:
        return 0
    if isinstance(ptr, ctypes.c_void_p):
        return int(ptr.value or 0)
    if isinstance(ptr, int):
        return ptr
    return int(ptr)


def _vtable_call(
    ptr: int,
    index: int,
    argtypes: list,
    *args: object,
) -> int:
    """调用 COM 对象的第 ``index`` 个虚表函数，返回 HRESULT。

    Args:
        ptr: 对象指针（COM 接口指针）。
        index: 虚表下标（0=QueryInterface, 1=AddRef, 2=Release, 3... 为具体方法）。
        argtypes: ``this`` 之后的参数类型列表。
        *args: 实际参数。

    Returns:
        int: HRESULT 原始值（有符号 32 位）。
    """
    address = _fp(ptr)
    if not address:
        return -1
    vtable = ctypes.cast(address, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))
    entry = vtable.contents[index]
    prototype = _FUNCTYPE(_HRESULT, ctypes.c_void_p, *argtypes)
    function = prototype(entry)
    return int(function(ctypes.c_void_p(address), *args))


def _query_interface(ptr: int, iid: str) -> int:
    """对 COM 对象执行 ``QueryInterface``，成功返回新接口指针，失败返回 0。"""
    out = ctypes.c_void_p()
    hr = _vtable_call(
        ptr,
        0,
        [ctypes.POINTER(_GUID), ctypes.POINTER(ctypes.c_void_p)],
        ctypes.byref(_GUID.from_string(iid)),
        ctypes.byref(out),
    )
    if hr < 0:
        return 0
    return _fp(out)


def _release(ptr: int) -> None:
    """释放一个 COM 接口指针（幂等：空指针直接返回）。"""
    if not _fp(ptr):
        return
    try:
        _vtable_call(ptr, 2, [])
    except (OSError, ValueError):  # pragma: no cover - 释放失败不应传播
        pass


def _own_process_id() -> int:
    """当前进程 ID（用于区分宿主窗口与处理器子窗口）。"""
    if _kernel32 is None:  # pragma: no cover - 非 Windows
        return 0
    return int(_kernel32.GetCurrentProcessId())


def _foreign_child_windows(host_hwnd: int) -> list[int]:
    """枚举宿主窗口下由外部进程创建的直接子窗口。

    预览处理器（Word / Excel / PowerPoint）会把自有的承载窗口挂到宿主窗口
    下面，但 ``IPreviewHandler`` 只负责 ``SetRect``，不会替宿主给这些窗口发
    ``WM_SIZE``。``EnumChildWindows`` 会遍历所有后代，这里额外用 ``GetParent``
    过滤出直接子窗口，避免误伤滚动条等孙窗口。

    Args:
        host_hwnd: 宿主窗口句柄。

    Returns:
        List[int]: 外部进程直接子窗口的句柄列表（无则空）。
    """
    if not host_hwnd or _user32 is None:  # pragma: no cover - 非 Windows
        return []
    mine = _own_process_id()
    found: list[int] = []

    def _callback(hwnd: int, _lparam: int) -> int:
        try:
            if _fp(_user32.GetParent(ctypes.c_void_p(hwnd)) or 0) != int(host_hwnd):
                return 1
            owner = _DWORD()
            _user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
            if int(owner.value) != mine:
                found.append(int(hwnd))
        except (OSError, ValueError):  # pragma: no cover - 枚举中的瞬态失败
            pass
        return 1

    callback = _WNDENUMPROC(_callback)
    try:
        _user32.EnumChildWindows(ctypes.c_void_p(host_hwnd), callback, 0)
    except (OSError, ValueError):  # pragma: no cover - 宿主窗口已销毁
        return []
    return found


def _child_client_size(hwnd: int) -> Tuple[int, int]:
    """返回窗口客户区尺寸 ``(cx, cy)``（像素）；失败返回 ``(0, 0)``。"""
    if _user32 is None:  # pragma: no cover - 非 Windows
        return (0, 0)
    rect = _RECT()
    try:
        if not _user32.GetClientRect(ctypes.c_void_p(hwnd), ctypes.byref(rect)):
            return (0, 0)
    except (OSError, ValueError):  # pragma: no cover
        return (0, 0)
    return (max(0, rect.right - rect.left), max(0, rect.bottom - rect.top))


def _is_window_visible(hwnd: int) -> bool:
    """窗口是否可见（枚举失败按不可见处理）。"""
    if _user32 is None:  # pragma: no cover - 非 Windows
        return False
    try:
        return bool(_user32.IsWindowVisible(ctypes.c_void_p(hwnd)))
    except (OSError, ValueError):  # pragma: no cover
        return False


# ---------------------------------------------------------------------------
# 注册表探测
# ---------------------------------------------------------------------------

def _normalize_suffix(suffix: str) -> str:
    """把 ``"docx"`` / ``".DOCX"`` / ``"docx."`` 统一成 ``".docx"``。"""
    text = str(suffix or "").strip().lower().lstrip(".")
    return f".{text}" if text else ""


def _read_registry_string(path: str) -> Optional[str]:
    """读取 HKCR 下某键的默认值；键或值不存在时返回 ``None``。"""
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CLASSES_ROOT, path) as key:
            value, _kind = winreg.QueryValueEx(key, "")
    except OSError:
        return None
    if not isinstance(value, str) or not value.strip():
        return None
    return value.strip()


def _read_shell_ex_clsid(suffix: str) -> Optional[str]:
    """从 ``ShellEx``（含 SystemFileAssociations 回退）读取预览处理器 CLSID。"""
    candidates = (
        f"{suffix}\\ShellEx\\{SHELLEX_PREVIEW_HANDLER_GUID}",
        f"SystemFileAssociations\\{suffix}\\ShellEx\\{SHELLEX_PREVIEW_HANDLER_GUID}",
    )
    for path in candidates:
        value = _read_registry_string(path)
        if value:
            text = value.strip()
            if not text.startswith("{"):
                text = "{" + text + "}"
            return text
    return None


def _split_executable(command: str) -> str:
    """从 ``LocalServer32`` 命令行中取出可执行文件路径。"""
    text = command.strip()
    if not text:
        return ""
    if text.startswith('"'):
        end = text.find('"', 1)
        if end > 1:
            return text[1:end]
    # 未加引号：先按整串判断（路径本身可能含空格），再按参数标记切分。
    if len(text) > 1 and text[1:3] == ":\\":
        for marker in (" -", " /"):
            index = text.find(marker)
            if index > 0:
                candidate = text[:index].strip()
                if candidate:
                    return candidate
    return text


def _registration_for_clsid(suffix: str, clsid: str) -> HandlerRegistration:
    """查询 CLSID 的显示名 / 服务器路径，并判断可用性。"""
    display_name = _read_registry_string(f"CLSID\\{clsid}")
    inproc_command = _read_registry_string(f"CLSID\\{clsid}\\InProcServer32")
    local_command = _read_registry_string(f"CLSID\\{clsid}\\LocalServer32")

    import os

    if local_command:
        server_path = _split_executable(local_command)
        if server_path and os.path.exists(server_path):
            return HandlerRegistration(
                suffix=suffix,
                clsid=clsid,
                server_path=server_path,
                display_name=display_name,
                is_inproc=False,
                available=True,
            )
        return HandlerRegistration(
            suffix=suffix,
            clsid=clsid,
            server_path=server_path,
            display_name=display_name,
            is_inproc=False,
            available=False,
            reason="预览组件所在的可执行文件不存在",
        )
    if inproc_command:
        server_path = _split_executable(inproc_command)
        if server_path and os.path.exists(server_path):
            return HandlerRegistration(
                suffix=suffix,
                clsid=clsid,
                server_path=server_path,
                display_name=display_name,
                is_inproc=True,
                available=True,
            )
        return HandlerRegistration(
            suffix=suffix,
            clsid=clsid,
            server_path=server_path,
            display_name=display_name,
            is_inproc=True,
            available=False,
            reason="预览组件 DLL 不存在",
        )
    return HandlerRegistration(
        suffix=suffix,
        clsid=clsid,
        display_name=display_name,
        available=False,
        reason="预览组件未注册服务器路径",
    )


def resolve_handler(suffix: str) -> HandlerRegistration:
    """解析扩展名对应的预览处理器（不缓存、不启动 Office）。

    Args:
        suffix: 扩展名，``"docx"`` 与 ``".docx"`` 均可。

    Returns:
        HandlerRegistration: 注册信息；没有登记时 ``clsid`` 为 ``None``、
        ``available`` 为 False，并在 ``reason`` 里说明原因。
    """
    normalized = _normalize_suffix(suffix)
    if not normalized:
        return HandlerRegistration(
            suffix="", available=False, reason="缺少文件扩展名"
        )
    if not is_supported_platform():
        return HandlerRegistration(
            suffix=normalized, available=False, reason="当前平台不支持预览组件托管"
        )

    clsid = _read_shell_ex_clsid(normalized)
    if not clsid:
        known = _KNOWN_CLSIDS.get(normalized)
        if known and _read_registry_string(f"CLSID\\{known}"):
            clsid = known
    if not clsid:
        return HandlerRegistration(
            suffix=normalized,
            available=False,
            reason="未注册 Office/WPS 预览组件",
        )
    return _registration_for_clsid(normalized, clsid)


def is_handler_available(suffix: str, *, refresh: bool = False) -> bool:
    """扩展名是否有可用的预览处理器（结果按后缀缓存）。

    Args:
        suffix: 扩展名。
        refresh: True 时忽略缓存重新探测（安装 Office / WPS 后可即时生效）。

    Returns:
        bool: 可用返回 True。
    """
    normalized = _normalize_suffix(suffix)
    if not normalized:
        return False
    with _REGISTRATION_LOCK:
        cached = None if refresh else _REGISTRATION_CACHE.get(normalized)
    if cached is not None:
        return cached.available
    registration = resolve_handler(normalized)
    with _REGISTRATION_LOCK:
        _REGISTRATION_CACHE[normalized] = registration
    return registration.available


def _clear_cache() -> None:
    """清空注册表探测缓存（测试与「重新检测」使用）。"""
    with _REGISTRATION_LOCK:
        _REGISTRATION_CACHE.clear()


# ---------------------------------------------------------------------------
# COM 会话
# ---------------------------------------------------------------------------

class PreviewHandlerSession:
    """一个扩展名/文件对应的 ``IPreviewHandler`` 外进程会话。

    同一个会话只能绑定一个宿主窗口与一个文件；切换文件必须先
    :meth:`close`（宿主视图已保证这一点）。所有方法均须在 GUI 线程调用。

    Attributes:
        is_active: 是否已成功执行 ``DoPreview``，可以 ``resize`` / ``set_focus``。
    """

    def __init__(self) -> None:
        self._handler: int = 0
        self._item: int = 0
        self._initialize: int = 0
        self._visuals: int = 0
        self._ole_initialized: bool = False
        self._active: bool = False
        self._hwnd: int = 0
        self._rect: Tuple[int, int, int, int] = (0, 0, 0, 0)

    # -- 状态 ---------------------------------------------------------------

    @property
    def is_active(self) -> bool:
        """是否已完成 ``DoPreview``（可安全 resize / 聚焦）。"""
        return self._active

    # -- 打开 / 关闭 --------------------------------------------------------

    def open(
        self,
        path: str,
        parent_hwnd: int,
        rect: Tuple[int, int, int, int],
    ) -> None:
        """创建处理器、初始化文件并渲染到宿主窗口。

        Args:
            path: 文件的绝对路径。
            parent_hwnd: 宿主窗口句柄（处理器会把自有子窗口挂到它下面）。
            rect: 渲染区域，``(left, top, right, bottom)``，设备像素。

        Raises:
            PreviewHandlerError: 探测 / COM 初始化 / ``DoPreview`` 任一阶段失败。
        """
        if not is_supported_platform():
            raise PreviewHandlerError("platform", -1, "当前平台不支持 Office 原生预览")
        if not path or not parent_hwnd:
            raise PreviewHandlerError("lookup", -1, "缺少文件路径或宿主窗口")
        if self._handler:
            self.close()

        suffix = _normalize_suffix(path.rsplit(".", 1)[-1] if "." in path else "")
        registration = resolve_handler(suffix)
        if not registration.clsid or not registration.available:
            raise PreviewHandlerError(
                "lookup",
                -1,
                "未找到可用的 Office 预览组件",
                registration.reason or registration.suffix,
            )

        self._ensure_ole()
        self._hwnd = int(parent_hwnd)
        self._rect = tuple(int(value) for value in rect)  # type: ignore[assignment]

        handler = ctypes.c_void_p()
        hr = _ole32.CoCreateInstance(  # type: ignore[union-attr]
            ctypes.byref(_GUID.from_string(registration.clsid)),
            None,
            CLSCTX_LOCAL_SERVER,
            ctypes.byref(_GUID.from_string(IID_IPREVIEWHANDLER)),
            ctypes.byref(handler),
        )
        if hr < 0:
            self._release_ole()
            raise PreviewHandlerError(
                "create",
                hr,
                "无法创建 Office 预览组件",
                f"CLSID={registration.clsid}",
            )
        self._handler = _fp(handler)

        try:
            self._initialize_file(str(path))
            self._set_window_and_preview()
        except PreviewHandlerError:
            self.close()
            raise

        self._active = True

    def _ensure_ole(self) -> None:
        """在当前线程初始化 OLE（Qt 可能已初始化，``S_FALSE`` 属正常）。"""
        hr = int(_ole32.OleInitialize(None))  # type: ignore[union-attr]
        if hr in (S_OK, S_FALSE):
            self._ole_initialized = True
            return
        if hr == RPC_E_CHANGED_MODE:
            # 线程已处于 MTA：不去撤销别人的初始化，只记录；后续调用可能失败，
            # 由具体阶段的 HRESULT 给出结论。
            _LOG.warning("OLE 已处于 MTA（RPC_E_CHANGED_MODE），继续尝试托管预览组件")
            return
        raise PreviewHandlerError("coinit", hr, "无法初始化 OLE")

    def _release_ole(self) -> None:
        """撤销本会话持有的 OLE 初始化（仅当本会话确实初始化成功）。"""
        if self._ole_initialized:
            self._ole_initialized = False
            try:
                _ole32.OleUninitialize()  # type: ignore[union-attr]
            except (OSError, ValueError):  # pragma: no cover
                pass

    def _create_shell_item(self, path: str) -> int:
        """``SHCreateItemFromParsingName`` 创建 IShellItem（失败返回 0）。"""
        item = ctypes.c_void_p()
        hr = _shell32.SHCreateItemFromParsingName(  # type: ignore[union-attr]
            path,
            None,
            ctypes.byref(_GUID.from_string(IID_ISHELLITEM)),
            ctypes.byref(item),
        )
        if hr < 0:
            return 0
        self._item = _fp(item)
        return self._item

    def _initialize_file(self, path: str) -> None:
        """按 ``IInitializeWithItem`` → ``IInitializeWithFile`` 顺序初始化。"""
        item = self._create_shell_item(path)
        errors: list[str] = []
        if item:
            initializer = _query_interface(self._handler, IID_IINITIALIZEWITHITEM)
            if initializer:
                self._initialize = initializer
                hr = _vtable_call(
                    initializer,
                    3,
                    [ctypes.c_void_p, _DWORD],
                    ctypes.c_void_p(item),
                    STGM_READ,
                )
                if hr >= 0:
                    return
                errors.append(f"IInitializeWithItem=0x{hr & 0xFFFFFFFF:08X}")
                _release(initializer)
                self._initialize = 0
            else:
                errors.append("IInitializeWithItem 不受支持")

        initializer = _query_interface(self._handler, IID_IINITIALIZEWITHFILE)
        if initializer:
            self._initialize = initializer
            hr = _vtable_call(
                initializer,
                3,
                [ctypes.c_wchar_p, _DWORD],
                str(path),
                STGM_READ,
            )
            if hr >= 0:
                return
            errors.append(f"IInitializeWithFile=0x{hr & 0xFFFFFFFF:08X}")
            _release(initializer)
            self._initialize = 0
        else:
            errors.append("IInitializeWithFile 不受支持")

        raise PreviewHandlerError(
            "initialize",
            -1,
            "Office 预览组件无法加载该文件",
            "；".join(errors),
        )

    def _set_window_and_preview(self) -> None:
        """``SetWindow`` → ``SetRect`` → ``DoPreview``。"""
        rect = _RECT(*self._rect)
        hr = _vtable_call(
            self._handler,
            3,
            [ctypes.c_void_p, ctypes.POINTER(_RECT)],
            ctypes.c_void_p(self._hwnd),
            ctypes.byref(rect),
        )
        if hr < 0:
            raise PreviewHandlerError("setwindow", hr, "预览组件无法挂载到宿主窗口")
        hr = _vtable_call(self._handler, 4, [ctypes.POINTER(_RECT)], ctypes.byref(rect))
        if hr < 0:
            raise PreviewHandlerError("setwindow", hr, "预览组件无法设置渲染区域")
        hr = _vtable_call(self._handler, 5, [])
        if hr < 0:
            raise PreviewHandlerError("dopreview", hr, "Office 预览组件渲染失败")
        self.refresh_surface()

    # -- 运行时控制 ---------------------------------------------------------

    def refresh_surface(self) -> int:
        """给处理器的承载子窗口补发一次 ``WM_SIZE``，促使其绘制首帧。

        ``IPreviewHandler`` 只把尺寸交给 ``SetRect``，不会替宿主向处理器自己的
        窗口投递 ``WM_SIZE``。实测 Word 因此停在空白首帧（内容窗口已按矩形铺满，
        但没有收到尺寸变化就不会布局/绘制），Excel 与 PowerPoint 则恰好不受影响。
        这里对每个外部进程直接子窗口按其**当前客户区尺寸**补发同尺寸 ``WM_SIZE``：
        语义上是「你现在的尺寸是这个」，不改变任何几何，对已正常绘制的处理器无副作用。

        Returns:
            int: 实际收到通知的窗口数量。
        """
        if not self._active or not self._hwnd or _user32 is None:
            return 0
        notified = 0
        for child in _foreign_child_windows(self._hwnd):
            if not _is_window_visible(child):
                continue
            width, height = _child_client_size(child)
            if width <= 0 or height <= 0:
                continue
            try:
                _user32.SendMessageW(
                    ctypes.c_void_p(child),
                    WM_SIZE,
                    SIZE_RESTORED,
                    (height << 16) | (width & 0xFFFF),
                )
            except (OSError, ValueError):  # pragma: no cover - 窗口已随处理器销毁
                continue
            notified += 1
        if notified:
            _LOG.debug("Office 预览子窗口补发 WM_SIZE：%d 个", notified)
        return notified

    def resize(self, rect: Tuple[int, int, int, int]) -> None:
        """更新渲染区域（窗口缩放 / DPI 变化）。

        Args:
            rect: ``(left, top, right, bottom)``，设备像素。
        """
        if not self._active or not self._handler:
            return
        self._rect = tuple(int(value) for value in rect)  # type: ignore[assignment]
        hr = _vtable_call(
            self._handler,
            4,
            [ctypes.POINTER(_RECT)],
            ctypes.byref(_RECT(*self._rect)),
        )
        if hr < 0:
            _LOG.debug("预览组件 SetRect 失败：HRESULT=0x%08X", hr & 0xFFFFFFFF)
        self.refresh_surface()

    def apply_visuals(self, background_rgb: int, text_rgb: int) -> bool:
        """尝试把主题背景/文字色下发给处理器（``IPreviewHandlerVisuals``）。

        Args:
            background_rgb: 背景色 ``0xRRGGBB``。
            text_rgb: 文字色 ``0xRRGGBB``。

        Returns:
            bool: 处理器接受配色返回 True；不支持或调用失败返回 False。
        """
        if not self._handler:
            return False
        if not self._visuals:
            self._visuals = _query_interface(self._handler, IID_IPREVIEWHANDLERVISUALS)
        if not self._visuals:
            return False
        background = _colorref(background_rgb)
        text = _colorref(text_rgb)
        hr_bg = _vtable_call(self._visuals, 3, [ctypes.c_uint], background)
        hr_fg = _vtable_call(self._visuals, 4, [ctypes.c_uint], text)
        return hr_bg >= 0 and hr_fg >= 0

    def set_focus(self) -> bool:
        """把输入焦点交给处理器（点击预览区后调用）。

        Returns:
            bool: 成功返回 True。
        """
        if not self._active or not self._handler:
            return False
        return _vtable_call(self._handler, 7, []) >= 0

    def focused_window(self) -> int:
        """返回处理器当前持有焦点的窗口句柄（无则 0）。"""
        if not self._active or not self._handler:
            return 0
        out = ctypes.c_void_p()
        hr = _vtable_call(self._handler, 8, [ctypes.POINTER(ctypes.c_void_p)], ctypes.byref(out))
        if hr < 0:
            return 0
        return _fp(out)

    def dispatch_key(self, virtual_key: int, scancode: int = 0) -> bool:
        """把一次按键交给处理器（``TranslateAccelerator``，失败再 PostMessage）。

        Args:
            virtual_key: Win32 虚拟键码（``VK_*``）。
            scancode: 硬件扫描码；未知时传 0。

        Returns:
            bool: 处理器消费了该按键返回 True。
        """
        if not self._active or not self._handler or not virtual_key:
            return False
        target = self.focused_window() or self._hwnd
        lparam = 1 | ((int(scancode) & 0xFF) << 16)
        message = _MSG()
        message.hwnd = ctypes.c_void_p(target)
        message.message = WM_KEYDOWN
        message.wParam = int(virtual_key)
        message.lParam = lparam
        hr = _vtable_call(
            self._handler,
            9,
            [ctypes.POINTER(_MSG)],
            ctypes.byref(message),
        )
        if hr == S_OK:
            return True
        if _user32 is not None:
            try:
                posted = _user32.PostMessageW(
                    ctypes.c_void_p(target),
                    WM_KEYDOWN,
                    int(virtual_key),
                    lparam,
                )
                if posted:
                    return True
            except (OSError, ValueError):  # pragma: no cover
                pass
        return False

    def close(self) -> None:
        """卸载处理器并释放全部 COM 引用（幂等，可重复调用）。"""
        handler = self._handler
        self._handler = 0
        self._active = False
        if handler:
            try:
                _vtable_call(handler, 6, [])  # Unload
            except (OSError, ValueError):  # pragma: no cover
                pass
        _release(self._visuals)
        self._visuals = 0
        _release(self._initialize)
        self._initialize = 0
        _release(self._item)
        self._item = 0
        if handler:
            _release(handler)
        self._hwnd = 0
        self._rect = (0, 0, 0, 0)
        self._release_ole()


def _colorref(rgb: int) -> int:
    """``0xRRGGBB`` → Win32 ``COLORREF``（``0x00BBGGRR``）。"""
    value = int(rgb) & 0xFFFFFF
    red = (value >> 16) & 0xFF
    green = (value >> 8) & 0xFF
    blue = value & 0xFF
    return (blue << 16) | (green << 8) | red


# ---------------------------------------------------------------------------
# 服务器进程窗口（冷启动闪现抑制）
# ---------------------------------------------------------------------------

#: Office 各组件主框架窗口的窗口类名（预览处理器冷启动时会短暂建出它们）。
_OFFICE_SERVER_FRAME_CLASSES = frozenset(
    {
        "OpusApp",  # Word
        "XLMAIN",  # Excel
        "PP12FrameClass",  # PowerPoint
        "PPTFrameClass",  # PowerPoint（旧版本）
        "Framework::CFrame",  # Office 通用框架
    }
)

#: 冷启动时 Office 服务器可能创建的"空壳"框架窗口标题（大小写不敏感）。
#: 它们不是用户的文档窗口：真正的文档标题形如 ``报告.docx - Word``。
_BLANK_FRAME_TITLES = frozenset(
    {
        "",
        "word",
        "excel",
        "powerpoint",
        "microsoft word",
        "microsoft excel",
        "microsoft powerpoint",
    }
)

SW_HIDE = 0


def is_blank_frame_title(title: str) -> bool:
    """判断窗口标题是否属于"空壳框架"（应用名或无标题）。

    Args:
        title: 窗口标题文本。

    Returns:
        bool: 是空壳框架标题时为 ``True``。
    """
    return (title or "").strip().lower() in _BLANK_FRAME_TITLES


def window_rect(hwnd: int) -> Tuple[int, int, int, int]:
    """读取窗口的屏幕矩形（物理像素）。

    Args:
        hwnd: 窗口句柄。

    Returns:
        Tuple[int, int, int, int]: ``(left, top, width, height)``；失败返回全 0。
    """
    if _user32 is None:  # pragma: no cover - 非 Windows
        return (0, 0, 0, 0)
    rect = _RECT()
    try:
        if not _user32.GetWindowRect(ctypes.c_void_p(int(hwnd)), ctypes.byref(rect)):
            return (0, 0, 0, 0)
    except (OSError, ValueError):  # pragma: no cover - 窗口已销毁
        return (0, 0, 0, 0)
    return (
        int(rect.left),
        int(rect.top),
        int(rect.right - rect.left),
        int(rect.bottom - rect.top),
    )


def rects_almost_equal(
    left: Tuple[int, int, int, int],
    right: Tuple[int, int, int, int],
    tolerance: int = 8,
) -> bool:
    """两个屏幕矩形是否几乎重合（冷启动框架会复制宿主几何）。

    Args:
        left: 第一个矩形 ``(left, top, width, height)``。
        right: 第二个矩形。
        tolerance: 允许的像素偏差。

    Returns:
        bool: 任一矩形无效时返回 ``False``，避免误判。
    """
    if left[2] <= 0 or left[3] <= 0 or right[2] <= 0 or right[3] <= 0:
        return False
    return all(abs(int(a) - int(b)) <= tolerance for a, b in zip(left, right))


def window_title(hwnd: int) -> str:
    """读取窗口标题文本。

    Args:
        hwnd: 窗口句柄。

    Returns:
        str: 标题文本；失败返回空串。
    """
    if _user32 is None:  # pragma: no cover - 非 Windows
        return ""
    buffer = ctypes.create_unicode_buffer(512)
    try:
        _user32.GetWindowTextW(ctypes.c_void_p(int(hwnd)), buffer, 512)
    except (OSError, ValueError):  # pragma: no cover
        return ""
    return buffer.value


def window_class_name(hwnd: int) -> str:
    """读取窗口类名。

    Args:
        hwnd: 窗口句柄。

    Returns:
        str: 类名；失败返回空串。
    """
    if _user32 is None:  # pragma: no cover - 非 Windows
        return ""
    buffer = ctypes.create_unicode_buffer(256)
    try:
        if _user32.GetClassNameW(ctypes.c_void_p(int(hwnd)), buffer, 256) <= 0:
            return ""
    except (OSError, ValueError):  # pragma: no cover
        return ""
    return buffer.value


#: Office 文档内容窗口的类名（绝不能被当作空壳框架隐藏）。
_OFFICE_DOCUMENT_CLASSES = frozenset({"_WwB", "_WwG", "EXCEL7", "EXCEL2", "screenClass"})

#: 需要抑制空壳框架的 Office / WPS 进程映像名。
_OFFICE_PROCESS_IMAGES = frozenset(
    {
        "winword.exe",
        "excel.exe",
        "powerpnt.exe",
        "msaccess.exe",
        "wps.exe",
        "et.exe",
        "wpp.exe",
    }
)


def server_process_id(host_hwnd: int) -> int:
    """返回把子窗口挂到宿主上的 Office 服务器进程 ID。

    预览处理器是 LocalServer（``WINWORD.EXE`` 等），它在宿主 HWND 下创建自己
    的承载子窗口；这些子窗口的进程 ID 就是服务器进程。

    Args:
        host_hwnd: 宿主窗口句柄。

    Returns:
        int: 服务器进程 ID；拿不到时返回 ``0``。
    """
    children = _foreign_child_windows(host_hwnd)
    if not children or _user32 is None:  # pragma: no cover - 非 Windows
        return 0
    owner = _DWORD()
    try:
        _user32.GetWindowThreadProcessId(ctypes.c_void_p(children[0]), ctypes.byref(owner))
    except (OSError, ValueError):  # pragma: no cover
        return 0
    return int(owner.value)


def window_process_image(hwnd: int) -> str:
    """返回窗口所属进程的映像名（小写，例如 ``winword.exe``）。

    Args:
        hwnd: 窗口句柄。

    Returns:
        str: 进程映像名；读不到时返回空串。
    """
    if _user32 is None:  # pragma: no cover - 非 Windows
        return ""
    from ctypes import wintypes  # noqa: PLC0415 - 仅 Windows 路径需要

    owner = _DWORD()
    try:
        _user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
    except (OSError, ValueError):  # pragma: no cover
        return ""
    pid = int(owner.value)
    if not pid:  # pragma: no cover - 非法句柄
        return ""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    kernel32.OpenProcess.argtypes = [_DWORD, wintypes.BOOL, _DWORD]
    handle = kernel32.OpenProcess(0x1000, False, pid)
    if not handle:
        return ""
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = _DWORD(len(buffer))
        kernel32.QueryFullProcessImageNameW.restype = wintypes.BOOL
        kernel32.QueryFullProcessImageNameW.argtypes = [
            ctypes.c_void_p,
            _DWORD,
            ctypes.c_wchar_p,
            ctypes.POINTER(_DWORD),
        ]
        if not kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return ""
        return buffer.value.rsplit("\\", 1)[-1].lower()
    except (OSError, ValueError):  # pragma: no cover - 权限不足的进程
        return ""
    finally:
        kernel32.CloseHandle.argtypes = [ctypes.c_void_p]
        kernel32.CloseHandle(handle)


def is_office_process_window(hwnd: int) -> bool:
    """判断窗口是否属于 Office/WPS 进程。

    Args:
        hwnd: 窗口句柄。

    Returns:
        bool: 属于已知 Office 进程时返回 ``True``。
    """
    return window_process_image(hwnd) in _OFFICE_PROCESS_IMAGES


def hide_server_frames(host_hwnd: int) -> int:
    """隐藏服务器进程的顶层框架窗口，避免冷启动时整屏白闪。

    冷启动 Word 时，预览服务器会先建出自己的主框架（``OpusApp``/``XLMAIN``），
    把它按宿主窗口的几何铺在**我们主窗口正上方**，那一瞬间看起来就是"主窗口
    整体白屏/被 Office 窗口劫持"。这里处理同一服务器进程、已知框架类名的可见
    顶层窗口，命中以下任一条件即隐藏：

    - 标题是空壳（空串或纯应用名，如 ``Word``）；
    - 几何与宿主窗口几乎重合（Office 复制了宿主矩形）。

    形如 ``报告.docx - Word`` 的用户文档窗口绝不触碰。

    Args:
        host_hwnd: 宿主窗口句柄。

    Returns:
        int: 被隐藏的窗口数量。
    """
    pid = server_process_id(host_hwnd)
    if not pid or _user32 is None:  # pragma: no cover - 非 Windows
        return 0
    host_rect = window_rect(host_hwnd)
    hidden = 0

    def _callback(hwnd: int, _lparam: int) -> int:
        nonlocal hidden
        try:
            if not _user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                return 1
            owner = _DWORD()
            _user32.GetWindowThreadProcessId(ctypes.c_void_p(hwnd), ctypes.byref(owner))
            if int(owner.value) != pid:
                return 1
            if window_class_name(hwnd) not in _OFFICE_SERVER_FRAME_CLASSES:
                return 1
            title = window_title(hwnd)
            if not is_blank_frame_title(title) and not rects_almost_equal(
                window_rect(hwnd), host_rect
            ):
                return 1
            _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_HIDE)
            hidden += 1
        except (OSError, ValueError):  # pragma: no cover - 枚举中的瞬态失败
            pass
        return 1

    callback = _WNDENUMPROC(_callback)
    try:
        _user32.EnumWindows(callback, 0)
    except (OSError, ValueError):  # pragma: no cover
        return hidden
    return hidden


def hide_host_covering_frames(host_hwnd: int) -> int:
    """隐藏冷启动时盖在应用窗口上的 Office 空壳框架（服务器进程尚未确定时使用）。

    ``DoPreview`` 之前还拿不到服务器进程 ID（宿主下还没有子窗口），但 Word 此时
    可能已经把主框架铺在屏幕上。这里枚举桌面顶层窗口，隐藏同时满足以下条件的
    窗口：

    - 类名属于 :data:`_OFFICE_SERVER_FRAME_CLASSES`；
    - 标题是空壳（空串或纯应用名，如 ``Word``）；
    - 几何与宿主窗口几乎重合，或者面积达到屏幕的 40% 以上（Word 有时直接按
      整屏建框架）。

    形如 ``报告.docx - Word`` 的文档窗口标题不匹配空壳规则，绝不会被隐藏。

    Args:
        host_hwnd: 宿主窗口句柄。

    Returns:
        int: 被隐藏的窗口数量。
    """
    if _user32 is None:  # pragma: no cover - 非 Windows
        return 0
    host_rect = window_rect(host_hwnd)
    screen_width = int(_user32.GetSystemMetrics(0) or 0)
    screen_height = int(_user32.GetSystemMetrics(1) or 0)
    screen_area = screen_width * screen_height
    hidden = 0

    def _callback(hwnd: int, _lparam: int) -> int:
        nonlocal hidden
        try:
            if not _user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                return 1
            if window_class_name(hwnd) not in _OFFICE_SERVER_FRAME_CLASSES:
                return 1
            if not is_blank_frame_title(window_title(hwnd)):
                return 1
            rect = window_rect(hwnd)
            large = bool(screen_area) and rect[2] * rect[3] >= screen_area * 0.4
            if not large and not rects_almost_equal(rect, host_rect):
                return 1
            _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_HIDE)
            hidden += 1
        except (OSError, ValueError):  # pragma: no cover - 枚举中的瞬态失败
            pass
        return 1

    callback = _WNDENUMPROC(_callback)
    try:
        _user32.EnumWindows(callback, 0)
    except (OSError, ValueError):  # pragma: no cover
        return hidden
    return hidden


def hide_frames_overlapping_host(host_hwnd: int, min_ratio: float = 0.55) -> int:
    """隐藏压住宿主窗口大半面积的 Office 顶层窗口（不限类名）。

    不同 Office 版本/主题的框架类名会变（``OpusApp``、``Framework::CFrame``、
    ``OpusWindowsFrame`` …），只按类名过滤会漏。这里改为**按几何判定**：属于
    Office 进程、可见、标题为空壳，且与宿主窗口的重叠面积达到宿主面积的
    ``min_ratio`` 以上，就隐藏。

    带标题的用户文档窗口（``报告.docx - Word``）永不触碰。

    Args:
        host_hwnd: 宿主窗口句柄。
        min_ratio: 重叠面积占宿主面积的比例阈值。

    Returns:
        int: 被隐藏的窗口数量。
    """
    if _user32 is None:  # pragma: no cover - 非 Windows
        return 0
    host_rect = window_rect(host_hwnd)
    host_area = host_rect[2] * host_rect[3]
    if host_area <= 0:  # pragma: no cover - 尚未布局
        return 0
    hidden = 0

    def _callback(hwnd: int, _lparam: int) -> int:
        nonlocal hidden
        try:
            if not _user32.IsWindowVisible(ctypes.c_void_p(hwnd)):
                return 1
            # 先做便宜的几何判定，只有压住宿主的窗口才去查进程（避免每轮
            # 对几十上百个顶层窗口都 OpenProcess 一次）。
            left, top, width, height = window_rect(hwnd)
            if width <= 0 or height <= 0:
                return 1
            overlap_x = max(
                0,
                min(left + width, host_rect[0] + host_rect[2]) - max(left, host_rect[0]),
            )
            overlap_y = max(
                0,
                min(top + height, host_rect[1] + host_rect[3]) - max(top, host_rect[1]),
            )
            if overlap_x * overlap_y < host_area * min_ratio:
                return 1
            if not is_office_process_window(hwnd):
                return 1
            if window_class_name(hwnd) in _OFFICE_DOCUMENT_CLASSES:
                return 1
            if not is_blank_frame_title(window_title(hwnd)):
                return 1
            _user32.ShowWindow(ctypes.c_void_p(hwnd), SW_HIDE)
            hidden += 1
        except (OSError, ValueError):  # pragma: no cover - 枚举中的瞬态失败
            pass
        return 1

    callback = _WNDENUMPROC(_callback)
    try:
        _user32.EnumWindows(callback, 0)
    except (OSError, ValueError):  # pragma: no cover
        return hidden
    return hidden
