//! `palette.rs` —— 封面主导色提取与 5 色流体角色雕塑（`spk_extract_cover_palette`）。
//!
//! 精确对齐 `src/sopeek/core/preview/cover_palette_extractor.py` 全部管线：
//! 1. 96×96 空间权重与边缘中心度抑制；
//! 2. sRGB ↔ OKLab / OKLCH 感知空间转换；
//! 3. 确定性 `18×22×22` 网格预聚合（直接扁平数组桶索引，替代 `np.unique`）；
//! 4. 确定性加权 K-Means（10 类 / 12 轮）与近似聚类合并；
//! 5. 黑白/微色相极简丝绸通道与防脏混合/光影色相偏移 5 色角色雕塑。
//!
//! 性能优势：零 NumPy 数组分配、栈/扁平紧凑数据结构、无 `np.unique` 排序开销。

use std::os::raw::c_int;

use once_cell::sync::Lazy;

use crate::{catch_to_status, STATUS_INVALID_ARG, STATUS_OK, STATUS_UNSUPPORTED};

const SAMPLE_SIZE: usize = 96;
const GRID_L: usize = 18;
const GRID_AB: usize = 22;
const GRID_TOTAL: usize = GRID_L * GRID_AB * GRID_AB;
const KMEANS_CLUSTERS: usize = 10;
const KMEANS_ITERS: usize = 12;
const MERGE_DELTA_E: f64 = 0.075;
const CHROMA_CLEAR: f32 = 0.040;
const CHROMA_PASTEL: f32 = 0.022;
const MIN_CLUSTER_SHARE: f64 = 0.008;
const MIN_PRIMARY_SHARE: f64 = 0.018;

struct SpatialMaps {
    weight: [f32; SAMPLE_SIZE * SAMPLE_SIZE],
    centrality: [f32; SAMPLE_SIZE * SAMPLE_SIZE],
}

static SPATIAL_MAPS: Lazy<SpatialMaps> = Lazy::new(|| {
    let mut weight = [0.0_f32; SAMPLE_SIZE * SAMPLE_SIZE];
    let mut centrality = [0.0_f32; SAMPLE_SIZE * SAMPLE_SIZE];
    for y in 0..SAMPLE_SIZE {
        let vv = (y as f32 + 0.5) / (SAMPLE_SIZE as f32);
        let dv = vv.min(1.0 - vv);
        for x in 0..SAMPLE_SIZE {
            let uu = (x as f32 + 0.5) / (SAMPLE_SIZE as f32);
            let du = uu.min(1.0 - uu);
            let edge = du.min(dv);
            let border_t = (edge / 0.08).clamp(0.0, 1.0);
            let border_smooth = border_t * border_t * (3.0 - 2.0 * border_t);
            let border_factor = 0.22 + 0.78 * border_smooth;

            let r2 = (uu - 0.5) * (uu - 0.5) + (vv - 0.5) * (vv - 0.5);
            let center_gain = 1.0 + 0.35 * (-r2 / 0.22).exp();
            weight[y * SAMPLE_SIZE + x] = border_factor * center_gain;

            let edge_c = (edge / 0.14).clamp(0.0, 1.0);
            centrality[y * SAMPLE_SIZE + x] = edge_c * (0.55 + 0.45 * (-r2 / 0.30).exp());
        }
    }
    SpatialMaps { weight, centrality }
});

/// 预计算 `u8` sRGB → 线性光 `f32` 查表（消除每像素 3 次 `powf(2.4)`）。
static SRGB_TO_LIN_LUT: Lazy<[f32; 256]> = Lazy::new(|| {
    let mut tab = [0.0_f32; 256];
    for i in 0..256 {
        let c = (i as f32) * (1.0 / 255.0);
        tab[i] = if c <= 0.04045 {
            c / 12.92
        } else {
            ((c + 0.055) / 1.055).powf(2.4)
        };
    }
    tab
});

thread_local! {
    static SCRATCH_GRID: std::cell::RefCell<Vec<Bucket>> = std::cell::RefCell::new(
        vec![Bucket { w: 0.0, n: 0.0, l: 0.0, a: 0.0, b: 0.0, cent: 0.0 }; GRID_TOTAL]
    );
}

#[derive(Clone, Copy)]
struct Cluster {
    l: f64,
    a: f64,
    b: f64,
    c: f64,
    h: f64,
    share: f64,
    raw_share: f64,
    centrality: f64,
}

#[inline(always)]
fn clamp_f64(val: f64, lo: f64, hi: f64) -> f64 {
    val.clamp(lo, hi)
}

#[inline(always)]
fn srgb_to_linear(c: f64) -> f64 {
    let x = c.clamp(0.0, 1.0);
    if x <= 0.04045 {
        x / 12.92
    } else {
        ((x + 0.055) / 1.055).powf(2.4)
    }
}

#[inline(always)]
fn linear_to_oklab_f32(r: f32, g: f32, b: f32) -> (f32, f32, f32) {
    let l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b).max(0.0).cbrt();
    let m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b).max(0.0).cbrt();
    let s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b).max(0.0).cbrt();

    let ll = 0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s;
    let aa = 1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s;
    let bb = 0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s;
    (ll, aa, bb)
}

#[inline(always)]
fn srgb_to_oklab_f64(sr: f64, sg: f64, sb: f64) -> (f64, f64, f64) {
    let r = srgb_to_linear(sr);
    let g = srgb_to_linear(sg);
    let b = srgb_to_linear(sb);

    let l = (0.4122214708 * r + 0.5363325363 * g + 0.0514459929 * b).max(0.0).cbrt();
    let m = (0.2119034982 * r + 0.6806995451 * g + 0.1073969566 * b).max(0.0).cbrt();
    let s = (0.0883024619 * r + 0.2817188376 * g + 0.6299787005 * b).max(0.0).cbrt();

    (
        0.2104542553 * l + 0.7936177850 * m - 0.0040720468 * s,
        1.9779984951 * l - 2.4285922050 * m + 0.4505937099 * s,
        0.0259040371 * l + 0.7827717662 * m - 0.8086757660 * s,
    )
}

