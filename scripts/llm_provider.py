#!/usr/bin/env python3
"""Thin shim: run the ``eir.llm_provider`` command-provider adapter as a script.

Preferred invocation is ``python -m eir.llm_provider`` (cwd-independent, works
from the matrix runner's cell work directory).  This shim keeps the standalone
``python scripts/llm_provider.py`` form working for local testing and matches
the example command in ``providers.yaml``.
"""
from __future__ import annotations

import sys
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC = _REPO_ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eir.llm_provider import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
