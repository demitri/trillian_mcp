#!/usr/bin/env python
"""Skeleton MCP service for Trillian tool calls."""

from __future__ import annotations

import difflib
import functools
import math
import re
from decimal import Decimal, InvalidOperation
from urllib.parse import quote
import json
import os
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import requests
from astropy.coordinates import Angle
import astropy.units as u
from jsonschema import validate
from jsonschema.exceptions import ValidationError


SCHEMA_ROOT = Path(
    os.environ.get("TRILLIAN_SCHEMA_ROOT", Path(__file__).resolve().parent / "schemas")
)

TRILLIAN_BASE_URL = os.environ.get("TRILLIAN_BASE_URL", "https://api.trillianverse.org").rstrip("/")
TRILLIAN_TIMEOUT_S = float(os.environ.get("TRILLIAN_TIMEOUT_S", "20"))

# Catalog cone searches (2MASS, Gaia) accept a radius up to this many arcsec.
# This mirrors the "maximum" the Trillian request schemas enforce; checking it
# here lets us hand the model an actionable message ("radius too large") instead
# of a raw JSON-schema validation error.
CATALOG_CONE_MAX_RADIUS_ARCSEC = 3600.0

# Default columns returned when a cone search does not name any. Without this
# the API runs SELECT *, which (on the deployed server) returns the full
# underlying-table column set; its response schema models only a curated subset
# with additionalProperties:false, so SELECT * currently 500s on response
# validation. Requesting an explicit, useful column set both avoids that and
# returns something an LLM can actually work with instead of ~90 columns/row.
# Callers can always request a different/larger set via the `columns` argument.
DEFAULT_TWOMASS_COLUMNS = "ra,dec,designation,j_m,h_m,k_m,ph_qual"
DEFAULT_GAIA_COLUMNS = "source_id,ra,dec,parallax,pmra,pmdec,phot_g_mean_mag"

# `limit` on the filename-search endpoint bounds the RESPONSE, not the
# server's work: the endpoint deliberately does not put a LIMIT in the SQL
# ("adding a LIMIT BY clause is significantly slowing down the query"), runs
# fetchall(), and slices afterwards. So a limit protects the caller's context
# window and nothing else — broad prefix searches have OOM-killed the single
# worker and a small limit does not prevent that. The applied value is reported
# back so the truncation is never silent, and non-selective searches are
# refused outright (see _filename_search_selectivity_error).
DEFAULT_FILENAME_SEARCH_LIMIT = 1000

# No client-side rule reliably bounds this endpoint's result set: it has no SQL
# LIMIT, loads every matching row, and slices afterwards. Two rounds of trying
# to find a safe admission rule produced only weaker and weaker approximations
# — an index bounds how fast rows are found, not how many are loaded, and a
# dataset restriction still leaves millions of rows (`contains(".fit",
# dataset="wise")`). So the unbounded matching modes are not offered at all
# until the server can limit its own query.
#
# `contains` and `endswith` cannot be anchored: every row must be examined and
# every match materialized. They are refused outright.
#
# Every other search is a prefix search — the endpoint defaults `matching` to
# "startswith", so omitting it is not an exact match — and a prefix is bounded
# only by how much of the name it pins down. This length rule is a HEURISTIC
# and cannot be made sound: a long shared family prefix still matches a whole
# survey. It is set past the common family prefixes and no further. Treat this
# endpoint as a standing availability risk until it limits its own query.
UNBOUNDED_MATCHING_MODES = frozenset({"contains", "endswith"})
MIN_PREFIX_LENGTH = 16

# The endpoint interpolates the filename straight into a SQL LIKE pattern
# without escaping it, so `%` is a match-anything wildcard and `_` matches any
# single character. A prefix of sixteen `%` is sixteen characters long and
# matches the entire archive, so the length rule has to count what the pattern
# actually pins down. `_` occurs in real filenames constantly and is only
# counted out of the length; `%` has no legitimate use here and is refused.
LIKE_WILDCARDS = "%_"

# The endpoint strips a transport-compression extension before matching, so
# "aJ_asky_980420n.gz" is really a 15-character prefix.
COMPRESSION_EXTENSIONS = (".zip", ".bz2", ".gz")


class ToolErrorCode(str, Enum):
    """
    The closed set of error codes this service returns to the model.

    Every tool either returns ``{"status": …, "data": …}`` or an object whose
    ``error`` key is one of these values. They are the vocabulary the model is
    expected to act on, so they live in one enumerated place rather than being
    spelled out at each call site.
    """

    #: the request failed this service's copy of the server's request schema
    VALIDATION_FAILED = "validation_failed"
    #: an argument's value is unusable in a way no schema expresses
    INVALID_ARGUMENT = "invalid_argument"
    #: a coordinate was given without units and could mean two different places
    AMBIGUOUS_UNITS = "ambiguous_units"
    #: the requested cone radius exceeds the catalog maximum
    RADIUS_TOO_LARGE = "radius_too_large"
    #: one or more requested columns are not in the catalog
    UNKNOWN_COLUMN = "unknown_column"
    #: this server build does not provide the endpoint the tool needs
    ENDPOINT_UNAVAILABLE = "endpoint_unavailable"
    #: the HTTP request never produced a response (DNS, TLS, timeout, …)
    REQUEST_FAILED = "request_failed"
    #: the server answered with something that is not JSON
    NON_JSON_RESPONSE = "non_json_response"
    #: a SciDD 1.0 §7.5 resolution error returned by GET /resolve
    RESOLUTION_FAILED = "resolution_failed"
    #: the server's own request schema rejects a request the endpoint documents
    #: as legal — the caller did nothing wrong and cannot fix it by retrying
    SERVER_SCHEMA_DEFECT = "server_schema_defect"
    #: the tool's catalog is no longer served; `replacement` names the tool to use
    CATALOG_RETIRED = "catalog_retired"
    #: a route that always sets X-Trillian-More-Results answered without a
    #: usable value, so whether the result was truncated is unknown
    MORE_RESULTS_UNKNOWN = "more_results_unknown"


class ConstraintSource(str, Enum):
    """
    Why a request was refused — which is not the same question as what was
    wrong with it, and the difference changes what the caller should do.

    Refusals kept being written as though every bound came from the server,
    which misinforms the caller and, when the server has no such rule, is
    simply false. Every refusal that cites a limit names its source.
    """

    #: the server rejects this outright (its schema, or an error it would raise)
    SERVER = "server_constraint"
    #: the value cannot be represented or transmitted as written
    REPRESENTATION = "representation_limit"
    #: this service's own bound — the server might accept it, we do not send it
    CLIENT_POLICY = "client_policy"


class AngleParseError(ValueError):
    """
    An angle argument could not be interpreted at all.

    Astropy raises ValueError/UnitsError for input like ra="over there" or
    radius="wide". Left alone that escapes as an MCP-level traceback, telling
    the model nothing it can act on; this names the field and the value and is
    turned into an invalid_argument result by the `tool` decorator. The
    original exception is kept as `cause` — nothing is discarded.
    """

    def __init__(self, field: str, value: str, cause: Exception) -> None:
        super().__init__(f"could not interpret {field}={value!r}: {cause}")
        self.field = field
        self.value = value
        self.cause = cause


#: Error codes that refuse the caller's input. Every one of these MUST carry a
#: `constraint` naming why (see ConstraintSource); the offline tests enforce
#: it. The remaining codes describe an outcome rather than a refusal —
#: request_failed, endpoint_unavailable, non_json_response, resolution_failed,
#: server_schema_defect, catalog_retired — and carry no constraint.
INPUT_REFUSAL_CODES = frozenset({
    ToolErrorCode.VALIDATION_FAILED,
    ToolErrorCode.INVALID_ARGUMENT,
    ToolErrorCode.AMBIGUOUS_UNITS,
    ToolErrorCode.RADIUS_TOO_LARGE,
    ToolErrorCode.UNKNOWN_COLUMN,
})


def refusal(code: ToolErrorCode, source: ConstraintSource, **fields: Any) -> Dict[str, Any]:
    """
    Build a refusal of the caller's input.

    Prefer this over a dict literal in new code: it makes naming the
    constraint's source part of constructing a refusal rather than something
    to remember, and a bound this service imposes must never read as something
    the server would reject.

    It is NOT yet the only way refusals are built — most predate it and still
    use dict literals with the field spelled out. What actually enforces the
    invariant today is the offline suite, which checks the field on every
    refusal it asserts. Converting the remaining sites is worth doing and is
    listed as follow-up work, not quietly assumed done.
    """
    return {"error": code.value, "constraint": source.value, **fields}


class AmbiguousUnitError(ValueError):
    def __init__(self, field: str, value: str, question: str) -> None:
        super().__init__(question)
        self.field = field
        self.value = value
        self.question = question


@dataclass(frozen=True)
class ToolResult:
    status: int
    data: Any
    #: raw X-Trillian-More-Results response header; None when it was absent
    more_results: Optional[str] = None


class UnsafePathValue(ValueError):
    """A value bound for a URL path segment carries structural URL characters."""

    def __init__(self, field: str, value: str, character: str) -> None:
        super().__init__(field)
        self.field = field
        self.value = value
        self.character = character


# Characters that change which endpoint a request reaches rather than what it
# asks for. A "/" makes new path segments — "a/../../etc/passwd" normalizes
# client-side to a different route entirely, with no error anywhere — and "#"
# or "?" truncate the path, so the server sees a shorter one than was built.
# None can occur in a filename, designation or column name.
PATH_STRUCTURAL_CHARACTERS = "/#?"


def _path_segment(field: str, value: str, safe: str = "") -> str:
    """
    Percent-encode a value going into a URL path.

    Every other free string this service puts in a path is pinned by an
    anchored pattern or a closed set first; these are not, and interpolating
    them raw silently misroutes the request instead of failing. Structural
    characters are refused outright — they cannot be part of a legitimate
    value, so their presence is a mistake worth naming — and everything else
    is escaped.
    """
    for character in PATH_STRUCTURAL_CHARACTERS:
        if character in value:
            raise UnsafePathValue(field, value, character)
    # "+" is left literal: it is ordinary in a URL path (the space convention
    # is a query-string rule) and 2MASS designations are full of it.
    return quote(value, safe=safe + "+")


def _load_schema(relative_path: str) -> Dict[str, Any]:
    schema_path = SCHEMA_ROOT / relative_path
    with schema_path.open("r", encoding="utf-8") as handle:
        return json.load(handle)


def _is_number_string(value: str) -> bool:
    try:
        float(value)
        return True
    except ValueError:
        return False


def _normalize_angle_string(value: str) -> str:
    value = value.strip()
    return value.replace("°", "deg")


def _format_unit_value(value: float) -> str:
    text = f"{value:.6f}"
    text = text.rstrip("0").rstrip(".")
    return text or "0"


def _parse_columns(columns: Optional[str]) -> Optional[list[str]]:
    """
    Split a comma-separated column list, or None if none was given (the caller
    then applies its default set).

    A value that is present but names no column ("," or " , ") raises: falling
    through to None would drop the projection entirely, which is the SELECT *
    path the strict response schemas reject with a 500.
    """
    if columns is None:
        return None
    items = [item.strip() for item in columns.split(",") if item.strip()]
    if not items:
        # "" and " , " alike: the caller's default set is applied only when the
        # argument is absent, so an empty one would drop the projection and
        # re-enter the SELECT * path.
        raise EmptyListArgument(
            "columns", columns,
            "Omit `columns` entirely to get this catalog's default set. An empty list "
            "drops the projection, and the API then runs SELECT *, which its strict "
            "response schemas reject with a 500.")
    return items


def _columns_param(columns: Optional[list[str]]) -> Optional[str]:
    if not columns:
        return None
    return ",".join(columns)

def _angle(field: str, raw: str, **kwargs: Any) -> Angle:
    """Construct an Angle, converting a parse failure into AngleParseError."""
    try:
        return Angle(raw, **kwargs)
    except Exception as exc:
        # Astropy raises several exception types (ValueError, UnitsError,
        # IllegalMinuteError, ...) for unparseable input and does not share a
        # single base class for them. The failure is re-raised as a named
        # error carrying the original, never swallowed.
        raise AngleParseError(field, raw, exc) from exc


