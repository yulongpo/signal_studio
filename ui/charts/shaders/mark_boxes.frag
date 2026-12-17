#version 440

layout(location = 0) in vec2 local;
layout(location = 1) in vec2 extent;
layout(location = 2) in vec3 tint;
layout(location = 0) out vec4 fragmentColor;

void main()
{
    vec4 distance = abs(vec4(local.y, local.x - extent.x, local.y - extent.y, local.x));
    float phase = clamp(local.x, 0.0, extent.x);
    float edge = distance.x;
    if (distance.y < edge) {
        phase = extent.x + clamp(local.y, 0.0, extent.y);
        edge = distance.y;
    }
    if (distance.z < edge) {
        phase = extent.x + extent.y + clamp(extent.x - local.x, 0.0, extent.x);
        edge = distance.z;
    }
    if (distance.w < edge) {
        phase = 2.0 * extent.x + extent.y + clamp(extent.y - local.y, 0.0, extent.y);
        edge = distance.w;
    }
    bool interior = all(greaterThanEqual(local, vec2(0.0))) && all(lessThanEqual(local, extent));
    float alpha = edge <= 0.5 && mod(phase, 8.0) < 5.0 ? 1.0 : (interior ? 23.0 / 255.0 : 0.0);
    fragmentColor = vec4(tint * alpha, alpha);
}
