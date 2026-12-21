import React, { useEffect, useRef } from 'react';

interface BloomBackdropProps {
  /** 全局确定性时间（秒） */
  time: number;
  /** 0 = 深邃夜蓝 Bloom，1 = 纯净明亮 Win11 冰蓝 Bloom */
  lightFactor: number;
  /** 动态能量（0.5 - 2.0，影响光带流动速度与高光强度） */
  energy?: number;
  /** 对角线主题切换光浪进度（-0.3 .. 1.4） */
  sweepProgress?: number;
  /** 3D 视差偏移 [-1, 1] */
  parallaxX?: number;
  parallaxY?: number;
}

const VERTEX_SHADER = `#version 300 es
in vec2 a_pos;
out vec2 v_uv;
void main() {
  v_uv = a_pos * 0.5 + 0.5;
  gl_Position = vec4(a_pos, 0.0, 1.0);
}
`;

/**
 * Windows 11 Bloom 风格玻璃丝绸光影着色器
 * - 多层 Domain-Warped 丝绸折面模拟 Win11 标志性折叠玻璃花瓣光影
 * - 青蓝 (#3A9DCB) / 靛蓝 / 冰青 / 柔紫棱镜色散
 * - 严格内置 Sopeek minimalist_background.py 同源 IGN 抗色带抖动
 */
