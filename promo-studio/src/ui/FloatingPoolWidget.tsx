import React from 'react';
import { SopeekTheme } from './tokens';
import { SvgIcon } from './SvgIcon';
import { clamp, easeOutCubic, lerp } from '../engine/motion';

interface FloatingPoolWidgetProps {
  theme: SopeekTheme;
  /**
   * 精确复刻真机 real_floating_collapsed.png & floating_pool_window.py：
   * 0.0 -> 64×64 极简圆形（正中双圆交叠细线图标 + 右上角强调色实心数字圆徽标）
   * 1.0 -> 212×64 拖入胶囊（横向向屏幕内侧拉伸）
   * 2.0 -> 296×300 展开玻璃列表面板
   */
  stage: number;
  count: number;
  opacity?: number;
  scale?: number;
}

const POOL_ROWS = [
  { name: '冰川极光.CR3', size: '42.8 MB', icon: '图像 – 3.svg' },
  { name: '产品发布片.mp4', size: '286.4 MB', icon: '视频 – 3.svg' },
  { name: '晨曦流体.flac', size: '58.2 MB', icon: '音乐 – 3.svg' },
  { name: 'Assets_v2.7z', size: '148.5 MB', icon: '压缩文件 – 3.svg' },
];

/** 1:1 复刻真机 real_floating_collapsed.png 正中央的极简双圆交叠线框符号 */
const DualRingGlyph: React.FC<{ color: string; size?: number }> = ({ color, size = 30 }) => (
  <svg width={size} height={size * 0.65} viewBox="0 0 36 22" fill="none">
    <circle cx="13.5" cy="11" r="7.5" stroke={color} strokeWidth="2.4" />
    <circle cx="22.5" cy="11" r="7.5" stroke={color} strokeWidth="2.4" />
  </svg>
);

export const FloatingPoolWidget: React.FC<FloatingPoolWidgetProps> = ({
  theme,
  stage,
  count,
  opacity = 1,
  scale = 1,
}) => {
  const dragP = easeOutCubic(clamp(stage, 0, 1));
  const expandP = easeOutCubic(clamp(stage - 1, 0, 1));

  const width = stage <= 1 ? lerp(64, 214, dragP) : lerp(214, 290, expandP);
  const height = stage <= 1 ? 64 : lerp(64, 296, expandP);
  const radius = stage <= 1 ? 32 : lerp(32, 16, expandP);

  return (
    <div
      style={{
        width,
        height,
        borderRadius: radius,
        opacity,
        transform: `scale(${scale})`,
        transformOrigin: 'top right',
        background: theme.isDark
          ? 'rgba(42, 43, 47, 0.94)'
          : 'rgba(252, 253, 255, 0.94)',
        backdropFilter: 'blur(26px)',
        border: `1.5px solid ${
          dragP > 0.15 && expandP < 0.5
            ? 'rgba(58, 157, 203, 0.9)'
            : theme.isDark
            ? 'rgba(255, 255, 255, 0.16)'
            : 'rgba(26, 26, 26, 0.14)'
        }`,
        boxShadow: theme.isDark
          ? '0 18px 46px rgba(0,0,0,0.58)'
          : '0 18px 44px rgba(15, 42, 68, 0.18)',
        overflow: 'visible',
        position: 'relative',
        color: theme.text,
      }}
    >
      {/* 折叠圆形 / 拖入胶囊态（严格匹配 real_floating_collapsed.png 像素比例） */}
      {expandP < 0.85 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            height: 64,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'flex-end',
            padding: dragP < 0.05 ? '0' : '0 15px 0 18px',
            gap: 10,
            opacity: 1 - expandP * 1.3,
          }}
        >
          {dragP > 0.12 && (
            <div
              style={{
                flex: 1,
                whiteSpace: 'nowrap',
                overflow: 'hidden',
                fontSize: 12.5,
                fontWeight: 600,
                color: theme.accentText,
                opacity: clamp((dragP - 0.15) / 0.6),
              }}
            >
              松开加入储存池
            </div>
          )}
          <div
            style={{
              width: dragP < 0.05 ? 64 : 36,
              height: 64,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              flexShrink: 0,
              position: 'relative',
            }}
          >
            <DualRingGlyph color={theme.isDark ? '#f4f6f8' : '#26282e'} size={30} />
            {/* 右上角实心圆形数字角标（与 real_floating_collapsed.png 位置和尺寸 1:1 一致） */}
            <div
              style={{
                position: 'absolute',
                top: 4,
                right: dragP < 0.05 ? 4 : -6,
                minWidth: 20,
                height: 20,
                padding: '0 5px',
                borderRadius: 10,
                background: theme.accent,
                color: '#ffffff',
                fontSize: 11,
                fontWeight: 700,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                boxShadow: '0 2px 8px rgba(58,157,203,0.48)',
              }}
            >
              {count}
            </div>
          </div>
        </div>
      )}

      {/* 展开态面板内容 */}
      {expandP > 0.12 && (
        <div
          style={{
            padding: '12px 14px',
            display: 'flex',
            flexDirection: 'column',
            gap: 9,
            opacity: clamp((expandP - 0.15) / 0.65),
            overflow: 'hidden',
            height: '100%',
            borderRadius: radius,
          }}
        >
          <div
            style={{
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              paddingBottom: 8,
              borderBottom: `1px solid ${theme.divider}`,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
              <DualRingGlyph color={theme.accent} size={20} />
              <span style={{ fontSize: 13, fontWeight: 600 }}>存储池 ({count})</span>
            </div>
            <span
              style={{
                fontSize: 10,
                padding: '2px 7px',
                borderRadius: 99,
                background: theme.selectedBg,
                color: theme.accentText,
                fontWeight: 600,
              }}
            >
              贴边常驻
            </span>
          </div>

          <div style={{ display: 'flex', flexDirection: 'column', gap: 6 }}>
            {POOL_ROWS.slice(0, Math.min(4, count)).map((item) => (
              <div
                key={item.name}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  gap: 10,
                  padding: '6px 9px',
                  borderRadius: 7,
                  background: theme.panelFill,
                  border: `1px solid ${theme.cardBorder}`,
                }}
              >
                <SvgIcon name={item.icon} size={22} />
                <div style={{ flex: 1, minWidth: 0 }}>
                  <div
                    style={{
                      fontSize: 11.5,
                      fontWeight: 600,
                      whiteSpace: 'nowrap',
                      overflow: 'hidden',
                      textOverflow: 'ellipsis',
                    }}
                  >
                    {item.name}
                  </div>
                  <div style={{ fontSize: 10, color: theme.textSecondary }}>{item.size}</div>
                </div>
              </div>
            ))}
          </div>

          <div
            style={{
              marginTop: 'auto',
              fontSize: 10.5,
              color: theme.textHint,
              textAlign: 'center',
            }}
          >
            支持桌面拖入收纳 / 拖出即复制
          </div>
        </div>
      )}
    </div>
  );
};