#[inline(always)]
fn oklab_to_linear_rgb(l: f64, a: f64, b: f64) -> (f64, f64, f64) {
    let l_ = l + 0.3963377774 * a + 0.2158037573 * b;
    let m_ = l - 0.1055613458 * a - 0.0638541728 * b;
    let s_ = l - 0.0894841775 * a - 1.2914855480 * b;
    let l3 = l_ * l_ * l_;
    let m3 = m_ * m_ * m_;
    let s3 = s_ * s_ * s_;
    (
        4.0767416621 * l3 - 3.3077115913 * m3 + 0.2309699292 * s3,
        -1.2684380046 * l3 + 2.6097574011 * m3 - 0.3413193965 * s3,
        -0.0041960863 * l3 - 0.7034186147 * m3 + 1.7076147010 * s3,
    )
}

#[inline(always)]
fn in_srgb_gamut(r: f64, g: f64, b: f64) -> bool {
    const EPS: f64 = 1e-4;
    (-EPS..=1.0 + EPS).contains(&r)
        && (-EPS..=1.0 + EPS).contains(&g)
        && (-EPS..=1.0 + EPS).contains(&b)
}

#[inline(always)]
fn linear_to_srgb(c: f64) -> f64 {
    let x = c.clamp(0.0, 1.0);
    if x <= 0.0031308 {
        12.92 * x
    } else {
        1.055 * x.powf(1.0 / 2.4) - 0.055
    }
}

#[inline(always)]
fn rem_euclid_360(h: f64) -> f64 {
    h.rem_euclid(360.0)
}

fn oklch_to_srgb_tuple(l: f64, c: f64, h_deg: f64) -> (f64, f64, f64) {
    let ll = l.clamp(0.0, 1.0);
    let cc = c.max(0.0);
    let rad = rem_euclid_360(h_deg).to_radians();
    let cos_h = rad.cos();
    let sin_h = rad.sin();
    let (mut r, mut g, mut b) = oklab_to_linear_rgb(ll, cc * cos_h, cc * sin_h);
    if !in_srgb_gamut(r, g, b) && cc > 1e-5 {
        let mut lo = 0.0;
        let mut hi = cc;
        for _ in 0..14 {
            let mid = 0.5 * (lo + hi);
            let (rm, gm, bm) = oklab_to_linear_rgb(ll, mid * cos_h, mid * sin_h);
            if in_srgb_gamut(rm, gm, bm) {
                lo = mid;
            } else {
                hi = mid;
            }
        }
        (r, g, b) = oklab_to_linear_rgb(ll, lo * cos_h, lo * sin_h);
    }
    (linear_to_srgb(r), linear_to_srgb(g), linear_to_srgb(b))
}

#[inline(always)]
fn oklch_to_rgb8(l: f64, c: f64, h_deg: f64) -> [u8; 3] {
    let (sr, sg, sb) = oklch_to_srgb_tuple(l, c, h_deg);
    [
        (sr * 255.0).round_ties_even().clamp(0.0, 255.0) as u8,
        (sg * 255.0).round_ties_even().clamp(0.0, 255.0) as u8,
        (sb * 255.0).round_ties_even().clamp(0.0, 255.0) as u8,
    ]
}

#[inline(always)]
fn oklch_to_oklab(l: f64, c: f64, h_deg: f64) -> (f64, f64, f64) {
    let rad = rem_euclid_360(h_deg).to_radians();
    (l, c * rad.cos(), c * rad.sin())
}

#[inline(always)]
fn delta_e(c1: (f64, f64, f64), c2: (f64, f64, f64)) -> f64 {
    let dl = c1.0 - c2.0;
    let da = c1.1 - c2.1;
    let db = c1.2 - c2.2;
    (dl * dl + da * da + db * db).sqrt()
}

#[inline(always)]
fn hue_diff(h1: f64, h2: f64) -> f64 {
    let d = rem_euclid_360(h1 - h2);
    d.min(360.0 - d)
}

#[inline(always)]
fn hue_blend(h1: f64, h2: f64, t: f64) -> f64 {
    let diff = (h2 - h1 + 180.0).rem_euclid(360.0) - 180.0;
    rem_euclid_360(h1 + diff * t)
}

fn max_chroma_for_lh(l: f64, h_deg: f64) -> f64 {
    let ll = l.clamp(0.01, 0.99);
    let rad = rem_euclid_360(h_deg).to_radians();
    let cos_h = rad.cos();
    let sin_h = rad.sin();
    let mut lo = 0.0;
    let mut hi = 0.36;
    for _ in 0..12 {
        let mid = 0.5 * (lo + hi);
        let (r, g, b) = oklab_to_linear_rgb(ll, mid * cos_h, mid * sin_h);
        if in_srgb_gamut(r, g, b) {
            lo = mid;
        } else {
            hi = mid;
        }
    }
    lo
}

fn mix_chroma_retention(c1: (f64, f64, f64), c2: (f64, f64, f64)) -> f64 {
    let mean_c = 0.5 * (c1.1 + c2.1);
    if mean_c < 0.03 {
        return 1.0;
    }
    let (r1, g1, b1) = oklch_to_srgb_tuple(c1.0, c1.1, c1.2);
    let (r2, g2, b2) = oklch_to_srgb_tuple(c2.0, c2.1, c2.2);
    let (_, ma, mb) = srgb_to_oklab_f64(0.5 * (r1 + r2), 0.5 * (g1 + g2), 0.5 * (b1 + b2));
    ma.hypot(mb) / mean_c.max(1e-6)
}

fn anti_mud_hue_shift(l: f64, h: f64, c: f64) -> f64 {
    let hh = rem_euclid_360(h);
    if l >= 0.66 || c < 0.020 || !(68.0..=126.0).contains(&hh) {
        return hh;
    }
    let dark_strength = clamp_f64((0.66 - l) / 0.34, 0.0, 1.0);
    if hh < 98.0 {
        let target = 46.0 + (hh - 68.0) * 0.32;
        hue_blend(hh, target, dark_strength * 0.82)
    } else {
        let target = 140.0 + (hh - 98.0) * 0.22;
        hue_blend(hh, target, dark_strength * 0.78)
    }
}

