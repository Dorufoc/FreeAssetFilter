use once_cell::sync::Lazy;
use rayon::prelude::*;
use std::collections::{HashMap, VecDeque};
use std::env;
use std::ffi::{CStr, CString};
use std::fs;
use std::os::raw::{c_char, c_int};
use std::path::{Path, PathBuf};
use std::process::{Command, Output, Stdio};
use std::sync::atomic::{AtomicU64, Ordering};
use std::sync::Mutex;
use std::thread;
use std::time::{Duration, Instant, SystemTime, UNIX_EPOCH};
use sysinfo::System;

// 模块骨架（todo 1）：T1 自研解码器 / T2 ffmpeg 管线 / T3 跳过记录 /
// 输出编码器 / image crate 回退（todo 26 移除 legacy_image_decode）。
mod decoders;
mod encoders;
mod infra;
mod legacy_image_decode;
mod t2;
mod t3;

// image crate 回退路径（todo 1 自本文件抽取至 legacy_image_decode.rs）；
// todo 26 随 image crate 一并移除。
use legacy_image_decode::decode_with_image_crate;
// todo 24：ffmpeg 视频管线已整体搬迁至 t2/t2_ffmpeg.rs，本文件仅保留薄调用层。
use t2::t2_ffmpeg::{
    available_hwaccels_from_ffmpeg, decode_stats_to_json, decode_video_with_ffmpeg,
    extract_best_video_frame_jpeg_bytes, is_video_ext, reset_decode_stats,
    set_max_concurrent_hw_video_decodes,
};
// todo 25：T3 兜底通道——扩展名跳过清单路由与解码失败 errorlog 统一补录。
use t3::skip::{
    is_t3_skip_path, path_format, record_decode_failure, skip_with_status, T3_SKIP_MESSAGE,
};

const DEFAULT_MAX_MEMORY_BYTES: usize = 200 * 1024 * 1024;
const DEFAULT_K: usize = 2;

const STATUS_OK: i32 = 0;
const STATUS_INVALID_ARG: i32 = -1;
pub(crate) const STATUS_DECODE_FAILED: i32 = -2;
const STATUS_OOM: i32 = -3;
const STATUS_NOT_FOUND: i32 = -4;
const STATUS_INTERNAL: i32 = -5;
// todo 25 已接线消费：-6 由 T3 扩展名清单路由返回、-2/-6/-7 失败补录经
// t3::skip 引用；与 STATUS_OOM=-3 区分路由（-3 低内存交 Python 回退，-7 仅
// 维度超限），见 plan todo 27 路由表。
pub(crate) const STATUS_UNSUPPORTED: i32 = -6;
pub(crate) const STATUS_TOO_LARGE: i32 = -7;

/// 内存压力刷新节流窗口（毫秒）：`generate_entry` 持 ENGINE 锁调用
/// `update_memory_pressure`，而 sysinfo `refresh_memory` 为全系统统计
/// 刷新（较重）；窗口内直接沿用上次刷新的分级结果（`paused_preload` /
/// `emergency_mode` 缓存于 engine 字段），高并发下避免所有线程在锁内
/// 排队做重复刷新（80/90/95 三档分级逻辑不变，仅刷新频率受节流）。
const MEMORY_PRESSURE_REFRESH_INTERVAL_MS: u64 = 250;

/// 上次 `refresh_memory` 的 Unix 毫秒时间戳（0 = 从未刷新）。独立原子
/// 而非 ENGINE 锁内字段——ENGINE 锁正是节流要消除的热点本身。
static LAST_MEMORY_REFRESH_MS: AtomicU64 = AtomicU64::new(0);

#[repr(C)]
pub struct NativeThumbnailResult {
    pub status: i32,
    pub width: u32,
    pub height: u32,
    pub channels: u8,
    pub len: usize,
    pub data: *mut u8,
    pub message: *mut c_char,
}

#[repr(C)]
pub struct NativeThumbnailBatchResult {
    pub status: i32,
    pub count: usize,
    pub results: *mut NativeThumbnailResult,
    pub message: *mut c_char,
}

#[derive(Clone)]
struct CacheEntry {
    data: Vec<u8>,
    width: u32,
    height: u32,
    channels: u8,
    byte_size: usize,
    accesses: VecDeque<u64>,
}

impl CacheEntry {
    fn touch(&mut self, ts: u64, k: usize) {
        self.accesses.push_back(ts);
        while self.accesses.len() > k {
            self.accesses.pop_front();
        }
    }

    fn k_th_access(&self, k: usize) -> u64 {
        if self.accesses.len() >= k {
            *self.accesses.front().unwrap_or(&0)
        } else {
            0
        }
    }
}

struct NativeEngine {
    cache: HashMap<String, CacheEntry>,
    max_memory_bytes: usize,
    used_memory_bytes: usize,
    k: usize,
    system: System,
    paused_preload: bool,
    emergency_mode: bool,
}

impl NativeEngine {
    fn new() -> Self {
        // 冷启动优化：`System::new_all()` 会全量扫描进程/CPU/磁盘/网络/组件
        // （实测 ~440ms，冷启动首请求的主要时延），而本引擎仅消费
        // `refresh_memory()` 后的 used/total 两个字段（首刷实测 <1ms）。
        // 改用空构造 `System::new()`：不做任何扫描，内存数据由
        // `update_memory_pressure` 首调时按需 `refresh_memory` 填充；
        // 分级逻辑（80/90/95 三档）不变，仅构造期不再有全系统快照。
        Self {
            cache: HashMap::new(),
            max_memory_bytes: DEFAULT_MAX_MEMORY_BYTES,
            used_memory_bytes: 0,
            k: DEFAULT_K,
            system: System::new(),
            paused_preload: false,
            emergency_mode: false,
        }
    }

    fn now_ts() -> u64 {
        SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .map(|d| d.as_millis() as u64)
            .unwrap_or(0)
    }

    fn make_cache_key(path: &str, width: u32, height: u32) -> String {
        format!("{path}|{width}x{height}")
    }

    fn update_memory_pressure(&mut self) {
        // 节流：距上次刷新不足窗口时直接沿用缓存分级结果（见
        // MEMORY_PRESSURE_REFRESH_INTERVAL_MS 文档）；CAS 确保窗口起点只有
        // 一个线程真正执行刷新，竞争失败方沿用现有分级状态。
        let now = Self::now_ts();
        let last = LAST_MEMORY_REFRESH_MS.load(Ordering::Relaxed);
        if last != 0 && now.saturating_sub(last) < MEMORY_PRESSURE_REFRESH_INTERVAL_MS {
            return;
        }
        if LAST_MEMORY_REFRESH_MS
            .compare_exchange(last, now, Ordering::AcqRel, Ordering::Relaxed)
            .is_err()
        {
            return;
        }
        self.system.refresh_memory();
        let total = self.system.total_memory() as f64;
        let used = self.system.used_memory() as f64;
        if total <= 0.0 {
            return;
        }
        let ratio = used / total;

        self.paused_preload = ratio >= 0.80;
        if ratio >= 0.90 {
            self.evict_until_budget(self.max_memory_bytes.saturating_mul(60) / 100);
        }
        self.emergency_mode = ratio >= 0.95;
    }

