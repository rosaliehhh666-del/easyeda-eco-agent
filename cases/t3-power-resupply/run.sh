#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/t3-power-resupply/run.py "$@"