fn highlight_hue_shift(h: f64) -> f64 {
    let hh = rem_euclid_360(h);
    if !(45.0..338.0).contains(&hh) {
        rem_euclid_360(hh + 24.0)
    } else if hh < 100.0 {
        rem_euclid_360(hh + 16.0)
    } else if hh < 165.0 {
        rem_euclid_360(hh + 22.0)
    } else if hh < 275.0 {
        rem_euclid_360(hh - 22.0)
    } else {
        rem_euclid_360(hh + 22.0)
    }
}

fn shadow_hue_shift(h: f64) -> f64 {
    let hh = rem_euclid_360(h);
    if !(38.0..340.0).contains(&hh) {
        rem_euclid_360(hh - 12.0)
    } else if hh < 98.0 {
        (hh - 28.0).max(32.0)
    } else if hh < 155.0 {
        rem_euclid_360(hh + 24.0)
    } else if hh < 250.0 {
        rem_euclid_360(hh + 18.0)
    } else {
        rem_euclid_360(hh - 18.0)
    }
}

fn sculpt_chroma(
    raw_c: f64,
    l: f64,
    h: f64,
    min_c: f64,
    mut max_c: f64,
    pastel_mood: bool,
    airy_pastel: bool,
) -> f64 {
    let gamut_max = max_chroma_for_lh(l, h);
    if (95.0..=155.0).contains(&h) {
        max_c = max_c.min(0.140);
    }
    let cap = max_c.min(gamut_max * 0.85);
    let floor = min_c.min(cap * 0.85);
    let boosted = if airy_pastel {
        raw_c * 1.15 + 0.012
    } else if pastel_mood {
        raw_c * 1.24 + 0.018
    } else {
        raw_c * 1.12 + 0.015
    };
    boosted.clamp(floor, cap)
}

fn cluster_usability(c: &Cluster, has_rich_color: bool) -> f64 {
    let mut luma_pen = 1.0;
    let chroma_factor = if has_rich_color {
        if c.l < 0.16 {
            luma_pen = 0.14 + 0.86 * (c.l / 0.16).powi(2);
        } else if c.l > 0.90 && c.c < 0.045 {
            luma_pen = 0.12;
        } else if c.l > 0.86 && c.c < 0.035 {
            luma_pen = 0.25;
        }
        if c.c < 0.022 {
            0.14
        } else if c.c < 0.045 {
            0.14 + 0.66 * (c.c - 0.022) / (0.045 - 0.022)
        } else {
            0.80 + 2.40 * c.c.min(0.24) / 0.24
        }
    } else {
        if c.l < 0.14 || (c.l > 0.92 && c.c < 0.025) {
            luma_pen = 0.25;
        }
        0.30 + 3.40 * c.c.min(0.14) / 0.14
    };
    let cent_factor = 0.45 + 0.55 * (c.centrality / 0.65).min(1.0);
    luma_pen * chroma_factor * cent_factor
}

fn primary_score(c: &Cluster, has_rich_color: bool) -> f64 {
    if c.share < MIN_CLUSTER_SHARE {
        return 0.0;
    }
    let mut area_term = c.share.powf(0.58);
    if c.raw_share < MIN_PRIMARY_SHARE {
        area_term *= (c.raw_share / MIN_PRIMARY_SHARE).powf(0.8);
    }
    let mid_bonus = if (0.24..=0.80).contains(&c.l) { 1.0 } else { 0.78 };
    area_term * cluster_usability(c, has_rich_color) * mid_bonus
}

fn build_monochrome_palette(
    pixels_lab: &[(f32, f32, f32)],
    weights: &[f64],
    chromas: &mut [f32],
    w_sum: f64,
) -> [[u8; 3]; 5] {
    let mut mean_l = 0.0_f64;
    for (p, &w) in pixels_lab.iter().zip(weights.iter()) {
        mean_l += (p.0 as f64) * w;
    }
    mean_l /= w_sum.max(1e-12);

    // 85 分位阈值
    let mut sorted_c = chromas.to_vec();
    let idx = ((sorted_c.len().saturating_sub(1)) as f64 * 0.85).round() as usize;
    let (_, &mut thresh_ref, _) = sorted_c.select_nth_unstable_by(idx, |a, b| a.total_cmp(b));
    let thresh = thresh_ref.max(1e-6);

    let mut top_a = 0.0_f64;
    let mut top_b = 0.0_f64;
    let mut tw_sum = 0.0_f64;
    for (i, &c) in chromas.iter().enumerate() {
        if c >= thresh {
            let w = weights[i];
            top_a += (pixels_lab[i].1 as f64) * w;
            top_b += (pixels_lab[i].2 as f64) * w;
            tw_sum += w;
        }
    }
    if tw_sum > 0.0 {
        top_a /= tw_sum;
        top_b /= tw_sum;
    }
    let top_vec_c = top_a.hypot(top_b);
    let (tint_h, tint_c) = if top_vec_c >= 0.013 {
        (rem_euclid_360(top_b.atan2(top_a).to_degrees()), clamp_f64(top_vec_c * 1.15, 0.014, 0.036))
    } else {
        (250.0, 0.003)
    };

    let target_ls = if mean_l >= 0.56 {
        [0.60, 0.48, 0.76, 0.36, 0.54]
    } else if mean_l <= 0.30 {
        [0.35, 0.47, 0.61, 0.22, 0.41]
    } else {
        [0.46, 0.36, 0.66, 0.24, 0.52]
    };

    let mut out = [[0u8; 3]; 5];
    for (i, &l_val) in target_ls.iter().enumerate() {
        let mut h_i = if i == 3 && tint_c >= 0.014 {
            shadow_hue_shift(tint_h)
        } else {
            tint_h
        };
        h_i = anti_mud_hue_shift(l_val, h_i, tint_c);
        let c_scale = if i == 3 { 0.85 } else if i == 2 { 1.10 } else { 1.0 };
        out[i] = oklch_to_rgb8(l_val, tint_c * c_scale, h_i);
    }
    out
}

#[derive(Clone, Copy)]
struct Bucket {
    w: f64,
    n: f64,
    l: f64,
    a: f64,
    b: f64,
    cent: f64,
}

