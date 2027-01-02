//! `lut.rs` —— `.cube` 1D/3D LUT 解析与并行三线性插值引擎。
//!
//! 对齐 `src/sopeek/utils/lut_utils.py` 与 `lut_preview_generator.py`：
//! - 支持 1D (`LUT_1D_SIZE`) 与 3D (`LUT_3D_SIZE`) `.cube` 文件；
//! - `rayon` 分块并行处理像素，零中间三维数组分配；
//! - 当仓库内 `cpp_lut_preview` DLL 未随包时，作为原生高速主力路径，
//!   原 Python/NumPy 实现保留为降级保底。

use std::ffi::CStr;
use std::fs;
use std::os::raw::{c_char, c_int};

use rayon::prelude::*;

use crate::{catch_to_status, STATUS_INVALID_ARG, STATUS_IO_ERROR, STATUS_OK};

/// 解析后的 `.cube` LUT 数据。
pub struct ParsedCubeLut {
    pub is_3d: bool,
    pub size: usize,
    /// 3D：`size^3 * 3` 连续 `[r, g, b, ...]`（按 `((b * size) + g) * size + r` 索引）；
    /// 1D：`size * 3` 连续 `[r0..rn, g0..gn, b0..bn]`（取每行第 0 分量，与 Python 对齐）。
    pub data: Vec<f32>,
}

/// 解析 `.cube` 文本内容。
pub fn parse_cube_lut(content: &str) -> Option<ParsedCubeLut> {
    let mut is_3d = true;
    let mut size: usize = 0;
    let mut data: Vec<f32> = Vec::new();
    let mut in_data = false;

    for raw_line in content.lines() {
        let line = raw_line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if !in_data {
            if let Some(rest) = line.strip_prefix("LUT_3D_SIZE") {
                if let Some(tok) = rest.split_whitespace().next() {
                    if let Ok(n) = tok.parse::<usize>() {
                        if (2..=256).contains(&n) {
                            is_3d = true;
                            size = n;
                            data.reserve(n * n * n * 3);
                        }
                    }
                }
                continue;
            }
            if let Some(rest) = line.strip_prefix("LUT_1D_SIZE") {
                if let Some(tok) = rest.split_whitespace().next() {
                    if let Ok(n) = tok.parse::<usize>() {
                        if (2..=65536).contains(&n) {
                            is_3d = false;
                            size = n;
                            data.reserve(n * 3);
                        }
                    }
                }
                continue;
            }
            if line.starts_with("TITLE")
                || line.starts_with("DOMAIN_MIN")
                || line.starts_with("DOMAIN_MAX")
            {
                continue;
            }
            in_data = true;
        }

        let mut parts = line.split_whitespace();
        let (Some(rs), Some(gs), Some(bs)) = (parts.next(), parts.next(), parts.next()) else {
            continue;
        };
        if parts.next().is_some() {
            continue;
        }
        let (Ok(r), Ok(g), Ok(b)) = (rs.parse::<f32>(), gs.parse::<f32>(), bs.parse::<f32>()) else {
            continue;
        };
        if !(r.is_finite() && g.is_finite() && b.is_finite()) {
            continue;
        }
        data.push(r);
        data.push(g);
        data.push(b);
    }

    if size < 2 {
        return None;
    }

    if is_3d {
        let expected = size.checked_mul(size)?.checked_mul(size)?.checked_mul(3)?;
        if data.len() != expected {
            return None;
        }
        Some(ParsedCubeLut { is_3d: true, size, data })
    } else {
        // 与 Python `CubeLUTParser` + `_apply_1d_lut_numpy` 保持一致：
        // 文件有 `size` 行 (r, g, b) 或历史格式 `size * 3` 行（每行 [0]）。
        let n_rows = data.len() / 3;
        if n_rows == size {
            let mut planar = vec![0.0_f32; size * 3];
            for i in 0..size {
                planar[i] = data[i * 3];
                planar[size + i] = data[i * 3 + 1];
                planar[2 * size + i] = data[i * 3 + 2];
            }
            Some(ParsedCubeLut {
                is_3d: false,
                size,
                data: planar,
            })
        } else if n_rows == size * 3 {
            let mut planar = vec![0.0_f32; size * 3];
            for i in 0..(size * 3) {
                planar[i] = data[i * 3];
            }
            Some(ParsedCubeLut {
                is_3d: false,
                size,
                data: planar,
            })
        } else {
            None
        }
    }
}

