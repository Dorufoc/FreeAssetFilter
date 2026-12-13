"""Office 原生预览视图：把 Windows Shell 预览处理器渲染到 Qt 控件里。

设计要点
--------
**原生子窗口层级**：``IPreviewHandler`` 在宿主 HWND 下创建自己的子窗口，
这些原生子窗口永远绘制在 Qt 兄弟控件之上（与 MPV / 原生视频窗口同理）。
因此：

* 加载中页、错误页显示之前必须 :meth:`OfficeNativeView.unload` 关闭会话，
  否则旧文档的原生子窗口会盖在新页面上。
* 本视图用 ``QStackedLayout`` 管理两页：``surface`` / ``error``。``surface``
  是带 ``WA_NativeWindow`` 的普通 QWidget，处理器的子窗口挂在它下面，随它
  一起移动、缩放、隐藏（``hide()`` 会连带隐藏子窗口）。
* 加载提示是 ``surface`` 的普通同级控件，准备期间裁掉宿主的显示区域，宿主始终是当前页
  ——处理器会用 ``SetRect`` 的尺寸创建承载窗口，宿主若被隐藏，Word 会退化
  成默认 150×45 小窗口。
* 鼠标事件落在处理器的子窗口上，由处理器自行处理（滚动、选中等）；
  本视图只负责把键盘焦点交给处理器（``SetFocus`` + ``TranslateAccelerator``）。

**异步会话**：所有 COM 调用都通过
:class:`~sopeek.services.office_preview_runner.OfficePreviewRunner` 投递到
专用 STA 线程执行。冷启动 Word 的 ``DoPreview`` 实测阻塞约 2.6 秒，放在 UI
线程会让加载动画完全停住；异步化后 UI 始终可响应。

坐标约定（步骤 0 的 DPI 校准点）
--------------------------------
``SetWindow`` / ``SetRect`` 接收的是**设备像素**。当前实现按
``devicePixelRatioF()`` 换算 ``(0, 0, w*dpr, h*dpr)``；若在 125%/150% 缩放下
出现渲染区域偏移或缩小，只需修改 :meth:`OfficeNativeView._pixel_rect` 一处
（改成逻辑坐标），其余代码不必动。
"""

from __future__ import annotations

import logging
from typing import Any, Optional, Tuple

from PySide6.QtCore import QEvent, QRect, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QKeyEvent, QMouseEvent, QRegion, QResizeEvent
from PySide6.QtWidgets import QLabel, QSizePolicy, QStackedLayout, QVBoxLayout, QWidget

from components.styled_loading import StyledLoading
from sopeek.services import office_native_preview_service
from sopeek.services.office_preview_runner import OfficePreviewRunner
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.app_logger import debug, warning
from theme import tm

__all__ = ["OfficeNativeView"]

_LOG = logging.getLogger(__name__)

#: Qt 按键 → Win32 虚拟键码（预览处理器需要 VK，而不是 Qt.Key）。
_QT_KEY_TO_VK: dict = {
    Qt.Key.Key_Left: 0x25,
    Qt.Key.Key_Up: 0x26,
    Qt.Key.Key_Right: 0x27,
    Qt.Key.Key_Down: 0x28,
    Qt.Key.Key_PageUp: 0x21,
    Qt.Key.Key_PageDown: 0x22,
    Qt.Key.Key_Home: 0x24,
    Qt.Key.Key_End: 0x23,
    Qt.Key.Key_Delete: 0x2E,
    Qt.Key.Key_Backspace: 0x08,
    Qt.Key.Key_Tab: 0x09,
    Qt.Key.Key_Escape: 0x1B,
    Qt.Key.Key_Return: 0x0D,
    Qt.Key.Key_Enter: 0x0D,
    Qt.Key.Key_Space: 0x20,
    Qt.Key.Key_Plus: 0xBB,
    Qt.Key.Key_Equal: 0xBB,
    Qt.Key.Key_Minus: 0xBD,
    Qt.Key.Key_Insert: 0x2D,
}


def _key_to_vk(event: QKeyEvent) -> int:
    """把 Qt 按键事件转换为 Win32 虚拟键码；无法映射时返回 0。"""
    key = event.key()
    mapped = _QT_KEY_TO_VK.get(key)
    if mapped:
        return mapped
    text = event.text() or ""
    if len(text) == 1:
        char = text.upper()
        if "A" <= char <= "Z" or "0" <= char <= "9":
            return ord(char)
    return 0


def _rgb_int(color: QColor) -> int:
    """QColor → ``0xRRGGBB``。"""
    return (color.red() << 16) | (color.green() << 8) | color.blue()


