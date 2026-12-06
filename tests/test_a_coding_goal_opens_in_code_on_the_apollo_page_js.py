# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Apollo page opens a coding goal's project in the Code window, live.

The owner's Keystone test (2026-12-05): a coding goal "must use the IDE...
So the user can see everything in real-time as well." A goal that writes code
carries its project once its lead's run starts there
(`tests/test_a_coding_goal_works_in_a_project_you_watch_in_code.py`). Checked
here, under node with the page's own modules:
  * the page opens that project in Code once per goal, while it is worked on,
    and never on a phone, where the window would cover the page;
  * the goal's board has a Watch in Code button, and the page asks the Code
    window to follow the agent (Watch) after opening the project;
  * the Code window takes both calls before it has loaded once.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _pick(tasks, opened, phone):
    script = ("import * as D from './static/js/apolloDeckModel.js';"
              f"const t = D.codeToOpen({json.dumps(tasks)}, {json.dumps(opened)}, {json.dumps(phone)});"
              "console.log(JSON.stringify(t ? t.id : null));")
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


KEYSTONE = {"id": "g1", "state": "working", "parent_id": None,
            "code_project": {"path": "/home/ada/projects/keystone-inc", "name": "keystone-inc"}}


def test_a_coding_goal_at_work_opens_once_and_never_on_a_phone():
    assert _pick([KEYSTONE], [], False) == "g1"
    assert _pick([KEYSTONE], ["g1"], False) is None, "once per goal"
    assert _pick([KEYSTONE], [], True) is None, "not on a phone"
    assert _pick([dict(KEYSTONE, state="needs_you")], [], False) is None
    assert _pick([dict(KEYSTONE, code_project=None)], [], False) is None
    assert _pick([dict(KEYSTONE, parent_id="g0")], [], False) is None


def test_the_board_offers_watch_in_code_and_the_page_follows_the_agent():
    deck = (JS / "apolloDeck.js").read_text()
    assert "_followCode(tasks);" in deck and "'Watch in Code'" in deck
    assert "code.project({ path: p.path, goal: task.id })" in deck and "code.watch()" in deck
    window = (JS / "codeWindow.js").read_text()
    assert "export function watch()" in window
    assert "state, project, watch, openWindow" in window
    stub = (JS / "cockpitWorkspace.js").read_text()
    assert "project: pass('project'), watch: pass('watch')" in stub
