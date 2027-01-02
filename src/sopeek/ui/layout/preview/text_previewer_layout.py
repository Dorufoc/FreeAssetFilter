"""
文本预览器布局 — 顶栏（48px 固定高度）+ 内容区（自适应拉伸）

支持：
- Markdown 渲染视图（.md / .markdown）
- 纯文本视图（.txt / .log / .csv / .rst 等）
- 代码语法高亮视图（.py / .json / .xml / .html / .css / .js / .ts / .cpp / .c / .h / .java / .cs / .go / .rs 等）
- 默认回退到纯文本视图

控件使用 StyledButton / QTextEdit / QTextBrowser / QLabel / QPushButton，不使用旧的 D_* 或 Custom* 控件。
"""

import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

# 短路径导入（components.* / theme.*）的 sys.path 由 sopeek.ui 包统一注入，
# 见 sopeek/ui/__init__.py；此处不再按目录层级手工计算。
import sopeek.ui  # noqa: F401  (副作用：把 sopeek/ui 加入 sys.path)

from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QFrame,
    QLabel,
    QApplication,
    QStackedLayout,
    QTextBrowser,
    QTextEdit,
    QFileDialog,
    QPushButton,
    QScroller,
    QListView,
    QAbstractItemView,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QStyle,
)
from PySide6.QtCore import (
    Qt,
    Signal,
    QTimer,
    QPoint,
    QSize,
    QRect,
    QRectF,
    QEvent,
    QObject,
    QRunnable,
    QUrl,
    QAbstractListModel,
    QModelIndex,
)
from PySide6.QtGui import (
    QFont,
    QFontMetrics,
    QTextCursor,
    QSyntaxHighlighter,
    QPainter,
    QPainterPath,
    QPen,
    QHelpEvent,
    QMouseEvent,
    QContextMenuEvent,
    QDesktopServices,
    QWheelEvent,
)

from sopeek.core import pools as thread_pools
from theme import tm
from components.styled_button import StyledButton
from components.styled_checkbox import StyledCheckbox
from components.styled_lineedit import StyledLineEdit
from components.styled_loading import StyledLoading
from components.styled_slider import StyledSlider
from components.styled_combobox import StyledComboBox
from components.styled_drawer import StyledDrawer
from components.styled_floating_panel import FloatingPanel
from layout.preview.fullscreen_host import PreviewFullscreenHost
from components.styled_tooltip import (
    StyledTooltip,
    GAP,
    PADDING_H,
    PADDING_V,
    BORDER_RADIUS,
)
from layout.preview.preview_toolbar import PreviewToolbarFrame
from sopeek.ui.components.styled_scroll_area import (
    StyledScrollBar,
    StyledScrollArea,
    VerticalPaddingListViewMixin,
    _WheelSmoothScrollFilter,
)
from sopeek.ui.components.styled_context_menu import StyledContextMenu
from sopeek._paths import icons_dir
from sopeek.utils.syntax_highlighter import (
    create_highlighter,
    get_auto_theme_scheme,
)


from sopeek.utils.markdown_renderer import (
    MARKDOWN_AVAILABLE,
    MarkdownRenderer,
)
from sopeek.ui.theme.app_stylesheet import register_widget_qss

_MarkdownRenderer = MarkdownRenderer


# ──────────────────────────────────────────────────────────────────────────────
# Markdown 渲染后台任务（render 移出 UI 线程 + token 防陈旧）
# ──────────────────────────────────────────────────────────────────────────────

class _MarkdownRenderSignals(QObject):
    """Markdown 渲染完成信号中转（任务持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(bool, object)  # (ok, html | None)


class _MarkdownRenderTask(QRunnable):
    """Markdown 渲染后台任务（render 在池线程执行，setHtml 回主线程）。

    任务持有渲染所需输入快照（文本/路径/字号），在池线程内构造一次性
    渲染器实例并执行 ``render()``；结果经 ``done`` 信号回 UI 线程，由布局
    侧令牌守卫决定采纳或丢弃。渲染异常不向上抛，统一以 ``ok=False`` 汇报，
    布局据此回退源码视图。字号在任务构造时固化，避免与 UI 线程并发修改
    共享渲染器状态。
    """

    def __init__(
        self,
        text: str,
        file_path: str,
        font_size: int,
    ) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._signals = _MarkdownRenderSignals()
        self._text = text
        self._file_path = file_path
        self._font_size = font_size

    @property
    def done(self) -> Signal:
        """渲染完成信号 ``(ok, html)``。"""
        return self._signals.done

    def start(self) -> None:
        """投递到全局线程池执行。"""
        thread_pools.pool("interactive").start(self)

    def run(self) -> None:
        ok = False
        html: Optional[str] = None
        try:
            renderer = _MarkdownRenderer(font_size=self._font_size)
            html = renderer.render(self._text, self._file_path)
            ok = True
        except Exception:  # noqa: BLE001  # 渲染边界：任何异常都按失败回退
            ok = False
        try:
            self.done.emit(ok, html)
        except RuntimeError:
            # 宿主布局已销毁（信号源随之释放）：结果无人采纳，静默丢弃
            pass


# ──────────────────────────────────────────────────────────────────────────────
# 编码探测后台任务（chardet 全文件探测移出 UI 线程 + token 防陈旧）
# ──────────────────────────────────────────────────────────────────────────────

class _EncodingDetectSignals(QObject):
    """编码探测完成信号中转（任务持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(str)  # (detected_encoding | "")


class _EncodingDetectTask(QRunnable):
    """文本编码探测后台任务（探测在池线程，解码渲染回主线程）。

    任务持有原始字节 + 路径快照，在池线程内经
    ``file_info_service._detect_encoding_native`` 做 native 探测（DLL 缺失 /
    置信度 <0.5 返回空 JSON ``{}`` 时返回空串，表示走 ``utf-8 → latin-1``
    快速链）；结果经 ``done`` 信号回 UI 线程，由布局侧令牌守卫决定采纳或
    丢弃。探测异常不向上抛，统一以空串汇报（保持快速链显示）。采样窗口仍为
    全文件——原始字节整份传给 native。
    """

    def __init__(self, raw: bytes, path: str) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._signals = _EncodingDetectSignals()
        self._raw = raw
        self._path = path

    @property
    def done(self) -> Signal:
        """探测完成信号 ``(detected_encoding | "")``。"""
        return self._signals.done

    def start(self) -> None:
        """投递到全局线程池执行。"""
        thread_pools.pool("interactive").start(self)

    def run(self) -> None:
        detected = ""
        try:
            from sopeek.services.file_info_service import (
                _detect_encoding_native,
            )

            result = _detect_encoding_native(self._raw, self._path, window=None)
            if result and result.get("encoding"):
                detected = result["encoding"]
        except Exception:  # noqa: BLE001  # 探测边界：任何异常都按快速链回退
            detected = ""
        try:
            self.done.emit(detected)
        except RuntimeError:
            # 宿主布局已销毁（信号源随之释放）：结果无人采纳，静默丢弃
            pass


def _decode_auto_chain(raw: bytes, encoding: Optional[str] = None) -> tuple[str, str]:
    """回退链解码：探测结果 → utf-8 → latin-1（链不变，UI 线程安全）。

    与 ``file_info_service._decode_encoding_chain`` 同语义：先严格探测候选
    编码选出首个可行项（UTF-8 BOM 文件归一为 ``utf-8-sig``，与 chardet 的
    ``UTF-8-SIG`` 路径逐字节一致），再以 ``errors="replace"`` 解码。预览器
    auto 路径**不再在 UI 线程使用 chardet**（探测已移至
    :class:`_EncodingDetectTask` worker）——本函数仅承担快速回退显示与
    指定编码解码。
    """
    from sopeek.services.file_info_service import _decode_encoding_chain

    return _decode_encoding_chain(raw, encoding, errors="replace")


# ──────────────────────────────────────────────────────────────────────────────
# 文本读取/解码后台任务（文件 IO 与解码移出 UI 线程 + token 防陈旧）
# ──────────────────────────────────────────────────────────────────────────────

