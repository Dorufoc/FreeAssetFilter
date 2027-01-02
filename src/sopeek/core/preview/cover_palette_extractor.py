"""封面主导色提取与流体背景角色化调色板构建。

Sopeek - 多功能文件预览与管理工具
Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

This program is free software: you can redistribute it and/or modify
it under the terms of the GNU Affero General Public License as published by
the Free Software Foundation, either version 3 of the License, or
(at your option) any later version.

This program is distributed in the hope that it will be useful,
but WITHOUT ANY WARRANTY; without even the implied warranty of
MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
GNU Affero General Public License for more details.

算法管线
--------
1. **居中裁剪下采样 + 空间权重**：缩放到 96x96，抑制最外圈 8% 装饰边框/白边
   并轻度偏重主体中心区域，防止白边、黑框或角落细边框喧宾夺主。
2. **OKLab / OKLCH 感知空间转换**：在感知均匀空间执行所有距离与明度计算，
   避免 RGB/HSV 下高明度黄色与低明度蓝色混为一谈。
3. **确定性网格预聚合 + 加权 K-Means**：无随机种子、结果 100% 确定性；
   用真实加权质心替代粗暴分桶下界，再合并感知近似聚类。
4. **面积占比 × 视觉显著性平衡 + 物理防脏混合**：用亚线性面积权重配合彩度与
   中心度打分，同时直接校验 sRGB 线性混合中点的色度保留率，避免红/绿等易脏
   配对进入基底渐变混出灰泥色。
5. **流体角色化 5 色雕塑（Role-Based Sculpting）**：严格对齐 GPU 着色器
   ``fluid.frag`` 的槽位分工——

   - ``slot 0`` (Primary)：主视觉基调色（基底中段 + 最大 Blob 0）
   - ``slot 1`` (Secondary)：与主色协调过渡的流动辅色（基底右下 + Blob 1）
   - ``slot 2`` (Luminous Accent)：通透流光/特征撞色亮点（独立 Blob 2，不污染基底）
   - ``slot 3`` (Deep Anchor)：带色相底蕴的深邃锚定色（基底左上 + Blob 3）
   - ``slot 4`` (Atmospheric Mid)：柔和过渡氛围色（CPU 8-blob 与封面遮罩辅助）

   结合自然光影色相偏移（阴影远离泥黄/泥绿、高光顺向提亮）、自适应封面情绪
   基调、色域内二分映射与黑白/微色相极简封面独立丝绸色阶通道，使深色/浅色
   主题下均呈现层次分明、干净高级的流体光影质感。
"""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QImage

__all__ = [
    "extract_cover_palette",
    "extract_palette_from_qimage",
]

# 下采样分析边长（保留精细插画/花朵/霓虹细节，同时保持单张 <10ms）
_SAMPLE_SIZE = 96

# 预聚合网格分辨率与聚类数
_GRID_L = 18
_GRID_AB = 22
_KMEANS_CLUSTERS = 10
_KMEANS_ITERS = 12
_MERGE_DELTA_E = 0.075

# 无彩色/低饱和判断阈值（OKLCH Chroma）
_CHROMA_CLEAR = 0.040
_CHROMA_PASTEL = 0.022

# 最小有效面积占比（过滤孤立噪点与极小杂色）
_MIN_CLUSTER_SHARE = 0.008
_MIN_PRIMARY_SHARE = 0.018

# 预计算的空间权重矩阵缓存（96x96 只算一次）
_SPATIAL_WEIGHTS_CACHE: tuple[np.ndarray, np.ndarray] | None = None


@dataclass(frozen=True)
class _Cluster:
    """OKLab 空间中的一个色彩聚类。"""

    L: float
    a: float
    b: float
    C: float
    H: float  # degrees in [0, 360)
    share: float  # 占全图总空间权重的比例 [0, 1]
    raw_share: float  # 占全图有效像素数量的比例 [0, 1]
    centrality: float  # 平均中心度 [0, 1]，边缘细框接近 0，主体中心接近 1


# ---------------------------------------------------------------------------
# 空间权重
# ---------------------------------------------------------------------------


def _get_spatial_maps() -> tuple[np.ndarray, np.ndarray]:
    """返回 ``(spatial_weight, centrality)`` 两个 ``(_SAMPLE_SIZE, _SAMPLE_SIZE)`` 矩阵。"""
    global _SPATIAL_WEIGHTS_CACHE
    if _SPATIAL_WEIGHTS_CACHE is not None:
        return _SPATIAL_WEIGHTS_CACHE

    coords = (np.arange(_SAMPLE_SIZE, dtype=np.float32) + 0.5) / _SAMPLE_SIZE
    uu, vv = np.meshgrid(coords, coords)

    # 距四条边的归一化距离，外圈 8% 平滑衰减到 0.22，抑制常见单曲白边/黑边/荧光细框
    edge = np.minimum(np.minimum(uu, 1.0 - uu), np.minimum(vv, 1.0 - vv))
    border_t = np.clip(edge / 0.08, 0.0, 1.0)
    border_smooth = border_t * border_t * (3.0 - 2.0 * border_t)
    border_factor = 0.22 + 0.78 * border_smooth

    # 温和的中心重心增益
    r2 = (uu - 0.5) ** 2 + (vv - 0.5) ** 2
    center_gain = 1.0 + 0.35 * np.exp(-r2 / 0.22)
    spatial_weight = (border_factor * center_gain).astype(np.float32)

    # 独立中心度指标 [0, 1]：用于识别“只存在于最外圈细边框的刺眼颜色”
    edge_c = np.clip(edge / 0.14, 0.0, 1.0)
    centrality = (edge_c * (0.55 + 0.45 * np.exp(-r2 / 0.30))).astype(np.float32)

    _SPATIAL_WEIGHTS_CACHE = (spatial_weight, centrality)
    return _SPATIAL_WEIGHTS_CACHE


# ---------------------------------------------------------------------------
# sRGB <-> OKLab / OKLCH 色彩空间转换
# ---------------------------------------------------------------------------


def _srgb_to_linear_np(c: np.ndarray) -> np.ndarray:
    """将 sRGB [0, 1] 向量转换为线性光 RGB。"""
    return np.where(c <= 0.04045, c / 12.92, np.power((c + 0.055) / 1.055, 2.4))


