/*!
 * MusicViz — 实时音频分析
 * ---------------------------------------------------------------------------
 * 每帧调用 update(dt, playing)，把 AnalyserNode 的原始 FFT 结果整理成一组
 * 「效果可以直接用」的音频特征。所有效果通过 audio 参数读取这些字段。
 *
 * ── 频带口径（与产品 src/sopeek/services/music_spectrum_service.py 对齐）──
 *   64 个对数频带，40 Hz ~ 奈奎斯特频率；频带内对 FFT bin 取平均功率；
 *   再按 dB 归一化：norm = clamp((dB - (-80)) / 80, 0, 1)。
 *   因此 bands[i] = 0 表示该频带低于 -80 dB，= 1 表示接近满幅。
 *
 * ── audio 字段 ───────────────────────────────────────────────────────────
 *   bands        Float32Array(64)  本帧原始归一化频带 [0,1]
 *   bandsSmooth  Float32Array(64)  快起慢落平滑后的频带（画柱子/曲线首选）
 *   bandsPeak    Float32Array(64)  峰值保持（缓慢回落，可做「帽」）
 *   wave         Float32Array(256) 最近约 23 ms 的波形，[-1,1]
 *   bass         0~1  低频能量（40~125 Hz，频带 0~11）
 *   mid          0~1  中频能量（约 130~800 Hz，频带 12~35）
 *   treble       0~1  高频能量（约 880 Hz 以上，频带 36~63）
 *   level        0~1  整体响度（波形 RMS）
 *   peak         0~1  波形瞬时峰值
 *   energy       0~1  全部频带平均值
 *   beat         bool  仅在检测到节拍的那一帧为 true
 *   beatPulse    0~1  节拍脉冲：触发时为 1，随后约 180 ms 内衰减到 0
 *   beatCount    累计节拍数
 *   bpm          估算速度（0 表示尚未稳定）
 *   playing      bool  当前是否在播放
 *
 * ── audio 方法 ───────────────────────────────────────────────────────────
 *   bandAt(i)        取第 i 个平滑频带
 *   sampleBands(u)   u∈[0,1] 线性插值取频带（0 = 最低频，1 = 最高频）
 *   sampleWave(u)    u∈[0,1] 线性插值取波形
 */
