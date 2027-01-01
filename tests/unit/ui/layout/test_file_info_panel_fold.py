# -*- coding: utf-8 -*-
"""文件信息面板内联折叠面板与哈希懒加载测试。"""

from __future__ import annotations

from typing import Any, Iterator, Tuple

import pytest
from PySide6.QtCore import QEasingCurve, QEvent, QPointF, Qt
from PySide6.QtGui import QFontMetrics, QMouseEvent
from PySide6.QtWidgets import QApplication

import sopeek.ui.layout.preview.file_info_panel as fip_mod
from sopeek.ui.layout.preview.file_info_panel import FileInfoPanel
from theme import tm

pytestmark = pytest.mark.unit


@pytest.fixture
def panel(
    qapp: Any, tmp_path: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Tuple[FileInfoPanel, str]]:
    """动画关闭、带真实文本文件的信息面板。"""
    monkeypatch.setattr(fip_mod, "is_animation_enabled", lambda *_a, **_k: False)
    path = tmp_path / "sample.txt"
    path.write_text("hello", encoding="utf-8")
    widget = FileInfoPanel()
    widget._start_details_thread = lambda: None  # type: ignore[method-assign]
    widget._start_hash_thread = lambda: None  # type: ignore[method-assign]
    widget.show()
    widget.set_file({"path": str(path), "name": "sample.txt", "suffix": "txt"})
    widget.resize(600, 400)
    qapp.processEvents()
    try:
        yield widget, str(path)
    finally:
        widget.stop()
        widget.close()
        widget.deleteLater()
        qapp.processEvents()


def _item(panel: FileInfoPanel, kind: str, action: str = "") -> Any:
    for item in panel._canvas._items:
        if item.kind == kind and (
            not action or item.action == action or item.pill_action == action
        ):
            return item
    raise AssertionError(f"画布中没有 kind={kind} action={action}")


def _press(canvas: Any, pos: QPointF) -> None:
    event = QMouseEvent(
        QEvent.MouseButtonPress,
        pos,
        canvas.mapToGlobal(pos.toPoint()).toPointF(),
        Qt.LeftButton,
        Qt.LeftButton,
        Qt.NoModifier,
    )
    canvas.mousePressEvent(event)


def _release(canvas: Any, pos: QPointF) -> None:
    event = QMouseEvent(
        QEvent.MouseButtonRelease,
        pos,
        canvas.mapToGlobal(pos.toPoint()).toPointF(),
        Qt.LeftButton,
        Qt.NoButton,
        Qt.NoModifier,
    )
    canvas.mouseReleaseEvent(event)


def _move(canvas: Any, pos: QPointF) -> None:
    event = QMouseEvent(
        QEvent.MouseMove,
        pos,
        canvas.mapToGlobal(pos.toPoint()).toPointF(),
        Qt.NoButton,
        Qt.NoButton,
        Qt.NoModifier,
    )
    canvas.mouseMoveEvent(event)


