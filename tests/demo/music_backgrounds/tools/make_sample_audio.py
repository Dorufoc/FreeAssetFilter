#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""生成演示用示例音频（纯 numpy 合成 + ffmpeg 编码 MP3）。

三首曲子全部由本脚本用加法合成生成，不含任何第三方素材，因此可自由分发：

1. ``01-neon-drive``    霓虹夜驰   120 BPM 合成器浪潮（强四拍底鼓，动态明显）
2. ``02-aurora-drift``  极光漫游    72 BPM 氛围铺底（柔和，适合极光/水墨类效果）
3. ``03-pixel-rush``    像素冲刺   150 BPM 芯片音乐（瞬态密集，适合像素/故障类效果）

用法::

    python tools/make_sample_audio.py                 # 生成到 assets/audio/
    python tools/make_sample_audio.py --keep-wav      # 同时保留中间 wav
    python tools/make_sample_audio.py --only 01       # 只生成文件名以 01 开头的曲目

生成后需要再执行 ``python tools/embed_audio.py`` 把 MP3 内嵌成 js/audio-data.js。

依赖：numpy（合成）、ffmpeg（需在 PATH 中，且带 libmp3lame 编码器）。
"""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import wave
from pathlib import Path
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

SR = 44100
ROOT = Path(__file__).resolve().parents[1]
AUDIO_DIR = ROOT / "assets" / "audio"


# ───────────────────────────── 基础合成 ─────────────────────────────


def midi_to_hz(midi: float) -> float:
    """MIDI 音高 → 频率（Hz）。"""
    return 440.0 * 2.0 ** ((midi - 69) / 12.0)


def osc(kind: str, freq: float, n: int, harmonics: int = 24, duty: float = 0.5) -> np.ndarray:
    """加法合成带限波形（按谐波数截断，避免混叠）。

    Args:
        kind: ``saw`` / ``square`` / ``tri`` / ``sine`` / ``pulse``
        freq: 基频（Hz）
        n: 采样点数
        harmonics: 最多叠加的谐波数
        duty: ``pulse`` 的占空比

    Returns:
        np.ndarray: 长度 n 的单声道波形，幅度约 ±1
    """
    t = np.arange(n) / SR
    k_max = int(max(1, min(harmonics, (SR / 2 - 200) // max(freq, 1.0))))
    if kind == "sine":
        return np.sin(2 * np.pi * freq * t)
    out = np.zeros(n)
    if kind == "saw":
        for k in range(1, k_max + 1):
            out += np.sin(2 * np.pi * freq * k * t) / k
        return out * (2 / np.pi)
    if kind == "square":
        for k in range(1, k_max + 1, 2):
            out += np.sin(2 * np.pi * freq * k * t) / k
        return out * (4 / np.pi)
    if kind == "tri":
        sign = 1.0
        for k in range(1, k_max + 1, 2):
            out += sign * np.sin(2 * np.pi * freq * k * t) / (k * k)
            sign = -sign
        return out * (8 / np.pi ** 2)
    if kind == "pulse":
        for k in range(1, k_max + 1):
            out += (2 / (k * np.pi)) * np.sin(np.pi * k * duty) * np.cos(2 * np.pi * freq * k * t)
        return out
    raise ValueError(f"未知波形：{kind}")


def adsr(n: int, attack: float, decay: float, sustain: float, release: float) -> np.ndarray:
    """ADSR 包络（时间单位为秒），长度 n。"""
    t = np.arange(n) / SR
    total = n / SR
    env = np.full(n, sustain, dtype=np.float64)
    if attack > 0:
        mask = t < attack
        env[mask] = t[mask] / attack
    decay_end = attack + decay
    if decay > 0:
        mask = (t >= attack) & (t < decay_end)
        env[mask] = 1.0 + (sustain - 1.0) * ((t[mask] - attack) / decay)
    rel_start = max(total - release, decay_end)
    if release > 0:
        mask = t >= rel_start
        env[mask] *= np.clip(1.0 - (t[mask] - rel_start) / release, 0.0, 1.0)
    return env


def lowpass(x: np.ndarray, cutoff: float, order: int = 3) -> np.ndarray:
    """FFT 域低通（Butterworth 幅频响应），支持单声道/立体声。"""
    spec = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(x.shape[0], 1 / SR)
    gain = 1.0 / np.sqrt(1.0 + (f / cutoff) ** (2 * order))
    return np.fft.irfft(spec * (gain[:, None] if x.ndim == 2 else gain), n=x.shape[0], axis=0)


def highpass(x: np.ndarray, cutoff: float, order: int = 2) -> np.ndarray:
    """FFT 域高通。"""
    spec = np.fft.rfft(x, axis=0)
    f = np.fft.rfftfreq(x.shape[0], 1 / SR)
    gain = 1.0 - 1.0 / np.sqrt(1.0 + (f / cutoff) ** (2 * order))
    return np.fft.irfft(spec * (gain[:, None] if x.ndim == 2 else gain), n=x.shape[0], axis=0)


class Bus:
    """立体声混音总线：按时间位置叠加单声道/立体声信号。"""

    def __init__(self, seconds: float) -> None:
        self.n = int(seconds * SR)
        self.buf = np.zeros((self.n, 2))

    def add(self, signal: np.ndarray, start: float, gain: float = 1.0, pan: float = 0.0) -> None:
        """在 start 秒处叠加信号；pan ∈ [-1, 1]，等功率声像。"""
        i0 = int(round(start * SR))
        if i0 >= self.n or i0 < 0:
            return
        sig = signal[: self.n - i0]
        if sig.ndim == 1:
            left = np.cos((pan + 1) * np.pi / 4)
            right = np.sin((pan + 1) * np.pi / 4)
            self.buf[i0 : i0 + len(sig), 0] += sig * gain * left
            self.buf[i0 : i0 + len(sig), 1] += sig * gain * right
        else:
            self.buf[i0 : i0 + len(sig)] += sig * gain

    def duck(self, times: Sequence[float], depth: float = 0.55, tau: float = 0.13) -> None:
        """侧链压缩：在每个节拍点把音量瞬间压低再恢复（让底鼓更突出）。"""
        t = np.arange(self.n) / SR
        env = np.ones(self.n)
        for start in times:
            i0 = int(start * SR)
            if i0 >= self.n:
                continue
            seg = t[i0:] - start
            env[i0:] = np.minimum(env[i0:], 1.0 - depth * np.exp(-seg / tau))
        self.buf *= env[:, None]


def delay(buf: np.ndarray, time: float, feedback: float = 0.4, mix: float = 0.3, taps: int = 5) -> np.ndarray:
    """乒乓延迟：每隔 time 秒叠加一次衰减的回声，左右声道交替。"""
    out = buf.copy()
    step = int(time * SR)
    for k in range(1, taps + 1):
        offset = k * step
        if offset >= len(buf):
            break
        gain = mix * feedback ** (k - 1)
        echo = buf[: len(buf) - offset] * gain
        if k % 2 == 1:
            echo = echo[:, ::-1]  # 奇数次回声左右互换
        out[offset:] += echo
    return out


def reverb(buf: np.ndarray, decay: float = 1.6, mix: float = 0.25, seed: int = 7) -> np.ndarray:
    """卷积混响：用指数衰减噪声作为脉冲响应。"""
    rng = np.random.default_rng(seed)
    n = int(decay * SR)
    t = np.arange(n) / SR
    ir = rng.standard_normal((n, 2)) * np.exp(-t * 6.9 / decay)[:, None]
    ir = lowpass(ir, 5500)
    ir /= np.sqrt((ir ** 2).sum(axis=0))
    size = 1 << (len(buf) + n - 2).bit_length()
    wet = np.zeros_like(buf)
    for ch in range(2):
        spec = np.fft.rfft(buf[:, ch], size) * np.fft.rfft(ir[:, ch], size)
        wet[:, ch] = np.fft.irfft(spec, size)[: len(buf)]
    return buf * (1 - mix) + wet * mix


def master(buf: np.ndarray, target_peak: float = 0.9, fade_in: float = 0.01, fade_out: float = 1.2) -> np.ndarray:
    """母带处理：去直流 → 归一化 → 软削波 → 定幅 → 首尾淡入淡出。"""
    buf = buf - buf.mean(axis=0)
    buf = buf / max(1e-9, np.abs(buf).max())
    buf = np.tanh(buf * 1.35)
    buf = buf / max(1e-9, np.abs(buf).max()) * target_peak
    n_in = int(fade_in * SR)
    n_out = int(fade_out * SR)
    buf[:n_in] *= np.linspace(0, 1, n_in)[:, None]
    buf[-n_out:] *= np.linspace(1, 0, n_out)[:, None]
    return buf


# ───────────────────────────── 打击乐 ─────────────────────────────


def kick(dur: float = 0.34, f_start: float = 150.0, f_end: float = 45.0) -> np.ndarray:
    """底鼓：正弦下扫 + 起音咔哒声。"""
    n = int(dur * SR)
    t = np.arange(n) / SR
    freq = f_end + (f_start - f_end) * np.exp(-t * 26.0)
    phase = 2 * np.pi * np.cumsum(freq) / SR
    body = np.sin(phase) * np.exp(-t * 8.5)
    click = np.exp(-t * 420.0) * 0.55
    return np.tanh((body + click) * 1.5)


def snare(dur: float = 0.24, rng: Optional[np.random.Generator] = None) -> np.ndarray:
    """军鼓：高通噪声 + 短促音高。"""
    rng = rng or np.random.default_rng(3)
    n = int(dur * SR)
    t = np.arange(n) / SR
    noise = highpass(rng.standard_normal(n), 1400)
    tone = np.sin(2 * np.pi * 185 * t) * np.exp(-t * 32)
    return noise * np.exp(-t * 21) * 0.75 + tone * 0.55


def hat(rng: np.random.Generator, open_: bool = False) -> np.ndarray:
    """踩镲：高通噪声短脉冲。"""
    dur = 0.26 if open_ else 0.05
    n = int(dur * SR)
    t = np.arange(n) / SR
    noise = highpass(rng.standard_normal(n), 7200)
    return noise * np.exp(-t * (16 if open_ else 95))


def crash(rng: np.random.Generator, dur: float = 1.6) -> np.ndarray:
    """镲片：长噪声衰减。"""
    n = int(dur * SR)
    t = np.arange(n) / SR
    noise = highpass(rng.standard_normal(n), 4200)
    return noise * np.exp(-t * 3.2)


# ───────────────────────────── 曲目 1：霓虹夜驰 ─────────────────────────────


def build_neon_drive() -> np.ndarray:
    """120 BPM 合成器浪潮，16 小节 ≈ 32 秒。"""
    bpm = 120.0
    beat = 60.0 / bpm
    bar = beat * 4
    bars = 16
    total = bars * bar + 1.6
    rng = np.random.default_rng(101)

    # 和弦：Am - F - C - G（每小节一个）
    chords = [
        {"bass": 45, "tones": [57, 60, 64]},
        {"bass": 41, "tones": [53, 57, 60]},
        {"bass": 36, "tones": [55, 60, 64]},
        {"bass": 43, "tones": [55, 59, 62]},
    ]

    drums = Bus(total)
    bass = Bus(total)
    pad = Bus(total)
    arp = Bus(total)
    lead = Bus(total)

    kick_times: List[float] = []
    for b in range(bars):
        t0 = b * bar
        chord = chords[b % 4]
        full = 4 <= b < 12 or b >= 14
        breakdown = 12 <= b < 14

        # 底鼓 / 军鼓 / 踩镲
        if full:
            for q in range(4):
                kick_times.append(t0 + q * beat)
                drums.add(kick(), t0 + q * beat, 0.95)
            for q in (1, 3):
                drums.add(snare(rng=rng), t0 + q * beat, 0.55)
        elif not breakdown:
            for q in (0, 2):
                kick_times.append(t0 + q * beat)
                drums.add(kick(), t0 + q * beat, 0.6)
        for e in range(8):
            gain = 0.22 if e % 2 == 0 else 0.34
            if breakdown:
                gain *= 0.5
            drums.add(hat(rng), t0 + e * beat / 2, gain, pan=0.25)
        if full:
            drums.add(hat(rng, open_=True), t0 + 3.5 * beat, 0.26, pan=-0.2)

        # 贝斯：八分音符，根音 + 八度跳进
        pattern = [0, 0, 12, 0, 0, 0, 12, 7]
        for e, semis in enumerate(pattern):
            n = int(beat / 2 * 0.92 * SR)
            sig = osc("saw", midi_to_hz(chord["bass"] + semis), n, harmonics=10)
            sig *= adsr(n, 0.004, 0.08, 0.6, 0.05)
            bass.add(sig, t0 + e * beat / 2, 0.5 if not breakdown else 0.3)

        # 铺底：三和弦 × 两个失谐锯齿
        for tone in chord["tones"]:
            for detune in (-0.07, 0.07):
                n = int((bar + 0.3) * SR)
                freq = midi_to_hz(tone + detune)
                sig = osc("saw", freq, n, harmonics=14)
                sig *= adsr(n, 0.35, 0.3, 0.75, 0.5)
                pad.add(sig, t0, 0.16, pan=0.6 * np.sign(detune))

        # 琶音：十六分音符
        tones = chord["tones"]
        seq = [tones[0], tones[1], tones[2], tones[0] + 12, tones[2], tones[1],
               tones[0], tones[1], tones[2], tones[0] + 12, tones[1] + 12, tones[2],
               tones[1], tones[0], tones[1], tones[2]]
        for s, note in enumerate(seq):
            n = int(0.2 * SR)
            freq = midi_to_hz(note + 12)
            sig = 0.6 * osc("saw", freq, n, harmonics=12) + 0.4 * osc("square", freq, n, harmonics=10)
            sig *= adsr(n, 0.003, 0.11, 0.12, 0.06)
            arp.add(sig, t0 + s * beat / 4, 0.2, pan=0.45 if s % 2 else -0.45)

    # 主旋律：第 9~12、15~16 小节
    melody = [
        (8, 0.0, 1.5, 76), (8, 1.5, 0.5, 74), (8, 2.0, 1.0, 72), (8, 3.0, 1.0, 69),
        (9, 0.0, 1.5, 72), (9, 1.5, 0.5, 74), (9, 2.0, 2.0, 77),
        (10, 0.0, 1.5, 76), (10, 1.5, 0.5, 79), (10, 2.0, 1.0, 76), (10, 3.0, 1.0, 72),
        (11, 0.0, 1.0, 74), (11, 1.0, 1.0, 71), (11, 2.0, 2.0, 74),
        (14, 0.0, 1.0, 76), (14, 1.0, 1.0, 79), (14, 2.0, 1.0, 81), (14, 3.0, 1.0, 79),
        (15, 0.0, 2.0, 83), (15, 2.0, 2.0, 79),
    ]
    for b, beat_pos, dur_beats, note in melody:
        dur = dur_beats * beat
        n = int((dur + 0.2) * SR)
        t = np.arange(n) / SR
        vibrato = 1.0 + 0.004 * np.sin(2 * np.pi * 5.5 * t)
        freq = midi_to_hz(note) * vibrato
        phase = 2 * np.pi * np.cumsum(freq) / SR
        sig = np.zeros(n)
        for k in range(1, 9):
            sig += np.sin(k * phase) / k
        sig *= adsr(n, 0.02, 0.18, 0.7, 0.22)
        lead.add(sig, b * bar + beat_pos * beat, 0.2, pan=0.1)

    # 镲片：进入主段与最后一段时各一次
    drums.add(crash(rng), 4 * bar, 0.3, pan=-0.3)
    drums.add(crash(rng), 14 * bar, 0.3, pan=0.3)

    bass.buf = lowpass(bass.buf, 950)
    pad.buf = lowpass(pad.buf, 2300)
    arp.buf = lowpass(arp.buf, 5200)
    bass.duck(kick_times, depth=0.6, tau=0.12)
    pad.duck(kick_times, depth=0.4, tau=0.16)

    arp.buf = delay(arp.buf, beat * 0.75, feedback=0.45, mix=0.32)
    lead.buf = delay(lead.buf, beat * 0.75, feedback=0.4, mix=0.28)

    mix = drums.buf + bass.buf + pad.buf + arp.buf + lead.buf
    mix = reverb(mix, decay=1.5, mix=0.16, seed=11)
    return master(mix)


# ───────────────────────────── 曲目 2：极光漫游 ─────────────────────────────


def build_aurora_drift() -> np.ndarray:
    """72 BPM 氛围曲，12 小节 ≈ 40 秒。"""
    bpm = 72.0
    beat = 60.0 / bpm
    bar = beat * 4
    bars = 12
    total = bars * bar + 2.5
    rng = np.random.default_rng(202)

    chords = [
        {"bass": 36, "tones": [48, 52, 55, 59]},  # Cmaj7
        {"bass": 33, "tones": [45, 48, 52, 55]},  # Am7
        {"bass": 29, "tones": [41, 45, 48, 52]},  # Fmaj7
        {"bass": 31, "tones": [43, 47, 50, 52]},  # G6
        {"bass": 36, "tones": [48, 52, 55, 59]},
        {"bass": 33, "tones": [45, 48, 52, 55]},
    ]
    scale = [60, 62, 64, 67, 69, 72, 74, 76, 79, 81]

    pad = Bus(total)
    sub = Bus(total)
    pluck = Bus(total)
    sparkle = Bus(total)
    drums = Bus(total)

    for index, chord in enumerate(chords):
        t0 = index * 2 * bar
        dur = 2 * bar + 1.2
        n = int(dur * SR)
        for tone in chord["tones"]:
            for detune in (-0.09, 0.0, 0.09):
                freq = midi_to_hz(tone + detune)
                sig = osc("saw", freq, n, harmonics=10)
                sig *= adsr(n, 1.4, 0.6, 0.85, 1.6)
                pad.add(sig, t0, 0.085, pan=float(np.clip(detune * 6, -0.8, 0.8)))

        n_sub = int((2 * bar + 0.4) * SR)
        sig = osc("sine", midi_to_hz(chord["bass"] + 12), n_sub)
        sig *= adsr(n_sub, 0.9, 0.4, 0.8, 1.2)
        sub.add(sig, t0, 0.42)

    # 拨弦：每拍按概率触发，五声音阶随机音高
    for b in range(bars):
        for q in range(4):
            t0 = b * bar + q * beat
            probability = 0.35 + 0.4 * np.sin(np.pi * b / bars) ** 2
            if rng.random() > probability:
                continue
            note = scale[int(rng.integers(0, len(scale)))]
            n = int(1.3 * SR)
            freq = midi_to_hz(note)
            sig = 0.7 * osc("tri", freq, n, harmonics=8) + 0.3 * osc("sine", freq * 2, n)
            sig *= adsr(n, 0.004, 0.55, 0.0, 0.6)
            pluck.add(sig, t0, 0.2, pan=float(rng.uniform(-0.7, 0.7)))

    # 高音点缀：最后 4 小节
    for b in range(8, bars):
        for s in range(16):
            if rng.random() > 0.18:
                continue
            note = [84, 88, 91, 93][int(rng.integers(0, 4))]
            n = int(0.9 * SR)
            sig = osc("sine", midi_to_hz(note), n) * adsr(n, 0.002, 0.3, 0.0, 0.5)
            sparkle.add(sig, b * bar + s * beat / 4, 0.09, pan=float(rng.uniform(-0.9, 0.9)))

    # 轻底鼓与沙锤：第 5 小节起
    for b in range(4, bars):
        for q in (0, 2):
            drums.add(kick(0.4, 120.0, 42.0), b * bar + q * beat, 0.42)
        for e in range(8):
            drums.add(hat(rng), b * bar + e * beat / 2, 0.07 if e % 2 else 0.045, pan=0.3)

    pad.buf = lowpass(pad.buf, 1900)
    pluck.buf = delay(pluck.buf, beat * 0.75, feedback=0.5, mix=0.38, taps=6)
    mix = pad.buf + sub.buf + pluck.buf + sparkle.buf + drums.buf
    mix = reverb(mix, decay=2.8, mix=0.32, seed=23)
    return master(mix, fade_in=0.6, fade_out=2.2)


# ───────────────────────────── 曲目 3：像素冲刺 ─────────────────────────────


def build_pixel_rush() -> np.ndarray:
    """150 BPM 芯片音乐，16 小节 ≈ 26 秒。"""
    bpm = 150.0
    beat = 60.0 / bpm
    bar = beat * 4
    bars = 16
    total = bars * bar + 1.4
    rng = np.random.default_rng(303)

    chords = [
        {"bass": 48, "tones": [60, 64, 67]},  # C
        {"bass": 43, "tones": [59, 62, 67]},  # G
        {"bass": 45, "tones": [60, 64, 69]},  # Am
        {"bass": 41, "tones": [60, 65, 69]},  # F
    ]

    drums = Bus(total)
    bass = Bus(total)
    arp = Bus(total)
    lead = Bus(total)

    for b in range(bars):
        t0 = b * bar
        chord = chords[b % 4]
        full = b >= 4

        if full:
            for q in (0, 2):
                drums.add(kick(0.22, 180.0, 55.0), t0 + q * beat, 0.85)
            drums.add(kick(0.18, 180.0, 55.0), t0 + 2.5 * beat, 0.55)
            for q in (1, 3):
                drums.add(snare(0.16, rng=rng), t0 + q * beat, 0.42)
        for e in range(8):
            drums.add(hat(rng), t0 + e * beat / 2, 0.2 if e % 2 else 0.13, pan=0.2)

        # 三角波贝斯：八分音符
        pattern = [0, 0, 7, 0, 12, 0, 7, 0]
        for e, semis in enumerate(pattern):
            n = int(beat / 2 * 0.85 * SR)
            sig = osc("tri", midi_to_hz(chord["bass"] + semis), n, harmonics=6)
            sig *= adsr(n, 0.002, 0.05, 0.7, 0.03)
            bass.add(sig, t0 + e * beat / 2, 0.5)

        # 方波琶音：十六分音符，25% 占空比
        tones = chord["tones"]
        seq = [tones[0], tones[2], tones[1] + 12, tones[2], tones[0] + 12, tones[2],
               tones[1] + 12, tones[2], tones[0], tones[2], tones[1] + 12, tones[2],
               tones[0] + 12, tones[2], tones[1] + 12, tones[0] + 24]
        for s, note in enumerate(seq):
            n = int(0.11 * SR)
            sig = osc("pulse", midi_to_hz(note + 12), n, harmonics=14, duty=0.25)
            sig *= adsr(n, 0.002, 0.05, 0.35, 0.03)
            arp.add(sig, t0 + s * beat / 4, 0.16, pan=0.35 if s % 2 else -0.35)

    melody = [
        (8, 0.0, 1.0, 79), (8, 1.0, 0.5, 76), (8, 1.5, 0.5, 79), (8, 2.0, 1.0, 84), (8, 3.0, 1.0, 83),
        (9, 0.0, 1.5, 79), (9, 1.5, 0.5, 74), (9, 2.0, 2.0, 79),
        (10, 0.0, 1.0, 81), (10, 1.0, 0.5, 76), (10, 1.5, 0.5, 81), (10, 2.0, 1.0, 88), (10, 3.0, 1.0, 86),
        (11, 0.0, 1.0, 84), (11, 1.0, 1.0, 81), (11, 2.0, 2.0, 84),
        (12, 0.0, 0.5, 84), (12, 0.5, 0.5, 86), (12, 1.0, 0.5, 88), (12, 1.5, 0.5, 86),
        (12, 2.0, 1.0, 84), (12, 3.0, 1.0, 79),
        (13, 0.0, 1.0, 83), (13, 1.0, 1.0, 79), (13, 2.0, 2.0, 74),
        (14, 0.0, 1.0, 81), (14, 1.0, 1.0, 84), (14, 2.0, 1.0, 88), (14, 3.0, 1.0, 93),
        (15, 0.0, 2.0, 89), (15, 2.0, 2.0, 84),
    ]
    for b, beat_pos, dur_beats, note in melody:
        dur = dur_beats * beat
        n = int((dur + 0.06) * SR)
        sig = osc("pulse", midi_to_hz(note), n, harmonics=16, duty=0.5)
        sig *= adsr(n, 0.002, 0.06, 0.6, 0.05)
        lead.add(sig, b * bar + beat_pos * beat, 0.2, pan=0.0)

    arp.buf = delay(arp.buf, beat * 0.75, feedback=0.35, mix=0.2, taps=3)
    mix = drums.buf + bass.buf + arp.buf + lead.buf
    mix = reverb(mix, decay=0.7, mix=0.1, seed=37)
    return master(mix, fade_out=0.9)


# ───────────────────────────── 输出 ─────────────────────────────

TRACKS: List[Dict[str, object]] = [
    {
        "file": "01-neon-drive.mp3",
        "id": "neon-drive",
        "title": "霓虹夜驰",
        "artist": "Sopeek Demo Synth · 120 BPM",
        "build": build_neon_drive,
    },
    {
        "file": "02-aurora-drift.mp3",
        "id": "aurora-drift",
        "title": "极光漫游",
        "artist": "Sopeek Demo Synth · 72 BPM",
        "build": build_aurora_drift,
    },
    {
        "file": "03-pixel-rush.mp3",
        "id": "pixel-rush",
        "title": "像素冲刺",
        "artist": "Sopeek Demo Synth · 150 BPM",
        "build": build_pixel_rush,
    },
]


def write_wav(path: Path, samples: np.ndarray) -> None:
    """把 [-1, 1] 的立体声浮点数组写成 16 位 WAV。"""
    pcm = (np.clip(samples, -1.0, 1.0) * 32767.0).astype("<i2")
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(2)
        handle.setsampwidth(2)
        handle.setframerate(SR)
        handle.writeframes(pcm.tobytes())


def encode_mp3(ffmpeg: str, wav_path: Path, mp3_path: Path, bitrate: str = "112k") -> None:
    """用 ffmpeg 把 WAV 编码成 MP3。"""
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel",
        "error",
        "-y",
        "-i",
        str(wav_path),
        "-codec:a",
        "libmp3lame",
        "-b:a",
        bitrate,
        "-ar",
        str(SR),
        "-ac",
        "2",
        str(mp3_path),
    ]
    subprocess.run(cmd, check=True)


def main() -> int:
    parser = argparse.ArgumentParser(description="生成演示用示例音频")
    parser.add_argument("--keep-wav", action="store_true", help="保留中间 WAV 文件")
    parser.add_argument("--only", default="", help="只生成文件名以该前缀开头的曲目（如 01）")
    args = parser.parse_args()

    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        print("未找到 ffmpeg，请先安装并加入 PATH（需带 libmp3lame 编码器）", file=sys.stderr)
        return 1

    AUDIO_DIR.mkdir(parents=True, exist_ok=True)
    meta_path = AUDIO_DIR / "tracks.json"
    meta: Dict[str, Dict[str, str]] = {}
    if meta_path.exists():
        try:
            meta = json.loads(meta_path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError):
            meta = {}

    selected = [t for t in TRACKS if not args.only or str(t["file"]).startswith(args.only)]
    if not selected:
        print(f"没有文件名以 {args.only!r} 开头的曲目", file=sys.stderr)
        return 1

    with tempfile.TemporaryDirectory(prefix="musicviz-audio-") as tmp:
        for track in selected:
            name = str(track["file"])
            print(f"合成 {name} …", flush=True)
            samples = track["build"]()  # type: ignore[operator]
            wav_path = Path(tmp) / (Path(name).stem + ".wav")
            write_wav(wav_path, samples)
            mp3_path = AUDIO_DIR / name
            encode_mp3(ffmpeg, wav_path, mp3_path)
            if args.keep_wav:
                shutil.copy2(wav_path, AUDIO_DIR / wav_path.name)
            meta[name] = {
                "id": str(track["id"]),
                "title": str(track["title"]),
                "artist": str(track["artist"]),
            }
            duration = len(samples) / SR
            size_kb = mp3_path.stat().st_size / 1024
            print(f"  → {mp3_path.relative_to(ROOT)}  {duration:.1f}s  {size_kb:.0f} KB")

    meta_path.write_text(
        json.dumps(meta, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(f"已更新 {meta_path.relative_to(ROOT)}；下一步执行：python tools/embed_audio.py")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