#[inline(always)]
fn eval_3d_trilinear(r: f32, g: f32, b: f32, lut: &[f32], size: usize) -> [f32; 3] {
    let max_i = size - 1;
    let scale = max_i as f32;

    let rc = r.clamp(0.0, 1.0) * scale;
    let gc = g.clamp(0.0, 1.0) * scale;
    let bc = b.clamp(0.0, 1.0) * scale;

    let r0 = rc.floor() as usize;
    let g0 = gc.floor() as usize;
    let b0 = bc.floor() as usize;
    let r1 = (r0 + 1).min(max_i);
    let g1 = (g0 + 1).min(max_i);
    let b1 = (b0 + 1).min(max_i);

    let fr = rc - (r0 as f32);
    let fg = gc - (g0 as f32);
    let fb = bc - (b0 as f32);
    let ifr = 1.0 - fr;
    let ifg = 1.0 - fg;
    let ifb = 1.0 - fb;

    let row = size * 3;
    let slice = size * row;

    let base000 = b0 * slice + g0 * row + r0 * 3;
    let base100 = b0 * slice + g0 * row + r1 * 3;
    let base010 = b0 * slice + g1 * row + r0 * 3;
    let base110 = b0 * slice + g1 * row + r1 * 3;
    let base001 = b1 * slice + g0 * row + r0 * 3;
    let base101 = b1 * slice + g0 * row + r1 * 3;
    let base011 = b1 * slice + g1 * row + r0 * 3;
    let base111 = b1 * slice + g1 * row + r1 * 3;

    let mut out = [0.0_f32; 3];
    for c in 0..3 {
        let c000 = lut[base000 + c];
        let c100 = lut[base100 + c];
        let c010 = lut[base010 + c];
        let c110 = lut[base110 + c];
        let c001 = lut[base001 + c];
        let c101 = lut[base101 + c];
        let c011 = lut[base011 + c];
        let c111 = lut[base111 + c];

        let c00 = c000 * ifr + c100 * fr;
        let c10 = c010 * ifr + c110 * fr;
        let c01 = c001 * ifr + c101 * fr;
        let c11 = c011 * ifr + c111 * fr;

        let c0 = c00 * ifg + c10 * fg;
        let c1 = c01 * ifg + c11 * fg;
        out[c] = c0 * ifb + c1 * fb;
    }
    out
}

#[inline(always)]
fn eval_1d_interp(v: f32, table: &[f32], max_i: usize, scale: f32) -> f32 {
    let x = v.clamp(0.0, 1.0) * scale;
    let i0 = x.floor() as usize;
    let i1 = (i0 + 1).min(max_i);
    let t = x - (i0 as f32);
    table[i0] * (1.0 - t) + table[i1] * t
}

/// 将 3D LUT 应用于 RGB8 像素缓冲。
pub fn apply_3d_lut_u8_impl(src: &[u8], dst: &mut [u8], lut: &[f32], size: usize) -> bool {
    if size < 2 || src.len() != dst.len() || src.len() % 3 != 0 {
        return false;
    }
    let Some(expected) = size.checked_mul(size).and_then(|v| v.checked_mul(size)).and_then(|v| v.checked_mul(3)) else {
        return false;
    };
    if lut.len() != expected {
        return false;
    }

    const INV_255: f32 = 1.0 / 255.0;
    const CHUNK_BYTES: usize = 4096 * 3;
    dst.par_chunks_mut(CHUNK_BYTES)
        .zip(src.par_chunks(CHUNK_BYTES))
        .for_each(|(out_chunk, in_chunk)| {
            for (o, i) in out_chunk.chunks_exact_mut(3).zip(in_chunk.chunks_exact(3)) {
                let res = eval_3d_trilinear(
                    (i[0] as f32) * INV_255,
                    (i[1] as f32) * INV_255,
                    (i[2] as f32) * INV_255,
                    lut,
                    size,
                );
                o[0] = (res[0].clamp(0.0, 1.0) * 255.0) as u8;
                o[1] = (res[1].clamp(0.0, 1.0) * 255.0) as u8;
                o[2] = (res[2].clamp(0.0, 1.0) * 255.0) as u8;
            }
        });
    true
}