# Unit detection reads whole alphabetic runs, not substrings. Testing with
# `"h" in text` matched the h in "south" and the d in "dunno", so a value that
# names no unit at all was read as carrying one — the opposite of this
# service's promise not to guess. A run of letters is a unit only if it *is* a
# unit word.
_LETTER_RUN = re.compile(r"[a-z]+")
HOUR_TOKENS = frozenset({"h", "hour", "hours", "hr", "hrs"})
DEGREE_TOKENS = frozenset({"d", "deg", "degs", "degree", "degrees"})


def _unit_tokens(text: str) -> set:
    return set(_LETTER_RUN.findall(text.lower()))


def _finite(field: str, raw: Any, value: float) -> float:
    """
    Reject a non-finite angle.

    float("nan") and float("inf") parse, and Astropy carries them through. A
    NaN then passes every JSON-schema bound (all comparisons with NaN are
    false) and reaches the server as `radius=nan`. Refuse it here.
    """
    if not math.isfinite(value):
        raise AngleParseError(field, str(raw), ValueError(f"{value} is not a finite angle"))
    return value


def _parse_ra(value: str | float | int) -> float:
    if isinstance(value, (int, float)):
        return _finite("ra", value, float(value))

    raw = _normalize_angle_string(str(value))
    tokens = _unit_tokens(raw)

    in_hours = bool(tokens & HOUR_TOKENS)
    has_unit = in_hours or bool(tokens & DEGREE_TOKENS)
    is_sexagesimal = ":" in raw

    if is_sexagesimal and not has_unit:
        raise AmbiguousUnitError("ra", raw, "Is RA in hours or degrees?")

    if in_hours:
        return _finite("ra", raw, float(_angle("ra", raw, unit=u.hourangle).degree))

    return _finite("ra", raw, float(_angle("ra", raw, unit=u.deg).degree))


def _parse_dec(value: str | float | int) -> float:
    if isinstance(value, (int, float)):
        return _finite("dec", value, float(value))

    raw = _normalize_angle_string(str(value))

    if _unit_tokens(raw) & HOUR_TOKENS:
        raise AmbiguousUnitError("dec", raw, "Declination must be in degrees, not hours.")

    # Declination is always degrees, whether or not the caller said so.
    return _finite("dec", raw, float(_angle("dec", raw, unit=u.deg).degree))


def _radius_to_arcsec(value: str | float | int, default_unit: u.Unit) -> float:
    if isinstance(value, (int, float)):
        return _finite("radius", value, float(_angle("radius", value, unit=default_unit).arcsec))

    raw = _normalize_angle_string(str(value))
    if _is_number_string(raw):
        return _finite("radius", raw, float(_angle("radius", float(raw), unit=default_unit).arcsec))

    return _finite("radius", raw, float(_angle("radius", raw).arcsec))


def _radius_for_file_cone_search(value: str | float | int, default_unit: u.Unit) -> float | str:
    if isinstance(value, (int, float)):
        return _finite("radius", value, float(_angle("radius", value, unit=default_unit).degree))

    raw = _normalize_angle_string(str(value))
    tokens = _unit_tokens(raw)

    if "arcmin" in tokens or "arcmins" in tokens or "'" in raw:
        arcmin = _finite("radius", raw, float(_angle("radius", raw).arcmin))
        return f"{_format_unit_value(arcmin)}'"

    if "arcsec" in tokens or "arcsecs" in tokens or '"' in raw:
        arcsec = _finite("radius", raw, float(_angle("radius", raw).arcsec))
        return f"{_format_unit_value(arcsec)}\""

    if _is_number_string(raw):
        return _finite("radius", raw, float(_angle("radius", float(raw), unit=default_unit).degree))

    return _finite("radius", raw, float(_angle("radius", raw).degree))


def _validate(schema_relative_path: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        validate(instance=data, schema=_load_schema(schema_relative_path))
    except ValidationError as exc:
        # The schema is a copy of the server's, so this is the server's rule.
        return refusal(
            ToolErrorCode.VALIDATION_FAILED, ConstraintSource.SERVER,
            message=exc.message, path=list(exc.path))
    return None


def _radius_too_large_error(radius_arcsec: float) -> Optional[Dict[str, Any]]:
    '''Return a structured error if the requested cone radius exceeds the catalog maximum, else None.'''
    if radius_arcsec > CATALOG_CONE_MAX_RADIUS_ARCSEC:
        return {
            "error": ToolErrorCode.RADIUS_TOO_LARGE.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "radius",
            "value_arcsec": radius_arcsec,
            "maximum_arcsec": CATALOG_CONE_MAX_RADIUS_ARCSEC,
            "question": (
                f"The requested radius ({radius_arcsec:g} arcsec) exceeds the maximum "
                f"of {CATALOG_CONE_MAX_RADIUS_ARCSEC:g} arcsec ({CATALOG_CONE_MAX_RADIUS_ARCSEC/3600:g} deg). "
                "Ask the user for a smaller search radius."
            ),
        }
    return None


class TransportError(Exception):
    """The HTTP request never produced a response (DNS, TLS, timeout, refused)."""

    def __init__(self, url: str, cause: Exception) -> None:
        super().__init__(f"{type(cause).__name__}: {cause}")
        self.url = url
        self.cause = cause


MORE_RESULTS_HEADER = "X-Trillian-More-Results"


def _http(method: str, path: str, **kwargs: Any) -> ToolResult:
    url = f"{TRILLIAN_BASE_URL}{path}"
    try:
        resp = requests.request(method, url, timeout=TRILLIAN_TIMEOUT_S, **kwargs)
    except requests.RequestException as exc:
        # Never swallowed: the caller turns this into a request_failed error
        # naming the URL and the underlying exception.
        raise TransportError(url, exc) from exc
    try:
        payload = resp.json()
    except ValueError:
        payload = {"error": ToolErrorCode.NON_JSON_RESPONSE.value, "text": resp.text[:4000]}
    return ToolResult(status=resp.status_code, data=payload,
                      more_results=resp.headers.get(MORE_RESULTS_HEADER))


def _is_non_json(payload: Any) -> bool:
    """True for the marker _http substitutes when a response body is not JSON."""
    return (isinstance(payload, dict)
            and payload.get("error") == ToolErrorCode.NON_JSON_RESPONSE.value
            and "text" in payload)


def _non_json_error(result: ToolResult, path: str) -> Dict[str, Any]:
    return {
        "error": ToolErrorCode.NON_JSON_RESPONSE.value,
        "endpoint": path,
        "http_status": result.status,
        "text": result.data.get("text"),
        "message": (
            f"{path} answered HTTP {result.status} with a body that is not JSON. "
            "Something other than the Trillian API may be answering at "
            f"{TRILLIAN_BASE_URL} (a proxy or error page). The body is included "
            "verbatim; it is not an empty result."
        ),
    }


def _envelope(result: ToolResult, path: str, **extra: Any) -> Dict[str, Any]:
    """
    The standard tool result for a request that reached the server.

    Every tool returns through here so that a missing route and a body that is
    not JSON are reported as such for all of them, rather than being wrapped in
    a normal-looking {"status", "data"} envelope that hides an HTML error page
    inside `data`.
    """
    unavailable = _endpoint_unavailable(result, path)
    if unavailable:
        return unavailable
    if _is_non_json(result.data):
        return _non_json_error(result, path)
    return {"status": result.status, "data": result.data, **extra}


def _with_more_results(result: ToolResult, path: str, payload: Dict[str, Any],
                       what: str) -> Dict[str, Any]:
    """
    Report truncation from X-Trillian-More-Results, which the route always sets
    on success. A missing or unrecognised value is an error, never "false".
    """
    if not 200 <= result.status < 300:
        return payload
    header = None if result.more_results is None else result.more_results.strip().lower()
    if header not in ("true", "false"):
        return {
            "error": ToolErrorCode.MORE_RESULTS_UNKNOWN.value,
            "endpoint": path,
            "http_status": result.status,
            "header_value": result.more_results,
            "message": (
                f"{path} answered HTTP {result.status} without a usable "
                f"{MORE_RESULTS_HEADER} header (got {result.more_results!r}), so it is "
                f"unknown whether the {what} were truncated. Do not treat the result as "
                "complete."
            ),
        }
    more = header == "true"
    payload["more_results_available"] = more
    if more:
        payload["truncated"] = True
        payload["note"] = (
            f"The server reports more {what} than were returned. Narrow the search "
            "or raise `limit` (large limits are slow and memory-hungry on the server)."
        )
    return payload


def _request(path: str, params: Dict[str, Any]) -> ToolResult:
    return _http("GET", path, params=params)


def _request_post(path: str, body: Dict[str, Any]) -> ToolResult:
    # The API's RequireJSON middleware rejects any POST that is not
    # application/json; `json=` sets that header.
    return _http("POST", path, json=body)


def _transport_error(exc: TransportError) -> Dict[str, Any]:
    return {
        "error": ToolErrorCode.REQUEST_FAILED.value,
        "url": exc.url,
        "base_url": TRILLIAN_BASE_URL,
        "message": (
            f"No response from the Trillian API at {TRILLIAN_BASE_URL}: {exc}. "
            "The server may be down or unreachable from here; check "
            "TRILLIAN_BASE_URL. This is a transport failure, not an empty result."
        ),
    }


def tool(func):
    """
    Mark a function as a tool entry point.

    Converts several named exceptions into structured results — a
    :class:`TransportError` (a dead or unreachable server, which should read as
    a named failure rather than an MCP-level traceback), an
    :class:`AngleParseError` (an uninterpretable coordinate or radius), an
    :class:`UnsafePathValue` (a value that would misroute the request) and an
    :class:`EmptyListArgument` (a restriction argument that contained nothing).
    Every other exception propagates: a bug here must not be laundered into a
    tool result.
    """

    @functools.wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Dict[str, Any]:
        try:
            return func(*args, **kwargs)
        except TransportError as exc:
            return _transport_error(exc)
        except AngleParseError as exc:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.REPRESENTATION.value,
                "field": exc.field,
                "value": exc.value,
                "message": (
                    f"Could not interpret `{exc.field}` = {exc.value!r} as an angle "
                    f"({exc.cause}). Give a coordinate like 83.633d, 05h34m32s or "
                    "-23:20:36d, or a radius like '30 arcsec', \"0.01 deg\" or 2'."
                ),
            }
        except AmbiguousUnitError as exc:
            # Raised by _parse_ra/_parse_dec, like AngleParseError, and handled
            # in the same one place: this block used to be copy-pasted at every
            # call site that parsed a coordinate, so a seventh would have had
            # to remember to copy it (or copy it wrong).
            return refusal(
                ToolErrorCode.AMBIGUOUS_UNITS, ConstraintSource.CLIENT_POLICY,
                field=exc.field, value=exc.value, question=exc.question)
        except UnsafePathValue as exc:
            return refusal(
                ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.CLIENT_POLICY,
                field=exc.field, value=exc.value,
                message=(
                    f"`{exc.field}` contains {exc.character!r}, which cannot go into a "
                    "URL path: it would change which endpoint the request reaches rather "
                    f"than what it asks for (a '/' makes new path segments, '#' and '?' "
                    "truncate the path). No legitimate value contains one."
                ))
        except EmptyListArgument as exc:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.CLIENT_POLICY.value,
                "field": exc.field,
                "value": exc.value,
                "message": f"`{exc.field}` was given as {exc.value!r}, which names nothing. {exc.reason}",
            }

    return wrapper


# Endpoints that exist only on the server's `scidd-1.0-alignment` branch and
# are absent from the deployed api.trillianverse.org. Reaching one of these on
# a server that does not have it yields a plain Falcon 404 (no `error` key),
# which is how _endpoint_unavailable tells "this build lacks the route" apart
# from the endpoint's own not_found answer.
BRANCH_ONLY_ENDPOINTS = {
    "/resolve": "scidd-1.0-alignment",
    "/registry": "scidd-1.0-alignment",
}


