"""
文件信息采集服务（纯逻辑层，不依赖任何 Qt 控件）

面向新界面「统一文件信息预览器」：
- 基础信息：stat / 轻量读头采集（图片、音频、视频、文本、压缩包、字体）
- 详细信息：按类型展开计算（含 EXIF 常用子集与全量标签）
- 哈希值：MD5 / SHA1 / SHA256 单次读盘并行计算
- 缓存：``<data>/cache/file_info.json``（与旧版同结构，路径统一到新布局，
  version=2，仅缓存详细信息 rows 与哈希；文件 mtime_ns/size 变动自动失效）

本模块不得导入 PySide6 / UI 组件，便于脱离界面做单元测试。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from sopeek.core.native.bridges.media_probe import run_ffprobe_json
from sopeek.utils.app_logger import debug, error



# Optional metadata dependencies are loaded only when the corresponding
# information panel feature is actually requested.
mutagen_file = None
Image = None
chardet = None
exifread = None


def _ensure_mutagen() -> Any:
    """Load mutagen once for audio metadata extraction."""
    global mutagen_file
    if mutagen_file is None:
        try:
            from mutagen import File as loader
        except ImportError:
            return None
        mutagen_file = loader
    return mutagen_file


def _ensure_pil() -> Any:
    """Load Pillow once for image metadata extraction."""
    global Image
    if Image is None:
        try:
            from PIL import Image as loader
        except ImportError:
            return None
        Image = loader
    return Image


def _ensure_chardet() -> Any:
    """Load chardet once for the Python encoding fallback."""
    global chardet
    if chardet is None:
        try:
            import chardet as loader
        except ImportError:
            return None
        chardet = loader
    return chardet


def _ensure_exifread() -> Any:
    """Load exifread once for the EXIF fallback parser."""
    global exifread
    if exifread is None:
        try:
            import exifread as loader
        except ImportError:
            return None
        exifread = loader
    return exifread

try:
    import magic
except ImportError:  # pragma: no cover - 依赖缺失时的兜底
    magic = None


# ---------------------------------------------------------------------------
# 常量与分组
# ---------------------------------------------------------------------------

CACHE_VERSION = 2
CACHE_FILE_NAME = "file_info.json"


def _default_cache_path() -> Path:
    """默认缓存路径：``<data>/cache/file_info.json``。"""
    from sopeek._paths import file_info_cache_file

    return file_info_cache_file()


# 表示「无法获取 / 无值」的通用占位
UNAVAILABLE = "-"

_IMAGE_EXTS = frozenset({
    "jpg", "jpeg", "png", "gif", "bmp", "tif", "tiff", "webp",
    "avif", "heic", "heif", "ico",
})
_RAW_EXTS = frozenset({"cr2", "cr3", "nef", "arw", "dng", "orf"})
_SVG_EXTS = frozenset({"svg", "svgz"})
_VIDEO_EXTS = frozenset({
    "mp4", "m4v", "mov", "avi", "mkv", "wmv", "flv", "webm",
    "mpeg", "mpg", "mxf", "3gp", "ogv", "rmvb", "m2ts", "ts", "mts", "vob",
})
_AUDIO_EXTS = frozenset({
    "mp3", "wav", "flac", "ogg", "wma", "m4a", "aif", "aiff",
    "ape", "opus", "aac", "ac3", "mka",
})
_TEXT_EXTS = frozenset({
    "txt", "md", "markdown", "rst", "log", "csv",
    "py", "pyw", "java", "cpp", "cc", "cxx", "c", "h", "hpp", "cs",
    "js", "jsx", "ts", "tsx", "html", "htm", "css", "scss", "less",
    "php", "go", "rb", "swift", "kt", "kts", "yml", "yaml", "json",
    "xml", "toml", "ini", "cfg", "conf", "sh", "bat", "cmd", "ps1",
    "sql", "lua", "pl", "asm", "vue", "svelte",
})
_ARCHIVE_EXTS = frozenset({
    "zip", "rar", "tar", "gz", "tgz", "bz2", "xz", "7z",
    "iso", "cab", "arj", "lzh",
})
_FONT_EXTS = frozenset({"ttf", "otf", "woff", "woff2"})
_PDF_EXTS = frozenset({"pdf"})
_OFFICE_EXTS = frozenset({
    "doc", "docx", "xls", "xlsx", "ppt", "pptx", "odt", "ods", "odp",
})

_TEXT_EXT_COUNTS_THRESHOLD = 16 * 1024 * 1024  # 全量字数统计的字节上限

# EXIF 常用子集：短名 → 展示标签（RAW / JPEG / TIFF 等通用）
_EXIF_COMMON_LABELS: Dict[str, str] = {
    "Make": "相机厂商",
    "Model": "相机型号",
    "LensModel": "镜头型号",
    "DateTimeOriginal": "拍摄时间",
    "DateTime": "文件时间",
    "ExposureTime": "快门速度",
    "FNumber": "光圈值",
    "ExposureBiasValue": "曝光补偿",
    "ISOSpeedRatings": "ISO",
    "FocalLength": "焦距",
    "FocalLengthIn35mmFilm": "等效焦距",
    "WhiteBalance": "白平衡",
    "Flash": "闪光灯",
    "MeteringMode": "测光模式",
    "ExposureMode": "曝光模式",
    "ExposureProgram": "曝光程序",
    "SceneCaptureType": "场景类型",
    "Orientation": "方向",
    "Software": "处理软件",
    "ColorSpace": "色彩空间",
}

_EXIF_DROP_NAMES = frozenset({
    "jpegthumbnail", "thumbnailequipment", "thumbnailimagesize",
    "thumbnailoffset", "thumbnailbytes", "exifthumbnail", "makernote",
})

_FONT_NAME_ROWS: Tuple[Tuple[int, str], ...] = (
    (1, "字体名称"),
    (2, "字体样式"),
    (3, "唯一标识符"),
    (4, "全名"),
    (5, "版本"),
    (6, "PostScript 名称"),
)

# 归档魔数嗅探（zip/gzip/rar/7z/tar/iso），仅读文件头
_ARCHIVE_SIGNATURES = (
    (b"PK\x03\x04", "ZIP"),
    (b"PK\x05\x06", "ZIP"),
    (b"PK\x07\x08", "ZIP"),
    (b"\x1f\x8b", "GZIP"),
    (b"Rar!\x1a\x07", "RAR"),
    (b"7z\xbc\xaf\x27\x1c", "7Z"),
    (b"BZh", "BZIP2"),
    (b"\xfd7zXZ\x00", "XZ"),
    (b"\xed\xab\xee\xdb", "RPM"),
)

_CACHE_LOCK = threading.Lock()
_MAX_CACHE_ENTRIES = 800
_CACHE_FLUSH_DEBOUNCE_SEC = 0.35
# 内存缓存：{resolved_cache_file: (disk_sig, store_dict)}
_STORE_MEMORY_CACHE: Dict[Path, Tuple[Optional[Tuple[int, int]], Dict[str, Any]]] = {}
_DIRTY_STORES: Dict[Path, Dict[str, Any]] = {}
_FLUSH_TIMERS: Dict[Path, threading.Timer] = {}

# 媒体 ffprobe 探测内存缓存与异步在途集合（避免 UI 线程同步启动 ffprobe）
_MEDIA_PROBE_CACHE_LOCK = threading.Lock()
_MEDIA_PROBE_CACHE: Dict[str, Tuple[int, int, Dict[str, Any]]] = {}
_MEDIA_PROBE_INFLIGHT: set[str] = set()
_MEDIA_PROBE_CACHE_MAX = 256


def _is_qt_main_thread() -> bool:
    """判断当前是否运行在 Qt 主 UI 线程（不主动触发 PySide6 导入）。"""
    import sys

    qtcore = sys.modules.get("PySide6.QtCore")
    if qtcore is None:
        return False
    try:
        app = qtcore.QCoreApplication.instance()
        if app is None:
            return False
        return qtcore.QThread.currentThread() == app.thread()
    except Exception:
        return False


def _get_cached_media_probe(path: str) -> Optional[Dict[str, Any]]:
    """读取命中的媒体探测内存缓存；指纹不符或未命中返回 None。"""
    fp = _stat_fingerprint(path)
    if fp is None:
        return None
    key = _cache_key(path)
    with _MEDIA_PROBE_CACHE_LOCK:
        cached = _MEDIA_PROBE_CACHE.get(key)
        if cached is not None and cached[0] == fp["mtime_ns"] and cached[1] == fp["size"]:
            return dict(cached[2])
    return None


def _store_media_probe_cache(path: str, probe: Dict[str, Any]) -> None:
    """写入媒体探测内存缓存。"""
    fp = _stat_fingerprint(path)
    if fp is None:
        return
    key = _cache_key(path)
    with _MEDIA_PROBE_CACHE_LOCK:
        if len(_MEDIA_PROBE_CACHE) >= _MEDIA_PROBE_CACHE_MAX:
            _MEDIA_PROBE_CACHE.clear()
        _MEDIA_PROBE_CACHE[key] = (fp["mtime_ns"], fp["size"], dict(probe))


def probe_media_async(
    path: str,
    callback: Optional[Callable[[str, Dict[str, Any]], None]] = None,
) -> None:
    """在后台线程异步执行 ffprobe 并填充内存缓存。"""
    key = _cache_key(path)
    cached = _get_cached_media_probe(path)
    if cached is not None:
        if callback is not None:
            callback(path, cached)
        return

    with _MEDIA_PROBE_CACHE_LOCK:
        if key in _MEDIA_PROBE_INFLIGHT and callback is None:
            return
        _MEDIA_PROBE_INFLIGHT.add(key)

    def _worker() -> None:
        try:
            probe = _media_probe(path)
            _store_media_probe_cache(path, probe)
            if callback is not None:
                callback(path, probe)
        except Exception as exc:  # noqa: BLE001
            debug(f"[file_info_service] 后台 ffprobe 探测失败: {exc}")
            if callback is not None:
                callback(path, {})
        finally:
            with _MEDIA_PROBE_CACHE_LOCK:
                _MEDIA_PROBE_INFLIGHT.discard(key)

    threading.Thread(
        target=_worker,
        name="file-info-ffprobe",
        daemon=True,
    ).start()


def _disk_sig(cache_file: Path) -> Optional[Tuple[int, int]]:
    try:
        st = os.stat(cache_file)
        return (st.st_mtime_ns, st.st_size)
    except OSError:
        return None


def _flush_single_store(cache_file: Path) -> None:
    """将指定缓存文件的脏内存数据原子落盘。"""
    with _CACHE_LOCK:
        timer = _FLUSH_TIMERS.pop(cache_file, None)
        if timer is not None:
            timer.cancel()
        store = _DIRTY_STORES.pop(cache_file, None)
        if store is None:
            return
        snapshot = {
            "version": store.get("version", CACHE_VERSION),
            "files": {k: dict(v) for k, v in store.get("files", {}).items() if isinstance(v, dict)},
        }
    try:
        from sopeek.utils.atomic_json import write_json_atomic

        write_json_atomic(cache_file, snapshot, indent=2, backup=False)
        sig = _disk_sig(cache_file)
        with _CACHE_LOCK:
            if cache_file not in _DIRTY_STORES and cache_file in _STORE_MEMORY_CACHE:
                _STORE_MEMORY_CACHE[cache_file] = (sig, _STORE_MEMORY_CACHE[cache_file][1])
    except OSError as exc:
        error(f"[file_info_service] 写入缓存失败: {exc}")


def flush_cache(cache_path: Optional[str] = None) -> None:
    """立即将防抖队列中的文件信息缓存落盘（进程退出或测试同步用）。"""
    if cache_path is not None:
        _flush_single_store(get_cache_path(cache_path).resolve())
        return
    with _CACHE_LOCK:
        pending_files = list(_DIRTY_STORES.keys())
    for cf in pending_files:
        _flush_single_store(cf)


import atexit
atexit.register(flush_cache)


# ---------------------------------------------------------------------------
# 路径与缓存
# ---------------------------------------------------------------------------

def _cache_key(path: str) -> str:
    """缓存键：规范化绝对路径（Windows 大小写不敏感）。"""
    return os.path.normcase(os.path.normpath(os.path.abspath(path)))


def get_cache_path(cache_path: Optional[str] = None) -> Path:
    """解析缓存文件路径（测试可注入临时路径；默认路径每次惰性解析）。"""
    if cache_path:
        return Path(cache_path)
    return _default_cache_path()


def _read_store(cache_path: Optional[str] = None) -> Dict[str, Any]:
    """读取缓存仓库（优先命中内存缓存，避免每次全量 JSON 磁盘读取）。

    校验：顶层为 dict、``version`` 匹配、``files`` 为 dict；不满足
    均视为损坏缓存返回空结构（下次写入时整体重建）。
    """
    cache_file = get_cache_path(cache_path).resolve()
    with _CACHE_LOCK:
        dirty = _DIRTY_STORES.get(cache_file)
        if dirty is not None:
            return dirty
        sig = _disk_sig(cache_file)
        cached = _STORE_MEMORY_CACHE.get(cache_file)
        if cached is not None and cached[0] == sig:
            return cached[1]

    store: Dict[str, Any] = {"version": CACHE_VERSION, "files": {}}
    try:
        if cache_file.exists():
            with open(cache_file, "r", encoding="utf-8") as f:
                data = json.load(f)
            if (
                isinstance(data, dict)
                and data.get("version") == CACHE_VERSION
                and isinstance(data.get("files"), dict)
            ):
                store = data
    except (OSError, ValueError, TypeError):
        pass

    sig = _disk_sig(cache_file)
    with _CACHE_LOCK:
        if cache_file in _DIRTY_STORES:
            return _DIRTY_STORES[cache_file]
        _STORE_MEMORY_CACHE[cache_file] = (sig, store)
        return store


def _stat_fingerprint(path: str) -> Optional[Dict[str, Any]]:
    """文件指纹（mtime_ns + size），用于缓存失效判断。"""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return {"mtime_ns": st.st_mtime_ns, "size": st.st_size}


def read_cached(path: str, cache_path: Optional[str] = None) -> Optional[Dict[str, Any]]:
    """读取有效缓存条目。

    返回结构：``{"details": [[label, value], ...], "hashes": {...}}``；
    条目缺失、结构不符或文件指纹变化时返回 None。
    """
    key = _cache_key(path)
    fingerprint = _stat_fingerprint(path)
    if fingerprint is None:
        return None
    store = _read_store(cache_path)
    with _CACHE_LOCK:
        entry = store.get("files", {}).get(key)
        if not isinstance(entry, dict):
            return None
        if entry.get("mtime_ns") != fingerprint["mtime_ns"] or entry.get("size") != fingerprint["size"]:
            return None
        details = entry.get("details")
        hashes = entry.get("hashes")
        details_copy = [list(row) for row in details] if isinstance(details, list) and all(
            isinstance(row, (list, tuple)) and len(row) == 2 for row in details
        ) else []
        hashes_copy = dict(hashes) if isinstance(hashes, dict) else {}

    return {"details": details_copy, "hashes": hashes_copy}


def write_cached(
    path: str,
    *,
    details: Optional[List[Tuple[str, str]]] = None,
    hashes: Optional[Dict[str, str]] = None,
    cache_path: Optional[str] = None,
) -> None:
    """写入缓存条目（更新内存缓存并防抖异步落盘）。"""
    fingerprint = _stat_fingerprint(path)
    if fingerprint is None:
        return
    key = _cache_key(path)
    cache_file = get_cache_path(cache_path).resolve()
    store = _read_store(cache_path)
    with _CACHE_LOCK:
        entry = store.setdefault("files", {}).get(key)
        if not isinstance(entry, dict):
            entry = {}
            store["files"][key] = entry
        entry["mtime_ns"] = fingerprint["mtime_ns"]
        entry["size"] = fingerprint["size"]
        if details is not None:
            entry["details"] = [list(row) for row in details]
        if hashes is not None:
            entry["hashes"] = dict(hashes)
        files = store["files"]
        # LRU：本次写入的条目冒泡到末尾（最近使用），超出上限时从头部（最旧）驱逐。
        if key in files:
            files[key] = files.pop(key)
        if len(files) > _MAX_CACHE_ENTRIES:
            for stale_key in list(files)[: len(files) - _MAX_CACHE_ENTRIES]:
                files.pop(stale_key, None)

        _STORE_MEMORY_CACHE[cache_file] = (_disk_sig(cache_file), store)
        _DIRTY_STORES[cache_file] = store

        existing_timer = _FLUSH_TIMERS.pop(cache_file, None)
        if existing_timer is not None:
            existing_timer.cancel()
        timer = threading.Timer(
            _CACHE_FLUSH_DEBOUNCE_SEC, _flush_single_store, args=(cache_file,)
        )
        timer.daemon = True
        _FLUSH_TIMERS[cache_file] = timer
        timer.start()


# ---------------------------------------------------------------------------
# 格式化工具
# ---------------------------------------------------------------------------

def format_size(size: int) -> str:
    """字节数 → 可读大小（负数返回占位符）。"""
    if size is None or size < 0:
        return UNAVAILABLE
    value = float(size)
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            if unit == "B":
                return f"{int(value)} B"
            return f"{value:.1f} {unit}"
        value /= 1024
    return UNAVAILABLE


def format_duration(seconds: float) -> str:
    """秒数 → MM:SS / HH:MM:SS。"""
    if seconds is None or seconds < 0:
        return UNAVAILABLE
    total = int(seconds)
    hours, rem = divmod(total, 3600)
    minutes, secs = divmod(rem, 60)
    if hours > 0:
        return f"{hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_bitrate(bitrate: int) -> str:
    """bps → 可读码率。"""
    if bitrate is None or bitrate < 0:
        return UNAVAILABLE
    if bitrate < 1000:
        return f"{bitrate} bps"
    if bitrate < 1000000:
        return f"{bitrate / 1000:.1f} Kbps"
    return f"{bitrate / 1000000:.1f} Mbps"


def _format_fps(fps: float) -> str:
    """帧率 → "60 fps" / "29.97 fps"。"""
    if fps is None or fps <= 0:
        return ""
    if abs(fps - round(fps)) < 1e-6:
        return f"{int(round(fps))} fps"
    return f"{fps:.2f} fps"


def _p_label(width: int, height: int) -> str:
    """高度命中常见档位时返回 1080p 这类标签，否则返回 W×H。"""
    _P_LABELS = {2160: "2160p", 1440: "1440p", 1080: "1080p", 720: "720p",
                 576: "576p", 480: "480p", 360: "360p"}
    if height in _P_LABELS:
        return _P_LABELS[height]
    return f"{width}×{height}"


def _join(*parts: Optional[str]) -> str:
    """用 · 连接非空片段（跳过占位符与空串）。"""
    cleaned = []
    for part in parts:
        text = str(part).strip() if part is not None else ""
        if text and text != UNAVAILABLE:
            cleaned.append(text)
    return " · ".join(cleaned) or UNAVAILABLE


# ---------------------------------------------------------------------------
# 类型分类
# ---------------------------------------------------------------------------

def classify_suffix(suffix: str) -> Tuple[str, str]:
    """后缀 → (展示分类名, 标准大写扩展名)。

    示例：png → ("图片", "PNG")；mp4 → ("视频", "MP4")；
    docx → ("Office 文档", "DOCX")；未知 → ("文件", "后缀大写或空")。
    """
    ext = (suffix or "").lstrip(".").lower()
    upper = ext.upper()
    if not ext:
        return "文件", ""
    if ext in _SVG_EXTS or ext in _IMAGE_EXTS or ext in _RAW_EXTS:
        return "图片", upper
    if ext in _VIDEO_EXTS:
        return "视频", upper
    if ext in _AUDIO_EXTS:
        return "音频", upper
    if ext in _PDF_EXTS:
        return "PDF 文档", upper
    if ext in _TEXT_EXTS:
        return "文本/代码", upper
    if ext in _ARCHIVE_EXTS:
        return "压缩包", upper
    if ext in _FONT_EXTS:
        return "字体", upper
    if ext in _OFFICE_EXTS:
        return "Office 文档", upper
    return "文件", upper


def is_image_suffix(suffix: str) -> bool:
    ext = (suffix or "").lstrip(".").lower()
    return ext in _SVG_EXTS or ext in _IMAGE_EXTS or ext in _RAW_EXTS


def is_svg_suffix(suffix: str) -> bool:
    return (suffix or "").lstrip(".").lower() in _SVG_EXTS


def is_video_suffix(suffix: str) -> bool:
    return (suffix or "").lstrip(".").lower() in _VIDEO_EXTS


def is_audio_suffix(suffix: str) -> bool:
    return (suffix or "").lstrip(".").lower() in _AUDIO_EXTS


def is_text_suffix(suffix: str) -> bool:
    return (suffix or "").lstrip(".").lower() in _TEXT_EXTS


def is_archive_suffix(suffix: str) -> bool:
    return (suffix or "").lstrip(".").lower() in _ARCHIVE_EXTS


def is_font_suffix(suffix: str) -> bool:
    return (suffix or "").lstrip(".").lower() in _FONT_EXTS


def _ext_of(path: str) -> str:
    return os.path.splitext(path)[1].lstrip(".").lower()


# ---------------------------------------------------------------------------
# 基础信息（stat）
# ---------------------------------------------------------------------------

def stat_basic(path: str) -> Dict[str, Any]:
    """os.stat 基础信息；失败时字段全部为占位符。

    返回键：name/path/size/size_str/modified/created（时间 "%Y-%m-%d %H:%M"）。
    """
    name = os.path.basename(path.rstrip("\\/"))
    base: Dict[str, Any] = {
        "name": name or path,
        "path": path,
        "size": UNAVAILABLE,
        "size_str": UNAVAILABLE,
        "modified": UNAVAILABLE,
        "created": UNAVAILABLE,
    }
    try:
        st = os.stat(path)
    except OSError:
        return base
    base["size"] = st.st_size
    base["size_str"] = format_size(st.st_size)
    base["modified"] = datetime.fromtimestamp(st.st_mtime).strftime("%Y-%m-%d %H:%M")
    base["created"] = datetime.fromtimestamp(st.st_ctime).strftime("%Y-%m-%d %H:%M")
    return base


# ---------------------------------------------------------------------------
# 轻量读头：选中文件即展示的类型属性
# ---------------------------------------------------------------------------

def _svg_dimensions(path: str) -> Optional[str]:
    """从 SVG 头部解析 width/height 或 viewBox（仅读开头，超时安全）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(16 * 1024)
        head_text = head.decode("utf-8", errors="ignore")
        width = re.search(r"width=[\"']([0-9.]+)(px)?[\"']", head_text, re.I)
        height = re.search(r"height=[\"']([0-9.]+)(px)?[\"']", head_text, re.I)
        if width and height:
            return f"{int(float(width.group(1)))} × {int(float(height.group(1)))}"
        view_box = re.search(
            r"viewBox=[\"']\s*(-?[0-9.]+)\s+(-?[0-9.]+)\s+([0-9.]+)\s+([0-9.]+)\s*[\"']",
            head_text, re.I,
        )
        if view_box:
            vw = float(view_box.group(3))
            vh = float(view_box.group(4))
            return f"{int(vw)} × {int(vh)}"
    except OSError:
        return None
    return None


