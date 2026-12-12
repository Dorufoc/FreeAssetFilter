/*!
 * MusicViz — 音频引擎（Web Audio）
 * ---------------------------------------------------------------------------
 * 职责：解码内置示例音频、播放/暂停、进度跳转、音量与静音、循环。
 *
 * 为什么音频用 base64 内嵌（js/audio-data.js）而不是 <audio src="x.mp3">：
 *   双击 index.html 走的是 file:// 协议，浏览器把每个本地文件视为独立来源，
 *   此时 fetch() 会被拦截，而 <audio> 接 MediaElementAudioSourceNode 会被判定为
 *   跨域而输出静音（AnalyserNode 拿不到任何数据）。把音频内嵌成 base64 后
 *   直接 decodeAudioData，file:// 与 http:// 下都能正常取到频谱。
 *
 * 播放链路：AudioBufferSourceNode → masterGain（音量）→ AnalyserNode → 输出
 */
(function (global) {
  'use strict';

  var MusicViz = global.MusicViz || (global.MusicViz = {});

  /** base64 字符串 → ArrayBuffer。 */
  function base64ToArrayBuffer(b64) {
    var binary = global.atob(b64);
    var length = binary.length;
    var bytes = new Uint8Array(length);
    for (var i = 0; i < length; i++) {
      bytes[i] = binary.charCodeAt(i);
    }
    return bytes.buffer;
  }

  /**
   * @constructor
   */
  function AudioEngine() {
    /** @type {AudioContext|null} */
    this.ctx = null;
    /** @type {GainNode|null} */
    this.masterGain = null;
    /** @type {AnalyserNode|null} */
    this.analyser = null;

    /** 已解码曲目：[{id, title, artist, mime, buffer, duration}] */
    this.tracks = [];
    this.trackIndex = -1;
    this.playing = false;
    this.loop = true;
    this.volume = 0.8;
    this.muted = false;

    this._source = null;
    this._offset = 0; // 暂停/跳转时记录的播放位置（秒）
    this._startCtxTime = 0; // 本次起播时的 ctx.currentTime
    this._listeners = Object.create(null);
  }

  /* ───────────────────────── 事件 ───────────────────────── */

  /** 订阅事件：'state'(playing) / 'track'(track) / 'volume' / 'ended' / 'error'(err) */
  AudioEngine.prototype.on = function (name, callback) {
    (this._listeners[name] || (this._listeners[name] = [])).push(callback);
    return this;
  };

  AudioEngine.prototype._emit = function (name, payload) {
    var list = this._listeners[name];
    if (!list) return;
    for (var i = 0; i < list.length; i++) {
      try {
        list[i](payload);
      } catch (err) {
        console.error('[MusicViz] 事件回调异常：' + name, err);
      }
    }
  };

  /* ───────────────────────── 初始化 ───────────────────────── */

  /** 懒创建 AudioContext 与节点链（首次调用时创建）。 */
  AudioEngine.prototype.ensureContext = function () {
    if (this.ctx) return this.ctx;
    var AudioCtx = global.AudioContext || global.webkitAudioContext;
    if (!AudioCtx) {
      throw new Error('当前浏览器不支持 Web Audio API');
    }
    var ctx = new AudioCtx({ latencyHint: 'interactive' });

    var analyser = ctx.createAnalyser();
    analyser.fftSize = 4096; // 与产品 MusicSpectrumService 的 FFT_SIZE 对齐
    analyser.smoothingTimeConstant = 0; // 时域/频域平滑统一交给 analyzer.js
    analyser.minDecibels = -100;
    analyser.maxDecibels = 0;

    var gain = ctx.createGain();
    gain.gain.value = this.muted ? 0 : this.volume;
    gain.connect(analyser);
    analyser.connect(ctx.destination);

    this.ctx = ctx;
    this.analyser = analyser;
    this.masterGain = gain;
    return ctx;
  };

  /**
   * 解码全部内置曲目。
   * @param {Array<{id:string,title:string,artist:string,mime:string,base64:string}>} defs
   * @returns {Promise<Array>} 解码后的曲目数组
   */
  AudioEngine.prototype.loadTracks = function (defs) {
    var self = this;
    this.ensureContext();
    return Promise.all(
      defs.map(function (def) {
        return self._decode(def);
      })
    ).then(function (tracks) {
      self.tracks = tracks;
      if (tracks.length) self.selectTrack(0, false);
      return tracks;
    });
  };

  AudioEngine.prototype._decode = function (def) {
    var ctx = this.ctx;
    var raw = base64ToArrayBuffer(def.base64);
    return new Promise(function (resolve, reject) {
      var done = false;
      function ok(buffer) {
        if (done) return;
        done = true;
        resolve({
          id: def.id,
          title: def.title,
          artist: def.artist || '',
          mime: def.mime || 'audio/mpeg',
          buffer: buffer,
          duration: buffer.duration
        });
      }
      function fail() {
        if (done) return;
        done = true;
        reject(new Error('音频解码失败：' + def.title));
      }
      // 旧版浏览器用回调，新版返回 Promise；两者都兼容
      var maybePromise = ctx.decodeAudioData(raw, ok, fail);
      if (maybePromise && typeof maybePromise.catch === 'function') {
        maybePromise.catch(fail);
      }
    });
  };

  /* ───────────────────────── 曲目 ───────────────────────── */

  /** 当前曲目（未加载时为 null）。 */
  Object.defineProperty(AudioEngine.prototype, 'currentTrack', {
    get: function () {
      return this.trackIndex >= 0 ? this.tracks[this.trackIndex] || null : null;
    }
  });

  /** 当前曲目时长（秒）。 */
  Object.defineProperty(AudioEngine.prototype, 'duration', {
    get: function () {
      var track = this.currentTrack;
      return track ? track.duration : 0;
    }
  });

  /** 当前播放位置（秒）。 */
  Object.defineProperty(AudioEngine.prototype, 'currentTime', {
    get: function () {
      if (!this.currentTrack) return 0;
      if (!this.playing || !this.ctx) return this._offset;
      var t = this._offset + (this.ctx.currentTime - this._startCtxTime);
      return t > this.duration ? this.duration : t;
    }
  });

  /**
   * 切换曲目。
   * @param {number} index 曲目下标
   * @param {boolean} [autoplay=false] 切换后是否立即播放
   */
  AudioEngine.prototype.selectTrack = function (index, autoplay) {
    if (!this.tracks.length) return;
    var next = ((index % this.tracks.length) + this.tracks.length) % this.tracks.length;
    this._stopSource();
    this.trackIndex = next;
    this._offset = 0;
    this._emit('track', this.currentTrack);
    if (autoplay) this.play();
  };

  AudioEngine.prototype.nextTrack = function (autoplay) {
    this.selectTrack(this.trackIndex + 1, autoplay);
  };

  AudioEngine.prototype.prevTrack = function (autoplay) {
    this.selectTrack(this.trackIndex - 1, autoplay);
  };

  /* ───────────────────────── 播放控制 ───────────────────────── */

  /** 开始播放（若浏览器拦截自动播放，会在用户手势后再次调用才生效）。 */
  AudioEngine.prototype.play = function () {
    var self = this;
    var track = this.currentTrack;
    if (!track) return Promise.resolve(false);
    var ctx = this.ensureContext();

    return ctx
      .resume()
      .then(function () {
        if (self._offset >= track.duration - 0.05) self._offset = 0;
        var source = ctx.createBufferSource();
        source.buffer = track.buffer;
        source.connect(self.masterGain);
        source.onended = function () {
          self._onEnded(source);
        };
        self._startCtxTime = ctx.currentTime;
        source.start(0, self._offset);
        self._source = source;
        self.playing = true;
        self._emit('state', true);
        return true;
      })
      .catch(function (err) {
        self._emit('error', err);
        return false;
      });
  };

  /** 暂停并记住当前位置。 */
  AudioEngine.prototype.pause = function () {
    if (!this.playing) return;
    this._offset = this.currentTime;
    this._stopSource();
    this.playing = false;
    this._emit('state', false);
  };

  /** 播放/暂停切换。 */
  AudioEngine.prototype.toggle = function () {
    if (this.playing) {
      this.pause();
      return Promise.resolve(false);
    }
    return this.play();
  };

  /**
   * 跳到指定位置（秒）。
   * @param {number} seconds 目标位置
   */
  AudioEngine.prototype.seek = function (seconds) {
    var duration = this.duration;
    if (!duration) return;
    var target = Math.max(0, Math.min(duration, seconds));
    if (this.playing) {
      this._stopSource();
      this._offset = target;
      this.playing = false;
      this.play();
    } else {
      this._offset = target;
      this._emit('state', false);
    }
  };

  /** 停止并释放当前 source 节点。 */
  AudioEngine.prototype._stopSource = function () {
    var source = this._source;
    this._source = null; // 先置空，避免 stop() 触发的 onended 被当成自然结束
    if (!source) return;
    source.onended = null;
    try {
      source.stop();
    } catch (err) {
      /* 尚未 start 的节点会抛错，忽略 */
    }
    try {
      source.disconnect();
    } catch (err2) {
      /* 忽略 */
    }
  };

  AudioEngine.prototype._onEnded = function (source) {
    if (source !== this._source) return; // 过期节点
    this._source = null;
    if (this.loop) {
      this._offset = 0;
      this.playing = false;
      this.play();
      return;
    }
    this._offset = 0;
    this.playing = false;
    this._emit('state', false);
    this._emit('ended');
  };

  /* ───────────────────────── 音量 ───────────────────────── */

  /** 设置音量（0~1）。 */
  AudioEngine.prototype.setVolume = function (value) {
    this.volume = Math.max(0, Math.min(1, value));
    this._applyGain();
    this._emit('volume', this.muted ? 0 : this.volume);
  };

  /** 设置静音。 */
  AudioEngine.prototype.setMuted = function (muted) {
    this.muted = !!muted;
    this._applyGain();
    this._emit('volume', this.muted ? 0 : this.volume);
  };

  AudioEngine.prototype.toggleMute = function () {
    this.setMuted(!this.muted);
  };

  /** 设置循环。 */
  AudioEngine.prototype.setLoop = function (loop) {
    this.loop = !!loop;
  };

  AudioEngine.prototype._applyGain = function () {
    if (!this.masterGain) return;
    var target = this.muted ? 0 : this.volume;
    // 用 15ms 时间常数过渡，避免拖动滑块时产生爆音
    this.masterGain.gain.setTargetAtTime(target, this.ctx.currentTime, 0.015);
  };

  MusicViz.AudioEngine = AudioEngine;
})(window);
