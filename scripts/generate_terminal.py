"""Pure SVG animated terminal generator + README.md repo bar updater (stdlib only)."""

from __future__ import annotations

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path
from typing import Any
from xml.sax.saxutils import escape

from ascii_math import generate_styled_frames
from github_api import ProfileStats, RepoInfo, fetch_github_stats, truncate_text

ROOT_DIR = Path(__file__).resolve().parent.parent
FONT_STACK = (
    'ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace'
)

CANVAS_W = 840
PAD_X = 24
TITLEBAR_H = 34
FONT_SIZE = 13
CHAR_W = 7.8  # Exact 0.6em advance for crisp cross-OS alignment via textLength
LINE_H = 19.0
ASCII_LINE_H = 16.5

REPO_BAR_START = "<!-- REPO_BAR:START -->"
REPO_BAR_END = "<!-- REPO_BAR:END -->"
TYPING_PROFILE_PATH = Path(__file__).resolve().parent / "typing_profile.json"

DEFAULT_TYPING = {
    "fastfetch": {
        "times": [0.06, 0.12, 0.18, 0.30, 0.56, 0.62, 0.68, 0.78, 0.85],
        "enter_delay": 0.28,
    },
    "ls -la ~/repos": {
        "times": [
            0.06, 0.12, 0.23, 0.42, 0.49, 0.55, 0.66,
            0.92, 1.06, 1.19, 1.25, 1.31, 1.38, 1.46,
        ],
        "enter_delay": 0.28,
    },
}


def _load_typing_timings(cmd: str) -> tuple[list[float], float]:
    """Load recorded keystroke timings from scripts/typing_profile.json, else defaults."""
    fallback = DEFAULT_TYPING[cmd]
    if TYPING_PROFILE_PATH.exists():
        try:
            data = json.loads(TYPING_PROFILE_PATH.read_text(encoding="utf-8"))
            entry = data.get(cmd)
            if isinstance(entry, dict):
                times = [float(t) for t in entry.get("times", [])]
                enter_delay = float(entry.get("enter_delay", fallback["enter_delay"]))
                if len(times) == len(cmd) and all(b > a for a, b in zip(times, times[1:])):
                    return times, max(0.05, enter_delay)
                if len(times) == len(cmd) and all(b >= a for a, b in zip(times, times[1:])):
                    fixed: list[float] = []
                    for t in times:
                        fixed.append(t if not fixed or t > fixed[-1] else fixed[-1] + 0.005)
                    return fixed, max(0.05, enter_delay)
                print(
                    f"[generate_terminal] Ignoring invalid typing profile entry for {cmd!r}.",
                    file=sys.stderr,
                )
        except (OSError, ValueError, TypeError, json.JSONDecodeError) as exc:
            print(
                f"[generate_terminal] Could not read typing_profile.json ({exc}); using defaults.",
                file=sys.stderr,
            )
    return list(fallback["times"]), float(fallback["enter_delay"])


def _esc(text: str) -> str:
    return escape(text, {'"': "&quot;", "'": "&apos;"})


def _text_el(
    x: float,
    y: float,
    text: str,
    cls: str = "",
    *,
    anchor: str = "",
    space_preserve: bool = False,
    fit_chars: int | None = None,
) -> str:
    attrs = [f'x="{x:.1f}"', f'y="{y:.1f}"']
    if cls:
        attrs.append(f'class="{cls}"')
    if anchor:
        attrs.append(f'text-anchor="{anchor}"')
    if space_preserve:
        attrs.append('xml:space="preserve"')
    if fit_chars is not None and fit_chars > 0:
        attrs.append(f'textLength="{fit_chars * CHAR_W:.1f}"')
        attrs.append('lengthAdjust="spacing"')
    return f'<text {" ".join(attrs)}>{_esc(text)}</text>'


