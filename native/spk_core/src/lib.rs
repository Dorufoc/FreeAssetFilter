//! `spk_core` —— Sopeek 原生性能库（Rust `cdylib`，与缩略图引擎并列）。
//!
//! 本文件为 FFI 根模块：crate 共 28 个 `#[no_mangle]` 业务导出（目录扫描/排序/高亮/
//! Markdown/字体/哈希/编码探测/批量复制/目录大小聚合，及 EXIF/SVG 换色/
//! PSD 与流体（DROP 终态）/缓冲释放/7z 解析/PDF 选区/启动加载环；其中模块内 13 个、本文件 15 个）与共享
//! 基础设施（状态码、JSON 输出 helper、`catch_unwind` 兜底、裸指针入参守卫）。
//!
//! FFI 范式镜像 `thumbnail_rust`（`src/lib.rs`）：
//! - 状态码语义 `0/-1/-2/-3/-4/-5/-6/-7`（thumbnail_rust `:42-52`）
//! - `CString::into_raw` 输出模式（thumbnail_rust `:535-569`）
//! - `#[no_mangle] pub extern "C" fn` 导出形态（本文件 `:200` 起，15 个导出；范式参考 thumbnail_rust `:672-1029`）
//!
//! 调用纪律（Python 桥侧）：`spk_version` 返回的指针必须先
//! `ctypes.string_at` 拷贝，再调 `spk_free_message` 释放（对称分配）。

use std::ffi::{c_void, CStr, CString};
use std::os::raw::{c_char, c_double, c_int};
use std::panic::{AssertUnwindSafe, catch_unwind};
use std::path::Path;

/// 目录扫描模块（todo 6：`spk_scan_directory`，见 [`scan::scan_directory_impl`]）。
mod scan;

/// 目录条目排序模块（todo 7：`spk_sort_entries`，见 [`sort::sort_entries_impl`]）。
mod sort;

/// 代码语法高亮模块（todo 11：`spk_highlight_text`，见 [`highlight::highlight_text_impl`]）。
mod highlight;

/// Markdown 渲染模块（todo 15：`spk_render_markdown`，见 [`markdown::render_markdown_impl`]）。
mod markdown;

/// 流式哈希模块（todo 21：`spk_hash_init/update/final/free`，见 [`hash`] 模块文档）。
mod hash;

/// 文本编码探测模块（todo 22：`spk_detect_encoding`，见 [`detect`] 模块文档）。
mod detect;

/// 字体信息解析模块（todo 22：`spk_parse_font`，见 [`font`] 模块文档）。
mod font;

/// 批量文件复制与目录大小聚合模块（todo 27：`spk_copy_files` /
/// `spk_sum_directory_sizes`，见 [`copy`] 模块文档）。
mod copy;

/// EXIF 元数据解析模块（todo 6：`spk_parse_exif`，见 [`exif::parse_exif_impl`]）。
mod exif;

/// PSD 合成模块（todo 8：`spk_composite_psd`，spike 裁决 DROP——
/// 恒 `STATUS_UNSUPPORTED`，见 [`psd`] 模块文档）。
mod psd;

/// SVG 图标换色模块（todo 11：`spk_replace_svg_colors`，见
/// [`svg::replace_svg_colors_impl`]）。
mod svg;

/// 流体背景 CPU 帧模块（todo 13：`spk_render_fluid_frame`，spike 裁决 DROP——
/// 恒 `STATUS_UNSUPPORTED`，见 [`fluid`] 模块文档）。
mod fluid;

/// 7z `-slt` 输出解析模块（todo 16：`spk_parse_7z_list`，见
/// [`archive::parse_7z_list_impl`]）。
mod archive;

/// PDF 选区逐词过滤模块（todo 18：`spk_pdf_select_words`，见
/// [`pdfsel::select_words_impl`]）。
mod pdfsel;

/// 目录句柄（P3.2：扫描/排序结果留在 Rust，Python 按窗口取行）。
mod dirhandle;

/// 流式扫描游标（P3.4：`ReadDir` 迭代器跨批推进，带 `attrs` 旁路）。
mod scanstream;

/// vsync 相位对齐帧时钟（R7/P4：`spk_frameclock_*`，见 [`frameclock`] 模块文档）。
mod frameclock;

/// 启动加载圆环（独立 Win32 线程 + GDI+，见 [`loading_ring`] 模块文档）。
mod loading_ring;

/// 极光背景静态 CPU 渲染器（`spk_render_aurora_frame`）。
mod aurora;

/// `.cube` 1D/3D LUT 解析与并行三线性插值引擎（`spk_apply_cube_lut_file_u8` / `spk_apply_3d_lut_f32`）。
mod lut;

/// 音乐频谱 STFT + 对数频带聚合引擎（`spk_analyze_spectrum`）。
mod spectrum;

/// 封面主导色提取与 5 色流体角色雕塑（`spk_extract_cover_palette`）。
mod palette;

// ---------------------------------------------------------------------------
// 状态码（与 thumbnail_rust 语义对齐）
// ---------------------------------------------------------------------------

/// 成功。
pub const STATUS_OK: i32 = 0;
/// 非法入参（含 null 裸指针、非法长度、空路径）。
pub const STATUS_INVALID_ARG: i32 = -1;
/// I/O 错误。
pub const STATUS_IO_ERROR: i32 = -2;
/// 内存不足。
pub const STATUS_OUT_OF_MEMORY: i32 = -3;
/// 文件/条目不存在。
pub const STATUS_NOT_FOUND: i32 = -4;
/// 内部错误（含 panic 兜底、锁中毒）。
pub const STATUS_INTERNAL: i32 = -5;
/// 不支持的输入（未知语言、WOFF2 等，调用方回退 Python 路径）。
pub const STATUS_UNSUPPORTED: i32 = -6;
/// 输出超过上限。
pub const STATUS_TOO_LARGE: i32 = -7;

/// crate 版本（与 `Cargo.toml` 同源）。
pub const SPK_CORE_VERSION: &str = env!("CARGO_PKG_VERSION");

/// JSON 输出上限（8MB；目录扫描 10k 条目约 1-2MB）。
/// 超限返回 [`STATUS_TOO_LARGE`]，Python 侧回退自身实现，不崩溃。
pub const MAX_JSON_BYTES: usize = 8 * 1024 * 1024;

// ---------------------------------------------------------------------------
// 共享基础设施（后续 todo 复用）
// ---------------------------------------------------------------------------

