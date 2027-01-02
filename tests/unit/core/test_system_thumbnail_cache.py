#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""分层系统缩略图缓存、双态质量缓存、调度器与设置键回归测试。"""

from __future__ import annotations

import os
import uuid
from unittest.mock import patch

import pytest
from PySide6.QtGui import QColor, QImage, QPixmap

from sopeek.core.managers.settings_manager_v2 import (
    DEFAULT_SETTINGS_V2,
    SettingsManagerV2,
)
from sopeek.core.native.bridges import win_thumbnail_cache as win_tc
from sopeek.core.workers.system_thumbnail_scheduler import (
    STAGE_CACHE_ONLY,
    STAGE_EXTRACT,
    STAGE_FAST,
    SystemThumbnailScheduler,
)
from sopeek.services.file_icon_manager import FileIconManager


def _make_pixmap(w: int = 32, h: int = 32, color: str = "#ff0000") -> QPixmap:
    img = QImage(w, h, QImage.Format.Format_ARGB32)
    img.fill(QColor(color))
    return QPixmap.fromImage(img)


class TestWinThumbnailCacheHelpers:
    """纯函数与常量契约校验（不依赖真实网络盘）。"""

    def test_guids_are_valid(self) -> None:
        for guid in (
            win_tc.CLSID_LOCAL_THUMBNAIL_CACHE,
            win_tc.IID_ITHUMBNAIL_CACHE,
            win_tc.IID_ISHARED_BITMAP,
            win_tc.IID_ISHELL_ITEM,
        ):
            parsed = uuid.UUID(guid)
            assert parsed.int != 0

    def test_wts_flags_match_sdk(self) -> None:
        assert win_tc.WTS_EXTRACT == 0x0
        assert win_tc.WTS_INCACHEONLY == 0x1
        assert win_tc.WTS_FASTEXTRACT == 0x2
        assert win_tc.WTS_FORCEEXTRACTION == 0x4
        assert win_tc.WTS_SLOWRECLAIM == 0x8
        assert win_tc.WTS_LOWQUALITY == 0x1
        assert win_tc.WTS_CACHED == 0x2

    def test_select_thumbnail_bucket(self) -> None:
        assert win_tc.select_thumbnail_bucket(48) == 96
        assert win_tc.select_thumbnail_bucket(96) == 96
        assert win_tc.select_thumbnail_bucket(97) == 256
        assert win_tc.select_thumbnail_bucket(192) == 256
        assert win_tc.select_thumbnail_bucket(512) == 256

    def test_system_suffix_whitelist_preserves_pro_formats(self) -> None:
        for ext in (".jpg", "JPEG", ".png", ".webp", ".heic", ".mp4", ".mov"):
            assert win_tc.is_system_thumbnail_suffix(ext) is True
        # 专业格式保持直走 Sopeek 自研引擎
        for ext in (".psd", ".psb", ".dds", ".tga", ".qoi", ".icns", ".svg", ".cr2", ".mxf"):
            assert win_tc.is_system_thumbnail_suffix(ext) is False

    def test_network_path_detection(self) -> None:
        assert win_tc.is_network_path(r"\\server\share\img.jpg") is True
        assert win_tc.is_network_path(r"\\?\UNC\server\share\img.jpg") is True
        assert win_tc.is_network_path(r"\\?\C:\local\img.jpg") is False
        assert win_tc.is_network_path("") is False

    def test_get_thumbnail_invalid_mode_returns_none(self) -> None:
        assert win_tc.get_thumbnail("C:/test.jpg", 96, mode="bad_mode") is None
        assert win_tc.get_thumbnail("", 96, mode="cache_only") is None


