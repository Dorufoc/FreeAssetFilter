"""
PDF 预览器布局 — 顶栏（48px 固定高度）+ 内容区（自适应拉伸）
"""

import sys
from pathlib import Path
from typing import Any, Optional

# 短路径导入（components.* / theme.*）的 sys.path 由 sopeek.ui 包统一注入，
# 见 sopeek/ui/__init__.py；此处不再按目录层级手工计算。
import sopeek.ui  # noqa: F401  (副作用：把 sopeek/ui 加入 sys.path)

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFrame, QLabel, QApplication,
    QLineEdit, QPushButton, QStackedLayout,
)
from PySide6.QtCore import (
    Qt, Signal, QEvent, QPoint, QRect, QRectF, QTimer,
    QObject, QRunnable,
)
from PySide6.QtGui import QFont, QFontMetrics, QMouseEvent, QPainter, QPainterPath, QPen, QPaintEvent, QPixmap, QImage

import fitz

from sopeek.core import pools as thread_pools
from theme import tm
from components.styled_button import StyledButton
from components.styled_drawer import StyledDrawer
from components.styled_floating_panel import FloatingPanel
from components.styled_loading import StyledLoading
from components.styled_number_input import StyledNumberInput
from layout.preview.fullscreen_host import PreviewFullscreenHost
from layout.preview.preview_toolbar import PreviewToolbarFrame
from sopeek._paths import icons_dir
from layout.preview.native_pdf_renderer import NativePdfRenderer
from sopeek.ui.components.styled_scroll_area import StyledScrollArea
from sopeek.ui.components.styled_slider import StyledSlider
from sopeek.utils.app_logger import debug
from sopeek.ui.theme.app_stylesheet import register_widget_qss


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
        """滑动条 0.0~1.0 → 缩放 50%~300%"""
        pct = 50 + int(val * 250)
        self._zoom_value = max(50, min(300, pct))
        self._pct_btn.setText(f"{self._zoom_value}%")
        if self._parent_layout and hasattr(self._parent_layout, '_renderer'):
            r = self._parent_layout._renderer
            base = r._view.get_zoom_for_scale(100) if hasattr(r._view, 'get_zoom_for_scale') else r._view.zoom_level
            r.set_zoom(base * self._zoom_value / 100.0)

    def _reset_zoom(self):
        self._zoom_value = 100
        self._pct_btn.setText("100%")
        self._slider._value = 0.5
        self._slider.update()
        if self._parent_layout and hasattr(self._parent_layout, '_renderer'):
            self._parent_layout._renderer.fit_to_page()

    def sync_from_renderer(self) -> None:
        """从渲染器的当前缩放级别同步滑条位置和百分比显示。"""
        layout = self._parent_layout
        if layout is None or not hasattr(layout, '_renderer') or layout._renderer is None:
            return
        r = layout._renderer
        if r._view is None:
            return
        current = r._view.zoom_level
        base = r._view.get_zoom_for_scale(100) if hasattr(r._view, 'get_zoom_for_scale') else current
        if base <= 0:
            return
        pct = int(current / base * 100)
        pct = max(50, min(300, pct))
        self._zoom_value = pct
        self._pct_btn.setText(f"{pct}%")
        # slider 0.0~1.0 → 50%~300%
        val = (pct - 50) / 250.0
        self._slider.value = val
        self._slider.update()