def test_fold_expand_loads_details_but_not_hashes(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    widget, _path = panel
    collapsed_height = widget._canvas.height()
    _press(widget._canvas, QPointF(_item(widget, "fold_header").rect.center()))
    qapp.processEvents()

    assert widget._expanded is True
    assert widget._detail["status"] == "loading"
    assert widget._hash["status"] == "idle"
    button_item = _item(widget, "hash_button")
    assert button_item.rect.top() > _item(widget, "fold_header").rect.bottom()
    assert widget._canvas._hash_button.text() == "计算哈希值"
    assert widget._canvas._hash_button._variant == "secondary"
    assert widget._canvas._hash_button.isVisible()
    assert not widget._canvas._hash_progress.isVisible()
    assert not any(
        item.kind == "heading" and item.text == "哈希值"
        for item in widget._canvas._items
    )
    assert not any(
        item.kind == "grid" and item.mono
        for item in widget._canvas._items
    )
    assert widget._canvas.height() > collapsed_height
    _press(widget._canvas, QPointF(_item(widget, "fold_header").rect.center()))
    qapp.processEvents()
    assert widget._expanded is False
    assert not widget._canvas._hash_button.isVisible()


def test_click_hash_button_starts_hash_shows_progress_then_result(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    widget, _path = panel
    calls = {"hash": 0}
    widget._start_hash_thread = (  # type: ignore[method-assign]
        lambda: calls.__setitem__("hash", calls["hash"] + 1)
    )
    widget._toggle_fold()
    qapp.processEvents()
    button = widget._canvas._hash_button
    assert button.isVisible()
    button.click()
    qapp.processEvents()

    assert calls["hash"] == 1
    assert widget._hash["status"] == "loading"
    assert not any(
        item.kind == "heading" and item.text == "哈希值"
        for item in widget._canvas._items
    )
    assert not any(
        item.kind == "grid" and item.mono
        for item in widget._canvas._items
    )
    progress_item = _item(widget, "hash_progress")
    assert progress_item.rect.width() == (
        widget._canvas.width() - 2 * widget._canvas.PAD_X
    )
    assert widget._canvas._hash_progress.isVisible()
    assert not button.isVisible()
    widget._on_hash_progress(widget._file_token, 42)
    qapp.processEvents()
    assert widget._canvas._hash_progress.value == pytest.approx(0.42)
    assert widget._canvas._hash_progress._value_label.text() == "42%"
    widget._on_hash_done(
        widget._file_token, {"MD5": "a", "SHA1": "b", "SHA256": "c"}
    )
    assert widget._hash["status"] == "done"
    qapp.processEvents()
    assert any(
        item.kind == "heading" and item.text == "哈希值"
        for item in widget._canvas._items
    )
    labels = [
        item.label for item in widget._canvas._items
        if item.kind == "grid" and item.mono
    ]
    assert labels == ["MD5", "SHA1", "SHA256"]
    values = [
        item.value for item in widget._canvas._items
        if item.kind == "grid" and item.mono
    ]
    assert values == ["a", "b", "c"]
    assert all(
        item.copyable for item in widget._canvas._items
        if item.kind == "grid" and item.mono
    )
    assert not widget._canvas._hash_progress.isVisible()
    assert not button.isVisible()


def test_switch_file_keeps_fold_and_resets_hash_with_stale_token_guard(
    panel: Tuple[FileInfoPanel, str], tmp_path: Any, qapp: Any
) -> None:
    widget, _path = panel
    widget._toggle_fold()
    widget._request_hashes()
    old_token = widget._file_token
    new_path = tmp_path / "next.txt"
    new_path.write_text("next", encoding="utf-8")
    widget.set_file(
        {"path": str(new_path), "name": "next.txt", "suffix": "txt"}
    )
    qapp.processEvents()

    assert widget._expanded is True
    assert widget._hash["status"] == "idle"
    assert widget._detail["status"] == "loading"
    widget._on_hash_done(old_token, {"MD5": "stale"})
    assert widget._hash["status"] == "idle"
    assert not any(
        item.kind == "heading" and item.text == "哈希值"
        for item in widget._canvas._items
    )
    assert not any(
        item.kind == "grid" and item.mono
        for item in widget._canvas._items
    )
    assert _item(widget, "hash_button")
    assert widget._canvas._hash_button.isVisible()
    assert not widget._canvas._hash_progress.isVisible()


def test_hash_rows_appear_and_copy_only_after_generation(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    widget, _path = panel
    widget._toggle_fold()
    assert not any(
        item.kind == "grid" and item.mono
        for item in widget._canvas._items
    )

    widget._on_hash_done(
        widget._file_token, {"MD5": "m", "SHA1": "s1", "SHA256": "s2"}
    )
    qapp.processEvents()
    generated = next(
        item for item in widget._canvas._items
        if item.kind == "grid" and item.label == "MD5"
    )
    _release(widget._canvas, QPointF(generated.rect.center()))
    assert QApplication.clipboard().text() == "m"


def test_copy_all_hash_stage_matches_visible_hash_section(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    widget, _path = panel
    widget._toggle_fold()
    widget._copy_all()
    idle_text = QApplication.clipboard().text()
    assert "哈希值" not in idle_text
    assert "MD5" not in idle_text
    widget._request_hashes()
    widget._copy_all()
    assert "哈希值: （计算中）" in QApplication.clipboard().text()
    widget._on_hash_done(
        widget._file_token, {"MD5": "m", "SHA1": "s1", "SHA256": "s2"}
    )
    qapp.processEvents()
    widget._copy_all()
    assert "MD5: m" in QApplication.clipboard().text()


def test_fold_progress_interpolates_height(panel: Tuple[FileInfoPanel, str]) -> None:
    widget, _path = panel
    base = widget._canvas.height()
    widget._expanded = True
    widget._fold_progress = 1.0
    widget._sync_canvas()
    full = widget._canvas.height()
    assert full > base
    widget._fold_progress = 0.5
    widget._sync_canvas()
    middle = widget._canvas.height()
    assert base < middle < full


def test_expand_keeps_current_scroll_position(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    widget, _path = panel
    widget._detail["status"] = "done"
    widget._detail["rows"] = [
        (f"字段{i}", "一段足够长的详细信息内容") for i in range(60)
    ]
    widget.resize(480, 260)
    qapp.processEvents()

    widget._toggle_fold()
    qapp.processEvents()
    bar = widget._scroll_area.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(0)
    widget._toggle_fold()
    qapp.processEvents()
    widget._toggle_fold()
    qapp.processEvents()
    assert bar.maximum() > 0
    assert bar.value() == 0


def test_pill_hover_and_press_states_transition(
    panel: Tuple[FileInfoPanel, str]
) -> None:
    widget, _path = panel
    widget._toggle_fold()
    header = _item(widget, "fold_header")
    canvas = widget._canvas
    center = QPointF(header.rect.center())

    _move(canvas, center)
    assert canvas._pill_progress["toggle_fold"] == pytest.approx(1.0)
    _press(canvas, center)
    assert canvas._pill_progress["toggle_fold"] == pytest.approx(2.0)
    _release(canvas, center)
    assert canvas._pill_progress["toggle_fold"] == pytest.approx(1.0)

    default_fill, _ = canvas._pill_colors(0.0)
    hover_fill, _ = canvas._pill_colors(1.0)
    press_fill, _ = canvas._pill_colors(2.0)
    assert default_fill.alpha() == 0
    assert hover_fill.alpha() < 255
    assert hover_fill.rgb() == tm.mid.rgb()
    assert press_fill.rgb() == tm.mid.rgb()
    assert press_fill.rgb() != tm.accent.rgb()
    assert hover_fill.alpha() < press_fill.alpha() < 255


def test_pill_hover_starts_eased_transition_animation(
    panel: Tuple[FileInfoPanel, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    widget, _path = panel
    widget._toggle_fold()
    monkeypatch.setattr(
        fip_mod, "is_animation_enabled", lambda *_a, **_k: True
    )
    canvas = widget._canvas
    header = _item(widget, "fold_header")

    _move(canvas, QPointF(header.rect.center()))
    animation = canvas._pill_animations.get("toggle_fold")

    assert animation is not None
    assert animation.duration() == 130
    assert animation.easingCurve().type() == QEasingCurve.OutCubic


def test_hash_controls_detach_opacity_effect_at_rest_and_render_during_overscroll(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    """展开完成后哈希控件不常驻 QGraphicsEffect，边界弹性动画期间仍正常渲染。"""
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QGraphicsOpacityEffect
    from sopeek.ui.components.styled_scroll_area import _ContentOverscrollEffect

    widget, _path = panel
    widget._detail["status"] = "done"
    widget._detail["rows"] = [(f"字段{i}", "一些测试内容") for i in range(15)]
    widget.resize(480, 260)
    qapp.processEvents()

    # 展开完成后：按钮可见且不挂载 QGraphicsEffect
    widget._toggle_fold()
    qapp.processEvents()
    btn = widget._canvas._hash_button
    assert btn.isVisible()
    assert btn.graphicsEffect() is None
    assert widget._canvas._hash_progress.graphicsEffect() is None

    # 折叠中间帧按需挂载，回到 1.0 或 0.0 立即卸载
    widget._fold_progress = 0.5
    widget._sync_canvas()
    assert isinstance(btn.graphicsEffect(), QGraphicsOpacityEffect)
    assert btn.graphicsEffect().opacity() == pytest.approx(0.5)

    widget._fold_progress = 1.0
    widget._sync_canvas()
    assert btn.graphicsEffect() is None

    # 滚到底部并模拟边界弹性动画（viewport 挂载 _ContentOverscrollEffect）
    bar = widget._scroll_area.verticalScrollBar()
    assert bar.maximum() > 0
    bar.setValue(bar.maximum())
    qapp.processEvents()

    vp = widget._scroll_area.viewport()
    effect = _ContentOverscrollEffect(vp)
    effect.set_offset(0.0, -10.0)
    vp.setGraphicsEffect(effect)
    qapp.processEvents()

    # 弹性动画期间即使遇到折叠中间帧也不嵌套挂载子 effect
    widget._fold_progress = 0.5
    widget._sync_canvas()
    assert btn.graphicsEffect() is None
    widget._fold_progress = 1.0
    widget._sync_canvas()
    bar.setValue(bar.maximum())
    qapp.processEvents()

    img_shown = widget.grab().toImage().convertToFormat(QImage.Format_ARGB32)
    btn.hide()
    effect.set_offset(0.0, -11.0)
    effect.set_offset(0.0, -10.0)
    qapp.processEvents()
    img_hidden = widget.grab().toImage().convertToFormat(QImage.Format_ARGB32)

    vp.setGraphicsEffect(None)
    btn.show()

    diff = sum(
        1
        for y in range(img_shown.height())
        for x in range(img_shown.width())
        if img_shown.pixel(x, y) != img_hidden.pixel(x, y)
    )
    assert diff > 0


def test_float_scrollbar_layering_and_hover_expansion_not_clipped(
    panel: Tuple[FileInfoPanel, str], qapp: Any
) -> None:
    """悬浮滚动条位于滚动区上层，hover 变粗时左侧不被裁切或遮挡。"""
    from PySide6.QtGui import QImage
    from PySide6.QtWidgets import QWidget
    from sopeek.ui.components.styled_scroll_area import _ContentOverscrollEffect

    widget, _path = panel
    widget._detail["status"] = "done"
    widget._detail["rows"] = [(f"字段{i}", "用于产生滚动范围的测试文本") for i in range(18)]
    widget.resize(420, 200)
    widget._toggle_fold()
    widget.show()
    qapp.processEvents()

    sb = widget._float_bar
    assert sb.parent() is widget
    assert sb.isVisible()
    assert sb.width() >= sb._hover_width + sb._padding

    siblings = [c for c in widget.children() if isinstance(c, QWidget)]
    assert siblings.index(widget._scroll_area) < siblings.index(sb) < siblings.index(widget._toast)

    # 常态与 hover 态下滑块矩形均须完整落在滚动条自身宽度内
    normal_rect = sb._get_handle_rect()
    assert normal_rect.left() >= 0.0
    assert normal_rect.right() <= float(sb.width())

    sb._hovered = True
    sb._anim_thickness = float(sb._hover_width)
    hover_rect = sb._get_handle_rect()
    assert hover_rect.left() >= 0.0
    assert hover_rect.right() <= float(sb.width())
    assert hover_rect.width() == pytest.approx(float(sb._hover_width))
    sb.update()
    qapp.processEvents()

    # 验证渲染像素：在滑块竖直中段，左侧新增的 2px 与主体均完整绘制
    sample_y = sb.y() + int(hover_rect.center().y())
    img = widget.grab().toImage().convertToFormat(QImage.Format_ARGB32)
    bg_pixel = img.pixel(sb.x() - 4, sample_y)
    painted_cols = [
        x
        for x in range(sb.x(), sb.x() + sb.width())
        if img.pixel(x, sample_y) != bg_pixel
    ]
    assert len(painted_cols) == sb._hover_width

    # 边界弹性效果挂载在 viewport 上时，悬浮滚动条仍完整绘于内容之上
    vp = widget._scroll_area.viewport()
    effect = _ContentOverscrollEffect(vp)
    effect.set_offset(0.0, 12.0)
    vp.setGraphicsEffect(effect)
    qapp.processEvents()

    img_over = widget.grab().toImage().convertToFormat(QImage.Format_ARGB32)
    painted_cols_over = [
        x
        for x in range(sb.x(), sb.x() + sb.width())
        if img_over.pixel(x, sample_y) != img_over.pixel(sb.x() - 4, sample_y)
    ]
    vp.setGraphicsEffect(None)
    assert len(painted_cols_over) == sb._hover_width
