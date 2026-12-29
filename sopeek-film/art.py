"""制作 Sopeek 预览的原创山海组图、画册和配套文件。"""
from __future__ import annotations

import shutil
import zipfile
from pathlib import Path

import fitz
import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE = Path(__file__).resolve().parent
ICONS = HERE.parent / "src/sopeek/resources/icons"
GALLERY = HERE / "山海集"
FONT = ICONS / "庞门正道标题体.ttf"
MONO = ICONS / "FiraCode-VF.ttf"
W, H = 2400, 1350
PALETTES = [
    "05324e 33aab3 fde7b3 fffada 295c72 031729 65cfc3",
    "42124a d95360 ffa247 ffe899 932637 201336 fe945b",
    "131b45 485da1 d197c9 fffadf 323873 0a1236 98a9fb",
    "133746 2a686c a7f9c2 fffbd0 17555a 061e26 1da78e",
    "4a74c3 96dff0 f9f3dc ffffff 4466a2 16254e 62a2cf",
    "893939 eeac67 f5dbae fffede 993b29 331d2c f99456",
    "322c6f 7964c4 fac9df fff5aa 623d87 201835 f6869e",
    "162431 43627f c8d7d5 fffef0 345775 131f30 88b3c1",
    "024d74 4aafbf f6b989 fff8da 246884 071e37 fbb691",
]
TITLES = ["青屿", "落日", "月升", "松风", "云海", "赤湾", "晚霞", "霜降", "归航"]


