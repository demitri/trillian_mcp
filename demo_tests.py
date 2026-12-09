#!/usr/bin/env python
"""
Sanity checks for the MCP tool handlers (no pytest).

Two suites:

* **Offline** — always run, no network. For every tool, one call with valid
  arguments (asserting the HTTP request that *would* be sent: method, path,
  query parameters, body) and one or more with invalid arguments (asserting the
  structured error). The HTTP layer is swapped for a recorder, so these tests
  cover exactly the part that is ours: argument parsing, client-side bounds,
  schema validation and the shape of what goes on the wire. A separate `wire`
  suite drives the real HTTP layer against a stub server bound to localhost,
  since replacing `_http` leaves URL construction, query encoding and the POST
  content type untested — and two of this branch's bugs lived exactly there.

* **Live** — run only if the server named by TRILLIAN_BASE_URL answers, and
  skipped with a message otherwise. Deliberately gentle: tiny radii, explicit
  small limits, no broad filename or prefix searches (the filename-search
  endpoint materializes its whole result set and has OOM-killed the server).

    python3 demo_tests.py            # offline, plus live if reachable
    python3 demo_tests.py --offline  # never touch the network
"""

from __future__ import annotations

import contextlib
import json
import pathlib
import sys
import warnings
from typing import Any, Dict, List, Optional

import requests

import server_skeleton
from server_skeleton import ToolErrorCode, ToolResult

warnings.filterwarnings("ignore", category=FutureWarning, module=r"jsonschema.*")


# ---------------------------------------------------------------------------
# Tiny test harness
# ---------------------------------------------------------------------------

class Recorder:
    """Stands in for server_skeleton._http and records what it was asked to send."""

    def __init__(self, status: int = 200, data: Any = None,
                 more_results: Optional[str] = None) -> None:
        self.status = status
        self.data = [] if data is None else data
        self.more_results = more_results
        self.calls: List[Dict[str, Any]] = []

    def __call__(self, method: str, path: str, **kwargs: Any) -> ToolResult:
        self.calls.append({"method": method, "path": path, **kwargs})
        return ToolResult(status=self.status, data=self.data, more_results=self.more_results)

    @property
    def call(self) -> Dict[str, Any]:
        assert len(self.calls) == 1, f"expected exactly one HTTP call, got {len(self.calls)}"
        # A missing key means the request was built differently than expected
        # (a GET where a POST was due, a body sent as form data rather than
        # json=). That is a finding, so it reads as a failed comparison rather
        # than a KeyError that stops the whole run.
        return _Missing(self.calls[0])


class _Absent:
    """
    Stands in for a key a recorded request does not have.

    Indexing it again yields itself and it equals nothing, so an assertion
    about `call["json"]["polygon"]` on a request that carried no JSON body
    reports a failed comparison naming what was actually sent, instead of
    stopping the run with a KeyError or a TypeError.
    """

    def __init__(self, description: str) -> None:
        self.description = description

    def __getitem__(self, key: Any) -> "_Absent":
        return self

    def __eq__(self, other: Any) -> bool:
        return False

    def __hash__(self) -> int:
        return id(self)

    def __repr__(self) -> str:
        return self.description


class _Missing(dict):
    def __missing__(self, key: str) -> _Absent:
        return _Absent(f"<no {key!r} in this request; it carried {sorted(self)}>")


@contextlib.contextmanager
def recording(status: int = 200, data: Any = None, more_results: Optional[str] = "false"):
    recorder = Recorder(status=status, data=data, more_results=more_results)
    original = server_skeleton._http
    server_skeleton._http = recorder
    try:
        yield recorder
    finally:
        server_skeleton._http = original


class Results:
    def __init__(self) -> None:
        self.passed = 0
        self.failures: List[str] = []

    def check(self, name: str, condition: bool, detail: str = "") -> None:
        if condition:
            self.passed += 1
        else:
            self.failures.append(f"{name}: {detail}" if detail else name)

    def equal(self, name: str, actual: Any, expected: Any) -> None:
        self.check(name, actual == expected, f"expected {expected!r}, got {actual!r}")

    def error_is(self, name: str, result: Dict[str, Any], code: ToolErrorCode) -> None:
        self.check(
            name,
            result.get("error") == code.value,
            f"expected error {code.value!r}, got {json.dumps(result)[:300]}",
        )
        # Every refusal of the caller's input must name why it was refused —
        # the server's rule, a representation limit, or this service's own
        # policy. Checked on each one rather than promised in a docstring,
        # because three review rounds running found a bound of ours described
        # as something the server would reject.
        if code in server_skeleton.INPUT_REFUSAL_CODES:
            self.check(
                f"{name}: names its constraint source",
                result.get("constraint") in {source.value for source
                                             in server_skeleton.ConstraintSource},
                f"constraint={result.get('constraint')!r} in {json.dumps(result)[:200]}",
            )


# A registry payload shaped like the real one, for the tools that read it
# without needing a branch server to be running.
FAKE_REGISTRY = {
    "registry": "scidd/astro",
    "spec": "SciDD 1.0 draft 1",
    "datasets": {
        "2mass": {
            "releases": {"allsky": {"frozen": True}},
            "file": {"disambiguator": "scan"},
            "catalogs": {
                "psc": {
                    "id_column": "pts_key",
                    "sort_column": "pts_key",
                    "releases": ["allsky"],
                    "columns": {"ra": "float", "dec": "float", "pts_key": "int"},
                }
            },
        },
        "gaia": {
            "releases": {"dr2": {"frozen": True}, "edr3": {"frozen": True}},
            "catalogs": {
                "source": {
                    "id_column": "source_id",
                    "sort_column": "source_id",
                    "releases": ["dr2", "edr3"],
                    "columns": {"ra": "float", "dec": "float", "source_id": "int"},
                    "release_specific_columns": {"edr3": {"pseudocolour": "float"}},
                }
            },
        },
    },
}


# ---------------------------------------------------------------------------
# Offline: valid inputs — assert what would go on the wire
# ---------------------------------------------------------------------------

