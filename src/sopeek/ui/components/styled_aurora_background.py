"""Styled aurora spectrum background component for audio preview mode.

Sopeek - 多功能文件预览与管理工具
Copyright (c) 2026 Dorufoc <dorofoc@outlook.com>

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.
"""

from __future__ import annotations

import logging
import math
import os
import time
import weakref
from collections.abc import Callable
from typing import Any, ClassVar

import numpy as np
from PySide6.QtCore import QRect, QTimer, Qt
from PySide6.QtGui import (
    QColor,
    QPainter,
    QPaintEvent,
    QPixmap,
    QResizeEvent,
    QShowEvent,
)
from PySide6.QtWidgets import QWidget

from components._styled_aurora_cpu import render_aurora_static_frame
from components._styled_fluid_math import ease_in_out_cubic, hsv_shift, mix_rgb, wrap_phase
from components.styled_fluid_background import _FadeInScrim
from sopeek.core.managers.heartbeat_manager import HeartbeatManager
from sopeek.ui.theme import tm

logger = logging.getLogger(__name__)

_GPU_READY_TIMEOUT_S = 2.0

try:
    from components._styled_aurora_gpu import _AuroraGPUShaderWidget
except ImportError:  # pragma: no cover
    _AuroraGPUShaderWidget = None  # type: ignore[misc,assignment]


class _SpectrumSmoother:
    """将 64 频段实时频谱平滑聚合为 16 频段轮廓 + 4 维音乐能量指标。

    采用帧率无关的指数平滑（非对称上升/回落速率），保证 60/120/240Hz 下
    视觉动态完全一致，既对节拍与旋律敏感又绝不生硬闪烁。
    """

    BINS = 16

    def __init__(self) -> None:
        self._bins = np.zeros(self.BINS, dtype=np.float32)
        self._bass: float = 0.0
        self._mid: float = 0.0
        self._treble: float = 0.0
        self._pulse: float = 0.0
        self._energy_ema: float = 0.0
        self._activity: float = 0.0

    def reset(self) -> None:
        """清空平滑状态（切歌或卸载时可按需调用）。"""
        self._bins.fill(0.0)
        self._bass = 0.0
        self._mid = 0.0
        self._treble = 0.0
        self._pulse = 0.0
        self._energy_ema = 0.0
        self._activity = 0.0

    @staticmethod
    def _exp_lerp(current: float, target: float, rate: float, dt: float) -> float:
        alpha = 1.0 - math.exp(-max(0.0, rate) * max(0.0, dt))
        return current + (target - current) * alpha

    @classmethod
    def downsample_64_to_16(cls, frame: np.ndarray) -> np.ndarray:
        """把任意长度频谱帧感知聚合为 16 频段并压缩底噪。"""
        arr = np.asarray(frame, dtype=np.float32).ravel()
        if arr.size == 0:
            return np.zeros(cls.BINS, dtype=np.float32)
        if arr.size == 64:
            grouped = arr.reshape(cls.BINS, 4)
            raw = 0.65 * grouped.mean(axis=1) + 0.35 * grouped.max(axis=1)
        elif arr.size == cls.BINS:
            raw = arr
        else:
            x_old = np.linspace(0.0, 1.0, arr.size, dtype=np.float32)
            x_new = np.linspace(0.0, 1.0, cls.BINS, dtype=np.float32)
            raw = np.interp(x_new, x_old, arr).astype(np.float32)
        # 去掉 -80dB 附近的微弱底噪并微调感知曲线，让乐句起伏更舒展
        shaped = np.clip((raw - 0.14) / 0.78, 0.0, 1.0)
        return np.power(shaped, 1.25).astype(np.float32)

    def update(
        self, frame: np.ndarray | None, dt: float
    ) -> tuple[list[float], tuple[float, float, float, float], float]:
        """推进一帧平滑频谱状态。

        Args:
            frame: 当前播放位置的频谱帧（通常为 ``[64]`` float32）；
                暂停或频谱未就绪时传 ``None``，所有指标平滑回落到 0。
            dt: 距离上一帧的实际秒数。

        Returns:
            ``(16 频段列表, (bass, mid, treble, pulse), activity)``。
        """
        dt = max(0.0, min(0.25, float(dt)))
        if frame is None:
            decay = 1.0 - math.exp(-3.4 * dt)
            self._bins *= (1.0 - decay)
            self._bass *= (1.0 - decay)
            self._mid *= (1.0 - decay)
            self._treble *= (1.0 - decay)
            self._pulse = self._exp_lerp(self._pulse, 0.0, 3.8, dt)
            self._energy_ema = self._exp_lerp(self._energy_ema, 0.0, 2.0, dt)
            self._activity = self._exp_lerp(self._activity, 0.0, 3.0, dt)
            return (
                self._bins.tolist(),
                (self._bass, self._mid, self._treble, self._pulse),
                self._activity,
            )

        target_bins = self.downsample_64_to_16(frame)
        atk = 1.0 - math.exp(-15.0 * dt)
        rel = 1.0 - math.exp(-4.8 * dt)
        alpha = np.where(target_bins > self._bins, atk, rel)
        self._bins = self._bins + (target_bins - self._bins) * alpha

        target_bass = float(np.mean(target_bins[0:4]))
        target_mid = float(np.mean(target_bins[4:11]))
        target_treble = float(np.mean(target_bins[11:16]))

        self._bass = self._exp_lerp(
            self._bass, target_bass, 13.0 if target_bass > self._bass else 4.2, dt
        )
        self._mid = self._exp_lerp(
            self._mid, target_mid, 12.0 if target_mid > self._mid else 4.5, dt
        )
        self._treble = self._exp_lerp(
            self._treble, target_treble, 16.0 if target_treble > self._treble else 5.5, dt
        )

        # 能量瞬态脉冲：只对高于短期均值的正增量响应，避免整体持续高能量时过曝
        instant_energy = 0.55 * target_bass + 0.35 * target_mid + 0.10 * target_treble
        self._energy_ema = self._exp_lerp(self._energy_ema, instant_energy, 2.2, dt)
        onset = max(0.0, (instant_energy - self._energy_ema) * 2.4)
        target_pulse = min(1.0, onset + instant_energy * 0.28)
        self._pulse = self._exp_lerp(
            self._pulse, target_pulse, 14.0 if target_pulse > self._pulse else 3.0, dt
        )
        self._activity = self._exp_lerp(self._activity, 1.0, 4.5, dt)

        return (
            self._bins.tolist(),
            (self._bass, self._mid, self._treble, self._pulse),
            self._activity,
        )


