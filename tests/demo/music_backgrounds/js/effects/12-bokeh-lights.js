/*!
 * MusicViz — 效果 12 · 散景光斑 Bokeh Lights
 * ---------------------------------------------------------------------------
 * 风格：失焦光晕 · 城市夜景的散景。
 * 视觉：二十多个大而柔的失焦圆形光斑缓慢漂移、彼此重叠，单斑透明度很低（≤ 0.35），
 *       边缘带一圈极淡的亮环；远处另有几团更大的雾状光晕垫底，形成景深。
 *       用 screen 混合让重叠处自然叠亮而不过曝，没有硬边与闪烁。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   整体 level   → 光斑透明度（±16%）与尺寸（≤ +14%）
 *   低频 bass    → 半径呼吸（≤ +11%）
 *   节拍 beat    → 经 damp 平滑后的柔光提亮（不闪白）
 *   高频 treble  → 亮环边缘亮度
 *
 * 实现要点：
 *   1. 「柔边圆盘」与「极淡亮环」各预渲染成贴图，循环里只做 drawImage；
 *   2. 屏幕混合（screen）让光斑重叠处柔和过渡，避免叠加过曝；
 *   3. 光斑状态放在 Float32Array 里，越界时带半径余量回绕，不会突然出现或消失。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  /** 基底与主色。 */
  var BASE = '#10121a';
  var GOLD = '#f6c177';
  var ROSE = '#ea9ab2';
  var TEAL = '#7fb7be';
  var WHITE = '#f4f1ea';
  /** 光斑取色（金色偏多，符合夜景路灯的分布）。 */
  var TINTS = [GOLD, GOLD, GOLD, ROSE, TEAL, WHITE];

  /** 贴图半径（设备像素无关，绘制时缩放）。 */
  var SPRITE_R = 96;

  var STRIDE = 10;
  var F_X = 0;
  var F_Y = 1;
  var F_VX = 2;
  var F_VY = 3;
  var F_R = 4;
  var F_A = 5;
  var F_TINT = 6;
  var F_PH = 7;
  var F_WF = 8;
  var F_KIND = 9;

  /** density = 1 时的光斑数量。 */
  var BASE_DISCS = 26;
  var BASE_HAZE = 5;

  /**
   * 用解析剖面 + 抖动预渲染贴图。
   * 大面积低透明度渐变在 8bit 下会出现同心色带，逐像素加 ±0.5 级抖动即可打散。
   */
  function buildSprite(radius, hex, seed, profile) {
    var size = radius * 2;
    var canvas = U.createCanvas(size, size);
    var g = canvas.getContext('2d');
    var image = g.createImageData(size, size);
    var rgb = U.hexToRgb(hex);
    var data = image.data;
    var rng = U.createRng(seed);
    for (var y = 0; y < size; y++) {
      for (var x = 0; x < size; x++) {
        var dx = x + 0.5 - radius;
        var dy = y + 0.5 - radius;
        var d = Math.sqrt(dx * dx + dy * dy) / radius;
        var i = (y * size + x) * 4;
        data[i] = rgb.r;
        data[i + 1] = rgb.g;
        data[i + 2] = rgb.b;
        if (d >= 1) {
          data[i + 3] = 0;
        } else {
          var a = Math.round(profile(d) * 255 + (rng() - 0.5));
          data[i + 3] = a < 0 ? 0 : a > 255 ? 255 : a;
        }
      }
    }
    g.putImageData(image, 0, 0);
    return canvas;
  }

  /** 失焦圆盘剖面：内部略平、边缘略亮（真实散景的典型剖面），再平滑衰减到 0。 */
  function discProfile(d) {
    var body = 0.5 + 0.16 * d * d;
    var rim = 0.2 * Math.exp(-Math.pow((d - 0.86) / 0.05, 2));
    var edge = 1 - U.smoothstep(0.86, 1, d);
    return (body + rim) * edge;
  }

  /** 亮环剖面：只在圆盘边缘画一圈极细的亮线。 */
  function ringProfile(d) {
    return Math.exp(-Math.pow((d - 0.93) / 0.03, 2));
  }

  /** 远景雾斑剖面：无边缘的柔光。 */
  function hazeProfile(d) {
    return 0.7 * Math.pow(1 - d, 1.6);
  }

  /**
   * @constructor
   */
  function BokehLights() {
    this.rng = U.createRng(1207);
    this.bg = null; // 静态背景缓冲
    this.discs = []; // 各色圆盘贴图
    this.rings = []; // 各色亮环贴图
    this.haze = null; // 远景雾斑贴图
    this.data = null; // Float32Array 光斑状态
    this.count = 0;
    this.scale = 1;
    this.clock = 0; // 漂移时钟（速度随响度变化）
    this.lift = 0; // 节拍柔光（平滑后）
  }

  /** 预渲染静态背景：深色基底 + 冷暖两处极淡的雾 + 暗角。 */
  BokehLights.prototype._buildBackground = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var buf = env.createBuffer(w, h);
    var g = buf.ctx;

    g.fillStyle = BASE;
    g.fillRect(0, 0, w, h);

    // 中部偏上的冷灰青雾气
    var cool = g.createRadialGradient(w * 0.42, h * 0.34, 0, w * 0.42, h * 0.34, unit * 0.85);
    cool.addColorStop(0, U.rgba(TEAL, 0.085));
    cool.addColorStop(0.6, U.rgba(TEAL, 0.03));
    cool.addColorStop(1, U.rgba(TEAL, 0));
    g.fillStyle = cool;
    g.fillRect(0, 0, w, h);

    // 右下角的暖金余光
    var warm = g.createRadialGradient(w * 0.78, h * 0.8, 0, w * 0.78, h * 0.8, unit * 0.75);
    warm.addColorStop(0, U.rgba(GOLD, 0.075));
    warm.addColorStop(0.6, U.rgba(ROSE, 0.025));
    warm.addColorStop(1, U.rgba(ROSE, 0));
    g.fillStyle = warm;
    g.fillRect(0, 0, w, h);

    // 暗角
    var cx = w / 2;
    var cy = h * 0.46;
    var vr = Math.sqrt(w * w + h * h) * 0.62;
    var vignette = g.createRadialGradient(cx, cy, vr * 0.34, cx, cy, vr);
    vignette.addColorStop(0, 'rgba(0,0,0,0)');
    vignette.addColorStop(1, 'rgba(0,0,0,0.46)');
    g.fillStyle = vignette;
    g.fillRect(0, 0, w, h);

    this.bg = buf;
  };

  /** 生成光斑：先垫几团远景雾斑，再撒主光斑。 */
  BokehLights.prototype._buildDiscs = function (env) {
    var rng = this.rng;
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var scale = U.clamp(unit / 900, 0.8, 1.6);
    var discCount = Math.max(12, Math.round(BASE_DISCS * env.density));
    var hazeCount = Math.max(3, Math.round(BASE_HAZE * env.density));
    var count = discCount + hazeCount;
    var data = new Float32Array(count * STRIDE);

    for (var i = 0; i < count; i++) {
      var o = i * STRIDE;
      var isHaze = i >= discCount;
      var z = isHaze ? 0 : rng();
      var r = isHaze
        ? U.randRange(rng, 0.24, 0.36) * unit
        : (0.05 + 0.115 * Math.pow(z, 1.3)) * unit;

      data[o + F_X] = rng() * w;
      data[o + F_Y] = rng() * h;

      // 缓慢漂移：越大的光斑越慢
      var speed = (isHaze ? 1.6 : U.randRange(rng, 2.2, 7.5)) * scale;
      var ang = rng() * TAU;
      data[o + F_VX] = Math.cos(ang) * speed;
      data[o + F_VY] = Math.sin(ang) * speed * 0.7;
      data[o + F_R] = r;
      data[o + F_A] = isHaze ? U.randRange(rng, 0.05, 0.085) : U.randRange(rng, 0.11, 0.34);
      data[o + F_TINT] = isHaze ? 0 : (rng() * TINTS.length) | 0;
      data[o + F_PH] = rng() * TAU;
      data[o + F_WF] = U.randRange(rng, 0.05, 0.16);
      data[o + F_KIND] = isHaze ? 1 : 0;
    }

    this.count = count;
    this.data = data;
    this.scale = scale;
  };

  BokehLights.prototype._build = function (env) {
    this._buildBackground(env);
    if (!this.discs.length) {
      for (var i = 0; i < TINTS.length; i++) {
        this.discs.push(buildSprite(SPRITE_R, TINTS[i], 1201 + i, discProfile));
        this.rings.push(buildSprite(SPRITE_R, TINTS[i], 1231 + i, ringProfile));
      }
      this.haze = buildSprite(SPRITE_R, TEAL, 1261, hazeProfile);
    }
    this._buildDiscs(env);
  };

  BokehLights.prototype.init = function (env) {
    this._build(env);
  };

  BokehLights.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  BokehLights.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var data = this.data;
    var count = this.count;
    var discs = this.discs;
    var rings = this.rings;
    var haze = this.haze;
    var scale = this.scale;
    var i;

    /* 1) 平滑后的调制量 */
    var speed = 0.6 + audio.level * 1.2;
    this.clock += dt * speed;
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var clock = this.clock;
    var grow = 1 + audio.level * 0.14 + audio.bass * 0.11; // 尺寸 ≤ +25%
    var alphaGain = (0.84 + audio.level * 0.32) * (1 + this.lift * 0.06); // 透明度 ±16% 以内
    var ringGain = 0.05 + audio.treble * 0.3; // 高频 → 亮环

    /* 2) 静态背景 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.drawImage(this.bg.canvas, 0, 0, w, h);

    /* 3) 光斑：screen 混合，重叠处柔和叠亮 */
    ctx.globalCompositeOperation = 'screen';
    for (i = 0; i < count; i++) {
      var o = i * STRIDE;
      var isHaze = data[o + F_KIND] > 0.5;
      var r = data[o + F_R];
      var ph = data[o + F_PH];
      var wf = data[o + F_WF];

      var x = data[o + F_X] + (data[o + F_VX] + Math.sin(clock * wf + ph) * 3 * scale) * dt * speed;
      var y = data[o + F_Y] + (data[o + F_VY] + Math.cos(clock * wf * 1.3 + ph) * 2.4 * scale) * dt * speed;
      var margin = r * 1.25 + 8;
      if (x < -margin) x += w + margin * 2;
      else if (x > w + margin) x -= w + margin * 2;
      if (y < -margin) y += h + margin * 2;
      else if (y > h + margin) y -= h + margin * 2;
      data[o + F_X] = x;
      data[o + F_Y] = y;

      // 各自缓慢的明暗起伏，避免所有光斑同步
      var breathe = 0.86 + 0.14 * Math.sin(t * wf * 2.2 + ph * 2.3);
      var alpha = data[o + F_A] * alphaGain * breathe;
      if (alpha > 0.35) alpha = 0.35;
      var size = r * (isHaze ? 1 + (grow - 1) * 0.5 : grow);

      if (isHaze) {
        ctx.globalAlpha = alpha;
        ctx.drawImage(haze, x - size, y - size, size * 2, size * 2);
      } else {
        var tint = data[o + F_TINT] | 0;
        ctx.globalAlpha = alpha;
        ctx.drawImage(discs[tint], x - size, y - size, size * 2, size * 2);
        var ringAlpha = ringGain * breathe;
        if (ringAlpha > 0.02) {
          ctx.globalAlpha = ringAlpha > 0.35 ? 0.35 : ringAlpha;
          ctx.drawImage(rings[tint], x - size, y - size, size * 2, size * 2);
        }
      }
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'bokeh-lights',
    index: 12,
    name: '散景光斑',
    nameEn: 'Bokeh Lights',
    style: '散景光斑 · 失焦光晕',
    description:
      '二十多个大而柔的失焦圆形光斑缓慢漂移、彼此重叠，边缘带一圈极淡的亮环，' +
      '像城市夜景的散景。单斑透明度很低，重叠处柔和过渡，适合做沉浸感很强的背景。',
    palette: ['#10121a', '#f6c177', '#ea9ab2', '#7fb7be', '#f4f1ea'],
    reactivity: [
      '整体响度 → 光斑透明度与尺寸',
      '低频 → 半径呼吸',
      '节拍 → 平滑后的柔光（不闪白）',
      '高频 → 亮环边缘亮度'
    ],
    tech: [
      '圆盘与亮环按解析剖面预渲染并加抖动，避免低透明度色带',
      'screen 混合让重叠光斑柔和叠亮而不过曝',
      '带半径余量的越界回绕，光斑不会突然出现或消失'
    ],
    create: function () {
      return new BokehLights();
    }
  });
})(window);
