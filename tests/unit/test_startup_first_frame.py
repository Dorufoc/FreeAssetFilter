"""主窗口启动必须等到轻量客户区已绘制。"""
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMainWindow, QWidget

from sopeek.app.startup import StartupController


def test_reveal_waits_for_content_paint_and_runs_once(qapp: QApplication) -> None:
    """即使窗口已显示，内容绘制被延迟时也不能提前揭开。"""
    window = QMainWindow()
    content = QWidget()
    window.setCentralWidget(content)
    content.setUpdatesEnabled(False)
    controller = StartupController(qapp, window)
    reveals = []
    controller.first_frame_ready.connect(lambda: reveals.append(True))
    try:
        controller.show_startup_window()
        QTest.qWait(80)
        assert not reveals
        assert window.windowOpacity() == 0
        content.setUpdatesEnabled(True)
        QTest.qWait(110)
        assert reveals == [True]
        assert window.windowOpacity() == 1
        content.repaint()
        QTest.qWait(60)
        assert reveals == [True]
    finally:
        window.close()
        window.deleteLater()
