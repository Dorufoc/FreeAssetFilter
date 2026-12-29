"""Render the original layered satin surfaces for the Sopeek film."""
from pathlib import Path

import numpy as np
from PIL import Image, ImageColor, ImageFilter

ROOT = Path(__file__).resolve().parent / 'assets'
W, H = 2560, 1440
x, y = np.meshgrid(np.linspace(0, 1, W, dtype=np.float32), np.linspace(0, 1, H, dtype=np.float32))


def color(value: str) -> np.ndarray:
    """Read an sRGB color."""
    return np.array(ImageColor.getrgb('#' + value), dtype=np.float32)


def shape(mx: float, my: float, rx: float, ry: float, angle: float, n: int, tone: str) -> Image.Image:
    """Fold one elliptic surface and light the lip separately from the underside."""
    co, si = np.float32(np.cos(angle)), np.float32(np.sin(angle))
    dx, dy = x - mx, (y - my) * 9/16
    a, b = (dx*co + dy*si)/rx, (-dx*si + dy*co)/ry
    ang = np.arctan2(b, a)
    phase = .31*n
    r = np.sqrt(a*a+b*b)
    lip = 1 + .13*np.sin(3*ang+phase) + .051*np.sin(4*ang+.2) + .035*np.cos(6*ang-1.4)
    d = (lip - r) / (.42+.18*np.cos(2*ang-1.2+phase))
    face = np.clip(d, 0, 1)
    z = .09+.62*(1-face)**2 + .20*np.cos(3*ang-.7*phase+face*2.1) + .15*np.sin(6*ang+face*2)
    z += .33*np.exp(-((face-.28-.17*np.sin(4*ang+phase))/.19)**2)
    z += .10*np.cos(ang*2-1) + .065*np.exp(-d.clip(0)*66)
    z = z.clip(0,1)
    stops = {'sky':'2e4ac8 4477ec 57a5ff 77dfff d4faff ffffff',
             'iris':'3249b3 486bf3 6597ff 90c2ff ccdcff f8faff',
             'mint':'0369c8 008df2 32c0f6 69e4fc b9f7ff ffffff'}[tone].split()
    rgb = np.array([np.interp(z,[0,.24,.52,.74,.91,1],chan) for chan in np.array([color(c) for c in stops]).T],dtype=np.float32).transpose(1,2,0)
    spec = (.88*np.exp(-abs(d)*290)+.22*np.exp(-abs(d)*49)).clip(0,1)[...,None]
    rgb += (255-rgb)*spec
    alpha = np.clip(.5+d*440,0,1)
    return Image.fromarray(np.dstack((rgb,alpha*255)).astype(np.uint8))


def render() -> None:
    """Save independent layers for camera parallax."""
    for n, args in enumerate([(.908,.934,.47,.44,-.77,'sky'),(.862,.974,.47,.33,-.64,'iris'),
                              (.797,1.095,.52,.26,-.56,'mint'),(.862,1.17,.60,.27,-.47,'sky'),
                              (.80,1.246,.61,.24,-.19,'iris')]):
        lay = shape(*args[:5],n,args[-1])
        lay = lay.resize((2048,1152), Image.Resampling.LANCZOS)
        if n == 0:
            lay = lay.convert('RGBa').filter(ImageFilter.GaussianBlur(5)).convert('RGBA')
        if n>0:
            shade = Image.new("RGBA", lay.size, '#103da0')
            shade.putalpha(lay.getchannel('A').filter(ImageFilter.GaussianBlur(30)).point(lambda c: c*.4))
            shade.alpha_composite(lay)
            lay=shade
        lay.save(ROOT / f'silk{n}.png',compress_level=2)


if __name__ == '__main__':
    render()


