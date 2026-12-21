/**
 * 程序化无版权科技氛围 BGM 与 UI 微交互音效引擎（Web Audio API）
 *
 * 视觉听觉风格：参考 Windows 11 Bloom 发布片——温暖通透的玻璃感合成器 Pad、
 * 清澈水晶琶音、柔和低频脉动，以及与 60 秒七幕时间轴精准踩点的镜面 Whoosh / Pop / Shimmer 音效。
 * 支持实时播放、任意进度 Seek 重新同步、倍速适配与静音开关。
 */

const CHORD_PROGRESSION: number[][] = [
  // C 大调 / A 小调明亮科技感进行（频率 Hz）
  [174.61, 220.0, 261.63, 329.63, 392.0], // Fmaj9
  [196.0, 246.94, 293.66, 329.63, 440.0], // G6/9
  [164.81, 196.0, 246.94, 293.66, 392.0], // Em7
  [220.0, 261.63, 329.63, 392.0, 493.88], // Am9
  [146.83, 220.0, 261.63, 329.63, 349.23], // Dm9
  [196.0, 246.94, 329.63, 392.0, 440.0], // G13
  [130.81, 196.0, 246.94, 293.66, 329.63], // Cmaj9
  [130.81, 196.0, 261.63, 329.63, 392.0], // Cmaj (Finale)
];

interface CueEvent {
  time: number;
  kind: 'bloom' | 'whoosh' | 'pop' | 'shimmer' | 'tick' | 'chord-resolve' | 'impact';
}

/** 精确对齐 SopeekStage 全新七幕独立英雄镜头的音效踩点表（含开场 6 连快闪速切 + 3.42s 重低音爆破！） */
const CUE_EVENTS: CueEvent[] = [
  { time: 0.05, kind: 'whoosh' },    // 光刃破幕
  { time: 0.65, kind: 'tick' },      // 速切① 取色微距
  { time: 1.08, kind: 'tick' },      // 速切② 双环流光贴脸
  { time: 1.50, kind: 'pop' },       // 速切③ 瑞士排版极速反色
  { time: 1.92, kind: 'tick' },      // 速切④ 棱镜 MICA
  { time: 2.34, kind: 'pop' },       // 速切⑤ 音频频谱峰值
  { time: 2.74, kind: 'tick' },      // 速切⑥ 2.65× Rust 脉冲
  { time: 3.42, kind: 'impact' },    // 双透镜极限对撞 + 星芒爆破！
  { time: 3.46, kind: 'shimmer' },   // Logo 英雄亮相水晶光环
  { time: 7.4, kind: 'whoosh' },     // Act 02: 格式元素周期表入场
  { time: 8.6, kind: 'shimmer' },    // 100+ 周期表英雄铭牌弹入
  { time: 17.0, kind: 'whoosh' },    // Act 03: 真机架构 3D 组装
  { time: 20.1, kind: 'tick' },      // 切经典三栏
  { time: 22.8, kind: 'tick' },      // 切回 New 布局
  { time: 25.4, kind: 'whoosh' },    // Act 04: 独立特写蒙太奇
  { time: 26.2, kind: 'pop' },       // 飞卡 1 入储存池
  { time: 26.75, kind: 'pop' },      // 飞卡 2 入储存池
  { time: 27.3, kind: 'pop' },       // 飞卡 3 入储存池
  { time: 28.9, kind: 'whoosh' },    // 视听流体英雄舞台
  { time: 30.4, kind: 'shimmer' },   // libmpv → GPU 流体音频
  { time: 32.5, kind: 'whoosh' },    // 5 大预览器 3D 玻璃画廊
  { time: 33.4, kind: 'tick' },
  { time: 34.4, kind: 'tick' },
  { time: 36.8, kind: 'shimmer' },   // Act 05: 3D 柔体云母昼夜光浪！
  { time: 40.9, kind: 'pop' },       // 全局悬浮球拖入变胶囊
  { time: 42.3, kind: 'tick' },      // 悬浮球展开列表面板
  { time: 45.0, kind: 'whoosh' },    // Act 06: Rust 3D 芯片核心
  { time: 45.8, kind: 'tick' },      // 键帽 F6
  { time: 46.75, kind: 'tick' },     // 键帽 Ctrl+→
  { time: 47.7, kind: 'pop' },       // 键帽 Tab
  { time: 48.65, kind: 'tick' },     // 键帽 Space
  { time: 49.6, kind: 'tick' },      // 键帽 1·2·3
  { time: 50.55, kind: 'tick' },     // 键帽 Ctrl+\
  { time: 53.2, kind: 'whoosh' },    // Act 07: 双境终章
  { time: 55.4, kind: 'chord-resolve' },
];

