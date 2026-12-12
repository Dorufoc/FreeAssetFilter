/*!
 * 效果 05 · 星云薄雾 Nebula Haze
 * ---------------------------------------------------------------------------
 * 风格：深空里的雾霭 / 絮状星云。
 * 视觉：若干层不规则的雾霭云团缓慢漂移。与「流体渐变」的干净径向色块不同，这里的云图
 *       是把大量随机柔光斑点沿随机游走路径烘焙成的低分辨率贴图，叠加后呈现絮状、
 *       有层次的雾；外加极少量低透明度星点。没有硬边，没有闪烁。
 *
 * 音频联动（全部经过平滑，幅度克制）：
 *   整体响度 level → 云层漂移速度与透明度
 *   低频 bass       → 云团尺度（以画面中心为基准呼吸 ±10%）
 *   高频 treble     → 星点微闪
 *   节拍 beat       → 平滑辉光（中心柔光 + 云层透明度，上升 11/s、回落 2.6/s）
 *
 * 实现要点：
 *   1. 云图在 init/resize 时烘焙一次：每团雾沿随机游走路径连续盖印椭圆柔光斑点，
 *      并在对侧补画保证贴图可无缝平铺；
 *   2. 每帧只做若干次 drawImage：同一张云图以不同缩放与速度平铺叠加，形成层次；
 *   3. 云层先画进 1/4 分辨率离屏缓冲再放大，雾感更足、开销更低；
 *   4. 平铺时按缩放后的覆盖范围精确求出需要的贴图行列数，避免多余绘制。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  var BASE_TOP = '#060918';
  var BASE_MID = '#0b0f26';
  var BASE_BOTTOM = '#070a1a';

  var TEX_W = 384; // 云图尺寸（固定，与屏幕无关，resize 时无需重烘）
  var TEX_H = 216;
  var DOWNSCALE = 4; // 离屏缓冲缩小倍数
  var MAX_STARS = 72;
  var TAU = Math.PI * 2;

  /**
   * 云图定义：
   *   color 颜色；seed 种子；blobs 雾团数量（会按 density 缩放）
   *   scale 平铺时的缩放（相对屏幕）；vx/vy 漂移速度（贴图宽度/相位单位）
   *   alpha 叠加不透明度；layers 同一张云图叠加的层数
   */
  var CLOUDS = [
    { color: '#2b2f6b', seed: 101, blobs: 58, scale: 1.75, vx: 0.010, vy: 0.004, alpha: 0.95, layers: 2 },
    { color: '#5a3f8a', seed: 202, blobs: 52, scale: 2.25, vx: -0.008, vy: 0.006, alpha: 0.85, layers: 2 },
    { color: '#3a6ea5', seed: 303, blobs: 46, scale: 2.85, vx: 0.013, vy: -0.005, alpha: 0.80, layers: 2 },
    { color: '#b06ab3', seed: 404, blobs: 30, scale: 2.05, vx: -0.011, vy: 0.007, alpha: 0.62, layers: 1 }
  ];

  /**
   * 盖印一个椭圆柔光斑点；靠近贴图边缘时在对侧补画，保证贴图可无缝平铺。
   */
  function stamp(g, x, y, rx, ry, angle, alpha, css, tw, th) {
    for (var oy = -1; oy <= 1; oy++) {
      for (var ox = -1; ox <= 1; ox++) {
        var px = x + ox * tw;
        var py = y + oy * th;
        if (px + rx < 0 || px - rx > tw || py + rx < 0 || py - rx > th) continue;
        g.save();
        g.translate(px, py);
        g.rotate(angle);
        g.scale(1, ry / rx);
        var grad = g.createRadialGradient(0, 0, 0, 0, 0, rx);
        grad.addColorStop(0, css + alpha.toFixed(3) + ')');
        grad.addColorStop(0.55, css + (alpha * 0.45).toFixed(3) + ')');
        grad.addColorStop(1, css + '0)');
        g.fillStyle = grad;
        g.fillRect(-rx, -rx, rx * 2, rx * 2);
        g.restore();
      }
    }
  }

  /**
   * 烘焙一张絮状云图：每团雾沿随机游走路径连续盖印细长的椭圆柔光斑点，
   * 并用低频噪声调制疏密，让云团之间留出暗的空隙。
   * @param {string} hex 主色
   * @param {number} seed 随机种子
   * @param {number} blobs 雾团数量
   * @returns {HTMLCanvasElement}
   */
  function bakeCloud(hex, seed, blobs) {
    var canvas = U.createCanvas(TEX_W, TEX_H);
    var g = canvas.getContext('2d');
    var rng = U.createRng(seed);
    var dense = U.createNoise1D(seed + 17);
    var c = U.hexToRgb(hex);
    var css = 'rgba(' + c.r + ',' + c.g + ',' + c.b + ',';
    g.globalCompositeOperation = 'lighter';
    for (var i = 0; i < blobs; i++) {
      var x = rng() * TEX_W;
      var y = rng() * TEX_H;
      var angle = rng() * TAU;
      var steps = 8 + ((rng() * 12) | 0);
      var size = (0.016 + rng() * 0.042) * TEX_W;
      // 疏密：低频噪声决定这一团是浓密还是稀薄
      var dens = 0.35 + 0.65 * (dense(x * 0.005 + y * 0.004) * 0.5 + 0.5);
      var alpha = (0.09 + rng() * 0.11) * dens;
      for (var s = 0; s < steps; s++) {
        var rx = size * (0.7 + rng() * 0.6);
        var ry = rx * (0.3 + rng() * 0.34);
        stamp(g, x, y, rx, ry, angle, alpha, css, TEX_W, TEX_H);
        var adv = rx * 0.6;
        x += Math.cos(angle) * adv;
        y += Math.sin(angle) * adv;
        angle += (rng() - 0.5) * 0.9;
        alpha *= 0.94;
      }
    }
    return canvas;
  }

  /**
   * 以屏幕中心为基准缩放并平铺绘制一张云图，只画覆盖屏幕所必需的行列。
   */
  function drawTiled(ctx, tex, w, h, cx, cy, tw, th, ox, oy, sm) {
    var iMin = Math.floor((ox + cx - tw - cx / sm) / tw) + 1;
    var iMax = Math.ceil(((w - cx) / sm + ox + cx) / tw) - 1;
    var jMin = Math.floor((oy + cy - th - cy / sm) / th) + 1;
    var jMax = Math.ceil(((h - cy) / sm + oy + cy) / th) - 1;
    var dw = tw * sm;
    var dh = th * sm;
    for (var j = jMin; j <= jMax; j++) {
      var dy = cy + (-oy + j * th - cy) * sm;
      for (var i = iMin; i <= iMax; i++) {
        ctx.drawImage(tex, cx + (-ox + i * tw - cx) * sm, dy, dw, dh);
      }
    }
  }

  /**
   * @constructor
   */
  function NebulaHaze() {
    var rng = U.createRng(909);
    var k;

    this.tex = [];
    this.bakedDensity = -1;

    // 星点：位置归一化，尺寸与透明度极低
    this.starSprite = U.createGlowSprite(8, '#d8e4ff', 0.85);
    this.starX = new Float32Array(MAX_STARS);
    this.starY = new Float32Array(MAX_STARS);
    this.starR = new Float32Array(MAX_STARS);
    this.starA = new Float32Array(MAX_STARS);
    this.starS = new Float32Array(MAX_STARS);
    this.starP = new Float32Array(MAX_STARS);
    for (k = 0; k < MAX_STARS; k++) {
      this.starX[k] = rng();
      this.starY[k] = rng() * 0.92;
      this.starR[k] = 1.5 + rng() * 2.3;
      this.starA[k] = 0.1 + rng() * 0.22;
      this.starS[k] = 0.5 + rng() * 1.5;
      this.starP[k] = rng() * TAU;
    }
    this.starCount = 0;

    this.buf = null;
    this.bctx = null;
    this.bw = 0;
    this.bh = 0;
    this.baseGrad = null;
    this.centerGlow = null;
    this.vignette = null;
    this.phase = 0; // 漂移相位（累积量，速度随响度变化）
    this.lift = 0; // 节拍辉光（平滑后）
    this.shimmer = 0; // 星点微闪（平滑后的高频）
  }

  NebulaHaze.prototype._bake = function (density) {
    this.tex = [];
    for (var i = 0; i < CLOUDS.length; i++) {
      var C = CLOUDS[i];
      var blobs = Math.max(8, Math.round(C.blobs * (0.55 + 0.45 * density)));
      this.tex.push(bakeCloud(C.color, C.seed, blobs));
    }
    this.bakedDensity = density;
  };

  NebulaHaze.prototype._build = function (env) {
    var w = env.width;
    var h = env.height;
    var unit = env.unit;
    var g;

    if (this.bakedDensity !== env.density) this._bake(env.density);

    this.bw = Math.max(64, Math.round(w / DOWNSCALE));
    this.bh = Math.max(36, Math.round(h / DOWNSCALE));
    this.buf = U.createCanvas(this.bw, this.bh);
    this.bctx = this.buf.getContext('2d');
    this.bctx.setTransform(this.bw / w, 0, 0, this.bh / h, 0, 0);

    g = this.bctx.createLinearGradient(0, 0, 0, h);
    g.addColorStop(0, BASE_TOP);
    g.addColorStop(0.5, BASE_MID);
    g.addColorStop(1, BASE_BOTTOM);
    this.baseGrad = g;

    // 中心柔光：节拍时略微提亮
    g = this.bctx.createRadialGradient(w * 0.5, h * 0.46, 0, w * 0.5, h * 0.46, unit * 0.85);
    g.addColorStop(0, U.rgba('#5a3f8a', 0.14));
    g.addColorStop(0.6, U.rgba('#3a6ea5', 0.05));
    g.addColorStop(1, U.rgba('#3a6ea5', 0));
    this.centerGlow = g;

    this.starCount = Math.min(MAX_STARS, Math.round(54 * env.density));
    this.vignette = null;
  };

  NebulaHaze.prototype.init = function (env) {
    this._build(env);
  };

  NebulaHaze.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  NebulaHaze.prototype.render = function (ctx, env, audio, t, dt) {
    var w = env.width;
    var h = env.height;
    var bctx = this.bctx;
    var i, L, k, C;

    /* 1) 平滑后的调制量 */
    this.phase += dt * (0.55 + audio.level * 0.44);
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 11 : 2.6, dt);
    this.shimmer = U.damp(this.shimmer, audio.treble, 6, dt);

    /* 2) 离屏缓冲：深空基底 + 中心柔光 */
    bctx.globalCompositeOperation = 'source-over';
    bctx.globalAlpha = 1;
    bctx.fillStyle = this.baseGrad;
    bctx.fillRect(0, 0, w, h);
    bctx.globalCompositeOperation = 'screen';
    bctx.globalAlpha = 0.6 + this.lift * 0.4;
    bctx.fillStyle = this.centerGlow;
    bctx.fillRect(0, 0, w, h);

    /* 3) 云层：同一张云图以不同缩放与速度平铺叠加 */
    var cx = w * 0.5;
    var cy = h * 0.5;
    var sm = 0.9 + audio.bass * 0.2; // 低频 → 云团尺度（以中心为基准）
    var alphaMul = (0.95 + audio.level * 0.2) * (1 + this.lift * 0.12);
    for (i = 0; i < CLOUDS.length; i++) {
      C = CLOUDS[i];
      var tex = this.tex[i];
      for (L = 0; L < C.layers; L++) {
        var sc = C.scale * (1 + L * 0.45);
        var tw = w * sc;
        var th = h * sc;
        var fx = this.phase * C.vx * (1 + L * 0.7);
        var fy = this.phase * C.vy * (1 + L * 0.7);
        var ox = (fx - Math.floor(fx)) * tw;
        var oy = (fy - Math.floor(fy)) * th;
        var a = C.alpha * alphaMul * (L === 0 ? 1 : 0.7);
        bctx.globalAlpha = a > 1 ? 1 : a;
        drawTiled(bctx, tex, w, h, cx, cy, tw, th, ox, oy, sm);
      }
    }

    /* 4) 放大到主画布（雾感的来源） */
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.buf, 0, 0, w, h);

    /* 5) 星点：极少量、低透明度，随高频微微闪烁 */
    ctx.globalCompositeOperation = 'lighter';
    var sn = this.starCount;
    for (k = 0; k < sn; k++) {
      var tw2 = 0.55 + 0.45 * Math.sin(t * this.starS[k] + this.starP[k]);
      var sa = this.starA[k] * tw2 * (0.7 + this.shimmer * 1.0);
      if (sa <= 0.01) continue;
      var sr = this.starR[k];
      ctx.globalAlpha = sa;
      ctx.drawImage(this.starSprite, this.starX[k] * w - sr, this.starY[k] * h - sr, sr * 2, sr * 2);
    }

    /* 6) 暗角：把视线收向画面中部 */
    if (!this.vignette) {
      var vr = Math.sqrt(w * w + h * h) * 0.62;
      this.vignette = ctx.createRadialGradient(cx, h * 0.46, vr * 0.38, cx, h * 0.46, vr);
      this.vignette.addColorStop(0, 'rgba(0,0,0,0)');
      this.vignette.addColorStop(1, 'rgba(2,3,10,0.5)');
    }
    ctx.globalCompositeOperation = 'source-over';
    ctx.globalAlpha = 1;
    ctx.fillStyle = this.vignette;
    ctx.fillRect(0, 0, w, h);
  };

  MV.registerEffect({
    id: 'nebula-haze',
    index: 5,
    name: '星云薄雾',
    nameEn: 'Nebula Haze',
    style: '星云薄雾 · 深空雾霭',
    description:
      '若干层絮状雾霭在深空里缓慢漂移，云团由随机游走路径上的柔光斑点烘焙而成，叠加后有层次、有疏密。' +
      '雾随响度加快漂移、随低频呼吸，中心随节拍柔和提亮，星点随高频微微闪烁。',
    palette: ['#070a1a', '#2b2f6b', '#5a3f8a', '#b06ab3', '#3a6ea5'],
    reactivity: [
      '整体响度 → 云层漂移速度与透明度',
      '低频 → 云团尺度（以中心为基准呼吸）',
      '高频 → 星点微闪',
      '节拍 → 平滑辉光（中心柔光 + 云层透明度）'
    ],
    tech: [
      '随机游走路径盖印椭圆柔光斑点，烘焙成可无缝平铺的低分辨率云图',
      '同一张云图以不同缩放与速度平铺叠加，形成层次',
      '1/4 分辨率离屏缓冲 + 双线性放大，雾感更足'
    ],
    create: function () {
      return new NebulaHaze();
    }
  });
})(window);
