// 整段采用原速前 60 秒。主底鼓落在 1.2、20.4 和 39.6 秒。
export const DUR=60, FPS=60, BPM=100, BEAT=60/BPM, b=n=>n*BEAT;
export const revealOn=(hit,duration,reveal=0)=>hit-duration*reveal;
export const frame=t=>Math.max(0,Math.min(3599,Math.round(t*FPS)));
export const events={
  logo:b(2), browser:b(6), play:b(9), fluid:b(14), aurora:b(22),
  cinema:b(34), mov:b(38), mkv:b(42), speed:b(45), formats:b(47),
  files:b(50), pdf:b(51.5), code:b(52.8), kernel:b(54), profiles:b(60), minimize:b(64), desktop:b(66),
  drag:b(70), open:b(72), two:b(74), three:b(76), four:b(78), close:b(81),
  sync:b(82), export:b(86), success:b(91), resolve:b(94), finish:b(98)
};
export const SHOTS=[
 ['100+ 种格式',0],['预览墙',2],['视听文件',6],['模糊封面',9],['流体',14],['极光频谱',22],
 ['MP4',34],['MOV',38],['MKV 与倍速',42],['16 种视频格式',47],
 ['图片、画册、代码',50],['Rust 扫描实测',54],['性能三档',60],['收起主窗口',64],['全局浮窗',66],
 ['松手入池',70],['连续收集',74],['同步',81],['导出方式',86],['导出完成',91],['开源落版',94]
].map(([id,n],i,a)=>({id,t0:b(n),t1:b(a[i+1]?.[1]??100)}));
export const DROPS=[b(2),b(34),b(66)];
export const HOLDS=[[b(98),DUR]];
export const ACTIVE=['MP4','MOV','MKV'];
export const EXT=['MP4','AVI','MOV','MKV','M4V','MXF','3GP','MPG','WMV','WEBM','VOB','OGV','RMVB','M2TS','TS','MTS'];
export const BOX=[789,182,1517,851]; // 文件窗口里媒体播放器的实测矩形
export const GRID=[[393,777],[674,581],[674,382],[392,579]];
export const DROPTIMES=[events.open,events.two,events.three,events.four];