def _image_light_rows(path: str, suffix: str) -> List[Tuple[str, str]]:
    """图片基础行：尺寸 + 格式（SVG 走头部解析）。"""
    rows: List[Tuple[str, str]] = []
    if is_svg_suffix(suffix):
        dims = _svg_dimensions(path)
        rows.append(("尺寸", dims or UNAVAILABLE))
        rows.append(("格式", "SVG"))
        return rows
    image_module = _ensure_pil()
    if image_module is None:
        return []
    try:
        with image_module.open(path) as img:
            width, height = img.size
            rows.append(("尺寸", f"{width} × {height}"))
            rows.append(("格式", str(img.format or UNAVAILABLE)))
    except (OSError, ValueError, AttributeError):
        rows.append(("尺寸", UNAVAILABLE))
        rows.append(("格式", UNAVAILABLE))
    return rows


def _detect_archive_format(path: str) -> str:
    """归档格式嗅探（魔数优先，回退扩展名）。"""
    try:
        with open(path, "rb") as f:
            head = f.read(8)
        for signature, label in _ARCHIVE_SIGNATURES:
            if head.startswith(signature):
                return label
        if head.startswith(b"\x1f\x9d"):
            return "COMPRESS"
    except OSError:
        pass
    ext = _ext_of(path)
    return {
        "zip": "ZIP", "rar": "RAR", "7z": "7Z", "tar": "TAR",
        "gz": "GZIP", "tgz": "GZIP", "bz2": "BZIP2", "xz": "XZ",
        "iso": "ISO", "cab": "CAB", "arj": "ARJ", "lzh": "LZH",
    }.get(ext, UNAVAILABLE)