const FRAGMENT_SHADER = `#version 300 es
precision highp float;

in vec2 v_uv;
out vec4 outColor;

uniform vec2 u_res;
uniform float u_time;
uniform float u_light;
uniform float u_energy;
uniform float u_sweep;
uniform vec2 u_parallax;

float hash21(vec2 p) {
  p = fract(p * vec2(123.34, 456.21));
  p += dot(p, p + 45.32);
  return fract(p.x * p.y);
}

float noise(vec2 p) {
  vec2 i = floor(p);
  vec2 f = fract(p);
  f = f * f * (3.0 - 2.0 * f);
  float a = hash21(i);
  float b = hash21(i + vec2(1.0, 0.0));
  float c = hash21(i + vec2(0.0, 1.0));
  float d = hash21(i + vec2(1.0, 1.0));
  return mix(mix(a, b, f.x), mix(c, d, f.x), f.y);
}

float fbm(vec2 p) {
  float v = 0.0;
  float a = 0.5;
  mat2 rot = mat2(0.80, -0.60, 0.60, 0.80);
  for (int i = 0; i < 4; i++) {
    v += a * noise(p);
    p = rot * p * 2.02 + vec2(1.7, 9.2);
    a *= 0.5;
  }
  return v;
}

// Sopeek minimalist_background.py 同源 Interleaved Gradient Noise 抗色带
float ign(vec2 px) {
  return fract(52.9829189 * fract(dot(px, vec2(0.06711056, 0.00583715))));
}

void main() {
  vec2 uv = v_uv;
  float aspect = u_res.x / max(1.0, u_res.y);
  vec2 p = (uv - 0.5) * vec2(aspect, 1.0);
  p += u_parallax * 0.08;

  float t = u_time * 0.22 * (0.7 + 0.35 * u_energy);

  // Domain-warped 丝绸折叠场（模拟 Win11 Bloom 柔和花瓣层叠）
  vec2 q = vec2(
    fbm(p * 1.45 + vec2(t * 0.6, -t * 0.35)),
    fbm(p * 1.45 + vec2(-t * 0.45 + 3.2, t * 0.5 + 1.8))
  );
  vec2 r = vec2(
    fbm(p * 2.1 + 1.9 * q + vec2(1.7, 9.2) + t * 0.25),
    fbm(p * 2.1 + 1.9 * q + vec2(8.3, 2.8) - t * 0.22)
  );
  float field = fbm(p * 1.65 + 2.15 * r);

  // 三个优雅的玻璃折面波峰（Ribbon Ridges）
  float wave1 = exp(-pow((p.y + 0.12 * sin(p.x * 2.4 + t * 1.8) + (q.x - 0.5) * 0.55) * 2.6, 2.0));
  float wave2 = exp(-pow((p.y - 0.18 + 0.16 * cos(p.x * 1.9 - t * 1.4) + (r.y - 0.5) * 0.6) * 2.1, 2.0));
  float radialBloom = exp(-dot(p - vec2(0.06 * sin(t), 0.04 * cos(t * 1.3)), p - vec2(0.06 * sin(t), 0.04 * cos(t * 1.3))) * 1.35);

  // 菲涅尔锐利玻璃脊线高光
  float ridge = pow(clamp(1.0 - abs(field - 0.54) * 4.2, 0.0, 1.0), 3.0);
  float specular = pow(clamp(wave1 * 0.7 + wave2 * 0.55 + ridge * 0.45, 0.0, 1.0), 2.4);

  // ── 暗色主题色板（深邃靛蓝 + Sopeek 青蓝 #3A9DCB + 冰白高光）──
  vec3 darkBase = vec3(0.022, 0.038, 0.056);
  vec3 darkDeep = vec3(0.045, 0.115, 0.175);
  vec3 darkCyan = vec3(0.227, 0.616, 0.796); // #3A9DCB
  vec3 darkTeal = vec3(0.180, 0.780, 0.760);
  vec3 darkViolet = vec3(0.260, 0.340, 0.740);

  vec3 darkCol = mix(darkBase, darkDeep, smoothstep(0.18, 0.78, field));
  darkCol += darkViolet * wave2 * 0.28 * (0.65 + 0.35 * q.y);
  darkCol += darkCyan * wave1 * 0.42 * (0.7 + 0.5 * radialBloom);
  darkCol += darkTeal * ridge * 0.34 * radialBloom;
  darkCol += vec3(0.75, 0.94, 1.0) * specular * 0.22 * u_energy;

  // 柔和暗角（电影摄影感）
  float vig = smoothstep(1.38, 0.22, length(p * vec2(0.82, 1.05)));
  darkCol *= (0.58 + 0.46 * vig);

  // ── 浅色主题色板（Win11 纯净冰蓝玻璃晨光）──
  vec3 lightBase = vec3(0.925, 0.955, 0.980);
  vec3 lightSilk = vec3(0.785, 0.895, 0.968);
  vec3 lightCyan = vec3(0.420, 0.760, 0.910);
  vec3 lightMint = vec3(0.620, 0.890, 0.870);
  vec3 lightLavender = vec3(0.760, 0.820, 0.975);

  vec3 lightCol = mix(lightBase, lightSilk, smoothstep(0.2, 0.85, field));
  lightCol = mix(lightCol, lightLavender, wave2 * 0.38);
  lightCol = mix(lightCol, lightCyan, wave1 * 0.36 * (0.55 + 0.45 * radialBloom));
  lightCol = mix(lightCol, lightMint, ridge * 0.28 * radialBloom);
  lightCol += vec3(1.0) * specular * 0.34;
  lightCol *= (0.94 + 0.08 * vig);

  // 对角线玻璃光浪（精准驱动 Act 04 昼夜切换！）
  float diag = (uv.x * 0.74 + (1.0 - uv.y) * 0.56);
  float sweepBand = exp(-pow((diag - u_sweep) * 14.0, 2.0));
  float sweepMask = smoothstep(u_sweep + 0.08, u_sweep - 0.08, diag);
  // 若 u_sweep 处于有效区间 (0..1.25)，用对角线遮罩呈现光浪切昼夜；否则用全局 u_light
  float effectiveLight = (u_sweep > -0.15 && u_sweep < 1.35)
    ? mix(u_light, sweepMask, 0.92)
    : u_light;

  vec3 col = mix(darkCol, lightCol, clamp(effectiveLight, 0.0, 1.0));

  // 光浪前沿棱镜高光（青白 + 微微冰紫折射）
  if (u_sweep > -0.15 && u_sweep < 1.35) {
    float edgeStrength = smoothstep(-0.15, 0.05, u_sweep) * smoothstep(1.35, 1.12, u_sweep);
    vec3 prism = mix(vec3(0.42, 0.88, 1.0), vec3(1.0, 0.99, 1.0), sweepBand);
    col += prism * sweepBand * 0.72 * edgeStrength;
  }

  // 轻微胶片微光与 IGN 抗色带抖动（±0.7 / 255）
  float dither = (ign(gl_FragCoord.xy) - 0.5) * (1.4 / 255.0);
  col = clamp(col + dither, 0.0, 1.0);

  outColor = vec4(col, 1.0);
}
`;