fn extract_clusters(
    pixels_lab: &[(f32, f32, f32)],
    weights: &[f64],
    centralities: &[f64],
    total_w: f64,
) -> Vec<Cluster> {
    let total_n = pixels_lab.len() as f64;
    if total_w <= 0.0 || total_n <= 0.0 {
        return Vec::new();
    }

    // 1. 复用线程局部扁平桶 + touched 列表（零堆分配、只清零活跃桶）
    struct Pt {
        l: f64,
        a: f64,
        b: f64,
        w: f64,
        n: f64,
        cent: f64,
        salience: f64,
    }
    let mut pts: Vec<Pt> = Vec::with_capacity(256);
    SCRATCH_GRID.with(|cell| {
        let mut grid = cell.borrow_mut();
        let mut touched: Vec<usize> = Vec::with_capacity(256);
        for i in 0..pixels_lab.len() {
            let (ll, aa, bb) = pixels_lab[i];
            let w = weights[i];
            let cent = centralities[i];
            let li = ((ll * (GRID_L as f32)) as i32).clamp(0, (GRID_L - 1) as i32) as usize;
            let ai = (((aa + 0.36) / 0.72 * (GRID_AB as f32)) as i32).clamp(0, (GRID_AB - 1) as i32) as usize;
            let bi = (((bb + 0.36) / 0.72 * (GRID_AB as f32)) as i32).clamp(0, (GRID_AB - 1) as i32) as usize;
            let key = (li * GRID_AB + ai) * GRID_AB + bi;
            let bkt = &mut grid[key];
            if bkt.n == 0.0 {
                touched.push(key);
            }
            bkt.w += w;
            bkt.n += 1.0;
            bkt.l += (ll as f64) * w;
            bkt.a += (aa as f64) * w;
            bkt.b += (bb as f64) * w;
            bkt.cent += cent * w;
        }
        // 保持与原 grid 升序遍历相同的确定性顺序
        touched.sort_unstable();
        for key in touched {
            let bkt = grid[key];
            grid[key] = Bucket { w: 0.0, n: 0.0, l: 0.0, a: 0.0, b: 0.0, cent: 0.0 };
            let inv_w = 1.0 / bkt.w.max(1e-12);
            let a = bkt.a * inv_w;
            let b = bkt.b * inv_w;
            let chroma = a.hypot(b);
            let salience = (bkt.w / total_w).powf(0.55) * (0.45 + 3.0 * chroma.min(0.24));
            pts.push(Pt {
                l: bkt.l * inv_w,
                a,
                b,
                w: bkt.w,
                n: bkt.n,
                cent: bkt.cent * inv_w,
                salience,
            });
        }
    });

    let m = pts.len();
    let mut k = KMEANS_CLUSTERS.min(m);
    if k == 0 {
        return Vec::new();
    }

    // 2. 确定性种子初始化
    let mut first_idx = 0usize;
    let mut first_sal = pts[0].salience;
    for (i, p) in pts.iter().enumerate().skip(1) {
        if p.salience > first_sal {
            first_sal = p.salience;
            first_idx = i;
        }
    }
    let mut used = vec![false; m];
    used[first_idx] = true;
    let mut centers: Vec<[f64; 3]> = Vec::with_capacity(k);
    centers.push([pts[first_idx].l, pts[first_idx].a, pts[first_idx].b]);
    let mut min_d2 = vec![f64::INFINITY; m];

    for _ in 1..k {
        let last = centers[centers.len() - 1];
        let mut best_idx = 0usize;
        let mut best_score = -1.0_f64;
        for (i, p) in pts.iter().enumerate() {
            let dl = p.l - last[0];
            let da = p.a - last[1];
            let db = p.b - last[2];
            let d2 = dl * dl + da * da + db * db;
            if d2 < min_d2[i] {
                min_d2[i] = d2;
            }
            if !used[i] {
                let s = min_d2[i] * p.salience;
                if s > best_score {
                    best_score = s;
                    best_idx = i;
                }
            }
        }
        if best_score <= 0.0 {
            break;
        }
        used[best_idx] = true;
        centers.push([pts[best_idx].l, pts[best_idx].a, pts[best_idx].b]);
    }
    k = centers.len();

    // 3. 加权 K-Means 迭代（固定栈数组，零每轮堆分配）
    let mut labels = vec![0usize; m];
    for it in 0..KMEANS_ITERS {
        let mut changed = false;
        let mut sum_w = [0.0_f64; KMEANS_CLUSTERS];
        let mut sum_l = [0.0_f64; KMEANS_CLUSTERS];
        let mut sum_a = [0.0_f64; KMEANS_CLUSTERS];
        let mut sum_b = [0.0_f64; KMEANS_CLUSTERS];

        for (i, p) in pts.iter().enumerate() {
            let mut best_c = 0usize;
            let mut best_d = f64::INFINITY;
            for (ci, c) in centers.iter().enumerate() {
                let dl = p.l - c[0];
                let da = p.a - c[1];
                let db = p.b - c[2];
                let d2 = dl * dl + da * da + db * db;
                if d2 < best_d {
                    best_d = d2;
                    best_c = ci;
                }
            }
            if it == 0 || labels[i] != best_c {
                changed = true;
            }
            labels[i] = best_c;
            sum_w[best_c] += p.w;
            sum_l[best_c] += p.l * p.w;
            sum_a[best_c] += p.a * p.w;
            sum_b[best_c] += p.b * p.w;
        }
        if it > 0 && !changed {
            break;
        }
        for ci in 0..k {
            if sum_w[ci] > 0.0 {
                let inv = 1.0 / sum_w[ci];
                centers[ci] = [sum_l[ci] * inv, sum_a[ci] * inv, sum_b[ci] * inv];
            }
        }
    }

    // 4. 汇总每个聚类属性
    let mut sum_w = [0.0_f64; KMEANS_CLUSTERS];
    let mut sum_n = [0.0_f64; KMEANS_CLUSTERS];
    let mut sum_l = [0.0_f64; KMEANS_CLUSTERS];
    let mut sum_a = [0.0_f64; KMEANS_CLUSTERS];
    let mut sum_b = [0.0_f64; KMEANS_CLUSTERS];
    let mut sum_cent = [0.0_f64; KMEANS_CLUSTERS];
    for (i, p) in pts.iter().enumerate() {
        let ci = labels[i];
        sum_w[ci] += p.w;
        sum_n[ci] += p.n;
        sum_l[ci] += p.l * p.w;
        sum_a[ci] += p.a * p.w;
        sum_b[ci] += p.b * p.w;
        sum_cent[ci] += p.cent * p.w;
    }

    let mut raw: Vec<Cluster> = Vec::with_capacity(k);
    for ci in 0..k {
        if sum_w[ci] <= 0.0 {
            continue;
        }
        let inv = 1.0 / sum_w[ci];
        let l = sum_l[ci] * inv;
        let a = sum_a[ci] * inv;
        let b = sum_b[ci] * inv;
        let c = a.hypot(b);
        let h = rem_euclid_360(b.atan2(a).to_degrees());
        raw.push(Cluster {
            l,
            a,
            b,
            c,
            h,
            share: sum_w[ci] / total_w,
            raw_share: sum_n[ci] / total_n,
            centrality: sum_cent[ci] * inv,
        });
    }

    // 5. 贪心合并感知距离过近的聚类
    raw.sort_by(|x, y| y.share.total_cmp(&x.share));
    let mean_c_all: f64 = raw.iter().map(|c| c.c * c.share).sum();
    let merge_de = if mean_c_all < 0.045 { 0.042 } else { MERGE_DELTA_E };

    let mut merged: Vec<Cluster> = Vec::with_capacity(raw.len());
    for cand in raw {
        let mut absorbed = false;
        for base in &mut merged {
            if delta_e((cand.l, cand.a, cand.b), (base.l, base.a, base.b)) >= merge_de {
                continue;
            }
            let both_neutral = base.c < 0.020 && cand.c < 0.020;
            let same_hue = hue_diff(base.h, cand.h) < 28.0;
            if !(both_neutral || same_hue) {
                continue;
            }
            let w1 = base.share;
            let w2 = cand.share;
            let wt = w1 + w2;
            let nl = (base.l * w1 + cand.l * w2) / wt;
            let na = (base.a * w1 + cand.a * w2) / wt;
            let nb = (base.b * w1 + cand.b * w2) / wt;
            let nc = na.hypot(nb);
            let nh = rem_euclid_360(nb.atan2(na).to_degrees());
            let ncent = (base.centrality * w1 + cand.centrality * w2) / wt;
            *base = Cluster {
                l: nl,
                a: na,
                b: nb,
                c: nc,
                h: nh,
                share: wt,
                raw_share: base.raw_share + cand.raw_share,
                centrality: ncent,
            };
            absorbed = true;
            break;
        }
        if !absorbed {
            merged.push(cand);
        }
    }
    merged
}

