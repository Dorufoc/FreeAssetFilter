"""Tests for cover_palette_extractor and fluid background achromatic drift guard."""

from __future__ import annotations

import math

import pytest
from PySide6.QtCore import QBuffer, QIODevice
from PySide6.QtGui import QColor, QImage, QPainter

from sopeek.core.preview import cover_palette_extractor as cpe
from sopeek.ui.components.styled_fluid_background import StyledFluidBackground
from sopeek.ui.layout.preview.video_player_layout import VideoPlayerLayout


def _make_image(width: int, height: int, fill: QColor) -> QImage:
    img = QImage(width, height, QImage.Format.Format_RGBA8888)
    img.fill(fill)
    return img


def _image_to_png_bytes(img: QImage) -> bytes:
    buf = QBuffer()
    buf.open(QIODevice.OpenModeFlag.WriteOnly)
    img.save(buf, "PNG")
    return bytes(buf.data())


def _qcolor_to_oklch(c: QColor) -> tuple[float, float, float]:
    L, a, b = cpe._srgb_scalar_to_oklab(c.redF(), c.greenF(), c.blueF())
    C = math.hypot(a, b)
    H = math.degrees(math.atan2(b, a)) % 360.0
    return (L, C, H)


def test_invalid_and_empty_inputs_return_empty_list(qapp) -> None:
    assert cpe.extract_cover_palette(b"") == []
    assert cpe.extract_cover_palette(b"not-an-image") == []
    assert cpe.extract_palette_from_qimage(QImage()) == []

    transparent = _make_image(64, 64, QColor(0, 0, 0, 0))
    assert cpe.extract_palette_from_qimage(transparent) == []


def test_deterministic_five_valid_colors(qapp) -> None:
    img = _make_image(128, 128, QColor(245, 245, 245))
    painter = QPainter(img)
    painter.fillRect(20, 20, 44, 88, QColor(210, 45, 60))
    painter.fillRect(64, 20, 44, 88, QColor(40, 120, 210))
    painter.end()

    p1 = cpe.extract_palette_from_qimage(img)
    p2 = cpe.extract_palette_from_qimage(img)
    assert len(p1) == 5
    assert all(isinstance(c, QColor) and c.isValid() for c in p1)
    assert [c.rgba() for c in p1] == [c.rgba() for c in p2]


def test_tiny_corner_noise_does_not_hijack_primary(qapp) -> None:
    img = _make_image(120, 120, QColor(32, 110, 195))
    painter = QPainter(img)
    # 约 0.7% 面积的刺眼纯红噪点放在角落
    painter.fillRect(0, 0, 10, 10, QColor(255, 10, 10))
    painter.end()

    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    # 主色（Slot 0）仍应是蓝色系而非被角落 0.7% 红点劫持
    primary = pal[0]
    assert primary.blue() > primary.red() + 40


def test_white_background_does_not_wash_out_vivid_subject(qapp) -> None:
    # 72% 纯白底 + 28% 居中鲜红主体（模拟白底插画/专辑封面）
    img = _make_image(128, 128, QColor(252, 252, 252))
    painter = QPainter(img)
    painter.fillRect(30, 30, 68, 68, QColor(215, 36, 48))
    painter.end()

    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    L0, C0, _ = _qcolor_to_oklch(pal[0])
    assert C0 >= 0.06
    assert pal[0].red() > pal[0].blue() + 30
    assert L0 < 0.75


def test_dark_background_with_colored_subject_avoids_pitch_black(qapp) -> None:
    # 76% 纯黑底 + 24% 居中青蓝霓虹主体
    img = _make_image(128, 128, QColor(5, 5, 8))
    painter = QPainter(img)
    painter.fillRect(32, 32, 62, 62, QColor(30, 165, 220))
    painter.end()

    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    lumas = [_qcolor_to_oklch(c)[0] for c in pal[:4]]
    assert max(lumas) >= 0.55
    assert min(lumas) >= 0.18
    assert max(lumas) - min(lumas) >= 0.24
    assert pal[0].blue() > pal[0].red() + 25


@pytest.mark.parametrize(
    "solid_color",
    [
        QColor(200, 28, 36),
        QColor(35, 130, 200),
        QColor(70, 155, 65),
        QColor(235, 185, 45),
    ],
)
def test_single_color_cover_maintains_luma_contrast_and_separation(
    qapp, solid_color: QColor
) -> None:
    img = _make_image(96, 96, solid_color)
    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    lchs = [_qcolor_to_oklch(c) for c in pal[:4]]
    lumas = [x[0] for x in lchs]
    # 明度跨度充足，彻底杜绝“整体明度过于平均”
    assert max(lumas) - min(lumas) >= 0.24
    # Deep Anchor (Slot 3) 显著暗于 Luminous Accent (Slot 2)
    assert lchs[2][0] - lchs[3][0] >= 0.24
    # 前 4 个 GPU 槽位无完全重复色
    assert len({c.rgba() for c in pal[:4]}) == 4


