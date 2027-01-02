#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
FileCardDelegate — 文件卡片委托，视觉风格精确匹配 StyledInfoCard。

两种模式：
- card (grid): 宽>高，icon 在上，文字在下
- list (horizontal): 高<宽，icon 在左，文字在右

常规状态颜色从 tm 获取；预览态光效使用独立的安全色板（只继承强调色色相）。
"""

import math
import os
from collections import OrderedDict
from typing import Any, Dict, Optional

from sopeek.utils.app_logger import debug

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QModelIndex,
    QPointF,
    QRect,
    QRectF,
    QSize,
    Qt,
    QVariantAnimation,
)
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import QStyledItemDelegate, QStyle, QStyleOptionViewItem

from theme import tm

import time

from sopeek.core.managers.frame_scheduler import frame_scheduler
from sopeek.utils.perf_metrics import begin_frame, end_frame

from components.file_list_model import (
    FileNameRole,
    FilePathRole,
    IsDirRole,
    FileSizeRole,
    ModifiedRole,
    SuffixRole,
    IsSelectedRole,
    IsPreviewingRole,
    IconPixmapRole,
    CardWidthRole,
    IsDriveRole,
    DriveUsageRole,
    SizeCalculatingRole,
    HasThumbnailRole,
    TypeIconPixmapRole,
)
from sopeek.ui.components.styled_progress_circle import StyledProgressCircle
from components.file_card_core import (
    MEDIA_ICON_SCALE,
    PREVIEW_EDGE_FADE_MS,
    PREVIEW_EDGE_PERIOD_S,
    PREVIEW_EDGE_WIDTH,
    PREVIEW_FPS,
    PREVIEW_ISOLATION_RING_ALPHA_DARK,
    PREVIEW_ISOLATION_RING_ALPHA_LIGHT,
    PREVIEW_ISOLATION_RING_WIDTH_DARK,
    PREVIEW_ISOLATION_RING_WIDTH_LIGHT,
    PREVIEW_SHEEN_ALPHA_PEAK_DARK,
    PREVIEW_SHEEN_ALPHA_PEAK_LIGHT,
    PREVIEW_SHEEN_ANGLE_DEG,
    PREVIEW_SHEEN_BAND_RATIO,
    PREVIEW_SHEEN_EASING,
    PREVIEW_SHEEN_PERIOD_S,
    PREVIEW_SHEEN_SWEEP_S,
    PreviewEffectRenderer,
    build_preview_palette,
    clear_card_text_caches,
    format_file_size,
    get_card_font,
    get_card_font_metrics,
    layout_card_title,
    make_preview_gradient,
    make_preview_sheen,
    paint_thumbnail_type_badge,
    paint_two_line_title,
)

# 图标相对 media 区域的放大系数：>1 时图标超出 media 区域边界绘制，视觉更大。
# 现与 StyledInfoCard 共用 components.file_card_core 中的单一参数。
_MEDIA_ICON_SCALE: float = MEDIA_ICON_SCALE

# hover 图标缩放动画总开关已于 2026-10 审查后移除（此前的实现为 hover 时按行
# 驱动 media_scale 进度、每帧重绘）：相关动画对象、Property 与绘制参数一并删除，
# 保留 _ICON_SCALE_* 阶梯缓存供普通图标绘制使用。

# ── 卡片状态过渡动画（默认 ↔ 池中 ↔ 预览中 ↔ 框选选中）────────────────────
_STATE_IN_POOL: int = 1        # 状态位：已在文件池
_STATE_PREVIEWING: int = 2     # 状态位：预览中
_STATE_BOX_SELECTED: int = 4   # 状态位：框选选中（不触发预览，虚线边框标识）
_STATE_ANIM_DURATION_MS: int = 200   # 状态过渡时长
_STATE_ANIM_INTERVAL_MS: int = 16    # 动画帧间隔（历史值，现由帧调度器按 _HOVER_FPS 驱动）
_HOVER_ANIM_DURATION_MS: int = 120   # hover 覆盖层过渡时长（比状态过渡短）
#: hover / 预览渐变等"装饰性"过渡的目标帧率。
#:
#: 它们每帧都会让整行卡片重绘（一次格子绘制 ~0.3ms，几十个可见格子就是
#: 十几毫秒），按显示帧率（240Hz）跑会把主线程占满、交互延迟飙到 40ms+。
#: 60Hz 对人眼已完全连贯，且让出时间给输入处理。
_HOVER_FPS: float = 120.0
#: 预览态渐变边框旋转的目标帧率（120Hz 屏幕下顺滑旋转，60Hz 屏幕自动按面板节流）。
_DECOR_FPS: float = 120.0
#: hover 覆盖层动画中间帧的行缓存进度量化级数（1/64 步长，覆盖层最大 alpha
#: 仅约 0.247，量化误差不可见）。
_HOVER_CACHE_STEPS: int = 64
#: `_paint_row_cached` 行缓存键中 hover 覆盖层进度的下标（供中间帧清理使用）。
_ROW_KEY_HOVER_PROGRESS_INDEX: int = 17

# ── 预览态动效参数：唯一来源是 components.file_card_core，此处保留旧导入名兼容 ──
# 选择器委托与储存池 StyledInfoCard 共用同一组旋转周期、淡变时长、双环描边
# 宽度/隔离环颜色、扫光周期/时长/角度/带宽/峰值以及 InOutSine 缓动，避免漂移。
_PREVIEW_EDGE_PERIOD_S: float = PREVIEW_EDGE_PERIOD_S
_PREVIEW_EDGE_FADE_MS: int = PREVIEW_EDGE_FADE_MS
_PREVIEW_EDGE_WIDTH: float = PREVIEW_EDGE_WIDTH
_PREVIEW_ISOLATION_RING_WIDTH_LIGHT: float = PREVIEW_ISOLATION_RING_WIDTH_LIGHT
_PREVIEW_ISOLATION_RING_WIDTH_DARK: float = PREVIEW_ISOLATION_RING_WIDTH_DARK
_PREVIEW_ISOLATION_RING_ALPHA_LIGHT: int = PREVIEW_ISOLATION_RING_ALPHA_LIGHT
_PREVIEW_ISOLATION_RING_ALPHA_DARK: int = PREVIEW_ISOLATION_RING_ALPHA_DARK
_PREVIEW_SHEEN_PERIOD_S: float = PREVIEW_SHEEN_PERIOD_S
_PREVIEW_SHEEN_SWEEP_S: float = PREVIEW_SHEEN_SWEEP_S
_PREVIEW_SHEEN_ANGLE_DEG: float = PREVIEW_SHEEN_ANGLE_DEG
_PREVIEW_SHEEN_BAND_RATIO: float = PREVIEW_SHEEN_BAND_RATIO
_PREVIEW_SHEEN_ALPHA_PEAK_DARK: int = PREVIEW_SHEEN_ALPHA_PEAK_DARK
_PREVIEW_SHEEN_ALPHA_PEAK_LIGHT: int = PREVIEW_SHEEN_ALPHA_PEAK_LIGHT
_PREVIEW_FPS: float = PREVIEW_FPS
_PREVIEW_SHEEN_EASING: QEasingCurve = PREVIEW_SHEEN_EASING


class _VisualState:
    """某一状态组合下的视觉参数（背景色、边框样式、边框宽度）。"""

    __slots__ = ("bg", "border_kind", "border_color", "width", "dashed")

    def __init__(
        self,
        bg: QColor,
        border_kind: str,
        border_color: Optional[QColor],
        width: float,
        dashed: bool = False,
    ) -> None:
        self.bg = bg
        self.border_kind = border_kind  # "plain"（纯色）| "gradient"（预览流光渐变）
        self.border_color = border_color
        self.width = width
        self.dashed = dashed  # 纯色边框是否为虚线（框选选中态专用）


class _StateTransition:
    """单张卡片的状态过渡动画：from 视觉 → to 视觉，t 为进度（0~1）。"""

    __slots__ = ("from_v", "to_v", "t")

    def __init__(self, from_v: _VisualState, to_v: _VisualState) -> None:
        self.from_v = from_v
        self.to_v = to_v
        self.t = 0.0

# ── 文件类型映射 ──────────────────────────────────────────────────────────────

_FILE_TYPE_MAP: Dict[str, str] = {
    "py": "Python 源文件", "js": "JavaScript 源文件",
    # 注意：".ts" 同时是 TypeScript 与 MPEG-TS 视频的扩展名，映射表中只在
    # 视频分组登记一次（按后缀描述文件，视频判定优先）。
    "jsx": "JSX 源文件", "tsx": "TSX 源文件",
    "html": "HTML 文档", "css": "CSS 样式表", "scss": "SCSS 样式表",
    "less": "LESS 样式表", "json": "JSON 文件",
    "xml": "XML 文件", "yaml": "YAML 文件", "yml": "YAML 文件",
    "sh": "Shell 脚本", "bat": "批处理文件", "cmd": "批处理文件",
    "ps1": "PowerShell 脚本", "psm1": "PowerShell 模块",
    "cpp": "C++ 源文件", "c": "C 源文件", "h": "C 头文件",
    "hpp": "C++ 头文件", "java": "Java 源文件",
    "rs": "Rust 源文件", "go": "Go 源文件",
    "rb": "Ruby 源文件", "php": "PHP 源文件",
    "swift": "Swift 源文件", "kt": "Kotlin 源文件",
    "kts": "Kotlin 脚本", "cs": "C# 源文件", "lua": "Lua 源文件",
    "dart": "Dart 源文件", "r": "R 源文件",
    "m": "Objective-C 源文件", "mm": "Objective-C++ 源文件",
    "pl": "Perl 脚本", "pm": "Perl 模块",
    "sql": "SQL 文件", "vue": "Vue 组件",
    "svelte": "Svelte 组件", "astro": "Astro 组件",
    "txt": "文本文档", "md": "MD 源文件",
    "rst": "reStructuredText 文件", "tex": "LaTeX 文档",
    "pdf": "PDF 文档",
    "doc": "Word 文档", "docx": "Word 文档", "docm": "Word 文档",
    "dotx": "Word 模板",
    "xls": "Excel 表格", "xlsx": "Excel 表格", "xlsm": "Excel 表格",
    "xlsb": "Excel 二进制工作簿", "csv": "CSV 表格",
    "ppt": "PowerPoint 演示文稿", "pptx": "PowerPoint 演示文稿",
    "pptm": "PowerPoint 启用宏的演示文稿", "potx": "PowerPoint 模板",
    "rtf": "RTF 文档", "odt": "ODT 文本文档",
    "ods": "ODS 电子表格", "odp": "ODP 演示文稿",
    "jpg": "JPEG 图像", "jpeg": "JPEG 图像", "jpe": "JPEG 图像",
    "png": "PNG 图像", "gif": "GIF 图像", "bmp": "BMP 图像",
    "webp": "WebP 图像", "tiff": "TIFF 图像", "tif": "TIFF 图像",
    "svg": "SVG 图像", "avif": "AVIF 图像",
    "ico": "图标", "cur": "光标",
    "heic": "HEIC 图像", "heif": "HEIF 图像",
    "cr2": "CR2 图像", "cr3": "CR3 图像",
    "nef": "NEF 图像", "nrw": "NRW 图像",
    "arw": "ARW 图像", "srf": "SRF 图像",
    "dng": "DNG 图像", "orf": "ORF 图像",
    "raf": "RAF 图像", "rw2": "RW2 图像",
    "pef": "PEF 图像", "x3f": "X3F 图像",
    "psd": "PSD 图像", "psb": "PSB 图像",
    "ai": "Adobe Illustrator 文档",
    "eps": "EPS 文件",
    "mp4": "MP4 视频", "mov": "MOV 视频", "avi": "AVI 视频",
    "mkv": "MKV 视频", "wmv": "WMV 视频", "flv": "FLV 视频",
    "webm": "WebM 视频", "m4v": "M4V 视频",
    "mpeg": "MPEG 视频", "mpg": "MPG 视频",
    "mxf": "MXF 视频", "3gp": "3GP 视频",
    "vob": "VOB 视频", "m2ts": "M2TS 视频",
    "ts": "TS 视频", "mts": "MTS 视频", "divx": "DivX 视频",
    "mp3": "MP3 音频", "wav": "WAV 音频",
    "flac": "FLAC 音频", "ogg": "OGG 音频",
    "wma": "WMA 音频", "aac": "AAC 音频",
    "m4a": "M4A 音频", "opus": "Opus 音频",
    "mid": "MIDI 序列", "midi": "MIDI 序列",
    "ape": "APE 音频", "ac3": "AC3 音频",
    "tta": "TTA 音频", "dts": "DTS 音频",
    "aiff": "AIFF 音频",
    "zip": "Zip 压缩文件", "rar": "RAR 压缩文件",
    "7z": "7z 压缩文件", "tar": "TAR 压缩文件",
    "gz": "GZip 压缩文件", "bz2": "BZip2 压缩文件",
    "xz": "XZ 压缩文件", "lzma": "LZMA 压缩文件",
    "zst": "Zstd 压缩文件", "lz4": "LZ4 压缩文件",
    "iso": "ISO 镜像", "cab": "CAB 压缩文件",
    "arj": "ARJ 压缩文件", "tgz": "TGZ 压缩文件",
    "ttf": "TTF 字体", "otf": "OTF 字体",
    "woff": "WOFF 字体", "woff2": "WOFF2 字体",
    "eot": "EOT 字体",
    "exe": "应用程序", "dll": "应用程序扩展",
    "msi": "Windows Installer 包",
    "lnk": "快捷方式", "url": "Internet 快捷方式",
    "torrent": "BitTorrent 文件",
    "apk": "APK 安装包",
    "dmg": "DMG 磁盘映像",
    "deb": "DEB 安装包", "rpm": "RPM 安装包",
    "appimage": "AppImage 映像",
    "db": "数据库文件", "sqlite": "SQLite 数据库",
    "srt": "SRT 字幕", "ass": "ASS 字幕", "ssa": "SSA 字幕",
    "vtt": "WebVTT 字幕",
    "log": "日志文件", "ini": "INI 配置",
    "cfg": "配置文件", "conf": "配置文件",
    "reg": "注册表项",
}


def _get_file_type_display(suffix: str, is_dir: bool = False) -> str:
    if is_dir:
        return "文件夹"
    if not suffix:
        return "文件"
    suffix_lower = suffix.lower()
    if suffix_lower in _FILE_TYPE_MAP:
        return _FILE_TYPE_MAP[suffix_lower]
    return f"{suffix_lower.upper()} 文件"


def _format_detail_meta(file_info: Dict[str, Any]) -> str:
    """构建详细条形卡片第二行辅助文本：日期 · 文件体积 · 格式。

    Args:
        file_info: 卡片文件信息字典。

    Returns:
        用 ``"  ·  "`` 拼接的非空辅助信息文本。
    """
    is_drive = bool(file_info.get("is_drive", False))
    is_dir = bool(file_info.get("is_dir", False))
    suffix = str(file_info.get("suffix") or "")
    modified = str(file_info.get("modified") or "").strip()

    size_text = ""
    if is_drive:
        size_text = ""
    elif is_dir:
        if bool(file_info.get("size_calculating", False)):
            size_text = "计算中"
        else:
            raw_size = file_info.get("size")
            if raw_size is not None:
                size_text = format_file_size(raw_size)
    else:
        size_text = format_file_size(file_info.get("size"))

    type_text = "本地磁盘" if is_drive else _get_file_type_display(suffix, is_dir=is_dir)
    parts = [part for part in (modified, size_text, type_text) if part]
    return "  ·  ".join(parts)


#: 行级 pixmap 缓存条数上限（每条约 200×180 逻辑像素 ≈ 100KB，512 条约 50MB；
#: 超限时按插入序淘汰较早的一半，避免整块清空导致的重新光栅化尖峰）。
_ROW_PIXMAP_LIMIT = 512

_COLORS_CACHE: Dict[bool, Dict[str, Any]] = {}
# 预览色板只在初始化/主题或强调色变更时构建；绘制热路径只读，不调用 fromHslF。
_PREVIEW_PALETTE_CACHE: Dict[bool, Dict[str, Any]] = {}


def _clear_colors_cache(*_args) -> None:
    """主题/配色信号到达时清空并重算安全预览色板（每轮变化仅构建一次）。"""
    _COLORS_CACHE.clear()
    _PREVIEW_PALETTE_CACHE.clear()
    _refresh_preview_palette()


tm.theme_changed.connect(_clear_colors_cache)
tm.colors_updated.connect(_clear_colors_cache)

# 缩放配置缓存：(id(config), scale) → dict（scale 档位有限，内存占用极小）
_SCALED_CONFIG_CACHE: Dict[tuple, Dict[str, Any]] = {}

# 卡片/列表尺寸缓存：(id(config), scale) → (width, height)
# _calc_card_size / _calc_list_size / _calc_list_detail_size 分开缓存，避免同构 key 串值。
_CARD_SIZE_CACHE: Dict[tuple, tuple] = {}
_LIST_SIZE_CACHE: Dict[tuple, tuple] = {}
_LIST_DETAIL_SIZE_CACHE: Dict[tuple, tuple] = {}

# QFont / QFontMetrics / 文本断行缓存由 components.file_card_core 统一持有，
# 与储存池 StyledInfoCard 共用同一算法与有界 LRU。

# sizeHint 行级缓存上限：只保留最近绘制的行，避免万级目录下无界常驻。
_SIZE_HINT_CACHE_CAP: int = 256
# 池成员行级判断缓存上限（行号 + 池版本 + 行路径三元组）。
_POOL_ROW_CACHE_CAP: int = 1024


def _get_title_font(config: Dict[str, Any]) -> "QFont":
    """获取标题字体（委托共享的 (family, point_size, weight) LRU 缓存）。

    Args:
        config: 当前卡片/列表配置（含 title_size / title_weight）。

    Returns:
        缓存的标题 QFont（调用方不得修改其属性）。
    """
    return get_card_font(
        "Microsoft YaHei UI", config["title_size"], config["title_weight"]
    )


def _get_title_metrics(config: Dict[str, Any]) -> "QFontMetrics":
    """获取标题字体度量（与标题字体同键缓存）。

    Args:
        config: 当前卡片/列表配置（含 title_size / title_weight）。

    Returns:
        缓存的标题 QFontMetrics。
    """
    return get_card_font_metrics(
        "Microsoft YaHei UI", config["title_size"], config["title_weight"]
    )


def _get_text_layout(name: str, max_w: int, config: Dict[str, Any]) -> tuple:
    """计算文件名的断行/省略结果（按 (name, max_w, 字体) 做 LRU 缓存）。

    与旧 ``_draw_text`` 内联逻辑逐字等价：先以整名宽度判断单行，放不下时
    二分查找第一行最大可容纳字符数，余下部分 ``elidedText`` 省略。

    Args:
        name: 文件名。
        max_w: 文本区域可用宽度（px，整数）。
        config: 当前配置（提供标题字号/字重）。

    Returns:
        ``(单行?, 行高, 首行文本, 次行文本)``；次行为空串表示无第二行。
    """
    return layout_card_title(
        name,
        int(max_w),
        config["title_size"],
        config["title_weight"],
        "Microsoft YaHei UI",
    )


def clear_text_layout_cache() -> None:
    """清空文本布局缓存（单测隔离/字体环境变化兜底）。"""
    clear_card_text_caches()


# ── 图标缩放阶梯缓存（A3：消除 _draw_icon_pixmap 每帧 SmoothTransformation 重缩放）──
# 不同卡片缩放/尺寸档位下 display_size 连续变化；按阶梯量化后同一档位复用
# 同一张预烘焙 pixmap，跳档阈值内不触发重缩放。
_ICON_SCALE_LADDER: tuple = (16, 32, 48, 64, 96, 128, 192, 256, 384)
_ICON_SCALE_CACHE_CAP: int = 256  # 与 icon_cache.py / async_icon_loader.py 同口径上限
# P7.3：512 → 256——超过 256px 的缩放结果多为四倍内存换少量锐度，
# 改为按需直接缩放，不进入缓存。
_ICON_SCALE_CACHE_MAX_DISPLAY: int = 256  # display_size 超过此值不缓存，按需直接缩放
_ICON_LADDER_SNAP_PX: int = 1  # 与最近档位差 ≤ 此像素才吸附（绘制结果 ≤1px 视觉等价）
# (cacheKey, src_w, src_h, quantized_size, dpr) → 已缩放 QPixmap（LRU，move_to_end）。
# 键含原图 cacheKey + 源物理尺寸：原图被替换（cacheKey 变化）即 miss，杜绝 stale 复用。
_ICON_SCALE_CACHE: "OrderedDict[tuple, QPixmap]" = OrderedDict()
# 模块级探针计数器（hover 30 帧 scaled() ≤ 3 断言与单测共用同一 instrumentation）。
_ICON_SCALE_STATS: Dict[str, int] = {"scaled_calls": 0, "hits": 0, "misses": 0}


def _quantize_icon_size(display_size: int) -> int:
    """将图标显示尺寸量化到最近阶梯档位。

    与最近档位差 ≤ _ICON_LADDER_SNAP_PX 时吸附到该档（动画结束时的终值
    若落回阈值外则走精确尺寸条目，即“结束时补一次精确缩放”）；差值超出
    阈值时返回原尺寸（仍被精确尺寸条目缓存，同尺寸二次绘制零缩放）。

    Args:
        display_size: 请求的逻辑显示尺寸（像素）。

    Returns:
        吸附后的档位尺寸，或原尺寸（阈值外）。
    """
    best = _ICON_SCALE_LADDER[0]
    best_diff = abs(display_size - best)
    for step in _ICON_SCALE_LADDER[1:]:
        diff = abs(display_size - step)
        if diff < best_diff or (diff == best_diff and step > best):
            best = step
            best_diff = diff
    if best_diff <= _ICON_LADDER_SNAP_PX:
        return int(best)
    return int(display_size)


def _icon_scale_cache_key(icon_pixmap: QPixmap, quantized_size: int, dpr: float) -> tuple:
    """构建缩放缓存键（含原图标识 + 源尺寸 + 量化尺寸 + DPR）。

    Args:
        icon_pixmap: 源图标。
        quantized_size: 量化后的逻辑尺寸。
        dpr: 源图的 devicePixelRatio。

    Returns:
        可哈希的缓存键元组。
    """
    try:
        source_key = int(icon_pixmap.cacheKey())
    except Exception:
        source_key = id(icon_pixmap)
    try:
        src_w = int(icon_pixmap.width())
        src_h = int(icon_pixmap.height())
    except Exception:
        src_w = 0
        src_h = 0
    try:
        dpr_key = round(float(dpr), 3)
    except Exception:
        dpr_key = 1.0
    return (source_key, src_w, src_h, int(quantized_size), dpr_key)


def _get_cached_scaled_icon(icon_pixmap: QPixmap, quantized_size: int, dpr: float) -> QPixmap:
    """获取量化尺寸的缩放图标：命中直接复用，miss 则缩放一次并入 LRU 缓存。

    Args:
        icon_pixmap: 源图标。
        quantized_size: 量化后的逻辑目标尺寸。
        dpr: 源图的 devicePixelRatio（目标物理尺寸 = quantized_size × dpr）。

    Returns:
        缩放后的 QPixmap（保持原 DPR）。
    """
    key = _icon_scale_cache_key(icon_pixmap, quantized_size, dpr)
    cached = _ICON_SCALE_CACHE.get(key)
    if cached is not None:
        if not cached.isNull():
            _ICON_SCALE_CACHE.move_to_end(key)
            _ICON_SCALE_STATS["hits"] += 1
            return cached
        _ICON_SCALE_CACHE.pop(key, None)  # null 条目视为过期，丢弃后重建
    target_phys = max(1, int(quantized_size * dpr))
    scaled = icon_pixmap.scaled(
        target_phys, target_phys,
        Qt.KeepAspectRatio,
        Qt.SmoothTransformation,
    )
    _ICON_SCALE_STATS["scaled_calls"] += 1
    _ICON_SCALE_STATS["misses"] += 1
    _ICON_SCALE_CACHE[key] = scaled
    if len(_ICON_SCALE_CACHE) > _ICON_SCALE_CACHE_CAP:
        _ICON_SCALE_CACHE.popitem(last=False)
    return scaled


def clear_icon_scale_cache() -> None:
    """清空图标缩放阶梯缓存（主题/源变更兜底与单测隔离用）。"""
    _ICON_SCALE_CACHE.clear()


def icon_scale_cache_stats() -> Dict[str, int]:
    """返回缩放缓存探针计数器的快照拷贝。

    Returns:
        含 scaled_calls / hits / misses 的计数字典。
    """
    return dict(_ICON_SCALE_STATS)


def reset_icon_scale_stats() -> None:
    """清零缩放缓存探针计数器（单测与 hover 探针起点用）。"""
    _ICON_SCALE_STATS["scaled_calls"] = 0
    _ICON_SCALE_STATS["hits"] = 0
    _ICON_SCALE_STATS["misses"] = 0


def _get_colors() -> Dict[str, Any]:
    """当前主题的卡片配色字典（缓存：主题切换前恒定不变）。

    resize 重绘热路径中每帧每卡片都会调用；缓存避免反复解析
    tm.surface/mid/text/accent 等颜色字符串。

    浅深模式使用相同透明度口径，卡片、描边和 hover 仅按主题反转颜色亮度。
    """
    key = tm.is_dark_theme()
    cached = _COLORS_CACHE.get(key)
    if cached is None:
        dark = bool(key)
        cached = {
            "bg": tm.card_fill,
            "border": tm.card_border,
            "title": tm.text,
            "subtitle": tm.text_secondary,
            "desc": tm.text_hint,
            "icon": tm.mid,
            "accent": tm.accent,
            # 已加入文件池背景覆盖层：半透明主题色（浅色下白色卡底会进一步
            # 冲淡 accent，故浅色略降比例、避免粉彩化）
            "selected_bg": tm.alpha_of(tm.accent, 40 if dark else 32),
            "box_selected_bg": tm.alpha_of(tm.accent, 25 if dark else 20),
            "secondary": tm.text,  # 预览态文字辅助色（渐变边框不再直接使用该色）
            "hover_overlay": tm.hover_veil,  # hover 反馈：浅色轻压暗 / 深色提亮
        }
        _COLORS_CACHE[key] = cached
    return cached


def _get_preview_palette() -> Dict[str, Any]:
    """读取当前明暗模式的已缓存安全预览色板（不在此处计算颜色）。

    Returns:
        ``build_preview_palette`` 生成的色板字典；调用方不得原地修改其中的
        QColor（``edge_stops`` / ``sheen_stops`` 中的颜色由绘制函数先拷贝）。
    """
    dark = bool(tm.is_dark_theme())
    palette = _PREVIEW_PALETTE_CACHE.get(dark)
    if palette is None:
        # 正常路径由组件 __init__ 或主题/强调色信号预先填充；仅无信号环境下
        # （直接调用静态绘制函数的测试）会走到这里，同样只构建一次并缓存。
        _refresh_preview_palette()
        palette = _PREVIEW_PALETTE_CACHE[dark]
    return palette


# ``build_preview_palette`` 由 components.file_card_core 提供并在上方导入；
# 保留为 delegate 模块属性，现有测试/诊断的 monkeypatch 与导入保持兼容。


def _refresh_preview_palette() -> None:
    """按当前主题重新构建并缓存安全预览色板（只由初始化/主题信号路径调用）。"""
    dark = bool(tm.is_dark_theme())
    _PREVIEW_PALETTE_CACHE[dark] = build_preview_palette(QColor(tm.accent), dark)


CARD_CONFIG: Dict[str, Any] = {
    "padding": 8,
    "gap": 6,
    "radius": 6,
    "media_size": 44,
    "icon_size": 20,
    "title_size": 10,
    "title_weight": 400,
    "subtitle_size": 9,
    "subtitle_weight": 400,
    "desc_size": 9,
    "desc_weight": 400,
}

LIST_CONFIG: Dict[str, Any] = {
    "padding": 12,
    "gap": 10,
    "radius": 6,
    "media_size": 40,
    "icon_size": 20,
    "title_size": 10,
    "title_weight": 700,
    "subtitle_size": 9,
    "subtitle_weight": 400,
    "desc_size": 9,
    "desc_weight": 400,
}


def calc_grid_base_width(reference_font: QFont, dpi: float = 1.0) -> int:
    """网格卡片列宽基准（基于日期文本宽度；选择器与储存池共用，单一事实来源）。

    公式与旧 ``file_selector.py`` 一致：日期文本宽 + 单字符宽 + 水平边距 +
    边框，下限 50px；调用方按需乘以缩放系数得到实际基准宽。

    Args:
        reference_font: 参照字体（通常为宿主控件的 ``font()``）。
        dpi: DPI 缩放系数（默认 1.0，与项目现状一致）。

    Returns:
        int: 未缩放的列宽基准（px）。
    """
    base_min_width = int(50 * dpi)
    small_font = QFont(reference_font)
    small_font.setPointSize(max(1, int(reference_font.pointSize() * 0.85)))
    small_font_metrics = QFontMetrics(small_font)
    date_text_width = small_font_metrics.horizontalAdvance("2024-12-31")
    char_width = small_font_metrics.horizontalAdvance("W")
    horizontal_margins = int(4 * dpi) * 2
    border_width = int(1 * dpi) * 2
    required_width = date_text_width + char_width + horizontal_margins + border_width
    return max(required_width, base_min_width)


def calc_grid_cell(
    available_width: int, base_width: int, spacing: int
) -> tuple:
    """网格列数与列宽计算（选择器与储存池共用，单一事实来源）。

    先按基准宽确定列数，再在该列数内平滑放大列宽填满可用宽度——避免
    resize 时列数来回抖动。

    Args:
        available_width: 可用内容宽度（px）。
        base_width: 已缩放的列宽基准（px）。
        spacing: 单元间距（px）。

    Returns:
        tuple: ``(cols, card_width)``，列数与卡片宽度（px）。
    """
    cell_base = base_width + spacing
    cols = max(1, available_width // max(1, cell_base))
    cell_width = max(cell_base, available_width // cols)
    card_width = max(base_width, cell_width - spacing)
    return cols, card_width


class FileCardDelegate(QStyledItemDelegate):
    """文件卡片委托，支持 card（网格）和 list（列表）两种模式。

    关键：QStyledItemDelegate 的 painter 不做坐标平移，option.rect 包含视口绝对坐标。
    所有绘制必须基于 option.rect 的 x/y 偏移，不能假设 (0, 0) 为原点。
    """

    def __init__(self, parent: Optional[object] = None) -> None:
        super().__init__(parent)
        # 预览色板在组件初始化时备好；后续仅由主题/强调色信号刷新，帧内只读缓存。
        if not _PREVIEW_PALETTE_CACHE:
            _refresh_preview_palette()
        self._layout_mode: str = "card"
        self._card_scale: float = 1.0
        self._show_thumbnail_type_badge: bool = True
        self._pool_file_set: set[str] = set()  # 已存在于文件池中的文件路径集合
        self._pool_version: int = 0            # 池版本号：set_pool_files 时自增
        # 池成员行级判断缓存：row → (行路径, 池版本, 是否在池)；有界 LRU。
        self._pool_row_cache: "OrderedDict[int, tuple]" = OrderedDict()

        # sizeHint 行级结果缓存：(layout_mode, scale, row) → QSize；
        # 模型复位/行增删/布局重排/CardWidthRole 变化时清空，键含模式与缩放档位。
        self._size_hint_cache: "OrderedDict[tuple, QSize]" = OrderedDict()
        # 已挂接失效信号的模型（避免重复连接；模型切换时先断开旧连接）。
        self._hooked_model: Optional[object] = None
        self._model_connections: list = []

        self._view: Optional[object] = None  # 关联视图（局部失效重绘用）

        # 预览态动效：锥形流光旋转 + 表面定期扫光共享同一墙钟与帧回调。
        # 相位与几何路径由共享渲染器持有，本委托保留旧属性名作为代理，
        # 供现有诊断/测试读取；不参与生命周期的部分仍由逐行淡变表管理。
        self._preview_effect = PreviewEffectRenderer(_get_preview_palette)
        # 主题/配色信号到达时重建双环缓存；路径按当前卡片几何预计算，
        # 不等到 paint 热路径才创建 QPainterPath。
        for signal_name in ("theme_changed", "colors_updated"):
            signal = getattr(tm, signal_name, None)
            if signal is not None:
                try:
                    signal.connect(self._on_preview_colors_changed)
                except (AttributeError, RuntimeError, TypeError):
                    pass
        self._preview_anim_active: bool = False   # 预览动效逻辑开关（可见才为 True）
        self._preview_clock_origin: float = 0.0   # 当前墙钟基准 = perf_counter - elapsed
        self._preview_elapsed_s: float = 0.0      # 暂停时保留的已播放时长（秒）
        # 每行流光亮灭（进入 0→1 / 退出 1→0），由 QVariantAnimation 驱动。
        self._preview_opacity: Dict[int, float] = {}
        self._preview_fades: Dict[int, QVariantAnimation] = {}
        self._preview_fade_targets: Dict[int, float] = {}
        # 已安装可见性事件过滤器的对象：视图、viewport、顶层窗口。
        self._view_watch: list = []

        # 卡片状态过渡动画（默认 ↔ 池中 ↔ 预览中：背景/边框颜色插值 + 交叉淡化）
        self._last_state: Dict[int, int] = {}       # row → 最近一次绘制时的状态位
        self._last_path: Dict[int, str] = {}        # row → 最近一次绘制的文件路径（检测 row 复用）
        self._transitions: Dict[int, _StateTransition] = {}  # row → 进行中的过渡
        # 行级绘制缓存：滚动一次会让 QListView 整视口重绘（30+ 行 × ≈1.4ms，
        # 实测一次滚轮就能阻塞 ~40ms → 帧率掉到 20~30fps）。静态行（无过渡、
        # 无 hover 淡入淡出、非预览）的画面与绘制位置无关，缓存成 QPixmap 后
        # 滚动只需 blit，单行成本降到 ~0.1ms。
        self._row_pixmaps: Dict[tuple, QPixmap] = {}
        # 行级模型数据缓存：每行绘制要发 11 次 model.data() 虚调用（实测
        # ≈0.2ms/行，30 行/帧就是 6ms），滚动时这些数据并不会变，故按行缓存，
        # 由 dataChanged / 结构变化信号整体失效。
        self._info_cache: Dict[int, Dict[str, Any]] = {}
        # hover 覆盖层透明度过渡（进入淡入 / 离开淡出，120ms）
        self._hover_overlay_progress: Dict[int, float] = {}  # row → 覆盖层当前透明度（0~1）
        self._hover_targets: Dict[int, bool] = {}            # row → hover 目标状态（True=淡入/False=淡出）
        self._state_anim_active: bool = False
        self._state_anim_last: float = 0.0

    # ── 预览渲染状态代理（兼容既有属性名；真实状态在共享渲染器内）──────
    @property
    def _preview_angle(self) -> float:
        return self._preview_effect.angle

    @_preview_angle.setter
    def _preview_angle(self, value: float) -> None:
        self._preview_effect.angle = float(value)

    @property
    def _preview_sheen_active(self) -> bool:
        return self._preview_effect.sheen_active

    @_preview_sheen_active.setter
    def _preview_sheen_active(self, value: bool) -> None:
        self._preview_effect.sheen_active = bool(value)

    @property
    def _preview_sheen_progress(self) -> float:
        return self._preview_effect.sheen_progress

    @_preview_sheen_progress.setter
    def _preview_sheen_progress(self, value: float) -> None:
        self._preview_effect.sheen_progress = float(value)

    @property
    def _preview_path_key(self) -> Optional[tuple]:
        return self._preview_effect._path_key

    @_preview_path_key.setter
    def _preview_path_key(self, value: Optional[tuple]) -> None:
        self._preview_effect._path_key = value

    @property
    def _preview_clip_path(self) -> Optional[QPainterPath]:
        return self._preview_effect.clip_path

    @_preview_clip_path.setter
    def _preview_clip_path(self, value: Optional[QPainterPath]) -> None:
        self._preview_effect.clip_path = value

    @property
    def _preview_edge_path(self) -> Optional[QPainterPath]:
        return self._preview_effect.outer_ring_path

    @_preview_edge_path.setter
    def _preview_edge_path(self, value: Optional[QPainterPath]) -> None:
        self._preview_effect.outer_ring_path = value

    @property
    def _preview_isolation_ring_path(self) -> Optional[QPainterPath]:
        return self._preview_effect.isolation_ring_path

    @_preview_isolation_ring_path.setter
    def _preview_isolation_ring_path(self, value: Optional[QPainterPath]) -> None:
        self._preview_effect.isolation_ring_path = value

    def set_view(self, view) -> None:
        """设置关联视图，并挂接 Show/Hide/最小化事件以启停预览动效。

        生命周期约束：仅当预览卡片可见时运行；视图隐藏、所在页面切换、
        顶层窗口最小化时立即停表并停止淡入淡出动画，重新可见后恢复。
        这里安装的是事件过滤器而非轮询定时器，隐藏时零唤醒。

        Args:
            view: 使用本 delegate 的 QListView 实例。
        """
        if self._view is view and self._view_watch:
            return
        for watched in self._view_watch:
            try:
                watched.removeEventFilter(self)
            except (RuntimeError, TypeError):
                pass
        self._view_watch = []
        if self._view is not None and self._view is not view:
            self._suspend_preview_anim()
        self._view = view
        if view is None:
            return
        viewport = None
        top_window = None
        try:
            viewport = view.viewport()
            top_window = view.window()
        except (RuntimeError, AttributeError):
            pass
        for watched in (view, viewport, top_window):
            if watched is None or any(watched is item for item in self._view_watch):
                continue
            watched.installEventFilter(self)
            self._view_watch.append(watched)
        # 绑定即按当前卡片配置预热；之后 view/viewport 的每次 resize 与
        # 主题/强调色信号只重建缓存路径，paint 热路径不构造 QPainterPath。
        self._precache_preview_paths()

    def eventFilter(self, watched, event) -> bool:
        """监听视图尺寸与可见性变化：预计算路径、启停预览动效。

        不拦截事件（始终返回 False），只做动效生命周期同步。
        """
        event_type = event.type()
        if event_type == QEvent.Resize and self._view is not None:
            try:
                is_view = watched is self._view
                is_viewport = watched is self._view.viewport()
            except (RuntimeError, AttributeError):
                is_view = is_viewport = False
            if is_view or is_viewport:
                self._precache_preview_paths()
        if event_type in (
            QEvent.Show,
            QEvent.Hide,
            QEvent.ShowToParent,
            QEvent.HideToParent,
            QEvent.WindowStateChange,
            QEvent.Close,
        ):
            self._sync_preview_runtime()
        # 不要转发给 QStyledItemDelegate.eventFilter：它把 FocusOut / Enter
        # 当作“代理编辑器失焦”，会以 view/viewport/top_window 充当 editor 发出
        # commitData/closeEditor，触发 Qt 警告
        # "QAbstractItemView::commitData called with an editor that does not
        # belong to this view"。本 delegate 仅挂在 NoEditTriggers 且条目不可编辑
        # 的视图上，从不创建编辑器，因此始终返回 False。
        return False

    def _on_preview_colors_changed(self, *_args) -> None:
        """主题/强调色变化：按当前几何重建双环与裁剪路径缓存。"""
        self._precache_preview_paths()

    def _precache_preview_paths(self) -> None:
        """在视图尺寸变化/主题切换时预先缓存卡片圆角、外环与隔离环路径。

        委托不是 QWidget，由关联 QListView 的 resizeEvent（事件过滤器）
        与主题信号驱动；paint 只复用缓存。无法确定几何时静默跳过。
        """
        if self._layout_mode == "card":
            config = self._get_scaled_config(CARD_CONFIG)
            width, height = self._calc_card_size(CARD_CONFIG, self._card_scale)
        elif self._layout_mode == "list_detail":
            config = self._get_scaled_config(LIST_CONFIG)
            width, height = self._calc_list_detail_size(LIST_CONFIG, self._card_scale)
        else:
            config = self._get_scaled_config(LIST_CONFIG)
            width, height = self._calc_list_size(LIST_CONFIG, self._card_scale)
        # 模型可覆盖单个卡片宽度（CardWidthRole）；以首行有效宽度为准，
        # 与 _resolve_card_rect 的宽度计算一致。
        view = self._view
        if view is not None:
            try:
                model = view.model()
                if model is not None and model.rowCount() > 0:
                    card_width = model.data(model.index(0, 0), CardWidthRole)
                    if card_width is not None and int(card_width) > 0:
                        width = int(card_width)
            except (RuntimeError, AttributeError, TypeError, ValueError):
                pass
        self._ensure_preview_paths(
            float(width), float(height), float(config["radius"])
        )

    def _invalidate_rows(self, rows) -> None:
        """按行矩形局部失效 viewport（A4 局部重绘纪律）。

        脏区取各行 ``visualRect`` 的并集（viewport 坐标系，外扩 1px 覆盖
        边框半个笔宽）；行无效/不可见/视图缺失时回退整 viewport ``update()``，
        绝不漏重绘。

        Args:
            rows: 行号可迭代对象。
        """
        view = self._view
        if view is None:
            return
        try:
            viewport = view.viewport()
            model = view.model()
        except Exception:
            return
        if viewport is None or model is None:
            return
        dirty = QRect()
        try:
            for row in rows:
                if row is None or row < 0:
                    continue
                rect = view.visualRect(model.index(row, 0))
                if rect.isValid() and not rect.isEmpty():
                    dirty = rect if dirty.isNull() else dirty.united(rect)
        except Exception:
            dirty = QRect()
        try:
            if dirty.isNull():
                viewport.update()
            else:
                viewport.update(dirty.adjusted(-1, -1, 1, 1).intersected(viewport.rect()))
        except Exception as exc:
            debug(f"卡片视口局部重绘失败：{exc}")

    # ── 预览态动效生命周期（共享帧时钟 + 可见性门控）────────────────────────

    def _preview_can_animate(self) -> bool:
        """预览动效是否允许运行：卡片所属视图、viewport、顶层窗口均可见且未最小化。"""
        view = self._view
        if view is None:
            return False
        try:
            if not view.isVisible():
                return False
            viewport = view.viewport()
            if viewport is not None and not viewport.isVisible():
                return False
            top_window = view.window()
            if top_window is not None:
                if not top_window.isVisible():
                    return False
                state = getattr(top_window, "windowState", None)
                if state is not None and bool(state() & Qt.WindowMinimized):
                    return False
            return True
        except (RuntimeError, AttributeError):
            return False

    def _is_row_visible(self, row: int) -> bool:
        """该行当前是否位于视口可见区域内（滚动出视口即不参与动画重绘）。"""
        view = self._view
        if view is None:
            return False
        try:
            viewport = view.viewport()
            model = view.model()
            if viewport is None or model is None:
                return False
            index = model.index(row, 0)
            if not index.isValid():
                return False
            rect = view.visualRect(index)
            return rect.isValid() and not rect.isEmpty() and rect.intersects(viewport.rect())
        except (RuntimeError, AttributeError):
            return False

    def _start_preview_anim(self) -> None:
        """启动预览动效时钟（仅可见时）；流光与扫光共用 ``_advance_state_transitions``。"""
        if self._preview_anim_active:
            return
        if not self._preview_can_animate():
            return
        self._preview_anim_active = True
        self._preview_clock_origin = time.perf_counter() - self._preview_elapsed_s
        # 与 hover/状态过渡共用同一个帧订阅，单帧只做一次 viewport 局部失效。
        self._start_state_anim()

    def _stop_preview_anim(self, reset: bool = False) -> None:
        """停止预览动效时钟；reset=True 时同时归零旋转/扫光相位（下次进入从头播放）。

        仅取消预览逻辑开关；若仍有 hover 或背景过渡，共享帧订阅交由它们继续持有。
        """
        if self._preview_anim_active:
            self._preview_elapsed_s = max(
                0.0, time.perf_counter() - self._preview_clock_origin
            )
        self._preview_anim_active = False
        if reset:
            self._preview_elapsed_s = 0.0
            self._preview_angle = 0.0
            self._preview_sheen_active = False
            self._preview_sheen_progress = 0.0
        if not self._transitions and not self._hover_targets:
            self._stop_state_anim()

    def _suspend_preview_anim(self) -> None:
        """隐藏/最小化时立即停止预览时钟与所有透明度动画，不再派发任何重绘。"""
        if (
            not self._preview_anim_active
            and not self._preview_fades
            and not self._preview_opacity
        ):
            return
        for anim in list(self._preview_fades.values()):
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass
        self._preview_fades.clear()
        self._preview_fade_targets.clear()
        preview_rows = {
            row for row, mask in self._last_state.items()
            if mask & _STATE_PREVIEWING
        }
        for row in list(self._preview_opacity):
            if row not in preview_rows:
                self._preview_opacity.pop(row, None)
        # 仍在预览态的行在重新可见时直接满亮度显示，不补播隐藏期间的淡入。
        for row in preview_rows:
            self._preview_opacity[row] = 1.0
        self._stop_preview_anim(reset=False)

    def _resume_preview_anim(self) -> None:
        """重新可见时恢复预览时钟（不重建布局，不触发整窗重绘）。"""
        if not self._preview_can_animate():
            return
        preview_rows = [
            row for row, mask in self._last_state.items()
            if mask & _STATE_PREVIEWING
        ]
        if not preview_rows:
            return
        changed = False
        for row in preview_rows:
            if row not in self._preview_opacity and row not in self._preview_fades:
                self._preview_opacity[row] = 1.0
                changed = True
        if not self._preview_anim_active:
            self._start_preview_anim()
            changed = True
        if changed:
            self._invalidate_rows(
                [row for row in preview_rows if self._is_row_visible(row)]
            )

    def _sync_preview_runtime(self) -> None:
        """可见性事件入口：可见则续播，隐藏/最小化则立即停表。"""
        if self._preview_can_animate():
            self._resume_preview_anim()
        else:
            self._suspend_preview_anim()

    def _reset_preview_row(self, row: int) -> None:
        """行复用/切换文件时清理该行的预览亮度与进行中的淡变，避免串到新文件。"""
        anim = self._preview_fades.pop(row, None)
        if anim is not None:
            try:
                anim.stop()
                anim.deleteLater()
            except RuntimeError:
                pass
        self._preview_fade_targets.pop(row, None)
        self._preview_opacity.pop(row, None)
        if not self._preview_opacity and not self._preview_fades:
            self._stop_preview_anim(reset=True)

    def _animate_preview_opacity(self, row: int, target: float) -> None:
        """用 QVariantAnimation + OutCubic 在 300ms 内淡入(0→1)/淡出(1→0)流光整体透明度。

        值变化只写入标量；真正的行重绘由共享帧回调统一触发，避免动画定时器
        与旋转时钟各发一次 paintEvent。
        """
        target = 1.0 if target >= 1.0 else 0.0
        current = max(0.0, min(1.0, float(self._preview_opacity.get(row, 0.0))))
        existing = self._preview_fades.get(row)
        if existing is not None and self._preview_fade_targets.get(row) == target:
            return
        if existing is not None:
            try:
                existing.stop()
                existing.deleteLater()
            except RuntimeError:
                pass
        self._preview_fades.pop(row, None)
        self._preview_fade_targets.pop(row, None)
        if not self._preview_can_animate():
            self._preview_opacity.pop(row, None) if target <= 0.0 else (
                self._preview_opacity.__setitem__(row, 1.0)
            )
            return
        if abs(current - target) < 1e-4:
            if target <= 0.0:
                self._preview_opacity.pop(row, None)
            else:
                self._preview_opacity[row] = 1.0
            return
        anim = QVariantAnimation(self)
        anim.setStartValue(current)
        anim.setEndValue(target)
        # 淡入淡出时长 300ms（250~350ms 区间内）；OutCubic 先快后缓，收尾柔和。
        anim.setDuration(_PREVIEW_EDGE_FADE_MS)
        anim.setEasingCurve(QEasingCurve(QEasingCurve.OutCubic))
        anim.valueChanged.connect(
            lambda value, r=row: self._on_preview_fade_value(r, value)
        )
        anim.finished.connect(
            lambda a=anim, r=row: self._on_preview_fade_finished(r, a)
        )
        self._preview_opacity[row] = current
        self._preview_fade_targets[row] = target
        self._preview_fades[row] = anim
        anim.start()

    def _on_preview_fade_value(self, row: int, value: object) -> None:
        """QVariantAnimation 帧回调：仅更新标量透明度，不直接触发绘制。"""
        if row not in self._preview_fades:
            return
        try:
            self._preview_opacity[row] = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            pass

    def _on_preview_fade_finished(
        self, row: int, anim: QVariantAnimation
    ) -> None:
        """淡变结束：收敛到端点透明度，重绘最终帧并按需停表。"""
        if self._preview_fades.get(row) is not anim:
            return
        self._preview_fades.pop(row, None)
        target = self._preview_fade_targets.pop(row, 0.0)
        if target >= 1.0:
            self._preview_opacity[row] = 1.0
        else:
            self._preview_opacity.pop(row, None)
        try:
            anim.deleteLater()
        except RuntimeError:
            pass
        if self._preview_can_animate() and self._is_row_visible(row):
            self._invalidate_rows([row])
        if not self._preview_fades and not self._preview_opacity:
            self._stop_preview_anim(reset=True)

    def _sync_preview_glow(self, row: int, is_previewing: bool) -> None:
        """在每次绘制前同步该行流光亮灭目标，并维护共享帧时钟。

        Args:
            row: 模型行号。
            is_previewing: 该行当前是否处于预览态。
        """
        if is_previewing:
            if row not in self._preview_opacity and row not in self._preview_fades:
                current = 0.0
                if not self._preview_can_animate():
                    self._preview_opacity[row] = 1.0
                else:
                    self._preview_opacity[row] = current
                    self._animate_preview_opacity(row, 1.0)
            elif self._preview_fade_targets.get(row) == 0.0:
                self._animate_preview_opacity(row, 1.0)
            if self._preview_can_animate():
                self._start_preview_anim()
            return
        if row in self._preview_opacity or row in self._preview_fades:
            self._animate_preview_opacity(row, 0.0)
            if row in self._preview_opacity and self._preview_can_animate():
                self._start_preview_anim()

    def _set_preview_motion(self, elapsed_s: float) -> None:
        """按已播放墙钟秒数更新锥形渐变角度与扫光进度（两者同一时基）。

        边缘流光 5s 匀速转一周；表面扫光 5.5s 一个周期，其中前 1.35s 用
        InOutSine 缓动扫过，其余 4.15s 为静默期（不计算/不绘制扫光渐变）。
        """
        elapsed = max(0.0, float(elapsed_s))
        self._preview_effect.set_motion(elapsed)

    def _advance_preview_gradient(self) -> None:
        """兼容旧调用名：推进一帧预览动效并局部失效可见行。

        实际帧订阅已统一到 ``_advance_state_transitions``（同一时钟驱动
        流光旋转、表面扫光与背景过渡）；此方法仅保留给直接调用方/诊断。
        """
        if not self._preview_anim_active:
            return
        if not self._preview_can_animate():
            self._suspend_preview_anim()
            return
        elapsed = time.perf_counter() - self._preview_clock_origin
        self._preview_elapsed_s = elapsed
        self._set_preview_motion(elapsed)
        rows = [
            row for row in (set(self._preview_opacity) | set(self._preview_fades))
            if self._is_row_visible(row)
        ]
        if rows:
            self._invalidate_rows(rows)

    # ── 卡片状态过渡动画（默认 ↔ 池中 ↔ 预览中）─────────────────────────────

    def _start_state_anim(self) -> None:
        """启动状态过渡动画（每显示帧一次，步长按实际帧间隔计算）。"""
        if self._state_anim_active:
            return
        self._state_anim_active = True
        self._state_anim_last = time.perf_counter()
        frame_scheduler().subscribe(
            f"delegate.state:{id(self)}",
            self._advance_state_transitions,
            hz=max(_HOVER_FPS, _PREVIEW_FPS),
            priority=4,
            owner=self,
        )

    def _stop_state_anim(self) -> None:
        """停止状态过渡动画。"""
        if not self._state_anim_active:
            return
        self._state_anim_active = False
        frame_scheduler().unsubscribe(f"delegate.state:{id(self)}")

    def _advance_state_transitions(self) -> None:
        """单帧时钟：同一次回调推进预览流光/扫光、状态过渡与 hover 覆盖层。

        预览动效仅在可见时推进；所有重绘按行矩形合并为一次局部失效。
        """
        now = time.perf_counter()
        dt_ms = max(0.0, (now - self._state_anim_last) * 1000.0)
        self._state_anim_last = now
        # A4 局部重绘：本帧变化的行（含刚收敛的行）按行矩形失效。
        dirty_rows: set = set()
        settled: list = []
        # 预览态：边缘流光旋转 + 表面扫光（两者共用 `_preview_elapsed` 时基）。
        if self._preview_anim_active:
            if not self._preview_can_animate():
                self._suspend_preview_anim()
            else:
                visible_preview_rows = {
                    row
                    for row in set(self._preview_opacity) | set(self._preview_fades)
                    if self._is_row_visible(row)
                }
                if visible_preview_rows:
                    elapsed = max(0.0, now - self._preview_clock_origin)
                    self._preview_elapsed_s = elapsed
                    self._set_preview_motion(elapsed)
                    dirty_rows.update(visible_preview_rows)
                else:
                    # 所有预览行都滚出视口：暂停时钟，等某行重新绘制时再续播。
                    self._stop_preview_anim(reset=False)
        # 推进卡片状态过渡（默认 ↔ 池中 ↔ 预览中）
        if self._transitions and dt_ms > 0.0:
            step = dt_ms / float(_STATE_ANIM_DURATION_MS)
            finished = []
            for row, tr in self._transitions.items():
                tr.t = min(1.0, tr.t + step)
                if tr.t >= 1.0:
                    finished.append(row)
            for row in finished:
                del self._transitions[row]
            dirty_rows.update(finished)

        # 推进 hover 覆盖层透明度过渡（进入淡入 / 离开淡出）
        if self._hover_targets and dt_ms > 0.0:
            hover_step = dt_ms / float(_HOVER_ANIM_DURATION_MS)
            for row, target in list(self._hover_targets.items()):
                cur = self._hover_overlay_progress.get(row, 0.0)
                if target:
                    cur = min(1.0, cur + hover_step)
                else:
                    cur = max(0.0, cur - hover_step)
                self._hover_overlay_progress[row] = cur
                if (target and cur >= 1.0) or (not target and cur <= 0.0):
                    del self._hover_targets[row]
                    settled.append(row)
                    if cur <= 0.0:
                        self._hover_overlay_progress.pop(row, None)
                    # 动画收敛：中间帧缓存不再有用，只保留 0.0/1.0 端点帧。
                    self._drop_hover_pixmaps(row)

        if not self._transitions and not self._hover_targets and not self._preview_anim_active:
            self._stop_state_anim()
            # 收敛帧仍需重绘最终态行（不能直接 return 不画）；本帧没有任何
            # 脏行时（例如预览行全部滚出视口后停表）不触发整视口重绘。
            final_rows = dirty_rows | set(settled)
            if final_rows:
                self._invalidate_rows(final_rows)
            return
        frame_rows = (
            dirty_rows | set(settled) | set(self._transitions) | set(self._hover_targets)
        )
        if frame_rows:
            # 整帧只提交一次局部失效（流光、扫光、过渡、hover 均合并到此）。
            self._invalidate_rows(frame_rows)

    def _sync_hover_overlay(self, index: QModelIndex, is_hovered: bool) -> None:
        """检测 hover 状态变化，驱动覆盖层透明度过渡（淡入/淡出）。

        Args:
            index: 当前绘制项的索引。
            is_hovered: 是否处于 hover 状态。
        """
        row = index.row()
        current = self._hover_overlay_progress.get(row, 0.0)
        if is_hovered:
            if current >= 1.0:
                if self._hover_targets.pop(row, None) is not None:
                    self._drop_hover_pixmaps(row)
                return
            self._hover_targets[row] = True
        else:
            if current <= 0.0:
                if self._hover_targets.pop(row, None) is not None:
                    self._drop_hover_pixmaps(row)
                return
            self._hover_targets[row] = False
        if not self._state_anim_active:
            self._start_state_anim()

    def _sync_state_transition(
        self,
        index: QModelIndex,
        file_info: Dict[str, Any],
        is_in_pool: bool,
        is_previewing: bool,
        is_selected: bool = False,
    ) -> None:
        """检测卡片状态变化，启动背景/边框过渡动画（默认 ↔ 池中 ↔ 预览中）。

        框选选中态（is_selected）不参与过渡：拖拽期间逐行播放颜色动画既
        消耗性能又影响框选跟手感，选中态即时切换。

        虚拟化滚动导致 row 复用时，以路径变化为准重置该行的状态缓存，
        避免对错误文件播放过渡。

        Args:
            index: 当前绘制项的索引。
            file_info: 文件信息字典。
            is_in_pool: 是否已在文件池。
            is_previewing: 是否处于预览态。
            is_selected: 是否处于框选选中态。
        """
        row = index.row()
        path = file_info.get("path", "") or ""
        mask = (
            (_STATE_IN_POOL if is_in_pool else 0)
            | (_STATE_PREVIEWING if is_previewing else 0)
            | (_STATE_BOX_SELECTED if is_selected else 0)
        )

        if self._last_path.get(row) != path:
            # 该行内容已变化（滚动复用）：重置缓存，直接显示新状态，不做过渡
            self._last_path[row] = path
            self._last_state[row] = mask
            self._transitions.pop(row, None)
            self._hover_overlay_progress.pop(row, None)
            self._hover_targets.pop(row, None)
            self._drop_hover_pixmaps(row)
            self._reset_preview_row(row)
            return

        last = self._last_state.get(row)
        if last is None:
            self._last_state[row] = mask
            return

        if last != mask:
            if (last | mask) & _STATE_BOX_SELECTED:
                # 涉及框选态的变化不做过渡：即时切换，拖拽期间零动画开销
                self._last_state[row] = mask
                self._transitions.pop(row, None)
                return
            from_v = self._current_visual(row, last)
            to_v = self._resolve_visual(mask)
            self._transitions[row] = _StateTransition(from_v, to_v)
            self._last_state[row] = mask
            if not self._state_anim_active:
                self._start_state_anim()

    def _resolve_visual(self, mask: int) -> _VisualState:
        """根据状态位解析卡片的静态视觉参数。

        优先级：预览流光边框 > 框选虚线边框 > 池中实线边框 > 默认边框；
        填充优先级：池中(40% accent) > 框选(25% accent) > 默认背景；
        预览叠加池中/框选时，底色 alpha 再按共享安全系数降低以凸显双环。

        Args:
            mask: 状态位组合（_STATE_IN_POOL | _STATE_PREVIEWING | _STATE_BOX_SELECTED）。

        Returns:
            对应的视觉参数。
        """
        colors = _get_colors()
        in_pool = bool(mask & _STATE_IN_POOL)
        previewing = bool(mask & _STATE_PREVIEWING)
        selected = bool(mask & _STATE_BOX_SELECTED)
        if previewing:
            palette = _get_preview_palette()
            preview_bg = palette["preview_bg"]
            return _VisualState(
                bg=(
                    palette["preview_selected_bg"] if in_pool
                    else palette["preview_box_selected_bg"] if selected
                    else preview_bg if preview_bg is not None
                    else colors["bg"]
                ),
                border_kind="gradient",
                border_color=None,
                width=2.0,
            )
        if selected:
            return _VisualState(
                bg=colors["selected_bg"] if in_pool else colors["box_selected_bg"],
                border_kind="plain",
                border_color=colors["accent"],
                width=1.5,
                dashed=True,
            )
        if in_pool:
            return _VisualState(
                bg=colors["selected_bg"],
                border_kind="plain",
                border_color=colors["accent"],
                width=1.0,
            )
        return _VisualState(
            bg=colors["bg"],
            border_kind="plain",
            border_color=colors["border"],
            width=1.0,
        )

    def _current_visual(self, row: int, fallback_mask: int) -> _VisualState:
        """获取某行当前视觉参数：过渡中取插值结果，否则按状态位解析。

        Args:
            row: 行号。
            fallback_mask: 无过渡时的状态位。

        Returns:
            当前视觉参数。
        """
        tr = self._transitions.get(row)
        if tr is None:
            return self._resolve_visual(fallback_mask)
        t = self._ease_out_cubic(tr.t)
        if tr.from_v.border_kind == "plain" and tr.to_v.border_kind == "plain":
            return _VisualState(
                bg=self._lerp_color(tr.from_v.bg, tr.to_v.bg, t),
                border_kind="plain",
                border_color=self._lerp_color(tr.from_v.border_color, tr.to_v.border_color, t),
                width=tr.from_v.width + (tr.to_v.width - tr.from_v.width) * t,
                dashed=tr.to_v.dashed if t >= 0.5 else tr.from_v.dashed,
            )
        # 涉及预览流光：纯色边框按目标视觉绘制，旋转流光由独立的叠加层负责。
        return tr.to_v

    @staticmethod
    def _ease_out_cubic(t: float) -> float:
        """OutCubic 缓动，用于状态过渡的颜色/透明度插值。"""
        t = min(1.0, max(0.0, t))
        return 1.0 - (1.0 - t) ** 3

    @staticmethod
    def _lerp_color(a: QColor, b: QColor, t: float) -> QColor:
        """线性插值两个颜色（含 alpha 通道）。

        Args:
            a: 起始颜色。
            b: 结束颜色。
            t: 插值进度（0~1）。

        Returns:
            插值后的颜色。
        """
        return QColor(
            int(a.red() + (b.red() - a.red()) * t),
            int(a.green() + (b.green() - a.green()) * t),
            int(a.blue() + (b.blue() - a.blue()) * t),
            int(a.alpha() + (b.alpha() - a.alpha()) * t),
        )

    @staticmethod
    def _scaled_color(color: QColor, factor: float) -> QColor:
        """按比例缩放颜色透明度（用于交叉淡化）。"""
        factor = min(1.0, max(0.0, factor))
        return tm.with_alpha(color, int(color.alpha() * factor))

    def _paint_state_surface(
        self,
        painter: QPainter,
        draw_rect: QRectF,
        radius: int,
        is_previewing: bool,
        is_in_pool: bool,
        transition: Optional[_StateTransition],
        is_selected: bool = False,
    ) -> None:
        """绘制卡片边框与背景。

        无过渡时按状态直接绘制；有过渡时背景颜色插值、边框交叉淡化，
        实现 默认 ↔ 池中 ↔ 预览中 之间的平滑颜色混合过渡。

        优先级：预览流光 > 框选虚线 > 池中实线 > 默认；填充：池中 40%
        accent > 框选 25% accent > 默认背景。预览流光只是叠加光效，
        不会抹掉池中/框选状态的底色与 accent 标记；预览叠加选中时
        底色改用色板预计算的更通透 alpha，只降低透明度、不改色相。

        Args:
            painter: 已激活的 QPainter。
            draw_rect: 内缩后的绘制矩形。
            radius: 圆角半径。
            is_previewing: 是否处于预览态。
            is_in_pool: 是否已在文件池。
            transition: 进行中的状态过渡（无则为 None）。
            is_selected: 是否处于框选选中态。
        """
        colors = _get_colors()

        if transition is None:
            if is_previewing:
                # 预览态底层保留池中/框选底色与 accent 标记，流光半透明叠在上方。
                palette = _get_preview_palette()
                preview_bg = palette["preview_bg"]
                bg_color = (
                    palette["preview_selected_bg"] if is_in_pool
                    else palette["preview_box_selected_bg"] if is_selected
                    else preview_bg if preview_bg is not None
                    else colors["bg"]
                )
                if is_selected:
                    pen = QPen(QBrush(colors["accent"]), 1.5)
                    pen.setStyle(Qt.DashLine)
                elif is_in_pool:
                    pen = QPen(QBrush(colors["accent"]), 1.0)
                else:
                    pen = QPen(Qt.NoPen)
                painter.setPen(pen)
                painter.setBrush(bg_color)
                painter.drawRoundedRect(draw_rect, radius, radius)
                return
            if is_selected:
                # 框选选中态：accent 虚线边框（与预览流光/池中实线区分）
                border_width = 1.5
                pen = QPen(QBrush(colors["accent"]), border_width)
                pen.setStyle(Qt.DashLine)
            elif is_in_pool:
                border_width = 1
                pen = QPen(QBrush(colors["accent"]), border_width)
            else:
                border_width = 1
                pen = QPen(QBrush(colors["border"]), border_width)
            bg_color = (
                colors["selected_bg"] if is_in_pool
                else colors["box_selected_bg"] if is_selected
                else colors["bg"]
            )
            painter.setPen(pen)
            painter.setBrush(bg_color)
            painter.drawRoundedRect(draw_rect, radius, radius)
            return

        t = self._ease_out_cubic(transition.t)
        bg = self._lerp_color(transition.from_v.bg, transition.to_v.bg, t)
        width = transition.from_v.width + (transition.to_v.width - transition.from_v.width) * t

        if transition.from_v.border_kind == "plain" and transition.to_v.border_kind == "plain":
            # 纯色 ↔ 纯色：直接插值颜色，单层绘制
            border_color = self._lerp_color(
                transition.from_v.border_color,
                transition.to_v.border_color,
                t,
            )
            pen = QPen(QBrush(border_color), width)
            if transition.to_v.dashed and t >= 0.5:
                pen.setStyle(Qt.DashLine)
            painter.setPen(pen)
            painter.setBrush(bg)
            painter.drawRoundedRect(draw_rect, radius, radius)
            return

        # 涉及预览态：背景插值；纯色边框层交叉淡化。流光层的淡入淡出由
        # `_animate_preview_opacity`（QVariantAnimation + OutCubic）负责。
        painter.setPen(Qt.NoPen)
        painter.setBrush(bg)
        painter.drawRoundedRect(draw_rect, radius, radius)
        if t < 1.0:
            self._draw_border_layer(painter, draw_rect, radius, transition.from_v, 1.0 - t, width)
        if t > 0.0:
            self._draw_border_layer(painter, draw_rect, radius, transition.to_v, t, width)
        if transition.to_v.border_kind == "gradient" and (is_in_pool or is_selected):
            # 渐变边框本身不画静态线；池中/框选标记作为底纹保留在流光下方。
            if is_selected:
                marker_pen = QPen(QBrush(colors["accent"]), 1.5)
                marker_pen.setStyle(Qt.DashLine)
            else:
                marker_pen = QPen(QBrush(colors["accent"]), 1.0)
            painter.setPen(marker_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(draw_rect, radius, radius)

    def _draw_border_layer(
        self,
        painter: QPainter,
        draw_rect: QRectF,
        radius: int,
        visual: _VisualState,
        alpha_factor: float,
        width: float,
    ) -> None:
        """以指定透明度绘制一层纯色边框；流光渐变不是静态层，不在此绘制。

        Args:
            painter: 已激活的 QPainter。
            draw_rect: 绘制矩形。
            radius: 圆角半径。
            visual: 边框视觉参数。
            alpha_factor: 透明度缩放系数（0~1）。
            width: 边框宽度。
        """
        if visual.border_kind == "gradient" or visual.border_color is None:
            return
        brush = QBrush(self._scaled_color(visual.border_color, alpha_factor))
        pen = QPen(brush, width)
        if visual.dashed:
            pen.setStyle(Qt.DashLine)
        painter.setPen(pen)
        painter.setBrush(Qt.NoBrush)
        painter.drawRoundedRect(draw_rect, radius, radius)

    @staticmethod
    def _make_preview_gradient(
        rect: QRectF, angle_deg: float, opacity: float = 1.0
    ) -> QConicalGradient:
        """构建预览态边缘流光（实现与储存池卡片共用 card_core，色板读委托缓存）。"""
        return make_preview_gradient(
            rect, angle_deg, opacity, _get_preview_palette()
        )

    @staticmethod
    def _make_preview_sheen(rect: QRectF, progress: float) -> QLinearGradient:
        """构建表面扫光的斜向纯白光带（实现与储存池卡片共用 card_core）。"""
        return make_preview_sheen(rect, progress, _get_preview_palette())

    def _ensure_preview_paths(self, width: float, height: float, radius: float) -> None:
        """按 (宽, 高, 圆角) 委托共享渲染器预计算/复用裁剪与内外双环路径。"""
        self._preview_effect.ensure_paths(width, height, radius)

    def _paint_preview_effects(
        self,
        painter: QPainter,
        rect: QRectF,
        radius: float,
        opacity: float,
    ) -> None:
        """在内容层之上委托共享渲染器绘制表面扫光与边缘流光（不改布局）。"""
        self._preview_effect.paint(
            painter,
            rect,
            radius,
            opacity,
            gradient_factory=self._make_preview_gradient,
            sheen_factory=self._make_preview_sheen,
        )

    def set_pool_files(self, paths: set[str]) -> None:
        """设置当前文件池中的文件路径集合，用于绘制"已在池中"边框标记。

        路径归一化每次池变化只做一遍；池版本自增使行级判断缓存整体失效。

        Args:
            paths: 文件池中的文件路径集合（可为已归一化集合，归一化幂等）。
        """
        self._pool_file_set = (
            {os.path.normcase(os.path.normpath(p)) for p in paths} if paths else set()
        )
        self._pool_version += 1
        self._pool_row_cache.clear()

    def _is_file_in_pool(self, file_path: str) -> bool:
        """检查文件是否在文件池中（O(1) 查询，路径已 normcase 标准化）。"""
        if not file_path or not self._pool_file_set:
            return False
        return os.path.normcase(os.path.normpath(file_path)) in self._pool_file_set

    def _is_row_in_pool(self, row: int, file_path: str) -> bool:
        """按「行 + 池版本 + 当前行路径」缓存池成员判断（绘制热路径用）。

        虚拟化滚动会复用行号，故缓存条目同时校验行路径是否一致；池集合变化
        由池版本号整体失效。

        Args:
            row: 当前绘制的行号。
            file_path: 该行对应的文件路径。

        Returns:
            该文件是否已在文件池中。
        """
        if not file_path or not self._pool_file_set:
            return False
        cached = self._pool_row_cache.get(row)
        if (
            cached is not None
            and cached[0] == file_path
            and cached[1] == self._pool_version
        ):
            self._pool_row_cache.move_to_end(row)
            return cached[2]
        in_pool = self._is_file_in_pool(file_path)
        self._pool_row_cache[row] = (file_path, self._pool_version, in_pool)
        self._pool_row_cache.move_to_end(row)
        if len(self._pool_row_cache) > _POOL_ROW_CACHE_CAP:
            self._pool_row_cache.popitem(last=False)
        return in_pool

    def set_card_mode(self) -> None:
        self._layout_mode = "card"
        self._size_hint_cache.clear()
        self._precache_preview_paths()

    def set_list_mode(self) -> None:
        self._layout_mode = "list"
        self._size_hint_cache.clear()
        self._precache_preview_paths()

    def set_list_detail_mode(self) -> None:
        self._layout_mode = "list_detail"
        self._size_hint_cache.clear()
        self._precache_preview_paths()

    def set_card_scale(self, scale: float) -> None:
        if abs(self._card_scale - scale) < 1e-9:
            return
        self._card_scale = scale
        self._size_hint_cache.clear()
        self._precache_preview_paths()

    def set_show_thumbnail_type_badge(self, enabled: bool) -> None:
        """设置是否在已加载预览图的缩略图右下角显示文件类型角标。

        Args:
            enabled: True 显示角标，False 隐藏角标。
        """
        flag = bool(enabled)
        if self._show_thumbnail_type_badge == flag:
            return
        self._show_thumbnail_type_badge = flag
        self._row_pixmaps.clear()
        view = self._view
        if view is not None:
            try:
                viewport = view.viewport()
                if viewport is not None:
                    viewport.update()
            except (RuntimeError, AttributeError):
                pass

    def is_show_thumbnail_type_badge(self) -> bool:
        """返回当前是否显示缩略图右下角文件类型角标。"""
        return bool(self._show_thumbnail_type_badge)

    # ── 图标绘制 ──────────────────────────────────────────────────────────

    @staticmethod
    def _draw_icon_pixmap(
        painter: QPainter,
        icon_pixmap: object,
        media_rect: QRectF,
        badge_pixmap: Optional[QPixmap] = None,
    ) -> QRectF:
        """在 media 区域中居中绘制图标，完整填充满整个区域（无背景）。

        设计原则：
        - 图标在 media 区域中严格居中（考虑 DPR 转换逻辑尺寸）
        - 完整填充满 media 区域（尺寸 = media 区域 × _MEDIA_ICON_SCALE），无额外内边距
        - 始终等比缩放适配：小于区域时放大填满，大于区域时缩小适配
        - DPR 感知：QPixmap.width() 返回物理像素，需除以 DPR 得到逻辑尺寸
        - 当传入 ``badge_pixmap``（已加载真实缩略图）时，角标严格叠加在
          实际渲染图片矩形 ``image_rect`` 的右下角，而非外层正方形槽位。

        Args:
            painter: 已激活的 QPainter。
            icon_pixmap: 要绘制的 QPixmap。
            media_rect: media 区域的 QRectF（逻辑坐标）。
            badge_pixmap: 可选的文件类型角标 QPixmap。

        Returns:
            QRectF: 实际绘制图标/缩略图的逻辑矩形。
        """
        # 按绘制目标屏幕 DPR（而非 1.0 的磁盘缩略图 DPR）计算物理像素尺寸，
        # 避免 125%/150%/200% 高分屏把 128/256px 缩略图先缩小到 48px 再拉伸发糊。
        device = painter.device()
        device_dpr = float(device.devicePixelRatioF() or 1.0) if device is not None else 1.0
        src_dpr = float(icon_pixmap.devicePixelRatio() or 1.0)
        target_dpr = max(src_dpr, device_dpr)
        logical_w = icon_pixmap.width() / src_dpr
        logical_h = icon_pixmap.height() / src_dpr

        # 图标显示尺寸 = media 区域尺寸 × 放大系数（无内边距）
        display_size = int(media_rect.width() * _MEDIA_ICON_SCALE)
        target_phys = max(1, int(round(display_size * target_dpr)))

        # 若物理尺寸或 DPR 与目标不匹配，按屏幕物理像素缩放并写入 target_dpr
        if (
            abs(logical_w - display_size) > 0.5
            or abs(logical_h - display_size) > 0.5
            or abs(src_dpr - target_dpr) > 0.01
        ):
            if display_size > _ICON_SCALE_CACHE_MAX_DISPLAY:
                icon_pixmap = icon_pixmap.scaled(
                    target_phys, target_phys,
                    Qt.KeepAspectRatio,
                    Qt.SmoothTransformation,
                )
                icon_pixmap.setDevicePixelRatio(target_dpr)
                _ICON_SCALE_STATS["scaled_calls"] += 1
            else:
                icon_pixmap = _get_cached_scaled_icon(
                    icon_pixmap, _quantize_icon_size(display_size), target_dpr
                )
                if abs(float(icon_pixmap.devicePixelRatio() or 1.0) - target_dpr) > 0.01:
                    icon_pixmap.setDevicePixelRatio(target_dpr)
            dpr = float(icon_pixmap.devicePixelRatio() or 1.0)
            logical_w = icon_pixmap.width() / dpr
            logical_h = icon_pixmap.height() / dpr

        # 在 media 区域中居中（使用逻辑尺寸，以区域中心为基准），
        # 并统一吸附到屏幕设备像素网格，避免缓存/直绘/非整数 DPR 下出现 1px 位移或拉伸。
        device_x = media_rect.center().x() - logical_w / 2.0
        device_y = media_rect.center().y() - logical_h / 2.0
        transform = painter.transform()
        snap_dpr = device_dpr if device_dpr > 0.0 else 1.0
        offset_x = int(device_x)
        offset_y = int(device_y)
        if abs(snap_dpr - 1.0) > 0.01:
            tx = float(transform.dx())
            ty = float(transform.dy())
            draw_x = math.floor((tx + offset_x) * snap_dpr + 0.5 + 1e-6) / snap_dpr - tx
            draw_y = math.floor((ty + offset_y) * snap_dpr + 0.5 + 1e-6) / snap_dpr - ty
            painter.drawPixmap(QPointF(draw_x, draw_y), icon_pixmap)
        else:
            draw_x = float(offset_x)
            draw_y = float(offset_y)
            painter.drawPixmap(offset_x, offset_y, icon_pixmap)

        image_rect = QRectF(draw_x, draw_y, logical_w, logical_h)
        if badge_pixmap is not None and not badge_pixmap.isNull():
            paint_thumbnail_type_badge(
                painter,
                image_rect,
                badge_pixmap,
                media_size=media_rect.width(),
            )
        return image_rect

    # ── 文件信息读取 ───────────────────────────────────────────────────────

    @staticmethod
    def _get_file_info(index: QModelIndex) -> Dict[str, Any]:
        model = index.model()
        if not model:
            return {}
        raw_size = model.data(index, FileSizeRole)
        size_val = None if raw_size is None else int(raw_size)
        # 必须先读取 IconPixmapRole（使磁盘缩略图写入缓存），再读取 HasThumbnailRole。
        icon_pixmap = model.data(index, IconPixmapRole)
        has_thumbnail = bool(model.data(index, HasThumbnailRole))
        type_icon_pixmap = (
            model.data(index, TypeIconPixmapRole) if has_thumbnail else None
        )
        return {
            "name": model.data(index, FileNameRole) or "",
            "path": model.data(index, FilePathRole) or "",
            "is_dir": bool(model.data(index, IsDirRole)),
            "size": size_val,
            "size_calculating": bool(model.data(index, SizeCalculatingRole)),
            "modified": model.data(index, ModifiedRole) or "",
            "suffix": (model.data(index, SuffixRole) or "").lower(),
            "is_selected": bool(model.data(index, IsSelectedRole)),
            "is_previewing": bool(model.data(index, IsPreviewingRole)),
            "icon_pixmap": icon_pixmap,
            "has_thumbnail": has_thumbnail,
            "type_icon_pixmap": type_icon_pixmap,
            "is_drive": bool(model.data(index, IsDriveRole)),
            "usage_ratio": model.data(index, DriveUsageRole),
        }

    # ── sizeHint ────────────────────────────────────────────────────────────

    @staticmethod
    def _calc_card_size(config: Dict[str, Any], scale: float = 1.0) -> tuple:
        """根据配置计算卡片默认宽度和高度（支持双行文件名）。"""
        key = (id(config), scale)
        cached = _CARD_SIZE_CACHE.get(key)
        if cached is not None:
            return cached
        padding = int(config["padding"] * scale)
        gap = int(config["gap"] * scale)
        media_size = int(config["media_size"] * scale)
        fm = _get_title_metrics(config)
        line_height = fm.height() + 2  # 行高 + 行间距
        text_height = line_height * 2  # 双行
        width = padding * 2 + media_size
        height = padding * 2 + media_size + gap + text_height
        result = (width, height)
        _CARD_SIZE_CACHE[key] = result
        return result

    @staticmethod
    def _calc_list_size(config: Dict[str, Any], scale: float = 1.0) -> tuple:
        """根据配置计算列表模式默认宽度和高度（仅一行文件名）。"""
        key = (id(config), scale)
        cached = _LIST_SIZE_CACHE.get(key)
        if cached is not None:
            return cached
        padding = int(config["padding"] * scale)
        media_size = int(config["media_size"] * scale)
        fm = _get_title_metrics(config)
        text_height = fm.height() + 4
        width = 200
        height = padding * 2 + max(media_size, text_height)
        result = (width, height)
        _LIST_SIZE_CACHE[key] = result
        return result

    @staticmethod
    def _calc_list_detail_size(config: Dict[str, Any], scale: float = 1.0) -> tuple:
        """根据配置计算详细条形模式默认宽度和高度（文件名 + 辅助信息双行）。"""
        key = (id(config), scale)
        cached = _LIST_DETAIL_SIZE_CACHE.get(key)
        if cached is not None:
            return cached
        padding = int(config["padding"] * scale)
        media_size = int(config["media_size"] * scale)
        title_fm = get_card_font_metrics(
            "Microsoft YaHei UI", config["title_size"], config["title_weight"]
        )
        sub_fm = get_card_font_metrics(
            "Microsoft YaHei UI", config["subtitle_size"], config["subtitle_weight"]
        )
        line_gap = 3
        text_height = title_fm.height() + line_gap + sub_fm.height() + 4
        width = 200
        height = padding * 2 + max(media_size, text_height)
        result = (width, height)
        _LIST_DETAIL_SIZE_CACHE[key] = result
        return result

    def sizeHint(
        self,
        option: Optional[QStyleOptionViewItem],
        index: Optional[QModelIndex],
    ) -> QSize:
        """返回 item 的建议尺寸（行级结果缓存，消除 paint 内重复计算）。

        尺寸只取决于「布局模式 + 卡片缩放 + 模型给出的 CardWidthRole」，故缓存
        键为 ``(layout_mode, scale, row)``；模型复位/行增删/布局重排/CardWidthRole
        变化时整体清空（见 ``_on_model_data_changed`` 等槽）。

        Args:
            option: 样式选项（当前实现未使用，保持基类签名）。
            index: 模型索引；无效时返回配置默认尺寸。

        Returns:
            QSize: item 建议尺寸。
        """
        return self._cached_size_hint(option, index)

    def _compute_size_hint(
        self,
        option: Optional[QStyleOptionViewItem],
        index: Optional[QModelIndex],
    ) -> QSize:
        """未经缓存的 sizeHint 计算（原实现，行为不变）。

        Args:
            option: 样式选项（未使用）。
            index: 模型索引。

        Returns:
            QSize: item 建议尺寸。
        """
        if self._layout_mode == "card":
            config = CARD_CONFIG
            if index is not None and index.isValid():
                model = index.model()
                if model is not None:
                    card_width = model.data(index, CardWidthRole)
                    if card_width is not None and int(card_width) > 0:
                        _, height = self._calc_card_size(config, self._card_scale)
                        return QSize(int(card_width), height)
            width, height = self._calc_card_size(config, self._card_scale)
            return QSize(width, height)
        elif self._layout_mode == "list_detail":
            config = LIST_CONFIG
            if index is not None and index.isValid():
                model = index.model()
                if model is not None:
                    card_width = model.data(index, CardWidthRole)
                    if card_width is not None and int(card_width) > 0:
                        _, height = self._calc_list_detail_size(config, self._card_scale)
                        return QSize(int(card_width), height)
            width, height = self._calc_list_detail_size(config, self._card_scale)
            return QSize(width, height)
        else:
            config = LIST_CONFIG
            if index is not None and index.isValid():
                model = index.model()
                if model is not None:
                    card_width = model.data(index, CardWidthRole)
                    if card_width is not None and int(card_width) > 0:
                        _, height = self._calc_list_size(config, self._card_scale)
                        return QSize(int(card_width), height)
            width, height = self._calc_list_size(config, self._card_scale)
            return QSize(width, height)

    def _cached_size_hint(
        self,
        option: Optional[QStyleOptionViewItem],
        index: Optional[QModelIndex],
    ) -> QSize:
        """带行级缓存的 sizeHint（键含布局模式与缩放档位）。

        Args:
            option: 样式选项。
            index: 模型索引。

        Returns:
            QSize: item 建议尺寸（返回副本，避免调用方原地修改污染缓存）。
        """
        key = None
        if index is not None and index.isValid():
            try:
                self._ensure_model_hooked(index.model())
            except Exception as exc:
                debug(f"挂接模型失效信号失败：{exc}")
            key = (self._layout_mode, self._card_scale, index.row())
            cached = self._size_hint_cache.get(key)
            if cached is not None:
                self._size_hint_cache.move_to_end(key)
                return QSize(cached)
        size = self._compute_size_hint(option, index)
        if key is not None:
            self._size_hint_cache[key] = QSize(size)
            if len(self._size_hint_cache) > _SIZE_HINT_CACHE_CAP:
                self._size_hint_cache.popitem(last=False)
        return size

    # ── 模型失效信号（sizeHint 行级缓存）─────────────────────────────────

    def _ensure_model_hooked(self, model: Optional[object]) -> None:
        """挂接模型失效信号，保证行级 sizeHint 缓存不会跨模型状态串值。

        Args:
            model: item 所属模型；``None`` 时仅记录，不连接。
        """
        if model is self._hooked_model:
            return
        for signal, slot in self._model_connections:
            try:
                signal.disconnect(slot)
            except Exception:
                pass  # 旧模型已销毁/未连接时忽略
        self._model_connections = []
        self._hooked_model = model
        self._size_hint_cache.clear()
        self._info_cache.clear()
        if model is None:
            return
        try:
            pairs = (
                (model.dataChanged, self._on_model_data_changed),
                (model.modelReset, self._on_model_structure_changed),
                (model.rowsInserted, self._on_model_structure_changed),
                (model.rowsRemoved, self._on_model_structure_changed),
                (model.layoutChanged, self._on_model_structure_changed),
            )
            for signal, slot in pairs:
                signal.connect(slot)
                self._model_connections.append((signal, slot))
        except Exception as exc:
            self._model_connections = []
            debug(f"挂接模型失效信号失败：{exc}")

    def _on_model_data_changed(
        self,
        top_left: Optional[QModelIndex] = None,
        bottom_right: Optional[QModelIndex] = None,
        roles: Optional[list] = None,
    ) -> None:
        """模型数据变化：按行区间局部失效行缓存，sizeHint 缓存仅宽度相关时失效。"""
        if (
            top_left is not None
            and bottom_right is not None
            and top_left.isValid()
            and bottom_right.isValid()
        ):
            r0 = top_left.row()
            r1 = bottom_right.row()
            if r0 <= r1:
                if (r1 - r0 + 1) >= len(self._info_cache):
                    self._info_cache.clear()
                else:
                    for row in range(r0, r1 + 1):
                        self._info_cache.pop(row, None)
            else:
                self._info_cache.clear()
        else:
            self._info_cache.clear()
        if roles and CardWidthRole not in roles:
            return
        self._size_hint_cache.clear()

    def _on_model_structure_changed(self, *_args) -> None:
        """模型复位/行增删/布局重排：行号映射失效，清空 sizeHint 缓存。"""
        self._size_hint_cache.clear()
        self._info_cache.clear()

    # ── paint ────────────────────────────────────────────────────────────

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        # 帧时间剖析（SPK_FRAME_PROFILING=1 启用，默认关闭零开销）：
        # 仅测量，不改变任何绘制行为。
        _frame_token = begin_frame()
        try:
            self._paint_impl(painter, option, index)
        finally:
            end_frame(_frame_token)

    def _paint_impl(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        """paint() 的实际绘制体（被帧剖析钩子包裹，行为与原 paint 一致）。

        Args:
            painter: 绘制器。
            option: 样式选项。
            index: 模型索引。
        """
        painter.save()
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.TextAntialiasing)
        # 将绘制严格限制在 item 的 grid cell 内，避免 hover 时阴影/背景
        # 因网格偏移溢出到相邻 item 区域而形成残影
        painter.setClipRect(option.rect)

        # 挂接模型失效信号（`is` 比较，挂接后零开销）。不能只依赖 sizeHint：
        # 网格尺寸固定时 Qt 不一定逐行调用 sizeHint，若等待它来挂接，
        # 缩略图到位发出的 dataChanged 可能永远到不了这里，行数据缓存就会
        # 一直返回占位图标。
        try:
            self._ensure_model_hooked(index.model())
        except Exception as exc:
            debug(f"挂接模型失效信号失败：{exc}")
        file_info = self._cached_file_info(index)
        is_selected = file_info.get("is_selected", False)
        is_previewing = file_info.get("is_previewing", False)
        is_hovered = bool(option.state & QStyle.State_MouseOver)
        is_in_pool = self._is_row_in_pool(index.row(), file_info.get("path", ""))

        card_rect = self._resolve_card_rect(option, index)

        # 卡片状态过渡动画：检测状态位变化并启动背景/边框过渡
        # （框选选中态即时切换，不参与过渡动画）
        self._sync_state_transition(index, file_info, is_in_pool, is_previewing, is_selected)
        transition = self._transitions.get(index.row()) if self._transitions else None
        if transition is not None and transition.t >= 1.0:
            # 兜底清理（正常由定时器移除）
            self._transitions.pop(index.row(), None)
            transition = None

        # hover 覆盖层透明度过渡：淡入/淡出（比状态过渡更短）
        # 注意：默认值必须为 0.0 并与 _sync_hover_overlay 内部一致——若首次
        # hover paint 时默认取 1.0，会先画一帧全量覆盖层再回落淡入，造成闪烁
        # 框选选中态有独立的底色/虚线边框视觉，不再借用 hover 覆盖层。
        self._sync_hover_overlay(index, is_hovered)
        hover_overlay_progress = self._hover_overlay_progress.get(index.row(), 0.0)
        # 预览态动效：同步流光淡入/淡出目标并维护共享时钟（非预览态无任何开销）。
        self._sync_preview_glow(index.row(), is_previewing)
        preview_opacity = self._preview_opacity.get(
            index.row(), 1.0 if is_previewing else 0.0
        )

        if self._paint_row_cached(
            painter, card_rect, index, file_info, is_hovered, is_selected,
            is_previewing, is_in_pool, transition, hover_overlay_progress,
            preview_opacity,
        ):
            painter.restore()
            return

        if self._layout_mode == "card":
            self._paint_card(
                painter, card_rect, file_info, is_hovered, is_selected, is_previewing,
                is_in_pool=is_in_pool, transition=transition,
                hover_overlay_progress=hover_overlay_progress,
                preview_opacity=preview_opacity,
            )
        else:
            self._paint_list(
                painter, card_rect, file_info, is_hovered, is_selected, is_previewing,
                is_in_pool=is_in_pool, transition=transition,
                hover_overlay_progress=hover_overlay_progress,
                preview_opacity=preview_opacity,
                show_details=(self._layout_mode == "list_detail"),
            )

        painter.restore()

    def _cached_file_info(self, index: QModelIndex) -> Dict[str, Any]:
        """按行缓存 ``_get_file_info`` 的结果（供 paint 热路径使用）。

        滚动时每帧要画 30+ 行，每行 ``_get_file_info`` 会发 11 次 ``model.data()``
        虚调用（实测 ≈0.2ms/行 → 每帧 ~6ms）。行数据只在 ``dataChanged`` /
        ``modelReset`` / 行增删 / 布局重排时变化，故缓存并在那些信号里整体失效。

        Args:
            index: 模型索引。

        Returns:
            文件信息字典（同一行在同一代内返回同一个字典对象）。
        """
        row = index.row()
        cached = self._info_cache.get(row)
        if cached is not None:
            return cached
        info = self._get_file_info(index)
        # 限制 _info_cache 上限为 256 行，防止浏览 3000~10000 图目录滚动后强引用
        # QPixmap 无界堆积（500MB~2GB+）绕过 FileIconManager 与 QPixmapCache 预算。
        if len(self._info_cache) >= 256:
            for stale_row in list(self._info_cache)[:128]:
                self._info_cache.pop(stale_row, None)
        self._info_cache[row] = info
        return info

    def _drop_hover_pixmaps(self, row: int) -> None:
        """清理某一行 hover 过渡中间帧的行缓存，仅保留 0.0/1.0 端点帧。

        Args:
            row: 模型行号。
        """
        stale = [
            key for key in self._row_pixmaps
            if key[0] == row
            and len(key) > _ROW_KEY_HOVER_PROGRESS_INDEX
            and 0.0 < float(key[_ROW_KEY_HOVER_PROGRESS_INDEX]) < 1.0
        ]
        for key in stale:
            self._row_pixmaps.pop(key, None)

    def _paint_row_cached(
        self,
        painter: QPainter,
        card_rect: QRectF,
        index: QModelIndex,
        file_info: Dict[str, Any],
        is_hovered: bool,
        is_selected: bool,
        is_previewing: bool,
        is_in_pool: bool,
        transition: Optional[_StateTransition],
        hover_overlay_progress: float,
        preview_opacity: float = 0.0,
    ) -> bool:
        """用行级 pixmap 缓存绘制「静态行」，命中即返回 True。

        滚动一次会让 QListView 重绘整个视口（30+ 行 × ≈1.4ms），实测单次滚轮
        就阻塞 ~40ms、帧率掉到 20~30fps。静态行与 hover 覆盖层过渡帧的画面
        只取决于「文件信息 + 状态 + 尺寸 + 配色 + 量化后的覆盖层进度」，与
        绘制位置无关，因此统一缓存成 QPixmap 后直接 blit。hover 帧不能回退
        viewport 直绘：直绘的不透明表面会启用 ClearType，而透明 pixmap 只能
        走灰度抗锯齿，两条路径的字形度量/相位不同，动画首尾切换时会表现为
        文字与缩略图的跳动。只有状态过渡与预览流光仍走原路径。

        Args:
            painter: 外层绘制器。
            card_rect: 卡片矩形（逻辑坐标，相对视口）。
            index: 模型索引。
            file_info: 文件信息字典。
            is_hovered: 是否悬停。
            is_selected: 是否框选选中。
            is_previewing: 是否预览中。
            is_in_pool: 是否已在文件池。
            transition: 进行中的状态过渡。
            hover_overlay_progress: hover 覆盖层透明度进度。
            preview_opacity: 预览流光整体透明度（>0 说明有叠层或淡出尚未结束）。

        Returns:
            True 表示已用缓存画完，调用方不应再画；False 表示需要原路径绘制。
        """
        if transition is not None or is_previewing or preview_opacity > 0.002:
            return False
        # 动画每帧透明度都不同，按 1/64 量化后逐帧缓存，使 hover 淡入淡出与
        # 静止态共用同一套 pixmap 光栅化与 blit 落位。
        clamped = max(0.0, min(1.0, float(hover_overlay_progress)))
        hover_q = round(clamped * _HOVER_CACHE_STEPS) / _HOVER_CACHE_STEPS
        width = card_rect.width()
        height = card_rect.height()
        if width < 1.0 or height < 1.0:
            return False

        device = painter.device()
        dpr = float(device.devicePixelRatioF() or 1.0) if device is not None else 1.0
        raw_x_dev = card_rect.x() * dpr
        raw_y_dev = card_rect.y() * dpr
        origin_x_dev = math.floor(raw_x_dev + 1e-6)
        origin_y_dev = math.floor(raw_y_dev + 1e-6)
        origin_x = origin_x_dev / dpr
        origin_y = origin_y_dev / dpr
        # 直接在设备像素域相减，避免 card_rect.y() - (origin_y_dev / dpr)
        # 在 1.25/1.5/1.75 DPR 下因浮点消去误差把 0.5px 算成 0.49999999999999px。
        paint_offset_x = (raw_x_dev - origin_x_dev) / dpr
        paint_offset_y = (raw_y_dev - origin_y_dev) / dpr
        offset_x = round(paint_offset_x, 4)
        offset_y = round(paint_offset_y, 4)
        icon_pixmap = file_info.get("icon_pixmap")
        icon_key = (
            int(icon_pixmap.cacheKey())
            if isinstance(icon_pixmap, QPixmap) and not icon_pixmap.isNull()
            else id(icon_pixmap)
        )
        has_thumbnail = bool(file_info.get("has_thumbnail", False))
        show_badge = self._show_thumbnail_type_badge and has_thumbnail
        badge_pixmap = file_info.get("type_icon_pixmap") if show_badge else None
        badge_key = (
            int(badge_pixmap.cacheKey())
            if isinstance(badge_pixmap, QPixmap) and not badge_pixmap.isNull()
            else 0
        )
        key = (
            index.row(),
            file_info.get("path", ""),
            file_info.get("name", ""),
            file_info.get("size", 0),
            file_info.get("modified", ""),
            file_info.get("suffix", ""),
            bool(file_info.get("is_drive", False)),
            file_info.get("usage_ratio"),
            icon_key,
            round(width, 1),
            round(height, 1),
            offset_x,
            offset_y,
            dpr,
            is_hovered,
            is_selected,
            is_in_pool,
            hover_q,
            id(_get_colors()),
            self._layout_mode,
            bool(file_info.get("size_calculating", False)),
            # 新字段必须追加在末尾，保持 _ROW_KEY_HOVER_PROGRESS_INDEX == 17 不变。
            show_badge,
            badge_key,
        )
        pixmap = self._row_pixmaps.get(key)
        if pixmap is None:
            phys_w = max(1, int(math.ceil((width + paint_offset_x) * dpr)))
            phys_h = max(1, int(math.ceil((height + paint_offset_y) * dpr)))
            pixmap = QPixmap(phys_w, phys_h)
            if pixmap.isNull():
                return False
            pixmap.setDevicePixelRatio(dpr)
            pixmap.fill(Qt.transparent)
            row_painter = QPainter(pixmap)
            try:
                row_painter.setRenderHint(QPainter.Antialiasing)
                row_painter.setRenderHint(QPainter.TextAntialiasing)
                row_painter.translate(paint_offset_x, paint_offset_y)
                row_rect = QRectF(0.0, 0.0, width, height)
                if self._layout_mode == "card":
                    self._paint_card(
                        row_painter, row_rect, file_info, is_hovered, is_selected,
                        is_previewing, is_in_pool=is_in_pool, transition=None,
                        hover_overlay_progress=hover_q,
                    )
                else:
                    self._paint_list(
                        row_painter, row_rect, file_info, is_hovered, is_selected,
                        is_previewing, is_in_pool=is_in_pool, transition=None,
                        hover_overlay_progress=hover_q,
                        show_details=(self._layout_mode == "list_detail"),
                    )
            finally:
                row_painter.end()
            if len(self._row_pixmaps) >= _ROW_PIXMAP_LIMIT:
                for stale in list(self._row_pixmaps)[: len(self._row_pixmaps) // 2]:
                    self._row_pixmaps.pop(stale, None)
            self._row_pixmaps[key] = pixmap
        painter.drawPixmap(QPointF(origin_x, origin_y), pixmap)
        return True

    def _resolve_card_rect(
        self,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> QRect:
        """解析卡片最终绘制矩形（在 grid cell 内居中）。"""
        rect = QRect(option.rect)
        target_size = self.sizeHint(option, index)
        if not target_size.isValid():
            return rect
        target_width = min(rect.width(), target_size.width())
        target_height = min(rect.height(), target_size.height())
        offset_x = max(0, (rect.width() - target_width + 1) // 2)
        # 垂直方向紧贴单元格顶部，不做居中：gridSize 为行距预留的额外高度
        # 统一落在卡片下方，使第一排卡片距容器上边缘的间距与文件储存池一致，
        # 且不改变卡片之间的行距。
        offset_y = 0

        return QRect(
            rect.x() + offset_x,
            rect.y() + offset_y,
            target_width,
            target_height,
        )

    def _get_scaled_config(self, config: Dict[str, Any]) -> Dict[str, Any]:
        """获取缩放后的绘制配置（结果按 (config, scale) 缓存，避免每帧重算）。"""
        scale = self._card_scale
        key = (id(config), scale)
        cached = _SCALED_CONFIG_CACHE.get(key)
        if cached is not None:
            return cached
        result = {
            "padding": int(config["padding"] * scale),
            "gap": int(config["gap"] * scale),
            "radius": max(1, int(config["radius"] * scale)),
            "media_size": int(config["media_size"] * scale),
            "icon_size": max(1, int(config["icon_size"] * scale)),
            "title_size": config["title_size"],
            "title_weight": config["title_weight"],
            "subtitle_size": config["subtitle_size"],
            "subtitle_weight": config["subtitle_weight"],
            "desc_size": config["desc_size"],
            "desc_weight": config["desc_weight"],
        }
        _SCALED_CONFIG_CACHE[key] = result
        return result

    @staticmethod
    def _draw_media(
        painter: QPainter,
        media_rect: QRectF,
        file_info: Dict[str, Any],
        drive_vertical_offset: float = 0.0,
        show_thumbnail_type_badge: bool = True,
    ) -> None:
        """Draw a drive ring or fall back to the normal file icon."""
        if file_info.get("is_drive") and file_info.get("usage_ratio") is not None:
            value = max(0.0, min(1.0, float(file_info["usage_ratio"])))
            ring_rect = media_rect.translated(0.0, drive_vertical_offset)
            StyledProgressCircle.paint_progress(
                painter,
                ring_rect,
                value,
                StyledProgressCircle.variant_for_value(value),
                fit_to_rect=True,
            )
            return
        icon_pixmap = file_info.get("icon_pixmap")
        if icon_pixmap and not icon_pixmap.isNull():
            badge_pixmap = (
                file_info.get("type_icon_pixmap")
                if show_thumbnail_type_badge and file_info.get("has_thumbnail", False)
                else None
            )
            FileCardDelegate._draw_icon_pixmap(
                painter,
                icon_pixmap,
                media_rect,
                badge_pixmap=badge_pixmap,
            )
            return
        suffix = file_info.get("suffix", "")
        is_dir = file_info.get("is_dir", False)
        icon_char = "D" if is_dir else (suffix[0].upper() if suffix else "?")
        media_size = min(media_rect.width(), media_rect.height())
        icon_font_size = max(1, int(media_size * 0.6 * _MEDIA_ICON_SCALE))
        painter.setFont(QFont("Segoe UI", icon_font_size, QFont.Bold))
        painter.setPen(_get_colors()["icon"])
        painter.drawText(media_rect, Qt.AlignCenter, icon_char)

    def _paint_card(
        self,
        painter: QPainter,
        rect: QRect,
        file_info: Dict[str, Any],
        is_hovered: bool,
        is_selected: bool,
        is_previewing: bool,
        is_in_pool: bool = False,
        transition: Optional[_StateTransition] = None,
        hover_overlay_progress: float = 1.0,
        preview_opacity: float = 0.0,
    ) -> None:
        colors = _get_colors()
        config = self._get_scaled_config(CARD_CONFIG)
        padding = config["padding"]
        radius = config["radius"]
        gap = config["gap"]
        media_size = config["media_size"]

        rx = rect.x()
        ry = rect.y()
        w = rect.width()
        h = rect.height()
        card_rect = QRectF(rx, ry, w, h)

        # 状态表面（边框+背景）：无过渡按状态直绘；有过渡颜色插值/交叉淡化
        if transition is not None:
            border_width = transition.from_v.width + (
                transition.to_v.width - transition.from_v.width
            ) * self._ease_out_cubic(transition.t)
        elif is_previewing:
            border_width = 2
        elif is_selected:
            border_width = 1.5
        else:
            border_width = 1

        # 内缩 border_width/2 绘制，避免边框被 item 的 clipRect 裁切
        # （参考 FileBlockCard._paint_card 的 adjusted 内缩方案）
        draw_rect = card_rect.adjusted(
            border_width / 2.0,
            border_width / 2.0,
            -border_width / 2.0,
            -border_width / 2.0,
        )
        self._paint_state_surface(
            painter, draw_rect, radius, is_previewing, is_in_pool, transition,
            is_selected=is_selected,
        )

        # hover 反馈（所有状态统一）：叠加 25% 主题色覆盖层（透明度过渡动画）
        # 框选选中态有独立底色/虚线边框，不再叠加 hover 覆盖层。
        if is_hovered or hover_overlay_progress > 0.003:
            painter.setPen(Qt.NoPen)
            painter.setBrush(self._scaled_color(colors["hover_overlay"], hover_overlay_progress))
            painter.drawRoundedRect(draw_rect, radius, radius)

        # Media 区域 — 无灰色背景填充，图标直接绘制并填充满整个区域
        media_x = rx + (w - media_size) / 2.0
        media_y = ry + padding

        self._draw_media(
            painter,
            QRectF(media_x, media_y, media_size, media_size),
            file_info,
            drive_vertical_offset=2.0,
            show_thumbnail_type_badge=self._show_thumbnail_type_badge,
        )

        # 文字区域
        text_x = rx + padding
        text_y = media_y + media_size + gap
        text_w = w - padding * 2
        text_h = h - (text_y - ry) - padding
        self._draw_text(painter, QRectF(text_x, text_y, text_w, text_h), config, file_info, align=Qt.AlignCenter)
        if preview_opacity > 0.002:
            self._paint_preview_effects(painter, card_rect, radius, preview_opacity)

    def _paint_list(
        self,
        painter: QPainter,
        rect: Any,
        file_info: Dict[str, Any],
        is_hovered: bool,
        is_selected: bool,
        is_previewing: bool,
        is_in_pool: bool = False,
        transition: Optional[_StateTransition] = None,
        hover_overlay_progress: float = 1.0,
        preview_opacity: float = 0.0,
        show_details: bool = False,
    ) -> None:
        colors = _get_colors()
        config = self._get_scaled_config(LIST_CONFIG)
        padding = config["padding"]
        radius = config["radius"]
        gap = config["gap"]
        media_size = config["media_size"]

        rx = rect.x()
        ry = rect.y()
        w = rect.width()
        h = rect.height()
        card_rect = QRectF(rx, ry, w, h)

        # 状态表面（边框+背景）：无过渡按状态直绘；有过渡颜色插值/交叉淡化
        if transition is not None:
            border_width = transition.from_v.width + (
                transition.to_v.width - transition.from_v.width
            ) * self._ease_out_cubic(transition.t)
        elif is_previewing:
            border_width = 2
        elif is_selected:
            border_width = 1.5
        else:
            border_width = 1

        # 内缩 border_width/2 绘制，避免边框被 item 的 clipRect 裁切
        # （参考 FileBlockCard._paint_card 的 adjusted 内缩方案）
        draw_rect = card_rect.adjusted(
            border_width / 2.0,
            border_width / 2.0,
            -border_width / 2.0,
            -border_width / 2.0,
        )
        self._paint_state_surface(
            painter, draw_rect, radius, is_previewing, is_in_pool, transition,
            is_selected=is_selected,
        )

        # hover 反馈（所有状态统一）：叠加 25% 主题色覆盖层（透明度过渡动画）
        # 框选选中态有独立底色/虚线边框，不再叠加 hover 覆盖层。
        if is_hovered or hover_overlay_progress > 0.003:
            painter.setPen(Qt.NoPen)
            painter.setBrush(self._scaled_color(colors["hover_overlay"], hover_overlay_progress))
            painter.drawRoundedRect(draw_rect, radius, radius)

        # Media 区域（左）— 无灰色背景填充，图标直接绘制并填充满整个区域
        media_x = rx + padding
        media_y = ry + (h - media_size) / 2.0

        self._draw_media(
            painter,
            QRectF(media_x, media_y, media_size, media_size),
            file_info,
            show_thumbnail_type_badge=self._show_thumbnail_type_badge,
        )

        # 文字区域（右）：垂直方向覆盖卡片全高，由 _draw_text 内部
        # 将文本块整体垂直居中（不再硬编码距卡片顶部的 padding 偏移，
        # 卡片随缩放变矮时文本始终保持垂直居中）。
        text_x = media_x + media_size + gap
        text_y = ry
        text_w = w - padding * 2 - media_size - gap
        text_h = h
        text_rect = QRectF(text_x, text_y, text_w, text_h)
        if show_details:
            self._draw_list_detail_text(painter, text_rect, config, file_info)
        else:
            self._draw_text(painter, text_rect, config, file_info)
        if preview_opacity > 0.002:
            self._paint_preview_effects(painter, card_rect, radius, preview_opacity)

    # ── 文字绘制 ──────────────────────────────────────────────────────────

    @staticmethod
    def _draw_list_detail_text(
        painter: QPainter,
        rect: QRectF,
        config: Dict[str, Any],
        file_info: Dict[str, Any],
    ) -> None:
        """绘制详细条形卡片的双行文本：第一行文件名，第二行日期 · 体积 · 格式。

        两行均为单行左对齐并按可用宽度右侧省略，整体垂直居中。
        """
        max_w = int(rect.width())
        if max_w <= 0:
            return
        colors = _get_colors()
        name = str(file_info.get("name") or "")
        meta_text = _format_detail_meta(file_info)

        title_font = get_card_font(
            "Microsoft YaHei UI", config["title_size"], config["title_weight"]
        )
        title_fm = get_card_font_metrics(
            "Microsoft YaHei UI", config["title_size"], config["title_weight"]
        )
        title_h = title_fm.height()

        if not meta_text:
            block_y = rect.y() + max(0.0, (rect.height() - title_h) / 2.0)
            painter.setFont(title_font)
            painter.setPen(colors["title"])
            painter.drawText(
                QRectF(rect.x(), block_y, max_w, title_h),
                Qt.AlignLeft | Qt.AlignVCenter | Qt.TextDontClip,
                title_fm.elidedText(name, Qt.ElideRight, max_w),
            )
            return

        sub_font = get_card_font(
            "Microsoft YaHei UI", config["subtitle_size"], config["subtitle_weight"]
        )
        sub_fm = get_card_font_metrics(
            "Microsoft YaHei UI", config["subtitle_size"], config["subtitle_weight"]
        )
        sub_h = sub_fm.height()
        line_gap = 3
        block_h = title_h + line_gap + sub_h
        block_y = rect.y() + max(0.0, (rect.height() - block_h) / 2.0)

        painter.setFont(title_font)
        painter.setPen(colors["title"])
        painter.drawText(
            QRectF(rect.x(), block_y, max_w, title_h),
            Qt.AlignLeft | Qt.AlignTop | Qt.TextDontClip,
            title_fm.elidedText(name, Qt.ElideRight, max_w),
        )

        painter.setFont(sub_font)
        painter.setPen(colors["subtitle"])
        painter.drawText(
            QRectF(rect.x(), block_y + title_h + line_gap, max_w, sub_h),
            Qt.AlignLeft | Qt.AlignTop | Qt.TextDontClip,
            sub_fm.elidedText(meta_text, Qt.ElideRight, max_w),
        )

    @staticmethod
    def _draw_text(
        painter: QPainter,
        rect: QRectF,
        config: Dict[str, Any],
        file_info: Dict[str, Any],
        align: int = Qt.AlignLeft,
    ) -> None:
        """绘制文件名（单行居中或双行折行 + 第二行省略）。

        断行/省略结果按 ``(name, max_w, 字体)`` 缓存（见 ``_get_text_layout``），
        绘制坐标与算法与旧实现逐字一致。

        Args:
            painter: 已激活的 QPainter。
            rect: 文本区域矩形。
            config: 当前配置（标题字号/字重）。
            file_info: 文件信息字典。
            align: 水平对齐方式。
        """
        colors = _get_colors()
        name = file_info.get("name", "")
        painter.setPen(colors["title"])
        # 字体、断行与双行文本坐标统一由 card_core 提供；align 保留各形态差异
        # （网格居中 / 列表左对齐）。
        paint_two_line_title(
            painter,
            rect,
            name,
            config["title_size"],
            config["title_weight"],
            align,
        )
