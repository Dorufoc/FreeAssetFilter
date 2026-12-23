#version 450

// 极光光谱动态背景片元着色器（GPU 原生 QRhi 渲染 + 实时音频频谱响应）：
//   审美基调延续 Sopeek 流体背景的高级唯美质感，以封面 5 色 OKLab 调色板为色彩源：
//   1. 深邃夜空基底（Deep Anchor + 柔雾氛围光晕），衬托极光的通透发光层次；
//   2. 四层纵深交错的「面性弯折蜿蜒」极光帷幕：
//      - 沿域扭曲 S 形脊线形成强光核心（折痕切向压缩处光学密度自然增强，呈现真实
//        立体绸带/极光面弯折感）；
//      - 光幕从强光下缘向上方倾斜舒展并平滑渐淡，伴随细腻丝状竖纹光柱；
//      - 实时 16 频段频谱轮廓沿光幕横向映射，低频牵引光幕舒展与核心辉光，中频驱动
//        弯折起伏与流动节奏，高频点亮丝状光纹与微粒闪烁；
//   3. 双层视差微细星尘粒子：随极光流场缓慢漂移，受高频与节拍轻柔点亮；
//   4. 光学暗角 + 电影感柔对比 + 深/浅主题半透明遮罩 + 防色带微粒。
//
// 编译命令（务必加 -c 且确保 fxc.exe 在 PATH 中，内嵌预编译 DXBC 字节码，
// 避免 Windows D3D11 运行期调用 D3DCompile 在主线程/GIL 下同步编译阻塞数秒）：
//   pyside6-qsb --glsl "330" --hlsl "50" -c -o aurora.vert.qsb aurora.vert
//   pyside6-qsb --glsl "330" --hlsl "50" -c -o aurora.frag.qsb aurora.frag

layout(location = 0) in vec2 v_uv;
layout(location = 0) out vec4 fragColor;

layout(std140, binding = 0) uniform Params {
    vec4 u_resolution_time;   // xy: 分辨率(px), z: 动画时间(s), w: 保留
    vec4 u_noise_offset;      // xy: 噪声漂移, z: 音频调制累计流相, w: 音频活跃度(0~1)
    vec4 u_overlay_color;     // rgb: 主题遮罩色, a: 遮罩透明度
    vec4 u_audio_metrics;     // x: bass, y: mid, z: treble, w: energy_pulse
    vec4 u_palette[5];        // [0]Primary [1]Secondary [2]Accent [3]Anchor [4]Mid
    vec4 u_spectrum[4];       // 16 个平滑对数频段能量 (0~1)
};

// ── PCG 整数哈希与 C2 连续梯度噪声 ───────────────────────────────────────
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

vec2 hash22(ivec2 p)
{
    return vec2(hash21(p), hash21(p + ivec2(57, 113)));
}