    fn get(&mut self, key: &str) -> Option<CacheEntry> {
        let ts = Self::now_ts();
        if let Some(entry) = self.cache.get_mut(key) {
            entry.touch(ts, self.k);
            return Some(entry.clone());
        }
        None
    }

    fn put(&mut self, key: String, mut entry: CacheEntry) {
        let ts = Self::now_ts();
        entry.touch(ts, self.k);
        let size = entry.byte_size;
        if let Some(old) = self.cache.insert(key, entry) {
            self.used_memory_bytes = self.used_memory_bytes.saturating_sub(old.byte_size);
        }
        self.used_memory_bytes = self.used_memory_bytes.saturating_add(size);
        self.evict_until_budget(self.max_memory_bytes);
    }

    fn evict_until_budget(&mut self, budget: usize) {
        while self.used_memory_bytes > budget && !self.cache.is_empty() {
            let mut victim_key = None;
            let mut oldest = u64::MAX;
            for (k, v) in &self.cache {
                let ts = v.k_th_access(self.k);
                if ts < oldest {
                    oldest = ts;
                    victim_key = Some(k.clone());
                }
            }
            if let Some(vk) = victim_key {
                if let Some(v) = self.cache.remove(&vk) {
                    self.used_memory_bytes = self.used_memory_bytes.saturating_sub(v.byte_size);
                }
            } else {
                break;
            }
        }
    }

    fn set_cache_limit(&mut self, bytes: usize) {
        self.max_memory_bytes = bytes.max(8 * 1024 * 1024);
        self.evict_until_budget(self.max_memory_bytes);
    }

    fn clear_cache(&mut self) {
        self.cache.clear();
        self.used_memory_bytes = 0;
    }
}

// todo 24：`VideoProbeInfo` / `DecodeStats` / `FrameExtractResult` /
// `HwDecodePermit` 与 ffmpeg 编排函数群已整体迁至 `t2::t2_ffmpeg`。

fn candidate_native_dir_paths() -> Vec<PathBuf> {
    let mut paths = Vec::new();

    // 优先搜索当前可执行文件所在的可信安装目录，防止不可信工作目录中的恶意 ffmpeg.exe 劫持。
    if let Ok(exe) = env::current_exe() {
        if let Some(dir) = exe.parent() {
            paths.push(dir.join("sopeek").join("core").join("native").join("bin"));
            paths.push(dir.join("core").join("native").join("bin"));
            paths.push(dir.join("native").join("bin"));
            paths.push(dir.join("sopeek").join("core").join("native"));
            paths.push(dir.join("core").join("native"));
            paths.push(dir.join("native"));
        }
    }

    if let Ok(cwd) = env::current_dir() {
        paths.push(cwd.join("src").join("sopeek").join("core").join("native").join("bin"));
        paths.push(cwd.join("sopeek").join("core").join("native").join("bin"));
        paths.push(cwd.join("core").join("native").join("bin"));
        paths.push(cwd.join("native").join("bin"));
        paths.push(cwd.join("sopeek").join("core").join("native"));
        paths.push(cwd.join("core").join("native"));
        paths.push(cwd.join("native"));
    }

    paths.push(PathBuf::from("src").join("sopeek").join("core").join("native").join("bin"));
    paths.push(PathBuf::from("sopeek").join("core").join("native").join("bin"));
    paths.push(PathBuf::from("core").join("native").join("bin"));
    paths.push(PathBuf::from("sopeek").join("core").join("native"));
    paths.push(PathBuf::from("core").join("native"));

    let mut dedup = Vec::new();
    for p in paths {
        if !dedup.iter().any(|existing: &PathBuf| existing == &p) {
            dedup.push(p);
        }
    }
    dedup
}

fn resolve_tool_path(tool_name: &str) -> Option<PathBuf> {
    for dir in candidate_native_dir_paths() {
        let candidate = dir.join(tool_name);
        if candidate.exists() {
            return Some(candidate);
        }
    }
    None
}

// `pub(crate)`：供 todo 23 `t2::ffmpeg_capability` 能力探测复用（子进程路径解析）。
pub(crate) fn ffprobe_path() -> Result<PathBuf, i32> {
    resolve_tool_path("ffprobe.exe").ok_or(STATUS_INTERNAL)
}

pub(crate) fn ffmpeg_path() -> Result<PathBuf, i32> {
    resolve_tool_path("ffmpeg.exe").ok_or(STATUS_INTERNAL)
}

/// Windows「不分配控制台窗口」创建标志（winbase.h `CREATE_NO_WINDOW`）。
#[cfg(windows)]
pub(crate) const CREATE_NO_WINDOW: u32 = 0x0800_0000;
/// Windows 低优先级类（winbase.h `BELOW_NORMAL_PRIORITY_CLASS`），
/// 保证批量视频缩略图子进程绝不抢占其他前台应用 CPU。
#[cfg(windows)]
pub(crate) const BELOW_NORMAL_PRIORITY_CLASS: u32 = 0x0000_4000;
/// 子进程 stdout/stderr 单流最大读取上限（2 MiB），防止坏视频刷屏日志致 OOM。
const MAX_SUBPROCESS_PIPE_BYTES: u64 = 2 * 1024 * 1024;

/// 统一构造「窗口隐藏 + 低于普通优先级」的子进程命令。
///
/// 打包为 PyInstaller GUI 子系统（`console=False`）后，父进程没有控制台；
/// 此时以默认 flags 启动控制台子程序（ffmpeg/ffprobe）会让系统为每个子进程
/// 新建一个可见控制台窗口——批量生成视频缩略图时就是用户看到的满屏黑窗。
/// 开发态父进程 `python.exe` 自带控制台、子进程继承控制台，故不弹窗。
///
/// 所有拉起 ffmpeg/ffprobe 的位置都必须经本函数构造 `Command`。
pub(crate) fn hidden_command(program: impl AsRef<std::ffi::OsStr>) -> Command {
    #[allow(unused_mut)]
    let mut command = Command::new(program);
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS);
    }
    command
}

