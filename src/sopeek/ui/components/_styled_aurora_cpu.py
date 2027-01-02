"""Static CPU renderer for the styled aurora spectrum background.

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

与 ``resources/shaders/aurora.frag`` 采用同一套数学模型（向量化 NumPy 实现）：
- 相同的 5 色角色映射（Primary / Secondary / Accent / Anchor / Mid）；
- 相同的深邃夜空基底 + 氛围光晕；
- 相同的 4 层纵深「面性弯折蜿蜒」极光帷幕（域扭曲 S 脊线、弯折斜率增亮、
  强光下缘 + 向上渐淡薄纱 + 倾斜丝状光柱）；
- 相同的双层视差微细星尘粒子、柔对比、光学暗角与主题半透明遮罩。

当显卡不支持 QRhi / GPU 渲染时，回退本渲染器生成与 GPU 极光背景视觉一致的
静态图像。
"""

from __future__ import annotations

import math
from collections.abc import Sequence

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage, QPixmap

__all__ = ["render_aurora_static_frame"]

_RENDER_SCALE = 0.25
_MIN_RENDER_WIDTH = 96
_MIN_RENDER_HEIGHT = 64
_MAX_RENDER_WIDTH = 240
_MAX_RENDER_HEIGHT = 150


def _normalized_palette_rgb(palette: Sequence[QColor]) -> list[np.ndarray]:
    colors = [QColor(c) for c in palette if isinstance(c, QColor) and c.isValid()]
    if not colors:
        colors = [QColor(20, 32, 48, 255)]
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
    gx = _hash21(ix, iy) * 2.0 - 1.0
    gy = _hash21(ix + 57, iy + 113) * 2.0 - 1.0
    return gx, gy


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
    v = 0.60 * _gnoise(px, py)
    nx = (0.80 * px + 0.60 * py) * 1.94 + 13.7
    ny = (-0.60 * px + 0.80 * py) * 1.94 + 7.3
    v = v + 0.28 * _gnoise(nx, ny)
    nx2 = (0.80 * nx + 0.60 * ny) * 1.97 + 5.1
    ny2 = (-0.60 * nx + 0.80 * ny) * 1.97 + 19.4
    v = v + 0.12 * _gnoise(nx2, ny2)
    return v


def _smoothstep(edge0: float, edge1: float, x: np.ndarray) -> np.ndarray:
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _eval_aurora_curtain(
    px: np.ndarray,
    py: np.ndarray,
    uv_x: np.ndarray,
    flow: float,
    base_y: float,
    freq_x: float,
    amp_y: float,
    height_up: float,
    slant: float,
    seed: float,
) -> tuple[np.ndarray, np.ndarray]:
    x_warp = (
        _fbm3(
            px * (freq_x * 0.72) + flow * 0.24 + seed,
            np.full_like(px, seed * 1.7 + flow * 0.08),
        )
        - 0.5
    ) * 0.85
    x_eff = px + x_warp

    wave1 = np.sin(x_eff * (2.1 * freq_x) + flow * 0.55 + seed * 3.1)
    wave2 = np.sin(x_eff * (3.7 * freq_x) - flow * 0.38 + seed * 5.7) * 0.45
    fold_noise = (
        _fbm3(
            x_eff * (freq_x * 1.15) - flow * 0.18,
            seed * 2.9 + py * 0.35,
        )
        - 0.5
    ) * 1.25

    ridge_y = base_y + (wave1 * 0.48 + wave2 * 0.32 + fold_noise * 0.65) * amp_y

    dx = 0.035
    wave1_r = np.sin((x_eff + dx) * (2.1 * freq_x) + flow * 0.55 + seed * 3.1)
    wave2_r = np.sin((x_eff + dx) * (3.7 * freq_x) - flow * 0.38 + seed * 5.7) * 0.45
    slope = np.abs((wave1_r - wave1) * 0.48 + (wave2_r - wave2) * 0.32) / dx
    fold_boost = 0.78 + 0.55 * _smoothstep(0.3, 2.2, slope)

    dy = py - ridge_y
    eff_height = max(height_up, 0.08)

    below_fade = np.exp(-np.maximum(-dy, 0.0) * 18.0)
    up_norm = np.maximum(dy, 0.0) / eff_height
    above_fade = np.exp(-up_norm * 2.35) * _smoothstep(1.35, 0.0, up_norm)

    core_dist = np.where(
        dy > 0.0,
        dy / max(eff_height * 0.22, 0.025),
        -dy / 0.032,
    )
    core = np.exp(-(core_dist * core_dist) * 1.9) * fold_boost

    ray_x = (x_eff - dy * slant) * (5.2 * freq_x) + flow * 0.22 + seed * 4.3
    ray_y = dy * 1.35 - flow * 0.14 + seed
    ray_coarse = _fbm3(ray_x, ray_y)
    ray_fine = _gnoise(ray_x * 2.6 + seed * 9.1, ray_y * 0.7 - flow * 0.35)
    rays = 0.56 + (1.28 - 0.56) * _smoothstep(
        0.22, 0.84, ray_coarse * 0.68 + ray_fine * 0.32
    )
    rays = rays * 0.86

    edge_soft = _smoothstep(0.0, 0.14, uv_x) * _smoothstep(1.0, 0.86, uv_x)
    veil_env = np.where(dy >= 0.0, above_fade, below_fade) * (0.55 + 0.45 * edge_soft)

    core_out = core * rays * (0.65 + 0.35 * edge_soft) * 0.88
    veil_out = veil_env * rays * fold_boost * 0.72
    return core_out, veil_out


