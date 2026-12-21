import React from 'react';
import { MicaRibbon3DBackdrop } from '../engine/MicaRibbon3DBackdrop';
import {
  clamp,
  easeInOutCubic,
  easeInOutExpo,
  easeInOutQuart,
  easeOutCubic,
  easeOutExpo,
  envelope,
  invLerp,
  lerp,
  quadBezier,
  remap,
  sampleSmoothCurve,
  spring,
} from '../engine/motion';
import { resolveTheme } from '../ui/tokens';
import { SopeekWindow } from '../ui/SopeekWindow';
import { FloatingPoolWidget } from '../ui/FloatingPoolWidget';
import { HeroIntroFlash } from './HeroIntroFlash';
import { HeroFormatPeriodicTable } from './HeroFormatPeriodicTable';
import { HeroShowcaseMontage } from './HeroShowcaseMontage';
import { HeroRustCore } from './HeroRustCore';

interface SopeekStageProps {
  /** 全局确定性时间（秒：0.000 .. 60.000） */
  time: number;
}

/**
 * 遵循 garden-skills (craft.md 第 7/11 节) 升级的电影级极简左对齐动态字幕：
 * - 拒绝 AI 默认味大黑盒子！采用左竖品牌青蓝强调线 + 遮罩基线错峰弹出（Stagger Mask Reveal）
 * - 离场比进场快（进 0.45s / 出 0.24s），保留极克制微烟底衬保证 100% 手机尺寸可读性
 */
const KineticCaption: React.FC<{
  enTag: string;
  title: string;
  subtitle: string;
  t: number;
  inStart: number;
  outStart: number;
  isLight?: boolean;
}> = ({ enTag, title, subtitle, t, inStart, outStart, isLight = false }) => {
  const inDur = 0.48;
  const outDur = 0.24; // garden-skills: 离场比进场快
  if (t <= inStart || t >= outStart + outDur) return null;

  const enterP = easeOutExpo(invLerp(inStart, inStart + inDur, t));
  const exitP = easeInOutCubic(invLerp(outStart, outStart + outDur, t));
  const alpha = enterP * (1 - exitP);
  const tagReveal = easeOutExpo(invLerp(inStart, inStart + 0.38, t));
  const titleReveal = easeOutExpo(invLerp(inStart + 0.06, inStart + 0.46, t));
  const subReveal = easeOutExpo(invLerp(inStart + 0.14, inStart + 0.54, t));

  return (
    <div
      style={{
        position: 'absolute',
        left: 60,
        bottom: 30,
        zIndex: 55,
        display: 'flex',
        alignItems: 'stretch',
        gap: 18,
        opacity: alpha,
        transform: `translateY(${lerp(0, -14, exitP)}px)`,
        padding: '12px 24px 12px 18px',
        borderRadius: 12,
        background: isLight
          ? 'linear-gradient(90deg, rgba(244,250,255,0.78) 0%, rgba(244,250,255,0.45) 75%, transparent 100%)'
          : 'linear-gradient(90deg, rgba(6,14,24,0.72) 0%, rgba(6,14,24,0.38) 75%, transparent 100%)',
        backdropFilter: 'blur(14px)',
        pointerEvents: 'none',
      }}
    >
      {/* 左侧品牌强调竖线（按弹簧高度展开） */}
      <div
        style={{
          width: 3.5,
          borderRadius: 2,
          background: isLight
            ? 'linear-gradient(180deg, #0284c7, #3A9DCB)'
            : 'linear-gradient(180deg, #67e8f9, #3A9DCB)',
          transform: `scaleY(${enterP.toFixed(3)})`,
          transformOrigin: 'top center',
          boxShadow: isLight ? 'none' : '0 0 14px rgba(58,157,203,0.65)',
        }}
      />

      <div style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
        {/* 遮罩基线弹出：英文等宽技术注释 */}
        <div style={{ overflow: 'hidden' }}>
          <div
            style={{
              fontFamily: '"Cascadia Mono", Consolas, monospace',
              fontSize: 11.5,
              fontWeight: 700,
              letterSpacing: 3.2,
              textTransform: 'uppercase',
              color: isLight ? '#0369a1' : '#67e8f9',
              transform: `translateY(${lerp(110, 0, tagReveal)}%)`,
            }}
          >
            {enTag}
          </div>
        </div>

        {/* 遮罩基线弹出：中文核心大标题 */}
        <div style={{ overflow: 'hidden' }}>
          <div
            style={{
              fontSize: 35,
              fontWeight: 800,
              letterSpacing: 0.4,
              lineHeight: 1.16,
              color: isLight ? '#0f172a' : '#ffffff',
              transform: `translateY(${lerp(115, 0, titleReveal)}%)`,
            }}
          >
            {title}
          </div>
        </div>

        {/* 遮罩基线弹出：精炼副标 */}
        <div style={{ overflow: 'hidden' }}>
          <div
            style={{
              fontSize: 14.5,
              color: isLight ? 'rgba(15,23,42,0.78)' : 'rgba(226,240,250,0.84)',
              maxWidth: 660,
              lineHeight: 1.4,
              transform: `translateY(${lerp(115, 0, subReveal)}%)`,
            }}
          >
            {subtitle}
          </div>
        </div>
      </div>
    </div>
  );
};