/// 将 1D LUT 应用于 RGB8 像素缓冲。
pub fn apply_1d_lut_u8_impl(
    src: &[u8],
    dst: &mut [u8],
    r_lut: &[f32],
    g_lut: &[f32],
    b_lut: &[f32],
) -> bool {
    let size = r_lut.len();
    if size < 2 || g_lut.len() != size || b_lut.len() != size || src.len() != dst.len() || src.len() % 3 != 0 {
        return false;
    }
    let max_i = size - 1;
    let scale = max_i as f32;
    const INV_255: f32 = 1.0 / 255.0;

    // 对 RGB8 输入可直接构建 256 项查表（极快，O(N) 一次数组索引）。
    let mut r_tab = [0u8; 256];
    let mut g_tab = [0u8; 256];
    let mut b_tab = [0u8; 256];
    for v in 0..256 {
        let f = (v as f32) * INV_255;
        r_tab[v] = (eval_1d_interp(f, r_lut, max_i, scale).clamp(0.0, 1.0) * 255.0) as u8;
        g_tab[v] = (eval_1d_interp(f, g_lut, max_i, scale).clamp(0.0, 1.0) * 255.0) as u8;
        b_tab[v] = (eval_1d_interp(f, b_lut, max_i, scale).clamp(0.0, 1.0) * 255.0) as u8;
    }

    for (o, i) in dst.chunks_exact_mut(3).zip(src.chunks_exact(3)) {
        o[0] = r_tab[i[0] as usize];
        o[1] = g_tab[i[1] as usize];
        o[2] = b_tab[i[2] as usize];
    }
    true
}

/// 将 3D LUT 应用于 float32 RGB 缓冲（`[0.0, 1.0]`）。
pub fn apply_3d_lut_f32_impl(src: &[f32], dst: &mut [f32], lut: &[f32], size: usize) -> bool {
    if size < 2 || src.len() != dst.len() || src.len() % 3 != 0 {
        return false;
    }
    let Some(expected) = size.checked_mul(size).and_then(|v| v.checked_mul(size)).and_then(|v| v.checked_mul(3)) else {
        return false;
    };
    if lut.len() != expected {
        return false;
    }

    const CHUNK_FLOATS: usize = 4096 * 3;
    dst.par_chunks_mut(CHUNK_FLOATS)
        .zip(src.par_chunks(CHUNK_FLOATS))
        .for_each(|(out_chunk, in_chunk)| {
            for (o, i) in out_chunk.chunks_exact_mut(3).zip(in_chunk.chunks_exact(3)) {
                let res = eval_3d_trilinear(i[0], i[1], i[2], lut, size);
                o[0] = res[0];
                o[1] = res[1];
                o[2] = res[2];
            }
        });
    true
}

