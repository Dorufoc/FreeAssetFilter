"""
统一预览器布局 — 预览内容区 + 操作底栏 / 预览器顶栏（文件信息面板已外置）

历史版本内置的「文件信息预览」下半区已拆分为独立组件（``FileInfoPanel``），
由主布局装配层（``MainLayout`` 的 info 区域）承载；本组件只负责预览内容
与统一操作（复制到剪切板 / 系统打开 / 定位目录 / 清除预览）。

统一操作按钮有两种承载方式（由主窗口按布局模式下发
:meth:`UnifiedPreviewerLayout.set_actions_mode`）：

- 经典布局：底部操作栏（历史行为，逐像素不变）；
- New 布局：底部操作栏隐藏，图标按钮注入「预览器统一的顶部工具栏」——
  预览器自带顶栏时注入其顶栏（``unified_action_host`` 协议），
  无顶栏的预览器（视频 / 音频 / Office 转换期间等）由本容器在内容区顶部
  提供一条统一工具栏；运行中才产出顶栏的预览器经可选的
  ``unified_action_host_changed`` 信号通知本容器迁移按钮（如 Office 转换
  完成后内嵌 PDF 视图接管顶部），保证功能栏始终单层。

无法预览的文件（``UnsupportedPreviewerLayout``）顶栏只保留两个按钮：
「复制到剪切板」左锚定、「清除预览」右锚定（不提供系统打开 / 定位目录）。
"""

import inspect
import os
import sys
from typing import Callable, Optional

from PySide6.QtCore import QMimeData, QUrl, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractButton, QAbstractScrollArea, QApplication, QFrame, QHBoxLayout, QLabel,
    QVBoxLayout, QWidget,
)

from components.styled_button import StyledButton
from components.styled_dialog import ask_custom_dialog
from sopeek.services.previewer_registry import PreviewerRegistry
from sopeek._paths import icons_dir as get_icons_dir
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.app_logger import warning
from layout.preview.preview_toolbar import PreviewToolbarFrame
from sopeek.ui.layout.preview.unsupported_previewer_layout import (
    UnsupportedPreviewerLayout,
)
from theme import tm


# 音频扩展名集合（用于区分音频文件调用 VideoPlayer 的音频模式）
_AUDIO_EXTS = {
    ".mp3", ".wav", ".flac", ".ogg", ".wma", ".m4a",
    ".aiff", ".ape", ".opus", ".aac", ".ac3", ".mka",
}


def _show_custom_dialog(
    title: str,
    message: str,
    buttons: list,
    variants: Optional[list] = None,
    dialog_type: str = "default",
) -> None:
    """同步提示弹窗（委托公共同步助手 ``styled_dialog.ask_custom_dialog``）。

    预览器内的提示类弹窗只关心提示本身，不关心返回值；统一不显示
    右上角关闭按钮（都有"确定"作为退出路径）。

    Args:
        title: 弹窗标题。
        message: 主体文本。
        buttons: 按钮文案列表。
        variants: 与 buttons 一一对应的变体名。
        dialog_type: 弹窗类型（default/danger 等）。
    """
    ask_custom_dialog(
        title=title,
        message=message,
        buttons=list(buttons),
        variants=list(variants) if variants else None,
        dialog_type=dialog_type,
        show_close=False,
    )


