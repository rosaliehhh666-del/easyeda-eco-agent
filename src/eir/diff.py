"""Four-layer diff (file / object / electrical / intent) plus BOM and netlist diffs (docs/03 §2, §7)."""
from __future__ import annotations

from typing import Any


def diff_snapshots(
    before: dict[str, Any],
    after: dict[str, Any],
    *,
    allowlist: list[str] | None = None,
) -> dict[str, Any]:
    """TODO(M1/M2): compare by identity (UUID / endpoint-set hash), rename is display_only."""
    raise NotImplementedError("diff.diff_snapshots: M1/M2")


def diff_bom(before_csv: str, after_csv: str) -> dict[str, Any]:
    """TODO(M1): ``{added, removed, changed}`` keyed by designator + value."""
    raise NotImplementedError("diff.diff_bom: M1")