class _TextLoadSignals(QObject):
    """文本读取/解码完成信号中转（任务持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(int, bool, object, str, str, str)
    # (token, ok, raw, text, effective_encoding, error_message)


class _TextLoadTask(QRunnable):
    """后台读取文件并解码的池任务。

    支持两种输入：
    - ``file_path``：读取文件原始字节后按 ``encoding`` 解码；
    - ``raw``：直接对内存字节重新解码（切换编码/探测结果回写）。

    ``encoding`` 为 ``"auto"``/空串时走 ``_decode_auto_chain`` 快速回退链，
    否则按指定编码 ``errors="replace"`` 解码。结果经 ``done`` 信号回主线程，
    由布局侧 token 守卫决定采纳或丢弃；异常不向上抛，统一以 ``ok=False``
    汇报。
    """

    def __init__(
        self,
        token: int,
        *,
        file_path: Optional[str] = None,
        raw: Optional[bytes] = None,
        encoding: str = "auto",
    ) -> None:
        """初始化任务。

        Args:
            token: 请求令牌（布局侧据此丢弃陈旧结果）。
            file_path: 待读取文件路径；None 表示使用 ``raw``。
            raw: 内存中的原始字节（file_path 为 None 时使用）。
            encoding: 目标编码名；``"auto"``/空串走快速回退链。
        """
        super().__init__()
        self.setAutoDelete(True)
        self._signals = _TextLoadSignals()
        self._token = token
        self._file_path = file_path
        self._raw = raw
        self._encoding = encoding

    @property
    def done(self) -> Signal:
        """完成信号 ``(token, ok, raw, text, encoding, error)``。"""
        return self._signals.done

    def start(self) -> None:
        """投递到全局线程池执行。"""
        thread_pools.pool("interactive").start(self)

    def run(self) -> None:
        """执行读取与解码。"""
        try:
            raw = self._raw
            if self._file_path is not None:
                raw = Path(self._file_path).read_bytes()
            if raw is None:
                raise ValueError("无可用原始字节")
            if not self._encoding or self._encoding in ("auto", "自动识别"):
                text, effective = _decode_auto_chain(raw, None)
            else:
                text = raw.decode(self._encoding, errors="replace")
                effective = self._encoding
            self.done.emit(self._token, True, raw, text, effective, "")
        except Exception as exc:  # noqa: BLE001  # 读取/解码边界：统一失败上报
            self.done.emit(self._token, False, None, "", "", str(exc))



# ──────────────────────────────────────────────────────────────────────────────
# 文件扩展名常量（重新声明，避免引入旧的 text_previewer.py 及其旧控件）
# ──────────────────────────────────────────────────────────────────────────────

MARKDOWN_EXTENSIONS = {".md", ".markdown"}

ENCODING_LIST = ["UTF-8", "GBK", "GB2312", "BIG5", "LATIN1", "UTF-16", "ASCII"]

CODE_EXTENSIONS = {
    # Python
    ".py": "python",
    ".pyw": "python",
    ".pyi": "python",
    # C/C++
    ".c": "c",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".cc": "cpp",
    ".h": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
    # Java
    ".java": "java",
    # JavaScript / TypeScript
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    # C#
    ".cs": "csharp",
    # Go
    ".go": "go",
    # Rust
    ".rs": "rust",
    # SQL
    ".sql": "sql",
    # PHP
    ".php": "php",
    ".phtml": "php",
    # R
    ".r": "r",
    ".R": "r",
    # Lua
    ".lua": "lua",
    # VB / VBA
    ".vb": "vb",
    ".vbs": "vb",
    ".vba": "vb",
    # HTML / CSS
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".sass": "sass",
    ".less": "less",
    # JSON / XML
    ".json": "json",
    ".xml": "xml",
    ".xhtml": "xml",
    ".svg": "xml",
    ".xsl": "xml",
    ".xslt": "xml",
    # 其他脚本 / 配置
    ".sh": "bash",
    ".bat": "batch",
    ".ps1": "powershell",
    ".yml": "yaml",
    ".yaml": "yaml",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".toml": "toml",
    ".md": "markdown",
    ".rst": "rst",
    ".rb": "ruby",
    ".swift": "swift",
    ".kt": "kotlin",
    ".vue": "vue",
    ".svelte": "svelte",
}

TEXT_EXTENSIONS = {
    ".txt",
    ".log",
    ".csv",
    ".rst",
    ".env",
    ".gitignore",
    ".gitconfig",
    ".properties",
    ".tex",
    ".latex",
    ".asciidoc",
    ".adoc",
    ".styl",
}


# ──────────────────────────────────────────────────────────────────────────────
# 顶栏框架：统一使用共享组件 PreviewToolbarFrame
# （见 layout/preview/preview_toolbar.py 的模块说明）
# ──────────────────────────────────────────────────────────────────────────────


# ──────────────────────────────────────────────────────────────────────────────
# 带自定义滚动条的预览内容包装基类
# ──────────────────────────────────────────────────────────────────────────────

class _StyledPreviewScrollArea(QWidget):
    """带悬浮自绘 StyledScrollBar 的内容包装基类。

    子类在调用 ``super().__init__()`` 之前必须设置 ``self._content_widget``
    （例如 ``QTextEdit`` 或 ``QTextBrowser``）。内容控件占满整个包装区，
    两个 ``StyledScrollBar`` 作为同父悬浮子控件覆盖在内容区之上（``raise_()``），
    不占独立布局列/行、不挤压文本宽度，并提供双向同步、平滑滚轮事件过滤
    以及 ``reset_scrollbars`` 清理逻辑。
    """

    #: 悬浮滚动条轨道厚度（逻辑像素，预留悬停变粗与抓取热区）
    _SCROLLBAR_THICKNESS: int = 10
    #: 悬浮滚动条距容器边缘的内缩间距（逻辑像素）
    _SCROLLBAR_EDGE_INSET: int = 2

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._updating: bool = False
        self._wheel_step_scale: float = 1.0

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        layout.addWidget(self._content_widget)

        # 自绘滚动条作为悬浮覆盖层置于内容控件之上（更高 z-order）
        self._vbar = StyledScrollBar(self, orientation=Qt.Vertical)
        self._vbar.setRange(0, 0)
        self._vbar.setFixedWidth(self._SCROLLBAR_THICKNESS)
        self._vbar.raise_()

        self._hbar = StyledScrollBar(self, orientation=Qt.Horizontal)
        self._hbar.setRange(0, 0)
        self._hbar.setFixedHeight(self._SCROLLBAR_THICKNESS)
        self._hbar.raise_()

        self._sync_from_internal()
        self._connect_scrollbars()
        self._position_scrollbars()

        self.verticalScrollBar = lambda: self._vbar  # type: ignore[attr-defined]
        self.horizontalScrollBar = lambda: self._hbar  # type: ignore[attr-defined]
        self._apply_smooth_scroll()

    def _position_scrollbars(self) -> None:
        """定位悬浮自绘滚动条并提升到内容控件之上。"""
        w = self.width()
        h = self.height()
        if w <= 0 or h <= 0:
            return
        thickness = self._SCROLLBAR_THICKNESS
        inset = self._SCROLLBAR_EDGE_INSET
        has_v = self._vbar.maximum() > self._vbar.minimum()
        has_h = self._hbar.maximum() > self._hbar.minimum()

        v_bottom_reserve = thickness + inset if has_h else inset
        h_right_reserve = thickness + inset if has_v else inset

        v_h = max(0, h - inset - v_bottom_reserve)
        self._vbar.setGeometry(max(0, w - thickness), inset, thickness, v_h)
        self._vbar.setVisible(has_v)

        h_w = max(0, w - inset - h_right_reserve)
        self._hbar.setGeometry(inset, max(0, h - thickness), h_w, thickness)
        self._hbar.setVisible(has_h)

        if has_v:
            self._vbar.raise_()
        if has_h:
            self._hbar.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._position_scrollbars()

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._position_scrollbars()

    def _apply_smooth_scroll(self) -> None:
        """安装统一的平滑滚动配置：QScroller 手势/惯性与自定义滚轮过滤。

        使用与 ``FileSelectorLayout`` / ``FilePoolLayout`` 完全一致的
        ``StyledScrollArea.DEFAULT_PROFILE`` 作为 touch/drag 惯性配置，
        并使用 ``_WheelSmoothScrollFilter`` 处理滚轮事件。host widget
        为当前包装器，以便滚轮过滤解析到自定义 ``StyledScrollBar``。
        """
        target = self._content_widget.viewport()
        scroller = QScroller.scroller(target)
        QScroller.grabGesture(target, QScroller.TouchGesture)
        StyledScrollArea._apply_scroller_profile(
            scroller, StyledScrollArea.DEFAULT_PROFILE
        )

        self._wheel_filter = _WheelSmoothScrollFilter(
            self, self._content_widget, wheel_step_scale=self._wheel_step_scale
        )
        self._content_widget.installEventFilter(self._wheel_filter)
        target.installEventFilter(self._wheel_filter)

    def _connect_scrollbars(self) -> None:
        """连接内部滚动条与自定义滚动条的双向同步信号。"""
        v_internal = self._content_widget.verticalScrollBar()
        h_internal = self._content_widget.horizontalScrollBar()

        v_internal.rangeChanged.connect(self._on_vrange_changed)
        v_internal.valueChanged.connect(self._on_vvalue_changed)
        self._vbar.valueChanged.connect(self._on_vbar_changed)

        h_internal.rangeChanged.connect(self._on_hrange_changed)
        h_internal.valueChanged.connect(self._on_hvalue_changed)
        self._hbar.valueChanged.connect(self._on_hbar_changed)

    def _sync_from_internal(self) -> None:
        """从内部滚动条同步范围、步长和当前值到自定义滚动条。"""
        v_internal = self._content_widget.verticalScrollBar()
        h_internal = self._content_widget.horizontalScrollBar()

        self._vbar.setRange(v_internal.minimum(), v_internal.maximum())
        self._vbar.setPageStep(v_internal.pageStep())
        self._vbar.setSingleStep(v_internal.singleStep())
        self._vbar.setValue(v_internal.value())

        self._hbar.setRange(h_internal.minimum(), h_internal.maximum())
        self._hbar.setPageStep(h_internal.pageStep())
        self._hbar.setSingleStep(h_internal.singleStep())
        self._hbar.setValue(h_internal.value())
        self._position_scrollbars()

    def _on_vrange_changed(self, min_val: int, max_val: int) -> None:
        """垂直范围变化时更新自定义滚动条。"""
        self._vbar.setRange(min_val, max_val)
        self._vbar.setPageStep(
            self._content_widget.verticalScrollBar().pageStep()
        )
        self._vbar.setSingleStep(
            self._content_widget.verticalScrollBar().singleStep()
        )
        self._position_scrollbars()

    def _on_hrange_changed(self, min_val: int, max_val: int) -> None:
        """水平范围变化时更新自定义滚动条。"""
        self._hbar.setRange(min_val, max_val)
        self._hbar.setPageStep(
            self._content_widget.horizontalScrollBar().pageStep()
        )
        self._hbar.setSingleStep(
            self._content_widget.horizontalScrollBar().singleStep()
        )
        self._position_scrollbars()

    def _on_vvalue_changed(self, value: int) -> None:
        """内部垂直滚动条值变化 -> 同步到自定义滚动条。"""
        if self._updating:
            return
        self._updating = True
        try:
            self._vbar.setValue(value)
        finally:
            self._updating = False

    def _on_hvalue_changed(self, value: int) -> None:
        """内部水平滚动条值变化 -> 同步到自定义滚动条。"""
        if self._updating:
            return
        self._updating = True
        try:
            self._hbar.setValue(value)
        finally:
            self._updating = False

    def _on_vbar_changed(self, value: int) -> None:
        """自定义垂直滚动条值变化 -> 同步到内部滚动条。"""
        if self._updating:
            return
        self._updating = True
        try:
            self._content_widget.verticalScrollBar().setValue(value)
        finally:
            self._updating = False

    def _on_hbar_changed(self, value: int) -> None:
        """自定义水平滚动条值变化 -> 同步到内部滚动条。"""
        if self._updating:
            return
        self._updating = True
        try:
            self._content_widget.horizontalScrollBar().setValue(value)
        finally:
            self._updating = False

    def reset_scrollbars(self) -> None:
        """重置滚动条状态（用于 cleanup）。"""
        self._vbar.setRange(0, 0)
        self._vbar.setValue(0)
        self._hbar.setRange(0, 0)
        self._hbar.setValue(0)
        self._position_scrollbars()
        if self._wheel_filter is not None:
            self._wheel_filter._content_overscroll.reset()


# ──────────────────────────────────────────────────────────────────────────────
# Ctrl+滚轮字号缩放感知控件
# ──────────────────────────────────────────────────────────────────────────────

def _wheel_zoom_step(event: QWheelEvent) -> int:
    """把 Ctrl+滚轮事件折算为字号步进（+1 / -1 / 0）。

    仅按滚动方向步进、不做 delta 累积，与字体预览器（``_ZoomAwareTextEdit``）、
    图片与 PDF 预览器的既有 Ctrl+滚轮口径保持一致；``angleDelta`` 为 0
    （纯像素位移设备）时回退到 ``pixelDelta`` 判定方向。
    """
    delta = event.angleDelta().y()
    if delta == 0:
        delta = event.pixelDelta().y()
    if delta > 0:
        return 1
    if delta < 0:
        return -1
    return 0


class _ZoomAwareTextEdit(QTextEdit):
    """源码视图文本控件：拦截 Ctrl+滚轮并转换为字号调整请求。

    Qt 原生的 Ctrl+滚轮缩放只改控件自身字号，不经过布局 ``_font_size``，
    会导致缩放弹窗滑块与实际字号脱节；此处吞掉事件并上报变化量，统一
    走布局的字号链路。

    Signals:
        font_size_change_requested(delta): 正数表示增大，负数表示减小。
    """

    font_size_change_requested = Signal(int)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        """Ctrl+滚轮时触发自定义字号调整，避免 QTextEdit 默认缩放行为。"""
        if event.modifiers() & Qt.ControlModifier:
            step = _wheel_zoom_step(event)
            if step:
                self.font_size_change_requested.emit(step)
            event.accept()
            return
        super().wheelEvent(event)


# ──────────────────────────────────────────────────────────────────────────────
# 源码预览视图（使用无输入框样式的 QTextEdit，支持 Ctrl+滚轮字号缩放）
# ──────────────────────────────────────────────────────────────────────────────

class _SourceView(_StyledPreviewScrollArea):
    """源码预览包装器：只读 ``_ZoomAwareTextEdit`` + 自定义 StyledScrollBar + 平滑滚轮。

    使用 ``QTextEdit`` 而非 ``QPlainTextEdit``，使其垂直滚动单位为像素，与
    Markdown 渲染视图（``QTextBrowser``）的滚动行为一致；StyledScrollBar
    与滚轮平滑动画仍由基类提供。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        self._text_edit = _ZoomAwareTextEdit()
        self._text_edit.setObjectName("TextPreviewerSourceEdit")
        self._text_edit.setFrameShape(QFrame.NoFrame)
        self._text_edit.setReadOnly(True)
        self._text_edit.setLineWrapMode(QTextEdit.WidgetWidth)
        self._text_edit.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._text_edit.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._text_edit.setViewportMargins(16, 0, 16, 0)
        self._text_edit.document().setDocumentMargin(12)
        # 禁止富文本，防止 Markdown 源码被解析为 HTML。
        self._text_edit.setAcceptRichText(False)
        self._content_widget = self._text_edit
        # 与 Markdown 渲染视图保持一致的像素级滚轮步长比例。
        self._wheel_step_scale = 1.0
        super().__init__(parent)

    def update_wheel_step_scale(self) -> None:
        """源码视图已改为像素滚动，保持与 Markdown 视图一致的 1.0 比例。"""
        self._wheel_step_scale = 1.0
        if self._wheel_filter is not None:
            self._wheel_filter.set_wheel_step_scale(self._wheel_step_scale)


# ──────────────────────────────────────────────────────────────────────────────
# 支持右键上下文菜单的 QTextBrowser（用于 Markdown 视图中的超链接）
# ──────────────────────────────────────────────────────────────────────────────

class _LinkTextBrowser(QTextBrowser):
    """QTextBrowser 子类：为超链接提供右键上下文菜单，并拦截危险协议与外部资源加载。"""

    _ALLOWED_EXTERNAL_SCHEMES = frozenset({"http", "https", "mailto"})
    _BLOCKED_LOCAL_EXEC_EXTS = frozenset({
        ".exe", ".bat", ".cmd", ".com", ".msi", ".msp", ".scr", ".pif",
        ".ps1", ".psm1", ".vbs", ".vbe", ".js", ".jse", ".wsf", ".wsh",
        ".hta", ".lnk", ".url", ".reg", ".inf", ".cpl", ".dll", ".ocx",
        ".jar", ".py", ".pyw", ".sh", ".msc", ".appref-ms",
    })

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._current_file: str = ""
        self.anchorClicked.connect(self._on_anchor_clicked)

    def loadResource(self, resource_type: int, name: QUrl):  # noqa: N802
        """拦截 Markdown 富文本中的网络/UNC/越界本地资源加载，防止未点击外连与 NTLM 泄漏。"""
        scheme = (name.scheme() or "").lower()
        raw = name.toString()
        if raw.startswith(("\\\\", "//")):
            return None
        if scheme in ("http", "https", "ftp", "smb", "data"):
            return None
        if scheme and scheme != "file":
            return None
        # file://host/share/... 在 Windows Qt 下 toLocalFile() 返回 //host/share/...，
        # 必须在调用 Path.resolve() 之前拦截非空 host，杜绝零点击 SMB/NTLMv2 外连。
        if name.host():
            return None
        if not self._current_file:
            return None
        try:
            base_dir = Path(self._current_file).parent.resolve()
            local_path = name.toLocalFile() if scheme == "file" else raw
            if not local_path or local_path.startswith(("\\\\", "//", "\\\\?\\", "\\\\.\\")):
                return None
            # 词法层面先行约束：拒绝任何未落在 base_dir 内的绝对路径，避免对远端路径调 resolve()
            norm_base = os.path.normcase(os.path.normpath(str(base_dir)))
            candidate_raw = (
                os.path.normpath(local_path)
                if os.path.isabs(local_path)
                else os.path.normpath(os.path.join(str(base_dir), local_path))
            )
            if candidate_raw.startswith(("\\\\", "//")):
                return None
            try:
                if os.path.commonpath([norm_base, os.path.normcase(candidate_raw)]) != norm_base:
                    return None
            except ValueError:
                return None
            target = Path(candidate_raw)
            if target.is_symlink():
                return None
            resolved = target.resolve()
            if not resolved.is_relative_to(base_dir):
                return None
        except Exception:
            return None
        return super().loadResource(resource_type, QUrl.fromLocalFile(str(resolved)))

    def _on_anchor_clicked(self, url: QUrl) -> None:
        """处理点击的超链接：#锚点 滚动到对应位置，外部链接用系统打开。"""
        anchor = url.toString()
        if anchor.startswith("#"):
            self.scrollToAnchor(anchor[1:])
        else:
            self._open_anchor(anchor)

    def set_current_file(self, file_path: str) -> None:
        """设置当前 Markdown 文件路径，用于解析相对链接。"""
        self._current_file = file_path

    def contextMenuEvent(self, event: QContextMenuEvent) -> None:  # noqa: N802
        """右键点击时构建 StyledContextMenu：命中链接显示链接操作，有选区显示复制选区，始终显示全选。"""
        menu = StyledContextMenu(parent=self)

        anchor = self.anchorAt(event.pos())
        if anchor:
            menu.add_item("在浏览器中打开", callback=lambda: self._open_anchor(anchor))
            menu.add_item("复制链接", callback=lambda: self._copy_anchor(anchor))

        if self.textCursor().hasSelection():
            menu.add_item("复制选中文字", callback=self._copy_selected_text)

        if menu.actions():
            menu.add_separator()
        menu.add_item("全选", callback=self._select_all)

        menu.exec(event.globalPos())

    def _copy_selected_text(self) -> None:
        """将当前选中的文本复制到剪贴板。"""
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(self.textCursor().selectedText())

    def _select_all(self) -> None:
        """选中 QTextBrowser 中所有文本。"""
        self.selectAll()

    def _open_anchor(self, anchor: str) -> None:
        """在浏览器/系统中打开链接；仅允许安全协议与当前目录内非可执行相对路径。"""
        text = str(anchor or "").strip()
        if not text or text.startswith("\\\\") or text.startswith("//"):
            return
        url = QUrl(text)
        scheme = (url.scheme() or "").lower()
        if url.isRelative() and not scheme:
            if not self._current_file:
                return
            try:
                base_dir = Path(self._current_file).parent.resolve()
                resolved = (base_dir / text).resolve()
                if not resolved.is_relative_to(base_dir):
                    return
                if resolved.suffix.lower() in self._BLOCKED_LOCAL_EXEC_EXTS:
                    return
                if resolved.exists():
                    QDesktopServices.openUrl(QUrl.fromLocalFile(str(resolved)))
            except Exception:
                return
            return
        if scheme in self._ALLOWED_EXTERNAL_SCHEMES:
            QDesktopServices.openUrl(url)

    def _copy_anchor(self, anchor: str) -> None:
        """将原始 href 文本复制到剪贴板。"""
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(anchor)


