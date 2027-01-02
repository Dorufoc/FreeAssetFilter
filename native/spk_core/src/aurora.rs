//! `aurora.rs` —— 极光背景静态 CPU 渲染器（`spk_render_aurora_frame`）。
//!
//! 与 Python `src/sopeek/ui/components/_styled_aurora_cpu.py` 和 GPU
//! `aurora.frag` 采用完全一致的数学模型（PCG hash、2D 梯度噪点、3 层 fBM、
//! 4 层纵深极光帷幕、双层视差星尘粒子、S 曲线柔对比、光学暗角、主题遮罩）。
//!
//! 性能优势：
//! - Python/NumPy 每帧分配约百余个临时二维浮点数组，本机实测 ~208 ms/帧；
//! - 本模块将全部像素运算留在 CPU 寄存器中，按行 `rayon` 并行写入连续 RGBA8
//!   缓冲，零中间堆分配。
//!
//! 内存释放契约：返回指针与 `out_len` 必须由调用方经 `spk_free_buffer` 成对释放。

use std::ffi::c_void;
use std::os::raw::{c_double, c_int};

use rayon::prelude::*;

use crate::catch_to_raw;

const MIN_RENDER_WIDTH: usize = 96;
const MIN_RENDER_HEIGHT: usize = 64;
const MAX_RENDER_WIDTH: usize = 240;
const MAX_RENDER_HEIGHT: usize = 150;
const RENDER_SCALE: f64 = 0.25;

#[inline(always)]
fn clamp01(x: f32) -> f32 {
    x.clamp(0.0, 1.0)
}

#[inline(always)]
fn smoothstep(edge0: f32, edge1: f32, x: f32) -> f32 {
    let t = clamp01((x - edge0) / (edge1 - edge0));
    t * t * (3.0 - 2.0 * t)
}

#[inline(always)]
fn pcg_hash(v: u32) -> u32 {
    let state = v.wrapping_mul(747_796_405).wrapping_add(2_891_336_453);
    let shift = (state >> 28).wrapping_add(4);
    let word = ((state >> shift) ^ state).wrapping_mul(277_803_737);
    (word >> 22) ^ word
}

#[inline(always)]
fn hash21(ix: i32, iy: i32) -> f32 {
    let h = pcg_hash((ix as u32) ^ pcg_hash(iy as u32));
    ((h & 0x00FF_FFFF) as f32) * (1.0 / 16_777_215.0)
}

#[inline(always)]
fn grad21(ix: i32, iy: i32) -> (f32, f32) {
    let gx = hash21(ix, iy) * 2.0 - 1.0;
    let gy = hash21(ix.wrapping_add(57), iy.wrapping_add(113)) * 2.0 - 1.0;
    (gx, gy)
}

#[inline(always)]
fn gnoise(px: f32, py: f32) -> f32 {
    let ix_f = px.floor();
    let iy_f = py.floor();
    let ix = ix_f as i32;
    let iy = iy_f as i32;
    let fx = px - ix_f;
    let fy = py - iy_f;
    let ux = fx * fx * fx * (fx * (fx * 6.0 - 15.0) + 10.0);
    let uy = fy * fy * fy * (fy * (fy * 6.0 - 15.0) + 10.0);

    let (g00x, g00y) = grad21(ix, iy);
    let (g10x, g10y) = grad21(ix.wrapping_add(1), iy);
    let (g01x, g01y) = grad21(ix, iy.wrapping_add(1));
    let (g11x, g11y) = grad21(ix.wrapping_add(1), iy.wrapping_add(1));

    let d00 = g00x * fx + g00y * fy;
    let d10 = g10x * (fx - 1.0) + g10y * fy;
    let d01 = g01x * fx + g01y * (fy - 1.0);
    let d11 = g11x * (fx - 1.0) + g11y * (fy - 1.0);

    let nx0 = d00 + (d10 - d00) * ux;
    let nx1 = d01 + (d11 - d01) * ux;
    let v = nx0 + (nx1 - nx0) * uy;
    clamp01(0.5 + 0.85 * v)
}

