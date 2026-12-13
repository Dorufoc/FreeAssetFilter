# -*- coding: utf-8 -*-
"""``OfficeNativeView`` 宿主视图单元测试（不启动真实 Office、不建线程）。

覆盖：不支持平台时的失败信号、成功路径的会话创建与矩形下发、
卸载幂等、按键映射与主题色换算。会话运行器用同步假实现替换，
因此所有断言都是确定性的。
"""

from __future__ import annotations

from typing import Any, List, Optional, Tuple

import pytest
from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtGui import QColor, QKeyEvent
from PySide6.QtWidgets import QWidget

from sopeek.core.native.bridges.office_preview_handler import PreviewHandlerError
from sopeek.ui.layout.preview import office_native_view as view_mod

pytestmark = pytest.mark.unit


def test_first_preview_keeps_outer_widgets_non_native(qapp: Any) -> None:
    """首次显示原生预览时，整窗大小的父控件不应创建 HWND。"""
    host = QWidget()
    panel = QWidget(host)
    panel.setGeometry(host.rect())
    host.show()
    qapp.processEvents()
    assert not panel.internalWinId()
    # 与 MainWindow 一致，防止 Qt 自动将同级控件原生化。
    flag = Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings
    previous = qapp.testAttribute(flag)
    qapp.setAttribute(flag, True)
    view = view_mod.OfficeNativeView(panel)
    try:
        view.show()
        view._set_loading_visible(True)
        qapp.processEvents()
        assert view._surface.internalWinId()
        assert view._overlay.isVisible()
        assert not view._overlay.internalWinId()
        assert not view._surface.mask().intersects(view._surface.rect())
        assert not view._surface.mask().isEmpty()
        view._set_loading_visible(False)
        assert view._surface.mask().isEmpty()
        assert not panel.internalWinId()
        assert not view.internalWinId()
    finally:
        view.cleanup()
        host.close()
        host.deleteLater()
        qapp.setAttribute(flag, previous)


class _FakeSession:
    """记录调用参数的假处理器会话。"""

    def __init__(self) -> None:
        self.open_calls: List[Tuple[str, int, Tuple[int, int, int, int]]] = []
        self.visuals_calls: List[Tuple[int, int]] = []
        self.focus_calls: int = 0
        self.resize_calls: List[Tuple[int, int, int, int]] = []
        self.refresh_calls: int = 0
        self.key_calls: List[int] = []
        self.closed: int = 0

    def open(self, path: str, parent_hwnd: int, rect: Tuple[int, int, int, int]) -> None:
        self.open_calls.append((path, parent_hwnd, rect))

    def apply_visuals(self, background_rgb: int, text_rgb: int) -> bool:
        self.visuals_calls.append((background_rgb, text_rgb))
        return True

    def set_focus(self) -> bool:
        self.focus_calls += 1
        return True

    def resize(self, rect: Tuple[int, int, int, int]) -> None:
        self.resize_calls.append(rect)

    def refresh_surface(self) -> int:
        self.refresh_calls += 1
        return 0

    def dispatch_key(self, virtual_key: int, scancode: int = 0) -> bool:
        self.key_calls.append(virtual_key)
        return True

    def close(self) -> None:
        self.closed += 1


class _FakeService:
    """可注入的假预览服务。"""

    def __init__(
        self,
        *,
        supported: bool = True,
        session: Optional[_FakeSession] = None,
        error: Optional[Exception] = None,
    ) -> None:
        self.supported = supported
        self.session = session or _FakeSession()
        self.error = error
        self.created = 0

    def is_supported(self) -> bool:
        return self.supported

    def create_session(self) -> _FakeSession:
        self.created += 1
        if self.error is not None:
            raise self.error
        return self.session