def test_red_cover_highlight_shifts_warm_not_barbie_pink(qapp) -> None:
    img = _make_image(96, 96, QColor(205, 24, 30))
    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    _, _, accent_h = _qcolor_to_oklch(pal[2])
    # 红色高光应偏暖红/炽橙 (20°..75°)，绝不滑向冷玫粉 (330°..10°)
    assert 20.0 <= accent_h <= 80.0


def test_red_green_split_cover_avoids_muddy_base_gradient(qapp) -> None:
    img = _make_image(128, 128, QColor(210, 50, 45))
    painter = QPainter(img)
    painter.fillRect(64, 0, 64, 128, QColor(45, 165, 75))
    painter.end()

    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    c0 = _qcolor_to_oklch(pal[0])
    c1 = _qcolor_to_oklch(pal[1])
    # Slot 0 与 Slot 1 在基底渐变中直接线性混合，色度保留率不应跌入脏泥区
    assert cpe._mix_chroma_retention(c0, c1) >= 0.54


def test_airy_pastel_rainbow_does_not_collapse_to_single_mud_hue(qapp) -> None:
    # 模拟灰白底 + 淡粉 + 淡青 + 淡紫的珍珠彩虹封面
    img = _make_image(128, 128, QColor(228, 226, 224))
    painter = QPainter(img)
    painter.fillRect(22, 24, 28, 80, QColor(235, 200, 212))  # 淡粉
    painter.fillRect(50, 24, 28, 80, QColor(196, 226, 236))  # 淡青
    painter.fillRect(78, 24, 28, 80, QColor(214, 204, 236))  # 淡紫
    painter.end()

    pal = cpe.extract_palette_from_qimage(img)
    assert len(pal) == 5
    lchs = [_qcolor_to_oklch(c) for c in pal[:4]]
    # 应提取出明显不同的多个色相，而不是全部坍缩成单一灰黄
    hues = [x[2] for x in lchs]
    max_hue_sep = max(cpe._hue_diff(hues[i], hues[j]) for i in range(4) for j in range(i + 1, 4))
    assert max_hue_sep >= 40.0


def test_monochrome_covers_stay_clean_neutral_silk_tones(qapp) -> None:
    # 1) 黑底白字极简封面
    dark_mono = _make_image(128, 128, QColor(8, 8, 8))
    painter = QPainter(dark_mono)
    painter.fillRect(36, 48, 56, 32, QColor(245, 245, 245))
    painter.end()

    pal_d = cpe.extract_palette_from_qimage(dark_mono)
    assert len(pal_d) == 5
    assert all(c.hsvSaturation() <= 30 for c in pal_d)
    lumas_d = [_qcolor_to_oklch(c)[0] for c in pal_d[:4]]
    assert min(lumas_d) >= 0.18 and max(lumas_d) <= 0.70
    assert max(lumas_d) - min(lumas_d) >= 0.25

    # 2) 白底黑字极简封面
    light_mono = _make_image(128, 128, QColor(248, 248, 248))
    painter = QPainter(light_mono)
    painter.fillRect(42, 42, 44, 44, QColor(12, 12, 12))
    painter.end()

    pal_l = cpe.extract_palette_from_qimage(light_mono)
    assert len(pal_l) == 5
    assert all(c.hsvSaturation() <= 30 for c in pal_l)
    # 偏白极简封面整体应明显亮于偏黑极简封面
    assert _qcolor_to_oklch(pal_l[0])[0] > _qcolor_to_oklch(pal_d[0])[0] + 0.15


def test_video_player_layout_delegation_accepts_png_bytes(qapp) -> None:
    img = _make_image(96, 96, QColor(45, 110, 190))
    png_bytes = _image_to_png_bytes(img)
    pal = VideoPlayerLayout._extract_palette_from_cover(png_bytes)
    assert len(pal) == 5
    assert all(isinstance(c, QColor) and c.isValid() for c in pal)


def test_fluid_background_achromatic_drift_does_not_tint_red(qapp) -> None:
    class _SpyGPU:
        def __init__(self) -> None:
            self.last_palette: list[QColor] = []

        def update_uniforms(self, **kwargs) -> None:
            self.last_palette = list(kwargs.get("palette", []))

    bg = StyledFluidBackground()
    gray_palette = [
        QColor(90, 90, 90),
        QColor(115, 115, 115),
        QColor(150, 150, 150),
        QColor(55, 55, 55),
        QColor(100, 100, 100),
    ]
    bg.set_custom_colors(gray_palette)
    spy = _SpyGPU()
    bg._gpu_widget = spy  # type: ignore[assignment]
    # 呼吸相位 = 0.25 -> sin(pi/2) = +1.0（旧实现此处会把纯灰漂成饱和度 10 的红色）
    state = bg._create_time_state()._replace(palette_phase=0.25)
    bg._time_state = state
    bg._sync_gpu_widget()

    assert len(spy.last_palette) == 5
    for c in spy.last_palette:
        assert c.hsvSaturation() == 0
    bg._gpu_widget = None
    bg.unload()
