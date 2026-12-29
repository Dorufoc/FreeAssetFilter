"""从当前 Sopeek 入口采集原生窗口和导出对话框。"""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys
import traceback
from typing import Any, Generator

BASE = Path(__file__).resolve().parent
RUNTIME = BASE / 'qa' / f'data-{os.getpid()}'
DEST = BASE / 'assets'
os.environ['SPK_DATA_DIR'] = str(RUNTIME)
os.environ['QT_SCALE_FACTOR'] = os.environ.get('SPK_CAPTURE_SCALE','1.25')
sys.path.insert(0, str(BASE.parent/'src'))
(RUNTIME/'config').mkdir(parents=True,exist_ok=True)
(RUNTIME/'config/settings.json').write_text(json.dumps({
    'version':2, 'general':{'check_updates_on_startup':False}
}),encoding='utf-8')

from PySide6.QtCore import QPoint, QTimer
from PySide6.QtWidgets import QApplication, QWidget

from sopeek.app import main as entry

ORIGINAL = entry.StartupController.schedule_startup_tasks
META: dict[str,Any] = {}
GALLERY = BASE/'山海集'


def rect(widget: QWidget, window: QWidget) -> list[int]:
    """控件在主窗口中的像素位置。"""
    pt=widget.mapTo(window,QPoint(0,0))
    scale=window.devicePixelRatioF()
    return [round(v*scale) for v in [pt.x(),pt.y(),widget.width(),widget.height()]]


def record(window: QWidget, name: str) -> None:
    """真实显示后读取该窗口的像素，不采集桌面。"""
    image=window.grab()
    if name in ('sea','choice','success','pool4'):
        import ctypes
        from PySide6.QtGui import QImage
        import win32gui
        import win32ui
        hwnd=int(window.winId())
        dc=win32gui.GetWindowDC(hwnd)
        src=win32ui.CreateDCFromHandle(dc)
        buffer=src.CreateCompatibleDC()
        bmp=win32ui.CreateBitmap()
        w,h=image.width(),image.height()
        bmp.CreateCompatibleBitmap(src,w,h)
        buffer.SelectObject(bmp)
        if ctypes.windll.user32.PrintWindow(hwnd,buffer.GetSafeHdc(),3):
            pix=bmp.GetBitmapBits(True)
            QImage(pix,w,h,QImage.Format_RGB32).save(str(BASE/'qa'/f'pw-{name}.png'))
        win32gui.DeleteObject(bmp.GetHandle())
        buffer.DeleteDC()
        src.DeleteDC()
        win32gui.ReleaseDC(hwnd,dc)
    image.save(str(DEST/f'{name}.png'))
    print('SHOT',name,image.size(),flush=True)
    META[name]=[image.width(),image.height()]
    (BASE/'qa'/('positions2.json' if 'media' in sys.argv else 'positions.json')).write_text(json.dumps(META,ensure_ascii=False,indent=2),encoding='utf8')


def dialog(name: str) -> None:
    """抓取正在显示的项目对话框。"""
    for obj in QApplication.topLevelWidgets():
        if obj.isVisible() and hasattr(obj,'close_dialog'):
            record(obj,name)
            obj.close_dialog(2 if name=='choice' else 0)
            return
    print('DIALOG?',[(type(o).__name__,o.size()) for o in QApplication.topLevelWidgets() if o.isVisible()],flush=True)