def _particle_layer(
    uv_x: np.ndarray,
    uv_y: np.ndarray,
    aspect_x: float,
    t: float,
    flow: float,
    grid_scale: float,
    drift_x: float,
    drift_y: float,
    seed_off: float,
) -> np.ndarray:
    px = uv_x * (aspect_x * grid_scale) + drift_x * flow + seed_off
    py = uv_y * grid_scale + drift_y * flow + seed_off * 0.63
    cx = np.floor(px).astype(np.int32)
    cy = np.floor(py).astype(np.int32)
    fx = (px - cx).astype(np.float32)
    fy = (py - cy).astype(np.float32)

    present = _hash21(cx + 91, cy + 217)
    mask = present > 0.78

    ox = int(seed_off * 17.0)
    oy = int(seed_off * 31.0)
    rnd_x = _hash21(cx + ox, cy + oy)
    rnd_y = _hash21(cx + ox + 57, cy + oy + 113)

    phase = present * 62.83 + rnd_x * 19.0
    center_x = 0.22 + rnd_x * 0.56 + 0.07 * np.sin(t * 0.45 + phase)
    center_y = 0.22 + rnd_y * 0.56 + 0.07 * np.cos(t * 0.38 + phase * 1.3)

    dx = fx - center_x
    dy = fy - center_y
    d = np.sqrt(dx * dx + dy * dy)

    radius = 0.028 + (0.062 - 0.028) * rnd_y
    core = np.clip((radius - d) / np.maximum(radius * 0.85, 1e-4), 0.0, 1.0)
    core = core * core * (3.0 - 2.0 * core)
    halo = np.exp(-(d * d) / np.maximum(radius * radius * 5.5, 1e-5)) * 0.36
    twinkle = 0.45 + 0.55 * np.sin(t * (1.1 + rnd_x * 1.8) + phase)
    return np.where(mask, (core + halo) * twinkle * 0.78, 0.0).astype(np.float32)


