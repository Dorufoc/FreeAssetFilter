#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek 音乐频谱预生成与缓存服务（后端可选数据接口）。

为每个音乐文件计算**内容级唯一哈希**（SHA-256），并以该哈希为键缓存全曲
频谱数据：

* 首次打开/首次播放：在后台把整首音频解码为单声道 PCM，做 STFT 并聚合为
  对数频带，落盘为 ``<cache>/spectrum/spectrum_<hash>.npy`` + ``.json``。
* 后续打开：按哈希命中缓存，直接 ``mmap`` 读取，**不再解码、不再重算**。
* 缓存是全曲时间轴上的静态表，因此任意位置（含 seek 之后）都能立即取到
  频谱帧，不存在流式预取方案在 seek 时的空窗期。

本模块是**可选**数据接口：任何失败（文件缺失、解码器不可用、解码失败、缓存
损坏）都只表现为 ``SpectrumResult.ok is False``，绝不抛异常影响播放。

解码走 libmpv 离屏 ``ao=pcm``（见
:mod:`sopeek.core.native.bridges.mpv_audio_decode`）：捆绑的 ``ffmpeg.exe``
是缩略图专用的裁剪构建，没有音频解码器，无法用于音频解码。

数据布局
--------
``bands`` 为 ``[frame_count, band_count]`` 的 ``float16`` 数组，取值 ``[0, 1]``
（``-80 dB → 0``，``0 dB → 1``；已按窗函数标定，满幅正弦对应约 ``0 dB``）。
帧率 ``SAMPLE_RATE / HOP_SIZE``。
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import numpy as np

from sopeek._paths import spectrum_cache_dir
from sopeek.core.native.bridges.mpv_audio_decode import (
    AudioDecodeCancelled,
    AudioDecodeError,
    decode_to_pcm_file,
    iter_pcm_chunks,
)
from sopeek.services.base import BaseService
from sopeek.utils.app_logger import debug, warning
from sopeek.utils.atomic_json import read_json, write_json_atomic

#: 缓存格式版本；分析参数变化时递增，旧缓存自动失效重算。
CACHE_VERSION: int = 2
#: 解码目标采样率（Hz）。单声道 22.05 kHz 足以覆盖 11 kHz 以下频带。
SAMPLE_RATE: int = 22050
#: STFT 窗长（采样点）。4096 @22.05 kHz → bin 宽 5.4 Hz，保证低频对数频带可分辨。
FFT_SIZE: int = 4096
#: STFT 帧移（采样点）。帧率 = SAMPLE_RATE / HOP_SIZE ≈ 43 fps。
HOP_SIZE: int = 512
#: 对数频带数量。
BAND_COUNT: int = 64
#: 频带下界（Hz），避开 DC 与 bin 分辨率不足的极低频。
MIN_FREQ_HZ: float = 40.0
#: 频带上界（Hz），取奈奎斯特频率。
MAX_FREQ_HZ: float = SAMPLE_RATE / 2.0
#: 归一化下限（dB），低于该值的能量记为 0。
DB_FLOOR: float = -80.0
#: 帧率（帧/秒）。
FRAME_RATE: float = SAMPLE_RATE / HOP_SIZE

#: 单批 STFT 帧数（控制峰值内存）。
_FRAME_BATCH: int = 256
#: 落盘 dtype。
_STORAGE_DTYPE = np.dtype(np.float16)
#: 哈希读取块大小（字节）。
_HASH_CHUNK_BYTES: int = 1 << 20


class SpectrumError(RuntimeError):
    """频谱生成失败（内部使用；对外统一降级为 ``ok=False``）。"""


class SpectrumCancelled(SpectrumError):
    """频谱生成被 ``cancel_event`` 主动取消。"""


