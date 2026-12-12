/*!
 * MusicViz — 舞台（画布、渲染循环、效果切换、自适应画质）
 * ---------------------------------------------------------------------------
 * 职责：
 *   1. 管理全屏画布尺寸（CSS 像素 × 设备像素比 × 画质缩放）；
 *   2. requestAnimationFrame 主循环：更新音频分析 → 调用当前效果的 render；
 *   3. 效果切换：旧效果 dispose → 快照淡出 → 新效果 init/resize；
 *   4. 帧率统计与自适应画质：帧率不足时自动降低渲染分辨率与元素密度，
 *      保证在主流浏览器上稳定 60 FPS；
 *   5. 效果渲染异常兜底：单个效果出错不会拖垮整个循环。
 */
(function (global) {
  'use strict';

  var MusicViz = global.MusicViz || (global.MusicViz = {});
  var U = MusicViz.util;

  /** 画质档位：scale = 渲染分辨率缩放；density = 元素密度系数（粒子数等）。 */
  var QUALITY_LEVELS = [
    { key: 'high', label: '高', scale: 1.0, density: 1.0 },
    { key: 'medium', label: '中', scale: 0.8, density: 0.72 },
    { key: 'low', label: '低', scale: 0.62, density: 0.48 },
    { key: 'minimal', label: '极低', scale: 0.5, density: 0.32 }
  ];

  var MAX_DPR = 2; // 高分屏最多按 2 倍渲染，避免 4K 屏上像素量爆炸
  var FRAME_WINDOW = 120; // 帧率统计窗口（约 2 秒）
  var MAX_DT = 0.1; // 单帧最大步长，防止切后台回来后动画跳变

  /**
   * @param {HTMLCanvasElement} canvas 主画布
   * @param {HTMLCanvasElement} fadeCanvas 切换过渡用的快照画布
   * @param {MusicViz.AudioEngine} engine
   * @param {MusicViz.AudioAnalyzer} analyzer
   * @constructor
   */
  function Stage(canvas, fadeCanvas, engine, analyzer) {
    this.canvas = canvas;
    // alpha:false → 画布不透明，浏览器合成更快
    this.ctx = canvas.getContext('2d', { alpha: false });
    this.fadeCanvas = fadeCanvas;
    this.engine = engine;
    this.analyzer = analyzer;

    /** 当前效果定义（registry 中的对象）。 */
    this.def = null;
    /** 当前效果实例。 */
    this.instance = null;

    /** 传给效果的只读环境。 */
    this.env = {
      width: 0,
      height: 0,
      dpr: 1,
      pixelRatio: 1,
      density: 1,
      quality: 0,
      unit: 0,
      /**
       * 创建离屏缓冲：返回 { canvas, ctx, width, height }。
       * ctx 已按 pixelRatio 缩放，效果可以直接用 CSS 像素坐标绘制。
       */
      createBuffer: null
    };
    var env = this.env;
    env.createBuffer = function (cssW, cssH) {
      var buffer = U.createCanvas(cssW * env.pixelRatio, cssH * env.pixelRatio);
      var bctx = buffer.getContext('2d');
      bctx.setTransform(env.pixelRatio, 0, 0, env.pixelRatio, 0, 0);
      return { canvas: buffer, ctx: bctx, width: cssW, height: cssH };
    };

    /** 每帧回调（UI 用它做节流刷新）。 */
    this.onFrame = null;

    this._running = false;
    this._raf = 0;
    this._last = 0;
    this._clock = 0; // 全局累计时间
    this._effectTime = 0; // 当前效果累计时间
    this._frameCount = 0;
    this._errorCount = 0;

    this._dtRing = new Float32Array(FRAME_WINDOW);
    this._costRing = new Float32Array(FRAME_WINDOW);
    this._ringIndex = 0;
    this._ringCount = 0;

    this._qualityMode = 'auto';
    this._qualityIndex = 0;
    this._adaptClock = 0;
    this._graceUntil = 0;
    this._stableCount = 0;
    this._upgrades = 0;

    this._listeners = Object.create(null);

    this._onResize = this.resize.bind(this);
    this._onVisibility = this._handleVisibility.bind(this);
    this._frame = this._frame.bind(this);
  }

  /* ───────────────────────── 事件 ───────────────────────── */

  /** 订阅：'effect'(def) / 'quality'(level) / 'error'({def, error}) */
  Stage.prototype.on = function (name, callback) {
    (this._listeners[name] || (this._listeners[name] = [])).push(callback);
    return this;
  };

  Stage.prototype._emit = function (name, payload) {
    var list = this._listeners[name];
    if (!list) return;
    for (var i = 0; i < list.length; i++) {
      try {
        list[i](payload);
      } catch (err) {
        console.error('[MusicViz] 舞台事件回调异常：' + name, err);
      }
    }
  };

  /* ───────────────────────── 尺寸与画质 ───────────────────────── */

  /** 按当前窗口与画质档位重设画布尺寸，并通知效果重建缓冲。 */
  Stage.prototype.resize = function () {
    var env = this.env;
    var cssW = Math.max(1, global.innerWidth);
    var cssH = Math.max(1, global.innerHeight);
    var dpr = Math.min(global.devicePixelRatio || 1, MAX_DPR);
    var level = QUALITY_LEVELS[this._qualityIndex];
    var ratio = dpr * level.scale;

    var pixelW = Math.max(1, Math.round(cssW * ratio));
    var pixelH = Math.max(1, Math.round(cssH * ratio));
    if (this.canvas.width !== pixelW) this.canvas.width = pixelW;
    if (this.canvas.height !== pixelH) this.canvas.height = pixelH;

    env.width = cssW;
    env.height = cssH;
    env.dpr = dpr;
    env.pixelRatio = ratio;
    env.density = level.density;
    env.quality = this._qualityIndex;
    env.unit = Math.min(cssW, cssH);

    if (this.instance && this.instance.resize) {
      this._safeCall('resize', this.instance.resize);
    }
  };

  /**
   * 设置画质模式。
   * @param {'auto'|'high'|'medium'|'low'|'minimal'} mode
   */
  Stage.prototype.setQualityMode = function (mode) {
    this._qualityMode = mode;
    var index = 0;
    if (mode !== 'auto') {
      for (var i = 0; i < QUALITY_LEVELS.length; i++) {
        if (QUALITY_LEVELS[i].key === mode) index = i;
      }
    }
    this._stableCount = 0;
    this._setQualityIndex(index);
  };

  Stage.prototype._setQualityIndex = function (index) {
    if (index === this._qualityIndex) return;
    this._qualityIndex = index;
    this._graceUntil = this._clock + 1.5; // 档位变化后给 1.5 秒观察期
    this.resize();
    this._emit('quality', QUALITY_LEVELS[index]);
  };

  /** 当前画质档位对象。 */
  Stage.prototype.getQuality = function () {
    return QUALITY_LEVELS[this._qualityIndex];
  };

  /** 全部画质档位（供 UI 下拉框使用）。 */
  Stage.QUALITY_LEVELS = QUALITY_LEVELS;

  /* ───────────────────────── 效果切换 ───────────────────────── */

  /**
   * 切换到指定效果。
   * @param {string} id 效果 id
   * @param {{immediate?: boolean}} [opts] immediate=true 时跳过淡出过渡
   * @returns {boolean} 效果是否存在
   */
  Stage.prototype.setEffect = function (id, opts) {
    var def = MusicViz.getEffect(id);
    if (!def) return false;
    opts = opts || {};
    if (def === this.def && this.instance) return true;

    if (this.instance && !opts.immediate) this._snapshotForFade();
    this._disposeInstance();

    this.def = def;
    this._effectTime = 0;
    this._errorCount = 0;
    // 切换效果后的首帧包含缓冲重建等一次性开销，不计入帧率统计
    this.resetStats();
    this._graceUntil = this._clock + 1;
    this.instance = def.create();
    if (!this.instance || typeof this.instance.render !== 'function') {
      throw new Error('效果 ' + id + ' 的 create() 必须返回带 render 方法的对象');
    }
    if (this.instance.init) this._safeCall('init', this.instance.init);
    if (this.instance.resize) this._safeCall('resize', this.instance.resize);

    this._emit('effect', def);
    return true;
  };

  Stage.prototype._disposeInstance = function () {
    var instance = this.instance;
    this.instance = null;
    this.def = null;
    if (instance && instance.dispose) {
      try {
        instance.dispose();
      } catch (err) {
        console.error('[MusicViz] 效果 dispose 异常', err);
      }
    }
  };

  /** 把当前画面复制到快照画布并淡出，实现效果之间的交叉过渡。 */
  Stage.prototype._snapshotForFade = function () {
    var fade = this.fadeCanvas;
    if (!fade) return;
    try {
      fade.width = this.canvas.width;
      fade.height = this.canvas.height;
      fade.getContext('2d').drawImage(this.canvas, 0, 0);
      fade.style.transition = 'none';
      fade.style.opacity = '1';
      // 下一帧再恢复过渡并置为透明，避免两处样式在同一帧内合并
      global.requestAnimationFrame(function () {
        fade.style.transition = '';
        fade.style.opacity = '0';
      });
    } catch (err) {
      /* 快照失败不影响切换 */
    }
  };

  /* ───────────────────────── 主循环 ───────────────────────── */

  Stage.prototype.start = function () {
    if (this._running) return;
    this._running = true;
    this._last = global.performance.now();
    this._graceUntil = this._clock + 3; // 启动阶段（脚本解析、音频解码）不参与自适应
    global.addEventListener('resize', this._onResize);
    document.addEventListener('visibilitychange', this._onVisibility);
    this.resize();
    this._raf = global.requestAnimationFrame(this._frame);
  };

  Stage.prototype.stop = function () {
    this._running = false;
    global.cancelAnimationFrame(this._raf);
    global.removeEventListener('resize', this._onResize);
    document.removeEventListener('visibilitychange', this._onVisibility);
  };

  Stage.prototype._handleVisibility = function () {
    this._last = global.performance.now();
    this._graceUntil = this._clock + 1.5;
  };

  Stage.prototype._frame = function (now) {
    if (!this._running) return;
    this._raf = global.requestAnimationFrame(this._frame);

    var dt = (now - this._last) / 1000;
    this._last = now;
    if (!(dt > 0)) dt = 1 / 60;
    if (dt > MAX_DT) dt = MAX_DT;

    this._clock += dt;
    this._effectTime += dt;
    this._frameCount++;

    // 1) 音频特征
    this.analyzer.update(dt, this.engine.playing);

    // 2) 绘制
    var ratio = this.env.pixelRatio;
    var ctx = this.ctx;
    ctx.setTransform(ratio, 0, 0, ratio, 0, 0);
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.shadowBlur = 0;
    ctx.shadowColor = 'transparent';

    var started = global.performance.now();
    if (this.instance) {
      try {
        this.instance.render(ctx, this.env, this.analyzer, this._effectTime, dt);
      } catch (err) {
        this._handleRenderError(err);
      }
    }
    var cost = global.performance.now() - started;

    // 3) 统计与自适应
    this._dtRing[this._ringIndex] = dt;
    this._costRing[this._ringIndex] = cost;
    this._ringIndex = (this._ringIndex + 1) % FRAME_WINDOW;
    if (this._ringCount < FRAME_WINDOW) this._ringCount++;
    this._adaptQuality(dt);

    if (this.onFrame) {
      try {
        this.onFrame(dt);
      } catch (err2) {
        console.error('[MusicViz] onFrame 回调异常', err2);
      }
    }
  };

  /** 帧率不足时降档；长时间稳定满帧时最多尝试升档 2 次（防止来回抖动）。 */
  Stage.prototype._adaptQuality = function (dt) {
    if (this._qualityMode !== 'auto') return;
    this._adaptClock += dt;
    if (this._adaptClock < 0.5) return;
    this._adaptClock = 0;
    if (this._clock < this._graceUntil || document.hidden) return;
    if (this._ringCount < 30) return;

    var stats = this.getStats();
    if (stats.fps < 52 && this._qualityIndex < QUALITY_LEVELS.length - 1) {
      this._stableCount = 0;
      this._setQualityIndex(this._qualityIndex + 1);
      return;
    }
    if (stats.fps > 58.5 && this._qualityIndex > 0 && this._upgrades < 2) {
      this._stableCount++;
      if (this._stableCount >= 16) {
        this._stableCount = 0;
        this._upgrades++;
        this._setQualityIndex(this._qualityIndex - 1);
      }
      return;
    }
    this._stableCount = 0;
  };

  /**
   * 性能统计。
   * @returns {{fps:number, fpsMin:number, renderMsAvg:number, renderMsMax:number,
   *            frames:number, quality:string, qualityLabel:string, pixelRatio:number,
   *            canvasW:number, canvasH:number, density:number, errors:number}}
   */
  Stage.prototype.getStats = function () {
    var n = this._ringCount;
    var sumDt = 0;
    var maxDt = 0;
    var sumCost = 0;
    var maxCost = 0;
    for (var i = 0; i < n; i++) {
      var d = this._dtRing[i];
      sumDt += d;
      if (d > maxDt) maxDt = d;
      var c = this._costRing[i];
      sumCost += c;
      if (c > maxCost) maxCost = c;
    }
    var level = QUALITY_LEVELS[this._qualityIndex];
    return {
      fps: n ? n / sumDt : 0,
      fpsMin: maxDt > 0 ? 1 / maxDt : 0,
      renderMsAvg: n ? sumCost / n : 0,
      renderMsMax: maxCost,
      frames: this._frameCount,
      quality: level.key,
      qualityLabel: level.label,
      pixelRatio: this.env.pixelRatio,
      canvasW: this.canvas.width,
      canvasH: this.canvas.height,
      density: level.density,
      errors: this._errorCount
    };
  };

  /** 清空统计窗口（切换效果或开始新一轮测量时调用）。 */
  Stage.prototype.resetStats = function () {
    this._ringCount = 0;
    this._ringIndex = 0;
  };

  /* ───────────────────────── 异常兜底 ───────────────────────── */

  Stage.prototype._safeCall = function (name, fn) {
    try {
      fn.call(this.instance, this.env);
    } catch (err) {
      this._errorCount++;
      console.error('[MusicViz] 效果 ' + (this.def && this.def.id) + ' ' + name + ' 异常', err);
      this._emit('error', { def: this.def, error: err });
    }
  };

  Stage.prototype._handleRenderError = function (err) {
    this._errorCount++;
    if (this._errorCount === 1 || this._errorCount === 30) {
      console.error(
        '[MusicViz] 效果 ' + (this.def && this.def.id) + ' 渲染异常（第 ' + this._errorCount + ' 次）',
        err
      );
    }
    if (this._errorCount === 30) {
      this._emit('error', { def: this.def, error: err });
    }
    // 兜底画面：避免整屏空白
    var ctx = this.ctx;
    var env = this.env;
    ctx.globalAlpha = 1;
    ctx.globalCompositeOperation = 'source-over';
    ctx.fillStyle = '#1a1a1a';
    ctx.fillRect(0, 0, env.width, env.height);
    ctx.fillStyle = '#ef4444';
    ctx.font = '600 16px "Microsoft YaHei UI", "Segoe UI", sans-serif';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText('效果「' + (this.def ? this.def.name : '') + '」渲染异常', env.width / 2, env.height / 2 - 12);
    ctx.fillStyle = '#888888';
    ctx.font = '13px "Microsoft YaHei UI", "Segoe UI", sans-serif';
    ctx.fillText(String(err && err.message ? err.message : err), env.width / 2, env.height / 2 + 14);
  };

  MusicViz.Stage = Stage;
})(window);
