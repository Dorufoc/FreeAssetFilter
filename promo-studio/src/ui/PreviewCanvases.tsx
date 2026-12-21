import React, { useEffect, useRef } from 'react';
import { SopeekTheme } from './tokens';
import { PreviewKind } from './demoData';
import { SvgIcon } from './SvgIcon';
import { FluidAudioCanvas, StyledPlayerBarReplica } from './FluidAudioCanvas';
import { breathe, clamp, easeInOutCubic, lerp } from '../engine/motion';

/**
 * 真实用户示例视频播放器（使用 D:\DFTP\...\01_初华与灯.mov 转码的高清 MP4）
 * - 支持实时播放与时间轴精确同步（video.currentTime 确定性对齐，杜绝黑帧与卡顿）
 * - 底部叠加 1:1 源码复刻的 StyledPlayerBar 控制栏
 */
const RealVideoPlayerView: React.FC<{
  theme: SopeekTheme;
  localTime: number;
}> = ({ theme, localTime }) => {
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const lastSyncRef = useRef<{ local: number; perf: number }>({ local: -1, perf: 0 });
  const clipDur = 1.28;
  // 平滑循环映射到 [0, 1.26s]，避免 1.30s 尾帧黑屏
  const targetSec = ((localTime % clipDur) + clipDur) % clipDur;

  useEffect(() => {
    const v = videoRef.current;
    if (!v || v.readyState < 1) return;

    const now = performance.now();
    const prev = lastSyncRef.current;
    const dtLocal = localTime - prev.local;
    const dtReal = (now - prev.perf) / 1000;
    lastSyncRef.current = { local: localTime, perf: now };

    const isLiveAdvancing =
      prev.local >= 0 && dtLocal > 0.002 && dtLocal < 0.12 && dtReal > 0.002 && dtReal < 0.18;

    if (isLiveAdvancing) {
      // 实时播放态：使用原生硬件解码流畅播，仅在偏差 >0.22s 或循环回绕时无感纠偏
      if (v.paused) {
        void v.play().catch(() => {});
      }
      const drift = Math.abs(v.currentTime - targetSec);
      const wrappedDrift = Math.min(drift, Math.abs(clipDur - drift));
      if (wrappedDrift > 0.22) {
        try {
          v.currentTime = Math.min(clipDur - 0.02, targetSec);
        } catch {
          // 忽略初期未就绪
        }
      }
    } else {
      // 暂停 / 拖动 / 确定性导出态：精准定位到目标帧
      if (!v.paused) v.pause();
      if (Math.abs(v.currentTime - targetSec) > 0.02) {
        try {
          v.currentTime = Math.min(clipDur - 0.02, targetSec);
        } catch {
          // 忽略初期未就绪
        }
      }
    }
  }, [localTime, targetSec]);

  const progress = clamp(targetSec / clipDur, 0, 1);

  return (
    <div
      style={{
        flex: 1,
        margin: '0 12px 12px',
        borderRadius: 8,
        position: 'relative',
        overflow: 'hidden',
        background: '#05080d',
        border: `1px solid ${theme.divider}`,
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'flex-end',
      }}
    >
      {/* 真实用户视频 01_初华与灯.mov 高清渲染层（poster 兜底防首帧闪烁） */}
      <video
        ref={videoRef}
        src="/media/mygo_sample.mp4"
        poster="/media/mygo_poster.jpg"
        muted
        loop
        playsInline
        preload="auto"
        onLoadedData={(e) => {
          const v = e.currentTarget;
          try {
            v.currentTime = Math.min(clipDur - 0.02, targetSec);
          } catch {
            // ignore
          }
        }}
        style={{
          position: 'absolute',
          inset: 0,
          width: '100%',
          height: '100%',
          objectFit: 'cover',
        }}
      />

      {/* 底部轻微暗部渐变确保控制栏清晰锐利 */}
      <div
        style={{
          position: 'absolute',
          left: 0,
          right: 0,
          bottom: 0,
          height: 92,
          background: 'linear-gradient(180deg, transparent 0%, rgba(0,0,0,0.48) 100%)',
          pointerEvents: 'none',
        }}
      />

      {/* 1:1 源码复刻 StyledPlayerBar */}
      <div style={{ position: 'relative', zIndex: 4, padding: '0 10px 10px' }}>
        <StyledPlayerBarReplica
          theme={theme}
          progress={progress}
          currentText={`00:0${Math.floor(targetSec)}`}
          totalText="00:01"
        />
      </div>
    </div>
  );
};