// `pub(crate)`：供 todo 23 `t2::ffmpeg_capability` 能力探测复用（子进程超时保护）。
pub(crate) fn run_command_with_timeout(
    mut command: Command,
    timeout: Duration,
) -> std::io::Result<Output> {
    command
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped());

    // 防御：即使调用方漏用 `hidden_command`，Windows 下也不为子进程分配控制台
    // 窗口并保持低优先级（重复设置同值 flags 无副作用）。
    #[cfg(windows)]
    {
        use std::os::windows::process::CommandExt;
        command.creation_flags(CREATE_NO_WINDOW | BELOW_NORMAL_PRIORITY_CLASS);
    }

    let mut child = command.spawn()?;
    // 立即接管并在后台线程持续排空 stdout/stderr，同时对保留字节封顶（2 MiB），
    // 避免 Windows 4KB 管道死锁及坏文件刷日志致 OOM。
    let stdout_pipe = child.stdout.take();
    let stderr_pipe = child.stderr.take();
    let stdout_handle = thread::spawn(move || -> Vec<u8> {
        let mut buf = Vec::new();
        if let Some(pipe) = stdout_pipe {
            let mut limited = std::io::Read::take(pipe, MAX_SUBPROCESS_PIPE_BYTES);
            let _ = std::io::Read::read_to_end(&mut limited, &mut buf);
            let mut rest = limited.into_inner();
            let _ = std::io::copy(&mut rest, &mut std::io::sink());
        }
        buf
    });
    let stderr_handle = thread::spawn(move || -> Vec<u8> {
        let mut buf = Vec::new();
        if let Some(pipe) = stderr_pipe {
            let mut limited = std::io::Read::take(pipe, MAX_SUBPROCESS_PIPE_BYTES);
            let _ = std::io::Read::read_to_end(&mut limited, &mut buf);
            let mut rest = limited.into_inner();
            let _ = std::io::copy(&mut rest, &mut std::io::sink());
        }
        buf
    });

    let start = Instant::now();
    let status = loop {
        if let Some(exit_status) = child.try_wait()? {
            break exit_status;
        }

        if start.elapsed() >= timeout {
            let _ = child.kill();
            break child.wait()?;
        }

        thread::sleep(Duration::from_millis(10));
    };

    let stdout = stdout_handle.join().unwrap_or_default();
    let stderr = stderr_handle.join().unwrap_or_default();
    Ok(Output {
        status,
        stdout,
        stderr,
    })
}

// todo 24：ffprobe 时长探测 / seek 候选 / HW 命中判定 / MJPEG 抽帧编排
// （`run_ffprobe_basic_info`、`clamp_seek_time`、`build_seek_candidates`、
// `ffmpeg_log_indicates_hw_hit`、`scale_filter`、`try_extract_frame_with_ffmpeg`、
// `extract_best_video_frame_jpeg`、`decode_video_with_ffmpeg`）已整体迁至
// `t2::t2_ffmpeg`，本文件仅经薄调用层（顶部 use）使用。

/// AVIF 系能力门控图像容器：bundled ffmpeg 最小构建无对应 demuxer 时，
/// 既不能走 T2，也没有 T1 解码器——按 todo 25 通则快速 -6 交 Python 回退链。
const CAPABILITY_GATED_IMAGE_EXTS: &[&str] = &["avif", "heic", "heif", "jp2"];

/// 注册表魔数嗅探 → T1 解码器主路径（Design Revision 6：legacy image crate 兜底）。
///
/// 返回 `None` 表示未命中注册表（调用方落 legacy 兜底）；`Some(Ok)` 为 T1 成功；
/// `Some(Err(-7))` 为维度超限权威判定（不兜底直接透传）；其余 Err 已尝试过
/// legacy 兜底（兜底成功则已被替换为 Ok）。
/// 与 image 0.25 `math::utils::resize_dimensions` 逐字同语义（该函数为
/// `pub(crate)` 无法外部调用，故本地复刻；fill=false 即 legacy
/// `image::thumbnail` 的保比例、不放大目标框算法）。
fn resize_dimensions(
    width: u32,
    height: u32,
    nwidth: u32,
    nheight: u32,
    fill: bool,
) -> (u32, u32) {
    let wratio = f64::from(nwidth) / f64::from(width);
    let hratio = f64::from(nheight) / f64::from(height);

    let ratio = if fill {
        f64::max(wratio, hratio)
    } else {
        // 与 legacy `image::thumbnail` 一致：保比例模式下永不放大（钳制到 ≤1.0）。
        // 历史 bug：64x48@128 曾因 ratio 未封顶输出 128x96 维度，而
        // box_resize_rgba 按自身契约截断到源尺寸输出 64x48 数据，
        // 维度与数据长度错配导致下游 JPEG 编码 -5 / PIL frombytes 崩溃。
        f64::min(wratio, hratio).min(1.0)
    };

    let nw = std::cmp::max((f64::from(width) * ratio).round() as u64, 1);
    let nh = std::cmp::max((f64::from(height) * ratio).round() as u64, 1);

    if nw > u64::from(u32::MAX) {
        let ratio = f64::from(u32::MAX) / f64::from(width);
        (
            u32::MAX,
            std::cmp::max((f64::from(height) * ratio).round() as u32, 1),
        )
    } else if nh > u64::from(u32::MAX) {
        let ratio = f64::from(u32::MAX) / f64::from(height);
        (
            std::cmp::max((f64::from(width) * ratio).round() as u32, 1),
            u32::MAX,
        )
    } else {
        (nw as u32, nh as u32)
    }
}

fn decode_via_t1(
    path: &str,
    width: u32,
    height: u32,
) -> Option<Result<(Vec<u8>, u32, u32), i32>> {
    use infra::registry::{sniff_format_and_header, FormatId};

    const MAX_T1_FILE_BYTES: u64 = 256 * 1024 * 1024;
    let (fmt, file_len, header) = sniff_format_and_header(path)?;
    if file_len == 0 || file_len > MAX_T1_FILE_BYTES {
        return Some(Err(STATUS_DECODE_FAILED));
    }

    // 小尺寸缩略图快路径：JPEG 优先从已读取的 64KB 头部提取 EXIF 内嵌缩略图，
    // 跳过对数 MB 原文件的完整下载与全分辨率解码。
    let t1 = if fmt == FormatId::Jpeg && width.max(height) <= 256 {
        if let Some(exif_thumb) =
            decoders::jpeg::try_extract_exif_thumbnail(&header, width.max(height))
        {
            Ok(exif_thumb)
        } else {
            let owned;
            let bytes = if file_len <= header.len() as u64 {
                header.as_slice()
            } else {
                owned = fs::read(path).ok()?;
                owned.as_slice()
            };
            decoders::jpeg::decode_jpeg(bytes)
        }
    } else {
        // 文件完整内容已落在 64KB 头部内时直接复用，避免二次 open/read。
        let owned;
        let bytes = if file_len <= header.len() as u64 {
            header.as_slice()
        } else {
            owned = fs::read(path).ok()?;
            owned.as_slice()
        };
        match fmt {
            FormatId::Pnm => decoders::pnm::decode_pnm(bytes),
            FormatId::Qoi => decoders::qoi::decode_qoi(bytes),
            FormatId::Bmp => decoders::bmp::decode_bmp(bytes),
            FormatId::Tga => decoders::tga::decode_tga(bytes),
            FormatId::Ico => decoders::ico::decode_ico(bytes),
            FormatId::Gif => decoders::gif::decode_gif(bytes),
            FormatId::Png => decoders::png::decode_png(bytes),
            FormatId::Jpeg => decoders::jpeg::decode_jpeg(bytes),
            FormatId::Tiff => decoders::tiff::decode_tiff(bytes),
            FormatId::Webp => decoders::webp::decode_webp(bytes),
            FormatId::Vp8 => decoders::vp8::decode_vp8(bytes),
            FormatId::Psd => decoders::psd::decode_psd(bytes),
            FormatId::Dds => decoders::dds::decode_dds(bytes),
            FormatId::Icns => decoders::icns::decode_icns(bytes),
        }
    };

    Some(match t1 {
        Ok((data, sw, sh)) => {
            // 与 legacy `image::thumbnail` 同一目标尺寸算法
            // （保比例、不放大）；像素用 todo 6 的 box_resize_rgba（面积平均，
            // 与 image crate 抽样差值已验收 ≤3/255）。
            let (dw, dh) =
                resize_dimensions(sw, sh, width, height, false);
            match infra::resize::box_resize_rgba(&data, sw, sh, dw, dh) {
                Some(resized) => {
                    // 长度守卫：box_resize_rgba 契约为「不放大」（请求维超过源时
                    // 截断到源尺寸），输出长度必须与 (dw, dh) 严格一致；不一致
                    // 说明上游给出了放大的目标尺寸，此时退回原图数据 + 原始
                    // 尺寸保持维度自洽（否则 CacheEntry 的 len≠w*h*4 会让下游
                    // JPEG 编码误报 -5 / Python frombytes 崩溃）。
                    let expected_bytes = u64::from(dw)
                        .checked_mul(u64::from(dh))
                        .and_then(|px| px.checked_mul(4));
                    if expected_bytes == Some(resized.len() as u64) {
                        Ok((resized, dw, dh))
                    } else {
                        Ok((data, sw, sh))
                    }
                }
                // resize 拒绝（异常维度）时退回原图数据，保持可用性
                None => Ok((data, sw, sh)),
            }
        }
        Err(STATUS_TOO_LARGE) => Err(STATUS_TOO_LARGE),
        Err(_) => decode_with_image_crate(path, width, height),
    })
}

