# SPDX-License-Identifier: AGPL-3.0-or-later
"""A name held for a renamed person is theirs until they go.

With a workstation, a rename leaves the person's home and projects under the
name they had, and the name is held. *Left behind* says whose it is and offers
no Erase, the server refuses one, and removing the person erases what their
earlier names still hold and frees those names.
"""
from __future__ import annotations

import json
import shutil
import textwrap
from pathlib import Path

import pytest

from test_tool_effect_surfaces_js import _DOM, _run
from tests.helpers.esc_stub import esc_source
from tests.helpers.gated_app import gated_app_probe
from tests.helpers.js_source import js_function

PROBE = textwrap.dedent('''
    from pathlib import Path
    import src.account_data as account_data
    import src.workstation_client as wc
    from src.tool_execution import projects_root

    ada = client(ADMIN)
    assert ada.post("/api/auth/users", json={"username": "frank", "password": "another-horse-battery"}).status_code == 200
    mine = Path(projects_root("frank"), "site", "x")
    mine.parent.mkdir(parents=True)
    mine.write_text("mine")
    wc.enabled = lambda: True
    reset = []
    account_data._reset_workstation_home = lambda name, picked=None: reset.append(name) or True
    assert ada.put("/api/auth/users/frank/rename", json={"username": "francis"}).status_code == 200
    RESULT["listed"] = ada.get("/api/auth/held-names").json()["held"]["frank"]["account"]
    r = ada.post("/api/auth/held-names/frank/erase")
    RESULT["erase"] = [r.status_code, r.json()["detail"]]
    RESULT["kept"] = mine.exists() and reset == [] and "frank" in _auth.held_names
    r = ada.request("DELETE", "/api/auth/users", json={"username": "francis"})
    RESULT["removed"] = {"left": r.json()["left"], "file": mine.exists(), "homes": sorted(reset),
                         "held": list(_auth.held_names), "erased": _auth.deleted_accounts}
''')


def test_the_server_keeps_it_and_the_persons_removal_takes_it(tmp_path):
    out = gated_app_probe(tmp_path, PROBE)
    assert out["listed"] == "francis"
    assert out["erase"][0] == 409 and "belongs to francis" in out["erase"][1]
    assert out["kept"] is True
    gone = out["removed"]
    assert gone["left"] == [] and gone["file"] is False and gone["held"] == []
    assert gone["homes"] == ["francis", "frank"]
    assert [d["username"] for d in gone["erased"].values()] == ["francis"]


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_left_behind_says_whose_it_is_and_offers_no_erase(tmp_path):
    src = (Path(__file__).resolve().parents[1] / "static" / "js" / "admin.js").read_text(encoding="utf-8")
    held = {"frank": {"id": "1", "left": ["projects folder"], "account": "francis"},
            "ghost": {"id": None, "left": ["notes"], "account": None}}
    script = "\n".join([
        "import { installDom, installHtmlParsing } from './dom.js';",
        "const document = installDom(); installHtmlParsing();",
        esc_source(),
        "const uiModule = { esc, renderEmptyState: () => {} };",
        "for (const id of ['adm-heldNameList', 'adm-retiredList']) {",
        "  const d = document.createElement('div'); d.id = id; document.body.appendChild(d); }",
        "function el(id) { return document.getElementById(id); }",
        "globalThis.fetch = async (url) => ({ ok: true, status: 200, json: async () =>",
        f"  url.endsWith('held-names') ? {json.dumps({'held': held})} : {{ retired: [] }} }});",
        "async function loadLeftBehind() " + js_function(src, "async function loadLeftBehind"),
        "await loadLeftBehind();",
        "console.log(JSON.stringify([...el('adm-heldNameList').children].map(r => ({",
        "  said: r.querySelector('.admin-toggle-sub').textContent, buttons: r.querySelectorAll('button').length }))));",
    ])
    (tmp_path / "dom.js").write_text(_DOM)
    rows = _run(tmp_path, "", script)
    assert rows[0]["said"].startswith("Belongs to francis") and rows[0]["buttons"] == 0
    assert rows[1] == {"said": "Still holds: notes", "buttons": 1}
