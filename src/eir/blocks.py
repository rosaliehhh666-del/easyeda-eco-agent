"""``blocks/v1``: explicit design intent, typed ports, lint (docs/03 §4)."""
from __future__ import annotations

from typing import Any

SCHEMA = "blocks/v1"

# The six deterministic assertion types (docs/03 §4). ``property_in_range`` is V2.
ASSERTION_TYPES: tuple[str, ...] = (
    "path_matches",
    "no_bypass_path",
    "pin_connected",
    "net_equivalent",
    "nets_not_equivalent",
    "diff_allowlist",
)

COMBINATORS: tuple[str, ...] = ("all", "any")


def load_blocks(path: str) -> dict[str, Any]:
    """TODO(M1 W2): parse and validate ``blocks.yaml`` against ``blocks/v1``."""
    raise NotImplementedError("blocks.load_blocks: M1 W2")


def lint_blocks(blocks: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """TODO(M1 W2): members exist in snapshot, no duplicate membership, ports resolve."""
    raise NotImplementedError("blocks.lint_blocks: M1 W2")
