"""卡片 hover 过渡帧一致性回归测试。

背景：hover 淡入/淡出期间，``_paint_row_cached`` 曾对中间进度返回 False，
交回 viewport 直绘（ClearType 亚像素抗锯齿），而静止/收敛帧使用透明 QPixmap
行缓存（灰度抗锯齿），且 blit 落位按整数逻辑像素而不是设备像素取整。结果
表现为动画过程中卡片缩略图与文字的位置/字重跳动。

本文件锁定三点：
1. 非整数 DPR 下，行缓存的 blit 落位点必须落在整数设备像素网格上；
2. hover 中间进度帧也必须走行 pixmap 缓存（不再回退 viewport 直绘），且
   各帧内缩略图与文字的墨迹包围盒保持不变；
3. 动画收敛与行复用后，中间进度帧缓存被清理，仅保留 0/1 端点帧。
"""

from __future__ import annotations

import math
import time
from typing import Any, Dict, List, Optional, Tuple

import pytest
from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap

import sopeek.ui.components.file_card_delegate as delegate_module
from sopeek.ui.components.file_card_core import paint_two_line_title
from sopeek.ui.components.file_card_delegate import (
    CARD_CONFIG,
    FileCardDelegate,
    LIST_CONFIG,
    _HOVER_CACHE_STEPS,
    _ROW_KEY_HOVER_PROGRESS_INDEX,
)


class _FakeIndex:
    """只需 ``row()`` 的模型索引替身。"""

    def __init__(self, row: int) -> None:
        self._row = row

    def row(self) -> int:
        return self._row


def _palette() -> Dict[str, Any]:
    """确定性调色板：覆盖层用白色，保证帧间背景亮度不变，便于测墨迹几何。"""
    return {
        "bg": QColor(255, 255, 255),
        "border": QColor(204, 204, 204),
        "title": QColor(17, 17, 17),
        "subtitle": QColor(68, 68, 68),
        "desc": QColor(119, 119, 119),
        "icon": QColor(34, 34, 34),
        "accent": QColor(51, 102, 204),
        "selected_bg": QColor(221, 238, 255),
        "box_selected_bg": QColor(238, 244, 255),
        "secondary": QColor(17, 17, 17),
        "hover_overlay": QColor(255, 255, 255),
    }


def _make_icon() -> QPixmap:
    """非均匀深色缩略图，带浅色边框便于观察亚像素落位。"""
    pixmap = QPixmap(24, 24)
    pixmap.fill(QColor(16, 24, 32))
    painter = QPainter(pixmap)
    try:
        painter.fillRect(2, 2, 20, 3, QColor(240, 240, 240))
        painter.fillRect(2, 18, 20, 3, QColor(30, 120, 220))
    finally:
        painter.end()
    return pixmap


def _make_file_info(icon: QPixmap) -> Dict[str, Any]:
    return {
        "name": "测试文件_长名称示例.png",
        "path": "C:/tmp/测试文件_长名称示例.png",
        "size": 123456,
        "modified": "2026-12-17 12:00",
        "suffix": "png",
        "is_dir": False,
        "is_drive": False,
        "usage_ratio": None,
        "icon_pixmap": icon,
    }


def _make_surface(width: int = 600, height: int = 240) -> QImage:
    """与 viewport 等价的纯色目标表面（DPR=1.5）。"""
    image = QImage(width, height, QImage.Format_RGB32)
    image.setDevicePixelRatio(1.5)
    image.fill(QColor(255, 255, 255))
    return image


def _render_cached(
    delegate: FileCardDelegate,
    file_info: Dict[str, Any],
    progress: float,
    row: int = 0,
) -> QImage:
    image = _make_surface()
    painter = QPainter(image)
    try:
        ok = delegate._paint_row_cached(
            painter,
            QRectF(13.0, 7.0, 180.0, 102.0),
            _FakeIndex(row),
            file_info,
            True,
            False,
            False,
            False,
            None,
            progress,
        )
    finally:
        painter.end()
    assert ok is True
    return image


def _ink_bbox(
    image: QImage,
    region: Tuple[int, int, int, int],
    threshold: int = 128,
) -> Optional[Tuple[int, int, int, int]]:
    """返回物理像素矩形区域内深色墨迹的包围盒（x0, y0, x1, y1）。"""
    x0, y0, x1, y1 = region
    left = top = 10**9
    right = bottom = -1
    for y in range(y0, y1):
        for x in range(x0, x1):
            color = image.pixelColor(x, y)
            if max(color.red(), color.green(), color.blue()) < threshold:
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


