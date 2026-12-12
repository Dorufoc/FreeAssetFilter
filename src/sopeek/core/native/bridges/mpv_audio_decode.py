#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
libmpv 离屏音频解码桥（Qt 无关）。

用途：把任意 mpv 可播放的音频**离线**解码为单声道 ``s16le`` PCM 文件，供
频谱预生成使用。

为什么不用捆绑的 ``ffmpeg.exe``：该二进制是缩略图专用的裁剪构建
（``--disable-everything``，只有视频解码器与 ``image2`` 封装器），**没有
任何音频解码器**，无法解码音频。libmpv 自带完整 libav 解码能力，且与播放
链路同源，编解码覆盖与实际播放完全一致。

实现方式：创建一个**私有** mpv 句柄，``ao=pcm`` 把音频直接写成 PCM 文件，
``vid=no`` / ``vo=null`` / ``audio-display=no`` 保证不建窗、不出图，
``untimed=yes`` 保证不做实时节流（解码速度远快于播放）。

注意：这里**不是播放**，因此不经过 ``MPVManager``（该管理器只服务于播放
链路）；私有句柄在单次调用内创建并销毁，与播放实例互不影响。
"""

from __future__ import annotations

import ctypes
import os
import struct
import sys
import threading
import time
from typing import Iterator, Optional

import numpy as np

from sopeek._paths import native_bin_dir
from sopeek.utils.app_logger import debug, warning

#: mpv 事件 ID（见 libmpv ``client.h``）。
_MPV_EVENT_SHUTDOWN = 1
_MPV_EVENT_START_FILE = 6
_MPV_EVENT_END_FILE = 7
_MPV_EVENT_FILE_LOADED = 8
#: ``mpv_format``：MP4_FORMAT_DOUBLE。
_MPV_FORMAT_DOUBLE = 5

#: 单次 ``mpv_wait_event`` 阻塞上限（秒）；决定取消信号与超时的响应粒度。
_EVENT_POLL_SECONDS = 0.1
#: 决定输出数据布局的必需选项；缺失即视为失败（避免按错误格式解析）。
_REQUIRED_OPTIONS = frozenset(
    {"ao", "ao-pcm-file", "audio-samplerate", "audio-channels", "audio-format"}
)


class AudioDecodeError(RuntimeError):
    """离线解码失败（DLL 缺失、初始化失败、解码失败、输出为空等）。"""


class AudioDecodeCancelled(AudioDecodeError):
    """离线解码被 ``cancel_event`` 主动取消。"""


class _MpvEvent(ctypes.Structure):
    """``mpv_event`` 结构体。"""

    _fields_ = [
        ("event_id", ctypes.c_int),
        ("error", ctypes.c_int),
        ("reply_userdata", ctypes.c_ulonglong),
        ("data", ctypes.c_void_p),
    ]


_DLL: Optional[ctypes.CDLL] = None
_DLL_LOCK = threading.Lock()


def _bind(dll: ctypes.CDLL) -> ctypes.CDLL:
    """绑定用到的 libmpv 导出。

    Args:
        dll: 已加载的 ``libmpv-2.dll``。

    Returns:
        ctypes.CDLL: 同一对象（便于链式返回）。
    """
    dll.mpv_create.restype = ctypes.c_void_p
    dll.mpv_create.argtypes = []
    dll.mpv_initialize.restype = ctypes.c_int
    dll.mpv_initialize.argtypes = [ctypes.c_void_p]
    dll.mpv_set_option_string.restype = ctypes.c_int
    dll.mpv_set_option_string.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_char_p,
    ]
    dll.mpv_command.restype = ctypes.c_int
    dll.mpv_command.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_char_p)]
    dll.mpv_get_property.restype = ctypes.c_int
    dll.mpv_get_property.argtypes = [
        ctypes.c_void_p,
        ctypes.c_char_p,
        ctypes.c_int,
        ctypes.c_void_p,
    ]
    dll.mpv_wait_event.restype = ctypes.POINTER(_MpvEvent)
    dll.mpv_wait_event.argtypes = [ctypes.c_void_p, ctypes.c_double]
    dll.mpv_terminate_destroy.restype = None
    dll.mpv_terminate_destroy.argtypes = [ctypes.c_void_p]
    return dll


def _load_dll() -> ctypes.CDLL:
    """惰性加载并缓存 ``libmpv-2.dll``。

    Returns:
        ctypes.CDLL: 已绑定签名的 DLL 对象。

    Raises:
        AudioDecodeError: DLL 不存在或加载失败。
    """
    global _DLL
    with _DLL_LOCK:
        if _DLL is not None:
            return _DLL
        dll_path = native_bin_dir() / "libmpv-2.dll"
        if not dll_path.is_file():
            raise AudioDecodeError(f"libmpv 不存在：{dll_path}")
        try:
            if sys.platform == "win32":
                os.add_dll_directory(str(native_bin_dir()))
            _DLL = _bind(ctypes.CDLL(str(dll_path)))
        except OSError as exc:
            raise AudioDecodeError(f"libmpv 加载失败：{exc}") from exc
        return _DLL


def decode_to_pcm_file(
    source_path: str,
    output_path: str,
    *,
    sample_rate: int = 22050,
    cancel_event: Optional[threading.Event] = None,
    timeout: float = 180.0,
) -> int:
    """把音频文件离线解码为单声道 ``s16le`` PCM 文件。

    Args:
        source_path: 源音频路径。
        output_path: 输出 PCM 文件路径（RIFF/WAVE 头 + s16 数据）。
        sample_rate: 目标采样率（Hz）。
        cancel_event: 可选取消信号，置位后立即中止并抛
            :class:`AudioDecodeCancelled`。
        timeout: 整体解码超时（秒）。

    Returns:
        int: 解码出的采样点数（单声道）。

    Raises:
        AudioDecodeError: 解码失败或输出为空/不完整。
        AudioDecodeCancelled: 被取消。
    """
    if not source_path or not os.path.isfile(source_path):
        raise AudioDecodeError(f"源文件不存在：{source_path}")

    dll = _load_dll()
    handle = dll.mpv_create()
    if not handle:
        raise AudioDecodeError("mpv 句柄创建失败")

    try:
        options = {
            "ao": "pcm",
            "ao-pcm-file": output_path,
            "vid": "no",
            "vo": "null",
            "audio-display": "no",
            "audio-samplerate": str(int(sample_rate)),
            "audio-channels": "mono",
            "audio-format": "s16",
            "untimed": "yes",
            "keep-open": "no",
            "idle": "yes",
            "terminal": "no",
            "msg-level": "all=no",
            "config": "no",
            "load-scripts": "no",
        }
        for name, value in options.items():
            rc = dll.mpv_set_option_string(
                handle, name.encode("utf-8"), value.encode("utf-8")
            )
            if rc != 0:
                if name in _REQUIRED_OPTIONS:
                    raise AudioDecodeError(f"mpv 选项设置失败：{name}（rc={rc}）")
                debug(f"[mpv_audio_decode] 可选 mpv 选项不可用：{name}（rc={rc}）")

        rc = dll.mpv_initialize(handle)
        if rc != 0:
            raise AudioDecodeError(f"mpv 初始化失败（rc={rc}）")

        args = (ctypes.c_char_p * 3)(b"loadfile", source_path.encode("utf-8"), None)
        if dll.mpv_command(handle, args) != 0:
            raise AudioDecodeError("mpv loadfile 失败")

        deadline = time.monotonic() + max(1.0, float(timeout))
        duration = 0.0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise AudioDecodeCancelled("音频解码已取消")
            if time.monotonic() > deadline:
                raise AudioDecodeError("音频解码超时")
            event = dll.mpv_wait_event(handle, _EVENT_POLL_SECONDS)
            if not event:
                continue
            event_id = int(event.contents.event_id)
            if event_id == _MPV_EVENT_FILE_LOADED:
                duration = _read_duration(dll, handle)
            elif event_id in (_MPV_EVENT_END_FILE, _MPV_EVENT_SHUTDOWN):
                break
            elif event_id == _MPV_EVENT_START_FILE:
                continue
    finally:
        try:
            dll.mpv_terminate_destroy(handle)
        except (OSError, RuntimeError) as exc:  # pragma: no cover - 销毁兜底
            warning(f"[mpv_audio_decode] 句柄销毁失败：{exc}")

    sample_count = pcm_sample_count(output_path)
    if sample_count <= 0:
        raise AudioDecodeError("未解码出音频数据")
    if duration > 0.0:
        expected = duration * float(sample_rate)
        # 允许容器/编码器尾部的少量截断，但明显不完整视为失败，避免缓存残缺频谱。
        if sample_count < expected * 0.98:
            raise AudioDecodeError(
                f"解码不完整：{sample_count} / 期望约 {int(expected)} 采样点"
            )
    debug(f"[mpv_audio_decode] 解码完成：{sample_count} 采样点")
    return sample_count


def _read_duration(dll: ctypes.CDLL, handle: ctypes.c_void_p) -> float:
    """读取媒体时长（秒）；不可用时返回 0。"""
    value = ctypes.c_double(0.0)
    rc = dll.mpv_get_property(
        handle, b"duration", _MPV_FORMAT_DOUBLE, ctypes.byref(value)
    )
    if rc != 0:
        return 0.0
    return float(value.value)


def _find_data_chunk(handle) -> tuple:
    """定位 RIFF 文件中的 ``data`` 块。

    Args:
        handle: 已打开的二进制文件对象（位于文件头）。

    Returns:
        tuple: ``(data_offset, data_size)``；未找到时 ``(0, 0)``。
    """
    head = handle.read(12)
    if len(head) < 12 or head[:4] != b"RIFF":
        return 0, 0
    while True:
        chunk = handle.read(8)
        if len(chunk) < 8:
            return 0, 0
        chunk_id, chunk_size = struct.unpack("<4sI", chunk)
        if chunk_id == b"data":
            return handle.tell(), int(chunk_size)
        handle.seek(chunk_size, os.SEEK_CUR)


def pcm_sample_count(pcm_path: str) -> int:
    """返回 PCM 文件的数据采样点数（单声道 s16）。

    Args:
        pcm_path: :func:`decode_to_pcm_file` 产出的文件路径。

    Returns:
        int: 采样点数；文件不存在或无 ``data`` 块时返回 0。
    """
    try:
        with open(pcm_path, "rb") as handle:
            _offset, size = _find_data_chunk(handle)
    except OSError:
        return 0
    return int(size // 2)


def iter_pcm_chunks(pcm_path: str, *, chunk_samples: int = 1 << 18) -> Iterator[np.ndarray]:
    """流式读取 PCM 文件，产出归一化 ``float32`` 单声道采样块。

    Args:
        pcm_path: :func:`decode_to_pcm_file` 产出的文件路径。
        chunk_samples: 每块采样点数（内存峰值 ≈ 该值 × 2 字节）。

    Yields:
        np.ndarray: 取值 ``[-1, 1]`` 的 ``float32`` 数组。
    """
    with open(pcm_path, "rb") as handle:
        offset, size = _find_data_chunk(handle)
        if size <= 0:
            return
        handle.seek(offset)
        remaining = size
        while remaining > 0:
            want = min(chunk_samples * 2, remaining)
            block = handle.read(want)
            if len(block) < 2:
                return
            usable = len(block) - (len(block) % 2)
            remaining -= len(block)
            if usable <= 0:
                continue
            yield np.frombuffer(block, dtype="<i2", count=usable // 2).astype(
                np.float32
            ) / 32768.0


__all__ = [
    "AudioDecodeCancelled",
    "AudioDecodeError",
    "decode_to_pcm_file",
    "iter_pcm_chunks",
    "pcm_sample_count",
]
