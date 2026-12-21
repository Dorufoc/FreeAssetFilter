/**
 * Sopeek v2.0.0 60 秒官方宣传片时间轴与七幕独立英雄镜头定义
 *
 * 01 光影唤醒 (0.0–7.5s)   : 3D 柔体云母花瓣雕塑 + 双圆玻璃折射汇聚 Logo
 * 02 格式周期表 (7.5–17.0s) : 英雄镜头① — 100+ 支持格式 3D 无限滚动元素周期表矩阵
 * 03 真机架构 (17.0–25.5s)  : 英雄镜头② — 1:1 忠实复刻真机界面 3D 组装 + New / 经典三栏双布局变形
 * 04 多态特写 (25.5–36.5s)  : 英雄镜头③ — 脱离主窗口：微距流光卡飞入池 → GPU 流体视听舞台 → 5 大引擎画廊
 * 05 昼夜浮窗 (36.5–45.0s)  : 英雄镜头④ — 3D 柔体云母昼夜光浪切浅色 Mica + 全局悬浮球三态中心特写
 * 06 原生内核 (45.0–53.0s)  : 英雄镜头⑤ — 3D spk_core.dll Rust 玻璃芯片矩阵 + 纯键盘快捷键悬浮岛
 * 07 终章定格 (53.0–60.0s)  : 深浅双境真机窗口拱卫，Sopeek 品牌聚光定格
 */

export const TOTAL_DURATION = 60.0;
export const TARGET_FPS = 60;

export interface ChapterMark {
  id: string;
  index: string;
  title: string;
  subtitle: string;
  enTag: string;
  start: number;
  end: number;
}

export const CHAPTERS: ChapterMark[] = [
  {
    id: 'awakening',
    index: '01',
    title: '高能快闪破幕',
    subtitle: '微距抽象 6 连速切 × 光学爆破英雄亮相',
    enTag: 'PROLOGUE · HYPER-CUT',
    start: 0.0,
    end: 7.5,
  },
  {
    id: 'periodic',
    index: '02',
    title: '格式元素周期表',
    subtitle: '100+ 格式 3D 无限滚动矩阵英雄镜头',
    enTag: '100+ FORMATS · MATRIX',
    start: 7.5,
    end: 17.0,
  },
  {
    id: 'architecture',
    index: '03',
    title: '忠实真机架构',
    subtitle: '1:1 复刻界面与 New / 经典三栏双布局',
    enTag: 'FRAMELESS MICA · DUAL LAYOUT',
    start: 17.0,
    end: 25.5,
  },
  {
    id: 'montage',
    index: '04',
    title: '英雄特写蒙太奇',
    subtitle: '流光微距卡 · 流体视听舞台 · 3D 预览画廊',
    enTag: 'HERO SHOTS · ALL-IN-ONE',
    start: 25.5,
    end: 36.5,
  },
  {
    id: 'daylight',
    index: '05',
    title: '昼夜云母与浮窗',
    subtitle: '柔体云母光浪切浅色 + 全局悬浮球特写',
    enTag: 'DAYLIGHT MICA · FLOATING POOL',
    start: 36.5,
    end: 45.0,
  },
  {
    id: 'rustcore',
    index: '06',
    title: 'Rust 芯片与键流',
    subtitle: '3D spk_core 芯片脉冲与纯键盘悬浮岛',
    enTag: 'RUST NATIVE · KEYBOARD FIRST',
    start: 45.0,
    end: 53.0,
  },
  {
    id: 'finale',
    index: '07',
    title: '双境终章定格',
    subtitle: '深浅双窗拱卫，如丝般高效顺滑',
    enTag: 'SOPEEK V2.0.0',
    start: 53.0,
    end: 60.0,
  },
];

export function getActiveChapter(t: number): ChapterMark {
  for (let i = CHAPTERS.length - 1; i >= 0; i--) {
    if (t >= CHAPTERS[i].start) return CHAPTERS[i];
  }
  return CHAPTERS[0];
}
