"""Office 原生预览（Windows Shell 预览处理器）的能力探测与会话工厂。

本服务是「Office 原生预览」模式的唯一后端入口，把
:mod:`sopeek.core.native.bridges.office_preview_handler` 的 ctypes 细节与 UI
隔开：

* :func:`availability` —— 某个后缀是否有可用的 Office / WPS 预览组件，
  以及引擎名称（用于设置页描述与日志）。
* :func:`availability_summary` —— 给设置页用的一句中文能力说明。
* :func:`create_session` —— 创建一个 :class:`PreviewHandlerSession`，实际
  ``CoCreateInstance`` 由视图在 GUI 线程完成（服务本身不初始化 COM）。
* :func:`invalidate` —— 清空探测缓存，供「重新检测」或安装 Office 后调用。

所有失败都以返回值表达（不抛异常），便于预览器在不可用时静默回退到
PDF 转换路径。
"""

from __future__ import annotations

import logging
import threading
from dataclasses import dataclass
from typing import Dict

from sopeek.core.native.bridges import office_preview_handler as handler

__all__ = [
    "HandlerAvailability",
    "OfficeNativePreviewService",
    "SUPPORTED_SUFFIXES",
    "availability",
    "availability_summary",
    "create_session",
    "invalidate",
    "is_supported",
]

_LOG = logging.getLogger(__name__)

#: 与预览器注册表一致的 Office 后缀集合。
SUPPORTED_SUFFIXES: tuple = handler.SUPPORTED_SUFFIXES

#: 探测结果进程内缓存（后缀 → 能力），避免设置页每次刷新都读注册表。
_AVAILABILITY_CACHE: Dict[str, "HandlerAvailability"] = {}
_AVAILABILITY_LOCK = threading.Lock()


@dataclass(frozen=True)
class HandlerAvailability:
    """一个 Office 后缀的原生预览能力快照。

    Attributes:
        suffix: 归一化扩展名（带点、小写），如 ``".docx"``。
        available: 当前是否有可用（且已注册）的预览处理器。
        engine: 引擎名称，如 ``"Microsoft Office"`` / ``"WPS Office"`` /
            ``"Windows Shell"``；不可用时为空字符串。
        handler_name: 处理器显示名（注册表 ``HKCR\\CLSID\\{clsid}`` 默认值）。
        reason: 不可用时的中文原因；可用时为空字符串。
        is_inproc: True 表示进程内 DLL（罕见），否则为外进程 LocalServer。
    """

    suffix: str
    available: bool
    engine: str = ""
    handler_name: str = ""
    reason: str = ""
    is_inproc: bool = False


def _normalize_suffix(suffix: str) -> str:
    """把 ``"docx"`` / ``".DOCX"`` 统一成 ``".docx"``。"""
    text = str(suffix or "").strip().lower().lstrip(".")
    return f".{text}" if text else ""


def _engine_for(server_path: str, handler_name: str) -> str:
    """根据处理器可执行文件 / 名称推断引擎品牌（仅用于展示）。"""
    text = f"{server_path} {handler_name}".lower()
    if "wps" in text or "kingsoft" in text or "kwps" in text or "ket" in text:
        return "WPS Office"
    if "winword" in text or "excel" in text or "powerpnt" in text or "powerpoint" in text:
        return "Microsoft Office"
    if "office" in text:
        return "Microsoft Office"
    if "shell" in text:
        return "Windows Shell"
    return ""


def is_supported() -> bool:
    """当前平台是否支持 Office 原生预览（Windows + 可用的 COM 库）。"""
    return handler.is_supported_platform()