fn generate_entry(path: &str, width: u32, height: u32) -> Result<CacheEntry, i32> {
    let key = NativeEngine::make_cache_key(path, width, height);

    {
        let mut engine = ENGINE.lock().map_err(|_| STATUS_INTERNAL)?;
        engine.update_memory_pressure();

        if let Some(entry) = engine.get(&key) {
            return Ok(entry);
        }

        if engine.emergency_mode
            && fs::metadata(path)
                .map(|m| m.len() > 10 * 1024 * 1024)
                .unwrap_or(false)
        {
            return Err(STATUS_OOM);
        }
    }

    // todo 25：T3 扩展名路由先于解码分发——RAW 系多为 TIFF 魔数，若走魔数
    // 嗅探会误入 TIFF 解码器；命中清单即记录 errorlog 并快速返回 UNSUPPORTED。
    if is_t3_skip_path(path) {
        return Err(skip_with_status(
            path,
            &path_format(path),
            STATUS_UNSUPPORTED,
            T3_SKIP_MESSAGE,
        ));
    }

    // AVIF 系能力门控容器：ffmpeg 无 demuxer 且无 T1 解码器 → 快速 -6 交 Python 回退链。
    let ext_lower = path
        .rsplit('.')
        .next()
        .map(str::to_ascii_lowercase)
        .unwrap_or_default();
    if !is_video_ext(path) && CAPABILITY_GATED_IMAGE_EXTS.contains(&ext_lower.as_str()) {
        return Err(skip_with_status(
            path,
            &path_format(path),
            STATUS_UNSUPPORTED,
            "capability-gated image container unsupported by bundled ffmpeg",
        ));
    }

    let decoded = if is_video_ext(path) {
        decode_video_with_ffmpeg(path, width, height)
    } else if let Some(t1) = decode_via_t1(path, width, height) {
        t1
    } else {
        decode_with_image_crate(path, width, height)
    };

    let (data, w, h) = match decoded {
        Ok(out) => out,
        // todo 25：解码失败路径（-2/-6/-7）统一补录 errorlog 后原样透传；
        // dds-bc7/icns-jp2 等解码器内部的 -6 接线后也经此进入日志。
        Err(code) => {
            record_decode_failure(path, code);
            return Err(code);
        }
    };

    let candidate = CacheEntry {
        byte_size: data.len(),
        data,
        width: w,
        height: h,
        channels: 4,
        accesses: VecDeque::with_capacity(DEFAULT_K),
    };

    let mut engine = ENGINE.lock().map_err(|_| STATUS_INTERNAL)?;
    if let Some(entry) = engine.get(&key) {
        return Ok(entry);
    }

    engine.put(key, candidate.clone());
    Ok(candidate)
}

fn generate_jpeg_bytes(path: &str, width: u32, height: u32) -> Result<Vec<u8>, i32> {
    if is_video_ext(path) {
        // todo 25：视频 JPEG 抽帧分支不经 generate_entry，失败同样补录 errorlog。
        return match extract_best_video_frame_jpeg_bytes(path, width, height) {
            Ok(bytes) => Ok(bytes),
            Err(code) => {
                record_decode_failure(path, code);
                Err(code)
            }
        };
    }

    let entry = generate_entry(path, width, height)?;
    encode_jpeg_bytes(&entry)
}

static ENGINE: Lazy<Mutex<NativeEngine>> = Lazy::new(|| Mutex::new(NativeEngine::new()));
// todo 24：`DECODE_STATS` / `HW_VIDEO_DECODE_SLOTS` /
// `MAX_CONCURRENT_HW_VIDEO_DECODE_LIMIT` 已迁至 `t2::t2_ffmpeg`（与编排逻辑同址）。

fn c_message(msg: &str) -> *mut c_char {
    CString::new(msg)
        .unwrap_or_else(|_| CString::new("invalid message").unwrap())
        .into_raw()
}

/// 把 Rust 字符串分配为 NUL 终止 `*mut c_char`，并把**不含 NUL 的字节长度**
/// 写入 `out_len`（指针为 null 时跳过）。
///
/// 与 [`c_message`] 同分配契约（释放一律经 [`native_free_message`]）；长度
/// 通道供 Python 桥以 `ctypes.string_at(ptr, out_len)` 有界读取，消除对隐式
/// NUL 扫描的依赖（审查 3.1#30）。内部 NUL 走 `c_message` 同款回退文案，
/// `out_len` 与实际分配内容始终一致。
fn c_message_with_len(msg: &str, out_len: *mut usize) -> *mut c_char {
    let owned = CString::new(msg)
        .unwrap_or_else(|_| CString::new("invalid message").unwrap());
    let len = owned.as_bytes().len();
    let ptr = owned.into_raw();
    if !out_len.is_null() {
        // SAFETY：out_len 已守卫非空；FFI 契约保证其指向可写 usize。
        unsafe { *out_len = len };
    }
    ptr
}

fn make_result_from_entry(entry: CacheEntry) -> NativeThumbnailResult {
    let mut boxed = entry.data.into_boxed_slice();
    let len = boxed.len();
    let ptr = boxed.as_mut_ptr();
    std::mem::forget(boxed);

    NativeThumbnailResult {
        status: STATUS_OK,
        width: entry.width,
        height: entry.height,
        channels: entry.channels,
        len,
        data: ptr,
        message: c_message("ok"),
    }
}

