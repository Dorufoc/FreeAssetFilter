"""Styled Scroll Area component - custom scrollbar with physics-based smooth scrolling,
input-specific adaptation (mouse wheel / precision touchpad / touch drag),
elastic boundary overscroll with synchronized scrollbar compression,
and non-linear tweening for scrollbar handle length changes.
"""

from __future__ import annotations

import math
import time
import weakref

from PySide6.QtCore import (
    Qt,
    QObject,
    QPropertyAnimation,
    Property,
    QEasingCurve,
    QEvent,
    QPoint,
    QPointF,
    QRectF,
    QSize,
    QTimer,
)
from PySide6.QtWidgets import (
    QScrollArea,
    QAbstractItemView,
    QAbstractSlider,
    QScroller,
    QScrollerProperties,
    QGraphicsEffect,
    QScrollBar,
    QWidget,
)
from PySide6.QtGui import QWheelEvent, QScrollEvent, QPainter, QPaintEvent

from theme import tm
from sopeek.utils.animation_settings import is_animation_enabled

try:
    from sopeek.core.managers.frame_scheduler import frame_scheduler as _frame_scheduler
except Exception:  # noqa: BLE001 - 独立环境回退 QTimer
    _frame_scheduler = None


__all__ = ["StyledScrollBar", "StyledScrollArea", "VerticalPaddingListViewMixin"]


# ---------------------------------------------------------------------------
# 物理与弹性数学工具
# ---------------------------------------------------------------------------

def _rubber_band(distance: float, limit: float, coeff: float = 0.55) -> float:
    """iOS 风格渐近橡皮筋阻尼映射：拉得越远阻力越大，渐近趋近 ``limit``。"""
    if limit <= 0.0 or abs(distance) < 1e-6:
        return 0.0
    sign = 1.0 if distance >= 0.0 else -1.0
    abs_d = abs(distance)
    mapped = (abs_d * coeff * limit) / (limit + coeff * abs_d)
    return sign * min(limit, mapped)


def _inverse_rubber_band(offset: float, limit: float, coeff: float = 0.55) -> float:
    """``_rubber_band`` 的反函数：由当前弹性偏移反推等效原始拉动距离。"""
    if limit <= 0.0 or abs(offset) < 1e-6:
        return 0.0
    sign = 1.0 if offset >= 0.0 else -1.0
    clamped = min(abs(offset), limit * 0.98)
    denom = max(1e-4, coeff * (limit - clamped))
    return sign * (clamped * limit) / denom


def _step_critically_damped_spring(
    pos: float,
    target: float,
    vel: float,
    omega: float,
    dt: float,
) -> tuple[float, float]:
    """临界阻尼弹簧的精确解析步进（任意帧率下无条件稳定、无内部过冲、C¹ 速度连续）。"""
    exp_term = math.exp(-omega * dt)
    x0 = pos - target
    c2 = vel + omega * x0
    new_pos = target + (x0 + c2 * dt) * exp_term
    new_vel = (vel - omega * c2 * dt) * exp_term
    return new_pos, new_vel


# ported from widgets/smooth_scroller.py
def _calculate_damped_elastic_offset(
    current_offset,
    previous_target_offset,
    direction,
    strength,
    minimum_strength,
    limit,
):
    direction = -1.0 if direction < 0 else 1.0
    current_abs = abs(float(current_offset)) if current_offset * direction > 0 else 0.0
    previous_target_abs = (
        abs(float(previous_target_offset)) if previous_target_offset * direction > 0 else 0.0
    )
    base_abs = min(float(limit), max(current_abs, previous_target_abs))
    if base_abs >= limit:
        return direction * float(limit)

    raw_strength = max(float(minimum_strength), float(strength))
    remaining_ratio = max(0.0, (float(limit) - base_abs) / float(limit))
    elastic_factor = max(0.08, remaining_ratio * remaining_ratio)
    target_abs = min(float(limit), base_abs + raw_strength * elastic_factor)
    return direction * target_abs


# ported from widgets/smooth_scroller.py
def _get_target_widget(widget):
    """获取需要抓取手势和监听滚轮的目标控件。"""
    if isinstance(widget, QScrollArea):
        return widget.viewport()
    if hasattr(widget, "viewport"):
        return widget.viewport()
    return widget


# ---------------------------------------------------------------------------
# 自定义滚动条：悬停变粗 + 边界弹性压缩 + 长度变化非线性补间
# ---------------------------------------------------------------------------

