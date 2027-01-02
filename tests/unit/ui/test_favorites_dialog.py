# -*- coding: utf-8 -*-
"""收藏夹弹窗 WinUI 3 视图组件单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import QEvent, QObject, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QWidget

_UI_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "sopeek" / "ui")
if _UI_ROOT not in sys.path:
    sys.path.insert(0, _UI_ROOT)

from components.favorites_dialog_view import (  # noqa: E402
    FavoritesDialogContent,
    FavoritesListWidget,
)
from components.styled_button import StyledButton  # noqa: E402
from components.styled_info_card import StyledInfoCard  # noqa: E402
from components.styled_scroll_area import StyledScrollArea, StyledScrollBar  # noqa: E402
from theme import tm  # noqa: E402


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_empty_state_and_add_button_state(qapp, tmp_path: Path):
    """空收藏夹显示空状态视图，并按 current_path 正确启用/禁用添加按钮。"""
    del qapp
    view = FavoritesDialogContent(favorites=[], current_path="All")
    assert view.current_state == 1
    assert not view._add_current_btn.isEnabled()

    view.set_favorites([], current_path=str(tmp_path))
    assert view.current_state == 1
    assert view._add_current_btn.isEnabled()


def test_list_uses_styled_scroll_area_and_smooth_scroll(qapp, tmp_path: Path):
    """收藏夹列表必须继承 StyledScrollArea、启用顶层浮动 StyledScrollBar 并安装丝滑滚动过滤器。"""
    del qapp
    d1 = tmp_path / "scroll_dir"
    d1.mkdir()
    view = FavoritesDialogContent(
        favorites=[{"name": "滚动测试", "path": str(d1)}],
        current_path=str(tmp_path),
    )
    lw = view.list_widget
    assert isinstance(lw, FavoritesListWidget)
    assert isinstance(lw, StyledScrollArea)
    assert lw.verticalScrollBarPolicy() == Qt.ScrollBarPolicy.ScrollBarAlwaysOff
    assert isinstance(lw.overlay_scrollbar, StyledScrollBar)
    assert lw.overlay_scrollbar.parentWidget() is lw
    margins = lw._container_layout.contentsMargins()
    assert margins.left() == margins.right()
    assert getattr(lw.viewport(), "_smooth_wheel_filter", None) is not None


def test_populate_reuses_styled_info_card_and_exists_flag(qapp, tmp_path: Path):
    """收藏夹条目复用 StyledInfoCard，并正确标记正常/失效目录。"""
    del qapp
    valid_dir = tmp_path / "assets"
    valid_dir.mkdir()
    missing_dir = tmp_path / "missing_folder"

    view = FavoritesDialogContent(
        favorites=[
            {"name": "素材库", "path": str(valid_dir)},
            {"name": "旧目录", "path": str(missing_dir)},
        ],
        current_path=str(valid_dir),
    )

    assert view.current_state == 0
    assert view.list_widget.count() == 2
    # 当前路径已在收藏夹中，添加按钮禁用
    assert not view._add_current_btn.isEnabled()

    card0 = view.list_widget.card_at(0)
    card1 = view.list_widget.card_at(1)
    assert isinstance(card0, StyledInfoCard)
    assert isinstance(card1, StyledInfoCard)
    assert card0._show_border is False
    assert card1._show_border is False
    assert card0._title == "素材库"
    assert card0._subtitle == str(valid_dir)
    assert card1._title == "旧目录"
    assert "路径不存在" in card1._subtitle
    assert view.list_widget.entry_at(0)["exists"] is True
    assert view.list_widget.entry_at(1)["exists"] is False


def test_card_actions_use_styled_button_svgs(qapp, tmp_path: Path):
    """每张收藏夹卡片通过 add_action 复用 edit.svg / trash.svg 操作按钮。"""
    del qapp
    d1 = tmp_path / "svg_dir"
    d1.mkdir()
    view = FavoritesDialogContent(
        favorites=[{"name": "SVG测试", "path": str(d1)}],
        current_path=str(tmp_path),
    )
    card = view.list_widget.card_at(0)
    assert card is not None
    assert len(card._actions) == 2
    assert card._actions[0][1].endswith("edit.svg")
    assert card._actions[1][1].endswith("trash.svg")
    assert card._actions[0][2] == "ghost"
    assert card._actions[1][2] == "danger"
    overlay_btns = card._overlay_widget.findChildren(StyledButton)
    assert len(overlay_btns) == 2


def test_search_filter_and_no_match_state(qapp, tmp_path: Path):
    """搜索框支持按名称/路径大小写不敏感过滤，并在无匹配时切换状态。"""
    del qapp
    d1 = tmp_path / "Images"
    d2 = tmp_path / "Videos"
    d1.mkdir()
    d2.mkdir()

    view = FavoritesDialogContent(
        favorites=[
            {"name": "图片素材", "path": str(d1)},
            {"name": "视频剪辑", "path": str(d2)},
        ],
        current_path=str(tmp_path),
    )

    view.search_edit.setText("images")
    assert view.current_state == 0
    assert view.list_widget.count() == 1

    view.search_edit.setText("不存在的关键词")
    assert view.current_state == 2
    assert view.list_widget.count() == 0

    view.search_edit.clear()
    assert view.current_state == 0
    assert view.list_widget.count() == 2


def test_update_name_and_remove_item(qapp, tmp_path: Path):
    """原地重命名和删除应更新卡片、计数，删空后切回空状态。"""
    del qapp
    p1 = str(tmp_path / "a")
    os.makedirs(p1, exist_ok=True)
    view = FavoritesDialogContent(
        favorites=[{"name": "A", "path": p1}],
        current_path=p1,
    )
    assert view.current_state == 0

    view.update_item_name(p1, "A-新名称")
    card = view.list_widget.card_at(0)
    assert card is not None
    assert card._title == "A-新名称"
    assert card._file_path == p1

    view.remove_item_by_path(p1)
    assert view.current_state == 1
    assert view.list_widget.count() == 0
    # 删除当前目录后应重新允许收藏
    assert view._add_current_btn.isEnabled()


def test_signals_keyboard_and_theme_refresh(qapp, tmp_path: Path):
    """卡片点击、操作回调、键盘快捷操作与主题切换刷新均正常。"""
    del qapp
    d1 = tmp_path / "docs"
    d1.mkdir()
    view = FavoritesDialogContent(
        favorites=[{"name": "文档", "path": str(d1)}],
        current_path=str(tmp_path),
    )

    events = []
    view.open_requested.connect(lambda p: events.append(("open", p)))
    view.rename_requested.connect(lambda p: events.append(("rename", p)))
    view.delete_requested.connect(lambda p: events.append(("delete", p)))
    view.add_current_requested.connect(lambda: events.append(("add", "")))

    card = view.list_widget.card_at(0)
    assert card is not None
    card.clicked.emit(str(d1))
    card._actions[0][4]()
    card._actions[1][4]()

    view.list_widget.set_current_row(0)
    view.list_widget.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_F2, Qt.KeyboardModifier.NoModifier)
    )
    view.list_widget.keyPressEvent(
        QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Delete, Qt.KeyboardModifier.NoModifier)
    )
    view._add_current_btn.click()

    assert events == [
        ("open", str(d1)),
        ("rename", str(d1)),
        ("delete", str(d1)),
        ("rename", str(d1)),
        ("delete", str(d1)),
        ("add", ""),
    ]

    # 主题刷新无异常且正常触发重绘
    view.refresh_theme()
    tm.theme_changed.emit("light" if tm.is_dark_theme() else "dark")
    # 恢复避免影响其他测试
    tm.theme_changed.emit("dark" if tm.is_dark_theme() else "light")


def test_construction_emits_no_toplevel_window_flash(qapp, tmp_path: Path):
    """构造 FavoritesDialogContent 时不得有子控件以顶层窗口身份短暂弹出。"""
    flashed_windows: list[tuple[str, str]] = []

    class _TopLevelWatcher(QObject):
        def eventFilter(self, obj, event):
            ev_type = event.type()
            if ev_type in (
                QEvent.Type.Show,
                QEvent.Type.PlatformSurface,
                QEvent.Type.WinIdChange,
            ):
                if isinstance(obj, QWidget) and obj.isWindow():
                    flashed_windows.append((ev_type.name, type(obj).__name__))
            return False

    watcher = _TopLevelWatcher()
    qapp.installEventFilter(watcher)
    try:
        d1 = tmp_path / "fav_dir"
        d1.mkdir()
        view_non_empty = FavoritesDialogContent(
            favorites=[{"name": "目录", "path": str(d1)}],
            current_path=str(tmp_path),
        )
        view_empty = FavoritesDialogContent(favorites=[], current_path="All")
    finally:
        qapp.removeEventFilter(watcher)

    assert flashed_windows == []
    assert not view_non_empty.list_widget.isWindow()
    assert view_non_empty.list_widget.parentWidget() is view_non_empty._card
    assert not view_empty.list_widget.isWindow()
    assert view_empty.list_widget.parentWidget() is view_empty._card
