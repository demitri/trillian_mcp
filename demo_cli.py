#!/usr/bin/env python
"""CLI for testing MCP tool handlers without an MCP client."""

from __future__ import annotations

import argparse
import json
import warnings

from server_skeleton import (
    file_cone_search,
    filename_search,
    gaia_dr3_cone_search,
    gaia_dr3_lookup,
    gaia_dr4_cone_search,
    gaia_dr4_lookup,
    gaia_edr3_cone_search,
    gaia_edr3_lookup,
    file_metadata,
    fits_header_search,
    galex_gasc_lookup,
    galex_gasc_region_query,
    get_catalog_columns,
    get_file_record,
    image_cutout,
    images_containing_point,
    images_in_polygon,
    list_datasets,
    resolve_scidd,
    wise_allwise_cone_search,
    wise_allwise_lookup,
    two_mass_cone_search,
    two_mass_lookup,
)

warnings.filterwarnings("ignore", category=FutureWarning, module=r"jsonschema.*")


def main() -> None:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    two_mass_cone = subparsers.add_parser("two-mass-cone-search")
    two_mass_cone.add_argument("--ra", required=True)
    two_mass_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    two_mass_cone.add_argument("--radius", required=True)
    two_mass_cone.add_argument("--columns")
    two_mass_cone.add_argument("--release", default="allsky")

    two_mass_lookup_cmd = subparsers.add_parser("two-mass-lookup")
    two_mass_lookup_cmd.add_argument("--designation", required=True)
    two_mass_lookup_cmd.add_argument("--columns")
    two_mass_lookup_cmd.add_argument("--release", default="allsky")

    gaia_cone = subparsers.add_parser("gaia-edr3-cone-search")
    gaia_cone.add_argument("--ra", required=True)
    gaia_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    gaia_cone.add_argument("--radius", required=True)
    gaia_cone.add_argument("--columns")

    gaia_lookup_cmd = subparsers.add_parser("gaia-edr3-lookup")
    gaia_lookup_cmd.add_argument("--source-id", required=True)
    gaia_lookup_cmd.add_argument("--columns")

    gaia_dr3_cone = subparsers.add_parser("gaia-dr3-cone-search")
    gaia_dr3_cone.add_argument("--ra", required=True)
    gaia_dr3_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    gaia_dr3_cone.add_argument("--radius", required=True)
    gaia_dr3_cone.add_argument("--columns")

    gaia_dr3_lookup_cmd = subparsers.add_parser("gaia-dr3-lookup")
    gaia_dr3_lookup_cmd.add_argument("--source-id", required=True)
    gaia_dr3_lookup_cmd.add_argument("--columns")

    gaia_dr4_cone = subparsers.add_parser("gaia-dr4-cone-search")
    gaia_dr4_cone.add_argument("--ra", required=True)
    gaia_dr4_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    gaia_dr4_cone.add_argument("--radius", required=True)
    gaia_dr4_cone.add_argument("--columns")
    gaia_dr4_cone.add_argument("--epoch", type=float, choices=[2017.5, 2000.0])

    gaia_dr4_lookup_cmd = subparsers.add_parser("gaia-dr4-lookup")
    gaia_dr4_lookup_cmd.add_argument("--source-id", required=True)
    gaia_dr4_lookup_cmd.add_argument("--columns")

    file_cone = subparsers.add_parser("file-cone-search")
    file_cone.add_argument("--ra", required=True)
    file_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    file_cone.add_argument("--radius", required=True)
    file_cone.add_argument("--datasets")
    file_cone.add_argument("--filename-filter")

    filename_cmd = subparsers.add_parser("filename-search")
    filename_cmd.add_argument("--filename", required=True)
    filename_cmd.add_argument("--matching", choices=["startswith"])
    filename_cmd.add_argument("--uniqueid")
    filename_cmd.add_argument("--dataset", help="2mass | galex | sdss | wise, or dotted dataset.release")
    filename_cmd.add_argument("--limit", type=int)

    resolve_cmd = subparsers.add_parser("resolve-scidd")
    resolve_cmd.add_argument("--scidd", required=True)

    subparsers.add_parser("list-datasets")

    columns_cmd = subparsers.add_parser("catalog-columns")
    columns_cmd.add_argument("--dataset", required=True)
    columns_cmd.add_argument("--catalog", required=True)
    columns_cmd.add_argument("--release")

    point_cmd = subparsers.add_parser("images-containing-point")
    point_cmd.add_argument("--ra", required=True)
    point_cmd.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    point_cmd.add_argument("--datasets")
    point_cmd.add_argument("--channels")
    point_cmd.add_argument("--limit", type=int)

    polygon_cmd = subparsers.add_parser("images-in-polygon")
    polygon_cmd.add_argument("--polygon", required=True, help='JSON, e.g. "[[83.5,22.0],[83.7,22.0],[83.7,22.2]]"')
    polygon_cmd.add_argument("--datasets")
    polygon_cmd.add_argument("--channels")
    polygon_cmd.add_argument("--limit", type=int)

    header_cmd = subparsers.add_parser("fits-header-search")
    header_cmd.add_argument("--keyword")
    header_cmd.add_argument("--keyword-operator")
    header_cmd.add_argument("--value")
    header_cmd.add_argument("--value-operator")
    header_cmd.add_argument("--header-query", help="JSON array of clause objects")
    header_cmd.add_argument("--returned-keywords")
    header_cmd.add_argument("--filename-contains")
    header_cmd.add_argument("--datasets")
    header_cmd.add_argument("--channels")
    header_cmd.add_argument("--limit", type=int)

    cutout_cmd = subparsers.add_parser("image-cutout")
    cutout_cmd.add_argument("--dataset", required=True)
    cutout_cmd.add_argument("--release", required=True)
    cutout_cmd.add_argument("--ra", required=True)
    cutout_cmd.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    cutout_cmd.add_argument("--boxsize", required=True, type=int)
    cutout_cmd.add_argument("--channel")

    metadata_cmd = subparsers.add_parser("file-metadata")
    metadata_cmd.add_argument("--fileid", required=True)

    record_cmd = subparsers.add_parser("file-record")
    record_cmd.add_argument("--dataset", required=True)
    record_cmd.add_argument("--release", required=True)
    record_cmd.add_argument("--filename", required=True)

    wise_lookup = subparsers.add_parser("wise-allwise-lookup")
    wise_lookup.add_argument("--designation", required=True)
    wise_lookup.add_argument("--columns")

    wise_cone = subparsers.add_parser("wise-allwise-cone-search")
    wise_cone.add_argument("--ra", required=True)
    wise_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    wise_cone.add_argument("--radius", required=True)
    wise_cone.add_argument("--columns")
    wise_cone.add_argument("--limit", type=int)

    galex_lookup = subparsers.add_parser("galex-gasc-lookup")
    galex_lookup.add_argument("--ggoid", required=True)
    galex_lookup.add_argument("--columns")

    galex_region = subparsers.add_parser("galex-gasc-region-query")
    galex_region.add_argument("--region", required=True, help='JSON, e.g. "[[10,10],[10,11],[11,11]]"')
    galex_region.add_argument("--catalog", default="primary", choices=["primary", "secondary"])
    galex_region.add_argument("--columns")
    galex_region.add_argument("--limit", type=int)

    args = parser.parse_args()

    if args.command == "two-mass-cone-search":
        result = two_mass_cone_search(args.ra, args.dec, args.radius, columns=args.columns, release=args.release)
    elif args.command == "two-mass-lookup":
        result = two_mass_lookup(args.designation, columns=args.columns, release=args.release)
    elif args.command == "gaia-edr3-cone-search":
        result = gaia_edr3_cone_search(args.ra, args.dec, args.radius, columns=args.columns)
    elif args.command == "gaia-edr3-lookup":
        result = gaia_edr3_lookup(args.source_id, columns=args.columns)
    elif args.command == "gaia-dr3-cone-search":
        result = gaia_dr3_cone_search(args.ra, args.dec, args.radius, columns=args.columns)
    elif args.command == "gaia-dr3-lookup":
        result = gaia_dr3_lookup(args.source_id, columns=args.columns)
    elif args.command == "gaia-dr4-cone-search":
        result = gaia_dr4_cone_search(args.ra, args.dec, args.radius, columns=args.columns, epoch=args.epoch)
    elif args.command == "gaia-dr4-lookup":
        result = gaia_dr4_lookup(args.source_id, columns=args.columns)
    elif args.command == "file-cone-search":
        result = file_cone_search(
            args.ra,
            args.dec,
            args.radius,
            datasets=args.datasets,
            filename_filter=args.filename_filter,
        )
    elif args.command == "filename-search":
        result = filename_search(
            args.filename,
            matching=args.matching,
            uniqueid=args.uniqueid,
            dataset=args.dataset,
            limit=args.limit,
        )
    elif args.command == "resolve-scidd":
        result = resolve_scidd(args.scidd)
    elif args.command == "list-datasets":
        result = list_datasets()
    elif args.command == "catalog-columns":
        result = get_catalog_columns(args.dataset, args.catalog, release=args.release)
    elif args.command == "images-containing-point":
        result = images_containing_point(
            args.ra, args.dec, datasets=args.datasets, channels=args.channels, limit=args.limit
        )
    elif args.command == "images-in-polygon":
        result = images_in_polygon(
            args.polygon, datasets=args.datasets, channels=args.channels, limit=args.limit
        )
    elif args.command == "fits-header-search":
        result = fits_header_search(
            keyword=args.keyword,
            keyword_operator=args.keyword_operator,
            value=args.value,
            value_operator=args.value_operator,
            header_query=args.header_query,
            returned_keywords=args.returned_keywords,
            filename_contains=args.filename_contains,
            datasets=args.datasets,
            channels=args.channels,
            limit=args.limit,
        )
    elif args.command == "image-cutout":
        result = image_cutout(
            args.dataset, args.release, args.ra, args.dec, args.boxsize, channel=args.channel
        )
    elif args.command == "file-metadata":
        result = file_metadata(args.fileid)
    elif args.command == "file-record":
        result = get_file_record(args.dataset, args.release, args.filename)
    elif args.command == "wise-allwise-lookup":
        result = wise_allwise_lookup(args.designation, columns=args.columns)
    elif args.command == "wise-allwise-cone-search":
        result = wise_allwise_cone_search(
            args.ra, args.dec, args.radius, columns=args.columns, limit=args.limit
        )
    elif args.command == "galex-gasc-lookup":
        result = galex_gasc_lookup(args.ggoid, columns=args.columns)
    elif args.command == "galex-gasc-region-query":
        result = galex_gasc_region_query(
            args.region, catalog=args.catalog, columns=args.columns, limit=args.limit
        )
    else:
        raise SystemExit(f"Unknown command: {args.command}")

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