/**
 * 遵循 garden-skills/minimal-ui.md 的真实矢量交互光标（带点击缩放 0.88 与青蓝扩散涟漪环）
 */
const InteractiveCursor: React.FC<{
  x: number;
  y: number;
  opacity: number;
  clickAge: number; // >= 0 且 < 0.45 时触发按下与涟漪扩散
}> = ({ x, y, opacity, clickAge }) => {
  if (opacity <= 0.01) return null;
  const pressing = clickAge >= 0 && clickAge < 0.14;
  const rippleP = clickAge >= 0 && clickAge < 0.55 ? easeOutExpo(clickAge / 0.55) : 0;

  return (
    <div
      style={{
        position: 'absolute',
        left: x,
        top: y,
        zIndex: 70,
        opacity,
        pointerEvents: 'none',
        transform: `translate(-4px, -4px) scale(${pressing ? 0.88 : 1.0})`,
      }}
    >
      {/* 点击扩散青蓝涟漪环 */}
      {rippleP > 0.01 && (
        <div
          style={{
            position: 'absolute',
            left: -26,
            top: -26,
            width: 56,
            height: 56,
            borderRadius: '50%',
            border: '2.5px solid #67e8f9',
            boxShadow: '0 0 18px rgba(58,157,203,0.75)',
            transform: `scale(${lerp(0.25, 1.55, rippleP)})`,
            opacity: 1 - rippleP,
          }}
        />
      )}
      {/* 极简锐利矢量箭头光标 */}
      <svg
        width="30"
        height="34"
        viewBox="0 0 28 32"
        style={{ filter: 'drop-shadow(0 6px 12px rgba(0,0,0,0.52))' }}
      >
        <path
          d="M3 2 L3 25 L9.5 19.5 L14.5 29 L18.5 27 L13.5 17.5 L22 17.5 Z"
          fill="#ffffff"
          stroke="#0f172a"
          strokeWidth="1.8"
          strokeLinejoin="round"
        />
      </svg>
    </div>
  );
};

/**
 * Sopeek v2.0.0 60 秒电影级宣传片总控舞台（1920×1080 确定性纯函数）
 * 深度融合 ConardLi/garden-skills 动效工艺 + 真机 2048×1308 像素级 UI 复刻
 * + 双通道物理光圈虚化与大气雾气透视 3D 半透明磨砂云母雕塑
 */
