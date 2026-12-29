"""实录 Sopeek 的音频动态背景、视频和全局浮窗。"""
from __future__ import annotations

import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable, Generator

import win32gui
from PySide6.QtCore import QPoint
from PySide6.QtWidgets import QWidget

ROOT=Path(__file__).resolve().parent
FRAMES=ROOT/'assets/live'
FRAMES.mkdir(exist_ok=True)
LOG:dict[str,Any]={}
jobs=ThreadPoolExecutor(5)


def capture(widget: QWidget, name: str, secs: float, player: Any=None) -> Generator[int,None,None]:
    """仅从位于前景的预览区或透明浮窗逐帧取样并记录播放头。"""
    times=[]
    start=time.perf_counter()
    handle=int(widget.window().winId())
    i=0
    screen=widget.screen()
    while (elapsed:=time.perf_counter()-start)<secs:
        playing=player._mpv_manager.get_position_direct() if player is not None else None
        if player is None:
            pic=widget.grab()
        else:
            if win32gui.GetForegroundWindow()!=handle:
                yield 20
                continue
            p=widget.mapToGlobal(QPoint())
            pic=screen.grabWindow(0,p.x(),p.y(),widget.width(),widget.height())
        ext='jpg' if player is not None else 'png'
        key=f'{name}{i:04d}.{ext}'
        times.append([round(elapsed,5),playing,key])
        jobs.submit(pic.toImage().save,str(FRAMES/key),None,96 if player is not None else -1)
        i+=1
        yield max(2,round(1000*(i/45-(time.perf_counter()-start))))
    LOG[name]=times
    (ROOT/'assets/takes.json').write_text(json.dumps(LOG,ensure_ascii=False),encoding='utf8')
    print('LIVE',name,i,times[:1],times[-1:],flush=True)


def sequence(win: Any, gallery: Path, cards: Callable, record: Callable, rect: Callable) -> Generator[int,None,None]:
    """实测拖放桥、流体、极光、模糊封面和三种视频封装。"""
    files=win._file_selector
    files.generate_thumbnails_for_current_path()
    yield 1750
    files.open_external_path(str(gallery/'青屿.jpg'))
    yield 800
    win.set_floating_pool_enabled(True)
    ball=win._floating_pool
    ball.move(win.screen().availableGeometry().right()-ball.width()-35,104)
    yield 400
    win.showMinimized()
    yield 600
    record(ball,'ball')
    ball._set_drag_highlight(True)
    yield from capture(ball,'stretch',.48)
    ball._set_drag_highlight(False)
    ball._elevated_drop_accept_paths([str(gallery/'青屿.jpg')])
    yield from capture(ball,'expand',.75)
    record(ball,'one')
    for tag,path in [('two','落日.jpg'),('three','月升.jpg'),('four','画册.pdf')]:
        ball._elevated_drop_accept_paths([str(gallery/path)])
        yield from capture(ball,tag,.48)
        record(ball,tag)
    ball.set_expanded(False)
    yield from capture(ball,'close',.7)
    win.showNormal()
    win.raise_()
    win.activateWindow()
    yield 700
    record(win,'synced')
    win.set_floating_pool_enabled(False)
    win._file_pool.clear_all_without_confirmation()
    media=gallery.parent/'视听'
    files.open_external_path(str(media))
    yield 1150
    files.generate_thumbnails_for_current_path()
    yield 1700
    LOG['files']=cards()
    record(win,'media')
    files.open_external_path(str(media/'零误差.mp3'))
    yield 300
    player=win._active_media_previewer()
    print('PLAYER',type(player),flush=True)
    yield 550
    player._mpv_manager.set_volume(4,component_id=player._component_id)
    yield 1150
    for key in ['_audio_surface','_music_info_panel','_player_bar']:
        LOG[key]=rect(getattr(player,key),win)
    LOG['player']=rect(player,win)
    for mode,secs,seek in [('cover',3.45,4.6),('fluid',5.9,7.0),('aurora',8.5,11.8)]:
        win.set_audio_background_effect(mode)
        yield 1550 if mode=='aurora' else 460
        player._mpv_manager.seek(seek,component_id=player._component_id)
        yield 560
        print('MODE',mode,player._media_ready,player._current_position,player.spectrum is not None,flush=True)
        record(win,mode)
        yield from capture(player,mode,secs,player)
        print('SPECTRUM',mode,player.spectrum is not None,flush=True)
    for name,tag in [('环流.mp4','mp4'),('熔金.mov','mov'),('星云.mkv','mkv')]:
        files.open_external_path(str(media/name))
        yield 1000
        player=win._active_media_previewer()
        print('VIDEO',name,player._media_ready,player._current_position,flush=True)
        LOG['video']=rect(player._video_surface,win)
        record(win,tag)
        yield from capture(player,tag,3.8,player)
    bar=player._player_bar
    player._mpv_manager.seek(.25,component_id=player._component_id)
    yield 250
    bar._on_speed_clicked()
    yield 430
    menu=bar._speed_popup
    LOG['speedbutton']=rect(bar._speed_btn,win)
    xy=win.mapFromGlobal(menu.mapToGlobal(QPoint()))
    LOG['speedmenu']=[round(m*win.devicePixelRatioF()) for m in [xy.x(),xy.y(),menu.width(),menu.height()]]
    record(menu,'speed')
    menu.close_animated()
    (ROOT/'assets/takes.json').write_text(json.dumps(LOG,ensure_ascii=False),encoding='utf8')
    yield 480
    jobs.shutdown(wait=True)
