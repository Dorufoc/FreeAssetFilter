"""Office 原生预览的异步会话运行器（专用 STA 线程）。

为什么需要它
------------
``IPreviewHandler::DoPreview`` 会拉起 Office 的 LocalServer（``WINWORD.EXE`` 等）。
冷启动 Word 实测在 UI 线程阻塞 **约 2.6 秒**（热启动约 0.2 秒），期间主窗口无法
重绘、加载动画完全停住——用户看到的就是"整个程序严重卡顿"。

因此把 COM 会话整体挪到一条专用 **STA 线程**：

* 该线程调用 ``CoInitializeEx(COINIT_APARTMENTTHREADED)`` 并跑 Qt 事件循环，
  满足预览处理器对 STA + 消息循环的要求；
* UI 线程只负责 ``start/resize/refresh/focus/dispatch_key/close`` 这些非阻塞
  投递，处理器渲染进宿主 HWND 的原生子窗口，与调用线程无关；
* 会话的所有 COM 调用都固定在这条线程上执行，保证 apartment 亲和性。

白闪抑制
--------
冷启动时 Office 会先建出接近整屏、无标题的主框架窗口（Word 的 ``OpusApp``），
再把它降级成预览宿主，那一帧就是用户看到的"整个主窗口白屏闪烁"。
:class:`_FrameSuppressor` 在打开请求进行期间用独立线程轮询顶层窗口，把
**Office 进程 + 已知框架类名 + 无标题**的可见窗口隐藏掉；用户自己打开的文档
窗口带标题，永远不会被触碰。
"""

from __future__ import annotations

import atexit
import ctypes
import logging
import threading
import time
from typing import Any, Optional, Tuple

from PySide6.QtCore import (
    QCoreApplication,
    QMetaObject,
    QObject,
    QThread,
    QTimer,
    Qt,
    Signal,
    Slot,
)

from sopeek.core.native.bridges.office_preview_handler import PreviewHandlerError

__all__ = ["OfficePreviewRunner"]

_LOG = logging.getLogger(__name__)

#: ``CoInitializeEx`` 的 ``COINIT_APARTMENTTHREADED``。
_COINIT_APARTMENTTHREADED = 0x2

#: 打开后补发 ``WM_SIZE`` / 抑制框架窗口的时间点（毫秒）。
_REFRESH_DELAYS: Tuple[int, ...] = (0, 120, 420)
_SUPPRESS_DELAYS: Tuple[int, ...] = (0, 200, 500, 900, 1500)

#: Office / WPS 主程序可执行文件名（白闪抑制只针对这些进程）。
_OFFICE_PROCESS_NAMES = frozenset(
    {
        "winword.exe",
        "excel.exe",
        "powerpnt.exe",
        "wps.exe",
        "et.exe",
        "wpp.exe",
    }
)

#: ``OpenProcess`` 的 ``PROCESS_QUERY_LIMITED_INFORMATION``。
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

#: 仍存活的执行器（强引用）。
#: ``QThread`` 在**仍运行**时被销毁会让 Qt 直接 ``qFatal``（进程 0xC0000409）；
#: 视图被 GC 回收时未必走过 ``cleanup()``，因此这里持有强引用，并在解释器退出
#: 前统一收敛线程，避免"QThread: Destroyed while thread is still running"。
_LIVE_RUNNERS: "set[OfficePreviewRunner]" = set()


def _shutdown_live_runners() -> None:
    """解释器退出前停止所有仍存活的预览线程（幂等）。"""
    for runner in list(_LIVE_RUNNERS):
        try:
            runner.shutdown(1500)
        except Exception:  # pragma: no cover - 退出阶段不再抛出
            pass


atexit.register(_shutdown_live_runners)


