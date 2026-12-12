/*!
 * MusicViz — 效果 13 · 粒子星轨 Orbit Particles
 * ---------------------------------------------------------------------------
 * 风格：精密星象仪 · 椭圆轨道上的稀疏粒子。
 * 视觉：六条极淡的椭圆轨道细线（alpha ≤ 0.15）围绕中心一团柔光展开，
 *       每条轨道上有两三颗粒子沿轨道缓慢运行并留下短拖尾；轨道外侧是
 *       一片极稀疏的微光点。整体像一台克制的星象仪，线条细、留白多。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   频带 bands   → 各轨道角速度（×0.55 ~ ×1.8，内圈取低频、外圈取高频）
 *   节拍 beat    → 经 damp 平滑后的轨道半径微胀（≤ +4%）
 *   整体 level   → 拖尾长度（×0.6 ~ ×1.8）
 *   高频 treble  → 粒子亮度（±15% 以内）
 *
 * 实现要点：
 *   1. 轨道线每帧用 ctx.ellipse 描 6 次细线，线宽 1px，透明度固定；
 *   2. 拖尾按「沿轨道回溯若干角度」逐点取样，分三档透明度提交，循环内不建对象；
 *   3. 粒子与轨道参数都放在 Float32Array 里，角度累加而非直接乘时间，角速度变化不跳变。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  /** 基底与主色。 */
  var BASE = '#070b14';
  var BLUE = '#9cc9ff';
  var PALE = '#e8f0ff';
  var DEEP = '#6f8fc9';

  /** 轨道参数表：半径比例（相对 unit）、压扁比例、倾角、方向、基础角速度、频带位置、线透明度。 */
  var ORBITS = [
    { rx: 0.14, squash: 0.52, tilt: -0.26, dir: 1, speed: 0.3, band: 0.08, alpha: 0.15, count: 2 },
    { rx: 0.215, squash: 0.46, tilt: -0.16, dir: -1, speed: 0.23, band: 0.24, alpha: 0.12, count: 3 },
    { rx: 0.295, squash: 0.56, tilt: -0.22, dir: 1, speed: 0.18, band: 0.4, alpha: 0.13, count: 2 },
    { rx: 0.385, squash: 0.44, tilt: -0.1, dir: -1, speed: 0.145, band: 0.56, alpha: 0.1, count: 3 },
    { rx: 0.48, squash: 0.54, tilt: -0.18, dir: 1, speed: 0.115, band: 0.72, alpha: 0.11, count: 2 },
    { rx: 0.585, squash: 0.46, tilt: -0.06, dir: -1, speed: 0.09, band: 0.9, alpha: 0.08, count: 3 }
  ];

  var O_STRIDE = 8; // rx, ry, cosTilt, sinTilt, dir, speed, band, alpha
  var P_STRIDE = 7; // orbit, angle, size, alpha, trail, phase, big
  var S_STRIDE = 6; // x, y, r, alpha, phase, freq

  var TRAIL_STEPS = 12;
  var BASE_STARS = 54;

  /**
   * @constructor
   */
  function OrbitParticles() {
    this.rng = U.createRng(1307);
    this.bg = null; // 静态背景缓冲
    this.glow = null; // 中心柔光贴图
    this.core = null; // 中心亮芯贴图
    this.head = null; // 粒子头贴图
    this.star = null; // 远景微光点贴图
    this.orbits = null; // Float32Array
    this.orbitCount = 0;
    this.parts = null; // Float32Array
    this.partCount = 0;
    this.stars = null; // Float32Array
    this.starCount = 0;
    this.lineStyles = []; // 缓存的轨道线颜色串
    this.trailStyle = '';
    this.scale = 1;
    this.lift = 0; // 节拍微胀（平滑后）
    this.cx = 0;
    this.cy = 0;
  }

  /** 柔光贴图（无白芯，缓慢衰减）。 */
  function buildSoft(radius, hex, inner) {
    var canvas = U.createCanvas(radius * 2, radius * 2);
    var g = canvas.getContext('2d');
    var grad = g.createRadialGradient(radius, radius, 0, radius, radius, radius);
    grad.addColorStop(0, U.rgba(hex, inner));
    grad.addColorStop(0.4, U.rgba(hex, inner * 0.42));
    grad.addColorStop(0.75, U.rgba(hex, inner * 0.1));
    grad.addColorStop(1, U.rgba(hex, 0));
    g.fillStyle = grad;
    g.fillRect(0, 0, radius * 2, radius * 2);
    return canvas;
  }

  /** 预渲染静态背景：深蓝基底 + 中部冷雾 + 暗角。 */
  OrbitParticles.prototype._buildBackground = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var buf = env.createBuffer(w, h);
    var g = buf.ctx;

    g.fillStyle = BASE;
    g.fillRect(0, 0, w, h);

    var haze = g.createRadialGradient(w * 0.5, h * 0.5, 0, w * 0.5, h * 0.5, unit * 1.05);
    haze.addColorStop(0, U.rgba(DEEP, 0.17));
    haze.addColorStop(0.55, U.rgba(DEEP, 0.06));
    haze.addColorStop(1, U.rgba(DEEP, 0));
    g.fillStyle = haze;
    g.fillRect(0, 0, w, h);

    var cx = w / 2;
    var cy = h * 0.46;
    var vr = Math.sqrt(w * w + h * h) * 0.64;
    var vignette = g.createRadialGradient(cx, cy, vr * 0.3, cx, cy, vr);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(0,0,0,0.52)');
    g.fillStyle = vignette;
    g.fillRect(0, 0, w, h);

    this.bg = buf;
  };

  /** 生成轨道、粒子与远景微光点。 */
  OrbitParticles.prototype._buildOrbits = function (env) {
    var rng = this.rng;
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var scale = U.clamp(unit / 900, 0.8, 1.6);

    var orbitCount = ORBITS.length;
    var orbits = new Float32Array(orbitCount * O_STRIDE);
    var partTotal = 0;
    var i;
    for (i = 0; i < orbitCount; i++) {
      partTotal += ORBITS[i].count;
    }
    var parts = new Float32Array(partTotal * P_STRIDE);

    var p = 0;
    for (i = 0; i < orbitCount; i++) {
      var def = ORBITS[i];
      var o = i * O_STRIDE;
      orbits[o] = def.rx * unit;
      orbits[o + 1] = def.rx * unit * def.squash;
      orbits[o + 2] = Math.cos(def.tilt);
      orbits[o + 3] = Math.sin(def.tilt);
      orbits[o + 4] = def.dir;
      orbits[o + 5] = def.speed;
      orbits[o + 6] = def.band;
      orbits[o + 7] = def.alpha;
      this.lineStyles[i] = U.rgba(BLUE, def.alpha);

      for (var k = 0; k < def.count; k++) {
        var q = p * P_STRIDE;
        parts[q] = i;
        parts[q + 1] = (k / def.count) * TAU + rng() * 0.9;
        parts[q + 2] = U.randRange(rng, 2.6, 4.6) * scale;
        parts[q + 3] = U.randRange(rng, 0.36, 0.6);
        parts[q + 4] = U.randRange(rng, 0.16, 0.3);
        parts[q + 5] = rng() * TAU;
        parts[q + 6] = k === 0 && i % 2 === 0 ? 1 : 0; // 隔条轨道放一颗略大的「行星」
        p++;
      }
    }

    var starCount = Math.max(24, Math.round(BASE_STARS * env.density));
    var stars = new Float32Array(starCount * S_STRIDE);
    for (i = 0; i < starCount; i++) {
      var s = i * S_STRIDE;
      stars[s] = rng() * w;
      stars[s + 1] = rng() * h;
      stars[s + 2] = U.randRange(rng, 1.1, 2.4) * scale;
      stars[s + 3] = U.randRange(rng, 0.06, 0.2);
      stars[s + 4] = rng() * TAU;
      stars[s + 5] = U.randRange(rng, 0.25, 0.9);
    }

    this.orbits = orbits;
    this.orbitCount = orbitCount;
    this.parts = parts;
    this.partCount = partTotal;
    this.stars = stars;
    this.starCount = starCount;
    this.scale = scale;
    this.cx = w * 0.5;
    this.cy = h * 0.5;
  };

  OrbitParticles.prototype._build = function (env) {
    this._buildBackground(env);
    if (!this.glow) {
      this.glow = buildSoft(96, BLUE, 0.55);
      this.core = buildSoft(48, PALE, 0.9);
      this.head = U.createGlowSprite(10, PALE, 0.92);
      this.star = U.createGlowSprite(5, BLUE, 0.7);
      this.trailStyle = U.rgba(PALE, 1);
    }
    this._buildOrbits(env);
  };

  OrbitParticles.prototype.init = function (env) {
    this._build(env);
  };

  OrbitParticles.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  OrbitParticles.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var orbits = this.orbits;
    var parts = this.parts;
    var stars = this.stars;
    var cx = this.cx;
    var cy = this.cy;
    var i;
    var k;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var swell = 1 + this.lift * 0.04; // 节拍 → 轨道半径微胀
    var trailGain = 0.6 + audio.level * 1.2; // 响度 → 拖尾长度
    var headGain = 0.85 + audio.treble * 0.3; // 高频 → 粒子亮度
    var coreGain = 1 + audio.bass * 0.15;

    /* 2) 静态背景 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.drawImage(this.bg.canvas, 0, 0, w, h);

    /* 3) 远景微光点：极稀疏，各自缓慢明灭 */
    ctx.globalCompositeOperation = 'lighter';
    var star = this.star;
    for (i = 0; i < this.starCount; i++) {
      var s = i * S_STRIDE;
      var sr = stars[s + 2];
      ctx.globalAlpha = stars[s + 3] * (0.62 + 0.38 * Math.sin(t * stars[s + 5] + stars[s + 4]));
      ctx.drawImage(star, stars[s] - sr, stars[s + 1] - sr, sr * 2, sr * 2);
    }

    /* 4) 中心柔光 */
    ctx.globalCompositeOperation = 'screen';
    var gr = env.unit * 0.27 * coreGain;
    ctx.globalAlpha = 0.5 + this.lift * 0.05;
    ctx.drawImage(this.glow, cx - gr, cy - gr, gr * 2, gr * 2);
    var cr = env.unit * 0.055 * coreGain;
    ctx.globalAlpha = 0.55 + this.lift * 0.06;
    ctx.drawImage(this.core, cx - cr, cy - cr, cr * 2, cr * 2);

    /* 5) 轨道细线 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.lineWidth = 1;
    for (i = 0; i < this.orbitCount; i++) {
      var o = i * O_STRIDE;
      ctx.strokeStyle = this.lineStyles[i];
      ctx.beginPath();
      ctx.ellipse(
        cx,
        cy,
        orbits[o] * swell,
        orbits[o + 1] * swell,
        Math.atan2(orbits[o + 3], orbits[o + 2]),
        0,
        TAU
      );
      ctx.stroke();
    }

    /* 6) 粒子拖尾与头部 */
    ctx.globalCompositeOperation = 'lighter';
    ctx.strokeStyle = this.trailStyle;
    ctx.lineWidth = 1.2 * this.scale;
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    var head = this.head;
    for (i = 0; i < this.partCount; i++) {
      var q = i * P_STRIDE;
      var oi = parts[q] * O_STRIDE;
      var rx = orbits[oi] * swell;
      var ry = orbits[oi + 1] * swell;
      var ct = orbits[oi + 2];
      var st = orbits[oi + 3];
      var dir = orbits[oi + 4];

      // 角速度：基础速度 × 频带调制（内圈低频、外圈高频）
      var band = audio.sampleBands(orbits[oi + 6]);
      var angle = parts[q + 1] + dir * orbits[oi + 5] * (0.55 + band * 1.25) * dt;
      if (angle > TAU) angle -= TAU;
      else if (angle < 0) angle += TAU;
      parts[q + 1] = angle;

      // 轨道远端（上半圈）略暗略小，带一点前后纵深
      var depth = 0.5 + 0.5 * Math.sin(angle);
      var baseAlpha = parts[q + 3] * headGain * (0.55 + 0.45 * depth);
      if (baseAlpha > 0.7) baseAlpha = 0.7;

      var span = parts[q + 4] * trailGain;
      var headX = cx;
      var headY = cy;
      ctx.globalAlpha = baseAlpha * 0.5;
      ctx.beginPath();
      for (k = 0; k <= TRAIL_STEPS; k++) {
        var a = angle - dir * span * (k / TRAIL_STEPS);
        var lx = rx * Math.cos(a);
        var ly = ry * Math.sin(a);
        var px = cx + lx * ct - ly * st;
        var py = cy + lx * st + ly * ct;
        if (k === 0) {
          ctx.moveTo(px, py);
          headX = px;
          headY = py;
        } else {
          ctx.lineTo(px, py);
        }
        if (k === 4 || k === 8) {
          ctx.stroke();
          ctx.globalAlpha = baseAlpha * (k === 4 ? 0.26 : 0.12);
          ctx.beginPath();
          ctx.moveTo(px, py);
        }
      }
      ctx.stroke();

      var hr = parts[q + 2] * (parts[q + 6] > 0.5 ? 1.7 : 1) * (0.8 + 0.2 * depth);
      ctx.globalAlpha = baseAlpha;
      ctx.drawImage(head, headX - hr, headY - hr, hr * 2, hr * 2);
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'orbit-particles',
    index: 13,
    name: '粒子星轨',
    nameEn: 'Orbit Particles',
    style: '粒子星轨 · 椭圆轨道',
    description:
      '六条极淡的椭圆轨道围绕中心柔光展开，每条轨道上有稀疏的粒子缓慢运行并留下短拖尾。' +
      '像一台精密而克制的星象仪，线条细、留白多，节奏感来自轨道角速度的细微变化。',
    palette: ['#070b14', '#9cc9ff', '#e8f0ff', '#6f8fc9'],
    reactivity: [
      '频带 → 各轨道角速度（内圈低频、外圈高频）',
      '节拍 → 平滑后的轨道半径微胀',
      '整体响度 → 拖尾长度',
      '高频 → 粒子亮度'
    ],
    tech: [
      'ctx.ellipse 描 6 条 1px 轨道细线，透明度固定 ≤ 0.15',
      '拖尾沿轨道回溯取样，分三档透明度批量描边',
      '角度累加而非乘时间，角速度随频带变化时不跳变'
    ],
    create: function () {
      return new OrbitParticles();
    }
  });
})(window);
