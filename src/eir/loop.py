"""Bounded convergence controller (docs/03 §6).

Hard rules: max_iters from the caller, recompute from baseline every round,
monotone failing-assertion count, stop on the same diagnosis signature for two
consecutive rounds, restrict fix rounds to the failing assertions' closure.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Callable


def run_loop(
    project: str | Path,
    request: str,
    *,
    blocks: str | None = None,
    max_iters: int = 5,
    plan_fn: Callable[..., dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """TODO(M3): plan -> apply -> observe -> verify, with the three stopping controls."""
    raise NotImplementedError("loop.run_loop: M3")
