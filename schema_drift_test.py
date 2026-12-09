#!/usr/bin/env python
"""Unit test of the drift comparator (offline; runs with plain python or pytest)."""

from schema_drift import ABSENT, compare


def test_compare_lists_each_difference():
    server = {"properties": {"ra": {"minValue": 0}, "dec": {"type": "number"}}}
    vendored = {"properties": {"ra": {"minimum": 0}, "dec": {"type": "number"}}}
    got = {(d.path, d.server, d.vendored) for d in compare(server, vendored, "x.json")}
    assert got == {
        ("/properties/ra/minValue", 0, ABSENT),
        ("/properties/ra/minimum", ABSENT, 0),
    }
    assert compare(server, server) == []


if __name__ == "__main__":
    test_compare_lists_each_difference()
    print("ok")
