/*!
 * MusicViz — 界面层（导航栏 / 信息面板 / 播放器 / 工具栏 / 快捷键）
 * ---------------------------------------------------------------------------
 * 界面只做两件事：把用户的操作转成对 engine / stage 的调用，
 * 以及把 engine / stage 的状态同步回 DOM。效果本身不感知界面。
 */
(function (global) {
  'use strict';

  var MusicViz = global.MusicViz || (global.MusicViz = {});
  var U = MusicViz.util;

  var CYCLE_INTERVAL_MS = 8000; // 自动轮播间隔
  var SEEK_HOLD_MS = 400; // 拖动进度条后短暂不回写，避免与用户抢滑块

  function $(id) {
    return document.getElementById(id);
  }

  function pad2(n) {
    return n < 10 ? '0' + n : '' + n;
  }

  /** 秒 → m:ss */
  function formatTime(seconds) {
    var total = Math.max(0, Math.floor(seconds || 0));
    var m = Math.floor(total / 60);
    var s = total % 60;
    return m + ':' + (s < 10 ? '0' : '') + s;
  }

  /** 同步 range 滑块的进度填充（WebKit 用 CSS 变量绘制已播放部分）。 */
  function setFill(input) {
    var min = parseFloat(input.min) || 0;
    var max = parseFloat(input.max) || 100;
    var pct = ((parseFloat(input.value) - min) / (max - min)) * 100;
    input.style.setProperty('--fill', pct.toFixed(2) + '%');
  }

  /**
   * @param {{engine: MusicViz.AudioEngine, analyzer: MusicViz.AudioAnalyzer, stage: MusicViz.Stage}} app
   * @constructor
   */
  function UI(app) {
    this.app = app;
    this.engine = app.engine;
    this.analyzer = app.analyzer;
    this.stage = app.stage;

    this.effects = MusicViz.getEffects();
    this.currentId = null;

    this._clock = 0;
    this._playerClock = 0;
    this._statClock = 0;
    this._seekHoldUntil = 0;
    this._cycleTimer = 0;
    this._toastTimer = 0;
    this._pendingPlay = false;
    this._navButtons = Object.create(null);
    this._broken = Object.create(null);
  }

  /** 构建界面并绑定事件。 */
  UI.prototype.build = function () {
    this._buildNav();
    this._bindToolbar();
    this._bindPlayer();
    this._bindKeys();
    this._bindStage();
    this._syncVolume();
    this._syncQuality();
  };

  /* ───────────────────────── 导航栏 ───────────────────────── */

  UI.prototype._buildNav = function () {
    var self = this;
    var list = $('nav-list');
    var fragment = document.createDocumentFragment();

    this.effects.forEach(function (def) {
      var li = document.createElement('li');
      var button = document.createElement('button');
      button.type = 'button';
      button.className = 'nav-item';
      button.dataset.id = def.id;
      button.title = def.name + (def.style ? ' · ' + def.style : '');

      var index = document.createElement('span');
      index.className = 'nav-index';
      index.textContent = pad2(def.index);

      var name = document.createElement('span');
      name.className = 'nav-name';
      name.textContent = def.name;

      var dots = document.createElement('span');
      dots.className = 'nav-dots';
      def.palette.slice(0, 4).forEach(function (hex) {
        var dot = document.createElement('i');
        dot.style.background = hex;
        dots.appendChild(dot);
      });

      button.appendChild(index);
      button.appendChild(name);
      button.appendChild(dots);
      button.addEventListener('click', function () {
        self.select(def.id);
        self._restartCycle();
      });

      li.appendChild(button);
      fragment.appendChild(li);
      self._navButtons[def.id] = button;
    });

    list.appendChild(fragment);
    $('effect-count').textContent = this.effects.length;
    $('info-total').textContent = this.effects.length;
  };

  /**
   * 切换效果（对外 API）。
   * @param {string} id 效果 id
   * @param {{immediate?: boolean}} [opts]
   */
  UI.prototype.select = function (id, opts) {
    return this.stage.setEffect(id, opts);
  };

  /** 相对当前效果偏移切换（-1 上一项，+1 下一项）。 */
  UI.prototype.step = function (delta) {
    var effects = this.effects;
    if (!effects.length) return;
    var index = 0;
    for (var i = 0; i < effects.length; i++) {
      if (effects[i].id === this.currentId) index = i;
    }
    var next = (index + delta + effects.length) % effects.length;
    this.select(effects[next].id);
    this._restartCycle();
  };

  /** 随机切换到另一个效果。 */
  UI.prototype.random = function () {
    var effects = this.effects;
    if (effects.length < 2) return;
    var candidates = effects.filter(
      function (def) {
        return def.id !== this.currentId;
      }.bind(this)
    );
    var pick = candidates[Math.floor(Math.random() * candidates.length)];
    this.select(pick.id);
    this._restartCycle();
  };

  UI.prototype._onEffect = function (def) {
    this.currentId = def.id;

    // 导航高亮
    for (var id in this._navButtons) {
      this._navButtons[id].classList.toggle('is-active', id === def.id);
    }
    var active = this._navButtons[def.id];
    if (active && active.scrollIntoView) {
      active.scrollIntoView({ block: 'nearest', inline: 'nearest' });
    }

    // 信息面板
    $('info-index').textContent = pad2(def.index);
    $('info-name').textContent = def.name;
    $('info-en').textContent = def.nameEn;
    $('info-style').textContent = def.style;
    $('info-desc').textContent = def.description;

    var swatches = $('info-swatches');
    swatches.textContent = '';
    def.palette.forEach(function (hex) {
      var item = document.createElement('div');
      item.className = 'swatch';
      var chip = document.createElement('i');
      chip.style.background = hex;
      var code = document.createElement('code');
      code.textContent = hex.toUpperCase();
      item.appendChild(chip);
      item.appendChild(code);
      swatches.appendChild(item);
    });

    this._fillList('info-reactivity', def.reactivity);
    this._fillList('info-tech', def.tech);

    // 地址栏同步，方便直接分享/收藏某个效果
    try {
      global.history.replaceState(null, '', '#effect=' + def.id);
    } catch (err) {
      /* file:// 下部分浏览器禁用 replaceState，忽略 */
    }
  };

  UI.prototype._fillList = function (id, items) {
    var list = $(id);
    list.textContent = '';
    (items || []).forEach(function (text) {
      var li = document.createElement('li');
      li.textContent = text;
      list.appendChild(li);
    });
  };

  /* ───────────────────────── 工具栏 ───────────────────────── */

  UI.prototype._bindToolbar = function () {
    var self = this;

    $('quality-select').addEventListener('change', function (e) {
      self.stage.setQualityMode(e.target.value);
      self._syncQuality();
    });

    $('btn-cycle').addEventListener('click', function () {
      self.toggleCycle();
    });

    $('btn-random').addEventListener('click', function () {
      self.random();
    });

    $('btn-fullscreen').addEventListener('click', function () {
      self.toggleFullscreen();
    });

    $('btn-hide').addEventListener('click', function () {
      self.setUiHidden(true);
    });

    $('btn-restore').addEventListener('click', function () {
      self.setUiHidden(false);
    });
  };

  /** 自动轮播开关。 */
  UI.prototype.toggleCycle = function (force) {
    var next = typeof force === 'boolean' ? force : !this._cycleTimer;
    if (this._cycleTimer) {
      global.clearInterval(this._cycleTimer);
      this._cycleTimer = 0;
    }
    if (next) {
      this._cycleTimer = global.setInterval(
        function () {
          self.step(1);
        },
        CYCLE_INTERVAL_MS
      );
    }
    var button = $('btn-cycle');
    button.classList.toggle('is-active', next);
    button.setAttribute('aria-pressed', next ? 'true' : 'false');
    return next;
  };

  UI.prototype._restartCycle = function () {
    if (this._cycleTimer) this.toggleCycle(true);
  };

  UI.prototype.toggleFullscreen = function () {
    var doc = document;
    if (doc.fullscreenElement || doc.webkitFullscreenElement) {
      (doc.exitFullscreen || doc.webkitExitFullscreen).call(doc);
    } else {
      var el = doc.documentElement;
      (el.requestFullscreen || el.webkitRequestFullscreen).call(el);
    }
  };

  UI.prototype.setUiHidden = function (hidden) {
    document.body.classList.toggle('ui-hidden', !!hidden);
  };

  UI.prototype._syncQuality = function () {
    var select = $('quality-select');
    var level = this.stage.getQuality();
    var autoOption = select.querySelector('option[value="auto"]');
    if (autoOption) {
      autoOption.textContent = '自动（当前：' + level.label + '）';
    }
  };

  /* ───────────────────────── 播放器 ───────────────────────── */

  UI.prototype._bindPlayer = function () {
    var self = this;
    var engine = this.engine;

    // 首次进入时的遮罩：点击任意位置即开始播放
    $('hint').addEventListener('click', function () {
      self.requestPlay();
    });

    $('btn-play').addEventListener('click', function () {
      self.requestPlay();
    });

    $('btn-prev').addEventListener('click', function () {
      engine.prevTrack(engine.playing);
    });

    $('btn-next').addEventListener('click', function () {
      engine.nextTrack(engine.playing);
    });

    $('track-select').addEventListener('change', function (e) {
      engine.selectTrack(parseInt(e.target.value, 10) || 0, engine.playing);
    });

    var seek = $('seek');
    seek.addEventListener('input', function () {
      setFill(seek);
      var duration = engine.duration;
      if (duration > 0) {
        engine.seek((parseFloat(seek.value) / 1000) * duration);
      }
      self._seekHoldUntil = self._clock + SEEK_HOLD_MS;
    });

    $('btn-loop').addEventListener('click', function () {
      var next = !engine.loop;
      engine.setLoop(next);
      var button = $('btn-loop');
      button.classList.toggle('is-active', next);
      button.setAttribute('aria-pressed', next ? 'true' : 'false');
    });

    $('btn-mute').addEventListener('click', function () {
      engine.toggleMute();
    });

    var volume = $('volume');
    volume.addEventListener('input', function () {
      var value = parseFloat(volume.value) / 100;
      if (engine.muted && value > 0) engine.setMuted(false);
      engine.setVolume(value);
    });

    engine.on('state', function (playing) {
      self._syncPlayState(playing);
    });

    engine.on('track', function (track) {
      self._syncTrack(track);
    });

    engine.on('volume', function () {
      self._syncVolume();
    });

    engine.on('ended', function () {
      engine.nextTrack(true);
    });

    engine.on('error', function (err) {
      self.toast('音频错误：' + (err && err.message ? err.message : err), true);
    });
  };

  /**
   * 请求播放：若音频尚未解码完成，先记下来，解码完自动播放。
   * （浏览器要求用户手势后才能出声，因此首次播放必须由点击/按键触发。）
   */
  UI.prototype.requestPlay = function () {
    var self = this;
    if (!this.engine.tracks.length) {
      this._pendingPlay = true;
      return;
    }
    return this.engine.toggle().then(function (playing) {
      if (playing) self._pendingPlay = false;
      return playing;
    });
  };

  /** 音频解码完成。 */
  UI.prototype.onTracksReady = function (tracks) {
    var select = $('track-select');
    select.textContent = '';
    tracks.forEach(function (track, index) {
      var option = document.createElement('option');
      option.value = String(index);
      option.textContent = track.title;
      select.appendChild(option);
    });
    select.disabled = !tracks.length;
    this._syncTrack(this.engine.currentTrack);
    if (this._pendingPlay && tracks.length) {
      this._pendingPlay = false;
      this.engine.play();
    }
  };

  UI.prototype._syncPlayState = function (playing) {
    var button = $('btn-play');
    var use = $('play-icon-use');
    use.setAttribute('href', playing ? '#i-pause' : '#i-play');
    button.setAttribute('aria-label', playing ? '暂停' : '播放');
    document.body.classList.toggle('is-playing', !!playing);
  };

  UI.prototype._syncTrack = function (track) {
    var select = $('track-select');
    if (track && select.options.length) {
      select.value = String(this.engine.trackIndex);
    }
    $('track-artist').textContent = track
      ? track.artist + ' · ' + formatTime(track.duration)
      : '未加载音频';
    $('time-total').textContent = formatTime(track ? track.duration : 0);
  };

  UI.prototype._syncVolume = function () {
    var volume = $('volume');
    var effective = this.engine.muted ? 0 : this.engine.volume;
    var percent = Math.round(effective * 100);
    volume.value = String(percent);
    setFill(volume);
    $('volume-value').textContent = String(percent);
    var muted = this.engine.muted || percent === 0;
    $('mute-icon-use').setAttribute('href', muted ? '#i-mute' : '#i-volume');
    var button = $('btn-mute');
    button.classList.toggle('is-active', this.engine.muted);
    button.setAttribute('aria-pressed', this.engine.muted ? 'true' : 'false');
  };

  UI.prototype._nudgeVolume = function (deltaPercent) {
    var next = Math.round(this.engine.volume * 100) + deltaPercent;
    if (this.engine.muted && deltaPercent > 0) this.engine.setMuted(false);
    this.engine.setVolume(U.clamp(next, 0, 100) / 100);
  };

  /* ───────────────────────── 快捷键 ───────────────────────── */

  UI.prototype._bindKeys = function () {
    var self = this;
    document.addEventListener('keydown', function (e) {
      if (e.ctrlKey || e.metaKey || e.altKey) return;

      var tag = e.target && e.target.tagName ? e.target.tagName : '';
      var key = e.key;
      var isArrow = key.indexOf('Arrow') === 0;

      // 表单控件自己的原生按键行为不拦截（方向键调滑块/下拉、空格回车触发按钮）
      if ((tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA') && (isArrow || key === ' ' || key === 'Enter')) {
        return;
      }
      if (tag === 'BUTTON' && (key === ' ' || key === 'Enter')) return;

      switch (key) {
        case ' ':
        case 'Spacebar':
          e.preventDefault();
          self.requestPlay();
          return;
        case 'ArrowLeft':
          e.preventDefault();
          self.step(-1);
          return;
        case 'ArrowRight':
          e.preventDefault();
          self.step(1);
          return;
        case 'ArrowUp':
          e.preventDefault();
          self._nudgeVolume(5);
          return;
        case 'ArrowDown':
          e.preventDefault();
          self._nudgeVolume(-5);
          return;
        default:
          break;
      }

      var lower = key.length === 1 ? key.toLowerCase() : key;
      if (lower === 'm') {
        self.engine.toggleMute();
      } else if (lower === 'l') {
        $('btn-loop').click();
      } else if (lower === 'f') {
        self.toggleFullscreen();
      } else if (lower === 'h') {
        self.setUiHidden(!document.body.classList.contains('ui-hidden'));
      } else if (lower === 'c') {
        self.toggleCycle();
      } else if (lower === 'r') {
        self.random();
      } else if (lower === 'n') {
        self.engine.nextTrack(self.engine.playing);
      } else if (lower === 'p') {
        self.engine.prevTrack(self.engine.playing);
      } else if (/^[0-9]$/.test(lower)) {
        // 1~9、0 → 第 1~10 项；加 Shift → 第 11~20 项
        var index = lower === '0' ? 9 : parseInt(lower, 10) - 1;
        if (e.shiftKey) index += 10;
        var def = self.effects[index];
        if (def) {
          self.select(def.id);
          self._restartCycle();
        }
      }
    });
  };

  /* ───────────────────────── 舞台事件与每帧刷新 ───────────────────────── */

  UI.prototype._bindStage = function () {
    var self = this;

    this.stage.on('effect', function (def) {
      self._onEffect(def);
    });

    this.stage.on('quality', function () {
      self._syncQuality();
    });

    this.stage.on('error', function (payload) {
      if (!payload || !payload.def) return;
      self._broken[payload.def.id] = true;
      var button = self._navButtons[payload.def.id];
      if (button) button.classList.add('is-broken');
      self.toast(
        '效果「' + payload.def.name + '」渲染异常：' +
          (payload.error && payload.error.message ? payload.error.message : payload.error),
        true
      );
    });

    this.stage.onFrame = function (dt) {
      self._tick(dt);
    };
  };

  UI.prototype._tick = function (dt) {
    this._clock += dt;
    this._drawMiniSpectrum();

    // 播放进度：10 Hz 足够
    this._playerClock += dt;
    if (this._playerClock >= 0.1) {
      this._playerClock = 0;
      this._updatePlayer();
    }

    // 性能统计：4 Hz
    this._statClock += dt;
    if (this._statClock >= 0.25) {
      this._statClock = 0;
      this._updateStats();
    }
  };

  UI.prototype._updatePlayer = function () {
    var engine = this.engine;
    var duration = engine.duration;
    var current = engine.currentTime;
    $('time-current').textContent = formatTime(current);
    if (duration > 0 && this._clock >= this._seekHoldUntil) {
      var seek = $('seek');
      seek.value = String(Math.round((current / duration) * 1000));
      setFill(seek);
    }
  };

  UI.prototype._updateStats = function () {
    var stats = this.stage.getStats();
    var fps = Math.round(stats.fps);
    $('fps-value').textContent = String(fps);
    $('fps-min').textContent = stats.fpsMin ? '(' + Math.round(stats.fpsMin) + ')' : '';
    var stat = $('stat-fps');
    stat.classList.toggle('is-good', stats.fps >= 55);
    stat.classList.toggle('is-warn', stats.fps >= 45 && stats.fps < 55);
    stat.classList.toggle('is-bad', stats.fps < 45);
    $('ms-value').textContent =
      stats.renderMsAvg.toFixed(1) + ' / ' + stats.renderMsMax.toFixed(1);
    this._syncQuality();
  };

  /** 播放器右侧的迷你频谱：直观展示「音频 → 视觉」的联动来源。 */
  UI.prototype._drawMiniSpectrum = function () {
    var canvas = $('mini-spectrum');
    if (!canvas) return;
    var dpr = Math.min(global.devicePixelRatio || 1, 2);
    var w = 128;
    var h = 36;
    if (canvas.width !== Math.round(w * dpr)) {
      canvas.width = Math.round(w * dpr);
      canvas.height = Math.round(h * dpr);
    }
    var ctx = canvas.getContext('2d');
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, w, h);

    var bands = this.analyzer.bandsSmooth;
    var bars = 32;
    var barW = w / bars;
    for (var i = 0; i < bars; i++) {
      var value = Math.max(bands[i * 2], bands[i * 2 + 1]);
      var barH = Math.max(1, value * (h - 4));
      ctx.fillStyle = U.mixHex('#3a9dcb', '#8b5cf6', i / (bars - 1), 0.92);
      ctx.fillRect(i * barW + 1, h - barH, barW - 2, barH);
    }
  };

  /* ───────────────────────── 轻提示 ───────────────────────── */

  UI.prototype.toast = function (message, isError) {
    var el = $('toast');
    if (!el) return;
    el.textContent = message;
    el.classList.toggle('is-error', !!isError);
    el.classList.add('is-visible');
    if (this._toastTimer) global.clearTimeout(this._toastTimer);
    this._toastTimer = global.setTimeout(function () {
      el.classList.remove('is-visible');
    }, isError ? 6000 : 2600);
  };

  MusicViz.UI = UI;
})(window);