#[inline(always)]
fn fbm3(px: f32, py: f32) -> f32 {
    let mut v = 0.60 * gnoise(px, py);
    let nx = (0.80 * px + 0.60 * py) * 1.94 + 13.7;
    let ny = (-0.60 * px + 0.80 * py) * 1.94 + 7.3;
    v += 0.28 * gnoise(nx, ny);
    let nx2 = (0.80 * nx + 0.60 * ny) * 1.97 + 5.1;
    let ny2 = (-0.60 * nx + 0.80 * ny) * 1.97 + 19.4;
    v += 0.12 * gnoise(nx2, ny2);
    v
}

#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn eval_aurora_curtain(
    px: f32,
    py: f32,
    uv_x: f32,
    flow: f32,
    base_y: f32,
    freq_x: f32,
    amp_y: f32,
    height_up: f32,
    slant: f32,
    seed: f32,
) -> (f32, f32) {
    let x_warp = (fbm3(
        px * (freq_x * 0.72) + flow * 0.24 + seed,
        seed * 1.7 + flow * 0.08,
    ) - 0.5)
        * 0.85;
    let x_eff = px + x_warp;

    let wave1 = (x_eff * (2.1 * freq_x) + flow * 0.55 + seed * 3.1).sin();
    let wave2 = (x_eff * (3.7 * freq_x) - flow * 0.38 + seed * 5.7).sin() * 0.45;
    let fold_noise = (fbm3(x_eff * (freq_x * 1.15) - flow * 0.18, seed * 2.9 + py * 0.35) - 0.5) * 1.25;

    let ridge_y = base_y + (wave1 * 0.48 + wave2 * 0.32 + fold_noise * 0.65) * amp_y;

    let dx = 0.035_f32;
    let wave1_r = ((x_eff + dx) * (2.1 * freq_x) + flow * 0.55 + seed * 3.1).sin();
    let wave2_r = ((x_eff + dx) * (3.7 * freq_x) - flow * 0.38 + seed * 5.7).sin() * 0.45;
    let slope = ((wave1_r - wave1) * 0.48 + (wave2_r - wave2) * 0.32).abs() / dx;
    let fold_boost = 0.78 + 0.55 * smoothstep(0.3, 2.2, slope);

    let dy = py - ridge_y;
    let eff_height = height_up.max(0.08);

    let below_fade = (-(-dy).max(0.0) * 18.0).exp();
    let up_norm = dy.max(0.0) / eff_height;
    let above_fade = (-up_norm * 2.35).exp() * smoothstep(1.35, 0.0, up_norm);

    let core_dist = if dy > 0.0 {
        dy / (eff_height * 0.22).max(0.025)
    } else {
        -dy / 0.032
    };
    let core = (-(core_dist * core_dist) * 1.9).exp() * fold_boost;

    let ray_x = (x_eff - dy * slant) * (5.2 * freq_x) + flow * 0.22 + seed * 4.3;
    let ray_y = dy * 1.35 - flow * 0.14 + seed;
    let ray_coarse = fbm3(ray_x, ray_y);
    let ray_fine = gnoise(ray_x * 2.6 + seed * 9.1, ray_y * 0.7 - flow * 0.35);
    let rays = (0.56 + (1.28 - 0.56) * smoothstep(0.22, 0.84, ray_coarse * 0.68 + ray_fine * 0.32)) * 0.86;

    let edge_soft = smoothstep(0.0, 0.14, uv_x) * smoothstep(1.0, 0.86, uv_x);
    let veil_env = if dy >= 0.0 { above_fade } else { below_fade } * (0.55 + 0.45 * edge_soft);

    let core_out = core * rays * (0.65 + 0.35 * edge_soft) * 0.88;
    let veil_out = veil_env * rays * fold_boost * 0.72;
    (core_out, veil_out)
}

