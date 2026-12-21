import React from 'react';
import {
  breathe,
  clamp,
  easeInExpo,
  easeInOutCubic,
  easeOutCubic,
  easeOutExpo,
  envelope,
  invLerp,
  lerp,
  spring,
} from '../engine/motion';

interface HeroIntroFlashProps {
  /** 开场时间（0.00 .. 7.60s） */
  t: number;
  opacity: number;
}

const LETTERS = ['S', 'O', 'P', 'E', 'E', 'K'];

/**
 * 电影级高能开场（0.0 – 7.5s）：
 * - 0.00 – 0.65s：锐利斜切光刃撕开深空，预告 2.0 几何暗纹
 * - 0.65 – 3.16s：6 连工业设计微距 & 抽象艺术极限速切（每切 ~0.41s，附带瞬时闪切高光与冲击缩放）
 *   ① 光学取色放大镜准星微距 (#3A9DCB)
 *   ② 源码级 5× 双环锥形流光边框与 120° 玻璃扫光贴脸斜切
 *   ③ 瑞士排版极速反色大字闪切 (CR3 / MKV / FLAC / RUST / 100+)
 *   ④ 抽象光学棱镜光栅 & 柔体云母微距掠影
 *   ⑤ 48 柱音频 GPU 流体频谱峰值炸裂
 *   ⑥ spk_core.dll 芯片电路微距 + 50.5ms 极速脉冲
 * - 3.16 – 3.55s：瞬时蓄力 → 左右双透镜极限对撞 + 电影变形宽银幕蓝光星芒爆破
 * - 3.55 – 7.50s：镜头急刹回拉，Sopeek 英雄 Logo + 逐字 3D 弹入字标宏大定格
 */
