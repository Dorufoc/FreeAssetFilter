# -*- coding: utf-8 -*-
"""外观设置「缩略图类型角标」暂存隔离、默认值合并与委托开关测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
from PySide6.QtCore import QRect, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

from sopeek.core.managers.settings_manager_v2 import (
    DEFAULT_SETTINGS_V2,
    SettingsManagerV2,
)
from sopeek.ui.components.file_card_delegate import (
    FileCardDelegate,
    _ROW_KEY_HOVER_PROGRESS_INDEX,
)
from sopeek.ui.layout.settings_layout import AppearanceSettingsPage, SettingsLayout
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache

pytestmark = pytest.mark.unit


class _FakeIndex:
    """只需 ``row()`` 的模型索引替身。"""

    def __init__(self, row: int = 0) -> None:
        self._row = row

    def row(self) -> int:
        return self._row


def _has_badge_pink(image: QImage) -> bool:
    for y in range(image.height()):
        for x in range(image.width()):
            c = image.pixelColor(x, y)
            if c.red() > 200 and c.green() < 100 and c.blue() > 100:
                return True
    return False


def test_settings_manager_v2_thumbnail_badge_defaults_and_validation(
    tmp_path: Path,
) -> None:
    """默认开启；旧配置缺键或非法类型回退 True；False 可正常持久化。"""
    assert DEFAULT_SETTINGS_V2["appearance"]["show_thumbnail_type_badge"] is True

    # 旧配置缺键
    cfg_missing = tmp_path / "missing.json"
    cfg_missing.write_text('{"appearance": {"theme": "dark"}}', encoding="utf-8")
    mgr_missing = SettingsManagerV2(file_path=str(cfg_missing))
    assert mgr_missing.load()["appearance"]["show_thumbnail_type_badge"] is True

    # 非法非布尔值
    cfg_bad = tmp_path / "bad.json"
    cfg_bad.write_text(
        '{"appearance": {"show_thumbnail_type_badge": "no"}}', encoding="utf-8"
    )
    mgr_bad = SettingsManagerV2(file_path=str(cfg_bad))
    assert mgr_bad.load()["appearance"]["show_thumbnail_type_badge"] is True

    # False 正常持久化
    cfg_false = tmp_path / "false.json"
    mgr_false = SettingsManagerV2(file_path=str(cfg_false))
    mgr_false.load()
    mgr_false.set("appearance.show_thumbnail_type_badge", False)
    mgr_false.save()
    mgr_reload = SettingsManagerV2(file_path=str(cfg_false))
    assert mgr_reload.load()["appearance"]["show_thumbnail_type_badge"] is False


def test_appearance_settings_thumbnail_badge_uses_staging_and_reverts(
    qapp: Any,
    tmp_path: Path,
) -> None:
    """开关默认开启，切换仅写暂存，取消后恢复；且属于外观自动保存键。"""
    assert SettingsLayout._is_appearance_key("appearance.show_thumbnail_type_badge")

    cfg = tmp_path / "settings_v2.json"
    mgr = SettingsManagerV2(file_path=str(cfg))
    snapshot = mgr.load()
    cache = SettingsStagingCache()
    cache.begin(snapshot)

    page = AppearanceSettingsPage(staging_cache=cache)
    try:
        assert page._thumbnail_badge_toggle is not None
        assert page._show_thumbnail_type_badge is True
        assert page._thumbnail_badge_toggle.checked is True

        emitted: list[int] = []
        page.appearance_changed.connect(lambda: emitted.append(1))

        # 切换为关闭：仅写暂存缓存并通知外观预览，不触碰 V2
        page._thumbnail_badge_toggle.checked = False
        qapp.processEvents()
        assert cache.get("appearance.show_thumbnail_type_badge") is False
        assert mgr.get("appearance.show_thumbnail_type_badge") is True
        assert page.collect_settings()["appearance"]["show_thumbnail_type_badge"] is False
        assert len(emitted) >= 1

        # 模拟取消：discard + refresh_from_staging 恢复 UI 与状态
        cache.discard()
        page.refresh_from_staging()
        assert page._show_thumbnail_type_badge is True
        assert page._thumbnail_badge_toggle.checked is True
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_delegate_toggle_hides_and_shows_thumbnail_badge(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FileCardDelegate 关闭角标开关后清空行缓存且不再绘制角标像素。"""
    colors: Dict[str, Any] = {
        "bg": QColor(255, 255, 255),
        "border": QColor(200, 200, 200),
        "title": QColor(17, 17, 17),
        "subtitle": QColor(80, 80, 80),
        "desc": QColor(120, 120, 120),
        "icon": QColor(40, 40, 40),
        "accent": QColor(50, 100, 220),
        "selected_bg": QColor(220, 235, 255),
        "box_selected_bg": QColor(235, 242, 255),
        "secondary": QColor(17, 17, 17),
        "hover_overlay": QColor(0, 0, 0, 20),
    }
    monkeypatch.setattr(
        "sopeek.ui.components.file_card_delegate._get_colors",
        lambda: colors,
    )

    thumb = QPixmap(128, 72)
    thumb.fill(QColor(25, 35, 50))
    badge = QPixmap(48, 48)
    badge.fill(QColor(235, 60, 140))
    info = {
        "name": "clip.mp4",
        "path": "C:/tmp/clip.mp4",
        "size": 1024,
        "modified": "2026-01-01",
        "suffix": "mp4",
        "is_dir": False,
        "is_drive": False,
        "usage_ratio": None,
        "icon_pixmap": thumb,
        "has_thumbnail": True,
        "type_icon_pixmap": badge,
    }

    delegate = FileCardDelegate()
    assert delegate.is_show_thumbnail_type_badge() is True

    def _render_cached() -> QImage:
        img = QImage(200, 140, QImage.Format_RGB32)
        img.fill(QColor(255, 255, 255))
        p = QPainter(img)
        try:
            delegate._paint_row_cached(
                p,
                QRectF(10.0, 10.0, 120.0, 100.0),
                _FakeIndex(0),
                info,
                False,
                False,
                False,
                False,
                None,
                0.0,
            )
        finally:
            p.end()
        return img

    def _render_direct() -> QImage:
        img = QImage(200, 140, QImage.Format_RGB32)
        img.fill(QColor(255, 255, 255))
        p = QPainter(img)
        try:
            delegate._paint_card(
                p,
                QRect(10, 10, 120, 100),
                info,
                False,
                False,
                True,
                hover_overlay_progress=0.0,
                preview_opacity=0.0,
            )
        finally:
            p.end()
        return img

    assert _has_badge_pink(_render_cached()) is True
    assert _has_badge_pink(_render_direct()) is True
    assert len(delegate._row_pixmaps) == 1
    assert next(iter(delegate._row_pixmaps))[_ROW_KEY_HOVER_PROGRESS_INDEX] == 0.0

    delegate.set_show_thumbnail_type_badge(False)
    assert delegate.is_show_thumbnail_type_badge() is False
    assert delegate._row_pixmaps == {}
    assert _has_badge_pink(_render_cached()) is False
    assert _has_badge_pink(_render_direct()) is False

    delegate.set_show_thumbnail_type_badge(True)
    assert _has_badge_pink(_render_cached()) is True
    assert _has_badge_pink(_render_direct()) is True


