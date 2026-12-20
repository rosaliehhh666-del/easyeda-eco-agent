#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/g20-closure/run.py "$@"