#[inline(always)]
#[allow(clippy::too_many_arguments)]
fn particle_layer(
    uv_x: f32,
    uv_y: f32,
    aspect_x: f32,
    t: f32,
    flow: f32,
    grid_scale: f32,
    drift_x: f32,
    drift_y: f32,
    seed_off: f32,
) -> f32 {
    let px = uv_x * (aspect_x * grid_scale) + drift_x * flow + seed_off;
    let py = uv_y * grid_scale + drift_y * flow + seed_off * 0.63;
    let cx_f = px.floor();
    let cy_f = py.floor();
    let cx = cx_f as i32;
    let cy = cy_f as i32;
    let fx = px - cx_f;
    let fy = py - cy_f;

    let present = hash21(cx.wrapping_add(91), cy.wrapping_add(217));
    if present <= 0.78 {
        return 0.0;
    }

    let ox = (seed_off * 17.0) as i32;
    let oy = (seed_off * 31.0) as i32;
    let rnd_x = hash21(cx.wrapping_add(ox), cy.wrapping_add(oy));
    let rnd_y = hash21(cx.wrapping_add(ox).wrapping_add(57), cy.wrapping_add(oy).wrapping_add(113));

    let phase = present * 62.83 + rnd_x * 19.0;
    let center_x = 0.22 + rnd_x * 0.56 + 0.07 * (t * 0.45 + phase).sin();
    let center_y = 0.22 + rnd_y * 0.56 + 0.07 * (t * 0.38 + phase * 1.3).cos();

    let dx = fx - center_x;
    let dy = fy - center_y;
    let d_sq = dx * dx + dy * dy;
    let d = d_sq.sqrt();

    let radius = 0.028 + (0.062 - 0.028) * rnd_y;
    let mut core = clamp01((radius - d) / (radius * 0.85).max(1e-4));
    core = core * core * (3.0 - 2.0 * core);
    let halo = (-d_sq / (radius * radius * 5.5).max(1e-5)).exp() * 0.36;
    let twinkle = 0.45 + 0.55 * (t * (1.1 + rnd_x * 1.8) + phase).sin();
    (core + halo) * twinkle * 0.78
}

#[inline(always)]
fn mix3(a: [f32; 3], b: [f32; 3], t: f32) -> [f32; 3] {
    let inv = 1.0 - t;
    [
        a[0] * inv + b[0] * t,
        a[1] * inv + b[1] * t,
        a[2] * inv + b[2] * t,
    ]
}

#[inline(always)]
fn add3(a: [f32; 3], b: [f32; 3]) -> [f32; 3] {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}

#[inline(always)]
fn scale3(a: [f32; 3], s: f32) -> [f32; 3] {
    [a[0] * s, a[1] * s, a[2] * s]
}