def test_styled_info_card_renders_and_toggles_thumbnail_badge(qapp: Any) -> None:
    """StyledInfoCard（储存池与浮窗共用）绘制并受角标开关控制。"""
    from sopeek.ui.components.styled_info_card import StyledInfoCard

    thumb = QPixmap(128, 72)
    thumb.fill(QColor(25, 35, 50))
    badge = QPixmap(48, 48)
    badge.fill(QColor(235, 60, 140))

    card = StyledInfoCard(layout_mode="horizontal", title="clip.mp4", subtitle="1.0 MB")
    try:
        card.resize(240, 64)
        card.set_media_pixmap(thumb)
        card.set_media_badge_pixmap(badge)

        img_on = card.grab().toImage()
        assert _has_badge_pink(img_on) is True

        card.set_show_thumbnail_type_badge(False)
        img_off = card.grab().toImage()
        assert _has_badge_pink(img_off) is False

        card.set_show_thumbnail_type_badge(True)
        img_on_again = card.grab().toImage()
        assert _has_badge_pink(img_on_again) is True
    finally:
        card.deleteLater()
        qapp.processEvents()


def test_file_pool_and_floating_pool_propagate_badge_and_setting(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """文件池与全局浮窗均加载缩略图类型角标并跟随统一开关。"""
    from sopeek.services.file_icon_manager import FileIconManager
    from sopeek.ui.floating_pool_window import FloatingPoolWindow, _PoolItemRow
    from sopeek.ui.layout.file_pool_layout import FilePoolLayout

    fim = FileIconManager()
    fim.clear_cache()
    monkeypatch.setattr(
        "sopeek.services.file_icon_manager.get_existing_thumbnail_path",
        lambda _p: None,
    )

    video_path = "C:/tmp/pool_clip.mp4"
    video_info = {
        "name": "pool_clip.mp4",
        "path": video_path,
        "is_dir": False,
        "suffix": "mp4",
        "size": 2048,
    }
    thumb = QPixmap(128, 72)
    thumb.fill(QColor(25, 35, 50))

    pool = FilePoolLayout()
    floating = FloatingPoolWindow()
    try:
        # 预置真实缩略图（分别覆盖池 48px 与浮窗 40px 档位）
        pool_dpr = pool._get_device_pixel_ratio()
        fim.store_thumbnail_pixmap(video_path, thumb, 48, pool_dpr)
        pool.add_file(video_info)
        norm_path = next(iter(pool._card_widgets))
        pool_card = pool._card_widgets[norm_path]
        assert pool_card._media_badge_pixmap is not None
        assert not pool_card._media_badge_pixmap.isNull()
        assert pool_card.is_show_thumbnail_type_badge() is True

        pool.set_show_thumbnail_type_badge(False)
        assert pool.is_show_thumbnail_type_badge() is False
        assert pool_card.is_show_thumbnail_type_badge() is False

        # 浮窗条目行
        row = _PoolItemRow(video_info)
        try:
            row_dpr = float(row.devicePixelRatioF()) or 1.0
            fim.store_thumbnail_pixmap(video_path, thumb, 40, row_dpr)
            row.refresh_icon()
            assert row._media_badge_pixmap is not None
            assert not row._media_badge_pixmap.isNull()
            floating._rows.append(row)
            floating.set_show_thumbnail_type_badge(False)
            assert floating.is_show_thumbnail_type_badge() is False
            assert row.is_show_thumbnail_type_badge() is False
            floating.set_show_thumbnail_type_badge(True)
            assert row.is_show_thumbnail_type_badge() is True
        finally:
            floating._rows.clear()
            row.deleteLater()
    finally:
        floating.close()
        floating.deleteLater()
        pool.deleteLater()
        fim.clear_cache()
        qapp.processEvents()


def test_main_window_set_show_thumbnail_type_badge_forwards_to_all_targets() -> None:
    """MainWindow.set_show_thumbnail_type_badge 统一下发至选择器、文件池与浮窗。"""
    from sopeek.ui.main_window import MainWindow

    calls: list[tuple[str, bool]] = []

    class _StubTarget:
        def __init__(self, name: str) -> None:
            self._name = name

        def set_show_thumbnail_type_badge(self, enabled: bool) -> None:
            calls.append((self._name, enabled))

    dummy = type("_Dummy", (), {})()
    dummy._file_selector = _StubTarget("selector")
    dummy._file_pool = _StubTarget("pool")
    dummy._floating_pool = _StubTarget("floating")

    MainWindow.set_show_thumbnail_type_badge(dummy, False)
    assert dummy._show_thumbnail_type_badge is False
    assert calls == [("selector", False), ("pool", False), ("floating", False)]