/// 把 Rust 字符串分配为 C 侧拥有的 NUL 终止 `*mut c_char`
///（`CString::into_raw` 模式；释放一律经 [`spk_free_message`]）。
///
/// 失败（内部 NUL / 超 [`MAX_JSON_BYTES`]）返回 null，不 panic。
/// 调用方必须检查 null。
pub(crate) fn alloc_json_message(payload: &str) -> *mut c_char {
    if payload.len() > MAX_JSON_BYTES {
        return std::ptr::null_mut();
    }
    match CString::new(payload) {
        Ok(owned) => owned.into_raw(),
        // 内部 NUL：返回 null（错误路径），绝不 panic。
        Err(_) => std::ptr::null_mut(),
    }
}

/// 状态码导出兜底：闭包 panic 时返回 `fallback`（默认 [`STATUS_INTERNAL`]），不逃逸。
pub(crate) fn catch_to_status<F>(fallback: i32, f: F) -> i32
where
    F: FnOnce() -> i32,
{
    catch_unwind(AssertUnwindSafe(f)).unwrap_or(fallback)
}

/// 指针型导出兜底：闭包 panic 时返回 null，不逃逸。
pub(crate) fn catch_to_ptr<F>(f: F) -> *mut c_char
where
    F: FnOnce() -> *mut c_char,
{
    catch_unwind(AssertUnwindSafe(f)).unwrap_or(std::ptr::null_mut())
}

/// 任意裸指针型导出兜底：闭包 panic 时返回 null，不逃逸。
///
/// 为 `*mut c_void`（缓冲导出，如 `spk_render_fluid_frame` 的 RGBA 像素）与
/// 其它非 `c_char` 指针导出复用；`catch_to_ptr` 仅覆盖 `*mut c_char`。
pub(crate) fn catch_to_raw<F, T>(f: F) -> *mut T
where
    F: FnOnce() -> *mut T,
{
    catch_unwind(AssertUnwindSafe(f)).unwrap_or(std::ptr::null_mut())
}

/// 裸指针入参守卫：`CStr` 指针。
///
/// null → `Err(STATUS_INVALID_ARG)`。必须在任何 `CStr::from_ptr`
/// 构造之前调用。
///
/// # Safety
///
/// 返回的 `&CStr` 借用调用方内存；调用方须保证指针在借用期内有效且
/// NUL 终止（ctypes 传 `c_char_p` 即满足）。
pub(crate) unsafe fn guard_c_str<'a>(ptr: *const c_char) -> Result<&'a CStr, i32> {
    if ptr.is_null() {
        return Err(STATUS_INVALID_ARG);
    }
    // SAFETY：已做 null 守卫；NUL 终止性由 FFI 契约保证（ctypes `c_char_p`）。
    Ok(unsafe { CStr::from_ptr(ptr) })
}

/// 裸指针入参守卫：字节缓冲区 `(ptr, len)`。
///
/// null 指针或负长度 → `Err(STATUS_INVALID_ARG)`。
/// `len == 0` 且指针非空 → 合法空 slice。
/// 必须在任何 `slice::from_raw_parts` 构造之前调用。
///
/// # Safety
///
/// 调用方须保证 `[ptr, ptr+len)` 可读且在借用期内有效。
pub(crate) unsafe fn guard_byte_slice<'a>(
    ptr: *const u8,
    len: c_int,
) -> Result<&'a [u8], i32> {
    if ptr.is_null() {
        return Err(STATUS_INVALID_ARG);
    }
    if len < 0 {
        return Err(STATUS_INVALID_ARG);
    }
    let len = len as usize;
    // SAFETY：已做 null/len 守卫；内存有效性由 FFI 契约保证。
    Ok(unsafe { std::slice::from_raw_parts(ptr, len) })
}

// ---------------------------------------------------------------------------
// 导出
// ---------------------------------------------------------------------------

/// 返回版本 JSON，如 `{"version":"0.1.0"}`。
///
/// 返回指针由 Rust 分配，调用方必须先拷贝内容再经
/// [`spk_free_message`] 释放。失败返回 null。
#[no_mangle]
pub extern "C" fn spk_version() -> *mut c_char {
    catch_to_ptr(|| {
        let payload = serde_json::json!({"version": SPK_CORE_VERSION}).to_string();
        alloc_json_message(&payload)
    })
}

/// 释放 [`spk_version`]（及后续 JSON 导出）返回的指针。
///
/// null 输入直接返回；内部 `catch_unwind` 兜底。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界必须保持
/// `safe extern "C"`（与 thumbnail 的 `native_free_message` 同契约，ctypes
/// 侧按普通函数指针调用）；入参已做 null 守卫，指针来源限定为本 crate
/// 分配，对称可审计，故不标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_free_message(msg: *mut c_char) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if msg.is_null() {
            return;
        }
        // SAFETY：指针必为 alloc_json_message/CString::into_raw 分配。
        unsafe {
            let _ = CString::from_raw(msg);
        }
    }));
}

/// 扫描目录（todo 6），返回条目 JSON 数组（**未排序**，排序在 todo 7）。
///
/// 语义对齐 Python oracle `_collect_directory_entries`
/// （`ui/layout/file_selector_layout.py`）：7 键 `name/path/is_dir/size/
/// modified/created/suffix`；时间本地时区 `"%Y-%m-%d %H:%M"`；逐项 stat 失败
/// 跳过；目录不可读返回错误（失败统一返回 null，错误码不跨 FFI）。
///
/// - 成功：非空 NUL 终止 JSON 数组（`alloc_json_message` 分配，经
///   [`spk_free_message`] 释放）；
/// - 失败（null/非法/不可读/超 [`MAX_JSON_BYTES`]）：返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 [`spk_sort_entries`]/[`spk_free_message`]/thumbnail 契约一致）；入参经
/// `guard_c_str` null 守卫，指针来源限定为本 crate 调用方（ctypes `c_char_p`），
/// 故不标记 `unsafe`。
/// ABI 版本闸门（P3.1）：`{"abi":1,"version":...,"max_json_bytes":...,
/// "handles":true,"handle_cap":...}`。
///
/// Python 桥在加载时比对 `abi`；不匹配则拒绝使用原生能力（回退全 Python）。
#[no_mangle]
pub extern "C" fn spk_abi_version() -> *mut c_char {
    catch_to_ptr(|| {
        let payload = format!(
            "{{\"abi\":1,\"version\":\"{}\",\"max_json_bytes\":{},\"handles\":true,\"handle_cap\":{},\"scan_stream\":true,\"scan_stream_cap\":{},\"frame_clock\":{},\"loading_ring\":true}}",
            SPK_CORE_VERSION,
            MAX_JSON_BYTES,
            dirhandle::MAX_HANDLES,
            scanstream::MAX_CURSORS,
            frameclock::exported()
        );
        alloc_json_message(&payload)
    })
}