vec2 grad21(ivec2 p)
{
    return hash22(p) * 2.0 - 1.0;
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

float fbm3(vec2 p)
{
    const mat2 m = mat2(0.80, -0.60, 0.60, 0.80);
    float v = 0.0;
    v += 0.60 * gnoise(p);
    p = m * p * 1.94 + vec2(13.7, 7.3);
    v += 0.28 * gnoise(p);
    p = m * p * 1.97 + vec2(5.1, 19.4);
    v += 0.12 * gnoise(p);
    return v;
}

mat2 rot2(float a)
{
    float c = cos(a);
    float s = sin(a);
    return mat2(c, -s, s, c);
}

// ── 从 16 频段 std140 数组平滑采样 ──────────────────────────────────────
float get_spec_bin(int idx)
{
    int clamped = clamp(idx, 0, 15);
    int v_idx = clamped >> 2;
    int c_idx = clamped & 3;
    vec4 v = u_spectrum[v_idx];
    if (c_idx == 0) return v.x;
    if (c_idx == 1) return v.y;
    if (c_idx == 2) return v.z;
    return v.w;
}

// 线性插值采样频谱，使光幕横向轮廓柔滑连续、无阶梯折痕
float sample_spectrum(float u)
{
    float x = clamp(u, 0.0, 1.0) * 15.0;
    int i0 = int(floor(x));
    int i1 = min(i0 + 1, 15);
    float f = fract(x);
    // 三次平滑插值
    f = f * f * (3.0 - 2.0 * f);
    return mix(get_spec_bin(i0), get_spec_bin(i1), f);
}

// ── 单层「面性弯折蜿蜒」极光帷幕求值 ──────────────────────────────────
// 返回 vec2(核心强光强度, 漫射薄纱光幕强度)
vec2 eval_aurora_curtain(
    vec2 p,
    float uv_x,
    float flow,
    float base_y,
    float freq_x,
    float amp_y,
    float height_up,
    float slant,
    float seed,
    float bass,
    float mid,
    float treble,
    float spec_u
)
{
    // 1. 沿 X 方向的域扭曲：构造面性的 S 形折叠与缓慢游走
    float x_warp = (fbm3(vec2(p.x * freq_x * 0.72 + flow * 0.24 + seed, seed * 1.7 + flow * 0.08)) - 0.5) * 0.85;
    float x_eff = p.x + x_warp;

    // 2. 蜿蜒脊线高度：大波浪 + 次级折叠 + 频谱轮廓抬升
    float wave1 = sin(x_eff * (2.1 * freq_x) + flow * 0.55 + seed * 3.1);
    float wave2 = sin(x_eff * (3.7 * freq_x) - flow * 0.38 + seed * 5.7) * 0.45;
    float fold_noise = (fbm3(vec2(x_eff * freq_x * 1.15 - flow * 0.18, seed * 2.9 + p.y * 0.35)) - 0.5) * 1.25;

    // 实时频谱局部能量（中心与两翼均衡映射）
    float spec_val = sample_spectrum(spec_u);
    float dynamic_amp = amp_y * (1.0 + 0.42 * mid + 0.24 * bass);
    float ridge_y = base_y
        + (wave1 * 0.48 + wave2 * 0.32 + fold_noise * 0.65) * dynamic_amp
        - spec_val * 0.085;

    // 3. 脊线斜率/曲率估计：弯折压缩处（侧视光面叠厚）自然产生更强的辉光
    float dx = 0.035;
    float wave1_r = sin((x_eff + dx) * (2.1 * freq_x) + flow * 0.55 + seed * 3.1);
    float wave2_r = sin((x_eff + dx) * (3.7 * freq_x) - flow * 0.38 + seed * 5.7) * 0.45;
    float slope = abs((wave1_r - wave1) * 0.48 + (wave2_r - wave2) * 0.32) / dx;
    float fold_boost = 0.78 + 0.55 * smoothstep(0.3, 2.2, slope);

    // 4. 相对脊线的有向垂直距离（y 向上为负或正：v_uv.y=0 在底还是顶？
    //    在 fluid.vert 中 v_uv = a_position.xy * 0.5 + 0.5，D3D11/GLSL 下
    //    我们使用相对距离 dy = p.y - ridge_y，让光幕从脊线向一个方向展开）
    //    为了与画面上下方向和谐，让强光带在下缘、柔光幕向上方舒展渐淡：
    //    注：QRhi D3D11 中 NDC y=+1 在屏幕顶部，v_uv.y=1 为顶部、v_uv.y=0 为底部。
    float dy = p.y - ridge_y;
    float eff_height = height_up * (1.0 + 0.38 * bass + 0.32 * spec_val);

    // 强光下缘：紧贴脊线的柔焦高亮核心，向下方快速收束
    float below_fade = exp(-max(-dy, 0.0) * 18.0);
    // 向上舒展渐淡：长尾指数衰减，形成面状透明薄纱
    float up_norm = max(dy, 0.0) / max(eff_height, 0.08);
    float above_fade = exp(-up_norm * 2.35) * smoothstep(1.35, 0.0, up_norm);

    // 核心强光脊（集中在 dy ≈ 0 附近，稍微向上延伸一点）
    float core_dist = dy > 0.0 ? (dy / max(eff_height * 0.22, 0.025)) : (-dy / 0.032);
    float core = exp(-core_dist * core_dist * 1.9) * fold_boost;

    // 5. 极光丝状竖纹光柱（沿轻微倾斜的磁力线方向拉伸）
    vec2 ray_coord = vec2(
        (x_eff - dy * slant) * (5.2 * freq_x) + flow * 0.22 + seed * 4.3,
        dy * 1.35 - flow * 0.14 + seed
    );
    float ray_coarse = fbm3(ray_coord);
    float ray_fine = gnoise(vec2(ray_coord.x * 2.6 + seed * 9.1, ray_coord.y * 0.7 - flow * 0.35));
    float rays = mix(0.56, 1.28, smoothstep(0.22, 0.84, ray_coarse * 0.68 + ray_fine * 0.32));
    // 高频与局部频谱让丝状光纹更灵动
    rays *= (0.86 + 0.36 * treble * ray_fine + 0.38 * spec_val);

    // 横向边缘柔收，避免贴边生硬截断
    float edge_soft = smoothstep(0.0, 0.14, uv_x) * smoothstep(1.0, 0.86, uv_x);
    float veil_envelope = (dy >= 0.0 ? above_fade : below_fade) * mix(0.55, 1.0, edge_soft);

    float core_out = core * rays * mix(0.65, 1.0, edge_soft) * (0.88 + 0.42 * spec_val);
    float veil_out = veil_envelope * rays * fold_boost * (0.72 + 0.48 * spec_val);
    return vec2(core_out, veil_out);
}

// ── 细小唯美微粒（双层视差星尘 / 极光光尘） ─────────────────────────────
float particle_layer(
    vec2 uv,
    vec2 aspect_scale,
    float t,
    float flow,
    float grid_scale,
    vec2 drift_vel,
    float seed_off,
    float treble,
    float pulse
)
{
    vec2 p = uv * aspect_scale * grid_scale + drift_vel * flow + vec2(seed_off, seed_off * 0.63);
    ivec2 cell = ivec2(floor(p));
    vec2 f = fract(p);

    float accum = 0.0;
    // 仅查自身格（点位约束在 [0.22, 0.78] 内，零跨格截断、极低开销）
    vec2 rnd = hash22(cell + ivec2(int(seed_off * 17.0), int(seed_off * 31.0)));
    float present = hash21(cell + ivec2(91, 217));
    // 克制稀疏度：只有约 22% 的格子里有微粒，保持画面高级通透不杂乱
    if (present > 0.78) {
        vec2 center = vec2(0.22) + rnd * 0.56;
        // 轻微漂浮摆动
        float phase = present * 62.83 + rnd.x * 19.0;
        center += 0.07 * vec2(sin(t * 0.45 + phase), cos(t * 0.38 + phase * 1.3));
        float d = length(f - center);

        // 极细小的锐利核心 + 极淡柔光晕
        float radius = mix(0.022, 0.052, rnd.y);
        float core = smoothstep(radius, radius * 0.15, d);
        float halo = exp(-d * d / (radius * radius * 5.5)) * 0.36;

        // 柔和呼吸闪烁，受高频与节拍轻推
        float twinkle = 0.45 + 0.55 * sin(t * (1.1 + rnd.x * 1.8) + phase);
        float energy_boost = 0.78 + 0.65 * treble + 0.35 * pulse;
        accum = (core + halo) * twinkle * energy_boost;
    }
    return accum;
}

void main()
{
    vec2 uv = v_uv;
    float t = u_resolution_time.z;
    vec2 noise_offset = u_noise_offset.xy;
    float flow = u_noise_offset.z;

    float bass   = clamp(u_audio_metrics.x, 0.0, 1.2);
    float mid    = clamp(u_audio_metrics.y, 0.0, 1.2);
    float treble = clamp(u_audio_metrics.z, 0.0, 1.2);
    float pulse  = clamp(u_audio_metrics.w, 0.0, 1.2);

    vec2 res = max(u_resolution_time.xy, vec2(1.0));
    float aspect = clamp(res.x / res.y, 0.65, 2.25);
    vec2 aspect_scale = mix(vec2(1.0), vec2(aspect, 1.0), 0.56);

    // 居中坐标（温和宽高比补偿）
    vec2 p0 = (uv - vec2(0.5)) * aspect_scale;

    // 封面五色角色调色板
    vec3 c_primary = u_palette[0].rgb;
    vec3 c_second  = u_palette[1].rgb;
    vec3 c_accent  = u_palette[2].rgb;
    vec3 c_anchor  = u_palette[3].rgb;
    vec3 c_mid     = u_palette[4].rgb;

    // ── 1. 深邃夜空与氛围基底（承袭流体背景的沉稳纵深） ────────────────
    // 上下纵深渐变 + 极缓慢流动的远景星云柔雾
    float bg_mist = fbm3(p0 * 1.15 + noise_offset * 0.45 + vec2(flow * 0.04, -flow * 0.03));
    float v_grad = smoothstep(0.0, 1.0, uv.y);
    vec3 deep_base = c_anchor * mix(0.42, 0.62, v_grad);
    vec3 sky_tint = mix(c_anchor * 0.58, c_mid * 0.46, smoothstep(0.25, 0.85, bg_mist));
    vec3 col = mix(deep_base, sky_tint, 0.55 + 0.16 * bass);

    // 中心偏下方的柔和氛围底光（随低频与主色微弱呼吸）
    float ambient_halo = exp(-dot((uv - vec2(0.5, 0.42)) * vec2(1.2, 1.5), (uv - vec2(0.5, 0.42)) * vec2(1.2, 1.5)) * 2.4);
    col += mix(c_primary, c_second, 0.45) * ambient_halo * (0.14 + 0.12 * bass + 0.06 * pulse);

    // ── 2. 四层纵深「面性弯折蜿蜒」极光光谱帷幕 ────────────────────────
    // 横向频谱坐标：镜像对称 + 轻微错位，让左右两翼与中心都充满音乐律动
    float spec_sym = abs(uv.x * 2.0 - 1.0);
    float spec_sweep = clamp(uv.x * 0.85 + 0.075, 0.0, 1.0);

    // 轻微全局斜倾，让极光帷幕呈优雅的斜向流动弧度
    vec2 p_aur = rot2(-0.11 + 0.04 * sin(flow * 0.17)) * p0;

    // 第 1 层（远景宽幕）：Atmospheric Mid -> Secondary，柔和辽阔
    vec2 cur1 = eval_aurora_curtain(
        p_aur, uv.x, flow * 0.68,
        -0.02, 1.05, 0.16, 0.58, 0.24, 1.3,
        bass, mid, treble, spec_sym * 0.75 + 0.10
    );
    vec3 c_cur1 = mix(c_mid, c_second, clamp(uv.x * 0.7 + 0.15, 0.0, 1.0));
    vec3 glow1 = c_cur1 * (cur1.y * 0.46) + mix(c_cur1, c_accent, 0.45) * (cur1.x * 0.36);

    // 第 2 层（中后景主光带）：Primary -> Accent 交织，宽幅面性弯折
    vec2 cur2 = eval_aurora_curtain(
        p_aur, uv.x, flow * 0.92 + 2.1,
        -0.11, 1.38, 0.18, 0.50, -0.20, 4.7,
        bass, mid, treble, spec_sweep
    );
    vec3 c_cur2_veil = mix(c_primary, c_mid, smoothstep(-0.15, 0.45, p_aur.y));
    vec3 c_cur2_core = mix(c_primary, c_accent, 0.52);
    vec3 glow2 = c_cur2_veil * (cur2.y * 0.58) + c_cur2_core * (cur2.x * 0.64);

    // 第 3 层（中前景强光折叠带）：Secondary -> Primary，最富流动蜿蜒层次
    vec2 cur3 = eval_aurora_curtain(
        p_aur, uv.x, -flow * 1.08 + 5.4,
        -0.19, 1.72, 0.15, 0.42, 0.30, 8.9,
        bass, mid, treble, 1.0 - spec_sweep
    );
    vec3 c_cur3_veil = mix(c_second, c_primary, smoothstep(-0.22, 0.35, p_aur.y));
    vec3 c_cur3_core = mix(c_accent, vec3(1.0), 0.24);
    vec3 glow3 = c_cur3_veil * (cur3.y * 0.62) + mix(c_second, c_cur3_core, 0.65) * (cur3.x * 0.78);

    // 第 4 层（前景灵动极光丝带）：Accent 高亮游走细幕，对中高频最敏感
    vec2 cur4 = eval_aurora_curtain(
        p_aur, uv.x, flow * 1.28 + 9.2,
        -0.27, 2.15, 0.11, 0.30, -0.28, 13.4,
        bass, mid, treble, clamp(spec_sym * 0.85 + 0.15, 0.0, 1.0)
    );
    vec3 c_cur4_veil = mix(c_accent, c_primary, 0.50);
    vec3 c_cur4_core = mix(c_accent, vec3(1.0), 0.38);
    vec3 glow4 = c_cur4_veil * (cur4.y * 0.42) + c_cur4_core * (cur4.x * (0.68 + 0.32 * pulse));

    // 柔和光学叠加（Screen + 柔限幅，强光处通透泛白、不生硬爆白）
    vec3 aurora_sum = (glow1 + glow2 + glow3 + glow4) * (0.94 + 0.24 * pulse + 0.12 * bass);
    // 强光核心的微妙白炽光晕（越亮越通透如真实极光强光脊）
    float lum_aur = dot(aurora_sum, vec3(0.299, 0.587, 0.114));
    vec3 hot_core = mix(c_accent, vec3(1.0), 0.62) * smoothstep(0.62, 1.85, lum_aur) * 0.34;
    vec3 aurora_toned = (aurora_sum + hot_core) / (1.0 + (aurora_sum + hot_core) * 0.42);

    // Screen 方式融入夜空基底
    col = 1.0 - (1.0 - clamp(col, 0.0, 1.0)) * (1.0 - clamp(aurora_toned, 0.0, 1.0));

    // ── 3. 细腻唯美微粒（双层视差星尘，随极光区域与高频轻柔闪耀） ──────
    // 微粒在极光辉光附近略微明亮，在深空处如极淡星尘
    float aurora_presence = clamp(lum_aur * 0.85, 0.0, 1.0);
    float dust_far = particle_layer(
        uv, aspect_scale, t, flow, 13.5, vec2(0.06, -0.10), 3.7, treble, pulse
    );
    float dust_near = particle_layer(
        uv, aspect_scale, t, flow, 8.2, vec2(-0.08, -0.15), 11.3, treble, pulse
    );
    vec3 dust_col_far = mix(c_accent, vec3(1.0), 0.68);
    vec3 dust_col_near = mix(c_primary, vec3(1.0), 0.58);
    col += dust_col_far * dust_far * (0.28 + 0.38 * aurora_presence);
    col += dust_col_near * dust_near * (0.34 + 0.44 * aurora_presence);

    // ── 4. 色彩提纯、电影感柔对比与光学暗角（与流体背景同款审美打磨） ────
    col = clamp(col, 0.0, 1.0);
    float luma = dot(col, vec3(0.299, 0.587, 0.114));
    col = clamp(mix(vec3(luma), col, 1.18), 0.0, 1.0);
    vec3 scurve = col * col * (3.0 - 2.0 * col);
    col = mix(col, scurve, 0.24);

    // 中心聚焦光学暗角（四周微沉、主体通透，保障音乐信息面板清晰）
    vec2 vig_p = (uv - vec2(0.5, 0.48)) * vec2(1.06, 1.14);
    float vig = smoothstep(1.12, 0.22, length(vig_p));
    col *= mix(0.72, 1.04, vig);
    col = clamp(col, 0.0, 1.0);

    // ── 5. 深/浅主题半透明遮罩（保持前景文字锐利可读） ──────────────────
    col = mix(col, u_overlay_color.rgb, u_overlay_color.a);

    // ── 6. 细腻防色带微粒 ───────────────────────────────────────────────
    float grain = (hash21(ivec2(gl_FragCoord.xy)) - 0.5) * (3.0 / 255.0);
    col = clamp(col + grain, 0.0, 1.0);

    fragColor = vec4(col, 1.0);
}
