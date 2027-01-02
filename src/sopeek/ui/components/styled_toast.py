# -*- coding: utf-8 -*-
"""Styled Toast / Banner 通用通知组件。

支持两种展示模式：
- ``banner``：贴合容器底端横幅（如文件存储池网格/列表底端撤销栏），左侧图标 + 文本，
  右侧右对齐倒计时与操作按钮（撤销 / 关闭），从底端滑入滑出；
- ``floating``：贴合容器右下角的紧凑浮层通知卡片，从右侧滑入滑出。

设计要点：
- 内部操作按钮复用 :class:`components.styled_button.StyledButton`；
- 阴影复用 :func:`components.paint_utils.render_soft_shadow`（无 QGraphicsDropShadowEffect）；
- 色彩全部取自 ``ThemeManager``（``tm``）语义令牌，深浅模式与强调色自动同步；
- 倒计时基于 ``time.perf_counter()`` 墙钟与全局 ``frame_scheduler()`` 订阅，
  鼠标悬停自动暂停倒计时，移出后从剩余时长继续；
- 动画期间仅做几何位移（与可选透明度淡入淡出），受 ``is_animation_enabled`` 守卫。
"""

from __future__ import annotations

import math
import time
from typing import Callable, Optional

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QEvent,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRectF,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QEnterEvent,
    QFont,
    QFontMetrics,
    QPainter,
    QPainterPath,
    QPaintEvent,
    QPen,
)
from PySide6.QtWidgets import (
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QWidget,
)

from components.icon_utils import render_svg_icon
from components.paint_utils import render_soft_shadow
from components.styled_button import StyledButton
from sopeek._paths import icons_dir
from sopeek.core.managers.frame_scheduler import frame_scheduler
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.animation_settings import is_animation_enabled
from theme import tm


#: 支持的语义变体 → (图标默认名, 主题令牌属性名)
_VARIANT_META: dict[str, tuple[str, str]] = {
    "info": ("info", "info"),
    "success": ("check_mark", "accent"),
    "warning": ("warning", "warning"),
    "danger": ("trash", "danger"),
}

#: 动画默认时长（ms）
_ENTER_DURATION_MS = 220
_EXIT_DURATION_MS = 180
_REFLOW_DURATION_MS = 180
_SLIDE_DISTANCE_VERTICAL = 20
_SLIDE_DISTANCE_HORIZONTAL = 28

#: 阴影绘制参数（预烘焙软阴影，向四周留白）
_SHADOW_BLUR = 14
_SHADOW_OFFSET_Y = 4
_SHADOW_PAD = 8


class _ToastIconWidget(QWidget):
    """左侧圆形语义徽章图标（24×24，矢量 SVG 着色绘制）。"""

    def __init__(
        self,
        icon_name: str,
        token_name: str = "danger",
        parent: Optional[QWidget] = None,
    ) -> None:
        super().__init__(parent)
        self._icon_name = icon_name
        self._token_name = token_name
        self.setFixedSize(24, 24)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)

    def set_icon(self, icon_name: str, token_name: str) -> None:
        """更新图标名与主题令牌色。"""
        self._icon_name = icon_name
        self._token_name = token_name
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        if not painter.isActive():
            return
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            color = getattr(tm, self._token_name, tm.accent)
            dark = tm.is_dark_theme()
            bg = tm.alpha_of(color, 20 if dark else 14)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(bg)
            rect = QRectF(0.0, 0.0, float(self.width()), float(self.height()))
            painter.drawEllipse(rect)
            icon_rect = rect.adjusted(5.5, 5.5, -5.5, -5.5)
            render_svg_icon(painter, self._icon_name, icon_rect, color)
        finally:
            painter.end()


