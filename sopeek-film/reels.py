"""创建三种封装的无声几何动画，并备好演示音乐。"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

FOLDER = Path(__file__).resolve().parent/'视听'
MUSIC = Path('C:/CloudMusic/三Z-STUDIO,HOYO-MiX - 零误差.mp3')


def generate() -> None:
    """将同一空间中的多层扭曲曲面投影，分别用三组颜色渲染。"""
    FOLDER.mkdir(exist_ok=True)
    shutil.copyfile(MUSIC,FOLDER/'零误差.mp3')
    u=np.linspace(0,2*np.pi,401)
    w,h=1600,900
    for idx,(name,rgb) in enumerate([('环流.mp4',[55,229,237]),('熔金.mov',[255,143,48]),('星云.mkv',[179,132,255])]):
        ink=np.array(rgb)
        target=FOLDER/name
        enc=subprocess.Popen(['ffmpeg','-hide_banner','-loglevel','error','-y','-f','rawvideo','-s','1600x900','-r','30','-pix_fmt','rgb24','-i','-','-an','-c:v','libx264','-preset','veryfast','-crf','13','-pix_fmt','yuv420p',str(target)],stdin=subprocess.PIPE)
        for i in range(168):
            t=i/30*1.25+idx
            canvas=Image.new('RGB',(w,h),(5,10,23))
            draw=ImageDraw.Draw(canvas,'RGBA')
            for j in range(104):
                v=j/103
                a=u+.19*np.cos(3*u-t+v)
                r=334+91*np.cos(3*u+t+v*3)+78*np.cos(u*2+v*2+t)
                x=r*np.cos(a)
                y=r*np.sin(a)
                z=181*np.sin(3*u+v*3+t*.8)+145*(v-.5)
                b=.28+.6*np.cos(.77*t)
                c=.5+.53*np.sin(.94*t)
                X=x*np.cos(b)+z*np.sin(b)
                Z=z*np.cos(b)-x*np.sin(b)
                Y=y*np.cos(c)+Z*np.sin(c)
                Z=Z*np.cos(c)-y*np.sin(c)
                f=(1.08+.14*np.sin(t-1))/(1-Z/1580)
                points=np.stack((800+f*(X*np.cos(t*.23)-Y*np.sin(t*.23)),450+f*(Y*np.cos(t*.23)+X*np.sin(t*.23))),axis=1)
                k=(np.sin(v*12-t*3)+1)/2
                color=ink*(.48+.48*k)+np.array([55,49,42])*k**3
                draw.line([tuple(p) for p in points.astype(int).tolist()],(*np.clip(color,0,255).astype(int).tolist(),190 if j%9 else 250),width=2 if j%9 else 4)
            bloom=canvas.resize((200,113)).filter(ImageFilter.GaussianBlur(3)).resize((w,h))
            from PIL import ImageChops
            enc.stdin.write(ImageChops.screen(canvas,bloom).tobytes())
        enc.stdin.close()
        if enc.wait():
            raise RuntimeError(name)
        print(name,flush=True)


if __name__=='__main__':
    generate()
