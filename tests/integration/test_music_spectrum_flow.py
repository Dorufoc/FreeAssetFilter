"""音乐频谱端到端流程：首次打开生成 → 二次打开读缓存 → seek 连续取帧。

同时校验后端数据接口契约、缓存一致性与临时文件/句柄不泄漏。
"""

from __future__ import annotations

import tempfile
import wave
from pathlib import Path

import numpy as np
import pytest

from sopeek._paths import native_bin_dir
from sopeek.services import MusicSpectrumService as AggregatedService
from sopeek.services.music_spectrum_service import (
    BAND_COUNT,
    MusicSpectrumService,
    SpectrumResult,
    compute_file_hash,
)

pytestmark = pytest.mark.integration


def _write_wav(
    path: Path,
    *,
    seconds: float = 3.0,
    freq: float = 1000.0,
    sample_rate: int = 22050,
    amplitude: float = 0.6,
) -> Path:
    """合成单声道 16bit 正弦 WAV。"""
    t = np.arange(int(sample_rate * seconds)) / sample_rate
    samples = (np.sin(2 * np.pi * freq * t) * amplitude * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(samples.tobytes())
    return path


def _mpv_available() -> bool:
    return (native_bin_dir() / "libmpv-2.dll").is_file()


requires_mpv = pytest.mark.skipif(
    not _mpv_available(), reason="缺少 libmpv-2.dll，无法离线解码"
)


@pytest.fixture()
def cache_dir(tmp_path: Path) -> Path:
    return tmp_path / "spectrum"


@pytest.fixture()
def tone(tmp_path: Path) -> Path:
    return _write_wav(tmp_path / "song.wav")


def _service(cache_dir: Path) -> MusicSpectrumService:
    instance = MusicSpectrumService(str(cache_dir))
    instance.initialize()
    return instance


def _temp_pcm_files() -> set:
    return set(Path(tempfile.gettempdir()).glob("spk-spectrum-*.pcm"))


# ── 首次 / 二次打开 ──────────────────────────────────────────────────


@requires_mpv
def test_first_open_generates_then_second_open_hits_cache(
    cache_dir: Path, tone: Path
) -> None:
    first = _service(cache_dir).prepare(str(tone))
    assert first.ok is True
    assert first.source == "generated"

    # 模拟重新打开（全新服务实例，缓存目录不变）
    second = _service(cache_dir).prepare(str(tone))
    assert second.ok is True
    assert second.source == "cache"
    assert second.file_hash == first.file_hash
    assert np.array_equal(np.asarray(first.bands), np.asarray(second.bands))


@requires_mpv
def test_second_open_does_not_decode_again(
    cache_dir: Path, tone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _service(cache_dir).prepare(str(tone))

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("缓存命中路径不得重新解码")

    monkeypatch.setattr(MusicSpectrumService, "_generate_bands", _forbidden)
    result = _service(cache_dir).prepare(str(tone))

    assert result.source == "cache"


# ── seek 连续性（无断流）─────────────────────────────────────────────


@requires_mpv
def test_seek_positions_are_served_immediately_from_cache(
    cache_dir: Path, tone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """缓存是全曲时间轴静态表：任意 seek 位置都能立即取到帧，无空窗。"""
    _service(cache_dir).prepare(str(tone))
    result = _service(cache_dir).prepare(str(tone))
    assert result.source == "cache"

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("seek 取帧不得触发重新生成")

    monkeypatch.setattr(MusicSpectrumService, "_generate_bands", _forbidden)

    # 顺序播放 → 向前跳 → 向后跳 → 越界
    positions = [0.0, 0.5, 1.0, 1.5, 2.5, 0.2, 2.9, 1.1, 0.0, 999.0, -3.0]
    for position in positions:
        frame = result.frame_at(position)
        assert frame is not None, f"位置 {position} 出现断流"
        assert frame.shape == (BAND_COUNT,)
        assert frame.dtype == np.float32


@requires_mpv
def test_frame_lookup_is_index_aligned(
    cache_dir: Path, tone: Path
) -> None:
    result = _service(cache_dir).prepare(str(tone))

    index = int(1.0 * result.frame_rate)
    assert np.array_equal(result.frame_at(1.0), result.frame_at(1.0 + 1e-6))
    assert np.array_equal(
        result.frame_at(1.0),
        np.asarray(result.bands[index], dtype=np.float32),
    )


# ── 缓存一致性与哈希匹配 ─────────────────────────────────────────────


@requires_mpv
def test_identical_content_shares_cache_across_paths(
    cache_dir: Path, tmp_path: Path
) -> None:
    source = _write_wav(tmp_path / "a.wav")
    copy = tmp_path / "nested" / "renamed.wav"
    copy.parent.mkdir()
    copy.write_bytes(source.read_bytes())

    first = _service(cache_dir).prepare(str(source))
    second = _service(cache_dir).prepare(str(copy))

    assert first.file_hash == second.file_hash == compute_file_hash(str(source))
    assert second.source == "cache"
    assert len(list(cache_dir.glob("*.npy"))) == 1


@requires_mpv
def test_content_change_invalidates_cache_entry(
    cache_dir: Path, tmp_path: Path
) -> None:
    target = _write_wav(tmp_path / "a.wav", freq=440.0)
    first = _service(cache_dir).prepare(str(target))

    _write_wav(target, freq=880.0)
    second = _service(cache_dir).prepare(str(target))

    assert second.file_hash != first.file_hash
    assert second.source == "generated"
    # 旧条目仍在（按内容哈希归档），互不污染
    assert _service(cache_dir).prepare(str(target)).source == "cache"


@requires_mpv
def test_repeated_prepare_keeps_single_cache_entry(
    cache_dir: Path, tone: Path
) -> None:
    service = _service(cache_dir)
    for _ in range(3):
        service.prepare(str(tone))

    assert len(list(cache_dir.glob("*.npy"))) == 1
    assert len(list(cache_dir.glob("*.json"))) == 1
    # 原子写入不应残留临时文件
    assert list(cache_dir.glob(".*.tmp")) == []


# ── 资源不泄漏 ───────────────────────────────────────────────────────


@requires_mpv
def test_decode_temp_files_are_cleaned_up(
    cache_dir: Path, tone: Path, tmp_path: Path
) -> None:
    before = _temp_pcm_files()

    assert _service(cache_dir).prepare(str(tone)).ok is True
    # 失败路径同样要清理
    broken = tmp_path / "broken.mp3"
    broken.write_bytes(b"not audio" * 128)
    assert _service(cache_dir).prepare(str(broken)).ok is False

    assert _temp_pcm_files() == before


@requires_mpv
def test_release_frees_cached_mmap(cache_dir: Path, tone: Path) -> None:
    service = _service(cache_dir)
    service.prepare(str(tone))
    cached = service.prepare(str(tone))
    assert isinstance(cached.bands, np.memmap)

    cached.release()

    assert cached.bands is None
    # 释放后再次 prepare 仍可正常命中缓存
    assert service.prepare(str(tone)).source == "cache"


# ── 后端接口契约 ─────────────────────────────────────────────────────


@requires_mpv
def test_backend_interface_contract(cache_dir: Path, tone: Path) -> None:
    result = _service(cache_dir).prepare(str(tone))
    payload = result.to_dict()

    assert isinstance(result, SpectrumResult)
    assert payload["ok"] is True
    assert payload["source"] in {"cache", "generated"}
    assert payload["band_count"] == BAND_COUNT
    assert payload["frame_count"] > 0
    assert payload["duration"] > 0.0
    assert payload["error"] == ""
    assert len(payload["file_hash"]) == 64


def test_service_is_exported_from_package() -> None:
    assert AggregatedService is MusicSpectrumService


def test_failure_result_is_standardized(tmp_path: Path) -> None:
    result = _service(tmp_path / "spectrum").prepare(str(tmp_path / "missing.mp3"))

    assert result.ok is False
    assert result.source == "none"
    assert result.bands is None
    assert result.to_dict()["error"]


# ── 播放布局联调（QRunnable + 信号回传）──────────────────────────────


@requires_mpv
def test_spectrum_task_emits_result_via_signal(
    qapp, cache_dir: Path, tone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from PySide6.QtCore import QEventLoop, QTimer

    from sopeek.ui.layout.preview.video_player_layout import _SpectrumPrepareTask

    monkeypatch.setenv("SPK_DATA_DIR", str(cache_dir.parent))

    task = _SpectrumPrepareTask(str(tone), 7)
    holder: dict = {}
    loop = QEventLoop()
    task.done.connect(
        lambda token, result: (holder.update(token=token, result=result), loop.quit())
    )
    QTimer.singleShot(20000, loop.quit)
    task.start()
    loop.exec()

    assert "result" in holder, "后台频谱任务未回传结果"
    assert holder["token"] == 7
    assert holder["result"].ok is True
    assert holder["result"].frame_count > 0


def test_layout_exposes_spectrum_interface() -> None:
    """播放布局必须对外提供频谱数据接口（供音画同步等模块调用）。"""
    from sopeek.ui.layout.preview.video_player_layout import VideoPlayerLayout

    assert isinstance(VideoPlayerLayout.spectrum, property)
    assert callable(VideoPlayerLayout.spectrum_frame_at)
    assert callable(VideoPlayerLayout._prepare_spectrum)