def _media_probe(path: str) -> Dict[str, Any]:
    """ffprobe 单次探测（含视频流/音频流/封装信息）。"""
    try:
        payload = run_ffprobe_json(path, show_format=True, show_streams=True) or {}
    except Exception as exc:  # noqa: BLE001
        debug(f"[file_info_service] ffprobe 探测失败: {exc}")
        return {}
    result: Dict[str, Any] = {}
    format_info = payload.get("format") or {}
    streams = payload.get("streams") or []
    video = next((s for s in streams if s.get("codec_type") == "video"), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    def _num(value: Any) -> Optional[float]:
        try:
            number = float(value)
            return number if number > 0 else None
        except (TypeError, ValueError):
            return None

    def _frac(value: Any) -> Optional[float]:
        if value in (None, "", "0/0", "N/A"):
            return None
        text = str(value).strip()
        if "/" in text:
            try:
                num_s, den_s = text.split("/", 1)
                num = float(num_s)
                den = float(den_s)
                if den != 0 and num > 0:
                    return num / den
                return None
            except ValueError:
                return None
        return _num(text)

    if video is not None:
        result["codec"] = str(video.get("codec_name") or "")
        result["profile"] = str(video.get("profile") or "")
        if video.get("width") and video.get("height"):
            result["width"] = int(video["width"])
            result["height"] = int(video["height"])
        fps = _frac(video.get("avg_frame_rate")) or _frac(video.get("r_frame_rate"))
        if fps:
            result["fps"] = fps
        video_bitrate = _num(video.get("bit_rate"))
        if video_bitrate:
            result["video_bitrate"] = video_bitrate
    if audio is not None:
        result["audio_codec"] = str(audio.get("codec_name") or "")
        channels = audio.get("channels")
        if channels:
            try:
                result["audio_channels"] = int(channels)
            except (TypeError, ValueError):
                pass
        sample_rate = _num(audio.get("sample_rate"))
        if sample_rate:
            result["audio_sample_rate"] = int(sample_rate)
        audio_bitrate = _num(audio.get("bit_rate"))
        if audio_bitrate:
            result["audio_bitrate"] = audio_bitrate
    duration = _num(format_info.get("duration"))
    if duration:
        result["duration_seconds"] = duration
    bitrate = _num(format_info.get("bit_rate"))
    if bitrate:
        result["format_bitrate"] = bitrate
    format_name = format_info.get("format_name")
    if format_name:
        result["format_name"] = str(format_name).split(",")[0]
    if not result:
        return {}
    return result


def _video_light_rows(probe: Dict[str, Any]) -> List[Tuple[str, str]]:
    """视频基础行：时长 + 画面信息（分辨率·帧率·码率合并一栏）。"""
    rows: List[Tuple[str, str]] = []
    duration = probe.get("duration_seconds")
    if duration:
        rows.append(("时长", format_duration(float(duration))))
    picture = UNAVAILABLE
    width, height, fps = probe.get("width"), probe.get("height"), probe.get("fps")
    if width and height:
        parts: List[str] = [_p_label(int(width), int(height))]
        fps_text = _format_fps(float(fps)) if fps else ""
        if fps_text:
            parts.append(fps_text)
        bitrate = probe.get("video_bitrate") or probe.get("format_bitrate")
        if bitrate:
            parts.append(format_bitrate(int(bitrate)))
        picture = " · ".join(parts)
    rows.append(("画面信息", picture))
    return rows


def _audio_light_rows(path: str) -> List[Tuple[str, str]]:
    """音频基础行：时长/比特率/声道数/采样率/编码格式（mutagen 头读）。"""
    rows: List[Tuple[str, str]] = []
    loader = _ensure_mutagen()
    if loader is None:
        return rows
    try:
        audio = loader(path)
    except (OSError, ValueError):
        return rows
    if audio is None or not hasattr(audio, "info"):
        return rows
    audio_info = audio.info
    length = getattr(audio_info, "length", None)
    if length is not None and length > 0:
        rows.append(("时长", format_duration(float(length))))
    bitrate = getattr(audio_info, "bitrate", None)
    if bitrate is not None and bitrate > 0:
        rows.append(("比特率", format_bitrate(int(bitrate))))
    channels = getattr(audio_info, "channels", None)
    if channels is not None and channels > 0:
        rows.append(("声道数", str(int(channels))))
    sample_rate = getattr(audio_info, "sample_rate", None)
    if sample_rate is not None and sample_rate > 0:
        rows.append(("采样率", f"{int(sample_rate)} Hz"))
    mime = getattr(audio, "mime", None)
    if mime:
        rows.append(("编码格式", str(mime[0].split("/")[-1].upper())))
    return rows


# ---------------------------------------------------------------------------
# 文本编码 native 探测（三处采样点收敛 + 单文件探测缓存）
# ---------------------------------------------------------------------------

# 单文件 native 编码探测缓存：{(path, window): (mtime_ns, result)}，result 可
# 为 None（native 置信度 <0.5 返回空 JSON `{}` / DLL 缺失 / 失败同样被缓存，
# 避免高频重试）。缓存键含采样窗口大小——三处调用点窗口语义（1KB/4KB/全文件）
# 必须保持，不能跨窗口复用探测结果（chardetng 对短前缀的判定与全文件可能
# 不同，见 detect.rs `sjis_prefix_window_still_detects` 与 gbk_01 注释）。
_ENC_NATIVE_CACHE: Dict[Tuple[str, int], Tuple[int, Optional[Dict[str, Any]]]] = {}
_ENC_NATIVE_CACHE_LOCK = threading.Lock()
_ENC_NATIVE_CACHE_MAX = 128

#: 全文件窗口的缓存键（window=None 语义，与 1KB/4KB 整数键区分）。
_ENC_WINDOW_FULL: int = -1

#: 文本采样窗口（三处调用点窗口语义 1KB/4KB/全文件——Must-NOT 不变）。
_TEXT_LIGHT_WINDOW: int = 1024
_TEXT_DETAIL_WINDOW: int = 4096

#: UTF-8 尾部补全预算（字节）：固定字节窗口落在多字节字符中间时，额外补读
#: 至完整字符边界（见 :func:`_utf8_complete_window`）。
_UTF8_TAIL_BUDGET: int = 8


def _utf8_complete_window(raw: bytes, window: int, budget: int = _UTF8_TAIL_BUDGET) -> bytes:
    """取采样窗口并补全末尾 UTF-8 字符（若窗口落在多字节序列中间）。

    chardetng（``allow_utf8=true``）要求样本整体合法 UTF-8 才接受 utf-8
    候选：固定字节窗口（1KB/4KB）落在多字节字符中间时（末字节是续字节，
    或恰好被截断的序列紧跟下一个字符的首字节）使 utf-8 候选失效、探测跌落
    windows-1252 等误判（utf-8 中文文件 1KB 前缀实测复现）。本函数在预算内
    补读续字节，使窗口末尾落在**完整 UTF-8 字符边界**（ASCII 或完整序列）。

    对非 utf-8 内容（GBK/shift-jis/big5）启发式只在窗口边缘生效：高位字节
    未必命中 UTF-8 序列形态，命中时补读几字节也无害（本就不含合法 utf-8
    候选）；预算耗尽或超源时原样返回（不截断已有数据）。

    Args:
        raw: 完整字节源（文件内容或已读前缀 + 预算尾）。
        window: 采样窗口大小（字节）。
        budget: 补全预算上限（默认 8，覆盖最长 4 字节序列 + 余量）。

    Returns:
        bytes: 长度 window..window+budget 的样本，末尾落在 UTF-8 字符边界
            （非 utf-8 内容尽力而为）。
    """
    end = min(window, len(raw))
    budget_left = budget
    while budget_left > 0 and end < len(raw):
        b = raw[end - 1]
        if b < 0x80:
            break  # ASCII 结尾：本身即合法字符边界
        # 找到末字节所在 UTF-8 序列的首字节（末字节可能是续字节或首字节）
        seq_start = end - 1
        while seq_start > 0 and 0x80 <= raw[seq_start] < 0xC0:
            seq_start -= 1
        lead = raw[seq_start]
        if lead < 0xC0:
            break  # 孤立续字节（无有效首字节，非 utf-8 内容）：保持原样
        if lead >= 0xF0:
            seq_len = 4
        elif lead >= 0xE0:
            seq_len = 3
        else:
            seq_len = 2
        if seq_start + seq_len <= end:
            break  # 末字节所在完整序列已落在窗口内：合法边界
        # 序列跨出窗口：补读缺失的续字节（预算与源长度内）
        need = seq_start + seq_len - end
        if need > budget_left or end + need > len(raw):
            break  # 超预算/超源：放弃（非 utf-8 内容）
        end += need
        budget_left -= need
        # 循环：新末尾可能又是下一个不完整序列（连续多字节字符跨越窗口）
    return raw[:end]


def _detect_encoding_native(
    sample: bytes,
    path: str = "",
    window: Optional[int] = None,
) -> Optional[Dict[str, Any]]:
    """单次 native 探测文本编码（path+mtime+窗口缓存；线程安全）。

    与 :func:`_get_font_native` 同构：native 可用且置信度 ≥0.5 时返回
    ``{"encoding","confidence"}``；DLL 缺失 / native 返回 None（空样本等）/
    置信度 <0.5（空 JSON ``{}``）→ 返回 ``None``，调用方据此回退 chardet
    现状（``_text_light_rows`` / ``_text_detail_rows``）或直接走
    ``utf-8 → latin-1`` 链（``text_previewer_layout._decode_bytes``）。

    Args:
        sample: 采样字节（调用点窗口：light 1KB / detail 4KB / 预览器全文件）。
        path: 文件绝对路径（缓存键；空串则不缓存）。
        window: 采样窗口大小（缓存键的一部分）；None 表示全文件。

    Returns:
        Optional[Dict[str, Any]]: ``{"encoding","confidence"}``；不可用/低置信
            为 ``None``。
    """
    mtime_ns: Optional[int] = None
    if path:
        try:
            mtime_ns = os.stat(path).st_mtime_ns
        except OSError:
            mtime_ns = None
    win_key = window if window is not None else _ENC_WINDOW_FULL
    if path and mtime_ns is not None:
        with _ENC_NATIVE_CACHE_LOCK:
            cached = _ENC_NATIVE_CACHE.get((path, win_key))
            if cached is not None and cached[0] == mtime_ns:
                return cached[1]
    result: Optional[Dict[str, Any]] = None
    try:
        from sopeek.core.native.bridges.spk_core_bridge import (
            get_spk_core_bridge,
        )

        bridge = get_spk_core_bridge()
        if bridge is not None:
            parsed = bridge.detect_encoding(sample)
            if parsed and parsed.get("encoding"):
                result = parsed
    except Exception:  # noqa: BLE001  # broad catch intentional at native FFI boundary
        result = None
    if path and mtime_ns is not None:
        with _ENC_NATIVE_CACHE_LOCK:
            if len(_ENC_NATIVE_CACHE) >= _ENC_NATIVE_CACHE_MAX:
                _ENC_NATIVE_CACHE.clear()
            _ENC_NATIVE_CACHE[(path, win_key)] = (mtime_ns, result)
    return result


def _normalize_utf8_bom(raw: bytes, encoding: str) -> str:
    """UTF-8 BOM 归一：chardetng 归一化 BOM 判 ``utf-8``，而 Python
    ``bytes.decode("utf-8")`` 保留 ``\\ufeff`` 头；chardet 对 BOM 文件判
    ``UTF-8-SIG`` 会剥离——统一改用 ``utf-8-sig`` 与 chardet 路径逐字节一致。

    Args:
        raw: 原始字节。
        encoding: 探测结果编码名。

    Returns:
        str: 归一后的编码名。
    """
    if (
        raw.startswith(b"\xef\xbb\xbf")
        and encoding.lower().replace("_", "-") in ("utf-8", "utf8")
    ):
        return "utf-8-sig"
    return encoding


def _decode_encoding_chain(
    raw: bytes, encoding: Optional[str], errors: str = "replace"
) -> Tuple[str, str]:
    """按回退链解码：探测结果 → 同族更宽编码 → ``utf-8`` → ``latin-1``。

    先对每个候选做严格解码探测选出首个可行编码（UTF-8 BOM 文件经
    :func:`_normalize_utf8_bom` 归一为 ``utf-8-sig``，与 chardet 的
    ``UTF-8-SIG`` 路径一致），再以 ``errors`` 解码返回。chardet 探测出的
    ``UTF-8-SIG`` / ``GB18030`` 等 Python 原生编码名同样直接可用
    （``bytes.decode`` 大小写不敏感）。

    CJK 同族放宽（跨版本 chardet 稳定性）：GB2312/GBK/GB18030 与
    Big5/Big5-HKSCS 等编码互为子集/超集，探测器（chardet 各版本、系统
    chardetng）对同一份 GBK 文本可能返回 ``GB2312`` 或 ``gbk``。若直接
    用探测名严格解码失败就跳 ``latin-1``，同族文件会因探测名差异解码为
    乱码（历史症状：``test_encoding_native_parity`` 的 GBK 语料对拍失败）。
    因此探测名严格失败时先尝试同族超集编码，全部失败才落到
    ``utf-8 → latin-1``。

    Args:
        raw: 原始字节。
        encoding: 探测结果编码名（native 或 chardet）；None/空串表示直接从
            ``utf-8`` 起链。
        errors: 解码容错模式（detail 当前严格探测链传 ``"strict"``；预览器
            ``_decode_bytes`` 传 ``"replace"``——对拍测试即以此逐字节一致）。

    Returns:
        (解码文本, 实际使用的编码名)。
    """
    candidates: List[str] = []

    def _push(candidate: str) -> None:
        """按序去重追加候选编码名（大小写不敏感）。"""
        if candidate and candidate not in candidates:
            candidates.append(candidate)

    if encoding:
        normalized = _normalize_utf8_bom(raw, encoding)
        _push(normalized)
        # 同族超集放宽：别名归一后按族展开（覆盖 chardet 返回 GB2312 但
        # 实际内容为 GBK/GB18030 的常见跨版本差异）。
        alias = normalized.lower().replace("_", "-")
        if alias in ("gb2312", "gbk", "gb18030", "gb-2312", "gb-18030", "cp936"):
            for extra in ("gb18030", "gbk", "gb2312"):
                _push(extra)
        elif alias in ("big5", "big5-hkscs", "big-5", "cp950"):
            for extra in ("big5hkscs", "big5"):
                _push(extra)
    _push("utf-8")
    _push("latin-1")
    chosen = "utf-8"
    for cand in candidates:
        try:
            raw.decode(cand)  # 严格探测：选出首个可行编码
            chosen = cand
            break
        except (UnicodeDecodeError, LookupError):
            continue
    return raw.decode(chosen, errors=errors), chosen


def _text_light_rows(path: str) -> List[Tuple[str, str]]:
    """文本基础行：编码格式（native 优先，1KB 采样窗口；回退 chardet）。

    native 探测输入为 1KB 窗口经 :func:`_utf8_complete_window` 补全到
    UTF-8 字符边界（固定字节窗口可能落在多字节字符中间导致 chardetng 的
    utf-8 候选失效）；chardet 回退保持现状（原样 1KB 前缀）。
    """
    encoding = UNAVAILABLE
    try:
        with open(path, "rb") as f:
            sample_ext = f.read(_TEXT_LIGHT_WINDOW + _UTF8_TAIL_BUDGET)
    except OSError:
        return [("编码格式", encoding)]
    sample = _utf8_complete_window(sample_ext, _TEXT_LIGHT_WINDOW)
    native = _detect_encoding_native(sample, path, window=_TEXT_LIGHT_WINDOW)
    if native and native.get("encoding"):
        encoding = native["encoding"]
    else:
        detector = _ensure_chardet()
        if detector is not None:
            try:
                detected = detector.detect(sample_ext[:_TEXT_LIGHT_WINDOW])
                encoding = detected.get("encoding") or UNAVAILABLE
            except Exception as exc:
                debug(f"编码探测失败（显示为不可用）：{exc}")
    return [("编码格式", encoding)]


# ---------------------------------------------------------------------------
# 字体 native 解析（light/detail 合并为单次 native 调用 + path+mtime 缓存）
# ---------------------------------------------------------------------------

# 单文件 native 字体解析缓存：{path: (mtime_ns, result)}，result 可为 None。
# light 行（UI 线程同步）与 detail 行（worker 线程）共用同一缓存，使同一
# 字体在一次展示周期内只触发一次 native 解析（DLL 缺失/失败同样被缓存，
# 避免高频重试）。
_FONT_NATIVE_CACHE: Dict[str, Tuple[int, Optional[Dict[str, Any]]]] = {}
_FONT_NATIVE_CACHE_LOCK = threading.Lock()
_FONT_NATIVE_CACHE_MAX = 128


def _get_font_native(path: str) -> Optional[Dict[str, Any]]:
    """单次 native 解析字体（path+mtime 缓存；线程安全）。

    native 可用时返回字段字典
    ``{"name1".."name6","format","glyph_count","ascent","descent","line_gap"}``
    （name 缺失键为 ``None``）；DLL 缺失 / native 返回 None（WOFF/WOFF2
    不受 ttf-parser 支持，按裁决回退 fontTools；损坏/缺失文件同理）→ 返回
    ``None``，调用方回退 fontTools。文件不存在同样返回 ``None``（不调 native）。

    Args:
        path: 字体文件绝对路径。

    Returns:
        Optional[Dict[str, Any]]: native 解析结果；不可用/失败为 ``None``。
    """
    try:
        stat = os.stat(path)
    except OSError:
        return None
    mtime_ns = stat.st_mtime_ns
    with _FONT_NATIVE_CACHE_LOCK:
        cached = _FONT_NATIVE_CACHE.get(path)
        if cached is not None and cached[0] == mtime_ns:
            return cached[1]
    parsed: Optional[Dict[str, Any]] = None
    try:
        from sopeek.core.native.bridges.spk_core_bridge import (
            get_spk_core_bridge,
        )

        bridge = get_spk_core_bridge()
        if bridge is not None:
            parsed = bridge.parse_font(path)
    except Exception:  # noqa: BLE001  # broad catch intentional at native FFI boundary
        parsed = None
    with _FONT_NATIVE_CACHE_LOCK:
        if len(_FONT_NATIVE_CACHE) >= _FONT_NATIVE_CACHE_MAX:
            _FONT_NATIVE_CACHE.clear()
        _FONT_NATIVE_CACHE[path] = (mtime_ns, parsed)
    return parsed


def _font_name_rows(path: str) -> List[Tuple[str, str]]:
    """字体基础行：name 表（字体名称/样式/全名/版本/PostScript 名…）。

    优先走 single native 解析（``_get_font_native``），name1..6 字段缺失
    即跳过；native 不可用 / WOFF/WOFF2 / 损坏 → 回退 fontTools 现状
    （QFontDatabase 预览路径不在本函数，保持不动）。
    """
    native = _get_font_native(path)
    if native is not None:
        rows: List[Tuple[str, str]] = []
        for name_id, label in _FONT_NAME_ROWS:
            value = native.get(f"name{name_id}")
            if value:
                rows.append((label, value))
        return rows
    rows: List[Tuple[str, str]] = []
    try:
        from fontTools.ttLib import TTFont

        with TTFont(path, lazy=True) as font:
            name_table = font["name"]
            seen_values: set = set()
            for name_id, label in _FONT_NAME_ROWS:
                for record in name_table.names:
                    if record.nameID != name_id:
                        continue
                    try:
                        value = record.string.decode("utf-8")
                    except UnicodeDecodeError:
                        try:
                            value = record.string.decode("latin-1")
                        except (UnicodeDecodeError, AttributeError):
                            break
                    value = value.strip()
                    if not value:
                        continue
                    if value in seen_values:
                        break
                    seen_values.add(value)
                    rows.append((label, value))
                    break
    except (ImportError, OSError, KeyError, AttributeError):
        pass
    except Exception:
        # fontTools TTLibError（损坏/非字体文件）等解析错误 → 占位符不崩。
        pass
    return rows


def collect_light_rows(
    file_info: Dict[str, Any],
    *,
    allow_blocking_probe: Optional[bool] = None,
) -> List[Tuple[str, str]]:
    """按文件类型采集「选中即展示」的属性行。

    行序：类别 / 大小 / 修改时间 / 创建时间 + 类型附加行。
    视频类在 Qt 主线程调用时绝不同步启动 ffprobe（避免 80~300ms 阻塞）：
    优先返回内存缓存结果，未命中则触发后台线程异步预热并先返回占位行。
    """
    path = str(file_info.get("path", ""))
    suffix = str(file_info.get("suffix", "")).lower()
    if file_info.get("is_dir"):
        return [("类别", "文件夹")]
    stat = stat_basic(path)
    category, upper_ext = classify_suffix(suffix)
    category_value = f"{upper_ext} {category}".strip() if upper_ext else category
    rows: List[Tuple[str, str]] = [("类别", category_value)]
    rows.append(("大小", stat["size_str"]))
    rows.append(("修改时间", stat["modified"]))
    rows.append(("创建时间", stat["created"]))
    if not os.path.isfile(path):
        return rows
    if is_image_suffix(suffix):
        rows.extend(_image_light_rows(path, suffix))
    elif is_audio_suffix(suffix):
        rows.extend(_audio_light_rows(path))
    elif is_video_suffix(suffix):
        cached_probe = _get_cached_media_probe(path)
        if cached_probe is not None:
            rows.extend(_video_light_rows(cached_probe))
        else:
            can_block = (
                allow_blocking_probe
                if allow_blocking_probe is not None
                else (not _is_qt_main_thread())
            )
            if can_block:
                probe = _media_probe(path)
                _store_media_probe_cache(path, probe)
                rows.extend(_video_light_rows(probe))
            else:
                probe_media_async(path)
                rows.extend(_video_light_rows({}))
    elif is_text_suffix(suffix):
        rows.extend(_text_light_rows(path))
    elif is_archive_suffix(suffix):
        rows.append(("压缩格式", _detect_archive_format(path)))
    elif is_font_suffix(suffix):
        rows.extend(_font_name_rows(path))
    # 已并入「类别」的图片“格式”行不再重复展示
    return [(label, value) for label, value in rows if label != "格式"]


def collect_light_rows_async(
    file_info: Dict[str, Any],
    callback: Callable[[List[Tuple[str, str]]], None],
) -> None:
    """在后台线程采集完整 light rows（含 ffprobe），完成后回调。"""
    def _run() -> None:
        rows = collect_light_rows(file_info, allow_blocking_probe=True)
        callback(rows)

    threading.Thread(target=_run, name="file-info-light-rows", daemon=True).start()


# ---------------------------------------------------------------------------
# 详细信息（展开「详细信息」时计算；EXIF 不入缓存）
# ---------------------------------------------------------------------------

def _clean_exif_value(value: Any) -> Optional[str]:
    """EXIF 值转展示文本；二进制/超大值返回 None（跳过）。"""
    text = str(value).strip()
    if not text or text == "None":
        return None
    if text.startswith("["):  # 列表型（GPS 坐标组等）信息密度低，跳过
        return None
    if len(text) > 2000:
        return None
    text = re.sub(r"\s+", " ", text)
    return text


def _clean_exif_datetime(text: str) -> str:
    """EXIF 时间 "2026:09:05 10:11:12" → "2026-09-05 10:11:12"。"""
    match = re.match(r"^(\d{4}):(\d{2}):(\d{2})", text)
    if match:
        return text.replace(match.group(0), f"{match.group(1)}-{match.group(2)}-{match.group(3)}", 1)
    return text


def _split_exif_native_row(row: str) -> Tuple[str, str]:
    """把 native 的 ``"label: value"`` 单串切回 ``(label, value)`` 二元组。

    native（``spk_core.parse_exif``）按 exifread 语义输出已连接的整行
    （exifread 键无冒号 → 标签即完整键；值可含冒号，如时间戳
    ``2026:09:05 10:11:12``），此处只在首个 ``": "`` 处切分，保证值内的
    冒号不被误切。
    """
    label, sep, value = row.partition(": ")
    return (label, value) if sep else (row, "")


def _collect_exif_native(
    path: str,
) -> Optional[Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]]:
    """单次 native 解析 EXIF（``spk_core.parse_exif``）；不可用/失败返回 None。

    与 :func:`_get_font_native` 同构：DLL 缺失 / native 返回 None（损坏/空/
    无 EXIF 文件均属失败，Rust 侧 Err → FFI null）→ 返回 ``None``，调用方
    回退 :func:`_collect_exif_exifread`。native 行以 ``"label: value"`` 单串
    输出，经 :func:`_split_exif_native_row` 切回二元组对齐既有返回结构。

    Args:
        path: 图片文件绝对路径。

    Returns:
        Optional[Tuple[...]]: ``(common, rest)`` 行组；native 不可用或返回
            None（含异常）为 ``None``。
    """
    try:
        from sopeek.core.native.bridges.spk_core_bridge import (
            get_spk_core_bridge,
        )

        bridge = get_spk_core_bridge()
        if bridge is not None:
            native = bridge.parse_exif(path)
            if native is not None:
                return (
                    [_split_exif_native_row(r) for r in native.get("common", [])],
                    [_split_exif_native_row(r) for r in native.get("rest", [])],
                )
    except Exception:  # noqa: BLE001  # broad catch intentional at native FFI boundary
        pass
    return None


