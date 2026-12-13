# -*- coding: utf-8 -*-
"""``OfficePreviewerLayout`` 预览方式（PDF 转换 / Office 原生）单元测试。

通过替身 worker 与 fake 能力探测，验证：

* 默认 ``native`` 方式，组件不可用时回退转换链路；
* ``native`` 且组件可用时切到原生视图、不可用时回退转换；
* 原生预览失败只回退一次（同文件不再重试原生，避免循环）；
* ``set_office_preview_mode`` 非法值归一到 ``native``，切换后重载当前文件。
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any, Optional

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QWidget

from sopeek.ui.layout.preview import office_previewer_layout as opl_mod

pytestmark = pytest.mark.unit


class _FakeWorker(QObject):
    """`OfficeConverterWorker` 替身：只记录启动次数，不发任何结果。"""

    converted = Signal(str)
    failed = Signal(str)
    failed_with_report = Signal(str, str)
    finished = Signal()

    instances: list["_FakeWorker"] = []

    def __init__(self, file_info: Optional[dict] = None) -> None:
        super().__init__()
        self.file_info = dict(file_info or {})
        self.started = 0
        self.cancelled = 0
        self.retired = 0
        _FakeWorker.instances.append(self)

    def start(self) -> None:  # noqa: D401 - 替身接口
        self.started += 1

    def isRunning(self) -> bool:  # noqa: N802 - 对齐 QThread 接口
        return False

    def request_cancel(self) -> None:
        self.cancelled += 1

    def retire(self) -> None:
        self.retired += 1

    def cleanup(self) -> None:
        pass


class _FakeNativeView(QObject):
    """`OfficeNativeView` 替身：记录 load 调用。"""

    failed = Signal(str)
    loaded = Signal()

    def __init__(self) -> None:
        super().__init__()
        self.loaded_paths: list[str] = []
        self.cleaned = 0

    def load(self, path: str) -> None:
        self.loaded_paths.append(path)

    def cleanup(self) -> None:
        self.cleaned += 1


@pytest.fixture(autouse=True)
def _reset_worker_instances() -> None:
    _FakeWorker.instances.clear()
    yield
    _FakeWorker.instances.clear()


@pytest.fixture
def previewer(qapp: Any, monkeypatch: pytest.MonkeyPatch) -> Any:
    """离屏创建 Office 预览器，并把 worker 换成替身。"""
    monkeypatch.setattr(opl_mod, "OfficeConverterWorker", _FakeWorker)
    host = QWidget()
    host.resize(640, 480)
    widget = opl_mod.OfficePreviewerLayout(host)
    widget._test_host = host  # type: ignore[attr-defined]
    yield widget
    widget.cleanup()


def _patch_availability(
    monkeypatch: pytest.MonkeyPatch, *, supported: bool, available: bool
) -> None:
    """替换服务层能力探测。"""
    monkeypatch.setattr(
        opl_mod.office_native_preview_service, "is_supported", lambda: supported
    )
    monkeypatch.setattr(
        opl_mod.office_native_preview_service,
        "availability",
        lambda suffix, refresh=False: SimpleNamespace(available=available),
    )


@pytest.fixture
def native_view(previewer: Any, monkeypatch: pytest.MonkeyPatch) -> _FakeNativeView:
    """把懒创建的原生视图换成替身。"""
    fake = _FakeNativeView()
    monkeypatch.setattr(previewer, "_ensure_native", lambda: fake)
    # 生产实现里 ``_ensure_native`` 会把视图存入 ``_native``；替身手动补上，
    # 以便 ``cleanup`` 能覆盖到原生视图的卸载分支。
    previewer._native = fake
    return fake


def test_default_mode_is_native_and_falls_back_without_handler(
    previewer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_availability(monkeypatch, supported=True, available=False)
    assert previewer.office_preview_mode == "native"
    previewer.set_file(r"D:\docs\a.docx")
    assert len(_FakeWorker.instances) == 1
    worker = _FakeWorker.instances[0]
    assert worker.started == 1
    assert worker.file_info["path"] == r"D:\docs\a.docx"
    assert worker.file_info["suffix"] == "docx"


def test_native_mode_without_handler_falls_back_to_conversion(
    previewer: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_availability(monkeypatch, supported=True, available=False)
    previewer.set_office_preview_mode("native")
    previewer.set_file(r"D:\docs\a.xlsx")
    assert len(_FakeWorker.instances) == 1
    assert _FakeWorker.instances[0].started == 1


def test_native_mode_with_handler_loads_native_view(
    previewer: Any,
    monkeypatch: pytest.MonkeyPatch,
    native_view: _FakeNativeView,
) -> None:
    _patch_availability(monkeypatch, supported=True, available=True)
    previewer.set_office_preview_mode("native")
    previewer.set_file(r"D:\docs\a.pptx")
    assert native_view.loaded_paths == [r"D:\docs\a.pptx"]
    assert _FakeWorker.instances == []
    assert previewer._native_loading_path == r"D:\docs\a.pptx"


def test_native_failure_falls_back_once(
    previewer: Any,
    monkeypatch: pytest.MonkeyPatch,
    native_view: _FakeNativeView,
) -> None:
    _patch_availability(monkeypatch, supported=True, available=True)
    previewer.set_office_preview_mode("native")
    previewer.set_file(r"D:\docs\a.docx")
    previewer._on_native_failed("组件初始化失败")
    assert previewer._file_force_pdf is True
    assert previewer._native_failed_path == r"D:\docs\a.docx"
    assert len(_FakeWorker.instances) == 1
    # 同一文件的第二次失败回调不再重复启动转换。
    previewer._on_native_failed("组件初始化失败")
    assert len(_FakeWorker.instances) == 1


def test_native_failure_for_other_file_is_ignored(
    previewer: Any,
    monkeypatch: pytest.MonkeyPatch,
    native_view: _FakeNativeView,
) -> None:
    _patch_availability(monkeypatch, supported=True, available=True)
    previewer.set_office_preview_mode("native")
    previewer.set_file(r"D:\docs\a.docx")
    previewer._native_loading_path = r"D:\docs\old.docx"
    previewer._on_native_failed("旧文件的迟到失败")
    assert _FakeWorker.instances == []
    assert previewer._file_force_pdf is False


def test_set_office_preview_mode_normalizes_and_reloads(
    previewer: Any,
    monkeypatch: pytest.MonkeyPatch,
    native_view: _FakeNativeView,
) -> None:
    _patch_availability(monkeypatch, supported=True, available=True)
    previewer.set_office_preview_mode("PDF ")
    assert previewer.office_preview_mode == "pdf"
    previewer.set_file(r"D:\docs\a.docx")
    assert len(_FakeWorker.instances) == 1

    previewer.set_office_preview_mode("NATIVE ")
    assert previewer.office_preview_mode == "native"
    # 切换方式后按新方式重载当前文件（原生可用 ⇒ 走原生分支）。
    assert native_view.loaded_paths == [r"D:\docs\a.docx"]

    # 非法值回退默认方式 native（已是 native ⇒ 幂等，不重复加载）。
    previewer.set_office_preview_mode("unknown")
    assert previewer.office_preview_mode == "native"
    assert native_view.loaded_paths == [r"D:\docs\a.docx"]


def test_loading_text_switches_with_mode(previewer: Any) -> None:
    previewer.set_office_preview_mode("pdf")
    assert previewer._loading_text() == "正在转换 Office 文档…"
    previewer.set_office_preview_mode("native")
    assert previewer._loading_text() == "正在使用 Office 组件加载…"


def test_cleanup_is_idempotent_and_releases_native(
    previewer: Any,
    monkeypatch: pytest.MonkeyPatch,
    native_view: _FakeNativeView,
) -> None:
    _patch_availability(monkeypatch, supported=True, available=True)
    previewer.set_office_preview_mode("native")
    previewer.set_file(r"D:\docs\a.docx")
    previewer.cleanup()
    previewer.cleanup()
    assert native_view.cleaned == 1
