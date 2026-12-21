import React, { useEffect, useRef } from 'react';
import * as THREE from 'three';

interface MicaRibbon3DBackdropProps {
  /** 全局确定性时间（秒） */
  time: number;
  /** 0 = 深邃午夜蓝半透明磨砂雕塑，1 = 参考图同款冰蓝白半透明磨砂柔体面片 */
  lightFactor: number;
  /** 动态能量 */
  energy?: number;
  /** 对角线昼夜光浪扫过进度（-1 为关闭，0..1.3 为扫过区间） */
  sweepProgress?: number;
  /** 3D 摄像机姿态微调 */
  cameraAngleX?: number;
  cameraAngleY?: number;
  cameraZoom?: number;
  /** 光圈虚化强度（默认 1.0，微距/定格镜头可提升至 1.35） */
  dofStrength?: number;
  /** 瞬时撞击光学色差（0..1，用于 3.42s 星芒爆破等高能拍点） */
  chromaPulse?: number;
}

interface SweptRibbonSpec {
  id: string;
  kind: 'pleat' | 'twist-wave' | 'fg-bokeh';
  segU: number;
  segV: number;
  thickness: number;
  width: number;
  opacity: number;
  phase: number;
  lightHex: string;
  darkHex: string;
  lightSssHex: string;
  darkSssHex: string;
  points: Array<[number, number, number]>;
  twistStart: number;
  twistEnd: number;
  twistPeak: number;
  twistPeakCenter: number;
  pitchBase: number;
}

interface SweptRibbonRuntime {
  spec: SweptRibbonSpec;
  mesh: THREE.Mesh;
  geo: THREE.BoxGeometry;
  param: Float32Array;
  mat: THREE.MeshPhysicalMaterial;
  sssStrength: { value: number };
  sssColor: { value: THREE.Color };
  lightColor: THREE.Color;
  darkColor: THREE.Color;
  lightSss: THREE.Color;
  darkSss: THREE.Color;
  ctrlPts: THREE.Vector3[];
  curve: THREE.CatmullRomCurve3;
  spineX: Float32Array;
  spineY: Float32Array;
  spineZ: Float32Array;
  dirX: Float32Array;
  dirY: Float32Array;
  dirZ: Float32Array;
  nX: Float32Array;
  nY: Float32Array;
  nZ: Float32Array;
}

/** 丝绒条形灯柔光摄影棚 HDRI 环境反射图（严格遵循 garden-skills/glass-material.md：纯自发光条形灯箱） */
function createVelvetStudioEnvMap(renderer: THREE.WebGLRenderer): THREE.Texture {
  const pmrem = new THREE.PMREMGenerator(renderer);
  pmrem.compileEquirectangularShader();

  const envScene = new THREE.Scene();
  envScene.background = new THREE.Color('#5a80a6');

  const addBox = (
    w: number,
    h: number,
    pos: [number, number, number],
    rot: [number, number, number],
    hex: string,
    mult: number,
  ) => {
    const m = new THREE.Mesh(
      new THREE.PlaneGeometry(w, h),
      new THREE.MeshBasicMaterial({
        color: new THREE.Color(hex).multiplyScalar(mult),
        side: THREE.DoubleSide,
      }),
    );
    m.position.set(...pos);
    m.rotation.set(...rot);
    envScene.add(m);
    return m;
  };

  const panels = [
    addBox(44, 44, [3, 16, 4], [Math.PI / 2, 0, 0], '#ffffff', 2.0),
    addBox(28, 30, [18, 6, 3], [0, -Math.PI / 2, 0], '#e0f4ff', 2.2),
    addBox(28, 28, [-18, 4, 6], [0, Math.PI / 2, 0], '#96bcdb', 1.25),
    addBox(34, 24, [0, 2, 18], [0, Math.PI, 0], '#cae0f2', 1.05),
    addBox(44, 44, [0, -16, 0], [-Math.PI / 2, 0, 0], '#16304d', 0.8),
  ];

  const rt = pmrem.fromScene(envScene, 0.06);
  pmrem.dispose();
  panels.forEach((p) => {
    p.geometry.dispose();
    (p.material as THREE.Material).dispose();
  });
  return rt.texture;
}

/** 细腻磨砂玻璃/硅胶微颗粒凹凸纹 */
function createFrostedMicroBump(): THREE.DataTexture {
  const size = 256;
  const data = new Uint8Array(size * size * 4);
  for (let y = 0; y < size; y++) {
    for (let x = 0; x < size; x++) {
      const h = Math.sin(x * 12.9898 + y * 78.233) * 43758.5453;
      const micro = (h - Math.floor(h) - 0.5) * 26;
      const v = Math.max(0, Math.min(255, Math.round(128 + micro)));
      const i = (y * size + x) * 4;
      data[i] = v;
      data[i + 1] = v;
      data[i + 2] = v;
      data[i + 3] = 255;
    }
  }
  const tex = new THREE.DataTexture(data, size, size, THREE.RGBAFormat);
  tex.wrapS = THREE.RepeatWrapping;
  tex.wrapT = THREE.RepeatWrapping;
  tex.repeat.set(16, 10);
  tex.needsUpdate = true;
  return tex;
}

