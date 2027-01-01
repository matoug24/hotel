"""Regression checks for installed package matching and CI decisions."""
import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

import check_advisories as checks


class AdvisoryChecks(unittest.TestCase):
    def test_production_and_development(self):
        self.assertEqual(checks.decision(checks.HIGH, "ecdsa@0.19.1", "high", True), "Known risk")
        self.assertEqual(checks.decision(checks.HIGH, "ecdsa@0.19.2", "high", True), "Block")
        self.assertEqual(checks.decision("new", "ecdsa@0.19.1", "high", True), "Block")
        self.assertEqual(checks.decision("new", "tools@1", "high", False), "Review")
        self.assertEqual(checks.decision("new", "tools@1", "critical", False), "Block")
        self.assertEqual(checks.decision(checks.KNOWN, "other@1", "critical", True), "Block")
        findings = {("first", "app@1"): "medium", ("second", "tools@1"): "high"}
        code, text = checks.report(findings, {"app@1"}, {"app@1", "tools@1"})
        self.assertEqual(code, 0)
        self.assertIn("Development", text)
        findings["fresh", "app@1"] = "high"
        self.assertEqual(checks.report(findings, {"app@1"}, {"app@1", "tools@1"})[0], 1)

    def test_inventory_and_failed_scan(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "inventory.json"
            path.write_text(json.dumps([dict(name="Direct", version="1"),
                                        dict(name="Indirect_Lib", version="2")]))
            self.assertEqual(checks.installed(path, ["direct@1"]), {"direct@1", "indirect-lib@2"})
            with self.assertRaises(ValueError):
                checks.installed(path, ["direct@2"])
            output = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_STEP_SUMMARY": ""}), redirect_stdout(output), \
                    patch.object(checks, "pins", return_value=["direct@1"]), \
                    patch.object(checks, "scan", side_effect=TimeoutError("private data")):
                self.assertEqual(checks.main(path, path), 2)
            self.assertIn("Scan incomplete", output.getvalue())
            self.assertNotIn("private data", output.getvalue())

    def test_pages_duplicates_and_versions(self):
        def response(payload, link=""):
            stream = io.BytesIO(json.dumps(payload).encode())
            stream.headers = {"Link": link}
            return stream

        row = dict(ghsa_id="GHSA-aaaa-bbbb-cccc", severity="high", vulnerabilities=[
            dict(package=dict(name="Example_lib", ecosystem="pip"), vulnerable_version_range="< 2")
        ])
        link = '<https://api.github.com/advisories?page=2>; rel="next"'
        with patch.object(checks, "urlopen", side_effect=[
            response([dict(row, withdrawn_at="2026-01-01")], link), response([row, row])
        ]):
            self.assertEqual(checks.scan({"example-lib@1", "example-lib@2"}),
                             {(row["ghsa_id"], "example-lib@1"): "high"})
        with patch.object(checks, "urlopen", return_value=response({"message": "error"})):
            with self.assertRaises(RuntimeError):
                checks.scan({"example-lib@1"})
