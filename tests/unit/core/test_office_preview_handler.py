# -*- coding: utf-8 -*-
"""Office 预览处理器 COM 桥单元测试（不依赖本机 Office）。

覆盖：

* ProgID/CLSID 注册表解析与兜底（``ShellEx`` → 已知 CLSID 表）；
* 命令行拆分、后缀归一化；
* ``PreviewHandlerError`` 的 HRESULT 文本；
* ``PreviewHandlerSession`` 未打开时的幂等行为。
"""

from __future__ import annotations

from typing import Any

import pytest

from sopeek.core.native.bridges import office_preview_handler as handler

pytestmark = pytest.mark.unit


def _fake_registration(**overrides: Any) -> handler.HandlerRegistration:
    """构造一个可用的处理器注册记录（供 monkeypatch 返回）。"""
    values: dict[str, Any] = {
        "suffix": ".docx",
        "clsid": "{84F66100-FF7C-4fb4-B0C0-02CD7FB668FE}",
        "server_path": r"C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE",
        "display_name": "Microsoft Word previewer",
        "is_inproc": False,
        "available": True,
        "reason": "",
    }
    values.update(overrides)
    return handler.HandlerRegistration(**values)


def test_split_executable_handles_quotes_and_arguments() -> None:
    assert (
        handler._split_executable('"C:\\Program Files\\App\\app.exe" /Embedding')
        == "C:\\Program Files\\App\\app.exe"
    )
    assert handler._split_executable("C:\\App\\app.exe -regserver") == (
        "C:\\App\\app.exe"
    )
    assert handler._split_executable("  ") == ""


def test_normalize_suffix_variants() -> None:
    assert handler._normalize_suffix("DOCX") == ".docx"
    assert handler._normalize_suffix(".xlsx") == ".xlsx"
    assert handler._normalize_suffix("  .ppt ") == ".ppt"
    assert handler._normalize_suffix("") == ""


def test_resolve_handler_unknown_suffix_is_unavailable() -> None:
    handler._clear_cache()
    registration = handler.resolve_handler(".spkftest")
    assert registration.available is False
    assert registration.suffix == ".spkftest"


def test_resolve_handler_uses_shellex_clsid(monkeypatch: pytest.MonkeyPatch) -> None:
    registered = _fake_registration()
    monkeypatch.setattr(
        handler, "_read_shell_ex_clsid", lambda suffix: registered.clsid
    )
    monkeypatch.setattr(
        handler, "_registration_for_clsid", lambda suffix, clsid: registered
    )
    handler._clear_cache()
    try:
        result = handler.resolve_handler("docx")
    finally:
        handler._clear_cache()
    assert result is registered
    assert result.available is True


def test_resolve_handler_falls_back_to_known_clsid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    registered = _fake_registration(suffix=".xlsx")
    calls: list[str] = []

    monkeypatch.setattr(handler, "_read_shell_ex_clsid", lambda suffix: None)
    monkeypatch.setattr(
        handler,
        "_read_registry_string",
        lambda path: "present" if path.endswith(handler._KNOWN_CLSIDS[".xlsx"]) else None,
    )

    def _registration(suffix: str, clsid: str) -> handler.HandlerRegistration:
        calls.append(clsid)
        return registered

    monkeypatch.setattr(handler, "_registration_for_clsid", _registration)
    handler._clear_cache()
    try:
        result = handler.resolve_handler(".xlsx")
    finally:
        handler._clear_cache()
    assert result is registered
    assert calls == [handler._KNOWN_CLSIDS[".xlsx"]]


def test_resolve_handler_skips_known_clsid_when_not_registered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(handler, "_read_shell_ex_clsid", lambda suffix: None)
    monkeypatch.setattr(handler, "_read_registry_string", lambda path: None)
    handler._clear_cache()
    try:
        result = handler.resolve_handler(".pptx")
    finally:
        handler._clear_cache()
    assert result.available is False
    assert result.reason


def test_handler_error_message_contains_stage_and_hresult() -> None:
    error = handler.PreviewHandlerError(
        "dopreview", -2147467259, "预览组件返回失败", "detail"
    )
    text = str(error)
    assert "dopreview" in text
    assert "0x80004005" in text
    assert "detail" in text
    assert error.stage == "dopreview"
    assert error.hresult == -2147467259


def test_session_inactive_and_close_idempotent() -> None:
    session = handler.PreviewHandlerSession()
    assert session.is_active is False
    # 未打开时关闭必须安全且可重复调用。
    session.close()
    session.close()
    assert session.is_active is False


def test_session_resize_and_keys_without_open_are_noops() -> None:
    session = handler.PreviewHandlerSession()
    session.resize((0, 0, 10, 10))
    assert session.set_focus() is False
    assert session.focused_window() == 0
    assert session.dispatch_key(0x28) is False
    assert session.apply_visuals(0xFFFFFF, 0x000000) is False
    # 未打开时刷新承载窗口也必须安全（返回 0 而非抛异常）。
    assert session.refresh_surface() == 0


