"""Compile a Pure SVG profile README: Bare GitHub README -> Flying Letters -> Bad Apple ASCII -> Back.

Python 3.12+ standard library only.
Pluggable ASCII backends:
  - chafa  (open-source C symbol-matching converter, if installed)
  - jp2a   (open-source C JPEG-to-ASCII converter, if installed)
  - ffmpeg (always-available built-in raw gray8 -> contrast/gamma/edge/dither pipeline)
  - auto   (prefers chafa -> jp2a -> ffmpeg)

Usage:
  # Preview immediately with synthetic Bad Apple-style silhouettes:
  python scripts/build_bad_apple_svg.py --demo

  # Build from your downloaded MP4 (first 30s at 8 FPS):
  python scripts/build_bad_apple_svg.py --input input/bad_apple.mp4 --backend auto --duration 30 --fps 8
"""

from __future__ import annotations

import argparse
import gzip
import math
import shutil
import subprocess
import sys
import tempfile
import tomllib
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG = ROOT_DIR / "config_bad_apple.toml"
ASSETS_DIR = ROOT_DIR / "assets"

SANS_STACK = (
    '-apple-system, BlinkMacSystemFont, "Segoe UI", "Noto Sans", Helvetica, Arial, sans-serif'
)
MONO_STACK = (
    'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace'
)

RAMP_PRESETS = {
    "classic": " .:-=+*#%@",
    "minimal": " .:#@",
    "dense": " .'`^\",:;Il!i><~+_-?][}{1)(|\\/tfjrxnuvczXYUJCLQ0OZmwqpdbkhao*#MW&8%B@$",
    "blocks": " ░▒▓█",
}

CANVAS_W = 840
CANVAS_H = 440
ASCII_FONT_SIZE = 13.0
ASCII_CHAR_W = 7.8   # 0.6em locked advance across OSes
ASCII_LINE_H = 15.6

BAYER_4X4 = (
    (0, 8, 2, 10),
    (12, 4, 14, 6),
    (3, 11, 1, 9),
    (15, 7, 13, 5),
)


@dataclass(frozen=True)
class Glyph:
    x: float
    y: float
    ch: str
    size: float
    bold: bool = False
    is_bullet: bool = False


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def _approx_char_width(ch: str, size: float, bold: bool = False) -> float:
    """Proportional advance estimate matching Segoe UI / Helvetica / SF Pro metrics."""
    if ch == " ":
        ratio = 0.30
    elif ch in "ilIj!|.,:;'`":
        ratio = 0.27
    elif ch in "frt()-[]{}":
        ratio = 0.36
    elif ch in "mwMW@":
        ratio = 0.88
    elif ch == "&":
        ratio = 0.72
    elif ch.isupper():
        ratio = 0.66
    elif ch.isdigit():
        ratio = 0.56
    elif ch in "+=~<>":
        ratio = 0.60
    elif ord(ch) > 127:
        ratio = 1.05
    else:
        ratio = 0.53
    return size * ratio * (1.06 if bold else 1.0)


def _layout_bare_readme(readme_cfg: dict[str, Any]) -> tuple[list[Glyph], float, float, float, float]:
    """Compute exact per-character positions for the bare GitHub README disguise.

    Returns (glyphs, rule_y, pad_x, rule_x2, footer_y).
    """
    pad_x = 40.0
    rule_x2 = CANVAS_W - 40.0
    heading_text = str(readme_cfg.get("heading", "Hi there")).strip()
    if readme_cfg.get("wave", True):
        heading_display = f"{heading_text} 👋"
    else:
        heading_display = heading_text

    lines = [str(line) for line in readme_cfg.get("lines", [])]
    footer = str(readme_cfg.get("footer", "")).strip()

    glyphs: list[Glyph] = []
    # Vertically center the bare README block naturally near top-middle like GitHub.
    heading_y = 92.0
    rule_y = heading_y + 16.0

    # Heading glyphs
    cx = pad_x
    h_size = 26.0
    for ch in heading_display:
        w = _approx_char_width(ch, h_size, bold=True)
        if ch != " ":
            glyphs.append(Glyph(x=cx, y=heading_y, ch=ch, size=h_size, bold=True))
        cx += w

    # Bullet lines
    b_size = 15.5
    cur_y = rule_y + 42.0
    line_step = 32.0
    for raw in lines:
        stripped = raw.lstrip()
        if stripped.startswith("- ") or stripped.startswith("* "):
            glyphs.append(Glyph(x=pad_x + 8.0, y=cur_y, ch="•", size=b_size, bold=True, is_bullet=True))
            cx = pad_x + 26.0
            content = stripped[2:]
        else:
            cx = pad_x
            content = raw

        for ch in content:
            w = _approx_char_width(ch, b_size, bold=False)
            if ch != " ":
                glyphs.append(Glyph(x=cx, y=cur_y, ch=ch, size=b_size, bold=False))
            cx += w
        cur_y += line_step

    footer_y = cur_y + 20.0
    if footer:
        f_size = 13.0
        cx = pad_x
        for ch in footer:
            w = _approx_char_width(ch, f_size, bold=False)
            if ch != " ":
                glyphs.append(Glyph(x=cx, y=footer_y, ch=ch, size=f_size, bold=False))
            cx += w

    return glyphs, rule_y, pad_x, rule_x2, footer_y


