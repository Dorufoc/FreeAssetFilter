/*!
 * MusicViz — 效果注册表
 * ---------------------------------------------------------------------------
 * 每个效果模块在加载时调用 MusicViz.registerEffect({...}) 完成注册。
 * 效果之间完全解耦：新增/删除一个效果只需要增删一个 js/effects/*.js 文件，
 * 并在 index.html 里增删对应的 <script> 标签。
 *
 * ── 效果定义（definition）字段 ────────────────────────────────────────────
 *   id          {string}   唯一标识（kebab-case），也用于 URL hash 与 API
 *   index       {number}   导航序号（1 起）
 *   name        {string}   中文名
 *   nameEn      {string}   英文名
 *   style       {string}   风格标签（一句话定位艺术流派）
 *   description {string}   风格说明（1~3 句）
 *   palette     {string[]} 色彩体系（十六进制色值，导航色卡与说明面板会展示）
 *   reactivity  {string[]} 音频联动说明（哪些音频特征驱动哪些视觉参数）
 *   tech        {string[]} 实现要点（可选）
 *   create      {function} 返回效果实例的工厂函数
 *
 * ── 效果实例（instance）方法 ──────────────────────────────────────────────
 *   init(env)                  可选。首次进入效果时调用一次（创建粒子/离屏缓冲）
 *   resize(env)                可选。画布尺寸或画质档位变化时调用（重建缓冲）
 *   render(ctx, env, audio, t, dt)  必需。每帧调用，绘制整幅画面
 *   dispose()                  可选。离开效果时调用（释放资源）
 *
 * ── render 参数 ──────────────────────────────────────────────────────────
 *   ctx    CanvasRenderingContext2D，已按 env.pixelRatio 缩放，坐标系单位 = CSS 像素
 *   env    { width, height, dpr, pixelRatio, density, quality, unit, createBuffer }
 *   audio  实时音频特征（见 js/core/analyzer.js 顶部注释）
 *   t      进入当前效果后的累计时间（秒）
 *   dt     本帧与上一帧的间隔（秒，已夹到 [0.001, 0.1]）
 */
(function (global) {
  'use strict';

  var MusicViz = global.MusicViz || (global.MusicViz = {});

  var _effects = [];
  var _byId = Object.create(null);

  /**
   * 注册一个效果。
   * @param {Object} def 效果定义
   * @returns {Object} 注册后的定义（已补全默认值）
   */
  MusicViz.registerEffect = function (def) {
    if (!def || typeof def !== 'object') {
      throw new Error('registerEffect: 需要传入效果定义对象');
    }
    if (!def.id || typeof def.id !== 'string') {
      throw new Error('registerEffect: 缺少字符串字段 id');
    }
    if (typeof def.create !== 'function') {
      throw new Error('registerEffect(' + def.id + '): 缺少工厂函数 create');
    }
    if (_byId[def.id]) {
      console.warn('[MusicViz] 效果 id 重复，已忽略：' + def.id);
      return _byId[def.id];
    }

    def.index = typeof def.index === 'number' ? def.index : _effects.length + 1;
    def.name = def.name || def.id;
    def.nameEn = def.nameEn || '';
    def.style = def.style || '';
    def.description = def.description || '';
    def.palette = def.palette || [];
    def.reactivity = def.reactivity || [];
    def.tech = def.tech || [];

    _effects.push(def);
    _byId[def.id] = def;
    _effects.sort(function (a, b) {
      return a.index - b.index;
    });
    return def;
  };

  /** 全部已注册效果（按 index 升序）。 */
  MusicViz.getEffects = function () {
    return _effects.slice();
  };

  /** 按 id 取效果定义；不存在返回 null。 */
  MusicViz.getEffect = function (id) {
    return _byId[id] || null;
  };

  /** 效果总数。 */
  MusicViz.effectCount = function () {
    return _effects.length;
  };
})(window);
