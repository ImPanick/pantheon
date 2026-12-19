# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2593` — orjson's four advisories pass the blocking audit only as a dated, explained risk.

`pip-audit (blocking)` failed every pull request on `orjson` 3.13.0, which
`chromadb-client` brings in and which has no fixed release. The owner chose to
record the risk for thirty days (`D-2026-12-19-01`). These tests drive the
audit's own partition with the findings exactly as the job reported them, and
the offline pin checker against the real tree, rather than reading the files.
"""

from __future__ import annotations

import datetime
import importlib.util
import pathlib
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
IDS = ("PYSEC-2026-4403", "PYSEC-2026-4404", "PYSEC-2026-4405", "PYSEC-2026-4406")


def _audit():
    spec = importlib.util.spec_from_file_location(
        "pantheon_audit_dependencies", ROOT / ".pantheon" / "audit-dependencies.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(version: str) -> dict:
    return {"dependencies": [{"name": "orjson", "version": version, "vulns": [
        {"id": i, "fix_versions": [], "aliases": [], "description": ""} for i in IDS]}]}


def test_the_four_findings_are_suppressed_with_their_reasoning():
    audit = _audit()
    failures, suppressed, stale = audit.partition(_report("3.13.0"), audit._register())
    assert failures == [], failures
    assert sorted(v["id"] for _, _, v, _ in suppressed) == list(IDS)
    assert stale == []
    for _, _, _, entry in suppressed:
        assert entry["decision"] == "D-2026-12-19-01"


def test_another_orjson_version_is_a_new_finding():
    """The register reasons about 3.13.0 only; a bump without a re-read fails."""
    audit = _audit()
    failures, suppressed, _ = audit.partition(_report("3.13.1"), audit._register())
    assert sorted(v["id"] for _, _, v in failures) == list(IDS)
    assert suppressed == []


def test_a_fixed_release_turns_the_entries_stale():
    """When orjson ships a fix, the audit stops reporting the ids and the
    entries fail as stale, so the risk cannot outlive its finding."""
    audit = _audit()
    clean = {"dependencies": [{"name": "orjson", "version": "3.13.0", "vulns": []}]}
    _, _, stale = audit.partition(clean, audit._register())
    assert sorted(e["id"] for e in stale) == list(IDS)


def test_the_acceptance_lasts_thirty_days_and_the_pin_is_checked():
    audit = _audit()
    orjson = [e for e in audit._register() if e["package"] == "orjson"]
    assert {e["review_by"] for e in orjson} == {"2027-01-19"}
    assert (datetime.date(2027, 1, 19) - datetime.date(2026, 12, 19)).days <= 31
    result = subprocess.run([sys.executable, str(ROOT / ".pantheon" / "check-pins.py")],
                            cwd=str(ROOT), capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