def _resolve_ramp(ramp_spec: str) -> str:
    return RAMP_PRESETS.get(ramp_spec.strip().lower(), ramp_spec)


def _apply_gray_pipeline(
    raw: bytes,
    cols: int,
    rows: int,
    ramp: str,
    contrast: float,
    gamma: float,
    threshold: float,
    edge_boost: float,
    dither: str,
    invert: bool,
) -> list[str]:
    """Convert raw gray8 frame bytes into ASCII lines with optional Sobel edge boost & dither."""
    vals = [b / 255.0 for b in raw]
    if invert:
        vals = [1.0 - v for v in vals]

    # Contrast + gamma curve around midpoint 0.5
    proc = [0.0] * len(vals)
    inv_gamma = 1.0 / max(0.05, gamma)
    for i, v in enumerate(vals):
        c = (v - 0.5) * contrast + 0.5
        c = max(0.0, min(1.0, c))
        if abs(gamma - 1.0) > 1e-3:
            c = c**inv_gamma
        proc[i] = c

    # Optional Sobel edge magnitude blend for sharp Bad Apple contours
    if edge_boost > 0.0 and cols >= 3 and rows >= 3:
        edged = proc[:]
        for y in range(1, rows - 1):
            row_m = (y - 1) * cols
            row_c = y * cols
            row_p = (y + 1) * cols
            for x in range(1, cols - 1):
                gx = (
                    -proc[row_m + x - 1]
                    + proc[row_m + x + 1]
                    - 2.0 * proc[row_c + x - 1]
                    + 2.0 * proc[row_c + x + 1]
                    - proc[row_p + x - 1]
                    + proc[row_p + x + 1]
                )
                gy = (
                    -proc[row_m + x - 1]
                    - 2.0 * proc[row_m + x]
                    - proc[row_m + x + 1]
                    + proc[row_p + x - 1]
                    + 2.0 * proc[row_p + x]
                    + proc[row_p + x + 1]
                )
                mag = min(1.0, math.sqrt(gx * gx + gy * gy) * 0.5)
                edged[row_c + x] = min(1.0, proc[row_c + x] + edge_boost * mag)
        proc = edged

    n_ramp = len(ramp)
    lines: list[str] = []

    if threshold >= 0.0:
        hi_ch = ramp[-1]
        lo_ch = ramp[0]
        for y in range(rows):
            row_slice = proc[y * cols : (y + 1) * cols]
            lines.append("".join(hi_ch if v >= threshold else lo_ch for v in row_slice))
        return lines

    dither_mode = dither.strip().lower()
    if dither_mode == "floyd":
        buf = proc[:]
        for y in range(rows):
            row_chars: list[str] = []
            for x in range(cols):
                idx = y * cols + x
                old = max(0.0, min(1.0, buf[idx]))
                q_pos = round(old * (n_ramp - 1))
                new = q_pos / max(1, n_ramp - 1)
                err = old - new
                row_chars.append(ramp[int(q_pos)])
                if x + 1 < cols:
                    buf[idx + 1] += err * (7.0 / 16.0)
                if y + 1 < rows:
                    if x > 0:
                        buf[idx + cols - 1] += err * (3.0 / 16.0)
                    buf[idx + cols] += err * (5.0 / 16.0)
                    if x + 1 < cols:
                        buf[idx + cols + 1] += err * (1.0 / 16.0)
            lines.append("".join(row_chars))
        return lines

    for y in range(rows):
        row_chars = []
        for x in range(cols):
            v = proc[y * cols + x]
            if dither_mode == "bayer":
                b_off = (BAYER_4X4[y & 3][x & 3] / 16.0 - 0.5) * (1.0 / max(2, n_ramp))
                v = max(0.0, min(1.0, v + b_off))
            ri = int(round(v * (n_ramp - 1)))
            ri = max(0, min(n_ramp - 1, ri))
            row_chars.append(ramp[ri])
        lines.append("".join(row_chars))
    return lines