def _srgb_to_linear_scalar(c: float) -> float:
    c = max(0.0, min(1.0, c))
    return c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4


def _rgb_to_oklab_np(rgb: np.ndarray) -> np.ndarray:
    """将 ``(N, 3)`` sRGB [0, 1] 数组向量化转换为 ``(N, 3)`` OKLab ``(L, a, b)``。"""
    lin = _srgb_to_linear_np(rgb)
    r, g, b = lin[:, 0], lin[:, 1], lin[:, 2]

    l = 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b
    m = 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b
    s = 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b

    l_ = np.cbrt(np.maximum(l, 0.0))
    m_ = np.cbrt(np.maximum(m, 0.0))
    s_ = np.cbrt(np.maximum(s, 0.0))

    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    A = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    B = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return np.stack([L, A, B], axis=-1).astype(np.float32)


def _srgb_scalar_to_oklab(sr: float, sg: float, sb: float) -> tuple[float, float, float]:
    """将单个 sRGB [0, 1] 转换为 OKLab ``(L, a, b)``。"""
    r = _srgb_to_linear_scalar(sr)
    g = _srgb_to_linear_scalar(sg)
    b = _srgb_to_linear_scalar(sb)

    l = max(0.0, 0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b)
    m = max(0.0, 0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b)
    s = max(0.0, 0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b)

    l_ = l ** (1.0 / 3.0)
    m_ = m ** (1.0 / 3.0)
    s_ = s ** (1.0 / 3.0)

    L = 0.2104542553 * l_ + 0.7936177850 * m_ - 0.0040720468 * s_
    A = 1.9779984951 * l_ - 2.4285922050 * m_ + 0.4505937099 * s_
    B = 0.0259040371 * l_ + 0.7827717662 * m_ - 0.8086757660 * s_
    return (L, A, B)


def _oklab_to_linear_rgb(L: float, a: float, b: float) -> tuple[float, float, float]:
    """将单个 OKLab 颜色转换为线性光 RGB（可能越界）。"""
    l_ = L + 0.3963377774 * a + 0.2158037573 * b
    m_ = L - 0.1055613458 * a - 0.0638541728 * b
    s_ = L - 0.0894841775 * a - 1.2914855480 * b

    l = l_ * l_ * l_
    m = m_ * m_ * m_
    s = s_ * s_ * s_

    r = +4.0767416621 * l - 3.3077115913 * m + 0.2309699292 * s
    g = -1.2684380046 * l + 2.6097574011 * m - 0.3413193965 * s
    b_out = -0.0041960863 * l - 0.7034186147 * m + 1.7076147010 * s
    return (r, g, b_out)


def _in_srgb_gamut(r: float, g: float, b: float) -> bool:
    eps = 1e-4
    return -eps <= r <= 1.0 + eps and -eps <= g <= 1.0 + eps and -eps <= b <= 1.0 + eps


def _linear_to_srgb(c: float) -> float:
    c = max(0.0, min(1.0, c))
    if c <= 0.0031308:
        return 12.92 * c
    return 1.055 * (c ** (1.0 / 2.4)) - 0.055


def _oklch_to_srgb_tuple(L: float, C: float, H_deg: float) -> tuple[float, float, float]:
    """将 OKLCH 映射为色域内 sRGB ``(r, g, b) ∈ [0, 1]^3``（保持 L 与 H 不偏）。"""
    L = max(0.0, min(1.0, float(L)))
    C = max(0.0, float(C))
    rad = math.radians(H_deg % 360.0)
    cos_h = math.cos(rad)
    sin_h = math.sin(rad)

    r, g, b = _oklab_to_linear_rgb(L, C * cos_h, C * sin_h)
    if not _in_srgb_gamut(r, g, b) and C > 1e-5:
        lo, hi = 0.0, C
        for _ in range(14):
            mid = 0.5 * (lo + hi)
            rm, gm, bm = _oklab_to_linear_rgb(L, mid * cos_h, mid * sin_h)
            if _in_srgb_gamut(rm, gm, bm):
                lo = mid
            else:
                hi = mid
        r, g, b = _oklab_to_linear_rgb(L, lo * cos_h, lo * sin_h)

    return (_linear_to_srgb(r), _linear_to_srgb(g), _linear_to_srgb(b))


def _oklch_to_qcolor(L: float, C: float, H_deg: float) -> QColor:
    """将 OKLCH 映射为色域内 ``QColor``。"""
    sr, sg, sb = _oklch_to_srgb_tuple(L, C, H_deg)
    return QColor(
        max(0, min(255, round(sr * 255.0))),
        max(0, min(255, round(sg * 255.0))),
        max(0, min(255, round(sb * 255.0))),
    )


def _oklch_to_oklab(L: float, C: float, H_deg: float) -> tuple[float, float, float]:
    rad = math.radians(H_deg % 360.0)
    return (L, C * math.cos(rad), C * math.sin(rad))


def _delta_e(c1: tuple[float, float, float], c2: tuple[float, float, float]) -> float:
    return math.sqrt((c1[0] - c2[0]) ** 2 + (c1[1] - c2[1]) ** 2 + (c1[2] - c2[2]) ** 2)


def _hue_diff(h1: float, h2: float) -> float:
    """两色相角的最小圆周夹角，范围 ``[0, 180]``。"""
    d = abs((h1 - h2) % 360.0)
    return min(d, 360.0 - d)


def _hue_blend(h1: float, h2: float, t: float) -> float:
    """沿较短弧在两个色相角间插值。"""
    diff = ((h2 - h1 + 180.0) % 360.0) - 180.0
    return (h1 + diff * t) % 360.0


def _max_chroma_for_lh(L: float, H_deg: float) -> float:
    """给定明度 L 与色相 H，二分求 sRGB 色域允许的最大 OKLCH 色度。"""
    L = max(0.01, min(0.99, L))
    rad = math.radians(H_deg % 360.0)
    cos_h, sin_h = math.cos(rad), math.sin(rad)
    lo, hi = 0.0, 0.36
    for _ in range(12):
        mid = 0.5 * (lo + hi)
        r, g, b = _oklab_to_linear_rgb(L, mid * cos_h, mid * sin_h)
        if _in_srgb_gamut(r, g, b):
            lo = mid
        else:
            hi = mid
    return lo


