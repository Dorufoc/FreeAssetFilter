"""可配置快捷键键位模型单元测试。"""

from __future__ import annotations

import pytest

from sopeek.core.shortcuts.keymap import (
    ACTION_SPECS,
    Keymap,
    parse_binding,
    parse_chord,
)


def test_action_ids_and_defaults_cover_requirement() -> None:
    specs = {spec.action_id: spec for spec in ACTION_SPECS}
    assert specs["global.settings"].default == "Ctrl+,"
    assert specs["global.theme"].default == "Ctrl+Shift+L"
    assert specs["selector.drives"].default == "Ctrl+Shift+D"
    assert specs["selector.path"].default == "Ctrl+L / Alt+D"
    assert specs["selector.path_enter"].default == "Enter"
    assert specs["selector.path_enter"].editable is False
    assert specs["focus.activate_button"].default == "Enter"
    assert specs["focus.activate_button"].editable is False
    assert specs["card.add"].default == "="
    assert specs["card.rename"].default == "F2"
    assert specs["info.copy"].default == "Enter / Ctrl+C"
    assert specs["preview.zoom_in"].default == "Ctrl+="
    assert specs["preview.scroll_up"].default == "↑"
    assert specs["preview.rotate_cw"].default == "R"
    # 每个默认键位都必须可解析（含多键和箭头）。
    for spec in ACTION_SPECS:
        assert parse_binding(spec.default)


def test_single_keys_are_read_only() -> None:
    km = Keymap()
    for spec in ACTION_SPECS:
        chords = parse_binding(spec.default)
        if any(not chord.modifiers for chord in chords):
            assert spec.editable is False, spec.action_id


def test_with_binding_returns_override_without_mutating() -> None:
    km = Keymap()
    overrides = km.with_binding("selector.drives", "Ctrl+Shift+K")
    assert overrides == {"selector.drives": "Ctrl+Shift+K"}
    assert km.action("selector.drives").text == "Ctrl+Shift+D"
    assert Keymap(overrides).action("selector.drives").text == "Ctrl+Shift+K"


def test_with_binding_rejects_single_key_and_fixed_action() -> None:
    with pytest.raises(ValueError, match="组合"):
        Keymap().with_binding("selector.drives", "K")
    with pytest.raises(ValueError, match="不可修改"):
        Keymap().with_binding("card.add", "Ctrl+J")


def test_with_binding_rejects_conflicts_with_other_action() -> None:
    with pytest.raises(ValueError, match="深色"):
        Keymap().with_binding("selector.drives", "Ctrl+Shift+L")
    overrides = Keymap().with_binding("selector.drives", "Ctrl+Shift+K")
    with pytest.raises(ValueError, match="选择盘符"):
        Keymap(overrides).with_binding("selector.filter", "Ctrl+Shift+K")


def test_invalid_or_fixed_overrides_are_sanitized() -> None:
    km = Keymap(
        {
            "card.add": "Ctrl+J",
            "selector.drives": "NotAChord",
            "selector.filter": "Ctrl+Shift+K",
            "unknown.action": "Ctrl+U",
        }
    )
    assert km.overrides == {"selector.filter": "Ctrl+Shift+K"}
    assert km.action("card.add").text == "="


def test_parse_chord_normalizes_and_supports_ctrl_plus_plus() -> None:
    assert parse_chord("ctrl + shift + d").display() == "Ctrl+Shift+D"
    assert parse_chord("Ctrl++").display() == "Ctrl++"
    assert parse_chord("ctrl+up").display() == "Ctrl+↑"
    assert parse_binding("Ctrl+L / Alt+D")[1].display() == "Alt+D"