def _extract_frames_ffmpeg(
    video_path: Path,
    start: float,
    duration: float,
    fps: int,
    cols: int,
    rows: int,
    ramp: str,
    contrast: float,
    gamma: float,
    threshold: float,
    edge_boost: float,
    dither: str,
    invert: bool,
) -> list[list[str]]:
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found on PATH. Run from WSL or install ffmpeg.")

    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-ss", f"{start:.3f}",
        "-t", f"{duration:.3f}",
        "-i", str(video_path),
        "-vf", f"fps={fps},scale={cols}:{rows}:flags=area",
        "-f", "rawvideo",
        "-pix_fmt", "gray",
        "-",
    ]
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdout is not None and proc.stderr is not None
    frame_bytes = cols * rows
    frames: list[list[str]] = []

    try:
        while True:
            chunk = proc.stdout.read(frame_bytes)
            if len(chunk) < frame_bytes:
                break
            frames.append(
                _apply_gray_pipeline(
                    chunk, cols, rows, ramp, contrast, gamma, threshold, edge_boost, dither, invert
                )
            )
    finally:
        stderr_out = proc.stderr.read().decode("utf-8", errors="replace").strip()
        ret = proc.wait()
        if ret != 0 and not frames:
            raise RuntimeError(f"ffmpeg failed ({ret}): {stderr_out}")

    return frames


