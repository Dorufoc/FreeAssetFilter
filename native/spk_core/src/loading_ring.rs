//! 启动加载圆环（独立 Win32 线程 + GDI+ + `UpdateLayeredWindow`）。
//!
//! 主窗口的 Qt 线程可能被启动阶段的构造/绘制阻塞，因此圆环不能依赖 Qt 定时器。
//! 本模块为每个圆环启动一条独立 OS 线程，由该线程创建并拥有一个极小的
//! `WS_POPUP` 分层窗口，只绘制透明背景上的一段圆弧。窗口由调用方主窗口拥有
//! （`hWndParent = owner`），并设置 `WS_EX_NOACTIVATE | WS_EX_TRANSPARENT`，
//! 不抢焦点、不进入任务栏/Alt-Tab、鼠标点击直接穿透。
//!
//! 线程每帧从 owner 的客户区中心与当前 DPI 计算位置/尺寸，因此移动、缩放、
//! 最小化与显示器 DPI 变化都不需要 Qt 主线程同步；主线程只发创建/改色/淡出/
//! 停止命令。运动曲线由 Python `StyledLoading` 按真实相位采样成小表后传入，
//! 原生层只做插值，避免两条渲染路径出现肉眼可见的节奏差异。
//!
//! 所有导出都遵循 `lib.rs` 的 `catch_unwind` 纪律；创建失败返回 0，由 Python 侧
//! 回退到原 Qt `StyledLoading` 圆环。

use std::collections::HashMap;
use std::ffi::c_void;
use std::mem::size_of;
use std::os::raw::c_char;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::ptr;
use std::slice;
use std::sync::atomic::{AtomicBool, AtomicI32, AtomicIsize, AtomicU32, AtomicU64, Ordering};
use std::sync::{Arc, Condvar, LazyLock, Mutex};
use std::thread;
use std::time::{Duration, Instant};

use windows_sys::Win32::Foundation::{
    GetLastError, ERROR_CLASS_ALREADY_EXISTS, HWND, LPARAM, LRESULT, POINT, RECT, SIZE, WPARAM,
};
use windows_sys::Win32::Graphics::Dwm::DwmFlush;
use windows_sys::Win32::Graphics::Gdi::{
    AC_SRC_ALPHA, AC_SRC_OVER, BITMAPINFO, BITMAPINFOHEADER, BLENDFUNCTION, ClientToScreen,
    CreateCompatibleDC, CreateDIBSection, DIB_RGB_COLORS, DeleteDC, DeleteObject, GetDC,
    GetDeviceCaps, HDC, HGDIOBJ, HBITMAP, LOGPIXELSX, ReleaseDC, SelectObject,
};
use windows_sys::Win32::Graphics::GdiPlus::{
    GdipCreateBitmapFromScan0, GdipCreatePen1, GdipDeleteGraphics, GdipDeletePen, GdipDisposeImage,
    GdipDrawArc, GdipFlush, GdipGetImageGraphicsContext, GdipGraphicsClear, GdipSetPenEndCap,
    GdipSetPenStartCap, GdipSetPixelOffsetMode, GdipSetSmoothingMode, GdiplusShutdown,
    GdiplusStartup, GdiplusStartupInput, GpBitmap, GpGraphics, GpImage, GpPen,
    FlushIntentionSync, LineCapRound, PixelOffsetModeHighQuality, SmoothingModeAntiAlias, UnitPixel,
};
use windows_sys::Win32::System::LibraryLoader::GetModuleHandleW;
use windows_sys::Win32::UI::WindowsAndMessaging::{
    CreateWindowExW, DefWindowProcW, DestroyWindow, DispatchMessageW, GetClientRect,
    IsIconic, IsWindow, IsWindowVisible, PeekMessageW, RegisterClassExW, ShowWindow,
    TranslateMessage, UpdateLayeredWindow, MSG, PM_REMOVE, SW_HIDE, SW_SHOWNOACTIVATE,
    ULW_ALPHA, WM_ERASEBKGND, WNDCLASSEXW, WS_EX_LAYERED, WS_EX_NOACTIVATE, WS_EX_TOOLWINDOW,
    WS_EX_TRANSPARENT, WS_POPUP,
};

use crate::{alloc_json_message, STATUS_INTERNAL, STATUS_NOT_FOUND, STATUS_OK};

/// 相位采样表上限，防止错误的 FFI 长度导致巨量分配。
const MAX_SAMPLES: u32 = 4096;

