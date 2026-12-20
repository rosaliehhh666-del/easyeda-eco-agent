"""Deterministic assertion evaluation with PASS/FAIL/SKIP (docs/03 §4, §5)."""
from __future__ import annotations

from typing import Any


def evaluate_assertion(
    assertion: dict[str, Any],
    snapshot: dict[str, Any],
    *,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """TODO(M1 W2): compile/evaluate one of the six assertion types.

    Returns ``{state: PASS|FAIL|SKIP, assertion, evidence, capability?}``;
    a missing capability yields SKIP (critical SKIP blocks the run), never PASS.
    """
    raise NotImplementedError("assertions.evaluate_assertion: M1 W2")
