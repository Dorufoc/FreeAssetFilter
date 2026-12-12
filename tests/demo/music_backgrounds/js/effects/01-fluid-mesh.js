/*!
 * 效果 01 · 流体渐变 Fluid Mesh
 * ---------------------------------------------------------------------------
 * 风格：Apple Music 式动态网格渐变 / 柔光流体。
 * 视觉：六团大尺度柔光色块在深靛基底上缓慢漂移、互相渗透，像被轻轻搅动的颜料；
 *       叠加极轻的胶片颗粒与暗角，整体没有硬边、没有闪烁，适合长时间观看。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   低频 bass    → 色块半径呼吸（约 ±18%）
 *   整体 level   → 漂移速度与色块亮度
 *   节拍 beat    → 经指数平滑后的轻微提亮（不做闪白）
 *   高频 treble  → 颗粒强度与次要色块透明度
 *
 * 实现要点：
 *   1. 先在 1/8 分辨率的离屏缓冲里画径向渐变色块，再双线性放大到全屏，
 *      天然得到柔焦质感，且每帧只画 6 个小面积渐变，开销极低；
 *   2. 用 'screen' 混合让颜色互相渗透而不过曝；
 *   3. 颗粒预渲染成 128×128 噪点图，用 pattern + 'overlay' 叠加。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  /** 基底色（深靛蓝）。 */
  var BASE = '#0b1026';

  /**
   * 色块定义：
   *   color 颜色；x/y 归一化「家」位置；r 相对屏幕对角线的半径；
   *   fx/fy 漂移频率（Hz）；px/py 相位；minor 是否为次要色块。
   */
  var BLOBS = [
    { color: '#5b4bd6', x: 0.2, y: 0.3, r: 0.62, fx: 0.061, fy: 0.047, px: 0.3, py: 1.7, minor: false },
    { color: '#c9499b', x: 0.76, y: 0.26, r: 0.56, fx: 0.052, fy: 0.066, px: 2.1, py: 0.4, minor: false },
    { color: '#2fb8c9', x: 0.28, y: 0.8, r: 0.6, fx: 0.044, fy: 0.058, px: 4.2, py: 2.9, minor: false },
    { color: '#f0a35e', x: 0.82, y: 0.76, r: 0.46, fx: 0.071, fy: 0.049, px: 1.2, py: 5.1, minor: false },
    { color: '#3a4bd8', x: 0.52, y: 0.54, r: 0.72, fx: 0.038, fy: 0.043, px: 3.3, py: 0.9, minor: false },
    { color: '#8a5cf6', x: 0.58, y: 0.16, r: 0.42, fx: 0.083, fy: 0.072, px: 5.4, py: 3.6, minor: true }
  ];

  var DOWNSCALE = 8; // 低分辨率缓冲的缩小倍数
  var GRAIN_SIZE = 128;
  var TAU = U.TAU;

  /**
   * @constructor
   */
  function FluidMesh() {
    this.rng = U.createRng(77);
    this.buf = null; // 低分辨率离屏画布
    this.bctx = null;
    this.bw = 0;
    this.bh = 0;
    this.grain = null; // 噪点图
    this.grainPattern = null;
    this.grainX = 0;
    this.grainY = 0;
    this.grainClock = 0;
    this.vignette = null; // 暗角渐变（尺寸变化时重建）
    this.phase = 0; // 漂移相位（累积量，速度随响度变化）
    this.lift = 0; // 节拍提亮（平滑后）
  }

  /** 预渲染胶片颗粒：一张灰度噪点小图。 */
  FluidMesh.prototype._buildGrain = function () {
    var canvas = U.createCanvas(GRAIN_SIZE, GRAIN_SIZE);
    var g = canvas.getContext('2d');
    var image = g.createImageData(GRAIN_SIZE, GRAIN_SIZE);
    var data = image.data;
    for (var i = 0; i < data.length; i += 4) {
      var v = (this.rng() * 255) | 0;
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
    g.putImageData(image, 0, 0);
    this.grain = canvas;
  };

  FluidMesh.prototype._build = function (env) {
    this.bw = Math.max(32, Math.round(env.width / DOWNSCALE));
    this.bh = Math.max(18, Math.round(env.height / DOWNSCALE));
    this.buf = U.createCanvas(this.bw, this.bh);
    this.bctx = this.buf.getContext('2d');
    if (!this.grain) this._buildGrain();
    this.grainPattern = null; // 画布尺寸变化后重新创建 pattern
    this.vignette = null;
  };

  FluidMesh.prototype.init = function (env) {
    this._build(env);
  };

  FluidMesh.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  FluidMesh.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var bctx = this.bctx;
    var bw = this.bw;
    var bh = this.bh;
    var i;

    /* 1) 平滑后的调制量：漂移相位、节拍提亮、呼吸系数、亮度 */
    this.phase += dt * (0.55 + audio.level * 0.9);
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 2.2, dt);
    var breathe = 1 + audio.bass * 0.18 + this.lift * 0.04;
    var bright = 0.62 + audio.level * 0.16 + this.lift * 0.05;

    /* 2) 低分辨率缓冲：基底 + 色块（screen 混合，互相渗透） */
    bctx.globalCompositeOperation = 'source-over';
    bctx.globalAlpha = 1;
    bctx.fillStyle = BASE;
    bctx.fillRect(0, 0, bw, bh);
    bctx.globalCompositeOperation = 'screen';

    var diag = Math.sqrt(bw * bw + bh * bh);
    for (i = 0; i < BLOBS.length; i++) {
      var b = BLOBS[i];
      // 每个色块沿各自的椭圆轨迹缓慢漂移
      var ox = Math.sin(this.phase * b.fx * TAU + b.px) * 0.16;
      var oy = Math.cos(this.phase * b.fy * TAU + b.py) * 0.16;
      var cx = (b.x + ox) * bw;
      var cy = (b.y + oy) * bh;
      var r = diag * b.r * 0.5 * breathe * (1 + 0.06 * Math.sin(this.phase * 0.9 + i));
      // alpha 量化到 0.02，减少 rgba 字符串的重复构造
      var alpha = bright * (b.minor ? 0.5 + audio.treble * 0.4 : 1);
      alpha = Math.round(alpha * 50) / 50;

      var grad = bctx.createRadialGradient(cx, cy, 0, cx, cy, r);
      grad.addColorStop(0, U.rgba(b.color, alpha));
      grad.addColorStop(0.45, U.rgba(b.color, alpha * 0.55));
      grad.addColorStop(1, U.rgba(b.color, 0));
      bctx.fillStyle = grad;
      bctx.fillRect(0, 0, bw, bh);
    }

    /* 3) 双线性放大到主画布（柔焦感的来源） */
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.buf, 0, 0, w, h);

    /* 4) 暗角：把视线收向画面中部，同时让底部播放器与两侧面板更易读 */
    if (!this.vignette) {
      var cx = w / 2;
      var cy = h * 0.46;
      var vr = Math.sqrt(w * w + h * h) * 0.62;
      this.vignette = ctx.createRadialGradient(cx, cy, vr * 0.35, cx, cy, vr);
      this.vignette.addColorStop(0, 'rgba(0,0,0,0)');
      this.vignette.addColorStop(1, 'rgba(0,0,0,0.42)');
    }
    ctx.fillStyle = this.vignette;
    ctx.fillRect(0, 0, w, h);

    /* 5) 胶片颗粒：约每 90 ms 换一次偏移，避免逐帧抖动造成闪烁感 */
    if (!this.grainPattern) {
      this.grainPattern = ctx.createPattern(this.grain, 'repeat');
    }
    this.grainClock += dt;
    if (this.grainClock > 0.09) {
      this.grainClock = 0;
      this.grainX = (this.rng() * GRAIN_SIZE) | 0;
      this.grainY = (this.rng() * GRAIN_SIZE) | 0;
    }
    ctx.save();
    ctx.globalCompositeOperation = 'overlay';
    ctx.globalAlpha = 0.05 + audio.treble * 0.05;
    ctx.translate(this.grainX, this.grainY);
    ctx.fillStyle = this.grainPattern;
    ctx.fillRect(-this.grainX, -this.grainY, w, h);
    ctx.restore();
  };

  MV.registerEffect({
    id: 'fluid-mesh',
    index: 1,
    name: '流体渐变',
    nameEn: 'Fluid Mesh',
    style: 'Apple Music 式网格渐变 · 柔光流体',
    description:
      '六团大尺度柔光色块在深靛基底上缓慢漂移、互相渗透，像被轻轻搅动的颜料。' +
      '没有硬边与闪烁，色块随低频呼吸、随响度加快流动，是最百搭的一类背景。',
    palette: ['#0b1026', '#5b4bd6', '#c9499b', '#2fb8c9', '#f0a35e', '#8a5cf6'],
    reactivity: [
      '低频 → 色块半径呼吸',
      '整体响度 → 漂移速度与亮度',
      '节拍 → 平滑提亮（不闪白）',
      '高频 → 颗粒强度与次要色块透明度'
    ],
    tech: [
      '1/8 分辨率离屏缓冲 + 双线性放大得到柔焦',
      'screen 混合让颜色互相渗透',
      '预渲染噪点图 + overlay 叠加颗粒'
    ],
    create: function () {
      return new FluidMesh();
    }
  });
})(window);