def _collect_exif_exifread(
    path: str,
) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]:
    """exifread 回退路径（原 ``_collect_exif`` 实现，依赖保留）。

    ``exifread`` 缺失 / 文件不可读返回空行组；``details=False`` 跳过
    缩略图/厂商私有等超大或二进制标签。
    """
    parser = _ensure_exifread()
    if parser is None:
        return [], []
    import contextlib
    import io

    try:
        with open(path, "rb") as f:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
                tags = parser.process_file(f, details=False)
    except OSError:
        return [], []
    common: List[Tuple[str, str]] = []
    rest: List[Tuple[str, str]] = []
    seen: set = set()
    for tag_key, tag_value in tags.items():
        short = tag_key.split(":")[-1].strip()
        if not short:
            continue
        short_lower = short.lower()
        if short_lower in _EXIF_DROP_NAMES or short_lower.startswith("maker"):
            continue
        if short in seen:
            continue
        value = _clean_exif_value(tag_value)
        if value is None:
            continue
        seen.add(short)
        if short in _EXIF_COMMON_LABELS:
            common.append((_EXIF_COMMON_LABELS[short], _clean_exif_datetime(value)))
        else:
            rest.append((short, value))
    return common, rest


def _collect_exif(path: str) -> Tuple[List[Tuple[str, str]], List[Tuple[str, str]]]:
    """提取 EXIF，返回 (常用子集行, 其余全量行)。

    native 优先（``spk_core.parse_exif``，Rust kamadak-exif）；native 不可用
    / 返回 None（DLL 缺失、损坏/空/无 EXIF 文件）时回退
    :func:`_collect_exif_exifread`。常用子集按 ``_EXIF_COMMON_LABELS`` 过滤；
    其余按文件内出现顺序平铺（跳过缩略图/厂商私有等超大或二进制标签）。
    RAW 文件同样适用。缓存语义不变（EXIF 不入缓存，path+mtime 指纹失效
    不受影响）。
    """
    native = _collect_exif_native(path)
    if native is not None:
        return native
    return _collect_exif_exifread(path)