/** 半透明磨砂次表面透光材质 */
function createFrostedTranslucentMat(
  baseColor: THREE.Color,
  opacity: number,
  bumpTex: THREE.DataTexture,
  sssStrength: { value: number },
  sssColor: { value: THREE.Color },
): THREE.MeshPhysicalMaterial {
  const mat = new THREE.MeshPhysicalMaterial({
    color: baseColor.clone(),
    roughness: 0.52,
    metalness: 0.0,
    clearcoat: 0.06,
    clearcoatRoughness: 0.7,
    sheen: 0.9,
    sheenRoughness: 0.5,
    sheenColor: new THREE.Color('#ebf7ff'),
    bumpMap: bumpTex,
    bumpScale: 0.0045,
    envMapIntensity: 0.84,
    transparent: true,
    opacity,
    depthWrite: true,
  });

  mat.onBeforeCompile = (shader) => {
    shader.uniforms.uSssStrength = sssStrength;
    shader.uniforms.uSssColor = sssColor;
    shader.fragmentShader =
      `
      uniform float uSssStrength;
      uniform vec3 uSssColor;
      ` + shader.fragmentShader;

    shader.fragmentShader = shader.fragmentShader.replace(
      '#include <dithering_fragment>',
      `
      vec3 vDir = normalize(vViewPosition);
      vec3 lTop = normalize(vec3(0.45, 0.78, 0.42));
      vec3 lBack = normalize(vec3(0.82, 0.35, -0.45));

      float wrapSub = pow(clamp((dot(normal, lTop) + 0.62) / 1.62, 0.0, 1.0), 1.7);
      float backlit = pow(clamp(dot(vDir, -lBack) * 0.5 + 0.5, 0.0, 1.0), 2.3);
      float rim = pow(1.0 - clamp(abs(dot(normal, vDir)), 0.0, 1.0), 2.35);

      gl_FragColor.rgb += uSssColor * (wrapSub * 0.19 + backlit * 0.15 + rim * 0.36) * uSssStrength;
      #include <dithering_fragment>
      `,
    );
  };
  mat.customProgramCacheKey = () => 'sopeek-lofted-dof-v5';
  return mat;
}

/**
 * 电影级物理光学后期着色器（Pass 2）：
 * 1. 从真实 DepthTexture 还原线性三维相机距离 linearZ；
 * 2. 物理光圈景深虚化（16 点黄金角 Vogel Spiral 圆形光圈散景 + 高光柔化权重，近景贴脸虚化 / 中景锐利 / 远景渐虚）；
 * 3. 指数大气雾气透视（Atmospheric Depth Fog）+ 右上角柔和体积空气散射薄雾（Volumetric Aerial Haze）；
 * 4. 可控瞬时光学色差（Chromatic Aberration）+ 优雅光学暗角 + IGN 抗色带。
 */
const OPTICAL_POST_VERTEX = /* glsl */ `
  varying vec2 vUv;
  void main() {
    vUv = uv;
    gl_Position = vec4(position.xy, 0.0, 1.0);
  }
`;

