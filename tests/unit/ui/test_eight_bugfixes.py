# -*- coding: utf-8 -*-
"""针对 8 项 UI/交互修复与流体背景失焦暂停设置的专项单元测试。"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from PySide6.QtCore import QEvent, QPointF, QPropertyAnimation, QSize, Qt
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QFrame, QWidget

from sopeek.core.managers.settings_manager_v2 import SettingsManagerV2
from sopeek.ui.components.styled_music_info_panel import StyledMusicInfoPanel
from sopeek.ui.components.styled_player_bar import StyledPlayerBar
from sopeek.ui.components.styled_scroll_area import StyledScrollBar
from sopeek.ui.layout.file_selector_layout import FileSelectorLayout
from sopeek.ui.layout.main_layout import MainLayout
from sopeek.ui.layout.preview.text_previewer_layout import TextPreviewerLayout
from sopeek.ui.layout.preview.video_player_layout import VideoPlayerLayout
from sopeek.ui.layout.settings_layout import AppearanceSettingsPage
from sopeek.ui.layout.settings_staging_cache import SettingsStagingCache
from sopeek.ui.theme import tm

pytestmark = [pytest.mark.unit, pytest.mark.widgets]


# ── 【修复1】音频小尺寸不挤压主布局 ───────────────────────────────────────────


def test_music_info_panel_never_exceeds_small_parent(qapp) -> None:
    parent = QWidget()
    parent.resize(120, 80)
    panel = StyledMusicInfoPanel(parent)
    parent.show()
    qapp.processEvents()

    assert panel.minimumSizeHint() == QSize(0, 0)
    assert panel.width() <= parent.width()
    assert panel.height() <= parent.height()

    # 进一步缩小到极端尺寸也不得撑大父容器
    parent.resize(60, 40)
    qapp.processEvents()
    assert panel.width() <= 60
    assert panel.height() <= 40
    parent.close()
    parent.deleteLater()


def test_video_player_music_info_panel_is_floating_overlay(qapp) -> None:
    player = VideoPlayerLayout()
    try:
        audio_layout = player._audio_surface.layout()
        assert audio_layout is not None
        assert audio_layout.indexOf(player._music_info_panel) == -1
        assert player._music_info_panel.parentWidget() is player._audio_surface
    finally:
        player.cleanup()
        player.deleteLater()
        qapp.processEvents()


# ── 【修复2】文字预览器无级联圆角边框 + 滚动条悬浮层级更高 ───────────────────


def test_text_previewer_no_cascading_border_and_overlay_scrollbars(qapp) -> None:
    previewer = TextPreviewerLayout()
    try:
        previewer.resize(500, 300)
        previewer.show()
        qapp.processEvents()

        # _content_area 与内部文本框无边框
        assert previewer._content_area.frameShape() == QFrame.NoFrame
        assert previewer._source_view._text_edit.frameShape() == QFrame.NoFrame
        assert previewer._markdown_view._text_browser.frameShape() == QFrame.NoFrame

        previewer.set_section_styles("rgba(0,0,0,0.05)", "rgba(255,255,255,0.5)")
        qss = previewer._content_area.styleSheet()
        assert "#TextPreviewerContent" in qss
        assert "border: none;" in qss

        # 自绘滚动条不在布局槽位内，而是作为内容控件的同父悬浮覆盖层
        src = previewer._source_view
        assert src.layout().indexOf(src._vbar) == -1
        assert src.layout().indexOf(src._hbar) == -1
        assert src._vbar.parentWidget() is src
        assert src._hbar.parentWidget() is src

        # 填充长文本使滚动条可见，校验 z-order 高于内容控件
        src._text_edit.setPlainText("\n".join(f"line {i}" for i in range(200)))
        qapp.processEvents()
        children = src.children()
        assert children.index(src._vbar) > children.index(src._text_edit)

        # 源码视图与 Markdown 视图的实际滚动 viewport 必须顶满控件上下边缘（无 padding 死区）
        assert src._text_edit.viewport().height() == src._text_edit.height()
        assert src._text_edit.viewport().y() == 0
        md = previewer._markdown_view
        assert md._text_browser.viewport().height() == md._text_browser.height()
        assert md._text_browser.viewport().y() == 0
    finally:
        previewer.cleanup()
        previewer.deleteLater()
        qapp.processEvents()


# ── 【修复3】焦点高亮框跟随区域比例实时同步 ───────────────────────────────────


def test_zone_focus_ring_tracks_zone_geometry_changes(qapp) -> None:
    layout = MainLayout(mode="workspace")
    layout.resize(1200, 800)
    layout.show()
    qapp.processEvents()

    try:
        layout.flash_zone_focus("selector")
        qapp.processEvents()
        ring = layout._zone_focus_ring
        selector_zone = layout.zone("selector")
        assert ring.isVisible()
        assert ring.size() == selector_zone.size()

        # 调整主分隔条比例：高亮框应紧随 selector_zone 同步更新
        layout.splitters["main"].setSizes([500, 690])
        qapp.processEvents()
        assert ring.size() == selector_zone.size()

        # 调整整个窗口尺寸：不得拉伸为整窗尺寸，必须仍匹配 selector_zone
        layout.resize(1000, 650)
        qapp.processEvents()
        assert ring.size() == selector_zone.size()
        assert ring.size() != layout.size()
    finally:
        layout.close()
        layout.deleteLater()
        qapp.processEvents()


# ── 【修复4】自绘滚动条反复重算防抖 ───────────────────────────────────────────


def test_scrollbar_debounces_rapid_range_churn(qapp) -> None:
    bar = StyledScrollBar(orientation=Qt.Vertical)
    bar.resize(10, 300)
    bar.setPageStep(100)
    bar.setRange(0, 200)
    bar.setValue(100)
    bar.show()
    qapp.processEvents()

    # 首次变化：前导立即响应，并从 0.5 平滑过渡到 0.2
    bar.setRange(0, 500)
    assert bar._length_debounce_timer.isActive()
    assert bar._in_churn is False
    assert bar._handle_norm_anim.state() == QPropertyAnimation.Running
    bar._handle_length_anim.setCurrentTime(40)
    bar._handle_norm_anim.setCurrentTime(40)
    pinned_len_expected = bar._get_effective_handle_size()
    pinned_norm_expected = bar._current_visual_norm()

    # 窗口期内连续高频重算：进入暂缓态，完全冻结视觉长度与归一化位置，不反复重启补间
    for mx in (900, 400, 1200, 600, 1500):
        bar.setRange(0, mx)
    assert bar._in_churn is True
    assert bar._pending_handle_sync is True
    assert bar._pinned_handle_length == pytest.approx(pinned_len_expected, abs=1e-2)
    assert bar._pinned_norm == pytest.approx(pinned_norm_expected, abs=1e-4)
    assert bar._handle_length_anim.state() != QPropertyAnimation.Running
    assert bar._handle_norm_anim.state() != QPropertyAnimation.Running

    # 暂缓期内用户触发交互（滚动内容）：立即按最新范围刷新一次
    bar.notify_user_scroll()
    assert bar._pending_handle_sync is False
    assert bar._pinned_handle_length is None
    assert bar._pinned_norm is None
    assert bar._get_effective_handle_size() == pytest.approx(
        bar._compute_target_handle_size(), abs=1.0
    )

    # 若交互后仍继续高频抖动，应再次进入暂缓循环等待（最终目标长度 60 != 当前 30）
    bar.setRange(0, 700)
    bar.setRange(0, 400)
    assert bar._in_churn is True
    assert bar._pending_handle_sync is True
    assert bar._pinned_handle_length is not None
    assert bar._pinned_norm is not None

    # 等待防抖窗口静默结束：解除锁定并对长度与定位做一次平滑补间落位
    QTest.qWait(bar._HANDLE_LENGTH_DEBOUNCE_MS + 50)
    qapp.processEvents()
    assert bar._in_churn is False
    assert bar._pinned_handle_length is None
    assert bar._pinned_norm is None
    assert bar._handle_length_anim.state() == QPropertyAnimation.Running
    assert bar._handle_norm_anim.state() == QPropertyAnimation.Running
    bar._handle_length_anim.setCurrentTime(bar._handle_length_anim.duration())
    bar._handle_norm_anim.setCurrentTime(bar._handle_norm_anim.duration())
    assert bar._get_effective_handle_size() == pytest.approx(
        bar._compute_target_handle_size(), abs=1.0
    )
    bar.deleteLater()


# ── 【修复5】播放条两端时间标签跟随深浅主题切换 ──────────────────────────────


def test_player_bar_time_labels_follow_theme_switch(qapp) -> None:
    original_theme = tm.effective_theme()
    bar = StyledPlayerBar()
    try:
        tm.set_theme("dark")
        qapp.processEvents()
        dark_color = tm.qss_color(tm.text_secondary)
        assert dark_color in bar._time_current.styleSheet()
        assert dark_color in bar._time_total.styleSheet()

        tm.set_theme("light")
        qapp.processEvents()
        light_color = tm.qss_color(tm.text_secondary)
        assert light_color != dark_color
        assert light_color in bar._time_current.styleSheet()
        assert light_color in bar._time_total.styleSheet()
    finally:
        tm.set_theme(original_theme)
        bar.deleteLater()
        qapp.processEvents()


# ── 【修复6】详细条形卡片在各缩放比例下不超出视口右侧 ────────────────────────


@pytest.mark.parametrize("scale", [0.5, 0.8, 1.0, 1.3, 1.7, 2.0])
def test_list_detail_card_width_fits_viewport_across_scales(qapp, scale: float) -> None:
    selector = FileSelectorLayout()
    selector.resize(360, 640)
    selector.show()
    QTest.qWait(20)
    qapp.processEvents()
    try:
        selector._toggle_view_mode()  # card -> list
        selector._toggle_view_mode()  # list -> list_detail
        selector._card_scale = scale
        selector._card_delegate.set_card_scale(scale)
        selector._update_grid_size()
        qapp.processEvents()

        vp_w = selector._file_list.viewport().width()
        assert vp_w > 0
        assert selector._file_model._card_width <= vp_w
        assert selector._file_list.gridSize().width() <= vp_w
    finally:
        selector._cancel_folder_size_tasks(clear_cache=True)
        selector.close()
        selector.deleteLater()
        qapp.processEvents()


# ── 【修复7】流体背景失焦自动暂停设置（默认关闭）────────────────────────────


def test_fluid_pause_on_blur_setting_default_and_merge(tmp_path, monkeypatch) -> None:
    v2 = SettingsManagerV2()
    v2.reset_to_defaults()
    assert v2.get("appearance.background.fluid_pause_on_blur") is False

    # 旧配置缺键或非法值时应安全补齐为 False
    merged = v2._merge_with_defaults({"appearance": {"background": {"mode": "mica"}}})
    assert merged["appearance"]["background"]["fluid_pause_on_blur"] is False
    merged_bad = v2._merge_with_defaults(
        {"appearance": {"background": {"fluid_pause_on_blur": "yes"}}}
    )
    assert merged_bad["appearance"]["background"]["fluid_pause_on_blur"] is False


def test_appearance_settings_fluid_pause_on_blur_staging_and_revert(qapp) -> None:
    cache = SettingsStagingCache()
    cache.begin({"appearance": {"background": {"mode": "mica", "audio_effect": "fluid"}}})
    page = AppearanceSettingsPage(staging_cache=cache)
    try:
        assert page._fluid_pause_on_blur is False
        assert page._fluid_pause_on_blur_toggle is not None
        assert page._fluid_pause_on_blur_toggle.checked is False
        assert page._fluid_pause_on_blur_row is not None
        assert not page._fluid_pause_on_blur_row.isHidden()

        # 切换开关仅写暂存缓存
        page._fluid_pause_on_blur_toggle.checked = True
        assert cache.get("appearance.background.fluid_pause_on_blur") is True

        # 流体与极光模式均可见，模糊封面模式隐藏
        page._audio_effect = "aurora"
        page._update_bg_ui_state()
        assert not page._fluid_pause_on_blur_row.isHidden()
        page._audio_effect = "cover"
        page._update_bg_ui_state()
        assert page._fluid_pause_on_blur_row.isHidden()
        page._audio_effect = "fluid"
        page._update_bg_ui_state()
        assert not page._fluid_pause_on_blur_row.isHidden()

        # 丢弃暂存并刷新应恢复为 False
        cache.discard()
        page.refresh_from_staging()
        assert page._fluid_pause_on_blur is False
        assert page._fluid_pause_on_blur_toggle.checked is False
    finally:
        page.deleteLater()
        qapp.processEvents()


def test_main_window_suspend_skips_fluid_when_disabled() -> None:
    from sopeek.ui.main_window import MainWindow

    fake = MagicMock()
    fake._fluid_pause_on_blur = False
    fake._mica_material.return_value = None

    with patch(
        "components.styled_fluid_background.StyledFluidBackground.suspend_all"
    ) as mock_fluid_suspend, patch(
        "components.styled_aurora_background.StyledAuroraBackground.suspend_all"
    ) as mock_aurora_suspend:
        # 默认不暂停：失焦（freeze_frame=True）同时跳过流体与极光挂起
        MainWindow._suspend_background_renderers(fake, freeze_frame=True)
        mock_fluid_suspend.assert_not_called()
        mock_aurora_suspend.assert_not_called()

        # 开启失焦暂停：失焦时同时挂起流体与极光
        fake._fluid_pause_on_blur = True
        MainWindow._suspend_background_renderers(fake, freeze_frame=True)
        mock_fluid_suspend.assert_called_once_with(freeze_frame=True)
        mock_aurora_suspend.assert_called_once_with(freeze_frame=True)

        # 最小化（freeze_frame=False）：无论开关如何都必须挂起流体与极光
        mock_fluid_suspend.reset_mock()
        mock_aurora_suspend.reset_mock()
        fake._fluid_pause_on_blur = False
        MainWindow._suspend_background_renderers(fake, freeze_frame=False)
        mock_fluid_suspend.assert_called_once_with(freeze_frame=False)
        mock_aurora_suspend.assert_called_once_with(freeze_frame=False)


# ── 【修复9】设置页文本标签跟随主题实时更新 ──────────────────────────────────


def test_settings_pages_refresh_all_row_labels_on_theme_switch(qapp) -> None:
    from sopeek.ui.layout.settings_layout import ShortcutSettingsPage

    original_theme = tm.effective_theme()
    cache = SettingsStagingCache()
    cache.begin({"appearance": {"background": {"mode": "mica", "audio_effect": "fluid"}}})
    appearance = AppearanceSettingsPage(staging_cache=cache)
    shortcuts = ShortcutSettingsPage(staging_cache=cache)
    try:
        tm.set_theme("dark")
        appearance.refresh_theme()
        shortcuts.refresh_theme()
        dark_title = tm.text.name()
        dark_desc = tm.qss_color(tm.text_hint)
        for row in (
            appearance._audio_row,
            appearance._audio_fps_row,
            appearance._fluid_pause_on_blur_row,
        ):
            assert dark_title in row.title_label.styleSheet()
            assert dark_desc in row.desc_label.styleSheet()
        assert shortcuts._group_blocks
        first_row = shortcuts.findChildren(type(appearance._audio_row))[0]
        assert dark_title in first_row.title_label.styleSheet()

        tm.set_theme("light")
        appearance.refresh_theme()
        shortcuts.refresh_theme()
        light_title = tm.text.name()
        light_desc = tm.qss_color(tm.text_hint)
        assert light_title != dark_title
        for row in (
            appearance._audio_row,
            appearance._audio_fps_row,
            appearance._fluid_pause_on_blur_row,
        ):
            assert light_title in row.title_label.styleSheet()
            assert light_desc in row.desc_label.styleSheet()
        assert light_title in first_row.title_label.styleSheet()
        assert light_desc in shortcuts._error_label.styleSheet()
    finally:
        tm.set_theme(original_theme)
        appearance.deleteLater()
        shortcuts.deleteLater()
        qapp.processEvents()


# ── 【修复8】音视频预览区域左键双击切换播放/暂停 ────────────────────────────


@pytest.mark.parametrize(
    "surface_attr",
    [
        "_video_surface",
        "_audio_surface",
        "_fluid_background",
        "_aurora_background",
        "_cover_background",
    ],
)
def test_media_preview_surfaces_left_double_click_toggles_playback(
    qapp, surface_attr: str
) -> None:
    player = VideoPlayerLayout()
    try:
        surface = getattr(player, surface_attr)
        with patch.object(player, "toggle_play_pause", return_value=True) as mock_toggle:
            # 左键双击应触发播放/暂停并消费事件
            left_dbl = QMouseEvent(
                QEvent.Type.MouseButtonDblClick,
                QPointF(10.0, 10.0),
                QPointF(10.0, 10.0),
                Qt.LeftButton,
                Qt.LeftButton,
                Qt.NoModifier,
            )
            assert player.eventFilter(surface, left_dbl) is True
            mock_toggle.assert_called_once()

            # 右键双击不得触发播放/暂停
            mock_toggle.reset_mock()
            right_dbl = QMouseEvent(
                QEvent.Type.MouseButtonDblClick,
                QPointF(10.0, 10.0),
                QPointF(10.0, 10.0),
                Qt.RightButton,
                Qt.RightButton,
                Qt.NoModifier,
            )
            player.eventFilter(surface, right_dbl)
            mock_toggle.assert_not_called()
    finally:
        player.cleanup()
        player.deleteLater()
        qapp.processEvents()


# ── 【修复10】StyledToggle 开启态 hover 过冲不产生无效纯黑颜色 ─────────────────


def test_styled_toggle_checked_hover_overshoot_never_renders_black(qapp) -> None:
    from unittest.mock import PropertyMock

    from PySide6.QtGui import QColor, QImage

    from sopeek.ui.components.styled_toggle import StyledToggle

    toggle = StyledToggle(checked=True, size="default")
    try:
        # 使用高亮度强调色（lighter(115) 会达到 255，OutBack 过冲 > 1.0 最易触发无效 QColor）
        with patch.object(
            type(tm), "accent", new_callable=PropertyMock, return_value=QColor("#66CCFF")
        ):
            toggle._anim_progress = 1.0
            toggle._hover_progress = 1.15  # 模拟 QEasingCurve.OutBack 过冲值

            img = QImage(toggle.size(), QImage.Format_ARGB32_Premultiplied)
            img.fill(Qt.transparent)
            toggle.render(img)

            # 左侧轨道区域像素不应变为纯黑 (0, 0, 0)
            pixel = img.pixelColor(6, img.height() // 2)
            assert pixel != QColor(0, 0, 0, 255)
            assert pixel.blue() > 200
    finally:
        toggle.deleteLater()
        qapp.processEvents()
