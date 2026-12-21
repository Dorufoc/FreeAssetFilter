import React from 'react';
import {
  clamp,
  easeInOutCubic,
  easeOutExpo,
  envelope,
  invLerp,
  lerp,
  spring,
} from '../engine/motion';

interface FormatElement {
  num: string;
  ext: string;
  name: string;
  group: string;
  color: string;
  featured?: boolean;
}

/**
 * 严格来源于 README.md 的 Sopeek 真实支持格式清单（72 格完整元素周期表）
 * 分类色系：图像/RAW(#3A9DCB) · 视频(#f472b6) · 音频(#a78bfa) · 文档/Office(#60a5fa)
 *           代码/文本(#34d399) · 压缩归档(#f59e0b) · 字体(#e879f9)
 */
const ELEMENTS: FormatElement[] = [
  // Row 1: 图像 & 现代图像
  { num: '01', ext: 'PNG', name: '无损图像', group: 'IMG', color: '#38bdf8' },
  { num: '02', ext: 'JPG', name: '标准照片', group: 'IMG', color: '#38bdf8' },
  { num: '03', ext: 'WEBP', name: '现代图像', group: 'IMG', color: '#38bdf8' },
  { num: '04', ext: 'AVIF', name: 'HDR 图像', group: 'IMG', color: '#2dd4bf', featured: true },
  { num: '05', ext: 'HEIC', name: '高效图像', group: 'IMG', color: '#2dd4bf', featured: true },
  { num: '06', ext: 'SVG', name: '矢量图形', group: 'IMG', color: '#38bdf8' },
  { num: '07', ext: 'GIF', name: '动图播放', group: 'IMG', color: '#38bdf8' },
  { num: '08', ext: 'TIFF', name: '印刷原图', group: 'IMG', color: '#38bdf8' },
  { num: '09', ext: 'PSD', name: 'Photoshop', group: 'PRO', color: '#3A9DCB', featured: true },
  { num: '10', ext: 'ICO', name: '系统图标', group: 'IMG', color: '#38bdf8' },
  { num: '11', ext: 'BMP', name: '位图图像', group: 'IMG', color: '#38bdf8' },
  { num: '12', ext: 'HEIF', name: '高效容器', group: 'IMG', color: '#2dd4bf' },
  // Row 2: 相机 RAW 家族
  { num: '13', ext: 'CR3', name: 'Canon RAW', group: 'RAW', color: '#3A9DCB', featured: true },
  { num: '14', ext: 'CR2', name: 'Canon EOS', group: 'RAW', color: '#3A9DCB' },
  { num: '15', ext: 'NEF', name: 'Nikon RAW', group: 'RAW', color: '#3A9DCB', featured: true },
  { num: '16', ext: 'ARW', name: 'Sony Alpha', group: 'RAW', color: '#3A9DCB', featured: true },
  { num: '17', ext: 'DNG', name: 'Digital Neg', group: 'RAW', color: '#3A9DCB' },
  { num: '18', ext: 'RAF', name: 'Fujifilm', group: 'RAW', color: '#3A9DCB' },
  { num: '19', ext: 'ORF', name: 'Olympus', group: 'RAW', color: '#3A9DCB' },
  { num: '20', ext: 'RW2', name: 'Lumix RAW', group: 'RAW', color: '#3A9DCB' },
  { num: '21', ext: 'PEF', name: 'Pentax', group: 'RAW', color: '#3A9DCB' },
  { num: '22', ext: 'SRW', name: 'Samsung', group: 'RAW', color: '#3A9DCB' },
  { num: '23', ext: 'X3F', name: 'Sigma RAW', group: 'RAW', color: '#3A9DCB' },
  { num: '24', ext: '3FR', name: 'Hasselblad', group: 'RAW', color: '#3A9DCB' },
  // Row 3: 视频容器 (libmpv)
  { num: '25', ext: 'MP4', name: 'H.264/HEVC', group: 'VID', color: '#f472b6', featured: true },
  { num: '26', ext: 'MKV', name: 'Matroska', group: 'VID', color: '#f472b6', featured: true },
  { num: '27', ext: 'MOV', name: 'QuickTime', group: 'VID', color: '#fb7185' },
  { num: '28', ext: 'WEBM', name: 'VP9/AV1', group: 'VID', color: '#f472b6' },
  { num: '29', ext: 'AVI', name: '经典视频', group: 'VID', color: '#fb7185' },
  { num: '30', ext: 'MXF', name: '广电母带', group: 'VID', color: '#f472b6', featured: true },
  { num: '31', ext: 'M2TS', name: '蓝光流', group: 'VID', color: '#fb7185' },
  { num: '32', ext: 'WMV', name: 'Win Media', group: 'VID', color: '#f472b6' },
  { num: '33', ext: 'M4V', name: 'Apple Vid', group: 'VID', color: '#fb7185' },
  { num: '34', ext: 'TS', name: '传输流', group: 'VID', color: '#f472b6' },
  { num: '35', ext: 'MPG', name: 'MPEG 视频', group: 'VID', color: '#fb7185' },
  { num: '36', ext: 'RMVB', name: 'RealMedia', group: 'VID', color: '#f472b6' },
  // Row 4: 音频 & 流体背景
  { num: '37', ext: 'FLAC', name: '无损音频', group: 'AUD', color: '#a78bfa', featured: true },
  { num: '38', ext: 'WAV', name: '无压缩 PCM', group: 'AUD', color: '#a78bfa' },
  { num: '39', ext: 'MP3', name: 'MPEG Audio', group: 'AUD', color: '#818cf8' },
  { num: '40', ext: 'OPUS', name: '现代编码', group: 'AUD', color: '#a78bfa', featured: true },
  { num: '41', ext: 'OGG', name: 'Vorbis', group: 'AUD', color: '#818cf8' },
  { num: '42', ext: 'M4A', name: 'AAC 音频', group: 'AUD', color: '#a78bfa' },
  { num: '43', ext: 'AIFF', name: '母带音频', group: 'AUD', color: '#818cf8' },
  { num: '44', ext: 'APE', name: 'Monkey', group: 'AUD', color: '#a78bfa' },
  { num: '45', ext: 'WMA', name: 'Win Audio', group: 'AUD', color: '#818cf8' },
  // 文档 & 原生 Office
  { num: '46', ext: 'PDF', name: '矢量文档', group: 'DOC', color: '#f87171', featured: true },
  { num: '47', ext: 'DOCX', name: 'Word 原生', group: 'OFF', color: '#60a5fa', featured: true },
  { num: '48', ext: 'XLSX', name: 'Excel 表格', group: 'OFF', color: '#34d399', featured: true },
  // Row 5: Office & 代码 (TextMate 50+ 语言)
  { num: '49', ext: 'PPTX', name: 'PowerPoint', group: 'OFF', color: '#fb923c', featured: true },
  { num: '50', ext: 'MD', name: 'Markdown', group: 'TXT', color: '#38bdf8' },
  { num: '51', ext: 'RS', name: 'Rust 源码', group: 'CODE', color: '#fbbf24', featured: true },
  { num: '52', ext: 'PY', name: 'Python', group: 'CODE', color: '#38bdf8' },
  { num: '53', ext: 'TS', name: 'TypeScript', group: 'CODE', color: '#60a5fa' },
  { num: '54', ext: 'CPP', name: 'C++ 源码', group: 'CODE', color: '#34d399' },
  { num: '55', ext: 'GO', name: 'Golang', group: 'CODE', color: '#2dd4bf' },
  { num: '56', ext: 'JAVA', name: 'Java 源码', group: 'CODE', color: '#fb923c' },
  { num: '57', ext: 'JSON', name: '配置数据', group: 'CODE', color: '#fbbf24' },
  { num: '58', ext: 'YAML', name: '清单配置', group: 'CODE', color: '#34d399' },
  { num: '59', ext: 'SQL', name: '查询脚本', group: 'CODE', color: '#60a5fa' },
  { num: '60', ext: 'SH', name: 'Shell 脚本', group: 'CODE', color: '#34d399' },
  // Row 6: 压缩归档 & 可变字体
  { num: '61', ext: '7Z', name: '7-Zip 归档', group: 'ARC', color: '#f59e0b', featured: true },
  { num: '62', ext: 'ZIP', name: '标准归档', group: 'ARC', color: '#f59e0b' },
  { num: '63', ext: 'RAR', name: 'WinRAR', group: 'ARC', color: '#f59e0b' },
  { num: '64', ext: 'TAR', name: 'Unix 包', group: 'ARC', color: '#eab308' },
  { num: '65', ext: 'GZ', name: 'Gzip 压缩', group: 'ARC', color: '#eab308' },
  { num: '66', ext: 'XZ', name: 'LZMA2', group: 'ARC', color: '#f59e0b' },
  { num: '67', ext: 'ISO', name: '光盘镜像', group: 'ARC', color: '#eab308', featured: true },
  { num: '68', ext: 'TTF', name: 'TrueType', group: 'FONT', color: '#e879f9', featured: true },
  { num: '69', ext: 'OTF', name: 'OpenType', group: 'FONT', color: '#e879f9' },
  { num: '70', ext: 'WOFF2', name: 'Web 字体', group: 'FONT', color: '#c084fc', featured: true },
  { num: '71', ext: 'EOT', name: '嵌入字体', group: 'FONT', color: '#c084fc' },
  { num: '72', ext: 'DIR', name: '文件夹监听', group: 'SYS', color: '#67e8f9' },
];