def availability(suffix: str, *, refresh: bool = False) -> HandlerAvailability:
    """查询某个后缀的原生预览能力（结果按后缀缓存）。

    Args:
        suffix: 扩展名，``"docx"`` 与 ``".docx"`` 均可。
        refresh: True 时忽略缓存重新读注册表（安装 Office/WPS 后调用）。

    Returns:
        HandlerAvailability: 能力快照；任何异常都折叠为不可用而不是抛出。
    """
    normalized = _normalize_suffix(suffix)
    if not normalized:
        return HandlerAvailability(suffix="", available=False, reason="缺少文件扩展名")

    with _AVAILABILITY_LOCK:
        cached = None if refresh else _AVAILABILITY_CACHE.get(normalized)
    if cached is not None:
        return cached

    if not is_supported():
        result = HandlerAvailability(
            suffix=normalized,
            available=False,
            reason="当前系统不支持预览组件托管",
        )
    else:
        try:
            registration = handler.resolve_handler(normalized)
            engine = _engine_for(registration.server_path or "", registration.display_name or "")
            result = HandlerAvailability(
                suffix=normalized,
                available=bool(registration.available),
                engine=engine,
                handler_name=registration.display_name or "",
                reason="" if registration.available else registration.reason,
                is_inproc=bool(registration.is_inproc),
            )
        except Exception as exc:  # pragma: no cover - 注册表异常极罕见
            _LOG.warning("探测 Office 原生预览组件失败（%s）：%s", normalized, exc)
            result = HandlerAvailability(
                suffix=normalized,
                available=False,
                reason="探测预览组件失败",
            )

    with _AVAILABILITY_LOCK:
        _AVAILABILITY_CACHE[normalized] = result
    return result


def availability_summary(*, refresh: bool = False) -> str:
    """生成设置页使用的中文能力说明（优先 Office，其次 WPS）。

    Args:
        refresh: True 时忽略缓存重新探测。

    Returns:
        str: 可用时形如「检测到 Microsoft Office 原生预览组件」；不可用时
        说明原因与回退行为。
    """
    if not is_supported():
        return "当前系统不支持 Office 原生预览，将始终使用 PDF 转换预览。"

    engines: list = []
    unavailable_reason = ""
    for suffix in SUPPORTED_SUFFIXES:
        info = availability(suffix, refresh=refresh)
        if info.available and info.engine and info.engine not in engines:
            engines.append(info.engine)
        elif not info.available and not unavailable_reason:
            unavailable_reason = info.reason or "未注册预览组件"

    if engines:
        joined = "、".join(engines)
        return f"检测到 {joined} 原生预览组件，可直接渲染文档。"
    return (
        f"未检测到可用的 Office 或 WPS 预览组件（{unavailable_reason}），"
        "原生模式会自动回退为 PDF 转换预览。"
    )


def create_session() -> handler.PreviewHandlerSession:
    """创建一个新的预览处理器会话（未激活，需调用 ``open``）。"""
    return handler.PreviewHandlerSession()


def invalidate() -> None:
    """清空能力探测缓存（「重新检测」或安装 Office/WPS 后调用）。"""
    with _AVAILABILITY_LOCK:
        _AVAILABILITY_CACHE.clear()
    handler._clear_cache()


def _suffix_of(path: str) -> str:
    """从文件路径取扩展名（含点、小写）；无扩展名返回空串。"""
    name = str(path or "").rstrip()
    index = name.rfind(".")
    if index <= 0 or index == len(name) - 1:
        return ""
    return _normalize_suffix(name[index + 1 :])


class OfficeNativePreviewService:
    """面向调用方的服务门面（实例方法只是模块函数的薄包装）。

    使用例：``service = OfficeNativePreviewService();
    if service.availability("docx").available: session = service.create_session()``.
    """

    def is_supported(self) -> bool:
        """当前平台是否支持原生预览。"""
        return is_supported()

    def availability(self, suffix: str, *, refresh: bool = False) -> HandlerAvailability:
        """查询后缀能力，见模块级 :func:`availability`。"""
        return availability(suffix, refresh=refresh)

    def availability_for_path(self, path: str, *, refresh: bool = False) -> HandlerAvailability:
        """按文件路径的扩展名查询能力，见 :func:`availability`。"""
        return availability(_suffix_of(path), refresh=refresh)

    def availability_summary(self, *, refresh: bool = False) -> str:
        """设置页能力说明，见模块级 :func:`availability_summary`。"""
        return availability_summary(refresh=refresh)

    def create_session(self) -> handler.PreviewHandlerSession:
        """创建预览处理器会话，见模块级 :func:`create_session`。"""
        return create_session()

    def invalidate(self) -> None:
        """清空能力缓存，见模块级 :func:`invalidate`。"""
        invalidate()
