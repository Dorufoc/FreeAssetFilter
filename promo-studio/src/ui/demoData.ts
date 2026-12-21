/**
 * Sopeek 宣传片演示文件库数据（精确匹配 Sopeek 真实图标、信息面板字段与预览器类别）
 */

export type PreviewKind =
  | 'logo-image'
  | 'photo-image'
  | 'video'
  | 'audio'
  | 'code'
  | 'pdf'
  | 'office'
  | 'archive'
  | 'font';

export interface DemoFileItem {
  id: string;
  name: string;
  path: string;
  icon: string;
  typeLabel: string;
  sizeText: string;
  sizeBytes: number;
  modified: string;
  created: string;
  dimensions?: string;
  previewKind: PreviewKind;
  details: Array<{ label: string; value: string }>;
  hashes: {
    md5: string;
    sha1: string;
    sha256: string;
  };
}

export const DEMO_FILES: DemoFileItem[] = [
  {
    id: 'sopeek-png',
    name: 'Sopeek.png',
    path: 'D:\\素材库\\Brand\\Sopeek.png',
    icon: '图像 – 3.svg',
    typeLabel: 'PNG 图像',
    sizeText: '31.0 KB',
    sizeBytes: 31744,
    modified: '2026-12-18 16:27',
    created: '2026-11-14 22:07',
    dimensions: '1024 × 1024',
    previewKind: 'logo-image',
    details: [
      { label: '色彩空间', value: 'sRGB IEC61966-2.1' },
      { label: '位深度', value: '32-bit RGBA' },
      { label: 'EXIF 解析', value: 'spk_core (Rust) · 0.4ms' },
    ],
    hashes: {
      md5: '8f4a21c9d3e6b05f18a4c7d2e901a34b',
      sha1: 'c4e9f2a8b1730d62e84a91f35c0b2d478e19a6f2',
      sha256: '3a9dcb81e4f06b729c14d8e5f20a6c3187b9e4d0a12f6c8e90b3d4a7c5e1f208',
    },
  },
  {
    id: 'aurora-raw',
    name: '冰川极光.CR3',
    path: 'D:\\素材库\\Brand\\冰川极光.CR3',
    icon: '图像 – 3.svg',
    typeLabel: 'Canon RAW 图像',
    sizeText: '42.8 MB',
    sizeBytes: 44879052,
    modified: '2026-12-16 09:42',
    created: '2026-12-16 09:42',
    dimensions: '6720 × 4480',
    previewKind: 'photo-image',
    details: [
      { label: '相机型号', value: 'Canon EOS R5 · RF 24-70mm' },
      { label: '曝光参数', value: 'f/2.8 · 1/125s · ISO 400' },
      { label: '解码引擎', value: 'thumbnail_rust + rawpy' },
    ],
    hashes: {
      md5: 'e21b7a94c05f31d8a64e90b2c3f17d8a',
      sha1: '91b4c2d8e5f3a706c218d4e9f0b3a6c5d128e4f9',
      sha256: '7c4e91a2b8f50d36e21c94a8f7b0d5e31c8a4f6b29d0e7a3c5f1b8d2e4a6093c',
    },
  },
  {
    id: 'showreel-mp4',
    name: '01_初华与灯.mov',
    path: 'D:\\DFTP\\202507ani\\MyGO\\逐镜片段\\01_初华与灯.mov',
    icon: '视频 – 3.svg',
    typeLabel: 'MOV 视频 (H.264)',
    sizeText: '1.54 MB',
    sizeBytes: 1616228,
    modified: '2026-12-18 14:15',
    created: '2026-12-15 19:20',
    dimensions: '1920 × 1080 · 30fps',
    previewKind: 'video',
    details: [
      { label: '渲染内核', value: 'libmpv-2.dll 直连 GPU' },
      { label: '视频编码', value: 'H.264 · 1080p · PCM 音频' },
      { label: '音轨 / 字幕', value: '实时倍速 · 音轨/字幕切换' },
    ],
    hashes: {
      md5: '4d9c8e12a7b3f506c19e2a4b8d7f3c01',
      sha1: 'f8a2c4e6b1d3907a5c8e2f4b6d1a9c3e5f7082b4',
      sha256: '9e2d4f6a8c1b3e5d7f9a0c2e4b6d8f1a3c5e7b9d0f2a4c6e8b1d3f5a7c9e0b2d',
    },
  },
  {
    id: 'ambient-flac',
    name: '晨曦流体.flac',
    path: 'D:\\素材库\\Brand\\晨曦流体.flac',
    icon: '音乐 – 3.svg',
    typeLabel: 'FLAC 无损音频',
    sizeText: '58.2 MB',
    sizeBytes: 61027123,
    modified: '2026-12-14 21:05',
    created: '2026-12-10 11:30',
    dimensions: '96 kHz / 24-bit · 04:18',
    previewKind: 'audio',
    details: [
      { label: '比特率', value: '2,840 kbps (Lossless)' },
      { label: '视觉背景', value: 'Fluid GPU RHI 流体场' },
      { label: '专辑', value: 'Sopeek Ambient Sessions' },
    ],
    hashes: {
      md5: 'b7e3a91c5d8f204a6c1e8b3d9f5a207c',
      sha1: 'a1c3e5f7b9d20468a1c3e5f7b9d20468a1c3e5f7',
      sha256: '5b8d2f4a6c9e1b3d5f7a9c0e2b4d6f8a1c3e5b7d9f0a2c4e6b8d1f3a5c7e9b0d',
    },
  },
  {
    id: 'spk-core-rs',
    name: 'spk_core.rs',
    path: 'D:\\素材库\\Brand\\spk_core.rs',
    icon: '文档 – 3.svg',
    typeLabel: 'Rust 源代码',
    sizeText: '18.6 KB',
    sizeBytes: 19046,
    modified: '2026-12-18 11:48',
    created: '2026-09-02 10:12',
    dimensions: '482 行 · UTF-8',
    previewKind: 'code',
    details: [
      { label: '语法引擎', value: 'spk_highlight_text (TextMate)' },
      { label: '编码探测', value: 'chardetng (Rust) · 0.1ms' },
      { label: '导出符号', value: '20 个 C-ABI 原生导出' },
    ],
    hashes: {
      md5: '6c1f8a3e9b2d4057a1c8e3f9b2d4057a',
      sha1: 'd4e6f8a0b2c4d6e8f0a2b4c6d8e0f2a4b6c8d0e2',
      sha256: '1a3c5e7f9b0d2f4a6c8e0b2d4f6a8c0e2b4d6f8a0c2e4b6d8f0a2c4e6b8d0f2a',
    },
  },
  {
    id: 'spec-pdf',
    name: '架构白皮书.pdf',
    path: 'D:\\素材库\\Brand\\架构白皮书.pdf',
    icon: 'PDF – 3.svg',
    typeLabel: 'PDF 文档',
    sizeText: '6.4 MB',
    sizeBytes: 6710886,
    modified: '2026-12-17 18:04',
    created: '2026-12-01 09:00',
    dimensions: '24 页 · A4 矢量',
    previewKind: 'pdf',
    details: [
      { label: '渲染器', value: 'PyMuPDF + spk_pdf_select_words' },
      { label: '页面缩放', value: '50% – 300% 无损重绘' },
      { label: '索引抽屉', value: '异步缩略图侧栏就绪' },
    ],
    hashes: {
      md5: '2a4c6e8b0d1f3a5c7e9b0d2f4a6c8e0b',
      sha1: '7e9b0d2f4a6c8e0b1d3f5a7c9e0b2d4f6a8c0e2b',
      sha256: '4f6a8c0e2b4d6f8a1c3e5b7d9f0a2c4e6b8d1f3a5c7e9b0d2f4a6c8e0b1d3f5a',
    },
  },
  {
    id: 'report-docx',
    name: '季度汇报.docx',
    path: 'D:\\素材库\\Brand\\季度汇报.docx',
    icon: 'Word文档 – 3.svg',
    typeLabel: 'Word 文档 (原生预览)',
    sizeText: '3.2 MB',
    sizeBytes: 3355443,
    modified: '2026-12-18 10:15',
    created: '2026-12-12 14:22',
    dimensions: 'IPreviewHandler STA 宿主',
    previewKind: 'office',
    details: [
      { label: '预览通道', value: 'Windows Shell IPreviewHandler' },
      { label: '隔离线程', value: '专用 STA 异步渲染零阻塞' },
      { label: '回退策略', value: '自动降级 PDF / HTML' },
    ],
    hashes: {
      md5: '9f1b3d5a7c0e2b4d6f8a1c3e5b7d9f0a',
      sha1: '3c5e7b9d0f2a4c6e8b1d3f5a7c9e0b2d4f6a8c0e',
      sha256: '8b0d2f4a6c8e0b1d3f5a7c9e0b2d4f6a8c0e2b4d6f8a1c3e5b7d9f0a2c4e6b8d',
    },
  },
  {
    id: 'release-7z',
    name: 'Assets_v2.7z',
    path: 'D:\\素材库\\Brand\\Assets_v2.7z',
    icon: '压缩文件 – 3.svg',
    typeLabel: '7-Zip 压缩归档',
    sizeText: '148.5 MB',
    sizeBytes: 155713536,
    modified: '2026-12-18 15:50',
    created: '2026-12-18 15:50',
    dimensions: '1,248 个条目 · LZMA2',
    previewKind: 'archive',
    details: [
      { label: '列表解析', value: 'spk_parse_7z_list (Rust)' },
      { label: '加密支持', value: 'AES-256 按需解包' },
      { label: '递归检索', value: '全包即时关键字过滤' },
    ],
    hashes: {
      md5: '5d7f9a0c2e4b6d8f1a3c5e7b9d0f2a4c',
      sha1: '6e8b1d3f5a7c9e0b2d4f6a8c0e2b4d6f8a1c3e5b',
      sha256: '2d4f6a8c0e2b4d6f8a1c3e5b7d9f0a2c4e6b8d1f3a5c7e9b0d2f4a6c8e0b1d3f',
    },
  },
  {
    id: 'inter-var-ttf',
    name: 'MiSans_VF.ttf',
    path: 'D:\\素材库\\Brand\\MiSans_VF.ttf',
    icon: '字体 – 3.svg',
    typeLabel: '可变 TrueType 字体',
    sizeText: '8.9 MB',
    sizeBytes: 9332326,
    modified: '2026-12-05 16:00',
    created: '2026-12-05 16:00',
    dimensions: 'wght 100–900 · Variable',
    previewKind: 'font',
    details: [
      { label: '解析内核', value: 'spk_parse_font (ttf-parser)' },
      { label: '字符集', value: 'GB18030 + Latin Extended' },
      { label: '可变轴', value: 'Weight (100 – 900)' },
    ],
    hashes: {
      md5: 'c8e0b2d4f6a8c0e2b4d6f8a1c3e5b7d9',
      sha1: '0a2c4e6b8d1f3a5c7e9b0d2f4a6c8e0b1d3f5a7c',
      sha256: '6a8c0e2b4d6f8a1c3e5b7d9f0a2c4e6b8d1f3a5c7e9b0d2f4a6c8e0b1d3f5a7c',
    },
  },
  {
    id: 'budget-xlsx',
    name: '性能基准.xlsx',
    path: 'D:\\素材库\\Brand\\性能基准.xlsx',
    icon: '表格 – 3.svg',
    typeLabel: 'Excel 工作簿',
    sizeText: '1.4 MB',
    sizeBytes: 1468006,
    modified: '2026-12-18 12:30',
    created: '2026-12-10 08:15',
    previewKind: 'office',
    details: [{ label: '工作表', value: '4 个数据表' }],
    hashes: { md5: '1111', sha1: '2222', sha256: '3333' },
  },
  {
    id: 'deck-pptx',
    name: '设计提案.pptx',
    path: 'D:\\素材库\\Brand\\设计提案.pptx',
    icon: 'PPT – 3.svg',
    typeLabel: 'PowerPoint 演示文稿',
    sizeText: '24.6 MB',
    sizeBytes: 25794969,
    modified: '2026-12-17 17:40',
    created: '2026-12-11 10:00',
    previewKind: 'office',
    details: [{ label: '幻灯片', value: '36 页 16:9' }],
    hashes: { md5: '1111', sha1: '2222', sha256: '3333' },
  },
  {
    id: 'raw-folder',
    name: '项目资料',
    path: 'D:\\素材库\\Brand\\项目资料',
    icon: '文件夹 – 3.svg',
    typeLabel: '文件夹',
    sizeText: '46 项',
    sizeBytes: 0,
    modified: '2026-12-18 16:10',
    created: '2026-11-01 09:00',
    previewKind: 'logo-image',
    details: [{ label: '子目录', value: '6 个文件夹 · 40 个文件' }],
    hashes: { md5: '-', sha1: '-', sha256: '-' },
  },
];

