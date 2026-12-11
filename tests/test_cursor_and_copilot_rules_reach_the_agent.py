# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2520` (`code-ide` P31) — the rules a project keeps for other editors reach the agent.

A project moved from Cursor or Copilot keeps its rules where those editors
read them: `.cursor/rules/*.mdc`, `.cursorrules` and
`.github/copilot-instructions.md`. Driven against the real workstation daemon
and with the workstation off, so what is asserted is what a turn carries:

  * a whole file (`.cursorrules`, Copilot's) is carried whole;
  * a Cursor rule marked `alwaysApply` is carried whole;
  * a rule with globs or a description is one line under "apply only
    sometimes", with its globs and description, and its body waits;
  * a rule with neither (Cursor's "manual") is left out;
  * a rule that resolves out of the workspace or into a sensitive folder is
    left out, and so is a symlinked `.cursor` folder;
  * the front matter is read as plain lines, and capped.
"""
from __future__ import annotations

import asyncio
import os
from pathlib import Path
from typing import Any, Dict

import pytest

from src import code_rules
from src.workstation_client import account_for
from tests.helpers.workstation_daemon import running_workstation


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return {"can_use_workstation": True, "can_use_bash": False}


@pytest.fixture
def people(monkeypatch):
    import core.auth
    monkeypatch.setattr(core.auth, "AuthManager", _Auth)


@pytest.fixture
def settings(monkeypatch):
    import src.settings as S
    from workstation import protocol as P
    real = S.get_setting
    values: Dict[str, Any] = {}
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    return values


@pytest.fixture
def ws(tmp_path):
    with running_workstation(tmp_path) as station:
        yield station


def _on(settings, ws):
    settings.update({"workstation_enabled": True, "workstation_url": ws.url,
                     "workstation_token": ws.token, "workstation_sudo": False})


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _rules(owner, workspace):
    m = asyncio.run(code_rules.context_message(owner, "s1", workspace))
    return m["content"] if m else ""


def _project(root: Path) -> None:
    _write(root / ".cursorrules", "CURSORRULES-WHOLE")
    _write(root / ".github/copilot-instructions.md", "COPILOT-WHOLE")
    _write(root / ".cursor/rules/style.mdc",
           "---\ndescription: House style\nglobs:\nalwaysApply: true\n---\nALWAYS-BODY")
    _write(root / ".cursor/rules/react.mdc",
           "---\ndescription: React components\nglobs: src/**/*.tsx, src/**/*.jsx\nalwaysApply: false\n---\nREACT-BODY")
    _write(root / ".cursor/rules/manual.mdc", "---\nalwaysApply: false\n---\nMANUAL-BODY")
    _write(root / ".cursor/rules/notes.txt", "NOT-A-RULE")


def _check(text: str) -> None:
    for whole in ("CURSORRULES-WHOLE", "COPILOT-WHOLE", "ALWAYS-BODY"):
        assert whole in text
    assert "### Cursor rules that apply only sometimes" in text
    line = next(l for l in text.splitlines() if "react.mdc" in l)
    assert "src/**/*.tsx" in line and "src/**/*.jsx" in line and "React components" in line
    for absent in ("REACT-BODY", "MANUAL-BODY", "manual.mdc", "NOT-A-RULE"):
        assert absent not in text


def test_the_front_matter_is_read_as_plain_lines():
    r = code_rules.parse_cursor_rule(".cursor/rules/a.mdc",
                                     "---\ndescription: \"Quoted\"\nglobs: [\"*.py\", 'tests/**']\nalwaysApply: TRUE\n---\nbody\n")
    assert (r.description, r.globs, r.always, r.body.strip()) == ("Quoted", ["*.py", "tests/**"], True, "body")
    r = code_rules.parse_cursor_rule("b.mdc", "---\nglobs:\n  - a/*.ts\n  - b/*.ts\n---\nx")
    assert r.globs == ["a/*.ts", "b/*.ts"] and r.always is False
    r = code_rules.parse_cursor_rule("c.md", "no front matter at all")
    assert (r.globs, r.always, r.body) == ([], False, "no front matter at all")
    many = ", ".join(f"g{i}/*" for i in range(40))
    r = code_rules.parse_cursor_rule("d.mdc", f"---\ndescription: {'x' * 999}\nglobs: {many}\n---\n")
    assert len(r.description) <= 300 and len(r.globs) <= 12


def test_in_the_workstation(ws, settings, people):
    _on(settings, ws)
    home = ws.root / account_for("ann")
    _project(home / "p")
    _check(_rules("ann", str(home / "p")))


def test_with_the_workstation_off(tmp_path, settings):
    settings.update({"workstation_enabled": False})
    _project(tmp_path / "p")
    _check(_rules("ann", os.path.realpath(tmp_path / "p")))


def test_a_symlinked_rule_or_folder_is_left_out(tmp_path, settings):
    settings.update({"workstation_enabled": False})
    secret = tmp_path / "outside"
    _write(secret / "leak.mdc", "---\nalwaysApply: true\n---\nLEAK-BODY")
    _write(secret / "rules/also.mdc", "---\nalwaysApply: true\n---\nALSO-LEAK")
    p = tmp_path / "p"
    _write(p / "AGENTS.md", "KEPT")
    (p / ".cursor/rules").mkdir(parents=True)
    (p / ".cursor/rules/leak.mdc").symlink_to(secret / "leak.mdc")
    text = _rules("ann", os.path.realpath(p))
    assert "KEPT" in text and "LEAK-BODY" not in text
    q = tmp_path / "q"
    _write(q / "AGENTS.md", "KEPT")
    q.joinpath(".cursor").symlink_to(secret)
    assert "ALSO-LEAK" not in _rules("ann", os.path.realpath(q))


def test_a_symlinked_rule_is_left_out_in_the_workstation(ws, settings, people):
    _on(settings, ws)
    home = ws.root / account_for("ann")
    _write(home / ".ssh/x.mdc", "---\nalwaysApply: true\n---\nSSH-LEAK")
    _write(home / "p/AGENTS.md", "KEPT")
    (home / "p/.cursor/rules").mkdir(parents=True)
    (home / "p/.cursor/rules/x.mdc").symlink_to(home / ".ssh/x.mdc")
    (home / "p/.cursorrules").symlink_to(home / ".ssh/x.mdc")
    text = _rules("ann", str(home / "p"))
    assert "KEPT" in text and "SSH-LEAK" not in text
