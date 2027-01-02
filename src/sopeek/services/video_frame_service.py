#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频静帧截取、元信息提取、底部 25% 自适应采样与无遮挡信息栏合成服务。

本模块仅依赖标准库与 ``PySide6.QtGui``（不依赖任何 ``QWidget``），
便于在无界面环境下进行单元测试。
"""

from __future__ import annotations

import math
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetrics, QImage, QPainter, QPainterPath

from sopeek.core.native.bridges.media_probe import (
    FFMPEG_TIMEOUT,
    get_ffmpeg_path,
    get_subprocess_creationflags,
    get_subprocess_startupinfo,
    run_ffprobe_json,
)
from sopeek.utils.app_logger import debug, warning
from sopeek.utils.subprocess_utils import run_with_limited_output

#: 底部信息栏自适应配色仅采样的画面底部比例（靠近底部的 25%）。
BOTTOM_SAMPLE_RATIO: float = 0.25

#: 采样缩略图上限尺寸（加速像素统计并平滑局部噪点）。
_SAMPLE_MAX_W: int = 64
_SAMPLE_MAX_H: int = 16

#: ISO6709 经纬度正则，例如 ``+31.2304+121.4737+010.000/`` 或 ``-33.8688+151.2093/``。
_ISO6709_RE = re.compile(
    r"^\s*([+-]\d+(?:\.\d+)?)([+-]\d+(?:\.\d+)?)(?:[+-]\d+(?:\.\d+)?)?\s*/?\s*$"
)

#: 友好视频编码显示名映射。
_CODEC_LABELS: Dict[str, str] = {
    "h264": "H.264",
    "hevc": "HEVC",
    "h265": "H.265",
    "av1": "AV1",
    "vp9": "VP9",
    "vp8": "VP8",
    "mpeg4": "MPEG-4",
    "mpeg2video": "MPEG-2",
    "prores": "ProRes",
    "mjpeg": "MJPEG",
    "dnxhd": "DNxHD",
}

#: 可按需展示的扩展元信息标签映射（过滤内部技术 tag）。
_EXTRA_TAG_MAP: Tuple[Tuple[Tuple[str, ...], str], ...] = (
    (("title",), "标题"),
    (("artist", "author", "com.apple.quicktime.author"), "作者"),
    (("com.apple.quicktime.software", "software"), "软件"),
    (("encoder",), "编码器"),
    (("comment", "description"), "描述"),
)

#: 信息栏最低 WCAG 主文字对比度。
_MIN_CONTRAST_RATIO: float = 4.5

#: 底部品牌角标文案与缓存图标。
_BRAND_TEXT: str = "由 Sopeek 生成"
_APP_ICON_CACHE: Optional[QImage] = None
_APP_ICON_LOADED: bool = False


def _load_app_icon_image() -> Optional[QImage]:
    """懒加载并缓存 Sopeek 主图标（``SPK-main.png``）。"""
    global _APP_ICON_CACHE, _APP_ICON_LOADED
    if _APP_ICON_LOADED:
        return _APP_ICON_CACHE
    _APP_ICON_LOADED = True
    try:
        from sopeek._paths import icons_dir

        icon_path = icons_dir() / "SPK-main.png"
        if icon_path.is_file():
            img = QImage(str(icon_path))
            if not img.isNull():
                _APP_ICON_CACHE = img
    except Exception:  # noqa: BLE001 - 图标缺失不影响静帧导出
        _APP_ICON_CACHE = None
    return _APP_ICON_CACHE


@dataclass(frozen=True)
class BottomBarPalette:
    """基于视频画面底部 25% 区域自适应生成的底部信息栏配色。"""

    bg: QColor
    divider: QColor
    text_primary: QColor
    text_secondary: QColor
    track_bg: QColor
    track_fill: QColor
    thumb: QColor
    is_dark: bool
    sampled_color: QColor


@dataclass
class VideoFrameMetadata:
    """视频静帧对应的结构化元信息。"""

    file_path: str
    file_name: str
    position_seconds: float = 0.0
    duration_seconds: float = 0.0
    time_label: str = ""
    time_value: str = ""
    location: str = ""
    device: str = ""
    device_params: str = ""
    extra_items: List[Tuple[str, str]] = field(default_factory=list)
    resolution: Optional[Tuple[int, int]] = None
    fps: Optional[float] = None


@dataclass(frozen=True)
class FrameInfoField:
    """导出弹窗中的一个可勾选项定义。"""

    key: str
    label: str
    value: str
    default_checked: bool = True


@dataclass(frozen=True)
class FrameInfoOptions:
    """静帧底部信息栏合成选项。"""

    show_info_bar: bool = True
    selected_keys: Tuple[str, ...] = ()


# ── 时间 / 坐标 / 数值格式化 ─────────────────────────────────────────


def format_media_time(seconds: float) -> str:
    """将秒数格式化为 ``MM:SS`` 或 ``HH:MM:SS``。

    Args:
        seconds: 媒体时间（秒）。

    Returns:
        str: 格式化后的时间字符串。
    """
    total = max(0, int(round(seconds)))
    hours = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}"
    return f"{mins:02d}:{secs:02d}"


def format_precise_media_time(seconds: float) -> str:
    """将秒数格式化为毫秒级精确时间码（``MM:SS.mmm`` 或 ``HH:MM:SS.mmm``）。

    采用整数毫秒拆解，避免浮点四舍五入产生 ``.1000`` 进位错误。

    Args:
        seconds: 媒体时间（秒）。

    Returns:
        str: 精确到小数点后三位的时间码字符串。
    """
    total_ms = max(0, int(round(float(seconds or 0.0) * 1000)))
    total_secs, millis = divmod(total_ms, 1000)
    hours, rem = divmod(total_secs, 3600)
    mins, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{mins:02d}:{secs:02d}.{millis:03d}"
    return f"{mins:02d}:{secs:02d}.{millis:03d}"


def format_frame_index(seconds: float, fps: Optional[float]) -> str:
    """根据时间点的小数秒部分与帧率计算当前秒内的第几帧（1-based）。

    Args:
        seconds: 当前播放定位点（秒）。
        fps: 视频帧率；为空或无效时返回空字符串。

    Returns:
        str: 形如 ``"第 16 帧"`` 的文本；无法计算时返回空字符串。
    """
    if fps is None or fps <= 0.0:
        return ""
    sec = max(0.0, float(seconds or 0.0))
    frac = sec - math.floor(sec)
    max_frame = max(1, int(round(float(fps))))
    frame_in_sec = min(max_frame, int(math.floor(frac * float(fps))) + 1)
    return f"第 {frame_in_sec} 帧"


def format_filename_timestamp(seconds: float) -> str:
    """将秒数格式化为适用于文件名的安全时间戳（如 ``01-23``）。

    Args:
        seconds: 媒体时间（秒）。

    Returns:
        str: 文件名安全时间戳。
    """
    total = max(0, int(round(seconds)))
    hours = total // 3600
    mins = (total % 3600) // 60
    secs = total % 60
    if hours > 0:
        return f"{hours:02d}-{mins:02d}-{secs:02d}"
    return f"{mins:02d}-{secs:02d}"


def _format_bitrate(bitrate: float) -> str:
    """将 bps 格式化为可读码率文本。"""
    if bitrate <= 0:
        return ""
    if bitrate >= 1_000_000:
        return f"{bitrate / 1_000_000:.1f} Mbps"
    if bitrate >= 1000:
        return f"{bitrate / 1000:.0f} Kbps"
    return f"{int(bitrate)} bps"


def _parse_fraction(value: Any) -> Optional[float]:
    """解析 ffprobe 的 ``num/den`` 分数或浮点字符串。"""
    if value in (None, "", "0/0", "N/A"):
        return None
    text = str(value).strip()
    if "/" in text:
        try:
            num_s, den_s = text.split("/", 1)
            num, den = float(num_s), float(den_s)
            if den != 0 and num > 0:
                return num / den
        except ValueError:
            return None
        return None
    try:
        parsed = float(text)
        return parsed if parsed > 0 else None
    except ValueError:
        return None


def parse_iso6709_location(raw: str) -> str:
    """解析 ISO6709 坐标字符串为可读地点坐标。

    支持 ``+31.2304+121.4737+010.000/`` 或 ``-33.8688+151.2093/``；
    若非标准 ISO6709 格式则返回清理后的原文本。

    Args:
        raw: 原始位置标签值。

    Returns:
        str: 可读经纬度或原文本；无效输入返回空字符串。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    match = _ISO6709_RE.match(text)
    if not match:
        return text
    try:
        lat = float(match.group(1))
        lon = float(match.group(2))
    except ValueError:
        return text
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return ""
    lat_hemi = "N" if lat >= 0 else "S"
    lon_hemi = "E" if lon >= 0 else "W"
    return f"{abs(lat):.4f}°{lat_hemi}, {abs(lon):.4f}°{lon_hemi}"


