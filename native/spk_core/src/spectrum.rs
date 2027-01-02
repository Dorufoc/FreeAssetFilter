//! `spectrum.rs` —— 音乐频谱 STFT + 64 对数频带聚合原生内核（`spk_analyze_spectrum`）。
//!
//! 精确对齐 `src/sopeek/services/music_spectrum_service.py` 的全部参数：
//! - `SAMPLE_RATE = 22050`, `FFT_SIZE = 4096`, `HOP_SIZE = 512`
//! - `BAND_COUNT = 64`, `MIN_FREQ_HZ = 40.0`, `MAX_FREQ_HZ = 11025.0`, `DB_FLOOR = -80.0`
//!
//! 性能优化：
//! 1. **实数 FFT 折叠优化**：4096 点实序列 FFT 等价于 1 次 2048 点复数 FFT + 一次线性蝶形解包，
//!    计算量与内存流量直接砍半；
//! 2. **预计算表**：Hann 窗、位反转表、复数旋转因子、64 个稀疏频带 `[low, high, inv_len]`
//!    全部在 `Lazy` 中只算一次；
//! 3. **多核并行 + 线程局部 scratch**：`rayon` 按批并行处理帧，每线程复用 2048 点复数缓冲，
//!    零每帧堆分配；
//! 4. **无依赖 IEEE 754 binary16 输出**：直接写回 `u16` 位模式，Python 端零拷贝 `view(np.float16)`。

use std::f64::consts::PI;
use std::os::raw::c_int;

use once_cell::sync::Lazy;
use rayon::prelude::*;

use crate::{catch_to_status, STATUS_INVALID_ARG, STATUS_OK};

pub const SAMPLE_RATE: f64 = 22050.0;
pub const FFT_SIZE: usize = 4096;
pub const HALF_FFT: usize = FFT_SIZE / 2; // 2048
pub const BIN_COUNT: usize = FFT_SIZE / 2 + 1; // 2049
pub const HOP_SIZE: usize = 512;
pub const BAND_COUNT: usize = 64;
pub const MIN_FREQ_HZ: f64 = 40.0;
pub const MAX_FREQ_HZ: f64 = SAMPLE_RATE / 2.0;
pub const DB_FLOOR: f32 = -80.0;

struct SpectrumPlan {
    window: Vec<f32>,
    power_scale_sq: f32,
    bit_rev: Vec<u16>,
    /// 复数 FFT 蝶形各级旋转因子，按 stage 顺序扁平拼接。
    /// stage 长度依次为 2, 4, 8, ..., 2048，总表长 2047。
    stage_twiddles: Vec<(f32, f32)>,
    /// 实数 FFT 解包因子 `exp(-2πi k / 4096)` for `k = 1..2048`。
    unpack_twiddles: Vec<(f32, f32)>,
    /// 64 个对数频带对应的稀疏 FFT bin 区间 `(low, high, 1.0 / (high - low))`。
    bands: [(usize, usize, f32); BAND_COUNT],
}

