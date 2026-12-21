import React, { useEffect, useRef } from 'react';
import { SopeekTheme } from './tokens';
import { SvgIcon } from './SvgIcon';

interface FluidAudioCanvasProps {
  theme: SopeekTheme;
  /** 确定性局部时间（秒） */
  time: number;
  title?: string;
  artist?: string;
  /** 底部是否显示 1:1 复刻的 StyledPlayerBar */
  showPlayerBar?: boolean;
}

const VERT_SRC = `#version 300 es
in vec2 a_pos;
out vec2 v_uv;
void main() {
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

/**
 * 1:1 直接移植自原始项目 src/sopeek/resources/shaders/fluid.frag：
 * - PCG 整数哈希 + quintic 梯度噪声 + 双 octave fbm21
 * - 旋转域扭曲（domain warp）+ 对角基底渐变 base_gradient
 * - 4 团块软高斯 SDF (soft_blob) source-over 混合 + 9-tap 柔化采样
 * - 1.18× 饱和度提升 + 柔暗角 + 主题叠加层 + 屏幕抖动抗色带
 */
const FRAG_SRC = `#version 300 es
precision highp float;

in vec2 v_uv;
out vec4 fragColor;

uniform vec2 u_res;
uniform float u_time;
uniform vec2 u_noise_offset;
uniform vec4 u_overlay_color;
uniform vec3 u_palette[5];
uniform vec2 u_blob_centers[4];
uniform vec2 u_blob_radii_colors[4];

uint pcg_hash(uint v) {
  uint state = v * 747796405u + 2891336453u;
  uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
  return (word >> 22u) ^ word;
}

float hash21(ivec2 p) {
  uint h = pcg_hash(uint(p.x) ^ pcg_hash(uint(p.y)));
  return float(h & 0x00FFFFFFu) * (1.0 / 16777215.0);
}

vec2 grad21(ivec2 p) {
  vec2 h = vec2(hash21(p), hash21(p + ivec2(57, 113)));
  return h * 2.0 - 1.0;
}

float gnoise(vec2 p) {
  ivec2 i = ivec2(floor(p));
  vec2 f = fract(p);
  vec2 u = f * f * f * (f * (f * 6.0 - 15.0) + 10.0);
  float g00 = dot(grad21(i), f);
  float g10 = dot(grad21(i + ivec2(1, 0)), f - vec2(1.0, 0.0));
  float g01 = dot(grad21(i + ivec2(0, 1)), f - vec2(0.0, 1.0));
  float g11 = dot(grad21(i + ivec2(1, 1)), f - vec2(1.0, 1.0));
  float v = mix(mix(g00, g10, u.x), mix(g01, g11, u.x), u.y);
  return clamp(0.5 + 0.85 * v, 0.0, 1.0);
}

float fbm21(vec2 p) {
  return gnoise(p) * 0.68 + gnoise(p * 2.07 + vec2(19.7, 7.3)) * 0.32;
}

float soft_blob(vec2 uv, vec2 center, float radius) {
  float d = length(uv - center);
  float outer = radius * 1.9;
  float t = clamp(d / outer, 0.0, 1.0);
  float s = 1.0 - t * t * (3.0 - 2.0 * t);
  return s * s;
}

vec3 base_gradient(vec2 uv) {
  float t = clamp((uv.x + uv.y) * 0.5, 0.0, 1.0);
  if (t < 0.45) {
    return mix(u_palette[3], u_palette[0], t / 0.45);
  }
  return mix(u_palette[0], u_palette[1], (t - 0.45) / 0.55);
}

vec3 sample_scene(vec2 grad_uv, vec2 blob_uv) {
  float opacity[4];
  opacity[0] = 0.95; opacity[1] = 0.90; opacity[2] = 0.85; opacity[3] = 0.80;
  vec3 col = base_gradient(grad_uv);
  for (int i = 0; i < 4; ++i) {
    int idx = int(u_blob_radii_colors[i].y);
    vec3 blob_col = u_palette[idx];
    float field = soft_blob(blob_uv, u_blob_centers[i], u_blob_radii_colors[i].x);
    col = mix(col, blob_col, field * opacity[i]);
  }
  return col;
}

