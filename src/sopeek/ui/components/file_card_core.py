"""文件卡片共享视觉内核（文件选择器委托与储存池卡片共用）。

这里只放无 widget 生命周期依赖的绘制能力：

- 安全预览色板与渐变构建（只继承主题强调色的色相）；
- 预览流光的锥形渐变、圆角几何缓存与扫光渲染；
- 卡片标题的字体/断行/双行绘制。

文件选择器的 ``FileCardDelegate`` 与储存池的 ``StyledInfoCard`` 各自保留
布局、交互和生命周期；共用“怎么画”，差异项（额外按钮、副标题/描述行）
由各自按需启用。
"""

from __future__ import annotations

import math
from collections import OrderedDict
from typing import Any, Callable, Dict, Mapping, Optional

from PySide6.QtCore import QEasingCurve, QRectF, Qt
from PySide6.QtGui import (
    QBrush,
    QColor,
    QConicalGradient,
    QFont,
    QFontMetrics,
    QLinearGradient,
    QPainter,
    QPainterPath,
    QPen,
)

# 图标相对 media 区域的放大系数（>1 时图标超出 media 区域边界绘制）。
MEDIA_ICON_SCALE: float = 1.10

# 缩略图右下角文件类型角标参数（相对 media 区域尺寸与实际图片短边自适应约束）。
THUMBNAIL_BADGE_RATIO: float = 0.40
THUMBNAIL_BADGE_MIN_PX: float = 10.0
THUMBNAIL_BADGE_MAX_PX: float = 28.0
THUMBNAIL_BADGE_IMAGE_EDGE_RATIO: float = 0.62
# 角标相对真实图片右下角的外探比例（含 v3 SVG 自身透明留白补偿：
# 左右各约 13.1%、上下各约 4.8%），使可见图标主体向外错开约 18%~20%，
# 呈现叠放层次感而不与图片右下角两条边紧贴。
THUMBNAIL_BADGE_OFFSET_X_RATIO: float = 0.31
THUMBNAIL_BADGE_OFFSET_Y_RATIO: float = 0.23


def compute_thumbnail_badge_rect(
    image_rect: QRectF,
    *,
    media_size: float,
) -> QRectF:
    """计算叠加在实际渲染缩略图右下角的文件类型角标矩形。

    锚点严格取 ``image_rect``（保持宽高比缩放后的真实绘制范围）的右下角，
    而非外层正方形 ``media_rect`` 槽位：例如 16:9 横屏视频的角标会贴在
    视频画面偏上的右下角，9:16 竖屏缩略图则会贴在画面偏左的右下角。
    角标在水平与垂直方向均略微外探，与图片右下两条边错开形成叠放层次。

    Args:
        image_rect: 缩略图实际绘制的逻辑矩形。
        media_size: 外层卡片 media 槽位的逻辑边长。

    Returns:
        QRectF: 角标绘制矩形；若 ``image_rect`` 无效则返回空矩形。
    """
    img_w = float(image_rect.width())
    img_h = float(image_rect.height())
    if img_w <= 0.0 or img_h <= 0.0:
        return QRectF()
    base_size = max(
        12.0,
        min(THUMBNAIL_BADGE_MAX_PX, float(media_size) * THUMBNAIL_BADGE_RATIO),
    )
    min_edge = min(img_w, img_h)
    badge_size = max(
        THUMBNAIL_BADGE_MIN_PX,
        min(base_size, min_edge * THUMBNAIL_BADGE_IMAGE_EDGE_RATIO),
    )
    badge_size = min(badge_size, min_edge)
    offset_x = badge_size * THUMBNAIL_BADGE_OFFSET_X_RATIO
    offset_y = badge_size * THUMBNAIL_BADGE_OFFSET_Y_RATIO
    return QRectF(
        image_rect.right() - badge_size + offset_x,
        image_rect.bottom() - badge_size + offset_y,
        badge_size,
        badge_size,
    )