def _endpoint_unavailable(result: ToolResult, path: str) -> Optional[Dict[str, Any]]:
    """
    Return a structured error if `result` is this server saying it has no such
    route, else None.

    A route the server does not know produces Falcon's own 404/405 body, which
    never carries an `error` key; every Trillian endpoint that answers 404 as a
    *result* (no such holding, no such record) returns one. That is the
    discriminator — the alternative, treating any 404 as "endpoint missing",
    would report a genuine "not found" as a misconfiguration.
    """
    if result.status not in (404, 405):
        return None
    if _is_non_json(result.data):
        # Not a Falcon 404 body and not an endpoint error either; the caller
        # reports it as non_json_response rather than guessing between them.
        return None
    if isinstance(result.data, dict) and "error" in result.data:
        return None
    branch = BRANCH_ONLY_ENDPOINTS.get(path)
    message = (
        f"The Trillian server at {TRILLIAN_BASE_URL} does not provide "
        f"{path} (HTTP {result.status})."
    )
    if branch:
        message += (
            f" This endpoint currently exists only on the server's `{branch}` branch, "
            "which is not what api.trillianverse.org runs. To use it, point "
            "TRILLIAN_BASE_URL at a server running that branch "
            "(e.g. TRILLIAN_BASE_URL=http://localhost:8001). Tell the user this "
            "rather than trying a different tool as a substitute."
        )
    else:
        message += " Check TRILLIAN_BASE_URL and the server version."
    return {
        "error": ToolErrorCode.ENDPOINT_UNAVAILABLE.value,
        "endpoint": path,
        "base_url": TRILLIAN_BASE_URL,
        "required_server_branch": branch,
        "message": message,
    }


# ----------------------------------------------------------------------------
# Column discovery and validation
#
# Guessing a column name is the single most common way a model's catalog query
# fails, and the server's answer to a bad column is a JSON-schema enum
# violation listing every legal column — up to 298 of them for WISE. These
# helpers pre-check the columns and answer with the wrong names, close
# suggestions, and a pointer to the tool that lists the real ones.
# ----------------------------------------------------------------------------

def _column_enum_from_schema(schema: Dict[str, Any]) -> Optional[List[str]]:
    """
    Return the set of legal column names a Trillian request schema allows, or
    None if the schema does not constrain `columns` by enumeration.

    The schemas spell `columns` three different ways (a bare string enum, an
    array of enums, or a `oneOf` over both), so the enum is collected by walking
    the `columns` subschema rather than by assuming one shape.
    """
    columns_schema = schema.get("properties", {}).get("columns")
    if columns_schema is None:
        return None

    found: List[str] = []

    def walk(node: Any) -> None:
        if isinstance(node, dict):
            enum = node.get("enum")
            if isinstance(enum, list):
                found.extend(str(x) for x in enum)
            for key in ("oneOf", "anyOf", "allOf", "items"):
                if key in node:
                    walk(node[key])
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(columns_schema)
    if not found:
        return None
    # preserve first-seen order, drop duplicates from the repeated oneOf branches
    seen = set()
    ordered = []
    for name in found:
        if name not in seen:
            seen.add(name)
            ordered.append(name)
    return ordered


def _unknown_columns_error(
    schema_relative_path: str,
    columns: List[str],
    catalog: str,
    discovery_hint: str,
) -> Optional[Dict[str, Any]]:
    """
    Return an actionable `unknown_column` error naming only the offending
    columns, or None if every requested column is legal (or the schema does not
    enumerate them).
    """
    legal = _column_enum_from_schema(_load_schema(schema_relative_path))
    if legal is None:
        return None
    legal_set = set(legal)
    unknown = [name for name in columns if name not in legal_set]
    if not unknown:
        return None

    suggestions = {}
    for name in unknown:
        close = difflib.get_close_matches(name, legal, n=3, cutoff=0.6)
        if close:
            suggestions[name] = close

    return {
        "error": ToolErrorCode.UNKNOWN_COLUMN.value,
        "constraint": ConstraintSource.SERVER.value,
        "catalog": catalog,
        "unknown_columns": unknown,
        "did_you_mean": suggestions,
        "column_count": len(legal),
        "message": (
            f"{', '.join(repr(name) for name in unknown)} "
            f"{'is not a column' if len(unknown) == 1 else 'are not columns'} of {catalog}. "
            + (f"Closest matches: {suggestions}. " if suggestions else "")
            + f"{discovery_hint} Do not retry with another guess."
        ),
    }


# ----------------------------------------------------------------------------
# SciDD 1.0 (branch-only endpoints: GET /resolve, GET /registry)
# ----------------------------------------------------------------------------

# The §7.5 closed enum of resolution-error codes (plus the server's
# `not_implemented` capability statement), each mapped to what the model should
# do about it. The server sends {"error": <code>, "detail": <text>}; the code
# alone does not tell a model whether to retry, ask the user, or stop.
SCIDD_ERROR_GUIDANCE = {
    "invalid_scidd": (
        "The identifier is not a well-formed SciDD. Do not re-encode and retry blindly; "
        "show the user the detail. A literal '+' in the identifier must be percent-encoded "
        "as %2B."
    ),
    "not_found": (
        "The identifier is well-formed but names no holding or record on this server. "
        "This is a definitive answer, not a transient failure — do not retry."
    ),
    "unknown_domain": "The domain segment is not registered with this resolver. Use list_datasets to see what is.",
    "unknown_dataset": "The dataset is not registered with this resolver. Use list_datasets to see what is.",
    "unknown_release": "That release is not registered for this dataset. Use list_datasets to see the registered releases.",
    "unknown_catalog": "That catalog is not registered for this dataset/release. Use list_datasets to see the registered catalogs.",
    "unknown_column": (
        "A column named in the identifier's query is not registered for the catalog. "
        "Use get_catalog_columns to get the real column names."
    ),
    "missing_disambiguator": (
        "This dataset's files need a disambiguator segment (2MASS files need a `scan`, "
        "of the form yyyymmdd.hemisphere.scan-number). Ask the user for it or find it "
        "with filename_search rather than inventing one."
    ),
    "unexpected_disambiguator": "This dataset declares no disambiguator; remove the extra segment.",
    "predicate_type_mismatch": (
        "A query predicate does not match its column's registered type (ranges are numeric-only; "
        "quote a numeric-looking value to compare it as a string). Check the types with "
        "get_catalog_columns."
    ),
    "ambiguous": (
        "The identifier matches more than one holding on this server — a known data-curation "
        "problem for some GALEX and SDSS releases, not a mistake in the identifier. There is no "
        "correct single answer to return; report this to the user."
    ),
    "mutable_target": (
        "Search identifiers are only valid against frozen releases, and this release is not frozen."
    ),
    "not_implemented": (
        "This resolver does not implement search-form SciDDs yet. The identifier is valid; the "
        "capability is absent. Do not rephrase and retry — use a catalog query tool instead."
    ),
}


def _resolution_error(result: ToolResult) -> Dict[str, Any]:
    """Turn the server's {"error": code, "detail": …} envelope into a tool error."""
    code = result.data.get("error")
    detail = result.data.get("detail")
    guidance = SCIDD_ERROR_GUIDANCE.get(code)
    if guidance is None:
        # An unrecognized code is reported as such rather than flattened into a
        # generic failure: a new server error code must be visible, not absorbed.
        guidance = (
            f"'{code}' is a resolution error code this client does not know about "
            "(the server may be newer than this MCP service). Report the detail verbatim."
        )
    return {
        "error": ToolErrorCode.RESOLUTION_FAILED.value,
        "reason": code,
        "http_status": result.status,
        "detail": detail,
        "message": f"{code}: {detail} — {guidance}",
    }


# Process-lifetime cache for GET /registry. The registry is a static artifact
# the server loads once at start, so one fetch per process is enough. A
# structural miss (the server has no /registry route) is cached too — it cannot
# change under a fixed TRILLIAN_BASE_URL. A transport failure is NOT cached:
# an unreachable server may come back.
_REGISTRY_CACHE: Dict[str, Any] = {}


def _registry() -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """
    Fetch (once per process) the SciDD registry.

    Returns ``(registry, error)`` — exactly one of which is None.
    """
    cache_key = TRILLIAN_BASE_URL
    if cache_key in _REGISTRY_CACHE:
        cached = _REGISTRY_CACHE[cache_key]
        return (None, cached) if "error" in cached else (cached, None)

    result = _request("/registry", {})

    unavailable = _endpoint_unavailable(result, "/registry")
    if unavailable:
        _REGISTRY_CACHE[cache_key] = unavailable
        return None, unavailable

    if _is_non_json(result.data):
        return None, _non_json_error(result, "/registry")

    if result.status != 200:
        # Not cached: a 5xx is a server condition that may clear.
        return None, {
            "error": ToolErrorCode.REQUEST_FAILED.value,
            "endpoint": "/registry",
            "http_status": result.status,
            "data": result.data,
            "message": f"GET /registry returned HTTP {result.status}.",
        }

    if not isinstance(result.data, dict) or "datasets" not in result.data:
        return None, {
            "error": ToolErrorCode.NON_JSON_RESPONSE.value,
            "endpoint": "/registry",
            "message": "GET /registry did not return a registry document (no 'datasets' key).",
            "data": result.data,
        }

    _REGISTRY_CACHE[cache_key] = result.data
    return result.data, None


@tool
def resolve_scidd(scidd: str) -> Dict[str, Any]:
    """
    Resolve a SciDD identifier via ``GET /resolve`` (SciDD 1.0 §7).

    Requires a server running the `scidd-1.0-alignment` branch; production
    api.trillianverse.org has no /resolve route and the tool says so rather
    than guessing a retrieval URL.
    """
    if not scidd or not scidd.strip():
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "scidd",
            "message": "A SciDD identifier is required, e.g. scidd:/astro/data/gaia/dr2/source/4295806720",
        }
    scidd = scidd.strip()
    if len(scidd.encode("utf-8")) > 2048:
        # The server rejects these outright (spec G8); saying so here costs no
        # round trip and gives the same answer.
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "scidd",
            "message": "A SciDD may not exceed 2048 octets (SciDD 1.0 G8); this one does.",
        }

    result = _request("/resolve", {"scidd": scidd})

    unavailable = _endpoint_unavailable(result, "/resolve")
    if unavailable:
        return unavailable

    if _is_non_json(result.data):
        return _non_json_error(result, "/resolve")

    if isinstance(result.data, dict) and "error" in result.data and result.status != 200:
        return _resolution_error(result)

    if result.status != 200:
        return {
            "error": ToolErrorCode.REQUEST_FAILED.value,
            "endpoint": "/resolve",
            "http_status": result.status,
            "data": result.data,
            "message": f"GET /resolve returned HTTP {result.status} with no resolution-error envelope.",
        }

    payload = _envelope(result, "/resolve")
    if "error" in payload:
        return payload

    # The §7.3 file result carries `urls` (a list, not a single `url`), a size
    # in `size`, and an sha256 that is legitimately null with an explanatory
    # `sha256_note`. Surface that note as a top-level caveat so a model does not
    # read `"sha256": null` as "this file has no integrity information at all".
    file_result = result.data.get("result") if isinstance(result.data, dict) else None
    if isinstance(file_result, dict) and file_result.get("sha256") is None and "sha256_note" in file_result:
        payload["caveat"] = (
            "sha256 is null for this holding: " + str(file_result["sha256_note"]) +
            " The retrieval URLs are unaffected; do not present this as a checksum mismatch."
        )
    return payload


@tool
def list_datasets() -> Dict[str, Any]:
    """
    Summarize the SciDD registry (``GET /registry``): the datasets, their
    releases (with frozen flags and any required file disambiguator), and the
    catalogs registered for each — without the several-hundred-entry column
    maps, which get_catalog_columns serves on demand.
    """
    registry, error = _registry()
    if error:
        return error

    datasets = {}
    for dataset_name, dataset in sorted(registry["datasets"].items()):
        catalogs = {}
        for catalog_name, catalog in sorted(dataset.get("catalogs", {}).items()):
            catalogs[catalog_name] = {
                "releases": catalog.get("releases", []),
                "id_column": catalog.get("id_column"),
                "sort_column": catalog.get("sort_column"),
                "column_count": len(catalog.get("columns", {})),
            }
        datasets[dataset_name] = {
            "releases": {
                release_name: {"frozen": bool(release.get("frozen", False))}
                for release_name, release in sorted(dataset.get("releases", {}).items())
            },
            "file_disambiguator": dataset.get("file", {}).get("disambiguator"),
            "catalogs": catalogs,
        }

    return {
        "status": 200,
        "data": {
            "registry": registry.get("registry"),
            "spec": registry.get("spec"),
            "datasets": datasets,
            "note": (
                "Use get_catalog_columns(dataset, catalog) for a catalog's column names and "
                "types. A dataset listed with a file_disambiguator requires that segment in "
                "file SciDDs."
            ),
        },
    }


