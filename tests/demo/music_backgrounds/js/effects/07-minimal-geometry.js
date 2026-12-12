/*!
 * MusicViz — 效果 07 · 极简几何 Minimal Geometry
 * ---------------------------------------------------------------------------
 * 风格：细线星盘 / 高级腕表表盘。
 * 视觉：一组同心细线圆环与圆弧各自以不同速度缓慢旋转，配两圈刻度短线、一段金色强调弧
 *       与几颗沿环运行的微光点；线宽不超过 1.5px、透明度不超过 0.5，大量留白，
 *       底层只有一圈极淡的暖雾与暗角。
 *
 * 音频联动（全部平滑，幅度克制）：
 *   频带 bandsSmooth → 各圆弧扫过的角度（每段弧绑定一个频带）
 *   节拍 beat        → 经指数平滑后的环半径微胀（约 2%）
 *   高频 treble      → 刻度亮度
 *   整体响度 level   → 旋转速度（×0.6 ~ ×1.8）
 *
 * 实现要点：
 *   1. 同心环、刻度、圆弧按透明度分组批量描边，整幅画面不到十次 stroke；
 *   2. 金色强调弧用双遍描边（宽而淡 + 细而亮）做辉光，端点用预渲染光点贴图；
 *   3. 圆弧角度、环半径、刻度亮度都是连续量，暂停时靠 spin 与 t 保持缓慢转动；
 *   4. 背景暖雾与暗角在 resize 时预渲染，每帧一次放大 drawImage。
 */