def _collect_audio_tags(path: str) -> List[Tuple[str, str]]:
    """音频文本标签（标题/艺术家/专辑…）；无标签或格式不支持时为空。"""
    loader = _ensure_mutagen()
    if loader is None:
        return []
    try:
        audio = loader(path)
    except (OSError, ValueError):
        return []
    if audio is None:
        return []
    tags = getattr(audio, "tags", None)
    if tags is None:
        return []

    key_sets = (
        ("title", "标题"),
        ("artist", "艺术家"),
        ("album", "专辑"),
        ("date", "年份"),
        ("genre", "流派"),
        ("tracknumber", "音轨号"),
    )
    id3_names = {
        "TIT2": "标题", "TPE1": "艺术家", "TALB": "专辑",
        "TDRC": "年份", "TCON": "流派", "TRCK": "音轨号",
    }
    mp4_names = {
        "\xa9nam": "标题", "\xa9ART": "艺术家", "\xa9alb": "专辑",
        "\xa9day": "年份", "\xa9gen": "流派", "trkn": "音轨号",
    }

    def _get_text(*candidates: str) -> Optional[str]:
        for key in candidates:
            item = tags.get(key)
            if item is None:
                continue
            values: List[str] = []
            for sub in (item if isinstance(item, (list, tuple)) else [item]):
                text = None
                text_attr = getattr(sub, "text", None)
                if isinstance(text_attr, (list, tuple)):
                    texts = [str(t) for t in text_attr]
                    text = "、".join(t for t in texts if t)
                elif text_attr is not None:
                    text = str(text_attr)
                else:
                    text = str(sub)
                if text:
                    values.append(text)
            if values:
                return "、".join(values)
        return None

    module_name = type(audio).__module__.lower()
    mapping: Dict[str, str] = dict(key_sets)
    if "id3" in module_name or "mp3" in module_name:
        mapping = {**id3_names, **mapping}
    if "mp4" in module_name or "m4a" in module_name:
        mapping = {**mp4_names, **mapping}
    rows: List[Tuple[str, str]] = []
    for key, label in mapping.items():
        value = _get_text(key)
        if value:
            rows.append((label, value))
    return rows


