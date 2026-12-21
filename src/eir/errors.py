"""Exit codes, machine-readable error codes and the shared exception.

Sources: ``docs/02-验收表.md`` (exit codes, E1-E7) and
``docs/03-技术方案.md`` (§5 tri-state, §6 convergence, §8 rollback).
"""
from __future__ import annotations

from typing import Any

# Process exit codes (docs/02 header; docs/03 §6/§8)
EXIT_OK = 0
EXIT_FAIL = 1
EXIT_BLOCKED = 2
EXIT_INVALID_INPUT = 3
EXIT_ROLLBACK_FAILED = 4

EXIT_MEANING: dict[int, str] = {
    EXIT_OK: "PASS",
    EXIT_FAIL: "FAIL",
    EXIT_BLOCKED: "BLOCKED",
    EXIT_INVALID_INPUT: "INVALID_INPUT",
    EXIT_ROLLBACK_FAILED: "ROLLBACK_FAILED",
}

# Machine-readable error codes
E_NOT_IMPLEMENTED = "E_NOT_IMPLEMENTED"
E_ADAPTER_UNAVAILABLE = "E_ADAPTER_UNAVAILABLE"
E_INVALID_INPUT = "E_INVALID_INPUT"
E_PROJECT_NOT_FOUND = "E_PROJECT_NOT_FOUND"
E_SNAPSHOT_FAILED = "E_SNAPSHOT_FAILED"
E_NOT_SUPPORTED = "E_NOT_SUPPORTED"
E_UNRESOLVABLE = "E_UNRESOLVABLE"
E_BASELINE_DRIFT = "E_BASELINE_DRIFT"
E_ORPHAN_COMPONENT = "E_ORPHAN_COMPONENT"
E_OUT_OF_CLOSURE = "E_OUT_OF_CLOSURE"
E_OP_NOT_ALLOWED = "E_OP_NOT_ALLOWED"
E_UNSUPPORTED_PROJECT_MODE = "E_UNSUPPORTED_PROJECT_MODE"
E_NOT_CONVERGING = "E_NOT_CONVERGING"
E_SIGNATURE_STUCK = "E_SIGNATURE_STUCK"
E_MAX_ITERS = "E_MAX_ITERS"
E_CONCURRENT_MODIFICATION = "E_CONCURRENT_MODIFICATION"
E_ROLLBACK_FAILED = "E_ROLLBACK_FAILED"
E_CHANGESET_INVALID = "E_CHANGESET_INVALID"
E_PRECONDITION_FAILED = "E_PRECONDITION_FAILED"
E_CAPABILITY_UNAVAILABLE = "E_CAPABILITY_UNAVAILABLE"
E_BLOCK_UNKNOWN = "E_BLOCK_UNKNOWN"
E_OPERATION_FAILED = "E_OPERATION_FAILED"
E_COMPONENT_CONFLICT = "E_COMPONENT_CONFLICT"
E_COMPONENT_NOT_FOUND = "E_COMPONENT_NOT_FOUND"
E_REPLACE_REJECTED = "E_REPLACE_REJECTED"
E_CONNECTION_CONFLICT = "E_CONNECTION_CONFLICT"
E_READBACK_MISMATCH = "E_READBACK_MISMATCH"
E_POSTCONDITION_FAILED = "E_POSTCONDITION_FAILED"
E_PERSIST_FAILED = "E_PERSIST_FAILED"
E_NETLIST_UNAVAILABLE = "E_NETLIST_UNAVAILABLE"
E_LIBRARY_UNAVAILABLE = "E_LIBRARY_UNAVAILABLE"
E_BOM_EXPORT_FAILED = "E_BOM_EXPORT_FAILED"
E_REPLAY_MISMATCH = "E_REPLAY_MISMATCH"


class EirError(Exception):
    """An error that maps to a machine code and a process exit code."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        exit_code: int = EXIT_FAIL,
        detail: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.exit_code = exit_code
        self.detail = detail or {}

    def to_dict(self) -> dict[str, Any]:
        err: dict[str, Any] = {"code": self.code, "message": self.message}
        if self.detail:
            err["detail"] = self.detail
        return {"ok": False, "error": err}
