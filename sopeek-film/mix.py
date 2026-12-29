"""按原速保留前 60 秒，末拍收尾并匹配发布响度。"""
from pathlib import Path
import subprocess

import numpy as np

BASE = Path(__file__).resolve().parent
TRACK = BASE/'视听/零误差.mp3'
SOURCE = ['ffmpeg','-v','error','-i',str(TRACK),'-vn','-t','60']


def make() -> None:
    """制作混音与实测频带峰值时间表。"""
    subprocess.run(SOURCE+['-af','volume=-8dB,afade=t=out:st=58.94:d=1.06:curve=tri','-ar','48000','-c:a','pcm_s24le','-y',str(BASE/'audio/final.wav')],check=True)
    raw=subprocess.check_output(SOURCE+['-ar','12000','-ac','1','-f','f32le','-'])
    data=np.pad(np.frombuffer(raw,dtype=np.float32),(512,512))
    spec=np.abs(np.fft.rfft(np.lib.stride_tricks.sliding_window_view(data,1024)[::200][:3600]*np.hanning(1024)))
    edges=np.geomspace(3,500,36).astype(int)
    bands=np.stack([np.max(spec[:,a:max(b,a+1)],1) for a,b in zip(edges,edges[1:])],1)
    bands=np.clip((np.log10(bands+1e-3)+1)/3,0,1)
    (BASE/'assets/levels.bin').write_bytes((bands*255).astype('uint8').tobytes())


if __name__=='__main__':
    make()
