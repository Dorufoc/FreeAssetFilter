"""
图片预览器布局 — 顶栏（48px 固定高度）+ 内容区（自适应拉伸）
"""

import sys
from pathlib import Path
from typing import Any, List, Optional

# 短路径导入（components.* / theme.*）的 sys.path 由 sopeek.ui 包统一注入，
# 见 sopeek/ui/__init__.py；此处不再按目录层级手工计算。
import sopeek.ui  # noqa: F401  (副作用：把 sopeek/ui 加入 sys.path)

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QFrame, QLabel, QApplication,
    QPushButton, QStackedLayout, QGraphicsView, QGraphicsScene,
    QGraphicsProxyWidget,
)
from PySide6.QtCore import Qt, Signal, QEvent, QPoint, QPointF, QRect, QRectF, QSize, QSizeF, QTimer
from PySide6.QtGui import QFont, QPixmap, QWheelEvent, QPainter, QPen, QColor, QPaintEvent, QMouseEvent, QAction, QTransform, QMovie

from shiboken6 import isValid

from theme import tm
from components.styled_button import StyledButton
from components.styled_context_menu import StyledContextMenu, show_context_menu
from components.styled_floating_panel import FloatingPanel
from components.styled_loading import StyledLoading
from layout.preview.fullscreen_host import PreviewFullscreenHost
from layout.preview.preview_toolbar import PreviewToolbarFrame
from sopeek._paths import icons_dir
from sopeek.services.image_decode_worker import ImageDecodeWorker
from sopeek.services.image_decoder_service import ImageDecoderService
from sopeek.ui.components.styled_scroll_area import StyledScrollBar
from sopeek.ui.components.styled_slider import StyledSlider
from sopeek.ui.theme.app_stylesheet import register_widget_qss


# ── 卡死解码 worker 的退休槽 ──────────────────────────────────────────────
# rawpy/LibRaw 等原生解码不可中断：ImageDecodeWorker.cancel() 等待超时后
# 线程可能仍在运行。运行中的 QThread 一旦被 Python 或 deleteLater 销毁会
# 直接崩溃，因此统一保留模块级引用，待其 finished 后移除（随后由 worker
# 自身的 finished → deleteLater 链路完成释放）。
_RETIRED_DECODE_WORKERS: List[ImageDecodeWorker] = []


def _retire_decode_worker(worker: ImageDecodeWorker) -> None:
    """把卡在原生调用的解码 worker 放入退休槽，线程结束后自动释放。

    Args:
        worker: 取消后仍在运行的 ``ImageDecodeWorker``。
    """
    _RETIRED_DECODE_WORKERS.append(worker)

    def _release(w: ImageDecodeWorker = worker) -> None:
        try:
            _RETIRED_DECODE_WORKERS.remove(w)
        except ValueError:
            pass

    if isValid(worker):
        worker.finished.connect(_release)


class _StyledHScrollBar(StyledScrollBar):
    """横向样式滚动条，修正 sizeHint 高度为 12px，避免 QGraphicsView 预留 100px 空白。"""
    def __init__(self, parent=None):
        super().__init__(orientation=Qt.Horizontal, parent=parent)
    def sizeHint(self):
        return QSize(100, 12)


class _ZoomPopup(FloatingPanel):
    """缩放弹出面板：含横向滑动条 + StyledButton 显示百分比。"""

    POPUP_WIDTH = 220
    POPUP_HEIGHT = 48

    def __init__(self, parent=None):
        # 以调用方（预览器布局）为真实 Qt 父级：弹窗成为主窗口的 owned tool
        # 窗口，层级恒在主窗口之上；预览器销毁时弹窗随子对象一起销毁，
        # 避免残留悬浮窗口与多实例问题。
        super().__init__(parent, radius=8, padding=8)
        self._parent_layout = parent

        # 内容
        self._zoom_value = 100  # 百分比（100 = 自适应）

        layout = QHBoxLayout(self)
        layout.setContentsMargins(self._padding, self._padding, self._padding, self._padding)
        layout.setSpacing(8)

        # 百分比按钮（点击重置100%）
        self._pct_btn = StyledButton("100%", variant="ghost", size="sm")
        self._pct_btn.setFixedHeight(28)
        self._pct_btn.clicked.connect(self._reset_zoom)
        layout.addWidget(self._pct_btn)

        # 横向滑动条
        self._slider = StyledSlider(value=0.5, size="sm", orientation=Qt.Horizontal)
        self._slider.setFixedWidth(140)
        self._slider.value_changed.connect(self._on_slider_changed)
        layout.addWidget(self._slider)

    def _target_rect(self, anchor: QPoint) -> QRect:
        """计算弹窗最终矩形：以锚点（按钮下缘中心）为水平中心向下展开，
        贴近屏幕底边时上翻。"""
        pw = self.POPUP_WIDTH
        ph = self.POPUP_HEIGHT
        layout = self._parent_layout
        dpi = getattr(layout, "_dpi_scale", 1.0) if layout is not None else 1.0
        margin = max(4, round(6 * dpi))
        x = anchor.x() - pw // 2
        y = anchor.y() + margin

        screen = QApplication.primaryScreen()
        if screen is not None:
            sg = screen.availableGeometry()
            x = max(sg.x() + 8, min(x, sg.right() - pw - 8))
            if y + ph > sg.bottom() - 8:
                y = anchor.y() - ph - margin
        return QRect(x, y, pw, ph)

    def show_animated(self, anchor: QPoint):
        """从按钮下缘中心向下展开，弹窗与按钮水平居中对齐。"""
        self._show_at_rect(self._target_rect(anchor))

    def reposition(self, anchor_br: QPoint) -> None:
        """主窗口移动时把弹窗重新贴到当前锚点（不重播展开动画）。"""
        super().reposition(self._target_rect(anchor_br))

    def _on_slider_changed(self, val: float):
        """滑动条 0.0~1.0 → 缩放 50%~500%"""
        pct = 50 + int(val * 450)
        self._zoom_value = max(50, min(500, pct))
        self._pct_btn.setText(f"{self._zoom_value}%")
        if self._parent_layout and hasattr(self._parent_layout, '_apply_zoom_pct'):
            self._parent_layout._apply_zoom_pct(self._zoom_value)

    def _reset_zoom(self):
        self._zoom_value = 100
        self._pct_btn.setText("100%")
        self._slider.value = (100 - 50) / 450.0
        if self._parent_layout and hasattr(self._parent_layout, '_fit_to_view'):
            self._parent_layout._fit_to_view()

    def sync_from_renderer(self) -> None:
        """从当前缩放百分比同步滑条位置和百分比显示。"""
        layout = self._parent_layout
        if layout is None:
            return
        pct = getattr(layout, '_zoom_pct', 100)
        pct = max(50, min(500, pct))
        self._zoom_value = pct
        self._pct_btn.setText(f"{pct}%")
        val = (pct - 50) / 450.0
        self._slider.value = val


