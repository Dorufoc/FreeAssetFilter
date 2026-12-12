/*!
 * 效果 19 · 柔光束 Light Shafts
 * ---------------------------------------------------------------------------
 * 风格：清晨透过窗的斜射光柱。
 * 视觉：5~8 道柔光束从左上角斜射下来，缓慢摆动；光束两侧完全是渐变（横截面按
 *       (1-u²)² 衰减），单束透明度不超过 0.25，越往下越淡；光束里有少量缓慢漂浮的
 *       微尘。整体像一间安静的房间，被窗外的晨光轻轻照亮。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   整体 level   → 光束强度（约 ±20%）
 *   低频 bass    → 光束宽度（约 ±22%）
 *   节拍 beat    → 经指数平滑后的光束亮度（上升 ≤12/s、回落 ≤3/s）
 *   高频 treble  → 微尘闪烁
 *
 * 实现要点：
 *   1. 光束预渲染成一张柔边渐变贴图（横向 (1-u²)² 渐隐 + 纵向淡入淡出），
 *      每帧只做「旋转 + 缩放 + drawImage」，不使用 shadowBlur / ctx.filter；
 *   2. 微尘绑定在各自光束的局部坐标（沿光束 u、横向 v）里，随光束一起摆动，
 *      天然只出现在光里；用小尺寸柔光贴图绘制；
 *   3. 旋转用 setTransform 直接合成矩阵，热路径不做 save/restore、不分配对象；
 *   4. 基底是一条缓存的径向渐变（左上角略暖亮、右下角压暗），同时充当暗角。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#0d0f14';
  var WARM_WHITE = '#f5e6c8';
  var GOLD = '#d9b98a';
  var GREY_BLUE = '#8fa3b8';

  var SHAFT_W = 64; // 光束贴图宽（设备像素）
  var SHAFT_H = 512; // 光束贴图高
  var MAX_SHAFTS = 8;
  var MAX_MOTES = 32;

  /**
   * 光束定义：
   *   ox/oy 起点（归一化，落在画面左上角之外）；dir 方向角（弧度，自 +x 轴顺时针，
   *   即朝右下）；width 宽度（相对 unit）；len 长度（相对对角线）；
   *   alpha 峰值透明度；color 用哪张贴图；sway 摆动幅度（弧度）；period 摆动周期（秒）；
   *   px 摆动相位。
   */
  var SHAFTS = [
    { ox: -0.1, oy: -0.04, dir: 0.7, width: 0.2, len: 1.05, alpha: 0.24, color: 0, sway: 0.03, period: 19, px: 0.2 },
    { ox: 0.02, oy: -0.14, dir: 0.76, width: 0.15, len: 1.1, alpha: 0.2, color: 1, sway: 0.036, period: 23, px: 1.7 },
    { ox: 0.16, oy: -0.2, dir: 0.66, width: 0.22, len: 1.02, alpha: 0.18, color: 0, sway: 0.026, period: 27, px: 3.1 },
    { ox: -0.06, oy: 0.18, dir: 0.88, width: 0.13, len: 0.96, alpha: 0.16, color: 1, sway: 0.04, period: 21, px: 4.4 },
    { ox: 0.3, oy: -0.24, dir: 0.72, width: 0.18, len: 1.0, alpha: 0.15, color: 1, sway: 0.032, period: 31, px: 5.6 },
    { ox: -0.16, oy: 0.36, dir: 0.8, width: 0.16, len: 0.9, alpha: 0.13, color: 0, sway: 0.038, period: 25, px: 0.9 },
    { ox: 0.44, oy: -0.26, dir: 0.64, width: 0.14, len: 0.92, alpha: 0.12, color: 2, sway: 0.03, period: 29, px: 2.6 },
    { ox: 0.1, oy: -0.22, dir: 0.94, width: 0.11, len: 0.95, alpha: 0.11, color: 1, sway: 0.042, period: 17, px: 3.9 }
  ];

  /** 预渲染一道柔光束：横向 (1-u²)² 渐隐，纵向先淡入再缓慢淡出。 */
  function buildShaft(hex) {
    var canvas = U.createCanvas(SHAFT_W, SHAFT_H);
    var g = canvas.getContext('2d');
    var gx = g.createLinearGradient(0, 0, SHAFT_W, 0);
    for (var i = 0; i <= 16; i++) {
      var u = (i / 16) * 2 - 1;
      gx.addColorStop(i / 16, U.rgba(hex, Math.pow(1 - u * u, 2)));
    }
    g.fillStyle = gx;
    g.fillRect(0, 0, SHAFT_W, SHAFT_H);
    g.globalCompositeOperation = 'destination-in';
    var gy = g.createLinearGradient(0, 0, 0, SHAFT_H);
    gy.addColorStop(0, 'rgba(0,0,0,0)');
    gy.addColorStop(0.05, 'rgba(0,0,0,1)');
    gy.addColorStop(0.32, 'rgba(0,0,0,0.66)');
    gy.addColorStop(0.68, 'rgba(0,0,0,0.26)');
    gy.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = gy;
    g.fillRect(0, 0, SHAFT_W, SHAFT_H);
    return canvas;
  }

  /** 预渲染一团超柔光晕：alpha = (1-u)^power。 */
  function buildGlow(size, hex, power) {
    var canvas = U.createCanvas(size, size);
    var g = canvas.getContext('2d');
    var r = size / 2;
    var grad = g.createRadialGradient(r, r, 0, r, r, r);
    for (var i = 0; i <= 14; i++) {
      var u = i / 14;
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
  function LightShafts() {
    this.sprites = null; // 三张光束贴图（暖白 / 暖金 / 灰蓝）
    this.mote = null; // 微尘柔光贴图
    this.source = null; // 左上角光源柔光贴图
    this.baseGrad = null;
    this.builtRatio = 0;
    this.moteU = new Float32Array(MAX_MOTES); // 沿光束的位置 0~1
    this.moteV = new Float32Array(MAX_MOTES); // 横向偏移 -0.42~0.42
    this.moteSpeed = new Float32Array(MAX_MOTES); // 沿光束漂移速度（1/秒）
    this.moteSize = new Float32Array(MAX_MOTES); // 尺寸（CSS 像素）
    this.motePhase = new Float32Array(MAX_MOTES); // 闪烁相位
    this.motePeriod = new Float32Array(MAX_MOTES); // 闪烁周期（秒）
    this.moteShaft = new Uint8Array(MAX_MOTES); // 所属光束
    this.lift = 0; // 节拍提亮（平滑后）
    this.levelS = 0;
    this.bassS = 0;
    this.trebleS = 0;
    this._seedMotes();
  }

  /** 用固定种子生成微尘布局，保证每次进入效果时画面一致。 */
  LightShafts.prototype._seedMotes = function () {
    var rng = U.createRng(419);
    for (var i = 0; i < MAX_MOTES; i++) {
      this.moteU[i] = U.randRange(rng, 0.06, 0.82);
      this.moteV[i] = U.randRange(rng, -0.4, 0.4);
      this.moteSpeed[i] = U.randRange(rng, 0.006, 0.018);
      this.moteSize[i] = U.randRange(rng, 5, 13);
      this.motePhase[i] = rng() * TAU;
      this.motePeriod[i] = U.randRange(rng, 2.6, 6.5);
      this.moteShaft[i] = i % MAX_SHAFTS;
    }
  };

  LightShafts.prototype._build = function (env) {
    if (!this.sprites || this.builtRatio !== env.pixelRatio) {
      this.sprites = [buildShaft(WARM_WHITE), buildShaft(GOLD), buildShaft(GREY_BLUE)];
      this.mote = buildGlow(24, WARM_WHITE, 2.4);
      this.source = buildGlow(192, '#f0d9b4', 2.1);
      this.builtRatio = env.pixelRatio;
    }
    this.baseGrad = null;
  };

  LightShafts.prototype.init = function (env) {
    this._build(env);
  };

  LightShafts.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  LightShafts.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var pr = env.pixelRatio;
    var unit = env.unit;
    var diag = Math.sqrt(w * w + h * h);
    var i;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.levelS = U.damp(this.levelS, audio.level, 6, dt);
    this.bassS = U.damp(this.bassS, audio.bass, 5, dt);
    this.trebleS = U.damp(this.trebleS, audio.treble, 8, dt);
    var strength = 0.8 + this.levelS * 0.2 + this.lift * 0.04;
    var grow = 1 + this.bassS * 0.22 + this.lift * 0.03;

    /* 2) 元素数量随画质密度缩放：光束 5~8 道，微尘 10~32 粒 */
    var dn = U.clamp01((env.density - 0.32) / 0.68);
    var shaftCount = Math.round(5 + 3 * dn);
    var moteCount = Math.round(10 + 22 * dn);

    /* 3) 基底：左上角略暖亮、右下角压暗的径向渐变（同时充当暗角） */
    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    if (!this.baseGrad) {
      var br = diag * 1.05;
      this.baseGrad = ctx.createRadialGradient(0, 0, 0, 0, 0, br);
      this.baseGrad.addColorStop(0, '#201c1c');
      this.baseGrad.addColorStop(0.35, '#16171c');
      this.baseGrad.addColorStop(0.75, BASE);
      this.baseGrad.addColorStop(1, '#07080b');
    }
    ctx.fillStyle = this.baseGrad;
    ctx.fillRect(0, 0, w, h);

    /* 4) 左上角光源：一片很大的暖色柔光 */
    ctx.globalCompositeOperation = 'screen';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'medium';
    var sr = unit * 0.7;
    ctx.globalAlpha = Math.round((0.3 + this.levelS * 0.04 + this.lift * 0.02) * 50) / 50;
    ctx.drawImage(this.source, -sr * 0.72, -sr * 0.72, sr * 2, sr * 2);

    /* 5) 光束：旋转 + 缩放 drawImage 柔边贴图 */
    for (i = 0; i < shaftCount; i++) {
      var s = SHAFTS[i];
      var dir = s.dir + Math.sin((t * TAU) / s.period + s.px) * s.sway;
      var len = s.len * diag;
      var wid = s.width * unit * grow;
      ctx.globalAlpha = Math.round(Math.min(0.25, s.alpha * strength) * 50) / 50;
      setRot(ctx, pr, dir, s.ox * w, s.oy * h);
      ctx.drawImage(this.sprites[s.color], -wid / 2, 0, wid, len);
    }

    /* 6) 微尘：绑定在各自光束的局部坐标里，随光束一起摆动 */
    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    for (i = 0; i < moteCount; i++) {
      var si = this.moteShaft[i] % shaftCount;
      var ms = SHAFTS[si];
      var mdir = ms.dir + Math.sin((t * TAU) / ms.period + ms.px) * ms.sway;
      var mc = Math.cos(mdir);
      var msn = Math.sin(mdir);
      var u = this.moteU[i];
      u += dt * this.moteSpeed[i];
      if (u > 0.86) u -= 0.8;
      this.moteU[i] = u;
      var v = this.moteV[i] + 0.05 * Math.sin(t * 0.23 + this.motePhase[i]);
      var mlen = ms.len * diag;
      var mwid = ms.width * unit * grow;
      var mx = ms.ox * w + mc * u * mlen - msn * v * mwid;
      var my = ms.oy * h + msn * u * mlen + mc * v * mwid;
      if (mx < -20 || my < -20 || mx > w + 20 || my > h + 20) continue;
      // 两端淡入淡出；高频让微尘闪烁
      var env2 = Math.sin(u * Math.PI);
      var twinkle = 0.5 + 0.5 * Math.sin((t * TAU) / this.motePeriod[i] + this.motePhase[i]);
      var ma = ms.alpha * 1.5 * env2 * (0.45 + 0.55 * twinkle) * (0.6 + 0.8 * this.trebleS) * strength;
      var msz = this.moteSize[i];
      ctx.globalAlpha = ma > 0.3 ? 0.3 : ma;
      ctx.drawImage(this.mote, mx - msz / 2, my - msz / 2, msz, msz);
    }

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'light-shafts',
    index: 19,
    name: '柔光束',
    nameEn: 'Light Shafts',
    style: '柔光束 · 晨曦光柱',
    description:
      '五到八道柔光束从左上角斜射下来，缓慢摆动，两侧完全是渐变；' +
      '光束里有少量缓慢漂浮的微尘。' +
      '整体像清晨透过窗的光，安静、克制、不刺眼。',
    palette: ['#0d0f14', '#f5e6c8', '#d9b98a', '#8fa3b8'],
    reactivity: [
      '整体响度 → 光束强度',
      '低频 → 光束宽度',
      '节拍 → 平滑后的光束亮度',
      '高频 → 微尘闪烁'
    ],
    tech: [
      '光束预渲染成柔边渐变贴图，每帧只做旋转/缩放 drawImage',
      '微尘绑定在光束的局部坐标里，随光束摆动且只出现在光里',
      '光束与微尘数量按画质密度缩放（5~8 道 / 10~32 粒）',
      '基底径向渐变同时充当暗角，热路径零分配'
    ],
    create: function () {
      return new LightShafts();
    }
  });
})(window);
