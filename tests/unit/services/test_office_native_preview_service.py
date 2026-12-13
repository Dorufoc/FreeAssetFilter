# -*- coding: utf-8 -*-
"""Office 原生预览服务（能力探测/会话工厂）单元测试。

全部用例通过 monkeypatch 模拟注册表探测结果，不依赖本机是否安装 Office/WPS。
"""

from __future__ import annotations

import pytest

from sopeek.core.native.bridges import office_preview_handler as handler
from sopeek.services import office_native_preview_service as service

pytestmark = pytest.mark.unit


def _registration(
    *,
    available: bool = True,
    server_path: str = r"C:\Program Files\Microsoft Office\Root\Office16\WINWORD.EXE",
    name: str = "Microsoft Word previewer",
    reason: str = "",
    is_inproc: bool = False,
) -> handler.HandlerRegistration:
    """构造处理器注册记录。"""
    return handler.HandlerRegistration(
        suffix=".docx",
        clsid="{84F66100-FF7C-4fb4-B0C0-02CD7FB668FE}",
        server_path=server_path,
        display_name=name,
        is_inproc=is_inproc,
        available=available,
        reason=reason,
    )


@pytest.fixture(autouse=True)
def _clear_caches() -> None:
    """每个用例前后都清空缓存，避免跨用例污染。"""
    service.invalidate()
    yield
    service.invalidate()


def test_engine_detection_variants() -> None:
    assert service._engine_for(r"C:\WPS\wps.exe", "") == "WPS Office"
    assert service._engine_for("", "Kingsoft Preview") == "WPS Office"
    assert service._engine_for("", "WPS Office previewer") == "WPS Office"
    assert service._engine_for(r"C:\Office16\WINWORD.EXE", "") == "Microsoft Office"
    assert service._engine_for("", "Microsoft Excel previewer") == "Microsoft Office"
    assert service._engine_for("", "PowerPoint previewer") == "Microsoft Office"
    assert service._engine_for("shell32.dll", "") == "Windows Shell"
    assert service._engine_for("unknown-host", "unknown") == ""


def test_suffix_and_path_normalization() -> None:
    assert service._normalize_suffix("docx") == ".docx"
    assert service._normalize_suffix(".XLSX") == ".xlsx"
    assert service._normalize_suffix("  .PPT ") == ".ppt"
    assert service._normalize_suffix("") == ""
    assert service._suffix_of(r"C:\docs\报告.PPTX") == ".pptx"
    assert service._suffix_of("no-extension") == ""


def test_availability_marks_registered_handler_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)
    monkeypatch.setattr(
        handler, "resolve_handler", lambda suffix: _registration()
    )
    info = service.availability(".docx")
    assert info.available is True
    assert info.engine == "Microsoft Office"
    assert info.handler_name == "Microsoft Word previewer"
    assert info.suffix == ".docx"
    assert info.reason == ""


def test_availability_folds_errors_into_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)

    def _boom(suffix: str) -> handler.HandlerRegistration:
        raise OSError("registry broken")

    monkeypatch.setattr(handler, "resolve_handler", _boom)
    info = service.availability("xlsx")
    assert info.available is False
    assert info.reason == "探测预览组件失败"


def test_availability_caches_until_invalidated(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)
    calls: list[str] = []

    def _resolve(suffix: str) -> handler.HandlerRegistration:
        calls.append(suffix)
        return _registration()

    monkeypatch.setattr(handler, "resolve_handler", _resolve)
    service.availability(".docx")
    service.availability(".docx")
    assert calls == [".docx"]
    service.availability(".docx", refresh=True)
    assert calls == [".docx", ".docx"]


def test_availability_for_path_uses_extension(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)
    monkeypatch.setattr(
        handler, "resolve_handler", lambda suffix: _registration()
    )
    info = service.OfficeNativePreviewService().availability_for_path(
        r"D:\资料\季度汇报.pptx"
    )
    assert info.suffix == ".pptx"
    assert info.available is True


def test_availability_summary_when_available(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)
    monkeypatch.setattr(
        handler, "resolve_handler", lambda suffix: _registration()
    )
    summary = service.availability_summary()
    assert "Microsoft Office" in summary
    assert "可直接渲染文档" in summary


def test_availability_summary_when_unavailable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)
    monkeypatch.setattr(
        handler,
        "resolve_handler",
        lambda suffix: _registration(
            available=False, server_path="", reason="未注册 Office/WPS 预览组件"
        ),
    )
    summary = service.availability_summary()
    assert "未检测到可用的 Office 或 WPS 预览组件" in summary
    assert "回退为 PDF" in summary


def test_availability_summary_on_unsupported_platform(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: False)
    summary = service.availability_summary()
    assert summary == "当前系统不支持 Office 原生预览，将始终使用 PDF 转换预览。"


def test_create_session_returns_inactive_session() -> None:
    session = service.create_session()
    try:
        assert isinstance(session, handler.PreviewHandlerSession)
        assert session.is_active is False
    finally:
        session.close()


def test_facade_delegates_to_module_functions(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(service, "is_supported", lambda: True)
    monkeypatch.setattr(
        handler, "resolve_handler", lambda suffix: _registration()
    )
    facade = service.OfficeNativePreviewService()
    assert facade.is_supported() is True
    assert facade.availability("docx").available is True
    assert facade.availability_for_path("a.xlsx").suffix == ".xlsx"
    assert "Microsoft Office" in facade.availability_summary()
    session = facade.create_session()
    session.close()
    facade.invalidate()