@dataclass
class SpectrumResult:
    """频谱数据接口的标准化返回。

    Attributes:
        ok: 是否拿到可用频谱数据。
        file_hash: 音乐文件内容哈希（SHA-256 hex）；失败时可能为空。
        source: 数据来源，``"cache"`` / ``"generated"`` / ``"none"``。
        frame_rate: 帧率（帧/秒）。
        band_count: 频带数。
        frame_count: 总帧数。
        duration: 频谱覆盖的时长（秒）。
        error: 失败原因（成功为空串）。
        bands: ``[frame_count, band_count]`` 数组；可能是 ``np.memmap``。
    """

    ok: bool
    file_hash: str = ""
    source: str = "none"
    frame_rate: float = 0.0
    band_count: int = 0
    frame_count: int = 0
    duration: float = 0.0
    error: str = ""
    bands: Optional[np.ndarray] = field(default=None, repr=False)

    def frame_at(self, position: float) -> Optional[np.ndarray]:
        """读取指定播放位置（秒）的频谱帧。

        纯内存查表，无 I/O、无解码，因此 seek 到任意位置都能立即返回。

        Args:
            position: 播放位置（秒）。越界时夹到首/末帧。

        Returns:
            Optional[np.ndarray]: ``[band_count]`` 的 ``float32`` 数组，取值
            ``[0, 1]``；无数据时返回 ``None``。
        """
        bands = self.bands
        if not self.ok or bands is None or self.frame_count <= 0:
            return None
        try:
            index = int(float(position) * self.frame_rate)
        except (TypeError, ValueError):
            return None
        index = max(0, min(index, self.frame_count - 1))
        return np.asarray(bands[index], dtype=np.float32)

    def release(self) -> None:
        """释放底层数组（含 ``mmap`` 句柄），防止句柄泄漏。幂等。"""
        bands = self.bands
        self.bands = None
        if bands is None:
            return
        mmap = getattr(bands, "_mmap", None)
        if mmap is not None:
            try:
                mmap.close()
            except (BufferError, ValueError, OSError):
                pass

    def to_dict(self) -> Dict[str, Any]:
        """返回可 JSON 序列化的标准化摘要（不含大数组）。

        Returns:
            Dict[str, Any]: 接口返回字典。
        """
        return {
            "ok": self.ok,
            "file_hash": self.file_hash,
            "source": self.source,
            "frame_rate": self.frame_rate,
            "band_count": self.band_count,
            "frame_count": self.frame_count,
            "duration": self.duration,
            "error": self.error,
        }


def compute_file_hash(
    file_path: str,
    *,
    chunk_size: int = _HASH_CHUNK_BYTES,
    cancel_event: Optional[threading.Event] = None,
) -> str:
    """计算文件内容哈希（SHA-256）。

    采用全量内容哈希而非 ``(路径, 大小, mtime)`` 指纹：内容相同即视为同一
    首曲子（跨路径/跨盘复用缓存），内容不同必然不同键，避免指纹碰撞导致
    频谱错配。

    Args:
        file_path: 文件路径。
        chunk_size: 流式读取块大小（字节）。
        cancel_event: 可选取消信号；每读取一个分块检查一次，置位则立即抛
            :class:`SpectrumCancelled`，避免切歌时继续读完大音频文件。

    Returns:
        str: 64 位十六进制 SHA-256。

    Raises:
        FileNotFoundError: 文件不存在。
        OSError: 文件不可读。
        SpectrumCancelled: 取消信号被置位。
    """
    digest = hashlib.sha256()
    with open(file_path, "rb") as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise SpectrumCancelled("频谱生成已取消")
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def _build_band_weights() -> np.ndarray:
    """构建对数频带聚合矩阵 ``[band_count, bin_count]``。

    每个频带对落入其中的 FFT bin 取**平均功率**，因此不同带宽的频带之间
    能量可比。

    Returns:
        np.ndarray: ``float32`` 权重矩阵。
    """
    freqs = np.fft.rfftfreq(FFT_SIZE, d=1.0 / SAMPLE_RATE)
    bin_count = int(freqs.size)
    edges = np.geomspace(MIN_FREQ_HZ, MAX_FREQ_HZ, BAND_COUNT + 1)
    indices = np.searchsorted(freqs, edges)
    weights = np.zeros((BAND_COUNT, bin_count), dtype=np.float32)
    for band in range(BAND_COUNT):
        low = min(int(indices[band]), bin_count - 1)
        high = min(max(int(indices[band + 1]), low + 1), bin_count)
        weights[band, low:high] = 1.0 / float(high - low)
    return weights