(function (global) {
  'use strict';

  var MV = global.MusicViz;
  var U = MV.util;
  var TAU = U.TAU;

  var BASE = '#0e0f13';
  var C_LINE = '#e9e4d8';
  var C_GOLD = '#d4a15a';
  var C_SLATE = '#5b6475';

  /** 环半径（相对 env.unit），由内到外。 */
  var RING_R = [0.085, 0.13, 0.175, 0.23, 0.29, 0.36, 0.44, 0.53, 0.63, 0.74, 0.87, 1.02];
  /** 圆弧的透明度分组（同组一次描边）。 */
  var ARC_ALPHA = [0.2, 0.3, 0.4];
  var ACCENT_RING = 2; // 强调环（较亮的一圈完整细圆）
  var TICK_R = 0.175; // 内圈刻度所在半径
  var TICK_R2 = 0.63; // 外圈刻度所在半径
  var GOLD_R = 0.29; // 金色强调弧半径
  var DOWNSCALE = 8;

  /** 生成一套固定的环与圆弧布局（每次重建都用同一个种子，画面一致）。 */
  function buildRings() {
    var rng = U.createRng(707);
    var rings = [];
    for (var i = 0; i < RING_R.length; i++) {
      var ring = { r: RING_R[i], full: false, speed: 0, phase: rng() * TAU, arcs: [] };
      if (i % 2 === 0) {
        ring.full = true;
      } else {
        var n = rng() < 0.5 ? 1 : 2;
        for (var k = 0; k < n; k++) {
          ring.arcs.push({
            offset: rng() * TAU,
            sweep: 0.3 + rng() * 0.7,
            gain: 0.5 + rng() * 0.9,
            band: 3 + Math.floor(rng() * 56),
            alpha: ARC_ALPHA[Math.floor(rng() * ARC_ALPHA.length)]
          });
        }
        ring.speed = (0.018 + rng() * 0.05) * (rng() < 0.5 ? -1 : 1);
      }
      rings.push(ring);
    }
    return rings;
  }

  /** 预渲染背景：基底 + 中心一圈极淡暖雾 + 暗角。 */
  function buildBackground(env) {
    var bw = Math.max(32, Math.round(env.width / DOWNSCALE));
    var bh = Math.max(18, Math.round(env.height / DOWNSCALE));
    var canvas = U.createCanvas(bw, bh);
    var g = canvas.getContext('2d');
    var diag = Math.sqrt(bw * bw + bh * bh);

    g.fillStyle = BASE;
    g.fillRect(0, 0, bw, bh);

    var warm = g.createRadialGradient(bw * 0.5, bh * 0.5, 0, bw * 0.5, bh * 0.5, diag * 0.46);
    warm.addColorStop(0, 'rgba(72,58,40,0.5)');
    warm.addColorStop(0.55, 'rgba(40,35,30,0.24)');
    warm.addColorStop(1, 'rgba(0,0,0,0)');
    g.fillStyle = warm;
    g.fillRect(0, 0, bw, bh);

    var vg = g.createRadialGradient(bw * 0.5, bh * 0.5, diag * 0.24, bw * 0.5, bh * 0.5, diag * 0.64);
    vg.addColorStop(0, 'rgba(0,0,0,0)');
    vg.addColorStop(1, 'rgba(0,0,0,0.55)');
    g.fillStyle = vg;
    g.fillRect(0, 0, bw, bh);

    return canvas;
  }

  /**
   * @constructor
   */
  function MinimalGeometry() {
    this.w = 0;
    this.h = 0;
    this.unit = 0;
    this.cx = 0;
    this.cy = 0;
    this.rings = null;
    this.markers = null;
    this.bg = null;
    this.spriteGold = null;
    this.spritePale = null;
    this.spin = 0; // 全局旋转累计（受响度调制）
    this.lift = 0; // 节拍微胀（平滑后）
  }

  MinimalGeometry.prototype._build = function (env) {
    this.w = env.width;
    this.h = env.height;
    this.unit = env.unit;
    this.cx = env.width * 0.5;
    this.cy = env.height * 0.5;
    this.rings = buildRings();
    this.bg = buildBackground(env);
    if (!this.spriteGold) {
      this.spriteGold = U.createGlowSprite(9, C_GOLD, 0.85);
      this.spritePale = U.createGlowSprite(8, C_LINE, 0.8);
    }
    this.markers = [
      { r: 0.44, speed: 0.07, phase: 0.6, size: 9, alpha: 0.42 },
      { r: 0.53, speed: -0.045, phase: 2.4, size: 7, alpha: 0.34 },
      { r: 0.74, speed: 0.03, phase: 4.1, size: 10, alpha: 0.3 }
    ];
  };

  MinimalGeometry.prototype.init = function (env) {
    this._build(env);
  };

  MinimalGeometry.prototype.resize = function (env) {
    this._build(env);
  };

  /**
   * @param {CanvasRenderingContext2D} ctx
   * @param {Object} env
   * @param {MusicViz.AudioAnalyzer} audio
   * @param {number} t 进入效果后的时间（秒）
   * @param {number} dt 帧间隔（秒）
   */
  MinimalGeometry.prototype.render = function (ctx, env, audio, t, dt) {
    var w = this.w;
    var h = this.h;
    var cx = this.cx;
    var cy = this.cy;
    var rings = this.rings;
    var i;
    var k;

    /* 1) 平滑后的调制量 */
    this.lift = U.damp(this.lift, audio.beat ? 1 : 0, audio.beat ? 12 : 3, dt);
    var speedMul = U.clamp(0.6 + audio.level * 1.2, 0.6, 1.8);
    this.spin += dt * speedMul;
    var swell = 1 + this.lift * 0.02 + 0.004 * Math.sin(t * 0.35);
    var unit = this.unit * swell;
    var tickAlpha = 0.16 + audio.treble * 0.3;

    /* 2) 背景 */
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = 'high';
    ctx.drawImage(this.bg, 0, 0, w, h);

    ctx.lineCap = 'butt';
    ctx.lineJoin = 'round';

    /* 3) 十字基准线：极淡，给画面一个坐标轴 */
    ctx.strokeStyle = U.rgba(C_SLATE, 0.16);
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(0, cy);
    ctx.lineTo(w, cy);
    ctx.moveTo(cx, 0);
    ctx.lineTo(cx, h);
    ctx.stroke();

    /* 4) 完整细圆环 */
    ctx.strokeStyle = U.rgba(C_LINE, 0.14);
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (i = 0; i < rings.length; i++) {
      if (!rings[i].full || i === ACCENT_RING) continue;
      var rr = rings[i].r * unit;
      ctx.moveTo(cx + rr, cy);
      ctx.arc(cx, cy, rr, 0, TAU);
    }
    ctx.stroke();

    var ar = rings[ACCENT_RING].r * unit;
    ctx.strokeStyle = U.rgba(C_LINE, 0.26);
    ctx.beginPath();
    ctx.moveTo(cx + ar, cy);
    ctx.arc(cx, cy, ar, 0, TAU);
    ctx.stroke();

    /* 5) 刻度：内圈 60 根（每 5 根加长）+ 外圈 120 根 + 中心小表盘 12 根 */
    var tr = TICK_R * unit;
    var rot = this.spin * 0.02;
    ctx.strokeStyle = U.rgba(C_LINE, tickAlpha);
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (k = 0; k < 60; k++) {
      var a = (k / 60) * TAU + rot;
      var ca = Math.cos(a);
      var sa = Math.sin(a);
      var len = k % 5 === 0 ? 9 : 4.5;
      ctx.moveTo(cx + ca * tr, cy + sa * tr);
      ctx.lineTo(cx + ca * (tr + len), cy + sa * (tr + len));
    }
    ctx.stroke();

    var tr0 = rings[0].r * unit;
    ctx.strokeStyle = U.rgba(C_SLATE, 0.3 + audio.treble * 0.2);
    ctx.beginPath();
    for (k = 0; k < 12; k++) {
      var a0 = (k / 12) * TAU - rot * 1.6;
      var c0 = Math.cos(a0);
      var s0 = Math.sin(a0);
      ctx.moveTo(cx + c0 * (tr0 - 5), cy + s0 * (tr0 - 5));
      ctx.lineTo(cx + c0 * (tr0 + 3), cy + s0 * (tr0 + 3));
    }
    ctx.stroke();

    var tr2 = TICK_R2 * unit;
    ctx.strokeStyle = U.rgba(C_SLATE, 0.26 + audio.treble * 0.22);
    ctx.beginPath();
    for (k = 0; k < 120; k++) {
      var a2 = (k / 120) * TAU - rot * 0.6;
      var cb = Math.cos(a2);
      var sb = Math.sin(a2);
      ctx.moveTo(cx + cb * tr2, cy + sb * tr2);
      ctx.lineTo(cx + cb * (tr2 + 4), cy + sb * (tr2 + 4));
    }
    ctx.stroke();

    /* 6) 圆弧：每段弧的角度 = 基础扫角 + 绑定频带 × 增益；按透明度分组描边 */
    for (i = 0; i < rings.length; i++) {
      var ring = rings[i];
      if (ring.speed) ring.phase += dt * ring.speed * speedMul;
    }
    for (k = 0; k < ARC_ALPHA.length; k++) {
      ctx.strokeStyle = U.rgba(C_LINE, ARC_ALPHA[k]);
      ctx.lineWidth = 1.1;
      ctx.beginPath();
      for (i = 0; i < rings.length; i++) {
        var rg = rings[i];
        if (!rg.arcs.length) continue;
        var rad = rg.r * unit;
        for (var j = 0; j < rg.arcs.length; j++) {
          var arc = rg.arcs[j];
          if (arc.alpha !== ARC_ALPHA[k]) continue;
          var start = rg.phase + arc.offset;
          var sweep = arc.sweep + arc.gain * audio.bandAt(arc.band);
          ctx.moveTo(cx + Math.cos(start) * rad, cy + Math.sin(start) * rad);
          ctx.arc(cx, cy, rad, start, start + sweep);
        }
      }
      ctx.stroke();
    }

    /* 7) 金色强调弧：宽而淡 + 细而亮，端点带一颗微光 */
    var gr = GOLD_R * unit;
    var gStart = this.spin * 0.06 + 0.4;
    var gSweep = 0.5 + audio.bandAt(20) * 1.1 + 0.08 * Math.sin(t * 0.5);
    ctx.lineCap = 'round';
    ctx.strokeStyle = U.rgba(C_GOLD, 0.09);
    ctx.lineWidth = 5;
    ctx.beginPath();
    ctx.arc(cx, cy, gr, gStart, gStart + gSweep);
    ctx.stroke();

    ctx.strokeStyle = U.rgba(C_GOLD, 0.5);
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    ctx.arc(cx, cy, gr, gStart, gStart + gSweep);
    ctx.stroke();

    var gs = this.spriteGold;
    var gr2 = gs.width * 0.5;
    ctx.globalAlpha = 0.5;
    ctx.drawImage(
      gs,
      cx + Math.cos(gStart + gSweep) * gr - gr2,
      cy + Math.sin(gStart + gSweep) * gr - gr2,
      gs.width,
      gs.height
    );

    /* 8) 沿环运行的微光点 + 中心一点 */
    var ps = this.spritePale;
    for (i = 0; i < this.markers.length; i++) {
      var mk = this.markers[i];
      var ma = mk.phase + this.spin * mk.speed;
      var mr = mk.r * unit;
      ctx.globalAlpha = mk.alpha;
      ctx.drawImage(
        ps,
        cx + Math.cos(ma) * mr - mk.size * 0.5,
        cy + Math.sin(ma) * mr - mk.size * 0.5,
        mk.size,
        mk.size
      );
    }
    ctx.globalAlpha = 0.42;
    ctx.drawImage(gs, cx - 5, cy - 5, 10, 10);
    ctx.globalAlpha = 1;
  };

  MV.registerEffect({
    id: 'minimal-geometry',
    index: 7,
    name: '极简几何',
    nameEn: 'Minimal Geometry',
    style: '极简几何 · 细线星盘',
    description:
      '同心细线圆环与圆弧以不同速度缓慢旋转，配两圈刻度与一段金色强调弧，像星盘或高级腕表表盘。' +
      '线宽不超过 1.5px、透明度不超过 0.5，留白充足；频带决定圆弧扫过的角度，节拍只让圆环微胀。',
    palette: ['#0e0f13', '#e9e4d8', '#d4a15a', '#5b6475'],
    reactivity: [
      '频带 → 各圆弧扫过的角度',
      '节拍 → 平滑后的环半径微胀（约 2%）',
      '高频 → 刻度亮度',
      '整体响度 → 旋转速度（×0.6~×1.8）'
    ],
    tech: [
      '同心环 / 刻度 / 圆弧按透明度分组批量描边',
      '金色弧用双遍描边（宽淡 + 细亮）做辉光',
      '预渲染光点贴图绘制端点与运行微光点',
      '背景暖雾与暗角预渲染，每帧一次放大 drawImage'
    ],
    create: function () {
      return new MinimalGeometry();
    }
  });
})(window);