fn build_chromatic_palette(
    clusters: &[Cluster],
    chromatic_ratio: f64,
    mean_l: f64,
    mean_c_weighted: f64,
) -> [[u8; 3]; 5] {
    let has_rich_color = chromatic_ratio >= 0.06;
    let airy_pastel = mean_l >= 0.72 && mean_c_weighted < 0.055;
    let pastel_mood = airy_pastel || (mean_l >= 0.64 && mean_c_weighted < 0.09) || !has_rich_color;
    let dark_mood = mean_l <= 0.34 && !pastel_mood;

    let mut valid: Vec<Cluster> = clusters.iter().copied().filter(|c| c.share >= MIN_CLUSTER_SHARE).collect();
    if valid.is_empty() {
        valid = clusters.to_vec();
        valid.sort_by(|x, y| y.share.total_cmp(&x.share));
    }

    let mut scored_indices: Vec<usize> = (0..valid.len()).collect();
    scored_indices.sort_by(|&a, &b| {
        primary_score(&valid[b], has_rich_color).total_cmp(&primary_score(&valid[a], has_rich_color))
    });

    let mut primary_idx = scored_indices[0];
    if valid[primary_idx].c < 0.028 && (has_rich_color || airy_pastel) {
        let min_c_req = if has_rich_color { 0.045 } else { 0.026 };
        let min_share_req = if has_rich_color { 0.025 } else { 0.015 };
        for &idx in scored_indices.iter().skip(1) {
            if valid[idx].c >= min_c_req && valid[idx].raw_share >= min_share_req {
                primary_idx = idx;
                break;
            }
        }
    }
    let primary = valid[primary_idx];

    // Slot 1: Secondary
    let mut secondary_idx: Option<usize> = None;
    let mut best_sec_score = -1.0_f64;
    let min_pair_de = if airy_pastel { 0.055 } else { 0.11 };
    let p_lch_probe = (clamp_f64(primary.l, 0.38, 0.68), primary.c.max(0.06), primary.h);
    for (i, cand) in valid.iter().enumerate() {
        if i == primary_idx || cand.raw_share < 0.015 {
            continue;
        }
        let de = delta_e((cand.l, cand.a, cand.b), (primary.l, primary.a, primary.b));
        let hd = hue_diff(cand.h, primary.h);
        if de < min_pair_de {
            continue;
        }
        if hd < 22.0 && (cand.l - primary.l).abs() < 0.12 {
            continue;
        }
        if (has_rich_color || airy_pastel) && cand.c < 0.022 && (cand.l > 0.86 || cand.l < 0.14) {
            continue;
        }
        let base_s = primary_score(cand, has_rich_color);
        let c_lch_probe = (clamp_f64(cand.l, 0.34, 0.70), cand.c.max(0.06), cand.h);
        let retention = mix_chroma_retention(p_lch_probe, c_lch_probe);
        let harmony = if retention < 0.56 {
            0.28 * (retention / 0.56)
        } else if retention < 0.72 {
            0.72
        } else if (22.0..=115.0).contains(&hd) {
            1.30
        } else {
            1.00
        };
        let dist_bonus = (0.75 + de * 2.2).min(1.35);
        let s = base_s * harmony * dist_bonus;
        if s > best_sec_score {
            best_sec_score = s;
            secondary_idx = Some(i);
        }
    }
    if let Some(si) = secondary_idx {
        let sec = valid[si];
        let sec_ret = mix_chroma_retention(p_lch_probe, (clamp_f64(sec.l, 0.34, 0.70), sec.c.max(0.06), sec.h));
        if sec_ret < 0.50 {
            secondary_idx = None;
        }
    }

    // Slot 2: Accent
    let mut accent_idx: Option<usize> = None;
    let mut best_acc_score = -1.0_f64;
    for (i, cand) in valid.iter().enumerate() {
        if i == primary_idx || secondary_idx == Some(i) {
            continue;
        }
        if cand.raw_share < 0.010 {
            continue;
        }
        if cand.centrality < 0.22 && cand.raw_share < 0.06 {
            continue;
        }
        let mut min_de = delta_e((cand.l, cand.a, cand.b), (primary.l, primary.a, primary.b));
        if let Some(si) = secondary_idx {
            let s = valid[si];
            min_de = min_de.min(delta_e((cand.l, cand.a, cand.b), (s.l, s.a, s.b)));
        }
        if min_de < if airy_pastel { 0.048 } else { 0.10 } {
            continue;
        }
        if (has_rich_color || airy_pastel) && cand.c < 0.024 {
            continue;
        }
        let area_t = cand.share.powf(0.45);
        let vivid_t = 0.35 + 3.2 * cand.c.min(0.24) / 0.24;
        let bright_t = 0.65 + 0.65 * clamp_f64((cand.l - 0.15) / 0.65, 0.0, 1.0);
        let cent_t = 0.50 + 0.50 * (cand.centrality / 0.60).min(1.0);
        let dist_t = (0.75 + min_de * 2.0).min(1.4);
        let ret_p = mix_chroma_retention(p_lch_probe, (clamp_f64(cand.l, 0.55, 0.78), cand.c.max(0.06), cand.h));
        let clean_t = 0.72 + 0.38 * clamp_f64(ret_p, 0.0, 1.0);
        let s = area_t * vivid_t * bright_t * cent_t * dist_t * clean_t;
        if s > best_acc_score {
            best_acc_score = s;
            accent_idx = Some(i);
        }
    }

    // Slot 3: Deep Anchor
    let mut anchor_idx: Option<usize> = None;
    let mut best_anc_score = -1.0_f64;
    for (i, cand) in valid.iter().enumerate() {
        if i == primary_idx || cand.l > 0.48 || cand.raw_share < 0.018 {
            continue;
        }
        if has_rich_color && cand.c < 0.020 && cand.l < 0.16 {
            continue;
        }
        let ret_p = mix_chroma_retention(p_lch_probe, (clamp_f64(cand.l, 0.22, 0.38), cand.c.max(0.05), cand.h));
        if ret_p < 0.54 {
            continue;
        }
        let area_t = cand.share.powf(0.50);
        let depth_t = (1.0 - (cand.l - 0.28).abs() * 2.2).max(0.35);
        let chroma_t = 0.45 + 2.2 * cand.c.min(0.14) / 0.14;
        let hd = hue_diff(cand.h, primary.h);
        let hue_t = if hd <= 85.0 { 1.20 } else { 0.80 };
        let s = area_t * depth_t * chroma_t * hue_t;
        if s > best_anc_score {
            best_anc_score = s;
            anchor_idx = Some(i);
        }
    }

    let mood_shift = if airy_pastel {
        0.085
    } else if pastel_mood {
        0.045
    } else if dark_mood {
        -0.045
    } else {
        0.0
    };

    // Slot 0
    let p_l = clamp_f64(primary.l * 0.55 + (0.52 + mood_shift) * 0.45, 0.40 + mood_shift, 0.62 + mood_shift);
    let p_h = anti_mud_hue_shift(p_l, primary.h, primary.c);
    let p_c = sculpt_chroma(
        primary.c,
        p_l,
        p_h,
        if airy_pastel { 0.036 } else if pastel_mood { 0.045 } else { 0.055 },
        if airy_pastel { 0.095 } else if pastel_mood { 0.135 } else { 0.175 },
        pastel_mood,
        airy_pastel,
    );

    // Slot 3
    let (d_raw_h, d_raw_c, d_raw_l) = match (anchor_idx, secondary_idx) {
        (Some(ai), _) if valid[ai].c >= 0.024 && !airy_pastel => {
            (valid[ai].h, valid[ai].c, valid[ai].l)
        }
        (_, Some(si)) if valid[si].l < primary.l - 0.06 && valid[si].c >= 0.024 && !airy_pastel => {
            (valid[si].h, valid[si].c * 0.90, valid[si].l * 0.65)
        }
        _ => (
            shadow_hue_shift(p_h),
            p_c * if airy_pastel { 0.85 } else { 0.78 },
            0.28 + mood_shift * 0.8,
        ),
    };
    let d_lo = if airy_pastel { 0.30 } else { 0.21 };
    let d_hi = if airy_pastel { 0.44 } else { 0.36 + mood_shift.max(0.0) };
    let mut d_l = clamp_f64(d_raw_l * 0.45 + (0.27 + mood_shift * 0.85) * 0.55, d_lo, d_hi);
    d_l = d_lo.max(d_l.min(p_l - 0.14));
    let d_h = anti_mud_hue_shift(d_l, d_raw_h, d_raw_c.max(0.04));
    let d_c = sculpt_chroma(
        d_raw_c,
        d_l,
        d_h,
        if airy_pastel { 0.032 } else if pastel_mood { 0.038 } else { 0.044 },
        if airy_pastel { 0.085 } else { 0.125 },
        pastel_mood,
        airy_pastel,
    );

    // Slot 1
    let (mut s_l, mut s_h, s_raw_c) = if secondary_idx.is_some() && secondary_idx != anchor_idx {
        let sec = valid[secondary_idx.unwrap()];
        let s_raw_h = sec.h;
        let hi_lim = if (72.0..=112.0).contains(&s_raw_h) && sec.l >= 0.72 {
            0.74
        } else {
            0.68 + mood_shift.max(0.0)
        };
        let mut sl = clamp_f64(sec.l * 0.58 + (0.50 + mood_shift) * 0.42, 0.36 + (mood_shift * 0.6).max(0.0), hi_lim);
        if (72.0..=112.0).contains(&s_raw_h) && sec.l >= 0.72 {
            sl = sl.max(0.68);
        }
        let sh = anti_mud_hue_shift(sl, s_raw_h, sec.c);
        if hue_diff(p_h, sh) < 28.0 && (sl - p_l).abs() < 0.12 {
            sl = clamp_f64(p_l + if p_l < 0.54 { 0.13 } else { -0.13 }, 0.36, 0.74);
        }
        (sl, sh, sec.c)
    } else {
        let analog_shift = if p_h < 180.0 || p_h > 320.0 { 26.0 } else { -26.0 };
        let sl = clamp_f64(p_l + if p_l < 0.52 { 0.09 } else { -0.09 }, 0.38, 0.70);
        let sh = anti_mud_hue_shift(sl, rem_euclid_360(p_h + analog_shift), p_c);
        (sl, sh, p_c * 0.92)
    };
    let s_c = sculpt_chroma(
        s_raw_c,
        s_l,
        s_h,
        if airy_pastel { 0.034 } else if pastel_mood { 0.042 } else { 0.050 },
        if airy_pastel { 0.095 } else if pastel_mood { 0.135 } else { 0.175 },
        pastel_mood,
        airy_pastel,
    );
    if mix_chroma_retention((p_l, p_c, p_h), (s_l, s_c, s_h)) < 0.58 && (s_l - p_l).abs() < 0.14 {
        s_l = clamp_f64(p_l + if s_l >= p_l { 0.15 } else { -0.15 }, 0.36, 0.72);
        s_h = anti_mud_hue_shift(s_l, s_h, s_c);
    }

    // Slot 2
    let (mut a_l, a_h, a_raw_c) = if accent_idx.is_some() && accent_idx != anchor_idx {
        let acc = valid[accent_idx.unwrap()];
        let al = clamp_f64(
            acc.l * 0.50 + (0.68 + mood_shift * 0.7) * 0.50,
            0.57 + (mood_shift * 0.5).max(0.0),
            if airy_pastel { 0.81 } else { 0.79 },
        );
        (al, acc.h, acc.c)
    } else {
        let ah = highlight_hue_shift(p_h);
        let al = clamp_f64(p_l.max(s_l) + 0.14, 0.61, if airy_pastel { 0.81 } else { 0.78 });
        (al, ah, p_c.max(s_c) * 1.02)
    };
    a_l = clamp_f64(a_l.max(d_l + 0.27).max(p_l + 0.07), 0.56, if airy_pastel { 0.81 } else { 0.79 });
    let a_c = sculpt_chroma(
        a_raw_c,
        a_l,
        a_h,
        if airy_pastel { 0.042 } else if pastel_mood { 0.050 } else { 0.062 },
        if airy_pastel { 0.115 } else if pastel_mood { 0.145 } else { 0.185 },
        pastel_mood,
        airy_pastel,
    );

    // Slot 4
    let mut fourth: Option<Cluster> = None;
    for &idx in &scored_indices {
        if idx == primary_idx
            || secondary_idx == Some(idx)
            || accent_idx == Some(idx)
            || anchor_idx == Some(idx)
        {
            continue;
        }
        let cand = valid[idx];
        if cand.raw_share < 0.018 {
            continue;
        }
        if has_rich_color && cand.c < 0.030 {
            continue;
        }
        if delta_e((cand.l, cand.a, cand.b), oklch_to_oklab(p_l, p_c, p_h)) >= 0.10 {
            fourth = Some(cand);
            break;
        }
    }
    let (m_l, m_h, m_c) = if let Some(f) = fourth {
        let ml = clamp_f64(f.l * 0.55 + (0.52 + mood_shift * 0.5) * 0.45, 0.44, 0.68);
        let mh = anti_mud_hue_shift(ml, f.h, f.c);
        let mc = sculpt_chroma(
            f.c,
            ml,
            mh,
            if airy_pastel { 0.036 } else { 0.045 },
            if airy_pastel { 0.105 } else { 0.155 },
            pastel_mood,
            airy_pastel,
        );
        (ml, mh, mc)
    } else {
        let mut mh = hue_blend(p_h, a_h, 0.45);
        let ml = clamp_f64(0.5 * (p_l + a_l), 0.45, 0.68);
        mh = anti_mud_hue_shift(ml, mh, 0.5 * (p_c + a_c));
        let mc = sculpt_chroma(
            0.5 * (p_c + a_c) * 0.90,
            ml,
            mh,
            if airy_pastel { 0.036 } else { 0.045 },
            if airy_pastel { 0.100 } else { 0.145 },
            pastel_mood,
            airy_pastel,
        );
        (ml, mh, mc)
    };

    let mut slots = [
        [p_l, p_c, p_h],
        [s_l, s_c, s_h],
        [a_l, a_c, a_h],
        [d_l, d_c, d_h],
        [m_l, m_c, m_h],
    ];

    for idx in 1..=2 {
        for ref_idx in 0..idx {
            let de = delta_e(
                oklch_to_oklab(slots[idx][0], slots[idx][1], slots[idx][2]),
                oklch_to_oklab(slots[ref_idx][0], slots[ref_idx][1], slots[ref_idx][2]),
            );
            if de < 0.11 {
                if idx == 1 {
                    slots[1][0] = clamp_f64(
                        slots[0][0] + if slots[0][0] > 0.52 { -0.11 } else { 0.11 },
                        0.36,
                        0.70,
                    );
                    slots[1][2] = anti_mud_hue_shift(
                        slots[1][0],
                        rem_euclid_360(slots[1][2] + 24.0),
                        slots[1][1],
                    );
                } else {
                    slots[2][2] = highlight_hue_shift(slots[0][2]);
                    slots[2][0] = clamp_f64(slots[0][0].max(slots[1][0]) + 0.13, 0.59, 0.81);
                }
            }
        }
    }

    [
        oklch_to_rgb8(slots[0][0], slots[0][1], slots[0][2]),
        oklch_to_rgb8(slots[1][0], slots[1][1], slots[1][2]),
        oklch_to_rgb8(slots[2][0], slots[2][1], slots[2][2]),
        oklch_to_rgb8(slots[3][0], slots[3][1], slots[3][2]),
        oklch_to_rgb8(slots[4][0], slots[4][1], slots[4][2]),
    ]
}