def _region_pixels_equal(
    first: QImage,
    second: QImage,
    region: Tuple[int, int, int, int],
) -> bool:
    """指定物理像素区域内的 RGBA 是否逐像素一致（含抗锯齿边）。"""
    x0, y0, x1, y1 = region
    return all(
        first.pixel(x, y) == second.pixel(x, y)
        for y in range(y0, y1)
        for x in range(x0, x1)
    )


# 物理像素区域（相对 600×240、DPR=1.5 的目标图）：卡片位于逻辑 (13, 7, 180, 102)。
_ICON_REGION: Tuple[int, int, int, int] = (110, 15, 200, 93)
_TEXT_REGION: Tuple[int, int, int, int] = (33, 95, 268, 162)


@pytest.fixture()
def palette(monkeypatch: pytest.MonkeyPatch) -> Dict[str, Any]:
    colors = _palette()
    monkeypatch.setattr(delegate_module, "_get_colors", lambda: colors)
    return colors


def test_row_cache_origin_snaps_to_device_pixel_grid(
    qapp: Any,
    palette: Dict[str, Any],
) -> None:
    """DPR=1.5 时奇原点 (13, 7) 的 blit 落位点必须是整数设备像素。"""
    delegate = FileCardDelegate()
    info = _make_file_info(_make_icon())
    _render_cached(delegate, info, 0.0)

    keys = list(delegate._row_pixmaps)
    assert len(keys) == 1
    key = keys[0]
    offset_x = float(key[11])
    offset_y = float(key[12])
    # 13 * 1.5 = 19.5 → 设备原点 19 → 逻辑 12.6667，余量 0.3333 留进 pixmap。
    assert offset_x == pytest.approx(1.0 / 3.0, abs=1e-4)
    assert offset_y == pytest.approx(1.0 / 3.0, abs=1e-4)
    origin_x = 13.0 - offset_x
    origin_y = 7.0 - offset_y
    # offset 四舍五入到 4 位，复原出的物理原点必须仍在整数设备像素上
    assert origin_x * 1.5 == pytest.approx(19.0, abs=1e-3)
    assert origin_y * 1.5 == pytest.approx(10.0, abs=1e-3)