def shoot(win: Any) -> Generator[int,None,None]:
    """通过其自身点击、切换视图、拖放与导出路径驱动演示。"""
    yield 1750
    win.showNormal()
    scale=win.devicePixelRatioF()
    size=win.screen().availableGeometry()
    print('SCREEN',scale,size,flush=True)
    win.resize(1240,798)
    win.move(size.center()-win.rect().center())
    yield 1000
    files, pool = win._file_selector, win._file_pool
    if pool.items:
        pool.clear_all_without_confirmation()
        yield 600
    META['regions']={key:rect(getattr(win,'_'+key),win) for key in ['file_selector','file_pool','previewer','info_panel']}
    loc=files._file_list.viewport()
    def cards() -> dict[str,list[int]]:
        """从已有文件模型读取实测卡片坐标。"""
        out={}
        for i in range(files._file_model.rowCount()):
            card=files._file_list.visualRect(files._file_model.index(i,0))
            pt=loc.mapTo(win,card.topLeft())
            out[Path(files._row_path(i)).name]=[round(v*scale) for v in (pt.x(),pt.y(),card.width(),card.height())]
        return out
    def click(file: str) -> None:
        """通过选择器的点击处理进入预览。"""
        row=files._file_model.get_row(str(GALLERY/file))
        if row<0:
            raise ValueError((file,cards()))
        files._on_file_clicked(files._file_model.index(row,0))
    if 'media' in sys.argv:
        from live import sequence
        yield from sequence(win, GALLERY, cards, record, rect)
        return
    META['grid']=cards()
    record(win,'start')
    files.generate_thumbnails_for_current_path()
    yield 3200
    record(win,'thumbs')
    files._toggle_view_mode()
    yield 800
    META['list']=cards()
    record(win,'list')
    files._toggle_view_mode()
    yield 850
    for item,tag in [('青屿.jpg','sea'),('落日.jpg','sun'),('月升.jpg','moon'),('画册.pdf','album'),('色彩.py','code'),('原图.zip','archive'),('标题体.ttf','font'),('青屿.jpg','picked')]:
        click(item)
        yield 1150
        record(win,tag)
    win._on_theme_toggle()
    yield 1100
    record(win,'light')
    win._on_theme_toggle()
    yield 1100
    record(win,'dark')
    pool._set_drag_feedback(True)
    yield 260
    record(win,'drag')
    pool._set_drag_feedback(False)
    for i,item in enumerate(['青屿.jpg','落日.jpg','月升.jpg','画册.pdf']):
        pool.add_dropped_paths([str(GALLERY/item)])
        yield 800
        record(win,f'pool{i+1}')
    QTimer.singleShot(850,lambda: dialog('choice'))
    pool.export_selected_files()
    yield 500
    copies=RUNTIME/'export'
    copies.mkdir(exist_ok=True)
    QTimer.singleShot(950,lambda: dialog('success'))
    pool._do_export(list(pool.items), str(copies),0)
    yield 1450
    print('EXPORT',sorted(f.name for f in copies.iterdir()),flush=True)


def schedule(controller: Any) -> None:
    """在正式启动链完成后安排本次演示。"""
    ORIGINAL(controller)
    gen=shoot(controller.window)
    def advance() -> None:
        """等待交互动画及后台任务完成。"""
        try:
            ms=next(gen)
        except StopIteration:
            controller.window.close()
            QApplication.quit()
        except Exception:
            traceback.print_exc()
            QApplication.quit()
        else:
            QTimer.singleShot(ms, advance)
    QTimer.singleShot(0,advance)
    QTimer.singleShot(82000,QApplication.quit)


def run() -> int:
    """创建仅指向演示项目的空闲盘符，拍摄结束后取消该映射。"""
    global GALLERY
    letter=next(c+':' for c in 'STUVXYZ' if not Path(c+':/').exists())
    subprocess.run(['subst.exe',letter,str(BASE)],check=True)
    try:
        GALLERY=Path(letter+'/山海集')
        if not (GALLERY/'青屿.jpg').samefile(BASE/'山海集/青屿.jpg'):
            raise RuntimeError(str(GALLERY))
        entry.StartupController.schedule_startup_tasks=schedule
        return entry.main([str(entry.__file__),'--open-path',str(GALLERY)])
    finally:
        if Path(letter+'/shoot.py').samefile(BASE/'shoot.py'):
            subprocess.run(['subst.exe',letter,'/D'],check=True)


if __name__=='__main__':
    sys.exit(run())