def _hide_empty_office_frames(host_hwnd: int = 0) -> int:
    """隐藏冷启动期间会盖住主窗口的 Office 空壳框架窗口。

    覆盖两种形态：

    - 服务器进程已确定：交给
      :func:`~sopeek.core.native.bridges.office_preview_handler.hide_server_frames`；
    - 服务器进程尚未确定（``DoPreview`` 之前）：交给
      :func:`~sopeek.core.native.bridges.office_preview_handler.hide_host_covering_frames`，
      它按"覆盖宿主几何 + 空壳标题 + Office 框架类名"识别。

    带文档标题（``xxx.docx - Word``）的用户窗口绝不会被隐藏。

    Args:
        host_hwnd: 宿主窗口句柄；为 0 时不做任何事。

    Returns:
        int: 本次隐藏的窗口数。
    """
    if not host_hwnd:
        return 0
    from sopeek.core.native.bridges.office_preview_handler import (
        hide_frames_overlapping_host,
        hide_host_covering_frames,
        hide_server_frames,
    )

    hidden = 0
    for operation in (
        hide_server_frames,
        hide_host_covering_frames,
        hide_frames_overlapping_host,
    ):
        try:
            hidden += int(operation(int(host_hwnd)))
        except Exception as exc:  # pragma: no cover - 纯增强
            _LOG.debug("抑制 Office 框架窗口失败：%s", exc)
    return hidden


class _FrameSuppressor(threading.Thread):
    """打开请求进行期间持续隐藏 Office 空壳框架窗口的守护线程。"""

    def __init__(
        self, host_hwnd: int, duration_ms: int = 8000, interval_ms: int = 15
    ) -> None:
        """创建抑制线程（尚未启动）。

        Args:
            host_hwnd: 宿主窗口句柄，用于识别"覆盖宿主几何"的框架窗口。
            duration_ms: 最长持续时间；超时自动停止。
            interval_ms: 轮询间隔。
        """
        super().__init__(name="office-frame-suppressor", daemon=True)
        self._stop_event = threading.Event()
        self._host_hwnd = int(host_hwnd)
        self._duration = max(0.0, duration_ms / 1000.0)
        self._interval = max(0.01, interval_ms / 1000.0)
        self.hidden = 0

    def run(self) -> None:
        """轮询直到超时或被 :meth:`stop` 停止。"""
        deadline = time.monotonic() + self._duration
        while not self._stop_event.is_set() and time.monotonic() < deadline:
            try:
                self.hidden += _hide_empty_office_frames(self._host_hwnd)
            except Exception as exc:  # pragma: no cover - 纯增强
                _LOG.debug("抑制 Office 框架窗口失败：%s", exc)
                break
            self._stop_event.wait(self._interval)

    def stop(self, *, wait: bool = True) -> None:
        """请求停止；``wait=True`` 时最多等待 1 秒。"""
        self._stop_event.set()
        if wait and self.is_alive():
            self.join(1.0)


