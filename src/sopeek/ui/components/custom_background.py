"""
Custom Image Background Widget

以用户自选图片作为窗口背景层：
1. cover 等比覆盖算法（完全覆盖窗口、居中裁切、严禁拉伸变形）
2. 交互期快速缩放 + 稳定后平滑缓存的绘制策略（与 Mica 一致）
3. 固定单槽位持久化导入（复制到 assets/backgrounds/ 下）

与 Mica 的核心差异：几何计算只与窗口尺寸相关，与窗口屏幕位置完全无关——
图像固定于窗口客户区，不随窗口移动而偏移或重新裁切。
"""

from __future__ import annotations

import math
import os
import shutil
from pathlib import Path
from typing import Optional, Tuple

from PySide6.QtCore import (
    QAbstractAnimation,
    QEasingCurve,
    QObject,
    QRect,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
)
from PySide6.QtGui import QColor, QImage, QPaintEvent, QPainter, QPixmap, QResizeEvent
from PySide6.QtWidgets import QWidget

from theme import tm
from sopeek.utils.app_logger import warning
from sopeek._paths import backgrounds_dir

# ---------------------------------------------------------------------------
# 模块常量
# ---------------------------------------------------------------------------

# 允许导入的背景图片扩展名白名单（小写比较）。
BACKGROUND_IMAGE_EXTENSIONS = frozenset({".png", ".jpg", ".jpeg", ".bmp", ".webp", ".gif"})
# 持久化子目录名（相对 ``<data>/assets``）。
BACKGROUND_DIR_NAME = "backgrounds"
# 固定单槽位文件名前缀（同名覆盖，保证同一时刻仅存在一张背景图）。
BACKGROUND_FILENAME_PREFIX = "custom_background"
# 交互停止后重建平滑缓存的延时（毫秒）。
SETTLE_INTERVAL_MS = 80
# 主题交叉过渡时长（毫秒，对齐 Mica XFADE_DURATION_MS 与内容层揭示 450ms）。
XFADE_DURATION_MS = 450
# 交叉过渡逐帧间隔（毫秒，约 60fps；现由 QVariantAnimation 按帧推送，
# 保留该常量仅作帧率备注，不再驱动任何 QTimer）。
XFADE_TICK_MS = 16
# 自定义图像可调参数：模糊半径（px，0 = 不模糊）与不透明度（0~1）。
IMAGE_BLUR_DEFAULT = 0.0
IMAGE_BLUR_MAX = 200.0
IMAGE_OPACITY_DEFAULT = 0.8


class LinearProgressAnimation(QVariantAnimation):
    """0.0→1.0 线性进度动画（替代 16ms QTimer + 手写 lerp 的共享驱动）。

    Qt 按帧插值并经 ``valueChanged`` 推送当前进度（Linear 与逐帧
    ``elapsed()/DURATION`` 的线性语义完全一致）；附带 QTimer 风格的
    ``isActive()`` 查询，供旧调用方沿用活动态判断。
    """

    def __init__(self, parent: QObject | None = None) -> None:
        """初始化进度动画（起止值固定 0.0→1.0，时长由工厂设定）。

        Args:
            parent: 父对象（持有引用，parent 销毁时自动回收）。
        """
        super().__init__(parent)
        self.setStartValue(0.0)
        self.setEndValue(1.0)
        self.setEasingCurve(QEasingCurve.Linear)

    def isActive(self) -> bool:
        """动画是否运行中（QTimer.isActive 语义的兼容查询）。

        Returns:
            bool: 运行中返回 True，停止/结束后返回 False。
        """
        return self.state() == QAbstractAnimation.Running


def create_linear_progress_animation(
    parent: QObject | None, duration_ms: int
) -> LinearProgressAnimation:
    """创建线性进度动画（背景交叉过渡三处的共享工厂）。

    ``material.MicaMaterial`` 的 settle/xfade、本模块与
    ``minimalist_background`` 的 xfade 原先三份同构的手写实现
    （16ms QTimer + ``elapsed()/DURATION`` lerp）统一收敛到此：
    时长仍由各调用方的现有常量传入，触发点与 paint 消费方式不变。

    Args:
        parent: 动画父对象（调用方须再以实例属性持有引用）。
        duration_ms: 时长（毫秒），<=0 时钳制为 1。

    Returns:
        LinearProgressAnimation: 未启动的 0.0→1.0 线性动画；调用方自行
        连接 ``valueChanged``/``finished``，重复触发时 ``stop()+start()``。
    """
    anim = LinearProgressAnimation(parent)
    anim.setDuration(max(1, int(duration_ms)))
    return anim


