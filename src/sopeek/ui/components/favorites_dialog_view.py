# -*- coding: utf-8 -*-
"""文件选择器收藏夹弹窗内部视图（WinUI 3 / Windows 11 风格）。

提供可独立复用与测试的收藏夹弹窗内容组件：
- ``FavoritesListWidget``：继承 :class:`StyledScrollArea`，启用
  ``StyledScrollArea.apply_to`` 丝滑滚动与边界弹性橡皮筋效果，内部以垂直布局
  承载真实的 :class:`StyledInfoCard` 文件卡片控件（与文件储存池一致）。
- ``FavoritesDialogContent``：顶部搜索/收藏当前工具条 + 卡片式三态容器
  （卡片列表 / 暂无收藏 / 搜索无匹配）+ 卡片内置悬停操作栏（编辑 / 删除）。

所有颜色均实时取自 :mod:`theme` 的 ``tm`` 令牌，绝不使用丢失 alpha 的 ``.name()``
处理半透明色值；所有动画均受 :func:`is_animation_enabled` 守卫。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable, Dict, List, Optional

from PySide6.QtCore import QEvent, QPoint, QRectF, Qt, Signal
from PySide6.QtGui import (
    QCursor,
    QFont,
    QKeyEvent,
    QPainter,
    QPaintEvent,
    QPixmap,
)
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
)

from components.file_card_delegate import LIST_CONFIG
from components.icon_utils import render_icon
from components.styled_button import StyledButton
from components.styled_info_card import StyledInfoCard
from components.styled_lineedit import StyledLineEdit
from components.styled_scroll_area import StyledScrollArea, StyledScrollBar
from sopeek._paths import icons_dir
from sopeek.services.file_icon_manager import FileIconManager
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from theme import tm


# ── 自定义数据角色（保留供外部/测试引用） ───────────────────────────────────
FAV_NAME_ROLE = int(Qt.ItemDataRole.UserRole) + 1
FAV_EXISTS_ROLE = int(Qt.ItemDataRole.UserRole) + 2

# ── 布局度量常量（对齐 file_card_delegate.LIST_CONFIG） ─────────────────────
ICON_SIZE = 32
CARD_RADIUS = 8
CARD_HEIGHT = 320
CARD_SPACING = 6

# 收藏夹复用 StyledInfoCard 时的尺寸覆写（基准对齐 file_card_delegate.LIST_CONFIG）
FAVORITE_CARD_OVERRIDES: Dict[str, int] = {
    "padding": int(LIST_CONFIG["padding"]),
    "gap": int(LIST_CONFIG["gap"]),
    "radius": int(LIST_CONFIG["radius"]),
    "media_size": 36,
    "icon_size": 24,
    "title_size": int(LIST_CONFIG["title_size"]),
    "title_weight": int(LIST_CONFIG["title_weight"]),
    "subtitle_size": int(LIST_CONFIG["subtitle_size"]),
    "subtitle_weight": int(LIST_CONFIG["subtitle_weight"]),
    "desc_size": int(LIST_CONFIG["desc_size"]),
    "desc_weight": int(LIST_CONFIG["desc_weight"]),
}


def _make_ui_font(pixel_size: int, weight: QFont.Weight = QFont.Weight.Normal) -> QFont:
    """按像素字号创建项目统一 UI 字体。"""
    font = QFont("Microsoft YaHei UI")
    font.setPixelSize(pixel_size)
    font.setWeight(weight)
    return font


def _build_missing_icon_pixmap(icon_size: int, dpr: float = 1.0) -> QPixmap:
    """渲染失效目录的警示图标像素图（带柔和 warning 圆角底）。"""
    safe_dpr = max(1.0, float(dpr))
    phys = max(1, int(round(icon_size * safe_dpr)))
    pm = QPixmap(phys, phys)
    pm.setDevicePixelRatio(safe_dpr)
    pm.fill(Qt.GlobalColor.transparent)

    painter = QPainter(pm)
    try:
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(0.0, 0.0, float(icon_size), float(icon_size))
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(tm.alpha_of(tm.warning, 22))
        painter.drawRoundedRect(rect, 8.0, 8.0)
        inset = max(4.0, icon_size * 0.22)
        render_icon(painter, "warning", rect.adjusted(inset, inset, -inset, -inset), tm.warning)
    finally:
        painter.end()
    return pm


def _resolve_favorite_pixmap(path: str, name: str, exists: bool, dpr: float) -> Optional[QPixmap]:
    """解析收藏夹卡片媒体图标：有效目录复用 ``FileIconManager``，失效目录用警示图标。"""
    if not exists:
        return _build_missing_icon_pixmap(ICON_SIZE, dpr=dpr)
    pm = FileIconManager().get_icon_pixmap(
        {"path": path, "name": name, "is_dir": True, "suffix": ""},
        icon_size=ICON_SIZE,
        dpr=dpr,
    )
    if pm is not None and not pm.isNull():
        return pm
    return None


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


class FavoritesListWidget(StyledScrollArea):
    """基于 ``StyledScrollArea`` 与 ``StyledInfoCard`` 的丝滑滚动收藏夹卡片列表。"""

    open_requested = Signal(str)
    rename_requested = Signal(str)
    delete_requested = Signal(str)
    context_menu_requested = Signal(str, QPoint)

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.setWidgetResizable(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        # 隐藏 QScrollArea 自带滚动条（避免切分 viewport 宽度导致右边距变宽），
        # 改用独立的浮动 StyledScrollBar 覆盖在滚动区域最顶层。
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._container = QWidget(self)
        self._container_layout = QVBoxLayout(self._container)
        self._container_layout.setContentsMargins(6, 2, 6, 2)
        self._container_layout.setSpacing(CARD_SPACING)
        self._container_layout.addStretch()
        self.setWidget(self._container)

        # 浮动覆盖层滚动条：直接挂在 FavoritesListWidget 上并置顶，不占用卡片布局宽度。
        self._overlay_scrollbar = StyledScrollBar(self, Qt.Orientation.Vertical)
        self._overlay_scrollbar.setFixedWidth(8)
        self._overlay_scrollbar.raise_()

        area_vbar = self.verticalScrollBar()
        self._overlay_scrollbar.setRange(area_vbar.minimum(), area_vbar.maximum())
        self._overlay_scrollbar.setSingleStep(area_vbar.singleStep())
        self._overlay_scrollbar.setPageStep(area_vbar.pageStep())
        area_vbar.rangeChanged.connect(self._sync_overlay_scrollbar_range)
        area_vbar.valueChanged.connect(self._overlay_scrollbar.setValue)
        self._overlay_scrollbar.valueChanged.connect(area_vbar.setValue)

        self._cards: List[StyledInfoCard] = []
        self._entries: List[Dict[str, object]] = []
        self._cards_by_path: Dict[str, StyledInfoCard] = {}
        self._current_index: int = -1

        icons_root = Path(icons_dir())
        self._edit_icon_path = str(icons_root / "edit.svg")
        self._trash_icon_path = str(icons_root / "trash.svg")

        # 立即安装丝滑滚动过滤器与边界弹性橡皮筋效果，并绑定浮动滚动条同步压缩动画。
        StyledScrollArea.apply_to(
            self,
            enable_mouse_drag=False,
            profile=StyledScrollArea.DEFAULT_PROFILE,
            vertical_scrollbar=self._overlay_scrollbar,
        )
        self._scroller_initialized = True

        self.refresh_theme()
        self._position_overlay_scrollbar()

    # ── 浮动滚动条同步 ──────────────────────────────────────────────

    @property
    def overlay_scrollbar(self) -> StyledScrollBar:
        """返回覆盖在滚动区域顶层的浮动垂直滚动条。"""
        return self._overlay_scrollbar

    def _sync_overlay_scrollbar_range(self, min_val: int, max_val: int) -> None:
        area_vbar = self.verticalScrollBar()
        self._overlay_scrollbar.setRange(min_val, max_val)
        self._overlay_scrollbar.setSingleStep(area_vbar.singleStep())
        self._overlay_scrollbar.setPageStep(area_vbar.pageStep())
        self._overlay_scrollbar.setVisible(max_val > min_val)
        self._position_overlay_scrollbar()

    def _position_overlay_scrollbar(self) -> None:
        scrollbar_w = self._overlay_scrollbar.width()
        scrollbar_pad = 2
        x = max(0, self.width() - scrollbar_w)
        y = scrollbar_pad
        h = max(0, self.height() - 2 * scrollbar_pad)
        self._overlay_scrollbar.setGeometry(x, y, scrollbar_w, h)
        self._overlay_scrollbar.raise_()

    def resizeEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().resizeEvent(event)
        self._position_overlay_scrollbar()

    def showEvent(self, event) -> None:  # noqa: N802 - Qt API
        super().showEvent(event)
        self._position_overlay_scrollbar()

    # ── 公共属性与查询 ──────────────────────────────────────────────

    @property
    def cards(self) -> List[StyledInfoCard]:
        """返回当前展示的收藏夹卡片控件列表。"""
        return list(self._cards)

    def count(self) -> int:
        """返回当前展示的收藏夹条目数量。"""
        return len(self._cards)

    def card_at(self, index: int) -> Optional[StyledInfoCard]:
        """按索引返回卡片控件；越界返回 ``None``。"""
        if 0 <= index < len(self._cards):
            return self._cards[index]
        return None

    def card_for_path(self, path: str) -> Optional[StyledInfoCard]:
        """按路径返回卡片控件；不存在返回 ``None``。"""
        return self._cards_by_path.get(path)

    def entry_at(self, index: int) -> Optional[Dict[str, object]]:
        """按索引返回条目元数据字典（含 ``name`` / ``path`` / ``exists``）。"""
        if 0 <= index < len(self._entries):
            return self._entries[index]
        return None

    def current_row(self) -> int:
        """返回当前键盘焦点所在行索引，无焦点返回 ``-1``。"""
        return self._current_index

    def set_current_row(self, index: int) -> None:
        """设置当前键盘焦点行并更新卡片焦点高亮。"""
        if not self._cards:
            self._current_index = -1
            return
        clamped = max(0, min(index, len(self._cards) - 1))
        if clamped == self._current_index:
            return
        if 0 <= self._current_index < len(self._cards):
            self._cards[self._current_index].set_keyboard_focused(False)
        self._current_index = clamped
        card = self._cards[clamped]
        card.set_keyboard_focused(True)
        self.ensureWidgetVisible(card, 0, CARD_SPACING)

    def clear_cards(self) -> None:
        """清空所有收藏夹卡片控件并重置键盘焦点索引。"""
        for card in self._cards:
            self._container_layout.removeWidget(card)
            card.deleteLater()
        self._cards.clear()
        self._entries.clear()
        self._cards_by_path.clear()
        self._current_index = -1

    def set_entries(self, entries: List[Dict[str, object]]) -> None:
        """按条目列表重建所有 ``StyledInfoCard`` 卡片。"""
        self.clear_cards()
        dpr = float(self.devicePixelRatioF() or 1.0)
        for idx, entry in enumerate(entries):
            path = str(entry.get("path") or "")
            name = str(entry.get("name") or "") or os.path.basename(path.rstrip("\\/")) or path
            exists = bool(entry.get("exists", os.path.isdir(path)))
            subtitle = path if exists else f"路径不存在  ·  {path}"

            card = StyledInfoCard(
                layout_mode="horizontal",
                title=name,
                subtitle=subtitle,
                overlay_enabled=True,
                show_border=False,
                size_overrides=FAVORITE_CARD_OVERRIDES,
                parent=self._container,
            )
            card.set_file_path(path)
            card.setCursor(Qt.CursorShape.PointingHandCursor)

            pm = _resolve_favorite_pixmap(path, name, exists, dpr)
            if pm is not None:
                card.set_media_pixmap(pm)
            else:
                card.set_media_icon("📁" if exists else "⚠")

            card.add_action(
                "",
                icon=self._edit_icon_path,
                variant="ghost",
                size="sm",
                callback=lambda fp=path: self.rename_requested.emit(fp),
                tooltip="重命名 (F2)",
            )
            card.add_action(
                "",
                icon=self._trash_icon_path,
                variant="danger",
                size="sm",
                callback=lambda fp=path: self.delete_requested.emit(fp),
                tooltip="删除 (Delete)",
            )
            card.clicked.connect(self.open_requested.emit)
            card.right_clicked.connect(
                lambda fp=path: self.context_menu_requested.emit(fp, QCursor.pos())
            )

            self._container_layout.insertWidget(idx, card)
            self._cards.append(card)
            self._entries.append({"name": name, "path": path, "exists": exists})
            self._cards_by_path[path] = card

    def update_card_name(self, path: str, new_name: str) -> None:
        """原地更新指定路径卡片的标题。"""
        for entry in self._entries:
            if entry.get("path") == path:
                entry["name"] = new_name
                break
        card = self._cards_by_path.get(path)
        if card is not None:
            card.set_title(new_name)

    def refresh_theme(self) -> None:
        """刷新滚动区域背景与卡片图标主题配色。"""
        transparent_qss = "background: transparent; border: none;"
        register_widget_qss(self, transparent_qss)
        register_widget_qss(self.viewport(), transparent_qss)
        register_widget_qss(self._container, transparent_qss)

        dpr = float(self.devicePixelRatioF() or 1.0)
        for card, entry in zip(self._cards, self._entries):
            path = str(entry.get("path") or "")
            name = str(entry.get("name") or "")
            exists = bool(entry.get("exists", True))
            pm = _resolve_favorite_pixmap(path, name, exists, dpr)
            if pm is not None:
                card.set_media_pixmap(pm)
            card.update()

    def sync_indicator_immediately(self) -> None:
        """保留兼容空方法（刷新视口绘制）。"""
        self.viewport().update()

    # ── 键盘导航与快捷操作 ──────────────────────────────────────────

    def keyPressEvent(self, event: QKeyEvent) -> None:  # noqa: N802 - Qt API
        key = event.key()
        if not self._cards:
            super().keyPressEvent(event)
            return

        if key == Qt.Key.Key_Down:
            target = 0 if self._current_index < 0 else self._current_index + 1
            self.set_current_row(target)
            event.accept()
            return
        if key == Qt.Key.Key_Up:
            target = 0 if self._current_index < 0 else self._current_index - 1
            self.set_current_row(target)
            event.accept()
            return

        if 0 <= self._current_index < len(self._entries):
            path = str(self._entries[self._current_index].get("path") or "")
            if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
                self.open_requested.emit(path)
                event.accept()
                return
            if key == Qt.Key.Key_F2:
                self.rename_requested.emit(path)
                event.accept()
                return
            if key == Qt.Key.Key_Delete:
                self.delete_requested.emit(path)
                event.accept()
                return

        super().keyPressEvent(event)


class FavoritesDialogContent(QWidget):
    """收藏夹弹窗主体视图（顶部工具条 + 卡片式三态容器 + 丝滑滚动卡片列表）。"""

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

        # 状态 0：丝滑滚动的 StyledInfoCard 卡片列表
        self._list_widget = FavoritesListWidget(self._card)
        self._list_widget.open_requested.connect(self.open_requested.emit)
        self._list_widget.rename_requested.connect(self.rename_requested.emit)
        self._list_widget.delete_requested.connect(self.delete_requested.emit)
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

        # ── 主题订阅 ───────────────────────────────────────────────
        tm.theme_changed.connect(self.refresh_theme)
        tm.colors_updated.connect(self.refresh_theme)

        self.set_favorites(favorites or [], current_path=current_path)

    # ── 对外属性与 API ─────────────────────────────────────────────

    @property
    def list_widget(self) -> FavoritesListWidget:
        """返回收藏夹丝滑滚动卡片列表容器。"""
        return self._list_widget

    @property
    def search_edit(self) -> StyledLineEdit:
        """返回顶部搜索输入框。"""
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
        """替换收藏夹数据并刷新可见卡片。"""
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
        """原地更新指定路径收藏项的名称。"""
        for fav in self._all_favorites:
            if fav["path"] == path:
                fav["name"] = new_name
                break
        self._list_widget.update_card_name(path, new_name)

    def remove_item_by_path(self, path: str) -> None:
        """按路径移除收藏项并刷新视图状态。"""
        self._all_favorites = [f for f in self._all_favorites if f["path"] != path]
        self._update_add_button_state()
        self._rebuild_visible_items()

    def refresh_theme(self, *_args) -> None:
        """响应主题或强调色变化刷新全部子控件。"""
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
        on_click: Callable[[], None],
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

        entries: List[Dict[str, object]] = []
        for fav in filtered:
            path = fav["path"]
            name = fav["name"] or os.path.basename(path.rstrip("\\/")) or path
            exists = os.path.isdir(path)
            entries.append({"name": name, "path": path, "exists": exists})

        self._list_widget.set_entries(entries)

        if total == 0:
            self._stack.setCurrentIndex(1)
        elif not filtered:
            self._stack.setCurrentIndex(2)
        else:
            self._stack.setCurrentIndex(0)

    # ── 事件过滤（同步搜索图标位置） ───────────────────────────────

    def eventFilter(self, obj, event: QEvent) -> bool:  # noqa: N802 - Qt API
        if obj is self._search_edit and event.type() in (
            QEvent.Type.Resize,
            QEvent.Type.Show,
        ):
            y = (self._search_edit.height() - self._search_icon.height()) // 2
            self._search_icon.move(7, max(0, y))
        return super().eventFilter(obj, event)
