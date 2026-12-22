"""Static CPU renderer for the styled fluid background.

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

与 ``resources/shaders/fluid.frag``（v3 迭代域扭曲 + 多色立体流带）保持完全
一致的视觉数学模型（向量化 NumPy 实现），确保显卡不支持 GPU 渲染时回退的
静态画面与 GPU 流体风格高度一致且生成迅速。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPixmap

__all__ = ["render_static_frame"]

_RENDER_SCALE = 0.25
_MIN_RENDER_WIDTH = 96
_MIN_RENDER_HEIGHT = 64
_MAX_RENDER_WIDTH = 240
_MAX_RENDER_HEIGHT = 150

# 与 StyledFluidBackground._FLUID_BLOBS[:4] 保持同构的四团液态色团参数
_FLUID_ORBS = (
    {"base_x": 0.34, "base_y": 0.34, "orbit_x": 0.28, "orbit_y": 0.24,
     "radius": 0.50, "phase": 0.2, "phase_y": 1.3, "freq_y": 0.77, "speed": 0.052,
     "stretch": (1.55, 0.76), "strength": 0.72, "rot_speed": 0.16, "rot_phase": 0.3, "color_index": 0},
    {"base_x": 0.68, "base_y": 0.32, "orbit_x": 0.26, "orbit_y": 0.26,
     "radius": 0.46, "phase": 1.7, "phase_y": 0.4, "freq_y": 1.23, "speed": 0.044,
     "stretch": (0.80, 1.52), "strength": 0.78, "rot_speed": -0.14, "rot_phase": 1.8, "color_index": 1},
    {"base_x": 0.36, "base_y": 0.68, "orbit_x": 0.30, "orbit_y": 0.24,
     "radius": 0.46, "phase": 3.1, "phase_y": 2.4, "freq_y": 0.83, "speed": 0.039,
     "stretch": (1.48, 0.84), "strength": 0.84, "rot_speed": 0.19, "rot_phase": 3.3, "color_index": 2},
    {"base_x": 0.66, "base_y": 0.68, "orbit_x": 0.26, "orbit_y": 0.22,
     "radius": 0.44, "phase": 4.6, "phase_y": 3.8, "freq_y": 1.17, "speed": 0.048,
     "stretch": (1.12, 1.42), "strength": 0.66, "rot_speed": -0.13, "rot_phase": 4.9, "color_index": 3},
)


def _normalized_palette_rgb(palette: Sequence[QColor]) -> list[np.ndarray]:
    colors = [QColor(c) for c in palette if isinstance(c, QColor) and c.isValid()]
    if not colors:
        colors = [QColor(0, 0, 0, 255)]
    while len(colors) < 5:
        colors.append(QColor(colors[-1]))
    return [
        np.array([c.redF(), c.greenF(), c.blueF()], dtype=np.float32)
        for c in colors[:5]
    ]


def _render_size(width: int, height: int) -> tuple[int, int]:
    try:
        w = max(_MIN_RENDER_WIDTH, min(_MAX_RENDER_WIDTH, int(width * _RENDER_SCALE)))
        h = max(_MIN_RENDER_HEIGHT, min(_MAX_RENDER_HEIGHT, int(height * _RENDER_SCALE)))
    except (TypeError, ValueError):
        return (_MIN_RENDER_WIDTH, _MIN_RENDER_HEIGHT)
    return (w, h)


def _pcg_hash(v: np.ndarray) -> np.ndarray:
    v_u = v.astype(np.uint32, copy=False)
    state = (v_u * np.uint32(747796405) + np.uint32(2891336453)).astype(np.uint32)
    shift = ((state >> np.uint32(28)) + np.uint32(4)).astype(np.uint32)
    word = (((state >> shift) ^ state) * np.uint32(277803737)).astype(np.uint32)
    return ((word >> np.uint32(22)) ^ word).astype(np.uint32)


def _hash21(ix: np.ndarray, iy: np.ndarray) -> np.ndarray:
    h = _pcg_hash(ix.astype(np.uint32) ^ _pcg_hash(iy.astype(np.uint32)))
    return (h & np.uint32(0x00FFFFFF)).astype(np.float32) * np.float32(1.0 / 16777215.0)


def _grad21(ix: np.ndarray, iy: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    return _hash21(ix, iy) * 2.0 - 1.0, _hash21(ix + 57, iy + 113) * 2.0 - 1.0


def _gnoise(px: np.ndarray, py: np.ndarray) -> np.ndarray:
    ix = np.floor(px).astype(np.int32)
    iy = np.floor(py).astype(np.int32)
    fx = (px - ix).astype(np.float32)
    fy = (py - iy).astype(np.float32)
    ux = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0)
    uy = fy * fy * fy * (fy * (fy * 6.0 - 15.0) + 10.0)

    g00x, g00y = _grad21(ix, iy)
    g10x, g10y = _grad21(ix + 1, iy)
    g01x, g01y = _grad21(ix, iy + 1)
    g11x, g11y = _grad21(ix + 1, iy + 1)

    d00 = g00x * fx + g00y * fy
    d10 = g10x * (fx - 1.0) + g10y * fy
    d01 = g01x * fx + g01y * (fy - 1.0)
    d11 = g11x * (fx - 1.0) + g11y * (fy - 1.0)

    nx0 = d00 + (d10 - d00) * ux
    nx1 = d01 + (d11 - d01) * ux
    v = nx0 + (nx1 - nx0) * uy
    return np.clip(0.5 + 0.85 * v, 0.0, 1.0)


def _fbm3(px: np.ndarray, py: np.ndarray) -> np.ndarray:
    v = 0.62 * _gnoise(px, py)
    nx = (0.80 * px + 0.60 * py) * 1.92 + 13.7
    ny = (-0.60 * px + 0.80 * py) * 1.92 + 7.3
    v = v + 0.27 * _gnoise(nx, ny)
    nx2 = (0.80 * nx + 0.60 * ny) * 1.95 + 5.1
    ny2 = (-0.60 * nx + 0.80 * ny) * 1.95 + 19.4
    v = v + 0.11 * _gnoise(nx2, ny2)
    return v


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def render_static_frame(
    width: int,
    height: int,
    palette: Sequence[QColor],
    noise_seed: int,
    time: float,
    overlay_color: QColor,
) -> QPixmap:
    """Render a single static fluid background frame matching ``fluid.frag`` v3."""
    if width <= 0 or height <= 0:
        return QPixmap()

    if not math.isfinite(time):
        time = 0.0

    pal = _normalized_palette_rgb(palette)
    c_primary, c_second, c_accent, c_anchor, c_mid = pal
    if not overlay_color or not isinstance(overlay_color, QColor):
        overlay_color = QColor(0, 0, 0, 0)

    rw, rh = _render_size(width, height)
    aspect = max(0.65, min(2.2, float(width) / max(1.0, float(height))))
    aspect_x = 1.0 + (aspect - 1.0) * 0.58

    xs = np.linspace(0.0, 1.0, rw, dtype=np.float32)
    ys = np.linspace(1.0, 0.0, rh, dtype=np.float32)
    uv_x, uv_y = np.meshgrid(xs, ys)

    p0_x = (uv_x - 0.5) * aspect_x
    p0_y = uv_y - 0.5
    radial = np.sqrt(p0_x * p0_x + p0_y * p0_y)

    # 1. 三级递归流体域扭曲
    seed_shift = float(int(noise_seed) % 97) * 0.037
    t = float(time)
    noise_angle = t * (2.0 * math.pi / 16.0)
    noise_ox = math.sin(noise_angle) * 0.5 + seed_shift
    noise_oy = math.cos(noise_angle) * 0.5 - seed_shift

    swirl = np.sin(t * 0.17) * 0.56 * np.exp(-radial * 0.85) + t * 0.032
    cs = np.cos(swirl)
    sn = np.sin(swirl)
    px = (cs * p0_x - sn * p0_y) * 1.18
    py = (sn * p0_x + cs * p0_y) * 1.18

    qx = _fbm3(px + noise_ox * 0.55 + t * 0.075, py + noise_oy * 0.55 - t * 0.045)
    qy = _fbm3(px + 5.2 - noise_ox * 0.45 - t * 0.055, py + 1.3 - noise_oy * 0.45 + t * 0.068)

    rx = _fbm3(px + 2.35 * (qx - 0.5) + 1.7 + t * 0.062, py + 2.35 * (qy - 0.5) + 9.2 + t * 0.048)
    ry = _fbm3(px + 2.35 * (qx - 0.5) + 8.3 - t * 0.050, py + 2.35 * (qy - 0.5) + 2.8 - t * 0.064)

    f = _fbm3(px + 2.15 * (rx - 0.5) + t * 0.035, py + 2.15 * (ry - 0.5) - t * 0.030)

    warped_u = uv_x + (rx - 0.5) * 0.46 + (qx - 0.5) * 0.24
    warped_v = uv_y + (ry - 0.5) * 0.46 + (qy - 0.5) * 0.24

    # 2. 五色流体拓扑映射
    primary_band = _smoothstep(0.24, 0.72, f)[..., None]
    col = c_anchor[None, None, :] * (1.0 - primary_band) + c_primary[None, None, :] * primary_band

    second_band = _smoothstep(0.32, 0.78, rx * 0.72 + (1.0 - qy) * 0.28)[..., None] * 0.78
    col = col * (1.0 - second_band) + c_second[None, None, :] * second_band

    ribbon = _smoothstep(0.46, 0.86, qx * 0.58 + ry * 0.42)
    ribbon_crest = np.sin(np.clip(f * math.pi, 0.0, math.pi))
    mid_w = (ribbon * ribbon_crest * 0.62)[..., None]
    col = col * (1.0 - mid_w) + c_mid[None, None, :] * mid_w

    valley = _smoothstep(0.42, 0.14, f * 0.65 + ry * 0.35)[..., None] * 0.65
    col = col * (1.0 - valley) + (c_anchor * 0.82)[None, None, :] * valley

    # 3. 四团高纯度动态游弋液态色团
    accent_glow = np.zeros_like(f)
    for orb_cfg in _FLUID_ORBS:
        idx = int(orb_cfg["color_index"]) % 5
        bcol = pal[idx][None, None, :]
        phase = t * orb_cfg["speed"] * 2.0 * math.pi
        cx = orb_cfg["base_x"] + math.sin(orb_cfg["phase"] + phase) * orb_cfg["orbit_x"]
        cy = orb_cfg["base_y"] + math.cos(orb_cfg["phase_y"] + phase * orb_cfg["freq_y"]) * orb_cfg["orbit_y"]
        rad = max(orb_cfg["radius"] * 0.86, 0.12)
        ang = orb_cfg["rot_phase"] + t * orb_cfg["rot_speed"] + (qx - 0.5) * 1.4

        dx = (warped_u - cx) * aspect_x
        dy = warped_v - cy
        ca = np.cos(ang)
        sa = np.sin(ang)
        rdx = (ca * dx - sa * dy) / max(orb_cfg["stretch"][0], 0.25)
        rdy = (sa * dx + ca * dy) / max(orb_cfg["stretch"][1], 0.25)
        d2 = (rdx * rdx + rdy * rdy) / (rad * rad)
        orb = np.exp(-d2 * 3.15)
        mod_orb = orb * (0.72 + 0.42 * f)
        w = np.clip(mod_orb * orb_cfg["strength"], 0.0, 0.86)[..., None]
        col = col * (1.0 - w) + bcol * w
        if idx == 2:
            accent_glow = np.maximum(accent_glow, mod_orb)

    # 4. 流光波峰脊线 + 细腻丝绸折光
    ridge = _smoothstep(0.56, 0.90, f * 0.60 + qy * 0.40)
    glow_energy = np.clip(ridge * 0.46 + accent_glow * 0.55, 0.0, 1.0)[..., None]
    bloom = 1.0 - (1.0 - np.clip(col, 0.0, 1.0)) * (1.0 - c_accent[None, None, :] * (glow_energy * 0.36))
    col = col * 0.10 + bloom * 0.90

    fold = np.clip((rx - ry) * 0.5 + 0.5, 0.0, 1.0)
    sheen = _smoothstep(0.52, 0.88, fold) * _smoothstep(0.35, 0.85, f)
    shade = _smoothstep(0.46, 0.10, fold)
    col = col * (1.0 + sheen * 0.14 - shade * 0.13)[..., None]

    luma = (col[..., 0] * 0.299 + col[..., 1] * 0.587 + col[..., 2] * 0.114)[..., None]
    col = np.clip(luma + (col - luma) * 1.24, 0.0, 1.0)
    scurve = col * col * (3.0 - 2.0 * col)
    col = col * 0.70 + scurve * 0.30

    vx = (uv_x - 0.5) * 1.06
    vy = (uv_y - 0.48) * 1.14
    vig = _smoothstep(1.08, 0.22, np.sqrt(vx * vx + vy * vy))[..., None]
    col = np.clip(col * (0.74 + (1.04 - 0.74) * vig), 0.0, 1.0)

    # 5. 主题半透明遮罩
    ov_a = float(overlay_color.alphaF())
    if ov_a > 0.0:
        ov_rgb = np.array(
            [overlay_color.redF(), overlay_color.greenF(), overlay_color.blueF()],
            dtype=np.float32,
        )[None, None, :]
        col = col * (1.0 - ov_a) + ov_rgb * ov_a

    rgb_u8 = np.clip(np.rint(col * 255.0), 0, 255).astype(np.uint8)
    rgba = np.empty((rh, rw, 4), dtype=np.uint8)
    rgba[..., :3] = rgb_u8
    rgba[..., 3] = 255

    image = QImage(
        rgba.data, rw, rh, rw * 4, QImage.Format.Format_RGBA8888
    ).copy()
    pixmap = QPixmap.fromImage(image)
    if pixmap.isNull():
        return QPixmap(width, height)
    if width == rw and height == rh:
        return pixmap
    return pixmap.scaled(
        width,
        height,
        Qt.AspectRatioMode.IgnoreAspectRatio,
        Qt.TransformationMode.SmoothTransformation,
    )