class _ColorPickerOverlay(QWidget):
    """取色器覆盖层：贯穿视口的虚线十字 + 浮动色彩卡片（由 eventFilter 驱动更新）。"""

    def __init__(self, viewport, image_view, pixmap_item, picker_owner):
        super().__init__(viewport)
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)  # 透传鼠标事件到 viewport
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setMouseTracking(True)
        self.setVisible(False)

        self._image_view = image_view
        self._pixmap_item = pixmap_item
        self._owner = picker_owner
        self._mouse_pos = QPoint()
        self._pixel_color = QColor(255, 255, 255)
        self._has_color = False

    def set_mouse_pos(self, pos: QPoint, color: QColor) -> None:
        """更新鼠标位置和像素颜色。"""
        self._mouse_pos = pos
        self._pixel_color = color
        self._has_color = True
        self.update()

    def clear(self) -> None:
        """清除取色显示。"""
        self._has_color = False
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        if not self._has_color:
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)

        w, h = self.width(), self.height()
        cx, cy = self._mouse_pos.x(), self._mouse_pos.y()

        # Crosshair shadow
        p.setPen(QPen(QColor(0, 0, 0, 80), 1, Qt.DashLine))
        p.drawLine(0, cy + 1, w, cy + 1)
        p.drawLine(cx + 1, 0, cx + 1, h)

        # Dashed crosshair
        p.setPen(QPen(QColor(255, 255, 255), 1, Qt.DashLine))
        p.drawLine(0, cy, w, cy)
        p.drawLine(cx, 0, cx, h)

        # Center dot
        p.setPen(Qt.NoPen)
        p.setBrush(QColor(255, 255, 255))
        p.drawEllipse(QPointF(cx, cy), 2.5, 2.5)

        # Floating color card
        card_w, card_h = 148, 72
        card_x = cx + 16
        card_y = cy - card_h - 8
        if card_x + card_w > w:
            card_x = cx - card_w - 16
        if card_y < 4:
            card_y = cy + 8

        # Card background
        p.setPen(QPen(QColor(120, 120, 120), 1))
        p.setBrush(QColor(25, 25, 25, 220))
        p.drawRoundedRect(card_x, card_y, card_w, card_h, 6, 6)

        # Color swatch
        bs = 24
        bx = card_x + 8
        by = card_y + 6
        p.setPen(QPen(QColor(80, 80, 80), 1))
        p.setBrush(self._pixel_color)
        p.drawRoundedRect(bx, by, bs, bs, 4, 4)

        # Hex text
        p.setPen(Qt.white)
        font = QFont("Consolas", 12, QFont.Bold)
        p.setFont(font)
        hex_text = self._pixel_color.name().upper()
        p.drawText(QRect(bx + bs + 8, card_y + 2, card_w - bs - 20, 32), Qt.AlignVCenter | Qt.AlignLeft, hex_text)

        # Hint text
        p.setPen(QColor(180, 180, 180))
        hint_font = QFont("Microsoft YaHei UI", 9)
        p.setFont(hint_font)
        hint = "左键复制十六进制色值\n右键查看更多选项"
        p.drawText(QRect(card_x + 8, card_y + 36, card_w - 16, 30), Qt.AlignLeft | Qt.AlignTop, hint)

        p.end()