fn encode_jpeg_bytes(entry: &CacheEntry) -> Result<Vec<u8>, i32> {
    // todo 16：自研基线 JPEG 编码器（4:4:4 / BT.601 / 定点 FDCT / Q90）。
    // 内部完成 alpha 预乘白底合成（等价原 `rgba_to_jpeg_rgb`），故不再单独合成。
    encoders::jpeg_encoder::encode_jpeg_rgba(&entry.data, entry.width, entry.height, 90)
        .map_err(|_| STATUS_INTERNAL)
}

fn make_jpeg_result(bytes: Vec<u8>) -> NativeThumbnailResult {
    let mut boxed = bytes.into_boxed_slice();
    let len = boxed.len();
    let ptr = boxed.as_mut_ptr();
    std::mem::forget(boxed);

    NativeThumbnailResult {
        status: STATUS_OK,
        width: 0,
        height: 0,
        channels: 3,
        len,
        data: ptr,
        message: c_message("ok"),
    }
}

fn make_error_result(status: i32, msg: &str) -> NativeThumbnailResult {
    NativeThumbnailResult {
        status,
        width: 0,
        height: 0,
        channels: 0,
        len: 0,
        data: std::ptr::null_mut(),
        message: c_message(msg),
    }
}

struct ParallelBatchItem {
    status: i32,
    width: u32,
    height: u32,
    channels: u8,
    data: Vec<u8>,
    message: String,
}

impl ParallelBatchItem {
    fn ok_from_entry(entry: CacheEntry) -> Self {
        Self {
            status: STATUS_OK,
            width: entry.width,
            height: entry.height,
            channels: entry.channels,
            data: entry.data,
            message: "ok".to_string(),
        }
    }

    fn ok_jpeg_bytes(data: Vec<u8>) -> Self {
        Self {
            status: STATUS_OK,
            width: 0,
            height: 0,
            channels: 3,
            data,
            message: "ok".to_string(),
        }
    }

    fn err(status: i32, message: &str) -> Self {
        Self {
            status,
            width: 0,
            height: 0,
            channels: 0,
            data: Vec::new(),
            message: message.to_string(),
        }
    }

    fn into_native(self) -> NativeThumbnailResult {
        let mut boxed = self.data.into_boxed_slice();
        let len = boxed.len();
        let ptr = if len > 0 {
            let p = boxed.as_mut_ptr();
            std::mem::forget(boxed);
            p
        } else {
            std::ptr::null_mut()
        };

        NativeThumbnailResult {
            status: self.status,
            width: self.width,
            height: self.height,
            channels: self.channels,
            len,
            data: ptr,
            message: c_message(&self.message),
        }
    }
}

fn ptr_to_string(path: *const c_char) -> Result<String, i32> {
    if path.is_null() {
        return Err(STATUS_INVALID_ARG);
    }
    let c = unsafe { CStr::from_ptr(path) };
    let s = c.to_string_lossy().trim().to_string();
    if s.is_empty() {
        return Err(STATUS_INVALID_ARG);
    }
    Ok(s)
}

// ── FFI panic 策略（审查 3.1#1 统一）──────────────────────────────────────
// 所有 `catch_unwind` 边界 panic 时一律**降级返回，不 abort 宿主进程**：
// * 生成型导出  → 返回 STATUS_INTERNAL 错误结果（Python 侧按状态码回退）；
// * 批量导出    → 返回 status=INTERNAL / count=0 的空批；
// * 查询型导出  → 返回安全降级 JSON（"{}" / "[]"）；
// * set/reset/cache 型 → 返回 STATUS_INTERNAL；
// * free 型     → 静默返回（清理路径不二次崩溃；未释放内存随进程回收）。
// 说明：Rust 内存分配失败（alloc error）不可捕获、仍会 abort，不在本策略内。
// 决策依据：姊妹 crate spk_core 的 catch_to_status/catch_to_ptr 已采用同策略；
// 且解码主体在 ENGINE 锁外执行（generate_entry），panic 通常不污染引擎缓存。
#[no_mangle]
pub extern "C" fn native_generate_thumbnail(
    path: *const c_char,
    width: c_int,
    height: c_int,
) -> NativeThumbnailResult {
    std::panic::catch_unwind(|| {
        if width <= 0 || height <= 0 {
            return make_error_result(STATUS_INVALID_ARG, "invalid target size");
        }

        let path = match ptr_to_string(path) {
            Ok(p) => p,
            Err(_) => return make_error_result(STATUS_INVALID_ARG, "invalid path"),
        };

        if !Path::new(&path).exists() {
            return make_error_result(STATUS_NOT_FOUND, "file not found");
        }

        match generate_entry(&path, width as u32, height as u32) {
            Ok(entry) => make_result_from_entry(entry),
            Err(code) => make_error_result(code, "generate failed"),
        }
    })
    .unwrap_or_else(|_| make_error_result(STATUS_INTERNAL, "panic"))
}

#[no_mangle]
pub extern "C" fn native_generate_thumbnail_jpeg(
    path: *const c_char,
    width: c_int,
    height: c_int,
) -> NativeThumbnailResult {
    std::panic::catch_unwind(|| {
        if width <= 0 || height <= 0 {
            return make_error_result(STATUS_INVALID_ARG, "invalid target size");
        }

        let path = match ptr_to_string(path) {
            Ok(p) => p,
            Err(_) => return make_error_result(STATUS_INVALID_ARG, "invalid path"),
        };

        if !Path::new(&path).exists() {
            return make_error_result(STATUS_NOT_FOUND, "file not found");
        }

        match generate_jpeg_bytes(&path, width as u32, height as u32) {
            Ok(bytes) => make_jpeg_result(bytes),
            Err(code) => make_error_result(code, "generate failed"),
        }
    })
    .unwrap_or_else(|_| make_error_result(STATUS_INTERNAL, "panic"))
}

#[no_mangle]
pub extern "C" fn native_generate_thumbnail_jpg(
    path: *const c_char,
    width: c_int,
    height: c_int,
) -> NativeThumbnailResult {
    std::panic::catch_unwind(|| native_generate_thumbnail_jpeg(path, width, height))
        .unwrap_or_else(|_| make_error_result(STATUS_INTERNAL, "panic"))
}

#[no_mangle]
pub extern "C" fn native_generate_batch(
    paths: *const *const c_char,
    count: c_int,
    width: c_int,
    height: c_int,
) -> NativeThumbnailBatchResult {
    std::panic::catch_unwind(|| {
        if paths.is_null() || count <= 0 || width <= 0 || height <= 0 {
            return NativeThumbnailBatchResult {
                status: STATUS_INVALID_ARG,
                count: 0,
                results: std::ptr::null_mut(),
                message: c_message("invalid args"),
            };
        }

        let slice = unsafe { std::slice::from_raw_parts(paths, count as usize) };
        let mut parsed_paths = Vec::with_capacity(slice.len());
        for &p in slice {
            match ptr_to_string(p) {
                Ok(s) => parsed_paths.push(s),
                Err(_) => parsed_paths.push(String::new()),
            }
        }

        let parallel_items: Vec<ParallelBatchItem> = parsed_paths
            .par_iter()
            .map(|path| {
                if path.is_empty() {
                    return ParallelBatchItem::err(STATUS_INVALID_ARG, "invalid path");
                }
                if !Path::new(path).exists() {
                    return ParallelBatchItem::err(STATUS_NOT_FOUND, "file not found");
                }

                match generate_entry(path, width as u32, height as u32) {
                    Ok(entry) => ParallelBatchItem::ok_from_entry(entry),
                    Err(code) => ParallelBatchItem::err(code, "generate failed"),
                }
            })
            .collect();

        let results_vec: Vec<NativeThumbnailResult> = parallel_items
            .into_iter()
            .map(ParallelBatchItem::into_native)
            .collect();

        let mut boxed = results_vec.into_boxed_slice();
        let ptr = boxed.as_mut_ptr();
        let len = boxed.len();
        std::mem::forget(boxed);

        NativeThumbnailBatchResult {
            status: STATUS_OK,
            count: len,
            results: ptr,
            message: c_message("ok"),
        }
    })
    // 批量生成 panic → 空批降级（Python 侧按 count<=0 判定并逐文件回退）
    .unwrap_or_else(|_| NativeThumbnailBatchResult {
        status: STATUS_INTERNAL,
        count: 0,
        results: std::ptr::null_mut(),
        message: c_message("panic"),
    })
}