def format_capture_time(raw: str) -> str:
    """将 ISO8601 / QuickTime / 常见时间戳规范化为本地 ``YYYY-MM-DD HH:MM:SS``。

    Args:
        raw: 原始时间标签值。

    Returns:
        str: 格式化后的本地时间字符串；无法解析时返回空字符串。
    """
    text = str(raw or "").strip()
    if not text:
        return ""
    normalized = text.replace("Z", "+00:00")
    # 兼容 QuickTime 常见的无冒号时区偏移，如 +0800
    tz_match = re.search(r"([+-]\d{2})(\d{2})$", normalized)
    if tz_match and ":" not in tz_match.group(0):
        normalized = normalized[: tz_match.start()] + f"{tz_match.group(1)}:{tz_match.group(2)}"
    try:
        dt = datetime.fromisoformat(normalized)
        if dt.tzinfo is not None:
            dt = dt.astimezone()
        return dt.strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        pass
    for fmt in (
        "%Y:%m:%d %H:%M:%S",
        "%Y-%m-%d %H:%M:%S",
        "%Y/%m/%d %H:%M:%S",
        "%Y-%m-%d",
        "%Y",
    ):
        try:
            dt = datetime.strptime(text[:19], fmt)
            return dt.strftime("%Y-%m-%d %H:%M:%S" if "%H" in fmt else "%Y-%m-%d")
        except ValueError:
            continue
    return ""