def _render_ascii_frames(
    styled_frames: list[list[list[tuple[str, int]]]],
    origin_x: float,
    origin_y: float,
    line_h: float,
) -> str:
    """Render each frame into compact <g class="ascii-frame"> elements."""
    parts: list[str] = []
    for frame_idx, grid in enumerate(styled_frames):
        frame_lines: list[str] = []
        for row_idx, row in enumerate(grid):
            # Trim leading/trailing pure spaces while keeping exact x alignment.
            first = next((i for i, (ch, _) in enumerate(row) if ch != " "), None)
            if first is None:
                continue
            last = max(i for i, (ch, _) in enumerate(row) if ch != " ")
            trimmed = row[first : last + 1]

            # Group consecutive chars by tone (merge internal spaces into current run to save bytes).
            runs: list[tuple[int, str]] = []
            cur_tone: int | None = None
            buf: list[str] = []
            for ch, tone in trimmed:
                if tone == 0:
                    buf.append(" ")
                    continue
                if cur_tone is None:
                    cur_tone = tone
                    buf.append(ch)
                elif tone == cur_tone:
                    buf.append(ch)
                else:
                    # Flush previous run (move trailing spaces out to the next run's start or keep).
                    runs.append((cur_tone, "".join(buf)))
                    cur_tone = tone
                    buf = [ch]
            if cur_tone is not None and buf:
                runs.append((cur_tone, "".join(buf)))

            spans = "".join(
                f'<tspan class="{"af" if tone == 2 else "ab"}">{_esc(txt)}</tspan>'
                for tone, txt in runs
            )
            rx = origin_x + first * CHAR_W
            ry = origin_y + row_idx * line_h
            tlen = len(trimmed) * CHAR_W
            frame_lines.append(
                f'<text x="{rx:.1f}" y="{ry:.1f}" class="ascii" xml:space="preserve" '
                f'textLength="{tlen:.1f}" lengthAdjust="spacing">{spans}</text>'
            )

        parts.append(f'<g class="ascii-frame f{frame_idx}">{"".join(frame_lines)}</g>')
    return "\n      ".join(parts)


def _format_top_langs(langs: list[tuple[str, float]]) -> str:
    if not langs:
        return "—"
    return " · ".join(f"{name} {pct:.0f}%" for name, pct in langs[:3])


def _compute_ls_columns(repos: list[RepoInfo]) -> tuple[dict[str, float], int]:
    """Return explicit x coordinates for each ls -la column and max desc length."""
    perm_x = float(PAD_X)  # "drwxr-xr-x" (10 chars)
    lang_x = perm_x + 10 * CHAR_W + 14.0  # up to 9 chars
    star_x = lang_x + 8 * CHAR_W + 14.0  # e.g. "★12" (4-5 chars)
    date_x = star_x + 4.5 * CHAR_W + 12.0  # "Dec 20" (6 chars)
    name_x = date_x + 6 * CHAR_W + 14.0  # repo name + "/"

    max_name_chars = max((len(r.name) + 1 for r in repos), default=12)
    # Cap displayed name column so description always gets comfortable room.
    name_col_chars = max(14, min(24, max_name_chars))
    desc_x = name_x + name_col_chars * CHAR_W + 16.0

    right_edge = CANVAS_W - PAD_X
    max_desc_chars = max(16, int((right_edge - desc_x) / CHAR_W) - 2)  # reserve "# "
    return (
        {
            "perm": perm_x,
            "lang": lang_x,
            "star": star_x,
            "date": date_x,
            "name": name_x,
            "desc": desc_x,
            "name_col_chars": float(name_col_chars),
        },
        max_desc_chars,
    )


def _build_human_typing_keyframes(
    name: str,
    step_times: list[float],
    prop: str,
) -> tuple[str, float]:
    """Build stepped CSS @keyframes with realistic bursts and pauses.

    step_times contains cumulative timestamps (seconds) when each character appears.
    Returns (css_text, total_duration_seconds).
    """
    dur = step_times[-1]
    lines: list[str] = []
    if prop == "width":
        lines.append("      0.00% { width: 0.0px; }")
        for idx, t in enumerate(step_times, start=1):
            pct = (t / dur) * 100.0
            lines.append(f"      {pct:.2f}% {{ width: {idx * CHAR_W:.1f}px; }}")
        lines.append(f"      100.00% {{ width: {len(step_times) * CHAR_W:.1f}px; }}")
    else:
        lines.append("      0.00% { transform: translateX(0.0px); }")
        for idx, t in enumerate(step_times, start=1):
            pct = (t / dur) * 100.0
            lines.append(f"      {pct:.2f}% {{ transform: translateX({idx * CHAR_W:.1f}px); }}")
        lines.append(f"      100.00% {{ transform: translateX({len(step_times) * CHAR_W:.1f}px); }}")
    css = f"@keyframes {name} {{\n" + "\n".join(lines) + "\n    }"
    return css, dur