static PLAN: Lazy<SpectrumPlan> = Lazy::new(|| {
    // 1. np.hanning(4096): 0.5 - 0.5 * cos(2π n / (N - 1))
    let mut window = Vec::with_capacity(FFT_SIZE);
    let mut win_sum = 0.0_f64;
    let denom = (FFT_SIZE - 1) as f64;
    for n in 0..FFT_SIZE {
        let w = 0.5 - 0.5 * (2.0 * PI * (n as f64) / denom).cos();
        let wf = w as f32;
        window.push(wf);
        win_sum += wf as f64;
    }
    let power_scale = (2.0 / win_sum) as f32;
    let power_scale_sq = power_scale * power_scale;

    // 2. 2048 点位反转表（log2(2048) = 11）
    let mut bit_rev = vec![0u16; HALF_FFT];
    for i in 0..HALF_FFT {
        let mut x = i;
        let mut r = 0usize;
        for _ in 0..11 {
            r = (r << 1) | (x & 1);
            x >>= 1;
        }
        bit_rev[i] = r as u16;
    }

    // 3. 2048 点复数前向 FFT 旋转因子
    let mut stage_twiddles = Vec::with_capacity(HALF_FFT - 1);
    let mut len = 2usize;
    while len <= HALF_FFT {
        let half = len / 2;
        for j in 0..half {
            let angle = -2.0 * PI * (j as f64) / (len as f64);
            stage_twiddles.push((angle.cos() as f32, angle.sin() as f32));
        }
        len <<= 1;
    }

    // 4. 4096 点实数 FFT 解包因子
    let mut unpack_twiddles = Vec::with_capacity(HALF_FFT);
    for k in 0..HALF_FFT {
        let angle = -2.0 * PI * (k as f64) / (FFT_SIZE as f64);
        unpack_twiddles.push((angle.cos() as f32, angle.sin() as f32));
    }

    // 5. 对数频带稀疏区间（精确对齐 np.geomspace + np.searchsorted）
    let mut freqs = Vec::with_capacity(BIN_COUNT);
    let df = SAMPLE_RATE / (FFT_SIZE as f64);
    for k in 0..BIN_COUNT {
        freqs.push((k as f64) * df);
    }
    let ratio = (MAX_FREQ_HZ / MIN_FREQ_HZ).powf(1.0 / (BAND_COUNT as f64));
    let mut indices = [0usize; BAND_COUNT + 1];
    for i in 0..=BAND_COUNT {
        let edge = if i == BAND_COUNT {
            MAX_FREQ_HZ
        } else {
            MIN_FREQ_HZ * ratio.powi(i as i32)
        };
        // np.searchsorted(freqs, edge, side='left')
        let pos = freqs.partition_point(|&f| f < edge);
        indices[i] = pos;
    }
    let mut bands = [(0usize, 1usize, 1.0_f32); BAND_COUNT];
    for b in 0..BAND_COUNT {
        let low = indices[b].min(BIN_COUNT - 1);
        let high = indices[b + 1].max(low + 1).min(BIN_COUNT);
        bands[b] = (low, high, 1.0 / ((high - low) as f32));
    }

    SpectrumPlan {
        window,
        power_scale_sq,
        bit_rev,
        stage_twiddles,
        unpack_twiddles,
        bands,
    }
});

/// 精确 IEEE-754 `f32` → `f16` (binary16) 位编码（round-to-nearest-even）。
/// 对 `[0.0, 1.0]` 区间无分支、无外部依赖，兼容 NumPy `float16`。
#[inline(always)]
fn f32_to_f16_bits(val: f32) -> u16 {
    let bits = val.to_bits();
    let sign = ((bits >> 16) & 0x8000) as u16;
    let exp = ((bits >> 23) & 0xFF) as i32;
    let mant = bits & 0x007F_FFFF;

    if exp == 0xFF {
        return sign | 0x7C00 | if mant != 0 { 0x0200 } else { 0 };
    }

    let half_exp = exp - 127 + 15;
    if half_exp >= 31 {
        return sign | 0x7C00;
    }
    if half_exp <= 0 {
        if half_exp < -10 {
            return sign;
        }
        // 非规格化数
        let m = mant | 0x0080_0000;
        let shift = (14 - half_exp) as u32;
        let half_m = (m >> shift) + ((m >> (shift - 1)) & 1);
        return sign | (half_m as u16);
    }

    // 规格化数 + RNE 舍入
    let rounded = mant + 0x0000_0FFF + ((mant >> 13) & 1);
    let mut h_exp = half_exp as u16;
    let mut h_mant = (rounded >> 13) as u16;
    if h_mant == 0x0400 {
        h_mant = 0;
        h_exp += 1;
        if h_exp >= 31 {
            return sign | 0x7C00;
        }
    }
    sign | (h_exp << 10) | h_mant
}

