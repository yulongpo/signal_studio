#version 440

layout(location = 0) in vec2 corner;
layout(location = 1) in vec4 box;
layout(location = 2) in vec3 color;
layout(std140, binding = 0) uniform Viewport {
    vec4 transform;
};
layout(location = 0) out vec2 local;
layout(location = 1) out vec2 extent;
layout(location = 2) out vec3 tint;

void main()
{
    extent = box.zw;
    tint = color;
    local = corner * (extent + 1.0) - 0.5;
    gl_Position = vec4((box.xy + local) * transform.xy + transform.zw, 0.0, 1.0);
}