def _render_box_prompt(
    y1: float,
    y2: float,
    username: str,
    host: str,
    path_label: str,
    branch: str,
    stroke_color: str,
) -> str:
    """Render the user's two-line box-drawing shell prompt with crisp SVG connectors."""
    # Line 1: ┌─[user@host]─[path]─<branch>
    user_host = f"{username}@{host}"
    x_conn = PAD_X + 3.0
    x_top_end = PAD_X + 18.0
    x_lbr1 = x_top_end + 1.0
    x_uh = x_lbr1 + CHAR_W
    x_rbr1 = x_uh + len(user_host) * CHAR_W
    x_mid1_end = x_rbr1 + CHAR_W + 14.0
    x_lbr2 = x_mid1_end + 1.0
    x_path = x_lbr2 + CHAR_W
    x_rbr2 = x_path + len(path_label) * CHAR_W
    x_mid2_end = x_rbr2 + CHAR_W + 14.0
    x_bopen = x_mid2_end + 1.0
    x_branch = x_bopen + CHAR_W
    x_bclose = x_branch + len(branch) * CHAR_W

    # Line 2: └─[OK]> 
    x_ok = x_top_end + 1.0
    top_mid_y = y1 - 4.5
    bot_mid_y = y2 - 4.5

    connectors = (
        f'<path d="M {x_top_end:.1f} {top_mid_y:.1f} L {x_conn:.1f} {top_mid_y:.1f} '
        f'L {x_conn:.1f} {bot_mid_y:.1f} L {x_top_end:.1f} {bot_mid_y:.1f}" '
        f'fill="none" stroke="{stroke_color}" stroke-width="1.35" stroke-linejoin="miter"/>'
        f'<line x1="{x_rbr1 + CHAR_W + 1.0:.1f}" y1="{top_mid_y:.1f}" '
        f'x2="{x_mid1_end:.1f}" y2="{top_mid_y:.1f}" stroke="{stroke_color}" stroke-width="1.35"/>'
        f'<line x1="{x_rbr2 + CHAR_W + 1.0:.1f}" y1="{top_mid_y:.1f}" '
        f'x2="{x_mid2_end:.1f}" y2="{top_mid_y:.1f}" stroke="{stroke_color}" stroke-width="1.35"/>'
    )

    elems = [
        connectors,
        _text_el(x_lbr1, y1, "[", "p-br", fit_chars=1),
        _text_el(x_uh, y1, user_host, "p-user", fit_chars=len(user_host)),
        _text_el(x_rbr1, y1, "]", "p-br", fit_chars=1),
        _text_el(x_lbr2, y1, "[", "p-br", fit_chars=1),
        _text_el(x_path, y1, path_label, "p-path", fit_chars=len(path_label)),
        _text_el(x_rbr2, y1, "]", "p-br", fit_chars=1),
        _text_el(x_bopen, y1, "<", "p-bbr", fit_chars=1),
        _text_el(x_branch, y1, branch, "p-bname", fit_chars=len(branch)),
        _text_el(x_bclose, y1, ">", "p-bbr", fit_chars=1),
        _text_el(x_ok, y2, "[OK]>", "p-br", fit_chars=5),
    ]
    return "".join(elems)