class ImagePreviewerLayout(QWidget):
    """
    图片预览器布局

    顶栏固定 48px（与 PDF 预览器顶栏高度一致），用于放置一排操作按钮；
    其余区域为内容区，已接入图片渲染组件（异步解码、缩放/翻转/旋转、取色、全屏）。

    Signals:
        close_requested: 关闭预览请求信号
        file_nav_requested: 请求切换到上/下一个文件（+1 下一个 / -1 上一个），
            由 ``UnifiedPreviewerLayout`` 转发给主窗口与文件选择器。
    """

    close_requested = Signal()
    file_nav_requested = Signal(int)

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        dpi_scale: Optional[float] = None,
        global_font: Optional[QFont] = None,
        settings_manager: Optional[Any] = None,
        standalone: bool = False,
    ) -> None:
        super().__init__(parent)
        self._dpi_scale = dpi_scale or 1.0
        self._global_font = global_font or QFont("Segoe UI", 9)
        self._settings_manager = settings_manager
        self._standalone = standalone

        self._fullscreen: bool = False
        self._fullscreen_host: Optional[PreviewFullscreenHost] = None
        self._current_file: str = ""
        self._zoom_pct: int = 100       # 50-500, 100 = fit to view
        self._base_scale: float = 1.0   # QGraphicsView scale at fit-to-view
        self._zoom_popup: Optional[_ZoomPopup] = None
        # 弹窗外点击手势状态：按下挂起 → 释放时若无窗口拖拽则收起弹窗
        self._popup_press_pending: bool = False
        self._popup_drag_moved: bool = False
        self._rotation: int = 0  # 0, 90, 180, 270
        self._flip_h: bool = False
        self._flip_v: bool = False
        self._is_panning: bool = False
        self._last_pan_pos: QPoint = QPoint()
        self._color_picker_active: bool = False

        # 自适应（fit-to-view）延迟校正状态：
        # 预览器创建/加入布局的时序导致 _fit_to_view 常在 viewport 仍为
        # 默认占位尺寸（未布局）时执行；真实尺寸要等布局激活后才落到
        # QGraphicsView viewport。故所有 refit 都合并延后到事件循环末尾
        # 以真实 viewport 尺寸执行一次，避免打开时按错误尺寸缩放。
        self._fit_pending: bool = False      # 已排队待执行的 refit
        self._fit_in_progress: bool = False  # fitInView 执行中（防重入）
        self._last_fit_vp: tuple = (0, 0)    # 上次 fit 时 viewport 尺寸（同尺寸跳过）
        # 随预览器销毁自动失效的延迟 fit 定时器（避免对象销毁后回调）
        self._fit_timer = QTimer(self)
        self._fit_timer.setSingleShot(True)
        self._fit_timer.setInterval(0)
        self._fit_timer.timeout.connect(self._flush_pending_fit)

        # GIF 动画支持
        self._is_gif_mode: bool = False
        self._gif_proxy_item: Optional[QGraphicsProxyWidget] = None
        self._gif_movie: Optional[QMovie] = None
        self._gif_label: Optional[QLabel] = None
        self._gif_paused: bool = False
        self._gif_was_paused_before_picker: bool = False

        self._decode_worker: Optional[ImageDecodeWorker] = None
        self._current_decode_seq: int = 0

        self._init_ui()
        self._connect_theme()
        # 注册快捷键处理器（区域 preview.image，全屏同样生效）
        self._register_shortcuts()

    # ── 快捷键（注册表驱动） ──────────────────────────────────────────────

    def _register_shortcuts(self) -> None:
        """登记图像预览区域的快捷键处理器。"""
        try:
            from sopeek.core.shortcuts import defer_call, shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.register_many(
                {
                    "preview.image.prev_file": lambda: self.file_nav_requested.emit(-1),
                    "preview.image.next_file": lambda: self.file_nav_requested.emit(+1),
                    "preview.image.zoom_in": lambda: self._zoom_step(+10),
                    "preview.image.zoom_out": lambda: self._zoom_step(-10),
                    "preview.image.zoom_fit": self._fit_to_view,
                    "preview.image.rotate_cw": self._rotate_cw,
                    "preview.image.flip_h": self._toggle_flip_h,
                    "preview.image.flip_v": self._toggle_flip_v,
                    "preview.image.color_picker": self._toggle_color_picker,
                    "preview.image.gif_toggle": self._toggle_gif_playback,
                    "preview.image.fullscreen": lambda: defer_call(self._on_maxsize_toggle),
                },
                owner=self,
            )
        except Exception as exc:  # noqa: BLE001 - 快捷键登记失败不阻塞预览
            from sopeek.utils.app_logger import warning

            warning(f"图像预览器快捷键登记失败: {exc}")

    def _unregister_shortcuts(self) -> None:
        """注销本预览器登记的快捷键处理器（幂等）。"""
        try:
            from sopeek.core.shortcuts import shortcut_dispatcher

            shortcut_dispatcher().handlers.unregister_owner(self)
        except Exception:  # noqa: BLE001 - 清理阶段忽略
            pass

    def _zoom_step(self, delta: int) -> None:
        """``+`` / ``-``：缩放 ±10%（钳制 50%–500%，与 Ctrl+滚轮同口径）。

        Args:
            delta: 百分比增量（+10 / -10）。
        """
        new_pct = max(50, min(500, int(self._zoom_pct) + int(delta)))
        if new_pct != self._zoom_pct:
            self._apply_zoom_pct(new_pct)

    def _init_ui(self) -> None:
        """初始化顶栏 + 内容区布局。"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶栏（固定高度 48px，与 PDF 预览器一致）
        self._top_bar = PreviewToolbarFrame()
        self._top_bar.setObjectName("ImagePreviewerTopBar")
        self._top_bar.setFixedHeight(48)
        self._build_top_bar()
        layout.addWidget(self._top_bar)

        # 内容区（自适应拉伸）— 使用 QStackedLayout
        # index 0 = 图片内容区（空，留待后续）
        # index 1 = 覆盖层（未加载时显示 + standalone 的"选择文件"按钮）
        self._content_area = QFrame()
        self._content_area.setObjectName("ImagePreviewerContent")
        self._content_stack = QStackedLayout(self._content_area)
        self._content_stack.setContentsMargins(0, 0, 0, 0)

        # ── index 0：图片预览区 (QGraphicsView + QGraphicsScene) ──
        self._image_view = QGraphicsView()
        self._image_view.setObjectName("ImagePreviewerView")
        self._image_view.setRenderHint(QPainter.SmoothPixmapTransform)
        self._image_view.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self._image_view.setResizeAnchor(QGraphicsView.AnchorUnderMouse)
        self._image_view.setViewportUpdateMode(QGraphicsView.SmartViewportUpdate)
        # 背景透明：与文本预览器一致，让下层面板填充色透出（不涂 tm.surface 深色块）。
        # QAbstractScrollArea 的 viewport 默认按 palette 自绘底色，须显式关闭。
        register_widget_qss(self._image_view,("background: transparent; border: none;"))
        self._image_view.setAutoFillBackground(False)
        self._image_view.viewport().setAutoFillBackground(False)
        self._image_view.setFrameShape(QFrame.NoFrame)

        # 使用 StyledScrollBar 替换默认滚动条
        self._vbar = StyledScrollBar(orientation=Qt.Vertical)
        self._vbar.setMaximumWidth(12)
        self._image_view.setVerticalScrollBar(self._vbar)

        self._hbar = _StyledHScrollBar()
        self._image_view.setHorizontalScrollBar(self._hbar)

        # 安装事件过滤器拦截滚轮/鼠标事件
        self._image_view.viewport().installEventFilter(self)
        self._image_view.viewport().setCursor(Qt.OpenHandCursor)

        self._image_scene = QGraphicsScene(self._image_view)
        self._image_scene.setBackgroundBrush(Qt.NoBrush)  # 不画场景底色，透出下层
        self._image_view.setScene(self._image_scene)

        self._pixmap_item = self._image_scene.addPixmap(QPixmap())
        self._content_stack.addWidget(self._image_view)

        # ── 取色器覆盖层（默认隐藏）──
        self._color_picker_overlay = _ColorPickerOverlay(self._image_view.viewport(), self._image_view, self._pixmap_item, self)
        self._image_view.viewport().setFocusPolicy(Qt.StrongFocus)

        # ── index 1：覆盖层（未加载文件时显示）──
        self._overlay = QWidget()
        self._overlay.setObjectName("ImagePreviewerOverlay")
        overlay_layout = QVBoxLayout(self._overlay)
        overlay_layout.setAlignment(Qt.AlignCenter)
        overlay_layout.setSpacing(16)

        # 加载圆环（仅读取/解码中显示；错误/空态隐藏）
        self._loading_spinner = StyledLoading(size="lg")
        self._loading_spinner.setVisible(False)
        overlay_layout.addWidget(self._loading_spinner, 0, Qt.AlignCenter)

        # 提示文字
        self._placeholder = QLabel("选择图片文件开始预览")
        self._placeholder.setAlignment(Qt.AlignCenter)
        register_widget_qss(self._placeholder,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        overlay_layout.addWidget(self._placeholder)

        # "选择文件"按钮（仅 standalone 模式）
        self._browse_btn: Optional[QPushButton] = None
        if self._standalone:
            self._browse_btn = QPushButton("选择图片文件")
            self._browse_btn.setFixedSize(160, 40)
            self._browse_btn.setCursor(Qt.PointingHandCursor)
            self._browse_btn.clicked.connect(self._on_browse_file)
            self._style_browse_button()
            overlay_layout.addWidget(self._browse_btn, alignment=Qt.AlignCenter)

        self._content_stack.addWidget(self._overlay)

        # 初始显示覆盖层（index 1）
        self._content_stack.setCurrentIndex(1)

        layout.addWidget(self._content_area, stretch=1)

        # Wire toolbar buttons
        self._zoom_btn.clicked.connect(self._on_zoom_clicked)
        self._maxsize_btn.clicked.connect(self._on_maxsize_toggle)

        # 应用级事件过滤：缩放弹窗的外部点击关闭 / 主窗口移动时跟随锚点
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def _build_top_bar(self) -> None:
        """构建顶栏（参考 Windows 照片查看器功能栏布局）。

        中部功能组：翻转 / 旋转 / 取色 / GIF 播放 + 缩放；最右：全屏。
        """
        # 中部左段：水平翻转
        flip_h_icon = str(icons_dir() / "horizontalflip.svg")
        self._flip_h_btn = StyledButton("", variant="ghost", size="sm", icon=flip_h_icon)
        self._flip_h_btn.setFixedSize(32, 32)
        self._flip_h_btn.setToolTip("水平翻转")
        self._flip_h_btn.clicked.connect(self._toggle_flip_h)
        self._top_bar.add_leading(self._flip_h_btn)

        # 中部左段：垂直翻转
        flip_v_icon = str(icons_dir() / "verticalflip.svg")
        self._flip_v_btn = StyledButton("", variant="ghost", size="sm", icon=flip_v_icon)
        self._flip_v_btn.setFixedSize(32, 32)
        self._flip_v_btn.setToolTip("垂直翻转")
        self._flip_v_btn.clicked.connect(self._toggle_flip_v)
        self._top_bar.add_leading(self._flip_v_btn)

        # 中部左段：旋转
        rotate_icon = str(icons_dir() / "rotate.svg")
        self._rotate_btn = StyledButton("", variant="ghost", size="sm", icon=rotate_icon)
        self._rotate_btn.setFixedSize(32, 32)
        self._rotate_btn.setToolTip("顺时针旋转 90°")
        self._rotate_btn.clicked.connect(self._rotate_cw)
        self._top_bar.add_leading(self._rotate_btn)

        # 中部左段：取色器（紧挨旋转按钮右侧）
        colorpicker_icon = str(icons_dir() / "colorpicker.svg")
        self._colorpicker_btn = StyledButton("", variant="ghost", size="sm", icon=colorpicker_icon)
        self._colorpicker_btn.setFixedSize(32, 32)
        self._colorpicker_btn.setToolTip("取色")
        self._colorpicker_btn.clicked.connect(self._toggle_color_picker)
        self._top_bar.add_leading(self._colorpicker_btn)

        # 居中：GIF 播放/暂停按钮（默认隐藏，GIF 加载后显示；永不折叠）
        pause_icon_path = str(icons_dir() / "pause.svg")
        play_icon_path = str(icons_dir() / "play.svg")
        self._gif_pause_icon_path = pause_icon_path
        self._gif_play_icon_path = play_icon_path
        self._gif_play_btn = StyledButton("", variant="ghost", size="sm", icon=pause_icon_path)
        self._gif_play_btn.setFixedSize(32, 32)
        self._gif_play_btn.setToolTip("暂停")
        self._gif_play_btn.clicked.connect(self._toggle_gif_playback)
        self._gif_play_btn.hide()
        self._top_bar.set_info_widget(self._gif_play_btn)

        # 中部右段：缩放
        zoom_icon = str(icons_dir() / "zoom.svg")
        self._zoom_btn = StyledButton("", variant="ghost", size="sm", icon=zoom_icon)
        self._zoom_btn.setFixedSize(32, 32)
        self._zoom_btn.setToolTip("缩放")
        self._top_bar.add_trailing(self._zoom_btn)

        # 折叠优先级：次要功能先收进「更多」菜单（取色 → 翻转 → 缩放 → 旋转）
        self._top_bar.set_overflow_priority([
            self._colorpicker_btn,
            self._flip_v_btn,
            self._flip_h_btn,
            self._zoom_btn,
            self._rotate_btn,
        ])

        # 最右：全屏按钮
        self._maxsize_icon_path = str(icons_dir() / "maxsize.svg")
        self._minisize_icon_path = str(icons_dir() / "minisize.svg")
        self._maxsize_btn = StyledButton("", variant="ghost", size="sm", icon=self._maxsize_icon_path)
        self._maxsize_btn.setFixedSize(32, 32)
        self._maxsize_btn.setToolTip("最大化")
        self._top_bar.add_right(self._maxsize_btn)

    # ── 公共 API ──

    def _show_loading(self, text: str) -> None:
        """显示加载覆盖页（圆环 + 状态文本）。"""
        self._placeholder.setText(text)
        self._loading_spinner.setVisible(True)
        self._content_stack.setCurrentIndex(1)

    def _hide_loading(self) -> None:
        """隐藏加载圆环（内容页/错误页自行切换）。"""
        self._loading_spinner.setVisible(False)

    def _show_error(self, text: str) -> None:
        """显示错误提示（隐藏圆环）。"""
        self._loading_spinner.setVisible(False)
        self._placeholder.setText(text)
        self._content_stack.setCurrentIndex(1)

    def set_file(self, file_path: str) -> bool:
        """加载并显示图片文件（解析/解码全部在后台执行）。

        标准格式（jpg/png/bmp/tiff/webp/svg/ico）与复杂格式
        （RAW/HEIF/AVIF/PSD）统一经 ``ImageDecodeWorker`` 后台解码；
        GIF 通过 ``QTimer.singleShot`` 延后一帧加载，保证圆环先绘制。

        Args:
            file_path: 图片文件路径

        Returns:
            bool: 是否受理加载请求（缺失/不支持格式返回 False）
        """
        if not file_path:
            return False

        # 切换文件前收起缩放弹窗，避免残留旧文件的缩放状态
        self._close_zoom_popup()

        # 新文件内容就位前重置 fit 去重标记，确保下方加载流程必然执行一次自适应
        self._last_fit_vp = (0, 0)

        # 加载新文件时退出取色模式
        self._color_picker_active = False
        if hasattr(self, '_color_picker_overlay'):
            self._color_picker_overlay.setVisible(False)
        # 切换文件时清理 GIF 模式
        if self._is_gif_mode:
            self._clear_gif()

        # 每次切换先递增序号：旧 worker 的迟到结果一律丢弃
        self._current_decode_seq += 1
        seq = self._current_decode_seq
        self._cancel_decode_worker()

        suffix = Path(file_path).suffix.lower()

        if not Path(file_path).is_file():
            self._show_error(f"无法加载图片：文件不存在\n{file_path}")
            return False

        if suffix == '.gif':
            self._show_loading("正在加载 GIF…")
            QTimer.singleShot(
                0, self, lambda p=file_path, s=seq: self._load_gif(p, s)
            )
            return True

        if suffix in ImageDecoderService.STANDARD_FORMATS:
            self._show_loading("正在解码图片…")
            self._start_decode(
                file_path, seq, ImageDecoderService.decode_standard_to_qimage
            )
            return True

        if ImageDecoderService.is_complex_format(suffix):
            self._show_loading("正在解码图片…")
            self._start_decode(
                file_path, seq, ImageDecoderService.decode_to_qimage
            )
            return True

        self._show_error(f"不支持该图片格式（格式：{suffix}）")
        return False

    def _start_decode(
        self,
        file_path: str,
        seq: int,
        decoder: Any,
    ) -> None:
        """投递图片解码 worker。

        Args:
            file_path: 图片文件路径。
            seq: 解码序号（用于丢弃迟到结果）。
            decoder: 解码函数（标准格式/复杂格式各自注入）。
        """
        worker = ImageDecodeWorker(file_path, decoder=decoder)
        worker.decoded.connect(
            lambda qimage, path, s=seq: self._on_decoded(qimage, path, s)
        )
        worker.failed.connect(
            lambda err, s=seq: self._on_decode_failed(err, s)
        )
        # 线程结束后清理引用，避免 cleanup 时访问已删除的 C++ 对象
        worker.finished.connect(
            lambda w=worker: self._on_decode_worker_finished(w)
        )
        worker.finished.connect(worker.deleteLater)
        worker.start_with_timeout()
        self._decode_worker = worker

    def _on_decode_worker_finished(self, worker: ImageDecodeWorker) -> None:
        """解码线程结束：若仍是当前 worker 则清空引用。"""
        if self._decode_worker is worker:
            self._decode_worker = None

    # ── GIF 动画方法 ──

    def _load_gif(self, file_path: str, seq: int) -> bool:
        """加载并播放 GIF 动画（通过 QGraphicsProxyWidget 嵌入 QLabel+QMovie）。

        Args:
            file_path: GIF 文件路径
            seq: 加载序号（与当前序号不符时丢弃）

        Returns:
            bool: 是否加载成功
        """
        if seq != self._current_decode_seq:
            return False
        self._clear_gif()

        movie = QMovie(file_path)
        if not movie.isValid():
            self._show_error("无法加载GIF文件")
            return False

        # 先获取 GIF 第一帧尺寸，确保 QLabel 尺寸正确
        movie.jumpToFrame(0)
        frame_size = movie.currentPixmap().size()
        if not frame_size.isValid():
            self._show_error("无法获取GIF尺寸")
            return False

        # 直接把 QMovie 帧绘制到 QGraphicsPixmapItem，移除 QGraphicsProxyWidget
        # 代理离屏同步层与额外事件转发开销。
        self._pixmap_item.setVisible(True)
        self._pixmap_item.setPixmap(movie.currentPixmap())
        movie.frameChanged.connect(self._on_gif_frame_changed)
        movie.start()  # 自动播放
        # 显示暂停按钮（默认播放状态）
        self._gif_play_btn.show()
        self._gif_play_btn.set_svg_icon(self._gif_pause_icon_path)
        self._gif_play_btn.setToolTip("暂停")
        self._gif_paused = False

        # 设置场景矩形为 GIF 实际尺寸，与普通图片的 setSceneRect 行为一致
        self._image_scene.setSceneRect(QRectF(QPointF(0, 0), QSizeF(frame_size)))

        self._gif_movie = movie
        self._gif_label = None
        self._gif_proxy_item = None
        self._is_gif_mode = True
        self._current_file = file_path

        self._fit_to_view()
        self._queue_fit()  # 布局尚未激活时以最终 viewport 尺寸校正
        self._hide_loading()
        self._content_stack.setCurrentIndex(0)
        return True

    def _on_gif_frame_changed(self, _frame_number: int) -> None:
        """GIF 帧更新回调：直接更新 QGraphicsPixmapItem。"""
        if self._gif_movie is not None and self._is_gif_mode:
            pix = self._gif_movie.currentPixmap()
            if not pix.isNull():
                self._pixmap_item.setPixmap(pix)

    def _clear_gif(self) -> None:
        """清理 GIF 资源并恢复 pixmap item。"""
        if self._gif_movie is not None:
            try:
                self._gif_movie.frameChanged.disconnect(self._on_gif_frame_changed)
            except (RuntimeError, TypeError):
                pass
            self._gif_movie.stop()
            self._gif_movie.deleteLater()
            self._gif_movie = None
        if self._gif_proxy_item is not None:
            self._image_scene.removeItem(self._gif_proxy_item)
            self._gif_proxy_item.deleteLater()
            self._gif_proxy_item = None
        self._gif_label = None
        self._gif_play_btn.hide()
        self._pixmap_item.setVisible(True)
        self._is_gif_mode = False
        # 重置旋转/翻转状态
        self._rotation = 0
        self._flip_h = False
        self._flip_v = False
        self._rotate_btn._variant = "ghost"
        self._update_flip_button_style()

    def _toggle_gif_playback(self) -> None:
        """切换 GIF 播放/暂停状态。"""
        if self._gif_movie is None:
            return
        if not self._gif_paused:
            self._gif_movie.setPaused(True)
            self._gif_play_btn.set_svg_icon(self._gif_play_icon_path)
            self._gif_play_btn.setToolTip("播放")
            self._gif_paused = True
        else:
            self._gif_movie.setPaused(False)
            self._gif_play_btn.set_svg_icon(self._gif_pause_icon_path)
            self._gif_play_btn.setToolTip("暂停")
            self._gif_paused = False

    def _on_decoded(self, qimage, file_path: str, seq: int) -> None:
        """异步解码成功回调。

        Args:
            qimage: 解码后的 QImage
            file_path: 原始文件路径
            seq: 解码序列号（用于忽略过期回调）
        """
        if seq != self._current_decode_seq:
            return
        if qimage is None or qimage.isNull():
            self._show_error("解码结果为空")
            return

        pixmap = QPixmap.fromImage(qimage)
        self._pixmap_item.setPixmap(pixmap)
        self._image_scene.setSceneRect(QRectF(pixmap.rect()))

        self._current_file = file_path
        self._fit_to_view()
        self._queue_fit()  # 布局尚未激活时以最终 viewport 尺寸校正
        self._hide_loading()
        self._content_stack.setCurrentIndex(0)

    def _on_decode_failed(self, error_msg: str, seq: int) -> None:
        """异步解码失败回调。

        Args:
            error_msg: 错误消息
            seq: 解码序列号（用于忽略过期回调）
        """
        if seq != self._current_decode_seq:
            return
        self._show_error(f"解码失败: {error_msg}")

    def _cancel_decode_worker(self) -> None:
        """取消当前正在运行的解码 worker（非阻塞，不在 UI 线程 wait）。

        已知限制：rawpy/LibRaw 等原生解码不可中断（见
        ``ImageDecodeWorker.request_cancel``）。取消后若线程仍在运行，
        绝不调用 ``deleteLater()``（销毁运行中的 QThread 会崩溃），而是
        交给模块级退休槽保留引用，待线程自然结束后再删除。
        """
        if self._decode_worker is not None:
            worker = self._decode_worker
            self._decode_worker = None
            if not isValid(worker):
                return
            try:
                worker.decoded.disconnect()
            except (RuntimeError, TypeError):
                pass
            try:
                worker.failed.disconnect()
            except (RuntimeError, TypeError):
                pass
            worker.request_cancel()
            if worker.isRunning():
                _retire_decode_worker(worker)
            else:
                worker.deleteLater()

    def _on_zoom_clicked(self) -> None:
        """缩放按钮点击：展开/收起缩放弹出面板。"""
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.close_animated()
            return
        if self._zoom_popup is None:
            self._zoom_popup = _ZoomPopup(parent=self)
        self._zoom_popup.sync_from_renderer()
        self._zoom_popup.show_animated(self._zoom_anchor_global())

    def _zoom_anchor_global(self) -> QPoint:
        """缩放弹窗锚点：缩放按钮下缘水平中心（屏幕坐标）。

        按钮被折叠进「更多」菜单时退回到「更多」按钮，保证从溢出菜单
        触发时弹窗仍落在按钮附近。
        """
        return self._top_bar.popup_anchor_global(self._zoom_btn)

    def _close_zoom_popup(self) -> None:
        """收起缩放弹窗（带动画；实例保留复用）。"""
        popup = self._zoom_popup
        if popup is None:
            return
        try:
            if popup.isVisible():
                popup.close_animated()
        except RuntimeError:
            self._zoom_popup = None

    def _discard_zoom_popup(self) -> None:
        """销毁缩放弹窗实例（全屏进出等 owner 上下文切换时调用）。

        下一次打开会在当前顶层窗口（全屏宿主或主窗口）下重建，
        保证弹窗原生 owner 指向正确窗口。
        """
        popup = self._zoom_popup
        self._zoom_popup = None
        if popup is not None:
            try:
                popup.close()
                popup.deleteLater()
            except RuntimeError:
                pass

    def _queue_fit(self) -> None:
        """合并延后到事件循环末尾执行一次 fit（等真实 viewport 尺寸生效）。

        预览器在加入宿主布局前尺寸尚未确定（QGraphicsView viewport 仍停留在
        Qt 默认占位几何），此时立即 fit 会按错误尺寸计算基准缩放。所有调用点
        （加载完成 / 控件 resize / viewport resize）统一走到这里，事件循环本
        轮结束时以最终 viewport 尺寸校正一次。
        """
        if self._fit_pending or self._fit_in_progress:
            return
        self._fit_pending = True
        self._fit_timer.start()

    def _flush_pending_fit(self) -> None:
        """执行已排队的 fit；条件不满足（非 fit 模式 / 无图 / 未显示）则放弃。"""
        self._fit_pending = False
        if self._zoom_pct != 100:
            return
        if self._content_stack is None or self._content_stack.currentIndex() != 0:
            return
        if not self._is_gif_mode and self._pixmap_item.pixmap().isNull():
            return
        self._fit_to_view()

    def _fit_to_view(self) -> None:
        """自适应缩放，记录基准缩放作为 100%。

        viewport 未布局（0 尺寸或极小占位几何）时跳过，等待真实 resize
        事件到达后由 _queue_fit 校正，避免把占位尺寸固化为基准缩放。
        """
        if self._fit_in_progress:
            return
        vp = self._image_view.viewport()
        if vp is None:
            return
        vw, vh = vp.width(), vp.height()
        if vw <= 0 or vh <= 0:
            self._last_fit_vp = (0, 0)
            return

        target = self._gif_proxy_item if self._is_gif_mode else self._pixmap_item
        if target is None:
            return
        if not self._is_gif_mode and target.pixmap().isNull():
            return

        if (vw, vh) == self._last_fit_vp and self._zoom_pct == 100:
            # 同尺寸重复触发（滚动条显隐等）直接跳过，防止震荡
            return

        self._fit_in_progress = True
        try:
            self._reset_view()
            self._image_view.fitInView(target, Qt.KeepAspectRatio)
        finally:
            self._fit_in_progress = False
        self._base_scale = self._image_view.transform().m11()
        self._zoom_pct = 100
        self._last_fit_vp = (vw, vh)

        # fit 过程中滚动条显隐等可能再次改变 viewport 尺寸：本次结果已过期，
        # 重新排队以新尺寸校正一次（_fit_in_progress 已复位，可正常入队）
        cur = self._image_view.viewport()
        if cur is not None and (cur.width(), cur.height()) != self._last_fit_vp:
            self._queue_fit()

    def _apply_zoom_pct(self, pct: int) -> None:
        """按百分比（相对 fit_to_view）缩放。"""
        pct = max(50, min(500, pct))
        self._zoom_pct = pct
        if self._base_scale <= 0:
            return
        if not self._is_gif_mode and self._pixmap_item.pixmap().isNull():
            return
        target = self._base_scale * pct / 100.0
        self._reset_view()
        self._image_view.scale(target, target)

        # 缩放弹出面板展开时同步滑块和百分比显示
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.sync_from_renderer()

    def _reset_view(self) -> None:
        """重置视图变换。"""
        self._image_view.resetTransform()

    def _apply_item_transform(self) -> None:
        """组合应用翻转和旋转变换，以图像自身中心为基准轴。"""
        target = self._gif_proxy_item if self._is_gif_mode else self._pixmap_item
        if target is None:
            return

        # 以图像自身 boundingRect 中心为基准轴，而非视口中心
        center = target.boundingRect().center()
        cx, cy = center.x(), center.y()

        # 在图像本地坐标系中组合变换：平移到中心 → 旋转 → 翻转 → 平移回
        t = QTransform()
        t.translate(cx, cy)
        t.rotate(self._rotation)
        if self._flip_h:
            t.scale(-1, 1)
        if self._flip_v:
            t.scale(1, -1)
        t.translate(-cx, -cy)
        target.setTransform(t)

    def _rotate_cw(self) -> None:
        """图片顺时针旋转 90°，以视口预览区域中心为锚点。"""
        self._rotation = (self._rotation + 90) % 360
        self._rotate_btn._variant = "primary" if self._rotation != 0 else "ghost"
        self._rotate_btn.update()
        self._apply_item_transform()
        if self._is_gif_mode or not self._pixmap_item.pixmap().isNull():
            saved_pct = self._zoom_pct
            self._fit_to_view()
            if saved_pct != 100:
                self._apply_zoom_pct(saved_pct)

    def _rotate_ccw(self) -> None:
        """图片逆时针旋转 90°，复用顺时针旋转的视图锚定逻辑。"""
        self._rotation = (self._rotation - 90) % 360
        self._rotate_btn._variant = "primary" if self._rotation != 0 else "ghost"
        self._rotate_btn.update()
        self._apply_item_transform()
        if self._is_gif_mode or not self._pixmap_item.pixmap().isNull():
            saved_pct = self._zoom_pct
            self._fit_to_view()
            if saved_pct != 100:
                self._apply_zoom_pct(saved_pct)

    def _toggle_flip_h(self) -> None:
        """切换水平翻转（以视口垂直中心轴线为基准）。"""
        self._flip_h = not self._flip_h
        self._update_flip_button_style()
        self._apply_item_transform()
        if self._is_gif_mode or not self._pixmap_item.pixmap().isNull():
            saved_pct = self._zoom_pct
            self._fit_to_view()
            if saved_pct != 100:
                self._apply_zoom_pct(saved_pct)

    def _toggle_flip_v(self) -> None:
        """切换垂直翻转（以视口水平中心轴线为基准）。"""
        self._flip_v = not self._flip_v
        self._update_flip_button_style()
        self._apply_item_transform()
        if self._is_gif_mode or not self._pixmap_item.pixmap().isNull():
            saved_pct = self._zoom_pct
            self._fit_to_view()
            if saved_pct != 100:
                self._apply_zoom_pct(saved_pct)

    def _update_flip_button_style(self) -> None:
        """根据翻转状态更新按钮强调样式。"""
        self._flip_h_btn._variant = "primary" if self._flip_h else "ghost"
        self._flip_h_btn.update()
        self._flip_v_btn._variant = "primary" if self._flip_v else "ghost"
        self._flip_v_btn.update()

    def _toggle_color_picker(self) -> None:
        """切换取色模式。进入时自动暂停 GIF，退出时恢复 GIF 播放状态。"""
        entering = not self._color_picker_active
        self._color_picker_active = entering

        if entering:
            # ── 进入取色模式：保存 GIF 暂停状态，若播放中则暂停 ──
            if self._is_gif_mode and self._gif_movie is not None:
                self._gif_was_paused_before_picker = self._gif_paused
                if not self._gif_paused:
                    self._gif_movie.setPaused(True)
                    self._gif_paused = True
                    # 保持暂停图标（取色模式下按钮隐藏，但状态要正确）
                    self._gif_play_btn.set_svg_icon(self._gif_play_icon_path)
                    self._gif_play_btn.setToolTip("播放")

            # 显示前重新定位覆盖层到 viewport 位置
            vp = self._image_view.viewport()
            self._color_picker_overlay.setGeometry(vp.rect())
            self._color_picker_overlay.raise_()
            # 初始显示中心十字和色彩信息
            center = vp.rect().center()
            color = self._get_pixel_color(center)
            if color is None:
                color = QColor(128, 128, 128)
            self._color_picker_overlay.set_mouse_pos(center, color)
        else:
            # ── 退出取色模式：恢复到取色前的 GIF 播放状态 ──
            if self._is_gif_mode and self._gif_movie is not None:
                if not self._gif_was_paused_before_picker and self._gif_paused:
                    self._gif_movie.setPaused(False)
                    self._gif_paused = False
                    self._gif_play_btn.set_svg_icon(self._gif_pause_icon_path)
                    self._gif_play_btn.setToolTip("暂停")

            self._color_picker_overlay.clear()
            self._image_view.viewport().setCursor(Qt.OpenHandCursor)
            self._colorpicker_btn._variant = "ghost"
            self._colorpicker_btn.update()
        self._color_picker_overlay.setVisible(entering)
        if entering:
            self._image_view.viewport().setCursor(Qt.CrossCursor)
            self._colorpicker_btn._variant = "primary"
            self._colorpicker_btn.update()

    def _get_pixel_color(self, viewport_pos: QPoint) -> Optional[QColor]:
        """从视口坐标获取像素颜色（自动处理旋转）。"""
        if self._is_gif_mode:
            if self._gif_movie is None or self._gif_proxy_item is None:
                return None
            frame_pixmap = self._gif_movie.currentPixmap()
            if frame_pixmap.isNull():
                return None
            scene_pos = self._image_view.mapToScene(viewport_pos)
            local_pos = self._pixmap_item.mapFromScene(scene_pos)
            px = int(round(local_pos.x()))
            py = int(round(local_pos.y()))
            w, h = frame_pixmap.width(), frame_pixmap.height()
            if 0 <= px < w and 0 <= py < h:
                return QColor(frame_pixmap.copy(px, py, 1, 1).toImage().pixel(0, 0))
            return None
        pixmap = self._pixmap_item.pixmap()
        if pixmap.isNull():
            return None
        scene_pos = self._image_view.mapToScene(viewport_pos)
        local_pos = self._pixmap_item.mapFromScene(scene_pos)
        px = int(round(local_pos.x()))
        py = int(round(local_pos.y()))
        # 优先直接从缓存的原始 QImage O(1) 零分配读取像素，避免高回报率鼠标移动时
        # 每帧执行 pixmap.copy(1, 1).toImage() 触发反复转换与分配。
        src_img = getattr(self, "_current_image", None)
        if src_img is not None and not src_img.isNull():
            if src_img.width() == pixmap.width() and src_img.height() == pixmap.height():
                if 0 <= px < src_img.width() and 0 <= py < src_img.height():
                    return QColor(src_img.pixel(px, py))
                return None
        w, h = pixmap.width(), pixmap.height()
        if 0 <= px < w and 0 <= py < h:
            return QColor(pixmap.copy(px, py, 1, 1).toImage().pixel(0, 0))
        return None

    def _copy_color_and_exit(self, event) -> None:
        """左键：复制 HEX 到剪贴板并退出取色模式。"""
        color = self._get_pixel_color(event.position().toPoint())
        if color is not None:
            QApplication.clipboard().setText(color.name().upper())
        self._toggle_color_picker()

    def _show_color_context_menu(self, event, color: QColor) -> None:
        """右键：显示色彩格式菜单，点击后复制对应格式并退出取色模式。"""

        def _format_rgb255(c: QColor) -> str:
            return f"rgb({c.red()}, {c.green()}, {c.blue()})"

        def _format_rgb_f(c: QColor) -> str:
            return f"rgb({c.redF():.3f}, {c.greenF():.3f}, {c.blueF():.3f})"

        def _format_hsl(c: QColor) -> str:
            h = max(0, c.hslHue())
            s = c.hslSaturation() * 100 // 255
            l = c.lightness() * 100 // 255
            return f"hsl({h}, {s}%, {l}%)"

        def _format_hsv(c: QColor) -> str:
            h = max(0, c.hsvHue())
            s = c.hsvSaturation() * 100 // 255
            v = c.value() * 100 // 255
            return f"hsv({h}, {s}%, {v}%)"

        menu = StyledContextMenu(parent=self)
        items = [
            (_format_rgb255(color), "复制 RGB (0-255)"),
            (_format_rgb_f(color),  "复制 RGB (0.0-1.0)"),
            (_format_hsl(color),    "复制 HSL"),
            (_format_hsv(color),    "复制 HSV"),
        ]
        for value, label in items:
            action = menu.add_item(f"{label}  {value}")
            action.setData(value)

        chosen = show_context_menu(menu, event.globalPosition().toPoint())
        if chosen is not None:
            QApplication.clipboard().setText(chosen.data())
        self._toggle_color_picker()

    def eventFilter(self, obj, event) -> bool:
        """拦截事件：取色器 + 弹窗外部点击/窗口移动/缩放 + 拖拽平移 + 双击复位 + 滚轮缩放。"""

        # 弹窗外鼠标按下：仅记录手势起点（不立即关闭）。
        # 拖动主窗口的起点（标题栏 MouseButtonPress → startSystemMove）也是
        # 弹窗外按下，若按下即关闭会导致弹窗在拖拽开始瞬间消失。
        me = event if isinstance(event, QMouseEvent) else None
        if event.type() == QEvent.MouseButtonPress and me is not None:
            self._popup_drag_moved = False
            if self._zoom_popup is not None and self._zoom_popup.isVisible():
                popup_rect = QRect(self._zoom_popup.pos(), self._zoom_popup.size())
                self._popup_press_pending = not popup_rect.contains(
                    me.globalPosition().toPoint()
                )
            else:
                self._popup_press_pending = False

        # 弹窗外释放：若期间窗口未被拖拽（普通点击）则收起缩放弹窗；
        # 拖拽移动过窗口则视为窗口拖动，弹窗保持打开并已跟随锚点
        if (
            event.type() == QEvent.MouseButtonRelease
            and me is not None
            and self._popup_press_pending
        ):
            self._popup_press_pending = False
            if (
                not self._popup_drag_moved
                and self._zoom_popup is not None
                and self._zoom_popup.isVisible()
            ):
                popup_rect = QRect(self._zoom_popup.pos(), self._zoom_popup.size())
                if not popup_rect.contains(me.globalPosition().toPoint()):
                    self._zoom_popup.close_animated()

        # 主窗口移动时把缩放弹窗重新贴到顶栏锚点（跟随窗口移动、不被遮挡）；
        # 挂起手势期间发生过窗口移动 → 本次为窗口拖拽，豁免释放时关闭
        if event.type() == QEvent.Move and (obj is self.window() or obj is self):
            if self._popup_press_pending:
                self._popup_drag_moved = True
            if self._zoom_popup is not None and self._zoom_popup.isVisible():
                self._zoom_popup.reposition(self._zoom_anchor_global())

        # 主窗口/预览器缩放时关闭缩放弹窗（锚点几何已失效）
        if (
            event.type() == QEvent.Resize
            and (obj is self.window() or obj is self)
            and self._zoom_popup is not None
            and self._zoom_popup.isVisible()
        ):
            self._zoom_popup.close_animated()

        # 取色模式：viewport 上拦截鼠标事件，更新覆盖层
        if self._color_picker_active and obj is self._image_view.viewport():
            if event.type() == QEvent.MouseMove:
                pos = event.position().toPoint()
                color = self._get_pixel_color(pos)
                if color is None:
                    color = self._color_picker_overlay._pixel_color
                self._color_picker_overlay.set_mouse_pos(pos, color)
                return True
            if event.type() == QEvent.MouseButtonPress:
                pos = event.position().toPoint()
                if event.button() == Qt.LeftButton:
                    color = self._get_pixel_color(pos)
                    if color is not None:
                        QApplication.clipboard().setText(color.name().upper())
                    self._toggle_color_picker()
                    return True
                if event.button() == Qt.RightButton:
                    color = self._get_pixel_color(pos)
                    if color is not None:
                        self._show_color_context_menu(event, color)
                    return True
            if event.type() == QEvent.KeyPress:
                if event.key() == Qt.Key_Escape:
                    self._toggle_color_picker()
                    return True

        # 鼠标中键/左键拖拽平移（行为一致）
        if event.type() == QEvent.MouseButtonPress and obj is self._image_view.viewport():
            if event.button() in (Qt.LeftButton, Qt.MiddleButton):
                self._is_panning = True
                self._last_pan_pos = event.position().toPoint()
                self._image_view.viewport().setCursor(Qt.ClosedHandCursor)
                return True

        if event.type() == QEvent.MouseButtonDblClick and obj is self._image_view.viewport():
            if event.button() in (Qt.LeftButton, Qt.MiddleButton):
                self._fit_to_view()
                return True

        if event.type() == QEvent.MouseMove and obj is self._image_view.viewport():
            if self._is_panning:
                delta = event.position().toPoint() - self._last_pan_pos
                self._last_pan_pos = event.position().toPoint()
                hbar = self._image_view.horizontalScrollBar()
                vbar = self._image_view.verticalScrollBar()
                hbar.setValue(hbar.value() - delta.x())
                vbar.setValue(vbar.value() - delta.y())
                return True

        if event.type() == QEvent.MouseButtonRelease and obj is self._image_view.viewport():
            if event.button() in (Qt.LeftButton, Qt.MiddleButton):
                self._is_panning = False
                self._image_view.viewport().setCursor(Qt.OpenHandCursor)
                return True

        # viewport 尺寸最终确定（布局激活 / 窗口缩放 / 滚动条显隐）：
        # fit 模式下延后校正缩放，确保打开与窗口拉伸时按真实尺寸适配。
        # 此处排在父控件 resize 之后，是能拿到真实 viewport 几何的时机。
        if (
            event.type() == QEvent.Resize
            and obj is self._image_view.viewport()
            and self._zoom_pct == 100
            and self._content_stack is not None
            and self._content_stack.currentIndex() == 0
            and (self._is_gif_mode or not self._pixmap_item.pixmap().isNull())
        ):
            self._queue_fit()
            return False  # 事件继续正常分发，不拦截

        if obj is self._image_view.viewport() and event.type() == QEvent.Wheel:
            we = QWheelEvent(event)
            delta = we.angleDelta().y()
            if delta == 0:
                return True
            # 步进 10%，范围与 zoom 菜单一致 50%-500%
            step = 10
            new_pct = self._zoom_pct + (step if delta > 0 else -step)
            new_pct = max(50, min(500, new_pct))
            if new_pct == self._zoom_pct:
                return True  # 已达边界
            # 以鼠标位置为锚点缩放，保持该像素不动
            old_pos = self._image_view.mapToScene(we.position().toPoint())
            self._apply_zoom_pct(new_pct)
            new_pos = self._image_view.mapToScene(we.position().toPoint())
            delta_pos = new_pos - old_pos
            self._image_view.translate(delta_pos.x(), delta_pos.y())
            return True  # 完全消费事件，不触发滚动
        return super().eventFilter(obj, event)

    def resizeEvent(self, event) -> None:
        """窗口大小变化时如果处于 fit 模式则重新适配。

        注意：本事件早于内部 QGraphicsView 及其 viewport 的布局完成，
        直接在此 fit 会拿到旧尺寸。改为延后到事件循环末尾执行
        （_queue_fit），届时 viewport 已是最终尺寸。
        """
        super().resizeEvent(event)
        if hasattr(self, '_image_view') and self._content_stack.currentIndex() == 0:
            if self._zoom_pct == 100:
                self._queue_fit()
        if hasattr(self, '_color_picker_overlay'):
            vp = self._image_view.viewport()
            self._color_picker_overlay.setGeometry(vp.rect())
            self._color_picker_overlay.raise_()

    def set_section_styles(self, fill_color: str, border_color: str) -> None:
        """应用面板样式（主题切换时由 MainWindow 调用）。

        与文本预览器一致：内容区/覆盖层背景全透明，透出下层面板统一填充，
        不在预览区涂 tm.surface 深色块。
        """
        # 顶栏透明无背景：不在此设置任何样式
        register_widget_qss(self._content_area,("""
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
        """))
        register_widget_qss(self._overlay,("""
            background-color: transparent;
        """))
        for _w in (self._top_bar, self._content_area, self._overlay):
            _w.style().unpolish(_w)
            _w.style().polish(_w)

    # ── 内部方法 ──

    def _connect_theme(self) -> None:
        """连接主题切换信号。"""
        tm.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, theme_name: str) -> None:
        """主题变更时刷新样式。"""
        self._style_browse_button()
        self.set_section_styles("", "")
        self._top_bar.update()
        self.update()
        # 空状态占位文字随主题刷新（构建期一次性注册，切主题后需重注册）
        register_widget_qss(self._placeholder,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        # 缩放弹窗自绘主题色：可见时强制按新主题重绘
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.update()

    def _on_maxsize_toggle(self) -> None:
        """切换全屏 / 还原窗口。

        全屏时把自身分离到独立 frameless 宿主窗口（PreviewFullscreenHost），
        而不是全屏主窗口；退出时还原回原内嵌布局。
        """
        if not self._fullscreen:
            self._enter_fullscreen()
        else:
            self._exit_fullscreen()

    def _enter_fullscreen(self) -> None:
        """分离到独立 frameless 全屏窗口。"""
        # 先销毁缩放弹窗：顶层 owner 即将切换为全屏宿主，旧实例的
        # 原生 owner 仍指向主窗口，会落到全屏宿主之下无法显示
        self._discard_zoom_popup()
        if self._fullscreen_host is None:
            self._fullscreen_host = PreviewFullscreenHost()
            self._fullscreen_host.escapePressed.connect(self._on_maxsize_toggle)
            self._fullscreen_host.closed.connect(self._on_maxsize_toggle)
        if not self._fullscreen_host.attach(self):
            return
        self._fullscreen_host.show_fullscreen()
        # 快捷键区域切到 fullscreen（宿主是独立顶层窗口，focusChanged 解析不到）
        from sopeek.core.shortcuts import enter_fullscreen_region

        enter_fullscreen_region()
        self._maxsize_btn.set_svg_icon(self._minisize_icon_path)
        self._maxsize_btn.setToolTip("还原")
        self._fullscreen = True

    def _exit_fullscreen(self) -> None:
        """退出全屏：还原回主窗口内嵌布局。"""
        if self._fullscreen_host is None:
            self._fullscreen = False
            return
        self._discard_zoom_popup()
        self._fullscreen_host.exit_fullscreen()
        # 快捷键区域退回主窗口
        from sopeek.core.shortcuts import exit_fullscreen_region

        exit_fullscreen_region()
        self._fullscreen_host.deleteLater()
        self._fullscreen_host = None
        self._maxsize_btn.set_svg_icon(self._maxsize_icon_path)
        self._maxsize_btn.setToolTip("最大化")
        self._fullscreen = False

    def unified_action_host(self):
        """统一操作按钮宿主：返回本预览器顶栏（New 布局注入用）。"""
        return self._top_bar

    def cleanup(self) -> None:
        """清理资源；若处于全屏先退出，停止 GIF 解码并释放大图 QPixmap。"""
        # 注销本预览器登记的快捷键处理器（避免陈旧 handler 残留）
        self._unregister_shortcuts()
        if self._fullscreen:
            self._exit_fullscreen()
        self._cancel_decode_worker()
        self._clear_gif()
        try:
            self._pixmap_item.setPixmap(QPixmap())
        except RuntimeError:
            pass
        self._current_image = None
        # 防御：确保离开预览器前缩放弹窗被销毁（Qt 父级已保证随预览器销毁）
        self._discard_zoom_popup()

    def _on_browse_file(self) -> None:
        """打开文件选择对话框选择图片（仅 standalone 模式）。"""
        from PySide6.QtWidgets import QFileDialog
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择图片文件",
            "",
            "图片文件 (*.png *.jpg *.jpeg *.gif *.bmp *.webp *.svg *.tiff *.tif *.ico);;所有文件 (*.*)",
        )
        if file_path:
            self.set_file(file_path)

    def _style_browse_button(self) -> None:
        """应用主题色到"选择图片文件"按钮。"""
        if self._browse_btn is None:
            return
        btn_text = tm.qss_color(tm.text_secondary)
        btn_hover_text = tm.text.name()
        btn_bg = tm.fill.name()
        btn_border = tm.qss_color(tm.control_border)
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
                border: 1px solid {tm.qss_color(tm.control_border_strong)};
            }}
            QPushButton:pressed {{
                background: {btn_bg};
            }}
        """))


if __name__ == "__main__":
    app = QApplication(sys.argv)

    window = QWidget()
    window.setWindowTitle("图片预览器 (独立测试)")
    window.resize(960, 600)

    # 居中显示
    screen = app.primaryScreen().geometry()
    x = (screen.width() - 960) // 2 + screen.x()
    y = (screen.height() - 600) // 2 + screen.y()
    window.move(x, y)

    previewer = ImagePreviewerLayout(standalone=True)
    layout = QVBoxLayout(window)
    layout.setContentsMargins(0, 0, 0, 0)
    layout.addWidget(previewer)

    # 独立窗口下主动应用面板圆角背景样式
    mid = tm.mid
    txt = tm.text
    fill_color = f"rgba({txt.red()},{txt.green()},{txt.blue()},{5 / 100})"
    border_color = f"rgba({mid.red()},{mid.green()},{mid.blue()},{50 / 100})"
    previewer.set_section_styles(fill_color, border_color)

    if len(sys.argv) > 1:
        previewer.set_file(sys.argv[1])

    window.show()
    sys.exit(app.exec())
