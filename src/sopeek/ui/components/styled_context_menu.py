"""WinUI 3 风格全局右键菜单组件与全局事件接管管理器。

特性：
- 纯 ``QPainter`` 绘制圆角卡片 + 1px 细边框 + 预烘焙软阴影（无 Qt 原生直角边框与双层阴影）；
- 紧凑型 Windows 11 现代右键菜单排版与入场微位移淡入动画（150ms OutCubic，自动翻转滑动方向）；
- 全量接入 ``theme.tm`` 配色方案，监听 ``theme_changed`` / ``colors_updated`` 实时重绘；
- 无缝接入 ``GlobalTooltipManager``：禁用 Qt 原生黄色 tooltip，支持在菜单项上渲染 WinUI 3 tooltip；
- 默认纯净文字布局（仅绘制勾选勾号、子菜单箭头与显式传入的自定义 SVG 图标）；
- 提供 ``GlobalContextMenuManager`` / ``install_global_context_menu(app)``，自动拦截全项目
  ``QLineEdit`` / ``QTextEdit`` / ``QPlainTextEdit`` / ``QTextBrowser`` / ``QAbstractSpinBox``
  的默认英文右键菜单，统一替换为全中文 ``StyledContextMenu``，同时尊重显式自定义
  ``contextMenuEvent`` / ``CustomContextMenu`` / ``NoContextMenu`` 与 opt-out 属性。
"""

from __future__ import annotations

from typing import Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QParallelAnimationGroup,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
)
from PySide6.QtGui import (
    QAction,
    QColor,
    QContextMenuEvent,
    QCursor,
    QFont,
    QFontMetrics,
    QIcon,
    QPainter,
    QPen,
)
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QLineEdit,
    QMenu,
    QPlainTextEdit,
    QProxyStyle,
    QStyle,
    QStyleOptionMenuItem,
    QTextEdit,
    QWidget,
)

from sopeek.ui.components.paint_utils import (
    draw_checkmark,
    draw_chevron,
    render_soft_shadow,
    shadow_padding,
)
from theme import tm

# ── WinUI 3 紧凑右键菜单设计常量 ────────────────────────────────────
MENU_RADIUS = 8              # 卡片圆角（px）
ITEM_RADIUS = 5              # 菜单项悬停高亮圆角（px）
MENU_PAD_X = 4               # 卡片内部左右留白（px）
MENU_PAD_Y = 4               # 卡片内部上下留白（px）
ITEM_HEIGHT = 30             # 紧凑型菜单项行高（px）
ITEM_PAD_X = 10              # 菜单项内部左右边距（px）
SEP_HEIGHT = 9               # 分隔线占位总高度（px）
SEP_MARGIN_X = 10            # 分隔线距卡片边缘的水平内缩（px）
MIN_MENU_WIDTH = 136         # 卡片最小宽度（px）
ICON_SLOT_W = 22             # 勾选 / 自定义图标槽位宽度（px）
ICON_SIZE = 15               # 显式传入图标的绘制边长（px）
SUBMENU_SLOT_W = 18          # 子菜单右箭头槽位宽度（px）
SHORTCUT_GAP = 24            # 标签与快捷键文字的最小间距（px）
SHADOW_BLUR = 12             # 预烘焙软阴影模糊直径（px）
SHADOW_OFFSET_Y = 3          # 软阴影垂直偏移（px）
SHADOW_PAD = 6               # 传给 shadow_padding 的最小透明边距（px）
ENTER_DURATION = 150         # Windows 11 风格入场动画时长（ms）
ENTER_SLIDE_OFFSET = 10      # 入场微位移（px）
SUBMENU_POPUP_DELAY = 180    # 子菜单悬停展开延迟（ms）

#: 动态属性名：设为 True 的控件跳过全局 WinUI 3 右键菜单接管，保留原生行为。
NATIVE_CONTEXT_MENU_PROPERTY = "spk_native_context_menu"

_FONT_SIZE_FALLBACK = 10