def build_svg(
    config: dict[str, Any],
    stats: ProfileStats,
    theme: dict[str, Any],
    styled_frames: list[list[list[tuple[str, int]]]],
) -> str:
    profile = config["profile"]
    ff = config["fastfetch"]
    ascii_cfg = config["ascii"]

    username = profile["username"]
    host = profile.get("display_host", "github")
    win_title = profile.get("title", "zsh — ~/repos")
    branch = profile.get("branch", "main")
    prompt_path = profile.get("prompt_path", "~")

    ascii_h = int(ascii_cfg.get("height", 15))
    num_frames = int(ascii_cfg.get("num_frames", len(styled_frames)))
    fps = float(ascii_cfg.get("fps", 10))
    loop_dur = num_frames / fps
    frame_pct = 100.0 / num_frames

    cmd1 = "fastfetch"
    cmd2_verb = "ls"
    cmd2_args = " -la ~/repos"
    cmd2 = cmd2_verb + cmd2_args

    # Vertical layout (two-line prompt: header row + [OK]> input row)
    p_gap = 18.0
    p1_y1 = TITLEBAR_H + 26.0
    p1_y2 = p1_y1 + p_gap
    ff_top_y = p1_y2 + 28.0
    ff_block_h = (ascii_h - 1) * ASCII_LINE_H + 14.0
    p2_y1 = ff_top_y + ff_block_h + 22.0
    p2_y2 = p2_y1 + p_gap
    ls_total_y = p2_y2 + 24.0
    ls_start_y = ls_total_y + LINE_H + 2.0
    num_repos = len(stats.repos)
    p3_y1 = ls_start_y + num_repos * LINE_H + 14.0
    p3_y2 = p3_y1 + p_gap
    canvas_h = int(round(p3_y2 + 22.0))

    # Horizontal coordinate where command typing starts (after "└─[OK]> ")
    cmd_x = PAD_X + 19.0 + 6 * CHAR_W
    cmd2_args_x = cmd_x + len(cmd2_verb) * CHAR_W

    # Load real recorded keystroke timings from scripts/typing_profile.json (if present).
    cmd1_times, cmd1_enter = _load_typing_timings(cmd1)
    cmd2_times, cmd2_enter = _load_typing_timings(cmd2)

    t1_start = 0.18
    type_w1_css, cmd1_dur = _build_human_typing_keyframes("type-w1", cmd1_times, "width")
    move_c1_css, _ = _build_human_typing_keyframes("move-c1", cmd1_times, "x")
    t_c1_hide = t1_start + cmd1_dur + cmd1_enter * 0.5
    t_ff_in = t1_start + cmd1_dur + cmd1_enter

    t_p2_in = t_ff_in + 0.80
    t2_start = t_p2_in + 0.24
    type_w2_css, cmd2_dur = _build_human_typing_keyframes("type-w2", cmd2_times, "width")
    move_c2_css, _ = _build_human_typing_keyframes("move-c2", cmd2_times, "x")
    t_c2_hide = t2_start + cmd2_dur + cmd2_enter * 0.5
    t_ls_start = t2_start + cmd2_dur + cmd2_enter
    t_p3_in = t_ls_start + (num_repos + 1) * 0.06 + 0.22

    ascii_w_chars = int(ascii_cfg.get("width", 32))
    ff_key_x = PAD_X + ascii_w_chars * CHAR_W + 28.0
    ff_val_x = ff_key_x + 92.0  # room for up to 10-char label + gap

    # Fastfetch right-column rows
    ff_header = ff.get("header", f"{username}@{host}")
    ff_rows: list[tuple[str, str]] = [
        ("OS", str(ff.get("os", "Linux"))),
        ("Host", str(ff.get("host", "—"))),
        ("Shell", str(ff.get("shell", "zsh"))),
        ("Focus", str(ff.get("focus", "—"))),
        ("Stack", str(ff.get("stack", "—"))),
        ("Commits", f"{stats.commits_year:,} (this year)"),
        ("Repos", f"{stats.public_repos} public  ·  ★ {stats.total_stars}"),
        ("Top Langs", _format_top_langs(stats.top_languages)),
        ("Last Push", stats.last_push),
    ]

    max_ff_val_chars = max(12, int((CANVAS_W - PAD_X - ff_val_x) / CHAR_W))
    ff_sep_y = ff_top_y + 8.5
    ff_sep_x2 = ff_key_x + max(len(ff_header), 14) * CHAR_W
    ff_right_parts: list[str] = [
        _text_el(ff_key_x, ff_top_y, ff_header, "ff-head", fit_chars=len(ff_header)),
        f'<line x1="{ff_key_x:.1f}" y1="{ff_sep_y:.1f}" x2="{ff_sep_x2:.1f}" y2="{ff_sep_y:.1f}" '
        f'stroke="{theme["border"]}" stroke-width="1.2"/>',
    ]
    ff_row_y = ff_top_y + 30.0
    ff_row_step = 18.5
    for idx, (label, val) in enumerate(ff_rows):
        ry = ff_row_y + idx * ff_row_step
        clipped_val = truncate_text(val, max_ff_val_chars)
        ff_right_parts.append(
            _text_el(ff_key_x, ry, f"{label}:", "ff-key", fit_chars=len(label) + 1)
        )
        ff_right_parts.append(
            _text_el(ff_val_x, ry, clipped_val, "text", fit_chars=len(clipped_val))
        )

    # Terminal palette swatches
    swatches: list[str] = list(theme.get("swatches", []))
    swatch_y = ff_row_y + len(ff_rows) * ff_row_step + 10.0
    swatch_rects = "".join(
        f'<rect x="{ff_key_x + i * 24:.1f}" y="{swatch_y:.1f}" width="18" height="11" rx="2.5" fill="{color}"/>'
        for i, color in enumerate(swatches[:8])
    )

    # ASCII frame delays (negative delays pre-warm the loop before fastfetch reveals at 1.1s)
    frame_delay_css = "\n    ".join(
        f".f{i} {{ animation-delay: {-(loop_dur - i * (loop_dur / num_frames)):.2f}s; }}"
        for i in range(num_frames)
    )

    # ls -la rows
    cols, max_desc_chars = _compute_ls_columns(stats.repos)
    name_col_chars = int(cols["name_col_chars"])
    ls_rows_svg: list[str] = [
        f'<g class="ls-row" style="animation-delay: {t_ls_start:.2f}s">'
        f'{_text_el(PAD_X, ls_total_y, f"total {num_repos}", "muted", fit_chars=len(f"total {num_repos}"))}'
        f"</g>"
    ]
    for i, repo in enumerate(stats.repos):
        ry = ls_start_y + i * LINE_H
        delay = t_ls_start + 0.06 + i * 0.06
        disp_name = truncate_text(repo.name, name_col_chars - 1) + "/"
        stars_str = f"★{repo.stars}"
        desc_text = f"# {truncate_text(repo.description, max_desc_chars)}" if repo.description else ""
        row_elems = [
            _text_el(cols["perm"], ry, "drwxr-xr-x", "perm", fit_chars=10),
            _text_el(cols["lang"], ry, repo.language, "lang", fit_chars=len(repo.language)),
            _text_el(cols["star"], ry, stars_str, "star", fit_chars=len(stars_str)),
            _text_el(cols["date"], ry, repo.pushed_at, "date", fit_chars=len(repo.pushed_at)),
            _text_el(cols["name"], ry, disp_name, "dir", fit_chars=len(disp_name)),
        ]
        if desc_text:
            row_elems.append(
                _text_el(cols["desc"], ry, desc_text, "desc", fit_chars=len(desc_text))
            )
        ls_rows_svg.append(
            f'<g class="ls-row" style="animation-delay: {delay:.2f}s">{"".join(row_elems)}</g>'
        )

    ascii_svg = _render_ascii_frames(styled_frames, float(PAD_X), ff_top_y, ASCII_LINE_H)

    # Note: keep zero http(s) URLs in SVG outside the xmlns namespace attribute.
    return f"""<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {CANVAS_W} {canvas_h}" width="{CANVAS_W}" height="{canvas_h}" role="img" aria-label="{_esc(username)} animated terminal profile">
  <title>{_esc(username)}@{_esc(host)} — {_esc(win_title)}</title>
  <style>
    text {{
      font-family: {FONT_STACK};
      font-size: {FONT_SIZE}px;
      dominant-baseline: alphabetic;
    }}
    .title {{ fill: {theme["text"]}; font-size: 12px; font-weight: 600; }}
    .title-dim {{ fill: {theme["muted"]}; font-size: 11.5px; font-weight: 500; }}
    .title-icon {{ fill: {theme["accent"]}; font-size: 12px; font-weight: 700; }}
    .p-br {{ fill: {theme["prompt"]}; font-weight: 600; }}
    .p-user {{ fill: {theme.get("prompt_user", theme["accent"])}; font-weight: 600; }}
    .p-path {{ fill: {theme.get("prompt_path", theme["text"])}; font-weight: 600; }}
    .p-bbr {{ fill: {theme.get("prompt_branch_br", theme["lang"])}; font-weight: 600; }}
    .p-bname {{ fill: {theme.get("prompt_branch", theme["dir"])}; font-weight: 600; }}
    .cmd {{ fill: {theme["cmd"]}; }}
    .cmd-verb {{ fill: {theme.get("cmd_verb", theme["prompt"])}; font-weight: 700; }}
    .text {{ fill: {theme["text"]}; }}
    .muted {{ fill: {theme["muted"]}; }}
    .ff-head {{ fill: {theme["accent"]}; font-weight: 700; }}
    .ff-key {{ fill: {theme["key"]}; font-weight: 600; }}
    .perm {{ fill: {theme["perm"]}; }}
    .lang {{ fill: {theme["lang"]}; }}
    .star {{ fill: {theme["star"]}; }}
    .date {{ fill: {theme["date"]}; }}
    .dir {{ fill: {theme["dir"]}; font-weight: 600; }}
    .desc {{ fill: {theme["desc"]}; }}
    .cursor {{ fill: none; stroke: {theme["cursor"]}; stroke-width: 1.4; }}
    .ascii {{ font-size: {FONT_SIZE}px; }}
    .ab {{ fill: {theme["ascii_back"]}; }}
    .af {{ fill: {theme["ascii_front"]}; }}

    @keyframes ascii-loop {{
      0% {{ opacity: 1; }}
      {frame_pct:.4f}% {{ opacity: 0; }}
      100% {{ opacity: 0; }}
    }}
    .ascii-frame {{
      opacity: 0;
      animation: ascii-loop {loop_dur:.2f}s step-end infinite;
    }}
    {frame_delay_css}

    @keyframes snap-in {{
      0% {{ opacity: 0; }}
      100% {{ opacity: 1; }}
    }}
    @keyframes snap-out {{
      0% {{ opacity: 1; }}
      100% {{ opacity: 0; }}
    }}
    @keyframes blink {{
      0%, 49% {{ opacity: 1; }}
      50%, 100% {{ opacity: 0; }}
    }}
    {type_w1_css}
    {move_c1_css}
    {type_w2_css}
    {move_c2_css}

    #cmd1-clip-rect {{
      animation: type-w1 {cmd1_dur:.2f}s step-end {t1_start:.2f}s 1 forwards;
    }}
    #cursor-1 {{
      animation:
        move-c1 {cmd1_dur:.2f}s step-end {t1_start:.2f}s 1 forwards,
        snap-out 0.01s step-end {t_c1_hide:.2f}s 1 forwards;
    }}
    #fastfetch-output {{
      opacity: 0;
      animation: snap-in 0.01s step-end {t_ff_in:.2f}s 1 forwards;
    }}
    #prompt-2 {{
      opacity: 0;
      animation: snap-in 0.01s step-end {t_p2_in:.2f}s 1 forwards;
    }}
    #cmd2-clip-rect {{
      animation: type-w2 {cmd2_dur:.2f}s step-end {t2_start:.2f}s 1 forwards;
    }}
    #cursor-2 {{
      animation:
        move-c2 {cmd2_dur:.2f}s step-end {t2_start:.2f}s 1 forwards,
        snap-out 0.01s step-end {t_c2_hide:.2f}s 1 forwards;
    }}
    .ls-row {{
      opacity: 0;
      animation: snap-in 0.01s step-end 1 forwards;
    }}
    #prompt-3 {{
      opacity: 0;
      animation: snap-in 0.01s step-end {t_p3_in:.2f}s 1 forwards;
    }}
    #cursor-3 {{
      animation: blink 1.0s step-end {t_p3_in:.2f}s infinite;
    }}
  </style>

  <defs>
    <clipPath id="cmd1-clip">
      <rect id="cmd1-clip-rect" x="{cmd_x:.1f}" y="{p1_y2 - 14:.1f}" width="0" height="20"/>
    </clipPath>
    <clipPath id="cmd2-clip">
      <rect id="cmd2-clip-rect" x="{cmd_x:.1f}" y="{p2_y2 - 14:.1f}" width="0" height="20"/>
    </clipPath>
    <clipPath id="window-clip">
      <rect x="0.5" y="0.5" width="{CANVAS_W - 1}" height="{canvas_h - 1}" rx="6"/>
    </clipPath>
  </defs>

  <g clip-path="url(#window-clip)">
    <!-- Terminal body -->
    <rect x="0.5" y="0.5" width="{CANVAS_W - 1}" height="{canvas_h - 1}" rx="6" fill="{theme["bg"]}"/>
    <!-- Linux tiling/terminal titlebar -->
    <rect x="0" y="0" width="{CANVAS_W}" height="{TITLEBAR_H}" fill="{theme["titlebar"]}"/>
    <!-- Left active tab merged into terminal body -->
    <rect x="0" y="0" width="168" height="{TITLEBAR_H + 1}" fill="{theme["bg"]}"/>
    <rect x="0" y="0" width="168" height="2.5" fill="{theme.get("wm_accent", theme["accent"])}"/>
    <line x1="168" y1="0" x2="168" y2="{TITLEBAR_H}" stroke="{theme["border"]}" stroke-width="1"/>
    <line x1="168" y1="{TITLEBAR_H}" x2="{CANVAS_W}" y2="{TITLEBAR_H}" stroke="{theme["border"]}" stroke-width="1"/>
    {_text_el(16, TITLEBAR_H / 2 + 4, ">_", "title-icon", fit_chars=2)}
    {_text_el(40, TITLEBAR_H / 2 + 4, win_title, "title")}
    <!-- Right tab label + minimal monochrome window controls (_ □ ×) -->
    {_text_el(CANVAS_W - 102, TITLEBAR_H / 2 + 4, "utf-8", "title-dim", anchor="end")}
    <g stroke="{theme.get("wm_ctrl", theme["muted"])}" stroke-width="1.3" stroke-linecap="square" fill="none">
      <line x1="{CANVAS_W - 76}" y1="{TITLEBAR_H / 2 + 3:.1f}" x2="{CANVAS_W - 66}" y2="{TITLEBAR_H / 2 + 3:.1f}"/>
      <rect x="{CANVAS_W - 51}" y="{TITLEBAR_H / 2 - 4.5:.1f}" width="9" height="9"/>
      <line x1="{CANVAS_W - 26}" y1="{TITLEBAR_H / 2 - 4.5:.1f}" x2="{CANVAS_W - 17}" y2="{TITLEBAR_H / 2 + 4.5:.1f}"/>
      <line x1="{CANVAS_W - 17}" y1="{TITLEBAR_H / 2 - 4.5:.1f}" x2="{CANVAS_W - 26}" y2="{TITLEBAR_H / 2 + 4.5:.1f}"/>
    </g>

    <!-- Prompt 1: fastfetch -->
    <g id="prompt-1">
      {_render_box_prompt(p1_y1, p1_y2, username, host, prompt_path, branch, theme["prompt"])}
      <g clip-path="url(#cmd1-clip)">
        {_text_el(cmd_x, p1_y2, cmd1, "cmd-verb", space_preserve=True, fit_chars=len(cmd1))}
      </g>
      <rect id="cursor-1" class="cursor" x="{cmd_x + 0.7:.1f}" y="{p1_y2 - 11.5:.1f}" width="{CHAR_W - 1.0:.1f}" height="14"/>
    </g>

    <!-- fastfetch output (ASCII animation + live stats) -->
    <g id="fastfetch-output">
      <g id="ascii-stage">
      {ascii_svg}
      </g>
      <g id="fastfetch-info">
        {"".join(ff_right_parts)}
        {swatch_rects}
      </g>
    </g>

    <!-- Prompt 2: ls -la ~/repos -->
    <g id="prompt-2">
      {_render_box_prompt(p2_y1, p2_y2, username, host, prompt_path, branch, theme["prompt"])}
      <g clip-path="url(#cmd2-clip)">
        {_text_el(cmd_x, p2_y2, cmd2_verb, "cmd-verb", space_preserve=True, fit_chars=len(cmd2_verb))}
        {_text_el(cmd2_args_x, p2_y2, cmd2_args, "cmd", space_preserve=True, fit_chars=len(cmd2_args))}
      </g>
      <rect id="cursor-2" class="cursor" x="{cmd_x + 0.7:.1f}" y="{p2_y2 - 11.5:.1f}" width="{CHAR_W - 1.0:.1f}" height="14"/>
    </g>

    <!-- ls -la output -->
    <g id="ls-output">
      {"".join(ls_rows_svg)}
    </g>

    <!-- Prompt 3: idle blinking prompt -->
    <g id="prompt-3">
      {_render_box_prompt(p3_y1, p3_y2, username, host, "~/repos", branch, theme["prompt"])}
      <rect id="cursor-3" class="cursor" x="{cmd_x + 0.7:.1f}" y="{p3_y2 - 11.5:.1f}" width="{CHAR_W - 1.0:.1f}" height="14"/>
    </g>
  </g>

  <!-- Crisp outer border -->
  <rect x="0.5" y="0.5" width="{CANVAS_W - 1}" height="{canvas_h - 1}" rx="6" fill="none" stroke="{theme["border"]}" stroke-width="1"/>
</svg>
"""


