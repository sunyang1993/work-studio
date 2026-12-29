#!/usr/bin/env bash
set -euo pipefail
mkdir -p dist
python3 -m zipapp src -p "/usr/bin/python3 -I" -o dist/WorkStudio
chmod 700 dist/WorkStudio
echo "Built dist/WorkStudio"
