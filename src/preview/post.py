"""
HDR post-processing for the Real preview: ambient occlusion, composite, TAA, auto exposure and tone
mapping (moderngl; no Qt). Numpy mirrors of the colour maths are here too, for tests and CPU-side
calibration.

Frame (driven by Renderer.render):
  scene -> two HDR targets (RGBA16F): direct light + fog, and ambient light (fogged), plus depth
  GTAO (half res, from depth) -> depth-aware 4x4 blur
  composite: direct + ambient x AO
  TAA: reproject the history with the camera (static scene), clip it to the current 3x3
       neighbourhood in YCoCg, blend ~10 % of the new jittered frame
  auto exposure: centre-weighted log-average luminance from a mip of the result, adapted over time
  tone map (GT7 / ACES / Neutral) with a light sharpen, sRGB encode and dither -> the target

Units: shaders work in "frame-buffer" values, pre-exposed: physical luminance (cd/m^2) x
exposure_scale(EV100). That keeps a sunlit scene (~10^4 nits) and the sun disc inside half floats.
GT7's tone mapper reads 1.0 as 100 cd/m^2 of display luminance with SDR paper white at 250.
"""
import math

import numpy as np

# -- exposure -----------------------------------------------------------------------------------
EXPOSURE_KEY = 3.5          # frame-buffer value of the saturation luminance (GT7 SDR paper white is 2.5)
EV_MIN, EV_MAX = -2.0, 18.0
ADAPT_SPEED = 2.0           # 1/s: auto exposure time constant ~0.5 s
TAA_SETTLE_FRAMES = 16
TAA_SHARPEN = 0.3           # unsharp amount after the resolve (TAA softens thin foliage)


def exposure_scale(ev100):
    """Physical luminance (cd/m^2) -> pre-exposed frame-buffer value at an EV100 (saturation-based:
    1.2 x 2^EV maps to EXPOSURE_KEY)."""
    return EXPOSURE_KEY / (1.2 * 2.0 ** float(ev100))


def metered_ev(avg_luminance):
    """EV100 a reflected-light meter picks for an average scene luminance (cd/m^2), K = 12.5."""
    return float(np.clip(math.log2(max(avg_luminance, 1e-6) * 100.0 / 12.5), EV_MIN, EV_MAX))


def srgb_to_linear(c):
    c = np.asarray(c, np.float64)
    return np.where(c <= 0.04045, c / 12.92, ((c + 0.055) / 1.055) ** 2.4)


def linear_to_srgb(c):
    c = np.clip(np.asarray(c, np.float64), 0.0, None)
    return np.where(c <= 0.0031308, c * 12.92, 1.055 * np.power(c, 1 / 2.4) - 0.055)


# -- sky light (numpy mirror of COMMON.sky_rad in render.py) ------------------------------------------
GROUND_ALBEDO = 0.15


def sky_terms(sky):
    """Linear physical sky values for a preview Sky: dict of zenith/horizon/ground radiance (cd/m^2),
    sun illuminance (lux, rgb) and fog in-scatter radiance."""
    zen = srgb_to_linear(sky.zenith) * sky.sky_nits
    hor = srgb_to_linear(sky.horizon) * sky.sky_nits
    sun = srgb_to_linear(sky.sun_color) * sky.sun_lux
    fog = srgb_to_linear(sky.fog_color) * sky.sky_nits * 0.9
    # Ground below the horizon: a grey-green plain lit by the sun and the upper sky
    up = _fib_dirs(2048)
    up = up[up[:, 2] > 0]
    e_sky = float(np.mean(_luma(_sky_upper(up, zen, hor)) * up[:, 2]) * 2 * math.pi)
    e_sun = float(_luma(sun)) * max(float(sky.sun_dir[2]), 0.0)
    ground = GROUND_ALBEDO * (e_sun + e_sky) / math.pi * np.array([0.95, 1.0, 0.85])
    return {"zenith": zen, "horizon": hor, "ground": ground, "sun": sun, "fog": fog}


def _luma(c):
    return np.asarray(c, np.float64) @ np.array([0.2126, 0.7152, 0.0722])


def _sky_upper(dirs, zen, hor):
    up = np.clip(dirs[:, 2], 0.0, 1.0)[:, None]
    return hor + (zen - hor) * up ** 0.55


def sky_radiance(dirs, terms):
    """(n, 3) radiance (cd/m^2) of the sky dome (without the sun disc) for unit directions (n, 3)."""
    dirs = np.asarray(dirs, np.float64).reshape(-1, 3)
    c = _sky_upper(dirs, terms["zenith"], terms["horizon"])
    below = dirs[:, 2] < 0
    t = np.clip(-dirs[:, 2] * 4.0, 0.0, 1.0)[:, None]
    g = terms["horizon"] + (terms["ground"] - terms["horizon"]) * t
    return np.where(below[:, None], g, c)


def _fib_dirs(n):
    i = np.arange(n) + 0.5
    z = 1.0 - 2.0 * i / n
    r = np.sqrt(1.0 - z * z)
    phi = math.pi * (1 + 5 ** 0.5) * i
    return np.column_stack([r * np.cos(phi), r * np.sin(phi), z])


def sh9_basis(d):
    x, y, z = d[:, 0], d[:, 1], d[:, 2]
    return np.column_stack([
        np.full(len(d), 0.282095), 0.488603 * y, 0.488603 * z, 0.488603 * x,
        1.092548 * x * y, 1.092548 * y * z, 0.315392 * (3 * z * z - 1), 1.092548 * x * z,
        0.546274 * (x * x - y * y)])


SH_BAND = np.array([math.pi] + [2 * math.pi / 3] * 3 + [math.pi / 4] * 5)


