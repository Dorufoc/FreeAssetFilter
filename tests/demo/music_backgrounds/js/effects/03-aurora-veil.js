/*!
 * 效果 03 · 极光薄纱 Aurora Veil
 * ---------------------------------------------------------------------------
 * 风格：极地夜空里的极光帷幕 / 层层薄纱。
 * 视觉：五层柔和的极光帷幕沿缓慢起伏的下缘排布竖向柔光带，低饱和、低透明度，
 *       像一层层叠在夜空里的薄纱；极少量低透明度星点，底部一道极淡的地平线过渡。
 *       没有硬边，没有逐帧闪烁。
 *
 * 音频联动（全部经过平滑，幅度克制）：
 *   低频 bass   → 帷幕高度（整体拉伸 ±18%）
 *   中频 mid    → 下缘起伏幅度与推进速度
 *   高频 treble → 竖纹微闪（逐列 alpha 的缓慢抖动，幅度随高频加大）
 *   节拍 beat   → 平滑亮度脉冲（上升 11/s、回落 2.6/s，不做闪白）
 *
 * 实现要点：
 *   1. 预渲染一张「竖向渐变 + 细密竖纹 + 两侧渐隐」的光柱贴图（4 根光柱并排），
 *      每列只取其中一根，按列用 drawImage 改变高度与透明度，绝不逐列创建渐变；
 *   2. 所有帷幕先画进 1/3 分辨率离屏缓冲，再双线性放大，相邻光柱自然融合成纱；
 *   3. 逐列的静态亮度与抖动相位在构造时一次生成，时间上只做缓慢正弦，避免闪烁。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  var BASE_TOP = '#061a24';
  var BASE = '#04121a';
  var BASE_BOTTOM = '#030b11';

  var BARS = 4; // 贴图里并排的光柱数
  var BAR_W = 32; // 单根光柱的贴图宽度
  var TEX_W = BARS * BAR_W;
  var TEX_H = 256;
  var MAX_COLS = 200;
  var MAX_STARS = 64;
  var DOWNSCALE = 3;
  var TAU = Math.PI * 2;

  /**
   * 帷幕定义：
   *   color   颜色；y 下缘基准高度（占屏高比例）；height 帷幕高度（占屏高比例）
   *   alpha   单层最大不透明度（≤ 0.3）；freq 下缘起伏频率；speed 推进速度（正负交错）
   *   detail  列数系数（后层更少更柔）；seed 随机种子
   */
  var LAYERS = [
    { color: '#1f6f6b', y: 0.34, height: 0.58, alpha: 0.11, freq: 1.4, speed: 0.045, detail: 0.7, seed: 3 },
    { color: '#8a5cff', y: 0.43, height: 0.50, alpha: 0.14, freq: 1.9, speed: -0.06, detail: 0.8, seed: 7 },
    { color: '#2ad4d9', y: 0.52, height: 0.42, alpha: 0.18, freq: 2.4, speed: 0.075, detail: 0.9, seed: 11 },
    { color: '#3dffb0', y: 0.62, height: 0.34, alpha: 0.23, freq: 3.0, speed: -0.09, detail: 1.0, seed: 17 },
    { color: '#2ad4d9', y: 0.73, height: 0.24, alpha: 0.13, freq: 3.6, speed: 0.11, detail: 1.0, seed: 23 }
  ];

  /**
   * 烘焙光柱贴图：竖向「下缘最亮、向上消散」，横向「两侧渐隐 + 细密竖纹」。
   * @param {string} hex 主色
   * @param {number} seed 随机种子
   * @returns {HTMLCanvasElement}
   */
  function bakeColumnTexture(hex, seed) {
    var canvas = U.createCanvas(TEX_W, TEX_H);
    var g = canvas.getContext('2d');
    var image = g.createImageData(TEX_W, TEX_H);
    var data = image.data;
    var c = U.hexToRgb(hex);
    var stripe = U.createNoise1D(seed);
    var rng = U.createRng(seed * 7 + 1);
    var gain = [];
    for (var b = 0; b < BARS; b++) gain.push(0.74 + rng() * 0.26);

    var p = 0;
    for (var x = 0; x < TEX_W; x++) {
      var bar = (x / BAR_W) | 0;
      var bx = (x - bar * BAR_W) / (BAR_W - 1);
      // 两侧渐隐：相邻光柱重叠后融成连续的纱
      var soft = Math.pow(Math.sin(Math.PI * bx), 0.8);
      // 细密竖纹
      var fine = 0.58 + 0.42 * stripe(x * 0.62 + bar * 17.3);
      var hProfile = soft * fine * gain[bar];
      for (var y = 0; y < TEX_H; y++) {
        var v = y / (TEX_H - 1);
        // 竖向：一条平滑的钟形曲线（下缘偏下处最亮，向上、向下都柔和消散）。
        // 不用「尖峰」profile，否则相邻光柱的峰线会错位成一条条横向台阶。
        var prof = Math.pow(Math.sin(Math.PI * Math.pow(v, 1.8)), 2.1);
        var a = hProfile * prof;
        // 越亮的地方越偏白，像被照亮的纱
        var white = a * a * 0.42;
        data[p] = c.r + (255 - c.r) * white;
        data[p + 1] = c.g + (255 - c.g) * white;
        data[p + 2] = c.b + (255 - c.b) * white;
        data[p + 3] = a * 255;
        p += 4;
      }
    }
    g.putImageData(image, 0, 0);
    return canvas;
  }

  /**
   * @constructor
   */
  function AuroraVeil() {
    var rng = U.createRng(2024);
    var i, k;

    this.tex = [];
    this.noise = [];
    this.cols = [];
    this.colB = []; // 逐列静态亮度
    this.colJ = []; // 逐列抖动偏置
    this.colS = []; // 逐列抖动速度
    this.colP = []; // 逐列抖动相位
    this.bar = []; // 逐列取用的光柱编号
    for (i = 0; i < LAYERS.length; i++) {
      this.tex.push(bakeColumnTexture(LAYERS[i].color, LAYERS[i].seed + 5));
      this.noise.push(U.createNoise1D(LAYERS[i].seed));
      this.cols.push(0);
      var cb = new Float32Array(MAX_COLS);
      var cj = new Float32Array(MAX_COLS);
      var cs = new Float32Array(MAX_COLS);
      var cp = new Float32Array(MAX_COLS);
      var bar = new Uint8Array(MAX_COLS);
      for (k = 0; k < MAX_COLS; k++) {
        cb[k] = 0.42 + 0.58 * rng();
        cj[k] = rng() * 2 - 1;
        cs[k] = 0.7 + rng() * 1.5;
        cp[k] = rng() * TAU;
        bar[k] = (rng() * BARS) | 0;
      }
      this.colB.push(cb);
      this.colJ.push(cj);
      this.colS.push(cs);
      this.colP.push(cp);
      this.bar.push(bar);
    }

    // 星点：位置归一化，尺寸与透明度极低
    this.starSprite = U.createGlowSprite(8, '#bfe8ff', 0.85);
    this.starX = new Float32Array(MAX_STARS);
    this.starY = new Float32Array(MAX_STARS);
    this.starR = new Float32Array(MAX_STARS);
    this.starA = new Float32Array(MAX_STARS);
    this.starS = new Float32Array(MAX_STARS);
    this.starP = new Float32Array(MAX_STARS);
    for (k = 0; k < MAX_STARS; k++) {
      this.starX[k] = rng();
      this.starY[k] = Math.pow(rng(), 1.3) * 0.68;
      this.starR[k] = 1.6 + rng() * 2.2;
      this.starA[k] = 0.12 + rng() * 0.24;
      this.starS[k] = 0.5 + rng() * 1.4;
      this.starP[k] = rng() * TAU;
    }
    this.starCount = 0;

    this.buf = null;
    this.bctx = null;
    this.bw = 0;
    this.bh = 0;
    this.baseGrad = null;
    this.skyGlow = null;
    this.horizonGlow = null;
    this.horizon = null;
    this.vignette = null;
    this.phase = 0;
    this.lift = 0;
    this.shimmer = 0;
  }

  AuroraVeil.prototype._build = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var i, g;

    this.bw = Math.max(64, Math.round(w / DOWNSCALE));
    this.bh = Math.max(36, Math.round(h / DOWNSCALE));
    this.buf = U.createCanvas(this.bw, this.bh);
    this.bctx = this.buf.getContext('2d');
    this.bctx.setTransform(this.bw / w, 0, 0, this.bh / h, 0, 0);

    // 列数随画质密度缩放；后层更少更柔
    for (i = 0; i < LAYERS.length; i++) {
      var cols = Math.round(120 * env.density * LAYERS[i].detail);
      this.cols[i] = cols < 24 ? 24 : cols > MAX_COLS ? MAX_COLS : cols;
    }
    this.starCount = Math.min(MAX_STARS, Math.round(46 * env.density));

    g = this.bctx.createLinearGradient(0, 0, 0, h);
    g.addColorStop(0, BASE_TOP);
    g.addColorStop(0.55, BASE);
    g.addColorStop(1, BASE_BOTTOM);
    this.baseGrad = g;

    g = this.bctx.createRadialGradient(w * 0.5, h * 0.34, 0, w * 0.5, h * 0.34, unit * 0.8);
    g.addColorStop(0, U.rgba('#1f6f6b', 0.17));
    g.addColorStop(1, U.rgba('#1f6f6b', 0));
    this.skyGlow = g;

    // 地平线上方一线极淡的远光
    g = this.bctx.createLinearGradient(0, h * 0.5, 0, h);
    g.addColorStop(0, U.rgba('#1f6f6b', 0));
    g.addColorStop(0.5, U.rgba('#1f6f6b', 0.11));
    g.addColorStop(1, U.rgba('#1f6f6b', 0));
    this.horizonGlow = g;

    // 地平线：底部一道极淡的深色过渡
    g = this.bctx.createLinearGradient(0, h * 0.6, 0, h);
    g.addColorStop(0, 'rgba(2,8,12,0)');
    g.addColorStop(1, 'rgba(2,8,12,0.72)');
    this.horizon = g;

    this.vignette = null;
  };

  AuroraVeil.prototype.init = function (env) {
    this._build(env);
  };

  AuroraVeil.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  AuroraVeil.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var bctx = this.bctx;
    var i, k, R;

    /* 1) 平滑后的调制量 */
    this.phase += dt * (0.6 + audio.mid * 0.48);
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 11 : 2.6, dt);
    this.shimmer = U.damp(this.shimmer, audio.treble, 6, dt);

    /* 2) 离屏缓冲：夜空基底 + 天顶柔光 + 远光 */
    bctx.globalCompositeOperation = 'source-over';
    bctx.globalAlpha = 1;
    bctx.fillStyle = this.baseGrad;
    bctx.fillRect(0, 0, w, h);
    bctx.globalCompositeOperation = 'screen';
    bctx.fillStyle = this.skyGlow;
    bctx.fillRect(0, 0, w, h);
    bctx.fillStyle = this.horizonGlow;
    bctx.fillRect(0, h * 0.5, w, h * 0.5);

    /* 3) 帷幕：逐列 drawImage 光柱贴图 */
    // 列数越少（低画质），相邻光柱的高差越明显，适当收窄起伏幅度以免出现横向台阶
    var amp = unit * 0.085 * (0.8 + 0.4 * audio.mid) * (0.55 + 0.45 * env.density);
    var hMul = 0.82 + 0.36 * audio.bass;
    var jit = 0.05 + this.shimmer * 0.3;
    var peak = 0.68; // 贴图里最亮的位置（占贴图高度比例）
    for (i = 0; i < LAYERS.length; i++) {
      R = LAYERS[i];
      var n = this.noise[i];
      var tex = this.tex[i];
      var cols = this.cols[i];
      var step = w / cols;
      var dw = step * 3;
      var dh = R.height * h * hMul;
      var base = R.alpha * (1 + this.lift * 0.18);
      var sOff = this.phase * R.speed;
      var cb = this.colB[i];
      var cj = this.colJ[i];
      var cs = this.colS[i];
      var cp = this.colP[i];
      var bar = this.bar[i];

      for (k = 0; k < cols; k++) {
        var u = (k + 0.5) / cols;
        var edgeY = R.y * h + U.fbm1D(n, u * R.freq + sOff, 2) * amp;
        var a =
          base * (0.45 + 0.55 * cb[k]) * (1 + (cj[k] + 0.5 * Math.sin(t * cs[k] + cp[k])) * jit);
        if (a <= 0.004) continue;
        // 单层不透明度封顶 0.3
        bctx.globalAlpha = a > 0.3 ? 0.3 : a;
        bctx.drawImage(tex, bar[k] * BAR_W, 0, BAR_W, TEX_H, u * w - dw * 0.5, edgeY - dh * peak, dw, dh);
      }
    }

    /* 4) 放大到主画布（柔焦感的来源） */
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.buf, 0, 0, w, h);

    /* 5) 星点：极少量、低透明度，随高频微微闪烁 */
    ctx.globalCompositeOperation = 'lighter';
    var sn = this.starCount;
    for (k = 0; k < sn; k++) {
      var tw = 0.55 + 0.45 * Math.sin(t * this.starS[k] + this.starP[k]);
      var sa = this.starA[k] * tw * (0.75 + this.shimmer * 0.9);
      if (sa <= 0.01) continue;
      var sr = this.starR[k];
      ctx.globalAlpha = sa;
      ctx.drawImage(this.starSprite, this.starX[k] * w - sr, this.starY[k] * h - sr, sr * 2, sr * 2);
    }

    /* 6) 地平线与暗角 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.fillStyle = this.horizon;
    ctx.fillRect(0, h * 0.6, w, h * 0.4);

    if (!this.vignette) {
      var cx = w / 2;
      var cy = h * 0.46;
      var vr = Math.sqrt(w * w + h * h) * 0.62;
      this.vignette = ctx.createRadialGradient(cx, cy, vr * 0.38, cx, cy, vr);
      this.vignette.addColorStop(0, 'rgba(0,0,0,0)');
      this.vignette.addColorStop(1, 'rgba(0,4,8,0.46)');
    }
    ctx.fillStyle = this.vignette;
    ctx.fillRect(0, 0, w, h);
  };

  MV.registerEffect({
    id: 'aurora-veil',
    index: 3,
    name: '极光薄纱',
    nameEn: 'Aurora Veil',
    style: '极光薄纱 · 极地柔光',
    description:
      '五层柔和的极光帷幕沿缓慢起伏的下缘排布竖向柔光带，低饱和、低透明度，像一层层叠在夜空里的薄纱。' +
      '帷幕随低频伸缩、随中频起伏推进，竖纹随高频微微闪动，底部留一道极淡的地平线。',
    palette: ['#04121a', '#1f6f6b', '#3dffb0', '#2ad4d9', '#8a5cff'],
    reactivity: [
      '低频 → 帷幕高度',
      '中频 → 下缘起伏幅度与推进速度',
      '高频 → 竖纹微闪（逐列 alpha 抖动）',
      '节拍 → 平滑亮度脉冲'
    ],
    tech: [
      '预渲染「竖向渐变 + 细密竖纹 + 两侧渐隐」光柱贴图',
      '按列 drawImage 改变高度与透明度，不逐列创建渐变',
      '1/3 分辨率离屏缓冲 + 双线性放大，相邻光柱融成纱'
    ],
    create: function () {
      return new AuroraVeil();
    }
  });
})(window);
