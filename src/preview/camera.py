"""Cameras for the Real preview (BeamNG frame, z up). Matrices are row-major numpy (upload transposed)."""
import math
from dataclasses import dataclass

import numpy as np

EYE_HEIGHT = 1.5        # m above the terrain in driver-eye mode


def perspective(fov_y_deg, aspect, near, far):
    f = 1.0 / math.tan(math.radians(fov_y_deg) / 2.0)
    m = np.zeros((4, 4), np.float64)
    m[0, 0] = f / max(aspect, 1e-6)
    m[1, 1] = f
    m[2, 2] = (far + near) / (near - far)
    m[2, 3] = 2.0 * far * near / (near - far)
    m[3, 2] = -1.0
    return m


def look_at(eye, target, up=(0.0, 0.0, 1.0)):
    eye, target, up = (np.asarray(v, np.float64) for v in (eye, target, up))
    f = target - eye
    f /= max(np.linalg.norm(f), 1e-12)
    s = np.cross(f, up)
    if np.linalg.norm(s) < 1e-9:              # looking straight up/down
        s = np.cross(f, (0.0, 1.0, 0.0))
    s /= np.linalg.norm(s)
    u = np.cross(s, f)
    m = np.eye(4)
    m[0, :3], m[1, :3], m[2, :3] = s, u, -f
    m[:3, 3] = -m[:3, :3] @ eye
    return m


def ortho(left, right, bottom, top, near, far):
    m = np.eye(4)
    m[0, 0] = 2.0 / (right - left)
    m[1, 1] = 2.0 / (top - bottom)
    m[2, 2] = -2.0 / (far - near)
    m[0, 3] = -(right + left) / (right - left)
    m[1, 3] = -(top + bottom) / (top - bottom)
    m[2, 3] = -(far + near) / (far - near)
    return m


def direction(yaw_deg, pitch_deg):
    """Unit vector for a heading (degrees clockwise from north, +y) and pitch (degrees up)."""
    y, p = math.radians(yaw_deg), math.radians(pitch_deg)
    return np.array([math.sin(y) * math.cos(p), math.cos(y) * math.cos(p), math.sin(p)])


@dataclass
class Camera:
    """
    One camera with two modes. Orbit: looks at `center` from `distance` at heading `yaw` and
    elevation `pitch` (degrees). Fly: stands at `position` looking along yaw/pitch.
    """
    mode: str = "orbit"
    center: tuple = (500.0, 500.0, 0.0)
    distance: float = 1500.0
    yaw: float = 225.0              # heading the camera looks along (degrees from north, clockwise)
    pitch: float = -35.0            # degrees (negative looks down)
    position: tuple = (0.0, 0.0, 100.0)
    fov: float = 55.0
    eye_height: bool = False        # fly mode: stay EYE_HEIGHT above the terrain

    def forward(self):
        return direction(self.yaw, self.pitch)

    def eye(self):
        if self.mode == "fly":
            return np.asarray(self.position, np.float64)
        return np.asarray(self.center, np.float64) - self.forward() * self.distance

    def target(self):
        return self.eye() + self.forward()

    def view(self):
        return look_at(self.eye(), self.target())

    def near_far(self, ground_z=None, extent=1000.0):
        """Clip planes: near grows with the height above the ground (keeps depth precision)."""
        e = self.eye()
        above = abs(e[2] - ground_z) if ground_z is not None else (self.distance if self.mode == "orbit" else 10.0)
        near = float(np.clip(above * 0.02, 0.05, 20.0))
        far = float(max(np.linalg.norm(e[:2] - np.asarray(self.center, np.float64)[:2]) + 4.0 * extent,
                        extent * 3.0, near * 100.0))
        return near, far

    def projection(self, aspect, ground_z=None, extent=1000.0):
        near, far = self.near_far(ground_z, extent)
        return perspective(self.fov, aspect, near, far)

    # -- interaction -------------------------------------------------------------------------
    def rotate(self, d_yaw, d_pitch):
        self.yaw = (self.yaw + d_yaw) % 360.0
        lo, hi = (-89.0, -2.0) if self.mode == "orbit" else (-89.0, 89.0)
        self.pitch = float(np.clip(self.pitch + d_pitch, lo, hi))

    def zoom(self, factor):
        self.distance = float(np.clip(self.distance * factor, 2.0, 50000.0))

    def pan(self, dx, dy):
        """Orbit: move the centre across the ground by a fraction of the distance."""
        f = self.forward()
        right = np.array([f[1], -f[0], 0.0])
        right /= max(np.linalg.norm(right), 1e-12)
        ahead = np.array([f[0], f[1], 0.0])
        ahead /= max(np.linalg.norm(ahead), 1e-12)
        c = np.asarray(self.center, np.float64) + (right * dx + ahead * dy) * self.distance
        self.center = tuple(c)

    def move(self, forward, right, up, height_fn=None):
        """Fly: move in the camera's frame (metres); clamps to the ground (+ eye height)."""
        f = self.forward()
        r = np.array([f[1], -f[0], 0.0])
        r /= max(np.linalg.norm(r), 1e-12)
        if self.eye_height:
            f = np.array([f[0], f[1], 0.0])
            f /= max(np.linalg.norm(f), 1e-12)
            up = 0.0
        p = np.asarray(self.position, np.float64) + f * forward + r * right + np.array([0, 0, up])
        self.position = tuple(self.clamp(p, height_fn))

    def clamp(self, p, height_fn):
        p = np.array(p, np.float64)
        if height_fn is not None:
            g = float(height_fn(p[0], p[1]))
            if self.eye_height:
                p[2] = g + EYE_HEIGHT
            else:
                p[2] = max(p[2], g + 0.5)
        return p

    def to_fly(self, height_fn=None):
        """Switch to fly mode from where the orbit camera is."""
        if self.mode == "fly":
            return
        self.position = tuple(self.clamp(self.eye(), height_fn))
        self.mode = "fly"

    def to_orbit(self, height_fn=None):
        """Switch to orbit mode around the point the fly camera looks at."""
        if self.mode == "orbit":
            return
        e = np.asarray(self.position, np.float64)
        f = self.forward()
        ground = float(height_fn(e[0], e[1])) if height_fn is not None else 0.0
        dist = 200.0 if f[2] > -0.05 else min((e[2] - ground) / -f[2], 5000.0)
        self.center = tuple(e + f * max(dist, 5.0))
        self.distance = max(dist, 5.0)
        self.pitch = min(self.pitch, -5.0)
        self.mode = "orbit"
