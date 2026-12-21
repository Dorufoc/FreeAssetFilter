# -*- coding: utf-8 -*-
"""文件选择器收藏夹弹窗内部视图（WinUI 3 / Windows 11 风格）。

提供可独立复用与测试的收藏夹弹窗内容组件：
- ``FavoritesListWidget``：挂载 ``StyledScrollBar``、复用文件信息卡片的
  ``LIST_CONFIG`` 布局节奏与 ``tm.hover_veil`` 悬停反馈过渡，单击即跳转。
- ``_FavoriteItemDelegate``：双行收藏夹条目自绘，直接使用
  ``FileIconManager`` 文件信息卡片图标集，不设左侧指示条与强调色选中底。
- ``FavoritesDialogContent``：顶部搜索/收藏当前工具条 + 卡片式三态容器
  （列表 / 暂无收藏 / 搜索无匹配）+ 复用行内操作按钮栏。

所有颜色均实时取自 :mod:`theme` 的 ``tm`` 令牌，绝不使用丢失 alpha 的 ``.name()``
处理半透明色值；所有动画均受 :func:`is_animation_enabled` 守卫。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Dict, List, Optional

from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRectF,
    QSize,
    Qt,
    Property,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QKeyEvent,
    QPainter,
    QPaintEvent,
)
from PySide6.QtWidgets import (
    QAbstractItemView,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QStackedLayout,
    QStyledItemDelegate,
    QStyleOptionViewItem,
    QVBoxLayout,
    QWidget,
)

from components.file_card_delegate import LIST_CONFIG
from components.icon_utils import render_icon
from components.styled_button import StyledButton
from components.styled_lineedit import StyledLineEdit
from components.styled_scroll_area import StyledScrollBar
from sopeek._paths import icons_dir
from sopeek.services.file_icon_manager import FileIconManager
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.animation_settings import is_animation_enabled
from theme import tm


# ── 自定义数据角色 ──────────────────────────────────────────────────────────
FAV_NAME_ROLE = int(Qt.ItemDataRole.UserRole) + 1
FAV_EXISTS_ROLE = int(Qt.ItemDataRole.UserRole) + 2

# ── 布局度量常量（对齐 file_card_delegate.LIST_CONFIG） ─────────────────────
ROW_HEIGHT = 60
ROW_MARGIN_H = 6
ROW_MARGIN_V = 2
ROW_RADIUS = int(LIST_CONFIG["radius"])
ROW_PADDING_H = int(LIST_CONFIG["padding"])
ROW_GAP = int(LIST_CONFIG["gap"])
ICON_SIZE = 32
CARD_RADIUS = 8
CARD_HEIGHT = 320
ACTION_BAR_RESERVED_WIDTH = 66  # 2 个 sm(24px) StyledButton + 间距 + 右内边距


def _make_ui_font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """按像素字号创建项目统一 UI 字体。"""
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(pixel_size)
    font.setWeight(weight)
    return font


def _scaled_alpha(color: QColor, progress: float) -> QColor:
    """复制颜色并按 ``progress ∈ [0, 1]`` 缩放 alpha 通道。"""
    result = QColor(color)
    t = max(0.0, min(1.0, float(progress)))
    result.setAlpha(int(round(result.alpha() * t)))
    return result


class _FavoritesCardFrame(QWidget):
    """WinUI 3 圆角卡片容器，自绘 ``card_fill`` 与 1px ``card_border``。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFixedHeight(CARD_HEIGHT)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5)
            painter.setPen(tm.card_border)
            painter.setBrush(tm.card_fill)
            painter.drawRoundedRect(rect, CARD_RADIUS, CARD_RADIUS)
        finally:
            painter.end()


class _SearchIconOverlay(QWidget):
    """叠加在搜索输入框左侧的矢量放大镜图标（鼠标事件穿透）。"""

    def __init__(self, parent: QWidget) -> None:
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self.setAttribute(Qt.WidgetAttribute.WA_NoSystemBackground, True)
        self.setFixedSize(20, 20)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            render_icon(
                painter,
                "search",
                QRectF(2.5, 2.5, 15.0, 15.0),
                tm.text_hint,
            )
        finally:
            painter.end()