class _ZoomAwareTextBrowser(_LinkTextBrowser):
    """Markdown 渲染视图控件：在 ``_LinkTextBrowser`` 上叠加 Ctrl+滚轮字号请求。

    行为、锚点点击与右键菜单均继承自 ``_LinkTextBrowser``，仅拦截
    Ctrl+滚轮，避免 Qt 原生缩放绕过布局 ``_font_size`` 导致与缩放弹窗
    滑块脱节。

    Signals:
        font_size_change_requested(delta): 正数表示增大，负数表示减小。
    """

    font_size_change_requested = Signal(int)

    def wheelEvent(self, event: QWheelEvent) -> None:  # noqa: N802
        """Ctrl+滚轮时触发自定义字号调整，避免 QTextBrowser 默认缩放行为。"""
        if event.modifiers() & Qt.ControlModifier:
            step = _wheel_zoom_step(event)
            if step:
                self.font_size_change_requested.emit(step)
            event.accept()
            return
        super().wheelEvent(event)


# ──────────────────────────────────────────────────────────────────────────────
# Markdown 渲染包装器
# ──────────────────────────────────────────────────────────────────────────────

class _MarkdownView(_StyledPreviewScrollArea):
    """Markdown 渲染包装器：隐藏 QTextBrowser 默认滚动条，使用 StyledScrollBar。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        self._text_browser = _ZoomAwareTextBrowser()
        self._text_browser.setObjectName("TextPreviewerMarkdownView")
        self._text_browser.setFrameShape(QFrame.NoFrame)
        self._text_browser.setOpenExternalLinks(False)
        self._text_browser.setOpenLinks(False)
        self._text_browser.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._text_browser.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._text_browser.setViewportMargins(16, 0, 16, 0)
        self._text_browser.document().setDocumentMargin(12)
        self._content_widget = self._text_browser
        super().__init__(parent)

    def set_current_file(self, file_path: str) -> None:
        """向内部 QTextBrowser 传递当前 Markdown 文件路径。"""
        self._text_browser.set_current_file(file_path)

    def toPlainText(self) -> str:
        """兼容测试的代理方法。"""
        return self._text_browser.toPlainText()


# ──────────────────────────────────────────────────────────────────────────────
# 缩放弹出面板（从 pdf/image previewer_layout 复制并改造为控制源码字号）
# ──────────────────────────────────────────────────────────────────────────────

class _ZoomPopup(FloatingPanel):
    """字号缩放弹出面板：含横向滑动条 + 百分比按钮。"""

    FONT_SIZE_MIN = 8
    FONT_SIZE_MAX = 32
    POPUP_WIDTH = 220
    POPUP_HEIGHT = 48

    def __init__(self, parent: Optional["TextPreviewerLayout"] = None):
        # 以调用方（预览器布局）为真实 Qt 父级：弹窗成为主窗口的 owned tool
        # 窗口，层级恒在主窗口之上；预览器销毁时弹窗随子对象一起销毁，
        # 避免残留悬浮窗口与多实例问题。
        super().__init__(parent, radius=8, padding=8)
        self._parent_layout = parent

        self._base_font_size = (
            int(parent._base_font_size)
            if parent and hasattr(parent, "_base_font_size")
            else 10
        )
        self._zoom_value = self._base_font_size

        layout = QHBoxLayout(self)
        layout.setContentsMargins(self._padding, self._padding, self._padding, self._padding)
        layout.setSpacing(8)

        # 百分比按钮（点击重置为 100%）
        self._pct_btn = StyledButton("100%", variant="ghost", size="sm")
        self._pct_btn.setFixedHeight(28)
        self._pct_btn.clicked.connect(self._reset_zoom)
        layout.addWidget(self._pct_btn)

        # 横向滑动条
        self._slider = StyledSlider(
            value=self._font_size_to_value(self._base_font_size),
            size="sm",
            orientation=Qt.Horizontal,
        )
        self._slider.setFixedWidth(140)
        self._slider.value_changed.connect(self._on_slider_changed)
        layout.addWidget(self._slider)

    def _font_size_to_value(self, font_size: int) -> float:
        """将字号映射为滑动条 0.0~1.0。"""
        size = max(self.FONT_SIZE_MIN, min(self.FONT_SIZE_MAX, font_size))
        return (size - self.FONT_SIZE_MIN) / max(
            1, self.FONT_SIZE_MAX - self.FONT_SIZE_MIN
        )

    def _value_to_font_size(self, value: float) -> int:
        """将滑动条 0.0~1.0 映射为字号。"""
        return self.FONT_SIZE_MIN + int(value * (self.FONT_SIZE_MAX - self.FONT_SIZE_MIN))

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

    def show_animated(self, anchor: QPoint) -> None:
        """从按钮下缘中心向下展开，弹窗与按钮水平居中对齐。"""
        self._show_at_rect(self._target_rect(anchor))

    def reposition(self, anchor_br: QPoint) -> None:
        """主窗口移动时把弹窗重新贴到当前锚点（不重播展开动画）。"""
        super().reposition(self._target_rect(anchor_br))

    def _on_slider_changed(self, val: float) -> None:
        """滑动条变化时同步字号到父布局。"""
        font_size = self._value_to_font_size(val)
        self._zoom_value = font_size
        pct = 100
        if self._base_font_size > 0:
            pct = int(round(font_size / self._base_font_size * 100))
        self._pct_btn.setText(f"{pct}%")
        if self._parent_layout and hasattr(self._parent_layout, "_apply_font_size_from_zoom"):
            self._parent_layout._apply_font_size_from_zoom(font_size)

    def _reset_zoom(self) -> None:
        """重置为基准字号（100%）。"""
        self._zoom_value = self._base_font_size
        self._pct_btn.setText("100%")
        self._slider.value = self._font_size_to_value(self._base_font_size)
        if self._parent_layout and hasattr(self._parent_layout, "_apply_font_size_from_zoom"):
            self._parent_layout._apply_font_size_from_zoom(self._base_font_size)

    def sync_from_parent(self) -> None:
        """从父布局当前字号同步滑条和百分比显示。"""
        layout = self._parent_layout
        if layout is None:
            return
        font_size = max(
            self.FONT_SIZE_MIN,
            min(self.FONT_SIZE_MAX, getattr(layout, "_font_size", self._base_font_size)),
        )
        self._zoom_value = font_size
        pct = 100
        if self._base_font_size > 0:
            pct = int(round(font_size / self._base_font_size * 100))
        self._pct_btn.setText(f"{pct}%")
        self._slider.value = self._font_size_to_value(font_size)


# ──────────────────────────────────────────────────────────────────────────────
# QSyntaxHighlighter 适配器（包装 create_highlighter("auto"））
# ──────────────────────────────────────────────────────────────────────────────

class _TextHighlighter(QSyntaxHighlighter):
    """基于 sopeek.utils.syntax_highlighter 的 QSyntaxHighlighter 适配器。

    逐文本块调用高亮器的 tokenize(text, language) 方法，并将返回的 Token
    通过 get_qtextformat(token_type) 应用到 QTextDocument。

    生命周期纪律（P1.0）：本类在控件生命周期内**复用**，不得每次加载文件
    都新建。``QSyntaxHighlighter`` 挂在 ``QTextDocument`` 上；旧实现每次
    ``_apply_highlighter`` 都 ``new`` 一个、只把 Python 引用置 ``None``，
    导致同一 document 上累积多个高亮器（内存泄漏 + 每次 rehighlight 重复
    setFormat）。``dispose()`` 负责把实例从 document 上摘除。
    """

    def __init__(
        self,
        document=None,
        file_path: Optional[str] = None,
        language: Optional[str] = None,
        dark_mode: Optional[bool] = None,
        owner: Optional[object] = None,
    ) -> None:
        """创建适配器。

        Args:
            document: 目标 ``QTextDocument``。
            file_path: 文件路径（用于推断语言）。
            language: 显式语言标识（优先于 ``file_path``）。
            dark_mode: 主题明暗；``None`` 时由引擎自动判定。
            owner: 可选 QObject 所有者；传入时高亮器归属控件而非文档，
                避免文档销毁后仍被持有。
        """
        if owner is not None:
            super().__init__(owner)
            if document is not None:
                self.setDocument(document)
        else:
            super().__init__(document)
        self.language = language or self._detect_language(file_path)
        self.spk_highlighter = create_highlighter("auto", dark_mode=dark_mode)
        self.color_scheme = self.spk_highlighter.color_scheme
        self._disposed = False

    def _detect_language(self, file_path: Optional[str]) -> str:
        """根据文件路径检测语言标识。"""
        if not file_path:
            return "text"
        ext = Path(file_path).suffix.lower()
        return CODE_EXTENSIONS.get(ext, "text")

    def set_language(self, language: str) -> None:
        """切换高亮语言（幂等；变化时触发一次 rehighlight）。"""
        if not language or language == self.language:
            return
        self.language = language
        try:
            self.rehighlight()
        except RuntimeError:
            pass

    def apply_theme(self, dark_mode: bool) -> None:
        """主题切换：只替换配色方案并重绘，不重建引擎、不重新解析。"""
        try:
            self.spk_highlighter.set_color_scheme(
                get_auto_theme_scheme(dark_mode=dark_mode)
            )
            self.color_scheme = self.spk_highlighter.color_scheme
            self.rehighlight()
        except (RuntimeError, AttributeError, ValueError):
            pass

    def dispose(self) -> None:
        """从 document 上摘除并释放引用（幂等）。"""
        if self._disposed:
            return
        self._disposed = True
        try:
            self.setDocument(None)
        except (RuntimeError, TypeError):
            pass
        try:
            self.setParent(None)
        except (RuntimeError, TypeError):
            pass

    def highlightBlock(self, text: str) -> None:
        """实现 QSyntaxHighlighter 接口：逐块高亮。"""
        if self._disposed or not text or self.language == "text":
            return
        try:
            tokens = self.spk_highlighter.tokenize(text, self.language)
            for token in tokens:
                fmt = self.spk_highlighter.get_qtextformat(token.token_type)
                self.setFormat(token.start_pos, len(token.text), fmt)
        except (ValueError, KeyError, AttributeError, RuntimeError):
            # 解析失败时保持默认样式，不影响文本显示
            pass


# ──────────────────────────────────────────────────────────────────────────────
# 搜索侧边栏模型 / 委托 / 工具提示
# ──────────────────────────────────────────────────────────────────────────────

@dataclass
class _SearchMatch:
    """单次匹配结果的数据容器。"""

    start: int
    end: int
    keyword: str
    before: str
    after: str
    context: str
    line: int
    progress: int
    view: str
    tooltip_before: str
    tooltip_after: str
    line_progress: int


class _SearchResultModel(QAbstractListModel):
    """为 QListView 提供懒加载搜索结果的只读模型。"""

    StartRole = Qt.ItemDataRole.UserRole + 1
    EndRole = Qt.ItemDataRole.UserRole + 2
    KeywordRole = Qt.ItemDataRole.UserRole + 3
    BeforeRole = Qt.ItemDataRole.UserRole + 4
    AfterRole = Qt.ItemDataRole.UserRole + 5
    ContextRole = Qt.ItemDataRole.UserRole + 6
    LineRole = Qt.ItemDataRole.UserRole + 7
    ProgressRole = Qt.ItemDataRole.UserRole + 8
    MatchRole = Qt.ItemDataRole.UserRole + 10

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._matches: list[_SearchMatch] = []

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008
        return 0 if parent.isValid() else len(self._matches)

    @staticmethod
    def _compose_context(match: _SearchMatch, max_total: int = 120) -> str:
        """组合 tooltip 上下文：优先保留 keyword，超长时先截右侧再截左侧。"""
        keyword = match.keyword
        if len(keyword) > max_total:
            return keyword

        budget = max_total - len(keyword)
        before = match.tooltip_before
        after = match.tooltip_after

        if len(before) + len(after) > budget:
            after = after[: max(0, budget - len(before))]
            if len(before) + len(after) > budget:
                before = before[-max(0, budget - len(after)) :]

        return f"{before}{keyword}{after}"

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid() or index.row() >= len(self._matches):
            return None
        match = self._matches[index.row()]
        if role == Qt.ItemDataRole.DisplayRole:
            return f"{match.before}{match.keyword}{match.after}"
        if role == self.StartRole:
            return match.start
        if role == self.EndRole:
            return match.end
        if role == self.KeywordRole:
            return match.keyword
        if role == self.BeforeRole:
            return match.before
        if role == self.AfterRole:
            return match.after
        if role == self.ContextRole:
            return self._compose_context(match)
        if role == self.LineRole:
            return match.line
        if role == self.ProgressRole:
            return match.progress
        if role == self.MatchRole:
            return match
        return None

    def add_results(self, matches: list[_SearchMatch]) -> None:
        """追加匹配结果并通知视图增量更新。"""
        if not matches:
            return
        start = len(self._matches)
        self.beginInsertRows(QModelIndex(), start, start + len(matches) - 1)
        self._matches.extend(matches)
        self.endInsertRows()

    def clear(self) -> None:
        """清空模型。"""
        if not self._matches:
            return
        self.beginResetModel()
        self._matches.clear()
        self.endResetModel()

    def match_at(self, row: int) -> Optional[_SearchMatch]:
        """返回指定行的匹配数据。"""
        if 0 <= row < len(self._matches):
            return self._matches[row]
        return None


class _SearchResultTooltip(StyledTooltip):
    """为搜索结果项提供的手动控制版 StyledTooltip。

    屏蔽父控件 hover 自动显示逻辑，改由 delegate 的 helpEvent 驱动。
    支持多行自动换行与自适应宽高，字号跟随应用默认字体，不显示箭头指示器。
    """

    MAX_CONTENT_WIDTH = 320

    def __init__(self, parent_widget: QWidget) -> None:
        super().__init__(parent_widget, "", placement="right")

    def _base_font(self) -> QFont:
        """返回跟随应用默认字号的字体，并统一为常规字重。"""
        font = super()._base_font()
        font.setWeight(QFont.Normal)
        return font

    def set_tooltip_text(self, text: str) -> None:
        """更新提示内容并重新计算尺寸。"""
        self._text = text
        self._compute_sizes()
        self.setFixedSize(self._total_w, self._total_h)
        self.update()

    def eventFilter(self, obj: QWidget, event: QEvent) -> bool:  # type: ignore[override]
        """仅在鼠标离开父控件时隐藏，其余事件全部透传。"""
        if obj is self._parent and event.type() == QEvent.Leave:
            self.hide()
        return False

    def _compute_sizes(self) -> None:
        """按最大宽度自动换行计算纯气泡内容尺寸。"""
        font = self._base_font()
        fm = QFontMetrics(font)
        if self._text:
            wrap_rect = fm.boundingRect(
                QRect(0, 0, self.MAX_CONTENT_WIDTH, 0),
                Qt.TextWrapAnywhere | Qt.AlignLeft,
                self._text,
            )
            text_w = wrap_rect.width()
            text_h = wrap_rect.height()
        else:
            text_w = 0
            text_h = fm.height()

        self._content_w = max(text_w + PADDING_H * 2, 30)
        self._content_h = text_h + PADDING_V * 2
        self._font = font
        self._total_w = self._content_w
        self._total_h = self._content_h
        self.setFixedSize(int(self._total_w), int(self._total_h))

    def position_for(self, item_global_rect: QRect) -> QPoint:
        """根据列表项全局矩形计算 tooltip 左上角位置，优先右侧，超出屏幕则翻转到左侧。"""
        screen = QApplication.primaryScreen().availableGeometry()
        placements = ["right", "left"]

        for placement in placements:
            if placement == "right":
                x = item_global_rect.right() + GAP
                y = item_global_rect.center().y() - self._total_h / 2
            else:
                x = item_global_rect.left() - GAP - self._total_w
                y = item_global_rect.center().y() - self._total_h / 2

            tr = QRectF(float(x), float(y), float(self._total_w), float(self._total_h))
            if screen.contains(tr.toRect()):
                self._actual = placement
                return QPoint(int(x), int(y))

        self._actual = "right"
        return QPoint(
            int(item_global_rect.right() + GAP),
            int(item_global_rect.center().y() - self._total_h / 2),
        )

    def paintEvent(self, event: QEvent) -> None:  # type: ignore[override]
        """自绘圆角气泡（无箭头），并支持多行文本。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        bubble_bg = tm.alpha_of(tm.surface, 90)
        bubble_border = tm.alpha_of(tm.mid if tm.is_dark_theme() else tm.text, 40)
        text_color = tm.text

        cw = self._content_w
        ch = self._content_h
        bubble = QRectF(0.0, 0.0, float(cw), float(ch))

        path = QPainterPath()
        path.addRoundedRect(bubble, float(BORDER_RADIUS), float(BORDER_RADIUS))

        painter.setPen(QPen(bubble_border, 1.0))
        painter.setBrush(bubble_bg)
        painter.drawPath(path)

        if self._text:
            painter.setPen(text_color)
            painter.setFont(self._font)
            text_rect = QRectF(
                bubble.x() + PADDING_H,
                bubble.y() + PADDING_V,
                cw - PADDING_H * 2,
                ch - PADDING_V * 2,
            )
            painter.drawText(
                text_rect,
                Qt.AlignLeft | Qt.AlignTop | Qt.TextWrapAnywhere,
                self._text,
            )


