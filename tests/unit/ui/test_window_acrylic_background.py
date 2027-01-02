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
        patch.object(winapi, "is_dwm_composition_enabled", return_value=True),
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

    # 2. FloatingPoolWindow 在 Win11 RoundedAcrylicBackdrop 不可用时，改用无 WS_EX_LAYERED
    # 的 WcaAcrylicBackdrop 伴生窗口，而不是直接对分层浮窗自身调用 WCA
    wca_sync_calls = []
    with (
        patch("sopeek.ui.floating_pool_window.is_dwm_composition_enabled", return_value=True),
        patch("sopeek.ui.floating_pool_window.is_system_transparency_enabled", return_value=True),
        patch("sopeek.ui.floating_pool_window.is_battery_saver_enabled", return_value=False),
        patch("sopeek.ui.floating_pool_window.RoundedAcrylicBackdrop.attach", return_value=False),
        patch("sopeek.ui.floating_pool_window.WcaAcrylicBackdrop.attach", return_value=True),
        patch(
            "sopeek.ui.floating_pool_window.WcaAcrylicBackdrop.sync",
            side_effect=lambda *a, **kw: wca_sync_calls.append((a, kw)),
        ),
        patch("sopeek.ui.floating_pool_window.window_rect", return_value=(100, 100, 64, 64)),
        patch.object(QApplication, "platformName", return_value="windows"),
    ):
        pool = FloatingPoolWindow()
        try:
            with patch.object(FloatingPoolWindow, "_native_hwnd", return_value=54321):
                ok = pool._apply_native_acrylic(force=True)
                assert ok is True
                assert pool._acrylic_backend == "wca_backdrop"
                assert pool.is_acrylic_active is True
                assert len(wca_sync_calls) >= 1
        finally:
            pool.close()
            pool.deleteLater()


def test_winapi_dwm_and_wca_version_compliance():
    import ctypes
    from types import SimpleNamespace
    from sopeek.ui.mica import winapi

    # 1. dwm_use_dark_mode：Win10 1809–1909 使用属性 19，20H1+/Win11 优先使用 20
    attr_log: list[int] = []

    def _fake_dwm_set_attr(hwnd, attr, val_ptr, size):
        attr_log.append(int(attr.value))
        return 0  # S_OK

    fake_dwmapi = SimpleNamespace(DwmSetWindowAttribute=_fake_dwm_set_attr)

    with patch.object(winapi, "_get_dwmapi", return_value=fake_dwmapi):
        with patch.object(winapi, "windows_build_number", return_value=17763):
            assert winapi.dwm_use_dark_mode(100, True) is True
            assert attr_log[-1] == winapi.DWMWA_USE_IMMERSIVE_DARK_MODE_BEFORE_20H1

        with patch.object(winapi, "windows_build_number", return_value=19045):
            assert winapi.dwm_use_dark_mode(100, True) is True
            assert attr_log[-1] == winapi.DWMWA_USE_IMMERSIVE_DARK_MODE

        with patch.object(winapi, "windows_build_number", return_value=16299):
            assert winapi.dwm_use_dark_mode(100, True) is False

    # 2. set_window_acrylic：Win10 上检测到 WS_EX_LAYERED 时必须拒绝并返回 False
    with (
        patch.object(winapi, "is_dwm_composition_enabled", return_value=True),
        patch.object(winapi, "windows_build_number", return_value=19045),
        patch.object(winapi, "is_window_layered", return_value=True),
    ):
        assert winapi.set_window_acrylic(99999, True) is False

    # 3. set_window_acrylic：DWM 合成未启用时安全返回 False
    with patch.object(winapi, "is_dwm_composition_enabled", return_value=False):
        assert winapi.set_window_acrylic(99999, True) is False
        assert winapi.set_native_acrylic(99999, True) is False

    # 4. Win10 1507–1709（Build 15063）直接走 ACCENT_ENABLE_BLURBEHIND(3), Flags=0
    recorded_policies: list[tuple[int, int, int]] = []

    def _fake_set_wca(hwnd, data_ptr):
        data = ctypes.cast(
            data_ptr, ctypes.POINTER(winapi._WINDOWCOMPOSITIONATTRIBDATA)
        ).contents
        pol = ctypes.cast(
            data.Data, ctypes.POINTER(winapi._ACCENT_POLICY)
        ).contents
        recorded_policies.append(
            (int(pol.AccentState), int(pol.AccentFlags), int(pol.GradientColor))
        )
        return 1

    fake_user32 = SimpleNamespace(SetWindowCompositionAttribute=_fake_set_wca)

    with (
        patch.object(winapi, "_user32", fake_user32),
        patch.object(winapi, "is_dwm_composition_enabled", return_value=True),
        patch.object(winapi, "is_window_layered", return_value=False),
        patch.object(winapi, "windows_build_number", return_value=15063),
    ):
        assert winapi.set_window_acrylic(100, True, tint_rgba=(10, 20, 30, 180)) is True
        assert recorded_policies == [(winapi.ACCENT_ENABLE_BLURBEHIND, 0, 0)]