interface PreviewCanvasProps {
  kind: PreviewKind;
  theme: SopeekTheme;
  /** 局部时间（秒，用于控制每个预览器内部的动态演示） */
  localTime: number;
  /** 统一工具栏（New 布局下预览器顶部透明工具栏） */
  showToolbar?: boolean;
  /** Classic 布局下底部已有统一操作栏，顶部工具栏保持更精简 */
  compactToolbar?: boolean;
}

const ToolbarIconBtn: React.FC<{ icon: string; theme: SopeekTheme; active?: boolean }> = ({
  icon,
  theme,
  active,
}) => (
  <div
    style={{
      width: 28,
      height: 28,
      borderRadius: 6,
      display: 'flex',
      alignItems: 'center',
      justifyContent: 'center',
      background: active ? 'rgba(58,157,203,0.22)' : 'transparent',
      border: active ? '1px solid rgba(58,157,203,0.55)' : '1px solid transparent',
    }}
  >
    <SvgIcon name={icon} size={14} color={active ? theme.accent : theme.text} opacity={0.86} />
  </div>
);

export const PreviewCanvas: React.FC<PreviewCanvasProps> = ({
  kind,
  theme,
  localTime,
  showToolbar = true,
  compactToolbar = false,
}) => {
  const iconColor = theme.text;

  const renderToolbar = () => {
    if (!showToolbar) return null;
    let centerIcons: string[] = [];
    let infoChip: string | null = null;
    let leftIcon: string | null = compactToolbar ? null : 'locate.svg';

    // 严格复刻 assets/example1.png 与 image_previewer_layout.py 的真实顶栏图标序列
    if (kind === 'logo-image' || kind === 'photo-image') {
      centerIcons = compactToolbar
        ? ['horizontalflip.svg', 'verticalflip.svg', 'rotate.svg', 'colorpicker.svg', 'zoom.svg']
        : [
            'horizontalflip.svg',
            'verticalflip.svg',
            'rotate.svg',
            'colorpicker.svg',
            'zoom.svg',
            'share.svg',
            'open_with.svg',
          ];
      infoChip = kind === 'photo-image' ? `${Math.round(lerp(100, 185, easeInOutCubic(clamp(localTime / 1.8))))}%` : null;
    } else if (kind === 'code') {
      centerIcons = ['search.svg', 'font.svg', 'card.svg'];
      infoChip = 'Rust · UTF-8';
    } else if (kind === 'pdf') {
      leftIcon = 'index.svg';
      centerIcons = ['arrow_left.svg', 'arrow_right.svg', 'zoom.svg'];
      infoChip = '3 / 24';
    } else if (kind === 'office') {
      centerIcons = ['open_with.svg', 'refresh.svg'];
      infoChip = 'Office 原生渲染';
    } else if (kind === 'archive') {
      centerIcons = ['search.svg', 'download.svg'];
      infoChip = '1,248 项 · 7z';
    } else if (kind === 'font') {
      centerIcons = ['font.svg'];
      const wght = Math.round(lerp(300, 800, breathe(localTime, 0.45)));
      infoChip = `wght ${wght} · 48px`;
    } else if (kind === 'video' || kind === 'audio') {
      leftIcon = compactToolbar ? null : 'locate.svg';
      infoChip = kind === 'video' ? 'libmpv · 1080p 30fps' : 'FLAC · 96kHz / 24-bit';
    }

    return (
      <div
        style={{
          height: 44,
          padding: '0 12px',
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'space-between',
          flexShrink: 0,
          position: 'relative',
          zIndex: 5,
        }}
      >
        <div style={{ display: 'flex', alignItems: 'center', gap: 6, minWidth: 64 }}>
          {leftIcon && <ToolbarIconBtn icon={leftIcon} theme={theme} active={kind === 'pdf'} />}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 4 }}>
          {centerIcons.slice(0, 3).map((ic) => (
            <ToolbarIconBtn
              key={ic}
              icon={ic}
              theme={theme}
              active={kind === 'photo-image' && ic === 'colorpicker.svg' && localTime > 0.7}
            />
          ))}
          {infoChip && (
            <span
              style={{
                fontSize: 11,
                fontWeight: 500,
                color: theme.textSecondary,
                padding: '3px 8px',
                borderRadius: 6,
                background: theme.subtleFill,
                fontFamily: '"Cascadia Mono", "Consolas", monospace',
                margin: '0 4px',
              }}
            >
              {infoChip}
            </span>
          )}
          {centerIcons.slice(3).map((ic) => (
            <ToolbarIconBtn
              key={ic}
              icon={ic}
              theme={theme}
              active={kind === 'photo-image' && ic === 'colorpicker.svg' && localTime > 0.7}
            />
          ))}
        </div>

        <div style={{ display: 'flex', alignItems: 'center', gap: 4, minWidth: 64, justifyContent: 'flex-end' }}>
          <ToolbarIconBtn icon="maxsize.svg" theme={theme} />
          <ToolbarIconBtn icon="close.svg" theme={theme} />
        </div>
      </div>
    );
  };

  const renderBody = () => {
    switch (kind) {
      case 'logo-image': {
        const pulse = 1 + 0.03 * Math.sin(localTime * 1.8);
        return (
          <div
            style={{
              flex: 1,
              position: 'relative',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
              overflow: 'hidden',
            }}
          >
            {/* 柔和背景光圈 */}
            <div
              style={{
                position: 'absolute',
                width: 240,
                height: 240,
                borderRadius: '50%',
                background:
                  'radial-gradient(circle, rgba(58,157,203,0.22) 0%, rgba(58,157,203,0.04) 55%, transparent 72%)',
                filter: 'blur(18px)',
                transform: `scale(${pulse})`,
              }}
            />
            <img
              src="/Sopeek.png"
              alt="Sopeek"
              style={{
                width: 196,
                height: 196,
                objectFit: 'contain',
                position: 'relative',
                filter: 'drop-shadow(0 18px 34px rgba(0,0,0,0.38))',
                transform: `scale(${pulse})`,
              }}
            />
          </div>
        );
      }

      case 'photo-image': {
        const zoom = lerp(1.0, 1.32, easeInOutCubic(clamp(localTime / 1.8)));
        const pickerIn = easeInOutCubic(clamp((localTime - 0.55) / 0.5));
        const px = lerp(42, 62, easeInOutCubic(clamp((localTime - 0.7) / 1.4)));
        const py = lerp(52, 38, easeInOutCubic(clamp((localTime - 0.7) / 1.4)));
        return (
          <div
            style={{
              flex: 1,
              margin: '0 12px 12px',
              borderRadius: 8,
              position: 'relative',
              overflow: 'hidden',
              background: '#08131d',
              border: `1px solid ${theme.divider}`,
            }}
          >
            {/* 矢量生成极光冰川摄影作品（任何放大倍数都 100% 锐利） */}
            <svg
              viewBox="0 0 800 450"
              style={{
                width: '100%',
                height: '100%',
                objectFit: 'cover',
                transform: `scale(${zoom})`,
                transformOrigin: '60% 42%',
              }}
            >
              <defs>
                <linearGradient id="sky" x1="0" y1="0" x2="0" y2="1">
                  <stop offset="0%" stopColor="#06111f" />
                  <stop offset="45%" stopColor="#0d2a45" />
                  <stop offset="100%" stopColor="#123d58" />
                </linearGradient>
                <radialGradient id="aurora1" cx="58%" cy="34%" r="48%">
                  <stop offset="0%" stopColor="#4de8d8" stopOpacity="0.85" />
                  <stop offset="45%" stopColor="#3A9DCB" stopOpacity="0.45" />
                  <stop offset="100%" stopColor="#3A9DCB" stopOpacity="0" />
                </radialGradient>
                <radialGradient id="aurora2" cx="32%" cy="28%" r="42%">
                  <stop offset="0%" stopColor="#7c6cf6" stopOpacity="0.58" />
                  <stop offset="100%" stopColor="#7c6cf6" stopOpacity="0" />
                </radialGradient>
              </defs>
              <rect width="800" height="450" fill="url(#sky)" />
              <ellipse cx="470" cy="145" rx="340" ry="125" fill="url(#aurora1)" />
              <ellipse cx="260" cy="125" rx="280" ry="105" fill="url(#aurora2)" />
              <path
                d="M0 320 L130 225 L235 280 L385 170 L515 268 L645 190 L800 285 L800 450 L0 450 Z"
                fill="#0b1f30"
              />
              <path
                d="M385 170 L452 246 L396 238 L352 256 Z"
                fill="#67c7eb"
                opacity="0.34"
              />
              <path
                d="M0 355 Q200 328 400 350 T800 342 L800 450 L0 450 Z"
                fill="#071522"
              />
              <path
                d="M150 390 Q420 368 680 392"
                stroke="#4de8d8"
                strokeWidth="2.5"
                strokeOpacity="0.45"
                fill="none"
              />
            </svg>

            {/* 实时取色器放大镜（复刻 image_previewer 取色器） */}
            {pickerIn > 0.01 && (
              <div
                style={{
                  position: 'absolute',
                  left: `${px}%`,
                  top: `${py}%`,
                  transform: `translate(-50%, -50%) scale(${lerp(0.6, 1, pickerIn)})`,
                  opacity: pickerIn,
                  display: 'flex',
                  alignItems: 'center',
                  gap: 8,
                }}
              >
                <div
                  style={{
                    width: 44,
                    height: 44,
                    borderRadius: '50%',
                    border: '2.5px solid #ffffff',
                    boxShadow: '0 0 0 2px #3A9DCB, 0 8px 20px rgba(0,0,0,0.5)',
                    background:
                      'radial-gradient(circle, #46d5de 0%, #3A9DCB 60%, #174c6b 100%)',
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                  }}
                >
                  <div style={{ width: 6, height: 6, border: '1.5px solid #fff', borderRadius: 1 }} />
                </div>
                <div
                  style={{
                    padding: '4px 9px',
                    borderRadius: 6,
                    background: 'rgba(14,22,28,0.88)',
                    border: '1px solid rgba(58,157,203,0.65)',
                    color: '#ffffff',
                    fontSize: 11,
                    fontFamily: '"Cascadia Mono", Consolas, monospace',
                    boxShadow: '0 6px 16px rgba(0,0,0,0.45)',
                    display: 'flex',
                    alignItems: 'center',
                    gap: 6,
                  }}
                >
                  <span
                    style={{
                      width: 10,
                      height: 10,
                      borderRadius: 3,
                      background: '#3A9DCB',
                      display: 'inline-block',
                    }}
                  />
                  #3A9DCB
                </div>
              </div>
            )}
          </div>
        );
      }

      case 'video': {
        return <RealVideoPlayerView theme={theme} localTime={localTime} />;
      }

      case 'audio': {
        return (
          <div
            style={{
              flex: 1,
              margin: '0 12px 12px',
              borderRadius: 8,
              overflow: 'hidden',
              border: `1px solid ${theme.divider}`,
            }}
          >
            <FluidAudioCanvas theme={theme} time={localTime} />
          </div>
        );
      }

      case 'code': {
        const lines: Array<{ ln: number; tokens: Array<{ t: string; c: string }> }> = [
          { ln: 1, tokens: [{ t: '// spk_core — Rust Native Accelerator (20 C-ABI Exports)', c: '#6a9955' }] },
          { ln: 2, tokens: [{ t: '#[no_mangle]', c: '#dcdcaa' }] },
          {
            ln: 3,
            tokens: [
              { t: 'pub extern ', c: '#569cd6' },
              { t: '"C" ', c: '#ce9178' },
              { t: 'fn ', c: '#569cd6' },
              { t: 'spk_scan_directory', c: '#dcdcaa' },
              { t: '(path: *const c_char) -> *mut c_char {', c: theme.isDark ? '#d4d4d4' : '#334155' },
            ],
          },
          {
            ln: 4,
            tokens: [
              { t: '    let ', c: '#569cd6' },
              { t: 'entries = ReadDirStream::new(path).par_iter()', c: '#9cdcfe' },
            ],
          },
          {
            ln: 5,
            tokens: [
              { t: '        .with_windows_attrs(', c: theme.isDark ? '#d4d4d4' : '#334155' },
              { t: 'FILE_ATTRIBUTE_HIDDEN', c: '#4ec9b0' },
              { t: ')', c: theme.isDark ? '#d4d4d4' : '#334155' },
            ],
          },
          {
            ln: 6,
            tokens: [
              { t: '        .collect::<Vec<FileEntry>>(); ', c: '#4ec9b0' },
              { t: '// 10k items in 50.5ms (2.65×)', c: '#6a9955' },
            ],
          },
          {
            ln: 7,
            tokens: [
              { t: '    into_c_json(entries)', c: '#dcdcaa' },
            ],
          },
          { ln: 8, tokens: [{ t: '}', c: theme.isDark ? '#d4d4d4' : '#334155' }] },
        ];
        const revealed = Math.floor(clamp(localTime * 10, 3, lines.length));
        return (
          <div
            style={{
              flex: 1,
              margin: '0 12px 12px',
              borderRadius: 8,
              background: theme.isDark ? 'rgba(13,17,22,0.84)' : 'rgba(255,255,255,0.88)',
              border: `1px solid ${theme.divider}`,
              padding: '14px 16px',
              fontFamily: '"Cascadia Mono", "Consolas", monospace',
              fontSize: 12.5,
              lineHeight: 1.75,
              overflow: 'hidden',
            }}
          >
            {lines.slice(0, revealed).map((row) => (
              <div key={row.ln} style={{ display: 'flex', gap: 16 }}>
                <span style={{ color: theme.textHint, width: 20, textAlign: 'right', userSelect: 'none' }}>
                  {row.ln}
                </span>
                <span>
                  {row.tokens.map((tk, idx) => (
                    <span key={idx} style={{ color: tk.c }}>
                      {tk.t}
                    </span>
                  ))}
                </span>
              </div>
            ))}
          </div>
        );
      }

      case 'pdf':
      case 'office': {
        const isOffice = kind === 'office';
        return (
          <div
            style={{
              flex: 1,
              margin: '0 12px 12px',
              display: 'flex',
              gap: 10,
              overflow: 'hidden',
            }}
          >
            {/* PDF 缩略图索引抽屉 */}
            {!isOffice && (
              <div
                style={{
                  width: 82,
                  borderRadius: 8,
                  background: theme.panelFill,
                  border: `1px solid ${theme.divider}`,
                  padding: 8,
                  display: 'flex',
                  flexDirection: 'column',
                  gap: 8,
                }}
              >
                {[1, 2, 3].map((pg) => (
                  <div
                    key={pg}
                    style={{
                      height: 62,
                      borderRadius: 5,
                      background: '#ffffff',
                      border: pg === 2 ? `2px solid ${theme.accent}` : '1px solid rgba(0,0,0,0.12)',
                      padding: 6,
                      display: 'flex',
                      flexDirection: 'column',
                      gap: 4,
                    }}
                  >
                    <div style={{ height: 6, width: '70%', borderRadius: 2, background: pg === 2 ? '#3A9DCB' : '#cbd5e1' }} />
                    <div style={{ height: 4, width: '90%', borderRadius: 2, background: '#e2e8f0' }} />
                    <div style={{ height: 4, width: '80%', borderRadius: 2, background: '#e2e8f0' }} />
                  </div>
                ))}
              </div>
            )}
            {/* 文档主页面 */}
            <div
              style={{
                flex: 1,
                borderRadius: 8,
                background: '#fbfdff',
                color: '#1e293b',
                padding: '18px 24px',
                border: `1px solid ${theme.divider}`,
                boxShadow: '0 12px 26px rgba(0,0,0,0.22)',
                display: 'flex',
                flexDirection: 'column',
                gap: 10,
              }}
            >
              <div style={{ display: 'flex', alignItems: 'center', justifyContent: 'space-between' }}>
                <span style={{ fontSize: 15, fontWeight: 700, color: '#0f172a' }}>
                  {isOffice ? 'Sopeek v2.0 季度产品汇报' : 'Sopeek 原生渲染架构白皮书'}
                </span>
                <span
                  style={{
                    fontSize: 10,
                    fontWeight: 600,
                    padding: '2px 7px',
                    borderRadius: 4,
                    background: isOffice ? '#dbeafe' : '#fee2e2',
                    color: isOffice ? '#1d4ed8' : '#b91c1c',
                  }}
                >
                  {isOffice ? 'IPreviewHandler Native' : 'PDF 矢量渲染'}
                </span>
              </div>
              <div style={{ height: 2, background: 'linear-gradient(90deg, #3A9DCB, transparent)' }} />
              <div style={{ fontSize: 11.5, color: '#475569', lineHeight: 1.65 }}>
                通过 Windows Shell 原生 COM 宿主与专用 STA 隔离线程，文档首帧平滑呈现，全程不阻塞主界面交互与动效帧率。
              </div>
              <div style={{ display: 'grid', gridTemplateColumns: '1fr 1fr 1fr', gap: 10, marginTop: 4 }}>
                {[
                  { k: '支持格式', v: '100+' },
                  { k: '扫描提速', v: '2.65×' },
                  { k: '线程预算', v: '≤ 32' },
                ].map((m) => (
                  <div
                    key={m.k}
                    style={{
                      padding: '8px 10px',
                      borderRadius: 6,
                      background: '#f1f5f9',
                      border: '1px solid #e2e8f0',
                    }}
                  >
                    <div style={{ fontSize: 10, color: '#64748b' }}>{m.k}</div>
                    <div style={{ fontSize: 16, fontWeight: 700, color: '#0284c7' }}>{m.v}</div>
                  </div>
                ))}
              </div>
            </div>
          </div>
        );
      }

      case 'archive': {
        const rows = [
          { name: 'src/spk_core/lib.rs', size: '42.6 KB', ratio: '74%', icon: '文档 – 3.svg' },
          { name: 'assets/Sopeek_Hero_4K.png', size: '8.4 MB', ratio: '18%', icon: '图像 – 3.svg' },
          { name: 'media/Intro_Master.mp4', size: '124.2 MB', ratio: '9%', icon: '视频 – 3.svg' },
          { name: 'fonts/MiSans_Variable.ttf', size: '8.9 MB', ratio: '52%', icon: '字体 – 3.svg' },
          { name: 'docs/ReleaseNotes_v2.pdf', size: '4.1 MB', ratio: '36%', icon: 'PDF – 3.svg' },
        ];
        return (
          <div
            style={{
              flex: 1,
              margin: '0 12px 12px',
              borderRadius: 8,
              background: theme.cardFill,
              border: `1px solid ${theme.divider}`,
              padding: 12,
              display: 'flex',
              flexDirection: 'column',
              gap: 6,
            }}
          >
            <div
              style={{
                display: 'flex',
                justifyContent: 'space-between',
                fontSize: 11,
                color: theme.textSecondary,
                padding: '0 8px 6px',
                borderBottom: `1px solid ${theme.divider}`,
              }}
            >
              <span>免解压即时浏览 · spk_parse_7z_list (Rust)</span>
              <span>压缩率</span>
            </div>
            {rows.map((r, i) => (
              <div
                key={r.name}
                style={{
                  display: 'flex',
                  alignItems: 'center',
                  justifyContent: 'space-between',
                  padding: '6px 8px',
                  borderRadius: 6,
                  background: i === 1 ? theme.selectedBg : 'transparent',
                  fontSize: 12,
                  color: theme.text,
                }}
              >
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <SvgIcon name={r.icon} size={16} />
                  <span>{r.name}</span>
                </div>
                <div style={{ display: 'flex', gap: 16, color: theme.textSecondary, fontFamily: 'Consolas, monospace', fontSize: 11 }}>
                  <span>{r.size}</span>
                  <span style={{ color: theme.accent }}>{r.ratio}</span>
                </div>
              </div>
            ))}
          </div>
        );
      }

      case 'font': {
        const wght = Math.round(lerp(260, 820, breathe(localTime, 0.45)));
        return (
          <div
            style={{
              flex: 1,
              margin: '0 12px 12px',
              borderRadius: 8,
              background: theme.cardFill,
              border: `1px solid ${theme.divider}`,
              padding: '20px 24px',
              display: 'flex',
              flexDirection: 'column',
              justifyContent: 'center',
              gap: 12,
            }}
          >
            <div style={{ fontSize: 11, color: theme.accent, letterSpacing: 2, fontWeight: 600 }}>
              TTF-PARSER · VARIABLE FONT AXIS (WGHT {wght})
            </div>
            <div
              style={{
                fontSize: 34,
                fontWeight: wght,
                color: theme.text,
                lineHeight: 1.25,
                letterSpacing: -0.5,
              }}
            >
              让文件浏览，如丝般顺滑
            </div>
            <div style={{ fontSize: 17, fontWeight: Math.max(300, wght - 150), color: theme.textSecondary }}>
              The quick brown fox jumps over 0123456789 · AaBbCc
            </div>
            <div style={{ display: 'flex', alignItems: 'center', gap: 10, marginTop: 4 }}>
              <span style={{ fontSize: 11, color: theme.textHint }}>字重</span>
              <div style={{ flex: 1, height: 4, borderRadius: 2, background: theme.trackFill, position: 'relative' }}>
                <div
                  style={{
                    width: `${((wght - 260) / 560) * 100}%`,
                    height: '100%',
                    borderRadius: 2,
                    background: theme.accent,
                  }}
                />
              </div>
            </div>
          </div>
        );
      }
    }
  };

  return (
    <div style={{ display: 'flex', flexDirection: 'column', width: '100%', height: '100%', color: iconColor }}>
      {renderToolbar()}
      {renderBody()}
    </div>
  );
};
