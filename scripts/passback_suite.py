#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""How often a model tells right who a message to an agent is for
(`src/apollo/passback.py`), measured on `scripts/passback_cases.json`.

    python scripts/passback_suite.py --url http://127.0.0.1:1234/v1 --model qwen3.5-4b

Any OpenAI-compatible server (LM Studio, llama.cpp, Ollama's /v1, vLLM). The
gate and the looks are the product's own functions, so what is measured is
what runs. Each case says whom the message is for:

  agent    ordinary: about the agent's own work, or only naming Apollo
  apollo   clearly for Apollo
  both     a part for each
  unsure   nobody could tell from the words

`split` keeps the measure honest: the prompts and the gate were written against
`dev` alone. `test` was written before either and is only ever measured. Its
first measurement showed messages that only mention Apollo passed on, which
`dev` had shown once too; `fresh` was written then, before the look at Apollo's
name was, and is the measure of the wording as it stands.
Results of the models tried are in `docs/apollo-passback.md`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from collections import Counter
from pathlib import Path
from typing import Any, Dict, List

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from src.apollo import passback as P  # noqa: E402

CASES = Path(__file__).with_name("passback_cases.json")


def cases(split: str = "test") -> List[Dict[str, Any]]:
    data = json.loads(CASES.read_text(encoding="utf-8"))
    return [{**c, "talk": P.Talk(agent_id=c["agent"], **data["agents"][c["agent"]])}
            for c in data["cases"] if split in ("all", c["split"])]


async def run(ask, split: str = "test", seconds: float = 600.0) -> Dict[str, Any]:
    """Each case through the gate and the looks. `ask(messages) -> str`."""
    rows, looks, began = [], 0, time.monotonic()

    async def counted(messages):
        nonlocal looks
        looks += 1
        return await ask(messages)
    for c in cases(split):
        looked = P.may_be_for_apollo(c["words"])
        got = await P.judge(counted, c["talk"], c["words"], seconds=seconds) if looked else P.AGENT
        rows.append({"for": c["for"], "got": got, "looked": looked, "words": c["words"]})
    return {"rows": rows, "looks": looks, "seconds": round(time.monotonic() - began, 1)}


def table(rows: List[Dict[str, Any]]) -> Dict[str, Counter]:
    out: Dict[str, Counter] = {k: Counter() for k in (P.AGENT, P.FOR_APOLLO, P.BOTH, P.UNSURE)}
    for r in rows:
        out[r["for"]][r["got"]] += 1
    return out


def report(name: str, got: Dict[str, Any]) -> str:
    lines = [f"{name}: {len(got['rows'])} messages, {got['looks']} looks, {got['seconds']} s",
             "  meant for     passed on   split   offered   kept"]
    for kind, c in table(got["rows"]).items():
        lines.append(f"  {kind:<10}{c[P.FOR_APOLLO]:>9}{c[P.BOTH]:>10}{c[P.UNSURE]:>9}{c[P.AGENT]:>8}")
    right = {P.AGENT: (P.AGENT,), P.FOR_APOLLO: (P.FOR_APOLLO,), P.BOTH: (P.BOTH,), P.UNSURE: (P.UNSURE, P.AGENT)}
    for r in got["rows"]:
        if r["got"] not in right[r["for"]]:
            lines.append(f"    {r['for']} -> {r['got']}{'' if r['looked'] else ' (no look)'}: {r['words'][:110]}")
    return "\n".join(lines)


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--url", required=True, help="the server's base address, ending in /v1")
    p.add_argument("--model", required=True)
    p.add_argument("--key", default="")
    p.add_argument("--split", default="test", choices=("test", "fresh", "dev", "all"))
    a = p.parse_args()
    from src.endpoint_resolver import build_chat_url
    ask = P.ask_with(build_chat_url(a.url), a.model, {"Authorization": f"Bearer {a.key}"} if a.key else {})
    print(report(a.model, asyncio.run(run(ask, a.split))))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