export class PromoSoundEngine {
  private ctx: AudioContext | null = null;
  private masterGain: GainNode | null = null;
  private reverbNode: ConvolverNode | null = null;
  private muted = false;
  private lastBeatStep = -1;
  private lastChordStep = -1;
  private firedCues = new Set<number>();

  private ensureContext(): AudioContext | null {
    if (typeof window === 'undefined') return null;
    if (!this.ctx) {
      const Ctor = window.AudioContext || (window as unknown as { webkitAudioContext: typeof AudioContext }).webkitAudioContext;
      if (!Ctor) return null;
      this.ctx = new Ctor();
      this.masterGain = this.ctx.createGain();
      this.masterGain.gain.value = this.muted ? 0 : 0.42;

      // 合成温暖立体声大厅卷积混响（2.4s 尾音，赋予玻璃空间纵深感）
      const rate = this.ctx.sampleRate;
      const len = Math.floor(rate * 2.4);
      const impulse = this.ctx.createBuffer(2, len, rate);
      for (let ch = 0; ch < 2; ch++) {
        const data = impulse.getChannelData(ch);
        for (let i = 0; i < len; i++) {
          const decay = Math.pow(1 - i / len, 2.8);
          data[i] = (Math.random() * 2 - 1) * decay * 0.45;
        }
      }
      this.reverbNode = this.ctx.createConvolver();
      this.reverbNode.buffer = impulse;

      const wetGain = this.ctx.createGain();
      wetGain.gain.value = 0.34;
      this.reverbNode.connect(wetGain);
      wetGain.connect(this.masterGain);
      this.masterGain.connect(this.ctx.destination);
    }
    if (this.ctx.state === 'suspended') {
      void this.ctx.resume();
    }
    return this.ctx;
  }

  public setMuted(muted: boolean): void {
    this.muted = muted;
    if (this.masterGain && this.ctx) {
      this.masterGain.gain.setTargetAtTime(muted ? 0 : 0.42, this.ctx.currentTime, 0.05);
    }
  }

  public isMuted(): boolean {
    return this.muted;
  }

  public resetAt(time: number): void {
    this.lastBeatStep = Math.floor(time / 0.25);
    this.lastChordStep = Math.floor(time / 4.0) - 1;
    this.firedCues.clear();
    CUE_EVENTS.forEach((c, idx) => {
      if (c.time < time - 0.05) this.firedCues.add(idx);
    });
  }

