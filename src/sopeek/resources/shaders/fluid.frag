#version 450

// Apple Music 风格多色卷曲液态丝绸流体片元着色器（v3：迭代域扭曲 + 多色立体流带）：
//   告别“大圆球加权平均成一片均匀渐变”的平淡观感，改用：
//   1. 三层递归流体域扭曲（Iterative FBM / Curl-like Domain Warping）：
//      真实构造出如颜料搅动、丝绸褶皱、极光波带般的卷曲流体拓扑，
//      即使单帧静态也能一眼看出丰富流动轨迹与立体层次；
//   2. 清晰分明的多色交织与深浅反差：
//      - u_palette[3] (Deep Anchor) 铺陈蜿蜒深邃的流动暗谷（提供强烈质感纵深）；
//      - u_palette[0] (Primary) 与 u_palette[1] (Secondary) 沿两组正交卷曲流道交错盘绕；
//      - u_palette[4] (Atmospheric Mid) 织入细腻流光丝带褶皱；
//      - u_palette[2] (Luminous Accent) 点亮流动波峰脊线 + 游弋高光色团；
//   3. 4 个紧凑高纯度动态游弋色团（随 Lissajous 轨迹穿行画面，与流纹实时纠缠）；
//   4. 微妙丝绸流纹折光高光（由势场有限差分近似流面法线，赋予液态玻璃/绸缎质感）；
//   5. 中心聚焦暗角 + 主题遮罩 + 细腻防色带颗粒。
//
// 编译命令（务必加 -c 且确保 fxc.exe 在 PATH 中，内嵌预编译 DXBC 字节码，
// 避免 Windows D3D11 运行期调用 D3DCompile 在主线程/GIL 下同步编译阻塞）：
//   pyside6-qsb --glsl "330" --hlsl "50" -c -o fluid.vert.qsb fluid.vert
//   pyside6-qsb --glsl "330" --hlsl "50" -c -o fluid.frag.qsb fluid.frag

layout(location = 0) in vec2 v_uv;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform Params {
    vec4 u_resolution_time;
    vec4 u_noise_offset;
    vec4 u_overlay_color;
    vec4 u_palette[5];
    vec4 u_blob_centers[4];
    vec4 u_blob_radii_colors[4];
};

#define PALETTE_SIZE 5
#define BLOB_COUNT 4

// ── PCG 整数哈希 + Quintic 梯度噪声（C2 连续，零网格痕迹） ──────────────
uint pcg_hash(uint v)
{
    uint state = v * 747796405u + 2891336453u;
    uint word = ((state >> ((state >> 28u) + 4u)) ^ state) * 277803737u;
    return (word >> 22u) ^ word;
}

float hash21(ivec2 p)
{
    uint h = pcg_hash(uint(p.x) ^ pcg_hash(uint(p.y)));
    return float(h & 0x00FFFFFFu) * (1.0 / 16777215.0);
}

vec2 grad21(ivec2 p)
{
    vec2 h = vec2(hash21(p), hash21(p + ivec2(57, 113)));
    return h * 2.0 - 1.0;
}

