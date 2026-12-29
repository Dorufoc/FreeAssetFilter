#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

MPV播放器核心模块
基于libmpv实现高性能视频播放功能，提供完全独立的线程架构，内部闭环，避免DLL冲突
"""

import os
import sys
import ctypes
import threading
import queue
from ctypes import c_void_p, c_int64, c_double, c_char_p, POINTER, Structure, byref
from typing import Optional, Dict, Any, List, Tuple, Union
from enum import IntEnum

from PySide6.QtCore import QMetaObject, QObject, Qt, Signal, Slot

# 导入日志模块
from sopeek.utils.app_logger import info, debug, warning, error, exception_details, sanitize_path
from sopeek.core.managers.heartbeat_manager import HeartbeatManager
from sopeek.utils.path_utils import validate_dll_path, get_safe_dll_paths

# 导入 mpv DLL 路径解析（定位到 core/native/bin/）
from sopeek._paths import native_bin_dir


class MpvErrorCode(IntEnum):
    """MPV错误码枚举"""
    SUCCESS = 0
    EVENT_QUEUE_FULL = -1
    NOMEM = -2
    UNINITIALIZED = -3
    INVALID_PARAMETER = -4
    OPTION_NOT_FOUND = -5
    OPTION_FORMAT = -6
    OPTION_ERROR = -7
    PROPERTY_NOT_FOUND = -8
    PROPERTY_FORMAT = -9
    PROPERTY_UNAVAILABLE = -10
    PROPERTY_ERROR = -11
    COMMAND = -12
    LOADING_FAILED = -13
    AO_INIT_FAILED = -14
    VO_INIT_FAILED = -15
    NOTHING_TO_PLAY = -16
    UNKNOWN_FORMAT = -17
    UNSUPPORTED = -18
    NOT_IMPLEMENTED = -19
    GENERIC = -20


class MpvEventId(IntEnum):
    """MPV事件ID枚举"""
    NONE = 0
    SHUTDOWN = 1
    LOG_MESSAGE = 2
    GET_PROPERTY_REPLY = 3
    SET_PROPERTY_REPLY = 4
    COMMAND_REPLY = 5
    START_FILE = 6
    END_FILE = 7
    FILE_LOADED = 8
    CLIENT_MESSAGE = 16
    VIDEO_RECONFIG = 17
    AUDIO_RECONFIG = 18
    SEEK = 20
    PLAYBACK_RESTART = 21
    PROPERTY_CHANGE = 22
    QUEUE_OVERFLOW = 24
    HOOK = 25


class MpvFormat(IntEnum):
    """MPV数据格式枚举"""
    NONE = 0
    STRING = 1
    OSD_STRING = 2
    FLAG = 3
    INT64 = 4
    DOUBLE = 5
    NODE = 6
    NODE_ARRAY = 7
    NODE_MAP = 8
    BYTE_ARRAY = 9


class MpvEndFileReason(IntEnum):
    """MPV文件结束原因枚举"""
    EOF = 0
    STOP = 2
    QUIT = 3
    ERROR = 4
    REDIRECT = 5


class MpvEventProperty(Structure):
    """MPV属性事件结构体"""
    _fields_ = [
        ("name", c_char_p),
        ("format", ctypes.c_int),
        ("data", c_void_p),
    ]


class MpvEventEndFile(Structure):
    """MPV文件结束事件结构体"""
    _fields_ = [
        ("reason", ctypes.c_int),
        ("error", ctypes.c_int),
        ("playlist_entry_id", c_int64),
        ("playlist_insert_id", c_int64),
        ("playlist_insert_num_entries", ctypes.c_int),
    ]


class MpvEventStartFile(Structure):
    """MPV文件开始事件结构体"""
    _fields_ = [
        ("playlist_entry_id", c_int64),
    ]


class MpvEvent(Structure):
    """MPV事件结构体"""
    _fields_ = [
        ("event_id", ctypes.c_int),
        ("error", ctypes.c_int),
        ("reply_userdata", c_int64),
        ("data", c_void_p),
    ]


class MpvNodeList(Structure):
    """MPV节点列表结构体（用于 NODE_ARRAY / NODE_MAP）"""
    pass


class MpvNode(Structure):
    """MPV节点结构体（递归）"""
    pass


MpvNodeList._fields_ = [
    ("num", ctypes.c_int),
    ("values", POINTER(MpvNode)),
    ("keys", POINTER(c_char_p)),
]

class MpvNodeUnion(ctypes.Union):
    """libmpv mpv_node.u 联合体（按 format 成员解释对应字段）。"""

    _fields_ = [
        ("string", c_char_p),
        ("flag", ctypes.c_int),
        ("int64", c_int64),
        ("double_", c_double),
        ("list", POINTER(MpvNodeList)),
        ("raw_ptr", c_void_p),
    ]


MpvNode._fields_ = [
    ("u", MpvNodeUnion),
    # mpv_node.format 真实类型为 4 字节 mpv_format 枚举（union 8 字节对齐使结构体
    # 尾部填充到 16 字节）。按真实宽度声明可避免 c_int64 把填充字节并入枚举值；
    # ctypes 计算的 size 仍为 16，与 C 侧一致（数组步长不变）。
    ("format", ctypes.c_int),
]


def _deep_copy_mpv_node(node_ptr) -> Any:
    """递归深拷贝 mpv_node 到 Python 对象"""
    if not node_ptr:
        return None
    try:
        node = node_ptr.contents
        fmt = node.format

        if fmt == MpvFormat.NONE:
            return None
        elif fmt == MpvFormat.STRING:
            return node.u.string.decode('utf-8', errors='replace') if node.u.string else ""
        elif fmt == MpvFormat.DOUBLE:
            return float(node.u.double_)
        elif fmt == MpvFormat.INT64:
            return int(node.u.int64)
        elif fmt == MpvFormat.FLAG:
            return bool(node.u.flag)
        elif fmt == MpvFormat.NODE_ARRAY:
            if not node.u.list:
                return []
            lst = node.u.list.contents
            result: list = []
            for i in range(lst.num):
                child_ptr = ctypes.cast(
                    ctypes.addressof(lst.values.contents) + i * ctypes.sizeof(MpvNode),
                    POINTER(MpvNode)
                )
                child_val = _deep_copy_mpv_node(child_ptr)
                result.append(child_val)
            return result
        elif fmt == MpvFormat.NODE_MAP:
            if not node.u.list:
                return {}
            lst = node.u.list.contents
            result: dict = {}
            for i in range(lst.num):
                child_ptr = ctypes.cast(
                    ctypes.addressof(lst.values.contents) + i * ctypes.sizeof(MpvNode),
                    POINTER(MpvNode)
                )
                key = lst.keys[i].decode('utf-8', errors='replace') if lst.keys[i] else f"_{i}"
                child_val = _deep_copy_mpv_node(child_ptr)
                result[key] = child_val
            return result
        else:
            return None
    except Exception:
        return None


class MPVError(Exception):
    """MPV错误异常类"""
    
    def __init__(self, error_code: int, message: str = ""):
        self.error_code = error_code
        self.message = message
        super().__init__(f"MPV Error [{error_code}]: {message}")


class MPVCommandType(IntEnum):
    """MPV命令类型枚举"""
    INITIALIZE = 0
    LOAD_FILE = 1
    PLAY = 2
    PAUSE = 3
    STOP = 4
    SEEK = 5
    SET_VOLUME = 6
    SET_SPEED = 7
    SET_MUTED = 8
    SET_LOOP = 9
    SET_WINDOW_ID = 10
    SET_WINDOW_SIZE = 11
    GET_POSITION = 12
    GET_DURATION = 13
    GET_VOLUME = 14
    GET_SPEED = 15
    GET_VIDEO_SIZE = 16
    SET_VF_FILTER = 17
    LOAD_GLSL_SHADER = 19
    SET_GLSL_SHADERS = 20
    CLEAR_GLSL_SHADERS = 21
    SET_LUT = 22
    CLEAR_LUT = 23
    LOAD_SUBTITLE = 24
    GET_SUBTITLE_STATE = 25
    GET_SUBTITLE_TRACKS = 26
    SET_SUBTITLE_VISIBILITY = 27
    SET_SUBTITLE_TRACK = 28
    GET_AUDIO_STATE = 29
    GET_AUDIO_TRACKS = 30
    SET_AUDIO_TRACK = 31
    TAKE_SCREENSHOT = 32
    CLOSE = 99


@ctypes.CFUNCTYPE(None, c_void_p)
def _wakeup_callback(ctx: c_void_p):
    """MPV唤醒回调（由MPV在内部线程调用，ctx 为 user data pointer）"""
    pass


class MPVDLLLoader:
    """
    MPV DLL加载器
    负责动态加载libmpv-2.dll并提供函数绑定
    """
    
    _instance = None
    _lock = threading.Lock()
    _dll = None
    _initialized = False
    
    def __new__(cls):
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = super().__new__(cls)
        return cls._instance
    
    def load_dll(self) -> bool:
        """
        加载libmpv DLL
        
        Returns:
            bool: 加载是否成功
        """
        if self._initialized:
            return self._dll is not None
        
        try:
            # 添加 DLL 搜索路径（libmpv 动态链接依赖）
            if sys.platform == "win32":
                # 1. 依赖 DLL 所在目录（core/native/bin/）
                mpv_runtime_dir = str(native_bin_dir())
                os.add_dll_directory(mpv_runtime_dir)
                # 2. MSYS2 MinGW 路径（仅非冻结开发环境补充依赖搜索路径）：
                #    冻结生产态禁止把用户可写路径或环境变量加入 DLL 搜索目录，防 DLL 劫持。
                if not getattr(sys, "frozen", False):
                    msys2_mingw_bin = os.environ.get("SPK_MSYS2_BIN", r"C:\msys64\mingw64\bin")
                    if os.path.isdir(msys2_mingw_bin):
                        os.add_dll_directory(msys2_mingw_bin)

            dll_paths = self._get_dll_paths()
            
            for dll_path in dll_paths:
                # 验证DLL路径合法性，防止DLL劫持攻击
                if not validate_dll_path(dll_path):
                    warning(f"DLL路径未通过安全验证，跳过: {dll_path}")
                    continue

                try:
                    self._dll = ctypes.CDLL(dll_path)
                    self._bind_functions()
                    self._initialized = True
                    info(f"DLL加载成功: {dll_path}")
                    return True
                except OSError as e:
                    debug(f"加载DLL失败 {dll_path}: {e}")
                    continue

            error("未能从任何安全路径加载DLL")
            return False

        except (OSError, RuntimeError) as e:
            error(f"加载DLL失败: {e}")
            self._dll = None
            self._initialized = True
            return False
    
    def _get_dll_paths(self) -> List[str]:
        """
        获取DLL可能的路径列表（使用安全路径）
        
        Returns:
            List[str]: DLL路径列表
        """
        # 优先使用安全路径获取函数
        safe_paths = []
        
        # 1. 尝试从安全路径获取
        safe_paths.extend(get_safe_dll_paths("libmpv-2.dll"))
        safe_paths.extend(get_safe_dll_paths("libmpv.dll"))
        
        # 2. 如果安全路径为空，回退到 DLL 目录（core/native/bin/）
        if not safe_paths:
            safe_paths.append(str(native_bin_dir() / "libmpv-2.dll"))
            safe_paths.append(str(native_bin_dir() / "libmpv.dll"))
            
            # 添加系统PATH路径，但只保留系统目录
            if sys.platform == "win32":
                system_root = os.environ.get('SystemRoot', r'C:\Windows')
                system_paths = os.environ.get("PATH", "").split(os.pathsep)
                for sys_path in system_paths:
                    # 只添加Windows系统目录，防止用户目录中的恶意DLL
                    if sys_path.lower().startswith(system_root.lower()):
                        safe_paths.append(os.path.join(sys_path, "libmpv-2.dll"))
                        safe_paths.append(os.path.join(sys_path, "libmpv.dll"))
        
        # 去重并保持顺序
        seen = set()
        unique_paths = []
        for path in safe_paths:
            norm_path = os.path.normpath(path).lower()
            if norm_path not in seen:
                seen.add(norm_path)
                unique_paths.append(path)
        
        return unique_paths
    
    def _bind_functions(self):
        """绑定MPV API函数"""
        if not self._dll:
            return
        
        self._dll.mpv_client_api_version.restype = ctypes.c_ulong
        self._dll.mpv_client_api_version.argtypes = []
        
        self._dll.mpv_error_string.restype = c_char_p
        self._dll.mpv_error_string.argtypes = [ctypes.c_int]
        
        self._dll.mpv_free.restype = None
        self._dll.mpv_free.argtypes = [c_void_p]
        
        self._dll.mpv_create.restype = c_void_p
        self._dll.mpv_create.argtypes = []
        
        self._dll.mpv_initialize.restype = ctypes.c_int
        self._dll.mpv_initialize.argtypes = [c_void_p]
        
        self._dll.mpv_destroy.restype = None
        self._dll.mpv_destroy.argtypes = [c_void_p]
        
        self._dll.mpv_terminate_destroy.restype = None
        self._dll.mpv_terminate_destroy.argtypes = [c_void_p]
        
        self._dll.mpv_client_name.restype = c_char_p
        self._dll.mpv_client_name.argtypes = [c_void_p]
        
        self._dll.mpv_set_option_string.restype = ctypes.c_int
        self._dll.mpv_set_option_string.argtypes = [c_void_p, c_char_p, c_char_p]
        
        self._dll.mpv_command.restype = ctypes.c_int
        self._dll.mpv_command.argtypes = [c_void_p, POINTER(c_char_p)]
        
        self._dll.mpv_command_string.restype = ctypes.c_int
        self._dll.mpv_command_string.argtypes = [c_void_p, c_char_p]
        
        self._dll.mpv_set_property_string.restype = ctypes.c_int
        self._dll.mpv_set_property_string.argtypes = [c_void_p, c_char_p, c_char_p]
        
        self._dll.mpv_get_property_string.restype = c_void_p
        self._dll.mpv_get_property_string.argtypes = [c_void_p, c_char_p]
        
        self._dll.mpv_set_property.restype = ctypes.c_int
        self._dll.mpv_set_property.argtypes = [c_void_p, c_char_p, ctypes.c_int, c_void_p]
        
        self._dll.mpv_get_property.restype = ctypes.c_int
        self._dll.mpv_get_property.argtypes = [c_void_p, c_char_p, ctypes.c_int, c_void_p]
        
        self._dll.mpv_observe_property.restype = ctypes.c_int
        self._dll.mpv_observe_property.argtypes = [c_void_p, c_int64, c_char_p, ctypes.c_int]
        
        self._dll.mpv_unobserve_property.restype = ctypes.c_int
        self._dll.mpv_unobserve_property.argtypes = [c_void_p, c_int64]
        
        self._dll.mpv_wait_event.restype = POINTER(MpvEvent)
        self._dll.mpv_wait_event.argtypes = [c_void_p, c_double]
        
        self._dll.mpv_wakeup.restype = None
        self._dll.mpv_wakeup.argtypes = [c_void_p]
        
        self._dll.mpv_set_wakeup_callback.restype = None
        self._dll.mpv_set_wakeup_callback.argtypes = [c_void_p, c_void_p, c_void_p]
        
        self._dll.mpv_request_event.restype = ctypes.c_int
        self._dll.mpv_request_event.argtypes = [c_void_p, ctypes.c_int, ctypes.c_int]
    
    @property
    def dll(self):
        """获取DLL实例"""
        return self._dll
    
    @property
    def is_loaded(self) -> bool:
        """检查DLL是否已加载"""
        return self._dll is not None
    
    def get_error_string(self, error_code: int) -> str:
        """
        获取错误码对应的错误描述
        
        Args:
            error_code: MPV错误码
            
        Returns:
            str: 错误描述字符串
        """
        if not self._dll:
            return "DLL not loaded"
        
        error_str = self._dll.mpv_error_string(error_code)
        return error_str.decode('utf-8') if error_str else "Unknown error"


class MPVPlayerCore(QObject):
    """
    MPV播放器核心类（完全独立线程架构）
    
    所有MPV操作都在同一个独立线程中执行，内部闭环，避免DLL冲突。
    通过命令队列与外部交互，使用Qt信号反馈状态。
    
    Signals:
        stateChanged: 播放状态变化信号 (is_playing: bool)
        bufferingChanged: 网络/缓存缓冲状态变化信号 (is_buffering: bool)
        positionChanged: 播放位置变化信号 (position: float, duration: float)
        durationChanged: 时长变化信号 (duration: float)
        volumeChanged: 音量变化信号 (volume: int)
        speedChanged: 播放速度变化信号 (speed: float)
        mutedChanged: 静音状态变化信号 (muted: bool)
        fileLoaded: 文件加载完成信号 (file_path: str)
        fileEnded: 文件播放结束信号 (reason: int)
        errorOccurred: 错误发生信号 (error_code: int, error_message: str)
        seekFinished: 跳转完成信号
        videoSizeChanged: 视频尺寸变化信号 (width: int, height: int)
    """
    
    stateChanged = Signal(bool)
    bufferingChanged = Signal(bool)
    coreIdleChanged = Signal(bool)
    positionChanged = Signal(float, float)
    durationChanged = Signal(float)
    volumeChanged = Signal(int)
    speedChanged = Signal(float)
    mutedChanged = Signal(bool)
    fileLoaded = Signal(str)
    fileEnded = Signal(int)
    errorOccurred = Signal(int, str)
    seekFinished = Signal()
    videoSizeChanged = Signal(int, int)
    
    def __init__(self, parent=None):
        """
        初始化MPV播放器核心
        
        Args:
            parent: 父对象
        """
        super().__init__(parent)
        
        self._dll_loader = MPVDLLLoader()
        
        # 命令队列大小限制（最大100条），使用Queue替代SimpleQueue以支持maxsize
        self._command_queue_maxsize = 100
        self._command_queue = queue.Queue(maxsize=self._command_queue_maxsize)

        # 信号队列，用于线程安全地发射信号
        self._signal_queue = queue.Queue(maxsize=self._command_queue_maxsize)
        # 用于安全地窥探信号队列（替代 queue.Queue.mutex 这一内部实现细节）
        self._signal_queue_peek_lock = threading.Lock()

        # 命令执行超时（秒）
        self._command_timeout = 5.0
        
        self._worker_thread: Optional[threading.Thread] = None
        self._stop_event = threading.Event()
        self._initialized_event = threading.Event()
        self._command_request_lock = threading.RLock()
        
        self._current_file: str = ""
        self._is_playing: bool = False
        self._is_paused: bool = False
        self._is_seeking: bool = False
        self._is_buffering: bool = False
        self._is_core_idle: bool = True
        self._duration: float = 0.0
        self._position: float = 0.0
        self._volume: int = 100
        self._speed: float = 1.0
        self._muted: bool = False
        self._loop_mode: str = "no"
        self._window_id: Optional[int] = None
        self._video_width: int = 0
        self._video_height: int = 0
        
        self._state_lock = threading.Lock()
        self._last_emitted_position: Optional[float] = None
        self._last_emitted_duration: Optional[float] = None
        self._last_emitted_state: Optional[bool] = None
        self._last_emitted_buffering: Optional[bool] = None
        self._last_emitted_core_idle: Optional[bool] = None
        self._last_emitted_volume: Optional[int] = None
        self._last_emitted_speed: Optional[float] = None
        self._last_emitted_muted: Optional[bool] = None
        self._last_emitted_video_size: Tuple[int, int] = (0, 0)
        self._position_emit_threshold: float = 0.05
        self._float_emit_epsilon: float = 0.0001
        
        self._initialized = False
        self._signal_process_interval_ms = 100
        # 使用 HeartbeatManager 驱动信号队列处理（替代 QTimer）
        # 按墙钟 100ms 周期触发（interval_ms 与帧率无关，等价于原来的 100ms QTimer）
        self._heartbeat_signal_id: str = f"mpv_player_core_{id(self)}_signal"
        try:
            _hm = HeartbeatManager()
            _hm.register_tick_callback(
                self._heartbeat_signal_id,
                self._process_signal_queue,
                priority=1,
                interval_ms=float(self._signal_process_interval_ms),
                owner=self,
            )
        except Exception:
            pass  # 注册失败时静默处理，不影响初始化
        self._max_signals_per_tick = 20
        self._signal_process_count = 0
        # 生命周期关键信号立即触发主线程泵浦（合并去重，消除 100ms 心跳等待导致的音画/进度启动滞后）
        self._pump_schedule_lock = threading.Lock()
        self._immediate_pump_scheduled = False
        self._immediate_pump_signals = frozenset({
            "fileLoaded",
            "fileEnded",
            "errorOccurred",
            "coreIdleChanged",
            "bufferingChanged",
            "stateChanged",
            "seekFinished",
        })

        # 诊断计数器
        self._queue_overflow_count: int = 0

        # 工作线程崩溃检测
        self._worker_crashed = False
        self._worker_crash_info: str = ""
        self._worker_exit_expected = False
        self._worker_crash_lock = threading.Lock()

    def set_initial_window_id(self, window_id: int) -> None:
        """设置首次初始化时使用的视频输出窗口句柄。

        ``wid`` 必须在 ``mpv_initialize`` 前配置；初始化后请使用
        :meth:`set_window_id` 完成窗口重绑定。

        Args:
            window_id: 宿主视频表面的原生窗口句柄。
        """
        with self._state_lock:
            if self._initialized:
                return
            self._window_id = window_id

    def _worker_thread_func(self):
        """MPV工作线程主函数 - 所有MPV操作都在此线程执行"""
        mpv_handle = None
        
        try:
            if not self._dll_loader.load_dll():
                self._emit_error(MpvErrorCode.GENERIC, "无法加载libmpv DLL")
                return
            
            mpv_handle = self._dll_loader.dll.mpv_create()
            if not mpv_handle:
                self._emit_error(MpvErrorCode.GENERIC, "无法创建MPV实例")
                return

            # 注册唤醒回调（在 mpv_initialize 之前），消除 10ms busy-poll
            try:
                self._dll_loader.dll.mpv_set_wakeup_callback(
                    mpv_handle, _wakeup_callback, None
                )
            except Exception as e:  # noqa: BLE001  # 注册失败仅回退 busy-poll，绝不能因此让工作线程退出
                warning(f"注册MPV唤醒回调失败: {e}")

            self._configure_mpv(mpv_handle)
            
            result = self._dll_loader.dll.mpv_initialize(mpv_handle)
            if result < 0:
                error_msg = self._dll_loader.get_error_string(result)
                self._emit_error(result, f"MPV初始化失败: {error_msg}")
                return
            
            self._observe_properties(mpv_handle)
            
            with self._state_lock:
                self._mpv_handle = mpv_handle
                self._initialized = True
            self._initialized_event.set()
            
            while not self._stop_event.is_set():
                try:
                    if self._stop_event.is_set():
                        break
                        
                    self._drain_command_queue(mpv_handle)

                    try:
                        if not self._stop_event.is_set() and mpv_handle:
                            # 配合 _send_command 入队后的 mpv_wakeup，实现命令 0ms 响应，
                            # 同时把空闲轮询从 100Hz(0.01s) 降至 2Hz(0.5s)，消除空转耗电与 GIL 争用。
                            event_ptr = self._dll_loader.dll.mpv_wait_event(mpv_handle, 0.5)
                            if event_ptr and not self._stop_event.is_set():
                                event = event_ptr.contents
                                extracted = None
                                if event.event_id == MpvEventId.PROPERTY_CHANGE:
                                    extracted = self._extract_property_data(event.data)
                                self._handle_mpv_event(mpv_handle, event, extracted)
                    except Exception as e:
                        if not self._stop_event.is_set():
                            error(f"事件处理错误: {e}")

                except Exception as e:
                    if not self._stop_event.is_set():
                        exception_details("MPV工作线程主循环错误", e)

        except Exception as e:
            exception_details("MPV工作线程致命错误", e)
        finally:
            with self._state_lock:
                self._mpv_handle = None
                self._initialized = False
            self._cleanup_mpv_handle(mpv_handle)
            self._initialized_event.clear()

            # 检测非预期退出（崩溃）：如果 stop_event 未设置但线程退出了，说明是崩溃
            if not self._stop_event.is_set():
                with self._worker_crash_lock:
                    self._worker_crashed = True
                    self._worker_crash_info = "MPV工作线程意外退出，可能原因：GPU驱动崩溃、mpv内部错误"
                error("检测到MPV工作线程非预期退出，标记为崩溃状态")

    def _drain_command_queue(self, mpv_handle: c_void_p) -> bool:
        """处理当前已入队的全部命令，避免空闲循环反复 non-blocking 轮询。"""
        processed_any = False

        while not self._stop_event.is_set():
            try:
                command = self._command_queue.get(block=False)
            except queue.Empty:
                break
            except Exception as e:
                if not self._stop_event.is_set():
                    error(f"命令队列读取错误: {e}")
                break

            processed_any = True
            try:
                if not self._stop_event.is_set() and mpv_handle:
                    self._process_command(mpv_handle, command)
                else:
                    self._resolve_command_result(command, None)
            except Exception as e:
                if not self._stop_event.is_set():
                    error(f"命令处理错误: {e}")
                self._resolve_command_result(command, None)

        return processed_any

    def _cleanup_mpv_handle(self, mpv_handle: c_void_p):
        """安全清理MPV句柄（不发送 quit 命令，mpv_terminate_destroy 内部已处理）"""
        if not mpv_handle:
            return

        try:
            try:
                self._dll_loader.dll.mpv_unobserve_property(mpv_handle, 0)
            except (RuntimeError, AttributeError, OSError):
                pass

            # mpv_terminate_destroy 内部已经处理了 quit 等效操作，无需额外发送 quit 命令
            try:
                self._dll_loader.dll.mpv_terminate_destroy(mpv_handle)
            except (RuntimeError, AttributeError, OSError):
                try:
                    self._dll_loader.dll.mpv_destroy(mpv_handle)
                except (RuntimeError, AttributeError, OSError):
                    pass
        except Exception as exc:
            debug(f"MPV 句柄清理失败（原生句柄/资源可能残留）：{exc}")
    
    def _configure_mpv(self, mpv_handle: c_void_p):
        """配置MPV基本参数（安全加固版）"""
        # 如果窗口 ID 已知，优先在初始化前设置 wid 选项（wid 必须在 mpv_initialize 之前设置）
        window_id = None
        with self._state_lock:
            window_id = self._window_id

        config = {
            # 视频输出配置（Windows 核显友好：显式 D3D11 + Flip 模式 + 轻量双线性缩放）
            "vo": "gpu-next",
            "gpu-api": "d3d11",
            "d3d11-flip": "yes",
            "hwdec": "auto-safe",
            "hwdec-codecs": "all",
            "scale": "bilinear",
            "dscale": "bilinear",
            "cscale": "bilinear",
            "keep-open": "yes",
            # 注意：捆绑的 libmpv 构建只接受 yes/once/no（不支持 always）。
            # idle=yes 保持空闲常驻，防止 stop 命令清空播放列表后核心 SHUTDOWN 自杀。
            "idle": "yes",
            "force-window": "no",
            "audio-display": "no",
            "input-cursor": "no",
            "cursor-autohide": "no",
            "osd-level": "0",
            "terminal": "no",
            "msg-level": "all=no",
            "keepaspect": "yes",
            "keepaspect-window": "no",
            "video-unscaled": "no",
            "video-pan-x": "0",
            "video-pan-y": "0",
            "video-zoom": "0",
            "panscan": "0",
            "video-align-x": "0",
            "video-align-y": "0",

            # 输入安全：禁用所有可能的安全风险输入
            "input-default-bindings": "no",  # 禁用默认键盘绑定
            "input-vo-keyboard": "no",  # 禁用视频输出键盘输入
            "input-ar-delay": "999999",  # 设置自动重复延迟为极大值
            "input-ar-rate": "1",  # 设置自动重复速率为最小

            # 脚本和配置安全：禁用所有外部脚本和配置文件
            # （捆绑的 libmpv 构建不包含 osc / load-auto-profiles /
            # load-osd-console / load-stats-overlay / ytdl 等选项，设置会报
            # "option not found"，其对应能力在该构建中本就不存在，故不配置）
            "load-scripts": "no",  # 禁用脚本加载

            # 网络和资源安全
            "stream-lavf-o": "",  # 禁用自定义流选项

            # 文件系统安全：限制文件访问
            "watch-later-directory": "",  # 禁用稍后观看目录
            "watch-later-options": "",  # 禁用稍后观看选项
            "write-filename-in-watch-later-config": "no",  # 禁止在配置中写入文件名
            "save-position-on-quit": "no",  # 退出时不保存位置

            # 播放安全
            "stop-playback-on-init-failure": "no",  # 初始化失败不停止播放
            "force-seekable": "no",  # 不强制可跳转

            # 缓存和内存限制
            "cache": "no",  # 禁用磁盘缓存
            "cache-on-disk": "no",  # 不在磁盘上缓存
            "demuxer-max-bytes": "50M",  # 限制解复用器最大字节数
            "demuxer-max-back-bytes": "25M",  # 限制回退字节数

            # 字幕相关
            "sub-auto": "no",  # 不自动加载字幕
            "sub-font-provider": "auto",  # 允许MPV正常解析外部字幕所需字体

            # 音频安全
            "volume-max": "100",  # 限制最大音量为100%
            "gapless-audio": "no",  # 禁用无缝音频
        }

        # 如果窗口 ID 已知，在 mpv_initialize 之前设置 wid 选项，确保正确嵌入
        if window_id is not None:
            config["wid"] = str(window_id)

        for name, value in config.items():
            try:
                result = self._dll_loader.dll.mpv_set_option_string(
                    mpv_handle,
                    name.encode('utf-8'),
                    value.encode('utf-8')
                )
                if result < 0:
                    warning(
                        f"MPV选项设置失败: {name}={value} "
                        f"({self._dll_loader.get_error_string(result)})"
                    )
            except (RuntimeError, AttributeError, OSError):
                pass

    def _observe_properties(self, mpv_handle: c_void_p):
        """设置属性观察（每个属性使用唯一 reply_userdata）"""
        properties = [
            ("time-pos", MpvFormat.DOUBLE),
            ("duration", MpvFormat.DOUBLE),
            ("pause", MpvFormat.FLAG),
            ("paused-for-cache", MpvFormat.FLAG),
            ("core-idle", MpvFormat.FLAG),
            ("volume", MpvFormat.INT64),
            ("speed", MpvFormat.DOUBLE),
            ("mute", MpvFormat.FLAG),
            ("loop-file", MpvFormat.STRING),
            ("video-params/w", MpvFormat.INT64),
            ("video-params/h", MpvFormat.INT64),
        ]
        
        for idx, (prop_name, prop_format) in enumerate(properties, start=1):
            result = self._dll_loader.dll.mpv_observe_property(
                mpv_handle, idx, prop_name.encode('utf-8'), prop_format
            )
            if result < 0:
                warning(f"观察属性 {prop_name} 失败: {self._dll_loader.get_error_string(result)}")
    
    def _handle_mpv_event(self, mpv_handle: c_void_p, event: MpvEvent, extracted=None):
        """处理MPV事件（在工作线程中执行）"""
        event_id = event.event_id
        
        if event_id == MpvEventId.NONE:
            return
        
        if event_id == MpvEventId.PROPERTY_CHANGE:
            self._handle_property_change_event(mpv_handle, event, extracted)
        elif event_id == MpvEventId.FILE_LOADED:
            self._handle_file_loaded_event(mpv_handle)
        elif event_id == MpvEventId.END_FILE:
            self._handle_end_file_event(mpv_handle, event)
        elif event_id == MpvEventId.SEEK:
            with self._state_lock:
                self._is_seeking = True
        elif event_id == MpvEventId.PLAYBACK_RESTART:
            with self._state_lock:
                self._is_seeking = False
            self._queue_signal_if_changed('seekFinished')
        elif event_id == MpvEventId.SHUTDOWN:
            self._stop_event.set()
        elif event_id == MpvEventId.QUEUE_OVERFLOW:
            self._queue_overflow_count += 1
            error(
                f"MPV事件队列溢出（累计 {self._queue_overflow_count} 次），事件丢失，"
                f"尝试重新同步属性观察状态"
            )
            # 重新注册属性观察以恢复同步状态
            try:
                self._observe_properties(mpv_handle)
            except Exception as e:
                warning(f"恢复属性观察失败: {e}")
    
    def _schedule_immediate_pump(self) -> None:
        """为主线程调度一次合并去重的即时信号队列泵浦。"""
        with self._pump_schedule_lock:
            if self._immediate_pump_scheduled or self._stop_event.is_set():
                return
            self._immediate_pump_scheduled = True
        try:
            QMetaObject.invokeMethod(
                self, "_process_signal_queue", Qt.QueuedConnection
            )
        except RuntimeError:
            with self._pump_schedule_lock:
                self._immediate_pump_scheduled = False

    def _enqueue_signal(self, signal_name: str, *args):
        """非阻塞入队信号，队列满时丢弃最旧项，避免工作线程卡死"""
        signal_data = (signal_name, *args)

        enqueued = False
        try:
            self._signal_queue.put_nowait(signal_data)
            enqueued = True
        except queue.Full:
            pass

        if not enqueued:
            try:
                self._signal_queue.get_nowait()
            except queue.Empty:
                pass

            try:
                self._signal_queue.put_nowait(signal_data)
                enqueued = True
            except queue.Full:
                pass

        if enqueued and signal_name in self._immediate_pump_signals:
            self._schedule_immediate_pump()

    def _queue_signal_if_changed(self, signal_name: str, *args):
        """仅在值发生变化时入队信号，减少高频重复发射"""
        should_emit = False

        with self._state_lock:
            if signal_name == 'positionChanged':
                position = float(args[0]) if len(args) > 0 else 0.0
                duration = float(args[1]) if len(args) > 1 else self._duration
                if (
                    self._last_emitted_position is None
                    or self._last_emitted_duration is None
                    or abs(position - self._last_emitted_position) >= self._position_emit_threshold
                    or abs(duration - self._last_emitted_duration) >= self._position_emit_threshold
                ):
                    self._last_emitted_position = position
                    self._last_emitted_duration = duration
                    should_emit = True
            elif signal_name == 'durationChanged':
                duration = float(args[0])
                if (
                    self._last_emitted_duration is None
                    or abs(duration - self._last_emitted_duration) >= self._float_emit_epsilon
                ):
                    self._last_emitted_duration = duration
                    should_emit = True
            elif signal_name == 'stateChanged':
                state = bool(args[0])
                if self._last_emitted_state is None or self._last_emitted_state != state:
                    self._last_emitted_state = state
                    should_emit = True
            elif signal_name == 'bufferingChanged':
                buffering = bool(args[0])
                if (
                    self._last_emitted_buffering is None
                    or self._last_emitted_buffering != buffering
                ):
                    self._last_emitted_buffering = buffering
                    should_emit = True
            elif signal_name == 'coreIdleChanged':
                core_idle = bool(args[0])
                if (
                    self._last_emitted_core_idle is None
                    or self._last_emitted_core_idle != core_idle
                ):
                    self._last_emitted_core_idle = core_idle
                    should_emit = True
            elif signal_name == 'volumeChanged':
                volume = int(args[0])
                if self._last_emitted_volume is None or self._last_emitted_volume != volume:
                    self._last_emitted_volume = volume
                    should_emit = True
            elif signal_name == 'speedChanged':
                speed = float(args[0])
                if (
                    self._last_emitted_speed is None
                    or abs(speed - self._last_emitted_speed) >= self._float_emit_epsilon
                ):
                    self._last_emitted_speed = speed
                    should_emit = True
            elif signal_name == 'mutedChanged':
                muted = bool(args[0])
                if self._last_emitted_muted is None or self._last_emitted_muted != muted:
                    self._last_emitted_muted = muted
                    should_emit = True
            elif signal_name == 'videoSizeChanged':
                size = (int(args[0]), int(args[1]))
                if self._last_emitted_video_size != size:
                    self._last_emitted_video_size = size
                    should_emit = True
            else:
                should_emit = True

        if should_emit:
            self._enqueue_signal(signal_name, *args)

    def _handle_property_change_event(self, mpv_handle: c_void_p, event: MpvEvent, extracted=None):
        """处理属性变化事件（使用预提取的 Python 值，避免野指针）"""
        # 优先使用已在 worker 循环中深拷贝好的数据
        if extracted is not None:
            prop_name, value = extracted
        else:
            # 保底：从 event.data 原地提取（正常情况下不会走到这里）
            if not event.data:
                return
            try:
                prop_event = ctypes.cast(event.data, POINTER(MpvEventProperty)).contents
                prop_name = prop_event.name.decode('utf-8') if prop_event.name else ""

                value = None
                if prop_event.format == MpvFormat.STRING and prop_event.data:
                    value_ptr = ctypes.cast(prop_event.data, POINTER(c_char_p))
                    if value_ptr.contents:
                        value = value_ptr.contents.value.decode('utf-8')
                elif prop_event.format == MpvFormat.DOUBLE and prop_event.data:
                    value_ptr = ctypes.cast(prop_event.data, POINTER(c_double))
                    value = value_ptr.contents.value
                elif prop_event.format == MpvFormat.FLAG and prop_event.data:
                    value_ptr = ctypes.cast(prop_event.data, POINTER(ctypes.c_int))
                    value = bool(value_ptr.contents.value)
                elif prop_event.format == MpvFormat.INT64 and prop_event.data:
                    value_ptr = ctypes.cast(prop_event.data, POINTER(c_int64))
                    value = value_ptr.contents.value
            except Exception:
                return

        with self._state_lock:
            if prop_name == "time-pos" and value is not None:
                self._position = float(value)
            elif prop_name == "duration" and value is not None:
                self._duration = float(value)
            elif prop_name == "pause":
                is_paused = bool(value) if value is not None else False
                self._is_paused = is_paused
                self._is_playing = not is_paused
            elif prop_name == "paused-for-cache":
                self._is_buffering = bool(value) if value is not None else False
            elif prop_name == "core-idle":
                self._is_core_idle = bool(value) if value is not None else True
            elif prop_name == "volume" and value is not None:
                self._volume = int(value)
            elif prop_name == "speed" and value is not None:
                self._speed = float(value)
            elif prop_name == "mute":
                self._muted = bool(value) if value is not None else False
            elif prop_name == "loop-file" and value is not None:
                self._loop_mode = str(value)
            elif prop_name == "video-params/w" and value is not None:
                self._video_width = int(value)
                h_val = self._get_property_double(mpv_handle, "video-params/h")
                if h_val is not None:
                    self._video_height = int(h_val)

        if prop_name == "time-pos" and value is not None:
            self._queue_signal_if_changed('positionChanged', self._position, self._duration)
        elif prop_name == "duration" and value is not None:
            self._queue_signal_if_changed('durationChanged', self._duration)
            self._queue_signal_if_changed('positionChanged', self._position, self._duration)
        elif prop_name == "pause":
            self._queue_signal_if_changed('stateChanged', self._is_playing)
        elif prop_name == "paused-for-cache":
            self._queue_signal_if_changed('bufferingChanged', self._is_buffering)
        elif prop_name == "core-idle":
            self._queue_signal_if_changed('coreIdleChanged', self._is_core_idle)
        elif prop_name == "volume" and value is not None:
            self._queue_signal_if_changed('volumeChanged', self._volume)
        elif prop_name == "speed" and value is not None:
            self._queue_signal_if_changed('speedChanged', self._speed)
        elif prop_name == "mute":
            self._queue_signal_if_changed('mutedChanged', self._muted)
        elif prop_name == "video-params/w" and value is not None:
            if self._video_width > 0 and self._video_height > 0:
                self._queue_signal_if_changed('videoSizeChanged', self._video_width, self._video_height)

    @staticmethod
    def _extract_property_data(event_data_ptr):
        """从 mpv 事件数据中深拷贝属性名和值到 Python 类型，避免野指针"""
        if not event_data_ptr:
            return None
        try:
            prop_event = ctypes.cast(event_data_ptr, POINTER(MpvEventProperty)).contents
            prop_name = prop_event.name.decode('utf-8') if prop_event.name else ""

            value = None
            if prop_event.format == MpvFormat.STRING and prop_event.data:
                value_ptr = ctypes.cast(prop_event.data, POINTER(c_char_p))
                if value_ptr.contents:
                    value = value_ptr.contents.value.decode('utf-8')
            elif prop_event.format == MpvFormat.DOUBLE and prop_event.data:
                value_ptr = ctypes.cast(prop_event.data, POINTER(c_double))
                value = value_ptr.contents.value
            elif prop_event.format == MpvFormat.FLAG and prop_event.data:
                value_ptr = ctypes.cast(prop_event.data, POINTER(ctypes.c_int))
                value = bool(value_ptr.contents.value)
            elif prop_event.format == MpvFormat.INT64 and prop_event.data:
                value_ptr = ctypes.cast(prop_event.data, POINTER(c_int64))
                value = value_ptr.contents.value
            elif prop_event.format in (MpvFormat.NODE, MpvFormat.NODE_ARRAY, MpvFormat.NODE_MAP) and prop_event.data:
                # 递归深拷贝 NODE 类型数据
                value = _deep_copy_mpv_node(
                    ctypes.cast(prop_event.data, POINTER(MpvNode))
                )

            return (prop_name, value)
        except Exception:
            return None

    def _handle_file_loaded_event(self, mpv_handle: c_void_p):
        """处理文件加载完成事件。

        先完成所有可能阻塞于 VO/解码器初始化的 ``mpv_get_property`` 查询，
        再一次性更新缓存并按 ``fileLoaded → duration/position/state/coreIdle``
        顺序入队，避免加载预热期间提前泄露 ``positionChanged`` 导致进度条抢跑。
        """
        # 1. 获取并整理当前暂停状态（冷启动时该查询可能等待 VO 初始化完成）
        is_paused = False
        c_value = ctypes.c_int(0)
        result = self._dll_loader.dll.mpv_get_property(
            mpv_handle, b"pause", MpvFormat.FLAG, byref(c_value)
        )
        if result >= 0:
            is_paused = bool(c_value.value)

        # 如果MPV处于暂停状态（从上一个文件继承），强制取消暂停
        if is_paused:
            debug("文件加载后MPV处于暂停状态，强制取消暂停")
            self._dll_loader.dll.mpv_set_property_string(mpv_handle, b"pause", b"no")
            is_paused = False

        # 2. 一次性读取最新时长、实时位置与 core-idle 状态
        duration = self._get_property_double(mpv_handle, "duration")
        time_pos = self._get_property_double(mpv_handle, "time-pos")
        core_idle_prop = self._get_property_flag(mpv_handle, "core-idle")
        is_core_idle = True if core_idle_prop is None else bool(core_idle_prop)
        pos = float(time_pos) if (time_pos is not None and time_pos >= 0.0) else 0.0
        debug(
            f"FILE_LOADED: duration={duration!r}, time_pos={time_pos!r}, "
            f"core_idle={is_core_idle}"
        )

        with self._state_lock:
            if duration is not None and duration > 0:
                self._duration = duration
            self._position = pos
            self._is_paused = is_paused
            self._is_playing = not is_paused
            self._is_buffering = False
            self._is_core_idle = is_core_idle
            dur = self._duration
            is_playing = self._is_playing
            current_file = self._current_file
            self._last_emitted_position = pos
            self._last_emitted_duration = dur if dur > 0 else self._last_emitted_duration
            self._last_emitted_state = is_playing
            self._last_emitted_core_idle = is_core_idle

        # 3. 先发 fileLoaded 解锁 UI 就绪门控，再同批下发权威时长/位置/状态
        self._enqueue_signal('fileLoaded', current_file)
        if dur > 0:
            self._enqueue_signal('durationChanged', dur)
        self._enqueue_signal('positionChanged', pos, dur)
        debug(f"FILE_LOADED: 已入队 positionChanged(pos={pos}, dur={dur})")
        # 使用 _enqueue_signal 而非 _queue_signal_if_changed，确保文件切换时始终刷新UI状态
        self._enqueue_signal('stateChanged', is_playing)
        self._queue_signal_if_changed('bufferingChanged', False)
        self._enqueue_signal('coreIdleChanged', is_core_idle)
    
    def _handle_end_file_event(self, mpv_handle: c_void_p, event: MpvEvent):
        """处理文件播放结束事件（深拷贝 event.data，防止下个 mpv_wait_event 回收）"""
        reason = MpvEndFileReason.EOF
        error_code = 0
        
        # 深拷贝 MpvEventEndFile 数据，确保 event.data 生命周期不影响后续使用
        if event.data:
            end_file_event = ctypes.cast(event.data, POINTER(MpvEventEndFile)).contents
            reason = int(end_file_event.reason)
            error_code = int(end_file_event.error)
        
        with self._state_lock:
            self._is_playing = False
            self._is_paused = False
            self._is_buffering = False
            self._is_core_idle = True
        self._queue_signal_if_changed('stateChanged', False)
        self._queue_signal_if_changed('bufferingChanged', False)
        self._queue_signal_if_changed('coreIdleChanged', True)
        
        if reason == MpvEndFileReason.ERROR:
            # 使用安全的错误信息，不包含敏感路径
            error_msg = self._dll_loader.get_error_string(error_code)
            safe_error_msg = sanitize_path(error_msg)
            self._enqueue_signal('errorOccurred', error_code, safe_error_msg)
        
        self._enqueue_signal('fileEnded', reason)
    
    def _update_position_state(self, mpv_handle: c_void_p):
        """更新播放位置状态（在工作线程中执行，不直接发射信号）"""
        try:
            position = self._get_property_double(mpv_handle, "time-pos")
            duration = self._get_property_double(mpv_handle, "duration")
            
            with self._state_lock:
                if position is not None:
                    self._position = position
                if duration is not None and duration > 0:
                    self._duration = duration
            
            # 将信号放入队列，由主线程处理，并对高频位置更新做阈值去重
            self._queue_signal_if_changed('positionChanged', self._position, self._duration)
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"更新位置状态时出错: {e}")
    
    def _process_command(self, mpv_handle: c_void_p, command: dict):
        """处理命令（在工作线程中执行）"""
        result = None

        try:
            cmd_type = command.get('type')
            args = command.get('args', ())
            kwargs = command.get('kwargs', {})

            # 第一重检查：停止事件
            if self._stop_event.is_set() and cmd_type != MPVCommandType.CLOSE:
                result = None
            # 第二重检查：mpv_handle 有效性（除了 CLOSE 命令）
            elif cmd_type != MPVCommandType.CLOSE and not mpv_handle:
                result = None
            else:
                try:
                    if cmd_type == MPVCommandType.INITIALIZE:
                        result = True
                    elif cmd_type == MPVCommandType.LOAD_FILE:
                        result = self._load_file_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.PLAY:
                        result = self._play_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.PAUSE:
                        result = self._pause_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.STOP:
                        result = self._stop_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.SEEK:
                        result = self._seek_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_VOLUME:
                        result = self._set_volume_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_SPEED:
                        result = self._set_speed_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_MUTED:
                        result = self._set_muted_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_LOOP:
                        result = self._set_loop_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_WINDOW_ID:
                        result = self._set_window_id_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_WINDOW_SIZE:
                        result = self._set_window_size_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.GET_POSITION:
                        result = self._get_property_double(mpv_handle, "time-pos")
                    elif cmd_type == MPVCommandType.GET_DURATION:
                        result = self._get_property_double(mpv_handle, "duration")
                    elif cmd_type == MPVCommandType.GET_VOLUME:
                        with self._state_lock:
                            result = self._volume
                    elif cmd_type == MPVCommandType.GET_SPEED:
                        with self._state_lock:
                            result = self._speed
                    elif cmd_type == MPVCommandType.GET_VIDEO_SIZE:
                        w = self._get_property_double(mpv_handle, "video-params/w") or 0
                        h = self._get_property_double(mpv_handle, "video-params/h") or 0
                        result = (int(w), int(h))
                    elif cmd_type == MPVCommandType.SET_VF_FILTER:
                        result = self._set_vf_filter_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.LOAD_GLSL_SHADER:
                        result = self._load_glsl_shader_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_GLSL_SHADERS:
                        result = self._set_glsl_shaders_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.CLEAR_GLSL_SHADERS:
                        result = self._clear_glsl_shaders_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_LUT:
                        result = self._set_lut_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.CLEAR_LUT:
                        result = self._clear_lut_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.LOAD_SUBTITLE:
                        result = self._load_subtitle_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.GET_SUBTITLE_STATE:
                        result = self._get_subtitle_state_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.GET_SUBTITLE_TRACKS:
                        result = self._get_subtitle_tracks_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.SET_SUBTITLE_VISIBILITY:
                        result = self._set_subtitle_visibility_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.SET_SUBTITLE_TRACK:
                        result = self._set_subtitle_track_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.GET_AUDIO_STATE:
                        result = self._get_audio_state_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.GET_AUDIO_TRACKS:
                        result = self._get_audio_tracks_internal(mpv_handle)
                    elif cmd_type == MPVCommandType.SET_AUDIO_TRACK:
                        result = self._set_audio_track_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.TAKE_SCREENSHOT:
                        result = self._screenshot_internal(mpv_handle, *args, **kwargs)
                    elif cmd_type == MPVCommandType.CLOSE:
                        self._stop_event.set()
                        result = True
                except Exception as e:
                    if not self._stop_event.is_set():
                        error(f"执行命令 {cmd_type} 时出错: {e}")
                    result = None
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"处理命令时发生致命错误: {e}")
            result = None
        finally:
            self._resolve_command_result(command, result)

    def _resolve_command_result(self, command: Optional[dict], result: Any):
        """唤醒单条命令对应的等待者，避免共享结果队列导致并发错配"""
        if not command:
            return

        result_holder = command.get('result_holder')
        result_event = command.get('result_event')

        if isinstance(result_holder, dict):
            result_holder['result'] = result

        if isinstance(result_event, threading.Event):
            result_event.set()
    
    def _load_file_internal(self, mpv_handle: c_void_p, file_path: str, is_audio: bool = False, **kwargs) -> bool:
        """内部加载文件实现"""
        if not mpv_handle:
            return False
        try:
            if self._stop_event.is_set():
                return False
            if not os.path.exists(file_path):
                # 使用安全路径显示错误信息
                sanitize_path(file_path)
                self._emit_error(MpvErrorCode.LOADING_FAILED, "文件不存在")
                return False

            # 音频模式禁用视频轨：音频文件的封面图会被 MPV 识别为视频轨，
            # 在未嵌入 wid 的情况下 MPV 会自建顶层黑色窗口盖住主窗口。
            # 必须在 loadfile 之前设置 vid，否则视频轨已被选中，设置不生效。
            vid_value = b"no" if is_audio else b"auto"
            self._dll_loader.dll.mpv_set_property_string(mpv_handle, b"vid", vid_value)
            
            with self._state_lock:
                self._current_file = file_path
                self._is_playing = False
                self._is_paused = False
                self._is_buffering = False
                self._is_core_idle = True
                self._position = 0.0
                self._duration = 0.0
            # 发出状态变化信号，更新 _last_emitted_state，防止后续信号被抑制
            self._queue_signal_if_changed('stateChanged', False)
            self._queue_signal_if_changed('bufferingChanged', False)
            self._queue_signal_if_changed('coreIdleChanged', True)
            
            cmd_args = [b"loadfile", file_path.encode('utf-8'), None]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            
            result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"加载文件异常: {e}")
            return False
    
    def _play_internal(self, mpv_handle: c_void_p) -> bool:
        """内部播放实现"""
        if self._stop_event.is_set():
            debug("播放器已关闭，忽略播放操作")
            return False
        if not mpv_handle:
            return False
        try:
            c_value = ctypes.c_int(0)
            result = self._dll_loader.dll.mpv_set_property(
                mpv_handle, b"pause", MpvFormat.FLAG, byref(c_value)
            )
            if result >= 0:
                with self._state_lock:
                    self._is_playing = True
                    self._is_paused = False
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"播放操作异常: {e}")
            return False
    
    def _pause_internal(self, mpv_handle: c_void_p) -> bool:
        """内部暂停实现"""
        if self._stop_event.is_set():
            debug("播放器已关闭，忽略暂停操作")
            return False
        if not mpv_handle:
            return False
        try:
            c_value = ctypes.c_int(1)
            result = self._dll_loader.dll.mpv_set_property(
                mpv_handle, b"pause", MpvFormat.FLAG, byref(c_value)
            )
            if result >= 0:
                with self._state_lock:
                    self._is_playing = False
                    self._is_paused = True
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"暂停操作异常: {e}")
            return False
    
    def _stop_internal(self, mpv_handle: c_void_p) -> bool:
        """内部停止实现"""
        if not mpv_handle:
            return False
        try:
            if self._stop_event.is_set():
                return False
            cmd_args = [b"stop", None]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)
            
            if result >= 0:
                with self._state_lock:
                    self._is_playing = False
                    self._is_paused = False
                    self._is_core_idle = True
                    self._position = 0.0
                self._queue_signal_if_changed('coreIdleChanged', True)
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"停止操作异常: {e}")
            return False
    
    def _seek_internal(self, mpv_handle: c_void_p, position: float, exact: bool = True, **kwargs) -> bool:
        """内部跳转实现"""
        if not mpv_handle:
            return False
        try:
            # 检查停止事件
            if self._stop_event.is_set():
                return False
            seek_mode = b"absolute+exact" if exact else b"absolute+keyframes"
            cmd_args = [b"seek", str(position).encode('utf-8'), seek_mode, None]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            return self._dll_loader.dll.mpv_command(mpv_handle, cmd_array) >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"seek操作异常: {e}")
            return False
    
    def _set_volume_internal(self, mpv_handle: c_void_p, volume: int, **kwargs) -> bool:
        """内部设置音量实现"""
        if not mpv_handle:
            return False
        try:
            if self._stop_event.is_set():
                return False
            volume = max(0, min(100, volume))
            c_value = c_double(float(volume))
            result = self._dll_loader.dll.mpv_set_property(
                mpv_handle, b"volume", MpvFormat.DOUBLE, byref(c_value)
            )
            if result >= 0:
                with self._state_lock:
                    self._volume = volume
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"设置音量异常: {e}")
            return False
    
    def _set_speed_internal(self, mpv_handle: c_void_p, speed: float, **kwargs) -> bool:
        """内部设置速度实现"""
        if not mpv_handle:
            return False
        try:
            if self._stop_event.is_set():
                return False
            speed = max(0.1, min(10.0, speed))
            c_value = c_double(speed)
            result = self._dll_loader.dll.mpv_set_property(
                mpv_handle, b"speed", MpvFormat.DOUBLE, byref(c_value)
            )
            if result >= 0:
                with self._state_lock:
                    self._speed = speed
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"设置速度异常: {e}")
            return False
    
    def _set_muted_internal(self, mpv_handle: c_void_p, muted: bool, **kwargs) -> bool:
        """内部设置静音实现"""
        if not mpv_handle:
            return False
        try:
            if self._stop_event.is_set():
                return False
            c_value = ctypes.c_int(1 if muted else 0)
            result = self._dll_loader.dll.mpv_set_property(
                mpv_handle, b"mute", MpvFormat.FLAG, byref(c_value)
            )
            if result >= 0:
                with self._state_lock:
                    self._muted = muted
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"设置静音异常: {e}")
            return False
    
    def _set_loop_internal(self, mpv_handle: c_void_p, loop_mode: str, **kwargs) -> bool:
        """内部设置循环模式实现"""
        if not mpv_handle:
            return False
        try:
            result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle, b"loop-file", loop_mode.encode('utf-8')
            )
            if result >= 0:
                with self._state_lock:
                    self._loop_mode = loop_mode
            return result >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"设置循环模式异常: {e}")
            return False
    
    def _set_vf_filter_internal(self, mpv_handle: c_void_p, filter_string: str, **kwargs) -> bool:
        """内部设置视频滤镜实现"""
        if not mpv_handle:
            return False
        try:
            if filter_string:
                # 使用vf add命令添加滤镜
                cmd_args = [b"vf", b"add", filter_string.encode('utf-8'), None]
                cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
                result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)

                # 尝试强制视频重新配置以应用滤镜
                if result >= 0:
                    try:
                        reconfig_args = [b"video-reconfig", None]
                        reconfig_array = (c_char_p * len(reconfig_args))(*reconfig_args)
                        self._dll_loader.dll.mpv_command(mpv_handle, reconfig_array)
                    except (RuntimeError, AttributeError, OSError):
                        pass

                return result >= 0
            else:
                # 清除滤镜
                clear_cmd = [b"vf", b"cl", None]
                clear_array = (c_char_p * len(clear_cmd))(*clear_cmd)
                result = self._dll_loader.dll.mpv_command(mpv_handle, clear_array)
                return result >= 0
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"设置vf滤镜失败: {e}")
            return False
    
    def _load_glsl_shader_internal(self, mpv_handle: c_void_p, shader_path: str, **kwargs) -> bool:
        """内部加载GLSL着色器实现（方式2）"""
        if not mpv_handle:
            return False
        try:
            # 使用load glsl-shaders命令
            cmd_args = [b"load", b"glsl-shaders", shader_path.encode('utf-8'), None]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)
            sanitize_path(shader_path)

            # 尝试强制视频重新配置
            if result >= 0:
                try:
                    reconfig_args = [b"video-reconfig", None]
                    reconfig_array = (c_char_p * len(reconfig_args))(*reconfig_args)
                    self._dll_loader.dll.mpv_command(mpv_handle, reconfig_array)
                except (RuntimeError, AttributeError, OSError):
                    pass

            return result >= 0
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"加载GLSL着色器失败: {e}")
            return False
    
    def _set_glsl_shaders_internal(self, mpv_handle: c_void_p, shader_list: str, **kwargs) -> bool:
        """内部设置GLSL着色器列表实现（方式3）"""
        if not mpv_handle:
            return False
        try:
            # 使用set glsl-shaders命令
            cmd_args = [b"set", b"glsl-shaders", shader_list.encode('utf-8'), None]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)

            if result < 0:
                result2 = self._dll_loader.dll.mpv_set_property_string(
                    mpv_handle, b"glsl-shaders", shader_list.encode('utf-8')
                )
                result = result2

            # 尝试强制视频重新配置
            if result >= 0:
                try:
                    reconfig_args = [b"video-reconfig", None]
                    reconfig_array = (c_char_p * len(reconfig_args))(*reconfig_args)
                    self._dll_loader.dll.mpv_command(mpv_handle, reconfig_array)
                except (RuntimeError, AttributeError, OSError):
                    pass

            return result >= 0
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"设置GLSL着色器失败: {e}")
            return False
    
    def _clear_glsl_shaders_internal(self, mpv_handle: c_void_p, **kwargs) -> bool:
        """内部清除GLSL着色器实现"""
        if not mpv_handle:
            return False
        try:
            # 使用glsl-shaders clr命令清除着色器
            cmd_args = [b"glsl-shaders", b"clr", None]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)
            return result >= 0
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"清除GLSL着色器失败: {e}")
            return False

    def _set_lut_internal(self, mpv_handle: c_void_p, lut_path: str, **kwargs) -> bool:
        """内部设置LUT实现（使用 options/lut 属性）"""
        if not mpv_handle:
            return False
        try:
            abs_path = os.path.abspath(lut_path).replace("\\", "/")
            # 初始化后必须使用 mpv_set_property_string，而非 mpv_set_option_string
            result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"options/lut",
                abs_path.encode('utf-8')
            )
            sanitize_path(abs_path)
            return result >= 0
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"设置LUT失败: {e}")
            return False

    def _clear_lut_internal(self, mpv_handle: c_void_p, **kwargs) -> bool:
        """内部清除LUT实现"""
        if not mpv_handle:
            return False
        try:
            # 初始化后必须使用 mpv_set_property_string，而非 mpv_set_option_string
            result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"options/lut",
                b""
            )
            return result >= 0
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"清除LUT失败: {e}")
            return False

    def _load_subtitle_internal(self, mpv_handle: c_void_p, subtitle_path: str, **kwargs) -> bool:
        """内部加载外部字幕实现"""
        if not mpv_handle:
            return False

        try:
            abs_path = os.path.abspath(subtitle_path)
            if not os.path.exists(abs_path):
                self._emit_error(MpvErrorCode.LOADING_FAILED, "字幕文件不存在")
                return False

            cmd_args = [
                b"sub-add",
                abs_path.encode("utf-8"),
                b"select",
                None
            ]
            cmd_array = (c_char_p * len(cmd_args))(*cmd_args)
            result = self._dll_loader.dll.mpv_command(mpv_handle, cmd_array)

            if result < 0:
                return False

            self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"sub-visibility",
                b"yes"
            )

            self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"sid",
                b"auto"
            )

            return True
        except (RuntimeError, AttributeError, OSError, UnicodeEncodeError) as e:
            error(f"加载字幕失败: {e}")
            return False

    def _get_subtitle_tracks_internal(self, mpv_handle: c_void_p) -> List[Dict[str, Any]]:
        """获取当前可用的字幕轨列表"""
        if not mpv_handle:
            return []

        tracks: List[Dict[str, Any]] = []

        try:
            track_count = self._get_property_int64(mpv_handle, "track-list/count") or 0

            for index in range(track_count):
                track_type = self._get_property_string(mpv_handle, f"track-list/{index}/type") or ""
                if track_type != "sub":
                    continue

                track_id = self._get_property_int64(mpv_handle, f"track-list/{index}/id")
                if track_id is None:
                    continue

                track_info = {
                    "id": int(track_id),
                    "type": track_type,
                    "title": self._get_property_string(mpv_handle, f"track-list/{index}/title") or "",
                    "lang": self._get_property_string(mpv_handle, f"track-list/{index}/lang") or "",
                    "selected": bool(self._get_property_flag(mpv_handle, f"track-list/{index}/selected")),
                    "external": bool(self._get_property_flag(mpv_handle, f"track-list/{index}/external")),
                    "external_filename": self._get_property_string(
                        mpv_handle,
                        f"track-list/{index}/external-filename"
                    ) or "",
                }
                tracks.append(track_info)
        except (RuntimeError, AttributeError, OSError, ValueError, TypeError) as e:
            error(f"获取字幕轨列表失败: {e}")
            return []

        return tracks

    def _get_subtitle_state_internal(self, mpv_handle: c_void_p) -> Dict[str, Any]:
        """获取当前字幕状态"""
        tracks = self._get_subtitle_tracks_internal(mpv_handle)
        sid_raw = self._get_property_string(mpv_handle, "sid")
        visibility = self._get_property_flag(mpv_handle, "sub-visibility")

        selected_track_id: Optional[int] = None
        if sid_raw and sid_raw not in ("no", "auto"):
            try:
                selected_track_id = int(sid_raw)
            except ValueError:
                selected_track_id = None

        selected_track = next((track for track in tracks if track.get("selected")), None)
        if selected_track is None and selected_track_id is not None:
            selected_track = next(
                (track for track in tracks if track.get("id") == selected_track_id),
                None
            )

        if selected_track is not None:
            selected_track_id = int(selected_track["id"])

        has_embedded = any(not track.get("external", False) for track in tracks)
        has_external = any(track.get("external", False) for track in tracks)
        has_available = len(tracks) > 0
        sid_is_disabled = sid_raw == "no"

        # 对于 mkv 等会自动启用默认字幕的情况，sid 可能保持为 "auto"，
        # 但此时字幕实际上已经在显示。只要字幕可见、存在可用字幕，且 sid 并未被显式关闭，
        # 就应视为当前有字幕正在被应用，以便控制栏字幕按钮正确高亮。
        is_visible = bool(visibility) if visibility is not None else (
            selected_track is not None or (has_available and not sid_is_disabled)
        )
        has_active = is_visible and (
            selected_track is not None or (has_available and not sid_is_disabled)
        )

        return {
            "has_available_subtitles": has_available,
            "has_embedded_subtitles": has_embedded,
            "has_external_subtitles": has_external,
            "is_subtitle_visible": is_visible,
            "has_active_subtitle": has_active,
            "selected_track_id": selected_track_id,
            "selected_track": selected_track,
            "selected_track_external": bool(selected_track.get("external", False)) if selected_track else False,
            "tracks": tracks,
        }

    def _set_subtitle_visibility_internal(self, mpv_handle: c_void_p, visible: bool, **kwargs) -> bool:
        """设置字幕可见性"""
        if not mpv_handle:
            return False

        try:
            visibility_value = b"yes" if visible else b"no"
            result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"sub-visibility",
                visibility_value
            )

            if result < 0:
                return False

            if not visible:
                sid_result = self._dll_loader.dll.mpv_set_property_string(
                    mpv_handle,
                    b"sid",
                    b"no"
                )
                return sid_result >= 0

            return True
        except (RuntimeError, AttributeError, OSError) as e:
            error(f"设置字幕可见性失败: {e}")
            return False

    def _set_subtitle_track_internal(
        self,
        mpv_handle: c_void_p,
        track_id: Union[int, str, None],
        **kwargs
    ) -> bool:
        """切换当前字幕轨"""
        if not mpv_handle:
            return False

        try:
            if track_id in (None, "", -1, "no"):
                return self._set_subtitle_visibility_internal(mpv_handle, False)

            sid_value = str(track_id).encode("utf-8")
            sid_result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"sid",
                sid_value
            )

            if sid_result < 0:
                return False

            visibility_result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"sub-visibility",
                b"yes"
            )
            return visibility_result >= 0
        except (RuntimeError, AttributeError, OSError, UnicodeEncodeError) as e:
            error(f"切换字幕轨失败: {e}")
            return False
    
    def _get_audio_tracks_internal(self, mpv_handle: c_void_p) -> List[Dict[str, Any]]:
        """获取当前可用的音轨列表"""
        if not mpv_handle:
            return []

        tracks: List[Dict[str, Any]] = []

        try:
            track_count = self._get_property_int64(mpv_handle, "track-list/count") or 0

            for index in range(track_count):
                track_type = self._get_property_string(mpv_handle, f"track-list/{index}/type") or ""
                if track_type != "audio":
                    continue

                track_id = self._get_property_int64(mpv_handle, f"track-list/{index}/id")
                if track_id is None:
                    continue

                codec = self._get_property_string(mpv_handle, f"track-list/{index}/codec") or ""
                decoder_desc = self._get_property_string(mpv_handle, f"track-list/{index}/decoder-desc") or ""
                audio_channels = self._get_property_string(mpv_handle, f"track-list/{index}/audio-channels") or ""
                demux_channels = self._get_property_string(mpv_handle, f"track-list/{index}/demux-channels") or ""
                samplerate = self._get_property_int64(mpv_handle, f"track-list/{index}/demux-samplerate")
                ff_index = self._get_property_int64(mpv_handle, f"track-list/{index}/ff-index")
                default_flag = self._get_property_flag(mpv_handle, f"track-list/{index}/default")
                forced_flag = self._get_property_flag(mpv_handle, f"track-list/{index}/forced")

                has_audio = any([
                    bool(codec.strip()),
                    bool(decoder_desc.strip()),
                    bool(audio_channels.strip()),
                    bool(demux_channels.strip()),
                    bool(samplerate and samplerate > 0),
                ])

                track_info = {
                    "id": int(track_id),
                    "type": track_type,
                    "title": self._get_property_string(mpv_handle, f"track-list/{index}/title") or "",
                    "lang": self._get_property_string(mpv_handle, f"track-list/{index}/lang") or "",
                    "selected": bool(self._get_property_flag(mpv_handle, f"track-list/{index}/selected")),
                    "external": bool(self._get_property_flag(mpv_handle, f"track-list/{index}/external")),
                    "external_filename": self._get_property_string(
                        mpv_handle,
                        f"track-list/{index}/external-filename"
                    ) or "",
                    "codec": codec,
                    "decoder_desc": decoder_desc,
                    "audio_channels": audio_channels,
                    "demux_channels": demux_channels,
                    "samplerate": int(samplerate) if samplerate is not None else 0,
                    "ff_index": int(ff_index) if ff_index is not None else None,
                    "default": bool(default_flag),
                    "forced": bool(forced_flag),
                    "has_audio": has_audio,
                }
                tracks.append(track_info)
        except (RuntimeError, AttributeError, OSError, ValueError, TypeError) as e:
            error(f"获取音轨列表失败: {e}")
            return []

        return tracks

    def _get_audio_state_internal(self, mpv_handle: c_void_p) -> Dict[str, Any]:
        """获取当前音轨状态"""
        tracks = self._get_audio_tracks_internal(mpv_handle)
        aid_raw = self._get_property_string(mpv_handle, "aid")

        selected_track_id: Optional[int] = None
        if aid_raw and aid_raw not in ("no", "auto"):
            try:
                selected_track_id = int(aid_raw)
            except ValueError:
                selected_track_id = None

        selected_track = next((track for track in tracks if track.get("selected")), None)
        if selected_track is None and selected_track_id is not None:
            selected_track = next(
                (track for track in tracks if track.get("id") == selected_track_id),
                None
            )

        if selected_track is not None:
            selected_track_id = int(selected_track["id"])

        track_count = len(tracks)
        valid_track_count = sum(1 for track in tracks if bool(track.get("has_audio")))

        return {
            "has_available_audio_tracks": valid_track_count > 0,
            "has_multiple_audio_tracks": track_count > 1,
            "track_count": track_count,
            "valid_track_count": valid_track_count,
            "selected_track_id": selected_track_id,
            "selected_track": selected_track,
            "tracks": tracks,
        }

    def _set_audio_track_internal(
        self,
        mpv_handle: c_void_p,
        track_id: Union[int, str, None],
        **kwargs
    ) -> bool:
        """切换当前音轨"""
        if not mpv_handle:
            return False

        try:
            aid_value = b"auto" if track_id in (None, "", "auto") else str(track_id).encode("utf-8")
            aid_result = self._dll_loader.dll.mpv_set_property_string(
                mpv_handle,
                b"aid",
                aid_value
            )
            return aid_result >= 0
        except (RuntimeError, AttributeError, OSError, UnicodeEncodeError) as e:
            error(f"切换音轨失败: {e}")
            return False

    def _set_window_id_internal(self, mpv_handle: c_void_p, window_id: int, **kwargs) -> bool:
        """内部设置窗口ID实现"""
        if not mpv_handle:
            return False
        try:
            with self._state_lock:
                self._window_id = window_id
            return self._dll_loader.dll.mpv_set_property_string(
                mpv_handle, b"wid", str(window_id).encode('utf-8')
            ) >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"设置窗口ID异常: {e}")
            return False
    
    def _set_window_size_internal(self, mpv_handle: c_void_p, width: int, height: int, **kwargs) -> bool:
        """内部设置窗口大小实现"""
        if not mpv_handle:
            return False
        try:
            return self._dll_loader.dll.mpv_set_property_string(
                mpv_handle, b"geometry", f"{width}x{height}".encode('utf-8')
            ) >= 0
        except Exception as e:
            if not self._stop_event.is_set():
                error(f"设置窗口大小异常: {e}")
            return False
    
    def _get_property_double(self, mpv_handle: c_void_p, name: str) -> Optional[float]:
        """获取双精度属性"""
        if not mpv_handle:
            return None
        c_value = c_double(0.0)
        result = self._dll_loader.dll.mpv_get_property(
            mpv_handle, name.encode('utf-8'), MpvFormat.DOUBLE, byref(c_value)
        )
        return c_value.value if result >= 0 else None

    def _get_property_int64(self, mpv_handle: c_void_p, name: str) -> Optional[int]:
        """获取整型属性"""
        if not mpv_handle:
            return None
        c_value = c_int64(0)
        result = self._dll_loader.dll.mpv_get_property(
            mpv_handle, name.encode('utf-8'), MpvFormat.INT64, byref(c_value)
        )
        return int(c_value.value) if result >= 0 else None

    def _get_property_flag(self, mpv_handle: c_void_p, name: str) -> Optional[bool]:
        """获取布尔属性"""
        if not mpv_handle:
            return None
        c_value = ctypes.c_int(0)
        result = self._dll_loader.dll.mpv_get_property(
            mpv_handle, name.encode('utf-8'), MpvFormat.FLAG, byref(c_value)
        )
        return bool(c_value.value) if result >= 0 else None
    
    def _get_property_string(self, mpv_handle: c_void_p, name: str) -> Optional[str]:
        """获取字符串属性"""
        if not mpv_handle:
            return None

        result_ptr = self._dll_loader.dll.mpv_get_property_string(
            mpv_handle, name.encode('utf-8')
        )
        if not result_ptr:
            return None

        try:
            raw_value = ctypes.string_at(result_ptr)
            return raw_value.decode('utf-8', errors='replace')
        finally:
            self._dll_loader.dll.mpv_free(result_ptr)
    
    def _emit_error(self, error_code: int, error_message: str):
        """发射错误信号（通过信号队列，由主线程处理）"""
        # 清理错误消息中的敏感路径
        safe_message = sanitize_path(error_message)
        self._enqueue_signal('errorOccurred', error_code, safe_message)
    
    def _send_command(self, cmd_type: MPVCommandType, *args, **kwargs) -> Any:
        """发送命令到工作线程并等待结果"""
        # 第一重检查：在获取锁之前快速检查停止事件或崩溃
        if self._stop_event.is_set() and cmd_type != MPVCommandType.CLOSE:
            return None

        # 快速检查：如果工作线程已崩溃，直接返回 None（不等待、不警告）
        if self._is_worker_crashed() and cmd_type not in (MPVCommandType.CLOSE, MPVCommandType.INITIALIZE):
            return None

        timeout = kwargs.get('timeout', self._command_timeout)
        result_event = threading.Event()
        result_holder: dict = {'result': None}
        command_enqueued = False

        # 锁保护范围仅限于状态检查和命令入队，入队后立即释放锁，
        # 避免其他调用方被阻塞在锁上等待（解决 _command_request_lock 阻塞问题）
        with self._command_request_lock:
            # 第二重检查：在锁保护下再次检查停止事件
            if self._stop_event.is_set() and cmd_type != MPVCommandType.CLOSE:
                return None

            with self._state_lock:
                if not self._initialized and cmd_type != MPVCommandType.CLOSE and cmd_type != MPVCommandType.INITIALIZE:
                    return None

            if not self._worker_thread or not self._worker_thread.is_alive():
                if cmd_type != MPVCommandType.INITIALIZE and cmd_type != MPVCommandType.CLOSE:
                    # 检测非预期线程死亡 → 标记崩溃
                    if not self._worker_exit_expected:
                        with self._worker_crash_lock:
                            self._worker_crashed = True
                            self._worker_crash_info = f"工作线程已死亡(命令 {cmd_type} 发送时检测到)"
                        error(f"检测到MPV工作线程已死亡，标记为崩溃状态")
                    warning(f"MPV工作线程未运行，忽略命令: {cmd_type}")
                return None

            command = {
                'type': cmd_type,
                'args': args,
                'kwargs': kwargs,
                'result_event': result_event,
                'result_holder': result_holder,
            }

            try:
                self._command_queue.put(command, block=False)
                command_enqueued = True
            except queue.Full:
                warning(f"命令队列已满({self._command_queue_maxsize})，丢弃最旧命令")
                try:
                    dropped_commands: list = []
                    close_command = None

                    while not self._command_queue.empty():
                        old_cmd = self._command_queue.get(block=False)
                        if old_cmd.get('type') == MPVCommandType.CLOSE:
                            close_command = old_cmd
                            break
                        dropped_commands.append(old_cmd)

                    if close_command is not None:
                        self._command_queue.put(close_command, block=False)

                    for old_cmd in dropped_commands:
                        self._resolve_command_result(old_cmd, None)
                except queue.Empty:
                    pass

                try:
                    self._command_queue.put(command, block=False)
                    command_enqueued = True
                except queue.Full:
                    error("命令队列仍然满，放弃执行命令")
                    self._resolve_command_result(command, None)
                    return None

        # 入队后立即通过 mpv_wakeup 唤醒阻塞在 mpv_wait_event 的工作线程（0ms 响应）
        if command_enqueued:
            with self._state_lock:
                active_handle = getattr(self, "_mpv_handle", None)
            if active_handle and self._dll_loader.dll is not None:
                try:
                    self._dll_loader.dll.mpv_wakeup(active_handle)
                except (OSError, AttributeError, ctypes.ArgumentError):
                    pass

        # 锁已释放，其他 _send_command 调用方可以继续入队
        if command_enqueued and result_event.wait(timeout):
            return result_holder.get('result')

        if command_enqueued:
            warning(f"命令 {cmd_type} 执行超时({timeout}s)")
        return None
    
    def initialize(self) -> bool:
        """
        初始化MPV播放器（会重置之前的崩溃状态）
        
        Returns:
            bool: 初始化是否成功
        """
        # 重置崩溃状态
        with self._worker_crash_lock:
            self._worker_crashed = False
            self._worker_crash_info = ""
        self._worker_exit_expected = False

        if self._initialized:
            return True
        
        if self._worker_thread and self._worker_thread.is_alive():
            return True
        
        self._stop_event.clear()
        self._initialized_event.clear()
        
        self._worker_thread = threading.Thread(
            target=self._worker_thread_func,
            name="MPVWorkerThread",
            daemon=True
        )
        self._worker_thread.start()
        
        if self._initialized_event.wait(timeout=10.0):
            return True
        
        return False
    
    @Slot()
    def _process_signal_queue(self):
        """处理信号队列（在主线程中执行）"""
        with self._pump_schedule_lock:
            self._immediate_pump_scheduled = False
        self._signal_process_count = 0
        try:
            while self._signal_process_count < self._max_signals_per_tick:
                try:
                    signal_data = self._signal_queue.get(block=False)
                    signal_name = signal_data[0]
                    self._signal_process_count += 1
                    
                    if signal_name == 'positionChanged':
                        # 丢弃策略：如果队列中还有待处理的 positionChanged，跳过本次发射
                        # 只保留最新的位置信号，防止 seek 时大量位置信号冻结 UI
                        _, position, duration = signal_data
                        if self._has_pending_signal('positionChanged'):
                            continue
                        self.positionChanged.emit(position, duration)
                    elif signal_name == 'seekFinished':
                        self.seekFinished.emit()
                    elif signal_name == 'durationChanged':
                        _, duration = signal_data
                        self.durationChanged.emit(duration)
                    elif signal_name == 'stateChanged':
                        _, is_playing = signal_data
                        self.stateChanged.emit(is_playing)
                    elif signal_name == 'bufferingChanged':
                        _, is_buffering = signal_data
                        self.bufferingChanged.emit(is_buffering)
                    elif signal_name == 'coreIdleChanged':
                        _, is_core_idle = signal_data
                        self.coreIdleChanged.emit(is_core_idle)
                    elif signal_name == 'volumeChanged':
                        _, volume = signal_data
                        self.volumeChanged.emit(volume)
                    elif signal_name == 'speedChanged':
                        _, speed = signal_data
                        self.speedChanged.emit(speed)
                    elif signal_name == 'mutedChanged':
                        _, muted = signal_data
                        self.mutedChanged.emit(muted)
                    elif signal_name == 'videoSizeChanged':
                        _, width, height = signal_data
                        self.videoSizeChanged.emit(width, height)
                    elif signal_name == 'fileLoaded':
                        _, file_path = signal_data
                        self.fileLoaded.emit(file_path)
                    elif signal_name == 'fileEnded':
                        _, reason = signal_data
                        self.fileEnded.emit(reason)
                    elif signal_name == 'errorOccurred':
                        _, error_code, error_msg = signal_data
                        self.errorOccurred.emit(error_code, error_msg)
                except queue.Empty:
                    break
                except (RuntimeError, TypeError) as e:
                    error(f"处理信号时出错: {e}")
                    break
        except (RuntimeError, TypeError) as e:
            error(f"处理信号队列时出错: {e}")

    def _has_pending_signal(self, signal_name: str) -> bool:
        """检查队列中是否还有指定类型的待处理信号（用于丢弃策略）"""
        try:
            with self._signal_queue_peek_lock:
                for item in self._signal_queue.queue:
                    if isinstance(item, (tuple, list)) and len(item) > 0 and item[0] == signal_name:
                        return True
        except Exception as exc:
            debug(f"信号队列探测失败（按信号未就绪处理）：{exc}")
        return False
    
    def load_file(self, file_path: str, is_audio: bool = False) -> bool:
        """
        加载媒体文件
        
        Args:
            file_path: 媒体文件路径
            is_audio: 是否为音频文件（True 时禁用视频轨 vid=no，防止 MPV
                      因封面图等内嵌视频轨而自建原生窗口）
            
        Returns:
            bool: 加载是否成功
        """
        result = self._send_command(MPVCommandType.LOAD_FILE, file_path, is_audio, timeout=30.0)
        return result if result is not None else False
    
    def play(self) -> bool:
        """
        开始/继续播放
        
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.PLAY, timeout=5.0)
        return result if result is not None else False
    
    def pause(self) -> bool:
        """
        暂停播放
        
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.PAUSE, timeout=5.0)
        return result if result is not None else False
    
    def toggle_pause(self) -> bool:
        """
        切换播放/暂停状态
        
        Returns:
            bool: 操作是否成功
        """
        with self._state_lock:
            is_paused = self._is_paused
        
        if is_paused or not self._is_playing:
            return self.play()
        else:
            return self.pause()
    
    def stop(self) -> bool:
        """
        停止播放
        
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.STOP, timeout=5.0)
        return result if result is not None else False
    
    def seek(self, position: float, exact: bool = True) -> bool:
        """
        跳转到指定位置
        
        Args:
            position: 目标位置（秒）
            exact: 是否精确跳转。拖动预览可设为 False 使用关键帧 seek 降低解码压力。
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SEEK, position, timeout=5.0, exact=exact)
        return result if result is not None else False
    
    def seek_relative(self, seconds: float) -> bool:
        """
        相对跳转
        
        Args:
            seconds: 相对偏移量（秒），正数向前，负数向后
            
        Returns:
            bool: 操作是否成功
        """
        with self._state_lock:
            current_pos = self._position
        return self.seek(current_pos + seconds)
    
    def set_volume(self, volume: int) -> bool:
        """
        设置音量
        
        Args:
            volume: 音量值（0-100）
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_VOLUME, volume, timeout=5.0)
        return result if result is not None else False
    
    def set_mute(self, muted: bool) -> bool:
        """
        设置静音状态
        
        Args:
            muted: 是否静音
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_MUTED, muted, timeout=5.0)
        return result if result is not None else False
    
    def set_muted(self, muted: bool) -> bool:
        """
        设置静音状态（兼容API）
        
        Args:
            muted: 是否静音
            
        Returns:
            bool: 操作是否成功
        """
        return self.set_mute(muted)
    
    def toggle_mute(self) -> bool:
        """
        切换静音状态
        
        Returns:
            bool: 操作是否成功
        """
        with self._state_lock:
            muted = self._muted
        return self.set_mute(not muted)
    
    def set_speed(self, speed: float) -> bool:
        """
        设置播放速度
        
        Args:
            speed: 播放速度（0.1-10.0）
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_SPEED, speed, timeout=5.0)
        return result if result is not None else False
    
    def set_loop(self, loop_mode: str) -> bool:
        """
        设置循环播放模式
        
        Args:
            loop_mode: 循环模式 ("no": 不循环, "yes": 单文件循环, "playlist": 播放列表循环)
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_LOOP, loop_mode, timeout=5.0)
        return result if result is not None else False
    
    def set_loop_mode(self, mode: str) -> bool:
        """
        设置循环播放模式（兼容旧API）
        
        Args:
            mode: 循环模式
            
        Returns:
            bool: 操作是否成功
        """
        return self.set_loop(mode)
    
    def set_vf_filter(self, filter_string: str) -> bool:
        """
        设置视频滤镜（如LUT）
        
        Args:
            filter_string: 滤镜字符串，如 "lut3d=file=path/to/lut.cube"
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_VF_FILTER, filter_string, timeout=5.0)
        return result if result is not None else False
    
    def load_glsl_shader(self, shader_path: str) -> bool:
        """
        加载GLSL着色器（方式2）
        
        Args:
            shader_path: 着色器文件路径
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.LOAD_GLSL_SHADER, shader_path, timeout=5.0)
        return result if result is not None else False
    
    def set_glsl_shaders(self, shader_list: str) -> bool:
        """
        设置GLSL着色器列表（方式3）
        
        Args:
            shader_list: 着色器列表JSON字符串
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_GLSL_SHADERS, shader_list, timeout=5.0)
        return result if result is not None else False
    
    def clear_glsl_shaders(self) -> bool:
        """
        清除所有GLSL着色器
        
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.CLEAR_GLSL_SHADERS, timeout=5.0)
        return result if result is not None else False
    
    def set_lut(self, lut_path: str) -> bool:
        """
        设置LUT（使用--lut选项）
        
        Args:
            lut_path: LUT文件路径（.cube格式）
            
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_LUT, lut_path, timeout=5.0)
        return result if result is not None else False
    
    def clear_lut(self) -> bool:
        """
        清除LUT
        
        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.CLEAR_LUT, timeout=5.0)
        return result if result is not None else False

    def load_subtitle(self, subtitle_path: str) -> bool:
        """
        加载外部字幕文件

        Args:
            subtitle_path: 字幕文件路径

        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.LOAD_SUBTITLE, subtitle_path, timeout=5.0)
        return result if result is not None else False

    def get_subtitle_state(self) -> Dict[str, Any]:
        """
        获取当前字幕状态

        Returns:
            Dict[str, Any]: 字幕状态字典
        """
        result = self._send_command(MPVCommandType.GET_SUBTITLE_STATE, timeout=1.0)
        return result if isinstance(result, dict) else {}

    def get_subtitle_tracks(self) -> List[Dict[str, Any]]:
        """
        获取当前字幕轨列表

        Returns:
            List[Dict[str, Any]]: 字幕轨列表
        """
        result = self._send_command(MPVCommandType.GET_SUBTITLE_TRACKS, timeout=1.0)
        return result if isinstance(result, list) else []

    def set_subtitle_visibility(self, visible: bool) -> bool:
        """
        设置字幕可见性

        Args:
            visible: 是否显示字幕

        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_SUBTITLE_VISIBILITY, visible, timeout=5.0)
        return result if result is not None else False

    def set_subtitle_track(self, track_id: Union[int, str, None]) -> bool:
        """
        切换当前字幕轨

        Args:
            track_id: 字幕轨ID，传入None或"no"表示隐藏字幕

        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_SUBTITLE_TRACK, track_id, timeout=5.0)
        return result if result is not None else False
    
    def get_audio_state(self) -> Dict[str, Any]:
        """
        获取当前音轨状态

        Returns:
            Dict[str, Any]: 音轨状态字典
        """
        result = self._send_command(MPVCommandType.GET_AUDIO_STATE, timeout=1.0)
        return result if isinstance(result, dict) else {}

    def get_audio_tracks(self) -> List[Dict[str, Any]]:
        """
        获取当前音轨列表

        Returns:
            List[Dict[str, Any]]: 音轨列表
        """
        result = self._send_command(MPVCommandType.GET_AUDIO_TRACKS, timeout=1.0)
        return result if isinstance(result, list) else []

    def set_audio_track(self, track_id: Union[int, str, None]) -> bool:
        """
        切换当前音轨

        Args:
            track_id: 音轨ID，传入None或"auto"表示自动选择

        Returns:
            bool: 操作是否成功
        """
        result = self._send_command(MPVCommandType.SET_AUDIO_TRACK, track_id, timeout=5.0)
        return result if result is not None else False

    def set_window_id(self, window_id: int) -> bool:
        """
        设置渲染窗口ID
        
        Args:
            window_id: 窗口句柄ID
            
        Returns:
            bool: 设置是否成功
        """
        result = self._send_command(MPVCommandType.SET_WINDOW_ID, window_id, timeout=10.0)
        return result if result is not None else False
    
    def set_window_size(self, width: int, height: int) -> bool:
        """
        设置MPV渲染窗口大小
        
        Args:
            width: 窗口宽度
            height: 窗口高度
            
        Returns:
            bool: 设置是否成功
        """
        result = self._send_command(MPVCommandType.SET_WINDOW_SIZE, width, height, timeout=5.0)
        return result if result is not None else False
    
    def refresh_video(self) -> bool:
        """刷新视频渲染"""
        return True
    
    def set_geometry(self, x: int, y: int, width: int, height: int) -> bool:
        """设置MPV渲染窗口几何尺寸"""
        return self.set_window_size(width, height)
    
    def set_position(self, position: float) -> bool:
        """设置播放位置"""
        return self.seek(position)
    
    def get_position(self) -> Optional[float]:
        """
        获取当前播放位置
        
        Returns:
            Optional[float]: 当前位置（秒），失败返回None
        """
        result = self._send_command(MPVCommandType.GET_POSITION, timeout=1.0)
        return result
    
    def get_position_cached(self) -> Optional[float]:
        """直接读取缓存的当前播放位置，不向MPV线程发送命令"""
        with self._state_lock:
            return self._position if self._initialized else None
    
    def get_duration(self) -> Optional[float]:
        """
        获取视频总时长
        
        Returns:
            Optional[float]: 总时长（秒），失败返回None
        """
        result = self._send_command(MPVCommandType.GET_DURATION, timeout=1.0)
        return result
    
    def get_duration_cached(self) -> Optional[float]:
        """直接读取缓存的媒体总时长，不向MPV线程发送命令"""
        with self._state_lock:
            return self._duration if self._initialized else None
    
    def get_volume(self) -> int:
        """
        获取当前音量
        
        Returns:
            int: 音量值（0-100）
        """
        with self._state_lock:
            return self._volume
    
    def get_volume_cached(self) -> int:
        """直接读取缓存的当前音量"""
        with self._state_lock:
            return self._volume
    
    def get_speed(self) -> float:
        """
        获取当前播放速度
        
        Returns:
            float: 播放速度
        """
        with self._state_lock:
            return self._speed
    
    def get_speed_cached(self) -> float:
        """直接读取缓存的当前播放速度"""
        with self._state_lock:
            return self._speed
    
    def is_playing(self) -> bool:
        """
        获取播放状态
        
        Returns:
            bool: 是否正在播放
        """
        with self._state_lock:
            return self._is_playing
    
    def is_playing_cached(self) -> bool:
        """直接读取缓存的播放状态"""
        with self._state_lock:
            return self._is_playing
    
    def is_paused(self) -> bool:
        """
        获取暂停状态
        
        Returns:
            bool: 是否暂停
        """
        with self._state_lock:
            return self._is_paused
    
    def is_paused_cached(self) -> bool:
        """直接读取缓存的暂停状态"""
        with self._state_lock:
            return self._is_paused

    def is_core_idle(self) -> bool:
        """获取 mpv ``core-idle`` 状态（``True`` 表示当前未实际推进播放时钟）。

        加载预热、首帧未出、缓冲、seek 过渡或暂停期间均为 ``True``，
        直到 ``PLAYBACK_RESTART`` 实际起播后才变为 ``False``。

        Returns:
            bool: 是否处于核心空闲态。
        """
        with self._state_lock:
            return self._is_core_idle

    def is_core_idle_cached(self) -> bool:
        """直接读取缓存的 ``core-idle`` 状态。"""
        with self._state_lock:
            return self._is_core_idle
    
    def is_muted(self) -> bool:
        """
        获取静音状态
        
        Returns:
            bool: 是否静音
        """
        with self._state_lock:
            return self._muted
    
    def is_muted_cached(self) -> bool:
        """直接读取缓存的静音状态"""
        with self._state_lock:
            return self._muted
    
    def get_loop_mode(self) -> str:
        """
        获取循环播放模式
        
        Returns:
            str: 循环模式
        """
        with self._state_lock:
            return self._loop_mode
    
    def get_current_file(self) -> str:
        """
        获取当前播放的文件路径
        
        Returns:
            str: 文件路径
        """
        with self._state_lock:
            return self._current_file
    
    def get_video_size(self) -> tuple:
        """
        获取视频尺寸
        
        Returns:
            tuple: (宽度, 高度)，失败返回(0, 0)
        """
        result = self._send_command(MPVCommandType.GET_VIDEO_SIZE, timeout=1.0)
        return result if result is not None else (0, 0)

    def take_screenshot(self, file_path: str, include_subtitles: bool = True) -> bool:
        """
        截取当前帧
        
        Args:
            file_path: 保存路径
            include_subtitles: 是否包含字幕
            
        Returns:
            bool: 操作是否成功
        """
        if not file_path:
            return False
        result = self._send_command(
            MPVCommandType.TAKE_SCREENSHOT,
            file_path,
            include_subtitles,
            timeout=5.0,
        )
        return bool(result)

    def _screenshot_internal(
        self,
        mpv_handle: c_void_p,
        file_path: str,
        include_subtitles: bool = True,
        **kwargs,
    ) -> bool:
        """工作线程内同步执行 mpv ``screenshot-to-file`` 命令。

        Args:
            mpv_handle: 工作线程持有的 mpv 句柄。
            file_path: 保存路径（png/jpg 由扩展名决定）。
            include_subtitles: True 含字幕（``subtitles`` 模式），False 仅画面。
            **kwargs: 兼容命令队列透传的 ``timeout`` 等参数。

        Returns:
            bool: mpv 命令返回码 >= 0 视为成功。
        """
        if not file_path:
            return False
        mode = "subtitles" if include_subtitles else "video"
        argv = (c_char_p * 4)(
            b"screenshot-to-file",
            str(file_path).encode("utf-8", errors="replace"),
            mode.encode("ascii"),
            None,
        )
        result = self._dll_loader.dll.mpv_command(mpv_handle, argv)
        return int(result) >= 0

    @staticmethod
    def _process_events_for(ms: int) -> None:
        """
        非阻塞等待：使用 threading.Event.wait 替代 QEventLoop，
        避免从非主线程调用 QEventLoop.exec() 导致的未定义行为。
        """
        threading.Event().wait(ms / 1000.0)

    def pre_cleanup(self):
        """
        预清理 - 让 MPV 进入空闲状态，加速后续销毁
        在调用 close() 之前先调用此方法，可以显著缩短销毁时间
        注意：所有操作都通过命令队列发送，避免在工作线程外直接操作MPV句柄
        使用 threading.Event.wait 代替 QEventLoop，确保线程安全
        """
        with self._state_lock:
            if not self._initialized:
                return
        
        # 如果正在关闭，跳过预清理
        if self._stop_event.is_set():
            return
        
        try:
            # 1. 先暂停播放（停止解码器工作）- 使用命令队列
            self._send_command(MPVCommandType.PAUSE, timeout=0.5)
            # 等待暂停状态生效 - 使用事件循环代替 time.sleep
            for _ in range(5):
                with self._state_lock:
                    if self._is_paused:
                        break
                self._process_events_for(5)
            
            # 2. 停止播放（释放文件句柄）- 使用命令队列
            self._send_command(MPVCommandType.STOP, timeout=0.5)
            # 等待停止状态生效
            for _ in range(5):
                with self._state_lock:
                    if not self._is_playing:
                        break
                self._process_events_for(5)
            
            # 3. 清除视频滤镜/LUT（如果有）- 使用命令队列
            try:
                self._send_command(MPVCommandType.CLEAR_GLSL_SHADERS, timeout=0.3)
                self._send_command(MPVCommandType.SET_VF_FILTER, "", timeout=0.3)
                self._send_command(MPVCommandType.CLEAR_LUT, timeout=0.3)
            except (RuntimeError, TypeError):
                pass

        except (RuntimeError, TypeError) as e:
            error(f"预清理时出错: {e}")
    
    def close(self, async_mode=False, timeout=2.0):
        """
        关闭播放器并释放资源

        Args:
            async_mode: 是否异步关闭（True=立即返回，后台清理）
            timeout: 同步模式下的最大等待时间（秒）
        """
        with self._state_lock:
            if not self._initialized and not self._worker_thread:
                return

        # 标记退出为预期行为（即使线程已崩溃，也抑制后续二次崩溃检测）
        self._worker_exit_expected = True

        # 预清理 - 让 MPV 进入空闲状态（如果线程已崩溃则跳过）
        if not self._is_worker_crashed():
            try:
                self.pre_cleanup()
            except Exception as exc:
                debug(f"关闭前预清理失败（继续强制收尾）：{exc}")

        # 发送关闭命令（使用短超时，如果已崩溃则跳过）
        if not self._is_worker_crashed():
            try:
                self._send_command(MPVCommandType.CLOSE, timeout=0.5)
            except Exception as exc:
                debug(f"发送关闭命令失败（继续强制收尾）：{exc}")

        # 标记停止，阻止新的普通命令继续进入
        self._stop_event.set()

        # 清空命令队列，释放等待的线程
        self._clear_command_queue()

        if async_mode:
            cleanup_thread = threading.Thread(
                target=self._async_cleanup,
                args=(timeout,),
                daemon=True,
                name="MPVCleanupThread"
            )
            cleanup_thread.start()
        else:
            self._sync_cleanup(timeout)

    def _clear_command_queue(self):
        """清空命令队列，防止阻塞"""
        try:
            while not self._command_queue.empty():
                try:
                    command = self._command_queue.get(block=False)
                    self._resolve_command_result(command, None)
                except queue.Empty:
                    break
        except Exception as exc:
            debug(f"关闭时清空命令队列失败（等待方按各自超时兜底）：{exc}")

    def _sync_cleanup(self, timeout=2.0):
        """同步清理 - 等待工作线程结束"""
        if self._worker_thread and self._worker_thread.is_alive():
            self._worker_thread.join(timeout=timeout)

            # 如果还在运行，记录警告
            if self._worker_thread.is_alive():
                warning(f"工作线程未在 {timeout}s 内结束")
                # 不强制终止，因为可能导致资源泄漏

        self._worker_thread = None

        with self._state_lock:
            self._initialized = False
            self._is_playing = False
            self._is_paused = False
            self._is_core_idle = True

    
    def _async_cleanup(self, timeout=3.0):
        """异步清理 - 在后台完成"""
        try:
            if self._worker_thread and self._worker_thread.is_alive():
                self._worker_thread.join(timeout=timeout)

            self._worker_thread = None

            with self._state_lock:
                self._initialized = False
                self._is_playing = False
                self._is_paused = False
                self._is_core_idle = True

            # info("异步清理完成")
        except Exception as e:
            error(f"异步清理出错: {e}")
    
    def _is_worker_crashed(self) -> bool:
        """检查工作线程是否已崩溃"""
        with self._worker_crash_lock:
            return self._worker_crashed

    def get_worker_crash_info(self) -> str:
        """
        获取工作线程崩溃信息

        Returns:
            str: 崩溃描述，若无崩溃返回空字符串
        """
        with self._worker_crash_lock:
            return self._worker_crash_info

    def reset_crash_state(self):
        """重置崩溃状态（供重新初始化前调用）"""
        with self._worker_crash_lock:
            self._worker_crashed = False
            self._worker_crash_info = ""
        self._worker_exit_expected = False
        info("MPV工作线程崩溃状态已重置")

    def is_closing(self):
        """检查是否正在关闭"""
        return self._stop_event.is_set()

    def is_operational(self) -> bool:
        """检查核心是否可接受命令（worker 存活且未在关闭中）。

        覆盖三类不可操作状态：worker 线程尚未启动或意外死亡
        （GPU 崩溃、mpv SHUTDOWN 等）、stop_event 已置位、初始化未完成。

        Returns:
            bool: True 表示核心当前可接受命令
        """
        worker = self._worker_thread
        return bool(
            worker is not None
            and worker.is_alive()
            and not self._stop_event.is_set()
            and self._initialized
        )

    def get_queue_overflow_count(self) -> int:
        """获取事件队列溢出累计次数（诊断用）"""
        return self._queue_overflow_count
    
    def wait_for_close(self, timeout=5.0):
        """
        等待关闭完成
        
        Args:
            timeout: 最大等待时间（秒）
            
        Returns:
            bool: 是否在超时前完成关闭
        """
        if not self._worker_thread:
            return True
        
        self._worker_thread.join(timeout=timeout)
        return not self._worker_thread.is_alive()
    
    def __del__(self):
        """析构函数"""
        try:
            self.close()
        except (RuntimeError, AttributeError):
            pass