def _resolve_menu_font(target: Optional[QWidget] = None) -> QFont:
    """解析跟随应用全局字体的菜单字体（常规字重）。"""
    app = QApplication.instance()
    font: Optional[QFont] = None
    if app is not None:
        global_font = getattr(app, "global_font", None)
        if isinstance(global_font, QFont) and global_font.pointSize() > 0:
            font = QFont(global_font)
        else:
            app_font = app.font()
            if app_font.pointSize() > 0:
                font = QFont(app_font)
    if font is None and target is not None:
        try:
            tf = target.font()
            if tf.pointSize() > 0:
                font = QFont(tf)
        except RuntimeError:
            pass
    if font is None:
        font = QFont("Microsoft YaHei UI", _FONT_SIZE_FALLBACK)
    if font.pointSize() <= 0:
        font.setPointSize(_FONT_SIZE_FALLBACK)
    font.setWeight(QFont.Normal)
    return font


def _action_shortcut_text(action: QAction) -> str:
    """返回菜单项的快捷键显示文本（空时返回空串）。"""
    seq = action.shortcut()
    if seq.isEmpty():
        return ""
    return seq.toString()


def _menu_column_flags(menu: Optional[QMenu]) -> tuple[bool, bool]:
    """统计菜单是否需要左侧图标/勾选槽位以及右侧子菜单箭头槽位。"""
    if menu is None:
        return False, False
    has_left = False
    has_submenu = False
    for act in menu.actions():
        if act.isSeparator() or not act.isVisible():
            continue
        if act.isCheckable() or not act.icon().isNull():
            has_left = True
        if act.menu() is not None:
            has_submenu = True
        if has_left and has_submenu:
            break
    return has_left, has_submenu


class _WinUIMenuStyle(QProxyStyle):
    """为 :class:`StyledContextMenu` 提供像素一致的几何度量。

    通过覆写 ``pixelMetric`` 与 ``sizeFromContents``，保证 Qt 内部的
    ``actionAt`` / ``actionGeometry`` / 键盘导航 / 子菜单定位与自绘
    ``paintEvent`` 严格共用同一套尺寸。
    """

    def __init__(self, shadow_pad: int) -> None:
        super().__init__("fusion")
        self._shadow_pad = shadow_pad

    def pixelMetric(self, metric, option=None, widget=None) -> int:  # noqa: N802
        if metric in (
            QStyle.PM_MenuPanelWidth,
            QStyle.PM_MenuHMargin,
            QStyle.PM_MenuVMargin,
            QStyle.PM_MenuDesktopFrameWidth,
            QStyle.PM_MenuTearoffHeight,
        ):
            return 0
        if metric == QStyle.PM_SubMenuOverlap:
            # 让子菜单紧贴父卡片边缘，而非悬浮在透明阴影留白外侧
            return max(-self._shadow_pad * 2 + 2, -40)
        return super().pixelMetric(metric, option, widget)

    def styleHint(self, hint, option=None, widget=None, returnData=None) -> int:  # noqa: N802
        if hint == QStyle.SH_Menu_SubMenuPopupDelay:
            return SUBMENU_POPUP_DELAY
        return super().styleHint(hint, option, widget, returnData)

    def sizeFromContents(self, ct, opt, size, widget=None) -> QSize:  # noqa: N802
        if ct == QStyle.CT_Menu:
            return size
        if ct == QStyle.CT_MenuItem and isinstance(opt, QStyleOptionMenuItem):
            if opt.menuItemType == QStyleOptionMenuItem.Separator:
                return QSize(max(size.width(), MIN_MENU_WIDTH - MENU_PAD_X * 2), SEP_HEIGHT)

            menu = widget if isinstance(widget, QMenu) else None
            font = _resolve_menu_font(menu)
            fm = QFontMetrics(font)

            raw_text = opt.text or ""
            if "\t" in raw_text:
                label_text, shortcut_text = raw_text.split("\t", 1)
            else:
                label_text, shortcut_text = raw_text, ""

            has_left, has_submenu = _menu_column_flags(menu)
            width = ITEM_PAD_X * 2
            if has_left:
                width += ICON_SLOT_W
            width += fm.horizontalAdvance(label_text)
            if shortcut_text:
                width += SHORTCUT_GAP + fm.horizontalAdvance(shortcut_text)
            if has_submenu or opt.menuItemType == QStyleOptionMenuItem.SubMenu:
                width += SUBMENU_SLOT_W

            min_item_w = MIN_MENU_WIDTH - MENU_PAD_X * 2
            return QSize(max(width, min_item_w), ITEM_HEIGHT)
        return super().sizeFromContents(ct, opt, size, widget)