interface HeroFormatPeriodicTableProps {
  /** 本幕局部时间（0 .. 9.5s） */
  localTime: number;
  /** 整体不透明度 */
  opacity: number;
}

/**
 * 英雄镜头①：「100+ 格式元素周期表」3D 无限滚动玻璃网格墙
 * - 6 行 × 12 列双倍无缝滚动的 3D 透视周期表砖块
 * - 奇数行向左、偶数行向右做非线性错层滚动，配合扫光波浪让明星格式沿 Z 轴浮起发亮
 * - 中央悬浮磨砂玻璃大数字铭牌：100+ 格式 · 8 大原生预览引擎
 */
export const HeroFormatPeriodicTable: React.FC<HeroFormatPeriodicTableProps> = ({
  localTime,
  opacity,
}) => {
  if (opacity <= 0.005) return null;

  const enterP = easeOutExpo(invLerp(0.0, 1.5, localTime));
  const exitP = easeInOutCubic(invLerp(8.3, 9.5, localTime));

  // 摄像机从高角度俯冲拉平并缓缓巡航
  const rotX = lerp(42, 19, enterP) + Math.sin(localTime * 0.45) * 2.5 - exitP * 16;
  const rotY = lerp(-24, -7, enterP) + Math.cos(localTime * 0.35) * 4.5 + exitP * 18;
  const rotZ = lerp(-6, -2.2, enterP);
  const scale = lerp(0.84, 1.05, enterP) + exitP * 0.16;

  // 扫光波前沿：平滑单向连续扫过整张周期表（去除取模瞬移跳帧！）
  const waveCenter = lerp(-1.5, 16.5, invLerp(0.0, 9.5, localTime));

  // 中央英雄徽标弹入
  const badgeSpring = spring(Math.max(0, localTime - 1.15), 145, 20);
  const badgeAlpha = envelope(localTime, 1.0, 1.6, 8.2, 9.1);
  const counterVal = Math.round(lerp(12, 100, easeOutExpo(invLerp(1.1, 3.2, localTime))));

  const rows = Array.from({ length: 6 }, (_, r) => ELEMENTS.slice(r * 12, r * 12 + 12));

  return (
    <div
      style={{
        position: 'absolute',
        inset: 0,
        perspective: 1850,
        display: 'flex',
        alignItems: 'center',
        justifyContent: 'center',
        opacity,
        overflow: 'hidden',
        pointerEvents: 'none',
      }}
    >
      {/* 3D 倾斜无限滚动「格式元素周期表」玻璃网格墙 */}
      <div
        style={{
          transformStyle: 'preserve-3d',
          transform: `translate3d(0, -18px, 0) scale(${scale.toFixed(4)}) rotateX(${rotX.toFixed(
            2,
          )}deg) rotateY(${rotY.toFixed(2)}deg) rotateZ(${rotZ.toFixed(2)}deg)`,
          display: 'flex',
          flexDirection: 'column',
          gap: 14,
          width: 2400,
          alignItems: 'center',
        }}
      >
        {rows.map((rowItems, rowIdx) => {
          const dir = rowIdx % 2 === 0 ? -1 : 1;
          const speedPx = 38 + (rowIdx % 3) * 12;
          // 连续平滑位移，不取模回弹（9.5s 总行程 ~380px，18 格宽幅 2772px 永不穿帮，彻底零跳帧！）
          const offsetX = (localTime - 4.75) * speedPx * dir;
          const doubled = [...rowItems, ...rowItems.slice(0, 6)];

          return (
            <div
              key={rowIdx}
              style={{
                display: 'flex',
                gap: 14,
                transform: `translateX(${offsetX.toFixed(1)}px)`,
                transformStyle: 'preserve-3d',
              }}
            >
              {doubled.map((el, colIdx) => {
                const dist = Math.abs(colIdx - waveCenter - rowIdx * 0.45);
                const waveLift = Math.exp(-dist * dist * 0.35);
                const isLit = waveLift > 0.38 || (el.featured && waveLift > 0.14);
                const zLift = waveLift * (el.featured ? 76 : 42);

                return (
                  <div
                    key={`${rowIdx}-${colIdx}-${el.num}`}
                    style={{
                      width: 140,
                      height: 124,
                      flexShrink: 0,
                      borderRadius: 14,
                      padding: '10px 12px',
                      position: 'relative',
                      background: isLit
                        ? `linear-gradient(155deg, rgba(16, 36, 52, 0.88) 0%, rgba(10, 22, 34, 0.92) 100%)`
                        : 'rgba(10, 20, 30, 0.56)',
                      backdropFilter: 'blur(12px)',
                      border: `1.5px solid ${
                        isLit ? el.color : 'rgba(130, 200, 235, 0.16)'
                      }`,
                      boxShadow: isLit
                        ? `0 22px 44px rgba(0,0,0,0.58), 0 0 28px ${el.color}55, inset 0 1px 0 rgba(255,255,255,0.28)`
                        : '0 8px 22px rgba(0,0,0,0.34), inset 0 1px 0 rgba(255,255,255,0.06)',
                      transform: `translateZ(${zLift.toFixed(1)}px) scale(${(
                        1 +
                        waveLift * 0.08
                      ).toFixed(3)})`,
                      display: 'flex',
                      flexDirection: 'column',
                      justifyContent: 'space-between',
                      overflow: 'hidden',
                    }}
                  >
                    {/* 顶部元素色条 */}
                    <div
                      style={{
                        position: 'absolute',
                        top: 0,
                        left: 0,
                        right: 0,
                        height: 3,
                        background: el.color,
                        opacity: isLit ? 1 : 0.48,
                      }}
                    />

                    {/* 元素周期表顶部：原子序数 + 族别 */}
                    <div
                      style={{
                        display: 'flex',
                        justifyContent: 'space-between',
                        alignItems: 'center',
                        fontSize: 11,
                        fontFamily: '"Cascadia Mono", Consolas, monospace',
                      }}
                    >
                      <span style={{ color: 'rgba(200, 226, 244, 0.55)', fontWeight: 600 }}>
                        {el.num}
                      </span>
                      <span
                        style={{
                          fontSize: 9.5,
                          fontWeight: 700,
                          padding: '1px 6px',
                          borderRadius: 4,
                          background: `${el.color}24`,
                          color: el.color,
                          letterSpacing: 1,
                        }}
                      >
                        {el.group}
                      </span>
                    </div>

                    {/* 超大化学符号风格扩展名 */}
                    <div
                      style={{
                        fontSize: el.ext.length >= 5 ? 24 : 30,
                        fontWeight: 800,
                        letterSpacing: -0.5,
                        color: isLit ? '#ffffff' : 'rgba(232, 245, 255, 0.88)',
                        textShadow: isLit ? `0 0 20px ${el.color}88` : 'none',
                        lineHeight: 1.05,
                      }}
                    >
                      .{el.ext}
                    </div>

                    {/* 底部中文说明 */}
                    <div
                      style={{
                        fontSize: 11.5,
                        color: isLit ? 'rgba(224,244,255,0.9)' : 'rgba(180,208,226,0.58)',
                        whiteSpace: 'nowrap',
                        overflow: 'hidden',
                        textOverflow: 'ellipsis',
                      }}
                    >
                      {el.name}
                    </div>
                  </div>
                );
              })}
            </div>
          );
        })}
      </div>

      {/* 四周电影暗角柔焦，聚焦视觉中心 */}
      <div
        style={{
          position: 'absolute',
          inset: 0,
          background:
            'radial-gradient(ellipse 68% 62% at 50% 48%, transparent 18%, rgba(4, 10, 18, 0.72) 100%)',
          pointerEvents: 'none',
        }}
      />

      {/* 中央悬浮英雄铭牌：100+ 格式元素周期表 */}
      {badgeAlpha > 0.01 && (
        <div
          style={{
            position: 'absolute',
            left: '50%',
            top: '48%',
            transform: `translate(-50%, -50%) scale(${lerp(0.84, 1.0, badgeSpring)})`,
            opacity: badgeAlpha,
            padding: '28px 54px',
            borderRadius: 24,
            background: 'rgba(7, 17, 28, 0.78)',
            backdropFilter: 'blur(26px)',
            border: '1.5px solid rgba(103, 232, 249, 0.42)',
            boxShadow:
              '0 32px 84px rgba(0, 0, 0, 0.68), 0 0 60px rgba(58, 157, 203, 0.28), inset 0 1px 0 rgba(255,255,255,0.22)',
            display: 'flex',
            flexDirection: 'column',
            alignItems: 'center',
            gap: 10,
            zIndex: 20,
          }}
        >
          <div
            style={{
              fontSize: 13,
              fontWeight: 700,
              letterSpacing: 4.5,
              color: '#67e8f9',
            }}
          >
            PERIODIC TABLE OF FORMATS · 全格式元素矩阵
          </div>
          <div style={{ display: 'flex', alignItems: 'baseline', gap: 18 }}>
            <span
              style={{
                fontSize: 92,
                fontWeight: 900,
                lineHeight: 1,
                background: 'linear-gradient(135deg, #ffffff 15%, #7dd3fc 58%, #3A9DCB 100%)',
                WebkitBackgroundClip: 'text',
                WebkitTextFillColor: 'transparent',
                letterSpacing: -2,
              }}
            >
              {counterVal}+
            </span>
            <span style={{ fontSize: 36, fontWeight: 700, color: '#ffffff' }}>
              种格式原生直览
            </span>
          </div>
          <div
            style={{
              display: 'flex',
              gap: 10,
              marginTop: 6,
              flexWrap: 'wrap',
              justifyContent: 'center',
            }}
          >
            {[
              { name: '图像 / RAW / PSD', c: '#38bdf8' },
              { name: 'libmpv 4K 视频', c: '#f472b6' },
              { name: '无损流体音频', c: '#a78bfa' },
              { name: 'PDF / 原生 Office', c: '#60a5fa' },
              { name: '50+ 代码高亮', c: '#34d399' },
              { name: '7z / ISO / 可变字体', c: '#f59e0b' },
            ].map((pill) => (
              <span
                key={pill.name}
                style={{
                  padding: '5px 13px',
                  borderRadius: 999,
                  background: `${pill.c}1c`,
                  border: `1px solid ${pill.c}66`,
                  color: '#f0f9ff',
                  fontSize: 13,
                  fontWeight: 600,
                }}
              >
                {pill.name}
              </span>
            ))}
          </div>
        </div>
      )}
    </div>
  );
};
