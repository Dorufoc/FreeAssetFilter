/**
 * 像素级校对真机 2048×1308 截图（real_new_dark.png / real_new_light.png / real_classic_dark.png）
 * 与源码（colors.json / theme_manager.py / file_card_core.py）的 Sopeek 主题令牌
 */

import { mixHex, mixRgba } from '../engine/motion';

export const BRAND_ACCENT = '#3A9DCB';
export const SEMANTIC_COLORS = {
  primary: '#3A9DCB',
  danger: '#ef4444',
  warning: '#f59e0b',
  info: '#3b82f6',
  purple: '#8b5cf6',
} as const;

export interface SopeekTheme {
  isDark: boolean;
  lightFactor: number;
  surface: string;
  fill: string;
  mid: string;
  text: string;
  textSecondary: string;
  textHint: string;
  accent: string;
  accentText: string;
  panelFill: string;
  barFill: string;
  panelBorder: string;
  cardFill: string;
  cardBorder: string;
  controlBorder: string;
  hoverVeil: string;
  subtleFill: string;
  divider: string;
  trackFill: string;
  windowBg: string;
  windowBorder: string;
  selectedBg: string;
  previewConicStops: string;
  isolationRing: string;
  sheenPeak: number;
}

export function resolveTheme(lightFactor: number): SopeekTheme {
  const k = Math.max(0, Math.min(1, lightFactor));
  const isDark = k < 0.5;

  const surface = mixHex('#1a1a1a', '#f5f5f5', k);
  const fill = mixHex('#3e3e3e', '#e0e0e0', k);
  const mid = '#888888';
  const text = mixHex('#ffffff', '#1a1a1a', k);
  const textSecondary = mixRgba([148, 152, 160, 1.0], [26, 26, 26, 0.62], k);
  const textHint = mixRgba([136, 140, 148, 0.58], [26, 26, 26, 0.48], k);
  const accent = BRAND_ACCENT;
  const accentText = mixHex('#3A9DCB', '#297092', k);

  // 真机 real_new_dark.png & real_new_light.png 实测面板填充与描边：
  // 极克制通透底 + 纤细清晰 1px 描边
  const panelFill = mixRgba([255, 255, 255, 0.032], [255, 255, 255, 0.36], k);
  const barFill = mixRgba([255, 255, 255, 0.036], [255, 255, 255, 0.44], k);
  const panelBorder = mixRgba([144, 148, 158, 0.36], [136, 136, 144, 0.3], k);

  // 真机实测卡片底：暗色极通透微暗底 + 细灰框，浅色洁白薄透底 + 细灰框
  const cardFill = mixRgba([18, 20, 26, 0.42], [255, 255, 255, 0.72], k);
  const cardBorder = mixRgba([150, 154, 164, 0.28], [26, 26, 26, 0.18], k);
  const controlBorder = mixRgba([150, 154, 164, 0.32], [26, 26, 26, 0.22], k);
  const hoverVeil = mixRgba([136, 136, 136, 0.2], [26, 26, 26, 0.1], k);
  const subtleFill = mixRgba([255, 255, 255, 0.07], [26, 26, 26, 0.055], k);
  const divider = mixRgba([144, 148, 158, 0.24], [26, 26, 26, 0.14], k);
  const trackFill = mixRgba([144, 148, 158, 0.38], [26, 26, 26, 0.2], k);

  // 严格采样 real_new_dark.png（深石墨微蓝云母）与 real_new_light.png（纯净雾白淡蓝云母）
  const bgTop = mixHex('#181a21', '#eef0f8', k);
  const bgMid = mixHex('#1b1d25', '#f3f2f8', k);
  const bgBot = mixHex('#15171d', '#f5eff4', k);
  const windowBg = `radial-gradient(95% 85% at 55% 28%, ${mixRgba(
    [42, 56, 78, 0.32],
    [224, 232, 248, 0.55],
    k,
  )}, transparent 65%), linear-gradient(180deg, ${bgTop} 0%, ${bgMid} 52%, ${bgBot} 100%)`;

  const windowBorder = mixRgba([156, 164, 178, 0.32], [148, 156, 174, 0.38], k);
  const selectedBg = mixRgba([58, 157, 203, 0.2], [58, 157, 203, 0.14], k);

  const previewConicStops = isDark
    ? 'rgba(166,204,222,0.11) 0%, rgba(166,204,222,0.11) 15%, rgba(80,128,226,0.32) 38%, rgba(88,188,236,0.56) 64%, rgba(164,218,242,0.82) 84%, rgba(255,255,255,0.97) 93%, rgba(166,204,222,0.11) 100%'
    : 'rgba(49,134,173,0.26) 0%, rgba(49,134,173,0.26) 15%, rgba(82,92,226,0.55) 38%, rgba(42,126,216,0.80) 65%, rgba(10,118,168,0.98) 85%, rgba(154,224,252,1.0) 94%, rgba(49,134,173,0.26) 100%';

  const isolationRing = isDark ? 'rgba(255,255,255,0.18)' : 'rgba(255,255,255,0.92)';
  const sheenPeak = isDark ? 0.16 : 0.68;

  return {
    isDark,
    lightFactor: k,
    surface,
    fill,
    mid,
    text,
    textSecondary,
    textHint,
    accent,
    accentText,
    panelFill,
    barFill,
    panelBorder,
    cardFill,
    cardBorder,
    controlBorder,
    hoverVeil,
    subtleFill,
    divider,
    trackFill,
    windowBg,
    windowBorder,
    selectedBg,
    previewConicStops,
    isolationRing,
    sheenPeak,
  };
}
