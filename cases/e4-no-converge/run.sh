#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/e4-no-converge/run.py "$@"