/// 打开流式扫描游标（P3.4）：返回非零游标；目录不可读/游标表满返回 0。
#[no_mangle]
#[allow(clippy::not_unsafe_ptr_arg_deref)]
pub extern "C" fn spk_scan_begin(path: *const c_char) -> u64 {
    catch_unwind(AssertUnwindSafe(|| {
        let Ok(raw) = (unsafe { guard_c_str(path) }) else {
            return 0;
        };
        let Ok(text) = raw.to_str() else {
            return 0;
        };
        scanstream::begin(std::path::Path::new(text))
    }))
    .unwrap_or(0)
}

/// 读下一批（至多 `max_count` 条，JSON 数组带 `attrs`）。
///
/// 游标耗尽返回空数组；非法句柄/参数返回 null。
#[no_mangle]
pub extern "C" fn spk_scan_next(handle: u64, max_count: c_int) -> *mut c_char {
    catch_to_ptr(|| {
        if max_count <= 0 {
            return std::ptr::null_mut();
        }
        let Some(batch) = scanstream::next_batch(handle, max_count as usize) else {
            return std::ptr::null_mut();
        };
        match scanstream::batch_json(&batch) {
            Ok(payload) => alloc_json_message(&payload),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// 关闭流式游标（幂等），成功返回 0。
#[no_mangle]
pub extern "C" fn spk_scan_free(handle: u64) -> c_int {
    catch_unwind(AssertUnwindSafe(|| {
        if scanstream::free(handle) {
            STATUS_OK
        } else {
            STATUS_INVALID_ARG
        }
    }))
    .unwrap_or(STATUS_INTERNAL)
}

/// 打开目录句柄（P3.2）：扫描结果留在 Rust，返回非零句柄；失败返回 0。
#[no_mangle]
#[allow(clippy::not_unsafe_ptr_arg_deref)]
pub extern "C" fn spk_dir_open(path: *const c_char) -> u64 {
    catch_unwind(AssertUnwindSafe(|| {
        let Ok(raw) = (unsafe { guard_c_str(path) }) else {
            return 0;
        };
        let Ok(text) = raw.to_str() else {
            return 0;
        };
        dirhandle::open(std::path::Path::new(text))
    }))
    .unwrap_or(0)
}

/// 句柄条目数；非法句柄返回 -1。
#[no_mangle]
pub extern "C" fn spk_dir_count(handle: u64) -> c_int {
    catch_unwind(AssertUnwindSafe(|| dirhandle::count(handle))).unwrap_or(-1)
}

/// 取 `[first, first+count)` 窗口的 JSON 数组（窗口化，不再受 8MB 悬崖影响）。
#[no_mangle]
pub extern "C" fn spk_dir_rows(handle: u64, first: c_int, count: c_int) -> *mut c_char {
    catch_to_ptr(|| match dirhandle::rows(handle, first, count) {
        Some(payload) => alloc_json_message(&payload),
        None => std::ptr::null_mut(),
    })
}

/// 在句柄上原地排序；返回 0 成功，-1 非法句柄/模式。
#[no_mangle]
pub extern "C" fn spk_dir_sort(handle: u64, mode: c_int) -> c_int {
    catch_unwind(AssertUnwindSafe(|| dirhandle::sort(handle, mode))).unwrap_or(-1)
}

/// 关闭句柄（幂等）；返回 0 成功，-1 句柄不存在。
#[no_mangle]
pub extern "C" fn spk_dir_close(handle: u64) -> c_int {
    catch_unwind(AssertUnwindSafe(|| {
        if dirhandle::close(handle) {
            STATUS_OK
        } else {
            STATUS_NOT_FOUND
        }
    }))
    .unwrap_or(STATUS_INTERNAL)
}

/// 流式游标（P3.4）：取下一块（≤ max_count 条）JSON 数组；游标前移。
#[no_mangle]
pub extern "C" fn spk_dir_next(handle: u64, max_count: c_int) -> *mut c_char {
    catch_to_ptr(|| match dirhandle::next_chunk(handle, max_count) {
        Some(payload) => alloc_json_message(&payload),
        None => std::ptr::null_mut(),
    })
}

/// 取消句柄（P3.7，幂等）；返回 0 成功，-1 句柄不存在。
#[no_mangle]
pub extern "C" fn spk_dir_cancel(handle: u64) -> c_int {
    catch_unwind(AssertUnwindSafe(|| {
        if dirhandle::cancel(handle) {
            STATUS_OK
        } else {
            STATUS_NOT_FOUND
        }
    }))
    .unwrap_or(STATUS_INTERNAL)
}

/// POD 行通道（P3.3）：返回 `[SpkDirRow; n] ++ arena` 裸缓冲。
///
/// 所有权移交调用方，必须经 [`spk_free_buffer`] 按 `*out_total_len` 释放。
#[no_mangle]
pub extern "C" fn spk_dir_rows_pod(
    handle: u64,
    first: c_int,
    count: c_int,
    out_count: *mut u32,
    out_arena_len: *mut u32,
    out_total_len: *mut usize,
) -> *mut u8 {
    catch_to_raw(|| {
        if out_count.is_null() || out_arena_len.is_null() || out_total_len.is_null() {
            return std::ptr::null_mut();
        }
        match dirhandle::rows_pod(handle, first, count) {
            Some(pod) => {
                let total = pod.buffer.len();
                let mut boxed = pod.buffer.into_boxed_slice();
                let ptr = boxed.as_mut_ptr();
                std::mem::forget(boxed);
                // SAFETY：out_* 已做 null 守卫；指针来源为 FFI 调用方。
                unsafe {
                    *out_count = pod.count;
                    *out_arena_len = pod.arena_len;
                    *out_total_len = total;
                }
                ptr
            }
            None => std::ptr::null_mut(),
        }
    })
}

#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_scan_directory(path: *const c_char) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(path_cstr) = (unsafe { guard_c_str(path) }) else {
            return std::ptr::null_mut();
        };
        // 非 UTF-8 路径 → 按失败处理（Windows 路径经 ctypes 传入恒为 UTF-8 或可损失码）。
        let Ok(path_str) = path_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let path = std::path::Path::new(path_str);
        let entries = match scan::scan_directory_impl(path) {
            Ok(entries) => entries,
            Err(_) => return std::ptr::null_mut(),
        };
        let payload = match scan::entries_to_json(&entries) {
            Ok(payload) => payload,
            Err(_) => return std::ptr::null_mut(),
        };
        alloc_json_message(&payload)
    })
}