class _FakeRunner(QObject):
    """同步执行的假运行器：``start`` 内部直接完成会话并回传结果。"""

    opened = Signal(int, str)

    def __init__(self, service: _FakeService, parent: Optional[QObject] = None) -> None:
        super().__init__(parent)
        self.service = service
        self.start_calls: List[Tuple[int, str, int, Tuple[int, int, int, int]]] = []
        self.resize_calls: List[Tuple[int, int, int, int]] = []
        self.refresh_calls: int = 0
        self.focus_calls: int = 0
        self.key_calls: List[int] = []
        self.visuals_calls: List[Tuple[int, int]] = []
        self.close_calls: int = 0
        self.shutdown_calls: int = 0
        self._session: Optional[_FakeSession] = None
        self._started: bool = False

    def start(
        self, token: int, path: str, hwnd: int, rect: Tuple[int, int, int, int]
    ) -> int:
        self._started = True
        self.start_calls.append((token, path, hwnd, rect))
        try:
            session = self.service.create_session()
            session.open(path, hwnd, rect)
        except PreviewHandlerError as exc:
            self.opened.emit(token, str(exc))
            return token
        self._session = session
        session.apply_visuals(0, 0)
        session.set_focus()
        self.opened.emit(token, "")
        return token

    def resize(self, rect: Tuple[int, int, int, int]) -> None:
        self.resize_calls.append(rect)
        if self._session is not None:
            self._session.resize(rect)

    def refresh(self) -> None:
        self.refresh_calls += 1
        if self._session is not None:
            self._session.refresh_surface()

    def focus(self) -> None:
        self.focus_calls += 1
        if self._session is not None:
            self._session.set_focus()

    def dispatch_key(self, virtual_key: int) -> None:
        self.key_calls.append(virtual_key)
        if self._session is not None:
            self._session.dispatch_key(virtual_key)

    def set_visuals(self, background_rgb: int, text_rgb: int) -> None:
        self.visuals_calls.append((background_rgb, text_rgb))
        if self._session is not None:
            self._session.apply_visuals(background_rgb, text_rgb)

    def close(self) -> None:
        if not self._started:
            return
        self._started = False
        self.close_calls += 1
        if self._session is not None:
            self._session.close()

    def shutdown(self, timeout_ms: int = 3000) -> None:
        self.shutdown_calls += 1
        self.close()


def _make_view(
    qapp: Any, service: Any, runner_box: Optional[List[_FakeRunner]] = None
) -> view_mod.OfficeNativeView:
    """创建视图并给 surface 一个可用尺寸（离屏环境不依赖布局）。"""

    def _factory(svc: Any, parent: Optional[QObject] = None) -> _FakeRunner:
        runner = _FakeRunner(svc, parent)
        if runner_box is not None:
            runner_box.append(runner)
        return runner

    host = QWidget()
    host.resize(640, 480)
    view = view_mod.OfficeNativeView(host, service=service, runner_factory=_factory)
    # 保持宿主引用，避免 Python 侧回收导致 C++ 子对象被销毁。
    view._test_host = host  # type: ignore[attr-defined]
    view.resize(640, 440)
    view._surface.resize(640, 440)
    qapp.processEvents()
    return view


def _start(view: view_mod.OfficeNativeView, path: str) -> None:
    """手工走一遍 ``load`` 的会话启动（绕开 0ms 定时器）。"""
    view._generation += 1
    view._path = path
    view._start_session(view._generation)


def test_old_completion_cannot_reveal_next_document(qapp: Any) -> None:
    """切换文件后旧请求不能提前撤掉裁剪。"""
    view = _make_view(qapp, _FakeService())
    runner = view._ensure_runner()
    runner.blockSignals(True)
    try:
        view.load('first.docx')
        qapp.processEvents()
        first = view._pending_token
        view.load('second.docx')
        qapp.processEvents()
        view._on_runner_opened(first, '')
        assert not view.is_active
        assert not view._surface.mask().isEmpty()
    finally:
        view.cleanup()


def test_unsupported_platform_emits_failure(qapp: Any) -> None:
    service = _FakeService(supported=False)
    view = _make_view(qapp, service)
    failures: List[str] = []
    view.failed.connect(failures.append)
    _start(view, r"D:\docs\a.docx")
    assert failures == ["当前系统不支持 Office 原生预览"]
    assert view.is_active is False
    assert view._stack.currentWidget() is view._error_page
    assert service.created == 0
    assert view._runner is None


def test_success_path_creates_session_and_shows_surface(qapp: Any) -> None:
    session = _FakeSession()
    service = _FakeService(session=session)
    runners: List[_FakeRunner] = []
    view = _make_view(qapp, service, runners)
    loaded: List[bool] = []
    view.loaded.connect(lambda: loaded.append(True))
    _start(view, r"D:\docs\a.xlsx")

    assert loaded == [True]
    assert view.is_active is True
    assert view.current_path == r"D:\docs\a.xlsx"
    assert view._stack.currentWidget() is view._surface
    # 加载覆盖层在 loaded 之后收起。
    assert view._overlay.isVisible() is False
    assert len(session.open_calls) == 1
    path, hwnd, rect = session.open_calls[0]
    assert path == r"D:\docs\a.xlsx"
    assert isinstance(hwnd, int) and hwnd != 0
    assert rect[0] == 0 and rect[1] == 0
    assert rect[2] >= 640 and rect[3] >= 440
    assert session.visuals_calls
    assert session.focus_calls == 1
    # 打开成功后视图会再请求一次承载窗口刷新。
    assert runners and runners[0].refresh_calls == 1


