/*!
 * MusicViz — 效果 15 · 光雨 Light Rain
 * ---------------------------------------------------------------------------
 * 风格：夜里的细雨被微光照亮 · 竖向光丝。
 * 视觉：一百多条极细的竖向光丝以很小的倾角缓慢下落，长度与透明度各不相同——
 *       远景细而淡、近景粗而亮，形成柔和的景深；光丝头亮尾淡，没有硬端点。
 *       整体像夜雨被远处的微光照亮，安静、有空气感。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   整体 level   → 下落速度（×0.6 ~ ×1.8）
 *   低频 bass    → 光丝长度（≤ +25%）
 *   高频 treble  → 光丝亮度（≤ +20%）
 *   节拍 beat    → 经 damp 平滑后的亮度微升（≤ +12%）
 *
 * 实现要点：
 *   1. 光丝贴图用 ImageData 预渲染（横向高斯衰减 + 纵向头亮尾淡），循环里只做 drawImage；
 *   2. 整层用一次 ctx.rotate 统一倾斜，光丝在局部坐标里保持竖直，省去逐条变换；
 *   3. 粒子状态放在 Float32Array 里，越界后在顶部回绕并重新取横向位置。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  /** 基底与主色。 */
  var BASE = '#0a0d12';
  var BLUE = '#9fb8d8';
  var PALE = '#dfe9f5';
  var DEEP = '#5d7ea8';

  var STRIDE = 8;
  var F_X = 0;
  var F_Y = 1;
  var F_LEN = 2;
  var F_SPEED = 3;
  var F_ALPHA = 4;
  var F_WIDTH = 5;
  var F_Z = 6;
  var F_TINT = 7;

  /** density = 1 时的光丝数量（按 density 缩放后夹在 120~220）。 */
  var BASE_COUNT = 210;

  /** 整层雨丝的倾角（弧度）。 */
  var TILT = 0.1;

  /** 预渲染一条光丝贴图：横向高斯衰减，纵向头亮尾淡。 */
  function buildStreak(pxW, pxH, hex) {
    var canvas = U.createCanvas(pxW, pxH);
    var g = canvas.getContext('2d');
    var image = g.createImageData(pxW, pxH);
    var rgb = U.hexToRgb(hex);
    var data = image.data;
    for (var y = 0; y < pxH; y++) {
      var v = y / (pxH - 1); // 0 = 尾端，1 = 头端
      var along = Math.pow(v, 1.8);
      var tip = v > 0.9 ? (1 - v) / 0.1 : 1; // 头部收尾，避免硬端点
      for (var x = 0; x < pxW; x++) {
        var u = ((x + 0.5) / pxW) * 2 - 1;
        var across = Math.exp(-u * u * 3.4);
        var i = (y * pxW + x) * 4;
        data[i] = rgb.r;
        data[i + 1] = rgb.g;
        data[i + 2] = rgb.b;
        data[i + 3] = Math.round(along * tip * across * 255);
      }
    }
    g.putImageData(image, 0, 0);
    return canvas;
  }

  /**
   * @constructor
   */
  function LightRain() {
    this.rng = U.createRng(1507);
    this.bg = null; // 静态背景缓冲
    this.streaks = []; // 光丝贴图（浅色 / 灰蓝）
    this.data = null; // Float32Array
    this.count = 0;
    this.scale = 1;
    this.lift = 0; // 节拍提亮（平滑后）
    this.padX = 0;
    this.padY = 0;
  }

  /** 预渲染静态背景：深蓝灰基底 + 顶部冷光 + 底部薄雾 + 暗角。 */
  LightRain.prototype._buildBackground = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var buf = env.createBuffer(w, h);
    var g = buf.ctx;

    g.fillStyle = BASE;
    g.fillRect(0, 0, w, h);

    // 顶部斜上方照下来的冷光
    var top = g.createRadialGradient(w * 0.42, -h * 0.12, 0, w * 0.42, -h * 0.12, unit * 1.05);
    top.addColorStop(0, U.rgba(DEEP, 0.3));
    top.addColorStop(0.5, U.rgba(DEEP, 0.11));
    top.addColorStop(1, U.rgba(DEEP, 0));
    g.fillStyle = top;
    g.fillRect(0, 0, w, h);

    // 中部一小片被照亮的空气
    var air = g.createRadialGradient(w * 0.56, h * 0.42, 0, w * 0.56, h * 0.42, unit * 0.6);
    air.addColorStop(0, U.rgba(BLUE, 0.075));
    air.addColorStop(1, U.rgba(BLUE, 0));
    g.fillStyle = air;
    g.fillRect(0, 0, w, h);

    // 底部薄雾
    var mist = g.createLinearGradient(0, h, 0, h * 0.66);
    mist.addColorStop(0, U.rgba(BLUE, 0.085));
    mist.addColorStop(1, U.rgba(BLUE, 0));
    g.fillStyle = mist;
    g.fillRect(0, 0, w, h);

    // 暗角
    var cx = w / 2;
    var cy = h * 0.44;
    var vr = Math.sqrt(w * w + h * h) * 0.64;
    var vignette = g.createRadialGradient(cx, cy, vr * 0.3, cx, cy, vr);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(0,0,0,0.5)');
    g.fillStyle = vignette;
    g.fillRect(0, 0, w, h);

    this.bg = buf;
  };

  /** 生成光丝：远景多而细淡，近景少而粗亮。 */
  LightRain.prototype._buildDrops = function (env) {
    var rng = this.rng;
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var scale = U.clamp(unit / 900, 0.8, 1.6);
    var count = Math.max(120, Math.min(220, Math.round(BASE_COUNT * env.density)));
    var padX = h * 0.16;
    var padY = h * 0.2;
    var data = new Float32Array(count * STRIDE);

    for (var i = 0; i < count; i++) {
      var o = i * STRIDE;
      var z = Math.pow(rng(), 1.5); // 0 = 远，1 = 近
      data[o + F_X] = U.randRange(rng, -padX, w + padX);
      data[o + F_Y] = U.randRange(rng, -padY, h + padY);
      data[o + F_LEN] = unit * (0.03 + 0.095 * z) * U.randRange(rng, 0.8, 1.2);
      data[o + F_SPEED] = unit * (0.045 + 0.19 * z) * U.randRange(rng, 0.85, 1.15);
      data[o + F_ALPHA] = 0.14 + 0.3 * z;
      data[o + F_WIDTH] = (2.2 + 4.2 * z) * scale;
      data[o + F_Z] = z;
      data[o + F_TINT] = z > 0.55 ? 0 : 1;
    }

    this.count = count;
    this.data = data;
    this.scale = scale;
    this.padX = padX;
    this.padY = padY;
  };

  LightRain.prototype._build = function (env) {
    this._buildBackground(env);
    if (!this.streaks.length) {
      this.streaks = [buildStreak(9, 160, PALE), buildStreak(9, 160, BLUE)];
    }
    this._buildDrops(env);
  };

  LightRain.prototype.init = function (env) {
    this._build(env);
  };

  LightRain.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  LightRain.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var data = this.data;
    var count = this.count;
    var streaks = this.streaks;
    var rng = this.rng;
    var padX = this.padX;
    var padY = this.padY;
    var i;

    /* 1) 平滑后的调制量 */
    var speed = 0.6 + audio.level * 1.2; // 下落速度 ×0.6 ~ ×1.8
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var lenGain = 1 + audio.bass * 0.25; // 低频 → 长度 ≤ +25%
    var bright = (1 + audio.treble * 0.2) * (1 + this.lift * 0.12); // 高频/节拍 → 亮度

    /* 2) 静态背景 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.drawImage(this.bg.canvas, 0, 0, w, h);

    /* 3) 光丝：整层统一倾斜，局部坐标里保持竖直 */
    ctx.globalCompositeOperation = 'lighter';
    ctx.save();
    ctx.translate(w * 0.5, h * 0.5);
    ctx.rotate(TILT);
    ctx.translate(-w * 0.5, -h * 0.5);

    var spanX = w + padX * 2;
    var top = -padY;
    var bottom = h + padY;
    for (i = 0; i < count; i++) {
      var o = i * STRIDE;
      var len = data[o + F_LEN] * lenGain;
      var y = data[o + F_Y] + data[o + F_SPEED] * dt * speed;
      if (y - len > bottom) {
        y = top - len * rng();
        data[o + F_X] = -padX + rng() * spanX;
      }
      data[o + F_Y] = y;

      var alpha = data[o + F_ALPHA] * bright;
      if (alpha > 0.7) alpha = 0.7;
      var dw = data[o + F_WIDTH];
      ctx.globalAlpha = alpha;
      ctx.drawImage(streaks[data[o + F_TINT] | 0], data[o + F_X] - dw * 0.5, y - len, dw, len);
    }

    ctx.restore();
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'light-rain',
    index: 15,
    name: '光雨',
    nameEn: 'Light Rain',
    style: '光雨 · 细雨微光',
    description:
      '一百多条极细的竖向光丝以很小的倾角缓慢下落，长度与透明度各不相同，远细近粗、远淡近亮。' +
      '像夜里的细雨被微光照亮，安静而有纵深，适合做长时间播放的背景。',
    palette: ['#0a0d12', '#9fb8d8', '#dfe9f5', '#5d7ea8'],
    reactivity: [
      '整体响度 → 下落速度',
      '低频 → 光丝长度',
      '高频 → 光丝亮度',
      '节拍 → 平滑后的亮度微升'
    ],
    tech: [
      '光丝贴图用 ImageData 预渲染（横向高斯 + 纵向头亮尾淡）',
      '整层一次 ctx.rotate 统一倾斜，循环内只做 drawImage',
      '粒子状态放在 Float32Array，越界回绕并重新取横向位置'
    ],
    create: function () {
      return new LightRain();
    }
  });
})(window);