class StyledContextMenu(QMenu):
    """WinUI 3 风格全局右键菜单。

    完全保留原生 ``QMenu`` 行为：子菜单自动定位与边缘翻转、键盘方向键与
    首字母导航、点击外部自动关闭、``exec()`` 返回触发的 ``QAction``。
    """

    def __init__(self, title: str = "", parent: Optional[QWidget] = None):
        super().__init__(title, parent)
        self._shadow_pad: int = shadow_padding(SHADOW_BLUR, SHADOW_PAD)
        self._menu_style = _WinUIMenuStyle(self._shadow_pad)
        self._font: QFont = _resolve_menu_font(parent)
        self._theme_connected: bool = False
        self._hovered_action: Optional[QAction] = None

        # 顶层透明弹窗 + 禁用原生直角阴影，由 paintEvent 绘制圆角卡片与软阴影
        self.setWindowFlags(
            self.windowFlags() | Qt.FramelessWindowHint | Qt.NoDropShadowWindowHint
        )
        self.setAttribute(Qt.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setToolTipsVisible(False)  # 禁用原生黄色 tooltip，统一走 GlobalTooltipManager
        self.setFont(self._font)
        self.setStyle(self._menu_style)

        pad = self._shadow_pad
        self.setContentsMargins(
            pad + MENU_PAD_X,
            pad + MENU_PAD_Y,
            pad + MENU_PAD_X,
            pad + MENU_PAD_Y + SHADOW_OFFSET_Y,
        )

        # Windows 11 现代入场动画：淡入 + 轻微垂直位移（150ms OutCubic）
        self._enter_group = QParallelAnimationGroup(self)
        self._fade_in = QPropertyAnimation(self, b"windowOpacity", self._enter_group)
        self._fade_in.setDuration(ENTER_DURATION)
        self._fade_in.setEasingCurve(QEasingCurve.OutCubic)
        self._slide_in = QPropertyAnimation(self, b"pos", self._enter_group)
        self._slide_in.setDuration(ENTER_DURATION)
        self._slide_in.setEasingCurve(QEasingCurve.OutCubic)
        self._enter_group.addAnimation(self._fade_in)
        self._enter_group.addAnimation(self._slide_in)

        self.hovered.connect(self._on_action_hovered)
        self._connect_theme_signals()

    # ── 主题信号 ────────────────────────────────────────────────

    def _connect_theme_signals(self) -> None:
        if self._theme_connected:
            return
        try:
            tm.theme_changed.connect(self._on_theme_changed)
            tm.colors_updated.connect(self._on_theme_changed)
            self._theme_connected = True
        except Exception:
            pass

    def _disconnect_theme_signals(self) -> None:
        if not self._theme_connected:
            return
        try:
            tm.theme_changed.disconnect(self._on_theme_changed)
        except Exception:
            pass
        try:
            tm.colors_updated.disconnect(self._on_theme_changed)
        except Exception:
            pass
        self._theme_connected = False

    def _on_theme_changed(self, *_args) -> None:
        if self.isVisible():
            self.update()

    def _on_action_hovered(self, action: QAction) -> None:
        self._hovered_action = action
        self.update()

    # ── 兼容静态接口 ────────────────────────────────────────────

    @staticmethod
    def _qss() -> str:
        """保留向后兼容签名；当前菜单已全面迁移为纯 QPainter 自绘。"""
        return ""

    # ── 公共 API ────────────────────────────────────────────────

    def shadow_pad(self) -> int:
        """返回卡片四周透明阴影边距（px）。"""
        return self._shadow_pad

    def add_item(
        self,
        label: str,
        shortcut: str = "",
        callback=None,
        disabled: bool = False,
        danger: bool = False,
        checkable: bool = False,
        checked: bool = False,
        tooltip: str = "",
        icon: Optional[QIcon] = None,
    ) -> QAction:
        """向菜单添加一个操作项。

        Args:
            label:     显示文本（中文）。
            shortcut:  快捷键文本（如 ``"Ctrl+C"``），仅右对齐展示并设置到 QAction。
            callback:  触发回调，始终以零参调用（内部吸收 ``triggered(bool)``）。
            disabled:  禁用并置灰。
            danger:    危险操作（使用 ``tm.danger`` 配色）。
            checkable: 是否可勾选。
            checked:   初始勾选态。
            tooltip:   悬停提示文本（由全局 WinUI 3 Tooltip 渲染）。
            icon:      可选自定义图标（默认不显示任何内置图标）。

        Returns:
            创建的 ``QAction``。
        """
        action = QAction(label, self)

        if shortcut:
            action.setShortcut(shortcut)
        if disabled:
            action.setEnabled(False)
        if danger:
            action.setProperty("danger", True)
        if checkable:
            action.setCheckable(True)
            if checked:
                action.setChecked(True)
        if tooltip:
            action.setToolTip(tooltip)
        if icon is not None and not icon.isNull():
            action.setIcon(icon)

        if callback is not None:
            action.triggered.connect(lambda *args, cb=callback: cb())

        self.addAction(action)
        return action

    def add_separator(self) -> QAction:
        """插入一条水平分隔线。"""
        return self.addSeparator()

    def add_submenu(self, label: str, menu: "StyledContextMenu") -> QAction:
        """挂载子菜单。"""
        action = self.addMenu(menu)
        action.setText(label)
        return action

    # ── 绘制 ────────────────────────────────────────────────────

    def paintEvent(self, event) -> None:  # noqa: N802
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)

        pad = self._shadow_pad
        card_rect = QRectF(
            float(pad),
            float(pad),
            float(self.width() - pad * 2),
            float(self.height() - pad * 2 - SHADOW_OFFSET_Y),
        )
        cw = max(1, int(round(card_rect.width())))
        ch = max(1, int(round(card_rect.height())))
        is_dark = tm.is_dark_theme()

        # 1) 预烘焙软阴影
        shadow_color = (
            tm.with_alpha(tm.black, 108)
            if is_dark
            else tm.with_alpha(tm.black, 38)
        )
        shadow_pm = render_soft_shadow(
            cw,
            ch,
            MENU_RADIUS,
            SHADOW_BLUR,
            shadow_color,
            SHADOW_PAD,
        )
        if not shadow_pm.isNull():
            pad_eff = (shadow_pm.width() - cw) // 2
            painter.drawPixmap(
                int(card_rect.x()) - pad_eff,
                int(card_rect.y()) - pad_eff + SHADOW_OFFSET_Y,
                shadow_pm,
            )

        # 2) WinUI 3 圆角卡片主体 + 1px 细边框
        if is_dark:
            card_bg = tm.alpha_of(tm.surface, 97)
            card_border = tm.alpha_of(tm.white, 12)
            hover_bg = tm.alpha_of(tm.fill, 65)
            danger_hover_bg = tm.alpha_of(tm.danger, 18)
            sep_color = tm.alpha_of(tm.white, 10)
        else:
            card_bg = tm.alpha_of(tm.white, 98)
            card_border = tm.alpha_of(tm.text, 12)
            hover_bg = tm.alpha_of(tm.accent, 14)
            danger_hover_bg = tm.alpha_of(tm.danger, 12)
            sep_color = tm.alpha_of(tm.text, 10)

        painter.setPen(QPen(card_border, 1.0))
        painter.setBrush(card_bg)
        painter.drawRoundedRect(
            card_rect.adjusted(0.5, 0.5, -0.5, -0.5),
            float(MENU_RADIUS),
            float(MENU_RADIUS),
        )

        # 3) 逐项绘制（严格复用 Qt actionGeometry，与命中测试 100% 对齐）
        has_left, has_submenu = _menu_column_flags(self)
        active = self.activeAction()
        painter.setFont(self._font)
        fm = QFontMetrics(self._font)

        for action in self.actions():
            if not action.isVisible():
                continue
            geom = self.actionGeometry(action)
            if geom.isEmpty():
                continue
            rect = QRectF(geom)

            if action.isSeparator():
                y = rect.center().y()
                painter.setPen(QPen(sep_color, 1.0))
                painter.drawLine(
                    QPoint(int(card_rect.left() + SEP_MARGIN_X), int(round(y))),
                    QPoint(int(card_rect.right() - SEP_MARGIN_X), int(round(y))),
                )
                continue

            enabled = action.isEnabled()
            is_danger = bool(action.property("danger"))
            is_active = (action is active) and enabled

            # 悬停/键盘高亮胶囊
            if is_active:
                painter.setPen(Qt.NoPen)
                painter.setBrush(danger_hover_bg if is_danger else hover_bg)
                painter.drawRoundedRect(
                    rect.adjusted(0.0, 1.0, 0.0, -1.0),
                    float(ITEM_RADIUS),
                    float(ITEM_RADIUS),
                )

            left_x = rect.left() + ITEM_PAD_X
            right_x = rect.right() - ITEM_PAD_X

            # 左侧勾选勾号或显式传入的自定义图标
            if has_left:
                slot = QRectF(left_x, rect.top(), float(ICON_SLOT_W - 4), rect.height())
                if action.isCheckable() and action.isChecked():
                    check_rect = QRectF(
                        slot.center().x() - 6.5,
                        slot.center().y() - 6.5,
                        13.0,
                        13.0,
                    )
                    check_color = tm.accent if enabled else tm.text_disabled
                    draw_checkmark(painter, check_rect, check_color, pen_width=1.8)
                elif not action.icon().isNull():
                    mode = QIcon.Normal if enabled else QIcon.Disabled
                    pm = action.icon().pixmap(ICON_SIZE, ICON_SIZE, mode)
                    if not pm.isNull():
                        ix = int(slot.center().x() - pm.width() / (2 * pm.devicePixelRatio()))
                        iy = int(slot.center().y() - pm.height() / (2 * pm.devicePixelRatio()))
                        painter.drawPixmap(ix, iy, pm)
                left_x += ICON_SLOT_W

            # 右侧子菜单箭头
            if has_submenu:
                if action.menu() is not None:
                    chev_rect = QRectF(
                        right_x - 8.0,
                        rect.center().y() - 4.5,
                        8.0,
                        9.0,
                    )
                    chev_color = tm.text_secondary if enabled else tm.text_disabled
                    draw_chevron(
                        painter,
                        chev_rect,
                        chev_color,
                        direction="right",
                        pen_width=1.5,
                    )
                right_x -= SUBMENU_SLOT_W

            # 文本颜色
            if not enabled:
                text_color = tm.text_disabled
            elif is_danger:
                text_color = tm.danger
            else:
                text_color = tm.text

            # 快捷键右对齐
            shortcut_text = _action_shortcut_text(action)
            label_right = right_x
            if shortcut_text:
                sw = fm.horizontalAdvance(shortcut_text)
                sc_color = tm.text_secondary if enabled else tm.text_disabled
                painter.setPen(sc_color)
                sc_rect = QRectF(right_x - sw, rect.top(), float(sw), rect.height())
                painter.drawText(
                    sc_rect, Qt.AlignRight | Qt.AlignVCenter, shortcut_text
                )
                label_right = right_x - sw - SHORTCUT_GAP

            # 主文案（去除 Qt 加速键孤立 '&' 前缀，保留 '&&' 转义）
            label_text = action.text().replace("&&", "\x00").replace("&", "").replace("\x00", "&")
            label_rect = QRectF(
                left_x,
                rect.top(),
                max(0.0, label_right - left_x),
                rect.height(),
            )
            painter.setPen(text_color)
            painter.drawText(
                label_rect,
                Qt.AlignLeft | Qt.AlignVCenter,
                fm.elidedText(label_text, Qt.ElideRight, int(label_rect.width())),
            )

    # ── 动画与生命周期 ──────────────────────────────────────────

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        self._font = _resolve_menu_font(self.parentWidget())
        self.setFont(self._font)
        self._animate_in()

    def hideEvent(self, event) -> None:  # noqa: N802
        self._enter_group.stop()
        self.setWindowOpacity(1.0)
        self._hovered_action = None
        super().hideEvent(event)

    def _animate_in(self) -> None:
        """播放 Windows 11 风格淡入 + 轻微垂直滑入动画。"""
        self._enter_group.stop()
        final_pos = QPoint(self.pos())

        # 判断菜单是否在鼠标/锚点上方弹出：若是则自下而上微滑，否则自上而下微滑
        cursor_pos = QCursor.pos()
        center_y = final_pos.y() + self.height() // 2
        slide_dir = 1 if center_y < cursor_pos.y() else -1
        start_pos = QPoint(final_pos.x(), final_pos.y() + slide_dir * ENTER_SLIDE_OFFSET)

        self.setWindowOpacity(0.0)
        self.move(start_pos)

        self._fade_in.setStartValue(0.0)
        self._fade_in.setEndValue(1.0)
        self._slide_in.setStartValue(start_pos)
        self._slide_in.setEndValue(final_pos)
        self._enter_group.start()

    def cleanup(self) -> None:
        """断开主题信号并停止动画。"""
        self._enter_group.stop()
        self._disconnect_theme_signals()


