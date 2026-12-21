import React from 'react';
import {
  clamp,
  easeInOutCubic,
  easeInOutExpo,
  easeOutCubic,
  easeOutExpo,
  envelope,
  invLerp,
  lerp,
  quadBezier,
  spring,
} from '../engine/motion';
import { resolveTheme } from '../ui/tokens';
import { FileCard } from '../ui/FileCard';
import { PreviewCanvas } from '../ui/PreviewCanvases';
import { SvgIcon } from '../ui/SvgIcon';
import { PreviewKind } from '../ui/demoData';

interface HeroShowcaseMontageProps {
  /** 本幕局部时间（0 .. 11.0s） */
  localTime: number;
  globalTime: number;
  opacity: number;
}

/**
 * 英雄镜头③：完全脱离单一主窗口束缚的三段式高燃独立特写蒙太奇（11.0 秒）
 *
 * - Segment A (0.0 – 3.7s)：【流光卡片微距英雄镜头】
 *   超大 2.1× 悬浮玻璃文件卡片正面特写，展现源码级「Apple TV 冰透长尾」双环锥形流光与 120° 扫光，
 *   三张精选素材拖着青蓝光轨沿 3D 贝塞尔弧线跃入右侧独立「储存池 & 实时三哈希」玻璃舱！
 *
 * - Segment B (3.7 – 7.3s)：【独立视听流体英雄镜头】
 *   无边界电影宽幅 libmpv 4K 画面 → 丝滑裂变进 Sopeek 招牌「GPU 流体背景 + 黑胶唱片信息面板 + 36 柱频谱」大舞台！
 *
 * - Segment C (7.3 – 11.0s)：【多模态 3D 玻璃画廊扇面】
 *   RAW 取色放大镜 / Rust TextMate 代码 / 原生 Office IPreviewHandler / 7z 归档 / 可变字体 wght 呼吸
 *   5 块独立悬浮 3D 玻璃屏以优雅弧形队列掠过镜头！
 */
