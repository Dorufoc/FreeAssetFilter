"""单元测试：文件池导出进度弹窗必须使用统一 StyledProgressDialog。"""

from __future__ import annotations

from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QProgressDialog

from sopeek.ui.components import StyledProgressDialog, create_progress_dialog
from sopeek.ui.components.styled_button import StyledButton
from sopeek.ui.components.styled_dialog import StyledDialog
from sopeek.ui.components.styled_progress import StyledProgress
from sopeek.ui.layout import file_pool_layout as fpl


def test_create_progress_dialog_uses_styled_components(qapp) -> None:
    """进度弹窗应由 StyledDialog + StyledProgress + StyledButton 组成且无边框。"""
    dlg = create_progress_dialog(
        title="导出进度",
        label="正在导出文件…",
        cancel_text="取消",
        minimum=0,
        maximum=4,
        animate=False,
        modal=False,
        show_close=False,
    )
    try:
        assert isinstance(dlg, StyledProgressDialog)
        assert isinstance(dlg, StyledDialog)
        assert not isinstance(dlg, QProgressDialog)
        assert bool(dlg.windowFlags() & Qt.WindowType.FramelessWindowHint)
        assert isinstance(dlg.progress_bar, StyledProgress)
        assert isinstance(dlg.cancel_button, StyledButton)
        assert dlg.close_button is None
        assert dlg.value() == 0
        assert dlg.progress_bar._value_label.text() == "0 / 4"
        assert dlg.progress_bar.height() >= dlg.progress_bar.layout().sizeHint().height()

        dlg.setValue(2)
        assert dlg.value() == 2
        assert dlg.progress_bar.value == 0.5
        assert dlg.progress_bar._value_label.text() == "2 / 4"

        # 越界值被钳制到 [minimum, maximum]
        dlg.setValue(99)
        assert dlg.value() == 4
        assert dlg.progress_bar.value == 1.0
        assert dlg.progress_bar._value_label.text() == "4 / 4"
    finally:
        dlg.finish()


def test_progress_dialog_cancel_emits_once_and_exits_exec(qapp) -> None:
    """点击取消按钮仅发射一次 canceled 并退出 exec() 返回 0。"""
    dlg = create_progress_dialog(
        title="导出进度",
        label="正在导出文件…",
        cancel_text="取消",
        minimum=0,
        maximum=5,
        animate=False,
        modal=False,
    )
    canceled_hits: list[int] = []
    dlg.canceled.connect(lambda: canceled_hits.append(1))

    QTimer.singleShot(0, dlg.cancel_button.click)
    result = dlg.exec()

    assert result == 0
    assert dlg.was_canceled() is True
    assert len(canceled_hits) == 1

    # 已取消后再调用 finish() 不应抛错或重复发信号
    dlg.finish()
    assert len(canceled_hits) == 1


def test_progress_dialog_finish_does_not_emit_canceled(qapp) -> None:
    """正常 finish() 退出 exec() 返回 1 且不发射 canceled。"""
    dlg = create_progress_dialog(
        title="导出进度",
        label="正在导出文件…",
        cancel_text="取消",
        minimum=0,
        maximum=3,
        animate=False,
        modal=False,
    )
    canceled_hits: list[int] = []
    dlg.canceled.connect(lambda: canceled_hits.append(1))

    QTimer.singleShot(0, dlg.finish)
    result = dlg.exec()

    assert result == 1
    assert dlg.was_canceled() is False
    assert canceled_hits == []


def test_progress_dialog_indeterminate_mode(qapp) -> None:
    """maximum <= minimum 时进入不确定条纹模式并忽略 setValue()。"""
    dlg = create_progress_dialog(
        title="处理进度",
        label="正在处理…",
        cancel_text="取消",
        minimum=0,
        maximum=0,
        animate=False,
        modal=False,
    )
    try:
        assert dlg.progress_bar._striped is True
        assert dlg.progress_bar.value == 1.0
        dlg.setValue(5)
        assert dlg.value() == 0
        assert dlg.progress_bar.value == 1.0
    finally:
        dlg.finish()


def test_progress_dialog_exec_returns_immediately_when_already_done(qapp) -> None:
    """exec() 调用前若已完成或取消，应立即返回而非挂起事件循环。"""
    dlg_done = create_progress_dialog(
        title="导出进度", minimum=0, maximum=1, animate=False, modal=False
    )
    dlg_done.finish()
    assert dlg_done.exec() == 1

    dlg_cancel = create_progress_dialog(
        title="导出进度", minimum=0, maximum=1, animate=False, modal=False
    )
    dlg_cancel.close_dialog(0)
    assert dlg_cancel.exec() == 0


def test_file_pool_do_export_uses_styled_progress_dialog(qapp) -> None:
    """FilePoolLayout._do_export 应使用 StyledProgressDialog 并在完成后展示结果。"""
    pool = fpl.FilePoolLayout()
    created: list[StyledProgressDialog] = []
    shown_results: list[tuple[str, str, str]] = []
    real_create = fpl.create_progress_dialog

    def _spy_create(**kwargs):
        kwargs["animate"] = False
        dlg = real_create(**kwargs)
        created.append(dlg)
        return dlg

    def _fake_dialog(_parent, title, message, _buttons, _variants=None, vertical=False, dialog_type="default"):
        shown_results.append((title, message, dialog_type))
        return 0

    def _fake_start(task, pool_name="io"):
        def _finish_soon():
            pool.update_progress.emit(1)
            pool.update_progress.emit(2)
            pool._export_finished.emit(2, 0, [])

        QTimer.singleShot(0, _finish_soon)

    try:
        with (
            patch.object(fpl, "create_progress_dialog", side_effect=_spy_create),
            patch.object(fpl, "_show_custom_dialog", side_effect=_fake_dialog),
            patch.object(fpl.thread_pools, "start", side_effect=_fake_start),
        ):
            pool._do_export(
                [{"path": "a.txt"}, {"path": "b.txt"}],
                "C:/tmp",
                mode=0,
            )

        assert len(created) == 1
        assert isinstance(created[0], StyledProgressDialog)
        assert not isinstance(created[0], QProgressDialog)
        assert created[0].value() == 2
        assert created[0].was_canceled() is False
        assert shown_results == [("导出完成", "成功导出 2 个文件。", "success")]
    finally:
        pool.deleteLater()


def test_file_pool_do_export_cancel_sets_cancel_event(qapp) -> None:
    """导出进度弹窗点击取消应置位传给后台任务的 cancel_event。"""
    pool = fpl.FilePoolLayout()
    captured_cancel_events: list = []
    created: list[StyledProgressDialog] = []
    real_create = fpl.create_progress_dialog

    def _spy_create(**kwargs):
        kwargs["animate"] = False
        dlg = real_create(**kwargs)
        created.append(dlg)
        return dlg

    def _fake_start(task, pool_name="io"):
        captured_cancel_events.append(task._cancel_event)
        QTimer.singleShot(0, created[0].cancel_button.click)

    try:
        with (
            patch.object(fpl, "create_progress_dialog", side_effect=_spy_create),
            patch.object(fpl, "_show_custom_dialog", return_value=0),
            patch.object(fpl.thread_pools, "start", side_effect=_fake_start),
        ):
            pool._do_export(
                [{"path": "a.txt"}, {"path": "b.txt"}],
                "C:/tmp",
                mode=0,
            )

        assert len(captured_cancel_events) == 1
        assert captured_cancel_events[0].is_set() is True
    finally:
        pool.deleteLater()
