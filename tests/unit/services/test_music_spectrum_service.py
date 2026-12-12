"""音乐频谱服务：哈希唯一性/准确性、首次生成、缓存读取、哈希匹配与异常降级。"""

from __future__ import annotations

import hashlib
import json
import threading
import wave
from pathlib import Path

import numpy as np
import pytest

from sopeek._paths import native_bin_dir
from sopeek.services.music_spectrum_service import (
    BAND_COUNT,
    CACHE_VERSION,
    FRAME_RATE,
    MAX_FREQ_HZ,
    MIN_FREQ_HZ,
    MusicSpectrumService,
    SpectrumResult,
    compute_file_hash,
)

pytestmark = pytest.mark.unit


# ── 夹具 ─────────────────────────────────────────────────────────────


def _write_wav(
    path: Path,
    *,
    seconds: float = 2.0,
    freq: float = 1000.0,
    sample_rate: int = 22050,
    amplitude: float = 0.6,
) -> Path:
    """合成一个单声道 16bit 正弦 WAV（纯 Python，不依赖外部工具）。"""
    t = np.arange(int(sample_rate * seconds)) / sample_rate
    samples = (np.sin(2 * np.pi * freq * t) * amplitude * 32767).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(sample_rate)
        handle.writeframes(samples.tobytes())
    return path


def _mpv_available() -> bool:
    """离线解码依赖捆绑的 libmpv-2.dll。"""
    return (native_bin_dir() / "libmpv-2.dll").is_file()


requires_mpv = pytest.mark.skipif(
    not _mpv_available(), reason="缺少 libmpv-2.dll，无法离线解码"
)


@pytest.fixture()
def service(tmp_path: Path) -> MusicSpectrumService:
    """隔离缓存目录的服务实例。"""
    instance = MusicSpectrumService(str(tmp_path / "spectrum"))
    instance.initialize()
    return instance


@pytest.fixture()
def tone(tmp_path: Path) -> Path:
    """1 kHz 正弦音频夹具。"""
    return _write_wav(tmp_path / "tone.wav")


# ── 文件哈希：唯一性与准确性 ─────────────────────────────────────────


def test_hash_matches_sha256_of_content(tmp_path: Path) -> None:
    target = tmp_path / "a.bin"
    payload = b"sopeek-spectrum-payload" * 1024
    target.write_bytes(payload)

    assert compute_file_hash(str(target)) == hashlib.sha256(payload).hexdigest()


def test_hash_known_vectors(tmp_path: Path) -> None:
    empty = tmp_path / "empty.bin"
    empty.write_bytes(b"")
    assert compute_file_hash(str(empty)) == hashlib.sha256(b"").hexdigest()

    abc = tmp_path / "abc.bin"
    abc.write_bytes(b"abc")
    assert compute_file_hash(str(abc)) == hashlib.sha256(b"abc").hexdigest()


def test_hash_is_64_hex_chars(tone: Path) -> None:
    digest = compute_file_hash(str(tone))
    assert len(digest) == 64
    assert all(char in "0123456789abcdef" for char in digest)


def test_hash_is_chunk_size_independent(tmp_path: Path) -> None:
    target = tmp_path / "big.bin"
    payload = bytes(range(256)) * 8192  # 2 MB，跨多个读取块
    target.write_bytes(payload)

    assert compute_file_hash(str(target), chunk_size=1024) == hashlib.sha256(
        payload
    ).hexdigest()


def test_hash_differs_for_different_content(tmp_path: Path) -> None:
    first = tmp_path / "a.bin"
    second = tmp_path / "b.bin"
    first.write_bytes(b"content-a")
    second.write_bytes(b"content-b")

    assert compute_file_hash(str(first)) != compute_file_hash(str(second))


def test_hash_identical_for_identical_content_in_different_paths(
    tmp_path: Path,
) -> None:
    payload = b"same-audio-bytes"
    first = tmp_path / "dir1" / "a.bin"
    second = tmp_path / "dir2" / "renamed.bin"
    first.parent.mkdir()
    second.parent.mkdir()
    first.write_bytes(payload)
    second.write_bytes(payload)

    assert compute_file_hash(str(first)) == compute_file_hash(str(second))