export const HeroShowcaseMontage: React.FC<HeroShowcaseMontageProps> = ({
  localTime,
  globalTime,
  opacity,
}) => {
  if (opacity <= 0.005) return null;
  const darkTheme = resolveTheme(0);

  // 三段无缝过渡包络
  const segA = envelope(localTime, 0.0, 0.55, 3.2, 3.85);
  const segB = envelope(localTime, 3.45, 4.1, 6.85, 7.45);
  const segC = envelope(localTime, 7.05, 7.65, 10.35, 11.0);

  // ── Segment A 参数 ──
  const cardHeroSpring = spring(localTime, 140, 20);
  const hashP = easeOutCubic(invLerp(1.6, 3.1, localTime));
  const flyItems = [
    { s: 0.9, e: 1.75, icon: '图像 – 3.svg', name: '冰川极光.CR3' },
    { s: 1.45, e: 2.3, icon: '视频 – 3.svg', name: '01_初华与灯.mov' },
    { s: 2.0, e: 2.85, icon: '音乐 – 3.svg', name: '晨曦流体.flac' },
  ];
  const arrivedCount =
    1 + (localTime > 1.7 ? 1 : 0) + (localTime > 2.25 ? 1 : 0) + (localTime > 2.8 ? 1 : 0);

  // ── Segment B 参数（libmpv 4K -> 流体音频无缝切换）──
  const segBTime = Math.max(0, localTime - 3.45);
  const mediaFlip = easeInOutExpo(invLerp(1.6, 2.35, segBTime));

  // ── Segment C 参数（5 块独立 3D 玻璃画板扇形巡航）──
  const segCTime = Math.max(0, localTime - 7.05);
  const galleryItems: Array<{ kind: PreviewKind; badge: string; title: string; accent: string }> = [
    { kind: 'photo-image', badge: 'RAW · COLOR PICKER', title: '高精度取色与缩放', accent: '#38bdf8' },
    { kind: 'code', badge: 'TEXTMATE 50+ LANGS', title: 'Rust 原生语法高亮', accent: '#34d399' },
    { kind: 'office', badge: 'IPREVIEWHANDLER STA', title: '原生 Office 零阻塞直览', accent: '#60a5fa' },
    { kind: 'archive', badge: 'SPK_PARSE_7Z_LIST', title: '7z / ISO 免解压浏览', accent: '#f59e0b' },
    { kind: 'font', badge: 'TTF-PARSER VARIABLE', title: '可变字体字重实时调节', accent: '#e879f9' },
  ];
  const galleryScroll = easeInOutCubic(invLerp(0.2, 3.6, segCTime)) * 3.2;

  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        perspective: 2100,
        opacity,
        pointerEvents: 'none',
      }}
    >
      {/* ================================================================ */}
      {/* SEGMENT A：微距双环流光卡片 + 独立悬浮储存池与流式哈希舱            */}
      {/* ================================================================ */}
      {segA > 0.005 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            opacity: segA,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            gap: 110,
            paddingBottom: 60,
            transformStyle: 'preserve-3d',
          }}
        >
          {/* 左侧：3 张超大 2.25× 微距悬浮文件卡片 */}
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              gap: 32,
              transform: `rotateY(${lerp(22, 10, cardHeroSpring)}deg) rotateX(6deg) translateY(${lerp(
                45,
                0,
                cardHeroSpring,
              )}px)`,
              transformStyle: 'preserve-3d',
            }}
          >
            {[
              { name: '冰川极光.CR3', icon: '图像 – 3.svg', preview: true, z: 48, scale: 2.35 },
              { name: '01_初华与灯.mov', icon: '视频 – 3.svg', preview: false, z: 0, scale: 2.0 },
              { name: '晨曦流体.flac', icon: '音乐 – 3.svg', preview: false, z: -30, scale: 1.85 },
            ].map((c, idx) => (
              <div
                key={c.name}
                style={{
                  transform: `translateZ(${c.z}px) translateY(${Math.sin(localTime * 1.8 + idx) * 8}px)`,
                  width: 74 * c.scale,
                  height: 98 * c.scale,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  filter: c.preview
                    ? 'drop-shadow(0 30px 60px rgba(0,0,0,0.65))'
                    : 'drop-shadow(0 20px 40px rgba(0,0,0,0.45))',
                }}
              >
                <div style={{ transform: `scale(${c.scale})` }}>
                  <FileCard
                    name={c.name}
                    icon={c.icon}
                    theme={darkTheme}
                    time={globalTime * 1.4}
                    isPreviewing={c.preview}
                    inPool={idx > 0}
                  />
                </div>
              </div>
            ))}
          </div>

          {/* 右侧：独立悬浮「储存池 + 流式三哈希校验」玻璃舱 */}
          <div
            style={{
              width: 500,
              padding: '26px 28px',
              borderRadius: 20,
              background: 'rgba(10, 22, 30, 0.78)',
              backdropFilter: 'blur(26px)',
              border: '1.5px solid rgba(103, 232, 249, 0.36)',
              boxShadow:
                '0 34px 86px rgba(0,0,0,0.62), 0 0 48px rgba(58,157,203,0.2), inset 0 1px 0 rgba(255,255,255,0.16)',
              transform: `rotateY(-12deg) rotateX(4deg) translateY(${lerp(50, 0, cardHeroSpring)}px)`,
              display: 'flex',
              flexDirection: 'column',
              gap: 18,
              color: '#ffffff',
            }}
          >
            <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
              <div>
                <div style={{ fontSize: 11.5, letterSpacing: 2.4, color: '#67e8f9', fontWeight: 700 }}>
                  STAGING POOL · 暂存池
                </div>
                <div style={{ fontSize: 22, fontWeight: 700, marginTop: 2 }}>
                  已收纳 {arrivedCount} 个素材
                </div>
              </div>
              <div
                style={{
                  padding: '8px 16px',
                  borderRadius: 10,
                  background: '#3A9DCB',
                  fontSize: 13,
                  fontWeight: 700,
                  boxShadow: '0 6px 20px rgba(58,157,203,0.45)',
                }}
              >
                批量导出
              </div>
            </div>

            <div style={{ display: 'flex', gap: 10 }}>
              {[
                { name: 'Sopeek.png', icon: '图像 – 3.svg', arriveAt: -1 },
                { name: '冰川极光.CR3', icon: '图像 – 3.svg', arriveAt: 1.66 },
                { name: '01_初华与灯.mov', icon: '视频 – 3.svg', arriveAt: 2.22 },
                { name: '晨曦流体.flac', icon: '音乐 – 3.svg', arriveAt: 2.78 },
              ].map((it) => {
                const slotP = it.arriveAt < 0 ? 1 : easeOutCubic(invLerp(it.arriveAt, it.arriveAt + 0.28, localTime));
                return (
                  <div
                    key={it.name}
                    style={{
                      flex: 1,
                      height: 92,
                      borderRadius: 10,
                      background: `rgba(255,255,255,${lerp(0.02, 0.07, slotP).toFixed(3)})`,
                      border: `1px solid rgba(103,232,249,${lerp(0.08, 0.42, slotP).toFixed(3)})`,
                      display: 'flex',
                      flexDirection: 'column',
                      alignItems: 'center',
                      justifyContent: 'center',
                      gap: 6,
                      opacity: lerp(0.35, 1, slotP),
                      transform: `scale(${lerp(0.92, 1, slotP).toFixed(3)})`,
                    }}
                  >
                    <div style={{ opacity: slotP, transform: `scale(${lerp(0.75, 1, slotP).toFixed(3)})`, height: 34, display: 'flex', alignItems: 'center' }}>
                      <SvgIcon name={it.icon} size={34} />
                    </div>
                    <span
                      style={{
                        fontSize: 10,
                        color: 'rgba(226,240,250,0.85)',
                        maxWidth: 96,
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                        whiteSpace: 'nowrap',
                      }}
                    >
                      {slotP > 0.35 ? it.name : '待入池'}
                    </span>
                  </div>
                );
              })}
            </div>

            {/* 流式三哈希实时校验条 */}
            <div
              style={{
                padding: '14px 16px',
                borderRadius: 12,
                background: 'rgba(0,0,0,0.32)',
                border: '1px solid rgba(130,210,245,0.2)',
                display: 'flex',
                flexDirection: 'column',
                gap: 8,
              }}
            >
              <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 12 }}>
                <span style={{ color: '#7dd3fc', fontWeight: 600 }}>
                  spk_core 流式哈希 · MD5 / SHA1 / SHA256
                </span>
                <span style={{ fontFamily: 'Consolas, monospace', fontWeight: 700 }}>
                  {Math.round(hashP * 100)}%
                </span>
              </div>
              <div style={{ height: 6, borderRadius: 3, background: 'rgba(255,255,255,0.12)', overflow: 'hidden' }}>
                <div
                  style={{
                    width: `${hashP * 100}%`,
                    height: '100%',
                    background: 'linear-gradient(90deg, #3A9DCB, #67e8f9)',
                    boxShadow: '0 0 14px #3A9DCB',
                  }}
                />
              </div>
              <div
                style={{
                  fontFamily: '"Cascadia Mono", Consolas, monospace',
                  fontSize: 11,
                  color: 'rgba(203,225,240,0.72)',
                }}
              >
                SHA256: 7c4e91a2b8f50d36e21c94a8f7b0d5e31c8a4f6b…
              </div>
            </div>
          </div>

          {/* 3 张流光飞卡沿大弧度贝塞尔曲线跃入储存池 */}
          {flyItems.map((fc) => {
            if (localTime < fc.s || localTime > fc.e) return null;
            const p = easeInOutCubic(invLerp(fc.s, fc.e, localTime));
            const fx = quadBezier(560, 960, 1290, p);
            const fy = quadBezier(470, 180, 480, p);
            const fz = Math.sin(p * Math.PI) * 180;
            return (
              <div
                key={fc.name}
                style={{
                  position: 'absolute',
                  left: fx,
                  top: fy,
                  transform: `translate3d(-50%, -50%, ${fz.toFixed(1)}px) rotateZ(${(
                    Math.sin(p * Math.PI) * 18
                  ).toFixed(1)}deg) scale(${lerp(1.25, 0.85, p)})`,
                  opacity: envelope(p, 0, 0.14, 0.82, 1),
                  width: 96,
                  height: 116,
                  borderRadius: 14,
                  background: 'rgba(14, 30, 44, 0.92)',
                  border: '2px solid #67e8f9',
                  boxShadow: '0 24px 50px rgba(0,0,0,0.6), 0 0 36px rgba(58,157,203,0.75)',
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  justifyContent: 'center',
                  gap: 6,
                }}
              >
                <SvgIcon name={fc.icon} size={46} />
                <span style={{ fontSize: 10, color: '#fff' }}>{fc.name}</span>
              </div>
            );
          })}
        </div>
      )}

      {/* ================================================================ */}
      {/* SEGMENT B：无边界独立视听英雄舞台（libmpv 4K → 音频 GPU 流体场）    */}
      {/* ================================================================ */}
      {segB > 0.005 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            opacity: segB,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            paddingBottom: 52,
            transformStyle: 'preserve-3d',
          }}
        >
          <div
            style={{
              width: 1180,
              height: 640,
              borderRadius: 22,
              overflow: 'hidden',
              position: 'relative',
              background: 'rgba(8, 16, 26, 0.88)',
              border: '1.5px solid rgba(103, 232, 249, 0.36)',
              boxShadow:
                '0 42px 110px rgba(0,0,0,0.72), 0 0 80px rgba(58,157,203,0.22), inset 0 1px 0 rgba(255,255,255,0.2)',
              transform: `rotateX(${lerp(8, 3, easeOutExpo(invLerp(0, 1.2, segBTime)))}deg) rotateY(${
                Math.sin(segBTime * 0.9) * 8
              }deg) scale(${lerp(0.92, 1.0, easeOutExpo(invLerp(0, 1.0, segBTime)))})`,
            }}
          >
            {/* 前半程 libmpv 4K 视频，后半程 3D 翻幕揭示招牌音频 GPU 流体背景 */}
            <div
              style={{
                position: 'absolute',
                inset: 0,
                opacity: 1 - mediaFlip,
                transform: `scale(${lerp(1, 1.08, mediaFlip)})`,
              }}
            >
              <PreviewCanvas kind="video" theme={darkTheme} localTime={segBTime} />
            </div>
            <div
              style={{
                position: 'absolute',
                inset: 0,
                opacity: mediaFlip,
                transform: `scale(${lerp(0.92, 1, mediaFlip)})`,
              }}
            >
              <PreviewCanvas kind="audio" theme={darkTheme} localTime={segBTime} />
            </div>

            {/* 左上角动态引擎模式标签（双层交叉淡入，无硬切跳变） */}
            <div
              style={{
                position: 'absolute',
                top: 16,
                left: 56,
                zIndex: 10,
              }}
            >
              <div
                style={{
                  padding: '5px 14px',
                  borderRadius: 999,
                  background: 'rgba(6, 14, 24, 0.78)',
                  border: '1px solid rgba(103,232,249,0.45)',
                  color: '#7dd3fc',
                  fontSize: 12,
                  fontWeight: 700,
                  letterSpacing: 1.4,
                  opacity: 1 - mediaFlip,
                  whiteSpace: 'nowrap',
                }}
              >
                LIBMPV · 01_初华与灯.mov 原画直连
              </div>
              <div
                style={{
                  position: 'absolute',
                  top: 0,
                  left: 0,
                  padding: '5px 14px',
                  borderRadius: 999,
                  background: 'rgba(6, 14, 24, 0.78)',
                  border: '1px solid rgba(103,232,249,0.45)',
                  color: '#7dd3fc',
                  fontSize: 12,
                  fontWeight: 700,
                  letterSpacing: 1.4,
                  opacity: mediaFlip,
                  whiteSpace: 'nowrap',
                }}
              >
                FLUID.FRAG · 原生 GPU 音频流体背景
              </div>
            </div>
          </div>
        </div>
      )}

      {/* ================================================================ */}
      {/* SEGMENT C：5 大专业预览器 3D 悬浮玻璃画廊扇面巡航                   */}
      {/* ================================================================ */}
      {segC > 0.005 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            opacity: segC,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            paddingBottom: 60,
            transformStyle: 'preserve-3d',
          }}
        >
          {galleryItems.map((item, idx) => {
            const rel = idx - galleryScroll;
            const dist = Math.abs(rel);
            const x = rel * 650;
            const z = -dist * 260 + 60;
            const ry = clamp(-rel * 19, -34, 34);
            const cardOpacity = clamp(1.15 - dist * 0.52);
            const cardScale = clamp(1.04 - dist * 0.14, 0.72, 1.06);
            const focusW = clamp(1 - dist / 0.85);

            return (
              <div
                key={item.title}
                style={{
                  position: 'absolute',
                  width: 780,
                  height: 490,
                  borderRadius: 18,
                  overflow: 'hidden',
                  background: 'rgba(10, 20, 28, 0.98)',
                  border: `1.5px solid ${focusW > 0.4 ? item.accent : 'rgba(130,210,245,0.24)'}`,
                  boxShadow: `0 ${Math.round(lerp(24, 36, focusW))}px ${Math.round(lerp(60, 90, focusW))}px rgba(0,0,0,${lerp(0.52, 0.72, focusW).toFixed(2)}), 0 0 ${Math.round(54 * focusW)}px ${item.accent}44`,
                  opacity: cardOpacity,
                  zIndex: Math.round(20 - dist * 5),
                  transform: `translate3d(${x.toFixed(1)}px, 0, ${z.toFixed(1)}px) rotateY(${ry.toFixed(
                    1,
                  )}deg) scale(${cardScale.toFixed(3)})`,
                  display: 'flex',
                  flexDirection: 'column',
                }}
              >
                {/* 独立画板顶部标识条 */}
                <div
                  style={{
                    height: 42,
                    padding: '0 18px',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'space-between',
                    borderBottom: '1px solid rgba(255,255,255,0.08)',
                    background: 'rgba(255,255,255,0.03)',
                  }}
                >
                  <span style={{ fontSize: 14, fontWeight: 700, color: '#ffffff' }}>
                    {item.title}
                  </span>
                  <span
                    style={{
                      fontSize: 10.5,
                      fontWeight: 700,
                      letterSpacing: 1.8,
                      color: item.accent,
                      fontFamily: '"Cascadia Mono", Consolas, monospace',
                    }}
                  >
                    {item.badge}
                  </span>
                </div>
                <div style={{ flex: 1, overflow: 'hidden' }}>
                  <PreviewCanvas
                    kind={item.kind}
                    theme={darkTheme}
                    localTime={segCTime + 0.6}
                    showToolbar={false}
                  />
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );
};