const OPTICAL_POST_FRAGMENT = /* glsl */ `
  #include <packing>

  uniform sampler2D tDiffuse;
  uniform sampler2D tDepth;
  uniform vec2 uResolution;
  uniform float uCameraNear;
  uniform float uCameraFar;
  uniform float uFocusDist;
  uniform float uApertureRange;
  uniform float uMaxBlurPx;
  uniform float uDofStrength;
  uniform float uLight;
  uniform float uChroma;
  uniform vec3 uFogDark;
  uniform vec3 uFogLight;

  varying vec2 vUv;

  float getLinearDepth(vec2 uv) {
    float fragCoordZ = texture2D(tDepth, clamp(uv, 0.001, 0.999)).x;
    float viewZ = perspectiveDepthToViewZ(fragCoordZ, uCameraNear, uCameraFar);
    return -viewZ;
  }

  float ign(vec2 px) {
    return fract(52.9829189 * fract(dot(px, vec2(0.06711056, 0.00583715))));
  }

  void main() {
    float centerZ = getLinearDepth(vUv);

    // 计算物理弥散圆（Circle of Confusion）：
    // 近景（< focusDist）柔和拉大虚化，远景（> focusDist）优雅渐进失焦
    float signedDiff = centerZ - uFocusDist;
    float nearBoost = signedDiff < 0.0 ? 1.55 : 1.0;
    float coc = clamp((abs(signedDiff) * nearBoost - 0.55) / max(0.5, uApertureRange), 0.0, 1.0);
    coc = smoothstep(0.0, 1.0, coc) * uDofStrength;

    vec2 texel = 1.0 / max(uResolution, vec2(1.0));
    float blurRadius = coc * uMaxBlurPx;

    // 16 点黄金角 Vogel 圆盘光圈卷积（天然圆形 Bokeh，无十字星伪影！）
    vec3 accum = vec3(0.0);
    float weightSum = 0.0;
    float angleOffset = ign(gl_FragCoord.xy) * 6.2831853;
    const float GOLDEN_ANGLE = 2.39996323;

    if (blurRadius < 0.35) {
      accum = texture2D(tDiffuse, vUv).rgb;
      weightSum = 1.0;
    } else {
      for (int i = 0; i < 16; i++) {
        float fi = float(i);
        float r = sqrt((fi + 0.5) / 16.0);
        float theta = fi * GOLDEN_ANGLE + angleOffset;
        vec2 offset = vec2(cos(theta), sin(theta)) * r * blurRadius * texel;
        vec2 sampleUv = clamp(vUv + offset, 0.002, 0.998);
        vec3 sCol = texture2D(tDiffuse, sampleUv).rgb;
        float sZ = getLinearDepth(sampleUv);
        // 深度防漏色权重：前景虚焦可以柔化覆盖背景，背景不反向污染清晰前景
        float depthWeight = (sZ <= centerZ + 1.4) ? 1.0 : 0.38;
        // 亮部散景光斑微权重（模拟真实 f/2.0 光圈高光圆润光晕）
        float luma = dot(sCol, vec3(0.299, 0.587, 0.114));
        float bokehWeight = depthWeight * (1.0 + luma * 0.45 * coc);
        accum += sCol * bokehWeight;
        weightSum += bokehWeight;
      }
    }

    vec3 col = accum / max(0.0001, weightSum);

    // 可选瞬时电影光学色差（仅在撞击拍点 2~4 帧激活，遵循 garden-skills 规范）
    if (uChroma > 0.005) {
      vec2 dir = (vUv - 0.5) * uChroma * 0.018;
      float rCh = texture2D(tDiffuse, clamp(vUv + dir, 0.001, 0.999)).r;
      float bCh = texture2D(tDiffuse, clamp(vUv - dir, 0.001, 0.999)).b;
      col.r = mix(col.r, rCh, 0.72);
      col.b = mix(col.b, bCh, 0.72);
    }

    // ── 大气雾气透视（Atmospheric Depth Fog）──
    // 让远景 Z > 12 的斜切折叶自然褪入温柔的冰蓝/夜蓝空气透视，大幅拉升空间纵深！
    float fogDist = max(0.0, centerZ - 9.2);
    float fogFactor = clamp(1.0 - exp(-pow(fogDist * 0.145, 1.45)), 0.0, 0.78);
    vec3 fogCol = mix(uFogDark, uFogLight, uLight);
    // 顶部与右上角柔光大气散射（Aerial Perspective Glow）
    float aerial = smoothstep(0.0, 1.15, vUv.x * 0.65 + vUv.y * 0.55);
    vec3 aerialTint = mix(vec3(0.11, 0.28, 0.44), vec3(0.90, 0.96, 1.0), uLight);
    col = mix(col, mix(fogCol, aerialTint, aerial * 0.42), fogFactor);

    // 极柔和的体积斜射空气薄雾光束（右上角透入）
    float rayMask = exp(-pow((vUv.x * 0.62 + vUv.y * 0.78 - 1.08) * 2.2, 2.0));
    col += mix(vec3(0.09, 0.24, 0.36), vec3(0.22, 0.32, 0.40), uLight) * rayMask * (0.14 + 0.16 * fogFactor);

    // 摄影镜头自然渐晕（极克制的四周柔暗角）
    vec2 vigP = (vUv - 0.5) * vec2(1.25, 1.0);
    float vig = smoothstep(1.18, 0.28, length(vigP));
    col *= mix(0.84 + 0.16 * vig, 0.92 + 0.08 * vig, uLight);

    // IGN 抗色带微抖动
    col += (ign(gl_FragCoord.xy) - 0.5) * (1.2 / 255.0);

    gl_FragColor = vec4(clamp(col, 0.0, 1.0), 1.0);
  }
`;

/**
 * 13 片 3D 样条放样扭转雕塑（拉大 4 级 Z 轴渲染纵深：z = -9.2 远景雾隐 → z = 0..2 清晰焦点 → z = +4.6 近景光圈虚化！）
 */
