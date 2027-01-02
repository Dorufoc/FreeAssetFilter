# -*- coding: utf-8 -*-
"""通用设置页「界面布局」分段名称、顺序、默认项与暂存隔离测试。"""

from __future__ import annotations

from pathlib import Path

import pytest

from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2
from sopeek.ui.layout.settings_layout import GeneralSettingsPage
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache

pytestmark = pytest.mark.unit


def test_general_settings_layout_mode_labels_order_and_default(
    qapp, tmp_path: Path
) -> None:
    cfg = tmp_path / "settings_v2.json"
    mgr = SettingsManagerV2(file_path=str(cfg))
    cache = SettingsStagingCache()
    cache.begin(mgr.load())

    page = GeneralSettingsPage(staging_cache=cache)
    try:
        assert page.LAYOUT_MODES == ("workspace", "classic")
        assert page.LAYOUT_LABELS == ("预览优先", "筛选优先")
        assert page.LAYOUT_INDEX == {"workspace": 0, "classic": 1}

        seg = page._layout_segmented
        assert seg is not None
        assert [item["label"] for item in seg._segments] == [
            "预览优先",
            "筛选优先",
        ]
        assert page._layout_mode == "workspace"
        assert seg.current_index == 0
        assert (
            page._layout_row.desc_label.text()
            == "预览优先，文件储存与文件信息位于预览区下方。"
        )

        # 切换到「筛选优先」（index=1）：仅写入暂存缓存，不触碰 V2
        seg.set_current_index(1, animate=False)
        assert page._layout_mode == "classic"
        assert cache.get("general.layout_mode") == "classic"
        assert mgr.get("general.layout_mode") == "workspace"
        assert (
            page._layout_row.desc_label.text()
            == "三栏并列，信息面板位于预览区下方。"
        )

        # 取消：discard + refresh_from_staging 恢复默认「预览优先」（index=0）
        cache.discard()
        page.refresh_from_staging()
        assert page._layout_mode == "workspace"
        assert seg.current_index == 0

        # 非法值回退到默认「预览优先」（index=0）
        cache.begin({"general": {"layout_mode": "invalid"}})
        page.refresh_from_staging()
        assert page._layout_mode == "workspace"
        assert seg.current_index == 0
    finally:
        page.deleteLater()