(function (global) {
  'use strict';

  var MusicViz = global.MusicViz || (global.MusicViz = {});
  var U = MusicViz.util;

  var BAND_COUNT = 64;
  var MIN_FREQ_HZ = 40;
  var DB_FLOOR = -80;
  var WAVE_SIZE = 256;
  var WAVE_WINDOW = 1024; // 取最近 1024 个采样（约 23 ms @44.1kHz）做示波
  var BASS_END = 12; // 频带 [0, 12) 视为低频
  var MID_END = 36; // 频带 [12, 36) 视为中频

  /**
   * @constructor
   */
  function AudioAnalyzer() {
    this.bandCount = BAND_COUNT;
    this.dbFloor = DB_FLOOR;
    /** 灵敏度倍率（0.5~2），用于适配不同响度的音频。 */
    this.sensitivity = 1.0;

    this.bands = new Float32Array(BAND_COUNT);
    this.bandsSmooth = new Float32Array(BAND_COUNT);
    this.bandsPeak = new Float32Array(BAND_COUNT);
    this.wave = new Float32Array(WAVE_SIZE);

    this.bass = 0;
    this.mid = 0;
    this.treble = 0;
    this.level = 0;
    this.peak = 0;
    this.energy = 0;

    this.beat = false;
    this.beatPulse = 0;
    this.beatCount = 0;
    this.bpm = 0;
    this.playing = false;

    this._analyser = null;
    this._freqDb = null; // Float32Array，AnalyserNode 的 dB 频谱
    this._timeData = null; // Float32Array，时域采样
    this._bandStart = new Int32Array(BAND_COUNT);
    this._bandLen = new Int32Array(BAND_COUNT);
    this._bandBin = null; // 扁平化的 bin 下标
    this._bandWeight = null; // 扁平化的权重

    this._clock = 0;
    this._prevBass = 0;
    this._fluxAvg = 0;
    this._lastBeatAt = -10;
    this._intervals = [];
  }

  /**
   * 绑定 AnalyserNode 并预计算对数频带权重。
   * @param {AnalyserNode} analyser
   * @param {number} sampleRate AudioContext 采样率
   */
  AudioAnalyzer.prototype.attach = function (analyser, sampleRate) {
    this._analyser = analyser;
    this._freqDb = new Float32Array(analyser.frequencyBinCount);
    this._timeData = new Float32Array(analyser.fftSize);

    var binCount = analyser.frequencyBinCount;
    var binHz = sampleRate / analyser.fftSize;
    var nyquist = sampleRate / 2;
    var ratio = Math.pow(nyquist / MIN_FREQ_HZ, 1 / BAND_COUNT);

    var bins = [];
    var weights = [];
    for (var i = 0; i < BAND_COUNT; i++) {
      var f0 = MIN_FREQ_HZ * Math.pow(ratio, i);
      var f1 = MIN_FREQ_HZ * Math.pow(ratio, i + 1);
      var a = Math.max(0, f0 / binHz);
      var b = Math.min(binCount, f1 / binHz);
      if (b <= a) b = a + 1; // 极窄频带至少覆盖一个 bin
      var span = b - a;
      var start = bins.length;
      for (var k = Math.floor(a); k < Math.ceil(b); k++) {
        var overlap = Math.min(k + 1, b) - Math.max(k, a);
        if (overlap <= 0 || k >= binCount) continue;
        bins.push(k);
        weights.push(overlap / span); // 归一化 → 频带内「平均功率」
      }
      this._bandStart[i] = start;
      this._bandLen[i] = bins.length - start;
    }
    this._bandBin = Int32Array.from(bins);
    this._bandWeight = Float32Array.from(weights);
  };

  /**
   * 每帧更新。
   * @param {number} dt 帧间隔（秒）
   * @param {boolean} playing 是否正在播放
   */
  AudioAnalyzer.prototype.update = function (dt, playing) {
    this._clock += dt;
    this.playing = !!playing;
    this.beat = false;

    if (!this._analyser || !playing) {
      this._decay(dt);
      return;
    }

    this._analyser.getFloatFrequencyData(this._freqDb);
    this._analyser.getFloatTimeDomainData(this._timeData);

    var i;
    var j;
    var bands = this.bands;
    var smooth = this.bandsSmooth;
    var peaks = this.bandsPeak;
    var freqDb = this._freqDb;
    var bin = this._bandBin;
    var weight = this._bandWeight;
    var floor = this.dbFloor;
    var gain = this.sensitivity;

    /* 1) 对数频带：频带内平均功率 → dB → [0,1] */
    for (i = 0; i < BAND_COUNT; i++) {
      var start = this._bandStart[i];
      var end = start + this._bandLen[i];
      var power = 0;
      for (j = start; j < end; j++) {
        power += weight[j] * Math.pow(10, freqDb[bin[j]] / 10);
      }
      var db = 10 * Math.log(power + 1e-12) / Math.LN10;
      var norm = (db - floor) / -floor;
      norm = norm < 0 ? 0 : norm > 1 ? 1 : norm;
      bands[i] = norm * gain > 1 ? 1 : norm * gain;
    }

    /* 2) 快起慢落平滑 + 峰值保持 */
    var attack = 1 - Math.exp(-dt * 30);
    var release = 1 - Math.exp(-dt * 7);
    var peakFall = dt * 0.55;
    for (i = 0; i < BAND_COUNT; i++) {
      var s = smooth[i];
      var v = bands[i];
      s += (v - s) * (v > s ? attack : release);
      smooth[i] = s;
      var p = peaks[i];
      peaks[i] = v > p ? v : p > peakFall ? p - peakFall : 0;
    }

    /* 3) 低/中/高频能量 */
    var bass = 0;
    var mid = 0;
    var treble = 0;
    for (i = 0; i < BASS_END; i++) bass += smooth[i];
    for (i = BASS_END; i < MID_END; i++) mid += smooth[i];
    for (i = MID_END; i < BAND_COUNT; i++) treble += smooth[i];
    this.bass = bass / BASS_END;
    this.mid = mid / (MID_END - BASS_END);
    this.treble = treble / (BAND_COUNT - MID_END);

    var energy = 0;
    for (i = 0; i < BAND_COUNT; i++) energy += smooth[i];
    this.energy = energy / BAND_COUNT;

    /* 4) 波形与响度 */
    var time = this._timeData;
    var timeLen = time.length;
    var base = timeLen - WAVE_WINDOW;
    var stride = WAVE_WINDOW / WAVE_SIZE;
    var sumSq = 0;
    var peakAbs = 0;
    var wave = this.wave;
    for (i = 0; i < WAVE_SIZE; i++) {
      var sample = time[base + i * stride];
      wave[i] = sample;
      sumSq += sample * sample;
      var abs = sample < 0 ? -sample : sample;
      if (abs > peakAbs) peakAbs = abs;
    }
    var rms = Math.sqrt(sumSq / WAVE_SIZE);
    this.level = U.clamp01(rms * 2.4 * gain);
    this.peak = U.clamp01(peakAbs * gain);

    /* 5) 节拍检测：低频能量的正向突增（flux）超过滑动均值即判定为节拍 */
    var bassRaw = 0;
    for (i = 0; i < BASS_END; i++) bassRaw += bands[i];
    bassRaw /= BASS_END;
    var flux = bassRaw - this._prevBass;
    if (flux < 0) flux = 0;
    this._prevBass = bassRaw;
    this._fluxAvg += (flux - this._fluxAvg) * (1 - Math.exp(-dt * 2.6));

    var sinceBeat = this._clock - this._lastBeatAt;
    if (
      flux > this._fluxAvg * 1.5 + 0.012 &&
      bassRaw > 0.16 &&
      sinceBeat > 0.17
    ) {
      this.beat = true;
      this.beatPulse = 1;
      this.beatCount++;
      if (sinceBeat < 2) {
        this._intervals.push(sinceBeat);
        if (this._intervals.length > 10) this._intervals.shift();
        this.bpm = this._estimateBpm();
      }
      this._lastBeatAt = this._clock;
    }
    this.beatPulse *= Math.exp(-dt * 5.5);
    if (this.beatPulse < 0.001) this.beatPulse = 0;
  };

  /** 用最近若干次节拍间隔的中位数估算 BPM（抗抖动）。 */
  AudioAnalyzer.prototype._estimateBpm = function () {
    var list = this._intervals;
    if (list.length < 4) return 0;
    var sorted = list.slice().sort(function (a, b) {
      return a - b;
    });
    var median = sorted[sorted.length >> 1];
    if (median <= 0) return 0;
    var bpm = 60 / median;
    while (bpm < 70) bpm *= 2;
    while (bpm > 180) bpm /= 2;
    return Math.round(bpm);
  };

  /** 暂停/无音频时让所有特征平滑衰减到 0，画面不会突然跳变。 */
  AudioAnalyzer.prototype._decay = function (dt) {
    var decay = Math.exp(-dt * 6);
    var i;
    for (i = 0; i < BAND_COUNT; i++) {
      this.bands[i] *= decay;
      this.bandsSmooth[i] *= decay;
      this.bandsPeak[i] *= decay;
    }
    for (i = 0; i < WAVE_SIZE; i++) this.wave[i] *= decay;
    this.bass *= decay;
    this.mid *= decay;
    this.treble *= decay;
    this.level *= decay;
    this.peak *= decay;
    this.energy *= decay;
    this.beatPulse *= decay;
    if (this.beatPulse < 0.001) this.beatPulse = 0;
    this._prevBass *= decay;
    this._fluxAvg *= decay;
  };

  /** 立即清零（切换曲目时用）。 */
  AudioAnalyzer.prototype.reset = function () {
    this.bands.fill(0);
    this.bandsSmooth.fill(0);
    this.bandsPeak.fill(0);
    this.wave.fill(0);
    this.bass = this.mid = this.treble = 0;
    this.level = this.peak = this.energy = 0;
    this.beat = false;
    this.beatPulse = 0;
    this._prevBass = 0;
    this._fluxAvg = 0;
    this._intervals.length = 0;
    this.bpm = 0;
  };

  /* ───────────────────────── 取样辅助 ───────────────────────── */

  /** 第 i 个平滑频带（越界自动夹取）。 */
  AudioAnalyzer.prototype.bandAt = function (i) {
    return this.bandsSmooth[i < 0 ? 0 : i >= BAND_COUNT ? BAND_COUNT - 1 : i];
  };

  /** u∈[0,1] 线性插值取平滑频带（0 = 最低频，1 = 最高频）。 */
  AudioAnalyzer.prototype.sampleBands = function (u) {
    var x = U.clamp01(u) * (BAND_COUNT - 1);
    var i = Math.floor(x);
    var f = x - i;
    var a = this.bandsSmooth[i];
    var b = i + 1 < BAND_COUNT ? this.bandsSmooth[i + 1] : a;
    return a + (b - a) * f;
  };

  /** u∈[0,1] 线性插值取波形。 */
  AudioAnalyzer.prototype.sampleWave = function (u) {
    var x = U.clamp01(u) * (WAVE_SIZE - 1);
    var i = Math.floor(x);
    var f = x - i;
    var a = this.wave[i];
    var b = i + 1 < WAVE_SIZE ? this.wave[i + 1] : a;
    return a + (b - a) * f;
  };

  MusicViz.AudioAnalyzer = AudioAnalyzer;
  MusicViz.AUDIO_BAND_COUNT = BAND_COUNT;
})(window);
