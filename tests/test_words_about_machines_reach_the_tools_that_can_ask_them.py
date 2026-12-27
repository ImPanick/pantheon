# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2905` — a turn about the person's machines and networks is offered the tools
that reach them, and not the ones that only share a word with it.

**Measured before this file**, with `scripts/ops_suite.py --offered` over 30 jobs and
a small model's tool budget: "Which rules on Quarry gateway let the outside reach a
database?" was read as "on <a computer by name>" and offered the coding tools in place
of everything else; "a new server" was offered thirteen tools for serving models; and
"split 10.60.0.0/22" was offered nothing that knows an address. 7 of the 30 had no
tool that could do them. After it, all 30 do, with 7 to 11 tools in front of the model
where there were up to 20.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from src import agent_loop as al
from src.tool_index import ToolIndex, asks_about_gear

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.parametrize("words", [
    "Split 172.16.8.0/22 into eight networks", "which subnet is the printer in", "is our firewall letting that through", "restart the web server",
    "are any of our certificates about to run out", "put port 9 in the guest VLAN", "why is the UPS beeping", "which switch is that plugged into",
    "add a DNS record for wiki", "how full is the zpool", "do all the backups work", "are both hosts patched",
])
def test_words_about_machines_and_networks_are_heard(words):
    assert asks_about_gear(words)
    assert {"infra", "host"} <= ToolIndex.select_without_embeddings(words, set())
    assert "gear" in al._classify_agent_request([{"role": "user", "content": words}], words)["domains"]


@pytest.mark.parametrize("words", [
    "write me a poem about rain", "what's on my calendar tomorrow", "fix the bug in app.py", "upgrade to version 3.14.2", "follow ups for the meeting",
    "serve the qwen model on the gpu box", "summarise this article", "who hosted the show", "I want to switch model",
])
def test_words_about_anything_else_are_not(words):
    assert not asks_about_gear(words)


def test_beside_a_networks_own_words_a_server_is_forges_only_where_a_model_is_spoken_of():
    def domains(words):
        return al._classify_agent_request([{"role": "user", "content": words}], words)["domains"]
    assert "cookbook" not in domains("start the DNS server again") and "gear" in domains("start the DNS server again")
    assert {"cookbook", "gear"} <= domains("is the server running")        # it may be either, so it keeps both
    assert "cookbook" in domains("start the model on the server") and "cookbook" in domains("which model servers are running")


def test_a_name_on_the_map_is_not_a_computer_to_write_code_on():
    said = "Which rules on Quarry gateway let the outside reach a database?"
    assert al._looks_like_local_computer_request(said) and not al._looks_like_local_computer_request(said, named=False)
    assert al._looks_like_local_computer_request("clean up the files on this computer", named=False)


def test_every_job_in_the_ops_suite_is_offered_a_tool_that_can_do_it(tmp_path):
    """Drives the real loop for each, with a model that isn't there: what is offered
    is decided before one is asked."""
    import subprocess
    got = subprocess.run([sys.executable, str(ROOT / "scripts" / "ops_suite.py"), "--offered"], cwd=tmp_path, capture_output=True, text=True, timeout=180)
    rows = [line for line in got.stdout.splitlines() if line.startswith(("ok ", "MISS"))]
    assert len(rows) >= 30, got.stdout[-1500:] + got.stderr[-1500:]
    assert not [r for r in rows if r.startswith("MISS")]
    # `B3044`: `shell-asks` is work with files and a shell, and gets those tools as any such ask does.
    gear = [r for r in rows if r.split()[1] != "shell-asks"]
    assert len(gear) == len(rows) - 1 and max(int(r.split("offered ")[1].split(":")[0]) for r in gear) <= 12