def paint_thumbnail_type_badge(
    painter: QPainter,
    image_rect: QRectF,
    badge_pixmap: Any,
    *,
    media_size: float,
) -> QRectF:
    """在实际渲染的缩略图右下角叠加对应文件类型图标角标。

    Args:
        painter: 已激活的 ``QPainter``。
        image_rect: 缩略图实际绘制的逻辑矩形。
        badge_pixmap: 文件类型图标 ``QPixmap``（使用现有 v3 多彩样式）。
        media_size: 外层卡片 media 槽位的逻辑边长。

    Returns:
        QRectF: 实际绘制的角标矩形；未绘制时返回空矩形。
    """
    if badge_pixmap is None or badge_pixmap.isNull():
        return QRectF()
    badge_rect = compute_thumbnail_badge_rect(image_rect, media_size=media_size)
    if badge_rect.isEmpty():
        return QRectF()
    painter.save()
    try:
        painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
        painter.drawPixmap(
            badge_rect,
            badge_pixmap,
            QRectF(0.0, 0.0, float(badge_pixmap.width()), float(badge_pixmap.height())),
        )
    finally:
        painter.restore()
    return badge_rect

# ── 预览态动效参数（单一事实来源；选择器委托与储存池卡片共用）──────────────
# 双环焦点描边：外环是 2px 锥形流光主环；内环是紧贴其内侧的 1.5px 隔离环，
# 浅色 alpha235 切开拓扑同色的选中底，暗色为 alpha45 的细微亮线。
PREVIEW_EDGE_PERIOD_S: float = 5.0
PREVIEW_EDGE_FADE_MS: int = 300
PREVIEW_EDGE_WIDTH: float = 2.0
PREVIEW_ISOLATION_RING_WIDTH_LIGHT: float = 1.5
PREVIEW_ISOLATION_RING_WIDTH_DARK: float = 1.5
# 预览 + 选中叠加态：在选中底色的 alpha 基础上再乘以该系数（更通透），
# 让外圈双环从底色中凸显出来；只调透明度，保持主题强调色的 RGB 不变。
PREVIEW_SELECTED_FILL_ALPHA_FACTOR: float = 0.92
PREVIEW_ISOLATION_RING_ALPHA_LIGHT: int = 235
PREVIEW_ISOLATION_RING_ALPHA_DARK: int = 45
PREVIEW_SHEEN_PERIOD_S: float = 5.5
PREVIEW_SHEEN_SWEEP_S: float = 1.35
PREVIEW_SHEEN_ANGLE_DEG: float = 120.0
PREVIEW_SHEEN_BAND_RATIO: float = 0.38
PREVIEW_SHEEN_ALPHA_PEAK_DARK: int = 32
PREVIEW_SHEEN_ALPHA_PEAK_LIGHT: int = 175
PREVIEW_FPS: float = 60.0
PREVIEW_SHEEN_EASING: QEasingCurve = QEasingCurve(QEasingCurve.InOutSine)

CARD_FONT_FAMILY: str = "Microsoft YaHei UI"


