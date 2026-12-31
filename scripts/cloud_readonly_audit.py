#!/usr/bin/env python3
"""Read-only cloud project audit via easyeda-gateway (V2 Scheme A).

Reads a Protel2 netlist (either live via `bridge.mjs call eda_check get_netlist`
or offline from a saved JSON/text file), parses it into a `snapshot/v1`-compatible
read-only snapshot WITHOUT switching tabs or writing to the cloud project, and
flags basic cross-layer footprint/3D-model/supplier-footprint desync candidates.

Zero modifications to frozen `src/eir/` core files.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

DEFAULT_BRIDGE = Path.home() / ".easyeda-gateway" / "bridge.mjs"
_GENERIC_LABELS = {"", "-", "--", "SMD", "THT", "DIP", "插件", "贴片"}
_SIZE_CODE_RE = re.compile(r"(?<!\d)(0201|0402|0603|0805|1206|1210|2010|2512)(?!\d)")


def _net_identity(endpoints: list[str]) -> str:
    payload = "\n".join(sorted(endpoints)).encode("utf-8")
    return "sha256:" + hashlib.sha256(payload).hexdigest()


def parse_protel2_netlist(
    netlist_text: str,
    *,
    project_name: str = "cloud-project",
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Parse an EasyEDA Pro Protel2 netlist into (snapshot/v1 dict, desync_candidates)."""
    lines = [line.strip() for line in netlist_text.splitlines()]
    components: list[dict[str, Any]] = []
    comp_map: dict[str, dict[str, Any]] = {}
    desync_candidates: list[dict[str, Any]] = []
    nets: list[dict[str, Any]] = []

    i = 0
    n = len(lines)
    while i < n:
        line = lines[i]
        if line == "[":
            i += 1
            props: dict[str, str] = {}
            while i < n and lines[i] != "]":
                key = lines[i]
                if not key or key == "*":
                    i += 1
                    continue
                val = lines[i + 1] if i + 1 < n and lines[i + 1] != "]" else ""
                props.setdefault(key, val)
                i += 2
            ref = (props.get("DESIGNATOR") or props.get("Designator") or "").strip()
            if ref:
                footprint = (props.get("FOOTPRINT") or "").strip()
                parttype = (props.get("PARTTYPE") or "").strip()
                value = (props.get("Value") or parttype or "").strip()
                mpn = (props.get("Manufacturer Part") or "").strip()
                supplier_part = (props.get("Supplier Part") or "").strip()
                supplier_fp = (props.get("Supplier Footprint") or "").strip()
                model3d = (props.get("3D Model Title") or "").strip()
                comp = {
                    "ref": ref,
                    "device": (props.get("Device") or "").strip(),
                    "symbol": (props.get("Symbol") or "").strip(),
                    "footprint": footprint,
                    "footprintName": footprint,
                    "value": value,
                    "manufacturerPart": mpn,
                    "supplierPart": supplier_part,
                    "pinNumbers": [],
                    "cloudMeta": {
                        "source": "easyeda-gateway-readonly",
                        "supplierFootprint": supplier_fp,
                        "model3DTitle": model3d,
                    },
                }
                components.append(comp)
                comp_map[ref] = comp

                # Conservative 4-layer SMD size-code desync check (e.g. C0603 vs C0805_...)
                fp_codes = set(_SIZE_CODE_RE.findall(footprint))
                m3d_codes = set(_SIZE_CODE_RE.findall(model3d))
                sfp_codes = (
                    set(_SIZE_CODE_RE.findall(supplier_fp))
                    if supplier_fp not in _GENERIC_LABELS
                    else set()
                )
                all_codes = fp_codes | m3d_codes | sfp_codes
                if len(all_codes) > 1:
                    desync_candidates.append(
                        {
                            "ref": ref,
                            "value": value,
                            "manufacturerPart": mpn,
                            "supplierPart": supplier_part,
                            "footprint": footprint,
                            "model3DTitle": model3d,
                            "supplierFootprint": supplier_fp,
                            "sizeCodesFound": sorted(all_codes),
                            "status": "needs_review",
                        }
                    )
        elif line == "(":
            i += 1
            if i >= n:
                break
            net_name = lines[i]
            i += 1
            endpoints: list[str] = []
            while i < n and lines[i] != ")":
                entry = lines[i]
                if entry:
                    token = entry.split()[0]
                    if "-" in token:
                        ref_part, pin_part = token.rsplit("-", 1)
                        ep = f"{ref_part}.{pin_part}"
                        endpoints.append(ep)
                        if ref_part in comp_map:
                            pins = comp_map[ref_part]["pinNumbers"]
                            if pin_part not in pins:
                                pins.append(pin_part)
                i += 1
            if endpoints:
                nets.append(
                    {
                        "label": net_name,
                        "labels": [net_name] if net_name else [],
                        "endpoints": sorted(set(endpoints)),
                        "identity": _net_identity(sorted(set(endpoints))),
                    }
                )
        i += 1

    for comp in components:
        comp["pinNumbers"].sort()

    snapshot = {
        "schema": "snapshot/v1",
        "source": "easyeda-gateway-readonly",
        "readOnly": True,
        "project": {"name": project_name},
        "components": sorted(components, key=lambda c: c["ref"]),
        "nets": sorted(nets, key=lambda x: x["label"]),
    }
    return snapshot, sorted(desync_candidates, key=lambda d: d["ref"])