class StyledAuroraBackground(QWidget):
    """GPU 原生极光光谱动态背景组件（支持实时音频频谱响应）。

    视觉以专辑封面提取的 5 色 OKLab 调色板为色彩来源，渲染多层「面性弯折蜿蜒」
    的极光光谱帷幕与微细星尘粒子；通过 :meth:`set_spectrum_provider` 接入
    ``MusicSpectrumService`` 实时频谱帧，暂停或无频谱时平滑回归静谧自然流动。

    接口与生命周期与 :class:`StyledFluidBackground` 保持同构，支持：
    - :meth:`set_custom_colors` / :meth:`use_accent_theme`（切歌 0.8s 平滑过渡）；
    - :meth:`load` / :meth:`suspend` / :meth:`resume` / :meth:`unload`；
    - :meth:`suspend_all` / :meth:`resume_all`（最小化/失焦统一释放显存）；
    - GPU 不可用时自动降级 CPU 静态帧，不阻断播放。
    """

    _PALETTE_SIZE = 5
    _LIVE_INSTANCES: ClassVar["weakref.WeakSet"] = weakref.WeakSet()

    _NOISE_ORBIT_RAD_PER_SEC = 2.0 * math.pi / 20.0
    _PALETTE_BREATH_PER_SEC = 0.075
    _PALETTE_DRIFT_HUE = 8.0
    _PALETTE_DRIFT_SAT = 5.0
    _PALETTE_DRIFT_VAL = 4.0
    _PALETTE_TRANSITION_DURATION_S = 0.80
    _FADE_IN_DURATION_S = 0.45
    _PAUSED_SPEED_SCALE = 0.08
    _SPEED_DECEL_RATE = 2.6
    _SPEED_ACCEL_RATE = 4.5

    _HUE_SHIFTS = (-24, 0, 22, 46, -48)
    _SAT_MULS = (1.30, 1.38, 1.22, 1.15, 1.45)
    _VAL_MULS = (0.78, 0.92, 1.00, 0.66, 0.58)

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        type(self)._LIVE_INSTANCES.add(self)
        self.setAutoFillBackground(False)
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_NoSystemBackground, True)

        self._palette: list[QColor] = []
        self._transition_from: list[QColor] | None = None
        self._transition_elapsed: float = 0.0
        self._transition_duration: float = self._PALETTE_TRANSITION_DURATION_S
        self._mode = "accent"
        self._loaded = False
        self._suspended = False
        self._renderer: str | None = None
        self._gpu_widget: QWidget | None = None
        self._static_pixmap: QPixmap | None = None
        self._frozen_pixmap: QPixmap | None = None

        self._time: float = 0.0
        self._flow_phase: float = 0.0
        self._palette_phase: float = 0.0
        self._noise_offset: tuple[float, float] = (0.0, 0.5)
        self._last_tick_wall: float = 0.0
        self._tick_count: int = 0
        self._fps_mode: str = "auto"
        self._min_frame_interval_s: float = 0.0

        self._spectrum_provider: Callable[[], np.ndarray | None] | None = None
        self._smoother = _SpectrumSmoother()
        self._latest_bins: list[float] = [0.0] * _SpectrumSmoother.BINS
        self._latest_metrics: tuple[float, float, float, float] = (0.0, 0.0, 0.0, 0.0)
        self._latest_activity: float = 0.0

        self._theme_changed_slot: Callable | None = None
        self._colors_updated_slot: Callable | None = None
        self._last_overlay_color: QColor | None = None
        self._last_baked_palette: list[QColor] | None = None
        self._last_gpu_rebuild_at: float = 0.0
        self._gpu_deadline: float = 0.0
        self._fade_in_pending: bool = False
        self._fade_in_active: bool = False
        self._fade_in_elapsed: float = 0.0
        self._fade_scrim: _FadeInScrim | None = None
        self._playback_active: bool = True
        self._speed_scale: float = 1.0
        # 全屏/退出全屏 reparent 期间延迟恢复 GPU 管线，避免在 showFullScreen() 内同步编译着色器阻塞 UI
        self._reparent_defer_resume: bool = False

        self.use_accent_theme()

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_spectrum_provider(
        self, provider: Callable[[], np.ndarray | None] | None
    ) -> None:
        """设置实时频谱帧采样回调（每帧返回 ``[64]`` float32 或 ``None``）。"""
        self._spectrum_provider = provider
        if provider is None:
            self._smoother.reset()

    def colors(self) -> list[QColor]:
        """返回当前 5 色调色板的浅拷贝。"""
        return [QColor(c) for c in self._palette]

    def set_custom_colors(
        self,
        colors: list[QColor],
        *,
        animate: bool = True,
    ) -> None:
        """设置自定义封面调色板（1~5 色映射为 5 色）。"""
        if not self._is_valid_color_list(colors):
            self.use_accent_theme(animate=animate)
            return
        new_palette = self._build_palette(colors)
        self._apply_palette_update(new_palette, mode="custom", animate=animate)

    def use_accent_theme(self, *, animate: bool = True) -> None:
        """基于当前主题强调色推导 5 色调色板。"""
        new_palette = self._build_from_seed(tm.accent)
        slot = self._on_colors_updated
        try:
            tm.colors_updated.connect(slot, type=Qt.UniqueConnection)
        except RuntimeError:
            pass
        self._colors_updated_slot = slot
        self._apply_palette_update(new_palette, mode="accent", animate=animate)

    def renderer(self) -> str | None:
        """返回当前渲染器名称（``"gpu"`` / ``"gpu_pending"`` / ``"cpu"`` / ``None``）。"""
        return self._renderer

    def target_fps_mode(self) -> str:
        """返回当前动态背景帧率模式（``"auto"`` / ``"120"`` / ``"60"`` / ``"45"`` / ``"30"`` / ``"15"`` / ``"static"``）。"""
        return self._fps_mode

    def set_playback_active(self, active: bool) -> None:
        """同步音频播放/暂停状态（极光流速平滑减速至极慢漂移或恢复正常速度）。"""
        self._playback_active = bool(active)

    def playback_speed_scale(self) -> float:
        """返回当前平滑后的背景动画速度倍率（``_PAUSED_SPEED_SCALE`` ~ ``1.0``）。"""
        return self._speed_scale

    def _step_speed_scale(self, delta: float) -> float:
        """按墙钟增量平滑推进速度倍率，返回当前帧应使用的动画时间增量。"""
        dt = max(0.0, min(0.25, float(delta)))
        target = 1.0 if self._playback_active else self._PAUSED_SPEED_SCALE
        rate = self._SPEED_ACCEL_RATE if target > self._speed_scale else self._SPEED_DECEL_RATE
        alpha = 1.0 - math.exp(-rate * dt)
        self._speed_scale += (target - self._speed_scale) * alpha
        if abs(target - self._speed_scale) < 1e-4:
            self._speed_scale = target
        return dt * self._speed_scale

    def set_target_fps(self, mode: str) -> None:
        """设置动态背景目标帧率（幂等）。

        - ``"auto"``：跟随屏幕刷新率（不限速）；
        - ``"120"`` / ``"60"`` / ``"45"`` / ``"30"`` / ``"15"``：按目标 FPS 节流；
        - ``"static"``：静止（停掉高频心跳，保留单帧 GPU/CPU 画面）。
        """
        normalized = str(mode or "").strip().lower()
        if normalized not in ("auto", "120", "60", "45", "30", "15", "static"):
            normalized = "auto"
        if normalized == self._fps_mode:
            return
        self._fps_mode = normalized
        if normalized in ("auto", "static"):
            self._min_frame_interval_s = 0.0
        else:
            self._min_frame_interval_s = 1.0 / float(int(normalized))

        if not self._loaded or self._suspended:
            return
        if normalized == "static":
            self._transition_from = None
            self._transition_elapsed = 0.0
            self._stop_fade_in()
            self._stop_animation()
            if self._renderer == "gpu":
                self._sync_gpu_widget()
                if self._gpu_widget is not None:
                    self._gpu_widget.update()
        elif self._renderer == "gpu" and self.isVisible():
            self._start_animation()

    def load(self, *, fade_in: bool = False) -> None:
        """准备渲染器并启动高频帧动画。

        Args:
            fade_in: 为 True（且非静止模式）时，GPU 管线就绪后从轻量静态渐变
                平滑渐进淡入极光动态动画。
        """
        self._loaded = True
        self._fade_in_pending = bool(fade_in) and self._fps_mode != "static"
        self._connect_theme_signals()
        self._renderer = self._choose_renderer()
        if self._renderer == "gpu":
            self._start_animation()
            self._sync_gpu_widget()
            if self._fade_in_pending:
                self._fade_in_pending = False
                self._start_fade_in()
        elif self._renderer == "cpu":
            self._fade_in_pending = False
            self._stop_fade_in()
            self._bake_static_frame()
        self.update()

    def _capture_gpu_frame(self) -> QPixmap | None:
        """从当前 GPU 渲染控件抽取此刻的静态画面（零算法切换、零视觉突变）。"""
        gpu = self._gpu_widget
        if gpu is None:
            return None
        try:
            if hasattr(gpu, "is_ready") and not gpu.is_ready():
                return None
            image = gpu.grabFramebuffer()
            if image is not None and not image.isNull():
                pixmap = QPixmap.fromImage(image)
                if not pixmap.isNull():
                    return pixmap
        except Exception:  # noqa: BLE001 - 离屏/驱动不支持抽帧时静默降级
            pass
        return None

    def suspend(self, *, freeze_frame: bool = False) -> None:
        """挂起渲染：停 tick + 释放 GPU 纹理/管线（可逆）。

        Args:
            freeze_frame: 为 True（窗口失焦但仍可见于桌面）时，先从 GPU 抽取
                当前渲染帧并静止展示，避免背景变空或重新拉起 CPU 烘焙；
                为 False（最小化/托盘/切换背景模式）时彻底清空所有帧缓冲。
        """
        if not self._loaded:
            return
        if freeze_frame and self.isVisible():
            captured = self._capture_gpu_frame()
            if captured is not None:
                self._frozen_pixmap = captured
            elif self._static_pixmap is not None and not self._static_pixmap.isNull():
                self._frozen_pixmap = self._static_pixmap
            elif self._frozen_pixmap is None or self._frozen_pixmap.isNull():
                self._bake_static_frame()
                self._frozen_pixmap = self._static_pixmap
        else:
            self._frozen_pixmap = None

        self._suspended = True
        self._transition_from = None
        self._transition_elapsed = 0.0
        self._fade_in_pending = False
        self._stop_fade_in()
        self._stop_animation()
        self._release_gpu_widget()
        self._static_pixmap = None
        self.update()

    def prepare_for_reparent(self) -> None:
        """在顶层窗口迁移（进入/退出分离全屏）前预先卸下 GPU 控件。"""
        if not self._loaded:
            return
        self._reparent_defer_resume = True
        self._stop_fade_in()
        self._stop_animation()
        self._release_gpu_widget()
        self._suspended = True
        self._renderer = None
        self.update()

    def resume_after_reparent(self, *, fade_in: bool = True) -> None:
        """迁移完成后按需重建 GPU 控件并从原相位续播。"""
        if not self._reparent_defer_resume:
            return
        self._reparent_defer_resume = False
        if not self._loaded or not self.isVisible():
            return
        self.resume(force=True, fade_in=fade_in)

    def resume(self, force: bool = False, *, fade_in: bool = False) -> None:
        """从 :meth:`suspend` 恢复，并延续冻结前的动画相位无缝续播。"""
        if not self._loaded or not self._suspended:
            return
        # 全屏/退出全屏 reparent 期间禁止被 MainWindow ActivationChange 的
        # resume_all() 提前抢跑同步重建 GPU 管线（须由 resume_after_reparent 触发）。
        if self._reparent_defer_resume:
            return
        if not force and not self.isVisible():
            return
        self._suspended = False
        self._fade_in_pending = bool(fade_in) and self._fps_mode != "static"
        self._renderer = self._choose_renderer()
        if self._renderer == "gpu":
            self._frozen_pixmap = None
            self._start_animation()
            self._sync_gpu_widget()
            if self._fade_in_pending:
                self._fade_in_pending = False
                self._start_fade_in()
        elif self._renderer == "gpu_pending":
            # 若已有冻结的 GPU 静帧，直接占位；否则由 paintEvent 用极轻量渐变占位，绝不阻塞主线程
            pass
        elif self._renderer == "cpu":
            self._fade_in_pending = False
            self._frozen_pixmap = None
            self._bake_static_frame()
        self.update()

    @classmethod
    def suspend_all(cls, *, freeze_frame: bool = False) -> int:
        """挂起所有存活极光背景实例。"""
        count = 0
        for widget in list(cls._LIVE_INSTANCES):
            try:
                if widget._loaded and not widget._suspended:
                    widget.suspend(freeze_frame=freeze_frame)
                    count += 1
                elif widget._loaded and widget._suspended and not freeze_frame:
                    # 先失焦冻结、后最小化：清掉保留的静帧彻底释放内存
                    widget._frozen_pixmap = None
            except RuntimeError:
                continue
        return count

    @classmethod
    def resume_all(cls) -> int:
        """恢复所有被挂起的极光背景实例。"""
        count = 0
        for widget in list(cls._LIVE_INSTANCES):
            try:
                if widget._suspended:
                    widget.resume()
                    count += 1
            except RuntimeError:
                continue
        return count

    def unload(self) -> None:
        """停止动画、释放资源并销毁控件。"""
        self._loaded = False
        self._transition_from = None
        self._transition_elapsed = 0.0
        self._fade_in_pending = False
        self._stop_fade_in(destroy=True)
        self._spectrum_provider = None
        self._stop_animation()
        self._release_gpu_widget()
        self._static_pixmap = None
        self._frozen_pixmap = None
        self._renderer = None
        self._disconnect_theme_signals()
        type(self)._LIVE_INSTANCES.discard(self)
        self.setParent(None)
        self.deleteLater()

    # ------------------------------------------------------------------
    # Palette & Theme
    # ------------------------------------------------------------------

    def _apply_palette_update(
        self,
        new_palette: list[QColor],
        *,
        mode: str,
        animate: bool,
    ) -> None:
        can_animate = (
            animate
            and self._loaded
            and not self._suspended
            and self._fps_mode != "static"
            and self._renderer == "gpu"
            and self._gpu_widget is not None
            and len(self._palette) == self._PALETTE_SIZE
            and self.isVisible()
        )
        if can_animate:
            current_display = self._display_palette()
            same = all(
                a.rgba() == b.rgba() for a, b in zip(current_display, new_palette)
            )
            if not same:
                self._transition_from = [QColor(c) for c in current_display]
                self._transition_elapsed = 0.0
                self._transition_duration = self._PALETTE_TRANSITION_DURATION_S
            else:
                self._transition_from = None
                self._transition_elapsed = 0.0
        else:
            self._transition_from = None
            self._transition_elapsed = 0.0

        self._palette = new_palette
        self._mode = mode
        if self._renderer == "gpu" and self._loaded and not self._suspended:
            self._sync_gpu_widget()
        elif self._renderer == "cpu":
            self._bake_static_frame()
        self.update()

    def _display_palette(self) -> list[QColor]:
        if (
            self._transition_from is None
            or len(self._transition_from) != len(self._palette)
            or self._transition_duration <= 0.0
        ):
            return self._palette
        t = self._transition_elapsed / self._transition_duration
        if t >= 1.0:
            self._transition_from = None
            self._transition_elapsed = 0.0
            return self._palette
        eased = ease_in_out_cubic(t)
        return [
            mix_rgb(src, dst, eased)
            for src, dst in zip(self._transition_from, self._palette)
        ]

    @classmethod
    def _is_valid_color_list(cls, colors: object) -> bool:
        if (
            not isinstance(colors, list)
            or len(colors) == 0
            or len(colors) > cls._PALETTE_SIZE
        ):
            return False
        return all(isinstance(c, QColor) and c.isValid() for c in colors)

    @classmethod
    def _build_palette(cls, colors: list[QColor]) -> list[QColor]:
        n = len(colors)
        if n == cls._PALETTE_SIZE:
            return [QColor(c) for c in colors]
        if n == 1:
            return cls._build_from_seed(colors[0])
        if n == 2:
            c0, c1 = colors
            return [
                QColor(c0),
                mix_rgb(c0, c1, 0.25),
                mix_rgb(c0, c1, 0.5),
                mix_rgb(c0, c1, 0.75),
                QColor(c1),
            ]
        if n == 3:
            c0, c1, c2 = colors
            return [
                QColor(c0),
                mix_rgb(c0, c1, 0.5),
                QColor(c1),
                mix_rgb(c1, c2, 0.5),
                QColor(c2),
            ]
        c0, c1, c2, c3 = colors
        return [
            QColor(c0),
            QColor(c1),
            QColor(c2),
            QColor(c3),
            cls._build_from_seed(c3)[1],
        ]

    @classmethod
    def _build_from_seed(cls, seed: QColor) -> list[QColor]:
        h, s, v, a = seed.getHsv()
        if h < 0:
            h = 280
        palette: list[QColor] = []
        for hue_shift, sat_mul, val_mul in zip(
            cls._HUE_SHIFTS, cls._SAT_MULS, cls._VAL_MULS
        ):
            new_h = (h + hue_shift) % 360
            new_s = max(0, min(255, int(s * sat_mul)))
            new_v = max(0, min(255, int(v * val_mul)))
            palette.append(QColor.fromHsv(new_h, new_s, new_v, a))
        return palette

    def _connect_theme_signals(self) -> None:
        theme_slot = self._on_theme_changed
        try:
            tm.theme_changed.connect(theme_slot, type=Qt.UniqueConnection)
        except RuntimeError:
            pass
        self._theme_changed_slot = theme_slot

        color_slot = self._on_colors_updated
        try:
            tm.colors_updated.connect(color_slot, type=Qt.UniqueConnection)
        except RuntimeError:
            pass
        self._colors_updated_slot = color_slot

    def _disconnect_theme_signals(self) -> None:
        if self._theme_changed_slot is not None:
            try:
                tm.theme_changed.disconnect(self._theme_changed_slot)
            except RuntimeError:
                pass
        if self._colors_updated_slot is not None:
            try:
                tm.colors_updated.disconnect(self._colors_updated_slot)
            except RuntimeError:
                pass

    def _on_theme_changed(self, theme: str) -> None:
        del theme
        self._refresh_for_theme()

    def _on_colors_updated(self, colors: dict) -> None:
        del colors
        if self._mode != "accent":
            return
        self._refresh_for_theme()

    def _overlay_color(self) -> QColor:
        """统一使用深色压暗遮罩（24% 黑），确保浅/深主题下白色前景文字都清晰可读。"""
        return tm.alpha_of(tm.black, 24.0)

    def _refresh_for_theme(self) -> None:
        if self._mode == "accent":
            self._palette = self._build_from_seed(tm.accent)
        if not self._loaded:
            self.update()
            return

        overlay = self._overlay_color()
        overlay_changed = (
            self._last_overlay_color is None
            or self._last_overlay_color.rgba() != overlay.rgba()
        )
        palette_changed = (
            self._mode == "accent"
            and self._last_baked_palette is not None
            and len(self._last_baked_palette) == len(self._palette)
            and any(
                a.rgba() != b.rgba()
                for a, b in zip(self._last_baked_palette, self._palette)
            )
        )
        if self._renderer == "gpu":
            self._sync_gpu_widget()
            if self._gpu_widget is not None:
                self._gpu_widget.update()
        elif self._renderer == "cpu" and (overlay_changed or palette_changed):
            self._bake_static_frame()
        else:
            self.update()

    # ------------------------------------------------------------------
    # Renderer Lifecycle & Animation
    # ------------------------------------------------------------------

    def _gpu_geometry(self) -> QRect:
        return self.rect()

    def _choose_renderer(self) -> str:
        if os.environ.get("SPK_FORCE_FLUID_CPU") == "1":
            self._release_gpu_widget()
            return "cpu"
        if self._has_native_sibling():
            self._release_gpu_widget()
            return "cpu"
        if _AuroraGPUShaderWidget is None:
            self._release_gpu_widget()
            return "cpu"

        existing = self._gpu_widget
        if existing is not None:
            try:
                if existing.is_ready():
                    existing.setGeometry(self._gpu_geometry())
                    if not existing.isVisible():
                        existing.show()
                    return "gpu"
            except RuntimeError:
                pass
            self._release_gpu_widget()

        gpu: QWidget | None = None
        try:
            gpu = _AuroraGPUShaderWidget(parent=self)
            gpu.setGeometry(self._gpu_geometry())
            gpu.show()
            self._gpu_widget = gpu
            if gpu.is_ready():
                try:
                    gpu.setGeometry(self._gpu_geometry())
                except RuntimeError:
                    pass
                return "gpu"
            self._gpu_deadline = time.monotonic() + _GPU_READY_TIMEOUT_S
            QTimer.singleShot(16, self._poll_gpu_ready)
            return "gpu_pending"
        except Exception:
            logger.exception("GPU 极光背景初始化失败，回退 CPU 静态帧")
            if gpu is not None:
                gpu.setParent(None)
                gpu.deleteLater()
            self._gpu_widget = None
            return "cpu"

    def _poll_gpu_ready(self) -> None:
        if not self._loaded or self._renderer != "gpu_pending":
            return
        gpu = self._gpu_widget
        if gpu is None:
            self._renderer = "cpu"
            self.update()
            return
        try:
            ready = gpu.is_ready()
        except RuntimeError:
            ready = False
        if ready:
            self._renderer = "gpu"
            try:
                gpu.setGeometry(self._gpu_geometry())
            except RuntimeError:
                pass
            self._static_pixmap = None
            self._frozen_pixmap = None
            self._start_animation()
            self._sync_gpu_widget()
            if self._fade_in_pending and self._fps_mode != "static":
                self._fade_in_pending = False
                self._start_fade_in()
            self.update()
            return
        if time.monotonic() >= self._gpu_deadline:
            logger.warning("GPU 极光背景管线就绪超时，回退 CPU 静态帧")
            self._fade_in_pending = False
            self._stop_fade_in()
            self._release_gpu_widget()
            self._renderer = "cpu"
            self._frozen_pixmap = None
            if self._static_pixmap is None:
                self._bake_static_frame()
            self.update()
            return
        QTimer.singleShot(16, self._poll_gpu_ready)

    def _has_native_sibling(self) -> bool:
        parent = self.parentWidget()
        if parent is None:
            return False
        layout = parent.layout()
        if layout is None:
            return False
        for i in range(layout.count()):
            item = layout.itemAt(i)
            if item is None:
                continue
            sibling = item.widget()
            if sibling is None or sibling is self:
                continue
            if (
                sibling.isVisible()
                and sibling.testAttribute(Qt.WA_NativeWindow)
                and sibling.winId() != 0
            ):
                return True
        return False

    def _release_gpu_widget(self) -> None:
        if self._gpu_widget is not None:
            try:
                self._gpu_widget.hide()
            except RuntimeError:
                pass
            self._gpu_widget.setParent(None)
            self._gpu_widget.deleteLater()
            self._gpu_widget = None

    def _tick_id(self) -> str:
        return f"styled_aurora_bg_{id(self)}"

    def _start_animation(self) -> None:
        if self._fps_mode == "static":
            return
        self._last_tick_wall = time.monotonic()
        # 极光氛围背景直连 FrameScheduler（上限 60fps、不持有高刷硬令牌），
        # 避免核显在 240Hz 满速跑重型片元着色器，空闲时自动降频至 30fps。
        try:
            from sopeek.core.managers.frame_scheduler import frame_scheduler

            frame_scheduler().subscribe(
                self._tick_id(),
                self._on_tick,
                hz=60.0,
                priority=3,
                owner=self,
            )
        except Exception:  # noqa: BLE001
            hm = HeartbeatManager()
            try:
                hm.register_tick_callback(
                    self._tick_id(),
                    self._on_tick,
                    priority=3,
                    every_n_ticks=1,
                    owner=self,
                    use_fast_tick=False,
                )
            except ValueError:
                pass

    def _stop_animation(self) -> None:
        try:
            from sopeek.core.managers.frame_scheduler import frame_scheduler

            frame_scheduler().unsubscribe(self._tick_id())
        except Exception:  # noqa: BLE001
            pass
        HeartbeatManager().unregister_tick_callback(self._tick_id())

    def _sample_spectrum_frame(self) -> np.ndarray | None:
        provider = self._spectrum_provider
        if provider is None:
            return None
        try:
            return provider()
        except Exception:  # noqa: BLE001 - 采样异常按静默降级处理
            return None

    def _on_tick(self) -> None:
        if (
            not self._loaded
            or self._renderer != "gpu"
            or self._gpu_widget is None
            or not self.isVisible()
            or self._fps_mode == "static"
        ):
            return
        now = time.monotonic()
        last = self._last_tick_wall
        elapsed = now - last if last > 0.0 else 0.033
        if (
            self._min_frame_interval_s > 0.0
            and last > 0.0
            and elapsed < self._min_frame_interval_s * 0.96
        ):
            return
        self._last_tick_wall = now
        delta = max(0.0, min(0.25, elapsed))
        self._tick_count += 1

        frame = self._sample_spectrum_frame()
        bins, metrics, activity = self._smoother.update(frame, delta)
        self._latest_bins = bins
        self._latest_metrics = metrics
        self._latest_activity = activity

        anim_delta = self._step_speed_scale(delta)
        self._time += anim_delta
        bass, mid, _treble, _pulse = metrics
        # 累计流相：随中低频能量顺滑加速，受播放/暂停速度倍率调制，绝不回跳
        self._flow_phase += anim_delta * (0.42 + 0.55 * mid + 0.25 * bass)
        self._palette_phase = wrap_phase(
            self._palette_phase + self._PALETTE_BREATH_PER_SEC * anim_delta
        )
        noise_angle = self._time * self._NOISE_ORBIT_RAD_PER_SEC
        self._noise_offset = (
            math.sin(noise_angle) * 0.5,
            math.cos(noise_angle) * 0.5,
        )

        if self._transition_from is not None:
            self._transition_elapsed += delta
            if self._transition_elapsed >= self._transition_duration:
                self._transition_from = None
                self._transition_elapsed = 0.0

        if self._fade_in_active:
            self._advance_fade_in(delta)

        self._sync_gpu_widget()
        self._gpu_widget.update()

    def _gpu_overlay_color(self) -> QColor:
        """GPU 淡入期间在着色器内平滑过渡遮罩 alpha（零额外 QWidget 合成开销）。"""
        target = self._overlay_color()
        if not self._fade_in_active:
            return target
        duration = max(0.05, float(self._FADE_IN_DURATION_S))
        t = max(0.0, min(1.0, self._fade_in_elapsed / duration))
        inv = 1.0 - t
        eased = 1.0 - inv * inv * inv
        base = self._palette[3] if len(self._palette) > 3 else target
        start = QColor(
            max(0, min(255, int(round(base.red() * 0.42)))),
            max(0, min(255, int(round(base.green() * 0.42)))),
            max(0, min(255, int(round(base.blue() * 0.42)))),
            255,
        )
        return mix_rgb(start, target, eased)

    def _sync_gpu_widget(self) -> None:
        if self._gpu_widget is None or not self._palette:
            return
        active_palette = self._display_palette()
        drift = math.sin(self._palette_phase * 2.0 * math.pi)
        drifted_palette = []
        for color in active_palette:
            sat_scale = min(1.0, max(0, color.hsvSaturation()) / 24.0)
            drifted_palette.append(
                hsv_shift(
                    color,
                    drift * self._PALETTE_DRIFT_HUE * sat_scale,
                    drift * self._PALETTE_DRIFT_SAT * sat_scale,
                    drift * self._PALETTE_DRIFT_VAL,
                )
            )

        self._gpu_widget.update_uniforms(
            time=self._time,
            noise_offset=self._noise_offset,
            flow_phase=self._flow_phase,
            activity=self._latest_activity,
            overlay_color=self._gpu_overlay_color(),
            audio_metrics=self._latest_metrics,
            palette=drifted_palette,
            spectrum=self._latest_bins,
        )

    def _bake_static_frame(self) -> None:
        """GPU 不可用或就绪前的 CPU 静态极光帧（与 GPU 着色器视觉一致）。"""
        width = self.width()
        height = self.height()
        if width <= 0 or height <= 0 or not self._palette:
            self._static_pixmap = QPixmap()
            return
        overlay = self._overlay_color()
        self._static_pixmap = render_aurora_static_frame(
            width=width,
            height=height,
            palette=self._palette,
            time=self._time,
            flow_phase=self._flow_phase,
            overlay_color=overlay,
        )
        self._last_overlay_color = QColor(overlay)
        self._last_baked_palette = [QColor(c) for c in self._palette]
        self.update()

    # ------------------------------------------------------------------
    # Qt Events
    # ------------------------------------------------------------------

    def _start_fade_in(self) -> None:
        """启动纯 GPU uniform 渐进淡入（绝不叠加全屏透明 QWidget，零 CPU 合成开销）。"""
        if self._fps_mode == "static" or self._FADE_IN_DURATION_S <= 0.0:
            self._stop_fade_in()
            return
        self._fade_in_active = True
        self._fade_in_elapsed = 0.0
        self._sync_gpu_widget()

    def _advance_fade_in(self, delta: float) -> None:
        """按墙钟增量推进淡入进度（由 _gpu_overlay_color 在着色器内完成混合）。"""
        self._fade_in_elapsed += max(0.0, min(0.25, float(delta)))
        duration = max(0.05, float(self._FADE_IN_DURATION_S))
        if self._fade_in_elapsed >= duration:
            self._stop_fade_in()

    def _stop_fade_in(self, *, destroy: bool = False) -> None:
        """结束淡入状态。"""
        self._fade_in_active = False
        self._fade_in_elapsed = 0.0
        scrim = self._fade_scrim
        if scrim is not None:
            try:
                scrim.hide()
                if destroy:
                    scrim.setParent(None)
                    scrim.deleteLater()
            except RuntimeError:
                pass
            if destroy:
                self._fade_scrim = None

    def _paint_placeholder_gradient(self, painter: QPainter) -> None:
        """绘制与极光实际渲染层次和倾角一致的极轻量静态占位（0 GPU 开销）。

        实机 GPU 渲染（``aurora.frag``）的视觉结构：
        - 整体为深邃夜空基底（``c_anchor`` 压暗），顶部 0%~40% 最暗沉；
        - 极光光带位于中下部（约 50%~80% 高度），略带水平微倾；
        - 底部 80%~100% 迅速收束回暗谷 ``c_anchor``；
        - 上层叠加 ``c_mid`` / ``c_primary`` / ``c_second`` 柔和薄纱与极淡
          ``c_accent`` 中心光晕，最后套用主题半透明遮罩。
        """
        if not self._palette:
            return
        from PySide6.QtGui import QLinearGradient, QRadialGradient

        w = float(self.width())
        h = float(self.height())
        if w <= 0.0 or h <= 0.0:
            return

        c_primary = self._palette[0]
        c_second = self._palette[1] if len(self._palette) > 1 else c_primary
        c_accent = self._palette[2] if len(self._palette) > 2 else c_primary
        c_anchor = self._palette[3] if len(self._palette) > 3 else c_primary
        c_mid = self._palette[4] if len(self._palette) > 4 else c_primary

        def _scale(color: QColor, factor: float, alpha: float = 1.0) -> QColor:
            return QColor(
                max(0, min(255, int(round(color.red() * factor)))),
                max(0, min(255, int(round(color.green() * factor)))),
                max(0, min(255, int(round(color.blue() * factor)))),
                max(0, min(255, int(round(alpha * 255.0)))),
            )

        rect = self.rect()

        # 1) 深邃夜空垂直基底（垂直梯度带 ≈6.3° 极轻倾角，严格对齐着色器 rot2(-0.11)）
        #    线性渐变等值线垂直于起止向量，故按 dy * tan(6.3°) ≈ dy * 0.11 计算水平偏移。
        slope_tan = math.tan(0.11)
        sky_dx = h * slope_tan
        sky = QLinearGradient(w * 0.5 + sky_dx * 0.5, 0.0, w * 0.5 - sky_dx * 0.5, h)
        sky.setColorAt(0.0, _scale(c_anchor, 0.42))
        sky.setColorAt(0.38, _scale(c_anchor, 0.50))
        sky.setColorAt(0.54, _scale(mix_rgb(c_anchor, c_mid, 0.42), 0.56))
        sky.setColorAt(0.68, _scale(mix_rgb(c_anchor, c_primary, 0.36), 0.54))
        sky.setColorAt(0.84, _scale(c_anchor, 0.44))
        sky.setColorAt(1.0, _scale(c_anchor, 0.36))
        painter.fillRect(rect, sky)

        # 2) 中下部极光薄纱光带（上缘柔雾渐淡至 32%，下缘于 84% 柔收至暗谷）
        band_y0 = h * 0.32
        band_y1 = h * 0.90
        band_dx = (band_y1 - band_y0) * slope_tan
        band = QLinearGradient(
            w * 0.5 + band_dx * 0.5,
            band_y0,
            w * 0.5 - band_dx * 0.5,
            band_y1,
        )
        band.setColorAt(0.0, _scale(c_mid, 0.72, 0.0))
        band.setColorAt(0.34, _scale(mix_rgb(c_mid, c_primary, 0.45), 0.80, 0.16))
        band.setColorAt(0.58, _scale(mix_rgb(c_primary, c_second, 0.48), 0.92, 0.38))
        band.setColorAt(0.70, _scale(mix_rgb(c_second, c_accent, 0.38), 1.00, 0.36))
        band.setColorAt(0.86, _scale(c_anchor, 0.55, 0.05))
        band.setColorAt(1.0, _scale(c_anchor, 0.45, 0.0))
        painter.fillRect(rect, band)

        # 3) 左右宽椭圆柔光晕，模拟极光帷幕的横向起伏与微亮核心
        painter.save()
        painter.translate(w * 0.24, h * 0.66)
        painter.rotate(6.0)
        painter.scale(2.1, 0.55)
        halo_l = QRadialGradient(0.0, 0.0, max(w, h) * 0.28)
        halo_l.setColorAt(0.0, _scale(mix_rgb(c_primary, c_accent, 0.42), 1.00, 0.34))
        halo_l.setColorAt(0.45, _scale(c_primary, 0.86, 0.14))
        halo_l.setColorAt(1.0, _scale(c_primary, 0.60, 0.0))
        painter.fillRect(
            int(-w * 0.5), int(-h * 1.2), int(w * 1.2), int(h * 2.4), halo_l
        )
        painter.restore()

        painter.save()
        painter.translate(w * 0.74, h * 0.71)
        painter.rotate(4.0)
        painter.scale(1.9, 0.50)
        halo_r = QRadialGradient(0.0, 0.0, max(w, h) * 0.26)
        halo_r.setColorAt(0.0, _scale(mix_rgb(c_second, c_accent, 0.38), 0.98, 0.30))
        halo_r.setColorAt(0.48, _scale(c_second, 0.84, 0.12))
        halo_r.setColorAt(1.0, _scale(c_second, 0.58, 0.0))
        painter.fillRect(
            int(-w * 0.5), int(-h * 1.2), int(w * 1.2), int(h * 2.4), halo_r
        )
        painter.restore()

        # 4) 轻柔四周暗角（与着色器 vig 一致，突出主体信息区）
        vig = QRadialGradient(w * 0.5, h * 0.52, max(w, h) * 0.68)
        vig.setColorAt(0.0, QColor(0, 0, 0, 0))
        vig.setColorAt(0.68, QColor(0, 0, 0, 0))
        vig.setColorAt(1.0, QColor(0, 0, 0, 72))
        painter.fillRect(rect, vig)

        # 5) 深/浅主题半透明遮罩
        ov = self._overlay_color()
        if ov.alpha() > 0:
            painter.fillRect(rect, ov)

    def resizeEvent(self, event: QResizeEvent | None = None) -> None:
        super().resizeEvent(event)
        if self._gpu_widget is not None:
            self._gpu_widget.setGeometry(self._gpu_geometry())
        if self._fade_scrim is not None and self._fade_in_active:
            self._fade_scrim.setGeometry(self.rect())

    def showEvent(self, event: QShowEvent | None = None) -> None:
        super().showEvent(event)
        if self._reparent_defer_resume:
            return
        if self._suspended and self._loaded:
            self.resume(force=True)
        elif self._loaded and self._renderer == "gpu":
            self._start_animation()
        self._ensure_gpu_renderer_after_show()

    def hideEvent(self, event: Any) -> None:
        self._stop_animation()
        super().hideEvent(event)

    def _ensure_gpu_renderer_after_show(self) -> None:
        if not self._loaded or self._suspended or self._renderer != "gpu":
            return
        gpu = self._gpu_widget
        if gpu is not None:
            try:
                if gpu.is_ready():
                    return
            except RuntimeError:
                pass
        now = time.monotonic()
        if now - self._last_gpu_rebuild_at < 1.0:
            return
        self._last_gpu_rebuild_at = now
        self._release_gpu_widget()
        self._renderer = self._choose_renderer()
        if self._renderer == "gpu":
            self._start_animation()
            self._sync_gpu_widget()
        elif self._renderer == "cpu":
            self._bake_static_frame()
        self.update()

    def paintEvent(self, event: QPaintEvent | None = None) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)
        if (
            self._frozen_pixmap is not None
            and not self._frozen_pixmap.isNull()
            and (self._suspended or self._renderer == "gpu_pending")
        ):
            painter.drawPixmap(
                self.rect(), self._frozen_pixmap, self._frozen_pixmap.rect()
            )
        elif self._loaded and self._renderer == "cpu":
            pixmap = self._static_pixmap
            if pixmap is not None and not pixmap.isNull():
                painter.drawPixmap(self.rect(), pixmap, pixmap.rect())
        elif self._loaded and self._renderer == "gpu_pending" and self._palette:
            self._paint_placeholder_gradient(painter)
        elif self._loaded and self._suspended and self._palette:
            self._paint_placeholder_gradient(painter)
        elif not self._loaded and self._palette:
            # 延迟启动 GPU 动画前的轻量静态底衬（歌曲先播放 + 封面文字立显，0 卡顿）
            self._paint_placeholder_gradient(painter)
        painter.end()