@tool
def get_catalog_columns(dataset: str, catalog: str, release: Optional[str] = None) -> Dict[str, Any]:
    """
    Return the registered columns (name -> type) of a catalog, from
    ``GET /registry``. This is the authoritative answer to "what is that column
    called?" — the alternative is guessing, and a wrong guess is a 400 from the
    server carrying a several-hundred-name enum.
    """
    registry, error = _registry()
    if error:
        return error

    datasets = registry["datasets"]
    if dataset not in datasets:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "dataset",
            "value": dataset,
            "available": sorted(datasets),
            "message": f"'{dataset}' is not a registered dataset. Registered: {sorted(datasets)}.",
        }

    catalogs = datasets[dataset].get("catalogs", {})
    if catalog not in catalogs:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "catalog",
            "value": catalog,
            "available": sorted(catalogs),
            "message": (
                f"'{catalog}' is not a registered catalog of '{dataset}'. "
                f"Registered: {sorted(catalogs) or 'none — this dataset registers no catalogs'}."
            ),
        }

    entry = catalogs[catalog]
    columns = dict(entry.get("columns", {}))
    release_specific = entry.get("release_specific_columns", {})

    if release is not None:
        if release not in entry.get("releases", []):
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.SERVER.value,
                "field": "release",
                "value": release,
                "available": entry.get("releases", []),
                "message": (
                    f"Catalog '{dataset}/{catalog}' is not registered for release '{release}'. "
                    f"Registered releases: {entry.get('releases', [])}."
                ),
            }
        columns.update(release_specific.get(release, {}))

    data: Dict[str, Any] = {
        "dataset": dataset,
        "catalog": catalog,
        "release": release,
        "id_column": entry.get("id_column"),
        "sort_column": entry.get("sort_column"),
        "releases": entry.get("releases", []),
        "columns": dict(sorted(columns.items())),
    }
    if release is None and release_specific:
        # Do not quietly present the intersection as if it were the whole story.
        data["note"] = (
            "These are the columns common to every registered release. Releases "
            f"{sorted(release_specific)} have additional columns; pass `release` to include them."
        )
    return {"status": 200, "data": data}