class _ElidedToastLabel(QLabel):
    """单行自动省略文本标签（防止超长文件名撑破横幅宽度）。"""

    def __init__(self, text: str = "", parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._full_text = str(text)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred
        )
        self.setMinimumWidth(40)
        font = QFont("Microsoft YaHei UI", 9)
        font.setWeight(QFont.Weight.Medium)
        self.setFont(font)
        self._update_elide()
        self.setToolTip(self._full_text)

    def full_text(self) -> str:
        """返回未省略的完整文案。"""
        return self._full_text

    def set_full_text(self, text: str) -> None:
        """设置完整文案并刷新省略显示与 tooltip。"""
        self._full_text = str(text)
        self.setToolTip(self._full_text)
        self._update_elide()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        self._update_elide()

    def _update_elide(self) -> None:
        avail = max(24, self.width() - 2)
        fm = QFontMetrics(self.font())
        elided = fm.elidedText(
            self._full_text, Qt.TextElideMode.ElideMiddle, avail
        )
        super().setText(elided)


class StyledToast(QWidget):
    """通用带倒计时与操作按钮的通知卡片 / 横幅。

    Signals:
        action_clicked: 用户点击右侧操作按钮（如「撤销」）时发射。
        dismissed: 通知完成退场关闭时发射（携带自身实例）。
    """

    action_clicked = Signal()
    dismissed = Signal(object)

    DEFAULT_HEIGHT = 44
    RADIUS = 8
    PROGRESS_HEIGHT = 3

    def __init__(
        self,
        message: str,
        *,
        variant: str = "danger",
        icon_name: Optional[str] = None,
        duration_ms: int = 5000,
        action_text: str = "",
        action_icon: str = "",
        show_close: bool = True,
        show_countdown: bool = True,
        pause_on_hover: bool = True,
        on_action: Optional[Callable[[], None]] = None,
        on_dismiss: Optional[Callable[[], None]] = None,
        parent: Optional[QWidget] = None,
    ) -> None:
        """初始化 StyledToast。

        Args:
            message: 主提示文案。
            variant: 语义变体（``info`` / ``success`` / ``warning`` / ``danger``）。
            icon_name: 覆盖默认 SVG 图标名（不含 ``.svg`` 后缀）。
            duration_ms: 自动关闭倒计时（毫秒）；``<= 0`` 表示不自动关闭。
            action_text: 右侧操作按钮文案（空串时不显示）。
            action_icon: 右侧操作按钮 SVG 图标路径。
            show_close: 是否显示右侧关闭按钮。
            show_countdown: 是否在操作按钮左侧显示剩余秒数。
            pause_on_hover: 鼠标悬停时是否暂停倒计时。
            on_action: 点击操作按钮时触发的回调（可选）。
            on_dismiss: 关闭完成（未触发 action 或已退场）时回调（可选）。
            parent: 父控件。
        """
        super().__init__(parent)
        self._variant = variant if variant in _VARIANT_META else "info"
        default_icon, token_name = _VARIANT_META[self._variant]
        self._icon_name = icon_name if icon_name is not None else default_icon
        self._token_name = token_name

        self._duration_ms = max(0, int(duration_ms))
        self._remaining_ms = float(self._duration_ms)
        self._countdown_started_at: Optional[float] = None
        self._paused = False
        self._pause_on_hover = bool(pause_on_hover)
        self._show_countdown = bool(show_countdown) and self._duration_ms > 0
        self._clock_subscribed = False
        self._high_rate_token = f"styled_toast.hr:{id(self)}"
        self._action_fired = False
        self._closing = False
        self._dismiss_emitted = False
        # 单发到期定时器：与 frame_scheduler 视觉刷新配合，确保即使帧时钟
        # 处于降频/停表宽限期也能准时触发自动收起。
        self._expiry_timer = QTimer(self)
        self._expiry_timer.setSingleShot(True)
        self._expiry_timer.timeout.connect(self._on_expiry_timeout)

        self._on_action = on_action
        self._on_dismiss = on_dismiss

        self._move_anim: Optional[QPropertyAnimation] = None
        self._fade_anim: Optional[QPropertyAnimation] = None
        self._fade_effect: Optional[QGraphicsOpacityEffect] = None
        self._pending_slide_hide = False

        self.setAttribute(Qt.WidgetAttribute.WA_Hover, True)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, False)
        self.setFixedHeight(self.DEFAULT_HEIGHT + _SHADOW_PAD)
        self.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )

        self._build_ui(
            message=message,
            action_text=action_text,
            action_icon=action_icon,
            show_close=show_close,
        )
        self._apply_theme()

        tm.theme_changed.connect(self._on_theme_changed)
        tm.colors_updated.connect(self._on_theme_changed)
        self.destroyed.connect(self._on_destroyed)

    def _build_ui(
        self,
        *,
        message: str,
        action_text: str,
        action_icon: str,
        show_close: bool,
    ) -> None:
        """构建横幅内部布局：左侧图标 + 文案，右侧倒计时 + 操作按钮 + 关闭按钮。"""
        row = QHBoxLayout(self)
        # 为底端倒计时条和四周软阴影留出内边距
        row.setContentsMargins(
            _SHADOW_PAD + 10,
            _SHADOW_PAD // 2,
            _SHADOW_PAD + 6,
            _SHADOW_PAD // 2 + self.PROGRESS_HEIGHT,
        )
        row.setSpacing(8)

        self._icon_widget = _ToastIconWidget(
            self._icon_name, self._token_name, self
        )
        row.addWidget(self._icon_widget, 0, Qt.AlignmentFlag.AlignVCenter)

        self._message_label = _ElidedToastLabel(message, self)
        row.addWidget(self._message_label, 1, Qt.AlignmentFlag.AlignVCenter)

        self._countdown_label: Optional[QLabel] = None
        if self._show_countdown:
            self._countdown_label = QLabel(self._format_countdown_text(), self)
            font = QFont("Microsoft YaHei UI", 8)
            self._countdown_label.setFont(font)
            self._countdown_label.setAlignment(
                Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
            )
            self._countdown_label.setFixedWidth(22)
            row.addWidget(
                self._countdown_label, 0, Qt.AlignmentFlag.AlignVCenter
            )

        self._action_btn: Optional[StyledButton] = None
        if action_text:
            self._action_btn = StyledButton(
                action_text,
                variant="secondary",
                size="sm",
                icon=action_icon,
                parent=self,
            )
            self._action_btn.setFixedHeight(26)
            self._action_btn.setCursor(Qt.CursorShape.PointingHandCursor)
            self._action_btn.clicked.connect(self._handle_action_clicked)
            row.addWidget(self._action_btn, 0, Qt.AlignmentFlag.AlignVCenter)

        self._close_btn: Optional[StyledButton] = None
        if show_close:
            close_icon = str(icons_dir() / "close.svg")
            self._close_btn = StyledButton(
                "",
                variant="ghost",
                size="sm",
                icon=close_icon,
                parent=self,
            )
            self._close_btn.setFixedSize(24, 24)
            self._close_btn.setToolTip("关闭提示")
            self._close_btn.setAccessibleName("关闭提示")
            self._close_btn.clicked.connect(self.dismiss)
            row.addWidget(self._close_btn, 0, Qt.AlignmentFlag.AlignVCenter)

    # ── 主题与绘制 ───────────────────────────────────────────────────────

    def _surface_rect(self) -> QRectF:
        """返回除去软阴影留白后的卡片本体矩形。"""
        half = _SHADOW_PAD / 2.0
        return QRectF(
            float(_SHADOW_PAD),
            half,
            max(1.0, float(self.width() - _SHADOW_PAD * 2)),
            max(1.0, float(self.height() - _SHADOW_PAD)),
        )

    def _on_destroyed(self, *_args) -> None:
        self._unsubscribe_clock()
        self._disconnect_theme_signals()

    def _disconnect_theme_signals(self) -> None:
        for sig in (tm.theme_changed, tm.colors_updated):
            try:
                sig.disconnect(self._on_theme_changed)
            except (RuntimeError, TypeError):
                pass

    def _on_theme_changed(self, *_args) -> None:
        try:
            self._apply_theme()
        except RuntimeError:
            self._disconnect_theme_signals()

    def _apply_theme(self) -> None:
        """按当前主题刷新文字颜色与图标。"""
        register_widget_qss(
            self._message_label,
            f"background: transparent; border: none; color: {tm.qss_color(tm.text)};",
        )
        if self._countdown_label is not None:
            register_widget_qss(
                self._countdown_label,
                (
                    "background: transparent; border: none;"
                    f"color: {tm.qss_color(tm.text_secondary)};"
                ),
            )
        self._icon_widget.set_icon(self._icon_name, self._token_name)
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:  # noqa: N802
        painter = QPainter(self)
        if not painter.isActive():
            return
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            card = self._surface_rect()
            radius = float(self.RADIUS)
            dark = tm.is_dark_theme()

            # 预烘焙柔和阴影（无 QGraphicsDropShadowEffect）
            shadow_color = QColor(0, 0, 0, 88 if dark else 26)
            shadow_pix = render_soft_shadow(
                int(round(card.width())),
                int(round(card.height())),
                int(round(radius)),
                _SHADOW_BLUR,
                shadow_color,
                _SHADOW_PAD,
            )
            if not shadow_pix.isNull():
                pad_eff = (shadow_pix.width() - int(round(card.width()))) / 2.0
                painter.drawPixmap(
                    int(round(card.left() - pad_eff)),
                    int(round(card.top() - pad_eff + _SHADOW_OFFSET_Y)),
                    shadow_pix,
                )

            # 主卡片底色：深色维持 surface 94%；浅色与 StyledDialog/菜单族统一为清亮高透白 + 12% 细边
            fill = tm.alpha_of(tm.surface, 94) if dark else tm.alpha_of(tm.white, 96)
            border = tm.alpha_of(tm.mid, 26) if dark else tm.alpha_of(tm.text, 12)

            painter.setPen(QPen(border, 1.0))
            painter.setBrush(fill)
            painter.drawRoundedRect(
                card.adjusted(0.5, 0.5, -0.5, -0.5), radius, radius
            )

            # 底部倒计时进度条（沿卡片圆角裁切）
            if self._duration_ms > 0:
                clip = QPainterPath()
                clip.addRoundedRect(
                    card.adjusted(1.0, 1.0, -1.0, -1.0),
                    max(0.0, radius - 1.0),
                    max(0.0, radius - 1.0),
                )
                painter.save()
                painter.setClipPath(clip)
                bar_y = card.bottom() - float(self.PROGRESS_HEIGHT)
                track_rect = QRectF(
                    card.left(), bar_y, card.width(), float(self.PROGRESS_HEIGHT)
                )
                painter.setPen(Qt.PenStyle.NoPen)
                painter.setBrush(tm.track_fill)
                painter.drawRect(track_rect)

                ratio = self.remaining_ratio()
                if ratio > 0.0:
                    fill_color = QColor(tm.accent)
                    fill_rect = QRectF(
                        card.left(),
                        bar_y,
                        card.width() * ratio,
                        float(self.PROGRESS_HEIGHT),
                    )
                    painter.setBrush(fill_color)
                    painter.drawRect(fill_rect)
                painter.restore()
        finally:
            painter.end()

    # ── 公开查询与控制 ───────────────────────────────────────────────────

    def message(self) -> str:
        """返回完整通知文案。"""
        return self._message_label.full_text()

    def is_closing(self) -> bool:
        """是否正在播放退场或已关闭。"""
        return self._closing

    def is_paused(self) -> bool:
        """当前倒计时是否因悬停暂停。"""
        return self._paused

    def remaining_ms(self) -> float:
        """返回当前剩余倒计时（毫秒）。"""
        if self._duration_ms <= 0:
            return 0.0
        if self._paused or self._countdown_started_at is None:
            return max(0.0, self._remaining_ms)
        elapsed_ms = (time.perf_counter() - self._countdown_started_at) * 1000.0
        return max(0.0, self._remaining_ms - elapsed_ms)

    def remaining_ratio(self) -> float:
        """返回当前剩余倒计时比例（0.0 ~ 1.0）。"""
        if self._duration_ms <= 0:
            return 0.0
        return max(0.0, min(1.0, self.remaining_ms() / float(self._duration_ms)))

    def action_button(self) -> Optional[StyledButton]:
        """返回操作按钮引用（供测试与外部定制）。"""
        return self._action_btn

    def close_button(self) -> Optional[StyledButton]:
        """返回关闭按钮引用（供测试与外部定制）。"""
        return self._close_btn

    def start_countdown(self) -> None:
        """启动倒计时（幂等，若已处于暂停/关闭或无时长则跳过）。"""
        if self._closing or self._duration_ms <= 0:
            return
        if self._paused:
            return
        self._countdown_started_at = time.perf_counter()
        self._expiry_timer.start(max(1, int(math.ceil(self._remaining_ms))))
        self._subscribe_clock()
        self._sync_countdown_label()

    def _on_expiry_timeout(self) -> None:
        """单发到期兜底：确保倒计时归零后准时收起。"""
        if self._closing or self._paused:
            return
        if self.remaining_ms() <= 2.0:
            self._unsubscribe_clock()
            self.dismiss()
        else:
            self._expiry_timer.start(max(1, int(math.ceil(self.remaining_ms()))))

    def _subscribe_clock(self) -> None:
        if self._clock_subscribed or self._closing or self._duration_ms <= 0:
            return
        self._clock_subscribed = True
        sched = frame_scheduler()
        sched.request_high_rate(self._high_rate_token)
        sched.subscribe(
            f"styled_toast.countdown:{id(self)}",
            self._tick_countdown,
            hz=None,
            priority=3,
            owner=self,
        )

    def _unsubscribe_clock(self) -> None:
        if not self._clock_subscribed:
            return
        self._clock_subscribed = False
        try:
            sched = frame_scheduler()
            sched.unsubscribe(f"styled_toast.countdown:{id(self)}")
            sched.release_high_rate(self._high_rate_token)
        except Exception:  # noqa: BLE001 - 清理阶段容错
            pass

    def _format_countdown_text(self) -> str:
        secs = max(0, int(math.ceil(self.remaining_ms() / 1000.0)))
        return f"{secs}s"

    def _sync_countdown_label(self) -> None:
        if self._countdown_label is not None:
            text = self._format_countdown_text()
            if self._countdown_label.text() != text:
                self._countdown_label.setText(text)

    def _tick_countdown(self) -> None:
        """帧时钟回调：以屏幕满刷更新进度条（局部脏区重绘）与秒数，到期触发退场。"""
        if self._closing or self._paused:
            self._unsubscribe_clock()
            return
        rem = self.remaining_ms()
        self._sync_countdown_label()
        # 仅重绘底部进度条脏区，满刷（120/240Hz）下避免重复整卡阴影合成
        card = self._surface_rect()
        bar_top = max(0, int(card.bottom()) - self.PROGRESS_HEIGHT - 2)
        self.update(0, bar_top, self.width(), self.height() - bar_top)
        if rem <= 0.0:
            self._unsubscribe_clock()
            self.dismiss()

    def _handle_action_clicked(self) -> None:
        """用户点击右侧操作按钮（如「撤销」）：只触发一次并立即收起。"""
        if self._closing or self._action_fired:
            return
        self._action_fired = True
        self._expiry_timer.stop()
        self._unsubscribe_clock()
        self.action_clicked.emit()
        if self._on_action is not None:
            self._on_action()
        self.dismiss()

    def dismiss(self, *, animated: bool = True) -> None:
        """关闭通知（幂等；退场动画完成后发射 :attr:`dismissed`）。"""
        if self._closing:
            return
        self._closing = True
        self._expiry_timer.stop()
        self._unsubscribe_clock()
        self._stop_animations()

        use_anim = bool(animated) and is_animation_enabled(
            "file_record_changes", default=True
        )
        if not use_anim or not self.isVisible():
            self._finish_dismiss()
            return

        axis = self.property("_slide_axis") or "vertical"
        start_pos = self.pos()
        if axis == "horizontal":
            end_pos = QPoint(
                start_pos.x() + _SLIDE_DISTANCE_HORIZONTAL, start_pos.y()
            )
        else:
            end_pos = QPoint(
                start_pos.x(), start_pos.y() + _SLIDE_DISTANCE_VERTICAL
            )

        self._ensure_fade_effect(1.0)
        self._move_anim = QPropertyAnimation(self, b"pos", self)
        self._move_anim.setDuration(_EXIT_DURATION_MS)
        self._move_anim.setStartValue(start_pos)
        self._move_anim.setEndValue(end_pos)
        self._move_anim.setEasingCurve(QEasingCurve.Type.InCubic)

        self._fade_anim = QPropertyAnimation(
            self._fade_effect, b"opacity", self
        )
        self._fade_anim.setDuration(_EXIT_DURATION_MS)
        self._fade_anim.setStartValue(self._fade_effect.opacity())
        self._fade_anim.setEndValue(0.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.InCubic)
        self._fade_anim.finished.connect(self._finish_dismiss)

        self._move_anim.start()
        self._fade_anim.start()

    def _finish_dismiss(self) -> None:
        self._stop_animations()
        self._disconnect_theme_signals()
        QTimer.singleShot(0, self, self._clear_fade_effect)
        self.hide()
        if not self._dismiss_emitted:
            self._dismiss_emitted = True
            if self._on_dismiss is not None and not self._action_fired:
                self._on_dismiss()
            self.dismissed.emit(self)

    # ── 进场/重排动画 ────────────────────────────────────────────────────

    def animate_in(
        self,
        target_pos: QPoint,
        *,
        axis: str = "vertical",
        animated: bool = True,
    ) -> None:
        """从偏移位置平滑滑入 *target_pos*。"""
        self.setProperty("_slide_axis", axis)
        self._stop_animations()
        use_anim = bool(animated) and is_animation_enabled(
            "file_record_changes", default=True
        )
        if not use_anim:
            self._clear_fade_effect()
            self.move(target_pos)
            self.show()
            self.raise_()
            self.start_countdown()
            return

        if axis == "horizontal":
            start_pos = QPoint(
                target_pos.x() + _SLIDE_DISTANCE_HORIZONTAL, target_pos.y()
            )
        else:
            start_pos = QPoint(
                target_pos.x(), target_pos.y() + _SLIDE_DISTANCE_VERTICAL
            )

        self.move(start_pos)
        self._ensure_fade_effect(0.0)
        self.show()
        self.raise_()

        self._move_anim = QPropertyAnimation(self, b"pos", self)
        self._move_anim.setDuration(_ENTER_DURATION_MS)
        self._move_anim.setStartValue(start_pos)
        self._move_anim.setEndValue(target_pos)
        self._move_anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        self._fade_anim = QPropertyAnimation(
            self._fade_effect, b"opacity", self
        )
        self._fade_anim.setDuration(_ENTER_DURATION_MS)
        self._fade_anim.setStartValue(0.0)
        self._fade_anim.setEndValue(1.0)
        self._fade_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        # 延迟到下一轮事件循环卸载效果，避免在动画 finished 信号内同步销毁目标对象
        self._fade_anim.finished.connect(
            lambda: QTimer.singleShot(0, self, self._clear_fade_effect)
        )

        self._move_anim.start()
        self._fade_anim.start()
        self.start_countdown()

    def animate_to_pos(self, target_pos: QPoint, *, animated: bool = True) -> None:
        """堆叠变化时平滑移动到新的目标坐标。"""
        if self._closing or self.pos() == target_pos:
            return
        use_anim = bool(animated) and is_animation_enabled(
            "file_record_changes", default=True
        )
        if self._move_anim is not None:
            self._move_anim.stop()
            self._move_anim = None
        if not use_anim:
            self.move(target_pos)
            return
        self._move_anim = QPropertyAnimation(self, b"pos", self)
        self._move_anim.setDuration(_REFLOW_DURATION_MS)
        self._move_anim.setStartValue(self.pos())
        self._move_anim.setEndValue(target_pos)
        self._move_anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        self._move_anim.start()

    def _ensure_fade_effect(self, initial_opacity: float) -> None:
        if self._fade_effect is None:
            self._fade_effect = QGraphicsOpacityEffect(self)
            self.setGraphicsEffect(self._fade_effect)
        self._fade_effect.setOpacity(max(0.0, min(1.0, float(initial_opacity))))

    def _clear_fade_effect(self) -> None:
        """稳态卸载 QGraphicsOpacityEffect，避免常态绘制走离屏合成。"""
        if self._fade_anim is not None:
            try:
                self._fade_anim.stop()
                self._fade_anim.deleteLater()
            except RuntimeError:
                pass
            self._fade_anim = None
        if self._fade_effect is not None:
            self._fade_effect = None
            try:
                # setGraphicsEffect(None) 会由 Qt 自动销毁旧效果对象，无需额外 deleteLater
                self.setGraphicsEffect(None)
            except RuntimeError:
                pass

    def _stop_animations(self) -> None:
        for attr in ("_move_anim", "_fade_anim"):
            anim = getattr(self, attr, None)
            if anim is not None:
                try:
                    if anim.state() == QAbstractAnimation.State.Running:
                        anim.stop()
                    anim.deleteLater()
                except RuntimeError:
                    pass
                setattr(self, attr, None)

    # ── 事件 ─────────────────────────────────────────────────────────────

    def enterEvent(self, event: QEnterEvent) -> None:  # noqa: N802
        if (
            self._pause_on_hover
            and not self._closing
            and self._duration_ms > 0
            and not self._paused
        ):
            self._remaining_ms = self.remaining_ms()
            self._countdown_started_at = None
            self._paused = True
            self._expiry_timer.stop()
            self._unsubscribe_clock()
            self._sync_countdown_label()
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event: QEvent) -> None:  # noqa: N802
        if self._paused and not self._closing and self._duration_ms > 0:
            self._paused = False
            self._countdown_started_at = time.perf_counter()
            self._expiry_timer.start(max(1, int(math.ceil(self._remaining_ms))))
            self._subscribe_clock()
            self._sync_countdown_label()
            self.update()
        super().leaveEvent(event)

    def hideEvent(self, event) -> None:  # noqa: N802
        self._expiry_timer.stop()
        self._unsubscribe_clock()
        super().hideEvent(event)

    def closeEvent(self, event) -> None:  # noqa: N802
        self._expiry_timer.stop()
        self._unsubscribe_clock()
        self._stop_animations()
        super().closeEvent(event)


