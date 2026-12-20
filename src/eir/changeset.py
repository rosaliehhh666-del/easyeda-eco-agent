"""``changeset/v1`` protocol: seven operations, pre/postconditions (docs/03 §3)."""
from __future__ import annotations

from typing import Any

SCHEMA = "changeset/v1"

# Seven operations; anything else is E_OP_NOT_ALLOWED (docs/03 §3.1).
OPS: tuple[str, ...] = (
    "ensure_component",
    "remove_component",
    "set_property",
    "replace_component",
    "ensure_net_label",
    "ensure_connection",
    "disconnect_pin",
)

BASELINE_HASH_KEYS: tuple[str, ...] = ("raw", "semantic", "intent", "protected")

PROTECTED_KINDS: tuple[str, ...] = ("footprint", "net", "no_connect", "board_outline")

PRECONDITION_TYPES: tuple[str, ...] = (
    "hashes_match",
    "editor_active",
    "components_absent",
    "components_present",
    "capability_available",
)

POSTCONDITION_TYPES: tuple[str, ...] = (
    "bom_delta",
    "nets_changed",
    "intent_pass",
    "regression_pass",
    "protected_unchanged",
    "diff_allowlist",
)


def validate(changeset: dict[str, Any]) -> None:
    """TODO(M1 W2): schema validation against ``changeset/v1`` (raise EirError)."""
    raise NotImplementedError("changeset.validate: M1 W2")


def check_preconditions(
    changeset: dict[str, Any],
    snapshot: dict[str, Any],
    capabilities: dict[str, Any] | None = None,
) -> None:
    """TODO(M1 W3): raise E_BASELINE_DRIFT / E_ORPHAN_COMPONENT etc. with zero writes."""
    raise NotImplementedError("changeset.check_preconditions: M1 W3")