/// 排序目录条目（todo 7）：`entries_json`（条目 JSON 数组）+ `sort_mode`（0-7）。
///
/// 语义逐字节对齐 Python `_apply_sort`（`ui/layout/file_selector_layout.py`
/// L1363-1380）：8 种模式 `(not is_dir, 次键)` 元组 + reverse 语义，稳定排序，
/// equal-key 保持输入相对序；reverse 模式同时翻转 dirs-first。详见
/// [`sort::sort_entries_impl`]。
///
/// - 成功：非空 NUL 终止 JSON 数组（`alloc_json_message` 分配，经
///   [`spk_free_message`] 释放）；
/// - 失败（null 指针 / 坏 JSON / 非数组 / 非法 mode）：返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 [`spk_free_message`]/thumbnail 契约一致）；入参经 `guard_c_str`
/// null 守卫，指针来源限定为本 crate 调用方（ctypes `c_char_p`），故不
/// 标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_sort_entries(entries_json: *const c_char, sort_mode: c_int) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(raw) = (unsafe { guard_c_str(entries_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(text) = raw.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(parsed) = serde_json::from_str::<serde_json::Value>(text) else {
            return std::ptr::null_mut();
        };
        let Some(arr) = parsed.as_array() else {
            return std::ptr::null_mut();
        };
        let mut entries: Vec<sort::Entry> = arr
            .iter()
            .map(|v| sort::Entry::from_value(v.clone()))
            .collect();
        if sort::sort_entries_impl(&mut entries, sort_mode).is_err() {
            return std::ptr::null_mut();
        }
        let out = serde_json::Value::Array(entries.iter().map(|e| e.as_value().clone()).collect());
        alloc_json_message(&out.to_string())
    })
}

/// 高亮代码文本（todo 11）：`spk_highlight_text(language, text)`。
///
/// 语义与 Python `syntax_highlighter.py` 对齐（见 [`highlight`] 模块文档）：
///
/// - 成功：JSON 数组 `[{"start":N,"len":N,"token_type":N},…]`（**字符偏移**、
///   span 连续覆盖全文、`token_type` 索引 = Python `TokenType` 枚举顺序）；
/// - 未知语言（映射表外且无扩展名）→ 空数组 `[]`（Python 保默认样式）；
/// - 应用语言映射命中但 syntect 默认集缺失其语法（如 PowerShell）→ 返回
///   **null**，Python 侧路由 Pygments（逐语言回退，不许静默子集）；
/// - null 指针 / 非 UTF-8 / 其他错误 → null，不 panic。
///
/// 返回指针由 Rust 分配，调用方必须先拷贝内容再经 [`spk_free_message`] 释放。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 [`spk_sort_entries`]/[`spk_free_message`]/thumbnail 契约一致）；入参经
/// `guard_c_str` null 守卫，指针来源限定为本 crate 调用方（ctypes `c_char_p`），
/// 故不标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_highlight_text(language: *const c_char, text: *const c_char) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(lang) = (unsafe { guard_c_str(language) }) else {
            return std::ptr::null_mut();
        };
        let Ok(text_cstr) = (unsafe { guard_c_str(text) }) else {
            return std::ptr::null_mut();
        };
        let Ok(lang_str) = lang.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(text_str) = text_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let spans = match highlight::highlight_text_impl(lang_str, text_str) {
            Ok(spans) => spans,
            Err(_) => return std::ptr::null_mut(),
        };
        let arr: Vec<serde_json::Value> = spans
            .iter()
            .map(|s| {
                serde_json::json!({"start": s.start, "len": s.len, "token_type": s.token_type})
            })
            .collect();
        alloc_json_message(&serde_json::Value::Array(arr).to_string())
    })
}

/// 渲染 Markdown（todo 15）：`spk_render_markdown(text)`。
///
/// 语义与 Python `markdown_renderer.py` 对齐（见 [`markdown`] 模块文档）：
///
/// - 成功：JSON `{"html": "<body 片段>"}`（**不含颜色/CSS**，主题 CSS 由
///   Python `_build_css` 注入；`md_in_html`/heading-id 重写归 Python 侧
///   todo 17 共享后处理）；
/// - fenced code 块（含语言）内嵌 syntect tokenization →
///   `<span class="tok-<TYPE_NAME>">`（复用 [`highlight`] 的 SyntaxSet 单例
///   与 token_type 模块）；
/// - 降级：admonition/def_list/abbr/toc 语法按普通段落/原文渲染，Rust 侧
///   不实现新扩展；
/// - 空文本 → `{"html":""}`；损坏输入不 panic（产出可渲染 HTML）；
/// - null 指针 / 非 UTF-8 / 其他错误 → null，不 panic。
///
/// 返回指针由 Rust 分配，调用方必须先拷贝内容再经 [`spk_free_message`] 释放。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 [`spk_highlight_text`]/thumbnail 契约一致）；入参经 `guard_c_str`
/// null 守卫，指针来源限定为本 crate 调用方（ctypes `c_char_p`），故不
/// 标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_render_markdown(text: *const c_char) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(text_cstr) = (unsafe { guard_c_str(text) }) else {
            return std::ptr::null_mut();
        };
        let Ok(text_str) = text_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let body = match markdown::render_markdown_impl(text_str) {
            Ok(body) => body,
            Err(_) => return std::ptr::null_mut(),
        };
        let payload = serde_json::json!({"html": body}).to_string();
        alloc_json_message(&payload)
    })
}

