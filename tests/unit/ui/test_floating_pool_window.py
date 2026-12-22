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