#[inline]
fn fft_frame_power(
    frame: &[f32],
    plan: &SpectrumPlan,
    re: &mut [f32; HALF_FFT],
    im: &mut [f32; HALF_FFT],
    power: &mut [f32; BIN_COUNT],
) {
    // 1. 加窗并按偶数/奇数索引打包成 2048 点复数数组 + 位反转重排
    for i in 0..HALF_FFT {
        let j = plan.bit_rev[i] as usize;
        let even = frame[2 * j] * plan.window[2 * j];
        let odd = frame[2 * j + 1] * plan.window[2 * j + 1];
        re[i] = even;
        im[i] = odd;
    }

    // 2. 迭代 Radix-2 Cooley-Tukey 2048 点前向复数 FFT
    let mut tw_offset = 0usize;
    let mut len = 2usize;
    while len <= HALF_FFT {
        let half = len / 2;
        let tw = &plan.stage_twiddles[tw_offset..tw_offset + half];
        let mut start = 0usize;
        while start < HALF_FFT {
            for j in 0..half {
                let (wr, wi) = tw[j];
                let idx1 = start + j;
                let idx2 = idx1 + half;
                let tr = re[idx2] * wr - im[idx2] * wi;
                let ti = re[idx2] * wi + im[idx2] * wr;
                let ur = re[idx1];
                let ui = im[idx1];
                re[idx1] = ur + tr;
                im[idx1] = ui + ti;
                re[idx2] = ur - tr;
                im[idx2] = ui - ti;
            }
            start += len;
        }
        tw_offset += half;
        len <<= 1;
    }

    // 3. 解包 4096 点实数 FFT 功率谱（k = 0..=2048）
    let scale_sq = plan.power_scale_sq;
    let z0r = re[0];
    let z0i = im[0];
    let dc = z0r + z0i;
    let nyq = z0r - z0i;
    power[0] = (dc * dc) * scale_sq;
    power[HALF_FFT] = (nyq * nyq) * scale_sq;

    let half_half = HALF_FFT / 2;
    for k in 1..half_half {
        let mk = HALF_FFT - k;
        let zr = re[k];
        let zi = im[k];
        let zmr = re[mk];
        let zmi = im[mk];

        let er = 0.5 * (zr + zmr);
        let ei = 0.5 * (zi - zmi);
        let or_ = 0.5 * (zi + zmi);
        let oi = 0.5 * (zmr - zr);

        let (wr, wi) = plan.unpack_twiddles[k];
        let tr = or_ * wr - oi * wi;
        let ti = or_ * wi + oi * wr;

        let xr = er + tr;
        let xi = ei + ti;
        power[k] = (xr * xr + xi * xi) * scale_sq;

        // 对称 bin: N/2 - k
        let xmr = er - tr;
        let xmi = -(ei - ti);
        power[mk] = (xmr * xmr + xmi * xmi) * scale_sq;
    }
    // 中点 bin (k = N/4 = 1024)：X[N/4] = Z[N/4]*，故 |X[N/4]|^2 = Re^2 + Im^2
    {
        let k = half_half;
        let zr = re[k];
        let zi = im[k];
        power[k] = (zr * zr + zi * zi) * scale_sq;
    }
}

struct Scratch {
    re: Box<[f32; HALF_FFT]>,
    im: Box<[f32; HALF_FFT]>,
    power: Box<[f32; BIN_COUNT]>,
}

impl Scratch {
    fn new() -> Self {
        Self {
            re: Box::new([0.0; HALF_FFT]),
            im: Box::new([0.0; HALF_FFT]),
            power: Box::new([0.0; BIN_COUNT]),
        }
    }
}

/// 分析单声道 float32 PCM 序列为 `[frame_count, 64]` 的 IEEE-754 f16 位数组。
pub fn analyze_spectrum_impl(pcm: &[f32], out_f16: &mut [u16]) -> Option<usize> {
    if pcm.len() < FFT_SIZE {
        return Some(0);
    }
    let frame_count = (pcm.len() - FFT_SIZE) / HOP_SIZE + 1;
    let required = frame_count.checked_mul(BAND_COUNT)?;
    if out_f16.len() < required {
        return None;
    }

    let plan = &*PLAN;
    let inv_neg_floor = 1.0 / (-DB_FLOOR);
    let slice = &mut out_f16[..required];

    slice
        .par_chunks_mut(BAND_COUNT)
        .enumerate()
        .for_each_init(Scratch::new, |scratch, (frame_idx, out_row)| {
            let start = frame_idx * HOP_SIZE;
            let frame = &pcm[start..start + FFT_SIZE];
            fft_frame_power(frame, plan, &mut scratch.re, &mut scratch.im, &mut scratch.power);

            for (b, &(low, high, inv_len)) in plan.bands.iter().enumerate() {
                let mut sum = 0.0_f32;
                for &p in &scratch.power[low..high] {
                    sum += p;
                }
                let band_power = sum * inv_len;
                let db = 10.0 * (band_power + 1e-12_f32).log10();
                let norm = ((db - DB_FLOOR) * inv_neg_floor).clamp(0.0, 1.0);
                out_row[b] = f32_to_f16_bits(norm);
            }
        });

    Some(frame_count)
}

