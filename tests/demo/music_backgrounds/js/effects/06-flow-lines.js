/*!
 * MusicViz — 效果 06 · 流光曲线 Flow Lines
 * ---------------------------------------------------------------------------
 * 风格：生成艺术线条（噪声流场 + 渐隐拖尾）。
 * 视觉：五六十条极细曲线沿一个「类似旋度」的噪声向量场缓慢流动，每条线是一段较长的
 *       平滑折线，头部稍亮、尾部渐隐，像风或水流留下的痕迹。整体稀疏、克制，
 *       底层只有一层几乎静止的深色柔光，把视线收向画面中部。
 *
 * 音频联动（全部平滑，幅度克制，不抢戏）：
 *   整体响度 level   → 流动速度（×0.6 ~ ×1.8）
 *   频带 bandsSmooth → 流场扰动强度（按横坐标取样，画面左右扰动不同）
 *   节拍 beat        → 经指数平滑后的线条亮度（上升 ≤ 12/s、回落 ≤ 3/s）
 *   高频 treble      → 线头高光与头部光点亮度
 *
 * 实现要点：
 *   1. 每条线用 Float32Array 保存历史点环（只前进、不整体搬移），头部按流场增量推进；
 *   2. 每帧把所有线按「头 → 尾」展开到一块连续缓冲，再沿长度切成 5 段透明度批次，
 *      同一批次共用一次 strokeStyle —— 十几次 stroke 就能画完整幅画面；
 *   3. 辉光用双遍描边（宽而淡 + 细而亮）与预渲染光点贴图，不使用 shadowBlur；
 *   4. 柔光背景在 resize 时预渲染成 1/8 分辨率图，每帧只做一次放大 drawImage。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  var BASE = '#0a0f1c';
  var C_BLUE = '#6fb6ff';
  var C_TEAL = '#9be8d8';
  var C_PALE = '#e6f2ff';

  var MAX_LINES = 70; // 线条上限（高画质）
  var MIN_LINES = 50; // 线条下限（极低画质）
  var POINTS = 42; // 每条线保留的历史点数
  var SPACING = 7; // 相邻历史点的间距（CSS 像素）
  var BANDS = 5; // 沿长度切分的透明度段数
  var CLASSES = 3; // 颜色分组：蓝 / 青绿 / 淡白
  var MARGIN = 70; // 越界判定外扩（像素）
  var SPEED = 74; // 基础流速（像素/秒）
  var DOWNSCALE = 8; // 背景缓冲缩小倍数

  /* 沿长度的透明度与线宽（索引 0 = 尾，索引 BANDS-1 = 头） */
  var BAND_ALPHA = [0.05, 0.11, 0.19, 0.3, 0.44];
  var BAND_WIDTH = [0.9, 0.9, 1.0, 1.1, 1.25];
  var CLASS_ALPHA = [1.0, 0.86, 0.64];
  var CLASS_COLOR = [C_BLUE, C_TEAL, C_PALE];

  /** 二维值噪声（64×64 晶格，周期无缝），返回 [-1, 1]。 */
  function createNoise2D(seed) {
    var rng = U.createRng(seed);
    var N = 64;
    var table = new Float32Array(N * N);
    for (var i = 0; i < table.length; i++) table[i] = rng() * 2 - 1;
    return function (x, y) {
      var xi = Math.floor(x);
      var yi = Math.floor(y);
      var fx = x - xi;
      var fy = y - yi;
      var x0 = xi & 63;
      var x1 = (xi + 1) & 63;
      var r0 = (yi & 63) * N;
      var r1 = ((yi + 1) & 63) * N;
      var u = fx * fx * (3 - 2 * fx);
      var v = fy * fy * (3 - 2 * fy);
      var a = table[r0 + x0];
      var b = table[r0 + x1];
      var c = table[r1 + x0];
      var d = table[r1 + x1];
      var top = a + (b - a) * u;
      return top + (c + (d - c) * u - top) * v;
    };
  }

  /**
   * @constructor
   */
  function FlowLines() {
    this.rng = U.createRng(606);
    this.noiseA = createNoise2D(1201);
    this.noiseB = createNoise2D(2207);

    this.w = 0;
    this.h = 0;
    this.lineCount = 0;

    this.pts = new Float32Array(MAX_LINES * POINTS * 2); // 历史点环
    this.head = new Int32Array(MAX_LINES); // 环上最新点的下标
    this.count = new Int32Array(MAX_LINES); // 已保存的点数
    this.hx = new Float32Array(MAX_LINES); // 头部实时位置
    this.hy = new Float32Array(MAX_LINES);
    this.lx = new Float32Array(MAX_LINES); // 最近一次已保存的点
    this.ly = new Float32Array(MAX_LINES);
    this.outT = new Float32Array(MAX_LINES); // 头部越界累计时长
    this.speed = new Float32Array(MAX_LINES); // 各自的流速系数
    this.cls = new Uint8Array(MAX_LINES); // 颜色分组

    this.order = new Float32Array(MAX_LINES * (POINTS + 1) * 2); // 头→尾展开缓冲
    this.orderN = new Int32Array(MAX_LINES);

    this.bg = null; // 预渲染柔光背景
    this.sprites = null; // 头部光点贴图
    this.fieldT = 0; // 流场演化相位
    this.lift = 0; // 节拍提亮（平滑后）
    this.vx = 0; // 流场方向（供 _advance 读取）
    this.vy = 0;
  }

  /** 势函数 ψ：两个倍频的值噪声叠加。 */
  FlowLines.prototype._psi = function (x, y, s, ft) {
    return (
      this.noiseA(x * s + ft, y * s + ft * 0.37) +
      0.45 * this.noiseB(x * s * 2.3 - ft * 1.6, y * s * 2.3 + 11.3)
    );
  };

  /** 取流场方向：旋度场（∂ψ/∂y, -∂ψ/∂x）叠加一个向右的缓慢漂移。 */
  FlowLines.prototype._field = function (x, y, turb) {
    var s = 1 / 340;
    var ft = this.fieldT;
    var e = 3;
    var dy = this._psi(x, y + e, s, ft) - this._psi(x, y - e, s, ft);
    var dx = this._psi(x + e, y, s, ft) - this._psi(x - e, y, s, ft);
    var vx = dy * turb * 34 + 0.5;
    var vy = -dx * turb * 34 + 0.08;
    var len = Math.sqrt(vx * vx + vy * vy) || 1;
    this.vx = vx / len;
    this.vy = vy / len;
  };

  /** 把第 i 条线的头部沿流场推进 step 像素；走出 SPACING 就落一个历史点。 */
  FlowLines.prototype._advance = function (i, step, turb) {
    this._field(this.hx[i], this.hy[i], turb);
    var nx = this.hx[i] + this.vx * step;
    var ny = this.hy[i] + this.vy * step;
    this.hx[i] = nx;
    this.hy[i] = ny;
    var ddx = nx - this.lx[i];
    var ddy = ny - this.ly[i];
    if (ddx * ddx + ddy * ddy >= SPACING * SPACING) {
      var idx = (this.head[i] + 1) % POINTS;
      var base = i * POINTS * 2;
      this.pts[base + idx * 2] = nx;
      this.pts[base + idx * 2 + 1] = ny;
      this.head[i] = idx;
      if (this.count[i] < POINTS) this.count[i]++;
      this.lx[i] = nx;
      this.ly[i] = ny;
    }
  };

  /** 在画面内随机位置重生一条线；prewarm 时直接推进出完整长度。 */
  FlowLines.prototype._spawn = function (i, prewarm) {
    this.hx[i] = this.rng() * this.w;
    this.hy[i] = this.rng() * this.h;
    this.head[i] = 0;
    this.count[i] = 0;
    this.lx[i] = this.hx[i];
    this.ly[i] = this.hy[i];
    this.outT[i] = 0;
    if (prewarm) {
      for (var k = 0; k < POINTS + 6; k++) this._advance(i, SPACING * 1.02, 0.85);
    }
  };

  /** 预渲染深色柔光背景（基底 + 三团极淡的色雾 + 暗角）。 */
  FlowLines.prototype._buildBackground = function (env) {
    var bw = Math.max(32, Math.round(env.width / DOWNSCALE));
    var bh = Math.max(18, Math.round(env.height / DOWNSCALE));
    var canvas = U.createCanvas(bw, bh);
    var g = canvas.getContext('2d');
    var diag = Math.sqrt(bw * bw + bh * bh);

    g.fillStyle = BASE;
    g.fillRect(0, 0, bw, bh);

    g.globalCompositeOperation = 'screen';
    var glows = [
      { c: '#16304f', x: 0.24, y: 0.3, r: 0.6, a: 0.55 },
      { c: '#123a3c', x: 0.78, y: 0.72, r: 0.56, a: 0.5 },
      { c: '#1b2748', x: 0.52, y: 0.48, r: 0.78, a: 0.42 }
    ];
    for (var i = 0; i < glows.length; i++) {
      var b = glows[i];
      var grad = g.createRadialGradient(b.x * bw, b.y * bh, 0, b.x * bw, b.y * bh, diag * b.r * 0.5);
      grad.addColorStop(0, U.rgba(b.c, b.a));
      grad.addColorStop(0.5, U.rgba(b.c, b.a * 0.5));
      grad.addColorStop(1, U.rgba(b.c, 0));
      g.fillStyle = grad;
      g.fillRect(0, 0, bw, bh);
    }

    g.globalCompositeOperation = 'source-over';
    var vg = g.createRadialGradient(bw * 0.5, bh * 0.48, diag * 0.2, bw * 0.5, bh * 0.48, diag * 0.62);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,0.5)');
    g.fillStyle = vg;
    g.fillRect(0, 0, bw, bh);

    this.bg = canvas;
  };

  FlowLines.prototype._build = function (env) {
    this.w = env.width;
    this.h = env.height;
    var density = U.clamp01((env.density - 0.32) / 0.68);
    this.lineCount = Math.round(MIN_LINES + (MAX_LINES - MIN_LINES) * density);
    this._buildBackground(env);
    if (!this.sprites) {
      this.sprites = [
        U.createGlowSprite(10, C_BLUE, 0.85),
        U.createGlowSprite(10, C_TEAL, 0.8),
        U.createGlowSprite(9, C_PALE, 0.9)
      ];
    }
    for (var i = 0; i < this.lineCount; i++) {
      var r = this.rng();
      this.cls[i] = r < 0.58 ? 0 : r < 0.88 ? 1 : 2;
      this.speed[i] = 0.78 + this.rng() * 0.5;
      this._spawn(i, true);
    }
  };

  FlowLines.prototype.init = function (env) {
    this._build(env);
  };

  FlowLines.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  FlowLines.prototype.render = function (ctx, env, audio, t, dt) {
    var w = this.w;
    var h = this.h;
    var n = this.lineCount;
    var i;
    var k;
    var b;
    var c;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var level = audio.level;
    this.fieldT += dt * (0.045 + level * 0.05);
    var speedMul = U.clamp(0.62 + level * 1.15, 0.6, 1.8);
    var step = SPEED * speedMul * dt;
    var bright = 0.8 + level * 0.12 + this.lift * 0.14;
    var headGlow = 0.26 + audio.treble * 0.5 + this.lift * 0.08;

    /* 2) 背景柔光（放大到全屏） */
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.bg, 0, 0, w, h);

    /* 3) 推进所有线；头部与尾部都离开画面后重生 */
    var invW = 1 / w;
    for (i = 0; i < n; i++) {
      this._advance(i, step * this.speed[i], 0.62 + audio.sampleBands(this.hx[i] * invW) * 1.05);
      var x = this.hx[i];
      var y = this.hy[i];
      if (x < -MARGIN || x > w + MARGIN || y < -MARGIN || y > h + MARGIN) {
        this.outT[i] += dt;
        var tail = (this.head[i] - (this.count[i] - 1) + POINTS * 2) % POINTS;
        var tx = this.pts[i * POINTS * 2 + tail * 2];
        var ty = this.pts[i * POINTS * 2 + tail * 2 + 1];
        var tailOut =
          tx < -MARGIN || tx > w + MARGIN || ty < -MARGIN || ty > h + MARGIN;
        if (tailOut || this.outT[i] > 6) this._spawn(i, false);
      } else {
        this.outT[i] = 0;
      }
    }

    /* 4) 把每条线按「头 → 尾」展开到连续缓冲 */
    var order = this.order;
    var orderN = this.orderN;
    var stride = (POINTS + 1) * 2;
    for (i = 0; i < n; i++) {
      var cnt = this.count[i];
      var base = i * POINTS * 2;
      var o = i * stride;
      order[o] = this.hx[i];
      order[o + 1] = this.hy[i];
      var m = 1;
      for (k = 0; k < cnt; k++) {
        var idx = (this.head[i] - k + POINTS) % POINTS;
        order[o + m * 2] = this.pts[base + idx * 2];
        order[o + m * 2 + 1] = this.pts[base + idx * 2 + 1];
        m++;
      }
      orderN[i] = m;
    }

    /* 5) 沿长度分批描边：尾淡头亮 */
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    for (b = 0; b < BANDS; b++) {
      for (c = 0; c < CLASSES; c++) {
        ctx.strokeStyle = U.rgba(CLASS_COLOR[c], BAND_ALPHA[b] * CLASS_ALPHA[c] * bright);
        ctx.lineWidth = BAND_WIDTH[b];
        ctx.beginPath();
        for (i = 0; i < n; i++) {
          if (this.cls[i] !== c) continue;
          var mm = orderN[i];
          if (mm < 2) continue;
          var f0 = Math.floor((b * (mm - 1)) / BANDS);
          var f1 = Math.floor(((b + 1) * (mm - 1)) / BANDS);
          if (f1 <= f0) continue;
          var oo = i * stride + f0 * 2;
          ctx.moveTo(order[oo], order[oo + 1]);
          for (k = 1; k <= f1 - f0; k++) {
            ctx.lineTo(order[oo + k * 2], order[oo + k * 2 + 1]);
          }
        }
        ctx.stroke();
      }
    }

    /* 6) 头部辉光：宽而淡的一遍 + 细而亮的一遍（只画最前面一小段） */
    ctx.strokeStyle = U.rgba(C_BLUE, 0.07 * bright);
    ctx.lineWidth = 4.6;
    ctx.beginPath();
    for (i = 0; i < n; i++) {
      var m2 = orderN[i];
      if (m2 < 3) continue;
      var h0 = Math.floor(((BANDS - 1) * (m2 - 1)) / BANDS);
      var oh = i * stride + h0 * 2;
      ctx.moveTo(order[oh], order[oh + 1]);
      for (k = 1; k <= m2 - 1 - h0; k++) ctx.lineTo(order[oh + k * 2], order[oh + k * 2 + 1]);
    }
    ctx.stroke();

    ctx.strokeStyle = U.rgba(C_PALE, 0.16 + audio.treble * 0.26 + this.lift * 0.06);
    ctx.lineWidth = 1.1;
    ctx.beginPath();
    for (i = 0; i < n; i++) {
      if (orderN[i] < 3) continue;
      var op = i * stride;
      ctx.moveTo(order[op], order[op + 1]);
      ctx.lineTo(order[op + 2], order[op + 3]);
      ctx.lineTo(order[op + 4], order[op + 5]);
    }
    ctx.stroke();

    /* 7) 头部光点 */
    var sprites = this.sprites;
    for (i = 0; i < n; i++) {
      if (orderN[i] < 2) continue;
      var sp = sprites[this.cls[i]];
      var r = sp.width * 0.5;
      ctx.globalAlpha = U.clamp01(headGlow * CLASS_ALPHA[this.cls[i]]);
      ctx.drawImage(sp, this.hx[i] - r, this.hy[i] - r, sp.width, sp.height);
    }
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'flow-lines',
    index: 6,
    name: '流光曲线',
    nameEn: 'Flow Lines',
    style: '流光曲线 · 生成艺术线条',
    description:
      '五六十条极细曲线沿噪声流场缓慢流动，头部稍亮、尾部渐隐，像风或水流留下的痕迹。' +
      '线条稀疏、克制，响度让流速变快，频带让流场更曲折，节拍只做轻微提亮。',
    palette: ['#0a0f1c', '#6fb6ff', '#9be8d8', '#e6f2ff'],
    reactivity: [
      '整体响度 → 流动速度（×0.6~×1.8）',
      '频带 → 流场扰动强度',
      '节拍 → 平滑后的线条亮度',
      '高频 → 线头高光与光点亮度'
    ],
    tech: [
      'Float32Array 历史点环 + 增量推进，不做整体搬移',
      '沿长度分 5 段透明度批次描边，减少 strokeStyle 切换',
      '双遍描边（宽淡 + 细亮）与预渲染光点贴图做辉光',
      '1/8 分辨率预渲染柔光背景，每帧一次放大 drawImage'
    ],
    create: function () {
      return new FlowLines();
    }
  });
})(window);