def _text_detail_rows(path: str) -> List[Tuple[str, str]]:
    """文本详情：字数/行数/单词数（超限文件跳过）+ MIME 探测。

    编码探测统一走 native（4KB 采样窗口，:func:`_detect_encoding_native`）：
    native 置信度 ≥0.5 → 用之；native ``{}``/None/异常 → 回退 chardet 现状。
    回退链 ``探测结果 → utf-8 → latin-1`` 不变（经
    :func:`_decode_encoding_chain`，严格探测选出首个可行编码）。
    """
    rows: List[Tuple[str, str]] = []
    encoding = "utf-8"
    try:
        size = os.path.getsize(path)
    except OSError:
        size = 0
    if size <= _TEXT_EXT_COUNTS_THRESHOLD:
        try:
            with open(path, "rb") as f:
                raw = f.read()
            sample = _utf8_complete_window(raw, _TEXT_DETAIL_WINDOW)
            native = _detect_encoding_native(sample, path, window=_TEXT_DETAIL_WINDOW)
            if native and native.get("encoding"):
                encoding = native["encoding"]
            else:
                detector = _ensure_chardet()
                if detector is not None:
                    detected = detector.detect(raw[:_TEXT_DETAIL_WINDOW]) or {}
                    if detected.get("encoding"):
                        encoding = detected["encoding"]
            content, _ = _decode_encoding_chain(raw, encoding, errors="strict")
            rows.append(("字符数", str(len(content))))
            rows.append(("字符数(不含空格)", str(len(content.replace(" ", "")))))
            rows.append(("行数", str(content.count("\n") + 1)))
            rows.append(("单词数", str(len(content.split()))))
        except OSError:
            pass
    if magic is not None:
        try:
            rows.append(("MIME 类型", magic.Magic(mime=True).from_file(path)))
        except Exception:  # noqa: BLE001
            pass
    return rows