def _read_file_fallback_time(file_path: str) -> str:
    """读取文件创建/修改时间作为拍摄时间缺失时的回退值。"""
    try:
        st = os.stat(file_path)
    except OSError:
        return ""
    candidates = [t for t in (getattr(st, "st_ctime", 0.0), st.st_mtime) if t and t > 0]
    if not candidates:
        return ""
    chosen = min(candidates)
    try:
        return datetime.fromtimestamp(chosen).strftime("%Y-%m-%d %H:%M:%S")
    except (OSError, OverflowError, ValueError):
        return ""


def _lowercase_tag_dict(raw_tags: Any) -> Dict[str, str]:
    """将 ffprobe tags 字典转为键小写、值去空白的字符串映射。"""
    if not isinstance(raw_tags, dict):
        return {}
    result: Dict[str, str] = {}
    for key, val in raw_tags.items():
        if val is None:
            continue
        k = str(key).strip().lower()
        v = str(val).strip()
        if k and v and k not in result:
            result[k] = v
    return result


# ── 元信息提取 ───────────────────────────────────────────────────────


def extract_video_frame_metadata(
    file_path: str,
    position_seconds: float,
    duration_seconds: float,
    frame_size: Tuple[int, int] = (0, 0),
    probe_payload: Optional[Dict[str, Any]] = None,
) -> VideoFrameMetadata:
    """提取视频静帧对应的结构化元信息。

    拍摄时间按优先级读取内嵌元数据（QuickTime / format / stream / date）；
    缺失时自动回退文件创建/修改时间，并把 ``time_label`` 标注为 ``"文件时间"``。

    Args:
        file_path: 视频文件路径。
        position_seconds: 当前截取的定位点时间（秒）。
        duration_seconds: 视频总时长（秒）。
        frame_size: 实际截取到的图像尺寸 ``(w, h)``。
        probe_payload: 可选的预取 ffprobe JSON（便于测试注入）。

    Returns:
        VideoFrameMetadata: 提取后的元信息对象。
    """
    file_name = Path(file_path).name if file_path else "未知视频"
    pos = max(0.0, float(position_seconds or 0.0))
    dur = max(0.0, float(duration_seconds or 0.0))

    payload = probe_payload
    if payload is None and file_path and os.path.isfile(file_path):
        try:
            payload = run_ffprobe_json(file_path, show_format=True, show_streams=True)
        except Exception as exc:  # noqa: BLE001
            debug(f"[video_frame] ffprobe 元数据提取失败: {exc}")
            payload = None

    format_info = (payload or {}).get("format") or {}
    streams = (payload or {}).get("streams") or []
    video_stream = next(
        (s for s in streams if isinstance(s, dict) and s.get("codec_type") == "video"),
        None,
    )

    if dur <= 0.0:
        try:
            dur = max(0.0, float(format_info.get("duration") or 0.0))
        except (TypeError, ValueError):
            dur = 0.0
    if dur > 0.0 and pos > dur:
        pos = dur

    # 合并标签：format 优先，stream 补缺
    merged_tags = _lowercase_tag_dict(format_info.get("tags"))
    for stream in streams:
        if not isinstance(stream, dict):
            continue
        for k, v in _lowercase_tag_dict(stream.get("tags")).items():
            merged_tags.setdefault(k, v)

    # 1) 拍摄时间（存在则标注「拍摄时间」，缺失则回退文件时间并标注「文件时间」）
    time_label = ""
    time_value = ""
    for time_key in (
        "com.apple.quicktime.creationdate",
        "creation_time",
        "date",
    ):
        raw_time = merged_tags.get(time_key, "")
        formatted = format_capture_time(raw_time)
        if formatted:
            time_label = "拍摄时间"
            time_value = formatted
            break
    if not time_value and file_path and os.path.exists(file_path):
        fallback_time = _read_file_fallback_time(file_path)
        if fallback_time:
            time_label = "文件时间"
            time_value = fallback_time

    # 2) 拍摄地点
    location = ""
    for loc_key in (
        "com.apple.quicktime.location.iso6709",
        "location",
        "location-eng",
        "©xyz",
        "\xa9xyz",
    ):
        raw_loc = merged_tags.get(loc_key, "")
        if raw_loc:
            parsed_loc = parse_iso6709_location(raw_loc)
            if parsed_loc:
                location = parsed_loc
                break

    # 3) 拍摄设备（厂商 + 型号去重拼接）
    make = merged_tags.get("com.apple.quicktime.make") or merged_tags.get("make") or ""
    model = merged_tags.get("com.apple.quicktime.model") or merged_tags.get("model") or ""
    device = ""
    if make and model:
        if model.lower().startswith(make.lower()):
            device = model
        else:
            device = f"{make} {model}"
    elif model or make:
        device = model or make

    # 4) 分辨率与拍摄/视频参数
    resolution: Optional[Tuple[int, int]] = None
    if frame_size and frame_size[0] > 0 and frame_size[1] > 0:
        resolution = (int(frame_size[0]), int(frame_size[1]))
    elif video_stream is not None:
        vw = int(video_stream.get("width") or 0)
        vh = int(video_stream.get("height") or 0)
        if vw > 0 and vh > 0:
            resolution = (vw, vh)

    param_parts: List[str] = []
    detected_fps: Optional[float] = None
    if resolution is not None:
        param_parts.append(f"{resolution[0]}×{resolution[1]}")
    if video_stream is not None:
        fps = (
            _parse_fraction(video_stream.get("avg_frame_rate"))
            or _parse_fraction(video_stream.get("r_frame_rate"))
        )
        if fps:
            detected_fps = float(fps)
            fps_str = f"{fps:.0f}" if abs(fps - round(fps)) < 0.05 else f"{fps:.2f}".rstrip("0").rstrip(".")
            param_parts.append(f"{fps_str}fps")
        raw_codec = str(video_stream.get("codec_name") or "").strip().lower()
        if raw_codec:
            param_parts.append(_CODEC_LABELS.get(raw_codec, raw_codec.upper()))
        raw_br = video_stream.get("bit_rate") or format_info.get("bit_rate")
        try:
            br_text = _format_bitrate(float(raw_br or 0.0))
        except (TypeError, ValueError):
            br_text = ""
        if br_text:
            param_parts.append(br_text)
    device_params = " · ".join(param_parts)

    # 5) 扩展可读元信息
    extra_items: List[Tuple[str, str]] = []
    seen_labels: set[str] = set()
    for keys, label in _EXTRA_TAG_MAP:
        for key in keys:
            val = merged_tags.get(key, "")
            if val and label not in seen_labels:
                # 避免编码器字段与无意义的 Lavf 版本串过长占位
                extra_items.append((label, val))
                seen_labels.add(label)
                break

    return VideoFrameMetadata(
        file_path=file_path,
        file_name=file_name,
        position_seconds=pos,
        duration_seconds=dur,
        time_label=time_label,
        time_value=time_value,
        location=location,
        device=device,
        device_params=device_params,
        extra_items=extra_items,
        resolution=resolution,
        fps=detected_fps,
    )


