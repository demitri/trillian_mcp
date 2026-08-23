#!/usr/bin/env python
"""Skeleton MCP service for Trillian tool calls."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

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

# The filename-search endpoint reads its whole result set into memory before
# limiting it; broad prefix searches have OOM-killed the server's single worker.
# Every filename search therefore carries a limit, and the applied value is
# reported back to the caller (never a silent truncation).
DEFAULT_FILENAME_SEARCH_LIMIT = 1000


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
    if not columns:
        return None
    return [item.strip() for item in columns.split(",") if item.strip()]


def _columns_param(columns: Optional[list[str]]) -> Optional[str]:
    if not columns:
        return None
    return ",".join(columns)

def _parse_ra(value: str | float | int) -> float:
    if isinstance(value, (int, float)):
        return float(value)

    raw = _normalize_angle_string(str(value))
    lowered = raw.lower()

    has_unit = any(token in lowered for token in ["deg", "d", "hour", "hr", "hrs", "h"])
    is_sexagesimal = ":" in lowered

    if is_sexagesimal and not has_unit:
        raise AmbiguousUnitError("ra", raw, "Is RA in hours or degrees?")

    if any(token in lowered for token in ["hour", "hr", "hrs", "h"]):
        return Angle(raw, unit=u.hourangle).degree

    return Angle(raw, unit=u.deg).degree


def _parse_dec(value: str | float | int) -> float:
    if isinstance(value, (int, float)):
        return float(value)

    raw = _normalize_angle_string(str(value))
    lowered = raw.lower()

    if any(token in lowered for token in ["hour", "hr", "hrs", "h"]):
        raise AmbiguousUnitError("dec", raw, "Declination must be in degrees, not hours.")

    unit = u.deg if any(token in lowered for token in ["deg", "d"]) else u.deg
    return Angle(raw, unit=unit).degree


def _radius_to_arcsec(value: str | float | int, default_unit: u.Unit) -> float:
    if isinstance(value, (int, float)):
        return Angle(value, unit=default_unit).arcsec

    raw = _normalize_angle_string(str(value))
    if _is_number_string(raw):
        return Angle(float(raw), unit=default_unit).arcsec

    return Angle(raw).arcsec


def _radius_for_file_cone_search(value: str | float | int, default_unit: u.Unit) -> float | str:
    if isinstance(value, (int, float)):
        return Angle(value, unit=default_unit).degree

    raw = _normalize_angle_string(str(value))
    lowered = raw.lower()

    if "arcmin" in lowered or "'" in lowered:
        arcmin = Angle(raw).arcmin
        return f"{_format_unit_value(arcmin)}'"

    if "arcsec" in lowered or '"' in lowered:
        arcsec = Angle(raw).arcsec
        return f"{_format_unit_value(arcsec)}\""

    if _is_number_string(raw):
        return Angle(float(raw), unit=default_unit).degree

    return Angle(raw).degree


def _validate(schema_relative_path: str, data: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    try:
        validate(instance=data, schema=_load_schema(schema_relative_path))
    except ValidationError as exc:
        return {
            "error": "validation_failed",
            "message": exc.message,
            "path": list(exc.path),
        }
    return None


def _radius_too_large_error(radius_arcsec: float) -> Optional[Dict[str, Any]]:
    '''Return a structured error if the requested cone radius exceeds the catalog maximum, else None.'''
    if radius_arcsec > CATALOG_CONE_MAX_RADIUS_ARCSEC:
        return {
            "error": "radius_too_large",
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


def _request(path: str, params: Dict[str, Any]) -> ToolResult:
    url = f"{TRILLIAN_BASE_URL}{path}"
    resp = requests.get(url, params=params, timeout=TRILLIAN_TIMEOUT_S)
    try:
        payload = resp.json()
    except Exception:
        payload = {"error": "non_json_response", "text": resp.text[:4000]}
    return ToolResult(status=resp.status_code, data=payload)


def two_mass_cone_search(ra: str, dec: str, radius: str, columns: Optional[str] = None) -> Dict[str, Any]:
    if columns is None:
        columns = DEFAULT_TWOMASS_COLUMNS
    try:
        ra_deg = _parse_ra(ra)
        dec_deg = _parse_dec(dec)
        radius_arcsec = _radius_to_arcsec(radius, default_unit=u.arcsec)
    except AmbiguousUnitError as exc:
        return {"error": "ambiguous_units", "field": exc.field, "value": exc.value, "question": exc.question}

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

    validation_error = _validate("2mass/twomass_query_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    if column_param:
        params["columns"] = column_param

    result = _request("/astro/data/2mass/allsky/query", params)
    return {"status": result.status, "data": result.data}


def two_mass_lookup(designation: str, columns: Optional[str] = None) -> Dict[str, Any]:
    # The 2MASS All-Sky release is implied by the endpoint path below
    # (/astro/data/2mass/allsky/...); the designation request schema requires
    # "release", so supply it here for validation to mirror what the API sees.
    params: Dict[str, Any] = {"release": "allsky", "designation": designation}

    column_list = _parse_columns(columns)
    if column_list:
        params["columns"] = column_list

    validation_error = _validate("2mass/twomass_designation_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    path = f"/astro/data/2mass/allsky/{designation}"
    if column_param:
        path = f"{path}/dm/{column_param}"

    result = _request(path, {})
    return {"status": result.status, "data": result.data}


def gaia_edr3_cone_search(ra: str, dec: str, radius: str, columns: Optional[str] = None) -> Dict[str, Any]:
    if columns is None:
        columns = DEFAULT_GAIA_COLUMNS
    try:
        ra_deg = _parse_ra(ra)
        dec_deg = _parse_dec(dec)
        radius_arcsec = _radius_to_arcsec(radius, default_unit=u.arcsec)
    except AmbiguousUnitError as exc:
        return {"error": "ambiguous_units", "field": exc.field, "value": exc.value, "question": exc.question}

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

    validation_error = _validate("gaia/edr3/gaia_edr3_cone_search_request.json", params)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    if column_param:
        params["columns"] = column_param

    result = _request("/astro/data/gaia/edr3/source_catalog/cone-search", params)
    return {"status": result.status, "data": result.data}


def gaia_edr3_lookup(source_id: str, columns: Optional[str] = None) -> Dict[str, Any]:
    try:
        source_id_int = int(source_id)
    except ValueError:
        return {
            "error": "validation_failed",
            "message": "source_id must be an integer",
            "path": ["source_id"],
        }

    request_data: Dict[str, Any] = {"release": "edr3", "source_id": source_id_int}
    column_list = _parse_columns(columns)
    if column_list:
        request_data["columns"] = column_list

    validation_error = _validate("gaia/edr3/gaia_edr3_source_id_request.json", request_data)
    if validation_error:
        return validation_error

    column_param = _columns_param(column_list)
    path = f"/astro/data/gaia/edr3/{source_id_int}"
    if column_param:
        path = f"{path}/dm/{column_param}"

    result = _request(path, {})
    return {"status": result.status, "data": result.data}


def file_cone_search(
    ra: str,
    dec: str,
    radius: str,
    datasets: Optional[str] = None,
    filename_filter: Optional[str] = None,
) -> Dict[str, Any]:
    try:
        ra_deg = _parse_ra(ra)
        dec_deg = _parse_dec(dec)
    except AmbiguousUnitError as exc:
        return {"error": "ambiguous_units", "field": exc.field, "value": exc.value, "question": exc.question}

    radius_value = _radius_for_file_cone_search(radius, default_unit=u.deg)

    params: Dict[str, Any] = {"ra": ra_deg, "dec": dec_deg, "radius": radius_value}
    if datasets:
        params["datasets"] = [x.strip() for x in datasets.split(",") if x.strip()]
    if filename_filter:
        params["filename-filter"] = filename_filter

    validation_error = _validate("file_cone_search/file_cone_search_request.json", params)
    if validation_error:
        return validation_error

    result = _request("/astro/data/file-cone-search", params)
    return {"status": result.status, "data": result.data}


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

    A ``limit`` is always sent (default ``DEFAULT_FILENAME_SEARCH_LIMIT``).
    The server fetches the full result set into memory before applying a limit
    and has been OOM-killed by broad prefix searches, so an unbounded search is
    not offered. The applied limit is reported back in ``limit_applied`` and a
    result set that reaches it is flagged ``truncated`` — the cap is visible to
    the caller, never a silent truncation.
    """
    params: Dict[str, Any] = {"filename": filename}

    if matching:
        params["matching"] = matching
    if uniqueid:
        params["uniqueid"] = uniqueid
    if dataset:
        # mirror the server's own splitting of "dataset.release" (see
        # FilenameSearchResource.coerce_datatypes)
        pieces = dataset.split(".")
        params["dataset"] = pieces[0]
        if len(pieces) > 1:
            params["release"] = pieces[1]

    applied_limit = DEFAULT_FILENAME_SEARCH_LIMIT if limit is None else int(limit)
    params["limit"] = applied_limit

    validation_error = _validate("files/filename_search_request.json", params)
    if validation_error:
        return validation_error

    result = _request("/astro/data/filename-search", params)
    payload: Dict[str, Any] = {
        "status": result.status,
        "data": result.data,
        "limit_applied": applied_limit,
    }
    if isinstance(result.data, list) and len(result.data) >= applied_limit:
        payload["truncated"] = True
        payload["note"] = (
            f"Exactly {applied_limit} records were returned, which is the requested "
            "limit: there are probably more matches. Narrow the filename or raise "
            "`limit` (large limits are slow and memory-hungry on the server)."
        )
    return payload


def main() -> None:
    raise SystemExit(
        "This is a skeleton. Wire these tool functions into your MCP SDK of choice. "
        "See MCP Service/README.md for the tool contract and design."
    )


if __name__ == "__main__":
    main()
