# -*- coding: utf-8 -*-
"""通用设置页「Office 文档预览」行的暂存隔离与刷新行为。

验证：

* 默认 ``native``（Office 原生，排在最前），与 V2 默认树一致；
* 分段切换只写暂存（不落盘、不触达主窗口），并发出 ``staged_changed``；
* ``refresh_from_staging`` 能从暂存回填分段控件；
* 说明文字包含能力探测结果。
"""

from __future__ import annotations

import copy
from typing import Any, Iterator

import pytest
from PySide6.QtWidgets import QWidget

import sopeek.ui.layout.settings_layout as sl_mod
from sopeek.core.managers.settings_manager_v2 import DEFAULT_SETTINGS_V2
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache

pytestmark = pytest.mark.unit


@pytest.fixture
def cache() -> SettingsStagingCache:
    """基于默认树的全新暂存缓存。"""
    staging = SettingsStagingCache()
    staging.begin(copy.deepcopy(DEFAULT_SETTINGS_V2))
    return staging


@pytest.fixture
def page(qapp: Any, cache: SettingsStagingCache) -> Iterator[Any]:
    """离屏创建通用设置页。"""
    host = QWidget()
    host.resize(720, 720)
    widget = sl_mod.GeneralSettingsPage(host, staging_cache=cache)
    widget._test_host = host  # type: ignore[attr-defined]
    yield widget
    host.close()
    host.deleteLater()
    qapp.processEvents()


def test_default_mode_is_native(page: Any, cache: SettingsStagingCache) -> None:
    assert page._office_preview_mode == "native"
    assert page._office_preview_segmented.current_index == 0
    assert cache.get("general.office_preview_mode") == "native"
    assert page.OFFICE_PREVIEW_MODES == ("native", "pdf")
    assert page.OFFICE_PREVIEW_LABELS == ("Office 原生", "转换为 PDF")


def test_switching_writes_staging_only(
    page: Any, cache: SettingsStagingCache
) -> None:
    emitted: list[bool] = []
    page.staged_changed.connect(lambda: emitted.append(True))
    page._on_office_preview_changed(1)
    assert page._office_preview_mode == "pdf"
    assert cache.get("general.office_preview_mode") == "pdf"
    assert emitted == [True]


def test_switching_to_same_mode_does_not_emit(
    page: Any, cache: SettingsStagingCache
) -> None:
    emitted: list[bool] = []
    page.staged_changed.connect(lambda: emitted.append(True))
    page._on_office_preview_changed(0)
    assert emitted == []
    assert cache.get("general.office_preview_mode") == "native"


def test_out_of_range_index_is_ignored(
    page: Any, cache: SettingsStagingCache
) -> None:
    page._on_office_preview_changed(9)
    page._on_office_preview_changed(-1)
    assert page._office_preview_mode == "native"
    assert cache.get("general.office_preview_mode") == "native"


def test_refresh_from_staging_restores_pdf(
    page: Any, cache: SettingsStagingCache
) -> None:
    cache.set("general.office_preview_mode", "pdf")
    page.refresh_from_staging()
    assert page._office_preview_mode == "pdf"
    assert page._office_preview_segmented.current_index == 1


def test_refresh_from_staging_falls_back_on_invalid_value(
    page: Any, cache: SettingsStagingCache
) -> None:
    cache.set("general.office_preview_mode", "ole")
    page.refresh_from_staging()
    assert page._office_preview_mode == "native"
    assert page._office_preview_segmented.current_index == 0


def test_description_contains_availability_summary(
    qapp: Any,
    cache: SettingsStagingCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        sl_mod.office_native_preview_service,
        "availability_summary",
        lambda refresh=False: "检测到 Microsoft Office 原生预览组件，可直接渲染文档。",
    )
    host = QWidget()
    widget = sl_mod.GeneralSettingsPage(host, staging_cache=cache)
    try:
        text = widget._office_preview_description_text()
        assert "转换为 PDF" in text
        assert "Office 原生" in text
        assert "Microsoft Office" in text
    finally:
        widget.deleteLater()
        host.deleteLater()
        qapp.processEvents()


def test_description_tolerates_detection_failure(
    page: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    def _boom(refresh: bool = False) -> str:
        raise OSError("registry broken")

    monkeypatch.setattr(
        sl_mod.office_native_preview_service, "availability_summary", _boom
    )
    text = page._office_preview_description_text()
    assert "转换为 PDF" in text
    assert "Office 原生" in text