def build_available_fields(meta: VideoFrameMetadata) -> List[FrameInfoField]:
    """根据当前视频元信息动态生成可勾选项清单。

    Args:
        meta: 视频静帧元信息。

    Returns:
        List[FrameInfoField]: 可供弹窗展示与勾选的字段列表。
    """
    fields: List[FrameInfoField] = []
    if meta.file_name:
        fields.append(FrameInfoField(key="name", label="视频名称", value=meta.file_name))
    if meta.file_path:
        fields.append(FrameInfoField(key="path", label="文件路径", value=meta.file_path))
    if meta.duration_seconds > 0.0 or meta.position_seconds > 0.0:
        cur_tc = format_precise_media_time(meta.position_seconds)
        frame_txt = format_frame_index(meta.position_seconds, meta.fps)
        if meta.duration_seconds > 0.0:
            val = f"{cur_tc} / {format_precise_media_time(meta.duration_seconds)}"
        else:
            val = cur_tc
        if frame_txt:
            val = f"{val} ({frame_txt})"
        fields.append(FrameInfoField(key="progress", label="时间码与模拟进度条", value=val))
    if meta.time_value:
        label = meta.time_label or "文件时间"
        fields.append(FrameInfoField(key="capture_time", label=label, value=meta.time_value))
    if meta.location:
        fields.append(FrameInfoField(key="location", label="拍摄地点", value=meta.location))
    if meta.device:
        fields.append(FrameInfoField(key="device", label="拍摄设备", value=meta.device))
    if meta.device_params:
        fields.append(FrameInfoField(key="params", label="视频参数", value=meta.device_params))
    for label, val in meta.extra_items:
        fields.append(FrameInfoField(key=f"extra:{label}", label=label, value=val))
    return fields


# ── 底部 25% 区域自适应色彩采样 ──────────────────────────────────────


def _srgb_channel_to_linear(c_norm: float) -> float:
    """将归一化 sRGB 通道值转换为线性光强度。"""
    if c_norm <= 0.04045:
        return c_norm / 12.92
    return ((c_norm + 0.055) / 1.055) ** 2.4


def relative_luminance(color: QColor) -> float:
    """计算 ``QColor`` 的 WCAG 相对亮度（0.0=纯黑，1.0=纯白）。"""
    r = _srgb_channel_to_linear(color.redF())
    g = _srgb_channel_to_linear(color.greenF())
    b = _srgb_channel_to_linear(color.blueF())
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast_ratio(c1: QColor, c2: QColor) -> float:
    """计算两种颜色之间的 WCAG 对比度（1.0–21.0）。"""
    l1 = relative_luminance(c1)
    l2 = relative_luminance(c2)
    lighter = max(l1, l2)
    darker = min(l1, l2)
    return (lighter + 0.05) / (darker + 0.05)


def _clamp_channel(val: float) -> int:
    return max(0, min(255, int(round(val))))