class _SessionWorker(QObject):
    """在 STA 线程里持有会话并执行全部 COM 调用。"""

    opened = Signal(int, str)
    closed = Signal(int)

    def __init__(self, service: Any) -> None:
        super().__init__()
        self._service = service
        self._session: Any = None
        self._com_initialized = False
        self._background_rgb = 0xFFFFFF
        self._text_rgb = 0x000000
        self._generation = 0

    # -- 线程内初始化 -------------------------------------------------------

    @Slot()
    def initialize(self) -> None:
        """在当前线程初始化 COM（幂等；失败只记日志）。"""
        if self._com_initialized:
            return
        try:
            ctypes.windll.ole32.CoInitializeEx(None, _COINIT_APARTMENTTHREADED)
        except (AttributeError, OSError) as exc:  # pragma: no cover - 非 Windows
            _LOG.debug("Office 预览线程 COM 初始化失败：%s", exc)
        self._com_initialized = True

    @Slot(int, int)
    def set_visuals(self, background_rgb: int, text_rgb: int) -> None:
        """记录主题色（后续 ``open`` 时下发；已打开则立即应用）。"""
        self._background_rgb = int(background_rgb)
        self._text_rgb = int(text_rgb)
        session = self._session
        if session is not None:
            try:
                session.apply_visuals(self._background_rgb, self._text_rgb)
            except Exception as exc:  # pragma: no cover - 配色是可选增强
                _LOG.debug("Office 预览配色下发失败：%s", exc)

    # -- 会话生命周期 -------------------------------------------------------

    @Slot(int, str, int, int, int, int, int)
    def open_session(
        self,
        token: int,
        path: str,
        hwnd: int,
        left: int,
        top: int,
        width: int,
        height: int,
    ) -> None:
        """创建处理器并渲染（阻塞只发生在本线程）。"""
        self.initialize()
        self._close_session()
        self._generation += 1
        generation = self._generation
        try:
            session = self._service.create_session()
            # 服务器进程可能已经把主框架铺到宿主正上方，先收掉再拉预览内容。
            _hide_empty_office_frames(int(hwnd))
            session.open(path, int(hwnd), (int(left), int(top), int(width), int(height)))
        except PreviewHandlerError as exc:
            _LOG.warning("Office 原生预览失败：%s", exc)
            self.opened.emit(token, str(exc))
            return
        except Exception as exc:  # pragma: no cover - 兜底避免线程崩溃
            _LOG.warning("Office 原生预览出现未预期错误：%s", exc)
            self.opened.emit(token, f"Office 预览组件异常：{exc}")
            return

        if generation != self._generation:  # 期间已被关闭
            try:
                session.close()
            except Exception:  # pragma: no cover
                pass
            return

        self._session = session
        try:
            session.apply_visuals(self._background_rgb, self._text_rgb)
            session.set_focus()
        except Exception as exc:  # pragma: no cover
            _LOG.debug("Office 预览初始化后置步骤失败：%s", exc)
        self._suppress_frames(int(hwnd), generation)
        self._schedule_refresh(int(hwnd), generation)
        self._await_surface(token, generation, time.monotonic() + 3.0)

    def _await_surface(self, token: int, generation: int, deadline: float) -> None:
        """等待有效文档子窗口响应首次尺寸通知，再允许视图取消裁剪。"""
        if generation != self._generation or self._session is None:
            return
        try:
            ready = self._session.refresh_surface() > 0
        except Exception:
            ready = False
        if ready:
            self.opened.emit(token, "")
        elif time.monotonic() >= deadline:
            self._close_session()
            self.opened.emit(token, "Office 文档窗口未就绪")
        else:
            QTimer.singleShot(60, lambda: self._await_surface(token, generation, deadline))

    @Slot(int, int, int, int)
    def resize_session(self, left: int, top: int, width: int, height: int) -> None:
        """更新处理器渲染区域（几何变化时投递）。"""
        session = self._session
        if session is None:
            return
        try:
            session.resize((int(left), int(top), int(width), int(height)))
        except Exception as exc:  # pragma: no cover
            _LOG.debug("更新 Office 预览区域失败：%s", exc)

    @Slot()
    def refresh_session(self) -> None:
        """补发一次承载窗口尺寸通知。"""
        session = self._session
        if session is None:
            return
        try:
            session.refresh_surface()
        except Exception as exc:  # pragma: no cover
            _LOG.debug("刷新 Office 预览承载窗口失败：%s", exc)

    @Slot()
    def focus_session(self) -> None:
        """把键盘焦点交给处理器。"""
        session = self._session
        if session is None:
            return
        try:
            session.set_focus()
        except Exception as exc:  # pragma: no cover
            _LOG.debug("Office 预览聚焦失败：%s", exc)

    @Slot(int)
    def dispatch_key(self, virtual_key: int) -> None:
        """转发一个虚拟键给处理器。"""
        session = self._session
        if session is None:
            return
        try:
            session.dispatch_key(int(virtual_key))
        except Exception as exc:  # pragma: no cover
            _LOG.debug("Office 预览按键转发失败：%s", exc)

    @Slot()
    def close_session(self) -> None:
        """关闭当前会话（幂等）。"""
        self._generation += 1
        self._close_session()
        self.closed.emit(self._generation)

    @Slot()
    def shutdown(self) -> None:
        """释放会话并结束本线程事件循环（由 ``quit`` 自行收尾）。"""
        self._generation += 1
        self._close_session()
        if self._com_initialized:
            self._com_initialized = False
            try:
                import ctypes
                ctypes.windll.ole32.CoUninitialize()
            except Exception:
                pass
        QThread.currentThread().quit()

    # -- 内部 ---------------------------------------------------------------

    def _close_session(self) -> None:
        session = self._session
        self._session = None
        if session is None:
            return
        try:
            session.close()
        except Exception as exc:  # pragma: no cover - 关闭失败不应中断线程
            _LOG.warning("关闭 Office 预览会话失败：%s", exc)

    def _schedule_refresh(self, hwnd: int, generation: int) -> None:
        """打开后分几个时间点补发 ``WM_SIZE`` 并抑制框架窗口。"""
        for delay in _REFRESH_DELAYS:
            QTimer.singleShot(delay, lambda g=generation: self._refresh_if_current(g))
        for delay in _SUPPRESS_DELAYS:
            QTimer.singleShot(delay, lambda: self._suppress_frames(hwnd, generation))

    def _refresh_if_current(self, generation: int) -> None:
        if generation != self._generation:
            return
        self.refresh_session()

    def _suppress_frames(self, hwnd: int, generation: int) -> None:
        """隐藏服务器进程的空壳主框架窗口（防整屏劫持/白闪）。"""
        if generation != self._generation:
            return
        try:
            hidden = _hide_empty_office_frames(int(hwnd))
        except Exception as exc:  # pragma: no cover - 纯增强，失败不影响预览
            _LOG.debug("隐藏 Office 服务器框架窗口失败：%s", exc)
            return
        if hidden:
            _LOG.debug("已隐藏 %d 个 Office 服务器框架窗口", hidden)