/// GDI+ `PixelFormat32bppPARGB`（预乘 alpha，`UpdateLayeredWindow` 所需）。
const PIXEL_FORMAT_32BPP_PARGB: i32 = 0x000E_200B;

const FADE_NONE: u64 = u64::MAX;

const ERROR_NONE: i32 = 0;
const ERROR_COM: i32 = 1;
const ERROR_GDIPLUS: i32 = 2;
const ERROR_WINDOW_CLASS: i32 = 3;
const ERROR_WINDOW_CREATE: i32 = 4;
const ERROR_RENDERER: i32 = 5;
const ERROR_RENDER_FAILED: i32 = 6;
const ERROR_OWNER_LOST: i32 = 7;
const ERROR_THREAD: i32 = 8;
const ERROR_PANIC: i32 = 9;

struct RingControl {
    start: Instant,
    stop: AtomicBool,
    alive: AtomicBool,
    finished: AtomicBool,
    color_rgb: AtomicU32,
    fade_start_ns: AtomicU64,
    fade_ms: AtomicU64,
    frames: AtomicU64,
    max_gap_ns: AtomicU64,
    last_frame_ns: AtomicU64,
    draw_failures: AtomicU64,
    error: AtomicI32,
    hwnd: AtomicIsize,
    wait_lock: Mutex<()>,
    wait_cv: Condvar,
}

impl RingControl {
    fn new(color_rgb: u32) -> Self {
        Self {
            start: Instant::now(),
            stop: AtomicBool::new(false),
            alive: AtomicBool::new(false),
            finished: AtomicBool::new(false),
            color_rgb: AtomicU32::new(color_rgb & 0x00FF_FFFF),
            fade_start_ns: AtomicU64::new(FADE_NONE),
            fade_ms: AtomicU64::new(0),
            frames: AtomicU64::new(0),
            max_gap_ns: AtomicU64::new(0),
            last_frame_ns: AtomicU64::new(0),
            draw_failures: AtomicU64::new(0),
            error: AtomicI32::new(ERROR_NONE),
            hwnd: AtomicIsize::new(0),
            wait_lock: Mutex::new(()),
            wait_cv: Condvar::new(),
        }
    }

    fn now_ns(&self) -> u64 {
        self.start.elapsed().as_nanos().min(u64::MAX as u128) as u64
    }

    fn finish(&self) {
        self.alive.store(false, Ordering::Release);
        self.finished.store(true, Ordering::Release);
        let _guard = self.wait_lock.lock();
        self.wait_cv.notify_all();
    }

    fn wait_finished(&self, timeout_ms: u32) -> bool {
        let Ok(guard) = self.wait_lock.lock() else {
            return false;
        };
        if self.finished.load(Ordering::Acquire) {
            return true;
        }
        let timeout = Duration::from_millis(timeout_ms as u64);
        let Ok((guard, _)) = self
            .wait_cv
            .wait_timeout_while(guard, timeout, |_| {
                !self.finished.load(Ordering::Acquire)
            })
        else {
            return self.finished.load(Ordering::Acquire);
        };
        drop(guard);
        self.finished.load(Ordering::Acquire)
    }
}

/// 一个周期的相位采样表：每项为 `[头部角度(0..360), 扫角(0..360)]`。
#[derive(Debug)]
struct PhaseSpec {
    samples: Vec<[f32; 2]>,
    cycle_ms: f32,
}

static RINGS: LazyLock<Mutex<HashMap<u64, Arc<RingControl>>>> =
    LazyLock::new(|| Mutex::new(HashMap::new()));
static NEXT_HANDLE: AtomicU64 = AtomicU64::new(1);

fn find_ring(handle: u64) -> Option<Arc<RingControl>> {
    let map = RINGS.lock().ok()?;
    map.get(&handle).cloned()
}

/// 圆环在窗口内占用的像素布局。
#[derive(Clone, Copy, Debug, PartialEq)]
struct RingLayout {
    side: i32,
    stroke_px: f32,
    ellipse_x: f32,
    ellipse_y: f32,
    ellipse_diameter: f32,
}