def irradiance_sh(terms, n=4096):
    """(9, 3) coefficients: irradiance E(normal) = sum_i c_i Y_i(normal) of the sky dome and ground
    (cosine-convolved second-order spherical harmonics)."""
    d = _fib_dirs(n)
    L = sky_radiance(d, terms)
    Y = sh9_basis(d)
    coeffs = Y.T @ L * (4 * math.pi / n)
    return coeffs * SH_BAND[:, None]


def irradiance(normals, sh):
    return sh9_basis(np.asarray(normals, np.float64).reshape(-1, 3)) @ sh


def preset_ev(sky):
    """EV100 for a sky preset with no metering: average scene luminance of sunlit and shaded ground."""
    t = sky_terms(sky)
    sh = irradiance_sh(t)
    e_amb = float(_luma(irradiance([[0.0, 0.0, 1.0]], sh))[0])
    e_sun = float(_luma(t["sun"])) * max(float(sky.sun_dir[2]), 0.05) * 0.75   # some of it shadowed
    return metered_ev(0.16 * (e_sun + e_amb) / math.pi)


# -- TAA jitter -----------------------------------------------------------------------------------
def halton(i, base):
    f, r = 1.0, 0.0
    while i > 0:
        f /= base
        r += f * (i % base)
        i //= base
    return r


def jitter(frame, period=8):
    """Sub-pixel offset (x, y) in pixels, -0.5..0.5, Halton(2, 3) over `period` frames."""
    k = frame % period + 1
    return halton(k, 2) - 0.5, halton(k, 3) - 0.5


# -- tone mapping (numpy mirrors of the shaders) -----------------------------------------------------
REC709_TO_2020 = np.array([[0.627404, 0.329283, 0.043313],
                           [0.069097, 0.919540, 0.011362],
                           [0.016391, 0.088013, 0.895595]])
REC2020_TO_709 = np.linalg.inv(REC709_TO_2020)

# GT7 tone mapping: a port of Polyphony Digital's sample implementation (gt7_tone_mapping.cpp,
# version 1.0, 2025-08-10, from the SIGGRAPH 2025 course "Physically Based Shading in Theory and
# Practice"; BeamNG.drive uses this tone mapper since 0.39).
#   MIT License - Copyright (c) 2025 Polyphony Digital Inc.
#   Permission is hereby granted, free of charge, to any person obtaining a copy of this software and
#   associated documentation files (the "Software"), to deal in the Software without restriction,
#   including without limitation the rights to use, copy, modify, merge, publish, distribute,
#   sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
#   furnished to do so, subject to the following conditions: The above copyright notice and this
#   permission notice shall be included in all copies or substantial portions of the Software.
#   THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT
#   NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND
#   NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES
#   OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN
#   CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
GT7_SDR_PAPER_WHITE = 250.0      # cd/m^2
GT7_REFERENCE_LUMINANCE = 100.0  # cd/m^2 <-> frame-buffer 1.0
GT7_CURVE = (0.25, 0.538, 0.444, 1.280)     # alpha, grey point, linear section, toe strength
GT7_BLEND, GT7_FADE_START, GT7_FADE_END = 0.6, 0.98, 1.16
_PQ = dict(m1=0.1593017578125, m2=78.84375, c1=0.8359375, c2=18.8515625, c3=18.6875)


