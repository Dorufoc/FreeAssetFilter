"""Video player layout embedding MPV + StyledPlayerBar controls.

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
"""
# allow: SIZE_OK — single UI layout integrating MPV video embedding,
# audio-mode fluid background + music info panel, control-bar signal wiring
# and standalone demo entry as required by the music-previewer-layout plan.

import os
import sys
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

# 短路径导入（components.* / theme.*）的 sys.path 引导。
# 由 sopeek.ui 包统一注入（见 sopeek/ui/__init__.py），此处不再重复计算目录层级。
from sopeek import ui as _sopeek_ui_pkg  # noqa: F401  (副作用：注入 sopeek/ui 到 sys.path)

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QLabel, QApplication,
    QStackedLayout, QPushButton, QGridLayout,
)
from PySide6.QtCore import QEvent, QObject, QRunnable, Qt, QTimer, Signal

from sopeek.core import pools as thread_pools
from PySide6.QtGui import QFont, QImage, QPixmap, QColor

from theme import tm
from components.styled_button import StyledButton
from components.styled_player_bar import StyledPlayerBar
from components.styled_fluid_background import (
    StyledFluidBackground,
    prewarm_top_level_rhi,
)
from components.styled_aurora_background import StyledAuroraBackground
from components.styled_cover_background import StyledCoverBackground
from components.styled_loading import StyledLoading
from components.styled_music_info_panel import StyledMusicInfoPanel
from layout.preview.fullscreen_host import PreviewFullscreenHost
from layout.preview.preview_toolbar import PreviewToolbarFrame
from sopeek._paths import icons_dir
from sopeek.core.managers.mpv_manager import MPVManager, MPVState

#: 保存真实 MPVManager 类引用，避免单测 monkeypatch ``vpl.MPVManager`` 为工厂函数后 ``isinstance`` 失效。
_REAL_MPV_MANAGER_CLASS = MPVManager
from sopeek.core.native.bridges.mpv_player_core import MpvEndFileReason
from sopeek.core.managers.heartbeat_manager import HeartbeatManager
from sopeek.core.preview.cover_palette_extractor import (
    extract_cover_palette,
    extract_palette_from_qimage,
)
from sopeek.services.media_metadata_service import MediaMetadataService
from sopeek.utils.app_logger import info, debug, warning, error
from sopeek.ui.theme.app_stylesheet import register_widget_qss

# 独立入口与文件对话框使用的扩展名白名单。
# 列表保留友好的显示顺序；集合用于快速查找。
_AUDIO_FILTER_ORDER = [".mp3", ".wav", ".flac", ".ogg", ".m4a", ".aac", ".wma", ".opus", ".aiff"]
_VIDEO_FILTER_ORDER = [".mp4", ".avi", ".mkv", ".mov", ".wmv", ".flv", ".webm", ".mpg", ".mpeg"]

AUDIO_EXTENSIONS = set(_AUDIO_FILTER_ORDER)
VIDEO_EXTENSIONS = set(_VIDEO_FILTER_ORDER)
SUPPORTED_MEDIA_EXTENSIONS = AUDIO_EXTENSIONS | VIDEO_EXTENSIONS

# ``_on_browse_file`` 的文件选择过滤器（音频 + 视频）
_PLAYABLE_SUFFIXES = " ".join(f"*{ext}" for ext in _AUDIO_FILTER_ORDER + _VIDEO_FILTER_ORDER)
PLAYABLE_FILE_FILTER = f"播放文件 ({_PLAYABLE_SUFFIXES});;所有文件 (*.*)"


def _is_audio_file(file_path: str) -> bool:
    """Infer audio mode from the file extension (case-insensitive).

    Args:
        file_path: Path to the candidate file.

    Returns:
        ``True`` when the suffix belongs to :data:`AUDIO_EXTENSIONS`.
    """
    return Path(file_path).suffix.lower() in AUDIO_EXTENSIONS


def _is_supported_media_file(file_path: str) -> bool:
    """Return ``True`` for any audio or video extension known to the layout.

    Args:
        file_path: Path to the candidate file.

    Returns:
        ``True`` when the suffix belongs to :data:`SUPPORTED_MEDIA_EXTENSIONS`.
    """
    return Path(file_path).suffix.lower() in SUPPORTED_MEDIA_EXTENSIONS


class _AudioMetadataSignals(QObject):
    """音频元数据采集完成信号中转（task 持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(int, object)  # (token, result)


class _AudioMetadataTask(QRunnable):
    """音频元数据 + 封面解码/调色板后台池任务（todo-30，沿 file_info_panel worker 模式）。

    ``run()`` 在 ``thread_pools.pool("interactive")`` 的池线程执行：单次
    ``MediaMetadataService.extract_audio_metadata`` 读取标签/封面/编码参数，
    并在 worker 内一次性解码封面 ``QImage``（同时完成 OKLab 调色板提取与
    768px 展示尺寸限幅），主线程只需轻量 ``QPixmap.fromImage``，彻底避免
    高分辨率内嵌封面在切歌瞬间阻塞 UI 线程导致掉帧。
    """

    #: 后台预缩放封面的最长边像素上限（覆盖 200% DPI 下的大封面而不卡主线程）。
    _MAX_COVER_EDGE_PX: int = 768

    def __init__(
        self,
        file_path: str,
        token: int,
        *,
        animate: bool = False,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._file_path = file_path
        self._token = token
        self._animate = bool(animate)
        self._signals = _AudioMetadataSignals()

    @property
    def done(self):
        """采集完成信号 ``(token, result)``（经中转对象）。"""
        return self._signals.done

    def start(self) -> None:
        """投递到全局线程池执行（替代旧 QThread.start()）。"""
        thread_pools.pool("interactive").start(self)

    def run(self) -> None:
        metadata_service = MediaMetadataService()
        metadata_service.initialize()
        try:
            meta: Optional[Dict[str, Any]] = metadata_service.extract_audio_metadata(
                self._file_path
            )
        except Exception:  # noqa: BLE001 — 外部库/损坏文件任意异常，回退空 schema
            meta = None
        finally:
            try:
                metadata_service.dispose()
            except Exception:  # noqa: BLE001
                pass

        if meta is None:
            meta = {}

        cover_data: Optional[bytes] = meta.get("cover_data")
        cover_image: Optional[QImage] = None
        palette: list = []
        if cover_data:
            decoded = QImage.fromData(cover_data)
            if not decoded.isNull():
                # 单次解码同时完成调色板提取与展示封面限幅，零重复解码、零主线程卡顿
                palette = extract_palette_from_qimage(decoded)
                max_edge = self._MAX_COVER_EDGE_PX
                if decoded.width() > max_edge or decoded.height() > max_edge:
                    cover_image = decoded.scaled(
                        max_edge,
                        max_edge,
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                else:
                    cover_image = decoded

        raw_title = str(meta.get("title", "") or "").strip()
        if not raw_title and self._file_path:
            raw_title = Path(self._file_path).stem

        result: Dict[str, Any] = {
            "title": raw_title,
            "artist": meta.get("artist", ""),
            "album": meta.get("album", ""),
            "cover_data": cover_data,
            "cover_image": cover_image,
            "palette": palette,
            "animate": self._animate,
        }
        self._signals.done.emit(self._token, result)


class _MediaLoadSignals(QObject):
    """媒体加载完成信号中转（任务持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(int, bool, str)  # (token, ok, error_message)


