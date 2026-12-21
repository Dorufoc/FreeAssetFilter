import React from 'react';
import { SopeekTheme } from './tokens';
import { DEMO_FILES, DemoFileItem } from './demoData';
import { FileCard, DriveRingCard } from './FileCard';
import { PreviewCanvas } from './PreviewCanvases';
import { SvgIcon } from './SvgIcon';
import { clamp, lerp } from '../engine/motion';

export type FocusZoneKey = 'none' | 'selector' | 'preview' | 'pool' | 'info';

export interface SopeekWindowProps {
  theme: SopeekTheme;
  time: number;
  activeFileId: string;
  poolIds: string[];
  boxSelectedIds?: string[];
  boxRect?: { x: number; y: number; w: number; h: number; opacity: number } | null;
  /** 0 = New 布局（example1/2.png），1 = 经典三栏（example3.png，含右列 48px 统一操作底栏） */
  layoutBlend?: number;
  /** 3D Z 轴组装解构系数 0..1 */
  explode?: number;
  zoneReveal?: {
    titlebar: number;
    selector: number;
    preview: number;
    pool: number;
    info: number;
  };
  focusZone?: FocusZoneKey;
  focusRingOpacity?: number;
  infoExpanded?: boolean;
  hashProgress?: number;
  previewLocalTime?: number;
  /** 模仿 example1.png 在左栏展示 C:/D: 磁盘视图 */
  showDrivesOnly?: boolean;
  glassSheen?: number;
  width?: number;
  height?: number;
}

const TitleBarButton: React.FC<{ icon: string; theme: SopeekTheme }> = ({ icon, theme }) => (
  <div
    style={{
      width: 32,
      height: 32,
      borderRadius: 6,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
    }}
  >
    <SvgIcon name={icon} size={14} color={theme.text} opacity={0.86} />
  </div>
);

/**
 * 1:1 忠实复刻 Sopeek 真机窗口（严格校对 assets/example1.png / example2.png / example3.png 与源码）
 * - 标题栏 48px：20px Sopeek Logo + 8px gap + 14px Sopeek + 右侧 5 个 32×32 ghost 按钮
 * - 左栏文件选择器：顶栏 88px（独立 8px 圆角框）+ 10px + 内容区 + 10px + 底栏 48px（独立框：N 个条目 | 生成缩略图 | clean）
 * - New 布局 (layoutBlend=0)：右上 16:9 预览区（工具栏内置 locate/copy/open/fullscreen/close），
 *   右下 50:50（左储存池内容+48px底栏，右信息面板通高直抵底缘！）
 * - 经典三栏 (layoutBlend=1)：左选择 | 中储存池全高+48px底栏 | 右列（上预览 + 中信息 + 下 48px 统一操作底栏）
 */
