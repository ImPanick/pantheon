# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2524` — the Code window's terminal follows the open project.

Closing a project left its terminal on screen, prompt still in the closed
folder, and opening another project showed the old one's shells beside the
new. A terminal belongs to the folder it started in (the workstation reports
it as `cwd`), so the panel shows only the open project's terminals; the others
keep running and come back when their project opens again. A project reached
through a link in the home is the same project as the folder the link points
at, so the window hands the panel both, and keeps one recent entry for it.

The rule itself (`projectRoots`, `inProject`) runs under node; the wiring is
pinned in the source, since the panel needs a page to draw.
"""
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
TERM = (ROOT / "static" / "js" / "codeTerminal.js").read_text(encoding="utf-8")
WIN = (ROOT / "static" / "js" / "codeWindow.js").read_text(encoding="utf-8")

SCRIPT = r"""
import { inProject, projectRoots } from './codeTerminal.js';
const roots = projectRoots('/home/pw-p/keystone-inc/', '/projects/p/keystone-inc');
const out = {
  roots,
  same: projectRoots('/projects/p/a', '/projects/p/a/'),
  none: projectRoots('', null, undefined),
  slash: projectRoots('/'),
  real: inProject('/projects/p/keystone-inc', roots),
  link: inProject('/home/pw-p/keystone-inc', roots),
  inside: inProject('/projects/p/keystone-inc/web/src', roots),
  trailing: inProject('/projects/p/keystone-inc/', roots),
  other: inProject('/projects/p/pantheon', roots),
  prefix: inProject('/projects/p/keystone-inc-old', roots),
  closed: inProject('/projects/p/keystone-inc', []),
  closedUnknown: inProject('', []),
  unknown: inProject('', roots),
  root: inProject('/anything', projectRoots('/')),
};
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    if not shutil.which("node"):
        pytest.skip("node binary not on PATH")
    d = tmp_path_factory.mktemp("code-terminal-project")
    shutil.copy(ROOT / "static" / "js" / "codeTerminal.js", d / "codeTerminal.js")
    (d / "ui.js").write_text("export default { copyToClipboard() {} };\n", encoding="utf-8")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_the_open_project_is_its_picked_and_its_real_folder_once_each(result):
    assert result["roots"] == ["/home/pw-p/keystone-inc", "/projects/p/keystone-inc"]
    assert result["same"] == ["/projects/p/a"]
    assert result["none"] == []
    assert result["slash"] == ["/"]


def test_a_terminal_shows_only_in_the_project_it_started_in(result):
    assert result["real"] is True and result["link"] is True
    assert result["inside"] is True and result["trailing"] is True
    assert result["other"] is False
    # a folder that only shares the start of the name is another project
    assert result["prefix"] is False
    assert result["root"] is True


def test_with_no_project_open_no_terminal_shows(result):
    assert result["closed"] is False and result["closedUnknown"] is False
    # a workstation too old to report the folder keeps its terminals shown
    assert result["unknown"] is True


def test_the_panel_filters_its_tabs_by_the_open_project():
    assert "cwd: typeof proc.cwd === 'string'" in TERM
    assert "function _shown(s) { return !s.hiddenTab && _here(s); }" in TERM
    assert "if (!_shown(s)) continue;" in TERM
    assert "empty.hidden = [...sessions.values()].some(_shown);" in TERM
    assert "count: () => [...sessions.values()].filter(_shown).length" in TERM
    # nothing chooses a tab of another project as the one in front
    assert "!o.hiddenTab" not in TERM
    assert "find((s) => !s.hiddenTab)" not in TERM
    # a `!command` from the chat never runs in a closed project's shell
    assert "s.kind !== 'pty' || !_here(s)" in TERM
    body = TERM[TERM.index("function setProject(project, real)"):]
    body = body[:body.index("\n  }\n") + 4]
    assert "_roots = projectRoots(project, real);" in body
    assert "o.host.hidden = o.id !== _active" in body
    assert "newTerminal()" in body and "!node.hidden" in body
    assert re.search(r"^\s+setProject,$", TERM, re.M)


def test_the_window_tells_the_terminal_when_the_project_changes():
    close = WIN[WIN.index("async function _closeProject()"):]
    close = close[:close.index("\n}\n")]
    assert "_term.setProject('', '')" in close
    opened = WIN[WIN.index("async function _setProject(path)"):]
    opened = opened[:opened.index("\n}\n")]
    assert "top = await _loadDir('');" in opened
    assert "top.project" in opened
    assert "_term.setProject(path, _projectRoot)" in opened
    # a project that fails to open leaves the terminal with no project
    failed = opened[opened.index("} catch (e) {"):opened.index("if (gen !== _gen) return;\n  _status('');")]
    assert "_term.setProject('', '')" in failed
    # a panel built while a project is open starts in it
    assert "if (_project) _term.setProject(_project, _projectRoot);" in WIN


def test_one_folder_keeps_one_recent_entry():
    opened = WIN[WIN.index("async function _setProject(path)"):]
    opened = opened[:opened.index("\n}\n")]
    assert ("const recent = [_projectRoot, ...(_settings.recent_projects || [])"
            ".filter((p) => p !== path && p !== _projectRoot)].slice(0, 10);") in opened