def _extract_frames_external(
    backend: str,
    video_path: Path,
    start: float,
    duration: float,
    fps: int,
    cols: int,
    rows: int,
    ramp: str,
    invert: bool,
) -> list[list[str]]:
    ffmpeg = shutil.which("ffmpeg")
    tool = shutil.which(backend)
    if not ffmpeg:
        raise RuntimeError("ffmpeg not found on PATH.")
    if not tool:
        raise RuntimeError(f"Requested backend {backend!r} is not installed on PATH.")

    ext = "png" if backend == "chafa" else "jpg"
    with tempfile.TemporaryDirectory(prefix="bad_apple_") as tmp:
        tmp_dir = Path(tmp)
        vf = f"fps={fps}"
        if invert:
            vf += ",negate"
        subprocess.run(
            [
                ffmpeg,
                "-hide_banner",
                "-loglevel", "error",
                "-ss", f"{start:.3f}",
                "-t", f"{duration:.3f}",
                "-i", str(video_path),
                "-vf", vf,
                str(tmp_dir / f"frame_%05d.{ext}"),
            ],
            check=True,
        )
        img_paths = sorted(tmp_dir.glob(f"frame_*.{ext}"))
        frames: list[list[str]] = []
        for img in img_paths:
            if backend == "chafa":
                res = subprocess.run(
                    [
                        tool,
                        "-f", "symbols",
                        "--symbols", "ascii",
                        "--colors", "none",
                        "--size", f"{cols}x{rows}",
                        str(img),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                raw_lines = res.stdout.splitlines()[:rows]
            else:
                res = subprocess.run(
                    [
                        tool,
                        f"--width={cols}",
                        f"--height={rows}",
                        f"--chars={ramp}",
                        str(img),
                    ],
                    capture_output=True,
                    text=True,
                    check=True,
                )
                raw_lines = res.stdout.splitlines()[:rows]

            padded = [line[:cols].ljust(cols) for line in raw_lines]
            while len(padded) < rows:
                padded.append(" " * cols)
            frames.append(padded)
        return frames


def _generate_demo_frames(
    duration: float,
    fps: int,
    cols: int,
    rows: int,
    ramp: str,
) -> list[list[str]]:
    """Synthesize a crisp Bad Apple-inspired monochrome silhouette for pipeline testing."""
    num_frames = max(1, int(round(duration * fps)))
    frames: list[list[str]] = []
    aspect = 2.0  # account for terminal glyph height/width

    for f in range(num_frames):
        t = f / fps
        # Smooth sweeping phases mimicking Bad Apple silhouettes
        phase = t * 0.55
        cx = 0.0 + 0.36 * math.sin(phase * 1.4)
        cy = 0.05 + 0.14 * math.sin(phase * 2.1)
        apple_r = 0.56 + 0.06 * math.sin(phase * 3.0)
        bite_angle = phase * 1.9
        bx = cx + math.cos(bite_angle) * 0.50
        by = cy + math.sin(bite_angle) * 0.36
        ring_r = 0.85 + 0.12 * math.sin(phase * 4.0)

        lines: list[str] = []
        for y in range(rows):
            ny = ((y / max(1, rows - 1)) * 2.0 - 1.0)
            row_chars: list[str] = []
            for x in range(cols):
                nx = (((x / max(1, cols - 1)) * 2.0 - 1.0) * aspect) * 0.58

                # Classic apple silhouette (two lobes + top stem + moving bite)
                d_left = math.hypot((nx - (cx - 0.18)) * 1.05, (ny - cy) * 1.0)
                d_right = math.hypot((nx - (cx + 0.18)) * 1.05, (ny - cy) * 1.0)
                in_body = min(d_left, d_right) < apple_r * 0.88
                # Bite cutout orbiting the silhouette
                d_bite = math.hypot(nx - bx, ny - by)
                in_bite = d_bite < 0.24
                # Curved stem at top
                in_stem = abs(nx - (cx + 0.04 + 0.14 * max(0.0, -(ny - (cy - apple_r * 0.72))))) < 0.05 and (cy - apple_r * 1.15) < ny < (cy - apple_r * 0.65)
                # Orbiting droplets
                orbit_hit = False
                for k in range(5):
                    ang = phase * 2.2 + k * (2.0 * math.pi / 5.0)
                    ox = math.cos(ang) * 0.92
                    oy = math.sin(ang) * 0.72
                    if math.hypot(nx - ox, ny - oy) < 0.13:
                        orbit_hit = True
                        break
                # Pulsing outer halo ring
                d_ring = abs(math.hypot(nx, ny) - ring_r)
                in_ring = d_ring < 0.055 and (math.sin(math.atan2(ny, nx) * 6.0 - phase * 4.0) > -0.2)

                val = 0.0
                if (in_body and not in_bite) or in_stem:
                    # Slight shading toward rim so ASCII ramp shows contour
                    edge = min(d_left, d_right) / (apple_r * 0.88)
                    val = 1.0 if edge < 0.82 else 0.65
                elif orbit_hit:
                    val = 0.92
                elif in_ring:
                    val = 0.55

                ri = int(round(val * (len(ramp) - 1)))
                row_chars.append(ramp[max(0, min(len(ramp) - 1, ri))])
            lines.append("".join(row_chars))
        frames.append(lines)
    return frames


def _choose_backend(requested: str) -> str:
    req = requested.strip().lower()
    if req != "auto":
        return req
    for candidate in ("chafa", "jp2a"):
        if shutil.which(candidate):
            return candidate
    return "ffmpeg"


def _frame_active_cells(
    frame: list[str],
    origin_x: float,
    origin_y: float,
    char_w: float,
    line_h: float,
) -> list[tuple[float, float, str]]:
    cells: list[tuple[float, float, str]] = []
    for r, row in enumerate(frame):
        for c, ch in enumerate(row):
            if ch != " ":
                cells.append((origin_x + c * char_w, origin_y + r * line_h, ch))
    return cells


def _pair_nearest(
    sources: list[Glyph],
    targets: list[tuple[float, float, str]],
) -> list[tuple[Glyph, tuple[float, float, str] | None]]:
    """Greedy spatial pairing so flying letters take clean, readable arcs."""
    if not targets:
        return [(g, None) for g in sources]

    available = list(range(len(targets)))
    pairs: list[tuple[Glyph, tuple[float, float, str] | None]] = []

    # Sample evenly across targets if there are many more target cells than README letters.
    if len(available) > len(sources):
        step = len(available) / max(1, len(sources))
        available = [int(i * step) for i in range(len(sources))]

    used: set[int] = set()
    for g in sources:
        best_idx: int | None = None
        best_d2 = 1e18
        for idx in available:
            if idx in used:
                continue
            tx, ty, _ = targets[idx]
            d2 = (tx - g.x) ** 2 + (ty - g.y) ** 2
            if d2 < best_d2:
                best_d2 = d2
                best_idx = idx
        if best_idx is not None:
            used.add(best_idx)
            pairs.append((g, targets[best_idx]))
        else:
            pairs.append((g, None))
    return pairs


def _merge_identical_frames(frames: list[list[str]]) -> list[tuple[list[str], int]]:
    """Collapse consecutive identical frames into (frame, repeat_count) to shrink SVG bytes."""
    if not frames:
        return []
    merged: list[tuple[list[str], int]] = []
    prev = frames[0]
    count = 1
    for fr in frames[1:]:
        if fr == prev:
            count += 1
        else:
            merged.append((prev, count))
            prev = fr
            count = 1
    merged.append((prev, count))
    return merged


def _render_ascii_frame_group(
    frame: list[str],
    origin_x: float,
    origin_y: float,
    char_w: float,
    line_h: float,
    delay: float,
    dur: float,
    repeat: int = 1,
    is_final_hold: bool = False,
) -> str:
    rows_svg: list[str] = []
    for r, row in enumerate(frame):
        first = next((i for i, ch in enumerate(row) if ch != " "), None)
        if first is None:
            continue
        last = max(i for i, ch in enumerate(row) if ch != " ")
        trimmed = row[first : last + 1]
        rx = round(origin_x + first * char_w)
        ry = round(origin_y + r * line_h)
        rows_svg.append(f'<text x="{rx}" y="{ry}">{_esc(trimmed)}</text>')
    if is_final_hold:
        return f'<g>{"".join(rows_svg)}</g>'
    if repeat == 1:
        return f'<g style="animation-delay:{delay:.3f}s">{"".join(rows_svg)}</g>'
    return f'<g style="animation-delay:{delay:.3f}s;animation-duration:{dur:.3f}s">{"".join(rows_svg)}</g>'


def _render_bare_layer(
    glyphs: list[Glyph],
    rule_y: float,
    pad_x: float,
    rule_x2: float,
    layer_id: str,
) -> str:
    parts = [f'<line x1="{pad_x:.1f}" y1="{rule_y:.1f}" x2="{rule_x2:.1f}" y2="{rule_y:.1f}" class="rule"/>']
    for g in glyphs:
        cls = "br-b" if g.bold else "br-t"
        parts.append(
            f'<text x="{g.x:.1f}" y="{g.y:.1f}" class="{cls}" font-size="{g.size:.1f}">{_esc(g.ch)}</text>'
        )
    return f'<g id="{layer_id}">{"".join(parts)}</g>'


def build_svg(
    config: dict[str, Any],
    frames: list[list[str]],
    theme: dict[str, Any],
    fps: int,
    cols: int,
    rows: int,
    intro_hold: float,
    trans_in: float,
    trans_out: float,
) -> str:
    readme_cfg = config.get("readme", {})
    glyphs, rule_y, pad_x, rule_x2, _ = _layout_bare_readme(readme_cfg)

    # Center ASCII stage cleanly on the 840x440 canvas
    ascii_font = ASCII_FONT_SIZE
    ascii_char_w = ASCII_CHAR_W
    ascii_line_h = ASCII_LINE_H
    if cols * ascii_char_w > CANVAS_W - 48:
        scale = (CANVAS_W - 48) / (cols * ascii_char_w)
        ascii_font *= scale
        ascii_char_w *= scale
        ascii_line_h *= scale
    if rows * ascii_line_h > CANVAS_H - 44:
        scale = (CANVAS_H - 44) / (rows * ascii_line_h)
        ascii_font *= scale
        ascii_char_w *= scale
        ascii_line_h *= scale

    stage_w = cols * ascii_char_w
    stage_h = rows * ascii_line_h
    origin_x = (CANVAS_W - stage_w) * 0.5
    origin_y = (CANVAS_H - stage_h) * 0.5 + ascii_font * 0.8

    # Pick landing frame (skip initial completely blank frames if MP4 starts black)
    landing_idx = next(
        (i for i, fr in enumerate(frames) if sum(1 for ch in "".join(fr) if ch != " ") >= 25),
        0,
    )
    landing_cells = _frame_active_cells(frames[landing_idx], origin_x, origin_y, ascii_char_w, ascii_line_h)
    # Pick departure frame for return flight (prefer last non-empty frame)
    out_idx = next(
        (i for i in range(len(frames) - 1, -1, -1) if sum(1 for ch in "".join(frames[i]) if ch != " ") >= 25),
        len(frames) - 1,
    )
    out_cells = _frame_active_cells(frames[out_idx], origin_x, origin_y, ascii_char_w, ascii_line_h)

    t_fly_in_start = intro_hold
    t_ba_start = t_fly_in_start + trans_in
    ba_dur = len(frames) / float(fps)
    t_ba_end = t_ba_start + ba_dur
    t_fly_out_start = t_ba_end
    t_outro_in = t_fly_out_start + trans_out

    # Flying IN transition CSS & elements
    in_pairs = _pair_nearest(glyphs, landing_cells)
    fly_css: list[str] = []
    fly_in_elems: list[str] = []
    for i, (g, target) in enumerate(in_pairs):
        # Wave stagger left-to-right + subtle deterministic swirl
        norm_x = max(0.0, min(1.0, (g.x - pad_x) / max(1.0, CANVAS_W - 2 * pad_x)))
        delay = t_fly_in_start + norm_x * 0.36 + ((i * 37) % 10) * 0.012
        dur = max(0.55, trans_in - (delay - t_fly_in_start) - 0.02)
        swirl = ((i % 7) - 3) * 18.0
        rot = ((i % 9) - 4) * 28.0
        if target is not None:
            tx, ty, _ = target
            dx = tx - g.x
            dy = ty - g.y
            end_op = 1.0
        else:
            dx = ((i % 11) - 5) * 42.0
            dy = 90.0 + (i % 5) * 24.0
            end_op = 0.0
        mx = dx * 0.48 + swirl
        my = dy * 0.42 - 36.0 - (i % 4) * 14.0
        fly_css.append(
            f"@keyframes i{i}{{0%{{transform:translate(0,0) rotate(0deg);opacity:1}}"
            f"48%{{transform:translate({mx:.0f}px,{my:.0f}px) rotate({rot:.0f}deg);opacity:.95}}"
            f"100%{{transform:translate({dx:.0f}px,{dy:.0f}px) rotate(0deg);opacity:{end_op:.0f}}}}}"
        )
        cls = "br-b" if g.bold else "br-t"
        fly_in_elems.append(
            f'<text x="{g.x:.1f}" y="{g.y:.1f}" class="{cls}" font-size="{g.size:.1f}" '
            f'style="transform-box:fill-box;transform-origin:center;'
            f'animation:i{i} {dur:.2f}s cubic-bezier(.22,1,.36,1) {delay:.2f}s 1 forwards">'
            f"{_esc(g.ch)}</text>"
        )

    # Flying OUT transition CSS & elements (back to bare README!)
    out_pairs = _pair_nearest(glyphs, out_cells)
    fly_out_elems: list[str] = []
    for i, (g, src) in enumerate(out_pairs):
        norm_x = max(0.0, min(1.0, (g.x - pad_x) / max(1.0, CANVAS_W - 2 * pad_x)))
        delay = t_fly_out_start + (1.0 - norm_x) * 0.32 + ((i * 29) % 9) * 0.014
        dur = max(0.55, trans_out - (delay - t_fly_out_start) - 0.02)
        swirl = ((i % 5) - 2) * 20.0
        rot = ((i % 9) - 4) * -26.0
        if src is not None:
            sx, sy, _ = src
            dx = g.x - sx
            dy = g.y - sy
            start_x, start_y = sx, sy
            start_op = 1.0
        else:
            start_x = g.x + ((i % 7) - 3) * 35.0
            start_y = g.y + 70.0
            dx = g.x - start_x
            dy = g.y - start_y
            start_op = 0.0
        mx = dx * 0.45 + swirl
        my = dy * 0.50 - 30.0 - (i % 3) * 16.0
        fly_css.append(
            f"@keyframes o{i}{{0%{{transform:translate(0,0) rotate({rot:.0f}deg);opacity:{start_op:.0f}}}"
            f"50%{{transform:translate({mx:.0f}px,{my:.0f}px) rotate({rot * 0.4:.0f}deg);opacity:.95}}"
            f"100%{{transform:translate({dx:.0f}px,{dy:.0f}px) rotate(0deg);opacity:1}}}}"
        )
        cls = "br-b" if g.bold else "br-t"
        fly_out_elems.append(
            f'<text x="{start_x:.1f}" y="{start_y:.1f}" class="{cls}" font-size="{g.size:.1f}" '
            f'style="opacity:0;transform-box:fill-box;transform-origin:center;'
            f'animation:o{i} {dur:.2f}s cubic-bezier(.22,1,.36,1) {delay:.2f}s 1 forwards">'
            f"{_esc(g.ch)}</text>"
        )

    # Render merged Bad Apple ASCII frames
    merged = _merge_identical_frames(frames)
    ba_parts: list[str] = []
    cur_t = t_ba_start
    # Slight overlap (2ms) prevents blank 1-tick flashes across 60Hz VSync frame boundaries.
    base_frame_dur = 1.0 / float(fps) + 0.002
    for fr, repeat in merged:
        fdur = repeat / float(fps)
        ba_parts.append(
            _render_ascii_frame_group(fr, origin_x, origin_y, ascii_char_w, ascii_line_h, cur_t, fdur + 0.002, repeat=repeat)
        )
        cur_t += fdur

    intro_layer = _render_bare_layer(glyphs, rule_y, pad_x, rule_x2, "intro-readme")
    outro_layer = _render_bare_layer(glyphs, rule_y, pad_x, rule_x2, "outro-readme")

    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {CANVAS_W} {CANVAS_H}" width="{CANVAS_W}" height="{CANVAS_H}" role="img" aria-label="GitHub profile README">
  <title>bearcut</title>
  <style>
    .br-t {{ font-family: {SANS_STACK}; fill: {theme["text"]}; font-weight: 400; }}
    .br-b {{ font-family: {SANS_STACK}; fill: {theme["text"]}; font-weight: 600; }}
    .rule {{ stroke: {theme["rule"]}; stroke-width: 1; }}
    #ba-stage text {{ font-family: {MONO_STACK}; font-size: {ascii_font:.2f}px; fill: {theme["ascii"]}; }}
    @keyframes snap-in {{ 0% {{ opacity: 0; }} 100% {{ opacity: 1; }} }}
    @keyframes snap-out {{ 0% {{ opacity: 1; }} 100% {{ opacity: 0; }} }}
    @keyframes ba-flash {{ 0% {{ opacity: 1; }} 100% {{ opacity: 0; }} }}
    #intro-readme {{
      animation: snap-out 0.01s step-end {t_fly_in_start:.3f}s 1 forwards;
    }}
    #fly-in {{
      opacity: 0;
      animation:
        snap-in 0.01s step-end {t_fly_in_start:.3f}s 1 forwards,
        snap-out 0.01s step-end {t_ba_start:.3f}s 1 forwards;
    }}
    #ba-stage {{
      opacity: 0;
      animation:
        snap-in 0.01s step-end {t_ba_start:.3f}s 1 forwards,
        snap-out 0.01s step-end {t_ba_end:.3f}s 1 forwards;
    }}
    #ba-stage > g {{
      opacity: 0;
      animation: ba-flash {base_frame_dur:.4f}s step-end 1 forwards;
    }}
    #fly-out {{
      opacity: 0;
      animation:
        snap-in 0.01s step-end {t_fly_out_start:.3f}s 1 forwards,
        snap-out 0.01s step-end {t_outro_in:.3f}s 1 forwards;
    }}
    #outro-readme {{
      opacity: 0;
      animation: snap-in 0.01s step-end {t_outro_in:.3f}s 1 forwards;
    }}
    {"".join(fly_css)}
  </style>
  <rect x="0" y="0" width="{CANVAS_W}" height="{CANVAS_H}" fill="{theme["bg"]}"/>
  {intro_layer}
  <g id="fly-in">{"".join(fly_in_elems)}</g>
  <g id="ba-stage" xml:space="preserve">{"".join(ba_parts)}</g>
  <g id="fly-out">{"".join(fly_out_elems)}</g>
  {outro_layer}
