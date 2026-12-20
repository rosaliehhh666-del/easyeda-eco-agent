#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/t1-indicator/run.py "$@"