class TestFileIconManagerDualQuality:
    """FileIconManager 低清 -> 高清严格单调升级校验。"""

    def setup_method(self) -> None:
        FileIconManager().clear_cache()

    def test_low_to_high_upgrade_and_no_downgrade(self, qapp) -> None:
        mgr = FileIconManager()
        path = r"C:\fake\photo_upgrade.jpg"
        emitted: list[str] = []
        mgr.thumbnail_loaded.connect(emitted.append)
        try:
            low_pm = _make_pixmap(32, 32, "#112233")
            high_pm = _make_pixmap(128, 128, "#445566")

            assert mgr.get_thumbnail_quality(path, 48, 1.0) == mgr.THUMB_QUALITY_NONE
            assert mgr.store_thumbnail_pixmap(path, low_pm, 48, 1.0, mgr.THUMB_QUALITY_LOW) is True
            assert mgr.get_thumbnail_quality(path, 48, 1.0) == mgr.THUMB_QUALITY_LOW
            assert emitted == [path]

            # 再写入低清不应重复覆盖
            assert mgr.store_thumbnail_pixmap(path, low_pm, 48, 1.0, mgr.THUMB_QUALITY_LOW) is False
            # 升级高清必须成功
            assert mgr.store_thumbnail_pixmap(path, high_pm, 48, 1.0, mgr.THUMB_QUALITY_HIGH) is True
            assert mgr.get_thumbnail_quality(path, 48, 1.0) == mgr.THUMB_QUALITY_HIGH
            assert len(emitted) == 2

            # 高清绝不能被低清倒刷回去
            assert mgr.store_thumbnail_pixmap(path, low_pm, 48, 1.0, mgr.THUMB_QUALITY_LOW) is False
            assert mgr.get_thumbnail_quality(path, 48, 1.0) == mgr.THUMB_QUALITY_HIGH

            # 精确清除应同步清理质量标记
            mgr.clear_cache(path)
            assert mgr.get_thumbnail_quality(path, 48, 1.0) == mgr.THUMB_QUALITY_NONE
        finally:
            mgr.thumbnail_loaded.disconnect(emitted.append)

    def test_any_tier_upgrades_pool_and_selector(self, qapp) -> None:
        mgr = FileIconManager()
        path = r"C:\fake\shared_card.png"
        low_48 = _make_pixmap(32, 32, "#aa0000")
        high_96 = _make_pixmap(256, 256, "#00aa00")

        assert mgr.store_thumbnail_pixmap(path, low_48, 48, 1.0, mgr.THUMB_QUALITY_LOW) is True
        assert mgr.store_thumbnail_pixmap(path, low_48, 40, 1.0, mgr.THUMB_QUALITY_LOW) is True

        assert mgr.store_thumbnail_pixmap_any_tier(path, high_96, 96, 1.0, mgr.THUMB_QUALITY_HIGH) is True
        assert mgr.get_thumbnail_quality(path, 48, 1.0) == mgr.THUMB_QUALITY_HIGH
        assert mgr.get_thumbnail_quality(path, 40, 1.0) == mgr.THUMB_QUALITY_HIGH
        assert mgr.get_thumbnail_quality(path, 96, 1.0) == mgr.THUMB_QUALITY_HIGH


class TestSystemThumbnailScheduler:
    """分层调度器核心路由与取消语义测试。"""

    def setup_method(self) -> None:
        FileIconManager().clear_cache()

    def test_disabled_scheduler_is_noop(self, qapp) -> None:
        scheduler = SystemThumbnailScheduler()
        scheduler.set_enabled(False)
        assert scheduler.start_preheat([r"C:\a.jpg", r"C:\b.png"]) == 0

    def test_order_visible_first(self) -> None:
        all_paths = ["a.jpg", "b.jpg", "c.jpg", "d.jpg"]
        ordered = SystemThumbnailScheduler._order_visible_first(all_paths, ["c.jpg", "d.jpg"])
        assert ordered == ["c.jpg", "d.jpg", "a.jpg", "b.jpg"]

    def test_update_visible_paths_promotes_queue_front(self, qapp) -> None:
        scheduler = SystemThumbnailScheduler()
        with scheduler._lock:
            scheduler._queues[STAGE_CACHE_ONLY].extend(["a.jpg", "b.jpg", "c.jpg", "d.jpg"])
            scheduler._queued_sets[STAGE_CACHE_ONLY].update(["a.jpg", "b.jpg", "c.jpg", "d.jpg"])
        with patch.object(scheduler, "_dispatch"):
            scheduler.update_visible_paths(["c.jpg", "d.jpg"])
        assert list(scheduler._queues[STAGE_CACHE_ONLY]) == ["c.jpg", "d.jpg", "a.jpg", "b.jpg"]

    def test_routes_pro_formats_directly_to_extract(self, qapp) -> None:
        scheduler = SystemThumbnailScheduler()
        launched: list[tuple[str, str]] = []

        def _fake_start(task, *, pool_name="interactive", priority=0):
            launched.append((task._file_path, task._stage))

        with (
            patch("sopeek.core.workers.system_thumbnail_scheduler.win_tc.is_supported_platform", return_value=True),
            patch("sopeek.core.workers.system_thumbnail_scheduler.get_existing_thumbnail_path", return_value=None),
            patch("sopeek.core.workers.system_thumbnail_scheduler.thread_pools.start", side_effect=_fake_start),
        ):
            enqueued = scheduler.start_preheat([r"C:\dir\photo.jpg", r"C:\dir\art.psd"])

        assert enqueued == 2
        assert (r"C:\dir\photo.jpg", STAGE_CACHE_ONLY) in launched
        assert (r"C:\dir\art.psd", STAGE_EXTRACT) in launched
        scheduler.cancel()

    def test_cancel_invalidates_stale_completion(self, qapp) -> None:
        scheduler = SystemThumbnailScheduler()
        old_token = scheduler._token
        scheduler.cancel()
        assert scheduler._token == old_token + 1
        # 过期回调不应把路径加入待升级队列
        scheduler._on_task_done(old_token, r"C:\dir\stale.jpg", STAGE_CACHE_ONLY, True)
        assert len(scheduler._queues[STAGE_FAST]) == 0


