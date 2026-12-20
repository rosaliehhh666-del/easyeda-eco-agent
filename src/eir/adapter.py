"""EDA adapter: thin wrapper around the ``lceda-pro`` desktop CLI.

Verified facts (``docs/07-API核实记录.md`` API-5...API-12):

- there is no ``export`` subcommand; everything else goes through ``invoke``;
- a local folder ``.eprj3`` project is opened with
  ``open --path <index-or-dir> --headless true`` and closed with
  ``session close --session <id> --destroy true``;
- after ``open`` the project tree can be empty until ``dmt_Project.waitForReady``
  and possibly a short poll (``docs/07`` API-11);
- ``invoke --code-file`` runs the file body as the body of an async function.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Iterator

# Client gate (docs/02 P1; docs/03 §9)
MIN_CLIENT_VERSION: tuple[int, int, int] = (4, 1, 118)

_ENV_EXE_VARS = ("EIR_LCEDA_PRO_EXE", "LCEDA_PRO_EXE", "EASYEDA_PRO_CLI")
_EXE_NAMES = ("lceda-pro", "lceda-pro.exe", "easyeda-pro", "easyeda-pro.exe")
_DEFAULT_EXES = (
    r"C:\Program Files\lceda-pro\lceda-pro.exe",
    r"C:\Program Files (x86)\lceda-pro\lceda-pro.exe",
    r"C:\Program Files\easyeda-pro\easyeda-pro.exe",
)


class AdapterError(RuntimeError):
    """Transport/protocol failure while talking to the desktop client."""


def find_exe(exe: str | None = None) -> Path | None:
    """Locate ``lceda-pro``: explicit path > env vars > PATH > default folders."""
    if exe:
        candidate = Path(exe).expanduser()
        if candidate.is_file():
            return candidate
        found = shutil.which(str(exe))
        return Path(found) if found else None
    for var in _ENV_EXE_VARS:
        value = os.environ.get(var)
        if value and Path(value).expanduser().is_file():
            return Path(value).expanduser()
    for name in _EXE_NAMES:
        found = shutil.which(name)
        if found:
            return Path(found)
    for candidate in _DEFAULT_EXES:
        if Path(candidate).is_file():
            return Path(candidate)
    return None


def parse_json_output(stdout: str) -> dict[str, Any]:
    """Parse the JSON envelope printed by ``lceda-pro``; tolerate noise around it."""
    text = (stdout or "").strip()
    if not text:
        raise ValueError("empty output")
    start = text.find("{")
    if start < 0:
        raise ValueError("no JSON object found")
    decoder = json.JSONDecoder()
    obj, _end = decoder.raw_decode(text[start:])
    if not isinstance(obj, dict):
        raise ValueError(f"expected a JSON object, got {type(obj).__name__}")
    return obj


def parse_version(raw: str | None) -> tuple[int, int, int] | None:
    """Parse ``4.1.128.eafc08c8`` (or ``4.1.128``) into ``(4, 1, 128)``."""
    if not raw:
        return None
    match = re.match(r"^\s*(\d+)\.(\d+)\.(\d+)", str(raw))
    if not match:
        return None
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def format_version(version: tuple[int, int, int] | None) -> str | None:
    return ".".join(str(part) for part in version) if version else None


def resolve_project_index(project: str | os.PathLike[str]) -> Path:
    """Resolve a project folder or a ``.eprj3`` index path to the index file."""
    path = Path(project).expanduser().resolve()
    if path.is_dir():
        hits = sorted(p for p in path.iterdir() if p.is_file() and p.suffix.lower() == ".eprj3")
        if not hits:
            raise AdapterError(f"no .eprj3 index found in {path}")
        return hits[0].resolve()
    if path.is_file():
        return path
    raise AdapterError(f"project not found: {path}")


def is_local_folder_project(project: str | os.PathLike[str]) -> bool:
    """True when *project* is an existing local folder ``.eprj3`` project."""
    path = Path(project).expanduser()
    try:
        index = resolve_project_index(path)
    except AdapterError:
        return False
    return index.suffix.lower() == ".eprj3" and index.is_file()


class LcedaCLI:
    """Blocking wrapper over the ``lceda-pro`` CLI (JSON envelopes only)."""

    def __init__(self, exe: str | os.PathLike[str] | None = None, *, timeout: int = 60) -> None:
        found = find_exe(str(exe) if exe else None)
        if found is None:
            raise AdapterError(
                "lceda-pro executable not found; pass --exe PATH or set EIR_LCEDA_PRO_EXE"
            )
        self.exe = found
        self.timeout = timeout

    def run(self, *args: str, timeout: int | None = None) -> dict[str, Any]:
        cmd = [str(self.exe), *args]
        try:
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout or self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise AdapterError(f"lceda-pro {args[0] if args else ''} timed out after {exc.timeout}s") from exc
        except OSError as exc:
            raise AdapterError(f"cannot execute {self.exe}: {exc}") from exc
        stdout = proc.stdout or ""
        try:
            return parse_json_output(stdout)
        except ValueError as exc:
            stderr = (proc.stderr or "").strip()[:300]
            raise AdapterError(
                f"lceda-pro returned non-JSON (exit {proc.returncode}): {stderr or stdout[:300]!r}"
            ) from exc

    # --- low-level probes -------------------------------------------------
    def doctor(self) -> dict[str, Any]:
        return self.run("doctor", timeout=30)

    def mode(self) -> dict[str, Any]:
        return self.run("mode", "query", timeout=30)

    def version(self) -> str | None:
        value = self.doctor().get("value") or {}
        return value.get("bridgeVersion")

    # --- sessions ---------------------------------------------------------
    def open_project(self, project: str | os.PathLike[str], *, headless: bool = True) -> str:
        index = resolve_project_index(project)
        if not index.is_file():
            raise AdapterError(f"project not found: {index}")
        res = self.run(
            "open",
            "--path",
            str(index),
            "--headless",
            "true" if headless else "false",
            timeout=120,
        )
        if not res.get("ok"):
            raise AdapterError(f"open failed: {json.dumps(res.get('error'), ensure_ascii=False)[:400]}")
        session_id = (res.get("value") or {}).get("sessionId")
        if not session_id:
            raise AdapterError(f"open returned no sessionId: {json.dumps(res)[:300]}")
        return str(session_id)

    def close_session(self, session_id: str, *, destroy: bool = True) -> None:
        self.run(
            "session",
            "close",
            "--session",
            session_id,
            "--destroy",
            "true" if destroy else "false",
            timeout=30,
        )

    @contextmanager
    def session(self, project: str | os.PathLike[str], *, headless: bool = True) -> Iterator[str]:
        """Open a headless session and always destroy it on exit."""
        session_id = self.open_project(project, headless=headless)
        try:
            yield session_id
        finally:
            try:
                self.close_session(session_id, destroy=True)
            except AdapterError:
                pass

    def invoke(
        self,
        session_id: str,
        code: str,
        *,
        timeout_ms: int = 60_000,
        args: dict[str, Any] | None = None,
    ) -> Any:
        """Run *code* as an async function body inside the editor command space."""
        fd, code_path = tempfile.mkstemp(prefix="eir-invoke-", suffix=".js")
        try:
            with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                handle.write("'use strict';\n" + code + "\n")
            cmd = [
                "invoke",
                "--session",
                session_id,
                "--code-file",
                code_path,
                "--timeout",
                str(timeout_ms),
            ]
            if args is not None:
                cmd += ["--args", json.dumps(args, ensure_ascii=False)]
            res = self.run(*cmd, timeout=int(timeout_ms / 1000) + 30)
        finally:
            try:
                os.unlink(code_path)
            except OSError:
                pass
        if not res.get("ok"):
            raise AdapterError(
                f"invoke failed: {json.dumps(res.get('error'), ensure_ascii=False)[:400]}"
            )
        return res.get("value")