def test_hover_progress_frames_use_row_pixmap_cache_and_keep_ink_geometry(
    qapp: Any,
    palette: Dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """hover 中间进度帧全部走 pixmap 缓存，缩略图/文字包围盒逐帧一致。"""
    delegate = FileCardDelegate()
    info = _make_file_info(_make_icon())

    recorded_devices: List[str] = []
    original_paint_card = delegate._paint_card

    def _spy_paint_card(painter: QPainter, *args: Any, **kwargs: Any) -> None:
        device = painter.device()
        recorded_devices.append(type(device).__name__)
        original_paint_card(painter, *args, **kwargs)

    monkeypatch.setattr(delegate, "_paint_card", _spy_paint_card)

    progresses = [0.0, 0.015625, 0.25, 0.5, 0.75, 0.984375, 1.0]
    images: List[QImage] = []
    icon_boxes: List[Optional[Tuple[int, int, int, int]]] = []
    text_boxes: List[Optional[Tuple[int, int, int, int]]] = []
    for progress in progresses:
        recorded_devices.clear()
        image = _render_cached(delegate, info, progress)
        images.append(image)
        assert recorded_devices == ["QPixmap"]
        icon_boxes.append(_ink_bbox(image, _ICON_REGION))
        text_boxes.append(_ink_bbox(image, _TEXT_REGION))

    assert icon_boxes[0] is not None
    assert text_boxes[0] is not None
    assert len(set(icon_boxes)) == 1
    assert len(set(text_boxes)) == 1
    # 缩略图与文字区域必须逐像素一致：既无几何偏移，也无 ClearType/灰度
    # 抗锯齿切换造成的字重变化（背景覆盖层随进度变化不在此断言内）。
    assert all(
        _region_pixels_equal(images[0], image, _ICON_REGION)
        and _region_pixels_equal(images[0], image, _TEXT_REGION)
        for image in images[1:]
    )

    # 进度按 1/64 量化：未命中过的量化档才生成新缓存；端点与中间帧共同存在。
    progress_values = sorted(
        {float(key[_ROW_KEY_HOVER_PROGRESS_INDEX]) for key in delegate._row_pixmaps}
    )
    assert progress_values[0] == 0.0
    assert progress_values[-1] == 1.0
    assert all(
        abs(value * _HOVER_CACHE_STEPS - round(value * _HOVER_CACHE_STEPS)) < 1e-9
        for value in progress_values
    )
    assert all(0.0 < value < 1.0 for value in progress_values[1:-1])
    assert len(progress_values) > 2


def test_cached_icon_matches_direct_icon_geometry(
    qapp: Any,
    palette: Dict[str, Any],
) -> None:
    """缓存帧与直绘帧的缩略图墨迹包围盒一致（设备网格落位生效）。"""
    delegate = FileCardDelegate()
    info = _make_file_info(_make_icon())

    cached_image = _render_cached(delegate, info, 0.5)

    direct_image = _make_surface()
    painter = QPainter(direct_image)
    try:
        delegate._paint_card(
            painter,
            QRectF(13.0, 7.0, 180.0, 102.0),
            info,
            True,
            False,
            False,
            is_in_pool=False,
            transition=None,
            hover_overlay_progress=0.5,
        )
    finally:
        painter.end()

    assert _ink_bbox(cached_image, _ICON_REGION) == _ink_bbox(direct_image, _ICON_REGION)


def test_intermediate_hover_pixmaps_are_pruned_on_settle_and_row_reset(
    qapp: Any,
    palette: Dict[str, Any],
) -> None:
    """动画收敛与行复用后只保留端点帧，其他行的中间帧不受影响。"""
    delegate = FileCardDelegate()
    info = _make_file_info(_make_icon())
    for progress in (0.0, 0.25, 0.5, 0.75, 1.0):
        _render_cached(delegate, info, progress, row=0)
    for progress in (0.25, 0.5, 0.75):
        _render_cached(delegate, info, progress, row=1)

    # 动画收敛：row 0 的 hover 进度到 1.0 → 清理 row 0 中间帧。
    delegate._hover_targets[0] = True
    delegate._hover_overlay_progress[0] = 0.5
    delegate._state_anim_last = time.perf_counter() - 0.5
    delegate._advance_state_transitions()

    row0 = [
        float(key[_ROW_KEY_HOVER_PROGRESS_INDEX])
        for key in delegate._row_pixmaps
        if key[0] == 0
    ]
    row1 = sorted(
        float(key[_ROW_KEY_HOVER_PROGRESS_INDEX])
        for key in delegate._row_pixmaps
        if key[0] == 1
    )
    assert sorted(row0) == [0.0, 1.0]
    assert row1 == [0.25, 0.5, 0.75]

    # 行复用（路径变化）同样清理该行残留的中间帧。
    _render_cached(delegate, info, 0.75, row=0)
    delegate._last_path[1] = "C:/tmp/old.png"
    delegate._sync_state_transition(_FakeIndex(1), {"path": "C:/tmp/new.png"}, False, False)
    row1_after = [
        float(key[_ROW_KEY_HOVER_PROGRESS_INDEX])
        for key in delegate._row_pixmaps
        if key[0] == 1
    ]
    assert row1_after == []


def test_quantization_step_is_used_for_cache_keys(
    qapp: Any,
    palette: Dict[str, Any],
) -> None:
    """任意进度都归一到 1/64 档，避免每帧产生不可复用的缓存键。"""
    delegate = FileCardDelegate()
    info = _make_file_info(_make_icon())
    _render_cached(delegate, info, 0.5)
    _render_cached(delegate, info, 0.5001)
    assert len(delegate._row_pixmaps) == 1
    _render_cached(delegate, info, 0.5 + 1.0 / _HOVER_CACHE_STEPS)
    assert len(delegate._row_pixmaps) == 2


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 1.75, 2.0])
@pytest.mark.parametrize("card_y", [108.0, 109.0, 110.0, 111.0])
@pytest.mark.parametrize("scale", [0.8, 1.0, 1.2])
@pytest.mark.parametrize("mode", ["card", "list", "list_detail"])
def test_cached_and_direct_icon_geometry_match_across_scroll_and_dpi(
    qapp: Any,
    palette: Dict[str, Any],
    dpr: float,
    card_y: float,
    scale: float,
    mode: str,
) -> None:
    """滚动偏移、缩放档位与非整数 DPR 组合下，缓存帧与直绘帧图标位置一致。"""
    icon = QPixmap(128, 96)
    icon.fill(QColor(16, 24, 32))
    info = _make_file_info(icon)
    delegate = FileCardDelegate()
    delegate._layout_mode = mode
    delegate._card_scale = scale
    if mode == "card":
        w, h = delegate._calc_card_size(CARD_CONFIG, scale)
    elif mode == "list_detail":
        w, h = delegate._calc_list_detail_size(LIST_CONFIG, scale)
    else:
        w, h = delegate._calc_list_size(LIST_CONFIG, scale)
    rect = QRectF(5.0, card_y, float(w), float(h))

    def _render(cached: bool, hovered: bool, progress: float) -> QImage:
        surf = QImage(
            int(math.ceil((w + 20) * dpr)),
            int(math.ceil((card_y + h + 20) * dpr)),
            QImage.Format_RGB32,
        )
        surf.setDevicePixelRatio(dpr)
        surf.fill(QColor(255, 255, 255))
        painter = QPainter(surf)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.TextAntialiasing)
            if cached:
                ok = delegate._paint_row_cached(
                    painter,
                    rect,
                    _FakeIndex(0),
                    info,
                    hovered,
                    False,
                    False,
                    False,
                    None,
                    progress,
                )
                assert ok is True
            elif mode == "card":
                delegate._paint_card(
                    painter,
                    rect,
                    info,
                    hovered,
                    False,
                    True,
                    hover_overlay_progress=progress,
                    preview_opacity=0.0,
                )
            else:
                delegate._paint_list(
                    painter,
                    rect,
                    info,
                    hovered,
                    False,
                    True,
                    hover_overlay_progress=progress,
                    preview_opacity=0.0,
                    show_details=(mode == "list_detail"),
                )
        finally:
            painter.end()
        return surf

    region_y0 = max(0, int(card_y * dpr))
    region_y1 = int(math.ceil((card_y + h) * dpr))
    region = (0, region_y0, int(math.ceil((w + 20) * dpr)), region_y1)
    # 排除底部文字区域（只测 icon 的深色方块），利用 icon 独特蓝灰底色阈值
    def _icon_only_bbox(img: QImage) -> Optional[Tuple[int, int, int, int]]:
        left = top = 10**9
        right = bottom = -1
        for y in range(region[1], min(img.height(), region[3])):
            for x in range(region[0], min(img.width(), region[2])):
                color = img.pixelColor(x, y)
                if color.red() < 25 and color.blue() > color.red() + 10:
                    if x < left:
                        left = x
                    if x > right:
                        right = x
                    if y < top:
                        top = y
                    if y > bottom:
                        bottom = y
        return (left, top, right, bottom) if right >= 0 else None

    idle = _icon_only_bbox(_render(True, False, 0.0))
    hover_mid = _icon_only_bbox(_render(True, True, 0.5))
    hover_end = _icon_only_bbox(_render(True, True, 1.0))
    direct_preview = _icon_only_bbox(_render(False, True, 1.0))
    assert idle is not None
    assert idle == hover_mid == hover_end == direct_preview


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("offset_y", [0.0, 0.2, 1.0 / 3.0, 0.5, 2.0 / 3.0])
@pytest.mark.parametrize("title_height", [18.0, 40.0])
def test_underscore_glyph_never_clipped_across_dpr_and_scroll_offsets(
    qapp: Any,
    dpr: float,
    offset_y: float,
    title_height: float,
) -> None:
    """单行/双行标题中的下划线字符在各 DPR 与亚像素滚动偏移下都必须可见。"""
    text = "_____" if title_height == 18.0 else "_____ _____"
    phys_w = max(1, int(math.ceil(46 * dpr)))
    phys_h = max(1, int(math.ceil((title_height + 20 + offset_y) * dpr)))
    image = QImage(phys_w, phys_h, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.translate(0.0, offset_y)
        painter.setPen(QColor(0, 0, 0))
        paint_two_line_title(
            painter,
            QRectF(0.0, 0.0, 46.0, title_height),
            text,
            10,
            400,
            Qt.AlignHCenter,
        )
    finally:
        painter.end()

    has_ink = any(
        image.pixelColor(x, y).alpha() > 0
        for y in range(image.height())
        for x in range(image.width())
    )
    assert has_ink is True


@pytest.mark.parametrize("dpr", [1.0, 1.25, 1.5, 2.0])
@pytest.mark.parametrize("offset_y", [0.0, 0.2, 1.0 / 3.0, 0.5, 2.0 / 3.0])
def test_list_detail_underscore_never_clipped(
    qapp: Any,
    palette: Dict[str, Any],
    dpr: float,
    offset_y: float,
) -> None:
    """详细条形模式下标题与副标题中的下划线字符在各 DPR 下均不得被裁切。"""
    phys_w = max(1, int(math.ceil(160 * dpr)))
    phys_h = max(1, int(math.ceil((60 + offset_y) * dpr)))
    image = QImage(phys_w, phys_h, QImage.Format_ARGB32_Premultiplied)
    image.setDevicePixelRatio(dpr)
    image.fill(Qt.transparent)
    painter = QPainter(image)
    try:
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.translate(0.0, offset_y)
        FileCardDelegate._draw_list_detail_text(
            painter,
            QRectF(0.0, 0.0, 160.0, 50.0),
            LIST_CONFIG,
            {"name": "_____", "modified": "_____", "size": None, "suffix": "", "is_drive": True},
        )
    finally:
        painter.end()

    ink_rows = [
        y
        for y in range(image.height())
        if any(image.pixelColor(x, y).alpha() > 0 for x in range(image.width()))
    ]
    # 标题行与副标题行各至少有一条不透明下划线像素带
    assert len(ink_rows) >= 2
    assert max(ink_rows) - min(ink_rows) >= int(10 * dpr)
