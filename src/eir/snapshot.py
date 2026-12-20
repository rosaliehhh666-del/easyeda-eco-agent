"""Read-only snapshot and the four hashes (docs/03 §2, §3).

Identity rules (v0.4):
- ``raw``       source-file manifest + per-file sha256 (backup/rollback/drift);
- ``semantic``  electrical semantics only (no geometry, no display net names);
- ``intent``    canonical blocks/v1 declaration;
- ``protected`` only the objects selected by ``protectedObjects``.

Only the ``raw`` hash helpers are implemented in the M1 skeleton; the
client-reading part of :func:`snapshot` lands with the adapter probe in M1 W1.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Iterator

HASH_KEYS: tuple[str, ...] = ("raw", "semantic", "intent", "protected")
EXCLUDED_DIR_NAMES: frozenset[str] = frozenset({".eir", ".git", "__pycache__"})
EXCLUDED_SUFFIXES: tuple[str, ...] = (".tmp", ".log", ".swp")


def canonical_json(obj: Any) -> str:
    """Deterministic JSON used for every semantic/intent/protected digest."""
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def hash_canonical(obj: Any) -> str:
    return "sha256:" + sha256_hex(canonical_json(obj).encode("utf-8"))


def _iter_source_files(root: Path) -> Iterator[Path]:
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in EXCLUDED_DIR_NAMES)
        for name in sorted(filenames):
            if name.lower().endswith(EXCLUDED_SUFFIXES):
                continue
            path = Path(dirpath) / name
            if path.is_file():
                yield path


def file_manifest(project: str | os.PathLike[str]) -> list[dict[str, Any]]:
    """Sorted ``[{path, size, sha256}]`` for every source file of an eprj3 folder."""
    root = Path(project).expanduser()
    if not root.is_dir():
        raise ValueError(f"project folder not found: {root}")
    entries: list[dict[str, Any]] = []
    for path in _iter_source_files(root):
        data = path.read_bytes()
        entries.append(
            {
                "path": path.relative_to(root).as_posix(),
                "size": len(data),
                "sha256": sha256_hex(data),
            }
        )
    entries.sort(key=lambda entry: entry["path"])
    return entries


def raw_hash_from_manifest(entries: list[dict[str, Any]]) -> str:
    return hash_canonical(
        [{"path": e["path"], "size": e["size"], "sha256": e["sha256"]} for e in entries]
    )


def raw_hash(project: str | os.PathLike[str]) -> str:
    """``raw_hash``: batch hash over the project's source-file manifest."""
    return raw_hash_from_manifest(file_manifest(project))


def snapshot(project: str, blocks: str | None = None) -> dict[str, Any]:
    """TODO(M1 W1): read components/pins/nets and return snapshot + four hashes."""
    raise NotImplementedError("snapshot: M1 W1 (adapter + Source API read)")
