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
    catalog_metadata as catalog_metadata_impl,
    file_metadata as file_metadata_impl,
    filename_search as filename_search_impl,
    fits_header_search as fits_header_search_impl,
    gaia_dr3_cone_search as gaia_dr3_cone_search_impl,
    gaia_dr3_lookup as gaia_dr3_lookup_impl,
    gaia_dr4_cone_search as gaia_dr4_cone_search_impl,
    gaia_dr4_lookup as gaia_dr4_lookup_impl,
    gaia_edr3_cone_search as gaia_edr3_cone_search_impl,
    gaia_edr3_lookup as gaia_edr3_lookup_impl,
    galex_gasc_lookup as galex_gasc_lookup_impl,
    galex_gasc_region_query as galex_gasc_region_query_impl,
    get_catalog_columns as get_catalog_columns_impl,
    get_file_record as get_file_record_impl,
    image_cutout as image_cutout_impl,
    images_containing_point as images_containing_point_impl,
    images_in_polygon as images_in_polygon_impl,
    list_datasets as list_datasets_impl,
    resolve_scidd as resolve_scidd_impl,
    two_mass_cone_search as two_mass_cone_search_impl,
    two_mass_lookup as two_mass_lookup_impl,
    wise_allwise_cone_search as wise_allwise_cone_search_impl,
    wise_allwise_lookup as wise_allwise_lookup_impl,
)


mcp = FastMCP("Trillian MCP Service")


# ---------------------------------------------------------------------------
# SciDD 1.0 — these three need a server running the `scidd-1.0-alignment`
# branch (set TRILLIAN_BASE_URL). Against api.trillianverse.org they return a
# structured endpoint_unavailable error saying so.
# ---------------------------------------------------------------------------

@mcp.tool()
def resolve_scidd(scidd: str) -> dict:
    """Resolve a SciDD identifier (e.g. scidd:/astro/data/2mass/allsky/aJ_asky_980420n_s055_0001.fits) to its retrieval URLs, size, checksum, dataset/release and sky position. This is the authoritative way to turn an identifier returned by file_cone_search or filename_search into something downloadable — never construct an archive URL by hand. A null sha256 is expected for much of the archive and comes with a note explaining why."""
    return resolve_scidd_impl(scidd=scidd)


@mcp.tool()
def list_datasets() -> dict:
    """List the datasets Trillian knows: their releases (and whether each is frozen), whether their file identifiers need a disambiguator segment, and the catalogs registered for each. Call this before guessing a dataset, release or catalog name."""
    return list_datasets_impl()


@mcp.tool()
def get_catalog_columns(dataset: str, catalog: str, release: str | None = None) -> dict:
    """List a catalog's column names and types, e.g. get_catalog_columns("gaia", "source", release="edr3") or ("2mass", "psc") or ("wise", "asc") or ("galex", "gasc"). Use this instead of guessing a column name for the `columns` argument of a catalog search."""
    return get_catalog_columns_impl(dataset=dataset, catalog=catalog, release=release)


@mcp.tool()
def two_mass_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
    release: str = "allsky",
) -> dict:
    """Cone search the 2MASS point source catalog. Use strings for ra/dec; include the sign for dec (e.g. -23:20:36). If columns is omitted a useful default set (ra,dec,designation,j_m,h_m,k_m,ph_qual) is returned; pass a comma-separated list to request others. `release` defaults to allsky, which is the only 2MASS release Trillian indexes."""
    return two_mass_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns, release=release)


@mcp.tool()
def two_mass_lookup(designation: str, columns: str | None = None, release: str = "allsky") -> dict:
    """Lookup a single 2MASS source by designation. `release` defaults to allsky, which is the only 2MASS release Trillian indexes."""
    return two_mass_lookup_impl(designation=designation, columns=columns, release=release)


@mcp.tool()
def gaia_dr3_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
) -> dict:
    """Cone search the Gaia DR3 source catalog. Use strings for ra/dec; include the sign for dec (e.g. -23:20:36). If columns is omitted a useful default set (source_id,ra,dec,parallax,pmra,pmdec,phot_g_mean_mag) is returned; pass a comma-separated list to request others."""
    return gaia_dr3_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns)


@mcp.tool()
def gaia_dr3_lookup(source_id: str, columns: str | None = None) -> dict:
    """Lookup a single Gaia DR3 source by source_id."""
    return gaia_dr3_lookup_impl(source_id=source_id, columns=columns)