def build_preview_palette(accent: QColor, is_dark: bool) -> Dict[str, Any]:
    """从强调色安全派生预览底色、锥形流光与表面扫光的预计算色板。

    流光、扫光与浅色微染预览底色只抽取强调色色相；这些派生颜色的 S/L/A
    使用锁定值，不继承主题强调色原始 RGB、饱和度或明度。无彩色
    （``h < 0`` 或饱和度 < 0.08）时强制 S = 0，避免 Qt 的无效色相 -1
    被当成红色。预览叠加选中态的填充色则保留主题强调色原 RGB，仅按
    ``PREVIEW_SELECTED_FILL_ALPHA_FACTOR`` 进一步降低 alpha。

    Args:
        accent: 当前主题强调色，仅读取 ``hslHueF`` / ``hslSaturationF``。
        is_dark: 是否为暗色主题。

    Returns:
        含 ``dark``、``preview_bg``、预览叠加选中态的填充色、``edge_stops``
        与 ``sheen_stops`` 的色板。
    """
    source = QColor(accent)
    raw_hue = source.hslHueF()
    # 阈值固定 0.08：低饱和/纯灰/黑白都按无彩色处理，S 全部锁定为 0。
    achromatic = raw_hue < 0.0 or source.hslSaturationF() < 0.08
    hue = raw_hue % 1.0 if raw_hue >= 0.0 else 0.0

    def derive(
        saturation: float, lightness: float, alpha: int, hue_offset: float = 0.0
    ) -> QColor:
        safe_saturation = 0.0 if achromatic else saturation
        safe_hue = 0.0 if achromatic else (hue + hue_offset) % 1.0
        return QColor.fromHslF(
            safe_hue, safe_saturation, lightness, max(0, min(255, alpha)) / 255.0
        )

    def translucent(alpha: int) -> QColor:
        """以主题强调色原 RGB 生成指定透明度的填充色（仅调 alpha）。"""
        color = QColor(source)
        color.setAlpha(max(0, min(255, int(round(alpha)))))
        return color

    if is_dark:
        # 暗色「Apple TV 冰透长尾」：S/L/A 全部锁定，主峰为纯白高光核心。
        # 0.38 处色相 +0.10（约 +36°）拉开尾段色散，保持冰透而不泛白浑浊。
        base = derive(0.40, 0.75, 28)       # 0.00~0.15 极低透明基底（15% 留白）
        tail_start = derive(0.72, 0.60, 75, 0.10)   # 0.38 色相 +36°，尾部色散
        mid = derive(0.78, 0.64, 135)       # 0.64 中段光晕
        pre_peak = derive(0.65, 0.78, 195)  # 0.84 浅亮过渡
        peak = QColor(255, 255, 255, 245)   # 0.93 纯净白高光核心
        preview_bg: Optional[QColor] = None
        # 暗色池中 / 框选选中底原本为 accent alpha 40 / 25；预览叠加时更通透。
        preview_selected_bg = translucent(40 * PREVIEW_SELECTED_FILL_ALPHA_FACTOR)
        preview_box_selected_bg = translucent(25 * PREVIEW_SELECTED_FILL_ALPHA_FACTOR)
        sheen_peak = PREVIEW_SHEEN_ALPHA_PEAK_DARK
        isolation_color = QColor(
            255, 255, 255, PREVIEW_ISOLATION_RING_ALPHA_DARK
        )
        isolation_width = PREVIEW_ISOLATION_RING_WIDTH_DARK
        stops = (
            (0.00, base),
            (0.15, QColor(base)),
            (0.38, tail_start),
            (0.64, mid),
            (0.84, pre_peak),
            (0.93, peak),
            (1.00, QColor(base)),
        )
    else:
        # 浅色「极光琉璃长尾」：锁定 S/L/A，主环加粗并提高饱和/明暗反差；
        # 0.38 处 +0.13、0.65 处 +0.05 两段色散，0.85 深色高能主色与 0.94
        # 明亮冰白尖端形成玻璃折光点，确保叠在同色系选中底上仍清晰可辨。
        preview_bg = derive(0.35, 0.96, 255)  # 卡片预览底色 H=h, S=.35, L=.96, A=1
        # 浅色池中 / 框选选中底原本为 accent alpha 32 / 20；预览叠加时更通透。
        preview_selected_bg = translucent(32 * PREVIEW_SELECTED_FILL_ALPHA_FACTOR)
        preview_box_selected_bg = translucent(20 * PREVIEW_SELECTED_FILL_ALPHA_FACTOR)
        base = derive(0.60, 0.48, 65)        # 0.00~0.15 极低透明基底（15% 留白）
        tail_start = derive(0.78, 0.52, 135, 0.13)  # 0.38 色相 +47°，强色散起势
        mid = derive(0.85, 0.45, 200, 0.05)         # 0.65 色相 +18°，中段过渡
        pre_peak = derive(0.90, 0.38, 250)          # 0.85 高能主色（更深更锐利）
        peak = derive(0.80, 0.78, 255)              # 0.94 冰白折光尖端
        sheen_peak = PREVIEW_SHEEN_ALPHA_PEAK_LIGHT
        isolation_color = QColor(
            255, 255, 255, PREVIEW_ISOLATION_RING_ALPHA_LIGHT
        )
        isolation_width = PREVIEW_ISOLATION_RING_WIDTH_LIGHT
        stops = (
            (0.00, base),
            (0.15, QColor(base)),
            (0.38, tail_start),
            (0.65, mid),
            (0.85, pre_peak),
            (0.94, peak),
            (1.00, QColor(base)),
        )
    clear_white = QColor(255, 255, 255, 0)
    return {
        "dark": bool(is_dark),
        "preview_bg": preview_bg,
        "preview_selected_bg": preview_selected_bg,
        "preview_box_selected_bg": preview_box_selected_bg,
        "edge_stops": stops,
        "isolation_ring_color": isolation_color,
        "isolation_ring_width": isolation_width,
        "sheen_stops": (
            (0.0, clear_white),
            (0.5, QColor(255, 255, 255, sheen_peak)),
            (1.0, QColor(255, 255, 255, 0)),
        ),
    }