  /** 每帧由播放器驱动调用（仅在 playing === true 且未静音时触发音符） */
  public tick(time: number, playing: boolean): void {
    if (!playing || this.muted) return;
    const ctx = this.ensureContext();
    if (!ctx || !this.masterGain || !this.reverbNode) return;

    // 1. 每 4 秒铺一层丝绸和弦 Pad
    const chordStep = Math.floor(time / 4.0);
    if (chordStep !== this.lastChordStep && time < 57.5) {
      this.lastChordStep = chordStep;
      const chord = CHORD_PROGRESSION[chordStep % CHORD_PROGRESSION.length];
      this.playPadChord(ctx, chord, time > 52 ? 5.2 : 4.3, time > 25 && time < 34 ? 0.14 : 0.11);
    }

    // 2. 120 BPM 十六分音符玻璃晶体琶音 + 轻柔律动（0.25s 一拍）
    const beatStep = Math.floor(time / 0.25);
    if (beatStep !== this.lastBeatStep && time >= 2.0 && time < 56.5) {
      this.lastBeatStep = beatStep;
      const chord = CHORD_PROGRESSION[Math.floor(time / 4.0) % CHORD_PROGRESSION.length];
      const noteFreq = chord[(beatStep * 2 + Math.floor(beatStep / 4)) % chord.length] * 2;
      if (beatStep % 2 === 0 || (time > 33.5 && time < 53.5)) {
        this.playCrystalPluck(ctx, noteFreq, time > 33.5 && time < 53.5 ? 0.07 : 0.048);
      }
      // 柔和电子心跳 Sub Kick（Act 02 – Act 06 推进期）
      if (time >= 7.5 && time < 53.5 && beatStep % 4 === 0) {
        this.playSoftPulse(ctx, chord[0] * 0.5, 0.12);
      }
    }

    // 3. 精准踩点微交互与转场音效
    CUE_EVENTS.forEach((cue, idx) => {
      if (!this.firedCues.has(idx) && time >= cue.time && time < cue.time + 0.2) {
        this.firedCues.add(idx);
        this.playCue(ctx, cue.kind);
      }
    });
  }

  private playPadChord(ctx: AudioContext, freqs: number[], duration: number, vol: number): void {
    const now = ctx.currentTime;
    const filter = ctx.createBiquadFilter();
    filter.type = 'lowpass';
    filter.frequency.setValueAtTime(980, now);
    filter.frequency.linearRampToValueAtTime(1650, now + duration * 0.45);
    filter.frequency.linearRampToValueAtTime(820, now + duration);

    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, now);
    g.gain.linearRampToValueAtTime(vol / freqs.length, now + 0.85);
    g.gain.setValueAtTime(vol / freqs.length, now + duration - 1.1);
    g.gain.exponentialRampToValueAtTime(0.0001, now + duration);

    filter.connect(g);
    g.connect(this.masterGain!);
    g.connect(this.reverbNode!);

