/*!
 * 效果 18 · 涟漪光波 Ripple Light
 * ---------------------------------------------------------------------------
 * 风格：光在水面上的同心涟漪。
 * 视觉：两个中心各自缓慢向外扩散一圈圈同心柔光圆环——每圈环由「宽而极淡的柔光带」
 *       与「一条细线」叠成，越往外越淡；两个中心的环在中间区域交叠，靠近对方的一侧
 *       会按干涉相长/相消轻微明暗变化。细节层是几段缓慢旋转的细弧。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   节拍 beat    → 生成一圈新圆环（0.6 秒淡入，不会突然出现）
 *   低频 bass    → 环间距（约 ±22%）
 *   整体 level   → 扩散速度（×0.6~×1.8）
 *   高频 treble  → 细线（环边缘）亮度
 *
 * 实现要点：
 *   1. 圆环用 arc + stroke 绘制（宽柔光带 + 细线两层），不做大面积 drawImage，
 *      单帧只有几十次描边，开销极低；不使用 shadowBlur / ctx.filter；
 *   2. 环的半径用「序号 × 环距」的传送带模型：phase 连续增长，环距随低频平滑变化，
 *      新环在中心淡入、旧环在外圈淡出，没有接缝；
 *   3. 干涉：每圈环拆成「朝向另一中心」与「背离另一中心」两段半弧，
 *      按程差 (D-2r) 与波长做余弦调制；
 *   4. 颜色串预置、透明度走 globalAlpha（浮点），热路径零字符串拼接。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#081018';
  var DEEP = '#0e1e2b';
  var CYAN = '#5fb4d9';
  var LIGHT = '#9be0f2';
  var WHITE = '#eaf7fc';

  /** 两个波源：位置（归一化）、主色、相位偏移。 */
  var CENTERS = [
    { x: 0.38, y: 0.55, color: CYAN, phase: 0.0 },
    { x: 0.6, y: 0.44, color: LIGHT, phase: 0.42 }
  ];

  var BEAT_RINGS = 3; // 每个中心的节拍环池容量
  var SPAN = 0.62; // 环的最大半径（相对对角线）
  var GAP = 0.105; // 基准环间距（相对对角线）
  var SPEED = 0.03; // 基准扩散速度（对角线/秒）

  /** 预渲染一团超柔光晕：alpha = (1-u)^power。 */
  function buildGlow(size, hex, power) {
    var canvas = U.createCanvas(size, size);
    var g = canvas.getContext('2d');
    var r = size / 2;
    var grad = g.createRadialGradient(r, r, 0, r, r, r);
    for (var i = 0; i <= 16; i++) {
      var u = i / 16;
      grad.addColorStop(u, U.rgba(hex, Math.pow(1 - u, power)));
    }
    g.fillStyle = grad;
    g.fillRect(0, 0, size, size);
    return canvas;
  }

  /**
   * @constructor
   */
  function RippleLight() {
    this.glows = null; // 两个中心的柔光贴图
    this.baseGrad = null;
    this.builtRatio = 0;
    this.bandColor = [U.rgba(CYAN, 1), U.rgba(LIGHT, 1)]; // 柔光带颜色串
    this.lineColor = U.rgba(WHITE, 1); // 细线颜色串
    this.phase = 0; // 环序号的连续相位
    this.travel = 0; // 细节弧的累计行程（像素）
    this.lift = 0; // 节拍脉动（平滑后）
    this.levelS = 0;
    this.bassS = 0;
    this.trebleS = 0;
    this.beatR = new Float32Array(2 * BEAT_RINGS); // 节拍环半径（像素）
    this.beatAge = new Float32Array(2 * BEAT_RINGS); // 节拍环年龄（秒）
    this.beatOn = new Uint8Array(2 * BEAT_RINGS); // 节拍环是否存活
    this.nextBeat = 0; // 节拍环轮转计数
  }

  RippleLight.prototype._build = function (env) {
    if (!this.glows || this.builtRatio !== env.pixelRatio) {
      this.glows = [buildGlow(192, CYAN, 2.2), buildGlow(192, LIGHT, 2.2)];
      this.builtRatio = env.pixelRatio;
    }
    this.baseGrad = null;
  };

  RippleLight.prototype.init = function (env) {
    this._build(env);
  };

  RippleLight.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  RippleLight.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var pr = env.pixelRatio;
    var unit = env.unit;
    var diag = Math.sqrt(w * w + h * h);
    var i;
    var c;
    var j;
    var k;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.levelS = U.damp(this.levelS, audio.level, 6, dt);
    this.bassS = U.damp(this.bassS, audio.bass, 5, dt);
    this.trebleS = U.damp(this.trebleS, audio.treble, 8, dt);

    /* 2) 节拍 → 生成一圈新圆环（两个中心交替），之后靠淡入出现 */
    if (audio.beat) {
      var bc = this.nextBeat % 2;
      var slot = bc * BEAT_RINGS + ((this.nextBeat >> 1) % BEAT_RINGS);
      this.beatR[slot] = 0;
      this.beatAge[slot] = 0;
      this.beatOn[slot] = 1;
      this.nextBeat++;
    }

    /* 3) 扩散：速度随响度，环间距随低频 */
    var spanPx = diag * SPAN;
    var gapPx = diag * GAP * (1 + this.bassS * 0.22);
    var speedPx = diag * SPEED * (0.6 + this.levelS * 1.2) * (1 + this.lift * 0.12);
    this.phase += (dt * speedPx) / gapPx;
    this.travel += dt * speedPx;

    /* 4) 基底：两个中心之间略亮、四角压暗的径向渐变（一次填充同时充当暗角） */
    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    if (!this.baseGrad) {
      var bx = w * 0.49;
      var by = h * 0.5;
      var br = diag * 0.66;
      this.baseGrad = ctx.createRadialGradient(bx, by, 0, bx, by, br);
      this.baseGrad.addColorStop(0, DEEP);
      this.baseGrad.addColorStop(0.5, '#0a1621');
      this.baseGrad.addColorStop(0.8, BASE);
      this.baseGrad.addColorStop(1, '#04080d');
    }
    ctx.fillStyle = this.baseGrad;
    ctx.fillRect(0, 0, w, h);

    /* 5) 中心柔光（screen 混合） */
    ctx.globalCompositeOperation = 'screen';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'medium';
    for (c = 0; c < 2; c++) {
      var gr = unit * 0.32 * (1 + this.bassS * 0.2 + this.lift * 0.04);
      ctx.globalAlpha = (c === 0 ? 0.17 : 0.13) + this.lift * 0.03;
      ctx.drawImage(this.glows[c], CENTERS[c].x * w - gr, CENTERS[c].y * h - gr, gr * 2, gr * 2);
    }

    /* 6) 同心圆环：宽柔光带 + 朝向/背离另一中心的两段细线 */
    var ax = CENTERS[0].x * w;
    var ay = CENTERS[0].y * h;
    var bx2 = CENTERS[1].x * w;
    var by2 = CENTERS[1].y * h;
    var dAB = Math.sqrt((bx2 - ax) * (bx2 - ax) + (by2 - ay) * (by2 - ay));
    var angAB = Math.atan2(by2 - ay, bx2 - ax);
    var lambda = gapPx * 2;
    var edge = 0.8 + 0.3 * this.trebleS;

    for (c = 0; c < 2; c++) {
      var cs = CENTERS[c];
      var cx = cs.x * w;
      var cy = cs.y * h;
      var ph = this.phase + cs.phase;
      var kMax = Math.floor(ph);
      var kMin = Math.ceil(ph - spanPx / gapPx);
      var toward = c === 0 ? angAB : angAB + Math.PI;
      var away = toward + Math.PI;
      var mFar = 0.5 + 0.5 * Math.cos((TAU * dAB) / lambda + cs.phase * 9);

      for (k = kMin; k <= kMax; k++) {
        var r = (ph - k) * gapPx;
        if (r < 2) continue;
        var fadeIn = U.smoothstep(0, diag * 0.05, r);
        var fadeOut = 1 - U.smoothstep(diag * 0.22, spanPx, r);
        var a = 0.3 * fadeIn * fadeOut;
        if (a < 0.008) continue;

        // 柔光带：越往外越宽、越淡
        ctx.strokeStyle = this.bandColor[c];
        ctx.lineWidth = 3 + r * 0.03;
        ctx.globalAlpha = a * 0.5;
        ctx.beginPath();
        ctx.arc(cx, cy, r, 0, TAU);
        ctx.stroke();

        // 细线：靠近另一中心的一侧按程差 (D-2r) 做干涉调制
        var mNear = 0.5 + 0.5 * Math.cos((TAU * (dAB - 2 * r)) / lambda + cs.phase * 9);
        ctx.strokeStyle = this.lineColor;
        ctx.lineWidth = 1.3 + r * 0.004;
        ctx.globalAlpha = a * 0.8 * edge * (0.4 + 0.6 * mNear);
        ctx.beginPath();
        ctx.arc(cx, cy, r, toward - 1.45, toward + 1.45);
        ctx.stroke();
        ctx.globalAlpha = a * 0.8 * edge * (0.4 + 0.6 * mFar);
        ctx.beginPath();
        ctx.arc(cx, cy, r, away - 1.45, away + 1.45);
        ctx.stroke();
      }
    }

    /* 7) 节拍环：从中心淡入、向外扩散并淡出 */
    ctx.strokeStyle = this.lineColor;
    for (i = 0; i < this.beatOn.length; i++) {
      if (!this.beatOn[i]) continue;
      this.beatAge[i] += dt;
      this.beatR[i] += dt * speedPx * 1.5;
      var br2 = this.beatR[i];
      if (br2 > spanPx * 0.9) {
        this.beatOn[i] = 0;
        continue;
      }
      var bcx = CENTERS[i < BEAT_RINGS ? 0 : 1].x * w;
      var bcy = CENTERS[i < BEAT_RINGS ? 0 : 1].y * h;
      var ba =
        0.34 *
        U.smoothstep(0, 0.6, this.beatAge[i]) *
        (1 - U.smoothstep(spanPx * 0.42, spanPx * 0.9, br2));
      ctx.lineWidth = 2 + br2 * 0.02;
      ctx.globalAlpha = ba * 0.36;
      ctx.beginPath();
      ctx.arc(bcx, bcy, br2, 0, TAU);
      ctx.stroke();
      ctx.lineWidth = 1.2 + br2 * 0.003;
      ctx.globalAlpha = ba;
      ctx.beginPath();
      ctx.arc(bcx, bcy, br2, 0, TAU);
      ctx.stroke();
    }

    /* 8) 细节层：几段缓慢旋转的细弧（透明度低于主环） */
    ctx.strokeStyle = this.bandColor[1];
    ctx.lineWidth = 1;
    for (c = 0; c < 2; c++) {
      for (j = 0; j < 2; j++) {
        var rr = (this.travel + (j + 0.5) * spanPx * 0.5 + c * spanPx * 0.23) % spanPx;
        var da =
          0.16 *
          U.smoothstep(0, diag * 0.06, rr) *
          (1 - U.smoothstep(diag * 0.28, spanPx * 0.96, rr));
        if (da < 0.008) continue;
        var sa = t * 0.07 * (j === 0 ? 1 : -1) + c * 2.1 + j * 1.3;
        ctx.globalAlpha = da * (0.7 + 0.5 * this.trebleS);
        ctx.beginPath();
        ctx.arc(CENTERS[c].x * w, CENTERS[c].y * h, rr, sa, sa + 0.62);
        ctx.stroke();
      }
    }

    /* 9) 收尾：恢复默认状态 */
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'ripple-light',
    index: 18,
    name: '涟漪光波',
    nameEn: 'Ripple Light',
    style: '涟漪光波 · 同心水纹',
    description:
      '两个中心各自缓慢向外扩散一圈圈同心柔光圆环，环与环之间留有呼吸般的间距，' +
      '两个中心的环在中间交叠出轻微的干涉。' +
      '线宽很细、越往外越淡，像光落在水面上的涟漪。',
    palette: ['#081018', '#5fb4d9', '#9be0f2', '#eaf7fc'],
    reactivity: [
      '节拍 → 生成新圆环（带淡入）',
      '低频 → 环间距',
      '整体响度 → 扩散速度',
      '高频 → 环边缘（细线）亮度'
    ],
    tech: [
      '圆环用 arc + stroke 的「宽柔光带 + 细线」两层绘制，不做大面积 drawImage',
      '传送带式环序模型：环距随低频平滑变化，新环淡入、旧环淡出，无接缝',
      '每圈环拆成朝/背两段半弧，按程差做余弦干涉调制',
      '颜色串预置、透明度走 globalAlpha，热路径零字符串拼接'
    ],
    create: function () {
      return new RippleLight();
    }
  });
})(window);