export const SopeekStage: React.FC<SopeekStageProps> = ({ time }) => {
  const t = clamp(time, 0, 60);

  // =========================================================================
  // 1. 电影 2.39:1 宽银幕动态遮幅黑边（开场速切收紧 → 3.42s 爆破瞬间打开 → 终章收拢）
  // =========================================================================
  let cinemaBarH = 0;
  if (t < 3.42) {
    cinemaBarH = 68; // 2.39:1 电影感遮幅
  } else if (t < 4.25) {
    cinemaBarH = lerp(68, 0, easeOutExpo(invLerp(3.42, 4.25, t)));
  } else if (t >= 54.6) {
    cinemaBarH = lerp(0, 52, easeOutExpo(invLerp(54.6, 56.2, t)));
  }

  // =========================================================================
  // 2. 撞击微震屏（柔和低频阻尼 26 rad/s，彻底杜绝高频锯齿抽搐！）+ 瞬时色差
  // =========================================================================
  let shakeX = 0;
  let shakeY = 0;
  let chromaPulse = 0;
  if (t >= 3.42 && t < 3.82) {
    const dt = t - 3.42;
    const decay = Math.exp(-dt * 11.0);
    shakeX = Math.sin(dt * 26.0) * 11 * decay;
    shakeY = Math.cos(dt * 22.0) * 7 * decay;
    chromaPulse = Math.exp(-dt * 16.0);
  } else if (t >= 0.65 && t < 3.17) {
    const localCut = ((t - 0.65) % 0.42) / 0.42;
    chromaPulse = Math.exp(-localCut * 22.0) * 0.48;
  }

  // =========================================================================
  // 3. 3D 云母背景全局连续平滑曲线（C¹ 连续，彻底消灭换幕瞬间的阶跃跳帧！）
  // =========================================================================
  const sweepProgress =
    t >= 36.8 && t <= 39.2
      ? remap(t, 36.8, 39.2, 0.0, 1.0, easeInOutQuart)
      : -1.0;

  let globalLight = 0;
  if (t >= 36.8 && t < 39.2) {
    globalLight = easeInOutQuart(invLerp(36.8, 39.2, t));
  } else if (t >= 39.2 && t < 44.6) {
    globalLight = 1;
  } else if (t >= 44.6 && t < 45.8) {
    globalLight = 1 - easeInOutCubic(invLerp(44.6, 45.8, t));
  }

  // C¹ 连续摄像机纵深曲线（全程无任何分段阶跃！）
  const backdropZoom = sampleSmoothCurve(t, [
    [0.0, 1.35],
    [3.17, 1.65],
    [3.42, 1.52],
    [5.0, 0.16],
    [7.5, 0.48],
    [17.0, 0.24],
    [25.5, 0.32],
    [36.5, 0.36],
    [45.0, 0.62],
    [53.0, 0.12],
    [60.0, 0.06],
  ]);

  const dofStrength = sampleSmoothCurve(t, [
    [0.0, 1.18],
    [7.5, 0.94],
    [17.0, 1.02],
    [36.5, 1.18],
    [45.0, 0.96],
    [53.0, 1.22],
    [60.0, 1.22],
  ]);

  const backdropEnergy = sampleSmoothCurve(t, [
    [0.0, 1.0],
    [25.5, 1.15],
    [53.0, 1.05],
    [60.0, 0.95],
  ]);

  const camAngleY = Math.sin(t * 0.22) * 0.62;
  const camAngleX = Math.cos(t * 0.18) * 0.36;

  const darkTheme = resolveTheme(0);
  const lightTheme = resolveTheme(1);

  // =========================================================================
  // 4. 各幕场景状态
  // =========================================================================
  const act1Vis = envelope(t, 0.0, 0.08, 6.75, 7.6);
  const act2Vis = envelope(t, 7.2, 8.0, 16.0, 17.1);

  const act3Vis = envelope(t, 16.8, 17.7, 24.7, 25.6);
  const act3Local = Math.max(0, t - 16.8);
  const act3In = easeOutExpo(invLerp(0.0, 2.3, act3Local));
  const act3Explode = act3Local < 2.5 ? 1 - easeOutExpo(invLerp(0.1, 2.2, act3Local)) : 0;

  let act3LayoutBlend = 0;
  if (t >= 20.0 && t < 22.4) {
    act3LayoutBlend = easeInOutExpo(invLerp(20.0, 21.15, t));
  } else if (t >= 22.4 && t < 24.6) {
    act3LayoutBlend = 1 - easeInOutExpo(invLerp(22.7, 23.85, t));
  }

  // Act 03 真实交互矢量光标：从画面中下飞向右上「经典三栏布局」按钮并在 19.95s 精准点击！
  const act3CursorAlpha = envelope(t, 18.8, 19.2, 23.4, 23.9);
  const cur3Move1 = easeOutExpo(invLerp(18.9, 19.9, t));
  const cur3Move2 = easeInOutExpo(invLerp(21.7, 22.65, t));
  const cur3X =
    t < 21.7
      ? quadBezier(1180, 1520, 1725, cur3Move1)
      : lerp(1725, 1530, cur3Move2);
  const cur3Y =
    t < 21.7
      ? quadBezier(420, 220, 62, cur3Move1)
      : lerp(62, 62, cur3Move2);
  const cur3ClickAge =
    t >= 19.95 && t < 20.6
      ? t - 19.95
      : t >= 22.65 && t < 23.3
      ? t - 22.65
      : -1;

  const act4Vis = envelope(t, 25.2, 25.9, 35.8, 36.6);

  const act5Vis = envelope(t, 36.2, 36.9, 44.3, 45.1);
  const inDualSweep = t >= 36.7 && t <= 39.4;
  const diagEdgePct = remap(t, 36.8, 39.2, -35, 135, easeInOutQuart);

  const floatFocusP = easeInOutExpo(invLerp(40.0, 41.2, t));
  const floatStage =
    t < 40.9
      ? 0
      : t < 42.3
      ? easeOutCubic(invLerp(40.9, 41.8, t))
      : 1 + easeOutCubic(invLerp(42.3, 43.3, t));
  const floatAlpha = envelope(t, 39.8, 40.4, 44.3, 45.0);

  // Act 05 交互矢量光标：精准点击悬浮球触发 42.25s 展开！
  const cur5Alpha = envelope(t, 41.5, 41.85, 43.6, 44.0);
  const cur5Move = easeOutExpo(invLerp(41.55, 42.2, t));
  const cur5X = quadBezier(1480, 1660, 1756, cur5Move);
  const cur5Y = quadBezier(440, 290, 252, cur5Move);
  const cur5ClickAge = t >= 42.25 && t < 42.85 ? t - 42.25 : -1;

  const act6Vis = envelope(t, 44.8, 45.6, 52.2, 53.1);

  const act7Vis = easeOutExpo(invLerp(53.0, 54.4, t));
  const finaleBlur = easeInOutCubic(invLerp(55.0, 56.8, t));
  const finaleLogoP = spring(Math.max(0, t - 55.4), 130, 20);
  const finaleTextP = easeOutExpo(invLerp(56.2, 57.6, t));

  return (
    <div
      style={{
        width: 1920,
        height: 1080,
        position: 'relative',
        overflow: 'hidden',
        background: '#050a12',
        fontFamily: '"Microsoft YaHei UI", "Segoe UI", system-ui, sans-serif',
      }}
    >
      {/* 整舞台容器（承载撞击微震屏 shakeX/Y） */}
      <div
        style={{
          position: 'absolute',
          inset: 0,
          transform: `translate3d(${shakeX.toFixed(1)}px, ${shakeY.toFixed(1)}px, 0)`,
        }}
      >
        {/* 双通道物理光学 3D 云母背景：真实深度 + 大气雾气透视 + 16 采样光圈虚化 Bokeh */}
        <MicaRibbon3DBackdrop
          time={t}
          lightFactor={globalLight}
          energy={backdropEnergy}
          sweepProgress={sweepProgress}
          cameraAngleX={camAngleX}
          cameraAngleY={camAngleY}
          cameraZoom={backdropZoom}
          dofStrength={dofStrength}
          chromaPulse={chromaPulse}
        />

        {/* ACT 01 · 高能微距抽象 6 连速切 × 光学爆破英雄定格 */}
        {act1Vis > 0.005 && <HeroIntroFlash t={t} opacity={act1Vis} />}

        {/* ACT 02 · 英雄镜头①：100+ 格式「元素周期表」3D 无限滚动矩阵 */}
        {act2Vis > 0.005 && (
          <HeroFormatPeriodicTable localTime={Math.max(0, t - 7.2)} opacity={act2Vis} />
        )}

        {/* ACT 03 · 英雄镜头②：真机采样 1:1 像素级复刻界面 + 双布局（网格↔列表储存池） */}
        {act3Vis > 0.005 && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              perspective: 2200,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              opacity: act3Vis,
              pointerEvents: 'none',
            }}
          >
            <div
              style={{
                transformStyle: 'preserve-3d',
                transform: `translate3d(0, ${lerp(56, -54, act3In)}px, ${lerp(
                  -220,
                  10,
                  act3In,
                )}px) scale(${lerp(0.84, 0.98, act3In)}) rotateX(${lerp(
                  22,
                  5.5,
                  act3In,
                )}deg) rotateY(${lerp(-24, 6, act3In) - invLerp(19.0, 25.2, t) * 11}deg)`,
              }}
            >
              <SopeekWindow
                theme={darkTheme}
                time={t}
                activeFileId="sopeek-png"
                poolIds={[
                  'sopeek-png',
                  'aurora-raw',
                  'showreel-mp4',
                  'ambient-flac',
                  'spk-core-rs',
                  'spec-pdf',
                  'report-docx',
                  'release-7z',
                ]}
                layoutBlend={act3LayoutBlend}
                explode={act3Explode}
                showDrivesOnly={false}
                glassSheen={
                  t >= 19.0 && t <= 20.4
                    ? remap(t, 19.0, 20.4, -0.35, 1.45, easeInOutCubic)
                    : -1
                }
              />
            </div>

            {/* 顶部布局模式切换条（由真实矢量光标精准点击切换！） */}
            <div
              style={{
                position: 'absolute',
                top: 38,
                right: 64,
                zIndex: 48,
                display: 'flex',
                alignItems: 'center',
                gap: 6,
                padding: 6,
                borderRadius: 999,
                background: 'rgba(8, 18, 28, 0.78)',
                backdropFilter: 'blur(20px)',
                border: '1px solid rgba(103,232,249,0.36)',
                opacity: envelope(t, 19.1, 19.6, 24.4, 24.9),
              }}
            >
              {[
                { name: 'New 预览优先布局', active: act3LayoutBlend < 0.5 },
                { name: '经典三栏（列表储存池 + 底栏）', active: act3LayoutBlend >= 0.5 },
              ].map((pill) => (
                <div
                  key={pill.name}
                  style={{
                    padding: '7px 16px',
                    borderRadius: 999,
                    fontSize: 13,
                    fontWeight: 600,
                    background: pill.active ? '#3A9DCB' : 'transparent',
                    color: pill.active ? '#ffffff' : 'rgba(226,240,250,0.62)',
                  }}
                >
                  {pill.name}
                </div>
              ))}
            </div>

            <InteractiveCursor
              x={cur3X}
              y={cur3Y}
              opacity={act3CursorAlpha}
              clickAge={cur3ClickAge}
            />
          </div>
        )}

        {/* ACT 04 · 英雄镜头③：脱离主窗口的三段式独立特写蒙太奇 */}
        {act4Vis > 0.005 && (
          <HeroShowcaseMontage
            localTime={Math.max(0, t - 25.2)}
            globalTime={t}
            opacity={act4Vis}
          />
        )}

        {/* ACT 05 · 英雄镜头④：3D 光圈云母昼夜光浪 + 像素级复刻悬浮球三态特写 */}
        {act5Vis > 0.005 && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              perspective: 2200,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              opacity: act5Vis,
              pointerEvents: 'none',
            }}
          >
            <div
              style={{
                position: 'relative',
                transformStyle: 'preserve-3d',
                transform: `translate3d(${lerp(18, -220, floatFocusP)}px, ${lerp(
                  -54,
                  -42,
                  floatFocusP,
                )}px, ${lerp(0, -140, floatFocusP)}px) scale(${lerp(
                  0.96,
                  0.86,
                  floatFocusP,
                )}) rotateX(${lerp(5, 7, floatFocusP)}deg) rotateY(${lerp(
                  -6,
                  16,
                  floatFocusP,
                )}deg)`,
              }}
            >
              <SopeekWindow
                theme={inDualSweep ? darkTheme : globalLight > 0.5 ? lightTheme : darkTheme}
                time={t}
                activeFileId="aurora-raw"
                poolIds={['sopeek-png', 'aurora-raw', 'showreel-mp4', 'ambient-flac']}
                previewLocalTime={Math.max(0, t - 36.2)}
              />

              {inDualSweep && (
                <div
                  style={{
                    position: 'absolute',
                    inset: 0,
                    clipPath: `polygon(0 0, ${diagEdgePct + 26}% 0, ${diagEdgePct - 26}% 100%, 0 100%)`,
                  }}
                >
                  <SopeekWindow
                    theme={lightTheme}
                    time={t}
                    activeFileId="aurora-raw"
                    poolIds={['sopeek-png', 'aurora-raw', 'showreel-mp4', 'ambient-flac']}
                    previewLocalTime={Math.max(0, t - 36.2)}
                  />
                </div>
              )}

              {inDualSweep && (
                <div
                  style={{
                    position: 'absolute',
                    inset: -40,
                    overflow: 'hidden',
                    borderRadius: 12,
                  }}
                >
                  <div
                    style={{
                      position: 'absolute',
                      top: -220,
                      bottom: -220,
                      left: `${diagEdgePct}%`,
                      width: 112,
                      transform: 'translateX(-50%) rotate(22deg)',
                      background:
                        'linear-gradient(90deg, transparent 0%, rgba(103,232,249,0.58) 34%, rgba(255,255,255,0.98) 50%, rgba(147,197,253,0.45) 68%, transparent 100%)',
                      filter: 'blur(10px)',
                    }}
                  />
                </div>
              )}
            </div>

            {floatAlpha > 0.005 && (
              <div
                style={{
                  position: 'absolute',
                  right: 54,
                  top: 112,
                  zIndex: 48,
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'flex-end',
                  gap: 16,
                  opacity: floatAlpha,
                  transform: `translateY(${lerp(30, 0, floatAlpha)}px) rotateY(-10deg)`,
                }}
              >
                <div
                  style={{
                    padding: '6px 16px',
                    borderRadius: 999,
                    background: 'rgba(255,255,255,0.88)',
                    border: '1px solid rgba(58,157,203,0.38)',
                    color: '#0369a1',
                    fontSize: 12.5,
                    fontWeight: 700,
                    letterSpacing: 1.8,
                    boxShadow: '0 10px 26px rgba(15,42,68,0.14)',
                  }}
                >
                  GLOBAL FLOATING POOL · 双环贴边悬浮球
                </div>
                <FloatingPoolWidget
                  theme={lightTheme}
                  stage={floatStage}
                  count={t < 41.8 ? 3 : 4}
                  scale={1.28}
                />
              </div>
            )}

            <InteractiveCursor
              x={cur5X}
              y={cur5Y}
              opacity={cur5Alpha}
              clickAge={cur5ClickAge}
            />
          </div>
        )}

        {/* ACT 06 · 英雄镜头⑤：3D `spk_core.dll` Rust 玻璃芯片与纯键盘悬浮岛 */}
        {act6Vis > 0.005 && (
          <HeroRustCore localTime={Math.max(0, t - 44.8)} opacity={act6Vis} />
        )}

        {/* ACT 07 · 终章：深浅双境真机窗口翼展拱卫 + Sopeek 品牌定格 */}
        {t >= 53.0 && (
          <div
            style={{
              position: 'absolute',
              inset: 0,
              perspective: 2200,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              opacity: act7Vis,
              pointerEvents: 'none',
            }}
          >
            <div
              style={{
                position: 'absolute',
                inset: 0,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                filter: `blur(${(finaleBlur * 4.2).toFixed(1)}px)`,
                opacity: lerp(1, 0.48, finaleBlur),
                transformStyle: 'preserve-3d',
              }}
            >
              <div
                style={{
                  position: 'absolute',
                  transform: `translate3d(${lerp(460, 385, act7Vis)}px, -48px, -210px) scale(0.73) rotateX(9deg) rotateY(-24deg) rotateZ(2deg)`,
                }}
              >
                <SopeekWindow
                  theme={lightTheme}
                  time={t}
                  activeFileId="aurora-raw"
                  poolIds={['sopeek-png', 'aurora-raw', 'showreel-mp4', 'release-7z']}
                  previewLocalTime={1.2}
                />
              </div>
              <div
                style={{
                  position: 'absolute',
                  transform: `translate3d(${lerp(-460, -385, act7Vis)}px, 56px, -80px) scale(0.74) rotateX(8deg) rotateY(22deg) rotateZ(-2deg)`,
                }}
              >
                <SopeekWindow
                  theme={darkTheme}
                  time={t}
                  activeFileId="ambient-flac"
                  poolIds={['sopeek-png', 'showreel-mp4', 'ambient-flac', 'release-7z']}
                  previewLocalTime={t - 50}
                />
              </div>
            </div>

            {t >= 55.2 && (
              <div
                style={{
                  position: 'relative',
                  zIndex: 55,
                  display: 'flex',
                  flexDirection: 'column',
                  alignItems: 'center',
                  gap: 16,
                  transform: `scale(${lerp(0.86, 1, finaleLogoP)})`,
                  opacity: clamp(finaleLogoP),
                }}
              >
                <img
                  src="/Sopeek.png"
                  alt="Sopeek"
                  style={{
                    width: 152,
                    height: 152,
                    filter:
                      'drop-shadow(0 0 46px rgba(58,157,203,0.68)) drop-shadow(0 20px 44px rgba(0,0,0,0.65))',
                  }}
                />
                <div
                  style={{
                    fontSize: 76,
                    fontWeight: 800,
                    letterSpacing: 12,
                    paddingLeft: 12,
                    color: '#ffffff',
                    textShadow: '0 12px 44px rgba(4, 14, 26, 0.72)',
                  }}
                >
                  SOPEEK
                </div>
                <div
                  style={{
                    fontSize: 26,
                    fontWeight: 500,
                    color: '#f0f9ff',
                    letterSpacing: 4,
                    textShadow: '0 4px 20px rgba(0,0,0,0.65)',
                    opacity: finaleTextP,
                    transform: `translateY(${lerp(20, 0, finaleTextP)}px)`,
                  }}
                >
                  让文件浏览，如丝般高效顺滑
                </div>
                <div
                  style={{
                    marginTop: 8,
                    display: 'flex',
                    alignItems: 'center',
                    gap: 14,
                    opacity: finaleTextP,
                  }}
                >
                  {['v2.0.0', 'Windows 10 / 11 x64', 'AGPL-3.0 Open Source'].map((tag) => (
                    <span
                      key={tag}
                      style={{
                        padding: '6px 16px',
                        borderRadius: 999,
                        background: 'rgba(8, 18, 28, 0.74)',
                        border: '1px solid rgba(103, 232, 249, 0.42)',
                        backdropFilter: 'blur(14px)',
                        color: '#e0f2fe',
                        fontSize: 13,
                        fontWeight: 600,
                        letterSpacing: 1.5,
                      }}
                    >
                      {tag}
                    </span>
                  ))}
                </div>
              </div>
            )}
          </div>
        )}

        {/* garden-skills 极简遮罩基线弹出电影字幕（离场快于进场，一屏一句） */}
        <KineticCaption
          enTag="FRAMELESS MICA · DUAL LAYOUT"
          title="真机玻璃美学，双布局随心切换"
          subtitle="New 网格储存池与经典三栏列表储存池自由变形，忠实呈现 Windows 11 原生克制质感。"
          t={t}
          inStart={17.5}
          outStart={24.5}
        />

        {/* Act 04 三段独立字幕（严格各自出入点，彻底杜绝文字中途一帧抽换！） */}
        <KineticCaption
          enTag="CONIC LUMEN · SEAMLESS STAGING"
          title="冰透流光卡片，选片入池一气呵成"
          subtitle="双环锥形流光与 120° 扫光，拖入储存池同步完成 MD5 / SHA1 / SHA256 流式校验。"
          t={t}
          inStart={25.6}
          outStart={28.5}
        />

        <KineticCaption
          enTag="LIBMPV DIRECT · FLUID GPU AUDIO"
          title="硬件直连视听，原汁流体音频氛围"
          subtitle="libmpv 流畅解码 1080p/4K 视频，音频模式原生驱动 fluid.frag GPU 流体背景与极简信息面板。"
          t={t}
          inStart={29.0}
          outStart={32.1}
        />

        <KineticCaption
          enTag="8 NATIVE PREVIEWERS · ZERO SWITCHING"
          title="八大原生预览引擎，所见即所得"
          subtitle="RAW 取色、TextMate 高亮、原生 Office、PDF 索引、7z 免解压与可变字体全覆盖。"
          t={t}
          inStart={32.55}
          outStart={35.7}
        />

        <KineticCaption
          enTag="OPTICAL DOF MICA · FLOATING POOL"
          title="昼夜柔体云母流转，浮窗常驻桌面"
          subtitle="深浅双色统一通透色阶，搭配双环贴边悬浮球，跨应用拖入即刻收纳。"
          t={t}
          inStart={37.3}
          outStart={44.1}
          isLight={globalLight > 0.45}
        />

        <KineticCaption
          enTag="SPK_CORE.DLL · KEYBOARD-FIRST"
          title="Rust 原生加速，纯键盘疾速操控"
          subtitle="20 个原生 C-ABI 函数接管热点，全局 32 线程预算护航首帧，脱离鼠标畅快穿梭。"
          t={t}
          inStart={45.4}
          outStart={52.1}
        />
      </div>

      {/* 电影 2.39:1 宽银幕动态遮幅黑边（开场速切 & 终章定格仪式感） */}
      {cinemaBarH > 0.5 && (
        <>
          <div
            style={{
              position: 'absolute',
              top: 0,
              left: 0,
              right: 0,
              height: cinemaBarH,
              background: '#03060a',
              zIndex: 80,
              pointerEvents: 'none',
            }}
          />
          <div
            style={{
              position: 'absolute',
              bottom: 0,
              left: 0,
              right: 0,
              height: cinemaBarH,
              background: '#03060a',
              zIndex: 80,
              pointerEvents: 'none',
            }}
          />
        </>
      )}
    </div>
  );
};