export const SopeekWindow: React.FC<SopeekWindowProps> = ({
  theme,
  time,
  activeFileId,
  poolIds,
  boxSelectedIds = [],
  boxRect = null,
  layoutBlend = 0,
  explode = 0,
  zoneReveal = { titlebar: 1, selector: 1, preview: 1, pool: 1, info: 1 },
  focusZone = 'none',
  focusRingOpacity = 0,
  infoExpanded = false,
  hashProgress = 0,
  previewLocalTime = 0,
  showDrivesOnly = false,
  glassSheen = -1,
  width = 1260,
  height = 770,
}) => {
  const activeFile: DemoFileItem =
    DEMO_FILES.find((f) => f.id === activeFileId) ?? DEMO_FILES[0];
  const poolFiles = poolIds
    .map((id) => DEMO_FILES.find((f) => f.id === id))
    .filter((x): x is DemoFileItem => Boolean(x));

  const totalPoolBytes = poolFiles.reduce((acc, f) => acc + f.sizeBytes, 0);
  const totalPoolSizeStr =
    totalPoolBytes >= 1024 ** 3
      ? `${(totalPoolBytes / 1024 ** 3).toFixed(2)} GB`
      : totalPoolBytes >= 1024 ** 2
      ? `${(totalPoolBytes / 1024 ** 2).toFixed(2)} MB`
      : totalPoolBytes > 0
      ? `${(totalPoolBytes / 1024).toFixed(1)} KB`
      : '0 B';

  // 严格对齐 main_layout.py 常量：HANDLE_WIDTH = 10, CLASSIC_ACTION_SLOT_PX = 48, 顶栏 48
  const pad = 10;
  const gap = 10;
  const titleH = 48;
  const innerW = width - pad * 2;
  const innerH = height - titleH - pad;
  const leftW = Math.floor((innerW - gap * 2) / 3);
  const rightAreaX = leftW + gap;
  const rightAreaW = innerW - rightAreaX;

  // New 布局几何（严格对齐 example1.png：右上 16:9 预览占 ~63%，右下储存池与信息面板 50:50）
  const newPreviewH = Math.round(innerH * 0.625);
  const newBotY = newPreviewH + gap;
  const newBotH = innerH - newBotY;
  const newHalfW = Math.floor((rightAreaW - gap) / 2);

  // Classic 经典三栏几何（严格对齐 example3.png：右列最底留 48px 统一操作底栏）
  const classicPoolX = leftW + gap;
  const classicRightX = (leftW + gap) * 2;
  const classicRightW = innerW - classicRightX;
  const classicActionH = 48;
  const classicRightAvailH = innerH - classicActionH - gap;
  const classicPreviewH = Math.round((classicRightAvailH - gap) * 0.5);
  const classicInfoY = classicPreviewH + gap;
  const classicInfoH = classicRightAvailH - classicPreviewH - gap;

  const b = clamp(layoutBlend);
  const rectSelector = { x: 0, y: 0, w: leftW, h: innerH };
  const rectPreview = {
    x: lerp(rightAreaX, classicRightX, b),
    y: 0,
    w: lerp(rightAreaW, classicRightW, b),
    h: lerp(newPreviewH, classicPreviewH, b),
  };
  const rectPool = {
    x: lerp(rightAreaX, classicPoolX, b),
    y: lerp(newBotY, 0, b),
    w: lerp(newHalfW, leftW, b),
    h: lerp(newBotH, innerH, b),
  };
  const rectInfo = {
    x: lerp(rightAreaX + newHalfW + gap, classicRightX, b),
    y: lerp(newBotY, classicInfoY, b),
    w: lerp(rightAreaW - newHalfW - gap, classicRightW, b),
    h: lerp(newBotH, classicInfoH, b),
  };

  const panelStyle: React.CSSProperties = {
    borderRadius: 8,
    background: theme.panelFill,
    border: `1px solid ${theme.panelBorder}`,
    boxSizing: 'border-box',
  };

  const renderFocusRing = (key: FocusZoneKey) =>
    focusZone === key && focusRingOpacity > 0.01 ? (
      <div
        style={{
          position: 'absolute',
          inset: -2,
          borderRadius: 9,
          border: '2px solid #3A9DCB',
          boxShadow: `0 0 22px rgba(58, 157, 203, ${(0.75 * focusRingOpacity).toFixed(2)})`,
          opacity: focusRingOpacity,
          pointerEvents: 'none',
          zIndex: 24,
        }}
      />
    ) : null;

  return (
    <div
      style={{
        width,
        height,
        borderRadius: 10,
        background: theme.windowBg,
        border: `1px solid ${theme.windowBorder}`,
        boxShadow: theme.isDark
          ? '0 38px 96px rgba(0, 0, 0, 0.72), 0 0 0 1px rgba(255,255,255,0.05) inset'
          : '0 34px 86px rgba(15, 42, 68, 0.2), 0 0 0 1px rgba(255,255,255,0.88) inset',
        position: 'relative',
        overflow: explode > 0.02 ? 'visible' : 'hidden',
        transformStyle: 'preserve-3d',
        color: theme.text,
        fontFamily: '"Microsoft YaHei UI", "Segoe UI", system-ui, sans-serif',
        userSelect: 'none',
      }}
    >
      {/* ── 48px 原生无边框标题栏（精准对齐 example1.png） ── */}
      <div
        style={{
          height: titleH,
          padding: '0 14px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          opacity: zoneReveal.titlebar,
          transform: `translate3d(0, ${(-26 * explode).toFixed(1)}px, ${(65 * explode).toFixed(1)}px)`,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
          <img src="/Sopeek.png" alt="Sopeek" style={{ width: 20, height: 20, display: 'block' }} />
          <span style={{ fontSize: 14, fontWeight: 600, color: theme.text }}>Sopeek</span>
        </div>
        <div style={{ display: 'flex', alignItems: 'center', gap: 2 }}>
          <TitleBarButton icon="setting.svg" theme={theme} />
          <TitleBarButton icon={theme.isDark ? 'title_light.svg' : 'title_dark.svg'} theme={theme} />
          <TitleBarButton icon="title_mini.svg" theme={theme} />
          <TitleBarButton icon="title_max_1.svg" theme={theme} />
          <TitleBarButton icon="title_close.svg" theme={theme} />
        </div>
      </div>

      {/* ── 主工作区 ── */}
      <div
        style={{
          position: 'relative',
          margin: `0 ${pad}px ${pad}px`,
          width: innerW,
          height: innerH,
          transformStyle: 'preserve-3d',
        }}
      >
        {/* 1. 左栏：文件选择器（顶栏 88px + 10px + 内容区 + 10px + 底栏 48px） */}
        <div
          style={{
            position: 'absolute',
            left: rectSelector.x,
            top: rectSelector.y,
            width: rectSelector.w,
            height: rectSelector.h,
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
            opacity: zoneReveal.selector,
            transform: `translate3d(${(-60 * explode).toFixed(1)}px, 0, ${(90 * explode).toFixed(1)}px)`,
          }}
        >
          {renderFocusRing('selector')}

          {/* 88px 独立顶栏卡片（精确匹配 example1.png 两行布局） */}
          <div
            style={{
              ...panelStyle,
              height: 88,
              padding: '10px 12px 8px',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'space-between',
              flexShrink: 0,
            }}
          >
            <div style={{ display: 'flex', alignItems: 'center', gap: 10 }}>
              <SvgIcon name="driver.svg" size={16} color={theme.text} opacity={0.86} />
              <div
                style={{
                  flex: 1,
                  height: 32,
                  borderRadius: 6,
                  background: theme.isDark ? 'rgba(0,0,0,0.28)' : 'rgba(255,255,255,0.78)',
                  border: `1px solid ${theme.controlBorder}`,
                  padding: '0 10px',
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  fontSize: 12.5,
                  color: theme.text,
                }}
              >
                <span>{showDrivesOnly ? 'All' : 'D:\\素材库\\Brand'}</span>
                <SvgIcon name="arrow_right.svg" size={14} color={theme.text} opacity={0.78} />
              </div>
              <SvgIcon name="star_add.svg" size={16} color={theme.text} opacity={0.84} />
            </div>

            <div
              style={{
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'space-around',
              }}
            >
              {['unto.svg', 'refresh.svg', 'star.svg', 'sift.svg', 'sort.svg', 'list.svg'].map(
                (ic) => (
                  <div
                    key={ic}
                    style={{
                      width: 28,
                      height: 24,
                      display: 'flex',
                      alignItems: 'center',
                      justifyContent: 'center',
                    }}
                  >
                    <SvgIcon name={ic} size={15} color={theme.text} opacity={0.84} />
                  </div>
                ),
              )}
            </div>
          </div>

          {/* 文件选择器内容区（严格对齐 real_new_dark/light.png：紧凑卡片流 + 右侧 5px 圆角滚动条） */}
          <div
            style={{
              ...panelStyle,
              flex: 1,
              padding: '8px 14px 8px 8px',
              position: 'relative',
              overflow: 'hidden',
            }}
          >
            <div
              style={{
                display: 'grid',
                gridTemplateColumns: 'repeat(4, 1fr)',
                gap: 6,
                alignContent: 'start',
                justifyItems: 'center',
              }}
            >
              {showDrivesOnly ? (
                <>
                  <DriveRingCard label="C:" percent={41} theme={theme} />
                  <DriveRingCard label="D:" percent={28} theme={theme} />
                </>
              ) : (
                DEMO_FILES.map((file) => (
                  <FileCard
                    key={file.id}
                    name={file.name}
                    icon={file.icon}
                    theme={theme}
                    time={time}
                    isPreviewing={file.id === activeFile.id}
                    inPool={poolIds.includes(file.id)}
                    boxSelected={boxSelectedIds.includes(file.id)}
                  />
                ))
              )}
            </div>

            {/* 复刻真机右侧 5px 半透明圆角滚动条 */}
            <div
              style={{
                position: 'absolute',
                top: 10,
                right: 4,
                width: 4,
                height: 112,
                borderRadius: 2,
                background: theme.isDark ? 'rgba(255,255,255,0.22)' : 'rgba(26,26,26,0.22)',
              }}
            />

            {boxRect && boxRect.opacity > 0.01 && (
              <div
                style={{
                  position: 'absolute',
                  left: `${boxRect.x}%`,
                  top: `${boxRect.y}%`,
                  width: `${boxRect.w}%`,
                  height: `${boxRect.h}%`,
                  background: 'rgba(58, 157, 203, 0.16)',
                  border: '1.5px solid rgba(58, 157, 203, 0.9)',
                  borderRadius: 4,
                  opacity: boxRect.opacity,
                  pointerEvents: 'none',
                }}
              />
            )}
          </div>

          {/* 48px 独立底栏（精确匹配 example1.png：N 个条目 | 生成缩略图 | clean） */}
          <div
            style={{
              ...panelStyle,
              height: 48,
              padding: '0 10px',
              display: 'flex',
              alignItems: 'center',
              gap: 10,
              flexShrink: 0,
            }}
          >
            <span style={{ fontSize: 11, color: theme.textSecondary, whiteSpace: 'nowrap' }}>
              {showDrivesOnly ? '2 个条目' : `${DEMO_FILES.length} 个条目`}
            </span>
            <div
              style={{
                flex: 1,
                height: 30,
                borderRadius: 6,
                background: theme.accent,
                color: '#ffffff',
                fontSize: 12.5,
                fontWeight: 500,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              生成缩略图
            </div>
            <div
              style={{
                width: 30,
                height: 30,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <SvgIcon name="clean.svg" size={15} color={theme.text} opacity={0.82} />
            </div>
          </div>
        </div>

        {/* 2. 右上：统一预览器 */}
        <div
          style={{
            ...panelStyle,
            position: 'absolute',
            left: rectPreview.x,
            top: rectPreview.y,
            width: rectPreview.w,
            height: rectPreview.h,
            overflow: 'hidden',
            opacity: zoneReveal.preview,
            transform: `translate3d(${(52 * explode).toFixed(1)}px, ${(-32 * explode).toFixed(
              1,
            )}px, ${(145 * explode).toFixed(1)}px)`,
          }}
        >
          {renderFocusRing('preview')}
          <PreviewCanvas
            kind={activeFile.previewKind}
            theme={theme}
            localTime={previewLocalTime}
            compactToolbar={b > 0.5}
          />
        </div>

        {/* 3. 文件储存池（内容区 + 10px + 48px 独立底栏，与左栏底栏严格齐平！） */}
        <div
          style={{
            position: 'absolute',
            left: rectPool.x,
            top: rectPool.y,
            width: rectPool.w,
            height: rectPool.h,
            display: 'flex',
            flexDirection: 'column',
            gap: 10,
            opacity: zoneReveal.pool,
            transform: `translate3d(${(-8 * explode).toFixed(1)}px, ${(42 * explode).toFixed(
              1,
            )}px, ${(55 * explode).toFixed(1)}px)`,
          }}
        >
          {renderFocusRing('pool')}
          <div
            style={{
              ...panelStyle,
              flex: 1,
              padding: 8,
              overflow: 'hidden',
              display: 'flex',
              alignItems: poolFiles.length === 0 ? 'center' : 'flex-start',
              justifyContent: poolFiles.length === 0 ? 'center' : 'flex-start',
            }}
          >
            {poolFiles.length === 0 ? (
              <span style={{ fontSize: 12, color: theme.textHint }}>右键选择区卡片以添加文件</span>
            ) : (
              /* 平滑交叉淡入淡出：消除 b=0.5 处的网格↔横条列表硬切抽搐！ */
              <div style={{ position: 'relative', width: '100%', height: '100%' }}>
                {/* New 模式：紧凑网格小卡 */}
                {b < 0.72 && (
                  <div
                    style={{
                      position: 'absolute',
                      inset: 0,
                      display: 'flex',
                      flexWrap: 'wrap',
                      gap: 5,
                      alignContent: 'flex-start',
                      opacity: clamp(1 - (b - 0.28) / 0.42),
                    }}
                  >
                    {poolFiles.map((f) => (
                      <FileCard
                        key={f.id}
                        name={f.name}
                        icon={f.icon}
                        theme={theme}
                        time={time}
                        compact
                        isPreviewing={f.id === activeFile.id}
                      />
                    ))}
                  </div>
                )}

                {/* Classic 模式：全宽横条列表卡片（1:1 复刻真机 real_classic_dark.png） */}
                {b > 0.28 && (
                  <div
                    style={{
                      position: 'absolute',
                      inset: 0,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 7,
                      width: '100%',
                      opacity: clamp((b - 0.28) / 0.42),
                    }}
                  >
                    {poolFiles.slice(0, 7).map((f) => {
                      const isPrev = f.id === activeFile.id;
                      return (
                        <div
                          key={f.id}
                          style={{
                            height: 54,
                            borderRadius: 7,
                            padding: '0 12px',
                            background: isPrev ? theme.selectedBg : theme.cardFill,
                            border: `1px solid ${isPrev ? theme.accent : theme.cardBorder}`,
                            display: 'flex',
                            alignItems: 'center',
                            gap: 12,
                          }}
                        >
                          <SvgIcon name={f.icon} size={30} />
                          <div style={{ flex: 1, minWidth: 0, display: 'flex', flexDirection: 'column', gap: 2 }}>
                            <span
                              style={{
                                fontSize: 12.5,
                                fontWeight: 600,
                                color: theme.text,
                                whiteSpace: 'nowrap',
                                overflow: 'hidden',
                                textOverflow: 'ellipsis',
                              }}
                            >
                              {f.name}
                            </span>
                            <span style={{ fontSize: 10.5, color: theme.textSecondary }}>
                              {f.sizeText}
                            </span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                )}
              </div>
            )}
          </div>

          {/* 48px 独立底栏（精确匹配真机：New 模式含 rename.svg，Classic 模式不含 rename.svg！） */}
          <div
            style={{
              ...panelStyle,
              height: 48,
              padding: '0 10px',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'space-between',
              gap: 6,
              flexShrink: 0,
            }}
          >
            <div style={{ display: 'flex', flexDirection: 'column', lineHeight: 1.2 }}>
              <span style={{ fontSize: 12, fontWeight: 600, color: theme.text }}>
                {poolFiles.length}个条目
              </span>
              <span style={{ fontSize: 9.5, color: theme.textSecondary }}>{totalPoolSizeStr}</span>
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 7 }}>
              {poolFiles.length > 0 && b <= 0.5 && (
                <SvgIcon name="rename.svg" size={15} color={theme.text} opacity={0.82} />
              )}
              <SvgIcon name="trash.svg" size={15} color={theme.text} opacity={0.82} />
              <div
                style={{
                  height: 30,
                  padding: '0 10px',
                  borderRadius: 6,
                  background: theme.subtleFill,
                  border: `1px solid ${theme.controlBorder}`,
                  fontSize: 11.5,
                  color: theme.text,
                  display: 'flex',
                  alignItems: 'center',
                  whiteSpace: 'nowrap',
                }}
              >
                导入/导出数据
              </div>
              <div
                style={{
                  height: 30,
                  padding: '0 12px',
                  borderRadius: 6,
                  background: theme.accent,
                  color: '#ffffff',
                  fontSize: 11.5,
                  fontWeight: 600,
                  display: 'flex',
                  alignItems: 'center',
                  whiteSpace: 'nowrap',
                }}
              >
                导出文件
              </div>
            </div>
          </div>
        </div>

        {/* 4. 右下：文件信息面板（严格对齐 example1.png：无分割框纯文本流，底行左右分布 ▸ 详细信息 / ▸ 哈希值） */}
        <div
          style={{
            ...panelStyle,
            position: 'absolute',
            left: rectInfo.x,
            top: rectInfo.y,
            width: rectInfo.w,
            height: rectInfo.h,
            padding: '14px 18px 10px',
            display: 'flex',
            flexDirection: 'column',
            justifyContent: 'space-between',
            overflow: 'hidden',
            opacity: zoneReveal.info,
            transform: `translate3d(${(60 * explode).toFixed(1)}px, ${(42 * explode).toFixed(
              1,
            )}px, ${(105 * explode).toFixed(1)}px)`,
          }}
        >
          {renderFocusRing('info')}
          <div>
            <div
              style={{
                fontSize: 20,
                fontWeight: 700,
                color: theme.text,
                whiteSpace: 'nowrap',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
              }}
            >
              {activeFile.name}
            </div>
            <div
              style={{
                fontSize: 11.5,
                color: theme.textSecondary,
                marginTop: 2,
                marginBottom: 10,
                whiteSpace: 'nowrap',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
              }}
            >
              {activeFile.path}
            </div>

            {!infoExpanded ? (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 5, fontSize: 12.5 }}>
                {[
                  ['类别', activeFile.typeLabel],
                  ['大小', activeFile.sizeText],
                  ['修改时间', activeFile.modified],
                  ['创建时间', activeFile.created],
                  ...(activeFile.dimensions ? [['尺寸', activeFile.dimensions]] : []),
                ].map(([k, v]) => (
                  <div key={k} style={{ display: 'flex', gap: 16 }}>
                    <span style={{ width: 58, color: theme.textSecondary, flexShrink: 0 }}>{k}</span>
                    <span
                      style={{
                        color: theme.text,
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {v}
                    </span>
                  </div>
                ))}
              </div>
            ) : (
              <div style={{ display: 'flex', flexDirection: 'column', gap: 6, fontSize: 11.5 }}>
                {activeFile.details.slice(0, 2).map((d) => (
                  <div key={d.label} style={{ display: 'flex', gap: 12 }}>
                    <span style={{ width: 64, color: theme.textSecondary, flexShrink: 0 }}>{d.label}</span>
                    <span style={{ color: theme.text }}>{d.value}</span>
                  </div>
                ))}
                <div style={{ marginTop: 6, display: 'flex', flexDirection: 'column', gap: 4 }}>
                  <div style={{ display: 'flex', justifyContent: 'space-between', fontSize: 11 }}>
                    <span style={{ color: theme.accentText, fontWeight: 600 }}>
                      流式三哈希 (MD5 / SHA1 / SHA256)
                    </span>
                    <span style={{ fontFamily: 'Consolas, monospace', color: theme.text }}>
                      {Math.round(clamp(hashProgress) * 100)}%
                    </span>
                  </div>
                  <div style={{ height: 4, borderRadius: 2, background: theme.trackFill, overflow: 'hidden' }}>
                    <div
                      style={{
                        width: `${clamp(hashProgress) * 100}%`,
                        height: '100%',
                        background: theme.accent,
                      }}
                    />
                  </div>
                  {hashProgress > 0.85 && (
                    <div
                      style={{
                        fontFamily: '"Cascadia Mono", Consolas, monospace',
                        fontSize: 10,
                        color: theme.textSecondary,
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      SHA256: {activeFile.hashes.sha256.slice(0, 34)}…
                    </div>
                  )}
                </div>
              </div>
            )}
          </div>

          {/* 严格对齐 example1.png 底部：无分割线，左下 ▸ 详细信息，右下 ▸ 哈希值 */}
          <div
            style={{
              display: 'flex',
              justifyContent: 'space-between',
              fontSize: 11,
              color: theme.textHint,
              paddingTop: 4,
            }}
          >
            <span>{infoExpanded ? '▾ 详细信息' : '▸ 详细信息'}</span>
            <span style={{ color: infoExpanded ? theme.accentText : theme.textHint }}>
              {infoExpanded ? '▾ 哈希值' : '▸ 哈希值'}
            </span>
          </div>
        </div>

        {/* 5. 经典三栏布局独有：右列底部 48px 统一操作底栏（严格还原 assets/example3.png！） */}
        {b > 0.05 && (
          <div
            style={{
              ...panelStyle,
              position: 'absolute',
              left: classicRightX,
              top: innerH - classicActionH,
              width: classicRightW,
              height: classicActionH,
              padding: '0 8px',
              display: 'flex',
              alignItems: 'center',
              gap: 6,
              opacity: clamp((b - 0.15) / 0.65),
              transform: `translateY(${lerp(18, 0, b)}px)`,
            }}
          >
            <div
              style={{
                width: 30,
                height: 30,
                borderRadius: 6,
                background: theme.subtleFill,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <SvgIcon name="share.svg" size={14} color={theme.text} opacity={0.8} />
            </div>
            <div
              style={{
                flex: 1,
                height: 30,
                borderRadius: 6,
                background: theme.subtleFill,
                border: `1px solid ${theme.controlBorder}`,
                fontSize: 11,
                fontWeight: 500,
                color: theme.text,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                whiteSpace: 'nowrap',
              }}
            >
              使用系统默认方式打开
            </div>
            <div
              style={{
                flex: 1,
                height: 30,
                borderRadius: 6,
                background: theme.subtleFill,
                border: `1px solid ${theme.controlBorder}`,
                fontSize: 11,
                fontWeight: 500,
                color: theme.text,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
                whiteSpace: 'nowrap',
              }}
            >
              定位到所在目录
            </div>
            <div
              style={{
                width: 30,
                height: 30,
                borderRadius: 6,
                background: theme.subtleFill,
                display: 'flex',
                alignItems: 'center',
                justifyContent: 'center',
              }}
            >
              <SvgIcon name="close.svg" size={13} color={theme.text} opacity={0.8} />
            </div>
          </div>
        )}
      </div>

      {/* 整窗镜面扫光 */}
      {glassSheen > -0.4 && glassSheen < 1.5 && (
        <div
          style={{
            position: 'absolute',
            inset: 0,
            pointerEvents: 'none',
            background: `linear-gradient(118deg, transparent ${((glassSheen - 0.14) * 100).toFixed(
              1,
            )}%, rgba(255,255,255,${theme.isDark ? 0.1 : 0.32}) ${(glassSheen * 100).toFixed(
              1,
            )}%, transparent ${((glassSheen + 0.14) * 100).toFixed(1)}%)`,
            borderRadius: 10,
          }}
        />
      )}
    </div>
  );
};
