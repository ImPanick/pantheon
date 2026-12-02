# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2327` (`code-ide` P7) — the Testing pane (`src/code_tests.py`,
`/api/code/tests`): each language's own runner lists the project's tests, runs
the ones picked (or a file's, or all), and a failure comes back with the words
it is handed to the agent in. Driven (`Law 20`): a real pytest project in a
real workstation daemon, listed and run through the routes. Pinned:

  * pytest's tests are listed with their files, run one by one or all, and a
    failure names its file, its line and the assertion that failed;
  * the last run is the person's own: another person sees none of it, and a
    test run as another person in someone else's folder is refused;
  * go, cargo, vitest and jest reports are read test by test, and the line
    each runner is given runs only what was picked.
"""
from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.workstation_daemon import running_workstation

_USERS = {"ann": {"can_use_workstation": True}, "cal": {"can_use_workstation": True}}

TESTS = '''\
def add(a, b):
    return a + b


def test_adds():
    assert add(2, 3) == 5


def test_adds_wrong():
    assert add(2, 2) == 5


class TestMore:
    def test_zero(self):
        assert add(0, 0) == 0
'''


class _Auth:
    is_configured = True

    def is_admin(self, username):
        return False

    def get_privileges(self, username):
        return dict(_USERS.get(username, {}))


@pytest.fixture
def code(tmp_path, monkeypatch):
    import core.auth
    import routes.code_routes as code_routes
    import src.code_tests as T
    import src.settings as S
    from src.workstation_client import account_for
    from workstation import protocol as P

    monkeypatch.setattr(core.auth, "AuthManager", _Auth)
    monkeypatch.delenv(P.URL_ENV, raising=False)
    monkeypatch.delenv(P.TOKEN_ENV, raising=False)
    values: Dict[str, Any] = {}
    real = S.get_setting
    monkeypatch.setattr(S, "get_setting",
                        lambda key, default=None: values[key] if key in values else real(key, default))
    code_routes._vetted.clear()
    T._LAST.clear()
    with running_workstation(tmp_path) as ws:
        values.update({"workstation_enabled": True, "workstation_url": ws.url,
                       "workstation_token": ws.token, "workstation_sudo": False})
        app = FastAPI()
        app.state.auth_manager = _Auth()

        @app.middleware("http")
        async def _who(request, call_next):
            request.state.current_user = request.headers.get("x-test-user")
            return await call_next(request)

        app.include_router(code_routes.setup_code_routes())
        roots = {}
        for who in ("ann", "cal"):
            proj = ws.root / account_for(who) / "proj"
            (proj / "tests").mkdir(parents=True)
            (proj / "tests" / "test_math.py").write_text(TESTS)
            # The project's own interpreter, as `.venv/bin/python` — this one,
            # which has pytest.
            venv = proj / ".venv" / "bin"
            venv.mkdir(parents=True)
            (venv / "python").write_text(f'#!/bin/sh\nexec {sys.executable} "$@"\n')
            (venv / "python").chmod(0o755)
            roots[who] = str(proj)
        with TestClient(app) as client:
            yield type("Code", (), {"client": client, "roots": roots})
    code_routes._vetted.clear()
    T._LAST.clear()


def _as(code, who, method, path, **kw):
    return getattr(code.client, method)(path, headers={"x-test-user": who}, **kw)


def test_the_tests_are_listed_run_and_a_failure_is_handed_over(code):
    root = code.roots["ann"]
    r = _as(code, "ann", "get", "/api/code/tests", params={"project": root})
    assert r.status_code == 200, r.text
    got = r.json()
    assert got["runners"] == ["pytest"] and got["last"] is None, got
    ids = {t["name"]: t["id"] for t in got["tests"]}
    assert set(ids) == {"test_adds", "test_adds_wrong", "TestMore › test_zero"}, got
    assert all(t["file"] == "tests/test_math.py" for t in got["tests"])

    # One test.
    r = _as(code, "ann", "post", "/api/code/tests/run", json={"project": root, "ids": [ids["test_adds"]]})
    assert r.status_code == 200, r.text
    one = r.json()
    assert one["counts"] == {"passed": 1, "failed": 0, "skipped": 0}, json.dumps(one, indent=1)
    assert one["results"][0]["id"] == ids["test_adds"] and one["scope"] == "chosen"

    # Everything: the failure says where and why, and how it goes to the agent.
    r = _as(code, "ann", "post", "/api/code/tests/run", json={"project": root})
    assert r.status_code == 200, r.text
    every = r.json()
    assert every["counts"] == {"passed": 2, "failed": 1, "skipped": 0}, every
    by = {x["id"]: x for x in every["results"]}
    assert set(by) == set(ids.values()), "the run's ids are the listing's ids"
    bad = by[ids["test_adds_wrong"]]
    assert bad["status"] == "failed" and bad["file"] == "tests/test_math.py" and bad["line"] == 9, bad
    assert "assert 4 == 5" in bad["message"]
    assert bad["handover"].startswith("The test test_adds_wrong (pytest, tests/test_math.py:9) failed.")
    assert "assert 4 == 5" in bad["handover"]
    assert "handover" not in by[ids["test_adds"]]

    # A file's tests.
    r = _as(code, "ann", "post", "/api/code/tests/run",
            json={"project": root, "files": ["tests/test_math.py"]})
    assert r.json()["scope"] == "files" and r.json()["counts"]["failed"] == 1

    # The listing remembers the last run, for Ann only.
    assert _as(code, "ann", "get", "/api/code/tests", params={"project": root}).json()["last"]["counts"]["failed"] == 1
    assert _as(code, "cal", "get", "/api/code/tests", params={"project": code.roots["cal"]}).json()["last"] is None


def test_another_person_cannot_list_or_run_tests_in_someone_elses_folder(code):
    root = code.roots["ann"]
    r = _as(code, "cal", "get", "/api/code/tests", params={"project": root})
    assert r.status_code in (403, 404), r.text
    r = _as(code, "cal", "post", "/api/code/tests/run", json={"project": root})
    assert r.status_code in (403, 404), r.text


def test_a_test_that_prints_the_report_marker_is_not_trusted_with_it(code):
    """A test that prints a marker line naming another folder does not get that
    folder read, or removed: only the line the run itself prints counts."""
    root = Path(code.roots["ann"])
    keep = root / "keep"
    keep.mkdir()
    (keep / "report").write_text("<not a report/>")
    (root / "tests" / "test_math.py").write_text("def test_fine():\n    assert True\n")
    # At exit, past pytest's capture: straight onto the run's own stderr.
    fake = root / ".pantheon-tests.fake"
    fake.mkdir()
    (fake / "report").write_text("<not a report/>")
    (root / "conftest.py").write_text(
        "import atexit, os\n"
        f"atexit.register(lambda: os.write(2, b'\\nPANTHEON-REPORT {keep}/report\\n"
        f"PANTHEON-REPORT {fake}/report\\n'))\n")
    r = _as(code, "ann", "post", "/api/code/tests/run", json={"project": str(root), "ids": []})
    assert r.status_code == 200, r.text
    assert r.json()["counts"]["passed"] == 1, r.json()
    assert (keep / "report").exists() and (fake / "report").exists()
    assert not list(root.parent.glob(".pantheon-tests.*")), "the run's own folder is removed"


def test_the_runs_request_is_checked(code):
    root = code.roots["ann"]
    for body in ({"project": root, "ids": "pytest:x"}, {"project": root, "ids": [3]},
                 {"project": root, "files": "a.py"}):
        assert _as(code, "ann", "post", "/api/code/tests/run", json=body).status_code == 400, body
    r = _as(code, "ann", "post", "/api/code/tests/run", json={"project": root, "ids": ["rspec:x"]})
    assert r.status_code == 400


def test_each_runners_report_is_read_test_by_test():
    from src import code_tests as T

    assert T.parse_found("pytest\t./.venv/bin/python\ngo\t/usr/bin/go\nrspec\t/x\n") == \
        {"pytest": "./.venv/bin/python", "go": "/usr/bin/go"}
    assert [t["id"] for t in T.parse_pytest_collect(
        "tests/test_a.py::test_one\ntests/test_a.py::K::test_two[1]\n\n3 tests collected in 0.01s\n")] == \
        ["pytest:tests/test_a.py::test_one", "pytest:tests/test_a.py::K::test_two[1]"]
    go = T.parse_go_list("TestA\nTestB\nok  \texample.com/m/pkg\t0.01s\n?   \texample.com/m/none\t[no test files]\n")
    assert [t["id"] for t in go] == ["go:example.com/m/pkg::TestA", "go:example.com/m/pkg::TestB"]
    assert [t["id"] for t in T.parse_cargo_list("tests::adds: test\nbench_x: benchmark\n")] == ["cargo:tests::adds"]
    vit = T.parse_vitest_list('noise [{"name": "adds", "file": "/p/src/a.test.ts"}]', "/p")
    assert vit == [{"id": "vitest:src/a.test.ts::adds", "runner": "vitest", "name": "adds",
                    "file": "src/a.test.ts", "line": 0}]
    assert [t["id"] for t in T.parse_jest_list("/p/a.test.js\n/p/b/c.test.js\n", "/p")] == \
        ["jest:a.test.js::", "jest:b/c.test.js::"]

    events = [
        {"Action": "run", "Package": "m/p", "Test": "TestA"},
        {"Action": "output", "Package": "m/p", "Test": "TestA", "Output": "    a_test.go:12: want 2, got 3\n"},
        {"Action": "fail", "Package": "m/p", "Test": "TestA", "Elapsed": 0.01},
        {"Action": "pass", "Package": "m/p", "Test": "TestB"},
    ]
    got = T.parse_go_json("\n".join(json.dumps(e) for e in events))
    assert [(r["id"], r["status"], r["file"], r["line"]) for r in got] == \
        [("go:m/p::TestA", "failed", "a_test.go", 12), ("go:m/p::TestB", "passed", "m/p", 0)]
    assert "want 2, got 3" in got[0]["message"]

    cargo = T.parse_cargo_text("running 2 tests\ntest a::ok ... ok\ntest a::bad ... FAILED\n\nfailures:\n\n"
                               "---- a::bad stdout ----\nthread 'a::bad' panicked at src/lib.rs:7:5:\n"
                               "boom\n\nfailures:\n    a::bad\n\ntest result: FAILED.\n")
    assert [(r["id"], r["status"], r["file"], r["line"]) for r in cargo] == \
        [("cargo:a::ok", "passed", "", 0), ("cargo:a::bad", "failed", "src/lib.rs", 7)]
    assert "boom" in cargo[1]["message"]

    jest = T.parse_jest_json(json.dumps({"testResults": [{
        "name": "/p/a.test.js",
        "assertionResults": [
            {"fullName": "math adds", "status": "passed", "duration": 3},
            {"fullName": "math breaks", "status": "failed", "failureMessages": ["Expected 1"],
             "location": {"line": 9}}]}]}), "jest", "/p")
    assert [(r["id"], r["status"], r["line"]) for r in jest] == \
        [("jest:a.test.js::math adds", "passed", 0), ("jest:a.test.js::math breaks", "failed", 9)]
    with pytest.raises(T.TestsError):
        T.parse_jest_json("not json", "jest", "/p")


def test_each_runner_is_told_to_run_only_what_was_picked():
    from src import code_tests as T
    out = "$PANTHEON_REPORT"
    line = T.run_command("pytest", "./.venv/bin/python", ["tests/a.py::t"], [], out)
    assert "-m pytest" in line and "--junitxml='$PANTHEON_REPORT'" in line and line.endswith("tests/a.py::t")
    assert T.run_command("go", "go", ["m/p::TestA", "m/p::TestB"], [], out) == \
        "go test -json -run '^(TestA|TestB)$' m/p"
    assert T.run_command("cargo", "cargo", ["a::bad"], [], out) == "cargo test --no-fail-fast -- --exact a::bad"
    assert T.run_command("cargo", "cargo", [], [], out) == "cargo test --no-fail-fast"
    v = T.run_command("vitest", "/p/node_modules/.bin/vitest", ["src/a.test.ts::adds (x)"], [], out)
    assert v.startswith("/p/node_modules/.bin/vitest run --reporter=json") and "src/a.test.ts" in v
    assert "-t '^(adds\\ \\(x\\))$'" in v
    assert " -t " not in T.run_command("jest", "jest", [], ["a.test.js"], out)
    # A name that would break out of the line is quoted, not run.
    evil = T.run_command("pytest", "python3", ["tests/a.py::t; rm -rf ~"], [], out)
    assert "'tests/a.py::t; rm -rf ~'" in evil