class _MediaLoadTask(QRunnable):
    """后台加载并起播媒体文件（阻塞的 MPVManager 调用移出 UI 线程）。

    ``MPVManager.load_file`` / ``play`` 内部等待操作队列 future（最长
    30s/5s）；在 UI 线程调用会在慢盘/队列繁忙时冻结界面。本任务在池线程
    执行这两个调用，结果经 ``done`` 信号回主线程。``cancel_event`` 用于
    快速切换文件时阻止尚未执行的 load/play。
    """

    def __init__(
        self,
        mpv_manager: Any,
        file_path: str,
        is_audio: bool,
        component_id: str,
        token: int,
        *,
        auto_play: bool = True,
        wait_for_stop: Optional["_ManagerStopTask"] = None,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._mpv_manager = mpv_manager
        self._file_path = file_path
        self._is_audio = is_audio
        self._component_id = component_id
        self._token = token
        self._auto_play = bool(auto_play)
        self._wait_for_stop = wait_for_stop
        self._cancel_event = threading.Event()
        self._signals = _MediaLoadSignals()

    @property
    def done(self):
        """加载完成信号 ``(token, ok, error)``。"""
        return self._signals.done

    def request_cancel(self) -> None:
        """请求取消：阻止尚未执行的 load/play。"""
        self._cancel_event.set()

    def start(self) -> None:
        """投递到全局线程池执行。"""
        thread_pools.pool("interactive").start(self)

    def run(self) -> None:
        """加载并按需起播；异常统一转成 ``done(False, error)``。"""
        if self._cancel_event.is_set():
            return
        if self._wait_for_stop is not None:
            self._wait_for_stop.wait_if_started(timeout=1.0)
        if self._cancel_event.is_set():
            return
        ok = False
        message = ""
        try:
            ok = bool(
                self._mpv_manager.load_file(
                    self._file_path,
                    is_audio=self._is_audio,
                    component_id=self._component_id,
                )
            )
            if ok and not self._cancel_event.is_set():
                if self._auto_play:
                    self._mpv_manager.play(component_id=self._component_id)
                else:
                    self._mpv_manager.pause(component_id=self._component_id)
        except Exception as exc:  # noqa: BLE001 — mpv/驱动任意异常不崩溃
            ok = False
            message = str(exc)
        if not self._cancel_event.is_set():
            self._signals.done.emit(self._token, ok, message)


class _SpectrumPrepareSignals(QObject):
    """频谱预生成完成信号中转（task 持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(int, object)  # (token, SpectrumResult)


class _SpectrumPrepareTask(QRunnable):
    """音乐频谱预生成/缓存读取后台池任务。

    ``run()`` 在低优先级单并发 ``background`` 池执行：首次播放时解码并生成
    全曲频谱并落盘，后续播放直接命中缓存（``mmap``）。不占用交互池
    （``interactive``），避免切歌/起播与封面元数据被重型离线解码饿死。
    """

    def __init__(self, file_path: str, token: int) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._file_path = file_path
        self._token = token
        self._cancel_event = threading.Event()
        self._signals = _SpectrumPrepareSignals()

    @property
    def done(self):
        """完成信号 ``(token, result)``（经中转对象）。"""
        return self._signals.done

    def request_cancel(self) -> None:
        """请求取消：生成循环会在下一个检查点中止。"""
        self._cancel_event.set()

    def start(self) -> None:
        """投递到低优先级 ``background`` 池执行（避免抢占起播与元数据线程）。"""
        thread_pools.start(self, pool_name="background", priority=-1)

    def run(self) -> None:
        """生成或读取频谱；任何异常都降级为 ``ok=False`` 结果。"""
        from sopeek.services.music_spectrum_service import MusicSpectrumService

        service = MusicSpectrumService()
        service.initialize()
        try:
            result = service.prepare(self._file_path, cancel_event=self._cancel_event)
        except Exception as exc:  # noqa: BLE001 — 频谱失败绝不影响播放
            from sopeek.services.music_spectrum_service import SpectrumResult

            warning(f"[spectrum] 频谱任务异常，已降级：{type(exc).__name__}: {exc}")
            result = SpectrumResult(ok=False, error=f"频谱任务异常：{exc}")
        finally:
            try:
                service.dispose()
            except Exception:  # noqa: BLE001
                pass

        if not self._cancel_event.is_set():
            self._signals.done.emit(self._token, result)


class _ManagerStopTask(QRunnable):
    """后台停止播放并注销组件（避免 UI 线程等待 MPV 操作 future）。"""

    def __init__(
        self,
        mpv_manager: Any,
        component_id: str,
        unregister: bool = False,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._mpv_manager = mpv_manager
        self._component_id = component_id
        self._unregister = unregister
        self._lock = threading.Lock()
        self._cancelled = False
        self._started = False
        self._done_event = threading.Event()

    def request_cancel(self) -> None:
        """在 stop 尚未进入执行前取消任务，避免陈旧 stop 覆盖后续 load_file。"""
        with self._lock:
            self._cancelled = True

    def wait_if_started(self, timeout: float = 1.0) -> None:
        """若 stop 已进入执行则等待其完成；未开始执行则立即返回（防线程池死锁）。"""
        with self._lock:
            started = self._started
        if started:
            self._done_event.wait(timeout=timeout)

    def run(self) -> None:
        """停止播放；``unregister`` 为真时随后注销组件。"""
        with self._lock:
            if self._cancelled:
                self._done_event.set()
                return
            self._started = True
        try:
            try:
                self._mpv_manager.stop(component_id=self._component_id)
            except Exception:  # noqa: BLE001 — 关闭路径尽力而为
                pass
            if self._unregister:
                try:
                    self._mpv_manager.unregister_component(self._component_id)
                except Exception:  # noqa: BLE001
                    pass
        finally:
            self._done_event.set()


class _MediaTracksSignals(QObject):
    """音轨/字幕轨采集完成信号中转（任务持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(int, object, object)  # (token, audio_tracks, subtitle_tracks)


class _MediaTracksTask(QRunnable):
    """音轨/字幕轨后台采集任务（阻塞式 mpv 查询移出 UI 线程）。

    ``get_audio_tracks`` / ``get_subtitle_tracks`` 为阻塞式调用（各最长
    ``timeout`` 秒），在 UI 线程执行会卡顿。任务在
    ``thread_pools.pool("interactive")`` 的池线程顺序查询后经
    ``done(token, audio, subtitle)`` 信号回主线程，由布局令牌守卫决定是否
    采纳——快速切换文件时陈旧结果直接丢弃。
    """

    def __init__(self, mpv_manager: Any, token: int) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._mpv_manager = mpv_manager
        self._token = token
        self._signals = _MediaTracksSignals()

    @property
    def done(self):
        """采集完成信号 ``(token, audio, subtitle)``（经中转对象）。"""
        return self._signals.done

    def start(self) -> None:
        """投递到全局线程池执行。"""
        thread_pools.pool("interactive").start(self)

    def run(self) -> None:
        audio_tracks: List[Dict[str, Any]] = []
        subtitle_tracks: List[Dict[str, Any]] = []
        try:
            audio_tracks = self._mpv_manager.get_audio_tracks()
        except Exception as exc:  # noqa: BLE001 — mpv 查询任意异常不崩溃
            warning(f"获取音轨列表失败: {exc}")
        try:
            subtitle_tracks = self._mpv_manager.get_subtitle_tracks()
        except Exception as exc:  # noqa: BLE001
            warning(f"获取字幕列表失败: {exc}")
        self._signals.done.emit(self._token, audio_tracks, subtitle_tracks)


class _TempSpeed:
    """倍速键的三态状态机（短按切换 / 长按临时）。

    语义：
    - 按下即切到目标倍速（保证短按零延迟反馈，不必等松手），并把 OSD
      切为**常显**——长按期间无论多久提示都不会自动隐藏；
    - 超时后进入长按态（由派发器的 ``_LongPressState`` 标记）；
    - 松开时先结束常显：长按回滚到按下前的倍速（``set_speed`` 自带普通
      2 秒 OSD，随后自动隐藏），短按保持新倍速并给一次普通 2 秒 OSD。

    状态机是**布局级单实例**（而非每个倍速一个），因此 ``_prev`` 在
    press / release 之间天然连续；``_active`` 守卫同时挡住长按期间系统
    autoRepeat 的重复按下，避免把 ``_prev`` 覆盖成临时倍速。

    ``_player`` 只按鸭子类型使用（``current_speed`` / ``set_speed`` /
    ``show_speed_osd_sticky`` / ``hide_speed_osd`` / ``show_speed_osd``），
    便于用桩对象做纯 Python 单测。
    """

    __slots__ = ("_player", "_prev", "_active")

    def __init__(self, player: Any) -> None:
        self._player = player
        self._prev = 1.0
        self._active = False

    def press(self, speed: float) -> None:
        """按下：记录原倍速、立即切换，并常显倍速提示。

        Args:
            speed: 本次按下的目标倍速。
        """
        if self._active:
            return
        self._prev = self._player.current_speed
        self._active = True
        self._player.set_speed(float(speed))
        # 长按期间当前倍速必须一直显示：改为常显 OSD，松手再收尾
        self._player.show_speed_osd_sticky(float(speed))

    def release(self, long_pressed: bool) -> None:
        """松开：先结束常显，再按短按 / 长按分别收尾。

        Args:
            long_pressed: 本次按下是否已达到长按阈值。
        """
        if not self._active:
            return
        self._active = False
        # 结束常显；后续的普通 OSD 由 set_speed / show_speed_osd 重新计时
        self._player.hide_speed_osd()
        if long_pressed:
            self._player.set_speed(self._prev)
        else:
            # 短按：保持当前倍速，给一次普通 2 秒 OSD
            self._player.show_speed_osd(self._player.current_speed)

    def cancel(self) -> None:
        """静默丢弃在途长按（预览销毁时用；不改倍速、不出 OSD）。

        置 ``_active`` 为假后，迟到的 ``release`` 变为空操作，避免已销毁
        的播放器被回写倍速。
        """
        self._active = False


class _FrameCaptureSignals(QObject):
    """视频静帧截取完成信号中转（task 持有，跨线程队列投递到 UI 线程）。"""

    # (token, clean_image, metadata, error_msg, subtitled_image)
    done = Signal(int, object, object, str, object)


class _FrameCaptureTask(QRunnable):
    """后台异步截取当前视频静帧并解析视频元信息。

    始终截取一张无字幕纯净帧（MPV ``video`` 模式）；若当前视频确实加载并
    应用了字幕（``has_active_subtitle`` 为真），则在同一暂停帧上额外截取一张
    由 MPV/libass 原生管线渲染的带字幕帧（``subtitles`` 模式），以完整保留
    原始字幕字体、样式与特殊效果。
    """

    def __init__(
        self,
        mpv_manager: Any,
        file_path: str,
        position_seconds: float,
        duration_seconds: float,
        component_id: str,
        token: int,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._mpv_manager = mpv_manager
        self._file_path = file_path
        self._position_seconds = float(position_seconds or 0.0)
        self._duration_seconds = float(duration_seconds or 0.0)
        self._component_id = component_id
        self._token = token
        self._signals = _FrameCaptureSignals()

    @property
    def done(self):
        """截取完成信号 ``(token, image, metadata, error_msg, subtitled_image)``。"""
        return self._signals.done

    def start(self) -> None:
        """投递到交互线程池执行。"""
        thread_pools.pool("interactive").start(self)

    def _has_active_subtitle(self) -> bool:
        """探测当前视频是否加载并正在应用字幕。"""
        if self._mpv_manager is None:
            return False
        getter = getattr(self._mpv_manager, "get_subtitle_state", None)
        if not callable(getter):
            return False
        try:
            state = getter()
        except Exception:  # noqa: BLE001
            return False
        if not isinstance(state, dict):
            return False
        return bool(state.get("has_active_subtitle"))

    def run(self) -> None:
        from sopeek.services.video_frame_service import (
            capture_video_frame_to_image,
            extract_video_frame_metadata,
        )

        try:
            has_sub = self._has_active_subtitle()
            # 1) 必抓：无字幕纯净画面（默认状态）
            image = capture_video_frame_to_image(
                self._mpv_manager,
                self._file_path,
                self._position_seconds,
                component_id=self._component_id,
                include_subtitles=False,
            )
            if image is None or image.isNull():
                self._signals.done.emit(
                    self._token, None, None, "未能提取到当前视频画面", None
                )
                return

            # 2) 按需：当前加载了字幕时，同帧抓取 MPV/libass 原生渲染带字幕画面
            subtitled_image: Optional[QImage] = None
            if has_sub:
                subtitled_image = capture_video_frame_to_image(
                    self._mpv_manager,
                    self._file_path,
                    self._position_seconds,
                    component_id=self._component_id,
                    include_subtitles=True,
                )
                if subtitled_image is not None and subtitled_image.isNull():
                    subtitled_image = None

            meta = extract_video_frame_metadata(
                self._file_path,
                self._position_seconds,
                self._duration_seconds,
                frame_size=(image.width(), image.height()),
            )
            self._signals.done.emit(self._token, image, meta, "", subtitled_image)
        except Exception as exc:  # noqa: BLE001 — 任意异常不得拖垮主线程
            self._signals.done.emit(
                self._token, None, None, f"截取静帧失败: {exc}", None
            )


class VideoPlayerLayout(QWidget):
    """
    视频播放器布局

    嵌入 MPV 视频渲染窗口，使用 StyledPlayerBar 作为播放控制栏。
    通过 MPVManager 信号实现双向状态同步。

    Signals:
        close_requested: 关闭预览请求信号
    """

    close_requested = Signal()
    #: 统一操作按钮宿主变化信号（实现 unified_action_host 协议）
    unified_action_host_changed = Signal()

    #: 音频起播后错峰拉起 GPU 动态背景的延迟（毫秒），确保音频先流畅出声、封面与文字先就位
    _AUDIO_BG_DEFER_MS: int = 400
    #: 全屏/退出全屏迁移完成后错峰恢复 GPU 动态背景的延迟（毫秒），避免与窗口动画抢主线程
    _REPARENT_BG_DEFER_MS: int = 400
    #: 极光模式下音频起播后错峰启动频谱预生成的延迟（毫秒），避开起播与 GPU 管线初始化峰值
    _SPECTRUM_DEFER_MS: int = 500

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        dpi_scale: Optional[float] = None,
        global_font: Optional[QFont] = None,
        settings_manager: Optional[Any] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(parent)
        # 初始化 DPI/字体/设置管理器
        self._dpi_scale = dpi_scale or 1.0
        self._global_font = global_font or QFont("Segoe UI", 9)
        self._settings_manager = settings_manager
        self._standalone = standalone

        self._fullscreen: bool = False
        self._fullscreen_host: Optional[PreviewFullscreenHost] = None
        # 全屏宿主的 RHI 预热标记控件（宿主为独立顶层窗口，建窗前必须预热）
        self._fullscreen_rhi_prewarm: Optional[QWidget] = None
        # 进入/退出全屏时的 reparent 会派生 hideEvent；此时不能把它当成
        # “预览器被隐藏”而停止播放（否则 _media_ready 被清零、stack 停在
        # 加载遮罩页，返回内嵌布局后只剩一块与四周割裂的残留区域）。
        self._suppress_hide_stop: bool = False

        self._init_ui()
        self._init_mpv()
        self._connect_player_signals()
        self._connect_manager_signals()
        self._connect_theme()

        # 注册状态同步心跳回调（墙钟 100ms 周期，与帧率无关）
        # 用作 positionChanged 信号丢帧时的保底更新
        HeartbeatManager().register_tick_callback(
            f"video_player_layout_sync_{id(self)}",
            self._heartbeat_sync,
            interval_ms=100.0,
            owner=self,
            priority=1,
        )

        # 启动心跳管理器（主线程周期性调度）
        # 在主应用中由 main.py 负责启动，standalone 模式下需要显式启动
        HeartbeatManager().start()

    # ── 公共 API ──

    def _show_loading(self, text: str) -> None:
        """显示加载覆盖页（圆环 + 状态文本）。"""
        self._placeholder.setText(text)
        self._loading_spinner.setVisible(True)
        self._stack.setCurrentIndex(1)

    def _show_error(self, text: str) -> None:
        """显示错误提示（隐藏圆环）。"""
        self._loading_spinner.setVisible(False)
        self._placeholder.setText(text)
        self._stack.setCurrentIndex(1)

    def _restore_media_surface(self) -> None:
        """根据当前媒体模式恢复视频/音频渲染页（媒体未就绪且非音频热切换时保持覆盖页）。"""
        if not self._media_ready:
            if self._audio_hot_switching and self._current_media_is_audio:
                self._stack.setCurrentIndex(self._audio_surface_index)
                return
            self._stack.setCurrentIndex(1)
            return
        if self._current_media_is_audio:
            self._stack.setCurrentIndex(self._audio_surface_index)
        else:
            self._stack.setCurrentIndex(0)

    def _hide_loading(self, restore: bool = True) -> None:
        """隐藏圆环；``restore`` 为真时恢复正确渲染页。"""
        self._loading_spinner.setVisible(False)
        if restore:
            self._restore_media_surface()

    def set_file(self, file_path: str, is_audio: bool = False) -> bool:
        """异步加载并播放视频/音频文件。

        文件加载/起播的阻塞 MPVManager 调用在后台池任务执行；本方法立即返回
        ``True``（请求已受理）。当已在音频播放表面上切换到新音频（热切换）
        时，停留在音频表面并平滑过渡封面、歌曲信息与背景墙，不闪过加载动画。

        Args:
            file_path: 文件路径
            is_audio: 是否为音频文件

        Returns:
            bool: 是否受理加载请求（文件缺失/核心不可用返回 False）
        """
        if not file_path or not os.path.exists(file_path):
            warning(f"文件不存在: {file_path}")
            return False

        # 记录切歌前的状态以判定是否属于“音频热切换”（不闪回加载动画）
        previous_file = self._current_file
        was_audio = self._current_media_is_audio
        was_ready = self._media_ready
        was_hot_switching = self._audio_hot_switching
        is_audio_hot_switch = (
            bool(is_audio)
            and bool(previous_file)
            and bool(was_audio)
            and self._stack.currentIndex() == self._audio_surface_index
            and bool(was_ready or was_hot_switching)
        )

        # 切换文件：令牌递增使在途轨道/加载结果失效
        # 新加载覆盖任何尚未消费的隐藏挂起快照（若来自恢复流程，调用方已先弹出）
        self._hide_suspend_state = None
        self._tracks_token += 1
        self._media_load_token += 1
        token = self._media_load_token
        if self._media_load_task is not None:
            self._media_load_task.request_cancel()
            self._media_load_task = None
        # 取消尚未开始执行的陈旧 stop，避免快速最小化→恢复或切文件时晚到的 stop 误杀新加载
        pending_stop = self._pending_stop_task
        self._pending_stop_task = None
        if pending_stop is not None:
            pending_stop.request_cancel()
        auto_play = self._resolve_auto_play_for_file(file_path)
        self._pending_load_auto_play = auto_play
        self._pending_load_wait_stop = pending_stop
        self._media_ready = False
        self._is_buffering = False
        self._audio_hot_switching = is_audio_hot_switch
        self._duration = 0.0
        self._current_position = 0.0
        self._pending_seek_value = None
        self._last_seek_sent_pos = None
        self._seek_debounce_timer.stop()
        # 切换/预热期间立即重置并停表，禁止进度条在加载完成前抢跑
        self._player_bar.reset_playback()
        self._current_file = file_path
        self._current_media_is_audio = bool(is_audio)
        # P7.3：切文件立即释放上一段的视频帧组（帧组只在当前预览期间有意义）。
        if previous_file and previous_file != file_path:
            self._release_frame_caches(keep_path=file_path)
            # 非热切换场景才立即清空旧封面；音频热切换保留旧画面直到新元数据平滑过渡
            if not is_audio_hot_switch and self._cover_background is not None:
                self._cover_background.clear()

        # 切换文件时使仍在途的音频元数据任务失效，并取消延迟背景/频谱调度
        self._audio_meta_token += 1
        self._capture_token += 1
        self._capturing_frame = False
        self._resume_after_capture = False
        self._capture_file_snapshot = ""
        self._pending_init_load = None
        self._cancel_deferred_audio_background()
        self._cancel_and_release_spectrum()
        self._sync_capture_button_state()

        if self._mpv_manager is None:
            self._audio_hot_switching = False
            self._show_error("无法初始化播放器")
            return False

        if is_audio:
            if not is_audio_hot_switch:
                self._show_loading("正在加载音频…")
            # 音频元数据/封面异步采集与媒体加载并行，UI 立即返回
            self._update_audio_metadata(file_path, animate=is_audio_hot_switch)
        else:
            self._show_loading("正在加载视频…")

        # MPV 核心尚未就绪时（首次冷启动或崩溃重建）：真实 MPVManager 走非阻塞异步初始化，
        # 绝不在 UI 线程同步阻塞等待 libmpv 初始化（避免低配机整窗冻结数秒）。
        if not self._mpv_manager.is_core_operational():
            if isinstance(self._mpv_manager, _REAL_MPV_MANAGER_CLASS):
                self._is_mpv_embedded = False
                win_id: Optional[int] = None
                if not is_audio:
                    win_id = self._prepare_video_surface_for_embed()
                    self._show_loading("正在加载视频…")
                self._pending_init_load = (token, file_path, bool(is_audio), win_id)
                if not self._mpv_initializing:
                    self._mpv_initializing = True
                    self._mpv_manager.initialize_async(
                        self._on_core_init_done,
                        initial_window_id=win_id,
                    )
                return True
            # 测试替身（Mock / Fake）保持原有同步语义
            if not self._ensure_core_ready():
                self._audio_hot_switching = False
                self._show_error("无法初始化播放器")
                return False

        if not is_audio and not self._is_mpv_embedded:
            self._embed_mpv_window()
            if not self._is_mpv_embedded:
                self._show_error("无法初始化播放器")
                return False
            # 嵌入过程会切到视频表面，重新把加载遮罩置顶
            self._show_loading("正在加载视频…")

        self._launch_media_load_task(file_path, bool(is_audio), token)
        return True

    def _prepare_video_surface_for_embed(self) -> int:
        """为视频表面准备原生窗口句柄（不执行阻塞 MPV 调用）。"""
        self._stack.setCurrentIndex(0)
        self._video_surface.setAttribute(Qt.WA_DontCreateNativeAncestors, True)
        self._video_surface.setAttribute(Qt.WA_NativeWindow, True)
        win_id = int(self._video_surface.winId())
        self._embedded_win_id = win_id
        self._video_surface.installEventFilter(self)
        return win_id

    def _on_core_init_done(self, ok: bool) -> None:
        """MPV 核心异步初始化完成回调（主线程，令牌守卫）。"""
        from shiboken6 import isValid as _isValid

        self._mpv_initializing = False
        if not _isValid(self):
            return
        pending = self._pending_init_load
        self._pending_init_load = None
        if pending is None:
            return
        token, file_path, is_audio, win_id = pending
        if token != self._media_load_token:
            return
        if not ok or self._mpv_manager is None:
            self._media_ready = False
            self._audio_hot_switching = False
            self._show_error("无法初始化播放器")
            return
        if not is_audio:
            try:
                current_win_id = int(self._video_surface.winId())
            except RuntimeError:
                return
            if win_id is not None and current_win_id == win_id:
                self._finish_mpv_embed(True)
            else:
                self._embedded_win_id = current_win_id
                embedded = self._mpv_manager.set_window_id(
                    current_win_id, component_id=self._component_id
                )
                self._finish_mpv_embed(embedded)
                if not self._is_mpv_embedded:
                    self._show_error("无法初始化播放器")
                    return
            self._show_loading("正在加载视频…")
        self._launch_media_load_task(file_path, is_audio, token)

    def _resolve_auto_play_for_file(self, file_path: str) -> bool:
        """根据待消费的恢复快照决定本次加载是否自动起播（不匹配则作废快照）。"""
        pending = self._layout_switch_resume_pending
        if not pending:
            return True
        try:
            loaded = os.path.normcase(os.path.abspath(file_path or ""))
        except Exception:  # noqa: BLE001
            loaded = ""
        if loaded != pending.get("file"):
            self._layout_switch_resume_pending = None
            return True
        return bool(pending.get("was_playing"))

    def _launch_media_load_task(
        self, file_path: str, is_audio: bool, token: int
    ) -> None:
        """投递后台媒体加载与起播任务。"""
        auto_play = self._pending_load_auto_play
        wait_for_stop = self._pending_load_wait_stop
        self._pending_load_auto_play = True
        self._pending_load_wait_stop = None
        task = _MediaLoadTask(
            self._mpv_manager,
            file_path,
            bool(is_audio),
            self._component_id,
            token,
            auto_play=auto_play,
            wait_for_stop=wait_for_stop,
        )
        task.done.connect(self._on_media_load_done)
        self._media_load_task = task
        task.start()

    def _on_media_load_done(self, token: int, ok: bool, message: str) -> None:
        """后台加载/起播结果回调（令牌守卫）。

        Args:
            token: 投递时的加载令牌。
            ok: ``load_file`` 是否成功。
            message: 异常消息（成功为空）。
        """
        if token != self._media_load_token:
            return
        self._media_load_task = None
        if not ok:
            self._media_ready = False
            self._audio_hot_switching = False
            self._show_error(message or "无法加载文件")

    @property
    def is_audio_mode(self) -> bool:
        """当前是否处于音频预览模式"""
        return self._stack.currentIndex() == self._audio_surface_index

    def unified_action_host(self) -> Optional[QWidget]:
        """统一操作按钮宿主（``unified_action_host`` 协议，New 布局注入顶栏用）。"""
        return self._top_bar

    def set_video_frame_pref_mode(self, mode: str) -> None:
        """设置视频静帧信息栏偏好策略（主窗口/统一预览器下发）。

        Args:
            mode: ``"remember"``（记住上次选择）或 ``"reset"``（每次重置）。
        """
        normalized = str(mode or "").strip().lower()
        self._video_frame_pref_mode = (
            normalized if normalized in ("remember", "reset") else "remember"
        )

    def _sync_capture_button_state(self) -> None:
        """根据当前媒体类型、就绪状态与全屏态同步顶栏及静帧按钮状态。"""
        btn = getattr(self, "_capture_frame_btn", None)
        bar = getattr(self, "_top_bar", None)
        if btn is None or bar is None:
            return
        is_video = not self._current_media_is_audio
        btn.setVisible(is_video)
        btn.setEnabled(is_video and self._media_ready and not self._capturing_frame)
        if self._fullscreen:
            bar.setVisible(False)
            return
        # 经典/独立模式下无外部注入按钮时，音频模式隐藏整条顶栏避免沉浸背景留白
        has_injected = bool(bar._left_widgets or bar._right_widgets or bar._trail_widgets)
        bar.setVisible(is_video or has_injected)
        bar.request_reflow()

    def _load_video_frame_dialog_prefs(self) -> tuple[str, Dict[str, Any]]:
        """读取静帧导出弹窗使用的偏好策略与上次勾选项状态。"""
        pref_mode = self._video_frame_pref_mode
        last_prefs: Dict[str, Any] = {"show_info_bar": True, "unchecked_keys": []}
        try:
            app = QApplication.instance()
            v2 = getattr(app, "settings_manager", None)
            if v2 is None:
                from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2

                v2 = SettingsManagerV2()
                v2.load()
            stored_mode = v2.get("general.video_frame_pref_mode", pref_mode)
            if stored_mode in ("remember", "reset"):
                pref_mode = stored_mode
            stored_prefs = v2.get("general.video_frame_last_prefs", None)
            if isinstance(stored_prefs, dict):
                raw_show = stored_prefs.get("show_info_bar", True)
                raw_unchecked = stored_prefs.get("unchecked_keys", [])
                last_prefs = {
                    "show_info_bar": raw_show if isinstance(raw_show, bool) else True,
                    "unchecked_keys": (
                        [str(k) for k in raw_unchecked if isinstance(k, str)]
                        if isinstance(raw_unchecked, list)
                        else []
                    ),
                }
        except Exception as exc:  # noqa: BLE001
            debug(f"读取静帧导出偏好失败（按默认值处理）: {exc}")
        return pref_mode, last_prefs

    def _save_video_frame_prefs(self, prefs: Dict[str, Any]) -> None:
        """持久化静帧导出弹窗的开关与未勾选项偏好（仅 remember 模式调用）。"""
        if not isinstance(prefs, dict):
            return
        clean = {
            "show_info_bar": bool(prefs.get("show_info_bar", True)),
            "unchecked_keys": [
                str(k) for k in prefs.get("unchecked_keys", []) if isinstance(k, str)
            ],
        }
        try:
            app = QApplication.instance()
            v2 = getattr(app, "settings_manager", None)
            if v2 is None:
                from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2

                v2 = SettingsManagerV2()
                v2.load()
            v2.set("general.video_frame_last_prefs", clean)
            v2.save()
        except Exception as exc:  # noqa: BLE001
            warning(f"持久化静帧导出偏好失败: {exc}")

    def capture_current_frame(self) -> bool:
        """异步截取当前视频静帧并在完成后弹出导出对话框。

        Returns:
            bool: 已成功受理截取请求返回 True；不可用/正在截取返回 False。
        """
        if (
            self._current_media_is_audio
            or not self._media_ready
            or not self._current_file
            or self._capturing_frame
        ):
            return False

        # 截取前若正在播放，先暂停等待，让用户确认实际截取的画面帧
        was_playing = False
        if self._mpv_manager is not None:
            try:
                was_playing = bool(self._mpv_manager.is_playing()) and not bool(
                    self._mpv_manager.is_paused()
                )
            except Exception:  # noqa: BLE001
                was_playing = False
        if was_playing and self._mpv_manager is not None:
            try:
                self._mpv_manager.pause(component_id=self._component_id)
                self._player_bar.set_playing(False)
                self._player_bar.set_clock_paused(True)
            except Exception:  # noqa: BLE001
                was_playing = False

        # 主线程快照当前定位点与总时长（暂停后位置更准确）
        pos = float(self._current_position or 0.0)
        dur = float(self._duration or 0.0)
        if self._mpv_manager is not None:
            try:
                cached_pos = self._mpv_manager.get_position()
                if cached_pos is not None and cached_pos >= 0.0:
                    pos = float(cached_pos)
            except Exception:  # noqa: BLE001
                pass
            try:
                cached_dur = self._mpv_manager.get_duration()
                if cached_dur is not None and cached_dur > 0.0:
                    dur = float(cached_dur)
            except Exception:  # noqa: BLE001
                pass

        self._capture_token += 1
        token = self._capture_token
        self._capturing_frame = True
        self._resume_after_capture = was_playing
        self._capture_file_snapshot = self._current_file
        self._sync_capture_button_state()
        self._player_bar.show_osd("已暂停，正在截取静帧…" if was_playing else "正在截取静帧…")

        task = _FrameCaptureTask(
            self._mpv_manager,
            self._current_file,
            pos,
            dur,
            self._component_id,
            token,
        )
        task.done.connect(self._on_frame_capture_done)
        task.done.connect(lambda *_, tk=task: self._untrack_capture_task(tk))
        self._capture_tasks.append(task)
        task.start()
        return True

    def _untrack_capture_task(self, task: _FrameCaptureTask) -> None:
        try:
            if task in self._capture_tasks:
                self._capture_tasks.remove(task)
        except RuntimeError:
            pass

    def _on_frame_capture_done(
        self,
        token: int,
        image: Any,
        metadata: Any,
        error_msg: str,
        subtitled_image: Any = None,
    ) -> None:
        """后台静帧截取完成回调（主线程，令牌守卫）。"""
        from shiboken6 import isValid as _isValid

        if not _isValid(self):
            return
        if token != self._capture_token:
            return
        self._capturing_frame = False
        self._sync_capture_button_state()
        # 立即收起「正在截取静帧…」OSD，避免叠压在即将弹出的导出弹窗之上
        self._player_bar.hide_osd()

        if error_msg or image is None or not isinstance(image, QImage) or image.isNull():
            warning(f"截取静帧失败: {error_msg or '空图像'}")
            self._player_bar.show_osd(error_msg or "截取静帧失败")
            self._maybe_resume_after_capture()
            return

        from layout.preview.video_frame_dialog import VideoFrameExportDialog

        sub_img = (
            subtitled_image
            if (isinstance(subtitled_image, QImage) and not subtitled_image.isNull())
            else None
        )
        pref_mode, last_prefs = self._load_video_frame_dialog_prefs()
        dialog = VideoFrameExportDialog(
            image,
            metadata,
            subtitled_image=sub_img,
            pref_mode=pref_mode,
            initial_prefs=last_prefs,
            on_prefs_changed=self._save_video_frame_prefs,
            parent=self.window() if self.window() is not None else self,
        )
        dialog.copied_to_clipboard.connect(
            lambda: self._player_bar.show_osd("静帧已复制到剪切板")
        )
        dialog.saved_to_file.connect(
            lambda p: self._player_bar.show_osd(f"已保存：{Path(p).name}")
        )
        dialog.closing.connect(self._on_frame_dialog_closed)
        dialog.finished.connect(dialog.deleteLater)
        self._active_frame_dialog = dialog
        dialog.show_dialog()

    def _on_frame_dialog_closed(self, _result: int) -> None:
        """静帧弹窗关闭后清除活动引用，并在截取前处于播放态时恢复播放。"""
        self._active_frame_dialog = None
        self._maybe_resume_after_capture()

    def _maybe_resume_after_capture(self) -> None:
        """若截取前视频在播放且仍停留在同一文件上，恢复播放。"""
        should_resume = self._resume_after_capture
        target_file = self._capture_file_snapshot
        self._resume_after_capture = False
        self._capture_file_snapshot = ""
        if (
            not should_resume
            or not self._media_ready
            or self._current_media_is_audio
            or self._current_file != target_file
            or self._mpv_manager is None
        ):
            return
        try:
            if self._mpv_manager.play(component_id=self._component_id):
                self._player_bar.set_playing(True)
                self._player_bar.set_clock_paused(False)
        except Exception:  # noqa: BLE001
            pass

    # ── 音乐频谱数据接口（供音画同步等业务模块调用）───────────────────

    @property
    def spectrum(self) -> Optional[Any]:
        """当前音频的频谱结果（``SpectrumResult``）；未就绪/非音频为 ``None``。"""
        return self._spectrum_result

    def spectrum_frame_at(self, position: float) -> Optional[Any]:
        """读取指定播放位置的频谱帧。

        纯内存查表，seek 到任意位置都能立即返回（无空窗期）；频谱未就绪时
        返回 ``None``，调用方据此降级即可，不影响播放。

        Args:
            position: 播放位置（秒）。

        Returns:
            Optional[numpy.ndarray]: ``[64]`` 的 ``float32`` 数组，取值 ``[0, 1]``。
        """
        result = self._spectrum_result
        if result is None:
            return None
        return result.frame_at(position)

    def _cancel_and_release_spectrum(self) -> None:
        """取消在途/待调度的频谱任务并释放当前频谱结果（含 mmap 句柄）。"""
        self._spectrum_token += 1
        self._spectrum_defer_timer.stop()
        self._pending_spectrum_path = ""
        if self._spectrum_task is not None:
            self._spectrum_task.request_cancel()
            self._spectrum_task = None
        self._release_spectrum()

    def _schedule_spectrum_prepare(
        self, file_path: str, *, delay_ms: int = 0
    ) -> None:
        """按需调度频谱预生成（仅极光模式需要；支持起播后错峰延迟启动）。"""
        if not file_path or self._audio_background_effect != "aurora":
            return
        self._spectrum_token += 1
        token = self._spectrum_token
        self._spectrum_defer_timer.stop()
        if self._spectrum_task is not None:
            self._spectrum_task.request_cancel()
            self._spectrum_task = None
        self._release_spectrum()
        self._pending_spectrum_path = file_path
        if delay_ms <= 0:
            self._run_scheduled_spectrum(token, file_path)
            return
        self._pending_spectrum_token = token
        self._spectrum_defer_timer.start(max(1, int(delay_ms)))

    def _on_spectrum_defer_timeout(self) -> None:
        """错峰延迟定时器到期：若令牌与极光模式仍有效，启动低优频谱任务。"""
        token = self._pending_spectrum_token
        path = self._pending_spectrum_path
        self._pending_spectrum_path = ""
        self._run_scheduled_spectrum(token, path)

    def _run_scheduled_spectrum(self, token: int, file_path: str) -> None:
        if (
            token != self._spectrum_token
            or not file_path
            or not self._current_media_is_audio
            or self._audio_background_effect != "aurora"
        ):
            return
        task = _SpectrumPrepareTask(file_path, token)
        task.done.connect(self._on_spectrum_done)
        self._spectrum_task = task
        task.start()

    def _prepare_spectrum(self, file_path: str) -> None:
        """异步预生成/读取该音频的频谱数据（令牌守卫，非阻塞）。"""
        self._spectrum_token += 1
        token = self._spectrum_token
        self._spectrum_defer_timer.stop()
        self._pending_spectrum_path = ""
        if self._spectrum_task is not None:
            self._spectrum_task.request_cancel()
            self._spectrum_task = None
        self._release_spectrum()
        task = _SpectrumPrepareTask(file_path, token)
        task.done.connect(self._on_spectrum_done)
        self._spectrum_task = task
        task.start()

    def _release_spectrum(self) -> None:
        """释放当前频谱结果（含 mmap 句柄），防止泄漏。"""
        result = self._spectrum_result
        self._spectrum_result = None
        if result is not None:
            try:
                result.release()
            except Exception:  # noqa: BLE001 — 释放失败不得影响播放
                pass

    def _on_spectrum_done(self, token: int, result: Any) -> None:
        """后台频谱结果回写（主线程，令牌守卫）。"""
        if token != self._spectrum_token:
            # 陈旧结果：立即释放，避免 mmap 句柄泄漏
            try:
                result.release()
            except Exception:  # noqa: BLE001
                pass
            return
        self._spectrum_task = None
        if result is None or not getattr(result, "ok", False):
            debug(
                f"[spectrum] 频谱不可用：{getattr(result, 'error', '未知原因')}"
            )
            self._spectrum_result = None
            return
        self._spectrum_result = result
        debug(
            f"[spectrum] 频谱就绪：source={result.source} "
            f"frames={result.frame_count} duration={result.duration:.2f}s"
        )

    def _sample_live_spectrum_frame(self) -> Optional[Any]:
        """按当前高精度平滑播放时钟采样实时频谱帧（供极光光谱背景调用）。

        音频暂停、未就绪或频谱尚未完成预生成时返回 ``None``，背景据此平滑
        回落至静谧自然流动，不影响播放。
        """
        if not self._current_media_is_audio or not self._media_ready:
            return None
        result = self._spectrum_result
        if result is None:
            return None
        bar = self._player_bar
        if bar is None:
            return None
        if not getattr(bar, "_playing", False) or getattr(
            bar, "_smooth_clock_paused", False
        ):
            return None
        if getattr(bar, "_smooth_interacting", False):
            pos = float(getattr(bar, "_smooth_pos", self._current_position) or 0.0)
        else:
            anchor_ts = float(getattr(bar, "_smooth_anchor_ts", 0.0) or 0.0)
            target_pos = float(
                getattr(bar, "_smooth_target_pos", self._current_position) or 0.0
            )
            speed = float(getattr(bar, "_smooth_speed", 1.0) or 1.0)
            dur = float(getattr(bar, "_smooth_duration", self._duration) or 0.0)
            if anchor_ts > 0.0:
                pos = target_pos + (time.monotonic() - anchor_ts) * speed
            else:
                pos = float(self._current_position or 0.0)
            if dur > 0.0:
                pos = max(0.0, min(dur, pos))
            else:
                pos = max(0.0, pos)
        return result.frame_at(pos)

    def set_audio_background_fps(self, fps_mode: str) -> None:
        """设置动态音频背景（流体/极光）的目标帧率（幂等；主窗口/预览器宿主下发）。

        Args:
            fps_mode: ``"auto"`` / ``"120"`` / ``"60"`` / ``"45"`` / ``"30"`` / ``"15"`` / ``"static"``；
                非法值按 ``"auto"`` 处理。
        """
        normalized = str(fps_mode or "").strip().lower()
        if normalized not in ("auto", "120", "60", "45", "30", "15", "static"):
            normalized = "auto"
        self._audio_background_fps = normalized
        if self._fluid_background is not None:
            self._fluid_background.set_target_fps(normalized)
        if self._aurora_background is not None:
            self._aurora_background.set_target_fps(normalized)

    def set_audio_background_effect(self, effect: str) -> None:
        """切换音频播放背景效果（幂等；主窗口/预览器宿主下发）。

        - ``"fluid"``：流体动态背景；
        - ``"aurora"``：极光光谱动态背景（GPU 原生 + 实时音频频谱响应）；
        - ``"cover"``：封面高斯模糊 + 主色半透明遮罩。

        Args:
            effect: 目标效果，``"fluid"`` / ``"aurora"`` / ``"cover"``；其余值按 ``"fluid"`` 处理。
        """
        effect = effect if effect in ("fluid", "aurora", "cover") else "fluid"
        if effect == self._audio_background_effect:
            return
        self._audio_background_effect = effect
        self._apply_audio_background_layer(defer_initial_load=False)
        # 按需启停频谱：仅极光背景消费频谱，切入时按需补生成，切出时立即释放
        if effect == "aurora":
            if (
                self._current_media_is_audio
                and self._media_ready
                and self._current_file
                and self._spectrum_result is None
                and self._spectrum_task is None
            ):
                self._schedule_spectrum_prepare(self._current_file, delay_ms=0)
        else:
            self._cancel_and_release_spectrum()

    def _cancel_deferred_audio_background(self) -> None:
        """取消尚未执行的 GPU 动态背景延迟加载调度。"""
        self._audio_bg_defer_token += 1
        self._audio_bg_defer_effect = ""
        self._audio_bg_defer_timer.stop()

    def _schedule_deferred_audio_background(self, effect: str) -> None:
        """错峰延迟拉起 GPU 动态背景（先让歌曲播放与封面文字渲染到位，再渐进淡入）。"""
        self._audio_bg_defer_token += 1
        self._audio_bg_defer_effect = effect
        self._audio_bg_defer_timer.start(self._AUDIO_BG_DEFER_MS)

    def _on_deferred_audio_bg_timeout(self) -> None:
        """延迟定时器到期：在音频表面仍可见且模式未变时启动 GPU 背景并渐进淡入。"""
        from shiboken6 import isValid as _isValid

        if not _isValid(self):
            return
        effect = self._audio_bg_defer_effect
        self._audio_bg_defer_effect = ""
        if (
            not effect
            or effect != self._audio_background_effect
            or not self._current_media_is_audio
            or not self.is_audio_mode
        ):
            return
        if effect == "fluid" and self._fluid_background is not None:
            if not self._fluid_background_loaded:
                self._fluid_background.load(fade_in=True)
                self._fluid_background_loaded = True
            else:
                try:
                    self._fluid_background.resume()
                except RuntimeError:
                    pass
        elif effect == "aurora" and self._aurora_background is not None:
            if not self._aurora_background_loaded:
                self._aurora_background.load(fade_in=True)
                self._aurora_background_loaded = True
            else:
                try:
                    self._aurora_background.resume()
                except RuntimeError:
                    pass

    def _apply_audio_background_layer(self, *, defer_initial_load: bool = False) -> None:
        """按当前设置切换三层背景的可见性并管理 GPU 渲染生命周期。

        同一时刻仅激活一层背景：未激活的 GPU 层隐藏并挂起以释放动画/显存资源，
        激活的 GPU 层在音频表面可见时按需惰性加载或恢复渲染。当
        ``defer_initial_load=True`` 且目标 GPU 层尚未初始化时，先保留零开销的
        轻量静态封面配色渐变，延迟 ``_AUDIO_BG_DEFER_MS`` 后再拉起 GPU 管线并
        平滑渐进淡入，避免初次起播音频时 GPU 着色器编译阻塞主线程。
        """
        self._cancel_deferred_audio_background()
        effect = self._audio_background_effect
        use_cover = effect == "cover"
        use_fluid = effect == "fluid"
        use_aurora = effect == "aurora"

        if self._cover_background is not None:
            self._cover_background.setVisible(use_cover)

        if self._fluid_background is not None:
            self._fluid_background.setVisible(use_fluid)
            if not use_fluid:
                if self._fluid_background_loaded:
                    try:
                        self._fluid_background.suspend()
                    except RuntimeError:
                        pass
            elif self._current_media_is_audio:
                if self._fluid_background_loaded:
                    try:
                        self._fluid_background.resume()
                    except RuntimeError:
                        pass
                elif self.is_audio_mode:
                    if defer_initial_load:
                        self._fluid_background.update()
                        self._schedule_deferred_audio_background("fluid")
                    else:
                        self._fluid_background.load(fade_in=True)
                        self._fluid_background_loaded = True

        if self._aurora_background is not None:
            self._aurora_background.setVisible(use_aurora)
            if not use_aurora:
                if self._aurora_background_loaded:
                    try:
                        self._aurora_background.suspend()
                    except RuntimeError:
                        pass
            elif self._current_media_is_audio:
                if self._aurora_background_loaded:
                    try:
                        self._aurora_background.resume()
                    except RuntimeError:
                        pass
                elif self.is_audio_mode:
                    if defer_initial_load:
                        self._aurora_background.update()
                        self._schedule_deferred_audio_background("aurora")
                    else:
                        self._aurora_background.load(fade_in=True)
                        self._aurora_background_loaded = True

    def _current_preview_widget(self) -> QWidget:
        """返回当前可见的预览控件。

        音频模式下返回 ``_audio_surface``，视频模式下返回 ``_video_surface``，
        用作浮动控制栏的鼠标检测目标。
        """
        return self._audio_surface if self.is_audio_mode else self._video_surface

    def _ensure_core_ready(self) -> bool:
        """确保 MPV 核心可用，死亡时自动重建。

        mpv 核心可能因 stop 命令触发 SHUTDOWN、GPU 驱动崩溃等原因死亡，
        此时 MPVManager 单例中的核心对象虽在但所有命令都会失败。
        检测到不可操作时调用 initialize() 重建 worker，并重置嵌入标记
        （新 mpv 句柄的 wid 必须重新绑定）。

        Returns:
            bool: 核心当前可用（或已成功重建）
        """
        if self._mpv_manager is None:
            return False
        if self._mpv_manager.is_core_operational():
            return True
        warning("MPV 核心不可用，尝试重新初始化...")
        # 核心重建后旧 wid 失效，标记需要重新嵌入
        self._is_mpv_embedded = False
        if not self._mpv_manager.initialize():
            error("MPV 核心重新初始化失败")
            return False
        info("MPV 核心重新初始化成功")
        return True

    def _update_audio_metadata(self, file_path: str, *, animate: bool = False) -> None:
        """异步读取音频标签/封面并刷新流体背景与音乐信息面板。

        元数据解析（单次 mutagen 打开）、封面预解码与 OKLab 调色板提取均在
        QRunnable 后台任务执行，携带自增 token 防止快速切换音频时陈旧结果
        回写覆盖新文件。调用立即返回，不阻塞 UI 线程（todo-30）。

        Args:
            file_path: 音频文件路径。
            animate: 是否在结果到达时启用热切歌平滑过渡动画。
        """
        self._audio_meta_token += 1
        token = self._audio_meta_token
        task = _AudioMetadataTask(file_path, token, animate=animate)
        task.done.connect(lambda t, result: self._on_audio_metadata_done(t, result))
        # 完成后从在途列表移除（信号参数按 signal 签名 (int, object)）
        task.done.connect(lambda _t, _r, tk=task: self._untrack_audio_meta_task(tk))
        self._audio_meta_tasks.append(task)
        task.start()

    def _untrack_audio_meta_task(self, task: "_AudioMetadataTask") -> None:
        """结果回传后从在途任务列表移除（释放引用，允许包装器回收）。"""
        try:
            if task in self._audio_meta_tasks:
                self._audio_meta_tasks.remove(task)
        except RuntimeError:
            pass

    def _on_audio_metadata_done(self, token: int, result: Dict[str, Any]) -> None:
        """后台音频元数据结果回写（主线程）。

        令牌守卫：token 与当前自增值不一致时直接丢弃陈旧结果。封面优先使用
        后台线程已解码并限幅的 ``QImage`` 构造 ``QPixmap``，避免主线程解码
        高分辨率封面导致切歌掉帧。

        Args:
            token: 发起任务时的令牌。
            result: worker 回传的 ``{title, artist, album, cover_data, cover_image, palette, animate}``。
        """
        from shiboken6 import isValid as _isValid
        if not _isValid(self):
            return
        if token != self._audio_meta_token:
            return

        title = str(result.get("title", ""))
        artist = str(result.get("artist", ""))
        album = str(result.get("album", ""))
        cover_data: Optional[bytes] = result.get("cover_data")
        cover_image: Optional[QImage] = result.get("cover_image")
        palette = result.get("palette", [])
        animate = bool(result.get("animate", False))

        # 优先采用后台已解码限幅的 QImage（微秒级转 QPixmap）；无预解码图时兼容回退
        pixmap: Optional[QPixmap] = None
        if isinstance(cover_image, QImage) and not cover_image.isNull():
            candidate = QPixmap.fromImage(cover_image)
            if not candidate.isNull():
                pixmap = candidate
        elif cover_data:
            candidate = QPixmap()
            if candidate.loadFromData(cover_data):
                pixmap = candidate

        # 流体与极光光谱背景配色：热切换时平滑过渡到新配色，冷启动直接就位
        if len(palette) >= 2:
            self._fluid_background.set_custom_colors(palette, animate=animate)
            if self._aurora_background is not None:
                self._aurora_background.set_custom_colors(palette, animate=animate)
        else:
            self._fluid_background.use_accent_theme(animate=animate)
            if self._aurora_background is not None:
                self._aurora_background.use_accent_theme(animate=animate)

        # 封面模糊背景：原子更新封面与主色遮罩（热切换时平滑交叉淡入）
        if self._cover_background is not None:
            self._cover_background.set_track_visuals(
                pixmap, palette, animate=animate
            )

        # 音乐信息面板：原子更新封面与三级文本（热切换时平滑过渡）
        self._music_info_panel.set_track_info(
            title,
            artist,
            album,
            pixmap,
            animate=animate,
        )

    @staticmethod
    def _extract_palette_from_cover(cover_data: bytes) -> list[QColor]:
        """从封面图像数据中抽取 5 个流体背景角色化主导色。

        委托给 :func:`sopeek.core.preview.cover_palette_extractor.extract_cover_palette`：
        在 OKLab 感知空间完成空间加权聚类、占比×显著性筛选与角色化雕塑。
        解码失败或无有效像素时返回空列表，由调用方回退主题强调色。

        Args:
            cover_data: 封面图像二进制数据（JPEG/PNG）。

        Returns:
            5 个 QColor 组成的列表；失败时返回空列表。
        """
        return extract_cover_palette(cover_data)

    def set_section_styles(self, fill_color: str, border_color: str) -> None:
        """应用面板样式（主题切换时由 MainWindow 调用）"""
        register_widget_qss(self,(f"""
            VideoPlayerLayout {{
                background-color: {fill_color};
                border: 1px solid {border_color};
                border-radius: 8px;
            }}
        """))

    @staticmethod
    def _release_frame_caches(keep_path: str) -> None:
        """释放视频帧缓存组（P7.3，切文件/退出预览）。

        Args:
            keep_path: 需要保留的视频路径；空串表示全部释放。
        """
        try:
            from sopeek.core.managers.thumbnail_manager import (
                ThumbnailManager,
            )

            manager = getattr(ThumbnailManager, "_instance", None)
            if manager is not None:
                manager.release_frame_cache(keep_path)
        except Exception:  # noqa: BLE001 - 缓存释放不得影响播放
            pass

    def cleanup(self) -> None:
        """清理资源，断开所有信号（可重复调用，不阻塞 UI 线程）。"""
        # 注销本预览器登记的快捷键处理器（避免陈旧 handler 残留）
        self._unregister_shortcuts()
        # 长按期间销毁预览：静默丢弃在途长按并收掉常显倍速提示，
        # 否则常显定时器会一直重申 OSD，松手又落在已销毁的播放器上。
        try:
            self._temp_speed.cancel()
        except AttributeError:
            pass
        self.hide_speed_osd()
        if getattr(self, "_cleaned_up", False):
            return
        self._cleaned_up = True
        # P7.3：退出预览释放全部视频帧组
        self._release_frame_caches(keep_path="")
        # 令牌 +1 使仍在途的音频元数据/媒体加载任务全部失效
        self._audio_meta_token += 1
        self._capture_token += 1
        self._capturing_frame = False
        self._resume_after_capture = False
        self._capture_file_snapshot = ""
        self._tracks_token += 1
        self._media_load_token += 1
        self._pending_init_load = None
        self._pending_load_wait_stop = None
        self._hide_suspend_state = None
        self._layout_switch_suspend_state = None
        self._layout_switch_resume_pending = None
        self._pending_stop_task = None
        self._cancel_deferred_audio_background()
        # 频谱任务失效并释放结果（含 mmap 句柄）
        self._cancel_and_release_spectrum()
        if self._media_load_task is not None:
            self._media_load_task.request_cancel()
            self._media_load_task = None
        self._media_ready = False
        self._audio_hot_switching = False
        self._loading_spinner.setVisible(False)
        if self._fullscreen:
            self._exit_fullscreen()
        if self._mpv_manager:
            # 宿主清理顺序为先 stop_playback（异步停止）再 cleanup；这里只做
            # 线程安全的组件注销，避免在 UI 线程等待 MPV 操作 future，也避免
            # 关闭阶段再投递后台任务与 MPV 核心销毁竞态。
            try:
                self._mpv_manager.unregister_component(self._component_id)
            except (RuntimeError, TypeError):
                pass

        # 注销布局自身的心跳回调
        HeartbeatManager().unregister_tick_callback(
            f"video_player_layout_sync_{id(self)}"
        )

        # 停止流体与极光光谱背景动画并释放其资源
        if self._fluid_background is not None:
            try:
                self._fluid_background.unload()
            except RuntimeError:
                # 允许重复 cleanup 或已释放时忽略
                pass
        self._fluid_background_loaded = False
        if self._aurora_background is not None:
            try:
                self._aurora_background.unload()
            except RuntimeError:
                pass
        self._aurora_background_loaded = False
        # 释放封面模糊背景持有的原图与缓存
        if self._cover_background is not None:
            try:
                self._cover_background.clear()
            except RuntimeError:
                pass

        # 隐藏音乐信息面板，避免随上层 surface 一起被 dispose 时产生闪烁
        if self._music_info_panel is not None:
            self._music_info_panel.hide()

        if self._mpv_manager:
            # 断开 MPVManager 信号
            try:
                self._mpv_manager.positionChanged.disconnect(self._on_position_changed)
            except (RuntimeError, TypeError):
                pass
            try:
                self._mpv_manager.stateChanged.disconnect(self._on_state_changed)
            except (RuntimeError, TypeError):
                pass
            try:
                self._mpv_manager.bufferingChanged.disconnect(self._on_buffering_changed)
            except (RuntimeError, TypeError):
                pass
            if hasattr(self._mpv_manager, "coreIdleChanged"):
                try:
                    self._mpv_manager.coreIdleChanged.disconnect(self._on_core_idle_changed)
                except (RuntimeError, TypeError):
                    pass
            try:
                self._mpv_manager.volumeChanged.disconnect(self._on_volume_changed)
            except (RuntimeError, TypeError):
                pass
            try:
                self._mpv_manager.mutedChanged.disconnect(self._on_muted_changed)
            except (RuntimeError, TypeError):
                pass
            try:
                self._mpv_manager.speedChanged.disconnect(self._on_speed_changed_from_mpv)
            except (RuntimeError, TypeError):
                pass
            try:
                self._mpv_manager.fileLoaded.disconnect(self._on_file_loaded)
            except (RuntimeError, TypeError):
                pass
            try:
                self._mpv_manager.fileEnded.disconnect(self._on_file_ended)
            except (RuntimeError, TypeError):
                pass

        # 断开主题信号
        try:
            tm.theme_changed.disconnect(self._on_theme_changed)
        except (RuntimeError, TypeError):
            pass

        debug("VideoPlayerLayout cleanup 完成")

    def hideEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        """预览不可见时挂起播放（P7.4）：快照后停止 MPV 释放硬解表面与音频设备。

        窗口恢复显示时由 :meth:`showEvent` 按快照恢复原文件、进度与播放/暂停态。
        布局切换已由 ``suspend_for_layout_switch`` 处理，此处在未挂起时才动作。

        Args:
            event: 隐藏事件。
        """
        super().hideEvent(event)
        if getattr(self, "_cleaned_up", False):
            return
        if self._suppress_hide_stop:
            return
        if self._layout_switch_suspend_state is not None:
            return
        if not self._current_file:
            return
        if self._hide_suspend_state is None:
            self._hide_suspend_state = self._capture_playback_snapshot()
        try:
            self.stop_playback()
        except (RuntimeError, TypeError):
            pass

    def showEvent(self, event) -> None:  # noqa: N802 - Qt 接口
        """预览重新可见时恢复因最小化/隐藏挂起的视频或音频播放状态。

        Args:
            event: 显示事件。
        """
        super().showEvent(event)
        if getattr(self, "_cleaned_up", False):
            return
        if self._suppress_hide_stop:
            return
        if self._layout_switch_suspend_state is not None:
            return
        state = self._hide_suspend_state
        if state is None:
            return
        try:
            top = self.window()
            if top is not None and top.isMinimized():
                return
        except (RuntimeError, AttributeError):
            pass
        self._hide_suspend_state = None
        self._restore_playback_snapshot(state)

    def stop_playback(self) -> None:
        """停止播放（异步提交，不阻塞 UI 线程）。"""
        # 先把待提交的音量尾沿冲刷掉（避免隐藏/切换瞬间丢失最后一次拖动值）
        if self._pending_volume_value is not None:
            self._volume_apply_timer.stop()
            self._flush_pending_volume()
        self._media_load_token += 1
        self._capture_token += 1
        self._capturing_frame = False
        self._resume_after_capture = False
        self._capture_file_snapshot = ""
        self._pending_init_load = None
        self._pending_load_wait_stop = None
        self._cancel_deferred_audio_background()
        self._cancel_and_release_spectrum()
        if self._media_load_task is not None:
            self._media_load_task.request_cancel()
            self._media_load_task = None
        self._media_ready = False
        self._is_buffering = False
        self._audio_hot_switching = False
        self._duration = 0.0
        self._current_position = 0.0
        self._pending_seek_value = None
        self._last_seek_sent_pos = None
        self._seek_debounce_timer.stop()
        if self._mpv_manager:
            stop_task = _ManagerStopTask(self._mpv_manager, self._component_id)
            self._pending_stop_task = stop_task
            thread_pools.pool("interactive").start(stop_task)
        self._loading_spinner.setVisible(False)
        self._player_bar.reset_playback()
        self._placeholder.setText("拖放视频文件或选择文件以播放")
        self._stack.setCurrentIndex(1)  # Show overlay
        self._sync_capture_button_state()

    def _capture_playback_snapshot(self) -> Optional[Dict[str, Any]]:
        """采集当前播放快照（复用给最小化隐藏、布局切换与托盘挂起）。"""
        if self._hide_suspend_state is not None:
            return dict(self._hide_suspend_state)
        if self._layout_switch_suspend_state is not None:
            return dict(self._layout_switch_suspend_state)
        if not self._current_file:
            return None
        # 若既未就绪又无在途加载（如已停止/加载报错），不保存无效快照避免恢复时误重载
        if not self._media_ready:
            if self._media_load_task is not None or self._pending_init_load is not None:
                return {
                    "file": self._current_file,
                    "is_audio": bool(self._current_media_is_audio),
                    "position": 0.0,
                    "was_playing": True,
                }
            return None
        position = float(self._current_position or 0.0)
        was_playing = False
        if self._mpv_manager is not None:
            try:
                cached = float(self._mpv_manager.get_position() or 0.0)
                if cached > 0.0:
                    position = cached
            except Exception:  # noqa: BLE001 - 读取失败回退本地缓存
                pass
            try:
                was_playing = bool(self._mpv_manager.is_playing()) and not bool(
                    self._mpv_manager.is_paused()
                )
            except Exception:  # noqa: BLE001 - 状态读取失败按暂停处理
                was_playing = False
        return {
            "file": self._current_file,
            "is_audio": bool(self._current_media_is_audio),
            "position": max(0.0, position),
            "was_playing": was_playing,
        }

    def _restore_playback_snapshot(self, state: Optional[Dict[str, Any]]) -> bool:
        """按快照恢复视频/音频预览（含文件、进度、播放/暂停态与句柄校正）。"""
        if not state:
            return False
        file_path = state.get("file") or ""
        if not file_path or not os.path.exists(file_path):
            return False
        # 迁移/最小化可能重建了视频面原生窗口：恢复前兜底校正 MPV 绑定
        try:
            if (
                self._is_mpv_embedded
                and self._video_surface.internalWinId()
                and self._mpv_manager is not None
                and self._mpv_manager.is_initialized()
            ):
                win_id = int(self._video_surface.winId())
                if win_id != getattr(self, "_embedded_win_id", 0):
                    self._embedded_win_id = win_id
                    self._mpv_manager.set_window_id(
                        win_id, component_id=self._component_id
                    )
        except Exception:  # noqa: BLE001 - 绑定校正失败不阻塞恢复
            pass
        self.prepare_resume_playback(state)
        try:
            loaded = self.set_file(
                file_path, is_audio=bool(state.get("is_audio"))
            )
        except Exception as exc:  # noqa: BLE001 - 加载异常仅告警并丢弃快照
            warning(f"恢复播放加载失败: {exc}")
            loaded = False
        if not loaded:
            self._layout_switch_resume_pending = None
        return bool(loaded)

    def capture_playback_state(self) -> Optional[Dict[str, Any]]:
        """对外暴露当前播放快照（供托盘挂起/恢复使用）。"""
        return self._capture_playback_snapshot()

    def prepare_resume_playback(self, state: Optional[Dict[str, Any]]) -> None:
        """登记下一次 ``set_file`` 加载完成后需应用的恢复快照（一次性）。"""
        if not state:
            self._layout_switch_resume_pending = None
            return
        file_path = state.get("file") or ""
        if not file_path:
            self._layout_switch_resume_pending = None
            return
        self._layout_switch_resume_pending = {
            "file": os.path.normcase(os.path.abspath(file_path)),
            "position": max(0.0, float(state.get("position") or 0.0)),
            "was_playing": bool(state.get("was_playing")),
        }

    def suspend_for_layout_switch(self) -> None:
        """布局切换前挂起播放：记录快照后停止（防 MPV 子窗跨父级迁移闪烁）。

        快照包含当前文件、音/视类别、播放进度与播放/暂停态；随后执行
        ``stop_playback`` 停止渲染。切换完成后由
        ``resume_after_layout_switch`` 原样恢复（切换失败回滚时同样恢复）。
        过渡期间重复调用（恢复尚未执行）时复用首份快照直接返回。
        """
        if self._layout_switch_suspend_state is not None:
            # 已在挂起中（恢复尚未执行）：复用首份快照，避免重复停止把播放态误记为暂停
            return
        state = self._capture_playback_snapshot()
        self._hide_suspend_state = None
        self._layout_switch_suspend_state = state
        self.stop_playback()

    def resume_after_layout_switch(self) -> None:
        """布局切换后恢复挂起的视频/音频预览（还原文件、进度与播放态）。

        重新加载原文件，并在 ``fileLoaded`` 后按快照还原进度与暂停态；
        恢复前兜底校正迁移后可能变化的视频面原生窗口绑定；无挂起快照
        或文件已不存在时静默跳过。
        """
        state = self._layout_switch_suspend_state
        self._layout_switch_suspend_state = None
        if not state:
            return
        self._restore_playback_snapshot(state)

    # ── 内部方法 ──

    def _init_ui(self) -> None:
        """构建 UI：视频表面 + 占位覆盖层 + StyledPlayerBar"""
        # 可聚焦以接收键盘快捷操作（空格/方向键/数字键等）
        self.setFocusPolicy(Qt.StrongFocus)

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # 顶栏（48px，与图片/PDF/文本/字体预览器对齐，实现 unified_action_host 协议）
        self._top_bar = PreviewToolbarFrame(self)
        self._top_bar.setObjectName("VideoPlayerTopBar")
        self._top_bar.setFixedHeight(48)
        capture_icon = icons_dir() / "screenshot.svg"
        self._capture_frame_btn = StyledButton(
            "",
            variant="ghost",
            size="sm",
            icon=str(capture_icon) if capture_icon.exists() else "",
        )
        self._capture_frame_btn.setObjectName("VideoCaptureFrameButton")
        self._capture_frame_btn.setFixedSize(32, 32)
        self._capture_frame_btn.setToolTip("截取当前帧")
        self._capture_frame_btn.setEnabled(False)
        self._capture_frame_btn.clicked.connect(self.capture_current_frame)
        self._top_bar.add_leading(self._capture_frame_btn)
        self._top_bar.set_overflow_label(self._capture_frame_btn, "截取当前帧")
        main_layout.addWidget(self._top_bar)

        # Stacked layout: 0=video_surface, 1=overlay, 2=audio_surface
        self._stack = QStackedLayout()

        # ── 视频渲染表面（index 0）──
        self._video_surface = QWidget(self)
        register_widget_qss(self._video_surface,("background-color: #000;"))
        self._video_surface.setFocusPolicy(Qt.NoFocus)
        self._stack.addWidget(self._video_surface)

        # ── 占位覆盖层（index 1，未播放/加载中/缓冲中显示）──
        self._overlay = QWidget()
        register_widget_qss(self._overlay,("background-color: #1a1a1a;"))
        overlay_layout = QVBoxLayout(self._overlay)
        overlay_layout.setAlignment(Qt.AlignCenter)
        overlay_layout.setSpacing(16)

        # 加载/缓冲圆环（仅进行中状态显示）
        self._loading_spinner = StyledLoading(size="lg")
        self._loading_spinner.setVisible(False)
        overlay_layout.addWidget(self._loading_spinner, 0, Qt.AlignCenter)

        # 提示文字
        self._placeholder = QLabel("拖放视频文件或选择文件以播放")
        self._placeholder.setAlignment(Qt.AlignCenter)
        register_widget_qss(self._placeholder,(
            f"color: {tm.mid.name()}; font-size: 14px; background: transparent;"
        ))
        overlay_layout.addWidget(self._placeholder)

        # 选择文件按钮（仅 standalone 模式）
        self._browse_btn = None
        if self._standalone:
            self._browse_btn = QPushButton("选择文件")
            self._browse_btn.setFixedSize(140, 36)
            self._browse_btn.setCursor(Qt.PointingHandCursor)
            btn_text = tm.mid.name()
            btn_hover_text = tm.text.name()
            btn_bg = tm.fill.name()
            btn_border = tm.alpha_of(tm.mid, 30).name()
            register_widget_qss(self._browse_btn,(f"""
                QPushButton {{
                    background: transparent;
                    border: 1px solid {btn_border};
                    border-radius: 8px;
                    color: {btn_text};
                    font-size: 13px;
                    font-family: 'Microsoft YaHei UI', 'Segoe UI', sans-serif;
                    padding: 0 16px;
                }}
                QPushButton:hover {{
                    background: {btn_bg};
                    color: {btn_hover_text};
                    border: 1px solid {tm.mid.name()};
                }}
                QPushButton:pressed {{
                    background: {btn_bg};
                }}
            """))
            self._browse_btn.clicked.connect(self._on_browse_file)
            overlay_layout.addWidget(self._browse_btn, alignment=Qt.AlignCenter)

        self._stack.addWidget(self._overlay)

        # ── 音频渲染表面（index 2，音频模式时代替视频窗口）──
        self._audio_surface = QWidget()
        # 音频表面承载流体层或封面模糊层（二选一，按设置切换），不再提供
        # 独立的纯色底板，避免背景层边缘未覆盖时露出不一致的白色/黑色线条。
        self._audio_surface.setAttribute(Qt.WA_TranslucentBackground, True)
        self._audio_surface.setAttribute(Qt.WA_NoSystemBackground, True)
        self._audio_surface.setAutoFillBackground(False)
        register_widget_qss(self._audio_surface,("background: transparent;"))
        audio_layout = QGridLayout(self._audio_surface)
        audio_layout.setContentsMargins(0, 0, 0, 0)
        audio_layout.setSpacing(0)

        self._fluid_background = StyledFluidBackground(self._audio_surface)
        self._aurora_background = StyledAuroraBackground(self._audio_surface)
        self._aurora_background.set_spectrum_provider(self._sample_live_spectrum_frame)
        self._cover_background = StyledCoverBackground(self._audio_surface)
        self._music_info_panel = StyledMusicInfoPanel(self._audio_surface)

        # 背景共享同一单元格（按设置切换可见性）。信息面板作为浮动覆盖层
        # 直接挂载在 _audio_surface 上，不参与 QGridLayout 最小尺寸计算，
        # 避免小预览区时反向挤压主布局分隔条产生比例闪烁。
        audio_layout.addWidget(self._cover_background, 0, 0)
        audio_layout.addWidget(self._fluid_background, 0, 0)
        audio_layout.addWidget(self._aurora_background, 0, 0)
        self._music_info_panel.raise_()
        self._cover_background.setVisible(False)
        self._aurora_background.setVisible(False)

        # 监听音频预览区及各背景层的点击/双击事件（双击切换播放/暂停）
        for _surface in (
            self._audio_surface,
            self._fluid_background,
            self._aurora_background,
            self._cover_background,
        ):
            _surface.installEventFilter(self)

        self._audio_surface_index = self._stack.addWidget(self._audio_surface)

        main_layout.addLayout(self._stack, stretch=1)

        # 初始显示 overlay
        self._stack.setCurrentIndex(1)

        # 播放控制栏（固定 52px 高度）
        self._player_bar = StyledPlayerBar(
            current_time="00:00",
            total_time="00:00",
            progress=0.0,
            volume=0.7,
            current_speed="1.0x",
        )
        main_layout.addWidget(self._player_bar)

        # OSD 默认定位到视频表面顶部居中（音频模式在 _on_file_loaded 中更新目标）
        self._player_bar.set_osd_target(self._video_surface)

    def _init_mpv(self) -> None:
        """初始化 MPV 管理器"""
        self._mpv_manager = MPVManager()
        self._component_id = f"video_player_layout_{id(self)}"
        self._mpv_manager.register_component(self._component_id, "VideoPlayerLayout")
        # MPV 管理器在首次加载文件时惰性初始化
        self._is_mpv_embedded = False
        self._current_file = ""
        # 异步媒体加载状态：token 丢弃陈旧结果；cancel_event 阻止过期 load/play
        self._media_load_token: int = 0
        self._media_load_task: Optional[_MediaLoadTask] = None
        self._mpv_initializing: bool = False
        self._pending_init_load: Optional[tuple] = None
        self._media_ready: bool = False
        self._is_buffering: bool = False
        self._audio_hot_switching: bool = False
        self._current_media_is_audio = False
        self._fluid_background_loaded: bool = False
        self._aurora_background_loaded: bool = False
        # 错峰延迟加载 GPU 动态背景（先起播 + 展示封面与文字，稍后平滑淡入动画）
        self._audio_bg_defer_token: int = 0
        self._audio_bg_defer_effect: str = ""
        self._audio_bg_defer_timer = QTimer(self)
        self._audio_bg_defer_timer.setSingleShot(True)
        self._audio_bg_defer_timer.timeout.connect(self._on_deferred_audio_bg_timeout)
        # 音频播放背景效果："fluid"（流体） | "aurora"（极光光谱） | "cover"（模糊封面）
        self._audio_background_effect: str = "fluid"
        # 动态音频背景帧率："auto"（跟随屏幕刷新率） | "120" | "60" | "45" | "30" | "15" | "static"
        self._audio_background_fps: str = "auto"
        self._duration = 0.0
        self._current_position = 0.0
        self._current_speed = 1.0
        # 长按临时倍速状态机（布局级单实例，press / release 共享 _prev）
        self._temp_speed = _TempSpeed(self)
        # 进度显示初始化的重试计数（每次文件加载重置，见 _on_file_loaded）
        self._progress_init_attempts = 0

        # 进度条交互节流控制：拖动期间以 120ms 节流实时预览帧，松手时立即提交最终精准 seek
        self._user_interacting = False
        self._pending_seek_value: Optional[float] = None
        self._last_seek_sent_pos: Optional[float] = None
        self._seek_debounce_timer = QTimer(self)
        self._seek_debounce_timer.setSingleShot(True)
        self._seek_debounce_timer.setInterval(120)
        self._seek_debounce_timer.timeout.connect(self._flush_pending_seek)

        # 音量拖动合并控制：滑块 valueChanged 每一步都会让 UI 线程同步等待
        # MPV 串行队列往返；用尾沿防抖把拖动期 N 次调节合并为 1 次，最终值
        # 仍会到达（停止播放前会强制冲刷，见 stop_playback）。
        self._pending_volume_value: Optional[int] = None
        self._volume_apply_timer = QTimer(self)
        self._volume_apply_timer.setSingleShot(True)
        self._volume_apply_timer.setInterval(50)
        self._volume_apply_timer.timeout.connect(self._flush_pending_volume)

        # 音频元数据任务令牌与在途任务引用（todo-30：每次音频加载自增，
        # 陈旧结果丢弃；持有任务引用防止 Python 包装器提前 GC 导致
        # 跨线程 queued 信号被拆除——沿 file_info_panel _tasks 模式）
        self._audio_meta_token = 0
        self._audio_meta_tasks: List["_AudioMetadataTask"] = []

        # 频谱预生成任务令牌与结果（仅极光模式按需延迟启动，低优 background 池执行）
        self._spectrum_token = 0
        self._spectrum_task: Optional["_SpectrumPrepareTask"] = None
        self._spectrum_result: Optional[Any] = None
        self._pending_spectrum_token: int = 0
        self._pending_spectrum_path: str = ""
        self._spectrum_defer_timer = QTimer(self)
        self._spectrum_defer_timer.setSingleShot(True)
        self._spectrum_defer_timer.timeout.connect(self._on_spectrum_defer_timeout)

        # 音轨/字幕轨采集任务令牌与在途任务引用（同 audio meta 模式：
        # 文件加载后后台取轨，切歌令牌递增丢弃陈旧结果）
        self._tracks_token = 0
        self._tracks_tasks: List["_MediaTracksTask"] = []

        # 静帧截取任务状态与偏好策略
        self._video_frame_pref_mode: str = "remember"
        self._capture_token: int = 0
        self._capturing_frame: bool = False
        self._resume_after_capture: bool = False
        self._capture_file_snapshot: str = ""
        self._capture_tasks: List["_FrameCaptureTask"] = []
        self._active_frame_dialog: Optional[Any] = None

        # 布局切换与最小化/隐藏挂起/恢复状态
        self._layout_switch_suspend_state: Optional[Dict[str, Any]] = None
        self._layout_switch_resume_pending: Optional[Dict[str, Any]] = None
        self._hide_suspend_state: Optional[Dict[str, Any]] = None
        self._pending_stop_task: Optional[_ManagerStopTask] = None
        self._pending_load_auto_play: bool = True
        self._pending_load_wait_stop: Optional[_ManagerStopTask] = None

        # 注册快捷键处理器（区域 preview.media，全屏同样生效）
        self._register_shortcuts()

    def _embed_mpv_window(self) -> None:
        """将 MPV 窗口嵌入到 _video_surface"""
        if self._is_mpv_embedded or not self._mpv_manager:
            return

        # Ensure video surface is current before embedding
        self._stack.setCurrentIndex(0)

        self._video_surface.setAttribute(Qt.WA_DontCreateNativeAncestors, True)
        self._video_surface.setAttribute(Qt.WA_NativeWindow, True)

        win_id = int(self._video_surface.winId())
        # 监听自身 WinIdChange：顶层窗口重建（如切换背景效果）会销毁重建
        # 本原生子窗，旧 wid 失效，需标记下次加载时重新嵌入
        self._embedded_win_id = win_id
        self._video_surface.installEventFilter(self)
        if self._mpv_manager.is_initialized():
            embedded = self._mpv_manager.set_window_id(
                win_id, component_id=self._component_id
            )
            self._finish_mpv_embed(embedded)
        else:
            # P6.3：初始化改异步（原 ``initialize()`` 在主线程最长阻塞 10s）。
            # 仅对真实 MPVManager 走异步；测试替身（Mock）仍走同步语义，
            # 避免 Mock 自动生成 ``initialize_async`` 却永不回调。
            if isinstance(self._mpv_manager, _REAL_MPV_MANAGER_CLASS):
                self._mpv_manager.initialize_async(
                    lambda ok, w=win_id: self._on_mpv_initialized(ok, w),
                    initial_window_id=win_id,
                )
            else:
                self._finish_mpv_embed(
                    self._mpv_manager.initialize(initial_window_id=win_id)
                )

    def _finish_mpv_embed(self, embedded: bool) -> None:
        """嵌入成功后应用初始音量/倍速（同步与异步路径共用）。"""
        if not embedded or self._mpv_manager is None:
            return
        self._is_mpv_embedded = True
        self._mpv_manager.set_volume(70, component_id=self._component_id)
        self._mpv_manager.set_speed(
            self._current_speed, component_id=self._component_id
        )

    def _on_mpv_initialized(self, ok: bool, win_id: int) -> None:
        """异步初始化回调（令牌守卫：窗口已重建则放弃本次结果）。"""
        if not ok or self._mpv_manager is None:
            return
        try:
            current = int(self._video_surface.winId())
        except RuntimeError:
            return
        if current != win_id:
            return
        self._finish_mpv_embed(True)

    def _media_preview_surfaces(self) -> tuple:
        """返回支持点击聚焦与双击播放/暂停的媒体预览表面集合。"""
        return tuple(
            w
            for w in (
                getattr(self, "_video_surface", None),
                getattr(self, "_audio_surface", None),
                getattr(self, "_fluid_background", None),
                getattr(self, "_aurora_background", None),
                getattr(self, "_cover_background", None),
            )
            if w is not None
        )

    def eventFilter(self, watched, event) -> bool:
        """检测视频面原生句柄变化（顶层重建导致）及预览区点击/双击交互。"""
        if watched is getattr(self, "_video_surface", None) and event.type() == QEvent.Type.WinIdChange:
            new_id = int(self._video_surface.winId()) if self._video_surface.internalWinId() else 0
            if self._is_mpv_embedded and new_id and new_id != getattr(self, "_embedded_win_id", 0):
                self._embedded_win_id = new_id
                if self._mpv_manager and self._mpv_manager.is_initialized():
                    self._mpv_manager.set_window_id(new_id, component_id=self._component_id)
        if watched in self._media_preview_surfaces():
            etype = event.type()
            # 点击预览表面时把键盘焦点交还给本组件，保证空格/方向键等快捷操作能送达
            if etype == QEvent.Type.MouseButtonPress:
                self.setFocus()
            # 鼠标左键双击预览区域切换播放/暂停
            elif (
                etype == QEvent.Type.MouseButtonDblClick
                and hasattr(event, "button")
                and event.button() == Qt.LeftButton
            ):
                self.toggle_play_pause()
                return True
        return super().eventFilter(watched, event)

    # ── 键盘快捷操作（注册表驱动，见 sopeek.core.shortcuts） ──────────

    def _register_shortcuts(self) -> None:
        """登记媒体预览区域的快捷键处理器。

        键位定义在 ``registry.py``（``preview.media.*``），此处只绑定
        具体方法。倍速键走「按下立即生效 + 长按释放回滚」的三态语义，
        由 ``SpeedShortcut`` 封装。
        """
        try:
            from sopeek.core.shortcuts import defer_call, shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.register_many(
                {
                    "preview.media.play_pause": self.toggle_play_pause,
                    "preview.media.seek_back": lambda: self.seek_backward(5.0),
                    "preview.media.seek_forward": lambda: self.seek_forward(5.0),
                    "preview.media.volume_up": lambda: self.volume_up(5),
                    "preview.media.volume_down": lambda: self.volume_down(5),
                    "preview.media.toggle_mute": self._toggle_mute,
                    "preview.media.fullscreen": lambda: defer_call(self._on_maxsize_toggle),
                },
                owner=self,
            )
            # 倍速：布局级单实例状态机，press / release 天然共享 _prev。
            for action_id, speed in (
                ("preview.media.speed_1", 1.0),
                ("preview.media.speed_2", 2.0),
                ("preview.media.speed_3", 3.0),
                ("preview.media.speed_half", 0.5),
            ):
                dispatcher.handlers.register(
                    f"{action_id}.press",
                    lambda s=speed: self.begin_temp_speed(s),
                    owner=self,
                )
                dispatcher.handlers.register(
                    f"{action_id}.release", self.end_temp_speed, owner=self
                )
        except Exception as exc:  # noqa: BLE001 - 快捷键登记失败不阻塞预览
            from sopeek.utils.app_logger import warning

            warning(f"媒体预览器快捷键登记失败: {exc}")

    def _unregister_shortcuts(self) -> None:
        """注销本预览器登记的快捷键处理器（幂等）。"""
        try:
            from sopeek.core.shortcuts import shortcut_dispatcher

            shortcut_dispatcher().handlers.unregister_owner(self)
        except Exception:  # noqa: BLE001 - 清理阶段忽略
            pass

    @property
    def current_speed(self) -> float:
        """当前播放倍速（长按倍速回滚用）。"""
        return float(getattr(self, "_current_speed", 1.0) or 1.0)

    def begin_temp_speed(self, speed: float) -> None:
        """倍速键按下：立即切速并常显倍速提示（长按期间不自动隐藏）。

        预览器自身与主窗口（选择器 / 储存池区域）两条委托路径都走这里，
        保证音频与视频、各焦点区域的倍速提示行为完全一致。

        Args:
            speed: 目标倍速。
        """
        self._temp_speed.press(speed)

    def end_temp_speed(self, long_pressed: bool) -> None:
        """倍速键松开：结束常显提示，长按回滚 / 短按保持。

        Args:
            long_pressed: 本次按下是否已达到长按阈值。
        """
        self._temp_speed.release(bool(long_pressed))

    def _toggle_mute(self) -> bool:
        """``M``：切换静音并显示 OSD。

        Returns:
            bool: 操作成功返回 True。
        """
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        muted = not self._mpv_manager.is_muted()
        ok = self._mpv_manager.set_muted(muted, component_id=self._component_id)
        if ok:
            self._player_bar.show_osd("静音" if muted else "取消静音")
        return ok

    def _on_maxsize_toggle(self) -> None:
        """``Ctrl+\\``：进入 / 退出播放器全屏（对称切换）。"""
        self._on_fullscreen_toggled(not self._fullscreen)

    def mousePressEvent(self, event) -> None:
        """点击预览区域（占位覆盖层等）时获取键盘焦点。"""
        super().mousePressEvent(event)
        self.setFocus()

    def toggle_play_pause(self) -> bool:
        """切换播放/暂停状态（键盘空格键），并显示 OSD 提示。

        Returns:
            bool: 操作是否成功
        """
        if not self._media_ready or not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        if self._mpv_manager.is_paused() or not self._mpv_manager.is_playing():
            result = self._mpv_manager.play(component_id=self._component_id)
            if result:
                self._player_bar.show_osd("播放")
            return result
        result = self._mpv_manager.pause(component_id=self._component_id)
        if result:
            self._player_bar.show_osd("暂停")
            if self._fullscreen:
                self._player_bar.reveal_float_bar()
        return result

    def seek_forward(self, seconds: float = 5.0) -> bool:
        """向前跳转指定秒数（键盘右方向键），并显示 seek 进度 OSD。

        Args:
            seconds: 跳转秒数，默认为 5 秒

        Returns:
            bool: 操作是否成功
        """
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        current_position = self._mpv_manager.get_position() or 0.0
        duration = self._mpv_manager.get_duration() or 0.0
        new_position = min(current_position + seconds, duration)
        result = self._mpv_manager.seek(new_position, component_id=self._component_id)
        if result:
            self._current_position = new_position
            if duration > 0:
                self._player_bar.set_current_time(self._format_time(new_position))
                self._player_bar.notify_seek_target(new_position, duration)
            self._player_bar.show_seek_osd(new_position, duration, "forward")
        return result

    def seek_backward(self, seconds: float = 5.0) -> bool:
        """向后跳转指定秒数（键盘左方向键），并显示 seek 进度 OSD。

        Args:
            seconds: 跳转秒数，默认为 5 秒

        Returns:
            bool: 操作是否成功
        """
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        current_position = self._mpv_manager.get_position() or 0.0
        duration = self._mpv_manager.get_duration() or 0.0
        new_position = max(current_position - seconds, 0.0)
        result = self._mpv_manager.seek(new_position, component_id=self._component_id)
        if result:
            self._current_position = new_position
            if duration > 0:
                self._player_bar.set_current_time(self._format_time(new_position))
                self._player_bar.notify_seek_target(new_position, duration)
            self._player_bar.show_seek_osd(new_position, duration, "backward")
        return result

    def volume_up(self, step: int = 5) -> bool:
        """增加音量（键盘上方向键），并显示音量 OSD。

        Args:
            step: 音量步进值，默认为 5

        Returns:
            bool: 操作是否成功
        """
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        current_volume = self._mpv_manager.get_volume() or 0
        new_volume = min(current_volume + step, 100)
        result = self._mpv_manager.set_volume(new_volume, component_id=self._component_id)
        if result:
            self._player_bar.show_osd(f"音量 {new_volume}%")
        return result

    def volume_down(self, step: int = 5) -> bool:
        """减少音量（键盘下方向键），并显示音量 OSD。

        Args:
            step: 音量步进值，默认为 5

        Returns:
            bool: 操作是否成功
        """
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        current_volume = self._mpv_manager.get_volume() or 0
        new_volume = max(current_volume - step, 0)
        result = self._mpv_manager.set_volume(new_volume, component_id=self._component_id)
        if result:
            self._player_bar.show_osd(f"音量 {new_volume}%")
        return result

    def set_speed(self, speed: float) -> bool:
        """设置播放倍速（键盘 1/2/3/` 键），并显示倍速 OSD。

        Args:
            speed: 播放倍速，如 0.5, 1.0, 2.0, 3.0

        Returns:
            bool: 操作是否成功
        """
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return False
        success = self._mpv_manager.set_speed(speed, component_id=self._component_id)
        if success:
            self._current_speed = speed
            self._player_bar.set_speed(f"{speed:.1f}x")
            self._player_bar.show_osd(f"{speed:.1f}x")
        return success

    def show_speed_osd_sticky(self, speed: float) -> None:
        """常显当前倍速（长按临时倍速期间）。

        视频路径上还有位置 / 状态等其它 OSD 写入，会覆盖或重启隐藏定时器，
        因此这里额外启动一个保持定时器周期性重申，保证长按期间始终可见。
        """
        self._sticky_speed = float(speed)
        try:
            self._player_bar.show_osd_sticky(f"{speed:.1f}x")
        except (AttributeError, RuntimeError):
            return
        timer = getattr(self, "_sticky_speed_timer", None)
        if timer is None:
            timer = QTimer(self)
            timer.setInterval(400)
            timer.timeout.connect(self._reassert_sticky_speed_osd)
            self._sticky_speed_timer = timer
        timer.start()

    def _reassert_sticky_speed_osd(self) -> None:
        """周期性重申常显倍速 OSD（覆盖其它 OSD 写入）。"""
        speed = getattr(self, "_sticky_speed", None)
        if speed is None:
            return
        try:
            self._player_bar.show_osd_sticky(f"{speed:.1f}x")
        except (AttributeError, RuntimeError):
            pass

    def hide_speed_osd(self) -> None:
        """结束常显倍速 OSD。"""
        self._sticky_speed = None
        timer = getattr(self, "_sticky_speed_timer", None)
        if timer is not None:
            timer.stop()
        try:
            self._player_bar.hide_osd()
        except (AttributeError, RuntimeError):
            pass

    def show_speed_osd(self, speed: float) -> None:
        """普通 2 秒倍速提示（短按松手后）。"""
        try:
            self._player_bar.show_osd(f"{speed:.1f}x")
        except (AttributeError, RuntimeError):
            pass

    def _connect_player_signals(self) -> None:
        """StyledPlayerBar → VideoPlayerLayout → MPVManager"""
        self._player_bar.play_paused.connect(self._on_play_pause)
        self._player_bar.progress_changed.connect(self._on_progress_seek)
        self._player_bar.progress_pressed.connect(self._on_progress_pressed)
        self._player_bar.progress_released.connect(self._on_progress_released)
        self._player_bar.volume_changed.connect(self._on_volume_change)
        self._player_bar.mute_changed.connect(self._on_mute_change)
        self._player_bar.speed_changed.connect(self._on_speed_change)
        self._player_bar.fullscreen_toggled.connect(self._on_fullscreen_toggled)
        # 设置弹窗：音轨/字幕切换 + 添加外部字幕
        self._player_bar.setting_changed.connect(self._on_player_setting_changed)
        self._player_bar.add_subtitle_requested.connect(
            self._on_add_subtitle_requested
        )

    def _connect_manager_signals(self) -> None:
        """MPVManager → StyledPlayerBar 状态同步"""
        if not self._mpv_manager:
            return
        self._mpv_manager.positionChanged.connect(self._on_position_changed)
        self._mpv_manager.stateChanged.connect(self._on_state_changed)
        self._mpv_manager.bufferingChanged.connect(self._on_buffering_changed)
        if hasattr(self._mpv_manager, "coreIdleChanged"):
            self._mpv_manager.coreIdleChanged.connect(self._on_core_idle_changed)
        self._mpv_manager.volumeChanged.connect(self._on_volume_changed)
        self._mpv_manager.mutedChanged.connect(self._on_muted_changed)
        self._mpv_manager.speedChanged.connect(self._on_speed_changed_from_mpv)
        self._mpv_manager.fileLoaded.connect(self._on_file_loaded)
        self._mpv_manager.fileEnded.connect(self._on_file_ended)

    def _connect_theme(self) -> None:
        """连接主题切换信号"""
        tm.theme_changed.connect(self._on_theme_changed)

    # ── Signal Handlers ──

    def _is_mpv_clock_stalled(self) -> bool:
        """判断当前播放时钟是否应冻结（未就绪 / 缓冲中 / mpv core-idle）。"""
        if not self._media_ready or self._is_buffering or self._mpv_manager is None:
            return True
        getter = getattr(self._mpv_manager, "is_core_idle", None)
        if callable(getter):
            try:
                val = getter()
                if isinstance(val, bool):
                    return val
            except Exception:  # noqa: BLE001 — 状态查询异常按未冻结降级
                pass
        return False

    def _on_position_changed(self, position: float, duration: float) -> None:
        """MPV 位置变化 → 喂入平滑播放时钟并按需更新时间显示。

        媒体尚未就绪（加载动画可见期间）或用户拖动进度条时不更新进度显示，
        避免预热阶段提前推进或与拖动手感冲突。
        """
        if not self._media_ready:
            return
        self._current_position = position
        self._duration = duration
        if not self._user_interacting:
            self._player_bar.set_current_time(self._format_time(position))
            self._player_bar.set_total_time(self._format_time(duration))
            if duration > 0:
                self._player_bar.sync_playback(position, duration)

    def _sync_audio_background_playback(self, playing: bool) -> None:
        """同步音频播放/暂停状态到流体与极光动态背景（平滑减速/恢复流速）。"""
        active = bool(playing)
        for bg in (self._fluid_background, self._aurora_background):
            if bg is not None and hasattr(bg, "set_playback_active"):
                bg.set_playback_active(active)

    def _on_state_changed(self, state: MPVState) -> None:
        """MPV 状态变化 → 更新暂停/播放按钮（媒体就绪前忽略预热期状态）。"""
        if not self._media_ready:
            return
        is_playing = state.is_playing and not state.is_paused
        self._player_bar.set_clock_paused(self._is_mpv_clock_stalled())
        self._player_bar.set_playing(is_playing)
        self._sync_audio_background_playback(is_playing)

    def _on_buffering_changed(self, is_buffering: bool) -> None:
        """MPV 缓存缓冲状态变化 → 显示/隐藏「正在缓冲…」圆环并同步时钟冻结。

        仅在媒体已就绪后响应（加载阶段由加载遮罩负责）；切页幂等，
        快速抖动时不会反复重建控件。

        Args:
            is_buffering: ``True`` 表示 mpv ``paused-for-cache`` 生效。
        """
        if not self._media_ready:
            return
        self._is_buffering = bool(is_buffering)
        if self._is_buffering:
            self._player_bar.set_clock_paused(True)
            self._show_loading("正在缓冲…")
            return
        self._hide_loading(restore=True)
        stalled = self._is_mpv_clock_stalled()
        if not stalled and not self._user_interacting and self._mpv_manager is not None:
            duration = self._mpv_manager.get_duration()
            position = self._mpv_manager.get_position()
            if duration is not None and duration > 0:
                pos = float(position or 0.0)
                self._duration = duration
                self._current_position = pos
                self._player_bar.set_current_time(self._format_time(pos))
                self._player_bar.set_total_time(self._format_time(duration))
                self._player_bar.sync_playback(pos, duration)
        self._player_bar.set_clock_paused(stalled)

    def _on_core_idle_changed(self, is_core_idle: bool) -> None:
        """MPV ``core-idle`` 变化 → 精确对齐进度条时钟起停。

        视频完成加载（``FILE_LOADED``）到首帧实际开播（``PLAYBACK_RESTART``）
        之间、以及缓冲/seek 过渡期间 ``core-idle`` 为真；期间冻结墙钟外推，
        待真正起播瞬间硬对齐到当前播放位置再启动平滑推进。
        """
        if not self._media_ready:
            return
        stalled = bool(is_core_idle) or self._is_buffering
        if stalled:
            self._player_bar.set_clock_paused(True)
            return
        if not self._user_interacting and self._mpv_manager is not None:
            duration = self._mpv_manager.get_duration()
            position = self._mpv_manager.get_position()
            if duration is not None and duration > 0:
                pos = float(position or 0.0)
                self._duration = duration
                self._current_position = pos
                self._player_bar.set_current_time(self._format_time(pos))
                self._player_bar.set_total_time(self._format_time(duration))
                # 在时钟仍处于 paused 时同步锚点：非 seek 护城河场景会直接硬对齐到真实 pos
                self._player_bar.sync_playback(pos, duration)
        self._player_bar.set_clock_paused(False)

    def _on_volume_changed(self, volume: int) -> None:
        """MPV 音量变化 → 更新音量显示"""
        self._player_bar.set_volume(volume / 100.0)

    def _on_muted_changed(self, muted: bool) -> None:
        """MPV 静音变化 → 更新静音显示"""
        self._player_bar.set_muted(muted)

    def _on_speed_changed_from_mpv(self, speed: float) -> None:
        """MPV 倍速变化 → 更新倍速显示"""
        self._current_speed = speed
        speed_str = f"{speed:.1f}x"
        self._player_bar.set_speed(speed_str)

    def _on_play_pause(self, playing: bool) -> None:
        """播放/暂停按钮点击"""
        if not self._media_ready or not self._mpv_manager:
            self._player_bar.set_playing(False)
            self._sync_audio_background_playback(False)
            return
        if playing:
            self._mpv_manager.play(component_id=self._component_id)
        else:
            self._mpv_manager.pause(component_id=self._component_id)
        self._sync_audio_background_playback(bool(playing))

    def _on_progress_seek(self, value: float) -> None:
        """进度条拖动 — 以 120ms 节流向 mpv 发送实时预览 seek。

        拖动期间滑块位置完全跟随鼠标（平滑时钟暂停、忽略 mpv 位置回写），
        同时每隔 120ms 仅提交一次**最新**拖动位置切换画面，兼顾实时预览与
        mpv 内核保护。
        """
        self._pending_seek_value = value
        if self._user_interacting and self._duration > 0:
            position = value * self._duration
            self._player_bar.set_current_time(self._format_time(position))
            if not self._seek_debounce_timer.isActive():
                self._seek_debounce_timer.start()

    def _on_progress_pressed(self) -> None:
        """用户开始拖动进度条"""
        self._user_interacting = True
        self._last_seek_sent_pos = None
        self._seek_debounce_timer.stop()

    def _on_progress_released(self) -> None:
        """用户结束拖动进度条 → 立即提交最终精准 seek 并开启护城河"""
        self._user_interacting = False
        self._seek_debounce_timer.stop()
        self._flush_pending_seek(final=True)

    def _flush_pending_seek(self, final: bool = False) -> None:
        """提交待处理的 seek（拖动中节流预览 / 松手时精准落位）。"""
        if (
            self._pending_seek_value is None
            or not self._mpv_manager
            or not self._mpv_manager.is_initialized()
        ):
            if final and self._last_seek_sent_pos is not None and self._duration > 0:
                self._player_bar.notify_seek_target(self._last_seek_sent_pos, self._duration)
            return
        if self._duration <= 0:
            return

        seek_pos = self._pending_seek_value * self._duration
        self._pending_seek_value = None
        # 去重：与上次已发送的预览位置极近时不重复打扰 mpv 内核
        if (
            self._last_seek_sent_pos is not None
            and abs(seek_pos - self._last_seek_sent_pos) < (0.02 if final else 0.05)
        ):
            if final:
                self._player_bar.notify_seek_target(seek_pos, self._duration)
            return

        self._last_seek_sent_pos = seek_pos
        self._current_position = seek_pos
        self._player_bar.set_current_time(self._format_time(seek_pos))
        if final:
            self._player_bar.notify_seek_target(seek_pos, self._duration)
        self._mpv_manager.seek(seek_pos, component_id=self._component_id)

    def _on_volume_change(self, value: float) -> None:
        """音量调节（尾沿防抖合并，避免拖动期间每次事件一次 MPV 队列往返）。

        Args:
            value: 滑块音量（0.0–1.0）。
        """
        self._pending_volume_value = int(value * 100)
        self._volume_apply_timer.start()

    def _flush_pending_volume(self) -> None:
        """提交最后一次待处理的音量值。

        由尾沿防抖定时器或停止播放路径调用；无待处理值/管理器缺失时为空操作。
        """
        volume = self._pending_volume_value
        if volume is None:
            return
        self._pending_volume_value = None
        if not self._mpv_manager:
            return
        try:
            self._mpv_manager.set_volume(volume, component_id=self._component_id)
        except (RuntimeError, TypeError):
            # 管理器已释放/销毁：丢弃该次音量提交，不阻塞 UI
            pass

    def _on_mute_change(self, muted: bool) -> None:
        """静音切换"""
        self._mpv_manager.set_muted(muted, component_id=self._component_id)

    def _on_speed_change(self, speed_str: str) -> None:
        """倍速切换"""
        speed = float(speed_str.rstrip("x"))
        self._current_speed = speed
        self._mpv_manager.set_speed(speed, component_id=self._component_id)

    def _on_player_setting_changed(self, section: str, value: str) -> None:
        """设置弹窗音轨/字幕切换（section: "audio" | "subtitle"）。

        解析 track_id 为 int 后调用 MPVManager 对应接口；失败/异常仅记
        warning 日志不崩溃。切换成功后异步刷新一次轨道列表（选中态变化）。
        """
        if self._mpv_manager is None:
            return
        try:
            track_id = int(value)
        except (TypeError, ValueError):
            warning(f"无效的轨道ID: {value!r}")
            return

        try:
            if section == "audio":
                ok = self._mpv_manager.set_audio_track(
                    track_id, component_id=self._component_id
                )
            elif section == "subtitle":
                ok = self._mpv_manager.set_subtitle_track(
                    track_id, component_id=self._component_id
                )
            else:
                return
        except Exception as exc:  # noqa: BLE001 — mpv 任意异常不崩溃
            warning(f"切换轨道异常: section={section}, id={track_id}, {exc}")
            return

        if not ok:
            warning(f"切换轨道失败: section={section}, id={track_id}")
            return
        # 成功后异步刷新一次轨道列表（选中态/外部字幕可能变化）
        self._refresh_player_tracks()

    def _on_add_subtitle_requested(self) -> None:
        """设置弹窗「+ 添加…」：选择外部字幕文件并加载。"""
        if self._mpv_manager is None:
            return
        from PySide6.QtWidgets import QFileDialog

        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "添加字幕文件",
            "",
            "字幕文件 (*.srt *.ass *.ssa *.vtt *.sub *.idx);;所有文件 (*.*)",
        )
        if not file_path:
            return
        try:
            ok = self._mpv_manager.load_subtitle(
                file_path, component_id=self._component_id
            )
        except Exception as exc:  # noqa: BLE001 — mpv 任意异常不崩溃
            warning(f"加载字幕异常: {file_path}, {exc}")
            return
        if not ok:
            warning(f"加载字幕失败: {file_path}")
            return
        # 加载成功后异步刷新字幕轨列表
        self._refresh_player_tracks()

    # ── 音轨/字幕轨异步采集 ─────────────────────────────────────

    def _refresh_player_tracks(self) -> None:
        """异步刷新音轨/字幕轨列表（文件加载后 / 切换轨道后调用）。

        仅在 MPV 核心已初始化且预览器可见时执行；``get_*_tracks`` 是阻塞式
        查询，必须在后台线程取，避免卡 UI。任务携带自增 token，快速切换
        文件时陈旧结果直接丢弃。
        """
        if self._mpv_manager is None or not self._mpv_manager.is_initialized():
            return
        if not self.isVisible():
            return

        self._tracks_token += 1
        token = self._tracks_token
        task = _MediaTracksTask(self._mpv_manager, token)
        task.done.connect(self._on_tracks_loaded)
        task.done.connect(lambda *_: self._untrack_tracks_task(task))
        self._tracks_tasks.append(task)
        task.start()

    def _untrack_tracks_task(self, task: "_MediaTracksTask") -> None:
        """结果回传后从在途任务列表移除（释放引用，允许包装器回收）。"""
        try:
            if task in self._tracks_tasks:
                self._tracks_tasks.remove(task)
        except RuntimeError:
            pass

    def _on_tracks_loaded(
        self,
        token: int,
        audio_tracks: Any,
        subtitle_tracks: Any,
    ) -> None:
        """后台轨道采集结果回写（主线程）。

        令牌守卫：token 与当前自增值不一致时直接丢弃陈旧结果。
        映射为设置弹窗条目后写入 StyledPlayerBar 缓存（弹窗已打开时
        由 bar 立即刷新显示），字幕列表末尾追加「+ 添加…」项。
        """
        from shiboken6 import isValid as _isValid
        if not _isValid(self):
            return
        if token != self._tracks_token:
            return

        audio_items = self._map_track_items(audio_tracks, "音轨")
        subtitle_items = self._map_track_items(subtitle_tracks, "字幕")
        subtitle_items.append({"id": "add", "label": "+ 添加…", "is_add": True})
        self._player_bar.set_audio_tracks(audio_items)
        self._player_bar.set_subtitle_tracks(subtitle_items)

    @staticmethod
    def _format_track_label(track: Dict[str, Any], index: int, fallback_prefix: str) -> str:
        """把 mpv 轨道 dict 转为弹窗条目标签。

        优先 track title；否则用语言 + 编码/声道的可读信息拼接；两者
        皆无时回退 ``f"{fallback_prefix} {index + 1}"``（1 基序号）。
        """
        title = str(track.get("title") or "").strip()
        if title:
            return title
        parts: List[str] = []
        lang = str(track.get("lang") or "").strip()
        if lang:
            parts.append(lang)
        codec = str(track.get("codec") or "").strip()
        if codec:
            parts.append(codec)
        channels = track.get("audio_channels")
        if channels:
            parts.append(str(channels))
        if parts:
            return " ".join(parts)
        return f"{fallback_prefix} {index + 1}"

    @classmethod
    def _map_track_items(
        cls, tracks: Any, fallback_prefix: str
    ) -> List[Dict[str, Any]]:
        """mpv 轨道列表 → 设置弹窗条目列表。

        条目形如 ``{"id": int, "label": str, "selected": bool}``；
        非法/缺 id 的轨道条目跳过，``tracks`` 非列表时返回空列表。
        """
        items: List[Dict[str, Any]] = []
        if not isinstance(tracks, list):
            return items
        for index, track in enumerate(tracks):
            if not isinstance(track, dict):
                continue
            try:
                track_id = int(track.get("id"))
            except (TypeError, ValueError):
                continue
            items.append(
                {
                    "id": track_id,
                    "label": cls._format_track_label(track, index, fallback_prefix),
                    "selected": bool(track.get("selected")),
                }
            )
        return items

    def _on_fullscreen_toggled(self, fullscreen: bool) -> None:
        """全屏按钮点击 → 分离到独立 frameless 全屏窗口 + 浮动控制栏模式

        Args:
            fullscreen: True=进入全屏, False=退出全屏
        """
        if fullscreen:
            self._enter_fullscreen()
        else:
            self._exit_fullscreen()

    def _active_audio_background(self) -> Optional[QWidget]:
        """返回当前音频模式下处于激活状态的动态背景控件（流体或极光）。"""
        if self._audio_background_effect == "fluid":
            return self._fluid_background
        if self._audio_background_effect == "aurora":
            return self._aurora_background
        return None

    def _prepare_audio_bg_for_reparent(self) -> Optional[QWidget]:
        """进入/退出全屏前取消在途延迟加载并卸下 GPU 动态背景，立即切换为静态渐变过渡。"""
        self._cancel_deferred_audio_background()
        self._reparent_resume_token = getattr(self, "_reparent_resume_token", 0) + 1
        if not self._current_media_is_audio:
            return None
        bg = self._active_audio_background()
        if bg is not None and hasattr(bg, "prepare_for_reparent"):
            bg.prepare_for_reparent()
            return bg
        return None

    def _schedule_audio_bg_resume_after_reparent(self, bg: Optional[QWidget]) -> None:
        """全屏切换完成并稳定播放后，错峰重建 GPU 动态背景并从着色器内平滑淡入。"""
        if bg is None:
            return
        token = getattr(self, "_reparent_resume_token", 0) + 1
        self._reparent_resume_token = token

        def _resume() -> None:
            from shiboken6 import isValid as _isValid

            if token != getattr(self, "_reparent_resume_token", 0):
                return
            if not _isValid(self) or not _isValid(bg):
                return
            if self._active_audio_background() is not bg or not self._current_media_is_audio:
                return
            if getattr(bg, "_loaded", False):
                if hasattr(bg, "resume_after_reparent"):
                    bg.resume_after_reparent(fade_in=True)
            elif self.is_audio_mode:
                bg.load(fade_in=True)
                if bg is self._fluid_background:
                    self._fluid_background_loaded = True
                elif bg is self._aurora_background:
                    self._aurora_background_loaded = True

        QTimer.singleShot(self._REPARENT_BG_DEFER_MS, _resume)

    def _enter_fullscreen(self) -> None:
        """分离到独立 frameless 全屏窗口。"""
        if self._fullscreen_host is None:
            self._fullscreen_host = PreviewFullscreenHost()
            self._fullscreen_host.escapePressed.connect(
                lambda: self._on_fullscreen_toggled(False)
            )
            self._fullscreen_host.closed.connect(
                lambda: self._on_fullscreen_toggled(False)
            )
            # 全屏宿主失焦时立即隐藏已显示的浮动控制栏
            self._fullscreen_host.activated_changed.connect(
                self._on_fullscreen_host_active_changed
            )
        # 在 attach()/showFullScreen() 前卸下 GPU 动态背景，避免新顶层窗口同步
        # 调用 QRhiGraphicsPipeline.create() 长时间阻塞 UI 线程。
        deferred_bg = self._prepare_audio_bg_for_reparent()
        # attach() 会 reparent 本控件并触发 hideEvent；必须屏蔽其中的
        # stop_playback（否则音频页会停在加载遮罩、流体丢失）。
        self._suppress_hide_stop = True
        try:
            if not self._fullscreen_host.attach(self):
                return
            # 独立预览宿主是**新的顶层窗口**：必须在 showFullScreen() 建窗之前
            # 预热 RHI 合成后端。QRhiWidget 只在 QWindow 创建前已存在于层级中时
            # 才能拿到 QRhi；晚一步则音频模式的流体背景 initialize() 永不回调，
            # 宿主窗口里只剩一块纯色底（实测 ready=False / tex=None）。
            self._fullscreen_rhi_prewarm = prewarm_top_level_rhi(self._fullscreen_host)
            self._fullscreen_host.show_fullscreen()
            # 快捷键区域切到 fullscreen（宿主是独立顶层窗口，focusChanged 解析不到）
            from sopeek.core.shortcuts import enter_fullscreen_region

            enter_fullscreen_region()
            # 全屏切换会让 MPV 重新配置输出（可能瞬时 buffering），叠加层会把
            # stack 切到加载遮罩页；音频页不可见时流体 QRhiWidget 不会初始化，
            # 回到内嵌布局后就会残留一块与四周割裂的区域。这里主动恢复当前媒体页。
            self._restore_media_surface()
        finally:
            self._suppress_hide_stop = False
        # 同步控制栏全屏按钮状态（进入全屏 → 显示还原图标）
        self._player_bar.set_fullscreen(True)
        # 进入全屏后启用浮动控制栏（自动隐藏 + 动画），目标改为宿主所在屏幕
        screen = self._fullscreen_host.screen() or QApplication.primaryScreen()
        if screen:
            self._player_bar.enter_floating_mode(
                target_widget=self._current_preview_widget(),
                screen_geometry=screen.geometry(),
            )
            # 焦点守卫：全屏宿主失焦时禁止鼠标唤出浮动控制栏
            self._player_bar.set_float_focus_guard(self._allow_floating_bar_show)
        self._fullscreen = True
        self._sync_capture_button_state()
        self._schedule_audio_bg_resume_after_reparent(deferred_bg)

    def _exit_fullscreen(self) -> None:
        """退出全屏：还原回主窗口内嵌布局。"""
        if self._fullscreen_host is None:
            self._fullscreen = False
            return
        deferred_bg = self._prepare_audio_bg_for_reparent()
        self._player_bar.exit_floating_mode()
        self._player_bar.set_float_focus_guard(None)
        # 同步控制栏全屏按钮状态（退出全屏 → 显示全屏图标），
        # 覆盖 Esc / 宿主关闭等非按钮触发的退出链路（与旧版 set_detached(False) 一致）
        self._player_bar.set_fullscreen(False)
        # exit_fullscreen() 内部 detach/hide 同样会派生 hideEvent，屏蔽 stop_playback
        self._suppress_hide_stop = True
        try:
            self._fullscreen_host.exit_fullscreen()
            # 快捷键区域退回主窗口
            from sopeek.core.shortcuts import exit_fullscreen_region

            exit_fullscreen_region()
        finally:
            self._suppress_hide_stop = False
        self._fullscreen_host.deleteLater()
        self._fullscreen_host = None
        # 预热控件随宿主一起销毁，清引用避免后续误用失效包装器
        self._fullscreen_rhi_prewarm = None
        self._fullscreen = False
        self._sync_capture_button_state()
        self._schedule_audio_bg_resume_after_reparent(deferred_bg)

    def _allow_floating_bar_show(self) -> bool:
        """浮动控制栏可见性守卫回调。

        全屏宿主激活时允许显示；宿主失焦后禁止显示，仅当当前处于浮动岛
        交互链路中（光标在控制岛/弹窗上、拖动进度条、或活动窗口正是控制岛
        及其弹出菜单）时放行，避免点击控制岛按钮/弹窗时误隐藏。

        Returns:
            bool: True 允许显示，False 禁止显示
        """
        host = self._fullscreen_host
        if host is None or not host.isVisible():
            return False
        if host.isActiveWindow():
            return True
        if (
            self._player_bar.is_float_owned_window_active()
            or self._player_bar.is_float_interacting()
            or self._player_bar.is_float_cursor_in_bar_area()
        ):
            return True
        return False

    def _on_fullscreen_host_active_changed(self, active: bool) -> None:
        """全屏宿主激活状态变化：失焦时立即隐藏已显示的浮动控制栏。

        Args:
            active: 宿主是否获得激活
        """
        if active or not self._fullscreen:
            return
        # 正在控制岛/弹窗上操作或拖动进度条时不打断交互
        if (
            not self._player_bar.is_float_owned_window_active()
            and not self._player_bar.is_float_interacting()
            and not self._player_bar.is_float_cursor_in_bar_area()
        ):
            self._player_bar.hide_float_bar()

    def resizeEvent(self, event) -> None:
        """全屏宿主分辨率或屏幕几何变化时同步居中浮动控制岛。"""
        super().resizeEvent(event)
        if self._fullscreen and self._fullscreen_host is not None:
            screen = self._fullscreen_host.screen() or QApplication.primaryScreen()
            if screen is not None:
                self._player_bar.update_floating_geometry(screen.geometry())

    def _on_file_loaded(self, file_path: str) -> None:
        """文件加载完成 → 撤下加载圆环、切换渲染表面并同步权威播放进度。"""
        expected = os.path.normcase(os.path.abspath(self._current_file)) if self._current_file else ""
        actual = os.path.normcase(os.path.abspath(file_path)) if file_path else ""
        if expected and actual and expected != actual:
            debug(f"忽略过期 FILE_LOADED: {file_path}")
            return
        info(f"文件加载完成: {file_path}")
        self._media_ready = True
        self._is_buffering = False
        self._audio_hot_switching = False
        self._hide_loading(restore=False)
        # 文件加载成功后，确保 stack 切到对应的渲染表面。
        # 切换文件时 mpv 会先触发旧文件的 END_FILE，可能导致 stack 被切到 overlay，
        # 这里在 FILE_LOADED 时主动纠正，确保视频/音频表面可见。
        if self._current_media_is_audio:
            self._stack.setCurrentIndex(self._audio_surface_index)
            # 音频表面可见后立即展示封面/文字与零开销静态渐变，首次 GPU 动态背景
            # 错峰延迟拉起并渐进淡入，避免首帧与着色器编译竞争卡顿。
            self._apply_audio_background_layer(defer_initial_load=True)
            # 仅极光模式消费频谱：在起播后再错峰于低优 background 池启动，不抢占起播资源
            if self._audio_background_effect == "aurora":
                self._schedule_spectrum_prepare(
                    self._current_file or file_path,
                    delay_ms=self._SPECTRUM_DEFER_MS,
                )
        else:
            self._stack.setCurrentIndex(0)  # 视频表面
        # OSD 定位目标跟随当前渲染表面（音频模式 → 音频表面，视频模式 → 视频表面）
        self._player_bar.set_osd_target(self._current_preview_widget())
        # 布局切换恢复：文件加载完成后先按挂起快照还原进度与播放/暂停态
        resumed = self._apply_layout_switch_resume(file_path)
        # 立即用 mpv 权威状态对齐播放栏（消除加载结束到 200ms 延迟初始化之间的空白与跳动）
        self._sync_initial_progress_after_loaded(resumed)
        # 文件加载完成后异步设置循环模式（不阻塞 UI 线程）
        if self._mpv_manager:
            if hasattr(self._mpv_manager, "set_loop_async"):
                self._mpv_manager.set_loop_async("yes", component_id=self._component_id)
            else:
                self._mpv_manager.set_loop("yes", component_id=self._component_id)
        # 后台采集音轨/字幕轨并填充设置弹窗（阻塞式查询，不进 UI 线程）
        self._refresh_player_tracks()
        self._sync_capture_button_state()

    def _sync_initial_progress_after_loaded(
        self, resumed: Optional[Dict[str, Any]] = None
    ) -> None:
        """在 ``FILE_LOADED`` 时刻用 mpv 权威状态初始化播放栏进度与时钟。

        若此时时长尚未就绪，则按当前加载令牌调度 ``_initialize_progress_display``
        延迟重试；一旦就绪立即硬对齐，避免滑块与真实画面产生偏差或回跳。
        """
        if self._mpv_manager is None:
            return
        duration = self._mpv_manager.get_duration()
        position = self._mpv_manager.get_position()
        if resumed is not None:
            is_playing = bool(resumed.get("was_playing"))
        else:
            is_playing = bool(self._mpv_manager.is_playing()) and not bool(
                self._mpv_manager.is_paused()
            )
        stalled = self._is_mpv_clock_stalled() or (not is_playing)
        self._player_bar.set_clock_paused(stalled)
        self._player_bar.set_playing(is_playing)
        self._sync_audio_background_playback(is_playing)
        if duration is not None and duration > 0:
            pos = float(resumed.get("position") or 0.0) if resumed else float(position or 0.0)
            self._duration = duration
            self._current_position = pos
            self._player_bar.set_current_time(self._format_time(pos))
            self._player_bar.set_total_time(self._format_time(duration))
            if resumed and pos > 0.0:
                self._player_bar.notify_seek_target(pos, duration)
            else:
                self._player_bar.sync_playback(
                    pos, duration, playing=is_playing, force_snap=True
                )
            return
        # 时长尚未就绪：重置重试计数并携带加载令牌延迟重试
        self._progress_init_attempts = 0
        token = self._media_load_token
        QTimer.singleShot(200, lambda t=token: self._initialize_progress_display(t))

    def _apply_layout_switch_resume(self, file_path: str) -> Optional[Dict[str, Any]]:
        """文件加载完成后应用布局切换恢复快照（进度/暂停态；一次性）。

        仅当加载文件与挂起快照路径一致时生效；加载其他文件（用户抢先
        切换等）视为恢复被抢占，快照直接作废丢弃。

        Returns:
            成功应用时返回快照字典 ``{"position", "was_playing"}``，否则 ``None``。
        """
        pending = self._layout_switch_resume_pending
        if not pending:
            return None
        try:
            loaded = os.path.normcase(os.path.abspath(file_path or ""))
        except Exception:  # noqa: BLE001 - 路径规范化失败则作废快照
            loaded = ""
        if loaded != pending.get("file"):
            self._layout_switch_resume_pending = None
            return None
        self._layout_switch_resume_pending = None
        if self._mpv_manager is None:
            return None
        position = float(pending.get("position") or 0.0)
        if position > 0.0:
            self._mpv_manager.seek(position, component_id=self._component_id)
        if not pending.get("was_playing"):
            self._mpv_manager.pause(component_id=self._component_id)
        return pending

    def _on_file_ended(self, reason: int) -> None:
        """播放结束"""
        # REDIRECT 表示 loadfile 替换了当前文件（切换到下一个视频），
        # 新文件的 FILE_LOADED 事件会随后到达并刷新 UI。
        if reason == MpvEndFileReason.REDIRECT:
            debug("文件被 loadfile 替换（REDIRECT），跳过 overlay 切换")
            return
        self._player_bar.set_playing(False)
        self._sync_audio_background_playback(False)
        if self._fullscreen:
            self._player_bar.reveal_float_bar()
        debug(f"播放结束, 原因码: {reason}")

    def _on_browse_file(self) -> None:
        """打开文件对话框选择播放文件（仅 standalone 模式）"""
        from PySide6.QtWidgets import QFileDialog
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择播放文件",
            "",
            PLAYABLE_FILE_FILTER,
        )
        if file_path:
            self.set_file(file_path, is_audio=_is_audio_file(file_path))

    def _on_theme_changed(self, theme_name: str) -> None:
        """主题变更时刷新样式"""
        self._player_bar.update()

    # ── 心跳轮询 ──

    def _heartbeat_sync(self) -> None:
        """心跳轮询：MPV positionChanged 信号丢帧时的保底更新

        每 100ms（墙钟周期，与帧率无关）由 HeartbeatManager 调用，读取 MPV
        缓存的位置/时长，确保进度条始终平滑更新（参考旧的 VideoPlayer._heartbeat_sync）。
        媒体加载完成前不触发同步；若缓存位置/时长未变化且播放栏已有有效时长，
        不重复喂入陈旧缓存位置（避免把平滑时钟锚点拉回过去引起抖动）。
        """
        if not self._media_ready:
            return
        if not self._mpv_manager or not self._mpv_manager.is_initialized():
            return
        if self._user_interacting:
            return
        self._player_bar.set_clock_paused(self._is_mpv_clock_stalled())
        duration = self._mpv_manager.get_duration()
        position = self._mpv_manager.get_position()
        if duration is not None and duration > 0:
            pos = float(position or 0.0)
            changed = (
                self._player_bar._smooth_duration <= 0
                or abs(pos - self._current_position) > 1e-4
                or abs(duration - self._duration) > 1e-4
            )
            if not changed:
                return
            self._duration = duration
            self._current_position = pos
            self._player_bar.set_current_time(self._format_time(pos))
            self._player_bar.set_total_time(self._format_time(duration))
            self._player_bar.sync_playback(pos, duration)

    # ── 工具方法 ──

    def _initialize_progress_display(self, token: Optional[int] = None) -> None:
        """初始化进度显示（参考旧 VideoPlayer._initialize_progress_display）

        文件加载后延迟调用，确保 MPV 已准备好时长信息。
        时长尚未就绪时每 200ms 重试，最多 ``_PROGRESS_INIT_MAX_ATTEMPTS``
        次（5s）后放弃——修复此前无限重试在文件永不就绪时持续挂任务的
        问题（审查 3.1#25）；放弃后进度更新由 ``_heartbeat_sync`` 轮询兜底。
        """
        if not self._media_ready or not self._mpv_manager:
            return
        if token is not None and token != self._media_load_token:
            return

        from shiboken6 import isValid as _isValid
        if not _isValid(self):
            return

        attempts = self._progress_init_attempts + 1
        self._progress_init_attempts = attempts

        try:
            duration = self._mpv_manager.get_duration()
            position = self._mpv_manager.get_position()
            if duration is not None and duration > 0:
                pos = float(position or 0.0)
                self._duration = duration
                self._current_position = pos
                self._player_bar.set_current_time(self._format_time(pos))
                self._player_bar.set_total_time(self._format_time(duration))
                self._player_bar.set_clock_paused(self._is_mpv_clock_stalled())
                self._player_bar.sync_playback(
                    pos,
                    duration,
                    force_snap=self._player_bar._smooth_duration <= 0,
                )
                debug(f"进度显示已初始化: position={pos}, duration={duration}")
            elif attempts < self._PROGRESS_INIT_MAX_ATTEMPTS:
                QTimer.singleShot(
                    200, lambda t=token: self._initialize_progress_display(t)
                )
            else:
                debug(
                    f"进度显示初始化放弃：{attempts} 次重试后仍未拿到有效时长，"
                    "交由心跳轮询兜底"
                )
        except Exception as e:
            warning(f"初始化进度显示失败: {e}")
            if attempts < self._PROGRESS_INIT_MAX_ATTEMPTS:
                QTimer.singleShot(
                    200, lambda t=token: self._initialize_progress_display(t)
                )

    #: 进度显示初始化最大重试次数（25 × 200ms = 5s，超时放弃；见审查 3.1#25）
    _PROGRESS_INIT_MAX_ATTEMPTS = 25

    @staticmethod
    def _format_time(seconds: float) -> str:
        """格式化时间显示（秒 → MM:SS）"""
        if seconds < 0:
            seconds = 0
        total_secs = int(seconds)
        mins = total_secs // 60
        secs = total_secs % 60
        return f"{mins:02d}:{secs:02d}"