/// 渲染极光背景静态帧到 RGBA8888 缓冲区。
///
/// 返回 `(rw, rh, rgba_bytes)`；`rw * rh * 4 == rgba_bytes.len()`。
pub fn render_aurora_frame_impl(
    width: i32,
    height: i32,
    palette: [[f32; 3]; 5],
    time: f64,
    flow_phase: f64,
    overlay: [f32; 4],
) -> Option<(usize, usize, Vec<u8>)> {
    if width <= 0 || height <= 0 {
        return None;
    }
    let t = if time.is_finite() { time as f32 } else { 0.0 };
    let flow = if flow_phase.is_finite() {
        flow_phase as f32
    } else {
        0.0
    };

    let rw = ((width as f64) * RENDER_SCALE)
        .floor()
        .max(MIN_RENDER_WIDTH as f64)
        .min(MAX_RENDER_WIDTH as f64) as usize;
    let rh = ((height as f64) * RENDER_SCALE)
        .floor()
        .max(MIN_RENDER_HEIGHT as f64)
        .min(MAX_RENDER_HEIGHT as f64) as usize;

    let aspect = ((width as f32) / (height as f32).max(1.0)).clamp(0.65, 2.25);
    let aspect_x = 1.0 + (aspect - 1.0) * 0.56;

    let c_primary = palette[0];
    let c_second = palette[1];
    let c_accent = palette[2];
    let c_anchor = palette[3];
    let c_mid = palette[4];

    let noise_angle = t * (2.0 * std::f32::consts::PI / 20.0);
    let noise_ox = noise_angle.sin() * 0.5;
    let noise_oy = noise_angle.cos() * 0.5;

    let ang = -0.11 + 0.04 * (flow * 0.17).sin();
    let ca = ang.cos();
    let sa = ang.sin();

    let ambient_color = add3(scale3(c_primary, 0.55), scale3(c_second, 0.45));
    let c_cur2_core = add3(scale3(c_primary, 0.48), scale3(c_accent, 0.52));
    let c_cur3_core = add3(scale3(c_accent, 0.76), [0.24, 0.24, 0.24]);
    let c_cur3_core_mix = add3(scale3(c_second, 0.35), scale3(c_cur3_core, 0.65));
    let c_cur4_veil = add3(scale3(c_accent, 0.50), scale3(c_primary, 0.50));
    let c_cur4_core = add3(scale3(c_accent, 0.62), [0.38, 0.38, 0.38]);
    let hot_tint = add3(scale3(c_accent, 0.38), [0.62, 0.62, 0.62]);
    let dust_far_tint = add3(scale3(c_accent, 0.32), [0.68, 0.68, 0.68]);
    let dust_near_tint = add3(scale3(c_primary, 0.42), [0.58, 0.58, 0.58]);
    let ov_a = if overlay[3].is_finite() {
        clamp01(overlay[3])
    } else {
        0.0
    };
    let ov_rgb = [overlay[0], overlay[1], overlay[2]];

    let inv_w = if rw > 1 { 1.0 / ((rw - 1) as f32) } else { 0.0 };
    let inv_h = if rh > 1 { 1.0 / ((rh - 1) as f32) } else { 0.0 };

    let mut rgba = vec![0u8; rw * rh * 4];
    let row_stride = rw * 4;

    rgba.par_chunks_mut(row_stride).enumerate().for_each(|(row_idx, row)| {
        let uv_y = 1.0 - (row_idx as f32) * inv_h;
        let p0_y = uv_y - 0.5;
        let v_grad = smoothstep(0.0, 1.0, uv_y);
        let deep_base = scale3(c_anchor, 0.42 + 0.20 * v_grad);
        let hy = (uv_y - 0.42) * 1.5;
        let vy = (uv_y - 0.48) * 1.14;
        let hy_sq = hy * hy;
        let vy_sq = vy * vy;

        for x_idx in 0..rw {
            let uv_x = (x_idx as f32) * inv_w;
            let p0_x = (uv_x - 0.5) * aspect_x;

            // 1. 深邃夜空与氛围基底
            let bg_mist = fbm3(
                p0_x * 1.15 + noise_ox * 0.45 + flow * 0.04,
                p0_y * 1.15 + noise_oy * 0.45 - flow * 0.03,
            );
            let mist_t = smoothstep(0.25, 0.85, bg_mist);
            let sky_tint = mix3(scale3(c_anchor, 0.58), scale3(c_mid, 0.46), mist_t);
            let mut col = add3(scale3(deep_base, 0.45), scale3(sky_tint, 0.55));

            let hx = (uv_x - 0.5) * 1.2;
            let ambient_halo = (-(hx * hx + hy_sq) * 2.4).exp();
            col = add3(col, scale3(ambient_color, ambient_halo * 0.14));

            // 2. 四层极光帷幕
            let p_aur_x = ca * p0_x - sa * p0_y;
            let p_aur_y = sa * p0_x + ca * p0_y;

            let (c1_core, c1_veil) = eval_aurora_curtain(
                p_aur_x, p_aur_y, uv_x, flow * 0.68,
                -0.02, 1.05, 0.16, 0.58, 0.24, 1.3,
            );
            let t1 = clamp01(uv_x * 0.7 + 0.15);
            let c_cur1 = mix3(c_mid, c_second, t1);
            let c_cur1_core = add3(scale3(c_cur1, 0.55), scale3(c_accent, 0.45));
            let glow1 = add3(scale3(c_cur1, c1_veil * 0.46), scale3(c_cur1_core, c1_core * 0.36));

            let (c2_core, c2_veil) = eval_aurora_curtain(
                p_aur_x, p_aur_y, uv_x, flow * 0.92 + 2.1,
                -0.11, 1.38, 0.18, 0.50, -0.20, 4.7,
            );
            let t2 = smoothstep(-0.15, 0.45, p_aur_y);
            let c_cur2_veil = mix3(c_primary, c_mid, t2);
            let glow2 = add3(scale3(c_cur2_veil, c2_veil * 0.58), scale3(c_cur2_core, c2_core * 0.64));

            let (c3_core, c3_veil) = eval_aurora_curtain(
                p_aur_x, p_aur_y, uv_x, -flow * 1.08 + 5.4,
                -0.19, 1.72, 0.15, 0.42, 0.30, 8.9,
            );
            let t3 = smoothstep(-0.22, 0.35, p_aur_y);
            let c_cur3_veil = mix3(c_second, c_primary, t3);
            let glow3 = add3(scale3(c_cur3_veil, c3_veil * 0.62), scale3(c_cur3_core_mix, c3_core * 0.78));

            let (c4_core, c4_veil) = eval_aurora_curtain(
                p_aur_x, p_aur_y, uv_x, flow * 1.28 + 9.2,
                -0.27, 2.15, 0.11, 0.30, -0.28, 13.4,
            );
            let glow4 = add3(scale3(c_cur4_veil, c4_veil * 0.42), scale3(c_cur4_core, c4_core * 0.68));

            let aurora_sum = scale3(
                add3(add3(glow1, glow2), add3(glow3, glow4)),
                0.94,
            );
            let lum_aur = aurora_sum[0] * 0.299 + aurora_sum[1] * 0.587 + aurora_sum[2] * 0.114;
            let hot_core = scale3(hot_tint, smoothstep(0.62, 1.85, lum_aur) * 0.34);

            for c in 0..3 {
                let sum_c = aurora_sum[c] + hot_core[c];
                let toned = (sum_c / (1.0 + sum_c * 0.42)).clamp(0.0, 1.0);
                let base_c = col[c].clamp(0.0, 1.0);
                col[c] = 1.0 - (1.0 - base_c) * (1.0 - toned);
            }

            // 3. 双层视差微细星尘粒子
            let aurora_presence = clamp01(lum_aur * 0.85);
            let dust_far = particle_layer(uv_x, uv_y, aspect_x, t, flow, 13.5, 0.06, -0.10, 3.7);
            let dust_near = particle_layer(uv_x, uv_y, aspect_x, t, flow, 8.2, -0.08, -0.15, 11.3);
            let far_k = dust_far * (0.28 + 0.38 * aurora_presence);
            let near_k = dust_near * (0.34 + 0.44 * aurora_presence);
            for c in 0..3 {
                col[c] += dust_far_tint[c] * far_k + dust_near_tint[c] * near_k;
            }

            // 4. 色彩提纯 + S 曲线柔对比 + 光学暗角
            for c in &mut col {
                *c = clamp01(*c);
            }
            let luma = col[0] * 0.299 + col[1] * 0.587 + col[2] * 0.114;
            let vx = (uv_x - 0.5) * 1.06;
            let vig = smoothstep(1.12, 0.22, (vx * vx + vy_sq).sqrt());
            let vig_k = 0.72 + (1.04 - 0.72) * vig;
            for c in 0..3 {
                let sat = clamp01(luma + (col[c] - luma) * 1.18);
                let sc = sat * sat * (3.0 - 2.0 * sat);
                let mut v = clamp01((sat * 0.76 + sc * 0.24) * vig_k);
                if ov_a > 0.0 {
                    v = v * (1.0 - ov_a) + ov_rgb[c] * ov_a;
                }
                row[x_idx * 4 + c] = (v * 255.0).round_ties_even().clamp(0.0, 255.0) as u8;
            }
            row[x_idx * 4 + 3] = 255;
        }
    });

    Some((rw, rh, rgba))
}

