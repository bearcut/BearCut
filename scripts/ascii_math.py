"""3D ASCII math animation frame generator (Python standard library only).

Supports:
  - "lorenz": RK4-integrated 3D Lorenz attractor rotating around the Y axis
  - "torus":  Spinning 3D donut with surface-normal Lambertian shading
  - "wave":   Animated 3D radial wave surface z = sin(sqrt(x^2 + y^2) - t)
"""

from __future__ import annotations

import math
from typing import Literal

RAMP = " .:-=+*#%@"
CHAR_ASPECT = 0.5  # Terminal glyphs are roughly twice as tall as they are wide.


def _lorenz_derivatives(
    x: float, y: float, z: float, sigma: float, rho: float, beta: float
) -> tuple[float, float, float]:
    return (
        sigma * (y - x),
        x * (rho - z) - y,
        x * y - beta * z,
    )


def _sample_lorenz_points(
    steps: int = 2600,
    discard: int = 150,
    dt: float = 0.008,
    sigma: float = 10.0,
    rho: float = 28.0,
    beta: float = 8.0 / 3.0,
) -> list[tuple[float, float, float, int]]:
    """Integrate the Lorenz ODE with RK4 and return centered, normalized points."""
    x, y, z = 0.1, 0.0, 0.0
    raw: list[tuple[float, float, float]] = []

    for i in range(steps):
        k1x, k1y, k1z = _lorenz_derivatives(x, y, z, sigma, rho, beta)
        k2x, k2y, k2z = _lorenz_derivatives(
            x + 0.5 * dt * k1x,
            y + 0.5 * dt * k1y,
            z + 0.5 * dt * k1z,
            sigma,
            rho,
            beta,
        )
        k3x, k3y, k3z = _lorenz_derivatives(
            x + 0.5 * dt * k2x,
            y + 0.5 * dt * k2y,
            z + 0.5 * dt * k2z,
            sigma,
            rho,
            beta,
        )
        k4x, k4y, k4z = _lorenz_derivatives(
            x + dt * k3x,
            y + dt * k3y,
            z + dt * k3z,
            sigma,
            rho,
            beta,
        )
        x += (dt / 6.0) * (k1x + 2.0 * k2x + 2.0 * k3x + k4x)
        y += (dt / 6.0) * (k1y + 2.0 * k2y + 2.0 * k3y + k4y)
        z += (dt / 6.0) * (k1z + 2.0 * k2z + 2.0 * k3z + k4z)

        if i >= discard:
            raw.append((x, y, z))

    n = len(raw)
    # Center on the bounding-box midpoint so both butterfly lobes stay balanced in frame.
    xs = [p[0] for p in raw]
    ys = [p[1] for p in raw]
    zs = [p[2] for p in raw]
    cx = 0.5 * (min(xs) + max(xs))
    cy = 0.5 * (min(ys) + max(ys))
    cz = 0.5 * (min(zs) + max(zs))

    # Map Lorenz axes so the butterfly stands upright (X=x, Y=z, Z=y).
    centered = [(p[0] - cx, p[2] - cz, p[1] - cy) for p in raw]
    # Normalize by bounding sphere radius so no rotation angle ever clips outside [-1, 1].
    max_r = max(math.sqrt(px * px + py * py + pz * pz) for px, py, pz in centered) or 1.0

    half = n // 2
    return [
        (px / max_r, py / max_r, pz / max_r, 1 if idx < half else 2)
        for idx, (px, py, pz) in enumerate(centered)
    ]


def _rotate_y_then_x(
    x: float, y: float, z: float, theta_y: float, tilt_x: float
) -> tuple[float, float, float]:
    cos_y, sin_y = math.cos(theta_y), math.sin(theta_y)
    rx = x * cos_y + z * sin_y
    rz = -x * sin_y + z * cos_y

    cos_x, sin_x = math.cos(tilt_x), math.sin(tilt_x)
    ry = y * cos_x - rz * sin_x
    rz2 = y * sin_x + rz * cos_x
    return rx, ry, rz2