@mcp.tool()
def gaia_dr4_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
    epoch: float | None = None,
) -> dict:
    """Cone search the Gaia DR4 source catalog. Use strings for ra/dec; include the sign for dec (e.g. -23:20:36). If columns is omitted a useful default set (source_id,ra,dec,parallax,pmra,pmdec,phot_g_mean_mag) is returned; pass a comma-separated list to request others. epoch is 2017.5 (the catalog epoch, the default) or 2000.0 (J2000 positions, ra_j2000/dec_j2000); it chooses which positions the cone is searched on."""
    return gaia_dr4_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns, epoch=epoch)


@mcp.tool()
def gaia_dr4_lookup(source_id: str, columns: str | None = None) -> dict:
    """Lookup a single Gaia DR4 source by source_id."""
    return gaia_dr4_lookup_impl(source_id=source_id, columns=columns)


@mcp.tool()
def gaia_edr3_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
) -> dict:
    """RETIRED: the Gaia EDR3 table was dropped from the server. Always returns a catalog_retired error naming gaia_dr3_cone_search, the replacement; sends no request."""
    return gaia_edr3_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns)


@mcp.tool()
def gaia_edr3_lookup(source_id: str, columns: str | None = None) -> dict:
    """RETIRED: the Gaia EDR3 table was dropped from the server. Always returns a catalog_retired error naming gaia_dr3_lookup, the replacement; sends no request."""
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
    """Search the file index by filename. Every search needs a `dataset`, plus either at least 16 characters of the filename that are not '_' and not a compression extension, or a 2MASS `uniqueid`: the endpoint matches on a prefix and loads every match into memory before applying any limit, so broader searches are refused. `dataset` accepts a dataset name (2mass, galex, sdss, wise) or the dotted dataset.release form (2mass.allsky); give the dotted form to restrict to one release. `matching` selects how `filename` is compared; only 'startswith' is offered (and is the default), because 'contains' and 'endswith' cannot be bounded by this endpoint and have taken the server down. `uniqueid` disambiguates a 2MASS filename that occurs in more than one place and is of the form yyyymmdd.hemisphere.scan (e.g. 19980420.n.55); it requires dataset='2mass'. A limit is always applied (default 1000) and reported back as limit_applied."""
    return filename_search_impl(
        filename=filename,
        matching=matching,
        uniqueid=uniqueid,
        dataset=dataset,
        limit=limit,
    )



# ---------------------------------------------------------------------------
# Images and files
# ---------------------------------------------------------------------------

@mcp.tool()
def images_containing_point(
    ra: str,
    dec: str,
    datasets: str | None = None,
    channels: str | None = None,
    limit: int | None = None,
) -> dict:
    """Find images whose footprint contains a sky position — "which exposures actually cover this star?". Unlike file_cone_search (a radial search around a position) this tests containment in the image footprint. `datasets` and `channels` are comma-separated (e.g. datasets="galex.gr6,wise.allwise", channels="galex.nuv"). Use strings for ra/dec; include the sign for dec."""
    return images_containing_point_impl(ra=ra, dec=dec, datasets=datasets, channels=channels, limit=limit)


@mcp.tool()
def images_in_polygon(
    polygon: str,
    datasets: str | None = None,
    channels: str | None = None,
    limit: int | None = None,
) -> dict:
    """Find images overlapping an arbitrary sky polygon. `polygon` is a JSON array of at least three [ra, dec] pairs in degrees, e.g. [[83.5,22.0],[83.7,22.0],[83.7,22.2],[83.5,22.2]]. `datasets` and `channels` are comma-separated."""
    return images_in_polygon_impl(polygon=polygon, datasets=datasets, channels=channels, limit=limit)


@mcp.tool()
def fits_header_search(
    keyword: str | None = None,
    keyword_operator: str | None = None,
    value: str | None = None,
    value_operator: str | None = None,
    header_query: str | None = None,
    returned_keywords: str | None = None,
    filename_contains: str | None = None,
    datasets: str | None = None,
    channels: str | None = None,
    limit: int | None = None,
) -> dict:
    """Search the indexed FITS headers by value. Simple form: value="SDSS 2.5-M", value_operator="is". Text comparisons are is/contains/starts with/ends with; numeric comparisons are equals/greater than/less than and require a numeric value. Multi-clause form: header_query as a JSON array, e.g. [{"value":100,"value_operator":"greater than"}]. Narrow with datasets, channels or filename_contains; `returned_keywords` is a comma-separated list of header keywords to return. Restricting to a named `keyword` is currently rejected by the server's own request schema and returns an error explaining that."""
    return fits_header_search_impl(
        keyword=keyword,
        keyword_operator=keyword_operator,
        value=value,
        value_operator=value_operator,
        header_query=header_query,
        returned_keywords=returned_keywords,
        filename_contains=filename_contains,
        datasets=datasets,
        channels=channels,
        limit=limit,
    )