if __name__ == "__main__":
    # 直接执行本文件（``python <path>/video_player_layout.py``）时，解释器
    # 只知道脚本自身目录，``sopeek.*`` 不可导入。路径一律由 _paths 推导，
    # 不再按目录层级数 parents[N]。
    try:
        import sopeek  # noqa: F401
    except ImportError:
        import sys as _sys
        from pathlib import Path as _Path

        _src = _Path(__file__).resolve()
        while _src.name and not (_src / "sopeek" / "__init__.py").is_file():
            _src = _src.parent
        if str(_src) not in _sys.path:
            _sys.path.insert(0, str(_src))

    from PySide6.QtWidgets import QApplication, QWidget, QVBoxLayout

    app = QApplication(sys.argv)

    # 原生窗口（无 FramelessWindowHint，无 Mica）
    window = QWidget()
    window.setWindowTitle("视频播放器 (独立测试)")
    window.resize(960, 600)

    # 居中显示
    screen = app.primaryScreen().geometry()
    x = (screen.width() - 960) // 2 + screen.x()
    y = (screen.height() - 600) // 2 + screen.y()
    window.move(x, y)

    player = VideoPlayerLayout(window, standalone=True)
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(player)

    # 先显示宿主窗口，再创建/绑定 native 视频表面，避免隐藏宿主下的
    # WA_NativeWindow 子控件在 Windows 上短暂成为独立顶层窗口。
    window.show()

    if len(sys.argv) > 1:
        file_path = sys.argv[1]
        if not _is_supported_media_file(file_path):
            player._placeholder.setText("不支持的文件格式，请选择音频或视频文件")
            player._stack.setCurrentIndex(1)
        else:
            loaded = player.set_file(file_path, is_audio=_is_audio_file(file_path))
            if not loaded:
                player._placeholder.setText("无法加载文件，请检查路径或格式")
                player._stack.setCurrentIndex(1)
    else:
        player._placeholder.setText("拖放播放文件或选择文件以播放")
        player._stack.setCurrentIndex(1)

    sys.exit(app.exec())
