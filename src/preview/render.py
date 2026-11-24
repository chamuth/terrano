"""
OpenGL 3.3 renderer for the Real preview (moderngl; no Qt, so tests can use a standalone context).

Passes per frame: sun shadow map (objects and terrain near the focus) -> sky -> terrain (detail and
macro textures over the base colour map, blended by the layer map like BeamNG's terrain shader) ->
instanced shapes (LOD by screen size, generated impostors far away) -> bridge decks -> road decals
(renderPriority order) -> grass -> water, into two HDR targets (post.PostChain), then ambient
occlusion, TAA, auto exposure and tone mapping. Exponential fog with the level's fog density everywhere.

Lighting is physically based (metallic-roughness GGX) in physical units, pre-exposed: the sun's
illuminance (lux) and the sky's luminance (cd/m^2) from the preview Sky, times
post.exposure_scale(EV100). Colour textures are sRGB (sampled linear); normal and data maps are linear.

Asset loading (dae parsing, texture decoding) runs on worker threads; finished assets are uploaded
in render() a few at a time, so the view stays responsive while a big forest streams in.
"""
import concurrent.futures as cf
import math
import time

import moderngl
import numpy as np

from src.preview import camera as cam_mod
from src.preview import lod as lod_mod
from src.preview import post as post_mod
from src.preview.assets import TextureCache, load_shape, material_maps, part_texture
from src.preview.lighting import horizon_shadow, terrain_normals
from src.preview.ribbons import decal_ribbon, decal_patches, meshroad_box, catmull_rom

MAX_MATERIALS = 64
DETAIL_PX = 1024
SHADOW_PX = 4096
IMPOSTOR_TILE = 256
IMPOSTOR_VIEWS = 8
UPLOAD_BUDGET = 0.025        # s of uploads per frame
DATA_PX = 512                # normal and roughness/metallic/AO maps of models and decals
GL_SRGB8 = 0x8C41
GL_SRGB8_ALPHA8 = 0x8C43
# Texture units shared by the lit shaders
UNIT_NRM, UNIT_PACK, UNIT_SHADOW, UNIT_HORIZON, UNIT_TAO = 10, 11, 6, 7, 9
REBUCKET_INTERVAL = 0.08     # s

COMMON = """
const float PI = 3.14159265;
uniform vec3 u_eye;
uniform vec3 u_sun_dir;
uniform vec3 u_sun_rad;        // sun illuminance on a surface facing it (lux, rgb), pre-exposed
uniform vec3 u_sh[9];          // sky + ground irradiance, second-order SH (post.irradiance_sh), pre-exposed
uniform vec3 u_zenith_rad;     // sky radiance (cd/m^2), pre-exposed: for reflections
uniform vec3 u_horizon_rad;
uniform vec3 u_ground_rad;
uniform vec3 u_fog_rad;        // fog in-scattered radiance
uniform float u_fog_density;
uniform mat4 u_light_vp;
uniform sampler2DShadow u_shadow;
uniform sampler2D u_horizon;
uniform sampler2D u_tao;       // terrain sky visibility (large-scale ambient occlusion)
uniform float u_size;
uniform float u_shadow_on;
uniform float u_frame;

uniform float u_fog_base;      // height where the fog has its full density (terrain bottom)
uniform float u_fog_height;    // LevelInfo fogAtmosphereHeight: density falls off by e over this

// Two HDR targets: direct light (+ fog), and ambient light, which the AO pass darkens
layout(location = 0) out vec4 f_color;
layout(location = 1) out vec4 f_ambient;

float fog_amount(vec3 p) {
    // Exponential height fog: integral of density * exp(-(z - base) / H) along the view ray
    float d = length(p - u_eye);
    float a = (u_eye.z - u_fog_base) / u_fog_height;
    float b = (p.z - u_fog_base) / u_fog_height;
    float k = abs(b - a) > 1e-3 ? (exp(-a) - exp(-b)) / (b - a) : exp(-a);
    return clamp(1.0 - exp(-u_fog_density * d * k), 0.0, 1.0);
}

float sun_shadow(vec3 p, vec3 n) {
    // baked terrain shadow: the lowest z here that sees the sun (soft over 1.5 m below it)
    float lit = clamp((p.z - texture(u_horizon, clamp(p.xy / u_size, 0.0, 1.0)).r) / 1.5 + 1.0, 0.0, 1.0);
    if (u_shadow_on > 0.5) {
        vec4 lp = u_light_vp * vec4(p + n * 0.15, 1.0);
        vec3 q = lp.xyz / lp.w * 0.5 + 0.5;
        if (q.x > 0.0 && q.x < 1.0 && q.y > 0.0 && q.y < 1.0 && q.z < 1.0) {
            float s = 0.0;
            vec2 texel = vec2(1.0 / float(textureSize(u_shadow, 0).x));
            for (int i = -1; i <= 1; i++)
                for (int j = -1; j <= 1; j++)
                    s += texture(u_shadow, vec3(q.xy + vec2(i, j) * texel, q.z - 0.0008));
            lit = min(lit, s / 9.0);
        }
    }
    return lit;
}

vec3 sky_rad(vec3 d) {
    // numpy mirror: post.sky_radiance
    float up = d.z;
    if (up < 0.0) return mix(u_horizon_rad, u_ground_rad, clamp(-up * 4.0, 0.0, 1.0));
    return mix(u_horizon_rad, u_zenith_rad, pow(up, 0.55));
}

vec3 irradiance(vec3 n) {
    vec3 e = u_sh[0] * 0.282095 + u_sh[1] * (0.488603 * n.y) + u_sh[2] * (0.488603 * n.z)
           + u_sh[3] * (0.488603 * n.x) + u_sh[4] * (1.092548 * n.x * n.y) + u_sh[5] * (1.092548 * n.y * n.z)
           + u_sh[6] * (0.315392 * (3.0 * n.z * n.z - 1.0)) + u_sh[7] * (1.092548 * n.x * n.z)
           + u_sh[8] * (0.546274 * (n.x * n.x - n.y * n.y));
    return max(e, 0.0);
}

vec2 env_brdf(float rough, float ndv) {
    // Split-sum environment BRDF, analytic fit (Karis 2014)
    const vec4 c0 = vec4(-1.0, -0.0275, -0.572, 0.022);
    const vec4 c1 = vec4(1.0, 0.0425, 1.04, -0.04);
    vec4 r = rough * c0 + c1;
    float a004 = min(r.x * r.x, exp2(-9.28 * ndv)) * r.x + r.y;
    return vec2(-1.04, 1.04) * a004 + r.zw;
}

struct Lit { vec3 direct; vec3 ambient; };

Lit shade(vec3 albedo, vec3 n, vec3 p, float rough, float metal, float ao) {
    // Metallic-roughness PBR: GGX, height-correlated Smith visibility, Schlick Fresnel; sun +
    // sky/ground irradiance and reflections of the sky dome
    rough = clamp(rough, 0.04, 1.0);
    if (!(dot(n, n) > 1e-6)) n = vec3(0.0, 0.0, 1.0);      // degenerate or NaN normal: no NaN pixels
    vec3 v = normalize(u_eye - p);
    float ndv = max(dot(n, v), 1e-3);
    vec3 f0 = mix(vec3(0.04), albedo, metal);
    vec3 diff = albedo * (1.0 - metal);
    float ndl = max(dot(n, u_sun_dir), 0.0);
    float sh = ndl > 0.0 ? sun_shadow(p, n) : 0.0;
    vec3 h = normalize(v + u_sun_dir);
    float ndh = max(dot(n, h), 0.0);
    float a = rough * rough;
    float a2 = a * a;
    float dd = ndh * ndh * (a2 - 1.0) + 1.0;
    float D = a2 / (PI * dd * dd);
    float vis = 0.5 / (ndl * sqrt(ndv * ndv * (1.0 - a2) + a2) + ndv * sqrt(ndl * ndl * (1.0 - a2) + a2) + 1e-5);
    vec3 F = f0 + (1.0 - f0) * pow(1.0 - max(dot(v, h), 0.0), 5.0);
    Lit l;
    l.direct = ((1.0 - F) * diff / PI + D * vis * F) * u_sun_rad * (ndl * sh);
    float occ = ao * texture(u_tao, clamp(p.xy / u_size, 0.0, 1.0)).r;
    vec2 ab = env_brdf(rough, ndv);
    vec3 r = reflect(-v, n);
    vec3 env = mix(sky_rad(r), irradiance(r) / PI, clamp(rough * 1.2, 0.0, 1.0));
    float spec_occ = clamp(pow(ndv + occ, exp2(-16.0 * rough - 1.0)) - 1.0 + occ, 0.0, 1.0);
    l.ambient = diff * irradiance(n) / PI * occ + env * (f0 * ab.x + ab.y) * spec_occ;
    return l;
}

void finish(Lit l, vec3 p, float alpha) {
    float f = fog_amount(p);
    f_color = vec4(l.direct * (1.0 - f) + u_fog_rad * f, alpha);
    f_ambient = vec4(l.ambient * (1.0 - f), alpha);
}

mat3 cotangent_frame(vec3 n, vec3 p, vec2 uv) {
    // Tangent frame from screen-space derivatives (no mesh tangents needed; Schueler 2013)
    vec3 dp1 = dFdx(p), dp2 = dFdy(p);
    vec2 duv1 = dFdx(uv), duv2 = dFdy(uv);
    vec3 dp2perp = cross(dp2, n), dp1perp = cross(n, dp1);
    vec3 t = dp2perp * duv1.x + dp1perp * duv2.x;
    vec3 b = dp2perp * duv1.y + dp1perp * duv2.y;
    float inv = inversesqrt(max(max(dot(t, t), dot(b, b)), 1e-20));
    return mat3(t * inv, b * inv, n);
}

vec3 normal_mapped(vec3 n, vec3 p, vec2 uv, sampler2D map) {
    // BeamNG normal maps: DirectX convention (green down) with v increasing down the image here
    vec3 tn = texture(map, uv).xyz * 2.0 - 1.0;
    vec3 m = cotangent_frame(n, p, uv) * tn;
    return dot(m, m) > 1e-8 ? normalize(m) : n;              // flat-grey texels, degenerate uvs
}

float frame_noise(vec2 px) {
    return fract(52.9829189 * fract(dot(px + u_frame * vec2(5.588238, 3.13), vec2(0.06711056, 0.00583715))));
}
"""