class StyledScrollBar(QScrollBar):
    """Custom themed scrollbar with self-drawn paint, hover expansion,
    elastic boundary compression, and smooth non-linear handle length tweening.

    Paint-only (no QSS). Colors from ``tm`` (ThemeManager).
    Handle expands from ``_bar_width`` to ``_hover_width`` on mouse hover.
    """

    #: 滑块长度变化补间动画时长（ms）
    _HANDLE_LENGTH_ANIM_MS: int = 220
    #: 防抖结算时滑块定位变化过渡动画时长（ms）
    _HANDLE_POS_ANIM_MS: int = 160
    #: 短时反复重算滚动范围时的尾沿防抖窗口（ms）
    _HANDLE_LENGTH_DEBOUNCE_MS: int = 110
    #: 两次范围变更间隔小于此值时判定为高频抖动，进入暂缓循环等待
    _HANDLE_BURST_HOLD_MS: int = 110
    #: 边界极限弹性状态下，滑块最大压缩比例（保留至少 52% 长度，避免细到不可见）
    _OVERSCROLL_MAX_SQUASH: float = 0.48
    #: 正常状态下滑块最小像素长度
    _MIN_HANDLE_SIZE: float = 30.0
    #: 边界弹性压缩状态下滑块允许的最低像素长度（保证长列表也能看到弹性挤压）
    _MIN_COMPRESSED_HANDLE_SIZE: float = 12.0

    def __init__(
        self,
        parent: QWidget | None = None,
        orientation: Qt.Orientation = Qt.Vertical,
    ) -> None:
        self._ready: bool = False
        super().__init__(orientation, parent)
        self.setAttribute(Qt.WA_StyledBackground, False)

        self._hovered: bool = False
        self._pressed: bool = False
        self._dragging: bool = False
        self._drag_offset: float = 0.0

        self._dpi_scale: float = 1.0

        self._bar_width: int = 4       # handle thickness in normal state
        self._hover_width: int = 6     # handle thickness on hover / press
        self._padding: int = 2         # right / bottom edge inset

        # ── 悬停粗细非线性缓动动画 ──
        self._anim_thickness: float = float(self._bar_width)
        self._thickness_anim = QPropertyAnimation(self, b"anim_thickness")
        self._thickness_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._thickness_anim.setDuration(120)

        # ── 条目数变化时的滑块长度非线性补间动画 ──
        self._anim_handle_length: float = 0.0
        self._target_handle_length: float = 0.0
        self._has_handle_length: bool = False
        self._last_track_size: float = 0.0
        self._handle_length_anim = QPropertyAnimation(self, b"anim_handle_length")
        self._handle_length_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._handle_length_anim.setDuration(self._HANDLE_LENGTH_ANIM_MS)

        # ── 范围反复重算防抖（前导响应 + 高频暂缓 + 交互立即刷新 + 尾沿过渡）──
        # 1) 空闲后首次变化立即平滑补间；
        # 2) 短时高频连续触发时进入暂缓态，完全冻结视觉长度与归一化位置，
        #    避免反复停启覆盖导致动画被截断、抖动或漂移；
        # 3) 暂缓期间若用户拖拽滑块或滚动内容，立即按最新范围刷新一次，
        #    若之后仍在高频抖动则再次进入暂缓循环等待；
        # 4) 静默满防抖窗口后，对长度与定位各做一次平滑 OutCubic 过渡落位。
        self._length_debounce_timer = QTimer(self)
        self._length_debounce_timer.setSingleShot(True)
        self._length_debounce_timer.setInterval(self._HANDLE_LENGTH_DEBOUNCE_MS)
        self._length_debounce_timer.timeout.connect(self._on_handle_length_debounce_timeout)
        self._last_range_change_ts: float = 0.0
        self._in_churn: bool = False
        self._pending_handle_sync: bool = False
        self._pinned_handle_length: float | None = None
        self._pinned_norm: float | None = None
        self._in_range_change: bool = False

        self._anim_handle_norm: float = 0.0
        self._last_visual_norm: float = 0.0
        self._has_handle_norm: bool = False
        self._handle_norm_anim = QPropertyAnimation(self, b"anim_handle_norm")
        self._handle_norm_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._handle_norm_anim.setDuration(self._HANDLE_POS_ANIM_MS)

        # ── 边界弹性压缩状态（与内容边界弹性位移逐帧同步）──
        # > 0 表示内容被拉过顶部/左端（滑块贴顶/贴左压缩）
        # < 0 表示内容被拉过底部/右端（滑块贴底/贴右压缩）
        self._overscroll_offset: float = 0.0
        self._overscroll_limit: float = 0.0

        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_Hover, True)  # 可靠悬停追踪，跨同级组件
        self._ready = True

    # ------------------------------------------------------------------
    # Animated thickness property (QPropertyAnimation target)
    # ------------------------------------------------------------------

    def _get_anim_thickness(self) -> float:
        return self._anim_thickness

    def _set_anim_thickness(self, val: float) -> None:
        self._anim_thickness = float(val)
        self.update()

    anim_thickness = Property(float, _get_anim_thickness, _set_anim_thickness)

    def _animate_thickness_to(self, target: int) -> None:
        """Smoothly animate handle thickness to *target* with OutCubic easing."""
        self._thickness_anim.stop()
        self._thickness_anim.setStartValue(self._anim_thickness)
        self._thickness_anim.setEndValue(float(target))
        self._thickness_anim.start()

    # ------------------------------------------------------------------
    # Animated handle length property (QPropertyAnimation target)
    # ------------------------------------------------------------------

    def _get_anim_handle_length(self) -> float:
        return self._anim_handle_length

    def _set_anim_handle_length(self, val: float) -> None:
        self._anim_handle_length = max(0.0, float(val))
        self.update()

    anim_handle_length = Property(float, _get_anim_handle_length, _set_anim_handle_length)

    def _get_anim_handle_norm(self) -> float:
        return self._anim_handle_norm

    def _set_anim_handle_norm(self, val: float) -> None:
        clamped = max(0.0, min(1.0, float(val)))
        self._anim_handle_norm = clamped
        self._last_visual_norm = clamped
        self.update()

    anim_handle_norm = Property(float, _get_anim_handle_norm, _set_anim_handle_norm)

    # ------------------------------------------------------------------
    # Public configuration & elastic overscroll binding
    # ------------------------------------------------------------------

    def configure(
        self,
        normal_width: int = 4,
        hover_width: int = 6,
        padding: int = 2,
    ) -> None:
        """Adjust visual metrics at runtime."""
        self._bar_width = max(1, normal_width)
        self._hover_width = max(1, hover_width)
        self._padding = max(0, padding)
        if not self._hovered and not self._pressed:
            self._anim_thickness = float(self._bar_width)
        self.update()

    def set_overscroll(self, offset: float, limit: float = 0.0) -> None:
        """同步内容边界弹性偏移，实时驱动滑块长度弹性压缩与贴边锚定。

        Args:
            offset: 内容弹性偏移量（px）。``> 0`` 贴顶/贴左，``< 0`` 贴底/贴右，``0`` 恢复常态。
            limit: 最大弹性位移上限（px），用于归一化压缩比例。
        """
        new_offset = float(offset)
        if abs(new_offset) < 0.05:
            new_offset = 0.0
        new_limit = max(0.0, float(limit))
        if (
            abs(new_offset - self._overscroll_offset) < 0.05
            and abs(new_limit - self._overscroll_limit) < 0.5
        ):
            return
        self._overscroll_offset = new_offset
        if new_limit > 0.0:
            self._overscroll_limit = new_limit
        elif new_offset == 0.0:
            self._overscroll_limit = 0.0
        self.update()

    # ------------------------------------------------------------------
    # Size hint — reserve 8-10 px for the hover hit-target
    # ------------------------------------------------------------------

    def sizeHint(self) -> QSize:
        if self.orientation() == Qt.Horizontal:
            return QSize(100, 8)
        return QSize(8, 100)

    # ------------------------------------------------------------------
    # Handle length tweening & elastic compression helpers
    # ------------------------------------------------------------------

    def _track_size(self) -> float:
        return float(self.height() if self.orientation() == Qt.Vertical else self.width())

    def _compute_target_handle_size(self) -> float:
        """根据当前 range / pageStep / 轨道长度计算理想滑块长度（不含边界压缩）。"""
        span = self.maximum() - self.minimum()
        if span <= 0:
            return 0.0
        track_size = self._track_size()
        if track_size <= 0.0:
            return 0.0
        page = max(1, self.pageStep())
        total = span + page
        ratio = page / total
        min_handle = min(self._MIN_HANDLE_SIZE, track_size)
        return max(min_handle, min(track_size, track_size * ratio))

    def _current_raw_norm(self) -> float:
        """计算当前真实值对应的归一化滚动位置（0.0–1.0）。"""
        span = self.maximum() - self.minimum()
        if span <= 0:
            return 0.0
        return max(0.0, min(1.0, (self.value() - self.minimum()) / span))

    def _current_visual_norm(self) -> float:
        """返回当前绘制使用的归一化滚动位置。"""
        if self._pinned_norm is not None:
            return self._pinned_norm
        if self._handle_norm_anim.state() == QPropertyAnimation.Running:
            return self._anim_handle_norm
        return self._current_raw_norm()

    def _animate_norm_from(self, start_norm: float, *, animate: bool) -> None:
        """将滑块定位从 ``start_norm`` 平滑过渡到当前真实归一化位置。"""
        target_norm = self._current_raw_norm()
        self._has_handle_norm = True
        if (
            not animate
            or not self.isVisible()
            or self._dragging
            or abs(target_norm - start_norm) < 0.004
            or not is_animation_enabled("smooth_scrolling", default=True)
        ):
            self._handle_norm_anim.stop()
            self._anim_handle_norm = target_norm
            self._last_visual_norm = target_norm
            return
        self._handle_norm_anim.stop()
        self._handle_norm_anim.setStartValue(max(0.0, min(1.0, start_norm)))
        self._handle_norm_anim.setEndValue(target_norm)
        self._last_visual_norm = max(0.0, min(1.0, start_norm))
        self._handle_norm_anim.start()

    def _clear_handle_debounce(self, *, stop_timer: bool = True) -> None:
        """清除滑块防抖锁定状态。"""
        if stop_timer and self._length_debounce_timer.isActive():
            self._length_debounce_timer.stop()
        self._in_churn = False
        self._last_range_change_ts = 0.0
        self._pending_handle_sync = False
        self._pinned_handle_length = None
        self._pinned_norm = None
        self._handle_norm_anim.stop()
        raw = self._current_raw_norm()
        self._anim_handle_norm = raw
        self._last_visual_norm = raw

    def _settle_pending_handle(self, *, animate: bool) -> None:
        """解除暂缓并按最终稳定范围执行一次长度与定位过渡结算。"""
        prev_norm = (
            self._pinned_norm
            if self._pinned_norm is not None
            else (
                self._anim_handle_norm
                if self._has_handle_norm
                else self._current_raw_norm()
            )
        )
        prev_len = self._pinned_handle_length
        self._pinned_handle_length = None
        self._pinned_norm = None
        self._pending_handle_sync = False
        if prev_len is not None and prev_len > 0.0:
            self._anim_handle_length = prev_len
        if self._ready:
            self._sync_handle_length(animate=animate)
            self._animate_norm_from(prev_norm, animate=animate)
            self.update()

    def flush_for_user_interaction(self, *, animate: bool = False) -> None:
        """用户在暂缓期间触发交互（拖拽滑块/滚动内容）时立即刷新一次。

        若之后仍持续收到高频范围变更，会重新进入暂缓循环等待。
        """
        if not self._ready:
            return
        was_pinned = (
            self._pending_handle_sync
            or self._pinned_handle_length is not None
            or self._pinned_norm is not None
        )
        if not was_pinned:
            if self._handle_norm_anim.state() == QPropertyAnimation.Running:
                self._handle_norm_anim.stop()
                self._anim_handle_norm = self._current_raw_norm()
            return
        # 立即结算一次长度与定位；保留 _last_range_change_ts 并重置观测窗口，
        # 以便若高频抖动仍在继续，下一次范围变更可再次进入暂缓循环等待。
        self._in_churn = False
        self._settle_pending_handle(animate=animate)
        self._length_debounce_timer.start()

    def notify_user_scroll(self) -> None:
        """通知滚动条用户主动滚动了关联的内容视图。"""
        self.flush_for_user_interaction(animate=False)

    def _on_handle_length_debounce_timeout(self) -> None:
        """防抖窗口静默结束：退出暂缓态并对长度与定位做一次平滑过渡结算。"""
        pending = self._pending_handle_sync
        self._in_churn = False
        if pending and self._ready:
            self._settle_pending_handle(animate=True)
        else:
            self._pinned_handle_length = None
            self._pinned_norm = None

    def _schedule_handle_length_sync(self) -> None:
        """范围/步长变化入口：空闲期前导立即响应，高频抖动期完全暂缓等待。"""
        if not self._ready:
            return
        now = time.monotonic()
        elapsed_ms = (
            (now - self._last_range_change_ts) * 1000.0
            if self._last_range_change_ts > 0.0
            else float("inf")
        )
        self._last_range_change_ts = now

        target = self._compute_target_handle_size()
        # 首次由不可滚变为可滚 / 变为不可滚 / 不可见 / 拖拽中：直接处理不暂缓
        if (
            target <= 0.0
            or not self._has_handle_length
            or not self.isVisible()
            or self._dragging
        ):
            self._clear_handle_debounce()
            self._sync_handle_length(animate=True)
            self._anim_handle_norm = self._current_raw_norm()
            self._has_handle_norm = True
            return

        in_burst = (
            self._in_churn
            or self._length_debounce_timer.isActive()
            or elapsed_ms <= self._HANDLE_BURST_HOLD_MS
        )
        if not in_burst:
            # 空闲期首次变化：从变更前的视觉位置前导平滑过渡，并开启防抖观测窗口
            prev_norm = (
                self._last_visual_norm
                if self._has_handle_norm
                else self._current_raw_norm()
            )
            self._pending_handle_sync = False
            self._sync_handle_length(animate=True)
            self._animate_norm_from(prev_norm, animate=True)
            self._length_debounce_timer.start()
            return

        # 高频抖动期：完全暂缓任何长度和定位刷新，锁定变更前最后一次视觉状态
        self._in_churn = True
        if self._pinned_handle_length is None:
            self._pinned_handle_length = (
                self._anim_handle_length
                if self._anim_handle_length > 0.0
                else self._compute_target_handle_size()
            )
        if self._handle_length_anim.state() == QPropertyAnimation.Running:
            self._handle_length_anim.stop()
        if self._pinned_norm is None:
            self._pinned_norm = (
                self._anim_handle_norm
                if self._handle_norm_anim.state() == QPropertyAnimation.Running
                else (
                    self._last_visual_norm
                    if self._has_handle_norm
                    else self._current_raw_norm()
                )
            )
        if self._handle_norm_anim.state() == QPropertyAnimation.Running:
            self._handle_norm_anim.stop()
            self._anim_handle_norm = self._pinned_norm
        self._pending_handle_sync = True
        self._length_debounce_timer.start()

    def _sync_handle_length(self, *, animate: bool) -> None:
        """同步滑块目标长度；条目数变化触发非线性补间，首次出现或容器缩放直接贴齐。"""
        if not self._ready:
            return

        target = self._compute_target_handle_size()
        if target <= 0.0:
            self._handle_length_anim.stop()
            self._has_handle_length = False
            self._anim_handle_length = 0.0
            self._target_handle_length = 0.0
            return

        if not self._has_handle_length:
            # 首次由不可滚变为可滚，直接落位避免从 0 闪烁拉长
            self._handle_length_anim.stop()
            self._has_handle_length = True
            self._anim_handle_length = target
            self._target_handle_length = target
            self._last_track_size = self._track_size()
            return

        if (
            animate
            and self._handle_length_anim.state() == QPropertyAnimation.Running
            and abs(target - self._target_handle_length) < 0.5
        ):
            return

        self._target_handle_length = target
        self._last_track_size = self._track_size()

        if (
            not animate
            or not self.isVisible()
            or self._dragging
            or abs(target - self._anim_handle_length) < 0.5
            or not is_animation_enabled("smooth_scrolling", default=True)
        ):
            self._handle_length_anim.stop()
            self._anim_handle_length = target
            self.update()
            return

        # 非线性补间（OutCubic）：从当前插值中的长度平滑过渡到新长度
        self._handle_length_anim.stop()
        self._handle_length_anim.setStartValue(self._anim_handle_length)
        self._handle_length_anim.setEndValue(target)
        self._handle_length_anim.start()

    def _apply_overscroll_compression(self, base_len: float, track_size: float) -> float:
        """在边界弹性状态下按偏移比例平滑压缩滑块长度。"""
        if abs(self._overscroll_offset) < 0.05 or track_size <= 0.0 or base_len <= 0.0:
            return base_len
        # 仅当滚动条确实处于对应边界时才施加压缩，防止反向脱离边界瞬间残留误压缩
        if self._overscroll_offset > 0.05 and self.value() > self.minimum():
            return base_len
        if self._overscroll_offset < -0.05 and self.value() < self.maximum():
            return base_len
        eff_limit = (
            self._overscroll_limit
            if self._overscroll_limit > 1.0
            else max(24.0, track_size * 0.14)
        )
        ratio = min(1.0, abs(self._overscroll_offset) / eff_limit)
        # 柔和的非线性挤压曲线：初入边界即有反馈，极限位置渐近收敛
        eased = 1.0 - (1.0 - ratio) * (1.0 - ratio)
        compressed = base_len * (1.0 - self._OVERSCROLL_MAX_SQUASH * eased)
        min_floor = min(
            base_len,
            max(self._MIN_COMPRESSED_HANDLE_SIZE, min(base_len * 0.52, 16.0)),
        )
        return max(min_floor, compressed)

    def _get_effective_handle_size(self) -> float:
        """返回当前视觉滑块长度（叠加长度补间 + 边界弹性压缩）。"""
        track_size = self._track_size()
        if self.maximum() <= self.minimum() or track_size <= 0.0:
            return 0.0

        if not self._has_handle_length:
            self._sync_handle_length(animate=False)

        min_handle = min(self._MIN_HANDLE_SIZE, track_size)
        base_len = (
            self._pinned_handle_length
            if self._pinned_handle_length is not None and self._pinned_handle_length > 0.0
            else self._anim_handle_length
        )
        if base_len <= 0.0:
            base_len = self._compute_target_handle_size()
        base_len = max(min_handle, min(track_size, base_len))
        return self._apply_overscroll_compression(base_len, track_size)

    def sliderChange(self, change: QAbstractSlider.SliderChange) -> None:
        is_range_change = change in (
            QAbstractSlider.SliderRangeChange,
            QAbstractSlider.SliderStepsChange,
        )
        if is_range_change:
            self._in_range_change = True
        try:
            super().sliderChange(change)
        finally:
            if is_range_change:
                self._in_range_change = False
        if not getattr(self, "_ready", False):
            return
        if is_range_change:
            self._schedule_handle_length_sync()
        elif change == QAbstractSlider.SliderValueChange and not self._in_range_change:
            # 用户主动滚动（非范围变更夹紧引起）立即刷新一次并更新最近视觉位置
            self.flush_for_user_interaction(animate=False)
            self._last_visual_norm = self._current_raw_norm()
            self._has_handle_norm = True

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if not getattr(self, "_ready", False):
            return
        track_size = self._track_size()
        if track_size <= 0.0:
            return
        self._clear_handle_debounce()
        if self._handle_length_anim.state() == QPropertyAnimation.Running and self._last_track_size > 0.0:
            # 正在长度补间时遇到容器缩放：按比例重映射当前值与目标值，不中断平滑感
            scale = track_size / self._last_track_size
            self._anim_handle_length = max(0.0, min(track_size, self._anim_handle_length * scale))
            self._last_track_size = track_size
            self._sync_handle_length(animate=True)
        else:
            self._sync_handle_length(animate=False)

    def hideEvent(self, event) -> None:
        super().hideEvent(event)
        if getattr(self, "_ready", False):
            self._clear_handle_debounce()
            if self.maximum() <= self.minimum():
                self._handle_length_anim.stop()
                self._has_handle_length = False

    # ------------------------------------------------------------------
    # Handle geometry helpers
    # ------------------------------------------------------------------

    def _get_handle_rect(self) -> QRectF:
        """Return the visual handle rectangle in widget coordinates.

        融合三项动态效果：
        1. ``_anim_thickness``：悬停/按下时的粗细缓动；
        2. ``_anim_handle_length``：条目数变化时的滑块长度非线性补间；
        3. ``_overscroll_offset``：边界弹性状态下的贴边锚定与长度压缩。

        使用 ``self.value()`` 而非 ``self.sliderPosition()``，保证程序/物理驱动
        ``value`` 时滑块位置逐帧准确同步。
        """
        span = self.maximum() - self.minimum()
        if span <= 0:
            return QRectF()

        track_size = self._track_size()
        if track_size <= 0.0:
            return QRectF()

        handle_size = self._get_effective_handle_size()
        handle_range = max(0.0, track_size - handle_size)
        thickness = self._anim_thickness

        norm = self._current_visual_norm()
        self._last_visual_norm = norm
        pos = max(0.0, min(handle_range, handle_range * norm))

        if self.orientation() == Qt.Vertical:
            x = self.width() - thickness - self._padding
            return QRectF(float(x), float(pos), float(thickness), float(handle_size))
        else:
            y = self.height() - thickness - self._padding
            return QRectF(float(pos), float(y), float(handle_size), float(thickness))

    def _value_from_pos(self, pos: float) -> int:
        """Map a mouse coordinate along the scroll axis to a slider value."""
        span = self.maximum() - self.minimum()
        if span <= 0:
            return self.minimum()

        track_size = self._track_size()
        handle_size = self._get_effective_handle_size()
        pixel_range = track_size - handle_size
        if pixel_range <= 0.0:
            return self.minimum()

        norm = (pos - handle_size / 2.0) / pixel_range
        value = self.minimum() + int(round(norm * span))
        return max(self.minimum(), min(value, self.maximum()))

    # ------------------------------------------------------------------
    # Paint — self-drawn rounded pill, no QSS
    # ------------------------------------------------------------------

    def paintEvent(self, event: QPaintEvent) -> None:
        if self.maximum() <= self.minimum():
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        painter.setPen(Qt.NoPen)

        handle_rect = self._get_handle_rect()
        if handle_rect.isEmpty():
            painter.end()
            return
        thickness = self._anim_thickness

        if self._pressed:
            color = tm.with_alpha(tm.mid, tm.scroll_handle_alphas[2])
        elif self._hovered:
            color = tm.with_alpha(tm.mid, tm.scroll_handle_alphas[1])
        else:
            # 浅色下 mid 40% 几乎不可见，token 按主题给三档 alpha（深色=历史值）
            color = tm.with_alpha(tm.mid, tm.scroll_handle_alphas[0])

        painter.setBrush(color)
        radius = thickness / 2.0
        painter.drawRoundedRect(handle_rect, radius, radius)
        painter.end()

    # ------------------------------------------------------------------
    # Hover tracking (WA_Hover + HoverEnter/HoverLeave — 可靠跨同级组件)
    # ------------------------------------------------------------------

    def event(self, event) -> bool:
        if event.type() == QEvent.HoverEnter:
            self._hovered = True
            self._animate_thickness_to(self._hover_width)
        elif event.type() == QEvent.HoverLeave:
            self._hovered = False
            if not self._pressed:
                self._animate_thickness_to(self._bar_width)
        return super().event(event)

    # ------------------------------------------------------------------
    # Mouse interaction — drag handle or click-track-to-jump
    # ------------------------------------------------------------------

    def mousePressEvent(self, event) -> None:
        if self.maximum() <= self.minimum():
            super().mousePressEvent(event)
            return
        if event.button() == Qt.LeftButton:
            # 暂缓期间用户点击/长按拖拽滑块：立即刷新一次最新长度与定位
            self.flush_for_user_interaction(animate=False)
            handle_rect = self._get_handle_rect()
            # 命中热区适当放宽横向/纵向便于抓握细长滑块
            hit_rect = handle_rect.adjusted(-4.0, -2.0, 4.0, 2.0)
            if hit_rect.contains(event.position()):
                if self.orientation() == Qt.Vertical:
                    self._drag_offset = event.position().y() - handle_rect.y()
                else:
                    self._drag_offset = event.position().x() - handle_rect.x()
                self._dragging = True
                self._pressed = True
                self._animate_thickness_to(self._hover_width)
            else:
                if self.orientation() == Qt.Vertical:
                    new_value = self._value_from_pos(event.position().y())
                else:
                    new_value = self._value_from_pos(event.position().x())
                self.setSliderPosition(new_value)
                self.update()
            event.accept()
        else:
            super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.LeftButton and self._dragging:
            self._dragging = False
            self._pressed = False
            self._animate_thickness_to(
                self._hover_width if self._hovered else self._bar_width
            )
            self.update()
        super().mouseReleaseEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._dragging and self.maximum() > self.minimum():
            span = self.maximum() - self.minimum()
            track_size = self._track_size()
            if self.orientation() == Qt.Vertical:
                mouse_pos = event.position().y() - self._drag_offset
            else:
                mouse_pos = event.position().x() - self._drag_offset

            handle_size = self._get_effective_handle_size()
            pixel_range = track_size - handle_size
            if pixel_range > 0.0:
                new_value = self.minimum() + (mouse_pos / pixel_range) * span
                clamped = max(self.minimum(), min(int(round(new_value)), self.maximum()))
                self.setSliderPosition(clamped)
                self.update()
            event.accept()
        else:
            super().mouseMoveEvent(event)


