#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/e2-unresolvable/run.py "$@"