/// FFI 导出：渲染极光背景静态帧为 RGBA8888 缓冲。
///
/// 返回缓冲须由调用方经 `spk_free_buffer(ptr, *out_len)` 释放。
/// `*out_width` / `*out_height` 写出实际渲染网格尺寸（最大 240×150）。
#[no_mangle]
pub extern "C" fn spk_render_aurora_frame(
    width: c_int,
    height: c_int,
    palette_rgb_15: *const f32,
    time: c_double,
    flow_phase: c_double,
    overlay_rgba_4: *const f32,
    out_width: *mut c_int,
    out_height: *mut c_int,
    out_len: *mut usize,
) -> *mut c_void {
    catch_to_raw(|| {
        if palette_rgb_15.is_null()
            || out_width.is_null()
            || out_height.is_null()
            || out_len.is_null()
            || width <= 0
            || height <= 0
        {
            return std::ptr::null_mut();
        }
        // SAFETY: 指针已判空；调用方按契约提供 15 个 f32（palette）和可选 4 个 f32（overlay）。
        let p = unsafe { std::slice::from_raw_parts(palette_rgb_15, 15) };
        let palette = [
            [p[0], p[1], p[2]],
            [p[3], p[4], p[5]],
            [p[6], p[7], p[8]],
            [p[9], p[10], p[11]],
            [p[12], p[13], p[14]],
        ];
        let overlay = if overlay_rgba_4.is_null() {
            [0.0, 0.0, 0.0, 0.0]
        } else {
            let o = unsafe { std::slice::from_raw_parts(overlay_rgba_4, 4) };
            [o[0], o[1], o[2], o[3]]
        };

        let Some((rw, rh, rgba)) =
            render_aurora_frame_impl(width, height, palette, time, flow_phase, overlay)
        else {
            return std::ptr::null_mut();
        };

        let mut boxed = rgba.into_boxed_slice();
        let len = boxed.len();
        let ptr = boxed.as_mut_ptr() as *mut c_void;
        std::mem::forget(boxed);

        // SAFETY: 输出指针均已判空。
        unsafe {
            *out_width = rw as c_int;
            *out_height = rh as c_int;
            *out_len = len;
        }
        ptr
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn renders_expected_dimensions_and_opaque_alpha() {
        let palette = [
            [0.3, 0.55, 0.86],
            [0.16, 0.78, 0.71],
            [0.71, 0.43, 1.0],
            [0.05, 0.09, 0.19],
            [0.2, 0.35, 0.59],
        ];
        let (rw, rh, rgba) =
            render_aurora_frame_impl(960, 600, palette, 1.5, 0.8, [0.04, 0.05, 0.07, 0.15])
                .expect("should render");
        assert_eq!((rw, rh), (240, 150));
        assert_eq!(rgba.len(), rw * rh * 4);
        assert!(rgba.chunks_exact(4).all(|px| px[3] == 255));
    }

    #[test]
    fn rejects_invalid_dimensions() {
        let palette = [[0.0; 3]; 5];
        assert!(render_aurora_frame_impl(0, 100, palette, 0.0, 0.0, [0.0; 4]).is_none());
        assert!(render_aurora_frame_impl(-1, 100, palette, 0.0, 0.0, [0.0; 4]).is_none());
    }
}