    freqs.forEach((f, idx) => {
      const osc = ctx.createOscillator();
      osc.type = idx % 2 === 0 ? 'sine' : 'triangle';
      osc.frequency.setValueAtTime(f, now);
      osc.detune.setValueAtTime((idx - 2) * 4.5, now);
      osc.connect(filter);
      osc.start(now);
      osc.stop(now + duration + 0.05);
    });
  }

  private playCrystalPluck(ctx: AudioContext, freq: number, vol: number): void {
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(freq, now);

    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, now);
    g.gain.linearRampToValueAtTime(vol, now + 0.012);
    g.gain.exponentialRampToValueAtTime(0.0001, now + 0.42);

    osc.connect(g);
    g.connect(this.masterGain!);
    g.connect(this.reverbNode!);
    osc.start(now);
    osc.stop(now + 0.45);
  }

  private playSoftPulse(ctx: AudioContext, freq: number, vol: number): void {
    const now = ctx.currentTime;
    const osc = ctx.createOscillator();
    osc.type = 'sine';
    osc.frequency.setValueAtTime(Math.max(52, freq * 1.3), now);
    osc.frequency.exponentialRampToValueAtTime(44, now + 0.16);

    const g = ctx.createGain();
    g.gain.setValueAtTime(0.0001, now);
    g.gain.linearRampToValueAtTime(vol, now + 0.015);
    g.gain.exponentialRampToValueAtTime(0.0001, now + 0.28);

    osc.connect(g);
    g.connect(this.masterGain!);
    osc.start(now);
    osc.stop(now + 0.3);
  }

  private playCue(ctx: AudioContext, kind: CueEvent['kind']): void {
    const now = ctx.currentTime;

    if (kind === 'impact') {
      // 电影预告片级 Sub-Bass 冲击波 + 高频星芒爆破
      const sub = ctx.createOscillator();
      sub.type = 'sine';
      sub.frequency.setValueAtTime(145, now);
      sub.frequency.exponentialRampToValueAtTime(34, now + 0.55);
      const sg = ctx.createGain();
      sg.gain.setValueAtTime(0.001, now);
      sg.gain.linearRampToValueAtTime(0.42, now + 0.015);
      sg.gain.exponentialRampToValueAtTime(0.0001, now + 0.95);
      sub.connect(sg);
      sg.connect(this.masterGain!);
      sg.connect(this.reverbNode!);
      sub.start(now);
      sub.stop(now + 1.0);
      return;
    }

    if (kind === 'pop') {
      // 清脆玻璃入池气泡音
      const osc = ctx.createOscillator();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(520, now);
      osc.frequency.exponentialRampToValueAtTime(980, now + 0.08);
      const g = ctx.createGain();
      g.gain.setValueAtTime(0.001, now);
      g.gain.linearRampToValueAtTime(0.14, now + 0.01);
      g.gain.exponentialRampToValueAtTime(0.0001, now + 0.18);
      osc.connect(g);
      g.connect(this.masterGain!);
      g.connect(this.reverbNode!);
      osc.start(now);
      osc.stop(now + 0.2);
      return;
    }

    if (kind === 'tick') {
      // 高级极简微交互咔哒音
      const osc = ctx.createOscillator();
      osc.type = 'triangle';
      osc.frequency.setValueAtTime(1280, now);
      osc.frequency.exponentialRampToValueAtTime(640, now + 0.045);
      const g = ctx.createGain();
      g.gain.setValueAtTime(0.09, now);
      g.gain.exponentialRampToValueAtTime(0.0001, now + 0.06);
      osc.connect(g);
      g.connect(this.masterGain!);
      osc.start(now);
      osc.stop(now + 0.07);
      return;
    }

    if (kind === 'whoosh' || kind === 'bloom') {
      // 丝绸镜头扫风噪声（Bandpass 扫频）
      const dur = kind === 'bloom' ? 1.8 : 0.75;
      const buf = ctx.createBuffer(1, Math.floor(ctx.sampleRate * dur), ctx.sampleRate);
      const d = buf.getChannelData(0);
      for (let i = 0; i < d.length; i++) d[i] = Math.random() * 2 - 1;
      const src = ctx.createBufferSource();
      src.buffer = buf;

      const filter = ctx.createBiquadFilter();
      filter.type = 'bandpass';
      filter.Q.value = 2.6;
      filter.frequency.setValueAtTime(kind === 'bloom' ? 220 : 320, now);
      filter.frequency.exponentialRampToValueAtTime(kind === 'bloom' ? 1400 : 1850, now + dur * 0.55);
      filter.frequency.exponentialRampToValueAtTime(280, now + dur);

      const g = ctx.createGain();
      g.gain.setValueAtTime(0.0001, now);
      g.gain.linearRampToValueAtTime(0.11, now + dur * 0.4);
      g.gain.exponentialRampToValueAtTime(0.0001, now + dur);

      src.connect(filter);
      filter.connect(g);
      g.connect(this.masterGain!);
      g.connect(this.reverbNode!);
      src.start(now);
      return;
    }

    if (kind === 'shimmer' || kind === 'chord-resolve') {
      // 水晶折射光浪琶音 / 终章温暖收束大调和弦
      const notes =
        kind === 'shimmer'
          ? [523.25, 659.25, 783.99, 1046.5, 1318.5, 1567.98]
          : [261.63, 329.63, 392.0, 523.25, 659.25, 783.99];
      notes.forEach((f, idx) => {
        const osc = ctx.createOscillator();
        osc.type = 'sine';
        const start = now + idx * (kind === 'shimmer' ? 0.055 : 0.08);
        const tail = kind === 'shimmer' ? 1.4 : 3.2;
        osc.frequency.setValueAtTime(f, start);
        const g = ctx.createGain();
        g.gain.setValueAtTime(0.0001, start);
        g.gain.linearRampToValueAtTime(0.07, start + 0.04);
        g.gain.exponentialRampToValueAtTime(0.0001, start + tail);
        osc.connect(g);
        g.connect(this.masterGain!);
        g.connect(this.reverbNode!);
        osc.start(start);
        osc.stop(start + tail + 0.05);
      });
    }
  }
}
