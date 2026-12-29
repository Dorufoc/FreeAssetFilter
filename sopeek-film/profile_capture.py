"""在隔离的 Qt 宿主里渲染当前 Sopeek 外观页，只读取暂存预览。"""
import json
import sys

import shoot
from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

sys.path.insert(0, str(shoot.BASE.parent / 'src/sopeek/ui'))


def main() -> None:
    """直接取正式组件的性能档位与硬件加速行。"""
    app = QApplication([])
    from sopeek.ui.layout.settings_layout import AppearanceSettingsPage
    page = AppearanceSettingsPage()
    page.setAttribute(Qt.WA_DontShowOnScreen)
    page.resize(640, 800)
    page.show()
    QTest.qWait(450)
    rows = {name: shoot.rect(getattr(page, name), page) for name in
            ['_perf_row', '_perf_segmented', '_hw_row', '_hw_toggle','_audio_row','_audio_segmented']}
    print('ROWS', rows, flush=True)
    (shoot.DEST/'profiles.json').write_text(json.dumps(rows), encoding='utf8')
    for index in [2, 1, 0]:
        page._perf_segmented.set_current_index(index, animate=True)
        page._audio_segmented.set_current_index(index, animate=True)
        QTest.qWait(460)
        page.grab().save(str(shoot.DEST/f'profile{index}.png'))
    page._staging_cache.discard()
    page.close()
    app.quit()


if __name__ == '__main__':
    main()


