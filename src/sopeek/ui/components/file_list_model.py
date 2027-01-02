#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Sopeek v1.0

Copyright (c) 2026 Dorufoc <dorufoc@outlook.com>

协议说明：本软件基于 AGPL-3.0 协议开源
1. 个人非商业使用：需保留本注释及开发者署名；

项目地址：https://github.com/Dorufoc/Sopeek
许可协议：https://github.com/Dorufoc/Sopeek/blob/main/LICENSE

轻量文件列表数据模型
继承 QAbstractListModel，提供 10 个自定义角色和 O(1) 路径→行号索引。
"""

from typing import Any, Dict, List, Optional, Set

from PySide6.QtCore import QAbstractListModel, QModelIndex, QSize, Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from sopeek.services.file_icon_manager import FileIconManager
from sopeek.ui.components.file_card_core import format_card_tooltip
from sopeek.utils.app_logger import debug

# ── 自定义角色 ──────────────────────────────────────────────────────────────

# 角色值从 Qt.UserRole + 1 开始递增
FileNameRole: int = Qt.ItemDataRole.UserRole + 1
FilePathRole: int = Qt.ItemDataRole.UserRole + 2
IsDirRole: int = Qt.ItemDataRole.UserRole + 3
FileSizeRole: int = Qt.ItemDataRole.UserRole + 4
ModifiedRole: int = Qt.ItemDataRole.UserRole + 5
CreatedRole: int = Qt.ItemDataRole.UserRole + 6
SuffixRole: int = Qt.ItemDataRole.UserRole + 7
IsSelectedRole: int = Qt.ItemDataRole.UserRole + 8
IsPreviewingRole: int = Qt.ItemDataRole.UserRole + 9
IconPixmapRole: int = Qt.ItemDataRole.UserRole + 10
CardWidthRole: int = Qt.ItemDataRole.UserRole + 11
GridOffsetRole: int = Qt.ItemDataRole.UserRole + 12
IsDriveRole: int = Qt.ItemDataRole.UserRole + 13
DriveUsageRole: int = Qt.ItemDataRole.UserRole + 14
SizeCalculatingRole: int = Qt.ItemDataRole.UserRole + 15
HasThumbnailRole: int = Qt.ItemDataRole.UserRole + 16
TypeIconPixmapRole: int = Qt.ItemDataRole.UserRole + 17


DEFAULT_ICON_SIZE: int = 48
HIGH_RES_ICON_SIZE: int = 96
ICON_SIZE_TIERS: tuple[int, ...] = (DEFAULT_ICON_SIZE, HIGH_RES_ICON_SIZE)


def resolve_icon_size_tier(card_scale: float) -> int:
    """按卡片缩放比例选择图标渲染分辨率档位（阶梯缓存，避免放大模糊）。

    - ``scale <= 1.0``：``48`` px 逻辑尺寸（匹配默认 ``media_size=44 × 1.10 = 48``）；
    - ``scale > 1.0``：``96`` px 逻辑尺寸（匹配最大 ``2.0`` 倍缩放 ``88 × 1.10 = 96``，
      在 ``(1.0, 2.0]`` 区间内只向下缩或 1:1 渲染，保持清晰且只多占一档缓存）。
    """
    return HIGH_RES_ICON_SIZE if card_scale > 1.0 + 1e-9 else DEFAULT_ICON_SIZE


class FileListModel(QAbstractListModel):
    """    轻量文件列表数据模型。

    提供 14 个自定义角色用于视图数据访问，维护 O(1) 路径→行号索引。
    不包含异步加载、缓存池或后台线程逻辑。

    角色列表：
        FileNameRole (str):      文件名
        FilePathRole (str):      完整路径
        IsDirRole (bool):       是否目录
        FileSizeRole (int):     文件大小（字节）
        ModifiedRole (str):     修改时间（格式化）
        CreatedRole (str):      创建时间（格式化）
        SuffixRole (str):       后缀（小写，无点号）
        IsSelectedRole (bool):  是否选中
        IsPreviewingRole (bool): 是否正在预览
        IconPixmapRole (QPixmap): 文件图标
        CardWidthRole (int):    卡片动态宽度
        GridOffsetRole (int):   卡片网格水平偏移量（用于居中）
        IsDriveRole (bool):     是否为 All 视图中的盘符条目
        DriveUsageRole (float | None): 盘符空间占用率，未知时为 None
        SizeCalculatingRole (bool):    文件夹体积是否正在异步计算中
    """

    def __init__(self, parent: Optional[object] = None) -> None:
        """初始化 FileListModel。

        Args:
            parent: 父对象，通常为 QObject。
        """
        super().__init__(parent)
        self._files: List[Dict[str, Any]] = []
        self._path_to_row: Dict[str, int] = {}
        self._card_width: int = 180
        self._card_height: int = 100
        self._grid_offset_x: int = 0
        self._icon_size: int = DEFAULT_ICON_SIZE
        FileIconManager().system_icon_loaded.connect(self._on_system_icon_loaded)
        FileIconManager().thumbnail_loaded.connect(self._on_thumbnail_loaded)

    # ── 公共方法 ────────────────────────────────────────────────────────────

    def set_files(self, file_list: List[Dict[str, Any]]) -> None:
        """设置文件列表，替换现有数据。

        使用 beginResetModel/endResetModel 安全重置模型。
        每个文件信息字典应包含以下键：
            name (str):     文件名
            path (str):     完整路径
            is_dir (bool):  是否目录
            size (int):     文件大小（字节）
            modified (str): 修改时间（格式化）
            created (str):  创建时间（格式化）
            suffix (str):   后缀（小写，无点号）

        Args:
            file_list: 文件信息字典列表。
        """
        self.beginResetModel()
        self._files = [self._build_row(info) for info in file_list]
        self._rebuild_path_index()
        self.endResetModel()

    def append_files(self, entries: List[Dict[str, Any]]) -> None:
        """在列表尾部追加文件条目（增量插入，不重置模型）。

        用于渐进式（流式）目录加载：首帧落地后，后续批次以
        ``beginInsertRows``/``endInsertRows`` 增量追加，既不丢失已生成
        的卡片状态，也不触发整表重置带来的闪烁。空列表直接返回。

        Args:
            entries: 待追加的文件信息字典列表（键与 ``set_files`` 一致）。
        """
        if not entries:
            return
        first: int = len(self._files)
        last: int = first + len(entries) - 1
        self.beginInsertRows(QModelIndex(), first, last)
        for offset, info in enumerate(entries):
            entry = self._build_row(info)
            self._files.append(entry)
            path = entry.get("path", "")
            if path:
                self._path_to_row[path] = first + offset
        self.endInsertRows()

    def apply_order(self, ordered_paths: List[str]) -> None:
        """按给定路径顺序就地重排模型（复用现有条目对象，不重建字典）。

        用于流式加载收尾：目录扫描完成、最终排序确定后，把增量追加的
        条目一次性重排到正确顺序。复用现有字典对象可保留缓存状态
        （如已生成图标/选中/预览态）；路径顺序与当前一致时直接返回，
        不发射 ``layoutChanged``。

        Args:
            ordered_paths: 目标路径顺序；未覆盖的现有条目追加到末尾
                （防御：路径缺失/重复时不丢数据）。
        """
        if not ordered_paths:
            return
        by_path: Dict[str, Dict[str, Any]] = {e["path"]: e for e in self._files}
        new_files: List[Dict[str, Any]] = [
            by_path[p] for p in ordered_paths if p in by_path
        ]
        covered: Set[str] = {e["path"] for e in new_files}
        for entry in self._files:
            if entry.get("path", "") not in covered:
                new_files.append(entry)
        if [e.get("path", "") for e in new_files] == [
            e.get("path", "") for e in self._files
        ]:
            return
        self.layoutAboutToBeChanged.emit()
        self._files = new_files
        self._rebuild_path_index()
        self.layoutChanged.emit()

    def get_row(self, file_path: str) -> int:
        """获取指定文件路径对应的行号。

        使用字典索引实现 O(1) 查找。

        Args:
            file_path: 文件完整路径。

        Returns:
            行号（0-based），如果路径不存在则返回 -1。
        """
        return self._path_to_row.get(file_path, -1)

    def toggle_selected(self, file_path: str) -> bool:
        """切换指定文件的选中状态。

        Args:
            file_path: 文件完整路径。

        Returns:
            切换后的选中状态（True 为选中，False 为未选中）。
            如果路径不存在则返回 False。
        """
        row = self.get_row(file_path)
        if row < 0:
            return False
        new_state = not self._files[row].get("is_selected", False)
        self._files[row]["is_selected"] = new_state
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx, [IsSelectedRole])
        return new_state

    def set_selected(self, file_path: str, is_selected: bool) -> bool:
        """设置指定文件的选中状态。

        Args:
            file_path: 文件完整路径。
            is_selected: 目标选中状态。

        Returns:
            如果路径存在且状态已更新则返回 True，否则返回 False。
        """
        row = self.get_row(file_path)
        if row < 0:
            return False
        if self._files[row].get("is_selected", False) != is_selected:
            self._files[row]["is_selected"] = is_selected
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [IsSelectedRole])
        return True

    def get_selected_files(self) -> List[str]:
        """获取所有选中文件的路径列表。

        Returns:
            选中文件的完整路径列表。
        """
        return [f["path"] for f in self._files if f.get("is_selected", False)]

    def get_selected_rows(self) -> set:
        """获取所有选中文件的行号集合。

        Returns:
            选中文件的 0-based 行号集合。
        """
        return {row for row, f in enumerate(self._files) if f.get("is_selected", False)}

    def set_rows_selected(self, rows, selected: bool) -> None:
        """批量设置多行选中状态，只发射一次 dataChanged（批量操作场景）。

        Args:
            rows: 待更新的行号集合（超出范围的行自动忽略）。
            selected: 目标选中状态。
        """
        if not rows:
            return
        min_row: Optional[int] = None
        max_row: Optional[int] = None
        for row in rows:
            if 0 <= row < len(self._files) and self._files[row].get("is_selected", False) != selected:
                self._files[row]["is_selected"] = selected
                if min_row is None or row < min_row:
                    min_row = row
                if max_row is None or row > max_row:
                    max_row = row
        if min_row is not None and max_row is not None:
            top = self.index(min_row, 0)
            bottom = self.index(max_row, 0)
            self.dataChanged.emit(top, bottom, [IsSelectedRole])

    def set_folder_size(
        self,
        file_path: str,
        size: Optional[int],
        calculating: bool = False,
    ) -> bool:
        """更新指定文件夹的体积与计算中状态（仅失效该行相关角色）。

        Args:
            file_path: 文件夹完整路径。
            size: 计算得到的字节数；``None`` 表示未知或计算失败/尚未得出。
            calculating: 是否仍处于计算中状态。

        Returns:
            找到对应行返回 True，否则返回 False。
        """
        row = self.get_row(file_path)
        if row < 0:
            return False
        entry = self._files[row]
        new_calc = bool(calculating)
        changed_roles: List[int] = []
        if entry.get("size") != size:
            entry["size"] = size
            changed_roles.append(FileSizeRole)
        if bool(entry.get("size_calculating", False)) != new_calc:
            entry["size_calculating"] = new_calc
            changed_roles.append(SizeCalculatingRole)
        if changed_roles:
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, changed_roles)
        return True

    def clear(self) -> None:
        """清空文件列表和路径索引。"""
        self.beginResetModel()
        self._files.clear()
        self._path_to_row.clear()
        self.endResetModel()

    def set_card_width(self, width: int, height: int) -> None:
        """更新卡片尺寸并通知视图刷新。

        Args:
            width: 卡片宽度。
            height: 卡片高度。
        """
        if self._card_width == width and self._card_height == height:
            return
        self._card_width = width
        self._card_height = height
        if self.rowCount() > 0:
            top = self.index(0, 0)
            bottom = self.index(self.rowCount() - 1, 0)
            self.dataChanged.emit(top, bottom, [CardWidthRole])

    def set_grid_offset_x(self, offset: int) -> None:
        """设置卡片网格水平偏移量，用于整体居中。

        Args:
            offset: 水平偏移像素值。
        """
        if self._grid_offset_x == offset:
            return
        self._grid_offset_x = offset
        if self.rowCount() > 0:
            top = self.index(0, 0)
            bottom = self.index(self.rowCount() - 1, 0)
            self.dataChanged.emit(top, bottom, [GridOffsetRole])

    def update_geometry(self, card_width: int, card_height: int) -> None:
        """兼容接口：委托给 set_card_width。"""
        self.set_card_width(card_width, card_height)

    def set_icon_size(self, icon_size: int) -> None:
        """切换图标渲染分辨率档位并在变化时通知视图刷新图标。

        Args:
            icon_size: 目标图标逻辑尺寸（像素，须为正整数）。
        """
        target = max(1, int(icon_size))
        if self._icon_size == target:
            return
        self._icon_size = target
        if self.rowCount() > 0:
            top = self.index(0, 0)
            bottom = self.index(self.rowCount() - 1, 0)
            self.dataChanged.emit(top, bottom, [IconPixmapRole])

    def update_theme(self) -> None:
        """主题变更时刷新所有图标。

        清空 FileIconManager 缓存（主题色敏感的缓存键会触发重新生成），
        然后发射 dataChanged 让视图重新请求图标。
        """
        FileIconManager().clear_cache()
        if self.rowCount() > 0:
            top = self.index(0, 0)
            bottom = self.index(self.rowCount() - 1, 0)
            self.dataChanged.emit(top, bottom, [IconPixmapRole])

    def emit_icon_changed(self, file_paths: List[str]) -> None:
        """批量刷新指定文件行的图标（IconPixmapRole）。

        缩略图生成完成后的显示回填入口：对仍存在于模型中的路径发射
        dataChanged（IconPixmapRole）触发委托重新取图；已从模型移除的
        路径（目录已切换场景）静默跳过。

        Args:
            file_paths: 需要刷新图标的文件路径列表。
        """
        for file_path in file_paths:
            row = self.get_row(file_path)
            if row < 0:
                continue
            idx = self.index(row, 0)
            self.dataChanged.emit(idx, idx, [IconPixmapRole])

    def get_file_info(self, index: QModelIndex) -> Dict[str, Any]:
        """获取索引对应的文件信息字典。

        Args:
            index: 模型索引。

        Returns:
            文件信息字典，无效索引返回空字典。
        """
        if not index.isValid() or index.row() >= len(self._files):
            return {}
        return {
            "name": self._files[index.row()].get("name", ""),
            "path": self._files[index.row()].get("path", ""),
            "is_dir": self._files[index.row()].get("is_dir", False),
            "size": self._files[index.row()].get("size", 0),
            "modified": self._files[index.row()].get("modified", ""),
            "created": self._files[index.row()].get("created", ""),
            "suffix": self._files[index.row()].get("suffix", ""),
            "is_selected": self._files[index.row()].get("is_selected", False),
            "is_previewing": self._files[index.row()].get("is_previewing", False),
            "card_width": self._card_width,
            "is_drive": self._files[index.row()].get("is_drive", False),
            "usage_ratio": self._files[index.row()].get("usage_ratio"),
            "size_calculating": bool(self._files[index.row()].get("size_calculating", False)),
        }

    # ── QAbstractListModel 接口 ────────────────────────────────────────────

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:
        """返回模型中的行数。

        Args:
            parent: 父索引（仅有效索引返回 0）。

        Returns:
            文件数量。
        """
        if parent.isValid():
            return 0
        return len(self._files)

    def sizeHint(self) -> QSize:
        """返回模型建议的项尺寸。"""
        return QSize(self._card_width, self._card_height)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        """返回指定索引和角色的数据。

        Args:
            index: 模型索引。
            role: 请求的角色。

        Returns:
            对应角色的数据，无效索引返回 None。
        """
        if not index.isValid() or index.row() >= len(self._files):
            return None

        file_info = self._files[index.row()]

        if role == Qt.ItemDataRole.DisplayRole:
            return file_info.get("name", "")
        if role == Qt.ItemDataRole.ToolTipRole:
            name = file_info.get("name", "")
            is_dir = bool(file_info.get("is_dir", False))
            size_val = file_info.get("size", 0)
            size_text = ""
            if not is_dir and isinstance(size_val, (int, float)) and size_val >= 0:
                if size_val < 1024:
                    size_text = f"{int(size_val)} B"
                elif size_val < 1024 ** 2:
                    size_text = f"{size_val / 1024:.1f} KB"
                elif size_val < 1024 ** 3:
                    size_text = f"{size_val / 1024 ** 2:.1f} MB"
                else:
                    size_text = f"{size_val / 1024 ** 3:.2f} GB"
            modified = str(file_info.get("modified", "") or "")
            return format_card_tooltip(name, size_text, modified)
        if role == FileNameRole:
            return file_info.get("name", "")
        if role == FilePathRole:
            return file_info.get("path", "")
        if role == IsDirRole:
            return file_info.get("is_dir", False)
        if role == FileSizeRole:
            return file_info.get("size", 0)
        if role == ModifiedRole:
            return file_info.get("modified", "")
        if role == CreatedRole:
            return file_info.get("created", "")
        if role == SuffixRole:
            return file_info.get("suffix", "").lower()
        if role == IsSelectedRole:
            return file_info.get("is_selected", False)
        if role == IsPreviewingRole:
            return file_info.get("is_previewing", False)
        if role == IconPixmapRole:
            return self._get_icon_pixmap(file_info)
        if role == CardWidthRole:
            return self._card_width
        if role == GridOffsetRole:
            return self._grid_offset_x
        if role == IsDriveRole:
            return file_info.get("is_drive", False)
        if role == DriveUsageRole:
            return file_info.get("usage_ratio")
        if role == SizeCalculatingRole:
            return bool(file_info.get("size_calculating", False))
        if role == HasThumbnailRole:
            return self._has_thumbnail(file_info)
        if role == TypeIconPixmapRole:
            return self._get_type_icon_pixmap(file_info)

        return None

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        """设置指定索引和角色的数据。

        Args:
            index: 模型索引。
            value: 要设置的值。
            role: 目标角色。

        Returns:
            设置成功返回 True，否则返回 False。
        """
        if not index.isValid() or index.row() >= len(self._files):
            return False

        if role == IsSelectedRole:
            self._files[index.row()]["is_selected"] = bool(value)
            self.dataChanged.emit(index, index, [role])
            return True

        if role == IsPreviewingRole:
            self._files[index.row()]["is_previewing"] = bool(value)
            self.dataChanged.emit(index, index, [role])
            return True

        return False

    def flags(self, index: QModelIndex) -> Qt.ItemFlags:
        """返回指定索引的标志位。

        Args:
            index: 模型索引。

        Returns:
            项目标志位组合。
        """
        if not index.isValid():
            return Qt.NoItemFlags
        return Qt.ItemIsEnabled | Qt.ItemIsSelectable | Qt.ItemIsUserCheckable

    # ── 内部方法 ────────────────────────────────────────────────────────────

    @staticmethod
    def _build_row(info: Dict[str, Any]) -> Dict[str, Any]:
        """从原始条目字典构建模型内部行字典（``set_files``/``append_files`` 共用）。

        统一字段归一化（缺省值、``suffix`` 小写化、``is_drive`` 布尔化，
        以及 ``is_selected``/``is_previewing`` 的初始 False），保证两条写入
        路径产出的行结构逐字段一致。

        Args:
            info: 原始文件信息字典。

        Returns:
            Dict[str, Any]: 模型内部行字典。
        """
        return {
            "name": info.get("name", ""),
            "path": info.get("path", ""),
            "is_dir": info.get("is_dir", False),
            "size": info.get("size", 0),
            "modified": info.get("modified", ""),
            "created": info.get("created", ""),
            "suffix": info.get("suffix", "").lower(),
            "is_drive": bool(info.get("is_drive", False)),
            "usage_ratio": info.get("usage_ratio"),
            "size_calculating": bool(info.get("size_calculating", False)),
            "is_selected": False,
            "is_previewing": False,
        }

    def _rebuild_path_index(self) -> None:
        """重建路径→行号索引，实现 O(1) 查找。"""
        self._path_to_row.clear()
        for row, file_info in enumerate(self._files):
            path = file_info.get("path", "")
            if path:
                self._path_to_row[path] = row

    def _get_icon_pixmap(self, file_info: Dict[str, Any]) -> QPixmap:
        """获取文件图标像素图，委托给 FileIconManager。

        通过 FileIconManager 单例获取 SVG 主题图标，支持：
        - 12 种文件类型的 SVG 图标
        - 缩略图回退（图片/视频）
        - 系统图标异步加载（exe/lnk/url）
        - 双层缓存

        Args:
            file_info: 文件信息字典。

        Returns:
            文件图标 QPixmap。
        """
        if not file_info.get("path", ""):
            return QPixmap()

        icon_size = self._icon_size  # 使用专用图标尺寸（默认 48px，匹配 media_size=52 留出内边距）
        dpr = self._get_device_pixel_ratio()
        return FileIconManager().get_icon_pixmap(file_info, icon_size, dpr)

    def _has_thumbnail(self, file_info: Dict[str, Any]) -> bool:
        """判断指定条目当前是否已加载真实预览缩略图。"""
        if not file_info.get("path", ""):
            return False
        dpr = self._get_device_pixel_ratio()
        return FileIconManager().is_thumbnail_loaded(file_info, self._icon_size, dpr)

    def _get_type_icon_pixmap(self, file_info: Dict[str, Any]) -> QPixmap:
        """获取用于缩略图右下角角标的纯文件类型 SVG 图标。"""
        if not file_info.get("path", ""):
            return QPixmap()
        dpr = self._get_device_pixel_ratio()
        return FileIconManager().get_type_icon_pixmap(file_info, self._icon_size, dpr)

    def _get_device_pixel_ratio(self) -> float:
        """获取设备像素比（优先跟随所属窗口所在屏幕，避免多屏混 DPI 模糊）。

        Returns:
            设备像素比，始终为正数。
        """
        try:
            parent_obj = self.parent()
            if parent_obj is not None and hasattr(parent_obj, "devicePixelRatioF"):
                ratio = float(parent_obj.devicePixelRatioF())
                if ratio > 0:
                    return ratio
            app = QApplication.instance()
            if app:
                active_win = app.activeWindow()
                if active_win is not None and hasattr(active_win, "devicePixelRatioF"):
                    ratio = float(active_win.devicePixelRatioF())
                    if ratio > 0:
                        return ratio
                screen = app.primaryScreen()
                if screen:
                    ratio = float(screen.devicePixelRatio())
                    if ratio > 0:
                        return ratio
        except (RuntimeError, AttributeError, TypeError, ValueError) as exc:
            # 3.1#19：无 QApplication/异常屏环境下取 DPR 失败，预期回退 1.0；debug 留痕。
            debug(f"获取设备像素比失败，回退 1.0：{exc}")
        return 1.0

    def _on_system_icon_loaded(self, file_path: str) -> None:
        """系统图标异步加载完成回调 — 触发对应行的视图刷新。

        当 FileIconManager 完成 .exe/.lnk/.url 文件的系统图标提取后，
        此回调查找对应的行并发射 dataChanged 信号，触发委托重绘。

        Args:
            file_path: 已加载系统图标的文件路径。
        """
        row = self.get_row(file_path)
        if row < 0:
            return
        idx = self.index(row, 0)
        self.dataChanged.emit(idx, idx, [IconPixmapRole])

    def _on_thumbnail_loaded(self, file_path: str) -> None:
        """分层缩略图（系统缓存 / 快抽 / 高清升级）就绪回调。"""
        row = self.get_row(file_path)
        if row < 0:
            return
        idx = self.index(row, 0)
        self.dataChanged.emit(
            idx, idx, [IconPixmapRole, HasThumbnailRole, TypeIconPixmapRole]
        )