def _smoothstep(x, e0, e1):
    t = np.clip((x - e0) / (e1 - e0), 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def _pq_inv_eotf(v):
    y = np.clip(v * GT7_REFERENCE_LUMINANCE / 10000.0, 0.0, None)
    ym = y ** _PQ["m1"]
    return ((_PQ["c1"] + _PQ["c2"] * ym) / (1.0 + _PQ["c3"] * ym)) ** _PQ["m2"]


def _pq_eotf(n):
    n = np.clip(n, 0.0, 1.0)
    npw = n ** (1.0 / _PQ["m2"])
    l = np.clip(npw - _PQ["c1"], 0.0, None) / (_PQ["c2"] - _PQ["c3"] * npw)
    return l ** (1.0 / _PQ["m1"]) * 10000.0 / GT7_REFERENCE_LUMINANCE


def rgb2020_to_ictcp(rgb):
    rgb = np.asarray(rgb, np.float64)
    lms = rgb @ (np.array([[1688, 2146, 262], [683, 2951, 462], [99, 309, 3688]]).T / 4096.0)
    p = _pq_inv_eotf(lms)
    return p @ (np.array([[2048, 2048, 0], [6610, -13613, 7003], [17933, -17390, -543]]).T / 4096.0)


def ictcp_to_rgb2020(ict):
    ict = np.asarray(ict, np.float64)
    p = ict @ np.array([[1.0, 0.00860904, 0.11103], [1.0, -0.00860904, -0.11103], [1.0, 0.560031, -0.320627]]).T
    lms = _pq_eotf(p)
    rgb = lms @ np.array([[3.43661, -2.50645, 0.0698454], [-0.79133, 1.9836, -0.192271],
                          [-0.0259499, -0.0989137, 1.12486]]).T
    return np.clip(rgb, 0.0, None)


class GT7Curve:
    """GTToneMappingCurveV2: toe, linear section and a convergent exponential shoulder."""

    def __init__(self, peak, alpha, grey, linear, toe):
        self.peak, self.alpha, self.grey, self.linear, self.toe = peak, alpha, grey, linear, toe
        k = (linear - 1.0) / (alpha - 1.0)
        self.kA = peak * linear + peak * k
        self.kB = -peak * k * math.exp(linear / k)
        self.kC = -1.0 / (k * peak)

    def __call__(self, x):
        x = np.asarray(x, np.float64)
        w_lin = _smoothstep(x, 0.0, self.grey)
        toe = self.grey * np.power(np.clip(x, 0.0, None) / self.grey, self.toe)
        low = (1.0 - w_lin) * toe + w_lin * x
        shoulder = self.kA + self.kB * np.exp(x * self.kC)
        return np.where(x < 0.0, 0.0, np.where(x < self.linear * self.peak, low, shoulder))


def gt7_sdr(rgb2020):
    """GT7 SDR tone mapping: linear Rec.2020 frame-buffer values -> [0, 1] linear (ready for the OETF)."""
    target = GT7_SDR_PAPER_WHITE / GT7_REFERENCE_LUMINANCE
    curve = GT7Curve(target, *GT7_CURVE)
    target_i = rgb2020_to_ictcp(np.full((1, 3), target))[0, 0]
    rgb = np.asarray(rgb2020, np.float64).reshape(-1, 3)
    ucs = rgb2020_to_ictcp(rgb)
    skewed = curve(rgb)
    sk_ucs = rgb2020_to_ictcp(skewed)
    chroma = 1.0 - _smoothstep(ucs[:, 0] / target_i, GT7_FADE_START, GT7_FADE_END)
    scaled = ictcp_to_rgb2020(np.column_stack([sk_ucs[:, 0], ucs[:, 1] * chroma, ucs[:, 2] * chroma]))
    out = (1.0 - GT7_BLEND) * skewed + GT7_BLEND * scaled
    return np.minimum(out, target) / target


def tonemap(rgb709, mode="GT7"):
    """Numpy mirror of the tone map pass (without exposure, sharpen and dither): linear Rec.709
    frame-buffer values (n, 3) -> display sRGB 0..1."""
    rgb = np.asarray(rgb709, np.float64).reshape(-1, 3)
    if mode == "GT7":
        out = gt7_sdr(rgb @ REC709_TO_2020.T) @ REC2020_TO_709.T
    elif mode == "ACES":
        x = rgb * ACES_SCALE
        out = (x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14)
    else:
        lum = _luma(rgb)[:, None]
        out = rgb / (1.0 + lum / NEUTRAL_WHITE) / (EXPOSURE_KEY * 0.4)
    return linear_to_srgb(np.clip(out, 0.0, 1.0))


ACES_SCALE = 0.6 / EXPOSURE_KEY * 1.5   # frame-buffer -> the scene scale Narkowicz' fit expects
NEUTRAL_WHITE = 2.5
TONEMAPPERS = ("GT7", "ACES", "Neutral")


# -- shaders ----------------------------------------------------------------------------------------
FULLSCREEN_VS = """
#version 330
in vec2 in_pos;
out vec2 v_uv;
void main() { v_uv = in_pos * 0.5 + 0.5; gl_Position = vec4(in_pos, 0.0, 1.0); }
"""

AO_FS = """
#version 330
in vec2 v_uv;
out vec4 f_out;
uniform sampler2D u_depth;
uniform mat4 u_inv_proj;
uniform vec2 u_proj_scale;       // proj[0][0], proj[1][1]
uniform vec2 u_texel;            // full-resolution texel
uniform float u_radius;          // m
uniform float u_frame_rot;
const float PI = 3.14159265;
const int DIRS = 2;
const int STEPS = 6;
vec3 view_pos(vec2 uv) {
    float d = texture(u_depth, uv).r;
    vec4 p = u_inv_proj * vec4(uv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0);
    return p.xyz / p.w;
}
float bayer4(ivec2 p) {
    int x = p.x & 3, y = p.y & 3;
    int m[16] = int[16](0, 8, 2, 10, 12, 4, 14, 6, 3, 11, 1, 9, 15, 7, 13, 5);
    return (float(m[y * 4 + x]) + 0.5) / 16.0;
}
void main() {
    float d = texture(u_depth, v_uv).r;
    if (d >= 1.0) { f_out = vec4(1.0, 1e6, 0.0, 0.0); return; }
    vec3 P = view_pos(v_uv);
    float z = -P.z;
    // Normal from the depth of the neighbours (the smaller difference: no smearing across edges)
    vec3 l = view_pos(v_uv - vec2(u_texel.x, 0.0)), r = view_pos(v_uv + vec2(u_texel.x, 0.0));
    vec3 b = view_pos(v_uv - vec2(0.0, u_texel.y)), t = view_pos(v_uv + vec2(0.0, u_texel.y));
    vec3 dx = abs(P.z - l.z) < abs(r.z - P.z) ? P - l : r - P;
    vec3 dy = abs(P.z - b.z) < abs(t.z - P.z) ? P - b : t - P;
    vec3 N = normalize(cross(dx, dy));
    vec3 V = normalize(-P);
    if (dot(N, V) < 0.0) N = -N;
    vec2 scale = u_proj_scale * 0.5 * u_radius / z;          // uv per view-space metre x radius
    if (scale.y < 2.0 * u_texel.y) { f_out = vec4(1.0, z, 0.0, 0.0); return; }
    scale *= min(1.0, 0.15 / scale.y);                        // cap the footprint near the camera
    float noise = bayer4(ivec2(gl_FragCoord.xy));
    float falloff_range = 0.615 * u_radius;
    float fmul = -1.0 / falloff_range;
    float fadd = (u_radius - falloff_range) / falloff_range + 1.0;
    float vis = 0.0;
    for (int i = 0; i < DIRS; i++) {
        // Ground-truth AO slice (Jimenez et al. 2016; integration as in XeGTAO)
        float phi = (float(i) + fract(noise + u_frame_rot)) * PI / float(DIRS);
        vec3 dirv = vec3(cos(phi), sin(phi), 0.0);
        vec2 omega = dirv.xy * scale;
        vec3 ortho = dirv - dot(dirv, V) * V;
        vec3 axis = normalize(cross(ortho, V));
        vec3 pn = N - axis * dot(N, axis);
        float pn_len = max(length(pn), 1e-4);
        float sgn = sign(dot(ortho, pn));
        float cos_n = clamp(dot(pn, V) / pn_len, 0.0, 1.0);
        float n = sgn * acos(cos_n);
        float low0 = cos(n + PI * 0.5), low1 = cos(n - PI * 0.5);
        float hc0 = low0, hc1 = low1;
        for (int s = 0; s < STEPS; s++) {
            float tt = (float(s) + fract(noise * 7.0 + float(i) * 0.37)) / float(STEPS);
            vec2 o = omega * max(tt * tt, 1.5 * u_texel.y / scale.y);
            vec3 s0 = view_pos(clamp(v_uv + o, 0.0, 1.0)) - P;
            vec3 s1 = view_pos(clamp(v_uv - o, 0.0, 1.0)) - P;
            float l0 = length(s0), l1 = length(s1);
            float c0 = dot(s0 / max(l0, 1e-5), V), c1 = dot(s1 / max(l1, 1e-5), V);
            hc0 = max(hc0, mix(low0, c0, clamp(l0 * fmul + fadd, 0.0, 1.0)));
            hc1 = max(hc1, mix(low1, c1, clamp(l1 * fmul + fadd, 0.0, 1.0)));
        }
        float h0 = -acos(clamp(hc1, -1.0, 1.0));
        float h1 = acos(clamp(hc0, -1.0, 1.0));
        h0 = n + clamp(h0 - n, -PI * 0.5, PI * 0.5);
        h1 = n + clamp(h1 - n, -PI * 0.5, PI * 0.5);
        float a0 = (cos_n + 2.0 * h0 * sin(n) - cos(2.0 * h0 - n)) * 0.25;
        float a1 = (cos_n + 2.0 * h1 * sin(n) - cos(2.0 * h1 - n)) * 0.25;
        vis += pn_len * (a0 + a1);
    }
    f_out = vec4(clamp(vis / float(DIRS), 0.0, 1.0), z, 0.0, 0.0);
}
"""

AO_BLUR_FS = """
#version 330
in vec2 v_uv;
out vec4 f_out;
uniform sampler2D u_ao;          // r: ao, g: view depth
void main() {
    ivec2 p = ivec2(gl_FragCoord.xy);
    ivec2 size = textureSize(u_ao, 0);
    vec2 c = texelFetch(u_ao, p, 0).rg;
    float sum = 0.0, wsum = 0.0;
    // 4x4 covers every rotation of the 4x4 noise tile
    for (int y = -2; y < 2; y++)
        for (int x = -2; x < 2; x++) {
            vec2 s = texelFetch(u_ao, clamp(p + ivec2(x, y), ivec2(0), size - 1), 0).rg;
            float w = exp(-abs(s.y - c.y) / (0.04 * c.y + 0.05));
            sum += s.r * w;
            wsum += w;
        }
    f_out = vec4(sum / max(wsum, 1e-5), c.y, 0.0, 0.0);
}
"""

COMPOSITE_FS = """
#version 330
in vec2 v_uv;
out vec4 f_color;
uniform sampler2D u_direct;
uniform sampler2D u_ambient;
uniform sampler2D u_ao;          // half res: r ao, g view depth
uniform sampler2D u_depth;
uniform mat4 u_inv_proj;
uniform float u_ao_on;
void main() {
    vec3 direct = texture(u_direct, v_uv).rgb;
    vec3 amb = texture(u_ambient, v_uv).rgb;
    float ao = 1.0;
    if (u_ao_on > 0.5) {
        float d = texture(u_depth, v_uv).r;
        vec4 p = u_inv_proj * vec4(v_uv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0);
        float z = d >= 1.0 ? 1e6 : -p.z / p.w;
        // Depth-aware upsample from the 4 nearest half-resolution texels
        vec2 size = vec2(textureSize(u_ao, 0));
        vec2 g = v_uv * size - 0.5;
        vec2 f = fract(g);
        ivec2 i0 = ivec2(floor(g));
        float sum = 0.0, wsum = 0.0;
        for (int k = 0; k < 4; k++) {
            ivec2 o = ivec2(k & 1, k >> 1);
            vec2 s = texelFetch(u_ao, clamp(i0 + o, ivec2(0), ivec2(size) - 1), 0).rg;
            float w = (o.x == 1 ? f.x : 1.0 - f.x) * (o.y == 1 ? f.y : 1.0 - f.y) + 1e-3;
            w *= exp(-abs(s.y - z) / (0.03 * z + 0.05));
            sum += s.r * w;
            wsum += w;
        }
        ao = wsum > 1e-4 ? sum / wsum : 1.0;
    }
    vec3 c = direct + amb * ao;
    // A NaN or Inf pixel (a degenerate normal, a half-float overflow) would spread through TAA and
    // the meter's mip average and blow the exposure out: drop NaN, clamp to the half-float range.
    bvec3 bad = isnan(c);
    c = vec3(bad.x ? 0.0 : c.x, bad.y ? 0.0 : c.y, bad.z ? 0.0 : c.z);
    f_color = vec4(clamp(c, 0.0, 65000.0), 1.0);
}
"""

TAA_FS = """
#version 330
in vec2 v_uv;
out vec4 f_color;
uniform sampler2D u_cur;
uniform sampler2D u_hist;
uniform sampler2D u_depth;
uniform mat4 u_reproj;           // last frame's vp x inverse(this frame's vp), both unjittered
uniform vec2 u_texel;
uniform float u_reset;
vec3 to_ycocg(vec3 c) { return vec3(0.25 * c.r + 0.5 * c.g + 0.25 * c.b, 0.5 * c.r - 0.5 * c.b,
                                    -0.25 * c.r + 0.5 * c.g - 0.25 * c.b); }
vec3 from_ycocg(vec3 c) { return vec3(c.x + c.y - c.z, c.x + c.z, c.x - c.y - c.z); }
float luma(vec3 c) { return dot(c, vec3(0.2126, 0.7152, 0.0722)); }
vec3 history(vec2 uv) {
    // Catmull-Rom in 5 bilinear taps (sharper than bilinear, so the image doesn't soften over time)
    vec2 size = 1.0 / u_texel;
    vec2 pos = uv * size;
    vec2 c1 = floor(pos - 0.5) + 0.5;
    vec2 f = pos - c1;
    vec2 w0 = f * (-0.5 + f * (1.0 - 0.5 * f));
    vec2 w1 = 1.0 + f * f * (-2.5 + 1.5 * f);
    vec2 w2 = f * (0.5 + f * (2.0 - 1.5 * f));
    vec2 w3 = f * f * (-0.5 + 0.5 * f);
    vec2 w12 = w1 + w2;
    vec2 tc0 = (c1 - 1.0) * u_texel, tc3 = (c1 + 2.0) * u_texel;
    vec2 tc12 = (c1 + w2 / w12) * u_texel;
    vec3 r = texture(u_hist, vec2(tc12.x, tc0.y)).rgb * (w12.x * w0.y)
           + texture(u_hist, vec2(tc0.x, tc12.y)).rgb * (w0.x * w12.y)
           + texture(u_hist, tc12).rgb * (w12.x * w12.y)
           + texture(u_hist, vec2(tc3.x, tc12.y)).rgb * (w3.x * w12.y)
           + texture(u_hist, vec2(tc12.x, tc3.y)).rgb * (w12.x * w3.y);
    float w = w12.x * w0.y + w0.x * w12.y + w12.x * w12.y + w3.x * w12.y + w12.x * w3.y;
    return max(r / w, 0.0);
}
void main() {
    vec3 c = texture(u_cur, v_uv).rgb;
    // 3x3 neighbourhood statistics, and the nearest depth (keeps edges of near objects)
    vec3 m1 = vec3(0.0), m2 = vec3(0.0);
    float d = 1.0;
    for (int y = -1; y <= 1; y++)
        for (int x = -1; x <= 1; x++) {
            vec2 uv = v_uv + vec2(x, y) * u_texel;
            vec3 s = to_ycocg(texture(u_cur, uv).rgb);
            m1 += s;
            m2 += s * s;
            d = min(d, texture(u_depth, uv).r);
        }
    m1 /= 9.0;
    vec3 sigma = sqrt(max(m2 / 9.0 - m1 * m1, 0.0));
    vec4 pp = u_reproj * vec4(v_uv * 2.0 - 1.0, d * 2.0 - 1.0, 1.0);
    vec2 puv = pp.xy / pp.w * 0.5 + 0.5;
    if (u_reset > 0.5 || any(lessThan(puv, vec2(0.0))) || any(greaterThan(puv, vec2(1.0)))) {
        f_color = vec4(c, 1.0);
        return;
    }
    vec3 h = to_ycocg(history(puv));
    // Clip the history towards the neighbourhood mean, into mean +- 1.25 sigma
    vec3 lo = m1 - 1.25 * sigma, hi = m1 + 1.25 * sigma;
    vec3 dir = h - m1;
    vec3 ext = max(abs(dir) / max(hi - m1, 1e-5), 1.0);
    h = from_ycocg(m1 + dir / max(ext.x, max(ext.y, ext.z)));
    float motion = length((v_uv - puv) / u_texel);
    float a = mix(0.1, 0.35, clamp(motion / 12.0, 0.0, 1.0));
    float wc = a / (1.0 + luma(c)), wh = (1.0 - a) / (1.0 + luma(h));
    f_color = vec4((c * wc + h * wh) / (wc + wh), 1.0);
}
"""

METER_FS = """
#version 330
out vec4 f_ev;
uniform sampler2D u_src;
uniform sampler2D u_prev;
uniform float u_lod;
uniform float u_to_nits;         // frame-buffer value -> cd/m^2 (1 / exposure scale)
uniform float u_dt;
uniform float u_speed;
uniform float u_reset;
uniform vec2 u_range;
void main() {
    float sum = 0.0, wsum = 0.0;
    for (int y = 0; y < 16; y++)
        for (int x = 0; x < 16; x++) {
            vec2 uv = (vec2(x, y) + 0.5) / 16.0;
            vec2 c = uv - vec2(0.5, 0.45);
            float w = exp(-dot(c, c) * 5.0);                 // centre-weighted
            float L = dot(textureLod(u_src, uv, u_lod).rgb, vec3(0.2126, 0.7152, 0.0722)) * u_to_nits;
            if (isnan(L) || isinf(L)) continue;              // (GPUs clamp NaN to the floor: black)
            sum += w * log2(max(L, 1e-4));
            wsum += w;
        }
    float prev = texelFetch(u_prev, ivec2(0), 0).r;
    if (wsum <= 0.0) { f_ev = vec4(isnan(prev) ? 0.5 * (u_range.x + u_range.y) : prev, 0.0, 0.0, 1.0); return; }
    float target = clamp(log2(exp2(sum / wsum) * 100.0 / 12.5), u_range.x, u_range.y);
    bool reset = u_reset > 0.5 || isnan(prev) || isinf(prev);
    float ev = reset ? target : prev + (target - prev) * (1.0 - exp(-u_dt * u_speed));
    f_ev = vec4(ev, 0.0, 0.0, 1.0);
}
"""

TONEMAP_FS = """
#version 330
in vec2 v_uv;
out vec4 f_color;
uniform sampler2D u_src;
uniform sampler2D u_ev;
uniform float u_auto;
uniform float u_ev_pre;          // EV the scene was pre-exposed at
uniform float u_comp;            // exposure compensation (EV)
uniform int u_mode;              // 0 GT7, 1 ACES, 2 Neutral
uniform float u_sharpen;
uniform vec2 u_texel;
uniform float u_frame;

// --- GT7 tone mapping: port of Polyphony Digital's sample (MIT License, Copyright (c) 2025
// Polyphony Digital Inc.; full notice in src/preview/post.py) ---
const float REF_LUM = 100.0;
const float PQ_M1 = 0.1593017578125, PQ_M2 = 78.84375, PQ_C1 = 0.8359375, PQ_C2 = 18.8515625, PQ_C3 = 18.6875;
float pq_inv_eotf(float v) {
    float y = max(v * REF_LUM / 10000.0, 0.0);
    float ym = pow(y, PQ_M1);
    return exp2(PQ_M2 * (log2(PQ_C1 + PQ_C2 * ym) - log2(1.0 + PQ_C3 * ym)));
}
float pq_eotf(float n) {
    n = clamp(n, 0.0, 1.0);
    float np = pow(n, 1.0 / PQ_M2);
    float l = max(np - PQ_C1, 0.0) / (PQ_C2 - PQ_C3 * np);
    return pow(l, 1.0 / PQ_M1) * 10000.0 / REF_LUM;
}
vec3 to_ictcp(vec3 rgb) {
    vec3 lms = vec3(dot(rgb, vec3(1688.0, 2146.0, 262.0)), dot(rgb, vec3(683.0, 2951.0, 462.0)),
                    dot(rgb, vec3(99.0, 309.0, 3688.0))) / 4096.0;
    vec3 p = vec3(pq_inv_eotf(lms.x), pq_inv_eotf(lms.y), pq_inv_eotf(lms.z));
    return vec3(dot(p, vec3(2048.0, 2048.0, 0.0)), dot(p, vec3(6610.0, -13613.0, 7003.0)),
                dot(p, vec3(17933.0, -17390.0, -543.0))) / 4096.0;
}
vec3 from_ictcp(vec3 i) {
    vec3 p = vec3(i.x + 0.00860904 * i.y + 0.11103 * i.z, i.x - 0.00860904 * i.y - 0.11103 * i.z,
                  i.x + 0.560031 * i.y - 0.320627 * i.z);
    vec3 lms = vec3(pq_eotf(p.x), pq_eotf(p.y), pq_eotf(p.z));
    return max(vec3(dot(lms, vec3(3.43661, -2.50645, 0.0698454)), dot(lms, vec3(-0.79133, 1.9836, -0.192271)),
                    dot(lms, vec3(-0.0259499, -0.0989137, 1.12486))), 0.0);
}
uniform vec4 u_gt7_curve;        // peak, alpha, grey point, linear section
uniform vec4 u_gt7_k;            // kA, kB, kC, toe strength
uniform vec4 u_gt7_mix;          // blend ratio, fade start, fade end, target in ICtCp
float gt7_curve(float x) {
    if (x < 0.0) return 0.0;
    float grey = u_gt7_curve.z;
    float t = clamp(x / grey, 0.0, 1.0);
    float w_lin = t * t * (3.0 - 2.0 * t);
    if (x < u_gt7_curve.w * u_gt7_curve.x) {
        float toe = grey * pow(x / grey, u_gt7_k.w);
        return (1.0 - w_lin) * toe + w_lin * x;
    }
    return u_gt7_k.x + u_gt7_k.y * exp(x * u_gt7_k.z);
}
vec3 gt7(vec3 rgb2020) {
    vec3 ucs = to_ictcp(rgb2020);
    vec3 skewed = vec3(gt7_curve(rgb2020.r), gt7_curve(rgb2020.g), gt7_curve(rgb2020.b));
    vec3 sk_ucs = to_ictcp(skewed);
    float x = ucs.x / u_gt7_mix.w;
    float t = clamp((x - u_gt7_mix.y) / (u_gt7_mix.z - u_gt7_mix.y), 0.0, 1.0);
    float chroma = 1.0 - t * t * (3.0 - 2.0 * t);
    vec3 scaled = from_ictcp(vec3(sk_ucs.x, ucs.y * chroma, ucs.z * chroma));
    vec3 o = (1.0 - u_gt7_mix.x) * skewed + u_gt7_mix.x * scaled;
    return min(o, vec3(u_gt7_curve.x)) / u_gt7_curve.x;
}
// --- end of GT7 port ---

vec3 to2020(vec3 c) { return vec3(dot(c, vec3(0.627404, 0.329283, 0.043313)), dot(c, vec3(0.069097, 0.919540, 0.011362)),
                                  dot(c, vec3(0.016391, 0.088013, 0.895595))); }
vec3 to709(vec3 c) { return vec3(dot(c, vec3(1.660491, -0.587641, -0.072850)), dot(c, vec3(-0.124550, 1.132900, -0.008349)),
                                 dot(c, vec3(-0.018151, -0.100579, 1.118730))); }
uniform float u_aces_scale;
uniform float u_neutral_white;
uniform float u_key;
vec3 srgb_oetf(vec3 c) {
    c = clamp(c, 0.0, 1.0);
    return mix(c * 12.92, 1.055 * pow(c, vec3(1.0 / 2.4)) - 0.055, step(vec3(0.0031308), c));
}
void main() {
    vec3 c = texture(u_src, v_uv).rgb;
    if (u_sharpen > 0.0) {
        vec3 n = texture(u_src, v_uv + vec2(u_texel.x, 0.0)).rgb + texture(u_src, v_uv - vec2(u_texel.x, 0.0)).rgb
               + texture(u_src, v_uv + vec2(0.0, u_texel.y)).rgb + texture(u_src, v_uv - vec2(0.0, u_texel.y)).rgb;
        c = max(c + (c - n * 0.25) * u_sharpen, 0.0);
    }
    float ev = u_auto > 0.5 ? texelFetch(u_ev, ivec2(0), 0).r : u_ev_pre;
    c *= exp2(u_ev_pre - ev + u_comp);
    vec3 o;
    if (u_mode == 0) {
        o = to709(gt7(to2020(c)));
    } else if (u_mode == 1) {
        vec3 x = c * u_aces_scale;
        o = (x * (2.51 * x + 0.03)) / (x * (2.43 * x + 0.59) + 0.14);
    } else {
        float lum = dot(c, vec3(0.2126, 0.7152, 0.0722));
        o = c / (1.0 + lum / u_neutral_white) / (u_key * 0.4);
    }
    vec3 s = srgb_oetf(o);
    float dith = fract(sin(dot(gl_FragCoord.xy + u_frame * 7.31, vec2(12.9898, 78.233))) * 43758.5453);
    f_color = vec4(s + (dith - 0.5) / 255.0, 1.0);
}
"""


class PostChain:
    """Render targets and post passes of the Real preview (one per Renderer)."""

    def __init__(self, ctx, vao_fn):
        import moderngl
        self.mgl = moderngl
        self.ctx = ctx
        c = ctx
        self.p_ao = c.program(vertex_shader=FULLSCREEN_VS, fragment_shader=AO_FS)
        self.p_blur = c.program(vertex_shader=FULLSCREEN_VS, fragment_shader=AO_BLUR_FS)
        self.p_comp = c.program(vertex_shader=FULLSCREEN_VS, fragment_shader=COMPOSITE_FS)
        self.p_taa = c.program(vertex_shader=FULLSCREEN_VS, fragment_shader=TAA_FS)
        self.p_meter = c.program(vertex_shader=FULLSCREEN_VS, fragment_shader=METER_FS)
        self.p_tone = c.program(vertex_shader=FULLSCREEN_VS, fragment_shader=TONEMAP_FS)
        self._quad = c.buffer(np.array([-1, -1, 3, -1, -1, 3], "f4").tobytes())
        self._vaos = {p: vao_fn(p, [(self._quad, "2f", "in_pos")])
                      for p in (self.p_ao, self.p_blur, self.p_comp, self.p_taa, self.p_meter, self.p_tone)}
        self.size = None
        self._targets = []
        self._ev = []
        for _ in range(2):
            t = c.texture((1, 1), 1, np.zeros(1, "f4").tobytes(), dtype="f4")
            t.filter = (moderngl.NEAREST, moderngl.NEAREST)
            self._ev.append((t, c.framebuffer(color_attachments=[t])))
        self.frame = 0
        self.hist_index = 0
        self.history_valid = False
        self.ev_valid = False
        self.prev_vp = None
        self._set_gt7()

    def _set_gt7(self):
        target = GT7_SDR_PAPER_WHITE / GT7_REFERENCE_LUMINANCE
        cv = GT7Curve(target, *GT7_CURVE)
        target_i = float(rgb2020_to_ictcp(np.full((1, 3), target))[0, 0])
        p = self.p_tone
        p["u_gt7_curve"].value = (target, cv.alpha, cv.grey, cv.linear)
        p["u_gt7_k"].value = (cv.kA, cv.kB, cv.kC, cv.toe)
        p["u_gt7_mix"].value = (GT7_BLEND, GT7_FADE_START, GT7_FADE_END, target_i)
        for name, v in (("u_aces_scale", ACES_SCALE), ("u_neutral_white", NEUTRAL_WHITE), ("u_key", EXPOSURE_KEY)):
            if name in p:
                p[name].value = v

    def release(self):
        for r in self._targets:
            r.release()
        self._targets = []

    def _tex(self, size, comps, dtype, filt=None):
        mgl = self.mgl
        t = self.ctx.texture(size, comps, dtype=dtype)
        t.filter = filt or (mgl.LINEAR, mgl.LINEAR)
        t.repeat_x = t.repeat_y = False
        self._targets.append(t)
        return t

    def begin(self, w, h):
        """Framebuffer for the scene (direct + ambient HDR targets and depth), sized w x h."""
        mgl = self.mgl
        if self.size != (w, h):
            self.release()
            self.size = (w, h)
            self.direct = self._tex((w, h), 4, "f2")
            self.ambient = self._tex((w, h), 4, "f2")
            self.depth = self.ctx.depth_texture((w, h))
            self.depth.filter = (mgl.NEAREST, mgl.NEAREST)
            self.depth.repeat_x = self.depth.repeat_y = False
            self._targets.append(self.depth)
            self.main_fbo = self.ctx.framebuffer([self.direct, self.ambient], self.depth)
            hw, hh = max(w // 2, 1), max(h // 2, 1)
            self.ao = self._tex((hw, hh), 2, "f4", (mgl.NEAREST, mgl.NEAREST))
            self.ao_blur = self._tex((hw, hh), 2, "f4", (mgl.NEAREST, mgl.NEAREST))
            self.ao_fbo = self.ctx.framebuffer([self.ao])
            self.blur_fbo = self.ctx.framebuffer([self.ao_blur])
            self.comp = self._tex((w, h), 4, "f2")
            self.comp_fbo = self.ctx.framebuffer([self.comp])
            self.hist = [self._tex((w, h), 4, "f2"), self._tex((w, h), 4, "f2")]
            self.hist_fbo = [self.ctx.framebuffer([t]) for t in self.hist]
            self._targets += [self.main_fbo, self.ao_fbo, self.blur_fbo, self.comp_fbo] + self.hist_fbo
            self.history_valid = False
        self.main_fbo.use()
        self.ctx.viewport = (0, 0, w, h)
        return self.main_fbo

    def jitter(self, w, h, enabled):
        """Projection offsets (dx, dy) in clip units for this frame (0 without TAA)."""
        if not enabled:
            return 0.0, 0.0
        jx, jy = jitter(self.frame)
        return 2.0 * jx / w, 2.0 * jy / h

    def finish(self, target, proj, vp, settings, ev_pre, dt, reset=False):
        """
        Run AO, composite, TAA, metering and tone mapping into `target`. proj: this frame's
        (jittered) projection; vp: unjittered view-projection (TAA reprojection).
        """
        mgl = self.mgl
        ctx = self.ctx
        w, h = self.size
        ctx.disable(mgl.DEPTH_TEST | mgl.BLEND | mgl.CULL_FACE)
        inv_proj = _m(np.linalg.inv(proj))
        ao_on = bool(settings.get("ao", True))
        if ao_on:
            self.ao_fbo.use()
            ctx.viewport = (0, 0, self.ao.width, self.ao.height)
            p = self.p_ao
            self.depth.use(0)
            _u(p, "u_depth", 0)
            _u(p, "u_inv_proj", inv_proj)
            _u(p, "u_proj_scale", (float(proj[0, 0]), float(proj[1, 1])))
            _u(p, "u_texel", (1.0 / w, 1.0 / h))
            _u(p, "u_radius", float(settings.get("ao_radius", 1.5)))
            _u(p, "u_frame_rot", (self.frame % 8) / 8.0 * 0.618 if settings.get("taa", True) else 0.0)
            self._vaos[p].render(mgl.TRIANGLES, vertices=3)
            self.blur_fbo.use()
            self.ao.use(0)
            _u(self.p_blur, "u_ao", 0)
            self._vaos[self.p_blur].render(mgl.TRIANGLES, vertices=3)
        # composite
        self.comp_fbo.use()
        ctx.viewport = (0, 0, w, h)
        p = self.p_comp
        self.direct.use(0)
        self.ambient.use(1)
        self.ao_blur.use(2)
        self.depth.use(3)
        for name, unit in (("u_direct", 0), ("u_ambient", 1), ("u_ao", 2), ("u_depth", 3)):
            _u(p, name, unit)
        _u(p, "u_inv_proj", inv_proj)
        _u(p, "u_ao_on", 1.0 if ao_on else 0.0)
        self._vaos[p].render(mgl.TRIANGLES, vertices=3)
        src = self.comp
        # TAA
        taa = bool(settings.get("taa", True))
        if taa:
            nxt = 1 - self.hist_index
            self.hist_fbo[nxt].use()
            p = self.p_taa
            self.comp.use(0)
            self.hist[self.hist_index].use(1)
            self.depth.use(2)
            _u(p, "u_cur", 0)
            _u(p, "u_hist", 1)
            _u(p, "u_depth", 2)
            # Combined in float64: with a still camera this is the identity, so the history is read
            # exactly at pixel centres. Two float32 matrices in the shader drifted by a fraction of a
            # pixel, and resampling the history there every frame blurred the image cumulatively.
            vp64 = np.asarray(vp, np.float64)
            prev = self.prev_vp if self.prev_vp is not None else vp64
            _u(p, "u_reproj", _m(prev @ np.linalg.inv(vp64)))
            _u(p, "u_texel", (1.0 / w, 1.0 / h))
            _u(p, "u_reset", 1.0 if (reset or not self.history_valid or self.prev_vp is None) else 0.0)
            self._vaos[p].render(mgl.TRIANGLES, vertices=3)
            self.hist_index = nxt
            self.history_valid = True
            src = self.hist[nxt]
        else:
            self.history_valid = False
        self.prev_vp = np.asarray(vp, np.float64).copy()
        # auto exposure
        auto = bool(settings.get("auto_exposure", True))
        if auto:
            src.build_mipmaps()
            src.filter = (mgl.LINEAR_MIPMAP_LINEAR, mgl.LINEAR)
            prev, nxt = self._ev[self.frame % 2], self._ev[(self.frame + 1) % 2]
            nxt[1].use()
            ctx.viewport = (0, 0, 1, 1)
            p = self.p_meter
            src.use(0)
            prev[0].use(1)
            _u(p, "u_src", 0)
            _u(p, "u_prev", 1)
            _u(p, "u_lod", float(max(0, int(math.log2(max(w, h) / 32.0)))))
            _u(p, "u_to_nits", 1.0 / exposure_scale(ev_pre))
            _u(p, "u_dt", float(min(max(dt, 0.0), 0.25)))
            _u(p, "u_speed", ADAPT_SPEED)
            _u(p, "u_reset", 0.0 if self.ev_valid else 1.0)
            _u(p, "u_range", (EV_MIN, EV_MAX))
            self._vaos[p].render(mgl.TRIANGLES, vertices=3)
            self.ev_valid = True
            ev_tex = nxt[0]
        else:
            self.ev_valid = False
            ev_tex = self._ev[0][0]
        # tone map into the target
        target.use()
        ctx.viewport = (0, 0, w, h)
        p = self.p_tone
        src.use(0)
        ev_tex.use(1)
        _u(p, "u_src", 0)
        _u(p, "u_ev", 1)
        _u(p, "u_auto", 1.0 if auto else 0.0)
        _u(p, "u_ev_pre", float(ev_pre))
        _u(p, "u_comp", float(settings.get("ev", 0.0)))
        _u(p, "u_mode", TONEMAPPERS.index(settings.get("tonemap", "GT7")) if settings.get("tonemap") in TONEMAPPERS
           else 0)
        _u(p, "u_sharpen", TAA_SHARPEN if taa else 0.0)
        _u(p, "u_texel", (1.0 / w, 1.0 / h))
        _u(p, "u_frame", float(self.frame % 64))
        self._vaos[p].render(mgl.TRIANGLES, vertices=3)
        if auto:
            src.filter = (mgl.LINEAR, mgl.LINEAR)
        self.frame += 1


def _m(m):
    return np.ascontiguousarray(np.asarray(m, np.float64).T, dtype="f4").tobytes()


def _u(prog, name, value):
    if name not in prog:
        return
    u = prog[name]
    if isinstance(value, (bytes, bytearray)):
        u.write(value)
    else:
        u.value = value
