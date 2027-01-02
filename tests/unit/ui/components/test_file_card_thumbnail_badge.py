"""缩略图右下角文件类型角标回归测试。

验证要点：
1. ``compute_thumbnail_badge_rect`` 严格锚定实际渲染图片矩形（16:9 横屏角标偏上、
   9:16 竖屏角标偏左），而非外层正方形 ``media_rect`` 槽位；
2. ``FileIconManager`` 正确区分真实缩略图与回退图标，并为图片/视频返回对应的
   v3 多彩类型 SVG 角标（含 ``heic`` / ``prores`` 等扩展后缀）；
3. ``FileListModel`` 通过 ``HasThumbnailRole`` / ``TypeIconPixmapRole`` 暴露状态，
   ``_on_thumbnail_loaded`` 一并通知角色变更；
4. ``FileCardDelegate._paint_row_cached`` 保持 ``_ROW_KEY_HOVER_PROGRESS_INDEX == 17``，
   并在缩略图就绪前后正确区分行缓存键。
"""

from __future__ import annotations

from typing import Any, Dict, List

import pytest
from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

from sopeek.services.file_icon_manager import FileIconManager
from sopeek.ui.components.file_card_core import (
    THUMBNAIL_BADGE_OFFSET_X_RATIO,
    THUMBNAIL_BADGE_OFFSET_Y_RATIO,
    compute_thumbnail_badge_rect,
)
from sopeek.ui.components.file_card_delegate import (
    FileCardDelegate,
    _ROW_KEY_HOVER_PROGRESS_INDEX,
)
from sopeek.ui.components.file_list_model import (
    FileListModel,
    HasThumbnailRole,
    IconPixmapRole,
    TypeIconPixmapRole,
)


class _FakeIndex:
    """只需 ``row()`` 的模型索引替身。"""

    def __init__(self, row: int = 0) -> None:
        self._row = row

    def row(self) -> int:
        return self._row


def _make_solid_pixmap(w: int, h: int, color: QColor) -> QPixmap:
    pixmap = QPixmap(w, h)
    pixmap.fill(color)
    return pixmap


def _find_color_bbox(
    image: QImage,
    predicate: Any,
) -> tuple[int, int, int, int] | None:
    left = top = 10**9
    right = bottom = -1
    for y in range(image.height()):
        for x in range(image.width()):
            if predicate(image.pixelColor(x, y)):
                if x < left:
                    left = x
                if x > right:
                    right = x
                if y < top:
                    top = y
                if y > bottom:
                    bottom = y
    if right < 0:
        return None
    return left, top, right, bottom


def test_badge_rect_anchors_to_actual_landscape_and_portrait_image_rect() -> None:
    """16:9 横屏角标偏上、9:16 竖屏角标偏左，且相对图片右下角略微外探叠放。"""
    media_rect = QRectF(10.0, 10.0, 44.0, 44.0)

    # 16:9 横屏：高 27px，居中在 media_rect 内（bottom = 45.5 < 54）
    landscape_rect = QRectF(8.0, 18.5, 48.0, 27.0)
    landscape_badge = compute_thumbnail_badge_rect(landscape_rect, media_size=44.0)
    assert landscape_badge.right() == pytest.approx(
        landscape_rect.right() + landscape_badge.width() * THUMBNAIL_BADGE_OFFSET_X_RATIO,
        abs=1e-6,
    )
    assert landscape_badge.bottom() == pytest.approx(
        landscape_rect.bottom() + landscape_badge.height() * THUMBNAIL_BADGE_OFFSET_Y_RATIO,
        abs=1e-6,
    )
    assert landscape_badge.right() > landscape_rect.right()
    assert landscape_badge.bottom() > landscape_rect.bottom()
    assert landscape_badge.bottom() < media_rect.bottom() - 4.0

    # 9:16 竖屏：宽 27px，居中在 media_rect 内（right = 45.5 < 54）
    portrait_rect = QRectF(18.5, 8.0, 27.0, 48.0)
    portrait_badge = compute_thumbnail_badge_rect(portrait_rect, media_size=44.0)
    assert portrait_badge.right() == pytest.approx(
        portrait_rect.right() + portrait_badge.width() * THUMBNAIL_BADGE_OFFSET_X_RATIO,
        abs=1e-6,
    )
    assert portrait_badge.bottom() == pytest.approx(
        portrait_rect.bottom() + portrait_badge.height() * THUMBNAIL_BADGE_OFFSET_Y_RATIO,
        abs=1e-6,
    )
    assert portrait_badge.right() > portrait_rect.right()
    assert portrait_badge.bottom() > portrait_rect.bottom()
    assert portrait_badge.right() < media_rect.right() - 2.0

    # 极窄/极小图片：角标边长不超过图片短边
    tiny_rect = QRectF(0.0, 0.0, 40.0, 8.0)
    tiny_badge = compute_thumbnail_badge_rect(tiny_rect, media_size=44.0)
    assert tiny_badge.width() <= 8.0
    assert tiny_badge.height() <= 8.0


