#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0 — 设置管理器 V2

全新的设置分类树（v2），专注于核心配置项目的持久化存储与管理。
与 v1 SettingsManager 完全独立，使用独立的 JSON 文件和分类结构。

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>
"""

from __future__ import annotations

import copy
import json
import os
import threading
from typing import Any, Dict, Optional

from sopeek.core.shortcuts.keymap import Keymap
from sopeek.utils.version_info import UPDATE_SOURCES


# =============================================================================
# 全量组件配色 — 用于向后兼容 legacy get_color() / render_qss() 调用
# 内嵌 JSON 字符串，settings.json 丢失时作为自动生成的模板。
# =============================================================================
_DEFAULT_COLORS_JSON = json.loads("""\
{
  "common": {
    "background": {
      "primary": "#1a1a1a",
      "tertiary": "#2a2a2a",
      "card": "#2d2d2d",
      "card_hover": "#333333",
      "input": "#3a3a3a",
      "input_hover": "#424242",
      "panel": "#222222"
    },
    "text": {
      "primary": "#e8e8e8",
      "secondary": "#a0a0a0",
      "tertiary": "#6b6b6b",
      "disabled": "#4a4a4a"
    },
    "border": {
      "default": "#3a3a3a",
      "light": "#333333",
      "divider": "#383838"
    },
    "accent": {
      "primary": "#07c160",
      "hover": "#06ad56",
      "active": "#059a4c",
      "secondary": "#3b82f6",
      "warning": "#f59e0b",
      "danger": "#ef4444",
      "info": "#3b82f6",
      "purple": "#8b5cf6",
      "success": "#07c160",
      "default": "#a0a0a0"
    },
    "state": {
      "disabled": {
        "text": "#4a4a4a",
        "bg": "#3a3a3a"
      },
      "hover": {
        "bg": "#2a2a2a"
      },
      "selected": {
        "bg": "#2d2d2d"
      }
    }
  },
  "mica": {
    "tint_color": "#202020B4",
    "fallback_fill": "#202020"
  },
  "button": {
    "primary": {
      "bg": "#07c160",
      "bg_hover": "#06ad56",
      "bg_active": "#059a4c",
      "text": "#ffffff",
      "shadow": "#07C1604C"
    },
    "secondary": {
      "bg": "#3a3a3a",
      "bg_hover": "#424242",
      "bg_active": "#2a2a2a",
      "text": "#a0a0a0",
      "text_hover": "#e8e8e8",
      "border": "#3a3a3a",
      "border_hover": "#6b6b6b"
    },
    "ghost": {
      "bg": "#00000000",
      "bg_hover": "#2a2a2a",
      "bg_active": "#2a2a2a",
      "text": "#a0a0a0",
      "text_hover": "#e8e8e8"
    },
    "danger": {
      "bg": "#00000000",
      "bg_hover": "#EF44441A",
      "bg_active": "#EF44441A",
      "text": "#ef4444"
    },
    "info": {
      "bg": "#00000000",
      "bg_hover": "#3B82F61A",
      "bg_active": "#3B82F61A",
      "text": "#3b82f6"
    },
    "disabled": {
      "bg": "#3a3a3a",
      "text": "#4a4a4a"
    }
  },
  "checkbox": {
    "border": "#3a3a3a",
    "accent": "#07c160",
    "checkmark": "#ffffff",
    "label_text": "#e8e8e8",
    "label_disabled": "#E8E8E880"
  },
  "radio": {
    "border": "#3a3a3a",
    "accent": "#07c160",
    "label_text": "#e8e8e8"
  },
  "toggle": {
    "track_off": "#555555",
    "track_on": "#07c160",
    "thumb": "#ffffff",
    "shadow": "#0000004C",
    "thumb_disabled": "#6b6b6b",
    "track_disabled": "#3a3a3a"
  },
  "slider": {
    "track_bg": "#444444",
    "track_fill": "#07c160",
    "thumb": "#ffffff",
    "thumb_shadow": "#00000066",
    "tick_fill": "#FFFFFF4D",
    "tick_empty": "#6B6B6B66"
  },
  "sidebar": {
    "bg": "#1a1a1a",
    "text_active": "#e8e8e8",
    "text_inactive": "#a0a0a0",
    "icon_inactive": "#a0a0a0",
    "icon_active": "#07c160",
    "indicator": "#4a4a4a",
    "indicator_hover": "#5a5a5a",
    "section_label_expanded": "#e8e8e8",
    "section_label_collapsed": "#a0a0a0",
    "item_bg_normal": "#2A2A2A00",
    "item_bg_hover": "#2a2a2a"
  },
  "accordion": {
    "text_primary": "#e8e8e8",
    "text_tertiary": "#6b6b6b",
    "divider": "#383838",
    "bg_hover": "#2a2a2a",
    "border": "#3a3a3a"
  },
  "breadcrumb": {
    "text_primary": "#e8e8e8",
    "text_secondary": "#a0a0a0",
    "text_tertiary": "#6b6b6b",
    "hover_bg": "#2a2a2a",
    "active_bg": "#1e1e1e",
    "border": "#3a3a3a",
    "container_bg": "#2a2a2a",
    "icon": "#6b6b6b"
  },
  "cascader": {
    "bg": "#2d2d2d",
    "border": "#3a3a3a",
    "text": "#e8e8e8",
    "text_secondary": "#888888",
    "text_disabled": "#555555",
    "divider": "#333333",
    "accent": "#07c160",
    "input_bg_closed": "#2a2a2a",
    "input_border_closed": "#2d2d2d",
    "arrow_closed": "#444444",
    "arrow_open": "#777777",
    "tick": "#888888"
  },
  "carousel": {
    "accent": "#07c160",
    "chevron": "#ffffff",
    "arrow_bg": "#00000080",
    "arrow_hover": "#000000B3",
    "dot_inactive": "#FFFFFF66",
    "dot_hover": "#FFFFFFB3",
    "dot_out": "#2a2a2a",
    "dot_border": "#3a3a3a",
    "slide_bg": "#1e1e1e"
  },
  "combobox": {
    "selected_text": "#ffffff"
  },
  "context_menu": {
    "danger_text": "#ef4444",
    "panel_bg": "#2d2d2d",
    "text": "#e8e8e8",
    "border": "#3a3a3a",
    "item_hover_bg": "#333333",
    "item_disabled_text": "#4a4a4a",
    "separator": "#383838"
  },
  "date_picker": {
    "accent": "#07c160",
    "border": "#3a3a3a",
    "bg_card": "#2a2a2a",
    "bg_input": "#323232",
    "bg_input_hover": "#3c3c3c",
    "divider": "#404040",
    "text_primary": "#e8e8e8",
    "text_secondary": "#9a9a9a",
    "text_tertiary": "#6b6b6b",
    "shadow": "#00000050",
    "panel_bg": "#2a2a2a",
    "panel_border": "#3a3a3a",
    "selected_text": "#ffffff",
    "outside_text": "#6b6b6b",
    "time_colon": "#6b6b6b",
    "time_ampm": "#9a9a9a"
  },
  "dialog": {
    "body_bg": "#1a1a1a",
    "body_border": "#2a2a2a",
    "shadow": "#00000080",
    "footer_border": "#2a2a2a",
    "close_text": "#a0a0a0",
    "close_hover_bg": "#2a2a2a",
    "close_hover_text": "#e8e8e8",
    "message_text": "#a0a0a0",
    "about_product": "#e8e8e8",
    "about_version": "#a0a0a0",
    "about_copyright": "#6b6b6b",
    "type_colors": {
      "default": {
        "title": "#e8e8e8",
        "icon_bg": "#2a2a2a",
        "icon_color": "#a0a0a0"
      },
      "success": {
        "title": "#07c160",
        "icon_bg": "#07C16026",
        "icon_color": "#07c160"
      },
      "danger": {
        "title": "#ef4444",
        "icon_bg": "#EF444426",
        "icon_color": "#ef4444"
      },
      "info": {
        "title": "#3b82f6",
        "icon_bg": "#3B82F626",
        "icon_color": "#3b82f6"
      }
    }
  },
  "divider": {
    "line": "#383838",
    "text": "#6b6b6b"
  },
  "drawer": {
    "backdrop": "#00000099",
    "shadow": "#00000080",
    "header_border": "#383838",
    "header_title": "#e8e8e8",
    "footer_border": "#383838"
  },
  "file_picker": {
    "disabled_bg": "#3a3a3a",
    "disabled_text": "#4a4a4a",
    "disabled_border": "#333333",
    "drop_bg": "#2a2a2a",
    "drop_text": "#e8e8e8",
    "drop_border": "#555555",
    "hover_bg": "#383838",
    "hover_text": "#e8e8e8",
    "hover_border": "#6b6b6b",
    "error_bg": "#3a3a3a",
    "error_text": "#a0a0a0",
    "error_border": "#3a3a3a",
    "dragover_bg": "#07C1600C",
    "dragover_border": "#07c160",
    "drag_icon": "#07c160",
    "browse_text": "#6b6b6b"
  },
  "info_card": {
    "bg": "#1e1e1e",
    "bg_hover": "#252525",
    "border": "#2e2e2e",
    "media_bg": "#2a2a2a",
    "title": "#e8e8e8",
    "subtitle": "#a0a0a0",
    "desc": "#6b6b6b",
    "icon": "#a0a0a0",
    "overlay_bg": "#0000007F",
    "shadow": "#00000028",
    "disabled_media": "#444444",
    "disabled_icon": "#666666",
    "disabled_title": "#666666",
    "disabled_subtitle": "#666666",
    "disabled_desc": "#666666"
  },
  "lineedit": {
    "border_error": "#ef4444",
    "border": "#3a3a3a",
    "focus_border": "#07c160",
    "focus_border_error": "#ef4444",
    "bg": "#3a3a3a",
    "text": "#e8e8e8",
    "selection_bg": "#07c160",
    "selection_text": "#ffffff",
    "disabled_text": "#4a4a4a",
    "disabled_border": "#333333"
  },
  "notification_badge": {
    "panel_bg": "#2d2d2d",
    "panel_border": "#3a3a3a",
    "divider": "#383838",
    "text_primary": "#e8e8e8",
    "text_secondary": "#a0a0a0",
    "text_tertiary": "#6b6b6b",
    "hover_bg": "#3a3a3a",
    "accent_green": "#07c160",
    "count_bg": "#EF444426",
    "count_text": "#ef4444",
    "unread_dot": "#07c160",
    "icon_success": "#07c160",
    "icon_warning": "#f59e0b",
    "icon_error": "#ef4444",
    "icon_info": "#3b82f6"
  },
  "number_input": {
    "arrow": "#a0a0a0",
    "text": "#e8e8e8",
    "selection_bg": "#07c160",
    "selection_text": "#ffffff",
    "container_bg": "#3a3a3a",
    "error_bg_tint": "#EF444426",
    "error_border": "#ef4444",
    "focus_border": "#07c160",
    "border": "#3a3a3a",
    "disabled_border": "#3a3a3a"
  },
  "pagination": {
    "bg": "#3a3a3a",
    "bg_hover": "#424242",
    "bg_active": "#07c160",
    "text": "#a0a0a0",
    "text_hover": "#e8e8e8",
    "text_active": "#ffffff",
    "text_ellipsis": "#6b6b6b"
  },
  "player_bar": {
    "bar_bg": "#2D2D2DF2",
    "bar_border": "#2e2e2e",
    "popup_bg": "#1e1e1e",
    "popup_border": "#2e2e2e",
    "speed_selected_bg": "#07C1601E",
    "speed_selected_text": "#07c160",
    "speed_normal_text": "#a0a0a0",
    "value_text": "#e8e8e8",
    "label_text": "#6b6b6b",
    "volume_fill": "#07C16019",
    "volume_value": "#07c160",
    "volume_label": "#a0a0a0"
  },
  "progress": {
    "track_bg": "#3a3a3a",
    "stripe": "#FFFFFF26",
    "label_text": "#a0a0a0"
  },
  "progress_circle": {
    "track_bg": "#3a3a3a",
    "center_text": "#e8e8e8"
  },
  "steps": {
    "pending": {
      "border": "#3a3a3a",
      "bg": "#3a3a3a",
      "text": "#6b6b6b"
    },
    "current": {
      "border": "#07c160",
      "bg": "#07C16019",
      "text": "#07c160"
    },
    "completed": {
      "border": "#07c160",
      "bg": "#07c160",
      "text": "#ffffff"
    },
    "error": {
      "border": "#ef4444",
      "bg": "#EF444419",
      "text": "#ef4444"
    },
    "connector_pending": "#3a3a3a",
    "connector_completed": "#07c160"
  },
  "table": {
    "status_active": "#07c160",
    "status_inactive": "#a0a0a0",
    "status_error": "#ef4444",
    "status_warning": "#f59e0b",
    "bg": "#2d2d2d",
    "border": "#333333",
    "gridline": "#383838",
    "header_text": "#e8e8e8",
    "header_bg": "#333333",
    "alt_row_bg": "#2a2a2a",
    "alt_row_text": "#a0a0a0",
    "cell_border_bottom": "#333333",
    "cell_border_right": "#383838",
    "selected_row_bg": "#2d2d2d",
    "selected_row_text": "#e8e8e8",
    "empty_text": "#6b6b6b"
  },
  "tabs": {
    "text_secondary": "#a0a0a0",
    "text_primary": "#e8e8e8",
    "accent": "#07c160",
    "disabled": "#4a4a4a",
    "divider": "#383838"
  },
  "tag": {
    "default_bg": "#2a2a2a",
    "default_text": "#a0a0a0",
    "default_border": "#3a3a3a",
    "primary_bg": "#07C16026",
    "primary_text": "#07c160",
    "primary_border": "#07C1604C",
    "warning_bg": "#F59E0B26",
    "warning_text": "#f59e0b",
    "warning_border": "#F59E0B4C",
    "danger_bg": "#EF444426",
    "danger_text": "#ef4444",
    "danger_border": "#EF44444C",
    "info_bg": "#3B82F626",
    "info_text": "#3b82f6",
    "info_border": "#3B82F64C",
    "close_fallback": "#a0a0a0"
  },
  "textarea": {
    "disabled_bg": "#2a2a2a",
    "hover_bg": "#424242",
    "bg": "#3a3a3a",
    "border_error": "#ef4444",
    "border": "#3a3a3a",
    "focus_border_error": "#ef4444",
    "focus_border": "#07c160",
    "text": "#e8e8e8",
    "selection_bg": "#07c160",
    "selection_text": "#ffffff",
    "disabled_text": "#4a4a4a",
    "disabled_border": "#333333",
    "label_text": "#e8e8e8",
    "desc_text": "#6b6b6b",
    "counter_error": "#ef4444",
    "counter_normal": "#6b6b6b"
  },
  "timeline": {
    "line": "#383838",
    "text_primary": "#e8e8e8",
    "text_secondary": "#a0a0a0",
    "text_tertiary": "#6b6b6b"
  },
  "tooltip": {
    "bubble_bg": "#2a2a2a",
    "bubble_border": "#3a3a3a",
    "text": "#e8e8e8"
  }
}
""")


def _build_default_colors() -> Dict[str, Any]:
    """构建完整默认配色：简化配色 + 全量组件配色（顶层键无重叠）。"""
    colors: Dict[str, Any] = {
        "accent": {
            "primary": "#3A9DCB",
            "danger": "#ef4444",
            "warning": "#f59e0b",
            "info": "#3b82f6",
            "purple": "#8b5cf6",
        },
        "gray": {
            "g1": "#1a1a1a",
            "g2": "#3e3e3e",
            "g3": "#888888",
            "g4": "#ffffff",
            "black": "#000000",
        },
        "gray_light": {
            "g1": "#ebebeb",
            "g2": "#e0e0e0",
            "g3": "#888888",
            "g4": "#1a1a1a",
            "black": "#000000",
        },
    }
    colors.update(_DEFAULT_COLORS_JSON)
    return colors


# 性能档位取值（与 core/native 三钩子对齐）。
PERFORMANCE_PROFILES: tuple[str, str, str] = (
    "performance",
    "balanced",
    "powersave",
)

#: 默认性能档位：均衡。
DEFAULT_PERFORMANCE_PROFILE: str = "balanced"

#: 已登记的更新源标识（唯一事实来源是 ``version_info.UPDATE_SOURCES``）。
UPDATE_SOURCE_KEYS: tuple[str, ...] = tuple(UPDATE_SOURCES)


# ── V2 分类树默认值 ──────────────────────────────────────────────
# "分类树 v2" — 全新的扁平化配置参数结构，按功能域分组。
# colors 包含所有配色数据（简化 + 全量组件），settings.json 丢失时
# 自动以此为模板生成。
DEFAULT_SETTINGS_V2: Dict[str, Any] = {
    "version": 2,
    "appearance": {
        "theme": "dark",           # 实际生效值："light" | "dark"（跟随模式下为系统解析结果）
        "theme_mode": "dark",      # 用户偏好："light"（白天） | "dark"（夜晚） | "system"（跟随系统）
        "accent_color": "#3A9DCB",
        "colors": _build_default_colors(),
        # 背景米卡效果可调参数（设置窗口「外观」页滑动条）
        "mica": {
            "blur_radius": 200,    # 背景模糊半径（px）
            "saturation": 4.5,     # 背景色饱和度倍率（1.0 = 原始）
            "contrast": 1.5,       # 背景色对比度倍率（1.0 = 原始）
            "tint_opacity": 70,    # 叠加层透明度（%，0-100）
        },
        # 自定义窗口背景（设置窗口「外观」页「窗口背景」区块）
        "background": {
            "mode": "mica",   # 背景模式："mica"（云母） | "image"（图像） | "minimalist"（简约）
            "image": "",      # 自定义图片文件名（位于 assets/backgrounds/ 下，空字符串 = 未设置）
            "ambient": True,  # 弥散氛围开关（简约模式下将主题色作为背景氛围层，默认开启）
            "blur": 0,        # 图像模式模糊半径（整数 px，0-200，默认不模糊）
            "transparency": 80,  # 图像模式透明度（%，0-100，默认 80% 很透明）
            # 音频播放背景效果（设置页「外观」页）：
            # "fluid"（流体动态背景，默认） | "aurora"（极光光谱背景） | "cover"（封面高斯模糊 + 主色遮罩）
            "audio_effect": "fluid",
            # 动态背景帧率（设置页「外观」页，作用于流体与极光背景）：
            # "auto"（跟随屏幕刷新率，默认） | "120" | "60" | "45" | "30" | "15" | "static"（静止）
            "audio_fps": "auto",
            # 动态背景（流体与极光）失焦自动暂停（设置页「外观」页，默认 False 不暂停）：
            "fluid_pause_on_blur": False,
        },
        # 缩略图右下角文件类型角标开关（设置窗口「外观」页，默认开启）
        "show_thumbnail_type_badge": True,
    },
    "performance": {
        # 性能档位（设置页「性能档位」三段选择）：
        # "performance"（性能） | "balanced"（均衡，默认） | "powersave"（省电）。
        # 启动时由 app.main._init_settings_manager 应用，提交时经
        # SettingsLayout._submit_settings 下发到三钩子
        #（platform_gpu.apply_gpu_profile / platform_threads
        # .apply_process_power_policy / platform_timing.set_active_profile）。
        # 注意：工作线程钩子（MMCSS/钉核）在线程入口注册，只影响
        # 新建/下轮工作线程会话，不追溯已在跑的线程。
        "profile": "balanced",
        # 使用硬件加速（设置页「使用硬件加速」开关，默认开启）：
        # 开启后下次启动经 SPK-Launcher.exe 请求独立显卡；启动器缺失或
        # PE 导出校验失败时自动回退直启。
        "hardware_acceleration": True,
        # 图形设备偏好（设置页「图形设备」下拉框，仅开启硬件加速时生效）：
        # "auto"（默认，自动优先高性能独显）或指定显卡编码
        # "adapter:<index>:<vendor_hex>:<device_hex>:<description>"。
        "gpu_preference": "auto",
    },
    "general": {
        # 主界面布局（设置页「通用」分类）：
        # "classic"（经典三栏） | "workspace"（预览优先，新布局）。
        # 启动时由 MainWindow._load_layout_settings 读取；设置页
        # 保存路径经 MainWindow.set_layout_mode 即时生效。
        "layout_mode": "workspace",
        # AI 功能入口（设置页「通用」分类，默认关闭）：
        # 开启后 PDF / 文本预览器显示 AI 按钮与侧边抽屉；实际 AI
        # 能力为长期规划，关闭时预览器完全不创建相关控件。
        "enable_ai_entry": False,
        # 网络/映射盘与光驱（设置页「通用」分类，默认关闭）：
        # 开启后文件选择器「All」视图额外列出 DRIVE_REMOTE 与
        # DRIVE_CDROM；启动时读取，提交时经
        # MainWindow.set_include_remote_drives 即时生效。
        "include_remote_drives": False,
        # 空白区右键返回上一级（设置页「通用」分类，默认关闭）：
        # 开启后仅在「页面无需滚动」且右键点落在空卡片位（卡片本该
        # 占用的矩形）时返回上一级；卡片间缝隙、需滚动时均不触发。
        # 启动时读取，提交时经
        # MainWindow.set_blank_right_click_go_back 即时生效。
        "blank_right_click_go_back": False,
        # 显示隐藏文件（设置页「通用」分类，默认关闭）：
        # 开启后文件选择器显示带「隐藏」属性（FILE_ATTRIBUTE_HIDDEN）的
        # 文件与文件夹（与 Windows 资源管理器默认行为一致）。
        "show_hidden_files": False,
        # 显示受保护的系统文件（设置页「通用」分类，默认关闭）：
        # 从属于「显示隐藏文件」，仅在后者开启时生效；开启后额外显示同时
        # 带「隐藏+系统」双重属性（FILE_ATTRIBUTE_HIDDEN |
        # FILE_ATTRIBUTE_SYSTEM）的受保护操作系统文件/文件夹。仅带「系统」
        # 属性（如重定向后的桌面/下载/音乐等系统文件夹）的条目恒可见，
        # 与资源管理器口径一致。
        "show_system_files": False,
        # 全局浮窗（设置页「通用」分类，默认关闭）：在桌面显示可拖入/
        # 拖出文件的悬浮窗。默认关闭——浮窗是可选增强，不应在新装/缺键
        # 的旧配置上自动出现在桌面。启动时由 MainWindow._load_general_toggles
        # 读取；提交时经 MainWindow.set_floating_pool_enabled 即时生效。
        "floating_pool_enabled": False,
        # 全局浮窗贴边吸附（设置页「通用」分类，默认开启）：浮窗拖动
        # 靠近屏幕边缘时自动吸附；关闭后仍夹回屏内、仅不吸附。启动时
        # 由 MainWindow._load_general_toggles 读取；提交时经
        # MainWindow.set_floating_pool_snap_enabled 即时生效。
        "floating_pool_snap_enabled": True,
        # 启动时检查更新（设置页「检查更新」页，默认开启）：应用启动后
        # 静默检查新版本（每 24 小时最多一次）。启动策略每次直读该键，
        # 提交时经 SettingLayout._submit_settings 落盘。
        "check_updates_on_startup": True,
        # 关闭主窗口时的行为（设置页「通用」分类，默认 "ask"）：
        # "ask"（每次询问） | "tray"（最小化到系统托盘） | "quit"（直接退出）。
        # 启动时由 MainWindow._load_close_action 读取，提交时经
        # MainWindow.set_close_action 下发。
        "close_action": "ask",
        # Office 文档预览方式（设置页「通用」分类，默认 "native"）：
        # "native"（直接托管系统 Office/WPS 预览组件，原生渲染与滚动） |
        # "pdf"（Office/WPS → PDF，再走 PDF 预览器）。
        # native 不可用或加载失败时自动回退为 pdf。启动时由
        # MainWindow._load_office_preview_mode 读取，提交时经
        # MainWindow.set_office_preview_mode 下发。
        "office_preview_mode": "native",
        # 系统缩略图缓存与自动分层预热（设置页「通用」分类，默认开启）：
        # 进入目录时先零网络读 Windows thumbcache_*.db，再快抽/异步提取；
        # 专业格式或系统提取失败自动回退 Sopeek 内置 Rust/FFmpeg/Python 引擎。
        "system_thumbnail_cache": True,
        # 视频静帧信息栏偏好策略（设置页「通用」分类，默认 "remember"）：
        # "remember"（记住上次选择） | "reset"（每次截取重置为默认开启并全选）。
        "video_frame_pref_mode": "remember",
        # 上次静帧导出弹窗的偏好（仅在 video_frame_pref_mode == "remember" 时读写）：
        # 存 unchecked_keys 保证新增或按需出现的元信息字段默认仍被勾选。
        "video_frame_last_prefs": {
            "show_info_bar": True,
            "unchecked_keys": [],
        },
    },
    "update": {
        # 更新检查源（设置页「检查更新」页，默认 GitHub）：
        # "github"（官方 GitHub） | "gitcode"（GitCode 国内镜像）。
        # 启动检查与手动检查都读取该键；设置页修改先暂存，点击「确定」后生效。
        "source": "github",
    },
    "shortcuts": {
        "bindings": {},
    },
}


#: 点号路径读取缺失哨兵（``None`` 是合法设置值，不能作为缺失标记）。
_MISSING: object = object()

#: 模块级文件 IO 锁：同一进程内可能存在多个 SettingsManagerV2 实例
#: （应用引导层、设置窗口、退出钩子等）。跨实例的「读盘 → 合并 → 写盘」
#: 必须串行化，实例自身的内存锁（``self._lock``）无法覆盖这一场景。
_FILE_IO_LOCK = threading.RLock()


def _get_by_path(data: Dict[str, Any], key_path: str, default: Any = None) -> Any:
    """按点号路径读取嵌套字典值。

    Args:
        data: 源字典。
        key_path: 点号路径，如 ``"appearance.theme"``。
        default: 路径缺失时的返回值。

    Returns:
        Any: 路径对应值；路径不存在时返回 *default*。
    """
    node: Any = data
    for part in key_path.split("."):
        if not isinstance(node, dict) or part not in node:
            return default
        node = node[part]
    return node


def _set_by_path(data: Dict[str, Any], key_path: str, value: Any) -> None:
    """按点号路径写入嵌套字典值（原地修改）。

    中间层缺失或非字典时自动补建/替换为空字典，与
    :meth:`SettingsManagerV2.set` 的内存写入口径一致。

    Args:
        data: 目标字典。
        key_path: 点号路径。
        value: 待写入的值（深拷贝后写入，避免共享引用）。
    """
    parts = key_path.split(".")
    node: Any = data
    for part in parts[:-1]:
        child = node.get(part)
        if not isinstance(child, dict):
            child = {}
            node[part] = child
        node = child
    node[parts[-1]] = copy.deepcopy(value)


def _default_settings_path() -> str:
    """返回默认设置文件路径 ``<data>/config/settings.json``。

    统一经 :func:`sopeek._paths.settings_file` 解析；首次访问前触发一次
    存储布局迁移，避免新代码先写出默认文件而阻断旧设置迁移。

    Returns:
        str: 默认设置文件绝对路径。
    """
    from sopeek.storage_layout import ensure_layout
    from sopeek._paths import settings_file

    ensure_layout()
    return str(settings_file())


class SettingsManagerV2:
    """全新的设置管理器 V2。

    管理独立的 V2 分类树配置，与旧版 SettingsManager 完全解耦。
    支持点号分隔的 key 路径读写（如 ``appearance.theme``）。
    线程安全：内部使用可重入锁（``RLock``）保护所有读写操作。

    存储位置：应用数据目录 ``config/settings.json``（原子写盘 + 大小校验）。
    写盘为「按改动键合并」语义：:meth:`save` 只回写本次改动过的键，
    不会用内存快照整份覆盖磁盘，防止多实例相互丢更新（2026-10 修复）。
    """

    #: 设置文件大小上限（10MB）：超出视为损坏，加载时回退默认树并重写。
    MAX_SETTINGS_FILE_BYTES: int = 10 * 1024 * 1024

    def __init__(self, file_path: Optional[str] = None) -> None:
        """初始化 V2 设置管理器。

        Args:
            file_path: JSON 文件路径。为 ``None`` 时使用
                应用数据目录下的 ``config/settings.json``。
        """
        # 使用可重入锁：get()/get_all() 在持锁状态下会调用 load()，
        # 非重入 Lock 会在此自锁死锁（历史缺陷，2026-09 修复）。
        self._lock = threading.RLock()
        self._file_path: str = file_path if file_path is not None else _default_settings_path()
        self._settings: Dict[str, Any] = {}
        self._loaded = False
        # 本次会话经 set() 改动过的键路径：save() 只把这些键合并写盘，
        # 避免旧实例的内存快照整份回写覆盖其他写入方的新值（2026-10 修复）。
        self._dirty_paths: set[str] = set()

    # ── 属性 ─────────────────────────────────────────────────────

    @property
    def file_path(self) -> str:
        """当前 V2 设置文件路径。"""
        return self._file_path

    # ── 加载 / 保存 ───────────────────────────────────────────────

    def load(self, force: bool = False) -> Dict[str, Any]:
        """从磁盘加载 V2 设置。

        若文件不存在或损坏，返回默认 V2 分类树并写盘。
        多次调用安全——首次加载后返回缓存。

        Args:
            force: 为 ``True`` 时忽略缓存重新读盘（外部写入后刷新用）。

        Returns:
            Dict[str, Any]: V2 设置字典。
        """
        with self._lock:
            if self._loaded and not force:
                return self._settings

            if not os.path.exists(self._file_path):
                self._settings = self._copy_defaults()
                self._loaded = True
                with _FILE_IO_LOCK:
                    self._write()
                return self._settings

            try:
                with _FILE_IO_LOCK:
                    self._settings = self._read_disk_settings()
            except (json.JSONDecodeError, OSError, ValueError):
                from sopeek.utils.atomic_json import quarantine_corrupt

                recovered: Optional[Dict[str, Any]] = None
                backup_path = f"{self._file_path}.bak"
                try:
                    if os.path.getsize(backup_path) <= self.MAX_SETTINGS_FILE_BYTES:
                        with open(backup_path, "r", encoding="utf-8") as f:
                            backup_data = json.load(f)
                        if isinstance(backup_data, dict):
                            recovered = self._merge_with_defaults(backup_data)
                except (OSError, json.JSONDecodeError, ValueError):
                    recovered = None

                quarantine_corrupt(self._file_path)
                self._settings = (
                    recovered if recovered is not None else self._copy_defaults()
                )
                with _FILE_IO_LOCK:
                    self._write()

            self._loaded = True
            return self._settings

    def save(self) -> None:
        """把本次改动过的键合并写入磁盘（不整份覆盖）。

        语义（2026-10 修复「设置页所有选项重启后恢复默认」）：

        - 无改动键：直接返回不写盘——旧实现在退出/主题切换等场景会把
          启动时的内存快照整份回写，覆盖设置页刚落盘的用户修改；
        - 有改动键：在模块级文件锁内重新读盘并与默认树合并，把改动键
          的当前值叠加到最新磁盘内容上，再原子写盘并清空改动记录；
        - 磁盘文件缺失/损坏：以默认树为基座合并；
        - 其他读取失败（权限/占用）与写盘失败：异常向上抛且保留改动
          记录（可重试），由调用方决定提示方式，不静默吞错。
        """
        with self._lock:
            if not self._dirty_paths:
                return
            with _FILE_IO_LOCK:
                try:
                    base = self._read_disk_settings()
                except (FileNotFoundError, json.JSONDecodeError, ValueError):
                    base = self._copy_defaults()
                # OSError（权限/占用等）不在此捕获：向上抛，保留脏键可重试。
                for key_path in sorted(self._dirty_paths):
                    value = _get_by_path(self._settings, key_path, _MISSING)
                    if value is _MISSING:
                        continue
                    _set_by_path(base, key_path, value)
                self._settings = base
                self._write()
            self._dirty_paths.clear()

    def get_all(self) -> Dict[str, Any]:
        """获取完整的 V2 设置字典副本。"""
        with self._lock:
            if not self._loaded:
                self.load()
            return dict(self._settings)  # shallow copy

    def reset_to_defaults(self) -> None:
        """将 V2 设置重置为默认值并立即写盘。"""
        with self._lock:
            self._settings = self._copy_defaults()
            self._dirty_paths.clear()
            with _FILE_IO_LOCK:
                self._write()

    # ── 点号路径读写 ──────────────────────────────────────────────

    def get(self, key_path: str, default: Any = None) -> Any:
        """通过点号路径读取 V2 设置值。

        Args:
            key_path: 点号路径，如 ``"appearance.theme"``。
            default: 路径不存在时的默认值。

        Returns:
            Any: 设置值，路径不存在时返回 *default*。
        """
        with self._lock:
            if not self._loaded:
                self.load()

            keys = key_path.split(".")
            value = self._settings
            try:
                for key in keys:
                    value = value[key]
                return value
            except (KeyError, TypeError):
                return default

    def set(self, key_path: str, value: Any) -> bool:
        """通过点号路径设置 V2 设置值（仅更新内存）。

        调用 :meth:`save` 将变更写盘。

        Args:
            key_path: 点号路径，如 ``"appearance.theme"``。
            value: 要设置的值。

        Returns:
            bool: 值有变更返回 ``True``，无变化返回 ``False``。
        """
        with self._lock:
            if not self._loaded:
                self.load()

            keys = key_path.split(".")
            target = self._settings
            for key in keys[:-1]:
                if key not in target or not isinstance(target[key], dict):
                    target[key] = {}
                target = target[key]

            if keys[-1] in target and target[keys[-1]] == value:
                return False

            target[keys[-1]] = value
            self._dirty_paths.add(key_path)
            return True

    # ── 内部方法 ──────────────────────────────────────────────────

    @staticmethod
    def _deep_merge_colors(base: Dict[str, Any], override: Dict[str, Any]) -> Dict[str, Any]:
        """深度合并配色字典，*override* 中的值优先。

        适用于旧版 V2 文件缺少全量配色字段时的平滑迁移：
        确保默认中的全量组件配色不会被旧文件覆盖丢失。
        """
        result = dict(base)
        for key, val in override.items():
            if key in result and isinstance(result[key], dict) and isinstance(val, dict):
                result[key] = SettingsManagerV2._deep_merge_colors(result[key], val)
            else:
                result[key] = val
        return result

    def _read_disk_settings(self) -> Dict[str, Any]:
        """读取磁盘设置文件并与默认树合并（调用方需持有 ``_FILE_IO_LOCK``）。

        Returns:
            Dict[str, Any]: 合并默认值后的完整设置字典。

        Raises:
            FileNotFoundError: 文件不存在。
            json.JSONDecodeError: JSON 解析失败。
            ValueError: 文件过大或根节点类型非法。
            OSError: 其他读取失败（权限/占用等）。
        """
        # 大小校验：异常巨大的文件视为损坏（防手误/损坏写盘）。
        if os.path.getsize(self._file_path) > self.MAX_SETTINGS_FILE_BYTES:
            raise ValueError("settings file too large")
        with open(self._file_path, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("invalid root type")
        return self._merge_with_defaults(data)

    def _write(self) -> None:
        """将 ``self._settings`` 原子写入 JSON 文件（已处于锁内）。

        使用统一原子写工具：同目录临时文件 → ``fsync`` → ``os.replace``；
        写入前保留一份 ``settings.json.bak``，主文件损坏时可回退。
        """
        from sopeek.utils.atomic_json import write_json_atomic

        write_json_atomic(
            self._file_path,
            self._settings,
            indent=4,
            backup=True,
        )

    def _copy_defaults(self) -> Dict[str, Any]:
        """深拷贝默认 V2 设置。"""
        return json.loads(json.dumps(DEFAULT_SETTINGS_V2))

    def _merge_with_defaults(self, loaded: Dict[str, Any]) -> Dict[str, Any]:
        """将加载的设置与默认值合并，确保所有键存在。"""
        merged = self._copy_defaults()

        if not isinstance(loaded, dict):
            return merged

        # 合并 version
        if "version" in loaded and isinstance(loaded["version"], int):
            merged["version"] = loaded["version"]

        shortcuts_loaded = loaded.get("shortcuts")
        if isinstance(shortcuts_loaded, dict):
            merged["shortcuts"]["bindings"] = Keymap(
                shortcuts_loaded.get("bindings")
            ).overrides

        # 逐域合并（嵌套 dict 整体替换，不含逐叶合并）
        if "appearance" in loaded and isinstance(loaded["appearance"], dict):
            app_loaded = loaded["appearance"]
            for key in merged["appearance"]:
                if key in app_loaded:
                    # colors 需要深度合并以保留默认全量组件配色
                    if key == "colors" and isinstance(app_loaded[key], dict):
                        merged["appearance"][key] = self._deep_merge_colors(
                            merged["appearance"][key], app_loaded[key]
                        )
                        # 旧版浅色画布默认 #f5f5f5 过亮，会导致纯白半透明面板
                        # 缺乏层次感；仅迁移精确旧默认值，不覆盖自定义配色。
                        gray_light = merged["appearance"][key].get("gray_light")
                        if (
                            isinstance(gray_light, dict)
                            and isinstance(gray_light.get("g1"), str)
                            and gray_light["g1"].strip().lower() == "#f5f5f5"
                        ):
                            gray_light["g1"] = "#ebebeb"
                    # background 浅合并：旧文件缺 blur/transparency 时以
                    # 后续版本默认值补齐，已有值保持不变；中间版本的
                    # opacity（不透明度 %）按 transparency = 100 - opacity
                    # 迁移后清理（两者语义互补，视觉保持一致）。
                    elif key == "background" and isinstance(
                        app_loaded[key], dict
                    ):
                        loaded_bg = app_loaded[key]
                        merged_bg = dict(merged["appearance"][key])
                        merged_bg.update(loaded_bg)
                        # 注意：缺键检测必须看落盘原始数据（loaded_bg），不能看
                        # 合并后的 merged_bg——后者已被默认值预填 transparency。
                        if "transparency" not in loaded_bg and (
                            "opacity" in loaded_bg
                        ):
                            try:
                                legacy = int(
                                    round(float(loaded_bg.get("opacity", 20)))
                                )
                            except (TypeError, ValueError):
                                legacy = 20
                            merged_bg["transparency"] = max(
                                0, min(100, 100 - legacy)
                            )
                        merged_bg.pop("opacity", None)
                        merged_bg.setdefault("blur", 0)
                        merged_bg.setdefault("transparency", 80)
                        if not isinstance(
                            merged_bg.get("fluid_pause_on_blur"), bool
                        ):
                            merged_bg["fluid_pause_on_blur"] = False
                        merged["appearance"][key] = merged_bg
                    # mica 浅合并：旧文件只写入了部分 mica 参数时，缺失
                    # 参数以当前版本默认值补齐（如 saturation/contrast）。
                    elif key == "mica" and isinstance(app_loaded[key], dict):
                        merged_mica = dict(merged["appearance"][key])
                        merged_mica.update(app_loaded[key])
                        merged["appearance"][key] = merged_mica
                    elif key == "show_thumbnail_type_badge":
                        if isinstance(app_loaded[key], bool):
                            merged["appearance"][key] = app_loaded[key]
                    else:
                        merged["appearance"][key] = app_loaded[key]

        # performance 域合并：profile 为扁平键，只接受三档合法值；
        # 旧文件缺键或非法值时回退默认 balanced（不抛异常）。
        # hardware_acceleration 为布尔白名单键，非布尔值一律丢弃并回退 True。
        if "performance" in loaded and isinstance(loaded["performance"], dict):
            perf_loaded = loaded["performance"]
            staged_profile = perf_loaded.get("profile", None)
            if isinstance(staged_profile, str) and (
                staged_profile in PERFORMANCE_PROFILES
            ):
                merged["performance"]["profile"] = staged_profile
            staged_hw_accel = perf_loaded.get("hardware_acceleration", None)
            if isinstance(staged_hw_accel, bool):
                merged["performance"]["hardware_acceleration"] = staged_hw_accel
            staged_gpu_pref = perf_loaded.get("gpu_preference", None)
            if isinstance(staged_gpu_pref, str):
                cleaned_gpu_pref = staged_gpu_pref.strip()
                if cleaned_gpu_pref and len(cleaned_gpu_pref) <= 256:
                    merged["performance"]["gpu_preference"] = cleaned_gpu_pref

        # general 域合并：layout_mode 只接受 classic/workspace；
        # 旧文件缺键或非法值时保留默认 workspace（不抛异常）。
        # enable_ai_entry / include_remote_drives / blank_right_click_go_back /
        # show_hidden_files / show_system_files 为布尔白名单键，非布尔值
        # （含字符串 "true"）一律丢弃、回退默认 False；
        # floating_pool_enabled 同为布尔白名单键，回退默认 False（默认关闭）；
        # floating_pool_snap_enabled 回退默认 True（浮窗子选项）。
        # close_action 为字符串白名单键（ask/tray/quit），回退默认 "ask"。
        # 不在此回读
        # 会导致用户开关落盘后每次加载被静默丢弃（无法跨重启持久化，
        # Oracle B1 回归守卫）。
        if "general" in loaded and isinstance(loaded["general"], dict):
            general_loaded = loaded["general"]
            staged_layout = general_loaded.get("layout_mode", None)
            if staged_layout in ("classic", "workspace"):
                merged["general"]["layout_mode"] = staged_layout
            staged_ai = general_loaded.get("enable_ai_entry", None)
            if isinstance(staged_ai, bool):
                merged["general"]["enable_ai_entry"] = staged_ai
            staged_remote = general_loaded.get("include_remote_drives", None)
            if isinstance(staged_remote, bool):
                merged["general"]["include_remote_drives"] = staged_remote
            staged_blank_back = general_loaded.get("blank_right_click_go_back", None)
            if isinstance(staged_blank_back, bool):
                merged["general"]["blank_right_click_go_back"] = staged_blank_back
            staged_hidden = general_loaded.get("show_hidden_files", None)
            if isinstance(staged_hidden, bool):
                merged["general"]["show_hidden_files"] = staged_hidden
            staged_system = general_loaded.get("show_system_files", None)
            if isinstance(staged_system, bool):
                merged["general"]["show_system_files"] = staged_system
            staged_floating_pool = general_loaded.get(
                "floating_pool_enabled", None
            )
            if isinstance(staged_floating_pool, bool):
                merged["general"]["floating_pool_enabled"] = staged_floating_pool
            staged_floating_pool_snap = general_loaded.get(
                "floating_pool_snap_enabled", None
            )
            if isinstance(staged_floating_pool_snap, bool):
                merged["general"]["floating_pool_snap_enabled"] = (
                    staged_floating_pool_snap
                )
            # check_updates_on_startup 同为默认 True 的布尔白名单键：
            # 非布尔值（含 "false"、0）丢弃并回退 True；旧文件缺键亦为 True。
            staged_check_updates = general_loaded.get(
                "check_updates_on_startup", None
            )
            if isinstance(staged_check_updates, bool):
                merged["general"]["check_updates_on_startup"] = (
                    staged_check_updates
                )
            # close_action 为字符串白名单键（"ask"/"tray"/"quit"）：
            # 非字符串或不在白名单内（含旧文件缺键）一律保留默认 "ask"。
            staged_close_action = general_loaded.get("close_action", None)
            if isinstance(staged_close_action, str) and staged_close_action in (
                "ask",
                "tray",
                "quit",
            ):
                merged["general"]["close_action"] = staged_close_action
            # office_preview_mode 为字符串白名单键（"pdf"/"native"）：
            # 非字符串或不在白名单内（含旧文件缺键）一律保留默认 "native"。
            staged_office_mode = general_loaded.get("office_preview_mode", None)
            if isinstance(staged_office_mode, str) and staged_office_mode in (
                "pdf",
                "native",
            ):
                merged["general"]["office_preview_mode"] = staged_office_mode
            # system_thumbnail_cache 为默认 True 的布尔白名单键：
            # 非布尔值丢弃并回退 True；旧文件缺键亦为 True。
            staged_sys_thumb = general_loaded.get("system_thumbnail_cache", None)
            if isinstance(staged_sys_thumb, bool):
                merged["general"]["system_thumbnail_cache"] = staged_sys_thumb
            # video_frame_pref_mode 为字符串白名单键（"remember"/"reset"）。
            staged_vf_mode = general_loaded.get("video_frame_pref_mode", None)
            if isinstance(staged_vf_mode, str) and staged_vf_mode in (
                "remember",
                "reset",
            ):
                merged["general"]["video_frame_pref_mode"] = staged_vf_mode
            # video_frame_last_prefs 为嵌套字典：逐键合并并校验字段类型。
            staged_vf_prefs = general_loaded.get("video_frame_last_prefs", None)
            if isinstance(staged_vf_prefs, dict):
                show_bar = staged_vf_prefs.get("show_info_bar", None)
                if isinstance(show_bar, bool):
                    merged["general"]["video_frame_last_prefs"]["show_info_bar"] = show_bar
                unchecked = staged_vf_prefs.get("unchecked_keys", None)
                if isinstance(unchecked, list):
                    merged["general"]["video_frame_last_prefs"]["unchecked_keys"] = [
                        str(k) for k in unchecked if isinstance(k, str)
                    ]

        # update 域合并：source 只接受已登记的更新源标识（github/gitcode），
        # 旧文件缺键或非法值时回退默认 github（不抛异常）。
        if "update" in loaded and isinstance(loaded["update"], dict):
            staged_source = loaded["update"].get("source", None)
            if (
                isinstance(staged_source, str)
                and staged_source in UPDATE_SOURCE_KEYS
            ):
                merged["update"]["source"] = staged_source

        # 保留磁盘上不在默认树中的顶层域（如 app / file_selector /
        # file_staging / video 等运行时数据），避免每次加载/合并写盘时
        # 被默认树整体丢弃（用户数据丢失的既有缺陷，2026-10 修复）。
        for key, value in loaded.items():
            if key not in merged:
                merged[key] = copy.deepcopy(value)

        return merged
