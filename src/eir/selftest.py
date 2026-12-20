"""Acceptance-table self-test runner: ``python -m eir.selftest`` (docs/02 §9).

Skeleton: parses the documented flags and reports E_NOT_IMPLEMENTED with exit 1
until the acceptance items are wired to real checks in M1+.
"""
from __future__ import annotations

import argparse
import json
from typing import Sequence

from .errors import E_NOT_IMPLEMENTED, EXIT_FAIL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m eir.selftest")
    parser.add_argument("--project", help="path to the .eprj3 folder project")
    parser.add_argument("--all", action="store_true", help="run every acceptance item")
    parser.add_argument("--only", help="comma-separated acceptance ids, e.g. G9,G12,G17")
    parser.add_argument("--format", choices=("json", "md"), default="json")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    build_parser().parse_args(argv)
    print(
        json.dumps(
            {
                "ok": False,
                "error": {
                    "code": E_NOT_IMPLEMENTED,
                    "message": "selftest is not implemented in the M1 skeleton yet",
                },
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return EXIT_FAIL


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