def blur_pixmap(source: QPixmap, radius: float) -> QPixmap:
    """对 pixmap 做高斯模糊（模糊烘焙进缓存，绘制期零成本）。

    纯 CPU 预烘焙：按半径把源图下采样为缩略图再平滑放大回原尺寸，
    两次缩放走 C++ 光栅路径（无离屏特效管线）。半径越大缩略图越小、
    模糊越重，强度随半径单调变化。

    Args:
        source: 源 pixmap（非 null）。
        radius: 模糊半径 px；<= 0 时原样返回。

    Returns:
        QPixmap: 同尺寸的模糊结果；渲染失败时回退原图。
    """
    if source.isNull() or radius <= 0:
        return source
    try:
        w, h = source.width(), source.height()
        if w <= 0 or h <= 0:
            return source
        # 半径越大中间图越小：r=200 时约 1/17，r=10 时约 1/2。
        scale = 12.0 / (12.0 + float(radius))
        thumb_w = max(1, int(w * scale))
        thumb_h = max(1, int(h * scale))
        thumb = source.scaled(
            thumb_w, thumb_h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation
        )
        if thumb.isNull():
            return source
        result = thumb.scaled(w, h, Qt.IgnoreAspectRatio, Qt.SmoothTransformation)
        return result if not result.isNull() else source
    except Exception:
        return source


# ---------------------------------------------------------------------------
# 纯函数：cover 等比覆盖几何
# ---------------------------------------------------------------------------

def compute_cover_geometry(img_w: int, img_h: int, win_w: int, win_h: int) -> Tuple[int, int, int, int]:
    """计算图片以 cover 方式铺满窗口的目标矩形 (x, y, w, h)。

    cover 等比覆盖算法：scale = max(win_w / img_w, win_h / img_h)，即完全
    覆盖窗口的最小等比缩放（严禁拉伸）。尺寸向上取整（ceil）保证舍入后
    仍完全覆盖、无 1px 空隙；负偏移表示溢出，由窗口边界自然裁切。

    几何与窗口屏幕位置完全无关——这是与 Mica 按屏幕位置裁切的核心差异：
    图像固定于窗口客户区，窗口移动不会改变绘制结果。对方形图像而言，
    本算法等价于「缩放后图像最短边 = 窗口最长边」。

    Args:
        img_w: 源图像宽度（像素）。
        img_h: 源图像高度（像素）。
        win_w: 窗口客户区宽度（像素）。
        win_h: 窗口客户区高度（像素）。

    Returns:
        Tuple[int, int, int, int]: 目标矩形 (x, y, w, h)。任一输入 <= 0 时
        返回 (0, 0, max(0, win_w), max(0, win_h)) 作为守卫兜底。
    """
    if img_w <= 0 or img_h <= 0 or win_w <= 0 or win_h <= 0:
        return (0, 0, max(0, win_w), max(0, win_h))

    scale = max(win_w / img_w, win_h / img_h)
    w = math.ceil(img_w * scale)
    h = math.ceil(img_h * scale)
    x = (win_w - w) // 2
    y = (win_h - h) // 2
    return (x, y, w, h)


# ---------------------------------------------------------------------------
# 背景组件
# ---------------------------------------------------------------------------

