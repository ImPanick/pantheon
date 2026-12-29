# SPDX-License-Identifier: AGPL-3.0-or-later
"""One command scores a local model, and what it hands back says what the score rests on (`B3108`)."""
import importlib.util
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def load():
    spec = importlib.util.spec_from_file_location("score_local_model", ROOT / "scripts" / "score_local_model.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest.fixture()
def server():
    """A model server that knows one model and says the same thing to everything."""
    asked = []

    class H(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def _send(self, code, body):
            raw = json.dumps(body).encode()
            self.send_response(code)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self):
            if self.path == "/api/v0/models":
                return self._send(200, {"data": [{"id": "tiny", "quantization": "Q4_K_M", "loaded_context_length": 16384}]})
            return self._send(404, {})

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            asked.append(body)
            if body["model"] != "tiny":
                return self._send(404, {"error": "no such model"})
            return self._send(200, {"choices": [{"message": {"role": "assistant", "content": "Hello."}}]})

    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{s.server_port}/v1", asked
    s.shutdown()


def go(mod, url, out, *more, model="tiny", commit="a" * 40):
    return mod.main(["--url", url, "--model", model, "--out", str(out), "--commit", commit, *more])


def test_the_scores_lie_beside_what_they_rest_on(server, tmp_path):
    url, asked = server
    mod = load()
    assert go(mod, url, tmp_path, "--parts", "map") == 0
    got = json.loads((tmp_path / "results.json").read_text())
    assert got["model"] == "tiny" and got["commit"] == "a" * 40
    assert got["server_says"]["quantization"] == "Q4_K_M"
    assert got["window_used"] == 16384 and "16384" in got["note"]
    assert got["parts"]["map"]["whole"] and any("0/" in line for line in got["parts"]["map"]["score"])
    # Asked again, it goes on: what was finished is not asked twice.
    before = len(asked)
    assert go(mod, url, tmp_path, "--parts", "map") == 0
    assert len(asked) == before + 1, "only the one question that shows the model is there"


def test_a_model_that_does_not_answer_is_said_and_scores_nothing(server, tmp_path, capsys):
    url, _ = server
    assert go(load(), url, tmp_path, model="nobody") == 2
    assert "no such model" in capsys.readouterr().out
    assert not (tmp_path / "results.json").exists()


def test_two_runs_are_never_one_score(server, tmp_path, capsys):
    url, _ = server
    mod = load()
    assert go(mod, url, tmp_path, "--parts", "map") == 0
    assert go(mod, url, tmp_path, "--parts", "map", commit="b" * 40) == 2
    assert "Name another folder" in capsys.readouterr().out


def test_a_part_that_broke_off_has_no_score_and_the_rest_still_run(server, tmp_path, monkeypatch):
    url, _ = server
    mod = load()
    monkeypatch.setattr(mod.Run, "ops", lambda self: (_ for _ in ()).throw(RuntimeError("the jobs could not be listed")))
    assert go(mod, url, tmp_path, "--parts", "ops,map") == 0
    parts = json.loads((tmp_path / "results.json").read_text())["parts"]
    assert "score" not in parts["ops"] and "could not be listed" in parts["ops"]["broke_off"]
    assert parts["map"]["whole"]


def test_a_job_that_was_never_asked_is_not_counted_as_a_miss(server, tmp_path, monkeypatch):
    url, _ = server
    mod = load()

    def half(self, name, *argv):
        with open(self.out / "ops.jsonl", "a", encoding="utf-8") as fh:
            for row in ({"id": "pool", "ok": True, "why": ""}, {"id": "cert", "ok": False, "why": "the answer lacks 2027"},
                        {"id": "room", "ok": False, "why": "broke off: ConnectError"}):
                fh.write(json.dumps(row) + "\n")
            fh.write('{"id": "half')
        return 1
    monkeypatch.setattr(mod.Run, "call", half)
    monkeypatch.setattr(mod.Run, "left", lambda self, turns=[3, 1]: turns.pop() if turns else 0)
    assert go(mod, url, tmp_path, "--parts", "ops") == 0
    ops = json.loads((tmp_path / "results.json").read_text())["parts"]["ops"]
    assert ops["score"] == "1 of 2" and not ops["whole"]
    assert list(ops["missed"]) == ["cert"] and list(ops["broke_off"]) == ["room"]


def test_a_server_that_went_away_is_no_miss_of_the_model(server, tmp_path, monkeypatch):
    url, _ = server
    mod = load()
    there = {"yes": True}
    real = mod.answers
    monkeypatch.setattr(mod, "answers", lambda *a: real(*a) if there["yes"] else "it is gone")

    def one(self, name, *argv):
        agent = argv[2]
        with open(self.out / "agents.jsonl", "a", encoding="utf-8") as fh:
            fh.write(json.dumps({"agent": agent, "cases": {"a": {"passed": int(there["yes"]), "of": 1}}, "pass_rate": float(there["yes"])}) + "\n")
        self.asked = getattr(self, "asked", 0) + 1
        there["yes"] = self.asked < 3   # the third was asked of nobody
        return 0
    monkeypatch.setattr(mod.Run, "call", one)
    assert go(mod, url, tmp_path, "--parts", "agents") == 0
    got = json.loads((tmp_path / "results.json").read_text())["parts"]["agents"]
    assert got["score"] == "2 of 2 cases" and got["agents_run"] == 2 and not got["whole"]
    assert "stopped answering" in got["broke_off"]
    assert len((tmp_path / "agents.jsonl").read_text().splitlines()) == 2