def _call_bridge(bridge: Path, tool: str, args: dict[str, Any]) -> dict[str, Any]:
    cmd = ["node", str(bridge), "call", tool, json.dumps(args, ensure_ascii=False)]
    res = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", timeout=60)
    if res.returncode != 0:
        raise RuntimeError(f"bridge call {tool} failed (exit {res.returncode}): {res.stderr or res.stdout}")
    data = json.loads(res.stdout)
    if not isinstance(data, dict):
        raise RuntimeError(f"unexpected bridge response for {tool}")
    return data


def _extract_netlist_text(raw_text: str) -> str:
    stripped = raw_text.lstrip()
    if stripped.startswith("{"):
        payload = json.loads(raw_text)
        if not isinstance(payload, dict) or "netlist" not in payload:
            raise ValueError("JSON netlist file must contain a 'netlist' field")
        return str(payload["netlist"])
    return raw_text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    src = parser.add_mutually_exclusive_group(required=True)
    src.add_argument("--live", action="store_true", help="read from connected EasyEDA Pro via easyeda-gateway")
    src.add_argument("--netlist-file", type=Path, help="saved get_netlist JSON or raw Protel2 netlist file")
    parser.add_argument("--bridge", type=Path, default=DEFAULT_BRIDGE, help="path to easyeda-gateway bridge.mjs")
    parser.add_argument("--project-name", default=None, help="override project name in output snapshot")
    parser.add_argument("--out", required=True, type=Path, help="output directory for read-only audit artifacts")
    args = parser.parse_args(argv)

    project_name = args.project_name or "cloud-project"
    pages_summary: list[dict[str, Any]] = []
    if args.live:
        status = _call_bridge(args.bridge, "eda_project", {"action": "get_status"})
        if not args.project_name:
            project_name = str((status.get("project") or {}).get("name") or project_name)
        pages_summary = status.get("pages") or []
        netlist_resp = _call_bridge(args.bridge, "eda_check", {"action": "get_netlist"})
        netlist_text = str(netlist_resp.get("netlist") or "")
        if not netlist_text:
            print("cloud-readonly-audit: empty netlist returned", file=sys.stderr)
            return 2
    else:
        netlist_text = _extract_netlist_text(args.netlist_file.read_text(encoding="utf-8"))

    snapshot, desync_candidates = parse_protel2_netlist(netlist_text, project_name=project_name)
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    snap_path = out_dir / "cloud_snapshot.json"
    summary_path = out_dir / "audit_summary.json"
    snap_path.write_text(json.dumps(snapshot, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    summary = {
        "schema": "cloud-readonly-audit/v1",
        "mode": "live" if args.live else "offline_file",
        "readOnly": True,
        "cloudWrites": 0,
        "projectName": project_name,
        "pagesCount": len(pages_summary),
        "components": len(snapshot["components"]),
        "nets": len(snapshot["nets"]),
        "netlistSha256": hashlib.sha256(netlist_text.encode("utf-8")).hexdigest(),
        "desyncCandidatesCount": len(desync_candidates),
        "desyncCandidates": desync_candidates,
    }
    summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"CLOUD-READONLY-AUDIT OK components={summary['components']} "
        f"nets={summary['nets']} desync_candidates={summary['desyncCandidatesCount']} out={out_dir}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
