"""Styled InfoCard component - matches web info-card exactly."""

from __future__ import annotations

import time
from collections import OrderedDict

from PySide6.QtWidgets import (
    QWidget, QVBoxLayout, QHBoxLayout, QSizePolicy,
)
from PySide6.QtCore import (
    Qt, Signal, QRectF, QPropertyAnimation, QEasingCurve, QTimer,
    Property, QParallelAnimationGroup, QVariantAnimation, QEvent,
    QAbstractAnimation,
)
from PySide6.QtGui import (
    QPainter, QColor, QPaintEvent, QFont, QFontMetrics,
    QPen, QBrush, QMouseEvent, QConicalGradient,
    QLinearGradient, QPainterPath, QPixmap,
)

from theme import tm
from components.icon_utils import render_svg_icon
from components.styled_button import StyledButton

from sopeek.core.managers.frame_scheduler import frame_scheduler
from sopeek.utils.animation_settings import is_animation_enabled
from components.file_card_core import (
    MEDIA_ICON_SCALE,
    format_card_tooltip,
    PREVIEW_EDGE_FADE_MS,
    PREVIEW_FPS,
    PreviewEffectRenderer,
    build_preview_palette,
    clear_card_text_caches,
    get_card_font,
    get_card_font_metrics,
    layout_card_title,
    make_preview_gradient,
    paint_thumbnail_type_badge,
    paint_two_line_title,
)


# 图标相对 media 区域的放大系数（与文件选择器卡片共用 card_core 参数）。
_MEDIA_ICON_SCALE: float = MEDIA_ICON_SCALE

# hover 图标缩放动画总开关已于 2026-10 审查后移除（此前的实现为 hover 时驱动
# media_scale 进度）：相关动画对象、Property 与绘制分支一并删除，卡片 hover
# 仅保留覆盖层淡入/滑入反馈。

# 绘制热路径缓存：配色只依赖主题（dark/light），切换时以 is_dark_theme 为 key 失效；
# 配置缓存按 (layout_mode, size_overrides) 失效。
_INFO_CARD_COLORS_CACHE: dict = {}
_CARD_CONFIG_CACHE: dict = {}
# 安全预览色板缓存：按暗色/浅色分别对应 tm.is_dark_theme()，仅主题/强调色
# 信号路径重建；绘制帧只读。只用于储存池卡片的预览态流光/扫光/底色。
_INFO_PREVIEW_PALETTE_CACHE: dict = {}


def _clear_info_card_color_cache(*_args) -> None:
    """主题/配色变化时清空配色缓存（兜底覆盖同主题重设、热更新）。"""
    global _THEME_EPOCH
    _INFO_CARD_COLORS_CACHE.clear()
    _INFO_PREVIEW_PALETTE_CACHE.clear()
    _THEME_EPOCH += 1


tm.theme_changed.connect(_clear_info_card_color_cache)
tm.colors_updated.connect(_clear_info_card_color_cache)


def _get_preview_palette() -> dict:
    """读取当前明暗模式的安全预览色板（miss 时构建一次并缓存）。"""
    dark = bool(tm.is_dark_theme())
    palette = _INFO_PREVIEW_PALETTE_CACHE.get(dark)
    if palette is None:
        palette = build_preview_palette(QColor(tm.accent), dark)
        _INFO_PREVIEW_PALETTE_CACHE[dark] = palette
    return palette


def _blend_card_colors(start: QColor, end: QColor, amount: float) -> QColor:
    """按 RGBA 线性插值两张卡片底色（淡入/淡出与选中叠加用，不修改入参）。"""
    t = max(0.0, min(1.0, float(amount)))
    return QColor(
        int(round(start.red() + (end.red() - start.red()) * t)),
        int(round(start.green() + (end.green() - start.green()) * t)),
        int(round(start.blue() + (end.blue() - start.blue()) * t)),
        int(round(start.alpha() + (end.alpha() - start.alpha()) * t)),
    )


# ── 绘制热路径缓存（全部有界 LRU / 固定小表，均有明确失效路径）─────────────
# 主题色代次：tm.theme_changed / colors_updated 时自增，用于让依赖主题色的
# 缓存（hover 渐变）整体失效，避免强调色/深色模式切换后串色。
_THEME_EPOCH: int = 0

# (icon cacheKey, 源宽, 源高, 目标逻辑尺寸, dpr) → 已平滑缩放 QPixmap；
# 键含原图标识与源尺寸，图标替换即 miss；LRU 上限 128。
_ICON_SCALE_CACHE: "OrderedDict[tuple, QPixmap]" = OrderedDict()
_ICON_SCALE_CACHE_CAP: int = 128

# (w, h, radius) → hover 遮罩圆角裁切路径；尺寸变化生成新键，LRU 上限 64。
_HOVER_CLIP_CACHE: "OrderedDict[tuple, QPainterPath]" = OrderedDict()
_HOVER_CLIP_CACHE_CAP: int = 64

# (w, h, 是否纵向, 遮罩 alpha, 主题代次) → 静止态 hover 渐变；LRU 上限 64。
_HOVER_GRAD_CACHE: "OrderedDict[tuple, QLinearGradient]" = OrderedDict()
_HOVER_GRAD_CACHE_CAP: int = 64

# (text, max_w, size, weight) → 单行省略文本；标题/副标题每帧 elidedText 度量缓存。
_ELIDE_CACHE: "OrderedDict[tuple, str]" = OrderedDict()
_ELIDE_CACHE_CAP: int = 256

# (配置字号/字重组合 + 是否有副标题/描述 + 是否平铺) → 文字块总高度。
_TEXT_HEIGHT_CACHE: "OrderedDict[tuple, int]" = OrderedDict()
_TEXT_HEIGHT_CACHE_CAP: int = 64


def _get_font(family: str, point_size: int, weight: int) -> QFont:
    """获取缓存的 QFont（与文件选择器同源的共享有界 LRU）。

    Args:
        family: 字体族名。
        point_size: 字号（pt）。
        weight: 字重（QFont.Weight 数值或 int）。

    Returns:
        缓存的 QFont（调用方不得修改其属性）。
    """
    return get_card_font(family, point_size, weight)


def _get_font_metrics(family: str, point_size: int, weight: int) -> QFontMetrics:
    """获取缓存的 QFontMetrics（与文件选择器共用 card_core 的字体缓存）。

    Args:
        family: 字体族名。
        point_size: 字号（pt）。
        weight: 字重。

    Returns:
        缓存的 QFontMetrics。
    """
    return get_card_font_metrics(family, point_size, weight)


def _get_elided_text(text: str, max_w: int, point_size: int, weight: int) -> str:
    """获取单行省略文本（按 (文本, 宽度, 字号, 字重) 缓存 elidedText 结果）。

    Args:
        text: 原始文本。
        max_w: 可用宽度（px，整数）。
        point_size: 字号（pt）。
        weight: 字重。

    Returns:
        省略后的文本（与 ``QFontMetrics.elidedText(EldeRight)`` 结果一致）。
    """
    key = (text, int(max_w), int(point_size), int(weight))
    cached = _ELIDE_CACHE.get(key)
    if cached is not None:
        _ELIDE_CACHE.move_to_end(key)
        return cached
    fm = _get_font_metrics("Microsoft YaHei UI", point_size, weight)
    result = fm.elidedText(text, Qt.ElideRight, int(max_w))
    _ELIDE_CACHE[key] = result
    if len(_ELIDE_CACHE) > _ELIDE_CACHE_CAP:
        _ELIDE_CACHE.popitem(last=False)
    return result


def _get_tile_title_layout(
    title: str, max_w: int, point_size: int, weight: int
) -> tuple:
    """计算平铺标题的断行/省略结果（与选择器委托共用共享断行算法和缓存）。

    与 ``FileCardDelegate._draw_text`` 的断行算法逐字一致：整名放得下 → 单行；
    否则二分查找首行最大可容纳字符数，余下部分省略。

    Args:
        title: 标题文本。
        max_w: 可用宽度（px，整数）。
        point_size: 字号（pt）。
        weight: 字重。

    Returns:
        ``(单行?, 行高, 首行文本, 次行文本)``；次行为空串表示无第二行。
    """
    return layout_card_title(
        title, int(max_w), point_size, weight, "Microsoft YaHei UI"
    )


def _get_scaled_icon(pix: QPixmap, display_size: int) -> QPixmap:
    """按目标逻辑尺寸平滑缩放图标（按原图标识 + 尺寸做 LRU 缓存）。

    与旧内联 ``pix.scaled(..., KeepAspectRatio, SmoothTransformation)`` 完全等价：
    目标物理尺寸 = display_size × dpr，缩放结果保留原 DPR。

    Args:
        pix: 源 QPixmap。
        display_size: 目标逻辑显示尺寸（px）。

    Returns:
        缩放后的 QPixmap（保持原 DPR）。
    """
    dpr = pix.devicePixelRatio()
    try:
        key = (
            int(pix.cacheKey()),
            int(pix.width()),
            int(pix.height()),
            int(display_size),
            round(float(dpr), 3),
        )
    except Exception:
        key = None
    if key is not None:
        cached = _ICON_SCALE_CACHE.get(key)
        if cached is not None and not cached.isNull():
            _ICON_SCALE_CACHE.move_to_end(key)
            return cached
    target_phys = max(1, int(display_size * dpr))
    scaled = pix.scaled(
        target_phys, target_phys, Qt.KeepAspectRatio, Qt.SmoothTransformation
    )
    if key is not None:
        _ICON_SCALE_CACHE[key] = scaled
        if len(_ICON_SCALE_CACHE) > _ICON_SCALE_CACHE_CAP:
            _ICON_SCALE_CACHE.popitem(last=False)
    return scaled


def _get_hover_clip_path(w: int, h: int, radius: int) -> QPainterPath:
    """获取 hover 遮罩的圆角裁切路径（按 (w,h,radius) 缓存）。

    Args:
        w: 卡片宽度（px）。
        h: 卡片高度（px）。
        radius: 圆角半径（px）。

    Returns:
        整卡圆角 QPainterPath（缓存副本，调用方不得修改）。
    """
    key = (int(w), int(h), int(radius))
    path = _HOVER_CLIP_CACHE.get(key)
    if path is None:
        path = QPainterPath()
        path.addRoundedRect(QRectF(0, 0, w, h), radius, radius)
        _HOVER_CLIP_CACHE[key] = path
        if len(_HOVER_CLIP_CACHE) > _HOVER_CLIP_CACHE_CAP:
            _HOVER_CLIP_CACHE.popitem(last=False)
    else:
        _HOVER_CLIP_CACHE.move_to_end(key)
    return path


def _get_hover_gradient(
    w: int,
    h: int,
    is_vertical: bool,
    overlay_alpha: int,
) -> QLinearGradient:
    """获取静止态（滑入/淡入完成）hover 渐变（键含主题代次，避免串色）。

    Args:
        w: 卡片宽度（px）。
        h: 卡片高度（px）。
        is_vertical: 是否纵向卡（渐变方向不同）。
        overlay_alpha: 遮罩色 alpha（0~255）。

    Returns:
        QLinearGradient（缓存副本，调用方不得修改）。
    """
    key = (int(w), int(h), bool(is_vertical), int(overlay_alpha), _THEME_EPOCH)
    grad = _HOVER_GRAD_CACHE.get(key)
    if grad is not None:
        _HOVER_GRAD_CACHE.move_to_end(key)
        return grad
    if is_vertical:
        grad = QLinearGradient(0, 0, 0, h)
    else:
        grad = QLinearGradient(0, 0, w, 0)
    solid = QColor(tm.hover_veil)
    solid.setAlpha(int(overlay_alpha))
    grad.setColorAt(0.0, tm.transparent)
    grad.setColorAt(0.2, tm.transparent)
    grad.setColorAt(0.8, solid)
    grad.setColorAt(1.0, solid)
    _HOVER_GRAD_CACHE[key] = grad
    if len(_HOVER_GRAD_CACHE) > _HOVER_GRAD_CACHE_CAP:
        _HOVER_GRAD_CACHE.popitem(last=False)
    return grad


