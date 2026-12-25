"""Record real keystroke timings for the animated terminal SVG (stdlib only).

Works on Windows (msvcrt) and Linux/macOS (termios + tty).
Saves cumulative per-character timestamps and Enter delay to scripts/typing_profile.json,
which is picked up automatically by scripts/generate_terminal.py and GitHub Actions.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUT = Path(__file__).resolve().parent / "typing_profile.json"
DEFAULT_COMMANDS = ["fastfetch", "ls -la ~/repos"]


def _read_char() -> str:
    """Read a single keypress without echo (cross-platform, stdlib only)."""
    if os.name == "nt":
        import msvcrt

        ch = msvcrt.getwch()
        # Skip special/arrow key prefixes (e.g. \x00 or \xe0 followed by scan code)
        if ch in ("\x00", "\xe0"):
            msvcrt.getwch()
            return ""
        return ch
    else:
        import termios
        import tty

        fd = sys.stdin.fileno()
        old = termios.tcgetattr(fd)
        try:
            tty.setraw(fd)
            return sys.stdin.read(1)
        finally:
            termios.tcsetattr(fd, termios.TCSADRAIN, old)


def _record_command(target: str) -> tuple[list[float], float]:
    """Prompt the user to type `target` + Enter and return (char_times, enter_delay)."""
    while True:
        print(f"\nType:  {target}  (then press Enter)")
        print("  > ", end="", flush=True)

        typed: list[str] = []
        timestamps: list[float] = []
        t0: float | None = None

        while True:
            ch = _read_char()
            if not ch:
                continue

            # Ctrl+C
            if ch == "\x03":
                print("\nCancelled.")
                raise KeyboardInterrupt

            # Enter (\r on Windows/raw, \n on cooked)
            if ch in ("\r", "\n"):
                current = "".join(typed)
                if current == target:
                    now = time.perf_counter()
                    assert t0 is not None
                    enter_delay = max(0.05, round(now - t0 - timestamps[-1], 3))
                    print()
                    return timestamps, enter_delay
                print(f"\n  Mismatch ({current!r} != {target!r}). Let's try again.")
                break

            # Backspace (\x08 on Windows, \x7f on Unix)
            if ch in ("\x08", "\x7f"):
                if typed:
                    typed.pop()
                    timestamps.pop()
                    print("\b \b", end="", flush=True)
                    if not typed:
                        t0 = None
                continue

            # Ignore other control chars
            if ord(ch) < 32:
                continue

            now = time.perf_counter()
            if t0 is None:
                t0 = now
                rel = 0.0
            else:
                rel = round(now - t0, 3)
                if timestamps and rel <= timestamps[-1]:
                    rel = round(timestamps[-1] + 0.005, 3)

            typed.append(ch)
            timestamps.append(rel)
            print(ch, end="", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Record real keystroke timings for your animated terminal SVG."
    )
    parser.add_argument(
        "--out",
        type=Path,
        default=DEFAULT_OUT,
        help=f"Output JSON path (default: {DEFAULT_OUT})",
    )
    parser.add_argument(
        "--rebuild",
        action="store_true",
        help="Immediately regenerate SVGs with --mock after recording.",
    )
    args = parser.parse_args()

    print("=== Terminal Keystroke Recorder ===")
    print("Type each command at your natural speed and press Enter.")
    print("Backspace works if you mistype. Press Ctrl+C to cancel.")

    profile: dict[str, dict[str, object]] = {}
    try:
        for cmd in DEFAULT_COMMANDS:
            raw_times, enter_delay = _record_command(cmd)
            # First char fires at t=0 in raw recording; shift slightly (+0.05s) so it's visible on frame 0.
            shifted = [round(t + 0.05, 3) for t in raw_times]
            profile[cmd] = {
                "times": shifted,
                "enter_delay": enter_delay,
            }
            print(f"  Recorded {len(shifted)} keys in {shifted[-1]:.2f}s (Enter +{enter_delay:.2f}s)")
    except KeyboardInterrupt:
        return 130

    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(profile, indent=2) + "\n", encoding="utf-8")
    print(f"\nSaved timings to {args.out}")

    if args.rebuild:
        import subprocess

        gen_script = Path(__file__).resolve().parent / "generate_terminal.py"
        return subprocess.call([sys.executable, str(gen_script), "--mock"])

    print(
        "\nRun this to regenerate SVGs with your real typing:\n"
        "  python scripts/generate_terminal.py --mock\n"
        "(Or push scripts/typing_profile.json to main so GitHub Actions updates live stats.)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