def _mix_chroma_retention(
    c1: tuple[float, float, float],
    c2: tuple[float, float, float],
) -> float:
    """计算两个 OKLCH 颜色在 sRGB 线性 ``mix(0.5)`` 时的色度保留率。

    着色器 ``fluid.frag`` 在 sRGB 空间对 ``u_palette`` 执行线性混合。
    若红与绿等易发泥组合直接相邻混合，中点色度会骤降（保留率 < 0.55），
    视觉上呈现发灰发棕的脏过渡带。
    """
    mean_c = 0.5 * (c1[1] + c2[1])
    if mean_c < 0.03:
        return 1.0
    r1, g1, b1 = _oklch_to_srgb_tuple(*c1)
    r2, g2, b2 = _oklch_to_srgb_tuple(*c2)
    _, ma, mb = _srgb_scalar_to_oklab(0.5 * (r1 + r2), 0.5 * (g1 + g2), 0.5 * (b1 + b2))
    return math.hypot(ma, mb) / max(mean_c, 1e-6)


# ---------------------------------------------------------------------------
# 美术光影色相规律（防暗泥黄 / 自然高光 / 自然阴影）
# ---------------------------------------------------------------------------


def _anti_mud_hue_shift(L: float, H: float, C: float) -> float:
    """修正中暗部黄/黄绿区间容易呈现土黄或橄榄泥色的视觉缺陷。

    人眼对 ``L < 0.66`` 且 ``H ∈ [68°, 124°]`` 的高色度色相极易感知为
    脏橄榄/土棕；暖黄侧顺滑向温暖焦糖琥珀橙偏移，黄绿侧顺滑向清澈翡翠绿偏移。
    """
    H = H % 360.0
    if L >= 0.66 or C < 0.020 or not (68.0 <= H <= 126.0):
        return H

    dark_strength = _clamp((0.66 - L) / 0.34, 0.0, 1.0)
    if H < 98.0:
        # 暖黄/土黄 → 温暖焦糖/琥珀红橙 (44°..58°)
        target = 46.0 + (H - 68.0) * 0.32
        return _hue_blend(H, target, dark_strength * 0.82)
    # 黄绿/暗橄榄 → 清澈森林翡翠绿 (136°..148°)
    target = 140.0 + (H - 98.0) * 0.22
    return _hue_blend(H, target, dark_strength * 0.78)


def _highlight_hue_shift(H: float) -> float:
    """遵循自然光影规律，由主色相推导更通透的高光邻近色相。

    红色向暖橙/炽金偏移（绝不向玫红/芭比粉偏移）；冷蓝向通透冰青偏移。
    """
    H = H % 360.0
    if H < 45.0 or H >= 338.0:
        # 红 / 深绯红 → 暖朱红/炽橙（如《紅蓮華》《怪物》《絆ノ奇跡》）
        return (H + 24.0) % 360.0
    if H < 100.0:
        # 橙 / 琥珀 → 明金黄
        return (H + 16.0) % 360.0
    if H < 165.0:
        # 绿 → 清爽青翠/薄荷（避开刺眼荧光黄绿）
        return (H + 22.0) % 360.0
    if H < 275.0:
        # 青 / 蓝 → 通透冰青/天蓝
        return (H - 22.0) % 360.0
    # 紫 / 蓝紫 → 柔光紫罗兰/粉紫
    return (H + 22.0) % 360.0


def _shadow_hue_shift(H: float) -> float:
    """遵循自然光影规律，由主色相推导沉稳且带色相底蕴的深色锚点色相。"""
    H = H % 360.0
    if H < 38.0 or H >= 340.0:
        # 红 → 深酒红
        return (H - 12.0) % 360.0
    if H < 98.0:
        # 橙 / 金黄 → 深焦糖琥珀红（绝不跌入暗土黄）
        return max(32.0, H - 28.0)
    if H < 155.0:
        # 绿 → 深松绿/森林青
        return (H + 24.0) % 360.0
    if H < 250.0:
        # 青 / 蓝 → 深海靛蓝
        return (H + 18.0) % 360.0
    # 紫 / 洋红 → 深午夜紫蓝
    return (H - 18.0) % 360.0


# ---------------------------------------------------------------------------
# 确定性 OKLab 聚类
# ---------------------------------------------------------------------------