#[no_mangle]
pub extern "C" fn native_generate_batch_jpg(
    paths: *const *const c_char,
    count: c_int,
    width: c_int,
    height: c_int,
) -> NativeThumbnailBatchResult {
    std::panic::catch_unwind(|| {
        if paths.is_null() || count <= 0 || width <= 0 || height <= 0 {
            return NativeThumbnailBatchResult {
                status: STATUS_INVALID_ARG,
                count: 0,
                results: std::ptr::null_mut(),
                message: c_message("invalid args"),
            };
        }

        let slice = unsafe { std::slice::from_raw_parts(paths, count as usize) };
        let mut parsed_paths = Vec::with_capacity(slice.len());
        for &p in slice {
            match ptr_to_string(p) {
                Ok(s) => parsed_paths.push(s),
                Err(_) => parsed_paths.push(String::new()),
            }
        }

        let parallel_items: Vec<ParallelBatchItem> = parsed_paths
            .par_iter()
            .map(|path| {
                if path.is_empty() {
                    return ParallelBatchItem::err(STATUS_INVALID_ARG, "invalid path");
                }
                if !Path::new(path).exists() {
                    return ParallelBatchItem::err(STATUS_NOT_FOUND, "file not found");
                }

                match generate_jpeg_bytes(path, width as u32, height as u32) {
                    Ok(bytes) => ParallelBatchItem::ok_jpeg_bytes(bytes),
                    Err(code) => ParallelBatchItem::err(code, "generate failed"),
                }
            })
            .collect();

        let results_vec: Vec<NativeThumbnailResult> = parallel_items
            .into_iter()
            .map(ParallelBatchItem::into_native)
            .collect();

        let mut boxed = results_vec.into_boxed_slice();
        let ptr = boxed.as_mut_ptr();
        let len = boxed.len();
        std::mem::forget(boxed);

        NativeThumbnailBatchResult {
            status: STATUS_OK,
            count: len,
            results: ptr,
            message: c_message("ok"),
        }
    })
    // 批量生成 panic → 空批降级（Python 侧按 count<=0 判定并逐文件回退）
    .unwrap_or_else(|_| NativeThumbnailBatchResult {
        status: STATUS_INTERNAL,
        count: 0,
        results: std::ptr::null_mut(),
        message: c_message("panic"),
    })
}

/// 批量生成缩略图并**直接写入目标文件**（P4.1）。
///
/// `paths` 与 `out_paths` 等长（均为 UTF-8 C 字符串数组）；每个文件的
/// 状态写入 `out_status[i]`（`STATUS_OK`=0 表示成功落盘）。字节不再跨
/// FFI 回传，Python 侧省掉 N 次 `open().write()` 与 N 次 stat/utime。
///
/// 返回成功写盘的数量；参数非法/panic 返回 -1。
#[no_mangle]
pub extern "C" fn native_generate_batch_to_paths(
    paths: *const *const c_char,
    out_paths: *const *const c_char,
    count: c_int,
    width: c_int,
    height: c_int,
    out_status: *mut c_int,
) -> c_int {
    std::panic::catch_unwind(|| {
        if paths.is_null()
            || out_paths.is_null()
            || out_status.is_null()
            || count <= 0
            || width <= 0
            || height <= 0
        {
            return -1;
        }
        let n = count as usize;
        let src_slice = unsafe { std::slice::from_raw_parts(paths, n) };
        let dst_slice = unsafe { std::slice::from_raw_parts(out_paths, n) };
        let status_slice = unsafe { std::slice::from_raw_parts_mut(out_status, n) };

        let pairs: Vec<(String, String)> = (0..n)
            .map(|i| {
                (
                    ptr_to_string(src_slice[i]).unwrap_or_default(),
                    ptr_to_string(dst_slice[i]).unwrap_or_default(),
                )
            })
            .collect();

        let codes: Vec<i32> = pairs
            .par_iter()
            .map(|(src, dst)| {
                if src.is_empty() || dst.is_empty() {
                    return STATUS_INVALID_ARG;
                }
                if !Path::new(src).exists() {
                    return STATUS_NOT_FOUND;
                }
                match generate_jpeg_bytes(src, width as u32, height as u32) {
                    Ok(bytes) => {
                        let dst_path = Path::new(dst);
                        if let Some(parent) = dst_path.parent() {
                            let _ = fs::create_dir_all(parent);
                        }
                        // 原子写盘：先写同目录临时文件再 rename，避免 UI 并发读到半截损坏缓存。
                        static TMP_SEQ: std::sync::atomic::AtomicU64 =
                            std::sync::atomic::AtomicU64::new(0);
                        let seq = TMP_SEQ.fetch_add(1, std::sync::atomic::Ordering::Relaxed);
                        let tmp_name = format!(
                            "{}.tmp.{}.{}",
                            dst_path
                                .file_name()
                                .and_then(|s| s.to_str())
                                .unwrap_or("thumb"),
                            std::process::id(),
                            seq
                        );
                        let tmp_path = dst_path.with_file_name(tmp_name);
                        match fs::write(&tmp_path, &bytes) {
                            Ok(_) => match fs::rename(&tmp_path, dst_path) {
                                Ok(_) => STATUS_OK,
                                Err(_) => {
                                    // Windows 上目标已存在时 rename 可能失败，兜底覆盖并清临时文件
                                    let res = fs::write(dst_path, &bytes);
                                    let _ = fs::remove_file(&tmp_path);
                                    if res.is_ok() {
                                        STATUS_OK
                                    } else {
                                        STATUS_INTERNAL
                                    }
                                }
                            },
                            Err(_) => {
                                let _ = fs::remove_file(&tmp_path);
                                STATUS_INTERNAL
                            }
                        }
                    }
                    Err(code) => code,
                }
            })
            .collect();

        let mut ok = 0;
        for (i, code) in codes.into_iter().enumerate() {
            status_slice[i] = code;
            if code == STATUS_OK {
                ok += 1;
            }
        }
        ok
    })
    .unwrap_or(-1)
}