def _ensure_contrast(bg: QColor, fg: QColor, *, darken: bool, min_ratio: float = _MIN_CONTRAST_RATIO) -> QColor:
    """沿明度方向微调背景色直至与主文字达到最低对比度。"""
    candidate = QColor(bg)
    step = 0
    while contrast_ratio(candidate, fg) < min_ratio and step < 24:
        h, s, l, a = candidate.getHslF()
        new_l = max(0.0, l - 0.04) if darken else min(1.0, l + 0.04)
        candidate = QColor.fromHslF(max(0.0, h), max(0.0, s), new_l, a)
        step += 1
    return candidate


def sample_bottom_bar_palette(
    source: QImage,
    accent_color: Optional[QColor] = None,
) -> BottomBarPalette:
    """仅采样画面靠近底部 25% 区域并生成自适应高对比度配色。

    Args:
        source: 原始视频静帧图像。
        accent_color: 可选主题强调色（用于进度条填充色并自动校验对比度）。

    Returns:
        BottomBarPalette: 自适应生成的底栏配色。
    """
    if source.isNull() or source.width() <= 0 or source.height() <= 0:
        avg = QColor(24, 24, 28)
    else:
        w = source.width()
        h = source.height()
        y0 = max(0, min(h - 1, int(round(h * (1.0 - BOTTOM_SAMPLE_RATIO)))))
        strip_h = max(1, h - y0)
        bottom_strip = source.copy(0, y0, w, strip_h)
        target_w = min(_SAMPLE_MAX_W, max(1, bottom_strip.width()))
        target_h = min(_SAMPLE_MAX_H, max(1, bottom_strip.height()))
        small = bottom_strip.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        ).convertToFormat(QImage.Format.Format_ARGB32)

        r_sum = 0.0
        g_sum = 0.0
        b_sum = 0.0
        count = 0
        for y in range(small.height()):
            for x in range(small.width()):
                c = small.pixelColor(x, y)
                if c.alpha() <= 0:
                    continue
                weight = c.alphaF()
                r_sum += c.red() * weight
                g_sum += c.green() * weight
                b_sum += c.blue() * weight
                count += weight
        if count > 0:
            avg = QColor(
                _clamp_channel(r_sum / count),
                _clamp_channel(g_sum / count),
                _clamp_channel(b_sum / count),
            )
        else:
            avg = QColor(24, 24, 28)

    # sRGB 感知亮度（0–1），用于直觉化判定底部画面明暗倾向
    perceptual_luma = (0.299 * avg.red() + 0.587 * avg.green() + 0.114 * avg.blue()) / 255.0
    is_dark = perceptual_luma < 0.52

    hue, sat, light, _ = avg.getHslF()
    hue = max(0.0, hue)
    if is_dark:
        # 暗底：保留画面底部色相氛围，适度压低饱和度并确保深沉稳重
        bg_sat = min(0.32, sat * 0.65)
        bg_light = max(0.07, min(0.18, light * 0.72 + 0.04))
        bg = QColor.fromHslF(hue, bg_sat, bg_light, 1.0)
        text_primary = QColor(245, 246, 248)
        bg = _ensure_contrast(bg, text_primary, darken=True)
        text_secondary = QColor(245, 246, 248, 184)
        divider = QColor(255, 255, 255, 36)
        track_bg = QColor(255, 255, 255, 62)
        base_accent = QColor(accent_color) if accent_color and accent_color.isValid() else QColor(110, 190, 255)
        track_fill = _ensure_contrast(base_accent, bg, darken=False, min_ratio=2.8)
        thumb = QColor(255, 255, 255)
    else:
        # 亮底：保留画面底部柔和色调，收敛饱和度并确保干净通透
        bg_sat = min(0.24, sat * 0.55)
        bg_light = max(0.84, min(0.95, light * 0.55 + 0.42))
        bg = QColor.fromHslF(hue, bg_sat, bg_light, 1.0)
        text_primary = QColor(24, 24, 28)
        bg = _ensure_contrast(bg, text_primary, darken=False)
        text_secondary = QColor(24, 24, 28, 178)
        divider = QColor(0, 0, 0, 30)
        track_bg = QColor(0, 0, 0, 44)
        base_accent = QColor(accent_color) if accent_color and accent_color.isValid() else QColor(36, 114, 200)
        track_fill = _ensure_contrast(base_accent, bg, darken=True, min_ratio=3.0)
        thumb = QColor(track_fill)

    return BottomBarPalette(
        bg=bg,
        divider=divider,
        text_primary=text_primary,
        text_secondary=text_secondary,
        track_bg=track_bg,
        track_fill=track_fill,
        thumb=thumb,
        is_dark=is_dark,
        sampled_color=avg,
    )


# ── 静帧截取（MPV 优先，ffmpeg 兜底）────────────────────────────────


def _capture_via_ffmpeg(file_path: str, position_seconds: float, out_path: str) -> bool:
    """当 MPV 截图失败时使用 ffmpeg 抓取指定时间点的单帧 PNG。"""
    if not file_path or not os.path.isfile(file_path):
        return False
    cmd = [
        get_ffmpeg_path(),
        "-hide_banner",
        "-loglevel",
        "error",
        "-ss",
        f"{max(0.0, float(position_seconds)):.3f}",
        "-i",
        file_path,
        "-frames:v",
        "1",
        "-y",
        out_path,
    ]
    try:
        completed = run_with_limited_output(
            cmd,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=FFMPEG_TIMEOUT,
            max_stdout_bytes=64 * 1024,
            max_stderr_bytes=64 * 1024,
            creationflags=get_subprocess_creationflags(),
            startupinfo=get_subprocess_startupinfo(),
        )
        return completed.returncode == 0 and os.path.isfile(out_path) and os.path.getsize(out_path) > 0
    except Exception as exc:  # noqa: BLE001
        warning(f"[video_frame] ffmpeg 兜底截取失败: {exc}")
        return False