class OfficePreviewRunner(QObject):
    """把 :class:`_SessionWorker` 包装成 UI 线程可用的异步门面。

    Signals:
        opened: ``(token, error)``——``error`` 为空串表示成功。
        closed: ``(token,)``。
    """

    opened = Signal(int, str)
    closed = Signal(int)

    def __init__(self, service: Any, parent: Optional[QObject] = None) -> None:
        """创建线程与 worker 并启动事件循环。

        Args:
            service: 预览服务（需提供 ``create_session()``）。
            parent: 父对象（线程随父对象析构时一并回收）。
        """
        super().__init__(parent)
        self._thread = QThread(self)
        self._thread.setObjectName("office-preview-runner")
        self._worker = _SessionWorker(service)
        self._worker.moveToThread(self._thread)
        self._worker.opened.connect(self._on_worker_opened)
        self._worker.closed.connect(self.closed)
        self._started = False
        self._suppressor: Optional[_FrameSuppressor] = None
        self._thread.finished.connect(self._worker.deleteLater)
        _LIVE_RUNNERS.add(self)
        # 兜底：应用退出时若视图的 cleanup() 未被调用，也要停掉 STA 线程，
        # 否则 QThread 会在仍运行时被析构（Qt 打印 "Destroyed while running"）。
        application = QCoreApplication.instance()
        if application is not None:
            application.aboutToQuit.connect(self._on_about_to_quit)

    # -- 查询 ---------------------------------------------------------------

    @property
    def is_started(self) -> bool:
        """是否已经投递过会话（用于判断是否需要关闭）。"""
        return self._started

    # -- 命令（全部非阻塞） -------------------------------------------------

    def start(
        self,
        token: int,
        path: str,
        hwnd: int,
        rect: Tuple[int, int, int, int],
    ) -> int:
        """投递一次打开请求。

        Args:
            token: 调用方分配的请求令牌，会随 ``opened`` 信号原样回传。
            path: 文档绝对路径。
            hwnd: 宿主窗口句柄。
            rect: 设备像素矩形 ``(left, top, width, height)``。

        Returns:
            int: 原样返回 ``token``。
        """
        self._started = True
        self._ensure_thread()
        self._start_suppressor(int(hwnd))
        left, top, width, height = (int(value) for value in rect)
        QMetaObject.invokeMethod(
            self._worker,
            "open_session",
            Qt.ConnectionType.QueuedConnection,
            *self._arg(int, int(token)),
            *self._arg(str, str(path or "")),
            *self._arg(int, int(hwnd)),
            *self._arg(int, left),
            *self._arg(int, top),
            *self._arg(int, width),
            *self._arg(int, height),
        )
        return int(token)

    def resize(self, rect: Tuple[int, int, int, int]) -> None:
        """投递尺寸更新。"""
        if not self._started:
            return
        self._ensure_thread()
        left, top, width, height = (int(value) for value in rect)
        QMetaObject.invokeMethod(
            self._worker,
            "resize_session",
            Qt.ConnectionType.QueuedConnection,
            *self._arg(int, left),
            *self._arg(int, top),
            *self._arg(int, width),
            *self._arg(int, height),
        )

    def refresh(self) -> None:
        """投递一次承载窗口刷新。"""
        if not self._started:
            return
        self._ensure_thread()
        QMetaObject.invokeMethod(
            self._worker, "refresh_session", Qt.ConnectionType.QueuedConnection
        )

    def focus(self) -> None:
        """投递一次聚焦请求。"""
        if not self._started:
            return
        self._ensure_thread()
        QMetaObject.invokeMethod(
            self._worker, "focus_session", Qt.ConnectionType.QueuedConnection
        )

    def dispatch_key(self, virtual_key: int) -> None:
        """投递一次按键转发。"""
        if not self._started:
            return
        self._ensure_thread()
        QMetaObject.invokeMethod(
            self._worker,
            "dispatch_key",
            Qt.ConnectionType.QueuedConnection,
            *self._arg(int, int(virtual_key)),
        )

    def set_visuals(self, background_rgb: int, text_rgb: int) -> None:
        """投递主题色。"""
        self._ensure_thread()
        QMetaObject.invokeMethod(
            self._worker,
            "set_visuals",
            Qt.ConnectionType.QueuedConnection,
            *self._arg(int, int(background_rgb)),
            *self._arg(int, int(text_rgb)),
        )

    def close(self) -> None:
        """投递关闭请求（幂等），并异步停止白闪抑制线程（绝不在 UI 线程 join 阻塞）。"""
        self._stop_suppressor(wait=False)
        if not self._started:
            return
        self._started = False
        self._ensure_thread()
        QMetaObject.invokeMethod(
            self._worker, "close_session", Qt.ConnectionType.QueuedConnection
        )

    def shutdown(self, timeout_ms: int = 3000) -> None:
        """关闭会话并停止线程（只在视图销毁/应用退出时调用）。

        **不能阻塞等待**：``IPreviewHandler::Unload`` 会向宿主窗口发送同步消息，
        宿主窗口属于 UI 线程；若 UI 线程正阻塞等待本调用返回，就会互相死锁。
        因此这里只排队投递 ``shutdown``，然后一边处理事件一边等线程结束。
        """
        self._stop_suppressor()
        self._started = False
        if not self._thread.isRunning():
            _LIVE_RUNNERS.discard(self)
            return
        try:
            QMetaObject.invokeMethod(
                self._worker, "shutdown", Qt.ConnectionType.QueuedConnection
            )
        except RuntimeError:  # pragma: no cover - worker 已析构
            pass
        deadline = time.monotonic() + max(0.0, timeout_ms / 1000.0)
        while self._thread.isRunning() and time.monotonic() < deadline:
            QCoreApplication.processEvents()
            time.sleep(0.005)
        if self._thread.isRunning():  # pragma: no cover - 极端卡死
            _LOG.warning("Office 预览线程未在 %d ms 内退出", timeout_ms)
            self._thread.quit()
            self._thread.wait(500)
        _LIVE_RUNNERS.discard(self)

    # -- 内部 ---------------------------------------------------------------

    def _on_worker_opened(self, token: int, error: str) -> None:
        """打开完成（成功或失败）后立即停止白闪抑制线程，再向外转发 opened。"""
        self._stop_suppressor(wait=False)
        self.opened.emit(token, error)

    def _on_about_to_quit(self) -> None:
        """应用退出兜底：确保 STA 线程已停止。"""
        try:
            self.shutdown(1500)
        except Exception as exc:  # pragma: no cover - 退出阶段不再抛出
            _LOG.debug("退出阶段停止 Office 预览线程失败：%s", exc)

    def _ensure_thread(self) -> None:
        if not self._thread.isRunning():
            self._thread.start()

    def _start_suppressor(self, host_hwnd: int) -> None:
        """启动白闪抑制线程（已在运行则忽略）。"""
        suppressor = self._suppressor
        if suppressor is not None and suppressor.is_alive():
            return
        self._suppressor = _FrameSuppressor(int(host_hwnd))
        self._suppressor.start()

    def _stop_suppressor(self, *, wait: bool = True) -> None:
        suppressor = self._suppressor
        self._suppressor = None
        if suppressor is not None:
            if wait:
                suppressor.stop()
            else:
                try:
                    suppressor.stop(wait=False)
                except TypeError:
                    suppressor.stop()

    @staticmethod
    def _arg(type_: object, value: object) -> tuple:
        """构造 ``invokeMethod`` 需要的 ``QGenericArgument``。"""
        from PySide6.QtCore import Q_ARG

        return (Q_ARG(type_, value),)  # type: ignore[arg-type]