/// 批量复制文件/目录（todo 27）：`spk_copy_files(sources_json, dest_dir, opts_json)`。
///
/// 语义对齐 Python `file_pool_layout.copy_files`（L2223-2236）：文件
/// `shutil.copy2`（内容 + mtime/权限 = copystat）、目录 `shutil.copytree(
/// dirs_exist_ok=True)`（递归、跟随符号链接）。详见 [`copy::copy_files_impl`]。
///
/// - `sources_json`：源路径字符串数组；`dest_dir`：目标目录（NUL 终止）；
///   `opts_json`：预留扩展点（当前无消费者；`{}`，仅校验 UTF-8，内容忽略）；
/// - ≤32 文件/批内部 rayon 并行（批次粒度；跨批进度/取消在 Python 侧实现）；
/// - 冲突改名（`_get_unique_target_path`）与分类复制保持 Python 侧；
/// - 成功：`{"copied":[{"src","dst","size"}],"failed":[{"src","error"}]}`；
///   单源失败记入 `failed` 继续，不中断整批；
/// - 失败（null 指针 / 非 UTF-8 / 坏 JSON / 非数组 / 输出超 [`MAX_JSON_BYTES`]）：
///   返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 [`spk_scan_directory`]/[`spk_free_message`]/thumbnail 契约一致）；入参经
/// `guard_c_str` null 守卫，指针来源限定为本 crate 调用方（ctypes `c_char_p`），
/// 故不标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_copy_files(
    sources_json: *const c_char,
    dest_dir: *const c_char,
    opts_json: *const c_char,
) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(sources_cstr) = (unsafe { guard_c_str(sources_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(dest_cstr) = (unsafe { guard_c_str(dest_dir) }) else {
            return std::ptr::null_mut();
        };
        let Ok(opts_cstr) = (unsafe { guard_c_str(opts_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(sources_text) = sources_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(dest_text) = dest_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        // opts_json 为预留扩展点（当前无消费者）；此处只校验 UTF-8、内容忽略。
        let Ok(_opts_text) = opts_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let payload = match copy::copy_files_impl(sources_text, Path::new(dest_text)) {
            Ok(payload) => payload,
            Err(_) => return std::ptr::null_mut(),
        };
        alloc_json_message(&payload)
    })
}

/// 聚合目录大小（todo 27）：`spk_sum_directory_sizes(paths_json)`。
///
/// 语义对齐 Python `staging_pool_service._iter_file_entries`（L375-407）：
/// 单遍递归 walk、**`follow_symlinks=False`**（`DirEntry::file_type()` 不解析
/// 目标）；rayon 顶层并行。详见 [`copy::sum_directory_sizes_impl`]。
///
/// - `paths_json`：目录路径字符串数组；
/// - 成功：`{"results":[{"path","size","error"}]}`（成功 `error` 为 null；
///   缺失/不可读/非目录 → `error` 字段携带原因，不中断其它路径）；
/// - 失败（null 指针 / 非 UTF-8 / 坏 JSON / 非数组 / 输出超 [`MAX_JSON_BYTES`]）：
///   返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 [`spk_copy_files`]/[`spk_free_message`]/thumbnail 契约一致）；入参经
/// `guard_c_str` null 守卫，指针来源限定为本 crate 调用方（ctypes `c_char_p`），
/// 故不标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_sum_directory_sizes(paths_json: *const c_char) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(paths_cstr) = (unsafe { guard_c_str(paths_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(paths_text) = paths_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let payload = match copy::sum_directory_sizes_impl(paths_text) {
            Ok(payload) => payload,
            Err(_) => return std::ptr::null_mut(),
        };
        alloc_json_message(&payload)
    })
}

