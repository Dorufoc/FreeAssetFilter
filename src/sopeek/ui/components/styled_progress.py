"""Styled Progress component - matches web progress bar exactly."""

from PySide6.QtWidgets import QWidget, QVBoxLayout, QHBoxLayout, QLabel, QSizePolicy
from PySide6.QtCore import Qt, QRectF, QPropertyAnimation, QEasingCurve, Property
from PySide6.QtGui import QColor, QPainter, QPaintEvent, QFont, QHideEvent, QShowEvent
import time

from theme import tm
from sopeek.core.managers.frame_scheduler import frame_scheduler
from sopeek.ui.theme.app_stylesheet import register_widget_qss


class StyledProgress(QWidget):
    """A styled linear progress bar matching the web component exactly.
    
    Variants: default, success, warning, danger
    Sizes: sm (4px), default (8px), lg (12px)
    Features: label support, striped animation, inline label mode
    """

    #: 变体 → 主题令牌名。历史实现把 QColor 直接快照进类字典，导入后
    #: 主题色变化不再更新；改为存令牌名，绘制期经 :meth:`variant_color`
    #: 实时解析，跟随强调色/明暗变化（与 StyledLoading 绘制期取色一致）。
    COLOR_CONFIG = {
        "default": "accent",
        "success": "accent",
        "warning": "warning",
        "danger": "danger",
    }

    @classmethod
    def variant_color(cls, variant: str) -> QColor:
        """返回变体对应的当前主题色（绘制期现取，跟随强调色/明暗变化）。

        白名单之外的变体回退 ``default`` → 强调色。

        Args:
            variant: 变体名（``default`` / ``success`` / ``warning`` / ``danger``）。

        Returns:
            QColor: 当前主题下的变体颜色。
        """
        return getattr(tm, cls.COLOR_CONFIG.get(variant, "accent"))

    SIZE_CONFIG = {
        "sm": {"track_height": 4, "font_size": 11},
        "default": {"track_height": 8, "font_size": 12},
        "lg": {"track_height": 12, "font_size": 12},
    }

    def __init__(
        self,
        value: float = 0.0,
        size: str = "default",
        variant: str = "default",
        striped: bool = False,
        label_title: str = "",
        label_value: str = "",
        label_inline: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._value = max(0.0, min(1.0, value))
        self._size = size if size in self.SIZE_CONFIG else "default"
        self._variant = variant if variant in self.COLOR_CONFIG else "default"
        self._striped = striped
        self._label_title = label_title
        self._label_value = label_value
        self._label_inline = label_inline
        self._stripe_offset = 0.0
        self._stripe_started = 0.0
        self._stripe_active = False

        self._label_layout = None
        self._inline_label = None
        self._track_widget = None

        self._setup_ui()

        if striped and self.isVisible():
            self._start_stripe_animation()

    def showEvent(self, event: QShowEvent) -> None:
        """可见时才订阅条纹节拍（隐藏的进度条不应常驻占帧）。"""
        super().showEvent(event)
        if self._striped:
            self._start_stripe_animation()

    def hideEvent(self, event: QHideEvent) -> None:
        """隐藏即停表，回到空闲降频。"""
        self._stop_stripe_animation()
        super().hideEvent(event)

    def _setup_ui(self):
        config = self.SIZE_CONFIG[self._size]

        main_layout = QVBoxLayout(self)
        main_layout.setContentsMargins(0, 0, 0, 0)
        main_layout.setSpacing(0)

        # Label row (top labels)
        if self._label_title or self._label_value:
            self._label_layout = QHBoxLayout()
            self._label_layout.setContentsMargins(0, 0, 0, 6)
            self._label_layout.setSpacing(0)

            self._title_label = QLabel(self._label_title)
            title_font = QFont("Microsoft YaHei UI", config["font_size"])
            title_font.setWeight(QFont.Weight.Normal)
            self._title_label.setFont(title_font)
            register_widget_qss(self._title_label,(f"color: {tm.qss_color(tm.text_secondary)};"))
            self._label_layout.addWidget(self._title_label)

            self._label_layout.addStretch()

            self._value_label = QLabel(self._label_value)
            value_font = QFont("Microsoft YaHei UI", config["font_size"])
            value_font.setWeight(QFont.Weight.Normal)
            self._value_label.setFont(value_font)
            register_widget_qss(self._value_label,(f"color: {tm.qss_color(tm.text_secondary)};"))
            self._label_layout.addWidget(self._value_label)

            main_layout.addLayout(self._label_layout)

        # Inline label or track row
        row_layout = QHBoxLayout()
        row_layout.setContentsMargins(0, 0, 0, 0)
        row_layout.setSpacing(10)

        if self._label_inline:
            self._inline_label = QLabel(f"{int(self._value * 100)}%")
            inline_font = QFont("Microsoft YaHei UI", config["font_size"])
            self._inline_label.setFont(inline_font)
            register_widget_qss(self._inline_label,(f"color: {tm.qss_color(tm.text_secondary)};"))
            self._inline_label.setMinimumWidth(42)
            row_layout.addWidget(self._inline_label)

        self._track_widget = ProgressTrack(
            value=self._value,
            track_height=config["track_height"],
            variant=self._variant,
            striped=self._striped,
        )
        row_layout.addWidget(self._track_widget, stretch=1)

        main_layout.addLayout(row_layout)

        # Set fixed height (never smaller than the layout's actual hint,
        # otherwise top/inline labels clip vertically on Windows DPI fonts).
        total_h = config["track_height"] + 8
        if self._label_layout:
            total_h += config["font_size"] + 6
        self.setFixedHeight(max(total_h, main_layout.sizeHint().height()))
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    #: 条纹移动一个完整周期的时间（毫秒）。旧实现 50 ms 走 1/16，即 800 ms。
    _STRIPE_PERIOD_MS = 800.0

    def _start_stripe_animation(self) -> None:
        """启动条纹滚动（60Hz 订阅 + 墙钟相位，与显示帧率无关）。"""
        if self._stripe_active:
            return
        self._stripe_active = True
        self._stripe_started = time.monotonic()
        frame_scheduler().subscribe(
            f"progress.stripe:{id(self)}",
            self._on_stripe_tick,
            hz=60.0,
            priority=4,
            owner=self,
        )

    def _stop_stripe_animation(self) -> None:
        """停止条纹滚动（隐藏 / 非线性视图时释放帧预算）。"""
        if not self._stripe_active:
            return
        self._stripe_active = False
        frame_scheduler().unsubscribe(f"progress.stripe:{id(self)}")

    def _on_stripe_tick(self) -> None:
        """按墙钟时间推进条纹偏移（高刷下速度不变）。"""
        elapsed_ms = (time.monotonic() - self._stripe_started) * 1000.0
        offset = (elapsed_ms / self._STRIPE_PERIOD_MS * 16.0) % 16.0
        if offset == self._stripe_offset:
            return
        self._stripe_offset = offset
        if self._track_widget:
            self._track_widget.stripe_offset = self._stripe_offset

    @Property(float)
    def value(self):
        return self._value

    @value.setter
    def value(self, v: float):
        self._value = max(0.0, min(1.0, v))
        if self._track_widget:
            self._track_widget.value = self._value
        if self._label_inline and self._inline_label:
            self._inline_label.setText(f"{int(self._value * 100)}%")

    @property
    def size_variant(self) -> str:
        return self._size

    @size_variant.setter
    def size_variant(self, v: str):
        if v not in self.SIZE_CONFIG:
            return
        self._size = v
        if self._track_widget:
            self._track_widget.track_height = self.SIZE_CONFIG[v]["track_height"]

    @property
    def variant(self) -> str:
        return self._variant

    @variant.setter
    def variant(self, v: str):
        if v not in self.COLOR_CONFIG:
            return
        self._variant = v
        if self._track_widget:
            self._track_widget.variant = v

    def set_label(self, title: str = "", value: str = ""):
        """Update top labels."""
        self._label_title = title
        self._label_value = value
        if self._label_layout:
            self._title_label.setText(title)
            self._value_label.setText(value)

    def set_value_label(self, text: str):
        """Update inline value label."""
        if self._inline_label:
            self._inline_label.setText(text)


class ProgressTrack(QWidget):
    """The track widget that handles progress bar painting."""

    def __init__(
        self,
        value: float = 0.0,
        track_height: int = 8,
        variant: str = "default",
        striped: bool = False,
        parent=None,
    ):
        super().__init__(parent)
        self._value = value
        self._track_height = track_height
        self._variant = variant
        self._striped = striped
        self._stripe_offset = 0.0
        self._anim_value = value

        self.setMinimumHeight(track_height)
        self.setMinimumWidth(60)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

        # Width animation
        self._width_anim = QPropertyAnimation(self, b"anim_value")
        self._width_anim.setDuration(400)
        self._width_anim.setEasingCurve(QEasingCurve.InOutCubic)

    @Property(float)
    def anim_value(self):
        return self._anim_value

    @anim_value.setter
    def anim_value(self, v: float):
        self._anim_value = v
        self.update()

    @property
    def value(self) -> float:
        return self._value

    @value.setter
    def value(self, v: float):
        self._value = max(0.0, min(1.0, v))

        # Get current animated position as start point
        if self._width_anim.state() == QPropertyAnimation.State.Running:
            current = self._width_anim.currentValue()
            if current is not None:
                start = float(current)
            else:
                start = self._anim_value
        else:
            start = self._anim_value

        # Duration proportional to distance (min 50ms, max 400ms)
        distance = abs(self._value - start)
        duration = max(50, int(400 * distance)) if distance > 0.01 else 50

        self._width_anim.stop()
        self._width_anim.setDuration(duration)
        self._width_anim.setStartValue(start)
        self._width_anim.setEndValue(self._value)
        self._width_anim.start()
        self.update()

    @property
    def track_height(self) -> int:
        return self._track_height

    @track_height.setter
    def track_height(self, h: int):
        self._track_height = h
        self.setMinimumHeight(h)
        self.update()

    @property
    def variant(self) -> str:
        return self._variant

    @variant.setter
    def variant(self, v: str):
        self._variant = v
        self.update()

    @property
    def stripe_offset(self) -> float:
        return self._stripe_offset

    @stripe_offset.setter
    def stripe_offset(self, v: float):
        self._stripe_offset = v
        self.update()

    def paintEvent(self, event: QPaintEvent):
        painter = QPainter(self)
        if not painter.isActive():
            return

        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)

            radius = float(self._track_height) / 2.0
            fill_width = float(self.width()) * self._anim_value

            # Track background
            bg_color = (
                tm.alpha_of(tm.mid, 40) if tm.is_dark_theme()
                else tm.alpha_of(tm.text, 8)
            )
            painter.setBrush(bg_color)
            painter.drawRoundedRect(
                QRectF(0, 0, float(self.width()), float(self._track_height)),
                radius,
                radius,
            )

            # Track fill - draw with proper rounded ends
            if fill_width > 0:
                fill_color = StyledProgress.variant_color(self._variant)
                painter.setBrush(fill_color)

                # Draw rounded rect exactly at fill width
                # Both ends are always rounded (left and right)
                painter.drawRoundedRect(
                    QRectF(0, 0, fill_width, float(self._track_height)),
                    radius,
                    radius,
                )

                # Striped overlay
                if self._striped and fill_width > 0:
                    painter.save()
                    painter.setClipRect(
                        QRectF(0, 0, fill_width, float(self._track_height))
                    )
                    self._draw_stripes(painter, fill_width)
                    painter.restore()
        finally:
            if painter.isActive():
                painter.end()

    def _draw_stripes(self, painter: QPainter, fill_width: float):
        """Draw diagonal stripes on the fill."""
        stripe_size = 16.0
        offset = self._stripe_offset

        painter.setPen(Qt.PenStyle.NoPen)
        # 条纹：深色用 text（白）提亮；浅色下 text 是近黑会把 accent 弄脏，
        # 改固定白色高光，保持"光泽"语义。
        stripe_color = tm.alpha_of(
            tm.text if tm.is_dark_theme() else tm.white, 15
        )

        # Draw 45-degree diagonal stripes
        h = float(self._track_height)
        x = -stripe_size + offset
        while x < fill_width + stripe_size:
            points = [
                (x, 0),
                (x + stripe_size / 2, 0),
                (x + stripe_size / 2 + h, h),
                (x + h, h),
            ]
            from PySide6.QtGui import QPolygonF
            from PySide6.QtCore import QPointF
            polygon = QPolygonF([QPointF(p[0], p[1]) for p in points])
            painter.setBrush(stripe_color)
            painter.drawPolygon(polygon)

            # Second stripe in the pattern
            points2 = [
                (x + stripe_size, 0),
                (x + stripe_size * 1.5, 0),
                (x + stripe_size * 1.5 + h, h),
                (x + stripe_size + h, h),
            ]
            polygon2 = QPolygonF([QPointF(p[0], p[1]) for p in points2])
            painter.drawPolygon(polygon2)

            x += stripe_size * 2