def test_acrylic_failure_falls_back_to_minimalist_on_main_and_settings(qapp):
    # 主窗口与设置窗口在亚克力失败时必须主动降级回退到简约样式
    with (
        patch("sopeek.ui.main_window.mica_winapi.is_dwm_composition_enabled", return_value=True),
        patch("sopeek.ui.main_window.mica_winapi.is_system_transparency_enabled", return_value=True),
        patch("sopeek.ui.main_window.mica_winapi.set_native_acrylic", return_value=False),
    ):
        mw = MainWindow()
        sw = SettingsWindow(parent=mw)
        try:
            # SettingsWindow 必须预先启用 WA_TranslucentBackground（适配 Win10 Alpha 通道）
            assert sw.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)

            mw.show()
            qapp.processEvents()
            mw.set_background_mode("acrylic")
            qapp.processEvents()

            # 亚克力失败后主窗口应主动回退到 minimalist，并恢复简约层与不透明擦除
            assert mw.get_background_mode() == "minimalist"
            assert not getattr(mw, "_native_acrylic_active", False)
            assert not getattr(mw, "_transparent_erase_background", False)
            assert mw.autoFillBackground()
            assert mw._minimalist_background.isVisible()
            # 设置窗口同步跟随降级到简约样式
            assert sw._settings_background_mode == "minimalist"
            assert sw.autoFillBackground()
        finally:
            sw.close()
            sw.deleteLater()
            mw._force_quit = True
            mw.close()
            mw.deleteLater()
            from sopeek.ui.mica import winapi as _winapi

            _winapi.clear_acrylic_fault()


def test_floating_pool_falls_back_to_translucent_on_device_fault_and_sync_error(qapp):
    from sopeek.ui.floating_pool_window import FloatingPoolWindow
    from sopeek.ui.mica import winapi

    winapi.clear_acrylic_fault()
    try:
        # 1. 浮窗初始处于亚克力激活态，主窗口/设备一旦上报亚克力故障，浮窗须立即回退半透明
        with (
            patch("sopeek.ui.floating_pool_window.is_acrylic_available_for_device", return_value=(True, "")),
            patch("sopeek.ui.floating_pool_window.is_dwm_composition_enabled", return_value=True),
            patch("sopeek.ui.floating_pool_window.is_system_transparency_enabled", return_value=True),
            patch("sopeek.ui.floating_pool_window.is_battery_saver_enabled", return_value=False),
            patch("sopeek.ui.floating_pool_window.RoundedAcrylicBackdrop.attach", return_value=False),
            patch("sopeek.ui.floating_pool_window.WcaAcrylicBackdrop.attach", return_value=True),
            patch("sopeek.ui.floating_pool_window.WcaAcrylicBackdrop.sync", return_value=None),
            patch("sopeek.ui.floating_pool_window.window_rect", return_value=(100, 100, 64, 64)),
            patch.object(QApplication, "platformName", return_value="windows"),
        ):
            pool = FloatingPoolWindow()
            try:
                with patch.object(FloatingPoolWindow, "_native_hwnd", return_value=54321):
                    assert pool._apply_native_acrylic(force=True) is True
                    assert pool.is_acrylic_active is True
                    assert pool._acrylic_backend == "wca_backdrop"

                    # 模拟主窗口/设备上报亚克力异常
                    winapi.report_acrylic_fault("测试设备亚克力失效")
                    assert pool.is_acrylic_active is False
                    assert pool._acrylic_backend == "none"
                    assert pool._acrylic_backdrop is None
            finally:
                pool.close()
                pool.deleteLater()

        # 2. 故障熔断期间，新打开的浮窗也必须直接回退半透明，不再强启亚克力
        with (
            patch.object(winapi, "is_dwm_composition_enabled", return_value=True),
            patch.object(winapi, "is_system_transparency_enabled", return_value=True),
            patch.object(winapi, "is_battery_saver_enabled", return_value=False),
            patch.object(QApplication, "platformName", return_value="windows"),
        ):
            pool2 = FloatingPoolWindow()
            try:
                with patch.object(FloatingPoolWindow, "_native_hwnd", return_value=54322):
                    assert pool2._apply_native_acrylic(force=True) is False
                    assert pool2.is_acrylic_active is False
                    assert pool2._acrylic_backend == "none"
            finally:
                pool2.close()
                pool2.deleteLater()

        # 3. 清除故障后，若伴生窗口 sync 运行时抛出异常，浮窗须即时捕获并回退半透明且上报故障
        winapi.clear_acrylic_fault()
        with (
            patch("sopeek.ui.floating_pool_window.is_acrylic_available_for_device", return_value=(True, "")),
            patch("sopeek.ui.floating_pool_window.is_dwm_composition_enabled", return_value=True),
            patch("sopeek.ui.floating_pool_window.is_system_transparency_enabled", return_value=True),
            patch("sopeek.ui.floating_pool_window.is_battery_saver_enabled", return_value=False),
            patch("sopeek.ui.floating_pool_window.RoundedAcrylicBackdrop.attach", return_value=False),
            patch("sopeek.ui.floating_pool_window.WcaAcrylicBackdrop.attach", return_value=True),
            patch(
                "sopeek.ui.floating_pool_window.WcaAcrylicBackdrop.sync",
                side_effect=OSError("模拟 DWM 同步失败"),
            ),
            patch("sopeek.ui.floating_pool_window.window_rect", return_value=(100, 100, 64, 64)),
            patch.object(QApplication, "platformName", return_value="windows"),
        ):
            pool3 = FloatingPoolWindow()
            try:
                with patch.object(FloatingPoolWindow, "_native_hwnd", return_value=54323):
                    pool3._apply_native_acrylic(force=True)
                    assert pool3.is_acrylic_active is False
                    assert pool3._acrylic_backend == "none"
                    assert winapi.get_acrylic_fault() is not None
            finally:
                pool3.close()
                pool3.deleteLater()
    finally:
        winapi.clear_acrylic_fault()