class MusicSpectrumService(BaseService):
    """音乐频谱预生成与缓存服务。

    非单例：每个调用方持有自己的实例（缓存目录可注入，便于测试隔离）。

    典型用法::

        service = MusicSpectrumService()
        service.initialize()
        result = service.prepare(path)          # 首次生成 / 之后命中缓存
        frame = result.frame_at(12.5)            # [64] float32，seek 后立即可用
        result.release()                         # 释放 mmap 句柄
    """

    def __init__(self, cache_dir: Optional[str] = None) -> None:
        """初始化服务。

        Args:
            cache_dir: 频谱缓存目录；默认 ``<data>/cache/spectrum``。
        """
        super().__init__()
        self._explicit_cache_dir: Optional[Path] = (
            Path(cache_dir) if cache_dir else None
        )
        self._window: Optional[np.ndarray] = None
        self._band_weights: Optional[np.ndarray] = None
        self._power_scale: float = 0.0

    # ── 生命周期 ─────────────────────────────────────────────────────

    def _do_initialize(self) -> None:
        """确保缓存目录存在并预计算 STFT 核。"""
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._window = np.hanning(FFT_SIZE).astype(np.float32)
        self._band_weights = _build_band_weights()
        # 幅度标定：满幅正弦在峰值 bin 上的 |X| ≈ A·Σwindow/2，
        # 乘以 2/Σwindow 后满幅正弦功率 ≈ 1（即 0 dB），否则整体会饱和。
        self._power_scale = 2.0 / float(self._window.sum())

    def _do_dispose(self) -> None:
        """释放分析核（无持久句柄）。"""
        self._window = None
        self._band_weights = None
        self._power_scale = 0.0

    @property
    def cache_dir(self) -> Path:
        """频谱缓存目录。"""
        if self._explicit_cache_dir is not None:
            return self._explicit_cache_dir
        return spectrum_cache_dir()

    # ── 缓存条目 ─────────────────────────────────────────────────────

    def cache_entry(self, file_hash: str) -> Tuple[Path, Path]:
        """返回哈希对应的缓存文件对。

        Args:
            file_hash: 文件内容哈希。

        Returns:
            Tuple[Path, Path]: ``(数据文件 .npy, 元数据文件 .json)``。
        """
        base = self.cache_dir / f"spectrum_{file_hash}"
        return base.with_suffix(".npy"), base.with_suffix(".json")

    def is_cached(self, file_hash: str) -> bool:
        """哈希对应的缓存是否已完整落盘。

        Args:
            file_hash: 文件内容哈希。

        Returns:
            bool: 数据与元数据文件同时存在返回 True。
        """
        if not file_hash:
            return False
        npy_path, meta_path = self.cache_entry(file_hash)
        return npy_path.is_file() and meta_path.is_file()

    def remove_cached(self, file_hash: str) -> bool:
        """删除哈希对应的缓存条目。

        Args:
            file_hash: 文件内容哈希。

        Returns:
            bool: 至少删除一个文件返回 True。
        """
        removed = False
        for path in self.cache_entry(file_hash):
            try:
                path.unlink()
                removed = True
            except FileNotFoundError:
                continue
            except OSError as exc:
                warning(f"[spectrum] 删除缓存失败：{path}（{exc}）")
        return removed

    def load_cached(self, file_hash: str) -> Optional[SpectrumResult]:
        """按哈希读取已生成的频谱缓存。

        缓存缺失、JSON 损坏、版本/参数不匹配、数组形状或 dtype 不符时一律
        返回 ``None``（降级为重新生成），绝不抛异常。

        Args:
            file_hash: 文件内容哈希。

        Returns:
            Optional[SpectrumResult]: 命中时 ``source="cache"``；否则 ``None``。
        """
        if not self.is_cached(file_hash):
            return None
        npy_path, meta_path = self.cache_entry(file_hash)

        meta = read_json(meta_path, default=None, use_backup=False, quarantine=True)
        if not isinstance(meta, dict) or not _meta_is_valid(meta):
            warning(f"[spectrum] 缓存元数据无效，已降级重算：{meta_path}")
            return None

        try:
            bands = np.load(str(npy_path), mmap_mode="r", allow_pickle=False)
        except (OSError, ValueError) as exc:
            warning(f"[spectrum] 缓存数据读取失败，已降级重算：{npy_path}（{exc}）")
            return None

        def _close_memmap(arr: Any) -> None:
            cur = arr
            while cur is not None:
                mm = getattr(cur, "_mmap", None)
                if mm is not None:
                    try:
                        mm.close()
                    except Exception:
                        pass
                cur = getattr(cur, "base", None)

        expected = (int(meta["frame_count"]), BAND_COUNT)
        if bands.ndim != 2 or tuple(bands.shape) != expected:
            warning(
                f"[spectrum] 缓存形状不符，已降级重算：{npy_path} "
                f"（实际 {tuple(bands.shape)}，期望 {expected}）"
            )
            _close_memmap(bands)
            del bands
            return None
        if bands.dtype != _STORAGE_DTYPE:
            warning(f"[spectrum] 缓存 dtype 不符，已降级重算：{npy_path}")
            _close_memmap(bands)
            del bands
            return None

        frame_count = expected[0]
        return SpectrumResult(
            ok=True,
            file_hash=file_hash,
            source="cache",
            frame_rate=FRAME_RATE,
            band_count=BAND_COUNT,
            frame_count=frame_count,
            duration=frame_count / FRAME_RATE,
            bands=bands,
        )

    # ── 对外主接口 ───────────────────────────────────────────────────

    def prepare(
        self,
        file_path: str,
        *,
        force: bool = False,
        cancel_event: Optional[threading.Event] = None,
    ) -> SpectrumResult:
        """获取音乐文件的频谱数据（命中缓存则直接读取，否则生成并落盘）。

        这是本服务的**标准化入口**：入参为文件路径，返回 :class:`SpectrumResult`；
        任何失败都只体现在 ``ok=False`` + ``error``，不抛异常、不影响播放。

        Args:
            file_path: 音乐文件路径。
            force: 为真时忽略已有缓存，强制重新生成并覆盖。
            cancel_event: 可选取消信号；生成过程中被置位则提前中止并返回失败。

        Returns:
            SpectrumResult: 频谱数据结果。
        """
        if not self.is_initialized and not self.initialize():
            return SpectrumResult(ok=False, error="频谱服务初始化失败")
        if not file_path or not os.path.isfile(file_path):
            return SpectrumResult(ok=False, error=f"文件不存在：{file_path}")
        if cancel_event is not None and cancel_event.is_set():
            return SpectrumResult(ok=False, error="频谱生成已取消")

        try:
            file_hash = compute_file_hash(file_path, cancel_event=cancel_event)
        except SpectrumCancelled as exc:
            return SpectrumResult(ok=False, error=str(exc))
        except OSError as exc:
            warning(f"[spectrum] 文件哈希计算失败：{file_path}（{exc}）")
            return SpectrumResult(ok=False, error=f"文件哈希计算失败：{exc}")

        if not force:
            cached = self.load_cached(file_hash)
            if cached is not None:
                debug(f"[spectrum] 命中缓存：{file_hash[:12]}")
                return cached

        try:
            bands = self._generate_bands(file_path, cancel_event)
        except SpectrumCancelled as exc:
            return SpectrumResult(ok=False, file_hash=file_hash, error=str(exc))
        except Exception as exc:  # noqa: BLE001 — 解码/分析任意异常一律降级
            warning(
                f"[spectrum] 频谱生成失败，已降级：{file_path}"
                f"（{type(exc).__name__}: {exc}）"
            )
            return SpectrumResult(
                ok=False, file_hash=file_hash, error=f"频谱生成失败：{exc}"
            )

        frame_count = int(bands.shape[0])
        meta = {
            "version": CACHE_VERSION,
            "sample_rate": SAMPLE_RATE,
            "fft_size": FFT_SIZE,
            "hop_size": HOP_SIZE,
            "band_count": BAND_COUNT,
            "frame_count": frame_count,
            "frame_rate": FRAME_RATE,
            "duration": frame_count / FRAME_RATE,
            "source_size": _safe_size(file_path),
            "created_at": time.time(),
        }
        try:
            self._save_cache(file_hash, bands, meta)
        except (OSError, ValueError, TypeError) as exc:
            # 缓存写失败不影响本次使用：仍返回内存中的频谱数据。
            warning(f"[spectrum] 频谱缓存写入失败：{file_hash[:12]}（{exc}）")

        return SpectrumResult(
            ok=True,
            file_hash=file_hash,
            source="generated",
            frame_rate=FRAME_RATE,
            band_count=BAND_COUNT,
            frame_count=frame_count,
            duration=frame_count / FRAME_RATE,
            bands=bands,
        )

    # ── 生成与落盘 ───────────────────────────────────────────────────

    def _generate_bands(
        self,
        file_path: str,
        cancel_event: Optional[threading.Event],
    ) -> np.ndarray:
        """解码整首音频并生成全曲频谱数组。

        解码走 libmpv 离屏 ``ao=pcm``（见
        :mod:`sopeek.core.native.bridges.mpv_audio_decode`），产出的临时 PCM
        文件按块流式读取并增量做 STFT，内存峰值与曲长无关（只保留
        ``FFT_SIZE`` 量级的重叠尾部）；临时文件在 ``finally`` 中必定删除。

        Args:
            file_path: 音乐文件路径。
            cancel_event: 可选取消信号。

        Returns:
            np.ndarray: ``[frame_count, band_count]`` 的 ``float16`` 数组。

        Raises:
            SpectrumCancelled: 生成被取消。
            SpectrumError: 解码失败或无音频数据。
        """
        window = self._window
        weights = self._band_weights
        power_scale = self._power_scale
        if window is None or weights is None or power_scale <= 0.0:
            raise SpectrumError("频谱服务未初始化")

        descriptor, temp_name = tempfile.mkstemp(prefix="spk-spectrum-", suffix=".pcm")
        os.close(descriptor)

        chunks: List[np.ndarray] = []
        pending = np.empty(0, dtype=np.float32)
        try:
            try:
                decode_to_pcm_file(
                    file_path,
                    temp_name,
                    sample_rate=SAMPLE_RATE,
                    cancel_event=cancel_event,
                )
            except AudioDecodeCancelled as exc:
                raise SpectrumCancelled(str(exc)) from exc
            except AudioDecodeError as exc:
                raise SpectrumError(str(exc)) from exc

            for samples in iter_pcm_chunks(temp_name):
                if cancel_event is not None and cancel_event.is_set():
                    raise SpectrumCancelled("频谱生成已取消")
                pending = (
                    np.concatenate((pending, samples)) if pending.size else samples
                )
                analyzed, pending = self._analyze(
                    pending, window, weights, power_scale, cancel_event=cancel_event
                )
                if analyzed is not None and analyzed.shape[0]:
                    chunks.append(analyzed)
        finally:
            try:
                os.unlink(temp_name)
            except OSError:
                pass

        if not chunks:
            raise SpectrumError("未解码出音频数据")
        return np.concatenate(chunks, axis=0)

    @staticmethod
    def _analyze(
        buffer: np.ndarray,
        window: np.ndarray,
        weights: np.ndarray,
        power_scale: float,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> Tuple[Optional[np.ndarray], np.ndarray]:
        """对缓冲做 STFT 并聚合为对数频带。

        Args:
            buffer: 单声道 ``float32`` 采样缓冲。
            window: 汉宁窗。
            weights: 频带聚合矩阵。
            power_scale: 幅度标定系数（满幅正弦 → 0 dB）。
            cancel_event: 可选取消信号；每批次检查一次。

        Returns:
            Tuple[Optional[np.ndarray], np.ndarray]: ``(新帧数组, 剩余缓冲)``；
            缓冲不足一帧时返回 ``(None, buffer)``。
        """
        if buffer.size < FFT_SIZE:
            return None, buffer

        frame_count = (buffer.size - FFT_SIZE) // HOP_SIZE + 1

        # 优先走 Rust spk_core 折叠实数 FFT + rayon 并行快路径；
        # 若有取消信号或 DLL 不可用/失败，自动回退下方原有 NumPy 路径。
        if cancel_event is None or not cancel_event.is_set():
            try:
                from sopeek.core.native.bridges.spk_core_bridge import (
                    get_spk_core_bridge,
                )

                bridge = get_spk_core_bridge()
                if bridge is not None:
                    pcm_c = np.ascontiguousarray(buffer, dtype=np.float32)
                    output_native = np.empty((frame_count, BAND_COUNT), dtype=np.float16)
                    produced = bridge.analyze_spectrum(
                        int(pcm_c.ctypes.data),
                        int(pcm_c.size),
                        int(output_native.ctypes.data),
                        int(frame_count),
                    )
                    if produced is not None and produced == frame_count:
                        consumed = frame_count * HOP_SIZE
                        return output_native, buffer[consumed:]
            except Exception:  # noqa: BLE001 - FFI 异常安全回退 NumPy
                pass

        frames = np.lib.stride_tricks.sliding_window_view(buffer, FFT_SIZE)[
            ::HOP_SIZE
        ][:frame_count]
        output = np.empty((frame_count, BAND_COUNT), dtype=np.float16)
        scale_squared = float(power_scale) ** 2

        for start in range(0, frame_count, _FRAME_BATCH):
            if cancel_event is not None and cancel_event.is_set():
                raise SpectrumCancelled("频谱生成已取消")
            batch = frames[start : start + _FRAME_BATCH]
            spectrum = np.fft.rfft(batch * window, axis=1)
            power = (spectrum.real**2 + spectrum.imag**2) * scale_squared
            band_power = power @ weights.T
            decibels = 10.0 * np.log10(band_power + 1e-12)
            normalized = np.clip((decibels - DB_FLOOR) / (-DB_FLOOR), 0.0, 1.0)
            output[start : start + batch.shape[0]] = normalized.astype(np.float16)

        consumed = frame_count * HOP_SIZE
        return output, buffer[consumed:]

    def _save_cache(
        self,
        file_hash: str,
        bands: np.ndarray,
        meta: Dict[str, Any],
    ) -> None:
        """原子落盘频谱数据与元数据。

        先写临时文件再 ``os.replace``；元数据最后写入，因此半成品（只有
        ``.npy`` 或元数据与数组不一致）会在读取校验时被判为失效并重算。

        Args:
            file_hash: 文件内容哈希。
            bands: 频谱数组。
            meta: 元数据字典。

        Raises:
            OSError: 目录/写入/替换失败。
        """
        npy_path, meta_path = self.cache_entry(file_hash)
        self.cache_dir.mkdir(parents=True, exist_ok=True)

        temp_name = ""
        try:
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{npy_path.name}.",
                suffix=".tmp",
                dir=str(self.cache_dir),
            )
            with os.fdopen(fd, "wb") as handle:
                np.save(handle, bands, allow_pickle=False)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(temp_name, str(npy_path))
            temp_name = ""
        finally:
            if temp_name:
                try:
                    os.unlink(temp_name)
                except OSError:
                    pass

        write_json_atomic(meta_path, meta, fsync=True)


def _meta_is_valid(meta: Dict[str, Any]) -> bool:
    """校验缓存元数据是否与当前分析参数一致。

    Args:
        meta: 元数据字典。

    Returns:
        bool: 全部关键字段匹配返回 True。
    """
    try:
        frame_count = int(meta["frame_count"])
    except (KeyError, TypeError, ValueError):
        return False
    if frame_count <= 0:
        return False
    return (
        meta.get("version") == CACHE_VERSION
        and meta.get("sample_rate") == SAMPLE_RATE
        and meta.get("fft_size") == FFT_SIZE
        and meta.get("hop_size") == HOP_SIZE
        and meta.get("band_count") == BAND_COUNT
    )


def _safe_size(file_path: str) -> int:
    """读取文件大小，失败返回 0（仅用于元数据记录）。"""
    try:
        return int(os.path.getsize(file_path))
    except OSError:
        return 0


__all__ = [
    "BAND_COUNT",
    "CACHE_VERSION",
    "FRAME_RATE",
    "MusicSpectrumService",
    "SpectrumCancelled",
    "SpectrumError",
    "SpectrumResult",
    "compute_file_hash",
]
