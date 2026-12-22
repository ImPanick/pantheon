# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2639` — Pillow's ImageMath advisory passes the blocking audit only as a dated, explained risk.

`pip-audit (blocking)` failed every branch on CVE-2026-137940 against Pillow
13.0.0, which has no fixed release. The owner chose to record the risk for
thirty days (`D-2026-12-22-01`). These tests drive the audit's own partition
with the finding as the job reported it, check that nothing in Pantheon calls
`ImageMath`, and run the offline pin checker against the real tree.
"""

from __future__ import annotations

import datetime
import importlib.util
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
ID, ALIAS = "CVE-2026-137940", "GHSA-rr9w-vmjp-9cg9"


def _audit():
    spec = importlib.util.spec_from_file_location(
        "pantheon_audit_dependencies", ROOT / ".pantheon" / "audit-dependencies.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _report(version: str, vid: str = ID, aliases=(ALIAS,)) -> dict:
    return {"dependencies": [{"name": "pillow", "version": version, "vulns": [
        {"id": vid, "fix_versions": [], "aliases": list(aliases), "description": ""}]}]}


def test_the_finding_is_suppressed_with_its_reasoning():
    audit = _audit()
    failures, suppressed, stale = audit.partition(_report("13.0.0"), audit._register())
    assert failures == [] and stale == [], (failures, stale)
    ((_, _, vuln, entry),) = suppressed
    assert vuln["id"] == ID and entry["decision"] == "D-2026-12-22-01"


def test_it_is_matched_by_its_github_id_too():
    """pip-audit has reported the same advisory under either name."""
    audit = _audit()
    failures, suppressed, _ = audit.partition(_report("13.0.0", ALIAS, (ID,)), audit._register())
    assert failures == [] and len(suppressed) == 1


def test_another_pillow_version_is_a_new_finding():
    audit = _audit()
    failures, suppressed, _ = audit.partition(_report("13.0.1"), audit._register())
    assert [v["id"] for _, _, v in failures] == [ID] and suppressed == []


def test_a_fixed_release_turns_the_entry_stale():
    audit = _audit()
    clean = {"dependencies": [{"name": "pillow", "version": "13.0.0", "vulns": []}]}
    _, _, stale = audit.partition(clean, audit._register())
    assert [e["id"] for e in stale] == [ID]


def test_pantheon_never_calls_imagemath():
    """The reason the risk is accepted, checked where it would stop being true."""
    calls = re.compile(r"\bImageMath\b")
    found = []
    for folder in ("app.py", "src", "routes", "core", "services", "integrations", "mcp_servers",
                   "netagent", "workstation", "companion", "voice", "scripts", "launcher.py"):
        path = ROOT / folder
        files = [path] if path.is_file() else (path.rglob("*.py") if path.is_dir() else [])
        for f in files:
            if calls.search(f.read_text(encoding="utf-8", errors="ignore")):
                found.append(str(f.relative_to(ROOT)))
    assert found == [], found


def test_the_acceptance_lasts_thirty_days_and_the_pin_is_checked():
    audit = _audit()
    (entry,) = [e for e in audit._register() if e["package"] == "pillow"]
    assert entry["review_by"] == "2027-01-21"
    assert (datetime.date(2027, 1, 21) - datetime.date(2026, 12, 22)).days <= 31
    result = subprocess.run([sys.executable, str(ROOT / ".pantheon" / "check-pins.py")],
                            cwd=str(ROOT), capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