@tool
def two_mass_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: Optional[str] = None,
    release: str = "allsky",
) -> Dict[str, Any]:
    release_error = _twomass_release_error(release)
    if release_error:
        return release_error
    release = release.lower()
    if columns is None:
        columns = DEFAULT_TWOMASS_COLUMNS
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)
    radius_arcsec = _radius_to_arcsec(radius, default_unit=u.arcsec)

    radius_error = _radius_too_large_error(radius_arcsec)
    if radius_error:
        return radius_error

    # The endpoint puts `release` into the record it validates, so it is
    # included here for fidelity (the query schema does not constrain it).
    params: Dict[str, Any] = {
        "release": release,
        "ra": ra_deg,
        "dec": dec_deg,
        "radius": radius_arcsec,
    }
    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list

    if column_list:
        column_error = _unknown_columns_error(
            "2mass/twomass_query_request.json",
            column_list,
            "2MASS All-Sky (psc)",
            'Call get_catalog_columns("2mass", "psc") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("2mass/twomass_query_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    if column_param:
        params["columns"] = column_param

    wire = {k: v for k, v in params.items() if k != "release"}
    path = f"/astro/data/2mass/{release}/query"
    result = _request(path, wire)
    return _envelope(result, path)


@tool
def two_mass_lookup(
    designation: str,
    columns: Optional[str] = None,
    release: str = "allsky",
) -> Dict[str, Any]:
    # The designation request schema requires "release", so it is supplied for
    # validation to mirror what the API sees. Its enum accepts only the served
    # release, which is checked first so the answer names the problem.
    release_error = _twomass_release_error(release)
    if release_error:
        return release_error
    release = release.lower()
    if columns is None:
        columns = DEFAULT_TWOMASS_COLUMNS
    params: Dict[str, Any] = {"release": release, "designation": designation}

    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list

    if column_list:
        column_error = _unknown_columns_error(
            "2mass/twomass_designation_request.json",
            column_list,
            "2MASS All-Sky (psc)",
            'Call get_catalog_columns("2mass", "psc") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("2mass/twomass_designation_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    path = f"/astro/data/2mass/{release}/{_path_segment('designation', designation)}"
    if column_param:
        path = f"{path}/dm/{_path_segment('columns', column_param, safe=',')}"

    result = _request(path, {})
    return _envelope(result, path)


#: Catalogs the server no longer serves, mapped to the tool that replaces them.
RETIRED_TOOL_REPLACEMENTS = {
    "gaia_edr3_cone_search": "gaia_dr3_cone_search",
    "gaia_edr3_lookup": "gaia_dr3_lookup",
}


def _retired_tool_error(tool_name: str) -> Dict[str, Any]:
    replacement = RETIRED_TOOL_REPLACEMENTS[tool_name]
    return {
        "error": ToolErrorCode.CATALOG_RETIRED.value,
        "tool": tool_name,
        "replacement": replacement,
        "message": (
            f"{tool_name} is retired: the Gaia EDR3 table was dropped from the Trillian "
            f"server, so no request was sent. Use {replacement} (Gaia DR3) with the same "
            "arguments."
        ),
    }


@tool
def gaia_edr3_cone_search(ra: str, dec: str, radius: str, columns: Optional[str] = None) -> Dict[str, Any]:
    return _retired_tool_error("gaia_edr3_cone_search")


@tool
def gaia_edr3_lookup(source_id: str, columns: Optional[str] = None) -> Dict[str, Any]:
    return _retired_tool_error("gaia_edr3_lookup")


@tool
def gaia_dr3_cone_search(ra: str, dec: str, radius: str, columns: Optional[str] = None) -> Dict[str, Any]:
    if columns is None:
        columns = DEFAULT_GAIA_COLUMNS
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)
    radius_arcsec = _radius_to_arcsec(radius, default_unit=u.arcsec)

    # The server's DR3 schema spells its bounds minValue/maxValue, which JSON
    # Schema ignores, so the vendored copy (kept identical to the server's)
    # enforces none of them; they are checked here.
    for field, value, low, high in (("ra", ra_deg, 0.0, 360.0), ("dec", dec_deg, -90.0, 90.0),
                                    ("radius", radius_arcsec, 0.0, None)):
        if value < low or (high is not None and value > high) or (field == "radius" and value == 0):
            return refusal(
                ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.CLIENT_POLICY,
                field=field, value=value,
                message=(f"`{field}` = {value:g} is outside the valid range "
                         f"({low:g} to {'unbounded' if high is None else format(high, 'g')}"
                         f"{', exclusive of 0' if field == 'radius' else ''})."))

    radius_error = _radius_too_large_error(radius_arcsec)
    if radius_error:
        return radius_error

    params: Dict[str, Any] = {
        "ra": ra_deg,
        "dec": dec_deg,
        "radius": radius_arcsec,
    }
    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list

    if column_list:
        column_error = _unknown_columns_error(
            "gaia/dr3/gaia_dr3_cone_search_request.json",
            column_list,
            "Gaia DR3 (source)",
            'Call get_catalog_columns("gaia", "source", release="dr3") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("gaia/dr3/gaia_dr3_cone_search_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    if column_param:
        params["columns"] = column_param

    path = "/astro/data/gaia/dr3/source_catalog/cone-search"
    result = _request(path, params)
    return _envelope(result, path)


@tool
def gaia_dr3_lookup(source_id: str, columns: Optional[str] = None) -> Dict[str, Any]:
    try:
        source_id_int = int(source_id)
    except ValueError:
        return {
            "error": ToolErrorCode.VALIDATION_FAILED.value,
            "constraint": ConstraintSource.SERVER.value,
            "message": "source_id must be an integer",
            "path": ["source_id"],
        }

    if columns is None:
        columns = DEFAULT_GAIA_COLUMNS
    request_data: Dict[str, Any] = {"release": "dr3", "source_id": source_id_int}
    column_list = _parse_columns(columns)
    if column_list:
        request_data["columns"] = column_list

    if column_list:
        column_error = _unknown_columns_error(
            "gaia/dr3/gaia_dr3_source_id_request.json",
            column_list,
            "Gaia DR3 (source)",
            'Call get_catalog_columns("gaia", "source", release="dr3") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("gaia/dr3/gaia_dr3_source_id_request.json", request_data)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    path = f"/astro/data/gaia/dr3/{source_id_int}"
    if column_param:
        path = f"{path}/dm/{_path_segment('columns', column_param, safe=',')}"

    result = _request(path, {})
    return _envelope(result, path)


@tool
def gaia_dr4_cone_search(ra: str, dec: str, radius: str, columns: Optional[str] = None,
                         epoch: Optional[float] = None) -> Dict[str, Any]:
    if columns is None:
        columns = DEFAULT_GAIA_COLUMNS
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)
    radius_arcsec = _radius_to_arcsec(radius, default_unit=u.arcsec)

    # The server's DR4 schema spells its bounds minValue/maxValue, which JSON
    # Schema ignores, so the vendored copy (kept identical to the server's)
    # enforces none of them; they are checked here. `epoch` (2017.5 or 2000.0)
    # is an enum, which the schema does enforce.
    for field, value, low, high in (("ra", ra_deg, 0.0, 360.0), ("dec", dec_deg, -90.0, 90.0),
                                    ("radius", radius_arcsec, 0.0, None)):
        if value < low or (high is not None and value > high) or (field == "radius" and value == 0):
            return refusal(
                ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.CLIENT_POLICY,
                field=field, value=value,
                message=(f"`{field}` = {value:g} is outside the valid range "
                         f"({low:g} to {'unbounded' if high is None else format(high, 'g')}"
                         f"{', exclusive of 0' if field == 'radius' else ''})."))

    radius_error = _radius_too_large_error(radius_arcsec)
    if radius_error:
        return radius_error

    params: Dict[str, Any] = {
        "ra": ra_deg,
        "dec": dec_deg,
        "radius": radius_arcsec,
    }
    if epoch is not None:
        params["epoch"] = epoch
    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list

    if column_list:
        column_error = _unknown_columns_error(
            "gaia/dr4/gaia_dr4_cone_search_request.json",
            column_list,
            "Gaia DR4 (source)",
            'Call get_catalog_columns("gaia", "source", release="dr4") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("gaia/dr4/gaia_dr4_cone_search_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    if column_param:
        params["columns"] = column_param

    path = "/astro/data/gaia/dr4/source_catalog/cone-search"
    result = _request(path, params)
    return _envelope(result, path)


@tool
def gaia_dr4_lookup(source_id: str, columns: Optional[str] = None) -> Dict[str, Any]:
    try:
        source_id_int = int(source_id)
    except ValueError:
        return {
            "error": ToolErrorCode.VALIDATION_FAILED.value,
            "constraint": ConstraintSource.SERVER.value,
            "message": "source_id must be an integer",
            "path": ["source_id"],
        }

    if columns is None:
        columns = DEFAULT_GAIA_COLUMNS
    request_data: Dict[str, Any] = {"release": "dr4", "source_id": source_id_int}
    column_list = _parse_columns(columns)
    if column_list:
        request_data["columns"] = column_list

    if column_list:
        column_error = _unknown_columns_error(
            "gaia/dr4/gaia_dr4_source_id_request.json",
            column_list,
            "Gaia DR4 (source)",
            'Call get_catalog_columns("gaia", "source", release="dr4") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("gaia/dr4/gaia_dr4_source_id_request.json", request_data)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    path = f"/astro/data/gaia/dr4/{source_id_int}"
    if column_param:
        path = f"{path}/dm/{_path_segment('columns', column_param, safe=',')}"

    result = _request(path, {})
    return _envelope(result, path)


@tool
def file_cone_search(
    ra: str,
    dec: str,
    radius: str,
    datasets: Optional[str] = None,
    filename_filter: Optional[str] = None,
) -> Dict[str, Any]:
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)

    radius_value = _radius_for_file_cone_search(radius, default_unit=u.deg)

    params: Dict[str, Any] = {"ra": ra_deg, "dec": dec_deg, "radius": radius_value}
    dataset_list = _csv_list(datasets, "datasets")
    if dataset_list:
        params["datasets"] = dataset_list
    if filename_filter:
        params["filename-filter"] = filename_filter

    validation_error = _validate("file_cone_search/file_cone_search_request.json", params)
    if validation_error:
        return validation_error

    # The schema models `datasets` as an array, but the endpoint reads it by
    # splitting a single comma-separated string. Sent as a list, `requests`
    # emits repeated query parameters, which Falcon hands the endpoint as a
    # list and its .split() then fails on — so more than one dataset used to
    # break the call. Validate the list, send the joined string.
    wire = dict(params)
    if dataset_list:
        wire["datasets"] = ",".join(dataset_list)

    result = _request("/astro/data/file-cone-search", wire)
    return _envelope(result, "/astro/data/file-cone-search")


@tool
def filename_search(
    filename: str,
    matching: Optional[str] = None,
    uniqueid: Optional[str] = None,
    dataset: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Search the file index by filename.

    The server's request schema is ``additionalProperties: false``; the only
    parameters it accepts are ``filename``, ``matching``, ``uniqueid``,
    ``dataset``, ``release`` and ``limit``. (A ``path`` argument was exposed
    here previously; the server has no such parameter, so every call carrying
    it failed schema validation. It is gone rather than silently dropped —
    ``uniqueid`` is the parameter that actually disambiguates a filename that
    occurs in more than one place.)

    ``dataset`` accepts either a dataset short name (``2mass``) or the dotted
    dataset.release form (``2mass.allsky``); the server splits the dotted form
    into its ``dataset``/``release`` parameters, and that split is mirrored
    here so client-side validation sees exactly what the server will.

    A ``limit`` is always sent (default ``DEFAULT_FILENAME_SEARCH_LIMIT``), and
    the applied value is reported back in ``limit_applied``. Truncation is read
    from the server's X-Trillian-More-Results header and reported as
    ``more_results_available`` (``truncated`` when true); a missing header is an
    error, never "complete". Note
    that the limit bounds the RESPONSE only: the endpoint materializes every
    matching row before slicing, so a small limit is no protection for the
    server. That is what ``_filename_search_selectivity_error`` is for.
    """
    for field, given in (("matching", matching), ("uniqueid", uniqueid), ("dataset", dataset)):
        if given is not None and not given.strip():
            # These narrow the search; dropping an empty one would quietly run
            # a broader search than was asked for.
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.CLIENT_POLICY.value,
                "field": field,
                "value": given,
                "message": (
                    f"`{field}` was given as {given!r}, which names nothing. Omit it to "
                    "search without that restriction, or give a value."
                ),
            }

    params: Dict[str, Any] = {"filename": filename}

    if matching:
        params["matching"] = matching
    if uniqueid:
        params["uniqueid"] = uniqueid
    if dataset:
        # mirror the server's own splitting of "dataset.release" (see
        # FilenameSearchResource.coerce_datatypes)
        pieces = dataset.split(".")
        if len(pieces) > 2:
            # The server keeps pieces[0] and pieces[1] and discards the rest,
            # so a third segment would silently not be applied.
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.CLIENT_POLICY.value,
                "field": "dataset",
                "value": dataset,
                "message": (
                    f"`dataset` must be a dataset name or dataset.release, not "
                    f"{dataset!r}. The endpoint would keep only the first two segments "
                    "and drop the rest without saying so."
                ),
            }
        params["dataset"] = pieces[0]
        if len(pieces) > 1:
            params["release"] = pieces[1]
        # ...for validation only. The endpoint never reads a `release`
        # parameter; it derives the release solely by splitting the `dataset`
        # value it was sent. Sending the split form would therefore drop the
        # release restriction and search every release of the dataset, so the
        # original dotted value goes on the wire (see the `wire` dict below).

    applied_limit = DEFAULT_FILENAME_SEARCH_LIMIT if limit is None else int(limit)
    params["limit"] = applied_limit

    validation_error = _validate("files/filename_search_request.json", params)
    if validation_error:
        return validation_error

    # After schema validation, so that a malformed argument gets the precise
    # answer rather than the broad-search refusal.
    admission_error = _filename_search_admission_error(filename, matching, dataset, uniqueid)
    if admission_error:
        return admission_error

    wire = {key: value for key, value in params.items() if key != "release"}
    if dataset:
        wire["dataset"] = dataset

    result = _request("/astro/data/filename-search", wire)
    payload = _envelope(result, "/astro/data/filename-search", limit_applied=applied_limit)
    if "error" in payload:
        return payload
    return _with_more_results(result, "/astro/data/filename-search", payload, "matches")


# ----------------------------------------------------------------------------
# Image and file discovery (Tier 2)
# ----------------------------------------------------------------------------

# The images-containing-point endpoint declares `limit` up to 20000 in its
# request schema but silently clamps anything above this to it. Asking for more
# and getting fewer without being told is exactly the kind of quiet truncation a
# model cannot detect, so a larger `limit` is refused here with the reason.
IMAGES_CONTAINING_POINT_SERVER_LIMIT = 5000

# `images-in-polygon` applies this when no limit is given (the schema allows up
# to 20000). Stated so the caller knows what it got.
IMAGES_IN_POLYGON_DEFAULT_LIMIT = 2000

# Datasets/releases the cutout service can serve, from cutout.py's
# `maximum_radius` table — the server 404s with a developer note for anything
# else. NOTE the disagreement with cutout_request.json, which spells 2MASS
# "twomass" in its oneOf while the radius table uses "2mass": no spelling
# satisfies both, so 2MASS cutouts are currently unreachable. This is a server
# defect, reported to the caller rather than papered over (see README).
CUTOUT_RADIUS_TABLE_KEYS = {"galex.gr6", "galex.gr7", "sdss.dr9", "wise.allwise", "2mass.allsky"}

# What a caller can actually ask for: the radius table minus the 2MASS entry no
# spelling reaches (see above). Kept separate from the table itself so the
# table stays a faithful copy of the server's.
CUTOUT_REACHABLE = sorted(CUTOUT_RADIUS_TABLE_KEYS - {"2mass.allsky"})


class NonFiniteNumber(ValueError):
    """A JSON argument contained NaN or an infinity."""


# This service's own bound on a numeric literal, not a server or language
# rule: a 65-digit integer converts exactly, and Python's own refusal to
# convert integer strings starts several thousand digits higher. It is set
# where a longer value is far more likely to be a mistake or an attempt to
# make the parser work hard than a real header comparison, and refusals that
# cite it say so.
MAX_NUMERIC_LITERAL_LENGTH = 64

# Likewise ours: the server formats the scan number with a minimum width and
# would accept any of these.
MAX_SCAN_DIGITS = 9

# json.loads recurses once per nesting level, so a few thousand brackets is a
# RecursionError. That is a property of the input, not a bug, and it is
# reported as one.
MAX_JSON_ARGUMENT_LENGTH = 100_000


def _underflowed_to_zero(text: str, number: float) -> bool:
    """
    True if a nonzero decimal literal became 0.0 (e.g. "1e-4000").

    A literal Decimal cannot represent is treated as unrepresentable too:
    unable to verify is not the same as verified, and the conservative answer
    is to refuse rather than send a comparison against zero.
    """
    if number != 0.0:
        return False
    try:
        return Decimal(text) != 0
    except InvalidOperation:
        return True


def _reject_constant(token: str) -> Any:
    # Python's json module accepts the non-standard literals NaN, Infinity and
    # -Infinity. They would pass every JSON-schema bound (all comparisons with
    # NaN are false), then fail to serialize on the way out and surface as a
    # transport failure that blames the network.
    raise NonFiniteNumber(token)


def _require_finite(value: Any) -> None:
    """Raise if any number anywhere in a parsed JSON value is not finite."""
    if isinstance(value, float) and not math.isfinite(value):
        raise NonFiniteNumber(repr(value))
    if isinstance(value, dict):
        for item in value.values():
            _require_finite(item)
    elif isinstance(value, list):
        for item in value:
            _require_finite(item)


class OversizedNumber(ValueError):
    """A numeric literal is longer than this service will handle."""


def _check_literal_length(token: str) -> None:
    if len(token) > MAX_NUMERIC_LITERAL_LENGTH:
        raise OversizedNumber(token)


def _parse_int_token(token: str) -> int:
    """json's int hook: bound the literal before int() refuses to convert it."""
    _check_literal_length(token)
    return int(token)


def _parse_float_token(token: str) -> float:
    """
    json's float hook, which sees the original token.

    Checking the parsed value is not enough: 1e-4000 becomes 0.0 and 1e309
    becomes inf, and both would then be compared or sent as something other
    than what was written. A 5000-digit token also rounds to a float that is
    not the number written, so the same length bound as the simple form
    applies.
    """
    _check_literal_length(token)
    number = float(token)
    if not math.isfinite(number):
        raise NonFiniteNumber(token)
    if _underflowed_to_zero(token, number):
        raise NonFiniteNumber(f"{token} (too small to represent; it becomes 0.0)")
    return number


def _parse_json_argument(field: str, text: str, expected: str) -> Tuple[Any, Optional[Dict[str, Any]]]:
    """Parse a JSON-valued tool argument; returns (value, error) with one None."""
    if len(text) > MAX_JSON_ARGUMENT_LENGTH:
        return None, {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.CLIENT_POLICY.value,
            "field": field,
            "message": (
                f"`{field}` is {len(text)} characters; this service sends at most "
                f"{MAX_JSON_ARGUMENT_LENGTH}. Nothing it sends needs to be that large."
            ),
        }
    try:
        value = json.loads(text, parse_constant=_reject_constant,
                           parse_float=_parse_float_token, parse_int=_parse_int_token)
        _require_finite(value)
        return value, None
    except OversizedNumber as exc:
        return None, {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.CLIENT_POLICY.value,
            "field": field,
            "message": (
                f"`{field}` contains a number of {len(exc.args[0])} characters; this "
                f"service sends at most {MAX_NUMERIC_LITERAL_LENGTH}. The server has no "
                "such rule."
            ),
        }
    except RecursionError:
        # Deeply nested input, not a bug here: named rather than left to
        # unwind through the MCP layer.
        return None, {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.REPRESENTATION.value,
            "field": field,
            "message": f"`{field}` is nested too deeply to parse ({expected}).",
        }
    except NonFiniteNumber as exc:
        return None, {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.REPRESENTATION.value,
            "field": field,
            "value": text[:200],
            "message": (
                f"`{field}` contains {exc.args[0]}, which cannot be sent as written — "
                "it is not a finite number JSON can represent, so the request would "
                "not mean what it says."
            ),
        }
    except (ValueError, TypeError) as exc:
        return None, {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.REPRESENTATION.value,
            "field": field,
            "value": text[:200],
            "message": f"`{field}` must be JSON ({expected}); it could not be parsed: {exc}",
        }


class EmptyListArgument(ValueError):
    """A comma-separated argument was given but contained no usable items."""

    def __init__(self, field: str, value: str, reason: Optional[str] = None) -> None:
        super().__init__(field)
        self.field = field
        self.value = value
        self.reason = reason or (
            "It is a restriction, so running the search without it would return more "
            "than was asked for; give a comma-separated list, or omit the argument to "
            "search everything deliberately."
        )


def _vertices_error(field: str, vertices: Any) -> Optional[Dict[str, Any]]:
    """
    Check a sky polygon's vertices, or None if they are usable.

    The vendored request schemas declare `minItems`/`maxItems` on the *number*
    subschema inside each vertex rather than on the vertex array, where they
    have no effect: `[[1], [2, 3, 4], [5, 6]]` validates against them. Both
    servers would accept the request and then behave unpredictably, so the
    shape and the celestial ranges are checked here where the message can name
    the offending vertex.
    """
    if not isinstance(vertices, list):
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": field,
            "message": f"`{field}` must be an array of [ra, dec] pairs in degrees.",
        }
    for index, vertex in enumerate(vertices):
        if not isinstance(vertex, list) or len(vertex) != 2:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.SERVER.value,
                "field": field,
                "vertex_index": index,
                "vertex": vertex,
                "message": (
                    f"Vertex {index} of `{field}` is {vertex!r}; every vertex must be "
                    "exactly two numbers, [ra, dec] in degrees."
                ),
            }
        ra_value, dec_value = vertex
        if not all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in vertex):
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.SERVER.value,
                "field": field,
                "vertex_index": index,
                "vertex": vertex,
                "message": f"Vertex {index} of `{field}` is not a pair of numbers: {vertex!r}.",
            }
        if not 0 <= ra_value <= 360 or not -90 <= dec_value <= 90:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.SERVER.value,
                "field": field,
                "vertex_index": index,
                "vertex": vertex,
                "message": (
                    f"Vertex {index} of `{field}` is {vertex!r}, which is not a point on "
                    "the sky: ra must be 0-360 and dec -90 to +90, both in degrees."
                ),
            }
    return None


