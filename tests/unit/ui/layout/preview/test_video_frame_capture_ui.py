# -*- coding: utf-8 -*-
"""视频静帧顶栏按钮与导出弹窗 UI 单元测试。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List

import pytest
from PySide6.QtCore import QObject, Signal
from PySide6.QtGui import QColor, QImage
from PySide6.QtWidgets import QApplication

from sopeek.services.video_frame_service import VideoFrameMetadata
from sopeek.ui.layout.preview.video_frame_dialog import VideoFrameExportDialog
from sopeek.ui.layout.preview import video_player_layout as vpl

pytestmark = pytest.mark.unit


class _DummyMPV(QObject):
    stateChanged = Signal(object)
    bufferingChanged = Signal(bool)
    coreIdleChanged = Signal(bool)
    positionChanged = Signal(float, float)
    volumeChanged = Signal(int)
    mutedChanged = Signal(bool)
    speedChanged = Signal(float)
    fileLoaded = Signal(str)
    fileEnded = Signal(int)

    def register_component(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def unregister_component(self, *_args: Any, **_kwargs: Any) -> None:
        pass

    def is_initialized(self) -> bool:
        return True

    def is_core_operational(self) -> bool:
        return True

    def set_window_id(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def set_volume(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def set_speed(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def load_file(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def play(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def pause(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def stop(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def set_loop(self, *_args: Any, **_kwargs: Any) -> bool:
        return True

    def get_duration(self) -> float:
        return 60.0

    def get_position(self) -> float:
        return 15.0

    def is_playing(self) -> bool:
        return True

    def is_paused(self) -> bool:
        return False

    def is_core_idle(self) -> bool:
        return False

    def get_audio_tracks(self) -> List[Dict[str, Any]]:
        return []

    def get_subtitle_tracks(self) -> List[Dict[str, Any]]:
        return []


def _sample_image() -> QImage:
    img = QImage(320, 180, QImage.Format.Format_ARGB32)
    img.fill(QColor(25, 35, 50))
    return img


def _sample_meta() -> VideoFrameMetadata:
    return VideoFrameMetadata(
        file_path="C:/videos/sample.mp4",
        file_name="sample.mp4",
        position_seconds=15.0,
        duration_seconds=60.0,
        time_label="拍摄时间",
        time_value="2026-06-01 12:00:00",
        location="31.2304°N, 121.4737°E",
        device="DJI Pocket 3",
        device_params="3840×2160 · 60fps · HEVC",
    )


class TestVideoFrameExportDialog:
    """导出弹窗开关、动态勾选项、偏好策略与复制关闭行为。"""

    def test_default_enabled_and_all_fields_checked(self, qapp) -> None:
        dlg = VideoFrameExportDialog(_sample_image(), _sample_meta(), animate=False)
        assert dlg._info_toggle.checked is True
        assert dlg.current_output_image().height() > 180
        assert set(dlg.selected_keys()) == {
            "name", "path", "progress", "capture_time", "location", "device", "params"
        }
        dlg.deleteLater()

    def test_toggle_anchor_top_keeps_position_and_footer_stable(self, qapp) -> None:
        dlg = VideoFrameExportDialog(_sample_image(), _sample_meta(), animate=False)
        dlg.show_dialog()
        qapp.processEvents()
        pos_on = dlg.pos()
        h_on = dlg.height()

        dlg._info_toggle.checked = False
        qapp.processEvents()
        assert dlg.pos().y() == pos_on.y()
        assert dlg.height() < h_on

        # 底部操作按钮应始终紧贴内容区底部
        content_bottom = dlg._content_widget.height()
        copy_bottom = dlg._copy_btn.mapTo(
            dlg._content_widget, dlg._copy_btn.rect().bottomRight()
        ).y()
        assert 12 <= content_bottom - copy_bottom <= 24

        dlg._info_toggle.checked = True
        qapp.processEvents()
        assert dlg.pos().y() == pos_on.y()
        assert dlg.height() == h_on
        dlg.close_dialog(0)
        dlg.deleteLater()

    def test_toggle_off_collapses_options_and_returns_original_size(self, qapp) -> None:
        dlg = VideoFrameExportDialog(_sample_image(), _sample_meta(), animate=False)
        dlg._info_toggle.checked = False
        assert dlg._options_panel.isHidden() is True
        assert dlg.current_output_image().height() == 180
        dlg.deleteLater()

    def test_copy_writes_clipboard_and_closes_dialog(self, qapp) -> None:
        saved: List[Dict[str, Any]] = []
        closed_flag: List[bool] = []
        dlg = VideoFrameExportDialog(
            _sample_image(),
            _sample_meta(),
            pref_mode="remember",
            on_prefs_changed=lambda p: saved.append(p),
            animate=False,
        )
        dlg.closing.connect(lambda _r: closed_flag.append(True))
        dlg._checkboxes["location"].checked = False
        dlg._on_copy_clicked()

        clip_img = QApplication.clipboard().image()
        assert not clip_img.isNull()
        assert clip_img.height() > 180
        assert closed_flag == [True]
        assert saved and saved[0]["unchecked_keys"] == ["location"]
        dlg.deleteLater()

    def test_reset_mode_ignores_initial_prefs_and_does_not_persist(self, qapp) -> None:
        saved: List[Dict[str, Any]] = []
        dlg = VideoFrameExportDialog(
            _sample_image(),
            _sample_meta(),
            pref_mode="reset",
            initial_prefs={"show_info_bar": False, "unchecked_keys": ["name", "progress"]},
            on_prefs_changed=lambda p: saved.append(p),
            animate=False,
        )
        assert dlg._info_toggle.checked is True
        assert "name" in dlg.selected_keys()
        assert "progress" in dlg.selected_keys()
        dlg._on_copy_clicked()
        assert saved == []
        dlg.deleteLater()

    def test_preview_is_frameless_centered_and_resolution_hint_removed(self, qapp) -> None:
        dlg = VideoFrameExportDialog(_sample_image(), _sample_meta(), animate=False)
        dlg.show_dialog()
        qapp.processEvents()
        # 默认隐藏分辨率变化提示行
        assert dlg._status_label.isHidden() is True
        # 预览画布无外边框，且内部绘制矩形严格对称居中
        assert not hasattr(dlg, "_preview_frame")
        draw_rect = dlg._preview_widget.target_draw_rect()
        cw = float(dlg._preview_widget.width())
        ch = float(dlg._preview_widget.height())
        assert not draw_rect.isEmpty()
        assert draw_rect.center().x() == pytest.approx(cw / 2.0, abs=0.5)
        assert draw_rect.center().y() == pytest.approx(ch / 2.0, abs=0.5)
        assert draw_rect.left() >= 0.0 and draw_rect.right() <= cw + 0.5
        assert draw_rect.top() >= 0.0 and draw_rect.bottom() <= ch + 0.5

        # 竖屏图同样严格居中不溢出
        tall = QImage(180, 360, QImage.Format.Format_ARGB32)
        tall.fill(QColor(80, 90, 110))
        dlg._preview_widget.set_image(tall)
        tall_rect = dlg._preview_widget.target_draw_rect()
        assert tall_rect.center().x() == pytest.approx(cw / 2.0, abs=0.5)
        assert tall_rect.center().y() == pytest.approx(ch / 2.0, abs=0.5)
        assert tall_rect.height() == pytest.approx(ch, abs=0.5)
        dlg.close_dialog(0)
        dlg.deleteLater()

    def test_default_save_path_includes_capture_date_and_avoids_overwrite(
        self, qapp, tmp_path: Path
    ) -> None:
        from datetime import datetime

        video = tmp_path / "trip.mp4"
        video.write_bytes(b"mp4")
        meta = _sample_meta()
        meta.file_path = str(video)
        meta.file_name = video.name
        meta.position_seconds = 75.0  # 01-15

        dlg = VideoFrameExportDialog(_sample_image(), meta, animate=False)
        dlg._captured_at = datetime(2027, 1, 2, 14, 30, 5)
        first = Path(dlg._default_save_path())
        assert first.name == "trip_01-15_20270102_143005.png"

        # 模拟同名文件已存在时自动追加序号防覆盖
        first.write_bytes(b"png")
        second = Path(dlg._default_save_path())
        assert second.name == "trip_01-15_20270102_143005_1.png"
        dlg.deleteLater()

    def test_subtitle_toggle_hidden_without_subtitle(self, qapp) -> None:
        dlg = VideoFrameExportDialog(_sample_image(), _sample_meta(), animate=False)
        assert dlg._subtitle_row.isHidden() is True
        assert dlg._subtitle_toggle.checked is False
        dlg.deleteLater()

    def test_subtitle_toggle_visible_default_off_and_switches_frame(self, qapp) -> None:
        clean = QImage(320, 180, QImage.Format.Format_ARGB32)
        clean.fill(QColor(18, 28, 42))
        subtitled = clean.copy()
        # 模拟原视频画面底部压制了亮色特效字幕
        for x in range(80, 240):
            for y in range(145, 165):
                subtitled.setPixelColor(x, y, QColor(255, 255, 255))

        dlg = VideoFrameExportDialog(
            clean,
            _sample_meta(),
            subtitled_image=subtitled,
            animate=False,
        )
        assert dlg._subtitle_row.isHidden() is False
        assert dlg._subtitle_toggle.checked is False
        # 默认关闭：输出画面区为纯净无字幕帧
        out_off = dlg.current_output_image()
        assert out_off.pixelColor(160, 155) == QColor(18, 28, 42)
        bar_color_off = out_off.pixelColor(10, out_off.height() - 5)

        # 开启开关：输出画面区切换为 MPV/libass 原生带字幕帧，且底部配色稳定取自纯净帧
        dlg._subtitle_toggle.checked = True
        out_on = dlg.current_output_image()
        assert out_on.pixelColor(160, 155) == QColor(255, 255, 255)
        bar_color_on = out_on.pixelColor(10, out_on.height() - 5)
        assert bar_color_on == bar_color_off
        dlg.deleteLater()

    def test_capture_task_fetches_subtitled_frame_only_when_active(
        self, qapp, monkeypatch, tmp_path: Path
    ) -> None:
        from sopeek.services import video_frame_service as vfs

        calls: List[bool] = []
        clean = _sample_image()
        subbed = _sample_image()
        subbed.setPixelColor(10, 10, QColor(255, 230, 0))

        def _fake_capture(_mgr, _path, _pos, component_id="", include_subtitles=True):
            calls.append(bool(include_subtitles))
            return subbed.copy() if include_subtitles else clean.copy()

        monkeypatch.setattr(vfs, "capture_video_frame_to_image", _fake_capture)
        monkeypatch.setattr(
            vfs,
            "extract_video_frame_metadata",
            lambda *_args, **_kwargs: _sample_meta(),
        )

        class _SubMPV:
            def __init__(self, active: bool) -> None:
                self._active = active

            def get_subtitle_state(self) -> Dict[str, Any]:
                return {"has_active_subtitle": self._active}

        video = tmp_path / "sub_test.mp4"
        video.write_bytes(b"mp4")

        # 无字幕：只抓纯净帧
        emitted: List[tuple] = []
        task_no_sub = vpl._FrameCaptureTask(_SubMPV(False), str(video), 1.0, 10.0, "c", 1)
        task_no_sub.done.connect(lambda *args: emitted.append(args))
        task_no_sub.run()
        assert calls == [False]
        assert emitted[0][4] is None

        # 有字幕：同帧先抓纯净帧，再抓 MPV 原生字幕帧
        calls.clear()
        emitted.clear()
        task_sub = vpl._FrameCaptureTask(_SubMPV(True), str(video), 1.0, 10.0, "c", 2)
        task_sub.done.connect(lambda *args: emitted.append(args))
        task_sub.run()
        assert calls == [False, True]
        assert isinstance(emitted[0][4], QImage)
        assert emitted[0][4].pixelColor(10, 10) == QColor(255, 230, 0)


class TestVideoPlayerToolbarHost:
    """VideoPlayerLayout 顶栏实现 unified_action_host 并按模式切换按钮状态。"""

    def test_toolbar_host_and_video_vs_audio_state(self, qapp, monkeypatch, tmp_path: Path) -> None:
        dummy = _DummyMPV()
        monkeypatch.setattr(vpl, "MPVManager", lambda: dummy)
        player = vpl.VideoPlayerLayout()
        assert player.unified_action_host() is player._top_bar
        assert player._capture_frame_btn.isEnabled() is False

        video = tmp_path / "test.mp4"
        video.write_bytes(b"mp4")
        player.set_file(str(video), is_audio=False)
        player._on_file_loaded(str(video))
        assert player._capture_frame_btn.isHidden() is False
        assert player._capture_frame_btn.isEnabled() is True

        audio = tmp_path / "song.mp3"
        audio.write_bytes(b"mp3")
        player.set_file(str(audio), is_audio=True)
        assert player._capture_frame_btn.isHidden() is True
        assert player._capture_frame_btn.isEnabled() is False
        player.cleanup()
        player.deleteLater()

    def test_toolbar_empty_info_holder_hidden_keeps_uniform_spacing(self, qapp) -> None:
        from sopeek.ui.layout.preview.preview_toolbar import PreviewToolbarFrame
        from components.styled_button import StyledButton

        bar = PreviewToolbarFrame()
        bar.resize(400, 48)
        lead_btn = StyledButton("A", variant="ghost", size="sm")
        lead_btn.setFixedSize(32, 32)
        trail_btn_1 = StyledButton("B", variant="ghost", size="sm")
        trail_btn_1.setFixedSize(32, 32)
        trail_btn_2 = StyledButton("C", variant="ghost", size="sm")
        trail_btn_2.setFixedSize(32, 32)
        bar.add_leading(lead_btn)
        bar.add_trailing(trail_btn_1)
        bar.add_trailing(trail_btn_2)
        bar._reflow()
        bar._center_layout.activate()
        bar.show()
        qapp.processEvents()

        assert bar._info_holder.isHidden() is True
        gap_ab = trail_btn_1.mapTo(bar, trail_btn_1.rect().topLeft()).x() - (
            lead_btn.mapTo(bar, lead_btn.rect().topRight()).x() + 1
        )
        gap_bc = trail_btn_2.mapTo(bar, trail_btn_2.rect().topLeft()).x() - (
            trail_btn_1.mapTo(bar, trail_btn_1.rect().topRight()).x() + 1
        )
        assert gap_ab == gap_bc == bar._GAP
        bar.deleteLater()

    def test_capture_pauses_video_and_resumes_after_close_or_failure(
        self, qapp, monkeypatch, tmp_path: Path
    ) -> None:
        class _StatefulMPV(_DummyMPV):
            def __init__(self) -> None:
                super().__init__()
                self.playing = True
                self.paused = False
                self.events: List[str] = []

            def is_playing(self) -> bool:
                return self.playing

            def is_paused(self) -> bool:
                return self.paused

            def pause(self, component_id: str = "") -> bool:
                self.paused = True
                self.playing = False
                self.events.append("pause")
                return True

            def play(self, component_id: str = "") -> bool:
                self.paused = False
                self.playing = True
                self.events.append("play")
                return True

        dummy = _StatefulMPV()
        monkeypatch.setattr(vpl, "MPVManager", lambda: dummy)
        monkeypatch.setattr(vpl._FrameCaptureTask, "start", lambda self: None)

        player = vpl.VideoPlayerLayout()
        video = tmp_path / "pause_test.mp4"
        video.write_bytes(b"mp4")
        player.set_file(str(video), is_audio=False)
        player._on_file_loaded(str(video))
        dummy.events.clear()
        dummy.playing = True
        dummy.paused = False

        # 播放中点击截取：立即暂停等待
        assert player.capture_current_frame() is True
        assert dummy.paused is True
        assert "pause" in dummy.events
        assert player._resume_after_capture is True

        # 失败回调：恢复原本播放态
        player._on_frame_capture_done(player._capture_token, None, None, "模拟失败")
        assert dummy.playing is True
        assert dummy.paused is False

        # 暂停中点击截取：不额外触发 play/pause，关闭后保持暂停
        dummy.events.clear()
        dummy.playing = False
        dummy.paused = True
        assert player.capture_current_frame() is True
        assert dummy.events == []
        player._on_frame_capture_done(player._capture_token, None, None, "模拟失败")
        assert dummy.paused is True
        assert dummy.events == []

        # 成功回调弹出弹窗前必须立即隐藏 OSD
        hide_calls: List[bool] = []
        orig_hide = player._player_bar.hide_osd
        monkeypatch.setattr(player._player_bar, "hide_osd", lambda: (hide_calls.append(True), orig_hide()))
        assert player.capture_current_frame() is True
        player._on_frame_capture_done(
            player._capture_token, _sample_image(), _sample_meta(), ""
        )
        assert hide_calls == [True]
        if player._active_frame_dialog is not None:
            player._active_frame_dialog.close_dialog(0)
        player.cleanup()
        player.deleteLater()
