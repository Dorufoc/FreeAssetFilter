# -*- coding: utf-8 -*-
"""收藏夹弹窗 WinUI 3 视图组件单元测试。"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QListWidget

_UI_ROOT = str(Path(__file__).resolve().parents[3] / "src" / "sopeek" / "ui")
if _UI_ROOT not in sys.path:
    sys.path.insert(0, _UI_ROOT)

from components.favorites_dialog_view import (  # noqa: E402
    FAV_EXISTS_ROLE,
    FAV_NAME_ROLE,
    FavoritesDialogContent,
)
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


def test_populate_and_exists_role(qapp, tmp_path: Path):
    """正常目录与失效目录的 FAV_EXISTS_ROLE / FAV_NAME_ROLE 标记正确。"""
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
    assert isinstance(view.list_widget, QListWidget)
    assert view.list_widget.count() == 2
    # 当前路径已在收藏夹中，添加按钮禁用
    assert not view._add_current_btn.isEnabled()

    item0 = view.list_widget.item(0)
    item1 = view.list_widget.item(1)
    assert item0.data(FAV_NAME_ROLE) == "素材库"
    assert item0.data(FAV_EXISTS_ROLE) is True
    assert item1.data(FAV_NAME_ROLE) == "旧目录"
    assert item1.data(FAV_EXISTS_ROLE) is False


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
    """原地重命名和删除应更新列表、计数，删空后切回空状态。"""
    del qapp
    p1 = str(tmp_path / "a")
    os.makedirs(p1, exist_ok=True)
    view = FavoritesDialogContent(
        favorites=[{"name": "A", "path": p1}],
        current_path=p1,
    )
    assert view.current_state == 0

    view.update_item_name(p1, "A-新名称")
    item = view.list_widget.item(0)
    assert item.data(FAV_NAME_ROLE) == "A-新名称"
    assert item.data(Qt.ItemDataRole.UserRole) == p1

    view.remove_item_by_path(p1)
    assert view.current_state == 1
    assert view.list_widget.count() == 0
    # 删除当前目录后应重新允许收藏
    assert view._add_current_btn.isEnabled()


def test_signals_and_theme_refresh(qapp, tmp_path: Path):
    """操作信号正确发射，主题切换刷新无异常。"""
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

    item = view.list_widget.item(0)
    view.list_widget.itemClicked.emit(item)
    view.list_widget.itemActivated.emit(item)
    view.list_widget.rename_key_pressed.emit(item)
    view.list_widget.delete_key_pressed.emit(item)
    view._add_current_btn.click()

    assert events == [
        ("open", str(d1)),
        ("open", str(d1)),
        ("rename", str(d1)),
        ("delete", str(d1)),
        ("add", ""),
    ]

    # 主题刷新无异常且正常触发重绘
    view.refresh_theme()
    tm.theme_changed.emit("light" if tm.is_dark_theme() else "dark")
    # 恢复避免影响其他测试
    tm.theme_changed.emit("dark" if tm.is_dark_theme() else "light")


def test_hover_animation_call_signature(qapp, tmp_path: Path):
    """触发悬停动画与离开清理不应因 is_animation_enabled 签名抛错。"""
    del qapp
    d1 = tmp_path / "hover_dir"
    d1.mkdir()
    view = FavoritesDialogContent(
        favorites=[{"name": "悬停测试", "path": str(d1)}],
        current_path=str(tmp_path),
    )
    lw = view.list_widget
    lw._hovered_row = 0
    lw.clear_hover()
    assert lw.hovered_row() == -1
    lw._start_hover_anim(1.0)


def test_action_bar_uses_styled_button_svgs(qapp, tmp_path: Path):
    """右侧 hover 操作栏仅保留编辑/删除两个 StyledButton，并使用 icons 目录 SVG。"""
    del qapp
    from components.styled_button import StyledButton

    d1 = tmp_path / "svg_dir"
    d1.mkdir()
    view = FavoritesDialogContent(
        favorites=[{"name": "SVG测试", "path": str(d1)}],
        current_path=str(tmp_path),
    )
    assert not hasattr(view, "_act_open_btn")
    assert isinstance(view._act_rename_btn, StyledButton)
    assert isinstance(view._act_delete_btn, StyledButton)
    assert view._act_rename_btn._svg_icon_path.endswith("edit.svg")
    assert view._act_delete_btn._svg_icon_path.endswith("trash.svg")


def test_construction_emits_no_toplevel_window_flash(qapp, tmp_path: Path):
    """构造 FavoritesDialogContent 时不得有子控件以顶层窗口身份短暂弹出。

    回归保护：过去 ``QStackedLayout()`` 在挂载到父布局前调用 ``addWidget``，
    会触发首项 ``FavoritesListWidget`` 在无父控件状态下执行 ``show()``，
    导致打开收藏夹弹窗前桌面闪烁一个 256×192 的原生小窗口。
    """
    from PySide6.QtCore import QEvent, QObject
    from PySide6.QtWidgets import QWidget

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



