"""Styled Button component - matches web button exactly."""

from __future__ import annotations

from PySide6.QtWidgets import QPushButton, QSizePolicy
from PySide6.QtCore import Qt, QRectF, QSize, QPropertyAnimation, QEasingCurve, Property
from PySide6.QtGui import QPainter, QColor, QPaintEvent, QFont, QPen, QFontMetrics, QPainterPath
from PySide6.QtSvg import QSvgRenderer
from pathlib import Path
import time

from theme import tm
from sopeek.core.managers.frame_scheduler import frame_scheduler

# 按钮配色映射缓存：(is_dark) → color_map。主题切换时以 is_dark_theme()
# 为 key 自动失效，避免每次 paintEvent 重复解析主题颜色；并监听
# theme_changed / colors_updated 兜底清空（覆盖同主题重设、强调色单独
# 变化等场景：primary 底色直接取自 accent，而缓存键不含 accent）。
_COLOR_MAP_CACHE: dict = {}


def _clear_color_map_cache(*_args) -> None:
    _COLOR_MAP_CACHE.clear()


tm.theme_changed.connect(_clear_color_map_cache)
tm.colors_updated.connect(_clear_color_map_cache)


class StyledButton(QPushButton):
    """A styled button matching the web component exactly.
    
    Variants: primary, secondary, ghost, danger, info
    Sizes: sm, default, lg
    Icon modes: text-only, icon-only, icon+text
    Icon position: left (default), right
    """

    @staticmethod
    def _get_color_map():
        # 结果缓存：配色只依赖主题（dark/light），主题切换后 tm 颜色变化，
        # 以 is_dark_theme() 为 key 自然失效，避免每次 paintEvent 重复解析。
        cache_key = tm.is_dark_theme()
        cached = _COLOR_MAP_CACHE.get(cache_key)
        if cached is not None:
            return cached
        color_map = {
            ("primary", "bg"): tm.accent,
            ("primary", "bg_hover"): tm.accent_hover,
            ("primary", "bg_active"): tm.accent_active,
            ("primary", "text"): tm.white,
            ("primary", "shadow"): tm.accent_alpha(76),
            # secondary：浅深模式保持相同透明度，仅按主题反转颜色亮度。
            ("secondary", "bg"): (
                tm.alpha_of(tm.mid, 20) if tm.is_dark_theme()
                else tm.alpha_of(tm.text, 20)
            ),
            ("secondary", "bg_hover"): (
                tm.alpha_of(tm.mid, 50) if tm.is_dark_theme()
                else tm.alpha_of(tm.text, 50)
            ),
            ("secondary", "bg_active"): (
                tm.alpha_of(tm.mid, 40) if tm.is_dark_theme()
                else tm.alpha_of(tm.text, 40)
            ),
            ("secondary", "text"): tm.text,
            ("secondary", "text_hover"): tm.text,
            ("secondary", "border"): (
                tm.alpha_of(tm.mid, 40) if tm.is_dark_theme()
                else tm.control_border
            ),
            ("secondary", "border_hover"): (
                tm.alpha_of(tm.mid, 60) if tm.is_dark_theme()
                else tm.control_border_strong
            ),
            ("ghost", "bg"): tm.transparent,
            # ghost hover/active：两种模式保持相同透明度。
            ("ghost", "bg_hover"): tm.alpha_of(tm.text, 15),
            ("ghost", "bg_active"): tm.alpha_of(tm.text, 15),
            ("ghost", "text"): tm.text,
            ("ghost", "text_hover"): tm.text,
            ("danger", "bg"): tm.transparent,
            ("danger", "bg_hover"): tm.alpha_of(tm.danger, 10),
            ("danger", "bg_active"): tm.alpha_of(tm.danger, 10),
            ("danger", "text"): tm.danger,
            ("info", "bg"): tm.transparent,
            ("info", "bg_hover"): tm.alpha_of(tm.info, 10),
            ("info", "bg_active"): tm.alpha_of(tm.info, 10),
            ("info", "text"): tm.info,
        }
        _COLOR_MAP_CACHE[cache_key] = color_map
        return color_map

    VARIANTS = ["primary", "secondary", "ghost", "danger", "info"]
    SIZES = ["sm", "default", "lg"]

    SIZE_CONFIG = {
        "sm": {"padding_h": 11, "padding_v": 4, "font_size": 10, "radius": 4, "icon_btn": (24, 24)},
        "default": {"padding_h": 16, "padding_v": 6, "font_size": 10, "radius": 5, "icon_btn": (29, 29)},
        "lg": {"padding_h": 22, "padding_v": 10, "font_size": 12, "radius": 8, "icon_btn": (35, 35)},
    }

    def __init__(
        self,
        text: str = "",
        variant: str = "primary",
        size: str = "default",
        icon: str = "",
        block: bool = False,
        loading: bool = False,
        parent=None,
        icon_position: str = "left",
        icon_anchor: str = "",
    ):
        # 兼容旧调用：部分旧布局曾把 SVG 路径作为第一个位置参数传入。
        # 路径必须进入 SVG 字段，绝不能作为按钮文字显示。
        text_value = str(text or "")
        icon_value = str(icon or "")
        if not icon_value and (text_value.lower().endswith(".svg") or Path(text_value).is_file()):
            icon_value = text_value
            text_value = ""
        super().__init__(text_value, parent)
        self._variant = variant if variant in self.VARIANTS else "primary"
        self._size = size if size in self.SIZES else "default"
        # SVG 路径始终走专用字段；无效路径不得作为普通文本绘制。
        self._icon = icon_value if not icon_value.lower().endswith(".svg") else ""
        self._svg_renderer = None  # 存储 SVG 渲染器（矢量渲染）
        self._svg_icon_path = None  # 存储 SVG 文件路径
        self._svg_content_cache = {}  # 缓存不同颜色的 SVG 渲染器
        self._svg_xml_cache = {}  # 缓存 (icon_path, color_hex) → 着色后的 SVG XML
        self._block = block
        self._loading = loading
        self._icon_position = icon_position if icon_position in ("left", "right") else "left"
        self._icon_anchor = str(icon_anchor or "")
        self._state = "normal"
        self._hovered = False
        self._pressed = False
        # 焦点描边只在「键盘操作引起的焦点切换」时显示（focus-visible 语义）。
        # 弹窗打开时会把初始焦点程序化落到首个按钮（OtherFocusReason），
        # 鼠标点击落焦是 MouseFocusReason，这些场景都不应显示描边。
        self._focus_visible = False
        self._spinner_angle = 0.0
        self._spinner_started = 0.0
        self._scale = 1.0
        self._scale_anim = None
        self._progress: float | None = None  # 运行时进度值（None = 非进度模式）

        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setFlat(True)
        self.setFocusPolicy(Qt.NoFocus)

        # 加载 SVG 图标（如果 icon 是文件路径）
        if icon_value and (icon_value.lower().endswith('.svg') or Path(icon_value).exists()):
            self._load_svg_icon(icon_value)
        
        # spinner 统一惰性管理：loading 模式启动后不停止（旧行为）；
        # 进度模式按需启停（见 set_progress / _start_spinner_timer）
        self._spinner_active = False
        if self._loading:
            self._start_spinner_timer()

        self._apply_size()
        self.update()

    def _load_svg_icon(self, icon_path: str) -> None:
        """加载 SVG 图标文件（使用 QSvgRenderer 矢量渲染）"""
        try:
            path = Path(icon_path)
            if path.exists() and path.is_file():
                # 直接存储路径，在渲染时动态修改颜色
                self._svg_icon_path = icon_path
                self._icon = ""  # 清空文本图标，使用 SVG
        except Exception:
            pass  # 如果加载失败，保持原有文本图标

    def set_svg_icon(self, svg_path: str) -> None:
        """Change the SVG icon at runtime (for play/pause toggle etc.)."""
        self._icon = ""
        self._load_svg_icon(svg_path)
        self._svg_content_cache.clear()
        self._svg_xml_cache.clear()
        self.update()

    def set_variant(self, variant: str) -> None:
        """Change the button variant at runtime (e.g. ``ghost`` -> ``primary``).

        Args:
            variant: One of ``primary`` / ``secondary`` / ``ghost`` /
                ``danger`` / ``info``.
        """
        if variant not in self.VARIANTS:
            variant = "primary"
        self._variant = variant
        self._svg_content_cache.clear()
        self._svg_xml_cache.clear()
        self.update()

    def _get_colored_svg_content(self, color: QColor) -> str:
        """获取带颜色的 SVG 内容（修改 SVG XML）。

        结果按 (icon_path, color_hex) 缓存：SVG 文件内容与替换后的颜色不随
        重绘变化，避免每次 paintEvent 都执行磁盘 IO 与正则替换。
        """
        if not self._svg_icon_path:
            return ""

        color_hex = color.name()
        # key 含主题维度：tm.process_svg 的 #FFF→surface/#000→text 映射依赖
        # 当前主题，固定色按钮（如 primary 的白色）在主题切换后必须重建。
        cache_key = (self._svg_icon_path, color_hex, tm.is_dark_theme())
        cached = self._svg_xml_cache.get(cache_key)
        if cached is not None:
            return cached

        try:
            # 读取 SVG 文件
            with open(self._svg_icon_path, 'r', encoding='utf-8') as f:
                svg_content = f.read()

            # 先通过 tm.process_svg() 将 #FFF→surface, #000→text
            svg_content = tm.process_svg(svg_content)

            # 替换所有剩余的 fill 和 stroke 颜色（保留 transparent）
            import re
            svg_content = re.sub(
                r'(fill|stroke)="(?!transparent)[^"]*"',
                lambda m: f'{m.group(1)}="{color_hex}"',
                svg_content
            )

            # CSS 类填色（如 <style>.b{fill:rgba(0,0,0,0.9)}</style>）同样统一到
            # 目标色：这类图标没有 fill 属性，上面的属性替换与下面的根元素补
            # fill 都覆盖不到，深色主题下会残留近黑色而看不清。
            svg_content = re.sub(
                r'(fill|stroke)(\s*:\s*)(?!transparent|none|url\()([^;}"\']+)',
                lambda m: f'{m.group(1)}{m.group(2)}{color_hex}',
                svg_content
            )

            # 对没有 fill 属性的 SVG 根元素添加默认 fill
            # 处理例如 github.svg/setting.svg 中 path 元素无 fill 属性的情况
            svg_content = re.sub(
                r'(<svg\b[^>]*)(>)',
                lambda m: f'{m.group(1)} fill="{color_hex}"{m.group(2)}'
                if 'fill=' not in m.group(1) else m.group(0),
                svg_content,
                count=1
            )

            self._svg_xml_cache[cache_key] = svg_content
            return svg_content
        except Exception:
            return ""

    #: spinner 旋转一圈的周期（秒）。旧实现 30 ms 走 6°，即 1.8 s 一圈。
    _SPINNER_PERIOD_S = 1.8

    def _spin(self) -> None:
        """按墙钟时间推进 spinner 角度（与帧率无关，高刷下不会变快）。"""
        elapsed = time.monotonic() - self._spinner_started
        self._spinner_angle = (elapsed / self._SPINNER_PERIOD_S) * 360.0 % 360.0
        self.update()

    def set_progress(self, value: float | None) -> None:
        """设置运行时进度模式（0.0 ~ 1.0），None 退出进度模式。

        进度模式下背景绘制为「轨道 + 按比例填充」、内容绘制为
        「旋转 spinner + 百分比文本」组合（见 paintEvent 进度分支）；
        传入 float 会被钳制到 [0.0, 1.0]，并启动 spinner 定时器
        驱动旋转；传入 None 退出进度模式——停止 spinner 定时器
        （loading 模式除外，loading 启动后不停止）并恢复普通绘制。

        Args:
            value: 进度值（[0.0, 1.0]）；None 表示退出进度模式。
        """
        if value is None:
            self._progress = None
            if not self._loading:
                self._stop_spinner_timer()
            self.update()
            return
        self._progress = max(0.0, min(1.0, float(value)))
        self._start_spinner_timer()
        self.update()

    def progress(self) -> float | None:
        """读取当前进度值。

        Returns:
            float | None: 进度模式下的进度值（[0.0, 1.0]）；
            非进度模式返回 None。
        """
        return self._progress

    def _start_spinner_timer(self) -> None:
        """启动 spinner 动画（跟随显示器刷新率逐帧重绘）。"""
        if self._spinner_active:
            return
        self._spinner_active = True
        if self._spinner_started <= 0.0:
            self._spinner_started = time.monotonic()
        frame_scheduler().subscribe(
            f"button.spinner:{id(self)}",
            self._spin,
            hz=None,
            priority=4,
            owner=self,
        )

    def _stop_spinner_timer(self) -> None:
        """停止 spinner 动画（未激活时不做任何事）。"""
        if not self._spinner_active:
            return
        self._spinner_active = False
        frame_scheduler().unsubscribe(f"button.spinner:{id(self)}")

    # ── Scale property for animation ─────────────────────────────

    @Property(float)
    def scale(self):
        return self._scale

    @scale.setter
    def scale(self, value: float):
        self._scale = value
        self.update()

    def _animate_scale(self, target: float, duration: int = 120, easing=QEasingCurve.OutCubic):
        """Animate scale to target value using stored animation."""
        self._scale_anim = QPropertyAnimation(self, b"scale")
        self._scale_anim.setDuration(duration)
        self._scale_anim.setEasingCurve(easing)
        self._scale_anim.setStartValue(self._scale)
        self._scale_anim.setEndValue(target)
        self._scale_anim.start()
        return self._scale_anim

    def _has_icon_and_text(self) -> bool:
        """Check if both icon and text are present."""
        return bool(self._icon and self.text())

    def _apply_size(self):
        config = self.SIZE_CONFIG[self._size]
        if (self._icon or self._svg_icon_path) and not self.text():
            # Icon-only button (text icon or SVG)
            w, h = config["icon_btn"]
            self.setFixedSize(int(w * 1.2), int(h * 1.2))
        elif self._block:
            base_h = 28 if self._size == "sm" else (40 if self._size == "lg" else 32)
            self.setMinimumHeight(int(base_h * 1.2))
            self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)
        else:
            base_h = 28 if self._size == "sm" else (40 if self._size == "lg" else 32)
            self.setMinimumHeight(int(base_h * 1.2))
            self._sync_text_minimum_width()

    def _content_min_width(self, text: str) -> int:
        """按 paintEvent 的实际绘制字体与内边距计算文本所需最小宽度。

        绘制使用 ``SIZE_CONFIG`` 的字号（Microsoft YaHei UI），而非控件当前
        字体（通常更小），尺寸约束必须对齐绘制字体，否则换成长文案（如快捷键
        捕获提示）时按钮宽度会小于文字实际占用而被裁切。
        """
        config = self.SIZE_CONFIG[self._size]
        font = QFont("Microsoft YaHei UI", config["font_size"], QFont.Normal)
        fm = QFontMetrics(font)
        lines = text.splitlines() or [text]
        text_w = max(fm.horizontalAdvance(line) for line in lines)
        padding = config["padding_h"] * 2
        icon_extra = 0
        if self._svg_icon_path and text:
            # SVG 图标 + 文字：图标与字号接近；锚点内嵌时左右各留 4px。
            icon_size = config["font_size"] + 1
            if self._icon_anchor and self._icon_anchor in text:
                icon_extra = icon_size + 8
            else:
                icon_extra = icon_size + 6
        elif self._icon and text:
            icon_extra = max(config["font_size"], 14) + 8
        return text_w + padding + icon_extra

    def _sync_text_minimum_width(self) -> None:
        """文本变化时同步最小宽度，保证完整显示不被裁切。"""
        text = self.text()
        if text:
            self.setMinimumWidth(self._content_min_width(text))
        else:
            self.setMinimumWidth(0)
        self.updateGeometry()

    def setText(self, text: str) -> None:
        super().setText(text)
        # 图标独占/块级按钮的尺寸由 fixedSize 或 Expanding 策略决定，不参与文本宽度约束
        if not hasattr(self, "_size"):
            return
        is_icon_only = (self._icon or self._svg_icon_path) and not text
        if is_icon_only or self._block:
            self.updateGeometry()
            return
        self._sync_text_minimum_width()

    def sizeHint(self):
        hint = super().sizeHint()
        if not hasattr(self, "_size"):
            return hint
        text = self.text()
        if not text or self._block:
            return hint
        return QSize(max(hint.width(), self._content_min_width(text)), hint.height())

    def _get_colors(self) -> dict:
        color_map = self._get_color_map()
        colors = {}
        for key in ("bg", "bg_hover", "bg_active", "text", "text_hover", "border", "border_hover", "shadow"):
            c = color_map.get((self._variant, key))
            if c is not None:
                colors[key] = c
        return colors

    def mousePressEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._state = "active"
            self._pressed = True
            self._animate_scale(0.99, 80, QEasingCurve.OutBack)
            self.update()
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.LeftButton:
            self._pressed = False
            if self._hovered:
                self._state = "hover"
            else:
                self._state = "normal"
            self._animate_scale(1.0, 120, QEasingCurve.OutCubic)
            self.update()
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        self._hovered = True
        self._state = "hover"
        self._animate_scale(1.0, 120, QEasingCurve.OutCubic)
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        self._state = "normal"
        self._animate_scale(1.0, 120, QEasingCurve.OutCubic)
        self.update()
        super().leaveEvent(event)

    def focusInEvent(self, event) -> None:
        """获得焦点时按焦点来源决定是否显示键盘焦点描边。

        仅 ``Tab`` / ``Shift+Tab`` / 快捷键等键盘焦点切换才显示描边；
        程序化落焦（弹窗初始焦点为 ``OtherFocusReason``）、鼠标点击
        （``MouseFocusReason``）、窗口激活恢复焦点等一律不显示。

        Args:
            event: Qt 焦点事件（携带 ``reason()``）。
        """
        reason = event.reason()
        self._focus_visible = reason in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
            Qt.FocusReason.ShortcutFocusReason,
        )
        self.update()
        super().focusInEvent(event)

    def focusOutEvent(self, event) -> None:
        """失去焦点时清除键盘焦点描边标记。"""
        self._focus_visible = False
        self.update()
        super().focusOutEvent(event)

    def paintEvent(self, event: QPaintEvent):
        colors = self._get_colors()
        config = self.SIZE_CONFIG[self._size]
        _shadow_color = tm.accent_alpha(76) or tm.alpha_of(tm.accent, 30)

        # Determine colors based on state
        if not self.isEnabled():
            # 禁用态：浅色用 text 低透明度（不再依赖 0.4 全局透明度叠乘，
            # 否则 mid 40% × 0.4 在浅色下几乎完全消失）
            if tm.is_dark_theme():
                bg = tm.alpha_of(tm.mid, 20) or tm.fill
                text_color = tm.alpha_of(tm.mid, 40) or tm.mid
            else:
                bg = tm.alpha_of(tm.text, 5)
                text_color = tm.text_disabled
        elif self._state == "active":
            bg = colors.get("bg_active", colors["bg"])
            text_color = colors.get("text_hover", colors["text"])
        elif self._state == "hover":
            bg = colors.get("bg_hover", colors["bg"])
            text_color = colors.get("text_hover", colors["text"])
        else:
            bg = colors["bg"]
            text_color = colors["text"]

        # Base button size (before scale)
        is_icon_only = self._icon and not self.text()
        has_icon_text = self._has_icon_and_text()

        if is_icon_only:
            btn_w = config["icon_btn"][0]
            btn_h = config["icon_btn"][1]
        elif self._block:
            btn_w = self.width()
            btn_h = 28 if self._size == "sm" else (40 if self._size == "lg" else 32)
        else:
            btn_w = self.width()
            btn_h = 28 if self._size == "sm" else (40 if self._size == "lg" else 32)

        # Center the button in the widget
        cx = self.width() / 2.0
        cy = self.height() / 2.0
        btn_x = cx - btn_w / 2.0
        btn_y = cy - btn_h / 2.0

        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            if not self.isEnabled():
                painter.setOpacity(0.4)

            # Draw press shadow (1.0 to 0.99 range, 0 offset) - before transform
            if self._variant == "primary" and self.isEnabled() and self._scale < 1.0:
                press_shadow_opacity = (1.0 - self._scale) / 0.01 * 0.3  # scale 0.99->1.0 maps to opacity 0.3->0
                painter.setOpacity(press_shadow_opacity)
                painter.setPen(Qt.NoPen)
                painter.setBrush(tm.with_alpha(_shadow_color, int(255 * press_shadow_opacity)))
                press_shadow_rect = QRectF(btn_x, btn_y, btn_w, btn_h)
                painter.drawRoundedRect(press_shadow_rect, config["radius"], config["radius"])
                painter.setOpacity(1.0)

            # Apply scale transform around button center
            if self._scale != 1.0:
                painter.translate(cx, cy)
                painter.scale(self._scale, self._scale)
                painter.translate(-cx, -cy)

            # Draw shadow for primary button
            if self._variant == "primary" and self.isEnabled():
                shadow_opacity = 0.3
                if self._state == "hover":
                    shadow_opacity = 0.4
                elif self._state == "active":
                    shadow_opacity = 0.2
                painter.setOpacity(shadow_opacity)
                painter.setPen(Qt.NoPen)
                painter.setBrush(tm.with_alpha(_shadow_color, int(255 * shadow_opacity)))
                shadow_rect = QRectF(btn_x, btn_y + 2, btn_w, btn_h)
                painter.drawRoundedRect(shadow_rect, config["radius"], config["radius"])
                painter.setOpacity(1.0 if self.isEnabled() else 0.4)

            # Draw background（进度模式：轨道 + 进度填充；普通模式：状态背景色）
            painter.setPen(Qt.NoPen)
            if self._progress is not None:
                # 轨道：低透明度 accent 圆角矩形（进度模式不响应 hover/active）
                painter.setBrush(tm.alpha_of(tm.accent, 60))
                painter.drawRoundedRect(
                    QRectF(btn_x, btn_y, btn_w, btn_h),
                    config["radius"],
                    config["radius"],
                )
                # 填充：圆角 clip 约束整按钮区域后按进度比例填充
                # （填充色用 colors["bg"]，primary 变体时即 accent）
                clip_path = QPainterPath()
                clip_path.addRoundedRect(
                    QRectF(btn_x, btn_y, btn_w, btn_h),
                    config["radius"],
                    config["radius"],
                )
                painter.save()
                painter.setClipPath(clip_path)
                painter.fillRect(
                    QRectF(btn_x, btn_y, btn_w * self._progress, btn_h),
                    colors["bg"],
                )
                painter.restore()
            else:
                painter.setBrush(bg)
                painter.drawRoundedRect(
                    QRectF(btn_x, btn_y, btn_w, btn_h),
                    config["radius"],
                    config["radius"],
                )

            # 键盘焦点描边：弹窗内用方向键把焦点移到按钮上时，必须有可见
            # 反馈（用户实测要求）。仅键盘焦点切换（_focus_visible）时绘制，
            # 弹窗打开的初始落焦与鼠标操作都不显示。
            # 按钮通常铺满自身控件矩形，描边必须画在**内部**（外侧会被裁掉）；
            # primary / danger 的底色本身就是 accent，用白色描边保证对比度。
            if self._focus_visible and self.hasFocus() and self.isEnabled():
                ring_color = (
                    QColor(255, 255, 255, 220)
                    if self._variant in ("primary", "danger")
                    else tm.accent
                )
                painter.setBrush(Qt.NoBrush)
                painter.setPen(QPen(ring_color, 2))
                inset = 1.5
                painter.drawRoundedRect(
                    QRectF(
                        btn_x + inset,
                        btn_y + inset,
                        btn_w - inset * 2,
                        btn_h - inset * 2,
                    ),
                    config["radius"] - inset,
                    config["radius"] - inset,
                )
                painter.setPen(Qt.NoPen)

            # 进度模式：spinner + 百分比文本组合水平居中（优先于 loading 分支）
            if self._progress is not None:
                progress_text = f"{int(round(self._progress * 100))}%"
                font = QFont("Microsoft YaHei UI", config["font_size"], QFont.Normal)
                text_w = QFontMetrics(font).horizontalAdvance(progress_text)
                spinner_r = 6
                gap = 6  # spinner 与百分比文本的间距
                content_w = spinner_r * 2 + gap + text_w
                content_x = cx - content_w / 2.0
                # spinner 圆圈：text_color 描边、起角随 _spinner_angle 旋转、270° 扫角
                painter.setPen(QPen(text_color, 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawArc(
                    int(content_x), int(cy - spinner_r),
                    int(spinner_r * 2), int(spinner_r * 2),
                    self._spinner_angle * 16,
                    270 * 16,
                )
                # 百分比文本：spinner 右侧 gap 间距后绘制，垂直居中
                painter.setFont(font)
                painter.setPen(text_color)
                painter.drawText(
                    QRectF(content_x + spinner_r * 2 + gap, btn_y, text_w, btn_h),
                    Qt.AlignCenter,
                    progress_text,
                )
                return

            # Draw loading spinner
            if self._loading:
                spinner_cx = cx
                spinner_cy = cy
                r = 7
                painter.setPen(QPen(tm.alpha_of(tm.text, 63), 2))
                painter.setBrush(Qt.NoBrush)
                painter.drawArc(
                    int(spinner_cx - r), int(spinner_cy - r),
                    int(r * 2), int(r * 2),
                    self._spinner_angle * 16,
                    270 * 16
                )
                return

            font_size = config["font_size"]

            # Draw icon + text combination
            if has_icon_text:
                icon_size = max(font_size, 14)
                font_icon = QFont("Segoe UI Symbol", icon_size, QFont.Normal)
                painter.setFont(font_icon)
                painter.setPen(text_color)

                # Calculate text width to adjust button sizing
                text_content = self.text()
                font_text = QFont("Microsoft YaHei UI", font_size, QFont.Normal)
                painter.setFont(font_text)
                text_metrics = painter.fontMetrics()
                text_width = text_metrics.horizontalAdvance(text_content)

                # Icon metrics
                painter.setFont(font_icon)
                icon_metrics = painter.fontMetrics()
                icon_w = icon_metrics.horizontalAdvance(self._icon)

                gap = 8  # gap between icon and text (matching web)
                content_w = icon_w + gap + text_width
                content_h = btn_h

                # Starting x position for centering content
                content_start_x = cx - content_w / 2
                content_y = btn_y

                if self._icon_position == "left":
                    # Draw icon
                    painter.setFont(font_icon)
                    painter.drawText(
                        QRectF(content_start_x, content_y, icon_w, content_h),
                        Qt.AlignCenter,
                        self._icon,
                    )
                    # Draw text
                    painter.setFont(font_text)
                    painter.drawText(
                        QRectF(content_start_x + icon_w + gap, content_y, text_width, content_h),
                        Qt.AlignLeft | Qt.AlignVCenter,
                        text_content,
                    )
                else:  # icon on right
                    # Draw text
                    painter.setFont(font_text)
                    painter.drawText(
                        QRectF(content_start_x, content_y, text_width, content_h),
                        Qt.AlignLeft | Qt.AlignVCenter,
                        text_content,
                    )
                    # Draw icon
                    painter.setFont(font_icon)
                    painter.drawText(
                        QRectF(content_start_x + text_width + gap, content_y, icon_w, content_h),
                        Qt.AlignCenter,
                        self._icon,
                    )

            elif self._icon:
                # Icon-only button (文本图标)
                icon_font_size = max(font_size, 16)
                font = QFont("Segoe UI Symbol", icon_font_size, QFont.Normal)
                painter.setFont(font)
                painter.setPen(text_color)
                painter.drawText(
                    QRectF(btn_x, btn_y, btn_w, btn_h),
                    Qt.AlignCenter,
                    self._icon,
                )
            
            elif self._svg_icon_path:
                # SVG 图标按钮：支持「纯图标」与「图标 + 文字」两种形态。
                colored_svg = self._get_colored_svg_content(text_color)
                renderer = None
                if colored_svg:
                    color_key = (text_color.name(), tm.is_dark_theme())
                    if color_key not in self._svg_content_cache:
                        candidate = QSvgRenderer(colored_svg.encode("utf-8"))
                        if candidate.isValid():
                            self._svg_content_cache[color_key] = candidate
                    renderer = self._svg_content_cache.get(color_key)

                if self.text():
                    # 图标缩到与文字接近的大小，并按文字大写字母的视觉中心对齐，
                    # 避免 SVG 图标相对文字偏高/偏低。
                    icon_size = font_size + 1
                    font_text = QFont(
                        "Microsoft YaHei UI", font_size, QFont.Normal
                    )
                    fm_text = QFontMetrics(font_text)
                    text_width = fm_text.horizontalAdvance(self.text())
                    text_top = btn_y + (btn_h - fm_text.height()) / 2.0
                    baseline = text_top + fm_text.ascent()
                    icon_center_y = baseline - fm_text.capHeight() / 2.0

                    anchor_index = (
                        self.text().find(self._icon_anchor)
                        if self._icon_anchor
                        else -1
                    )
                    if anchor_index >= 0:
                        # 锚点内嵌：把图标插到指定文字前面（如「前往[图标]Github…」）。
                        prefix = self.text()[:anchor_index]
                        suffix = self.text()[anchor_index:]
                        prefix_w = fm_text.horizontalAdvance(prefix)
                        suffix_w = fm_text.horizontalAdvance(suffix)
                        icon_gap = 4
                        content_w = (
                            prefix_w + icon_gap + icon_size + icon_gap + suffix_w
                        )
                        start_x = cx - content_w / 2.0
                        prefix_x = start_x
                        icon_x = prefix_x + prefix_w + icon_gap
                        text_x = icon_x + icon_size + icon_gap
                        if renderer is not None:
                            renderer.render(
                                painter,
                                QRectF(
                                    icon_x,
                                    icon_center_y - icon_size / 2.0,
                                    icon_size,
                                    icon_size,
                                ),
                            )
                        painter.setFont(font_text)
                        painter.setPen(text_color)
                        painter.drawText(
                            QRectF(prefix_x, btn_y, prefix_w, btn_h),
                            Qt.AlignLeft | Qt.AlignVCenter,
                            prefix,
                        )
                        painter.drawText(
                            QRectF(text_x, btn_y, suffix_w, btn_h),
                            Qt.AlignLeft | Qt.AlignVCenter,
                            suffix,
                        )
                    else:
                        gap = 6
                        content_w = icon_size + gap + text_width
                        start_x = cx - content_w / 2.0
                        if self._icon_position == "right":
                            text_x = start_x
                            icon_x = start_x + text_width + gap
                        else:
                            icon_x = start_x
                            text_x = start_x + icon_size + gap
                        if renderer is not None:
                            renderer.render(
                                painter,
                                QRectF(
                                    icon_x,
                                    icon_center_y - icon_size / 2.0,
                                    icon_size,
                                    icon_size,
                                ),
                            )
                        painter.setFont(font_text)
                        painter.setPen(text_color)
                        painter.drawText(
                            QRectF(text_x, btn_y, text_width, btn_h),
                            Qt.AlignLeft | Qt.AlignVCenter,
                            self.text(),
                        )
                else:
                    icon_size = max(font_size, 16)
                    icon_rect = QRectF(
                        cx - icon_size / 2,
                        cy - icon_size / 2,
                        icon_size,
                        icon_size,
                    )
                    if renderer is not None:
                        renderer.render(painter, icon_rect)

            elif self.text():
                # Text-only button
                font = QFont("Microsoft YaHei UI", font_size, QFont.Normal)
                painter.setFont(font)
                painter.setPen(text_color)
                painter.drawText(
                    QRectF(btn_x, btn_y, btn_w, btn_h),
                    Qt.AlignCenter,
                    self.text(),
                )
        finally:
            painter.end()