# ──────────────────────────────────────────────────────────────────────
# 全局统一接口与默认编辑控件右键菜单接管
# ──────────────────────────────────────────────────────────────────────

def show_context_menu(
    menu: StyledContextMenu,
    global_pos: QPoint,
) -> Optional[QAction]:
    """统一弹出 ``StyledContextMenu`` 的全局入口。"""
    return menu.exec(global_pos)


def _delete_line_edit_selection(edit: QLineEdit) -> None:
    """删除 ``QLineEdit`` 当前选区（无选区时无操作）。"""
    if edit.hasSelectedText():
        edit.del_()


def _delete_text_edit_selection(edit: QTextEdit | QPlainTextEdit) -> None:
    """删除 ``QTextEdit`` / ``QPlainTextEdit`` 当前选区。"""
    cursor = edit.textCursor()
    if cursor.hasSelection():
        cursor.removeSelectedText()
        edit.setTextCursor(cursor)


def _clipboard_has_text() -> bool:
    cb = QApplication.clipboard()
    if cb is None:
        return False
    return bool(cb.text())


def _build_line_edit_menu(edit: QLineEdit) -> StyledContextMenu:
    menu = StyledContextMenu(parent=edit)
    ro = edit.isReadOnly()
    is_secret = edit.echoMode() != QLineEdit.Normal
    has_sel = edit.hasSelectedText()
    has_text = bool(edit.text())

    if not ro:
        menu.add_item(
            "撤销",
            shortcut="Ctrl+Z",
            disabled=not edit.isUndoAvailable(),
            callback=edit.undo,
        )
        menu.add_item(
            "重做",
            shortcut="Ctrl+Y",
            disabled=not edit.isRedoAvailable(),
            callback=edit.redo,
        )
        menu.add_separator()
        menu.add_item(
            "剪切",
            shortcut="Ctrl+X",
            disabled=(not has_sel or is_secret),
            callback=edit.cut,
        )

    menu.add_item(
        "复制",
        shortcut="Ctrl+C",
        disabled=(not has_sel or is_secret),
        callback=edit.copy,
    )

    if not ro:
        menu.add_item(
            "粘贴",
            shortcut="Ctrl+V",
            disabled=not _clipboard_has_text(),
            callback=edit.paste,
        )
        menu.add_item(
            "删除",
            shortcut="Del",
            disabled=not has_sel,
            callback=lambda e=edit: _delete_line_edit_selection(e),
        )

    menu.add_separator()
    menu.add_item(
        "全选",
        shortcut="Ctrl+A",
        disabled=not has_text,
        callback=edit.selectAll,
    )
    return menu


