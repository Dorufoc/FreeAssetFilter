"""Styled Loading component — Windows 11 风格圆圈旋转加载动画。"""

from __future__ import annotations

import math
import time

from PySide6.QtCore import QEvent, QObject, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QPen
from PySide6.QtWidgets import QWidget

from theme import tm

from sopeek.core.managers.frame_scheduler import frame_scheduler


_CYCLE_MS = 1400.0
_MIN_SWEEP_DEG = 40.0
_MAX_SWEEP_DEG = 200.0


def sweep_state_at(phase: float) -> tuple[float, float]:
    """按 0..1 的周期相位计算 ``(头部角度, 扫角)``。

    头部角度使用 Qt 约定（0° 在 3 点钟、逆时针为正）；扫角为沿顺时针方向的
    弧长。该函数是 Qt 绘制与原生相位采样表共用的唯一公式来源。

    Args:
        phase: 周期相位，任意实数，内部按 1 取模。

    Returns:
        tuple[float, float]: 头部角度与扫角（度）。
    """
    phase = phase % 1.0
    wave = math.sin(2.0 * math.pi * phase)
    mid = (_MIN_SWEEP_DEG + _MAX_SWEEP_DEG) / 2.0
    amplitude = (_MAX_SWEEP_DEG - _MIN_SWEEP_DEG) / 4.0
    head_travel = 360.0 * phase + mid - amplitude * wave
    tail_travel = 360.0 * phase + amplitude * wave
    head_deg = (90.0 - head_travel) % 360.0
    return head_deg, head_travel - tail_travel


def sample_spinner_phase_samples(sample_count: int = 512) -> list[float]:
    """采样一个周期的 ``[头部角度, 扫角, ...]`` 扁平数组供原生层插值。

    Args:
        sample_count: 采样点数，至少 2。

    Returns:
        list[float]: 长度为 ``sample_count * 2`` 的角度数组。
    """
    count = max(2, int(sample_count))
    values: list[float] = []
    for index in range(count):
        head, sweep = sweep_state_at(index / count)
        values.extend((head, sweep))
    return values


