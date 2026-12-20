"""``eir`` command line entry point.

Only ``doctor`` is implemented in the M1 skeleton. Every other command from
``docs/02-验收表.md`` is registered as an explicit ``E_NOT_IMPLEMENTED`` stub
so callers get a machine-readable answer instead of an obscure argparse error.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .adapter import (
    MIN_CLIENT_VERSION,
    AdapterError,
    LcedaCLI,
    find_exe,
    format_version,
    is_local_folder_project,
    parse_version,
)
from .errors import (
    E_ADAPTER_UNAVAILABLE,
    E_NOT_IMPLEMENTED,
    EXIT_BLOCKED,
    EXIT_FAIL,
    EXIT_OK,
    EirError,
)

_STUB_COMMANDS: dict[str, str] = {
    "snapshot": "read-only snapshot + four hashes (docs/03 §2)",
    "plan": "produce a changeset/v1 from a request (docs/03 §3)",
    "apply": "transactional apply + readback/hash/netlist proofs (docs/03 §8)",
    "verify": "assertions + global rules + regression + diff (docs/03 §4)",
    "loop": "bounded convergence controller (docs/03 §6)",
    "replay": "replay a recorded trajectory without a model",
    "intent": "compile/run blocks/v1 assertions",
    "regression": "run a hardware regression suite",
    "golden": "golden test: read -> write back unchanged -> semantic_hash unchanged",
    "matrix": "multi-model compatibility matrix",
    "export": "export BOM / manufacture data",
}


def _cmd_doctor(args: argparse.Namespace) -> int:
    exe = find_exe(args.exe)
    if exe is None:
        raise EirError(
            E_ADAPTER_UNAVAILABLE,
            "lceda-pro executable not found; pass --exe PATH or set EIR_LCEDA_PRO_EXE",
            exit_code=EXIT_BLOCKED,
        )
    try:
        cli = LcedaCLI(exe)
        doc = cli.doctor()
        mode = cli.mode()
    except AdapterError as exc:
        raise EirError(E_ADAPTER_UNAVAILABLE, str(exc), exit_code=EXIT_BLOCKED) from exc

    dv = doc.get("value") or {}
    bridge_version = dv.get("bridgeVersion")
    version = parse_version(bridge_version)
    version_ok = bool(version and version >= MIN_CLIENT_VERSION)
    connected = bool(dv.get("connected"))
    version_match = bool(dv.get("versionMatch"))
    mode_value = (mode.get("value") or {}).get("mode")

    project_mode: str | None = None
    if args.project:
        project_mode = "local-folder" if is_local_folder_project(args.project) else "unsupported"

    # Capability probes for source/netlist land with snapshot/executor (M1 W1-W3);
    # until then they are explicitly "unknown", never "available".
    manifest = {
        "schema": "capabilities/1",
        "client": {
            "version": format_version(version),
            "rawVersion": bridge_version,
            "distribution": "lceda-pro",
            "cliCapable": version_ok,
        },
        "editor": {
            "connected": connected,
            "versionMatch": version_match,
            "endpoint": dv.get("endpoint"),
            "mode": mode_value,
            "activeKind": None,
            "projectMode": project_mode,
        },
        "capabilities": {
            "source.read": {"state": "unknown", "critical": True},
            "source.write": {"state": "unknown", "critical": True},
            "netlist.export": {"state": "unknown", "critical": True},
            "bom.export": {"state": "unknown", "critical": False},
            "persist.barrier": {"state": "unknown", "critical": False},
            "canvas.barrier": {"state": "unknown", "critical": False},
            "pin.geometry": {"state": "unknown", "critical": False},
            "pcb.readonly": {
                "state": "unavailable",
                "critical": False,
                "reason": "PCB source API is alpha; read-only protection defaults to SKIP",
            },
        },
        "degraded": [],
        "note": "M1 W1 skeleton: client/bridge probed; capability states land with snapshot/executor probes",
    }
    text = json.dumps(manifest, ensure_ascii=False, indent=2)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    print(text)
    return EXIT_OK if (version_ok and connected and version_match) else EXIT_BLOCKED


def _cmd_stub(args: argparse.Namespace) -> int:
    payload = {
        "ok": False,
        "error": {
            "code": E_NOT_IMPLEMENTED,
            "message": f"'{args.command}' is not implemented yet (M1 skeleton)",
        },
    }
    print(json.dumps(payload, ensure_ascii=False, indent=2))
    return EXIT_FAIL


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="eir",
        description="Delta · 原理图增量改版 Agent — local .eprj3 schematic changesets with intent assertions and rollback.",
    )
    parser.add_argument("--version", action="version", version=f"eir {__version__}")
    sub = parser.add_subparsers(dest="command", metavar="<command>")

    doctor = sub.add_parser("doctor", help="probe client/bridge and build capabilities.json")
    doctor.add_argument("--exe", help="path to lceda-pro executable (or env EIR_LCEDA_PRO_EXE)")
    doctor.add_argument("--out", help="write capabilities.json to this path")
    doctor.add_argument("--project", help="optional project path to classify projectMode")
    doctor.add_argument("--probe", action="store_true", help="reserved: deeper source/netlist probes")
    doctor.add_argument("--editor", action="store_true", help="reserved: active editor document probe")
    doctor.set_defaults(func=_cmd_doctor)

    for name, description in _STUB_COMMANDS.items():
        stub = sub.add_parser(name, help=description, description=description)
        stub.set_defaults(func=_cmd_stub)

    return parser


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    # Stub commands accept arbitrary trailing arguments (documented CLI surface)
    # so option-like flags reach the stub without argparse rejecting them.
    if argv and argv[0] in _STUB_COMMANDS:
        if any(token in ("-h", "--help") for token in argv[1:]):
            build_parser().parse_args([argv[0], "--help"])  # argparse prints help and exits 0
        return _cmd_stub(argparse.Namespace(command=argv[0], rest=argv[1:]))
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_OK
    try:
        return int(args.func(args) or EXIT_OK)
    except EirError as exc:
        print(json.dumps(exc.to_dict(), ensure_ascii=False, indent=2))
        return exc.exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