void main() {
  vec2 uv = v_uv;
  float t = u_time;
  float n1 = fbm21(uv * 3.0 + u_noise_offset + t * 0.12);
  float n2 = fbm21(uv * 4.5 - u_noise_offset * 0.7 - t * 0.08);
  float angle = (n1 - 0.5) * 0.9 + t * 0.05;
  mat2 rot = mat2(cos(angle), -sin(angle), sin(angle), cos(angle));
  vec2 centered = (uv - vec2(0.5)) * rot;
  uv = vec2(0.5) + centered + vec2(n1 - 0.5, n2 - 0.5) * 0.12;

  vec2 texel = 1.0 / max(u_res, vec2(1.0));
  vec3 sum = vec3(0.0);
  for (int x = -1; x <= 1; ++x) {
    for (int y = -1; y <= 1; ++y) {
      vec2 offset = vec2(float(x), float(y)) * texel * 2.5;
      sum += sample_scene(clamp(v_uv + offset, 0.0, 1.0), uv + offset);
    }
  }
  vec3 col = sum / 9.0;

  float luma = dot(col, vec3(0.299, 0.587, 0.114));
  col = clamp(mix(vec3(luma), col, 1.18), 0.0, 1.0);

  float vig = smoothstep(1.15, 0.30, length(v_uv - vec2(0.5)));
  col *= mix(0.86, 1.0, vig);

  col = mix(col, u_overlay_color.rgb, u_overlay_color.a);
  col += (hash21(ivec2(gl_FragCoord.xy)) - 0.5) * (1.5 / 255.0);
  fragColor = vec4(col, 1.0);
}
`;

/** 精确按 styled_fluid_background.py 的 HUE_SHIFTS=(-24,0,22,46,-48) 从强调色 #3A9DCB 派生的 5 色调色板 */
function hsvToRgb(hDeg: number, s: number, v: number): [number, number, number] {
  const h = ((hDeg % 360) + 360) % 360;
  const c = v * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = v - c;
  let r = 0, g = 0, b = 0;
  if (h < 60) [r, g, b] = [c, x, 0];
  else if (h < 120) [r, g, b] = [x, c, 0];
  else if (h < 180) [r, g, b] = [0, c, x];
  else if (h < 240) [r, g, b] = [0, x, c];
  else if (h < 300) [r, g, b] = [x, 0, c];
  else [r, g, b] = [c, 0, x];
  return [r + m, g + m, b + m];
}

const HUE_SHIFTS = [-24, 0, 22, 46, -48];
const SAT_MULS = [1.3, 1.38, 1.22, 1.15, 1.45];
const VAL_MULS = [0.78, 0.92, 1.0, 0.66, 0.58];
// 严格对齐 styled_fluid_background.py _FLUID_BLOBS 前 4 个 GPU 主团块参数
const BLOBS = [
  { bx: 0.16, by: 0.2, ox: 0.14, oy: 0.1, r: 0.46, ph: 0.0, sp: 0.105, ci: 0 },
  { bx: 0.84, by: 0.24, ox: 0.13, oy: 0.11, r: 0.4, ph: 1.1, sp: 0.09, ci: 1 },
  { bx: 0.3, by: 0.8, ox: 0.11, oy: 0.12, r: 0.42, ph: 2.2, sp: 0.075, ci: 2 },
  { bx: 0.78, by: 0.72, ox: 0.14, oy: 0.1, r: 0.36, ph: 3.0, sp: 0.1, ci: 3 },
];

/** 1:1 复刻 StyledPlayerBar（styled_player_bar.py:1654–1741 单行横向极简控制栏） */
export const StyledPlayerBarReplica: React.FC<{
  theme: SopeekTheme;
  progress: number;
  currentText: string;
  totalText: string;
}> = ({ theme, progress, currentText, totalText }) => {
  const pct = Math.max(0, Math.min(1, progress)) * 100;
  return (
    <div
      style={{
        height: 46,
        padding: '0 12px',
        borderRadius: 8,
        background: theme.isDark ? 'rgba(26, 26, 26, 0.90)' : 'rgba(245, 245, 245, 0.92)',
        border: `1px solid ${theme.cardBorder}`,
        boxShadow: '0 8px 24px rgba(0, 0, 0, 0.32)',
        display: 'flex',
        alignItems: 'center',
        gap: 10,
      }}
    >
      {/* Left: Play/Pause */}
      <div style={{ width: 28, height: 28, display: 'flex', alignItems: 'center', justifyContent: 'center' }}>
        <SvgIcon name="pause.svg" size={15} color={theme.text} opacity={0.9} />
      </div>

      {/* Current time */}
      <span
        style={{
          fontFamily: 'Consolas, "Courier New", monospace',
          fontSize: 12,
          color: theme.textSecondary,
          minWidth: 38,
          textAlign: 'right',
        }}
      >
        {currentText}
      </span>

      {/* StyledSlider (size="sm") */}
      <div
        style={{
          flex: 1,
          height: 4,
          borderRadius: 2,
          background: theme.trackFill,
          position: 'relative',
          display: 'flex',
          alignItems: 'center',
        }}
      >
        <div
          style={{
            width: `${pct.toFixed(2)}%`,
            height: '100%',
            borderRadius: 2,
            background: theme.accent,
          }}
        />
        <div
          style={{
            position: 'absolute',
            left: `${pct.toFixed(2)}%`,
            width: 11,
            height: 11,
            borderRadius: '50%',
            background: '#ffffff',
            border: `2px solid ${theme.accent}`,
            transform: 'translateX(-50%)',
            boxShadow: '0 1px 4px rgba(0,0,0,0.35)',
          }}
        />
      </div>

      {/* Total time */}
      <span
        style={{
          fontFamily: 'Consolas, "Courier New", monospace',
          fontSize: 12,
          color: theme.textSecondary,
          minWidth: 38,
        }}
      >
        {totalText}
      </span>

      {/* Right Group: speaker / speed / more / maxsize */}
      <div style={{ display: 'flex', alignItems: 'center', gap: 4, marginLeft: 4 }}>
        {['speaker.svg', 'speed.svg', 'more.svg', 'maxsize.svg'].map((ic) => (
          <div
            key={ic}
            style={{
              width: 28,
              height: 28,
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <SvgIcon name={ic} size={15} color={theme.text} opacity={0.86} />
          </div>
        ))}
      </div>
    </div>
  );
};

/**
 * 1:1 源码复刻 Sopeek 音频预览模式：
 * - 底层：完整移植自 src/sopeek/resources/shaders/fluid.frag 的 WebGL2 流体背景
 * - 中层：严格按 styled_music_info_panel.py 实现的无底框透明 StyledMusicInfoPanel（左正方形封面/音符占位 + 右粗体标题 & 艺术家）
 * - 底层控制栏：1:1 复刻 StyledPlayerBar
 */
export const FluidAudioCanvas: React.FC<FluidAudioCanvasProps> = ({
  theme,
  time,
  title = '碧天伴走 (Hi-Res)',
  artist = 'MyGO!!!!! · FLAC 96kHz / 24-bit',
  showPlayerBar = true,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const glRef = useRef<{
    gl: WebGL2RenderingContext;
    prog: WebGLProgram;
    uRes: WebGLUniformLocation | null;
    uTime: WebGLUniformLocation | null;
    uNoiseOffset: WebGLUniformLocation | null;
    uOverlay: WebGLUniformLocation | null;
    uPalette: WebGLUniformLocation | null;
    uCenters: WebGLUniformLocation | null;
    uRadii: WebGLUniformLocation | null;
  } | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const gl = canvas.getContext('webgl2', {
      antialias: false,
      alpha: false,
      preserveDrawingBuffer: true,
    });
    if (!gl) return;

    const compile = (type: number, src: string) => {
      const sh = gl.createShader(type)!;
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      return sh;
    };
    const vs = compile(gl.VERTEX_SHADER, VERT_SRC);
    const fs = compile(gl.FRAGMENT_SHADER, FRAG_SRC);
    const prog = gl.createProgram()!;
    gl.attachShader(prog, vs);
    gl.attachShader(prog, fs);
    gl.linkProgram(prog);
    gl.useProgram(prog);

    const buf = gl.createBuffer();
    gl.bindBuffer(gl.ARRAY_BUFFER, buf);
    gl.bufferData(
      gl.ARRAY_BUFFER,
      new Float32Array([-1, -1, 1, -1, -1, 1, -1, 1, 1, -1, 1, 1]),
      gl.STATIC_DRAW,
    );
    const loc = gl.getAttribLocation(prog, 'a_pos');
    gl.enableVertexAttribArray(loc);
    gl.vertexAttribPointer(loc, 2, gl.FLOAT, false, 0, 0);

    glRef.current = {
      gl,
      prog,
      uRes: gl.getUniformLocation(prog, 'u_res'),
      uTime: gl.getUniformLocation(prog, 'u_time'),
      uNoiseOffset: gl.getUniformLocation(prog, 'u_noise_offset'),
      uOverlay: gl.getUniformLocation(prog, 'u_overlay_color'),
      uPalette: gl.getUniformLocation(prog, 'u_palette'),
      uCenters: gl.getUniformLocation(prog, 'u_blob_centers'),
      uRadii: gl.getUniformLocation(prog, 'u_blob_radii_colors'),
    };

    return () => {
      gl.deleteProgram(prog);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      gl.deleteBuffer(buf);
      glRef.current = null;
    };
  }, []);

  useEffect(() => {
    const st = glRef.current;
    const canvas = canvasRef.current;
    if (!st || !canvas) return;

    const w = Math.max(2, Math.floor(canvas.clientWidth * 0.75));
    const h = Math.max(2, Math.floor(canvas.clientHeight * 0.75));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }

    const { gl, prog } = st;
    gl.viewport(0, 0, w, h);
    gl.useProgram(prog);

    // 精确复刻 styled_fluid_background.py 的噪声公转 + 色板呼吸 + 团块椭圆轨道
    const noiseAng = time * ((2 * Math.PI) / 16.0);
    const breath = Math.sin(time * 0.12 * Math.PI * 2);

    // #3A9DCB -> H≈199°, S≈0.71, V≈0.80
    const palFlat: number[] = [];
    for (let i = 0; i < 5; i++) {
      const hDeg = 199 + HUE_SHIFTS[i] + breath * 18.0;
      const sat = Math.min(1.0, 0.71 * SAT_MULS[i] + (breath * 10) / 255);
      const val = Math.min(1.0, 0.8 * VAL_MULS[i] + (breath * 7) / 255);
      const [r, g, b] = hsvToRgb(hDeg, sat, val);
      palFlat.push(r, g, b);
    }

    const centersFlat: number[] = [];
    const radiiFlat: number[] = [];
    for (const b of BLOBS) {
      const ang = b.ph + time * b.sp * Math.PI * 2;
      centersFlat.push(b.bx + Math.cos(ang) * b.ox, b.by + Math.sin(ang) * b.oy);
      radiiFlat.push(b.r, b.ci);
    }

    gl.uniform2f(st.uRes, w, h);
    gl.uniform1f(st.uTime, time * 1.35);
    gl.uniform2f(st.uNoiseOffset, Math.cos(noiseAng) * 0.85, Math.sin(noiseAng) * 0.85);
    if (theme.isDark) {
      gl.uniform4f(st.uOverlay, 0.06, 0.08, 0.1, 0.28);
    } else {
      gl.uniform4f(st.uOverlay, 0.96, 0.97, 0.99, 0.34);
    }
    gl.uniform3fv(st.uPalette, new Float32Array(palFlat));
    gl.uniform2fv(st.uCenters, new Float32Array(centersFlat));
    gl.uniform2fv(st.uRadii, new Float32Array(radiiFlat));

    gl.drawArrays(gl.TRIANGLES, 0, 6);
  }, [time, theme.isDark]);

  const progress = Math.min(0.95, 0.34 + time * 0.03);

  return (
    <div
      style={{
        position: 'relative',
        width: '100%',
        height: '100%',
        overflow: 'hidden',
        display: 'flex',
        flexDirection: 'column',
        justifyContent: 'space-between',
      }}
    >
      {/* 原始 fluid.frag WebGL2 流体背景层 */}
      <canvas
        ref={canvasRef}
        style={{
          position: 'absolute',
          inset: 0,
          width: '100%',
          height: '100%',
          display: 'block',
        }}
      />

      {/* 正中央无底框透明 StyledMusicInfoPanel（精准对齐 styled_music_info_panel.py 比例！） */}
      <div
        style={{
          flex: 1,
          position: 'relative',
          zIndex: 2,
          display: 'flex',
          alignItems: 'center',
          justifyContent: 'center',
          padding: 20,
        }}
      >
        <div
          style={{
            display: 'flex',
            alignItems: 'center',
            gap: 22,
            padding: '16px 24px',
            maxWidth: '86%',
          }}
        >
          {/* 正方形封面（采用真实转码视频封面图 + 圆角柔和投影，贴合真实带封面 FLAC 观感） */}
          <div
            style={{
              width: 136,
              height: 136,
              borderRadius: 12,
              overflow: 'hidden',
              position: 'relative',
              flexShrink: 0,
              boxShadow: '0 16px 40px rgba(0,0,0,0.42)',
              border: '1px solid rgba(255,255,255,0.18)',
              background: 'rgba(18, 30, 44, 0.55)',
              display: 'flex',
              alignItems: 'center',
              justifyContent: 'center',
            }}
          >
            <img
              src="/media/mygo_poster.jpg"
              alt="Album Cover"
              style={{ width: '100%', height: '100%', objectFit: 'cover' }}
            />
          </div>

          {/* 右侧标题 + 艺术家（完全透明无底框，严格对齐 styled_music_info_panel.py） */}
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8, minWidth: 210 }}>
            <div
              style={{
                fontSize: 24,
                fontWeight: 700,
                color: theme.text,
                textShadow: theme.isDark ? '0 2px 14px rgba(0,0,0,0.42)' : 'none',
                whiteSpace: 'nowrap',
              }}
            >
              {title}
            </div>
            <div
              style={{
                fontSize: 16,
                fontWeight: 400,
                color: theme.isDark ? 'rgba(255,255,255,0.78)' : 'rgba(26,26,26,0.68)',
                whiteSpace: 'nowrap',
              }}
            >
              {artist}
            </div>
          </div>
        </div>
      </div>

      {/* 底部 1:1 复刻 StyledPlayerBar */}
      {showPlayerBar && (
        <div style={{ position: 'relative', zIndex: 3, padding: '0 14px 12px' }}>
          <StyledPlayerBarReplica
            theme={theme}
            progress={progress}
            currentText={`01:${String(Math.floor(24 + time * 2) % 60).padStart(2, '0')}`}
            totalText="04:18"
          />
        </div>
      )}
    </div>
  );
};