class CustomImageBackgroundWidget(QWidget):
    """自定义图片背景层。

    以 cover 等比覆盖方式将一张图片绘制为窗口背景。作为独立背景层控件
    使用：鼠标事件穿透（不干扰窗口边缘拖拽缩放）、始终铺满绘制。
    图片按不透明度与主题兜底色合成（默认 80%），模糊半径烘焙进平滑缓存。
    交互期（窗口拖拽/缩放期间）走快速缩放路径保证流畅；交互停止
    SETTLE_INTERVAL_MS 毫秒后重建平滑缩放缓存。

    与 Mica 的关键差异：图像固定于窗口客户区，与窗口屏幕位置无关
    （handle_window_move 为空操作）；无图时以主题纯色兜底。
    """

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        """初始化背景层。

        Args:
            parent: 父控件（通常为主窗口的内容层容器）。
        """
        super().__init__(parent)

        self._image_path: str = ""
        self._source_pixmap: Optional[QPixmap] = None
        # settle 之后按当前窗口尺寸平滑缩放的缓存（交互期清空）。
        self._cached_pixmap: Optional[QPixmap] = None
        # 缓存构建时的模糊半径：变更即失配重建（模糊烘焙进缓存）。
        self._cached_blur: float = -1.0
        self._interacting: bool = False
        # 自定义图像可调参数（设置页滑动条驱动）。
        self._blur_radius: float = IMAGE_BLUR_DEFAULT
        self._opacity: float = IMAGE_OPACITY_DEFAULT

        self._settle_timer = QTimer(self)
        self._settle_timer.setSingleShot(True)
        self._settle_timer.setInterval(SETTLE_INTERVAL_MS)
        self._settle_timer.timeout.connect(self._on_settle)

        # 主题交叉过渡状态（仿 MicaMaterial._start_xfade 材质内淡入）：
        # _pending_backdrop 由切换前抓拍暂存，sync_theme 时转为正式底图；
        # paint 期旧底图铺底 + 新帧按进度淡入，旧像素在重绘间隙始终可见。
        self._pending_backdrop: Optional[QPixmap] = None
        self._xfade_backdrop: Optional[QPixmap] = None
        self._xfade_active: bool = False
        self._xfade_t: float = 1.0
        self._xfade_anim = create_linear_progress_animation(self, XFADE_DURATION_MS)
        self._xfade_anim.valueChanged.connect(self._on_xfade_value)
        self._xfade_anim.finished.connect(self._on_xfade_finished)

        # 背景层鼠标穿透，避免干扰窗口边缘拖拽缩放。
        self.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        # 始终铺满不透明绘制。
        self.setAttribute(Qt.WA_OpaquePaintEvent, True)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def set_image(self, path: str) -> bool:
        """加载并设置背景图片。

        Args:
            path: 图片文件绝对路径。

        Returns:
            bool: 加载成功返回 True；路径为空、文件不存在或图片无法
            解码时记录 warning 日志、清空现有图像并返回 False。
        """
        if not path or not Path(path).exists():
            warning(f"背景图片路径无效或文件不存在: {path!r}")
            self._clear_image_state()
            return False

        img = QImage(path)
        if img.isNull() or img.width() <= 0 or img.height() <= 0:
            warning(f"背景图片无法解码或尺寸非法: {path!r}")
            self._clear_image_state()
            return False

        self._image_path = path
        self._source_pixmap = QPixmap.fromImage(img)
        self._cached_pixmap = None
        self._cached_blur = -1.0
        self.update()
        return True

    def clear_image(self) -> None:
        """清空背景图片，恢复主题纯色兜底绘制。"""
        self._clear_image_state()
        self.update()

    def has_image(self) -> bool:
        """判断当前是否持有有效背景图片。

        Returns:
            bool: 源 pixmap 存在且非 null 时返回 True。
        """
        return self._source_pixmap is not None and not self._source_pixmap.isNull()

    @property
    def image_path(self) -> str:
        """当前背景图片的源路径（未设置时为空字符串）。"""
        return self._image_path

    @property
    def blur_radius(self) -> float:
        """当前模糊半径 px（0 = 不模糊）。

        Returns:
            float: 模糊半径。
        """
        return self._blur_radius

    def set_blur_radius(self, radius: float) -> None:
        """设置图像模糊半径（烘焙进平滑缓存，绘制期零成本）。

        Args:
            radius: 模糊半径 px，钳制到 0~IMAGE_BLUR_MAX。
        """
        try:
            radius = float(radius)
        except (TypeError, ValueError):
            return
        radius = max(0.0, min(IMAGE_BLUR_MAX, radius))
        if radius == self._blur_radius:
            return
        self._blur_radius = radius
        self._cached_pixmap = None
        self.update()

    @property
    def opacity(self) -> float:
        """当前图像不透明度（0~1，1 = 完全不透明）。

        Returns:
            float: 不透明度。
        """
        return self._opacity

    def set_opacity(self, opacity: float) -> None:
        """设置图像不透明度（绘制期与主题兜底色合成）。

        Args:
            opacity: 不透明度 0~1，钳制越界值。
        """
        try:
            opacity = float(opacity)
        except (TypeError, ValueError):
            return
        opacity = max(0.0, min(1.0, opacity))
        if opacity == self._opacity:
            return
        self._opacity = opacity
        self.update()

    def handle_window_resize(self) -> None:
        """窗口尺寸变化入口（由 MainWindow 的 resizeEvent 转发）。

        进入交互态：清空平滑缓存、重启 settle 定时器并重绘，
        交互期间走快速缩放路径保证拖拽流畅。
        """
        self._interacting = True
        self._cached_pixmap = None
        self._settle_timer.start()  # 每次事件都重启
        self.update()

    def handle_window_move(self) -> None:
        """窗口移动入口（由 MainWindow 的 moveEvent 转发）。

        空操作（no-op）：图像固定于窗口客户区、不随窗口屏幕位置偏移或
        重新裁切——这是与 Mica 按屏幕位置裁切行为的关键差异。保留该
        接口使 MainWindow 可用与 Mica 相同的转发模式接入。
        """

    def sync_theme(self) -> None:
        """主题切换同步入口。

        兜底色在绘制期动态读取（见 _fallback_color），图片本身与主题
        无关。若切换前已抓拍（见 capture_pre_theme_state），以旧帧为底图
        启动 450ms 材质内交叉淡入（仿 MicaMaterial._start_xfade），旧像素
        在重绘间隙始终可见，不漏出 _root G1 兜底；无抓拍时仅触发重绘。
        """
        pending = self._pending_backdrop
        self._pending_backdrop = None
        if pending is not None and not pending.isNull():
            self._start_xfade(pending)
        self.update()

    def capture_pre_theme_state(self) -> None:
        """主题翻转前抓拍当前背景帧（由主窗口在 tm 切换前调用）。

        用 ``grab()`` 渲染当前屏上状态；过渡中连切时抓到的是当前混合态，
        新过渡从屏幕现状连续出发（同 Mica _capture_visual_state 连切语义）。
        未显示或抓拍失败时不暂存，sync_theme 退化为普通重绘。
        """
        if not self.isVisible():
            return
        try:
            snapshot = self.grab()
        except Exception:  # noqa: BLE001 - 抓拍失败不阻塞主题切换
            return
        if snapshot.isNull():
            return
        self._pending_backdrop = snapshot

    def refresh_background(self) -> None:
        """按当前路径重新加载背景图片（磁盘内容变化时使用）。"""
        if self._image_path:
            self.set_image(self._image_path)

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _clear_image_state(self) -> None:
        """清空路径与两级 pixmap 缓存（不触发重绘）。"""
        self._image_path = ""
        self._source_pixmap = None
        self._cached_pixmap = None
        self._cached_blur = -1.0

    def _fallback_color(self) -> QColor:
        """主题纯色兜底色（与 Mica 兜底一致，绘制期动态读取）。

        Returns:
            QColor: 当前主题表面色（``tm.surface``，即 G1），与简约层
                bottom（blend 0% = G1）同源。之前用纯黑/纯白，与 G1
                存在亮度差，主题切换重绘间隙会透出一帧纯白造成闪现。
        """
        return QColor(tm.surface)

    def _on_settle(self) -> None:
        """交互停止：退出交互态并清缓存，下次 paint 重建平滑缓存。"""
        self._interacting = False
        self._cached_pixmap = None
        self.update()

    # ------------------------------------------------------------------
    # 主题交叉过渡（仿 MicaMaterial._start_xfade 材质内淡入）
    # ------------------------------------------------------------------

    def _xfade_progress(self) -> float:
        """交叉过渡进度（0~1）；未激活时恒为 1.0（由动画逐帧写入 _xfade_t）。"""
        if not self._xfade_active:
            return 1.0
        return max(0.0, min(1.0, self._xfade_t))

    def _start_xfade(self, backdrop: QPixmap) -> None:
        """以旧背景帧为底图启动交叉过渡：新帧自进度 0 淡入（450ms）。"""
        self._xfade_backdrop = backdrop
        self._xfade_new_frame: QImage | None = None
        self._xfade_active = True
        self._xfade_t = 0.0
        self._xfade_anim.stop()
        self._xfade_anim.start()

    def _finish_xfade(self) -> None:
        """结束并清理交叉过渡：释放旧帧、新帧缓存并停机。"""
        self._xfade_active = False
        self._xfade_backdrop = None
        self._xfade_new_frame = None
        self._xfade_t = 1.0
        self._xfade_anim.stop()

    def _on_xfade_value(self, value: float) -> None:
        """动画帧回调：写入进度并触发重绘（paint 按进度混合新帧）。"""
        self._xfade_t = max(0.0, min(1.0, value))
        self.update()

    def _on_xfade_finished(self) -> None:
        """动画结束：清理旧帧（此后一帧按全进度呈现新帧）并重绘。"""
        self._finish_xfade()
        self.update()

    # ------------------------------------------------------------------
    # Qt 事件
    # ------------------------------------------------------------------

    def _render_current_frame(self) -> QImage | None:
        """离屏合成当前背景帧（兜底色 + 图片，不呈现到屏幕）。

        供主题交叉过渡使用：新帧先在离屏合成完整，再按进度整体淡入，
        避免直接在屏上 ``fillRect`` 兜底色盖住旧底图导致图像瞬间消失。

        Returns:
            QImage | None: 与控件同尺寸的当前帧；宽高非法时返回 None。
        """
        width = self.width()
        height = self.height()
        if width <= 0 or height <= 0:
            return None
        image = QImage(width, height, QImage.Format_RGB32)
        painter = QPainter(image)
        try:
            self._paint_current(painter)
        finally:
            painter.end()
        return image

    def paintEvent(self, event: QPaintEvent) -> None:
        """绘制背景：兜底色打底，图片按不透明度合成、按 cover 几何绘制。

        交叉过渡期（主题切换后 450ms 内）：旧底图铺底、新帧离屏合成后按
        进度整体淡入（仿 MicaMaterial._draw_layer：过渡期跳过屏上实色底，
        旧像素在重绘间隙始终可见，不漏出 _root G1 兜底，图像全程不断连）。
        稳态：交互期快速缩放（无模糊），非交互期平滑缓存整图 blit
        （模糊已烘焙进缓存）。

        Args:
            event: Qt 绘制事件。
        """
        painter = QPainter(self)
        try:
            backdrop = self._xfade_backdrop
            if (
                self._xfade_active
                and backdrop is not None
                and not backdrop.isNull()
            ):
                t = self._xfade_progress()
                if t >= 1.0:
                    self._finish_xfade()
                else:
                    painter.setOpacity(1.0)
                    painter.drawPixmap(self.rect(), backdrop)
                    # 整个过渡期间仅合成一次新帧并缓存，尺寸变化时再重算，
                    # 避免 120/240Hz 下每帧分配整窗 QImage 并重绘壁纸。
                    new_frame = getattr(self, "_xfade_new_frame", None)
                    if (
                        new_frame is None
                        or new_frame.isNull()
                        or new_frame.width() != self.width()
                        or new_frame.height() != self.height()
                    ):
                        new_frame = self._render_current_frame()
                        self._xfade_new_frame = new_frame
                    if new_frame is not None and not new_frame.isNull():
                        painter.setOpacity(max(0.0, min(1.0, t)))
                        painter.drawImage(0, 0, new_frame)
                        painter.setOpacity(1.0)
                    else:
                        self._paint_current(
                            painter, extra_opacity=max(0.0, min(1.0, t))
                        )
                    return
            self._paint_current(painter)
        finally:
            painter.end()

    def _paint_current(
        self, painter: QPainter, extra_opacity: float = 1.0
    ) -> None:
        """绘制当前背景帧：先铺主题兜底色，再按不透明度合成图片。

        Args:
            painter: 调用方创建的画笔。
            extra_opacity: 额外透明度乘子（交叉过渡进度，稳态为 1.0）。
        """
        painter.setOpacity(1.0)
        painter.fillRect(self.rect(), self._fallback_color())
        if not self.has_image():
            return

        assert self._source_pixmap is not None  # has_image 已保证
        x, y, w, h = compute_cover_geometry(
            self._source_pixmap.width(),
            self._source_pixmap.height(),
            self.width(),
            self.height(),
        )
        opacity = max(0.0, min(1.0, extra_opacity)) * self._opacity
        painter.setOpacity(opacity)

        if self._interacting:
            # 快速缩放路径：一次 blit，保证拖拽流畅（跳过模糊）。
            painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
            painter.drawPixmap(QRect(x, y, w, h), self._source_pixmap)
            painter.setOpacity(1.0)
            return

        # 平滑路径：缓存缺失、尺寸不匹配或模糊半径变化时重建
        # （模糊烘焙进缓存，绘制期零成本）。
        # w/h 本身保持原图比例（cover 等比），因此 IgnoreAspectRatio
        # 等效等比缩放。
        if (
            self._cached_pixmap is None
            or self._cached_pixmap.isNull()
            or self._cached_pixmap.size() != QSize(w, h)
            or self._cached_blur != self._blur_radius
        ):
            scaled = self._source_pixmap.scaled(
                QSize(w, h), Qt.IgnoreAspectRatio, Qt.SmoothTransformation
            )
            if self._blur_radius > 0:
                scaled = blur_pixmap(scaled, self._blur_radius)
            self._cached_pixmap = scaled
            self._cached_blur = self._blur_radius
        painter.setRenderHint(QPainter.SmoothPixmapTransform, False)
        painter.drawPixmap(x, y, self._cached_pixmap)
        painter.setOpacity(1.0)

    def resizeEvent(self, event: QResizeEvent) -> None:
        """自身尺寸变化（布局驱动）同样走交互路径重建缓存。

        Args:
            event: Qt 尺寸事件。
        """
        super().resizeEvent(event)
        self.handle_window_resize()