class OfficeNativeView(QWidget):
    """把 Office / WPS 预览处理器嵌入 Qt 的宿主视图。

    Signals:
        failed: 加载失败（携带中文原因）。调用方负责回退到 PDF 转换路径。
        loaded: 处理器完成 ``DoPreview``（可用于切换按钮可用态）。

    Args:
        parent: 父控件。
        service: 预览服务（默认为模块级 :mod:`~sopeek.services.office_native_preview_service`），
            测试时可注入假实现。
        runner_factory: 会话运行器工厂（默认 :class:`OfficePreviewRunner`），
            测试时可注入假实现。
    """

    failed = Signal(str)
    loaded = Signal()

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        service: object = None,
        runner_factory: Any = None,
    ) -> None:
        super().__init__(parent)
        self._service = service if service is not None else office_native_preview_service
        self._runner_factory = runner_factory or OfficePreviewRunner
        self._runner: Any = None
        self._path: str = ""
        self._generation: int = 0
        self._pending_token: int = 0
        self._active: bool = False
        self._show_attempts: int = 0
        self._background_rgb: int = _rgb_int(tm.surface)
        self._text_rgb: int = _rgb_int(tm.text)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._init_ui()
        tm.theme_changed.connect(self._on_theme_changed)

    # -- UI -----------------------------------------------------------------

    def _init_ui(self) -> None:
        """构建宿主页（surface）/ 加载覆盖层 / 错误页。

        宿主 ``_surface`` 必须**从一开始就是当前页**：处理器会用 ``SetRect`` 的
        尺寸创建自己的承载窗口，若宿主此时被 ``QStackedLayout`` 隐藏，Word 会退化
        成默认的小尺寸窗口（实测 150×45）且内容无法铺满。加载提示因此改成宿主
        之上的覆盖层，而不是独立的栈页。
        """
        self._stack = QStackedLayout(self)

        self._surface = QWidget(self)
        # 必须先阻止 Qt 连带创建整窗大小的祖先 HWND，否则首次显示时会整窗白闪。
        self._surface.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors, True)
        self._surface.setAttribute(Qt.WidgetAttribute.WA_NativeWindow, True)
        self._surface.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent, True)
        self._surface.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, False)
        self._surface.setAutoFillBackground(True)
        self._stack.addWidget(self._surface)

        # 空 mask 会取消裁剪。使用客户区外的非空矩形，让 Word 仍获得可见、全尺寸的宿主。
        self._surface.setMask(QRegion(-2, -2, 1, 1))
        self._overlay = QWidget(self)
        self._overlay.setObjectName("officeNativeLoadingOverlay")
        overlay_layout = QVBoxLayout(self._overlay)
        overlay_layout.setContentsMargins(0, 0, 0, 0)
        overlay_layout.setSpacing(12)
        overlay_layout.addStretch(1)
        self._spinner = StyledLoading(size="lg", parent=self._overlay)
        overlay_layout.addWidget(self._spinner, 0, Qt.AlignmentFlag.AlignHCenter)
        self._loading_label = QLabel("正在使用 Office 组件渲染…", self._overlay)
        self._loading_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        overlay_layout.addWidget(self._loading_label, 0, Qt.AlignmentFlag.AlignHCenter)
        overlay_layout.addStretch(1)
        self._overlay.setVisible(False)
        self._overlay.setAutoFillBackground(True)
        # 宿主可能在本视图尚未完成布局时就被要求显示加载提示：跟住宿主的尺寸
        # 变化（含父级布局重排引发的 resize），否则提示会停在初始的小矩形里，
        # 表现为"加载动画和文字挤在预览区左上角"。
        self._surface.installEventFilter(self)

        self._error_page = QWidget(self)
        error_layout = QVBoxLayout(self._error_page)
        error_layout.setContentsMargins(32, 32, 32, 32)
        error_layout.setSpacing(10)
        error_layout.addStretch(1)
        self._error_title = QLabel("无法使用 Office 自带组件预览", self._error_page)
        self._error_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        error_layout.addWidget(self._error_title)
        self._error_message = QLabel("", self._error_page)
        self._error_message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._error_message.setWordWrap(True)
        error_layout.addWidget(self._error_message)
        error_layout.addStretch(1)
        self._stack.addWidget(self._error_page)

        self._stack.setCurrentWidget(self._surface)
        self._apply_styles()

    def _set_loading_visible(self, visible: bool) -> None:
        """显示/隐藏加载覆盖层（覆盖层始终与宿主同尺寸）。"""
        if not hasattr(self, "_overlay"):  # pragma: no cover - 初始化早期
            return
        if visible:
            self._surface.setMask(QRegion(-2, -2, 1, 1))
            self._sync_overlay_geometry()
            self._overlay.show()
            self._overlay.raise_()
        else:
            self._surface.clearMask()
            self._overlay.hide()

    def _sync_overlay_geometry(self) -> None:
        """把覆盖层几何对齐到宿主（幂等，可在任意时机调用）。"""
        overlay = getattr(self, "_overlay", None)
        surface = getattr(self, "_surface", None)
        if overlay is None or surface is None:  # pragma: no cover - 初始化早期
            return
        rect = surface.rect()
        if rect.width() <= 0 or rect.height() <= 0:  # pragma: no cover - 尚未布局
            return
        if overlay.geometry() != rect:
            overlay.setGeometry(rect)

    def eventFilter(self, watched: Any, event: QEvent) -> bool:  # noqa: N802 - Qt 命名
        """跟踪宿主尺寸变化，保持加载覆盖层铺满宿主。"""
        if watched is getattr(self, "_surface", None) and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            self._sync_overlay_geometry()
        return super().eventFilter(watched, event)

    def _apply_styles(self) -> None:
        """应用加载/错误文案的主题色，并同步处理器配色与宿主底色。"""
        register_widget_qss(
            self._loading_label,
            f"color: {tm.qss_color(tm.text_secondary)}; font-size: 13px; background: transparent;",
        )
        register_widget_qss(
            self._error_title,
            f"color: {tm.qss_color(tm.text)}; font-size: 15px; font-weight: 600; background: transparent;",
        )
        register_widget_qss(
            self._error_message,
            f"color: {tm.qss_color(tm.text_secondary)}; font-size: 13px; background: transparent;",
        )
        self._background_rgb = _rgb_int(tm.surface)
        self._text_rgb = _rgb_int(tm.text)
        palette = self._surface.palette()
        palette.setColor(self._surface.backgroundRole(), tm.surface)
        self._surface.setPalette(palette)
        self._surface.update()
        if hasattr(self, "_overlay"):
            overlay_palette = self._overlay.palette()
            overlay_palette.setColor(self._overlay.backgroundRole(), tm.surface)
            self._overlay.setPalette(overlay_palette)
            self._overlay.update()
        if self._runner is not None:
            self._runner.set_visuals(self._background_rgb, self._text_rgb)

    def _on_theme_changed(self, _theme: str) -> None:
        """主题切换：刷新文案色与处理器背景/文字色。"""
        self._apply_styles()

    # -- 对外接口 -----------------------------------------------------------

    @property
    def is_active(self) -> bool:
        """处理器是否已完成渲染并可 resize / 聚焦。"""
        return self._active

    @property
    def current_path(self) -> str:
        """当前文档路径（未加载时为空串）。"""
        return self._path

    def set_theme_colors(self, background: QColor, text: QColor) -> None:
        """设置处理器背景/文字色（仅在支持 ``IPreviewHandlerVisuals`` 时生效）。

        Args:
            background: 背景色。
            text: 主文字色。
        """
        self._background_rgb = _rgb_int(background)
        self._text_rgb = _rgb_int(text)
        if self._runner is not None:
            self._runner.set_visuals(self._background_rgb, self._text_rgb)

    def load(self, path: str) -> None:
        """加载并渲染文档（会先卸载上一份文档，立即返回）。

        Args:
            path: 文档绝对路径。
        """
        self.unload()
        generation = self._generation
        self._path = str(path or "")
        self._active = False
        self._show_attempts = 0
        self._error_message.setText("")
        self._stack.setCurrentWidget(self._surface)
        self._set_loading_visible(True)
        QTimer.singleShot(0, lambda: self._start_session(generation))

    def unload(self) -> None:
        """卸载当前会话（幂等）：投递关闭并收起加载覆盖层。"""
        self._generation += 1
        self._active = False
        self._pending_token = 0
        runner = self._runner
        if runner is not None:
            runner.close()
        if hasattr(self, "_stack"):
            self._set_loading_visible(True)

    def cleanup(self) -> None:
        """统一生命周期入口（与其它预览器的 ``cleanup`` 对齐）。"""
        self.unload()
        self._path = ""
        runner = self._runner
        self._runner = None
        if runner is not None:
            try:
                runner.shutdown()
            except Exception as exc:  # pragma: no cover - 退出阶段兜底
                warning(f"停止 Office 预览线程失败：{exc}")

    # -- 激活流程 -----------------------------------------------------------

    def _ensure_runner(self) -> Any:
        """惰性创建运行器并接好信号（首次加载时调用）。"""
        runner = self._runner
        if runner is not None:
            return runner
        runner = self._runner_factory(self._service, self)
        runner.opened.connect(self._on_runner_opened)
        runner.set_visuals(self._background_rgb, self._text_rgb)
        self._runner = runner
        return runner

    def _start_session(self, generation: int) -> None:
        """把打开请求投递到 STA 线程（失败由 ``_on_runner_opened`` 处理）。"""
        if generation != self._generation or not self._path:
            return
        if not self._service.is_supported():
            self._fail("当前系统不支持 Office 原生预览")
            return
        if self._surface.width() <= 0 or self._surface.height() <= 0:
            # 控件尚未完成布局（例如刚切到该页），最多重试 3 次。
            if self._show_attempts < 3:
                self._show_attempts += 1
                QTimer.singleShot(16, lambda: self._start_session(generation))
            else:
                self._fail("预览区域尚未就绪")
            return

        runner = self._ensure_runner()
        self._pending_token = generation
        runner.start(
            self._pending_token,
            self._path,
            int(self._surface.winId()),
            self._pixel_rect(),
        )

    def _on_runner_opened(self, token: int, error: str) -> None:
        """STA 线程完成 ``DoPreview``：成功切页面，失败回退。

        Args:
            token: 请求令牌；与当前待处理令牌不一致说明已过期。
            error: 空串表示成功，否则为中文失败原因。
        """
        if not token or token != self._pending_token:
            return
        self._pending_token = 0
        if error:
            warning(f"Office 原生预览失败：{error}")
            self._fail(error)
            return
        self._active = True
        self._stack.setCurrentWidget(self._surface)
        self._set_loading_visible(False)
        self._runner_refresh()
        self.loaded.emit()

    def _runner_refresh(self) -> None:
        """请求 STA 线程补发一次承载窗口尺寸通知。"""
        runner = self._runner
        if runner is None:
            return
        try:
            runner.refresh()
        except Exception as exc:  # pragma: no cover - 原生侧异常
            debug(f"刷新 Office 预览承载窗口失败：{exc}")

    def _fail(self, message: str) -> None:
        """显示错误页并通知调用方回退。"""
        self._active = False
        self._pending_token = 0
        self._stack.setCurrentWidget(self._error_page)
        self._overlay.hide()
        self._error_message.setText(message)
        self.failed.emit(message)

    def _pixel_rect(self) -> Tuple[int, int, int, int]:
        """宿主矩形换算为设备像素 ``(0, 0, w, h)``（DPI 校准点，见模块文档）。"""
        area: QRect = self._surface.rect()
        try:
            ratio = float(self._surface.devicePixelRatioF())
        except (AttributeError, TypeError):  # pragma: no cover - 旧 Qt
            ratio = 1.0
        ratio = ratio if ratio > 0 else 1.0
        return (
            0,
            0,
            max(1, int(round(area.width() * ratio))),
            max(1, int(round(area.height() * ratio))),
        )

    def _sync_rect(self) -> None:
        """窗口尺寸 / DPI 变化后更新处理器渲染区域。"""
        if not self._active or self._runner is None:
            return
        try:
            self._runner.resize(self._pixel_rect())
        except Exception as exc:  # pragma: no cover
            debug(f"更新 Office 预览区域失败：{exc}")

    # -- 事件 ---------------------------------------------------------------

    def resizeEvent(self, event: QResizeEvent) -> None:
        """缩放时同步处理器矩形与加载覆盖层几何。"""
        super().resizeEvent(event)
        if hasattr(self, "_overlay") and self._overlay.isVisible():
            self._sync_overlay_geometry()
        self._sync_rect()

    def event(self, event: QEvent) -> bool:
        """处理 DPI 变化（Qt 6 的 ``DevicePixelRatioChange``）并同步矩形。"""
        try:
            dpr_change = QEvent.Type.DevicePixelRatioChange
        except AttributeError:  # pragma: no cover - 旧 Qt
            dpr_change = None
        if dpr_change is not None and event.type() == dpr_change:
            self._sync_rect()
        return super().event(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """点击预览区时把键盘焦点交给处理器。"""
        if self._active and self._runner is not None:
            try:
                self._runner.focus()
            except Exception as exc:  # pragma: no cover
                debug(f"Office 预览聚焦失败：{exc}")
            self.setFocus(Qt.FocusReason.MouseFocusReason)
            event.accept()
            return
        super().mousePressEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """把方向键 / 翻页键转发给处理器（其余按键交给默认处理）。"""
        if self._active and self._runner is not None:
            virtual_key = _key_to_vk(event)
            if virtual_key:
                try:
                    self._runner.dispatch_key(virtual_key)
                    event.accept()
                    return
                except Exception as exc:  # pragma: no cover
                    debug(f"Office 预览按键转发失败：{exc}")
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:  # pragma: no cover - 由父级 cleanup 覆盖
        """窗口关闭时确保卸载会话。"""
        self.unload()
        super().closeEvent(event)