def _extract_clusters(
    oklab: np.ndarray,
    weights: np.ndarray,
    centralities: np.ndarray,
) -> list[_Cluster]:
    """在 OKLab 空间执行预聚合 + 确定性加权 K-Means + 近似聚类合并。"""
    total_w = float(weights.sum())
    total_n = float(len(weights))
    if total_w <= 0.0 or total_n <= 0.0:
        return []

    # 1) 细粒度网格预聚合，保留每格真实加权均值（无下界暗偏）
    li = np.clip((oklab[:, 0] * _GRID_L).astype(np.int32), 0, _GRID_L - 1)
    ai = np.clip(((oklab[:, 1] + 0.36) / 0.72 * _GRID_AB).astype(np.int32), 0, _GRID_AB - 1)
    bi = np.clip(((oklab[:, 2] + 0.36) / 0.72 * _GRID_AB).astype(np.int32), 0, _GRID_AB - 1)
    keys = (li * _GRID_AB + ai) * _GRID_AB + bi

    uniq_keys, inv = np.unique(keys, return_inverse=True)
    m = len(uniq_keys)

    bw = np.bincount(inv, weights=weights, minlength=m).astype(np.float64)
    bn = np.bincount(inv, minlength=m).astype(np.float64)
    bL = np.bincount(inv, weights=oklab[:, 0] * weights, minlength=m) / np.maximum(bw, 1e-12)
    bA = np.bincount(inv, weights=oklab[:, 1] * weights, minlength=m) / np.maximum(bw, 1e-12)
    bB = np.bincount(inv, weights=oklab[:, 2] * weights, minlength=m) / np.maximum(bw, 1e-12)
    bC_cent = np.bincount(inv, weights=centralities * weights, minlength=m) / np.maximum(bw, 1e-12)

    pts = np.stack([bL, bA, bB], axis=-1)
    b_chroma = np.hypot(bA, bB)

    k = min(_KMEANS_CLUSTERS, m)
    if k <= 0:
        return []

    # 2) 确定性种子初始化：兼顾高占比主色与鲜明特征色
    salience_w = np.power(bw / total_w, 0.55) * (0.45 + 3.0 * np.minimum(b_chroma, 0.24))
    seed_indices: list[int] = [int(np.argmax(salience_w))]
    min_dist_sq = np.full(m, np.inf, dtype=np.float64)

    for _ in range(1, k):
        last_pt = pts[seed_indices[-1]]
        diff = pts - last_pt
        d2 = np.sum(diff * diff, axis=1)
        min_dist_sq = np.minimum(min_dist_sq, d2)
        score = min_dist_sq * salience_w
        score[seed_indices] = -1.0
        next_idx = int(np.argmax(score))
        if score[next_idx] <= 0.0:
            break
        seed_indices.append(next_idx)

    centers = pts[seed_indices].copy()
    k = len(centers)

    # 3) 加权 K-Means 迭代
    labels = np.zeros(m, dtype=np.int32)
    for it in range(_KMEANS_ITERS):
        diff = pts[:, None, :] - centers[None, :, :]
        dist_sq = np.sum(diff * diff, axis=2)
        new_labels = np.argmin(dist_sq, axis=1).astype(np.int32)
        if it > 0 and np.array_equal(new_labels, labels):
            break
        labels = new_labels

        for ci in range(k):
            mask = labels == ci
            if not np.any(mask):
                continue
            w_sub = bw[mask]
            w_sum = float(w_sub.sum())
            if w_sum > 0.0:
                centers[ci] = (pts[mask] * w_sub[:, None]).sum(axis=0) / w_sum

    # 4) 汇总每个聚类属性
    raw_clusters: list[_Cluster] = []
    for ci in range(k):
        mask = labels == ci
        if not np.any(mask):
            continue
        w_sub = bw[mask]
        w_sum = float(w_sub.sum())
        if w_sum <= 0.0:
            continue
        n_sum = float(bn[mask].sum())
        mean_lab = (pts[mask] * w_sub[:, None]).sum(axis=0) / w_sum
        mean_cent = float((bC_cent[mask] * w_sub).sum() / w_sum)
        L_v, a_v, b_v = float(mean_lab[0]), float(mean_lab[1]), float(mean_lab[2])
        C_v = math.hypot(a_v, b_v)
        H_v = math.degrees(math.atan2(b_v, a_v)) % 360.0
        raw_clusters.append(
            _Cluster(
                L=L_v,
                a=a_v,
                b=b_v,
                C=C_v,
                H=H_v,
                share=w_sum / total_w,
                raw_share=n_sum / total_n,
                centrality=mean_cent,
            )
        )

    # 5) 贪心合并感知距离过近的聚类（按权重从大到小吸收）
    #    注意：不同色相的柔和淡彩（如珍珠彩虹封面里的淡粉 vs 淡青，C≈0.04）
    #    欧氏距离虽小，但合并会互相抵消成死灰；因此仅允许同色相或同为无彩色合并。
    raw_clusters.sort(key=lambda c: c.share, reverse=True)
    mean_c_all = sum(c.C * c.share for c in raw_clusters)
    merge_de = 0.042 if mean_c_all < 0.045 else _MERGE_DELTA_E
    merged: list[_Cluster] = []
    for cand in raw_clusters:
        absorbed = False
        for idx, base in enumerate(merged):
            de = _delta_e((cand.L, cand.a, cand.b), (base.L, base.a, base.b))
            if de >= merge_de:
                continue
            both_neutral = base.C < 0.020 and cand.C < 0.020
            same_hue = _hue_diff(base.H, cand.H) < 28.0
            if not (both_neutral or same_hue):
                continue
            w1, w2 = base.share, cand.share
            wt = w1 + w2
            nL = (base.L * w1 + cand.L * w2) / wt
            na = (base.a * w1 + cand.a * w2) / wt
            nb = (base.b * w1 + cand.b * w2) / wt
            nC = math.hypot(na, nb)
            nH = math.degrees(math.atan2(nb, na)) % 360.0
            ncent = (base.centrality * w1 + cand.centrality * w2) / wt
            merged[idx] = _Cluster(
                L=nL,
                a=na,
                b=nb,
                C=nC,
                H=nH,
                share=wt,
                raw_share=base.raw_share + cand.raw_share,
                centrality=ncent,
            )
            absorbed = True
            break
        if not absorbed:
            merged.append(cand)

    return merged


# ---------------------------------------------------------------------------
# 角色选色与流体雕塑
# ---------------------------------------------------------------------------


def _clamp(val: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, val))


def _build_monochrome_palette(
    oklab: np.ndarray,
    weights: np.ndarray,
) -> list[QColor]:
    """为黑白/微色相极简封面构造高级石墨/银灰 5 色丝绸色阶。

    通过统计彩度最高的 15% 像素的矢量均值，既能为真正的黑白封面保持纯粹
    高级中性灰，又能为白底冰蓝线稿等微色相极简封面保留清雅底色倾向。
    """
    w_sum = float(weights.sum())
    mean_L = float((oklab[:, 0] * weights).sum() / max(w_sum, 1e-12))

    chromas = np.hypot(oklab[:, 1], oklab[:, 2])
    thresh = float(np.percentile(chromas, 85))
    top_mask = chromas >= max(thresh, 1e-6)
    if np.any(top_mask):
        tw = weights[top_mask]
        tw_sum = float(tw.sum())
        top_a = float((oklab[top_mask, 1] * tw).sum() / max(tw_sum, 1e-12))
        top_b = float((oklab[top_mask, 2] * tw).sum() / max(tw_sum, 1e-12))
        # 矢量均值长度反映这些像素色相是否一致（杂色会互相抵消，单色线稿会保留）
        top_vec_C = math.hypot(top_a, top_b)
    else:
        top_a, top_b, top_vec_C = 0.0, 0.0, 0.0

    if top_vec_C >= 0.013:
        tint_H = math.degrees(math.atan2(top_b, top_a)) % 360.0
        tint_C = _clamp(top_vec_C * 1.15, 0.014, 0.036)
    else:
        tint_H = 250.0
        tint_C = 0.003

    if mean_L >= 0.56:
        # 偏白极简封面（如黑字白底 / 白底冰蓝线稿）：清雅银灰丝绸，不惨白不发乌
        target_Ls = (0.60, 0.48, 0.76, 0.36, 0.54)
    elif mean_L <= 0.30:
        # 偏黑极简封面（如白字黑底）：深邃炭黑 + 月光银灰流光，不死黑
        target_Ls = (0.35, 0.47, 0.61, 0.22, 0.41)
    else:
        # 均衡黑白摄影封面：沉稳宽广的石墨到银灰层次
        target_Ls = (0.46, 0.36, 0.66, 0.24, 0.52)

    palette: list[QColor] = []
    for i, L_val in enumerate(target_Ls):
        h_i = _shadow_hue_shift(tint_H) if (i == 3 and tint_C >= 0.014) else tint_H
        h_i = _anti_mud_hue_shift(L_val, h_i, tint_C)
        c_scale = 0.85 if i == 3 else (1.10 if i == 2 else 1.0)
        palette.append(_oklch_to_qcolor(L_val, tint_C * c_scale, h_i))
    return palette


