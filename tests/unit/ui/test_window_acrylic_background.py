"""主窗口与设置窗口亚克力背景模式及设置页下拉切换单元测试。"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication

from sopeek.ui.components.styled_combobox import StyledComboBox
from sopeek.ui.layout.settings_layout import SettingsLayout
from sopeek.ui.layout.settings_staging_cache import (
    SettingsStagingCache,
    _ALLOWED_BG_MODES,
)
from sopeek.ui.main_window import MainWindow, SettingsWindow


@pytest.fixture(scope="module")
def qapp():
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_settings_staging_cache_allows_acrylic():
    assert "acrylic" in _ALLOWED_BG_MODES
    cache = SettingsStagingCache()
    cache.begin({"appearance": {"theme": "dark", "background": {"mode": "acrylic"}}})
    assert cache.get("appearance.background.mode") == "acrylic"
    assert not cache.is_dirty()

    cache.set("appearance.background.mode", "minimalist")
    assert cache.get("appearance.background.mode") == "minimalist"
    assert cache.is_dirty()

    cache.discard()
    assert cache.get("appearance.background.mode") == "acrylic"
    assert not cache.is_dirty()


def test_settings_layout_uses_combobox_and_stages_acrylic(qapp):
    from sopeek.ui.layout.settings_layout import AppearanceSettingsPage

    layout = SettingsLayout()
    try:
        # 触发外观页构建
        layout._build_page(0)
        qapp.processEvents()
        page = layout.findChild(AppearanceSettingsPage)
        assert page is not None
        combo = getattr(page, "_bg_combo", None)
        assert isinstance(combo, StyledComboBox)
        assert [combo.itemText(i) for i in range(combo.count())] == [
            "简约",
            "云母",
            "亚克力",
            "图像",
        ]

        # 选择“亚克力”只写入暂存，不立即触发落盘或主窗口变更
        staging = page._staging_cache
        baseline = staging.get("appearance.background.mode", "mica")
        combo.setCurrentIndex(2)
        assert staging.get("appearance.background.mode") == "acrylic"

        # 取消/丢弃暂存后恢复基线选项
        staging.discard()
        page.refresh_from_staging()
        expected_idx = page._bg_mode_index.get(baseline, 1)
        assert combo.currentIndex() == expected_idx
    finally:
        layout.deleteLater()


def test_main_window_acrylic_enables_translucent_and_toggles_native_backdrop(qapp):
    calls: list[tuple[bool, bool]] = []

    def _fake_set_native_acrylic(hwnd, enabled, *, dark=True, tint_rgba=None):
        calls.append((bool(enabled), bool(dark)))
        return True

    with patch(
        "sopeek.ui.main_window.mica_winapi.set_native_acrylic",
        side_effect=_fake_set_native_acrylic,
    ):
        mw = MainWindow()
        try:
            # 必须提前启用 WA_TranslucentBackground，避免 RHI D3D11 SwapChain 缺 Alpha 导致纯黑
            assert mw.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

            mw.set_background_mode("acrylic")
            assert mw.get_background_mode() == "acrylic"
            assert not mw.autoFillBackground()
            assert not mw._root.autoFillBackground()

            mw.set_background_mode("minimalist")
            assert mw.get_background_mode() == "minimalist"
            assert mw.autoFillBackground()
            assert mw._root.autoFillBackground()
        finally:
            mw._force_quit = True
            mw.close()
            mw.deleteLater()


def test_settings_window_follows_host_acrylic_mode(qapp):
    with patch(
        "sopeek.ui.main_window.mica_winapi.set_native_acrylic", return_value=True
    ):
        mw = MainWindow()
        sw = SettingsWindow(parent=mw)
        try:
            mw.set_background_mode("acrylic")
            assert sw._settings_background_mode == "acrylic"
            assert not sw.autoFillBackground()
            assert not sw._root.autoFillBackground()
            assert "transparent" in sw.styleSheet()
            assert "transparent" in sw._root.styleSheet()

            mw.set_background_mode("minimalist")
            assert sw._settings_background_mode == "minimalist"
            assert "transparent" not in sw.styleSheet()
            assert "transparent" not in sw._root.styleSheet()
        finally:
            sw.close()
            sw.deleteLater()
            mw._force_quit = True
            mw.close()
            mw.deleteLater()


def test_acrylic_overlay_color_darkens_in_dark_mode_and_brightens_in_light_mode(qapp):
    from sopeek.ui.theme import tm

    orig_theme = "dark" if tm.is_dark_theme() else "light"
    try:
        tm.set_theme("dark")
        dark_c = MainWindow._acrylic_overlay_color()
        assert dark_c.red() <= 12 and dark_c.green() <= 12 and dark_c.blue() <= 14
        assert 165 <= dark_c.alpha() <= 195

        tm.set_theme("light")
        light_c = MainWindow._acrylic_overlay_color()
        assert light_c.red() >= 250 and light_c.green() >= 250 and light_c.blue() >= 250
        assert 120 <= light_c.alpha() <= 150
    finally:
        tm.set_theme(orig_theme)


def test_acrylic_theme_transition_uses_fade_not_circle_and_tweens_brightness(qapp):
    from PySide6.QtCore import QAbstractAnimation
    from PySide6.QtTest import QTest
    from sopeek.ui.theme import tm

    orig_theme = "dark" if tm.is_dark_theme() else "light"
    with patch(
        "sopeek.ui.main_window.mica_winapi.set_native_acrylic", return_value=True
    ):
        tm.set_theme("dark")
        mw = MainWindow()
        try:
            mw.resize(800, 500)
            mw.show()
            qapp.processEvents()
            mw.set_background_mode("acrylic")
            qapp.processEvents()

            # 1. 亚克力模式下请求 reveal（圆形遮罩）应强制退化为 fade（无扩散圆心）
            overlay = mw._start_content_theme_transition("reveal")
            assert overlay is not None
            assert getattr(overlay, "_origin", None) is None
            overlay.finish_now()

            # 2. 切换主题时，亚克力染色层应启动亮度补间动画并在结束后落到浅色目标
            tm.set_theme("light")
            qapp.processEvents()
            anim = getattr(mw, "_acrylic_overlay_anim", None)
            assert anim is not None
            assert anim.state() == QAbstractAnimation.State.Running

            QTest.qWait(MainWindow._ACRYLIC_THEME_TRANSITION_MS + 80)
            qapp.processEvents()
            assert mw._acrylic_overlay_current == MainWindow._acrylic_overlay_color()
        finally:
            tm.set_theme(orig_theme)
            mw._force_quit = True
            mw.close()
            mw.deleteLater()


def test_win10_fallback_for_native_acrylic_and_floating_pool(qapp):
    from sopeek.ui.floating_pool_window import FloatingPoolWindow
    from sopeek.ui.mica import winapi

    # 1. Win10 (Build 19045): set_native_acrylic 必须先扩展帧再调用 WCA 亚克力
    extend_calls = []
    wca_calls = []
    with (
        patch.object(winapi, "windows_build_number", return_value=19045),
        patch.object(
            winapi,
            "dwm_extend_frame_into_client_area",
            side_effect=lambda h, e=True: extend_calls.append((h, e)) or True,
        ),
        patch.object(
            winapi,
            "set_window_acrylic",
            side_effect=lambda h, en, **kw: wca_calls.append((h, en, kw)) or True,
        ),
    ):
        assert winapi.set_native_acrylic(12345, True, dark=True, tint_rgba=(8, 8, 10, 180))
        assert extend_calls == [(12345, True)]
        assert len(wca_calls) == 1
        assert wca_calls[0][2]["tint_rgba"] == (8, 8, 10, 180)

    # 2. FloatingPoolWindow 在 RoundedAcrylicBackdrop 失败时自动回退到 WCA + SetWindowRgn
    fp_wca = []
    fp_rgn = []
    with (
        patch("sopeek.ui.floating_pool_window.is_system_transparency_enabled", return_value=True),
        patch("sopeek.ui.floating_pool_window.is_battery_saver_enabled", return_value=False),
        patch("sopeek.ui.floating_pool_window.RoundedAcrylicBackdrop.attach", return_value=False),
        patch(
            "sopeek.ui.floating_pool_window.set_window_acrylic",
            side_effect=lambda h, en, **kw: fp_wca.append((h, en)) or True,
        ),
        patch(
            "sopeek.ui.floating_pool_window.set_window_rounded_region",
            side_effect=lambda *a: fp_rgn.append(a) or True,
        ),
        patch("sopeek.ui.floating_pool_window.clear_window_region", return_value=True),
        patch.object(QApplication, "platformName", return_value="windows"),
    ):
        pool = FloatingPoolWindow()
        try:
            with patch.object(FloatingPoolWindow, "_native_hwnd", return_value=54321):
                ok = pool._apply_native_acrylic(force=True)
                assert ok is True
                assert pool._acrylic_backend == "wca"
                assert pool.is_acrylic_active is True
                assert fp_wca and fp_wca[0] == (54321, True)
                assert len(fp_rgn) >= 1
        finally:
            pool.close()
            pool.deleteLater()