def make_preview_gradient(
    rect: QRectF,
    angle_deg: float,
    opacity: float,
    palette: Mapping[str, Any],
) -> QConicalGradient:
    """构建预览态边缘流光（85% 周长长拖尾 + 15% 极低透明基底间隔）。

    圆心固定在卡片中心；每帧只拷贝预计算色标并缩放 alpha，不执行
    ``fromHslF``，也不读取强调色的原始 RGB。
    """
    factor = max(0.0, min(1.0, float(opacity)))
    gradient = QConicalGradient(rect.center().x(), rect.center().y(), angle_deg)
    for pos, base_color in palette["edge_stops"]:
        color = QColor(base_color)
        color.setAlpha(int(round(base_color.alpha() * factor)))
        gradient.setColorAt(pos, color)
    return gradient


def make_preview_sheen(
    rect: QRectF,
    progress: float,
    palette: Mapping[str, Any],
) -> QLinearGradient:
    """构建表面扫光的斜向纯白光带（仅在扫光激活的帧调用）。

    方向按 CSS 角度约定（120° = 从左上扫向右下）；光带宽度占卡片沿扫光
    方向投影行程的 ``PREVIEW_SHEEN_BAND_RATIO``，透明→峰值→透明羽化。
    """
    width, height = rect.width(), rect.height()
    angle = math.radians(PREVIEW_SHEEN_ANGLE_DEG)
    dir_x, dir_y = math.sin(angle), -math.cos(angle)
    corners = ((0.0, 0.0), (width, 0.0), (0.0, height), (width, height))
    projections = [x * dir_x + y * dir_y for x, y in corners]
    projection_min = min(projections)
    travel = max(projections) - projection_min
    band = max(1.0, travel * PREVIEW_SHEEN_BAND_RATIO)
    # 进度 0 时光带前沿恰在左上角外，进度 1 时光带尾沿离开右下角。
    center_projection = (
        projection_min - band / 2.0 + max(0.0, min(1.0, progress)) * (travel + band)
    )
    anchor_x, anchor_y = width / 2.0, height / 2.0
    delta = center_projection - (anchor_x * dir_x + anchor_y * dir_y)
    center_x = anchor_x + dir_x * delta
    center_y = anchor_y + dir_y * delta
    half = band / 2.0
    gradient = QLinearGradient(
        center_x - dir_x * half,
        center_y - dir_y * half,
        center_x + dir_x * half,
        center_y + dir_y * half,
    )
    for pos, color in palette["sheen_stops"]:
        gradient.setColorAt(pos, color)
    return gradient


