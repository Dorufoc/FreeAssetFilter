/*!
 * MusicViz — 效果 08 · 光栅线条 Light Scan Lines
 * ---------------------------------------------------------------------------
 * 风格：细线光幕 / 极简剪影。
 * 视觉：等间距的竖向极细线阵列铺满画面，一道柔和的光带缓慢横扫；每根线的高度被频谱
 *       轻微调制，形成极简的「剪影」起伏，底部压一层柔光。整体对比度很低，
 *       远看是一张会呼吸的光栅，近看才注意到线与线之间的细微差别。
 *
 * 音频联动（全部平滑，幅度克制）：
 *   频带 bandsSmooth → 每根线的高度（幅度克制，形成剪影起伏）
 *   整体响度 level  → 光带横扫速度（×0.6 ~ ×1.8）
 *   节拍 beat       → 经指数平滑后的光带亮度（上升 ≤ 12/s、回落 ≤ 3/s）
 *   高频 treble     → 细线微闪（每根线相位不同，幅度很小）
 *
 * 实现要点：
 *   1. 竖线共用两条缓存的纵向渐变（底部亮、向上淡出），整幅画面只切换两次 strokeStyle；
 *   2. 亮段按透明度量化成 8 个桶，用计数排序分桶后每桶一次 stroke，避免逐线切换样式；
 *   3. 光带是一条缓存的横向渐变，用 translate 移动，不每帧创建渐变；
 *   4. 静态背景（基底 + 底部柔光 + 顶部薄雾 + 暗角）预渲染成低分辨率图，每帧一次放大。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#06080d';
  var C_DEEP = '#2b3a55';
  var C_BLUE = '#7aa2f7';
  var C_PALE = '#c0caf5';

  var BUCKETS = 8; // 亮段透明度量化桶数
  var MAX_ALPHA = 0.6; // 亮段透明度上限
  var DOWNSCALE = 6;

  /**
   * @constructor
   */
  function LightScanLines() {
    this.rng = U.createRng(808);
    this.w = 0;
    this.h = 0;
    this.count = 0;
    this.spacing = 12;
    this.xs = new Float32Array(0);
    this.u = new Float32Array(0); // 每根线对应的频带位置
    this.heights = new Float32Array(0);
    this.phase = new Float32Array(0);
    this.bucket = new Uint8Array(0);
    this.order = new Int32Array(0);
    this.bucketStart = new Int32Array(BUCKETS + 2); // 桶 b 的区间 = [start[b], start[b+1])
    this.bucketCursor = new Int32Array(BUCKETS + 2);

    this.bg = null;
    this.gradFaint = null;
    this.gradBright = null;
    this.gradBand = null;
    this.gradFloor = null;

    this.bandX = 0;
    this.bandW = 320;
    this.lift = 0;
  }

  /** 预渲染静态背景：基底 + 底部深蓝柔光 + 顶部薄雾 + 暗角。 */
  LightScanLines.prototype._buildBackground = function (env) {
    var bw = Math.max(32, Math.round(env.width / DOWNSCALE));
    var bh = Math.max(18, Math.round(env.height / DOWNSCALE));
    var canvas = U.createCanvas(bw, bh);
    var g = canvas.getContext('2d');
    var diag = Math.sqrt(bw * bw + bh * bh);

    g.fillStyle = BASE;
    g.fillRect(0, 0, bw, bh);

    // 底部柔光
    var floor = g.createLinearGradient(0, bh, 0, bh * 0.55);
    floor.addColorStop(0, U.rgba(C_DEEP, 0.62));
    floor.addColorStop(0.45, U.rgba(C_DEEP, 0.24));
    floor.addColorStop(1, U.rgba(C_DEEP, 0));
    g.fillStyle = floor;
    g.fillRect(0, 0, bw, bh);

    // 顶部薄雾：避免上方出现纯黑空带
    var top = g.createLinearGradient(0, 0, 0, bh * 0.42);
    top.addColorStop(0, U.rgba(C_DEEP, 0.2));
    top.addColorStop(1, U.rgba(C_DEEP, 0));
    g.fillStyle = top;
    g.fillRect(0, 0, bw, bh);

    var vg = g.createRadialGradient(bw * 0.5, bh * 0.52, diag * 0.22, bw * 0.5, bh * 0.52, diag * 0.64);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,0.5)');
    g.fillStyle = vg;
    g.fillRect(0, 0, bw, bh);

    this.bg = canvas;
  };

  LightScanLines.prototype._build = function (env) {
    var w = env.width;
    var h = env.height;
    this.w = w;
    this.h = h;

    // 间距随宽度微调，始终落在 10~14px
    this.spacing = U.clamp(w / 132, 10, 14);
    var count = Math.floor(w / this.spacing) + 1;
    this.count = count;

    this.xs = new Float32Array(count);
    this.u = new Float32Array(count);
    this.heights = new Float32Array(count);
    this.phase = new Float32Array(count);
    this.bucket = new Uint8Array(count);
    this.order = new Int32Array(count);

    var total = (count - 1) * this.spacing;
    var x0 = (w - total) * 0.5;
    for (var i = 0; i < count; i++) {
      this.xs[i] = x0 + i * this.spacing;
      this.u[i] = count > 1 ? i / (count - 1) : 0.5;
      this.phase[i] = this.rng();
      this.heights[i] = h * (0.55 + this.rng() * 0.2);
    }

    this.bandW = Math.max(260, w * 0.2);
    this.bandX = w * 0.3;

    this._buildBackground(env);
    // 渐变与主画布绑定，尺寸变化后需要重建
    this.gradFaint = null;
    this.gradBright = null;
    this.gradBand = null;
    this.gradFloor = null;
  };

  LightScanLines.prototype.init = function (env) {
    this._build(env);
  };

  LightScanLines.prototype.resize = function (env) {
    this._build(env);
  };

  /** 首次渲染时创建四条缓存渐变。 */
  LightScanLines.prototype._ensureGradients = function (ctx) {
    var h = this.h;
    if (!this.gradFaint) {
      var faint = ctx.createLinearGradient(0, h, 0, 0);
      faint.addColorStop(0, U.rgba(C_DEEP, 0.6));
      faint.addColorStop(0.6, U.rgba(C_DEEP, 0.22));
      faint.addColorStop(1, U.rgba(C_DEEP, 0.05));
      this.gradFaint = faint;
    }
    if (!this.gradBright) {
      // 亮段用的「单位空间」渐变：y=0 是底端、y=1 是线头，绘制时用变换拉伸到每根线自己的长度
      var bright = ctx.createLinearGradient(0, 0, 0, 1);
      bright.addColorStop(0, U.rgba(C_PALE, 1));
      bright.addColorStop(0.3, U.rgba(C_BLUE, 0.78));
      bright.addColorStop(0.75, U.rgba(C_BLUE, 0.46));
      bright.addColorStop(1, U.rgba(C_BLUE, 0.26));
      this.gradBright = bright;
    }
    if (!this.gradBand) {
      var band = ctx.createLinearGradient(0, 0, this.bandW, 0);
      band.addColorStop(0, U.rgba(C_BLUE, 0));
      band.addColorStop(0.3, U.rgba(C_BLUE, 0.16));
      band.addColorStop(0.5, U.rgba(C_PALE, 0.9));
      band.addColorStop(0.7, U.rgba(C_BLUE, 0.16));
      band.addColorStop(1, U.rgba(C_BLUE, 0));
      this.gradBand = band;
    }
    if (!this.gradFloor) {
      var floor = ctx.createLinearGradient(0, h, 0, h * 0.62);
      floor.addColorStop(0, U.rgba(C_BLUE, 0.16));
      floor.addColorStop(1, U.rgba(C_BLUE, 0));
      this.gradFloor = floor;
    }
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  LightScanLines.prototype.render = function (ctx, env, audio, t, dt) {
    var w = this.w;
    var h = this.h;
    var n = this.count;
    var xs = this.xs;
    var heights = this.heights;
    var bucket = this.bucket;
    var i;
    var b;

    this._ensureGradients(ctx);

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var level = audio.level;
    var treble = audio.treble;
    this.bandX += dt * (70 + level * 110);
    if (this.bandX > w + this.bandW) this.bandX = -this.bandW;
    var bandX = this.bandX;
    var sigma = this.bandW * 0.28;
    var invTwoSigma = 1 / (2 * sigma * sigma);

    /* 2) 背景 */
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.bg, 0, 0, w, h);

    /* 3) 每根线的高度与透明度（量化成桶） */
    var start = this.bucketStart;
    var cursor = this.bucketCursor;
    start.fill(0);
    for (i = 0; i < n; i++) {
      var band = audio.sampleBands(this.u[i]);
      var target = h * (0.46 + 0.44 * band + 0.05 * Math.sin(t * 0.5 + this.phase[i] * TAU));
      heights[i] = U.damp(heights[i], U.clamp(target, h * 0.4, h * 0.95), 7, dt);

      var dx = xs[i] - bandX;
      var prox = Math.exp(-dx * dx * invTwoSigma);
      var flick = 0.5 + 0.5 * Math.sin(t * 6.5 + this.phase[i] * 40);
      var a = 0.16 + band * 0.16 + prox * 0.24 + treble * 0.14 * flick;
      var bk = Math.round((U.clamp(a, 0.1, MAX_ALPHA) / MAX_ALPHA) * BUCKETS);
      if (bk < 1) bk = 1;
      if (bk > BUCKETS) bk = BUCKETS;
      bucket[i] = bk;
      start[bk + 1]++;
    }
    // 计数排序：把同桶的线下标排到一起
    for (b = 1; b <= BUCKETS + 1; b++) start[b] += start[b - 1];
    cursor.set(start);
    var order = this.order;
    for (i = 0; i < n; i++) order[cursor[bucket[i]]++] = i;

    /* 4) 极淡的整高底线：保证画面上方也有内容 */
    ctx.lineCap = 'butt';
    ctx.strokeStyle = this.gradFaint;
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (i = 0; i < n; i++) {
      ctx.moveTo(xs[i], h);
      ctx.lineTo(xs[i], 0);
    }
    ctx.stroke();

    /* 5) 亮段：每根线用自己的纵向渐变（底端亮、到线头淡出），越靠近光带越亮 */
    ctx.strokeStyle = this.gradBright;
    ctx.lineWidth = 1;
    var ratio = env.pixelRatio;
    for (b = 1; b <= BUCKETS; b++) {
      var from = start[b];
      var to = start[b + 1];
      if (to <= from) continue;
      ctx.globalAlpha = (b / BUCKETS) * MAX_ALPHA;
      for (i = from; i < to; i++) {
        var li = order[i];
        // 把单位空间（y: 0 → 1）拉伸成这根线自己的高度
        ctx.setTransform(ratio, 0, 0, -ratio * heights[li], 0, ratio * h);
        ctx.beginPath();
        ctx.moveTo(xs[li], 0);
        ctx.lineTo(xs[li], 1);
        ctx.stroke();
      }
    }
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.globalAlpha = 1;

    /* 6) 光带：柔和横扫，亮度随平滑后的节拍轻微起伏 */
    ctx.globalCompositeOperation = 'lighter';
    ctx.globalAlpha = 0.1 + this.lift * 0.1 + level * 0.05;
    ctx.save();
    ctx.translate(bandX - this.bandW * 0.5, 0);
    ctx.fillStyle = this.gradBand;
    ctx.fillRect(0, 0, this.bandW, h);
    ctx.restore();

    /* 7) 底部柔光随响度轻微呼吸 */
    ctx.globalAlpha = 0.35 + level * 0.65;
    ctx.fillStyle = this.gradFloor;
    ctx.fillRect(0, h * 0.62, w, h * 0.38);

    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
  };

  MV.registerEffect({
    id: 'light-scan-lines',
    index: 8,
    name: '光栅线条',
    nameEn: 'Light Scan Lines',
    style: '光栅线条 · 细线光幕',
    description:
      '等间距的竖向极细线铺满画面，一道柔和的光带缓慢横扫，每根线的高度被频谱轻微调制，' +
      '形成极简的剪影起伏。整体对比度很低，像一张会呼吸的光栅。',
    palette: ['#06080d', '#2b3a55', '#7aa2f7', '#c0caf5'],
    reactivity: [
      '频带 → 每根线的高度（幅度克制）',
      '整体响度 → 光带横扫速度（×0.6~×1.8）',
      '节拍 → 平滑后的光带亮度',
      '高频 → 细线微闪'
    ],
    tech: [
      '整高底线共用一条缓存纵向渐变，整幅画面只切换两次 strokeStyle',
      '亮段用「单位空间」渐变 + 纵向变换拉伸到每根线自己的高度',
      '亮段透明度量化成 8 桶 + 计数排序，同桶共用 globalAlpha',
      '光带为缓存横向渐变，用 translate 移动'
    ],
    create: function () {
      return new LightScanLines();
    }
  });
})(window);