def _csv_list(value: Optional[str], field: str = "argument") -> Optional[List[str]]:
    """
    Split a comma-separated tool argument, or None if it was not given.

    A value that is present but yields nothing (",", " , ") raises rather than
    returning None: these arguments are restrictions, and dropping one would
    quietly run a broader search than the caller asked for.
    """
    if value is None:
        return None
    items = [item.strip() for item in value.split(",") if item.strip()]
    if not items:
        raise EmptyListArgument(field, value)
    return items


@tool
def images_containing_point(
    ra: str,
    dec: str,
    datasets: Optional[str] = None,
    channels: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Find the images whose footprint actually contains a sky position
    (``GET /astro/data/images-containing-point``).

    Unlike file_cone_search, which is a radial search around a position, this
    tests containment in the image footprint — the right question for "which
    exposures cover this star?".
    """
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)

    params: Dict[str, Any] = {"ra": ra_deg, "dec": dec_deg}
    dataset_list = _csv_list(datasets, "datasets")
    channel_list = _csv_list(channels, "channels")
    if dataset_list:
        params["datasets"] = dataset_list
    if channel_list:
        params["channels"] = channel_list
    if limit is not None:
        limit = int(limit)
        if limit > IMAGES_CONTAINING_POINT_SERVER_LIMIT:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.CLIENT_POLICY.value,
                "field": "limit",
                "value": limit,
                "maximum": IMAGES_CONTAINING_POINT_SERVER_LIMIT,
                "message": (
                    f"This endpoint silently reduces any limit above "
                    f"{IMAGES_CONTAINING_POINT_SERVER_LIMIT} to that value, so a larger "
                    "request would return fewer results than asked for without saying so. "
                    f"Ask for at most {IMAGES_CONTAINING_POINT_SERVER_LIMIT}, or narrow the "
                    "search with `datasets`/`channels`."
                ),
            }
        params["limit"] = limit

    validation_error = _validate("file-point-search/images_containing_point_request.json", params)
    if validation_error:
        return validation_error

    # The endpoint parses `datasets`/`channels` by splitting one string on
    # commas; sending them as repeated query parameters would arrive as a list
    # and break that. Validate the list form, send the joined form.
    wire = dict(params)
    if dataset_list:
        wire["datasets"] = ",".join(dataset_list)
    if channel_list:
        wire["channels"] = ",".join(channel_list)

    result = _request("/astro/data/images-containing-point", wire)
    return _envelope(result, "/astro/data/images-containing-point")


@tool
def images_in_polygon(
    polygon: str,
    datasets: Optional[str] = None,
    channels: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Find images overlapping an arbitrary sky polygon
    (``POST /astro/data/images-in-polygon``).

    `polygon` is a JSON array of at least three [ra, dec] pairs in degrees,
    e.g. ``[[83.5,22.0],[83.7,22.0],[83.7,22.2],[83.5,22.2]]``.
    """
    vertices, error = _parse_json_argument(
        "polygon", polygon, "an array of at least three [ra, dec] pairs in degrees")
    if error:
        return error
    error = _vertices_error("polygon", vertices)
    if error:
        return error

    body: Dict[str, Any] = {"polygon": vertices}
    dataset_list = _csv_list(datasets, "datasets")
    channel_list = _csv_list(channels, "channels")
    if dataset_list:
        body["datasets"] = dataset_list
    if channel_list:
        body["channels"] = channel_list
    applied_limit = IMAGES_IN_POLYGON_DEFAULT_LIMIT if limit is None else int(limit)
    body["limit"] = applied_limit

    validation_error = _validate("file-polygon-search/images_in_polygon_request.json", body)
    if validation_error:
        return validation_error

    result = _request_post("/astro/data/images-in-polygon", body)
    payload = _envelope(result, "/astro/data/images-in-polygon", limit_applied=applied_limit)
    if "error" in payload:
        return payload

    if isinstance(result.data, list) and len(result.data) >= applied_limit:
        payload["truncated"] = True
        payload["note"] = (
            f"The result reached the applied limit of {applied_limit}; there are probably "
            "more images. Raise `limit` or use a smaller polygon."
        )
    return payload


def _hdu_keyword_clause_error(clauses: Any) -> Optional[Dict[str, Any]]:
    """
    Refuse a header clause that names a `keyword`, with the reason.

    The server's hdu_header_search_request.json cannot accept one. Its clause
    schema is a `oneOf` over a string-valued and a number-valued form, and
    inside each of those another `oneOf` over three required-property sets:

    * a keyword-only clause satisfies BOTH outer forms (neither constrains a
      value that is not there), so the outer `oneOf` matches twice and fails;
    * a keyword+value clause satisfies ALL THREE inner required-sets, so the
      inner `oneOf` matches three times and fails.

    Only a value-only clause validates. The server validates requests against
    this same schema, so a keyword clause is rejected there too — with
    "'SDSS' is not of type 'number'", which blames the caller for a defect in
    the schema. Naming it is the only honest answer; the fix belongs upstream.
    """
    if not isinstance(clauses, list):
        return None
    offending = [clause for clause in clauses
                 if isinstance(clause, dict) and "keyword" in clause]
    if not offending:
        return None
    return {
        "error": ToolErrorCode.SERVER_SCHEMA_DEFECT.value,
        "endpoint": "/astro/data/fits-header-search",
        "field": "keyword",
        "message": (
            "Searching by header keyword is not currently possible: the server's own "
            "request schema for this endpoint rejects every clause that names a "
            "`keyword` (its nested `oneOf` branches overlap, so such a clause matches "
            "more than one branch and fails). This is a defect in the server's schema, "
            "not a problem with the request, and retrying will not help. What does "
            "work is a value-only search: give `value` and `value_operator` with no "
            "`keyword`, which matches the value against the indexed headers. Restrict "
            "it with `datasets`, `channels` or `filename_contains`."
        ),
    }


@tool
def fits_header_search(
    keyword: Optional[str] = None,
    keyword_operator: Optional[str] = None,
    value: Optional[str] = None,
    value_operator: Optional[str] = None,
    header_query: Optional[str] = None,
    returned_keywords: Optional[str] = None,
    filename_contains: Optional[str] = None,
    datasets: Optional[str] = None,
    channels: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Search the indexed FITS headers (``POST /astro/data/fits-header-search``).

    Simple form: give a `value` and a `value_operator` — e.g. value="SDSS 2.5-M",
    value_operator="is". Text comparisons are is/contains/starts with/ends with;
    numeric comparisons are equals/greater than/less than and make the value a
    number. Narrow the search with `datasets`, `channels` or `filename_contains`.

    Multi-clause form: pass `header_query` as a JSON array of clause objects,
    e.g. ``[{"value":100,"value_operator":"greater than"}]``. Give either the
    simple arguments or `header_query`, not both.

    Restricting a search to a named `keyword` is accepted as an argument but
    currently refused with `server_schema_defect`: the server's request schema
    rejects every keyword-bearing clause (see _hdu_keyword_clause_error). The
    argument is kept so the refusal explains itself, rather than the parameter
    silently disappearing from the tool.
    """
    for field, given in (("keyword", keyword), ("keyword_operator", keyword_operator),
                         ("value", value), ("value_operator", value_operator),
                         ("header_query", header_query), ("filename_contains", filename_contains)):
        if given is not None and not given.strip():
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.CLIENT_POLICY.value,
                "field": field,
                "value": given,
                "message": (
                    f"`{field}` was given as {given!r}, which names nothing. Omit it, or "
                    "give a value — an empty one would quietly widen the search."
                ),
            }

    simple_form = {"keyword": keyword, "keyword_operator": keyword_operator,
                   "value": value, "value_operator": value_operator}
    supplied_simple = sorted(name for name, given in simple_form.items() if given is not None)
    if header_query and supplied_simple:
        # Previously only `keyword` was checked, so header_query plus a `value`
        # sent header_query alone and dropped the value — results that need not
        # match what the caller asked for, with nothing to say so.
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.CLIENT_POLICY.value,
            "field": "header_query",
            "ignored_arguments": supplied_simple,
            "message": (
                "Give either the simple arguments or the `header_query` JSON array, not "
                f"both: {supplied_simple} would be dropped, and the search would not be "
                "the one requested. There is no defined way to combine them."
            ),
        }

    if header_query:
        clauses, error = _parse_json_argument(
            "header_query", header_query, "an array of header-clause objects")
        if error:
            return error
    elif keyword or value:
        clause: Dict[str, Any] = {}
        if keyword:
            clause["keyword"] = keyword
            clause["kw_operator"] = keyword_operator or "is"
        elif keyword_operator:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.CLIENT_POLICY.value,
                "field": "keyword_operator",
                "message": "`keyword_operator` says how to match a `keyword`, but no keyword was given.",
            }
        if value is not None:
            if value_operator is None:
                return {
                    "error": ToolErrorCode.INVALID_ARGUMENT.value,
                    "constraint": ConstraintSource.SERVER.value,
                    "field": "value_operator",
                    "message": ("A `value` needs a `value_operator`: is / contains / starts with / "
                                "ends with for text, or equals / greater than / less than for numbers."),
                }
            if value_operator in ("equals", "greater than", "less than"):
                # numeric comparison: the schema's numeric clause requires a
                # JSON number, so a non-numeric value here is a caller error,
                # not something to quietly compare as text.
                if not _is_number_string(value):
                    return {
                        "error": ToolErrorCode.INVALID_ARGUMENT.value,
                        "constraint": ConstraintSource.SERVER.value,
                        "field": "value",
                        "value": value,
                        "message": (
                            f"`value_operator` '{value_operator}' is a numeric comparison but "
                            f"'{value}' is not a number. Use is/contains/starts with/ends with "
                            "to compare header values as text."
                        ),
                    }
                # An integer-form string is parsed with int(), not via float():
                # float("9007199254740993") loses the last digit. Everything
                # else is a float and must be finite — "nan"/"inf" parse, and
                # "1e309" becomes inf, which json would emit as `Infinity`
                # (not valid JSON) and requests then refuses to send, surfacing
                # as a misleading transport failure.
                stripped = value.strip()
                if len(stripped) > MAX_NUMERIC_LITERAL_LENGTH:
                    return {
                        "error": ToolErrorCode.INVALID_ARGUMENT.value,
                        "constraint": ConstraintSource.CLIENT_POLICY.value,
                        "field": "value",
                        "value": value[:100],
                        "message": (
                            f"This service sends numeric values of at most "
                            f"{MAX_NUMERIC_LITERAL_LENGTH} characters; this one is "
                            f"{len(stripped)}. The server has no such rule — a value this "
                            "long is far more likely to be a mistake than a header "
                            "comparison."
                        ),
                    }
                if re.fullmatch(r"[+-]?[0-9]+", stripped):
                    clause["value"] = int(stripped)
                else:
                    number = float(stripped)
                    if _underflowed_to_zero(stripped, number):
                        return {
                            "error": ToolErrorCode.INVALID_ARGUMENT.value,
                            "constraint": ConstraintSource.REPRESENTATION.value,
                            "field": "value",
                            "value": value,
                            "message": (
                                f"{value!r} is too small to represent and becomes 0.0, "
                                "which would compare against zero instead of the value "
                                "given."
                            ),
                        }
                    if not math.isfinite(number):
                        return {
                            "error": ToolErrorCode.INVALID_ARGUMENT.value,
                            "constraint": ConstraintSource.REPRESENTATION.value,
                            "field": "value",
                            "value": value,
                            "message": (
                                f"{value!r} is not a finite number, so it cannot be "
                                f"compared with '{value_operator}'."
                            ),
                        }
                    clause["value"] = number
            else:
                clause["value"] = value
            clause["value_operator"] = value_operator
        clauses = [clause]
    else:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.CLIENT_POLICY.value,
            "field": "keyword",
            "message": ("Give a `keyword` (e.g. TELESCOP), or a `value` with a "
                        "`value_operator`, or a full `header_query` JSON array. A header "
                        "search with no clause would scan every indexed header."),
        }

    clause_error = _hdu_keyword_clause_error(clauses)
    if clause_error:
        return clause_error

    body: Dict[str, Any] = {"header_query": clauses}
    if filename_contains:
        body["filename_query"] = {"value": filename_contains, "comparison": "contains"}
    for field, raw in (("returned_keywords", returned_keywords),
                       ("datasets", datasets),
                       ("channels", channels)):
        items = _csv_list(raw, field)
        if items:
            body[field] = items
    if limit is not None:
        body["limit"] = int(limit)

    validation_error = _validate("files/hdu_header_search_request.json", body)
    if validation_error:
        return validation_error

    result = _request_post("/astro/data/fits-header-search", body)
    payload = _envelope(result, "/astro/data/fits-header-search")
    if "error" in payload:
        return payload
    return _with_more_results(result, "/astro/data/fits-header-search", payload, "matches")


@tool
def image_cutout(
    dataset: str,
    release: str,
    ra: str,
    dec: str,
    boxsize: int,
    channel: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Ask for a square image cutout around a position
    (``GET /astro/data/{dataset}/{release}/cutout``).

    `boxsize` is in pixels (3–500). The service answers with the SciDDs of the
    HDUs that contain the position — resolve one with resolve_scidd to get a
    retrieval URL.
    """
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)

    if dataset in ("2mass", "twomass"):
        # Neither spelling can work: the request schema enumerates "twomass"
        # while the server's own maximum-radius table is keyed "2mass", so one
        # or the other always rejects. Say so instead of returning a
        # schema error or a bare 404 the caller would read as "no coverage".
        return {
            "error": ToolErrorCode.ENDPOINT_UNAVAILABLE.value,
            "endpoint": "/astro/data/{dataset}/{release}/cutout",
            "dataset": dataset,
            "message": (
                "2MASS cutouts are not currently reachable: the server's cutout request "
                "schema spells this dataset 'twomass' while its maximum-radius table is "
                "keyed '2mass', so 'twomass' passes validation and then 404s, and '2mass' "
                "fails validation. This is a server-side inconsistency, not a problem with "
                "the request. Use file_cone_search or images_containing_point to find the "
                "2MASS images covering the position instead."
            ),
        }

    request_data: Dict[str, Any] = {
        "dataset": dataset,
        "release": release,
        "ra": ra_deg,
        "dec": dec_deg,
        "boxsize": int(boxsize),
    }
    if channel:
        request_data["channel"] = channel

    # Checked before schema validation: the cutout schema is a `oneOf` over
    # per-dataset branches, so an unsupported dataset/release fails it with
    # "is not valid under any of the given schemas", which names nothing the
    # caller can act on.
    if f"{dataset}.{release}" not in CUTOUT_RADIUS_TABLE_KEYS:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "release",
            "value": f"{dataset}.{release}",
            "available": CUTOUT_REACHABLE,
            "message": (
                f"The cutout service has no coverage table for '{dataset}.{release}'; it "
                f"serves {CUTOUT_REACHABLE}. Asking anyway returns a 404 "
                "that looks like 'no image here' but is really 'unsupported release'."
            ),
        }

    validation_error = _validate("shared/cutout_request.json", request_data)
    if validation_error:
        return validation_error

    params = {"ra": ra_deg, "dec": dec_deg, "boxsize": int(boxsize)}
    if channel:
        params["channel"] = channel

    path = f"/astro/data/{dataset}/{release}/cutout"
    result = _request(path, params)
    return _envelope(result, path)