export const BloomBackdrop: React.FC<BloomBackdropProps> = ({
  time,
  lightFactor,
  energy = 1.0,
  sweepProgress = -1.0,
  parallaxX = 0,
  parallaxY = 0,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const glStateRef = useRef<{
    gl: WebGL2RenderingContext;
    prog: WebGLProgram;
    uRes: WebGLUniformLocation | null;
    uTime: WebGLUniformLocation | null;
    uLight: WebGLUniformLocation | null;
    uEnergy: WebGLUniformLocation | null;
    uSweep: WebGLUniformLocation | null;
    uParallax: WebGLUniformLocation | null;
  } | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    const gl = canvas.getContext('webgl2', {
      antialias: false,
      alpha: false,
      depth: false,
      preserveDrawingBuffer: true,
      powerPreference: 'high-performance',
    });
    if (!gl) return;

    const compile = (type: number, src: string) => {
      const sh = gl.createShader(type)!;
      gl.shaderSource(sh, src);
      gl.compileShader(sh);
      if (!gl.getShaderParameter(sh, gl.COMPILE_STATUS)) {
        console.error('Shader compile error:', gl.getShaderInfoLog(sh));
      }
      return sh;
    };

    const vs = compile(gl.VERTEX_SHADER, VERTEX_SHADER);
    const fs = compile(gl.FRAGMENT_SHADER, FRAGMENT_SHADER);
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

    glStateRef.current = {
      gl,
      prog,
      uRes: gl.getUniformLocation(prog, 'u_res'),
      uTime: gl.getUniformLocation(prog, 'u_time'),
      uLight: gl.getUniformLocation(prog, 'u_light'),
      uEnergy: gl.getUniformLocation(prog, 'u_energy'),
      uSweep: gl.getUniformLocation(prog, 'u_sweep'),
      uParallax: gl.getUniformLocation(prog, 'u_parallax'),
    };

    return () => {
      gl.deleteProgram(prog);
      gl.deleteShader(vs);
      gl.deleteShader(fs);
      gl.deleteBuffer(buf);
      glStateRef.current = null;
    };
  }, []);

  useEffect(() => {
    const state = glStateRef.current;
    const canvas = canvasRef.current;
    if (!state || !canvas) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    const w = Math.max(2, Math.floor(canvas.clientWidth * dpr));
    const h = Math.max(2, Math.floor(canvas.clientHeight * dpr));
    if (canvas.width !== w || canvas.height !== h) {
      canvas.width = w;
      canvas.height = h;
    }

    const { gl, prog, uRes, uTime, uLight, uEnergy, uSweep, uParallax } = state;
    gl.viewport(0, 0, w, h);
    gl.useProgram(prog);
    gl.uniform2f(uRes, w, h);
    gl.uniform1f(uTime, time);
    gl.uniform1f(uLight, lightFactor);
    gl.uniform1f(uEnergy, energy);
    gl.uniform1f(uSweep, sweepProgress);
    gl.uniform2f(uParallax, parallaxX, parallaxY);
    gl.drawArrays(gl.TRIANGLES, 0, 6);
  }, [time, lightFactor, energy, sweepProgress, parallaxX, parallaxY]);

  return (
    <canvas
      ref={canvasRef}
      style={{
        position: 'absolute',
        inset: 0,
        width: '100%',
        height: '100%',
        display: 'block',
        pointerEvents: 'none',
      }}
    />
  );
};
