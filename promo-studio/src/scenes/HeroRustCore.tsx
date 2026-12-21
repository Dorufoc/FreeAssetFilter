import React from 'react';
import {
  clamp,
  easeOutExpo,
  invLerp,
  lerp,
  spring,
} from '../engine/motion';

interface HeroRustCoreProps {
  /** 本幕局部时间（0 .. 8.0s） */
  localTime: number;
  opacity: number;
}

const KEYCAPS = [
  { key: 'F6', label: '焦点区跃迁', start: 0.9 },
  { key: 'Ctrl + →', label: '空间导航', start: 1.8 },
  { key: 'Tab', label: '秒速入池', start: 2.7 },
  { key: 'Space', label: '播放 / 暂停', start: 3.6 },
  { key: '1 · 2 · 3', label: '点按倍速', start: 4.5 },
  { key: 'Ctrl + \\', label: '全屏预览', start: 5.4 },
];

/**
 * 英雄镜头⑤：3D `spk_core.dll` Rust 原生芯片核心 + 20 通道流光电路 + 机械玻璃快捷键悬浮岛
 * 彻底摆脱单调主窗口视角，打造苹果 M 芯片发布会级的硬核性能英雄镜头！
 */
export const HeroRustCore: React.FC<HeroRustCoreProps> = ({ localTime, opacity }) => {
  if (opacity <= 0.005) return null;

  const chipSpring = spring(localTime, 130, 19);
  const continuousPulse = localTime * 1.4;

  const metrics = [
    {
      side: 'left' as const,
      num: `${lerp(1.0, 2.65, easeOutExpo(invLerp(0.4, 2.1, localTime))).toFixed(2)}×`,
      title: 'Rust 流式目录扫描',
      desc: '10,000 条目仅 50.5ms · 零额外 syscall',
      delay: 0.2,
    },
    {
      side: 'left' as const,
      num: `${Math.round(lerp(0, 20, easeOutExpo(invLerp(0.6, 2.2, localTime))))}`,
      title: 'C-ABI 原生导出加速',
      desc: 'EXIF · 高亮 · 三哈希 · 7z · SVG · 字体',
      delay: 0.36,
    },
    {
      side: 'right' as const,
      num: `${Math.round(lerp(206, 50, easeOutExpo(invLerp(0.8, 2.4, localTime))))}ms`,
      title: '全树零闪烁主题切换',
      desc: 'Widget 级增量 QSS 注册表派发',
      delay: 0.28,
    },
    {
      side: 'right' as const,
      num: '≤ 32',
      title: '全局命名线程池预算',
      desc: '5 命名池 + Rayon 池，长任务绝不饿死首帧',
      delay: 0.44,
    },
  ];

  // 连续平滑按压相位（不再使用硬切 Math.floor 边界）
  const keyCycle = Math.max(0, localTime - 0.8) / 0.95;

  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        perspective: 2000,
        opacity,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 44,
        paddingBottom: 68,
        pointerEvents: 'none',
      }}
    >
      {/* 上半区：左性能碑 — 中央 3D Rust 玻璃芯片 — 右性能碑 */}
      <div
        style={{
          position: 'relative',
          width: 1620,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          transformStyle: 'preserve-3d',
        }}
      >
        {/* SVG 光路脉冲连线（从芯片辐射至两侧 4 块性能碑） */}
        <svg
          viewBox="0 0 1620 420"
          style={{
            position: 'absolute',
            inset: 0,
            width: '100%',
            height: '100%',
            overflow: 'visible',
            pointerEvents: 'none',
          }}
        >
          <defs>
            <linearGradient id="traceGrad" x1="0" y1="0" x2="1" y2="0">
              <stop offset="0%" stopColor="#3A9DCB" stopOpacity="0.15" />
              <stop offset="50%" stopColor="#67e8f9" stopOpacity="0.85" />
              <stop offset="100%" stopColor="#3A9DCB" stopOpacity="0.15" />
            </linearGradient>
          </defs>
          {[
            'M 640 165 L 540 165 L 490 110 L 420 110',
            'M 640 255 L 540 255 L 490 310 L 420 310',
            'M 980 165 L 1080 165 L 1130 110 L 1200 110',
            'M 980 255 L 1080 255 L 1130 310 L 1200 310',
          ].map((d, idx) => (
            <g key={idx}>
              <path d={d} stroke="rgba(103,232,249,0.28)" strokeWidth="2" fill="none" />
              <path
                d={d}
                stroke="url(#traceGrad)"
                strokeWidth="3.5"
                strokeDasharray="64 260"
                strokeDashoffset={-continuousPulse * 324 - idx * 45}
                fill="none"
              />
            </g>
          ))}
        </svg>

        {/* 左两块立体性能碑 */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 24, width: 420, zIndex: 5 }}>
          {metrics
            .filter((m) => m.side === 'left')
            .map((m) => {
              const sp = spring(Math.max(0, localTime - m.delay), 150, 21);
              return (
                <div
                  key={m.title}
                  style={{
                    padding: '22px 26px',
                    borderRadius: 18,
                    background: 'rgba(9, 20, 30, 0.74)',
                    backdropFilter: 'blur(24px)',
                    border: '1px solid rgba(103, 232, 249, 0.3)',
                    boxShadow:
                      '0 24px 54px rgba(0,0,0,0.5), inset 0 1px 0 rgba(255,255,255,0.14)',
                    transform: `translateX(${lerp(-45, 0, sp)}px) rotateY(10deg)`,
                    opacity: clamp(sp),
                  }}
                >
                  <div
                    style={{
                      fontSize: 46,
                      fontWeight: 900,
                      lineHeight: 1,
                      background: 'linear-gradient(135deg, #ffffff 15%, #67e8f9 65%, #3A9DCB 100%)',
                      WebkitBackgroundClip: 'text',
                      WebkitTextFillColor: 'transparent',
                    }}
                  >
                    {m.num}
                  </div>
                  <div style={{ fontSize: 17, fontWeight: 700, color: '#ffffff', marginTop: 8 }}>
                    {m.title}
                  </div>
                  <div style={{ fontSize: 12.5, color: 'rgba(203,225,240,0.72)', marginTop: 4 }}>
                    {m.desc}
                  </div>
                </div>
              );
            })}
        </div>

        {/* 中央：3D 悬浮透明磨砂玻璃芯片核心 `spk_core.dll` */}
        <div
          style={{
            position: 'relative',
            width: 340,
            height: 340,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            transformStyle: 'preserve-3d',
            transform: `scale(${lerp(0.76, 1.0, chipSpring)}) rotateX(${
              14 + Math.sin(localTime * 1.1) * 4
            }deg) rotateY(${Math.cos(localTime * 0.9) * 10}deg)`,
            zIndex: 10,
          }}
        >
          {/* 外圈芯片金属引脚 */}
          <div
            style={{
              position: 'absolute',
              inset: 14,
              borderRadius: 34,
              border: '2px dashed rgba(103, 232, 249, 0.35)',
              transform: `rotate(${(localTime * 12).toFixed(1)}deg)`,
            }}
          />
          {/* 芯片发光主体玻璃方块 */}
          <div
            style={{
              width: 268,
              height: 268,
              borderRadius: 30,
              background:
                'linear-gradient(145deg, rgba(22, 48, 68, 0.88) 0%, rgba(10, 22, 34, 0.95) 60%, rgba(18, 42, 62, 0.9) 100%)',
              backdropFilter: 'blur(26px)',
              border: '2px solid rgba(103, 232, 249, 0.65)',
              boxShadow:
                '0 36px 90px rgba(0,0,0,0.72), 0 0 70px rgba(58,157,203,0.42), inset 0 2px 0 rgba(255,255,255,0.3)',
              display: 'flex',
              flexDirection: 'column',
              alignItems: 'center',
              justifyContent: 'center',
              gap: 10,
              position: 'relative',
              overflow: 'hidden',
            }}
          >
            {/* 芯片玻璃斜向扫描反光（往返完全越出芯片外边缘，零跳帧循环） */}
            <div
              style={{
                position: 'absolute',
                inset: -60,
                background:
                  'linear-gradient(125deg, transparent 38%, rgba(255,255,255,0.16) 50%, transparent 62%)',
                transform: `translateX(${((localTime * 120) % 680) - 340}px)`,
              }}
            />
            <img
              src="/Sopeek.png"
              alt=""
              style={{
                width: 72,
                height: 72,
                filter: 'drop-shadow(0 0 24px rgba(58,157,203,0.8))',
              }}
            />
            <div
              style={{
                fontFamily: '"Cascadia Mono", Consolas, monospace',
                fontSize: 24,
                fontWeight: 800,
                letterSpacing: 1.5,
                color: '#ffffff',
              }}
            >
              spk_core.dll
            </div>
            <div
              style={{
                padding: '4px 12px',
                borderRadius: 999,
                background: 'rgba(251, 146, 60, 0.2)',
                border: '1px solid rgba(251, 146, 60, 0.65)',
                color: '#fdba74',
                fontSize: 11.5,
                fontWeight: 700,
                letterSpacing: 2,
              }}
            >
              RUST NATIVE ENGINE
            </div>
            <div style={{ fontSize: 11.5, color: 'rgba(186, 230, 253, 0.78)' }}>
              + thumbnail_rust · libmpv · Direct GPU
            </div>
          </div>
        </div>

        {/* 右两块立体性能碑 */}
        <div style={{ display: 'flex', flexDirection: 'column', gap: 24, width: 420, zIndex: 5 }}>
          {metrics
            .filter((m) => m.side === 'right')
            .map((m) => {
              const sp = spring(Math.max(0, localTime - m.delay), 150, 21);
              return (
                <div
                  key={m.title}
                  style={{
                    padding: '22px 26px',
                    borderRadius: 18,
                    background: 'rgba(9, 20, 30, 0.74)',
                    backdropFilter: 'blur(24px)',
                    border: '1px solid rgba(103, 232, 249, 0.3)',
                    boxShadow:
                      '0 24px 54px rgba(0,0,0,0.5), inset 0 1px 0 rgba(255,255,255,0.14)',
                    transform: `translateX(${lerp(45, 0, sp)}px) rotateY(-10deg)`,
                    opacity: clamp(sp),
                  }}
                >
                  <div
                    style={{
                      fontSize: 46,
                      fontWeight: 900,
                      lineHeight: 1,
                      background: 'linear-gradient(135deg, #ffffff 15%, #67e8f9 65%, #3A9DCB 100%)',
                      WebkitBackgroundClip: 'text',
                      WebkitTextFillColor: 'transparent',
                    }}
                  >
                    {m.num}
                  </div>
                  <div style={{ fontSize: 17, fontWeight: 700, color: '#ffffff', marginTop: 8 }}>
                    {m.title}
                  </div>
                  <div style={{ fontSize: 12.5, color: 'rgba(203,225,240,0.72)', marginTop: 4 }}>
                    {m.desc}
                  </div>
                </div>
              );
            })}
        </div>
      </div>

      {/* 下半区：3D 机械玻璃纯键盘快捷键悬浮岛 */}
      <div
        style={{
          padding: '18px 28px',
          borderRadius: 20,
          background: 'rgba(8, 18, 28, 0.76)',
          backdropFilter: 'blur(24px)',
          border: '1px solid rgba(103, 232, 249, 0.28)',
          boxShadow: '0 24px 60px rgba(0,0,0,0.55)',
          display: 'flex',
          alignItems: 'center',
          gap: 18,
          transform: `rotateX(14deg) translateY(${lerp(36, 0, chipSpring)}px)`,
        }}
      >
        <div style={{ paddingRight: 14, borderRight: '1px solid rgba(255,255,255,0.14)' }}>
          <div style={{ fontSize: 11, color: '#67e8f9', fontWeight: 700, letterSpacing: 2 }}>
            KEYBOARD-FIRST
          </div>
          <div style={{ fontSize: 15, fontWeight: 700, color: '#ffffff', marginTop: 2 }}>
            全流程脱离鼠标疾速流
          </div>
        </div>
        {KEYCAPS.map((kc, idx) => {
          // 连续钟形按压包络：按键柔顺按下再自然回弹，彻底消除硬切抽搐
          const cyclePos = keyCycle % KEYCAPS.length;
          let dist = Math.abs(cyclePos - (idx + 0.5));
          dist = Math.min(dist, KEYCAPS.length - dist);
          const pressAmt = clamp(1 - dist / 0.58);
          const pressSmooth = pressAmt * pressAmt * (3 - 2 * pressAmt);
          return (
            <div
              key={kc.key}
              style={{
                display: 'flex',
                flexDirection: 'column',
                alignItems: 'center',
                gap: 6,
                transform: `translateY(${(pressSmooth * 4.5).toFixed(2)}px) scale(${lerp(1, 0.965, pressSmooth).toFixed(3)})`,
              }}
            >
              <div
                style={{
                  minWidth: 74,
                  height: 40,
                  padding: '0 14px',
                  borderRadius: 10,
                  background: `linear-gradient(180deg, rgba(${Math.round(lerp(255, 58, pressSmooth))},${Math.round(lerp(255, 157, pressSmooth))},${Math.round(lerp(255, 203, pressSmooth))},${lerp(0.14, 0.96, pressSmooth).toFixed(2)}), rgba(${Math.round(lerp(255, 34, pressSmooth))},${Math.round(lerp(255, 121, pressSmooth))},${Math.round(lerp(255, 166, pressSmooth))},${lerp(0.05, 0.94, pressSmooth).toFixed(2)}))`,
                  border: `1.5px solid rgba(${Math.round(lerp(255, 165, pressSmooth))},${Math.round(lerp(255, 243, pressSmooth))},${Math.round(lerp(255, 252, pressSmooth))},${lerp(0.2, 0.95, pressSmooth).toFixed(2)})`,
                  boxShadow: `0 ${Math.round(lerp(6, 1, pressSmooth))}px 0 rgba(0,0,0,${lerp(0.45, 0.12, pressSmooth).toFixed(2)}), 0 0 ${Math.round(24 * pressSmooth)}px rgba(58,157,203,${(0.75 * pressSmooth).toFixed(2)}), inset 0 1px 0 rgba(255,255,255,${lerp(0.22, 0.5, pressSmooth).toFixed(2)})`,
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'center',
                  fontFamily: '"Cascadia Mono", Consolas, monospace',
                  fontSize: 13.5,
                  fontWeight: 800,
                  color: '#ffffff',
                }}
              >
                {kc.key}
              </div>
              <span
                style={{
                  fontSize: 11.5,
                  fontWeight: pressSmooth > 0.45 ? 700 : 400,
                  color: `rgba(${Math.round(lerp(203, 125, pressSmooth))},${Math.round(lerp(225, 211, pressSmooth))},${Math.round(lerp(240, 252, pressSmooth))},${lerp(0.65, 1.0, pressSmooth).toFixed(2)})`,
                }}
              >
                {kc.label}
              </span>
            </div>
          );
        })}
      </div>
    </div>
  );
};
