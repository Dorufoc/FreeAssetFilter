# -*- coding: utf-8 -*-
"""``general.office_preview_mode`` 的设置默认值、持久化与非法值回退。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sopeek.core.managers.settings_manager_v2 import (
    DEFAULT_SETTINGS_V2,
    SettingsManagerV2,
)

pytestmark = pytest.mark.unit


@pytest.fixture()
def manager(tmp_path: Path) -> SettingsManagerV2:
    """隔离到临时文件的 V2 设置实例。"""
    return SettingsManagerV2(str(tmp_path / "settings_v2.json"))


def test_default_value_is_native() -> None:
    assert DEFAULT_SETTINGS_V2["general"]["office_preview_mode"] == "native"


def test_get_returns_default_when_missing(manager: SettingsManagerV2) -> None:
    manager.load()
    assert manager.get("general.office_preview_mode") == "native"


def test_pdf_mode_round_trips_through_disk(manager: SettingsManagerV2) -> None:
    manager.load()
    assert manager.set("general.office_preview_mode", "pdf") is True
    manager.save()

    reloaded = SettingsManagerV2(manager.file_path)
    data = reloaded.load()
    assert data["general"]["office_preview_mode"] == "pdf"

    on_disk = json.loads(Path(manager.file_path).read_text(encoding="utf-8"))
    assert on_disk["general"]["office_preview_mode"] == "pdf"


def test_invalid_mode_falls_back_to_native_on_load(tmp_path: Path) -> None:
    path = tmp_path / "settings_v2.json"
    path.write_text(
        json.dumps({"version": 2, "general": {"office_preview_mode": "ole"}}),
        encoding="utf-8",
    )
    manager = SettingsManagerV2(str(path))
    data = manager.load()
    assert data["general"]["office_preview_mode"] == "native"


def test_legacy_file_without_key_gains_default(tmp_path: Path) -> None:
    path = tmp_path / "settings_v2.json"
    path.write_text(
        json.dumps({"version": 2, "general": {"layout_mode": "classic"}}),
        encoding="utf-8",
    )
    manager = SettingsManagerV2(str(path))
    data = manager.load()
    assert data["general"]["office_preview_mode"] == "native"
    # 既有键必须保留（合并不得整段丢弃 general）。
    assert data["general"]["layout_mode"] == "classic"
