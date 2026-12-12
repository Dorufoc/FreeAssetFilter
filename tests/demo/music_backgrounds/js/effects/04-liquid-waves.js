/*!
 * 效果 04 · 液态波纹 Liquid Waves
 * ---------------------------------------------------------------------------
 * 风格：静水微澜 / 层叠薄纱。
 * 视觉：七层由后向前叠置的半透明波浪带，每层是三个正弦叠加出的平滑填充路径，
 *       浪峰处只有一道极淡的柔光，层与层之间对比度很低，像平静的液面或层叠的薄纱。
 *       不描边、不做浪花造型。
 *
 * 音频联动（全部经过平滑，幅度克制）：
 *   频带区间 → 每层波幅（后层绑低频、前层绑高频）
 *   整体响度 → 波浪推进速度（×0.6 ~ ×1.8）
 *   节拍     → 平滑涌起（整体略微抬升 + 波幅略增，上升 11/s、回落 2.6/s）
 *   高频     → 浪峰处极淡的高光
 *
 * 实现要点：
 *   1. 每层 60 个采样点，用二次曲线（控制点取当前点、终点取中点）平滑成一条浪峰线；
 *   2. 填充用「浪峰处透明 → 略下方最亮 → 向下渐深」的竖向渐变，浪峰边缘自然变软；
 *   3. 全部图层画进 1/4 分辨率离屏缓冲后双线性放大，层间过渡更柔；
 *   4. 渐变对象在 resize 时缓存，每帧只算路径。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  var BASE_TOP = '#051520';
  var BASE = '#071a26';
  var BASE_BOTTOM = '#0a2434';
  var HIGHLIGHT = '#e8f7ff';

  var POINTS = 60; // 每层采样点数
  var DOWNSCALE = 4; // 离屏缓冲缩小倍数
  var TAU = Math.PI * 2;

  /**
   * 波浪层定义（数组顺序 = 由后向前）：
   *   y     浪峰线基准高度（占屏高比例）
   *   amp   波幅（占 env.unit 比例）
   *   k     三个正弦分量在整幅宽度上的周期数
   *   sp    三个分量的推进角速度（弧度/相位单位）
   *   ph    三个分量的初相位
   *   band  绑定的频带位置（0~1，后层低频、前层高频）
   *   c     浪峰附近的颜色；deep 向下的深色；a 浪峰附近的不透明度
   */
  var LAYERS = [
    { y: 0.26, amp: 0.050, k: [0.8, 1.7, 2.9], sp: [0.22, -0.16, 0.12], ph: [0.0, 1.3, 4.1], band: 0.03, c: '#0e3a52', deep: '#0a2a3d', a: 0.34 },
    { y: 0.35, amp: 0.046, k: [1.0, 2.1, 3.4], sp: [0.26, -0.19, 0.15], ph: [2.2, 0.4, 5.2], band: 0.16, c: '#0e3a52', deep: '#0a2a3d', a: 0.32 },
    { y: 0.44, amp: 0.042, k: [1.2, 2.5, 3.9], sp: [0.30, -0.22, 0.18], ph: [4.4, 3.1, 0.7], band: 0.30, c: '#1c6e8c', deep: '#0e3a52', a: 0.28 },
    { y: 0.53, amp: 0.038, k: [1.4, 2.9, 4.4], sp: [0.34, -0.25, 0.21], ph: [1.1, 5.5, 2.6], band: 0.44, c: '#1c6e8c', deep: '#0e3a52', a: 0.26 },
    { y: 0.62, amp: 0.034, k: [1.6, 3.3, 4.9], sp: [0.38, -0.28, 0.24], ph: [3.3, 1.9, 0.2], band: 0.58, c: '#1c6e8c', deep: '#0e3a52', a: 0.24 },
    { y: 0.72, amp: 0.030, k: [1.8, 3.7, 5.4], sp: [0.42, -0.31, 0.27], ph: [5.0, 4.4, 3.7], band: 0.72, c: '#7fd6d0', deep: '#1c6e8c', a: 0.20 },
    { y: 0.82, amp: 0.026, k: [2.0, 4.1, 5.9], sp: [0.46, -0.34, 0.30], ph: [0.6, 2.8, 1.5], band: 0.86, c: '#7fd6d0', deep: '#1c6e8c', a: 0.18 }
  ];

  /** 从左到右画一条平滑曲线（不闭合）。 */
  function traceLine(ctx, ys, n, x0, step) {
    var k, xa, ya, xb, yb;
    ctx.moveTo(x0, ys[0]);
    for (k = 1; k < n - 1; k++) {
      xa = x0 + k * step;
      ya = ys[k];
      xb = xa + step;
      yb = ys[k + 1];
      ctx.quadraticCurveTo(xa, ya, (xa + xb) * 0.5, (ya + yb) * 0.5);
    }
    ctx.lineTo(x0 + (n - 1) * step, ys[n - 1]);
  }

  /** 从右到左画一条平滑曲线（接在 traceLine 之后，用于围成高光带）。 */
  function traceLineBack(ctx, ys, n, x0, step) {
    var k, xa, ya, xb, yb;
    ctx.lineTo(x0 + (n - 1) * step, ys[n - 1]);
    for (k = n - 2; k > 0; k--) {
      xa = x0 + k * step;
      ya = ys[k];
      xb = xa - step;
      yb = ys[k - 1];
      ctx.quadraticCurveTo(xa, ya, (xa + xb) * 0.5, (ya + yb) * 0.5);
    }
    ctx.lineTo(x0, ys[0]);
  }

  /**
   * @constructor
   */
  function LiquidWaves() {
    this.crest = []; // 每层的浪峰线
    this.glint = []; // 每层高光带的下缘
    for (var i = 0; i < LAYERS.length; i++) {
      this.crest.push(new Float32Array(POINTS));
      this.glint.push(new Float32Array(POINTS));
    }
    this.buf = null;
    this.bctx = null;
    this.bw = 0;
    this.bh = 0;
    this.baseGrad = null;
    this.topGlow = null;
    this.grads = [];
    this.vignette = null;
    this.phase = 0; // 推进相位（累积量，速度随响度变化）
    this.swell = 0; // 节拍涌起（平滑后）
    this.shimmer = 0; // 高光强度（平滑后的高频）
  }

  LiquidWaves.prototype._build = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var i, g, R;

    this.bw = Math.max(64, Math.round(w / DOWNSCALE));
    this.bh = Math.max(36, Math.round(h / DOWNSCALE));
    this.buf = U.createCanvas(this.bw, this.bh);
    this.bctx = this.buf.getContext('2d');
    this.bctx.setTransform(this.bw / w, 0, 0, this.bh / h, 0, 0);

    g = this.bctx.createLinearGradient(0, 0, 0, h);
    g.addColorStop(0, BASE_TOP);
    g.addColorStop(0.5, BASE);
    g.addColorStop(1, BASE_BOTTOM);
    this.baseGrad = g;

    // 顶部一团极淡的柔光，避免浪峰线以上显得空
    g = this.bctx.createRadialGradient(w * 0.5, h * 0.06, 0, w * 0.5, h * 0.06, unit * 0.95);
    g.addColorStop(0, U.rgba('#1c6e8c', 0.22));
    g.addColorStop(1, U.rgba('#1c6e8c', 0));
    this.topGlow = g;

    // 每层一条竖向渐变：从最高浪峰处（透明）到略下方最亮，再向下渐深
    this.grads = [];
    for (i = 0; i < LAYERS.length; i++) {
      R = LAYERS[i];
      var top = R.y * h - R.amp * unit * 1.2;
      g = this.bctx.createLinearGradient(0, top, 0, h);
      g.addColorStop(0, U.rgba(R.c, 0));
      g.addColorStop(0.11, U.rgba(R.c, R.a));
      g.addColorStop(0.58, U.rgba(R.deep, R.a * 0.78));
      g.addColorStop(1, U.rgba(R.deep, R.a * 0.9));
      this.grads.push(g);
    }

    this.vignette = null;
  };

  LiquidWaves.prototype.init = function (env) {
    this._build(env);
  };

  LiquidWaves.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  LiquidWaves.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var bctx = this.bctx;
    var i, k, R;

    /* 1) 平滑后的调制量 */
    this.phase += dt * (0.6 + audio.level * 0.48);
    this.swell = U.damp(this.swell, audio.beat ? 1 : 0, audio.beat ? 11 : 2.6, dt);
    this.shimmer = U.damp(this.shimmer, audio.treble, 6, dt);

    /* 2) 离屏缓冲：基底 + 顶部柔光 */
    bctx.globalCompositeOperation = 'source-over';
    bctx.globalAlpha = 1;
    bctx.fillStyle = this.baseGrad;
    bctx.fillRect(0, 0, w, h);
    bctx.fillStyle = this.topGlow;
    bctx.fillRect(0, 0, w, h);

    /* 3) 逐层画波浪带（由后向前） */
    var x0 = -w * 0.02;
    var span = w * 1.04;
    var step = span / (POINTS - 1);
    var hlAlpha = 0.02 + this.shimmer * 0.06;
    hlAlpha = Math.round(hlAlpha * 50) / 50;
    var glintStyle = U.rgba(HIGHLIGHT, hlAlpha);
    var glintW = unit * 0.012;

    for (i = 0; i < LAYERS.length; i++) {
      R = LAYERS[i];
      var crest = this.crest[i];
      var glint = this.glint[i];
      var A = R.amp * unit * (0.8 + 0.4 * audio.sampleBands(R.band)) * (1 + this.swell * 0.18);
      var baseY = R.y * h - this.swell * unit * 0.012;
      var k1 = R.k[0] * TAU;
      var k2 = R.k[1] * TAU;
      var k3 = R.k[2] * TAU;
      var p1 = this.phase * R.sp[0] + R.ph[0];
      var p2 = this.phase * R.sp[1] + R.ph[1];
      var p3 = this.phase * R.sp[2] + R.ph[2];

      for (k = 0; k < POINTS; k++) {
        var u = k / (POINTS - 1);
        var d =
          0.55 * Math.sin(u * k1 + p1) +
          0.3 * Math.sin(u * k2 + p2) +
          0.15 * Math.sin(u * k3 + p3);
        var y = baseY + d * A;
        crest[k] = y;
        // 高光带：浪峰（向上凸起）处更宽，浪谷处收窄
        glint[k] = y + glintW * (0.3 + 0.7 * (d < 0 ? -d : 0));
      }

      // 带体：从浪峰线一直填到画面底部
      bctx.beginPath();
      traceLine(bctx, crest, POINTS, x0, step);
      bctx.lineTo(x0 + span, h);
      bctx.lineTo(x0, h);
      bctx.closePath();
      bctx.fillStyle = this.grads[i];
      bctx.fill();

      // 浪峰高光：极淡的一层亮色，只在高频出现时略微显现
      if (hlAlpha > 0.015) {
        bctx.beginPath();
        traceLine(bctx, crest, POINTS, x0, step);
        traceLineBack(bctx, glint, POINTS, x0, step);
        bctx.closePath();
        bctx.fillStyle = glintStyle;
        bctx.fill();
      }
    }

    /* 4) 放大到主画布（柔焦感的来源） */
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.buf, 0, 0, w, h);

    /* 5) 暗角：把视线收向画面中部 */
    if (!this.vignette) {
      var cx = w / 2;
      var cy = h * 0.5;
      var vr = Math.sqrt(w * w + h * h) * 0.62;
      this.vignette = ctx.createRadialGradient(cx, cy, vr * 0.38, cx, cy, vr);
      this.vignette.addColorStop(0, 'rgba(0,0,0,0)');
      this.vignette.addColorStop(1, 'rgba(1,8,14,0.5)');
    }
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.fillStyle = this.vignette;
    ctx.fillRect(0, 0, w, h);
  };

  MV.registerEffect({
    id: 'liquid-waves',
    index: 4,
    name: '液态波纹',
    nameEn: 'Liquid Waves',
    style: '液态波纹 · 静水微澜',
    description:
      '七层由后向前叠置的半透明波浪带，每层都是三个正弦叠加出的平滑填充，层与层之间对比度很低，' +
      '像平静的液面或层叠的薄纱。后层跟随低频、前层跟随高频，浪峰处只有一道随高频显现的极淡高光。',
    palette: ['#071a26', '#0e3a52', '#1c6e8c', '#7fd6d0', '#e8f7ff'],
    reactivity: [
      '频带区间 → 每层波幅（后层低频、前层高频）',
      '整体响度 → 波浪推进速度',
      '节拍 → 平滑涌起（整体略微抬升）',
      '高频 → 浪峰处极淡的高光'
    ],
    tech: [
      '每层 60 个采样点 + 二次曲线平滑成浪峰线',
      '竖向渐变「浪峰透明 → 略下方最亮 → 向下渐深」',
      '1/4 分辨率离屏缓冲 + 双线性放大，层间过渡更柔'
    ],
    create: function () {
      return new LiquidWaves();
    }
  });
})(window);
