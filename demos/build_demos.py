#!/usr/bin/env python3
"""Build the animated terminal demos (asciinema v2 .cast files).

Two kinds of demo live here:

- Scripted replays (`which_images`, `wont_guess`): short, curated sessions.
  Every tool response shown is a genuine response from
  https://api.trillianverse.org, captured live on 2026-07-07 and trimmed for
  display — no numbers are invented.
- The transcript replay (`crab_pulsar`): built directly from
  transcripts/crab-pulsar-session.txt, the unedited output of a real Claude
  session using these tools. The text file is the source of truth; this
  script only adds pacing.

Rendering to SVG is done by render.sh.

Usage:  python3 demos/build_demos.py     (writes demos/casts/*.cast)
"""

from __future__ import annotations

import json
import random
import textwrap
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT_DIR = HERE / "casts"
TRANSCRIPT = HERE.parent / "transcripts" / "crab-pulsar-session.txt"

WIDTH = 100
END_HOLD_S = 9.0  # default readable final frame before a looping player restarts

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
CYAN = "\x1b[36m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"


class Cast:
    """Accumulates asciinema v2 events with human-feeling timing."""

    def __init__(self, title: str, height: int = 28, end_hold: float = END_HOLD_S) -> None:
        self.title = title
        self.height = height
        self.end_hold = end_hold
        self.events: list[list] = []
        self.t = 0.8
        self.rng = random.Random(20260707)  # deterministic output

    def out(self, text: str) -> None:
        self.events.append([round(self.t, 4), "o", text])

    def pause(self, seconds: float) -> None:
        self.t += seconds

    def newline(self, n: int = 1) -> None:
        self.out("\r\n" * n)

    def type_text(self, text: str, cps: float = 32.0) -> None:
        for ch in text:
            self.out(ch)
            self.t += (1.0 / cps) * self.rng.uniform(0.55, 1.7)

    # --- semantic pieces -------------------------------------------------

    def user(self, text: str) -> None:
        """A typed user prompt line (wrapped)."""
        self.out(f"{BOLD}{CYAN}❯{RESET} ")
        self.pause(0.6)
        lines = textwrap.wrap(text, WIDTH - 4)
        for i, line in enumerate(lines):
            if i:
                self.newline()
                self.out("  ")
            self.type_text(line)
        self.newline(2)
        self.pause(0.5)

    def tool(self, call: str, wait: float = 1.4) -> None:
        """A tool-call line, then a thinking pause."""
        self.out(f"{GREEN}⏺{RESET} {call}")
        self.newline()
        self.pause(wait)

    def result(self, summary: str, color: str = "") -> None:
        self.out(f"  {DIM}⎿ {color}{summary}{RESET}")
        self.newline()
        self.pause(0.35)

    def data(self, lines: list[str]) -> None:
        for line in lines:
            self.out(f"    {DIM}{line[: WIDTH - 5]}{RESET}")
            self.newline()
            self.pause(0.12)
        self.newline()
        self.pause(0.4)

    def answer(self, text: str) -> None:
        """Assistant prose, revealed line by line."""
        for line in textwrap.wrap(text, WIDTH - 2):
            self.out(line)
            self.newline()
            self.pause(0.28)
        self.newline()
        self.pause(0.6)

    def write(self, path: Path) -> None:
        # The cast's duration is the timestamp of its LAST EVENT — a trailing
        # pause with no event is silently dropped by players. Emit a harmless
        # final event so the finished frame actually holds before a loop.
        self.pause(self.end_hold)
        self.out(RESET)
        header = {
            "version": 2,
            "width": WIDTH,
            "height": self.height,
            "title": self.title,
            "env": {"TERM": "xterm-256color", "SHELL": "/bin/zsh"},
        }
        with path.open("w") as fh:
            fh.write(json.dumps(header) + "\n")
            for event in self.events:
                fh.write(json.dumps(event) + "\n")
        print(f"wrote {path}  ({self.t:.1f}s, {len(self.events)} events)")


# --- demo 1: the real session (from the unedited transcript) ---------------

TABLE_CHARS = "┌┬┐├┼┤└┴┘│─"