/// 从已缩放到 `≤96×≤96` 的 RGBA8 缓冲提取 5 色调色板。
pub fn extract_cover_palette_impl(
    rgba: &[u8],
    width: usize,
    height: usize,
    stride: usize,
) -> Option<[[u8; 3]; 5]> {
    if width == 0 || height == 0 || width > SAMPLE_SIZE || height > SAMPLE_SIZE || stride < width * 4 {
        return None;
    }
    if rgba.len() < (height - 1) * stride + width * 4 {
        return None;
    }
    let maps = &*SPATIAL_MAPS;
    let cap = width * height;
    let mut pixels_lab: Vec<(f32, f32, f32)> = Vec::with_capacity(cap);
    let mut weights: Vec<f64> = Vec::with_capacity(cap);
    let mut centralities: Vec<f64> = Vec::with_capacity(cap);
    let mut chromas: Vec<f32> = Vec::with_capacity(cap);

    let mut w_sum = 0.0_f64;
    let mut clear_chrom_w = 0.0_f64;
    let mut pastel_chrom_w = 0.0_f64;
    let mut sum_l_w = 0.0_f64;
    let mut sum_c_w = 0.0_f64;
    let lin_lut = &*SRGB_TO_LIN_LUT;

    for y in 0..height {
        let row = &rgba[y * stride..y * stride + width * 4];
        let map_row = y * SAMPLE_SIZE;
        for x in 0..width {
            let px = &row[x * 4..x * 4 + 4];
            if px[3] < 128 {
                continue;
            }
            let lab = linear_to_oklab_f32(
                lin_lut[px[0] as usize],
                lin_lut[px[1] as usize],
                lin_lut[px[2] as usize],
            );
            let c = lab.1.hypot(lab.2);
            let w = maps.weight[map_row + x] as f64;
            let cent = maps.centrality[map_row + x] as f64;
            pixels_lab.push(lab);
            weights.push(w);
            centralities.push(cent);
            chromas.push(c);

            w_sum += w;
            sum_l_w += (lab.0 as f64) * w;
            sum_c_w += (c as f64) * w;
            if c >= CHROMA_CLEAR && lab.0 >= 0.08 && lab.0 <= 0.96 {
                clear_chrom_w += w;
            }
            if c >= CHROMA_PASTEL && lab.0 >= 0.10 && lab.0 <= 0.96 {
                pastel_chrom_w += w;
            }
        }
    }

    if pixels_lab.is_empty() || w_sum <= 0.0 {
        return None;
    }

    let chromatic_ratio = clear_chrom_w / w_sum;
    let pastel_ratio = pastel_chrom_w / w_sum;
    if chromatic_ratio < 0.022 && pastel_ratio < 0.048 {
        return Some(build_monochrome_palette(&pixels_lab, &weights, &mut chromas, w_sum));
    }

    let clusters = extract_clusters(&pixels_lab, &weights, &centralities, w_sum);
    if clusters.is_empty() {
        return None;
    }
    Some(build_chromatic_palette(
        &clusters,
        chromatic_ratio,
        sum_l_w / w_sum,
        sum_c_w / w_sum,
    ))
}