def test_handler_error_emits_failure(qapp: Any) -> None:
    session = _FakeSession()
    service = _FakeService(
        session=session,
        error=PreviewHandlerError("dopreview", -2147467259, "预览组件返回失败"),
    )
    view = _make_view(qapp, service)
    failures: List[str] = []
    view.failed.connect(failures.append)
    _start(view, r"D:\docs\a.pptx")
    assert len(failures) == 1
    assert "0x80004005" in failures[0]
    assert view.is_active is False
    assert view._stack.currentWidget() is view._error_page


def test_stale_opened_signal_is_ignored(qapp: Any) -> None:
    service = _FakeService()
    runners: List[_FakeRunner] = []
    view = _make_view(qapp, service, runners)
    _start(view, r"D:\docs\a.docx")
    failures: List[str] = []
    view.failed.connect(failures.append)
    view.unload()
    runners[0].opened.emit(999, "迟到的失败")
    assert failures == []
    assert view.is_active is False


def test_unload_closes_session_and_is_idempotent(qapp: Any) -> None:
    session = _FakeSession()
    runners: List[_FakeRunner] = []
    view = _make_view(qapp, _FakeService(session=session), runners)
    _start(view, r"D:\docs\a.docx")
    assert session.closed == 0
    view.unload()
    assert session.closed == 1
    assert view.is_active is False
    # 卸载后只剩宿主页（覆盖层可再次盖上来等下一次加载）。
    assert view._stack.currentWidget() is view._surface
    view.unload()
    assert session.closed == 1


def test_cleanup_clears_path_and_shuts_runner_down(qapp: Any) -> None:
    runners: List[_FakeRunner] = []
    view = _make_view(qapp, _FakeService(), runners)
    _start(view, r"D:\docs\a.docx")
    generation = view._generation
    view.cleanup()
    assert view.current_path == ""
    assert view._generation > generation
    assert view.is_active is False
    assert runners[0].shutdown_calls == 1
    assert view._runner is None


def test_resize_updates_session_rect(qapp: Any) -> None:
    session = _FakeSession()
    view = _make_view(qapp, _FakeService(session=session))
    _start(view, r"D:\docs\a.docx")
    session.resize_calls.clear()
    view._surface.resize(320, 200)
    view._sync_rect()
    assert session.resize_calls
    rect = session.resize_calls[-1]
    assert rect[2] >= 320 and rect[3] >= 200


def test_mouse_press_and_key_press_forward_to_runner(qapp: Any) -> None:
    session = _FakeSession()
    runners: List[_FakeRunner] = []
    view = _make_view(qapp, _FakeService(session=session), runners)
    _start(view, r"D:\docs\a.docx")
    view.keyPressEvent(
        QKeyEvent(
            QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier
        )
    )
    assert runners[0].key_calls == [0x28]
    assert session.key_calls == [0x28]


def test_key_mapping_and_color_helpers() -> None:
    down = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_Down, Qt.KeyboardModifier.NoModifier
    )
    assert view_mod._key_to_vk(down) == 0x28
    letter = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_A, Qt.KeyboardModifier.NoModifier, "a"
    )
    assert view_mod._key_to_vk(letter) == ord("A")
    unknown = QKeyEvent(
        QKeyEvent.Type.KeyPress, Qt.Key.Key_F13, Qt.KeyboardModifier.NoModifier
    )
    assert view_mod._key_to_vk(unknown) == 0
    assert view_mod._rgb_int(QColor(0x12, 0x34, 0x56)) == 0x123456


def test_set_theme_colors_forwards_to_active_session(qapp: Any) -> None:
    session = _FakeSession()
    runners: List[_FakeRunner] = []
    view = _make_view(qapp, _FakeService(session=session), runners)
    _start(view, r"D:\docs\a.docx")
    session.visuals_calls.clear()
    view.set_theme_colors(QColor(1, 2, 3), QColor(4, 5, 6))
    assert session.visuals_calls == [(0x010203, 0x040506)]
    assert runners[0].visuals_calls[-1] == (0x010203, 0x040506)