def crab_pulsar() -> Cast:
    """Replay transcripts/crab-pulsar-session.txt with pacing.

    Line classification: first non-empty line is the user prompt; lines
    starting with '⏺' open an assistant paragraph; 'Called trillian' lines
    are collapsed tool-call notes; box-drawing lines are table rows (shown
    as-is, then held); everything else is prose, revealed line by line.
    """
    raw = TRANSCRIPT.read_text().rstrip().splitlines()
    lines = [ln.rstrip() for ln in raw]

    c = Cast("Trillian MCP — a real session: finding the Crab Pulsar", height=38, end_hold=22.0)

    # user prompt
    first = next(i for i, ln in enumerate(lines) if ln.strip())
    c.user(lines[first].strip())

    in_table = False
    for ln in lines[first + 1:]:
        stripped = ln.strip()
        if not stripped:
            if in_table:
                c.pause(4.0)  # let the table breathe
                in_table = False
            c.newline()
            c.pause(0.55)
            continue
        if any(ch in TABLE_CHARS for ch in stripped):
            c.out(ln[:WIDTH])
            c.newline()
            c.pause(0.18)
            in_table = True
            continue
        in_table = False
        if stripped.startswith("Called trillian"):
            c.out(f"  {DIM}{GREEN}⏺{RESET}{DIM} {stripped}{RESET}")
            c.newline()
            c.pause(1.8)
            continue
        if stripped.startswith("⏺"):
            body = stripped[1:].strip()
            prefix = f"{GREEN}⏺{RESET} "
            for i, wrapped in enumerate(textwrap.wrap(body, WIDTH - 2)):
                c.out((prefix if i == 0 else "  ") + wrapped)
                c.newline()
                c.pause(0.35)
            c.pause(0.8)
            continue
        # prose (keep the transcript's own indentation feel)
        indent = "  " if ln.startswith(" ") else ""
        for wrapped in textwrap.wrap(stripped, WIDTH - 2 - len(indent)):
            c.out(indent + wrapped)
            c.newline()
            c.pause(0.35)
    return c


# --- demo 2: find the actual files ----------------------------------------

def which_images() -> Cast:
    c = Cast("Trillian MCP — which images cover this spot?")
    c.user("Which images in Trillian's index cover that position?")
    c.tool('file_cone_search(ra: "83.633d", dec: "+22.0145d", radius: "10m")', wait=1.8)
    c.result("63 files across 3 datasets")
    c.data([
        '{"scidd": "scidd:/astro/file/galex/gr6/AIS_309_0001_sg28-nd-int.fits",',
        ' "dataset": "galex.gr6", "file_size": 59002560,',
        ' "url": "http://galex.stsci.edu/data/GR6/pipe/02-vsn/50309-AIS_309/…"}',
        '{"scidd": "scidd:/astro/file/2mass/allsky/ji0800091.fits;uniqueid=19971018.n.80",',
        ' "dataset": "2mass.allsky", "file_size": 2111040,',
        ' "url": "https://irsa.ipac.caltech.edu/ibe/data/twomass/allsky/…"}',
        '{"scidd": "scidd:/astro/file/wise/allsky/02581a124-w2-int-1b.fits",',
        ' "dataset": "wise.allsky",',
        ' "url": "https://irsa.ipac.caltech.edu/ibe/data/wise/allsky/…"}',
        "…",
    ])
    c.answer(
        "63 image files cover this field: 30 from GALEX GR6 (ultraviolet), 24 from "
        "WISE (mid-infrared), and 9 from 2MASS (near-infrared). Each file is "
        "addressed by a stable SciDD identifier and resolves to a URL at its home "
        "archive — ultraviolet through infrared, across three archives, from one "
        "query."
    )
    return c


# --- demo 3: the server that won't guess -----------------------------------

def wont_guess() -> Cast:
    c = Cast("Trillian MCP — it will not guess your units")
    c.user("Find 2MASS sources within 30 arcsec of 05:34:32 +22:00:52.")
    c.tool('two_mass_cone_search(ra: "05:34:32", dec: "+22:00:52", radius: "30 arcsec")', wait=0.9)
    c.result(
        '{"error": "ambiguous_units", "field": "ra", "question": "Is RA in hours or degrees?"}',
        color=YELLOW,
    )
    c.newline()
    c.answer(
        "That right ascension is ambiguous — 05:34:32 could be hours or degrees, "
        "and the service refuses to guess. Which did you mean?"
    )
    c.user("hours")
    c.tool('two_mass_cone_search(ra: "05h34m32s", dec: "+22:00:52", radius: "30 arcsec")')
    c.result("20 sources")
    c.answer(
        "20 sources within 30″; the brightest is 2MASS 05343124+2201020 at "
        "K = 12.6. Sexagesimal input without units is answered with a structured "
        "question, never an assumption — a wrong guess here would be a wrong "
        "field on the sky."
    )
    return c


DEMOS = {
    "crab-pulsar": crab_pulsar,
    "which-images": which_images,
    "wont-guess": wont_guess,
}


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, build in DEMOS.items():
        build().write(OUT_DIR / f"{name}.cast")


if __name__ == "__main__":
    main()