def _generate_lorenz_styled(
    width: int, height: int, num_frames: int
) -> list[list[list[tuple[str, int]]]]:
    points = _sample_lorenz_points()
    tilt_x = 0.35
    cam_dist = 3.2
    # Slightly generous framing fills the 32x15 logo slot while keeping margins.
    scale_x = (width - 2) * 0.56
    scale_y = (height - 1) * 0.56
    cx = (width - 1) * 0.5
    cy = (height - 1) * 0.5

    frames: list[list[list[tuple[str, int]]]] = []
    for k in range(num_frames):
        theta_y = (2.0 * math.pi * k) / num_frames
        zbuf = [[-1e9] * width for _ in range(height)]
        grid = [[(" ", 0) for _ in range(width)] for _ in range(height)]

        projected: list[tuple[int, int, float, int]] = []
        z_min = 1e9
        z_max = -1e9

        for px, py, pz, lobe in points:
            rx, ry, rz = _rotate_y_then_x(px, py, pz, theta_y, tilt_x)
            inv_z = 1.0 / (cam_dist - rz)
            sx = int(round(cx + rx * inv_z * scale_x * cam_dist))
            sy = int(round(cy - ry * inv_z * scale_y * cam_dist))
            if 0 <= sx < width and 0 <= sy < height:
                if rz < z_min:
                    z_min = rz
                if rz > z_max:
                    z_max = rz
                projected.append((sx, sy, rz, lobe))

        z_span = (z_max - z_min) or 1.0
        for sx, sy, rz, lobe in projected:
            if rz > zbuf[sy][sx]:
                zbuf[sy][sx] = rz
                norm_z = (rz - z_min) / z_span
                # Keep drawn points above pure space so the attractor silhouette stays crisp.
                ramp_idx = 1 + int(norm_z * (len(RAMP) - 2))
                ramp_idx = max(1, min(len(RAMP) - 1, ramp_idx))
                # Use lobe/depth mix: foreground or second half pops with accent color.
                tone = 2 if (norm_z > 0.52 or (lobe == 2 and norm_z > 0.30)) else 1
                grid[sy][sx] = (RAMP[ramp_idx], tone)

        frames.append(grid)
    return frames


def _generate_torus_styled(
    width: int, height: int, num_frames: int
) -> list[list[list[tuple[str, int]]]]:
    r1 = 0.52
    r2 = 1.05
    k2 = 3.6
    # Light vector normalized
    lx, ly, lz = 0.0, 0.7071, -0.7071

    frames: list[list[list[tuple[str, int]]]] = []
    scale_x = width * 0.62
    scale_y = height * 0.62 * (2.0 * CHAR_ASPECT)
    cx = (width - 1) * 0.5
    cy = (height - 1) * 0.5

    for f in range(num_frames):
        angle_a = 0.45 + 0.18 * math.sin((2.0 * math.pi * f) / num_frames)
        angle_b = (2.0 * math.pi * f) / num_frames
        cos_a, sin_a = math.cos(angle_a), math.sin(angle_a)
        cos_b, sin_b = math.cos(angle_b), math.sin(angle_b)

        zbuf = [[-1e9] * width for _ in range(height)]
        grid = [[(" ", 0) for _ in range(width)] for _ in range(height)]

        theta = 0.0
        while theta < 2.0 * math.pi:
            cos_t, sin_t = math.cos(theta), math.sin(theta)
            circle_x = r2 + r1 * cos_t
            circle_y = r1 * sin_t

            phi = 0.0
            while phi < 2.0 * math.pi:
                cos_p, sin_p = math.cos(phi), math.sin(phi)
                x = circle_x * (cos_b * cos_p + sin_a * sin_b * sin_p) - circle_y * cos_a * sin_b
                y = circle_x * (sin_b * cos_p - sin_a * cos_b * sin_p) + circle_y * cos_a * cos_b
                z = k2 + cos_a * circle_x * sin_p + circle_y * sin_a
                ooz = 1.0 / z

                sx = int(round(cx + scale_x * ooz * x * 1.65))
                sy = int(round(cy - scale_y * ooz * y * 1.65 + 1.0))

                if 0 <= sx < width and 0 <= sy < height and ooz > zbuf[sy][sx]:
                    nx = cos_t * (cos_b * cos_p + sin_a * sin_b * sin_p) - sin_t * cos_a * sin_b
                    ny = cos_t * (sin_b * cos_p - sin_a * cos_b * sin_p) + sin_t * cos_a * cos_b
                    nz = cos_a * cos_t * sin_p + sin_t * sin_a
                    lum = nx * lx + ny * ly - nz * lz
                    if lum > 0.0:
                        zbuf[sy][sx] = ooz
                        idx = 1 + int(min(1.0, lum) * (len(RAMP) - 2))
                        tone = 2 if lum > 0.55 else 1
                        grid[sy][sx] = (RAMP[idx], tone)
                phi += 0.08
            theta += 0.14

        frames.append(grid)
    return frames