/// 解析图片 EXIF 元数据（todo 6）：`spk_parse_exif(path)`。
///
/// 语义对齐 Python `file_info_service._collect_exif`（L1032-1069）：输出
/// `(common, rest)` 两组行（对应 `_EXIF_COMMON_LABELS` 与平铺剩余字段；
/// oracle 实测 `common` 恒空）。实现见 [`exif`] 模块文档。
///
/// - 成功：非空 NUL 终止 JSON（`alloc_json_message` 分配，经
///   [`spk_free_message`] 释放）；
/// - 失败（null/非 UTF-8/损坏/缺失/空/无 EXIF）：返回 null，不 panic
///   （Python 侧回退 exifread）。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`
///（与 crate 其余导出契约一致）；入参经 `guard_c_str` null 守卫。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_parse_exif(path: *const c_char) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(path_cstr) = (unsafe { guard_c_str(path) }) else {
            return std::ptr::null_mut();
        };
        let Ok(path_text) = path_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match exif::parse_exif_impl(path_text) {
            Ok(value) => alloc_json_message(&value.to_string()),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// 合成 PSD 图层（todo 8）：`spk_composite_psd(path)`。
///
/// **spike 裁决 DROP**：`psd` crate 无法等价
/// `psd-tools .composite()`，本导出恒返回 `Err(STATUS_UNSUPPORTED)` → null，
/// Python 保持 `_decode_psd`（`image_decoder_service.py:324-`）路径。
/// 禁止输出与 psd-tools 不一致的合成结果。
///
/// - 失败（null/非 UTF-8/未实现）：返回 null，不 panic；不读文件、不合成。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`；
/// 入参经 `guard_c_str` null 守卫。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_composite_psd(path: *const c_char) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(path_cstr) = (unsafe { guard_c_str(path) }) else {
            return std::ptr::null_mut();
        };
        let Ok(path_text) = path_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match psd::composite_psd_impl(path_text) {
            Ok(value) => alloc_json_message(&value.to_string()),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// 替换 SVG 图标颜色（todo 11）：`spk_replace_svg_colors(svg_text,
/// invert_white_to_black, force_black_to_base)`。
///
/// 语义对齐 `svg_renderer._replace_svg_colors`（`sopeek/core/preview/
/// svg_renderer.py`）之 18 条预编译正则替换顺序（已完整移植）。返回替换后的
/// 完整 SVG 文本（NUL 终止），非 JSON。
///
/// - 成功：替换后的 SVG 文本指针（`alloc_json_message` 分配，经
///   [`spk_free_message`] 释放）；
/// - 失败（null/非 UTF-8/解析失败）：返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`；
/// 入参经 `guard_c_str` null 守卫。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_replace_svg_colors(
    svg_text: *const c_char,
    invert_white_to_black: c_int,
    force_black_to_base: c_int,
) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(svg_cstr) = (unsafe { guard_c_str(svg_text) }) else {
            return std::ptr::null_mut();
        };
        let Ok(svg_text) = svg_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match svg::replace_svg_colors_impl(
            svg_text,
            invert_white_to_black != 0,
            force_black_to_base != 0,
        ) {
            Ok(replaced) => alloc_json_message(&replaced),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// 渲染流体背景 CPU 帧（todo 13）：`spk_render_fluid_frame(width, height,
/// palette_json, noise_seed, time, overlay_json, out_len)`。
///
/// **spike 裁决 DROP**：float ULP（`math.hypot` vs
/// `f64::hypot` 差 1 ULP）令逐像素 parity 不可达，本导出恒返回
/// `Err(STATUS_UNSUPPORTED)` → null，Python 保持 `_styled_fluid_cpu`
/// `render_static_frame` 路径；`QPixmap`/`QImage` 永远留在 GUI 线程。
///
/// 契约：成功输出 Rust 分配的 RGBA 像素缓冲（`*mut c_void` + `*out_len`，
/// 释放一律经 [`spk_free_buffer`]；经 `into_boxed_slice` 移交保证
/// capacity == len），Python 侧 `QImage` 包装后 `QPixmap.fromImage`。
/// DROP 终态恒失败返回 null，不写 `*out_len`、不分配缓冲。
///
/// - 失败（null 入参/负数尺寸/非法 JSON/未实现）：返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`；
/// 入参经 `guard_c_str`/null 守卫。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_render_fluid_frame(
    width: c_int,
    height: c_int,
    palette_json: *const c_char,
    noise_seed: c_int,
    time: c_double,
    overlay_json: *const c_char,
    out_len: *mut usize,
) -> *mut c_void {
    catch_to_raw(|| {
        if width <= 0 || height <= 0 {
            return std::ptr::null_mut();
        }
        if out_len.is_null() {
            return std::ptr::null_mut();
        }
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(palette_cstr) = (unsafe { guard_c_str(palette_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(overlay_cstr) = (unsafe { guard_c_str(overlay_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(palette_text) = palette_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(overlay_text) = overlay_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match fluid::render_fluid_frame_impl(
            width as u32,
            height as u32,
            palette_text,
            noise_seed as u32,
            time,
            overlay_text,
        ) {
            Ok(buf) => {
                // 审查 3.1#26：经 into_boxed_slice 移交，保证 capacity == len，
                // 调用方 `spk_free_buffer(ptr, len)` 可安全重建释放。
                let mut boxed = buf.into_boxed_slice();
                let len = boxed.len();
                // SAFETY：out_len 已守卫非空；成功时写入产物长度（DROP 终态不可达）。
                unsafe { *out_len = len }
                let ptr = boxed.as_mut_ptr() as *mut c_void;
                // 所有权移交调用方（已写 out_len；DROP 终态恒不可达）。
                std::mem::forget(boxed);
                ptr
            }
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// 释放 [`spk_render_fluid_frame`] 返回的 RGBA 像素缓冲（审查 3.1#26）。
///
/// `ptr`/`len` 必须来自 [`spk_render_fluid_frame`] 成功路径写出的成对值；
/// null 指针或 `len == 0` 直接返回。缓冲区经 `Vec<u8>::into_boxed_slice`
/// 移交（capacity == len），`Vec::from_raw_parts(ptr, len, len)` 按分配容量
/// 重建释放；内部 `catch_unwind` 兜底，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持
/// `safe extern "C"`（与 [`spk_free_message`] 同契约，ctypes 侧按普通函数
/// 指针调用）；入参已做 null/零长守卫，指针来源限定为本 crate 成功导出，
/// 对称可审计，故不标记 `unsafe`。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_free_buffer(ptr: *mut c_void, len: usize) {
    let _ = catch_unwind(AssertUnwindSafe(|| {
        if ptr.is_null() || len == 0 {
            return;
        }
        // SAFETY：ptr/len 来自 spk_render_fluid_frame 成功路径；该类缓冲经
        // into_boxed_slice 移交，capacity == len，可安全重建释放。
        unsafe {
            let _ = Vec::from_raw_parts(ptr as *mut u8, len, len);
        }
    }));
}

/// 解析 7z `-slt` 列表输出（todo 16）：`spk_parse_7z_list(output,
/// current_path, archive_path)`。
///
/// 语义对齐 `py7z_core._parse_list_output`/`_parse_file_block`
/// （`sopeek/core/native/bridges/py7z_core.py`）。**不做文件 I/O、
/// 不调用 7z.exe**（子进程与编码检测保留在 Python）。
///
/// 实现已落地（分块解析/路径归一/目录合成/10k 上限）。
///
/// - 成功：条目 JSON 数组（`alloc_json_message` 分配，经 [`spk_free_message`]
///   释放）；
/// - 失败（null/非 UTF-8/解析失败）：返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`；
/// 入参经 `guard_c_str` null 守卫。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_parse_7z_list(
    output: *const c_char,
    current_path: *const c_char,
    archive_path: *const c_char,
) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(output_cstr) = (unsafe { guard_c_str(output) }) else {
            return std::ptr::null_mut();
        };
        let Ok(current_cstr) = (unsafe { guard_c_str(current_path) }) else {
            return std::ptr::null_mut();
        };
        let Ok(archive_cstr) = (unsafe { guard_c_str(archive_path) }) else {
            return std::ptr::null_mut();
        };
        let Ok(output_text) = output_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(current_text) = current_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(archive_text) = archive_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match archive::parse_7z_list_impl(output_text, current_text, archive_text) {
            Ok(value) => alloc_json_message(&value.to_string()),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// PDF 选区逐词过滤（todo 18）：`spk_pdf_select_words(words_json,
/// selection_json)`。
///
/// 语义对齐 `pdf_document_view.get_text_selection`（`sopeek/services/
/// pdf_document_view.py`）：**PyMuPDF `get_text_words`（取词）保留在
/// Python**，Rust 只吃词表 JSON + 选区参数 JSON，返回选中词条目/索引
/// （归一化/逐页范围/smart x-bound/排序已完整实现）。
///
/// - 成功：选中词 JSON（`alloc_json_message` 分配，经 [`spk_free_message`]
///   释放）；
/// - 失败（null/非 UTF-8/解析失败）：返回 null，不 panic。
///
/// `#[allow(clippy::not_unsafe_ptr_arg_deref)]`：FFI 边界保持 `safe extern "C"`；
/// 入参经 `guard_c_str` null 守卫。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_pdf_select_words(
    words_json: *const c_char,
    selection_json: *const c_char,
) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(words_cstr) = (unsafe { guard_c_str(words_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(selection_cstr) = (unsafe { guard_c_str(selection_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(words_text) = words_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(selection_text) = selection_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match pdfsel::select_words_impl(words_text, selection_text) {
            Ok(value) => alloc_json_message(&value.to_string()),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

/// PDF 选区**下标**版本（P4.2）：返回词表下标 JSON 数组。
///
/// 与 `spk_pdf_select_words` 共用同一过滤/排序实现；调用方持有权威词表，
/// 每帧只回传下标，避免选中词字典物化与 f64 序列化漂移。
#[allow(clippy::not_unsafe_ptr_arg_deref)]
#[no_mangle]
pub extern "C" fn spk_pdf_select_indices(
    words_json: *const c_char,
    selection_json: *const c_char,
) -> *mut c_char {
    catch_to_ptr(|| {
        // SAFETY：guard_c_str 已做 null 守卫；NUL 终止性由 ctypes c_char_p 契约保证。
        let Ok(words_cstr) = (unsafe { guard_c_str(words_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(selection_cstr) = (unsafe { guard_c_str(selection_json) }) else {
            return std::ptr::null_mut();
        };
        let Ok(words_text) = words_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        let Ok(selection_text) = selection_cstr.to_str() else {
            return std::ptr::null_mut();
        };
        match pdfsel::select_indices_impl(words_text, selection_text) {
            Ok(value) => alloc_json_message(&value.to_string()),
            Err(_) => std::ptr::null_mut(),
        }
    })
}

// ---------------------------------------------------------------------------
// 单测（todo 2 必写：NUL/null/panic 三守卫 + version 往返 + feature 冒烟）
// ---------------------------------------------------------------------------

#[cfg(test)]
mod tests {
    use super::*;
    use std::ffi::CString;

    /// JSON helper 正常往返：合法内容 → CString → 可读回。
    #[test]
    fn json_helper_roundtrip() {
        let raw = alloc_json_message(r#"{"version":"0.1.0"}"#);
        assert!(!raw.is_null(), "合法 JSON 应返回非空指针");
        // SAFETY：raw 为 alloc_json_message 刚分配的 NUL 终止串。
        let back = unsafe { CStr::from_ptr(raw) }
            .to_str()
            .expect("输出应为合法 UTF-8");
        let parsed: serde_json::Value =
            serde_json::from_str(back).expect("输出应可解析为 JSON");
        assert_eq!(parsed["version"], "0.1.0");
        // 对称释放：与 Python 桥 finally 路径一致。
        spk_free_message(raw);
    }

    /// `CString::new` 遇内部 NUL → 返回 null 错误路径，不 panic。
    #[test]
    fn json_helper_interior_nul_returns_null() {
        let raw = alloc_json_message("bad\0payload");
        assert!(
            raw.is_null(),
            "含内部 NUL 的载荷必须返回 null 而非 panic"
        );
    }

    /// 超 `MAX_JSON_BYTES` → 返回 null，不尝试分配。
    #[test]
    fn json_helper_oversize_returns_null() {
        let big = "x".repeat(MAX_JSON_BYTES + 1);
        let raw = alloc_json_message(&big);
        assert!(raw.is_null(), "超限载荷必须返回 null");
    }

    /// `catch_unwind`：panic 闭包 → fallback/错误状态码，不崩溃。
    #[test]
    fn catch_unwind_returns_fallback_on_panic() {
        let code = catch_to_status(STATUS_INTERNAL, || {
            panic!("intentional panic for guard test");
        });
        assert_eq!(code, STATUS_INTERNAL);

        let ptr = catch_to_ptr(|| panic!("intentional panic for guard test"));
        assert!(ptr.is_null());

        // 正常闭包不受影响。
        assert_eq!(catch_to_status(STATUS_INTERNAL, || STATUS_OK), STATUS_OK);
    }

    /// 裸指针守卫：null 入参 → 错误状态码，不 UB。
    #[test]
    fn null_pointer_guards_reject_without_ub() {
        // SAFETY：守卫本身就是被测对象；null 输入必须返回 Err 且不解引用。
        unsafe {
            assert_eq!(
                guard_c_str(std::ptr::null()).unwrap_err(),
                STATUS_INVALID_ARG
            );
            assert_eq!(
                guard_byte_slice(std::ptr::null(), 10).unwrap_err(),
                STATUS_INVALID_ARG
            );
            assert_eq!(
                guard_byte_slice(std::ptr::null(), 0).unwrap_err(),
                STATUS_INVALID_ARG
            );
        }
        // 负长度同样拒绝（非空指针）。
        let dummy: u8 = 0;
        unsafe {
            assert_eq!(
                guard_byte_slice(&dummy as *const u8, -1).unwrap_err(),
                STATUS_INVALID_ARG
            );
        }
        // 合法输入通过：零长空 slice 与正常 slice。
        let data = [1u8, 2, 3];
        unsafe {
            assert_eq!(guard_byte_slice(data.as_ptr(), 0).unwrap(), &[] as &[u8]);
            assert_eq!(
                guard_byte_slice(data.as_ptr(), 3).unwrap(),
                &[1u8, 2, 3] as &[u8]
            );
            let s = CString::new("hello").unwrap();
            assert_eq!(guard_c_str(s.as_ptr()).unwrap().to_bytes(), b"hello");
        }
    }

    /// `spk_version` 返回非空指针且内容可解析；释放不崩。
    #[test]
    fn spk_version_returns_parseable_json() {
        let raw = spk_version();
        assert!(!raw.is_null(), "spk_version 不应返回 null");
        // SAFETY：raw 为 spk_version 刚分配的 NUL 终止串。
        let text = unsafe { CStr::from_ptr(raw) }
            .to_str()
            .expect("版本输出应为合法 UTF-8");
        let parsed: serde_json::Value =
            serde_json::from_str(text).expect("版本输出应可解析为 JSON");
        assert_eq!(parsed["version"], SPK_CORE_VERSION);
        spk_free_message(raw);
        // null 释放为 no-op，不崩。
        spk_free_message(std::ptr::null_mut());
    }

    /// syntect feature 冒烟：`default-syntaxes` 供 `load_defaults_newlines()` 使用，
    /// 纯 Rust 正则引擎 `regex-fancy` 生效（todo 11 前提）。
    #[test]
    fn syntect_default_syntaxes_load_with_fancy_regex() {
        let ss = syntect::parsing::SyntaxSet::load_defaults_newlines();
        assert!(
            !ss.syntaxes().is_empty(),
            "内置默认语法集不应为空"
        );
        assert!(
            ss.find_syntax_by_extension("rs").is_some(),
            "默认集应含 Rust 语法"
        );
    }

    /// 状态码常量与 thumbnail 语义对齐。
    #[test]
    fn status_codes_match_thumbnail_semantics() {
        assert_eq!(STATUS_OK, 0);
        assert_eq!(STATUS_INVALID_ARG, -1);
        assert_eq!(STATUS_IO_ERROR, -2);
        assert_eq!(STATUS_OUT_OF_MEMORY, -3);
        assert_eq!(STATUS_NOT_FOUND, -4);
        assert_eq!(STATUS_INTERNAL, -5);
        assert_eq!(STATUS_UNSUPPORTED, -6);
        assert_eq!(STATUS_TOO_LARGE, -7);
    }

    /// 通用裸指针兜底 `catch_to_raw`：panic 闭包 → null，正常闭包不受影响。
    #[test]
    fn catch_to_raw_returns_null_on_panic() {
        // SAFETY：catch_to_raw 是被测对象；panic 闭包必须回退 null，崩溃由
        // unwind 兜住，不发散到调用方。
        let ptr: *mut c_void = catch_to_raw(|| panic!("intentional panic for catch_to_raw guard test"));
        assert!(ptr.is_null());

        // 正常闭包返回原值。
        let sentinel: usize = 42;
        assert_eq!(
            catch_to_raw(|| &sentinel as *const usize as *mut usize),
            &sentinel as *const usize as *mut usize
        );
    }

    /// todo 2 新增导出：null 入参一律返回 null，不 panic（`catch_unwind` 侧证）。
    #[test]
    fn new_exports_reject_null_pointers_without_crash() {
        // spk_parse_exif / spk_composite_psd：null 路径。
        assert!(spk_parse_exif(std::ptr::null()).is_null());
        assert!(spk_composite_psd(std::ptr::null()).is_null());
        // 非 UTF-8 或空指针之外：parse_exif 文件不存在 → null；
        // composite_psd 为 DROP 终态 → 恒 null。
        let valid = CString::new("C:/w.x").unwrap();
        assert!(spk_parse_exif(valid.as_ptr()).is_null());
        assert!(spk_composite_psd(valid.as_ptr()).is_null());

        // spk_replace_svg_colors：null svg_text → null；合法 SVG 返回非空裸文本。
        assert!(spk_replace_svg_colors(std::ptr::null(), 1, 1).is_null());
        let svg = CString::new("<svg/>").unwrap();
        let replaced = spk_replace_svg_colors(svg.as_ptr(), 1, 0);
        assert!(!replaced.is_null());
        // 释放（对称分配契约）。
        spk_free_message(replaced);

        // spk_render_fluid_frame：null palette/overlay/out_len、非法负尺寸。
        let mut out_len: usize = 0;
        assert!(spk_render_fluid_frame(0, 0, std::ptr::null(), 0, 0.0, std::ptr::null(), &mut out_len).is_null());
        assert!(spk_render_fluid_frame(-1, 8, std::ptr::null(), 0, 0.0, std::ptr::null(), &mut out_len).is_null());
        let palette = CString::new("[]").unwrap();
        let overlay = CString::new("{}").unwrap();
        assert!(spk_render_fluid_frame(8, 8, palette.as_ptr(), 0, 0.0, std::ptr::null(), &mut out_len).is_null());
        assert!(spk_render_fluid_frame(
            8,
            8,
            palette.as_ptr(),
            0,
            0.0,
            overlay.as_ptr(),
            std::ptr::null_mut(),
        )
        .is_null());
        // DROP 终态（UNSUPPORTED）：合法参数同样返回 null、不写 out_len。
        let expect_len = out_len;
        let raw = spk_render_fluid_frame(8, 8, palette.as_ptr(), 0, 0.0, overlay.as_ptr(), &mut out_len);
        assert!(raw.is_null());
        assert_eq!(out_len, expect_len, "失败路径不应写 out_len");

        // spk_parse_7z_list：null 任一入参 → null。
        assert!(spk_parse_7z_list(std::ptr::null(), std::ptr::null(), std::ptr::null()).is_null());
        let s = CString::new("").unwrap();
        assert!(spk_parse_7z_list(s.as_ptr(), std::ptr::null(), s.as_ptr()).is_null());
        // 空输出 → 合法空 JSON 数组 "[]"（非 null），须释放。
        let raw = spk_parse_7z_list(s.as_ptr(), s.as_ptr(), s.as_ptr());
        assert!(!raw.is_null(), "空输出应返回空 JSON 数组而非 null");
        // SAFETY：指针由本 crate alloc_json_message 分配（CString::into_raw）。
        unsafe {
            let _ = CString::from_raw(raw);
        }

        // spk_pdf_select_words：null/空串任一入参 → null。
        assert!(spk_pdf_select_words(std::ptr::null(), std::ptr::null()).is_null());
        assert!(spk_pdf_select_words(s.as_ptr(), std::ptr::null()).is_null());
        assert!(spk_pdf_select_words(s.as_ptr(), s.as_ptr()).is_null());
        // 合法 JSON（空词表）→ 非 null 的选中词 JSON 数组，须释放。
        let empty_words = CString::new("[]").unwrap();
        let pdf_sel = CString::new(
            r#"{"begin_abs_x":0,"begin_abs_y":0,"end_abs_x":10,"end_abs_y":10,"page_heights":[792.0]}"#,
        )
        .unwrap();
        let raw = spk_pdf_select_words(empty_words.as_ptr(), pdf_sel.as_ptr());
        assert!(!raw.is_null(), "合法 JSON 应返回选中词 JSON 数组而非 null");
        // SAFETY：指针由本 crate alloc_json_message 分配（CString::into_raw）。
        unsafe {
            let _ = CString::from_raw(raw);
        }
    }

    /// 审查 3.1#26：`spk_free_buffer` 释放路径——null/零长 no-op；
    /// `into_boxed_slice` 移交的缓冲按 (ptr, len) 重建释放不崩。
    #[test]
    fn spk_free_buffer_releases_boxed_slice_without_crash() {
        // null / 零长：no-op，不崩。
        spk_free_buffer(std::ptr::null_mut(), 0);
        spk_free_buffer(std::ptr::null_mut(), 16);

        // 模拟 spk_render_fluid_frame 成功路径的所有权移交：
        // Vec<u8> → into_boxed_slice（capacity == len）→ forget → free。
        let mut boxed = vec![7u8; 16].into_boxed_slice();
        let len = boxed.len();
        let ptr = boxed.as_mut_ptr() as *mut c_void;
        std::mem::forget(boxed);
        spk_free_buffer(ptr, len);

        // 零长但非空指针：按契约 no-op（不构造空 Vec from_raw_parts）。
        let mut empty: Vec<u8> = Vec::new();
        spk_free_buffer(empty.as_mut_ptr() as *mut c_void, 0);
    }
}
