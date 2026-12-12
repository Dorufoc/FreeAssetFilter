/*!
 * MusicViz — 效果 14 · 萤火微光 Fireflies
 * ---------------------------------------------------------------------------
 * 风格：夏夜流萤 · 草地上的暖色微光。
 * 视觉：三四十个暖色微光点，各自按自己的慢节奏明灭，并沿噪声轨迹缓慢游走；
 *       底部铺一层极淡的地面雾气，远处有几团更大的柔光。整体安静、稀疏，
 *       只有呼吸般的明灭，没有齐闪。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   节拍 beat    → 经 damp 平滑后的同步微亮（两路不同速率叠加，萤火响应有先后，不齐闪）
 *   频带 bands   → 各萤火亮度（≤ +20%）
 *   整体 level   → 游走速度（×0.6 ~ ×1.8）
 *   高频 treble  → 细碎闪烁（±14% 以内）
 *
 * 实现要点：
 *   1. 萤火位置 = 家位置 + 一维噪声偏移，游走速度由「游走时钟」控制，时钟速率随响度变化；
 *   2. 每个萤火有独立的明灭周期与相位，明灭曲线用 smoothstep 整形，避免硬起硬落；
 *   3. 三色发光贴图 + 一张近景柔光贴图预渲染，循环内只做 drawImage，零对象分配。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  /** 基底与主色。 */
  var BASE = '#08100c';
  var LIME = '#d9f99d';
  var AMBER = '#fde68a';
  var GREEN = '#86efac';
  var TINTS = [AMBER, LIME, AMBER, GREEN];

  var STRIDE = 14;
  var F_X0 = 0;
  var F_Y0 = 1;
  var F_AMP = 2;
  var F_WF = 3;
  var F_OFF_A = 4;
  var F_OFF_B = 5;
  var F_PERIOD = 6;
  var F_PH = 7;
  var F_SIZE = 8;
  var F_ALPHA = 9;
  var F_BAND = 10;
  var F_TINT = 11;
  var F_STAG = 12;
  var F_FLICK = 13;

  /** density = 1 时的萤火数量。 */
  var BASE_COUNT = 40;

  /**
   * 柔光贴图：中心最亮、平滑衰减到 0。
   * （不能直接用 createGlowSprite 的 core=0 —— 那样中心是全透明的，会出现「甜甜圈」空洞。）
   */
  function buildSoft(radius, hex, peak) {
    var canvas = U.createCanvas(radius * 2, radius * 2);
    var g = canvas.getContext('2d');
    var grad = g.createRadialGradient(radius, radius, 0, radius, radius, radius);
    grad.addColorStop(0, U.rgba(hex, peak));
    grad.addColorStop(0.35, U.rgba(hex, peak * 0.6));
    grad.addColorStop(0.7, U.rgba(hex, peak * 0.2));
    grad.addColorStop(1, U.rgba(hex, 0));
    g.fillStyle = grad;
    g.fillRect(0, 0, radius * 2, radius * 2);
    return canvas;
  }

  /**
   * @constructor
   */
  function Fireflies() {
    this.rng = U.createRng(1407);
    this.noiseA = U.createNoise1D(1401);
    this.noiseB = U.createNoise1D(1402);
    this.bg = null; // 静态背景缓冲（含地面雾气）
    this.glows = []; // 三色发光贴图
    this.halo = null; // 近景柔光贴图
    this.mist = null; // 漂移雾气贴图
    this.data = null; // Float32Array
    this.count = 0;
    this.scale = 1;
    this.clock = 0; // 游走时钟（速率随响度变化）
    this.liftFast = 0; // 节拍微亮（快路）
    this.liftSlow = 0; // 节拍微亮（慢路）
  }

  /** 预渲染静态背景：墨绿基底 + 中部极淡的绿雾 + 底部地面雾气 + 暗角。 */
  Fireflies.prototype._buildBackground = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var buf = env.createBuffer(w, h);
    var g = buf.ctx;

    g.fillStyle = BASE;
    g.fillRect(0, 0, w, h);

    // 中部偏上的极淡绿雾，让画面上半部不至于死黑
    var air = g.createRadialGradient(w * 0.46, h * 0.36, 0, w * 0.46, h * 0.36, unit * 0.9);
    air.addColorStop(0, U.rgba(GREEN, 0.075));
    air.addColorStop(0.6, U.rgba(GREEN, 0.025));
    air.addColorStop(1, U.rgba(GREEN, 0));
    g.fillStyle = air;
    g.fillRect(0, 0, w, h);

    // 地面雾气：自下而上渐隐
    var ground = g.createLinearGradient(0, h, 0, h * 0.46);
    ground.addColorStop(0, U.rgba(GREEN, 0.15));
    ground.addColorStop(0.45, U.rgba(GREEN, 0.06));
    ground.addColorStop(1, U.rgba(GREEN, 0));
    g.fillStyle = ground;
    g.fillRect(0, 0, w, h);

    // 暗角
    var cx = w / 2;
    var cy = h * 0.5;
    var vr = Math.sqrt(w * w + h * h) * 0.64;
    var vignette = g.createRadialGradient(cx, cy, vr * 0.32, cx, cy, vr);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(0,0,0,0.45)');
    g.fillStyle = vignette;
    g.fillRect(0, 0, w, h);

    this.bg = buf;
  };

  /** 生成萤火：家位置集中在中下部，近景少量。 */
  Fireflies.prototype._buildFlies = function (env) {
    var rng = this.rng;
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var scale = U.clamp(unit / 900, 0.8, 1.6);
    var count = Math.max(30, Math.min(45, Math.round(BASE_COUNT * env.density)));
    var data = new Float32Array(count * STRIDE);

    for (var i = 0; i < count; i++) {
      var o = i * STRIDE;
      var near = rng() < 0.12; // 少数近景：更大、更虚
      data[o + F_X0] = U.randRange(rng, -0.04, 1.04) * w;
      data[o + F_Y0] = (0.16 + 0.7 * Math.pow(rng(), 0.85)) * h;
      data[o + F_AMP] = U.randRange(rng, 0.05, 0.13) * unit;
      data[o + F_WF] = U.randRange(rng, 0.045, 0.11);
      data[o + F_OFF_A] = rng() * 200;
      data[o + F_OFF_B] = rng() * 200;
      data[o + F_PERIOD] = U.randRange(rng, 3.6, 9.5);
      data[o + F_PH] = rng() * TAU;
      data[o + F_SIZE] = near
        ? U.randRange(rng, 15, 27) * scale
        : U.randRange(rng, 4.5, 11) * scale;
      data[o + F_ALPHA] = near ? U.randRange(rng, 0.2, 0.32) : U.randRange(rng, 0.36, 0.66);
      data[o + F_BAND] = U.randRange(rng, 0.05, 0.95);
      data[o + F_TINT] = (rng() * TINTS.length) | 0;
      data[o + F_STAG] = rng();
      data[o + F_FLICK] = U.randRange(rng, 2.2, 5.4);
    }

    this.count = count;
    this.data = data;
    this.scale = scale;
  };

  Fireflies.prototype._build = function (env) {
    this._buildBackground(env);
    if (!this.glows.length) {
      for (var i = 0; i < TINTS.length; i++) {
        this.glows.push(U.createGlowSprite(20, TINTS[i], 0.85));
      }
      this.halo = buildSoft(40, GREEN, 0.5);
      this.mist = buildSoft(64, GREEN, 0.62);
    }
    this._buildFlies(env);
  };

  Fireflies.prototype.init = function (env) {
    this._build(env);
  };

  Fireflies.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  Fireflies.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var data = this.data;
    var count = this.count;
    var glows = this.glows;
    var noiseA = this.noiseA;
    var noiseB = this.noiseB;
    var i;

    /* 1) 平滑后的调制量 */
    var speed = 0.6 + audio.level * 1.2; // 游走速度 ×0.6 ~ ×1.8
    this.clock += dt * speed;
    var beat = audio.beat ? 1 : 0;
    this.liftFast = U.damp(this.liftFast, beat, beat ? 12 : 3, dt);
    this.liftSlow = U.damp(this.liftSlow, beat, beat ? 5 : 1.6, dt);
    var clock = this.clock;
    var treble = audio.treble;

    /* 2) 静态背景（含地面雾气） */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.drawImage(this.bg.canvas, 0, 0, w, h);

    /* 3) 两团缓慢横移的雾气，让底部有流动感 */
    ctx.globalCompositeOperation = 'screen';
    var mw = w * 0.62;
    var mh = h * 0.3;
    var mx = w * (0.3 + 0.1 * Math.sin(clock * 0.07));
    var my = h * 0.84;
    ctx.globalAlpha = 0.11 + 0.025 * Math.sin(clock * 0.13);
    ctx.drawImage(this.mist, mx - mw * 0.5, my - mh * 0.5, mw, mh);
    var mx2 = w * (0.74 + 0.09 * Math.cos(clock * 0.055));
    ctx.globalAlpha = 0.09 + 0.025 * Math.cos(clock * 0.11 + 1.1);
    ctx.drawImage(this.mist, mx2 - mw * 0.5, my - mh * 0.45, mw, mh);

    /* 4) 萤火 */
    ctx.globalCompositeOperation = 'lighter';
    for (i = 0; i < count; i++) {
      var o = i * STRIDE;
      var amp = data[o + F_AMP];
      var wf = data[o + F_WF];
      var x = data[o + F_X0] + noiseA(clock * wf + data[o + F_OFF_A]) * amp;
      var y = data[o + F_Y0] + noiseB(clock * wf + data[o + F_OFF_B]) * amp * 0.55;

      // 各自节奏的明灭：smoothstep 整形，亮起慢、熄灭也慢
      var wave = 0.5 + 0.5 * Math.sin((t / data[o + F_PERIOD]) * TAU + data[o + F_PH]);
      var pulse = wave * wave * (3 - 2 * wave);
      var alpha = data[o + F_ALPHA] * (0.16 + 0.84 * pulse);

      // 频带 → 亮度；节拍 → 两路微亮按各自权重混合（响应有先后，不齐闪）
      var stag = data[o + F_STAG];
      alpha *= 1 + audio.sampleBands(data[o + F_BAND]) * 0.2;
      alpha *= 1 + (this.liftFast * stag + this.liftSlow * (1 - stag)) * 0.15;
      // 高频 → 细碎闪烁
      alpha *= 1 + treble * 0.14 * Math.sin(t * data[o + F_FLICK] + data[o + F_PH] * 3);
      if (alpha > 0.7) alpha = 0.7;
      if (alpha < 0.01) continue;

      var size = data[o + F_SIZE];
      ctx.globalAlpha = alpha;
      ctx.drawImage(glows[data[o + F_TINT] | 0], x - size, y - size, size * 2, size * 2);
      if (size > 14 * this.scale) {
        // 近景萤火再叠一层更大的柔光，形成景深
        var hs = size * 2.4;
        ctx.globalAlpha = alpha * 0.32;
        ctx.drawImage(this.halo, x - hs, y - hs, hs * 2, hs * 2);
      }
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'fireflies',
    index: 14,
    name: '萤火微光',
    nameEn: 'Fireflies',
    style: '萤火微光 · 夏夜流萤',
    description:
      '三四十个暖色微光点各自按自己的慢节奏明灭，沿噪声轨迹缓慢游走，底部铺一层极淡的地面雾气。' +
      '整体安静稀疏，像夏夜草地上的流萤，节拍只会带来一次柔和的微亮。',
    palette: ['#08100c', '#d9f99d', '#fde68a', '#86efac'],
    reactivity: [
      '节拍 → 平滑后的同步微亮（响应有先后，不齐闪）',
      '频带 → 各萤火亮度',
      '整体响度 → 游走速度',
      '高频 → 细碎闪烁'
    ],
    tech: [
      '萤火位置 = 家位置 + 一维噪声偏移，游走时钟速率随响度变化',
      '每个萤火独立明灭周期，smoothstep 整形无硬起硬落',
      '三色发光贴图 + 近景柔光贴图预渲染，循环内零对象分配'
    ],
    create: function () {
      return new Fireflies();
    }
  });
})(window);
