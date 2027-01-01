"""
文件信息预览面板 — 新界面统一预览器下方信息区（ui/layout/preview/file_info_panel.py）

排版（单控件自绘文本流，从零实现）：
- 内容区不再创建任何条目卡片 / 行容器 / 图标徽章等子控件，全部信息由
  一个自绘控件以 QPainter 文本流逐行绘制（无可视定位框、无可视分隔线）。
- 顶部：文件名（大字号，超长省略，悬停提示全名）与其下方路径（单行显示，
  超长中间省略，悬停提示/单击复制仍为全文）；
  字段区：标签列定宽左对齐 + 值列自动换行。
- 基础信息下方是居中的胶囊按钮（展开/收起箭头 + 文案）作为内联折叠触发
  器：展开后在原位置向下平滑展示「详细信息」与「哈希值」两个区块，收起
  时反向播放动画。展开/收起不主动滚到底部，尽量保持当前可视位置。
- 哈希区默认只显示 Style 次选按钮「计算哈希值」，**绝不随折叠展开自动
  计算**；用户点击后才在后台线程分块流式计算，同一位置切换为进度条，
  计算完成后才显示「哈希值」标题与 MD5 / SHA1 / SHA256 三行结果。
- 展开内容（含 EXIF 常用子集与「展开全部 N 条标签」命中链接）作为画布
  区块追加。
- 单击某字段值 = 复制该值；右键单击信息区 = 复制全部信息。两者都在底部
  浮现「✓ 已复制 / ✓ 已复制全部信息」短暂提示（无右键菜单），
  提示以淡入淡出过渡显隐（受 ``appearance.animations.copy_toast`` 开关门控）。
- 哈希计算中该位置显示 Style 进度条，完成后才渲染最终结果。
- 全部耗时采集在工作线程执行；切换文件/清空后旧结果作废（令牌守卫）；
  哈希与详细信息（不含 EXIF）写入共享缓存 ``<data>/cache/file_info.json``。
"""

from __future__ import annotations

import os
import subprocess  # noqa: F401 -- 模块级引用仅作测试补丁锚点：tests/.../test_file_info_panel.py 以 patch.object(fip_module.subprocess, "Popen") 打桩；生产代码在 _open_in_explorer 内函数级局部导入。
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

# 短路径导入（components.* / theme.*）的 sys.path 由 sopeek.ui 包统一注入，
# 见 sopeek/ui/__init__.py；此处不再按目录层级手工计算。
import sopeek.ui  # noqa: F401  (副作用：把 sopeek/ui 加入 sys.path)

from sopeek.utils.app_logger import debug
from components.icon_utils import render_icon, svg_tinted_pixmap
from components.styled_button import StyledButton
from components.styled_progress import StyledProgress
from components.styled_scroll_area import StyledScrollArea, StyledScrollBar
from PySide6.QtCore import (
    QEasingCurve,
    QEvent,
    QObject,
    QPoint,
    QPropertyAnimation,
    QRect,
    QRunnable,
    QSize,
    Qt,
    QTimer,
    QVariantAnimation,
    Signal,
)
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontMetrics,
    QMouseEvent,
    QPainter,
    QPen,
)
from PySide6.QtCore import QRectF
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)
from sopeek.core import pools as thread_pools
from theme import tm

from sopeek.core.native import api as _native_api
from sopeek.services import file_info_service as fis
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.animation_settings import is_animation_enabled

# 注：耗时采集走 QThreadPool 全局池（QRunnable 用完即弃）；面板持有在途
# 任务引用（``self._tasks``）防 GC，切文件时协作式取消 + 令牌守卫，无
# 模块级保活集合、无 quit()/wait()/deleteLater()。


def _rgba(color: QColor) -> str:
    return f"rgba({color.red()},{color.green()},{color.blue()},{color.alpha() / 255:.2f})"


def _mix_color(start: QColor, end: QColor, t: float) -> QColor:
    """在两个颜色间线性插值（含 alpha），用于胶囊按钮的状态过渡。"""
    ratio = max(0.0, min(1.0, float(t)))
    return QColor(
        int(round(start.red() + (end.red() - start.red()) * ratio)),
        int(round(start.green() + (end.green() - start.green()) * ratio)),
        int(round(start.blue() + (end.blue() - start.blue()) * ratio)),
        int(round(start.alpha() + (end.alpha() - start.alpha()) * ratio)),
    )


def _fold_text_color() -> QColor:
    """折叠入口/次要提示文字色（浅色=text 60% 语义次要文字，深色=mid 80% 历史口径）。"""
    if tm.is_dark_theme():
        return QColor(tm.alpha_of(tm.mid, 80))
    return QColor(tm.text_secondary)


class _WorkSignals(QObject):
    """后台采集完成信号中转（任务持有，跨线程队列投递到 UI 线程）。"""

    done = Signal(object)
    progress = Signal(int)


class _WorkTask(QRunnable):
    """通用后台采集池任务基类（子类实现 run；取消经协作式标记）。"""

    def __init__(self) -> None:
        super().__init__()
        self.setAutoDelete(True)
        self._signals = _WorkSignals()
        self._cancelled = False

    @property
    def done(self):
        """采集完成信号（经中转对象）。"""
        return self._signals.done

    @property
    def progress(self):
        """哈希进度信号 ``(percent)``（经中转对象）。"""
        return self._signals.progress

    def request_cancel(self) -> None:
        """请求取消（协作式标记；run 内检查）。"""
        self._cancelled = True

    def start(self) -> None:
        """投递到全局线程池执行（替代旧 QThread.start()）。"""
        thread_pools.pool("io").start(self)


class _DetailTask(_WorkTask):
    """详细信息采集任务：run 内计算并写缓存，结果经 done 回传。"""

    def __init__(
        self,
        path: str,
        cache_path: Optional[str],
        parent: Optional[QWidget] = None,
    ):
        # parent 参数仅为兼容旧构造签名保留；QRunnable 非 QObject，不参与父子。
        super().__init__()
        self._path = path
        self._cache_path = cache_path

    def run(self) -> None:
        data = fis.collect_detail_data(self._path)
        if not self._cancelled:
            try:
                fis.write_cached(self._path, details=data["rows"], cache_path=self._cache_path)
            except Exception:  # noqa: BLE001
                pass
        self.done.emit(data)


class _HashTask(_WorkTask):
    """哈希计算任务：单次读盘三哈希，progress 汇报进度。

    优先走 spk_core 流式哈希（native，Python 侧持 256KiB 块 I/O 循环，
    进度每 1MiB 等价 ``fis.compute_hashes``）；DLL 缺失/native 失败
    （返回 None）时回退 ``fis.compute_hashes``。缓存写回契约不变。
    """

    def __init__(
        self,
        path: str,
        cache_path: Optional[str],
        parent: Optional[QWidget] = None,
    ):
        # parent 参数仅为兼容旧构造签名保留；QRunnable 非 QObject，不参与父子。
        super().__init__()
        self._path = path
        self._cache_path = cache_path

    def run(self) -> None:
        def _report(percent: int) -> None:
            self.progress.emit(percent)

        stop_check = lambda: self._cancelled  # 模块既有风格：进度/取消回调为闭包
        values: Optional[Dict[str, str]] = None
        try:
            values = _native_api.hash_file_streaming(
                self._path, progress=_report, should_stop=stop_check
            )
        except Exception:  # noqa: BLE001
            values = None
        if values is None:
            # native 不可用/失败/文件缺失（OSError → None）→ 回退现有实现；
            # compute_hashes 对缺失文件返回 `-` 占位，契约不变。
            values = fis.compute_hashes(
                self._path,
                progress=_report,
                should_stop=stop_check,
            )
        if not self._cancelled:
            try:
                fis.write_cached(self._path, hashes=values, cache_path=self._cache_path)
            except Exception:  # noqa: BLE001
                pass
        self.done.emit(values)


class _MediaLightRowsTask(_WorkTask):
    """视频/音频媒体 light 行采集任务（复用 ``_DetailTask`` 模式）。

    视频分支在后台调用 ``fis._media_probe``（仍然走 ffprobe / 8s 超时 /
    128 项 LRU，契约保留）后经 ``fis._video_light_rows`` 成型；音频分支
    复用 ``fis._audio_light_rows``（mutagen 头读）。结果经 ``done`` 信号
    回主线程，由面板令牌守卫决定是否采纳。ffprobe 无结果时视频媒体行
    落入「画面信息 = 占位符」与现状一致，绝不阻塞 UI 线程。
    """

    def __init__(
        self,
        path: str,
        suffix: str,
        parent: Optional[QWidget] = None,
    ):
        # parent 参数仅为兼容既有任务构造签名保留；QRunnable 非 QObject，不参与父子。
        super().__init__()
        self._path = path
        self._suffix = suffix

    def run(self) -> None:
        rows: List[Tuple[str, str]] = []
        try:
            if fis.is_video_suffix(self._suffix):
                if not self._cancelled:
                    probe = fis._media_probe(self._path)
                if not self._cancelled:
                    rows = fis._video_light_rows(probe)
            elif fis.is_audio_suffix(self._suffix):
                if not self._cancelled:
                    rows = fis._audio_light_rows(self._path)
        except Exception:  # noqa: BLE001
            rows = []
        self.done.emit(rows)


class _InfoScrollArea(StyledScrollArea):
    """信息面板专用滚动区：不携带 QAbstractScrollArea 的最小高度暗示。

    默认 ``minimumSizeHint``（实测 200px 高）会把信息面板的最小高度顶到远超
    「文件名 + 路径 + 首行信息 + 折叠入口行」的需求；面板的最小高度由内容行数
    与折叠行推导（见 ``FileInfoPanel.minimum_content_height``），滚动区不参与
    撑高，超出行高的内容由滚动查看。
    """

    def minimumSizeHint(self) -> QSize:  # noqa: N802
        return QSize(0, 0)


class _CanvasItem:
    """一条排版产物：内容 + 几何。

    由排版（_relayout）一次性生成并存入 self._items；
    绘制、命中、tooltip、点击复制、右键菜单、Ctrl+定位只消费
    self._items —— 不存在第二套行索引/坐标，结构上杜绝
    「绘制内容与命中行错位 / 基础信息串进详细信息」。
    """

    __slots__ = (
        "kind", "rect", "height", "text_h", "text", "full_text", "label",
        "value", "mono", "label_col", "value_x", "value_width",
        "row_height", "action", "progress", "track_top", "highlight", "lines",
        "reveal", "pill_text", "pill_action", "pill_rect", "copyable",
    )

    def __init__(
        self,
        kind: str,
        rect: QRect,
        height: int,
        text_h: int = 0,
        *,
        text: str = "",
        full_text: str = "",
        label: str = "",
        value: str = "",
        mono: bool = False,
        label_col: int = 0,
        value_x: int = 0,
        value_width: int = 0,
        row_height: int = 0,
        action: str = "",
        progress: Optional[int] = None,
        track_top: int = 0,
        highlight: bool = False,
        lines: Optional[List[str]] = None,
        reveal: bool = False,
        pill_text: str = "",
        pill_action: str = "",
        pill_rect: Optional[QRect] = None,
        copyable: bool = True,
    ):
        self.kind = kind
        self.rect = rect
        self.height = height
        self.text_h = text_h
        self.text = text
        self.full_text = full_text
        self.label = label
        self.value = value
        self.mono = mono
        self.label_col = label_col
        self.value_x = value_x
        self.value_width = value_width
        self.row_height = row_height
        self.action = action
        self.progress = progress
        self.track_top = track_top
        self.highlight = highlight
        self.lines = lines or []
        #: 属于折叠面板展开内容（受折叠进度裁剪/淡入）。
        self.reveal = reveal
        self.pill_text = pill_text
        self.pill_action = pill_action
        self.pill_rect = pill_rect if pill_rect is not None else QRect()
        self.copyable = copyable

    @property
    def is_field(self) -> bool:
        """可点击复制/定位/提示的条目（属性行、文件名行、路径行）。"""
        return self.copyable and self.kind in ("grid", "title", "path")

    @property
    def content_h(self) -> int:
        """条目自身内容高度（不含其后的行距/区块间距）。

        ``grid`` / ``link`` 的 ``height`` 含行尾 ``LINE_SPACING``，排版收尾
        取用本值（见 ``_InfoCanvas._content_height``），避免末行之后多出
        一段把最小高度顶高的空白。
        """
        if self.kind in ("grid", "link"):
            return self.text_h
        return self.rect.height()