def capture_video_frame_to_image(
    mpv_manager: Any,
    file_path: str,
    position_seconds: float,
    component_id: str = "unknown",
    include_subtitles: bool = True,
) -> Optional[QImage]:
    """异步线程内截取当前视频静帧并返回独立 ``QImage`` 副本。

    优先调用 ``mpv_manager.take_screenshot`` 写入临时 PNG；若失败或产出为空
    则回退使用 ``ffmpeg`` 截取对应定位点帧。临时文件会在 ``finally`` 中清理。

    Args:
        mpv_manager: ``MPVManager`` 实例（可为 None，此时直接走 ffmpeg 兜底）。
        file_path: 视频文件路径。
        position_seconds: 当前播放定位点（秒）。
        component_id: 组件标识。
        include_subtitles: 是否包含当前显示的字幕。

    Returns:
        Optional[QImage]: 成功返回独立副本，失败返回 ``None``。
    """
    tmp_path = ""
    try:
        fd, tmp_path = tempfile.mkstemp(prefix="spk_frame_", suffix=".png")
        os.close(fd)

        ok = False
        if mpv_manager is not None and hasattr(mpv_manager, "take_screenshot"):
            try:
                ok = bool(
                    mpv_manager.take_screenshot(
                        tmp_path,
                        include_subtitles=include_subtitles,
                        component_id=component_id,
                    )
                )
            except Exception as exc:  # noqa: BLE001
                warning(f"[video_frame] MPV 截取静帧异常，尝试 ffmpeg 兜底: {exc}")
                ok = False

        if not ok or not os.path.isfile(tmp_path) or os.path.getsize(tmp_path) == 0:
            ok = _capture_via_ffmpeg(file_path, position_seconds, tmp_path)

        if not ok:
            return None

        img = QImage(tmp_path)
        if img.isNull():
            return None
        return img.copy()
    finally:
        if tmp_path and os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


# ── 无遮挡底部信息栏离屏合成 ─────────────────────────────────────────


def _wrap_meta_lines(
    items: List[str],
    metrics: QFontMetrics,
    max_width: int,
    sep: str = "  ·  ",
) -> List[str]:
    """按可用宽度把元信息片段自动折行（优先整项换行）。"""
    if not items:
        return []
    lines: List[str] = []
    current = ""
    for item in items:
        candidate = item if not current else f"{current}{sep}{item}"
        if not current or metrics.horizontalAdvance(candidate) <= max_width:
            current = candidate
        else:
            lines.append(current)
            current = item
    if current:
        lines.append(current)
    return lines