def _build_text_edit_menu(edit: QTextEdit | QPlainTextEdit) -> StyledContextMenu:
    menu = StyledContextMenu(parent=edit)
    ro = edit.isReadOnly()
    cursor = edit.textCursor()
    has_sel = cursor.hasSelection()
    doc = edit.document()
    has_text = bool(doc is not None and not doc.isEmpty())

    if not ro:
        undo_ok = bool(doc is not None and doc.isUndoAvailable())
        redo_ok = bool(doc is not None and doc.isRedoAvailable())
        menu.add_item(
            "撤销",
            shortcut="Ctrl+Z",
            disabled=not undo_ok,
            callback=edit.undo,
        )
        menu.add_item(
            "重做",
            shortcut="Ctrl+Y",
            disabled=not redo_ok,
            callback=edit.redo,
        )
        menu.add_separator()
        menu.add_item(
            "剪切",
            shortcut="Ctrl+X",
            disabled=not has_sel,
            callback=edit.cut,
        )

    menu.add_item(
        "复制",
        shortcut="Ctrl+C",
        disabled=not has_sel,
        callback=edit.copy,
    )

    if not ro:
        menu.add_item(
            "粘贴",
            shortcut="Ctrl+V",
            disabled=not _clipboard_has_text(),
            callback=edit.paste,
        )
        menu.add_item(
            "删除",
            shortcut="Del",
            disabled=not has_sel,
            callback=lambda e=edit: _delete_text_edit_selection(e),
        )

    menu.add_separator()
    menu.add_item(
        "全选",
        shortcut="Ctrl+A",
        disabled=not has_text,
        callback=edit.selectAll,
    )
    return menu


