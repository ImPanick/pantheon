# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2326` (`code-ide` P6) — the repo map: the project's most-used definitions,
ranked across its files, given to the agent each turn (`src/code_repomap.py`,
`src/code_repomap_worker.py`). Pinned:

  * a definition used from many files ranks above one used from none, and the
    map names each file once with its definitions' lines;
  * the files the chat has worked in pull the map towards what they use;
  * ignored folders (`node_modules`, what `.gitignore` names) are not mapped,
    and test files rank below the code they test;
  * the budget is kept, and a second build rescans nothing until a file
    changes, when only that file is read again;
  * run as Pantheon runs it (`python3 -I -`, the source on stdin, the input one argument), it answers
    one JSON line;
  * through a real workstation daemon, the turn's block is untrusted reference
    data that does not arm the tool gate, and an agent's write makes the next
    turn's map fresh and leaning towards the file written;
  * the turn builds the map beside the rules and injects it with them.
"""
from __future__ import annotations

import asyncio
import importlib.util
import inspect
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict

import pytest

ROOT = Path(__file__).resolve().parents[1]
WORKER = ROOT / "src" / "code_repomap_worker.py"


def _worker():
    spec = importlib.util.spec_from_file_location("repomap_worker_under_test", WORKER)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _project(root: Path, *, git: bool = True) -> Path:
    files = {
        "pkg/models.py": ("class UserAccount:\n    def __init__(self, name):\n        self.name = name\n\n\n"
                          "def orphan_helper_function():\n    return 1\n"),
        "pkg/settings.py": "def load_settings_file(path):\n    return {}\n",
        "app.py": ("from pkg.models import UserAccount\nfrom pkg.settings import load_settings_file\n\n\n"
                   "def main():\n    a = UserAccount('a')\n    b = UserAccount('b')\n"
                   "    load_settings_file('x')\n    return a, b\n"),
        "cli.py": "from pkg.models import UserAccount\n\n\ndef run_cli():\n    return UserAccount('c')\n",
        "web/server.js": ("export function startServer(port) {\n  return port;\n}\n\n"
                          "export class RequestRouter {\n  route(path) {\n    return path;\n  }\n}\n"),
        "web/main.js": "import { startServer, RequestRouter } from './server.js';\nstartServer(8000);\n"
                       "new RequestRouter();\n",
        "tests/test_models.py": ("from pkg.models import UserAccount\n\n\ndef test_user_account_named():\n"
                                 "    assert UserAccount('z').name == 'z'\n"),
        "node_modules/lib/index.js": "export function vendoredThing() {}\n",
        "generated/out.py": "def generated_function_name():\n    pass\n",
        ".gitignore": "generated/\n",
    }
    for rel, text in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    if git and shutil.which("git"):
        subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    return root


@pytest.fixture
def home(tmp_path, monkeypatch):
    h = tmp_path / "home"
    h.mkdir()
    monkeypatch.setenv("HOME", str(h))
    return h


def _build(W, root: Path, focus=(), budget=4000):
    files = W.list_files(str(root))
    scans, scanned, cached = W.load_scans(str(root), files)
    fr, dr = W.rank(scans, list(focus))
    text, n = W.render(scans, fr, dr, budget)
    return files, text, scanned, cached, fr, dr


def test_a_name_used_from_many_files_ranks_first_and_each_file_is_named_once(tmp_path, home):
    W = _worker()
    root = _project(tmp_path / "proj")
    files, text, *_ , fr, dr = _build(W, root)
    assert "pkg/models.py:" in text and "pkg/settings.py:" in text
    assert text.count("pkg/models.py:") == 1
    assert "    1│ class UserAccount:" in text
    # UserAccount is used from three files, load_settings_file from one, the orphan from none.
    assert dr[("pkg/models.py", "UserAccount")] > dr[("pkg/settings.py", "load_settings_file")]
    assert ("pkg/models.py", "orphan_helper_function") not in dr
    assert text.index("pkg/models.py:") < text.index("pkg/settings.py:")
    # JavaScript is mapped by the same rules.
    assert "web/server.js:" in text and "startServer" in text and "RequestRouter" in text


def test_ignored_folders_are_not_mapped_and_tests_rank_below_code(tmp_path, home):
    W = _worker()
    root = _project(tmp_path / "proj")
    files, text, *_ , fr, dr = _build(W, root)
    assert not any(f.startswith("node_modules/") for f in files)
    if shutil.which("git"):
        assert "generated/out.py" not in files
    assert fr["tests/test_models.py"] < fr["pkg/models.py"]
    # Not a repository: the walk still leaves dependency folders out.
    plain = _project(tmp_path / "plain", git=False)
    assert not any(f.startswith("node_modules/") for f in W.list_files(str(plain)))


def test_the_chats_files_pull_the_map_towards_what_they_use(tmp_path, home):
    W = _worker()
    root = _project(tmp_path / "proj")
    _, _, _, _, cold, _ = _build(W, root)
    _, _, _, _, warm, _ = _build(W, root, focus=["web/main.js"])
    assert warm["web/server.js"] / warm["pkg/models.py"] > cold["web/server.js"] / cold["pkg/models.py"]


def test_the_budget_is_kept_and_only_a_changed_file_is_read_again(tmp_path, home):
    W = _worker()
    root = _project(tmp_path / "proj")
    for i in range(60):
        (root / f"mod_{i}.py").write_text(f"def function_number_{i}(x):\n    return UserAccount(x)\n")
    files, text, scanned, cached, *_ = _build(W, root, budget=600)
    assert len(text) <= 600 + 200          # one entry may round over by its own length at most
    assert scanned == len([f for f in files]) and cached == 0
    _, _, scanned2, cached2, *_ = _build(W, root, budget=600)
    assert scanned2 == 0 and cached2 == scanned
    (root / "app.py").write_text((root / "app.py").read_text() + "\n\ndef added_later_function():\n    pass\n")
    _, _, scanned3, _, *_ = _build(W, root, budget=600)
    assert scanned3 == 1
    cache = list((home / ".cache" / "pantheon" / "repomap").iterdir())
    assert len(cache) == 1 and (cache[0].stat().st_mode & 0o077) == 0


def test_run_as_pantheon_runs_it_it_answers_one_json_line(tmp_path, home):
    root = _project(tmp_path / "proj")
    env = {**os.environ, "HOME": str(home)}
    arg = json.dumps({"root": str(root), "focus": ["app.py"], "budget": 3000})
    done = subprocess.run([sys.executable, "-I", "-", arg], input=WORKER.read_text(), cwd=root, env=env,
                          capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    got = json.loads(done.stdout.strip().splitlines()[-1])
    assert set(got) == {"text", "files", "symbols", "scanned", "cached", "ms"}
    assert "class UserAccount" in got["text"] and got["files"] >= 7


# ── through a real workstation daemon ───────────────────────────────────────

class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return {"can_use_workstation": True, "can_use_bash": False}


@pytest.fixture
def station(tmp_path, monkeypatch):
    import core.auth
    import src.code_repomap as R
    import src.settings as S
    from src.workstation_client import account_for
    from tests.helpers.workstation_daemon import running_workstation
    from workstation import protocol as P
    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    R._maps.clear()
    R._focus.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        home = ws.root / account_for("ann")
        _project(home / "proj")
        yield type("Station", (), {"home": home, "root": str(home / "proj")})
    R._maps.clear()
    R._focus.clear()


def test_the_turn_gets_the_map_as_reference_data_and_a_write_refreshes_it(station):
    from src import code_repomap as R
    from src.agent_tools.workstation_tools import run_in_workstation
    from src.prompt_security import is_untrusted_context_content

    async def go():
        msg = await R.context_message("ann", "s1", station.root)
        assert msg is not None
        assert is_untrusted_context_content(msg["content"])
        assert msg["metadata"]["tool_gate_untrusted"] is False
        assert "class UserAccount" in msg["content"] and "pkg/models.py:" in msg["content"]
        assert "web/server.js" in msg["content"]
        # The agent writes a file: the next map is built afresh, leaning to it.
        _, result = await run_in_workstation(
            "write_file", json.dumps({"path": "web/extra.js",
                                      "content": "export function freshlyWrittenThing() {}\n"
                                                 "startServer(1); startServer(2);\n"}),
            owner="ann", session_id="s1", workspace=station.root)
        assert not result.get("error"), result
        from src.agent_tools import subprocess_tools as sp
        from src.workstation_client import account_for
        chat = sp.chat_key("workstation", account_for("ann"), "s1")
        assert R.focus_of(chat, station.root) == ["web/extra.js"]
        again = await R.context_message("ann", "s1", station.root)
        assert again is not None and "web/extra.js" in again["content"]
        # Nobody's workspace, no map; another person's chat has no focus here.
        assert await R.context_message("ann", "s1", None) is None
        assert R.focus_of(sp.chat_key("workstation", account_for("cal"), "s1"), station.root) == []

    asyncio.run(go())


def test_the_turn_builds_the_map_beside_the_rules_and_injects_it_with_them():
    import src.agent_loop as al
    src = inspect.getsource(al)
    assert "code_rules.context_message(owner, session_id, workspace),\n" \
           "            code_repomap.context_message(owner, session_id, workspace))" in src
    assert "repo_map=_repo_map_msg" in src
    assert src.index("merged.insert(last_user_idx, {**project_rules") < \
        src.index("merged.insert(last_user_idx, {**repo_map")
