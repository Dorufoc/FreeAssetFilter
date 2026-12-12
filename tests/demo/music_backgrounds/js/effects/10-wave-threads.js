/*!
 * MusicViz — 效果 10 · 声波丝线 Wave Threads
 * ---------------------------------------------------------------------------
 * 风格：琴弦共振 / 极简丝线。
 * 视觉：九到十二根横贯画面的极细水平丝线，像一束被轻轻拨动的琴弦。每根丝线由
 *       「缓慢驻波 + 波形历史 + 节拍拨弦」三部分叠加出位移，两端收束到一条窄带上，
 *       中间微亮、两端淡出；整体极简，底层只有两团极淡的紫蓝雾。
 *
 * 音频联动（全部平滑，幅度克制）：
 *   波形历史 wave → 丝线位移（环形缓冲每帧压入一次降采样波形，越靠外的丝线读越旧的一帧）
 *   频带 bandsSmooth → 每根丝的振幅（中间取低频、两侧取高频）
 *   节拍 beat → 经指数平滑后的「拨弦」阻尼振荡（上升 ≤ 12/s、回落 ≤ 3/s）
 *   高频 treble → 丝线亮度
 *
 * 实现要点：
 *   1. 波形先用环形缓冲存成 48 列的历史，每根丝线取一行并线性插值，天然形成「涟漪」；
 *   2. 每根丝线是一条二次曲线（采样点 120 个，中点平滑），避免折线感；
 *   3. 三种色调各缓存一条横向渐变（两端淡出、中间微亮），辉光用双遍描边；
 *   4. 丝线数量随 env.density 在 9~12 之间变化，背景雾预渲染成低分辨率图。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#0d0b14';
  var C_VIOLET = '#c9b8ff';
  var C_BLUE = '#8fd3ff';
  var C_PINK = '#ffd6e8';
  var TINTS = [C_VIOLET, C_BLUE, C_PINK];

  var COLS = 48; // 波形历史的列数
  var SEGMENTS = 120; // 每根丝线的采样点数
  var MAX_THREADS = 12;
  var DOWNSCALE = 8;

  /**
   * @constructor
   */
  function WaveThreads() {
    this.rng = U.createRng(1010);
    this.w = 0;
    this.h = 0;
    this.count = 0;
    this.hist = null; // 波形历史环形缓冲
    this.scratch = new Float32Array(COLS);

    this.offsets = new Float32Array(MAX_THREADS); // -1..1，丝线在束中的相对位置
    this.rows = new Int32Array(MAX_THREADS); // 读取的历史行
    this.harm = new Float32Array(MAX_THREADS); // 驻波阶数
    this.phase = new Float32Array(MAX_THREADS);
    this.pluckPhase = new Float32Array(MAX_THREADS);
    this.pluckMode = new Float32Array(MAX_THREADS);
    this.tint = new Uint8Array(MAX_THREADS);

    this.xs = new Float32Array(SEGMENTS + 1);
    this.ys = new Float32Array(SEGMENTS + 1);

    this.bg = null;
    this.grads = null; // 三种色调的横向渐变
    this.clock = 0; // 驻波相位累计
    this.pluck = 0; // 拨弦包络（平滑后）
  }

  /** 预渲染背景：基底 + 两团极淡的雾 + 暗角。 */
  WaveThreads.prototype._buildBackground = function (env) {
    var bw = Math.max(32, Math.round(env.width / DOWNSCALE));
    var bh = Math.max(18, Math.round(env.height / DOWNSCALE));
    var canvas = U.createCanvas(bw, bh);
    var g = canvas.getContext('2d');
    var diag = Math.sqrt(bw * bw + bh * bh);

    g.fillStyle = BASE;
    g.fillRect(0, 0, bw, bh);

    g.globalCompositeOperation = 'screen';
    var glows = [
      { c: '#2a1f4a', x: 0.3, y: 0.42, r: 0.62, a: 0.5 },
      { c: '#14304a', x: 0.72, y: 0.6, r: 0.58, a: 0.46 },
      { c: '#3a2038', x: 0.5, y: 0.86, r: 0.44, a: 0.3 }
    ];
    for (var i = 0; i < glows.length; i++) {
      var b = glows[i];
      var grad = g.createRadialGradient(b.x * bw, b.y * bh, 0, b.x * bw, b.y * bh, diag * b.r * 0.5);
      grad.addColorStop(0, U.rgba(b.c, b.a));
      grad.addColorStop(0.5, U.rgba(b.c, b.a * 0.5));
      grad.addColorStop(1, U.rgba(b.c, 0));
      g.fillStyle = grad;
      g.fillRect(0, 0, bw, bh);
    }

    g.globalCompositeOperation = 'source-over';
    var vg = g.createRadialGradient(bw * 0.5, bh * 0.5, diag * 0.22, bw * 0.5, bh * 0.5, diag * 0.64);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,0.52)');
    g.fillStyle = vg;
    g.fillRect(0, 0, bw, bh);

    this.bg = canvas;
  };

  WaveThreads.prototype._build = function (env) {
    this.w = env.width;
    this.h = env.height;
    var count = U.clamp(Math.round(9 + 3 * env.density), 9, 12);
    this.count = count;
    this.hist = U.createRingBuffer(count * 2 + 2, COLS);

    var mid = (count - 1) * 0.5;
    for (var i = 0; i < count; i++) {
      this.offsets[i] = count > 1 ? (i - mid) / mid : 0;
      // 越靠外的丝线读越旧的一帧，形成从中间向两侧扩散的涟漪
      this.rows[i] = Math.floor(Math.abs(i - mid) * 2) + (i > mid ? 1 : 0);
      this.harm[i] = 1 + ((i * 2) % 3);
      this.phase[i] = this.rng() * TAU;
      this.pluckPhase[i] = this.rng() * TAU;
      this.pluckMode[i] = 1 + Math.floor(this.rng() * 3);
      this.tint[i] = i % 3;
    }

    this._buildBackground(env);
    this.grads = null; // 渐变与主画布绑定，尺寸变化后重建
  };

  WaveThreads.prototype.init = function (env) {
    this._build(env);
  };

  WaveThreads.prototype.resize = function (env) {
    this._build(env);
  };

  /** 首次渲染时创建三条横向渐变：两端淡出、中间微亮。 */
  WaveThreads.prototype._ensureGradients = function (ctx) {
    if (this.grads) return;
    var w = this.w;
    this.grads = [];
    for (var c = 0; c < TINTS.length; c++) {
      var g = ctx.createLinearGradient(0, 0, w, 0);
      g.addColorStop(0, U.rgba(TINTS[c], 0));
      g.addColorStop(0.16, U.rgba(TINTS[c], 0.3));
      g.addColorStop(0.5, U.rgba(TINTS[c], 1));
      g.addColorStop(0.84, U.rgba(TINTS[c], 0.3));
      g.addColorStop(1, U.rgba(TINTS[c], 0));
      this.grads.push(g);
    }
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  WaveThreads.prototype.render = function (ctx, env, audio, t, dt) {
    var w = this.w;
    var h = this.h;
    var count = this.count;
    var hist = this.hist;
    var xs = this.xs;
    var ys = this.ys;
    var i;
    var k;

    this._ensureGradients(ctx);

    /* 1) 波形历史：每帧压入一次降采样后的波形 */
    var wave = audio.wave;
    var per = Math.floor(wave.length / COLS);
    var sc = this.scratch;
    for (k = 0; k < COLS; k++) {
      var sum = 0;
      for (var m = 0; m < per; m++) sum += wave[k * per + m];
      sc[k] = sum / per;
    }
    hist.push(sc);

    /* 2) 平滑后的调制量 */
    this.pluck = U.damp(this.pluck, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.clock += dt;
    var pluck = this.pluck;
    var treble = audio.treble;
    var cy = h * 0.5 + Math.sin(t * 0.21) * h * 0.012;
    var spread = h * 0.34;

    /* 3) 背景 */
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.bg, 0, 0, w, h);

    /* 4) 两端的「琴码」：极淡的竖线，丝线在这里收束 */
    ctx.lineCap = 'round';
    ctx.strokeStyle = U.rgba(C_VIOLET, 0.13);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(w * 0.012, cy - spread * 0.36);
    ctx.lineTo(w * 0.012, cy + spread * 0.36);
    ctx.moveTo(w * 0.988, cy - spread * 0.36);
    ctx.lineTo(w * 0.988, cy + spread * 0.36);
    ctx.stroke();

    /* 5) 逐根丝线：先算位移点，再双遍描边 */
    var colMax = COLS - 1;
    for (i = 0; i < count; i++) {
      var off = this.offsets[i];
      var band = audio.sampleBands(1 - Math.abs(off)); // 中间取低频，两侧取高频
      var amp = 0.55 + band * 1.1;
      var row = this.rows[i];
      var harm = this.harm[i];
      var ph = this.phase[i] + this.clock * 0.35;
      this.pluckPhase[i] += dt * (7 + i * 0.4);
      var pp = this.pluckPhase[i];
      var pm = this.pluckMode[i];

      for (k = 0; k <= SEGMENTS; k++) {
        var u = k / SEGMENTS;
        var envl = Math.sin(Math.PI * u); // 两端固定
        var conv = 0.24 + 0.76 * Math.pow(envl, 0.75); // 两端收束
        var baseY = cy + off * spread * conv;

        var hc = u * colMax;
        var c0 = Math.floor(hc);
        var c1 = c0 < colMax ? c0 + 1 : c0;
        var h0 = hist.get(row, c0);
        var h1 = hist.get(row, c1);
        var hv = h0 + (h1 - h0) * (hc - c0);

        var stand = Math.sin(Math.PI * harm * u + ph) * 6.5 * amp;
        var waveDisp = hv * 26 * amp;
        var pluckDisp = pluck * 12 * Math.sin(Math.PI * pm * u) * Math.cos(pp);

        xs[k] = u * w;
        ys[k] = baseY + envl * (stand + waveDisp + pluckDisp);
      }

      var tintIdx = this.tint[i];
      var alpha = 0.32 + treble * 0.2 + pluck * 0.08;
      ctx.strokeStyle = this.grads[tintIdx];

      // 宽而淡的一遍：柔光
      ctx.globalAlpha = alpha * 0.2;
      ctx.lineWidth = 4.2;
      ctx.beginPath();
      ctx.moveTo(xs[0], ys[0]);
      for (k = 1; k < SEGMENTS; k++) {
        ctx.quadraticCurveTo(xs[k], ys[k], (xs[k] + xs[k + 1]) * 0.5, (ys[k] + ys[k + 1]) * 0.5);
      }
      ctx.lineTo(xs[SEGMENTS], ys[SEGMENTS]);
      ctx.stroke();

      // 细而亮的一遍：丝线本体
      ctx.globalAlpha = alpha;
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(xs[0], ys[0]);
      for (k = 1; k < SEGMENTS; k++) {
        ctx.quadraticCurveTo(xs[k], ys[k], (xs[k] + xs[k + 1]) * 0.5, (ys[k] + ys[k + 1]) * 0.5);
      }
      ctx.lineTo(xs[SEGMENTS], ys[SEGMENTS]);
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'wave-threads',
    index: 10,
    name: '声波丝线',
    nameEn: 'Wave Threads',
    style: '声波丝线 · 琴弦共振',
    description:
      '九到十二根横贯画面的极细丝线，像一束被轻轻拨动的琴弦：驻波缓慢摆动，波形历史让丝线起伏，' +
      '节拍带来一次阻尼的「拨弦」。两端收束、中间微亮，整体极简。',
    palette: ['#0d0b14', '#c9b8ff', '#8fd3ff', '#ffd6e8'],
    reactivity: [
      '波形历史 → 丝线位移（环形缓冲，越靠外读越旧的一帧）',
      '频带 → 每根丝的振幅',
      '节拍 → 平滑后的「拨弦」阻尼振荡',
      '高频 → 丝线亮度'
    ],
    tech: [
      'U.createRingBuffer 存 48 列波形历史，线性插值取样',
      '每根丝线用中点二次曲线平滑，避免折线感',
      '三种色调各缓存一条横向渐变（两端淡出、中间微亮）',
      '双遍描边（宽淡 + 细亮）做辉光，不用 shadowBlur'
    ],
    create: function () {
      return new WaveThreads();
    }
  });
})(window);