def compose_frame_with_info_bar(
    source: QImage,
    meta: VideoFrameMetadata,
    options: FrameInfoOptions,
    accent_color: Optional[QColor] = None,
    palette_source: Optional[QImage] = None,
) -> QImage:
    """在原始视频静帧下方额外扩展信息区域并绘制选中元信息（绝不遮盖原图）。

    Args:
        source: 待合成的视频帧 ``QImage``（可为纯净帧或已由 MPV/libass 压制字幕的帧）。
        meta: 视频静帧元信息。
        options: 信息栏开关与选中字段键集合。
        accent_color: 可选主题强调色（进度条填充色）。
        palette_source: 可选的底栏配色采样源图像；未提供时使用 ``source``。
            压制字幕时传入无字幕纯净帧可避免字幕颜色干扰底栏配色。

    Returns:
        QImage: 关闭信息栏或无任何选中项时返回原图副本；否则返回高度增加后的合成图。
    """
    if source.isNull():
        return source
    if not options.show_info_bar:
        return source

    selected = set(options.selected_keys or ())
    if not selected:
        return source

    available = {f.key: f for f in build_available_fields(meta)}
    show_name = "name" in selected and "name" in available
    show_path = "path" in selected and "path" in available
    show_progress = "progress" in selected and "progress" in available
    show_time = "capture_time" in selected and "capture_time" in available

    meta_items: List[str] = []
    for key in ("location", "device", "params"):
        if key in selected and key in available:
            meta_items.append(available[key].value)
    for key, field_info in available.items():
        if key.startswith("extra:") and key in selected:
            meta_items.append(f"{field_info.label}: {field_info.value}")

    if not any((show_name, show_path, show_progress, show_time, meta_items)):
        return source

    orig_w = source.width()
    orig_h = source.height()
    sample_img = (
        palette_source
        if (palette_source is not None and not palette_source.isNull())
        else source
    )
    palette = sample_bottom_bar_palette(sample_img, accent_color=accent_color)

    # 针对横屏 480p / 1080p / 4K 与竖屏 1080×1920 的自适应排版比例
    ref_w = max(560, min(orig_w, max(960, int(orig_h * 0.8)))) if orig_h > orig_w else max(560, orig_w)
    scale = max(0.58, min(2.4, ref_w / 1440.0))

    pad_x = max(18, int(round(36 * scale)))
    pad_y = max(14, int(round(26 * scale)))
    row_gap = max(8, int(round(14 * scale)))
    content_w = max(120, orig_w - pad_x * 2)

    title_font = QFont("Microsoft YaHei UI")
    title_font.setPixelSize(max(13, int(round(26 * scale))))
    title_font.setWeight(QFont.Weight.DemiBold)
    title_fm = QFontMetrics(title_font)

    time_font = QFont("Microsoft YaHei UI")
    time_font.setPixelSize(max(11, int(round(19 * scale))))
    time_font.setWeight(QFont.Weight.Medium)
    time_fm = QFontMetrics(time_font)

    meta_font = QFont("Microsoft YaHei UI")
    meta_font.setPixelSize(max(10, int(round(17 * scale))))
    meta_fm = QFontMetrics(meta_font)

    # 品牌角标：与 meta_font 同级偏轻，低干扰融入底栏右下角
    brand_font = QFont("Microsoft YaHei UI")
    brand_font.setPixelSize(max(10, int(round(15 * scale))))
    brand_font.setWeight(QFont.Weight.Normal)
    brand_fm = QFontMetrics(brand_font)
    brand_icon = _load_app_icon_image()
    brand_icon_size = max(12, int(round(18 * scale))) if brand_icon is not None else 0
    brand_gap = max(5, int(round(7 * scale))) if brand_icon is not None else 0
    brand_text_w = brand_fm.horizontalAdvance(_BRAND_TEXT)
    brand_w = brand_icon_size + brand_gap + brand_text_w
    brand_h = max(brand_fm.height(), brand_icon_size)
    brand_color = (
        QColor(245, 246, 248, 148) if palette.is_dark else QColor(24, 24, 28, 138)
    )

    # 预计算各行高度
    has_header = show_name or show_time
    header_h = max(title_fm.height() if show_name else 0, time_fm.height() if show_time else 0)
    path_h = meta_fm.height() + max(2, int(round(4 * scale))) if show_path else 0
    progress_h = max(20, int(round(28 * scale))) if show_progress else 0
    track_h = max(4, int(round(6 * scale)))
    thumb_r = max(5, int(round(8 * scale)))

    meta_lines = _wrap_meta_lines(meta_items, meta_fm, content_w)
    meta_line_h = max(meta_fm.height() + max(2, int(round(4 * scale))), brand_h)
    meta_block_h = len(meta_lines) * meta_line_h

    # 判断品牌角标能否与元信息末行同行右对齐，否则另起一行右对齐避免拥挤重叠
    brand_inline_gap = max(16, int(round(28 * scale)))
    brand_inline_with_meta = bool(meta_lines) and (
        meta_fm.horizontalAdvance(meta_lines[-1]) + brand_inline_gap + brand_w <= content_w
    )

    blocks: List[int] = []
    if has_header:
        blocks.append(header_h)
    if show_path:
        blocks.append(path_h)
    if show_progress:
        blocks.append(progress_h)
    if meta_lines:
        blocks.append(meta_block_h)
    if not brand_inline_with_meta:
        blocks.append(brand_h)

    bar_h = pad_y * 2 + sum(blocks) + row_gap * max(0, len(blocks) - 1)

    canvas = QImage(orig_w, orig_h + bar_h, QImage.Format.Format_ARGB32_Premultiplied)
    canvas.fill(palette.bg)

    painter = QPainter(canvas)
    try:
        # 1) 原始静帧逐像素无遮挡绘制于顶部
        painter.drawImage(0, 0, source)

        # 2) 底部扩展信息栏（从 orig_h 开始）
        painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing, True)
        painter.fillRect(QRectF(0, orig_h, orig_w, bar_h), palette.bg)

        # 1px 柔和分隔线（严格绘制在信息栏首行 y=orig_h 内，避免抗锯齿渗入原画面末行）
        painter.fillRect(QRectF(0, orig_h, orig_w, 1), palette.divider)

        cur_y = float(orig_h + pad_y)

        # 行 1：视频名称（左） + 拍摄时间/文件时间（右）
        if has_header:
            time_text = ""
            time_w = 0
            if show_time:
                label = meta.time_label or "文件时间"
                time_text = f"{label}: {meta.time_value}"
                time_w = time_fm.horizontalAdvance(time_text)

            if show_name:
                gap = max(12, int(round(20 * scale))) if show_time else 0
                name_max_w = max(80, content_w - time_w - gap)
                elided_name = title_fm.elidedText(
                    meta.file_name,
                    Qt.TextElideMode.ElideMiddle,
                    name_max_w,
                )
                painter.setFont(title_font)
                painter.setPen(palette.text_primary)
                painter.drawText(
                    QRectF(pad_x, cur_y, name_max_w, header_h),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    elided_name,
                )

            if show_time and time_text:
                painter.setFont(time_font)
                painter.setPen(palette.text_secondary)
                align = Qt.AlignmentFlag.AlignRight if show_name else Qt.AlignmentFlag.AlignLeft
                x_pos = pad_x + content_w - time_w if show_name else pad_x
                draw_w = max(time_w, 1) if show_name else content_w
                painter.drawText(
                    QRectF(x_pos, cur_y, draw_w, header_h),
                    align | Qt.AlignmentFlag.AlignVCenter,
                    time_text,
                )
            cur_y += header_h + row_gap

        # 文件路径行（使用中间省略，确保结尾文件名始终完整可读）
        if show_path:
            path_text = meta.file_path
            elided_path = meta_fm.elidedText(
                path_text,
                Qt.TextElideMode.ElideMiddle,
                content_w,
            )
            painter.setFont(meta_font)
            painter.setPen(palette.text_secondary)
            painter.drawText(
                QRectF(pad_x, cur_y, content_w, path_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                elided_path,
            )
            cur_y += path_h + row_gap

        # 行 2：毫秒级精确时间码（含当前秒内帧号）/ 总时长 + 模拟进度条
        if show_progress:
            left_t = format_precise_media_time(meta.position_seconds)
            frame_txt = format_frame_index(meta.position_seconds, meta.fps)
            if frame_txt:
                left_t = f"{left_t}  ·  {frame_txt}"
            right_t = format_precise_media_time(meta.duration_seconds) if meta.duration_seconds > 0 else "--:--.---"
            ratio = (
                max(0.0, min(1.0, meta.position_seconds / meta.duration_seconds))
                if meta.duration_seconds > 0
                else 0.0
            )
            painter.setFont(time_font)
            painter.setPen(palette.text_primary)
            left_w = max(time_fm.horizontalAdvance(left_t), time_fm.horizontalAdvance("00:00.000"))
            right_w = max(time_fm.horizontalAdvance(right_t), time_fm.horizontalAdvance("00:00.000"))
            t_gap = max(12, int(round(18 * scale)))

            painter.drawText(
                QRectF(pad_x, cur_y, left_w, progress_h),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                left_t,
            )
            painter.setPen(palette.text_secondary)
            painter.drawText(
                QRectF(pad_x + content_w - right_w, cur_y, right_w, progress_h),
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                right_t,
            )

            track_x = float(pad_x + left_w + t_gap)
            track_w = max(40.0, float(content_w - left_w - right_w - t_gap * 2))
            track_y = cur_y + (progress_h - track_h) / 2.0
            track_radius = track_h / 2.0

            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(palette.track_bg)
            painter.drawRoundedRect(QRectF(track_x, track_y, track_w, track_h), track_radius, track_radius)

            fill_w = track_w * ratio
            if fill_w > 0.5:
                painter.setBrush(palette.track_fill)
                painter.drawRoundedRect(QRectF(track_x, track_y, fill_w, track_h), track_radius, track_radius)

            # 模拟播放头圆点
            cx = track_x + fill_w
            cy = cur_y + progress_h / 2.0
            painter.setBrush(palette.thumb)
            painter.drawEllipse(QRectF(cx - thumb_r, cy - thumb_r, thumb_r * 2, thumb_r * 2))
            cur_y += progress_h + row_gap

        # 行 3+：拍摄地点 / 拍摄设备 / 视频参数 / 其他扩展元信息
        def _draw_brand_badge(row_top: float, row_height: float) -> None:
            bx = float(pad_x + content_w - brand_w)
            if brand_icon is not None and brand_icon_size > 0:
                iy = row_top + (row_height - brand_icon_size) / 2.0
                icon_rect = QRectF(bx, iy, brand_icon_size, brand_icon_size)
                painter.save()
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
                painter.setOpacity(0.9)
                clip = QPainterPath()
                rad = max(2.0, brand_icon_size * 0.22)
                clip.addRoundedRect(icon_rect, rad, rad)
                painter.setClipPath(clip)
                painter.drawImage(icon_rect, brand_icon)
                painter.restore()
                bx += brand_icon_size + brand_gap
            painter.setFont(brand_font)
            painter.setPen(brand_color)
            painter.drawText(
                QRectF(bx, row_top, brand_text_w + 1, row_height),
                Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                _BRAND_TEXT,
            )

        if meta_lines:
            painter.setFont(meta_font)
            painter.setPen(palette.text_secondary)
            for idx, line in enumerate(meta_lines):
                is_last = idx == len(meta_lines) - 1
                avail_w = (
                    max(40, content_w - brand_w - brand_inline_gap)
                    if (is_last and brand_inline_with_meta)
                    else content_w
                )
                elided_line = meta_fm.elidedText(line, Qt.TextElideMode.ElideRight, avail_w)
                painter.drawText(
                    QRectF(pad_x, cur_y, avail_w, meta_line_h),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    elided_line,
                )
                if is_last and brand_inline_with_meta:
                    _draw_brand_badge(cur_y, meta_line_h)
                    painter.setFont(meta_font)
                    painter.setPen(palette.text_secondary)
                cur_y += meta_line_h
            if not brand_inline_with_meta:
                cur_y += row_gap
                _draw_brand_badge(cur_y, brand_h)
        else:
            _draw_brand_badge(cur_y, brand_h)
    finally:
        painter.end()

    return canvas
