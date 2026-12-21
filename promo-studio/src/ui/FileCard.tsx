import React from 'react';
import { SopeekTheme } from './tokens';
import { SvgIcon } from './SvgIcon';
import { easeInOutSine } from '../engine/motion';

interface FileCardProps {
  name: string;
  icon: string;
  theme: SopeekTheme;
  /** 当前全局时间（秒），用于驱动源码级 5.0s 锥形流光与 5.5s 120° 扫光 */
  time: number;
  isPreviewing?: boolean;
  inPool?: boolean;
  boxSelected?: boolean;
  compact?: boolean;
  opacity?: number;
  scale?: number;
}

/**
 * 1:1 复刻 src/sopeek/ui/components/file_card_core.py + file_card_delegate.py
 * - 网格尺寸约 72×102，圆角 8px
 * - 预览态：外环 2px 锥形流光主环（5.0s/圈）+ 内环 1.5px 隔离环 + 120° 斜向玻璃扫光（5.5s 周期）
 */
export const FileCard: React.FC<FileCardProps> = ({
  name,
  icon,
  theme,
  time,
  isPreviewing = false,
  inPool = false,
  boxSelected = false,
  compact = false,
  opacity = 1,
  scale = 1,
}) => {
  // 严格复刻 PREVIEW_EDGE_PERIOD_S = 5.0, PREVIEW_SHEEN_PERIOD_S = 5.5, PREVIEW_SHEEN_SWEEP_S = 1.35
  const angleDeg = (time * 360) / 5.0;
  const sheenPhase = time % 5.5;
  const sheenActive = isPreviewing && sheenPhase < 1.35;
  const sheenProg = sheenActive ? easeInOutSine(sheenPhase / 1.35) : 0;

  const baseBg =
    inPool || boxSelected
      ? theme.selectedBg
      : isPreviewing && !theme.isDark
      ? 'rgba(239, 248, 252, 0.96)'
      : theme.cardFill;

  const borderStyle = isPreviewing
    ? '1px solid transparent'
    : boxSelected
    ? `1.5px dashed ${theme.accent}`
    : inPool
    ? `1px solid rgba(58, 157, 203, 0.65)`
    : `1px solid ${theme.cardBorder}`;

  return (
    <div
      style={{
        position: 'relative',
        width: compact ? 66 : 74,
        height: compact ? 86 : 98,
        borderRadius: 8,
        padding: '7px 5px 5px',
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'space-between',
        background: baseBg,
        border: borderStyle,
        boxSizing: 'border-box',
        opacity,
        transform: `scale(${scale})`,
        overflow: 'hidden',
        boxShadow: isPreviewing
          ? theme.isDark
            ? '0 0 18px rgba(58, 157, 203, 0.34), inset 0 0 0 1px rgba(255,255,255,0.08)'
            : '0 4px 16px rgba(58, 157, 203, 0.25)'
          : 'none',
      }}
    >
      {/* 源码级双环锥形流光边框（仅预览态） */}
      {isPreviewing && (
        <>
          <div
            style={{
              position: 'absolute',
              inset: 0,
              borderRadius: 8,
              padding: 2,
              background: `conic-gradient(from ${angleDeg.toFixed(1)}deg, ${theme.previewConicStops})`,
              WebkitMask: 'linear-gradient(#fff 0 0) content-box, linear-gradient(#fff 0 0)',
              WebkitMaskComposite: 'xor',
              maskComposite: 'exclude',
              pointerEvents: 'none',
            }}
          />
          {/* 1.5px 隔离内环 */}
          <div
            style={{
              position: 'absolute',
              inset: 2,
              borderRadius: 6,
              border: `1.5px solid ${theme.isolationRing}`,
              pointerEvents: 'none',
            }}
          />
        </>
      )}

      {/* 120° 斜向表面玻璃扫光 */}
      {sheenActive && (
        <div
          style={{
            position: 'absolute',
            inset: -24,
            background: `linear-gradient(120deg, transparent 32%, rgba(255,255,255,${theme.sheenPeak}) 50%, transparent 68%)`,
            transform: `translateX(${(sheenProg * 220 - 110).toFixed(1)}%)`,
            pointerEvents: 'none',
          }}
        />
      )}

      {/* 入池微小青蓝指示点 */}
      {inPool && !compact && (
        <div
          style={{
            position: 'absolute',
            top: 5,
            right: 5,
            width: 6,
            height: 6,
            borderRadius: '50%',
            background: theme.accent,
            boxShadow: '0 0 6px rgba(58,157,203,0.9)',
          }}
        />
      )}

      {/* 图标区域（MEDIA_ICON_SCALE 1.10） */}
      <div
        style={{
          flex: 1,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          width: '100%',
        }}
      >
        <SvgIcon name={icon} size={compact ? 34 : 40} />
      </div>

      {/* 智能文件名显示（确保 4~5 字 + .CR3/.mp4/.flac 扩展名完整不截断） */}
      <div
        style={{
          fontSize: compact ? 8.6 : 9.0,
          lineHeight: 1.24,
          color: theme.text,
          textAlign: 'center',
          width: '100%',
          overflow: 'hidden',
          textOverflow: 'ellipsis',
          whiteSpace: 'nowrap',
          padding: '0 1px',
          minHeight: compact ? 15 : 16,
          letterSpacing: -0.25,
        }}
      >
        {name}
      </div>
    </div>
  );
};

/** 精准复刻 assets/example1.png 左侧磁盘圆环卡片（41% C: / 28% D:） */
export const DriveRingCard: React.FC<{
  label: string;
  percent: number;
  theme: SopeekTheme;
}> = ({ label, percent, theme }) => {
  const r = 17;
  const circ = 2 * Math.PI * r;
  const dash = circ * (percent / 100);
  return (
    <div
      style={{
        width: 74,
        height: 98,
        borderRadius: 8,
        background: theme.cardFill,
        border: `1px solid ${theme.cardBorder}`,
        display: 'flex',
        flexDirection: 'column',
        alignItems: 'center',
        justifyContent: 'center',
        gap: 8,
      }}
    >
      <div style={{ position: 'relative', width: 42, height: 42 }}>
        <svg width="42" height="42" viewBox="0 0 42 42">
          <circle
            cx="21"
            cy="21"
            r={r}
            fill="none"
            stroke={theme.trackFill}
            strokeWidth="3.2"
          />
          <circle
            cx="21"
            cy="21"
            r={r}
            fill="none"
            stroke={theme.accent}
            strokeWidth="3.2"
            strokeLinecap="round"
            strokeDasharray={`${dash} ${circ}`}
            transform="rotate(-90 21 21)"
          />
        </svg>
        <div
          style={{
            position: 'absolute',
            inset: 0,
            display: 'flex',
            alignItems: 'center',
            justifyContent: 'center',
            fontSize: 10,
            fontWeight: 600,
            color: theme.text,
          }}
        >
          {percent}%
        </div>
      </div>
      <div style={{ fontSize: 11, color: theme.textSecondary, fontWeight: 500 }}>{label}</div>
    </div>
  );
};