class StyledLoading(QWidget):
    """Windows 11 风格的圆圈旋转加载动画（纯色圆角弧，弧长呼吸式伸缩 + 整体旋转）。

    尺寸：sm (16px) / default (24px) / lg (32px)
    颜色变体：default / success / warning / danger
    形态：普通内联（固定正方形）与 overlay 遮罩覆盖层（铺满父控件、圆环居中）
    遮罩底色：dim（半透明黑色压暗，局部/弹窗加载）/ opaque（主题表面色实色，启动屏）

    运动模型：头尾两端各自在一个周期内平均转过 360°，叠加一对反相正弦速度
    调制（头快则尾慢），因此两端角速度恒为正 —— 头部始终向前、拖尾只追赶不
    倒退，弧长在 MIN/MAX 之间平滑伸缩且周期首尾无缝。无轨道底环、无渐变。

    颜色一律在 ``paintEvent`` 内通过 ``tm`` 现取，并订阅
    ``tm.theme_changed`` 触发重绘，与其它 styled 组件一致。

    Example:
        >>> inline = StyledLoading(size="lg", variant="danger")
        >>> overlay = StyledLoading(overlay=True, parent=card)
        >>> overlay.fit_to_parent()
        >>> splash = StyledLoading(size="lg", overlay=True, backdrop="opaque", parent=host)
    """

    VARIANTS = ("default", "success", "warning", "danger")

    SIZE_CONFIG = {
        "sm": {"size": 16, "stroke": 2.0},
        "default": {"size": 24, "stroke": 2.5},
        "lg": {"size": 32, "stroke": 3.0},
    }

    # 弧长伸缩（呼吸）周期，毫秒；一个周期内圆环平均转过一圈
    CYCLE_MS = int(_CYCLE_MS)
    # 已废弃：旋转现由帧调度器逐帧驱动（见 ``_start_timer``），仅保留常量
    # 供历史引用；实际节拍跟随显示器刷新率。
    TICK_INTERVAL_MS = 16
    # 弧长伸缩的上下限（角度）；振幅受正弦调制约束，MAX-MIN 需小于 229°
    MIN_SWEEP_DEG = _MIN_SWEEP_DEG
    MAX_SWEEP_DEG = _MAX_SWEEP_DEG
    # 遮罩覆盖层压暗强度（0-255，深色口径）；浅色走主题浅色 scrim（见 _backdrop_color）
    OVERLAY_ALPHA = 128
    #: 遮罩样式：dim = 半透明压暗（深色黑 / 浅色浅色 scrim）；opaque = 主题表面色实色（启动屏）
    BACKDROPS = ("dim", "opaque")

    def __init__(
        self,
        size: str = "default",
        variant: str = "default",
        overlay: bool = False,
        backdrop: str = "dim",
        auto_start: bool = True,
        spinner: bool = True,
        parent: QWidget | None = None,
    ) -> None:
        """初始化加载动画。

        Args:
            size: 尺寸档位，``"sm"`` / ``"default"`` / ``"lg"``，非法值回落 ``"default"``。
            variant: 颜色变体，``"default"`` / ``"success"`` / ``"warning"`` /
                ``"danger"``，非法值回落 ``"default"``。
            overlay: 是否作为遮罩覆盖层（铺满父控件、遮罩 + 居中圆环）。
            backdrop: 遮罩样式，``"dim"`` / ``"opaque"``（仅 overlay 模式生效），
                非法值回落 ``"dim"``。
            auto_start: 是否自动开始旋转（隐藏时自动暂停以省电）。
            spinner: 是否由本控件自行绘制/驱动圆环。``False`` 时仅保留遮罩
                底色，供启动覆盖层把圆环交给独立的原生线程；默认 ``True``，
                既有调用行为不变。
            parent: 父控件。
        """
        super().__init__(parent)
        self._size = size if size in self.SIZE_CONFIG else "default"
        self._variant = variant if variant in self.VARIANTS else "default"
        self._overlay = bool(overlay)
        self._backdrop = backdrop if backdrop in self.BACKDROPS else "dim"
        self._auto_start = bool(auto_start)
        self._spinner_enabled = bool(spinner)
        self._user_stopped = not self._auto_start
        self._phase_ms = 0.0
        self._last_tick = time.perf_counter()
        self._timer_active: bool = False
        self._overlay_parent: QWidget | None = None

        if not self._overlay:
            self._apply_size()

        # 主题切换时按新配色重绘（颜色在 paintEvent 内现取）
        tm.theme_changed.connect(self._on_theme_changed)

        # 构造期尚未显示：真正的启动交给 showEvent，避免不可见时白烧 CPU
        if self._spinner_enabled and self._auto_start and self.isVisible():
            self._start_timer()

    # ------------------------------------------------------------------
    # 尺寸 / 变体
    # ------------------------------------------------------------------

    def _apply_size(self) -> None:
        """按当前尺寸档位固定为正方形。"""
        diameter = self.SIZE_CONFIG[self._size]["size"]
        self.setFixedSize(diameter, diameter)

    @property
    def size_variant(self) -> str:
        """当前尺寸档位。"""
        return self._size

    @size_variant.setter
    def size_variant(self, value: str) -> None:
        if value not in self.SIZE_CONFIG:
            return
        self._size = value
        if not self._overlay:
            self._apply_size()
        self.update()

    @property
    def variant(self) -> str:
        """当前颜色变体。"""
        return self._variant

    @variant.setter
    def variant(self, value: str) -> None:
        if value not in self.VARIANTS:
            return
        self._variant = value
        self.update()

    @property
    def overlay(self) -> bool:
        """是否处于遮罩覆盖层模式（只读）。"""
        return self._overlay

    @property
    def backdrop(self) -> str:
        """当前遮罩样式（只读）。"""
        return self._backdrop

    def sizeHint(self) -> QSize:
        """返回建议尺寸：普通模式为圆周直径，遮罩模式为最小可读尺寸。"""
        if self._overlay:
            return QSize(64, 64)
        diameter = self.SIZE_CONFIG[self._size]["size"]
        return QSize(diameter, diameter)

    # ------------------------------------------------------------------
    # 旋转控制
    # ------------------------------------------------------------------

    @property
    def is_running(self) -> bool:
        """是否正在旋转（只读）。"""
        return self._timer_active

    @property
    def spinner_enabled(self) -> bool:
        """是否由本控件自行绘制/驱动圆环（只读）。"""
        return self._spinner_enabled

    def set_spinner_enabled(self, enabled: bool) -> None:
        """启用或停用本控件的圆环（保留遮罩底色）。

        停用时立即取消帧订阅并整窗重绘一次以擦除残留圆弧；重新启用时若控件
        可见且未被 ``stop()`` 停止则恢复订阅。幂等。

        Args:
            enabled: ``True`` 自行绘制圆环，``False`` 只保留遮罩。
        """
        enabled = bool(enabled)
        if enabled == self._spinner_enabled:
            return
        self._spinner_enabled = enabled
        if not enabled:
            self._stop_timer()
            self.update()
            return
        self._user_stopped = False
        if self._auto_start and self.isVisible():
            self._start_timer()
        self.update()

    def start(self) -> None:
        """开始（或恢复）旋转，幂等。"""
        self._user_stopped = False
        self._start_timer()

    def stop(self) -> None:
        """停止旋转，幂等；停留在当前形态（角度与弧长都不再变化）。"""
        self._user_stopped = True
        self._stop_timer()
        self.update()

    def set_running(self, running: bool) -> None:
        """统一入口：按布尔值开始 / 停止旋转。

        Args:
            running: True 调用 :meth:`start`，False 调用 :meth:`stop`。
        """
        if running:
            self.start()
        else:
            self.stop()

    def _start_timer(self) -> None:
        """订阅帧调度器驱动旋转（已激活时直接返回）。

        旋转是每显示帧的连续动画：旧实现固定 16 ms（≈63 fps）在 120/144/240 Hz
        屏幕上会明显滞后；改为跟随面板刷新率，相位仍按真实时间推进，因此任意
        刷新率下转速一致。空闲时调度器会自动降到 30 Hz 省电。
        """
        if not self._spinner_enabled or self._timer_active:
            return
        self._timer_active = True
        self._last_tick = time.perf_counter()
        frame_scheduler().subscribe(
            f"loading.spinner:{id(self)}",
            self._on_tick,
            hz=None,
            priority=4,
            owner=self,
        )

    def _stop_timer(self) -> None:
        """取消帧订阅并结算已经过的时间。"""
        if not self._timer_active:
            return
        self._advance()
        self._timer_active = False
        frame_scheduler().unsubscribe(f"loading.spinner:{id(self)}")

    def _advance(self) -> None:
        """按真实经过时间推进周期相位（恒定节奏，与定时器抖动解耦）。"""
        now = time.perf_counter()
        elapsed_ms = (now - self._last_tick) * 1000.0
        self._phase_ms = (self._phase_ms + elapsed_ms) % self.CYCLE_MS
        self._last_tick = now

    def _on_tick(self) -> None:
        """定时器回调：推进相位并只重绘圆环所在区域。

        遮罩模式下控件铺满整个客户区；``update()`` 全窗重绘每帧都要重写整块
        遮罩底色，主线程稍有波动就会掉帧，观感是圆环「一跳一跳」。改为只
        标记圆环外接小方块为脏区，单帧成本降到千分之一量级，动画恢复平滑。
        """
        self._advance()
        self.update(self._spinner_dirty_rect())

    def showEvent(self, event) -> None:
        """显示时按需恢复旋转。"""
        super().showEvent(event)
        if self._spinner_enabled and self._auto_start and not self._user_stopped:
            self._start_timer()

    def hideEvent(self, event) -> None:
        """隐藏时暂停旋转（不可见不烧 CPU）。"""
        self._stop_timer()
        super().hideEvent(event)

    # ------------------------------------------------------------------
    # 遮罩覆盖层
    # ------------------------------------------------------------------

    def fit_to_parent(self) -> None:
        """遮罩模式：铺满父控件，并在父控件缩放时自动跟随。

        非遮罩模式下为空操作。可重复调用，不会重复安装事件过滤器。
        """
        if not self._overlay:
            return
        parent = self.parentWidget()
        if parent is None:
            return
        if parent is not self._overlay_parent:
            if self._overlay_parent is not None:
                self._overlay_parent.removeEventFilter(self)
            self._overlay_parent = parent
            parent.installEventFilter(self)
        self.setGeometry(parent.rect())
        self.raise_()

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        """跟随遮罩父控件的尺寸变化同步几何（销毁期防御）。

        控件树销毁时 Qt 仍可能向已安装的过滤器派发事件，而此时 shiboken
        已清空包装器属性（``_overlay_parent`` 缺失）或 C++ 对象已失效；
        一律静默跳过，避免派生属性访问抛出 AttributeError。
        """
        overlay_parent = getattr(self, "_overlay_parent", None)
        if (
            overlay_parent is not None
            and obj is overlay_parent
            and event.type() == QEvent.Type.Resize
        ):
            try:
                self.setGeometry(overlay_parent.rect())
            except RuntimeError:  # C++ 对象已销毁
                return False
        return False

    # ------------------------------------------------------------------
    # 绘制
    # ------------------------------------------------------------------

    def _on_theme_changed(self, _theme: str = "") -> None:
        """主题切换后重绘（颜色在绘制期现取）。"""
        self.update()

    def _variant_color(self) -> QColor:
        """当前变体的弧线颜色（绘制期现取，跟随主题与强调色变化）。"""
        # success 与 default 同取强调色，与 StyledProgress / StyledProgressCircle
        # 的 COLOR_CONFIG 约定保持一致
        if self._variant == "warning":
            return tm.warning
        if self._variant == "danger":
            return tm.danger
        return tm.accent

    def _backdrop_color(self) -> QColor:
        """当前遮罩填充色（绘制期现取，跟随主题与强调色变化）。

        dim 遮罩按主题分支：深色=半透明黑、浅色=亮色 scrim（``tm.scrim``），
        两种模式保持相同透明度，仅反转颜色亮度；opaque 始终为主题表面色
        （启动屏）。
        """
        if self._backdrop == "opaque":
            return QColor(tm.surface)
        return QColor(tm.scrim)

    def _sweep_state(self) -> tuple[float, float]:
        """由周期相位算出运动弧的头部角度（Qt 角度约定）与当前扫角。

        以「距 12 点钟的顺时针行程」建模：头尾各自在一个周期内平均转过 360°，
        叠加一对反相正弦速度调制（头快则尾慢），因此：

        1. 两端角速度恒为正 —— 头部始终向前、拖尾只会追赶，不会倒退；
        2. 扫角在 ``MIN_SWEEP_DEG`` / ``MAX_SWEEP_DEG`` 之间平滑往返；
        3. 周期首尾状态一致，衔接无缝。

        Returns:
            tuple[float, float]: ``(头部角度, 扫角)``。头部角度为 Qt 角度
            （0° 在 3 点钟、逆时针为正），扫角为沿顺时针方向的弧长（度）。
        """
        return sweep_state_at(self._phase_ms / self.CYCLE_MS)

    def _spinner_geometry(self) -> tuple[QRectF, float]:
        """返回圆环的绘制矩形与笔宽（``_paint_spinner`` 与脏区计算共用）。

        尺寸推导与历史实现完全一致：按档位取直径/笔宽，空间不足时等比缩小，
        笔宽不超过半径（避免自交）。

        Returns:
            ``(circle_rect, stroke)``：圆环外接矩形与笔宽；尺寸非法时返回
            ``(QRectF(), 0.0)``。
        """
        config = self.SIZE_CONFIG[self._size]
        stroke = float(config["stroke"])
        diameter = float(config["size"])

        # 空间不足时等比缩小，避免圆环被裁切（遮罩模式下父控件可能较小）
        available = float(min(self.width(), self.height())) - stroke
        if available < diameter:
            ratio = max(0.0, available / diameter)
            diameter *= ratio
            stroke = max(1.0, stroke * ratio)
        if diameter <= 0:
            return QRectF(), 0.0
        # 笔宽不超过半径，避免自交
        stroke = min(stroke, diameter / 2.0)

        radius = (diameter - stroke) / 2.0
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        return QRectF(cx - radius, cy - radius, radius * 2.0, radius * 2.0), stroke

    def _spinner_dirty_rect(self) -> QRect:
        """返回圆环动画的最小重绘区域（外扩抗锯齿与笔宽余量）。

        遮罩模式下本控件铺满整个客户区（1800×1200 物理像素量级）。若每帧
        ``update()`` 全窗重绘，一帧要重写整块遮罩底色，16ms 内做不完就掉帧，
        表现为圆环「一跳一跳」。只重绘圆环所在小方块即可让动画回到逐帧平滑。

        Returns:
            QRect: 圆环外接矩形外扩后的整数矩形，已与控件矩形求交。
        """
        circle, stroke = self._spinner_geometry()
        if stroke <= 0.0 or circle.isNull():
            return self.rect()
        margin = stroke + 2.0  # 抗锯齿与 RoundCap 的外溢余量
        return (
            circle.adjusted(-margin, -margin, margin, margin)
            .toAlignedRect()
            .intersected(self.rect())
        )

    def paintEvent(self, event: QPaintEvent) -> None:
        """绘制遮罩（可选）与旋转圆环。"""
        painter = QPainter(self)
        if not painter.isActive():
            return

        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)

            if self._overlay:
                # 遮罩底色：dim 半透明黑色压暗（在同色卡片/浅色内容上都能看出
                # 「内容被遮住」）/ opaque 主题表面色实色（启动屏，只留圆环可见）。
                # 注意：Qt 已把画笔裁剪到本次脏区，逐帧动画只重绘圆环小方块，
                # 这里的全窗 fillRect 实际成本与脏区面积成正比。
                painter.fillRect(self.rect(), self._backdrop_color())

            if self._spinner_enabled:
                self._paint_spinner(painter)
        finally:
            if painter.isActive():
                painter.end()

    def _paint_spinner(self, painter: QPainter) -> None:
        """在控件中心绘制纯色圆角运动弧。"""
        circle_rect, stroke = self._spinner_geometry()
        if stroke <= 0.0 or circle_rect.isNull():
            return

        painter.setBrush(Qt.BrushStyle.NoBrush)

        # 纯色圆角弧：头部（起点）位于顺时针前进侧，弧体逆时针向后延伸当前扫角。
        # 无轨道底环、无透明度渐变 —— Win11 ProgressRing 的观感即
        # 「实色弧 + 两端 RoundCap + 弧长呼吸式伸缩 + 整体旋转」。
        head_deg, sweep = self._sweep_state()
        painter.setPen(
            QPen(
                self._variant_color(),
                stroke,
                Qt.PenStyle.SolidLine,
                Qt.PenCapStyle.RoundCap,
            )
        )
        painter.drawArc(
            circle_rect,
            int(round(head_deg * 16)),
            int(round(sweep * 16)),
        )