def _archive_detail_rows(path: str) -> List[Tuple[str, str]]:
    """压缩包详情：内部文件数 / 解压总大小 / 压缩率（7z 目录扫描）。"""
    rows: List[Tuple[str, str]] = []
    try:
        from sopeek.core.native.bridges.py7z_core import list_archive

        entries = list_archive(path, encoding="utf-8")
        file_entries = [entry for entry in entries if not entry.get("is_dir")]
        if not entries:
            return rows
        total_size = sum(int(entry.get("size") or 0) for entry in file_entries)
        archive_size = os.path.getsize(path)
        rows.append(("内部文件数", str(len(file_entries))))
        if total_size > 0:
            rows.append(("解压总大小", format_size(total_size)))
            ratio = (1 - archive_size / total_size) * 100
            rows.append(("压缩率", f"{ratio:.2f}%"))
        else:
            rows.append(("解压总大小", UNAVAILABLE))
    except Exception as exc:  # noqa: BLE001
        debug(f"[file_info_service] 压缩包详情失败: {exc}")
    return rows


def _video_detail_rows(probe: Dict[str, Any]) -> List[Tuple[str, str]]:
    """视频详情：视频编解码器 / 音频流信息。"""
    rows: List[Tuple[str, str]] = []
    codec = probe.get("codec")
    if codec:
        profile = probe.get("profile")
        value = codec.upper()
        if profile:
            value = f"{value} ({profile})"
        rows.append(("视频编解码器", value))
    audio_codec = probe.get("audio_codec")
    if audio_codec:
        parts = [audio_codec.upper()]
        channels = probe.get("audio_channels")
        if channels:
            parts.append(f"{channels} 声道")
        sample_rate = probe.get("audio_sample_rate")
        if sample_rate:
            parts.append(f"{sample_rate} Hz")
        audio_bitrate = probe.get("audio_bitrate")
        if audio_bitrate:
            parts.append(format_bitrate(int(audio_bitrate)))
        rows.append(("音频流", _join(*parts)))
    return rows