@tool
def file_metadata(fileid: str) -> Dict[str, Any]:
    """
    Metadata for one indexed file by name (``GET /metadata?fileid=…``):
    filename, retrieval URL, size, dataset and release.
    """
    params = {"fileid": fileid}
    validation_error = _validate("file_metadata/file_metadata_request.json", params)
    if validation_error:
        return validation_error

    result = _request("/metadata", params)
    return _envelope(result, "/metadata")


@tool
def get_file_record(dataset: str, release: str, filename: str) -> Dict[str, Any]:
    """
    The file record for one file in a dataset release
    (``GET /astro/data/{dataset}/{release}/files/{filename}``): filename,
    retrieval URL, uncompressed size and stored sha256.

    The server matches the filename as a prefix so a holding stored with a
    compression extension (.gz/.bz2) is found from its bare name.
    """
    request_data = {"dataset": dataset, "release": release, "filename": filename}
    validation_error = _validate("files/scidd_file_request.json", request_data)
    if validation_error:
        return validation_error

    path = f"/astro/data/{dataset}/{release}/files/{_path_segment('filename', filename)}"
    result = _request(path, {})
    return _envelope(result, path)


# ----------------------------------------------------------------------------
# Further catalogs: WISE AllWISE, GALEX GASC
#
# Every one of these sends explicit `columns`. Left to itself the API runs
# SELECT *, and the strict response schemas (additionalProperties:false over a
# curated subset) then 500 on validation — a bare "internal server error" for
# what is really "you did not say which columns you wanted".
# ----------------------------------------------------------------------------

DEFAULT_WISE_COLUMNS = "designation,ra,dec,w1mpro,w2mpro,w3mpro,w4mpro"
# The AllWISE *designation-lookup* request schema enumerates 297 columns and
# "designation" is not among them (the query schema's 298 include it). Asking
# for it back when you supplied it would fail validation for nothing.
DEFAULT_WISE_LOOKUP_COLUMNS = "ra,dec,w1mpro,w2mpro,w3mpro,w4mpro"
DEFAULT_GALEX_GASC_COLUMNS = "ggoid,ra,dec,mag_nuv,mag_fuv,e_bv"

# The 2MASS routes are release-parameterized, but every one of them queries
# dataset_twomass.psc regardless of the release in the path — so a request for
# some other release would come back holding All-Sky rows under the wrong
# label. Only the registered release is accepted; the rest is refused with the
# reason rather than answered wrongly. (The registry registers exactly this
# one; get a live list with list_datasets against a branch server.)
TWOMASS_RELEASES = ("allsky",)

# The two GALEX ASC region-query endpoints differ only in whether the rows
# carry `manflag`, which is why the server has two routes rather than a flag.
GALEX_ASC_CATALOGS = ("primary", "secondary")


def _effective_filename_prefix(filename: str) -> str:
    """The prefix the endpoint will actually match on, after it strips a
    compression extension (filename_search.py does this before building the
    LIKE clause)."""
    for extension in COMPRESSION_EXTENSIONS:
        if filename.endswith(extension):
            return filename[: -len(extension)]
    return filename


def _twomass_uniqueid_error(uniqueid: str) -> Optional[Dict[str, Any]]:
    """
    Check a 2MASS uniqueid against the format the server parses.

    `TwoMASSDataset.filenameUniqueIDtoRelativePath` does an unguarded
    `uniqueid.split(".")` into three names and an `int()` on the last, so a
    wrong part count or a non-numeric scan is a 500 rather than an answer.
    The rest of the canonical format it accepts and quietly matches nothing
    against — "abcdefgh.x.55" becomes the path "cdefghx/s055/image" — which is
    this service's reason to refuse it, not the server's, and is labelled so.
    """
    parts = uniqueid.split(".")
    if len(parts) != 3:
        return refusal(
            ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.SERVER,
            field="uniqueid", value=uniqueid,
            message=(f"A 2MASS uniqueid is yyyymmdd.hemisphere.scan, e.g. '19980420.n.55'; "
                     f"{uniqueid!r} is not three dot-separated parts, which the endpoint "
                     "does not check and would fail on with a server error."))

    date, hemisphere, scan = parts

    # ASCII digits only: str.isdigit() is true for characters like "²", which
    # the server's int() then rejects with a 500.
    if not re.fullmatch(r"[0-9]+", scan):
        return refusal(
            ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.SERVER,
            field="uniqueid", value=uniqueid,
            message=(f"The scan number in {uniqueid!r} is {scan!r}, which is not a number. "
                     "The endpoint converts it without checking and would fail with a "
                     "server error."))

    if len(scan) > MAX_SCAN_DIGITS:
        # The server would convert this happily — it int()s the value and
        # formats it with a MINIMUM width. This bound is ours, and says so.
        return refusal(
            ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.CLIENT_POLICY,
            field="uniqueid", value=uniqueid,
            message=(f"The scan number in {uniqueid!r} is {len(scan)} digits. The server "
                     f"would accept it; this service declines to send more than "
                     f"{MAX_SCAN_DIGITS}, as no 2MASS scan number is remotely that large "
                     "and it is far more likely to be a mistake."))

    if re.fullmatch(r"[0-9]{8}", date) and hemisphere in ("n", "s"):
        return None

    problem = (f"'{date}' is not an 8-digit yyyymmdd date"
               if not re.fullmatch(r"[0-9]{8}", date)
               else f"'{hemisphere}' is not a hemisphere ('n' or 's')")
    return refusal(
        ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.CLIENT_POLICY,
        field="uniqueid", value=uniqueid,
        message=(f"A 2MASS uniqueid is yyyymmdd.hemisphere.scan, e.g. '19980420.n.55'; "
                 f"{uniqueid!r} is not ({problem}). The endpoint would accept it and "
                 "simply match nothing, which reads as 'no such file' rather than "
                 "'malformed identifier', so it is refused here instead."))


