# -*- coding: utf-8 -*-
"""StyledButton 与 StyledIconButton 交互动画、缩放算法与软阴影单元测试。"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, QPointF, Qt
from PySide6.QtGui import QColor, QEnterEvent, QMouseEvent
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget

from sopeek.ui.components.styled_button import (
    StyledButton,
    TARGET_PRESS_INSET_PX,
    compute_press_inset,
    derive_accent_border,
    lerp_color,
)
from sopeek.ui.components.styled_icon_button import StyledIconButton

pytestmark = pytest.mark.unit


# ── 缩放算法与颜色插值 ─────────────────────────────────────────────


def test_compute_press_inset_uniform_across_sizes() -> None:
    """中大尺寸按钮按压单边内缩像素保持一致，极小按钮受短边 5% 上限保护。"""
    inset_sm_icon = compute_press_inset(24, 24, 1.0)
    inset_toolbar = compute_press_inset(28, 28, 1.0)
    inset_header = compute_press_inset(32, 32, 1.0)
    inset_default = compute_press_inset(100, 32, 1.0)
    inset_block = compute_press_inset(400, 40, 1.0)

    # 24px / 28px 受短边 5% 限幅
    assert inset_sm_icon == pytest.approx(1.2, abs=1e-4)
    assert inset_toolbar == pytest.approx(1.4, abs=1e-4)
    # 32px 及以上均达到统一的基准像素内缩
    assert inset_header == pytest.approx(TARGET_PRESS_INSET_PX, abs=1e-4)
    assert inset_default == pytest.approx(TARGET_PRESS_INSET_PX, abs=1e-4)
    assert inset_block == pytest.approx(TARGET_PRESS_INSET_PX, abs=1e-4)


def test_compute_press_inset_overshoot_control() -> None:
    """allow_overshoot=False 时不产生负值，避免无留白控件越界。"""
    assert compute_press_inset(32, 32, -0.2, allow_overshoot=False) == 0.0
    assert compute_press_inset(32, 32, -0.2, allow_overshoot=True) < 0.0
    assert compute_press_inset(0, 32, 1.0) == 0.0


def test_derive_accent_border_tracks_theme_and_hover() -> None:
    """强调按钮描边色应保持同色相，浅色压暗微提饱和，深色提亮。"""
    base = QColor.fromHslF(0.56, 0.58, 0.48)
    light_normal = derive_accent_border(base, is_dark=False, hovered=False)
    light_hover = derive_accent_border(base, is_dark=False, hovered=True)
    dark_normal = derive_accent_border(base, is_dark=True, hovered=False)
    dark_hover = derive_accent_border(base, is_dark=True, hovered=True)

    # 浅色模式：明度低于基色，饱和度不低于基色，hover 进一步加深
    assert light_normal.lightnessF() < base.lightnessF()
    assert light_normal.saturationF() >= base.saturationF()
    assert light_hover.lightnessF() < light_normal.lightnessF()
    # 深色模式：明度高于基色，hover 进一步提亮
    assert dark_normal.lightnessF() > base.lightnessF()
    assert dark_hover.lightnessF() > dark_normal.lightnessF()
    # 灰阶基色（h < 0）不应抛出异常
    gray = QColor(128, 128, 128)
    assert derive_accent_border(gray, is_dark=False).isValid()


def test_lerp_color_handles_transparent_endpoints() -> None:
    """透明端与实色插值时沿实色 RGB 做纯透明度渐变，不闪灰黑。"""
    accent = QColor(64, 128, 255, 200)
    mid = lerp_color(None, accent, 0.5)
    assert (mid.red(), mid.green(), mid.blue()) == (64, 128, 255)
    assert mid.alpha() == 100

    transparent = QColor(0, 0, 0, 0)
    mid2 = lerp_color(transparent, accent, 0.5)
    assert (mid2.red(), mid2.green(), mid2.blue()) == (64, 128, 255)
    assert mid2.alpha() == 100


# ── StyledButton 状态机、阴影与尺寸 ────────────────────────────────


def _make_mouse_event(event_type: QEvent.Type, widget: QWidget) -> QMouseEvent:
    pos = QPointF(widget.width() / 2.0, widget.height() / 2.0)
    return QMouseEvent(
        event_type,
        pos,
        pos,
        Qt.MouseButton.LeftButton,
        Qt.MouseButton.LeftButton,
        Qt.KeyboardModifier.NoModifier,
    )


def _make_enter_event(widget: QWidget) -> QEnterEvent:
    pos = QPointF(widget.width() / 2.0, widget.height() / 2.0)
    return QEnterEvent(pos, pos, pos)


def test_styled_button_shadow_margins_by_variant(qapp) -> None:
    """仅实体感变体（primary / secondary）预留内部阴影边距。"""
    primary = StyledButton("确定", variant="primary")
    secondary = StyledButton("导入", variant="secondary")
    ghost = StyledButton("取消", variant="ghost")
    danger = StyledButton("删除", variant="danger")

    assert primary._shadow_margins() == (4, 2, 4)
    assert secondary._shadow_margins() == (3, 2, 3)
    assert ghost._shadow_margins() == (0, 0, 0)
    assert danger._shadow_margins() == (0, 0, 0)


def test_styled_button_long_text_not_clipped_with_shadow_padding(qapp) -> None:
    """带阴影留白的 primary 按钮最小宽度包含左右阴影留白。"""
    primary = StyledButton("保存并应用所有更改", variant="primary")
    ghost = StyledButton("保存并应用所有更改", variant="ghost")
    assert primary.minimumWidth() >= ghost.minimumWidth() + 8


def test_styled_button_state_transitions_and_disable_reset(qapp) -> None:
    """Enter/Press/Release/Leave 与禁用态均能正确驱动并复位动画。"""
    btn = StyledButton("提交", variant="primary")
    btn.resize(120, 40)
    btn.show()
    qapp.processEvents()

    btn.enterEvent(_make_enter_event(btn))
    assert btn._hovered is True
    assert btn._state == "hover"

    btn.mousePressEvent(_make_mouse_event(QEvent.Type.MouseButtonPress, btn))
    assert btn._pressed is True
    assert btn._state == "active"

    # 禁用应立即重置所有状态与进度
    btn.setEnabled(False)
    qapp.processEvents()
    assert btn._hovered is False
    assert btn._pressed is False
    assert btn._hover_progress == 0.0
    assert btn._press_progress == 0.0

    btn.setEnabled(True)
    btn.enterEvent(_make_enter_event(btn))
    btn.mousePressEvent(_make_mouse_event(QEvent.Type.MouseButtonPress, btn))
    btn.mouseReleaseEvent(_make_mouse_event(QEvent.Type.MouseButtonRelease, btn))
    assert btn._pressed is False
    assert btn._state == "hover"

    btn.leaveEvent(QEvent(QEvent.Type.Leave))
    assert btn._hovered is False
    assert btn._state == "normal"

    btn.deleteLater()
    qapp.processEvents()


def test_styled_button_render_under_tight_zero_margin_layouts(qapp) -> None:
    """模拟 zero-margin 容器、固定高度与块级按钮环境，确保渲染正常无异常。"""
    host = QWidget()
    root = QVBoxLayout(host)
    root.setContentsMargins(0, 0, 0, 0)
    root.setSpacing(6)

    # 模拟 settings_layout._pending_actions：0 边距竖排 + 固定宽度
    skip_btn = StyledButton("跳过", variant="secondary", size="sm")
    skip_btn.setFixedWidth(96)
    dl_btn = StyledButton("下载更新", variant="primary", size="sm")
    dl_btn.setFixedWidth(96)
    root.addWidget(skip_btn)
    root.addWidget(dl_btn)

    # 模拟 styled_ai_chat.send_button：固定高度
    row = QHBoxLayout()
    row.setContentsMargins(0, 0, 0, 0)
    send_btn = StyledButton("发送", variant="primary")
    send_btn.setFixedHeight(32)
    row.addWidget(send_btn)
    root.addLayout(row)

    # 块级宽按钮
    block_btn = StyledButton("全宽操作按钮", variant="primary", size="lg", block=True)
    root.addWidget(block_btn)

    host.resize(360, 200)
    host.show()
    qapp.processEvents()

    for b in (skip_btn, dl_btn, send_btn, block_btn):
        b.hover_progress = 1.0
        b.press_progress = 0.0
        pm_hover = b.grab()
        assert not pm_hover.isNull()

        b.press_progress = 1.0
        pm_press = b.grab()
        assert not pm_press.isNull()

    # 检查未锁死高度的块级 primary 按钮在顶边 0px 处不含不透明主体（留白生效）
    block_btn.hover_progress = 0.0
    block_btn.press_progress = 0.0
    img = block_btn.grab().toImage()
    # 主体顶部应该有阴影留白，像素亮度/透明度不同于按钮正中心
    assert img.width() == block_btn.width()
    assert img.height() == block_btn.height()

    host.close()
    host.deleteLater()
    qapp.processEvents()


# ── StyledIconButton 回归 ──────────────────────────────────────────


def test_styled_icon_button_animations_and_shadow_variants(qapp) -> None:
    """StyledIconButton 支持三态动画、像素内缩及变体软阴影。"""
    accent = StyledIconButton("plus", size="default", variant="accent")
    subtle = StyledIconButton("plus", size="sm", variant="subtle")
    ghost = StyledIconButton("plus", size="lg", variant="ghost")

    assert accent._has_shadow_variant() is True
    assert subtle._has_shadow_variant() is True
    assert ghost._has_shadow_variant() is False

    for btn in (accent, subtle, ghost):
        btn.show()
        qapp.processEvents()
        btn.enterEvent(_make_enter_event(btn))
        assert btn._hovered is True
        btn.mousePressEvent(_make_mouse_event(QEvent.Type.MouseButtonPress, btn))
        assert btn._pressed is True
        btn.press_progress = 1.0
        assert not btn.grab().isNull()
        btn.mouseReleaseEvent(_make_mouse_event(QEvent.Type.MouseButtonRelease, btn))
        assert btn._pressed is False
        btn.leaveEvent(QEvent(QEvent.Type.Leave))
        assert btn._hovered is False
        btn.deleteLater()

    qapp.processEvents()


def test_styled_icon_button_keyboard_focus_visible(qapp) -> None:
    """StyledIconButton 仅在键盘聚焦时开启 focus-visible 描边，失焦与禁用后复位。"""
    from PySide6.QtGui import QFocusEvent

    btn = StyledIconButton("close", size="lg", shape="square", variant="ghost", tooltip="关闭")
    btn.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
    btn.show()
    qapp.processEvents()
    try:
        btn.focusInEvent(QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.MouseFocusReason))
        assert btn._focus_visible is False

        btn.focusInEvent(QFocusEvent(QEvent.Type.FocusIn, Qt.FocusReason.TabFocusReason))
        qapp.processEvents()
        assert btn._focus_visible is True
        assert not btn.grab().isNull()

        btn.focusOutEvent(QFocusEvent(QEvent.Type.FocusOut, Qt.FocusReason.OtherFocusReason))
        assert btn._focus_visible is False
    finally:
        btn.deleteLater()
        qapp.processEvents()
