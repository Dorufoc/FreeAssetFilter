#version 450

// 极光光谱背景顶点着色器：全屏两个三角形。
// 编译命令：
//   pyside6-qsb --glsl "330" --hlsl "50" -o aurora.vert.qsb aurora.vert
//   pyside6-qsb --glsl "330" --hlsl "50" -o aurora.frag.qsb aurora.frag

layout(location = 0) in vec3 a_position;
layout(location = 0) out vec2 v_uv;

void main()
{
    v_uv = a_position.xy * 0.5 + 0.5;
    gl_Position = vec4(a_position, 1.0);
}