class TestSettingsSystemThumbnailCache:
    """设置键默认值与 _merge_with_defaults 白名单测试。"""

    def test_default_is_true(self) -> None:
        assert DEFAULT_SETTINGS_V2["general"]["system_thumbnail_cache"] is True

    def test_merge_with_defaults_validates_bool(self) -> None:
        mgr = SettingsManagerV2()
        assert mgr._merge_with_defaults({})["general"]["system_thumbnail_cache"] is True
        assert mgr._merge_with_defaults({"general": {"system_thumbnail_cache": False}})["general"]["system_thumbnail_cache"] is False
        assert mgr._merge_with_defaults({"general": {"system_thumbnail_cache": "false"}})["general"]["system_thumbnail_cache"] is True
        assert mgr._merge_with_defaults({"general": {"system_thumbnail_cache": 0}})["general"]["system_thumbnail_cache"] is True


def test_thumbnail_manager_batch_prefers_system_cache_for_video(tmp_path) -> None:
    """手动批量生成时，常见视频应优先走 system_cache（免拉起 FFmpeg 子进程）。"""
    from sopeek.core.managers.thumbnail_manager import ThumbnailManager

    video = tmp_path / "demo.mp4"
    video.write_bytes(b"fake-video")
    out_jpg = tmp_path / "out.jpg"

    mgr = ThumbnailManager()
    mgr.set_system_thumbnail_cache_enabled(True)

    def _fake_system_thumb(file_path, thumb_path, legacy_path, *, force=False):
        with open(thumb_path, "wb") as f:
            f.write(b"\xff\xd8\xff\xd9")
        return thumb_path

    with (
        patch("sopeek.core.native.bridges.win_thumbnail_cache.is_supported_platform", return_value=True),
        patch.object(mgr, "_create_system_thumbnail", side_effect=_fake_system_thumb) as mock_sys,
        patch.object(mgr, "_create_video_thumbnail_batch_safe") as mock_subproc,
    ):
        ok, total = mgr.create_thumbnails_batch([str(video)])

    assert (ok, total) == (1, 1)
    mock_sys.assert_called_once()
    mock_subproc.assert_not_called()


def test_file_icon_manager_cross_tier_reuse_and_normpath(qapp) -> None:
    """选择器 96px 缩略图可被储存池 48px / 浮窗 40px 跨档位复用；低清不阻塞高清升级。"""
    mgr = FileIconManager()
    mgr.clear_cache()

    path_upper = r"D:/FakeDir/sub/Shared.JPG"
    path_lower = r"d:\fakedir\sub\.\shared.jpg"
    high_96 = _make_pixmap(144, 144, "#22aa44")
    small_48 = _make_pixmap(48, 48, "#2244aa")

    assert mgr.store_thumbnail_pixmap_any_tier(
        path_upper, high_96, 96, 1.5, mgr.THUMB_QUALITY_HIGH
    ) is True

    file_info = {"path": path_lower, "suffix": "jpg", "is_dir": False}
    with patch(
        "sopeek.services.file_icon_manager.get_existing_thumbnail_path",
        return_value=None,
    ):
        pool_pix = mgr.get_icon_pixmap(file_info, 48, 1.5)
        float_pix = mgr.get_icon_pixmap(file_info, 40, 1.5)
        assert not pool_pix.isNull()
        assert pool_pix.width() == 144
        assert float_pix.width() == 144
        assert mgr.get_thumbnail_quality(path_lower, 48, 1.5) == mgr.THUMB_QUALITY_HIGH
        assert mgr.get_thumbnail_quality(path_lower, 40, 1.5) == mgr.THUMB_QUALITY_HIGH

        # 小图不应把大尺寸槽位误标为高清（保留放大升级空间）
        mgr.clear_cache(path_lower)
        assert mgr.store_thumbnail_pixmap(
            path_upper, small_48, 48, 1.0, mgr.THUMB_QUALITY_HIGH
        ) is True
        preview_96 = mgr.get_icon_pixmap(file_info, 96, 1.5)
        assert preview_96.width() == 48
        assert mgr.get_thumbnail_quality(path_lower, 96, 1.5) == mgr.THUMB_QUALITY_LOW