export const FORMAT_CLOUD: Array<{ ext: string; cat: string; color: string }> = [
  { ext: 'CR3', cat: 'RAW', color: '#3A9DCB' },
  { ext: 'PSD', cat: 'PRO', color: '#38bdf8' },
  { ext: 'HEIC', cat: 'IMG', color: '#60a5fa' },
  { ext: 'AVIF', cat: 'IMG', color: '#2dd4bf' },
  { ext: 'MKV', cat: 'VID', color: '#f472b6' },
  { ext: 'MOV', cat: 'VID', color: '#fb7185' },
  { ext: 'FLAC', cat: 'AUD', color: '#a78bfa' },
  { ext: 'OPUS', cat: 'AUD', color: '#818cf8' },
  { ext: 'PDF', cat: 'DOC', color: '#f87171' },
  { ext: 'DOCX', cat: 'OFF', color: '#60a5fa' },
  { ext: 'XLSX', cat: 'OFF', color: '#34d399' },
  { ext: 'PPTX', cat: 'OFF', color: '#fb923c' },
  { ext: 'RS', cat: 'CODE', color: '#fbbf24' },
  { ext: 'PY', cat: 'CODE', color: '#38bdf8' },
  { ext: 'MD', cat: 'TXT', color: '#94a3b8' },
  { ext: '7Z', cat: 'ARC', color: '#f59e0b' },
  { ext: 'ISO', cat: 'ARC', color: '#eab308' },
  { ext: 'WOFF2', cat: 'FONT', color: '#c084fc' },
];