def _filename_search_admission_error(
    filename: str, matching: Optional[str], dataset: Optional[str], uniqueid: Optional[str],
) -> Optional[Dict[str, Any]]:
    """
    Refuse a filename search whose result set is certain to be enormous.

    `limit` cannot prevent this: the endpoint materializes every matching row
    before slicing (see MIN_PREFIX_LENGTH), which is what OOM-killed
    the server's single worker. This is a mitigation and not a guarantee — a
    search that passes here can still be huge, and the reliable fix is a
    server-side LIMIT — but the shapes that are certainly enormous are refused
    with a way to narrow them, rather than sent with a limit that only looks
    protective.
    """
    if matching in UNBOUNDED_MATCHING_MODES:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.CLIENT_POLICY.value,
            "field": "matching",
            "value": matching,
            "message": (
                f"matching='{matching}' is not offered. It cannot be anchored, so the "
                "endpoint examines every indexed file and loads every match into memory "
                "before any limit is applied — even restricted to one dataset that is "
                "millions of rows, and it has taken the server down before. No "
                "client-side limit fixes this; the endpoint needs a LIMIT in its own "
                "query. Use matching='startswith' (or omit `matching`, which means the "
                f"same) with a `dataset` and at least {MIN_PREFIX_LENGTH} characters of "
                "the filename."
            ),
        }

    wildcard_free = _effective_filename_prefix(filename)
    if "%" in wildcard_free:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.CLIENT_POLICY.value,
            "field": "filename",
            "value": filename,
            "message": (
                "`filename` may not contain '%'. The server's schema allows it and the "
                "endpoint would run it — as a SQL LIKE wildcard, because the value is "
                "interpolated unescaped, so a filename of nothing but '%' matches the "
                "whole archive. This service declines to send one."
            ),
        }

    if uniqueid:
        # Names one holding — but the endpoint reads data["dataset"]
        # unguarded as soon as a uniqueid is present, so a uniqueid without a
        # dataset is a 500, and the lookup is implemented for 2MASS only.
        if not dataset:
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.SERVER.value,
                "field": "dataset",
                "message": ("`uniqueid` needs a `dataset` as well — the endpoint reads the "
                            "dataset as soon as a uniqueid is given, and errors without one. "
                            "Use dataset='2mass' or dataset='2mass.allsky'."),
            }
        if dataset.split(".")[0] != "2mass":
            return {
                "error": ToolErrorCode.INVALID_ARGUMENT.value,
                "constraint": ConstraintSource.SERVER.value,
                "field": "uniqueid",
                "value": uniqueid,
                "message": (f"`uniqueid` lookup is implemented for 2MASS only, not "
                            f"'{dataset}'. For other datasets, identify the file by its "
                            "full filename."),
            }
        uniqueid_error = _twomass_uniqueid_error(uniqueid)
        if uniqueid_error:
            return uniqueid_error
        return None

    # Measured on what the endpoint matches on: the compression extension it
    # strips does not count, and `_` matches any character so it pins nothing
    # down.
    literal_length = len(wildcard_free) - sum(
        wildcard_free.count(character) for character in LIKE_WILDCARDS)
    if dataset and literal_length >= MIN_PREFIX_LENGTH:
        return None

    return {
        "error": ToolErrorCode.INVALID_ARGUMENT.value,
        "constraint": ConstraintSource.CLIENT_POLICY.value,
        "field": "dataset",
        "message": (
            f"This search — {filename!r}"
            + (f" with matching='{matching}'" if matching else "")
            + " — is too broad for an endpoint that loads every matching row into "
            "memory before any limit is applied; it has taken the server down before. "
            f"Give a `dataset` (e.g. '2mass.allsky') together with at least "
            f"{MIN_PREFIX_LENGTH} characters of the filename that are not '_' and are "
            "not a compression extension — the endpoint matches on a prefix whether or "
            "not `matching` is given, strips .gz/.bz2/.zip first, and treats '_' as "
            "matching any character. A `dataset` plus a 2MASS `uniqueid` "
            "(yyyymmdd.hemisphere.scan) is also accepted."
        ),
    }


def _twomass_release_error(release: str) -> Optional[Dict[str, Any]]:
    if release.lower() in TWOMASS_RELEASES:
        return None
    return {
        "error": ToolErrorCode.INVALID_ARGUMENT.value,
        "constraint": ConstraintSource.CLIENT_POLICY.value,
        "field": "release",
        "value": release,
        "available": list(TWOMASS_RELEASES),
        "message": (
            f"'{release}' is not a served 2MASS release. Trillian indexes the 2MASS "
            f"point source catalog for {list(TWOMASS_RELEASES)}. The endpoint would "
            "answer with All-Sky rows whatever release is named in the path, so the "
            "request is refused rather than answered with mislabelled data."
        ),
    }


@tool
def wise_allwise_lookup(designation: str, columns: Optional[str] = None) -> Dict[str, Any]:
    """
    Look up a single WISE AllWISE source by designation
    (``GET /astro/data/wise/allwisesc/{designation}``).

    Designations look like ``J234939.38-430146.9``.
    """
    if columns is None:
        columns = DEFAULT_WISE_LOOKUP_COLUMNS
    request_data: Dict[str, Any] = {"designation": designation}
    column_list = _parse_columns(columns)
    if column_list:
        request_data["columns"] = column_list
        column_error = _unknown_columns_error(
            "wise/wise_allwisesc_designation_request.json",
            column_list,
            "WISE AllWISE (asc)",
            'Call get_catalog_columns("wise", "asc") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("wise/wise_allwisesc_designation_request.json", request_data)
    if validation_error:
        return validation_error

    path = f"/astro/data/wise/allwisesc/{_path_segment('designation', designation)}"
    column_param = _columns_param(column_list)
    if column_param:
        path = f"{path}/dm/{_path_segment('columns', column_param, safe=',')}"

    result = _request(path, {})
    return _envelope(result, path)


@tool
def wise_allwise_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Cone search the WISE AllWISE source catalog
    (``GET /astro/data/wise/allwise/asc/query``).
    """
    if columns is None:
        columns = DEFAULT_WISE_COLUMNS
    ra_deg = _parse_ra(ra)
    dec_deg = _parse_dec(dec)
    radius_arcsec = _radius_to_arcsec(radius, default_unit=u.arcsec)

    radius_error = _radius_too_large_error(radius_arcsec)
    if radius_error:
        return radius_error

    # `format` is included because the endpoint defaults it to "records" before
    # validating, so this mirrors the record the server will check.
    params: Dict[str, Any] = {
        "ra": ra_deg,
        "dec": dec_deg,
        "radius": radius_arcsec,
        "format": "records",
    }
    if limit is not None:
        params["limit"] = int(limit)

    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list
        column_error = _unknown_columns_error(
            "wise/wise_allwisesc_query_request.json",
            column_list,
            "WISE AllWISE (asc)",
            'Call get_catalog_columns("wise", "asc") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("wise/wise_allwisesc_query_request.json", params)
    if validation_error:
        return validation_error

    params["columns"] = _columns_param(column_list)
    path = "/astro/data/wise/allwise/asc/query"
    result = _request(path, params)
    return _envelope(result, path)


@tool
def galex_gasc_lookup(ggoid: str, columns: Optional[str] = None) -> Dict[str, Any]:
    """
    Look up a single GALEX All-Sky Survey Catalog (GASC) source by ggoid
    (``GET /astro/data/galex/gr6/gasc/{ggoid}``).
    """
    if columns is None:
        columns = DEFAULT_GALEX_GASC_COLUMNS
    try:
        ggoid_int = int(ggoid)
    except ValueError:
        return {
            "error": ToolErrorCode.VALIDATION_FAILED.value,
            "constraint": ConstraintSource.SERVER.value,
            "message": "ggoid must be an integer",
            "path": ["ggoid"],
        }

    request_data: Dict[str, Any] = {"ggoid": ggoid_int}
    column_list = _parse_columns(columns)
    if column_list:
        request_data["columns"] = column_list
        column_error = _unknown_columns_error(
            "galex/galex_asc_primary_ggoid_request.json",
            column_list,
            "GALEX GR6 GASC",
            'Call get_catalog_columns("galex", "gasc") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("galex/galex_asc_primary_ggoid_request.json", request_data)
    if validation_error:
        return validation_error

    path = f"/astro/data/galex/gr6/gasc/{ggoid_int}"
    column_param = _columns_param(column_list)
    if column_param:
        path = f"{path}/dm/{_path_segment('columns', column_param, safe=',')}"

    result = _request(path, {})
    return _envelope(result, path)


@tool
def galex_gasc_region_query(
    region: str,
    catalog: str = "primary",
    columns: Optional[str] = None,
    limit: Optional[int] = None,
) -> Dict[str, Any]:
    """
    Query the GALEX GR6 GASC over a sky region
    (``GET /astro/data/galex/gr6/gasc/{primary|secondary}/region-query``).

    `region` is a JSON array of 3–100 [ra, dec] pairs in degrees. `catalog`
    selects the primary or secondary source list; they are separate endpoints
    because the secondary rows carry an extra `manflag` column.
    """
    if catalog not in GALEX_ASC_CATALOGS:
        return {
            "error": ToolErrorCode.INVALID_ARGUMENT.value,
            "constraint": ConstraintSource.SERVER.value,
            "field": "catalog",
            "value": catalog,
            "available": list(GALEX_ASC_CATALOGS),
            "message": f"`catalog` must be one of {list(GALEX_ASC_CATALOGS)}.",
        }
    if columns is None:
        columns = DEFAULT_GALEX_GASC_COLUMNS

    vertices, error = _parse_json_argument(
        "region", region, "an array of 3 to 100 [ra, dec] pairs in degrees")
    if error:
        return error
    error = _vertices_error("region", vertices)
    if error:
        return error

    params: Dict[str, Any] = {"region": vertices, "format": "records"}
    if limit is not None:
        params["limit"] = int(limit)

    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list
        column_error = _unknown_columns_error(
            "galex/galex_asc_primary_region_query_request.json",
            column_list,
            "GALEX GR6 GASC",
            'Call get_catalog_columns("galex", "gasc") for the real names.',
        )
        if column_error:
            return column_error

    validation_error = _validate("galex/galex_asc_primary_region_query_request.json", params)
    if validation_error:
        return validation_error

    # The endpoint reads `region` as a JSON string in the query parameter and
    # `columns` as one comma-separated string.
    wire: Dict[str, Any] = {"region": json.dumps(vertices), "format": "records"}
    if limit is not None:
        wire["limit"] = int(limit)
    column_param = _columns_param(column_list)
    if column_param:
        wire["columns"] = column_param

    path = f"/astro/data/galex/gr6/gasc/{catalog}/region-query"
    result = _request(path, wire)
    return _envelope(result, path)


# The dataset/release/catalog combinations the metadata endpoint has a table
# for (short_name2table_name in catalog_metadata.py). Anything else is a 501
# whose body says "a table could not be found", which reads like a server
# fault rather than an unsupported request.
#
# NOTE the spelling: this endpoint calls 2MASS "twomass", while the SciDD
# registry, the catalog query routes and file datasets all call it "2mass".
# The two are not reconciled server-side, so a caller who learned "2mass" from
# list_datasets would get a 501 here. Rather than translate silently — which
# would hide a real inconsistency and mislead anyone reading the tool's output
# — the mismatch is named.
CATALOG_METADATA_TABLES = {
    ("gaia", "dr2", "source_catalog"),
    ("gaia", "edr3", "source_catalog"),
    ("gaia", "dr3", "source_catalog"),
    ("gaia", "dr4", "source_catalog"),
    ("galex", "gr6", "gasc"),
    ("galex", "gr6", "gasc_seccat"),
    ("twomass", "allsky", "psc"),
    ("wise", "allwise", "asc"),
}

DATASET_SPELLING_HERE = {"2mass": "twomass"}


@tool
def catalog_metadata(dataset: str, release: str, catalog: str) -> Dict[str, Any]:
    """
    Which columns of a catalog are indexed
    (``GET /astro/data/{dataset}/{release}/{catalog}/metadata``).

    An indexed column is one worth filtering or sorting on; the rest are
    returned but not searchable at speed. Note this endpoint spells 2MASS
    "twomass" where the rest of the API spells it "2mass".
    """
    preferred = DATASET_SPELLING_HERE.get(dataset)
    if preferred:
        return refusal(
            ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.SERVER,
            field="dataset", value=dataset,
            message=(
                f"This endpoint spells that dataset '{preferred}', not '{dataset}' — "
                "unlike the catalog searches and the SciDD registry, which use "
                f"'{dataset}'. The two spellings are not reconciled server-side. Retry "
                f"with dataset='{preferred}'."
            ))

    request_data = {"dataset": dataset, "release": release, "catalog": catalog}
    validation_error = _validate("shared/catalog_metadata_request.json", request_data)
    if validation_error:
        return validation_error

    if (dataset, release, catalog) not in CATALOG_METADATA_TABLES:
        return refusal(
            ToolErrorCode.INVALID_ARGUMENT, ConstraintSource.SERVER,
            field="catalog", value=f"{dataset}.{release}.{catalog}",
            available=sorted(".".join(entry) for entry in CATALOG_METADATA_TABLES),
            message=(
                f"The metadata endpoint has no table for '{dataset}.{release}.{catalog}'. "
                "Asking anyway returns a 501 whose body reads like a server fault. It "
                f"serves {sorted('.'.join(entry) for entry in CATALOG_METADATA_TABLES)}."
            ))

    path = f"/astro/data/{dataset}/{release}/{catalog}/metadata"
    result = _request(path, {})
    return _envelope(result, path)


def main() -> None:
    raise SystemExit(
        "This is a skeleton. Wire these tool functions into your MCP SDK of choice. "
        "See MCP Service/README.md for the tool contract and design."
    )


if __name__ == "__main__":
    main()