def test_scheduler_enqueue_paths_incremental_and_invalidate(qapp) -> None:
    """enqueue_paths 不取消在途任务，invalidate_paths 精确清除待处理/已完成项。"""
    scheduler = SystemThumbnailScheduler()
    launched: list[str] = []

    def _fake_start(task, *, pool_name="interactive", priority=0):
        launched.append(task._file_path)

    with (
        patch(
            "sopeek.core.workers.system_thumbnail_scheduler.win_tc.is_supported_platform",
            return_value=True,
        ),
        patch(
            "sopeek.core.workers.system_thumbnail_scheduler.get_existing_thumbnail_path",
            return_value=None,
        ),
        patch(
            "sopeek.core.workers.system_thumbnail_scheduler.thread_pools.start",
            side_effect=_fake_start,
        ),
    ):
        assert scheduler.enqueue_paths([r"C:\pool\a.jpg"]) == 1
        token_before = scheduler._token
        assert scheduler.enqueue_paths([r"C:\pool\b.png"]) == 1
        assert scheduler._token == token_before
        # 不同斜杠/大小写的重复路径不应重复入队
        assert scheduler.enqueue_paths([r"c:/pool/./A.JPG"]) == 0
        assert len(launched) == 2

        scheduler.invalidate_paths([r"C:\pool\a.jpg"])
        scheduler._completed.add(scheduler._norm_key(r"C:\pool\c.jpg"))
        scheduler.invalidate_paths([r"c:/pool/C.JPG"])
        assert scheduler._norm_key(r"C:\pool\c.jpg") not in scheduler._completed

        scheduler.invalidate_paths(None)
        assert scheduler._token == token_before + 1


def test_file_pool_layout_preheat_and_mixed_case_refresh(qapp, tmp_path) -> None:
    """储存池 add_file 触发分层预热，refresh_thumbnails 兼容大小写/斜杠并转发浮窗信号。"""
    from sopeek.ui.layout.file_pool_layout import FilePoolLayout

    img = tmp_path / "Sample.PNG"
    img.write_bytes(b"fake-png")
    img_path = str(img)

    pool = FilePoolLayout()
    pool._suspend_backup_save = True
    refreshed: list[list] = []
    pool.thumbnails_refreshed.connect(refreshed.append)
    enqueued_calls: list[list[str]] = []

    with (
        patch.object(
            pool._system_thumb_scheduler,
            "enqueue_paths",
            side_effect=lambda paths, **kw: enqueued_calls.append(list(paths)) or len(paths),
        ),
        patch.object(pool, "_save_backup_if_needed"),
    ):
        pool.add_file({"path": img_path, "name": img.name, "is_dir": False})
        assert enqueued_calls == [[os.path.normpath(img_path)]]

        # 关闭开关后不再触发自动预热
        pool.set_system_thumbnail_cache_enabled(False)
        img2 = tmp_path / "Second.JPG"
        img2.write_bytes(b"fake-jpg")
        pool.add_file({"path": str(img2), "name": img2.name, "is_dir": False})
        assert len(enqueued_calls) == 1

    card = pool._card_widgets[os.path.normpath(img_path)]
    mixed_path = img_path.replace("\\", "/").lower()
    new_pm = _make_pixmap(96, 96, "#3399ff")
    with patch.object(pool, "_get_file_icon_pixmap", return_value=new_pm) as mock_get:
        pool.refresh_thumbnails([mixed_path])
        assert mock_get.call_count == 1
        assert card._media_pixmap is new_pm
        assert refreshed == [[mixed_path]]

        mock_get.reset_mock()
        pool._on_thumbnail_loaded(mixed_path)
        assert mock_get.call_count == 1

    pool.deleteLater()


def test_floating_pool_window_refresh_thumbnails(qapp) -> None:
    """FloatingPoolWindow.refresh_thumbnails 按路径或全量刷新条目行图标。"""
    from types import SimpleNamespace
    from unittest.mock import MagicMock

    from sopeek.ui.floating_pool_window import FloatingPoolWindow

    row_a = SimpleNamespace(path=r"D:\Media\One.JPG", refresh_icon=MagicMock())
    row_b = SimpleNamespace(path=r"D:\Media\Two.MP4", refresh_icon=MagicMock())

    win = FloatingPoolWindow()
    try:
        win._rows = [row_a, row_b]
        win.refresh_thumbnails([r"d:/media/./one.jpg"])
        row_a.refresh_icon.assert_called_once()
        row_b.refresh_icon.assert_not_called()

        row_a.refresh_icon.reset_mock()
        win.refresh_thumbnails([])
        row_a.refresh_icon.assert_called_once()
        row_b.refresh_icon.assert_called_once()
    finally:
        win._rows = []
        win.close()
        win.deleteLater()