def _cluster_usability(c: _Cluster, has_rich_color: bool) -> float:
    """计算聚类作为彩色流体主色的视觉可用性因子。"""
    luma_pen = 1.0
    if has_rich_color:
        if c.L < 0.16:
            luma_pen = 0.14 + 0.86 * (c.L / 0.16) ** 2
        elif c.L > 0.90 and c.C < 0.045:
            luma_pen = 0.12
        elif c.L > 0.86 and c.C < 0.035:
            luma_pen = 0.25

        if c.C < 0.022:
            chroma_factor = 0.14
        elif c.C < 0.045:
            t = (c.C - 0.022) / (0.045 - 0.022)
            chroma_factor = 0.14 + 0.66 * t
        else:
            chroma_factor = 0.80 + 2.40 * min(c.C, 0.24) / 0.24
    else:
        if c.L < 0.14 or (c.L > 0.92 and c.C < 0.025):
            luma_pen = 0.25
        chroma_factor = 0.30 + 3.40 * min(c.C, 0.14) / 0.14

    cent_factor = 0.45 + 0.55 * min(1.0, c.centrality / 0.65)
    return luma_pen * chroma_factor * cent_factor


def _primary_score(c: _Cluster, has_rich_color: bool) -> float:
    """主视觉基调色综合评分：平衡面积占比与视觉显著性。"""
    if c.share < _MIN_CLUSTER_SHARE:
        return 0.0
    area_term = c.share ** 0.58
    if c.raw_share < _MIN_PRIMARY_SHARE:
        area_term *= (c.raw_share / _MIN_PRIMARY_SHARE) ** 0.8
    mid_bonus = 1.0 if 0.24 <= c.L <= 0.80 else 0.78
    return area_term * _cluster_usability(c, has_rich_color) * mid_bonus


def _sculpt_chroma(
    raw_C: float,
    L: float,
    H: float,
    min_C: float,
    max_C: float,
    pastel_mood: bool,
    airy_pastel: bool = False,
) -> float:
    """温和提纯并限幅色度，防止过灰、发泥或过曝刺眼。"""
    gamut_max = _max_chroma_for_lh(L, H)
    # 荧光黄绿区域视觉刺激极强，适当收紧上限更显高级
    if 95.0 <= H <= 155.0:
        max_C = min(max_C, 0.140)
    cap = min(max_C, gamut_max * 0.85)
    floor = min(min_C, cap * 0.85)

    if airy_pastel:
        # 珍珠淡彩类封面（如《色香水》）：轻柔润色，绝不强行拔高变土黄/脏绿
        boosted = raw_C * 1.15 + 0.012
    elif pastel_mood:
        boosted = raw_C * 1.24 + 0.018
    else:
        boosted = raw_C * 1.12 + 0.015

    return max(floor, min(cap, boosted))