float gnoise(vec2 p)
{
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

// 3-octave 柔和旋转 FBM：宽幅柔焦丝绸波浪，去掉过碎的高频烟雾感
float fbm3(vec2 p)
{
    const mat2 m = mat2(0.80, -0.60, 0.60, 0.80);
    float v = 0.0;
    float a = 0.62;
    v += a * gnoise(p);
    p = m * p * 1.92 + vec2(13.7, 7.3);
    a = 0.27;
    v += a * gnoise(p);
    p = m * p * 1.95 + vec2(5.1, 19.4);
    a = 0.11;
    v += a * gnoise(p);
    return v;
}

mat2 rot2(float a)
{
    float c = cos(a);
    float s = sin(a);
    return mat2(c, -s, s, c);
}

// 紧凑高纯度各向异性液态色团（用于清晰可辨的多色交织与穿行运动）
float liquid_orb(
    vec2 p,
    vec2 center,
    float radius,
    vec2 stretch,
    float angle,
    vec2 aspect_scale
)
{
    vec2 d = (p - center) * aspect_scale;
    d = rot2(angle) * d;
    d /= max(stretch, vec2(0.25));
    float r = max(radius, 0.12);
    float d2 = dot(d, d) / (r * r);
    // 比普通宽尾高斯更凝练，核心饱和高纯，边缘仍保持丝滑柔焦
    return exp(-d2 * 3.15);
}

void main()
{
    vec2 uv = v_uv;
    float t = u_resolution_time.z;
    vec2 noise_offset = u_noise_offset.xy;

    vec2 res = max(u_resolution_time.xy, vec2(1.0));
    float aspect = clamp(res.x / res.y, 0.65, 2.2);
    vec2 aspect_scale = mix(vec2(1.0), vec2(aspect, 1.0), 0.58);

    // 居中坐标系（带温和宽高比补偿，保证横屏/竖屏流体旋涡形态都饱满舒展）
    vec2 p0 = (uv - vec2(0.5)) * aspect_scale;
    float radial = length(p0);

    // ── 1. 三级递归流体域扭曲（真实液态颜料搅动 / 丝绸波浪拓扑） ───
    // 全局缓慢涡旋：大尺度宽幅丝绸卷曲（不细碎、大气高级）
    float swirl = sin(t * 0.17) * 0.56 * exp(-radial * 0.85) + t * 0.032;
    vec2 p = rot2(swirl) * p0 * 1.18;

    // 第一级矢量流场 q
    vec2 q = vec2(
        fbm3(p + vec2(0.0, 0.0) + noise_offset * 0.55 + vec2(t * 0.075, -t * 0.045)),
        fbm3(p + vec2(5.2, 1.3) - noise_offset * 0.45 + vec2(-t * 0.055, t * 0.068))
    );

    // 第二级卷曲矢量场 r（由 q 强驱动，形成清晰可见的丝绸漩涡与多色分流带）
    vec2 r = vec2(
        fbm3(p + 2.35 * (q - 0.5) + vec2(1.7, 9.2) + vec2(t * 0.062, t * 0.048)),
        fbm3(p + 2.35 * (q - 0.5) + vec2(8.3, 2.8) + vec2(-t * 0.050, -t * 0.064))
    );

    // 第三级标量势场 f（定义流体波峰脊线与深邃暗谷）
    float f = fbm3(p + 2.15 * (r - 0.5) + vec2(t * 0.035, -t * 0.030));

    // 用于采样动态游弋色团的扭曲 UV（让色团顺着流体涡纹被优雅拉丝变形！）
    vec2 warped_uv = uv + (r - vec2(0.5)) * 0.46 + (q - vec2(0.5)) * 0.24;

    // ── 2. 五色流体拓扑映射（清晰多色层次，绝不糊成均匀单色！） ─────
    vec3 c_primary = u_palette[0].rgb;
    vec3 c_second  = u_palette[1].rgb;
    vec3 c_accent  = u_palette[2].rgb;
    vec3 c_anchor  = u_palette[3].rgb;
    vec3 c_mid     = u_palette[4].rgb;

    // (a) 从深邃暗谷（Deep Anchor）平滑升起至主色流带（Primary）
    float primary_band = smoothstep(0.24, 0.72, f);
    vec3 col = mix(c_anchor, c_primary, primary_band);

    // (b) 次主色流带（Secondary）沿卷曲通道 r.x 清晰交错穿插
    float second_band = smoothstep(0.32, 0.78, r.x * 0.72 + (1.0 - q.y) * 0.28);
    col = mix(col, c_second, second_band * 0.78);

    // (c) 氛围过渡色（Atmospheric Mid）沿另一组正交丝绸波纹 q.x/r.y 织入第三色层
    float ribbon = smoothstep(0.46, 0.86, q.x * 0.58 + r.y * 0.42);
    float ribbon_crest = sin(clamp(f * 3.14159, 0.0, 3.14159));
    col = mix(col, c_mid, ribbon * ribbon_crest * 0.62);

    // (d) 深邃暗槽回刻（沿低势能谷底压出流动暗纹，赋予立体空间深度！）
    float valley = smoothstep(0.42, 0.14, f * 0.65 + r.y * 0.35);
    col = mix(col, c_anchor * 0.82, valley * 0.65);

    // ── 3. 四团高纯度动态游弋液态色团（与流纹纠缠穿行全画布） ──────
    const vec2 orb_stretch[BLOB_COUNT] = vec2[](
        vec2(1.55, 0.76),
        vec2(0.80, 1.52),
        vec2(1.48, 0.84),
        vec2(1.12, 1.42)
    );
    const float orb_strength[BLOB_COUNT] = float[](0.72, 0.78, 0.84, 0.66);
    const float orb_rot_speed[BLOB_COUNT] = float[](0.16, -0.14, 0.19, -0.13);
    const float orb_rot_phase[BLOB_COUNT] = float[](0.3, 1.8, 3.3, 4.9);

    float accent_glow = 0.0;
    for (int i = 0; i < BLOB_COUNT; ++i) {
        int idx = int(u_blob_radii_colors[i].y) % PALETTE_SIZE;
        vec3 bcol = u_palette[idx].rgb;
        // 紧凑半径，避免铺满全屏把颜色混平均
        float rad = u_blob_radii_colors[i].x * 0.86;
        float ang = orb_rot_phase[i] + t * orb_rot_speed[i] + (q.x - 0.5) * 1.4;
        float orb = liquid_orb(
            warped_uv,
            u_blob_centers[i].xy,
            rad,
            orb_stretch[i],
            ang,
            aspect_scale
        );
        // 沿流体波峰调制色团强度，使色团像融入丝绸褶皱而非僵硬贴片
        float mod_orb = orb * (0.72 + 0.42 * f);
        col = mix(col, bcol, clamp(mod_orb * orb_strength[i], 0.0, 0.86));
        if (idx == 2) {
            accent_glow = max(accent_glow, mod_orb);
        }
    }

    // ── 4. 流光波峰脊线 + 细腻丝绸折光质感（Apple Music 液态玻璃光泽）──
    // 高亮脊线（u_palette[2] Luminous Accent 在波峰高点柔和泛光）
    float ridge = smoothstep(0.56, 0.90, f * 0.60 + q.y * 0.40);
    float glow_energy = clamp(ridge * 0.46 + accent_glow * 0.55, 0.0, 1.0);
    vec3 bloom = 1.0 - (1.0 - clamp(col, 0.0, 1.0)) * (1.0 - c_accent * (glow_energy * 0.36));
    col = mix(col, bloom, 0.90);

    // 丝绸折光微起伏：利用流场 r.x - r.y 与 f 的组合模拟柔美丝绒光面与暗面
    float fold = clamp((r.x - r.y) * 0.5 + 0.5, 0.0, 1.0);
    float sheen = smoothstep(0.52, 0.88, fold) * smoothstep(0.35, 0.85, f);
    float shade = smoothstep(0.46, 0.10, fold);
    col = col * (1.0 + sheen * 0.14 - shade * 0.13);

    // 饱和度微提纯 + 电影感柔对比（增强色彩分离度与层次质感）
    float luma = dot(col, vec3(0.299, 0.587, 0.114));
    col = clamp(mix(vec3(luma), col, 1.24), 0.0, 1.0);
    vec3 scurve = col * col * (3.0 - 2.0 * col);
    col = mix(col, scurve, 0.30);

    // 中心聚焦光学暗角（边缘沉稳、主体微亮）
    vec2 vig_p = (v_uv - vec2(0.5, 0.48)) * vec2(1.06, 1.14);
    float vig = smoothstep(1.08, 0.22, length(vig_p));
    col *= mix(0.74, 1.04, vig);
    col = clamp(col, 0.0, 1.0);

    // ── 5. 深/浅主题半透明遮罩（保持前景文字锐利可读） ──────────────
    col = mix(col, u_overlay_color.rgb, u_overlay_color.a);

    // ── 6. 细腻防色带微粒 ────────────────────────────────────────────
    float grain = (hash21(ivec2(gl_FragCoord.xy)) - 0.5) * (3.2 / 255.0);
    col = clamp(col + grain, 0.0, 1.0);

    fragColor = vec4(col, 1.0);
}