SKY_VS = """
#version 330
in vec2 in_pos;
out vec2 v_ndc;
void main() { v_ndc = in_pos; gl_Position = vec4(in_pos, 0.9999, 1.0); }
"""
SKY_FS = """
#version 330
in vec2 v_ndc;
""" + COMMON + """
uniform mat4 u_inv_vp;
void main() {
    vec4 far = u_inv_vp * vec4(v_ndc, 1.0, 1.0);
    vec3 dir = normalize(far.xyz / far.w - u_eye);
    // Below the horizon (seen from above, past the terrain) the far ground is lost in haze
    vec3 c = dir.z < 0.0 ? mix(u_horizon_rad, u_fog_rad, clamp(-dir.z * 4.0, 0.0, 1.0)) : sky_rad(dir);
    float s = max(dot(dir, u_sun_dir), 0.0);
    // sun disc and its glow, from the sun's illuminance (lux) as a radiance scale
    c += u_sun_rad * (pow(s, 3000.0) * 40.0 + pow(s, 14.0) * 0.02);
    f_color = vec4(c, 1.0);
    f_ambient = vec4(0.0, 0.0, 0.0, 1.0);
}
"""

TERRAIN_VS = """
#version 330
in vec3 in_pos;
uniform mat4 u_vp;
out vec3 v_pos;
void main() { v_pos = in_pos; gl_Position = u_vp * vec4(in_pos, 1.0); }
"""
TERRAIN_FS = """
#version 330
in vec3 v_pos;
""" + COMMON + """
uniform sampler2D u_base;
uniform sampler2D u_rough;
uniform sampler2D u_normals;
uniform usampler2D u_layers;
uniform sampler2DArray u_detail;
uniform sampler2DArray u_detail_nm;
uniform sampler2DArray u_macro;
uniform int u_n;
uniform float u_detail_size[64];
uniform float u_macro_size[64];
uniform vec2 u_detail_str[64];
uniform vec2 u_macro_str[64];
uniform vec2 u_normal_str[64];
uniform vec4 u_detail_dist[64];
uniform vec4 u_macro_dist[64];
uniform float u_has_detail;

float band(vec4 d, float x) {
    float a = d.y > d.x ? smoothstep(d.x, d.y, x) : 1.0;
    float b = d.w > d.z ? 1.0 - smoothstep(d.z, d.w, x) : 1.0;
    return a * b;
}

void main() {
    vec2 uv = clamp(v_pos.xy / u_size, 0.0, 1.0);
    vec3 n = normalize(texture(u_normals, uv).xyz);
    vec3 base = texture(u_base, uv).rgb;
    float rough = texture(u_rough, uv).r;
    float dist = length(u_eye - v_pos);
    vec3 mod_c = vec3(0.0);
    vec3 nd = vec3(0.0);
    if (u_has_detail > 0.5) {
        // Bilinear weights over the 4 nearest layer-map cells: soft material edges like the game
        vec2 g = uv * float(u_n - 1);
        ivec2 i0 = ivec2(floor(g));
        vec2 f = fract(g);
        float wsum = 0.0;
        for (int k = 0; k < 4; k++) {
            ivec2 o = ivec2(k & 1, k >> 1);
            ivec2 cell = clamp(i0 + o, ivec2(0), ivec2(u_n - 1));
            float w = (o.x == 1 ? f.x : 1.0 - f.x) * (o.y == 1 ? f.y : 1.0 - f.y);
            int m = int(texelFetch(u_layers, cell, 0).r);
            float t = clamp(dist / max(u_detail_dist[m].w, 1.0), 0.0, 1.0);
            float ds = mix(u_detail_str[m].x, u_detail_str[m].y, t) * band(u_detail_dist[m], dist);
            float tm = clamp(dist / max(u_macro_dist[m].w, 1.0), 0.0, 1.0);
            float ms = mix(u_macro_str[m].x, u_macro_str[m].y, tm) * band(u_macro_dist[m], dist);
            vec3 d = texture(u_detail, vec3(v_pos.xy / u_detail_size[m], float(m))).rgb;
            vec3 mc = texture(u_macro, vec3(v_pos.xy / u_macro_size[m], float(m))).rgb;
            // Detail and macro maps are neutral-grey overlays on the base colour
            vec3 c = (1.0 + (d - 0.5) * 2.0 * ds) * (1.0 + (mc - 0.5) * 2.0 * ms);
            mod_c += w * c;
            vec3 tn = texture(u_detail_nm, vec3(v_pos.xy / u_detail_size[m], float(m))).xyz * 2.0 - 1.0;
            float ns = mix(u_normal_str[m].x, u_normal_str[m].y, t) * band(u_detail_dist[m], dist);
            nd += w * vec3(tn.xy * ns, 0.0);
            wsum += w;
        }
        mod_c /= max(wsum, 1e-4);
    } else {
        mod_c = vec3(1.0);
    }
    vec3 tx = normalize(vec3(1.0, 0.0, -n.x / max(n.z, 0.2)));
    vec3 ty = normalize(cross(n, tx));
    n = normalize(n + tx * nd.x + ty * nd.y);
    // The base map is sampled linear (sRGB texture); the overlays were authored on sRGB colours
    vec3 albedo = clamp(base * pow(max(mod_c, 0.0), vec3(2.2)), 0.0, 1.0);
    finish(shade(albedo, n, v_pos, rough, 0.0, 1.0), v_pos, 1.0);
}
"""

SHAPE_VS = """
#version 330
in vec3 in_pos;
in vec3 in_nrm;
in vec2 in_uv;
in vec3 i_c0;
in vec3 i_c1;
in vec3 i_c2;
in vec3 i_pos;
uniform mat4 u_vp;
out vec3 v_pos;
out vec3 v_nrm;
out vec2 v_uv;
void main() {
    vec3 p = i_c0 * in_pos.x + i_c1 * in_pos.y + i_c2 * in_pos.z + i_pos;
    vec3 s = vec3(dot(i_c0, i_c0), dot(i_c1, i_c1), dot(i_c2, i_c2));
    v_nrm = normalize(i_c0 * in_nrm.x / s.x + i_c1 * in_nrm.y / s.y + i_c2 * in_nrm.z / s.z);
    v_pos = p;
    v_uv = in_uv;
    gl_Position = u_vp * vec4(p, 1.0);
}
"""
SHAPE_FS = """
#version 330
in vec3 v_pos;
in vec3 v_nrm;
in vec2 v_uv;
""" + COMMON + """
uniform sampler2D u_tex;
uniform sampler2D u_nrm;
uniform sampler2D u_pack;      // r roughness, g metallic, b ambient occlusion
uniform vec4 u_factor;
uniform float u_alpha_ref;
uniform float u_textured;
uniform float u_has_nrm;
uniform float u_has_pack;
uniform vec2 u_rm;             // roughness, metallic without a data map
void main() {
    vec4 t = u_textured > 0.5 ? texture(u_tex, v_uv) : vec4(1.0);
    vec4 c = t * u_factor;
    if (c.a < u_alpha_ref) discard;
    vec3 n = normalize(v_nrm);
    if (!gl_FrontFacing) n = -n;
    if (u_has_nrm > 0.5) n = normal_mapped(n, v_pos, v_uv, u_nrm);
    vec3 pk = u_has_pack > 0.5 ? texture(u_pack, v_uv).rgb : vec3(u_rm, 1.0);
    finish(shade(c.rgb, n, v_pos, pk.r, pk.g, pk.b), v_pos, 1.0);
}
"""
DEPTH_SHAPE_FS = """
#version 330
in vec3 v_pos;
in vec3 v_nrm;
in vec2 v_uv;
uniform sampler2D u_tex;
uniform vec4 u_factor;
uniform float u_alpha_ref;
uniform float u_textured;
void main() {
    vec4 t = u_textured > 0.5 ? texture(u_tex, v_uv) : vec4(1.0);
    if (t.a * u_factor.a < u_alpha_ref) discard;
}
"""

# Impostor bake: model space, orthographic side view; writes albedo + normal in the view frame
BAKE_VS = """
#version 330
in vec3 in_pos;
in vec3 in_nrm;
in vec2 in_uv;
uniform mat4 u_mvp;
uniform mat3 u_rot;
out vec3 v_nrm;
out vec2 v_uv;
void main() { v_nrm = u_rot * in_nrm; v_uv = in_uv; gl_Position = u_mvp * vec4(in_pos, 1.0); }
"""
BAKE_FS = """
#version 330
in vec3 v_nrm;
in vec2 v_uv;
layout(location = 0) out vec4 f_albedo;
layout(location = 1) out vec4 f_normal;
uniform sampler2D u_tex;
uniform vec4 u_factor;
uniform float u_alpha_ref;
uniform float u_textured;
void main() {
    vec4 t = u_textured > 0.5 ? texture(u_tex, v_uv) : vec4(1.0);
    vec4 c = t * u_factor;
    if (c.a < u_alpha_ref) discard;
    vec3 n = normalize(v_nrm);
    if (!gl_FrontFacing) n = -n;
    f_albedo = vec4(sqrt(c.rgb), 1.0);       // linear albedo, square-root encoded for 8 bits
    f_normal = vec4(n * 0.5 + 0.5, 1.0);
}
"""

