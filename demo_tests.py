#!/usr/bin/env python
"""Lightweight sanity checks for MCP tool handlers (no pytest)."""

from __future__ import annotations

import json
import sys
import warnings

from server_skeleton import (
    gaia_edr3_cone_search,
    gaia_edr3_lookup,
    two_mass_cone_search,
    two_mass_lookup,
)

warnings.filterwarnings("ignore", category=FutureWarning, module=r"jsonschema.*")


def _print_result(name: str, result: dict) -> None:
    print(f"=== {name} ===")
    print(json.dumps(result, indent=2))


def main() -> int:
    failures = 0

    result = two_mass_cone_search(
        ra="288.477966",
        dec="-23.343443",
        radius="9 arcsec",
        columns="ra,dec,designation",
    )
    _print_result("2MASS cone search", result)
    if result.get("status") != 200 or not isinstance(result.get("data"), list):
        failures += 1

    result = two_mass_lookup("00390556+0003277", columns="ra,dec")
    _print_result("2MASS lookup", result)
    if result.get("status") != 200 or not isinstance(result.get("data"), dict):
        failures += 1

    result = gaia_edr3_cone_search(
        ra="12h34m22s",
        dec="-34.56d",
        radius="70 arcsec",
        columns="source_id,ra,dec",
    )
    _print_result("Gaia EDR3 cone search", result)
    if result.get("status") != 200:
        failures += 1

    result = gaia_edr3_lookup("4038848092638268032", columns="ra,dec")
    _print_result("Gaia EDR3 lookup", result)
    if result.get("status") != 200:
        failures += 1

    if failures:
        print(f"Failures: {failures}")
        return 1

    print("All demo checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