fn layout_for(diameter_dip: f32, stroke_dip: f32, scale: f32) -> RingLayout {
    let scale = scale.max(0.5);
    let diameter_px = (diameter_dip * scale).max(2.0);
    let stroke_px = (stroke_dip * scale).clamp(1.0, diameter_px * 0.5);
    let margin = (stroke_px * 0.5).ceil() + 3.0;
    let side = (diameter_px + margin * 2.0).ceil().max(8.0) as i32;
    let ellipse_diameter = (diameter_px - stroke_px).max(1.0);
    let ellipse_x = (side as f32 - ellipse_diameter) * 0.5;
    RingLayout {
        side,
        stroke_px,
        ellipse_x,
        ellipse_y: ellipse_x,
        ellipse_diameter,
    }
}

/// 从采样表按真实经过时间插值出 `(头部角度, 扫角)`。
fn sweep_state(spec: &PhaseSpec, elapsed_ms: f64) -> (f64, f64) {
    let count = spec.samples.len();
    debug_assert!(count >= 2);
    let phase = (elapsed_ms / spec.cycle_ms as f64).rem_euclid(1.0);
    let position = phase * count as f64;
    let index = (position.floor() as usize) % count;
    let t = (position - position.floor()) as f32;
    let current = spec.samples[index];
    let next = spec.samples[(index + 1) % count];
    let mut head_delta = next[0] - current[0];
    if head_delta > 180.0 {
        head_delta -= 360.0;
    } else if head_delta < -180.0 {
        head_delta += 360.0;
    }
    let head = (current[0] + head_delta * t).rem_euclid(360.0) as f64;
    let sweep = (current[1] + (next[1] - current[1]) * t).clamp(0.0, 360.0) as f64;
    (head, sweep)
}

fn argb(color_rgb: u32, alpha: f32) -> u32 {
    let a = (alpha.clamp(0.0, 1.0) * 255.0).round() as u32;
    (a << 24) | (color_rgb & 0x00FF_FFFF)
}

struct GdiplusGuard {
    token: usize,
}

impl Drop for GdiplusGuard {
    fn drop(&mut self) {
        unsafe {
            GdiplusShutdown(self.token);
        }
    }
}

struct Renderer {
    mem_dc: HDC,
    dib: HBITMAP,
    old_bitmap: HGDIOBJ,
    bits: *mut c_void,
    bitmap: *mut GpBitmap,
    graphics: *mut GpGraphics,
}

impl Renderer {
    unsafe fn new(side: i32) -> Option<Self> {
        let mem_dc = CreateCompatibleDC(ptr::null_mut());
        if mem_dc.is_null() {
            return None;
        }

        let mut info: BITMAPINFO = std::mem::zeroed();
        info.bmiHeader = BITMAPINFOHEADER {
            biSize: size_of::<BITMAPINFOHEADER>() as u32,
            biWidth: side,
            biHeight: -side,
            biPlanes: 1,
            biBitCount: 32,
            biCompression: 0,
            biSizeImage: 0,
            biXPelsPerMeter: 0,
            biYPelsPerMeter: 0,
            biClrUsed: 0,
            biClrImportant: 0,
        };

        let mut bits: *mut c_void = ptr::null_mut();
        let dib = CreateDIBSection(mem_dc, &info, DIB_RGB_COLORS, &mut bits, ptr::null_mut(), 0);
        if dib.is_null() || bits.is_null() {
            if !dib.is_null() {
                DeleteObject(dib);
            }
            DeleteDC(mem_dc);
            return None;
        }

        let old_bitmap = SelectObject(mem_dc, dib);
        if old_bitmap.is_null() {
            DeleteObject(dib);
            DeleteDC(mem_dc);
            return None;
        }

        let mut bitmap: *mut GpBitmap = ptr::null_mut();
        let status = GdipCreateBitmapFromScan0(
            side,
            side,
            side * 4,
            PIXEL_FORMAT_32BPP_PARGB,
            bits as *const u8,
            &mut bitmap,
        );
        if status != 0 || bitmap.is_null() {
            SelectObject(mem_dc, old_bitmap);
            DeleteObject(dib);
            DeleteDC(mem_dc);
            return None;
        }

        let mut graphics: *mut GpGraphics = ptr::null_mut();
        let status = GdipGetImageGraphicsContext(bitmap as *mut GpImage, &mut graphics);
        if status != 0 || graphics.is_null() {
            GdipDisposeImage(bitmap as *mut GpImage);
            SelectObject(mem_dc, old_bitmap);
            DeleteObject(dib);
            DeleteDC(mem_dc);
            return None;
        }

        GdipSetSmoothingMode(graphics, SmoothingModeAntiAlias);
        GdipSetPixelOffsetMode(graphics, PixelOffsetModeHighQuality);

        Some(Self {
            mem_dc,
            dib,
            old_bitmap,
            bits,
            bitmap,
            graphics,
        })
    }

