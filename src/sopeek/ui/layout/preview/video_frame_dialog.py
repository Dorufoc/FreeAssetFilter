#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""视频静帧提取成功导出弹窗（复用 StyledDialog / StyledToggle / StyledCheckbox / StyledButton）。"""

from __future__ import annotations

import os
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from PySide6.QtCore import QRectF, Qt, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPaintEvent
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

from components.styled_checkbox import StyledCheckbox
from components.styled_dialog import FOOTER_RIGHT, StyledDialog
from components.styled_toggle import StyledToggle
from sopeek.services.video_frame_service import (
    FrameInfoField,
    FrameInfoOptions,
    VideoFrameMetadata,
    build_available_fields,
    compose_frame_with_info_bar,
    format_filename_timestamp,
    sample_bottom_bar_palette,
)
from sopeek.ui.theme.app_stylesheet import register_widget_qss
from sopeek.utils.app_logger import warning
from theme import tm


class _CenteredPreviewWidget(QWidget):
    """无边框等比居中静帧预览画布（严格按实际几何居中，免疫 DPR 与边距偏移）。"""

    def __init__(self, parent: Optional[QWidget] = None) -> None:
        super().__init__(parent)
        self._image: QImage = QImage()
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)

    def set_image(self, image: QImage) -> None:
        """设置待绘制的静帧图像并触发重绘。"""
        self._image = image if image is not None else QImage()
        self.update()

    def target_draw_rect(self) -> QRectF:
        """计算当前图像在控件区域内等比居中后的逻辑绘制矩形。"""
        if self._image.isNull() or self._image.width() <= 0 or self._image.height() <= 0:
            return QRectF()
        cw = float(self.width())
        ch = float(self.height())
        if cw <= 0.0 or ch <= 0.0:
            return QRectF()
        iw = float(self._image.width())
        ih = float(self._image.height())
        scale = min(cw / iw, ch / ih)
        dw = iw * scale
        dh = ih * scale
        return QRectF((cw - dw) / 2.0, (ch - dh) / 2.0, dw, dh)

    def paintEvent(self, _event: QPaintEvent) -> None:
        rect = self.target_draw_rect()
        if rect.isEmpty():
            return
        painter = QPainter(self)
        try:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing, True)
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform, True)
            painter.drawImage(rect, self._image)
        finally:
            painter.end()


