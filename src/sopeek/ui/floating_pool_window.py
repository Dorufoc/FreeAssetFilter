# -*- coding: utf-8 -*-
"""FloatingPoolWindow — 全局存储池浮窗窗口本体。

无父顶层窗口（``Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint``）：
不进入任务栏，主窗口最小化或被遮挡时仍常驻桌面；``WA_ShowWithoutActivating``
保证显示 / 重建时不会抢走用户当前应用的输入焦点。

视觉与动效
----------
窗口是一个 **透明画布**，真正被看到的是 ``paintEvent`` 里按状态绘制的一张
「卡片」：窗口几何负责命中区域与布局，卡片几何负责观感，两者解耦后几何
切换可以在测试可断言的同步语义下仍然播放形变动画。

* **入场 / 出场（Appear / Disappear）**：首次上屏与程序退出时，卡片以
  「整体缩放（``0.92 ↔ 1.0``）+ 透明度（``0 ↔ 1``）」的非线性缓动淡入淡出，
  不再硬切入 / 硬消失；退出时若面板展开先收回圆形再淡出（避免内容与卡片
  错位）。启动 5s / 退出 3s 双预算兜底：超时直接无动画显示或立即关闭，
  绝不因一个小浮窗拖累主程序。
* **位置记忆（Position Memory）**：关闭 / 退出时把**折叠态**左上角与屏幕
  环境指纹（主屏、每屏名称 / 显示器矩形 / 可用区 / DPI）写入 V2 设置
  （``app.floating_pool_position``）；下次启动仅在指纹完全一致时原位恢复，
  显示器、分辨率、任务栏位置或缩放发生变化时一律回默认位置。
* **圆形入口（折叠态）**：卡片是正方形，圆角半径恒等于高度的一半 → 完美
  圆形；悬停时描边泛出主题色微光并轻微放大，配合计数徽标显示池内条目数。
* **就近边缘锚定（Edge Anchoring）**：展开、收拢、拖入拉伸三类形态变化
  都先按「浮窗距工作区哪侧更近」重新选定固定边（水平、垂直各自独立判定；
  两侧相等时回退右 + 上），固定边不动、内容向屏幕内侧生长，使展开的面板
  与胶囊始终完整落在屏幕内；收拢也按当前位置重算，圆形总是缩到当前更
  贴近的那一侧，且形变方向与几何落点同源（无位置跳变）。
* **拖入胶囊（Drag-over）**：外部 URL 拖入后窗口横向拉伸（固定边不动、向
  屏幕内侧生长）成胶囊，卡片圆角仍是高度的一半，因此形变永远是「圆 → 胶囊」的
  连续过渡；提示文案随拉伸进度淡入。
* **接收确认（Drop Success）**：接收成功后卡片做一次「下压 → 回到终值」的
  单调缩放确认（``1.00 → 0.955 → 1.00``），全程不越过 ``PULSE_SCALE_MAX``，
  不存在任何弹性回弹 / 震荡；折叠态同时启动展开形变，两者同步起止。
* **展开面板（Click-to-Expand）**：点击圆形入口后，卡片从锚定角的圆形
  向外扩散成圆角矩形（``morphProgress`` 0→1），内容容器同步 mask 到卡片
  区域，实现「逐步揭示」；收拢时反向播放，动画结束才落定窗口尺寸（圆形
  恰好落在原位，几何跳变不可见）。形变收敛到终值即结束，**不叠加任何
  缩放回弹**。

所有样式切换动画共用同一份动画规格（:data:`STYLE_ANIM_DURATION_MS` /
:data:`STYLE_ANIM_EASING`）：时长与非线性缓动曲线完全一致，播放速率统一
保持 Qt 默认的 1.0，多属性同场切换（如入场 / 出场 / 接收确认）严格同步
启动、同步结束；``OutCubic`` 在 ``[0, 1]`` 上单调，且各 Property
setter 统一钳制在预设上下界内，因此任何过渡都不会越过起止值产生回弹。

所有动画都是 ``QPropertyAnimation`` 驱动本类的 Qt Property（``morphProgress``
/ ``dragProgress`` / ``hoverProgress`` / ``pulseScale`` / ``fadeProgress``），
帧内只做绘制与一次 ``setFixedSize``，不阻塞事件循环。

本模块实现窗口骨架（折叠 / 展开两态、主题化圆角自绘背景与拖动定位）、
外部 URL 拖入链路（``dragEnterEvent`` / ``dragMoveEvent`` /
``dragLeaveEvent`` / ``dropEvent`` → ``StagingPoolService.build_file_info``
→ ``add_file_requested`` 信号）、展开内容列表（``set_items`` 防抖重建条目行、
计数标签、空态提示、``StyledScrollArea`` 滚动）、折叠态「点击本体展开 /
拖动移动」的手势仲裁，以及条目行「拖出复制」手势（超阈值启动 ``QDrag``，
携带 ``QUrl.fromLocalFile`` 与自定义判别格式 ``application/x-spk-floating-drag``；
exec 返回后经 :meth:`FloatingPoolWindow._on_drag_finished` 判定落点，
外部落点发 ``remove_file_requested``，自窗 / 宿主窗口及其 owned 对话框落点
视为取消）。拖动松手后（``moveEvent`` 静默 ``SETTLE_DELAY_MS`` 启发式）会先
把超出屏幕的窗口完整夹回可用区、再按 ``SNAP_THRESHOLD`` 对四边贴边吸附，位移
统一经 :meth:`FloatingPoolWindow._animate_move` 的统一缓出规格完成（可用
``set_snap_enabled`` 关闭吸附，关闭后仍夹回）。配套测试见
``tests/unit/ui/test_floating_pool_window.py``。

Module constants:
    COLLAPSED_SIZE: 折叠态窗口尺寸（正方形 → 绘制出的卡片为完美圆形）。
    DRAG_HOVER_SIZE: 拖入悬停态窗口尺寸（横向拉伸后的胶囊）。
    EXPANDED_SIZE: 展开态固定尺寸（高度会按屏幕可用高度钳制）。
    EXPANDED_HEIGHT_RATIO: 展开态高度占屏幕可用高度的比例上限。
    TITLE_BAR_HEIGHT: 展开态标题栏条带高度（拖动热点区）。
    INITIAL_INSET: 初始定位相对屏幕右上角的内缩距离（px）。
    SNAP_THRESHOLD: 松手后外边缘距屏幕可用区对应边 ≤ 该值时吸附（px）。
    SETTLE_DELAY_MS: 系统移动循环结束的静默判定窗口（ms，无移动后触发吸附）。
    STYLE_ANIM_DURATION_MS: 全部样式切换动画的统一时长（ms）。
    STYLE_ANIM_EASING: 全部样式切换动画的统一非线性缓动（单调、无越界）。
    PULSE_SCALE_MIN / PULSE_SCALE_MAX: 卡片缩放的预设上下界（任何动画都不得越界）。
    PRESS_SCALE: 折叠态按下的压缩倍率（位于缩放预设界内）。
    ENTRANCE_SCALE_FROM / EXIT_SCALE_TO: 入场起始 / 出场终止绘制缩放。
    ENTRANCE_BUDGET_MS: 启动兜底预算（自构造起超时则直接显示，不播动画）。
    EXIT_BUDGET_MS: 退出兜底预算（超时直接关闭，绝不拖累主程序退出）。
    DRAG_HINT_TEXT: 拖入悬停态主提示文案。
    EMPTY_HINT_TEXT: 展开态空池引导文案。
    COUNT_LABEL_FORMAT: 展开态计数标签格式（``存储池 (N)``）。
    FLOATING_DRAG_MIME: 条目拖出时携带的自定义判别 MIME 格式。
"""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
import sys
from typing import Any, Callable, Optional, Sequence

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QEventLoop,
    QMimeData,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPointF,
    Property,
    QPropertyAnimation,
    QRect,
    QRectF,
    QSize,
    Qt,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QBrush,
    QCloseEvent,
    QContextMenuEvent,
    QCursor,
    QDrag,
    QDragEnterEvent,
    QDragLeaveEvent,
    QDragMoveEvent,
    QDropEvent,
    QFont,
    QFontMetrics,
    QImage,
    QLinearGradient,
    QMouseEvent,
    QMoveEvent,
    QPaintEvent,
    QPainter,
    QPainterPath,
    QPen,
    QPixmap,
    QRegion,
    QResizeEvent,
    QScreen,
    QShowEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLayout,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from components.styled_badge import StyledBadge
from components.styled_divider import StyledDivider
from components.styled_icon_button import StyledIconButton
from components.styled_info_card import StyledInfoCard
from components.styled_scroll_area import StyledScrollArea, StyledScrollBar
from sopeek.services.staging_pool_service import StagingPoolService
from sopeek.ui.components.icon_utils import render_svg_icon
from sopeek.ui.components.styled_button import lerp_color
from sopeek.ui.components.styled_context_menu import StyledContextMenu
from sopeek.ui.elevated_drop import ElevatedDropFallbackMixin
from sopeek.ui.layout.file_pool_layout import (
    FilePoolLayout,
    PendingDeleteController,
)
from sopeek.ui.mica.acrylic_backdrop import (
    RoundedAcrylicBackdrop,
    WcaAcrylicBackdrop,
)
from sopeek.ui.mica.winapi import (
    acrylic_environment_diagnostics,
    clear_acrylic_fault,
    is_acrylic_available_for_device,
    is_battery_saver_enabled,
    is_dwm_composition_enabled,
    is_system_transparency_enabled,
    register_acrylic_fault_listener,
    report_acrylic_fault,
    unregister_acrylic_fault_listener,
    window_rect,
)
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.animation_settings import is_animation_enabled
from sopeek.utils.app_logger import debug, info, warning
from sopeek.utils.screen_utils import screen_work_area
from theme import tm

COLLAPSED_SIZE = QSize(64, 64)
"""QSize: 折叠态窗口尺寸（正方形，绘制出的卡片为完美圆形）。"""

DRAG_HOVER_SIZE = QSize(212, 64)
"""QSize: 拖入悬停态窗口尺寸（固定边不动，向屏幕内侧拉伸成胶囊）。"""

EXPANDED_SIZE = QSize(296, 384)
"""QSize: 展开态固定尺寸（宽度固定，高度受屏幕可用高度钳制）。"""

EXPANDED_HEIGHT_RATIO = 0.7
"""float: 展开态高度上限相对屏幕可用高度的比例。"""

TITLE_BAR_HEIGHT = 40
"""int: 展开态标题栏条带高度，命中该区域即触发窗口拖动。"""

INITIAL_INSET = 16
"""int: 初始定位相对屏幕可用区域右上角的内缩距离（px）。"""

SNAP_THRESHOLD = 24
"""int: 拖动松手后外边缘距屏幕可用区对应边 ≤ 该值时触发吸附（px）。"""

SETTLE_DELAY_MS = 150
"""int: 系统移动循环结束的静默判定窗口（ms，无移动事件后触发吸附）。"""

STYLE_ANIM_DURATION_MS = 240
"""int: 通用样式切换动画的基础时长（ms，向后兼容常量）。"""

STYLE_ANIM_EASING = QEasingCurve.OutCubic
"""QEasingCurve.Type: 通用样式切换动画的基础缓动（向后兼容常量）。"""

EXPAND_ANIM_DURATION_MS = 220
"""int: 展开形变动画时长（ms，纯净 OutCubic 平滑展开，无弹性过冲）。"""

COLLAPSE_ANIM_DURATION_MS = 200
"""int: 收拢形变动画时长（ms，利落收束）。"""

DRAG_STRETCH_DURATION_MS = 180
"""int: 拖入胶囊横向拉伸动画时长（ms，无弹性过冲）。"""

SNAP_ANIM_DURATION_MS = 220
"""int: 边缘贴边吸附归位动画时长（ms，仅松手后触发）。"""

ITEM_ENTER_DURATION_MS = 100
"""int: 条目加入列表时的滑入淡入动画时长（ms，对齐 FilePoolLayout）。"""

ITEM_EXIT_DURATION_MS = 100
"""int: 条目移出列表时的滑出淡出 / 占位折叠动画时长（ms，对齐 FilePoolLayout）。"""

_CARD_MOTION_MIN_SLIDE = 28
_CARD_MOTION_MAX_SLIDE = 96
_CARD_MOTION_SLIDE_RATIO = 0.18

PRESS_ANIM_DURATION_MS = 90
"""int: 按下压缩动画时长（ms）。"""

PULSE_SCALE_MIN = 0.92
"""float: 卡片缩放的预设下界（入场起始缩放同值，任何动画都不得低于它）。"""

PULSE_SCALE_MAX = 1.0
"""float: 卡片缩放的预设上界（禁止超过 1.0 的弹性放大过冲）。"""

PRESS_SCALE = 0.955
"""float: 折叠态按下的压缩倍率（位于 :data:`PULSE_SCALE_MIN` 与上界之间）。"""

ENTRANCE_SCALE_FROM = 0.92
"""float: 入场起始绘制缩放（终态为 1.0）。"""

EXIT_SCALE_TO = 0.92
"""float: 出场终止绘制缩放。"""

ENTRANCE_BUDGET_MS = 5000
"""int: 启动兜底预算——自浮窗构造起超过该时长仍未走完入场，直接无动画显示。"""

EXIT_BUDGET_MS = 3000
"""int: 退出兜底预算——出场动画超时仍未结束，直接关闭（绝不拖累主程序退出）。"""

COLLAPSED_PLACEHOLDER = "拖入文件"
"""str: 折叠态占位文案（保留常量用于兼容，现由自绘图标替代显示）。"""

DRAG_HINT_TEXT = "拖拽文件到此处"
"""str: 拖入悬停态的主提示文案。"""

DRAG_HINT_SUB_TEXT = "松开即加入存储池"
"""str: 拖入悬停态的辅助提示文案。"""

EMPTY_HINT_TEXT = "拖入文件到浮窗加入存储池"
"""str: 展开态空池时显示的引导文案。"""

EMPTY_HINT_SUB_TEXT = "支持拖入多个文件或文件夹"
"""str: 展开态空池时的辅助说明。"""

COUNT_LABEL_FORMAT = "存储池 ({count})"
"""str: 展开态标题栏计数标签格式。"""

FLOATING_DRAG_MIME = "application/x-spk-floating-drag"
"""str: 条目拖出时随 ``QUrl`` 一并携带的自定义判别 MIME 格式。

主池 ``dropEvent`` 据此识别「浮窗条目拖回」并忽略，避免被当作外部拖入重复入池。
"""

_ROW_HEIGHT = 56
"""int: 展开态单个条目行的固定高度（px，48 图标 + 上下各 4 边距）。"""

_TITLE_ROW_HEIGHT = 32
"""int: 展开态标题行高度（px）。"""

_TITLE_DOT_SPACE = 14
"""int: 标题标签左侧留给强调色圆点的内边距（px）。"""

_ROW_RADIUS = 8
"""int: 条目行卡片的圆角半径。"""

_CARD_MARGIN = 6
"""int: 卡片相对窗口边界的留白（px），为柔和过冲阻尼与降级投影预留安全边距。"""

_PANEL_RADIUS = 12
"""int: 展开面板卡片的圆角半径（WinUI 3 浮层标准 12px，与 8px 条目行构成同心圆角）。"""

_SCROLL_BAR_WIDTH = 4
"""int: 竖向滚动条滑块常态宽度（px，命中宽度由 ``sizeHint()`` 的 8px 提供）。"""

_SCROLL_BAR_HOVER_WIDTH = 6
"""int: 竖向滚动条滑块悬停 / 拖动时的宽度（px）。"""

_FONT_CACHE: dict = {}
"""dict: ``(像素尺寸, 字重)`` → ``QFont`` 缓存（绘制路径避免逐帧构造）。"""

_POSITION_KEY = "app.floating_pool_position"
"""str: V2 设置里保存浮窗位置与环境指纹的点号键。

值形如 ``{"x": int, "y": int, "env": [主屏名, [[屏幕名, 显示器矩形, 可用区,
DPI], ...]]}``。只存**折叠态（圆形）左上角**，并在屏幕环境指纹不一致时
直接忽略（回默认位置），避免跨分辨率 / DPI / 任务栏布局错位。
"""


def _screen_env_signature() -> list:
    """返回屏幕环境指纹（影响坐标映射的一切因素）。

    包含：主屏名、每块屏幕的名称 / 显示器矩形 / 真实可用区（已扣除任务栏）
    与设备像素比，按屏幕名排序（屏顺序不稳定）。任一项变化（插拔显示器、
    改分辨率、移任务栏、改缩放）都会使上次保存的位置失效。

    Returns:
        list: 可直接 JSON 序列化的指纹（主屏名 + 屏条目列表）。
    """
    app = QApplication.instance()
    if app is None:
        return ["", []]
    primary = app.primaryScreen()
    entries: list = []
    for screen in app.screens():
        geometry = screen.geometry()
        work = screen_work_area(screen)
        entries.append(
            [
                str(screen.name()),
                geometry.x(),
                geometry.y(),
                geometry.width(),
                geometry.height(),
                work.x(),
                work.y(),
                work.width(),
                work.height(),
                round(float(screen.devicePixelRatio()), 3),
            ]
        )
    entries.sort()
    return [primary.name() if primary is not None else "", entries]


def _position_settings() -> Any:
    """返回用于读写位置的 V2 设置管理器。

    优先复用应用级实例（``app.settings_manager``，启动时已加载）；无则新建
    （``save()`` 只合并脏键，多实例并发写盘不会丢其它写入方的新值）。

    Returns:
        SettingsManagerV2: V2 设置管理器实例。
    """
    app = QApplication.instance()
    manager = getattr(app, "settings_manager", None) if app is not None else None
    if manager is not None:
        return manager
    from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2

    return SettingsManagerV2()


def _load_persisted_position() -> Optional[dict]:
    """读取上次退出时保存的浮窗位置（失败一律当作无记录）。

    Returns:
        dict | None: ``{"x", "y", "env"}``；无记录 / 读取失败为 None。
    """
    try:
        value = _position_settings().get(_POSITION_KEY, None)
    except Exception as exc:  # noqa: BLE001 - 位置恢复失败不得阻断建窗
        debug(f"[floating_pool] 读取保存位置失败：{exc}")
        return None
    return value if isinstance(value, dict) else None


def _save_persisted_position(payload: dict) -> None:
    """把浮窗位置与环境指纹写入 V2 设置并立即落盘。

    Args:
        payload: ``{"x", "y", "env"}``（必须可 JSON 序列化）。
    """
    try:
        manager = _position_settings()
        manager.set(_POSITION_KEY, payload)
        manager.save()
    except Exception as exc:  # noqa: BLE001 - 退出路径不得因持久化抛错
        warning(f"[floating_pool] 保存位置失败：{exc}")


_WM_WINDOWPOSCHANGING = 0x0046
_WM_WINDOWPOSCHANGED = 0x0047
_WM_MOVING = 0x0216
_WM_POWERBROADCAST = 0x0218
_WM_ENTERSIZEMOVE = 0x0231
_WM_EXITSIZEMOVE = 0x0232
_WM_DWMCOMPOSITIONCHANGED = 0x031E
_SWP_NOSIZE = 0x0001
_SWP_NOMOVE = 0x0002
_SWP_NOZORDER = 0x0004


class _WINDOWPOS(ctypes.Structure):
    """Win32 ``WINDOWPOS`` 结构，用于在原生消息回调中零延迟读取窗口目标位置。"""

    _fields_ = [
        ("hwnd", wintypes.HWND),
        ("hwndInsertAfter", wintypes.HWND),
        ("x", ctypes.c_int),
        ("y", ctypes.c_int),
        ("cx", ctypes.c_int),
        ("cy", ctypes.c_int),
        ("flags", ctypes.c_uint),
    ]


def _ui_font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """返回按像素尺寸缓存的界面字体。

    Args:
        pixel_size: 字号（逻辑像素，随 DPI 自动缩放）。
        weight: 字重枚举。

    Returns:
        QFont: 共享字体对象（调用方不得修改）。
    """
    key = (int(pixel_size), int(weight))
    font = _FONT_CACHE.get(key)
    if font is None:
        font = QFont(QApplication.font())
        font.setPixelSize(int(pixel_size))
        font.setWeight(weight)
        _FONT_CACHE[key] = font
    return font