def _build_chromatic_palette(
    clusters: list[_Cluster],
    chromatic_ratio: float,
    mean_L: float,
    mean_C_weighted: float,
) -> list[QColor]:
    """基于聚类结果执行角色选色与流体雕塑，生成 5 色调色板。"""
    has_rich_color = chromatic_ratio >= 0.06
    # 极清透的珍珠淡彩封面（高明度 + 低平均彩度，如《色香水》）
    airy_pastel = mean_L >= 0.72 and mean_C_weighted < 0.055
    pastel_mood = airy_pastel or (mean_L >= 0.64 and mean_C_weighted < 0.09) or (not has_rich_color)
    dark_mood = mean_L <= 0.34 and not pastel_mood

    valid = [c for c in clusters if c.share >= _MIN_CLUSTER_SHARE]
    if not valid:
        valid = sorted(clusters, key=lambda c: c.share, reverse=True)

    # ── 1. 选择 Slot 0 (Primary Dominant) ─────────────────────────────
    scored = sorted(
        valid,
        key=lambda c: _primary_score(c, has_rich_color),
        reverse=True,
    )
    primary = scored[0]

    if primary.C < 0.028 and (has_rich_color or airy_pastel):
        min_c_req = 0.045 if has_rich_color else 0.026
        min_share_req = 0.025 if has_rich_color else 0.015
        for cand in scored[1:]:
            if cand.C >= min_c_req and cand.raw_share >= min_share_req:
                primary = cand
                break

    # ── 2. 选择 Slot 1 (Secondary Flow) ───────────────────────────────
    # 使用物理 sRGB 中点色度保留率严格规避红/绿等易在基底渐变里混出脏泥的配对
    secondary: _Cluster | None = None
    best_sec_score = -1.0
    min_pair_de = 0.055 if airy_pastel else 0.11
    p_lch_probe = (
        _clamp(primary.L, 0.38, 0.68),
        max(primary.C, 0.06),
        primary.H,
    )
    for cand in valid:
        if cand is primary:
            continue
        if cand.raw_share < 0.015:
            continue
        de = _delta_e((cand.L, cand.a, cand.b), (primary.L, primary.a, primary.b))
        hd = _hue_diff(cand.H, primary.H)
        if de < min_pair_de:
            continue
        if hd < 22.0 and abs(cand.L - primary.L) < 0.12:
            continue
        if (has_rich_color or airy_pastel) and cand.C < 0.022 and (cand.L > 0.86 or cand.L < 0.14):
            continue

        base_s = _primary_score(cand, has_rich_color)
        c_lch_probe = (_clamp(cand.L, 0.34, 0.70), max(cand.C, 0.06), cand.H)
        retention = _mix_chroma_retention(p_lch_probe, c_lch_probe)

        if retention < 0.56:
            # 基底直接混合会明显发灰发泥：强力降权，留给 Slot 2 独立 Blob 呈现
            harmony = 0.28 * (retention / 0.56)
        elif retention < 0.72:
            harmony = 0.72
        elif 22.0 <= hd <= 115.0:
            harmony = 1.30
        else:
            harmony = 1.00

        dist_bonus = min(1.35, 0.75 + de * 2.2)
        s = base_s * harmony * dist_bonus
        if s > best_sec_score:
            best_sec_score = s
            secondary = cand

    # 若唯一候选辅色在基底中严重脏混合（如红+绿双色图），不强行塞入基底 Slot 1，
    # 改由同色系协调辅色承担 Slot 1，把撞色交给独立 Blob Slot 2！
    if secondary is not None:
        sec_ret = _mix_chroma_retention(
            p_lch_probe,
            (_clamp(secondary.L, 0.34, 0.70), max(secondary.C, 0.06), secondary.H),
        )
        if sec_ret < 0.50:
            secondary = None

    # ── 3. 选择 Slot 2 (Luminous Accent / Highlight) ──────────────────
    accent: _Cluster | None = None
    best_acc_score = -1.0
    chosen_so_far = [primary] + ([secondary] if secondary is not None else [])
    for cand in valid:
        if cand in chosen_so_far:
            continue
        if cand.raw_share < 0.010:
            continue
        if cand.centrality < 0.22 and cand.raw_share < 0.06:
            continue
        min_de = min(
            _delta_e((cand.L, cand.a, cand.b), (ch.L, ch.a, ch.b))
            for ch in chosen_so_far
        )
        if min_de < (0.048 if airy_pastel else 0.10):
            continue
        if (has_rich_color or airy_pastel) and cand.C < 0.024:
            continue

        area_t = cand.share ** 0.45
        vivid_t = 0.35 + 3.2 * min(cand.C, 0.24) / 0.24
        bright_t = 0.65 + 0.65 * _clamp((cand.L - 0.15) / 0.65, 0.0, 1.0)
        cent_t = 0.50 + 0.50 * min(1.0, cand.centrality / 0.60)
        dist_t = min(1.4, 0.75 + min_de * 2.0)
        # 优先选择与 Primary 过渡更清澈的特征亮色（轻微防脏倾向，但不一刀切撞色）
        ret_p = _mix_chroma_retention(
            p_lch_probe,
            (_clamp(cand.L, 0.55, 0.78), max(cand.C, 0.06), cand.H),
        )
        clean_t = 0.72 + 0.38 * _clamp(ret_p, 0.0, 1.0)
        s = area_t * vivid_t * bright_t * cent_t * dist_t * clean_t
        if s > best_acc_score:
            best_acc_score = s
            accent = cand

    # ── 4. 选择 Slot 3 (Deep Anchor) ──────────────────────────────────
    # Slot 3 在基底左上直接与 Slot 0 (Primary) 混合，也须避免与 Primary 脏混合！
    anchor: _Cluster | None = None
    best_anc_score = -1.0
    for cand in valid:
        if cand is primary:
            continue
        if cand.L > 0.48:
            continue
        if cand.raw_share < 0.018:
            continue
        if has_rich_color and cand.C < 0.020 and cand.L < 0.16:
            continue
        ret_p = _mix_chroma_retention(
            p_lch_probe,
            (_clamp(cand.L, 0.22, 0.38), max(cand.C, 0.05), cand.H),
        )
        if ret_p < 0.54:
            continue
        area_t = cand.share ** 0.50
        depth_t = max(0.35, 1.0 - abs(cand.L - 0.28) * 2.2)
        chroma_t = 0.45 + 2.2 * min(cand.C, 0.14) / 0.14
        hd = _hue_diff(cand.H, primary.H)
        hue_t = 1.20 if hd <= 85.0 else 0.80
        s = area_t * depth_t * chroma_t * hue_t
        if s > best_anc_score:
            best_anc_score = s
            anchor = cand

    # ── 5. 情绪自适应的目标明度/色度雕塑（OKLCH） ─────────────────────
    if airy_pastel:
        mood_shift = 0.085
    elif pastel_mood:
        mood_shift = 0.045
    elif dark_mood:
        mood_shift = -0.045
    else:
        mood_shift = 0.0

    # Slot 0: Primary
    p_L = _clamp(
        primary.L * 0.55 + (0.52 + mood_shift) * 0.45,
        0.40 + mood_shift,
        0.62 + mood_shift,
    )
    p_H = _anti_mud_hue_shift(p_L, primary.H, primary.C)
    p_C = _sculpt_chroma(
        primary.C,
        p_L,
        p_H,
        min_C=0.036 if airy_pastel else (0.045 if pastel_mood else 0.055),
        max_C=0.095 if airy_pastel else (0.135 if pastel_mood else 0.175),
        pastel_mood=pastel_mood,
        airy_pastel=airy_pastel,
    )

    # Slot 3: Deep Anchor（深邃且带色相底蕴，绝不发泥黄）
    if anchor is not None and anchor.C >= 0.024 and not airy_pastel:
        d_raw_H = anchor.H
        d_raw_C = anchor.C
        d_raw_L = anchor.L
    elif secondary is not None and secondary.L < primary.L - 0.06 and secondary.C >= 0.024 and not airy_pastel:
        d_raw_H = secondary.H
        d_raw_C = secondary.C * 0.90
        d_raw_L = secondary.L * 0.65
    else:
        d_raw_H = _shadow_hue_shift(p_H)
        d_raw_C = p_C * (0.85 if airy_pastel else 0.78)
        d_raw_L = 0.28 + mood_shift * 0.8

    d_lo = 0.30 if airy_pastel else 0.21
    d_hi = 0.44 if airy_pastel else (0.36 + max(0.0, mood_shift))
    d_L = _clamp(d_raw_L * 0.45 + (0.27 + mood_shift * 0.85) * 0.55, d_lo, d_hi)
    d_L = max(d_lo, min(d_L, p_L - 0.14))
    d_H = _anti_mud_hue_shift(d_L, d_raw_H, max(d_raw_C, 0.04))
    d_C = _sculpt_chroma(
        d_raw_C,
        d_L,
        d_H,
        min_C=0.032 if airy_pastel else (0.038 if pastel_mood else 0.044),
        max_C=0.085 if airy_pastel else 0.125,
        pastel_mood=pastel_mood,
        airy_pastel=airy_pastel,
    )

    # Slot 1: Secondary
    if secondary is not None and secondary is not anchor:
        s_raw_H = secondary.H
        s_raw_C = secondary.C
        s_L = _clamp(
            secondary.L * 0.58 + (0.50 + mood_shift) * 0.42,
            0.36 + max(0.0, mood_shift * 0.6),
            0.74 if (72.0 <= s_raw_H <= 112.0 and secondary.L >= 0.72) else (0.68 + max(0.0, mood_shift)),
        )
        # 原本明亮的柠檬金黄（如 #04 fhána）保留通透亮金明度，避免压暗变橄榄泥
        if 72.0 <= s_raw_H <= 112.0 and secondary.L >= 0.72:
            s_L = max(s_L, 0.68)
        s_H = _anti_mud_hue_shift(s_L, s_raw_H, s_raw_C)
        if _hue_diff(p_H, s_H) < 28.0 and abs(s_L - p_L) < 0.12:
            s_L = _clamp(p_L + (0.13 if p_L < 0.54 else -0.13), 0.36, 0.74)
    else:
        # 单色系或红绿强冲突封面：顺滑向自然协调方向派生流动辅色
        analog_shift = 26.0 if (p_H < 180.0 or p_H > 320.0) else -26.0
        s_L = _clamp(p_L + (0.09 if p_L < 0.52 else -0.09), 0.38, 0.70)
        s_H = _anti_mud_hue_shift(s_L, (p_H + analog_shift) % 360.0, p_C)
        s_raw_C = p_C * 0.92

    s_C = _sculpt_chroma(
        s_raw_C,
        s_L,
        s_H,
        min_C=0.034 if airy_pastel else (0.042 if pastel_mood else 0.050),
        max_C=0.095 if airy_pastel else (0.135 if pastel_mood else 0.175),
        pastel_mood=pastel_mood,
        airy_pastel=airy_pastel,
    )

    # 若雕塑后 Primary 与 Secondary 仍偏脏，拉大明度差保持过渡通透
    if _mix_chroma_retention((p_L, p_C, p_H), (s_L, s_C, s_H)) < 0.58 and abs(s_L - p_L) < 0.14:
        s_L = _clamp(p_L + (0.15 if s_L >= p_L else -0.15), 0.36, 0.72)
        s_H = _anti_mud_hue_shift(s_L, s_H, s_C)

    # Slot 2: Luminous Accent（通透流光/特征亮点，绝不乱漂成芭比粉）
    if accent is not None and accent is not anchor:
        a_H = accent.H
        a_raw_C = accent.C
        a_L = _clamp(
            accent.L * 0.50 + (0.68 + mood_shift * 0.7) * 0.50,
            0.57 + max(0.0, mood_shift * 0.5),
            0.81 if airy_pastel else 0.79,
        )
    else:
        # 遵循自然光影方向派生通透高光色相（红→暖橙金、蓝→冰青）
        a_H = _highlight_hue_shift(p_H)
        a_raw_C = max(p_C, s_C) * 1.02
        a_L = _clamp(max(p_L, s_L) + 0.14, 0.61, 0.81 if airy_pastel else 0.78)

    # 强制明度动态跨度下限：Accent 必须显著亮于 Deep Anchor（>= 0.27）且亮于 Primary
    a_L = _clamp(max(a_L, d_L + 0.27, p_L + 0.07), 0.56, 0.81 if airy_pastel else 0.79)
    a_C = _sculpt_chroma(
        a_raw_C,
        a_L,
        a_H,
        min_C=0.042 if airy_pastel else (0.050 if pastel_mood else 0.062),
        max_C=0.115 if airy_pastel else (0.145 if pastel_mood else 0.185),
        pastel_mood=pastel_mood,
        airy_pastel=airy_pastel,
    )

    # ── 6. 选择/构建 Slot 4 (Atmospheric Mid) ─────────────────────────
    fourth: _Cluster | None = None
    used = {id(x) for x in (primary, secondary, accent, anchor) if x is not None}
    for cand in scored:
        if id(cand) in used or cand.raw_share < 0.018:
            continue
        if has_rich_color and cand.C < 0.030:
            continue
        if _delta_e((cand.L, cand.a, cand.b), _oklch_to_oklab(p_L, p_C, p_H)) >= 0.10:
            fourth = cand
            break

    if fourth is not None:
        m_L = _clamp(fourth.L * 0.55 + (0.52 + mood_shift * 0.5) * 0.45, 0.44, 0.68)
        m_H = _anti_mud_hue_shift(m_L, fourth.H, fourth.C)
        m_C = _sculpt_chroma(
            fourth.C,
            m_L,
            m_H,
            0.036 if airy_pastel else 0.045,
            0.105 if airy_pastel else 0.155,
            pastel_mood,
            airy_pastel,
        )
    else:
        m_H = _hue_blend(p_H, a_H, 0.45)
        m_L = _clamp(0.5 * (p_L + a_L), 0.45, 0.68)
        m_H = _anti_mud_hue_shift(m_L, m_H, 0.5 * (p_C + a_C))
        m_C = _sculpt_chroma(
            0.5 * (p_C + a_C) * 0.90,
            m_L,
            m_H,
            0.036 if airy_pastel else 0.045,
            0.100 if airy_pastel else 0.145,
            pastel_mood,
            airy_pastel,
        )

    # ── 7. 最终去重与感知分离度护栏（确保 GPU 4 槽位绝不坍缩成相近色） ──
    slots_lch = [
        [p_L, p_C, p_H],  # 0: Primary
        [s_L, s_C, s_H],  # 1: Secondary
        [a_L, a_C, a_H],  # 2: Luminous Accent
        [d_L, d_C, d_H],  # 3: Deep Anchor
        [m_L, m_C, m_H],  # 4: Atmospheric Mid
    ]

    for idx in (1, 2):
        ref_indices = (0,) if idx == 1 else (0, 1)
        for ref in ref_indices:
            de = _delta_e(
                _oklch_to_oklab(*slots_lch[idx]),
                _oklch_to_oklab(*slots_lch[ref]),
            )
            if de < 0.11:
                if idx == 1:
                    slots_lch[1][0] = _clamp(
                        slots_lch[0][0] + (-0.11 if slots_lch[0][0] > 0.52 else 0.11),
                        0.36,
                        0.70,
                    )
                    slots_lch[1][2] = _anti_mud_hue_shift(
                        slots_lch[1][0],
                        (slots_lch[1][2] + 24.0) % 360.0,
                        slots_lch[1][1],
                    )
                else:
                    slots_lch[2][2] = _highlight_hue_shift(slots_lch[0][2])
                    slots_lch[2][0] = _clamp(
                        max(slots_lch[0][0], slots_lch[1][0]) + 0.13,
                        0.59,
                        0.81,
                    )

    return [_oklch_to_qcolor(L_v, C_v, H_v) for L_v, C_v, H_v in slots_lch]