    unsafe fn draw(
        &mut self,
        layout: &RingLayout,
        spec: &PhaseSpec,
        elapsed_ms: f64,
        color_rgb: u32,
        alpha: f32,
    ) -> bool {
        if GdipGraphicsClear(self.graphics, 0) != 0 {
            return false;
        }

        let (head_deg, sweep_deg) = sweep_state(spec, elapsed_ms);
        let mut pen: *mut GpPen = ptr::null_mut();
        if GdipCreatePen1(
            argb(color_rgb, alpha),
            layout.stroke_px,
            UnitPixel,
            &mut pen,
        ) != 0
            || pen.is_null()
        {
            return false;
        }

        GdipSetPenStartCap(pen, LineCapRound);
        GdipSetPenEndCap(pen, LineCapRound);
        // Qt 的角度逆时针为正，GDI+ 顺时针为正，故取负。
        let status = GdipDrawArc(
            self.graphics,
            pen,
            layout.ellipse_x,
            layout.ellipse_y,
            layout.ellipse_diameter,
            layout.ellipse_diameter,
            -(head_deg as f32),
            -(sweep_deg as f32),
        );
        GdipDeletePen(pen);
        if status != 0 {
            return false;
        }
        GdipFlush(self.graphics, FlushIntentionSync);
        true
    }
}

impl Drop for Renderer {
    fn drop(&mut self) {
        unsafe {
            if !self.graphics.is_null() {
                GdipDeleteGraphics(self.graphics);
            }
            if !self.bitmap.is_null() {
                GdipDisposeImage(self.bitmap as *mut GpImage);
            }
            if !self.old_bitmap.is_null() {
                SelectObject(self.mem_dc, self.old_bitmap);
            }
            if !self.dib.is_null() {
                DeleteObject(self.dib);
            }
            if !self.mem_dc.is_null() {
                DeleteDC(self.mem_dc);
            }
            let _ = self.bits;
        }
    }
}

fn class_name() -> Vec<u16> {
    "SpkLoadingRing".encode_utf16().chain(Some(0)).collect()
}

unsafe extern "system" fn ring_wndproc(
    hwnd: HWND,
    msg: u32,
    wparam: WPARAM,
    lparam: LPARAM,
) -> LRESULT {
    match msg {
        // 分层窗口内容完全由 UpdateLayeredWindow 更新，不参与 GDI 擦除。
        WM_ERASEBKGND => 1,
        _ => DefWindowProcW(hwnd, msg, wparam, lparam),
    }
}

unsafe fn register_window_class(hinstance: windows_sys::Win32::Foundation::HINSTANCE) -> bool {
    let name = class_name();
    let mut class: WNDCLASSEXW = std::mem::zeroed();
    class.cbSize = size_of::<WNDCLASSEXW>() as u32;
    class.lpfnWndProc = Some(ring_wndproc);
    class.hInstance = hinstance;
    class.lpszClassName = name.as_ptr();
    if RegisterClassExW(&class) != 0 {
        return true;
    }
    GetLastError() == ERROR_CLASS_ALREADY_EXISTS
}

unsafe fn create_ring_window(owner: HWND, hinstance: windows_sys::Win32::Foundation::HINSTANCE) -> HWND {
    let name = class_name();
    CreateWindowExW(
        WS_EX_LAYERED | WS_EX_TRANSPARENT | WS_EX_NOACTIVATE | WS_EX_TOOLWINDOW,
        name.as_ptr(),
        ptr::null(),
        WS_POPUP,
        0,
        0,
        1,
        1,
        owner,
        ptr::null_mut(),
        hinstance,
        ptr::null(),
    )
}

fn dpi_for_window(owner: HWND) -> u32 {
    unsafe {
        let hdc = GetDC(owner);
        if hdc.is_null() {
            return 96;
        }
        let dpi = GetDeviceCaps(hdc, LOGPIXELSX as i32);
        ReleaseDC(owner, hdc);
        if dpi <= 0 {
            96
        } else {
            dpi as u32
        }
    }
}

fn pump_messages() {
    unsafe {
        let mut msg: MSG = std::mem::zeroed();
        while PeekMessageW(&mut msg, ptr::null_mut(), 0, 0, PM_REMOVE) != 0 {
            TranslateMessage(&msg);
            DispatchMessageW(&msg);
        }
    }
}

