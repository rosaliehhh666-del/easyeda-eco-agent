"""Device-net bipartite graph; only two queries are kept for V1 (docs/03 §1, §4)."""
from __future__ import annotations

from typing import Any


def find_path(
    snapshot: dict[str, Any],
    start: Any,
    end: Any,
    *,
    through: list[Any] | None = None,
) -> list[Any] | None:
    """TODO(M1 W2): path over the device-net bipartite graph (used by ``path_matches``)."""
    raise NotImplementedError("graph.find_path: M1 W2")


def get_net_of_pin(snapshot: dict[str, Any], pin: str) -> str | None:
    """TODO(M1 W2): resolve ``REF.PIN`` to its net identity (endpoint-set hash, never the name)."""
    raise NotImplementedError("graph.get_net_of_pin: M1 W2")