def create_standard_edit_menu(widget: QWidget) -> Optional[StyledContextMenu]:
    """为标准输入 / 只读文本控件构建全中文 WinUI 3 右键菜单。"""
    if isinstance(widget, QLineEdit):
        return _build_line_edit_menu(widget)
    if isinstance(widget, (QTextEdit, QPlainTextEdit)):
        return _build_text_edit_menu(widget)
    if isinstance(widget, QAbstractSpinBox):
        le = widget.findChild(QLineEdit)
        if le is not None:
            return _build_line_edit_menu(le)
    return None


def _has_custom_context_menu_override(widget: QWidget) -> bool:
    """判断控件子类是否自行覆写了 ``contextMenuEvent``。"""
    cls = type(widget)
    for base in (QLineEdit, QPlainTextEdit, QTextEdit, QAbstractSpinBox):
        if isinstance(widget, base):
            return cls.contextMenuEvent is not base.contextMenuEvent
    return False


class GlobalContextMenuManager(QObject):
    """应用级 WinUI 3 右键菜单接管器。

    拦截 ``QEvent.ContextMenu``，将全项目所有使用默认 Qt 菜单的输入框与
    只读文本/富文本预览控件（``QLineEdit`` / ``QTextEdit`` / ``QPlainTextEdit`` /
    ``QTextBrowser`` / ``QAbstractSpinBox``）统一接管为全中文 ``StyledContextMenu``，
    消除 Qt 默认英文菜单文字与未经设计的系统图标。
    """

    def __init__(self, app: QApplication) -> None:
        super().__init__(app)
        self._app = app
        self._installed = False

    def install(self) -> None:
        """安装应用级事件过滤器（幂等）。"""
        if self._installed:
            return
        self._app.installEventFilter(self)
        self._installed = True

    def uninstall(self) -> None:
        """卸载应用级事件过滤器。"""
        if not self._installed:
            return
        try:
            self._app.removeEventFilter(self)
        except RuntimeError:
            pass
        self._installed = False

    def _resolve_target(self, obj: QObject) -> Optional[QWidget]:
        if not isinstance(obj, QWidget):
            return None
        parent = obj.parentWidget()
        if isinstance(parent, QAbstractScrollArea) and obj is parent.viewport():
            return parent
        return obj

    def _should_intercept(self, target: QWidget) -> bool:
        if not isinstance(target, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox)):
            return False
        try:
            if target.property(NATIVE_CONTEXT_MENU_PROPERTY):
                return False
            if target.contextMenuPolicy() != Qt.DefaultContextMenu:
                return False
        except RuntimeError:
            return False
        if _has_custom_context_menu_override(target):
            return False
        return True

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:  # noqa: N802
        if event.type() != QEvent.ContextMenu or not isinstance(event, QContextMenuEvent):
            return False
        target = self._resolve_target(obj)
        if target is None or not self._should_intercept(target):
            return False
        menu = create_standard_edit_menu(target)
        if menu is None:
            return False
        event.accept()
        show_context_menu(menu, event.globalPos())
        menu.cleanup()
        menu.deleteLater()
        return True


_global_context_menu_manager: Optional[GlobalContextMenuManager] = None


def install_global_context_menu(
    app: Optional[QApplication] = None,
) -> Optional[GlobalContextMenuManager]:
    """为应用安装 WinUI 3 全局右键菜单接管器（幂等）。"""
    global _global_context_menu_manager
    target_app = app if app is not None else QApplication.instance()
    if target_app is None:
        return None
    if _global_context_menu_manager is not None:
        if _global_context_menu_manager._app is target_app:
            _global_context_menu_manager.install()
            return _global_context_menu_manager
        _global_context_menu_manager.uninstall()
    manager = GlobalContextMenuManager(target_app)
    manager.install()
    _global_context_menu_manager = manager
    return manager


def uninstall_global_context_menu() -> None:
    """卸载并释放全局右键菜单接管器。"""
    global _global_context_menu_manager
    if _global_context_menu_manager is not None:
        _global_context_menu_manager.uninstall()
        _global_context_menu_manager = None


def get_global_context_menu_manager() -> Optional[GlobalContextMenuManager]:
    """返回当前已安装的全局右键菜单接管器实例（未安装时为 ``None``）。"""
    return _global_context_menu_manager