class VideoFrameExportDialog(StyledDialog):
    """视频静帧提取成功弹窗：预览、开关、动态勾选项、复制并关闭与另存为。

    Signals:
        copied_to_clipboard: 已把当前合成图像写入系统剪贴板并即将自动关闭弹窗。
        saved_to_file: 已将图像保存到指定路径（携带文件路径）。
    """

    copied_to_clipboard = Signal()
    saved_to_file = Signal(str)

    #: 预览区最大展示高度（避免 4K 或竖屏视频撑爆弹窗高度）。
    _PREVIEW_MAX_H: int = 300
    #: 预览区最大展示宽度（匹配 ``SIZE_CONFIG["lg"] = 560`` 扣除 24×2 内边距）。
    _PREVIEW_MAX_W: int = 512

    def __init__(
        self,
        source_image: QImage,
        metadata: VideoFrameMetadata,
        *,
        subtitled_image: Optional[QImage] = None,
        pref_mode: str = "remember",
        initial_prefs: Optional[Dict[str, Any]] = None,
        on_prefs_changed: Optional[Callable[[Dict[str, Any]], None]] = None,
        parent: Optional[QWidget] = None,
        animate: bool = True,
    ) -> None:
        self._source_image: QImage = source_image.copy() if not source_image.isNull() else QImage()
        self._subtitled_image: Optional[QImage] = (
            subtitled_image.copy()
            if (subtitled_image is not None and not subtitled_image.isNull())
            else None
        )
        self._has_subtitle: bool = self._subtitled_image is not None
        self._metadata = metadata
        self._captured_at: datetime = datetime.now()
        self._pref_mode = pref_mode if pref_mode in ("remember", "reset") else "remember"
        self._on_prefs_changed = on_prefs_changed
        self._prefs_saved = False

        # 解析初始偏好："reset" 模式始终默认开启并全选
        show_info_bar = True
        unchecked_keys: set[str] = set()
        if self._pref_mode == "remember" and isinstance(initial_prefs, dict):
            raw_show = initial_prefs.get("show_info_bar", True)
            if isinstance(raw_show, bool):
                show_info_bar = raw_show
            raw_unchecked = initial_prefs.get("unchecked_keys", [])
            if isinstance(raw_unchecked, list):
                unchecked_keys = {str(k) for k in raw_unchecked if isinstance(k, str)}

        self._fields: List[FrameInfoField] = build_available_fields(metadata)
        self._checkboxes: Dict[str, StyledCheckbox] = {}
        self._current_image: QImage = self._source_image

        # 构建主体内容区
        body = QWidget()
        register_widget_qss(body, "background: transparent; border: none;")
        body_layout = QVBoxLayout(body)
        body_layout.setContentsMargins(0, 0, 0, 0)
        body_layout.setSpacing(10)
        body_layout.setAlignment(Qt.AlignmentFlag.AlignTop)

        # 1) 无边框等比居中实时预览画布
        self._preview_widget = _CenteredPreviewWidget(body)
        self._preview_widget.setFixedHeight(self._PREVIEW_MAX_H)
        body_layout.addWidget(self._preview_widget)

        # 2) 按需反馈行（仅在保存成功/失败时显示，不再展示分辨率变化文本）
        self._status_label = QLabel(body)
        self._status_label.setWordWrap(True)
        self._status_label.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        register_widget_qss(
            self._status_label,
            f"color: {tm.qss_color(tm.text_secondary)}; font-size: 12px; background: transparent;",
        )
        self._status_label.setVisible(False)
        body_layout.addWidget(self._status_label)

        # 3) 压制字幕开关行（默认隐藏，仅当前视频已加载字幕时显示，且默认关闭）
        self._subtitle_row = QWidget(body)
        self._subtitle_row.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        register_widget_qss(self._subtitle_row, "background: transparent; border: none;")
        subtitle_layout = QHBoxLayout(self._subtitle_row)
        subtitle_layout.setContentsMargins(0, 2, 0, 2)
        subtitle_layout.setSpacing(10)

        subtitle_label = QLabel("压制字幕", self._subtitle_row)
        subtitle_label.setToolTip("按原始字幕样式与特效将当前字幕压制到截图")
        register_widget_qss(
            subtitle_label,
            f"color: {tm.qss_color(tm.text)}; font-size: 13px; font-weight: 500; background: transparent;",
        )
        subtitle_layout.addWidget(subtitle_label)
        subtitle_layout.addStretch(1)

        self._subtitle_toggle = StyledToggle(
            checked=False,
            size="sm",
            parent=self._subtitle_row,
        )
        self._subtitle_toggle.toggled.connect(self._on_subtitle_toggle_changed)
        subtitle_layout.addWidget(self._subtitle_toggle)
        self._subtitle_row.setVisible(self._has_subtitle)
        body_layout.addWidget(self._subtitle_row)

        # 4) 附加视频信息栏开关行（严格位于底部操作按钮上方）
        toggle_row = QWidget(body)
        toggle_row.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        register_widget_qss(toggle_row, "background: transparent; border: none;")
        toggle_layout = QHBoxLayout(toggle_row)
        toggle_layout.setContentsMargins(0, 2, 0, 2)
        toggle_layout.setSpacing(10)

        toggle_label = QLabel("附加视频信息栏", toggle_row)
        register_widget_qss(
            toggle_label,
            f"color: {tm.qss_color(tm.text)}; font-size: 13px; font-weight: 500; background: transparent;",
        )
        toggle_layout.addWidget(toggle_label)
        toggle_layout.addStretch(1)

        self._info_toggle = StyledToggle(checked=show_info_bar, size="sm", parent=toggle_row)
        self._info_toggle.toggled.connect(self._on_info_toggle_changed)
        toggle_layout.addWidget(self._info_toggle)
        body_layout.addWidget(toggle_row)

        # 4) 动态勾选项面板（仅开关开启时显示）
        self._options_panel = QFrame(body)
        self._options_panel.setObjectName("VideoFrameOptionsPanel")
        self._options_panel.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed
        )
        register_widget_qss(
            self._options_panel,
            f"""
            QFrame#VideoFrameOptionsPanel {{
                background-color: {tm.qss_color(tm.alpha_of(tm.fill, 45) if tm.is_dark_theme() else tm.subtle_fill)};
                border: 1px solid {tm.qss_color(tm.alpha_of(tm.card_border, 70) if tm.is_dark_theme() else tm.card_border)};
                border-radius: 8px;
            }}
            """,
        )
        grid = QGridLayout(self._options_panel)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(14)
        grid.setVerticalSpacing(6)

        cols = 2
        for idx, item in enumerate(self._fields):
            checked = item.default_checked and (item.key not in unchecked_keys)
            cb = StyledCheckbox(
                checked=checked,
                size="sm",
                text=item.label,
                parent=self._options_panel,
            )
            cb.setToolTip(f"{item.label}: {item.value}")
            cb.toggled.connect(self._on_field_toggled)
            self._checkboxes[item.key] = cb
            grid.addWidget(cb, idx // cols, idx % cols)

        self._options_panel.setVisible(show_info_bar and bool(self._fields))
        body_layout.addWidget(self._options_panel)

        super().__init__(
            size="lg",
            dialog_type="success",
            title="静帧提取成功",
            body_widget=body,
            footer_type=FOOTER_RIGHT,
            show_close=True,
            animate=animate,
            parent=parent,
            modal=True,
        )

        # 底部操作按钮：另存为 + 复制到剪切板
        self._save_btn = self.add_footer_button("另存为…", variant="secondary")
        self._save_btn.clicked.connect(self._on_save_clicked)

        self._copy_btn = self.add_footer_button("复制到剪切板", variant="primary")
        self._copy_btn.clicked.connect(self._on_copy_clicked)

        self.closing.connect(self._on_dialog_closing)

        # 初始渲染
        self._rebuild_preview()

    # ── 公共查询 ────────────────────────────────────────────────────

    def current_output_image(self) -> QImage:
        """返回当前合成后的全分辨率输出图像。"""
        return self._current_image

    def current_prefs(self) -> Dict[str, Any]:
        """返回当前开关与未勾选字段偏好快照。"""
        unchecked = [
            key for key, cb in self._checkboxes.items() if not cb.checked
        ]
        return {
            "show_info_bar": bool(self._info_toggle.checked),
            "unchecked_keys": unchecked,
        }

    def selected_keys(self) -> Tuple[str, ...]:
        """返回当前被勾选的字段键元组。"""
        return tuple(key for key, cb in self._checkboxes.items() if cb.checked)

    # ── 交互处理 ────────────────────────────────────────────────────

    def _on_subtitle_toggle_changed(self, _checked: bool) -> None:
        """切换是否将按原始样式渲染的字幕压制到截图中。"""
        self._rebuild_preview()

    def _on_info_toggle_changed(self, checked: bool) -> None:
        self._options_panel.setVisible(bool(checked) and bool(self._fields))
        self._rebuild_preview()
        if self.isVisible():
            self.remeasure(anchor_top=True)

    def _on_field_toggled(self, _checked: bool) -> None:
        self._rebuild_preview()

    def _active_base_image(self) -> QImage:
        """返回当前选择的底图（开启压制字幕且存在字幕帧时取原生字幕渲染帧）。"""
        if (
            self._has_subtitle
            and self._subtitle_toggle.checked
            and self._subtitled_image is not None
        ):
            return self._subtitled_image
        return self._source_image

    def _rebuild_preview(self) -> None:
        """按当前开关和勾选项重新合成全分辨率输出并刷新缩略预览。"""
        options = FrameInfoOptions(
            show_info_bar=bool(self._info_toggle.checked),
            selected_keys=self.selected_keys(),
        )
        accent = QColor(tm.accent) if tm.accent.isValid() else None
        composed = compose_frame_with_info_bar(
            self._active_base_image(),
            self._metadata,
            options,
            accent_color=accent,
            palette_source=self._source_image,
        )
        self._current_image = composed
        self._preview_widget.set_image(composed)

    def _show_feedback(self, text: str, *, is_error: bool = False) -> None:
        """按需显示保存结果或错误反馈行。"""
        color = tm.qss_color(tm.danger if is_error else tm.accent_text)
        self._status_label.setText(text)
        register_widget_qss(
            self._status_label,
            f"color: {color}; font-size: 12px; background: transparent;",
        )
        was_visible = self._status_label.isVisible()
        self._status_label.setVisible(bool(text))
        if self.isVisible() and was_visible != bool(text):
            self.remeasure(anchor_top=True)

    def _persist_prefs_if_needed(self) -> None:
        if self._prefs_saved or self._pref_mode != "remember":
            return
        self._prefs_saved = True
        if callable(self._on_prefs_changed):
            try:
                self._on_prefs_changed(self.current_prefs())
            except Exception as exc:  # noqa: BLE001
                warning(f"保存静帧导出偏好失败: {exc}")

    def _on_dialog_closing(self, _result: int) -> None:
        self._persist_prefs_if_needed()

    def _on_copy_clicked(self) -> None:
        """复制到系统剪贴板并自动关闭弹窗。"""
        clipboard = QApplication.clipboard()
        if clipboard is not None and not self._current_image.isNull():
            clipboard.setImage(self._current_image)
        self._persist_prefs_if_needed()
        self.copied_to_clipboard.emit()
        self.close_dialog(1)

    def _default_save_path(self) -> str:
        """生成默认导出文件名（``<视频名>_<MM-SS>_<YYYYMMDD_HHMMSS>.png``）。

        同时包含文件名、视频定位点时间与截取日期时间，避免重名意外覆盖；
        若同秒内仍存在同名文件，则自动追加序号后缀。
        """
        src = Path(self._metadata.file_path) if self._metadata.file_path else Path("frame.mp4")
        stem = src.stem or "frame"
        ts = format_filename_timestamp(self._metadata.position_seconds)
        captured_str = self._captured_at.strftime("%Y%m%d_%H%M%S")
        parent_dir = str(src.parent) if self._metadata.file_path and src.parent.exists() else ""
        base_name = f"{stem}_{ts}_{captured_str}"
        candidate = (
            os.path.join(parent_dir, f"{base_name}.png")
            if parent_dir
            else f"{base_name}.png"
        )
        seq = 1
        while parent_dir and os.path.exists(candidate):
            candidate = os.path.join(parent_dir, f"{base_name}_{seq}.png")
            seq += 1
        return candidate

    def _on_save_clicked(self) -> None:
        """另存为 PNG / JPEG 文件。"""
        if self._current_image.isNull():
            return
        target_path, selected_filter = QFileDialog.getSaveFileName(
            self,
            "另存为图片",
            self._default_save_path(),
            "PNG 图像 (*.png);;JPEG 图像 (*.jpg *.jpeg)",
        )
        if not target_path:
            return
        ext = Path(target_path).suffix.lower()
        if not ext:
            if "JPEG" in selected_filter:
                target_path += ".jpg"
                ext = ".jpg"
            else:
                target_path += ".png"
                ext = ".png"

        try:
            if ext in (".jpg", ".jpeg"):
                palette = sample_bottom_bar_palette(self._source_image)
                rgb = QImage(self._current_image.size(), QImage.Format.Format_RGB888)
                rgb.fill(palette.bg)
                painter = QPainter(rgb)
                try:
                    painter.drawImage(0, 0, self._current_image)
                finally:
                    painter.end()
                ok = rgb.save(target_path, "JPEG", 95)
            else:
                ok = self._current_image.save(target_path, "PNG")
        except Exception as exc:  # noqa: BLE001
            warning(f"保存静帧失败: {exc}")
            ok = False

        if ok:
            self._persist_prefs_if_needed()
            self._show_feedback(f"已保存：{Path(target_path).name}")
            self.saved_to_file.emit(target_path)
        else:
            self._show_feedback("保存失败，请检查目标路径与写入权限", is_error=True)