const RIBBON_SPECS: SweptRibbonSpec[] = [
  // ── L0 远景雾气透视层：7 道深度梯度递减的斜向 C 形弯折半透明磨砂立板 ──
  {
    id: 'pleat-1',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 5.2,
    opacity: 0.94,
    phase: 0.0,
    lightHex: '#bed4e6',
    darkHex: '#183d63',
    lightSssHex: '#e6f5ff',
    darkSssHex: '#3a9dcb',
    points: [
      [-12.5, -2.5, -5.0],
      [-9.0, 0.8, -4.4],
      [-5.8, 4.0, -4.1],
      [-2.8, 7.6, -4.6],
    ],
    twistStart: -0.35,
    twistEnd: 0.25,
    twistPeak: 0.15,
    twistPeakCenter: 0.5,
    pitchBase: 0.55,
  },
  {
    id: 'pleat-2',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 5.4,
    opacity: 0.93,
    phase: 0.7,
    lightHex: '#94b2ce',
    darkHex: '#123052',
    lightSssHex: '#d8eefc',
    darkSssHex: '#348db8',
    points: [
      [-10.6, -3.2, -5.8],
      [-6.9, 0.4, -5.2],
      [-3.5, 3.8, -4.9],
      [-0.2, 7.8, -5.5],
    ],
    twistStart: -0.32,
    twistEnd: 0.28,
    twistPeak: 0.16,
    twistPeakCenter: 0.5,
    pitchBase: 0.52,
  },
  {
    id: 'pleat-3',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 5.6,
    opacity: 0.92,
    phase: 1.4,
    lightHex: '#7699bd',
    darkHex: '#0f2845',
    lightSssHex: '#cce6fa',
    darkSssHex: '#2f82ab',
    points: [
      [-8.4, -3.6, -6.7],
      [-4.4, 0.1, -6.0],
      [-0.7, 3.7, -5.7],
      [2.8, 7.9, -6.3],
    ],
    twistStart: -0.3,
    twistEnd: 0.3,
    twistPeak: 0.18,
    twistPeakCenter: 0.52,
    pitchBase: 0.48,
  },
  {
    id: 'pleat-4',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 5.8,
    opacity: 0.92,
    phase: 2.1,
    lightHex: '#6f94ba',
    darkHex: '#123054',
    lightSssHex: '#d4ecfc',
    darkSssHex: '#3590bf',
    points: [
      [-6.0, -3.8, -7.6],
      [-1.8, 0.0, -6.9],
      [2.0, 3.7, -6.6],
      [5.6, 8.0, -7.2],
    ],
    twistStart: -0.28,
    twistEnd: 0.32,
    twistPeak: 0.2,
    twistPeakCenter: 0.5,
    pitchBase: 0.44,
  },
  {
    id: 'pleat-5',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 6.0,
    opacity: 0.92,
    phase: 2.8,
    lightHex: '#88afd0',
    darkHex: '#18406e',
    lightSssHex: '#def3ff',
    darkSssHex: '#3fa2d1',
    points: [
      [-3.4, -3.8, -8.4],
      [0.8, 0.1, -7.7],
      [4.5, 3.9, -7.4],
      [8.0, 8.2, -8.0],
    ],
    twistStart: -0.26,
    twistEnd: 0.32,
    twistPeak: 0.18,
    twistPeakCenter: 0.48,
    pitchBase: 0.4,
  },
  {
    id: 'pleat-6',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 6.4,
    opacity: 0.92,
    phase: 3.5,
    lightHex: '#a8cee4',
    darkHex: '#205585',
    lightSssHex: '#e8f7ff',
    darkSssHex: '#4db3e0',
    points: [
      [-0.8, -3.6, -9.2],
      [3.2, 0.4, -8.5],
      [6.8, 4.3, -8.2],
      [10.2, 8.5, -8.8],
    ],
    twistStart: -0.24,
    twistEnd: 0.3,
    twistPeak: 0.15,
    twistPeakCenter: 0.5,
    pitchBase: 0.35,
  },
  {
    id: 'pleat-7',
    kind: 'pleat',
    segU: 28,
    segV: 10,
    thickness: 0.05,
    width: 7.4,
    opacity: 0.95,
    phase: 4.2,
    lightHex: '#d2eaf6',
    darkHex: '#2b6d9e',
    lightSssHex: '#f2fbff',
    darkSssHex: '#5cc4f0',
    points: [
      [2.2, -3.4, -10.0],
      [6.0, 0.7, -9.3],
      [9.4, 4.8, -9.0],
      [12.8, 9.0, -9.6],
    ],
    twistStart: -0.2,
    twistEnd: 0.25,
    twistPeak: 0.12,
    twistPeakCenter: 0.5,
    pitchBase: 0.3,
  },

  // ── L1 中景清晰焦平面层（Focus Plane z = -1.8 .. +2.0：刀锋般锐利的半透明磨砂扭转主角！） ──
  {
    id: 'mid-dome',
    kind: 'twist-wave',
    segU: 56,
    segV: 16,
    thickness: 0.056,
    width: 7.0,
    opacity: 0.9,
    phase: 0.3,
    lightHex: '#84a8c7',
    darkHex: '#153a63',
    lightSssHex: '#d8f0ff',
    darkSssHex: '#3a9dcb',
    points: [
      [-11.2, -3.2, -2.2],
      [-4.4, -0.9, -1.6],
      [2.2, 1.55, -1.0],
      [6.8, 0.9, -1.4],
      [12.0, -1.9, -2.0],
    ],
    twistStart: 0.2,
    twistEnd: -0.45,
    twistPeak: 0.55,
    twistPeakCenter: 0.62,
    pitchBase: -0.22,
  },
  {
    id: 'hero-twist',
    kind: 'twist-wave',
    segU: 68,
    segV: 20,
    thickness: 0.058,
    width: 7.6,
    opacity: 0.85,
    phase: 1.1,
    lightHex: '#bedaea',
    darkHex: '#225987',
    lightSssHex: '#eefaff',
    darkSssHex: '#5bc2ed',
    points: [
      [-11.0, -3.4, -0.3],
      [-4.6, -1.35, 0.45],
      [0.35, 0.92, 1.35],
      [3.0, 0.18, 1.95],
      [8.0, -0.42, 1.15],
      [12.4, -2.2, 0.25],
    ],
    twistStart: -0.58,
    twistEnd: 0.72,
    twistPeak: 1.4,
    twistPeakCenter: 0.54,
    pitchBase: -0.15,
  },
  {
    id: 'front-wave-1',
    kind: 'twist-wave',
    segU: 58,
    segV: 16,
    thickness: 0.052,
    width: 6.4,
    opacity: 0.84,
    phase: 2.05,
    lightHex: '#a5c5dc',
    darkHex: '#1b4a75',
    lightSssHex: '#e0f4ff',
    darkSssHex: '#47aedb',
    points: [
      [-10.8, -3.8, 1.25],
      [-5.4, -2.35, 1.85],
      [-1.7, -0.72, 2.45],
      [1.0, -1.65, 2.75],
      [6.0, -3.45, 2.0],
      [11.4, -4.6, 1.1],
    ],
    twistStart: -0.45,
    twistEnd: 0.58,
    twistPeak: 1.2,
    twistPeakCenter: 0.44,
    pitchBase: -0.12,
  },
  {
    id: 'front-wave-2',
    kind: 'twist-wave',
    segU: 50,
    segV: 14,
    thickness: 0.048,
    width: 5.5,
    opacity: 0.87,
    phase: 3.1,
    lightHex: '#7da5c4',
    darkHex: '#13375c',
    lightSssHex: '#c8e9ff',
    darkSssHex: '#3590bf',
    points: [
      [-10.6, -4.5, 2.35],
      [-5.6, -3.35, 2.85],
      [-2.4, -1.95, 3.3],
      [-0.1, -3.05, 3.45],
      [4.6, -4.8, 2.75],
    ],
    twistStart: -0.35,
    twistEnd: 0.45,
    twistPeak: 0.96,
    twistPeakCenter: 0.42,
    pitchBase: -0.1,
  },

  // ── L2 近景光圈虚化前景层（z = +4.6 .. +5.4：贴近相机镜头，呈现梦幻柔焦前景 Bokeh！） ──
  {
    id: 'fg-bokeh-left',
    kind: 'fg-bokeh',
    segU: 36,
    segV: 10,
    thickness: 0.055,
    width: 3.4,
    opacity: 0.72,
    phase: 4.5,
    lightHex: '#92b6d4',
    darkHex: '#163f6b',
    lightSssHex: '#dcf3ff',
    darkSssHex: '#4cb8e6',
    points: [
      [-9.5, -2.9, 4.6],
      [-6.8, -2.55, 5.1],
      [-4.2, -3.35, 5.35],
      [-1.5, -4.5, 4.9],
    ],
    twistStart: -0.3,
    twistEnd: 0.45,
    twistPeak: 0.75,
    twistPeakCenter: 0.48,
    pitchBase: -0.15,
  },
  {
    id: 'fg-bokeh-right',
    kind: 'fg-bokeh',
    segU: 36,
    segV: 10,
    thickness: 0.055,
    width: 3.2,
    opacity: 0.68,
    phase: 5.3,
    lightHex: '#b4d6eb',
    darkHex: '#1e507d',
    lightSssHex: '#ebf9ff',
    darkSssHex: '#5cc4f0',
    points: [
      [2.6, -4.4, 4.7],
      [5.2, -3.1, 5.2],
      [7.8, -2.3, 5.4],
      [10.2, -2.8, 4.8],
    ],
    twistStart: 0.35,
    twistEnd: -0.4,
    twistPeak: -0.65,
    twistPeakCenter: 0.52,
    pitchBase: -0.14,
  },
];

