#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Score one local model on Pantheon's own jobs, and keep everything that says how.

    python scripts/score_local_model.py --url http://127.0.0.1:1234/v1 --model qwen3.8-27b --out scores

On Windows, `scripts/score-local-model.ps1` runs this in Pantheon's image against
LM Studio and hands back one zip. It asks nothing of a running Pantheon and
changes nothing in one: each part works in a folder of its own that it deletes.

Three parts, in this order, until `--hours` is used up:

  ops     the 30 jobs of `scripts/ops_suite.py`, over an invented data center,
          judged by the state its machines end in
  map     `scripts/network_map_suite.py`: does the model read a network right,
          and is the call it writes one Pantheon would carry out
  agents  the shipped agents' own cases (`src/agents/evals.py`), agent by agent
          in an order drawn from `--seed`. There are too many for one night, so a
          run says how many it reached, and `--out` of an earlier run goes on
          where that one stopped

`results.json` holds the scores beside what they rest on: the commit, the model
as its server describes it, the settings, the machine, the times. The whole
record of every job lies next to it, the misses included. A part that broke off
says so and has no score.
"""
from __future__ import annotations

import argparse
import atexit
import json
import os
import platform
import random
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional

ROOT = Path(__file__).resolve().parents[1]
#: What the jobs need: Pantheon's own prompt and tools, and room to work in.
WINDOW = 32768
PARTS = ("ops", "map", "agents")


def fetch(url: str, key: str = "", body: Optional[dict] = None, wait: float = 20) -> Any:
    head = {"Content-Type": "application/json", **({"Authorization": f"Bearer {key}"} if key else {})}
    req = urllib.request.Request(url, headers=head, data=json.dumps(body).encode() if body is not None else None)
    with urllib.request.urlopen(req, timeout=wait) as r:  # noqa: S310 — the address the person gave
        return json.loads(r.read().decode("utf-8", "replace"))


def model_facts(url: str, model: str, key: str) -> Dict[str, Any]:
    """What the server says of the model: the quantization and the window it is
    loaded with, where it says so (LM Studio does, llama.cpp says the window)."""
    base = url.rstrip("/").removesuffix("/v1")
    for path, pick in (("/api/v0/models", "data"), ("/v1/models", "data")):
        try:
            rows = fetch(base + path, key).get(pick) or []
        except (OSError, ValueError, AttributeError):
            continue
        for row in rows:
            if row.get("id") == model:
                return row
    return {}


def window_of(facts: Dict[str, Any]) -> Optional[int]:
    meta = facts.get("meta") if isinstance(facts.get("meta"), dict) else {}
    for got in (facts.get("loaded_context_length"), meta.get("n_ctx")):
        if isinstance(got, int) and got > 0:
            return got
    return None


def answers(url: str, model: str, key: str) -> str:
    """One short question, so that a wrong name or a model that isn't loaded shows
    now and not in every job. Empty when it answered, else why not."""
    try:
        got = fetch(url.rstrip("/") + "/chat/completions", key,
                    {"model": model, "messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 400}, wait=900)
        said = got["choices"][0]["message"]
        return "" if any(str(said.get(k) or "").strip() for k in ("content", "reasoning_content", "reasoning")) else "it answered with nothing"
    except urllib.error.HTTPError as e:
        return f"it answered {e.code}: {e.read().decode('utf-8', 'replace')[:300]}"
    except (OSError, ValueError, KeyError, IndexError, TypeError) as e:
        return f"{type(e).__name__}: {e}"


def rows_in(path: Path) -> List[dict]:
    """The whole lines of a record. A run that was cut off leaves half a line."""
    out = []
    for line in path.read_text(encoding="utf-8").splitlines() if path.exists() else []:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


class Run:
    def __init__(self, o: argparse.Namespace, facts: Dict[str, Any]):
        self.o, self.out = o, Path(o.out).resolve()
        self.data = tempfile.mkdtemp(prefix="score-")  # never the install's own
        atexit.register(shutil.rmtree, self.data, ignore_errors=True)
        self.began = time.time()
        self.ends = self.began + o.hours * 3600
        self.window = min(window_of(facts) or WINDOW, WINDOW)
        self.result: Dict[str, Any] = {
            "model": o.model, "server_says": facts, "window_used": self.window,
            "commit": o.commit or commit(), "began": stamp(self.began),
            "settings": {"hours": o.hours, "seed": o.seed, "parts": o.parts, "runs_per_job": 1},
            "machine": {"system": o.machine or platform.platform(), "python": platform.python_version()},
            "parts": {}}

    def keep(self) -> None:
        self.result["last_written"] = stamp(time.time())
        whole = self.out / "results.json.part"
        whole.write_text(json.dumps(self.result, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        whole.replace(self.out / "results.json")

    def call(self, name: str, *argv: str) -> int:
        """One suite in a process of its own, its words shown and kept. It ends
        when the hours do; what it finished is in its record by then."""
        env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONUTF8": "1", "PYTHONDONTWRITEBYTECODE": "1",
               "PANTHEON_DATA_DIR": self.data, "DATABASE_URL": f"sqlite:///{self.data}/app.db"}
        with open(self.out / f"{name}.log", "a", encoding="utf-8") as log:
            p = subprocess.Popen([sys.executable, *argv], cwd=ROOT, env=env, text=True, encoding="utf-8", errors="replace",
                                 stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=os.name == "posix")
            signal_end = _ender(p, max(1.0, self.ends - time.time()))
            try:
                for line in p.stdout:
                    log.write(line)
                    log.flush()
                    print("  " + line, end="", flush=True)
                return p.wait()
            finally:
                signal_end()
                _end(p)

    def still_there(self, record: Path, before: str) -> None:
        """A server that went away in the night is no miss of the model's: what was
        asked since it was last seen is taken out of the record, and the part stops."""
        why = answers(self.o.url, self.o.model, self.o.key)
        if why:
            record.write_text(before, encoding="utf-8")
            raise RuntimeError(f"The model stopped answering ({why}). What was done before that is kept; the same command goes on from there")

    def left(self) -> float:
        return self.ends - time.time()

    # ── the parts ───────────────────────────────────────────────────────────
    def ops(self) -> Dict[str, Any]:
        listed = subprocess.run([sys.executable, "scripts/ops_suite.py", "--list"], cwd=ROOT, capture_output=True, text=True, encoding="utf-8")
        jobs = [line.split()[0] for line in listed.stdout.splitlines() if line.strip()]
        if listed.returncode or not jobs:
            raise RuntimeError(f"The jobs could not be listed: {listed.stderr[-300:]}")
        record = self.out / "ops.jsonl"

        def broke(row: dict) -> bool:  # nothing was asked of the model: that is no answer of its
            return str(row.get("why") or "").startswith("broke off")
        whole = [r for r in rows_in(record) if not broke(r)]
        record.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in whole), encoding="utf-8")
        todo = [j for j in jobs if j not in {r["id"] for r in whole}]
        for n in range(0, len(todo), 5):
            if self.left() <= 0:
                break
            before = record.read_text(encoding="utf-8")
            self.call("ops", "scripts/ops_suite.py", "--url", self.o.url, "--model", self.o.model, "--window", str(self.window),
                      "--out", str(record), *(["--key", self.o.key] if self.o.key else []), *[a for j in todo[n:n + 5] for a in ("--job", j)])
            self.still_there(record, before)
        rows = rows_in(record)
        sound = [r for r in rows if not broke(r)]
        return {"score": f"{sum(bool(r['ok']) for r in sound)} of {len(sound)}", "jobs_in_suite": len(jobs), "whole": len(sound) == len(jobs),
                "done": sorted(r["id"] for r in sound if r["ok"]),
                "missed": {r["id"]: r.get("why", "") for r in sound if not r["ok"]},
                "broke_off": {r["id"]: r.get("why", "") for r in rows if broke(r)}, "record": "ops.jsonl"}

    def map(self) -> Dict[str, Any]:
        said = self.out / "map.log"
        kept = said.read_text(encoding="utf-8") if said.exists() else ""
        if "acting " not in kept:
            said.unlink(missing_ok=True)
            self.call("map", "scripts/network_map_suite.py", "--url", self.o.url, "--model", self.o.model, "--formats", "turn,words",
                      *(["--key", self.o.key] if self.o.key else []))
            kept = said.read_text(encoding="utf-8")
        lines = [line.strip() for line in kept.splitlines() if line.startswith(("reading ", "acting "))]
        return {"score": lines, "whole": any(line.startswith("acting") for line in lines), "record": "map.log"}

    def agents(self) -> Dict[str, Any]:
        ids = sorted(p.parent.name for p in (ROOT / "library" / "pantheon" / "agents").glob("*/evals.json"))
        random.Random(self.o.seed).shuffle(ids)
        record = self.out / "agents.jsonl"
        had = {r["agent"] for r in rows_in(record)}
        for one in ids:
            if self.left() <= 0:
                break
            if one not in had:
                before = record.read_text(encoding="utf-8") if record.exists() else ""
                self.call("agents", "-m", "src.agents.evals", one, "--endpoint", self.o.url, "--model", self.o.model, "--out", str(record))
                self.still_there(record, before)
                self.result["parts"]["agents"] = self._agents(ids, record)
                self.keep()
        return self._agents(ids, record)

    def _agents(self, ids: List[str], record: Path) -> Dict[str, Any]:
        rows = {r["agent"]: r for r in rows_in(record)}
        cases = [c for r in rows.values() for c in r["cases"].values()]
        return {"score": f"{sum(c['passed'] for c in cases)} of {sum(c['of'] for c in cases)} cases",
                "agents_run": len(rows), "agents_in_library": len(ids), "agents_with_every_case_passed": sum(r["pass_rate"] == 1 for r in rows.values()),
                "whole": len(rows) == len(ids), "order": f"drawn with seed {self.o.seed}", "record": "agents.jsonl"}


def _end(p: subprocess.Popen) -> None:
    if p.poll() is None:
        try:
            os.killpg(p.pid, signal.SIGTERM) if os.name == "posix" else p.terminate()
            p.wait(10)
        except (OSError, subprocess.TimeoutExpired):
            p.kill()


def _ender(p: subprocess.Popen, seconds: float):
    t = threading.Timer(seconds, _end, args=(p,))
    t.daemon = True
    t.start()
    return t.cancel


def stamp(t: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def commit() -> str:
    try:
        return subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def main(argv: Optional[List[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--url", required=True, help="where the model answers, like http://127.0.0.1:1234/v1")
    ap.add_argument("--model", required=True, help="its name as the server lists it")
    ap.add_argument("--key", default="", help="the server's API key, if it asks for one")
    ap.add_argument("--out", required=True, help="a folder for everything measured; an earlier run's folder goes on")
    ap.add_argument("--hours", type=float, default=8.0, help="stop after this long, with what is done by then")
    ap.add_argument("--parts", default=",".join(PARTS), type=lambda t: [p for p in PARTS if p in t.split(",")])
    ap.add_argument("--seed", type=int, default=1, help="the order the agents are run in")
    ap.add_argument("--commit", default="", help="the commit this folder holds, where git can't say")
    ap.add_argument("--machine", default="", help="what the model runs on, in words, for the record")
    o = ap.parse_args(argv)
    o.parts = PARTS if o.parts is None else o.parts
    if not o.parts:
        ap.error(f"--parts is some of {', '.join(PARTS)}")
    out = Path(o.out)
    out.mkdir(parents=True, exist_ok=True)
    earlier = json.loads((out / "results.json").read_text(encoding="utf-8")) if (out / "results.json").exists() else {}
    facts = model_facts(o.url, o.model, o.key)
    why = answers(o.url, o.model, o.key)
    if why:
        print(f"{o.model} doesn't answer at {o.url}: {why}")
        return 2
    facts = model_facts(o.url, o.model, o.key) or facts  # a server that loads a model when asked says its window only now
    run = Run(o, facts)
    if earlier and (earlier.get("model"), earlier.get("commit")) != (run.result["model"], run.result["commit"]):
        print(f"{out} holds a run of {earlier.get('model')} at commit {str(earlier.get('commit'))[:12]}. Name another folder: two runs in one would be no score.")
        return 2
    run.result["parts"] = earlier.get("parts") or {}
    run.result["began"] = earlier.get("began") or run.result["began"]
    if run.window < WINDOW:
        run.result["note"] = f"The model is loaded with a window of {run.window}; the jobs are made for {WINDOW}."
        print(run.result["note"])
    run.keep()
    for name in o.parts:
        if run.left() <= 0:
            break
        print(f"\n== {name}", flush=True)
        t0 = time.time()
        before = run.result["parts"].get(name, {}).get("minutes", 0)
        try:
            got = getattr(run, name)()
        except Exception as e:  # noqa: BLE001 — a part that broke is written down, and the others still run
            got = {**run.result["parts"].get(name, {}), "broke_off": str(e) or type(e).__name__, "whole": False}
        run.result["parts"][name] = {**got, "minutes": round(before + (time.time() - t0) / 60, 1)}
        run.keep()
    print()
    for name, got in run.result["parts"].items():
        score = got.get("score", "no score")
        print(f"{name}: {'; '.join(score) if isinstance(score, list) else score}" + ("" if got.get("whole") else " (not the whole part)") + (f". {got['broke_off']}" if got.get("broke_off") else ""))
    print(f"Everything is in {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
