"""Validation tests for docs/metrics.json and docs/dashboard.html outputs."""
from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
METRICS_PATH = ROOT / "docs" / "metrics.json"
DASHBOARD_PATH = ROOT / "docs" / "dashboard.html"


_SECRET_PATTERNS = (
    r"\bsk-[A-Za-z0-9]{10,}",
    r"\borg-[A-Za-z0-9]{10,}",
    r"\bproj-[A-Za-z0-9]{10,}",
    r"<ak-[^>]+>",
    r"\bak-[A-Za-z0-9]{10,}",
)


class DashboardArtifactsTest(unittest.TestCase):
    def test_metrics_json_structure_and_no_secrets(self) -> None:
        raw = METRICS_PATH.read_text(encoding="utf-8")
        data = json.loads(raw)
        for key in (
            "schema",
            "unitTests",
            "selftest",
            "matrix",
            "realBoards",
            "interceptionDemo",
            "interceptionScenarios",
            "hashesAndProofs",
            "realLlm",
            "realLlmPower",
            "llmBoundary",
        ):
            self.assertIn(key, data)
        for pattern in _SECRET_PATTERNS:
            self.assertIsNone(re.search(pattern, raw), f"matched forbidden pattern: {pattern}")

    def test_dashboard_html_is_self_contained_with_all_panels(self) -> None:
        html_text = DASHBOARD_PATH.read_text(encoding="utf-8")
        for marker in (
            'id="panel-rounds"',
            'id="panel-interception"',
            'id="panel-proofs"',
            'id="panel-boundary"',
        ):
            self.assertIn(marker, html_text)
        # Ensure no external scripts or stylesheets
        self.assertIsNone(re.search(r'<script[^>]+src=["\']https?://', html_text, re.IGNORECASE))
        self.assertIsNone(re.search(r'<link[^>]+href=["\']https?://', html_text, re.IGNORECASE))
        for pattern in _SECRET_PATTERNS:
            self.assertIsNone(re.search(pattern, html_text), f"matched forbidden pattern: {pattern}")


if __name__ == "__main__":
    unittest.main()