class _IndexPageThumbnail(QWidget):
    """PDF 索引缩略图 — 圆角位图 + 当前页描边 + 页码徽章"""

    pageClicked = Signal(int)

    def __init__(
        self,
        pixmap: QPixmap,
        page_number: int,
        is_current: bool = False,
        thumbnail_width: int = 140,
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._page_number = page_number
        self._is_current = is_current
        self._thumb_w = thumbnail_width

        # Maintain aspect ratio
        if pixmap and not pixmap.isNull():
            pw = pixmap.width() / max(pixmap.devicePixelRatio(), 1.0)
            ph = pixmap.height() / max(pixmap.devicePixelRatio(), 1.0)
            ratio = pw / ph if ph > 0 else 1.0
            self._thumb_h = int(self._thumb_w / ratio)
        else:
            self._thumb_h = 180

        self._pixmap = pixmap

        total_w = self._thumb_w + 8   # 4px margin each side
        total_h = self._thumb_h + 8 + 20  # 4px margin + badge room
        self.setFixedSize(total_w, total_h)
        self.setCursor(Qt.PointingHandCursor)

    def set_current(self, is_current: bool) -> None:
        if self._is_current != is_current:
            self._is_current = is_current
            self.update()

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.LeftButton:
            self.pageClicked.emit(self._page_number)
            event.accept()
            return
        super().mousePressEvent(event)

    def paintEvent(self, event: QPaintEvent) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setRenderHint(QPainter.SmoothPixmapTransform)

        margin = 4
        radius = 8
        x, y = margin, margin
        w, h = self._thumb_w, self._thumb_h
        card_rect = QRectF(x, y, w, h)

        # ── White background rounded rect ──
        painter.setBrush(Qt.white)
        painter.setPen(Qt.NoPen)
        painter.drawRoundedRect(card_rect, radius, radius)

        # ── Page pixmap clipped to rounded rect ──
        if self._pixmap and not self._pixmap.isNull():
            clip_path = QPainterPath()
            clip_path.addRoundedRect(card_rect, radius, radius)
            painter.setClipPath(clip_path)
            painter.drawPixmap(
                int(x), int(y), int(w), int(h),
                self._pixmap,
            )
            painter.setClipping(False)

        # ── Current page: 4px accent border ──
        if self._is_current:
            border_pen = QPen(tm.accent, 4.0)
            border_pen.setJoinStyle(Qt.RoundJoin)
            painter.setPen(border_pen)
            painter.setBrush(Qt.NoBrush)
            painter.drawRoundedRect(card_rect, radius, radius)

        # ── Page number badge (bottom-right) ──
        badge_text = str(self._page_number + 1)  # 1-based display
        font = QFont("Microsoft YaHei UI", 10, QFont.Weight.Medium)
        painter.setFont(font)
        fm = QFontMetrics(font)
        badge_w = fm.horizontalAdvance(badge_text) + 12
        badge_h = 18
        badge_x = x + w - badge_w - 5
        badge_y = y + h - badge_h - 5

        if self._is_current:
            badge_bg = tm.accent
            badge_fg = tm.white
        else:
            badge_bg = tm.alpha_of(tm.mid, 80)
            badge_fg = tm.white

        painter.setPen(Qt.NoPen)
        painter.setBrush(badge_bg)
        painter.drawRoundedRect(QRectF(badge_x, badge_y, badge_w, badge_h), 4, 4)

        painter.setPen(badge_fg)
        painter.drawText(
            QRectF(badge_x, badge_y, badge_w, badge_h),
            Qt.AlignCenter,
            badge_text,
        )

        painter.end()


class _ThumbnailDrawerSignals(QObject):
    """PDF 缩略图抽屉批处理结果信号中转（跨线程队列投递到 UI 线程）。

    ``batch_ready(generation, batch)``：一批缩略图渲染完成，``batch`` 为
    ``list[tuple[int, QImage]]``（页序 → 0.25x 渲染的 QImage/像素缓冲）。
    ``finished(generation)``：全部批次结束（正常完成或取消都会发出），
    供 UI 线程收尾（补尾部 stretch）并按 generation 释放任务引用。
    """

    batch_ready = Signal(int, object)
    finished = Signal(int)


class _ThumbnailDrawerTask(QRunnable):
    """PDF 缩略图抽屉批处理任务：0.25x 逐页渲染移出 UI 线程（QRunnable）。

    线程纪律（沿用 ``_RenderTask`` / ``_WorkTask`` 既有模式）：

    * worker 自行 ``fitz.open(path)`` 新开文档——PyMuPDF ``Document``
      非线程安全，每任务新开文档是推荐模式（MuPDF 内部共享文件数据，
      内存开销可接受），与 ``_RenderTask`` 一致；
    * 单页渲染仍走 ``fitz.Matrix(0.25, 0.25)``，与改造前逐像素一致；
    * 每批 ``batch_size`` 页渲染完成后经 ``batch_ready`` 投递回 UI 线程，
      批次之间检查取消标记——翻页/换文件时协作式停手，1000 页 PDF
      不阻塞 UI（分批 + generation 丢弃陈旧结果）；
    * **worker 内绝不构造 QPixmap**：只产出 QImage/像素缓冲，
      ``QPixmap.fromImage`` 严格留在 GUI 线程（``_on_thumbnail_batch_ready``）。
    """

    def __init__(
        self,
        path: str,
        page_count: int,
        generation: int,
        batch_size: int = 8,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._path: str = path
        self._page_count: int = page_count
        self._generation: int = generation
        self._batch_size: int = max(1, batch_size)
        self._signals: _ThumbnailDrawerSignals = _ThumbnailDrawerSignals()
        self._cancelled: bool = False

    @property
    def batch_ready(self) -> Any:
        """一批缩略图渲染完成信号 ``(generation, batch)``。"""
        return self._signals.batch_ready

    @property
    def finished(self) -> Any:
        """全部批次结束信号 ``(generation)``。"""
        return self._signals.finished

    @property
    def generation(self) -> int:
        """本任务所属 generation（防陈旧）。"""
        return self._generation

    def request_cancel(self) -> None:
        """请求取消（协作式标记；run 内在批次间检查）。"""
        self._cancelled = True

    def start(self) -> None:
        """投递到全局线程池执行（复用 ``_WorkTask`` 模式）。"""
        thread_pools.pool("decode").start(self)

    def _render_thumbnail(self, doc: Any, page_idx: int) -> QImage:
        """单页 0.25x 渲染（worker 线程执行；与改造前像素一致）。

        Args:
            doc: worker 自开的 fitz.Document。
            page_idx: 零基页号。

        Returns:
            QImage: 0.25x 渲染结果；失败时返回 lightGray 纯色占位 QImage
                （worker 内绝不构造 QPixmap）。
        """
        try:
            page = doc.load_page(page_idx)
            mat = fitz.Matrix(0.25, 0.25)
            pix = page.get_pixmap(matrix=mat, alpha=False)
            samples: bytes = bytes(pix.samples)
            return QImage(
                samples, pix.width, pix.height, pix.stride, QImage.Format_RGB888
            ).copy()
        except Exception:
            # 失败占位：纯色 QImage（GUI 线程再经 QPixmap.fromImage 转换）
            img = QImage(140, 180, QImage.Format_RGB888)
            img.fill(Qt.lightGray)
            return img

    def run(self) -> None:
        """执行批量缩略图渲染（worker 线程）。

        打开独立文档 → 逐批渲染 → 批次间检查取消 → 结束后关闭文档。
        每批结果经 ``batch_ready`` 投递回 UI 线程（generation 防陈旧）。
        """
        doc: Any = None
        try:
            doc = fitz.open(self._path)
        except Exception:
            self.finished.emit(self._generation)
            return
        try:
            for start in range(0, self._page_count, self._batch_size):
                if self._cancelled:
                    break
                end = min(start + self._batch_size, self._page_count)
                batch: list = []
                for i in range(start, end):
                    if self._cancelled:
                        break
                    batch.append((i, self._render_thumbnail(doc, i)))
                if batch and not self._cancelled:
                    self.batch_ready.emit(self._generation, batch)
        finally:
            try:
                if doc is not None:
                    doc.close()
            except Exception as exc:
                debug(f"关闭 PDF 文档失败：{exc}")
        self.finished.emit(self._generation)


class _PdfBusyOverlay(QWidget):
    """PDF 内容区浮动加载遮罩（圆环 + 状态文本，组合 StyledLoading）。

    与其它预览器的覆盖页不同，PDF 打开/渲染期间需要保持渲染器可见并按真实
    视口尺寸提交后台渲染，因此用独立子控件浮在 ``_content_area`` 上方。
    遮罩铺满内容区并绘制主题 scrim，阻止加载期间的误操作。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """初始化遮罩。

        Args:
            parent: 父控件（PDF 内容区）。
        """
        super().__init__(parent)
        self.setObjectName("PdfBusyOverlay")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)
        layout.setAlignment(Qt.AlignCenter)

        self._spinner = StyledLoading(size="lg")
        self._spinner.setVisible(False)
        layout.addWidget(self._spinner, 0, Qt.AlignCenter)

        self._label = QLabel("")
        self._label.setAlignment(Qt.AlignCenter)
        self._label.setWordWrap(True)
        self._label.setMaximumWidth(560)
        layout.addWidget(self._label, 0, Qt.AlignCenter)

        self.update_theme()
        self.hide()

    def update_theme(self) -> None:
        """主题切换后刷新提示文本颜色。"""
        register_widget_qss(self._label,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))

    def show_loading(self, text: str) -> None:
        """显示遮罩、圆环与状态文本（铺满父控件并置顶）。"""
        self._label.setText(text)
        self._spinner.setVisible(True)
        parent = self.parentWidget()
        if parent is not None:
            self.setGeometry(parent.rect())
        self.show()
        self.raise_()

    def hide_loading(self) -> None:
        """隐藏遮罩与圆环（不改变内容页）。"""
        self._spinner.setVisible(False)
        self.hide()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        """绘制半透明压暗底色（跟随主题 scrim）。"""
        painter = QPainter(self)
        try:
            painter.fillRect(self.rect(), tm.scrim)
        finally:
            painter.end()


class PdfPreviewerLayout(QWidget):
    """
    PDF 预览器布局

    顶栏固定 48px（与文件选择器底栏高度一致），用于放置一排操作按钮；
    其余区域为内容区，已接入 PDF 渲染组件（交互式渲染、缩略图抽屉、缩放/页码控制）。

    Signals:
        close_requested: 关闭预览请求信号
    """

    close_requested = Signal()

    # 滚动条列/行宽高（与文本预览器 _StyledPreviewScrollArea 的 12px 一致）
    _SB_W = 12
    # 垂直滚动到底时在内容底部预留的空隙（px），避免最后一页贴住预览器下缘
    _CONTENT_BOTTOM_GAP = 2
    # 缩略图抽屉每批渲染页数（worker 每批渲染完投递一次，UI 线程只做
    # QPixmap.fromImage 转换填充；1000 页 PDF 由此分批不阻塞 UI）
    _THUMBNAIL_BATCH_SIZE = 8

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

        self._current_page = 1
        self._total_pages = 1
        self._full_page_text = "1 / 1"  # 完整页码文本（省略显示前）
        self._fullscreen: bool = False
        self._fullscreen_host: Optional[PreviewFullscreenHost] = None
        self._thumbnail_widgets: list[_IndexPageThumbnail] = []
        # P0 节流：省略文本合并序号，拖拽每帧 singleShot(0) 改为 24ms 合并。
        self._elide_seq = 0
        # 缩略图抽屉异步批处理状态：generation 防陈旧（翻页/换文件丢弃旧批）
        # + 在途任务强引用（防 GC，供协作式取消）。
        self._thumb_gen: int = 0
        self._thumb_tasks: list[_ThumbnailDrawerTask] = []

        # AI 功能入口（默认关闭）：开关由宿主（统一预览器 / 主窗口）在创建
        # 后经 set_ai_entry_enabled 下发；关闭时按钮不进顶栏、抽屉不创建。
        # 抽屉按需惰性创建，内容留空（AI 实际能力为长期规划）。
        self._ai_entry_enabled: bool = False
        self._ai_drawer: Optional[StyledDrawer] = None

        self._init_ui()
        # 异步打开/首帧渲染状态：浮动遮罩 + 首帧兜底定时器
        self._busy_overlay = _PdfBusyOverlay(self._content_area)
        self._busy_overlay.hide()
        self._content_area.installEventFilter(self)
        self._busy_hide_timer = QTimer(self)
        self._busy_hide_timer.setSingleShot(True)
        self._busy_hide_timer.setInterval(3000)
        self._busy_hide_timer.timeout.connect(self._on_busy_fallback_timeout)
        #: 本次加载是否已收到至少一页成功渲染（解决 render_ready 早于
        #: document_load_finished 的排队竞态）
        self._first_page_rendered: bool = False
        self._renderer.document_load_finished.connect(
            self._on_document_load_finished
        )
        self._renderer.page_rendered.connect(self._on_page_rendered)
        self._init_index_drawer()
        # StyledDrawer 创建后默认跟随 parent 可见，但其 backdrop 会覆盖内容区拦截鼠标事件。
        # 必须显式隐藏，等用户点击索引按钮时才通过 open_drawer() 显示。
        self._index_drawer.hide()
        self._connect_theme()
        self._connect_focus_tracking()
        # 注册快捷键处理器（区域 preview.pdf，全屏同样生效）
        self._register_shortcuts()

    # ── 快捷键（注册表驱动） ──────────────────────────────────────────────

    def _register_shortcuts(self) -> None:
        """登记 PDF 预览区域的快捷键处理器。"""
        try:
            from sopeek.core.shortcuts import defer_call, shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.register_many(
                {
                    "preview.pdf.scroll_up": lambda: self._scroll_pages(-1),
                    "preview.pdf.scroll_down": lambda: self._scroll_pages(+1),
                    "preview.pdf.page_prev": lambda: self._goto_page_relative(-1),
                    "preview.pdf.page_next": lambda: self._goto_page_relative(+1),
                    "preview.pdf.zoom_in": self._renderer.zoom_in,
                    "preview.pdf.zoom_out": self._renderer.zoom_out,
                    "preview.pdf.zoom_reset": self._renderer.fit_to_page,
                    "preview.pdf.toggle_index": self._toggle_index_drawer,
                    "preview.pdf.copy_selection": self._copy_selection_if_any,
                    "preview.pdf.fullscreen": lambda: defer_call(self._on_maxsize_toggle),
                },
                owner=self,
            )
            dispatcher.register_escape_provider("preview.pdf", self)
        except Exception as exc:  # noqa: BLE001 - 快捷键登记失败不阻塞预览
            from sopeek.utils.app_logger import warning

            warning(f"PDF 预览器快捷键登记失败: {exc}")

    def _unregister_shortcuts(self) -> None:
        """注销本预览器登记的快捷键处理器（幂等）。"""
        try:
            from sopeek.core.shortcuts import shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.unregister_owner(self)
            dispatcher.unregister_escape_provider("preview.pdf")
        except Exception:  # noqa: BLE001 - 清理阶段忽略
            pass

    def escape_handlers(self) -> list:
        """``Esc`` 消费链：先关索引抽屉，再关 AI 抽屉。"""
        return [self._esc_close_index, self._esc_close_ai]

    def _esc_close_index(self) -> bool:
        """索引抽屉打开时关闭它。"""
        drawer = getattr(self, "_index_drawer", None)
        if drawer is None or not drawer.is_open:
            return False
        drawer.close_drawer()
        return True

    def _esc_close_ai(self) -> bool:
        """AI 抽屉打开时关闭它。"""
        drawer = getattr(self, "_ai_drawer", None)
        if drawer is None or not drawer.is_open:
            return False
        drawer.close_drawer()
        return True

    def _scroll_pages(self, direction: int) -> None:
        """``↑`` / ``↓``：上下翻动视口高度的 80%（带边界钳制）。

        ``NativePdfRenderer`` 用 ``_view.offset_y`` 表达「视口中心对应的
        文档 Y」，直接加减后交给 ``_clamp_offset`` 收边。

        Args:
            direction: -1 向上 / +1 向下。
        """
        view = getattr(self._renderer, "_view", None)
        if view is None:
            return
        view.offset_y += view.view_height * 0.8 * direction
        self._renderer._clamp_offset(view.zoom_level)
        self._renderer._submit_render_for_visible_pages()
        self._renderer.update()

    def _goto_page_relative(self, step: int) -> None:
        """``PgUp`` / ``PgDn``：相对翻页。

        ``_current_page`` 是 1-based 显示值，``go_to_page`` 接收 0-based。

        Args:
            step: -1 上一页 / +1 下一页。
        """
        target = max(1, min(int(self._total_pages), int(self._current_page) + step))
        if target == self._current_page:
            return
        self._renderer.go_to_page(target - 1)
        self._current_page = target

    def _copy_selection_if_any(self) -> bool:
        """``Ctrl+C``：有选区时复制并消费；无选区返回 False 放行。

        Returns:
            bool: 已复制返回 True；无选区返回 False（事件继续下传）。
        """
        view = getattr(self._renderer, "_view", None)
        if view is None or not view.selected_character_rects:
            return False
        self._renderer._copy_selected_text()
        return True

    def _init_ui(self) -> None:
        """初始化顶栏 + 内容区布局。"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶栏（固定高度 48px，与文件选择器底栏一致）
        self._top_bar = PreviewToolbarFrame()
        self._top_bar.setObjectName("PdfPreviewerTopBar")
        self._top_bar.setFixedHeight(48)
        self._build_top_bar()
        layout.addWidget(self._top_bar)

        # 内容区（自适应拉伸）— 使用 QStackedLayout 模仿 video_player_layout
        # index 0 = 渲染器 (NativePdfRenderer)
        # index 1 = 覆盖层（未加载时显示 + standalone 的"选择文件"按钮）
        self._content_area = QFrame()
        self._content_area.setObjectName("PdfPreviewerContent")
        self._content_stack = QStackedLayout(self._content_area)
        self._content_stack.setContentsMargins(0, 0, 0, 0)

        # ── index 0：PDF 渲染器 + StyledScrollBar（QGridLayout 预留右列/底行）──
        # 网格布局与文本预览器 _StyledPreviewScrollArea 一致：渲染器位于
        # (0,0)，垂直滚动条占据右侧固定列，水平滚动条与右下角占位格位于底行。
        # 滚动条由布局托管，随容器尺寸自动定位，无需手动重排。
        self._scroll_container = QWidget()
        container_layout = QGridLayout(self._scroll_container)
        container_layout.setContentsMargins(0, 0, 0, 0)
        container_layout.setSpacing(0)

        self._renderer = NativePdfRenderer(
            self._content_area,
            settings_manager=self._settings_manager,
            dpi_scale=self._dpi_scale,
            global_font=self._global_font,
        )
        container_layout.addWidget(self._renderer, 0, 0)

        from sopeek.ui.components.styled_scroll_area import StyledScrollBar
        # 垂直滚动条：常驻右侧固定列（宽度与文本预览器一致），
        # 内容无超高时滑块不绘制，超高时自动出现。
        self._vbar = StyledScrollBar(orientation=Qt.Vertical)
        self._vbar.setRange(0, 0)
        self._vbar.setFixedWidth(self._SB_W)
        self._vbar.valueChanged.connect(self._on_scroll_changed)
        container_layout.addWidget(self._vbar, 0, 1)
        # 内容画布以「视口 + 右侧预留列」的整体中心为基准水平居中
        # （页面右边缘无需扣除滚动条列宽度，左右边距保持对称）。
        self._renderer.set_right_reserved_px(self._vbar.width())

        # 水平滚动条：位于底部行，仅在有横向溢出时显示
        self._hbar = StyledScrollBar(orientation=Qt.Horizontal)
        self._hbar.setRange(0, 0)
        self._hbar.setFixedHeight(self._SB_W)
        self._hbar.valueChanged.connect(self._on_hscroll_changed)
        container_layout.addWidget(self._hbar, 1, 0)

        # 右下角占位格（与水平滚动条同显同隐，避免悬空角块）
        self._corner = QWidget()
        self._corner.setFixedSize(self._SB_W, self._SB_W)
        container_layout.addWidget(self._corner, 1, 1)

        self._content_stack.addWidget(self._scroll_container)

        # 用 _WheelSmoothScrollFilter 接管水平和垂直滚轮事件
        from sopeek.ui.components.styled_scroll_area import _WheelSmoothScrollFilter
        self._scroll_container.verticalScrollBar = lambda: self._vbar  # type: ignore[attr-defined]
        self._scroll_container.horizontalScrollBar = lambda: self._hbar  # type: ignore[attr-defined]
        self._wheel_filter = _WheelSmoothScrollFilter(self._scroll_container, self._renderer)
        self._renderer.installEventFilter(self._wheel_filter)

        # Connect signals
        self._renderer.page_changed.connect(self._on_renderer_page_changed)
        self._renderer.total_pages_changed.connect(self.set_total_pages)
        self._renderer.zoom_changed.connect(self._update_scroll_range)

        # ── index 1：覆盖层（未加载文件时显示）──
        self._overlay = QWidget()
        self._overlay.setObjectName("PdfPreviewerOverlay")
        overlay_layout = QVBoxLayout(self._overlay)
        overlay_layout.setAlignment(Qt.AlignCenter)
        overlay_layout.setSpacing(16)

        # 提示文字
        self._placeholder = QLabel("打开 PDF 文件开始预览")
        self._placeholder.setAlignment(Qt.AlignCenter)
        register_widget_qss(self._placeholder,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        overlay_layout.addWidget(self._placeholder)

        # "选择文件"按钮（仅 standalone 模式，视频播放器模式）
        self._browse_btn: Optional[QPushButton] = None
        if self._standalone:
            self._browse_btn = QPushButton("选择 PDF 文件")
            self._browse_btn.setFixedSize(160, 40)
            self._browse_btn.setCursor(Qt.PointingHandCursor)
            self._browse_btn.clicked.connect(self._on_browse_file)
            self._style_browse_button()
            overlay_layout.addWidget(self._browse_btn, alignment=Qt.AlignCenter)

        self._content_stack.addWidget(self._overlay)

        # 初始显示覆盖层（index 1）
        self._content_stack.setCurrentIndex(1)

        layout.addWidget(self._content_area, stretch=1)

        # 缩放弹出面板（延迟初始化）
        self._zoom_popup: Optional[_ZoomPopup] = None
        # 弹窗外点击手势状态：按下挂起 → 释放时若无窗口拖拽则收起弹窗
        self._popup_press_pending: bool = False
        self._popup_drag_moved: bool = False

    def _build_top_bar(self) -> None:
        """构建顶栏（参考 Windows 照片查看器功能栏布局）。

        最左：索引（目录类）；中部功能组：页码（居中）+ AI / 缩放；
        最右：全屏。
        """
        # 中间：页码按钮（点击切换为数字输入器）+ 数字输入器（默认隐藏）
        self._page_container = QWidget()
        page_layout = QHBoxLayout(self._page_container)
        m2 = int(2 * self._dpi_scale)
        page_layout.setContentsMargins(m2, m2, m2, m2)
        page_layout.setSpacing(6)
        page_layout.setAlignment(Qt.AlignCenter)

        self._page_button = StyledButton("1 / 1", variant="ghost", size="sm")
        self._page_button.setFixedHeight(26)
        # 允许页码按钮被压缩到较小宽度（配合文本省略显示）
        self._page_button.setMinimumWidth(24)
        self._page_button.clicked.connect(self._start_page_edit)
        page_layout.addWidget(self._page_button)

        self._page_input = StyledNumberInput(
            value=1, min_val=1, max_val=9999, step=1, size="sm"
        )
        # 缩小高度避免边框被裁切：30→24px，同时缩小内部子控件
        self._page_input.setFixedHeight(24)
        for child in self._page_input.findChildren(QWidget):
            if child is not self._page_input and not isinstance(child, QLineEdit):
                child.setFixedSize(24, 24)
            elif isinstance(child, QLineEdit):
                child.setFixedHeight(24)
        self._page_input.setVisible(False)
        self._page_input.value_changed.connect(self._on_page_value_changed)
        page_layout.addWidget(self._page_input)

        # 最左：索引按钮（目录类功能）
        index_icon = str(icons_dir() / "index.svg")
        self._index_btn = StyledButton("", variant="ghost", size="sm", icon=index_icon)
        self._index_btn.setFixedSize(32, 32)
        self._index_btn.setToolTip("索引")
        self._index_btn.clicked.connect(self._toggle_index_drawer)
        self._top_bar.add_left(self._index_btn)

        # 中部功能组：AI 置于页码左侧、缩放置于页码右侧（左右对称，页码居中）
        # AI 入口默认关闭：按钮对象先创建，仅开关开启时才挂进顶栏
        #（set_ai_entry_enabled 负责运行时挂载/摘除）。
        ai_icon = str(icons_dir() / "ai.svg")
        self._ai_btn = StyledButton("", variant="ghost", size="sm", icon=ai_icon)
        self._ai_btn.setFixedSize(32, 32)
        self._ai_btn.setToolTip("AI 功能")
        self._ai_btn.clicked.connect(self._on_ai_clicked)
        if self._ai_entry_enabled:
            self._top_bar.add_leading(self._ai_btn)

        # 居中：页码容器（信息标签，永不折叠）
        self._top_bar.set_info_widget(self._page_container)

        zoom_icon = str(icons_dir() / "zoom.svg")
        self._zoom_btn = StyledButton("", variant="ghost", size="sm", icon=zoom_icon)
        self._zoom_btn.setFixedSize(32, 32)
        self._zoom_btn.setToolTip("缩放")
        self._zoom_btn.clicked.connect(self._on_zoom_clicked)
        self._top_bar.add_trailing(self._zoom_btn)

        # 折叠优先级：次要功能先收进「更多」菜单（AI 入口关闭时不参与折叠）
        if self._ai_entry_enabled:
            self._top_bar.set_overflow_priority([self._ai_btn, self._zoom_btn])
        else:
            self._top_bar.set_overflow_priority([self._zoom_btn])

        # 最右：全屏按钮
        self._maxsize_icon_path = str(icons_dir() / "maxsize.svg")
        self._minisize_icon_path = str(icons_dir() / "minisize.svg")
        self._maxsize_btn = StyledButton("", variant="ghost", size="sm", icon=self._maxsize_icon_path)
        self._maxsize_btn.setFixedSize(32, 32)
        self._maxsize_btn.setToolTip("最大化")
        self._maxsize_btn.clicked.connect(self._on_maxsize_toggle)
        self._top_bar.add_right(self._maxsize_btn)

        # 顶栏布局变化（折叠 / 空间重分配）后刷新页码省略文本
        self._top_bar.layout_changed.connect(self._apply_elided_page_text)

    def _init_index_drawer(self) -> None:
        """初始化索引侧边抽屉面板（bare 模式内部嵌入 StyledScrollArea）。"""
        self._index_drawer = StyledDrawer(
            orientation="left",
            size="sm",
            bare=True,
            parent=self._content_area,
        )
        # 移除面板自身边框，只保留背景色
        register_widget_qss(self._index_drawer.panel,(
            f"#DrawerPanel {{ background-color: {tm.surface.name()}; border: none; }}"
        ))
        # 视口宽度小于默认宽度时横向缩小以完整显示（组件公开扩展点）
        self._index_drawer.set_panel_width_limit(lambda: self._content_area.width())
        # 在 bare panel 中嵌入 StyledScrollArea
        panel_layout = self._index_drawer.panel.layout()
        self._index_scroll = StyledScrollArea()
        self._index_scroll.setWidgetResizable(True)
        self._index_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._index_scroll.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        # 内容容器
        self._index_content = QWidget()
        self._index_content_layout = QVBoxLayout(self._index_content)
        self._index_content_layout.setContentsMargins(6, 6, 6, 6)
        self._index_content_layout.setSpacing(6)
        self._index_content_layout.setAlignment(Qt.AlignTop | Qt.AlignHCenter)
        self._index_scroll.setWidget(self._index_content)
        panel_layout.addWidget(self._index_scroll)

    def _init_ai_drawer(self) -> None:
        """初始化 AI 右侧抽屉面板（bare 模式；仅开关开启时惰性创建）。

        抽屉内容留空：AI 实际能力为长期规划（不显示任何占位/引导文案）。
        """
        self._ai_drawer = StyledDrawer(
            orientation="right",
            size="sm",
            bare=True,
            parent=self._content_area,
        )
        # 移除面板自身边框，只保留背景色
        register_widget_qss(self._ai_drawer.panel,(
            f"#DrawerPanel {{ background-color: {tm.surface.name()}; border: none; }}"
        ))
        # 视口宽度小于默认宽度时横向缩小以完整显示（组件公开扩展点）
        self._ai_drawer.set_panel_width_limit(lambda: self._content_area.width())
        # 创建后默认可能随 parent 可见：显式隐藏，等点击 AI 按钮再展开
        self._ai_drawer.hide()

    def set_ai_entry_enabled(self, enabled: bool) -> None:
        """运行时切换 AI 功能入口（幂等；宿主 / 设置提交路径调用）。

        开启：惰性创建 AI 抽屉并把按钮挂回顶栏与折叠优先级；关闭：收起
        抽屉、从顶栏摘除按钮（按钮对象保留，可再次开启）。AI 实际能力为
        长期规划，抽屉内容当前为空。

        Args:
            enabled: True 显示入口；False 完全隐藏。
        """
        enabled = bool(enabled)
        if enabled == self._ai_entry_enabled:
            return
        self._ai_entry_enabled = enabled
        if enabled:
            if self._ai_drawer is None:
                self._init_ai_drawer()
            # 按原位置（页码左侧、缩放入口之前）重新挂载
            self._top_bar.add_leading(self._ai_btn, index=0)
            self._top_bar.set_overflow_priority([self._ai_btn, self._zoom_btn])
        else:
            if self._ai_drawer is not None and self._ai_drawer.is_open:
                self._ai_drawer.close_drawer()
            self._top_bar.remove_widget(self._ai_btn)
            self._top_bar.set_overflow_priority([self._zoom_btn])

    def _toggle_index_drawer(self) -> None:
        """切换索引侧边面板的展开/收起。"""
        if self._index_drawer.is_open:
            self._index_drawer.close_drawer()
        else:
            self._index_drawer.open_drawer()

    def _toggle_ai_drawer(self) -> None:
        """切换 AI 侧边面板的展开/收起（抽屉未创建时为空操作）。"""
        if self._ai_drawer is None:
            return
        if self._ai_drawer.is_open:
            self._ai_drawer.close_drawer()
        else:
            self._ai_drawer.open_drawer()

    def _connect_theme(self) -> None:
        """连接主题切换信号。"""
        tm.theme_changed.connect(self._on_theme_changed)

    def _connect_focus_tracking(self) -> None:
        """连接应用级焦点/点击事件，用于检测数字输入器失焦。"""
        app = QApplication.instance()
        if app is not None:
            app.focusChanged.connect(self._on_app_focus_changed)
            app.installEventFilter(self)

    def _start_page_edit(self) -> None:
        """点击页码按钮时进入编辑模式。"""
        self._page_button.setVisible(False)
        self._page_input.setVisible(True)
        self._page_input.value = self._current_page

        line_edit = self._page_input.findChild(QLineEdit)
        if line_edit is not None:
            line_edit.setFocus(Qt.MouseFocusReason)
            line_edit.selectAll()
        # 编辑器宽度与按钮不同，触发顶栏重排以重新分配页码可用宽度
        self._top_bar.request_reflow()

    def _update_page_button_text(self) -> None:
        """刷新页码按钮显示文本，横向空间不足时自动省略。"""
        self._full_page_text = f"{self._current_page} / {self._total_pages}"
        # 先按完整文本刷新省略；singleShot 确保顶栏重排生效后校正一次
        self._apply_elided_page_text()
        QTimer.singleShot(0, self._apply_elided_page_text)

    def _queue_elided_page_text(self) -> None:
        """合并请求省略文本刷新（P0：24ms 可取消，替代每帧 singleShot(0)）。

        拖拽中每帧全量 ``QFontMetrics.horizontalAdvance`` + ``setText``
        会打断顶栏布局；合并到静止后一次执行。
        """
        self._elide_seq += 1
        seq = self._elide_seq
        QTimer.singleShot(24, lambda: self._flush_elided_page_text(seq))

    def _flush_elided_page_text(self, seq: int) -> None:
        """执行合并后的省略文本刷新；过期序号直接丢弃。"""
        if seq != self._elide_seq:
            return
        self._apply_elided_page_text()

    def _apply_elided_page_text(self) -> None:
        """根据顶栏可用宽度刷新页码文本，空间不足时省略显示。

        省略判断基于两侧按钮之间的可用宽度而非按钮当前宽度，
        确保空间恢复后能自动还原完整文本。
        """
        text = self._full_page_text
        avail = self._top_bar.info_available_width()
        m2 = int(2 * self._dpi_scale)
        # 扣除容器内边距后按钮可占用的宽度
        btn_avail = avail - m2 * 2
        if btn_avail > 0:
            config = self._page_button.SIZE_CONFIG[self._page_button._size]
            font = QFont("Microsoft YaHei UI", config["font_size"], QFont.Normal)
            fm = QFontMetrics(font)
            padding = config["padding_h"] * 2
            if fm.horizontalAdvance(text) + padding > btn_avail:
                text = fm.elidedText(text, Qt.ElideRight, max(btn_avail - padding, 1))
        if self._page_button.text() != text:
            self._page_button.setText(text)

    def _finish_page_edit(self) -> None:
        """退出编辑模式，恢复为页码按钮显示。"""
        if self._page_input.isVisible():
            self._page_input.setVisible(False)
            self._page_button.setVisible(True)
            self._update_page_button_text()

    def _update_scroll_range_after_load(self) -> None:
        """PDF 加载完成后滚动到第一页，设置滚动条范围。"""
        if not hasattr(self, '_renderer') or self._renderer._view is None:
            return
        self._update_scroll_range(self._renderer._view.zoom_level)
        self._vbar.setValue(0)

    def _on_hscroll_changed(self, value: int) -> None:
        """横向滚动条 → 同步到渲染器的水平偏移。"""
        if hasattr(self, '_renderer') and self._renderer._view is not None:
            v = self._renderer._view
            zoom = max(v.zoom_level, 0.01)
            # 以整个预览器画布中心（含右侧预留列）为基准换算
            v.offset_x = value / zoom + v.frame_center_x() / zoom
            self._renderer.update()

    def _on_scroll_changed(self, value: int) -> None:
        """滚动条位置变化 → 同步到渲染器的视图偏移，并更新页码。"""
        if hasattr(self, '_renderer') and self._renderer._view is not None:
            v = self._renderer._view
            zoom = max(v.zoom_level, 0.01)
            # scrollbar pixel → absolute document space (中心模型)
            v.offset_y = value / zoom + v.view_height / (2.0 * zoom)
            # 边界限制：页面超出视口时 ±30px，否则居中
            self._renderer._clamp_offset(zoom)
            # 检测当前视口中心所在页面，更新页码按钮
            if self._renderer._accum_heights:
                center_page, _ = v.absolute_to_page(v.offset_y)
                new_page = center_page + 1  # 1-based
                if new_page != self._current_page:
                    self._current_page = new_page
                    self._update_page_button_text()
                    self._update_thumbnail_highlight(center_page)
            # 提交新可见页面的渲染请求（滚动后未缓存的页面需要加载）
            self._renderer._submit_render_for_visible_pages()
            self._renderer.update()

    def _update_scroll_range(self, zoom: float) -> None:
        """zoom 变化后重新计算双滚动条范围和步长，并同步滑块到当前 offset。"""
        if not hasattr(self, '_renderer') or self._renderer._view is None:
            return
        v = self._renderer._view
        # 统一屏蔽双滚动条信号：防止 setRange/setValue 触发 valueChanged
        # 回写 offset_x/offset_y（例如 fit 后 hbar range 归零把 offset_x 覆盖
        # 为画布中心 frame_center_x/zoom，导致内容水平偏向一侧）。
        self._vbar.blockSignals(True)
        self._hbar.blockSignals(True)
        try:
            # 垂直
            if not v._accum_page_heights:
                self._vbar.setRange(0, 0)
            else:
                total_h: float = v._accum_page_heights[-1] * zoom
                view_h: int = max(v.view_height, 1)
                scroll_max: int = max(0, int(total_h - view_h))
                # 底部预留空隙：有纵向滚动需求时，最后一页可停在预览器
                # 下缘上方 _CONTENT_BOTTOM_GAP 像素处，不贴边
                if scroll_max > 0:
                    scroll_max += self._CONTENT_BOTTOM_GAP
                self._vbar.setRange(0, scroll_max)
                self._vbar.setSingleStep(20)
                self._vbar.setPageStep(view_h)
                # 同步滑块到当前 offset_y（避免缩放后滚动条位置失配导致跳变）
                new_val = int((v.offset_y - v.view_height / (2.0 * zoom)) * zoom)
                new_val = max(self._vbar.minimum(), min(self._vbar.maximum(), new_val))
                self._vbar.setValue(new_val)
            # 水平
            if not self._renderer._page_widths:
                self._hbar.setRange(0, 0)
            else:
                total_w: float = self._renderer._page_widths[0] * zoom
                view_w: int = max(v.view_width, 1)
                scroll_max: int = max(0, int(total_w - view_w))
                self._hbar.setRange(0, scroll_max)
                self._hbar.setSingleStep(20)
                self._hbar.setPageStep(view_w)
                # 同步滑块到当前 offset_x（以含预留列的画布中心为基准）
                new_hval = int((v.offset_x - v.frame_center_x() / zoom) * zoom)
                new_hval = max(self._hbar.minimum(), min(self._hbar.maximum(), new_hval))
                self._hbar.setValue(new_hval)
        finally:
            self._vbar.blockSignals(False)
            self._hbar.blockSignals(False)
        # 按滚动需求刷新水平条与角块显隐（垂直条常驻右列）
        self._sync_scrollbar_visibility()

    def _sync_scrollbar_visibility(self) -> None:
        """同步滚动条显隐：垂直条常驻，水平条与角块仅在横向溢出时显示。

        垂直滚动条由网格布局托管在右侧固定列，滑块由 StyledScrollBar 在
        range=0 时不绘制；水平滚动条行仅在有横向滚动需求时展开，
        避免 PDF（默认 fit-to-width 无横向溢出）白白占用底部空间。
        """
        h_need: bool = self._hbar.maximum() > self._hbar.minimum()
        self._hbar.setVisible(h_need)
        self._corner.setVisible(h_need)

    def _on_renderer_page_changed(self, page: int) -> None:
        """Slot for NativePdfRenderer.page_changed signal."""
        self._current_page = page + 1  # 1-based for display
        self._update_page_button_text()
        self._update_thumbnail_highlight(page)
        # 同步滚动条位置到新页面偏移，避免触发滚动时跳回跳转前的位置
        if hasattr(self, '_renderer') and self._renderer._view is not None:
            self._update_scroll_range(self._renderer._view.zoom_level)

    def _on_maxsize_toggle(self) -> None:
        """切换全屏 / 还原窗口（分离到独立 frameless 宿主，不改变窗口 flags）。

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
        """清理资源；若处于全屏先退出，避免内嵌 widget 被直接销毁。"""
        # 注销本预览器登记的快捷键处理器（避免陈旧 handler 残留）
        self._unregister_shortcuts()
        if self._fullscreen:
            self._exit_fullscreen()
        # 防御：确保离开预览器前缩放弹窗被销毁（Qt 父级已保证随预览器销毁）
        self._discard_zoom_popup()
        # 取消在途缩略图抽屉任务（关文件/退出时丢弃旧批，不阻塞 UI）
        self._cancel_thumbnail_drawer()
        # 撤下加载遮罩并取消在途 PDF 打开/渲染
        if getattr(self, "_busy_hide_timer", None) is not None:
            self._busy_hide_timer.stop()
        if getattr(self, "_busy_overlay", None) is not None:
            self._busy_overlay.hide_loading()
        self._renderer.close_document()

    def _on_app_mouse_press(self, event: QMouseEvent) -> None:
        """全局鼠标点击：点击菜单外部时关闭缩放弹窗。"""
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            popup_rect = QRect(self._zoom_popup.pos(), self._zoom_popup.size())
            if not popup_rect.contains(event.globalPosition().toPoint()):
                self._zoom_popup.close_animated()

    def _on_zoom_clicked(self) -> None:
        """缩放按钮点击：展开/收起缩放弹出面板。"""
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.close_animated()
            return
        if self._zoom_popup is None:
            self._zoom_popup = _ZoomPopup(parent=self)
        # 打开前从渲染器同步当前缩放值
        self._zoom_popup.sync_from_renderer()
        # 锚点在顶栏右下角，弹窗右对齐于顶栏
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

    def _on_page_value_changed(self, value: int) -> None:
        """数字输入器值变化时实时跳转并更新页码按钮。"""
        self._current_page = value
        self._update_page_button_text()
        if hasattr(self, '_renderer'):
            self._renderer.go_to_page(value - 1)  # convert to 0-based

    def _on_ai_clicked(self) -> None:
        """AI 按钮点击：切换 AI 侧边面板的展开/收起。"""
        self._toggle_ai_drawer()

    def _on_app_focus_changed(self, old: Optional[QWidget], new: Optional[QWidget]) -> None:
        """焦点变化：页码编辑失焦 + 缩放弹窗关闭。"""
        # 页码编辑失焦
        if old is not None:
            if self._page_container.isAncestorOf(old) or old is self._page_container:
                if not (self._page_container.isAncestorOf(new) or new is self._page_container):
                    self._finish_page_edit()
        # 缩放弹窗关闭由 eventFilter（MouseButtonPress/Move/Resize）处理
        # 不在焦点变化中处理，避免交互时因焦点反复切换导致弹窗意外关闭

    def resizeEvent(self, event) -> None:
        """窗口尺寸变化时同步更新索引和 AI 侧边栏的遮罩和面板尺寸。"""
        super().resizeEvent(event)
        # 布局激活后刷新页码省略文本（P0 合并：拖拽期不每帧测量）
        self._queue_elided_page_text()
        # 滚动条由网格布局托管，随容器尺寸自动重排，无需手动定位
        if hasattr(self, "_index_drawer") and self._index_drawer is not None:
            self._index_drawer.refresh_geometry()
        if self._ai_drawer is not None:
            self._ai_drawer.refresh_geometry()

    def eventFilter(self, obj: Any, event: QEvent) -> bool:
        """应用级事件过滤：页码编辑失焦 + 弹窗手势关闭（拖拽豁免）+ 窗口移动跟随/缩放关闭。"""
        me = event if isinstance(event, QMouseEvent) else None

        # 内容区尺寸变化：同步浮动加载遮罩几何
        if (
            obj is getattr(self, "_content_area", None)
            and event.type() == QEvent.Resize
        ):
            overlay = getattr(self, "_busy_overlay", None)
            if overlay is not None:
                overlay.setGeometry(self._content_area.rect())

        # 弹窗外鼠标按下：仅记录手势起点（不立即关闭）。
        # 拖动主窗口的起点（标题栏 MouseButtonPress → startSystemMove）也是
        # 弹窗外按下，若按下即关闭会导致弹窗在拖拽开始瞬间消失。
        if event.type() == QEvent.MouseButtonPress and me is not None:
            click_global = me.globalPosition().toPoint()
            # 页码输入器失焦（按下即失焦，与既往一致）
            if self._page_input.isVisible():
                container_rect = QRect(
                    self._page_container.mapToGlobal(QPoint(0, 0)),
                    self._page_container.size(),
                )
                if not container_rect.contains(click_global):
                    self._finish_page_edit()
            # 手势起点记录
            self._popup_drag_moved = False
            if self._zoom_popup is not None and self._zoom_popup.isVisible():
                pr = QRect(self._zoom_popup.pos(), self._zoom_popup.size())
                self._popup_press_pending = not pr.contains(click_global)
            else:
                self._popup_press_pending = False

        # 窗口移动时把缩放弹窗重新贴到顶栏锚点（跟随窗口移动、不被遮挡；
        # 交互缩放弹窗（Qt.Tool 独立窗口）会导致主窗口失活，这里不因此关闭）。
        # 挂起手势期间发生过窗口移动 → 本次为窗口拖拽，豁免释放时关闭
        if event.type() == QEvent.Move and (obj is self.window() or obj is self):
            if self._popup_press_pending:
                self._popup_drag_moved = True
            if self._zoom_popup is not None and self._zoom_popup.isVisible():
                self._zoom_popup.reposition(self._zoom_anchor_global())
        # 窗口/预览器缩放时关闭缩放弹窗（锚点几何已失效）
        if (
            event.type() == QEvent.Resize
            and (obj is self.window() or obj is self)
            and self._zoom_popup is not None
            and self._zoom_popup.isVisible()
        ):
            self._zoom_popup.close_animated()

        # 弹窗外释放：若期间窗口未被拖拽（普通点击）则收起缩放弹窗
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
                pr = QRect(self._zoom_popup.pos(), self._zoom_popup.size())
                if not pr.contains(me.globalPosition().toPoint()):
                    self._zoom_popup.close_animated()
        return super().eventFilter(obj, event)

    # ── 覆盖层样式（video_player_layout 模式）──

    def _style_browse_button(self) -> None:
        """应用主题色到"选择 PDF 文件"按钮（模仿 video_player_layout 模式）。"""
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

    def _on_browse_file(self) -> None:
        """打开文件选择对话框选择 PDF（仅 standalone 模式，video_player_layout 模式）。"""
        from PySide6.QtWidgets import QFileDialog
        file_path, _ = QFileDialog.getOpenFileName(
            self,
            "选择 PDF 文件",
            "",
            "PDF 文件 (*.pdf);;所有文件 (*.*)",
        )
        if file_path:
            self.set_file(file_path)

    def _stop_preview(self) -> None:
        """停止预览，切换回覆盖层显示（模仿 video_player_layout 的 on_file_ended）。"""
        if getattr(self, "_busy_hide_timer", None) is not None:
            self._busy_hide_timer.stop()
        if getattr(self, "_busy_overlay", None) is not None:
            self._busy_overlay.hide_loading()
        self._content_stack.setCurrentIndex(1)
        self._placeholder.setText("打开 PDF 文件开始预览")

    def _update_thumbnail_highlight(self, current_page: int) -> None:
        """更新缩略图列表中当前页的高亮状态。"""
        for i, thumb in enumerate(self._thumbnail_widgets):
            thumb.set_current(i == current_page)

    def set_total_pages(self, total: int) -> None:
        """设置总页数并更新显示。"""
        self._total_pages = max(1, total)
        self._page_input.max_val = self._total_pages
        if self._current_page > self._total_pages:
            self._current_page = self._total_pages
        self._update_page_button_text()

    def set_file(self, file_path: str) -> bool:
        """异步加载 PDF 文件（打开/页尺寸读取在后台线程执行）。

        加载期间内容区显示「圆环 + 状态文本」浮动遮罩；文档就绪后保持遮罩
        到首帧渲染完成。文件缺失同步返回 False，其余请求立即返回 True。

        Args:
            file_path: 文件路径

        Returns:
            bool: 是否受理加载请求
        """
        # 加载新文件前收起缩放弹窗，避免残留旧文档的缩放状态
        self._close_zoom_popup()
        self._busy_hide_timer.stop()
        self._first_page_rendered = False

        if not file_path or not Path(file_path).is_file():
            self._busy_overlay.hide_loading()
            self._placeholder.setText(f"无法打开 PDF：文件不存在\n{file_path}")
            self._content_stack.setCurrentIndex(1)
            return False

        self._busy_overlay.show_loading("正在打开 PDF…")
        if not self._renderer.load_document_async(file_path):
            self._busy_overlay.hide_loading()
            self._placeholder.setText(f"无法打开 PDF：文件不存在\n{file_path}")
            self._content_stack.setCurrentIndex(1)
            return False
        return True

    def _on_document_load_finished(self, success: bool, message: str) -> None:
        """PDF 异步打开完成回调（切换视图/安排首屏任务/错误提示）。

        Args:
            success: 是否成功打开。
            message: 失败消息。
        """
        self._busy_hide_timer.stop()
        if not success:
            self._busy_overlay.hide_loading()
            self._placeholder.setText(f"无法打开 PDF：{message}")
            self._content_stack.setCurrentIndex(1)
            return

        self._current_page = 1
        self._total_pages = self._renderer.page_count()
        self._update_page_button_text()
        self._page_input.max_val = self._total_pages
        # 先切到渲染器页（真实视口尺寸生效），再保留遮罩等待首帧渲染
        self._content_stack.setCurrentIndex(0)
        if self._first_page_rendered:
            # render_ready 先于本信号排队到达（渲染极快）：直接撤遮罩
            self._busy_overlay.hide_loading()
        else:
            self._busy_overlay.show_loading("正在渲染页面…")
            self._busy_hide_timer.start()
        QTimer.singleShot(50, self._renderer.fit_to_page)
        QTimer.singleShot(100, self._update_scroll_range_after_load)
        QTimer.singleShot(150, self._populate_thumbnail_drawer)

    def _on_page_rendered(self, _page: int) -> None:
        """首帧/任意页渲染完成：撤下加载遮罩（幂等）。"""
        self._first_page_rendered = True
        if not self._busy_overlay.isHidden():
            self._busy_hide_timer.stop()
            self._busy_overlay.hide_loading()

    def _on_busy_fallback_timeout(self) -> None:
        """首帧渲染兜底：超时仍未收到渲染信号时撤下遮罩。"""
        self._busy_overlay.hide_loading()

    def _populate_thumbnail_drawer(self) -> None:
        """异步分批生成全部页面的缩略图（0.25x，QRunnable 池执行）。

        0.25x 逐页渲染循环已从 UI 线程移出：worker（``_ThumbnailDrawerTask``）
        打开独立 fitz 文档逐批渲染，只产出 QImage/像素缓冲；GUI 线程在此
        收到 ``batch_ready`` 后执行 ``QPixmap.fromImage`` 转换并填充抽屉。
        generation 防陈旧：每次重新填充自增序号，翻页/换文件后旧批结果
        到达时经 ``_on_thumbnail_batch_ready`` 直接丢弃。
        """
        if not hasattr(self, '_renderer') or self._renderer._doc is None:
            return
        path = self._renderer._file_path
        if not path:
            return

        count = self._renderer.page_count()

        # generation 防陈旧 + 取消旧任务（快速翻页/换文件时丢弃旧批）
        self._thumb_gen += 1
        gen = self._thumb_gen
        for task in self._thumb_tasks:
            task.request_cancel()

        # 清空现有缩略图
        self._thumbnail_widgets.clear()
        layout = self._index_content_layout
        while layout.count():
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        task = _ThumbnailDrawerTask(
            path=path,
            page_count=count,
            generation=gen,
            batch_size=self._THUMBNAIL_BATCH_SIZE,
        )
        task.batch_ready.connect(self._on_thumbnail_batch_ready)
        task.finished.connect(self._on_thumbnail_drawer_finished)
        self._thumb_tasks.append(task)
        task.start()

    def _on_thumbnail_batch_ready(self, generation: int, batch: Any) -> None:
        """GUI 线程槽：校验 generation 后把 QImage 批量转 QPixmap 填充抽屉。

        Args:
            generation: 结果所属 generation；不等于当前 ``_thumb_gen``
                时视为陈旧结果直接丢弃。
            batch: ``list[tuple[int, QImage]]``——worker 渲染的页序与
                0.25x QImage（worker 内不构造 QPixmap，转换只发生在这里）。
        """
        if generation != self._thumb_gen:
            return  # 陈旧批：翻页/换文件后旧任务的结果，丢弃
        layout = self._index_content_layout
        for page_idx, img in batch:
            qpix = QPixmap.fromImage(img)
            thumb = _IndexPageThumbnail(
                qpix, page_idx,
                is_current=(page_idx == self._current_page - 1),
                thumbnail_width=140,
            )
            thumb.pageClicked.connect(lambda p: self._renderer.go_to_page(p))
            self._thumbnail_widgets.append(thumb)
            layout.addWidget(thumb)

    def _on_thumbnail_drawer_finished(self, generation: int) -> None:
        """GUI 线程槽：整批渲染结束（正常或取消）后收尾。

        当前 generation 的任务完成时补尾部 stretch（与改造前一致）；
        按 generation 释放对应任务引用（防 GC 的强引用在此归还）。
        """
        if generation == self._thumb_gen:
            self._index_content_layout.addStretch()
        self._thumb_tasks = [
            t for t in self._thumb_tasks if t.generation != generation
        ]

    def _cancel_thumbnail_drawer(self) -> None:
        """取消在途缩略图抽屉任务并自增 generation（旧结果全部作废）。

        换文件/停止预览/清理时调用：协作式取消 + generation 递增，任何
        已投递或未投递的旧批结果到达时都会被 ``_on_thumbnail_batch_ready``
        丢弃。任务引用仍由列表持有，待各自 ``finished`` 到达后释放。
        """
        self._thumb_gen += 1
        for task in self._thumb_tasks:
            task.request_cancel()

    def set_section_styles(self, fill_color: str, border_color: str) -> None:
        """应用面板样式（主题切换时由 MainWindow 调用）。

        与文本预览器一致：内容区与覆盖层全透明，不强制自绘深色背景，
        底色由宿主面板（main_window 列容器）透出。
        """
        # 顶栏透明无背景：不在此设置任何样式
        # 内容区：背景透明（透出宿主面板），边框透明
        register_widget_qss(self._content_area,("""
            background-color: transparent;
            border: 1px solid transparent;
            border-radius: 8px;
        """))
        # 覆盖层背景与内容区一致（透明）
        register_widget_qss(self._overlay,("""
            background-color: transparent;
        """))
        for _w in (self._top_bar, self._content_area, self._overlay):
            _w.style().unpolish(_w)
            _w.style().polish(_w)

    def _on_theme_changed(self, theme_name: str) -> None:
        """主题变更时刷新样式。"""
        self._refresh_text_colors()
        self._style_browse_button()
        self.set_section_styles("", "")
        # PDF 画布自绘的页面卡片外框随主题显隐（浅色不描边 / 深色描边），
        # 强制重绘，避免显隐滞后到下一次滚动或缩放才生效。
        self._renderer.update()
        self._top_bar.update()
        self.update()
        # 空状态占位文字随主题刷新（构建期一次性注册，切主题后需重注册）
        register_widget_qss(self._placeholder,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        # 缩放弹窗自绘主题色：可见时强制按新主题重绘
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.update()
        if getattr(self, "_busy_overlay", None) is not None:
            self._busy_overlay.update_theme()
            self._busy_overlay.update()

    def _refresh_text_colors(self) -> None:
        """主题切换时刷新页码按钮及输入器颜色。"""
        # StyledButton 在 paintEvent 中实时读取 tm 颜色，只需触发重绘
        self._page_button.update()
        self._page_input.refresh_theme()


if __name__ == "__main__":
    app = QApplication(sys.argv)

    window = QWidget()
    window.setWindowTitle("PDF 预览器 (独立测试)")
    window.resize(960, 600)

    # 居中显示
    screen = app.primaryScreen().geometry()
    x = (screen.width() - 960) // 2 + screen.x()
    y = (screen.height() - 600) // 2 + screen.y()
    window.move(x, y)

    previewer = PdfPreviewerLayout(standalone=True)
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
