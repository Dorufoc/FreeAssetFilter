/*!
 * MusicViz — 全局命名空间与通用工具
 * ---------------------------------------------------------------------------
 * 约定：
 *   1. 所有模块都挂在 window.MusicViz 下，不向全局暴露其它变量；
 *   2. 全部使用「经典脚本」（非 ES Module），因此双击 index.html（file://）
 *      也能直接运行，不需要本地服务器；
 *   3. 效果模块只依赖 MusicViz.util / MusicViz.registerEffect 两个入口。
 */
(function (global) {
  'use strict';

  /** 全局唯一命名空间。 */
  var MusicViz = global.MusicViz || (global.MusicViz = {});

  MusicViz.VERSION = '1.0.0';

  var TAU = Math.PI * 2;

  /* ───────────────────────── 数学工具 ───────────────────────── */

  /** 把 v 夹到 [min, max]。 */
  function clamp(v, min, max) {
    return v < min ? min : v > max ? max : v;
  }

  /** 把 v 夹到 [0, 1]。 */
  function clamp01(v) {
    return v < 0 ? 0 : v > 1 ? 1 : v;
  }

  /** 线性插值。 */
  function lerp(a, b, t) {
    return a + (b - a) * t;
  }

  /** 反向插值：返回 v 在 [a, b] 中的归一化位置（不夹取）。 */
  function invLerp(a, b, v) {
    return (v - a) / (b - a);
  }

  /** 区间映射；clampResult 为 true 时结果夹在 [outMin, outMax]。 */
  function remap(v, inMin, inMax, outMin, outMax, clampResult) {
    var t = (v - inMin) / (inMax - inMin);
    if (clampResult) t = clamp01(t);
    return outMin + (outMax - outMin) * t;
  }

  /** 平滑阶跃。 */
  function smoothstep(edge0, edge1, x) {
    var t = clamp01((x - edge0) / (edge1 - edge0));
    return t * t * (3 - 2 * t);
  }

  /**
   * 与帧率无关的指数趋近（比 lerp(current, target, 0.1) 更稳定）。
   * @param {number} current 当前值
   * @param {number} target 目标值
   * @param {number} lambda 速率（越大越快，单位 1/秒）
   * @param {number} dt 帧间隔（秒）
   */
  function damp(current, target, lambda, dt) {
    return current + (target - current) * (1 - Math.exp(-lambda * dt));
  }

  /* ───────────────────────── 缓动函数 ───────────────────────── */

  function easeOutQuad(t) {
    return 1 - (1 - t) * (1 - t);
  }

  function easeOutCubic(t) {
    return 1 - Math.pow(1 - t, 3);
  }

  function easeInOutCubic(t) {
    return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
  }

  function easeOutBack(t) {
    var c1 = 1.70158;
    var c3 = c1 + 1;
    return 1 + c3 * Math.pow(t - 1, 3) + c1 * Math.pow(t - 1, 2);
  }

  /* ───────────────────────── 随机数 ───────────────────────── */

  /**
   * mulberry32 可复现随机数发生器。
   * 效果模块用它生成粒子/布局，保证每次切换到同一效果时画面一致。
   * @param {number} seed 种子
   * @returns {function(): number} 返回 [0, 1) 的函数
   */
  function createRng(seed) {
    var s = (seed >>> 0) || 1;
    return function () {
      s = (s + 0x6d2b79f5) >>> 0;
      var t = s;
      t = Math.imul(t ^ (t >>> 15), t | 1);
      t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
      return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
    };
  }

  /** [min, max) 均匀随机。 */
  function randRange(rng, min, max) {
    return min + (max - min) * rng();
  }

  /* ───────────────────────── 颜色 ───────────────────────── */

  var _rgbCache = Object.create(null);

  /** '#rrggbb' / '#rgb' → {r, g, b}（带缓存）。 */
  function hexToRgb(hex) {
    var cached = _rgbCache[hex];
    if (cached) return cached;
    var h = hex.charAt(0) === '#' ? hex.slice(1) : hex;
    if (h.length === 3) {
      h = h[0] + h[0] + h[1] + h[1] + h[2] + h[2];
    }
    var n = parseInt(h, 16);
    var rgb = { r: (n >> 16) & 255, g: (n >> 8) & 255, b: n & 255 };
    _rgbCache[hex] = rgb;
    return rgb;
  }

  var _rgbaCache = Object.create(null);
  var _rgbaCacheSize = 0;

  /**
   * '#rrggbb' + alpha → 'rgba(r,g,b,a)'。
   * alpha 量化到 0.01 并缓存，避免粒子循环里反复拼字符串。
   */
  function rgba(hex, alpha) {
    var a = alpha < 0 ? 0 : alpha > 1 ? 1 : alpha;
    var key = hex + '|' + Math.round(a * 100);
    var cached = _rgbaCache[key];
    if (cached) return cached;
    var c = hexToRgb(hex);
    var css =
      'rgba(' + c.r + ',' + c.g + ',' + c.b + ',' + Math.round(a * 100) / 100 + ')';
    if (_rgbaCacheSize < 8000) {
      _rgbaCache[key] = css;
      _rgbaCacheSize++;
    }
    return css;
  }

  /** 两个十六进制颜色按 t 混合，返回 {r, g, b}。 */
  function mixRgb(hexA, hexB, t) {
    var a = hexToRgb(hexA);
    var b = hexToRgb(hexB);
    return {
      r: Math.round(lerp(a.r, b.r, t)),
      g: Math.round(lerp(a.g, b.g, t)),
      b: Math.round(lerp(a.b, b.b, t))
    };
  }

  /** 两个十六进制颜色按 t 混合，直接返回 CSS 颜色串。 */
  function mixHex(hexA, hexB, t, alpha) {
    var c = mixRgb(hexA, hexB, clamp01(t));
    if (alpha == null) return 'rgb(' + c.r + ',' + c.g + ',' + c.b + ')';
    return 'rgba(' + c.r + ',' + c.g + ',' + c.b + ',' + clamp01(alpha).toFixed(3) + ')';
  }

  /** 数值 → CSS 颜色串。 */
  function rgbToCss(r, g, b, alpha) {
    if (alpha == null) {
      return 'rgb(' + (r | 0) + ',' + (g | 0) + ',' + (b | 0) + ')';
    }
    return (
      'rgba(' + (r | 0) + ',' + (g | 0) + ',' + (b | 0) + ',' + clamp01(alpha).toFixed(3) + ')'
    );
  }

  /** HSL（色相 0-360，饱和度/明度 0-1）→ CSS 颜色串。 */
  function hsl(h, s, l, alpha) {
    var hh = ((h % 360) + 360) % 360;
    var ss = Math.round(clamp01(s) * 100);
    var ll = Math.round(clamp01(l) * 100);
    if (alpha == null) return 'hsl(' + hh.toFixed(1) + ',' + ss + '%,' + ll + '%)';
    return (
      'hsla(' + hh.toFixed(1) + ',' + ss + '%,' + ll + '%,' + clamp01(alpha).toFixed(3) + ')'
    );
  }

  /* ───────────────────────── 画布 ───────────────────────── */

  /** 创建离屏画布（尺寸为「设备像素」）。 */
  function createCanvas(pixelW, pixelH) {
    var canvas = document.createElement('canvas');
    canvas.width = Math.max(1, Math.round(pixelW));
    canvas.height = Math.max(1, Math.round(pixelH));
    return canvas;
  }

  /**
   * 预渲染一张径向发光贴图，供粒子/光点用 drawImage 复用。
   * 相比每帧 createRadialGradient + shadowBlur，drawImage 在 GPU 上几乎零成本。
   * @param {number} radius 贴图半径（像素）
   * @param {string} hex 主色
   * @param {number} [core=0.9] 中心白芯不透明度（0 表示纯色）
   */
  function createGlowSprite(radius, hex, core) {
    var r = Math.max(2, Math.ceil(radius));
    var canvas = createCanvas(r * 2, r * 2);
    var g = canvas.getContext('2d');
    var grad = g.createRadialGradient(r, r, 0, r, r, r);
    grad.addColorStop(0, 'rgba(255,255,255,' + (core == null ? 0.9 : core) + ')');
    grad.addColorStop(0.22, rgba(hex, 0.78));
    grad.addColorStop(0.55, rgba(hex, 0.22));
    grad.addColorStop(1, rgba(hex, 0));
    g.fillStyle = grad;
    g.fillRect(0, 0, r * 2, r * 2);
    return canvas;
  }

  /* ───────────────────────── 噪声 ───────────────────────── */

  /**
   * 一维值噪声：返回 f(x) ∈ [-1, 1]，x 为连续坐标。
   * @param {number} seed 种子
   */
  function createNoise1D(seed) {
    var rng = createRng(seed);
    var table = new Float32Array(256);
    for (var i = 0; i < 256; i++) table[i] = rng() * 2 - 1;
    return function (x) {
      var xi = Math.floor(x);
      var f = x - xi;
      var a = table[xi & 255];
      var b = table[(xi + 1) & 255];
      var u = f * f * (3 - 2 * f);
      return a + (b - a) * u;
    };
  }

  /** 分形叠加噪声（多倍频），返回约 [-1, 1]。 */
  function fbm1D(noise, x, octaves) {
    var amp = 0.5;
    var freq = 1;
    var sum = 0;
    var norm = 0;
    var n = octaves || 3;
    for (var i = 0; i < n; i++) {
      sum += noise(x * freq) * amp;
      norm += amp;
      amp *= 0.5;
      freq *= 2;
    }
    return sum / norm;
  }

  /* ───────────────────────── 环形缓冲 ───────────────────────── */

  /**
   * 定长二维环形缓冲：用于保存「频谱/波形历史」，供卷帘、拖尾类效果使用。
   * row = 0 永远是最新一帧，row 越大越旧。
   */
  function createRingBuffer(rows, cols) {
    var data = new Float32Array(rows * cols);
    var head = 0;
    return {
      rows: rows,
      cols: cols,
      /** 压入一帧（长度不足 cols 时补 0）。 */
      push: function (src) {
        head = (head + 1) % rows;
        var base = head * cols;
        var n = Math.min(cols, src.length);
        for (var i = 0; i < n; i++) data[base + i] = src[i];
        for (var j = n; j < cols; j++) data[base + j] = 0;
      },
      /** 读取：row 0 = 最新。 */
      get: function (row, col) {
        return data[((head - row + rows) % rows) * cols + col];
      },
      clear: function () {
        data.fill(0);
      }
    };
  }

  /* ───────────────────────── 导出 ───────────────────────── */

  MusicViz.util = {
    TAU: TAU,
    clamp: clamp,
    clamp01: clamp01,
    lerp: lerp,
    invLerp: invLerp,
    remap: remap,
    smoothstep: smoothstep,
    damp: damp,
    easeOutQuad: easeOutQuad,
    easeOutCubic: easeOutCubic,
    easeInOutCubic: easeInOutCubic,
    easeOutBack: easeOutBack,
    createRng: createRng,
    randRange: randRange,
    hexToRgb: hexToRgb,
    rgba: rgba,
    mixRgb: mixRgb,
    mixHex: mixHex,
    rgbToCss: rgbToCss,
    hsl: hsl,
    createCanvas: createCanvas,
    createGlowSprite: createGlowSprite,
    createNoise1D: createNoise1D,
    fbm1D: fbm1D,
    createRingBuffer: createRingBuffer
  };
})(window);