def render_aurora_static_frame(
    width: int,
    height: int,
    palette: Sequence[QColor],
    *,
    time: float = 0.0,
    flow_phase: float = 0.0,
    overlay_color: QColor | None = None,
) -> QPixmap:
    """在 CPU 上渲染与 ``aurora.frag`` 视觉一致的极光光谱静态帧。"""
    if width <= 0 or height <= 0:
        return QPixmap()

    if not math.isfinite(time):
        time = 0.0
    if not math.isfinite(flow_phase):
        flow_phase = 0.0

    c_primary, c_second, c_accent, c_anchor, c_mid = _normalized_palette_rgb(palette)
    if overlay_color is None or not isinstance(overlay_color, QColor):
        overlay_color = QColor(0, 0, 0, 0)

    # 优先走 Rust spk_core 并行渲染快路径；不可用或失败时无感回退下面 Python/NumPy 路径。
    try:
        from sopeek.core.native.bridges.spk_core_bridge import get_spk_core_bridge

        bridge = get_spk_core_bridge()
        if bridge is not None:
            pal15 = [
                float(c_primary[0]), float(c_primary[1]), float(c_primary[2]),
                float(c_second[0]), float(c_second[1]), float(c_second[2]),
                float(c_accent[0]), float(c_accent[1]), float(c_accent[2]),
                float(c_anchor[0]), float(c_anchor[1]), float(c_anchor[2]),
                float(c_mid[0]), float(c_mid[1]), float(c_mid[2]),
            ]
            ov4 = (
                float(overlay_color.redF()),
                float(overlay_color.greenF()),
                float(overlay_color.blueF()),
                float(overlay_color.alphaF()),
            )
            native = bridge.render_aurora_frame(
                int(width), int(height), pal15, float(time), float(flow_phase), ov4
            )
            if native is not None:
                rw_n, rh_n, rgba_bytes = native
                image = QImage(
                    rgba_bytes, rw_n, rh_n, rw_n * 4, QImage.Format.Format_RGBA8888
                ).copy()
                pixmap = QPixmap.fromImage(image)
                if not pixmap.isNull():
                    if width == rw_n and height == rh_n:
                        return pixmap
                    return pixmap.scaled(
                        width,
                        height,
                        Qt.AspectRatioMode.IgnoreAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
    except Exception:  # noqa: BLE001 - 原生层异常一律回退 Python 实现
        pass

    rw, rh = _render_size(width, height)
    aspect = max(0.65, min(2.25, float(width) / max(1.0, float(height))))
    aspect_x = 1.0 + (aspect - 1.0) * 0.56

    # 与 QRhi D3D11 视口方向保持一致：屏幕顶部 v_uv.y=1，底部 v_uv.y=0
    xs = np.linspace(0.0, 1.0, rw, dtype=np.float32)
    ys = np.linspace(1.0, 0.0, rh, dtype=np.float32)
    uv_x, uv_y = np.meshgrid(xs, ys)

    p0_x = (uv_x - 0.5) * aspect_x
    p0_y = uv_y - 0.5

    noise_angle = time * (2.0 * math.pi / 20.0)
    noise_ox = math.sin(noise_angle) * 0.5
    noise_oy = math.cos(noise_angle) * 0.5

    # 1. 深邃夜空与氛围基底
    bg_mist = _fbm3(
        p0_x * 1.15 + noise_ox * 0.45 + flow_phase * 0.04,
        p0_y * 1.15 + noise_oy * 0.45 - flow_phase * 0.03,
    )
    v_grad = _smoothstep(0.0, 1.0, uv_y)
    deep_base = (
        c_anchor[None, None, :] * (0.42 + 0.20 * v_grad)[..., None]
    )
    mist_t = _smoothstep(0.25, 0.85, bg_mist)[..., None]
    sky_tint = (c_anchor * 0.58)[None, None, :] * (1.0 - mist_t) + (c_mid * 0.46)[
        None, None, :
    ] * mist_t
    col = deep_base * 0.45 + sky_tint * 0.55

    hx = (uv_x - 0.5) * 1.2
    hy = (uv_y - 0.42) * 1.5
    ambient_halo = np.exp(-(hx * hx + hy * hy) * 2.4)[..., None]
    col = col + ((c_primary * 0.55 + c_second * 0.45)[None, None, :] * ambient_halo * 0.14)

    # 2. 四层纵深「面性弯折蜿蜒」极光光谱帷幕
    ang = -0.11 + 0.04 * math.sin(flow_phase * 0.17)
    ca, sa = math.cos(ang), math.sin(ang)
    p_aur_x = ca * p0_x - sa * p0_y
    p_aur_y = sa * p0_x + ca * p0_y

    # Layer 1
    c1_core, c1_veil = _eval_aurora_curtain(
        p_aur_x, p_aur_y, uv_x, flow_phase * 0.68,
        -0.02, 1.05, 0.16, 0.58, 0.24, 1.3,
    )
    t1 = np.clip(uv_x * 0.7 + 0.15, 0.0, 1.0)[..., None]
    c_cur1 = c_mid[None, None, :] * (1.0 - t1) + c_second[None, None, :] * t1
    glow1 = c_cur1 * (c1_veil[..., None] * 0.46) + (
        c_cur1 * 0.55 + c_accent[None, None, :] * 0.45
    ) * (c1_core[..., None] * 0.36)

    # Layer 2
    c2_core, c2_veil = _eval_aurora_curtain(
        p_aur_x, p_aur_y, uv_x, flow_phase * 0.92 + 2.1,
        -0.11, 1.38, 0.18, 0.50, -0.20, 4.7,
    )
    t2 = _smoothstep(-0.15, 0.45, p_aur_y)[..., None]
    c_cur2_veil = c_primary[None, None, :] * (1.0 - t2) + c_mid[None, None, :] * t2
    c_cur2_core = (c_primary * 0.48 + c_accent * 0.52)[None, None, :]
    glow2 = c_cur2_veil * (c2_veil[..., None] * 0.58) + c_cur2_core * (
        c2_core[..., None] * 0.64
    )

    # Layer 3
    c3_core, c3_veil = _eval_aurora_curtain(
        p_aur_x, p_aur_y, uv_x, -flow_phase * 1.08 + 5.4,
        -0.19, 1.72, 0.15, 0.42, 0.30, 8.9,
    )
    t3 = _smoothstep(-0.22, 0.35, p_aur_y)[..., None]
    c_cur3_veil = c_second[None, None, :] * (1.0 - t3) + c_primary[None, None, :] * t3
    white = np.ones((1, 1, 3), dtype=np.float32)
    c_cur3_core = c_accent[None, None, :] * 0.76 + white * 0.24
    glow3 = c_cur3_veil * (c3_veil[..., None] * 0.62) + (
        c_second[None, None, :] * 0.35 + c_cur3_core * 0.65
    ) * (c3_core[..., None] * 0.78)

    # Layer 4
    c4_core, c4_veil = _eval_aurora_curtain(
        p_aur_x, p_aur_y, uv_x, flow_phase * 1.28 + 9.2,
        -0.27, 2.15, 0.11, 0.30, -0.28, 13.4,
    )
    c_cur4_veil = (c_accent * 0.50 + c_primary * 0.50)[None, None, :]
    c_cur4_core = c_accent[None, None, :] * 0.62 + white * 0.38
    glow4 = c_cur4_veil * (c4_veil[..., None] * 0.42) + c_cur4_core * (
        c4_core[..., None] * 0.68
    )

    aurora_sum = (glow1 + glow2 + glow3 + glow4) * 0.94
    lum_aur = (
        aurora_sum[..., 0] * 0.299
        + aurora_sum[..., 1] * 0.587
        + aurora_sum[..., 2] * 0.114
    )
    hot_core = (
        (c_accent[None, None, :] * 0.38 + white * 0.62)
        * _smoothstep(0.62, 1.85, lum_aur)[..., None]
        * 0.34
    )
    aurora_toned = (aurora_sum + hot_core) / (1.0 + (aurora_sum + hot_core) * 0.42)
    col = 1.0 - (1.0 - np.clip(col, 0.0, 1.0)) * (1.0 - np.clip(aurora_toned, 0.0, 1.0))

    # 3. 双层视差微细星尘粒子
    aurora_presence = np.clip(lum_aur * 0.85, 0.0, 1.0)[..., None]
    dust_far = _particle_layer(
        uv_x, uv_y, aspect_x, time, flow_phase, 13.5, 0.06, -0.10, 3.7
    )[..., None]
    dust_near = _particle_layer(
        uv_x, uv_y, aspect_x, time, flow_phase, 8.2, -0.08, -0.15, 11.3
    )[..., None]
    col = col + (c_accent[None, None, :] * 0.32 + white * 0.68) * dust_far * (
        0.28 + 0.38 * aurora_presence
    )
    col = col + (c_primary[None, None, :] * 0.42 + white * 0.58) * dust_near * (
        0.34 + 0.44 * aurora_presence
    )

    # 4. 色彩提纯 + S 曲线柔对比 + 光学暗角
    col = np.clip(col, 0.0, 1.0)
    luma = (
        col[..., 0] * 0.299 + col[..., 1] * 0.587 + col[..., 2] * 0.114
    )[..., None]
    col = np.clip(luma + (col - luma) * 1.18, 0.0, 1.0)
    scurve = col * col * (3.0 - 2.0 * col)
    col = col * 0.76 + scurve * 0.24

    vx = (uv_x - 0.5) * 1.06
    vy = (uv_y - 0.48) * 1.14
    vig = _smoothstep(1.12, 0.22, np.sqrt(vx * vx + vy * vy))[..., None]
    col = np.clip(col * (0.72 + (1.04 - 0.72) * vig), 0.0, 1.0)

    # 5. 主题半透明遮罩
    ov_a = float(overlay_color.alphaF())
    if ov_a > 0.0:
        ov_rgb = np.array(
            [overlay_color.redF(), overlay_color.greenF(), overlay_color.blueF()],
            dtype=np.float32,
        )[None, None, :]
        col = col * (1.0 - ov_a) + ov_rgb * ov_a

    # 打包为 QImage (RGBA8888)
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
