"""Transactional executor: backup -> write/readback -> proofs -> rollback (docs/03 §8).

Verified preconditions for local folder projects (docs/07 API-11/12):
- ``waitForPersistReady({projectId})`` is a real wait (~0.4-2.5 s per edit);
- rollback restore must happen while no editor session holds the project.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any


def backup_project(project: str | Path, backup_root: str | Path) -> dict[str, Any]:
    """TODO(M1 W3): copy source files and return a manifest ``{files:[{path,size,sha256}]}``."""
    raise NotImplementedError("executor.backup_project: M1 W3")


def apply_transaction(project: str | Path, changeset: dict[str, Any]) -> dict[str, Any]:
    """TODO(M1 W3): preconditions -> backup -> per-op write + readback -> persist -> verify -> commit/rollback."""
    raise NotImplementedError("executor.apply_transaction: M1 W3")


def restore_project(project: str | Path, backup_dir: str | Path) -> dict[str, Any]:
    """TODO(M1 W3): restore from backup (session must be closed) and assert raw hash equality."""
    raise NotImplementedError("executor.restore_project: M1 W3")
