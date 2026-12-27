#!/usr/bin/env bash
set -euo pipefail

work=$(mktemp -d)
trap 'rm -rf -- "$work"' EXIT
mkdir -p "$work/bike" "$work/data"
cp compose.yaml "$work/"
cp bike/{core,repeat}.py "$work/bike/"
cp data/hour.csv "$work/data/"
cp state/models/chosen.json "$work/"
(cd "$work" && docker compose -p mlops-bike-pilot run -T --rm baseline -m bike.repeat) \
  > pilot-evidence/week2-clean-repeat.json
cat pilot-evidence/week2-clean-repeat.json
