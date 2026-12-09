#!/usr/bin/env python
"""Unit test of the drift comparator (offline; runs with plain python or pytest)."""

import tempfile
from pathlib import Path

from schema_drift import ABSENT, compare, find_drift


def test_compare_lists_each_difference():
    server = {"properties": {"ra": {"minValue": 0}, "dec": {"type": "number"}}}
    vendored = {"properties": {"ra": {"minimum": 0}, "dec": {"type": "number"}}}
    got = {(d.path, d.server, d.vendored) for d in compare(server, vendored, "x.json")}
    assert got == {
        ("/properties/ra/minValue", 0, ABSENT),
        ("/properties/ra/minimum", ABSENT, 0),
    }
    assert compare(server, server) == []

    # An absent or empty schema root must fail, not report "no drift". Use a
    # valid git repo and ref so the git checks pass and only the guard can raise.
    with tempfile.TemporaryDirectory() as tmp:
        for root in (Path(tmp), Path(tmp) / "missing"):
            try:
                find_drift(Path(__file__).resolve().parent, "HEAD", root)
            except RuntimeError as exc:
                assert "no vendored schemas" in str(exc), exc
            else:
                raise AssertionError("empty vendored root passed silently")


if __name__ == "__main__":
    test_compare_lists_each_difference()
    print("ok")