fn wait_for_composition() {
    let hr = unsafe { DwmFlush() };
    if hr < 0 {
        // DWM 不可用/组合关闭时退化为固定节拍，避免空转。
        thread::sleep(Duration::from_millis(8));
    }
}

fn run_ring(
    control: Arc<RingControl>,
    owner: HWND,
    diameter_dip: f32,
    stroke_dip: f32,
    spec: Arc<PhaseSpec>,
) {
    let mut token = 0usize;
    let mut input: GdiplusStartupInput = unsafe { std::mem::zeroed() };
    input.GdiplusVersion = 1;
    let startup = unsafe { GdiplusStartup(&mut token, &input, ptr::null_mut()) };
    if startup != 0 {
        control.error.store(ERROR_GDIPLUS, Ordering::Release);
        return;
    }
    let _gdip = GdiplusGuard { token };

    let hinstance = unsafe { GetModuleHandleW(ptr::null()) };
    if hinstance.is_null() {
        control.error.store(ERROR_COM, Ordering::Release);
        return;
    }
    if !unsafe { register_window_class(hinstance) } {
        control.error.store(ERROR_WINDOW_CLASS, Ordering::Release);
        return;
    }
    let hwnd = unsafe { create_ring_window(owner, hinstance) };
    if hwnd.is_null() {
        control.error.store(ERROR_WINDOW_CREATE, Ordering::Release);
        return;
    }
    control.hwnd.store(hwnd as isize, Ordering::Release);

    let mut renderer: Option<Renderer> = None;
    let mut shown = false;
    let mut last_side = 0i32;

    while !control.stop.load(Ordering::Acquire) {
        pump_messages();
        if unsafe { IsWindow(owner) } == 0 {
            control.error.store(ERROR_OWNER_LOST, Ordering::Release);
            break;
        }
        if unsafe { IsWindow(hwnd) } == 0 {
            control.error.store(ERROR_WINDOW_CREATE, Ordering::Release);
            break;
        }

        let visible =
            unsafe { IsWindowVisible(owner) != 0 && IsIconic(owner) == 0 };
        if !visible {
            if shown {
                unsafe {
                    ShowWindow(hwnd, SW_HIDE);
                }
                shown = false;
            }
            thread::sleep(Duration::from_millis(8));
            continue;
        }

        let now_ns = control.now_ns();
        let fade_start = control.fade_start_ns.load(Ordering::Acquire);
        let mut alpha = 1.0f32;
        if fade_start != FADE_NONE {
            let ms = control.fade_ms.load(Ordering::Acquire) as f64;
            if ms <= 0.0 {
                break;
            }
            let elapsed_ms = now_ns.saturating_sub(fade_start) as f64 / 1_000_000.0;
            if elapsed_ms >= ms {
                break;
            }
            alpha = (1.0 - elapsed_ms / ms).clamp(0.0, 1.0) as f32;
        }

        let scale = dpi_for_window(owner) as f32 / 96.0;
        let layout = layout_for(diameter_dip, stroke_dip, scale);
        if renderer.is_none() || last_side != layout.side {
            let Some(new_renderer) = (unsafe { Renderer::new(layout.side) }) else {
                control.error.store(ERROR_RENDERER, Ordering::Release);
                break;
            };
            renderer = Some(new_renderer);
            last_side = layout.side;
        }
        let Some(active_renderer) = renderer.as_mut() else {
            control.error.store(ERROR_RENDERER, Ordering::Release);
            break;
        };

        let mut client: RECT = unsafe { std::mem::zeroed() };
        if unsafe { GetClientRect(owner, &mut client) } == 0 {
            control.error.store(ERROR_OWNER_LOST, Ordering::Release);
            break;
        }
        let mut center = POINT {
            x: (client.left + client.right) / 2,
            y: (client.top + client.bottom) / 2,
        };
        if unsafe { ClientToScreen(owner, &mut center) } == 0 {
            control.error.store(ERROR_OWNER_LOST, Ordering::Release);
            break;
        }
        let top_left = POINT {
            x: center.x - layout.side / 2,
            y: center.y - layout.side / 2,
        };

        let color_rgb = control.color_rgb.load(Ordering::Acquire);
        let elapsed_ms = now_ns as f64 / 1_000_000.0;
        let drew = unsafe {
            active_renderer.draw(&layout, &spec, elapsed_ms, color_rgb, alpha)
        };
        if !drew {
            control
                .draw_failures
                .fetch_add(1, Ordering::Relaxed);
            control.error.store(ERROR_RENDER_FAILED, Ordering::Release);
            if !shown && control.draw_failures.load(Ordering::Relaxed) >= 3 {
                break;
            }
        } else {
            let size = SIZE {
                cx: layout.side,
                cy: layout.side,
            };
            let source = POINT { x: 0, y: 0 };
            let blend = BLENDFUNCTION {
                BlendOp: AC_SRC_OVER as u8,
                BlendFlags: 0,
                SourceConstantAlpha: 255,
                AlphaFormat: AC_SRC_ALPHA as u8,
            };
            let updated = unsafe {
                UpdateLayeredWindow(
                    hwnd,
                    ptr::null_mut(),
                    &top_left,
                    &size,
                    active_renderer.mem_dc,
                    &source,
                    0,
                    &blend,
                    ULW_ALPHA,
                )
            };
            if updated == 0 {
                control
                    .draw_failures
                    .fetch_add(1, Ordering::Relaxed);
                control.error.store(ERROR_RENDER_FAILED, Ordering::Release);
                if !shown && control.draw_failures.load(Ordering::Relaxed) >= 3 {
                    break;
                }
            } else {
                let frame_ns = control.now_ns();
                let previous = control.last_frame_ns.swap(frame_ns, Ordering::AcqRel);
                if previous != 0 {
                    control
                        .max_gap_ns
                        .fetch_max(frame_ns.saturating_sub(previous), Ordering::Relaxed);
                }
                control.frames.fetch_add(1, Ordering::Relaxed);
                if !shown {
                    unsafe {
                        ShowWindow(hwnd, SW_SHOWNOACTIVATE);
                    }
                    shown = true;
                    control.alive.store(true, Ordering::Release);
                }
                control.error.store(ERROR_NONE, Ordering::Release);
            }
        }

        wait_for_composition();
    }

    if shown {
        unsafe {
            ShowWindow(hwnd, SW_HIDE);
        }
    }
    drop(renderer);
    if unsafe { IsWindow(hwnd) } != 0 {
        unsafe {
            DestroyWindow(hwnd);
        }
    }
    control.hwnd.store(0, Ordering::Release);
}

