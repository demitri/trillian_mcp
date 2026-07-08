#!/bin/sh
# Render demos/casts/*.cast to animated SVGs in demos/svg/.
# Requires node (uses npx to fetch svg-term-cli on demand).
set -eu
cd "$(dirname "$0")"

python3 build_demos.py
mkdir -p svg
for cast in casts/*.cast; do
    name=$(basename "$cast" .cast)
    npx --yes svg-term-cli --in "$cast" --out "svg/$name.svg" --window --no-cursor
    echo "rendered svg/$name.svg"
done
