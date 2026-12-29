"""计算用于暗色片场的相交玻璃边缘和磨砂底材。"""
from pathlib import Path

import numpy as np
from PIL import Image

ROOT=Path(__file__).resolve().parent/'assets'


def plate() -> None:
    """在高分辨率下计算透明镜片的色散和高光。"""
    y,x=np.mgrid[-1.15:1.15:1650j,-1.15:1.15:1650j].astype('f')
    r=np.hypot(x,y)
    a=np.arctan2(y,x)
    def band(mid: float,sd: float) -> np.ndarray:
        """计算边缘高光宽度。"""
        return np.exp(-((r-mid)/sd)**2)
    def light(mid: float,n: float) -> np.ndarray:
        """控制沿切线移动的光源。"""
        return (.5+.5*np.cos(a-mid))**n
    strength=light(-2.4,4)+.87*light(.66,8)+.31*light(2,17)
    shape=(band(1,.0016)*.96+band(.993,.0025)*.72+band(.987,.007)*.2+
           band(.979,.029)*.32+band(1.007,.05)*.14+band(.97,.17)*.18)
    caustic = .56*band(.955,.012)*light(-2.54,13)+.72*band(.976,.006)*light(.38,12)
    alpha=shape*(.15+strength)+caustic+.09*(r<1)*r**2+.17*band(.79,.2)*light(1.1,9)
    inner=np.minimum(1,band(.999,.004)+light(-2.36,15)+light(.44,15)*.85)
    rgb=np.stack([45+210*inner,177+78*inner,211+44*inner,255*alpha],axis=2)
    Image.fromarray(np.clip(rgb,0,255).astype('uint8')).save(ROOT/'lens.png')
    y,x=np.mgrid[-.6:.6:1440j,-1.0667:1.0667:2560j].astype('f')
    def pool(cx: float, cy: float, sx: float, sy: float) -> np.ndarray:
        """生成带方向的漫射照明。"""
        return np.exp(-(((x-cx)/sx)**2+((y-cy)/sy)**2))[:,:,None]
    bg=np.array([6,13,23])+pool(.76,-.48,.73,.65)*[15,47,62]+pool(-.65,.65,.74,.58)*[6,54,57]+pool(-.88,-.7,.67,.54)*[19,24,42]
    bg+=np.random.default_rng(67).normal(0,1.52,x.shape)[:,:,None]
    Image.fromarray(bg.clip(0,255).astype('uint8')).save(ROOT/'plate.png')


if __name__=='__main__':
    plate()