/// FFI 导出：一步完成 `.cube` 文件读取、解析与应用（RGB8 → RGB8）。
#[no_mangle]
pub extern "C" fn spk_apply_cube_lut_file_u8(
    lut_path: *const c_char,
    src_rgb: *const u8,
    dst_rgb: *mut u8,
    pixel_count: usize,
) -> c_int {
    catch_to_status(STATUS_INVALID_ARG, || {
        if lut_path.is_null() || src_rgb.is_null() || dst_rgb.is_null() || pixel_count == 0 {
            return STATUS_INVALID_ARG;
        }
        // SAFETY: lut_path 已判空，UTF-8 C 字符串。
        let path_str = match unsafe { CStr::from_ptr(lut_path) }.to_str() {
            Ok(s) if !s.is_empty() => s,
            _ => return STATUS_INVALID_ARG,
        };
        let content = match fs::read_to_string(path_str) {
            Ok(s) => s,
            Err(_) => return STATUS_IO_ERROR,
        };
        let Some(parsed) = parse_cube_lut(&content) else {
            return STATUS_INVALID_ARG;
        };
        let byte_len = match pixel_count.checked_mul(3) {
            Some(v) => v,
            None => return STATUS_INVALID_ARG,
        };
        // SAFETY: 指针已判空且长度由调用方保证为 pixel_count * 3。
        let src = unsafe { std::slice::from_raw_parts(src_rgb, byte_len) };
        let dst = unsafe { std::slice::from_raw_parts_mut(dst_rgb, byte_len) };
        let ok = if parsed.is_3d {
            apply_3d_lut_u8_impl(src, dst, &parsed.data, parsed.size)
        } else {
            let n = parsed.size;
            apply_1d_lut_u8_impl(
                src,
                dst,
                &parsed.data[0..n],
                &parsed.data[n..2 * n],
                &parsed.data[2 * n..3 * n],
            )
        };
        if ok { STATUS_OK } else { STATUS_INVALID_ARG }
    })
}

/// FFI 导出：直接将内存中的 3D LUT 应用于 float32 RGB 缓冲。
#[no_mangle]
pub extern "C" fn spk_apply_3d_lut_f32(
    src_rgb: *const f32,
    dst_rgb: *mut f32,
    pixel_count: usize,
    lut_rgb: *const f32,
    lut_size: c_int,
) -> c_int {
    catch_to_status(STATUS_INVALID_ARG, || {
        if src_rgb.is_null() || dst_rgb.is_null() || lut_rgb.is_null() || pixel_count == 0 || lut_size < 2 {
            return STATUS_INVALID_ARG;
        }
        let size = lut_size as usize;
        let Some(len) = pixel_count.checked_mul(3) else {
            return STATUS_INVALID_ARG;
        };
        let Some(lut_len) = size.checked_mul(size).and_then(|v| v.checked_mul(size)).and_then(|v| v.checked_mul(3)) else {
            return STATUS_INVALID_ARG;
        };
        // SAFETY: 指针已判空且长度经 checked_mul 校验。
        let src = unsafe { std::slice::from_raw_parts(src_rgb, len) };
        let dst = unsafe { std::slice::from_raw_parts_mut(dst_rgb, len) };
        let lut = unsafe { std::slice::from_raw_parts(lut_rgb, lut_len) };
        if apply_3d_lut_f32_impl(src, dst, lut, size) {
            STATUS_OK
        } else {
            STATUS_INVALID_ARG
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn identity_3d_lut_preserves_colors() {
        let size = 4usize;
        let mut lut = Vec::with_capacity(size * size * size * 3);
        for b in 0..size {
            for g in 0..size {
                for r in 0..size {
                    lut.push(r as f32 / (size - 1) as f32);
                    lut.push(g as f32 / (size - 1) as f32);
                    lut.push(b as f32 / (size - 1) as f32);
                }
            }
        }
        let src = [0u8, 0, 0, 128, 64, 255, 255, 255, 255];
        let mut dst = [0u8; 9];
        assert!(apply_3d_lut_u8_impl(&src, &mut dst, &lut, size));
        for (a, b) in src.iter().zip(dst.iter()) {
            assert!((*a as i32 - *b as i32).abs() <= 1);
        }
    }

    #[test]
    fn parses_valid_3d_cube_and_rejects_bad() {
        let mut text = String::from("TITLE \"Test\"\nLUT_3D_SIZE 2\n");
        for b in 0..2 {
            for g in 0..2 {
                for r in 0..2 {
                    text.push_str(&format!("{} {} {}\n", r as f32, g as f32, b as f32));
                }
            }
        }
        let parsed = parse_cube_lut(&text).expect("valid 3d cube");
        assert!(parsed.is_3d);
        assert_eq!(parsed.size, 2);
        assert_eq!(parsed.data.len(), 24);
        assert!(parse_cube_lut("LUT_3D_SIZE 2\n0 0 0\n").is_none());
    }
}
