/*!
 * 效果 20 · 日冕光晕 Corona Glow
 * ---------------------------------------------------------------------------
 * 风格：日冕 / 月晕的高级感版本。
 * 视觉：画面偏心位置有一团柔和的光核，向外是三层由暖到冷的宽大光晕（米白 → 暖金 →
 *       橙 → 紫），再往外是几十根极细、缓慢旋转的放射光丝；光丝从光核边缘出发、
 *       向外渐隐，透明度不超过 0.35，不会变成放射状硬线。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   低频 bass         → 光晕半径（约 ±22%）
 *   频带 bandsSmooth  → 每根光丝的长度（光丝按黄金比散布取不同频带）
 *   节拍 beat         → 经指数平滑后的光晕脉动（上升 ≤12/s、回落 ≤3/s）
 *   高频 treble       → 光丝细微闪烁
 *
 * 实现要点：
 *   1. 光核与三层光晕都是预渲染的柔边贴图（alpha = (1-u)^power，无硬芯），
 *      每帧只做 drawImage + 'screen' 混合；
 *   2. 光丝是一张 8×256 的柔边贴图（横向 (1-u²)² 渐隐、纵向向外渐隐到 0），
 *      每根光丝用 setTransform 旋转后 drawImage 拉伸到目标长度，热路径零分配；
 *   3. 光丝数量按画质密度缩放（18~52 根），基底径向渐变同时充当暗角。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#0b0a12';
  var DEEP = '#171426';
  var GOLD = '#ffd9a0';
  var ORANGE = '#ff9e6d';
  var CREAM = '#fff3d6';
  var PURPLE = '#8a7bd8';

  var FIL_W = 8; // 光丝贴图宽（设备像素）
  var FIL_H = 256; // 光丝贴图高
  var MAX_FIL = 78;

  /** 预渲染一根光丝：横向 (1-u²)² 渐隐，纵向从内向外渐隐到 0。 */
  function buildFilament(hex) {
    var canvas = U.createCanvas(FIL_W, FIL_H);
    var g = canvas.getContext('2d');
    var gx = g.createLinearGradient(0, 0, FIL_W, 0);
    for (var i = 0; i <= 8; i++) {
      var u = (i / 8) * 2 - 1;
      gx.addColorStop(i / 8, U.rgba(hex, Math.pow(1 - u * u, 2)));
    }
    g.fillStyle = gx;
    g.fillRect(0, 0, FIL_W, FIL_H);
    g.globalCompositeOperation = 'destination-in';
    var gy = g.createLinearGradient(0, 0, 0, FIL_H);
    gy.addColorStop(0, 'rgba(0,0,0,0)');
    gy.addColorStop(0.07, 'rgba(0,0,0,1)');
    gy.addColorStop(0.42, 'rgba(0,0,0,0.5)');
    gy.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = gy;
    g.fillRect(0, 0, FIL_W, FIL_H);
    return canvas;
  }

  /** 预渲染一团超柔光晕：alpha = (1-u)^power，中心没有硬芯。 */
  function buildGlow(size, hex, power) {
    var canvas = U.createCanvas(size, size);
    var g = canvas.getContext('2d');
    var r = size / 2;
    var grad = g.createRadialGradient(r, r, 0, r, r, r);
    for (var i = 0; i <= 18; i++) {
      var u = i / 18;
      grad.addColorStop(u, U.rgba(hex, Math.pow(1 - u, power)));
    }
    g.fillStyle = grad;
    g.fillRect(0, 0, size, size);
    return canvas;
  }

  /** 让画布的局部 +y 轴指向 dir 方向、原点落在 (tx, ty)。 */
  function setRot(ctx, pr, dir, tx, ty) {
    var c = Math.cos(dir);
    var s = Math.sin(dir);
    ctx.setTransform(pr * s, -pr * c, pr * c, pr * s, pr * tx, pr * ty);
  }

  /**
   * @constructor
   */
  function CoronaGlow() {
    this.core = null; // 光核贴图
    this.haloIn = null; // 内层暖金光晕
    this.haloMid = null; // 中层橙光晕
    this.haloOut = null; // 外层紫光晕
    this.filThin = null; // 细光丝贴图
    this.filWide = null; // 略宽的光丝贴图
    this.baseGrad = null;
    this.builtRatio = 0;
    this.filAngle = new Float32Array(MAX_FIL); // 光丝角度抖动
    this.filBand = new Float32Array(MAX_FIL); // 取哪个频带（0~1）
    this.filLen = new Float32Array(MAX_FIL); // 长度系数
    this.filPhase = new Float32Array(MAX_FIL); // 闪烁/摆动相位
    this.filWideFlag = new Uint8Array(MAX_FIL); // 是否为略宽的那一层
    this.rot = 0; // 光丝整体旋转角（累积量）
    this.lift = 0; // 节拍脉动（平滑后）
    this.bassS = 0;
    this.levelS = 0;
    this.trebleS = 0;
    this._seed();
  }

  /** 固定种子生成光丝布局：角度微抖动，频带按黄金比散布（实际角度按当前根数均分）。 */
  CoronaGlow.prototype._seed = function () {
    var rng = U.createRng(2024);
    for (var i = 0; i < MAX_FIL; i++) {
      this.filAngle[i] = U.randRange(rng, -0.03, 0.03);
      this.filBand[i] = (i * 0.6180339887) % 1;
      this.filLen[i] = U.randRange(rng, 0.68, 1.16);
      this.filPhase[i] = rng() * TAU;
      this.filWideFlag[i] = i % 3 === 0 ? 1 : 0;
    }
  };

  CoronaGlow.prototype._build = function (env) {
    if (!this.core || this.builtRatio !== env.pixelRatio) {
      this.core = buildGlow(128, CREAM, 2.0);
      this.haloIn = buildGlow(192, GOLD, 2.3);
      this.haloMid = buildGlow(224, ORANGE, 2.5);
      this.haloOut = buildGlow(256, PURPLE, 2.4);
      this.filThin = buildFilament(CREAM);
      this.filWide = buildFilament(GOLD);
      this.builtRatio = env.pixelRatio;
    }
    this.baseGrad = null;
  };

  CoronaGlow.prototype.init = function (env) {
    this._build(env);
  };

  CoronaGlow.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  CoronaGlow.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var pr = env.pixelRatio;
    var diag = Math.sqrt(w * w + h * h);
    var i;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.bassS = U.damp(this.bassS, audio.bass, 5, dt);
    this.levelS = U.damp(this.levelS, audio.level, 6, dt);
    this.trebleS = U.damp(this.trebleS, audio.treble, 8, dt);
    this.rot += dt * (0.012 + this.levelS * 0.02);

    /* 2) 几何：光核在画面偏心位置（略偏左上，避开两侧面板） */
    var cx = w * 0.45;
    var cy = h * 0.43;
    var coreR = diag * 0.046;
    var pulse = 1 + this.bassS * 0.22 + this.lift * 0.05;

    /* 3) 基底：以光核为中心、由内向外压暗的径向渐变（同时充当暗角） */
    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    if (!this.baseGrad) {
      var br = diag * 0.72;
      this.baseGrad = ctx.createRadialGradient(cx, cy, 0, cx, cy, br);
      this.baseGrad.addColorStop(0, DEEP);
      this.baseGrad.addColorStop(0.5, BASE);
      this.baseGrad.addColorStop(1, '#050409');
    }
    ctx.fillStyle = this.baseGrad;
    ctx.fillRect(0, 0, w, h);

    /* 4) 三层光晕 + 光核（screen 混合，由冷到暖叠出层次） */
    ctx.globalCompositeOperation = 'screen';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'medium';
    var r;
    r = diag * 0.42 * (1 + this.bassS * 0.1 + this.lift * 0.02);
    ctx.globalAlpha = 0.11;
    ctx.drawImage(this.haloOut, cx - r, cy - r, r * 2, r * 2);
    r = diag * 0.25 * pulse;
    ctx.globalAlpha = Math.round((0.2 + this.lift * 0.02) * 50) / 50;
    ctx.drawImage(this.haloMid, cx - r, cy - r, r * 2, r * 2);
    r = diag * 0.18 * pulse;
    ctx.globalAlpha = Math.round((0.3 + this.lift * 0.03) * 50) / 50;
    ctx.drawImage(this.haloIn, cx - r, cy - r, r * 2, r * 2);
    r = coreR * (1 + this.lift * 0.06);
    ctx.globalAlpha = 0.3;
    ctx.drawImage(this.core, cx - r, cy - r, r * 2, r * 2);

    /* 5) 放射光丝：长度取自平滑频带，整体缓慢旋转，高频让它们细微闪烁 */
    var dn = U.clamp01((env.density - 0.32) / 0.68);
    var filCount = Math.round(18 + 34 * dn);
    var innerR = coreR * 0.85;
    var maxLen = diag * 0.24;
    for (i = 0; i < filCount; i++) {
      var band = audio.sampleBands(this.filBand[i]);
      var ang =
        (i / filCount) * TAU + this.filAngle[i] + this.rot + 0.03 * Math.sin(t * 0.21 + this.filPhase[i]);
      var len = maxLen * this.filLen[i] * (0.3 + 0.7 * band) * (1 + this.bassS * 0.1);
      var wide = this.filWideFlag[i];
      var flick = 1 + 0.14 * Math.sin(t * 6.3 + this.filPhase[i] * 3) * this.trebleS;
      var a = (wide ? 0.11 : 0.16) * (0.55 + 0.45 * band) * flick;
      var wid = wide ? 11 : 6;
      ctx.globalAlpha = a > 0.35 ? 0.35 : a;
      setRot(ctx, pr, ang, cx, cy);
      ctx.drawImage(wide ? this.filWide : this.filThin, -wid / 2, innerR, wid, len);
    }

    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'corona-glow',
    index: 20,
    name: '日冕光晕',
    nameEn: 'Corona Glow',
    style: '日冕光晕 · 天体柔光',
    description:
      '画面偏心位置的一团柔和光核，向外是三层由暖到冷的宽大光晕，' +
      '再往外是几十根极细、缓慢旋转的放射光丝。' +
      '光丝向外渐隐、透明度很低，像日冕或月晕的高级感版本。',
    palette: ['#0b0a12', '#ffd9a0', '#ff9e6d', '#fff3d6', '#8a7bd8'],
    reactivity: [
      '低频 → 光晕半径',
      '频带 → 光丝长度',
      '节拍 → 平滑后的光晕脉动',
      '高频 → 光丝细微闪烁'
    ],
    tech: [
      '光核与三层光晕都是预渲染柔边贴图，每帧 drawImage + screen 混合',
      '光丝是一张 8×256 柔边贴图，旋转后拉伸到目标长度',
      '光丝按黄金比散布取频带，数量随画质密度缩放（18~52 根）'
    ],
    create: function () {
      return new CoronaGlow();
    }
  });
})(window);