def offline_valid(r: Results) -> None:
    # Pin the coordinate parsing the demos depend on, so tightening unit
    # detection cannot quietly change what a string means.
    for text, degrees in [("83.633d", 83.633), ("05h34m32s", 83.6333333),
                          ("12.5deg", 12.5), ("12 hours", 180.0), ("188.59", 188.59)]:
        r.check(f"ra {text!r} parses to {degrees}",
                abs(server_skeleton._parse_ra(text) - degrees) < 1e-4,
                server_skeleton._parse_ra(text))
    for text, degrees in [("-23:20:36", -23.3433333), ("+22.0145d", 22.0145), ("22.0145", 22.0145)]:
        r.check(f"dec {text!r} parses to {degrees}",
                abs(server_skeleton._parse_dec(text) - degrees) < 1e-4,
                server_skeleton._parse_dec(text))

    with recording() as rec:
        server_skeleton.two_mass_cone_search(ra="288.477966", dec="-23.343443", radius="9 arcsec")
        call = rec.call
    r.equal("2mass cone: path", call["path"], "/astro/data/2mass/allsky/query")
    r.equal("2mass cone: method", call["method"], "GET")
    r.equal("2mass cone: radius arcsec", round(call["params"]["radius"], 6), 9.0)
    r.equal("2mass cone: default columns joined",
            call["params"]["columns"], server_skeleton.DEFAULT_TWOMASS_COLUMNS)
    r.check("2mass cone: release not sent as a query param", "release" not in call["params"])

    with recording() as rec:
        server_skeleton.two_mass_lookup("00390556+0003277", columns="ra,dec")
        call = rec.call
    r.equal("2mass lookup: path", call["path"], "/astro/data/2mass/allsky/00390556+0003277/dm/ra,dec")

    with recording() as rec:
        server_skeleton.gaia_dr3_cone_search(ra="12h34m22s", dec="-34.56d", radius="70 arcsec",
                                              columns="source_id,ra,dec")
        call = rec.call
    r.equal("gaia dr3 cone: path", call["path"],
            "/astro/data/gaia/dr3/source_catalog/cone-search")
    r.equal("gaia dr3 cone: columns joined", call["params"]["columns"], "source_id,ra,dec")
    r.check("gaia dr3 cone: hours converted", abs(call["params"]["ra"] - 188.5916667) < 1e-4,
            call["params"]["ra"])

    with recording() as rec:
        server_skeleton.gaia_dr3_lookup("4038848092638268032", columns="ra,dec")
        call = rec.call
    r.equal("gaia dr3 lookup: path", call["path"],
            "/astro/data/gaia/dr3/4038848092638268032/dm/ra,dec")

    with recording() as rec:
        server_skeleton.gaia_dr4_cone_search(ra="12h34m22s", dec="-34.56d", radius="70 arcsec",
                                              columns="source_id,ra_j2000", epoch=2000.0)
        call = rec.call
    r.equal("gaia dr4 cone: path", call["path"],
            "/astro/data/gaia/dr4/source_catalog/cone-search")
    r.equal("gaia dr4 cone: columns joined", call["params"]["columns"], "source_id,ra_j2000")
    r.equal("gaia dr4 cone: epoch sent", call["params"]["epoch"], 2000.0)

    with recording() as rec:
        server_skeleton.gaia_dr4_cone_search(ra="10d", dec="10d", radius="9 arcsec")
        call = rec.call
    r.check("gaia dr4 cone: epoch omitted by default", "epoch" not in call["params"], call["params"])
    r.equal("gaia dr4 cone: default columns", call["params"]["columns"],
            server_skeleton.DEFAULT_GAIA_COLUMNS)

    with recording() as rec:
        server_skeleton.gaia_dr4_lookup("4038848092638268032", columns="ra,dec")
        call = rec.call
    r.equal("gaia dr4 lookup: path", call["path"],
            "/astro/data/gaia/dr4/4038848092638268032/dm/ra,dec")

    # The retired EDR3 tools send nothing and name their replacement.
    for name, args, replacement in [
        ("gaia_edr3_cone_search", dict(ra="12h34m22s", dec="-34.56d", radius="70 arcsec"),
         "gaia_dr3_cone_search"),
        ("gaia_edr3_lookup", dict(source_id="4038848092638268032"), "gaia_dr3_lookup"),
    ]:
        with recording() as rec:
            result = getattr(server_skeleton, name)(**args)
        r.equal(f"{name}: retired error", result.get("error"), "catalog_retired")
        r.equal(f"{name}: names the DR3 replacement", result.get("replacement"), replacement)
        r.equal(f"{name}: sends no request", rec.calls, [])

    # Mirrors of the 2MASS assertion: all four /dm/ sites are structurally the
    # same, and two of them were left unwrapped when the escaping went in.
    for name, arguments, expected in [
        ("wise_allwise_lookup", dict(designation="J234939.38-430146.9", columns="ra,dec"),
         "/astro/data/wise/allwisesc/J234939.38-430146.9/dm/ra,dec"),
        ("galex_gasc_lookup", dict(ggoid="2554106137793265665", columns="ra,dec"),
         "/astro/data/galex/gr6/gasc/2554106137793265665/dm/ra,dec"),
    ]:
        with recording() as rec:
            getattr(server_skeleton, name)(**arguments)
        r.equal(f"{name}: commas separate columns in the /dm/ path",
                rec.call["path"], expected)

    with recording() as rec:
        server_skeleton.wise_allwise_lookup("J234939.38-430146.9", columns="ra,dec")
        call = rec.call
    r.equal("wise lookup: path", call["path"],
            "/astro/data/wise/allwisesc/J234939.38-430146.9/dm/ra,dec")

    with recording() as rec:
        server_skeleton.wise_allwise_cone_search(ra="54.32d", dec="25.25d", radius="20 arcsec",
                                                 limit=10)
        call = rec.call
    r.equal("wise cone: path", call["path"], "/astro/data/wise/allwise/asc/query")
    r.equal("wise cone: columns", call["params"]["columns"], server_skeleton.DEFAULT_WISE_COLUMNS)
    r.equal("wise cone: limit", call["params"]["limit"], 10)

    with recording() as rec:
        server_skeleton.galex_gasc_lookup("2554106137793265665", columns="ra,dec")
        call = rec.call
    r.equal("galex lookup: path", call["path"],
            "/astro/data/galex/gr6/gasc/2554106137793265665/dm/ra,dec")

    with recording() as rec:
        server_skeleton.galex_gasc_region_query("[[10,10],[10,11],[11,11]]", columns="ra,dec",
                                                catalog="secondary")
        call = rec.call
    r.equal("galex region: path", call["path"],
            "/astro/data/galex/gr6/gasc/secondary/region-query")
    r.equal("galex region: region is a JSON string on the wire",
            call["params"]["region"], "[[10, 10], [10, 11], [11, 11]]")

    with recording() as rec:
        server_skeleton.file_cone_search(ra="99d", dec="86d", radius="350\"",
                                         datasets="galex.gr6,wise.allwise")
        call = rec.call
    r.equal("file cone: path", call["path"], "/astro/data/file-cone-search")
    r.equal("file cone: datasets joined, not a repeated parameter",
            call["params"]["datasets"], "galex.gr6,wise.allwise")

    with recording() as rec:
        server_skeleton.filename_search("aJ_asky_980420n_s055_0001.fits",
                                        matching="startswith", dataset="2mass.allsky", limit=5)
        call = rec.call
    r.equal("filename search: path", call["path"], "/astro/data/filename-search")
    r.equal("filename search: the dotted dataset goes on the wire intact "
            "(the endpoint reads no `release` parameter)",
            call["params"]["dataset"], "2mass.allsky")
    r.check("filename search: no separate release parameter is sent",
            "release" not in call["params"], call["params"])
    r.equal("filename search: limit sent", call["params"]["limit"], 5)
    r.check("filename search: no `path` parameter is ever sent", "path" not in call["params"])

    fname = "aJ_asky_980420n_s055_0001.fits"
    with recording(data=[{"scidd": "x"}] * 5, more_results="false"):
        result = server_skeleton.filename_search(fname, dataset="2mass.allsky", limit=5)
    r.equal("filename search: reports the applied limit", result["limit_applied"], 5)
    r.check("filename search: a full page with header false is not truncated",
            result.get("more_results_available") is False and "truncated" not in result,
            json.dumps(result)[:200])
    with recording(data=[{"scidd": "x"}] * 2, more_results="true"):
        result = server_skeleton.filename_search(fname, dataset="2mass.allsky", limit=5)
    r.check("filename search: header true reports truncation even below the limit",
            result.get("truncated") is True and result.get("more_results_available") is True,
            json.dumps(result)[:200])
    with recording(data=[{"scidd": "x"}] * 5, more_results=None):
        result = server_skeleton.filename_search(fname, dataset="2mass.allsky", limit=5)
    r.error_is("filename search: a missing more-results header is an error", result,
               ToolErrorCode.MORE_RESULTS_UNKNOWN)

    with recording() as rec:
        server_skeleton.filename_search("aJ_asky_980420n_s055_0001.fits", dataset="2mass",
                                        uniqueid="19980420.n.55")
        call = rec.call
    r.equal("filename search: a well-formed 2MASS uniqueid is sent",
            call["params"]["uniqueid"], "19980420.n.55")

    with recording() as rec:
        # The server formats the scan number with a minimum width, so a wide
        # one is legal; this client must not invent a narrower rule.
        server_skeleton.filename_search("aJ_asky_980420n_s055_0001.fits", dataset="2mass",
                                        uniqueid="19980420.n.10000")
        call = rec.call
    r.equal("filename search: a five-digit scan number is accepted",
            call["params"]["uniqueid"], "19980420.n.10000")

    with recording() as rec:
        server_skeleton.images_containing_point(ra="83.633d", dec="22.0145d",
                                                datasets="galex.gr6,wise.allwise", limit=10)
        call = rec.call
    r.equal("images containing point: path", call["path"], "/astro/data/images-containing-point")
    r.equal("images containing point: datasets joined",
            call["params"]["datasets"], "galex.gr6,wise.allwise")

    with recording() as rec:
        server_skeleton.images_in_polygon("[[83.5,22.0],[83.7,22.0],[83.7,22.2]]", limit=25)
        call = rec.call
    r.equal("images in polygon: method", call["method"], "POST")
    r.equal("images in polygon: path", call["path"], "/astro/data/images-in-polygon")
    r.equal("images in polygon: polygon in the JSON body",
            call["json"]["polygon"], [[83.5, 22.0], [83.7, 22.0], [83.7, 22.2]])
    r.equal("images in polygon: limit in the body", call["json"]["limit"], 25)

    with recording() as rec:
        server_skeleton.fits_header_search(value="SDSS 2.5-M", value_operator="is",
                                           returned_keywords="EXPTIME,DATE-OBS",
                                           filename_contains="frame", limit=5)
        call = rec.call
    with recording(data=[{"scidd": "x"}], more_results="true"):
        result = server_skeleton.fits_header_search(value="SDSS 2.5-M", value_operator="is")
    r.check("fits header search: header true reports truncation",
            result.get("truncated") is True and result.get("more_results_available") is True,
            json.dumps(result)[:200])
    with recording(data=[{"scidd": "x"}], more_results="false"):
        result = server_skeleton.fits_header_search(value="SDSS 2.5-M", value_operator="is")
    r.check("fits header search: header false reports complete",
            result.get("more_results_available") is False and "truncated" not in result,
            json.dumps(result)[:200])
    with recording(data=[{"scidd": "x"}], more_results=None):
        result = server_skeleton.fits_header_search(value="SDSS 2.5-M", value_operator="is")
    r.error_is("fits header search: a missing more-results header is an error", result,
               ToolErrorCode.MORE_RESULTS_UNKNOWN)

    r.equal("fits header search: method", call["method"], "POST")
    r.equal("fits header search: single text clause", call["json"]["header_query"],
            [{"value": "SDSS 2.5-M", "value_operator": "is"}])
    r.equal("fits header search: returned keywords split",
            call["json"]["returned_keywords"], ["EXPTIME", "DATE-OBS"])
    r.equal("fits header search: filename_contains becomes a filename_query",
            call["json"]["filename_query"], {"value": "frame", "comparison": "contains"})

    with recording() as rec:
        server_skeleton.fits_header_search(value="100", value_operator="greater than")
        call = rec.call
    r.equal("fits header search: numeric clause value is a number",
            call["json"]["header_query"][0]["value"], 100)

    with recording() as rec:
        server_skeleton.fits_header_search(value="100.5", value_operator="less than")
        call = rec.call
    r.equal("fits header search: fractional numeric clause value kept as a float",
            call["json"]["header_query"][0]["value"], 100.5)

    with recording() as rec:
        server_skeleton.fits_header_search(value="9007199254740993", value_operator="greater than")
        call = rec.call
    r.equal("fits header search: a large integer keeps every digit (not routed through float)",
            call["json"]["header_query"][0]["value"], 9007199254740993)

    with recording() as rec:
        server_skeleton.image_cutout(dataset="galex", release="gr6", ra="83.633d",
                                     dec="22.0145d", boxsize=100, channel="nuv")
        call = rec.call
    r.equal("image cutout: path", call["path"], "/astro/data/galex/gr6/cutout")
    r.equal("image cutout: boxsize", call["params"]["boxsize"], 100)
    r.equal("image cutout: channel", call["params"]["channel"], "nuv")

    with recording() as rec:
        server_skeleton.catalog_metadata("wise", "allwise", "asc")
        call = rec.call
    r.equal("catalog metadata: path", call["path"], "/astro/data/wise/allwise/asc/metadata")

    with recording() as rec:
        server_skeleton.catalog_metadata("gaia", "dr4", "source_catalog")
        call = rec.call
    r.equal("catalog metadata: gaia dr4 path", call["path"],
            "/astro/data/gaia/dr4/source_catalog/metadata")

    with recording() as rec:
        server_skeleton.catalog_metadata("gaia", "dr3", "source_catalog")
        call = rec.call
    r.equal("catalog metadata: gaia dr3 path", call["path"],
            "/astro/data/gaia/dr3/source_catalog/metadata")

    with recording() as rec:
        server_skeleton.file_metadata("frame-irg-004055-1-0111.jpg")
        call = rec.call
    r.equal("file metadata: path", call["path"], "/metadata")

    with recording() as rec:
        server_skeleton.get_file_record("galex", "gr6", "AIS_0_sg31-nd-int.fits")
        call = rec.call
    r.equal("file record: path", call["path"], "/astro/data/galex/gr6/files/AIS_0_sg31-nd-int.fits")

    # Escaping must not disturb the paths that work today: "+" is ordinary in a
    # URL path and 2MASS designations are full of it, and the /dm/ column list
    # is comma-separated.
    with recording() as rec:
        server_skeleton.two_mass_lookup("00390556+0003277", columns="ra,dec")
        call = rec.call
    r.equal("2mass lookup: '+' stays literal in the path and commas separate columns",
            call["path"], "/astro/data/2mass/allsky/00390556+0003277/dm/ra,dec")

    with recording() as rec:
        server_skeleton.get_file_record("galex", "gr6", "a file with spaces.fits")
        call = rec.call
    r.equal("file record: a space is percent-encoded, not passed through",
            call["path"], "/astro/data/galex/gr6/files/a%20file%20with%20spaces.fits")

    with recording(data={"scidd": "scidd:/astro/data/gaia/dr2/source/4295806720",
                         "type": "record", "result": {}}) as rec:
        result = server_skeleton.resolve_scidd("scidd:/astro/data/gaia/dr2/source/4295806720")
        call = rec.call
    r.equal("resolve: path", call["path"], "/resolve")
    r.equal("resolve: scidd parameter", call["params"]["scidd"],
            "scidd:/astro/data/gaia/dr2/source/4295806720")
    r.equal("resolve: success is passed through", result["status"], 200)

    with recording(data={"scidd": "s", "type": "file",
                         "result": {"urls": ["https://example/x.fits"], "sha256": None,
                                    "sha256_note": "no sha256 was recorded at ingestion"}}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/2mass/allsky/x.fits")
    r.check("resolve: null sha256 is surfaced as a caveat, not silence",
            "caveat" in result and "sha256" in result["caveat"], json.dumps(result)[:200])

    server_skeleton._REGISTRY_CACHE.clear()
    with recording(data=FAKE_REGISTRY):
        result = server_skeleton.list_datasets()
    r.equal("list_datasets: summarizes datasets", sorted(result["data"]["datasets"]),
            ["2mass", "gaia"])
    r.equal("list_datasets: reports the 2MASS file disambiguator",
            result["data"]["datasets"]["2mass"]["file_disambiguator"], "scan")
    r.equal("list_datasets: reports column counts rather than every column",
            result["data"]["datasets"]["gaia"]["catalogs"]["source"]["column_count"], 3)

    with recording(data=FAKE_REGISTRY) as rec:
        result = server_skeleton.get_catalog_columns("gaia", "source")
        r.equal("registry is cached: no second fetch", len(rec.calls), 0)
    r.check("get_catalog_columns: notes that release-specific columns are omitted",
            "note" in result["data"], json.dumps(result)[:200])
    result = server_skeleton.get_catalog_columns("gaia", "source", release="edr3")
    r.check("get_catalog_columns: release-specific columns included when asked",
            "pseudocolour" in result["data"]["columns"], list(result["data"]["columns"]))
    server_skeleton._REGISTRY_CACHE.clear()


# ---------------------------------------------------------------------------
# Offline: invalid inputs — assert the structured error
# ---------------------------------------------------------------------------

def offline_invalid(r: Results) -> None:
    with recording() as rec:
        r.error_is("2mass cone: sexagesimal RA without units is questioned",
                   server_skeleton.two_mass_cone_search(ra="12:34:22", dec="-23:20:36", radius="9 arcsec"),
                   ToolErrorCode.AMBIGUOUS_UNITS)
        r.error_is("2mass cone: oversized radius refused",
                   server_skeleton.two_mass_cone_search(ra="10d", dec="10d", radius="2 deg"),
                   ToolErrorCode.RADIUS_TOO_LARGE)
        r.error_is("2mass cone: unknown column named",
                   server_skeleton.two_mass_cone_search(ra="10d", dec="10d", radius="9 arcsec",
                                                        columns="ra,dec,jmag"),
                   ToolErrorCode.UNKNOWN_COLUMN)
        r.error_is("2mass cone: unserved release refused",
                   server_skeleton.two_mass_cone_search(ra="10d", dec="10d", radius="9 arcsec",
                                                        release="dr9"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("2mass lookup: malformed designation",
                   server_skeleton.two_mass_lookup("not-a-designation"),
                   ToolErrorCode.VALIDATION_FAILED)
        for label, kw in (("negative radius", dict(ra="10d", dec="10d", radius="-1 arcsec")),
                          ("ra below 0", dict(ra="-1d", dec="10d", radius="9 arcsec")),
                          ("dec above 90", dict(ra="10d", dec="91d", radius="9 arcsec"))):
            with recording() as rec:
                res = server_skeleton.gaia_dr3_cone_search(**kw)
            r.error_is(f"gaia dr3 cone: {label} refused", res, ToolErrorCode.INVALID_ARGUMENT)
            r.equal(f"gaia dr3 cone: {label} sends no request", rec.calls, [])
        r.error_is("gaia dr4 lookup: out-of-range source_id",
                   server_skeleton.gaia_dr4_lookup("12"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("gaia dr3 lookup: non-integer source_id",
                   server_skeleton.gaia_dr3_lookup("abc"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("gaia dr3 lookup: out-of-range source_id",
                   server_skeleton.gaia_dr3_lookup("12"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("wise lookup: malformed designation",
                   server_skeleton.wise_allwise_lookup("J1234"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("wise cone: unknown column named",
                   server_skeleton.wise_allwise_cone_search(ra="10d", dec="10d", radius="10 arcsec",
                                                            columns="ra,dec,w1magg"),
                   ToolErrorCode.UNKNOWN_COLUMN)
        r.error_is("galex lookup: non-integer ggoid",
                   server_skeleton.galex_gasc_lookup("not-a-number"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("galex lookup: out-of-range ggoid",
                   server_skeleton.galex_gasc_lookup("42"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("galex region: unknown catalog",
                   server_skeleton.galex_gasc_region_query("[[1,1],[1,2],[2,2]]", catalog="tertiary"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("galex region: unparseable region JSON",
                   server_skeleton.galex_gasc_region_query("not json"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("galex region: fewer than three vertices",
                   server_skeleton.galex_gasc_region_query("[[1,1],[1,2]]"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("file cone: dec out of range",
                   server_skeleton.file_cone_search(ra="10d", dec="99d", radius="0.01"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("filename search: too-short filename",
                   server_skeleton.filename_search("abc"),
                   ToolErrorCode.VALIDATION_FAILED)
        wildcard_refusal = server_skeleton.filename_search("%" * 16, dataset="2mass")
        r.error_is("filename search: a filename of LIKE wildcards refused",
                   wildcard_refusal, ToolErrorCode.INVALID_ARGUMENT)
        # The server's schema allows '%' and the endpoint would run it, so
        # this is our rule, not one of the server's. `error_is` only checks
        # that a source is named; which source is asserted here.
        r.equal("filename search: the '%' refusal is labelled client policy, not a server rule",
                wildcard_refusal.get("constraint"),
                server_skeleton.ConstraintSource.CLIENT_POLICY.value)
        r.error_is("filename search: underscores do not count toward the prefix length",
                   server_skeleton.filename_search("_" * 16, dataset="2mass"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: a compression extension does not count either",
                   server_skeleton.filename_search("aJ_asky_980420n.gz", dataset="2mass"),
                   ToolErrorCode.INVALID_ARGUMENT)
        # Which source, not merely that one is named: the server accepts a
        # malformed date or hemisphere and quietly matches nothing, so those
        # refusals are ours, while a wrong part count or a non-numeric scan
        # really would be a server error.
        for value, source in [
            ("abcdefgh.x.55", server_skeleton.ConstraintSource.CLIENT_POLICY),
            ("19980420.q.55", server_skeleton.ConstraintSource.CLIENT_POLICY),
            ("19980420.n." + "1" * 10, server_skeleton.ConstraintSource.CLIENT_POLICY),
            ("nonsense", server_skeleton.ConstraintSource.SERVER),
            ("19980420.n.x", server_skeleton.ConstraintSource.SERVER),
        ]:
            r.equal(f"uniqueid {value!r} is refused as {source.value}",
                    server_skeleton.filename_search("aJ_asky_980420n_s055", dataset="2mass",
                                                    uniqueid=value).get("constraint"),
                    source.value)
        r.error_is("filename search: malformed 2MASS uniqueid refused (endpoint would 500)",
                   server_skeleton.filename_search("aJ_asky_980420n_s055", uniqueid="980420n",
                                                   dataset="2mass"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.check("a client-policy refusal says the limit is ours, not the server's",
                server_skeleton.fits_header_search(value="9" * 5000,
                                                   value_operator="greater than")
                .get("constraint") == server_skeleton.ConstraintSource.CLIENT_POLICY.value,
                "client-imposed bounds must not be attributed to the server")
        r.check("a representation refusal is labelled as one",
                server_skeleton.fits_header_search(value="1e-4000",
                                                   value_operator="greater than")
                .get("constraint") == server_skeleton.ConstraintSource.REPRESENTATION.value,
                "unrepresentable values are neither a server rule nor a client policy")
        r.check("a server-rule refusal is labelled as one",
                server_skeleton.filename_search("aJ_asky_980420n_s055", dataset="2mass",
                                                uniqueid="nonsense")
                .get("constraint") == server_skeleton.ConstraintSource.SERVER.value,
                "a real server constraint should say so")
        r.error_is("filename search: a scan number beyond the client bound refused",
                   server_skeleton.filename_search("aJ_asky_980420n_s055", dataset="2mass",
                                                   uniqueid="19980420.n." + "1" * 10),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: a huge numeric literal refused before int() raises",
                   server_skeleton.fits_header_search(value="9" * 5000,
                                                      value_operator="greater than"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: an oversized integer inside header_query refused",
                   server_skeleton.fits_header_search(
                       header_query='[{"value": ' + "9" * 5000 + ', "value_operator": "greater than"}]'),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: an oversized fractional literal inside header_query refused",
                   server_skeleton.fits_header_search(
                       header_query='[{"value": 0.' + "9" * 5000 + ', "value_operator": "greater than"}]'),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: underflow inside header_query refused too",
                   server_skeleton.fits_header_search(
                       header_query='[{"value": 1e-4000, "value_operator": "greater than"}]'),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: an exponent Decimal cannot judge is refused, not sent",
                   server_skeleton.fits_header_search(value="1e-999999999999999999999",
                                                      value_operator="greater than"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: a non-ASCII digit in a uniqueid refused",
                   server_skeleton.filename_search("aJ_asky_980420n_s055", dataset="2mass",
                                                   uniqueid="19980420.n.\u00b2"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("polygon: input nested too deeply is named, not a RecursionError",
                   server_skeleton.images_in_polygon("[" * 1200 + "]" * 1200),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("polygon: an oversized JSON argument refused",
                   server_skeleton.images_in_polygon("[" + "[1,1]," * 30000 + "[2,2]]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: a value that underflows to zero refused",
                   server_skeleton.fits_header_search(value="1e-4000",
                                                      value_operator="greater than"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: matching='contains' not offered at all",
                   server_skeleton.filename_search("sg31", matching="contains"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: matching='contains' refused even with a dataset",
                   server_skeleton.filename_search(".fit", matching="contains", dataset="wise"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: matching='endswith' refused even with a dataset",
                   server_skeleton.filename_search(".fits", matching="endswith",
                                                   dataset="wise.allsky"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: short prefix refused even with a dataset",
                   server_skeleton.filename_search("aJ_a", matching="startswith",
                                                   dataset="2mass"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: prefix with no dataset refused",
                   server_skeleton.filename_search("aJ_asky_980420n", matching="startswith"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: complete filename with no dataset refused "
                   "(the endpoint matches on a prefix even with no matching mode)",
                   server_skeleton.filename_search("aJ_asky_980420n_s055_0001.fits"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: uniqueid without a dataset refused (endpoint would 500)",
                   server_skeleton.filename_search("aJ_asky_980420n_s055",
                                                   uniqueid="19980420.n.55"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: uniqueid on a non-2MASS dataset refused",
                   server_skeleton.filename_search("AIS_0_sg31-nd-int.fits",
                                                   uniqueid="19980420.n.55", dataset="galex"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: NaN inside header_query refused",
                   server_skeleton.fits_header_search(
                       header_query='[{"value": NaN, "value_operator": "greater than"}]'),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: an overflowing literal inside header_query refused",
                   server_skeleton.fits_header_search(
                       header_query='[{"value": 1e309, "value_operator": "greater than"}]'),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("polygon: NaN vertex refused",
                   server_skeleton.images_in_polygon("[[1,1],[2,2],[NaN,3]]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: empty filename_contains refused, not dropped",
                   server_skeleton.fits_header_search(value="x", value_operator="is",
                                                      filename_contains=""),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: empty header_query refused, not ignored",
                   server_skeleton.fits_header_search(header_query="", value="x",
                                                      value_operator="is"),
                   ToolErrorCode.INVALID_ARGUMENT)
        for bad in ("nan", "inf", "1e309"):
            r.error_is(f"header search: non-finite numeric value {bad!r} refused",
                       server_skeleton.fits_header_search(value=bad, value_operator="greater than"),
                       ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("catalog search: columns=\"\" refused (only omission means default)",
                   server_skeleton.gaia_dr3_cone_search(ra="10d", dec="10d", radius="10 arcsec",
                                                        columns=""),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: keyword_operator without a keyword refused",
                   server_skeleton.fits_header_search(keyword_operator="contains", value="x",
                                                      value_operator="is"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: header_query plus keyword_operator refused",
                   server_skeleton.fits_header_search(
                       header_query='[{"value":"x","value_operator":"is"}]',
                       keyword_operator="contains"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header search: empty keyword refused, not widened to value-only",
                   server_skeleton.fits_header_search(keyword="", value="x", value_operator="is"),
                   ToolErrorCode.INVALID_ARGUMENT)
        for bad in ("nan", "inf", "-inf"):
            r.error_is(f"radius {bad!r} refused before it reaches the wire",
                       server_skeleton.two_mass_cone_search(ra="10d", dec="10d", radius=bad),
                       ToolErrorCode.INVALID_ARGUMENT)
            r.error_is(f"ra {bad!r} refused before it reaches the wire",
                       server_skeleton.file_cone_search(ra=bad, dec="10d", radius="0.01"),
                       ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: empty dataset refused, not dropped",
                   server_skeleton.filename_search("aJ_asky_980420n_s055", dataset="  "),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: over-dotted dataset refused (server would drop a segment)",
                   server_skeleton.filename_search("aJ_asky_980420n_s055",
                                                   dataset="2mass.allsky.extra"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("catalog search: supplied-but-empty columns refused (would become SELECT *)",
                   server_skeleton.two_mass_cone_search(ra="10d", dec="10d", radius="9 arcsec",
                                                        columns=" , "),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("uninterpretable ra becomes invalid_argument, not a traceback",
                   server_skeleton.two_mass_cone_search(ra="over there", dec="10d", radius="9 arcsec"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("uninterpretable radius becomes invalid_argument",
                   server_skeleton.wise_allwise_cone_search(ra="10d", dec="10d", radius="wide"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("uninterpretable dec becomes invalid_argument",
                   server_skeleton.images_containing_point(ra="10d", dec="way over yonder"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("polygon vertex that is not a pair refused",
                   server_skeleton.images_in_polygon("[[1,1],[2],[3,3]]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("polygon vertex with three numbers refused",
                   server_skeleton.images_in_polygon("[[1,1],[2,2,2],[3,3]]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("polygon vertex off the sky refused",
                   server_skeleton.images_in_polygon("[[1,1],[2,2],[3,999]]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("region vertex that is not a pair refused",
                   server_skeleton.galex_gasc_region_query("[[1,1],[2],[3,3]]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("header_query combined with a simple value refused (value would be dropped)",
                   server_skeleton.fits_header_search(
                       header_query='[{"value":"x","value_operator":"is"}]',
                       value="y", value_operator="is"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("filename search: unknown matching mode",
                   server_skeleton.filename_search("aJ_asky_980420n_s055", dataset="2mass",
                                                   matching="fuzzy"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("images containing point: limit above the server's silent clamp refused",
                   server_skeleton.images_containing_point(ra="10d", dec="10d", limit=9000),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("file cone: an empty datasets list is refused, not dropped",
                   server_skeleton.file_cone_search(ra="10d", dec="10d", radius="0.01",
                                                    datasets=" , , "),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("images containing point: an empty channels list is refused",
                   server_skeleton.images_containing_point(ra="10d", dec="10d", channels=","),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("images containing point: dec out of range",
                   server_skeleton.images_containing_point(ra="10d", dec="120d"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("images in polygon: fewer than three vertices",
                   server_skeleton.images_in_polygon("[[1,1],[1,2]]"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("images in polygon: unparseable polygon JSON",
                   server_skeleton.images_in_polygon("83.5,22.0"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("fits header search: no clause at all",
                   server_skeleton.fits_header_search(),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("fits header search: value without an operator",
                   server_skeleton.fits_header_search(value="100"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("fits header search: numeric operator on non-numeric value",
                   server_skeleton.fits_header_search(value="abc", value_operator="greater than"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("fits header search: keyword clause refused as a server schema defect",
                   server_skeleton.fits_header_search(keyword="TELESCOP", value="SDSS",
                                                      value_operator="is"),
                   ToolErrorCode.SERVER_SCHEMA_DEFECT)
        r.error_is("fits header search: keyword-only clause refused the same way",
                   server_skeleton.fits_header_search(keyword="TELESCOP"),
                   ToolErrorCode.SERVER_SCHEMA_DEFECT)
        r.error_is("fits header search: keyword inside header_query refused too",
                   server_skeleton.fits_header_search(
                       header_query='[{"keyword":"EXPTIME","kw_operator":"is"}]'),
                   ToolErrorCode.SERVER_SCHEMA_DEFECT)
        r.error_is("fits header search: both simple and multi-clause forms",
                   server_skeleton.fits_header_search(keyword="EXPTIME", header_query="[]"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("fits header search: unknown comparison operator",
                   server_skeleton.fits_header_search(value="x", value_operator="sort of like"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("image cutout: 2MASS reported as unreachable",
                   server_skeleton.image_cutout("2mass", "allsky", "10d", "10d", 100),
                   ToolErrorCode.ENDPOINT_UNAVAILABLE)
        r.error_is("image cutout: unsupported release named",
                   server_skeleton.image_cutout("galex", "gr9", "10d", "10d", 100),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("image cutout: boxsize above the maximum",
                   server_skeleton.image_cutout("galex", "gr6", "10d", "10d", 1000),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("catalog metadata: the 2mass/twomass spelling mismatch is named, not translated",
                   server_skeleton.catalog_metadata("2mass", "allsky", "psc"),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("catalog metadata: a combination with no table is refused before the 501",
                   server_skeleton.catalog_metadata("gaia", "dr9", "source_catalog"),
                   ToolErrorCode.INVALID_ARGUMENT)
        # A value interpolated into a URL path can change which endpoint is
        # reached rather than what is asked of it, and neither case produces an
        # error anywhere: "a/../../etc/passwd" normalizes to a different route,
        # and everything after "#" is dropped before the request is sent.
        for bad, why in [("a/../../etc/passwd", "path traversal"),
                         ("name#frag", "fragment truncation"),
                         ("who?what", "query truncation")]:
            r.error_is(f"file record: {why} in a filename is refused",
                       server_skeleton.get_file_record("wise", "allsky", bad),
                       ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("2mass lookup: a designation carrying a path separator is refused",
                   server_skeleton.two_mass_lookup("00390556/0003277"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("file record: unsupported dataset",
                   server_skeleton.get_file_record("2mass", "allsky", "x.fits"),
                   ToolErrorCode.VALIDATION_FAILED)
        r.error_is("resolve: empty identifier",
                   server_skeleton.resolve_scidd("   "),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.error_is("resolve: identifier over 2048 octets",
                   server_skeleton.resolve_scidd("scidd:/astro/data/" + "a" * 2100),
                   ToolErrorCode.INVALID_ARGUMENT)
        r.check("no HTTP request was made for any rejected input",
                len(rec.calls) == 0, f"{len(rec.calls)} request(s) escaped: {rec.calls}")

    # Server-side error envelopes.
    with recording(status=501, data={"error": "not_implemented", "detail": "search is not implemented"}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/gaia/dr2/source?ra=0..1")
    r.error_is("resolve: 501 envelope becomes a resolution error", result, ToolErrorCode.RESOLUTION_FAILED)
    r.equal("resolve: reason preserved", result["reason"], "not_implemented")
    r.check("resolve: guidance attached", "capability" in result["message"], result["message"])

    with recording(status=409, data={"error": "ambiguous", "detail": "matches 2 holdings"}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/galex/gr6/x.fits")
    r.equal("resolve: 409 reason preserved", result["reason"], "ambiguous")

    with recording(status=400, data={"error": "some_new_code", "detail": "?"}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/gaia/dr2/source/1")
    r.check("resolve: unrecognized server code is reported as unrecognized",
            "does not know about" in result["message"], result["message"])

    # A route the server does not have: Falcon's own 404 body, no `error` key.
    with recording(status=404, data={"title": "404 Not Found"}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/gaia/dr2/source/4295806720")
    r.error_is("resolve: missing route reported as endpoint_unavailable", result,
               ToolErrorCode.ENDPOINT_UNAVAILABLE)
    r.equal("resolve: names the branch that has it", result["required_server_branch"],
            "scidd-1.0-alignment")

    # ...as opposed to the endpoint's own not_found, which must NOT be
    # mistaken for a missing route.
    with recording(status=404, data={"error": "not_found", "detail": "no holding matches"}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/2mass/allsky/nope.fits")
    r.error_is("resolve: a genuine not_found stays a resolution error", result,
               ToolErrorCode.RESOLUTION_FAILED)

    server_skeleton._REGISTRY_CACHE.clear()
    with recording(status=404, data={"title": "404 Not Found"}):
        result = server_skeleton.list_datasets()
    r.error_is("list_datasets: missing /registry reported as endpoint_unavailable", result,
               ToolErrorCode.ENDPOINT_UNAVAILABLE)
    server_skeleton._REGISTRY_CACHE.clear()

    # A body that is not JSON must be reported as such, not as a missing route
    # and not as the endpoint's own error envelope.
    with recording(status=404, data={"error": ToolErrorCode.NON_JSON_RESPONSE.value,
                                     "text": "<html>404</html>"}):
        result = server_skeleton.resolve_scidd("scidd:/astro/data/gaia/dr2/source/4295806720")
    r.error_is("resolve: a non-JSON body is reported as non_json_response", result,
               ToolErrorCode.NON_JSON_RESPONSE)
    r.check("resolve: the non-JSON body is included verbatim",
            result.get("text") == "<html>404</html>", json.dumps(result)[:200])

    server_skeleton._REGISTRY_CACHE.clear()
    with recording(status=200, data={"error": ToolErrorCode.NON_JSON_RESPONSE.value,
                                     "text": "<html>hello</html>"}):
        result = server_skeleton.list_datasets()
    r.error_is("list_datasets: a non-JSON body is reported as non_json_response", result,
               ToolErrorCode.NON_JSON_RESPONSE)
    server_skeleton._REGISTRY_CACHE.clear()

    # A transport failure must surface as a named error, never as a traceback
    # and never as an empty result.
    def explode(method: str, path: str, **kwargs: Any) -> ToolResult:
        raise server_skeleton.TransportError("http://example/x", ConnectionError("refused"))

    original = server_skeleton._http
    server_skeleton._http = explode
    try:
        result = server_skeleton.two_mass_lookup("00390556+0003277")
    finally:
        server_skeleton._http = original
    r.error_is("transport failure becomes request_failed", result, ToolErrorCode.REQUEST_FAILED)

    # An HTML error page from a proxy must not be handed back inside a
    # normal-looking success envelope, for any tool.
    with recording(status=200, data={"error": ToolErrorCode.NON_JSON_RESPONSE.value,
                                     "text": "<html>gateway</html>"}):
        result = server_skeleton.two_mass_cone_search(ra="10d", dec="10d", radius="9 arcsec")
    r.error_is("catalog search: non-JSON body reported, not wrapped as data", result,
               ToolErrorCode.NON_JSON_RESPONSE)
    with recording(status=200, data={"error": ToolErrorCode.NON_JSON_RESPONSE.value,
                                     "text": "<html>gateway</html>"}):
        result = server_skeleton.images_in_polygon("[[1,1],[2,2],[3,3]]")
    r.error_is("polygon search: non-JSON body reported, not wrapped as data", result,
               ToolErrorCode.NON_JSON_RESPONSE)


# ---------------------------------------------------------------------------
# Wire: the real HTTP layer, against a stub server on localhost
#
# Every other offline check replaces server_skeleton._http, so nothing
# exercises the layer itself: URL construction, query encoding, the POST
# content type, and JSON decoding. Two bugs in this branch lived exactly
# there (list parameters emitted as repeated keys, a region that has to be a
# JSON string), so it gets its own suite. No network: the stub binds to
# 127.0.0.1 and the tools are pointed at it.
# ---------------------------------------------------------------------------

def wire(r: Results) -> None:
    import http.server
    import threading
    import urllib.parse

    received: List[Dict[str, Any]] = []

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, *args: Any) -> None:
            pass

        def _send(self, code: int, payload: Any) -> None:
            body = json.dumps(payload).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            received.append({"method": "GET", "path": parsed.path,
                             "query": urllib.parse.parse_qs(parsed.query)})
            if parsed.path == "/registry":
                self._send(200, FAKE_REGISTRY)
            elif parsed.path == "/missing-route":
                self._send(404, {"title": "404 Not Found"})
            else:
                self._send(200, [{"ok": True}])

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", 0))
            received.append({"method": "POST",
                             "path": urllib.parse.urlparse(self.path).path,
                             "content_type": self.headers.get("Content-Type"),
                             "body": json.loads(self.rfile.read(length))})
            self._send(200, [{"ok": True}])

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    original_base, original_cache = server_skeleton.TRILLIAN_BASE_URL, dict(
        server_skeleton._REGISTRY_CACHE)
    server_skeleton.TRILLIAN_BASE_URL = base
    server_skeleton._REGISTRY_CACHE.clear()
    try:
        server_skeleton.two_mass_cone_search(ra="288.477966", dec="-23.343443",
                                             radius="9 arcsec")
        r.equal("wire: columns arrive as ONE comma-separated parameter, not repeated keys",
                received[-1]["query"]["columns"],
                [server_skeleton.DEFAULT_TWOMASS_COLUMNS])

        server_skeleton.file_cone_search(ra="99d", dec="86d", radius='350"',
                                         datasets="galex.gr6,wise.allwise")
        r.equal("wire: datasets arrive as one parameter (repeated keys break the endpoint)",
                received[-1]["query"]["datasets"], ["galex.gr6,wise.allwise"])

        server_skeleton.filename_search("aJ_asky_980420n_s055_0001.fits",
                                        dataset="2mass.allsky", limit=5)
        r.equal("wire: the dotted dataset survives URL encoding",
                received[-1]["query"]["dataset"], ["2mass.allsky"])
        r.check("wire: no release parameter is sent",
                "release" not in received[-1]["query"], received[-1]["query"])

        server_skeleton.images_in_polygon("[[83.5,22.0],[83.7,22.0],[83.7,22.2]]", limit=25)
        r.equal("wire: a POST body is sent as application/json",
                received[-1]["content_type"], "application/json")
        r.equal("wire: the polygon arrives as JSON, not a string",
                received[-1]["body"]["polygon"], [[83.5, 22.0], [83.7, 22.0], [83.7, 22.2]])

        server_skeleton.galex_gasc_region_query("[[10,10],[10,11],[11,11]]")
        r.equal("wire: the GALEX region arrives as a JSON string the endpoint can json.loads",
                json.loads(received[-1]["query"]["region"][0]),
                [[10, 10], [10, 11], [11, 11]])

        result = server_skeleton.list_datasets()
        r.equal("wire: a real JSON response decodes", result.get("status"), 200)
    finally:
        server.shutdown()
        server_skeleton.TRILLIAN_BASE_URL = original_base
        server_skeleton._REGISTRY_CACHE.clear()
        server_skeleton._REGISTRY_CACHE.update(original_cache)


# ---------------------------------------------------------------------------
# Consistency: the three places a tool has to be listed must agree
#
# A tool exists in three places — the @tool-decorated implementation, the
# @mcp.tool() wrapper in server.py, and the entry in tools.json — and keeping
# them in step by hand has already gone wrong. This is the gate that decides
# it mechanically, so adding a tool and forgetting one of the three fails here
# rather than in a client.
# ---------------------------------------------------------------------------

def consistency(r: Results) -> None:
    import asyncio
    import inspect

    import server  # imports mcp; it is a declared dependency, so a failure here is real

    implementations = {
        name for name, obj in vars(server_skeleton).items()
        if inspect.isfunction(obj) and hasattr(obj, "__wrapped__")
        and not name.startswith("_")
    }
    registered = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    documented = {entry["name"] for entry in
                  json.loads(pathlib.Path("tools.json").read_text())["tools"]}

    r.equal("every @tool implementation is registered with the MCP server",
            sorted(implementations - registered), [])
    r.equal("every registered MCP tool has an implementation",
            sorted(registered - implementations), [])
    r.equal("every registered MCP tool is described in tools.json",
            sorted(registered - documented), [])
    r.equal("tools.json describes no tool the server does not register",
            sorted(documented - registered), [])

    schemas = {entry["name"]: entry["input_schema"]
               for entry in json.loads(pathlib.Path("tools.json").read_text())["tools"]}
    for tool in asyncio.run(server.mcp.list_tools()):
        if tool.name not in schemas:
            continue  # already reported by the set comparison above
        declared = set(schemas[tool.name]["properties"])
        actual = set(tool.inputSchema.get("properties", {}))
        r.equal(f"tools.json arguments match the tool signature: {tool.name}",
                sorted(declared ^ actual), [])
        r.equal(f"tools.json required arguments match the tool signature: {tool.name}",
                sorted(schemas[tool.name].get("required", [])),
                sorted(tool.inputSchema.get("required", [])))

    # FastMCP derives its schema from the Python signature, so a `str | None`
    # argument is advertised there as any string even where tools.json narrows
    # it to an enum. Rather than compare the two schemas — which differ
    # legitimately in descriptions and defaults — check the invariant that
    # actually matters: an off-enum value must be refused by the implementation.
    # Every tool that takes `columns` applies a default set when none is given,
    # and that default has to be legal in that endpoint's own schema. It was
    # not, once: the shared WISE default named "designation", which the
    # designation-lookup schema's 297-column enum does not contain, so every
    # default wise_allwise_lookup failed validation. A per-tool baseline is
    # required here so a new tool with a `columns` argument cannot be added
    # without one.
    columns_baselines = {
        "two_mass_cone_search": dict(ra="10d", dec="10d", radius="9 arcsec"),
        "two_mass_lookup": dict(designation="00390556+0003277"),
        "gaia_dr3_cone_search": dict(ra="10d", dec="10d", radius="9 arcsec"),
        "gaia_dr3_lookup": dict(source_id="4038848092638268032"),
        "gaia_dr4_cone_search": dict(ra="10d", dec="10d", radius="9 arcsec"),
        "gaia_dr4_lookup": dict(source_id="4038848092638268032"),
        "wise_allwise_cone_search": dict(ra="10d", dec="10d", radius="9 arcsec"),
        "wise_allwise_lookup": dict(designation="J234939.38-430146.9"),
        "galex_gasc_lookup": dict(ggoid="2554106137793265665"),
        "galex_gasc_region_query": dict(region="[[10,10],[10,11],[11,11]]"),
    }
    # Retired tools keep their signature but never build a request.
    takes_columns = {
        name for name in implementations - set(server_skeleton.RETIRED_TOOL_REPLACEMENTS)
        if "columns" in inspect.signature(getattr(server_skeleton, name).__wrapped__).parameters
    }
    r.equal("every tool taking `columns` has a default-columns baseline",
            sorted(takes_columns - set(columns_baselines)), [])
    r.equal("no default-columns baseline outlives its tool",
            sorted(set(columns_baselines) - takes_columns), [])
    for name, baseline in columns_baselines.items():
        if name not in takes_columns:
            continue
        with recording() as rec:
            result = getattr(server_skeleton, name)(**baseline)
        r.check(f"{name}: its default column set is legal for its own endpoint",
                "error" not in result and len(rec.calls) == 1,
                json.dumps(result)[:200])

    #
    # Each probe is a baseline call plus the field to vary. The probe value is
    # asserted to be OUTSIDE the declared enum, so widening tools.json without
    # widening the implementation fails here instead of passing quietly; every
    # declared value is then checked to be accepted, so narrowing the
    # implementation without narrowing tools.json fails too.
    enum_probes = {
        ("filename_search", "matching"):
            dict(filename="aJ_asky_980420n_s055_0001.fits", dataset="2mass.allsky"),
        ("galex_gasc_region_query", "catalog"):
            dict(region="[[1,1],[1,2],[2,2]]"),
        ("gaia_dr4_cone_search", "epoch"):
            dict(ra="10d", dec="10d", radius="9 arcsec"),
        ("fits_header_search", "value_operator"): dict(value="1"),
        ("fits_header_search", "keyword_operator"):
            dict(keyword="TELESCOP", value="x", value_operator="is"),
    }
    off_enum_value = "definitely not a legal value"

    declared_enum_fields = {
        (name, field)
        for name, schema in schemas.items()
        for field, spec in schema.get("properties", {}).items()
        if "enum" in spec
    }
    # Both directions: an enum added to tools.json without a probe fails, and a
    # probe left behind after its enum is removed fails too.
    # Structural, not per-site: the escaping went in as a class fix but two of
    # the four /dm/ sites kept interpolating raw, which no behavioural test
    # could see (the column enums are alphanumeric, so nothing changes on the
    # wire). Reading the source is the only way to catch an invariant applied
    # unevenly.
    source = pathlib.Path("server_skeleton.py").read_text()
    unwrapped = [line.strip() for line in source.splitlines()
                 if "/dm/{" in line and "_path_segment" not in line]
    r.equal("every /dm/ path segment goes through _path_segment", unwrapped, [])
    raw_interpolations = [
        line.strip() for line in source.splitlines()
        if line.strip().startswith(("path = f\"", "path = f'"))
        and "{filename}" in line and "_path_segment" not in line
    ]
    r.equal("no filename is interpolated into a path unescaped", raw_interpolations, [])

    r.equal("every tools.json enum has an enforcement probe",
            sorted(declared_enum_fields - set(enum_probes)), [])
    r.equal("no enforcement probe outlives its tools.json enum",
            sorted(set(enum_probes) - declared_enum_fields), [])

    for name, schema in schemas.items():
        for field, spec in schema.get("properties", {}).items():
            if "enum" not in spec:
                continue
            baseline = enum_probes.get((name, field))
            r.check(f"tools.json enum on {name}.{field} has an enforcement probe",
                    baseline is not None,
                    "add one to enum_probes so the enum cannot become decorative")
            if baseline is None:
                continue
            r.check(f"{name}.{field}: the probe value is outside the declared enum",
                    off_enum_value not in spec["enum"], spec["enum"])
            with recording() as rec:
                result = getattr(server_skeleton, name)(**baseline, **{field: off_enum_value})
            r.check(f"{name}: an off-enum `{field}` is refused, not passed through",
                    "error" in result and not rec.calls,
                    f"{json.dumps(result)[:200]} / {len(rec.calls)} request(s)")
            for allowed in spec["enum"]:
                with recording() as rec:
                    result = getattr(server_skeleton, name)(**baseline, **{field: allowed})
                # keyword_operator is a special case: keyword clauses are
                # refused wholesale by the server's schema defect, so no
                # value of it can reach a request. Assert the reason, so the
                # exemption cannot silently spread.
                if (name, field) == ("fits_header_search", "keyword_operator"):
                    r.equal(f"{name}.{field}={allowed!r} is refused only for the "
                            "keyword-clause defect",
                            result.get("error"), ToolErrorCode.SERVER_SCHEMA_DEFECT.value)
                else:
                    r.check(f"{name}: declared `{field}` value {allowed!r} is accepted",
                            "error" not in result,
                            json.dumps(result)[:200])


# ---------------------------------------------------------------------------
# Live
# ---------------------------------------------------------------------------

def server_reachable() -> Optional[str]:
    """Return None if the configured server answers, else why it was skipped."""
    url = f"{server_skeleton.TRILLIAN_BASE_URL}/registry"
    try:
        requests.get(url, timeout=5)
        return None
    except requests.RequestException as exc:
        return f"{server_skeleton.TRILLIAN_BASE_URL} did not answer ({type(exc).__name__})"


def live(r: Results) -> None:
    """
    Gentle live checks. Small radii and explicit small limits only: the server
    runs a single worker over production catalogs.
    """
    def show(name: str, result: Dict[str, Any]) -> Dict[str, Any]:
        print(f"=== {name} ===")
        print(json.dumps(result, indent=2)[:1500])
        return result

    result = show("2MASS cone search", server_skeleton.two_mass_cone_search(
        ra="288.477966", dec="-23.343443", radius="9 arcsec", columns="ra,dec,designation"))
    r.check("live 2mass cone", result.get("status") == 200 and isinstance(result.get("data"), list),
            json.dumps(result)[:300])

    result = show("2MASS lookup", server_skeleton.two_mass_lookup("00390556+0003277", columns="ra,dec"))
    r.check("live 2mass lookup", result.get("status") == 200 and isinstance(result.get("data"), dict),
            json.dumps(result)[:300])

    result = show("Gaia DR3 cone search", server_skeleton.gaia_dr3_cone_search(
        ra="12h34m22s", dec="-34.56d", radius="70 arcsec", columns="source_id,ra,dec"))
    r.check("live gaia dr3 cone", result.get("status") == 200, json.dumps(result)[:300])

    result = show("Gaia DR3 lookup",
                  server_skeleton.gaia_dr3_lookup("4038848092638268032", columns="ra,dec"))
    r.check("live gaia dr3 lookup", result.get("status") == 200, json.dumps(result)[:300])

    # Tier 1: succeeds on a branch server, endpoint_unavailable on production.
    # Both are correct answers, so both pass; anything else is a failure.
    result = show("list_datasets", server_skeleton.list_datasets())
    r.check("live list_datasets (or a clean endpoint_unavailable)",
            result.get("status") == 200
            or result.get("error") == ToolErrorCode.ENDPOINT_UNAVAILABLE.value,
            json.dumps(result)[:300])


def main(argv: List[str]) -> int:
    offline_only = "--offline" in argv

    r = Results()
    offline_valid(r)
    offline_invalid(r)
    wire(r)
    consistency(r)
    print(f"Offline checks: {r.passed} passed, {len(r.failures)} failed")
    for failure in r.failures:
        print(f"  FAIL {failure}")

    if offline_only:
        skip_reason = "--offline requested"
    else:
        skip_reason = server_reachable()

    if skip_reason:
        print(f"Live checks skipped: {skip_reason}")
    else:
        before = len(r.failures)
        live(r)
        print(f"Live checks: {len(r.failures) - before} failed")
        for failure in r.failures[before:]:
            print(f"  FAIL {failure}")

    if r.failures:
        print(f"\n{len(r.failures)} failure(s).")
        return 1
    print("\nAll checks passed.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