class _EmptyStateBadge(QWidget):
    """空状态顶部柔和圆角图标承托。"""

    def __init__(self, icon_name: str, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self.setFixedSize(56, 56)

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802 - Qt API
        del event
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            rect = QRectF(self.rect()).adjusted(1.0, 1.0, -1.0, -1.0)
            painter.setPen(tm.card_border)
            painter.setBrush(tm.subtle_fill)
            painter.drawRoundedRect(rect, 14, 14)
            icon_rect = QRectF(
                (self.width() - 26) / 2.0,
                (self.height() - 26) / 2.0,
                26,
                26,
            )
            icon_color = tm.accent if self._icon_name == "star" else tm.text_secondary
            render_icon(painter, self._icon_name, icon_rect, icon_color)
        finally:
            painter.end()


class _FavoriteItemDelegate(QStyledItemDelegate):
    """对齐文件信息卡片视觉语言的收藏夹双行列表项绘制委托。

    不使用左侧选中指示条或强调色选中底；仅在 Hover 时叠加与
    ``FileCardDelegate`` 一致的 ``tm.hover_veil`` 覆盖层。
    """

    def __init__(self, list_widget: FavoritesListWidget) -> None:
        super().__init__(list_widget)
        self._list_widget = list_widget
        self._name_font = _make_ui_font(13, QFont.Weight.DemiBold)
        self._path_font = _make_ui_font(12, QFont.Weight.Normal)
        self._badge_font = _make_ui_font(10, QFont.Weight.Medium)

    def sizeHint(self, option: QStyleOptionViewItem, index) -> QSize:  # noqa: N802 - Qt API
        del option, index
        return QSize(0, ROW_HEIGHT)

    def paint(self, painter: QPainter, option: QStyleOptionViewItem, index) -> None:  # noqa: N802 - Qt API
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setRenderHint(QPainter.RenderHint.TextAntialiasing)

        row = index.row()
        hover_t = self._list_widget.hover_progress_for_row(row)
        is_hovered = row == self._list_widget.hovered_row()

        name = str(index.data(FAV_NAME_ROLE) or "")
        path = str(index.data(Qt.ItemDataRole.UserRole) or "")
        exists = bool(index.data(FAV_EXISTS_ROLE))

        row_rect = QRectF(option.rect).adjusted(
            ROW_MARGIN_H, ROW_MARGIN_V, -ROW_MARGIN_H, -ROW_MARGIN_V
        )

        # ── Hover 反馈（与 FileCardDelegate 一致：tm.hover_veil 渐变覆盖）──
        if hover_t > 0.003:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(_scaled_alpha(tm.hover_veil, hover_t))
            painter.drawRoundedRect(row_rect, ROW_RADIUS, ROW_RADIUS)

        # ── 图标（直接复用文件信息卡片的 FileIconManager 图标集） ──
        icon_x = row_rect.left() + ROW_PADDING_H
        icon_y = row_rect.center().y() - ICON_SIZE / 2.0
        icon_rect = QRectF(icon_x, icon_y, ICON_SIZE, ICON_SIZE)
        if not exists:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tm.alpha_of(tm.warning, 18))
            painter.drawRoundedRect(icon_rect, 8.0, 8.0)
            warn_rect = icon_rect.adjusted(7.0, 7.0, -7.0, -7.0)
            render_icon(painter, "warning", warn_rect, tm.warning)
        else:
            dpr = float(painter.device().devicePixelRatioF() or 1.0)
            pm = FileIconManager().get_icon_pixmap(
                {"path": path, "name": name, "is_dir": True, "suffix": ""},
                icon_size=ICON_SIZE,
                dpr=dpr,
            )
            if pm is not None and not pm.isNull():
                painter.drawPixmap(icon_rect, pm, QRectF(pm.rect()))
            else:
                render_icon(
                    painter,
                    "folder",
                    icon_rect.adjusted(4.0, 4.0, -4.0, -4.0),
                    tm.text_secondary,
                )

        # ── 文字排版区 ────────────────────────────────────────────
        right_reserve = ACTION_BAR_RESERVED_WIDTH if is_hovered else ROW_PADDING_H
        text_left = icon_rect.right() + ROW_GAP
        text_right = row_rect.right() - right_reserve
        text_width = max(40.0, text_right - text_left)

        name_fm = QFontMetrics(self._name_font)
        path_fm = QFontMetrics(self._path_font)
        line_gap = 2.0
        total_text_h = name_fm.height() + line_gap + path_fm.height()
        text_top = row_rect.center().y() - total_text_h / 2.0

        # 第一行：名称 + 可选的「失效」徽标
        title_avail = text_width
        badge_text = "失效"
        badge_fm = QFontMetrics(self._badge_font)
        badge_w = badge_fm.horizontalAdvance(badge_text) + 12.0
        badge_h = badge_fm.height() + 2.0
        if not exists:
            title_avail = max(30.0, text_width - badge_w - 8.0)

        elided_name = name_fm.elidedText(
            name, Qt.TextElideMode.ElideRight, int(title_avail)
        )
        painter.setFont(self._name_font)
        painter.setPen(tm.text if exists else tm.text_secondary)
        name_rect = QRectF(text_left, text_top, title_avail, name_fm.height())
        painter.drawText(
            name_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_name,
        )

        if not exists:
            actual_name_w = min(title_avail, float(name_fm.horizontalAdvance(elided_name)))
            badge_x = text_left + actual_name_w + 8.0
            badge_y = name_rect.center().y() - badge_h / 2.0
            badge_rect = QRectF(badge_x, badge_y, badge_w, badge_h)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(tm.alpha_of(tm.warning, 20))
            painter.drawRoundedRect(badge_rect, 4.0, 4.0)
            painter.setFont(self._badge_font)
            painter.setPen(tm.warning)
            painter.drawText(
                badge_rect,
                int(Qt.AlignmentFlag.AlignCenter),
                badge_text,
            )

        # 第二行：完整路径（中间省略，保留盘符与末级目录名）
        elided_path = path_fm.elidedText(
            path, Qt.TextElideMode.ElideMiddle, int(text_width)
        )
        painter.setFont(self._path_font)
        painter.setPen(tm.text_secondary if exists else tm.text_hint)
        path_rect = QRectF(
            text_left, text_top + name_fm.height() + line_gap, text_width, path_fm.height()
        )
        painter.drawText(
            path_rect,
            int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter),
            elided_path,
        )

        painter.restore()