def paint(n: int) -> Image.Image:
    """绘制多层山脊、夕照、湖面和帆船。"""
    rand = np.random.default_rng(131 + n)
    top, mid, air, sun, rock, front, water = np.array(
        [list(bytes.fromhex(c)) for c in PALETTES[n].split()], dtype=np.float32)
    x = np.arange(W, dtype='f') / W
    y = np.arange(H, dtype='f')[:, None] / H
    cx = [.63,.35,.49,.7,.42,.6,.31,.54,.35][n]
    cy = [.36,.41,.30,.22,.37,.27,.3,.23,.42][n]
    radius = [.189,.24,.128,.124,.196,.20,.18,.175,.2][n]
    d = np.sqrt(((x-cx)*W/H)**2+(y-cy)**2)
    sky = np.stack([np.interp(y[:,0], [0,.34,.58,.68,1],[a,b,c,b,a])
                    for a,b,c in zip(top,mid,air)], axis=1)[:,None,:].astype('f')
    k = (np.exp(-d*4.9)*.94)[:,:,None]
    col = sky*(1-k)+k*air
    col[d<radius] = sun
    # 游丝状薄云
    for _ in range(36):
        a = rand.uniform(.11,.52)
        edge = a + rand.uniform(-.009,.006)*x + .0015*np.sin(x*12+n)
        blend = np.maximum(0,1-np.abs(y-edge)/rand.uniform(.0005,.004))*np.maximum(0,1-np.abs(x-rand.random())/.16)
        col += blend[:,:,None]*rand.uniform(3,21)
    line=.663
    for j in range(8):
        ridge = .47+.033*j+rand.uniform(-.049,.03)
        ridge -= np.abs((x-cx)+.25*np.sin(j*3.1+n))**1.38*rand.uniform(.28,.63)
        for freq in (5,11,23,57,108,212,546,1211):
            ridge+=np.interp(x,np.linspace(0,1,freq),rand.uniform(-1,1,freq)).astype('f')*(.21/freq**.77)
        ridge=np.minimum(.65, ridge)
        shade=(j/7)**1.1
        ink = rock*(1-shade)+front*shade
        mist=np.clip((y-ridge)*1.5+(.53-j*.083),0,.84)[:,:,None]
        thermal=np.exp(-np.abs(x-cx)*5)[None,:,None]
        layer=ink+(air-ink)*mist*(.57+.52*thermal)
        if j>4:
            layer += (x*.5+np.sin(31*x+j)*.2)[None,:,None]*7
        mask=(y>ridge)&(y<line-.031+j*.009+rand.uniform(-.001,.001,W))
        col[mask]=layer[mask]
    shore=int(H*line)
    for row in range(shore,H):
        v=(row-shore)/(H-shore)
        spread=int(3+v*36)
        noise=np.interp(x,np.linspace(0,1,47),rand.uniform(-spread,spread,47)).astype(int)
        mirror=col[np.clip(int(shore-4-v*H*.28)+noise//7,0,shore-1),np.clip(np.arange(W)+noise,0,W-1)]
        sparkle=np.exp(-np.abs(x-cx)/(v*.34+.14))[:,None]
        blue=front+(water-front)*(.68-v*.6)
        col[row]=(mirror*.53+blue*.47)*(1-sparkle*.74)+sun*sparkle*.70
        col[row]+=rand.uniform(-4,4)
    img=Image.fromarray(np.clip(col,0,255).astype('uint8'))
    draw=ImageDraw.Draw(img,'RGBA')
    for _ in range(5500):
        h=rand.uniform(0,1)
        xx=rand.random()*W
        yy=(line+h*.34)*H
        length=rand.uniform(3,30)*(1+2*h)
        reflected=abs(xx/W-cx)<rand.uniform(.01,.05+.11*h)
        draw.line((xx,yy,xx+length,yy),fill=(255,250,205,rand.integers(68,217).item() if reflected else 24),width=int(1+2.6*h))
    for _ in range(10):
        xx,yy=rand.uniform(.15,.33)*W,rand.uniform(.16,.31)*H
        if cx<.45:
            xx=W-xx
        q=rand.uniform(5,19)
        draw.line((xx-q,yy-q*.38,xx,yy,xx+q*.38,yy-q*.4,xx+q,yy-q*.48),fill=(*map(int,front),200),width=3)
    bx=(cx+(-.1 if n%2==0 else .115))*W
    by=.772*H
    draw.polygon([(bx-56,by),(bx+49,by),(bx+36,by+12),(bx-42,by+12)],fill='#101d29')
    draw.line((bx,by,bx,by-140),fill='#131d21',width=3)
    draw.polygon([(bx-4,by-137),(bx-4,by-8),(bx-55,by-8)],fill='#fff9d8')
    draw.polygon([(bx+4,by-115),(bx+4,by-8),(bx+44,by-8)],fill='#ef6b38')
    for i in range(51):
        xx=bx+rand.uniform(-8,8)
        draw.line((xx-35*(1-i/55),by+14+2*i,xx+35*(1-i/55),by+14+2*i),fill=(255,232,156,int(117*(1-i/55))),width=2)
    grain=rand.normal(0,3.8,(H,W,1)).astype('f')
    return Image.fromarray(np.clip(np.asarray(img)+grain,0,255).astype('uint8'))


def main() -> None:
    """准备演示文件及自托管字体。"""
    GALLERY.mkdir(exist_ok=True)
    shutil.copyfile(FONT,HERE/'fonts/Title.ttf')
    shutil.copyfile(MONO,HERE/'fonts/Mono.ttf')
    shutil.copyfile(ICONS/'SPK-main.png',HERE/'assets/logo.png')
    shutil.copyfile(FONT,GALLERY/'标题体.ttf')
    for n,name in enumerate(TITLES):
        out=GALLERY/(name+'.jpg')
        if not out.exists():
            paint(n).save(out,quality=94,subsampling=0)
        if n<3:
            shutil.copyfile(out,HERE/f'assets/land{n}.jpg')
    with fitz.open() as book:
        for i in [0,1,2]:
            page=book.new_page(width=960,height=540)
            page.draw_rect(page.rect,color=None,fill=(.96,.947,.9))
            pic=Image.open(GALLERY/(TITLES[i]+'.jpg')).crop((433,0,1953,1350))
            pic.save(HERE/'qa'/f'print{i}.jpg',quality=95)
            page.insert_image(fitz.Rect(372,16,944,524),filename=str(HERE/'qa'/f'print{i}.jpg'))
            page.insert_font(fontname='Title',fontfile=str(FONT))
            page.insert_text((37,62),'SEASCAPES    /    VOL. 0'+str(i+1),fontname='hebo',fontsize=14,color=(.03,.2,.225))
            page.insert_text((30,254),'山海集' if i==0 else TITLES[i],fontname='Title',fontsize=98,color=(.03,.2,.225))
            page.insert_text((42,301),'山与海之间的九种色彩',fontname='Title',fontsize=25,color=(.03,.2,.225))
            for j,c in enumerate(PALETTES[i].split()[:4]):
                page.draw_circle((56+j*36,471),15,fill=tuple(a/255 for a in bytes.fromhex(c)),color=None)
        book.save(HERE/'qa/album.pdf',garbage=4,deflate=True)
    shutil.copyfile(HERE/'qa/album.pdf',GALLERY/'画册.pdf')
    (GALLERY/'色彩.py').write_text('''"""从山海集的插画提取配色。"""
from pathlib import Path

from PIL import Image


def palette(path: Path, count: int = 5) -> list[str]:
    """读取画面的主要颜色。"""
    with Image.open(path) as image:
        image.thumbnail((320, 180))
        swatch = image.convert("RGB").quantize(colors=count)
        rgb = swatch.getpalette()
        return [
            "#%02x%02x%02x" % tuple(rgb[i:i + 3])
            for i in range(0, count * 3, 3)
        ]


for cover in Path(".").glob("*.jpg"):
    print(cover.stem, palette(cover))
''',encoding='utf8')
    with zipfile.ZipFile(GALLERY/'原图.zip','w') as z:
        for name in TITLES[:5]:
            z.write(GALLERY/(name+'.jpg'),'山海集/'+name+'.jpg')


if __name__=='__main__':
    main()
