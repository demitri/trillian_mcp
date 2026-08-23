#!/usr/bin/env python
"""CLI for testing MCP tool handlers without an MCP client."""

from __future__ import annotations

import argparse
import json
import warnings

from server_skeleton import (
    file_cone_search,
    filename_search,
    gaia_edr3_cone_search,
    gaia_edr3_lookup,
    get_catalog_columns,
    list_datasets,
    resolve_scidd,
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

    two_mass_lookup_cmd = subparsers.add_parser("two-mass-lookup")
    two_mass_lookup_cmd.add_argument("--designation", required=True)
    two_mass_lookup_cmd.add_argument("--columns")

    gaia_cone = subparsers.add_parser("gaia-edr3-cone-search")
    gaia_cone.add_argument("--ra", required=True)
    gaia_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    gaia_cone.add_argument("--radius", required=True)
    gaia_cone.add_argument("--columns")

    gaia_lookup_cmd = subparsers.add_parser("gaia-edr3-lookup")
    gaia_lookup_cmd.add_argument("--source-id", required=True)
    gaia_lookup_cmd.add_argument("--columns")

    file_cone = subparsers.add_parser("file-cone-search")
    file_cone.add_argument("--ra", required=True)
    file_cone.add_argument("--dec", required=True, help="Use --dec=-23:20:36 to avoid flag parsing.")
    file_cone.add_argument("--radius", required=True)
    file_cone.add_argument("--datasets")
    file_cone.add_argument("--filename-filter")

    filename_cmd = subparsers.add_parser("filename-search")
    filename_cmd.add_argument("--filename", required=True)
    filename_cmd.add_argument("--matching", choices=["startswith", "contains", "endswith"])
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

    args = parser.parse_args()

    if args.command == "two-mass-cone-search":
        result = two_mass_cone_search(args.ra, args.dec, args.radius, columns=args.columns)
    elif args.command == "two-mass-lookup":
        result = two_mass_lookup(args.designation, columns=args.columns)
    elif args.command == "gaia-edr3-cone-search":
        result = gaia_edr3_cone_search(args.ra, args.dec, args.radius, columns=args.columns)
    elif args.command == "gaia-edr3-lookup":
        result = gaia_edr3_lookup(args.source_id, columns=args.columns)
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
    else:
        raise SystemExit(f"Unknown command: {args.command}")

    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
