#!/usr/bin/env python
"""MCP server entrypoint for Trillian tools."""

from __future__ import annotations

import os
import sys

# MCP clients launch this server from an arbitrary working directory, so make
# the import of the sibling module robust to cwd by putting this file's own
# directory on the path.
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mcp.server.fastmcp import FastMCP

from server_skeleton import (
    file_cone_search as file_cone_search_impl,
    filename_search as filename_search_impl,
    gaia_edr3_cone_search as gaia_edr3_cone_search_impl,
    gaia_edr3_lookup as gaia_edr3_lookup_impl,
    two_mass_cone_search as two_mass_cone_search_impl,
    two_mass_lookup as two_mass_lookup_impl,
)


mcp = FastMCP("Trillian MCP Service")


@mcp.tool()
def two_mass_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
) -> dict:
    """Cone search the 2MASS All-Sky catalog. Use strings for ra/dec; include the sign for dec (e.g. -23:20:36). If columns is omitted a useful default set (ra,dec,designation,j_m,h_m,k_m,ph_qual) is returned; pass a comma-separated list to request others."""
    return two_mass_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns)


@mcp.tool()
def two_mass_lookup(designation: str, columns: str | None = None) -> dict:
    """Lookup a single 2MASS source by designation."""
    return two_mass_lookup_impl(designation=designation, columns=columns)


@mcp.tool()
def gaia_edr3_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
) -> dict:
    """Cone search the Gaia EDR3 source catalog. Use strings for ra/dec; include the sign for dec (e.g. -23:20:36). If columns is omitted a useful default set (source_id,ra,dec,parallax,pmra,pmdec,phot_g_mean_mag) is returned; pass a comma-separated list to request others."""
    return gaia_edr3_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns)


@mcp.tool()
def gaia_edr3_lookup(source_id: str, columns: str | None = None) -> dict:
    """Lookup a single Gaia EDR3 source by source_id."""
    return gaia_edr3_lookup_impl(source_id=source_id, columns=columns)


@mcp.tool()
def file_cone_search(
    ra: str,
    dec: str,
    radius: str,
    datasets: str | None = None,
    filename_filter: str | None = None,
) -> dict:
    """Find files that contain images overlapping a sky region. Use strings for ra/dec; include the sign for dec (e.g. -23:20:36)."""
    return file_cone_search_impl(
        ra=ra,
        dec=dec,
        radius=radius,
        datasets=datasets,
        filename_filter=filename_filter,
    )


@mcp.tool()
def filename_search(
    filename: str,
    matching: str | None = None,
    uniqueid: str | None = None,
    dataset: str | None = None,
    limit: int | None = None,
) -> dict:
    """Search the file index by filename. `matching` selects how `filename` is compared: startswith, contains, or endswith (the server's default is an exact-ish match). `uniqueid` disambiguates a filename that occurs in more than one place (e.g. a 2MASS scan id). `dataset` narrows the search and accepts either a dataset name (2mass, galex, sdss, wise) or the dotted dataset.release form (2mass.allsky). Broad searches are expensive: a limit is always applied (default 1000) and reported back as limit_applied."""
    return filename_search_impl(
        filename=filename,
        matching=matching,
        uniqueid=uniqueid,
        dataset=dataset,
        limit=limit,
    )


if __name__ == "__main__":
    mcp.run()
