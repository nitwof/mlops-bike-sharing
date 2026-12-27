#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p pilot-evidence state/models "$work/bike" "$work/data"
cp compose.yaml "$work/"
cp bike/{core,start}.py "$work/bike/"
cp data/hour.csv "$work/data/"

compose=(docker compose -p mlops-bike-pilot)
"${compose[@]}" run -T --rm baseline -m bike.start --checks > pilot-evidence/week1-start.json
(cd "$work" && "${compose[@]}" run -T --rm baseline -m bike.start --checks) > "$work/result.json"
cmp pilot-evidence/week1-start.json "$work/result.json"
"${compose[@]}" run -T --rm -v "$PWD/state/models:/models" --user "$(id -u):$(id -g)" baseline \
  -m bike.start --write-weekly /models/weekly.json > /dev/null
sha256sum compose.yaml bike/{core,start}.py state/models/weekly.json data/hour.csv > pilot-evidence/week1-sha256.txt
cat pilot-evidence/week1-start.json
