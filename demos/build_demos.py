#!/usr/bin/env python3
"""Build the animated terminal demos (asciinema v2 .cast files).

Each demo is a scripted replay of a Claude session using the Trillian MCP
tools. Every tool response shown is a genuine response from
https://api.trillianverse.org, captured live on 2026-07-07 and trimmed for
display — no numbers are invented. Rendering to SVG is done by render.sh.

Usage:  python3 demos/build_demos.py     (writes demos/casts/*.cast)
"""

from __future__ import annotations

import json
import random
import textwrap
from pathlib import Path

WIDTH, HEIGHT = 100, 28
OUT_DIR = Path(__file__).resolve().parent / "casts"

RESET = "\x1b[0m"
BOLD = "\x1b[1m"
DIM = "\x1b[2m"
CYAN = "\x1b[36m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"


class Cast:
    """Accumulates asciinema v2 events with human-feeling timing."""

    def __init__(self, title: str) -> None:
        self.title = title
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
        self.pause(4.0)  # hold the finished frame before a player loops
        header = {
            "version": 2,
            "width": WIDTH,
            "height": HEIGHT,
            "title": self.title,
            "env": {"TERM": "xterm-256color", "SHELL": "/bin/zsh"},
        }
        with path.open("w") as fh:
            fh.write(json.dumps(header) + "\n")
            for event in self.events:
                fh.write(json.dumps(event) + "\n")
        print(f"wrote {path}  ({self.t:.1f}s, {len(self.events)} events)")


# --- demo 1: ask about the sky -------------------------------------------

def crab_nebula() -> Cast:
    c = Cast("Trillian MCP — the sky at the Crab Nebula")
    c.user("What does Trillian know about the sky within 3 arcminutes of the Crab Nebula?")
    c.tool('gaia_edr3_cone_search(ra: "83.633d", dec: "+22.0145d", radius: "3m")')
    c.result("241 sources")
    c.data([
        '{"source_id": 3403817691532782208, "ra": 83.62537, "dec": 21.98275,',
        ' "parallax": 1.4185, "pmra": 0.987, "pmdec": 1.524, "phot_g_mean_mag": 13.648}',
        "…",
    ])
    c.tool('two_mass_cone_search(ra: "83.633d", dec: "+22.0145d", radius: "3m")')
    c.result("185 sources")
    c.data([
        '{"ra": 83.625355, "dec": 21.982718, "designation": "05343008+2158577",',
        ' "j_m": 12.176, "h_m": 11.854, "k_m": 11.712, "ph_qual": "AAA"}',
        "…",
    ])
    c.answer(
        "Within 3′ of the Crab Nebula, Trillian returns 241 Gaia EDR3 sources and "
        "185 2MASS point sources. The brightest Gaia star in the field (G = 13.6) is "
        "the same object as 2MASS 05343008+2158577 (J = 12.2, quality AAA) — the "
        "positions agree to 0.1″. Its parallax of 1.42 mas places it roughly 700 pc "
        "away: a foreground star. The Crab itself lies about 2 kpc beyond it."
    )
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
    "crab-nebula": crab_nebula,
    "which-images": which_images,
    "wont-guess": wont_guess,
}


def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    for name, build in DEMOS.items():
        build().write(OUT_DIR / f"{name}.cast")


if __name__ == "__main__":
    main()
