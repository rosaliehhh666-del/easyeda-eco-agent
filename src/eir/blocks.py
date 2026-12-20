"""``blocks/v1``: explicit design intent, typed ports, lint (docs/03 §4)."""
from __future__ import annotations

from pathlib import Path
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


def load_blocks(path: str | Path) -> dict[str, Any]:
    """Parse ``blocks.yaml`` into a canonical dict.

    M1 W1: parse + minimal structure checks only. Port/member resolution and
    full ``blocks/v1`` validation land with the assertion compiler (M1 W2).
    """
    import yaml  # declared dependency; imported lazily to keep CLI start fast

    file_path = Path(path).expanduser()
    if not file_path.is_file():
        raise FileNotFoundError(f"blocks file not found: {file_path}")
    doc = yaml.safe_load(file_path.read_text(encoding="utf-8"))
    if doc is None:
        doc = {}
    if not isinstance(doc, dict):
        raise ValueError(f"blocks file must be a mapping, got {type(doc).__name__}")
    version = doc.get("version")
    if version is not None and str(version) != "1":
        raise ValueError(f"unsupported blocks version: {version!r} (expected 1)")
    blocks = doc.get("blocks", [])
    if not isinstance(blocks, list):
        raise ValueError("blocks must be a list")
    for index, block in enumerate(blocks):
        if not isinstance(block, dict):
            raise ValueError(f"blocks[{index}] must be a mapping")
        if not block.get("id"):
            raise ValueError(f"blocks[{index}] is missing 'id'")
    return doc


def lint_blocks(blocks: dict[str, Any], snapshot: dict[str, Any]) -> list[dict[str, Any]]:
    """TODO(M1 W2): members exist in snapshot, no duplicate membership, ports resolve."""
    raise NotImplementedError("blocks.lint_blocks: M1 W2")