class FloatingPoolWindow(ElevatedDropFallbackMixin, QWidget):
    """全局存储池浮窗窗口本体（无父顶层 Tool 置顶窗口）。

    折叠态是一个圆形拖放入口，拖入时横向拉伸为胶囊，展开态是固定尺寸的
    存储池面板。窗口本体只负责窗口标志 / 属性、两态几何切换、主题化卡片
    自绘、动效编排、拖动定位与展开态内容列表渲染；池数据拖入 / 拖出由信号
    桥接到主池。

    Attributes:
        add_file_requested: 拖入有效文件 / 目录后发射，携带
            ``StagingPoolService.build_file_info`` 产出的文件信息字典。
        remove_file_requested: 条目拖出面板且落点为外部（非本应用窗口）时
            发射，负载为被拖出文件的路径字符串（由主窗口接线到主池移除）。
        _expanded: 当前是否处于展开态（状态语义，立即翻转）。
        _visual_expanded: 绘制语义上的展开态（收拢动画期间仍为 True）。
        _morph: 圆形 ↔ 面板的形变进度（0 = 圆形，1 = 面板）。
        _anchor_right: 展开 / 拉伸是否以右缘为固定边（False = 左缘固定）
        _anchor_bottom: 展开是否以下缘为固定边（False = 上缘固定）
        _drag_progress: 拖入胶囊的拉伸进度（0 = 圆形，1 = 胶囊）。
        _hover_progress: 悬停微光进度（0–1）。
        _pulse: 绘制缩放倍率（按压 / 入场出场，恒在预设缩放界内，静止时为 1.0）。
        _fade: 整体绘制不透明度（入场 / 出场淡入淡出系数，静止时为 1.0）。
        _entrance_done: 入场是否已结束（含跳过）。
        _entrance_expired: 启动预算（5s）是否已耗尽（耗尽后一律不播入场）。
        _exit_requested: 是否已请求带出场动画关闭。
        _exit_finished: 出场流程是否已彻底结束（幂等门）。
        _exit_waiters: 关闭后要执行的回调（如 ``deleteLater``）。
        _exit_guard: 退出兜底定时器（``EXIT_BUDGET_MS`` 超时直接关闭）。
        _count: 池内条目数（折叠态计数徽标）。
        _panel_warmed: 展开内容是否已做过一次离屏预热渲染（仅首次展开需要）。
        _content: 展开态内容容器（可见性跟随 ``_expanded``）。
        _count_label: 标题栏计数标签（文本 ``存储池 (N)``）。
        _collapse_button: 标题栏折叠按钮（短横线图标，点击收回为折叠态小圆形）。
        _scroll_area: 条目列表滚动区（``StyledScrollArea``）。
        _rows_container: 滚动区内容容器。
        _rows_layout: 条目行垂直布局（含空态提示与尾部弹簧）。
        _rows: 当前条目行 widget 列表（``_PoolItemRow``）。
        _empty_hint: 空池引导控件（仅零条目时可见）。
        _debounce_timer: 单次防抖定时器，合并同轮 ``set_items`` 调用。
        _drag_active: 拖出手势是否进行中（防抖回调据此互斥）。
        _pending_items: 待重建的条目列表；``None`` 表示"从未收到更新"或
            "本轮重建已消费"。
        _press_pos: 折叠态左键按下的起点；``None`` 表示无待决的点击手势。
        _drag_source_path: 当前拖出手势的源文件路径（拖拽起点记录，
            ``_on_drag_finished`` 据此发射信号）；非拖拽期间为 ``None``。
        _host_window: 宿主主窗口引用（主窗口构建浮窗后赋值）。
        _snap_enabled: 是否启用贴边吸附（``set_snap_enabled`` 切换）。
        _settle_timer: 单次静默定时器，系统移动结束后触发夹回 / 吸附。
        _move_anim: 在途的 ``QPropertyAnimation``（``pos`` 属性）；无则 None。
        _geometry_anim_active: 拉伸形变引起的程序化位移期间为 True
            （``moveEvent`` 据此不再重启静默定时器）。
        _collapse_pending: 收拢动画在途（窗口几何尚未落定）为 True。
        _internal_moving: 程序化移动（动画 / 初始化）期间为 True，抑制静默定时器。
        _theme_conn: ``tm.theme_changed`` 的连接对象（销毁时断开用）。
        _drag_move_logged: 本次外部拖拽是否已记录过 ``dragMoveEvent``
            （日志去重：每次拖拽只记录一次，纯日志状态，不影响控制流）。
    """

    add_file_requested = Signal(dict)
    """Signal(dict): 拖入并成功构建文件信息时发射，负载为文件信息字典。"""

    remove_file_requested = Signal(str)
    """Signal(str): 条目拖出且落点为外部时发射，负载为源文件路径。"""

    hide_for_session_requested = Signal()
    """Signal(): 用户选择「本次启动期间隐藏」时发射。

    只改宿主的**内存**意图（本会话不再重建），不写入设置：下次启动仍按用户
    设置正常加载浮窗。
    """

    # ── 动画驱动的 Qt Property ───────────────────────────────────

    def _get_morph(self) -> float:
        """返回圆形 ↔ 面板形变进度。

        Returns:
            float: 0（圆形）到 1（完整面板）。
        """
        return self._morph

    def _set_morph(self, value: float) -> None:
        """写入形变进度（同步内容裁剪、原生亚克力圆角区域并请求重绘）。

        Args:
            value: 目标进度（严格钳制到 ``0.0..1.0``，无弹性过冲）。
        """
        value = max(0.0, min(1.0, float(value)))
        if value == self._morph:
            return
        self._morph = value
        self._sync_content_mask()
        self._sync_window_region()
        self.update()

    morphProgress = Property(float, _get_morph, _set_morph)
    """float: 圆形 → 展开面板的形变进度（``QPropertyAnimation`` 驱动）。"""

    def _get_drag_progress(self) -> float:
        """返回拖入胶囊的拉伸进度。

        Returns:
            float: 0（圆形）到 1（完整胶囊）。
        """
        return self._drag_progress

    def _set_drag_progress(self, value: float) -> None:
        """写入拉伸进度（同步窗口宽度、圆角区域并请求重绘）。

        Args:
            value: 目标进度（严格钳制到 ``0.0..1.0``，无弹性过冲）。
        """
        value = max(0.0, min(1.0, float(value)))
        if value == self._drag_progress:
            return
        self._drag_progress = value
        if not self._expanded and not self._collapse_pending:
            self._apply_collapsed_geometry()
        self._sync_window_region()
        self.update()

    dragProgress = Property(float, _get_drag_progress, _set_drag_progress)
    """float: 拖入胶囊的横向拉伸进度（``QPropertyAnimation`` 驱动）。"""

    def _get_hover_progress(self) -> float:
        """返回悬停微光进度。

        Returns:
            float: 0（未悬停）到 1（完全悬停）。
        """
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        """写入悬停进度并请求重绘。

        Args:
            value: 目标进度（越界自动钳制到 0–1）。
        """
        value = max(0.0, min(1.0, float(value)))
        if value == self._hover_progress:
            return
        self._hover_progress = value
        self.update()

    hoverProgress = Property(float, _get_hover_progress, _set_hover_progress)
    """float: 悬停微光进度（``QPropertyAnimation`` 驱动）。"""

    def _get_pulse(self) -> float:
        """返回绘制缩放倍率。

        Returns:
            float: 静止 1.0；按压 < 1，且恒不超过 1.0。
        """
        return self._pulse

    def _set_pulse(self, value: float) -> None:
        """写入绘制缩放倍率并同步原生圆角区域后请求重绘。

        Args:
            value: 缩放倍率（钳制到 ``PULSE_SCALE_MIN..PULSE_SCALE_MAX``）。
        """
        value = max(PULSE_SCALE_MIN, min(PULSE_SCALE_MAX, float(value)))
        if value == self._pulse:
            return
        self._pulse = value
        self._sync_window_region()
        self.update()

    pulseScale = Property(float, _get_pulse, _set_pulse)
    """float: 卡片绘制缩放倍率（按压 / 入场出场，恒在预设缩放界内）。"""

    def _get_fade(self) -> float:
        """返回整体绘制不透明度（入场 / 出场淡入淡出系数）。

        Returns:
            float: 1.0 = 完全可见；0.0 = 完全透明。
        """
        return self._fade

    def _set_fade(self, value: float) -> None:
        """写入绘制不透明度并同步底层亚克力透明度后请求重绘。

        前景走自绘 ``_set_paint_opacity``，底层矢量圆角亚克力走 GPU 硬件
        ``IVisual::put_Opacity``，两者逐帧同步淡入淡出，无残影穿帮。

        Args:
            value: 目标不透明度（越界自动钳制到 0–1）。
        """
        value = max(0.0, min(1.0, float(value)))
        if value == self._fade:
            return
        self._fade = value
        self._sync_window_region()
        self.update()

    fadeProgress = Property(float, _get_fade, _set_fade)
    """float: 整体绘制不透明度（入场 / 出场动画驱动）。"""

    def _set_paint_opacity(self, painter: QPainter, alpha: float) -> None:
        """把内部元素的不透明度乘以淡入淡出系数后写入绘制器。

        所有带淡入的绘制环节必须经此入口：直接 ``painter.setOpacity`` 会
        把入场 / 出场的基础透明度覆盖掉。

        Args:
            painter: 绘制器。
            alpha: 该元素自身的相对不透明度（0–1）。
        """
        painter.setOpacity(max(0.0, min(1.0, alpha)) * self._fade)


    def __init__(self) -> None:
        """构造浮窗：设置窗口标志 / 属性、构建展开内容、进入折叠态并定位。"""
        super().__init__(
            None,
            Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint,
        )
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAcceptDrops(True)
        self.setMouseTracking(True)

        # 状态位（延后预声明：None 区分"从未收到更新"（防抖）/"无宿主窗口"）。
        self._expanded = False
        self._visual_expanded = False
        self._collapse_pending = False
        self._drag_active = False
        # 外部拖入日志去重（dragMoveEvent 每次拖拽仅记录一次；纯日志状态）。
        self._drag_move_logged = False
        self._shown_diag_logged = False
        self._pending_items: Optional[list] = None
        self._host_window: Optional[QWidget] = None
        self._press_pos: Optional[QPoint] = None
        self._drag_source_path: Optional[str] = None

        # 贴边吸附 / 惯性位移动画状态。
        self._snap_enabled = True
        self._internal_moving = False
        self._in_system_move = False
        self._suppress_region_sync = False
        self._blank_paint = False
        self._geometry_anim_active = False
        self._move_anim: Optional[QPropertyAnimation] = None
        # 条目进/出动画句柄（保持引用避免被 GC 提前回收）
        self._row_anims: list[QAbstractAnimation] = []
        self._exiting_rows: list[QWidget] = []
        self._row_collapse_anims: dict[str, QParallelAnimationGroup] = {}
        self._local_removing_paths: set[str] = set()

        # 展开 / 拉伸方向的固定边（True = 以右 / 下缘为固定边）：形态变化前
        # 由 _update_anchor 按「距工作区哪侧更近」重算，绘制与几何共用同一
        # 组值，保证形变朝固定边的对角方向生长。默认右 + 上（历史行为）。
        self._anchor_right = True
        self._anchor_bottom = False

        # 动效进度（绘制输入）。
        self._morph = 1.0 if self._expanded else 0.0
        self._drag_progress = 0.0
        self._hover_progress = 0.0
        self._pulse = 1.0
        self._fade = 1.0
        self._count = 0
        self._shown_once = False
        # 展开内容首次上屏的预热门（首次展开前离屏渲染一次，见 _warm_panel_render）。
        self._panel_warmed = False

        # 入场 / 出场（整体缩放 + 透明度）状态与预算兜底。
        self._entrance_done = False
        self._entrance_expired = False
        self._exit_requested = False
        self._exit_finished = False
        self._exit_waiters: list[Callable[[], None]] = []
        self._exit_guard: Optional[QTimer] = None

        # 分离全屏宿主协同状态：存在活跃分离全屏窗口时，浮窗暂退至非置顶并
        # 叠在全屏宿主下方，避免覆盖全屏预览画面；退出全部全屏后自动恢复置顶。
        self._under_fullscreen = False
        self._fullscreen_host_ref: Optional[QWidget] = None

        # 原生 Windows.UI.Composition 矢量圆角亚克力底层伴生层。
        self._acrylic_active = False
        self._acrylic_backend = "none"  # "composition" | "wca_backdrop" | "none"
        self._acrylic_backdrop: Optional[object] = None
        self._acrylic_fault_callback = self._on_device_acrylic_fault
        register_acrylic_fault_listener(self._acrylic_fault_callback)
        self.destroyed.connect(
            lambda *_: unregister_acrylic_fault_listener(self._acrylic_fault_callback)
        )

        # 动画句柄（每次启动前先停旧的，避免叠加）。
        self._morph_anim: Optional[QPropertyAnimation] = None
        self._drag_anim: Optional[QPropertyAnimation] = None
        self._hover_anim: Optional[QPropertyAnimation] = None
        self._pulse_anim: Optional[QPropertyAnimation] = None
        self._entrance_anim: Optional[QParallelAnimationGroup] = None
        self._exit_anim: Optional[QParallelAnimationGroup] = None

        self._build_content()

        # 右键待删除二次确认控制器（直接复用文件池状态机与视觉）
        self._pending_delete = PendingDeleteController(
            self,
            card_getter=self._get_row_by_path,
            is_removing=lambda p: any(r.path == p for r in self._exiting_rows),
            on_confirm_remove=self._remove_item_with_undo,
            subscription_prefix="floating_pool.pending_delete",
        )

        # 持久单次防抖定时器：合并同轮多次 set_items，超时重建条目行。
        self._debounce_timer = QTimer(self)
        self._debounce_timer.setSingleShot(True)
        self._debounce_timer.timeout.connect(self._rebuild_list)

        # 单次静默定时器：系统移动循环结束后（无移动事件 SETTLE_DELAY_MS）触发
        # 夹回 / 吸附。程序化移动（初始化 / 动画）期间经 _internal_moving 抑制。
        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.timeout.connect(self._settle_and_snap)

        # 缩略图右下角文件类型角标显示开关（与文件选择器/主储存池共享外观设置）
        self._show_thumbnail_type_badge: bool = True

        # 监听分层缩略图就绪信号，与主池/选择器共享 FileIconManager 更新。
        try:
            from sopeek.services.file_icon_manager import FileIconManager

            FileIconManager().thumbnail_loaded.connect(self._on_thumbnail_loaded)
        except Exception as exc:  # noqa: BLE001
            debug(f"浮窗连接缩略图就绪信号失败：{exc}")

        # 启动兜底：自构造起 ENTRANCE_BUDGET_MS 内入场还没走完 → 直接无动画显示，
        # 避免浮窗动画拖累启动（见 _on_entrance_budget_exceeded）。
        self._entrance_guard = QTimer(self)
        self._entrance_guard.setSingleShot(True)
        self._entrance_guard.timeout.connect(self._on_entrance_budget_exceeded)
        self._entrance_guard.start(ENTRANCE_BUDGET_MS)

        self._internal_moving = True
        self._apply_state_geometry()
        # 位置记忆：环境指纹一致 → 用上次退出的位置；否则回默认（右上角）。
        if not self._restore_saved_position():
            self.move(self._compute_initial_position(self.size()))
        self._internal_moving = False

        # 主题切换实时重绘 + 条目行图标重建（明暗/强调色均需刷新）；
        # 连接对象存引用，供生命周期断开。
        self._theme_conn = tm.theme_changed.connect(self._on_theme_refresh)
        self._colors_conn = tm.colors_updated.connect(self._on_theme_refresh)

    # ── 展开内容构建 ────────────────────────────────────────────

    def _build_content(self) -> None:
        """构建展开态内容：WinUI 3 标题行（标题 + StyledBadge 计数 + 折叠按钮）+ StyledDivider + 滚动列表 + 空态。

        内容容器 ``self._content`` 覆盖整个窗口，可见性跟随展开态（折叠态
        隐藏以保证圆形入口自绘干净）。标题栏条带严格位于顶部
        ``TITLE_BAR_HEIGHT`` 像素内，保证 ``_is_drag_region`` 判定准确；
        ``_CARD_MARGIN`` 的卡片留白折算进布局边距，使内容不压住圆角描边。
        """
        self._content = QWidget(self)
        self._content.setAttribute(Qt.WA_TranslucentBackground)

        root_layout = QVBoxLayout(self._content)
        root_layout.setContentsMargins(
            _CARD_MARGIN + 10,
            _CARD_MARGIN + 5,
            _CARD_MARGIN + 10,
            _CARD_MARGIN + 8,
        )
        root_layout.setSpacing(0)

        # 标题行：标题标签 + StyledBadge 计数（鼠标透传）+ StyledIconButton 折叠按钮
        title_row = QWidget(self._content)
        title_row.setFixedHeight(_TITLE_ROW_HEIGHT)
        title_layout = QHBoxLayout(title_row)
        title_layout.setContentsMargins(0, 0, 0, 0)
        title_layout.setSpacing(6)

        self._count_label = QLabel("存储池", title_row)
        self._count_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._count_label.setFont(_ui_font(12, QFont.Weight.DemiBold))
        title_layout.addWidget(self._count_label)

        self._count_badge = StyledBadge(
            text="0",
            variant="outline",
            color="default",
            size="sm",
            parent=title_row,
        )
        self._count_badge.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        title_layout.addWidget(self._count_badge)

        title_layout.addStretch(1)

        # 折叠按钮用「短横线」（最小化语义）：点击后面板收回为折叠态的小圆形
        # 浮窗，不与展开方向的 chevron 混淆（chevron 会暗示“继续展开”）。
        self._collapse_button = StyledIconButton(
            "minus",
            size="sm",
            shape="circle",
            variant="ghost",
            tooltip="折叠",
            parent=title_row,
        )
        self._collapse_button.clicked.connect(
            lambda: self.set_expanded(False)
        )
        title_layout.addWidget(self._collapse_button)

        root_layout.addWidget(title_row)

        # 复用 StyledDivider 作为标题栏与条目区的 WinUI 3 水平分隔线
        self._title_divider = StyledDivider(
            orientation="horizontal",
            parent=self._content,
        )
        self._title_divider.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        root_layout.addSpacing(3)
        root_layout.addWidget(self._title_divider)
        root_layout.addSpacing(4)

        # 滚动条目列表：隐藏 QScrollArea 内置滚动条占位列，改用浮动覆盖层
        # ``StyledScrollBar`` 叠加在滚动区顶层（与 FilePoolLayout 同机制），
        # 确保文件卡片左右边距始终严格对称、滚动条不挤占卡片宽度。
        self._scroll_area = StyledScrollArea(self._content)
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.NoFrame)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 只对滚动区自身去底色：无选择器的片段会泄漏到子控件（含滚动条）。
        register_widget_qss(
            self._scroll_area,
            "QScrollArea { background-color: transparent; border: none; }",
        )
        self._scroll_area.viewport().setAutoFillBackground(False)
        root_layout.addWidget(self._scroll_area, 1)

        # 浮动覆盖层滚动条（叠加在滚动区右侧顶层，不参与卡片布局）
        self._overlay_scrollbar = StyledScrollBar(self._content)
        self._overlay_scrollbar.setFixedWidth(max(6, _SCROLL_BAR_WIDTH + 4))
        self._style_vertical_scrollbar()
        area_vbar = self._scroll_area.verticalScrollBar()
        self._overlay_scrollbar.setRange(area_vbar.minimum(), area_vbar.maximum())
        self._overlay_scrollbar.setSingleStep(area_vbar.singleStep())
        self._overlay_scrollbar.setPageStep(area_vbar.pageStep())
        area_vbar.rangeChanged.connect(self._sync_overlay_scrollbar_range)
        self._overlay_scrollbar.valueChanged.connect(area_vbar.setValue)
        area_vbar.valueChanged.connect(self._overlay_scrollbar.setValue)
        StyledScrollArea.bind_scrollbar(self._scroll_area, self._overlay_scrollbar)
        self._overlay_scrollbar.raise_()

        self._rows_container = QWidget()
        self._rows_container.setAttribute(Qt.WA_TranslucentBackground)
        register_widget_qss(
            self._rows_container, "background-color: transparent;"
        )
        self._rows_layout = QVBoxLayout(self._rows_container)
        self._rows_layout.setContentsMargins(4, 4, 4, 4)
        self._rows_layout.setSpacing(6)
        # widgetResizable 的 QScrollArea 依据容器 minimumSize 计算纵向滚动范围；
        # 水平方向由视口宽度驱动，让卡片始终精确填满可用宽度、绝不被裁切。
        self._rows_layout.setSizeConstraint(QLayout.SetMinimumSize)

        # 空态：自绘图标 + 主 / 辅助文案（布局常驻，垂直弹性伸缩以居中）
        self._empty_hint = _EmptyState(self._rows_container)
        self._empty_hint.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._empty_hint.setSizePolicy(
            QSizePolicy.Preferred, QSizePolicy.Expanding
        )
        self._rows_layout.addWidget(self._empty_hint, 1)
        self._rows_layout.addStretch(1)
        self._scroll_area.setWidget(self._rows_container)

        self._rows: list[_PoolItemRow] = []

        # 底部撤回横幅控制器（直接复用文件池 ToastHost 规格）
        self._undo_banner_host = FilePoolLayout.create_undo_banner_host(
            self._content,
            margin_x=_CARD_MARGIN + 10,
            margin_bottom=_CARD_MARGIN + 10,
            gap=6,
        )
        self._undo_banner_host.reposition()

        self._content.setGeometry(self.rect())
        self._content.setVisible(self._expanded)
        self._update_overlay_scrollbar_geometry()
        self._apply_label_styles()

    def _style_vertical_scrollbar(self) -> None:
        """校准浮动覆盖层 ``StyledScrollBar`` 的视觉度量（与主界面浮动滚动条同口径）。

        滚动条命中宽度来自 ``setFixedWidth``（8px）；滑块本体 4px（悬停 /
        拖动时 6px）、2px 贴边内缩 —— 与 ``FilePoolLayout`` 保持一致。
        """
        bar = getattr(self, "_overlay_scrollbar", None)
        if bar is None:
            return
        configure = getattr(bar, "configure", None)
        if callable(configure):
            configure(
                normal_width=_SCROLL_BAR_WIDTH,
                hover_width=_SCROLL_BAR_HOVER_WIDTH,
                padding=2,
            )

    def _sync_overlay_scrollbar_range(self, min_val: int, max_val: int) -> None:
        """同步浮动覆盖层滚动条的范围与步长，并更新其顶层几何。"""
        bar = getattr(self, "_overlay_scrollbar", None)
        if bar is None:
            return
        area_vbar = self._scroll_area.verticalScrollBar()
        bar.setRange(min_val, max_val)
        bar.setSingleStep(area_vbar.singleStep())
        bar.setPageStep(area_vbar.pageStep())
        self._update_overlay_scrollbar_geometry()

    def _update_overlay_scrollbar_geometry(self) -> None:
        """把浮动覆盖层滚动条贴齐滚动区右侧顶层，不挤占文件卡片宽度。"""
        bar = getattr(self, "_overlay_scrollbar", None)
        area = getattr(self, "_scroll_area", None)
        content = getattr(self, "_content", None)
        if bar is None or area is None or content is None:
            return
        geo = area.geometry()
        if geo.width() <= 0 or geo.height() <= 0:
            return
        scrollbar_pad = 6
        scrollbar_w = bar.width()
        scrollbar_x = content.width() - _CARD_MARGIN - 2 - scrollbar_w
        scrollbar_y = geo.y() + scrollbar_pad
        scrollbar_h = max(0, geo.height() - 2 * scrollbar_pad)
        bar.setGeometry(scrollbar_x, scrollbar_y, scrollbar_w, scrollbar_h)
        bar.raise_()

    def _apply_label_styles(self) -> None:
        """按当前主题重注册标题标签样式（强调色圆点由 ``paintEvent`` 绘制）。"""
        register_widget_qss(
            self._count_label,
            "background: transparent; border: none;"
            f" padding-left: {_TITLE_DOT_SPACE}px;"
            f" color: {tm.text.name()};"
            " font-size: 12px; font-weight: 600;",
        )

    # ── 两态切换 ────────────────────────────────────────────────

    def set_expanded(self, expanded: bool) -> None:
        """切换折叠 / 展开态（状态立即翻转，形变异步播放）。

        展开：先按当前折叠位置重算**锚定边**（:meth:`_update_anchor`：哪侧更
        贴近工作区边缘就以该侧为固定边），再尺寸与位置**同帧原子更新**
        （``setGeometry`` 一次平台调用）——固定边不动，面板向屏幕内侧生长。
        之所以不再分两步（先 ``setFixedSize`` 再位移动画）：卡片始终锚定在
        固定边上，固定边不动就意味着卡片在屏幕上根本不需要位移；分两步
        反而会让窗口先在生长方向多出一个面板宽度（面板被推出屏幕）再滑回。
        整体几何再夹回真实工作区，由 ``morphProgress`` 的展开形变承担全部
        动效。

        展开还有两条**首帧正确性**保障（历史缺陷：首次展开时圆形先闪在面板
        左上角再跳到锚定角，二次展开才正常）：

        * 几何跳变之前先 :meth:`_warm_panel_render` 把展开内容的首次上屏
          工作离屏做完，跳变后的首帧绘制不再背着几十毫秒的重活；
        * 几何跳变之后立刻 ``repaint()`` 同步画出 ``morph == 0`` 的首帧，
          再启动形变——分层窗口在合成器取到新位图前会继续显示旧位图
          （64×64 的圆形被顶在新窗口原点），同步绘制让该窗口期不可见。

        收起：``_expanded`` 立即为 False（对外状态同步可断言），但**几何落定
        推迟到收拢动画结束**——可见窗口先播放面板缩回圆形的形变，再一次性
        把窗口缩到 ``COLLAPSED_SIZE``。收拢前同样按**当前位置**重算锚定边
        （与展开同一套判定：哪侧更近就以该侧为固定边），保证形变方向与几何
        落点同源：圆形恰好落在收拢动画终点，既无位置跳变，也总是落在当前
        更贴近的那一侧。窗口不可见（测试 / 未上屏）时无从观看动画，直接
        同步落定。

        Args:
            expanded: True 进入展开态，False 回到折叠态。
        """
        expanded = bool(expanded)
        if expanded == self._expanded:
            self.update()
            return

        if expanded:
            self._expanded = True
            self._visual_expanded = True
            self._collapse_pending = False
            self._reset_drag_state()
            target_size = self._expanded_size()
            self._update_anchor()
            target = self._anchored_rect(target_size)
            self._stop_move_animation()
            self._settle_timer.stop()
            # 首次展开：先把展开内容的首次上屏工作离屏做完，见 _warm_panel_render。
            self._warm_panel_render(target_size)
            self._stop_animation("_pulse_anim")
            self._pulse = 1.0
            self._morph = 0.0
            content = getattr(self, "_content", None)
            if content is not None:
                content.setVisible(False)
                content.clearMask()
            # 纯 Qt 安全的防左上角闪现切换：
            # 1) 在几何跳变前先同步画一帧全透明前景位图，清掉旧的 64×64 圆球缓存；
            # 2) 单次原子 setGeometry 移至展开几何并锁回固定尺寸（此时 DWM 手里
            #    的前景旧位图全透明，展开左上角绝不会闪现圆球）；
            # 3) 立即恢复前景绘制并同步 repaint 画出锚定角上的 morph=0 圆球，再
            #    对齐底层亚克力并启动展开动画。
            if self.isVisible():
                self._blank_paint = True
                self.repaint()
            self._suppress_region_sync = True
            self._internal_moving = True
            try:
                self.setMinimumSize(0, 0)
                self.setMaximumSize(16777215, 16777215)
                self.setGeometry(target)
                self.setMinimumSize(target_size)
                self.setMaximumSize(target_size)
                if content is not None:
                    content.setGeometry(self.rect())
            finally:
                self._internal_moving = False
                self._suppress_region_sync = False
                self._blank_paint = False
            if self.isVisible():
                self.repaint()
            self._sync_window_region(force=True)
            self._animate_morph(1.0)
            return

        self._expanded = False
        self._pending_delete.cancel()
        # 回收也要按**当前位置**重算固定边（展开 / 收拢同一套判定）：形变
        # 方向与最终几何必须同源，否则圆形会朝旧锚定角缩回、再被几何落定
        # 拉到新一侧，出现可见跳变。
        self._update_anchor()
        if self.isVisible() and self._morph > 0.01:
            # 可见：几何滞后到收拢动画结束再落定（圆形落在动画终点）。
            self._collapse_pending = True
            self._animate_morph(0.0, finished=self._finish_collapse)
            return
        self._finish_collapse()

    def _warm_panel_render(self, target_size: QSize) -> None:
        """首次展开前把展开内容离屏渲染一次（预热，仅一次）。

        展开内容的首次上屏（容器布局、QSS 抛光、条目行 / 空态首绘、图标
        贴图）是几十毫秒级的重活。历史实现把它排在**窗口几何跳变之后**：
        分层窗口（``WA_TranslucentBackground``）在合成器取到新位图之前会继续
        用**旧位图**顶在新窗口原点显示——旧位图是 64×64 的折叠圆形，于是
        圆形先落在面板**左上角**、再跳到锚定角开始扩散，用户感知为「首次
        展开动画的起始角不对 / 先在别的位置闪一下」。二次展开时这些工作早已
        缓存，所以看起来正常。

        这里在几何跳变**之前**、按目标尺寸把内容容器离屏 ``grab()`` 一次：
        布局与首绘全部落在离屏 pixmap 上（内容此刻仍隐藏、且窗口尚未放大，
        屏幕上不会有任何可见变化），跳变后的首帧绘制随即变得廉价。

        Args:
            target_size: 展开态窗口尺寸（内容容器据此布局）。
        """
        if self._panel_warmed:
            return
        self._panel_warmed = True
        content = getattr(self, "_content", None)
        if content is None:
            return
        saved_geometry = content.geometry()
        try:
            content.ensurePolished()
            content.resize(target_size)
            layout = content.layout()
            if layout is not None:
                layout.activate()
            for child in content.findChildren(QWidget):
                child.ensurePolished()
            # 离屏渲染一次：把条目行首绘 / 图标 / 字体度量等缓存都填好。
            content.grab()
        except Exception as exc:  # noqa: BLE001 - 预热失败绝不阻断展开
            debug(f"[floating_pool] 展开内容预热渲染失败：{exc}")
        finally:
            content.setGeometry(saved_geometry)

    def _finish_collapse(self) -> None:
        """收拢落定：缩回折叠尺寸、按收拢时重算的锚定边、复位形变 / 蒙版并重绘。

        单次原子 ``setGeometry`` + ``_suppress_region_sync`` 消除双次原生
        ``SetWindowPos`` 引发的闪现漂移；不叠加任何弹性着陆脉冲。
        """
        self._collapse_pending = False
        target_size = self._target_size()
        target = self._anchored_rect(target_size)
        self._visual_expanded = False
        self._stop_move_animation()
        self._settle_timer.stop()
        self._stop_animation("_pulse_anim")
        self._pulse = 1.0
        self._morph = 0.0
        content = getattr(self, "_content", None)
        if content is not None:
            content.clearMask()
            content.setVisible(False)
        if self.isVisible():
            self._blank_paint = True
            self.repaint()
        self._suppress_region_sync = True
        self._internal_moving = True
        try:
            self.setMinimumSize(0, 0)
            self.setMaximumSize(16777215, 16777215)
            self.setGeometry(target)
            self.setMinimumSize(target_size)
            self.setMaximumSize(target_size)
            if content is not None:
                content.setGeometry(self.rect())
        finally:
            self._internal_moving = False
            self._suppress_region_sync = False
            self._blank_paint = False
        self._sync_content_mask()
        if self.isVisible():
            self.repaint()
        self._sync_window_region(force=True)
        # 出场请求在收拢阶段到达：面板已缩回圆形，接上缩放 + 淡出。
        if self._exit_requested and self._exit_anim is None:
            self._play_exit_fade()

    def is_expanded(self) -> bool:
        """返回当前是否处于展开态。

        Returns:
            bool: 展开态返回 True，折叠态返回 False。
        """
        return self._expanded

    def _target_size(self) -> QSize:
        """返回当前状态下应使用的固定尺寸。

        Returns:
            QSize: 展开态为钳制后的展开尺寸；折叠态为按拖入进度插值的宽度
            （进度为 0 时即 ``COLLAPSED_SIZE``）。
        """
        if self._expanded:
            return self._expanded_size()
        base = COLLAPSED_SIZE
        progress = self._drag_progress
        if progress <= 0.0:
            return QSize(base)
        width = round(
            base.width()
            + (DRAG_HOVER_SIZE.width() - base.width()) * progress
        )
        return QSize(width, base.height())

    def _expanded_size(self) -> QSize:
        """计算展开态尺寸：高度钳制到屏幕可用高度的 70%。

        ``avail_h`` 取自窗口所在屏幕（``screenAt``）；``screenAt`` 返回 None
        时回退主屏幕，两者皆不可用时退回 ``EXPANDED_SIZE``。可用高度经
        :func:`screen_work_area` 取真实工作区高度——Qt 的
        ``availableGeometry()`` 在任务栏停靠左 / 上侧时会越出物理屏幕（见
        ``utils/screen_utils`` 模块文档）。

        Returns:
            QSize: 宽度固定为 ``EXPANDED_SIZE.width()``，高度为
            ``min(EXPANDED_SIZE.height(), int(avail_h * EXPANDED_HEIGHT_RATIO))``。
        """
        screen = QApplication.screenAt(self.pos())
        if screen is None:
            screen = QApplication.primaryScreen()
        if screen is None:
            return QSize(EXPANDED_SIZE)
        avail = screen_work_area(screen)
        if not avail.isValid():
            return QSize(EXPANDED_SIZE)
        avail_h = avail.height()
        clamped = min(
            EXPANDED_SIZE.height(),
            int(avail_h * EXPANDED_HEIGHT_RATIO),
        )
        return QSize(EXPANDED_SIZE.width(), clamped)

    def _apply_state_geometry(self, size: Optional[QSize] = None) -> None:
        """把当前状态的固定尺寸应用到窗口（``setFixedSize``）。

        同时同步展开内容容器的几何、可见性与裁剪蒙版（折叠态隐藏内容，
        保证圆形入口自绘干净）。

        Args:
            size: 已确定的目标尺寸；None 时按当前状态重新计算。展开路径传入
                几何跳变前算好的尺寸，避免移动后再算一次导致二次 resize。
        """
        self.setFixedSize(self._target_size() if size is None else size)
        content = getattr(self, "_content", None)
        if content is not None:
            content.setGeometry(self.rect())
            # 先应用裁剪蒙版再显示：展开首帧的内容只应出现在形变圆形内，
            # 顺序反了会有一帧露出整块面板内容。
            self._sync_content_mask()
            content.setVisible(self._expanded)

    def _apply_collapsed_geometry(self) -> None:
        """折叠态宽度变化（拖入拉伸）：固定锚定边并向屏幕内侧生长。"""
        target = self._target_size()
        if target == self.size():
            return
        rect = self._anchored_rect(target)
        self.setFixedSize(target)
        self.move(rect.topLeft())

    def _current_screen(self) -> Optional[QScreen]:
        """返回窗口几何中心所在屏幕（``screenAt`` → 主屏幕回退）。

        Returns:
            QScreen | None: 当前屏幕；无可用屏幕时为 None。
        """
        screen = QApplication.screenAt(self.frameGeometry().center())
        if screen is None:
            screen = QApplication.primaryScreen()
        return screen

    def _compute_anchor(self) -> tuple[bool, bool]:
        """按「距工作区哪侧更近」决定展开 / 拉伸时的固定边。

        水平 / 垂直各自独立判定：窗口左缘比右缘更接近工作区对应边时，左缘
        为固定边（向右展开），否则右缘固定（向左展开）；垂直同理（上缘固定
        向下展开 / 下缘固定向上展开）。两侧边距相等时回退历史默认（右 + 上），
        避免居中摆放的浮窗出现无意义的方向跳变。

        Returns:
            tuple: ``(anchor_right, anchor_bottom)``。
        """
        work = screen_work_area(self._current_screen())
        if not work.isValid():
            return True, False
        left_gap = self.x() - work.left()
        right_gap = work.right() - (self.x() + self.width() - 1)
        top_gap = self.y() - work.top()
        bottom_gap = work.bottom() - (self.y() + self.height() - 1)
        return right_gap <= left_gap, bottom_gap < top_gap

    def _update_anchor(self) -> None:
        """形态变化（展开 / 收拢 / 拖入拉伸）起点重算锚定边。

        三种形态变化都以**当前位置**重新判定（:meth:`_compute_anchor`：距
        工作区哪侧更近就以该侧为固定边），保证：

        * 展开：固定边不动，向屏幕内侧生长（不越屏）；
        * 收拢：与形变方向同源，圆形落在当前更贴近的那一侧，无跳变；
        * 拖入拉伸：胶囊向屏幕内侧生长，收回不横移。
        """
        self._anchor_right, self._anchor_bottom = self._compute_anchor()

    def _anchored_rect(self, size: QSize) -> QRect:
        """按当前锚定边计算目标矩形：固定边不动，向屏幕内侧生长。

        生长出的矩形再整体夹回真实工作区（:func:`screen_work_area`：任务栏
        停靠左 / 上侧时 Qt 的 ``availableGeometry()`` 会越出物理屏幕，见该
        模块文档），保证展开内容完整落在屏幕内。

        Args:
            size: 目标窗口尺寸。

        Returns:
            QRect: 目标几何（全局坐标）。
        """
        current = self.geometry()
        width = size.width()
        height = size.height()
        if self._anchor_right:
            x = current.right() - width + 1
        else:
            x = current.left()
        if self._anchor_bottom:
            y = current.bottom() - height + 1
        else:
            y = current.top()
        work = screen_work_area(self._current_screen())
        if work.isValid():
            x = max(work.left(), min(x, work.right() - width + 1))
            y = max(work.top(), min(y, work.bottom() - height + 1))
        return QRect(x, y, width, height)

    def resizeEvent(self, event: QResizeEvent) -> None:
        """窗口尺寸变化时同步展开内容容器几何、裁剪蒙版与原生圆角区域。

        Args:
            event: 尺寸变化事件（交回基类处理）。
        """
        super().resizeEvent(event)
        content = getattr(self, "_content", None)
        if content is not None:
            content.setGeometry(self.rect())
        self._update_overlay_scrollbar_geometry()
        banner_host = getattr(self, "_undo_banner_host", None)
        if banner_host is not None:
            banner_host.reposition()
        self._sync_content_mask()
        self._sync_window_region()

    def changeEvent(self, event: QEvent) -> None:
        """DPI 变更时按新缩放比重建底层亚克力矢量裁剪区域。"""
        super().changeEvent(event)
        if event.type() == QEvent.Type.DevicePixelRatioChange:
            self._sync_window_region(force=True)

    def hideEvent(self, event) -> None:
        """隐藏浮窗时同步隐藏底层亚克力伴生窗口并退订待删除帧时钟。"""
        pending = getattr(self, "_pending_delete", None)
        if pending is not None:
            pending.cancel()
        if self._acrylic_backdrop is not None:
            self._acrylic_backdrop.hide()
        super().hideEvent(event)

    # ── 原生矢量圆角亚克力背景同步 ───────────────────────────────

    @property
    def is_acrylic_active(self) -> bool:
        """当前窗口是否已激活 Windows 原生矢量圆角亚克力模糊。"""
        return self._acrylic_active

    def _floating_wca_tint_rgba(self) -> tuple[int, int, int, int]:
        """Windows 10 回退路径（WCA 亚克力）使用的主题染色 RGBA。"""
        if tm.is_dark_theme():
            return (16, 16, 18, 175)
        return (248, 248, 250, 145)

    def _disable_native_acrylic(self, hwnd: Optional[int] = None) -> None:
        """统一关闭并清理浮窗亚克力（兼容 Win11 Composition 与 Win10 WCA 伴生后端）。"""
        if self._acrylic_backdrop is not None:
            self._acrylic_backdrop.destroy()
            self._acrylic_backdrop = None
        self._acrylic_backend = "none"
        self._acrylic_active = False

    def _fallback_to_translucent(
        self,
        reason: str,
        *,
        hwnd: Optional[int] = None,
        report_fault: bool = False,
    ) -> None:
        """检测到设备亚克力异常时，立即销毁伴生层并回退到半透明样式。"""
        warning(
            f"[floating_pool] 检测到设备亚克力异常（{reason}），"
            f"全局浮窗已及时回退为半透明样式: {acrylic_environment_diagnostics(hwnd or 0)}"
        )
        self._disable_native_acrylic(hwnd)
        if report_fault:
            report_acrylic_fault(reason)
        try:
            self.update()
        except RuntimeError:
            pass

    def _on_device_acrylic_fault(self, reason: str) -> None:
        """收到进程内其它窗口上报的设备亚克力故障时，即时回退浮窗为半透明样式。"""
        if self._acrylic_active or self._acrylic_backdrop is not None:
            self._fallback_to_translucent(
                f"联动设备故障：{reason}", report_fault=False
            )

    def _apply_native_acrylic(self, *, force: bool = False) -> bool:
        """开启 / 刷新 Windows 10 & Windows 11 原生圆角亚克力。

        * **Windows 11**：优先使用 :class:`RoundedAcrylicBackdrop`（WinRT
          ``HostBackdropBrush`` + GPU 矢量圆角裁剪），避免 Win11 忽略
          ``SetWindowRgn`` 导致的四角模糊溢出；
        * **Windows 10 / 回退路径**：使用 :class:`WcaAcrylicBackdrop`（无
          ``WS_EX_LAYERED`` 的轻量伴生底层窗口 + ``SetWindowCompositionAttribute``
          + ``SetWindowRgn``），彻底绕开 Win10 ``UpdateLayeredWindow`` 与 WCA
          亚克力的底层互斥，并保留前景浮窗的抗锯齿描边与外投影；
        * **异常及时回退半透明样式**：一旦检测到设备亚克力故障熔断、DWM 合成
          未启用、系统关闭「透明效果」、节能模式停用模糊、或伴生窗口初始化失败，
          立即销毁伴生层并回退为半透明样式，绝不呈现失效的硬写死亚克力。
        """
        hwnd = self._native_hwnd(self)
        app = QApplication.instance()
        platform_name = app.platformName().lower() if app is not None else ""
        if (
            sys.platform != "win32"
            or hwnd is None
            or platform_name in ("offscreen", "minimal")
        ):
            self._disable_native_acrylic(hwnd)
            return False

        # 统一检测设备级亚克力可用性（含其它窗口上报的故障熔断、DWM、透明开关、节能模式）
        available, reason = is_acrylic_available_for_device()
        if not available:
            self._fallback_to_translucent(reason, hwnd=hwnd, report_fault=False)
            return False

        # 兼容测试中单独 patch 本模块导入的探测函数
        if not is_dwm_composition_enabled():
            self._fallback_to_translucent("DWM 合成未启用", hwnd=hwnd, report_fault=False)
            return False
        if not is_system_transparency_enabled():
            self._fallback_to_translucent(
                "Windows 系统「透明效果」已关闭（EnableTransparency=0）",
                hwnd=hwnd,
                report_fault=False,
            )
            return False
        if is_battery_saver_enabled():
            self._fallback_to_translucent(
                "Windows 处于节能模式（Battery Saver），DWM 会停用亚克力模糊",
                hwnd=hwnd,
                report_fault=False,
            )
            return False

        # 已处于 Win10 WCA 伴生后端且非强制重建：直接刷新主题染色与区域即可
        if (
            self._acrylic_backend == "wca_backdrop"
            and isinstance(self._acrylic_backdrop, WcaAcrylicBackdrop)
            and self._acrylic_backdrop.is_active
            and not force
        ):
            ok_wca = self._acrylic_backdrop.set_tint_rgba(
                self._floating_wca_tint_rgba(),
                dark=tm.is_dark_theme(),
            )
            if ok_wca:
                self._acrylic_active = True
                self._sync_window_region(force=True)
                return True
            self._fallback_to_translucent(
                "Win10 伴生亚克力刷新染色失败", hwnd=hwnd, report_fault=True
            )
            return False

        # 1) 优先尝试 Win11 GPU 矢量圆角伴生引擎（Win10 上 attach() 会直接返回 False）
        if not isinstance(self._acrylic_backdrop, RoundedAcrylicBackdrop):
            if self._acrylic_backdrop is not None:
                self._acrylic_backdrop.destroy()
            self._acrylic_backdrop = RoundedAcrylicBackdrop()

        if not self._acrylic_backdrop.is_active:
            ok = self._acrylic_backdrop.attach(hwnd)
        else:
            ok = True

        if ok:
            self._acrylic_backend = "composition"
            self._acrylic_active = True
            self._sync_window_region(force=True)
            return True

        # 2) Win10 / 回退路径：启用无 WS_EX_LAYERED 的 WcaAcrylicBackdrop 伴生窗口
        self._acrylic_backdrop.destroy()
        wca_backdrop = WcaAcrylicBackdrop(
            tint_rgba=self._floating_wca_tint_rgba(),
            dark=tm.is_dark_theme(),
        )
        if wca_backdrop.attach(hwnd):
            self._acrylic_backdrop = wca_backdrop
            self._acrylic_backend = "wca_backdrop"
            self._acrylic_active = True
            self._sync_window_region(force=True)
            return True

        wca_backdrop.destroy()
        self._fallback_to_translucent(
            "浮窗原生亚克力后端（Win11 Composition / Win10 WCA 伴生窗）均启用失败",
            hwnd=hwnd,
            report_fault=True,
        )
        return False

    def _visual_card_rect_and_radius(self) -> tuple[QRectF, float]:
        """返回叠加缩放变换后的视觉卡片矩形与圆角半径（窗口逻辑坐标）。"""
        card = self._card_rect()
        radius = self._card_radius(card)
        scale = self._effective_pulse(card)
        if abs(scale - 1.0) > 1e-3:
            ax = card.right() if self._anchor_right else card.left()
            ay = card.bottom() if self._anchor_bottom else card.top()
            left = ax + (card.left() - ax) * scale
            top = ay + (card.top() - ay) * scale
            w = max(1.0, card.width() * scale)
            h = max(1.0, card.height() * scale)
            card = QRectF(left, top, w, h)
            radius = max(0.0, min(radius * scale, min(w, h) / 2.0))
        return card, radius

    def _sync_window_region(self, *, force: bool = False) -> None:
        """同步底层圆角亚克力（Win11 伴生矢量层或 Win10 WCA 圆角区域）。"""
        if self._suppress_region_sync or not self._acrylic_active:
            return
        hwnd = self._native_hwnd(self)
        if hwnd is None:
            return
        dpr = float(self.devicePixelRatioF())
        if dpr <= 0.0:
            dpr = 1.0
        card, radius = self._visual_card_rect_and_radius()
        # 微内缩 0.5 逻辑像素，确保底层模糊完全被前景抗锯齿描边包裹，绝不渗出边缘。
        inset = 0.5
        cx = max(0.0, (card.left() + inset) * dpr)
        cy = max(0.0, (card.top() + inset) * dpr)
        cw = max(1.0, (card.width() - inset * 2.0) * dpr)
        ch = max(1.0, (card.height() - inset * 2.0) * dpr)
        cr = max(0.0, (radius - inset) * dpr)
        if self._acrylic_backdrop is None:
            return
        sx, sy, sw, sh = window_rect(hwnd)
        if sw <= 0 or sh <= 0:
            return
        if force:
            self._acrylic_backdrop._last_pos_key = None
            self._acrylic_backdrop._last_geom_key = None
        try:
            self._acrylic_backdrop.sync(
                hwnd,
                sx,
                sy,
                sw,
                sh,
                cx,
                cy,
                cw,
                ch,
                cr,
                opacity=self._fade,
                visible=self.isVisible(),
            )
        except Exception as exc:  # noqa: BLE001 - 伴生层运行时异常立即熔断回退半透明
            self._fallback_to_translucent(
                f"伴生亚克力窗口同步异常: {exc}", hwnd=hwnd, report_fault=True
            )

    def nativeEvent(self, event_type, message):
        """拦截 Win32 移动/位置变更与拖动起止消息。

        * ``WM_ENTERSIZEMOVE`` / ``WM_EXITSIZEMOVE``：精确追踪用户是否正在长按
          拖动窗口；未松手前绝不触发自动夹回 / 吸附归位，松手瞬间才归位。
        * ``WM_WINDOWPOSCHANGING`` / ``WM_MOVING`` / ``WM_WINDOWPOSCHANGED``：
          在同线程内零延迟同步底层亚克力伴生窗口位置、尺寸与 Z 序。

        全部逻辑带异常守卫并透传给 ``super().nativeEvent``，确保
        ``ElevatedDropFallbackMixin`` 的 ``WM_DROPFILES`` 行为不受影响。
        """
        if sys.platform == "win32" and message is not None:
            try:
                addr = int(message)
                if addr:
                    msg = wintypes.MSG.from_address(addr)
                    m = msg.message
                    if m == _WM_ENTERSIZEMOVE:
                        self._in_system_move = True
                        self._settle_timer.stop()
                        self._stop_move_animation()
                    elif m == _WM_EXITSIZEMOVE:
                        self._in_system_move = False
                        QTimer.singleShot(
                            0,
                            self,
                            lambda: self._settle_and_snap(from_exit_move=True),
                        )
                    elif m in (_WM_DWMCOMPOSITIONCHANGED, _WM_POWERBROADCAST):
                        # DWM 合成状态或电源/节能模式变化时，清除旧故障标记并重检亚克力可用性
                        if m == _WM_DWMCOMPOSITIONCHANGED:
                            clear_acrylic_fault()
                        QTimer.singleShot(
                            0, self, lambda: self._apply_native_acrylic(force=True)
                        )
                    elif self._acrylic_active and self._acrylic_backdrop is not None:
                        backdrop = self._acrylic_backdrop
                        try:
                            if m == _WM_WINDOWPOSCHANGING and msg.lParam:
                                wp = _WINDOWPOS.from_address(msg.lParam)
                                if not (wp.flags & _SWP_NOMOVE) and (wp.flags & _SWP_NOSIZE):
                                    backdrop.sync_pos(int(msg.hWnd or 0), wp.x, wp.y)
                            elif m == _WM_MOVING and msg.lParam:
                                rect = wintypes.RECT.from_address(msg.lParam)
                                backdrop.sync_pos(int(msg.hWnd or 0), rect.left, rect.top)
                            elif m == _WM_WINDOWPOSCHANGED and msg.lParam:
                                if not self._suppress_region_sync:
                                    wp = _WINDOWPOS.from_address(msg.lParam)
                                    hwnd = int(msg.hWnd or 0)
                                    if not (wp.flags & _SWP_NOSIZE) or not (wp.flags & _SWP_NOZORDER):
                                        self._sync_window_region(force=True)
                                    elif not (wp.flags & _SWP_NOMOVE):
                                        backdrop.sync_pos(hwnd, wp.x, wp.y)
                        except Exception as exc:  # noqa: BLE001 - 拖动同步异常立即回退半透明
                            self._fallback_to_translucent(
                                f"伴生亚克力拖动同步异常: {exc}",
                                report_fault=True,
                            )
            except (OSError, ValueError, TypeError):
                pass
        return super().nativeEvent(event_type, message)

    def showEvent(self, event: QShowEvent) -> None:
        """显示时淡入并输出一次性诊断日志（HWND / 拖放注册状态）。

        淡入只在首次显示时播放（``windowOpacity`` 0→1），避免每次从主窗口
        切回都被重播；诊断日志仅一次，避免重复 show 刷屏——真实运行环境下
        排查「外部拖入未达 ``dragEnterEvent``」类缺陷时可仅凭日志判断窗口
        是否可见、原生句柄是否建立、``WA_DropSiteRegistered`` 是否就位。

        Args:
            event: 显示事件（交回基类处理）。
        """
        super().showEvent(event)
        self._apply_native_acrylic(force=not self._acrylic_active)
        QTimer.singleShot(0, self, lambda: self._sync_window_region(force=True))
        if not self._shown_once:
            self._shown_once = True
            self._play_entrance()
        # 竞态兜底：若浮窗在分离全屏已开启后才被延迟创建并显示，立即让位到
        # 全屏宿主之下（事件循环下一拍再补同步一次，避免 Qt show 末尾复位 Z 序）。
        self._sync_with_current_fullscreen_host()
        QTimer.singleShot(0, self, self._sync_with_current_fullscreen_host)
        if self._shown_diag_logged:
            return
        self._shown_diag_logged = True
        try:
            handle = self.windowHandle()
            wh_type = int(handle.type()) if handle is not None else -1
            wh_flags = int(handle.flags()) & 0xFFFFFFFF if handle is not None else 0
            info(
                "[floating_pool] shown diagnostics: "
                f"hwnd={int(self.winId())} geometry={self.geometry()} "
                f"isVisible={self.isVisible()} "
                f"acceptDrops={self.acceptDrops()} "
                f"WA_AcceptDrops={self.testAttribute(Qt.WA_AcceptDrops)} "
                f"WA_DropSiteRegistered={self.testAttribute(Qt.WA_DropSiteRegistered)} "
                f"WA_TransparentForMouseEvents={self.testAttribute(Qt.WA_TransparentForMouseEvents)} "
                f"WA_TranslucentBackground={self.testAttribute(Qt.WA_TranslucentBackground)} "
                f"whExists={handle is not None} whType={wh_type} "
                f"whFlags=0x{wh_flags:x}"
            )
        except Exception as exc:  # noqa: BLE001 - 诊断日志失败绝不阻断显示
            warning(f"[floating_pool] shown diagnostics 失败: {exc}")

    def closeEvent(self, event: QCloseEvent) -> None:
        """关闭前记忆位置、停止全部定时器 / 动画并复位视觉状态。

        Args:
            event: 关闭事件（交回基类处理）。
        """
        # 退出即记忆位置（只存折叠态左上角 + 屏幕环境指纹，见 _persist_position）
        self._persist_position()
        self._pending_delete.cancel()
        self._debounce_timer.stop()
        self._settle_timer.stop()
        self._entrance_guard.stop()
        if self._exit_guard is not None:
            self._exit_guard.stop()
        self._stop_move_animation()
        for attr in (
            "_morph_anim",
            "_drag_anim",
            "_hover_anim",
            "_pulse_anim",
            "_entrance_anim",
            "_exit_anim",
        ):
            self._stop_animation(attr)
        # 复位视觉状态（可能因中途关闭而停在缩放 / 淡出途中）
        self._pulse = 1.0
        self._fade = 1.0
        try:
            self.setWindowOpacity(1.0)
        except RuntimeError:
            pass
        self._collapse_pending = False
        self._under_fullscreen = False
        self._fullscreen_host_ref = None
        unregister_acrylic_fault_listener(self._acrylic_fault_callback)
        self._disable_native_acrylic()
        super().closeEvent(event)

    # ── 分离全屏层级协同（叠在全屏宿主下方 / 退出后恢复置顶）────

    @property
    def is_under_fullscreen(self) -> bool:
        """当前是否因分离全屏窗口而退至非置顶叠放层。"""
        return self._under_fullscreen

    @staticmethod
    def _native_hwnd(widget: Optional[QWidget]) -> Optional[int]:
        """安全读取窗口既有原生句柄（不触发 ``winId()`` 强制建窗）。"""
        if widget is None:
            return None
        try:
            wid = widget.internalWinId()
        except RuntimeError:
            return None
        if not wid:
            return None
        hwnd = int(wid)
        return hwnd if hwnd != 0 else None

    @staticmethod
    def _win32_set_window_zorder(hwnd: int, insert_after: int) -> bool:
        """仅调整 Windows 顶层窗口 Z 序，不改几何、不抢焦点、不重建 HWND。"""
        if sys.platform != "win32" or not hwnd:
            return False
        try:
            user32 = ctypes.windll.user32
            set_pos = user32.SetWindowPos
            set_pos.argtypes = [
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_int,
                ctypes.c_uint,
            ]
            set_pos.restype = ctypes.c_int
            # SWP_NOSIZE (0x0001) | SWP_NOMOVE (0x0002) | SWP_NOACTIVATE (0x0010)
            flags = 0x0001 | 0x0002 | 0x0010
            return bool(
                set_pos(
                    ctypes.c_void_p(hwnd),
                    ctypes.c_void_p(insert_after),
                    0,
                    0,
                    0,
                    0,
                    flags,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 平台调用异常不阻断主流程
            debug(f"[floating_pool] SetWindowPos 调整层级失败：{exc}")
            return False

    def _apply_fullscreen_zorder(self, fullscreen_host: Optional[QWidget]) -> None:
        """把当前 ``_under_fullscreen`` 意图落到原生窗口 Z 序。

        使用 Win32 ``SetWindowPos`` 而非 ``setWindowFlag``：修改 Qt 窗口标志
        会触发原生 HWND 重建（闪烁并丢失 ``WA_DropSiteRegistered`` 拖放站点），
        直接操作 Z 序可实现零闪烁降级与无损恢复。
        """
        self_hwnd = self._native_hwnd(self)
        if sys.platform == "win32" and self_hwnd is not None:
            HWND_TOPMOST = -1
            HWND_NOTOPMOST = -2
            if fullscreen_host is not None:
                # 1) 先移除 WS_EX_TOPMOST，离开全局置顶带；
                self._win32_set_window_zorder(self_hwnd, HWND_NOTOPMOST)
                # 2) 再精确插入到全屏宿主正下方，避免抢占全屏画面。
                host_hwnd = self._native_hwnd(fullscreen_host)
                if host_hwnd is not None:
                    self._win32_set_window_zorder(self_hwnd, host_hwnd)
            else:
                self._win32_set_window_zorder(self_hwnd, HWND_TOPMOST)
            self._sync_window_region(force=True)
            return

        # 非 Windows 或无原生句柄环境（如 offscreen 测试）做 Qt 层兜底
        if fullscreen_host is not None:
            self.lower()

    def _sync_with_current_fullscreen_host(self) -> None:
        """查询当前是否存在活跃分离全屏宿主并同步自身层级。"""
        try:
            from sopeek.ui.layout.preview.fullscreen_host import active_fullscreen_host
        except Exception:  # noqa: BLE001
            return
        host = active_fullscreen_host()
        if host is not None or self._under_fullscreen:
            self.sync_zorder_for_fullscreen(host)

    def sync_zorder_for_fullscreen(
        self, fullscreen_host: Optional[QWidget]
    ) -> None:
        """按当前分离全屏宿主同步浮窗叠放层级。

        Args:
            fullscreen_host: 当前活跃的分离全屏宿主窗口；传入 ``None`` 表示
                所有分离全屏已退出，浮窗恢复全局置顶。
        """
        if fullscreen_host is not None:
            self._under_fullscreen = True
            self._fullscreen_host_ref = fullscreen_host
            self._apply_fullscreen_zorder(fullscreen_host)
        else:
            if not self._under_fullscreen:
                return
            self._under_fullscreen = False
            self._fullscreen_host_ref = None
            self._apply_fullscreen_zorder(None)

    def _on_theme_refresh(self, *_args) -> None:
        """主题/配色变化：重绘自身、重注册文字样式并重建全部条目行图标。

        行图标在构造时经 ``setPixmap`` 存入 ``QLabel``，类型图标含主题色
        替换，不会自动跟随；必须逐行重取回填，否则一直显示旧配色（历史
        缺陷）。真实磁盘缩略图仍走 thumb 键，不重读磁盘。

        Args:
            *_args: 主题信号附带参数（未使用）。
        """
        from shiboken6 import isValid as _isValid

        if not _isValid(self):
            return
        self._apply_label_styles()
        self._apply_native_acrylic(force=True)
        if getattr(self, "_count_badge", None) is not None:
            self._count_badge.update()
        if getattr(self, "_title_divider", None) is not None:
            self._title_divider.update()
        self.update()
        # 主题 / 配色变化会重新注册子控件 QSS：下一次展开前重新预热一次。
        self._panel_warmed = False
        for row in self._rows:
            try:
                row.refresh_icon()
            except RuntimeError:
                # 行已随重建销毁（deleteLater 未及清理）：跳过。
                continue

    def _on_thumbnail_loaded(self, file_path: str) -> None:
        """分层缩略图就绪槽：刷新浮窗内匹配路径的条目图标。"""
        from shiboken6 import isValid as _isValid

        if not file_path or not _isValid(self):
            return
        norm_target = os.path.normcase(os.path.normpath(file_path))
        for row in self._rows:
            try:
                if os.path.normcase(os.path.normpath(row.path)) == norm_target:
                    row.refresh_icon()
                    break
            except RuntimeError:
                continue

    def refresh_thumbnails(self, paths: list) -> None:
        """缩略图生成 / 清除后按路径刷新浮窗条目图标（空列表表示全量刷新）。"""
        from shiboken6 import isValid as _isValid

        if not _isValid(self) or not self._rows:
            return
        if not paths:
            for row in self._rows:
                try:
                    row.refresh_icon()
                except RuntimeError:
                    continue
            return
        target_keys = {
            os.path.normcase(os.path.normpath(p)) for p in paths if p
        }
        if not target_keys:
            return
        for row in self._rows:
            try:
                if os.path.normcase(os.path.normpath(row.path)) in target_keys:
                    row.refresh_icon()
            except RuntimeError:
                continue

    # ── 位置记忆（退出时保存 / 启动时恢复）───────────────

    def _restore_saved_position(self) -> bool:
        """尝试用上次退出时记住的位置摆放浮窗。

        仅当屏幕环境指纹（:func:`_screen_env_signature`）与保存时完全一致
        才恢复；显示器 / 分辨率 / 任务栏位置 / DPI 等任一变化均视为环境不
        匹配，交回调用方使用默认位置。恢复出的坐标还会夹回所在屏幕的
        真实工作区，避免存盘期间布局微小漂移把浮窗摆到屏幕外。

        Returns:
            bool: 已按保存位置定位返回 True；无记录 / 环境不匹配 / 数据非法
            返回 False（调用方退回默认位置）。
        """
        state = _load_persisted_position()
        if not state:
            return False
        if state.get("env") != _screen_env_signature():
            debug("[floating_pool] 屏幕环境已变化，使用默认位置")
            return False
        try:
            x = int(state["x"])
            y = int(state["y"])
        except (KeyError, TypeError, ValueError):
            return False

        point = QPoint(x, y)
        screen = QApplication.screenAt(point)
        if screen is None:
            screen = QApplication.primaryScreen()
        work = screen_work_area(screen)
        size = self.size()
        if work.isValid():
            x = max(work.left(), min(x, work.right() - size.width() + 1))
            y = max(work.top(), min(y, work.bottom() - size.height() + 1))
        self.move(QPoint(x, y))
        debug(f"[floating_pool] 已恢复上次位置：({x}, {y})")
        return True

    def _collapsed_geometry_for_persist(self) -> QRect:
        """返回应当持久化的几何——始终是**折叠态（圆形）**的位置。

        展开 / 收拢动画中 / 拖入胶囊拉伸中，直接存当前矩形会得到面板或胶囊
        的左上角（下一次启动会以它为圆形的左上角，看起来就是位置偏移）；
        因此这三种情形下按当前锚定边反推圆形应在的角。

        Returns:
            QRect: 折叠尺寸的窗口矩形（全局坐标）。
        """
        if self._expanded or self._collapse_pending or self._drag_progress > 0.01:
            return self._anchored_rect(QSize(COLLAPSED_SIZE))
        return self.geometry()

    def _persist_position(self) -> None:
        """把当前折叠态位置 + 屏幕环境指纹写入设置（退出 / 关闭时调用）。"""
        try:
            rect = self._collapsed_geometry_for_persist()
            _save_persisted_position(
                {
                    "x": int(rect.x()),
                    "y": int(rect.y()),
                    "env": _screen_env_signature(),
                }
            )
        except Exception as exc:  # noqa: BLE001 - 关闭路径不得因持久化失败中断
            warning(f"[floating_pool] 退出时记忆位置失败：{exc}")

    def _compute_initial_position(self, size: QSize) -> QPoint:
        """计算默认（无可用记忆）位置：屏幕可用区域右上角，内缩 ``INITIAL_INSET``。

        可用区经 :func:`screen_work_area` 求解（不能用 Qt 的
        ``availableGeometry()``——任务栏停靠左 / 上侧时它的右缘 / 下缘会越出
        物理屏幕，导致浮窗首帧就有一截露在屏幕外）。右缘留白与
        :meth:`_settle_and_snap` 的吸附口径一致（均按包含式边界留
        ``INITIAL_INSET``，避免落定后被吸附规则再挪 1px）。

        Args:
            size: 窗口当前尺寸（用于从右边缘向左推算 x）。

        Returns:
            QPoint: 初始左上角全局坐标；无可用屏幕时退回 ``(0, 0)``。
        """
        screen = QApplication.screenAt(QCursor.pos())
        if screen is None:
            screen = QApplication.primaryScreen()
        avail = screen_work_area(screen)
        if not avail.isValid():
            return QPoint(0, 0)
        x = avail.right() - INITIAL_INSET - size.width() + 1
        y = avail.top() + INITIAL_INSET
        return QPoint(x, y)

    # ── 绘制 ────────────────────────────────────────────────────

    def _card_rect(self) -> QRectF:
        """返回卡片（可见圆角矩形）在窗口内的矩形。

        折叠态：铺满窗口留白内的整个区域，圆角半径取高度一半 → 进度为 0
        时是完美圆形，拖入拉伸后是连续过渡出的胶囊。展开态：从**锚定角**
        （:attr:`_anchor_right` / :attr:`_anchor_bottom` 所指的角）的圆形按
        ``_morph`` 严格单调向外扩散到完整面板（无弹性过冲）。

        Returns:
            QRectF: 卡片矩形（窗口本地坐标）。
        """
        width = max(1.0, float(self.width() - 2 * _CARD_MARGIN))
        height = max(1.0, float(self.height() - 2 * _CARD_MARGIN))
        if not self._visual_expanded:
            return QRectF(
                float(_CARD_MARGIN), float(_CARD_MARGIN), width, height
            )
        p = max(0.0, min(1.0, self._morph))
        diameter = max(1.0, float(COLLAPSED_SIZE.height() - 2 * _CARD_MARGIN))
        card_w = diameter + (width - diameter) * p
        card_h = diameter + (height - diameter) * p
        if self._anchor_right:
            right = float(self.width() - _CARD_MARGIN)
            left = right - card_w
        else:
            left = float(_CARD_MARGIN)
        if self._anchor_bottom:
            bottom = float(self.height() - _CARD_MARGIN)
            top = bottom - card_h
        else:
            top = float(_CARD_MARGIN)
        return QRectF(left, top, card_w, card_h)

    def _card_radius(self, card: QRectF) -> float:
        """返回卡片圆角半径（折叠态恒为高度一半，展开/收拢走独立非线性圆角曲线）。

        展开时使用 ``t^0.65`` 提前收紧圆角，让圆形迅速舒展为 WinUI 3 的 12px
        圆角玻璃面板；收拢时使用 ``t^1.45`` 先收束面积再平滑收圆，形成水滴般
        的自然回落感。

        Args:
            card: 当前卡片矩形。

        Returns:
            float: 圆角半径（px）。
        """
        if not self._visual_expanded:
            return card.height() / 2.0
        clamped = max(0.0, min(1.0, self._morph))
        if self._expanded:
            r_progress = clamped ** 0.65
        else:
            r_progress = clamped ** 1.45
        collapsed_radius = (COLLAPSED_SIZE.height() - 2.0 * _CARD_MARGIN) / 2.0
        radius = collapsed_radius * (1.0 - r_progress) + _PANEL_RADIUS * r_progress
        return max(float(_PANEL_RADIUS), min(radius, min(card.width(), card.height()) / 2.0))

    def _effective_pulse(self, card: QRectF) -> float:
        """把绘制缩放钳制在预设缩放界内（恒不超过 1.0，不会越出窗口）。

        Args:
            card: 当前卡片矩形（保留参数以贴合绘制调用签名）。

        Returns:
            float: 实际使用的缩放倍率。
        """
        del card
        return max(PULSE_SCALE_MIN, min(self._pulse, PULSE_SCALE_MAX))

    def paintEvent(self, event: QPaintEvent) -> None:
        """自绘主题化卡片：渐变底 + 玻璃边缘 + 拖放发光 + 圆形入口内容。

        配色实时取自主题（``tm`` 语义 token），与
        ``styled_floating_panel.FloatingPanel.paintEvent`` 同口径；拖放高亮
        沿用 ``dragActive`` 动态属性，悬停 / 拖入 / 接收确认由动画进度驱动。

        Args:
            event: 绘制事件（未直接使用）。
        """
        if self._blank_paint:
            # 几何跳变前清空旧位图缓存，避免 DWM 把旧 64×64 圆球顶在新窗口左上角。
            painter = QPainter(self)
            painter.setCompositionMode(QPainter.CompositionMode_Source)
            painter.fillRect(self.rect(), Qt.transparent)
            painter.end()
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)

        card = self._card_rect()
        radius = self._card_radius(card)
        scale = self._effective_pulse(card)
        if abs(scale - 1.0) > 1e-3:
            # 缩放围绕锚定角进行，放大才不会把固定边那一侧推离原位。
            anchor = QPointF(
                card.right() if self._anchor_right else card.left(),
                card.bottom() if self._anchor_bottom else card.top(),
            )
            painter.translate(anchor)
            painter.scale(scale, scale)
            painter.translate(-anchor)

        # 入场 / 出场：整体透明度作用到后续全部绘制（内部淡入必经
        # _set_paint_opacity 叠乘，否则会把该基础透明度覆盖掉）。
        self._set_paint_opacity(painter, 1.0)

        # 悬停微光只作用于圆形入口；展开面板保持克制，避免整块面板持续发光。
        glow = 0.0
        if self.property("dragActive"):
            glow = 1.0
        elif not self._visual_expanded:
            glow = self._hover_progress * 0.6
        self._paint_glow(painter, card, radius, glow)
        self._paint_surface(painter, card, radius)

        if self._visual_expanded:
            self._paint_panel_furniture(painter, card)
            # 展开 / 收拢过渡前段：把圆形按钮图标钉在**锚定角固定圆区域**内
            # 平滑淡出/淡入，避免点击瞬间图标突然消失、回缩时突然闪烁跳出。
            circle_fade = max(0.0, 1.0 - self._morph / 0.35)
            if circle_fade > 0.01:
                self._set_paint_opacity(painter, circle_fade)
                self._paint_circle_content(painter, self._anchored_circle_rect())
                self._set_paint_opacity(painter, 1.0)
        else:
            self._paint_circle_content(painter, card)

        self._paint_border(painter, card, radius, glow)
        painter.end()

    def _anchored_circle_rect(self) -> QRectF:
        """返回锚定角对应的折叠态圆形逻辑矩形（展开/收拢动画中图标恒定锚点）。"""
        diameter = max(1.0, float(COLLAPSED_SIZE.height() - 2 * _CARD_MARGIN))
        left = (
            float(self.width() - _CARD_MARGIN) - diameter
            if self._anchor_right
            else float(_CARD_MARGIN)
        )
        top = (
            float(self.height() - _CARD_MARGIN) - diameter
            if self._anchor_bottom
            else float(_CARD_MARGIN)
        )
        return QRectF(left, top, diameter, diameter)

    def _paint_glow(
        self, painter: QPainter, card: QRectF, radius: float, glow: float
    ) -> None:
        """绘制卡片外圈的主题色柔和微光（悬停微光 / 拖入高亮）。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
            radius: 卡片圆角半径。
            glow: 光晕强度（0–1）。
        """
        if glow <= 0.01:
            return
        painter.setBrush(Qt.NoBrush)
        for step, alpha in ((1.5, 22.0), (3.0, 12.0), (4.5, 6.0)):
            painter.setPen(
                QPen(tm.alpha_of(tm.accent, alpha * glow), 1.0 + step * 0.6)
            )
            painter.drawRoundedRect(
                card.adjusted(-step, -step, step, step),
                radius + step,
                radius + step,
            )

    def _paint_surface(
        self, painter: QPainter, card: QRectF, radius: float
    ) -> None:
        """绘制卡片底：柔和外投影 + WinUI 3 亚克力 Tint 渐变（有底层实时模糊时更通透）。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
            radius: 卡片圆角半径。
        """
        dark = tm.is_dark_theme()
        painter.setPen(Qt.NoPen)

        # 1) 卡片底部柔和投影（前景窗口不再被 SetWindowRgn 裁切，投影自然柔和）
        painter.setBrush(
            tm.alpha_of(tm.black if dark else tm.text, 28 if dark else 14)
        )
        painter.drawRoundedRect(card.translated(0, 2.0), radius, radius)

        if self._acrylic_active:
            if self._acrylic_backend == "wca_backdrop":
                # Win10 伴生 WCA 窗口已自带主题染色与模糊，前景仅叠极轻玻璃高光，
                # 避免双重叠色过暗，同时保留圆角边缘抗锯齿质感。
                gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
                if dark:
                    gradient.setColorAt(0.0, tm.alpha_of(tm.white, 10))
                    gradient.setColorAt(1.0, tm.alpha_of(tm.surface, 18))
                else:
                    gradient.setColorAt(0.0, tm.alpha_of(tm.white, 28))
                    gradient.setColorAt(1.0, tm.alpha_of(tm.white, 12))
            else:
                # Win11 底层 RoundedAcrylicBackdrop 已按精确矢量圆角提供实时 DWM 高斯模糊；
                # 前景叠加 WinUI 3 Acrylic Luminosity/Tint 渐变，通透且高对比。
                gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
                if dark:
                    gradient.setColorAt(0.0, tm.alpha_of(tm.surface, 60))
                    gradient.setColorAt(1.0, tm.alpha_of(tm.surface, 70))
                else:
                    gradient.setColorAt(0.0, tm.alpha_of(tm.white, 74))
                    gradient.setColorAt(1.0, tm.alpha_of(tm.white, 64))
            painter.setBrush(QBrush(gradient))
            painter.drawRoundedRect(card, radius, radius)
        else:
            # 降级路径（非 Windows / offscreen / 系统关闭透明效果 / 节能模式 /
            # 设备亚克力异常回退）：柔和半透明样式，通透有层次且保证高可读性。
            gradient = QLinearGradient(card.topLeft(), card.bottomLeft())
            if dark:
                gradient.setColorAt(0.0, tm.alpha_of(tm.surface, 84))
                gradient.setColorAt(1.0, tm.alpha_of(tm.surface, 76))
            else:
                gradient.setColorAt(0.0, tm.alpha_of(tm.white, 86))
                gradient.setColorAt(1.0, tm.alpha_of(tm.white, 78))
            painter.setBrush(QBrush(gradient))
            painter.drawRoundedRect(card, radius, radius)

        # 圆形入口悬停态柔和内提亮（WinUI 3 Subtle Hover Fill）
        if not self._visual_expanded and self._hover_progress > 0.01 and not self.property("dragActive"):
            hover_tint = tm.alpha_of(tm.accent, 10.0 * self._hover_progress)
            painter.setBrush(hover_tint)
            painter.drawRoundedRect(card, radius, radius)

        # 拖入态强调色薄层（与强调色边框一起构成明确的接收反馈）
        if self.property("dragActive"):
            painter.setBrush(tm.alpha_of(tm.accent, 14))
            painter.drawRoundedRect(card, radius, radius)

    def _paint_border(
        self, painter: QPainter, card: QRectF, radius: float, glow: float
    ) -> None:
        """绘制 WinUI 3 Control Elevation 双层玻璃描边与交互高亮边框。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
            radius: 卡片圆角半径。
            glow: 光晕强度（0–1，决定描边向强调色过渡的程度）。
        """
        dark = tm.is_dark_theme()
        painter.setBrush(Qt.NoBrush)

        # 1) WinUI 3 标志性 Elevation 渐变描边：顶亮底暗，模拟环境顶光反射
        border_grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        if dark:
            border_grad.setColorAt(0.0, tm.alpha_of(tm.white, 20))
            border_grad.setColorAt(0.5, tm.alpha_of(tm.white, 10))
            border_grad.setColorAt(1.0, tm.alpha_of(tm.black, 36))
        else:
            border_grad.setColorAt(0.0, tm.alpha_of(tm.text, 10))
            border_grad.setColorAt(0.6, tm.alpha_of(tm.text, 14))
            border_grad.setColorAt(1.0, tm.alpha_of(tm.text, 22))
        painter.setPen(QPen(QBrush(border_grad), 1.0))
        painter.drawRoundedRect(
            card.adjusted(0.5, 0.5, -0.5, -0.5),
            max(0.0, radius - 0.5),
            max(0.0, radius - 0.5),
        )

        # 2) 内侧微光高光环：让亚克力圆角边缘与 WinUI 3 Flyout 质感一致
        inner_top = tm.alpha_of(tm.white, 14 if dark else 68)
        inner_bottom = tm.alpha_of(tm.white, 0)
        inner_grad = QLinearGradient(card.topLeft(), card.bottomLeft())
        inner_grad.setColorAt(0.0, inner_top)
        inner_grad.setColorAt(0.35, inner_bottom)
        painter.setPen(QPen(QBrush(inner_grad), 1.0))
        painter.drawRoundedRect(
            card.adjusted(1.5, 1.5, -1.5, -1.5),
            max(0.0, radius - 1.5),
            max(0.0, radius - 1.5),
        )

        # 3) 交互态强调色描边（拖入 / 悬停）
        if self.property("dragActive"):
            painter.setPen(QPen(tm.accent, 1.6))
            painter.drawRoundedRect(
                card.adjusted(0.8, 0.8, -0.8, -0.8),
                max(0.0, radius - 0.8),
                max(0.0, radius - 0.8),
            )
        elif glow > 0.02:
            painter.setPen(
                QPen(tm.alpha_of(tm.accent, 60 * min(1.0, glow * 1.65)), 1.25)
            )
            painter.drawRoundedRect(
                card.adjusted(0.7, 0.7, -0.7, -0.7),
                max(0.0, radius - 0.7),
                max(0.0, radius - 0.7),
            )

    def _paint_panel_furniture(self, painter: QPainter, card: QRectF) -> None:
        """绘制展开面板标题区强调色圆点（随形变淡入；分隔线已改用 StyledDivider）。

        装饰统一裁剪到卡片圆角路径内，形变过程中不会溢到卡片之外。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
        """
        fade = min(1.0, max(0.0, (self._morph - 0.35) / 0.4))
        if fade <= 0.01:
            return
        radius = self._card_radius(card)
        clip = QPainterPath()
        clip.addRoundedRect(card, radius, radius)

        painter.save()
        painter.setClipPath(clip)
        self._set_paint_opacity(painter, fade)

        # 标题行左侧的强调色圆点（与标题文字基线居中对齐）
        dot = 6.0
        center_y = card.top() + 5.0 + _TITLE_ROW_HEIGHT / 2.0
        painter.setPen(Qt.NoPen)
        painter.setBrush(tm.accent)
        painter.drawEllipse(
            QRectF(
                card.left() + 12.0,
                center_y - dot / 2.0,
                dot,
                dot,
            )
        )

        self._set_paint_opacity(painter, 1.0)
        painter.restore()

    def _paint_circle_content(self, painter: QPainter, card: QRectF) -> None:
        """绘制圆形入口内容：拖放图标、计数徽标与拖入提示文案。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
        """
        progress = self._drag_progress
        center = card.center()

        icon_opacity = 1.0 - min(1.0, progress * 1.6)
        if icon_opacity > 0.02:
            highlight = (
                bool(self.property("dragActive"))
                or self._hover_progress > 0.5
            )
            painter.setOpacity(icon_opacity * self._fade)
            side = min(23.0, card.height() * 0.42)
            render_svg_icon(
                painter,
                "land",
                QRectF(
                    center.x() - side / 2.0,
                    center.y() - side / 2.0,
                    side,
                    side,
                ),
                tm.accent_text if highlight else tm.text,
            )
            self._set_paint_opacity(painter, 1.0)

        if self._count > 0 and progress < 0.4:
            self._set_paint_opacity(painter, 1.0 - min(1.0, progress / 0.4))
            self._paint_count_badge(painter, card)
            self._set_paint_opacity(painter, 1.0)

        if progress > 0.05:
            self._paint_drag_hint(painter, card, progress)

    def _paint_count_badge(self, painter: QPainter, card: QRectF) -> None:
        """绘制折叠态条目数胶囊徽标（与 StyledBadge 同色阶 + 隔离描边）。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
        """
        text = "99+" if self._count > 99 else str(self._count)
        font = _ui_font(9, QFont.Weight.DemiBold)
        fm = QFontMetrics(font)
        height = 17.0
        width = max(height, float(fm.horizontalAdvance(text) + 9))
        radius = height / 2.0
        if self._anchor_right:
            right = card.right() - 3.0
            left = right - width
        else:
            left = card.left() + 3.0
        top = card.top() + 3.0
        badge = QRectF(left, top, width, height)

        # 细隔离环让徽标在亚克力表面上层次分明
        ring_color = tm.alpha_of(tm.surface if tm.is_dark_theme() else tm.white, 85)
        painter.setPen(QPen(ring_color, 1.5))
        painter.setBrush(tm.accent)
        painter.drawRoundedRect(badge, radius, radius)

        painter.setPen(tm.readable_on(tm.accent))
        painter.setFont(font)
        painter.drawText(badge, Qt.AlignCenter, text)

    def _paint_drag_hint(
        self, painter: QPainter, card: QRectF, progress: float
    ) -> None:
        """绘制拖入胶囊内的引导文案（随拉伸进度淡入，由新露出的那一侧带出）。

        文案填充在**新生长出来的区域**：右缘固定时从卡片左缘带入（图标在
        左、文字左对齐），左缘固定时左右镜像（图标靠右、文字右对齐），
        避免提示文字压在圆形入口上。

        Args:
            painter: 绘制器。
            card: 卡片矩形。
            progress: 拉伸进度（0–1）。
        """
        fade = min(1.0, max(0.0, (progress - 0.15) / 0.55))
        if fade <= 0.01:
            return
        self._set_paint_opacity(painter, fade)

        icon_side = 22.0
        icon_x = (
            card.left() + 20.0
            if self._anchor_right
            else card.right() - 20.0 - icon_side
        )
        icon_rect = QRectF(
            icon_x,
            card.center().y() - icon_side / 2.0,
            icon_side,
            icon_side,
        )
        render_svg_icon(painter, "land", icon_rect, tm.accent_text)

        if self._anchor_right:
            text_left = card.left() + 52.0
            text_width = max(10.0, card.right() - 14.0 - text_left)
            align = int(Qt.AlignLeft | Qt.AlignVCenter)
        else:
            text_left = card.left() + 14.0
            text_width = max(10.0, card.right() - 52.0 - text_left)
            align = int(Qt.AlignRight | Qt.AlignVCenter)
        painter.setFont(_ui_font(12, QFont.Weight.DemiBold))
        painter.setPen(tm.text)
        painter.drawText(
            QRectF(text_left, card.top() + 14.0, text_width, 18.0),
            align,
            DRAG_HINT_TEXT,
        )
        painter.setFont(_ui_font(10))
        painter.setPen(tm.text_hint)
        painter.drawText(
            QRectF(text_left, card.top() + 31.0, text_width, 16.0),
            align,
            DRAG_HINT_SUB_TEXT,
        )
        self._set_paint_opacity(painter, 1.0)

    def _sync_content_mask(self) -> None:
        """把展开内容裁剪到当前卡片区域（形变期间的「逐步揭示」）。

        形变前段（展开 ``_morph < 0.22`` / 收拢 ``_morph < 0.32``）隐藏内容，
        避免文字在小圆球内被硬切；完整展开（``_morph >= 0.995``）清空蒙版，
        避免常驻蒙版在圆角边缘产生锯齿裁切。
        """
        content = getattr(self, "_content", None)
        if content is None:
            return
        if not self._visual_expanded:
            content.clearMask()
            content.setVisible(False)
            return
        reveal_threshold = 0.22 if self._expanded else 0.32
        if self._morph < reveal_threshold:
            content.setVisible(False)
            content.clearMask()
            return
        if not content.isVisible():
            content.setVisible(True)
        if self._morph >= 0.995 and self._expanded:
            content.clearMask()
            return
        card = self._card_rect()
        r = self._card_radius(card)
        path = QPainterPath()
        path.addRoundedRect(card, r, r)
        content.setMask(QRegion(path.toFillPolygon().toPolygon()))

    # ── 动效编排 ────────────────────────────────────────────────

    def _stop_animation(self, attr: str) -> None:
        """停止并销毁指定动画句柄（幂等；``stop()`` 不发射 ``finished``）。

        Args:
            attr: 保存 ``QPropertyAnimation`` 的实例属性名。
        """
        anim = getattr(self, attr, None)
        setattr(self, attr, None)
        if anim is None:
            return
        try:
            anim.stop()
        except RuntimeError:
            pass
        anim.deleteLater()

    def _new_style_animation(
        self,
        prop: bytes,
        parent: Optional[QObject] = None,
        *,
        duration_ms: Optional[int] = None,
        easing: Optional[Any] = None,
    ) -> QPropertyAnimation:
        """创建已套用动画规格的 ``QPropertyAnimation``。

        默认使用 :data:`STYLE_ANIM_DURATION_MS` / :data:`STYLE_ANIM_EASING`，
        支持按交互场景覆写时长与物理惯性缓动曲线（展开阻尼、收拢收束、磁吸
        吸附、按压微交互等）。

        Args:
            prop: 目标 Qt Property 名（如 ``b"morphProgress"``）。
            parent: 父对象；None 时归本窗口。
            duration_ms: 可选自定义时长（ms）。
            easing: 可选自定义缓动曲线（``QEasingCurve`` 或 ``QEasingCurve.Type``）。

        Returns:
            QPropertyAnimation: 已配置、尚未启动的动画。
        """
        anim = QPropertyAnimation(self, prop, self if parent is None else parent)
        anim.setDuration(
            STYLE_ANIM_DURATION_MS if duration_ms is None else int(duration_ms)
        )
        anim.setEasingCurve(STYLE_ANIM_EASING if easing is None else easing)
        return anim

    def _animate_morph(
        self,
        target: float,
        finished: Optional[Callable[[], None]] = None,
    ) -> None:
        """播放圆形 ↔ 面板形变动画（展开柔和阻尼过冲，收拢利落收束）。

        * **展开（target > 0.5）**：300ms + ``OutBack(overshoot=0.55)``，起手迅速、
          末段以 ~1.8% 轻柔物理惯性阻尼落定；圆角同步沿 ``t^0.65`` 提前收紧。
        * **收拢（target <= 0.5）**：220ms + ``InOutCubic``，前段利落收回面板、
          后段沿 ``t^1.45`` 平滑收圆，并在落地瞬间触发轻压回弹。

        Args:
            target: 目标进度（0 = 圆形，1 = 面板）。
            finished: 动画自然结束后的回调（被新动画打断时不触发）。
        """
        self._stop_animation("_morph_anim")
        if not self.isVisible():
            self.morphProgress = target
            if finished is not None:
                finished()
            return

        expanding = target > 0.5
        duration = EXPAND_ANIM_DURATION_MS if expanding else COLLAPSE_ANIM_DURATION_MS
        anim = self._new_style_animation(
            b"morphProgress",
            duration_ms=duration,
            easing=QEasingCurve.OutCubic if expanding else QEasingCurve.InOutCubic,
        )
        anim.setStartValue(self._morph)
        anim.setEndValue(target)
        if finished is not None:
            anim.finished.connect(finished)
        anim.finished.connect(lambda: setattr(self, "_morph_anim", None))
        self._morph_anim = anim
        anim.start()

    def _animate_drag_stretch(self, active: bool) -> None:
        """播放 / 收回拖入胶囊的横向拉伸（拉伸带轻柔阻尼，收回干脆利落）。

        已展开或窗口不可见时不拉伸（展开面板本身就是完整接收区），直接落定
        进度。拉伸期间 ``_geometry_anim_active`` 为 True，``moveEvent`` 不再
        重启静默吸附定时器（右缘锚定需要每帧移动窗口）。

        Args:
            active: True 拉伸成胶囊，False 收回圆形。
        """
        target = 1.0 if active else 0.0
        self._stop_animation("_drag_anim")
        if self._expanded:
            # 展开面板本身就是完整接收区：不拉伸，只保留高亮。
            self._geometry_anim_active = False
            self.dragProgress = 0.0
            return
        if active:
            # 拉伸前按当前折叠位置重算固定边（收回时沿用同一组值，
            # 否则胶囊缩回圆形时可能滑到另一侧）。
            self._update_anchor()
        if not self.isVisible():
            self._geometry_anim_active = False
            self.dragProgress = target
            return
        if self._drag_progress == target:
            self._geometry_anim_active = False
            return

        self._settle_timer.stop()
        self._geometry_anim_active = True
        anim = self._new_style_animation(
            b"dragProgress",
            duration_ms=DRAG_STRETCH_DURATION_MS if active else 160,
            easing=QEasingCurve.OutCubic,
        )
        anim.setStartValue(self._drag_progress)
        anim.setEndValue(target)
        anim.finished.connect(self._on_geometry_anim_finished)
        self._drag_anim = anim
        anim.start()

    def _on_geometry_anim_finished(self) -> None:
        """几何形变动画结束：解除 ``moveEvent`` 抑制并清空句柄。"""
        self._geometry_anim_active = False
        self._drag_anim = None

    def _animate_hover(self, target: float) -> None:
        """播放悬停微光过渡（窗口不可见时直接落定）。

        Args:
            target: 1.0 进入悬停，0.0 离开。
        """
        self._stop_animation("_hover_anim")
        if not self.isVisible():
            self.hoverProgress = target
            return
        anim = self._new_style_animation(
            b"hoverProgress",
            duration_ms=160 if target > 0.5 else 180,
            easing=QEasingCurve.OutCubic,
        )
        anim.setStartValue(self._hover_progress)
        anim.setEndValue(target)
        anim.finished.connect(lambda: setattr(self, "_hover_anim", None))
        self._hover_anim = anim
        anim.start()

    def _animate_pulse(
        self,
        keys: Sequence[tuple],
        *,
        duration_ms: Optional[int] = None,
        easing: Optional[Any] = None,
    ) -> None:
        """播放卡片缩放关键帧动画。

        ``keys`` 的缩放值会经 ``pulseScale`` setter 钳制在
        ``PULSE_SCALE_MIN..PULSE_SCALE_MAX``。

        Args:
            keys: ``(时间占比, 缩放倍率)`` 序列，首尾应分别覆盖 0 与 1。
            duration_ms: 可选自定义时长（ms）。
            easing: 可选自定义缓动曲线。
        """
        self._stop_animation("_pulse_anim")
        if not self.isVisible():
            self.pulseScale = keys[-1][1]
            return
        anim = self._new_style_animation(
            b"pulseScale",
            duration_ms=duration_ms,
            easing=easing,
        )
        for position, value in keys:
            anim.setKeyValueAt(float(position), float(value))
        anim.finished.connect(lambda: setattr(self, "_pulse_anim", None))
        self._pulse_anim = anim
        anim.start()

    def _play_press_feedback(self) -> None:
        """播放一次「下压 → 回到终值」的接收确认。"""
        self._animate_pulse(
            (
                (0.0, 1.0),
                (0.45, PRESS_SCALE),
                (1.0, 1.0),
            ),
            duration_ms=220,
            easing=QEasingCurve.OutCubic,
        )

    def _play_collapse_settle_pulse(self) -> None:
        """收拢落回圆形瞬间的轻量着陆物理微压弹（1.0 → 0.965 → 1.0）。"""
        self._animate_pulse(
            (
                (0.0, 1.0),
                (0.38, 0.965),
                (1.0, 1.0),
            ),
            duration_ms=170,
            easing=QEasingCurve.OutCubic,
        )

    # ── 入场 / 出场（整体缩放 + 透明度）──────────────────────────

    def _play_entrance(self) -> None:
        """播放首次入场：整体缩放（``0.92 → 1.0``）+ 透明度（``0 → 1``）。

        两段动画并行、共用同一份统一规格（时长 / 非线性缓动，速率恒为
        Qt 默认 1.0），在同一个 ``QParallelAnimationGroup`` 中严格同步
        启动、同步结束；
        避免浮窗硬切入桌面，也避免两个属性出现先后时序差。只播一次
        （``_shown_once`` 门）；入场预算已耗尽
        （:meth:`_on_entrance_budget_exceeded`）或窗口不可见时直接落定终态，
        不播动画。
        """
        self._stop_animation("_entrance_anim")
        if self._entrance_expired or not self.isVisible():
            self._settle_entrance()
            return

        self._pulse = ENTRANCE_SCALE_FROM
        self._fade = 0.0
        group = QParallelAnimationGroup(self)
        fade = self._new_style_animation(b"fadeProgress", group)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        scale = self._new_style_animation(b"pulseScale", group)
        scale.setStartValue(ENTRANCE_SCALE_FROM)
        scale.setEndValue(1.0)
        group.addAnimation(fade)
        group.addAnimation(scale)
        group.finished.connect(self._on_entrance_finished)
        self._entrance_anim = group
        group.start()

    def _on_entrance_finished(self) -> None:
        """入场动画自然结束：落定终态并解除启动预算守护。"""
        self._entrance_anim = None
        self._settle_entrance()

    def _settle_entrance(self) -> None:
        """把入场强制收尾到终态（缩放 / 透明度归 1，停预算守护；幂等）。"""
        self._entrance_done = True
        self._stop_animation("_entrance_anim")
        self._entrance_guard.stop()
        self.pulseScale = 1.0
        self.fadeProgress = 1.0
        try:
            self.setWindowOpacity(1.0)
        except RuntimeError:
            pass
        self.update()

    def _on_entrance_budget_exceeded(self) -> None:
        """启动预算耗尽：后续入场一律不播（若正在播则立即拆到终态）。

        典型场景：窗口迟迟未 show（启动慢 / 被主窗口启动遮罩延后），此时
        入场动画对用户已无意义，硬切入即可——不能让一个小浮窗拖累启动。
        """
        self._entrance_expired = True
        if not self._entrance_done:
            self._settle_entrance()

    def _abort_entrance(self) -> None:
        """中止入场但保留当前透明度 / 缩放（作为出场起点，避免闪一下全显）。"""
        self._entrance_done = True
        self._stop_animation("_entrance_anim")
        self._entrance_guard.stop()

    def request_close_with_animation(
        self, finished: Optional[Callable[[], None]] = None
    ) -> None:
        """请求带出场动画关闭（非阻塞、幂等）。

        行为：未上屏 / 入场预算已耗尽 → 立即 ``close()``；否则先播放
        「整体缩放 + 透明度」出场（若面板展开则先折回圆形，避免内容与卡片
        错位），动画结束后才真正关闭。``finished`` 回调在关闭之后执行，供调用
        方 ``deleteLater``。整个过程受 :data:`EXIT_BUDGET_MS` 兜底。

        Args:
            finished: 关闭完成后执行的回调（可选；多个调用方的回调都会执行）。
        """
        if finished is not None:
            self._exit_waiters.append(finished)
        if self._exit_requested:
            return
        self._exit_requested = True
        self._entrance_guard.stop()
        # 无人观看（未显示 / 入场预算耗尽）：不播动画，立即关
        if not self.isVisible() or self._entrance_expired:
            self._finish_exit()
            return
        self._abort_entrance()
        if self._expanded:
            # 先把面板收回圆形：否则卡片缩小时子控件内容不跟着缩，会错位
            self.set_expanded(False)
            if self._collapse_pending:
                # 收拢动画结束（_finish_collapse）中会接上出场淡出
                return
        self._play_exit_fade()

    def _play_exit_fade(self) -> None:
        """播放出场：整体缩放（``1.0 → 0.92``）+ 透明度（``1 → 0``），结束后关闭。

        与入场对称：两条属性动画共用统一规格并在同一并行组内同步起止。
        """
        if self._exit_finished or self._exit_anim is not None:
            return
        group = QParallelAnimationGroup(self)
        fade = self._new_style_animation(b"fadeProgress", group)
        fade.setStartValue(self._fade)
        fade.setEndValue(0.0)
        scale = self._new_style_animation(b"pulseScale", group)
        scale.setStartValue(self._pulse)
        scale.setEndValue(EXIT_SCALE_TO)
        group.addAnimation(fade)
        group.addAnimation(scale)
        group.finished.connect(self._finish_exit)
        self._exit_anim = group
        # 退出兜底：超时直接关（保住「不拖累主程序退出」的底线）
        if self._exit_guard is None:
            self._exit_guard = QTimer(self)
            self._exit_guard.setSingleShot(True)
            self._exit_guard.timeout.connect(self._finish_exit)
        self._exit_guard.start(EXIT_BUDGET_MS)
        group.start()

    def _finish_exit(self) -> None:
        """出场收尾：停动画 / 复位视觉 / 关闭窗口，并执行全部关闭回调（幂等）。"""
        if self._exit_finished:
            return
        self._exit_finished = True
        if self._exit_guard is not None:
            self._exit_guard.stop()
        self._stop_animation("_exit_anim")
        try:
            self.close()
        except RuntimeError:
            pass
        # close 之后再复位视觉（否则会先以全不透明重绘一帧再消失）
        self._pulse = 1.0
        self._fade = 1.0
        callbacks, self._exit_waiters = self._exit_waiters, []
        for callback in callbacks:
            try:
                callback()
            except Exception as exc:  # noqa: BLE001 - 关闭回调失败不影响退出
                debug(f"浮窗关闭回调失败：{exc}")

    def is_exit_finished(self) -> bool:
        """返回出场流程（含动画）是否已彻底结束。

        Returns:
            bool: 已关闭 / 动画已收尾为 True。
        """
        return self._exit_finished

    def wait_for_exit_animation(self, timeout_ms: int = EXIT_BUDGET_MS) -> bool:
        """有界等待出场流程结束（绝不无上限阻塞调用方）。

        供主窗口在退出前调用：正常仅等待 ~200–400ms（展开态会先收拢再淡出），
        最长不超过 ``timeout_ms``（默认 :data:`EXIT_BUDGET_MS`）；未在出场 /
        已关闭时立即返回。用短定时轮询 ``_exit_finished`` 而非监听单个动画，
        因为「展开态出场」是「收拢 → 淡出」两段动画串起来的。

        Args:
            timeout_ms: 最长等待毫秒数。

        Returns:
            bool: True 表示已彻底结束；False 表示未在出场或等待超时。
        """
        if self._exit_finished:
            return True
        if not self._exit_requested or timeout_ms <= 0:
            return False

        loop = QEventLoop()
        # 定时器不挂父对象：即使窗口在等待期间被销毁，也能保证循环退出。
        budget = QTimer()
        budget.setSingleShot(True)
        budget.timeout.connect(loop.quit)
        budget.start(int(timeout_ms))
        poll = QTimer()
        poll.setInterval(10)

        def _check_finished() -> None:
            if self._exit_finished:
                loop.quit()

        poll.timeout.connect(_check_finished)
        poll.start()
        # 窗口被销毁（如 teardown 的 deleteLater）也要立即结束等待
        try:
            self.destroyed.connect(loop.quit)
        except (RuntimeError, TypeError):
            pass
        loop.exec()
        budget.stop()
        poll.stop()
        poll.deleteLater()
        budget.deleteLater()
        return self._exit_finished

    def _reset_drag_state(self) -> None:
        """立即收回拖入胶囊形态（展开 / 收拢前调用，不播放动画）。"""
        self._stop_animation("_drag_anim")
        self._geometry_anim_active = False
        self._drag_progress = 0.0

    # ── 右键菜单 ────────────────────────────────────────────────

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """右键菜单：打开主窗口 / 清空全部文件池内容 / 本次启动期间隐藏。

        子控件（面板标题 / 条目行）不消费右键事件，事件会沿父链冒泡到本窗，
        因此折叠态圆形与展开态面板上右键行为一致。

        Args:
            event: 右键菜单事件。
        """
        self._build_context_menu().exec(event.globalPos())
        event.accept()

    def _build_context_menu(self) -> StyledContextMenu:
        """构建浮窗右键菜单（样式走 styled 系列组件）。

        Returns:
            StyledContextMenu: 已挂好三个动作的菜单（调用方负责 ``exec``）。
        """
        menu = StyledContextMenu(parent=self)
        pool = self._host_file_pool()
        menu.add_item(
            "打开主窗口",
            callback=lambda: self._defer(self._activate_host_window),
        )
        menu.add_item(
            "清空全部文件池内容",
            danger=True,
            disabled=not self._pool_has_items(pool),
            callback=lambda: self._defer(self._clear_pool_with_confirmation),
        )
        menu.add_separator()
        menu.add_item(
            "本次启动期间隐藏",
            callback=lambda: self._defer(self.hide_for_session),
        )
        return menu

    @staticmethod
    def _defer(callback: Callable[[], None]) -> None:
        """把菜单动作推迟到下一轮事件循环（先让菜单收起，避免重入）。

        Args:
            callback: 待执行的动作。
        """
        QTimer.singleShot(0, callback)

    def _host_file_pool(self) -> Optional[QWidget]:
        """返回宿主的文件池控件（无宿主 / 已销毁时为 None）。

        Returns:
            FilePoolLayout | None: 主池控件（不重建强类型依赖，仅鸭子类型使用）。
        """
        host = self._host_window
        if host is None:
            return None
        try:
            return getattr(host, "_file_pool", None)
        except RuntimeError:
            self._host_window = None
            return None

    @staticmethod
    def _pool_has_items(pool: Optional[QWidget]) -> bool:
        """判定主池是否有条目（无池 / 读取失败一律视为空）。

        Args:
            pool: 主池控件（可为 None）。

        Returns:
            bool: 有内容为 True。
        """
        if pool is None:
            return False
        try:
            return bool(getattr(pool, "items", None))
        except RuntimeError:
            return False

    def _activate_host_window(self) -> None:
        """把宿主主窗口从最小化 / 后台切到前台并获得焦点。"""
        host = self._host_window
        if host is None:
            return
        try:
            if host.isMinimized():
                host.showNormal()
            host.raise_()
            host.activateWindow()
            handle = host.windowHandle()
            if handle is not None:
                handle.requestActivate()
            debug("[floating_pool] 已请求激活主窗口")
        except RuntimeError:
            self._host_window = None

    def _clear_pool_with_confirmation(self) -> None:
        """拉主窗口的「确认清空」弹窗并执行清空（复用主池的确认链路）。"""
        pool = self._host_file_pool()
        if pool is None:
            return
        # 先把主窗口抬到前台：确认弹窗属于主窗口，后台窗口的弹窗会被淹没。
        self._activate_host_window()
        try:
            pool.clear_all()
        except RuntimeError:
            pass
        except Exception as exc:  # noqa: BLE001 - 菜单动作失败不得影响浮窗
            warning(f"浮窗右键清空文件池失败：{exc}")

    def hide_for_session(self) -> None:
        """本次启动期间隐藏：通知宿主后播出场动画并关闭（不写入设置）。

        宿主收到 :attr:`hide_for_session_requested` 后仅关闭本会话的启用意图
        并释放引用；下次启动仍按用户设置正常加载。重复调用幂等。
        """
        self.hide_for_session_requested.emit()
        self.request_close_with_animation(self.deleteLater)

    # ── 悬停 ────────────────────────────────────────────────────

    def enterEvent(self, event) -> None:
        """鼠标进入：点亮圆形入口的微光。

        Args:
            event: 进入事件（交回基类处理）。
        """
        self._animate_hover(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        """鼠标离开：熄灭微光并解除按压待决状态。

        Args:
            event: 离开事件（交回基类处理）。
        """
        self._animate_hover(0.0)
        self._press_pos = None
        super().leaveEvent(event)

    # ── 外部拖入 ────────────────────────────────────────────────

    def dragEnterEvent(self, event: QDragEnterEvent) -> None:
        """外部 URL 拖入窗口时接受、点亮高亮并横向拉伸为胶囊。

        折叠 / 展开两态一律接受；``mimeData().hasUrls()`` 之外的内容
        （纯文本等）交回基类处理。

        Args:
            event: 拖入事件。
        """
        self._drag_move_logged = False
        mime = event.mimeData()
        has_urls = mime.hasUrls()
        debug(f"浮窗拖入进入：hasUrls={has_urls} | formats={mime.formats()}")
        if has_urls:
            event.acceptProposedAction()
            self._set_drag_highlight(True)
            urls = mime.urls()
            debug(
                f"浮窗拖入进入：已接受，url 数={len(urls)} | "
                + " ; ".join(url.toString() for url in urls)
            )
            return
        super().dragEnterEvent(event)

    def dragMoveEvent(self, event: QDragMoveEvent) -> None:
        """拖拽移动中持续接受 URL 拖入。

        展开态 drop 落在条目行或背景上不作区分，统一入池。

        Args:
            event: 拖拽移动事件。
        """
        if not self._drag_move_logged:
            self._drag_move_logged = True
            mime = event.mimeData()
            debug(
                f"浮窗拖拽移动：hasUrls={mime.hasUrls()} | formats={mime.formats()}"
            )
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            return
        super().dragMoveEvent(event)

    def dragLeaveEvent(self, event: QDragLeaveEvent) -> None:
        """拖拽离开窗口时清除高亮并收回胶囊。

        Args:
            event: 拖拽离开事件。
        """
        debug("浮窗拖拽离开：清除拖放高亮")
        self._drag_move_logged = False
        self._set_drag_highlight(False)
        super().dragLeaveEvent(event)

    def dropEvent(self, event: QDropEvent) -> None:
        """处理外部 URL 放下：逐个构建文件信息并发射 ``add_file_requested``。

        依次遍历 ``mimeData().urls()``：``toLocalFile()`` 为空、路径不存在、
        同一事件内重复或 ``build_file_info`` 返回 ``None`` 的条目一律跳过。
        处理完全部 URL 后清除高亮；若有条目成功发射，则播放接收确认，折叠态
        还会自动展开窗口。本方法**只发射信号**，不触碰主池数据源。

        Args:
            event: 拖放事件。
        """
        mime = event.mimeData()
        emitted = 0
        if mime.hasUrls():
            urls = mime.urls()
            debug(f"浮窗拖放落下：收到 url 数={len(urls)}")
            emitted = self._emit_dropped_urls(urls)
            event.acceptProposedAction()
        else:
            debug(
                "浮窗拖放落下：载荷不含 URL，忽略 | "
                f"hasUrls={mime.hasUrls()} | formats={mime.formats()}"
            )
        self._set_drag_highlight(False)
        self._finish_external_drop(emitted)
        debug(f"浮窗拖放处理完成：emitted={emitted}")

    def _emit_dropped_urls(self, urls: list[QUrl]) -> int:
        """遍历 URL 列表，构建文件信息并逐条发射信号。

        Args:
            urls: ``QMimeData.urls()`` 返回的 URL 列表。

        Returns:
            int: 实际发射 ``add_file_requested`` 的次数。
        """
        seen: set[str] = set()
        emitted = 0
        for url in urls:
            raw_url = url.toString()
            file_path = url.toLocalFile()
            debug(f"拖入项解析：url={raw_url} | toLocalFile={file_path}")
            if not file_path:
                warning(f"跳过拖入项：toLocalFile() 为空（url={raw_url}）")
                continue
            if file_path in seen:
                warning(
                    f"跳过拖入项：事件内重复（url={raw_url} / path={file_path}）"
                )
                continue
            seen.add(file_path)
            if not os.path.exists(file_path):
                warning(
                    "跳过拖入项：路径不存在(os.path.exists=False)"
                    f"（url={raw_url} / path={file_path}）"
                )
                continue
            file_info = StagingPoolService.build_file_info(file_path)
            if file_info is None:
                warning(
                    "跳过拖入项：build_file_info 返回 None"
                    f"（url={raw_url} / path={file_path}）"
                )
                continue
            self.add_file_requested.emit(file_info)
            emitted += 1
            debug(f"拖入项已发射 add_file_requested：path={file_path}")
        return emitted

    def _finish_external_drop(self, emitted: int) -> None:
        """外部拖放收尾：有成功入池条目时给出接收确认 / 展开面板。

        OLE ``dropEvent`` 与提权兜底（:meth:`_elevated_drop_accept_paths`）
        共用，保证两条链路行为一致。已展开时只播一次单调下压确认；折叠态
        直接展开，**不**在几何跳变期间叠加缩放反馈——缩放围绕锚定角进行，
        与展开同拍会放大「首帧位置闪烁」的观感，展开形变本身即是反馈。

        Args:
            emitted: 本次拖放实际发射 ``add_file_requested`` 的次数。
        """
        if not emitted:
            return
        if self.is_expanded():
            # 展开态拖入文件不再给中转站自身播放缩放弹性反馈；
            # 入池反馈改由新加入条目自身的滑入淡入动画承担。
            return
        self.set_expanded(True)

    def _elevated_drop_accept_paths(self, paths: list[str]) -> None:
        """提权兜底入口：把原生 ``WM_DROPFILES`` 路径按 OLE 拖入同口径处理。

        路径先转 ``QUrl`` 以复用 :meth:`_emit_dropped_urls` 的全部过滤 / 事件内
        去重 / ``build_file_info`` 构建语义，再走 :meth:`_finish_external_drop`
        的统一收尾。整窗都是接收区（``_elevated_drop_accepts_point`` 用默认实现）。

        Args:
            paths: 原生兜底解析出的本地路径列表。
        """
        debug(f"浮窗提权兜底拖入：收到路径数={len(paths)}")
        emitted = self._emit_dropped_urls([QUrl.fromLocalFile(p) for p in paths])
        self._finish_external_drop(emitted)
        debug(f"浮窗提权兜底拖放处理完成：emitted={emitted}")

    def _set_drag_highlight(self, active: bool) -> None:
        """切换拖放高亮的 ``dragActive`` 动态属性并请求重绘。

        本窗口为手动自绘（非 QSS 样式控件），故只置属性 + ``update()``，
        不走 ``unpolish`` / ``polish``；同时播放 / 收回胶囊拉伸。

        Args:
            active: True 点亮高亮，False 清除。
        """
        active = bool(active)
        if bool(self.property("dragActive")) == active:
            return
        self.setProperty("dragActive", active)
        self._animate_drag_stretch(active)
        self.update()

    # ── 展开内容列表 ────────────────────────────────────────────

    def set_items(self, items: list[dict]) -> None:
        """暂存条目列表并启动单次防抖定时器。

        同轮多次调用（如恢复批同步发射 ``pool_changed``）合并为一次重建：
        本方法只写 ``self._pending_items`` 并 ``start(0)``，真正的重建发生在
        :meth:`_rebuild_list` 超时回调中。

        Args:
            items: 文件信息字典列表（来自主池 ``FilePoolLayout.items``）。
        """
        self._pending_items = list(items)
        self._debounce_timer.start(0)

    def _rebuild_list(self) -> None:
        """防抖超时回调：按路径增量同步条目列表，并为新增/移除条目播放进出动画。

        * 复用已有路径对应的 ``StyledInfoCard``，避免无谓重建与闪烁；
        * 新加入（拖入）条目播放滑入 + 淡入动画（``x_offset: 18→0`` / ``card_opacity: 0→1``）；
        * 移出（拖出/删除）条目播放滑出 + 淡出动画（``x_offset: 0→-20`` / ``card_opacity: 1→0``），
          完成后从布局摘除并销毁。
        """
        if self._drag_active or self._pending_items is None:
            return
        items = self._pending_items

        # 过滤有效条目
        valid_items: list[tuple[str, dict]] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            path = str(item.get("path") or "")
            if not path:
                continue
            valid_items.append((path, item))

        new_paths = {p for p, _ in valid_items}
        old_by_path: dict[str, _PoolItemRow] = {r.path: r for r in self._rows}
        animate = self.isVisible() and self._expanded

        # 1) 移出消失的条目（播滑出淡出 + 占位折叠补位动画，或不可见时立即移除）
        removed_rows = [r for r in self._rows if r.path not in new_paths]
        for row in removed_rows:
            self._pending_delete.cancel(row.path)
            if animate:
                self._play_row_exit_animation(row)
            else:
                self._rows_layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()

        # 2) 按新顺序更新已有条目并创建新增条目（若顺序未变不重排，避免打乱退场占位）
        remaining_old = [r for r in self._rows if r.path in new_paths]
        order_changed = [r.path for r in remaining_old] != [
            p for p, _ in valid_items if p in old_by_path
        ]
        new_rows: list[_PoolItemRow] = []
        insert_pos = 0
        for path, item in valid_items:
            norm = os.path.normpath(path)
            self._local_removing_paths.discard(norm)
            existing = old_by_path.get(path)
            if existing is not None:
                row = existing
                row.update_item_data(item)
                if order_changed:
                    self._rows_layout.removeWidget(row)
                    self._rows_layout.insertWidget(insert_pos, row)
            else:
                # 撤回竞态保护：先取消同路径残留的占位折叠动画
                self._cancel_row_collapse(norm)
                row = _PoolItemRow(
                    item,
                    self._rows_container,
                    on_rename=self._rename_item,
                    on_remove=self._remove_item_with_undo,
                    on_right_click=self._on_row_right_clicked,
                )
                row.set_show_thumbnail_type_badge(self._show_thumbnail_type_badge)
                if animate:
                    self._rows_layout.insertWidget(insert_pos, row)
                    self._rows_layout.activate()
                    self._play_row_enter_animation(row)
                else:
                    self._rows_layout.insertWidget(insert_pos, row)
            new_rows.append(row)
            insert_pos += 1

        self._rows = new_rows
        self._update_count_and_empty_state()
        self._pending_items = None
        # 条目列表变更后，下次展开前重新预热一次。
        self._panel_warmed = False
        self.update()

    def _update_count_and_empty_state(self) -> None:
        """同步标题计数徽标与空态提示可见性。"""
        valid = len(self._rows)
        self._count_label.setText("存储池")
        if getattr(self, "_count_badge", None) is not None:
            badge_text = "99+" if valid > 99 else str(valid)
            self._count_badge.text = badge_text
            self._count_badge.variant = "solid" if valid > 0 else "outline"
            self._count_badge.color_variant = "primary" if valid > 0 else "default"
        self._empty_hint.setVisible(valid == 0)
        self._count = valid

    def _slide_offset_for_rect(self, rect: QRect) -> int:
        """计算水平滑入/滑出偏移量（对齐 FilePoolLayout：宽度 18%，限制 28~96px）。"""
        width = rect.width() if rect.isValid() else self._rows_container.width()
        if width <= 0:
            width = self._rows_container.width()
        return max(
            _CARD_MOTION_MIN_SLIDE,
            min(_CARD_MOTION_MAX_SLIDE, int(width * _CARD_MOTION_SLIDE_RATIO)),
        )

    def _play_row_enter_animation(self, row: _PoolItemRow) -> None:
        """播放新加入条目的左侧滑入 + 淡入动画（对齐 FilePoolLayout 列表模式）。"""
        if not is_animation_enabled("file_record_changes", default=True):
            row.card_opacity = 1.0
            row.x_offset = 0
            row.setAttribute(Qt.WA_TransparentForMouseEvents, False)
            return

        slide = self._slide_offset_for_rect(row.geometry())
        row.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        row.card_opacity = 0.0
        row.x_offset = -slide

        group = QParallelAnimationGroup(self)
        fade = QPropertyAnimation(row, b"card_opacity", group)
        fade.setDuration(ITEM_ENTER_DURATION_MS)
        fade.setEasingCurve(QEasingCurve.OutCubic)
        fade.setStartValue(0.0)
        fade.setEndValue(1.0)
        slide_anim = QPropertyAnimation(row, b"x_offset", group)
        slide_anim.setDuration(ITEM_ENTER_DURATION_MS)
        slide_anim.setEasingCurve(QEasingCurve.OutCubic)
        slide_anim.setStartValue(-slide)
        slide_anim.setEndValue(0)
        group.addAnimation(fade)
        group.addAnimation(slide_anim)

        def _cleanup() -> None:
            if group in self._row_anims:
                self._row_anims.remove(group)
            try:
                row.card_opacity = 1.0
                row.x_offset = 0
                row.setAttribute(Qt.WA_TransparentForMouseEvents, False)
            except RuntimeError:
                pass
            group.deleteLater()

        group.finished.connect(_cleanup)
        self._row_anims.append(group)
        group.start()

    def _play_row_exit_animation(self, row: _PoolItemRow) -> None:
        """播放移出条目的左侧滑出 + 淡出动画，并用透明占位折叠带动下方卡片上移。"""
        norm = os.path.normpath(str(row.path)) if row.path else ""
        if not is_animation_enabled("file_record_changes", default=True):
            try:
                self._rows_layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
            except RuntimeError:
                pass
            return

        self._cancel_row_collapse(norm)
        row.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        self._rows_layout.activate()
        start_rect = row.geometry()
        if not start_rect.isValid() or start_rect.height() <= 0:
            try:
                self._rows_layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
            except RuntimeError:
                pass
            return

        removed_index = self._rows_layout.indexOf(row)
        placeholder: Optional[QWidget] = None
        if removed_index >= 0:
            placeholder = QWidget(self._rows_container)
            placeholder.setFixedHeight(start_rect.height())
            # 临时透明占位控件：退出期间撑住位置，结束后高度动画归零带动下方卡片上移
            placeholder.setStyleSheet("background: transparent; border: none;")
            self._rows_layout.insertWidget(removed_index, placeholder)

        self._rows_layout.removeWidget(row)
        row.setGeometry(start_rect)
        row.raise_()
        self._exiting_rows.append(row)

        slide = self._slide_offset_for_rect(start_rect)
        end_rect = QRect(
            start_rect.x() - slide,
            start_rect.y(),
            start_rect.width(),
            start_rect.height(),
        )
        group = QParallelAnimationGroup(self)
        geom = QPropertyAnimation(row, b"geometry", group)
        geom.setDuration(ITEM_EXIT_DURATION_MS)
        geom.setEasingCurve(QEasingCurve.InCubic)
        geom.setStartValue(start_rect)
        geom.setEndValue(end_rect)
        fade = QPropertyAnimation(row, b"card_opacity", group)
        fade.setDuration(ITEM_EXIT_DURATION_MS)
        fade.setEasingCurve(QEasingCurve.InCubic)
        fade.setStartValue(float(row.card_opacity))
        fade.setEndValue(0.0)
        group.addAnimation(geom)
        group.addAnimation(fade)

        def _finish() -> None:
            if group in self._row_anims:
                self._row_anims.remove(group)
            if row in self._exiting_rows:
                self._exiting_rows.remove(row)
            try:
                row.setParent(None)
                row.deleteLater()
            except RuntimeError:
                pass
            group.deleteLater()
            if placeholder is not None:
                self._collapse_row_placeholder(norm, placeholder)

        group.finished.connect(_finish)
        self._row_anims.append(group)
        group.start()

    def _collapse_row_placeholder(
        self, removed_path: str, placeholder: QWidget
    ) -> None:
        """将透明占位控件高度动画到 0，通过布局带动下方卡片平滑整体上移。"""
        start_height = placeholder.height()
        if start_height <= 0 or not is_animation_enabled(
            "file_record_changes", default=True
        ):
            try:
                self._rows_layout.removeWidget(placeholder)
                placeholder.setParent(None)
                placeholder.deleteLater()
            except RuntimeError:
                pass
            return

        placeholder.setMinimumHeight(0)
        placeholder.setMaximumHeight(start_height)
        group = QParallelAnimationGroup(self)
        for prop in (b"minimumHeight", b"maximumHeight"):
            anim = QPropertyAnimation(placeholder, prop, group)
            anim.setDuration(ITEM_EXIT_DURATION_MS)
            anim.setStartValue(start_height)
            anim.setEndValue(0)
            anim.setEasingCurve(QEasingCurve.InOutCubic)
            group.addAnimation(anim)
        group._placeholder = placeholder  # type: ignore[attr-defined]

        def _cleanup() -> None:
            self._row_collapse_anims.pop(removed_path, None)
            try:
                self._rows_layout.removeWidget(placeholder)
                placeholder.setParent(None)
                placeholder.deleteLater()
            except RuntimeError:
                pass
            group.deleteLater()

        group.finished.connect(_cleanup)
        self._row_collapse_anims[removed_path] = group
        group.start()

    def _cancel_row_collapse(self, removed_path: str) -> None:
        """停止指定路径的占位折叠动画并清理占位控件（幂等）。"""
        group = self._row_collapse_anims.pop(removed_path, None)
        if group is None:
            return
        try:
            group.stop()
        except RuntimeError:
            pass
        placeholder = getattr(group, "_placeholder", None)
        if placeholder is not None:
            try:
                self._rows_layout.removeWidget(placeholder)
                placeholder.setParent(None)
                placeholder.deleteLater()
            except RuntimeError:
                pass
        try:
            group.deleteLater()
        except RuntimeError:
            pass

    def _clear_rows(self) -> None:
        """移除并延迟销毁当前全部条目行、退场条目与占位折叠动画。"""
        for path in list(self._row_collapse_anims.keys()):
            self._cancel_row_collapse(path)
        for anim in list(self._row_anims):
            try:
                anim.stop()
            except RuntimeError:
                pass
            anim.deleteLater()
        self._row_anims.clear()
        for row in list(self._rows) + list(self._exiting_rows):
            try:
                self._rows_layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()
            except RuntimeError:
                pass
        self._rows.clear()
        self._exiting_rows.clear()
        self._local_removing_paths.clear()

    # ── 卡片重命名 / 右键两次删除 / 底部撤回 Toast（复用文件池）──

    def _get_row_by_path(self, file_path: str) -> Optional[_PoolItemRow]:
        """按规范化路径查找当前列表中的条目卡片。"""
        norm = os.path.normpath(str(file_path)) if file_path else ""
        if not norm:
            return None
        for row in self._rows:
            if os.path.normpath(str(row.path)) == norm:
                return row
        return None

    def _on_row_right_clicked(self, file_path: str) -> None:
        """条目卡片右键：直接复用文件池待删除二次确认状态机。"""
        self._pending_delete.request_right_click(file_path)

    def _rename_item(self, file_path: str) -> None:
        """重命名条目显示名：直接复用文件池 ``rename_file_by_path``。"""
        pool = self._host_file_pool()
        if pool is None:
            return
        rename_fn = getattr(pool, "rename_file_by_path", None)
        if callable(rename_fn):
            rename_fn(file_path)

    def _remove_item_with_undo(self, file_path: str) -> None:
        """移除条目并在浮窗底部展示撤回 Toast（直接复用文件池移除与撤回）。"""
        norm = os.path.normpath(str(file_path)) if file_path else ""
        if not norm:
            return
        self._pending_delete.cancel(norm)
        # 浮窗内立即播放与文件池同款的向左滑出 + 占位折叠动画
        row = self._get_row_by_path(norm)
        if row is not None:
            self._rows.remove(row)
            self._local_removing_paths.add(norm)
            self._update_count_and_empty_state()
            if self.isVisible() and self._expanded:
                self._play_row_exit_animation(row)
            else:
                self._rows_layout.removeWidget(row)
                row.setParent(None)
                row.deleteLater()

        pool = self._host_file_pool()
        if pool is None:
            self.remove_file_requested.emit(norm)
            return

        captured: list[tuple[str, list[dict]]] = []
        items_removed = getattr(pool, "items_removed", None)
        conn = None
        if items_removed is not None:
            conn = items_removed.connect(
                lambda bid, snaps: captured.append((bid, snaps))
            )
        try:
            pool.remove_file(norm, show_banner=False)
        finally:
            if conn is not None:
                try:
                    QObject.disconnect(conn)
                except (RuntimeError, TypeError):
                    pass

        if captured:
            batch_id, snapshots = captured[-1]
            self._show_undo_banner(pool, batch_id, snapshots)

    def _show_undo_banner(
        self, pool: QWidget, batch_id: str, snapshots: list[dict]
    ) -> None:
        """复用文件池横幅规格在浮窗底端展示带倒计时与撤回按钮的 Toast。"""
        duration_ms = int(getattr(pool, "_undo_banner_duration_ms", 5000))
        def _on_undo(bid: str = batch_id) -> None:
            for snap in snapshots:
                p = snap.get("path")
                if p:
                    self._local_removing_paths.discard(os.path.normpath(str(p)))
            pool.undo_remove_batch(bid)

        FilePoolLayout.show_undo_toast_on(
            self._undo_banner_host,
            batch_id,
            snapshots,
            duration_ms=duration_ms,
            on_action=_on_undo,
            on_dismiss=lambda bid=batch_id: pool.expire_undo_batch(bid),
        )
        self._undo_banner_host.reposition()

    # ── 拖出复制 ────────────────────────────────────────────────

    def _run_drag(self, drag: QDrag) -> Qt.DropAction:
        """``QDrag.exec`` 的薄封装 seam（供测试 monkeypatch，便于单测）。

        Args:
            drag: 已装配 MIME 数据的拖拽对象。

        Returns:
            Qt.DropAction: 拖拽模态循环结束后目标返回的动作。
        """
        return drag.exec(Qt.CopyAction | Qt.MoveAction)

    def _build_drag_pixmap(self, row: _PoolItemRow) -> Optional[QPixmap]:
        """抓取清晰的卡片渲染快照并做轻度半透明处理，用于跟随指针移动。"""
        try:
            saved_opacity = float(row.card_opacity)
            row.card_opacity = 1.0
            raw = row.grab()
            row.card_opacity = saved_opacity
            if raw.isNull():
                return None
            dpr = raw.devicePixelRatio() or 1.0
            out = QPixmap(raw.size())
            out.setDevicePixelRatio(dpr)
            out.fill(Qt.transparent)
            p = QPainter(out)
            p.setRenderHint(QPainter.Antialiasing, True)
            p.setRenderHint(QPainter.SmoothPixmapTransform, True)
            p.setOpacity(_DRAG_PREVIEW_OPACITY)
            p.drawPixmap(0, 0, raw)
            p.end()
            return out
        except Exception as exc:  # noqa: BLE001 - 快照失败不阻断拖拽
            debug(f"[floating_pool] 构造拖拽预览图失败：{exc}")
            return None

    def _animate_row_opacity(self, row: _PoolItemRow, target: float, duration_ms: int = 120) -> None:
        """平滑过渡卡片不透明度（如拖动取消后恢复原位高亮）。"""
        if not self.isVisible():
            row.card_opacity = target
            return
        anim = QPropertyAnimation(row, b"card_opacity", self)
        anim.setDuration(duration_ms)
        anim.setEasingCurve(QEasingCurve.OutCubic)
        anim.setStartValue(float(row.card_opacity))
        anim.setEndValue(float(target))

        def _cleanup() -> None:
            if anim in self._row_anims:
                self._row_anims.remove(anim)
            anim.deleteLater()

        anim.finished.connect(_cleanup)
        self._row_anims.append(anim)
        anim.start()

    def _start_item_drag(
        self, path: str, hotspot: Optional[QPoint] = None
    ) -> None:
        """条目行拖出：卡片快照跟随指针，原列表卡片压暗占位，结束后判定落点。

        * 拖出期间**不移除**列表条目，而是把原位卡片压暗至
          :data:`_DRAG_SOURCE_DIM_OPACITY`；
        * 若取消拖放或拖回本窗，平滑恢复原位卡片至 ``1.0``；
        * 若成功拖出到外部，发射 ``remove_file_requested``，由随后的增量
          同步动画平滑滑出移出。
        """
        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(path)])
        mime.setData(FLOATING_DRAG_MIME, b"1")
        drag = QDrag(self)
        drag.setMimeData(mime)

        # 查找源卡片：先抓清晰快照，再将列表原位卡片压暗占位
        source_row: Optional[_PoolItemRow] = next(
            (r for r in self._rows if r.path == path), None
        )
        if source_row is not None:
            pixmap = self._build_drag_pixmap(source_row)
            if pixmap is not None and not pixmap.isNull():
                drag.setPixmap(pixmap)
                if hotspot is not None:
                    hx = max(0, min(hotspot.x(), source_row.width() - 1))
                    hy = max(0, min(hotspot.y(), source_row.height() - 1))
                    drag.setHotSpot(QPoint(hx, hy))
                else:
                    drag.setHotSpot(
                        QPoint(source_row.width() // 2, source_row.height() // 2)
                    )
            source_row.card_opacity = _DRAG_SOURCE_DIM_OPACITY
            source_row.repaint()

        self._drag_source_path = path
        self._drag_active = True
        try:
            action = self._run_drag(drag)
        finally:
            self._drag_active = False
            if self._pending_items is not None:
                self._debounce_timer.start(0)

        removed = self._on_drag_finished(action)
        if source_row is not None and source_row in self._rows and not removed:
            self._animate_row_opacity(source_row, 1.0)

    def _on_drag_finished(
        self,
        action: Qt.DropAction,
        *,
        window_at: Callable[[QPoint], Optional[QWidget]] = QApplication.widgetAt,
        cursor_pos: Callable[[], QPoint] = QCursor.pos,
    ) -> bool:
        """拖拽结束后判定落点，外部落点发射 ``remove_file_requested``。

        Returns:
            bool: 本次是否已认定为外部落点并发射移除请求。
        """
        if action == Qt.IgnoreAction:
            return False
        path = self._drag_source_path
        target = window_at(cursor_pos())
        if target is None:
            if path is not None:
                self.remove_file_requested.emit(path)
                return True
            return False
        top: Optional[QWidget] = target.window()
        while top is not None:
            if top is self or top is self._host_window:
                return False
            top = top.parentWidget()
        if path is not None:
            self.remove_file_requested.emit(path)
            return True
        return False

    # ── 拖动定位 ────────────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """可拖动区左键按下：展开态立即移动，折叠态记录起点 + 按下压缩。

        展开态标题栏按下即 ``_start_system_move()``；折叠态
        按下只记录起点并播放轻微压缩，是否移动 / 展开延后到移动 / 释放
        事件仲裁。

        Args:
            event: 鼠标事件。
        """
        if event.button() == Qt.LeftButton and self._is_drag_region(
            event.position().toPoint()
        ):
            if self._expanded:
                self._start_system_move()
            else:
                self._press_pos = event.position().toPoint()
                self._animate_pulse(
                    ((0.0, self._pulse), (1.0, PRESS_SCALE)),
                    duration_ms=PRESS_ANIM_DURATION_MS,
                    easing=QEasingCurve.OutCubic,
                )
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """折叠态待决手势：位移超过拖动阈值后转为窗口移动。

        先清 ``_press_pos`` 再触发移动，确保随后的释放不再展开窗口。

        Args:
            event: 鼠标事件。
        """
        if self._press_pos is not None and (event.buttons() & Qt.LeftButton):
            delta = (
                event.position().toPoint() - self._press_pos
            ).manhattanLength()
            if delta > QApplication.startDragDistance():
                self._press_pos = None
                self._animate_pulse(
                    ((0.0, self._pulse), (1.0, 1.0)),
                    duration_ms=120,
                    easing=QEasingCurve.OutCubic,
                )
                self._start_system_move()
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """折叠态待决手势：未超阈值释放则展开窗口。

        展开路径不再叠加缩放回弹：``set_expanded`` 会先把缩放复位到终值，
        保证几何跳变后的首帧是未缩放的圆形，避免与展开形变同拍时产生
        位置闪烁感。

        Args:
            event: 鼠标事件。
        """
        if self._press_pos is not None and event.button() == Qt.LeftButton:
            self._press_pos = None
            self.set_expanded(True)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _is_drag_region(self, pos: QPoint) -> bool:
        """判断窗口本地坐标是否位于可拖动区域。

        Args:
            pos: 窗口本地坐标点。

        Returns:
            bool: 折叠态整块为拖动区；展开态仅顶部标题栏条带
            （``0 <= y < TITLE_BAR_HEIGHT``）为拖动区。
        """
        if not self._expanded:
            return True
        return 0 <= pos.y() < TITLE_BAR_HEIGHT

    def _start_system_move(self) -> None:
        """停止在途位移动画后调用 ``windowHandle().startSystemMove()``。

        动画在途时先经 :meth:`_stop_move_animation` 停掉，把位置控制权交还系统
        移动循环；窗口句柄尚未建立（``windowHandle()`` 为 None）时静默跳过。
        """
        self._stop_move_animation()
        handle = self.windowHandle()
        if handle is not None:
            handle.startSystemMove()

    # ── 贴边吸附 / 惯性位移动画 ───────────────────────────────────

    def set_show_thumbnail_type_badge(self, enabled: bool) -> None:
        """运行时开关浮窗条目的缩略图右下角类型角标（由主窗口统一下发）。"""
        flag = bool(enabled)
        self._show_thumbnail_type_badge = flag
        for row in list(self._rows):
            try:
                row.set_show_thumbnail_type_badge(flag)
            except (RuntimeError, AttributeError):
                continue

    def is_show_thumbnail_type_badge(self) -> bool:
        """返回浮窗当前是否显示缩略图右下角类型角标。"""
        return bool(self._show_thumbnail_type_badge)

    def set_snap_enabled(self, enabled: bool) -> None:
        """开关贴边吸附（关闭后仍会把窗口完整夹回屏内）。

        Args:
            enabled: True 启用四边吸附，False 仅夹回不吸附。
        """
        self._snap_enabled = bool(enabled)

    def is_snap_enabled(self) -> bool:
        """返回当前是否启用贴边吸附。

        Returns:
            bool: 启用返回 True，禁用返回 False。
        """
        return self._snap_enabled

    def is_snapping(self) -> bool:
        """返回是否有位移动画（夹回 / 吸附 / 展开重定位）在途。

        Returns:
            bool: 动画运行中返回 True，否则 False。
        """
        anim = self._move_anim
        return (
            anim is not None
            and anim.state() == QAbstractAnimation.State.Running
        )

    def moveEvent(self, event: QMoveEvent) -> None:
        """窗口移动后同步底层亚克力位置并重启静默定时器（拖动中与程序化移动期间抑制）。"""
        super().moveEvent(event)
        self._sync_window_region()
        if self._internal_moving or self._geometry_anim_active or self._in_system_move:
            return
        self._settle_timer.start(SETTLE_DELAY_MS)

    @staticmethod
    def _is_left_mouse_button_down() -> bool:
        """实时查询鼠标左键是否处于按下状态。

        Windows 上使用 ``GetAsyncKeyState(VK_LBUTTON)`` 读取真实硬件按键
        状态，避免 ``startSystemMove()`` 吞掉 ``WM_LBUTTONUP`` 后导致
        ``QApplication.mouseButtons()`` 缓存滞留、误拦住松手后的归位动画。
        """
        if sys.platform == "win32":
            try:
                return bool(ctypes.windll.user32.GetAsyncKeyState(0x01) & 0x8000)
            except (AttributeError, OSError):
                pass
        return bool(QApplication.mouseButtons() & Qt.LeftButton)

    def _settle_and_snap(self, *, from_exit_move: bool = False) -> None:
        """完全松手后：先完整夹回屏内，再按阈值四边吸附，最后平滑位移。"""
        if self._internal_moving or self._in_system_move:
            return
        # 非系统退出拖动路径下，实时检查物理鼠标左键（绝不依赖 Qt 滞留缓存）。
        if not from_exit_move and self._is_left_mouse_button_down():
            return
        screen = QApplication.screenAt(self.frameGeometry().center())
        if screen is None:
            screen = self.screen() or QApplication.primaryScreen()
        avail = screen_work_area(screen)
        if not avail.isValid():
            return
        width = self.width()
        height = self.height()

        # 1) 先完整夹回可用区（右 / 下用包含式边界 avail.right()/bottom()）。
        x = max(avail.left(), min(self.x(), avail.right() - width + 1))
        y = max(avail.top(), min(self.y(), avail.bottom() - height + 1))

        # 2) 再按阈值吸附四条边（左 / 上吸到 left/top + INSET，
        #    右 / 下使右 / 下缘落在 right/bottom - INSET）。
        if self._snap_enabled:
            if x - avail.left() <= SNAP_THRESHOLD:
                x = avail.left() + INITIAL_INSET
            elif avail.right() - (x + width - 1) <= SNAP_THRESHOLD:
                x = avail.right() - INITIAL_INSET - width + 1
            if y - avail.top() <= SNAP_THRESHOLD:
                y = avail.top() + INITIAL_INSET
            elif avail.bottom() - (y + height - 1) <= SNAP_THRESHOLD:
                y = avail.bottom() - INITIAL_INSET - height + 1

        self._animate_move(QPoint(x, y))

    def _animate_move(self, target: QPoint) -> None:
        """以平滑缓出（无弹性过冲）把窗口移动到 ``target``（尺寸不变）。"""
        if target == self.pos():
            return
        self._settle_timer.stop()
        self._stop_move_animation()
        anim = self._new_style_animation(
            b"pos",
            duration_ms=SNAP_ANIM_DURATION_MS,
            easing=QEasingCurve.OutCubic,
        )
        anim.setStartValue(self.pos())
        anim.setEndValue(target)
        anim.finished.connect(self._on_move_animation_finished)
        self._move_anim = anim
        self._internal_moving = True
        anim.start()

    def _on_move_animation_finished(self) -> None:
        """位移动画自然结束回调：复位程序化移动标志。"""
        self._internal_moving = False

    def _stop_move_animation(self) -> None:
        """停止并销毁在途位移动画，复位程序化移动标志。

        ``QAbstractAnimation.stop()`` 不发射 ``finished``，故标志须手工复位。
        """
        anim = self._move_anim
        self._move_anim = None
        if anim is not None:
            try:
                anim.stop()
            except RuntimeError:
                pass
            anim.deleteLater()
        self._internal_moving = False

_DRAG_SOURCE_DIM_OPACITY = 0.35
"""float: 卡片拖出进行中，列表原位保留占位卡片的压暗透明度。"""

_DRAG_PREVIEW_OPACITY = 0.88
"""float: 跟随鼠标指针移动的卡片拖拽快照透明度。"""

_POOL_CARD_SIZE_OVERRIDES = {
    "padding": 8,
    "gap": 10,
    "radius": _ROW_RADIUS,
    "media_size": 40,
    "icon_size": 22,
    "title_size": 10,
    "title_weight": 500,
    "subtitle_size": 9,
    "subtitle_weight": 400,
    "text_width": 80,
}


class _PoolItemRow(StyledInfoCard):
    """浮窗展开列表中的单个文件卡片（直接复用 ``StyledInfoCard`` 与文件池能力）。

    复用 ``StyledInfoCard`` 的全部自绘、主题配色、悬停动画、圆角、tooltip
    以及 ``card_opacity`` / ``x_offset`` 进出动画属性，并直接复用文件池的
    右侧 hover 操作按钮（重命名 / 移除）与待删除二次确认视觉态；本子类仅补充：

    * 从 ``file_info`` 适配标题 / 文件大小副标题与 ``FileIconManager`` 图标；
    * 按住左键移动超阈值时委托给 :class:`FloatingPoolWindow` 启动拖出复制；
    * 消费右键菜单事件，使单个卡片右键用于两次删除确认而不弹出浮窗菜单。
    """

    def __init__(
        self,
        file_info: dict,
        parent: Optional[QWidget] = None,
        *,
        on_rename: Optional[Callable[[str], None]] = None,
        on_remove: Optional[Callable[[str], None]] = None,
        on_right_click: Optional[Callable[[str], None]] = None,
    ) -> None:
        self.file_info = file_info
        self.path = str(file_info.get("path") or "")
        self._press_pos: Optional[QPoint] = None
        super().__init__(
            layout_mode="horizontal",
            title=self._display_name(),
            subtitle=StagingPoolService.format_file_size(file_info.get("size")),
            desc="",
            overlay_enabled=True,
            size_overrides=_POOL_CARD_SIZE_OVERRIDES,
            parent=parent,
        )
        self.set_file_path(self.path)
        self.setFixedHeight(_ROW_HEIGHT)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        self.setCursor(Qt.OpenHandCursor)
        FilePoolLayout.populate_card_actions(
            self,
            self.path,
            on_rename=on_rename,
            on_remove=on_remove,
        )
        if on_right_click is not None:
            self.right_clicked.connect(on_right_click)
        self.refresh_icon()

    def _display_name(self) -> str:
        """返回条目显示名：``display_name`` → ``name`` → 路径 basename。"""
        return str(
            self.file_info.get("display_name")
            or self.file_info.get("name")
            or os.path.basename(self.path)
        )

    def update_item_data(self, file_info: dict) -> None:
        """增量更新条目元信息（复用现有卡片实例，避免闪烁重建）。"""
        self.file_info = file_info
        new_title = self._display_name()
        new_sub = StagingPoolService.format_file_size(file_info.get("size"))
        if new_title != self._title:
            self.set_title(new_title)
        if new_sub != self._subtitle:
            self.set_subtitle(new_sub)

    def _load_icon(self) -> Optional[QPixmap]:
        """加载条目图标（与主池卡片同管线的 ``FileIconManager``）。"""
        try:
            if not self.path:
                return None
            from sopeek.services.file_icon_manager import FileIconManager

            dpr = float(self.devicePixelRatioF())
            if dpr <= 0:
                dpr = 1.0
            pixmap = FileIconManager().get_icon_pixmap(self.file_info, 40, dpr)
            if pixmap is not None and not pixmap.isNull():
                return pixmap
        except Exception as exc:
            debug(f"浮窗条目图标生成失败（回退占位）：{exc}")
        return None

    def refresh_icon(self) -> None:
        """按当前主题重取并回填图标（及缩略图右下角类型角标）到媒体区。"""
        pixmap = self._load_icon()
        badge_pixmap = None
        if pixmap is not None and not pixmap.isNull():
            self.set_media_pixmap(pixmap)
            try:
                if self.path:
                    from sopeek.services.file_icon_manager import FileIconManager

                    dpr = float(self.devicePixelRatioF())
                    if dpr <= 0:
                        dpr = 1.0
                    fim = FileIconManager()
                    if fim.is_thumbnail_loaded(self.file_info, 40, dpr):
                        candidate = fim.get_type_icon_pixmap(
                            self.file_info, 40, dpr
                        )
                        if candidate is not None and not candidate.isNull():
                            badge_pixmap = candidate
            except Exception as exc:  # noqa: BLE001
                debug(f"浮窗缩略图类型角标获取失败（忽略）：{exc}")
        else:
            self.set_media_pixmap(None)
        self.set_media_badge_pixmap(badge_pixmap)
        self.update()

    # ── 拖出手势 ────────────────────────────────────────────────

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """左键按下记录拖出起点；其余按钮交回 ``StyledInfoCard``。"""
        if event.button() == Qt.LeftButton:
            self._press_pos = event.position().toPoint()
            self.setCursor(Qt.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        """按住左键移动超阈值 → 委托窗口启动拖出复制。"""
        if self._press_pos is not None and (event.buttons() & Qt.LeftButton):
            moved = (
                event.position().toPoint() - self._press_pos
            ).manhattanLength()
            if moved > QApplication.startDragDistance():
                hotspot = QPoint(self._press_pos)
                self._press_pos = None
                self.setCursor(Qt.OpenHandCursor)
                window = self.window()
                if isinstance(window, FloatingPoolWindow):
                    window._start_item_drag(self.path, hotspot=hotspot)
                event.accept()
                return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        """释放清空拖出起点并恢复手型光标。"""
        self._press_pos = None
        self.setCursor(Qt.OpenHandCursor)
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:
        """消费文件卡片右键菜单事件，避免冒泡触发浮窗全局右键菜单。"""
        event.accept()


class _EmptyState(QWidget):
    """展开态空池引导：自绘拖放图标 + 两级文案（与面板同色阶）。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """构造空态控件。

        Args:
            parent: 父控件（通常为 ``_rows_container``）。
        """
        super().__init__(parent)
        self.setMinimumHeight(140)
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Expanding)

    def sizeHint(self) -> QSize:
        """返回空态控件的建议尺寸。

        ``_rows_layout`` 开了 ``SetMinAndMaxSize``，容器的最大高度即布局 size
        hint；返回固定高度才能让空态在列表区里垂直居中，而不是被锁在顶部。

        Returns:
            QSize: 建议尺寸（高度足以容纳图标 + 两级文案并留出上留白）。
        """
        return QSize(200, 260)

    def paintEvent(self, event: QPaintEvent) -> None:
        """绘制居中的柔和圆形图标底盘与两级引导文案（无外框与底色填充）。

        Args:
            event: 绘制事件（未直接使用）。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        painter.setRenderHint(QPainter.TextAntialiasing, True)
        width = float(self.width())
        height = float(self.height())
        center_y = height / 2.0

        # 居中圆形图标底盘
        circle_d = 46.0
        circle_rect = QRectF(
            (width - circle_d) / 2.0,
            center_y - 60.0,
            circle_d,
            circle_d,
        )
        painter.setPen(Qt.NoPen)
        painter.setBrush(tm.alpha_of(tm.accent, 14))
        painter.drawEllipse(circle_rect)

        side = 24.0
        render_svg_icon(
            painter,
            "land",
            QRectF(
                circle_rect.center().x() - side / 2.0,
                circle_rect.center().y() - side / 2.0,
                side,
                side,
            ),
            tm.accent_text,
        )

        painter.setFont(_ui_font(12, QFont.Weight.Medium))
        painter.setPen(tm.text)
        painter.drawText(
            QRectF(12.0, center_y - 2.0, max(10.0, width - 24.0), 20.0),
            Qt.AlignCenter,
            EMPTY_HINT_TEXT,
        )

        painter.setFont(_ui_font(10))
        painter.setPen(tm.text_hint)
        painter.drawText(
            QRectF(12.0, center_y + 20.0, max(10.0, width - 24.0), 18.0),
            Qt.AlignCenter,
            EMPTY_HINT_SUB_TEXT,
        )
        painter.end()
