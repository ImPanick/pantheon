# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2907` — through the whole loop: a change that could not run is answered to the
model, which puts it right, and the person is asked once, about the one that can.

**Measured on `dev` with Qwen 3.5 at 4B and 9B:** the first, broken version waited for
the person's yes, and their yes was answered with what was wrong with it.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

DRIVE = r'''
import asyncio, json, os, sys, tempfile
sys.path[:0] = [sys.argv[1], sys.argv[1] + "/scripts"]
folder = tempfile.mkdtemp()
os.environ.update(PANTHEON_DATA_DIR=folder, DATABASE_URL=f"sqlite:///{folder}/app.db")
import ops_suite as O
import src.agent_loop as al
rounds = []
CALLS = [{"action": "change", "title": "x", "steps": [{"on": "Quarry gate", "do": "true"}]},
         {"action": "change", "title": "Room", "steps": [{"on": "Front box", "do": "journalctl --vacuum-time=7d"}]}]
async def scripted(candidates, messages, **kw):
    rounds.append(json.dumps(messages))
    n = len(rounds) - 1
    if n < len(CALLS):
        yield "data: " + json.dumps({"type": "tool_calls", "calls": [{"id": f"c{n}", "name": "infra", "arguments": json.dumps(CALLS[n])}]}) + "\n\n"
    else:
        yield "data: " + json.dumps({"delta": "Done."}) + "\n\n"
    yield "data: [DONE]\n\n"
al.stream_llm_with_fallback = scripted
events = []
async def go(b):
    say = "Front box: free some room in the journal"
    async for chunk in al.stream_agent_loop("http://127.0.0.1:9/v1", "local", [{"role": "user", "content": say}], owner=b.owner,
                                            session_id=b.chat(say, "local"), context_length=32768, prompt_type="agent", max_rounds=6):
        if chunk.startswith("data: {"):
            events.append(json.loads(chunk[6:]))
with O.Bench(folder) as b:
    asyncio.run(go(b))
print("OUT" + json.dumps({"kinds": [(e.get("type"), e.get("policy"), str(e.get("reason") or "")[:200]) for e in events if e.get("type") in ("tool_blocked", "ask_user", "tool_start")],
                          "asked": [e.get("data") for e in events if e.get("type") == "ask_user"], "second": rounds[1][-1500:] if len(rounds) > 1 else ""}))
'''


def test_the_model_hears_what_is_wrong_and_the_person_is_asked_once(tmp_path):
    got = subprocess.run([sys.executable, "-c", DRIVE, str(ROOT)], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    line = next((x for x in got.stdout.splitlines() if x.startswith("OUT")), None)
    assert line, got.stderr[-2500:]
    out = json.loads(line[3:])
    kinds = [k for k, *_ in out["kinds"]]
    assert kinds.count("tool_blocked") == 1 and kinds.count("ask_user") == 1 and kinds.index("tool_blocked") < kinds.index("ask_user"), out["kinds"]
    assert out["kinds"][0][1] == "cannot_run" and "not the name of a thing on the map" in out["kinds"][0][2]
    assert "Quarry gateway" in out["second"], "it is told the names there are"
    assert "journalctl" in json.dumps(out["asked"])