/// 创建一个原生加载圆环。
///
/// `owner` 为主窗口原生 HWND；`diameter_dip`/`stroke_dip` 为 96 DPI 下的逻辑尺寸；
/// `color_rgb` 为 `0xRRGGBB`。成功返回非 0 句柄（线程可能仍在初始化），失败返回 0。
#[no_mangle]
pub extern "C" fn spk_loading_ring_create(
    owner: *mut c_void,
    diameter_dip: f32,
    stroke_dip: f32,
    color_rgb: u32,
    samples: *const f32,
    sample_count: u32,
    cycle_ms: f32,
) -> u64 {
    let result = catch_unwind(AssertUnwindSafe(|| {
        if owner.is_null() {
            return 0u64;
        }
        if !diameter_dip.is_finite()
            || !stroke_dip.is_finite()
            || !(8.0..=256.0).contains(&diameter_dip)
            || !(1.0..=32.0).contains(&stroke_dip)
            || stroke_dip * 2.0 >= diameter_dip
            || samples.is_null()
            || !(2..=MAX_SAMPLES).contains(&sample_count)
            || !cycle_ms.is_finite()
            || !(100.0..=10_000.0).contains(&cycle_ms)
        {
            return 0u64;
        }

        let raw = unsafe { slice::from_raw_parts(samples, sample_count as usize * 2) };
        let mut prepared = Vec::with_capacity(sample_count as usize);
        for pair in raw.chunks_exact(2) {
            if !pair[0].is_finite() || !pair[1].is_finite() {
                return 0u64;
            }
            if !(0.0..=360.0).contains(&pair[0]) || !(0.0..=360.0).contains(&pair[1]) {
                return 0u64;
            }
            prepared.push([pair[0], pair[1]]);
        }
        let spec = Arc::new(PhaseSpec {
            samples: prepared,
            cycle_ms,
        });

        let control = Arc::new(RingControl::new(color_rgb));
        let handle = NEXT_HANDLE.fetch_add(1, Ordering::Relaxed);
        if handle == 0 || handle == u64::MAX {
            return 0u64;
        }

        {
            let Ok(mut map) = RINGS.lock() else {
                return 0u64;
            };
            map.insert(handle, Arc::clone(&control));
        }

        let worker = Arc::clone(&control);
        let owner_raw = owner as isize;
        let spawned = thread::Builder::new()
            .name("spk-loading-ring".to_string())
            .spawn(move || {
                let run = catch_unwind(AssertUnwindSafe(|| {
                    run_ring(
                        worker.clone(),
                        owner_raw as HWND,
                        diameter_dip,
                        stroke_dip,
                        spec,
                    );
                }));
                if run.is_err() {
                    worker.error.store(ERROR_PANIC, Ordering::Release);
                }
                worker.finish();
            });

        if spawned.is_err() {
            control.error.store(ERROR_THREAD, Ordering::Release);
            control.finish();
            if let Ok(mut map) = RINGS.lock() {
                map.remove(&handle);
            }
            return 0u64;
        }

        handle
    }));
    result.unwrap_or(0)
}