def test_draw_icon_pixmap_overlays_badge_inside_rendered_video_frame(
    qapp: Any,
) -> None:
    """绘制 16:9 缩略图时，角标必须相对真实视频画面右下角略微外探叠放。"""
    media_rect = QRectF(20.0, 20.0, 66.0, 66.0)
    thumb = _make_solid_pixmap(128, 72, QColor(20, 30, 45))
    badge = _make_solid_pixmap(48, 48, QColor(235, 60, 140))

    image = QImage(120, 120, QImage.Format_ARGB32_Premultiplied)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    try:
        drawn_rect = FileCardDelegate._draw_icon_pixmap(
            painter, thumb, media_rect, badge_pixmap=badge
        )
    finally:
        painter.end()

    # 16:9 缩略图底边明显高于正方形槽位底边 (20 + 66 = 86)
    assert drawn_rect.bottom() < media_rect.bottom() - 10.0

    badge_bbox = _find_color_bbox(
        image, lambda c: c.alpha() > 200 and c.red() > 200 and c.green() < 100
    )
    assert badge_bbox is not None
    bx0, by0, bx1, by1 = badge_bbox
    # 右下两条边略微外探超过真实视频画面（叠放感），但仍远高于正方形槽位底边
    assert bx1 > int(drawn_rect.right())
    assert by1 > int(drawn_rect.bottom())
    assert by1 < int(media_rect.bottom()) - 5
    assert bx0 > int(drawn_rect.left())
    assert by0 > int(drawn_rect.top())

    # 无角标时（未加载缩略图回退态），不应出现角标色像素
    plain = QImage(120, 120, QImage.Format_ARGB32_Premultiplied)
    plain.fill(Qt.transparent)
    painter = QPainter(plain)
    try:
        FileCardDelegate._draw_icon_pixmap(painter, thumb, media_rect, badge_pixmap=None)
    finally:
        painter.end()
    assert (
        _find_color_bbox(
            plain, lambda c: c.alpha() > 200 and c.red() > 200 and c.green() < 100
        )
        is None
    )


def test_file_icon_manager_and_model_thumbnail_badge_roles(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """FileIconManager 与 FileListModel 正确报告缩略图状态并返回类型角标图标。"""
    fim = FileIconManager()
    fim.clear_cache()

    video_path = "C:/tmp/sample_long_name_video.mp4"
    photo_path = "C:/tmp/sample_long_name_photo.heic"
    prores_path = "C:/tmp/sample_long_name_clip.prores"
    video_info = {"path": video_path, "name": "sample_long_name_video.mp4", "is_dir": False, "suffix": "mp4"}
    photo_info = {"path": photo_path, "name": "sample_long_name_photo.heic", "is_dir": False, "suffix": "heic"}
    prores_info = {"path": prores_path, "name": "sample_long_name_clip.prores", "is_dir": False, "suffix": "prores"}

    # 模拟磁盘上尚无缩略图
    monkeypatch.setattr(
        "sopeek.services.file_icon_manager.get_existing_thumbnail_path",
        lambda _p: None,
    )

    model = FileListModel()
    model.set_files([video_info, photo_info, prores_info])
    idx_video = model.index(0, 0)
    dpr = model._get_device_pixel_ratio()

    # 尚未加载缩略图：HasThumbnailRole 必须为 False
    _ = model.data(idx_video, IconPixmapRole)
    assert model.data(idx_video, HasThumbnailRole) is False

    # 写入真实缩略图并验证信号角色与 HasThumbnailRole / TypeIconPixmapRole
    emitted_roles: List[List[int]] = []
    model.dataChanged.connect(
        lambda _tl, _br, roles: emitted_roles.append(list(roles))
    )
    thumb = _make_solid_pixmap(128, 72, QColor(30, 40, 60))
    assert fim.store_thumbnail_pixmap(video_path, thumb, model._icon_size, dpr) is True
    assert any(
        IconPixmapRole in roles
        and HasThumbnailRole in roles
        and TypeIconPixmapRole in roles
        for roles in emitted_roles
    )
    assert model.data(idx_video, HasThumbnailRole) is True
    video_badge = model.data(idx_video, TypeIconPixmapRole)
    assert isinstance(video_badge, QPixmap) and not video_badge.isNull()

    # 扩展图片/视频后缀（heic / prores）应复用图像/视频 v3 图标而非未知底板
    photo_badge = fim.get_type_icon_pixmap(photo_info, 48, dpr)
    prores_badge = fim.get_type_icon_pixmap(prores_info, 48, dpr)
    assert not photo_badge.isNull()
    assert not prores_badge.isNull()
    assert photo_badge.cacheKey() != video_badge.cacheKey()
    assert prores_badge.cacheKey() == video_badge.cacheKey()

    fim.clear_cache()


def test_row_cache_key_preserves_hover_index_and_separates_badge_state(
    qapp: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """行缓存键保持 hover 进度下标 17 不变，且区分有无角标状态。"""
    assert _ROW_KEY_HOVER_PROGRESS_INDEX == 17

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

    delegate = FileCardDelegate()
    thumb = _make_solid_pixmap(128, 72, QColor(30, 40, 60))
    badge = _make_solid_pixmap(48, 48, QColor(235, 60, 140))

    info_without = {
        "name": "clip.mp4",
        "path": "C:/tmp/clip.mp4",
        "size": 1024,
        "modified": "2026-01-01",
        "suffix": "mp4",
        "is_dir": False,
        "is_drive": False,
        "usage_ratio": None,
        "icon_pixmap": thumb,
        "has_thumbnail": False,
        "type_icon_pixmap": None,
    }
    info_with = dict(info_without, has_thumbnail=True, type_icon_pixmap=badge)

    surface = QImage(240, 140, QImage.Format_RGB32)
    surface.fill(QColor(255, 255, 255))
    painter = QPainter(surface)
    try:
        delegate._paint_row_cached(
            painter, QRectF(0.0, 0.0, 120.0, 100.0), _FakeIndex(0),
            info_without, False, False, False, False, None, 0.0,
        )
        delegate._paint_row_cached(
            painter, QRectF(0.0, 0.0, 120.0, 100.0), _FakeIndex(0),
            info_with, False, False, False, False, None, 0.0,
        )
    finally:
        painter.end()

    assert len(delegate._row_pixmaps) == 2
    for key in delegate._row_pixmaps:
        assert key[_ROW_KEY_HOVER_PROGRESS_INDEX] == 0.0