# ---------------------------------------------------------------------------
# 自绘画布：文件信息区的唯一内容控件
# ---------------------------------------------------------------------------

class _InfoCanvas(QWidget):
    """信息内容画布。

    排版只发生一次：_relayout() 把 _blocks() 的块解析为 _items
    （含内容与最终几何）。paintEvent 逐条消费 _items，不再自行重算
    块或坐标；所有交互也以 _items 的 rect 为唯一命中依据。
    """

    # 字号规格（行项目与内容字号统一为 12，以项目字号为基准）
    FONT_TITLE = QFont("Microsoft YaHei UI", 17, QFont.DemiBold)
    FONT_PATH = QFont("Microsoft YaHei UI", 12)
    FONT_LABEL = QFont("Microsoft YaHei UI", 12)
    FONT_VALUE = QFont("Microsoft YaHei UI", 12)
    FONT_HEADING = QFont("Microsoft YaHei UI", 13, QFont.DemiBold)
    FONT_MONO = QFont("Consolas", 12)
    FONT_LINK = QFont("Microsoft YaHei UI", 12)

    PAD_X = 16
    PAD_TOP = 12
    PAD_BOTTOM = 14  # 内容底部留白（仅内容超出一屏时计入，见 _content_height）
    LABEL_GAP = 14  # 标签列与值列间距
    LINE_SPACING = 4  # 行组内行距
    GROUP_SPACING = 12  # 区块间距

    def __init__(self, panel: "FileInfoPanel"):
        super().__init__(panel._scroll_area)
        self._panel = panel
        # 唯一排版产物：内容 + 几何（绘制/命中共用）
        self._items: List[_CanvasItem] = []
        self._hover_row: Optional[_CanvasItem] = None
        self._hover_link_action: Optional[str] = None
        # 胶囊按钮的 hover/按下过渡：0=常态，1=悬停，2=按下（连续插值）。
        self._pill_progress: Dict[str, float] = {}
        self._pill_targets: Dict[str, float] = {}
        self._pill_animations: Dict[str, QVariantAnimation] = {}
        self._pill_hover_action: Optional[str] = None
        self._pressed_pill_action: Optional[str] = None
        #: 键盘光标索引（指向 ``focusable_items()`` 列表，-1 = 未激活）
        self._focus_index: int = -1
        # 空面板不是焦点区：初始无文件时不可聚焦；set_file() 会按内容切换为
        # StrongFocus（有文件） / NoFocus（空状态）。
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._dot_frame = 0
        self._dot_timer = QTimer(self)
        self._dot_timer.setInterval(260)
        self._dot_timer.timeout.connect(self._advance_dots)
        self._relayouting = False
        # 实时重排：不做 resize 合并节流，保证拖动分隔条时画布高度与滚动条即时跟随。
        self._last_width = 0
        self.setMouseTracking(True)
        self.setAttribute(Qt.WA_StyledBackground, False)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Preferred)
        # 哈希区的内嵌 Style 控件：空闲时只显示「计算哈希值」次选按钮，
        # 点击后在同一位置换成进度条；折叠过渡期间按需挂载透明度效果，
        # 静态展开/隐藏态保持原生绘制，避免与滚动区弹性回弹效果嵌套冲突。
        self._hash_button = StyledButton(
            "计算哈希值",
            variant="secondary",
            size="sm",
            parent=self,
        )
        self._hash_button.clicked.connect(self._on_hash_button_clicked)
        self._hash_button.hide()

        self._hash_progress = StyledProgress(
            value=0.0,
            size="sm",
            label_title="正在计算哈希值",
            label_value="0%",
            parent=self,
        )
        self._hash_progress.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True
        )
        self._hash_progress.hide()

    def _on_hash_button_clicked(self, checked: bool = False) -> None:
        """点击次选按钮：通知面板启动后台哈希计算。"""
        del checked
        self._panel._request_hashes()

    # ------------------------------------------------------------------
    # 公共（由面板驱动）
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """内容/主题/折叠状态变化后重排并重绘。"""
        self._relayout(self.width())
        self._last_width = self.width()
        self._sync_dot_timer()
        self.update()

    def reset_focus_index(self) -> None:
        """清空键盘光标（切换文件、重新聚焦画布或鼠标点击时调用）。

        不清空会让新文件的键盘浏览从**旧文件的索引**起算：旧文件有 20 行、
        新文件只有 5 行时，首次按 ``↑↓`` 会跳到越界位置或直接无反应。
        """
        if self._focus_index != -1:
            self._focus_index = -1
            self.update()

    def set_hash_progress(self, percent: int) -> None:
        value = max(0, min(100, int(percent)))
        self._panel._hash["percent"] = value
        self._hash_progress.value = value / 100.0
        self._hash_progress.set_label("正在计算哈希值", f"{value}%")
        self._relayout(self.width())
        self.update()

    @property
    def _row_blocks(self) -> List[_CanvasItem]:
        """兼容别名：仅属性行（grid）的排版记录（命中/复制用）。"""
        return [item for item in self._items if item.kind == "grid"]

    def minimum_visible_height(self) -> int:
        """最小高度口径下画布需完整可见的内容高度（= 首个信息行文本底边）。

        与 ``_build_items`` 的几何同源：字段行高度取 ``_measure_block`` 的
        实测值——``QFontMetrics.height()`` 估算在部分字体/DPI 下偏小 1~2px，
        曾导致最小高度下视口比画布矮几像素、出现「无需滚动」的假滚动条。

        无文件 / 无信息行时回退字体度量估算（文件名 + 路径 + 一行信息），
        供主窗口推导窗口下限使用（空状态不参与滚动区排版）。

        Returns:
            int: 最小高度下应完整可见的内容高度（px）。
        """
        cut = self._first_row_bottom(self._items)
        if cut is not None:
            return cut
        fm_title = QFontMetrics(self.FONT_TITLE)
        fm_path = QFontMetrics(self.FONT_PATH)
        fm_label = QFontMetrics(self.FONT_LABEL)
        fm_value = QFontMetrics(self.FONT_VALUE)
        return (
            self.PAD_TOP
            + fm_title.height()
            + 3  # 文件名与路径间固定间隔（见 _blocks）
            + fm_path.height()
            + 12  # 路径与首行信息间固定间隔（见 _blocks）
            + max(fm_label.height(), fm_value.height())
        )

    # ------------------------------------------------------------------
    # 区块内容（纯描述；几何由 _build_items 一次性展开）
    # ------------------------------------------------------------------

    def _blocks(self, content_width: int) -> List[dict]:
        """按当前状态生成绘制区块（仅内容与排版描述，不含几何）。"""
        panel = self._panel
        if panel._file_info is None:
            return []
        blocks: List[dict] = []

        # ── 顶部：文件名 + 路径 ────────────────────────────────────
        name = str(panel._summary.get("name") or "")
        path = str(panel._summary.get("path") or "")
        fm_title = QFontMetrics(self.FONT_TITLE)
        elided_name = fm_title.elidedText(name, Qt.ElideRight, content_width)
        blocks.append({"kind": "title", "text": elided_name, "full_text": name})
        blocks.append({"kind": "gap", "height": int(3 * 1.0)})
        blocks.append({"kind": "path", "text": path, "full_text": path})
        blocks.append({"kind": "gap", "height": int(12 * 1.0)})

        # ── 属性行（基础字段 + 类型字段）────────────────────────────
        self._append_grid_blocks(blocks, panel._rows, content_width, mono=False)
        blocks.append({"kind": "gap", "height": int(4 * 1.0)})

        # ── 内联折叠面板（居中胶囊按钮）────────────────────────────────
        self._append_fold_header(blocks)
        # 收起动画期间（_expanded=False 但进度仍 > 0）继续保留展开区块，
        # 由高度裁剪 + 透明度随进度一起淡出，避免内容突然消失。
        if panel._expanded or panel._fold_progress > 0.0:
            self._append_detail_blocks(blocks, content_width)
            self._append_hash_blocks(blocks, content_width)
        return blocks

    def _append_fold_header(self, blocks: List[dict]) -> None:
        """在基础信息下方追加居中的胶囊折叠触发器。"""
        blocks.append({
            "kind": "fold_header",
            "action": "toggle_fold",
        })

    def _append_detail_blocks(self, blocks: List[dict], content_width: int) -> None:
        """追加「详细信息」区块（仅对支持详情采集的类型显示）。"""
        panel = self._panel
        if not panel._detail_supported:
            return
        self._append_section_blocks(blocks, "详细信息")
        status = panel._detail.get("status", "idle")
        if status in ("idle", "loading"):
            blocks.append({"kind": "busy", "text": "正在分析文件详细信息"})
            return
        detail_rows: List[Tuple[str, str]] = []
        if status == "done":
            detail_rows = [tuple(r) for r in panel._detail.get("rows") or []]
        self._append_grid_blocks(blocks, detail_rows, content_width, mono=False)
        exif_common = [tuple(r) for r in panel._detail.get("exif_common") or []]
        exif_more = [tuple(r) for r in panel._detail.get("exif_more") or []]
        if exif_common or exif_more:
            if not exif_common:
                self._append_grid_blocks(blocks, exif_more, content_width, mono=False)
            elif panel._detail.get("exif_expanded"):
                self._append_grid_blocks(
                    blocks, exif_common + exif_more, content_width, mono=False
                )
            else:
                self._append_grid_blocks(blocks, exif_common, content_width, mono=False)
                if exif_more:
                    blocks.append({
                        "kind": "link",
                        "text": f"展开全部 {len(exif_more)} 条标签",
                        "action": "expand_exif",
                    })
        elif status == "done" and not detail_rows:
            blocks.append({
                "kind": "note", "text": "该文件没有可提取的详细信息",
            })

    def _append_hash_blocks(self, blocks: List[dict], content_width: int) -> None:
        """追加哈希区：未计算/计算中只放 Style 控件，完成后才显示标题与三行结果。"""
        panel = self._panel
        status = panel._hash.get("status", "idle")
        if status == "idle":
            blocks.append({"kind": "gap", "height": int(10 * 1.0)})
            blocks.append({"kind": "hash_button"})
            return
        if status == "loading":
            blocks.append({"kind": "gap", "height": int(10 * 1.0)})
            blocks.append({"kind": "hash_progress"})
            return
        self._append_section_blocks(blocks, "哈希值")
        values = panel._hash.get("values") or {}
        hash_rows = [
            (label, values.get(label, fis.UNAVAILABLE))
            for label in FileInfoPanel._HASH_LABELS
        ]
        self._append_grid_blocks(blocks, hash_rows, content_width, mono=True)

    def _append_section_blocks(
        self,
        blocks: List[dict],
        title: str,
        *,
        pill_text: str = "",
        pill_action: str = "",
    ) -> None:
        blocks.append({"kind": "gap", "height": int(10 * 1.0)})
        heading = {"kind": "heading", "text": title}
        if pill_text:
            heading["pill_text"] = pill_text
            heading["pill_action"] = pill_action
        blocks.append(heading)
        blocks.append({"kind": "gap", "height": int(2 * 1.0)})

    def _append_grid_blocks(
        self,
        blocks: List[dict],
        rows: List[Tuple[str, str]],
        content_width: int,
        mono: bool,
        *,
        copyable: bool = True,
    ) -> None:
        if not rows:
            return
        fm_label = QFontMetrics(self.FONT_LABEL)
        fm_value = QFontMetrics(self.FONT_MONO if mono else self.FONT_VALUE)
        label_col = max(
            (fm_label.horizontalAdvance(str(label)) for label, _ in rows), default=0
        )
        label_col = min(label_col, max(0, content_width - 60))
        value_width = max(60, content_width - label_col - self.LABEL_GAP)

        for label, value in rows:
            value_height = self._measure_block(
                fm_value, str(value), value_width
            )
            row_height = max(fm_label.height(), value_height)
            block: dict = {
                "kind": "grid",
                "label": str(label),
                "value": str(value),
                "mono": mono,
                "label_col": label_col,
                "value_width": value_width,
                "row_height": row_height,
                "copyable": copyable,
            }
            blocks.append(block)

    @staticmethod
    def _measure_block(fm: QFontMetrics, text: str, width: int) -> int:
        if not text:
            return fm.height()
        rect = fm.boundingRect(
            0, 0, max(1, width), 0x7FFFFFFF,
            Qt.TextWordWrap | Qt.AlignLeft, text,
        )
        return max(fm.height(), rect.height())

    # ------------------------------------------------------------------
    # 排版：唯一生成 items（内容 + 几何）
    # ------------------------------------------------------------------

    def _make_item(
        self, kind: str, block: dict, content_width: int, width: int, y: int
    ) -> _CanvasItem:
        """把单个块解析为含最终几何的条目（高度含块后的间距）。

        高度规则与既有视觉完全一致：字段行/标题/路径按文本高度，
        heading/note/busy 追加 4px、busy 进度再占 9px、link 追加行距。
        """
        pad4 = int(4 * 1.0)
        if kind == "grid":
            row_height = int(block["row_height"])
            value_x = self.PAD_X + int(block["label_col"]) + self.LABEL_GAP
            value_width = int(block["value_width"])
            return _CanvasItem(
                kind="grid",
                rect=QRect(0, y, width, row_height),
                height=row_height + self.LINE_SPACING,
                text_h=row_height,
                label=block["label"],
                value=block["value"],
                mono=bool(block["mono"]),
                label_col=int(block["label_col"]),
                value_x=value_x,
                value_width=value_width,
                row_height=row_height,
                highlight=True,
                copyable=bool(block.get("copyable", True)),
            )
        if kind == "title":
            fm = QFontMetrics(self.FONT_TITLE)
            h = self._measure_block(fm, block["text"], content_width)
            return _CanvasItem(
                kind="title",
                rect=QRect(0, y, width, h),
                height=h,
                text_h=h,
                text=block["text"],
                full_text=str(block.get("full_text") or block["text"]),
                label="文件名",
                value=str(block.get("full_text") or block["text"]),
            )
        if kind == "path":
            # 文件地址：单行显示，超长中间省略（悬停 tooltip / 单击复制仍为全文）
            fm = QFontMetrics(self.FONT_PATH)
            full_path = str(block.get("full_text") or block["text"])
            elided = fm.elidedText(full_path, Qt.ElideMiddle, max(8, content_width))
            h = fm.height()
            return _CanvasItem(
                kind="path",
                rect=QRect(0, y, width, h),
                height=h,
                text_h=h,
                text=elided,
                full_text=full_path,
                label="文件路径",
                value=full_path,
                lines=[elided],
            )
        if kind == "heading":
            text = str(block["text"])
            fm = QFontMetrics(self.FONT_HEADING)
            h = self._measure_block(fm, text, content_width)
            pill_text = str(block.get("pill_text") or "")
            pill_action = str(block.get("pill_action") or "")
            text_h = h
            pill_rect = QRect()
            if pill_text:
                fm_pill = QFontMetrics(self.FONT_LINK)
                pill_h = 24
                text_h = max(h, pill_h)
                heading_w = fm.horizontalAdvance(text)
                available = max(1, content_width - heading_w - 8)
                pill_w = max(
                    1, min(available, fm_pill.horizontalAdvance(pill_text) + 24)
                )
                pill_x = min(
                    self.PAD_X + heading_w + 8,
                    self.PAD_X + content_width - pill_w,
                )
                pill_rect = QRect(
                    max(self.PAD_X, pill_x),
                    y + max(0, (text_h - pill_h) // 2),
                    pill_w,
                    pill_h,
                )
            return _CanvasItem(
                kind="heading",
                rect=QRect(0, y, width, text_h + pad4),
                height=text_h + pad4,
                text_h=text_h,
                text=text,
                pill_text=pill_text,
                pill_action=pill_action,
                pill_rect=pill_rect,
                copyable=False,
            )
        if kind == "note":
            fm = QFontMetrics(self.FONT_VALUE)
            h = self._measure_block(fm, block["text"], content_width)
            return _CanvasItem(
                kind="note",
                rect=QRect(0, y, width, h + pad4),
                height=h + pad4,
                text_h=h,
                text=block["text"],
            )
        if kind == "busy":
            fm = QFontMetrics(self.FONT_VALUE)
            text = block.get("text", "")
            h = self._measure_block(fm, text, content_width)
            extra = pad4
            track_top = 0
            if "progress" in block:
                track_top = y + h + pad4
                extra += 3 + 6
            return _CanvasItem(
                kind="busy",
                rect=QRect(0, y, width, h + extra),
                height=h + extra,
                text_h=h,
                text=text,
                progress=block.get("progress"),
                track_top=track_top,
            )
        if kind == "link":
            fm = QFontMetrics(self.FONT_LINK)
            h = self._measure_block(fm, block["text"], content_width)
            return _CanvasItem(
                kind="link",
                rect=QRect(0, y, width, h + self.LINE_SPACING),
                height=h + self.LINE_SPACING,
                text_h=h,
                text=block["text"],
                action=str(block.get("action") or ""),
            )
        if kind == "fold_header":
            fm = QFontMetrics(self.FONT_LINK)
            text = (
                "收起更多信息" if self._panel._expanded else "展开更多信息"
            )
            icon_w = 14
            gap = 5
            pad_x = 12
            pill_h = 28
            pill_w = min(
                max(1, content_width),
                fm.horizontalAdvance(text) + icon_w + gap + pad_x * 2,
            )
            return _CanvasItem(
                kind="fold_header",
                rect=QRect((width - pill_w) // 2, y, pill_w, pill_h),
                height=30,
                text_h=pill_h,
                text=text,
                action=str(block.get("action") or "toggle_fold"),
                copyable=False,
            )
        if kind == "hash_button":
            # 真实子控件负责绘制与交互，画布只负责给它排版位置。
            button_h = max(1, self._hash_button.minimumHeight())
            button_w = min(
                max(1, content_width),
                max(
                    1,
                    self._hash_button.minimumWidth(),
                    self._hash_button.sizeHint().width(),
                ),
            )
            return _CanvasItem(
                kind="hash_button",
                rect=QRect(self.PAD_X, y, button_w, button_h),
                height=button_h + self.LINE_SPACING,
                text_h=button_h,
                copyable=False,
            )
        if kind == "hash_progress":
            progress_h = max(
                1,
                self._hash_progress.height(),
                self._hash_progress.sizeHint().height(),
            )
            return _CanvasItem(
                kind="hash_progress",
                rect=QRect(self.PAD_X, y, content_width, progress_h),
                height=progress_h + 6,
                text_h=progress_h,
                copyable=False,
            )
        raise AssertionError(f"未知块类型: {kind}")

    def _build_items(self, content_width: int, width: int) -> Tuple[List[_CanvasItem], int]:
        """按 _blocks() 顺序一次性生成全部条目，返回 (items, 末条目之后的 y)。"""
        items: List[_CanvasItem] = []
        y = self.PAD_TOP
        pending_gap = 0
        in_reveal = False
        for block in self._blocks(content_width):
            kind = block["kind"]
            if kind == "gap":
                pending_gap += int(block.get("height", 0))
                continue
            if pending_gap:
                y += pending_gap
                pending_gap = 0
            item = self._make_item(kind, block, content_width, width, y)
            item.reveal = in_reveal
            if kind == "fold_header":
                in_reveal = True
            items.append(item)
            y += item.height
        return items, y

    @staticmethod
    def _first_row_bottom(items: List[_CanvasItem]) -> Optional[int]:
        """首个信息行（grid）的文本底边；无信息行时返回 None。"""
        for item in items:
            if item.kind == "grid":
                return int(item.rect.top() + item.text_h)
        return None

    def _content_height(self, items: List[_CanvasItem], end_y: int = 0) -> int:
        """画布内容总高：末条目内容底边（不含其后的行距）。

        底留白（``PAD_BOTTOM``）只在内容超出「首个信息行底边」时计入：最小
        高度（``minimum_visible_height``）下视口恰好等于首行底边，仅一行信息
        的文件（如文件夹）因此与视口等高、不出现「无需滚动」的假滚动条；
        内容更多的文件保留底留白，滚动到底部时末行不贴边。
        """
        if not items:
            return max(0, int(end_y))
        content_bottom = items[-1].rect.top() + items[-1].content_h
        cut = self._first_row_bottom(items)
        if cut is not None and content_bottom > cut:
            content_bottom += self.PAD_BOTTOM
        return max(0, content_bottom)

    def _has_viewport_graphics_effect(self) -> bool:
        """滚动区视口当前是否挂载了 QGraphicsEffect（如边界弹性回弹）。"""
        try:
            viewport = self._panel._scroll_area.viewport()
            return viewport is not None and viewport.graphicsEffect() is not None
        except RuntimeError:
            return False

    def _apply_control_opacity(self, widget: QWidget, opacity: float) -> None:
        """按需管理子控件透明度效果，避免常驻 QGraphicsEffect。

        Qt 的 QGraphicsEffect 不支持父子嵌套：当滚动区视口在边界弹性动画
        期间挂载 ``_ContentOverscrollEffect`` 时，仍挂着
        ``QGraphicsOpacityEffect`` 的子控件会被 ``sourcePixmap()`` 跳过绘制
        而整块消失；同时在 ``QScrollArea`` 滚动期间常驻效果也会引发局部重绘
        异常。因此仅在折叠过渡中间帧（``0 < opacity < 1`` 且视口无效果）
        临时挂载，完全可见或隐藏时立即卸载，恢复原生绘制。
        """
        clamped = max(0.0, min(1.0, float(opacity)))
        need_effect = (
            0.0 < clamped < 0.999
            and not self._has_viewport_graphics_effect()
        )
        if not need_effect:
            if widget.graphicsEffect() is not None:
                widget.setGraphicsEffect(None)
            return
        effect = widget.graphicsEffect()
        if not isinstance(effect, QGraphicsOpacityEffect):
            effect = QGraphicsOpacityEffect(widget)
            widget.setGraphicsEffect(effect)
        effect.setOpacity(clamped)

    def _sync_hash_controls(self) -> None:
        """按当前条目同步哈希区 Style 控件的位置、显隐与折叠淡入透明度。"""
        panel = self._panel
        progress = max(0.0, min(1.0, float(panel._fold_progress)))
        button_item = next(
            (item for item in self._items if item.kind == "hash_button"), None
        )
        progress_item = next(
            (item for item in self._items if item.kind == "hash_progress"), None
        )
        if progress_item is not None and panel._file_info is not None:
            percent = max(0, min(100, int(panel._hash.get("percent", 0) or 0)))
            self._hash_progress.value = percent / 100.0
            self._hash_progress.set_label("正在计算哈希值", f"{percent}%")
        for widget, item in (
            (self._hash_button, button_item),
            (self._hash_progress, progress_item),
        ):
            if item is None or panel._file_info is None:
                self._apply_control_opacity(widget, 0.0)
                widget.hide()
                continue
            opacity = progress if item.reveal else 1.0
            widget.setGeometry(item.rect)
            self._apply_control_opacity(widget, opacity)
            widget.setVisible(opacity > 0.0)
            if opacity > 0.0:
                widget.raise_()

    def _relayout(self, width: int) -> None:
        if self._relayouting:
            return
        self._relayouting = True
        try:
            panel = self._panel
            if width <= 0:
                width = 640
            content_width = max(60, width - 2 * self.PAD_X)

            self._items = []
            self._hover_row = None
            self._hover_link_action = None
            if panel._file_info is None:
                self._clear_pill_states()
                self._sync_hash_controls()
                self._clamp_focus_index()
                # 空状态：不钉画布高度，清除高度约束交给 widgetResizable 的
                # 滚动区把画布撑满视口——画布随视口 resize 同步刷新，不存在
                # 「固定高度→收不到 resizeEvent→滞留旧高度」的滞后：缩小视口
                # 时不再出现假溢出滚动条，放大时提示文案始终以 self.rect()
                # 垂直居中（paintEvent 口径），无需滚动即可看到。
                if self.minimumHeight() != 0 or self.maximumHeight() != 16777215:
                    self.setMinimumHeight(0)
                    self.setMaximumHeight(16777215)
                return

            items, end_y = self._build_items(content_width, width)
            self._items = items
            self._sync_hash_controls()
            self._clamp_focus_index()
            self._prune_pill_states()
            full_height = self._content_height(items, end_y)
            base_items = [item for item in items if not item.reveal]
            base_height = (
                self._content_height(base_items, end_y) if base_items else full_height
            )
            progress = max(0.0, min(1.0, float(panel._fold_progress)))
            total = base_height + int(round((full_height - base_height) * progress))
            if self.height() != total:
                self.setFixedHeight(total)
        finally:
            self._relayouting = False

    def _clamp_focus_index(self) -> None:
        """焦点条目变化（展开/收起、哈希状态切换）后校正索引。"""
        count = len(self.focusable_items())
        if count == 0:
            self._focus_index = -1
        elif self._focus_index >= count:
            self._focus_index = count - 1

    # ------------------------------------------------------------------
    # 一致性自检（结构性保证：供测试/调试调用）
    # ------------------------------------------------------------------

    def _verify_items(self) -> bool:
        """校验 items 几何不重叠且单调递增（排版只经 _build_items 一条路径）。

        相邻文本区不得重叠：下一项 top 必须 >= 上一项 top + 上一项 text_h；
        全部条目 top 单调递增、rect 尺寸有效。失败时在 _geom_last_fail 记录
        (index, 上一项top+text_h, 实际top) 供诊断。
        """
        self._geom_last_fail: Optional[tuple] = None
        prev_top = self.PAD_TOP
        prev_bottom = 0
        for index, item in enumerate(self._items):
            if item.rect.top() < prev_top or item.rect.top() < prev_bottom:
                self._geom_last_fail = (index, prev_bottom, item.rect.top())
                return False
            if item.rect.width() <= 0 or item.height <= 0 or item.text_h <= 0:
                self._geom_last_fail = (index, "rect", (item.rect.width(), item.height, item.text_h))
                return False
            if item.kind == "grid" and not (item.label and item.value is not None):
                self._geom_last_fail = (index, "content", item.label)
                return False
            prev_top = item.rect.top()
            prev_bottom = item.rect.top() + item.text_h
        return True


    # ------------------------------------------------------------------
    # 绘制（只消费 _items，不再自行计算块/坐标）
    # ------------------------------------------------------------------

    def paintEvent(self, event) -> None:  # noqa: N802
        del event
        painter = QPainter(self)
        if not painter.isActive():
            return
        painter.setRenderHint(QPainter.TextAntialiasing)
        painter.setRenderHint(QPainter.Antialiasing)

        panel = self._panel
        if panel._file_info is None:
            hint_font = QFont("Microsoft YaHei UI")
            hint_font.setPixelSize(14)
            painter.setFont(hint_font)
            painter.setPen(tm.text_hint)
            painter.drawText(self.rect(), Qt.AlignCenter, "选择文件以预览详细信息")
            painter.end()
            return

        reveal_alpha = max(0.0, min(1.0, float(panel._fold_progress)))
        for item in self._items:
            painter.setOpacity(reveal_alpha if item.reveal else 1.0)
            kind = item.kind
            top = item.rect.top()
            if kind == "title":
                painter.setFont(self.FONT_TITLE)
                painter.setPen(tm.text)
                painter.drawText(
                    QRect(self.PAD_X, top, item.rect.width() - 2 * self.PAD_X, item.text_h),
                    Qt.AlignLeft | Qt.AlignTop, item.text,
                )
                continue

            if kind == "path":
                painter.setFont(self.FONT_PATH)
                painter.setPen(tm.text_secondary)
                line_y = top
                for line in item.lines:
                    painter.drawText(
                        QRect(self.PAD_X, line_y, item.rect.width() - 2 * self.PAD_X, QFontMetrics(self.FONT_PATH).height()),
                        Qt.AlignLeft | Qt.AlignTop, line,
                    )
                    line_y += QFontMetrics(self.FONT_PATH).lineSpacing()
                continue

            if kind == "heading":
                painter.setFont(self.FONT_HEADING)
                painter.setPen(tm.accent_text)
                painter.drawText(
                    QRect(self.PAD_X, top, item.rect.width() - 2 * self.PAD_X, item.text_h),
                    Qt.AlignLeft | Qt.AlignVCenter, item.text,
                )
                if item.pill_text:
                    self._paint_pill(
                        painter,
                        QRectF(item.pill_rect),
                        item.pill_text,
                        state=self._pill_progress.get(item.pill_action, 0.0),
                    )
                continue

            if kind == "note":
                painter.setFont(self.FONT_VALUE)
                painter.setPen(tm.text_hint)
                painter.drawText(
                    QRect(self.PAD_X, top, item.rect.width() - 2 * self.PAD_X, item.text_h),
                    Qt.AlignLeft | Qt.AlignTop, item.text,
                )
                continue

            if kind == "busy":
                painter.setFont(self.FONT_VALUE)
                painter.setPen(tm.text_secondary)
                text = item.text
                if item.progress is None:
                    text = f"{text}{'.' * self._dot_frame}"
                fm = QFontMetrics(self.FONT_VALUE)
                painter.drawText(
                    QRect(self.PAD_X, top, item.rect.width() - 2 * self.PAD_X, item.text_h),
                    Qt.AlignLeft | Qt.AlignTop, text,
                )
                if item.progress is not None and item.track_top > 0:
                    percent = max(0, min(100, int(item.progress)))
                    track = QRect(self.PAD_X, item.track_top,
                                  item.rect.width() - 2 * self.PAD_X, 3)
                    painter.setPen(Qt.NoPen)
                    painter.setBrush(tm.alpha_of(tm.mid, 20 if tm.is_dark_theme() else 14))
                    painter.drawRoundedRect(track, 1, 1)
                    fill_w = int(track.width() * percent / 100)
                    if fill_w > 0:
                        painter.setBrush(tm.accent)
                        painter.drawRoundedRect(
                            QRect(track.x(), track.y(), fill_w, track.height()), 1, 1,
                        )
                continue

            if kind in ("hash_button", "hash_progress"):
                # 由真实 StyledButton / StyledProgress 子控件绘制与交互。
                continue

            if kind == "link":
                hovered = self._hover_link_action == item.action
                painter.setFont(self.FONT_LINK)
                painter.setPen(
                    tm.accent_text if hovered else tm.text_secondary
                )
                fm = QFontMetrics(self.FONT_LINK)
                text_width = fm.horizontalAdvance(item.text)
                if hovered and text_width > 0:
                    painter.drawLine(
                        self.PAD_X, top + item.text_h - 1,
                        self.PAD_X + text_width, top + item.text_h - 1,
                    )
                painter.drawText(
                    QRect(self.PAD_X, top, item.rect.width() - 2 * self.PAD_X, item.text_h),
                    Qt.AlignLeft | Qt.AlignTop, item.text,
                )
                continue

            if kind == "fold_header":
                self._paint_fold_header(painter, item)
                continue

            if kind == "grid":
                if item is self._hover_row and item.highlight:
                    painter.fillRect(
                        item.rect,
                        tm.alpha_of(tm.mid, 9) if tm.is_dark_theme()
                        else tm.alpha_of(tm.text, 5),
                    )
                painter.setFont(self.FONT_LABEL)
                painter.setPen(tm.text_secondary)
                painter.drawText(
                    QRect(self.PAD_X, top, item.label_col, item.row_height),
                    Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, item.label,
                )
                painter.setFont(
                    self.FONT_MONO if item.mono else self.FONT_VALUE
                )
                painter.setPen(self._grid_value_color(item))
                painter.drawText(
                    QRect(item.value_x, top, item.value_width, item.row_height),
                    Qt.AlignLeft | Qt.AlignTop | Qt.TextWordWrap, item.value,
                )
                continue

        # 键盘光标描边（最后统一绘制在聚焦条目上方，避免被后续条目覆盖）
        painter.setOpacity(1.0)
        focus_item = self.focus_item()
        if (
            focus_item is not None
            and self.hasFocus()
            and focus_item.kind != "hash_button"
        ):
            self._paint_focus_ring(painter, focus_item)

        painter.end()

    def _paint_focus_ring(
        self, painter: QPainter, item: _CanvasItem
    ) -> None:
        """为画布焦点条目绘制强调色描边；折叠胶囊使用胶囊形外框。"""
        painter.save()
        painter.setPen(QPen(tm.accent, 1.5))
        painter.setBrush(Qt.NoBrush)
        if item.kind == "fold_header":
            ring = QRectF(item.rect).adjusted(-2.0, -2.0, 2.0, 2.0)
            painter.drawRoundedRect(
                ring, ring.height() / 2.0, ring.height() / 2.0
            )
        elif item.kind == "link":
            text_width = QFontMetrics(self.FONT_LINK).horizontalAdvance(item.text)
            ring = QRectF(
                self.PAD_X - 3.0,
                item.rect.top() - 2.0,
                text_width + 6.0,
                item.text_h + 4.0,
            )
            painter.drawRoundedRect(ring, 4.0, 4.0)
        else:
            painter.drawRoundedRect(
                QRectF(item.rect).adjusted(2.0, 1.0, -2.0, -1.0), 4.0, 4.0
            )
        painter.restore()

    def _grid_value_color(self, item: _CanvasItem) -> QColor:
        """字段值颜色：可复制项用正文色，不可复制的占位/计算中项用半透明次要色。"""
        if item.copyable:
            return tm.text
        return tm.alpha_of(tm.text_secondary, 58)

    def _paint_fold_header(self, painter: QPainter, item: _CanvasItem) -> None:
        """绘制只含箭头与文案的居中胶囊折叠按钮。"""
        progress = max(0.0, min(1.0, float(self._panel._fold_progress)))
        self._paint_pill(
            painter,
            QRectF(item.rect),
            item.text,
            state=self._pill_progress.get(item.action, 0.0),
            icon="chevron_down",
            icon_rotation=180.0 * progress,
        )

    def _paint_pill(
        self,
        painter: QPainter,
        rect: QRectF,
        text: str,
        *,
        state: float,
        icon: str = "",
        icon_rotation: float = 0.0,
    ) -> None:
        """绘制无边框胶囊按钮；悬停与按下均使用 G 系列半透明灰。"""
        hover = max(0.0, min(1.0, float(state)))
        press = max(0.0, min(1.0, float(state) - 1.0))
        fill, foreground = self._pill_colors(state)

        painter.save()
        center = rect.center()
        if press > 0.0:
            scale = 1.0 - 0.03 * press
            painter.translate(center)
            painter.scale(scale, scale)
            painter.translate(-center)
        painter.setPen(Qt.NoPen)
        painter.setBrush(fill)
        painter.drawRoundedRect(rect, rect.height() / 2.0, rect.height() / 2.0)

        painter.setFont(self.FONT_LINK)
        fm = QFontMetrics(self.FONT_LINK)
        text_w = fm.horizontalAdvance(text)
        icon_w = 14 if icon else 0
        gap = 5 if icon else 0
        content_w = icon_w + gap + text_w
        content_left = center.x() - content_w / 2.0
        if icon:
            icon_center_x = content_left + icon_w / 2.0
            painter.save()
            painter.translate(icon_center_x, center.y())
            if icon_rotation:
                painter.rotate(icon_rotation)
            render_icon(
                painter,
                icon,
                QRectF(-7.0, -7.0, 14.0, 14.0),
                foreground,
                pen_width=1.8,
            )
            painter.restore()
            text_left = content_left + icon_w + gap
        else:
            text_left = content_left
        painter.setPen(foreground)
        painter.drawText(
            QRectF(text_left, rect.top(), text_w + 2.0, rect.height()),
            Qt.AlignVCenter | Qt.AlignLeft,
            text,
        )
        painter.restore()

    def _pill_colors(self, state: float) -> Tuple[QColor, QColor]:
        """返回胶囊的 (填充色, 前景色)：悬停/按下均保持灰度，不切到强调色。"""
        hover = max(0.0, min(1.0, float(state)))
        press = max(0.0, min(1.0, float(state) - 1.0))
        dark = tm.is_dark_theme()
        base_fill = tm.alpha_of(tm.mid, 0)
        hover_fill = tm.alpha_of(tm.mid, 18 if dark else 12)
        press_fill = tm.alpha_of(tm.mid, 30 if dark else 22)
        fill = _mix_color(base_fill, hover_fill, hover)
        fill = _mix_color(fill, press_fill, press)
        foreground = _mix_color(tm.text_secondary, tm.text, hover)
        foreground = _mix_color(foreground, tm.text, press)
        return fill, foreground

    def _present_pill_actions(self) -> set:
        """当前画布中实际存在的胶囊按钮动作名集合。"""
        actions: set = set()
        for item in self._items:
            if item.kind == "fold_header" and item.action:
                actions.add(item.action)
            elif item.pill_action:
                actions.add(item.pill_action)
        return actions

    def _clear_pill_states(self) -> None:
        """清空胶囊按钮的悬停/按下状态并停止在途过渡动画。"""
        for animation in list(self._pill_animations.values()):
            try:
                animation.stop()
            except RuntimeError:
                pass
            animation.deleteLater()
        self._pill_animations.clear()
        self._pill_progress.clear()
        self._pill_targets.clear()
        self._pill_hover_action = None
        self._pressed_pill_action = None

    def _prune_pill_states(self) -> None:
        """移除画布中已消失的胶囊动作对应的状态与动画。"""
        present = self._present_pill_actions()
        for action in list(self._pill_progress):
            if action in present:
                continue
            self._pill_progress.pop(action, None)
            self._pill_targets.pop(action, None)
            animation = self._pill_animations.pop(action, None)
            if animation is not None:
                animation.stop()
                animation.deleteLater()
        if self._pill_hover_action not in present:
            self._pill_hover_action = None
        if self._pressed_pill_action not in present:
            self._pressed_pill_action = None

    def _should_animate_pill(self) -> bool:
        """胶囊按钮过渡是否播放（面板可见且全局布局动画开关开启）。"""
        if not self._panel.isVisible():
            return False
        return is_animation_enabled("layout_switch", default=True)

    def _animate_pill(self, action: Optional[str], target: float) -> None:
        """把指定胶囊按钮平滑过渡到目标状态（0 常态 / 1 悬停 / 2 按下）。"""
        if not action:
            return
        target = max(0.0, min(2.0, float(target)))
        current = float(self._pill_progress.get(action, 0.0))
        if (
            action in self._pill_animations
            and self._pill_targets.get(action) == target
        ):
            return
        if abs(current - target) < 0.001:
            self._pill_targets[action] = target
            self._pill_progress[action] = target
            self._invalidate_items(self._link_items(action))
            return
        old_animation = self._pill_animations.pop(action, None)
        if old_animation is not None:
            old_animation.stop()
            old_animation.deleteLater()
        self._pill_targets[action] = target
        if not self._should_animate_pill():
            self._pill_progress[action] = target
            self._invalidate_items(self._link_items(action))
            return
        animation = QVariantAnimation(self)
        animation.setDuration(90 if target > 1.0 else 130)
        animation.setStartValue(current)
        animation.setEndValue(target)
        animation.setEasingCurve(QEasingCurve.OutCubic)
        animation.valueChanged.connect(
            lambda value, a=action: self._on_pill_progress(a, value)
        )
        animation.finished.connect(
            lambda a=action, an=animation: self._on_pill_animation_finished(a, an)
        )
        self._pill_animations[action] = animation
        animation.start()

    def _on_pill_progress(self, action: str, value: Any) -> None:
        try:
            progress = max(0.0, min(2.0, float(value)))
        except (TypeError, ValueError):
            return
        self._pill_progress[action] = progress
        self._invalidate_items(self._link_items(action))

    def _on_pill_animation_finished(
        self, action: str, animation: QVariantAnimation
    ) -> None:
        if self._pill_animations.get(action) is not animation:
            return
        self._pill_animations.pop(action, None)
        animation.deleteLater()
        target = float(self._pill_targets.get(action, 0.0))
        self._pill_progress[action] = target
        self._invalidate_items(self._link_items(action))

    def _advance_dots(self) -> None:
        self._dot_frame = (self._dot_frame + 1) % 4
        self.update()

    def _sync_dot_timer(self) -> None:
        panel = self._panel
        need_dots = (
            panel._file_info is not None
            and (
                (panel._expanded and panel._detail.get("status") == "loading")
                or (panel._expanded and panel._hash.get("status") == "loading")
            )
        )
        if need_dots:
            if not self._dot_timer.isActive():
                self._dot_timer.start()
        else:
            self._dot_timer.stop()

    # ------------------------------------------------------------------
    # 交互（全部以 _items 的 rect 为唯一命中依据）
    # ------------------------------------------------------------------

    # ── 键盘光标（信息面板方向键 / Enter） ────────────────────────────────

    def reset_to_first_item(self) -> None:
        """把键盘光标重置到第 1 个可复制条目并滚到顶部。

        用户要求：每次焦点进入信息面板（含同一文件再次进入）都从首行开始，
        而不是接着上次离开的行。
        """
        self._focus_index = -1
        items = self.focusable_items()
        if not items:
            self.update()
            return
        self._focus_index = 0
        self._scroll_to_item(items[0])
        self.update()

    def focusInEvent(self, event) -> None:  # noqa: N802 - Qt 虚函数名
        """获得焦点时保持键盘光标未激活，等待方向键 / Tab 再落到首行。

        仅切焦点或鼠标点击画布不应自动选中首行（文件名）并绘制键盘焦点框，
        也不应把滚动条拉回顶部；清空索引后下次按方向键 / Tab 仍从首行开始。
        """
        super().focusInEvent(event)
        self.reset_focus_index()

    def focusable_items(self) -> List[_CanvasItem]:
        """返回可用键盘聚焦的条目（按画布从上到下的顺序）。

        包括可复制的属性行，以及可交互的折叠胶囊、详情链接和
        「计算哈希值」按钮。折叠动画结束前不可见的按钮不会混入焦点序列。

        Returns:
            List[_CanvasItem]: 可被键盘光标选中的条目。
        """
        focusable: List[_CanvasItem] = []
        for item in self._items:
            if item.reveal and not self._panel._expanded:
                continue
            if item.is_field or item.kind in ("fold_header", "link"):
                focusable.append(item)
                continue
            if item.kind == "hash_button" and not self._hash_button.isHidden():
                focusable.append(item)
        return focusable

    def focus_item(self) -> Optional[_CanvasItem]:
        """返回当前键盘光标指向的条目（无则 None）。"""
        items = self.focusable_items()
        if 0 <= self._focus_index < len(items):
            return items[self._focus_index]
        return None

    def move_focus(self, step: int, ensure_focus: bool = False) -> bool:
        """``↑`` / ``↓`` 或 ``Tab`` / ``Shift+Tab``：在焦点条目间移动。

        Args:
            step: -1 上一条 / +1 下一条。
            ensure_focus: 为 True 时无条件将真实 Qt 焦点同步到目标条目
                （供工作区 Tab 闭环从滚动区等非条目控件进入时使用）。

        Returns:
            bool: 有可聚焦条目并移动成功返回 True。
        """
        items = self.focusable_items()
        if not items:
            return False
        if self._focus_index < 0:
            index = 0 if step > 0 else len(items) - 1
        else:
            index = (min(self._focus_index, len(items) - 1) + step) % len(items)
        item = items[index]
        self._scroll_to_item(item)
        self._sync_item_focus(item, ensure_focus)
        # setFocus() 可能触发 focusInEvent 将索引重置到首项；焦点转移完成后
        # 恢复目标索引，保证从哈希按钮返回画布时不会跳回顶部。
        self._focus_index = index
        self._scroll_to_item(item)
        self.update()
        return True

    def _sync_item_focus(
        self, item: _CanvasItem, ensure_focus: bool = False
    ) -> None:
        """把 Qt 焦点落到当前画布条目的真实承接控件上。

        哈希按钮是真实子控件，聚焦到它才能由 StyledButton 绘制键盘焦点
        描边并响应 Enter；其余条目仍由画布承接焦点并由画布绘制描边。

        Args:
            item: 即将成为当前焦点的画布条目。
            ensure_focus: 是否无条件转移真实焦点。
        """
        focus = QApplication.focusWidget()
        focus_in_canvas = (
            focus is self
            or focus is self._hash_button
            or (focus is not None and self.isAncestorOf(focus))
        )
        if not (ensure_focus or focus_in_canvas or focus is None):
            return
        if item.kind == "hash_button":
            if self._hash_button.isVisible() and self._hash_button.isEnabled():
                self._hash_button.setFocus(Qt.FocusReason.TabFocusReason)
            return
        if focus is self:
            return
        self.setFocus(Qt.FocusReason.TabFocusReason)

    def copy_focus(self) -> bool:
        """复制当前焦点条目的属性文本；非属性条目返回 False。"""
        item = self.focus_item()
        if item is None or not item.is_field:
            return False
        QApplication.clipboard().setText(item.value)
        self._panel._show_copy_toast()
        return True

    def activate_item_action(self) -> bool:
        """激活当前焦点条目上的按钮式动作（折叠、详情链接、哈希计算）。

        Returns:
            bool: 当前条目确实带有按钮式动作并已触发时返回 True。
        """
        item = self.focus_item()
        if item is None:
            return False
        if item.kind == "fold_header":
            self._panel._toggle_fold()
            return True
        if item.kind == "link" and item.action:
            if item.action == "expand_exif":
                self._panel._expand_all_exif()
                return True
            return False
        if item.kind == "hash_button":
            if self._hash_button.isVisible() and self._hash_button.isEnabled():
                self._hash_button.click()
                return True
        return False

    def activate_focus(self) -> bool:
        """``Enter``：激活按钮式条目，否则复制当前属性文本。

        Returns:
            bool: 激活或复制成功返回 True。
        """
        if self.activate_item_action():
            return True
        return self.copy_focus()

    def _scroll_to_item(self, item: _CanvasItem) -> None:
        """把条目滚动到可视化区域内（上下各留 12px 边距）。

        Args:
            item: 目标条目。
        """
        try:
            bar = self._panel._scroll_area.verticalScrollBar()
            viewport_h = self._panel._scroll_area.viewport().height()
        except (AttributeError, RuntimeError):
            return
        if viewport_h <= 0:
            return
        margin = 12
        top = item.rect.top()
        bottom = item.rect.bottom()
        if top < bar.value() + margin:
            bar.setValue(max(0, top - margin))
        elif bottom > bar.value() + viewport_h - margin:
            bar.setValue(bottom - viewport_h + margin)

    def _row_at(self, pos: QPoint) -> Optional[_CanvasItem]:
        for item in reversed(self._items):
            if item.is_field and item.rect.contains(pos):
                return item
        return None

    def _link_action_at(self, pos: QPoint) -> Optional[str]:
        for item in reversed(self._items):
            if item.kind in ("link", "fold_header") and item.rect.contains(pos):
                return item.action
            if item.pill_action and item.pill_rect.contains(pos):
                return item.pill_action
        return None

    def _pill_action_at(self, pos: QPoint) -> Optional[str]:
        for item in reversed(self._items):
            if item.kind == "fold_header" and item.rect.contains(pos):
                return item.action
            if item.pill_action and item.pill_rect.contains(pos):
                return item.pill_action
        return None

    def _invalidate_items(self, items) -> None:
        """按画布条目矩形局部失效（A4 局部重绘纪律）。

        脏区取各条目 ``rect`` 的并集（已是画布坐标系）；条目为空/矩形无效时
        回退整画布 ``update()``，绝不漏重绘。

        Args:
            items: ``_CanvasItem`` 可迭代对象（允许 None 元素）。
        """
        dirty = QRect()
        try:
            for item in items:
                if item is None:
                    continue
                rect = item.rect
                if rect is not None and rect.isValid() and not rect.isEmpty():
                    dirty = rect if dirty.isNull() else dirty.united(rect)
        except Exception:
            dirty = QRect()
        try:
            if dirty.isNull():
                self.update()
            else:
                self.update(dirty.adjusted(0, -1, 0, 1).intersected(self.rect()))
        except Exception as exc:
            debug(f"信息面板局部重绘失败：{exc}")

    def _link_items(self, action: Optional[str]) -> list:
        """取指定 link action 对应的画布条目（A4 脏区用）。

        Args:
            action: link 动作名；None 返回空列表。

        Returns:
            匹配条目列表。
        """
        if action is None:
            return []
        return [
            item for item in self._items
            if (
                (item.kind in ("link", "fold_header") and item.action == action)
                or (item.pill_action and item.pill_action == action)
            )
        ]

    def mouseMoveEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        pos = event.position().toPoint()
        row = self._row_at(pos)
        link_action = self._link_action_at(pos)
        pill_action = self._pill_action_at(pos)
        if row is not self._hover_row:
            # A4：hover 高亮只影响新旧两行，按行矩形失效。
            old_row = self._hover_row
            self._hover_row = row
            self._invalidate_items((old_row, row))
        if link_action != self._hover_link_action:
            # A4：link 悬停变色只影响新旧两个链接条目。
            old_action = self._hover_link_action
            self._hover_link_action = link_action
            self._invalidate_items(
                self._link_items(old_action) + self._link_items(link_action)
            )
        if pill_action != self._pill_hover_action:
            old_pill = self._pill_hover_action
            self._pill_hover_action = pill_action
            if old_pill:
                self._animate_pill(
                    old_pill,
                    2.0 if old_pill == self._pressed_pill_action else 0.0,
                )
            if pill_action:
                self._animate_pill(
                    pill_action,
                    2.0 if pill_action == self._pressed_pill_action else 1.0,
                )
        self.setCursor(
            Qt.PointingHandCursor
            if (row is not None or link_action is not None)
            else Qt.ArrowCursor
        )
        if row is not None:
            self.setToolTip(f"{row.label}: {row.value}"[:800])
        elif link_action == "toggle_fold":
            self.setToolTip(
                "收起更多信息" if self._panel._expanded else "展开更多信息"
            )
        else:
            self.setToolTip("")
        super().mouseMoveEvent(event)

    def leaveEvent(self, event) -> None:  # noqa: N802
        # A4：离开时只失效残留 hover 行/链接条目。
        old_row = self._hover_row
        old_action = self._hover_link_action
        self._hover_row = None
        self._hover_link_action = None
        pill_actions = {
            action
            for action in (self._pill_hover_action, self._pressed_pill_action)
            if action
        }
        self._pill_hover_action = None
        self._pressed_pill_action = None
        for action in pill_actions:
            self._animate_pill(action, 0.0)
        self.setToolTip("")
        self.setCursor(Qt.ArrowCursor)
        self._invalidate_items((old_row,) + tuple(self._link_items(old_action)))
        super().leaveEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        self.reset_focus_index()
        if event.button() == Qt.LeftButton:
            pos = event.position().toPoint()
            action = self._link_action_at(pos)
            pill_action = self._pill_action_at(pos)
            if pill_action:
                self._pill_hover_action = pill_action
                self._pressed_pill_action = pill_action
                self._animate_pill(pill_action, 2.0)
            if action == "expand_exif":
                self._panel._expand_all_exif()
                event.accept()
                return
            if action == "toggle_fold":
                self._panel._toggle_fold()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:  # noqa: N802
        if event.button() == Qt.LeftButton:
            if self._pressed_pill_action is not None:
                action = self._pressed_pill_action
                self._pressed_pill_action = None
                self._animate_pill(
                    action, 1.0 if self._pill_hover_action == action else 0.0
                )
                event.accept()
                return
            pos = event.position().toPoint()
            row = self._row_at(pos)
            if row is not None and row.rect.contains(pos):
                if event.modifiers() & Qt.ControlModifier and row.label == "文件路径":
                    # Ctrl+左键点击文件路径：在资源管理器中打开并选中该文件（不复制）
                    self._panel._open_in_explorer(row.value)
                    event.accept()
                    return
                QApplication.clipboard().setText(row.value)
                self._panel._show_copy_toast()
                event.accept()
                return
        super().mouseReleaseEvent(event)

    def contextMenuEvent(self, event) -> None:  # noqa: N802
        """右键单击信息区 = 复制全部信息（不弹菜单，与双击语义合并后的唯一入口）。

        命中范围为整个画布（含空白区/分区标题）：菜单已移除，若只在命中
        字段行时才响应，右键空白处会出现「点了没反应」的空手感。
        """
        self._panel._copy_all()
        event.accept()

    def resizeEvent(self, event) -> None:  # noqa: N802
        """尺寸变化实时重排（不做节流）。

        内容高度只依赖宽度，故宽度未变（仅高度变化）且有文件时跳过，
        避免分隔条纵向拖拽的无谓重算；空状态下画布高度跟随可视区，
        高度变化也需重排以保持占位文案居中。

        单帧 ``_relayout`` 实测 < 2ms（百行量级），实时重排可保证拖动
        分隔条时画布高度与滚动条即时跟随，不再出现滞后与假溢出滚动条。
        """
        super().resizeEvent(event)
        width = self.width()
        if width <= 0:
            return
        if width == self._last_width and self._panel._file_info is not None:
            return
        self._last_width = width
        if not self._relayouting:
            self._relayout(width)
        self.update()



# ---------------------------------------------------------------------------
# 文件信息面板（滚动区 + 自绘画布 + 内联折叠面板）
# ---------------------------------------------------------------------------

class FileInfoPanel(QWidget):
    """文件信息预览面板（新界面底部信息区，自绘文本流）。"""

    details_loaded = Signal()
    hashes_loaded = Signal()
    media_loaded = Signal()  # 视频/音频媒体 light 行后台采集完成（异步到达）
    #: 面板变空且焦点原本在面板内：请求宿主把焦点回退到一个可用区域。
    focus_exhausted = Signal()

    _HASH_LABELS = ("MD5", "SHA1", "SHA256")
    _TOAST_INTERVAL_MS = 3000  # 「已复制」提示停留时长（连续复制时重置计时）
    _TOAST_ICON_SIZE = 12  # 对勾图标边长（px，固定值，与 12px 文案同视觉重量）
    _TOAST_ICON_GAP = 4  # 图标与文案间距（px）
    _TOAST_FADE_IN_MS = 140  # 提示淡入时长（ms）
    _TOAST_FADE_OUT_MS = 220  # 提示淡出时长（ms，比淡入略慢更柔和）
    _FOLD_DURATION_MS = 220  # 折叠面板展开/收起时长（ms）
    #: 最小宽度参考值：修改时间行完整单行显示口径（"0000-00-00 00:00"）
    _MIN_WIDTH_VALUE_TEXT = "0000-00-00 00:00"
    #: 最小宽度兜底标签（无文件时标签列宽的基准）
    _MIN_WIDTH_FALLBACK_LABEL = "修改时间"

    def __init__(
        self,
        parent: Optional[QWidget] = None,
        cache_path: Optional[str] = None,
    ):
        super().__init__(parent)
        self._cache_path = cache_path
        self._file_token = 0
        self._tasks: List[_WorkTask] = []

        self._file_info: Optional[dict] = None
        self._summary: Dict[str, Any] = {"name": "", "path": ""}
        self._rows: List[Tuple[str, str]] = []
        self._detail_supported = False

        self._detail: Dict[str, Any] = {
            "status": "idle",  # idle / loading / done
            "rows": [], "exif_common": [], "exif_more": [],
            "exif_expanded": False,
        }
        self._hash: Dict[str, Any] = {"status": "idle", "values": {}, "percent": 0}
        self._expanded = False  # 内联折叠面板的当前逻辑状态
        self._fold_progress = 0.0  # 0=完全收起，1=完全展开（动画中间值）
        self._fold_animation: Optional[QVariantAnimation] = None
        self._hash_progress_last_ms = 0.0

        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Expanding)
        self._build_skeleton()
        tm.theme_changed.connect(self._on_theme_changed)
        # 强调色单独变化只发 colors_updated：详情/哈希链接的悬停色取自
        # accent，需一并刷新（否则悬停前一直用旧色）。
        tm.colors_updated.connect(self._on_theme_changed)
        self._sync_canvas()
        self._apply_minimums()
        # 注册快捷键处理器（区域 info）
        self._register_shortcuts()

    # ------------------------------------------------------------------
    # UI 骨架（固定外壳；内容全部由画布自绘）
    # ------------------------------------------------------------------

    def _build_skeleton(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        self._scroll_area = _InfoScrollArea(self)
        self._scroll_area.setWidgetResizable(True)
        self._scroll_area.setFrameShape(QFrame.NoFrame)
        register_widget_qss(self._scroll_area,(
            "QScrollArea { background: transparent; border: none; }"
        ))
        self._scroll_area.viewport().setAutoFillBackground(False)
        self._scroll_area.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 原生垂直条仅作为滚动模型/平滑滚动通道；视觉交给悬浮条
        self._scroll_area.setVerticalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        # 空面板不可成为焦点区：滚动区默认 StrongFocus，若不关闭，点击空白
        # 画布时焦点会沿祖先链落到滚动区，空面板就“获得焦点”了。
        self._scroll_area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._native_vbar = self._scroll_area.verticalScrollBar()
        root.addWidget(self._scroll_area, stretch=1)

        self._canvas = _InfoCanvas(self)
        self._scroll_area.setWidget(self._canvas)

        # 悬浮滚动条（视觉条，挂在面板顶层以覆盖在 _scroll_area 之上，不占布局）
        # 宽度须 >= hover_width(6) + padding(2) = 8，避免 hover 变粗时左侧 2px 被自身裁切。
        self._float_bar = StyledScrollBar(self)
        self._float_bar.setFixedWidth(max(6, int(8 * 1.0)))
        self._float_bar.setRange(0, 0)
        self._float_bar.hide()
        self._float_bar.raise_()
        StyledScrollArea.bind_scrollbar(self._scroll_area, self._float_bar)

        self._native_vbar.rangeChanged.connect(self._on_native_range_changed)
        self._native_vbar.valueChanged.connect(self._on_native_value_changed)
        self._float_bar.valueChanged.connect(self._on_float_value_changed)
        self._scroll_area.installEventFilter(self)

        # 「已复制」提示：叠在面板底部居中（图标 + 文案整组居中）
        # 图标与文案装进同一个容器，整组共用一个 QGraphicsOpacityEffect，
        # 淡入淡出只改一处 opacity，不会出现图标/文字错帧。
        self._toast = QWidget(self)
        self._toast.hide()
        self._toast.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        toast_layout = QHBoxLayout(self._toast)
        toast_layout.setContentsMargins(0, 0, 0, 0)
        toast_layout.setSpacing(self._TOAST_ICON_GAP)

        self._toast_icon = QLabel("", self._toast)
        self._toast_icon.setFixedSize(self._TOAST_ICON_SIZE, self._TOAST_ICON_SIZE)
        self._toast_icon.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        toast_layout.addWidget(self._toast_icon, 0, Qt.AlignVCenter)

        self._toast_label = QLabel("", self._toast)
        self._toast_label.setAttribute(Qt.WA_TransparentForMouseEvents, True)
        toast_layout.addWidget(self._toast_label, 0, Qt.AlignVCenter)

        self._toast_effect = QGraphicsOpacityEffect(self._toast)
        self._toast_effect.setOpacity(0.0)
        self._toast.setGraphicsEffect(self._toast_effect)
        self._toast_fade: Optional[QPropertyAnimation] = None

        self._toast_timer = QTimer(self)
        self._toast_timer.setSingleShot(True)
        self._toast_timer.setInterval(self._TOAST_INTERVAL_MS)
        self._toast_timer.timeout.connect(self._hide_copy_toast)
        self._apply_toast_style()

    # ------------------------------------------------------------------
    # 公共生命周期
    # ------------------------------------------------------------------

    def current_path(self) -> Optional[str]:
        """当前文件路径；无预览时返回 None。"""
        if self._file_info is None:
            return None
        return str(self._summary.get("path") or "") or None

    def is_loading(self) -> bool:
        """是否有正在进行的后台采集（详细信息 / 哈希值）。"""
        return bool(
            (self._expanded and self._detail.get("status") == "loading")
            or self._hash.get("status") == "loading"
        )

    def has_file(self) -> bool:
        """当前是否有可展示的文件信息。

        空面板不是合法焦点区（无条目可导航），宿主据此跳过该区域并回退
        焦点；有文件时才允许 ``StrongFocus`` 聚焦画布。

        Returns:
            bool: 有当前文件信息返回 True。
        """
        return self._file_info is not None

    def _apply_focus_policy(self) -> None:
        """按当前是否有文件切换画布/滚动区的焦点策略。

        两者都必须参与：``QScrollArea`` 默认 ``StrongFocus``，空状态下若
        不关闭，点击画布空白区会沿祖先链把焦点交给滚动区，空面板即“可
        获得焦点”。有文件时恢复 ``StrongFocus``，供画布按键导航。
        """
        policy = (
            Qt.FocusPolicy.StrongFocus
            if self.has_file()
            else Qt.FocusPolicy.NoFocus
        )
        try:
            self._canvas.setFocusPolicy(policy)
            self._scroll_area.setFocusPolicy(policy)
        except RuntimeError:
            pass

    def set_file(self, file_info: Optional[dict]) -> None:
        """切换预览文件；None 表示清空。"""
        self.stop()
        self._stop_fold_animation()
        self._hide_copy_toast_immediately()
        self._file_token += 1
        # 清空前记录焦点是否在面板内：清空后必须主动回退，不能让一个已经
        # 空的面板继续持有键盘焦点（Qt 的 focusPolicy 变化不会自动清焦点）。
        focus_was_inside = self._focus_is_inside()
        self._file_info = dict(file_info) if file_info else None
        self._summary = {"name": "", "path": ""}
        self._rows = []
        self._detail_supported = False
        self._detail = {
            "status": "idle", "rows": [], "exif_common": [], "exif_more": [],
            "exif_expanded": False,
        }
        self._hash = {"status": "idle", "values": {}, "percent": 0}
        self._hash_progress_last_ms = 0.0
        if file_info is None:
            self._expanded = False
            self._fold_progress = 0.0
        else:
            # 切换文件保留折叠面板的展开状态；哈希区域始终重置为未计算态。
            self._fold_progress = 1.0 if self._expanded else 0.0

        if file_info:
            path = str(file_info.get("path") or "")
            self._summary = {
                "name": str(file_info.get("name") or ""),
                "path": path,
            }
            self._rows = self._collect_sync_light_rows(file_info)
            self._detail_supported = self._rule_detail_supported(file_info)
            self._start_media_light_rows(file_info)
            if self._expanded:
                self._ensure_details_loaded()
        self._sync_canvas()
        self._apply_minimums()
        self._apply_focus_policy()
        # 切换文件必须重置键盘光标：否则新文件的方向键浏览会沿用旧文件
        # 的行索引（旧文件行数更多时会越界，更少时首次按键无反应）。
        self._canvas.reset_focus_index()
        if not self.has_file() and focus_was_inside:
            try:
                focused = QApplication.focusWidget()
            except RuntimeError:
                focused = None
            for widget in (self._canvas, self._scroll_area, focused):
                if widget is None:
                    continue
                try:
                    widget.clearFocus()
                except RuntimeError:
                    pass
            self.focus_exhausted.emit()

    def _focus_is_inside(self) -> bool:
        """当前键盘焦点是否位于本面板子树内（焦点回退判定用）。"""
        try:
            widget = QApplication.focusWidget()
        except RuntimeError:
            return False
        if widget is None:
            return False
        try:
            return widget is self or self.isAncestorOf(widget)
        except RuntimeError:
            return False

    # ------------------------------------------------------------------
    # 最小尺寸（供主窗口推导区域 / 窗口下限）
    # ------------------------------------------------------------------

    def _update_minimum_width(self) -> None:
        """按「修改时间」行单行完整显示口径刷新最小宽度。

        标签列宽取当前行标签的最大值（无文件时用兜底标签），值列宽取固定
        参考串 ``_MIN_WIDTH_VALUE_TEXT`` 的度量——参考串固定保证最小宽不随
        具体文件抖动；文件名/路径行超长时单行中间省略，不参与撑宽。
        """
        fm_label = QFontMetrics(_InfoCanvas.FONT_LABEL)
        fm_value = QFontMetrics(_InfoCanvas.FONT_VALUE)
        label_col = max(
            (fm_label.horizontalAdvance(str(label)) for label, _ in self._rows),
            default=0,
        )
        label_col = max(
            label_col, fm_label.horizontalAdvance(self._MIN_WIDTH_FALLBACK_LABEL)
        )
        value_w = fm_value.horizontalAdvance(self._MIN_WIDTH_VALUE_TEXT)
        self.setMinimumWidth(
            2 * _InfoCanvas.PAD_X + label_col + _InfoCanvas.LABEL_GAP + value_w
        )

    def minimum_content_height(self) -> int:
        """「文件名 + 路径 + 首行信息」完整可见的最小高度。

        口径与画布排版几何同源（``_InfoCanvas.minimum_visible_height``）：
        PAD_TOP + 文件名行 + 3px 间隔 + 路径行（单行）+ 12px 间隔 + 首行信息
        （文本底边）——最小高度下视口恰好裁在首行信息底部：既不露出第二行、
        也不出现「无需滚动」的假滚动条。折叠触发器改为画布内联后不再额外
        叠加固定底栏高度。
        主窗口据此推导底行下限（workspace 底行最小高 = max(储存池一行,
        本值)）与经典布局信息区下限（见 ``MainWindow._apply_window_minimums``）。

        Returns:
            int: 信息面板最小高度（px，随字体度量/DPI 自动换算）。
        """
        return self._canvas.minimum_visible_height()

    # ── 快捷键（注册表驱动） ──────────────────────────────────────────────

    def focus_canvas(self) -> bool:
        """把键盘焦点交给信息画布（焦点区切换用）。

        空面板没有可导航条目，不是合法焦点区：直接返回 False，宿主会跳过
        该区域继续找下一个可聚焦区，而不是把焦点停在一个空面板上。
        切入画布后仅重置键盘光标索引，不预先高亮首行，等待方向键 / Tab 触发。

        Returns:
            bool: 有文件且聚焦请求成功返回 True；空面板返回 False。
        """
        if not self.has_file():
            return False
        try:
            self._canvas.reset_focus_index()
            self._canvas.setFocus()
        except RuntimeError:
            return False
        return True

    def _register_shortcuts(self) -> None:
        """登记信息面板区域的快捷键处理器。"""
        try:
            from sopeek.core.shortcuts import shortcut_dispatcher

            dispatcher = shortcut_dispatcher()
            dispatcher.handlers.register_many(
                {
                    "info.nav_up": lambda: self._canvas.move_focus(-1),
                    "info.nav_down": lambda: self._canvas.move_focus(+1),
                    "info.copy_current": self._canvas.activate_focus,
                    "info.copy_all": self._copy_all,
                },
                owner=self,
            )
        except Exception as exc:  # noqa: BLE001 - 快捷键登记失败不阻塞界面
            from sopeek.utils.app_logger import warning

            warning(f"信息面板快捷键登记失败: {exc}")

    def _unregister_shortcuts(self) -> None:
        """注销本组件登记的快捷键处理器（幂等）。"""
        try:
            from sopeek.core.shortcuts import shortcut_dispatcher

            shortcut_dispatcher().handlers.unregister_owner(self)
        except Exception:  # noqa: BLE001 - 清理阶段忽略
            pass

    def _apply_minimums(self) -> None:
        """刷新最小宽度（随行数据）与最小高度（固定口径，随字体度量）。"""
        self._update_minimum_width()
        self.setMinimumHeight(self.minimum_content_height())

    @staticmethod
    def _collect_sync_light_rows(file_info: dict) -> List[Tuple[str, str]]:
        """同步采集的 light 行。

        视频/音频类型只同步渲染基础行（类别/大小/修改时间/创建时间），
        媒体行（含 ffprobe 探测）由 ``_MediaLightRowsTask`` 异步补齐并
        经 ``media_loaded`` 回传；其余类型仍整条走 ``fis.collect_light_rows``
        保持既有同步语义（图片/文本/压缩包/字体等轻量读头）。
        """
        suffix = str(file_info.get("suffix", "")).lower()
        if fis.is_video_suffix(suffix) or fis.is_audio_suffix(suffix):
            return FileInfoPanel._collect_base_rows(file_info)
        return fis.collect_light_rows(file_info)

    @staticmethod
    def _collect_base_rows(file_info: dict) -> List[Tuple[str, str]]:
        """媒体类型的基础行（镜像 collect_light_rows 的 stat/类别段）。

        行序与 ``fis.collect_light_rows`` 完全一致：类别 / 大小 / 修改时间 /
        创建时间；目录或不可读文件同样返回类别等基础行，绝不抛异常。
        """
        if file_info.get("is_dir"):
            return [("类别", "文件夹")]
        path = str(file_info.get("path") or "")
        suffix = str(file_info.get("suffix", "")).lower()
        stat = fis.stat_basic(path)
        category, upper_ext = fis.classify_suffix(suffix)
        category_value = f"{upper_ext} {category}".strip() if upper_ext else category
        return [
            ("类别", category_value),
            ("大小", stat["size_str"]),
            ("修改时间", stat["modified"]),
            ("创建时间", stat["created"]),
        ]

    def _start_media_light_rows(self, file_info: dict) -> None:
        """媒体 light 行异步采集启动（token 防陈旧，切换文件即失效）。

        仅对真实存在的视频/音频文件启动后台任务；占位与目录行为与
        ``fis.collect_light_rows`` 同步路径一致（直接返回基础行）。
        """
        path = str(file_info.get("path") or "")
        suffix = str(file_info.get("suffix", "")).lower()
        if file_info.get("is_dir") or not os.path.isfile(path):
            return
        if not (fis.is_video_suffix(suffix) or fis.is_audio_suffix(suffix)):
            return
        token = self._file_token
        task = _MediaLightRowsTask(path, suffix)
        task.done.connect(lambda rows, t=token: self._on_media_light_rows_done(t, rows))
        self._track_task(task)

    def clear(self) -> None:
        """清空预览（与 set_file(None) 等价）。"""
        self.set_file(None)

    def stop(self) -> None:
        """取消全部后台任务（面板销毁/切换文件时调用；过期结果由令牌守卫丢弃）。"""
        self._stop_fold_animation()
        self._canvas._clear_pill_states()
        for task in list(self._tasks):
            try:
                task.request_cancel()
            except RuntimeError:
                pass
        self._tasks.clear()

    @staticmethod
    def _rule_detail_supported(file_info: dict) -> bool:
        """按类型判定是否提供「详细信息」折叠（PDF/文件夹/未知等无详情）。"""
        if file_info.get("is_dir"):
            return False
        path = str(file_info.get("path") or "")
        if not os.path.isfile(path):
            return False
        suffix = str(file_info.get("suffix", "")).lstrip(".").lower()
        if suffix in fis._SVG_EXTS or suffix in fis._PDF_EXTS:
            return False
        if fis.is_image_suffix(suffix) or fis.is_audio_suffix(suffix) \
                or fis.is_video_suffix(suffix) or fis.is_text_suffix(suffix) \
                or fis.is_archive_suffix(suffix) or fis.is_font_suffix(suffix):
            return True
        return False

    # ------------------------------------------------------------------
    # 折叠控制
    # ------------------------------------------------------------------

    def _toggle_fold(self) -> None:
        """点击居中胶囊按钮：展开或收起内联折叠面板。"""
        if self._file_info is None:
            return
        self._set_fold_expanded(not self._expanded)

    def _set_fold_expanded(self, expanded: bool) -> None:
        """切换折叠状态并播放高度/淡入过渡动画。"""
        self._expanded = bool(expanded)
        if self._expanded:
            # 展开只自动加载详细信息；哈希必须保持未计算，由用户点击触发。
            self._ensure_details_loaded()
        target = 1.0 if self._expanded else 0.0
        self._stop_fold_animation()
        if not self._should_animate_fold():
            self._fold_progress = target
            self._sync_canvas()
            return
        if abs(self._fold_progress - target) < 0.001:
            self._fold_progress = target
            self._sync_canvas()
            return
        animation = QVariantAnimation(self)
        animation.setDuration(self._FOLD_DURATION_MS)
        animation.setStartValue(float(self._fold_progress))
        animation.setEndValue(float(target))
        animation.setEasingCurve(
            QEasingCurve.OutCubic
            if target > self._fold_progress
            else QEasingCurve.InOutQuad
        )
        animation.valueChanged.connect(self._on_fold_progress)
        animation.finished.connect(self._on_fold_animation_finished)
        self._fold_animation = animation
        self._sync_canvas()
        animation.start()

    def _should_animate_fold(self) -> bool:
        """是否播放折叠动画（面板可见且全局布局动画开关开启）。"""
        if not self.isVisible():
            return False
        return is_animation_enabled("layout_switch", default=True)

    def _on_fold_progress(self, value: Any) -> None:
        try:
            self._fold_progress = max(0.0, min(1.0, float(value)))
        except (TypeError, ValueError):
            return
        self._sync_canvas()

    def _on_fold_animation_finished(self) -> None:
        animation = self._fold_animation
        self._fold_animation = None
        if animation is not None:
            animation.deleteLater()
        self._fold_progress = 1.0 if self._expanded else 0.0
        self._sync_canvas()

    def _stop_fold_animation(self) -> None:
        """停止并回收在途折叠动画（不改变逻辑展开状态）。"""
        animation = self._fold_animation
        if animation is not None:
            self._fold_animation = None
            try:
                animation.stop()
            except RuntimeError:
                pass
            animation.deleteLater()

    def _ensure_details_loaded(self) -> None:
        """确保当前文件的详细信息在后台加载（已加载/加载中则不重复触发）。"""
        if self._file_info is None or not self._detail_supported:
            return
        if self._detail.get("status") != "idle":
            return
        self._detail["status"] = "loading"
        self._start_details_thread()

    def _request_hashes(self) -> None:
        """用户点击「计算哈希值」次选按钮后，才启动后台哈希计算。"""
        if self._file_info is None:
            return
        if self._hash.get("status") != "idle":
            return
        canvas = self._canvas
        focus = QApplication.focusWidget()
        focus_item = canvas.focus_item()
        if focus is canvas._hash_button or (
            focus is canvas
            and focus_item is not None
            and focus_item.kind == "hash_button"
        ):
            # 哈希按钮在启动后会被进度条替换并隐藏。若它正持有焦点，
            # 先主动把焦点交还给画布中的上一个条目，避免 Qt 在控件隐藏时
            # 把焦点丢到其它工作区的控件上。
            canvas.move_focus(-1, ensure_focus=True)
        self._hash["status"] = "loading"
        self._hash["percent"] = 0
        self._hash_progress_last_ms = 0.0
        self._start_hash_thread()
        self._sync_canvas()

    def _expand_all_exif(self) -> None:
        self._detail["exif_expanded"] = True
        self._sync_canvas()

    def _start_details_thread(self) -> None:
        token = self._file_token
        task = _DetailTask(self.current_path() or "", self._cache_path)
        task.done.connect(lambda data, t=token: self._on_details_done(t, data))
        self._track_task(task)

    def _start_hash_thread(self) -> None:
        token = self._file_token
        task = _HashTask(self.current_path() or "", self._cache_path)
        task.progress.connect(lambda percent, t=token: self._on_hash_progress(t, percent))
        task.done.connect(lambda values, t=token: self._on_hash_done(t, values))
        self._track_task(task)

    def _track_task(self, task: _WorkTask) -> None:
        task.done.connect(lambda _data, tk=task: self._untrack_task(tk))
        self._tasks.append(task)
        task.start()

    def _untrack_task(self, task: _WorkTask) -> None:
        try:
            if task in self._tasks:
                self._tasks.remove(task)
        except RuntimeError:
            pass

    # ------------------------------------------------------------------
    # 后台结果回调（令牌守卫，防止旧结果覆盖新文件）
    # ------------------------------------------------------------------

    def _on_details_done(self, token: int, data: Any) -> None:
        if token != self._file_token:
            return
        self._detail.update({
            "status": "done",
            "rows": list(data.get("rows") or []),
            "exif_common": list(data.get("exif_common") or []),
            "exif_more": list(data.get("exif_more") or []),
            "exif_expanded": False,
        })
        self.details_loaded.emit()
        self._sync_canvas()

    def _on_media_light_rows_done(self, token: int, rows: Any) -> None:
        """媒体 light 行异步结果回写（令牌守卫：陈旧结果直接丢弃）。"""
        if token != self._file_token:
            return
        media_rows: List[Tuple[str, str]] = []
        for row in (rows or []):
            try:
                label, value = str(row[0]), str(row[1])
            except (IndexError, TypeError):
                continue
            if label != "格式":
                media_rows.append((label, value))
        self._rows.extend(media_rows)
        self.media_loaded.emit()
        self._sync_canvas()

    def _on_hash_progress(self, token: int, percent: int) -> None:
        if token != self._file_token:
            return
        if self._hash.get("status") != "loading":
            return
        now = time.monotonic()
        if now - self._hash_progress_last_ms < 0.05 and percent < 100:
            return
        self._hash_progress_last_ms = now
        try:
            value = max(0, min(100, int(percent)))
        except (TypeError, ValueError):
            return
        self._hash["percent"] = value
        self._canvas.set_hash_progress(percent)

    def _on_hash_done(self, token: int, values: Any) -> None:
        if token != self._file_token:
            return
        self._hash["status"] = "done"
        self._hash["values"] = dict(values or {})
        self.hashes_loaded.emit()
        self._sync_canvas()

    # ------------------------------------------------------------------
    # 画布同步 / 底栏 / 复制提示 / 滚动 / 主题
    # ------------------------------------------------------------------

    def _sync_canvas(self) -> None:
        self._canvas.refresh()

    def _apply_toast_style(self) -> None:
        # category (c) 直写：toast 颜色按主题次要文字色在运行时计算，属
        # 逐实例反馈；见 app_stylesheet.DIRECT_SETSTYLESHEET_SITES。
        color = _rgba(_fold_text_color())
        self._toast_label.setStyleSheet(
            f"color: {color}; font-size: 12px; background: transparent;"
        )
        self._refresh_toast_icon()

    def _toast_icon_size(self) -> int:
        """对勾图标边长（固定 ``_TOAST_ICON_SIZE``，比 12px 文案略小更轻盈）。

        固定值而非随折叠行高自适应：折叠行仅 12px，自适应会把图标顶到与
        文案等高的 12px，视觉上偏大。

        Returns:
            int: 边长 px。
        """
        return self._TOAST_ICON_SIZE

    def _refresh_toast_icon(self) -> None:
        """按当前主题次要文字色重绘 toast 前置对勾图标（缺失时静默降级为纯文字）。"""
        if not hasattr(self, "_toast_icon"):
            return
        size = self._toast_icon_size()
        pixmap = svg_tinted_pixmap("check", size, _fold_text_color())
        if pixmap.isNull():
            self._toast_icon.clear()
            self._toast_icon.hide()
            return
        self._toast_icon.setFixedSize(size, size)
        self._toast_icon.setPixmap(pixmap)

    def _should_animate_toast(self) -> bool:
        """返回是否播放提示淡入淡出（面板可见 + 全局动画开关开启）。"""
        if not self.isVisible():
            return False
        return is_animation_enabled("copy_toast", default=True)

    def _stop_toast_fade(self) -> None:
        """停止并回收在途淡入淡出动画。"""
        animation = self._toast_fade
        if animation is not None:
            self._toast_fade = None
            animation.stop()
            animation.deleteLater()

    def _fade_toast(self, target: float, duration_ms: int, on_finished=None) -> None:
        """把提示整组的不透明度动画到 *target*。

        Args:
            target: 目标不透明度（0.0~1.0）。
            duration_ms: 时长（ms）。
            on_finished: 动画结束回调（可选）；先释放动画引用再回调，
                避免回调里对「正在 finished 的动画」再 stop/deleteLater。
        """
        self._stop_toast_fade()
        animation = QPropertyAnimation(self._toast_effect, b"opacity", self)
        animation.setDuration(max(0, int(duration_ms)))
        # 缓动沿用全项目统一的 Cubic 系（淡入 OutCubic、淡出 InCubic），
        # 不使用弹簧曲线。
        animation.setEasingCurve(
            QEasingCurve.OutCubic if target > 0.5 else QEasingCurve.InCubic
        )
        animation.setStartValue(float(self._toast_effect.opacity()))
        animation.setEndValue(float(target))

        def _release() -> None:
            if self._toast_fade is animation:
                self._toast_fade = None
            animation.deleteLater()
            if on_finished is not None:
                on_finished()

        animation.finished.connect(_release)
        self._toast_fade = animation
        animation.start()

    def _show_copy_toast(self, text: str = "已复制") -> None:
        """在折叠入口行居中显示「✓ + 文案」提示（淡入，连续触发时重置计时）。

        Args:
            text: 提示文案；单击条目为「已复制」，复制全部为「已复制全部信息」。
        """
        if not hasattr(self, "_toast_label"):
            return
        self._toast_label.setText(text)
        self._refresh_toast_icon()
        self._toast_timer.stop()
        self._toast_timer.start()

        self._toast.adjustSize()
        self._toast.show()
        self._toast.raise_()
        self._position_toast()
        if self._should_animate_toast():
            # 反向打断淡出时从当前不透明度续接，避免跳回全透明。
            self._fade_toast(1.0, self._TOAST_FADE_IN_MS)
        else:
            self._stop_toast_fade()
            self._toast_effect.setOpacity(1.0)
        QTimer.singleShot(0, self._position_toast)

    def _hide_copy_toast(self) -> None:
        """淡出并隐藏提示（动画关闭或面板不可见时立即隐藏）。"""
        self._toast_timer.stop()
        if not hasattr(self, "_toast") or self._toast.isHidden():
            return
        if not self._should_animate_toast():
            self._hide_copy_toast_immediately()
            return
        self._fade_toast(0.0, self._TOAST_FADE_OUT_MS, self._on_toast_faded_out)

    def _hide_copy_toast_immediately(self) -> None:
        """立即隐藏提示并复位不透明度（切文件/清空/动画关闭路径）。"""
        self._stop_toast_fade()
        if not hasattr(self, "_toast"):
            return
        self._toast.hide()
        self._toast_effect.setOpacity(0.0)

    def _on_toast_faded_out(self) -> None:
        """淡出完成：隐藏提示并复位不透明度（供下次淡入使用）。"""
        self._stop_toast_fade()
        self._toast.hide()
        self._toast_effect.setOpacity(0.0)

    def _position_toast(self) -> None:
        """图标 + 文案整组在面板底部水平居中。"""
        # 用 isHidden() 而非 isVisible()：面板本身尚未 show() 时子控件
        # isVisible() 恒为 False，会把首次定位整段跳过（离屏测试亦如此）。
        if self._toast.isHidden():
            return
        self._toast.adjustSize()
        x = max(0, (self.width() - self._toast.width()) // 2)
        y = max(0, self.height() - self._toast.height() - 8)
        self._toast.move(x, y)

    # ------------------------------------------------------------------
    # 悬浮滚动条
    # ------------------------------------------------------------------

    def _on_native_range_changed(self, minimum: int, maximum: int) -> None:
        self._float_bar.setRange(minimum, maximum)
        self._float_bar.setPageStep(self._native_vbar.pageStep())
        self._float_bar.setSingleStep(1)
        self._float_bar.setValue(self._native_vbar.value())
        self._float_bar.setVisible(maximum > minimum)
        self._position_float_bar()

    def _on_native_value_changed(self, value: int) -> None:
        self._float_bar.setValue(value)

    def _on_float_value_changed(self, value: int) -> None:
        self._native_vbar.setValue(value)

    def _position_float_bar(self) -> None:
        viewport = self._scroll_area.viewport()
        if viewport is None:
            return
        origin = viewport.mapTo(self, QPoint(0, 0))
        inset = max(int(self._canvas.PAD_TOP * 1.0 / 2), 2)
        x = origin.x() + viewport.width() - self._float_bar.width()
        y = origin.y() + inset
        self._float_bar.setGeometry(
            x, y, self._float_bar.width(), max(0, viewport.height() - inset)
        )
        self._float_bar.raise_()
        if hasattr(self, "_toast"):
            self._toast.raise_()

    def eventFilter(self, obj, event) -> bool:  # noqa: N802
        if obj is self._scroll_area and event.type() == QEvent.Resize:
            self._position_float_bar()
        return super().eventFilter(obj, event)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        QTimer.singleShot(0, self._position_float_bar)

    # ------------------------------------------------------------------
    # Ctrl+左键点击文件路径 → 在资源管理器中打开并选中
    # ------------------------------------------------------------------

    @staticmethod
    def _open_in_explorer(path: str) -> None:
        target = os.path.abspath(path)
        if not os.path.exists(target):
            return
        try:
            if sys.platform == "win32":
                import subprocess
                subprocess.Popen(
                    ["explorer", "/select,", os.path.normpath(target)],
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                )
            else:
                directory = os.path.dirname(target)
                if sys.platform == "darwin":
                    os.system(f'open "{directory}"')  # noqa: S605
                else:
                    os.system(f'xdg-open "{directory}"')  # noqa: S605
        except Exception as exc:  # noqa: BLE001
            from sopeek.utils.app_logger import error
            error(f"[FileInfoPanel] 在资源管理器中打开失败: {exc}")

    # ------------------------------------------------------------------
    # 复制全部 / 主题
    # ------------------------------------------------------------------

    def _copy_all(self) -> None:
        """复制当前文件的全部信息（右键单击信息区触发），并提示已复制。"""
        if self._file_info is None:
            return
        lines = ["文件信息", "=" * 20]
        lines.append(f"文件名: {self._summary['name']}")
        lines.append(f"文件路径: {self._summary['path']}")
        for label, value in self._rows:
            lines.append(f"{label}: {value}")
        if self._detail["status"] == "done":
            for label, value in self._detail["rows"]:
                lines.append(f"{label}: {value}")
            for label, value in (self._detail["exif_common"] + self._detail["exif_more"]):
                lines.append(f"{label}: {value}")
        if self._hash["status"] == "done":
            for label in self._HASH_LABELS:
                lines.append(f"{label}: {self._hash['values'].get(label, fis.UNAVAILABLE)}")
        elif self._expanded and self._hash["status"] == "loading":
            # 哈希正在计算：明确标注，避免用户误以为复制漏项
            lines.append("哈希值: （计算中）")
        QApplication.clipboard().setText("\n".join(lines))
        self._show_copy_toast("已复制全部信息")

    def _on_theme_changed(self, _theme: str) -> None:
        if hasattr(self, "_toast_label"):
            self._apply_toast_style()
            self._position_toast()
        self._sync_canvas()

    def resizeEvent(self, event) -> None:  # noqa: N802
        super().resizeEvent(event)
        QTimer.singleShot(0, self._position_float_bar)
        QTimer.singleShot(0, self._position_toast)