IMPOSTOR_VS = """
#version 330
in vec2 in_corner;
in vec3 i_pos;
in vec4 i_info;      // half width, height, z min (scaled), model yaw
uniform mat4 u_vp;
uniform vec3 u_view_from;
uniform float u_views;
out vec2 v_uv;
out vec3 v_pos;
out vec3 v_right;
out vec3 v_to;
void main() {
    vec3 to = u_view_from - i_pos;
    to.z = 0.0;
    to = length(to) > 1e-4 ? normalize(to) : vec3(0.0, 1.0, 0.0);
    vec3 right = vec3(to.y, -to.x, 0.0);
    // Pick the baked view nearest to the direction the instance is seen from (in model space)
    float ang = atan(to.y, to.x) - i_info.w;
    float step = 6.28318530718 / u_views;
    float k = mod(floor(ang / step + 0.5), u_views);
    vec3 p = i_pos + right * (in_corner.x * i_info.x) + vec3(0.0, 0.0, i_info.z + in_corner.y * i_info.y);
    v_uv = vec2((k + 0.5 + in_corner.x * 0.5) / u_views, in_corner.y);   // FBO texture: v=0 at the bottom
    v_pos = p;
    v_right = right;
    v_to = to;
    gl_Position = u_vp * vec4(p, 1.0);
}
"""
IMPOSTOR_FS = """
#version 330
in vec2 v_uv;
in vec3 v_pos;
in vec3 v_right;
in vec3 v_to;
""" + COMMON + """
uniform sampler2D u_albedo;
uniform sampler2D u_normal;
uniform float u_depth_only;
void main() {
    vec4 a = texture(u_albedo, v_uv);
    if (a.a < 0.35) discard;
    if (u_depth_only > 0.5) return;
    vec3 nv = texture(u_normal, v_uv).xyz * 2.0 - 1.0;     // x right, y towards the viewer, z up
    vec3 n = normalize(v_right * nv.x + v_to * nv.y + vec3(0.0, 0.0, 1.0) * nv.z);
    finish(shade(a.rgb * a.rgb, n, v_pos, 0.85, 0.0, 1.0), v_pos, 1.0);
}
"""

DECAL_VS = """
#version 330
in vec3 in_pos;
in vec2 in_uv;
in float in_alpha;
uniform mat4 u_vp;
uniform vec3 u_eye;
out vec3 v_pos;
out vec2 v_uv;
out float v_alpha;
void main() {
    v_pos = in_pos; v_uv = in_uv; v_alpha = in_alpha;
    // Pull the decal towards the viewer (more far away, where depth precision is coarse) so it
    // stays above the terrain triangles it is draped over without lifting it visibly
    vec3 to_eye = u_eye - in_pos;
    float d = length(to_eye);
    vec3 p = in_pos + to_eye / max(d, 1e-3) * min(0.04 + 0.002 * d, 0.5 * d);
    gl_Position = u_vp * vec4(p, 1.0);
}
"""
DECAL_FS = """
#version 330
in vec3 v_pos;
in vec2 v_uv;
in float v_alpha;
""" + COMMON + """
uniform sampler2D u_tex;
uniform sampler2D u_normals;
uniform sampler2D u_nrm;
uniform sampler2D u_pack;
uniform vec4 u_factor;
uniform float u_textured;
uniform float u_flat_normal;
uniform float u_has_nrm;
uniform float u_has_pack;
void main() {
    vec4 t = u_textured > 0.5 ? texture(u_tex, v_uv) : vec4(0.1, 0.1, 0.1, 1.0);
    vec4 c = t * u_factor;
    float a = clamp(c.a * v_alpha, 0.0, 1.0);
    if (a < 0.01) discard;
    vec3 n = u_flat_normal > 0.5 ? vec3(0.0, 0.0, 1.0)
                                 : normalize(texture(u_normals, clamp(v_pos.xy / u_size, 0.0, 1.0)).xyz);
    if (u_has_nrm > 0.5) n = normal_mapped(n, v_pos, v_uv, u_nrm);
    vec3 pk = u_has_pack > 0.5 ? texture(u_pack, v_uv).rgb : vec3(0.7, 0.0, 1.0);
    finish(shade(c.rgb, n, v_pos, pk.r, pk.g, pk.b), v_pos, a);
}
"""

MESH_VS = """
#version 330
in vec3 in_pos;
in vec3 in_nrm;
in vec2 in_uv;
uniform mat4 u_vp;
out vec3 v_pos;
out vec3 v_nrm;
out vec2 v_uv;
void main() { v_pos = in_pos; v_nrm = in_nrm; v_uv = in_uv; gl_Position = u_vp * vec4(in_pos, 1.0); }
"""

WATER_VS = """
#version 330
in vec3 in_pos;
uniform mat4 u_vp;
out vec3 v_pos;
void main() { v_pos = in_pos; gl_Position = u_vp * vec4(in_pos, 1.0); }
"""
WATER_FS = """
#version 330
in vec3 v_pos;
""" + COMMON + """
uniform sampler2D u_heights;     // terrain height (R32F)
uniform vec3 u_water_color;      // linear albedo of the water body
uniform float u_time;
void main() {
    vec2 p = v_pos.xy;
    float t = u_time;
    vec2 g = vec2(0.0);
    g += 0.020 * vec2(0.8, 0.6) * cos(dot(p, vec2(0.8, 0.6)) * 0.9 + t * 1.3);
    g += 0.015 * vec2(-0.5, 0.86) * cos(dot(p, vec2(-0.5, 0.86)) * 1.7 + t * 1.9);
    g += 0.010 * vec2(0.3, -0.95) * cos(dot(p, vec2(0.3, -0.95)) * 3.1 + t * 2.6);
    vec3 n = normalize(vec3(-g, 1.0));
    vec3 v = normalize(u_eye - v_pos);
    float ndv = max(dot(n, v), 1e-3);
    float fres = 0.02 + 0.98 * pow(1.0 - ndv, 5.0);
    float ground = texture(u_heights, clamp(v_pos.xy / u_size, 0.0, 1.0)).r;
    float depth = max(v_pos.z - ground, 0.0);
    float clarity = exp(-depth * 0.35);
    float sh = sun_shadow(v_pos, vec3(0.0, 0.0, 1.0));
    vec3 e = irradiance(vec3(0.0, 0.0, 1.0)) + u_sun_rad * max(u_sun_dir.z, 0.0) * sh;
    vec3 body = mix(u_water_color, u_water_color * 1.6 + 0.02, clarity * 0.5) * e / PI;
    vec3 r = reflect(-v, n);
    r.z = max(r.z, 0.02);
    vec3 refl = sky_rad(normalize(r));
    // sun glints: GGX with a small roughness
    vec3 h = normalize(v + u_sun_dir);
    float ndl = max(dot(n, u_sun_dir), 0.0);
    float a2 = 0.0016;
    float dd = max(dot(n, h), 0.0);
    dd = dd * dd * (a2 - 1.0) + 1.0;
    float D = a2 / (PI * dd * dd);
    float vis = 0.5 / (ndl * sqrt(ndv * ndv * (1.0 - a2) + a2) + ndv * sqrt(ndl * ndl * (1.0 - a2) + a2) + 1e-5);
    vec3 spec = D * vis * fres * u_sun_rad * ndl * sh;
    vec3 c = body * (1.0 - fres) + refl * fres + spec;
    float alpha = clamp(1.0 - clarity * 0.85 + fres * 0.6, 0.15, 0.95);
    float f = fog_amount(v_pos);
    f_color = vec4(c * (1.0 - f) + u_fog_rad * f, alpha);
    f_ambient = vec4(0.0, 0.0, 0.0, alpha);
}
"""

GRASS_VS = """
#version 330
in vec2 in_corner;
in vec3 i_pos;
in vec2 i_size;
in vec4 i_uv;
uniform mat4 u_vp;
out vec2 v_uv;
out vec3 v_pos;
out float v_dist;
void main() {
    vec3 to = u_eye_g - i_pos;
    to.z = 0.0;
    to = length(to) > 1e-4 ? normalize(to) : vec3(0.0, 1.0, 0.0);
    vec3 right = vec3(to.y, -to.x, 0.0);
    vec3 p = i_pos + right * (in_corner.x * i_size.x * 0.5) + vec3(0.0, 0.0, in_corner.y * i_size.y);
    v_uv = vec2(i_uv.x + (in_corner.x * 0.5 + 0.5) * i_uv.z, i_uv.y + (1.0 - in_corner.y) * i_uv.w);
    v_pos = p;
    v_dist = length(u_eye_g - i_pos);
    gl_Position = u_vp * vec4(p, 1.0);
}
""".replace("uniform mat4 u_vp;", "uniform mat4 u_vp;\nuniform vec3 u_eye_g;")
GRASS_FS = """
#version 330
in vec2 v_uv;
in vec3 v_pos;
in float v_dist;
""" + COMMON + """
uniform sampler2D u_tex;
uniform sampler2D u_normals;
uniform float u_fade;
uniform float u_radius;
uniform float u_alpha_ref;
void main() {
    vec4 t = texture(u_tex, v_uv);
    // dissolve between the fade start and the radius (dithered like the game; varies per frame for TAA)
    float keep = 1.0 - smoothstep(u_fade, u_radius, v_dist);
    if (t.a < u_alpha_ref || frame_noise(floor(gl_FragCoord.xy)) > keep) discard;
    vec3 n = normalize(texture(u_normals, clamp(v_pos.xy / u_size, 0.0, 1.0)).xyz);
    finish(shade(t.rgb, normalize(n + vec3(0.0, 0.0, 0.6)), v_pos, 0.9, 0.0, 1.0), v_pos, 1.0);
}
"""

TERRAIN_DEPTH_FS = "#version 330\nin vec3 v_pos;\nvoid main() {}\n"


def _f4(a):
    return np.ascontiguousarray(a, dtype="f4").tobytes()


def _mat(m):
    return np.ascontiguousarray(np.asarray(m, np.float64).T, dtype="f4").tobytes()


def _average_part_color(textures):
    """Mean sRGB colour (0..1, RGBA tuple) of the opaque texels of a shape's textured parts, or None."""
    acc, n = np.zeros(3), 0
    for row in textures:
        for _mm, rgba in row:
            if rgba is None:
                continue
            a = np.asarray(rgba)[::4, ::4].reshape(-1, 4)
            a = a[a[:, 3] >= 128]
            if len(a):
                acc += a[:, :3].astype(np.float64).sum(0) / 255.0
                n += len(a)
    if not n:
        return None
    return tuple(float(v) for v in acc / n) + (1.0,)


def _set(prog, name, value):
    """Set a uniform if the program uses it (GLSL drops unused ones)."""
    if name not in prog:
        return
    u = prog[name]
    if isinstance(value, (bytes, bytearray)):
        u.write(value)
    else:
        u.value = value


