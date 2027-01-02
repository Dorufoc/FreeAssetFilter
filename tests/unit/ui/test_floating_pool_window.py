# -*- coding: utf-8 -*-
"""FloatingPoolWindow 与 Win10/11 原生 DWM 亚克力封装单元测试。"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

import pytest
from PySide6.QtCore import QEvent, QMimeData, QPoint, QRectF, Qt, QUrl
from PySide6.QtGui import QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import QApplication

from sopeek.ui.components.styled_badge import StyledBadge
from sopeek.ui.components.styled_divider import StyledDivider
from sopeek.ui.components.styled_icon_button import StyledIconButton
from sopeek.ui.components.styled_info_card import StyledInfoCard
from sopeek.ui.components.styled_scroll_area import StyledScrollArea
from sopeek.ui.floating_pool_window import (
    COLLAPSED_SIZE,
    EXPANDED_SIZE,
    FloatingPoolWindow,
    PULSE_SCALE_MAX,
    _CARD_MARGIN,
    _PANEL_RADIUS,
    _PoolItemRow,
)
from sopeek.ui.mica import winapi


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_window(monkeypatch) -> FloatingPoolWindow:
    monkeypatch.setattr(
        "sopeek.ui.floating_pool_window._load_persisted_position",
        lambda: None,
    )
    monkeypatch.setattr(
        "sopeek.ui.floating_pool_window._save_persisted_position",
        lambda payload: None,
    )
    win = FloatingPoolWindow()
    return win


# ── DWM 原生亚克力与圆角区域封装测试 ─────────────────────────────────


def test_rgba_to_abgr_encoding() -> None:
    assert winapi.rgba_to_abgr(0x12, 0x34, 0x56, 0x78) == 0x78563412
    assert winapi.rgba_to_abgr(-10, 300, 0, 255) == 0xFF00FF00


def test_set_window_acrylic_clamps_alpha_and_falls_back(monkeypatch) -> None:
    calls: list[tuple[int, int, int]] = []

    def _fake_set_wca(hwnd, data_ptr):
        data = data_ptr._obj
        policy = winapi._ACCENT_POLICY.from_address(data.Data)
        calls.append((int(hwnd), int(policy.AccentState), int(policy.GradientColor)))
        return 0 if policy.AccentState == winapi.ACCENT_ENABLE_ACRYLICBLURBEHIND else 1

    fake_user32 = MagicMock()
    fake_user32.SetWindowCompositionAttribute = _fake_set_wca

    monkeypatch.setattr(winapi, "IS_WINDOWS", True)
    monkeypatch.setattr(winapi, "_user32", fake_user32)
    monkeypatch.setattr(winapi, "dwm_use_dark_mode", lambda hwnd, dark: True)

    ok = winapi.set_window_acrylic(
        12345, True, tint_rgba=(0x10, 0x20, 0x30, 0), dark=True, fallback_blur=True
    )
    assert ok is True
    assert len(calls) == 2
    assert calls[0][1] == winapi.ACCENT_ENABLE_ACRYLICBLURBEHIND
    # alpha=0 被钳制到 1，防止 Win11 下失效
    assert (calls[0][2] >> 24) == 1
    assert calls[1][1] == winapi.ACCENT_ENABLE_BLURBEHIND

    # 关闭路径
    calls.clear()
    ok_disable = winapi.set_window_acrylic(12345, False)
    assert ok_disable is True
    assert calls == [(12345, winapi.ACCENT_DISABLED, 0)]


def test_set_window_rounded_region_circle_and_cleanup_on_failure(monkeypatch) -> None:
    events: list[tuple] = []
    succeed_flag = [True]

    def _elliptic(x1, y1, x2, y2):
        events.append(("elliptic", x1, y1, x2, y2))
        return 9001

    def _roundrect(x1, y1, x2, y2, w, h):
        events.append(("roundrect", x1, y1, x2, y2, w, h))
        return 9002

    def _delete(hrgn):
        events.append(("delete", hrgn))
        return 1

    def _set_rgn(hwnd, hrgn, redraw):
        events.append(("set_rgn", int(hwnd), hrgn, bool(redraw)))
        return 1 if succeed_flag[0] else 0

    fake_gdi32 = MagicMock()
    fake_gdi32.CreateEllipticRgn = _elliptic
    fake_gdi32.CreateRoundRectRgn = _roundrect
    fake_gdi32.DeleteObject = _delete

    fake_user32 = MagicMock()
    fake_user32.SetWindowRgn = _set_rgn

    monkeypatch.setattr(winapi, "IS_WINDOWS", True)
    monkeypatch.setattr(winapi, "_gdi32", fake_gdi32)
    monkeypatch.setattr(winapi, "_user32", fake_user32)

    # 正圆走 CreateEllipticRgn，成功后绝不 DeleteObject
    assert winapi.set_window_rounded_region(100, 4, 4, 52, 52, 26) is True
    assert events == [("elliptic", 4, 4, 57, 57), ("set_rgn", 100, 9001, True)]

    # 圆角矩形走 CreateRoundRectRgn
    events.clear()
    assert winapi.set_window_rounded_region(100, 6, 6, 284, 372, 12) is True
    assert events == [
        ("roundrect", 6, 6, 291, 379, 24, 24),
        ("set_rgn", 100, 9002, True),
    ]

    # SetWindowRgn 失败时必须释放 hrgn 防止 GDI 句柄泄漏
    events.clear()
    succeed_flag[0] = False
    assert winapi.set_window_rounded_region(100, 6, 6, 284, 372, 12) is False
    assert ("delete", 9002) in events


# ── FloatingPoolWindow Styled 组件复用与视觉/动效回归测试 ───────────────


def test_floating_pool_reuses_styled_components(qapp, monkeypatch) -> None:
    win = _make_window(monkeypatch)
    try:
        assert isinstance(win._count_badge, StyledBadge)
        assert isinstance(win._title_divider, StyledDivider)
        assert isinstance(win._collapse_button, StyledIconButton)
        assert isinstance(win._scroll_area, StyledScrollArea)
        assert win._count_badge.text == "0"
        assert win._count_badge.variant == "outline"
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_expand_collapse_and_radius_curves(qapp, monkeypatch) -> None:
    win = _make_window(monkeypatch)
    try:
        assert not win.is_expanded()
        assert win.size() == COLLAPSED_SIZE

        win.set_expanded(True)
        assert win.is_expanded()
        assert win.width() == EXPANDED_SIZE.width()

        # 验证展开与收拢采用差异化圆角曲线（展开中段更早收紧向 _PANEL_RADIUS）
        win._morph = 0.5
        win._expanded = True
        r_expand = win._card_radius(win._card_rect())
        win._expanded = False
        r_collapse = win._card_radius(win._card_rect())
        assert r_expand < r_collapse
        assert r_expand >= _PANEL_RADIUS

        # 验证无弹性过冲（morph 与缩放严格钳制在预设边界内）
        assert PULSE_SCALE_MAX == 1.0
        win._expanded = True
        win.morphProgress = 1.5
        assert win.morphProgress == 1.0
        card = win._card_rect()
        assert card.left() >= _CARD_MARGIN
        assert card.top() >= _CARD_MARGIN
        assert card.right() <= win.width() - _CARD_MARGIN
        assert card.bottom() <= win.height() - _CARD_MARGIN

        # 验证锚定圆心在展开形变中保持固定角不漂移
        c0 = win._anchored_circle_rect()
        win.morphProgress = 0.3
        c1 = win._anchored_circle_rect()
        assert c0 == c1

        # 收拢回到折叠尺寸
        win.set_expanded(False)
        assert not win.is_expanded()
        assert win.size() == COLLAPSED_SIZE
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_items_update_badge_and_rows(qapp, monkeypatch, tmp_path) -> None:
    win = _make_window(monkeypatch)
    try:
        sample = tmp_path / "demo.txt"
        sample.write_text("hello", encoding="utf-8")
        win.set_items(
            [
                {
                    "path": str(sample),
                    "name": "demo.txt",
                    "display_name": "demo.txt",
                    "size": 5,
                }
            ]
        )
        win._rebuild_list()
        assert len(win._rows) == 1
        assert isinstance(win._rows[0], _PoolItemRow)
        assert isinstance(win._rows[0], StyledInfoCard)
        assert win._count == 1
        assert win._count_badge.text == "1"
        assert win._count_badge.variant == "solid"
        assert win._count_badge.color_variant == "primary"
        assert not win._empty_hint.isVisible()

        # 清空恢复空态与 outline 徽标
        win.set_items([])
        win._rebuild_list()
        assert len(win._rows) == 0
        assert win._count_badge.text == "0"
        assert win._count_badge.variant == "outline"
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_drop_and_drag_out_preserved(qapp, monkeypatch, tmp_path) -> None:
    win = _make_window(monkeypatch)
    try:
        sample = tmp_path / "asset.png"
        sample.write_bytes(b"png")

        added: list[dict] = []
        removed: list[str] = []
        win.add_file_requested.connect(added.append)
        win.remove_file_requested.connect(removed.append)

        mime = QMimeData()
        mime.setUrls([QUrl.fromLocalFile(str(sample))])
        enter_ev = QDragEnterEvent(
            QPoint(10, 10), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
        )
        win.dragEnterEvent(enter_ev)
        assert enter_ev.isAccepted()

        drop_ev = QDropEvent(
            QPoint(10, 10), Qt.CopyAction, mime, Qt.LeftButton, Qt.NoModifier
        )
        win.dropEvent(drop_ev)
        assert len(added) == 1
        assert os.path.normcase(added[0]["path"]) == os.path.normcase(str(sample))
        assert win.is_expanded()

        # 模拟拖出到外部（widgetAt 返回 None → 发射 remove_file_requested）
        win._drag_source_path = str(sample)
        win._on_drag_finished(
            Qt.CopyAction,
            window_at=lambda _pt: None,
            cursor_pos=lambda: QPoint(0, 0),
        )
        assert removed == [str(sample)]
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_acrylic_syncs_region_on_morph(qapp, monkeypatch) -> None:
    win = _make_window(monkeypatch)
    try:
        sync_calls: list[tuple] = []
        destroy_calls: list[bool] = []
        hide_calls: list[bool] = []

        class _FakeBackdrop:
            def __init__(self) -> None:
                self.is_active = False
                self._last_pos_key = None
                self._last_geom_key = None

            def attach(self, host_hwnd: int) -> bool:
                self.is_active = True
                return True

            def sync(self, *args, **kwargs) -> None:
                sync_calls.append((args, kwargs))

            def hide(self) -> None:
                hide_calls.append(True)

            def destroy(self) -> None:
                self.is_active = False
                destroy_calls.append(True)

        monkeypatch.setattr(
            "sopeek.ui.floating_pool_window.is_system_transparency_enabled",
            lambda: True,
        )
        monkeypatch.setattr(
            "sopeek.ui.floating_pool_window.RoundedAcrylicBackdrop",
            _FakeBackdrop,
        )
        monkeypatch.setattr(
            "sopeek.ui.floating_pool_window.window_rect",
            lambda hwnd: (100, 100, win.width(), win.height()),
        )
        monkeypatch.setattr(win, "_native_hwnd", lambda _w: 77777)

        # 模拟在非 offscreen 平台下激活矢量圆角亚克力
        fake_app = MagicMock()
        fake_app.platformName.return_value = "windows"
        monkeypatch.setattr(
            "sopeek.ui.floating_pool_window.QApplication.instance",
            lambda: fake_app,
        )

        assert win._apply_native_acrylic(force=True) is True
        assert win.is_acrylic_active is True
        assert len(sync_calls) == 1
        # 折叠态传入的矢量圆角应为正圆半径（卡片高一半微内缩 0.5px）
        first_args = sync_calls[0][0]
        clip_w, clip_h, clip_r = first_args[7], first_args[8], first_args[9]
        assert abs(clip_w - clip_h) < 1e-3
        assert abs(clip_r - clip_h / 2.0) < 1e-3

        # 展开形变进度变化时同步更新矢量圆角裁剪参数
        win._visual_expanded = True
        win._expanded = True
        win.setFixedSize(EXPANDED_SIZE)
        win.morphProgress = 0.5
        assert len(sync_calls) >= 2
        last_args = sync_calls[-1][0]
        assert last_args[7] > clip_w  # 展开中裁剪宽度增大
        assert last_args[9] < last_args[8] / 2.0  # 圆角向面板圆角收敛

        # 关闭时必须销毁伴生窗口释放资源
        win.close()
        assert destroy_calls == [True]
        assert win.is_acrylic_active is False
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_sync_pos_on_native_move_messages(qapp, monkeypatch) -> None:
    """验证 nativeEvent 在 WM_WINDOWPOSCHANGING / WM_MOVING / WM_WINDOWPOSCHANGED 中零延迟同步位置。"""
    import ctypes
    from ctypes import wintypes

    from sopeek.ui.floating_pool_window import (
        _SWP_NOMOVE,
        _SWP_NOSIZE,
        _SWP_NOZORDER,
        _WINDOWPOS,
        _WM_MOVING,
        _WM_WINDOWPOSCHANGED,
        _WM_WINDOWPOSCHANGING,
    )

    win = _make_window(monkeypatch)
    try:
        pos_calls: list[tuple[int, int, int]] = []

        class _FakeBackdrop:
            def __init__(self) -> None:
                self.is_active = True
                self._last_pos_key = None
                self._last_geom_key = None

            def sync_pos(self, host_hwnd: int, sx: int, sy: int) -> None:
                pos_calls.append((host_hwnd, sx, sy))

            def sync(self, *args, **kwargs) -> None:
                pass

            def hide(self) -> None:
                pass

            def destroy(self) -> None:
                self.is_active = False

        win._acrylic_active = True
        win._acrylic_backdrop = _FakeBackdrop()
        monkeypatch.setattr("sopeek.ui.floating_pool_window.sys.platform", "win32")

        class _VoidPtrLike:
            """模拟 shiboken6.VoidPtr：bool(obj) 为 False，但 int(obj) 返回有效指针地址。"""

            def __init__(self, addr: int) -> None:
                self._addr = addr

            def __bool__(self) -> bool:
                return False

            def __int__(self) -> int:
                return self._addr

        # 跳过 QWidget.nativeEvent，只验证 FloatingPoolWindow 自身的同步逻辑
        monkeypatch.setattr(
            "sopeek.ui.elevated_drop.ElevatedDropFallbackMixin.nativeEvent",
            lambda self, et, msg: (False, 0),
        )

        # 1) WM_WINDOWPOSCHANGING（宿主移动前预先同步）
        wp = _WINDOWPOS(1234, 0, 320, 240, 0, 0, _SWP_NOSIZE | _SWP_NOZORDER)
        msg = wintypes.MSG()
        msg.hWnd = 1234
        msg.message = _WM_WINDOWPOSCHANGING
        msg.lParam = ctypes.addressof(wp)
        win.nativeEvent(b"windows_generic_MSG", _VoidPtrLike(ctypes.addressof(msg)))
        assert pos_calls == [(1234, 320, 240)]

        # 2) WM_MOVING（系统拖动循环）
        rect = wintypes.RECT(400, 300, 464, 364)
        msg.message = _WM_MOVING
        msg.lParam = ctypes.addressof(rect)
        win.nativeEvent(b"windows_generic_MSG", _VoidPtrLike(ctypes.addressof(msg)))
        assert pos_calls[-1] == (1234, 400, 300)

        # 3) WM_WINDOWPOSCHANGED（纯移动兜底；带 SWP_NOMOVE 不应触发）
        wp2 = _WINDOWPOS(1234, 0, 500, 360, 0, 0, _SWP_NOSIZE | _SWP_NOZORDER)
        msg.message = _WM_WINDOWPOSCHANGED
        msg.lParam = ctypes.addressof(wp2)
        win.nativeEvent(b"windows_generic_MSG", _VoidPtrLike(ctypes.addressof(msg)))
        assert pos_calls[-1] == (1234, 500, 360)

        wp3 = _WINDOWPOS(1234, 0, 999, 999, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_NOZORDER)
        msg.lParam = ctypes.addressof(wp3)
        win.nativeEvent(b"windows_generic_MSG", _VoidPtrLike(ctypes.addressof(msg)))
        assert pos_calls[-1] == (1234, 500, 360)
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_does_not_snap_while_dragging(qapp, monkeypatch) -> None:
    """长按拖动（WM_ENTERSIZEMOVE ~ WM_EXITSIZEMOVE）未松手前绝不触发自动归位。"""
    import ctypes
    from ctypes import wintypes

    from sopeek.ui.floating_pool_window import _WM_ENTERSIZEMOVE, _WM_EXITSIZEMOVE

    win = _make_window(monkeypatch)
    try:
        monkeypatch.setattr("sopeek.ui.floating_pool_window.sys.platform", "win32")
        monkeypatch.setattr(
            "sopeek.ui.elevated_drop.ElevatedDropFallbackMixin.nativeEvent",
            lambda self, et, msg: (False, 0),
        )

        class _VoidPtrLike:
            def __init__(self, addr: int) -> None:
                self._addr = addr

            def __bool__(self) -> bool:
                return False

            def __int__(self) -> int:
                return self._addr

        snap_calls: list[int] = []
        monkeypatch.setattr(win, "_animate_move", lambda pt: snap_calls.append(1))

        # 移到屏幕外，但模拟用户仍按住拖动（WM_ENTERSIZEMOVE）
        win.move(-50, -50)
        msg = wintypes.MSG()
        msg.hWnd = 1234
        msg.message = _WM_ENTERSIZEMOVE
        win.nativeEvent(b"windows_generic_MSG", _VoidPtrLike(ctypes.addressof(msg)))
        assert win._in_system_move is True
        win._settle_and_snap()
        assert snap_calls == []

        # 松手（WM_EXITSIZEMOVE）后标志清除；即使 Qt mouseButtons() 仍滞留 LeftButton，
        # 四条边仍能正确触发归位。
        from sopeek.ui.floating_pool_window import INITIAL_INSET
        from sopeek.utils.screen_utils import screen_work_area

        monkeypatch.setattr(QApplication, "mouseButtons", lambda: Qt.LeftButton)
        msg.message = _WM_EXITSIZEMOVE
        win.nativeEvent(b"windows_generic_MSG", _VoidPtrLike(ctypes.addressof(msg)))
        assert win._in_system_move is False

        work = screen_work_area(QApplication.primaryScreen())
        captured_targets: list[QPoint] = []
        monkeypatch.setattr(win, "_animate_move", captured_targets.append)
        for pt, expected in [
            (QPoint(work.center().x(), work.top() - 40), ("top", work.top() + INITIAL_INSET)),
            (QPoint(work.center().x(), work.bottom() + 20), ("bottom", work.bottom() - INITIAL_INSET - win.height() + 1)),
            (QPoint(work.left() - 40, work.center().y()), ("left", work.left() + INITIAL_INSET)),
            (QPoint(work.right() + 20, work.center().y()), ("right", work.right() - INITIAL_INSET - win.width() + 1)),
        ]:
            captured_targets.clear()
            win.move(pt)
            win._settle_and_snap(from_exit_move=True)
            assert len(captured_targets) == 1
            axis, exp = expected
            if axis in ("top", "bottom"):
                assert captured_targets[0].y() == exp
            else:
                assert captured_targets[0].x() == exp
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_drag_card_snapshot_and_dim_state(qapp, monkeypatch, tmp_path) -> None:
    """拖出卡片时生成快照跟随指针，拖拽期间列表保留原条目并压暗，取消后恢复。"""
    from sopeek.ui.floating_pool_window import _DRAG_SOURCE_DIM_OPACITY
    from sopeek.ui.mica.acrylic_backdrop import DEFAULT_BLUR_AMOUNT

    assert DEFAULT_BLUR_AMOUNT == 9.0

    win = _make_window(monkeypatch)
    try:
        sample = tmp_path / "drag_demo.txt"
        sample.write_text("demo", encoding="utf-8")
        win.set_items([{"path": str(sample), "name": "drag_demo.txt", "size": 4}])
        win._rebuild_list()
        row = win._rows[0]
        assert row.card_opacity == 1.0

        captured: dict = {}

        def _fake_run_drag(drag):
            captured["has_pixmap"] = not drag.pixmap().isNull()
            captured["hotspot"] = drag.hotSpot()
            # 拖拽进行中：条目仍在列表内且处于压暗状态
            captured["in_list"] = row in win._rows
            captured["dim_opacity"] = row.card_opacity
            return Qt.IgnoreAction

        monkeypatch.setattr(win, "_run_drag", _fake_run_drag)
        win._start_item_drag(str(sample), hotspot=QPoint(12, 16))

        assert captured["has_pixmap"] is True
        assert captured["hotspot"] == QPoint(12, 16)
        assert captured["in_list"] is True
        assert captured["dim_opacity"] == _DRAG_SOURCE_DIM_OPACITY
        # 取消拖拽后恢复 1.0
        assert row.card_opacity == 1.0
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_row_hover_actions_two_click_delete_and_undo_toast(
    qapp, monkeypatch, tmp_path
) -> None:
    """浮窗卡片直接复用文件池的 hover 重命名/删除按钮、右键两次删除与底部撤回 Toast。"""
    import os
    from types import SimpleNamespace
    from PySide6.QtCore import QPoint
    from PySide6.QtGui import QContextMenuEvent
    from sopeek.ui.layout.file_pool_layout import FilePoolLayout

    pool = FilePoolLayout()
    pool._suspend_backup_save = True
    f1 = tmp_path / "alpha.txt"
    f2 = tmp_path / "beta.txt"
    f1.write_text("a", encoding="utf-8")
    f2.write_text("bb", encoding="utf-8")
    p1 = os.path.normpath(str(f1))
    p2 = os.path.normpath(str(f2))
    pool.add_file({"path": p1, "name": "alpha.txt", "size": 1})
    pool.add_file({"path": p2, "name": "beta.txt", "size": 2})

    win = _make_window(monkeypatch)
    try:
        win._host_window = SimpleNamespace(_file_pool=pool)
        win.set_items(pool.items)
        win._rebuild_list()
        assert len(win._rows) == 2

        row1, row2 = win._rows[0], win._rows[1]
        # 1) hover 操作按钮直接复用文件池规格（重命名 ghost + 移除 danger）
        assert row1._overlay_enabled is True
        assert len(row1._actions) == 2
        assert row1._actions[0][2] == "ghost"
        assert row1._actions[0][5] == "重命名"
        assert row1._actions[1][2] == "danger"
        assert row1._actions[1][5] == "从文件池移除"

        # 2) 重命名按钮直接调用文件池 rename_file_by_path
        renamed: list[str] = []
        monkeypatch.setattr(pool, "rename_file_by_path", lambda fp: renamed.append(fp))
        row1._actions[0][4]()
        assert renamed == [p1]

        # 3) 卡片自身消费右键菜单事件，不冒泡打开浮窗菜单
        ctx_event = QContextMenuEvent(
            QContextMenuEvent.Reason.Mouse, QPoint(4, 4), QPoint(100, 100)
        )
        row1.contextMenuEvent(ctx_event)
        assert ctx_event.isAccepted() is True

        # 4) 右键单卡两次删除（且全局单卡互斥）
        row1.right_clicked.emit(p1)
        assert row1.is_pending_delete() is True
        assert row2.is_pending_delete() is False
        assert win._pending_delete.path == p1

        # 右键第二张卡：自动取消第一张卡的待删除态
        row2.right_clicked.emit(p2)
        assert row1.is_pending_delete() is False
        assert row2.is_pending_delete() is True
        assert win._pending_delete.path == p2

        # 再次右键第二张卡：触发移除并在浮窗底部展示撤回 Toast（主池不重复弹）
        row2.right_clicked.emit(p2)
        assert win._pending_delete.path is None
        assert len(pool._undo_banner_host._toasts) == 0
        assert len(win._undo_banner_host._toasts) == 1
        toast = win._undo_banner_host._toasts[0]
        assert toast.parent() is win._content
        assert "beta.txt" in toast.message()
        btn = toast.action_button()
        assert btn is not None
        assert btn.text() == "撤回"

        # 5) 点击撤回按钮调用文件池 undo_remove_batch 恢复原位
        btn.click()
        qapp.processEvents()
        paths = [os.path.normpath(fi["path"]) for fi in pool.items]
        assert paths == [p1, p2]
    finally:
        win.close()
        win.deleteLater()
        pool.close()
        pool.deleteLater()


def test_floating_pool_overlay_scrollbar_and_symmetric_card_margins(
    qapp, monkeypatch, tmp_path
) -> None:
    """滚动条应作为顶层浮动覆盖层叠加在滚动区右侧，不挤占文件卡片宽度，左右边距严格对称。"""
    from PySide6.QtCore import QPoint

    win = _make_window(monkeypatch)
    try:
        items = []
        for i in range(12):
            fp = tmp_path / f"item_{i}.txt"
            fp.write_text("x", encoding="utf-8")
            items.append({"path": str(fp), "name": f"item_{i}.txt", "size": 1})
        win.set_expanded(True)
        win.set_items(items)
        win._rebuild_list()
        win.show()
        win._content.setVisible(True)
        win._content.layout().activate()
        win._rows_container.layout().activate()
        win._update_overlay_scrollbar_geometry()
        qapp.processEvents()

        assert win._scroll_area.verticalScrollBarPolicy() == Qt.ScrollBarAlwaysOff
        assert win._overlay_scrollbar.parent() is win._content

        row = win._rows[0]
        left_in_content = row.mapTo(win._content, QPoint(0, 0)).x()
        right_in_content = (
            win._content.width()
            - row.mapTo(win._content, QPoint(row.width(), 0)).x()
        )
        assert left_in_content == right_in_content
    finally:
        win.close()
        win.deleteLater()


def test_floating_pool_card_enter_exit_and_placeholder_collapse_animations(
    qapp, monkeypatch, tmp_path
) -> None:
    """卡片移入从左侧淡入滑入、移出向左淡出滑出并用占位折叠带动下方卡片上移（对齐文件池）。"""
    from PySide6.QtCore import QEasingCurve
    import sopeek.ui.floating_pool_window as fpw_mod

    monkeypatch.setattr(fpw_mod, "is_animation_enabled", lambda *_a, **_kw: True)
    win = _make_window(monkeypatch)
    try:
        f1 = tmp_path / "one.txt"
        f2 = tmp_path / "two.txt"
        f1.write_text("1", encoding="utf-8")
        f2.write_text("2", encoding="utf-8")
        win.set_expanded(True)
        win.show()
        win._content.setVisible(True)

        win.set_items([
            {"path": str(f1), "name": "one.txt", "size": 1},
            {"path": str(f2), "name": "two.txt", "size": 1},
        ])
        win._rebuild_list()
        row1 = win._rows[0]

        # 入场：从左侧负偏移滑入 + 淡入，100ms OutCubic
        assert row1.x_offset < 0
        assert row1.card_opacity == 0.0
        assert len(win._row_anims) == 2
        enter_group = win._row_anims[0]
        assert enter_group.animationAt(0).duration() == 100
        assert enter_group.animationAt(0).easingCurve().type() == QEasingCurve.OutCubic

        # 退场：移除第一条，应插入等高占位控件并播放向左滑出淡出（100ms InCubic）
        win.set_items([{"path": str(f2), "name": "two.txt", "size": 1}])
        win._rebuild_list()
        assert row1 in win._exiting_rows
        assert len(win._rows) == 1
        assert win._rows_layout.count() >= 2
        exit_group = win._row_anims[-1]
        assert exit_group.animationAt(0).duration() == 100
        assert exit_group.animationAt(0).easingCurve().type() == QEasingCurve.InCubic
        start_rect = exit_group.animationAt(0).startValue()
        end_rect = exit_group.animationAt(0).endValue()
        assert end_rect.x() < start_rect.x()
    finally:
        win.close()
        win.deleteLater()
