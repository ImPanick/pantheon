# SPDX-License-Identifier: AGPL-3.0-or-later
"""A status badge must not trigger every bridge, but moving the rail still must."""

from pathlib import Path
import shutil
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_a_bridge_reads_whole_class_names_and_ids(tmp_path):
    shutil.copy(ROOT / "static/js/hasBridge.js", tmp_path / "hasBridge.mjs")
    probe = tmp_path / "probe.mjs"
    probe.write_text(r"""
import assert from 'node:assert/strict';
import { matters } from './hasBridge.mjs';

function change(className, oldValue, id) {
  const target = { nodeType: 1, className, id };
  return matters([{ type: 'attributes', target, attributeName: 'class', oldValue }]);
}
assert.equal(change('icon-rail-btn active', 'icon-rail-btn', 'rail-research'), false);
assert.equal(change('sidebar-notif-dot', 'sidebar-notif-dot hidden', 'email-unread-dot'), false);
assert.equal(change('active', 'hidden', 'icon-rail'), true);
assert.equal(change('hidden', '', 'sidebar'), true);
assert.equal(change('x\tsidebar\ny', 'x', ''), true);
assert.equal(change('x', 'x  modal-right-docked', ''), true);
assert.equal(change({baseVal:'x compare-active'}, '', ''), true);
assert.equal(change('x', 'x', 'doc-version-panel'), true);
""", encoding="utf-8")
    subprocess.run(["node", str(probe)], cwd=tmp_path, timeout=30, check=True)