class ToastHost:
    """挂载在任意父控件底部的非布局 Toast / Banner 堆叠控制器。

    直接管理挂在 *parent* 上的 :class:`StyledToast` 子控件（不使用额外全覆盖容器
    拦截鼠标事件），避免影响下方列表/网格的点击、框选与右键交互。

    Args:
        parent: 宿主控件（如 ``FilePoolLayout._content_area`` 或主窗口内容区）。
        mode: ``"banner"``（贴底自适应全宽横幅，垂直滑入）或
            ``"floating"``（右下角定宽卡片，水平滑入）。
        max_visible: 最多同时展示的通知条数（超出时提前收起最旧一条）。
        margin_x: 水平外边距（px）。
        margin_bottom: 底部外边距（px）。
        gap: 多条堆叠时的垂直间距（px）。
    """

    def __init__(
        self,
        parent: QWidget,
        *,
        mode: str = "banner",
        max_visible: int = 2,
        margin_x: int = 10,
        margin_bottom: int = 10,
        gap: int = 6,
    ) -> None:
        self._parent = parent
        self._mode = mode if mode in ("banner", "floating") else "banner"
        self._max_visible = max(1, int(max_visible))
        self._margin_x = max(0, int(margin_x))
        self._margin_bottom = max(0, int(margin_bottom))
        self._gap = max(0, int(gap))
        self._toasts: list[StyledToast] = []

    def active_toasts(self) -> list[StyledToast]:
        """返回当前未进入关闭流程的通知列表（自旧到新）。"""
        return [t for t in self._toasts if not t.is_closing()]

    def show_toast(
        self,
        message: str,
        *,
        variant: str = "danger",
        icon_name: Optional[str] = None,
        duration_ms: int = 5000,
        action_text: str = "",
        action_icon: str = "",
        show_close: bool = True,
        show_countdown: bool = True,
        pause_on_hover: bool = True,
        on_action: Optional[Callable[[], None]] = None,
        on_dismiss: Optional[Callable[[], None]] = None,
    ) -> StyledToast:
        """创建并展示一条新通知，自动推高旧通知并淘汰超限项。"""
        toast = StyledToast(
            message,
            variant=variant,
            icon_name=icon_name,
            duration_ms=duration_ms,
            action_text=action_text,
            action_icon=action_icon,
            show_close=show_close,
            show_countdown=show_countdown,
            pause_on_hover=pause_on_hover,
            on_action=on_action,
            on_dismiss=on_dismiss,
            parent=self._parent,
        )
        toast.dismissed.connect(self._on_toast_dismissed)
        self._toasts.append(toast)

        # 超出最大堆叠上限时，自动关闭最旧一条
        active = self.active_toasts()
        while len(active) > self._max_visible:
            oldest = active.pop(0)
            oldest.dismiss()

        width = self._compute_toast_width()
        toast.setFixedWidth(width)
        targets = self._compute_targets(width)
        target_pos = targets.get(toast, QPoint(self._margin_x, self._margin_bottom))

        # 其余活跃通知平滑上移让位
        for other in self.active_toasts():
            if other is toast:
                continue
            other.setFixedWidth(width)
            other_target = targets.get(other)
            if other_target is not None:
                other.animate_to_pos(other_target)
                other.raise_()

        axis = "vertical" if self._mode == "banner" else "horizontal"
        toast.animate_in(target_pos, axis=axis)
        return toast

    def reposition(self, *, animated: bool = False) -> None:
        """宿主尺寸变化时重新定位全部活跃通知。"""
        active = self.active_toasts()
        if not active:
            return
        width = self._compute_toast_width()
        targets = self._compute_targets(width)
        for toast in active:
            toast.setFixedWidth(width)
            target = targets.get(toast)
            if target is not None:
                if animated:
                    toast.animate_to_pos(target)
                else:
                    toast.move(target)
                toast.raise_()

    def dismiss_all(self, *, animated: bool = False) -> None:
        """立即或带动画关闭全部通知。"""
        for toast in list(self._toasts):
            toast.dismiss(animated=animated)

    def _compute_toast_width(self) -> int:
        pw = max(0, self._parent.width())
        if self._mode == "banner":
            # 预留左右边距（包括阴影留白自身抵消，视觉对齐内容区边缘）
            inner_w = pw - self._margin_x * 2 + _SHADOW_PAD * 2
            return max(180, inner_w)
        # floating 模式：右下角紧凑定宽卡片
        return max(260, min(400, pw - self._margin_x * 2 + _SHADOW_PAD * 2))

    def _compute_targets(self, width: int) -> dict[StyledToast, QPoint]:
        """计算各活跃通知的目标左上角（最新一条贴最底）。"""
        pw = max(0, self._parent.width())
        ph = max(0, self._parent.height())
        targets: dict[StyledToast, QPoint] = {}

        if self._mode == "banner":
            x = self._margin_x - _SHADOW_PAD
        else:
            x = pw - self._margin_x - width + _SHADOW_PAD

        cursor_bottom = ph - self._margin_bottom + _SHADOW_PAD // 2
        for toast in reversed(self.active_toasts()):
            h = toast.height()
            y = max(0, cursor_bottom - h)
            targets[toast] = QPoint(x, y)
            # 紧凑堆叠：减去阴影留白，使视觉卡片间距严格等于 self._gap
            cursor_bottom = y + _SHADOW_PAD - self._gap
        return targets

    def _on_toast_dismissed(self, toast: object) -> None:
        if toast in self._toasts:
            self._toasts.remove(toast)  # type: ignore[arg-type]
        try:
            toast.deleteLater()  # type: ignore[attr-defined]
        except RuntimeError:
            pass
        # 剩余通知平滑落位
        QTimer.singleShot(0, lambda: self.reposition(animated=True))