def test_hash_missing_file_raises(tmp_path: Path) -> None:
    with pytest.raises(OSError):
        compute_file_hash(str(tmp_path / "nope.bin"))


# ── 首次播放：生成并落盘 ─────────────────────────────────────────────


@requires_mpv
def test_first_prepare_generates_and_writes_cache(
    service: MusicSpectrumService, tone: Path
) -> None:
    result = service.prepare(str(tone))

    assert result.ok is True
    assert result.source == "generated"
    assert result.band_count == BAND_COUNT
    assert result.frame_rate == pytest.approx(FRAME_RATE)
    assert result.frame_count > 0
    assert result.duration > 0.0
    assert result.error == ""
    assert result.bands is not None
    assert result.bands.shape == (result.frame_count, BAND_COUNT)
    assert result.bands.dtype == np.float16

    npy_path, meta_path = service.cache_entry(result.file_hash)
    assert npy_path.is_file()
    assert meta_path.is_file()
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    assert meta["version"] == CACHE_VERSION
    assert meta["frame_count"] == result.frame_count
    assert meta["band_count"] == BAND_COUNT


@requires_mpv
def test_generated_values_are_normalized(service: MusicSpectrumService, tone: Path) -> None:
    result = service.prepare(str(tone))
    values = np.asarray(result.bands, dtype=np.float32)

    assert values.min() >= 0.0
    assert values.max() <= 1.0


@requires_mpv
def test_tone_energy_lands_in_expected_band(
    service: MusicSpectrumService, tone: Path
) -> None:
    """1 kHz 正弦的能量应集中在其所在的对数频带附近。"""
    result = service.prepare(str(tone))
    frame = result.frame_at(1.0)
    assert frame is not None

    expected = _expected_band(1000.0)
    peak = int(np.argmax(frame))
    assert abs(peak - expected) <= 2
    assert frame[peak] > 0.5


def _expected_band(freq: float) -> int:
    """按服务的对数频带划分计算频率所属频带索引。"""
    ratio = (MAX_FREQ_HZ / MIN_FREQ_HZ) ** (1.0 / BAND_COUNT)
    return int(np.floor(np.log(freq / MIN_FREQ_HZ) / np.log(ratio)))


@requires_mpv
def test_silence_produces_low_energy(
    service: MusicSpectrumService, tmp_path: Path
) -> None:
    silent = _write_wav(tmp_path / "silent.wav", amplitude=0.0)
    result = service.prepare(str(silent))

    assert result.ok is True
    assert float(np.asarray(result.bands).max()) < 0.2


# ── 非首次播放：命中缓存 ─────────────────────────────────────────────


