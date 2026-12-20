#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/anomalies/run.py "$@"
