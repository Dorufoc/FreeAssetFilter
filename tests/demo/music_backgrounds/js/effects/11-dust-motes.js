/*!
 * MusicViz — 效果 11 · 微尘粒子 Dust Motes
 * ---------------------------------------------------------------------------
 * 风格：暖光里的浮尘 · 浅景深微粒。
 * 视觉：约 150 颗极缓慢漂浮的微尘，分三层景深——少数大而虚的失焦光斑、
 *       多数小而锐的微粒、少量中景柔光点；左上方有一束斜射进来的暖光，
 *       像午后阳光里才看得见的浮尘。整体偏暗、克制，只有微光，没有硬边。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   高频 treble  → 微粒闪烁（各自相位，亮度 ±13% 以内）
 *   整体 level   → 漂移速度（×0.6 ~ ×1.8）
 *   节拍 beat    → 经 damp 平滑后的整体亮度微升（≤ +12%）
 *   低频 bass    → 大颗粒光斑尺寸（≤ +25%）
 *
 * 实现要点：
 *   1. 基底 + 斜射暖光 + 暗角在 resize 时预渲染成整屏缓冲，每帧只做一次 drawImage；
 *   2. 三张预渲染贴图（锐利微粒 / 中景柔光 / 失焦光斑），循环里只有 drawImage，
 *      不使用 shadowBlur 与 ctx.filter；
 *   3. 粒子状态放在 Float32Array 里，位置由一维噪声扰动，循环内零对象分配。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  /** 基底与主色。 */
  var BASE = '#0d0c0b';
  var WARM = '#f3e9d2';
  var BEIGE = '#c9b79c';
  var BROWN = '#8a7a66';

  /** 每个粒子占用的字段数与下标。 */
  var STRIDE = 12;
  var F_X = 0;
  var F_Y = 1;
  var F_VX = 2;
  var F_VY = 3;
  var F_Z = 4;
  var F_R = 5;
  var F_A = 6;
  var F_PH = 7;
  var F_TW = 8;
  var F_KIND = 9;
  var F_NO = 10;
  var F_NI = 11;

  /** density = 1 时的微尘总数。 */
  var BASE_COUNT = 150;

  /** 锐利微粒贴图：中心白芯 + 快速衰减的暖色晕。 */
  function buildSpeckSprite(radius, hex) {
    var canvas = U.createCanvas(radius * 2, radius * 2);
    var g = canvas.getContext('2d');
    var grad = g.createRadialGradient(radius, radius, 0, radius, radius, radius);
    grad.addColorStop(0, 'rgba(255,255,255,0.95)');
    grad.addColorStop(0.2, U.rgba(hex, 0.8));
    grad.addColorStop(0.5, U.rgba(hex, 0.2));
    grad.addColorStop(1, U.rgba(hex, 0));
    g.fillStyle = grad;
    g.fillRect(0, 0, radius * 2, radius * 2);
    return canvas;
  }

  /** 失焦柔光贴图：没有白芯，边缘缓慢衰减（离焦的尘粒 / 光斑）。 */
  function buildSoftSprite(radius, hex) {
    var canvas = U.createCanvas(radius * 2, radius * 2);
    var g = canvas.getContext('2d');
    var grad = g.createRadialGradient(radius, radius, 0, radius, radius, radius);
    grad.addColorStop(0, U.rgba(hex, 0.62));
    grad.addColorStop(0.35, U.rgba(hex, 0.46));
    grad.addColorStop(0.7, U.rgba(hex, 0.15));
    grad.addColorStop(1, U.rgba(hex, 0));
    g.fillStyle = grad;
    g.fillRect(0, 0, radius * 2, radius * 2);
    return canvas;
  }

  /**
   * @constructor
   */
  function DustMotes() {
    this.rng = U.createRng(1107);
    this.noises = [
      U.createNoise1D(11),
      U.createNoise1D(23),
      U.createNoise1D(37),
      U.createNoise1D(51)
    ];
    this.bg = null; // 静态背景缓冲
    this.sprites = []; // 下标 = 景深类别（0 锐利 / 1 中景 / 2 失焦）
    this.pool = null; // 缓慢游移的暖光池
    this.data = null; // Float32Array 粒子状态
    this.count = 0;
    this.scale = 1;
    this.clock = 0; // 漂移时钟（速度随响度变化）
    this.lift = 0; // 节拍提亮（平滑后）
  }

  /** 预渲染静态背景：深色基底 + 斜射暖光 + 两处柔光 + 暗角。 */
  DustMotes.prototype._buildBackground = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var buf = env.createBuffer(w, h);
    var g = buf.ctx;

    g.fillStyle = BASE;
    g.fillRect(0, 0, w, h);

    // 左上方斜射进来的暖光
    var beam = g.createLinearGradient(0, 0, w * 0.62, h * 0.95);
    beam.addColorStop(0, U.rgba(BEIGE, 0.22));
    beam.addColorStop(0.45, U.rgba(BEIGE, 0.08));
    beam.addColorStop(1, U.rgba(BEIGE, 0));
    g.fillStyle = beam;
    g.fillRect(0, 0, w, h);

    // 光源附近的柔光池
    var glow = g.createRadialGradient(w * 0.26, h * 0.16, 0, w * 0.26, h * 0.16, unit * 0.8);
    glow.addColorStop(0, U.rgba(WARM, 0.17));
    glow.addColorStop(0.5, U.rgba(BEIGE, 0.07));
    glow.addColorStop(1, U.rgba(BEIGE, 0));
    g.fillStyle = glow;
    g.fillRect(0, 0, w, h);

    // 右下角的灰褐余光，避免整块死黑
    var tail = g.createRadialGradient(w * 0.82, h * 0.84, 0, w * 0.82, h * 0.84, unit * 0.7);
    tail.addColorStop(0, U.rgba(BROWN, 0.15));
    tail.addColorStop(1, U.rgba(BROWN, 0));
    g.fillStyle = tail;
    g.fillRect(0, 0, w, h);

    // 暗角：把视线收向画面中部
    var cx = w / 2;
    var cy = h * 0.46;
    var vr = Math.sqrt(w * w + h * h) * 0.62;
    var vignette = g.createRadialGradient(cx, cy, vr * 0.32, cx, cy, vr);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(0,0,0,0.5)');
    g.fillStyle = vignette;
    g.fillRect(0, 0, w, h);

    this.bg = buf;
  };

  /** 生成粒子：三层景深，位置与速度由固定种子决定。 */
  DustMotes.prototype._buildParticles = function (env) {
    var rng = this.rng;
    var w = env.width;
    var h = env.height;
    var scale = U.clamp(env.unit / 900, 0.8, 1.6);
    var count = Math.max(48, Math.round(BASE_COUNT * env.density));
    var data = new Float32Array(count * STRIDE);

    for (var i = 0; i < count; i++) {
      var o = i * STRIDE;
      var roll = rng();
      // 0 = 远景锐利微粒（约 72%），1 = 中景柔光（约 16%），2 = 近景失焦光斑（约 12%）
      var kind = roll < 0.72 ? 0 : roll < 0.88 ? 1 : 2;
      var z = kind === 0 ? U.randRange(rng, 0, 0.55) : kind === 1 ? U.randRange(rng, 0.45, 0.8) : U.randRange(rng, 0.8, 1);

      data[o + F_X] = rng() * w;
      data[o + F_Y] = rng() * h;

      // 极慢的漂移：越近越快，略微上浮
      var speed = (3 + 11 * z) * scale;
      var ang = rng() * TAU;
      data[o + F_VX] = Math.cos(ang) * speed;
      data[o + F_VY] = Math.sin(ang) * speed * 0.6 - 2.2 * scale;
      data[o + F_Z] = z;

      data[o + F_R] =
        kind === 0
          ? U.randRange(rng, 1.6, 4.2) * scale
          : kind === 1
            ? U.randRange(rng, 8, 16) * scale
            : U.randRange(rng, 22, 52) * scale;
      data[o + F_A] =
        kind === 0
          ? U.randRange(rng, 0.3, 0.68)
          : kind === 1
            ? U.randRange(rng, 0.14, 0.26)
            : U.randRange(rng, 0.08, 0.16);

      data[o + F_PH] = rng() * TAU;
      data[o + F_TW] = U.randRange(rng, 0.5, 1.9);
      data[o + F_KIND] = kind;
      data[o + F_NO] = rng() * 100;
      data[o + F_NI] = (rng() * 4) | 0;
    }

    this.count = count;
    this.data = data;
    this.scale = scale;
  };

  DustMotes.prototype._build = function (env) {
    this._buildBackground(env);
    this.sprites = [
      buildSpeckSprite(8, WARM),
      buildSoftSprite(32, BEIGE),
      buildSoftSprite(64, BEIGE)
    ];
    this.pool = buildSoftSprite(64, WARM);
    this._buildParticles(env);
  };

  DustMotes.prototype.init = function (env) {
    this._build(env);
  };

  DustMotes.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  DustMotes.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var data = this.data;
    var count = this.count;
    var noises = this.noises;
    var sprites = this.sprites;
    var scale = this.scale;
    var i;

    /* 1) 平滑后的调制量 */
    var speed = 0.6 + audio.level * 1.2; // 漂移速度 ×0.6 ~ ×1.8
    this.clock += dt * speed;
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var bright = 1 + this.lift * 0.12; // 节拍提亮 ≤ +12%
    var bigGrow = 1 + audio.bass * 0.25; // 低频 → 大光斑尺寸 ≤ +25%
    var twinkle = audio.treble;
    var clock = this.clock;

    /* 2) 静态背景 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.drawImage(this.bg.canvas, 0, 0, w, h);

    /* 3) 两团缓慢游移的暖光池：待机时画面也在呼吸 */
    ctx.globalCompositeOperation = 'screen';
    var poolR = env.unit * 0.44;
    var px = w * (0.3 + 0.05 * Math.sin(clock * 0.11));
    var py = h * (0.26 + 0.04 * Math.cos(clock * 0.09));
    ctx.globalAlpha = 0.15 + 0.04 * Math.sin(clock * 0.23) + this.lift * 0.03;
    ctx.drawImage(this.pool, px - poolR, py - poolR, poolR * 2, poolR * 2);

    var poolR2 = env.unit * 0.36;
    var px2 = w * (0.72 + 0.04 * Math.cos(clock * 0.08));
    var py2 = h * (0.68 + 0.05 * Math.sin(clock * 0.1));
    ctx.globalAlpha = 0.1 + 0.03 * Math.sin(clock * 0.17 + 1.3);
    ctx.drawImage(this.pool, px2 - poolR2, py2 - poolR2, poolR2 * 2, poolR2 * 2);

    /* 4) 微尘：lighter 叠加，像被光照亮的浮尘 */
    ctx.globalCompositeOperation = 'lighter';
    var margin = 56 * scale;
    for (i = 0; i < count; i++) {
      var o = i * STRIDE;
      var kind = data[o + F_KIND];
      var noise = noises[data[o + F_NI] | 0];
      var offset = data[o + F_NO];

      var x = data[o + F_X] + (data[o + F_VX] + noise(clock * 0.16 + offset) * 7 * scale) * dt * speed;
      var y =
        data[o + F_Y] +
        (data[o + F_VY] + noise(clock * 0.13 + offset + 31) * 5 * scale) * dt * speed;
      if (x < -margin) x += w + margin * 2;
      else if (x > w + margin) x -= w + margin * 2;
      if (y < -margin) y += h + margin * 2;
      else if (y > h + margin) y -= h + margin * 2;
      data[o + F_X] = x;
      data[o + F_Y] = y;

      // 闪烁：待机时只有 ±7% 的缓慢明灭，高频再叠加 ≤ +13%
      var tw =
        1 +
        0.07 * Math.sin(t * data[o + F_TW] + data[o + F_PH]) +
        0.13 * twinkle * (0.5 + 0.5 * Math.sin(t * data[o + F_TW] * 2.7 + data[o + F_PH] * 1.9));
      var alpha = data[o + F_A] * bright * tw;
      if (alpha > 0.7) alpha = 0.7;

      var r = data[o + F_R];
      if (kind === 2) r *= bigGrow;
      else if (kind === 1) r *= 1 + (bigGrow - 1) * 0.4;

      ctx.globalAlpha = alpha;
      ctx.drawImage(sprites[kind], x - r, y - r, r * 2, r * 2);
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'dust-motes',
    index: 11,
    name: '微尘粒子',
    nameEn: 'Dust Motes',
    style: '微尘粒子 · 景深浮尘',
    description:
      '约 150 颗极缓慢漂浮的微尘，分三层景深：少数大而虚的失焦光斑、多数小而锐的微粒。' +
      '左上方一束斜射暖光，像午后阳光里的浮尘，安静而有空气感。',
    palette: ['#0d0c0b', '#f3e9d2', '#c9b79c', '#8a7a66'],
    reactivity: [
      '高频 → 微粒闪烁（各自相位）',
      '整体响度 → 漂移速度',
      '节拍 → 平滑后的整体亮度微升',
      '低频 → 大颗粒光斑尺寸'
    ],
    tech: [
      '静态背景整屏预渲染，每帧一次 drawImage',
      '三层景深贴图预渲染，循环内只做 drawImage',
      'Float32Array 粒子状态 + 一维噪声扰动，零对象分配'
    ],
    create: function () {
      return new DustMotes();
    }
  });
})(window);
