#!/usr/bin/env python3
"""Local conversion bridge: .epro2 -> local .eprj3 folder project (read-only import).

Scope boundary:
- Verifies source .epro2 SHA-256 (optional --expect-sha256).
- Invokes the official LCEDA Pro API `eda.sys_FileManager.importProjectByProjectFile`
  using `fileFormat: 'eprj3'` and `operation: 'Offline Client Local Path'`.
- Validates the converted .eprj3 folder structure (index .eprj3 + sch/**/*.esch2).
- Emits a conversion manifest JSON containing logical labels and SHA-256 hashes
  (NO personal absolute paths stored in the manifest).
- Explicitly does NOT write back to the EasyEDA / LCEDA cloud.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return f"sha256:{h.hexdigest()}"


def validate_eprj3_dir(project_dir: Path) -> dict[str, object]:
    """Validate that the converted directory contains a minimal valid .eprj3 structure."""
    if not project_dir.is_dir():
        raise ValueError(f"converted directory does not exist: {project_dir}")

    eprj_files = sorted(p.relative_to(project_dir).as_posix() for p in project_dir.glob("*.eprj3"))
    esch_files = sorted(p.relative_to(project_dir).as_posix() for p in project_dir.glob("sch/**/*.esch2"))
    epcb_files = sorted(p.relative_to(project_dir).as_posix() for p in project_dir.glob("pcb/**/*.epcb2"))
    epan_files = sorted(p.relative_to(project_dir).as_posix() for p in project_dir.glob("panel/**/*.epan2"))

    errors: list[str] = []
    if not eprj_files:
        errors.append("missing top-level *.eprj3 index file")
    if not esch_files:
        errors.append("missing sch/**/*.esch2 schematic file")

    files_meta: list[dict[str, object]] = []
    for p in sorted(project_dir.rglob("*")):
        if not p.is_file():
            continue
        files_meta.append({
            "path": p.relative_to(project_dir).as_posix(),
            "size": p.stat().st_size,
            "sha256": sha256_file(p),
        })

    canonical = json.dumps(files_meta, sort_keys=True, separators=(",", ":")).encode("utf-8")
    raw_hash = f"sha256:{hashlib.sha256(canonical).hexdigest()}"
    return {
        "valid": len(errors) == 0,
        "errors": errors,
        "indexFiles": eprj_files,
        "schematicFiles": esch_files,
        "pcbFiles": epcb_files,
        "panelFiles": epan_files,
        "fileCount": len(files_meta),
        "manifestRawSha256": raw_hash,
        "files": files_meta,
    }


_B64_CHUNK_SIZE = 500_000


def build_import_js(source_epro2: Path, out_parent: Path) -> str:
    """Build the JS snippet invoking the official LCEDA Pro import API (single-shot)."""
    b64 = base64.b64encode(source_epro2.read_bytes()).decode("ascii")
    out_posix = out_parent.resolve().as_posix()
    name_json = json.dumps(source_epro2.name)
    folder_json = json.dumps(out_posix)
    return "\n".join([
        f'const b64 = "{b64}";',
        "const bin = atob(b64); const len = bin.length; const bytes = new Uint8Array(len);",
        "for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i);",
        f"const file = new File([bytes], {name_json}, {{ type: 'application/octet-stream' }});",
        "const res = await eda.sys_FileManager.importProjectByProjectFile(",
        "  file, 'JLCEDA Pro', undefined,",
        f"  {{ operation: 'Offline Client Local Path', folderPath: {folder_json}, fileFormat: 'eprj3' }}",
        ");",
        "return res;",
    ])


def build_chunked_import_steps(source_epro2: Path, out_parent: Path, chunk_size: int = _B64_CHUNK_SIZE) -> list[str]:
    """Split large .epro2 base64 into <= chunk_size invoke calls to stay under the 1 MiB CLI limit."""
    b64 = base64.b64encode(source_epro2.read_bytes()).decode("ascii")
    if len(b64) <= chunk_size:
        return [build_import_js(source_epro2, out_parent)]

    out_posix = out_parent.resolve().as_posix()
    name_json = json.dumps(source_epro2.name)
    folder_json = json.dumps(out_posix)
    steps: list[str] = ["globalThis.__eirImportB64 = ''; return { ok: true, init: true };"]
    for i in range(0, len(b64), chunk_size):
        chunk = b64[i : i + chunk_size]
        steps.append(f'globalThis.__eirImportB64 += "{chunk}"; return globalThis.__eirImportB64.length;')
    steps.append("\n".join([
        "const b64 = globalThis.__eirImportB64;",
        "delete globalThis.__eirImportB64;",
        "const bin = atob(b64); const len = bin.length; const bytes = new Uint8Array(len);",
        "for (let i = 0; i < len; i++) bytes[i] = bin.charCodeAt(i);",
        f"const file = new File([bytes], {name_json}, {{ type: 'application/octet-stream' }});",
        "const res = await eda.sys_FileManager.importProjectByProjectFile(",
        "  file, 'JLCEDA Pro', undefined,",
        f"  {{ operation: 'Offline Client Local Path', folderPath: {folder_json}, fileFormat: 'eprj3' }}",
        ");",
        "return res;",
    ]))
    return steps


def _parse_cli_json(stdout: str) -> dict | None:
    """Return the last JSON object line from a CLI stdout stream."""
    for line in reversed([ln.strip() for ln in (stdout or "").splitlines() if ln.strip()]):
        if line.startswith("{"):
            try:
                value = json.loads(line)
                if isinstance(value, dict):
                    return value
            except json.JSONDecodeError:
                continue
    return None


def _open_bare_session(exe: Path) -> str:
    proc = subprocess.run(
        [str(exe), "open", "--headless", "true"],
        text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=150,
    )
    envelope = _parse_cli_json(proc.stdout)
    session_id = ((envelope or {}).get("value") or {}).get("sessionId") if envelope else None
    if proc.returncode != 0 or not envelope or not envelope.get("ok") or not session_id:
        raise RuntimeError(
            f"cannot open headless session (exit={proc.returncode}): {(proc.stderr or proc.stdout or '')[:300]}"
        )
    return str(session_id)


def _close_session(exe: Path, session_id: str) -> None:
    try:
        subprocess.run(
            [str(exe), "session", "close", "--session", session_id, "--destroy", "true"],
            text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=40,
        )
    except Exception:  # noqa: BLE001
        pass


def invoke_lceda_import(exe: Path, js_code: str, session_id: str) -> tuple[int, str, str]:
    """Run the official import snippet through `lceda-pro invoke --code-file`."""
    with tempfile.NamedTemporaryFile("w", suffix=".js", encoding="utf-8", delete=False) as tf:
        tf.write("'use strict';\n" + js_code + "\n")
        js_path = Path(tf.name)
    try:
        cmd = [
            str(exe), "invoke",
            "--session", session_id,
            "--code-file", str(js_path),
            "--timeout", "120000",
        ]
        proc = subprocess.run(
            cmd, text=True, encoding="utf-8", errors="replace", capture_output=True, timeout=180,
        )
        return proc.returncode, proc.stdout, proc.stderr
    finally:
        js_path.unlink(missing_ok=True)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", required=True, help="path to source .epro2 project archive")
    parser.add_argument("--out-dir", required=True, help="parent directory to hold converted .eprj3 folder")
    parser.add_argument("--project-dir", help="optional explicit converted folder path to validate (skip import if --validate-only)")
    parser.add_argument("--expect-sha256", help="optional expected SHA-256 of source .epro2 (with or without 'sha256:' prefix)")
    parser.add_argument("--exe", default=os.environ.get("EIR_LCEDA_PRO_EXE"), help="path to lceda-pro executable (or set EIR_LCEDA_PRO_EXE)")
    parser.add_argument("--session", help="optional active lceda-pro sessionId")
    parser.add_argument("--manifest", help="optional output path for conversion manifest.json")
    parser.add_argument("--validate-only", action="store_true", help="skip LCEDA Pro import; only verify source hash & output structure")
    parser.add_argument("--dry-run", action="store_true", help="verify source hash and print plan without invoking LCEDA Pro")
    args = parser.parse_args()

    src = Path(args.source).expanduser().resolve()
    out_parent = Path(args.out_dir).expanduser().resolve()
    if not src.is_file():
        print(f"ERROR: source .epro2 not found: {src}", file=sys.stderr)
        return 1
    if src.suffix.lower() != ".epro2":
        print(f"ERROR: expected .epro2 file, got: {src.name}", file=sys.stderr)
        return 1

    src_sha = sha256_file(src)
    if args.expect_sha256:
        want = args.expect_sha256.strip()
        if not want.startswith("sha256:"):
            want = f"sha256:{want}"
        if src_sha.lower() != want.lower():
            print(f"ERROR: source SHA-256 mismatch: expected {want}, got {src_sha}", file=sys.stderr)
            return 2

    if args.dry_run:
        print(json.dumps({
            "mode": "dry-run",
            "cloudWriteBack": False,
            "sourceName": src.name,
            "sourceSize": src.stat().st_size,
            "sourceSha256": src_sha,
            "targetFormat": "eprj3",
            "api": "eda.sys_FileManager.importProjectByProjectFile",
        }, ensure_ascii=False, indent=2))
        return 0

    converted_dir = Path(args.project_dir).expanduser().resolve() if args.project_dir else (out_parent / src.stem)

    import_result: dict[str, object] | None = None
    if not args.validate_only:
        if not args.exe:
            print("ERROR: --exe or EIR_LCEDA_PRO_EXE is required when not using --validate-only/--dry-run", file=sys.stderr)
            return 3
        exe = Path(args.exe).expanduser().resolve()
        if not exe.is_file():
            print(f"ERROR: lceda-pro executable not found: {exe}", file=sys.stderr)
            return 3
        out_parent.mkdir(parents=True, exist_ok=True)
        steps = build_chunked_import_steps(src, out_parent)
        session_id = args.session
        own_session = False
        if not session_id:
            try:
                session_id = _open_bare_session(exe)
                own_session = True
            except Exception as exc:  # noqa: BLE001
                print(f"ERROR: {exc}", file=sys.stderr)
                return 3
        rc, out, err = 0, "", ""
        try:
            for idx, step_js in enumerate(steps, start=1):
                rc, out, err = invoke_lceda_import(exe, step_js, session_id)
                envelope = _parse_cli_json(out)
                ok = bool(envelope and envelope.get("ok"))
                if rc != 0 or not ok:
                    detail = json.dumps((envelope or {}).get("error"), ensure_ascii=False) if envelope else (err or out)[:400]
                    print(f"ERROR: lceda-pro import failed at step {idx}/{len(steps)} (exit={rc}, ok={ok}): {detail}", file=sys.stderr)
                    return rc if rc != 0 else 1
        finally:
            if own_session:
                _close_session(exe, session_id)
        envelope = _parse_cli_json(out)
        ok = bool(envelope and envelope.get("ok"))
        import_result = {
            "exitCode": rc,
            "ok": ok,
            "steps": len(steps),
            "value": (envelope or {}).get("value"),
            "stdout": out.strip()[:2000],
            "stderr": err.strip()[:2000],
        }

    validation = validate_eprj3_dir(converted_dir)
    manifest = {
        "schema": "cloud-bridge-manifest/v1",
        "convertedAt": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "cloudWriteBack": False,
        "api": "eda.sys_FileManager.importProjectByProjectFile",
        "source": {
            "logicalPath": f"<LOCAL_PCB_DIR>/{src.name}",
            "name": src.name,
            "size": src.stat().st_size,
            "sha256": src_sha,
        },
        "output": {
            "logicalPath": f"<OUTPUT_DIR>/{converted_dir.name}",
            "format": "eprj3",
            "validation": validation,
        },
        "import": import_result,
        "validateOnly": bool(args.validate_only),
    }

    manifest_path = Path(args.manifest).expanduser().resolve() if args.manifest else (out_parent / f"{src.stem}.bridge-manifest.json")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    if not validation["valid"]:
        print(f"BRIDGE FAIL  errors={validation['errors']} manifest={manifest_path.name}", file=sys.stderr)
        return 1

    print(
        f"BRIDGE PASS  source={src.name} files={validation['fileCount']} "
        f"raw={str(validation['manifestRawSha256'])[:18]}... cloudWriteBack=False"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