class _SearchResultDelegate(QStyledItemDelegate):
    """搜索结果项委托：绘制“前5字 + 加粗关键字 + 后5字”，并处理 hover 提示。"""

    def __init__(self, list_view: QListView, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._list_view = list_view
        self._tooltip = _SearchResultTooltip(list_view)

    def sizeHint(self, option: QStyleOptionViewItem, index: QModelIndex) -> QSize:  # noqa: U100
        return QSize(0, 32)

    def paint(
        self,
        painter: QPainter,
        option: QStyleOptionViewItem,
        index: QModelIndex,
    ) -> None:
        rect = option.rect
        is_selected = bool(option.state & QStyle.State_Selected)
        is_focused = bool(option.state & QStyle.State_HasFocus)
        if is_selected and is_focused:
            bg = tm.accent
            text_color = tm.white
            keyword_color = tm.white
        elif is_selected:
            bg = tm.accent
            text_color = tm.white
            keyword_color = tm.white
        elif option.state & QStyle.State_MouseOver:
            bg = tm.alpha_of(tm.text, 10)
            text_color = tm.text
            keyword_color = tm.accent
        else:
            bg = tm.transparent
            text_color = tm.text
            keyword_color = tm.accent

        painter.fillRect(rect, bg)

        before = index.data(_SearchResultModel.BeforeRole) or ""
        keyword = index.data(_SearchResultModel.KeywordRole) or ""
        after = index.data(_SearchResultModel.AfterRole) or ""

        left_margin = 12
        right_margin = 12
        max_width = max(0, rect.width() - left_margin - right_margin)

        normal_font = QFont(option.font)
        bold_font = QFont(option.font)
        bold_font.setBold(True)

        fm_normal = QFontMetrics(normal_font)
        fm_bold = QFontMetrics(bold_font)

        prefix_w = fm_normal.horizontalAdvance(before)
        keyword_w = fm_bold.horizontalAdvance(keyword)
        suffix_w = fm_normal.horizontalAdvance(after)

        # 如果总宽度超过可用空间，从上下文两侧等比例截断。
        total_w = prefix_w + keyword_w + suffix_w
        if total_w > max_width and total_w > 0:
            ratio = max_width / total_w
            before = _elide_to_width(before, fm_normal, int(prefix_w * ratio))
            keyword = _elide_to_width(keyword, fm_bold, int(keyword_w * ratio))
            after = _elide_to_width(after, fm_normal, int(suffix_w * ratio))
            prefix_w = fm_normal.horizontalAdvance(before)
            keyword_w = fm_bold.horizontalAdvance(keyword)
            suffix_w = fm_normal.horizontalAdvance(after)

        baseline = int(rect.top() + (rect.height() - fm_normal.height()) / 2 + fm_normal.ascent())
        x = int(rect.left() + left_margin)

        painter.setFont(normal_font)
        painter.setPen(text_color)
        painter.drawText(x, baseline, before)
        x += prefix_w

        painter.setFont(bold_font)
        painter.setPen(keyword_color)
        painter.drawText(x, baseline, keyword)
        x += keyword_w

        painter.setFont(normal_font)
        painter.setPen(text_color)
        painter.drawText(x, baseline, after)

    def helpEvent(
        self,
        event: QHelpEvent,
        view: QAbstractItemView,
        option: QStyleOptionViewItem,  # noqa: U100
        index: QModelIndex,
    ) -> bool:
        if event.type() == QEvent.ToolTip and index.isValid():
            match_obj = index.data(_SearchResultModel.MatchRole)
            if not isinstance(match_obj, _SearchMatch):
                return False

            context = index.data(_SearchResultModel.ContextRole) or ""
            text = (
                f"{context}\n"
                f"字符进度 {match_obj.progress}%  ·  "
                f"行号进度 {match_obj.line_progress}%  ·  "
                f"第 {match_obj.line} 行"
            )
            self._tooltip.set_tooltip_text(text)

            rect = view.visualRect(index)
            global_top_left = view.viewport().mapToGlobal(rect.topLeft())
            item_global_rect = QRect(global_top_left, rect.size())
            self._tooltip.move(self._tooltip.position_for(item_global_rect))
            self._tooltip.setWindowOpacity(1.0)
            self._tooltip.show()
            self._tooltip.raise_()
            return True

        if event.type() == QEvent.Leave:
            self._tooltip.hide()
            return True

        return super().helpEvent(event, view, option, index)


def _elide_to_width(text: str, fm: QFontMetrics, max_width: int) -> str:
    """按给定 QFontMetrics 截断文本，保留末尾允许放不下时裁剪。"""
    if not text:
        return ""
    if fm.horizontalAdvance(text) <= max_width:
        return text
    # 二分查找最长可容纳长度
    low, high = 0, len(text)
    while low < high:
        mid = (low + high + 1) // 2
        if fm.horizontalAdvance(text[:mid]) <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low]


@dataclass
class _SearchState:
    """当前搜索会话状态。"""

    pattern: str
    flags: int
    text: str
    resume_pos: int = 0
    has_more: bool = False
    regex_enabled: bool = False
    case_sensitive: bool = False
    view: str = ""


# ──────────────────────────────────────────────────────────────────────────────
# 文本预览器布局
# ──────────────────────────────────────────────────────────────────────────────

#: 文本 / 代码预览的默认字号（px）。``Ctrl+0`` 重置到此值。
_DEFAULT_TEXT_FONT_SIZE = 13