export const MicaRibbon3DBackdrop: React.FC<MicaRibbon3DBackdropProps> = ({
  time,
  lightFactor,
  energy = 1.0,
  sweepProgress = -1.0,
  cameraAngleX = 0,
  cameraAngleY = 0,
  cameraZoom = 0,
  dofStrength = 1.0,
  chromaPulse = 0.0,
}) => {
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const ctxRef = useRef<{
    renderer: THREE.WebGLRenderer;
    scene: THREE.Scene;
    camera: THREE.PerspectiveCamera;
    renderTarget: THREE.WebGLRenderTarget;
    postScene: THREE.Scene;
    postCamera: THREE.OrthographicCamera;
    postMat: THREE.ShaderMaterial;
    ribbons: SweptRibbonRuntime[];
    keyLight: THREE.DirectionalLight;
    fillLight: THREE.DirectionalLight;
    rimLight: THREE.DirectionalLight;
    hemiLight: THREE.HemisphereLight;
    bgDark: THREE.Color;
    bgLight: THREE.Color;
    envTex: THREE.Texture;
    bumpTex: THREE.DataTexture;
    lastCssW: number;
    lastCssH: number;
    tmpColorA: THREE.Color;
    tmpColorB: THREE.Color;
    tmpBg: THREE.Color;
    pSpine: THREE.Vector3;
    tangent: THREE.Vector3;
    refDown: THREE.Vector3;
    refRight: THREE.Vector3;
    binorm: THREE.Vector3;
    norm: THREE.Vector3;
    sweepDir: THREE.Vector3;
    thickDir: THREE.Vector3;
  } | null>(null);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;

    const renderer = new THREE.WebGLRenderer({
      canvas,
      antialias: true,
      alpha: false,
      powerPreference: 'high-performance',
      preserveDrawingBuffer: true,
    });
    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    const initW = Math.max(2, Math.floor((canvas.clientWidth || 1920) * dpr));
    const initH = Math.max(2, Math.floor((canvas.clientHeight || 1080) * dpr));
    renderer.setPixelRatio(dpr);
    renderer.setSize(canvas.clientWidth || 1920, canvas.clientHeight || 1080, false);
    renderer.shadowMap.enabled = true;
    renderer.shadowMap.type = THREE.PCFSoftShadowMap;
    // 严格遵循 garden-skills/glass-material.md：NeutralToneMapping 避免把冰蓝强调色洗白！
    renderer.toneMapping = THREE.NeutralToneMapping;
    renderer.toneMappingExposure = 0.96;
    renderer.outputColorSpace = THREE.SRGBColorSpace;

    // ── Pass 1 离屏渲染目标（带真实 DepthTexture 供 Pass 2 光圈虚化与大气雾气读取！） ──
    const depthTexture = new THREE.DepthTexture(initW, initH);
    depthTexture.type = THREE.UnsignedIntType;
    const renderTarget = new THREE.WebGLRenderTarget(initW, initH, {
      minFilter: THREE.LinearFilter,
      magFilter: THREE.LinearFilter,
      format: THREE.RGBAFormat,
      depthBuffer: true,
      depthTexture,
    });

    const scene = new THREE.Scene();
    const bgDark = new THREE.Color('#061526');
    const bgLight = new THREE.Color('#cde3f2');
    scene.background = bgDark.clone();
    scene.fog = new THREE.FogExp2('#061526', 0.032);

    const envTex = createVelvetStudioEnvMap(renderer);
    scene.environment = envTex;

    const camera = new THREE.PerspectiveCamera(32, 16 / 9, 1.0, 42.0);
    camera.position.set(0.0, 0.15, 11.4);
    camera.lookAt(0.0, -0.1, 0.0);

    const hemiLight = new THREE.HemisphereLight('#e4f3fc', '#1d3a5c', 0.72);
    scene.add(hemiLight);

    const keyLight = new THREE.DirectionalLight('#ffffff', 1.85);
    keyLight.position.set(5.5, 8.8, 7.2);
    keyLight.castShadow = true;
    keyLight.shadow.mapSize.width = 2048;
    keyLight.shadow.mapSize.height = 2048;
    keyLight.shadow.camera.near = 1;
    keyLight.shadow.camera.far = 38;
    keyLight.shadow.camera.left = -13;
    keyLight.shadow.camera.right = 13;
    keyLight.shadow.camera.top = 10;
    keyLight.shadow.camera.bottom = -10;
    keyLight.shadow.bias = -0.0004;
    keyLight.shadow.normalBias = 0.038;
    keyLight.shadow.radius = 10.0;
    scene.add(keyLight);

    const fillLight = new THREE.DirectionalLight('#9bc7e6', 0.78);
    fillLight.position.set(-8.5, 3.0, 7.5);
    scene.add(fillLight);

    const rimLight = new THREE.DirectionalLight('#e4f6ff', 1.12);
    rimLight.position.set(7.5, 5.5, -4.5);
    scene.add(rimLight);

    const bumpTex = createFrostedMicroBump();
    const ribbons: SweptRibbonRuntime[] = [];

    RIBBON_SPECS.forEach((spec, idx) => {
      const geo = new THREE.BoxGeometry(1, 1, 1, spec.segU, spec.segV, 1);
      const posAttr = geo.attributes.position as THREE.BufferAttribute;
      const param = new Float32Array(posAttr.count * 3);
      for (let i = 0; i < posAttr.count; i++) {
        param[i * 3] = posAttr.getX(i) + 0.5;
        param[i * 3 + 1] = 0.5 - posAttr.getY(i);
        param[i * 3 + 2] = posAttr.getZ(i) * 2.0;
      }

      const sssStrength = { value: 0.65 };
      const sssColor = { value: new THREE.Color(spec.darkSssHex) };
      const mat = createFrostedTranslucentMat(
        new THREE.Color(spec.darkHex),
        spec.opacity,
        bumpTex,
        sssStrength,
        sssColor,
      );
      const mesh = new THREE.Mesh(geo, mat);
      mesh.castShadow = spec.kind !== 'fg-bokeh';
      mesh.receiveShadow = true;
      mesh.renderOrder = idx + 1;
      scene.add(mesh);

      const ctrlPts = spec.points.map(([x, y, z]) => new THREE.Vector3(x, y, z));
      const curve = new THREE.CatmullRomCurve3(ctrlPts, false, 'centripetal', 0.5);
      const samples = spec.segU + 1;

      ribbons.push({
        spec,
        mesh,
        geo,
        param,
        mat,
        sssStrength,
        sssColor,
        lightColor: new THREE.Color(spec.lightHex),
        darkColor: new THREE.Color(spec.darkHex),
        lightSss: new THREE.Color(spec.lightSssHex),
        darkSss: new THREE.Color(spec.darkSssHex),
        ctrlPts,
        curve,
        spineX: new Float32Array(samples),
        spineY: new Float32Array(samples),
        spineZ: new Float32Array(samples),
        dirX: new Float32Array(samples),
        dirY: new Float32Array(samples),
        dirZ: new Float32Array(samples),
        nX: new Float32Array(samples),
        nY: new Float32Array(samples),
        nZ: new Float32Array(samples),
      });
    });

    // ── Pass 2 全屏物理光圈景深 + 大气雾气透视后期合成场景 ──
    const postScene = new THREE.Scene();
    const postCamera = new THREE.OrthographicCamera(-1, 1, 1, -1, 0, 1);
    const postMat = new THREE.ShaderMaterial({
      uniforms: {
        tDiffuse: { value: renderTarget.texture },
        tDepth: { value: renderTarget.depthTexture },
        uResolution: { value: new THREE.Vector2(initW, initH) },
        uCameraNear: { value: camera.near },
        uCameraFar: { value: camera.far },
        uFocusDist: { value: 9.8 },
        uApertureRange: { value: 6.2 },
        uMaxBlurPx: { value: 11.5 },
        uDofStrength: { value: 1.0 },
        uLight: { value: 0.0 },
        uChroma: { value: 0.0 },
        uFogDark: { value: new THREE.Color('#071a2f') },
        uFogLight: { value: new THREE.Color('#d2e8f6') },
      },
      vertexShader: OPTICAL_POST_VERTEX,
      fragmentShader: OPTICAL_POST_FRAGMENT,
      depthTest: false,
      depthWrite: false,
    });
    const postQuad = new THREE.Mesh(new THREE.PlaneGeometry(2, 2), postMat);
    postScene.add(postQuad);

    ctxRef.current = {
      renderer,
      scene,
      camera,
      renderTarget,
      postScene,
      postCamera,
      postMat,
      ribbons,
      keyLight,
      fillLight,
      rimLight,
      hemiLight,
      bgDark,
      bgLight,
      envTex,
      bumpTex,
      lastCssW: canvas.clientWidth || 1920,
      lastCssH: canvas.clientHeight || 1080,
      tmpColorA: new THREE.Color(),
      tmpColorB: new THREE.Color(),
      tmpBg: new THREE.Color(),
      pSpine: new THREE.Vector3(),
      tangent: new THREE.Vector3(),
      refDown: new THREE.Vector3(0, -1, 0),
      refRight: new THREE.Vector3(1, 0, 0),
      binorm: new THREE.Vector3(),
      norm: new THREE.Vector3(),
      sweepDir: new THREE.Vector3(),
      thickDir: new THREE.Vector3(),
    };

    return () => {
      ribbons.forEach((r) => {
        r.geo.dispose();
        r.mat.dispose();
      });
      postQuad.geometry.dispose();
      postMat.dispose();
      renderTarget.depthTexture?.dispose();
      renderTarget.dispose();
      envTex.dispose();
      bumpTex.dispose();
      renderer.dispose();
      ctxRef.current = null;
    };
  }, []);

  useEffect(() => {
    const ctx = ctxRef.current;
    const canvas = canvasRef.current;
    if (!ctx || !canvas) return;

    const dpr = Math.min(window.devicePixelRatio || 1, 1.5);
    const cssW = Math.max(2, canvas.clientWidth);
    const cssH = Math.max(2, canvas.clientHeight);
    const pxW = Math.max(2, Math.floor(cssW * dpr));
    const pxH = Math.max(2, Math.floor(cssH * dpr));

    if (ctx.lastCssW !== cssW || ctx.lastCssH !== cssH) {
      ctx.lastCssW = cssW;
      ctx.lastCssH = cssH;
      ctx.renderer.setSize(cssW, cssH, false);
      ctx.camera.aspect = cssW / cssH;
      ctx.camera.updateProjectionMatrix();
    }
    if (ctx.renderTarget.width !== pxW || ctx.renderTarget.height !== pxH) {
      ctx.renderTarget.setSize(pxW, pxH);
    }

    // 严格直接使用 C¹ 连续的 lightFactor（彻底消除 sweepProgress 阈值处的一帧亮度跳变）
    const effLight = lightFactor;
    // 时间相位严格单调递增（绝不乘以时变 energy，彻底消除能量回落时丝带倒转抽搐）
    const t = time * 0.36;
    const amp = 0.85 + 0.15 * energy;

    // 1. 场景底色、大气雾气颜色与摄影棚三点光随昼夜无缝物理演变（零每帧堆分配）
    ctx.tmpBg.copy(ctx.bgDark).lerp(ctx.bgLight, effLight);
    if (ctx.scene.background instanceof THREE.Color) {
      ctx.scene.background.copy(ctx.tmpBg);
    }
    if (ctx.scene.fog instanceof THREE.FogExp2) {
      ctx.scene.fog.color.copy(ctx.tmpBg);
      ctx.scene.fog.density = 0.026 + effLight * 0.014;
    }

    ctx.tmpColorB.set('#dfeef8');
    ctx.hemiLight.color.set('#6cb6e2').lerp(ctx.tmpColorB, effLight);
    ctx.tmpColorB.set('#1d3a5c');
    ctx.hemiLight.groundColor.set('#0a1d36').lerp(ctx.tmpColorB, effLight);
    ctx.hemiLight.intensity = 0.62 + effLight * 0.24;

    ctx.tmpColorB.set('#ffffff');
    ctx.keyLight.color.set('#c4e5ff').lerp(ctx.tmpColorB, effLight);
    ctx.keyLight.intensity = 1.65 + effLight * 0.34;
    ctx.keyLight.position.set(
      5.5 + Math.sin(t * 0.5) * 1.4,
      8.8 + Math.cos(t * 0.42) * 0.7,
      7.2,
    );

    ctx.tmpColorB.set('#86b2d4');
    ctx.fillLight.color.set('#3d93c4').lerp(ctx.tmpColorB, effLight);
    ctx.fillLight.intensity = 0.72 + effLight * 0.14;

    ctx.tmpColorB.set('#d6eefb');
    ctx.rimLight.color.set('#7fd0f5').lerp(ctx.tmpColorB, effLight);
    ctx.rimLight.intensity = 0.95 + effLight * 0.18;

    // 2. 沿 3D 样条曲线实时放样全部 13 片有厚度柔体半透明磨砂曲面（复用预分配缓存，零 GC 抖动）
    const { pSpine, tangent, refDown, refRight, binorm, norm, sweepDir, thickDir } = ctx;
    ctx.tmpColorA.set('#f0faff');

    for (const r of ctx.ribbons) {
      const sp = r.spec;
      r.mat.color.copy(r.darkColor).lerp(r.lightColor, effLight);
      r.sssColor.value.copy(r.darkSss).lerp(r.lightSss, effLight);
      r.sssStrength.value = 0.56 + effLight * 0.24;
      r.mat.sheenColor.set('#62c4ec').lerp(ctx.tmpColorA, effLight);

      for (let k = 0; k < sp.points.length; k++) {
        const [bx, by, bz] = sp.points[k];
        const edgeW = (k === 0 || k === sp.points.length - 1 ? 0.3 : 1.0) * amp;
        const ph = sp.phase + k * 0.85;
        r.ctrlPts[k].set(
          bx + Math.sin(t * 0.52 + ph) * 0.22 * edgeW,
          by + Math.cos(t * 0.62 + ph) * (sp.kind === 'pleat' ? 0.18 : 0.28) * edgeW,
          bz + Math.sin(t * 0.48 + ph * 1.2) * (sp.kind === 'pleat' ? 0.16 : 0.26) * edgeW,
        );
      }

      const posAttr = r.geo.attributes.position as THREE.BufferAttribute;
      const arr = posAttr.array as Float32Array;
      const param = r.param;
      const count = posAttr.count;
      const halfT = sp.thickness * 0.5;
      const samples = sp.segU + 1;
      const { spineX, spineY, spineZ, dirX, dirY, dirZ, nX, nY, nZ } = r;

      for (let s = 0; s < samples; s++) {
        const u = s / sp.segU;
        r.curve.getPoint(u, pSpine);
        r.curve.getTangent(u, tangent).normalize();

        const ref = sp.kind === 'pleat' ? refRight : refDown;
        norm.crossVectors(tangent, ref);
        if (norm.lengthSq() < 0.0001) norm.set(0, 0, 1);
        norm.normalize();
        binorm.crossVectors(norm, tangent).normalize();

        const du = u - sp.twistPeakCenter;
        const peakTwist = sp.twistPeak * Math.exp(-du * du * 12.0);
        const breathTwist = Math.sin(t * 0.55 + sp.phase + u * 2.5) * 0.08;
        const twist =
          THREE.MathUtils.lerp(sp.twistStart, sp.twistEnd, u) +
          peakTwist +
          sp.pitchBase +
          breathTwist;

        const cs = Math.cos(twist);
        const sn = Math.sin(twist);
        sweepDir.copy(binorm).multiplyScalar(cs).addScaledVector(norm, sn).normalize();
        thickDir.copy(norm).multiplyScalar(cs).addScaledVector(binorm, -sn).normalize();

        spineX[s] = pSpine.x;
        spineY[s] = pSpine.y;
        spineZ[s] = pSpine.z;
        dirX[s] = sweepDir.x;
        dirY[s] = sweepDir.y;
        dirZ[s] = sweepDir.z;
        nX[s] = thickDir.x;
        nY[s] = thickDir.y;
        nZ[s] = thickDir.z;
      }

      for (let i = 0; i < count; i++) {
        const i3 = i * 3;
        const u = param[i3];
        const v = param[i3 + 1];
        const w = param[i3 + 2] * halfT;

        const sIdx = Math.max(0, Math.min(sp.segU, Math.round(u * sp.segU)));
        const cupCurve = Math.sin(v * Math.PI) * (sp.kind === 'pleat' ? 0.58 : 0.76);
        const distV = v * sp.width;

        arr[i3] = spineX[sIdx] + dirX[sIdx] * distV + nX[sIdx] * (cupCurve + w);
        arr[i3 + 1] = spineY[sIdx] + dirY[sIdx] * distV + nY[sIdx] * (cupCurve + w);
        arr[i3 + 2] = spineZ[sIdx] + dirZ[sIdx] * distV + nZ[sIdx] * (cupCurve + w);
      }

      posAttr.needsUpdate = true;
      r.geo.computeVertexNormals();
    }

    // 3. 摄影机柔和运镜 + Rack Focus（焦点随镜头呼吸在中景翻卷主角之间自然游移）
    const orbitX = Math.sin(time * 0.14) * 0.3 + cameraAngleY * 0.42;
    const orbitY = 0.15 + Math.cos(time * 0.11) * 0.14 - cameraAngleX * 0.24;
    const orbitZ = 11.2 - cameraZoom * 0.85 + Math.sin(time * 0.16) * 0.18;
    ctx.camera.position.set(orbitX, orbitY, orbitZ);
    ctx.camera.lookAt(0.0, -0.12, 0.2);

    // 焦平面精准锁定在中景主角大翻卷（z ≈ +1.2 -> 相机距离约 orbitZ - 1.2），并带缓慢转焦呼吸
    const focusDist = orbitZ - 1.15 + Math.sin(time * 0.35) * 0.65;

    // ── Pass 1：渲染 3D 柔体云母与深度图到离屏 RenderTarget ──
    ctx.renderer.setRenderTarget(ctx.renderTarget);
    ctx.renderer.render(ctx.scene, ctx.camera);

    // ── Pass 2：执行物理光圈景深虚化 + 大气雾气透视 + 瞬时色差输出到屏幕 ──
    ctx.postMat.uniforms.uResolution.value.set(pxW, pxH);
    ctx.postMat.uniforms.uFocusDist.value = focusDist;
    ctx.postMat.uniforms.uDofStrength.value = dofStrength;
    ctx.postMat.uniforms.uLight.value = effLight;
    ctx.postMat.uniforms.uChroma.value = chromaPulse;

    ctx.renderer.setRenderTarget(null);
    ctx.renderer.render(ctx.postScene, ctx.postCamera);
  }, [
    time,
    lightFactor,
    energy,
    sweepProgress,
    cameraAngleX,
    cameraAngleY,
    cameraZoom,
    dofStrength,
    chromaPulse,
  ]);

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