#[no_mangle]
pub extern "C" fn native_get_decode_stats_json() -> *mut c_char {
    std::panic::catch_unwind(|| c_message(&decode_stats_to_json()))
        .unwrap_or_else(|_| c_message("{}"))
}

/// [`native_get_decode_stats_json`] 的长度通道变体（审查 3.1#30）：成功时把
/// JSON 字节长度写入 `out_len`（null 跳过）。桥优先走此变体做有界读取；
/// 旧导出保持原契约，兼容旧桥/旧调用方。
#[no_mangle]
pub extern "C" fn native_get_decode_stats_json_len(out_len: *mut usize) -> *mut c_char {
    std::panic::catch_unwind(|| c_message_with_len(&decode_stats_to_json(), out_len))
        .unwrap_or_else(|_| c_message_with_len("{}", out_len))
}

#[no_mangle]
pub extern "C" fn native_reset_decode_stats() -> c_int {
    std::panic::catch_unwind(|| {
        if reset_decode_stats() {
            STATUS_OK
        } else {
            STATUS_INTERNAL
        }
    })
    .unwrap_or_else(|_| STATUS_INTERNAL)
}

#[no_mangle]
pub extern "C" fn native_get_error_log_json() -> *mut c_char {
    std::panic::catch_unwind(|| c_message(&infra::errorlog::error_log_to_json()))
        .unwrap_or_else(|_| c_message("[]"))
}

/// [`native_get_error_log_json`] 的长度通道变体（审查 3.1#30）。
#[no_mangle]
pub extern "C" fn native_get_error_log_json_len(out_len: *mut usize) -> *mut c_char {
    std::panic::catch_unwind(|| c_message_with_len(&infra::errorlog::error_log_to_json(), out_len))
        .unwrap_or_else(|_| c_message_with_len("[]", out_len))
}

#[no_mangle]
pub extern "C" fn native_clear_error_log() -> c_int {
    std::panic::catch_unwind(|| match infra::errorlog::clear_error_log() {
        true => STATUS_OK,
        false => STATUS_INTERNAL,
    })
    .unwrap_or_else(|_| STATUS_INTERNAL)
}

#[no_mangle]
pub extern "C" fn native_get_supported_formats_json() -> *mut c_char {
    std::panic::catch_unwind(|| c_message(&infra::registry::supported_formats_json()))
        .unwrap_or_else(|_| c_message("{}"))
}

/// [`native_get_supported_formats_json`] 的长度通道变体（审查 3.1#30）。
#[no_mangle]
pub extern "C" fn native_get_supported_formats_json_len(out_len: *mut usize) -> *mut c_char {
    std::panic::catch_unwind(|| c_message_with_len(&infra::registry::supported_formats_json(), out_len))
        .unwrap_or_else(|_| c_message_with_len("{}", out_len))
}

#[no_mangle]
pub extern "C" fn native_get_available_hwaccels_json() -> *mut c_char {
    std::panic::catch_unwind(|| {
        let hwaccels = available_hwaccels_from_ffmpeg();
        let json = serde_json::to_string(&hwaccels).unwrap_or_else(|_| "[]".to_string());
        c_message(&json)
    })
    .unwrap_or_else(|_| c_message("[]"))
}

/// [`native_get_available_hwaccels_json`] 的长度通道变体（审查 3.1#30）。
#[no_mangle]
pub extern "C" fn native_get_available_hwaccels_json_len(out_len: *mut usize) -> *mut c_char {
    std::panic::catch_unwind(|| {
        let hwaccels = available_hwaccels_from_ffmpeg();
        let json = serde_json::to_string(&hwaccels).unwrap_or_else(|_| "[]".to_string());
        c_message_with_len(&json, out_len)
    })
    .unwrap_or_else(|_| c_message_with_len("[]", out_len))
}

#[no_mangle]
pub extern "C" fn native_set_max_concurrent_hw_video_decodes(max_slots: usize) -> c_int {
    std::panic::catch_unwind(|| {
        set_max_concurrent_hw_video_decodes(max_slots);
        STATUS_OK
    })
    .unwrap_or_else(|_| STATUS_INTERNAL)
}

#[no_mangle]
pub extern "C" fn native_set_cache_limit(max_bytes: usize) -> c_int {
    std::panic::catch_unwind(|| {
        let mut engine = match ENGINE.lock() {
            Ok(g) => g,
            Err(_) => return STATUS_INTERNAL,
        };
        engine.set_cache_limit(max_bytes);
        STATUS_OK
    })
    .unwrap_or_else(|_| STATUS_INTERNAL)
}

#[no_mangle]
pub extern "C" fn native_clear_cache() -> c_int {
    std::panic::catch_unwind(|| {
        let mut engine = match ENGINE.lock() {
            Ok(g) => g,
            Err(_) => return STATUS_INTERNAL,
        };
        engine.clear_cache();
        STATUS_OK
    })
    .unwrap_or_else(|_| STATUS_INTERNAL)
}

#[no_mangle]
pub extern "C" fn native_free_buffer(data: *mut u8, len: usize) {
    std::panic::catch_unwind(|| {
        if data.is_null() || len == 0 {
            return;
        }
        unsafe {
            let _ = Vec::from_raw_parts(data, len, len);
        }
    })
    .unwrap_or_else(|_| ())
}

#[no_mangle]
pub extern "C" fn native_free_message(msg: *mut c_char) {
    std::panic::catch_unwind(|| {
        if msg.is_null() {
            return;
        }
        unsafe {
            let _ = CString::from_raw(msg);
        }
    })
    .unwrap_or_else(|_| ())
}

#[no_mangle]
pub extern "C" fn native_free_result(result: *mut NativeThumbnailResult) {
    std::panic::catch_unwind(|| {
        if result.is_null() {
            return;
        }
        unsafe {
            let r = &mut *result;
            if !r.data.is_null() && r.len > 0 {
                native_free_buffer(r.data, r.len);
                r.data = std::ptr::null_mut();
                r.len = 0;
            }
            if !r.message.is_null() {
                native_free_message(r.message);
                r.message = std::ptr::null_mut();
            }
        }
    })
    .unwrap_or_else(|_| ())
}

#[no_mangle]
pub extern "C" fn native_free_batch_result(batch: *mut NativeThumbnailBatchResult) {
    std::panic::catch_unwind(|| {
        if batch.is_null() {
            return;
        }
        unsafe {
            let b = &mut *batch;
            if !b.results.is_null() && b.count > 0 {
                let results = Vec::from_raw_parts(b.results, b.count, b.count);
                for r in results {
                    if !r.data.is_null() && r.len > 0 {
                        native_free_buffer(r.data, r.len);
                    }
                    if !r.message.is_null() {
                        native_free_message(r.message);
                    }
                }
                b.results = std::ptr::null_mut();
                b.count = 0;
            }
            if !b.message.is_null() {
                native_free_message(b.message);
                b.message = std::ptr::null_mut();
            }
        }
    })
    .unwrap_or_else(|_| ())
}

