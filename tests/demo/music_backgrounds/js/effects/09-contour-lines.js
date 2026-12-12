/*!
 * MusicViz — 效果 09 · 等高线 Contour Lines
 * ---------------------------------------------------------------------------
 * 风格：地形纹线 / 高端数据艺术。
 * 视觉：由缓慢形变的噪声场生成的等高线（粗网格上的 marching squares）。线条极细，
 *       透明度随高程变化 —— 低处是暗青灰、高处是浅青白，每隔几层有一条略粗的计曲线；
 *       线条之间留白充足，像一张安静的地形图。
 *
 * 音频联动（全部平滑，幅度克制）：
 *   整体响度 level → 噪声场形变速度
 *   低频 bass       → 高程起伏幅度（等高线疏密随之变化）
 *   节拍 beat       → 经指数平滑后的高程脉冲（中心一圈等高线向外鼓出）
 *   高频 treble     → 线条亮度
 *
 * 实现要点：
 *   1. 网格约 64×36（按 env.density 变粗），每帧先算节点高程，再算每个单元的最小/最大值；
 *   2. 逐层 marching squares 时用单元的 [min, max] 剪枝，绝大多数单元直接跳过；
 *   3. 每层一次 stroke（颜色与基础透明度在 resize 时算好，运行时只改 globalAlpha）；
 *   4. 节拍脉冲用预计算的径向权重数组叠加，不在循环里做 exp。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;

  var BASE = '#0c1116';
  var C_LOW = '#3d5a6c';
  var C_MID = '#8fb8c9';
  var C_HIGH = '#e6f1f5';

  var LEVELS = 13; // 等高线层数
  var LEVEL_MIN = 0.22;
  var LEVEL_MAX = 0.8;
  var INDEX_EVERY = 4; // 每隔几层画一条计曲线
  var DOWNSCALE = 8;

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
  function ContourLines() {
    this.noiseA = createNoise2D(311);
    this.noiseB = createNoise2D(733);
    this.noiseC = createNoise2D(1217);

    this.w = 0;
    this.h = 0;
    this.cell = 0;
    this.cols = 0;
    this.rows = 0;
    this.field = null; // 节点高程
    this.cellMin = null; // 每个单元的最小/最大高程（用于剪枝）
    this.cellMax = null;
    this.pulseW = null; // 节拍脉冲的径向权重
    this.levelStyles = []; // 每层的颜色（不含透明度）
    this.levelAlpha = new Float32Array(LEVELS);
    this.levelWidth = new Float32Array(LEVELS);

    this.bg = null;
    this.ft = 0; // 噪声场演化相位
    this.lift = 0; // 节拍脉冲（平滑后）
  }

  /** 预渲染背景：基底 + 中心一团极淡的青雾 + 暗角。 */
  ContourLines.prototype._buildBackground = function (env) {
    var bw = Math.max(32, Math.round(env.width / DOWNSCALE));
    var bh = Math.max(18, Math.round(env.height / DOWNSCALE));
    var canvas = U.createCanvas(bw, bh);
    var g = canvas.getContext('2d');
    var diag = Math.sqrt(bw * bw + bh * bh);

    g.fillStyle = BASE;
    g.fillRect(0, 0, bw, bh);

    var haze = g.createRadialGradient(bw * 0.5, bh * 0.46, 0, bw * 0.5, bh * 0.46, diag * 0.46);
    haze.addColorStop(0, 'rgba(40,66,80,0.34)');
    haze.addColorStop(0.55, 'rgba(24,40,50,0.16)');
    haze.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = haze;
    g.fillRect(0, 0, bw, bh);

    var vg = g.createRadialGradient(bw * 0.5, bh * 0.48, diag * 0.24, bw * 0.5, bh * 0.48, diag * 0.64);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,0.52)');
    g.fillStyle = vg;
    g.fillRect(0, 0, bw, bh);

    this.bg = canvas;
  };

  ContourLines.prototype._build = function (env) {
    var w = env.width;
    var h = env.height;
    this.w = w;
    this.h = h;

    // 网格约 72×40；画质越低网格越粗
    var cell = Math.max(w / 72, h / 40) / (0.55 + 0.45 * env.density);
    cell = Math.max(8, cell);
    this.cell = cell;
    var cols = Math.ceil(w / cell) + 2;
    var rows = Math.ceil(h / cell) + 2;
    this.cols = cols;
    this.rows = rows;

    this.field = new Float32Array(cols * rows);
    this.cellMin = new Float32Array((cols - 1) * (rows - 1));
    this.cellMax = new Float32Array((cols - 1) * (rows - 1));

    // 节拍脉冲的径向权重：中心最高，向外衰减
    var pulseW = new Float32Array(cols * rows);
    var cx = w * 0.5;
    var cy = h * 0.48;
    var sigma = env.unit * 0.34;
    var inv = 1 / (2 * sigma * sigma);
    for (var j = 0; j < rows; j++) {
      var dy = j * cell - cy;
      for (var i = 0; i < cols; i++) {
        var dx = i * cell - cx;
        pulseW[j * cols + i] = Math.exp(-(dx * dx + dy * dy) * inv);
      }
    }
    this.pulseW = pulseW;

    // 每层的颜色 / 基础透明度 / 线宽
    for (var k = 0; k < LEVELS; k++) {
      var e = k / (LEVELS - 1);
      this.levelStyles[k] =
        e < 0.6 ? U.mixHex(C_LOW, C_MID, e / 0.6) : U.mixHex(C_MID, C_HIGH, (e - 0.6) / 0.4);
      this.levelAlpha[k] = 0.14 + e * 0.36;
      this.levelWidth[k] = k % INDEX_EVERY === 0 ? 1.3 : 0.9;
    }

    this._buildBackground(env);
  };

  ContourLines.prototype.init = function (env) {
    this._build(env);
  };

  ContourLines.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  ContourLines.prototype.render = function (ctx, env, audio, t, dt) {
    var w = this.w;
    var h = this.h;
    var cols = this.cols;
    var rows = this.rows;
    var cell = this.cell;
    var field = this.field;
    var cellMin = this.cellMin;
    var cellMax = this.cellMax;
    var pulseW = this.pulseW;
    var i;
    var j;
    var k;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    this.ft += dt * (0.028 + audio.level * 0.05);
    var ft = this.ft;
    var amp = 1.25 + audio.bass * 0.6;
    var pulse = this.lift * 0.12;
    var bright = 0.84 + audio.treble * 0.28 + this.lift * 0.06;

    /* 2) 背景 */
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.bg, 0, 0, w, h);

    /* 3) 节点高程：三个倍频的值噪声 + 节拍脉冲 */
    var nA = this.noiseA;
    var nB = this.noiseB;
    var nC = this.noiseC;
    var freq = 2.6 / w;
    var half = 0.5 * amp;
    for (j = 0; j < rows; j++) {
      var ny = j * cell * freq;
      var rowBase = j * cols;
      for (i = 0; i < cols; i++) {
        var nx = i * cell * freq;
        var v =
          nA(nx + ft, ny + ft * 0.55) * 0.6 +
          nB(nx * 2.1 - ft * 1.4, ny * 2.1 + 5.2) * 0.28 +
          nC(nx * 4.3 + ft * 2.1, ny * 4.3 - 3.3) * 0.12;
        field[rowBase + i] = 0.5 + v * half + pulse * pulseW[rowBase + i];
      }
    }

    /* 4) 每个单元的最小/最大值，供逐层剪枝 */
    var cw = cols - 1;
    var ch = rows - 1;
    for (j = 0; j < ch; j++) {
      var rb = j * cols;
      var cb = j * cw;
      for (i = 0; i < cw; i++) {
        var p = rb + i;
        var a = field[p];
        var b = field[p + 1];
        var c = field[p + cols + 1];
        var d = field[p + cols];
        var mn = a < b ? a : b;
        if (c < mn) mn = c;
        if (d < mn) mn = d;
        var mx = a > b ? a : b;
        if (c > mx) mx = c;
        if (d > mx) mx = d;
        cellMin[cb + i] = mn;
        cellMax[cb + i] = mx;
      }
    }

    /* 5) 逐层 marching squares，每层一次 stroke */
    ctx.lineCap = 'round';
    ctx.lineJoin = 'round';
    var span = LEVEL_MAX - LEVEL_MIN;
    for (k = 0; k < LEVELS; k++) {
      var lv = LEVEL_MIN + (span * k) / (LEVELS - 1);
      ctx.globalAlpha = U.clamp01(this.levelAlpha[k] * bright);
      ctx.strokeStyle = this.levelStyles[k];
      ctx.lineWidth = this.levelWidth[k];
      ctx.beginPath();

      for (j = 0; j < ch; j++) {
        var rb2 = j * cols;
        var cb2 = j * cw;
        var y0 = j * cell;
        for (i = 0; i < cw; i++) {
          var ci = cb2 + i;
          if (lv < cellMin[ci] || lv > cellMax[ci]) continue;
          var q = rb2 + i;
          var va = field[q];
          var vb = field[q + 1];
          var vc = field[q + cols + 1];
          var vd = field[q + cols];
          var idx = (va > lv ? 1 : 0) | (vb > lv ? 2 : 0) | (vc > lv ? 4 : 0) | (vd > lv ? 8 : 0);
          if (idx === 0 || idx === 15) continue;

          var x0 = i * cell;
          var dT = vb - va;
          var dR = vc - vb;
          var dB = vc - vd;
          var dL = vd - va;
          var tT = dT === 0 ? 0.5 : (lv - va) / dT;
          var tR = dR === 0 ? 0.5 : (lv - vb) / dR;
          var tB = dB === 0 ? 0.5 : (lv - vd) / dB;
          var tL = dL === 0 ? 0.5 : (lv - va) / dL;
          var Tx = x0 + tT * cell;
          var Ty = y0;
          var Rx = x0 + cell;
          var Ry = y0 + tR * cell;
          var Bx = x0 + tB * cell;
          var By = y0 + cell;
          var Lx = x0;
          var Ly = y0 + tL * cell;

          switch (idx) {
            case 1:
            case 14:
              ctx.moveTo(Lx, Ly);
              ctx.lineTo(Tx, Ty);
              break;
            case 2:
            case 13:
              ctx.moveTo(Tx, Ty);
              ctx.lineTo(Rx, Ry);
              break;
            case 3:
            case 12:
              ctx.moveTo(Lx, Ly);
              ctx.lineTo(Rx, Ry);
              break;
            case 4:
            case 11:
              ctx.moveTo(Rx, Ry);
              ctx.lineTo(Bx, By);
              break;
            case 6:
            case 9:
              ctx.moveTo(Tx, Ty);
              ctx.lineTo(Bx, By);
              break;
            case 7:
            case 8:
              ctx.moveTo(Lx, Ly);
              ctx.lineTo(Bx, By);
              break;
            default: {
              // 5 / 10：鞍点，用单元中心的高程决定连法
              var center = (va + vb + vc + vd) * 0.25;
              if (center > lv === (idx === 5)) {
                ctx.moveTo(Lx, Ly);
                ctx.lineTo(Bx, By);
                ctx.moveTo(Tx, Ty);
                ctx.lineTo(Rx, Ry);
              } else {
                ctx.moveTo(Lx, Ly);
                ctx.lineTo(Tx, Ty);
                ctx.moveTo(Rx, Ry);
                ctx.lineTo(Bx, By);
              }
              break;
            }
          }
        }
      }
      ctx.stroke();
    }
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'contour-lines',
    index: 9,
    name: '等高线',
    nameEn: 'Contour Lines',
    style: '等高线 · 地形纹线',
    description:
      '由缓慢形变的噪声场生成的等高线，线条极细，透明度随高程从暗青灰过渡到浅青白。' +
      '低频让地形起伏更明显，节拍让中心一圈等高线轻轻鼓出，整体像一张安静的地形图。',
    palette: ['#0c1116', '#3d5a6c', '#8fb8c9', '#e6f1f5'],
    reactivity: [
      '整体响度 → 噪声场形变速度',
      '低频 → 高程起伏幅度',
      '节拍 → 平滑后的高程脉冲',
      '高频 → 线条亮度'
    ],
    tech: [
      '粗网格 marching squares（约 72×40 单元）',
      '按单元 [min,max] 剪枝，逐层一次 stroke 批量描边',
      '颜色与基础透明度预计算，运行时只改 globalAlpha',
      '节拍脉冲用预计算径向权重叠加，循环内不做 exp'
    ],
    create: function () {
      return new ContourLines();
    }
  });
})(window);