class UnifiedPreviewerLayout(QWidget):
    """统一预览器布局（预览内容区 + 操作底栏）。"""

    # 定位到当前预览文件所在目录（请求文件选择器导航并高亮该文件）
    locate_requested = Signal(dict)
    # 清除预览（清空内容区 + 两侧面板的预览态）
    clear_requested = Signal()
    # 预览器内层条目选中（文件夹预览器选中变化时转发；None 表示取消选中）
    entry_selected = Signal(object)
    # 预览器请求切换上/下一个文件（+1 下一个 / -1 上一个），由主窗口转发给
    # 文件选择器执行「跳过文件夹、末尾环绕」的光标推进。
    file_nav_requested = Signal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        
        # 预览器管理属性
        self._current_preview_widget: Optional[QWidget] = None
        self._current_preview_type: Optional[type] = None
        self._current_file_info: Optional[dict] = None
        # 托盘挂起恢复时一次性透传给新建预览器的播放状态快照
        self._pending_playback_state: Optional[dict] = None
        # AI 功能入口开关（由主窗口下发；仅 PDF/文本预览器消费，默认关闭）
        self._ai_entry_enabled: bool = False
        # 显示隐藏/系统文件开关（由主窗口下发；文件夹预览器消费，默认关闭）
        self._show_hidden_files: bool = False
        self._show_system_files: bool = False
        # 音频播放背景效果（由主窗口下发；媒体预览器消费，默认流体背景）
        self._audio_background_effect: str = "fluid"
        # 动态音频背景帧率（由主窗口下发；媒体预览器消费，默认跟随屏幕刷新率）
        self._audio_background_fps: str = "auto"
        # Office 预览方式（由主窗口下发；Office 预览器消费，默认 Office 原生）
        self._office_preview_mode: str = "native"
        # 视频静帧信息栏偏好策略（由主窗口下发；媒体预览器消费，默认记住上次选择）
        self._video_frame_pref_mode: str = "remember"
        self._placeholder_label: Optional[QLabel] = None
        self._content_layout: Optional[QVBoxLayout] = None

        # 统一操作按钮的承载方式（由主窗口下发）：
        # False = 经典布局（底部操作栏）；True = New 布局（注入预览器顶栏）
        self._actions_top: bool = False
        #: 顶栏模式的图标按钮组（复制 / 打开 / 定位 / 清除），无宿主时不显示
        self._top_buttons: list[StyledButton] = []
        #: 当前注入的宿主控件（用于迁移时先摘除）
        self._top_host: Optional[QWidget] = None
        #: 无顶栏预览器时由本容器提供的统一工具栏（懒创建）
        self._own_toolbar: Optional[PreviewToolbarFrame] = None
        #: 内层预览器根目录 Esc 的宿主回调（MainWindow 下发；返回是否已接管）
        self._root_escape_handler: Optional[Callable[[], bool]] = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(10)

        # 内容区（自适应拉伸）
        self._content_top = QFrame()
        self._content_top.setObjectName("PreviewerTop")
        layout.addWidget(self._content_top, stretch=1)

        # 顶栏模式的图标按钮（先于底栏创建：底栏末尾的状态同步会一并更新它们）
        self._build_top_action_buttons()

        # 底栏（固定高度）
        self._bottom_bar = QFrame()
        self._bottom_bar.setObjectName("PreviewerBottomBar")
        self._bottom_bar.setFixedHeight(48)
        self._build_bottom_bar()
        layout.addWidget(self._bottom_bar)

        self.setLayout(layout)
        
        # 初始化占位符
        self._show_placeholder()

        # 主题切换时刷新颜色
        tm.theme_changed.connect(self._on_theme_changed)

    def _build_bottom_bar(self) -> None:
        """构建底栏：share + 打开方式 + 定位目录 + close"""
        icons_dir = get_icons_dir()
        bottom_layout = QHBoxLayout(self._bottom_bar)
        bottom_layout.setContentsMargins(10, 6, 10, 6)
        bottom_layout.setSpacing(6)

        # 图标按钮 — share.svg（复制到剪切板）
        share_icon = str(icons_dir / "share.svg")
        self._share_btn = StyledButton("", variant="ghost", size="sm", icon=share_icon)
        self._share_btn.setFixedSize(32, 32)
        self._share_btn.setToolTip("复制到剪切板")
        self._share_btn.clicked.connect(self._on_copy_to_clipboard_clicked)
        bottom_layout.addWidget(self._share_btn)

        # 次选按钮 — 使用系统默认方式打开
        self._open_default_btn = StyledButton(
            "使用系统默认方式打开", variant="secondary", size="sm"
        )
        self._open_default_btn.clicked.connect(self._on_open_with_system_clicked)

        # 强调按钮 — 定位到所在目录
        self._locate_btn = StyledButton(
            "定位到所在目录", variant="primary", size="sm"
        )
        self._locate_btn.clicked.connect(self._on_locate_requested)

        # 两个文字按钮：保留完整显示文字所需的最小宽度（取样式计算的
        # minimumSizeHint，含少量内边距；StyledButton 预置的文本 + padding_h*2
        # 会把底栏最小宽抬到 367，比「完整显示」口径更宽），等 stretch=1 平分
        # 富余宽度：压缩时宽者先到自身最小宽、窄者可继续压缩；两者均到最小宽
        # 时即底栏（右列）的最小宽度。
        for btn in (self._open_default_btn, self._locate_btn):
            btn.setMinimumWidth(max(1, btn.minimumSizeHint().width()))
            bottom_layout.addWidget(btn, 1)

        # 图标按钮 — close.svg（清除预览）
        close_icon = str(icons_dir / "close.svg")
        self._close_btn = StyledButton("", variant="ghost", size="sm", icon=close_icon)
        self._close_btn.setFixedSize(32, 32)
        self._close_btn.setToolTip("清除预览")
        self._close_btn.clicked.connect(self._on_clear_preview_clicked)
        bottom_layout.addWidget(self._close_btn)

        # 初始无预览文件：禁用底栏按钮（占位符状态）
        self._update_bottom_buttons()

    def _build_top_action_buttons(self) -> None:
        """构建顶栏模式的图标按钮组（New 布局注入预览器顶栏用）。

        与底栏按钮功能一致（同一处理器），形态为 ghost 32×32 图标按钮；
        默认无父级、不显示，注入宿主（预览器顶栏 / 本容器统一工具栏）后显示。
        图标：share.svg（复制）/ default_open_with.svg（系统打开）/
        locate_path.svg（定位目录）/ close.svg（清除预览）。
        """
        icons_dir = get_icons_dir()
        specs = (
            ("share.svg", "复制到剪切板", self._on_copy_to_clipboard_clicked),
            ("default_open_with.svg", "使用系统默认方式打开", self._on_open_with_system_clicked),
            ("locate_path.svg", "定位到所在目录", self._on_locate_requested),
            ("close.svg", "清除预览", self._on_clear_preview_clicked),
        )
        self._top_buttons = []
        for icon_name, tip, handler in specs:
            icon_path = icons_dir / icon_name
            btn = StyledButton(
                "", variant="ghost", size="sm",
                icon=str(icon_path) if icon_path.exists() else "",
            )
            btn.setFixedSize(32, 32)
            btn.setToolTip(tip)
            btn.clicked.connect(handler)
            self._top_buttons.append(btn)

    def _update_bottom_buttons(self) -> None:
        """按当前是否有预览文件启停底栏与顶栏按钮（无文件时全部禁用）。"""
        has_file = self._current_file_info is not None
        for btn in (self._share_btn, self._open_default_btn,
                    self._locate_btn, self._close_btn):
            btn.setEnabled(has_file)
        for btn in self._top_buttons:
            btn.setEnabled(has_file)

    # ── 统一操作按钮：承载方式（顶栏 / 底栏） ─────────────────────────

    def set_bottom_bar_host(self, host: Optional[QWidget]) -> None:
        """把底部操作栏挂载到外部宿主（经典布局：文件信息面板下方）。

        经典布局下底栏应与左/中两栏的底栏一样位于整列最底部，故挂到主布局
        提供的外部槽位；New 布局或布局切换前传 ``None`` 归位到本容器内部
        （避免底部栏随旧布局/宿主一并销毁）。

        Args:
            host: 外部宿主控件（自带布局或由本方法补建）；``None`` 表示归位。
        """
        bar = self._bottom_bar
        current = bar.parentWidget()
        if host is None:
            if current is self:
                return
            if current is not None and current.layout() is not None:
                current.layout().removeWidget(bar)
            layout = self.layout()
            if layout is not None:
                layout.addWidget(bar)
            return

        if current is host:
            return
        if current is not None and current.layout() is not None:
            current.layout().removeWidget(bar)
        bar.setParent(host)
        host_layout = host.layout()
        if host_layout is None:
            host_layout = QVBoxLayout(host)
            host_layout.setContentsMargins(0, 0, 0, 0)
            host_layout.setSpacing(0)
        host_layout.addWidget(bar)

    def set_actions_mode(self, top: bool) -> None:
        """切换统一操作按钮的承载方式（主窗口按布局模式下发）。

        Args:
            top: True = New 布局：隐藏底部操作栏，图标按钮注入预览器顶栏
                （无顶栏预览器由本容器提供统一工具栏）；
                False = 经典布局：底部操作栏（与历史行为逐像素一致）。
        """
        top = bool(top)
        if top == self._actions_top:
            return
        self._actions_top = top
        self._bottom_bar.setVisible(not top)
        self._sync_action_host()

    def _previewer_action_host(self) -> Optional[QWidget]:
        """当前预览器提供的操作按钮宿主（``unified_action_host`` 协议）。"""
        widget = self._current_preview_widget
        if widget is None:
            return None
        getter = getattr(widget, "unified_action_host", None)
        if not callable(getter):
            return None
        try:
            host = getter()
        except Exception:  # noqa: BLE001 - 宿主探测失败按无顶栏处理
            return None
        return host if isinstance(host, QWidget) else None

    def _connect_action_host_changed(self, widget: QWidget) -> None:
        """连接预览器的「操作宿主变化」可选信号（不支持则静默跳过）。

        Office 等异步预览器运行中才产出自带顶栏（转换完成后内嵌 PDF 视图
        接管顶部），届时发射 ``unified_action_host_changed``；本容器收到后
        重新迁移图标按钮，避免自建工具栏与预览器顶栏同时显示（双层）。
        仅随新建预览器连接；旧预览器销毁时 Qt 自动断开。
        """
        signal = getattr(widget, "unified_action_host_changed", None)
        connect = getattr(signal, "connect", None)
        if not callable(connect):
            return
        try:
            connect(self._sync_action_host)
        except (RuntimeError, TypeError):  # pragma: no cover - 防御性路径
            pass

    def _ensure_own_toolbar(self) -> PreviewToolbarFrame:
        """无顶栏预览器时由本容器提供的统一工具栏（内容区顶部，懒创建）。"""
        if self._own_toolbar is None:
            toolbar = PreviewToolbarFrame(self._content_top)
            toolbar.setObjectName("UnifiedPreviewerToolbar")
            toolbar.setFixedHeight(48)
            toolbar.setVisible(False)
            self._ensure_content_layout()
            if self._content_layout is not None:
                self._content_layout.insertWidget(0, toolbar)
            self._own_toolbar = toolbar
        return self._own_toolbar

    def _detach_top_buttons(self) -> None:
        """仅从当前宿主摘除顶栏按钮（不重新注入）。"""
        host = self._top_host
        if host is None:
            return
        for btn in self._top_buttons:
            self._release_top_button(btn, host)
        self._top_host = None

    def _sync_action_host(self) -> None:
        """把顶栏图标按钮迁移到当前应处的位置（幂等，可反复调用）。"""
        # 1) 先摘除旧宿主；本容器统一工具栏先隐藏，按需再显示
        self._detach_top_buttons()
        if self._own_toolbar is not None:
            self._own_toolbar.setVisible(False)

        # 经典布局：底部操作栏常驻，顶栏按钮无宿主即隐藏
        if not self._actions_top:
            return

        target = self._previewer_action_host()
        if target is None:
            # 无顶栏预览器：用本容器统一工具栏；无预览器（占位态）则不显示
            if self._current_preview_widget is None:
                return
            target = self._ensure_own_toolbar()
            target.setVisible(True)
        self._inject_top_buttons(target)
        self._top_host = target

    def _is_unsupported_preview(self) -> bool:
        """当前预览是否为「无法预览」占位视图（决定顶栏按钮裁剪）。"""
        return self._current_preview_type is UnsupportedPreviewerLayout

    def _inject_top_buttons(self, host: QWidget) -> None:
        """把图标按钮注入宿主：统一工具栏按锚定分区，自绘顶栏右侧追加。

        无法预览的文件只注入两个按钮：「复制到剪切板」左锚定、
        「清除预览」右锚定（不注入系统打开 / 定位目录）。
        """
        copy_btn, open_btn, locate_btn, close_btn = self._top_buttons
        unsupported = self._is_unsupported_preview()
        add_left = getattr(host, "add_left", None)
        add_trailing = getattr(host, "add_trailing", None)
        add_right = getattr(host, "add_right", None)
        if callable(add_left) and callable(add_trailing) and callable(add_right):
            # PreviewToolbarFrame 宿主：定位左锚定；复制/打开中部；清除右锚定
            if unsupported:
                # 无法预览：仅复制（左锚定）与清除（右锚定）
                add_left(copy_btn)
                add_right(close_btn)
                return
            add_left(locate_btn)
            add_trailing(copy_btn)
            add_trailing(open_btn)
            add_right(close_btn)
            return
        # 自绘顶栏宿主：右端依次追加（与底栏顺序一致）
        layout = host.layout()
        if layout is None:
            return
        buttons = (
            (copy_btn, close_btn)
            if unsupported
            else (copy_btn, open_btn, locate_btn, close_btn)
        )
        for btn in buttons:
            btn.setParent(host)
            layout.addWidget(btn)
            btn.show()

    @staticmethod
    def _release_top_button(button: StyledButton, host: QWidget) -> None:
        """把按钮从宿主摘除（PreviewToolbarFrame 走专用移除；否则从布局摘除）。"""
        remover = getattr(host, "remove_widget", None)
        if callable(remover):
            remover(button)
            return
        layout = host.layout()
        if layout is not None:
            layout.removeWidget(button)
        try:
            button.setParent(None)
        except RuntimeError:
            pass

    def _on_copy_to_clipboard_clicked(self) -> None:
        """复制当前预览文件到系统剪切板（文件引用），并提示成功。

        与旧版统一预览器 copy_to_clipboard_button 行为一致。
        """
        if not self._current_file_info:
            return

        file_path = self._current_file_info.get("path", "")
        if not file_path or not os.path.exists(file_path):
            return

        try:
            clipboard = QApplication.clipboard()
            mime_data = QMimeData()
            url = QUrl.fromLocalFile(os.path.abspath(file_path))
            mime_data.setUrls([url])
            clipboard.setMimeData(mime_data)

            _show_custom_dialog(
                "复制成功",
                "文件已复制到剪切板\n现在您可以将剪切板内的文件进行分享",
                ["确定"],
                ["primary"],
                dialog_type="success",
            )
        except Exception as exc:  # noqa: BLE001
            from sopeek.utils.app_logger import error

            error(f"[UnifiedPreviewerLayout] 复制文件到剪切板失败: {exc}")

    def _on_open_with_system_clicked(self) -> None:
        """使用系统默认方式打开当前预览文件。"""
        if not self._current_file_info:
            return

        file_path = self._current_file_info.get("path", "")
        if not file_path:
            return

        # 确保文件路径是绝对路径
        file_path = os.path.abspath(file_path)

        # 检查文件是否存在
        if not os.path.exists(file_path):
            _show_custom_dialog(
                "错误",
                f"文件不存在: {file_path}",
                ["确定"],
                ["primary"],
                dialog_type="danger",
            )
            return

        try:
            if sys.platform == "win32":
                os.startfile(file_path)  # noqa: S606
            elif sys.platform == "darwin":
                os.system(f'open "{file_path}"')  # noqa: S605
            else:
                os.system(f'xdg-open "{file_path}"')  # noqa: S605
        except Exception as exc:  # noqa: BLE001
            _show_custom_dialog(
                "错误",
                f"无法打开文件: {exc}",
                ["确定"],
                ["primary"],
                dialog_type="danger",
            )

    def _on_locate_requested(self) -> None:
        """请求在左侧文件选择器中定位当前预览文件（导航 + 高亮滚动）。"""
        if not self._current_file_info:
            return
        self.locate_requested.emit(self._current_file_info)

    def _on_clear_preview_clicked(self) -> None:
        """请求清除预览（两侧面板的卡片预览态 + 预览内容）。"""
        self.clear_requested.emit()

    def set_section_styles(self, fill_color: str, border_color: str) -> None:
        """应用面板样式到内容区与底栏（主题切换时由 MainWindow 调用）。

        注意：规则必须用 objectName 选择器限定到各 QFrame 自身——
        无选择器的裸规则等价于 `*`，会级联到 _content_top 的所有后代，
        导致内嵌的 preview 子控件错误继承边框/圆角/背景。

        Args:
            fill_color: 填充色。
            border_color: 边框色。
        """
        section_style = f"""
            QFrame#PreviewerTop {{
                background-color: {fill_color};
                border: 1px solid {border_color};
                border-radius: 8px;
            }}
            QFrame#PreviewerBottomBar {{
                background-color: {fill_color};
                border: 1px solid {border_color};
                border-radius: 8px;
            }}
        """
        register_widget_qss(self._content_top,(section_style))
        # 强制已显示控件重新套用样式（延迟构建场景下必须，否则边框/填充不重绘）
        self._content_top.style().unpolish(self._content_top)
        self._content_top.style().polish(self._content_top)
        register_widget_qss(self._bottom_bar,(section_style))
        self._bottom_bar.style().unpolish(self._bottom_bar)
        self._bottom_bar.style().polish(self._bottom_bar)
    
    def _on_theme_changed(self, theme: str) -> None:
        """主题切换：刷新占位文字配色（面板底/描边由 MainWindow 统一刷新）。"""
        if self._placeholder_label is not None:
            register_widget_qss(self._placeholder_label,(
                f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
            ))
    
    def cleanup(self) -> None:
        """释放当前预览器的后台资源（主窗口关闭时调用）。

        文件信息面板已外置，其采集线程由持有方（MainWindow）单独停止。
        """
        self._cleanup_current_preview()

    # ── 公共 API ──
    
    def set_file(self, file_info: Optional[dict]) -> None:
        """设置要预览的文件信息，自动选择并显示对应的预览器。
        
        Args:
            file_info: 文件信息字典，包含 'path', 'suffix', 'is_dir' 等字段。
                       传入 None 时清空预览区。
        """
        # 无效输入：清空预览
        if not file_info:
            self.clear_preview()
            return
        
        # 文件夹：路由到文件夹预览器（仅文件池文件夹卡片点击触发，
        # 与文件选择器的常规文件夹导航相独立）。
        is_dir = bool(file_info.get("is_dir", False))
        if is_dir:
            if not file_info.get("path"):
                self.clear_preview()
                return
        elif "path" not in file_info or "suffix" not in file_info:
            # 缺少必要字段：清空预览
            self.clear_preview()
            return
        
        # 更新当前文件信息
        self._current_file_info = file_info
        self._update_bottom_buttons()
        self._load_preview(file_info)
    
    def clear_preview(self) -> None:
        """清空预览区并显示占位符（文件信息面板的清理由持有方负责）。"""
        self._pending_playback_state = None
        self._cleanup_current_preview()
        self._current_file_info = None
        self._update_bottom_buttons()
        self._show_placeholder()

    def capture_playback_state(self) -> Optional[dict]:
        """采集当前内层预览器的播放状态快照（不支持则返回 None）。"""
        widget = self._current_preview_widget
        if widget is None:
            return None
        getter = getattr(widget, "capture_playback_state", None)
        if not callable(getter):
            return None
        try:
            state = getter()
        except (RuntimeError, AttributeError, TypeError):
            return None
        return dict(state) if isinstance(state, dict) else None

    def prepare_resume_playback(self, state: Optional[dict]) -> None:
        """登记下一次 ``set_file`` 时一次性透传给内层预览器的播放状态快照。"""
        self._pending_playback_state = dict(state) if isinstance(state, dict) else None

    # ── 焦点 / 全局动作转发 ────────────────────────────────────────────

    def set_root_escape_handler(
        self, handler: Optional[Callable[[], bool]]
    ) -> None:
        """登记内层预览器「根目录 Esc」的宿主回调（主窗口下发）。

        Args:
            handler: 无参可调用对象，返回 True 表示主窗口已把焦点交回
                进入预览器前的焦点区；``None`` 表示无宿主。
        """
        self._root_escape_handler = handler
        self._apply_root_escape_handler(self._current_preview_widget)

    def _forward_root_escape(self) -> bool:
        """把内层预览器的根目录 Esc 转发给主窗口（无宿主时不消费）。"""
        handler = self._root_escape_handler
        if handler is None:
            return False
        try:
            return bool(handler())
        except RuntimeError:
            return False

    def _apply_root_escape_handler(self, widget: Optional[QWidget]) -> None:
        """把根目录 Esc 转发器下发给支持该协议的预览器（幂等）。"""
        if widget is None:
            return
        setter = getattr(widget, "set_root_escape_handler", None)
        if not callable(setter):
            return
        try:
            setter(self._forward_root_escape)
        except (RuntimeError, TypeError):
            pass

    def has_active_preview(self) -> bool:
        """当前是否有可聚焦的内层预览器（空预览区不是焦点区）。

        Returns:
            bool: 有内层预览器返回 True；空占位状态返回 False。
        """
        return self._current_preview_widget is not None

    def focus_active_previewer(self) -> bool:
        """把键盘焦点交给当前内层预览器（焦点区切换用）。

        Returns:
            bool: 聚焦成功返回 True；空占位状态返回 False。
        """
        widget = self._current_preview_widget
        if widget is None:
            return False
        # 文件夹 / 压缩包：焦点必须落到内部文件列表，否则方向键无处可去
        focus_list = getattr(widget, "focus_internal_list", None)
        if callable(focus_list):
            try:
                if focus_list():
                    return True
            except RuntimeError:
                pass
        try:
            widget.setFocus()
        except RuntimeError:
            return False
        focus = QApplication.focusWidget()
        if focus is not None and (focus is widget or widget.isAncestorOf(focus)):
            return True
        # 外层预览器容器未必可聚焦：把焦点交给其内部真正的内容控件。
        candidates: list[QWidget] = []
        for attr in ("_image_view", "_text_edit", "_scroll_area"):
            candidate = getattr(widget, attr, None)
            if isinstance(candidate, QWidget):
                candidates.append(candidate)
        renderer = getattr(widget, "_renderer", None)
        view = getattr(renderer, "_view", None) if renderer is not None else None
        if isinstance(view, QWidget):
            candidates.append(view)
        candidates.extend(widget.findChildren(QAbstractScrollArea))
        candidates.extend(widget.findChildren(QWidget))
        for candidate in candidates:
            try:
                if (
                    candidate is widget
                    or isinstance(candidate, QAbstractButton)
                    or not candidate.isVisible()
                    or not candidate.isEnabled()
                    or not (candidate.focusPolicy() & Qt.FocusPolicy.StrongFocus)
                ):
                    continue
                candidate.setFocus()
            except RuntimeError:
                continue
            focus = QApplication.focusWidget()
            if focus is not None and (focus is candidate or candidate.isAncestorOf(focus)):
                return True
        try:
            if widget.focusPolicy() == Qt.FocusPolicy.NoFocus:
                widget.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
                widget.setFocus()
                return True
        except RuntimeError:
            pass
        return False

    def request_open_with_system(self) -> None:
        """用系统默认方式打开当前预览文件（``Ctrl+K`` 复用）。"""
        self._on_open_with_system_clicked()

    def request_locate(self) -> None:
        """请求定位当前预览文件所在目录（``Ctrl+O`` 亦可直接调选择器）。"""
        self._on_locate_requested()

    def set_ai_entry_enabled(self, enabled: bool) -> None:
        """运行时切换 AI 功能入口（幂等；主窗口设置提交路径调用）。

        开启后 PDF / 文本预览器显示 AI 按钮与侧边抽屉；关闭时移除按钮并
        关闭抽屉。尚未创建预览器时仅记录开关，创建时再下发。AI 实际能力
        为长期规划（见各预览器代码内 TODO）。

        Args:
            enabled: True 显示入口；False 完全隐藏。
        """
        self._ai_entry_enabled = bool(enabled)
        if self._current_preview_widget is not None:
            self._apply_ai_entry_flag(self._current_preview_widget)

    def set_show_hidden_files(self, enabled: bool) -> None:
        """运行时切换「显示隐藏文件」（幂等；主窗口启动/设置提交路径调用）。

        仅文件夹预览器消费（其余预览器不支持则静默跳过）。关闭时同步
        关闭「显示系统文件」（系统文件可见性以隐藏文件开关为前提）；
        尚未创建预览器时仅记录开关，创建时再下发；当前文件夹预览器会
        立即重扫以体现新口径。

        Args:
            enabled: True 显示隐藏文件；False 隐藏（默认）。
        """
        enabled = bool(enabled)
        if not enabled:
            self._show_system_files = False
        self._show_hidden_files = enabled
        if self._current_preview_widget is not None:
            self._apply_hidden_system_flags(self._current_preview_widget)

    def set_show_system_files(self, enabled: bool) -> None:
        """运行时切换「显示系统文件」（幂等；主窗口启动/设置提交路径调用）。

        仅当「显示隐藏文件」亦开启时生效（AND 语义），且只影响同时带
        「隐藏+系统」双重位的受保护操作系统文件/文件夹；下发与重扫口径见
        :meth:`set_show_hidden_files`。

        Args:
            enabled: True 显示系统文件；False 隐藏（默认）。
        """
        self._show_system_files = bool(enabled) and self._show_hidden_files
        if self._current_preview_widget is not None:
            self._apply_hidden_system_flags(self._current_preview_widget)

    def set_audio_background_effect(self, effect: str) -> None:
        """运行时切换音频播放背景效果（幂等；主窗口启动/设置提交路径调用）。

        仅媒体预览器（视频/音频共用布局）消费；未创建预览器时记录开关，
        创建时再下发。

        Args:
            effect: "fluid"（流体动态背景）、"aurora"（极光光谱背景）或 "cover"（封面高斯模糊）。
        """
        effect = effect if effect in ("fluid", "aurora", "cover") else "fluid"
        self._audio_background_effect = effect
        if self._current_preview_widget is not None:
            self._apply_audio_background_effect(self._current_preview_widget)

    def set_audio_background_fps(self, fps_mode: str) -> None:
        """运行时切换动态音频背景帧率（幂等；主窗口启动/设置提交路径调用）。

        Args:
            fps_mode: ``"auto"`` / ``"120"`` / ``"60"`` / ``"45"`` / ``"30"`` / ``"15"`` / ``"static"``。
        """
        normalized = str(fps_mode or "").strip().lower()
        if normalized not in ("auto", "120", "60", "45", "30", "15", "static"):
            normalized = "auto"
        self._audio_background_fps = normalized
        if self._current_preview_widget is not None:
            self._apply_audio_background_fps(self._current_preview_widget)

    def set_office_preview_mode(self, mode: str) -> None:
        """运行时切换 Office 预览方式（幂等；主窗口启动/设置提交路径调用）。

        仅 Office 预览器消费：``"native"`` 直接托管系统 Office/WPS 预览组件，
        ``"pdf"`` 走「转 PDF 再预览」链路。未创建预览器时仅记录，创建时下发；
        正在显示 Office 文档时由预览器自行按新方式重载。

        Args:
            mode: ``"native"`` 或 ``"pdf"``；非法值回退 ``"native"``。
        """
        normalized = str(mode or "").strip().lower()
        if normalized not in ("pdf", "native"):
            normalized = "native"
        self._office_preview_mode = normalized
        if self._current_preview_widget is not None:
            self._apply_office_preview_mode(self._current_preview_widget)

    def set_video_frame_pref_mode(self, mode: str) -> None:
        """运行时切换视频静帧信息栏偏好策略（幂等；主窗口启动/设置提交路径调用）。

        Args:
            mode: ``"remember"``（记住上次选择）或 ``"reset"``（每次重置）。
        """
        normalized = str(mode or "").strip().lower()
        if normalized not in ("remember", "reset"):
            normalized = "remember"
        self._video_frame_pref_mode = normalized
        if self._current_preview_widget is not None:
            self._apply_video_frame_pref_mode(self._current_preview_widget)

    def current_file_info(self) -> Optional[dict]:
        """返回当前预览文件信息（无预览时为 None；信息面板联动用）。"""
        return self._current_file_info

    # ── 内部方法 ──

    def _apply_audio_background_effect(self, widget: QWidget) -> None:
        """将音频背景效果下发给支持的预览器（不支持则静默跳过）。"""
        setter = getattr(widget, "set_audio_background_effect", None)
        if not callable(setter):
            return
        try:
            setter(self._audio_background_effect)
        except Exception as exc:  # noqa: BLE001 - 开关下发失败不影响预览
            warning(f"音频背景效果下发失败: {exc}")

    def _apply_audio_background_fps(self, widget: QWidget) -> None:
        """将动态音频背景帧率下发给支持的预览器（不支持则静默跳过）。"""
        setter = getattr(widget, "set_audio_background_fps", None)
        if not callable(setter):
            return
        try:
            setter(self._audio_background_fps)
        except Exception as exc:  # noqa: BLE001 - 帧率下发失败不影响预览
            warning(f"动态音频背景帧率下发失败: {exc}")

    def _apply_office_preview_mode(self, widget: QWidget) -> None:
        """将 Office 预览方式下发给支持的预览器（不支持则静默跳过）。"""
        setter = getattr(widget, "set_office_preview_mode", None)
        if not callable(setter):
            return
        try:
            setter(self._office_preview_mode)
        except Exception as exc:  # noqa: BLE001 - 开关下发失败不影响预览
            warning(f"Office 预览方式下发失败: {exc}")

    def _apply_video_frame_pref_mode(self, widget: QWidget) -> None:
        """将视频静帧信息栏偏好策略下发给支持的预览器（不支持则静默跳过）。"""
        setter = getattr(widget, "set_video_frame_pref_mode", None)
        if not callable(setter):
            return
        try:
            setter(self._video_frame_pref_mode)
        except Exception as exc:  # noqa: BLE001 - 下发失败不影响预览
            warning(f"视频静帧偏好策略下发失败: {exc}")

    def _apply_ai_entry_flag(self, widget: QWidget) -> None:
        """将 AI 入口开关下发给支持的预览器（不支持则静默跳过）。"""
        if not hasattr(widget, "set_ai_entry_enabled"):
            return
        try:
            widget.set_ai_entry_enabled(self._ai_entry_enabled)
        except Exception as exc:  # noqa: BLE001 - 开关下发失败不影响预览
            warning(f"AI 入口开关下发失败: {exc}")
    
    
    def _apply_hidden_system_flags(self, widget: QWidget) -> None:
        """将隐藏/系统文件开关下发给支持的预览器（不支持则静默跳过）。

        顺序固定：先隐藏、后系统（系统可见性以隐藏开关为前提，反序会把
        「两者同开」下发成系统开关 no-op）。
        """
        hidden_setter = getattr(widget, "set_show_hidden_files", None)
        if callable(hidden_setter):
            try:
                hidden_setter(self._show_hidden_files)
            except Exception as exc:  # noqa: BLE001 - 开关下发失败不影响预览
                warning(f"显示隐藏文件开关下发失败: {exc}")
        system_setter = getattr(widget, "set_show_system_files", None)
        if callable(system_setter):
            try:
                system_setter(self._show_system_files)
            except Exception as exc:  # noqa: BLE001 - 开关下发失败不影响预览
                warning(f"显示系统文件开关下发失败: {exc}")

    def _get_previewer_class(self, file_info: dict) -> Optional[type]:
        """根据文件信息获取对应的预览器类。
        
        Args:
            file_info: 文件信息字典
            
        Returns:
            预览器类，如无匹配则返回 None
        """
        return PreviewerRegistry.get_previewer_class(file_info)
    
    def _is_audio_file(self, file_info: dict) -> bool:
        """判断文件是否为音频文件。
        
        Args:
            file_info: 文件信息字典
            
        Returns:
            是否为音频文件
        """
        suffix = file_info.get("suffix", "")
        if not suffix:
            return False
        return ("." + suffix.lstrip(".")).lower() in _AUDIO_EXTS
    
    def _show_placeholder(self) -> None:
        """在 _content_top 显示占位符标签。"""
        # 确保布局存在
        self._ensure_content_layout()
        
        # 清理当前预览器
        self._cleanup_current_preview()
        
        # 创建占位符标签
        if self._placeholder_label is None:
            self._placeholder_label = QLabel("选择文件以预览内容")
            self._placeholder_label.setAlignment(Qt.AlignCenter)
            # 空预览区不是焦点区：占位文字不可获得键盘焦点，点击空白处由
            # 主窗口统一回退到文件选择器。
            self._placeholder_label.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            register_widget_qss(self._placeholder_label,(
                f"color: {tm.qss_color(tm.text_hint)}; font-size: 14px; background: transparent;"
            ))
        
        # 添加到布局并确保可见（_cleanup_current_preview 会 hide 它）
        if self._content_layout is not None:
            self._content_layout.addWidget(self._placeholder_label)
            self._placeholder_label.show()
    
    def _ensure_content_layout(self) -> None:
        """确保 _content_top 有且仅有一个 QVBoxLayout，避免布局泄漏。"""
        # 如果已存在布局，检查是否为 QVBoxLayout
        existing_layout = self._content_top.layout()
        if existing_layout is not None:
            # 已存在布局，直接复用
            self._content_layout = existing_layout
            return
        
        # 创建新布局
        self._content_layout = QVBoxLayout(self._content_top)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(0)
    
    def _cleanup_current_preview(self) -> None:
        """清理当前预览器控件。"""
        # 隐藏并移除占位符
        if self._placeholder_label is not None:
            self._placeholder_label.hide()
            if self._content_layout is not None:
                self._content_layout.removeWidget(self._placeholder_label)
        
        # 清理当前预览器
        if self._current_preview_widget is not None:
            # 顶栏按钮先于预览器销毁摘除（按钮宿主可能位于预览器顶栏内部）
            self._detach_top_buttons()
            # 如果预览器有 stop_playback 方法，调用它（视频/音频预览器）
            if hasattr(self._current_preview_widget, "stop_playback"):
                try:
                    self._current_preview_widget.stop_playback()
                except (RuntimeError, AttributeError):
                    pass
            
            # 如果预览器有 cleanup 方法，调用它
            if hasattr(self._current_preview_widget, "cleanup"):
                try:
                    self._current_preview_widget.cleanup()
                except (RuntimeError, AttributeError):
                    pass
            
            # 从布局中移除
            if self._content_layout is not None:
                self._content_layout.removeWidget(self._current_preview_widget)
            
            # 设置父对象为 None 并标记删除
            self._current_preview_widget.setParent(None)
            self._current_preview_widget.deleteLater()
            self._current_preview_widget = None
            self._current_preview_type = None
            # 无预览器（占位态）：顶栏按钮无宿主，统一工具栏隐藏
            self._sync_action_host()
    
    def _load_preview(self, file_info: dict) -> None:
        """加载文件预览。
        
        Args:
            file_info: 文件信息字典
        """
        # 获取预览器类（导入失败时降级为「无法预览」，并记录日志——冻结包
        # 缺失预览器模块时没有日志就只剩一个永远不加载的占位区，无法排查）
        try:
            previewer_class = self._get_previewer_class(file_info)
        except Exception as exc:  # noqa: BLE001 - 预览器导入失败不影响其余 UI
            warning(
                f"预览器导入失败（{file_info.get('path', '')}）: {exc}"
            )
            previewer_class = None
        if previewer_class is None:
            previewer_class = UnsupportedPreviewerLayout
        
        # 确保布局存在
        self._ensure_content_layout()
        
        # 获取文件路径
        file_path = file_info.get("path", "")
        
        # 判断是否需要切换预览器
        same_type = (self._current_preview_type == previewer_class)
        
        if same_type and self._current_preview_widget is not None:
            # 同类型，复用预览器。
            # 注意：不在此处调用 stop_playback()——mpv 的 loadfile 命令会直接替换
            # 当前播放项；先 stop 反而会清空播放列表，使 mpv（idle=no 默认行为）
            # 触发 SHUTDOWN 退出核心，导致同实例后续所有加载失败。
            pass
        else:
            # 不同类型或无当前预览器，清理并创建新的
            self._cleanup_current_preview()
            
            # 创建新预览器实例
            try:
                self._current_preview_widget = previewer_class(self._content_top)
                self._current_preview_type = previewer_class
                # AI 入口开关下发（仅支持的预览器；关闭时不创建相关控件）
                self._apply_ai_entry_flag(self._current_preview_widget)
                # Office 预览方式下发（Office 预览器消费；默认 PDF 转换）
                self._apply_office_preview_mode(self._current_preview_widget)
                # 视频静帧偏好策略下发（媒体预览器消费；默认记住上次选择）
                self._apply_video_frame_pref_mode(self._current_preview_widget)
                # 音频背景效果与帧率下发（媒体预览器消费；默认流体背景 / 跟随屏幕刷新率）
                self._apply_audio_background_effect(self._current_preview_widget)
                self._apply_audio_background_fps(self._current_preview_widget)
                # 显示隐藏/系统文件开关下发（仅支持的预览器；文件夹预览器消费）
                self._apply_hidden_system_flags(self._current_preview_widget)
                # 运行中操作宿主变化通知（Office 转换完成后 PDF 顶栏接管时迁移按钮）
                self._connect_action_host_changed(self._current_preview_widget)
                # 根目录 Esc 宿主回调下发（压缩包/文件夹预览器消费）
                self._apply_root_escape_handler(self._current_preview_widget)
                # 内层条目选中信号转发（文件夹预览器等；主窗口据此联动信息面板）
                if hasattr(self._current_preview_widget, "entry_selected"):
                    try:
                        self._current_preview_widget.entry_selected.connect(
                            self.entry_selected.emit
                        )
                    except (RuntimeError, AttributeError):
                        pass
                # 预览器请求切换上/下一个文件（图像 ←→）转发给主窗口
                nav_signal = getattr(
                    self._current_preview_widget, "file_nav_requested", None
                )
                if nav_signal is not None:
                    try:
                        nav_signal.connect(self.file_nav_requested.emit)
                    except (RuntimeError, AttributeError):
                        pass
                
                # 添加到布局
                if self._content_layout is not None:
                    self._content_layout.addWidget(self._current_preview_widget)
            except Exception as exc:  # noqa: BLE001
                # 创建失败，显示占位符（必须留日志：静默吞掉会让打包环境
                # 的预览器缺失表现为「预览区永远空白」而难以定位）
                warning(
                    f"预览器创建失败（{previewer_class.__name__}）: {exc}"
                )
                self._show_placeholder()
                return
        
        # 隐藏占位符
        if self._placeholder_label is not None:
            self._placeholder_label.hide()
            if self._content_layout is not None:
                self._content_layout.removeWidget(self._placeholder_label)
        
        # 托盘恢复透传播放状态快照（一次性；仅当路径匹配时生效）
        pending_playback = self._pending_playback_state
        self._pending_playback_state = None
        if pending_playback is not None and self._current_preview_widget is not None:
            preparer = getattr(
                self._current_preview_widget, "prepare_resume_playback", None
            )
            if callable(preparer):
                try:
                    pending_path = pending_playback.get("file") or ""
                    if pending_path and file_path:
                        if os.path.normcase(
                            os.path.abspath(pending_path)
                        ) == os.path.normcase(os.path.abspath(file_path)):
                            preparer(pending_playback)
                except (RuntimeError, AttributeError, TypeError):
                    pass

        # 调用预览器的 set_file 方法
        try:
            # 判断是否为音频文件
            is_audio = self._is_audio_file(file_info)
            
            # 根据预览器类型调用不同的 set_file 签名
            if is_audio and hasattr(self._current_preview_widget, "set_file"):
                # 音频文件：调用 set_file(file_path, is_audio=True)
                # 检查 set_file 是否接受 is_audio 参数
                sig = inspect.signature(self._current_preview_widget.set_file)
                if "is_audio" in sig.parameters:
                    self._current_preview_widget.set_file(file_path, is_audio=True)
                else:
                    # 不支持 is_audio 参数，直接调用
                    self._current_preview_widget.set_file(file_path)
            elif hasattr(self._current_preview_widget, "set_file"):
                # 普通文件：支持完整 file_info 的预览器优先接收字典，旧预览器仍接收路径。
                if getattr(self._current_preview_widget, "accepts_file_info", False):
                    self._current_preview_widget.set_file(file_info)
                else:
                    self._current_preview_widget.set_file(file_path)
        except (RuntimeError, AttributeError, TypeError):
            # 加载失败，清理并显示占位符
            self._cleanup_current_preview()
            self._show_placeholder()

        # 预览器就绪（或加载失败后已占位）：同步顶栏按钮宿主
        self._sync_action_host()
