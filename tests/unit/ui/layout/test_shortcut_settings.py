"""快捷键设置页：全部操作展示、仅组合键可改、仅写暂存缓存。"""

from __future__ import annotations

from typing import Any

import pytest

from sopeek.core.shortcuts.keymap import ACTION_SPECS
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache

@pytest.fixture
def page(qapp: Any) -> Any:
    from sopeek.ui.layout.settings_layout import ShortcutSettingsPage

    cache = SettingsStagingCache()
    cache.begin({"shortcuts": {"bindings": {}}})
    widget = ShortcutSettingsPage(staging_cache=cache)
    widget._test_cache = cache
    widget.show()
    qapp.processEvents()
    try:
        yield widget
    finally:
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def test_all_actions_are_shown_and_single_keys_are_read_only(page: Any) -> None:
    assert set(page._buttons) | set(page._value_labels) == {
        spec.action_id for spec in ACTION_SPECS
    }
    assert set(page._buttons).isdisjoint(page._value_labels)
    assert "card.add" in page._value_labels
    assert page._value_labels["card.add"].text() == "="
    assert page._value_labels["global.escape"].text() == "Esc"
    assert page._buttons["selector.drives"].text() == "Ctrl+Shift+D"
    assert page._buttons["global.settings"].text() == "Ctrl+,"
    assert page._value_labels["selector.path_enter"].text() == "Enter"
    assert page._value_labels["focus.activate_button"].text() == "Enter"


def test_capture_combination_writes_only_staging_and_emits(page: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    emitted: list[bool] = []
    page.staged_changed.connect(lambda: emitted.append(True))
    page._buttons["selector.drives"].click()
    QTest.keyClick(page, Qt.Key.Key_K, Qt.ControlModifier | Qt.ShiftModifier)
    assert page._test_cache.get("shortcuts.bindings") == {
        "selector.drives": "Ctrl+Shift+K"
    }
    assert page._buttons["selector.drives"].text() == "Ctrl+Shift+K"
    assert page._capture_action is None
    assert emitted == [True]


def test_single_key_is_rejected_and_capture_stays(page: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    page._buttons["selector.filter"].click()
    QTest.keyClick(page, Qt.Key.Key_K)
    assert page._test_cache.get("shortcuts.bindings") == {}
    assert page._capture_action == "selector.filter"
    assert "组合键" in page._error_label.text()


def test_conflicting_combination_is_rejected(page: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    page._buttons["selector.drives"].click()
    QTest.keyClick(page, Qt.Key.Key_L, Qt.ControlModifier | Qt.ShiftModifier)
    assert page._test_cache.get("shortcuts.bindings") == {}
    assert page._capture_action == "selector.drives"
    assert "冲突" in page._error_label.text()


def test_escape_cancels_capture_without_changing_value(page: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    page._buttons["selector.path"].click()
    QTest.keyClick(page, Qt.Key.Key_Escape)
    assert page._capture_action is None
    assert page._buttons["selector.path"].text() == "Ctrl+L / Alt+D"
    assert page._test_cache.get("shortcuts.bindings") == {}


def test_clicking_elsewhere_cancels_capture(page: Any) -> None:
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    page._buttons["selector.filter"].click()
    QTest.mouseClick(page._error_label, Qt.MouseButton.LeftButton)
    assert page._capture_action is None
    assert page._buttons["selector.filter"].text() == "Ctrl+F"


def test_refresh_from_staging_resets_controls(page: Any) -> None:
    page._test_cache.set("shortcuts.bindings", {"selector.drives": "Ctrl+Shift+K"})
    page.refresh_from_staging()
    assert page._buttons["selector.drives"].text() == "Ctrl+Shift+K"
    page._test_cache.set("shortcuts.bindings", {})
    page.refresh_from_staging()
    assert page._buttons["selector.drives"].text() == "Ctrl+Shift+D"