@mcp.tool()
def image_cutout(
    dataset: str,
    release: str,
    ra: str,
    dec: str,
    boxsize: int,
    channel: str | None = None,
) -> dict:
    """Request a square image cutout around a sky position. `boxsize` is in pixels (3-500). Supported: galex/gr6 and galex/gr7 (channel fuv or nuv), sdss/dr9, wise/allwise. Returns the SciDDs of the HDUs containing the position; pass one to resolve_scidd for a retrieval URL."""
    return image_cutout_impl(dataset=dataset, release=release, ra=ra, dec=dec, boxsize=boxsize, channel=channel)


@mcp.tool()
def catalog_metadata(dataset: str, release: str, catalog: str) -> dict:
    """Which columns of a catalog are indexed — the ones worth filtering or sorting on. Supported: gaia/dr2/source_catalog, gaia/edr3/source_catalog, gaia/dr3/source_catalog, gaia/dr4/source_catalog, galex/gr6/gasc, galex/gr6/gasc_seccat, twomass/allsky/psc, wise/allwise/asc. Note this endpoint spells 2MASS "twomass" where the rest of the API spells it "2mass"."""
    return catalog_metadata_impl(dataset=dataset, release=release, catalog=catalog)


@mcp.tool()
def file_metadata(fileid: str) -> dict:
    """Metadata for one indexed file by name: filename, retrieval URL, size, dataset and release."""
    return file_metadata_impl(fileid=fileid)


@mcp.tool()
def get_file_record(dataset: str, release: str, filename: str) -> dict:
    """The file record for one file in a dataset release: filename, retrieval URL, uncompressed size and stored sha256. Supported: galex/gr6, galex/gr7, wise/allsky. The filename is matched as a prefix, so a holding stored as name.fits.gz is found from "name.fits"."""
    return get_file_record_impl(dataset=dataset, release=release, filename=filename)



# ---------------------------------------------------------------------------
# Further catalogs
# ---------------------------------------------------------------------------

@mcp.tool()
def wise_allwise_lookup(designation: str, columns: str | None = None) -> dict:
    """Look up a single WISE AllWISE source by designation, e.g. J234939.38-430146.9. Default columns: designation,ra,dec,w1mpro,w2mpro,w3mpro,w4mpro."""
    return wise_allwise_lookup_impl(designation=designation, columns=columns)


@mcp.tool()
def wise_allwise_cone_search(
    ra: str,
    dec: str,
    radius: str,
    columns: str | None = None,
    limit: int | None = None,
) -> dict:
    """Cone search the WISE AllWISE source catalog (mid-infrared, W1-W4). Use strings for ra/dec; include the sign for dec. Default columns: designation,ra,dec,w1mpro,w2mpro,w3mpro,w4mpro."""
    return wise_allwise_cone_search_impl(ra=ra, dec=dec, radius=radius, columns=columns, limit=limit)


@mcp.tool()
def galex_gasc_lookup(ggoid: str, columns: str | None = None) -> dict:
    """Look up a single GALEX All-Sky Survey Catalog (GASC, GR6) source by ggoid. Default columns: ggoid,ra,dec,mag_nuv,mag_fuv,e_bv."""
    return galex_gasc_lookup_impl(ggoid=ggoid, columns=columns)


@mcp.tool()
def galex_gasc_region_query(
    region: str,
    catalog: str = "primary",
    columns: str | None = None,
    limit: int | None = None,
) -> dict:
    """Query the GALEX GR6 GASC (ultraviolet) over a sky region. `region` is a JSON array of 3 to 100 [ra, dec] pairs in degrees. `catalog` is primary or secondary — separate source lists, the secondary rows carrying an extra manflag column."""
    return galex_gasc_region_query_impl(region=region, catalog=catalog, columns=columns, limit=limit)


if __name__ == "__main__":
    mcp.run()
