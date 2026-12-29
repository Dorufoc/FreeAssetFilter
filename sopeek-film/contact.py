"""按时间生成审片图。"""
import sys
from pathlib import Path

from PIL import Image, ImageDraw

folder=Path(__file__).resolve().parent/"qa"/sys.argv[1]
files=sorted(folder.glob('t_*.png'))
w,h=424,239
for n in range(0,len(files),20):
    items=files[n:n+20]
    result=Image.new('RGB',(w*4,((len(items)+3)//4)*(h+21)),'#1b2432')
    for j,path in enumerate(items):
        im=Image.open(path)
        pos=((j%4)*w,(j//4)*(h+21))
        result.paste(im.resize((w,h)),pos)
        ImageDraw.Draw(result).text((pos[0]+8,pos[1]+h+2),path.stem,'white')
    result.save(folder/f'qa{n//20}.jpg',quality=93)
