# -*- coding: utf-8 -*-
"""通用设置页「视频静帧信息栏偏好」暂存隔离与提交落盘测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2
from sopeek.ui.layout.settings_layout import GeneralSettingsPage
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache

pytestmark = pytest.mark.unit


def test_settings_manager_v2_merges_video_frame_defaults_and_validates(tmp_path: Path) -> None:
    cfg = tmp_path / "settings_v2.json"
    cfg.write_text(
        '{"general": {"video_frame_pref_mode": "invalid", '
        '"video_frame_last_prefs": {"show_info_bar": false, "unchecked_keys": ["location", 123]}}}',
        encoding="utf-8",
    )
    mgr = SettingsManagerV2(file_path=str(cfg))
    data = mgr.load()
    assert data["general"]["video_frame_pref_mode"] == "remember"
    assert data["general"]["video_frame_last_prefs"] == {
        "show_info_bar": False,
        "unchecked_keys": ["location"],
    }


def test_general_settings_video_frame_pref_uses_staging_only(qapp, tmp_path: Path, monkeypatch) -> None:
    cfg = tmp_path / "settings_v2.json"
    mgr = SettingsManagerV2(file_path=str(cfg))
    snapshot = mgr.load()
    cache = SettingsStagingCache()
    cache.begin(snapshot)

    page = GeneralSettingsPage(staging_cache=cache)
    page.refresh_from_staging()
    assert page._video_frame_pref_mode == "remember"
    assert page._video_frame_pref_segmented.current_index == 0

    # 切换至「每次重置」：仅写入暂存缓存，不触碰 V2
    page._video_frame_pref_segmented.set_current_index(1, animate=False)
    assert cache.get("general.video_frame_pref_mode") == "reset"
    assert mgr.get("general.video_frame_pref_mode") == "remember"

    # 模拟取消：discard + refresh_from_staging 恢复原值
    cache.discard()
    page.refresh_from_staging()
    assert page._video_frame_pref_mode == "remember"
    assert page._video_frame_pref_segmented.current_index == 0
    page.deleteLater()
