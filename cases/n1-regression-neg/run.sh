#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
python cases/n1-regression-neg/run.py "$@"
