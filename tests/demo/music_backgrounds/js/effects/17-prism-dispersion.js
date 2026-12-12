/*!
 * 效果 17 · 棱镜色散 Prism Dispersion
 * ---------------------------------------------------------------------------
 * 风格：光学实验的柔光版本。
 * 视觉：一束柔和的白光从画面左侧斜射进来，穿过画面中部一个极淡的三角形棱镜轮廓，
 *       在右侧散开成一把低饱和的光谱扇面；光束与扇面的边缘全部是渐变，没有硬边。
 *       棱镜内部有一小段偏折的光路，入射点还有一缕极淡的反射光作为细节层。
 *
 * 音频联动（全部经过平滑，幅度克制，不抢戏）：
 *   频带 bandsSmooth → 扇面展开角度（约 ±18%）与各色强度（低频=红 … 高频=紫）
 *   节拍 beat        → 经指数平滑后的光束亮度（上升 ≤12/s、回落 ≤3/s）
 *   高频 treble      → 光谱细微闪烁（幅度 ±8% 以内）
 *   整体 level       → 光束亮度
 *
 * 实现要点：
 *   1. 光谱扇面拆成 5 片「光谱瓣」：每片在 resize 时用 60 条细角切片 + 径向遮罩
 *      预渲染成一张柔边贴图（角向 sin² 渐隐、径向渐隐到 0），每帧只做旋转 drawImage；
 *   2. 白光束、棱镜轮廓同样是预渲染贴图；棱镜轮廓用「由细到粗多次低透明度描边」
 *      叠出柔光边，不使用 shadowBlur / ctx.filter；
 *   3. 所有旋转都用 setTransform 直接合成矩阵，热路径不分配对象、不做 save/restore；
 *   4. 混合方式统一为 'screen'，颜色叠加而不过曝。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#0a0a0f';
  var WHITE = '#f5f5f7';
  var DEEP = '#14121c';
  /** 低饱和光谱：红（偏折最小）→ 紫（偏折最大）。 */
  var SPECTRUM = ['#ff6b6b', '#ffd166', '#06d6a0', '#4cc9f0', '#9b5de5'];

  var PETAL_W = 512; // 光谱瓣贴图宽（设备像素，贴图左边缘中点 = 出射点）
  var PETAL_H = 208; // 光谱瓣贴图高
  var PETAL_HALF = (9 * Math.PI) / 180; // 单瓣半角
  var BEAM_W = 512;
  var BEAM_H = 64;
  var PRISM_SIZE = 256;
  var GLOW_SIZE = 192;

  /** 预渲染一片光谱瓣：角向 sin² 渐隐 + 径向渐隐，尖端与远端都收到 0。 */
  function buildPetal(hex) {
    var canvas = U.createCanvas(PETAL_W, PETAL_H);
    var g = canvas.getContext('2d');
    var ay = PETAL_H / 2;
    var slices = 60;
    for (var k = 0; k < slices; k++) {
      var u0 = k / slices;
      var u1 = (k + 1) / slices;
      var a0 = -PETAL_HALF + u0 * 2 * PETAL_HALF;
      var a1 = -PETAL_HALF + u1 * 2 * PETAL_HALF;
      var p = Math.sin(((u0 + u1) / 2) * Math.PI);
      g.fillStyle = U.rgba(hex, p * p);
      g.beginPath();
      g.moveTo(0, ay);
      g.lineTo(Math.cos(a0) * PETAL_W, ay + Math.sin(a0) * PETAL_W);
      g.lineTo(Math.cos(a1) * PETAL_W, ay + Math.sin(a1) * PETAL_W);
      g.closePath();
      g.fill();
    }
    // 径向遮罩：尖端淡入、远端淡出
    g.globalCompositeOperation = 'destination-in';
    var grad = g.createRadialGradient(0, ay, 0, 0, ay, PETAL_W);
    grad.addColorStop(0, 'rgba(0,0,0,0)');
    grad.addColorStop(0.05, 'rgba(0,0,0,0.85)');
    grad.addColorStop(0.42, 'rgba(0,0,0,0.62)');
    grad.addColorStop(0.78, 'rgba(0,0,0,0.3)');
    grad.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = grad;
    g.fillRect(0, 0, PETAL_W, PETAL_H);
    return canvas;
  }

  /** 预渲染一束柔光：横截面 (1-u²)² 渐隐，末端淡出到 0。 */
  function buildBeam(hex) {
    var canvas = U.createCanvas(BEAM_W, BEAM_H);
    var g = canvas.getContext('2d');
    var gy = g.createLinearGradient(0, 0, 0, BEAM_H);
    for (var i = 0; i <= 16; i++) {
      var u = (i / 16) * 2 - 1;
      gy.addColorStop(i / 16, U.rgba(hex, Math.pow(1 - u * u, 2)));
    }
    g.fillStyle = gy;
    g.fillRect(0, 0, BEAM_W, BEAM_H);
    g.globalCompositeOperation = 'destination-in';
    var gx = g.createLinearGradient(0, 0, BEAM_W, 0);
    gx.addColorStop(0, 'rgba(0,0,0,1)');
    gx.addColorStop(0.7, 'rgba(0,0,0,0.88)');
    gx.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = gx;
    g.fillRect(0, 0, BEAM_W, BEAM_H);
    return canvas;
  }

  /** 预渲染棱镜：极淡的玻璃填充 + 由细到粗多次描边叠出的柔光轮廓。 */
  function buildPrism(size, hex) {
    var canvas = U.createCanvas(size, size);
    var g = canvas.getContext('2d');
    var c = size / 2;
    var R = size * 0.4;
    var pts = [];
    var k;
    for (k = 0; k < 3; k++) {
      var a = -Math.PI / 2 + (k * TAU) / 3;
      pts.push(c + Math.cos(a) * R, c + Math.sin(a) * R);
    }
    var trace = function () {
      g.beginPath();
      g.moveTo(pts[0], pts[1]);
      g.lineTo(pts[2], pts[3]);
      g.lineTo(pts[4], pts[5]);
      g.closePath();
    };
    var grad = g.createLinearGradient(0, c - R, 0, c + R);
    grad.addColorStop(0, U.rgba(hex, 0.085));
    grad.addColorStop(1, U.rgba(hex, 0.012));
    g.fillStyle = grad;
    trace();
    g.fill();
    g.lineJoin = 'round';
    for (k = 0; k < 6; k++) {
      g.lineWidth = 1 + k * 2;
      g.strokeStyle = U.rgba(hex, 0.042);
      trace();
      g.stroke();
    }
    return canvas;
  }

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

  /** 让画布的局部 +x 轴指向 dir 方向、原点落在 (tx, ty)（贴图的长度方向 = +x）。 */
  function setRot(ctx, pr, dir, tx, ty) {
    var c = Math.cos(dir);
    var s = Math.sin(dir);
    ctx.setTransform(pr * c, pr * s, -pr * s, pr * c, pr * tx, pr * ty);
  }

  /**
   * @constructor
   */
  function PrismDispersion() {
    this.petals = null; // 5 片光谱瓣贴图
    this.beam = null; // 白光束贴图
    this.prism = null; // 棱镜贴图
    this.glow = null; // 环境柔光贴图
    this.baseGrad = null;
    this.builtRatio = 0;
    this.bandS = new Float32Array(SPECTRUM.length); // 各色强度（平滑后）
    this.lift = 0; // 节拍提亮（平滑后）
    this.levelS = 0;
    this.trebleS = 0;
    this.spreadS = 0; // 扇面展开系数（平滑后）
  }

  PrismDispersion.prototype._build = function (env) {
    if (!this.petals || this.builtRatio !== env.pixelRatio) {
      var i;
      this.petals = [];
      for (i = 0; i < SPECTRUM.length; i++) this.petals.push(buildPetal(SPECTRUM[i]));
      this.beam = buildBeam(WHITE);
      this.prism = buildPrism(PRISM_SIZE, WHITE);
      this.glow = buildGlow(GLOW_SIZE, '#cfd4ff', 2.2);
      this.builtRatio = env.pixelRatio;
    }
    this.baseGrad = null;
  };

  PrismDispersion.prototype.init = function (env) {
    this._build(env);
  };

  PrismDispersion.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  PrismDispersion.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var pr = env.pixelRatio;
    var unit = env.unit;
    var i;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.levelS = U.damp(this.levelS, audio.level, 6, dt);
    this.trebleS = U.damp(this.trebleS, audio.treble, 8, dt);
    this.spreadS = U.damp(
      this.spreadS,
      U.clamp01(0.25 + audio.mid * 0.9 + audio.level * 0.35),
      4,
      dt
    );
    var beamBright = 0.8 + this.levelS * 0.14 + this.lift * 0.06;
    // 扇面半展开角：待机时也有极缓慢的呼吸
    var half = 0.26 * (0.82 + 0.18 * this.spreadS) * (1 + 0.035 * Math.sin(t * 0.45));

    /* 2) 几何：棱镜朝上，入射点在左侧面、出射点在右侧面 */
    var pcx = w * 0.47;
    var pcy = h * 0.5;
    var R = unit * 0.118;
    var inX = pcx - 0.866 * R * 0.55;
    var inY = pcy - R + 1.5 * R * 0.55;
    var outX = pcx + 0.866 * R * 0.5;
    var outY = pcy - R + 1.5 * R * 0.5;
    var dirIn = -0.122 + 0.012 * Math.sin(t * 0.31); // 入射方向（略向上）
    var k = (inX + 80) / Math.cos(dirIn);
    var beamLen = k * 1.03;
    var beamWidth = unit * 0.05;
    var fanLen = Math.sqrt(w * w + h * h) * 0.74;
    var petalH = (PETAL_H / PETAL_W) * fanLen;

    /* 3) 基底（径向渐变：棱镜处略亮、四角压暗，一次填充同时充当暗角）+ 环境柔光 */
    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    if (!this.baseGrad) {
      var br = Math.sqrt(w * w + h * h) * 0.64;
      this.baseGrad = ctx.createRadialGradient(pcx, pcy, 0, pcx, pcy, br);
      this.baseGrad.addColorStop(0, DEEP);
      this.baseGrad.addColorStop(0.5, BASE);
      this.baseGrad.addColorStop(1, '#050508');
    }
    ctx.fillStyle = this.baseGrad;
    ctx.fillRect(0, 0, w, h);

    ctx.globalCompositeOperation = 'screen';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'medium';
    var gr = unit * 0.56;
    ctx.globalAlpha = 0.14;
    ctx.drawImage(this.glow, pcx - gr, pcy - gr, gr * 2, gr * 2);

    /* 4) 入射白光束 + 入射点的一缕反射光 + 棱镜内部光路 */
    ctx.globalAlpha = Math.round(0.24 * beamBright * 50) / 50;
    setRot(ctx, pr, dirIn, inX - Math.cos(dirIn) * k, inY - Math.sin(dirIn) * k);
    ctx.drawImage(this.beam, 0, -beamWidth / 2, beamLen, beamWidth);

    ctx.globalAlpha = 0.055;
    setRot(ctx, pr, -2.55, inX, inY);
    ctx.drawImage(this.beam, 0, -beamWidth * 0.4, unit * 0.42, beamWidth * 0.8);

    var inLen = Math.sqrt((outX - inX) * (outX - inX) + (outY - inY) * (outY - inY));
    var inDir = Math.atan2(outY - inY, outX - inX);
    ctx.globalAlpha = Math.round(0.2 * beamBright * 50) / 50;
    setRot(ctx, pr, inDir, inX, inY);
    ctx.drawImage(this.beam, 0, -beamWidth * 0.36, inLen * 1.15, beamWidth * 0.72);

    /* 5) 光谱扇面：5 片光谱瓣按频带强度叠加 */
    var base = 0.2 + 0.03 * Math.sin(t * 0.37);
    for (i = 0; i < SPECTRUM.length; i++) {
      var target = audio.sampleBands(0.1 + i * 0.2);
      this.bandS[i] = U.damp(this.bandS[i], target, 7, dt);
      var flick = 1 + 0.08 * Math.sin(t * 11 + i * 2.3) * this.trebleS;
      var a = 0.3 * (0.62 + 0.38 * this.bandS[i]) * beamBright * flick;
      ctx.globalAlpha = Math.round(a * 50) / 50;
      setRot(ctx, pr, base + (i - 2) * (half / 2), outX, outY);
      ctx.drawImage(this.petals[i], 0, -petalH / 2, fanLen, petalH);
    }

    /* 6) 棱镜轮廓 */
    ctx.setTransform(pr, 0, 0, pr, 0, 0);
    ctx.globalAlpha = 0.85;
    ctx.drawImage(this.prism, pcx - R * 1.25, pcy - R * 1.25, R * 2.5, R * 2.5);

    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'prism-dispersion',
    index: 17,
    name: '棱镜色散',
    nameEn: 'Prism Dispersion',
    style: '棱镜色散 · 光谱折射',
    description:
      '一束柔和的白光从左侧斜射进来，穿过画面中部一个极淡的三角形棱镜轮廓，' +
      '在右侧散开成一把低饱和的光谱扇面。' +
      '光束与扇面的边缘全部是渐变，像光学实验的柔光版本。',
    palette: ['#0a0a0f', '#f5f5f7', '#ff6b6b', '#ffd166', '#06d6a0', '#4cc9f0'],
    reactivity: [
      '频带 → 扇面展开角度与各色强度',
      '节拍 → 平滑后的光束亮度',
      '高频 → 光谱细微闪烁',
      '整体响度 → 光束亮度'
    ],
    tech: [
      '光谱扇面拆成 5 片预渲染的柔边「光谱瓣」，每帧旋转 drawImage',
      '棱镜轮廓用多次低透明度描边叠出柔光边，不用 shadowBlur',
      '旋转全部用 setTransform 合成矩阵，热路径零分配'
    ],
    create: function () {
      return new PrismDispersion();
    }
  });
})(window);