class _FakeUser32:
    """记录 ``SendMessageW`` 的最小 user32 替身。"""

    def __init__(self) -> None:
        self.messages: list[tuple[int, int, int, int]] = []

    def SendMessageW(self, hwnd: Any, message: int, wparam: int, lparam: int) -> int:
        self.messages.append((int(hwnd.value or 0), message, wparam, lparam))
        return 0


def test_refresh_surface_sends_wm_size_to_foreign_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeUser32()
    monkeypatch.setattr(handler, "_user32", fake)
    monkeypatch.setattr(handler, "_foreign_child_windows", lambda hwnd: [11, 12])
    monkeypatch.setattr(handler, "_is_window_visible", lambda hwnd: True)
    monkeypatch.setattr(handler, "_child_client_size", lambda hwnd: (100, 50))

    session = handler.PreviewHandlerSession()
    session._active = True
    session._hwnd = 4242

    assert session.refresh_surface() == 2
    assert [row[0] for row in fake.messages] == [11, 12]
    for _hwnd, message, wparam, lparam in fake.messages:
        assert message == handler.WM_SIZE
        assert wparam == handler.SIZE_RESTORED
        # MAKELONG(cx=100, cy=50)
        assert lparam == (50 << 16) | 100


def test_refresh_surface_skips_invisible_children(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeUser32()
    monkeypatch.setattr(handler, "_user32", fake)
    monkeypatch.setattr(handler, "_foreign_child_windows", lambda hwnd: [7, 8])
    monkeypatch.setattr(handler, "_is_window_visible", lambda hwnd: hwnd == 8)
    monkeypatch.setattr(handler, "_child_client_size", lambda hwnd: (0, 0) if hwnd == 7 else (20, 10))

    session = handler.PreviewHandlerSession()
    session._active = True
    session._hwnd = 99

    # 7 不可见被跳过，只有 8 收到通知。
    assert session.refresh_surface() == 1
    # 客户区为 0 的可见窗口同样跳过。
    monkeypatch.setattr(handler, "_is_window_visible", lambda hwnd: True)
    assert session.refresh_surface() == 1


def test_foreign_child_windows_filters_parent_and_owner_pid(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def _value(handle: Any) -> int:
        if isinstance(handle, int):
            return handle
        return int(getattr(handle, "value", 0) or 0)

    class _User32:
        def __init__(self) -> None:
            self.parents = {1: 500, 2: 501, 3: 500}
            self.owners = {1: 999, 2: 999, 3: 7}

        def EnumChildWindows(self, host: Any, callback: Any, lparam: int) -> int:
            for hwnd in (1, 2, 3):
                callback(hwnd, lparam)
            return 1

        def GetParent(self, hwnd: Any) -> int:
            return self.parents[_value(hwnd)]

        def GetWindowThreadProcessId(self, hwnd: Any, out: Any) -> int:
            out._obj.value = self.owners[_value(hwnd)]
            return 1

    monkeypatch.setattr(handler, "_user32", _User32())
    monkeypatch.setattr(handler, "_kernel32", None)
    monkeypatch.setattr(handler, "_own_process_id", lambda: 7)

    assert handler._foreign_child_windows(500) == [1]


def test_hide_frames_overlapping_host_uses_geometry_and_titles(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """压住宿主大半面积的空壳 Office 窗口被隐藏，带标题与文档窗口不动。"""

    hidden_windows: list[int] = []

    class _User32:
        def EnumWindows(self, callback: Any, lparam: int) -> int:
            for hwnd in (1, 2, 3, 4):
                callback(hwnd, lparam)
            return 1

        def IsWindowVisible(self, hwnd: Any) -> bool:
            return True

        def ShowWindow(self, hwnd: Any, command: int) -> int:
            hidden_windows.append(int(getattr(hwnd, "value", hwnd)))
            return 1

    rects = {
        1: (0, 0, 900, 700),
        2: (0, 0, 900, 700),
        3: (0, 0, 100, 100),
        4: (0, 0, 900, 700),
        100: (0, 0, 1000, 800),
    }
    titles = {1: "Word", 2: "a.docx - Word", 3: "", 4: ""}
    classes = {1: "OpusApp", 2: "OpusApp", 3: "OpusApp", 4: "_WwB"}

    monkeypatch.setattr(handler, "_user32", _User32())
    monkeypatch.setattr(handler, "window_rect", lambda hwnd: rects[int(hwnd)])
    monkeypatch.setattr(handler, "window_title", lambda hwnd: titles[int(hwnd)])
    monkeypatch.setattr(handler, "window_class_name", lambda hwnd: classes[int(hwnd)])
    monkeypatch.setattr(handler, "is_office_process_window", lambda hwnd: True)

    assert handler.hide_frames_overlapping_host(100) == 1
    assert hidden_windows == [1]