def _generate_wave_styled(
    width: int, height: int, num_frames: int
) -> list[list[list[tuple[str, int]]]]:
    frames: list[list[list[tuple[str, int]]]] = []
    tilt_x = 0.62
    cam_dist = 4.2
    cx = (width - 1) * 0.5
    cy = (height - 1) * 0.5

    for f in range(num_frames):
        phase = (2.0 * math.pi * f) / num_frames
        zbuf = [[-1e9] * width for _ in range(height)]
        grid = [[(" ", 0) for _ in range(width)] for _ in range(height)]

        steps = 30
        for iy in range(steps):
            wy = -1.35 + (2.7 * iy) / (steps - 1)
            for ix in range(steps):
                wx = -1.35 + (2.7 * ix) / (steps - 1)
                dist = math.sqrt(wx * wx + wy * wy)
                wz = 0.36 * math.sin(dist * 5.2 - phase)

                rx, ry, rz = _rotate_y_then_x(wx, wz, wy, 0.35, tilt_x)
                inv_z = 1.0 / (cam_dist - rz)
                sx = int(round(cx + rx * inv_z * width * 1.15))
                sy = int(round(cy - ry * inv_z * height * 1.15 * (2.0 * CHAR_ASPECT)))
                if 0 <= sx < width and 0 <= sy < height and rz > zbuf[sy][sx]:
                    zbuf[sy][sx] = rz
                    norm_h = (wz / 0.36 + 1.0) * 0.5
                    idx = 1 + int(norm_h * (len(RAMP) - 2))
                    idx = max(1, min(len(RAMP) - 1, idx))
                    tone = 2 if norm_h > 0.55 else 1
                    grid[sy][sx] = (RAMP[idx], tone)

        frames.append(grid)
    return frames


def generate_styled_frames(
    mode: Literal["lorenz", "torus", "wave"] | str = "lorenz",
    width: int = 32,
    height: int = 15,
    num_frames: int = 30,
) -> list[list[list[tuple[str, int]]]]:
    """Return frames as [frame][row][col] -> (char, tone_id).

    tone_id: 0 = space, 1 = back/dim accent, 2 = front/primary accent.
    """
    normalized = mode.strip().lower()
    if normalized == "lorenz":
        return _generate_lorenz_styled(width, height, num_frames)
    if normalized == "torus":
        return _generate_torus_styled(width, height, num_frames)
    if normalized == "wave":
        return _generate_wave_styled(width, height, num_frames)
    raise ValueError(f"Unsupported ASCII math mode: {mode!r} (choose 'lorenz', 'torus', or 'wave')")


def generate_frames(
    mode: str = "lorenz",
    width: int = 32,
    height: int = 15,
    num_frames: int = 30,
) -> list[list[str]]:
    """Public interface returning plain ASCII frames of exact shape [num_frames][height] with len(row)==width."""
    styled = generate_styled_frames(mode=mode, width=width, height=height, num_frames=num_frames)
    return [["".join(ch for ch, _ in row) for row in frame] for frame in styled]


if __name__ == "__main__":
    test_frames = generate_frames("lorenz", 32, 15, 30)
    assert len(test_frames) == 30
    assert all(len(fr) == 15 and all(len(line) == 32 for line in fr) for fr in test_frames)
    print(f"OK: {len(test_frames)} frames of 32x15. Sample frame 0:")
    print("\n".join(test_frames[0]))