# ---------------------------------------------------------------------------
# 滚动区域：统一丝滑滚动入口 + 触摸手势配置 + 浮动滚动条绑定
# ---------------------------------------------------------------------------

class StyledScrollArea(QScrollArea):
    """Scroll area integrating StyledScrollBar, physics-based wheel/touchpad scrolling,
    elastic edge bounce, and tuned touch gestures.
    """

    # ------------------------------------------------------------------
    # Touch / QScroller 惯性与边界弹性配置档
    # ------------------------------------------------------------------
    DEFAULT_PROFILE = {
        "drag_velocity_smoothing": 0.84,
        "deceleration": 0.11,
        "maximum_velocity": 0.72,
        "accelerating_flick_maximum_time": 0.24,
        "accelerating_flick_speedup_factor": 1.15,
        "overshoot_drag_resistance": 0.38,
        "overshoot_drag_distance": 0.16,
        "overshoot_scroll_distance": 0.11,
        "overshoot_scroll_time": 0.38,
        "drag_start_distance": 0.004,
        "frame_rate": QScrollerProperties.Standard,
    }

    IOS_LIKE_PROFILE = {
        "drag_velocity_smoothing": 0.90,
        "deceleration": 0.08,
        "maximum_velocity": 0.80,
        "accelerating_flick_maximum_time": 0.26,
        "accelerating_flick_speedup_factor": 1.18,
        "overshoot_drag_resistance": 0.35,
        "overshoot_drag_distance": 0.20,
        "overshoot_scroll_distance": 0.14,
        "overshoot_scroll_time": 0.42,
        "drag_start_distance": 0.0035,
        "frame_rate": QScrollerProperties.Standard,
    }

    QUICK_PROFILE = {
        "drag_velocity_smoothing": 0.68,
        "deceleration": 0.17,
        "maximum_velocity": 0.85,
        "accelerating_flick_maximum_time": 0.18,
        "accelerating_flick_speedup_factor": 1.20,
        "overshoot_drag_resistance": 0.45,
        "overshoot_drag_distance": 0.12,
        "overshoot_scroll_distance": 0.09,
        "overshoot_scroll_time": 0.30,
        "drag_start_distance": 0.004,
        "frame_rate": QScrollerProperties.Standard,
    }

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Install StyledScrollBar for both orientations
        self.setVerticalScrollBar(StyledScrollBar(self))
        self.setHorizontalScrollBar(StyledScrollBar(self, orientation=Qt.Horizontal))
        self.setVerticalScrollBarPolicy(Qt.ScrollBarAsNeeded)
        self.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # Smooth scrolling via fine-grained step (QScrollArea does not inherit QAbstractItemView)
        self.verticalScrollBar().setSingleStep(1)
        self.horizontalScrollBar().setSingleStep(1)
        self._scroller_initialized = False

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._scroller_initialized:
            self._scroller_initialized = True
            StyledScrollArea.apply_to(
                self,
                enable_mouse_drag=False,
                profile=self.DEFAULT_PROFILE,
            )

    @staticmethod
    def bind_scrollbar(widget: QWidget, scrollbar: StyledScrollBar | None) -> None:
        """将外置浮动 ``StyledScrollBar`` 绑定到滚动控件，使其同步接收边界弹性状态。"""
        if widget is None or scrollbar is None:
            return
        target = _get_target_widget(widget)
        bound = getattr(target, "_bound_styled_scrollbars", None)
        if bound is None:
            bound = []
            target._bound_styled_scrollbars = bound
        # 清理已销毁的弱引用并去重
        alive = []
        already = False
        for ref in bound:
            sb = ref()
            if sb is not None:
                alive.append(ref)
                if sb is scrollbar:
                    already = True
        if not already:
            alive.append(weakref.ref(scrollbar))
        target._bound_styled_scrollbars = alive

        wheel_filter = getattr(target, "_smooth_wheel_filter", None)
        if wheel_filter is not None and hasattr(wheel_filter, "bind_scrollbar"):
            wheel_filter.bind_scrollbar(scrollbar)

    @staticmethod
    def apply_to(
        widget: QWidget,
        enable_mouse_drag: bool = False,
        profile: dict | None = None,
        wheel_step_scale: float = 1.0,
        vertical_scrollbar: StyledScrollBar | None = None,
        horizontal_scrollbar: StyledScrollBar | None = None,
    ) -> QScroller | None:
        """Apply smooth scrolling and touch gestures to any widget.

        Ported from ``SmoothScroller.apply()`` in widgets/smooth_scroller.py.
        """
        target = _get_target_widget(widget)
        scroller = QScroller.scroller(target)

        if vertical_scrollbar is not None:
            StyledScrollArea.bind_scrollbar(widget, vertical_scrollbar)
        if horizontal_scrollbar is not None:
            StyledScrollArea.bind_scrollbar(widget, horizontal_scrollbar)

        if not is_animation_enabled("smooth_scrolling", default=True):
            try:
                QScroller.ungrabGesture(target)
            except RuntimeError:
                pass
            wheel_filter = getattr(target, "_smooth_wheel_filter", None)
            if wheel_filter is not None:
                if hasattr(wheel_filter, "stop"):
                    wheel_filter.stop()
                content_overscroll = getattr(wheel_filter, "_content_overscroll", None)
                if content_overscroll is not None:
                    content_overscroll.reset()
                try:
                    target.removeEventFilter(wheel_filter)
                except RuntimeError:
                    pass
                target._smooth_wheel_filter = None
            return scroller

        QScroller.grabGesture(target, QScroller.TouchGesture)
        if enable_mouse_drag:
            QScroller.grabGesture(target, QScroller.LeftMouseButtonGesture)

        StyledScrollArea._apply_scroller_profile(
            scroller, profile or StyledScrollArea.DEFAULT_PROFILE
        )
        StyledScrollArea._install_wheel_filter_to(
            target, widget, wheel_step_scale=wheel_step_scale
        )

        # 把此前已预绑定的外置浮动滚动条同步到 filter
        wheel_filter = getattr(target, "_smooth_wheel_filter", None)
        bound = getattr(target, "_bound_styled_scrollbars", None)
        if wheel_filter is not None and bound:
            for ref in bound:
                sb = ref()
                if sb is not None:
                    wheel_filter.bind_scrollbar(sb)

        return scroller

    @staticmethod
    def apply_to_scroll_area(
        scroll_area: QScrollArea,
        enable_mouse_drag: bool = False,
        profile: dict | None = None,
    ) -> QScrollArea | None:
        """Apply smooth scrolling and touch gestures to an existing QScrollArea."""
        if not isinstance(scroll_area, QScrollArea):
            return None
        if isinstance(scroll_area, QAbstractItemView):
            scroll_area.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
            scroll_area.setVerticalScrollMode(QAbstractItemView.ScrollPerPixel)
        else:
            if scroll_area.horizontalScrollBar() is not None:
                scroll_area.horizontalScrollBar().setSingleStep(1)
            if scroll_area.verticalScrollBar() is not None:
                scroll_area.verticalScrollBar().setSingleStep(1)
        StyledScrollArea.apply_to(scroll_area, enable_mouse_drag, profile=profile)
        return scroll_area

    # ------------------------------------------------------------------
    # Internal helpers (ported from SmoothScroller private methods)
    # ------------------------------------------------------------------

    @staticmethod
    def _apply_scroller_profile(scroller: QScroller, profile: dict) -> None:
        """Apply scroller property profile to a QScroller."""
        default = StyledScrollArea.DEFAULT_PROFILE
        props = scroller.scrollerProperties()

        props.setScrollMetric(
            QScrollerProperties.DragVelocitySmoothingFactor,
            profile.get("drag_velocity_smoothing", default["drag_velocity_smoothing"]),
        )
        props.setScrollMetric(
            QScrollerProperties.DecelerationFactor,
            profile.get("deceleration", default["deceleration"]),
        )
        props.setScrollMetric(
            QScrollerProperties.MaximumVelocity,
            profile.get("maximum_velocity", default["maximum_velocity"]),
        )
        props.setScrollMetric(
            QScrollerProperties.AcceleratingFlickMaximumTime,
            profile.get(
                "accelerating_flick_maximum_time",
                default["accelerating_flick_maximum_time"],
            ),
        )
        props.setScrollMetric(
            QScrollerProperties.AcceleratingFlickSpeedupFactor,
            profile.get(
                "accelerating_flick_speedup_factor",
                default["accelerating_flick_speedup_factor"],
            ),
        )
        props.setScrollMetric(
            QScrollerProperties.OvershootDragResistanceFactor,
            profile.get("overshoot_drag_resistance", default["overshoot_drag_resistance"]),
        )
        props.setScrollMetric(
            QScrollerProperties.OvershootDragDistanceFactor,
            profile.get("overshoot_drag_distance", default["overshoot_drag_distance"]),
        )
        props.setScrollMetric(
            QScrollerProperties.OvershootScrollDistanceFactor,
            profile.get("overshoot_scroll_distance", default["overshoot_scroll_distance"]),
        )
        props.setScrollMetric(
            QScrollerProperties.OvershootScrollTime,
            profile.get("overshoot_scroll_time", default["overshoot_scroll_time"]),
        )
        props.setScrollMetric(
            QScrollerProperties.DragStartDistance,
            profile.get("drag_start_distance", default["drag_start_distance"]),
        )
        props.setScrollMetric(
            QScrollerProperties.FrameRate,
            profile.get("frame_rate", default["frame_rate"]),
        )
        # 启用双向弹性边界策略（内容超出时才允许边界拉出）
        props.setScrollMetric(
            QScrollerProperties.VerticalOvershootPolicy,
            QScrollerProperties.OvershootWhenScrollable,
        )
        props.setScrollMetric(
            QScrollerProperties.HorizontalOvershootPolicy,
            QScrollerProperties.OvershootWhenScrollable,
        )

        scroller.setScrollerProperties(props)

    @staticmethod
    def _install_wheel_filter_to(
        target: QWidget,
        host_widget: QWidget,
        wheel_step_scale: float = 1.0,
    ) -> None:
        """Install wheel smooth filter on the target widget."""
        if hasattr(target, "_smooth_wheel_filter") and target._smooth_wheel_filter:
            return
        target._smooth_wheel_filter = _WheelSmoothScrollFilter(
            host_widget, target, wheel_step_scale=wheel_step_scale
        )
        target.installEventFilter(target._smooth_wheel_filter)

    def _install_wheel_filter(self, target: QWidget) -> None:
        """Install wheel smooth filter using self as the host widget."""
        StyledScrollArea._install_wheel_filter_to(target, self)


