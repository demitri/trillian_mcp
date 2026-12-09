# Trillian MCP

Ask an AI about the sky. This is a [Model Context Protocol](https://modelcontextprotocol.io)
server for [Trillian](https://api.trillianverse.org), a platform for discovery
and analysis across large, multi-archive astronomical datasets. Connect it to
Claude (or any MCP client) and plain questions become live queries against
real survey data — catalogs and image holdings, ultraviolet through infrared.

The demos below are replays of real sessions; every number and identifier is a
genuine response from the live API.

## A real session: finding the Crab Pulsar

One question — *"What do we know about the sky at the Crab Nebula?"* — and the
model, given only the six catalog and file tools this server started with
(the tool list has since grown; the session is unedited), identifies the Crab Pulsar's optical
counterpart in Gaia by matching its proper motion to the literature value,
then diagnoses the invisible synchrotron nebula from corrupted 2MASS
photometry flags. This is the unedited output of an actual session
([full transcript](transcripts/crab-pulsar-session.txt)):

![A real session: finding the Crab Pulsar](demos/svg/crab-pulsar.svg)

## Which images cover this spot?

One query, three archives, ultraviolet through infrared — every file addressed
by a stable [SciDD](https://api.trillianverse.org) identifier that resolves to
its home archive:

![File cone search across datasets](demos/svg/which-images.svg)

## It will not guess your units

Sexagesimal coordinates without units are ambiguous, and a wrong guess is a
wrong field on the sky. The server returns a structured question instead of an
assumption — the model relays it, the user decides:

![Ambiguous units are questioned, not guessed](demos/svg/wont-guess.svg)

## Tools

### Catalogs

| Tool | What it does |
|---|---|
| `gaia_dr3_cone_search` | Cone search the Gaia DR3 source catalog |
| `gaia_dr3_lookup` | Look up a single Gaia DR3 source by `source_id` |
| `gaia_dr4_cone_search` | Cone search the Gaia DR4 source catalog, on J2017.5 or J2000.0 positions (`epoch`) |
| `gaia_dr4_lookup` | Look up a single Gaia DR4 source by `source_id` |
| `gaia_edr3_cone_search` | Retired: returns a `catalog_retired` error naming `gaia_dr3_cone_search` † |
| `gaia_edr3_lookup` | Retired: returns a `catalog_retired` error naming `gaia_dr3_lookup` † |
| `two_mass_cone_search` | Cone search the 2MASS point source catalog |
| `two_mass_lookup` | Look up a single 2MASS source by designation |
| `wise_allwise_cone_search` | Cone search the WISE AllWISE source catalog |
| `wise_allwise_lookup` | Look up a single AllWISE source by designation |
| `galex_gasc_region_query` | Query the GALEX GR6 GASC over a sky region |
| `galex_gasc_lookup` | Look up a single GALEX GASC source by `ggoid` |

### Images and files

| Tool | What it does |
|---|---|
| `file_cone_search` | Find image files overlapping a sky region, across datasets |
| `images_containing_point` | Find images whose footprint *contains* a position |
| `images_in_polygon` | Find images overlapping an arbitrary sky polygon |
| `fits_header_search` | Search the indexed FITS headers by value |
| `image_cutout` | Request a square cutout around a position |
| `filename_search` | Find files by filename |
| `file_metadata` | Metadata for one indexed file by name |
| `get_file_record` | The file record for one file in a dataset release |

### SciDD 1.0 — requires a branch server (see below)

| Tool | What it does |
|---|---|
| `resolve_scidd` | Resolve a SciDD identifier to retrieval URLs, size, checksum, position |
| `list_datasets` | The registered datasets, releases (with frozen flags) and catalogs |
| `get_catalog_columns` | A catalog's real column names and types |

† The Gaia EDR3 table was dropped from the server; the two EDR3 tools stay
registered so a call gets a pointer to DR3, and send no request. No DR2 tools
are offered: DR2's future is undecided and there is no sense building a
surface for a catalog that may go away.

Coordinates accept astronomer-friendly strings (`83.633d`, `05h34m32s`,
`-23:20:36`); inputs are normalized and validated against JSON schemas before
any request reaches the API. Ambiguous input produces a structured
clarification error rather than a guess.

Catalog searches always send an explicit column list — a default set when the
caller names none — because the API otherwise runs `SELECT *`, which the
strict response schemas reject. Column names are checked before the request
goes out, and an unknown one comes back with close matches and a pointer to
`get_catalog_columns` instead of the server's enum of up to 298 names.

The datasets exposed here — Gaia, 2MASS, WISE, GALEX, and image holdings
across those archives — are a demonstration slice of the platform's index, not
its full extent.

## Pointing at a server

`TRILLIAN_BASE_URL` selects the server (default `https://api.trillianverse.org`);
`TRILLIAN_TIMEOUT_S` sets the per-request timeout.

**`resolve_scidd`, `list_datasets` and `get_catalog_columns` need a server
running the `scidd-1.0-alignment` branch.** `GET /resolve` and `GET /registry`
do not exist on the deployed api.trillianverse.org. Against it, those three
tools return a structured `endpoint_unavailable` error naming the branch
rather than a bare 404. To use them, run that branch locally and point this
service at it:

```sh
# in the server's application_root
gunicorn --bind 127.0.0.1:8001 --workers 1 trillian_api.app:app
```

```sh
export TRILLIAN_BASE_URL=http://localhost:8001
```

Everything else works against the public API as-is.

### Telling "unreachable" from "not implemented"

Three outcomes are distinguished, because they call for different responses:

| Result | Means | What to do |
|---|---|---|
| `request_failed` | No HTTP response at all — DNS, TLS, timeout, refused. Names the URL and the underlying exception. | The server is down or unreachable. Nothing about the request is wrong. |
| `endpoint_unavailable` | The server answered, but has no such route. | This build lacks the endpoint; for `/resolve` and `/registry`, point `TRILLIAN_BASE_URL` at the branch server. |
| `non_json_response` | Something answered, but not with JSON. | Likely a proxy or error page in front of the API; the body is returned verbatim. |
| `more_results_unknown` | A search route answered without a usable `X-Trillian-More-Results` header. | Whether the result was truncated is unknown; do not treat it as complete. |

A server being down therefore never reads as "this endpoint does not exist",
and vice versa.

> **Live verification pending (2026-08-23).** `api.trillianverse.org` was
> unreachable — connection timeouts — while this work was written, following
> overnight maintenance. The live test suite skipped itself as designed and
> every claim here rests on the offline suite, which covers argument handling,
> client-side bounds, schema validation and the exact request each tool would
> send. The tools' behaviour against a live server has not been re-confirmed.
>
> The service will not come back on its own — it needs restarting by hand on
> the MSU host. Once it is up, `python3 demo_tests.py` runs the live suite
> (and skips it, with the reason, if the server still does not answer).

## Known server-side limitations

These are defects in the API server, not in this service. Each is reported by
the tool that hits it, with an explanation, rather than surfacing as a bare
404 or a validation error that blames the caller:

- **FITS header search by keyword is impossible.** The server's
  `hdu_header_search_request.json` has overlapping nested `oneOf` branches, so
  any clause naming a `keyword` matches more than one branch and fails
  validation — on the server as much as here. Only value-only clauses work.
- **2MASS cutouts are unreachable.** The cutout request schema spells the
  dataset `twomass` while the server's own maximum-radius table is keyed
  `2mass`, so one spelling fails validation and the other 404s.
- **`GET /astro/data/{dataset}/{release}/files` cannot answer.** It reads
  `request.context.post_body`, which nothing sets since the JSON-translator
  middleware is disabled, so the request raises before reaching the database.
  No tool is offered over it; `get_file_record` covers the per-file case.
- **`filename-search` cannot be bounded by its `limit`.** The endpoint
  deliberately omits the SQL `LIMIT` ("adding a LIMIT BY clause is
  significantly slowing down the query"), calls `fetchall()`, and slices
  afterwards — so `limit` bounds the response, not the server's work, and
  broad searches have OOM-killed its single worker. `filename_search` still
  always sends a limit and reports it as `limit_applied`, because bounding the
  response is worth doing. But no client-side rule can bound the server's
  work, so `filename_search` does not offer `matching="contains"` or
  `"endswith"` at all — neither can be anchored, so the endpoint examines every
  indexed file and materializes every match, which stays true even inside a
  single multi-million-row dataset. What remains is prefix matching (the
  endpoint's default, so omitting `matching` is *not* an exact match), admitted
  only with a `dataset` and at least 16 characters of the name. That length is
  a heuristic and cannot be made sound — a long shared family prefix still
  matches a whole survey — so treat this endpoint as a standing availability
  risk until it limits its own query.
- **`filename-search` ignores a `release` parameter.** It derives the release
  only by splitting the `dataset` value, so `dataset=galex&release=gr6`
  searches every GALEX release. `filename_search` sends the dotted
  `dataset=galex.gr6` form for that reason.
- **`filename-search` errors on a `uniqueid` with no `dataset`**, and
  implements the lookup for 2MASS only. Both are checked before the request.
- **`images-containing-point` silently clamps** any `limit` above 5000. The
  tool refuses a larger one rather than let the caller believe it got what it
  asked for.
- **The polygon request schemas do not constrain vertices.** Both
  `images_in_polygon_request.json` and the GALEX region schema put
  `minItems`/`maxItems` on the *number* inside a vertex rather than on the
  vertex array, so `[[1], [2, 3, 4]]` validates. The tools check vertex shape
  and celestial ranges themselves.

## Installation

Requires Python ≥ 3.10.

```sh
git clone https://github.com/demitri/trillian_mcp.git
cd trillian_mcp
pip install -r requirements.txt
```

Register with Claude Code:

```sh
claude mcp add trillian -- python3 /path/to/trillian_mcp/server.py
```

or add to any MCP client's server configuration:

```json
{
  "mcpServers": {
    "trillian": {
      "command": "python3",
      "args": ["/path/to/trillian_mcp/server.py"]
    }
  }
}
```

Then ask about the sky.

## Trying it without an MCP client

```sh
python3 demo_cli.py gaia-dr3-cone-search --ra "83.633d" --dec="+22.0145d" --radius "3m"
python3 demo_cli.py gaia-dr4-cone-search --ra "83.633d" --dec="+22.0145d" --radius "3m" --epoch 2000.0
python3 demo_cli.py --help    # one subcommand per tool

python3 demo_tests.py           # offline checks, plus live ones if the server answers
python3 demo_tests.py --offline # never touches the network
```

The offline suite swaps out the HTTP layer and asserts the request each tool
*would* send, together with the structured error each bad input produces. It
also checks that the implementations, the MCP registrations and `tools.json`
name the same tools with the same arguments, so the three cannot drift apart.
The live suite runs only if `TRILLIAN_BASE_URL` answers, and stays gentle:
small radii, explicit small limits, no broad filename searches.

## Repository notes

**Vendored schemas.** `schemas/` holds copies of the API server's request
schemas, so validation happens before a request is sent. They are copies, and
copies drift: when the server's schemas change, these need re-copying.

They were taken verbatim from the server's `scidd-1.0-alignment` **working
tree**, not from a commit — the server's `schema/` directory has ~40
uncommitted files there, an in-progress draft-07 → 2020-12 migration belonging
to another effort. The six schemas this repository already carried are byte-
identical to those same working-tree files, so the newly added ones match
their neighbours; but a reader should know that none of them corresponds to a
committed state of the server, and that the deployed API may still be
validating against the older committed versions. Re-copy once that migration
lands.

**Two copies of this service exist.** This public repository is an export of
`trillian_api_server`'s `MCP Service/` directory, and that in-server copy has
newer uncommitted work of its own (default columns, radius bounds,
cwd-independent imports). The two need reconciling; this branch does not
attempt it and changed nothing in the server tree.

## About Trillian

Trillian organizes astronomical data spatially rather than by mission or
archive: one interface over files that remain distributed across their home
archives (MAST, IPAC, and others), backed by a metadata index of tens of
millions of files. Its development has been supported by a NASA Astrophysics
Data Analysis Program grant, an AWS Open Data resource award, and the Mozilla
Science Lab. This MCP server is a thin, public layer over its REST API.

## Regenerating the demos

The demo animations are scripted replays built from captured live responses
(no screen recording involved):

```sh
sh demos/render.sh    # rebuilds casts and renders SVGs (needs node for npx)
```