export const HeroIntroFlash: React.FC<HeroIntroFlashProps> = ({ t, opacity }) => {
  if (opacity <= 0.005) return null;

  // ── 阶段 1：0.00 – 0.65s 光刃破幕（严格互不重叠，零抽搐！） ──
  const slashP = easeOutExpo(invLerp(0.0, 0.58, t));
  const showSlash = t < 0.65;

  // ── 阶段 2：0.65 – 3.17s 6 连微距速切（严格 6 × 0.42s = 2.52s 无缝接棒） ──
  const cutDur = 0.42;
  const inFlash = t >= 0.65 && t < 3.17;
  const flashIndex = inFlash ? Math.min(5, Math.floor((t - 0.65) / cutDur)) : -1;
  const flashLocal = inFlash ? clamp(((t - 0.65) - flashIndex * cutDur) / cutDur, 0, 1) : 0;
  // 每切首帧柔和曝光闪白脉冲（无刺眼硬切）
  const cutFlashBurst = inFlash ? Math.exp(-flashLocal * 16) * 0.48 : 0;
  // 每切丝滑微距推镜（easeOutCubic 无过冲抖动）
  const cutZoom = 1.0 + easeOutCubic(flashLocal) * 0.12;

  // ── 阶段 3：3.17 – 3.42s 真空蓄力对撞 + 3.42s 星芒爆破 ──
  const impactT = 3.42;
  const inPreImpact = t >= 3.17 && t < impactT;
  const preImpactP = easeInExpo(invLerp(3.17, impactT, t));
  const postImpact = Math.max(0, t - impactT);
  const flareDecay = t >= impactT ? Math.exp(-postImpact * 3.8) : 0;
  const shockRingP = easeOutExpo(invLerp(impactT, impactT + 1.4, t));

  // ── 阶段 4：3.42 – 7.50s 英雄定格（精确在 impactT 接棒，无抢跑闪烁！） ──
  const heroVis = t >= impactT ? easeOutCubic(invLerp(impactT, impactT + 0.22, t)) : 0;
  const heroExit = easeInOutCubic(invLerp(6.55, 7.5, t));
  const cameraBrakeScale =
    t >= impactT
      ? lerp(1.32, 1.0, easeOutExpo(invLerp(impactT, impactT + 0.9, t))) + heroExit * 0.16
      : 1.32;

  // 瑞士排版速切子帧（Cut #3 内再分 5 个极快字帧，每帧 82ms！）
  const megaWords = [
    { text: 'CR3', invert: false, accent: '#3A9DCB' },
    { text: 'MKV', invert: true, accent: '#f472b6' },
    { text: 'FLAC', invert: false, accent: '#a78bfa' },
    { text: 'RUST', invert: true, accent: '#fb923c' },
    { text: '100+', invert: false, accent: '#67e8f9' },
  ];
  const megaIdx = Math.min(4, Math.floor(flashLocal * 5));

  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        perspective: 1900,
        opacity,
        overflow: 'hidden',
        pointerEvents: 'none',
      }}
    >
      {/* ================================================================ */}
      {/* BEAT 01 · 0.00 – 0.68s：斜切光刃撕开深空                          */}
      {/* ================================================================ */}
      {showSlash && (
        <div style={{ position: 'absolute', inset: 0, background: `rgba(3, 8, 16, ${lerp(0.92, 0.35, slashP)})` }}>
          {/* 巨型暗纹 2.0 轮廓 */}
          <div
            style={{
              position: 'absolute',
              inset: 0,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              fontSize: 420,
              fontWeight: 900,
              letterSpacing: -18,
              color: 'transparent',
              WebkitTextStroke: `2px rgba(103, 232, 249, ${(0.28 * slashP).toFixed(2)})`,
              transform: `scale(${lerp(1.25, 1.0, slashP)})`,
            }}
          >
            2.0
          </div>
          {/* 极速划破画幅的斜向光刃 */}
          <div
            style={{
              position: 'absolute',
              left: `${lerp(-25, 125, slashP)}%`,
              top: '50%',
              width: 1400,
              height: 4,
              transform: 'translate(-50%, -50%) rotate(-18deg)',
              background:
                'linear-gradient(90deg, transparent 0%, #3A9DCB 35%, #ffffff 55%, #67e8f9 75%, transparent 100%)',
              boxShadow: '0 0 40px 8px rgba(103,232,249,0.75)',
            }}
          />
        </div>
      )}

      {/* ================================================================ */}
      {/* BEAT 02 · 0.65 – 3.16s：6 连微距 & 抽象艺术极限速切                */}
      {/* ================================================================ */}
      {inFlash && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            transform: `scale(${cutZoom.toFixed(4)})`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          {/* 切镜①：光学取色准星超微距特写 (#3A9DCB) */}
          {flashIndex === 0 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: 'radial-gradient(circle at 50% 50%, rgba(12,32,52,0.72), rgba(4,10,18,0.92))',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              {/* 像素级精密标尺网格 */}
              <div
                style={{
                  position: 'absolute',
                  inset: 0,
                  backgroundImage:
                    'linear-gradient(rgba(103,232,249,0.12) 1px, transparent 1px), linear-gradient(90deg, rgba(103,232,249,0.12) 1px, transparent 1px)',
                  backgroundSize: '48px 48px',
                }}
              />
              {/* 巨型对焦取色环 */}
              <div
                style={{
                  width: 440,
                  height: 440,
                  borderRadius: '50%',
                  border: '3px solid rgba(255,255,255,0.92)',
                  boxShadow:
                    '0 0 0 18px rgba(58,157,203,0.22), 0 0 90px rgba(58,157,203,0.75), inset 0 0 60px rgba(58,157,203,0.45)',
                  background:
                    'radial-gradient(circle, #67e8f9 0%, #3A9DCB 42%, rgba(12,32,52,0.6) 100%)',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  transform: `scale(${lerp(1.45, 0.96, easeOutExpo(flashLocal))}) rotate(${lerp(
                    -22,
                    0,
                    easeOutExpo(flashLocal),
                  )}deg)`,
                }}
              >
                <div style={{ width: 42, height: 42, border: '3px solid #ffffff', borderRadius: 4 }} />
              </div>
              <div
                style={{
                  position: 'absolute',
                  right: 190,
                  bottom: 155,
                  fontFamily: '"Cascadia Mono", Consolas, monospace',
                  fontSize: 54,
                  fontWeight: 900,
                  color: '#ffffff',
                  letterSpacing: 4,
                  textShadow: '0 0 30px #3A9DCB',
                }}
              >
                #3A9DCB
              </div>
              <div
                style={{
                  position: 'absolute',
                  left: 190,
                  top: 145,
                  fontSize: 16,
                  letterSpacing: 8,
                  color: '#67e8f9',
                  fontWeight: 700,
                }}
              >
                PIXEL PRECISION · OPTICS
              </div>
            </div>
          )}

          {/* 切镜②：源码双环锥形流光边框 5× 贴脸斜切微距 */}
          {flashIndex === 1 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: 'rgba(5, 11, 18, 0.84)',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                perspective: 1400,
              }}
            >
              <div
                style={{
                  width: 720,
                  height: 880,
                  borderRadius: 68,
                  position: 'relative',
                  background: 'linear-gradient(150deg, rgba(20,40,56,0.92), rgba(8,16,24,0.96))',
                  transform: `rotateX(22deg) rotateY(-28deg) rotateZ(-14deg) translate(${lerp(
                    -60,
                    40,
                    flashLocal,
                  )}px, ${lerp(50, -30, flashLocal)}px)`,
                  boxShadow: '0 40px 120px rgba(0,0,0,0.85), 0 0 90px rgba(58,157,203,0.45)',
                  overflow: 'hidden',
                }}
              >
                {/* 5× 超粗双环锥形流光边框 */}
                <div
                  style={{
                    position: 'absolute',
                    inset: 0,
                    borderRadius: 68,
                    padding: 12,
                    background: `conic-gradient(from ${(flashLocal * 210 + 180).toFixed(
                      1,
                    )}deg, rgba(166,204,222,0.08) 0%, rgba(80,128,226,0.45) 45%, #3A9DCB 72%, #ffffff 92%, rgba(166,204,222,0.08) 100%)`,
                    WebkitMask: 'linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0)',
                    WebkitMaskComposite: 'xor',
                    maskComposite: 'exclude',
                  }}
                />
                {/* 120° 超宽玻璃斜扫光 */}
                <div
                  style={{
                    position: 'absolute',
                    inset: -200,
                    background:
                      'linear-gradient(120deg, transparent 35%, rgba(255,255,255,0.45) 50%, transparent 65%)',
                    transform: `translateX(${lerp(-500, 620, easeOutCubic(flashLocal))}px)`,
                  }}
                />
                <div
                  style={{
                    position: 'absolute',
                    inset: 0,
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    justifyContent: 'center',
                    gap: 16,
                  }}
                >
                  <div style={{ fontSize: 18, letterSpacing: 10, color: '#67e8f9', fontWeight: 700 }}>
                    CONIC LUMEN EDGE
                  </div>
                  <div style={{ fontSize: 82, fontWeight: 900, color: '#ffffff', letterSpacing: 4 }}>
                    60 FPS
                  </div>
                </div>
              </div>
            </div>
          )}

          {/* 切镜③：瑞士极简粗体巨字 5 帧极速反色快闪（Apple Don't Blink 视觉炸点！） */}
          {flashIndex === 2 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: megaWords[megaIdx].invert ? '#eaf6fe' : '#050c15',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <div
                style={{
                  fontSize: 330,
                  fontWeight: 900,
                  letterSpacing: -14,
                  lineHeight: 0.9,
                  color: megaWords[megaIdx].invert ? '#071829' : '#ffffff',
                  textShadow: megaWords[megaIdx].invert
                    ? 'none'
                    : `0 0 80px ${megaWords[megaIdx].accent}`,
                }}
              >
                {megaWords[megaIdx].text}
              </div>
              <div
                style={{
                  marginTop: 18,
                  padding: '6px 24px',
                  borderRadius: 999,
                  background: megaWords[megaIdx].accent,
                  color: '#04101c',
                  fontSize: 18,
                  fontWeight: 900,
                  letterSpacing: 8,
                }}
              >
                NATIVE FORMAT ENGINE
              </div>
            </div>
          )}

          {/* 切镜④：3D 柔体云母极近微距 + 抽象棱镜垂直光栅艺术 */}
          {flashIndex === 3 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: 'linear-gradient(125deg, rgba(6,18,32,0.22), rgba(10,30,52,0.45))',
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              {/* 建筑级棱镜玻璃竖条（模拟厚玻璃折射错位） */}
              <div style={{ position: 'absolute', inset: 0, display: 'flex' }}>
                {Array.from({ length: 12 }, (_, i) => (
                  <div
                    key={i}
                    style={{
                      flex: 1,
                      borderRight: '1px solid rgba(255,255,255,0.14)',
                      backdropFilter: `blur(${(i % 3) * 6}px)`,
                      background:
                        i % 2 === 0
                          ? 'linear-gradient(180deg, rgba(255,255,255,0.08), transparent 60%)'
                          : 'transparent',
                    }}
                  />
                ))}
              </div>
              <div
                style={{
                  position: 'relative',
                  fontSize: 220,
                  fontWeight: 900,
                  letterSpacing: 34,
                  paddingLeft: 34,
                  color: 'rgba(255,255,255,0.92)',
                  textShadow: '0 24px 70px rgba(0,0,0,0.45)',
                  transform: `translateX(${lerp(-90, 90, flashLocal)}px)`,
                }}
              >
                MICA
              </div>
            </div>
          )}

          {/* 切镜⑤：48 柱流体音频声波能量巅峰特写 */}
          {flashIndex === 4 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background:
                  'radial-gradient(circle at 38% 45%, rgba(58,157,203,0.48), transparent 55%), radial-gradient(circle at 68% 58%, rgba(139,92,246,0.48), transparent 55%), #060d17',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
                gap: 28,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', gap: 12, height: 340 }}>
                {Array.from({ length: 36 }, (_, i) => {
                  const env = Math.sin((i / 35) * Math.PI);
                  const h =
                    36 +
                    290 *
                      env *
                      Math.abs(Math.sin(flashLocal * 9.5 + i * 0.42)) *
                      (0.55 + 0.45 * easeOutExpo(flashLocal));
                  return (
                    <div
                      key={i}
                      style={{
                        width: 14,
                        height: h,
                        borderRadius: 99,
                        background:
                          i % 3 === 0
                            ? 'linear-gradient(180deg, #ffffff, #67e8f9)'
                            : i % 3 === 1
                            ? 'linear-gradient(180deg, #7dd3fc, #3A9DCB)'
                            : 'linear-gradient(180deg, #c4b5fd, #8b5cf6)',
                        boxShadow: '0 0 24px rgba(103,232,249,0.55)',
                      }}
                    />
                  );
                })}
              </div>
              <div style={{ fontSize: 18, letterSpacing: 10, color: '#e0f2fe', fontWeight: 700 }}>
                GPU FLUID · LIBMPV DIRECT
              </div>
            </div>
          )}

          {/* 切镜⑥：Rust `spk_core.dll` 极速脉冲特写 (50.5ms / 2.65×) */}
          {flashIndex === 5 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: 'radial-gradient(circle at 50% 50%, #0d2236, #040a12 75%)',
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              {/* 放射状速度线 */}
              <div
                style={{
                  position: 'absolute',
                  width: 980,
                  height: 980,
                  borderRadius: '50%',
                  border: '2px dashed rgba(251, 146, 60, 0.45)',
                  transform: `scale(${lerp(0.5, 1.35, flashLocal)}) rotate(${flashLocal * 45}deg)`,
                }}
              />
              <div
                style={{
                  fontFamily: '"Cascadia Mono", Consolas, monospace',
                  fontSize: 22,
                  fontWeight: 800,
                  letterSpacing: 10,
                  color: '#fdba74',
                }}
              >
                SPK_CORE.DLL · RUST NATIVE
              </div>
              <div
                style={{
                  fontSize: 250,
                  fontWeight: 900,
                  lineHeight: 1.0,
                  letterSpacing: -8,
                  background: 'linear-gradient(135deg, #ffffff 20%, #67e8f9 65%, #3A9DCB 100%)',
                  WebkitBackgroundClip: 'text',
                  WebkitTextFillColor: 'transparent',
                  transform: `scale(${lerp(0.82, 1.18, easeOutExpo(flashLocal))})`,
                }}
              >
                2.65×
              </div>
            </div>
          )}

          {/* 每次切镜首帧的极锐曝光闪白脉冲 */}
          {cutFlashBurst > 0.01 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: `rgba(218, 246, 255, ${cutFlashBurst.toFixed(3)})`,
              }}
            />
          )}
        </div>
      )}

      {/* ================================================================ */}
      {/* BEAT 03 · 3.17 – 3.42s：极短真空蓄力 → 双光学透镜极端对撞！         */}
      {/* ================================================================ */}
      {inPreImpact && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            background: `rgba(3, 8, 16, ${lerp(0.82, 0.55, preImpactP)})`,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
          }}
        >
          <div
            style={{
              position: 'absolute',
              width: 170,
              height: 170,
              borderRadius: '50%',
              background: 'radial-gradient(circle at 35% 35%, #ffffff, #67e8f9 45%, #3A9DCB 100%)',
              boxShadow: '0 0 80px rgba(58,157,203,0.9)',
              transform: `translateX(${lerp(-580, -32, preImpactP)}px) scale(${lerp(1.4, 0.92, preImpactP)})`,
            }}
          />
          <div
            style={{
              position: 'absolute',
              width: 170,
              height: 170,
              borderRadius: '50%',
              background:
                'radial-gradient(circle at 35% 45%, rgba(255,255,255,0.92), rgba(103,232,249,0.55) 55%, rgba(30,58,110,0.6) 100%)',
              border: '2px solid rgba(255,255,255,0.85)',
              boxShadow: '0 0 80px rgba(103,232,249,0.85)',
              transform: `translateX(${lerp(580, 32, preImpactP)}px) scale(${lerp(1.4, 0.92, preImpactP)})`,
            }}
          />
        </div>
      )}

      {/* ================================================================ */}
      {/* BEAT 04 · 3.42 – 7.50s：星芒爆破 → Sopeek 建筑级英雄定格            */}
      {/* ================================================================ */}
      {heroVis > 0.005 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            justifyContent: 'center',
            opacity: heroVis * (1 - heroExit * 0.95),
            transform: `scale(${cameraBrakeScale.toFixed(4)})`,
          }}
        >
          {/* 背景建筑级超宽描边巨字 SOPEEK 2.0（增强英雄镜头纵深气场） */}
          <div
            style={{
              position: 'absolute',
              fontSize: 310,
              fontWeight: 900,
              letterSpacing: 18,
              color: 'transparent',
              WebkitTextStroke: '1.5px rgba(165, 232, 255, 0.14)',
              transform: `translateY(-24px) scale(${lerp(1.16, 1.0, easeOutExpo(invLerp(impactT, impactT + 1.6, t)))})`,
              whiteSpace: 'nowrap',
            }}
          >
            SOPEEK
          </div>

          {/* 对撞扩散出的双层冲击光环 */}
          {[0, 1].map((idx) => {
            const rp = easeOutExpo(invLerp(impactT + idx * 0.12, impactT + 1.6 + idx * 0.25, t));
            return (
              <div
                key={idx}
                style={{
                  position: 'absolute',
                  width: 200 + rp * (920 + idx * 320),
                  height: 200 + rp * (920 + idx * 320),
                  borderRadius: '50%',
                  border: `${2 - idx * 0.8}px solid rgba(165, 243, 252, ${((1 - rp) * 0.65).toFixed(3)})`,
                  boxShadow: `0 0 42px rgba(58,157,203, ${((1 - rp) * 0.45).toFixed(3)})`,
                }}
              />
            );
          })}

          {/* 变形宽银幕蓝白横向星芒（Anamorphic Lens Flare，随碰撞极速消散） */}
          {flareDecay > 0.01 && (
            <>
              <div
                style={{
                  position: 'absolute',
                  width: 1920,
                  height: 8 + flareDecay * 38,
                  background:
                    'linear-gradient(90deg, transparent 0%, rgba(58,157,203,0.4) 22%, rgba(186,230,253,0.95) 45%, #ffffff 50%, rgba(186,230,253,0.95) 55%, rgba(58,157,203,0.4) 78%, transparent 100%)',
                  filter: 'blur(6px)',
                  opacity: flareDecay,
                  transform: 'translateY(-64px)',
                }}
              />
              <div
                style={{
                  position: 'absolute',
                  inset: 0,
                  background: `radial-gradient(circle at 50% 44%, rgba(224,248,255,${(
                    flareDecay * 0.85
                  ).toFixed(3)}) 0%, transparent 55%)`,
                }}
              />
            </>
          )}

          {/* 真实官方 Sopeek 发光 Logo */}
          <img
            src="/Sopeek.png"
            alt="Sopeek"
            style={{
              width: 218,
              height: 218,
              objectFit: 'contain',
              marginBottom: 20,
              transform: `scale(${(1 + 0.025 * breathe(t, 0.6)).toFixed(4)})`,
              filter:
                'drop-shadow(0 0 54px rgba(58,157,203,0.75)) drop-shadow(0 24px 54px rgba(0,0,0,0.68))',
            }}
          />

          {/* 逐字母 3D 旋转弹入的品牌字标 SOPEEK */}
          <div style={{ display: 'flex', gap: 18, perspective: 1000 }}>
            {LETTERS.map((ch, idx) => {
              const sp = spring(Math.max(0, t - (impactT + 0.14 + idx * 0.055)), 180, 20);
              return (
                <span
                  key={idx}
                  style={{
                    fontSize: 88,
                    fontWeight: 900,
                    lineHeight: 1,
                    color: '#ffffff',
                    display: 'inline-block',
                    opacity: clamp(sp),
                    transform: `translateY(${lerp(52, 0, sp)}px) rotateX(${lerp(-65, 0, sp)}deg)`,
                    textShadow: '0 14px 44px rgba(4, 14, 26, 0.78), 0 0 32px rgba(58,157,203,0.42)',
                  }}
                >
                  {ch}
                </span>
              );
            })}
          </div>

          {/* 副标题与特性铭牌 */}
          <div
            style={{
              marginTop: 18,
              fontSize: 24,
              fontWeight: 500,
              color: '#f0f9ff',
              letterSpacing: 4.5,
              textShadow: '0 4px 24px rgba(0,0,0,0.75)',
              opacity: envelope(t, impactT + 0.52, impactT + 1.05, 6.6, 7.3),
              transform: `translateY(${lerp(
                22,
                0,
                easeOutExpo(invLerp(impactT + 0.52, impactT + 1.15, t)),
              )}px)`,
            }}
          >
            重新定义 Windows 文件预览与管理
          </div>

          <div
            style={{
              marginTop: 20,
              padding: '9px 28px',
              borderRadius: 999,
              background: 'rgba(4, 12, 24, 0.84)',
              border: '1.5px solid rgba(103,232,249,0.68)',
              backdropFilter: 'blur(18px)',
              color: '#f0f9ff',
              fontSize: 14,
              fontWeight: 700,
              letterSpacing: 3.4,
              boxShadow: '0 14px 36px rgba(0,0,0,0.62)',
              opacity: envelope(t, impactT + 0.78, impactT + 1.3, 6.6, 7.3),
              transform: `translateY(${lerp(
                16,
                0,
                easeOutExpo(invLerp(impactT + 0.78, impactT + 1.35, t)),
              )}px)`,
            }}
          >
            V2.0.0 · 100+ FORMATS · RUST NATIVE
          </div>

          {/* 冲击波剩余全屏闪白渐隐 */}
          {shockRingP < 0.9 && flareDecay > 0.05 && (
            <div
              style={{
                position: 'absolute',
                inset: 0,
                background: `rgba(255,255,255,${(flareDecay * 0.32).toFixed(3)})`,
                pointerEvents: 'none',
              }}
            />
          )}
        </div>
      )}
    </div>
  );
};
