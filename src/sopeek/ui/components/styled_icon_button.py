# -*- coding: utf-8 -*-
"""统一的小尺寸图标按钮（styled 组件）。

用于标题栏、会话头、输入器与侧边栏等紧凑区域的纯图标操作。所有颜色在
``paintEvent`` 中通过 :mod:`theme` 的 ``tm`` 令牌现取，深浅主题与用户自定义
强调色都会即时生效；图标统一由 :func:`icon_utils.render_icon` 绘制，保持
项目 24×24 归一化线性图标的观感。

Example:
    >>> button = StyledIconButton("paperclip", size="default", variant="ghost")
    >>> button.clicked.connect(handler)
"""
from __future__ import annotations

from typing import Optional

from PySide6.QtCore import QEasingCurve, QEvent, Property, QPropertyAnimation, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QAbstractButton, QWidget

from sopeek.ui.components.icon_utils import render_icon
from sopeek.ui.components.paint_utils import render_soft_shadow
from sopeek.ui.components.styled_button import (
    compute_press_inset,
    derive_accent_border,
    lerp_color,
    lerp_float,
)
from theme import tm

#: 方形按钮圆角（与 ``styled_ai_chat.CONTROL_RADIUS`` 保持一致）。
SQUARE_RADIUS = 4


class StyledIconButton(QAbstractButton):
    """圆角 / 圆形图标按钮。

    Args:
        icon: ``icon_utils.ICON_PATHS`` 中的图标名（如 ``"paperclip"``）。
        size: 尺寸档位，``"sm"`` / ``"default"`` / ``"lg"``。
        shape: 形状，``"square"``（4px 圆角）或 ``"circle"``。
        variant: 颜色变体，``"ghost"`` / ``"subtle"`` / ``"accent"`` / ``"danger"``。
        checkable: 是否可切换选中态。
        checked: 初始选中态（仅 ``checkable=True`` 时生效）。
        tooltip: 悬停提示文案；为空时不创建提示。
        parent: 父控件。

    Signals:
        clicked: 继承自 ``QAbstractButton``。
    """

    #: 尺寸档位 → 按钮边长（像素），与现有控件高度体系一致。
    SIZE_CONFIG = {"sm": 24, "default": 28, "lg": 32}
    #: 尺寸档位 → 图标边长（像素）。
    ICON_SIZE = {"sm": 14, "default": 16, "lg": 18}
    #: 支持的形状。
    SHAPES = ("square", "circle")
    #: 支持的变体。
    VARIANTS = ("ghost", "subtle", "accent", "danger")

    def __init__(
        self,
        icon: str = "",
        size: str = "default",
        shape: str = "square",
        variant: str = "ghost",
        checkable: bool = False,
        checked: bool = False,
        tooltip: str = "",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon = str(icon or "")
        self._size = size if size in self.SIZE_CONFIG else "default"
        self._shape = shape if shape in self.SHAPES else "square"
        self._variant = variant if variant in self.VARIANTS else "ghost"
        self._hovered = False
        self._pressed = False
        # 焦点描边只在「键盘操作引起的焦点切换」时显示（与 StyledButton 一致）。
        self._focus_visible = False
        self._hover_progress = 0.0
        self._press_progress = 0.0
        self._hover_anim = QPropertyAnimation(self, b"hover_progress", self)
        self._press_anim = QPropertyAnimation(self, b"press_progress", self)

        side = self.SIZE_CONFIG[self._size]
        self.setFixedSize(side, side)
        self.setCursor(Qt.PointingHandCursor)
        self.setFocusPolicy(Qt.NoFocus)
        self.setAttribute(Qt.WA_Hover, True)
        if checkable:
            self.setCheckable(True)
            self.setChecked(bool(checked))
        if tooltip:
            self.set_tooltip(tooltip)

        tm.theme_changed.connect(self._on_theme_changed)
        tm.colors_updated.connect(self._on_theme_changed)

    # ------------------------------------------------------------------
    # 公开 API
    # ------------------------------------------------------------------

    def set_icon(self, icon: str) -> None:
        """替换图标。

        Args:
            icon: 新的图标名；未知名称会绘制为空。
        """
        self._icon = str(icon or "")
        self.update()

    def icon_name(self) -> str:
        """返回当前图标名。

        Returns:
            图标名。
        """
        return self._icon

    def set_variant(self, variant: str) -> None:
        """切换颜色变体。

        Args:
            variant: ``ghost`` / ``subtle`` / ``accent`` / ``danger``。
        """
        self._variant = variant if variant in self.VARIANTS else "ghost"
        self.update()

    def set_shape(self, shape: str) -> None:
        """切换形状。

        Args:
            shape: ``square`` / ``circle``。
        """
        self._shape = shape if shape in self.SHAPES else "square"
        self.update()

    def set_size(self, size: str) -> None:
        """切换尺寸档位。

        Args:
            size: ``sm`` / ``default`` / ``lg``。
        """
        self._size = size if size in self.SIZE_CONFIG else "default"
        side = self.SIZE_CONFIG[self._size]
        self.setFixedSize(side, side)
        self.updateGeometry()
        self.update()

    def set_tooltip(self, text: str) -> None:
        """设置悬停提示。

        Args:
            text: 提示文案；为空时移除提示。
        """
        self.setToolTip(text)

    def sizeHint(self) -> QSize:  # noqa: N802 - Qt API
        """返回固定尺寸。

        Returns:
            按钮边长对应的 QSize。
        """
        side = self.SIZE_CONFIG[self._size]
        return QSize(side, side)

    # ------------------------------------------------------------------
    # 状态动画属性
    # ------------------------------------------------------------------

    @Property(float)
    def hover_progress(self) -> float:
        return self._hover_progress

    @hover_progress.setter
    def hover_progress(self, value: float) -> None:
        self._hover_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def press_progress(self) -> float:
        return self._press_progress

    @press_progress.setter
    def press_progress(self, value: float) -> None:
        self._press_progress = float(value)
        self.update()

    def _animate_hover(self, target: float, duration: int = 150, easing=QEasingCurve.OutCubic) -> None:
        self._hover_anim.stop()
        if abs(self._hover_progress - target) < 1e-4:
            self._hover_progress = target
            self.update()
            return
        self._hover_anim.setDuration(duration)
        self._hover_anim.setEasingCurve(easing)
        self._hover_anim.setStartValue(self._hover_progress)
        self._hover_anim.setEndValue(target)
        self._hover_anim.start()

    def _animate_press(self, target: float, duration: int = 80, easing=QEasingCurve.OutCubic) -> None:
        self._press_anim.stop()
        if abs(self._press_progress - target) < 1e-4:
            self._press_progress = target
            self.update()
            return
        self._press_anim.setDuration(duration)
        self._press_anim.setEasingCurve(easing)
        self._press_anim.setStartValue(self._press_progress)
        self._press_anim.setEndValue(target)
        self._press_anim.start()

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------

    def _has_shadow_variant(self) -> bool:
        """仅对实体感变体（accent / subtle）启用轻量软阴影。"""
        return self._variant in ("accent", "subtle")

    def _radius(self, side: Optional[float] = None) -> float:
        """返回当前形状对应的圆角半径。

        Args:
            side: 可选的按钮可见边长；默认取控件宽度。

        Returns:
            圆形取边长一半，方形取 :data:`SQUARE_RADIUS`。
        """
        eff_side = float(self.width()) if side is None else float(side)
        if self._shape == "circle":
            return eff_side / 2.0
        return float(SQUARE_RADIUS)

    def _background_for_state(self, *, hovered: bool, pressed: bool) -> Optional[QColor]:
        """返回指定逻辑状态下的底色。"""
        if not self.isEnabled():
            if self._variant == "accent":
                return tm.alpha_of(tm.text, 6)
            return None
        checked = self.isChecked()

        if self._variant == "accent":
            if pressed:
                return QColor(tm.accent_active)
            if hovered:
                return QColor(tm.accent_hover)
            return QColor(tm.accent)

        if self._variant == "danger":
            if pressed:
                return tm.alpha_of(tm.danger, 22)
            if hovered or checked:
                return tm.alpha_of(tm.danger, 15)
            return None

        if self._variant == "subtle":
            if tm.is_dark_theme():
                if pressed:
                    return tm.alpha_of(tm.text, 10)
                if hovered:
                    return QColor(tm.hover_veil)
                return tm.alpha_of(tm.text, 5)
            # 浅色模式：与 StyledButton secondary 保持一致的清亮浅白底，
            # 避免低透明黑灰底透出底层软阴影而发灰发脏。
            if pressed:
                return QColor(243, 244, 246, 225)
            if hovered:
                return QColor(255, 255, 255, 245)
            return QColor(255, 255, 255, 218)

        # ghost
        if checked:
            return tm.accent_alpha(30)
        if pressed:
            return tm.alpha_of(tm.text, 10)
        if hovered:
            return QColor(tm.hover_veil)
        return None

    def _background(self) -> Optional[QColor]:
        """返回当前动画进度下的插值底色。"""
        if not self.isEnabled():
            return self._background_for_state(hovered=False, pressed=False)
        normal_bg = self._background_for_state(hovered=False, pressed=False)
        hover_bg = self._background_for_state(hovered=True, pressed=False)
        active_bg = self._background_for_state(hovered=self._hovered, pressed=True)
        if normal_bg is None and hover_bg is None and active_bg is None:
            return None
        hover_t = max(0.0, min(1.0, self._hover_progress))
        press_t = max(0.0, min(1.0, self._press_progress))
        base = lerp_color(normal_bg, hover_bg, hover_t)
        return lerp_color(base, active_bg, press_t)

    def _icon_color(self) -> QColor:
        """返回当前状态下的图标颜色。

        Returns:
            图标 QColor；禁用态使用 ``tm.text_disabled``。
        """
        if not self.isEnabled():
            return QColor(tm.text_disabled)
        if self._variant == "accent":
            return QColor(tm.readable_on(tm.accent))
        if self._variant == "danger":
            return QColor(tm.danger)
        if self.isChecked():
            return QColor(tm.accent_text)
        return QColor(tm.text)

    def paintEvent(self, event: QPaintEvent) -> None:
        """绘制软阴影、圆角底与线性图标（含三态过渡与像素级按压内缩）。

        Args:
            event: Qt 绘制事件。
        """
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing, True)
        enabled = self.isEnabled()
        is_dark = tm.is_dark_theme()
        hover_t = max(0.0, min(1.0, self._hover_progress)) if enabled else 0.0
        press_t = self._press_progress if enabled else 0.0

        # 为带阴影变体在固定尺寸内预留 2px 紧凑留白，确保阴影绝不被边界裁切
        pad = 2.0 if self._has_shadow_variant() else 0.0
        base_w = max(1.0, float(self.width()) - pad * 2.0)
        base_h = max(1.0, float(self.height()) - pad * 2.0)
        base_x = pad
        base_y = pad

        inset = compute_press_inset(
            base_w, base_h, press_t, allow_overshoot=(pad >= 0.5)
        )
        draw_rect = QRectF(
            base_x + inset,
            base_y + inset,
            max(1.0, base_w - inset * 2.0),
            max(1.0, base_h - inset * 2.0),
        )
        base_radius = self._radius(min(base_w, base_h))
        draw_radius = max(1.0, base_radius - max(0.0, inset) * 0.35)
        cx = draw_rect.center().x()
        cy = draw_rect.center().y()

        # 预烘焙软阴影（稳态尺寸查 LRU 缓存，动画期仅改透明度与缩放）
        if enabled and self._has_shadow_variant() and pad >= 1.5:
            press_sh_t = max(0.0, min(1.0, press_t))
            if self._variant == "accent":
                sh_color = QColor(0, 0, 0, 255)
                if is_dark:
                    sh_alpha = lerp_float(lerp_float(0.22, 0.28, hover_t), 0.10, press_sh_t)
                else:
                    sh_alpha = lerp_float(lerp_float(0.10, 0.14, hover_t), 0.05, press_sh_t)
                sh_offset_y = lerp_float(lerp_float(0.8, 1.2, hover_t), 0.4, press_sh_t)
            else:
                sh_color = QColor(0, 0, 0, 255)
                if is_dark:
                    sh_alpha = lerp_float(lerp_float(0.18, 0.24, hover_t), 0.10, press_sh_t)
                else:
                    sh_alpha = lerp_float(lerp_float(0.05, 0.08, hover_t), 0.03, press_sh_t)
                sh_offset_y = lerp_float(lerp_float(0.8, 1.1, hover_t), 0.4, press_sh_t)

            sw = int(round(base_w))
            sh = int(round(base_h))
            shadow_pm = render_soft_shadow(
                sw, sh, int(round(base_radius)), 4, sh_color, 4
            )
            if not shadow_pm.isNull():
                pad_eff = (shadow_pm.width() - sw) // 2
                painter.save()
                painter.setClipRect(self.rect())
                painter.setOpacity(sh_alpha)
                painter.translate(cx, cy + sh_offset_y)
                s_x = draw_rect.width() / base_w if base_w > 0 else 1.0
                s_y = draw_rect.height() / base_h if base_h > 0 else 1.0
                painter.scale(s_x, s_y)
                painter.drawPixmap(
                    int(round(-sw / 2.0 - pad_eff)),
                    int(round(-sh / 2.0 - pad_eff)),
                    shadow_pm,
                )
                painter.restore()

        background = self._background()
        if background is not None and background.alpha() > 0:
            painter.setPen(Qt.NoPen)
            painter.setBrush(background)
            painter.drawRoundedRect(draw_rect, draw_radius, draw_radius)
            # 实体感变体统一添加 1px 细描边，保持与 StyledButton 风格一致
            if enabled and self._variant == "accent":
                border_normal = derive_accent_border(
                    tm.accent, is_dark=is_dark, hovered=False
                )
                border_hover = derive_accent_border(
                    tm.accent_hover, is_dark=is_dark, hovered=True
                )
                border_color = lerp_color(border_normal, border_hover, hover_t)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(border_color, 1.0))
                painter.drawRoundedRect(
                    draw_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                    max(1.0, draw_radius - 0.5),
                    max(1.0, draw_radius - 0.5),
                )
                painter.setPen(Qt.NoPen)
            elif enabled and self._variant == "subtle":
                border_normal = (
                    tm.alpha_of(tm.mid, 24) if is_dark else QColor(0, 0, 0, 12)
                )
                border_hover = (
                    tm.alpha_of(tm.mid, 34) if is_dark else QColor(0, 0, 0, 20)
                )
                border_color = lerp_color(border_normal, border_hover, hover_t)
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(border_color, 1.0))
                painter.drawRoundedRect(
                    draw_rect.adjusted(0.5, 0.5, -0.5, -0.5),
                    max(1.0, draw_radius - 0.5),
                    max(1.0, draw_radius - 0.5),
                )
                painter.setPen(Qt.NoPen)

        if self._focus_visible and self.hasFocus() and enabled:
            ring_color = (
                QColor(255, 255, 255, 220)
                if self._variant == "accent"
                else QColor(tm.accent)
            )
            painter.setBrush(Qt.NoBrush)
            painter.setPen(QPen(ring_color, 2))
            ring_inset = 1.5
            painter.drawRoundedRect(
                draw_rect.adjusted(ring_inset, ring_inset, -ring_inset, -ring_inset),
                max(1.0, draw_radius - ring_inset),
                max(1.0, draw_radius - ring_inset),
            )
            painter.setPen(Qt.NoPen)

        content_scale = (
            max(0.90, min(1.04, (base_h - inset * 2.0) / base_h))
            if base_h > 0
            else 1.0
        )
        icon_side = self.ICON_SIZE[self._size] * content_scale
        icon_rect = QRectF(
            cx - icon_side / 2.0,
            cy - icon_side / 2.0,
            icon_side,
            icon_side,
        )
        render_icon(painter, self._icon, icon_rect, self._icon_color(), 1.8)
        painter.end()

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def mousePressEvent(self, event: object) -> None:
        if getattr(event, "button", lambda: None)() == Qt.LeftButton and self.isEnabled():
            self._pressed = True
            self._animate_press(1.0, 80, QEasingCurve.OutCubic)
        super().mousePressEvent(event)  # type: ignore[arg-type]

    def mouseReleaseEvent(self, event: object) -> None:
        if getattr(event, "button", lambda: None)() == Qt.LeftButton:
            self._pressed = False
            self._animate_press(0.0, 160, QEasingCurve.OutBack)
        super().mouseReleaseEvent(event)  # type: ignore[arg-type]

    def enterEvent(self, event: object) -> None:
        """悬停进入：记录状态并启动动画。

        Args:
            event: Qt 进入事件。
        """
        if self.isEnabled():
            self._hovered = True
            self._animate_hover(1.0, 150, QEasingCurve.OutCubic)
        super().enterEvent(event)  # type: ignore[arg-type]

    def leaveEvent(self, event: object) -> None:
        """悬停离开：记录状态并复位动画。

        Args:
            event: Qt 离开事件。
        """
        self._hovered = False
        self._pressed = False
        self._animate_hover(0.0, 180, QEasingCurve.OutCubic)
        self._animate_press(0.0, 140, QEasingCurve.OutCubic)
        super().leaveEvent(event)  # type: ignore[arg-type]

    def changeEvent(self, event: object) -> None:
        if getattr(event, "type", lambda: None)() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._hovered = False
            self._pressed = False
            self._focus_visible = False
            self._hover_anim.stop()
            self._press_anim.stop()
            self._hover_progress = 0.0
            self._press_progress = 0.0
            self.update()
        super().changeEvent(event)  # type: ignore[arg-type]

    def focusInEvent(self, event: object) -> None:
        """获得焦点时按焦点来源决定是否显示键盘焦点描边。

        仅 ``Tab`` / ``Shift+Tab`` / 快捷键等键盘焦点切换才显示描边；
        程序化落焦（``OtherFocusReason``）与鼠标点击（``MouseFocusReason``）
        不显示。

        Args:
            event: Qt 焦点事件（携带 ``reason()``）。
        """
        reason = getattr(event, "reason", lambda: None)()
        self._focus_visible = reason in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self.update()
        super().focusInEvent(event)  # type: ignore[arg-type]

    def focusOutEvent(self, event: object) -> None:
        """失去焦点时清除键盘焦点描边标记。

        Args:
            event: Qt 焦点事件。
        """
        self._focus_visible = False
        self.update()
        super().focusOutEvent(event)  # type: ignore[arg-type]

    def _on_theme_changed(self, _theme: str = "") -> None:
        """主题切换后重绘（颜色在绘制时取 ``tm`` 令牌）。

        Args:
            _theme: 新主题名（未使用）。
        """
        self.update()


__all__ = ["StyledIconButton", "SQUARE_RADIUS"]