class FavoritesListWidget(QListWidget):
    """带悬停渐变反馈与单击跳转的收藏夹列表。"""

    hovered_row_changed = Signal(int)
    rename_key_pressed = Signal(QListWidgetItem)
    delete_key_pressed = Signal(QListWidgetItem)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.setMouseTracking(True)
        self.setUniformItemSizes(True)
        self.setFrameShape(QListWidget.Shape.NoFrame)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollMode(QAbstractItemView.ScrollMode.ScrollPerPixel)
        self.setVerticalScrollBar(StyledScrollBar(self, Qt.Orientation.Vertical))
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.viewport().setMouseTracking(True)
        self.viewport().setAttribute(Qt.WidgetAttribute.WA_Hover, True)

        self._hovered_row = -1
        self._prev_hovered_row = -1
        self._hover_progress = 0.0

        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._hover_anim.setDuration(120)
        self._hover_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self.setItemDelegate(_FavoriteItemDelegate(self))
        self.verticalScrollBar().valueChanged.connect(self._on_scroll_changed)

        self.refresh_theme()

    # ── 动画属性 ───────────────────────────────────────────────────

    def _get_hover_progress(self) -> float:
        return self._hover_progress

    def _set_hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.viewport().update()

    hover_progress = Property(float, _get_hover_progress, _set_hover_progress)

    # ── 公共辅助方法 ───────────────────────────────────────────────

    def hovered_row(self) -> int:
        return self._hovered_row

    def hover_progress_for_row(self, row: int) -> float:
        if row == self._hovered_row:
            return self._hover_progress
        if row == self._prev_hovered_row:
            return max(0.0, 1.0 - self._hover_progress)
        return 0.0

    def refresh_theme(self) -> None:
        register_widget_qss(
            self,
            "QListWidget { background: transparent; border: none; outline: none; }"
            "QListWidget::item { background: transparent; border: none; }",
        )
        self.viewport().update()

    def clear_hover(self) -> None:
        if self._hovered_row == -1:
            return
        self._prev_hovered_row = self._hovered_row
        self._hovered_row = -1
        enabled = is_animation_enabled("card_hover", default=True)
        self._start_hover_anim(0.0 if enabled else 1.0)
        self.hovered_row_changed.emit(-1)

    def sync_indicator_immediately(self) -> None:
        """保留兼容空方法（已移除左侧指示条）。"""
        self.viewport().update()

    # ── 内部动画调度 ───────────────────────────────────────────────

    def _on_scroll_changed(self, _value: int) -> None:
        if self._hovered_row >= 0:
            self.hovered_row_changed.emit(self._hovered_row)

    def _start_hover_anim(self, target: float) -> None:
        if not is_animation_enabled("card_hover", default=True):
            self._hover_anim.stop()
            self._hover_progress = target
            self.viewport().update()
            return
        self._hover_anim.stop()
        self._hover_anim.setStartValue(0.0)
        self._hover_anim.setEndValue(1.0)
        self._hover_anim.start()

    # ── 事件 ───────────────────────────────────────────────────────

    def mouseMoveEvent(self, event) -> None:  # noqa: N802 - Qt API
        idx = self.indexAt(event.position().toPoint())
        new_row = idx.row() if idx.isValid() else -1
        if new_row != self._hovered_row:
            self._prev_hovered_row = self._hovered_row
            self._hovered_row = new_row
            self._start_hover_anim(1.0)
            self.hovered_row_changed.emit(new_row)
        super().mouseMoveEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802 - Qt API
        self.clear_hover()
        super().leaveEvent(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        key = event.key()
        item = self.currentItem()
        if key == Qt.Key.Key_F2 and item is not None:
            self.rename_key_pressed.emit(item)
            event.accept()
            return
        if key == Qt.Key.Key_Delete and item is not None:
            self.delete_key_pressed.emit(item)
            event.accept()
            return
        super().keyPressEvent(event)

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        if self._hovered_row >= 0:
            self.hovered_row_changed.emit(self._hovered_row)


class FavoritesDialogContent(QWidget):
    """收藏夹弹窗主体视图（顶部工具条 + 卡片式三态容器 + 行内操作栏）。"""

    open_requested = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)
    add_current_requested = Signal()

    def __init__(
        self,
        favorites: Optional[List[Dict[str, str]]] = None,
        current_path: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._all_favorites: List[Dict[str, str]] = []
        self._current_path = current_path or ""
        self._can_add_current = False

        register_widget_qss(self, "background: transparent;")

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(12)

        # ── 1. 顶部工具条 ──────────────────────────────────────────
        toolbar = QHBoxLayout()
        toolbar.setContentsMargins(0, 0, 0, 0)
        toolbar.setSpacing(8)

        self._search_edit = StyledLineEdit(size="sm")
        self._search_edit.setPlaceholderText("搜索名称或路径…")
        self._search_edit.setClearButtonEnabled(True)
        # 左侧留出放大镜图标空间
        self._search_edit.setTextMargins(28, 4, 8, 4)
        self._search_icon = _SearchIconOverlay(self._search_edit)
        self._search_edit.installEventFilter(self)
        self._search_edit.textChanged.connect(self._on_search_changed)
        toolbar.addWidget(self._search_edit, stretch=1)

        self._add_current_btn = StyledButton("收藏当前", variant="ghost", size="sm")
        self._add_current_btn.clicked.connect(self.add_current_requested.emit)
        toolbar.addWidget(self._add_current_btn)

        root.addLayout(toolbar)

        # ── 2. 卡片式三态容器 ──────────────────────────────────────
        self._card = _FavoritesCardFrame(self)
        card_layout = QVBoxLayout(self._card)
        card_layout.setContentsMargins(2, 6, 2, 6)
        card_layout.setSpacing(0)

        # 必须先将 QStackedLayout 挂到已绑定父控件的 card_layout 上，且子页带父控件：
        # QStackedLayout.addWidget 加入首项时会立即对首项调用 show()；若此时栈布局与
        # 首项均无父控件，首项会被当作独立顶层窗口短暂弹出再在 addLayout 时销毁，造成闪烁。
        self._stack = QStackedLayout()
        self._stack.setContentsMargins(0, 0, 0, 0)
        card_layout.addLayout(self._stack)

        # 状态 0：收藏夹列表（单击即跳转）
        self._list_widget = FavoritesListWidget(self._card)
        self._list_widget.itemClicked.connect(self._on_item_activated)
        self._list_widget.itemActivated.connect(self._on_item_activated)
        self._list_widget.rename_key_pressed.connect(
            lambda item: self._emit_item_path(item, self.rename_requested)
        )
        self._list_widget.delete_key_pressed.connect(
            lambda item: self._emit_item_path(item, self.delete_requested)
        )
        self._list_widget.hovered_row_changed.connect(self._position_action_bar)
        self._stack.addWidget(self._list_widget)

        # 状态 1：暂无收藏
        self._empty_page = self._build_empty_page(
            icon_name="star",
            title_text="暂无收藏夹",
            desc_text="点击路径栏的 ★ 按钮或下方按钮，快速收藏常用文件夹",
            button_text="收藏当前文件夹",
            on_click=self.add_current_requested.emit,
            parent=self._card,
        )
        self._stack.addWidget(self._empty_page["page"])

        # 状态 2：搜索无结果
        self._no_match_page = self._build_empty_page(
            icon_name="search",
            title_text="未找到匹配的收藏",
            desc_text="试试其他名称或路径关键词",
            button_text="清空搜索",
            on_click=self._search_edit.clear,
            parent=self._card,
        )
        self._stack.addWidget(self._no_match_page["page"])

        root.addWidget(self._card)

        # ── 3. 复用行内操作按钮栏（挂在 viewport 上） ─────────────
        self._action_bar = QWidget(self._list_widget.viewport())
        register_widget_qss(self._action_bar, "background: transparent;")
        action_layout = QHBoxLayout(self._action_bar)
        action_layout.setContentsMargins(0, 0, 0, 0)
        action_layout.setSpacing(4)

        icons_root = Path(icons_dir())
        edit_icon_path = str(icons_root / "edit.svg")
        trash_icon_path = str(icons_root / "trash.svg")

        self._act_rename_btn = StyledButton(
            icon=edit_icon_path, size="sm", variant="ghost"
        )
        self._act_rename_btn.setToolTip("重命名 (F2)")
        self._act_delete_btn = StyledButton(
            icon=trash_icon_path, size="sm", variant="danger"
        )
        self._act_delete_btn.setToolTip("删除 (Delete)")
        self._act_rename_btn.clicked.connect(
            lambda: self._emit_hovered_action(self.rename_requested)
        )
        self._act_delete_btn.clicked.connect(
            lambda: self._emit_hovered_action(self.delete_requested)
        )
        action_layout.addWidget(self._act_rename_btn)
        action_layout.addWidget(self._act_delete_btn)
        self._action_bar.adjustSize()
        self._action_bar.hide()

        # ── 主题订阅 ───────────────────────────────────────────────
        tm.theme_changed.connect(self.refresh_theme)
        tm.colors_updated.connect(self.refresh_theme)

        self.set_favorites(favorites or [], current_path=current_path)

    # ── 对外属性与 API ─────────────────────────────────────────────

    @property
    def list_widget(self) -> FavoritesListWidget:
        return self._list_widget

    @property
    def search_edit(self) -> StyledLineEdit:
        return self._search_edit

    @property
    def current_state(self) -> int:
        """返回当前三态索引：0=列表，1=空收藏，2=无匹配。"""
        return self._stack.currentIndex()

    def set_favorites(
        self,
        favorites: List[Dict[str, str]],
        current_path: Optional[str] = None,
    ) -> None:
        self._all_favorites = [
            {"name": str(f.get("name") or ""), "path": str(f.get("path") or "")}
            for f in favorites
            if f.get("path")
        ]
        if current_path is not None:
            self._current_path = current_path
        self._update_add_button_state()
        self._rebuild_visible_items()

    def update_item_name(self, path: str, new_name: str) -> None:
        for fav in self._all_favorites:
            if fav["path"] == path:
                fav["name"] = new_name
                break
        for i in range(self._list_widget.count()):
            item = self._list_widget.item(i)
            if item and item.data(Qt.ItemDataRole.UserRole) == path:
                item.setData(FAV_NAME_ROLE, new_name)
                item.setText(f"{new_name}  -  {path}")
                break
        self._list_widget.viewport().update()

    def remove_item_by_path(self, path: str) -> None:
        self._all_favorites = [f for f in self._all_favorites if f["path"] != path]
        self._update_add_button_state()
        self._rebuild_visible_items()

    def refresh_theme(self, *_args) -> None:
        self._list_widget.refresh_theme()
        self._card.update()
        self._search_icon.update()
        for page in (self._empty_page, self._no_match_page):
            page["badge"].update()
            register_widget_qss(
                page["title"],
                f"color: {tm.qss_color(tm.text)}; background: transparent;",
            )
            register_widget_qss(
                page["desc"],
                f"color: {tm.qss_color(tm.text_hint)}; background: transparent;",
            )

    # ── 内部构建与刷新 ─────────────────────────────────────────────

    def _build_empty_page(
        self,
        icon_name: str,
        title_text: str,
        desc_text: str,
        button_text: str,
        on_click,
        parent: Optional[QWidget] = None,
    ) -> dict:
        page = QWidget(parent)
        register_widget_qss(page, "background: transparent;")
        layout = QVBoxLayout(page)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(10)
        layout.addStretch()

        badge = _EmptyStateBadge(icon_name)
        layout.addWidget(badge, alignment=Qt.AlignmentFlag.AlignCenter)
        layout.addSpacing(4)

        title = QLabel(title_text)
        title.setFont(_make_ui_font(14, QFont.Weight.DemiBold))
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        register_widget_qss(title, f"color: {tm.qss_color(tm.text)}; background: transparent;")
        layout.addWidget(title)

        desc = QLabel(desc_text)
        desc.setWordWrap(True)
        desc.setFont(_make_ui_font(12, QFont.Weight.Normal))
        desc.setAlignment(Qt.AlignmentFlag.AlignCenter)
        register_widget_qss(desc, f"color: {tm.qss_color(tm.text_hint)}; background: transparent;")
        layout.addWidget(desc)

        layout.addSpacing(6)
        btn = StyledButton(button_text, variant="ghost", size="sm")
        btn.clicked.connect(on_click)
        layout.addWidget(btn, alignment=Qt.AlignmentFlag.AlignCenter)

        layout.addStretch()
        return {"page": page, "badge": badge, "title": title, "desc": desc, "button": btn}

    def _update_add_button_state(self) -> None:
        cp = self._current_path
        already = any(f["path"] == cp for f in self._all_favorites) if cp else False
        if not cp or cp == "All":
            self._can_add_current = False
            tip = "请先进入一个具体文件夹后再收藏"
        elif already:
            self._can_add_current = False
            tip = "当前文件夹已在收藏夹中"
        else:
            self._can_add_current = True
            tip = f"将当前文件夹添加到收藏夹：{cp}"

        self._add_current_btn.setEnabled(self._can_add_current)
        self._add_current_btn.setToolTip(tip)
        self._empty_page["button"].setEnabled(self._can_add_current)
        self._empty_page["button"].setToolTip(tip)

    def _on_search_changed(self, _text: str) -> None:
        self._rebuild_visible_items()

    def _rebuild_visible_items(self) -> None:
        query = self._search_edit.text().strip().lower()
        total = len(self._all_favorites)
        filtered = (
            [
                f
                for f in self._all_favorites
                if query in f["name"].lower() or query in f["path"].lower()
            ]
            if query
            else list(self._all_favorites)
        )

        self._action_bar.hide()
        self._list_widget.clear_hover()
        self._list_widget.clear()

        for fav in filtered:
            path = fav["path"]
            name = fav["name"] or os.path.basename(path.rstrip("\\/")) or path
            exists = os.path.isdir(path)
            item = QListWidgetItem(f"{name}  -  {path}")
            item.setData(Qt.ItemDataRole.UserRole, path)
            item.setData(FAV_NAME_ROLE, name)
            item.setData(FAV_EXISTS_ROLE, exists)
            item.setToolTip(path if exists else f"{path}\n（路径不存在或已被移动）")
            item.setSizeHint(QSize(0, ROW_HEIGHT))
            self._list_widget.addItem(item)

        if total == 0:
            self._stack.setCurrentIndex(1)
        elif not filtered:
            self._stack.setCurrentIndex(2)
        else:
            self._stack.setCurrentIndex(0)

    def _position_action_bar(self, row: int) -> None:
        if row < 0 or row >= self._list_widget.count():
            self._action_bar.hide()
            return
        item = self._list_widget.item(row)
        if item is None:
            self._action_bar.hide()
            return
        rect = self._list_widget.visualItemRect(item)
        if rect.isEmpty():
            self._action_bar.hide()
            return
        bar_w = self._action_bar.width()
        bar_h = self._action_bar.height()
        x = rect.right() - ROW_MARGIN_H - 10 - bar_w
        y = rect.center().y() - bar_h // 2
        self._action_bar.move(QPoint(max(0, x), max(0, y)))
        self._action_bar.show()
        self._action_bar.raise_()

    def _on_item_activated(self, item: QListWidgetItem) -> None:
        self._emit_item_path(item, self.open_requested)

    def _emit_hovered_action(self, signal) -> None:
        row = self._list_widget.hovered_row()
        if row < 0:
            row = self._list_widget.currentRow()
        item = self._list_widget.item(row)
        if item is not None:
            self._emit_item_path(item, signal)

    @staticmethod
    def _emit_item_path(item: Optional[QListWidgetItem], signal) -> None:
        if item is None:
            return
        path = item.data(Qt.ItemDataRole.UserRole)
        if path:
            signal.emit(str(path))

    # ── 事件过滤（同步搜索图标位置） ───────────────────────────────

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if obj is self._search_edit and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            y = (self._search_edit.height() - self._search_icon.height()) // 2
            self._search_icon.move(7, max(0, y))
        return super().eventFilter(obj, event)