class _Shape:
    """
    GPU resources of one shape: per LOD its mesh parts (vbo, material, texture), and per LOD in use
    an instance buffer with VAOs (filled when the LOD buckets change, drawn every frame).
    """

    def __init__(self, data):
        self.data = data
        self.lods = []              # [(detail size, [part dict])]
        self.levels = {}            # level -> {"buf", "cap", "n", "vaos": [(part, vao, depth vao)]}
        self.impostor = None        # {"albedo", "normal", "half", "z0", "h", "buf", "cap", "n", "vao"}


class Renderer:
    def __init__(self, ctx, catalog=None):
        self.ctx = ctx
        self.catalog = catalog
        self.textures = TextureCache(catalog.vfs) if catalog is not None else None
        self.pool = cf.ThreadPoolExecutor(max_workers=3, thread_name_prefix="preview-assets")
        # Normal and roughness/metallic/AO maps load after the colour textures, on their own threads
        # (models show up as fast as without them); grass scattering never waits behind assets
        self.data_pool = cf.ThreadPoolExecutor(max_workers=2, thread_name_prefix="preview-data")
        self.grass_pool = cf.ThreadPoolExecutor(max_workers=1, thread_name_prefix="preview-grass")
        self.scene = None
        self._jobs = {}                 # key -> Future
        self._shapes = {}               # ref -> _Shape
        self.shape_sources = {}         # ref -> callable() -> ShapeData: shapes made in memory, not the catalog
        self._gltex = {}                # texture key -> moderngl.Texture
        self._decal_batches = []        # [(vao, vbo, ibo, material maps key, textured, flat)]
        self._decks = []
        self._water = []
        self._grass_batches = []
        self._grass_key = None
        self._grass_eye = None
        self._buckets = {}
        self._bucket_state = None
        self._bucket_time = 0.0
        self._moved_refs = set()       # shapes whose instance rows move_lot changed since the last bucketing
        self._terrain = None
        self._time0 = time.time()
        self.stats = {}
        self.show = {"terrain": True, "roads": True, "objects": True, "water": True, "grass": True,
                     "shadows": True}
        # Image settings (post.PostChain): tone mapper, auto exposure, compensation (EV), AO, TAA
        self.settings = {"tonemap": "GT7", "auto_exposure": True, "ev": 0.0, "ao": True, "taa": True}
        self._build_programs()
        self.post = post_mod.PostChain(self.ctx, self._vao)
        self._view_state = None
        self._settle = 0
        self._adapt_until = 0.0
        self._last_frame = None
        self._sky_key = None
        self._quad = self.ctx.buffer(_f4([-1, -1, 3, -1, -1, 3]))
        self._sky_vao = self._vao(self.p_sky, [(self._quad, "2f", "in_pos")])
        corners = np.array([[-1, 0], [1, 0], [1, 1], [-1, 0], [1, 1], [-1, 1]], "f4")
        self._corners = self.ctx.buffer(_f4(corners))
        self.shadow_tex = self.ctx.depth_texture((SHADOW_PX, SHADOW_PX))
        self.shadow_tex.compare_func = "<="
        self.shadow_tex.repeat_x = self.shadow_tex.repeat_y = False
        self.shadow_fbo = self.ctx.framebuffer(depth_attachment=self.shadow_tex)
        self._white = self.ctx.texture((1, 1), 4, bytes([255, 255, 255, 255]))
        self._horizon = self.ctx.texture((1, 1), 1, _f4([-1e6]), dtype="f4")   # shadow height: none
        self._tao = self.ctx.texture((1, 1), 1, _f4([1.0]), dtype="f4")         # terrain AO: open sky
        self._light_vp = np.eye(4)
        self._fog_base = 0.0

    # -- setup -------------------------------------------------------------------------------
    def _build_programs(self):
        c = self.ctx
        self.p_sky = c.program(vertex_shader=SKY_VS, fragment_shader=SKY_FS)
        self.p_terrain = c.program(vertex_shader=TERRAIN_VS, fragment_shader=TERRAIN_FS)
        self.p_terrain_depth = c.program(vertex_shader=TERRAIN_VS, fragment_shader=TERRAIN_DEPTH_FS)
        self.p_shape = c.program(vertex_shader=SHAPE_VS, fragment_shader=SHAPE_FS)
        self.p_shape_depth = c.program(vertex_shader=SHAPE_VS, fragment_shader=DEPTH_SHAPE_FS)
        self.p_bake = c.program(vertex_shader=BAKE_VS, fragment_shader=BAKE_FS)
        self.p_impostor = c.program(vertex_shader=IMPOSTOR_VS, fragment_shader=IMPOSTOR_FS)
        self.p_decal = c.program(vertex_shader=DECAL_VS, fragment_shader=DECAL_FS)
        self.p_mesh = c.program(vertex_shader=MESH_VS, fragment_shader=SHAPE_FS)
        self.p_water = c.program(vertex_shader=WATER_VS, fragment_shader=WATER_FS)
        self.p_grass = c.program(vertex_shader=GRASS_VS, fragment_shader=GRASS_FS)

    def _vao(self, prog, content, **kw):
        """A vertex array that tolerates attributes the program optimised away (depth-only passes)."""
        return self.ctx.vertex_array(prog, content, skip_errors=True, **kw)

    def release(self):
        for pool in (self.pool, self.data_pool, self.grass_pool):
            pool.shutdown(wait=False, cancel_futures=True)
        self.post.release()

    @property
    def settling(self):
        """True while TAA converges or the exposure adapts after the view stopped changing (keep
        drawing frames)."""
        return self._settle > 0 or time.time() < self._adapt_until

    @property
    def busy(self):
        grass = getattr(self, "_grass_job", None)
        return (grass is not None) or any(not f.done() or not getattr(f, "_uploaded", False)
                                          for f in self._jobs.values())

    def _job(self, key, fn, *args, pool=None):
        if key not in self._jobs:
            self._jobs[key] = (pool or self.pool).submit(fn, *args)
        return self._jobs[key]

    # -- textures ----------------------------------------------------------------------------
    def _texture(self, rgba, key, mipmaps=True, srgb=True):
        """Upload an RGBA uint8 image once per key: colour as sRGB (sampled linear), data as is."""
        tex = self._gltex.get(key)
        if tex is None and rgba is not None:
            h, w = rgba.shape[:2]
            tex = self.ctx.texture((w, h), 4, np.ascontiguousarray(rgba, np.uint8).tobytes(),
                                   internal_format=GL_SRGB8_ALPHA8 if srgb else None)
            if mipmaps:
                tex.build_mipmaps()
                tex.filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
                tex.anisotropy = 8.0
            self._gltex[key] = tex
        return tex

    def _material_job(self, name, level=None, extra=None):
        """Future -> (MaterialMaps, colour rgba or None); its data maps follow as a ("matd", ...) job."""
        def work():
            mm = extra if extra is not None else material_maps(self.catalog, name, level)
            rgba = self.textures.rgba(mm.color, mm.opacity) if (self.textures and mm.color) else None
            return mm, rgba
        return self._job(("mat", name, level, id(extra) if extra is not None else None), work)

    # -- scene -------------------------------------------------------------------------------
    def set_scene(self, scene):
        """Take a new PreviewScene; parts with unchanged keys keep their GPU resources."""
        old = self.scene
        self.scene = scene
        self._set_sky(scene.sky)
        self.post.history_valid = False
        changed = lambda part: old is None or old.keys.get(part) != scene.keys.get(part)  # noqa: E731
        if changed("terrain") or self._terrain is None:
            self._upload_terrain(scene.terrain, scene.sky)
            self._grass_key = None
        elif old.sky != scene.sky:
            self._bake_horizon(scene.terrain, scene.sky)
        if changed("terrain") or changed("roads") or changed("ground_decals") or changed("bridges"):
            self._upload_roads(scene)
        if changed("terrain") or changed("water"):
            self._upload_water(scene)
        if changed("terrain") or changed("grass"):
            self._grass_key = None
        if self.catalog is not None:
            for cover in scene.grass:
                if cover.get("material"):
                    self._material_job(cover["material"])
        for inst in scene.instances:
            if inst.ref not in self._shapes and (self.catalog is not None or inst.ref in self.shape_sources):
                self._job(("shape", inst.ref), self._load_shape_job, inst.ref)
        self._prepare_instances(scene)
        self._bucket_state = None

    def _set_sky(self, sky):
        """Physical sky light: radiance terms, irradiance SH and the preset's exposure (cached per sky)."""
        key = repr(sky)
        if key == self._sky_key:
            return
        self._sky_key = key
        self._sky_terms = post_mod.sky_terms(sky)
        self._sky_sh = post_mod.irradiance_sh(self._sky_terms)
        self.ev_pre = post_mod.preset_ev(sky)
        self.post.ev_valid = False

    def _data_maps(self, mm):
        """(normal rgba, roughness/metallic/AO pack) of a material, arrays or None (data-pool thread)."""
        if self.textures is None or mm is None:
            return None, None
        nrm = self.textures.normal(mm.normal, DATA_PX) if mm.normal else None
        return nrm, self.textures.pack(mm, DATA_PX)

    def _load_shape_job(self, ref):
        src = self.shape_sources.get(ref)
        data = src() if src is not None else load_shape(self.catalog, ref)
        tex = []
        for d, groups in data.lods:
            row = []
            for g in groups:
                mm = part_texture(self.catalog, data, g)
                rgba = self.textures.rgba(mm.color, mm.opacity, 512 if d != data.sizes[0] else None) \
                    if mm.color and self.textures is not None else None
                row.append((mm, rgba))
            tex.append(row)
        # Untextured parts of lower LODs (`lod_vertcol` on stock rocks: colour in the vertex colours, which
        # the preview doesn't read) would show the dae's effect colour, often white: give them the average
        # colour of the shape's textured parts instead.
        if any(rgba is None for row in tex for _mm, rgba in row):
            avg = _average_part_color(tex)
            if avg is not None:
                for (_d, groups), row in zip(data.lods, tex):
                    for g, (_mm, rgba) in zip(groups, row):
                        if rgba is None:
                            g.color = avg
        return data, tex

    def _prepare_instances(self, scene):
        """Per instance set: (pos (n, 3), c0, c1, c2 (n, 3) model axes x scale, yaw, scale) float32."""
        self._inst = []
        for inst in scene.instances:
            rot = inst.rot.reshape(-1, 3, 3)
            sc = inst.scale
            c0 = rot[:, 0, :] * sc[:, 0:1]
            c1 = rot[:, 1, :] * sc[:, 1:2]
            c2 = rot[:, 2, :] * sc[:, 2:3]
            data = np.hstack([c0, c1, c2, inst.pos]).astype("f4")
            yaw = np.arctan2(rot[:, 0, 1], rot[:, 0, 0]).astype("f4")
            self._inst.append((inst, data, yaw, sc.max(axis=1)))

    def move_lot(self, rows, pos, R, scale):
        """
        Move one lot's objects in place (a prop being dragged): `rows` from PreviewScene.lot_rows,
        pos / R = exporters.buildings.lot_world of the moved lot. Only the instance rows change; they are
        re-bucketed on the next frame. Nothing is rebuilt.
        """
        from src.exporters.buildings import lot_instance_row
        inst_list = getattr(self, "_inst", [])
        for k, row, pp, pr, ps in rows:
            if k >= len(inst_list):
                continue
            inst, data, yaw, sc = inst_list[k]
            p, rot, s = lot_instance_row(pos, R, scale, pp, pr, ps)
            inst.pos[row], inst.rot[row], inst.scale[row] = p, rot, s
            r = rot.reshape(3, 3)
            data[row, 0:3] = r[0] * s[0]
            data[row, 3:6] = r[1] * s[1]
            data[row, 6:9] = r[2] * s[2]
            data[row, 9:12] = p
            yaw[row] = np.arctan2(r[0, 1], r[0, 0])
            sc[row] = s.max()
            self._moved_refs.add(inst.ref)

    # -- terrain -----------------------------------------------------------------------------
    def _upload_terrain(self, t, sky):
        c = self.ctx
        if self._terrain is not None:
            for r in self._terrain.values():
                if hasattr(r, "release"):
                    r.release()
        n = t.n
        cell = t.size / (n - 1)
        xs = np.arange(n, dtype="f4") * cell
        X, Y = np.meshgrid(xs, xs)
        pos = np.dstack([X, Y, t.heights]).reshape(-1, 3)
        r, cc = np.meshgrid(np.arange(n - 1), np.arange(n - 1), indexing="ij")
        i0 = (r * n + cc).ravel().astype("u4")
        idx = np.vstack([np.column_stack([i0, i0 + 1, i0 + n + 1]), np.column_stack([i0, i0 + n + 1, i0 + n])])
        vbo = c.buffer(_f4(pos))
        ibo = c.buffer(np.ascontiguousarray(idx, "u4").tobytes())
        res = {"vbo": vbo, "ibo": ibo,
               "vao": self._vao(self.p_terrain, [(vbo, "3f", "in_pos")], index_buffer=ibo),
               "vao_depth": self._vao(self.p_terrain_depth, [(vbo, "3f", "in_pos")], index_buffer=ibo)}
        nrm = terrain_normals(t.heights, t.size)
        res["normals"] = c.texture((n, n), 3, _f4(nrm), dtype="f4")
        res["heights"] = c.texture((n, n), 1, _f4(t.heights), dtype="f4")
        b = np.ascontiguousarray(t.base_rgb, np.uint8)
        res["base"] = c.texture((b.shape[1], b.shape[0]), 3, b.tobytes(), internal_format=GL_SRGB8)
        res["base"].build_mipmaps()
        res["base"].filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
        rr = np.ascontiguousarray(t.base_rough, np.uint8)
        res["rough"] = c.texture((rr.shape[1], rr.shape[0]), 1, rr.tobytes())
        lay = np.ascontiguousarray(t.layers, np.uint8)
        nl = lay.shape[0]                    # the layer map may be finer than the mesh
        res["layers_n"] = nl
        res["layers"] = c.texture((nl, nl), 1, lay.tobytes(), dtype="u1")
        res["layers"].filter = (moderngl.NEAREST, moderngl.NEAREST)
        for k in ("normals", "heights", "rough"):
            res[k].repeat_x = res[k].repeat_y = False
        res["detail"] = None
        res["n"] = n
        if getattr(t, "ao", None) is not None:
            a = np.ascontiguousarray(t.ao, np.float32)
            if self._tao is not None:
                self._tao.release()
            self._tao = c.texture((a.shape[1], a.shape[0]), 1, a.tobytes(), dtype="f4")
            self._tao.repeat_x = self._tao.repeat_y = False
        self._terrain = res
        self._fog_base = float(np.percentile(t.heights, 5))
        self._bake_horizon(t, sky)
        if self.catalog is not None:
            self._jobs.pop(("terrain_detail",), None)
            self._job(("terrain_detail",), self._terrain_detail_job, t.materials)

    def _bake_horizon(self, t, sky):
        h = horizon_shadow(t.heights, t.size, sky.sun_dir)
        if self._horizon is not None:
            self._horizon.release()
        self._horizon = self.ctx.texture((h.shape[1], h.shape[0]), 1, _f4(h), dtype="f4")
        self._horizon.repeat_x = self._horizon.repeat_y = False

    def _terrain_detail_job(self, materials):
        """Detail albedo / normal and macro maps of every terrain material, resized to one size."""
        from src.assets.textures import load_texture
        from PIL import Image
        m = len(materials)
        out = {}
        for key, attr, fill in (("detail", "detail", (128, 128, 128, 255)),
                                ("detail_nm", "detail_normal", (128, 128, 255, 255)),
                                ("macro", "macro", (128, 128, 128, 255))):
            px = DETAIL_PX if key != "macro" else 512
            arr = np.empty((m, px, px, 4), np.uint8)
            for i, tm in enumerate(materials):
                img = load_texture(self.catalog.vfs, getattr(tm, attr), px) if getattr(tm, attr) else None
                if img is None:
                    arr[i] = fill
                    continue
                img = img.convert("RGBA").resize((px, px), Image.Resampling.BILINEAR)
                a = np.asarray(img)
                if key != "detail_nm":
                    # neutral-grey overlays: centre on 0.5 so the base colour carries the hue
                    lum = a[..., :3].astype(np.float32)
                    lum = lum - lum.reshape(-1, 3).mean(0) + 128.0
                    a = np.dstack([np.clip(lum, 0, 255).astype(np.uint8), a[..., 3]])
                arr[i] = a
            out[key] = arr
        return out

    def _upload_terrain_detail(self, arrays):
        for key, arr in arrays.items():
            m, px = arr.shape[0], arr.shape[1]
            tex = self.ctx.texture_array((px, px, m), 4, np.ascontiguousarray(arr).tobytes())
            tex.build_mipmaps()
            tex.filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
            tex.anisotropy = 8.0
            if self._terrain.get(key) is not None:
                self._terrain[key].release()
            self._terrain[key] = tex
        self._terrain["detail_ready"] = True

    # -- roads -------------------------------------------------------------------------------
    def _upload_roads(self, scene):
        for b in self._decal_batches:
            for r in b[:3]:
                r.release()
        for d in self._decks:
            for r in d[:3]:
                r.release()
        self._decal_batches, self._decks = [], []
        t = scene.terrain
        # Merge consecutive decals with the same material and priority into one draw
        runs = []
        for d in scene.decals:
            key = (d.get("material", ""), int(d.get("renderPriority", 10)), bool(d.get("overObjects")),
                   d.get("class") == "DecalInstance")
            if runs and runs[-1][0] == key:
                runs[-1][1].append(d)
            else:
                runs.append((key, [d]))
        for (mat, _prio, over, inst), decals in runs:
            P, U, A, I, off = [], [], [], [], 0
            ribs = decal_patches(decals, t.heights_xy) if inst else                 (decal_ribbon(d, None if over else t.heights_xy) for d in decals)
            for rib in ribs:
                if rib is None:
                    continue
                P.append(rib.positions), U.append(rib.uvs), A.append(rib.alpha), I.append(rib.indices + off)
                off += len(rib.positions)
            if not P:
                continue
            data = np.hstack([np.vstack(P), np.vstack(U), np.concatenate(A)[:, None]]).astype("f4")
            vbo = self.ctx.buffer(data.tobytes())
            ibo = self.ctx.buffer(np.vstack(I).astype("u4").tobytes())
            vao = self._vao(self.p_decal, [(vbo, "3f 2f 1f", "in_pos", "in_uv", "in_alpha")],
                                        index_buffer=ibo)
            if self.catalog is not None:
                self._material_job(mat)
            self._decal_batches.append((vbo, ibo, vao, mat, over))
        for deck in scene.meshroads:
            box = meshroad_box(deck)
            if box is None:
                continue
            for surf, matkey in (("top", "topMaterial"), ("side", "sideMaterial"), ("bottom", "bottomMaterial")):
                p, nn, uv, idx = box.surfaces[surf]
                data = np.hstack([p, nn, uv]).astype("f4")
                vbo = self.ctx.buffer(data.tobytes())
                ibo = self.ctx.buffer(idx.astype("u4").tobytes())
                vao = self._vao(self.p_mesh, [(vbo, "3f 3f 2f", "in_pos", "in_nrm", "in_uv")],
                                            index_buffer=ibo)
                mat = deck.get(matkey, "")
                if self.catalog is not None:
                    self._material_job(mat)
                self._decks.append((vbo, ibo, vao, mat))
        for st in getattr(scene, "structures", None) or []:
            data = np.hstack([st["positions"], st["normals"], st["uvs"]]).astype("f4")
            vbo = self.ctx.buffer(data.tobytes())
            ibo = self.ctx.buffer(np.asarray(st["indices"]).astype("u4").tobytes())
            vao = self._vao(self.p_mesh, [(vbo, "3f 3f 2f", "in_pos", "in_nrm", "in_uv")], index_buffer=ibo)
            if self.catalog is not None:
                self._material_job(st["material"])
            self._decks.append((vbo, ibo, vao, st["material"]))

    # -- water -------------------------------------------------------------------------------
    def _upload_water(self, scene):
        for w in self._water:
            for r in w[:2]:
                r.release()
        self._water = []
        size = scene.size
        for o in scene.water:
            cls = o.get("class")
            color = post_mod.srgb_to_linear(np.asarray(o.get("baseColor", [45, 108, 171, 255])[:3],
                                                       np.float64) / 255.0 * 0.55)
            if cls == "WaterBlock":
                (x, y, z), (sx, sy, _sz) = o["position"], o["scale"]
                q = np.array([[x - sx / 2, y - sy / 2, z], [x + sx / 2, y - sy / 2, z], [x + sx / 2, y + sy / 2, z],
                              [x - sx / 2, y - sy / 2, z], [x + sx / 2, y + sy / 2, z], [x - sx / 2, y + sy / 2, z]])
            elif cls == "WaterPlane":
                z = o["position"][2]
                m = size * 2.0
                q = np.array([[-m, -m, z], [size + m, -m, z], [size + m, size + m, z],
                              [-m, -m, z], [size + m, size + m, z], [-m, size + m, z]])
            elif cls == "River":
                nodes = np.asarray(o["nodes"], np.float64)
                if len(nodes) < 2:
                    continue
                rib = decal_ribbon({"nodes": nodes[:, :4].tolist(), "overObjects": True, "textureLength": 10},
                                   None, across=3)
                q = rib.positions[rib.indices.ravel()].astype(np.float64)
            else:
                continue
            vbo = self.ctx.buffer(_f4(q))
            vao = self._vao(self.p_water, [(vbo, "3f", "in_pos")])
            self._water.append((vbo, vao, tuple(color)))

    # -- uploads of finished jobs ---------------------------------------------------------------
    def _drain(self, budget=UPLOAD_BUDGET):
        t0 = time.time()
        for key, fut in list(self._jobs.items()):
            if time.time() - t0 > budget:
                break
            if not fut.done() or getattr(fut, "_uploaded", False):
                continue
            fut._uploaded = True
            try:
                result = fut.result()
            except Exception as e:
                self.stats.setdefault("errors", []).append(f"{key}: {e}")
                continue
            if key[0] == "shape":
                self._upload_shape(key[1], *result)
            elif key[0] == "terrain_detail":
                if self._terrain is not None:
                    self._upload_terrain_detail(result)
            elif key[0] == "mat":
                mm, rgba = result
                self._texture(rgba, ("mat", key[1], key[2]))
                self._job(("matd",) + key[1:], self._data_maps, mm, pool=self.data_pool)
            elif key[0] == "matd":
                nrm, pack = result
                self._texture(nrm, ("matn", key[1], key[2]), srgb=False)
                self._texture(pack, ("matp", key[1], key[2]), srgb=False)
            elif key[0] == "shaped":
                self._upload_shape_data(key[1], result)

    def _upload_shape(self, ref, data, textures):
        s = _Shape(data)
        if data.error:
            self.stats.setdefault("missing", {})[ref] = data.error
            self._shapes[ref] = s
            return
        for (d, groups), row in zip(data.lods, textures):
            parts = []
            for g, (mm, rgba) in zip(groups, row):
                vbo = self.ctx.buffer(np.hstack([g.positions, g.normals, g.uvs]).astype("f4").tobytes())
                tex = self._texture(rgba, ("shape", ref, d, g.material)) if rgba is not None else None
                alpha = mm.alpha_ref if (mm.alpha_test or (rgba is not None and mm.opacity)) else 0.0
                if rgba is not None and not alpha and (rgba[..., 3] < 128).mean() > 0.02:
                    alpha = 0.45                         # cut-out leaves without an alphaTest flag
                parts.append({"vbo": vbo, "mm": mm, "tex": tex, "nrm": None, "pack": None, "alpha": alpha,
                              "n": len(g.positions), "color": g.color})
            s.lods.append((d, parts))
        if data.billboard:
            self._bake_impostor(s)
        self._shapes[ref] = s
        self._bucket_state = None
        mms = [[p["mm"] for p in parts] for _d, parts in s.lods]
        self._job(("shaped", ref), lambda: [[self._data_maps(mm) for mm in row] for row in mms],
                  pool=self.data_pool)

    def drop_shape(self, ref):
        """Forget a shape and free its GPU resources (a shape made in memory that changed); the next
        set_scene loads it again."""
        self.shape_sources.pop(ref, None)
        for key in (("shape", ref), ("shaped", ref)):
            fut = self._jobs.pop(key, None)
            if fut is not None:
                fut.cancel()
        s = self._shapes.pop(ref, None)
        if s is not None:
            for lv in s.levels.values():
                for _p, a, b in lv["vaos"]:
                    a.release()
                    b.release()
                lv["buf"].release()
            for _d, parts in s.lods:
                for part in parts:
                    part["vbo"].release()
            if s.impostor is not None:
                for k in ("albedo", "normal", "buf", "vao"):
                    if s.impostor.get(k) is not None:
                        s.impostor[k].release()
        for key in [k for k in self._gltex if isinstance(k, tuple) and len(k) > 1 and k[0] == "shape"
                    and k[1] == ref]:
            self._gltex.pop(key).release()
        self._bucket_state = None

    def _upload_shape_data(self, ref, maps):
        """Normal and data maps of a loaded shape's parts (shared between parts using the same files)."""
        s = self._shapes.get(ref)
        if s is None:
            return
        for (_d, parts), row in zip(s.lods, maps):
            for part, (nrm, pack) in zip(parts, row):
                mm = part["mm"]
                if nrm is not None:
                    part["nrm"] = self._texture(nrm, ("nrm", mm.normal), srgb=False)
                if pack is not None:
                    part["pack"] = self._texture(pack, ("pack", mm.roughness, mm.metallic, mm.ao,
                                                        mm.roughness_factor, mm.metallic_factor), srgb=False)

    def _level(self, s, level):
        """Instance buffer and VAOs for one LOD of a shape (created on first use)."""
        lv = s.levels.get(level)
        if lv is None:
            buf = self.ctx.buffer(reserve=48 * 256, dynamic=True)
            lv = {"buf": buf, "cap": 256, "n": 0, "n_shadow": 0, "vaos": []}
            self._level_vaos(s, level, lv)
            s.levels[level] = lv
        return lv

    def _level_vaos(self, s, level, lv):
        for _p, a, b in lv["vaos"]:
            a.release()
            b.release()
        lv["vaos"] = []
        _d, parts = s.lods[min(level, len(s.lods) - 1)]
        for part in parts:
            src = [(part["vbo"], "3f 3f 2f", "in_pos", "in_nrm", "in_uv"),
                   (lv["buf"], "3f 3f 3f 3f/i", "i_c0", "i_c1", "i_c2", "i_pos")]
            lv["vaos"].append((part, self._vao(self.p_shape, src),
                               self._vao(self.p_shape_depth, src)))

    def _bake_impostor(self, s):
        """Render the highest LOD from IMPOSTOR_VIEWS directions into an albedo + normal atlas."""
        data = s.data
        mn, mx = data.bounds
        allp = np.concatenate([g.positions for g in data.lods[0][1]])
        half = float(max(np.linalg.norm(allp[:, :2], axis=1).max(), 0.1))
        z0, z1 = float(mn[2]), float(mx[2])
        T = IMPOSTOR_TILE
        w = T * IMPOSTOR_VIEWS
        albedo = self.ctx.texture((w, T), 4)
        normal = self.ctx.texture((w, T), 4)
        depth = self.ctx.depth_renderbuffer((w, T))
        fbo = self.ctx.framebuffer([albedo, normal], depth)
        fbo.use()
        fbo.clear(0, 0, 0, 0)
        self.ctx.enable(moderngl.DEPTH_TEST)
        self.ctx.disable(moderngl.CULL_FACE | moderngl.BLEND)
        _d, parts = s.lods[0]
        vaos = []
        for p in parts:
            vaos.append(self._vao(self.p_bake, [(p["vbo"], "3f 3f 2f", "in_pos", "in_nrm", "in_uv")]))
        for k in range(IMPOSTOR_VIEWS):
            ang = 2 * math.pi * k / IMPOSTOR_VIEWS          # viewer direction in model space
            to = np.array([math.cos(ang), math.sin(ang), 0.0])
            right = np.array([to[1], -to[0], 0.0])
            # view frame rows: right, up, towards the viewer (looking along -to)
            rot = np.array([right, [0.0, 0.0, 1.0], to])
            view = np.eye(4)
            view[:3, :3] = rot
            proj = cam_mod.ortho(-half, half, z0, z1, -half * 4, half * 4)
            fbo.viewport = (k * T, 0, T, T)
            _set(self.p_bake, "u_mvp", _mat(proj @ view))
            # normal written in the impostor frame: x right, y towards the viewer, z up
            nrot = np.array([right, to, [0.0, 0.0, 1.0]])
            _set(self.p_bake, "u_rot", np.ascontiguousarray(nrot.T, "f4").tobytes())
            for p, vao in zip(parts, vaos):
                self._bind_material(self.p_bake, p)
                vao.render(moderngl.TRIANGLES, vertices=p["n"])
        for vao in vaos:
            vao.release()
        # Bleed colours into the empty texels so mipmaps don't darken the tree outlines
        from scipy import ndimage
        a = np.frombuffer(albedo.read(), np.uint8).reshape(T, w, 4).copy()
        nm = np.frombuffer(normal.read(), np.uint8).reshape(T, w, 4).copy()
        empty = a[..., 3] < 8
        if empty.any() and not empty.all():
            _d, (ri, ci) = ndimage.distance_transform_edt(empty, return_indices=True)
            a[..., :3] = a[ri, ci, :3]
            nm[..., :3] = nm[ri, ci, :3]
            albedo.write(a.tobytes())
            normal.write(nm.tobytes())
        albedo.build_mipmaps()
        albedo.filter = (moderngl.LINEAR_MIPMAP_LINEAR, moderngl.LINEAR)
        normal.filter = (moderngl.LINEAR, moderngl.LINEAR)
        fbo.release()
        depth.release()
        buf = self.ctx.buffer(reserve=28 * 1024, dynamic=True)
        s.impostor = {"albedo": albedo, "normal": normal, "half": half, "z0": z0, "h": z1 - z0,
                      "buf": buf, "cap": 1024, "n": 0, "n_shadow": 0}
        s.impostor["vao"] = self._impostor_vao(s, self.p_impostor)

    def _impostor_vao(self, s, prog):
        return self._vao(prog, [(self._corners, "2f", "in_corner"),
                                            (s.impostor["buf"], "3f 4f/i", "i_pos", "i_info")])

    def _bind_material(self, prog, p):
        tex = p["tex"]
        mm = p["mm"]
        if tex is not None:
            tex.use(location=1)
            _set(prog, "u_tex", 1)
        _set(prog, "u_textured", 1.0 if tex is not None else 0.0)
        if tex is not None:
            factor = tuple(mm.factor)
        else:       # Collada effect colour (an sRGB display colour)
            factor = tuple(float(v) for v in post_mod.srgb_to_linear(p["color"][:3])) + (1.0,)
        _set(prog, "u_factor", factor)
        _set(prog, "u_alpha_ref", float(p["alpha"]))
        self._bind_data(prog, p.get("nrm"), p.get("pack"), mm)

    def _bind_data(self, prog, nrm, pack, mm=None):
        """Normal map and roughness/metallic/AO pack (or the material's factors without one)."""
        if nrm is not None:
            nrm.use(location=UNIT_NRM)
            _set(prog, "u_nrm", UNIT_NRM)
        _set(prog, "u_has_nrm", 1.0 if nrm is not None else 0.0)
        if pack is not None:
            pack.use(location=UNIT_PACK)
            _set(prog, "u_pack", UNIT_PACK)
        _set(prog, "u_has_pack", 1.0 if pack is not None else 0.0)
        rough = mm.roughness_factor if (mm is not None and mm.roughness_factor is not None) else 0.8
        metal = mm.metallic_factor if (mm is not None and mm.metallic_factor is not None) else 0.0
        _set(prog, "u_rm", (float(rough), float(metal)))

    def _mat_textures(self, name):
        """(colour, normal, pack, MaterialMaps or None) of a loaded material."""
        fut = self._jobs.get(("mat", name, None, None))
        mm = fut.result()[0] if fut is not None and fut.done() and not fut.exception() else None
        g = self._gltex.get
        return g(("mat", name, None)), g(("matn", name, None)), g(("matp", name, None)), mm

    # -- LOD buckets -----------------------------------------------------------------------------
    def _rebucket(self, eye, vp, height, fov, refs=None):
        """
        Sort every shape's instances into LOD levels and upload each level's instance rows: first
        those in the camera's view (`n`, drawn by the main pass), then the ones only inside the sun's
        shadow frustum (`n_shadow` counts both; the shadow pass draws them all), so objects beside or
        behind the camera keep casting shadows into the view. Both use the camera's LOD rule.
        """
        for inst, data, yaw, sc in getattr(self, "_inst", []):
            if refs is not None and inst.ref not in refs:
                continue                    # only the shapes of moved objects (live prop drags)
            s = self._shapes.get(inst.ref)
            if s is None or not s.lods:
                continue
            sizes = [d for d, _ in s.lods]
            bb = s.data.billboard if s.impostor is not None else None
            buckets = lod_mod.bucket(inst.pos, sc, s.data.radius, sizes, bb, eye, vp, height, fov,
                                     s.data.centre_z)
            casters = lod_mod.bucket(inst.pos, sc, s.data.radius, sizes, bb, eye, self._light_vp, height, fov,
                                     s.data.centre_z) if self._light_vp is not None else {}
            for lv in s.levels.values():
                lv["n"] = lv["n_shadow"] = 0
            if s.impostor is not None:
                s.impostor["n"] = s.impostor["n_shadow"] = 0
            for level, (idx, n_seen) in lod_mod.with_casters(buckets, casters).items():
                if level == lod_mod.BILLBOARD:
                    imp = s.impostor
                    rows = np.column_stack([inst.pos[idx], imp["half"] * sc[idx], imp["h"] * sc[idx],
                                            imp["z0"] * sc[idx], yaw[idx]]).astype("f4")
                    if len(rows) > imp["cap"]:
                        imp["cap"] = len(rows) * 2
                        imp["buf"].orphan(imp["cap"] * 28)
                    imp["buf"].write(rows.tobytes())
                    imp["n"], imp["n_shadow"] = n_seen, len(rows)
                    continue
                lv = self._level(s, level)
                rows = data[idx]
                if len(rows) > lv["cap"]:
                    lv["cap"] = len(rows) * 2
                    lv["buf"].orphan(lv["cap"] * 48)
                lv["buf"].write(rows.tobytes())
                lv["n"], lv["n_shadow"] = n_seen, len(rows)

    # -- frame ---------------------------------------------------------------------------------
    def _common(self, prog, eye):
        sky = self.scene.sky
        x = post_mod.exposure_scale(self.ev_pre)           # physical units -> pre-exposed frame buffer
        t = self._sky_terms
        v3 = lambda a: tuple(float(c) * x for c in a)      # noqa: E731
        _set(prog, "u_eye", tuple(float(v) for v in eye))
        _set(prog, "u_sun_dir", tuple(sky.sun_dir))
        _set(prog, "u_sun_rad", v3(t["sun"]))
        _set(prog, "u_zenith_rad", v3(t["zenith"]))
        _set(prog, "u_horizon_rad", v3(t["horizon"]))
        _set(prog, "u_ground_rad", v3(t["ground"]))
        _set(prog, "u_fog_rad", v3(t["fog"]))
        _set(prog, "u_sh", np.ascontiguousarray(self._sky_sh * x, "f4").tobytes())
        _set(prog, "u_frame", float(self.post.frame % 1024) if self.settings.get("taa", True) else 0.0)
        self._tao.use(location=UNIT_TAO)
        _set(prog, "u_tao", UNIT_TAO)
        _set(prog, "u_fog_density", float(sky.fog_density))
        _set(prog, "u_fog_base", float(self._fog_base))
        _set(prog, "u_fog_height", float(sky.fog_height))
        _set(prog, "u_size", float(self.scene.size))
        _set(prog, "u_light_vp", _mat(self._light_vp))
        _set(prog, "u_shadow_on", 1.0 if self.show["shadows"] else 0.0)
        self.shadow_tex.use(location=UNIT_SHADOW)
        _set(prog, "u_shadow", UNIT_SHADOW)
        self._horizon.use(location=UNIT_HORIZON)
        _set(prog, "u_horizon", UNIT_HORIZON)

    def _light(self, cam, eye):
        sky = self.scene.sky
        if cam.mode == "orbit":
            focus = np.asarray(cam.center, np.float64)
            extent = float(np.clip(cam.distance * 0.7, 120.0, 1500.0))
        else:
            focus = eye + cam.forward() * 120.0
            extent = 260.0
        sun = np.asarray(sky.sun_dir, np.float64)
        up = (0.0, 1.0, 0.0) if abs(sun[2]) > 0.99 else (0.0, 0.0, 1.0)
        view = cam_mod.look_at(focus + sun * 3000.0, focus, up)
        # snap to texels so shadows don't shimmer as the camera moves
        texel = 2 * extent / SHADOW_PX
        o = view @ np.array([0, 0, 0, 1.0])
        view[0, 3] -= math.fmod(o[0], texel)
        view[1, 3] -= math.fmod(o[1], texel)
        self._light_vp = cam_mod.ortho(-extent, extent, -extent, extent, 10.0, 6000.0) @ view

    def render(self, cam, width, height, target, now=None):
        if self.scene is None or self.scene.terrain is None:
            target.use()
            target.clear(0.12, 0.12, 0.12, 1.0)
            return
        self._drain()
        t = self.scene.terrain
        eye = cam.eye()
        ground = float(t.height_at(eye[0], eye[1]))
        proj_raw = cam.projection(width / max(height, 1), ground, t.size)
        view = cam.view()
        vp = proj_raw @ view                    # unjittered: LOD, culling, TAA reprojection
        taa = bool(self.settings.get("taa", True))
        main_fbo = self.post.begin(width, height)
        jx, jy = self.post.jitter(width, height, taa)
        proj = proj_raw.copy()
        proj[0, 2] += jx
        proj[1, 2] += jy
        vpj = proj @ view                       # jittered: what this frame rasterises
        now_t = time.time() if now is None else now
        dt = 0.0 if self._last_frame is None else now_t - self._last_frame
        self._last_frame = now_t
        view_state = (tuple(np.round(eye, 3)), round(cam.yaw, 3), round(cam.pitch, 3), cam.fov, width, height,
                      tuple(sorted(self.settings.items())), tuple(sorted(self.show.items())))
        if view_state != self._view_state:
            self._view_state = view_state
            self._settle = post_mod.TAA_SETTLE_FRAMES if taa else 0
            if self.settings.get("auto_exposure", True):
                self._adapt_until = now_t + 3.0 / post_mod.ADAPT_SPEED
        elif self._settle > 0:
            self._settle -= 1
        # LOD buckets: recomputed when the view changed (throttled)
        state = (tuple(np.round(eye, 1)), round(cam.yaw, 1), round(cam.pitch, 1), width, height, len(self._shapes),
                 tuple(np.round(self.scene.sky.sun_dir, 3)))
        self._light(cam, eye)
        if state != self._bucket_state and time.time() - self._bucket_time > REBUCKET_INTERVAL:
            self._rebucket(eye, vp, height, cam.fov)
            self._bucket_state = state
            self._bucket_time = time.time()
            self._moved_refs = set()
        elif self._moved_refs:
            self._rebucket(eye, vp, height, cam.fov, refs=self._moved_refs)
            self._moved_refs = set()
        tri = 0
        ctx = self.ctx

        # 1. shadow map
        if self.show["shadows"]:
            self.shadow_fbo.use()
            self.shadow_fbo.clear(depth=1.0)
            ctx.enable(moderngl.DEPTH_TEST)
            ctx.disable(moderngl.CULL_FACE | moderngl.BLEND)
            ctx.polygon_offset = (2.0, 4.0)
            _set(self.p_terrain_depth, "u_vp", _mat(self._light_vp))
            self._terrain["vao_depth"].render()
            if self.show["objects"]:
                self._draw_objects(self.p_shape_depth, self._light_vp, eye, depth=True,
                                   view_from=np.asarray(self.scene.sky.sun_dir) * 1e5 + eye)
            ctx.polygon_offset = (0.0, 0.0)

        # 2. main pass into the HDR targets (direct + fog, ambient)
        main_fbo.use()
        ctx.viewport = (0, 0, width, height)
        main_fbo.clear(0.0, 0.0, 0.0, 1.0, depth=1.0)
        ctx.disable(moderngl.DEPTH_TEST | moderngl.CULL_FACE | moderngl.BLEND)
        sky = self.scene.sky
        self._common(self.p_sky, eye)
        _set(self.p_sky, "u_inv_vp", _mat(np.linalg.inv(vpj)))
        self._sky_vao.render(moderngl.TRIANGLES, vertices=3)

        ctx.enable(moderngl.DEPTH_TEST)
        if self.show["terrain"]:
            p = self.p_terrain
            self._common(p, eye)
            _set(p, "u_vp", _mat(vpj))
            T = self._terrain
            for i, k in enumerate(("base", "rough", "normals")):
                T[k].use(location=i)
                _set(p, {"base": "u_base", "rough": "u_rough", "normals": "u_normals"}[k], i)
            T["layers"].use(location=3)
            _set(p, "u_layers", 3)
            _set(p, "u_n", int(T["layers_n"]))
            ready = bool(T.get("detail_ready"))
            _set(p, "u_has_detail", 1.0 if ready else 0.0)
            if ready:
                T["detail"].use(location=4)
                T["detail_nm"].use(location=5)
                T["macro"].use(location=8)
                _set(p, "u_detail", 4)
                _set(p, "u_detail_nm", 5)
                _set(p, "u_macro", 8)
            mats = t.materials[:MAX_MATERIALS]
            pad = MAX_MATERIALS - len(mats)

            def arr(vals, width):
                a = np.zeros((MAX_MATERIALS, width), "f4")
                a[:len(vals)] = np.asarray(vals, "f4").reshape(len(vals), width)
                return a.tobytes()
            if mats:
                _set(p, "u_detail_size", arr([m.detail_size for m in mats], 1))
                _set(p, "u_macro_size", arr([m.macro_size for m in mats], 1))
                _set(p, "u_detail_str", arr([m.detail_strength for m in mats], 2))
                _set(p, "u_macro_str", arr([m.macro_strength for m in mats], 2))
                _set(p, "u_normal_str", arr([m.normal_strength for m in mats], 2))
                _set(p, "u_detail_dist", arr([m.detail_distances for m in mats], 4))
                _set(p, "u_macro_dist", arr([m.macro_distances for m in mats], 4))
            del pad
            T["vao"].render()
            tri += 2 * (T["n"] - 1) ** 2

        if self.show["objects"]:
            tri += self._draw_objects(self.p_shape, vpj, eye, depth=False, view_from=eye)
            self._draw_decks(vpj, eye)
        if self.show["roads"]:
            self._draw_decals(vpj, eye)
        if self.show["grass"]:
            self._draw_grass(vpj, eye)
        if self.show["water"]:
            self._draw_water(vpj, eye, sky)
        ctx.disable(moderngl.BLEND)
        self.stats["triangles"] = tri

        # 3. ambient occlusion, composite, TAA, exposure, tone mapping into the target
        self.post.finish(target, proj, vp, self.settings, self.ev_pre, dt)

    def _draw_objects(self, prog, vp, eye, depth, view_from):
        ctx = self.ctx
        ctx.disable(moderngl.CULL_FACE)
        tri = n_inst = n_imp = 0
        if not depth:
            self._common(prog, eye)
        _set(prog, "u_vp", _mat(vp))
        count = "n_shadow" if depth else "n"
        for s in self._shapes.values():
            for lv in s.levels.values():
                n = lv[count]
                if n == 0:
                    continue
                for part, vao, vao_depth in lv["vaos"]:
                    self._bind_material(prog, part)
                    (vao_depth if depth else vao).render(moderngl.TRIANGLES, vertices=part["n"], instances=n)
                    tri += part["n"] // 3 * n
                n_inst += n
        p = self.p_impostor
        self._common(p, eye)
        _set(p, "u_vp", _mat(vp))
        _set(p, "u_view_from", tuple(float(v) for v in view_from))
        _set(p, "u_views", float(IMPOSTOR_VIEWS))
        _set(p, "u_depth_only", 1.0 if depth else 0.0)
        for s in self._shapes.values():
            imp = s.impostor
            if imp is None or imp[count] == 0:
                continue
            imp["albedo"].use(location=1)
            imp["normal"].use(location=2)
            _set(p, "u_albedo", 1)
            _set(p, "u_normal", 2)
            imp["vao"].render(moderngl.TRIANGLES, vertices=6, instances=imp[count])
            n_imp += imp[count]
            tri += 2 * imp[count]
        if not depth:
            self.stats["instances"] = n_inst
            self.stats["impostors"] = n_imp
        return tri

    def _draw_decks(self, vp, eye):
        if not self._decks:
            return
        p = self.p_mesh
        self._common(p, eye)
        _set(p, "u_vp", _mat(vp))
        for vbo, ibo, vao, mat in self._decks:
            tex, nrm, pack, mm = self._mat_textures(mat)
            self._bind_material(p, {"tex": tex, "mm": mm or material_maps(None, mat), "alpha": 0.0,
                                    "color": (0.55, 0.55, 0.55, 1.0), "nrm": nrm, "pack": pack})
            vao.render()

    def _draw_decals(self, vp, eye):
        ctx = self.ctx
        ctx.enable(moderngl.BLEND)
        ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA
        ctx.polygon_offset = (-1.0, -4.0)
        # Decals are layered in draw order (renderPriority) like the game's: test against the
        # terrain and objects but don't write depth, or overlapping decals z-fight
        fbo = ctx.fbo
        fbo.depth_mask = False
        p = self.p_decal
        self._common(p, eye)
        _set(p, "u_vp", _mat(vp))
        self._terrain["normals"].use(location=2)
        _set(p, "u_normals", 2)
        for vbo, ibo, vao, mat, over in self._decal_batches:
            tex, nrm, pack, mm = self._mat_textures(mat)
            self._bind_data(p, nrm, pack, mm)
            if tex is not None:
                tex.use(location=1)
                _set(p, "u_tex", 1)
            _set(p, "u_textured", 1.0 if tex is not None else 0.0)
            _set(p, "u_factor", tuple(mm.factor) if (mm and tex is not None) else (1.0, 1.0, 1.0, 1.0))
            _set(p, "u_flat_normal", 1.0 if over else 0.0)
            vao.render()
        fbo.depth_mask = True
        ctx.polygon_offset = (0.0, 0.0)
        ctx.disable(moderngl.BLEND)

    def _draw_water(self, vp, eye, sky):
        if not self._water:
            return
        ctx = self.ctx
        ctx.enable(moderngl.BLEND)
        ctx.blend_func = moderngl.SRC_ALPHA, moderngl.ONE_MINUS_SRC_ALPHA
        p = self.p_water
        self._common(p, eye)
        _set(p, "u_vp", _mat(vp))
        self._terrain["heights"].use(location=2)
        _set(p, "u_heights", 2)
        _set(p, "u_time", float(time.time() - self._time0))
        for vbo, vao, color in self._water:
            _set(p, "u_water_color", color)
            vao.render(moderngl.TRIANGLES)
        ctx.disable(moderngl.BLEND)

    def _grass_aspect(self, mat):
        fut = self._jobs.get(("mat", mat, None, None))
        if fut is not None and fut.done() and not fut.exception():
            rgba = fut.result()[1]
            if rgba is not None:
                return rgba.shape[1] / rgba.shape[0]
        return 1.0

    def _update_grass(self, eye):
        """Rescatter grass around the camera on a worker thread; swap the batches in when ready."""
        from src.preview.grass import scatter
        scene = self.scene
        job = getattr(self, "_grass_job", None)
        if job is not None and job.done():
            self._grass_job = None
            try:
                batches = job.result()
            except Exception as e:
                self.stats.setdefault("errors", []).append(f"grass: {e}")
                batches = None
            if batches is not None:
                for b in self._grass_batches:
                    b["buf"].release()
                    b["vao"].release()
                self._grass_batches = []
                for batch in batches:
                    rows = np.hstack([batch.pos, batch.size, batch.uv]).astype("f4")
                    buf = self.ctx.buffer(rows.tobytes())
                    vao = self._vao(self.p_grass, [(self._corners, "2f", "in_corner"),
                                                   (buf, "3f 2f 4f/i", "i_pos", "i_size", "i_uv")])
                    self._grass_batches.append({"buf": buf, "vao": vao, "n": len(rows), "mat": batch.material,
                                                "fade": batch.fade, "radius": batch.radius})
        moved = self._grass_eye is None or np.linalg.norm(np.asarray(eye[:2]) - self._grass_eye[:2]) > 6.0
        if (self._grass_key is None or moved) and getattr(self, "_grass_job", None) is None:
            self._grass_key = True
            self._grass_eye = np.asarray(eye, np.float64)
            self._grass_job = self.grass_pool.submit(scatter, scene.grass, scene.terrain, tuple(eye),
                                               texture_aspect=self._grass_aspect)

    def _draw_grass(self, vp, eye):
        if not self.scene.grass:
            return
        self._update_grass(eye)
        p = self.p_grass
        self._common(p, eye)
        _set(p, "u_vp", _mat(vp))
        _set(p, "u_eye_g", tuple(float(v) for v in eye))
        self._terrain["normals"].use(location=2)
        _set(p, "u_normals", 2)
        self.ctx.disable(moderngl.CULL_FACE)
        n = 0
        for b in self._grass_batches:
            tex = self._gltex.get(("mat", b["mat"], None))
            if tex is None:
                continue
            tex.use(location=1)
            _set(p, "u_tex", 1)
            fut = self._jobs.get(("mat", b["mat"], None, None))
            mm = fut.result()[0] if fut is not None and fut.done() and not fut.exception() else None
            _set(p, "u_alpha_ref", float(mm.alpha_ref) if mm is not None and mm.alpha_test else 0.4)
            _set(p, "u_fade", float(b["fade"]))
            _set(p, "u_radius", float(b["radius"]))
            b["vao"].render(moderngl.TRIANGLES, vertices=6, instances=b["n"])
            n += b["n"]
        self.stats["grass"] = n
