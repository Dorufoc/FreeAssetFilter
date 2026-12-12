/*!
 * 效果 16 · 呼吸光晕 Breathing Orbs
 * ---------------------------------------------------------------------------
 * 风格：极简柔光 / 安静的房间氛围灯。
 * 视觉：四团非常大的柔光光晕浮在近乎全黑的基底上，各自以 8~13 秒的独立周期缓慢
 *       呼吸（明暗与尺度一起起伏），彼此之间留出大量留白；每团光晕内侧还有一圈
 *       极淡的柔边光环随呼吸缓慢外扩。整体没有硬边、没有闪烁，像一盏盏调得很暗的灯。
 *       与「流体渐变」的区别：光晕更少、尺度更大、留白更多；节奏是「呼吸」而不是
 *       「流动」；每团光晕的呼吸相位互相错开，不会同步明灭；也不叠加颗粒。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   低频 bass    → 光晕尺度呼吸（约 ±14%）
 *   整体 level   → 光晕亮度（约 ±18%）
 *   节拍 beat    → 经指数平滑后的轻微脉动（上升 ≤12/s、回落 ≤3/s）
 *   中频 mid     → 光晕漂移速度（×0.6~×1.8）
 *
 * 实现要点：
 *   1. 光晕预渲染成柔边贴图（alpha = (1-u)^2.3，中心没有硬芯、边缘渐隐到 0），
 *      每帧只做 drawImage + 'screen' 混合，不使用 shadowBlur / ctx.filter；
 *   2. 每团光晕有独立的呼吸周期与相位，暂停时靠 t 继续呼吸，画面不会静止；
 *   3. 细节层是内侧的柔边光环：用由粗到细三层低透明度描边叠出柔光，
 *      比整张贴图便宜得多，透明度也远低于光晕本身；
 *   4. 基底是一条缓存的径向渐变（中部略亮、四角压暗），一次填充同时充当底色与暗角；
 *   5. alpha 量化到 0.02、颜色串走 U.rgba 缓存，热路径不分配对象。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#0b0b10';
  var DEEP = '#17131f';
  var ROSE = '#ff8fab';
  var BLUE = '#7c9cff';
  var APRICOT = '#ffd6a5';
  var LILAC = '#bd95d5';

  var SPRITE_SIZE = 256;

  /**
   * 光晕定义：
   *   color 颜色；x/y 归一化「家」位置；r 相对屏幕对角线的半径；
   *   period 呼吸周期（秒）；phase 呼吸相位；fx/fy 漂移频率（Hz）；px/py 漂移相位；
   *   alpha 中心峰值透明度。
   */
  var ORBS = [
    { color: ROSE, x: 0.27, y: 0.37, r: 0.34, period: 10.4, phase: 0.0, fx: 0.019, fy: 0.015, px: 0.3, py: 1.9, alpha: 0.46 },
    { color: BLUE, x: 0.69, y: 0.3, r: 0.3, period: 13.1, phase: 2.2, fx: 0.016, fy: 0.021, px: 3.4, py: 0.7, alpha: 0.44 },
    { color: APRICOT, x: 0.48, y: 0.7, r: 0.36, period: 8.7, phase: 4.1, fx: 0.022, fy: 0.014, px: 1.6, py: 4.6, alpha: 0.42 },
    { color: LILAC, x: 0.85, y: 0.74, r: 0.25, period: 11.6, phase: 5.4, fx: 0.013, fy: 0.018, px: 5.2, py: 2.4, alpha: 0.34 }
  ];

  /** 预渲染超柔光晕：alpha = (1-u)^power，中心没有硬芯，边缘渐隐到 0。 */
  function buildGlow(size, hex, power) {
    var canvas = U.createCanvas(size, size);
    var g = canvas.getContext('2d');
    var r = size / 2;
    var grad = g.createRadialGradient(r, r, 0, r, r, r);
    var steps = 18;
    for (var i = 0; i <= steps; i++) {
      var u = i / steps;
      grad.addColorStop(u, U.rgba(hex, Math.pow(1 - u, power)));
    }
    g.fillStyle = grad;
    g.fillRect(0, 0, size, size);
    return canvas;
  }

  /**
   * @constructor
   */
  function BreathingOrbs() {
    this.glows = null; // 每团光晕的柔光贴图
    this.ringColor = null; // 每团光晕的光环颜色串
    this.baseGrad = null; // 基底渐变（尺寸变化时重建）
    this.builtRatio = 0; // 贴图是按哪个 pixelRatio 建的
    this.drift = 0; // 漂移相位（累积量，速度随中频变化）
    this.lift = 0; // 节拍脉动（平滑后）
    this.bassS = 0; // 平滑后的低频
    this.levelS = 0; // 平滑后的响度
  }

  BreathingOrbs.prototype._buildSprites = function () {
    var i;
    this.glows = [];
    this.ringColor = [];
    for (i = 0; i < ORBS.length; i++) {
      this.glows.push(buildGlow(SPRITE_SIZE, ORBS[i].color, 1.8));
      this.ringColor.push(U.rgba(ORBS[i].color, 1));
    }
  };

  BreathingOrbs.prototype._build = function (env) {
    if (!this.glows || this.builtRatio !== env.pixelRatio) {
      this._buildSprites();
      this.builtRatio = env.pixelRatio;
    }
    this.baseGrad = null;
  };

  BreathingOrbs.prototype.init = function (env) {
    this._build(env);
  };

  BreathingOrbs.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  BreathingOrbs.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var i;

    /* 1) 平滑后的调制量：漂移相位、节拍脉动、低频、响度 */
    this.drift += dt * (0.4 + audio.mid * 0.8);
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.bassS = U.damp(this.bassS, audio.bass, 6, dt);
    this.levelS = U.damp(this.levelS, audio.level, 6, dt);
    var grow = 1 + this.bassS * 0.14 + this.lift * 0.03;
    var bright = 0.82 + this.levelS * 0.18 + this.lift * 0.04;

    /* 2) 基底：一条径向渐变（中部略亮、四角压暗），既是底色也是暗角 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    if (!this.baseGrad) {
      var gx = w * 0.5;
      var gy = h * 0.48;
      var gr = Math.sqrt(w * w + h * h) * 0.64;
      this.baseGrad = ctx.createRadialGradient(gx, gy, 0, gx, gy, gr);
      this.baseGrad.addColorStop(0, DEEP);
      this.baseGrad.addColorStop(0.45, BASE);
      this.baseGrad.addColorStop(1, '#050507');
    }
    ctx.fillStyle = this.baseGrad;
    ctx.fillRect(0, 0, w, h);

    /* 3) 光晕（screen 混合，互相渗透而不过曝） */
    ctx.globalCompositeOperation = 'screen';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'medium';

    var diag = Math.sqrt(w * w + h * h);
    for (i = 0; i < ORBS.length; i++) {
      var o = ORBS[i];
      // 独立的呼吸相位：明暗与尺度一起缓慢起伏
      var breath = 0.5 + 0.5 * Math.sin((t * TAU) / o.period + o.phase);
      var cx = (o.x + Math.sin(this.drift * o.fx * TAU + o.px) * 0.05) * w;
      var cy = (o.y + Math.cos(this.drift * o.fy * TAU + o.py) * 0.05) * h;
      var rad = diag * o.r * (0.9 + breath * 0.2) * grow;

      var a = o.alpha * (0.72 + breath * 0.28) * bright;
      ctx.globalAlpha = Math.round(a * 50) / 50;
      ctx.drawImage(this.glows[i], cx - rad, cy - rad, rad * 2, rad * 2);

      /* 4) 细节层：内侧一圈极淡的柔边光环（由粗到细四层描边叠出柔光），随呼吸外扩 */
      var rr = rad * (0.54 + breath * 0.12);
      var ra = 0.014 * bright * (0.8 + breath * 0.4);
      ctx.strokeStyle = this.ringColor[i];
      ctx.globalAlpha = ra;
      ctx.lineWidth = rad * 0.075;
      ctx.beginPath();
      ctx.arc(cx, cy, rr, 0, TAU);
      ctx.stroke();
      ctx.lineWidth = rad * 0.045;
      ctx.beginPath();
      ctx.arc(cx, cy, rr, 0, TAU);
      ctx.stroke();
      ctx.lineWidth = rad * 0.024;
      ctx.beginPath();
      ctx.arc(cx, cy, rr, 0, TAU);
      ctx.stroke();
      ctx.lineWidth = rad * 0.01;
      ctx.beginPath();
      ctx.arc(cx, cy, rr, 0, TAU);
      ctx.stroke();
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'breathing-orbs',
    index: 16,
    name: '呼吸光晕',
    nameEn: 'Breathing Orbs',
    style: '呼吸光晕 · 极简柔光',
    description:
      '四团非常大的柔光光晕浮在近乎全黑的基底上，各自以 8~13 秒的独立周期缓慢呼吸，' +
      '彼此之间留出大量留白，像一盏盏调得很暗的氛围灯。' +
      '没有硬边与闪烁，光晕随低频起伏、随响度微微提亮。',
    palette: ['#0b0b10', '#ff8fab', '#7c9cff', '#ffd6a5', '#bd95d5'],
    reactivity: [
      '低频 → 光晕尺度呼吸',
      '整体响度 → 光晕亮度',
      '节拍 → 平滑后的轻微脉动',
      '中频 → 光晕漂移速度'
    ],
    tech: [
      '光晕与光环预渲染成柔边贴图，每帧只做 drawImage + screen 混合',
      '每团光晕有独立的呼吸周期与相位，暂停时靠 t 继续呼吸',
      '内侧柔边光环作为细节层，透明度远低于光晕',
      '基底线性渐变 + 暗角缓存，整幅画面都有内容'
    ],
    create: function () {
      return new BreathingOrbs();
    }
  });
})(window);