def build_repo_bar_html(repos: list[RepoInfo]) -> str:
    links = [
        f'<a href="{escape(repo.url, {chr(34): "&quot;"})}"><b>{escape(repo.name)}/</b></a>'
        for repo in repos
    ]
    joined = " ·\n  ".join(links)
    return (
        f"{REPO_BAR_START}\n"
        '<p align="center">\n'
        "  <code>~/repos:</code>&nbsp;\n"
        f"  {joined}\n"
        "</p>\n"
        f"{REPO_BAR_END}"
    )


def update_readme(readme_path: Path, repos: list[RepoInfo], username: str) -> None:
    repo_bar = build_repo_bar_html(repos)
    if readme_path.exists():
        content = readme_path.read_text(encoding="utf-8")
        pattern = re.compile(
            rf"{re.escape(REPO_BAR_START)}.*?{re.escape(REPO_BAR_END)}",
            re.DOTALL,
        )
        if pattern.search(content):
            updated = pattern.sub(repo_bar, content, count=1)
            readme_path.write_text(updated, encoding="utf-8")
            return

    fresh = (
        '<p align="center">\n'
        "  <picture>\n"
        '    <source media="(prefers-color-scheme: dark)" srcset="./assets/terminal-dark.svg" />\n'
        '    <source media="(prefers-color-scheme: light)" srcset="./assets/terminal-light.svg" />\n'
        f'    <img alt="{escape(username)} animated terminal profile" src="./assets/terminal-dark.svg" width="{CANVAS_W}" />\n'
        "  </picture>\n"
        "</p>\n\n"
        f"{repo_bar}\n"
    )
    readme_path.write_text(fresh, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate animated terminal profile SVGs.")
    parser.add_argument(
        "--config",
        type=Path,
        default=ROOT_DIR / "config.toml",
        help="Path to config.toml",
    )
    parser.add_argument(
        "--mock",
        action="store_true",
        help="Use deterministic offline mock GitHub data instead of GraphQL API.",
    )
    args = parser.parse_args()

    with args.config.open("rb") as fh:
        config = tomllib.load(fh)

    profile = config["profile"]
    ascii_cfg = config["ascii"]
    themes = config["themes"]
    overrides = config.get("repo_overrides", {})

    username = str(profile["username"])
    max_repos = int(profile.get("max_repos", 6))
    readme_path = ROOT_DIR / str(profile.get("readme_path", "README.md"))
    assets_dir = ROOT_DIR / "assets"
    assets_dir.mkdir(parents=True, exist_ok=True)

    stats = fetch_github_stats(
        username=username,
        overrides=overrides,
        max_repos=max_repos,
        max_desc_len=34,
        mock=args.mock,
    )

    styled_frames = generate_styled_frames(
        mode=str(ascii_cfg.get("mode", "lorenz")),
        width=int(ascii_cfg.get("width", 32)),
        height=int(ascii_cfg.get("height", 15)),
        num_frames=int(ascii_cfg.get("num_frames", 30)),
    )

    for theme_name in ("dark", "light"):
        svg_text = build_svg(config, stats, themes[theme_name], styled_frames)
        out_path = assets_dir / f"terminal-{theme_name}.svg"
        out_path.write_text(svg_text, encoding="utf-8")
        size_kb = out_path.stat().st_size / 1024.0
        print(f"Wrote {out_path.relative_to(ROOT_DIR)} ({size_kb:.1f} KB)")

    update_readme(readme_path, stats.repos, username)
    mode_tag = "mock" if stats.is_mock else "live"
    print(f"Updated {readme_path.relative_to(ROOT_DIR)} ({len(stats.repos)} repos, {mode_tag})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