def _font_detail_rows(path: str) -> List[Tuple[str, str]]:
    """字体详情：格式 / 字形数 / 上升·下降·行距。

    优先走 single native 解析（``_get_font_native``，与 ``_font_name_rows``
    共享 path+mtime 缓存 → 单次 native 调用）；native 不可用 /
    WOFF/WOFF2 / 损坏 → 回退 fontTools 现状。light/detail 线程模型不变
    （light 仍同步、detail 仍由调用方在 worker 线程执行）。
    """
    native = _get_font_native(path)
    if native is not None:
        rows: List[Tuple[str, str]] = []
        fmt = native.get("format")
        if fmt:
            rows.append(("字体格式", str(fmt)))
        glyph_count = native.get("glyph_count")
        if glyph_count is not None:
            rows.append(("字形数", str(int(glyph_count))))
        for key, label in (
            ("ascent", "上升"),
            ("descent", "下降"),
            ("line_gap", "行间距"),
        ):
            value = native.get(key)
            if value is not None:
                rows.append((label, str(int(value))))
        return rows
    rows: List[Tuple[str, str]] = []
    try:
        from fontTools.ttLib import TTFont

        with TTFont(path, lazy=True) as font:
            font_format = "TrueType"
            if "CFF " in font:
                font_format = "OpenType/CFF"
            rows.append(("字体格式", font_format))
            rows.append(("字形数", str(len(font.getGlyphOrder()))))
            if "hhea" in font:
                hhea = font["hhea"]
                rows.append(("上升", str(hhea.ascent)))
                rows.append(("下降", str(hhea.descent)))
                rows.append(("行间距", str(hhea.lineGap)))
    except (ImportError, OSError, KeyError, AttributeError):
        pass
    except Exception:
        # fontTools TTLibError（损坏/非字体文件）等解析错误 → 占位符不崩。
        pass
    return rows


def _image_detail_rows(path: str) -> List[Tuple[str, str]]:
    """图片详情：色彩模式 / 位深（SVG 无位图属性则跳过）。"""
    image_module = _ensure_pil()
    if image_module is None:
        return []
    rows: List[Tuple[str, str]] = []
    bits_map = {"1": 1, "L": 8, "P": 8, "RGB": 24, "RGBA": 32, "CMYK": 32, "I": 32}
    try:
        with image_module.open(path) as img:
            mode = str(img.mode or "")
            if mode:
                rows.append(("色彩模式", mode))
            depth = img.info.get("bits", 0) if isinstance(img.info, dict) else 0
            if not depth:
                depth = bits_map.get(mode, 0)
            if depth:
                rows.append(("位深", f"{int(depth)} bit"))
    except (OSError, ValueError, AttributeError):
        pass
    return rows


def _pdf_detail_rows() -> List[Tuple[str, str]]:
    """PDF：页数已由 PDF 预览器展示，此处不再提供额外字段。"""
    return []


def collect_detail_data(path: str) -> Dict[str, Any]:
    """按类型采集全部详细信息（调用方在后台线程执行）。

    返回：{"rows": [[label,value]...], "exif_common": [...], "exif_more": [...]}
    """
    result: Dict[str, Any] = {"rows": [], "exif_common": [], "exif_more": []}
    if not os.path.isfile(path):
        return result
    suffix = _ext_of(path)
    if is_image_suffix(suffix):
        if not is_svg_suffix(suffix):
            result["rows"] = _image_detail_rows(path)
        common, rest = _collect_exif(path)
        result["exif_common"] = common
        result["exif_more"] = rest
    elif is_audio_suffix(suffix):
        result["rows"] = _collect_audio_tags(path)
    elif is_video_suffix(suffix):
        result["rows"] = _video_detail_rows(_media_probe(path))
    elif is_text_suffix(suffix):
        result["rows"] = _text_detail_rows(path)
    elif is_archive_suffix(suffix):
        result["rows"] = _archive_detail_rows(path)
    elif is_font_suffix(suffix):
        result["rows"] = _font_detail_rows(path)
    elif suffix in _PDF_EXTS:
        result["rows"] = _pdf_detail_rows()
    return result


# ---------------------------------------------------------------------------
# 哈希值
# ---------------------------------------------------------------------------

def compute_hashes(
    path: str,
    progress: Optional[Callable[[int], None]] = None,
    should_stop: Optional[Callable[[], bool]] = None,
) -> Dict[str, str]:
    """单次读盘并行计算 MD5/SHA1/SHA256；失败项为占位符。

    Args:
        path: 目标文件路径。
        progress: 可选回调（已读字节比例 0-100 的整数），在工作线程执行。
        should_stop: 可选取消回调（每块读取前探测）；取消后返回部分值，
            调用方应丢弃结果（结果未写缓存）。
    """
    md5 = hashlib.md5()  # noqa: S324 - 兼容需求字段展示
    sha1 = hashlib.sha1()  # noqa: S324
    sha256 = hashlib.sha256()
    total = 0
    try:
        total = os.path.getsize(path)
        with open(path, "rb") as f:
            read_bytes = 0
            while True:
                if should_stop is not None and should_stop():
                    break
                chunk = f.read(1024 * 256)
                if not chunk:
                    break
                md5.update(chunk)
                sha1.update(chunk)
                sha256.update(chunk)
                read_bytes += len(chunk)
                if progress is not None and total > 0 and read_bytes % (1024 * 1024) == 0:
                    progress(int(read_bytes * 100 / total))
    except OSError:
        return {"MD5": UNAVAILABLE, "SHA1": UNAVAILABLE, "SHA256": UNAVAILABLE}
    if progress is not None:
        progress(100)
    return {"MD5": md5.hexdigest(), "SHA1": sha1.hexdigest(), "SHA256": sha256.hexdigest()}