def clear_info_card_paint_cache() -> None:
    """清空 info card 绘制热路径缓存（单测隔离/字体环境变化兜底）。

    主题色依赖项（hover 渐变）由 ``_THEME_EPOCH`` 自动失效，无需在此处理。
    """
    clear_card_text_caches()
    _ICON_SCALE_CACHE.clear()
    _HOVER_CLIP_CACHE.clear()
    _HOVER_GRAD_CACHE.clear()
    _ELIDE_CACHE.clear()
    _TEXT_HEIGHT_CACHE.clear()


class _CardOverlayWidget(QWidget):
    """Hover action overlay: self-painted gradient background + buttons.

    Replaces the former whole-widget opacity fade: the G-color gradient
    (same stops as the old background) is drawn in paintEvent with
    ``painter.setOpacity``, driven per animation frame through
    :meth:`set_fade`. The gradient axis follows the card layout mode:
    horizontal cards slide in from the right, vertical cards from the
    bottom. Action buttons are plain children shown/hidden with the
    overlay. Steady states render exactly as before; no offscreen effect
    pipeline sits on the paint path.
    """

    def __init__(
        self,
        radius: int = 6,
        vertical: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._radius = max(0, int(radius))
        self._vertical = bool(vertical)
        self._overlay_opacity = 0.0
        self._overlay_slide = 1.0
        self.setAttribute(Qt.WA_StyledBackground, False)

    def set_fade(self, opacity: float, slide: float) -> None:
        """Update the painted fade state and schedule a repaint."""
        self._overlay_opacity = max(0.0, min(1.0, float(opacity)))
        self._overlay_slide = max(0.0, min(1.0, float(slide)))
        self.update()

    def set_radius(self, radius: int) -> None:
        """Update the corner radius and schedule a repaint."""
        self._radius = max(0, int(radius))
        self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        # 横向卡片采用与收藏夹弹窗一致的透明行内操作栏：
        # 卡片本体绘制统一的 tm.hover_veil，文字区右侧自动避让按钮宽度，
        # 不再额外叠加不透明 tm.surface 遮罩，避免在浅色/Mica/预览态上发灰。
        if not self._vertical:
            return
        if self._overlay_opacity <= 0.0:
            return
        g = tm.surface
        transparent = QColor(g.red(), g.green(), g.blue(), 0)
        solid = QColor(g.red(), g.green(), g.blue(), int(255 * 0.9))
        w = max(1, self.width())
        h = max(1, self.height())
        edge = max(0.0, min(1.0, 1.0 - self._overlay_slide))
        gradient = QLinearGradient(0.0, edge * h, 0.0, float(h))
        gradient.setColorAt(0.0, transparent)
        gradient.setColorAt(0.2, transparent)
        gradient.setColorAt(0.8, solid)
        gradient.setColorAt(1.0, solid)
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setOpacity(self._overlay_opacity)
            painter.setPen(Qt.NoPen)
            painter.setBrush(gradient)
            painter.drawRoundedRect(QRectF(self.rect()), self._radius, self._radius)
        finally:
            painter.end()


class StyledInfoCard(QWidget):
    """A styled info card matching the web component exactly.

    Layout modes:
    - horizontal: media left, text body right
    - vertical: media top, text body bottom

    Features: hover scale on media, press scale on card,
    hover overlay with action buttons, disabled state.
    """

    clicked = Signal(str)  # emitted on left-button release, passes file_path
    right_clicked = Signal(str)  # emitted on right-button release, passes file_path
    selection_changed = Signal(bool, str)  # (selected, file_path) - state first, path second
    preview_state_changed = Signal(bool, str)  # (previewing, file_path) - state first, path second

    LAYOUT_MODES = ["horizontal", "vertical"]

    SIZE_CONFIG = {
        "horizontal": {
            "padding": 16,
            "gap": 14,
            "radius": 6,
            "media_size": 52,
            "icon_size": 24,
            "title_size": 14,
            "title_weight": 600,
            "subtitle_size": 13,
            "subtitle_weight": 500,
            "desc_size": 12,
            "desc_weight": 400,
        },
        "vertical": {
            "padding": 20,
            "gap": 12,
            "radius": 6,
            "media_size": 64,
            "icon_size": 28,
            "title_size": 14,
            "title_weight": 600,
            "subtitle_size": 13,
            "subtitle_weight": 500,
            "desc_size": 12,
            "desc_weight": 400,
            # 竖向形态的文字基准宽度（参与缩放，见 _SCALABLE_SIZE_KEYS）：
            # 仅影响卡片的最小宽度计算，文字实际绘制仍按卡片宽度自适应省略。
            "text_width": 200,
        },
    }

    def __init__(
        self,
        layout_mode: str = "horizontal",
        title: str = "",
        subtitle: str = "",
        desc: str = "",
        disabled: bool = False,
        media_icon: str = "",
        overlay_enabled: bool = False,
        tile_style: bool = False,
        show_border: bool = True,
        size_overrides: dict | None = None,
        parent=None,
    ):
        super().__init__(parent)
        self._layout_mode = layout_mode if layout_mode in self.LAYOUT_MODES else "horizontal"
        self._title = title
        self._subtitle = subtitle
        self._desc = desc
        self._disabled = disabled
        self._media_icon = media_icon
        self._media_pixmap = None  # optional QPixmap override for media area
        self._media_badge_pixmap = None  # optional file-type corner badge for thumbnails
        self._show_thumbnail_type_badge: bool = True
        self._overlay_enabled = overlay_enabled
        # 平铺（网格瓦片）样式：标题居中双行、隐藏副标题、无悬浮操作层
        self._tile_style = bool(tile_style)
        # 是否绘制常规状态下的卡片外边框（收藏夹等嵌入式列表可设为 False）
        self._show_border = bool(show_border)
        self._file_path = ""  # identifier for clicked signal
        self._size_overrides = size_overrides or {}
        # 网格形态下的固定卡片宽度（None=按内容自适应最小宽度，列表形态默认）
        self._fixed_width: int | None = None
        self._actions = []  # list of (text, icon, callback)

        # Animation states
        self._hovered = False
        self._pressed = False
        self._overlay_opacity = 0.0
        self._overlay_target = 0.0
        # 0=遮罩完全在卡片进入侧外（横向右缘 / 纵向下缘），
        # 1=完全就位（横向从右侧、纵向从底部滑入）
        self._overlay_slide = 0.0
        self._card_opacity = 1.0
        self._card_scale = 1.0
        self._x_offset = 0
        self._y_offset = 0
        # 绘制级"向后缩小"缩放（1.0=原尺寸；网格移除动画用，不影响几何/布局）
        self._card_shrink = 1.0

        # Selection and preview states
        self._is_selected = False
        self._is_previewing = False
        # 重命名编辑态：整体强调色边框 + 淡强调色背景（文件储存池 New 布局使用）
        self._is_rename_mode = False
        # 待删除二次确认态（储存池右键防误触，opt-in 默认关闭）
        self._is_pending_delete = False
        self._pending_delete_progress = 0.0
        self._pending_delete_ratio = 1.0
        self._pending_delete_seconds = 0
        self._pending_delete_anim = QPropertyAnimation(
            self, b"pending_delete_progress"
        )
        self._pending_delete_anim.setDuration(160)
        self._pending_delete_anim.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_bg_color = QColor(tm.surface)
        self._anim_border_color = QColor(tm.control_border)
        self._border_width = 1
        self._style_colors: dict = {}

        # Shadow offset for depth
        self._shadow_offset = 0.0

        self.setCursor(Qt.PointingHandCursor)
        self.setAttribute(Qt.WA_Hover, True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setMouseTracking(False)
        self._sync_tooltip()
        # 键盘光标支持：NoFocus → StrongFocus 才能被 setFocus() 聚焦（储存池
        # 方向键导航的前置条件）。paintEvent 完全自绘、不使用 QStyle，因此
        # Qt 不会自动绘制系统焦点框——焦点态由 _keyboard_focused 自己画。
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._keyboard_focused = False

        # Hover animation (overlay fade — 对齐收藏夹弹窗与文件选择器 120ms OutCubic)
        self._hover_anim = QPropertyAnimation(self, b"overlay_opacity")
        self._hover_anim.setDuration(120)
        self._hover_anim.setEasingCurve(QEasingCurve.OutCubic)

        # Overlay slide animation — 遮罩进度同步
        self._slide_anim = QPropertyAnimation(self, b"overlay_slide")
        self._slide_anim.setDuration(120)
        self._slide_anim.setEasingCurve(QEasingCurve.OutCubic)

        # Card press scale animation
        self._card_scale_anim = QPropertyAnimation(self, b"card_scale")
        self._card_scale_anim.setDuration(120)
        self._card_scale_anim.setEasingCurve(QEasingCurve.OutBack)

        # 预览态流光/扫光：与文件选择器共用 PreviewEffectRenderer，
        # widget 只负责按可见性开关自己的 60Hz 帧订阅与淡入淡出。
        self._preview_effect = PreviewEffectRenderer(_get_preview_palette)
        self._preview_anim_active: bool = False
        self._preview_opacity: float = 0.0
        self._preview_fade_target: float = 0.0
        self._preview_clock_origin: float = 0.0
        self._preview_elapsed_s: float = 0.0
        self._preview_watched_window = None
        self._preview_sync_queued: bool = False
        # OutCubic 300ms 淡入/淡出（最短 50ms，与储存池其它过渡手感一致）
        self._preview_fade = QVariantAnimation(self)
        self._preview_fade.setEasingCurve(QEasingCurve(QEasingCurve.OutCubic))
        self._preview_fade.valueChanged.connect(self._on_preview_fade_value)
        self._preview_fade.finished.connect(self._on_preview_fade_finished)

        # Overlay buttons (created as child widgets, hidden by default)
        self._overlay_widget = None
        self._overlay_buttons = []

        self._apply_size()
        self._init_style_colors()
        self.update()

        # Repaint automatically when the global theme changes.
        tm.colors_updated.connect(self._on_theme_changed)

    # ── Properties ────────────────────────────────────────────

    @Property(float)
    def overlay_opacity(self):
        return self._overlay_opacity

    @overlay_opacity.setter
    def overlay_opacity(self, value: float):
        self._overlay_opacity = value
        self._update_overlay_visibility()
        self.update()

    @Property(float)
    def overlay_slide(self):
        return self._overlay_slide

    @overlay_slide.setter
    def overlay_slide(self, value: float):
        self._overlay_slide = value
        # 滑入/滑出只是覆盖层内部的自绘进度：不移动任何控件、不激活布局。
        self._sync_overlay_fade()
        self.update()

    @Property(float)
    def card_scale(self):
        return self._card_scale

    @card_scale.setter
    def card_scale(self, value: float):
        self._card_scale = value
        self.update()

    @Property(QColor)
    def anim_bg_color(self):
        return self._anim_bg_color

    @anim_bg_color.setter
    def anim_bg_color(self, color: QColor):
        if self._anim_bg_color != color:
            self._anim_bg_color = QColor(color)
            self.update()

    @Property(QColor)
    def anim_border_color(self):
        return self._anim_border_color

    @anim_border_color.setter
    def anim_border_color(self, color: QColor):
        if self._anim_border_color != color:
            self._anim_border_color = QColor(color)
            self.update()

    @Property(float)
    def card_opacity(self):
        """卡片整体绘制透明度，供 layout 动画使用（不影响子 overlay 控件）。"""
        return self._card_opacity

    @card_opacity.setter
    def card_opacity(self, value: float):
        self._card_opacity = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(float)
    def card_shrink(self):
        """绘制级"向后缩小"缩放，供 New 布局网格移除动画使用。

        以卡片中心为基准等比缩放整卡绘制（背景 / 边框 / 内容同帧缩放），
        只影响绘制结果，不改变控件几何与布局。
        """
        return self._card_shrink

    @card_shrink.setter
    def card_shrink(self, value: float):
        self._card_shrink = max(0.0, float(value))
        self.update()

    @Property(float)
    def pending_delete_progress(self) -> float:
        """待删除态视觉过渡进度（0.0=正常，1.0=完全进入待删除态）。"""
        return self._pending_delete_progress

    @pending_delete_progress.setter
    def pending_delete_progress(self, value: float) -> None:
        self._pending_delete_progress = max(0.0, min(1.0, float(value)))
        self.update()

    @Property(int)
    def x_offset(self):
        """卡片水平绘制偏移（px），供列表模式移除动画向左滑出与创建动画滑入使用。"""
        return self._x_offset

    @x_offset.setter
    def x_offset(self, value: int):
        self._x_offset = int(value)
        self._update_overlay_geometry()
        self.update()

    @Property(int)
    def y_offset(self):
        """卡片垂直绘制偏移（px），供移除时下方卡片整体向上位移动画使用。"""
        return self._y_offset

    @y_offset.setter
    def y_offset(self, value: int):
        self._y_offset = int(value)
        self._update_overlay_geometry()
        self.update()

    def _on_theme_changed(self, _colors: dict) -> None:
        """Slot for ThemeManager.colors_updated: repaint with new theme colors."""
        self._init_style_colors()
        # 主题切换后预计算双环路径；隔离环宽度纳入缓存键，调整环宽会自动重建。
        self._precache_preview_paths()
        # 如果当前处于选中/预览态，重新应用状态样式
        if self._is_selected:
            self._anim_bg_color = self._style_colors["selected_bg"]
            self._anim_border_color = self._style_colors["selected_border"]
        elif not self._is_previewing:
            self._anim_bg_color = self._style_colors["normal_bg"]
            self._anim_border_color = self._style_colors["normal_border"]
        # 主题切换后刷新 overlay 渐变背景（G 色随深色/亮色模式变化，paintEvent 读取实时主题色）
        if self._overlay_widget:
            self._overlay_widget.update()
        self.update()

    def _precache_preview_paths(self) -> None:
        """resizeEvent/主题变化时按当前几何预计算圆角、外环与隔离环路径。"""
        config = self._get_config()
        self._preview_effect.ensure_paths(
            float(max(1, self.width())),
            float(max(1, self.height())),
            float(config["radius"]),
        )

    # ── Config ────────────────────────────────────────────────

    def _get_config(self) -> dict:
        """获取当前布局配置，合并 size_overrides 覆盖项（结果缓存）。"""
        key = (self._layout_mode, tuple(sorted(self._size_overrides.items())) if self._size_overrides else None)
        cached = _CARD_CONFIG_CACHE.get(key)
        if cached is not None:
            return cached
        base = dict(self.SIZE_CONFIG[self._layout_mode])
        if self._size_overrides:
            base.update(self._size_overrides)
        _CARD_CONFIG_CACHE[key] = base
        return base

    def _get_colors(self) -> dict:
        """获取当前主题颜色（按主题缓存，切换时以 is_dark_theme 为 key 失效）。"""
        key = tm.is_dark_theme()
        cached = _INFO_CARD_COLORS_CACHE.get(key)
        if cached is not None:
            return cached
        colors = {
            "bg": tm.card_fill,
            "border": tm.card_border,
            "title": tm.text,
            "subtitle": tm.text_secondary,
            "desc": tm.text_hint,
            "icon": tm.mid,
            # hover 反馈遮罩：浅色=轻压暗（text 低透明），深色=surface 提亮 90%（历史值）
            "hover_overlay": tm.hover_veil,
        }
        _INFO_CARD_COLORS_CACHE[key] = colors
        return colors

    def _init_style_colors(self) -> None:
        """从全局主题（tm）获取卡片状态颜色，与 FileCardDelegate 保持一致。

        背景/边框/选中态颜色全部取自 V2 主题令牌（surface/mid/accent/text），
        保证深色/浅色模式下卡片颜色始终跟随全局主题切换，而不是旧的
        SettingsManager V1 颜色配置（V1 的 base_color 等是旧 UI 的浅色默认值，
        在深色模式下会导致卡片背景错误地呈现为白色）。
        """
        # 与 FileCardDelegate._get_colors() 的取值一致（语义 token）：
        # - 正常/选中态背景：浅深模式 alpha 一致，仅反转颜色亮度
        # - hover 背景：跟随卡片底 + 覆盖层（见 _get_colors.hover_overlay）
        # - 边框：浅深模式 alpha 一致（hover 提一档）
        # - 框选选中态：accent 填充 + accent 虚线边框（与预览流光、
        #   文件选择器"已入池"实线边框区分）
        # - 预览态边框：text 色（对应 FileBlockCard 的 secondary_color 语义）
        dark = tm.is_dark_theme()
        normal_bg = tm.card_fill
        normal_border = tm.card_border
        # hover 背景/边框：hover 视觉现由覆盖层动画承担（见 _get_colors），
        # 两种模式保持相同 alpha，仅按主题反转颜色亮度。
        hover_bg = tm.alpha_of(tm.surface, 90)
        hover_border = tm.alpha_of(tm.mid if dark else tm.text, 40)
        selected_bg = tm.alpha_of(tm.accent, 25 if dark else 20)
        selected_border = QColor(tm.accent)

        self._style_colors = {
            "normal_bg": normal_bg,
            "normal_border": normal_border,
            "hover_bg": hover_bg,
            "hover_border": hover_border,
            "selected_bg": selected_bg,
            "selected_border": selected_border,
        }

        # 无条件初始化动画颜色属性（确保从全局主题正确加载）
        self._anim_bg_color = QColor(normal_bg)
        self._anim_border_color = QColor(normal_border)

        self._secondary_color = tm.text.name()

    def _get_secondary_color(self) -> QColor:
        """获取预览态边框颜色（主题 text 色，取自全局主题 tm）。"""
        return QColor(self._secondary_color)

    def _start_preview_anim(self) -> None:
        """启动预览态共享时钟（仅可见且仍有预览光效时调用）。"""
        if self._preview_anim_active:
            return
        self._preview_anim_active = True
        self._preview_clock_origin = time.perf_counter() - self._preview_elapsed_s
        frame_scheduler().subscribe(
            f"info_card.preview:{id(self)}",
            self._advance_preview_gradient,
            hz=PREVIEW_FPS,
            priority=4,
            owner=self,
        )

    def _stop_preview_anim(self) -> None:
        """停止预览态帧订阅（淡出完成、退出预览或隐藏时调用）。"""
        if not self._preview_anim_active:
            return
        self._preview_anim_active = False
        frame_scheduler().unsubscribe(f"info_card.preview:{id(self)}")

    @property
    def _preview_angle(self) -> float:
        return self._preview_effect.angle

    @_preview_angle.setter
    def _preview_angle(self, value: float) -> None:
        self._preview_effect.angle = float(value)

    def _advance_preview_gradient(self) -> None:
        """共享时钟推进长尾流光与表面扫光（单帧一次 update）。"""
        if not self._preview_anim_active:
            return
        elapsed = time.perf_counter() - self._preview_clock_origin
        self._preview_elapsed_s = elapsed
        self._preview_effect.set_motion(elapsed)
        self.update()

    def _make_preview_gradient(
        self, rect: QRectF, angle_deg: float, opacity: float = 1.0
    ) -> QConicalGradient:
        """构建共享长尾锥形渐变（安全色板读缓存，淡入淡出乘整体透明度）。"""
        return make_preview_gradient(
            rect,
            angle_deg,
            opacity,
            _get_preview_palette(),
        )

    def _preview_window_ready(self) -> bool:
        """卡片所属顶层窗口是否真实可见且未最小化。"""
        window = self.window()
        handle = window.windowHandle()
        return bool(
            handle is not None
            and handle.isVisible()
            and not window.isMinimized()
        )

    def _preview_target_opacity(self) -> float:
        return (
            1.0
            if self._is_previewing
            and not self._is_rename_mode
            and not self._is_pending_delete
            and self.isVisible()
            and self._preview_window_ready()
            else 0.0
        )

    def _sync_preview_lifecycle(self) -> None:
        """按预览态与真实可见性启停时钟，并驱动 OutCubic 透明度淡入淡出。"""
        self._watch_preview_window()
        if not hasattr(self, "_preview_fade"):
            return
        if not (self.isVisible() and self._preview_window_ready()):
            # 隐藏页面/最小化窗口：不淡出、不等下一帧，立即 stop 并清理时钟。
            self._preview_fade_target = 0.0
            self._stop_preview_immediately()
            return
        target = self._preview_target_opacity()
        if target <= 0.0:
            # 退出预览：淡出期间仍用同一时钟，淡到 0 后才 unsubscribe。
            self._preview_fade_target = 0.0
            if self._preview_opacity <= 0.002:
                self._stop_preview_immediately()
            else:
                self._start_preview_fade(0.0)
            return
        if not self._preview_anim_active:
            self._start_preview_anim()
        if self._preview_opacity < 0.998:
            self._start_preview_fade(1.0)

    def _queue_preview_lifecycle_sync(self) -> None:
        """把可见性复核排到本轮 Show/WindowStateChange 事件完成之后（仅一次性）。"""
        if self._preview_sync_queued:
            return
        self._preview_sync_queued = True
        QTimer.singleShot(0, self, self._run_queued_preview_sync)

    def _run_queued_preview_sync(self) -> None:
        self._preview_sync_queued = False
        self._sync_preview_lifecycle()

    def _start_preview_fade(self, target: float) -> None:
        """以 OutCubic 在最多 300ms 内过渡整体透明度（淡入与淡出共用）。"""
        current = max(0.0, min(1.0, self._preview_opacity))
        target = max(0.0, min(1.0, target))
        self._preview_fade_target = target
        self._preview_fade.stop()
        delta = abs(target - current)
        if delta <= 0.002:
            self._on_preview_fade_value(target)
            self._on_preview_fade_finished()
            return
        if not self._preview_anim_active:
            self._start_preview_anim()
        duration = max(1, int(round(PREVIEW_EDGE_FADE_MS * delta)))
        self._preview_fade.setDuration(duration)
        self._preview_fade.setStartValue(current)
        self._preview_fade.setEndValue(target)
        self._preview_fade.start()

    def _on_preview_fade_value(self, value) -> None:
        self._preview_opacity = max(0.0, min(1.0, float(value)))
        if self._preview_anim_active:
            now = time.perf_counter()
            self._preview_elapsed_s = max(0.0, now - self._preview_clock_origin)
            self._preview_effect.set_motion(self._preview_elapsed_s)
            self.update()

    def _on_preview_fade_finished(self) -> None:
        if self._preview_fade_target <= 0.0:
            self._stop_preview_immediately()
        else:
            self._preview_opacity = 1.0
            if self._preview_anim_active:
                self._preview_effect.set_motion(
                    max(0.0, time.perf_counter() - self._preview_clock_origin)
                )
                self.update()

    def _stop_preview_immediately(self) -> None:
        """无残留时钟、无斜率残留的立即停机（隐藏/最小化/淡出完成）。"""
        self._preview_fade.stop()
        self._stop_preview_anim()
        self._preview_opacity = 0.0
        self._preview_elapsed_s = 0.0
        self._preview_effect.reset_motion()

    def _watch_preview_window(self) -> None:
        """跟踪顶层窗口事件（最小化/恢复/关闭），子卡片 show/hide 由自身事件覆盖。"""
        window = self.window()
        watched = getattr(self, "_preview_watched_window", None)
        if watched is window:
            return
        if watched is not None:
            try:
                watched.removeEventFilter(self)
            except RuntimeError:
                pass
        self._preview_watched_window = window
        if window is not None:
            window.installEventFilter(self)

    def set_selected(self, selected: bool) -> None:
        """设置选中状态。

        Args:
            selected: True 表示选中，False 表示取消选中。
        """
        if self._is_selected != selected:
            self._is_selected = selected
            if selected:
                # 保留当前 hover 状态：新规范下选中态 hover 仍叠加 25% 主题色覆盖层
                self._trigger_select_animation()
            else:
                self._trigger_deselect_animation()
            self.selection_changed.emit(selected, self._file_path)

    def set_rename_mode(self, enabled: bool) -> None:
        """设置重命名编辑态（强调色边框 + 淡强调色背景）。

        仅影响绘制外观，不改变选中/预览状态；文件储存池 New 布局在
        「点击卡片重命名」编辑模式下统一应用到所有卡片。

        Args:
            enabled: True 进入编辑态，False 退出。
        """
        enabled = bool(enabled)
        if self._is_rename_mode == enabled:
            return
        self._is_rename_mode = enabled
        if hasattr(self, "_preview_fade"):
            self._sync_preview_lifecycle()
        self.update()

    def is_rename_mode(self) -> bool:
        """返回当前是否处于重命名编辑态。"""
        return self._is_rename_mode

    def set_pending_delete(
        self,
        enabled: bool,
        *,
        ratio: float = 1.0,
        remaining_seconds: int = 0,
    ) -> None:
        """设置待删除二次确认视觉态（右键防误触，仅影响绘制与 hover 操作层）。

        Args:
            enabled: True 进入待删除态，False 退出并平滑恢复原状。
            ratio: 初始倒计时剩余比例（0.0 ~ 1.0）。
            remaining_seconds: 初始剩余整数秒数（用于提示文本）。
        """
        enabled = bool(enabled)
        self._pending_delete_ratio = max(0.0, min(1.0, float(ratio)))
        self._pending_delete_seconds = max(0, int(remaining_seconds))
        if self._is_pending_delete == enabled:
            self.update()
            return
        self._is_pending_delete = enabled
        if enabled:
            self._animate_overlay(0.0)
        if hasattr(self, "_preview_fade"):
            self._sync_preview_lifecycle()
        self._update_overlay_visibility()
        self._animate_pending_delete(1.0 if enabled else 0.0)

    def update_pending_delete_countdown(
        self, ratio: float, remaining_seconds: int
    ) -> None:
        """高频更新待删除态倒计时比例与剩余秒数（满刷局部脏区重绘）。

        Args:
            ratio: 剩余时间比例（0.0 ~ 1.0）。
            remaining_seconds: 向上取整后的剩余秒数。
        """
        new_ratio = max(0.0, min(1.0, float(ratio)))
        new_secs = max(0, int(remaining_seconds))
        secs_changed = new_secs != self._pending_delete_seconds
        ratio_changed = abs(new_ratio - self._pending_delete_ratio) >= 0.0002
        if not secs_changed and not ratio_changed:
            return
        self._pending_delete_ratio = new_ratio
        self._pending_delete_seconds = new_secs
        if not (self._is_pending_delete or self._pending_delete_progress > 0.002):
            return
        if (
            secs_changed
            or self._pending_delete_anim.state() == QAbstractAnimation.Running
        ):
            self.update()
        else:
            # 仅进度条变化：只重绘底部 6px 脏区，满刷下保持极低开销
            bar_top = max(0, self.height() - 6)
            self.update(0, bar_top, self.width(), self.height() - bar_top)

    def is_pending_delete(self) -> bool:
        """返回当前是否处于待删除二次确认态。"""
        return self._is_pending_delete

    def _animate_pending_delete(self, target: float) -> None:
        """驱动待删除态视觉过渡动画（160ms OutCubic）。"""
        self._pending_delete_anim.stop()
        if not is_animation_enabled("card_hover", default=True):
            self._pending_delete_progress = float(target)
            self.update()
            return
        delta = abs(float(target) - self._pending_delete_progress)
        if delta <= 0.002:
            self._pending_delete_progress = float(target)
            self.update()
            return
        self._pending_delete_anim.setDuration(max(40, int(round(160 * delta))))
        self._pending_delete_anim.setStartValue(self._pending_delete_progress)
        self._pending_delete_anim.setEndValue(float(target))
        self._pending_delete_anim.start()

    def set_keyboard_focused(self, focused: bool) -> None:
        """设置「键盘光标」态（与 hover / 选中 / 预览 / 重命名正交）。

        仅用于储存池的键盘方向键导航：鼠标用户永远不会置位，因此不改变
        现有观感。绘制的是 ``tm.accent`` 2px 实线圆角边框，与「框选选中」
        的虚线边框、「预览」的流光边框均可区分。

        Args:
            focused: True 绘制键盘焦点描边，False 清除。
        """
        focused = bool(focused)
        if self._keyboard_focused == focused:
            return
        self._keyboard_focused = focused
        self.update()

    def set_previewing(self, previewing: bool) -> None:
        """设置预览状态。

        Args:
            previewing: True 表示预览中，False 表示取消预览。
        """
        if self._is_previewing != previewing:
            self._is_previewing = previewing
            if previewing:
                # 保留当前 hover 状态：新规范下预览态 hover 仍叠加 25% 主题色覆盖层
                self._trigger_preview_animation()
                # 预览光效由共享 renderer 绘制；先按可见性/最小化状态决定是否订阅时钟。
                self._sync_preview_lifecycle()
            else:
                # 退出预览先 OutCubic 淡出 300ms，透明到 0 才停止帧订阅。
                self._sync_preview_lifecycle()
                self._trigger_unpreview_animation()
            self.preview_state_changed.emit(previewing, self._file_path)

    def reset_press(self) -> None:
        """复位鼠标按压缩放反馈（外部消费释放事件后由调用方调用）。

        框选拖拽激活时释放事件不会到达卡片，卡片的 0.97 按压缩放若不复位
        会一直停留；本方法将按压缩放动画恢复为 1.0。
        """
        self._pressed = False
        self._animate_card_scale(1.0)
        self.update()

    def _trigger_select_animation(self) -> None:
        """触发选中动画：背景和边框过渡到选中态颜色。"""
        if not self._style_colors:
            self._init_style_colors()
            return

        colors = self._style_colors
        # 进入框选选中态时收起悬浮操作层（避免多选时误触编辑/移除按钮）
        self._animate_overlay(0.0)

        # 创建并行动画组
        if not hasattr(self, "_select_anim_group"):
            self._anim_select_bg = QPropertyAnimation(self, b"anim_bg_color")
            self._anim_select_border = QPropertyAnimation(self, b"anim_border_color")
            self._select_anim_group = QParallelAnimationGroup()
            self._select_anim_group.addAnimation(self._anim_select_bg)
            self._select_anim_group.addAnimation(self._anim_select_border)
        else:
            self._select_anim_group.stop()

        self._anim_select_bg.setDuration(180)
        self._anim_select_bg.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_select_bg.setStartValue(self._anim_bg_color)
        self._anim_select_bg.setEndValue(colors["selected_bg"])

        self._anim_select_border.setDuration(180)
        self._anim_select_border.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_select_border.setStartValue(self._anim_border_color)
        self._anim_select_border.setEndValue(colors["selected_border"])

        self._select_anim_group.start()

    def _trigger_deselect_animation(self) -> None:
        """触发取消选中动画：背景和边框恢复到正常态颜色。"""
        if not self._style_colors:
            self._init_style_colors()
            return

        colors = self._style_colors

        if hasattr(self, "_select_anim_group"):
            self._select_anim_group.stop()

        # 创建并行动画组
        if not hasattr(self, "_deselect_anim_group"):
            self._anim_deselect_bg = QPropertyAnimation(self, b"anim_bg_color")
            self._anim_deselect_border = QPropertyAnimation(self, b"anim_border_color")
            self._deselect_anim_group = QParallelAnimationGroup()
            self._deselect_anim_group.addAnimation(self._anim_deselect_bg)
            self._deselect_anim_group.addAnimation(self._anim_deselect_border)
        else:
            self._deselect_anim_group.stop()

        self._anim_deselect_bg.setDuration(200)
        self._anim_deselect_bg.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim_deselect_bg.setStartValue(self._anim_bg_color)
        self._anim_deselect_bg.setEndValue(colors["normal_bg"])

        self._anim_deselect_border.setDuration(200)
        self._anim_deselect_border.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim_deselect_border.setStartValue(self._anim_border_color)
        self._anim_deselect_border.setEndValue(colors["normal_border"])

        self._deselect_anim_group.start()

    def _trigger_preview_animation(self) -> None:
        """触发预览动画：保持背景，边框过渡到 secondary_color，宽度翻倍。"""
        if not self._style_colors:
            self._init_style_colors()
            return

        # 预览态允许保留 hover 覆盖层与右侧操作按钮，此处不得打断 _hover_anim。
        if hasattr(self, "_select_anim_group"):
            self._select_anim_group.stop()
        if hasattr(self, "_deselect_anim_group"):
            self._deselect_anim_group.stop()

        secondary_qcolor = self._get_secondary_color()
        colors = self._style_colors

        # 目标背景：保持选中态或正常态
        target_bg = colors["selected_bg"] if self._is_selected else colors["normal_bg"]

        # 创建并行动画组
        if not hasattr(self, "_preview_anim_group"):
            self._anim_preview_bg = QPropertyAnimation(self, b"anim_bg_color")
            self._anim_preview_border = QPropertyAnimation(self, b"anim_border_color")
            self._preview_anim_group = QParallelAnimationGroup()
            self._preview_anim_group.addAnimation(self._anim_preview_bg)
            self._preview_anim_group.addAnimation(self._anim_preview_border)
        else:
            self._preview_anim_group.stop()

        self._anim_preview_bg.setDuration(180)
        self._anim_preview_bg.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_preview_bg.setStartValue(self._anim_bg_color)
        self._anim_preview_bg.setEndValue(target_bg)

        self._anim_preview_border.setDuration(180)
        self._anim_preview_border.setEasingCurve(QEasingCurve.OutCubic)
        self._anim_preview_border.setStartValue(self._anim_border_color)
        self._anim_preview_border.setEndValue(secondary_qcolor)

        self._preview_anim_group.start()

    def _trigger_unpreview_animation(self) -> None:
        """触发取消预览动画：根据选中态恢复对应颜色。"""
        if not self._style_colors:
            self._init_style_colors()
            return

        colors = self._style_colors

        if hasattr(self, "_preview_anim_group"):
            self._preview_anim_group.stop()

        # 根据选中态决定目标颜色
        if self._is_selected:
            target_bg = colors["selected_bg"]
            target_border = colors["selected_border"]
        else:
            target_bg = colors["normal_bg"]
            target_border = colors["normal_border"]

        # 创建并行动画组
        if not hasattr(self, "_unpreview_anim_group"):
            self._anim_unpreview_bg = QPropertyAnimation(self, b"anim_bg_color")
            self._anim_unpreview_border = QPropertyAnimation(self, b"anim_border_color")
            self._unpreview_anim_group = QParallelAnimationGroup()
            self._unpreview_anim_group.addAnimation(self._anim_unpreview_bg)
            self._unpreview_anim_group.addAnimation(self._anim_unpreview_border)
        else:
            self._unpreview_anim_group.stop()

        self._anim_unpreview_bg.setDuration(200)
        self._anim_unpreview_bg.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim_unpreview_bg.setStartValue(self._anim_bg_color)
        self._anim_unpreview_bg.setEndValue(target_bg)

        self._anim_unpreview_border.setDuration(200)
        self._anim_unpreview_border.setEasingCurve(QEasingCurve.InOutQuad)
        self._anim_unpreview_border.setStartValue(self._anim_border_color)
        self._anim_unpreview_border.setEndValue(target_border)

        self._unpreview_anim_group.start()

    # ── Public API ────────────────────────────────────────────

    def add_action(
        self,
        text: str,
        icon: str = "",
        variant: str = "secondary",
        size: str = "sm",
        callback=None,
        tooltip: str = "",
    ):
        """Add an action button to the hover overlay.

        Args:
            text: 按钮文本。
            icon: 图标（文本字符或 SVG 文件路径）。
            variant: 按钮变体（primary/secondary/ghost/danger/info），传给 StyledButton。
            size: 按钮尺寸（sm/default/lg），传给 StyledButton。
            callback: 点击回调。
            tooltip: 悬停提示文案（同时作为无障碍名称兜底）。
        """
        self._actions.append((text, icon, variant, size, callback, str(tooltip or "")))
        self._rebuild_overlay()

    def clear_actions(self):
        """Remove all action buttons from the overlay."""
        self._actions.clear()
        self._rebuild_overlay()

    def _sync_tooltip(self) -> None:
        """同步卡片 hover tooltip，统一展示卡片上所有非空文本内容。"""
        self.setToolTip(format_card_tooltip(self._title, self._subtitle, self._desc))

    def set_title(self, text: str):
        self._title = text
        self._sync_tooltip()
        self.update()

    def set_subtitle(self, text: str):
        self._subtitle = text
        self._sync_tooltip()
        self.update()

    def set_desc(self, text: str):
        self._desc = text
        self._sync_tooltip()
        self.update()

    def set_media_icon(self, icon: str):
        self._media_icon = icon
        self._media_pixmap = None
        self._media_badge_pixmap = None
        self.update()

    def set_media_pixmap(self, pixmap):
        """Set a QPixmap to draw in the media area (overrides text icon)."""
        self._media_pixmap = pixmap
        self.update()

    def set_media_badge_pixmap(self, pixmap) -> None:
        """设置叠加在实际渲染缩略图右下角的文件类型角标图标。"""
        self._media_badge_pixmap = pixmap
        self.update()

    def set_show_thumbnail_type_badge(self, enabled: bool) -> None:
        """设置是否显示缩略图右下角文件类型角标。"""
        flag = bool(enabled)
        if self._show_thumbnail_type_badge == flag:
            return
        self._show_thumbnail_type_badge = flag
        self.update()

    def is_show_thumbnail_type_badge(self) -> bool:
        """返回当前是否显示缩略图右下角文件类型角标。"""
        return bool(self._show_thumbnail_type_badge)

    def set_file_path(self, path: str):
        """Set identifier string emitted with the clicked signal."""
        self._file_path = path

    def set_overlay_enabled(self, enabled: bool):
        enabled = bool(enabled)
        if self._overlay_enabled == enabled:
            return
        self._overlay_enabled = enabled
        self._rebuild_overlay()
        self.update()

    # 仅布局尺寸键参与缩放；文字字号（title/subtitle/desc）必须原样保留，
    # 与 FileCardDelegate._get_scaled_config 行为一致——Ctrl+滚轮缩放卡片
    # 时文字大小不跟随变化。weight/radius 等键同样原样保留，
    # 避免 title_weight=700 被放大为非法字重或在缩放后回落为默认值。
    # text_width 为竖向形态的文字基准宽度，随缩放参与最小宽度计算。
    _SCALABLE_SIZE_KEYS = ("padding", "gap", "media_size", "icon_size", "text_width")

    def set_scale(self, scale: float, base_overrides: dict | None = None) -> None:
        """动态缩放卡片所有尺寸因子（0.5 ~ 2.0），匹配文件选择器 Ctrl+滚轮行为。

        Args:
            scale: 缩放系数。
            base_overrides: 缩放基准字典。传入时，尺寸键从该字典的 base 值乘以 scale
                计算新尺寸，非尺寸键（weight/radius 等）原样保留；缺省时使用
                ``SIZE_CONFIG`` 的默认值。这让调用方可以在缩放时保留自己的
                "设计值"（如紧凑型标题 10px），保证已存在卡片与新增卡片尺寸一致。
        """
        scale = max(0.5, min(2.0, scale))
        source = base_overrides if base_overrides else self.SIZE_CONFIG[self._layout_mode]
        overrides = {}
        for key, value in source.items():
            if key in self._SCALABLE_SIZE_KEYS:
                overrides[key] = max(1, int(value * scale))
            else:
                overrides[key] = value
        self._size_overrides = overrides
        self._apply_size()
        self.update()

    def set_layout_mode(self, mode: str) -> None:
        """切换卡片形态（horizontal 列表 / vertical 网格），原地生效。

        Args:
            mode: "horizontal" 或 "vertical"；非法值按 "horizontal" 处理。
        """
        mode = mode if mode in self.LAYOUT_MODES else "horizontal"
        if mode == self._layout_mode:
            return
        self._layout_mode = mode
        self._apply_size()
        self._rebuild_overlay()
        self.update()

    def set_tile_style(self, enabled: bool) -> None:
        """切换平铺（网格瓦片）样式。

        启用后（仅竖向形态生效）：标题居中 + 双行自适应、隐藏副标题、
        不渲染悬浮操作层（网格瓦片的信息与删除入口见池子侧约定）。

        Args:
            enabled: True 启用平铺样式，False 恢复常规信息卡样式。
        """
        enabled = bool(enabled)
        if enabled == self._tile_style:
            return
        self._tile_style = enabled
        self._apply_size()
        self._rebuild_overlay()
        self.update()

    def set_fixed_width(self, width: int | None) -> None:
        """设置网格形态下的固定卡片宽度。

        Args:
            width: 固定宽度（px）；``None`` 恢复为按内容自适应最小宽度。
        """
        new_width: int | None = None
        if width is not None:
            try:
                new_width = max(1, int(width))
            except (TypeError, ValueError):
                new_width = None
        if new_width == self._fixed_width:
            return
        self._fixed_width = new_width
        self._apply_size()
        self.update()

    def update_overlay(self) -> None:
        """强制 overlay 子控件重绘（滚动后与卡片几何保持同步）。"""
        if self._overlay_widget is not None and self._overlay_widget.isVisible():
            self._overlay_widget.update()

    # ── Internal ──────────────────────────────────────────────

    def _calc_text_height(self, config: dict) -> int:
        """计算文字块（标题+副标题+描述）的实际总高度。

        平铺（网格瓦片）样式仅保留标题且按双行预留（与由
        ``FileCardDelegate._calc_card_size`` 得出的选择器卡高一致）；
        其余情况供 _apply_size（卡片定高）与 paintEvent（文字块垂直居中）共用，
        保证两处对文字高度的度量一致。

        结果按「字号/字重组合 + 是否有副标题/描述 + 是否平铺瓦片」缓存
        （字体族固定、度量只取决于字号字重），配置或内容标志变化即换键。

        Args:
            config: 当前布局配置。

        Returns:
            int: 文字块总高度（px）。
        """
        has_subtitle = bool(self._subtitle)
        has_desc = bool(self._desc)
        tile = bool(self._tile_style and self._layout_mode == "vertical")
        key = (
            config["title_size"], config["title_weight"],
            config["subtitle_size"], config["subtitle_weight"],
            config["desc_size"], config["desc_weight"],
            has_subtitle, has_desc, tile,
        )
        cached = _TEXT_HEIGHT_CACHE.get(key)
        if cached is not None:
            _TEXT_HEIGHT_CACHE.move_to_end(key)
            return cached

        fm = _get_font_metrics(
            "Microsoft YaHei UI", config["title_size"], config["title_weight"]
        )

        if tile:
            # 平铺瓦片：双行标题预留（行高 + 2px 行距，与委托卡高口径一致）
            result = fm.height() * 2 + 4
        else:
            title_h = fm.height()

            subtitle_h = 0
            if has_subtitle:
                fm2 = _get_font_metrics(
                    "Microsoft YaHei UI",
                    config["subtitle_size"],
                    config["subtitle_weight"],
                )
                subtitle_h = fm2.height()

            desc_h = 0
            if has_desc:
                fm3 = _get_font_metrics(
                    "Microsoft YaHei UI", config["desc_size"], config["desc_weight"]
                )
                desc_h = fm3.height()

            text_gap = 4  # gap between text lines
            text_lines = 1 + (1 if has_subtitle else 0) + (1 if has_desc else 0)
            result = title_h + subtitle_h + desc_h + text_gap * (text_lines - 1)

        _TEXT_HEIGHT_CACHE[key] = result
        if len(_TEXT_HEIGHT_CACHE) > _TEXT_HEIGHT_CACHE_CAP:
            _TEXT_HEIGHT_CACHE.popitem(last=False)
        return result

    def _apply_size(self):
        config = self._get_config()
        padding = config["padding"]

        text_height = self._calc_text_height(config)

        if self._layout_mode == "horizontal":
            media_size = config["media_size"]
            text_width = int(config.get("text_width", 200))
            total_height = padding * 2 + max(media_size, text_height)
            total_width = padding * 2 + media_size + config["gap"] + text_width
        else:
            media_size = config["media_size"]
            text_width = int(config.get("text_width", 200))
            total_height = padding * 2 + media_size + config["gap"] + text_height
            total_width = padding * 2 + max(media_size, text_width)

        self.setFixedHeight(total_height)
        if self._fixed_width is not None:
            # 网格形态：宽度由池子按容器与缩放统一计算（固定宽，文字自适应省略）
            self.setFixedWidth(max(1, int(self._fixed_width)))
        else:
            self.setMinimumWidth(total_width)
            self.setMaximumWidth(16777215)
        # 记录自然最小宽度（不随固定宽度变化），供网格列宽计算
        self._natural_width = total_width
        self.setSizePolicy(QSizePolicy.MinimumExpanding, QSizePolicy.Fixed)

    def natural_width(self) -> int:
        """按当前形态与缩放计算的自然最小宽度（网格列宽计算用，只读）。"""
        return int(getattr(self, "_natural_width", 0))

    def _rebuild_overlay(self):
        """Create or update the overlay widget and its action buttons.

        The overlay background gradient is self-painted with per-frame
        opacity (see :class:`_CardOverlayWidget`); buttons are plain
        children shown/hidden with the overlay.

        平铺（网格瓦片）样式不渲染悬浮操作层：先清理旧覆盖层后直接返回。
        """
        # Remove old overlay
        if self._overlay_widget:
            self._overlay_widget.deleteLater()
            self._overlay_widget = None
            self._overlay_buttons.clear()

        if self._tile_style:
            return

        if not self._overlay_enabled or not self._actions:
            return

        config = self._get_config()
        radius = config["radius"]

        # Create overlay widget（渐变方向随卡片形态：横向右→左 / 纵向下→上）
        self._overlay_widget = _CardOverlayWidget(
            radius,
            vertical=(self._layout_mode == "vertical"),
            parent=self,
        )
        self._overlay_widget.setAttribute(Qt.WA_StyledBackground, False)
        self._overlay_widget.setAttribute(Qt.WA_TransparentForMouseEvents, False)
        self._overlay_widget.raise_()
        self._overlay_widget.setGeometry(self.rect())

        if self._layout_mode == "horizontal":
            # Horizontal row — 对齐收藏夹弹窗行内操作栏：右侧垂直居中、4px 紧凑间距、10px 右内边距
            layout = QHBoxLayout(self._overlay_widget)
            layout.setContentsMargins(12, 0, 10, 0)
            layout.setSpacing(4)
            layout.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        else:
            # Vertical: 2x2 grid
            layout = QVBoxLayout(self._overlay_widget)
            layout.setContentsMargins(16, 16, 16, 16)
            layout.setSpacing(8)

            top_row = QHBoxLayout()
            top_row.setSpacing(8)
            bottom_row = QHBoxLayout()
            bottom_row.setSpacing(8)

            for i, action in enumerate(self._actions):
                text, icon, variant, size, callback = action[:5]
                tooltip = action[5] if len(action) > 5 else ""
                btn = StyledButton(text, variant=variant, size=size, icon=icon)
                if tooltip:
                    btn.setToolTip(tooltip)
                    btn.setAccessibleName(tooltip)
                elif text:
                    btn.setAccessibleName(text)
                if callback:
                    # QPushButton.clicked 携带 bool 参数，连接到一个丢弃多余参数的 lambda，
                    # 避免 bool 被透传给仅接受 file_path 字符串的回调函数。
                    btn.clicked.connect(lambda *args, cb=callback: cb())
                self._overlay_buttons.append(btn)
                if i < 2:
                    top_row.addWidget(btn, stretch=1)
                else:
                    bottom_row.addWidget(btn, stretch=1)

            layout.addLayout(top_row)
            if self._actions and len(self._actions) > 2:
                layout.addLayout(bottom_row)
            layout.addStretch()
            self._overlay_widget.setVisible(False)
            self._update_overlay_visibility()
            return

        for action in self._actions:
            text, icon, variant, size, callback = action[:5]
            tooltip = action[5] if len(action) > 5 else ""
            btn = StyledButton(text, variant=variant, size=size, icon=icon)
            if tooltip:
                btn.setToolTip(tooltip)
                btn.setAccessibleName(tooltip)
            elif text:
                btn.setAccessibleName(text)
            if callback:
                # QPushButton.clicked 携带 bool 参数，连接到一个丢弃多余参数的 lambda，
                # 避免 bool 被透传给仅接受 file_path 字符串的回调函数。
                btn.clicked.connect(lambda *args, cb=callback: cb())
            self._overlay_buttons.append(btn)
            layout.addWidget(btn)

        # Initially hidden; hover / overlay_opacity controls visibility.
        self._overlay_widget.setVisible(False)
        self._update_overlay_visibility()

    def _should_show_overlay_widget(self) -> bool:
        """判断右侧操作按钮层当前是否应可见。

        - 离开动画（向 0 淡出）期间立即隐藏按钮，避免快速扫过列表时多张卡片同时残留按钮；
        - 鼠标悬停在卡片上（非禁用、非框选选中、非待删除）或外部直接把 ``overlay_opacity`` 设为 > 0.01 时显示。
        """
        if (
            not self._overlay_widget
            or self._disabled
            or self._is_selected
            or self._is_pending_delete
        ):
            return False
        if (
            self._hover_anim.state() == QAbstractAnimation.Running
            and self._overlay_target <= 0.01
        ):
            return False
        return self._hovered or self._overlay_opacity > 0.01

    def _horizontal_action_reserve(self) -> int:
        """计算横向卡片展开右侧操作栏时文字区需要避让的右侧宽度（px）。"""
        if not self._overlay_buttons:
            return 0
        spacing = 4
        right_margin = 10
        text_gap = 8
        buttons_w = sum(
            max(btn.width(), btn.sizeHint().width()) for btn in self._overlay_buttons
        )
        gaps_w = spacing * max(0, len(self._overlay_buttons) - 1)
        return right_margin + buttons_w + gaps_w + text_gap

    def _update_overlay_visibility(self):
        """Sync the overlay widget's painted fade + visibility with hover/opacity state."""
        if not self._overlay_widget:
            return
        visible = self._should_show_overlay_widget()
        self._overlay_widget.setVisible(visible)
        if visible:
            self._overlay_widget.raise_()
            self._overlay_widget.set_fade(self._overlay_opacity, self._overlay_slide)

    def _update_overlay_geometry(self):
        """保持 hover overlay 与绘制内容同步，支持 x/y_offset 位移动画。

        仅在卡片尺寸或绘制偏移真正变化时更新子控件几何。滑入/滑出动画由
        ``set_fade`` 驱动自绘渐变，绝不逐帧调用 ``setGeometry`` / 布局激活，
        因而不会产生内部控制按钮或卡片内容的重复布局。平移整张覆盖层时
        其内部布局保持原尺寸，无需重排。
        """
        widget = self._overlay_widget
        if not widget:
            return
        rect = self.rect()
        if self._x_offset or self._y_offset:
            rect.translate(self._x_offset, self._y_offset)
        size_changed = widget.size() != rect.size()
        if widget.geometry() != rect:
            widget.setGeometry(rect)
        # 只有覆盖层尺寸实际变化才同步按钮布局；平移和动画进度均不触发 relayout。
        if size_changed:
            overlay_layout = widget.layout()
            if overlay_layout is not None:
                overlay_layout.activate()
        self._sync_overlay_fade()

    def _sync_overlay_fade(self):
        """只推送覆盖层自绘进度（透明度和滑入位置），不触碰任何布局。"""
        widget = self._overlay_widget
        if not widget:
            return
        if self._overlay_enabled and self._actions:
            widget.set_fade(self._overlay_opacity, self._overlay_slide)

    # ── Event handling ────────────────────────────────────────

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._precache_preview_paths()
        self._update_overlay_geometry()

    def mousePressEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton and not self._disabled:
            self._pressed = True
            self._animate_card_scale(0.97, 80, QEasingCurve.OutBack)
            self.update()
        super().mousePressEvent(event)

    def focusOutEvent(self, event):
        """失去键盘焦点时立即清除键盘焦点描边，避免焦点框常驻。"""
        if self._keyboard_focused:
            self.set_keyboard_focused(False)
        super().focusOutEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent):
        if event.button() == Qt.LeftButton:
            self._pressed = False
            self._animate_card_scale(1.0, 120, QEasingCurve.OutCubic)
            self.update()
            if self.rect().contains(event.position().toPoint()) and not self._disabled:
                self.clicked.emit(self._file_path)
        elif event.button() == Qt.RightButton:
            if self.rect().contains(event.position().toPoint()) and not self._disabled:
                self.right_clicked.emit(self._file_path)
        super().mouseReleaseEvent(event)

    def enterEvent(self, event):
        # 选中/预览态同样维护 _hovered（用于背景遮罩反馈）。
        # 预览态也允许浮出操作层：经典布局下当前预览卡同样可以悬浮重命名；
        # 框选选中态仍不显示（避免多选时误触删除/重命名）。
        self._hovered = True
        if not self._disabled:
            if not self._is_selected and not self._is_pending_delete:
                self._animate_overlay(1.0)
        super().enterEvent(event)

    def leaveEvent(self, event):
        self._hovered = False
        self._pressed = False
        if not self._is_selected:
            self._animate_overlay(0.0)
        self._animate_card_scale(1.0)
        super().leaveEvent(event)

    def showEvent(self, event):
        """卡片重新显示：仅当仍处预览态且窗口可见时重新入场，避免后台空转。"""
        super().showEvent(event)
        self._sync_preview_lifecycle()
        # 子控件 showEvent 可能先于顶层 windowHandle 变为 Visible。
        if self._is_previewing:
            self._queue_preview_lifecycle_sync()

    def hideEvent(self, event):
        """失焦/隐藏页切换立即释放订阅；保留 _is_previewing 供重新显示时恢复。"""
        self._stop_preview_immediately()
        super().hideEvent(event)

    def eventFilter(self, watched, event):
        """监听顶层窗口最小化/恢复/隐藏，不安装全局轮询定时器。"""
        if watched is getattr(self, "_preview_watched_window", None) and event.type() in (
            QEvent.Show,
            QEvent.Hide,
            QEvent.WindowStateChange,
            QEvent.Close,
        ):
            if event.type() == QEvent.Close:
                self._stop_preview_immediately()
            else:
                self._sync_preview_lifecycle()
                if event.type() in (QEvent.Show, QEvent.WindowStateChange):
                    self._queue_preview_lifecycle_sync()
        return super().eventFilter(watched, event)

    # ── Animations ────────────────────────────────────────────

    def _animate_overlay(self, target: float):
        """驱动 hover 覆盖层平滑过渡（120ms OutCubic，与收藏夹弹窗/文件选择器一致）。"""
        self._overlay_target = float(target)
        self._hover_anim.stop()
        self._slide_anim.stop()
        if not is_animation_enabled("card_hover", default=True):
            self._overlay_opacity = self._overlay_target
            self._overlay_slide = self._overlay_target
            self._update_overlay_visibility()
            self._sync_overlay_fade()
            self.update()
            return
        d = abs(self._overlay_target - self._overlay_opacity)
        duration = max(30, int(120 * d))
        self._hover_anim.setDuration(duration)
        self._hover_anim.setStartValue(self._overlay_opacity)
        self._hover_anim.setEndValue(self._overlay_target)
        self._hover_anim.start()
        self._slide_anim.setDuration(duration)
        self._slide_anim.setStartValue(self._overlay_slide)
        self._slide_anim.setEndValue(self._overlay_target)
        self._slide_anim.start()
        self._update_overlay_visibility()

    def _animate_card_scale(self, target: float, duration: int = 120, easing=QEasingCurve.OutCubic):
        self._card_scale_anim.stop()
        self._card_scale_anim.setDuration(duration)
        self._card_scale_anim.setEasingCurve(easing)
        self._card_scale_anim.setStartValue(self._card_scale)
        self._card_scale_anim.setEndValue(target)
        self._card_scale_anim.start()

    # ── Paint ─────────────────────────────────────────────────

    def paintEvent(self, event: QPaintEvent):
        painter = QPainter(self)
        if not painter.isActive():
            return

        try:
            painter.setRenderHint(QPainter.Antialiasing)
            painter.setRenderHint(QPainter.TextAntialiasing)
            painter.setPen(Qt.NoPen)

            config = self._get_config()
            colors = self._get_colors()
            padding = config["padding"]
            radius = config["radius"]
            gap = config["gap"]

            w = self.width()
            h = self.height()

            opacity = (0.5 if self._disabled else 1.0) * self._card_opacity
            painter.setOpacity(opacity)

            # 绘制级"向后缩小"：动画期间以卡片中心为基准等比缩放整卡绘制
            # （几何/布局不变；New 布局网格移除的"缩小渐隐"动画使用）。
            # 注意：这里不使用逐元素 painter.translate() 偏移，避免边框和背景
            # 渲染问题；内容位移动画由 _x_offset/_y_offset 在各自绘制坐标中叠加。
            if self._card_shrink != 1.0:
                painter.setRenderHint(QPainter.SmoothPixmapTransform)
                painter.translate(w / 2.0, h / 2.0)
                painter.scale(self._card_shrink, self._card_shrink)
                painter.translate(-w / 2.0, -h / 2.0)

            # ── 卡片底色与状态边框 ──
            # 预览安全色板：底色只用微染主题色相的锁定 S/L（不直接铺 accent），
            # 淡入淡出期间与普通底/选中底按透明度插值，不改任何几何与布局。
            preview_t = max(0.0, min(1.0, float(self._preview_opacity)))
            preview_visual = preview_t > 0.002 and not self._is_rename_mode
            palette = _get_preview_palette()
            border_width = (
                1.5
                if self._is_rename_mode or self._is_selected
                else (2.0 if preview_visual else 1.0)
            )
            if self._is_rename_mode:
                bg_color = QColor(self._style_colors["selected_bg"])
            elif preview_visual:
                # 框选/池中选中沿用既有 accent 覆盖底（保留状态辨识，不重复叠加）；
                # 普通预览卡在浅色下淡入安全微染底色，暗色保持主题卡底。
                if self._is_selected:
                    bg_color = QColor(self._anim_bg_color)
                elif palette["preview_bg"] is not None:
                    bg_color = _blend_card_colors(
                        colors["bg"], palette["preview_bg"], preview_t
                    )
                else:
                    bg_color = QColor(colors["bg"])
            elif self._is_selected:
                bg_color = QColor(self._anim_bg_color)
            else:
                bg_color = QColor(colors["bg"])

            # 使用内缩绘制方式，确保边框不被裁切（参考 file_horizontal_card._paint_card_surface）
            # drawRect 从 (0,0) 开始绘制，边框宽度的一半会超出控件边界被裁切
            # 解决方法：使用 adjusted 将矩形向内收缩 border_width/2
            # 注意：translate 后坐标原点已偏移，draw_rect 从 (0,0) 开始是相对于偏移后的原点
            draw_rect = QRectF(0, 0, w, h).adjusted(
                border_width / 2.0,
                border_width / 2.0,
                -border_width / 2.0,
                -border_width / 2.0,
            )

            # 基础圆角填充；预览流光稍后统一在内容层之上用共享 renderer 绘制。
            if self._is_rename_mode:
                border_pen = QPen(self._style_colors["selected_border"], 1.5)
            elif preview_visual:
                # 预览态：底层描边随流光淡入消退；选中态虚线在淡入期平滑让位，
                # 预览满强度时不与流光叠成双重边框。
                legacy_border = None
                if self._is_selected and preview_t < 0.998:
                    legacy_border = (QColor(self._anim_border_color), Qt.DashLine)
                elif not self._is_selected and preview_t < 0.998:
                    legacy_border = (
                        QColor(
                            colors["border"]
                            if self._hovered and not self._disabled
                            else self._anim_border_color
                        ),
                        Qt.SolidLine,
                    )
                if legacy_border is not None:
                    edge_color, edge_style = legacy_border
                    edge_color.setAlpha(int(round(edge_color.alpha() * (1.0 - preview_t))))
                    border_pen = QPen(edge_color, border_width, edge_style)
                else:
                    border_pen = QPen(Qt.NoPen)
            elif self._is_selected:
                border_pen = QPen(self._anim_border_color, border_width, Qt.DashLine)
            elif not self._show_border:
                border_pen = QPen(Qt.NoPen)
                draw_rect = QRectF(0.0, 0.0, float(w), float(h))
            else:
                edge_color = (
                    colors["border"]
                    if self._hovered and not self._disabled
                    else self._anim_border_color
                )
                border_pen = QPen(edge_color, border_width)
            painter.setPen(border_pen)
            painter.setBrush(bg_color)
            painter.drawRoundedRect(draw_rect, radius, radius)

            # 键盘光标描边（储存池方向键导航）：2px 主题色实线，
            # 覆盖在状态边框之上，与「框选选中」虚线、「预览」流光区分。
            if self._keyboard_focused and not self._disabled:
                focus_rect = QRectF(0, 0, w, h).adjusted(1.0, 1.0, -1.0, -1.0)
                painter.setPen(QPen(tm.accent, 2.0))
                painter.setBrush(Qt.NoBrush)
                painter.drawRoundedRect(focus_rect, radius, radius)

            painter.setPen(Qt.NoPen)

            # hover 反馈（与收藏夹弹窗 FavoritesListWidget / 文件选择器 FileCardDelegate 一致）：
            # 整卡平滑叠加 tm.hover_veil 圆角覆盖层；框选选中/待删除态不叠加。
            pending_t = max(0.0, min(1.0, float(self._pending_delete_progress)))
            if (
                (self._hovered or self._overlay_opacity > 0.003)
                and not self._disabled
                and not self._is_selected
                and pending_t <= 0.002
            ):
                hover_progress = max(0.0, min(1.0, float(self._overlay_opacity)))
                hover_alpha = int(round(colors["hover_overlay"].alpha() * hover_progress))
                if hover_alpha > 0:
                    hover_color = QColor(colors["hover_overlay"])
                    hover_color.setAlpha(hover_alpha)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(hover_color)
                    painter.drawRoundedRect(draw_rect, radius, radius)

            # 待删除态：原内容区随过渡完全淡出，杜绝与提示文本/图标重叠混杂。
            content_opacity = opacity * max(0.0, 1.0 - pending_t)
            painter.setOpacity(content_opacity)

            # ── Media Area ──
            media_size = config["media_size"]
            icon_size = config["icon_size"]

            # 应用 x/y_offset 偏移到媒体布局
            if self._layout_mode == "horizontal":
                media_x = padding + self._x_offset
                media_y = (h - media_size) / 2.0 + self._y_offset
            else:
                media_x = (w - media_size) / 2.0 + self._x_offset
                media_y = padding + self._y_offset

            media_rect = QRectF(media_x, media_y, media_size, media_size)

            # Media content — 无灰色背景填充，图标直接绘制，尺寸为 media 区域 × _MEDIA_ICON_SCALE
            # （与 FileCardDelegate._draw_icon_pixmap 一致，参考 FileBlockCard._draw_scaled_pixmap）
            if self._media_pixmap and not self._media_pixmap.isNull():
                # DPR 感知：QPixmap.width() 返回物理像素，除以 DPR 得逻辑尺寸
                pix = self._media_pixmap
                dpr = pix.devicePixelRatio()
                lw = pix.width() / dpr if dpr > 0 else pix.width()
                lh = pix.height() / dpr if dpr > 0 else pix.height()
                if lw > 0 and lh > 0:
                    display_size = int(media_size * _MEDIA_ICON_SCALE)
                    # 等比缩放至填满显示尺寸。注意 scaled() 保留原 DPR：目标尺寸必须用
                    # 物理像素（display_size × dpr），否则高 DPI 下逻辑尺寸会缩小 dpr 倍
                    #（恰好同尺寸时跳过缩放，避免无谓拷贝）
                    if lw != display_size or lh != display_size:
                        # 按 (原图标识, 目标尺寸, DPR) LRU 缓存平滑缩放结果
                        pix = _get_scaled_icon(pix, display_size)
                        dpr = pix.devicePixelRatio()
                        lw = pix.width() / dpr
                        lh = pix.height() / dpr
                    # 以 media 区域中心为基准居中
                    offset_x = int(media_rect.center().x() - lw / 2.0)
                    offset_y = int(media_rect.center().y() - lh / 2.0)
                    painter.drawPixmap(offset_x, offset_y, pix)
                    badge = self._media_badge_pixmap
                    if (
                        self._show_thumbnail_type_badge
                        and badge is not None
                        and not badge.isNull()
                    ):
                        paint_thumbnail_type_badge(
                            painter,
                            QRectF(float(offset_x), float(offset_y), lw, lh),
                            badge,
                            media_size=media_size,
                        )
            elif self._media_icon:
                # 字号按放大后的图标尺寸比例计算，视觉占比与填满的图标一致
                icon_font = _get_font(
                    "Segoe UI Symbol",
                    max(icon_size, int(media_size * 0.6 * _MEDIA_ICON_SCALE)),
                    QFont.Normal,
                )
                painter.setFont(icon_font)
                if self._disabled:
                    painter.setPen(tm.alpha_of(tm.mid, 60))
                else:
                    painter.setPen(colors["icon"])
                painter.drawText(
                    media_rect,
                    Qt.AlignCenter,
                    self._media_icon,
                )

            # ── Text Area ──
            # 应用 x/y_offset 偏移到文字布局
            if self._layout_mode == "horizontal":
                text_x = media_x + media_size + gap + self._x_offset
                # 文字块整体垂直居中，与文件选择器 list 模式卡片排列一致
                text_block_h = self._calc_text_height(config)
                text_y = (h - text_block_h) / 2.0 + self._y_offset
                # 右侧操作按钮层可见时自动收缩文字宽度避让按钮（对齐收藏夹弹窗排版）
                right_reserve = (
                    max(padding, self._horizontal_action_reserve())
                    if self._should_show_overlay_widget()
                    else padding
                )
                text_w = max(0.0, w - text_x - right_reserve)
                text_h = text_block_h
            else:
                text_x = padding + self._x_offset
                text_y = media_y + media_size + gap + self._y_offset
                text_w = w - padding * 2
                text_h = h - text_y - padding

            text_rect = QRectF(text_x, text_y, text_w, text_h)
            self._draw_text(painter, text_rect, config, colors)

            # 恢复基础不透明度，绘制预览流光与待删除二次确认层
            painter.setOpacity(opacity)

            # 共享预览层：先表面扫光（静默期跳过）再 80~85% 长尾锥形描边；
            # 全部为 QPainter 矢量/渐变，无模糊/阴影特效，不参与几何或布局。
            if preview_visual:
                self._preview_effect.paint(
                    painter,
                    QRectF(0.0, 0.0, w, h),
                    radius,
                    preview_t,
                    gradient_factory=self._make_preview_gradient,
                )

            # 待删除二次确认叠加层（危险红底/边框、trash 图标、提示文字、底部倒计时条）
            if pending_t > 0.002:
                self._paint_pending_delete_overlay(
                    painter, w, h, radius, config, pending_t
                )

            # Grayscale filter for disabled
            if self._disabled:
                painter.setOpacity(0.5)

        finally:
            if painter.isActive():
                painter.end()

    def _draw_text(self, painter: QPainter, rect: QRectF, config: dict, colors: dict):
        """Draw title, subtitle, and description text lines.

        QFont/QFontMetrics 与单行省略结果均走模块级有界缓存（见
        ``_get_font`` / ``_get_font_metrics`` / ``_get_elided_text``），
        绘制坐标与省略算法与旧实现完全一致。
        """
        if self._tile_style and self._layout_mode == "vertical":
            self._draw_tile_title(painter, rect, config, colors)
            return

        y = rect.y()
        x = rect.x()
        max_w = rect.width()
        line_gap = 4
        disabled_pen = tm.alpha_of(tm.mid, 60) if self._disabled else None

        # Title
        if self._title:
            size = config["title_size"]
            weight = config["title_weight"]
            fm = _get_font_metrics("Microsoft YaHei UI", size, weight)
            painter.setFont(_get_font("Microsoft YaHei UI", size, weight))
            painter.setPen(disabled_pen if self._disabled else colors["title"])
            elided = _get_elided_text(self._title, int(max_w), size, weight)
            painter.drawText(
                QRectF(x, y, max_w, fm.height()),
                Qt.AlignLeft | Qt.AlignTop | Qt.TextDontClip,
                elided,
            )
            y += fm.height() + line_gap

        # Subtitle
        if self._subtitle:
            size = config["subtitle_size"]
            weight = config["subtitle_weight"]
            fm = _get_font_metrics("Microsoft YaHei UI", size, weight)
            painter.setFont(_get_font("Microsoft YaHei UI", size, weight))
            painter.setPen(disabled_pen if self._disabled else colors["subtitle"])
            elided = _get_elided_text(self._subtitle, int(max_w), size, weight)
            painter.drawText(
                QRectF(x, y, max_w, fm.height()),
                Qt.AlignLeft | Qt.AlignTop | Qt.TextDontClip,
                elided,
            )
            y += fm.height() + line_gap

        # Description
        if self._desc:
            size = config["desc_size"]
            weight = config["desc_weight"]
            fm = _get_font_metrics("Microsoft YaHei UI", size, weight)
            painter.setFont(_get_font("Microsoft YaHei UI", size, weight))
            painter.setPen(disabled_pen if self._disabled else colors["desc"])
            # Word wrap the description
            text_rect = QRectF(x, y, max_w, rect.bottom() - y)
            painter.drawText(
                text_rect,
                Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap,
                self._desc,
            )

    def _draw_tile_title(
        self, painter: QPainter, rect: QRectF, config: dict, colors: dict
    ) -> None:
        """平铺样式的标题绘制：居中、单行/双行自适应。

        与 ``FileCardDelegate._draw_text`` 使用同一套换行算法（单行放不下的
        名称折为两行：第一行尽量放满，第二行省略号截断），保证网格瓦片卡
        与文件选择器网格卡的文件名呈现完全一致。断行/省略结果按
        (标题, 宽度, 字号, 字重) 缓存，绘制坐标不变。
        """
        if not self._title:
            return
        size = config["title_size"]
        weight = config["title_weight"]
        if self._disabled:
            painter.setPen(tm.alpha_of(tm.mid, 60))
        else:
            painter.setPen(colors["title"])
        # 字体、断行、省略与单双行坐标全部复用 card_core；池卡固定居中，
        # 文件选择器列表卡则按列表形态左对齐。
        paint_two_line_title(
            painter, rect, self._title, size, weight, Qt.AlignHCenter
        )

    def _paint_pending_delete_overlay(
        self,
        painter: QPainter,
        w: int,
        h: int,
        radius: float,
        config: dict,
        progress: float,
    ) -> None:
        """绘制待删除二次确认态叠加层（danger 底色/边框、垃圾桶徽章、提示文案、倒计时条）。

        Args:
            painter: 当前激活的 QPainter。
            w: 卡片逻辑宽度（px）。
            h: 卡片逻辑高度（px）。
            radius: 卡片圆角半径（px）。
            config: 当前布局配置字典。
            progress: 待删除态视觉过渡进度（0.0 ~ 1.0）。
        """
        t = max(0.0, min(1.0, float(progress)))
        dark = tm.is_dark_theme()
        danger = QColor(tm.danger)
        border_w = 1.5
        card_rect = QRectF(0.0, 0.0, float(w), float(h)).adjusted(
            border_w / 2.0,
            border_w / 2.0,
            -border_w / 2.0,
            -border_w / 2.0,
        )

        # 1. 高对比危险红实底与边框（随 t 平滑覆盖卡片，彻底隔离原内容视觉干扰）
        if dark:
            surface_rgb = _blend_card_colors(QColor(tm.surface), danger, 0.22)
            surface_rgb.setAlpha(int(round(244 * t)))
            fg_color = _blend_card_colors(danger, QColor(255, 255, 255), 0.22)
            badge_bg = tm.alpha_of(danger, 30)
            border_color = tm.alpha_of(danger, 92)
            sub_color = tm.alpha_of(tm.text, 78)
            track_color = tm.alpha_of(danger, 28)
        else:
            surface_rgb = _blend_card_colors(QColor(255, 255, 255), danger, 0.12)
            surface_rgb.setAlpha(int(round(248 * t)))
            fg_color = _blend_card_colors(danger, QColor(0, 0, 0), 0.18)
            badge_bg = tm.alpha_of(danger, 20)
            border_color = tm.alpha_of(danger, 85)
            sub_color = tm.alpha_of(tm.text, 75)
            track_color = tm.alpha_of(danger, 22)
        border_color.setAlpha(int(round(border_color.alpha() * t)))

        painter.save()
        try:
            painter.setPen(QPen(border_color, border_w))
            painter.setBrush(surface_rgb)
            painter.drawRoundedRect(card_rect, radius, radius)

            # 2. 图标徽章 + 提示文字（随 progress 淡入）
            painter.setOpacity(painter.opacity() * t)
            secs = max(0, int(self._pending_delete_seconds))
            padding = int(config.get("padding", 10))
            gap = int(config.get("gap", 8))

            if self._layout_mode == "horizontal":
                # 经典列表模式：左侧浅红圆底 trash.svg，右侧高对比主提示 + 清晰文件名
                media_size = int(config.get("media_size", 40))
                badge_size = max(24.0, min(32.0, float(media_size) * 0.78))
                badge_x = padding + self._x_offset + (media_size - badge_size) / 2.0
                badge_y = (h - badge_size) / 2.0 + self._y_offset
                badge_rect = QRectF(badge_x, badge_y, badge_size, badge_size)

                painter.setPen(Qt.NoPen)
                painter.setBrush(badge_bg)
                painter.drawEllipse(badge_rect)

                icon_inset = badge_size * 0.24
                render_svg_icon(
                    painter,
                    "trash",
                    badge_rect.adjusted(icon_inset, icon_inset, -icon_inset, -icon_inset),
                    fg_color,
                )

                text_x = padding + media_size + gap + self._x_offset
                text_w = max(12.0, float(w) - text_x - padding)
                prompt = f"再次右键删除 · {secs}s" if secs > 0 else "再次右键删除"
                prompt_font = _get_font("Microsoft YaHei UI", 10, QFont.Weight.Bold)
                prompt_fm = _get_font_metrics(
                    "Microsoft YaHei UI", 10, QFont.Weight.Bold
                )
                sub_font = _get_font("Microsoft YaHei UI", 9, QFont.Weight.Normal)
                sub_fm = _get_font_metrics(
                    "Microsoft YaHei UI", 9, QFont.Weight.Normal
                )
                line_gap = 2
                block_h = prompt_fm.height() + sub_fm.height() + line_gap
                top_y = (h - block_h) / 2.0 + self._y_offset

                painter.setFont(prompt_font)
                painter.setPen(fg_color)
                prompt_elided = _get_elided_text(
                    prompt, int(text_w), 10, QFont.Weight.Bold
                )
                painter.drawText(
                    QRectF(text_x, top_y, text_w, prompt_fm.height()),
                    Qt.AlignLeft | Qt.AlignVCenter,
                    prompt_elided,
                )

                painter.setFont(sub_font)
                painter.setPen(sub_color)
                sub_elided = _get_elided_text(
                    self._title, int(text_w), 9, QFont.Weight.Normal
                )
                painter.drawText(
                    QRectF(
                        text_x,
                        top_y + prompt_fm.height() + line_gap,
                        text_w,
                        sub_fm.height(),
                    ),
                    Qt.AlignLeft | Qt.AlignVCenter,
                    sub_elided,
                )
            else:
                # New 网格模式：上部居中浅红圆底 trash.svg，下部居中提示 + 秒数
                # 最小缩放（0.7）下卡宽约 70px，单行放不下完整提示，自动切为紧凑双行
                media_size = int(config.get("media_size", 44))
                badge_size = max(20.0, min(38.0, float(media_size) * 0.76))
                badge_x = (w - badge_size) / 2.0 + self._x_offset
                badge_y = (
                    padding + max(0.0, (media_size - badge_size) / 2.0) + self._y_offset
                )
                badge_rect = QRectF(badge_x, badge_y, badge_size, badge_size)

                painter.setPen(Qt.NoPen)
                painter.setBrush(badge_bg)
                painter.drawEllipse(badge_rect)

                icon_inset = badge_size * 0.24
                render_svg_icon(
                    painter,
                    "trash",
                    badge_rect.adjusted(icon_inset, icon_inset, -icon_inset, -icon_inset),
                    fg_color,
                )

                text_x = max(3.0, float(padding - 2)) + self._x_offset
                text_w = max(12.0, float(w) - text_x * 2.0)
                text_top = (
                    badge_y + badge_size + max(2.0, float(gap) - 1.0)
                )
                avail_h = max(0.0, float(h) - 4.0 - text_top)

                single_prompt = "再次右键删除"
                single_size = 10 if w >= 120 else 9
                fm_single = _get_font_metrics(
                    "Microsoft YaHei UI", single_size, QFont.Weight.Bold
                )
                if fm_single.horizontalAdvance(single_prompt) + 6 <= text_w:
                    # 宽卡（放大或大容器）：单行主提示 + 独立秒数行
                    painter.setFont(
                        _get_font("Microsoft YaHei UI", single_size, QFont.Weight.Bold)
                    )
                    painter.setPen(fg_color)
                    painter.drawText(
                        QRectF(text_x, text_top, text_w, fm_single.height()),
                        Qt.AlignHCenter | Qt.AlignTop,
                        single_prompt,
                    )
                    if secs > 0:
                        sec_y = text_top + fm_single.height() + 1.0
                        fm_sec = _get_font_metrics(
                            "Microsoft YaHei UI", 8, QFont.Weight.Normal
                        )
                        if sec_y + fm_sec.height() <= h - 4:
                            painter.setFont(
                                _get_font("Microsoft YaHei UI", 8, QFont.Weight.Normal)
                            )
                            painter.setPen(sub_color)
                            painter.drawText(
                                QRectF(text_x, sec_y, text_w, fm_sec.height()),
                                Qt.AlignHCenter | Qt.AlignTop,
                                f"{secs}s",
                            )
                else:
                    # 紧凑卡（默认 0.7 最小缩放）：双行居中完整展示，杜绝省略截断
                    line_size = 8
                    fm_line1 = _get_font_metrics(
                        "Microsoft YaHei UI", line_size, QFont.Weight.Bold
                    )
                    fm_line2 = _get_font_metrics(
                        "Microsoft YaHei UI", line_size, QFont.Weight.Normal
                    )
                    line1 = (
                        "再次右键"
                        if fm_line1.horizontalAdvance("再次右键") <= text_w
                        else "再右键"
                    )
                    line2_with_sec = f"删除 · {secs}s" if secs > 0 else "删除"
                    line2 = (
                        line2_with_sec
                        if fm_line2.horizontalAdvance(line2_with_sec) <= text_w
                        else "删除"
                    )
                    line_gap = 1.0
                    block_h = fm_line1.height() + fm_line2.height() + line_gap
                    y1 = text_top + max(0.0, (avail_h - block_h) / 2.0)
                    y2 = y1 + fm_line1.height() + line_gap

                    painter.setFont(
                        _get_font("Microsoft YaHei UI", line_size, QFont.Weight.Bold)
                    )
                    painter.setPen(fg_color)
                    painter.drawText(
                        QRectF(text_x, y1, text_w, fm_line1.height()),
                        Qt.AlignHCenter | Qt.AlignTop,
                        line1,
                    )
                    painter.setFont(
                        _get_font("Microsoft YaHei UI", line_size, QFont.Weight.Normal)
                    )
                    painter.setPen(fg_color)
                    painter.drawText(
                        QRectF(text_x, y2, text_w, fm_line2.height()),
                        Qt.AlignHCenter | Qt.AlignTop,
                        line2,
                    )

            # 3. 底部 2.5px 高对比危险红倒计时进度条（沿卡片圆角裁切）
            bar_h = 2.5
            clip = QPainterPath()
            clip.addRoundedRect(
                QRectF(0.0, 0.0, float(w), float(h)).adjusted(0.8, 0.8, -0.8, -0.8),
                max(0.0, radius - 0.8),
                max(0.0, radius - 0.8),
            )
            painter.save()
            painter.setClipPath(clip)
            painter.setPen(Qt.NoPen)
            track_rect = QRectF(0.0, float(h) - bar_h, float(w), bar_h)
            painter.setBrush(track_color)
            painter.drawRect(track_rect)

            ratio = max(0.0, min(1.0, float(self._pending_delete_ratio)))
            if ratio > 0.0:
                painter.setBrush(fg_color)
                painter.drawRect(
                    QRectF(0.0, float(h) - bar_h, float(w) * ratio, bar_h)
                )
            painter.restore()
        finally:
            painter.restore()