# ---------------------------------------------------------------------------
# 公开入口
# ---------------------------------------------------------------------------


def extract_palette_from_qimage(image: QImage) -> list[QColor]:
    """从已解码的 ``QImage`` 封面中提取 5 个流体背景角色化主导色。

    Args:
        image: 封面图像。

    Returns:
        恰好 5 个有效 ``QColor`` 组成的列表；图像无效或完全透明时返回空列表。
    """
    if image is None or image.isNull():
        return []

    if image.width() == _SAMPLE_SIZE and image.height() == _SAMPLE_SIZE:
        cropped = image
    else:
        scaled = image.scaled(
            _SAMPLE_SIZE,
            _SAMPLE_SIZE,
            Qt.AspectRatioMode.KeepAspectRatioByExpanding,
            Qt.TransformationMode.SmoothTransformation,
        )
        if scaled.isNull():
            return []

        crop_x = max(0, (scaled.width() - _SAMPLE_SIZE) // 2)
        crop_y = max(0, (scaled.height() - _SAMPLE_SIZE) // 2)
        cropped = scaled.copy(
            crop_x,
            crop_y,
            min(_SAMPLE_SIZE, scaled.width()),
            min(_SAMPLE_SIZE, scaled.height()),
        )
    rgba = (
        cropped
        if cropped.format() == QImage.Format.Format_RGBA8888
        else cropped.convertToFormat(QImage.Format.Format_RGBA8888)
    )
    w, h = rgba.width(), rgba.height()
    if w <= 0 or h <= 0:
        return []

    stride = rgba.bytesPerLine()
    buf = np.frombuffer(rgba.constBits(), dtype=np.uint8)

    # 优先走 Rust spk_core 确定性 OKLab 聚类与雕塑快路径；
    # 不可用或全透明/失败时无感回退下面原有 Python/NumPy 路径。
    try:
        from sopeek.core.native.bridges.spk_core_bridge import get_spk_core_bridge

        bridge = get_spk_core_bridge()
        if bridge is not None and w <= _SAMPLE_SIZE and h <= _SAMPLE_SIZE:
            native_rgb15 = bridge.extract_cover_palette(
                int(buf.ctypes.data),
                int(w),
                int(h),
                int(stride),
            )
            if native_rgb15 is not None and len(native_rgb15) == 15:
                return [
                    QColor(
                        native_rgb15[i * 3],
                        native_rgb15[i * 3 + 1],
                        native_rgb15[i * 3 + 2],
                    )
                    for i in range(5)
                ]
    except Exception:  # noqa: BLE001 - 原生层异常一律回退 Python 实现
        pass

    rows = buf[: h * stride].reshape(h, stride)
    arr = rows[:, : w * 4].reshape(h, w, 4)

    alpha_mask = arr[:, :, 3] >= 128
    if not np.any(alpha_mask):
        return []

    spatial_w, centrality_map = _get_spatial_maps()
    if h != _SAMPLE_SIZE or w != _SAMPLE_SIZE:
        spatial_w = spatial_w[:h, :w]
        centrality_map = centrality_map[:h, :w]

    rgb = arr[alpha_mask, :3].astype(np.float32) * (1.0 / 255.0)
    weights = spatial_w[alpha_mask].astype(np.float64)
    centralities = centrality_map[alpha_mask].astype(np.float64)

    oklab = _rgb_to_oklab_np(rgb)
    chroma = np.hypot(oklab[:, 1], oklab[:, 2])
    luma = oklab[:, 0]

    w_sum = float(weights.sum())
    if w_sum <= 0.0:
        return []

    clear_chrom_mask = (chroma >= _CHROMA_CLEAR) & (luma >= 0.08) & (luma <= 0.96)
    pastel_chrom_mask = (chroma >= _CHROMA_PASTEL) & (luma >= 0.10) & (luma <= 0.96)
    chromatic_ratio = float(weights[clear_chrom_mask].sum() / w_sum)
    pastel_ratio = float(weights[pastel_chrom_mask].sum() / w_sum)

    if chromatic_ratio < 0.022 and pastel_ratio < 0.048:
        return _build_monochrome_palette(oklab, weights)

    clusters = _extract_clusters(oklab, weights, centralities)
    if not clusters:
        return []

    mean_L = float((luma * weights).sum() / w_sum)
    mean_C = float((chroma * weights).sum() / w_sum)
    return _build_chromatic_palette(clusters, chromatic_ratio, mean_L, mean_C)


def extract_cover_palette(cover_data: bytes) -> list[QColor]:
    """从音频封面二进制数据（JPEG/PNG 等）中提取 5 个流体背景主导色。

    Args:
        cover_data: 封面图像二进制字节。

    Returns:
        恰好 5 个有效 ``QColor`` 组成的列表；解码失败或无有效像素时返回空列表。
    """
    if not cover_data:
        return []
    image = QImage.fromData(cover_data)
    if image.isNull():
        return []
    return extract_palette_from_qimage(image)