class PreviewEffectRenderer:
    """预览态流光/扫光的共享渲染器（不持有 QWidget，也不启动定时器）。

    调用方负责生命周期与帧时钟：仅在预览卡片可见时把 ``elapsed_s``
    喂给 :meth:`set_motion`，每帧对当前卡片调用 :meth:`paint`。
    圆角裁剪路径、外环流光路径与内环隔离线路径按 ``(宽, 高, 圆角)`` 缓存，
    几何不变时 ``paint`` 内不创建 ``QPainterPath``；静默期不构建扫光渐变。
    """

    def __init__(self, palette_provider: Callable[[], Mapping[str, Any]]) -> None:
        self._palette_provider = palette_provider
        self.angle: float = 0.0
        self.sheen_active: bool = False
        self.sheen_progress: float = 0.0
        self._path_key: Optional[tuple] = None
        self.clip_path: Optional[QPainterPath] = None
        self.outer_ring_path: Optional[QPainterPath] = None
        self.isolation_ring_path: Optional[QPainterPath] = None

    def set_motion(self, elapsed_s: float) -> None:
        """按已播放墙钟秒数更新锥形流光角度与表面扫光进度。"""
        elapsed = max(0.0, float(elapsed_s))
        self.angle = (elapsed * 360.0 / PREVIEW_EDGE_PERIOD_S) % 360.0
        phase = elapsed % PREVIEW_SHEEN_PERIOD_S
        if phase < PREVIEW_SHEEN_SWEEP_S:
            self.sheen_active = True
            raw = phase / PREVIEW_SHEEN_SWEEP_S
            self.sheen_progress = PREVIEW_SHEEN_EASING.valueForProgress(raw)
        else:
            self.sheen_active = False
            self.sheen_progress = 0.0

    def reset_motion(self) -> None:
        """回到进入预览前的初始相位。"""
        self.angle = 0.0
        self.sheen_active = False
        self.sheen_progress = 0.0

    def ensure_paths(self, width: float, height: float, radius: float) -> None:
        """按卡片几何与色板预计算并缓存圆角路径（仅几何/环宽变化时重建）。"""
        isolation_width = float(
            self._palette_provider().get(
                "isolation_ring_width", PREVIEW_ISOLATION_RING_WIDTH_LIGHT
            )
        )
        # 键仍包含隔离环宽度：当前明暗均为 1.5px，未来单独调整某主题的环宽时
        # inner path 必须同步重建，避免沿用旧缩进导致与笔宽错位。
        key = (
            round(float(width), 3),
            round(float(height), 3),
            round(float(radius), 3),
            round(isolation_width, 3),
        )
        if (
            key == self._path_key
            and self.clip_path is not None
            and self.outer_ring_path is not None
            and self.isolation_ring_path is not None
        ):
            return
        self._path_key = key
        clip = QPainterPath()
        clip.addRoundedRect(QRectF(0.0, 0.0, width, height), radius, radius)
        self.clip_path = clip

        def ring_path(center_inset: float) -> QPainterPath:
            # 返回位于距卡片外沿 center_inset 处的圆角中心线；笔宽由调用方给。
            center_inset = max(0.0, center_inset)
            path = QPainterPath()
            inner_w = max(0.0, width - center_inset * 2.0)
            inner_h = max(0.0, height - center_inset * 2.0)
            inner_radius = max(0.0, radius - center_inset)
            path.addRoundedRect(
                QRectF(center_inset, center_inset, inner_w, inner_h),
                inner_radius,
                inner_radius,
            )
            return path

        edge_width = PREVIEW_EDGE_WIDTH
        # 外环中心线位于描边半宽处：笔触外沿贴合卡片外缘，内沿距外缘 edge_width。
        self.outer_ring_path = ring_path(edge_width / 2.0)
        # 内环紧贴外环内侧：中心线 = 外环总宽 + 内环半宽；圆角半径同步内缩，
        # 使两层环在四个圆角上保持等距，不退化成直边或相互压叠。
        self.isolation_ring_path = ring_path(
            edge_width + isolation_width / 2.0
        )

    def make_gradient(
        self, rect: QRectF, angle_deg: float, opacity: float = 1.0
    ) -> QConicalGradient:
        """用当前色板构建锥形流光渐变。"""
        return make_preview_gradient(rect, angle_deg, opacity, self._palette_provider())

    def make_sheen(self, rect: QRectF, progress: float) -> QLinearGradient:
        """用当前色板构建表面扫光渐变。"""
        return make_preview_sheen(rect, progress, self._palette_provider())

    def paint(
        self,
        painter: QPainter,
        rect: QRectF,
        radius: float,
        opacity: float,
        *,
        gradient_factory: Optional[
            Callable[[QRectF, float, float], QConicalGradient]
        ] = None,
        sheen_factory: Optional[Callable[[QRectF, float], QLinearGradient]] = None,
    ) -> None:
        """在卡片内容层之上叠加预览动效：先表面扫光，再双环焦点描边。

        每次绘制先 save()/restore()，不修改卡片几何、文本/图标位置或布局；
        仅对当前卡片局部区域绘制。``opacity`` 同时作用于扫光、隔离环与外环流光。
        """
        factor = max(0.0, min(1.0, float(opacity)))
        if factor <= 0.002:
            return
        width, height = rect.width(), rect.height()
        if width < 1.0 or height < 1.0:
            return
        self.ensure_paths(width, height, radius)
        clip_path = self.clip_path
        outer_ring_path = self.outer_ring_path
        isolation_ring_path = self.isolation_ring_path
        if (
            clip_path is None
            or outer_ring_path is None
            or isolation_ring_path is None
        ):
            return

        # 保留调用方已有的整卡透明度（例如卡片透明度动画 / 禁用态），不能把
        # 遮罩层的局部 setOpacity 当成只有预览淡入系数。
        base_opacity = painter.opacity()
        painter.save()
        painter.translate(rect.x(), rect.y())
        local_rect = QRectF(0.0, 0.0, width, height)
        palette = self._palette_provider()

        # 1) 表面扫光：静默期直接跳过（不构造渐变、不绘制、不裁剪）。
        if self.sheen_active:
            painter.save()
            painter.setClipPath(clip_path)
            painter.setPen(Qt.NoPen)
            if sheen_factory is not None:
                sheen = sheen_factory(local_rect, self.sheen_progress)
            else:
                sheen = make_preview_sheen(local_rect, self.sheen_progress, palette)
            sheen_brush = QBrush(sheen)
            painter.setOpacity(base_opacity * factor)
            painter.setBrush(sheen_brush)
            painter.drawRect(local_rect)
            painter.restore()

        # 2) 双环焦点：无任何向内扩散的模糊/多环光晕。先画内侧隔离环，
        #    再画贴合外缘的锥形流光主环；全部为锐利矢量描边。
        if gradient_factory is not None:
            gradient = gradient_factory(local_rect, self.angle, factor)
        else:
            gradient = make_preview_gradient(local_rect, self.angle, factor, palette)
        gradient_brush = QBrush(gradient)
        painter.setBrush(Qt.NoBrush)
        painter.setOpacity(base_opacity)
        isolation_width = float(
            palette.get("isolation_ring_width", PREVIEW_ISOLATION_RING_WIDTH_LIGHT)
        )
        isolation_pen = QPen(
            QColor(palette["isolation_ring_color"]),
            isolation_width,
            Qt.SolidLine,
            Qt.RoundCap,
            Qt.RoundJoin,
        )
        painter.setPen(isolation_pen)
        painter.drawPath(isolation_ring_path)
        outer_edge_pen = QPen(
            gradient_brush,
            PREVIEW_EDGE_WIDTH,
            Qt.SolidLine,
            Qt.RoundCap,
            Qt.RoundJoin,
        )
        painter.setPen(outer_edge_pen)
        painter.drawPath(outer_ring_path)
        painter.restore()


