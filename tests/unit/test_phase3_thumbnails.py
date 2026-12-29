#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""阶段 3（缩略图管线速度、画质、稳定与系统友好度 QoS）专项回归测试。"""

from __future__ import annotations

from pathlib import Path
from unittest.mock import MagicMock

from PySide6.QtCore import QRectF
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap


def test_get_thumbnail_manager_does_not_reset_dpi_scale_on_default_call() -> None:
    """无参调用 get_thumbnail_manager() 绝不能把已设置的 HiDPI 缩放重置回 1.0。"""
    import sopeek.core.managers.thumbnail_manager as tm_mod

    mgr = tm_mod.get_thumbnail_manager(2.0)
    try:
        assert mgr.dpi_scale == 2.0
        same = tm_mod.get_thumbnail_manager()
        assert same is mgr
        assert same.dpi_scale == 2.0
    finally:
        mgr.set_dpi_scale(1.0)


def test_run_native_generation_chain_short_circuits_deterministic_failure(tmp_path: Path) -> None:
    """Rust 缩略图遇到确定性失败（-2/-6/-7）时应立即短路，不再 3× 重复解码。"""
    from sopeek.core.managers.thumbnail_manager import (
        STATUS_DECODE_FAILED,
        ThumbnailManager,
    )

    mgr = ThumbnailManager(dpi_scale=1.0)
    fake_bridge = MagicMock()
    fake_bridge.generate_jpg_with_status.return_value = (None, STATUS_DECODE_FAILED)
    mgr._rust_bridge = fake_bridge

    bad_file = tmp_path / "corrupt.jpg"
    bad_file.write_bytes(b"not-a-jpeg")
    out_file = tmp_path / "thumb.jpg"

    path, status = mgr._run_native_generation_chain(str(bad_file), str(out_file))
    assert path is None
    assert status == STATUS_DECODE_FAILED
    fake_bridge.generate_jpg_with_status.assert_called_once()
    fake_bridge.generate_jpeg_with_status.assert_not_called()
    fake_bridge.generate_rgba_with_status.assert_not_called()


def test_write_bytes_atomic_replaces_target_cleanly(tmp_path: Path) -> None:
    """_write_bytes_atomic 应原子落盘且不残留临时文件。"""
    from sopeek.core.managers.thumbnail_manager import ThumbnailManager

    target = tmp_path / "out.jpg"
    ThumbnailManager._write_bytes_atomic(str(target), b"v1")
    assert target.read_bytes() == b"v1"
    ThumbnailManager._write_bytes_atomic(str(target), b"version2")
    assert target.read_bytes() == b"version2"
    leftovers = list(tmp_path.glob(".spk_thumb_*"))
    assert leftovers == []


def test_file_icon_manager_includes_extended_photo_and_video_suffixes() -> None:
    """FileIconManager 应覆盖 ThumbnailManager 支持的 HEIC/TIF/DDS/ICO/TS/M2TS 等格式。"""
    from sopeek.services.file_icon_manager import FileIconManager

    for ext in ("tif", "heic", "heif", "jp2", "ico", "dds", "tga", "qoi", "raf", "rw2"):
        assert ext in FileIconManager._PHOTO_SUFFIXES
    for ext in ("ts", "m2ts", "mts", "vob", "3gp", "hevc", "h264"):
        assert ext in FileIconManager._VIDEO_SUFFIXES


def test_draw_icon_pixmap_preserves_hidpi_device_pixel_ratio(qapp) -> None:
    """在 2.0x HiDPI 设备上绘制 1.0 DPR 的 128px 磁盘缩略图，不得降采样成 48px 物理像素。"""
    from sopeek.ui.components.file_card_delegate import FileCardDelegate

    # 模拟 2.0x 高分屏绘制目标
    canvas = QImage(200, 200, QImage.Format_ARGB32_Premultiplied)
    canvas.setDevicePixelRatio(2.0)
    canvas.fill(QColor(0, 0, 0, 0))

    # 模拟 1.0 DPR 的 128x128 磁盘缩略图
    thumb = QPixmap(128, 128)
    thumb.fill(QColor(40, 120, 200))
    assert thumb.devicePixelRatio() == 1.0

    painter = QPainter(canvas)
    try:
        FileCardDelegate._draw_icon_pixmap(painter, thumb, QRectF(10, 10, 52, 52))
    finally:
        painter.end()

    # 确认画布中心区域确实绘制了缩略图像素
    center_color = QColor(canvas.pixel(72, 72))
    assert center_color.blue() > 150
