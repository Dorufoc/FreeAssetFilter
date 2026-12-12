/*!
 * MusicViz — 启动装配
 * ---------------------------------------------------------------------------
 * 启动顺序：
 *   1. 创建音频引擎 / 分析器 / 舞台 / 界面；
 *   2. 立即启动渲染循环并切到初始效果 —— 页面打开就有画面（待机呼吸状态）；
 *   3. 异步解码内置音频，解码完成后播放器可用；
 *   4. 浏览器要求「用户手势后才能出声」，因此首次播放由点击/按键触发
 *      （地址栏加 ?autoplay=1 可尝试自动播放，仅在浏览器允许时生效）。
 *
 * 对外 API：window.MusicViz.app
 *   setEffect(id) / play() / pause() / toggle() / nextTrack() / prevTrack()
 *   setVolume(0~1) / stats() / effects()
 */
(function (global) {
  'use strict';

  var MusicViz = global.MusicViz;

  /** 从地址栏 hash 读取初始效果：#effect=<id> */
  function readHashEffect() {
    var match = /(?:^|[#&])effect=([\w-]+)/.exec(global.location.hash || '');
    return match ? match[1] : null;
  }

  /** 从查询串读取参数。 */
  function readQuery(name) {
    try {
      return new global.URLSearchParams(global.location.search).get(name);
    } catch (err) {
      return null;
    }
  }

  function boot() {
    var engine = new MusicViz.AudioEngine();
    var analyzer = new MusicViz.AudioAnalyzer();
    var stage = new MusicViz.Stage(
      document.getElementById('stage'),
      document.getElementById('stage-fade'),
      engine,
      analyzer
    );
    var ui = new MusicViz.UI({ engine: engine, analyzer: analyzer, stage: stage });

    /** 对外 API（控制台、自动化测试、二次开发都用它）。 */
    MusicViz.app = {
      engine: engine,
      analyzer: analyzer,
      stage: stage,
      ui: ui,
      setEffect: function (id, opts) {
        return ui.select(id, opts);
      },
      play: function () {
        return engine.play();
      },
      pause: function () {
        engine.pause();
      },
      toggle: function () {
        return engine.toggle();
      },
      nextTrack: function () {
        engine.nextTrack(engine.playing);
      },
      prevTrack: function () {
        engine.prevTrack(engine.playing);
      },
      setVolume: function (value) {
        engine.setVolume(value);
      },
      stats: function () {
        return stage.getStats();
      },
      effects: function () {
        return MusicViz.getEffects();
      }
    };

    ui.build();

    // 1) 先出画面
    stage.start();
    var effects = MusicViz.getEffects();
    if (!effects.length) {
      ui.toast('未注册任何效果模块，请检查 js/effects/ 下的脚本是否被加载', true);
    } else {
      var initial = readHashEffect();
      if (!initial || !MusicViz.getEffect(initial)) initial = effects[0].id;
      stage.setEffect(initial, { immediate: true });
    }

    // 2) 解码内置音频
    var tracks = MusicViz.AUDIO_TRACKS || [];
    if (!tracks.length) {
      ui.toast('未找到内置音频（js/audio-data.js），效果将以待机状态运行', true);
      ui.onTracksReady([]);
      return;
    }

    try {
      engine.ensureContext();
      analyzer.attach(engine.analyser, engine.ctx.sampleRate);
    } catch (err) {
      console.error('[MusicViz] Web Audio 初始化失败', err);
      ui.toast('Web Audio 初始化失败：' + err.message, true);
      ui.onTracksReady([]);
      return;
    }

    engine
      .loadTracks(tracks)
      .then(function (loaded) {
        ui.onTracksReady(loaded);
        if (readQuery('autoplay') === '1') engine.play();
      })
      .catch(function (err) {
        console.error('[MusicViz] 音频加载失败', err);
        ui.toast(err && err.message ? err.message : '音频加载失败', true);
        ui.onTracksReady([]);
      });
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})(window);