/// FFI 导出：单声道 float32 PCM → `[frame_count, 64]` float16 位模式。
#[no_mangle]
pub extern "C" fn spk_analyze_spectrum(
    pcm: *const f32,
    sample_count: usize,
    out_f16_bits: *mut u16,
    max_frames: usize,
    out_frames: *mut usize,
) -> c_int {
    catch_to_status(STATUS_INVALID_ARG, || {
        if out_frames.is_null() {
            return STATUS_INVALID_ARG;
        }
        if sample_count < FFT_SIZE {
            unsafe {
                *out_frames = 0;
            }
            return STATUS_OK;
        }
        if pcm.is_null() || out_f16_bits.is_null() {
            return STATUS_INVALID_ARG;
        }
        let frame_count = (sample_count - FFT_SIZE) / HOP_SIZE + 1;
        if frame_count > max_frames {
            return STATUS_INVALID_ARG;
        }
        let Some(out_len) = frame_count.checked_mul(BAND_COUNT) else {
            return STATUS_INVALID_ARG;
        };
        // SAFETY: 指针已判空且长度经 checked_mul 校验。
        let pcm_slice = unsafe { std::slice::from_raw_parts(pcm, sample_count) };
        let out_slice = unsafe { std::slice::from_raw_parts_mut(out_f16_bits, out_len) };
        match analyze_spectrum_impl(pcm_slice, out_slice) {
            Some(n) => {
                unsafe {
                    *out_frames = n;
                }
                STATUS_OK
            }
            None => STATUS_INVALID_ARG,
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;

    fn f16_bits_to_f32(bits: u16) -> f32 {
        let sign = ((bits & 0x8000) as u32) << 16;
        let exp = ((bits >> 10) & 0x1F) as i32;
        let mant = (bits & 0x03FF) as u32;
        if exp == 0 {
            if mant == 0 {
                return f32::from_bits(sign);
            }
            let val = (mant as f32) * 2.0_f32.powi(-24);
            return if sign != 0 { -val } else { val };
        }
        if exp == 31 {
            return f32::from_bits(sign | 0x7F80_0000 | (mant << 13));
        }
        f32::from_bits(sign | (((exp - 15 + 127) as u32) << 23) | (mant << 13))
    }

    #[test]
    fn sine_wave_peaks_in_expected_band() {
        let n = SAMPLE_RATE as usize; // 1 秒
        let mut pcm = Vec::with_capacity(n);
        for i in 0..n {
            pcm.push((2.0 * PI * 1000.0 * (i as f64) / SAMPLE_RATE).sin() as f32);
        }
        let max_frames = (n - FFT_SIZE) / HOP_SIZE + 1;
        let mut out = vec![0u16; max_frames * BAND_COUNT];
        let count = analyze_spectrum_impl(&pcm, &mut out).expect("should succeed");
        assert_eq!(count, max_frames);
        let row = &out[..BAND_COUNT];
        let (peak_band, peak_bits) = row
            .iter()
            .copied()
            .enumerate()
            .max_by(|a, b| f16_bits_to_f32(a.1).partial_cmp(&f16_bits_to_f32(b.1)).unwrap())
            .unwrap();
        let peak_val = f16_bits_to_f32(peak_bits);
        assert!(peak_val > 0.75, "full-scale sine peak should be near 0 dB, got {}", peak_val);
        // 1 kHz 应落在第 36 频带附近
        assert!((32..=40).contains(&peak_band), "unexpected peak band {}", peak_band);
    }

    #[test]
    fn silence_is_near_zero() {
        let pcm = vec![0.0_f32; FFT_SIZE * 2];
        let max_frames = (pcm.len() - FFT_SIZE) / HOP_SIZE + 1;
        let mut out = vec![0u16; max_frames * BAND_COUNT];
        let count = analyze_spectrum_impl(&pcm, &mut out).unwrap();
        assert!(count > 0);
        assert!(out.iter().all(|&b| f16_bits_to_f32(b) <= 0.001));
    }
}