/// 更新圆环颜色（`0xRRGGBB`）。句柄不存在返回 `STATUS_NOT_FOUND`。
#[no_mangle]
pub extern "C" fn spk_loading_ring_set_color(handle: u64, color_rgb: u32) -> i32 {
    catch_unwind(|| {
        let Some(control) = find_ring(handle) else {
            return STATUS_NOT_FOUND;
        };
        control
            .color_rgb
            .store(color_rgb & 0x00FF_FFFF, Ordering::Release);
        STATUS_OK
    })
    .unwrap_or(STATUS_INTERNAL)
}

/// 请求在 `duration_ms` 内淡出；线程完成后自行销毁窗口。重复调用只接受第一次。
#[no_mangle]
pub extern "C" fn spk_loading_ring_fade_out(handle: u64, duration_ms: u32) -> i32 {
    catch_unwind(|| {
        let Some(control) = find_ring(handle) else {
            return STATUS_NOT_FOUND;
        };
        // 先写 fade_ms（Release）再原子发布 fade_start_ns（AcqRel），
        // 避免渲染线程读到 fade_start_ns != FADE_NONE 时看到未写入的 fade_ms == 0 而瞬间退出。
        if control.fade_start_ns.load(Ordering::Acquire) == FADE_NONE {
            control.fade_ms.store(duration_ms as u64, Ordering::Release);
            let now_ns = control.now_ns();
            let _ = control.fade_start_ns.compare_exchange(
                FADE_NONE,
                now_ns,
                Ordering::AcqRel,
                Ordering::Acquire,
            );
        }
        STATUS_OK
    })
    .unwrap_or(STATUS_INTERNAL)
}

/// 立即请求停止（不等待线程结束）。
#[no_mangle]
pub extern "C" fn spk_loading_ring_stop(handle: u64) -> i32 {
    catch_unwind(|| {
        let Some(control) = find_ring(handle) else {
            return STATUS_NOT_FOUND;
        };
        control.stop.store(true, Ordering::Release);
        STATUS_OK
    })
    .unwrap_or(STATUS_INTERNAL)
}

/// 释放句柄：从注册表移除并请求线程停止。线程自身持有的 `Arc` 会负责收尾。
#[no_mangle]
pub extern "C" fn spk_loading_ring_free(handle: u64) -> i32 {
    catch_unwind(|| {
        let Ok(mut map) = RINGS.lock() else {
            return STATUS_INTERNAL;
        };
        let Some(control) = map.remove(&handle) else {
            return STATUS_NOT_FOUND;
        };
        control.stop.store(true, Ordering::Release);
        STATUS_OK
    })
    .unwrap_or(STATUS_INTERNAL)
}

/// 是否已有至少一帧成功显示且线程尚未结束。
#[no_mangle]
pub extern "C" fn spk_loading_ring_is_alive(handle: u64) -> i32 {
    catch_unwind(|| {
        let Some(control) = find_ring(handle) else {
            return 0;
        };
        if control.alive.load(Ordering::Acquire)
            && !control.finished.load(Ordering::Acquire)
        {
            1
        } else {
            0
        }
    })
    .unwrap_or(0)
}

/// 等待线程结束，用于关闭流程与测试。返回 1 表示已结束，0 表示超时/未知。
#[no_mangle]
pub extern "C" fn spk_loading_ring_wait(handle: u64, timeout_ms: u32) -> i32 {
    catch_unwind(|| {
        let Some(control) = find_ring(handle) else {
            return 0;
        };
        if control.wait_finished(timeout_ms) {
            1
        } else {
            0
        }
    })
    .unwrap_or(0)
}

