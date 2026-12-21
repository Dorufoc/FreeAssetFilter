/**
 * 电影级非线性动效数学引擎（确定性纯函数）
 * 所有动画完全由时间 t（秒）确定性推导，无随机漂移，适配实时预览与逐帧离线渲染。
 */

export const clamp = (v: number, min = 0, max = 1): number =>
  v < min ? min : v > max ? max : v;

export const lerp = (a: number, b: number, t: number): number => a + (b - a) * t;

export const invLerp = (a: number, b: number, v: number): number =>
  a === b ? 0 : clamp((v - a) / (b - a), 0, 1);

export const remap = (
  v: number,
  inMin: number,
  inMax: number,
  outMin: number,
  outMax: number,
  ease: (x: number) => number = (x) => x,
): number => lerp(outMin, outMax, ease(invLerp(inMin, inMax, v)));

/** Fluent / Apple 电影级极速冲刺缓出 */
export const easeOutExpo = (x: number): number => {
  const t = clamp(x);
  return t >= 1 ? 1 : 1 - Math.pow(2, -10 * t);
};

export const easeInExpo = (x: number): number => {
  const t = clamp(x);
  return t <= 0 ? 0 : Math.pow(2, 10 * t - 10);
};

export const easeInOutExpo = (x: number): number => {
  const t = clamp(x);
  if (t <= 0) return 0;
  if (t >= 1) return 1;
  return t < 0.5 ? Math.pow(2, 20 * t - 10) / 2 : (2 - Math.pow(2, -20 * t + 10)) / 2;
};

export const easeOutQuint = (x: number): number => {
  const t = clamp(x);
  return 1 - Math.pow(1 - t, 5);
};

export const easeInOutQuint = (x: number): number => {
  const t = clamp(x);
  return t < 0.5 ? 16 * t * t * t * t * t : 1 - Math.pow(-2 * t + 2, 5) / 2;
};

export const easeOutCubic = (x: number): number => {
  const t = clamp(x);
  return 1 - Math.pow(1 - t, 3);
};

export const easeInOutCubic = (x: number): number => {
  const t = clamp(x);
  return t < 0.5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
};

export const easeOutQuart = (x: number): number => {
  const t = clamp(x);
  return 1 - Math.pow(1 - t, 4);
};

export const easeInOutQuart = (x: number): number => {
  const t = clamp(x);
  return t < 0.5 ? 8 * t * t * t * t : 1 - Math.pow(-2 * t + 2, 4) / 2;
};

export const easeOutBack = (x: number, overshoot = 1.35): number => {
  const t = clamp(x);
  const c3 = overshoot + 1;
  return 1 + c3 * Math.pow(t - 1, 3) + overshoot * Math.pow(t - 1, 2);
};

export const easeInOutSine = (x: number): number =>
  -(Math.cos(Math.PI * clamp(x)) - 1) / 2;

/**
 * 真实阻尼谐振弹簧（解析解，确定性无状态）
 * @param elapsedSeconds 距触发起经过的秒数
 * @param stiffness 刚度 k（默认 170）
 * @param damping 阻尼 c（默认 22，略欠阻尼带来高级弹性）
 * @param mass 质量 m（默认 1）
 */
export const spring = (
  elapsedSeconds: number,
  stiffness = 170,
  damping = 22,
  mass = 1,
): number => {
  if (elapsedSeconds <= 0) return 0;
  const w0 = Math.sqrt(stiffness / mass);
  const zeta = damping / (2 * Math.sqrt(stiffness * mass));
  const t = elapsedSeconds;
  if (zeta < 1) {
    const wd = w0 * Math.sqrt(1 - zeta * zeta);
    const env = Math.exp(-zeta * w0 * t);
    const val = 1 - env * (Math.cos(wd * t) + (zeta * w0 / wd) * Math.sin(wd * t));
    return Math.abs(1 - val) < 0.0005 && t > 1.2 ? 1 : val;
  } else {
    const env = Math.exp(-w0 * t);
    const val = 1 - env * (1 + w0 * t);
    return val > 0.9995 ? 1 : val;
  }
};

/** 电影级带平滑渐入渐出的场景包络（inStart..inEnd 渐入，outStart..outEnd 渐出） */
export const envelope = (
  t: number,
  inStart: number,
  inEnd: number,
  outStart: number,
  outEnd: number,
): number => {
  if (t <= inStart || t >= outEnd) return 0;
  if (t < inEnd) return easeOutCubic(invLerp(inStart, inEnd, t));
  if (t > outStart) return 1 - easeInOutCubic(invLerp(outStart, outEnd, t));
  return 1;
};

/** 二次贝塞尔曲线 2D/3D 点插值（卡片飞行轨迹） */
export const quadBezier = (p0: number, p1: number, p2: number, t: number): number => {
  const u = 1 - t;
  return u * u * p0 + 2 * u * t * p1 + t * t * p2;
};

/** 呼吸正弦波（带相位） */
export const breathe = (t: number, freqHz = 0.35, phase = 0): number =>
  0.5 + 0.5 * Math.sin(t * Math.PI * 2 * freqHz + phase);

/**
 * C¹ 连续平滑关键帧曲线采样器（彻底消除跨幕分段阶跃跳变）
 * @param t 当前时间（秒）
 * @param keyframes 按时间升序排列的 [time, value] 节点数组
 */
export const sampleSmoothCurve = (
  t: number,
  keyframes: ReadonlyArray<readonly [number, number]>,
): number => {
  if (keyframes.length === 0) return 0;
  if (t <= keyframes[0][0]) return keyframes[0][1];
  const last = keyframes[keyframes.length - 1];
  if (t >= last[0]) return last[1];
  for (let i = 0; i < keyframes.length - 1; i++) {
    const [t0, v0] = keyframes[i];
    const [t1, v1] = keyframes[i + 1];
    if (t >= t0 && t <= t1) {
      const u = clamp((t - t0) / Math.max(0.0001, t1 - t0));
      return lerp(v0, v1, easeInOutSine(u));
    }
  }
  return last[1];
};

/** RGB 颜色解析与混合 */
export const mixHex = (hexA: string, hexB: string, t: number): string => {
  const k = clamp(t);
  const pa = parseInt(hexA.slice(1), 16);
  const pb = parseInt(hexB.slice(1), 16);
  const r = Math.round(lerp((pa >> 16) & 255, (pb >> 16) & 255, k));
  const g = Math.round(lerp((pa >> 8) & 255, (pb >> 8) & 255, k));
  const b = Math.round(lerp(pa & 255, pb & 255, k));
  return `rgb(${r}, ${g}, ${b})`;
};

export const mixRgba = (
  a: [number, number, number, number],
  b: [number, number, number, number],
  t: number,
): string => {
  const k = clamp(t);
  return `rgba(${Math.round(lerp(a[0], b[0], k))}, ${Math.round(
    lerp(a[1], b[1], k),
  )}, ${Math.round(lerp(a[2], b[2], k))}, ${lerp(a[3], b[3], k).toFixed(3)})`;
};