@requires_mpv
def test_second_prepare_reads_cache_without_regenerating(
    service: MusicSpectrumService, tone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = service.prepare(str(tone))
    assert first.source == "generated"

    def _forbidden(*_args, **_kwargs):
        raise AssertionError("命中缓存时不应重新解码生成")

    monkeypatch.setattr(service, "_generate_bands", _forbidden)
    second = service.prepare(str(tone))

    assert second.ok is True
    assert second.source == "cache"
    assert second.file_hash == first.file_hash
    assert second.frame_count == first.frame_count


@requires_mpv
def test_cache_content_equals_generated_content(
    service: MusicSpectrumService, tone: Path
) -> None:
    first = service.prepare(str(tone))
    cached = service.prepare(str(tone))

    assert np.array_equal(
        np.asarray(first.bands), np.asarray(cached.bands)
    )


@requires_mpv
def test_cached_result_is_memory_mapped(
    service: MusicSpectrumService, tone: Path
) -> None:
    service.prepare(str(tone))
    cached = service.prepare(str(tone))

    assert isinstance(cached.bands, np.memmap)


@requires_mpv
def test_force_regenerates_and_overwrites(
    service: MusicSpectrumService, tone: Path
) -> None:
    service.prepare(str(tone))
    forced = service.prepare(str(tone), force=True)

    assert forced.source == "generated"
    assert service.prepare(str(tone)).source == "cache"


@requires_mpv
def test_cache_survives_new_service_instance(
    service: MusicSpectrumService, tone: Path, tmp_path: Path
) -> None:
    """模拟应用重启：缓存按哈希落盘，新实例直接命中。"""
    first = service.prepare(str(tone))

    reopened = MusicSpectrumService(str(tmp_path / "spectrum"))
    reopened.initialize()
    second = reopened.prepare(str(tone))

    assert second.source == "cache"
    assert second.file_hash == first.file_hash


# ── 哈希匹配正确性 ───────────────────────────────────────────────────


@requires_mpv
def test_same_content_in_different_paths_shares_one_cache_entry(
    service: MusicSpectrumService, tmp_path: Path
) -> None:
    source = _write_wav(tmp_path / "a.wav")
    copy = tmp_path / "copy" / "b.wav"
    copy.parent.mkdir()
    copy.write_bytes(source.read_bytes())

    first = service.prepare(str(source))
    second = service.prepare(str(copy))

    assert first.file_hash == second.file_hash
    assert second.source == "cache"
    assert len(list(service.cache_dir.glob("*.npy"))) == 1


@requires_mpv
def test_modified_content_gets_new_hash_and_new_cache_entry(
    service: MusicSpectrumService, tmp_path: Path
) -> None:
    target = _write_wav(tmp_path / "a.wav", freq=440.0)
    first = service.prepare(str(target))

    _write_wav(target, freq=880.0)
    second = service.prepare(str(target))

    assert second.file_hash != first.file_hash
    assert second.source == "generated"
    assert len(list(service.cache_dir.glob("*.npy"))) == 2


def test_is_cached_and_remove_cached(service: MusicSpectrumService) -> None:
    digest = "0" * 64
    assert service.is_cached(digest) is False

    npy_path, meta_path = service.cache_entry(digest)
    npy_path.write_bytes(b"x")
    meta_path.write_text("{}", encoding="utf-8")
    assert service.is_cached(digest) is True

    assert service.remove_cached(digest) is True
    assert service.is_cached(digest) is False
    assert service.remove_cached(digest) is False


def test_load_cached_returns_none_for_unknown_hash(service: MusicSpectrumService) -> None:
    assert service.load_cached("f" * 64) is None
    assert service.load_cached("") is None


# ── 异常与降级 ───────────────────────────────────────────────────────


def test_missing_file_degrades(service: MusicSpectrumService, tmp_path: Path) -> None:
    result = service.prepare(str(tmp_path / "nope.mp3"))

    assert result.ok is False
    assert result.source == "none"
    assert result.bands is None
    assert result.error
    assert result.frame_at(1.0) is None


def test_empty_path_degrades(service: MusicSpectrumService) -> None:
    assert service.prepare("").ok is False


@requires_mpv
def test_non_audio_file_degrades_without_cache(
    service: MusicSpectrumService, tmp_path: Path
) -> None:
    broken = tmp_path / "not-audio.mp3"
    broken.write_bytes(b"this is definitely not audio data" * 64)

    result = service.prepare(str(broken))

    assert result.ok is False
    assert result.error
    assert list(service.cache_dir.glob("*.npy")) == []


def test_cancelled_before_start_degrades(
    service: MusicSpectrumService, tone: Path
) -> None:
    cancel = threading.Event()
    cancel.set()

    result = service.prepare(str(tone), cancel_event=cancel)

    assert result.ok is False
    assert "取消" in result.error
    assert not service.is_cached(result.file_hash or "x")


@requires_mpv
def test_corrupt_data_file_falls_back_to_regenerate(
    service: MusicSpectrumService, tone: Path
) -> None:
    first = service.prepare(str(tone))
    npy_path, _meta_path = service.cache_entry(first.file_hash)
    npy_path.write_bytes(b"corrupted-not-an-npy")

    second = service.prepare(str(tone))

    assert second.ok is True
    assert second.source == "generated"


@requires_mpv
def test_corrupt_meta_file_falls_back_to_regenerate(
    service: MusicSpectrumService, tone: Path
) -> None:
    first = service.prepare(str(tone))
    _npy_path, meta_path = service.cache_entry(first.file_hash)
    meta_path.write_text("{broken json", encoding="utf-8")

    second = service.prepare(str(tone))

    assert second.ok is True
    assert second.source == "generated"


@requires_mpv
def test_meta_version_mismatch_falls_back_to_regenerate(
    service: MusicSpectrumService, tone: Path
) -> None:
    first = service.prepare(str(tone))
    _npy_path, meta_path = service.cache_entry(first.file_hash)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["version"] = CACHE_VERSION + 1
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    second = service.prepare(str(tone))

    assert second.source == "generated"


@requires_mpv
def test_meta_shape_mismatch_falls_back_to_regenerate(
    service: MusicSpectrumService, tone: Path
) -> None:
    first = service.prepare(str(tone))
    _npy_path, meta_path = service.cache_entry(first.file_hash)
    meta = json.loads(meta_path.read_text(encoding="utf-8"))
    meta["frame_count"] = first.frame_count + 5
    meta_path.write_text(json.dumps(meta), encoding="utf-8")

    second = service.prepare(str(tone))

    assert second.source == "generated"


@requires_mpv
def test_partial_cache_without_meta_falls_back(
    service: MusicSpectrumService, tone: Path
) -> None:
    first = service.prepare(str(tone))
    _npy_path, meta_path = service.cache_entry(first.file_hash)
    meta_path.unlink()

    second = service.prepare(str(tone))

    assert second.source == "generated"


def test_uninitialized_service_prepare_degrades(tmp_path: Path) -> None:
    instance = MusicSpectrumService(str(tmp_path / "spectrum"))
    result = instance.prepare(str(tmp_path / "nope.mp3"))

    assert result.ok is False


# ── 标准化返回与取帧 ─────────────────────────────────────────────────


def test_result_to_dict_contract() -> None:
    result = SpectrumResult(ok=True, file_hash="a" * 64, source="cache")
    payload = result.to_dict()

    assert set(payload) == {
        "ok",
        "file_hash",
        "source",
        "frame_rate",
        "band_count",
        "frame_count",
        "duration",
        "error",
    }
    assert payload["ok"] is True
    assert payload["source"] == "cache"


@requires_mpv
def test_frame_at_returns_float32_band_vector(
    service: MusicSpectrumService, tone: Path
) -> None:
    result = service.prepare(str(tone))
    frame = result.frame_at(0.5)

    assert frame is not None
    assert frame.shape == (BAND_COUNT,)
    assert frame.dtype == np.float32


@requires_mpv
def test_frame_at_clamps_out_of_range_positions(
    service: MusicSpectrumService, tone: Path
) -> None:
    result = service.prepare(str(tone))

    assert np.array_equal(result.frame_at(-5.0), result.frame_at(0.0))
    assert np.array_equal(
        result.frame_at(result.duration + 99.0),
        result.frame_at(result.duration),
    )


@requires_mpv
def test_frame_at_invalid_position_returns_none(
    service: MusicSpectrumService, tone: Path
) -> None:
    result = service.prepare(str(tone))

    assert result.frame_at("abc") is None  # type: ignore[arg-type]


@requires_mpv
def test_release_is_idempotent_and_frees_bands(
    service: MusicSpectrumService, tone: Path
) -> None:
    result = service.prepare(str(tone))
    result.release()
    result.release()

    assert result.bands is None
    assert result.frame_at(0.0) is None


@requires_mpv
def test_release_closes_mmap_of_cached_result(
    service: MusicSpectrumService, tone: Path
) -> None:
    service.prepare(str(tone))
    cached = service.prepare(str(tone))
    assert isinstance(cached.bands, np.memmap)

    cached.release()

    assert cached.bands is None