# ---------------------------------------------------------------------------
# 图片导入（持久化）
# ---------------------------------------------------------------------------

def import_custom_background_image(src_path: str) -> Optional[str]:
    """将外部图片导入为自定义背景（复制到持久化目录，固定单槽位）。

    校验通过后将源文件以 ``custom_background.<ext>`` 为名覆盖复制到
    ``<data>/assets/backgrounds/`` 下——同一时刻仅保留一张背景图。

    Args:
        src_path: 源图片文件路径。

    Returns:
        Optional[str]: 导入成功返回目标文件绝对路径；路径不存在、扩展名
        不在白名单或图片无法解码时记录 warning 日志并返回 None
        （不复制、不抛异常）。
    """
    if not src_path or not Path(src_path).exists():
        warning(f"背景图片导入失败：路径无效或文件不存在: {src_path!r}")
        return None

    ext = os.path.splitext(src_path)[1].lower()
    if ext not in BACKGROUND_IMAGE_EXTENSIONS:
        warning(f"背景图片导入失败：不支持的扩展名 {ext!r}（白名单: {sorted(BACKGROUND_IMAGE_EXTENSIONS)}）")
        return None

    img = QImage(src_path)
    if img.isNull() or img.width() <= 0 or img.height() <= 0:
        warning(f"背景图片导入失败：文件无法解码为有效图片: {src_path!r}")
        return None

    dest_dir = str(backgrounds_dir())
    os.makedirs(dest_dir, exist_ok=True)
    dest = os.path.join(dest_dir, BACKGROUND_FILENAME_PREFIX + ext)
    try:
        shutil.copy2(src_path, dest)
    except OSError as exc:
        warning(f"背景图片导入失败：复制文件时出错: {exc}")
        return None
    return dest
