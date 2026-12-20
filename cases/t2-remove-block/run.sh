#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/t2-remove-block/run.py "$@"