/// 诊断统计 JSON；调用方经 `spk_free_message` 释放。
#[no_mangle]
pub extern "C" fn spk_loading_ring_stats(handle: u64) -> *mut c_char {
    let payload = catch_unwind(|| {
        let Some(control) = find_ring(handle) else {
            return None;
        };
        let error = match control.error.load(Ordering::Acquire) {
            ERROR_NONE => "none",
            ERROR_COM => "com",
            ERROR_GDIPLUS => "gdiplus",
            ERROR_WINDOW_CLASS => "window_class",
            ERROR_WINDOW_CREATE => "window",
            ERROR_RENDERER => "renderer",
            ERROR_RENDER_FAILED => "render_failed",
            ERROR_OWNER_LOST => "owner_lost",
            ERROR_THREAD => "thread",
            ERROR_PANIC => "panic",
            _ => "unknown",
        };
        let stats = serde_json::json!({
            "handle": handle,
            "alive": control.alive.load(Ordering::Acquire) && !control.finished.load(Ordering::Acquire),
            "finished": control.finished.load(Ordering::Acquire),
            "frames": control.frames.load(Ordering::Relaxed),
            "max_gap_ns": control.max_gap_ns.load(Ordering::Relaxed),
            "last_frame_ns": control.last_frame_ns.load(Ordering::Acquire),
            "draw_failures": control.draw_failures.load(Ordering::Relaxed),
            "error": error,
            "fade_ms": control.fade_ms.load(Ordering::Acquire),
        });
        Some(stats.to_string())
    });

    match payload {
        Ok(Some(text)) => alloc_json_message(&text),
        _ => ptr::null_mut(),
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn table(values: &[[f32; 2]]) -> PhaseSpec {
        PhaseSpec {
            samples: values.to_vec(),
            cycle_ms: 1000.0,
        }
    }

    #[test]
    fn table_interpolates_inside_a_sample() {
        let spec = table(&[[0.0, 40.0], [90.0, 200.0]]);
        let (head, sweep) = sweep_state(&spec, 250.0);
        assert!((head - 45.0).abs() < 0.01);
        assert!((sweep - 120.0).abs() < 0.01);
    }

    #[test]
    fn table_wraps_across_angle_and_cycle_boundaries() {
        let spec = table(&[[350.0, 40.0], [10.0, 60.0]]);
        let (head, sweep) = sweep_state(&spec, 250.0);
        assert!((head - 0.0).abs() < 0.01 || (head - 360.0).abs() < 0.01);
        assert!((sweep - 50.0).abs() < 0.01);
        let (head_start, sweep_start) = sweep_state(&spec, 0.0);
        let (head_end, sweep_end) = sweep_state(&spec, 1000.0);
        assert!((head_start - head_end).abs() < 0.01 || (head_start - head_end).abs() > 359.9);
        assert!((sweep_start - sweep_end).abs() < 0.01);
    }

    #[test]
    fn layout_scales_with_dpi_and_is_centered() {
        let at_100 = layout_for(32.0, 3.0, 1.0);
        let at_150 = layout_for(32.0, 3.0, 1.5);
        assert!(at_150.side > at_100.side);
        assert!((at_100.ellipse_x * 2.0 + at_100.ellipse_diameter - at_100.side as f32).abs() < 0.01);
        assert!((at_150.ellipse_x * 2.0 + at_150.ellipse_diameter - at_150.side as f32).abs() < 0.01);
    }

    #[test]
    fn alpha_is_premultiplied_color_is_preserved() {
        assert_eq!(argb(0x12_3456, 1.0), 0xFF12_3456);
        assert_eq!(argb(0x12_3456, 0.0), 0x0012_3456);
        assert_eq!(argb(0xFF12_3456, 1.0), 0xFF12_3456);
    }

    #[test]
    fn finish_wakes_waiting_thread() {
        let control = Arc::new(RingControl::new(0x12_3456));
        let waiter = Arc::clone(&control);
        let join = thread::spawn(move || waiter.wait_finished(1000));
        thread::sleep(Duration::from_millis(10));
        control.finish();
        assert!(join.join().unwrap_or(false));
        assert!(control.finished.load(Ordering::Acquire));
        assert!(!control.alive.load(Ordering::Acquire));
    }

    #[test]
    fn wait_times_out_until_finish() {
        let control = RingControl::new(0);
        assert!(!control.wait_finished(10));
        control.finish();
        assert!(control.wait_finished(10));
    }
}
