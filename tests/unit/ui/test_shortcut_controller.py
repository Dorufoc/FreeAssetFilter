"""全局快捷键控制器：工作区焦点、Tab 闭环、输入态保护与按钮触发。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any, Iterator

import pytest
from PySide6.QtCore import QRect, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QLabel,
    QLineEdit,
    QListView,
    QPushButton,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)


class _FakeSelector:
    def __init__(self, file_list: QListView, path_input: QLineEdit) -> None:
        self._file_list = file_list
        self._path_input = path_input
        self.nav_calls: list[int] = []

    def focus_file_list(self) -> None:
        self._file_list.setFocus(Qt.FocusReason.ShortcutFocusReason)

    def handle_nav_key_press(self, key: int) -> bool:
        self.nav_calls.append(key)
        return True

    def handle_nav_key_release(self, key: int) -> bool:
        return True


class _FakeMedia:
    def __init__(self) -> None:
        self.toggles = 0

    def toggle_play_pause(self) -> bool:
        self.toggles += 1
        return True


class _FakePreviewer:
    def __init__(self, content: QLabel, media: _FakeMedia) -> None:
        self._content = content
        self._current_preview_widget = media

    def focus_active_previewer(self) -> bool:
        self._content.setFocus(Qt.FocusReason.ShortcutFocusReason)
        return True


class _Host(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._settings_calls = 0
        self._theme_calls = 0
        self._current_preview_path = ""
        self._on_preview_cancelled_args: list[bool] = []
        self._media = _FakeMedia()
        self._layout = QVBoxLayout(self)
        self.zones: dict[str, QFrame] = {}
        for name in ("selector", "preview", "pool", "info"):
            frame = QFrame(self)
            frame.setLayout(QVBoxLayout())
            self.zones[name] = frame
            self._layout.addWidget(frame)
        self._main_layout = SimpleNamespace(zones=self.zones)

        self._file_list = QListView(self.zones["selector"])
        self._file_list.setMinimumHeight(80)
        self._path_input = QLineEdit(self.zones["selector"])
        self._selector_button = QPushButton("顶栏按钮", self.zones["selector"])
        self._selector_button.setMinimumWidth(80)
        self.zones["selector"].layout().addWidget(self._path_input)
        self.zones["selector"].layout().addWidget(self._file_list)
        self.zones["selector"].layout().addWidget(self._selector_button)
        self._file_selector = _FakeSelector(self._file_list, self._path_input)

        self._preview_content = QLabel("预览内容", self.zones["preview"])
        self._preview_content.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._preview_content.setMinimumHeight(60)
        self.zones["preview"].layout().addWidget(self._preview_content)
        self._previewer = _FakePreviewer(self._preview_content, self._media)

        self._pool_button = QPushButton("储存池按钮", self.zones["pool"])
        self.zones["pool"].layout().addWidget(self._pool_button)
        self._file_pool = None
        self._info_panel = None

    def _shortcut_open_settings(self) -> None:
        self._settings_calls += 1

    def _on_theme_toggle(self) -> None:
        self._theme_calls += 1

    def _on_preview_cancelled(self, *, restore_focus: bool = True) -> None:
        self._on_preview_cancelled_args.append(restore_focus)


@pytest.fixture
def host(qapp: Any) -> Iterator[_Host]:
    from sopeek.ui.shortcut_controller import ShortcutController

    widget = _Host()
    controller = ShortcutController(widget)
    controller.install()
    widget.resize(700, 500)
    widget.show()
    widget.activateWindow()
    qapp.processEvents()
    widget._test_controller = controller
    try:
        yield widget
    finally:
        controller.uninstall()
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_alt_number_focuses_zone_core_and_second_press_pulls_back(host: _Host) -> None:
    host._selector_button.setFocus()
    host._test_controller._do_focus_selector()
    assert QApplication.focusWidget() is host._file_list
    host._selector_button.setFocus()
    host._test_controller._do_focus_selector()
    assert QApplication.focusWidget() is host._file_list

    host._pool_button.setFocus()
    host._test_controller._do_focus_preview()
    assert QApplication.focusWidget() is host._preview_content


def test_alt_number_zone_focus_flashes_zone_border(host: _Host) -> None:
    flashes: list[str] = []
    host._flash_zone_focus = flashes.append

    host._test_controller._do_focus_selector()
    host._test_controller._do_focus_preview()

    assert flashes == ["selector", "preview"]


def test_tab_cycles_only_inside_active_zone(host: _Host) -> None:
    host._path_input.setFocus(Qt.FocusReason.TabFocusReason)
    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is host._file_list
    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is host._selector_button
    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is host._path_input
    QTest.keyClick(host, Qt.Key.Key_Backtab, Qt.ShiftModifier)
    assert QApplication.focusWidget() is host._selector_button


def test_tab_visits_buttons_with_no_focus_policy(host: _Host) -> None:
    from sopeek.ui.components.styled_button import StyledButton

    button = StyledButton("更多操作", size="sm", parent=host.zones["selector"])
    host.zones["selector"].layout().addWidget(button)
    button.show()

    stops = host._test_controller._tab_stops(host.zones["selector"])
    assert button in stops
    host._test_controller._do_focus_selector()
    visited: set[QWidget] = set()
    for _ in range(len(stops)):
        QTest.keyClick(host, Qt.Key.Key_Tab)
        visited.add(QApplication.focusWidget())
    assert button in visited


def test_path_row_tab_order_is_left_to_right_despite_control_heights(host: _Host) -> None:
    container = QWidget(host.zones["selector"])
    container.setGeometry(0, 0, 360, 60)
    driver = QPushButton(container)
    driver.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    driver.setGeometry(8, 2, 32, 32)
    path_input = QLineEdit(container)
    path_input.setGeometry(44, 0, 220, 36)
    go_button = QPushButton(path_input)
    go_button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    go_button.setGeometry(188, 4, 28, 28)
    favorite = QPushButton(container)
    favorite.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    favorite.setGeometry(268, 2, 32, 32)
    container.show()
    host._test_controller._host.activateWindow()
    QApplication.processEvents()

    stops = host._test_controller._tab_stops(container)

    assert stops == [driver, path_input, go_button, favorite]


def _install_pool(
    host: _Host, tmp_path: Path, mode: str, count: int = 8
) -> Any:
    from sopeek.ui.layout.file_pool_layout import FilePoolLayout

    host._pool_button.hide()
    for name in ("selector", "preview", "info"):
        host.zones[name].hide()
    pool = FilePoolLayout(host.zones["pool"])
    host.zones["pool"].layout().addWidget(pool)
    host._file_pool = pool
    pool.set_view_mode(mode)
    for index in range(count):
        file_path = tmp_path / f"item_{index}.txt"
        file_path.write_text("x", encoding="utf-8")
        pool.add_file(
            {
                "path": str(file_path),
                "name": file_path.name,
                "is_dir": False,
                "size": 1,
            }
        )
    pool.show()
    host.activateWindow()
    QTest.qWait(60)
    return pool


@pytest.mark.parametrize("mode", ["list", "grid"])
def test_pool_tab_stops_skip_cards_and_keep_bottom_buttons_adjacent(
    host: _Host, tmp_path: Path, mode: str
) -> None:
    pool = _install_pool(host, tmp_path, mode)
    zone = host.zones["pool"]
    controller = host._test_controller
    controller._zone = "pool"

    stops = controller._tab_stops(zone)
    cards = set(pool._card_widgets.values())

    assert not (cards & set(stops))
    assert pool._scroll_area in stops
    buttons = (
        [pool._rename_btn, pool._trash_btn, pool._import_export_btn, pool._export_btn]
        if mode == "grid"
        else [pool._trash_btn, pool._import_export_btn, pool._export_btn]
    )
    indices = [stops.index(button) for button in buttons]
    assert indices == list(range(indices[0], indices[0] + len(buttons)))


def test_pool_tab_wrap_focuses_card_ring_and_returns_to_bottom_bar(
    host: _Host, tmp_path: Path
) -> None:
    pool = _install_pool(host, tmp_path, "grid")
    controller = host._test_controller
    controller._zone = "pool"
    rename = pool._rename_btn
    rename.setFocus(Qt.FocusReason.TabFocusReason)
    QApplication.processEvents()

    for expected in (
        pool._trash_btn,
        pool._import_export_btn,
        pool._export_btn,
    ):
        assert controller._cycle_zone_focus(False)
        assert QApplication.focusWidget() is expected

    # 导出文件之后绕回到储存池卡片列表：焦点必须落在当前卡片并显示描边。
    assert controller._cycle_zone_focus(False)
    focused = QApplication.focusWidget()
    assert focused in pool._card_widgets.values()
    assert focused._keyboard_focused is True

    # 下一项从卡片列表停靠点继续回到第一个底栏按钮，卡片焦点描边随之隐藏。
    assert controller._cycle_zone_focus(False)
    assert QApplication.focusWidget() is rename
    assert focused._keyboard_focused is False

    # 反向从编辑按钮进入卡片列表，同样必须显示卡片焦点描边。
    assert controller._cycle_zone_focus(True)
    focused = QApplication.focusWidget()
    assert focused in pool._card_widgets.values()
    assert focused._keyboard_focused is True

    # 点击宿主内任意 NoFocus 空白区域：卡片焦点描边立即消失。
    QTest.mouseClick(host, Qt.MouseButton.LeftButton, pos=host.rect().topLeft())
    QApplication.processEvents()
    assert focused._keyboard_focused is False

    # 键盘快捷键重新切回储存池：卡片焦点描边恢复显示。
    assert controller._do_focus_pool() is True
    assert focused._keyboard_focused is True


def test_input_gate_does_not_steal_editing_keys(host: _Host) -> None:
    host._path_input.setText("ab")
    host._path_input.setFocus()
    host._path_input.setCursorPosition(2)
    QTest.keyClick(host._path_input, Qt.Key.Key_Left)
    assert QApplication.focusWidget() is host._path_input
    assert host._path_input.cursorPosition() == 1
    QTest.keyClick(host._path_input, Qt.Key.Key_Right)
    assert QApplication.focusWidget() is host._path_input
    assert host._path_input.cursorPosition() == 2
    QTest.keyClick(host._path_input, Qt.Key.Key_Up)
    QTest.keyClick(host._path_input, Qt.Key.Key_A)
    assert host._path_input.text() != "ab"
    assert host._file_selector.nav_calls == []


def test_button_enter_clicks_but_space_goes_to_media(host: _Host) -> None:
    host._selector_button.setFocus()
    clicks: list[bool] = []
    host._selector_button.clicked.connect(lambda: clicks.append(True))
    QTest.keyClick(host, Qt.Key.Key_Return)
    QTest.keyClick(host, Qt.Key.Key_Enter)
    assert len(clicks) == 2
    QTest.keyClick(host, Qt.Key.Key_Space)
    assert host._media.toggles == 1


def test_selector_f2_is_consumed_without_action(host: _Host) -> None:
    host._file_list.setFocus()
    assert host._test_controller._selector_card("card.rename") is True


def test_global_theme_and_settings(host: _Host) -> None:
    QTest.keyClick(host, Qt.Key.Key_L, Qt.ControlModifier | Qt.ShiftModifier)
    assert host._theme_calls == 1
    QTest.keyClick(host, Qt.Key.Key_Comma, Qt.ControlModifier)
    assert host._settings_calls == 1


def test_read_only_text_preview_keeps_global_preview_shortcuts(host: _Host) -> None:
    editor = QTextEdit(host.zones["preview"])
    editor.setReadOnly(True)
    editor.setMinimumHeight(60)
    host.zones["preview"].layout().addWidget(editor)
    host.activateWindow()
    host.show()
    editor.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor
    QTest.keyClick(editor, Qt.Key.Key_Space)
    assert host._media.toggles == 1


def test_editable_text_keeps_space_for_text_input(host: _Host) -> None:
    editor = QTextEdit(host.zones["preview"])
    editor.setMinimumHeight(60)
    host.zones["preview"].layout().addWidget(editor)
    host.activateWindow()
    host.show()
    editor.setFocus()
    QApplication.processEvents()
    assert QApplication.focusWidget() is editor
    QTest.keyClick(editor, Qt.Key.Key_Space)
    assert host._media.toggles == 0


def test_image_zoom_uses_ten_percent_steps(host: _Host) -> None:
    class _ZoomPreview:
        def __init__(self) -> None:
            self.deltas: list[int] = []

        def toggle_play_pause(self) -> bool:
            return True

        def _zoom_step(self, delta: int) -> None:
            self.deltas.append(delta)

    preview = _ZoomPreview()
    host._previewer._current_preview_widget = preview
    assert host._test_controller._do_preview_zoom_in()
    assert host._test_controller._do_preview_zoom_out()
    assert preview.deltas == [10, -10]


def test_selector_page_step_uses_visible_rows(host: _Host) -> None:
    model = SimpleNamespace(
        rowCount=lambda: 5,
        index=lambda row, _col: row,
    )
    view = SimpleNamespace(
        viewport=lambda: SimpleNamespace(rect=lambda: QRect(0, 0, 100, 100)),
        visualRect=lambda row: QRect(0, int(row) * 20, 100, 20),
    )
    selector = SimpleNamespace(_file_model=model, _file_list=view)
    assert host._test_controller._selector_page_step(selector) == 5


def test_preview_tab_from_non_stop_container_reaches_toolbar_buttons(host: _Host) -> None:
    """Alt+2 落在预览器根容器时，Tab 必须进入顶栏控制区而非被困住。"""
    from sopeek.ui.components.styled_button import StyledButton
    from sopeek.ui.layout.preview.preview_toolbar import PreviewToolbarFrame

    zone = host.zones["preview"]
    host._preview_content.hide()
    previewer = QWidget(zone)
    previewer.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    layout = QVBoxLayout(previewer)

    toolbar = PreviewToolbarFrame(previewer)
    left_button = StyledButton("左栏按钮", size="sm", parent=toolbar)
    action_button = StyledButton("操作按钮", size="sm", parent=toolbar)
    toolbar.add_left(left_button)
    toolbar.add_trailing(action_button)
    layout.addWidget(toolbar)

    content = QLabel("预览内容", previewer)
    content.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    content.setMinimumHeight(80)
    layout.addWidget(content)
    zone.layout().addWidget(previewer)

    host._previewer.focus_active_previewer = lambda: (
        previewer.setFocus(Qt.FocusReason.ShortcutFocusReason),
        True,
    )[1]
    host.resize(700, 500)
    host.show()
    host.activateWindow()
    QTest.qWait(60)

    assert host._test_controller._do_focus_preview()
    assert QApplication.focusWidget() is previewer
    stops = host._test_controller._tab_stops(zone)
    assert left_button in stops
    assert action_button in stops
    assert content in stops
    assert previewer not in stops

    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is left_button
    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is action_button
    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is content
    QTest.keyClick(host, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is left_button


def test_info_tab_walks_canvas_rows_to_fold_and_hash_button(
    host: _Host,
    qapp: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """信息区 Tab 逐行接力，Enter 展开，随后能进入哈希按钮。"""
    import sopeek.ui.layout.preview.file_info_panel as fip_mod
    from sopeek.ui.layout.preview.file_info_panel import FileInfoPanel

    monkeypatch.setattr(fip_mod, "is_animation_enabled", lambda *_a, **_k: False)
    path = tmp_path / "sample.txt"
    path.write_text("hello", encoding="utf-8")
    info = FileInfoPanel(host.zones["info"])
    info._start_details_thread = lambda: None  # type: ignore[method-assign]
    info._start_hash_thread = lambda: None  # type: ignore[method-assign]
    host.zones["info"].layout().addWidget(info)
    host._info_panel = info
    info.set_file({"path": str(path), "name": "sample.txt", "suffix": "txt"})
    host.resize(800, 700)
    host.show()
    host.activateWindow()
    QTest.qWait(60)
    try:
        assert info.focus_canvas()
        qapp.processEvents()
        canvas = info._canvas
        assert QApplication.focusWidget() is canvas

        first = canvas.focus_item()
        QTest.keyClick(canvas, Qt.Key.Key_Tab)
        assert canvas.focus_item() is not None
        assert canvas.focus_item() is not first

        for _ in range(60):
            if canvas.focus_item().kind == "fold_header":
                break
            QTest.keyClick(canvas, Qt.Key.Key_Tab)
        else:
            raise AssertionError("Tab 未能到达折叠胶囊")
        assert QApplication.focusWidget() is canvas
        assert QApplication.focusWidget() is not info._scroll_area

        QApplication.clipboard().setText("sentinel")
        QTest.keyClick(canvas, Qt.Key.Key_C, Qt.KeyboardModifier.ControlModifier)
        assert info._expanded is False
        assert QApplication.clipboard().text() == "sentinel"

        QTest.keyClick(canvas, Qt.Key.Key_Return)
        qapp.processEvents()
        assert info._expanded is True
        assert QApplication.focusWidget() is canvas

        for _ in range(80):
            if canvas.focus_item().kind == "hash_button":
                break
            QTest.keyClick(canvas, Qt.Key.Key_Tab)
        else:
            raise AssertionError("Tab 未能到达计算哈希值按钮")
        assert QApplication.focusWidget() is canvas._hash_button

        QTest.keyClick(canvas._hash_button, Qt.Key.Key_Backtab, Qt.KeyboardModifier.ShiftModifier)
        assert QApplication.focusWidget() is canvas
        previous_kind = canvas.focus_item().kind
        QTest.keyClick(canvas, Qt.Key.Key_Tab)
        assert QApplication.focusWidget() is canvas._hash_button

        QTest.keyClick(canvas._hash_button, Qt.Key.Key_Return)
        qapp.processEvents()
        assert info._hash.get("status") == "loading"
        assert QApplication.focusWidget() is canvas
        assert canvas.focus_item() is not None
        assert canvas.focus_item().kind == previous_kind
    finally:
        info.stop()
        info.close()
        info.deleteLater()
        qapp.processEvents()