/// FFI 导出：从 `≤96×≤96` RGBA8 缓冲提取 5 个 RGB8 调色板槽位（15 字节）。
#[no_mangle]
pub extern "C" fn spk_extract_cover_palette(
    rgba: *const u8,
    width: c_int,
    height: c_int,
    stride_bytes: c_int,
    out_rgb_15: *mut u8,
) -> c_int {
    catch_to_status(STATUS_INVALID_ARG, || {
        if rgba.is_null() || out_rgb_15.is_null() || width <= 0 || height <= 0 || stride_bytes <= 0 {
            return STATUS_INVALID_ARG;
        }
        let w = width as usize;
        let h = height as usize;
        let s = stride_bytes as usize;
        if w > SAMPLE_SIZE || h > SAMPLE_SIZE || s < w * 4 {
            return STATUS_INVALID_ARG;
        }
        let byte_len = (h - 1) * s + w * 4;
        // SAFETY: 指针已判空且尺寸边界已校验。
        let slice = unsafe { std::slice::from_raw_parts(rgba, byte_len) };
        let Some(palette) = extract_cover_palette_impl(slice, w, h, s) else {
            return STATUS_UNSUPPORTED;
        };
        let out = unsafe { std::slice::from_raw_parts_mut(out_rgb_15, 15) };
        for i in 0..5 {
            out[i * 3] = palette[i][0];
            out[i * 3 + 1] = palette[i][1];
            out[i * 3 + 2] = palette[i][2];
        }
        STATUS_OK
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn transparent_returns_none() {
        let rgba = vec![0u8; 32 * 32 * 4];
        assert!(extract_cover_palette_impl(&rgba, 32, 32, 32 * 4).is_none());
    }

    #[test]
    fn extracts_vivid_blue_primary() {
        let mut rgba = vec![0u8; 96 * 96 * 4];
        for px in rgba.chunks_exact_mut(4) {
            px[0] = 32;
            px[1] = 110;
            px[2] = 195;
            px[3] = 255;
        }
        let pal = extract_cover_palette_impl(&rgba, 96, 96, 96 * 4).expect("palette");
        assert!(pal[0][2] > pal[0][0] + 40);
    }

    #[test]
    fn monochrome_cover_produces_neutral_palette() {
        let mut rgba = vec![0u8; 96 * 96 * 4];
        for (i, px) in rgba.chunks_exact_mut(4).enumerate() {
            let v = if i % 2 == 0 { 240 } else { 30 };
            px[0] = v;
            px[1] = v;
            px[2] = v;
            px[3] = 255;
        }
        let pal = extract_cover_palette_impl(&rgba, 96, 96, 96 * 4).expect("mono palette");
        for rgb in pal {
            let span = rgb.iter().max().unwrap() - rgb.iter().min().unwrap();
            assert!(span <= 6, "monochrome slot should stay neutral, got {:?}", rgb);
        }
    }
}