# ---------------------------------------------------------------------------
# 内容边界弹性绘制效果与控制器
# ---------------------------------------------------------------------------

# ported from widgets/smooth_scroller.py
class _ContentOverscrollEffect(QGraphicsEffect):
    """只在边界回弹期间临时平移目标控件的绘制结果，不改变真实滚动值或布局。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._offset = QPointF(0.0, 0.0)

    def set_offset(self, x=0.0, y=0.0):
        new_offset = QPointF(float(x), float(y))
        if (
            abs(new_offset.x() - self._offset.x()) < 0.05
            and abs(new_offset.y() - self._offset.y()) < 0.05
        ):
            return
        self._offset = new_offset
        self.update()

    @staticmethod
    def _split_source_pixmap_result(source_pixmap_result):
        if isinstance(source_pixmap_result, tuple):
            return source_pixmap_result
        return source_pixmap_result, QPoint(0, 0)

    def draw(self, painter):
        pixmap, source_offset = self._split_source_pixmap_result(
            self.sourcePixmap(Qt.LogicalCoordinates)
        )
        if pixmap.isNull():
            return
        painter.drawPixmap(QPointF(source_offset) + self._offset, pixmap)


# ported from widgets/smooth_scroller.py
class _ElasticContentOverscrollController(QObject):
    """管理滚动内容本身的边界弹性位移，并同步通知关联的 ``StyledScrollBar``。"""

    def __init__(self, target_widget, duration=380, dpi_scale=None):
        super().__init__(target_widget)
        self._target_widget = target_widget
        self._dpi_scale = 1.0
        self._offset_x: float = 0.0
        self._offset_y: float = 0.0
        self._offset_value: float = 0.0
        self._target_offset_value: float = 0.0
        self._orientation = Qt.Vertical
        self._effect: _ContentOverscrollEffect | None = None
        self._bound_scrollbars: list[weakref.ref[StyledScrollBar]] = []
        self._scrollbar_resolver = None

        if dpi_scale is not None:
            self._dpi_scale = dpi_scale

        self._animation = QPropertyAnimation(self, b"_offset")
        self._animation.setDuration(duration)
        self._animation.setEasingCurve(QEasingCurve.OutCubic)
        self._animation.finished.connect(self._release_effect_if_idle)

    def set_scrollbar_resolver(self, resolver) -> None:
        """设置按方向解析主滚动条的回调（用于自动联动内置 ``StyledScrollBar``）。"""
        self._scrollbar_resolver = resolver

    def bind_scrollbar(self, scrollbar: StyledScrollBar | None) -> None:
        """绑定外部浮动 ``StyledScrollBar``，同步接收边界弹性位移。"""
        if scrollbar is None:
            return
        alive: list[weakref.ref[StyledScrollBar]] = []
        exists = False
        for ref in self._bound_scrollbars:
            sb = ref()
            if sb is not None:
                alive.append(ref)
                if sb is scrollbar:
                    exists = True
        if not exists:
            alive.append(weakref.ref(scrollbar))
        self._bound_scrollbars = alive

    def _notify_scrollbars(self, orientation: Qt.Orientation, offset: float, limit: float) -> None:
        notified: set[int] = set()
        if callable(self._scrollbar_resolver):
            try:
                bar = self._scrollbar_resolver(orientation)
            except Exception:  # noqa: BLE001
                bar = None
            if isinstance(bar, StyledScrollBar):
                bar.set_overscroll(offset, limit)
                notified.add(id(bar))

        alive: list[weakref.ref[StyledScrollBar]] = []
        for ref in self._bound_scrollbars:
            sb = ref()
            if sb is None:
                continue
            alive.append(ref)
            if sb.orientation() == orientation and id(sb) not in notified:
                sb.set_overscroll(offset, limit)
                notified.add(id(sb))
        self._bound_scrollbars = alive

    def _get_offset(self):
        return self._offset_value

    def _set_offset(self, offset):
        new_offset = float(offset)
        if abs(new_offset) < 0.05:
            new_offset = 0.0
        if new_offset != 0.0 and abs(new_offset - self._offset_value) < 0.15:
            return

        self._offset_value = new_offset
        if self._orientation == Qt.Vertical:
            self._offset_y = new_offset
            self._offset_x = 0.0
            limit = self._get_overscroll_limit(Qt.Vertical)
            self._notify_scrollbars(Qt.Vertical, new_offset, limit)
        else:
            self._offset_x = new_offset
            self._offset_y = 0.0
            limit = self._get_overscroll_limit(Qt.Horizontal)
            self._notify_scrollbars(Qt.Horizontal, new_offset, limit)

        if self._ensure_effect():
            self._effect.set_offset(self._offset_x, self._offset_y)

    _offset = Property(float, fget=_get_offset, fset=_set_offset)

    def _ensure_effect(self):
        if self._target_widget is None:
            return False

        try:
            current_effect = self._target_widget.graphicsEffect()
        except RuntimeError:
            return False
        if current_effect is not None and current_effect is not self._effect:
            return False

        if self._effect is None:
            self._effect = _ContentOverscrollEffect(self._target_widget)

        if current_effect is None:
            self._target_widget.setGraphicsEffect(self._effect)

        return True

    def _release_effect_if_idle(self):
        if abs(self._offset_x) >= 0.05 or abs(self._offset_y) >= 0.05:
            return
        self._offset_value = 0.0
        self._offset_x = 0.0
        self._offset_y = 0.0
        self._target_offset_value = 0.0
        if self._target_widget is not None:
            try:
                if self._target_widget.graphicsEffect() is self._effect:
                    self._target_widget.setGraphicsEffect(None)
            except RuntimeError:
                pass
        self._effect = None
        self._notify_scrollbars(Qt.Vertical, 0.0, 0.0)
        self._notify_scrollbars(Qt.Horizontal, 0.0, 0.0)

    def _get_overscroll_limit(self, orientation):
        if self._target_widget is None:
            return 0.0

        try:
            rect = self._target_widget.rect()
        except RuntimeError:
            return 0.0
        if rect.isEmpty():
            return 0.0

        available_length = rect.height() if orientation == Qt.Vertical else rect.width()
        if available_length <= 0:
            return 0.0

        return max(
            12.0 * self._dpi_scale,
            min(56.0 * self._dpi_scale, available_length * 0.14),
        )

    def set_direct_overscroll(
        self,
        offset_x: float = 0.0,
        offset_y: float = 0.0,
        limit_x: float | None = None,
        limit_y: float | None = None,
    ) -> None:
        """由物理步进器或触摸 ``QScrollEvent`` 直接驱动双轴弹性偏移。"""
        if self._animation.state() == QPropertyAnimation.Running:
            self._animation.stop()

        ox = 0.0 if abs(offset_x) < 0.05 else float(offset_x)
        oy = 0.0 if abs(offset_y) < 0.05 else float(offset_y)
        self._offset_x = ox
        self._offset_y = oy
        self._offset_value = oy if abs(oy) >= abs(ox) else ox

        lim_y = (
            float(limit_y)
            if limit_y is not None and limit_y > 0.0
            else self._get_overscroll_limit(Qt.Vertical)
        )
        lim_x = (
            float(limit_x)
            if limit_x is not None and limit_x > 0.0
            else self._get_overscroll_limit(Qt.Horizontal)
        )

        if ox == 0.0 and oy == 0.0:
            self._release_effect_if_idle()
            return

        if self._ensure_effect():
            self._effect.set_offset(ox, oy)
        self._notify_scrollbars(Qt.Vertical, oy, lim_y)
        self._notify_scrollbars(Qt.Horizontal, ox, lim_x)

    def reset(self):
        self._animation.stop()
        self._target_offset_value = 0.0
        self._offset_value = 0.0
        self._offset_x = 0.0
        self._offset_y = 0.0
        if self._effect is not None:
            try:
                self._effect.set_offset(0.0, 0.0)
            except RuntimeError:
                pass
        if self._target_widget is not None:
            try:
                if self._target_widget.graphicsEffect() is self._effect:
                    self._target_widget.setGraphicsEffect(None)
            except RuntimeError:
                pass
        self._effect = None
        self._notify_scrollbars(Qt.Vertical, 0.0, 0.0)
        self._notify_scrollbars(Qt.Horizontal, 0.0, 0.0)

    def trigger(self, orientation, boundary_direction, strength=1.0):
        """单次弹性回弹触发接口（保留向后兼容）。

        boundary_direction: -1 表示顶端/左端，1 表示底端/右端。
        内容需要朝相反方向位移，形成被拉出边界后的回弹感。
        """
        if not is_animation_enabled("smooth_scrolling", default=True):
            self.reset()
            return False

        limit = self._get_overscroll_limit(orientation)
        if limit <= 0:
            return False

        self._orientation = orientation
        direction = -1.0 if boundary_direction < 0 else 1.0
        target_offset = _calculate_damped_elastic_offset(
            self._offset_value,
            self._target_offset_value,
            -direction,
            strength,
            6.0 * self._dpi_scale,
            limit,
        )
        self._target_offset_value = target_offset

        if not self._ensure_effect():
            return False

        self._animation.stop()
        self._animation.setStartValue(self._offset_value)
        self._animation.setKeyValueAt(0.36, target_offset)
        self._animation.setEndValue(0.0)
        self._animation.start()
        return True


# ---------------------------------------------------------------------------
# 单轴滚动物理状态机（滚轮 / 触摸板 / 惯性 / 边界弹性）
# ---------------------------------------------------------------------------

class _ScrollAxisPhysics:
    """单轴物理滚动模型。

    针对不同输入源采用差异化物理规律：
    - ``wheel``（鼠标滚轮）：临界阻尼弹簧追随累积目标，连滚自然加速、反向即时刹车，
      高速撞边界或边界继续滚轮时能量转入弹性弹簧。
    - ``touchpad_drag``（触摸板双指接触中）：1:1 零延迟跟手，越界时按橡皮筋阻尼拉出，
      实时估算手指速度（EWMA）。
    - ``touchpad_coast``（触摸板离手惯性）：精确指数黏性阻尼滑行，撞边界时残余动量
      转为边界弹性回弹。
    - 边界弹性回弹：临界阻尼弹簧平滑收拢至 0，与内容偏移及滚动条压缩逐帧联动。
    """

    #: 滚轮临界阻尼弹簧角频率（rad/s）：响应利落且尾部丝滑无内部过冲
    WHEEL_OMEGA: float = 16.5
    #: 边界弹性回弹角频率（rad/s）：柔和而有韧性的回弹手感
    OVERSCROLL_OMEGA: float = 14.0
    #: 触摸板惯性黏性阻尼系数（1/s）：接近 iOS / macOS 触控板滑行衰减
    TOUCHPAD_FRICTION: float = 4.2
    #: 触摸板无 ScrollEnd 信号时的离手判定超时（秒）
    TOUCHPAD_RELEASE_TIMEOUT: float = 0.068
    #: 静止判定阈值
    POS_EPSILON: float = 0.25
    VEL_EPSILON: float = 4.0
    OVERSCROLL_EPSILON: float = 0.15
    OVERSCROLL_VEL_EPSILON: float = 2.0

    def __init__(self, orientation: Qt.Orientation) -> None:
        self.orientation: Qt.Orientation = orientation
        self.mode: str = "idle"  # idle | wheel | touchpad_drag | touchpad_coast
        self.pos: float = 0.0
        self.target: float = 0.0
        self.vel: float = 0.0
        self.overscroll: float = 0.0
        self.overscroll_vel: float = 0.0
        self.raw_overscroll_pull: float = 0.0
        self.last_input_time: float = 0.0
        self.wheel_boost: float = 1.0
        self.wheel_dir: int = 0
        self.os_momentum_active: bool = False
        self.last_applied_value: int | None = None
        self.pending_boundary_impulse: float = 0.0

    @property
    def is_active(self) -> bool:
        return (
            self.mode != "idle"
            or abs(self.overscroll) >= self.OVERSCROLL_EPSILON
            or abs(self.overscroll_vel) >= self.OVERSCROLL_VEL_EPSILON
        )

    def stop(self, *, keep_overscroll: bool = False) -> None:
        self.mode = "idle"
        self.vel = 0.0
        self.target = self.pos
        self.wheel_boost = 1.0
        self.wheel_dir = 0
        self.os_momentum_active = False
        self.raw_overscroll_pull = 0.0
        self.pending_boundary_impulse = 0.0
        self.last_applied_value = None
        if not keep_overscroll:
            self.overscroll = 0.0
            self.overscroll_vel = 0.0

    def sync_from_scrollbar(self, scrollbar: QScrollBar) -> None:
        """若当前空闲或外部改变了滚动条位置，对齐浮点状态基准。"""
        val = float(scrollbar.value())
        if self.mode == "idle" or self.last_applied_value is None:
            self.pos = val
            self.target = val
            self.last_applied_value = scrollbar.value()

    def apply_wheel_impulse(
        self,
        scrollbar: QScrollBar,
        angle_delta: float,
        wheel_step_scale: float,
        overscroll_limit: float,
        now: float,
    ) -> bool:
        """处理传统鼠标滚轮脉冲。返回是否需要驱动动画。"""
        if angle_delta == 0:
            return False

        self.sync_from_scrollbar(scrollbar)
        minimum = float(scrollbar.minimum())
        maximum = float(scrollbar.maximum())

        sign = 1 if angle_delta > 0 else -1
        dt_event = now - self.last_input_time if self.last_input_time > 0.0 else 1.0
        self.last_input_time = now

        # 方向反转：立即重置加速与反向残留速度，保证掉头跟手
        if self.wheel_dir != 0 and sign != self.wheel_dir:
            self.wheel_boost = 1.0
            self.target = self.pos
            self.vel *= 0.15
            self.pending_boundary_impulse = 0.0
        elif dt_event < 0.22:
            self.wheel_boost = min(4.5, self.wheel_boost + 0.26)
        else:
            self.wheel_boost = 1.0
        self.wheel_dir = sign

        # 单格标准 angleDelta=120 → 基础位移 ~68px，随 wheel_step_scale 和连滚自然放大
        notches = angle_delta / 120.0
        step_px = notches * 68.0 * wheel_step_scale * self.wheel_boost
        # 正 angleDelta 表示向上滚（scrollbar.value 减小）
        scroll_delta = -step_px

        # 若当前处于反方向边界弹性状态，先吸收回弹偏移再正常滚动
        if self.overscroll * scroll_delta > 0.0:
            # overscroll > 0（贴顶）且 scroll_delta > 0（向下滚），或
            # overscroll < 0（贴底）且 scroll_delta < 0（向上滚）：吸收弹性
            absorbed = min(abs(self.overscroll), abs(scroll_delta))
            self.overscroll -= math.copysign(absorbed, self.overscroll)
            # 吸收弹性时清零回弹速度，避免残留速度在下一帧跨零翻转到对侧边界
            if abs(self.overscroll) < self.OVERSCROLL_EPSILON:
                self.overscroll = 0.0
                self.overscroll_vel = 0.0
            else:
                self.overscroll_vel = 0.0
            remainder = abs(scroll_delta) - absorbed
            scroll_delta = math.copysign(remainder, scroll_delta)
            if abs(scroll_delta) < 0.5:
                self.mode = "wheel"
                return True

        # 已在边界且继续朝边界外滚轮 → 触发弹性冲量
        at_min = self.pos <= minimum + 0.5 and scroll_delta < 0.0
        at_max = self.pos >= maximum - 0.5 and scroll_delta > 0.0
        if at_min or at_max:
            if overscroll_limit > 0.0:
                direction = 1.0 if at_min else -1.0
                self._inject_overscroll_impulse(
                    direction, abs(step_px), overscroll_limit
                )
                self.mode = "wheel"
                self.target = minimum if at_min else maximum
                self.vel = 0.0
                return True
            return False

        # 正常范围内累积目标，同时限制最大超前距离避免松手后跑太远
        base_target = self.target if self.mode == "wheel" else self.pos
        raw_target = base_target + scroll_delta
        max_lead = max(420.0, abs(step_px) * 4.5)
        raw_target = max(self.pos - max_lead, min(self.pos + max_lead, raw_target))

        if raw_target < minimum:
            excess = minimum - raw_target
            self.target = minimum
            self.pending_boundary_impulse = max(self.pending_boundary_impulse, excess)
        elif raw_target > maximum:
            excess = raw_target - maximum
            self.target = maximum
            self.pending_boundary_impulse = max(self.pending_boundary_impulse, excess)
        else:
            self.target = raw_target
            self.pending_boundary_impulse = 0.0

        self.os_momentum_active = False
        self.mode = "wheel"
        return True

    def apply_touchpad_event(
        self,
        scrollbar: QScrollBar,
        delta_px: float,
        phase: Qt.ScrollPhase,
        overscroll_limit: float,
        now: float,
    ) -> tuple[bool, int | None]:
        """处理精密触摸板事件。

        Returns:
            ``(handled, immediate_value)``：
            ``immediate_value`` 非空时调用方应立即同步到 ``scrollbar.setValue`` 以保证零延迟。
        """
        self.sync_from_scrollbar(scrollbar)
        minimum = float(scrollbar.minimum())
        maximum = float(scrollbar.maximum())

        dt_event = now - self.last_input_time if self.last_input_time > 0.0 else 0.016
        self.last_input_time = now

        # ScrollEnd：手指离开触摸板 → 释放橡皮筋或切入平滑惯性滑行
        if phase == Qt.ScrollEnd:
            self.raw_overscroll_pull = 0.0
            if abs(self.overscroll) >= self.OVERSCROLL_EPSILON:
                self.mode = "touchpad_coast"
                self.vel = 0.0
            elif not self.os_momentum_active and abs(self.vel) > 35.0:
                self.mode = "touchpad_coast"
            else:
                self.os_momentum_active = False
                if abs(self.overscroll) < self.OVERSCROLL_EPSILON:
                    self.mode = "idle"
                    self.vel = 0.0
            return True, None

        if abs(delta_px) < 1e-6:
            return phase in (Qt.ScrollBegin, Qt.ScrollUpdate, Qt.ScrollMomentum), None

        # 正 delta_px 表示手指向上/内容向下滚（scrollbar.value 减小）
        scroll_delta = -delta_px

        # OS 驱动的惯性阶段（ScrollMomentum）
        if phase == Qt.ScrollMomentum:
            self.os_momentum_active = True
            self.mode = "touchpad_coast"
            self.raw_overscroll_pull = 0.0
            self.vel = 0.0

            next_pos = self.pos + scroll_delta
            if next_pos < minimum:
                excess = minimum - next_pos
                self.pos = minimum
                self.target = minimum
                if overscroll_limit > 0.0:
                    self._inject_overscroll_impulse(1.0, excess * 1.4, overscroll_limit)
                return True, int(round(self.pos))
            if next_pos > maximum:
                excess = next_pos - maximum
                self.pos = maximum
                self.target = maximum
                if overscroll_limit > 0.0:
                    self._inject_overscroll_impulse(-1.0, excess * 1.4, overscroll_limit)
                return True, int(round(self.pos))

            self.pos = next_pos
            self.target = next_pos
            return True, int(round(self.pos))

        # 主动双指拖动（ScrollBegin / ScrollUpdate / 无 phase 的 pixelDelta）
        self.os_momentum_active = False
        self.mode = "touchpad_drag"

        # EWMA 速度估算（仅在有效时间步内更新）
        clamped_dt = max(0.004, min(0.05, dt_event))
        inst_vel = scroll_delta / clamped_dt
        if phase == Qt.ScrollBegin or dt_event > 0.12:
            self.vel = inst_vel
        else:
            self.vel = self.vel * 0.62 + inst_vel * 0.38
        # 限制极端尖峰速度
        self.vel = max(-4500.0, min(4500.0, self.vel))

        # 1:1 跟手位移 + 越界橡皮筋阻尼
        if abs(self.overscroll) >= self.OVERSCROLL_EPSILON and overscroll_limit > 0.0:
            if self.raw_overscroll_pull == 0.0:
                self.raw_overscroll_pull = _inverse_rubber_band(
                    self.overscroll, overscroll_limit
                )
            new_raw = self.raw_overscroll_pull - scroll_delta
            if new_raw * self.raw_overscroll_pull <= 0.0:
                # 反向拉回边界内：剩余位移转为正常滚动
                self.overscroll = 0.0
                self.overscroll_vel = 0.0
                self.raw_overscroll_pull = 0.0
                self.pos = max(minimum, min(maximum, self.pos - new_raw))
                self.target = self.pos
            else:
                self.raw_overscroll_pull = new_raw
                self.overscroll = _rubber_band(new_raw, overscroll_limit)
                self.overscroll_vel = 0.0
            return True, int(round(self.pos))

        next_pos = self.pos + scroll_delta
        if next_pos < minimum:
            excess = minimum - next_pos
            self.pos = minimum
            self.target = minimum
            if overscroll_limit > 0.0:
                self.raw_overscroll_pull = excess
                self.overscroll = _rubber_band(self.raw_overscroll_pull, overscroll_limit)
                self.overscroll_vel = 0.0
        elif next_pos > maximum:
            excess = next_pos - maximum
            self.pos = maximum
            self.target = maximum
            if overscroll_limit > 0.0:
                self.raw_overscroll_pull = -excess
                self.overscroll = _rubber_band(self.raw_overscroll_pull, overscroll_limit)
                self.overscroll_vel = 0.0
        else:
            self.pos = next_pos
            self.target = next_pos

        return True, int(round(self.pos))

    def _inject_overscroll_impulse(
        self, direction: float, strength_px: float, limit: float
    ) -> None:
        """向边界弹性弹簧注入阻尼冲量（越靠近极限，增量越小）。"""
        if limit <= 0.0:
            return
        cur_same = abs(self.overscroll) if self.overscroll * direction > 0.0 else 0.0
        remaining = max(0.08, 1.0 - cur_same / limit)
        # 温和而清晰的手感：单格滚轮产生约 10~18px 弹性探出，连续快滚平滑逼近 limit
        impulse = min(limit * 6.5, max(135.0, strength_px * 3.8)) * (remaining ** 1.3)
        self.overscroll_vel += direction * impulse
        max_vel = limit * 10.0
        self.overscroll_vel = max(-max_vel, min(max_vel, self.overscroll_vel))

    def step(
        self,
        scrollbar: QScrollBar,
        overscroll_limit: float,
        dt: float,
        now: float,
    ) -> tuple[int | None, float, bool]:
        """推进一帧物理仿真。

        Returns:
            ``(new_scroll_value_or_None, overscroll_offset, still_active)``
        """
        minimum = float(scrollbar.minimum())
        maximum = float(scrollbar.maximum())
        new_val: int | None = None

        # 1. 触摸板拖动手势超时自动判定离手（兼容不发送 ScrollEnd 的驱动）
        if self.mode == "touchpad_drag":
            if now - self.last_input_time >= self.TOUCHPAD_RELEASE_TIMEOUT:
                self.raw_overscroll_pull = 0.0
                if abs(self.overscroll) >= self.OVERSCROLL_EPSILON:
                    self.mode = "touchpad_coast"
                    self.vel = 0.0
                elif abs(self.vel) > 35.0:
                    self.mode = "touchpad_coast"
                else:
                    self.mode = "idle"
                    self.vel = 0.0

        # 2. 鼠标滚轮：临界阻尼弹簧追随目标
        if self.mode == "wheel":
            self.pos, self.vel = _step_critically_damped_spring(
                self.pos, self.target, self.vel, self.WHEEL_OMEGA, dt
            )
            # 撞击边界：将残余速度与超界能量转为弹性回弹
            hit_min = self.pos <= minimum + 0.15 and (self.vel < -25.0 or self.pending_boundary_impulse > 0.0)
            hit_max = self.pos >= maximum - 0.15 and (self.vel > 25.0 or self.pending_boundary_impulse > 0.0)
            if hit_min and self.target <= minimum + 0.1:
                self.pos = minimum
                if overscroll_limit > 0.0:
                    impact = abs(self.vel) * 0.22 + self.pending_boundary_impulse * 1.8
                    self._inject_overscroll_impulse(1.0, impact, overscroll_limit)
                self.vel = 0.0
                self.pending_boundary_impulse = 0.0
            elif hit_max and self.target >= maximum - 0.1:
                self.pos = maximum
                if overscroll_limit > 0.0:
                    impact = abs(self.vel) * 0.22 + self.pending_boundary_impulse * 1.8
                    self._inject_overscroll_impulse(-1.0, impact, overscroll_limit)
                self.vel = 0.0
                self.pending_boundary_impulse = 0.0

            self.pos = max(minimum, min(maximum, self.pos))
            new_val = int(round(self.pos))

            if (
                abs(self.pos - self.target) < self.POS_EPSILON
                and abs(self.vel) < self.VEL_EPSILON
            ):
                self.pos = self.target
                self.vel = 0.0
                new_val = int(round(self.pos))
                self.mode = "idle"

        # 3. 触摸板离手惯性滑行：精确指数黏性阻尼
        elif self.mode == "touchpad_coast":
            if not self.os_momentum_active and abs(self.vel) >= self.VEL_EPSILON:
                decay = math.exp(-self.TOUCHPAD_FRICTION * dt)
                self.pos += self.vel * (1.0 - decay) / self.TOUCHPAD_FRICTION
                self.vel *= decay

                if self.pos < minimum:
                    self.pos = minimum
                    if overscroll_limit > 0.0 and abs(self.vel) > 30.0:
                        self._inject_overscroll_impulse(
                            1.0, abs(self.vel) * 0.26, overscroll_limit
                        )
                    self.vel = 0.0
                elif self.pos > maximum:
                    self.pos = maximum
                    if overscroll_limit > 0.0 and abs(self.vel) > 30.0:
                        self._inject_overscroll_impulse(
                            -1.0, abs(self.vel) * 0.26, overscroll_limit
                        )
                    self.vel = 0.0

                self.target = self.pos
                new_val = int(round(self.pos))
                if abs(self.vel) < self.VEL_EPSILON:
                    self.vel = 0.0
            elif self.os_momentum_active and now - self.last_input_time > 0.12:
                self.os_momentum_active = False

            if not self.os_momentum_active and abs(self.vel) < self.VEL_EPSILON:
                self.mode = "idle"

        # 4. 边界弹性回弹弹簧（非手指按住拉动状态时自动平滑回弹）
        if self.mode != "touchpad_drag":
            if (
                abs(self.overscroll) >= self.OVERSCROLL_EPSILON
                or abs(self.overscroll_vel) >= self.OVERSCROLL_VEL_EPSILON
            ):
                prev_overscroll = self.overscroll
                self.overscroll, self.overscroll_vel = _step_critically_damped_spring(
                    self.overscroll,
                    0.0,
                    self.overscroll_vel,
                    self.OVERSCROLL_OMEGA,
                    dt,
                )
                # 边界回弹绝不允许跨过 0 翻转到对侧边界
                if prev_overscroll != 0.0 and self.overscroll * prev_overscroll < 0.0:
                    self.overscroll = 0.0
                    self.overscroll_vel = 0.0
                elif overscroll_limit > 0.0 and abs(self.overscroll) > overscroll_limit:
                    self.overscroll = math.copysign(overscroll_limit, self.overscroll)
                    self.overscroll_vel *= 0.25
                if (
                    abs(self.overscroll) < self.OVERSCROLL_EPSILON
                    and abs(self.overscroll_vel) < self.OVERSCROLL_VEL_EPSILON
                ):
                    self.overscroll = 0.0
                    self.overscroll_vel = 0.0

        return new_val, self.overscroll, self.is_active


# ---------------------------------------------------------------------------
# 统一滚动事件过滤器（滚轮 + 触摸板 + 触摸 QScrollEvent 弹性联动）
# ---------------------------------------------------------------------------

# ported from widgets/smooth_scroller.py
class _WheelSmoothScrollFilter(QObject):
    """统一处理鼠标滚轮、精密触摸板滚动及触摸 ``QScrollEvent`` 边界弹性。

    使用帧调度器（``frame_scheduler``，自适应 60–240Hz 显示器刷新率；回退 QTimer）
    驱动精确解析物理模型，空闲时自动注销零唤醒。
    """

    def __init__(
        self,
        host_widget,
        target_widget,
        duration: int = 150,
        wheel_step_scale: float = 1.0,
    ):
        super().__init__(target_widget)
        self._host_widget = host_widget
        self._target_widget = target_widget
        self._duration = duration
        self._wheel_step_scale: float = float(wheel_step_scale)

        self._v_axis = _ScrollAxisPhysics(Qt.Vertical)
        self._h_axis = _ScrollAxisPhysics(Qt.Horizontal)

        self._content_overscroll = _ElasticContentOverscrollController(target_widget)
        self._content_overscroll.set_scrollbar_resolver(self._resolve_scrollbar)

        self._tick_active: bool = False
        self._last_tick_time: float = 0.0
        self._tick_id: str = f"smooth_scroll_{id(self)}"
        self._fallback_timer: QTimer | None = None

        self.destroyed.connect(self._on_destroyed)

    def bind_scrollbar(self, scrollbar: StyledScrollBar | None) -> None:
        """绑定外置浮动 ``StyledScrollBar`` 以同步边界弹性长度变化。"""
        self._content_overscroll.bind_scrollbar(scrollbar)

    def set_wheel_step_scale(self, scale: float) -> None:
        """Adjust the wheel step scale at runtime (e.g. after font changes)."""
        self._wheel_step_scale = float(scale)

    def stop(self) -> None:
        """立即停止全部物理惯性并注销帧回调。"""
        self._v_axis.stop()
        self._h_axis.stop()
        self._stop_ticking()
        self._content_overscroll.reset()

    def _on_destroyed(self, *_args) -> None:
        self._stop_ticking()

    # ------------------------------------------------------------------
    # 帧驱动生命周期（优先 frame_scheduler，自动回退 QTimer）
    # ------------------------------------------------------------------

    def _ensure_ticking(self) -> None:
        if self._tick_active:
            return
        self._tick_active = True
        self._last_tick_time = time.perf_counter()
        if _frame_scheduler is not None:
            try:
                scheduler = _frame_scheduler()
                scheduler.request_high_rate(self)
                scheduler.subscribe(
                    self._tick_id,
                    self._on_frame_tick,
                    hz=None,
                    priority=1,
                    owner=self,
                )
                return
            except Exception:  # noqa: BLE001
                pass
        if self._fallback_timer is None:
            self._fallback_timer = QTimer(self)
            self._fallback_timer.setTimerType(Qt.PreciseTimer)
            self._fallback_timer.setInterval(16)
            self._fallback_timer.timeout.connect(self._on_frame_tick)
        self._fallback_timer.start()

    def _stop_ticking(self) -> None:
        if not self._tick_active:
            return
        self._tick_active = False
        if _frame_scheduler is not None:
            try:
                scheduler = _frame_scheduler()
                scheduler.unsubscribe(self._tick_id)
                scheduler.release_high_rate(self)
            except Exception:  # noqa: BLE001
                pass
        if self._fallback_timer is not None:
            try:
                self._fallback_timer.stop()
            except RuntimeError:
                pass

    # ------------------------------------------------------------------
    # 事件分类与分发
    # ------------------------------------------------------------------

    @staticmethod
    def _is_touchpad_wheel(event: QWheelEvent) -> bool:
        """区分精密触摸板滚动与传统鼠标滚轮。"""
        if event.phase() != Qt.NoScrollPhase:
            return True
        if not event.pixelDelta().isNull():
            return True
        if event.source() == Qt.MouseEventSynthesizedBySystem:
            return True
        return False

    def eventFilter(self, obj, event):
        etype = event.type()

        # 触摸开始 / 手势准备：立刻让位，停止滚轮/触摸板惯性避免抢控
        if etype in (QEvent.TouchBegin, QEvent.ScrollPrepare):
            if self._v_axis.is_active or self._h_axis.is_active:
                self._v_axis.stop(keep_overscroll=False)
                self._h_axis.stop(keep_overscroll=False)
                self._stop_ticking()
            return False

        # QScroller 发出的触摸滚动事件：同步其 overshootDistance 到内容与滚动条弹性
        if etype == QEvent.Scroll and isinstance(event, QScrollEvent):
            self._handle_touch_scroll_event(event)
            return False

        if etype != QEvent.Wheel:
            return super().eventFilter(obj, event)

        wheel_event = event if isinstance(event, QWheelEvent) else None
        if wheel_event is None:
            return super().eventFilter(obj, event)

        if wheel_event.modifiers() & Qt.ControlModifier:
            return False

        if self._handle_wheel_event(wheel_event):
            event.accept()
            return True

        return False

    def _handle_touch_scroll_event(self, event: QScrollEvent) -> None:
        """将 ``QScroller`` 的触摸边界过冲同步到视觉位移与 ``StyledScrollBar``。"""
        if not is_animation_enabled("smooth_scrolling", default=True):
            return
        overshoot = event.overshootDistance()
        if event.scrollState() == QScrollEvent.ScrollFinished or (
            abs(overshoot.x()) < 0.1 and abs(overshoot.y()) < 0.1
        ):
            # 仅在没有滚轮/触摸板物理接管时清空
            if not self._v_axis.is_active and not self._h_axis.is_active:
                self._content_overscroll.set_direct_overscroll(0.0, 0.0)
            return

        # QScrollEvent.overshootDistance 符号约定：
        # 顶/左拉出为负值 → 内容应向正方向偏移；底/右拉出为正值 → 内容向负方向偏移
        lim_x = self._content_overscroll._get_overscroll_limit(Qt.Horizontal)
        lim_y = self._content_overscroll._get_overscroll_limit(Qt.Vertical)
        ox = _rubber_band(-overshoot.x(), lim_x, coeff=0.85) if lim_x > 0.0 else 0.0
        oy = _rubber_band(-overshoot.y(), lim_y, coeff=0.85) if lim_y > 0.0 else 0.0
        self._content_overscroll.set_direct_overscroll(ox, oy, lim_x, lim_y)

    def _handle_wheel_event(self, event: QWheelEvent) -> bool:
        pixel_delta = event.pixelDelta()
        angle_delta = event.angleDelta()
        is_touchpad = self._is_touchpad_wheel(event)
        phase = event.phase()

        has_pixel_delta = not pixel_delta.isNull()
        if has_pixel_delta:
            dx = float(pixel_delta.x())
            dy = float(pixel_delta.y())
        else:
            dx = float(angle_delta.x())
            dy = float(angle_delta.y())

        # Shift+滚轮无横向分量时自动映射为横向滚动
        if (event.modifiers() & Qt.ShiftModifier) and dx == 0.0 and dy != 0.0:
            dx, dy = dy, 0.0

        # ScrollEnd 阶段 delta 常为 (0, 0)，需要同时通知两轴释放橡皮筋/切入惯性
        if is_touchpad and phase == Qt.ScrollEnd:
            now = time.perf_counter()
            handled = False
            for orientation, axis in (
                (Qt.Vertical, self._v_axis),
                (Qt.Horizontal, self._h_axis),
            ):
                sb = self._resolve_scrollbar(orientation)
                if sb is None:
                    continue
                if axis.is_active:
                    lim = self._content_overscroll._get_overscroll_limit(orientation)
                    axis.apply_touchpad_event(sb, 0.0, phase, lim, now)
                    handled = True
            if handled and (self._v_axis.is_active or self._h_axis.is_active):
                self._ensure_ticking()
            return handled

        if abs(dy) >= abs(dx):
            orientation = Qt.Vertical
            axis = self._v_axis
            raw_delta = dy
        else:
            orientation = Qt.Horizontal
            axis = self._h_axis
            raw_delta = dx

        scrollbar = self._resolve_scrollbar(orientation)
        if scrollbar is None:
            return False

        # 用户主动滚动布局：若滚动条正处于高频范围重算暂缓期，立即刷新一次
        if isinstance(scrollbar, StyledScrollBar):
            scrollbar.notify_user_scroll()

        if raw_delta == 0.0 and phase != Qt.ScrollBegin:
            return False

        # 动画总开关关闭时直接步进
        if not is_animation_enabled("smooth_scrolling", default=True):
            step = (
                raw_delta * self._wheel_step_scale
                if has_pixel_delta
                else (raw_delta / 120.0) * 60.0 * self._wheel_step_scale
            )
            step_int = int(round(step))
            if step_int == 0:
                step_int = 1 if step > 0 else -1
            new_val = max(
                scrollbar.minimum(),
                min(scrollbar.maximum(), scrollbar.value() - step_int),
            )
            if new_val == scrollbar.value():
                return False
            scrollbar.setValue(new_val)
            return True

        now = time.perf_counter()
        overscroll_limit = self._content_overscroll._get_overscroll_limit(orientation)

        if is_touchpad:
            if has_pixel_delta:
                delta_px = raw_delta * self._wheel_step_scale
            else:
                delta_px = (raw_delta / 120.0) * 48.0 * self._wheel_step_scale
            handled, immediate_val = axis.apply_touchpad_event(
                scrollbar, delta_px, phase, overscroll_limit, now
            )
            if not handled:
                return False
            if immediate_val is not None:
                axis.last_applied_value = immediate_val
                if scrollbar.value() != immediate_val:
                    scrollbar.setValue(immediate_val)
            self._sync_overscroll_visuals()
            if axis.is_active:
                self._ensure_ticking()
            return True

        # 传统鼠标滚轮
        handled = axis.apply_wheel_impulse(
            scrollbar, raw_delta, self._wheel_step_scale, overscroll_limit, now
        )
        if not handled:
            return False
        self._sync_overscroll_visuals()
        self._ensure_ticking()
        return True

    # ------------------------------------------------------------------
    # 每帧物理步进
    # ------------------------------------------------------------------

    def _on_frame_tick(self) -> None:
        now = time.perf_counter()
        dt = now - self._last_tick_time if self._last_tick_time > 0.0 else 0.016
        self._last_tick_time = now
        # 限制单帧最大时间步，避免窗口拖动或卡顿后物理爆炸
        dt = max(0.001, min(0.05, dt))

        any_active = False
        for orientation, axis in (
            (Qt.Vertical, self._v_axis),
            (Qt.Horizontal, self._h_axis),
        ):
            if not axis.is_active:
                continue
            scrollbar = self._resolve_scrollbar(orientation)
            if scrollbar is None:
                axis.stop()
                continue

            # 若用户正在拖滚动条滑块，或外部代码直接修改了滚动条值，立即停止该轴惯性
            if scrollbar.isSliderDown() or getattr(scrollbar, "_dragging", False):
                axis.stop()
                continue
            if (
                axis.last_applied_value is not None
                and scrollbar.value() != axis.last_applied_value
            ):
                axis.stop()
                continue

            lim = self._content_overscroll._get_overscroll_limit(orientation)
            new_val, _overscroll, still_active = axis.step(scrollbar, lim, dt, now)
            if new_val is not None:
                axis.last_applied_value = new_val
                if scrollbar.value() != new_val:
                    scrollbar.setValue(new_val)
            if still_active:
                any_active = True

        self._sync_overscroll_visuals()

        if not any_active:
            self._stop_ticking()

    def _sync_overscroll_visuals(self) -> None:
        lim_x = self._content_overscroll._get_overscroll_limit(Qt.Horizontal)
        lim_y = self._content_overscroll._get_overscroll_limit(Qt.Vertical)
        self._content_overscroll.set_direct_overscroll(
            self._h_axis.overscroll,
            self._v_axis.overscroll,
            lim_x,
            lim_y,
        )

    # ------------------------------------------------------------------
    # 滚动条解析
    # ------------------------------------------------------------------

    def _resolve_scrollbar(self, orientation):
        widget = self._host_widget
        if widget is None:
            return None

        if isinstance(widget, QScrollArea):
            scrollbar = (
                widget.verticalScrollBar()
                if orientation == Qt.Vertical
                else widget.horizontalScrollBar()
            )
            if scrollbar and scrollbar.maximum() > scrollbar.minimum():
                return scrollbar
            return None

        vertical_bar = getattr(widget, "verticalScrollBar", None)
        horizontal_bar = getattr(widget, "horizontalScrollBar", None)

        if orientation == Qt.Vertical and callable(vertical_bar):
            scrollbar = vertical_bar()
            if scrollbar and scrollbar.maximum() > scrollbar.minimum():
                return scrollbar

        if orientation == Qt.Horizontal and callable(horizontal_bar):
            scrollbar = horizontal_bar()
            if scrollbar and scrollbar.maximum() > scrollbar.minimum():
                return scrollbar

        return None


class VerticalPaddingListViewMixin:
    """为 QListView 提供可滚动的内部上下内边距（不裁切 viewport）。

    与 ``setViewportMargins`` 会缩小滚动裁剪区不同，本混入通过偏移
    :meth:`verticalOffset` 并补偿垂直滚动范围，在滚动内容首尾各预留
    ``top`` / ``bottom`` 像素空白：
    - 滚动在顶端时，首行与容器顶边保持 ``top`` 像素呼吸边距；
    - 向下滚动时，内容平滑穿过容器上下边缘（零死区裁切）；
    - 滚动到底端时，末行与容器底边保持 ``bottom`` 像素边距；
    - 全部内容可容纳在视口内时，不产生多余滚动条。
    """

    _content_pad_top: int = 0
    _content_pad_bottom: int = 0
    _updating_pad_geoms: bool = False

    def set_content_vertical_padding(self, top: int, bottom: int) -> None:
        """设置可滚动的内部上下内边距（px）。

        Args:
            top: 首行上方留白（px）。
            bottom: 末行下方留白（px）。
        """
        new_top = max(0, int(top))
        new_bottom = max(0, int(bottom))
        if (
            new_top == self._content_pad_top
            and new_bottom == self._content_pad_bottom
        ):
            return
        self._content_pad_top = new_top
        self._content_pad_bottom = new_bottom
        self.updateGeometries()
        viewport = self.viewport()
        if viewport is not None:
            viewport.update()

    def content_vertical_padding(self) -> tuple[int, int]:
        """返回 ``(top, bottom)`` 内部可滚动上下内边距。"""
        return (self._content_pad_top, self._content_pad_bottom)

    def verticalOffset(self) -> int:  # noqa: N802
        return super().verticalOffset() - self._content_pad_top

    def updateGeometries(self) -> None:  # noqa: N802
        if self._updating_pad_geoms:
            return
        pt = self._content_pad_top
        pb = self._content_pad_bottom
        if pt == 0 and pb == 0:
            super().updateGeometries()
            return
        self._updating_pad_geoms = True
        try:
            vbar = self.verticalScrollBar()
            saved_val = vbar.value()
            super().updateGeometries()
            viewport = self.viewport()
            vp_h = viewport.height() if viewport is not None else 0
            if vp_h <= 0:
                return
            model = self.model()
            row_count = model.rowCount() if model is not None else 0
            if row_count <= 0:
                if vbar.minimum() != 0 or vbar.maximum() != 0:
                    vbar.setRange(0, 0)
                return
            super_max = vbar.maximum()
            last_rect = self.visualRect(model.index(row_count - 1, 0))
            if last_rect.isValid():
                raw_bottom = (
                    last_rect.bottom() + 1 + super().verticalOffset() - pt
                )
                new_max = max(0, raw_bottom + pt + pb - vp_h)
            elif super_max > 0:
                # Batched 惰性布局下末行尚未测量：基于 Qt 原生滚动上限补偿
                new_max = super_max + pt + pb
            else:
                new_max = 0
            if vbar.minimum() != 0 or vbar.maximum() != new_max:
                vbar.setRange(0, new_max)
            vbar.setPageStep(vp_h)
            target_val = min(saved_val, new_max)
            if vbar.value() != target_val:
                vbar.setValue(target_val)
        finally:
            self._updating_pad_geoms = False