# ── 标题文字：有界字体/断行缓存与双行绘制 ─────────────────────────────────
_CARD_FONT_CACHE: "OrderedDict[tuple, QFont]" = OrderedDict()
_CARD_FONT_METRICS_CACHE: "OrderedDict[tuple, QFontMetrics]" = OrderedDict()
_CARD_FONT_CACHE_CAP: int = 32
_TITLE_LAYOUT_CACHE: "OrderedDict[tuple, tuple]" = OrderedDict()
_TITLE_LAYOUT_CACHE_CAP: int = 512


def get_card_font(family: str, point_size: int, weight: int) -> QFont:
    """获取缓存的 QFont（按 (family, point_size, weight) 做有界 LRU）。"""
    key = (str(family), int(point_size), int(weight))
    font = _CARD_FONT_CACHE.get(key)
    if font is None:
        font = QFont(family, int(point_size), int(weight))
        _CARD_FONT_CACHE[key] = font
        if len(_CARD_FONT_CACHE) > _CARD_FONT_CACHE_CAP:
            _CARD_FONT_CACHE.popitem(last=False)
    else:
        _CARD_FONT_CACHE.move_to_end(key)
    return font


def get_card_font_metrics(family: str, point_size: int, weight: int) -> QFontMetrics:
    """获取缓存的 QFontMetrics（与 QFont 同键、同上限的 LRU）。"""
    key = (str(family), int(point_size), int(weight))
    fm = _CARD_FONT_METRICS_CACHE.get(key)
    if fm is None:
        fm = QFontMetrics(get_card_font(family, point_size, weight))
        _CARD_FONT_METRICS_CACHE[key] = fm
        if len(_CARD_FONT_METRICS_CACHE) > _CARD_FONT_CACHE_CAP:
            _CARD_FONT_METRICS_CACHE.popitem(last=False)
    else:
        _CARD_FONT_METRICS_CACHE.move_to_end(key)
    return fm


