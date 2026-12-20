"""Reports: report.json / report.md / self-contained report.html / junit.xml (docs/02 G7, docs/03 §10)."""
from __future__ import annotations

from pathlib import Path
from typing import Any


def write_report(result: dict[str, Any], out_dir: str | Path) -> dict[str, str]:
    """TODO(M1/M2): write report.json + report.md (+ report.html in M2); return paths."""
    raise NotImplementedError("report.write_report: M1/M2")