def test_toggling_fluid_pause_on_blur_does_not_reapply_mica_or_dwm(qapp):
    """云母模式下切换失焦暂停动态背景不应重设窗口背景模式或触发 DWM/WCA 调用。"""
    from unittest.mock import MagicMock

    layout = SettingsLayout()
    try:
        layout._build_page(0)
        qapp.processEvents()
        page = layout._appearance_page
        assert page is not None

        fake_mw = MagicMock()
        fake_mw.get_background_mode.return_value = "mica"
        page.find_main_window = lambda: fake_mw

        # 基线为云母模式，首次仅切换 fluid_pause_on_blur 也不应调用 set_background_mode
        layout._appearance_baseline = {
            "background": {
                "mode": "mica",
                "image": "",
                "ambient": True,
                "blur": 20,
                "transparency": 30,
                "audio_effect": "aurora",
                "audio_fps": "auto",
                "fluid_pause_on_blur": False,
            }
        }
        staged_bg = dict(layout._appearance_baseline["background"])
        staged_bg["fluid_pause_on_blur"] = True
        layout._apply_staged_background_to_main_window(staged_bg)
        fake_mw.set_fluid_pause_on_blur.assert_called_once_with(True)
        fake_mw.set_background_mode.assert_not_called()

        # 连续高频切回 False，仍不触碰窗口背景模式
        staged_bg["fluid_pause_on_blur"] = False
        layout._apply_staged_background_to_main_window(staged_bg)
        assert fake_mw.set_fluid_pause_on_blur.call_count == 2
        fake_mw.set_background_mode.assert_not_called()

        # 只有窗口背景模式真正变化时才下发 set_background_mode
        staged_bg["mode"] = "minimalist"
        layout._apply_staged_background_to_main_window(staged_bg)
        fake_mw.set_background_mode.assert_called_once_with("minimalist")
    finally:
        layout.deleteLater()


def test_main_window_mica_reapply_is_noop_for_native_acrylic(qapp):
    """主窗口已处于云母模式时重复调用 set_background_mode('mica') 不得调用 set_native_acrylic。"""
    calls: list[tuple[int, bool]] = []

    def _record(hwnd, enabled, *, dark=True, tint_rgba=None):
        calls.append((int(hwnd), bool(enabled)))
        return True

    with patch(
        "sopeek.ui.main_window.mica_winapi.set_native_acrylic",
        side_effect=_record,
    ):
        mw = MainWindow()
        try:
            mw.show()
            qapp.processEvents()
            calls.clear()

            # 已是云母且未激活原生亚克力，反复调用必须是纯 no-op
            for _ in range(5):
                mw.set_background_mode("mica")
            assert calls == []
        finally:
            mw._force_quit = True
            mw.close()
            mw.deleteLater()


def test_win11_disable_native_acrylic_skips_wca_accent_disabled():
    """Win11 关闭原生亚克力时复位 DWMWA_SYSTEMBACKDROP_TYPE 后不得再调用 WCA ACCENT_DISABLED。"""
    from sopeek.ui.mica import winapi

    wca_calls: list[tuple[int, bool]] = []
    dwm_calls: list[tuple[int, int]] = []
    with (
        patch.object(winapi, "dwm_supports_system_backdrop", return_value=True),
        patch.object(winapi, "dwm_use_dark_mode", return_value=True),
        patch.object(
            winapi,
            "dwm_set_system_backdrop",
            side_effect=lambda h, t: dwm_calls.append((h, t)) or True,
        ),
        patch.object(
            winapi,
            "set_window_acrylic",
            side_effect=lambda h, en, **kw: wca_calls.append((h, en)) or True,
        ),
    ):
        assert winapi.set_native_acrylic(12345, False, dark=True) is True
        assert dwm_calls == [(12345, winapi.DWMSBT_DISABLED)]
        assert wca_calls == []