class TextPreviewerLayout(QWidget):
    """文本预览器布局。

    顶栏固定 48px，包含文件名/编码标签与常用操作按钮；
    内容区域使用 QStackedLayout 切换源码、Markdown 渲染与未加载覆盖层。

    Signals:
        close_requested: 关闭预览请求信号
    """

    close_requested = Signal()

    FONT_SIZE_MIN = 8
    FONT_SIZE_MAX = 32
    FONT_SIZE_STEP = 1
    DEFAULT_FONT_SIZE = 14
    #: 字号滑条防抖窗口（ms）：Markdown 模式下连续滑动合并为最终一次渲染
    FONT_DEBOUNCE_MS = 120
    _SEARCH_BATCH_SIZE = 100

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
        self._global_font = global_font or QFont("Segoe UI", self.DEFAULT_FONT_SIZE)
        self._settings_manager = settings_manager
        self._standalone = standalone

        self._current_file: str = ""
        self._current_text: str = ""
        self._current_raw: Optional[bytes] = None
        self._current_encoding: str = ""
        self._current_mode: str = "plain"
        self._highlighter: Optional[_TextHighlighter] = None
        self._fullscreen: bool = False
        self._fullscreen_host: Optional[PreviewFullscreenHost] = None

        # 源码视图默认（且固定）自动换行
        # 预览器正文字号固定为 14px，独立于全局控件字号，确保代码/文本/Markdown 可读。
        self._base_font_size: int = self.DEFAULT_FONT_SIZE
        self._font_size: int = self._base_font_size
        self._zoom_popup: Optional[_ZoomPopup] = None
        # 弹窗外点击手势状态：按下挂起 → 释放时若无窗口拖拽则收起弹窗
        self._popup_press_pending: bool = False
        self._popup_drag_moved: bool = False
        self._markdown_renderer: Optional[_MarkdownRenderer] = (
            _MarkdownRenderer(font_size=self._font_size)
            if _MarkdownRenderer.is_available()
            else None
        )
        # Markdown 渲染异步化状态：token 递增使旧渲染任务结果失效；
        # 在途任务列表持有引用防 GC（QRunnable 用完即弃）。
        self._md_render_token: int = 0
        self._md_render_tasks: list[_MarkdownRenderTask] = []
        # 编码探测异步化状态：token 递增使旧探测任务结果失效；在途任务列表
        # 持有引用防 GC。快速链（utf-8 → latin-1）先显示防空白，探测完成后
        # 回调重渲染——探测结果与快速链编码一致时跳过重渲染避免闪烁。
        self._enc_detect_token: int = 0
        self._enc_detect_tasks: list[_EncodingDetectTask] = []
        self._fast_encoding: str = ""
        # 文件读取/解码异步化状态：token 递增使旧任务失效；kind 区分首次
        # 加载、编码切换、探测回写，决定是否启动探测/是否保持加载遮罩。
        self._load_token: int = 0
        self._load_kind: str = ""
        self._text_load_tasks: list[_TextLoadTask] = []
        self._loading_overlay_active: bool = False
        #: 加载态下已投递 Markdown 渲染、等待完成后撤遮罩
        self._md_render_pending: bool = False
        # 字号滑条防抖：仅 Markdown 模式启用，合并连续滑动为最终一次渲染
        self._font_debounce_timer: Optional[QTimer] = None
        # AI 功能入口（默认关闭）：开关由宿主（统一预览器 / 主窗口）在创建
        # 后经 set_ai_entry_enabled 下发；关闭时按钮不进顶栏、抽屉不创建。
        # 抽屉按需惰性创建，内容留空（AI 实际能力为长期规划）。
        self._ai_entry_enabled: bool = False
        self._ai_drawer: Optional[StyledDrawer] = None

        self._init_ui()
        self._connect_theme()
        # 注册快捷键处理器（区域 preview.text，全屏同样生效）
        self._register_shortcuts()

        self._apply_stylesheet()

        # 默认面板样式（独立运行与主窗口调用保持一致）
        mid = tm.mid
        txt = tm.text
        fill_color = f"rgba({txt.red()},{txt.green()},{txt.blue()},{5 / 100})"
        border_color = f"rgba({mid.red()},{mid.green()},{mid.blue()},{50 / 100})"
        self.set_section_styles(fill_color, border_color)

        # 安装应用级事件过滤，用于缩放弹窗外部点击/窗口移动关闭
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    # ── 快捷键（注册表驱动） ──────────────────────────────────────────────

    def _register_shortcuts(self) -> None:
        """登记文本 / 代码预览区域的快捷键处理器。"""
        try:
            from sopeek.core.shortcuts import defer_call, shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.register_many(
                {
                    "preview.text.scroll_up": lambda: self._scroll_lines(-1),
                    "preview.text.scroll_down": lambda: self._scroll_lines(+1),
                    "preview.text.font_up": lambda: self._on_wheel_font_size_change(+1),
                    "preview.text.font_down": lambda: self._on_wheel_font_size_change(-1),
                    "preview.text.font_reset": lambda: self._apply_font_size_from_zoom(
                        _DEFAULT_TEXT_FONT_SIZE
                    ),
                    "preview.text.toggle_search": self._toggle_search_drawer,
                    "preview.text.toggle_render": self._on_render_toggle,
                    "preview.text.fullscreen": lambda: defer_call(self._on_maxsize_toggle),
                },
                owner=self,
            )
            dispatcher.register_escape_provider("preview.text", self)
        except Exception as exc:  # noqa: BLE001 - 快捷键登记失败不阻塞预览
            from sopeek.utils.app_logger import warning

            warning(f"文本预览器快捷键登记失败: {exc}")

    def _unregister_shortcuts(self) -> None:
        """注销本预览器登记的快捷键处理器（幂等）。"""
        try:
            from sopeek.core.shortcuts import shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.unregister_owner(self)
            dispatcher.unregister_escape_provider("preview.text")
        except Exception:  # noqa: BLE001 - 清理阶段忽略
            pass

    def escape_handlers(self) -> list:
        """``Esc`` 消费链：先关搜索抽屉，再关 AI 抽屉。"""
        return [self._esc_close_search, self._esc_close_ai]

    def _esc_close_search(self) -> bool:
        """搜索抽屉打开时关闭它。"""
        drawer = getattr(self, "_search_drawer", None)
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

    def _scroll_lines(self, direction: int) -> None:
        """``↑`` / ``↓``：上下翻动视口高度的 80%。

        Args:
            direction: -1 向上 / +1 向下。
        """
        widget = self._active_text_widget()
        if widget is None:
            return
        bar = widget.verticalScrollBar()
        step = int(bar.pageStep() * 0.8)
        bar.setValue(bar.value() + step * direction)

    def _active_text_widget(self):
        """返回当前可见视图的文本控件（覆盖层可见时返回 None）。

        ``_content_stack`` 是 ``QStackedLayout``：0 = 源码视图，
        1 = Markdown 渲染视图，2 = 加载 / 错误覆盖层。

        Returns:
            Optional[QTextEdit]: 当前视图的文本控件。
        """
        try:
            index = self._content_stack.currentIndex()
        except (AttributeError, RuntimeError):
            return None
        if index == 0:
            return getattr(self._source_view, "_text_edit", None)
        if index == 1:
            return getattr(self._markdown_view, "_text_browser", None)
        return None

    # ── UI 初始化 ─────────────────────────────────────────────────────────────

    def _init_ui(self) -> None:
        """初始化顶栏 + 内容区布局。"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        # 顶栏（48px 固定高度，与 PDF / 图片预览器一致）
        self._top_bar = PreviewToolbarFrame()
        self._top_bar.setObjectName("TextPreviewerTopBar")
        self._top_bar.setFixedHeight(48)
        self._build_top_bar()
        layout.addWidget(self._top_bar)

        # 内容区（自适应拉伸）
        # index 0 = 源码视图（_SourceView 内部 _text_edit）
        # index 1 = Markdown 渲染视图（带自定义 StyledScrollBar）
        # index 2 = 未加载覆盖层（QLabel 提示）
        self._content_area = QFrame()
        self._content_area.setObjectName("TextPreviewerContent")
        self._content_area.setFrameShape(QFrame.NoFrame)
        self._content_stack = QStackedLayout(self._content_area)
        self._content_stack.setContentsMargins(0, 0, 0, 0)

        # index 0：源码视图
        self._source_view = _SourceView(self._content_area)
        self._content_stack.addWidget(self._source_view)

        # index 1：Markdown 渲染视图
        self._markdown_view = _MarkdownView(self._content_area)
        self._content_stack.addWidget(self._markdown_view)

        # Ctrl+滚轮字号缩放：两个内容视图统一上报到布局的字号链路
        # （与缩放弹窗滑条共用 _apply_font_size_from_zoom）
        self._source_view._text_edit.font_size_change_requested.connect(
            self._on_wheel_font_size_change
        )
        self._markdown_view._text_browser.font_size_change_requested.connect(
            self._on_wheel_font_size_change
        )

        # 字号初始化需要在源码视图和 Markdown 视图都创建完成后执行
        self._apply_font_size()

        # index 2：未加载覆盖层
        self._overlay = QWidget()
        self._overlay.setObjectName("TextPreviewerOverlay")
        overlay_layout = QVBoxLayout(self._overlay)
        overlay_layout.setAlignment(Qt.AlignCenter)
        overlay_layout.setSpacing(16)

        # 加载圆环（仅读取/解码/渲染中显示）
        self._loading_spinner = StyledLoading(size="lg")
        self._loading_spinner.setVisible(False)
        overlay_layout.addWidget(self._loading_spinner, 0, Qt.AlignCenter)

        self._placeholder = QLabel("选择文本文件开始预览")
        self._placeholder.setAlignment(Qt.AlignCenter)
        register_widget_qss(self._placeholder,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        overlay_layout.addWidget(self._placeholder)

        # "选择文件"按钮（仅 standalone 模式）
        self._browse_btn: Optional[QPushButton] = None
        if self._standalone:
            self._browse_btn = QPushButton("选择文本文件")
            self._browse_btn.setFixedSize(160, 40)
            self._browse_btn.setCursor(Qt.PointingHandCursor)
            self._browse_btn.clicked.connect(self._on_browse_file)
            self._style_browse_button()
            overlay_layout.addWidget(self._browse_btn, alignment=Qt.AlignCenter)

        self._content_stack.addWidget(self._overlay)

        # 初始显示覆盖层
        self._content_stack.setCurrentIndex(2)

        layout.addWidget(self._content_area, stretch=1)

        # 左右侧边栏抽屉（内容区创建后才能初始化）；AI 抽屉按需惰性创建
        self._init_search_drawer()
        self._search_drawer.hide()

    def _build_top_bar(self) -> None:
        """构建顶栏（参考 Windows 照片查看器功能栏布局）。

        最左：搜索（固定角）；中部功能组：格式 / AI / 缩放 / 源码切换；最右：全屏。
        """
        # 最左固定角：搜索按钮（打开左侧搜索抽屉）
        search_icon = str(icons_dir() / "search.svg")
        self._search_btn = StyledButton("", variant="ghost", size="sm", icon=search_icon)
        self._search_btn.setFixedSize(32, 32)
        self._search_btn.setToolTip("搜索")
        self._search_btn.clicked.connect(self._toggle_search_drawer)
        self._top_bar.add_left(self._search_btn)

        # 中部左段：编码选择下拉框（无框标题模式：默认“格式▾”，选中后双行）
        self._encoding_combo = StyledComboBox(
            items=["自动识别"] + ENCODING_LIST, size="sm", title="格式", flat=True
        )
        self._encoding_combo.setCurrentIndex(0)
        # 新预览文件的初始默认态：仅显示“格式”+ 小三角
        self._encoding_combo.reset_title_only()
        self._update_encoding_combo_width()
        self._encoding_combo.setToolTip("选择解码编码")
        self._encoding_combo.selection_made.connect(self._on_encoding_selected)
        self._top_bar.add_leading(self._encoding_combo)

        # 中部右段：AI 图标按钮（打开右侧 AI 抽屉；默认关闭时不进顶栏，
        # 由 set_ai_entry_enabled 运行时挂载/摘除）
        ai_icon = str(icons_dir() / "ai.svg")
        self._ai_btn = StyledButton("", variant="ghost", size="sm", icon=ai_icon)
        self._ai_btn.setFixedSize(32, 32)
        self._ai_btn.setToolTip("AI 功能")
        self._ai_btn.clicked.connect(self._toggle_ai_drawer)
        if self._ai_entry_enabled:
            self._top_bar.add_trailing(self._ai_btn)

        # 中部右段：缩放图标按钮（打开字号弹窗）
        zoom_icon = str(icons_dir() / "zoom.svg")
        self._zoom_btn = StyledButton("", variant="ghost", size="sm", icon=zoom_icon)
        self._zoom_btn.setFixedSize(32, 32)
        self._zoom_btn.setToolTip("缩放")
        self._zoom_btn.clicked.connect(self._on_zoom_clicked)
        self._top_bar.add_trailing(self._zoom_btn)

        # 中部右段：源码 / 渲染切换按钮（仅 Markdown 可见）
        self._render_toggle_btn = StyledButton("源码", variant="ghost", size="sm")
        self._render_toggle_btn.setFixedSize(48, 32)
        self._render_toggle_btn.setToolTip("切换源码 / 渲染视图")
        self._render_toggle_btn.setVisible(False)
        self._render_toggle_btn.clicked.connect(self._on_render_toggle)
        self._render_toggle_btn.installEventFilter(self)
        self._top_bar.add_trailing(self._render_toggle_btn)

        # 折叠优先级：次要功能先收进「更多」菜单（AI 入口关闭时不参与折叠）
        priority = [
            self._render_toggle_btn,
            self._zoom_btn,
            self._encoding_combo,
        ]
        if self._ai_entry_enabled:
            priority.insert(1, self._ai_btn)
        self._top_bar.set_overflow_priority(priority)

        # 最右：最大化 / 还原窗口按钮
        self._maxsize_icon_path = str(icons_dir() / "maxsize.svg")
        self._minisize_icon_path = str(icons_dir() / "minisize.svg")
        self._maxsize_btn = StyledButton(
            "", variant="ghost", size="sm", icon=self._maxsize_icon_path
        )
        self._maxsize_btn.setFixedSize(32, 32)
        self._maxsize_btn.setToolTip("最大化")
        self._maxsize_btn.clicked.connect(self._on_maxsize_toggle)
        self._top_bar.add_right(self._maxsize_btn)

    # ── 公共接口 ────────────────────────────────────────────────────────────

    def _show_loading(self, text: str) -> None:
        """显示加载覆盖页（圆环 + 状态文本）。"""
        self._loading_overlay_active = True
        self._placeholder.setText(text)
        self._loading_spinner.setVisible(True)
        self._content_stack.setCurrentIndex(2)

    def _hide_loading(self, target_index: int) -> None:
        """隐藏加载圆环并切到指定内容页。

        Args:
            target_index: 内容页索引（0=源码，1=Markdown 渲染）。
        """
        self._loading_overlay_active = False
        self._loading_spinner.setVisible(False)
        self._content_stack.setCurrentIndex(target_index)

    def _show_error_overlay(self, text: str) -> None:
        """显示错误文本（覆盖页，隐藏圆环）。"""
        self._loading_overlay_active = False
        self._md_render_pending = False
        self._loading_spinner.setVisible(False)
        self._current_text = text
        self._source_view._text_edit.setPlainText(text)
        self._source_view._text_edit.setReadOnly(True)
        self._source_view._sync_from_internal()
        self._placeholder.setText(text)
        self._content_stack.setCurrentIndex(2)

    def set_text_content(
        self,
        text: str,
        file_path: str = "",
        encoding: str = "",
    ) -> None:
        """设置文本内容并选择正确的预览模式（无原始字节，不可切换编码）。

        Args:
            text: 文件文本内容。
            file_path: 文件路径（用于判断视图模式和高亮语言）。
            encoding: 文件编码名称。
        """
        # 直接注入内容：使在途读取/探测/渲染任务全部过期并退出加载态
        self._load_token += 1
        self._enc_detect_token += 1
        self._md_render_token += 1
        self._loading_overlay_active = False
        self._md_render_pending = False
        self._loading_spinner.setVisible(False)
        self._current_raw = None
        if hasattr(self, "_encoding_combo") and self._encoding_combo is not None:
            self._encoding_combo.setCurrentIndex(0)
            self._encoding_combo.reset_title_only()
            self._update_encoding_combo_width()
        self._set_decoded_text(text, file_path, encoding)

    def set_file(self, file_path: str) -> None:
        """读取文件并设置预览内容（读取/解码在后台线程执行）。

        读取与快速回退解码经 :class:`_TextLoadTask` 池任务完成；编码探测
        仍由 :class:`_EncodingDetectTask` 异步执行。加载期间内容区显示
        圆环 + 状态文本；Markdown 模式保持到首次渲染完成。

        Args:
            file_path: 要预览的文件路径。
        """
        # 切换文件前收起缩放弹窗，避免残留旧文件的字号状态
        self._close_zoom_popup()
        if hasattr(self, "_encoding_combo") and self._encoding_combo is not None:
            self._encoding_combo.setCurrentIndex(0)
            self._encoding_combo.reset_title_only()
            self._update_encoding_combo_width()

        # 使旧读取/探测/渲染任务全部过期
        self._load_token += 1
        token = self._load_token
        self._enc_detect_token += 1
        self._md_render_token += 1

        path = Path(file_path)
        self._current_file = str(path)
        self._current_raw = None
        self._fast_encoding = ""

        if not path.exists() or not path.is_file():
            self._show_error_overlay(f"无法读取文件: {file_path}")
            return

        self._show_loading("正在读取并解码文件…")
        self._start_text_load(
            token, file_path=str(path), encoding="auto", kind="initial"
        )

    def _start_text_load(
        self,
        token: int,
        *,
        file_path: Optional[str] = None,
        raw: Optional[bytes] = None,
        encoding: str = "auto",
        kind: str,
    ) -> None:
        """投递文本读取/解码池任务。

        Args:
            token: 请求令牌（陈旧结果丢弃用）。
            file_path: 待读取文件路径；提供时忽略 ``raw``。
            raw: 内存原始字节（切换编码/探测回写时使用）。
            encoding: 目标编码名或 ``"auto"``。
            kind: 请求种类（initial/encoding_auto/encoding_explicit/detect）。
        """
        self._load_kind = kind
        task = _TextLoadTask(
            token,
            file_path=file_path,
            raw=raw,
            encoding=encoding,
        )
        task.done.connect(self._on_text_loaded)
        self._track_text_load_task(task)
        task.start()

    def _track_text_load_task(self, task: "_TextLoadTask") -> None:
        """记录在途读取/解码任务引用（防 GC），完成时自动移除。"""
        task.done.connect(
            lambda *args, tk=task: self._untrack_text_load_task(tk)
        )
        self._text_load_tasks.append(task)

    def _untrack_text_load_task(self, task: "_TextLoadTask") -> None:
        """任务完成后从在途列表移除（防御 C++ 对象已销毁）。"""
        try:
            if task in self._text_load_tasks:
                self._text_load_tasks.remove(task)
        except RuntimeError:
            pass

    def _on_text_loaded(
        self,
        token: int,
        ok: bool,
        raw: object,
        text: str,
        encoding: str,
        error: str,
    ) -> None:
        """读取/解码任务完成回调（令牌守卫，UI 线程）。

        Args:
            token: 投递时的请求令牌。
            ok: 是否成功。
            raw: 原始字节（失败为 None）。
            text: 解码文本。
            encoding: 实际使用的编码名。
            error: 失败消息。
        """
        if token != self._load_token:
            return
        kind = self._load_kind
        if not ok:
            if kind == "detect":
                # 探测后的静默重解码失败：保留当前已显示内容，不打断阅读
                return
            self._show_error_overlay(
                f"读取文件失败: {error}" if kind == "initial" else f"解码失败: {error}"
            )
            return

        self._current_raw = raw if isinstance(raw, bytes) else None
        self._fast_encoding = encoding

        defer = self._loading_overlay_active
        self._set_decoded_text(
            text, self._current_file, encoding, defer_switch=defer
        )

        if kind in ("initial", "encoding_auto"):
            if self._current_raw is not None:
                self._start_encoding_detect(self._current_raw, self._current_file)

        if not defer:
            return
        if self._md_render_pending:
            # Markdown 异步渲染尚未完成：保持圆环与覆盖页
            self._placeholder.setText("正在渲染 Markdown…")
            return
        self._hide_loading(0)

    def _set_decoded_text(
        self,
        text: str,
        file_path: str,
        encoding: str,
        *,
        defer_switch: bool = False,
    ) -> None:
        """设置已解码的文本内容并选择正确的预览模式。

        Args:
            text: 文件文本内容。
            file_path: 文件路径（用于判断视图模式和高亮语言）。
            encoding: 文件编码名称。
            defer_switch: True 时只灌数据/启动渲染，不切换内容页；由调用方
                （加载完成/渲染回调）负责切页与隐藏圆环。
        """
        self._current_text = text
        self._current_file = file_path
        self._current_encoding = encoding
        self._current_mode = self._detect_view_mode(file_path)

        self._clear_search_results()

        # 重置渲染/源码按钮可见性
        self._render_toggle_btn.setVisible(False)
        self._md_render_pending = False

        # 总是先把文本写入源码视图
        self._source_view._text_edit.setPlainText(text)
        self._source_view._text_edit.setReadOnly(True)
        self._source_view._sync_from_internal()

        if self._current_mode == "markdown" and MARKDOWN_AVAILABLE:
            self._render_toggle_btn.setVisible(True)
            if self._render_markdown():
                self._render_toggle_btn.setText("源码")
                if defer_switch:
                    # 加载态：等待渲染回调再切页/撤遮罩
                    self._md_render_pending = True
                else:
                    self._content_stack.setCurrentIndex(1)
            else:
                # 渲染失败时回退为带语法高亮的源码视图
                self._render_toggle_btn.setVisible(False)
                self._apply_highlighter(language=self._get_language(file_path))
                if not defer_switch:
                    self._content_stack.setCurrentIndex(0)
        elif self._current_mode == "markdown":
            # markdown 包不可用时当作带语法高亮的源码处理，并隐藏渲染切换按钮
            self._render_toggle_btn.setVisible(False)
            self._apply_highlighter(language=self._get_language(file_path))
            if not defer_switch:
                self._content_stack.setCurrentIndex(0)
        elif self._current_mode == "code":
            self._apply_highlighter(language=self._get_language(file_path))
            if not defer_switch:
                self._content_stack.setCurrentIndex(0)
        else:
            self._apply_highlighter(language=None)
            if not defer_switch:
                self._content_stack.setCurrentIndex(0)

    def _on_encoding_selected(self, text: str) -> None:
        """编码下拉框选择变化：后台用内存原始字节重新解码。

        ``自动识别`` 走快速链显示 + 后台探测回调；指定编码按名称解码。
        两者均经 :class:`_TextLoadTask` 池任务执行，UI 线程不阻塞。

        Args:
            text: 下拉框显示文本（``自动识别`` 或具体编码名）。
        """
        self._update_encoding_combo_width()
        if self._current_raw is None:
            return
        encoding = text if text != "自动识别" else "auto"
        # 用户显式切换编码：取消尚未完成的探测回写，避免覆盖用户选择
        self._enc_detect_token += 1
        self._load_token += 1
        token = self._load_token
        kind = "encoding_auto" if encoding == "auto" else "encoding_explicit"
        self._show_loading("正在解码文本…")
        self._start_text_load(
            token,
            raw=self._current_raw,
            encoding=encoding,
            kind=kind,
        )

    def _start_encoding_detect(self, raw: bytes, path: str) -> None:
        """投递编码探测任务（token 递增使旧任务结果失效）。

        Args:
            raw: 文件原始字节（全文件采样窗口）。
            path: 文件绝对路径（native 缓存键）。
        """
        self._enc_detect_token += 1
        token = self._enc_detect_token
        task = _EncodingDetectTask(raw, path)
        task.done.connect(
            lambda detected, t=token: self._on_encoding_detected(t, detected)
        )
        self._track_enc_detect_task(task)
        task.start()

    def _track_enc_detect_task(self, task: _EncodingDetectTask) -> None:
        """记录在途探测任务引用（防 GC），任务完成时自动移除。"""
        task.done.connect(lambda *args, tk=task: self._untrack_enc_detect_task(tk))
        self._enc_detect_tasks.append(task)

    def _untrack_enc_detect_task(self, task: _EncodingDetectTask) -> None:
        """任务完成后从在途列表移除（防御 C++ 对象已销毁）。"""
        try:
            if task in self._enc_detect_tasks:
                self._enc_detect_tasks.remove(task)
        except RuntimeError:
            pass

    def _on_encoding_detected(self, token: int, detected: str) -> None:
        """编码探测后台结果回写（令牌守卫：陈旧结果直接丢弃）。

        探测无结果（空串 / native 置信度 <0.5 → 快速链已覆盖 ``utf-8 → 
        latin-1``）→ 保持快速链显示；探测出具体编码 → 以后台任务重新解码
        渲染。探测结果与快速链编码一致（如普通 utf-8 文件）→ 跳过重渲染
        避免闪烁。

        Args:
            token: 投递时的探测令牌。
            detected: 探测出的编码名（空串表示无结果）。
        """
        if token != self._enc_detect_token:
            return
        if self._current_raw is None:
            return
        if not detected:
            return
        if detected == self._fast_encoding:
            self._current_encoding = detected
            return
        self._load_token += 1
        self._start_text_load(
            self._load_token,
            raw=self._current_raw,
            encoding=detected,
            kind="detect",
        )

    def _init_search_drawer(self) -> None:
        """初始化左侧搜索抽屉面板：搜索框、选项、懒加载结果列表。"""
        self._search_drawer = StyledDrawer(
            orientation="left",
            size="sm",
            bare=True,
            parent=self._content_area,
        )
        register_widget_qss(self._search_drawer.panel,(
            f"#DrawerPanel {{ background-color: {tm.surface.name()}; border: none; }}"
        ))
        # 视口宽度小于抽屉默认宽度时横向缩小以完整显示（组件公开扩展点）
        self._search_drawer.set_panel_width_limit(lambda: self._content_area.width())

        self._init_search_drawer_content()

    def _init_search_drawer_content(self) -> None:
        """构建搜索抽屉内部控件。"""
        panel_layout = self._search_drawer.panel.layout()
        panel_layout.setContentsMargins(16, 16, 16, 16)
        panel_layout.setSpacing(12)

        # 标题
        title = QLabel("搜索")
        register_widget_qss(title,(
            f"color: {tm.text.name()}; font-size: 16px; font-weight: 600; background: transparent;"
        ))
        panel_layout.addWidget(title)

        # 搜索输入行
        search_row = QHBoxLayout()
        search_row.setSpacing(8)
        search_row.setContentsMargins(0, 0, 0, 0)

        self._search_input = StyledLineEdit(size="sm")
        self._search_input.setPlaceholderText("输入关键词…")
        self._search_input.returnPressed.connect(self._do_search)
        search_row.addWidget(self._search_input, stretch=1)

        self._search_action_btn = StyledButton("搜索", variant="primary", size="sm")
        self._search_action_btn.setFixedHeight(30)
        self._search_action_btn.clicked.connect(self._do_search)
        search_row.addWidget(self._search_action_btn)

        panel_layout.addLayout(search_row)

        # 选项行
        options_row = QHBoxLayout()
        options_row.setSpacing(16)
        options_row.setContentsMargins(0, 0, 0, 0)

        self._regex_checkbox = StyledCheckbox(text="使用正则表达式", size="sm")
        self._case_checkbox = StyledCheckbox(text="区分大小写", size="sm")

        options_row.addWidget(self._regex_checkbox)
        options_row.addWidget(self._case_checkbox)
        options_row.addStretch()

        panel_layout.addLayout(options_row)

        # 状态标签
        self._search_status = QLabel("")
        register_widget_qss(self._search_status,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        self._search_status.setWordWrap(True)
        panel_layout.addWidget(self._search_status)

        # 结果列表（QListView + model + delegate 懒加载，使用 styled 滚动条 + 丝滑滚动）
        self._search_model = _SearchResultModel(self)

        class _PaddedSearchListView(VerticalPaddingListViewMixin, QListView):
            pass

        self._search_list = _PaddedSearchListView()
        self._search_list.set_content_vertical_padding(6, 6)
        self._search_list.setModel(self._search_model)
        self._search_list.setItemDelegate(_SearchResultDelegate(self._search_list, self))
        self._search_list.setSelectionMode(QAbstractItemView.SingleSelection)
        self._search_list.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        self._search_list.setVerticalScrollBar(StyledScrollBar(orientation=Qt.Vertical))
        self._search_list.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        StyledScrollArea.apply_to(self._search_list)
        register_widget_qss(self._search_list,(
            "QListView { background: transparent; border: none; outline: none; }"
            "QListView::item { background: transparent; border: none; }"
        ))
        self._search_list.clicked.connect(self._on_search_result_clicked)
        panel_layout.addWidget(self._search_list, stretch=1)

        # 加载更多
        self._load_more_btn = StyledButton("加载更多", variant="secondary", size="sm", block=True)
        self._load_more_btn.setFixedHeight(32)
        self._load_more_btn.clicked.connect(self._load_more_results)
        self._load_more_btn.hide()
        panel_layout.addWidget(self._load_more_btn)

        self._search_state: Optional[_SearchState] = None

    def _init_ai_drawer(self) -> None:
        """初始化右侧 AI 抽屉面板（bare 模式；仅开关开启时惰性创建）。

        抽屉内容留空：AI 实际能力为长期规划（不显示任何占位/引导文案）。
        """
        self._ai_drawer = StyledDrawer(
            orientation="right",
            size="sm",
            bare=True,
            parent=self._content_area,
        )
        register_widget_qss(self._ai_drawer.panel,(
            f"#DrawerPanel {{ background-color: {tm.surface.name()}; border: none; }}"
        ))
        # 视口宽度小于抽屉默认宽度时横向缩小以完整显示（组件公开扩展点）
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
            # 按原位置（编码下拉之后、缩放入口之前）重新挂载
            self._top_bar.add_trailing(self._ai_btn, index=0)
            self._top_bar.set_overflow_priority([
                self._render_toggle_btn,
                self._ai_btn,
                self._zoom_btn,
                self._encoding_combo,
            ])
        else:
            if self._ai_drawer is not None and self._ai_drawer.is_open:
                self._ai_drawer.close_drawer()
            self._top_bar.remove_widget(self._ai_btn)
            self._top_bar.set_overflow_priority([
                self._render_toggle_btn,
                self._zoom_btn,
                self._encoding_combo,
            ])

    def _toggle_search_drawer(self) -> None:
        """切换搜索侧边面板的展开/收起。"""
        if self._search_drawer.is_open:
            self._search_drawer.close_drawer()
        else:
            self._search_drawer.open_drawer()
            # 打开后把焦点交给搜索框（抽屉是覆盖层，不会自动抢焦点）。
            # 动画约 220ms，结束再聚焦一次，保证用户直接输入即可。
            QTimer.singleShot(0, self._focus_search_input)
            QTimer.singleShot(260, self._focus_search_input)

    def _focus_search_input(self) -> None:
        """把键盘焦点放到搜索输入框（抽屉已关闭时忽略）。"""
        try:
            if not self._search_drawer.is_open:
                return
            self._search_input.setFocus(Qt.FocusReason.OtherFocusReason)
        except (AttributeError, RuntimeError):
            pass

    def _focus_search_results(self) -> None:
        """把键盘焦点放到搜索结果列表首项（无结果时回退搜索框）。"""
        try:
            if not self._search_drawer.is_open:
                return
            results = getattr(self, "_search_list", None)
            if results is None:
                return
            if self._search_model.rowCount() > 0:
                results.setFocus(Qt.FocusReason.OtherFocusReason)
                results.setCurrentIndex(self._search_model.index(0, 0))
            else:
                self._search_input.setFocus(Qt.FocusReason.OtherFocusReason)
        except (AttributeError, RuntimeError):
            pass

    def _toggle_ai_drawer(self) -> None:
        """切换 AI 侧边面板的展开/收起（抽屉未创建时为空操作）。"""
        if self._ai_drawer is None:
            return
        if self._ai_drawer.is_open:
            self._ai_drawer.close_drawer()
        else:
            self._ai_drawer.open_drawer()

    def _get_search_corpus(self) -> tuple[str, str]:
        """返回当前可见视图的可搜索文本及其来源标识。

        Returns:
            (text, view)，其中 ``view`` 为 ``"rendered"`` 当 Markdown 渲染视图
            处于激活状态，否则为 ``"source"``。
        """
        if self._content_stack.currentWidget() is self._markdown_view:
            return self._markdown_view._text_browser.toPlainText(), "rendered"
        return self._source_view._text_edit.toPlainText(), "source"

    def _generate_search_matches(
        self,
        text: str,
        pattern: str,
        regex_enabled: bool,
        case_sensitive: bool,
        view: str,
        start: int = 0,
        batch_size: int = _SEARCH_BATCH_SIZE,
    ) -> tuple[list[_SearchMatch], int, bool]:
        """从 ``start`` 开始搜索下一批匹配并生成 ``_SearchMatch``。

        Args:
            text: 被搜索的全文本。
            pattern: 原始关键词或正则表达式。
            regex_enabled: 是否按正则解析 ``pattern``。
            case_sensitive: 是否区分大小写。
            view: 当前搜索的视图来源标识（"source" 或 "rendered"）。
            start: 搜索起始位置。
            batch_size: 本批最多返回的匹配数。

        Returns:
            (匹配列表, 下一批起始位置, 是否还有更多结果)

        Raises:
            re.error: 正则表达式无效时抛出。
        """
        flags = 0 if case_sensitive else re.IGNORECASE
        raw_pattern = pattern if regex_enabled else re.escape(pattern)
        compiled = re.compile(raw_pattern, flags)

        matches: list[_SearchMatch] = []
        resume_pos = start
        has_more = False
        text_len = len(text)
        if text_len == 0:
            return matches, resume_pos, has_more

        total_lines = text.count("\n") + 1
        line = text.count("\n", 0, start) + 1
        prev_line_pos = start

        for m in compiled.finditer(text, pos=start):
            match_start = m.start()
            match_end = m.end()
            matched = m.group(0)
            before = text[max(0, match_start - 5) : match_start]
            after = text[match_end : min(text_len, match_end + 5)]
            tooltip_before = text[max(0, match_start - 20) : match_start]
            tooltip_after = text[match_end : min(text_len, match_end + 20)]

            line_start = text.rfind("\n", 0, match_start) + 1
            line_end = text.find("\n", match_start)
            if line_end == -1:
                line_end = text_len
            context = text[line_start:line_end]
            if len(context) > 80:
                context = context[:77] + "..."

            line += text.count("\n", prev_line_pos, match_start)
            prev_line_pos = match_start
            progress = int(match_start / text_len * 100)
            line_progress = 0 if total_lines <= 1 else int((line - 1) / total_lines * 100)

            matches.append(
                _SearchMatch(
                    start=match_start,
                    end=match_end,
                    keyword=matched,
                    before=before,
                    after=after,
                    context=context,
                    line=line,
                    progress=progress,
                    view=view,
                    tooltip_before=tooltip_before,
                    tooltip_after=tooltip_after,
                    line_progress=line_progress,
                )
            )
            resume_pos = match_end + 1 if match_start == match_end else match_end
            if len(matches) >= batch_size:
                has_more = True
                break

        return matches, resume_pos, has_more

    def _do_search(self) -> None:
        """执行搜索：读取输入并按选项在当前可见视图语料中匹配。"""
        keyword = self._search_input.text().strip()
        self._clear_search_results()

        if not keyword:
            self._load_more_btn.hide()
            self._search_status.setText("请输入搜索关键词")
            return

        text, view = self._get_search_corpus()
        if not text:
            self._load_more_btn.hide()
            self._search_status.setText("当前没有可搜索的文本")
            return

        regex_enabled = self._regex_checkbox.checked
        case_sensitive = self._case_checkbox.checked
        regex_fallback = False

        try:
            matches, resume_pos, has_more = self._generate_search_matches(
                text=text,
                pattern=keyword,
                regex_enabled=regex_enabled,
                case_sensitive=case_sensitive,
                view=view,
                start=0,
                batch_size=self._SEARCH_BATCH_SIZE,
            )
        except re.error:
            regex_fallback = True
            regex_enabled = False
            self._search_status.setText("正则语法错误，已按普通文本搜索")
            matches, resume_pos, has_more = self._generate_search_matches(
                text=text,
                pattern=keyword,
                regex_enabled=False,
                case_sensitive=case_sensitive,
                view=view,
                start=0,
                batch_size=self._SEARCH_BATCH_SIZE,
            )

        if not matches:
            self._load_more_btn.hide()
            self._search_status.setText("未找到匹配")
            return

        self._search_model.add_results(matches)
        self._search_state = _SearchState(
            pattern=keyword,
            flags=0 if case_sensitive else re.IGNORECASE,
            text=text,
            view=view,
            resume_pos=resume_pos,
            has_more=has_more,
            regex_enabled=regex_enabled,
            case_sensitive=case_sensitive,
        )

        if has_more:
            self._load_more_btn.show()
        else:
            self._load_more_btn.hide()

        total_label = f"{len(matches)}+" if has_more else str(len(matches))
        if regex_fallback:
            self._search_status.setText(
                f"正则语法错误，已按普通文本搜索（找到 {total_label} 项匹配）"
            )
        else:
            self._search_status.setText(f"找到 {total_label} 项匹配")

        # 搜索完成：把焦点交给结果列表，用户可直接用 ↑↓ 在结果间移动
        # （用户要求：点搜索后焦点不应停留在搜索框）。
        # 立即与延迟各做一次：立即保证响应，延迟覆盖抽屉动画/批量填充
        # 完成后焦点被其它控件抢走的情况。
        QTimer.singleShot(0, self._focus_search_results)
        QTimer.singleShot(120, self._focus_search_results)

    def _load_more_results(self) -> None:
        """继续搜索并追加下一批结果。"""
        if self._search_state is None or not self._search_state.has_more:
            self._load_more_btn.hide()
            return

        state = self._search_state
        try:
            matches, resume_pos, has_more = self._generate_search_matches(
                text=state.text,
                pattern=state.pattern,
                regex_enabled=state.regex_enabled,
                case_sensitive=state.case_sensitive,
                view=state.view,
                start=state.resume_pos,
                batch_size=self._SEARCH_BATCH_SIZE,
            )
        except re.error:
            state.has_more = False
            self._load_more_btn.hide()
            return

        if not matches:
            state.has_more = False
            self._load_more_btn.hide()
            self._search_status.setText("没有更多结果")
            return

        self._search_model.add_results(matches)
        state.resume_pos = resume_pos
        state.has_more = has_more

        if len(matches) < self._SEARCH_BATCH_SIZE or not has_more:
            self._load_more_btn.hide()

        total = self._search_model.rowCount()
        self._search_status.setText(f"共找到 {total} 项匹配")

    def _on_search_result_clicked(self, index: QModelIndex) -> None:
        """点击搜索结果：仅在当前可见视图内选中对应字符范围。

        如果当前视图与 ``match.view`` 不一致，或者匹配位置已超出目标文本
        范围，则给出状态提示并放弃跳转。
        """
        if not index.isValid():
            return

        match = self._search_model.match_at(index.row())
        if match is None:
            return

        if match.view == "rendered":
            expected_view = self._markdown_view
            target = self._markdown_view._text_browser
        else:
            expected_view = self._source_view
            target = self._source_view._text_edit

        if self._content_stack.currentWidget() is not expected_view:
            self._search_status.setText("请切换回对应视图以跳转")
            return

        if match.end > len(target.toPlainText()):
            self._search_status.setText("搜索结果已过期，请重新搜索")
            return

        cursor = target.textCursor()
        cursor.setPosition(match.start)
        cursor.setPosition(match.end, QTextCursor.KeepAnchor)
        target.setTextCursor(cursor)
        target.ensureCursorVisible()

        if match.view == "rendered":
            target.setFocus()

    def _clear_search_results(self) -> None:
        """清空搜索模型、状态并隐藏加载更多按钮。"""
        if hasattr(self, "_search_model") and self._search_model is not None:
            self._search_model.clear()
        if hasattr(self, "_load_more_btn") and self._load_more_btn is not None:
            self._load_more_btn.hide()
        if hasattr(self, "_search_status") and self._search_status is not None:
            self._search_status.setText("")
        self._search_state = None

    def unified_action_host(self):
        """统一操作按钮宿主：返回本预览器顶栏（New 布局注入用）。"""
        return self._top_bar

    def cleanup(self) -> None:
        """清理预览内容并重置为覆盖层。"""
        # 注销本预览器登记的快捷键处理器（避免陈旧 handler 残留）
        self._unregister_shortcuts()
        if self._fullscreen:
            self._exit_fullscreen()
        # 销毁缩放弹窗，避免清理后残留悬浮窗口（Qt 父级已保证随预览器销毁）
        self._discard_zoom_popup()
        # 令在途 Markdown 渲染/读取解码/编码探测任务结果全部失效
        self._md_render_token += 1
        self._md_render_tasks.clear()
        self._load_token += 1
        self._enc_detect_token += 1
        self._text_load_tasks.clear()
        self._enc_detect_tasks.clear()
        self._loading_overlay_active = False
        self._md_render_pending = False
        self._loading_spinner.setVisible(False)
        if self._font_debounce_timer is not None:
            self._font_debounce_timer.stop()
        if hasattr(self, "_search_drawer") and self._search_drawer is not None:
            self._search_drawer.close_drawer()
        if hasattr(self, "_ai_drawer") and self._ai_drawer is not None:
            self._ai_drawer.close_drawer()
        self._clear_search_results()
        self._source_view._text_edit.clear()
        self._source_view.reset_scrollbars()
        self._markdown_view._text_browser.clear()
        self._markdown_view.reset_scrollbars()
        self._content_stack.setCurrentIndex(2)
        self._current_file = ""
        self._current_text = ""
        self._current_raw = None
        self._current_encoding = ""
        self._current_mode = "plain"
        if self._highlighter is not None:
            self._highlighter.dispose()
            self._highlighter = None
        self._render_toggle_btn.setVisible(False)
        if hasattr(self, "_encoding_combo") and self._encoding_combo is not None:
            self._encoding_combo.setCurrentIndex(0)
            self._encoding_combo.reset_title_only()
            self._update_encoding_combo_width()

    def update_theme(self) -> None:
        """主题切换时刷新样式、高亮器和 Markdown 渲染颜色。"""
        self._apply_stylesheet()
        self._style_browse_button()
        self._source_view._vbar.update()
        self._source_view._hbar.update()

        if self._current_mode in ("code", "markdown") and self._current_text:
            self._apply_highlighter(language=self._get_language(self._current_file))

        if self._current_mode == "markdown" and MARKDOWN_AVAILABLE and self._current_text:
            self._render_markdown()

        # 刷新抽屉面板背景
        if hasattr(self, "_search_drawer") and self._search_drawer is not None:
            register_widget_qss(self._search_drawer.panel,(
                f"#DrawerPanel {{ background-color: {tm.surface.name()}; border: none; }}"
            ))
        if self._ai_drawer is not None:
            register_widget_qss(self._ai_drawer.panel,(
                f"#DrawerPanel {{ background-color: {tm.surface.name()}; border: none; }}"
            ))

    def set_section_styles(self, fill_color: str, border_color: str) -> None:
        """应用面板样式（主题切换时由主窗口调用）。"""
        # 规则必须使用 objectName 选择器限定到自身，避免裸声明级联到
        # 子控件（源码区 / Markdown 区 / 滚动条等）产生多余圆角边框。
        register_widget_qss(self._content_area, ("""
            QFrame#TextPreviewerContent {
                background-color: transparent;
                border: none;
                border-radius: 0px;
            }
        """))
        register_widget_qss(self._overlay, ("""
            QWidget#TextPreviewerOverlay {
                background-color: transparent;
                border: none;
            }
        """))
        for _w in (self._top_bar, self._content_area, self._overlay):
            _w.style().unpolish(_w)
            _w.style().polish(_w)

    # ── 内部辅助 ────────────────────────────────────────────────────────────

    def _detect_view_mode(self, file_path: str) -> str:
        """根据文件后缀判断视图模式。

        Returns:
            "markdown" | "code" | "plain"
        """
        ext = Path(file_path).suffix.lower()
        if ext in MARKDOWN_EXTENSIONS:
            return "markdown"
        if ext in CODE_EXTENSIONS:
            return "code"
        return "plain"

    def _get_language(self, file_path: str) -> str:
        """获取文件路径对应的语法高亮语言标识。"""
        ext = Path(file_path).suffix.lower()
        return CODE_EXTENSIONS.get(ext, "text")

    def _apply_highlighter(self, language: Optional[str] = None) -> None:
        """为源码视图应用语法高亮器（幂等复用，P1.0）。

        同一控件生命周期内只创建一个 ``_TextHighlighter``：切换语言时复用
        实例并 ``rehighlight()``，主题切换只重设配色。旧实现每次调用都
        新建实例且不销毁，导致同一 ``QTextDocument`` 上累积多个高亮器。

        Args:
            language: 语言标识；``None``/``"text"`` 表示移除高亮。
        """
        try:
            document = self._source_view._text_edit.document()
        except RuntimeError:
            return

        if not language or language == "text":
            if self._highlighter is not None:
                self._highlighter.dispose()
                self._highlighter = None
            return

        highlighter = self._highlighter
        attached = None
        if highlighter is not None:
            try:
                attached = highlighter.document()
            except RuntimeError:
                attached = None

        if highlighter is None or attached is not document:
            if highlighter is not None:
                highlighter.dispose()
            self._highlighter = _TextHighlighter(
                document,
                file_path=self._current_file,
                language=language,
                dark_mode=tm.is_dark_theme(),
                owner=self,
            )
            return

        highlighter.set_language(language)
        highlighter.apply_theme(tm.is_dark_theme())

    def _render_markdown(self) -> bool:
        """异步渲染当前文本到 QTextBrowser（render 在池线程，setHtml 回主线程）。

        ``render()`` 经 :class:`_MarkdownRenderTask` 投递到全局线程池执行，
        结果经 ``done`` 信号回 UI 线程后由 :meth:`_on_markdown_rendered`
        回写（令牌守卫丢弃陈旧结果）。调用方在返回 True 时切到渲染视图，
        渲染失败由回调回退源码视图，行为与原同步实现等价。

        Returns:
            markdown 可用且渲染任务已投递时返回 True（结果异步回写）；
            否则返回 False。
        """
        if not MARKDOWN_AVAILABLE or self._markdown_renderer is None:
            return False
        self._md_render_token += 1
        token = self._md_render_token
        # 先清空旧内容，避免渲染期间显示上一个文件的残留内容
        self._markdown_view._text_browser.clear()
        task = _MarkdownRenderTask(
            text=self._current_text,
            file_path=self._current_file,
            font_size=self._font_size,
        )
        task.done.connect(
            lambda ok, html, t=token: self._on_markdown_rendered(t, ok, html)
        )
        self._track_md_render_task(task)
        task.start()
        return True

    def _track_md_render_task(self, task: _MarkdownRenderTask) -> None:
        """记录在途渲染任务引用（防 GC），任务完成时自动移除。"""
        task.done.connect(lambda *args, tk=task: self._untrack_md_render_task(tk))
        self._md_render_tasks.append(task)

    def _untrack_md_render_task(self, task: _MarkdownRenderTask) -> None:
        """任务完成后从在途列表移除（防御 C++ 对象已销毁）。"""
        try:
            if task in self._md_render_tasks:
                self._md_render_tasks.remove(task)
        except RuntimeError:
            pass

    def _on_markdown_rendered(
        self, token: int, ok: bool, html: Optional[str]
    ) -> None:
        """Markdown 渲染后台结果回写（令牌守卫：陈旧结果直接丢弃）。

        Args:
            token: 投递时的渲染令牌。
            ok: 渲染是否成功。
            html: 渲染产物（成功时非空字符串）。
        """
        if token != self._md_render_token:
            return
        self._md_render_pending = False
        if not ok or not html:
            # 渲染失败：回退为带语法高亮的源码视图，避免崩溃
            self._render_toggle_btn.setVisible(False)
            self._apply_highlighter(language=self._get_language(self._current_file))
            self._render_toggle_btn.setText("渲染")
            self._hide_loading(0)
            return

        # 必须在 setHtml 之前更新当前文件与搜索路径：setHtml 期间会同步触发
        # loadResource，若滞后设置会导致新文档按上一个 Markdown 所在目录解析资源。
        if self._current_file:
            base_dir = str(Path(self._current_file).parent)
            self._markdown_view._text_browser.setSearchPaths([base_dir])
        self._markdown_view.set_current_file(self._current_file)

        self._markdown_view._text_browser.setHtml(html)

        # 首次加载/解码触发的渲染：渲染完成后再撤下圆环并切到渲染页
        if self._loading_overlay_active:
            self._hide_loading(1)


    def _apply_stylesheet(self) -> None:
        """应用 Markdown / 源码视图的主题样式。"""
        text_color = tm.text.name()

        register_widget_qss(self._markdown_view._text_browser,(
            f"""
            QTextBrowser#TextPreviewerMarkdownView {{
                background-color: transparent;
                color: {text_color};
                border: none;
                border-radius: 0px;
            }}
        """
        ))
        register_widget_qss(self._source_view._text_edit,(
            f"""
            QTextEdit#TextPreviewerSourceEdit {{
                background: transparent;
                color: {text_color};
                border: none;
                padding: 0px;
                font-family: "Fira Code", Consolas, monospace;
            }}
        """
        ))
        # QAbstractScrollArea 的 viewport 默认按 palette.Base 填色，关闭自绘底色才能透出底层
        self._markdown_view._text_browser.viewport().setAutoFillBackground(False)
        self._source_view._text_edit.viewport().setAutoFillBackground(False)

    def _apply_font_size(self) -> None:
        """将当前字号应用到源码视图和 Markdown 视图。"""
        family = self._global_font.family()
        source_font = QFont(family, self._font_size)
        self._source_view._text_edit.setFont(source_font)
        self._source_view.update_wheel_step_scale()

        md_font = QFont("Microsoft YaHei UI", self._font_size)
        self._markdown_view._text_browser.setFont(md_font)

        if self._markdown_renderer is not None:
            self._markdown_renderer.set_font_size(self._font_size)
            if self._current_mode == "markdown":
                self._render_markdown()

    def _style_browse_button(self) -> None:
        """应用主题色到"选择文本文件"按钮（与 PDF / 图片预览器一致）。"""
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

    # ── 事件槽 ───────────────────────────────────────────────────────────────

    def _on_zoom_clicked(self) -> None:
        """缩放按钮点击：展开/收起字号缩放弹窗。"""
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.close_animated()
            return
        if self._zoom_popup is None:
            self._zoom_popup = _ZoomPopup(parent=self)
        self._zoom_popup.sync_from_parent()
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

    def _apply_font_size_from_zoom(self, font_size: int) -> None:
        """由缩放弹窗驱动，设置新的源码/渲染字号。

        Markdown 模式下经 ``FONT_DEBOUNCE_MS`` 的 singleShot QTimer 合并
        连续滑动（重新滑动重置计时器，只触发最终一次渲染）；其它模式立即
        生效，行为保持不变。防抖期间保留最新字号，最终应用值即最后一次
        滑动的字号。
        """
        self._font_size = max(
            self.FONT_SIZE_MIN, min(self.FONT_SIZE_MAX, int(font_size))
        )
        if self._current_mode == "markdown":
            if self._font_debounce_timer is None:
                self._font_debounce_timer = QTimer(self)
                self._font_debounce_timer.setSingleShot(True)
                self._font_debounce_timer.setInterval(self.FONT_DEBOUNCE_MS)
                self._font_debounce_timer.timeout.connect(self._apply_font_size)
            self._font_debounce_timer.start()
        else:
            self._apply_font_size()

    def _on_wheel_font_size_change(self, delta: int) -> None:
        """Ctrl+滚轮调整字号：复用缩放弹窗的字号链路并同步弹窗显示。

        与字体预览器一致：字号状态立即更新（弹窗滑块/百分比实时跟随），
        Markdown 模式的重新渲染沿用 ``FONT_DEBOUNCE_MS`` 防抖合并。

        Args:
            delta: 字号变化量，+1 或 -1。
        """
        new_size = max(
            self.FONT_SIZE_MIN, min(self.FONT_SIZE_MAX, self._font_size + delta)
        )
        if new_size == self._font_size:
            return
        self._apply_font_size_from_zoom(new_size)
        if self._zoom_popup is not None:
            self._zoom_popup.sync_from_parent()

    def _on_browse_file(self) -> None:
        """独立模式下打开文件选择对话框（仅文本文件）。"""
        filters = "文本文件 (*.txt *.log *.csv *.md *.markdown *.rst *.json *.xml *.html *.css *.js *.ts *.py *.cpp *.c *.h *.java *.cs *.go *.rs);;所有文件 (*.*)"
        file_path, _ = QFileDialog.getOpenFileName(
            self, "选择文本文件", "", filters
        )
        if file_path:
            self.set_file(file_path)

    def _update_encoding_combo_width(self) -> None:
        """编码下拉宽度跟随内容自适应（默认“格式”窄、选中编码后加宽）。"""
        combo = self._encoding_combo
        if combo is None:
            return
        combo.update_size_to_content()
        self._top_bar.request_reflow()

    def _on_render_toggle(self) -> None:
        """在源码与渲染视图之间切换（仅 Markdown 模式）。"""
        self._clear_search_results()
        if self._content_stack.currentIndex() == 0:
            # 当前是源码视图，切换到渲染视图
            if self._render_markdown():
                self._content_stack.setCurrentIndex(1)
                self._render_toggle_btn.setText("源码")
        else:
            # 当前是渲染视图，切换回源码视图
            self._apply_highlighter(language=self._get_language(self._current_file))
            self._content_stack.setCurrentIndex(0)
            self._render_toggle_btn.setText("渲染")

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

    def resizeEvent(self, event) -> None:
        """窗口尺寸变化时同步更新左右侧边栏的遮罩和面板尺寸。"""
        super().resizeEvent(event)
        for drawer_attr in ("_search_drawer", "_ai_drawer"):
            drawer = getattr(self, drawer_attr, None)
            if drawer is not None:
                drawer.refresh_geometry()

    def eventFilter(self, obj: Any, event: QEvent) -> bool:
        """应用级事件过滤：缩放弹窗手势关闭（拖拽豁免）+ 窗口移动跟随/缩放关闭；
        渲染切换按钮显隐变化时重新排列顶栏按钮。
        """
        me = event if isinstance(event, QMouseEvent) else None

        # 弹窗外鼠标按下：仅记录手势起点（不立即关闭）。
        # 拖动主窗口的起点（标题栏 MouseButtonPress → startSystemMove）也是
        # 弹窗外按下，若按下即关闭会导致弹窗在拖拽开始瞬间消失。
        if event.type() == QEvent.MouseButtonPress and me is not None:
            self._popup_drag_moved = False
            if self._zoom_popup is not None and self._zoom_popup.isVisible():
                click_global = me.globalPosition().toPoint()
                pr = QRect(self._zoom_popup.pos(), self._zoom_popup.size())
                self._popup_press_pending = not pr.contains(click_global)
            else:
                self._popup_press_pending = False

        # 窗口移动时把缩放弹窗重新贴到顶栏锚点（跟随窗口移动、不被遮挡）。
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

    def _connect_theme(self) -> None:
        """连接主题切换信号。"""
        tm.theme_changed.connect(self._on_theme_changed)

    def _on_theme_changed(self, theme_name: str) -> None:
        """主题变更时刷新样式。"""
        self.update_theme()
        self._style_browse_button()
        self._top_bar.update()
        # 空状态占位文字随主题刷新（构建期一次性注册，切主题后需重注册）
        register_widget_qss(self._placeholder,(
            f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
        ))
        # 缩放弹窗自绘主题色：可见时强制按新主题重绘
        if self._zoom_popup is not None and self._zoom_popup.isVisible():
            self._zoom_popup.update()


# ──────────────────────────────────────────────────────────────────────────────
# 独立测试入口
# ──────────────────────────────────────────────────────────────────────────────

if __name__ == "__main__":
    app = QApplication(sys.argv)

    # 与主程序 main.py 保持一致的全局字体环境，
    # 确保按钮 / 列表 / 工具提示等控件字号统一（默认 10pt）。
    _default_font = QFont("Microsoft YaHei", 10, QFont.Normal)
    app.setFont(_default_font)
    app.global_font = QFont(_default_font)
    app.default_font_size = 10

    window = QWidget()
    window.setWindowTitle("文本预览器 (独立测试)")
    window.resize(960, 600)

    # 居中显示
    screen = app.primaryScreen().geometry()
    x = (screen.width() - 960) // 2 + screen.x()
    y = (screen.height() - 600) // 2 + screen.y()
    window.move(x, y)

    previewer = TextPreviewerLayout(standalone=True)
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

    # 在 offscreen 平台下自动退出，方便 CI / 冒烟测试
    if app.platformName().lower() == "offscreen":
        def _exit_offscreen() -> None:
            window.close()
            app.quit()
        QTimer.singleShot(300, _exit_offscreen)

    sys.exit(app.exec())
