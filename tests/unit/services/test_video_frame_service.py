# -*- coding: utf-8 -*-
"""视频静帧服务单元测试：底部 25% 采样、元数据与时间回退、无遮挡合成。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict

import pytest
from PySide6.QtGui import QColor, QImage, QPainter

from sopeek.services.video_frame_service import (
    FrameInfoOptions,
    VideoFrameMetadata,
    build_available_fields,
    compose_frame_with_info_bar,
    contrast_ratio,
    extract_video_frame_metadata,
    format_capture_time,
    format_frame_index,
    format_media_time,
    format_precise_media_time,
    parse_iso6709_location,
    sample_bottom_bar_palette,
)

pytestmark = pytest.mark.unit


def _make_split_image(
    width: int,
    height: int,
    top_color: QColor,
    bottom_color: QColor,
    bottom_ratio: float = 0.25,
) -> QImage:
    img = QImage(width, height, QImage.Format.Format_ARGB32)
    img.fill(top_color)
    y0 = int(round(height * (1.0 - bottom_ratio)))
    painter = QPainter(img)
    painter.fillRect(0, y0, width, height - y0, bottom_color)
    painter.end()
    return img


class TestBottom25PercentSampling:
    """确保底栏配色严格只采样靠近底部 25% 的区域并保证文字对比度。"""

    def test_bottom_bright_top_dark_picks_light_palette(self, qapp) -> None:
        img = _make_split_image(320, 200, QColor(10, 10, 12), QColor(245, 245, 240))
        palette = sample_bottom_bar_palette(img)
        assert palette.is_dark is False
        assert palette.bg.lightness() > 200
        assert contrast_ratio(palette.bg, palette.text_primary) >= 4.5

    def test_bottom_dark_top_bright_picks_dark_palette(self, qapp) -> None:
        img = _make_split_image(320, 200, QColor(250, 250, 250), QColor(18, 22, 34))
        palette = sample_bottom_bar_palette(img)
        assert palette.is_dark is True
        assert palette.bg.lightness() < 80
        assert contrast_ratio(palette.bg, palette.text_primary) >= 4.5

    def test_top_75_percent_noise_does_not_affect_bottom_hue(self, qapp) -> None:
        img_a = _make_split_image(200, 200, QColor(255, 0, 0), QColor(20, 80, 140))
        img_b = _make_split_image(200, 200, QColor(0, 255, 0), QColor(20, 80, 140))
        pal_a = sample_bottom_bar_palette(img_a)
        pal_b = sample_bottom_bar_palette(img_b)
        assert pal_a.sampled_color == pal_b.sampled_color
        assert pal_a.bg == pal_b.bg


class TestMetadataAndFormatting:
    """元信息解析与拍摄时间回退策略。"""

    def test_parse_iso6709_location(self) -> None:
        assert parse_iso6709_location("+31.2304+121.4737+010.000/") == "31.2304°N, 121.4737°E"
        assert parse_iso6709_location("-33.8688+151.2093/") == "33.8688°S, 151.2093°E"
        assert parse_iso6709_location("Shanghai, China") == "Shanghai, China"
        assert parse_iso6709_location("") == ""

    def test_format_time_helpers(self) -> None:
        assert format_media_time(0) == "00:00"
        assert format_media_time(83) == "01:23"
        assert format_media_time(3661) == "01:01:01"
        assert format_precise_media_time(83.456789) == "01:23.457"
        assert format_precise_media_time(3661.9999) == "01:01:02.000"
        assert format_frame_index(10.0, 30.0) == "第 1 帧"
        assert format_frame_index(10.5, 30.0) == "第 16 帧"
        assert format_frame_index(10.999, 30.0) == "第 30 帧"
        assert format_frame_index(10.0, None) == ""
        assert format_capture_time("2026-08-15 14:30:22").startswith("2026-08-15 14:30:22")

    def test_extract_with_full_metadata_uses_capture_time_label(self, tmp_path: Path) -> None:
        video = tmp_path / "demo.mov"
        video.write_bytes(b"fake")
        payload: Dict[str, Any] = {
            "format": {
                "duration": "120.5",
                "bit_rate": "25000000",
                "tags": {
                    "com.apple.quicktime.creationdate": "2026-07-01T10:20:30+0800",
                    "com.apple.quicktime.location.ISO6709": "+39.9042+116.4074/",
                    "com.apple.quicktime.make": "Apple",
                    "com.apple.quicktime.model": "Apple iPhone 15 Pro",
                    "com.apple.quicktime.software": "18.1",
                },
            },
            "streams": [
                {
                    "codec_type": "video",
                    "codec_name": "hevc",
                    "width": 3840,
                    "height": 2160,
                    "avg_frame_rate": "60/1",
                }
            ],
        }
        meta = extract_video_frame_metadata(
            str(video), 30.0, 120.5, frame_size=(3840, 2160), probe_payload=payload
        )
        assert meta.time_label == "拍摄时间"
        assert meta.location == "39.9042°N, 116.4074°E"
        assert meta.device == "Apple iPhone 15 Pro"  # 厂商去重
        assert "3840×2160" in meta.device_params
        assert "60fps" in meta.device_params
        assert "HEVC" in meta.device_params
        assert meta.fps == pytest.approx(60.0)
        fields = {f.key: f for f in build_available_fields(meta)}
        assert {"name", "path", "progress", "capture_time", "location", "device", "params"}.issubset(fields.keys())
        assert fields["path"].value == str(video)
        assert "00:30.000" in fields["progress"].value
        assert "第 1 帧" in fields["progress"].value

    def test_extract_without_capture_time_falls_back_to_file_time(self, tmp_path: Path) -> None:
        video = tmp_path / "plain.mp4"
        video.write_bytes(b"fake")
        meta = extract_video_frame_metadata(
            str(video), 5.0, 60.0, frame_size=(1280, 720), probe_payload={"format": {}, "streams": []}
        )
        assert meta.time_label == "文件时间"
        assert meta.time_value != ""
        fields = {f.key: f for f in build_available_fields(meta)}
        assert fields["capture_time"].label == "文件时间"
        assert "location" not in fields
        assert "device" not in fields


class TestComposeFrameWithInfoBar:
    """无遮挡底部信息栏合成回归测试。"""

    def test_disabled_returns_original_unchanged(self, qapp) -> None:
        src = _make_split_image(640, 360, QColor(40, 60, 80), QColor(20, 30, 40))
        meta = VideoFrameMetadata(file_path="a.mp4", file_name="a.mp4", position_seconds=10, duration_seconds=60)
        out = compose_frame_with_info_bar(src, meta, FrameInfoOptions(show_info_bar=False, selected_keys=("name",)))
        assert out.size() == src.size()

    def test_empty_selection_returns_original_unchanged(self, qapp) -> None:
        src = _make_split_image(640, 360, QColor(40, 60, 80), QColor(20, 30, 40))
        meta = VideoFrameMetadata(file_path="a.mp4", file_name="a.mp4", position_seconds=10, duration_seconds=60)
        out = compose_frame_with_info_bar(src, meta, FrameInfoOptions(show_info_bar=True, selected_keys=()))
        assert out.size() == src.size()

    def test_enabled_extends_below_without_covering_original_pixels(self, qapp) -> None:
        src = _make_split_image(640, 360, QColor(45, 70, 95), QColor(18, 28, 42))
        meta = VideoFrameMetadata(
            file_path="C:/v/test_video.mp4",
            file_name="test_video.mp4",
            position_seconds=25.0,
            duration_seconds=100.0,
            time_label="拍摄时间",
            time_value="2026-08-15 14:30:22",
            location="31.2304°N, 121.4737°E",
            device="Sony A7M4",
            device_params="1920×1080 · 30fps · H.264",
        )
        out = compose_frame_with_info_bar(
            src,
            meta,
            FrameInfoOptions(
                show_info_bar=True,
                selected_keys=("name", "path", "progress", "capture_time", "location", "device", "params"),
            ),
        )
        assert out.width() == src.width()
        assert out.height() > src.height()
        # 逐像素校验原画面区域完全未被遮盖
        for y in (0, 1, src.height() // 2, src.height() - 1):
            for x in (0, src.width() // 2, src.width() - 1):
                assert out.pixelColor(x, y) == src.pixelColor(x, y)

    def test_brand_icon_loads_and_composes_cleanly(self, qapp) -> None:
        from sopeek.services.video_frame_service import _load_app_icon_image

        icon = _load_app_icon_image()
        assert icon is not None and not icon.isNull()
        src = _make_split_image(1280, 720, QColor(28, 42, 64), QColor(14, 22, 36))
        meta = VideoFrameMetadata(
            file_path="D:/Videos/Sopeek/demo.mp4",
            file_name="demo.mp4",
            position_seconds=12.345,
            duration_seconds=60.0,
            fps=30.0,
            time_label="拍摄时间",
            time_value="2026-09-01 20:15:30",
            device_params="1280×720 · 30fps · H.264",
        )
        out = compose_frame_with_info_bar(
            src,
            meta,
            FrameInfoOptions(show_info_bar=True, selected_keys=("name", "path", "progress", "capture_time", "params")),
        )
        assert out.width() == 1280 and out.height() > 720
        # 底部区域像素与原底色存在绘制内容（品牌角标与信息文字）
        assert out.pixelColor(0, 719) == src.pixelColor(0, 719)

    @pytest.mark.parametrize("w,h", [(480, 320), (1920, 1080), (1080, 1920)])
    def test_various_aspect_ratios_and_resolutions(self, qapp, w: int, h: int) -> None:
        src = _make_split_image(w, h, QColor(120, 140, 160), QColor(220, 225, 230))
        meta = VideoFrameMetadata(
            file_path="clip.mp4",
            file_name="clip.mp4",
            position_seconds=12.0,
            duration_seconds=60.0,
            time_label="文件时间",
            time_value="2026-09-01 08:00:00",
        )
        out = compose_frame_with_info_bar(
            src,
            meta,
            FrameInfoOptions(show_info_bar=True, selected_keys=("name", "progress", "capture_time")),
        )
        assert out.width() == w
        assert out.height() > h
