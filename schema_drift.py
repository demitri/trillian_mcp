#!/usr/bin/env python
"""
Drift gate: the vendored request schemas in ``schemas/`` against the API
server's copies.

The MCP vendors copies of the API's request schemas, so they can diverge
silently. This script reads the server's copies from the trillian_api_server
repository's ``origin/master`` with ``git show`` (never from a working tree),
compares every vendored file with its server counterpart, and lists every
difference. It fixes nothing.

    python schema_drift.py            # list drift; exit 1 if any
    python schema_drift.py --ref REF  # compare against another server ref
    python schema_drift.py --server-repo PATH   # or TRILLIAN_API_SERVER_REPO

Exit status: 0 no drift, 1 drift found, 2 the comparison could not be made
(missing repo/ref, unparsable JSON). Drift is never silently accepted: there
is no allowlist, so the gate fails until the schemas agree.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, List

HERE = Path(__file__).resolve().parent
VENDORED_ROOT = HERE / "schemas"

def _default_server_repo() -> Path:
    """Sibling checkout of trillian_api_server, found from the main checkout
    when this file runs inside a git worktree. Only its object store is read."""
    env = os.environ.get("TRILLIAN_API_SERVER_REPO")
    if env:
        return Path(env)
    common = subprocess.run(
        ["git", "-C", str(HERE), "rev-parse", "--path-format=absolute",
         "--git-common-dir"], capture_output=True, text=True)
    main_checkout = (Path(common.stdout.strip()).parent
                     if common.returncode == 0 else HERE)
    return main_checkout.parent / "trillian_api_server"


DEFAULT_SERVER_REPO = _default_server_repo()
SERVER_SCHEMA_DIR = "application_root/trillian_api/schema"
DEFAULT_REF = "origin/master"


@dataclass(frozen=True)
class Drift:
    """One difference. ``server``/``vendored`` hold the values, or _ABSENT."""
    file: str
    path: str
    server: Any
    vendored: Any

    def __str__(self) -> str:
        return (f"{self.file}: {self.path or '<root>'}: "
                f"server={_show(self.server)} vendored={_show(self.vendored)}")


class _Absent:
    def __repr__(self) -> str:
        return "<absent>"


ABSENT = _Absent()


def _show(value: Any) -> str:
    return repr(value) if value is ABSENT else json.dumps(value, sort_keys=True)


def compare(server: Any, vendored: Any, file: str = "", path: str = "") -> List[Drift]:
    """Every leaf-level difference between two parsed JSON values."""
    if isinstance(server, dict) and isinstance(vendored, dict):
        out: List[Drift] = []
        for key in sorted(set(server) | set(vendored)):
            out += compare(server.get(key, ABSENT), vendored.get(key, ABSENT),
                           file, f"{path}/{key}")
        return out
    if isinstance(server, list) and isinstance(vendored, list):
        out = []
        for i in range(max(len(server), len(vendored))):
            out += compare(server[i] if i < len(server) else ABSENT,
                           vendored[i] if i < len(vendored) else ABSENT,
                           file, f"{path}[{i}]")
        return out
    # Differing types (including dict vs ABSENT) or differing scalars. bool is
    # an int subclass, so compare type as well as value.
    if type(server) is type(vendored) and server == vendored:
        return []
    return [Drift(file, path, server, vendored)]


def _git(repo: Path, *args: str) -> str:
    done = subprocess.run(["git", "-C", str(repo), *args],
                          capture_output=True, text=True)
    if done.returncode != 0:
        raise RuntimeError(f"git {' '.join(args)} failed in {repo}: "
                           f"{done.stderr.strip()}")
    return done.stdout


def vendored_files(root: Path = VENDORED_ROOT) -> List[str]:
    return sorted(str(p.relative_to(root)) for p in root.rglob("*.json"))


def find_drift(server_repo: Path, ref: str, root: Path = VENDORED_ROOT) -> List[Drift]:
    _git(server_repo, "rev-parse", "--verify", f"{ref}^{{commit}}")
    server_files = set(_git(server_repo, "ls-tree", "-r", "--name-only", ref,
                            SERVER_SCHEMA_DIR).splitlines())
    files = vendored_files(root)
    if not files:
        raise RuntimeError(f"no vendored schemas found under {root}")
    drift: List[Drift] = []
    for rel in files:
        vendored = json.loads((root / rel).read_text())
        server_path = f"{SERVER_SCHEMA_DIR}/{rel}"
        if server_path not in server_files:
            drift.append(Drift(rel, "", ABSENT, "<whole file>"))
            continue
        server = json.loads(_git(server_repo, "show", f"{ref}:{server_path}"))
        drift += compare(server, vendored, rel)
    return drift


def main(argv: List[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--ref", default=DEFAULT_REF)
    ap.add_argument("--server-repo", type=Path, default=DEFAULT_SERVER_REPO)
    args = ap.parse_args(argv)
    try:
        drift = find_drift(args.server_repo, args.ref)
    except (RuntimeError, json.JSONDecodeError) as exc:
        print(f"schema drift gate could not run: {exc}", file=sys.stderr)
        return 2
    files = vendored_files()
    drifted = sorted({d.file for d in drift})
    for d in drift:
        print(d)
    print(f"\n{len(drift)} difference(s) in {len(drifted)} of {len(files)} "
          f"vendored schema file(s) vs {args.ref}")
    return 1 if drift else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
