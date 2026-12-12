/*!
 * 效果 02 · 丝绸光带 Silk Ribbons
 * ---------------------------------------------------------------------------
 * 风格：被风拂动的丝绸飘带 / 粉彩柔光。
 * 视觉：五条横贯画面的半透明飘带，每条由上下两条平滑边缘围成，两端收尖；
 *       粉彩渐变在深紫蓝基底上互相渗透，上缘有一道极细的微光。
 *       没有硬边与高频细节，像一层层被风托起的薄绸。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   波形历史 → 飘带形状（环形缓冲保存最近 90 帧波形，经「时间 × 频率」邻域平均
 *              与阻尼后驱动中心线，绝不逐帧抖动）
 *   频带     → 每条飘带的起伏振幅（各绑一个频带，自上而下由低到高）
 *   节拍     → 平滑后的带厚膨胀（上升 11/s、回落 2.6/s）
 *   高频     → 飘带上缘的微光强度
 *   整体响度 → 飘带漂移速度
 *
 * 实现要点：
 *   1. 波形历史用 U.createRingBuffer 缓存，读取时在行（时间）与列（频率）两个
 *      方向做邻域平均，只保留大尺度起伏；
 *   2. 飘带先画进 1/3 分辨率离屏缓冲（screen 混合），再双线性放大，边缘自然柔化；
 *   3. 横向渐变与丝绸高光渐变在 resize 时缓存，每帧只改 globalAlpha。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  var BASE = '#12122a';
  var POINTS = 44; // 每条飘带的采样点数
  var HIST_ROWS = 90; // 波形历史行数
  var WAVE_COLS = 256; // 与 audio.wave 等长
  var DOWNSCALE = 3; // 离屏缓冲缩小倍数

  /**
   * 飘带定义：
   *   y      中心线基准高度（占屏高比例）
   *   thick  最大带厚（占 env.unit 比例）
   *   x0/x1  左右端点（占屏宽比例，略微出屏，让收尖处显得自然）
   *   slope  中心线倾斜（占屏高比例，左→右）
   *   row    读取波形历史的行偏移（越大越「旧」，让各条飘带有先后次序）
   *   band   绑定的频带位置（0~1）
   *   c      横向渐变三色（左 / 中 / 右）
   *   amp    起伏振幅（占 env.unit 比例）
   *   speed  漂移速度（噪声坐标推进速率）
   */
  var RIBBONS = [
    { y: 0.15, thick: 0.058, x0: 0.02, x1: 0.98, slope: 0.045, row: 4, band: 0.08, c: ['#bde0fe', '#cdb4db', '#9bf6ff'], seed: 21, amp: 0.040, speed: 0.17 },
    { y: 0.32, thick: 0.074, x0: 0.07, x1: 1.02, slope: -0.035, row: 22, band: 0.26, c: ['#ffafcc', '#cdb4db', '#bde0fe'], seed: 37, amp: 0.046, speed: 0.14 },
    { y: 0.50, thick: 0.086, x0: -0.02, x1: 0.93, slope: 0.030, row: 40, band: 0.45, c: ['#cdb4db', '#ffafcc', '#9bf6ff'], seed: 53, amp: 0.050, speed: 0.12 },
    { y: 0.68, thick: 0.075, x0: 0.05, x1: 0.99, slope: -0.045, row: 58, band: 0.64, c: ['#9bf6ff', '#bde0fe', '#cdb4db'], seed: 69, amp: 0.046, speed: 0.15 },
    { y: 0.86, thick: 0.062, x0: -0.03, x1: 0.95, slope: 0.035, row: 74, band: 0.84, c: ['#ffafcc', '#9bf6ff', '#bde0fe'], seed: 85, amp: 0.040, speed: 0.18 }
  ];

  /** 沿一条边缘（sign=-1 上缘，+1 下缘）从左到右画平滑曲线。 */
  function traceEdge(ctx, cy, ht, n, x0, step, scale, sign) {
    var k, xa, ya, xb, yb;
    ctx.moveTo(x0, cy[0] + sign * ht[0] * scale);
    for (k = 1; k < n - 1; k++) {
      xa = x0 + k * step;
      ya = cy[k] + sign * ht[k] * scale;
      xb = xa + step;
      yb = cy[k + 1] + sign * ht[k + 1] * scale;
      ctx.quadraticCurveTo(xa, ya, (xa + xb) * 0.5, (ya + yb) * 0.5);
    }
    ctx.lineTo(x0 + (n - 1) * step, cy[n - 1] + sign * ht[n - 1] * scale);
  }

  /** 同 traceEdge，但方向为从右到左（用于围成高光带）。 */
  function traceEdgeBack(ctx, cy, ht, n, x0, step, scale, sign) {
    var k, xa, ya, xb, yb;
    ctx.lineTo(x0 + (n - 1) * step, cy[n - 1] + sign * ht[n - 1] * scale);
    for (k = n - 2; k > 0; k--) {
      xa = x0 + k * step;
      ya = cy[k] + sign * ht[k] * scale;
      xb = xa - step;
      yb = cy[k - 1] + sign * ht[k - 1] * scale;
      ctx.quadraticCurveTo(xa, ya, (xa + xb) * 0.5, (ya + yb) * 0.5);
    }
    ctx.lineTo(x0, cy[0] + sign * ht[0] * scale);
  }

  /** 上下两条边缘围成一条闭合的飘带。 */
  function traceBand(ctx, cy, ht, n, x0, step, scale) {
    var k, xa, ya, xb, yb;
    traceEdge(ctx, cy, ht, n, x0, step, scale, -1);
    ctx.lineTo(x0 + (n - 1) * step, cy[n - 1] + ht[n - 1] * scale);
    for (k = n - 2; k > 0; k--) {
      xa = x0 + k * step;
      ya = cy[k] + ht[k] * scale;
      xb = xa - step;
      yb = cy[k - 1] + ht[k - 1] * scale;
      ctx.quadraticCurveTo(xa, ya, (xa + xb) * 0.5, (ya + yb) * 0.5);
    }
    ctx.lineTo(x0, cy[0] + ht[0] * scale);
    ctx.closePath();
  }

  /**
   * @constructor
   */
  function SilkRibbons() {
    this.hist = U.createRingBuffer(HIST_ROWS, WAVE_COLS);
    this.disp = []; // 每条飘带的波形位移（已阻尼）
    this.cy = []; // 每条飘带的中心线（CSS 像素）
    this.ht = []; // 每条飘带的半厚（CSS 像素）
    this.noise = [];
    for (var i = 0; i < RIBBONS.length; i++) {
      this.disp.push(new Float32Array(POINTS));
      this.cy.push(new Float32Array(POINTS));
      this.ht.push(new Float32Array(POINTS));
      this.noise.push(U.createNoise1D(RIBBONS[i].seed));
    }
    this.buf = null;
    this.bctx = null;
    this.bw = 0;
    this.bh = 0;
    this.grads = []; // 横向粉彩渐变
    this.sheens = []; // 丝绸高光渐变
    this.glows = []; // 基底上的两团极淡柔光
    this.vignette = null;
    this.phase = 0; // 漂移相位（累积量，速度随响度变化）
    this.lift = 0; // 节拍膨胀（平滑后）
    this.shimmer = 0; // 边缘微光（平滑后的高频）
  }

  SilkRibbons.prototype._build = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var i, R, g;

    this.bw = Math.max(64, Math.round(w / DOWNSCALE));
    this.bh = Math.max(36, Math.round(h / DOWNSCALE));
    this.buf = U.createCanvas(this.bw, this.bh);
    this.bctx = this.buf.getContext('2d');
    this.bctx.setTransform(this.bw / w, 0, 0, this.bh / h, 0, 0);

    this.grads = [];
    this.sheens = [];
    for (i = 0; i < RIBBONS.length; i++) {
      R = RIBBONS[i];
      g = this.bctx.createLinearGradient(R.x0 * w, 0, R.x1 * w, 0);
      g.addColorStop(0, U.rgba(R.c[0], 1));
      g.addColorStop(0.5, U.rgba(R.c[1], 1));
      g.addColorStop(1, U.rgba(R.c[2], 1));
      this.grads.push(g);

      var top = R.y * h - R.thick * unit;
      g = this.bctx.createLinearGradient(0, top, 0, top + R.thick * unit * 2);
      g.addColorStop(0, 'rgba(255,255,255,0.16)');
      g.addColorStop(0.32, 'rgba(255,255,255,0.03)');
      g.addColorStop(0.68, 'rgba(255,255,255,0)');
      g.addColorStop(1, 'rgba(255,255,255,0.08)');
      this.sheens.push(g);
    }

    // 基底柔光：让飘带之外的地方也有层次，避免出现空带
    this.glows = [];
    g = this.bctx.createRadialGradient(w * 0.22, h * 0.1, 0, w * 0.22, h * 0.1, unit * 0.95);
    g.addColorStop(0, U.rgba('#cdb4db', 0.13));
    g.addColorStop(1, U.rgba('#cdb4db', 0));
    this.glows.push(g);
    g = this.bctx.createRadialGradient(w * 0.8, h * 0.92, 0, w * 0.8, h * 0.92, unit * 0.95);
    g.addColorStop(0, U.rgba('#9bf6ff', 0.11));
    g.addColorStop(1, U.rgba('#9bf6ff', 0));
    this.glows.push(g);

    this.vignette = null;
  };

  SilkRibbons.prototype.init = function (env) {
    this._build(env);
  };

  SilkRibbons.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  SilkRibbons.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var bctx = this.bctx;
    var hist = this.hist;
    var i, k, R, cy, ht, disp, noise;

    /* 1) 平滑后的调制量 */
    this.phase += dt * (0.62 + audio.level * 0.5);
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 11 : 2.6, dt);
    this.shimmer = U.damp(this.shimmer, audio.treble, 6, dt);
    hist.push(audio.wave);

    /* 2) 中心线与半厚：波形历史 → 位移目标（邻域平均），再阻尼到当前值 */
    var swell = 1 + this.lift * 0.2;
    for (i = 0; i < RIBBONS.length; i++) {
      R = RIBBONS[i];
      cy = this.cy[i];
      ht = this.ht[i];
      disp = this.disp[i];
      noise = this.noise[i];
      var amp = R.amp * unit * (0.8 + 0.4 * audio.sampleBands(R.band));
      var x0 = R.x0 * w;
      var step = ((R.x1 - R.x0) * w) / (POINTS - 1);
      var drift = this.phase * R.speed;
      var half = R.thick * unit * 0.5 * swell;

      for (k = 0; k < POINTS; k++) {
        var u = k / (POINTS - 1);
        var ci = (u * (WAVE_COLS - 1) + 0.5) | 0; // 环形缓冲只能按整数下标读取
        var acc = 0;
        for (var r = 0; r < 3; r++) {
          var rr = R.row + r * 3;
          for (var c = -3; c <= 3; c++) {
            var cc = ci + c * 8;
            acc += hist.get(rr, cc < 0 ? 0 : cc > 255 ? 255 : cc);
          }
        }
        var target = (acc / 21) * amp * 9;
        if (target > amp * 1.3) target = amp * 1.3;
        else if (target < -amp * 1.3) target = -amp * 1.3;
        disp[k] = U.damp(disp[k], target, 4.5, dt);

        // 中心线：基准 + 倾斜 + 缓慢漂移 + 波形位移
        cy[k] =
          (R.y + (u - 0.5) * R.slope) * h +
          noise(u * 1.7 + drift + 7.3) * unit * R.amp * 2.2 +
          noise(u * 3.9 - drift * 1.6) * unit * R.amp * 0.7 +
          disp[k];
        // 半厚：两端收尖 + 丝绸褶皱 + 节拍膨胀
        var taper = Math.pow(Math.sin(Math.PI * u), 0.72);
        var fold = 0.7 + 0.42 * (noise(u * 2.6 + drift * 0.7 + 3.1) * 0.5 + 0.5);
        ht[k] = half * taper * fold;
      }
    }

    /* 3) 离屏缓冲：基底 + 柔光 + 飘带（screen 混合，互相渗透而不过曝） */
    bctx.globalCompositeOperation = 'source-over';
    bctx.globalAlpha = 1;
    bctx.fillStyle = BASE;
    bctx.fillRect(0, 0, w, h);

    bctx.globalCompositeOperation = 'screen';
    bctx.fillStyle = this.glows[0];
    bctx.fillRect(0, 0, w, h);
    bctx.fillStyle = this.glows[1];
    bctx.fillRect(0, 0, w, h);

    for (i = 0; i < RIBBONS.length; i++) {
      R = RIBBONS[i];
      cy = this.cy[i];
      ht = this.ht[i];
      var rx0 = R.x0 * w;
      var rstep = ((R.x1 - R.x0) * w) / (POINTS - 1);

      // 光晕：更宽、更淡，让带体边缘融进背景
      bctx.beginPath();
      traceBand(bctx, cy, ht, POINTS, rx0, rstep, 1.85);
      bctx.globalAlpha = 0.1;
      bctx.fillStyle = this.grads[i];
      bctx.fill();

      // 带体
      bctx.beginPath();
      traceBand(bctx, cy, ht, POINTS, rx0, rstep, 1);
      bctx.globalAlpha = 0.27;
      bctx.fillStyle = this.grads[i];
      bctx.fill();

      // 丝绸高光：自上而下的一层极淡白
      bctx.globalAlpha = 0.55;
      bctx.fillStyle = this.sheens[i];
      bctx.fill();

      // 上缘内侧的亮带：跟着飘带形状走，像被光扫过的绸面
      bctx.beginPath();
      traceEdge(bctx, cy, ht, POINTS, rx0, rstep, 1, -1);
      traceEdgeBack(bctx, cy, ht, POINTS, rx0, rstep, 0.45, -1);
      bctx.closePath();
      bctx.globalAlpha = 0.1;
      bctx.fillStyle = this.grads[i];
      bctx.fill();
    }

    /* 4) 放大到主画布（柔焦感的来源） */
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.buf, 0, 0, w, h);

    /* 5) 边缘微光：上缘一道极细的亮线，强度跟随高频 */
    ctx.globalCompositeOperation = 'lighter';
    ctx.lineWidth = 1.1;
    ctx.lineJoin = 'round';
    for (i = 0; i < RIBBONS.length; i++) {
      R = RIBBONS[i];
      var a = 0.05 + this.shimmer * 0.2;
      a = Math.round(a * 50) / 50;
      ctx.strokeStyle = U.rgba(R.c[0], a);
      ctx.beginPath();
      traceEdge(ctx, this.cy[i], this.ht[i], POINTS, R.x0 * w, ((R.x1 - R.x0) * w) / (POINTS - 1), 1, -1);
      ctx.stroke();
    }

    /* 6) 暗角：把视线收向画面中部 */
    if (!this.vignette) {
      var cx = w / 2;
      var cyv = h * 0.5;
      var vr = Math.sqrt(w * w + h * h) * 0.6;
      this.vignette = ctx.createRadialGradient(cx, cyv, vr * 0.4, cx, cyv, vr);
      this.vignette.addColorStop(0, 'rgba(0,0,0,0)');
      this.vignette.addColorStop(1, 'rgba(3,3,12,0.5)');
    }
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.fillStyle = this.vignette;
    ctx.fillRect(0, 0, w, h);
  };

  MV.registerEffect({
    id: 'silk-ribbons',
    index: 2,
    name: '丝绸光带',
    nameEn: 'Silk Ribbons',
    style: '丝绸光带 · 柔光飘带',
    description:
      '五条横贯画面的半透明飘带在深紫蓝基底上缓慢流动，两端收尖，粉彩渐变互相渗透，' +
      '像被风拂动的丝绸。飘带形状取自波形历史，带厚随节拍轻微膨胀，上缘有一道随高频闪烁的微光。',
    palette: ['#12122a', '#ffafcc', '#bde0fe', '#cdb4db', '#9bf6ff'],
    reactivity: [
      '波形历史 → 飘带中心线形状',
      '频带 → 每条飘带的起伏振幅',
      '节拍 → 平滑后的带厚膨胀',
      '高频 → 上缘微光强度',
      '整体响度 → 飘带漂移速度'
    ],
    tech: [
      '环形缓冲保存 90 帧波形，行列双向邻域平均 + 阻尼',
      '1/3 分辨率离屏缓冲 + screen 混合 + 双线性放大',
      '渐变对象在 resize 时缓存，每帧只改 globalAlpha'
    ],
    create: function () {
      return new SilkRibbons();
    }
  });
})(window);