</svg>
"""


def _validate_svg(path: Path) -> tuple[int, int]:
    raw = path.read_text(encoding="utf-8")
    ET.parse(path)
    low = raw.lower()
    if "<script" in low:
        raise ValueError(f"{path} contains forbidden <script>")
    if "<foreignobject" in low:
        raise ValueError(f"{path} contains forbidden <foreignObject>")
    stripped = raw.replace('xmlns="http://www.w3.org/2000/svg"', "")
    if "http://" in stripped or "https://" in stripped:
        raise ValueError(f"{path} contains external URL outside xmlns")
    raw_bytes = path.stat().st_size
    gz_bytes = len(gzip.compress(raw.encode("utf-8"), compresslevel=9))
    return raw_bytes, gz_bytes


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Build Bare-README -> Flying Letters -> Bad Apple ASCII -> Back Pure SVGs."
    )
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG)
    parser.add_argument("--input", type=Path, default=ROOT_DIR / "input" / "bad_apple.mp4")
    parser.add_argument("--backend", choices=("auto", "ffmpeg", "chafa", "jp2a"), default=None)
    parser.add_argument("--start", type=float, default=None)
    parser.add_argument("--duration", type=float, default=None)
    parser.add_argument("--fps", type=int, default=None)
    parser.add_argument("--cols", type=int, default=None)
    parser.add_argument("--rows", type=int, default=None)
    parser.add_argument("--ramp", type=str, default=None)
    parser.add_argument("--contrast", type=float, default=None)
    parser.add_argument("--gamma", type=float, default=None)
    parser.add_argument("--threshold", type=float, default=None)
    parser.add_argument("--edge-boost", type=float, default=None)
    parser.add_argument("--dither", choices=("none", "bayer", "floyd"), default=None)
    parser.add_argument("--invert", action="store_true", help="Invert luminance (draw dark background as dense chars).")
    parser.add_argument("--intro-hold", type=float, default=None)
    parser.add_argument("--transition-in", type=float, default=None)
    parser.add_argument("--transition-out", type=float, default=None)
    parser.add_argument("--theme", choices=("both", "dark", "light"), default="both")
    parser.add_argument("--demo", action="store_true", help="Use synthetic silhouettes instead of MP4.")
    parser.add_argument("--svg-budget-kb", type=int, default=800)
    args = parser.parse_args()

    with args.config.open("rb") as fh:
        config = tomllib.load(fh)

    ascii_cfg = config.get("ascii", {})
    anim_cfg = config.get("animation", {})
    themes_cfg = config["themes"]

    backend = _choose_backend(args.backend or str(ascii_cfg.get("backend", "auto")))
    start = args.start if args.start is not None else float(ascii_cfg.get("start", 0.0))
    duration = args.duration if args.duration is not None else float(ascii_cfg.get("duration", 30.0))
    fps = args.fps if args.fps is not None else int(ascii_cfg.get("fps", 8))
    cols = args.cols if args.cols is not None else int(ascii_cfg.get("cols", 64))
    rows = args.rows if args.rows is not None else int(ascii_cfg.get("rows", 24))
    ramp = _resolve_ramp(args.ramp or str(ascii_cfg.get("ramp", "classic")))
    contrast = args.contrast if args.contrast is not None else float(ascii_cfg.get("contrast", 1.25))
    gamma = args.gamma if args.gamma is not None else float(ascii_cfg.get("gamma", 1.0))
    threshold = args.threshold if args.threshold is not None else float(ascii_cfg.get("threshold", -1.0))
    edge_boost = args.edge_boost if args.edge_boost is not None else float(ascii_cfg.get("edge_boost", 0.25))
    dither = args.dither or str(ascii_cfg.get("dither", "none"))
    intro_hold = args.intro_hold if args.intro_hold is not None else float(anim_cfg.get("intro_hold", 5.0))
    trans_in = args.transition_in if args.transition_in is not None else float(anim_cfg.get("transition_in", 1.6))
    trans_out = args.transition_out if args.transition_out is not None else float(anim_cfg.get("transition_out", 1.6))

    if not args.demo and not args.input.exists():
        print(
            f"ERROR: Video not found at {args.input}\n"
            "Drop your Bad Apple MP4 there (or pass --input /path/to/video.mp4), "
            "or run with --demo to preview the full transition right away.",
            file=sys.stderr,
        )
        return 1

    target_themes = ("dark", "light") if args.theme == "both" else (args.theme,)
    ASSETS_DIR.mkdir(parents=True, exist_ok=True)

    source_label = "demo silhouettes" if args.demo else f"{args.input.name} via {backend}"
    print(f"Building Bad Apple Pure SVG ({source_label}, {duration:.1f}s @ {fps} FPS, {cols}x{rows})...")

    if args.demo:
        frames = _generate_demo_frames(duration, fps, cols, rows, ramp)
    elif backend == "ffmpeg":
        frames = _extract_frames_ffmpeg(
            args.input, start, duration, fps, cols, rows, ramp,
            contrast, gamma, threshold, edge_boost, dither, invert=args.invert,
        )
    else:
        frames = _extract_frames_external(
            backend, args.input, start, duration, fps, cols, rows, ramp, invert=args.invert
        )

    for theme_name in target_themes:
        svg_text = build_svg(config, frames, themes_cfg[theme_name], fps, cols, rows, intro_hold, trans_in, trans_out)
        out_path = ASSETS_DIR / f"bad-apple-{theme_name}.svg"
        out_path.write_text(svg_text, encoding="utf-8", newline="\n")
        raw_b, gz_b = _validate_svg(out_path)
        raw_kb = raw_b / 1024.0
        gz_kb = gz_b / 1024.0
        warn = " [WARN: over budget!]" if raw_kb > args.svg_budget_kb else ""
        print(
            f"  Wrote {out_path.relative_to(ROOT_DIR)}: {len(frames)} frames | "
            f"{raw_kb:.1f} KB raw ({gz_kb:.1f} KB gz) | XML & hygiene OK{warn}"
        )

    total_t = intro_hold + trans_in + duration + trans_out
    print(
        f"Timeline: 0.0-{intro_hold:.1f}s bare README | "
        f"{intro_hold:.1f}-{intro_hold + trans_in:.1f}s fly-in | "
        f"{intro_hold + trans_in:.1f}-{intro_hold + trans_in + duration:.1f}s Bad Apple | "
        f"{intro_hold + trans_in + duration:.1f}-{total_t:.1f}s fly-out -> bare README"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