// todo 23：ffmpeg/ffprobe 能力表查询导出（实测能力矩阵驱动 T2 管线）。
// 查询型导出沿 todo 5/7 约定：panic 时降级返回 "{}" 而非 abort。
#[no_mangle]
pub extern "C" fn native_get_ffmpeg_capabilities_json() -> *mut c_char {
    std::panic::catch_unwind(|| c_message(&t2::ffmpeg_capability::capabilities_json()))
        .unwrap_or_else(|_| c_message("{}"))
}

/// [`native_get_ffmpeg_capabilities_json`] 的长度通道变体（审查 3.1#30）。
#[no_mangle]
pub extern "C" fn native_get_ffmpeg_capabilities_json_len(out_len: *mut usize) -> *mut c_char {
    std::panic::catch_unwind(|| c_message_with_len(&t2::ffmpeg_capability::capabilities_json(), out_len))
        .unwrap_or_else(|_| c_message_with_len("{}", out_len))
}

#[cfg(test)]
mod lzw_wiring_tests {
    //! Design Revision 5 验证：image 0.25.10 内建 GIF（gif crate）与 TIFF
    //! （tiff crate → weezl 纯 Rust）覆盖 LZW 两变体（GIF LSB / TIFF MSB）。
    //! 本测试不实现任何 LZW 算法，仅验证经 image 解码 LZW 压缩样本成功且尺寸合理。

    /// 4x4 RGB GIF（LZW 压缩，gif crate 解码），PIL 确定性生成。
    const GIF_4X4_LZW: &[u8] = &[
        71, 73, 70, 56, 55, 97, 4, 0, 4, 0, 129, 0, 0, 255, 255, 0, 0, 255, 0, 255, 0, 0, 0, 0,
        255, 44, 0, 0, 0, 0, 4, 0, 4, 0, 0, 8, 14, 0, 5, 4, 24, 0, 64, 32, 65, 131, 5, 7, 2, 8, 8, 0,
        59,
    ];

    /// 4x4 RGB TIFF（little-endian, Compression=5 LZW，tiff crate → weezl 解码），PIL 确定性生成。
    const TIFF_4X4_LZW: &[u8] = &[
        73, 73, 42, 0, 34, 0, 0, 0, 128, 63, 192, 16, 56, 20, 17, 255, 2, 130, 128, 33, 48, 120, 68,
        14, 21, 14, 134, 67, 224, 145, 8, 56, 2, 2, 10, 0, 0, 1, 3, 0, 1, 0, 0, 0, 4, 0, 0, 0, 1, 1,
        3, 0, 1, 0, 0, 0, 4, 0, 0, 0, 2, 1, 3, 0, 3, 0, 0, 0, 160, 0, 0, 0, 3, 1, 3, 0, 1, 0, 0, 0,
        5, 0, 0, 0, 6, 1, 3, 0, 1, 0, 0, 0, 2, 0, 0, 0, 17, 1, 4, 0, 1, 0, 0, 0, 8, 0, 0, 0, 21, 1,
        3, 0, 1, 0, 0, 0, 3, 0, 0, 0, 22, 1, 3, 0, 1, 0, 0, 0, 4, 0, 0, 0, 23, 1, 4, 0, 1, 0, 0, 0,
        26, 0, 0, 0, 28, 1, 3, 0, 1, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 8, 0, 8, 0, 8, 0,
    ];

    #[test]
    fn lzw_gif_and_tiff_samples_decode_via_image_crate() {
        let gif = image::load_from_memory(GIF_4X4_LZW).expect("GIF LZW 样本应解码成功");
        assert_eq!((gif.width(), gif.height()), (4, 4), "GIF 尺寸应为 4x4");

        let tiff = image::load_from_memory(TIFF_4X4_LZW).expect("TIFF LZW 样本应解码成功");
        assert_eq!((tiff.width(), tiff.height()), (4, 4), "TIFF 尺寸应为 4x4");

        // 像素数据完整输出（RGBA8），证明 LZW 解码两变体链路均可用。
        assert_eq!(gif.to_rgba8().pixels().count(), 16);
        assert_eq!(tiff.to_rgba8().pixels().count(), 16);
    }
}

#[cfg(test)]
mod length_channel_tests {
    //! 审查 3.1#30：查询导出的长度通道变体——`out_len` 必须与实际分配的
    //! 字节长度一致，可经有界读取取回原文；旧导出与变体输出一致。

    use super::*;
    use crate::infra::errorlog::TEST_GLOBAL_LOCK;

    fn read_len_and_free(ptr: *mut c_char, len: usize) -> String {
        assert!(!ptr.is_null(), "长度通道导出应返回非空指针");
        // SAFETY：ptr 由 c_message_with_len 分配，len 为其实际字节长度。
        let bytes = unsafe { std::slice::from_raw_parts(ptr as *const u8, len) };
        let text = std::str::from_utf8(bytes)
            .expect("查询导出应输出 UTF-8")
            .to_string();
        native_free_message(ptr);
        text
    }

    #[test]
    fn len_variants_write_matching_lengths() {
        // ffmpeg 能力探测为进程内首次调用，可能向全局 errorlog 记录失败项；
        // 与 t3 接线测试共用 TEST_GLOBAL_LOCK 串行化，避免污染其计数断言。
        let _guard = TEST_GLOBAL_LOCK.lock().unwrap();

        let mut len = 0usize;
        let stats = read_len_and_free(native_get_decode_stats_json_len(&mut len), len);
        assert!(serde_json::from_str::<serde_json::Value>(&stats).is_ok());

        let mut len = 0usize;
        let log = read_len_and_free(native_get_error_log_json_len(&mut len), len);
        assert!(serde_json::from_str::<serde_json::Value>(&log).is_ok());

        let mut len = 0usize;
        let formats = read_len_and_free(native_get_supported_formats_json_len(&mut len), len);
        assert!(serde_json::from_str::<serde_json::Value>(&formats).is_ok());

        let mut len = 0usize;
        let hw = read_len_and_free(native_get_available_hwaccels_json_len(&mut len), len);
        assert!(serde_json::from_str::<serde_json::Value>(&hw).is_ok());

        let mut len = 0usize;
        let caps = read_len_and_free(native_get_ffmpeg_capabilities_json_len(&mut len), len);
        assert!(serde_json::from_str::<serde_json::Value>(&caps).is_ok());
    }

    #[test]
    fn len_variants_accept_null_out_len() {
        // null out_len：仅返回字符串，不写长度、不崩溃。
        let ptr = native_get_decode_stats_json_len(std::ptr::null_mut());
        assert!(!ptr.is_null());
        native_free_message(ptr);
    }

    #[test]
    fn legacy_export_matches_len_variant() {
        // 静态注册表 JSON：旧导出与长度通道变体内容一致（同一数据源）。
        let legacy = native_get_supported_formats_json();
        assert!(!legacy.is_null());
        // SAFETY：legacy 为 CString 分配，NUL 终止。
        let legacy_text = unsafe { CStr::from_ptr(legacy) }.to_str().unwrap().to_string();
        native_free_message(legacy);

        let mut len = 0usize;
        let via_len = read_len_and_free(native_get_supported_formats_json_len(&mut len), len);
        assert_eq!(legacy_text, via_len);
    }
}