def layout_card_title(
    title: str,
    max_w: int,
    point_size: int,
    weight: int,
    family: str = CARD_FONT_FAMILY,
) -> tuple:
    """计算文件名的单行/双行断行与省略结果（按完整输入做有界 LRU）。

    整名放得下 → 单行；否则二分查找第一行最大可容纳字符数，余下部分
    ``ElideRight`` 省略。选择器卡片、储存池瓦片与列表标题共用此算法。

    Returns:
        ``(单行?, 行高, 首行文本, 次行文本)``；次行为空串表示无第二行。
    """
    key = (family, str(title), int(max_w), int(point_size), int(weight))
    cached = _TITLE_LAYOUT_CACHE.get(key)
    if cached is not None:
        _TITLE_LAYOUT_CACHE.move_to_end(key)
        return cached
    fm = get_card_font_metrics(family, point_size, weight)
    line_height = fm.height()
    if fm.horizontalAdvance(title) <= max_w:
        result = (True, line_height, title, "")
    else:
        lo, hi = 0, len(title)
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if fm.horizontalAdvance(title[:mid]) <= max_w:
                lo = mid
            else:
                hi = mid - 1
        first_line = title[:lo]
        remaining = title[len(first_line):].strip()
        second_line = (
            fm.elidedText(remaining, Qt.ElideRight, max_w) if remaining else ""
        )
        result = (False, line_height, first_line, second_line)
    _TITLE_LAYOUT_CACHE[key] = result
    if len(_TITLE_LAYOUT_CACHE) > _TITLE_LAYOUT_CACHE_CAP:
        _TITLE_LAYOUT_CACHE.popitem(last=False)
    return result


def paint_two_line_title(
    painter: QPainter,
    rect: QRectF,
    title: str,
    point_size: int,
    weight: int,
    horizontal_align: int,
    *,
    family: str = CARD_FONT_FAMILY,
) -> None:
    """以共享字体/断行算法绘制居中或左对齐的单行/双行标题。

    文本块在 ``rect`` 内整体垂直居中；双行行距固定 2px，第二行按宽度省略。
    画笔颜色由调用方按各自状态设置，本函数只负责字体、断行和文本坐标。
    """
    if not title:
        return
    painter.setFont(get_card_font(family, point_size, weight))
    max_w = int(rect.width())
    is_single, line_height, first_line, second_line = layout_card_title(
        title, max_w, point_size, weight, family
    )
    spacing = 2  # 行间距
    block_h = line_height if is_single else line_height * 2 + spacing
    block_y = rect.y() + max(0, int((rect.height() - block_h) / 2))

    if is_single:
        painter.drawText(
            QRectF(rect.x(), block_y, max_w, line_height),
            horizontal_align | Qt.AlignVCenter | Qt.TextDontClip,
            first_line,
        )
        return

    painter.drawText(
        QRectF(rect.x(), block_y, max_w, line_height),
        horizontal_align | Qt.AlignTop | Qt.TextDontClip,
        first_line,
    )
    if second_line:
        painter.drawText(
            QRectF(rect.x(), block_y + line_height + spacing, max_w, line_height),
            horizontal_align | Qt.AlignTop | Qt.TextDontClip,
            second_line,
        )


def clear_card_text_caches() -> None:
    """清空共享标题字体/度量/断行缓存（测试隔离/字体环境变化兜底）。"""
    _CARD_FONT_CACHE.clear()
    _CARD_FONT_METRICS_CACHE.clear()
    _TITLE_LAYOUT_CACHE.clear()


def format_file_size(size_bytes: Any) -> str:
    """将字节数格式化为可读的文件大小字符串（与储存池口径一致）。

    Args:
        size_bytes: 文件大小（字节），可为 int、float 或 None。

    Returns:
        格式化后的大小字符串，如 ``"512 B"`` / ``"1.50 MB"``；输入无效或为负时返回空字符串。
    """
    if size_bytes is None or isinstance(size_bytes, bool):
        return ""
    try:
        size_value = float(size_bytes)
    except (TypeError, ValueError):
        return ""
    if size_value < 0:
        return ""
    units = ("B", "KB", "MB", "GB", "TB")
    unit_index = 0
    while size_value >= 1024 and unit_index < len(units) - 1:
        size_value /= 1024.0
        unit_index += 1
    if unit_index == 0:
        return f"{int(size_value)} {units[unit_index]}"
    return f"{size_value:.2f} {units[unit_index]}"


def format_card_tooltip(*parts: object) -> str:
    """将文件信息卡片上的所有非空文本字段规范化为统一的 hover tooltip 文案。

    按传入顺序去除首尾空白、过滤空值并去重，使用换行符拼接，
    保证被省略的超长文件名与其余信息都能完整展示。
    """
    lines: list[str] = []
    seen: set[str] = set()
    for part in parts:
        if part is None:
            continue
        text = str(part).strip()
        if not text or text in seen:
            continue
        seen.add(text)
        lines.append(text)
    return "\n".join(lines)
