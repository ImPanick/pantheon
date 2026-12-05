# SPDX-License-Identifier: AGPL-3.0-or-later
"""The Code window's test explorer (`code-ide` P7, `B2327`).

Each runner the project uses is found in the workstation, as the person
(`pytest` in the project's own `.venv` or `venv` before the system one, `go
test`, `cargo test`, and `vitest` or `jest` from the project's own
`node_modules`). It lists the tests it would run and runs all of them, a file's
or a chosen few; the results come back test by test, each with where it is and,
when it failed, why. A runner's machine-readable report is used where it has one
(pytest's JUnit XML, `go test -json`, the JSON report vitest and jest write);
`cargo test` is read from its plain lines, since its JSON is unstable Rust only.

The last run per person and project is kept, so the agent is told about the
failures the person is looking at (`last_failures`) and the window can show them
again after a reload. Another person's results are never in reach: every key
starts with the account.
"""
from __future__ import annotations

import json
import logging
import posixpath
import re
import shlex
import time
import xml.etree.ElementTree as ET
from typing import Any, Dict, List, Optional, Tuple

logger = logging.getLogger(__name__)

RUNNERS = ("pytest", "go", "cargo", "vitest", "jest")
LIST_TIMEOUT_S = 180
RUN_TIMEOUT_S = 1800
#: The most tests a listing or a run keeps; past it the rest are counted.
TESTS_MAX = 5000
MESSAGE_MAX = 4000
OUTPUT_TAIL = 8000
REPORT_MAX = 20_000_000
#: The most ids one run takes by name (past it, run the files they are in).
IDS_MAX = 200


class TestsError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


_FIND = r"""
cd -- "$1" 2>/dev/null || exit 0
for p in ./.venv/bin/python ./venv/bin/python python3; do
  if [ -x "$p" ] || command -v -- "$p" >/dev/null 2>&1; then
    if "$p" -c 'import pytest' >/dev/null 2>&1; then
      if [ -f pytest.ini ] || [ -f conftest.py ] || [ -d tests ] || [ -d test ] \
         || grep -qs '\[tool.pytest' pyproject.toml || grep -qs '\[tool:pytest' setup.cfg \
         || grep -qs '\[pytest\]' tox.ini || ls test_*.py *_test.py >/dev/null 2>&1; then
        printf 'pytest\t%s\n' "$p"
      fi
      break
    fi
  fi
done
if [ -f go.mod ] && command -v go >/dev/null 2>&1; then printf 'go\t%s\n' "$(command -v go)"; fi
if [ -f Cargo.toml ] && command -v cargo >/dev/null 2>&1; then printf 'cargo\t%s\n' "$(command -v cargo)"; fi
if [ -f package.json ]; then
  for r in vitest jest; do
    if [ -x "node_modules/.bin/$r" ]; then printf '%s\t%s\n' "$r" "$PWD/node_modules/.bin/$r"; fi
  done
fi
"""


def parse_found(text: str) -> Dict[str, str]:
    found: Dict[str, str] = {}
    for row in (text or "").splitlines():
        name, _, path = row.partition("\t")
        if name in RUNNERS and path.strip() and name not in found:
            found[name] = path.strip()
    return found


async def runners(client, account: str, root: str) -> Dict[str, str]:
    """The runners this project uses that the workstation has: name → command."""
    got = await client.exec(account, "bash -c " + shlex.quote(_FIND) + " _ " + shlex.quote(root),
                            shell="bash", cwd=root, timeout_s=60)
    return parse_found(str(got.get("stdout") or ""))


# ── listing ────────────────────────────────────────────────────────────────

def _test(runner: str, tid: str, name: str, file: str = "", line: int = 0) -> Dict[str, Any]:
    return {"id": f"{runner}:{tid}", "runner": runner, "name": name, "file": file, "line": line}


def parse_pytest_collect(text: str) -> List[Dict[str, Any]]:
    """`pytest --collect-only -q`: one node id a line (`path::Class::test[p]`)."""
    out = []
    for row in (text or "").splitlines():
        row = row.strip()
        if "::" not in row or row.startswith(("=", "<")) or " " in row.split("::", 1)[0]:
            continue
        file, _, rest = row.partition("::")
        out.append(_test("pytest", row, rest.replace("::", " › "), file))
    return out


def parse_go_list(text: str) -> List[Dict[str, Any]]:
    """`go test -list . ./...`: test names, then `ok  <package>  <time>` per package."""
    out, names = [], []
    for row in (text or "").splitlines():
        if row.startswith(("ok ", "ok\t")):
            pkg = row.split()[1] if len(row.split()) > 1 else ""
            out += [_test("go", f"{pkg}::{n}", n, pkg) for n in names]
            names = []
        elif re.fullmatch(r"(Test|Benchmark|Example|Fuzz)\w*", row.strip()):
            names.append(row.strip())
        elif row.startswith(("?", "FAIL")):
            names = []
    return out


def parse_cargo_list(text: str) -> List[Dict[str, Any]]:
    """`cargo test -- --list --format terse`: `path::name: test` lines."""
    out = []
    for row in (text or "").splitlines():
        m = re.fullmatch(r"(\S+): test", row.strip())
        if m:
            out.append(_test("cargo", m.group(1), m.group(1)))
    return out


def parse_vitest_list(text: str, root: str) -> List[Dict[str, Any]]:
    """`vitest list --json`: `[{"name", "file"}]`."""
    try:
        items = json.loads(text[text.index("["):]) if "[" in (text or "") else []
    except ValueError:
        return []
    out = []
    for it in items if isinstance(items, list) else []:
        if isinstance(it, dict) and it.get("name"):
            file = _rel(root, str(it.get("file") or ""))
            out.append(_test("vitest", f"{file}::{it['name']}", str(it["name"]), file))
    return out


def parse_jest_list(text: str, root: str) -> List[Dict[str, Any]]:
    """`jest --listTests`: one test file a line (jest lists files, not tests)."""
    out = []
    for row in (text or "").splitlines():
        row = row.strip()
        if row.startswith("/") and not row.endswith("/"):
            file = _rel(root, row)
            out.append(_test("jest", f"{file}::", file, file))
    return out


def _rel(root: str, path: str) -> str:
    if path.startswith(root.rstrip("/") + "/"):
        return posixpath.relpath(path, root)
    return path


def _list_command(runner: str, cmd: str) -> str:
    q = shlex.quote(cmd)
    return {
        "pytest": f"{q} -m pytest --collect-only -q -p no:cacheprovider",
        "go": f"{q} test -list . ./...",
        "cargo": f"{q} test -q -- --list --format terse",
        "vitest": f"{q} list --json",
        "jest": f"{q} --listTests",
    }[runner]


async def discover(client, account: str, root: str) -> Dict[str, Any]:
    found = await runners(client, account, root)
    tests: List[Dict[str, Any]] = []
    problems: Dict[str, str] = {}
    for runner, cmd in found.items():
        got = await client.exec(account, _list_command(runner, cmd), shell="bash", cwd=root,
                                timeout_s=LIST_TIMEOUT_S)
        text = str(got.get("stdout") or "")
        if runner == "pytest":
            items = parse_pytest_collect(text)
        elif runner == "go":
            items = parse_go_list(text)
        elif runner == "cargo":
            items = parse_cargo_list(text)
        elif runner == "vitest":
            items = parse_vitest_list(text, root)
        else:
            items = parse_jest_list(text, root)
        if not items and got.get("exit_code") not in (0, 5):   # pytest's 5 is "none collected"
            problems[runner] = (str(got.get("stderr") or "") + text)[-1500:].strip()
        tests += items
    total = len(tests)
    return {"runners": sorted(found), "tests": tests[:TESTS_MAX], "total": total,
            "problems": problems}


# ── running ────────────────────────────────────────────────────────────────

def _result(runner: str, tid: str, name: str, status: str, *, file: str = "", line: int = 0,
            message: str = "", duration: float = 0.0) -> Dict[str, Any]:
    return {"id": f"{runner}:{tid}", "runner": runner, "name": name, "file": file, "line": line,
            "status": status, "message": message[:MESSAGE_MAX], "duration": round(duration, 3)}


def parse_junit(xml_text: str, root: str = "") -> List[Dict[str, Any]]:
    """pytest's JUnit XML (`-o junit_family=xunit1`, which carries file and line)."""
    try:
        tree = ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise TestsError(502, f"The test report could not be read: {e}") from e
    out = []
    for case in tree.iter("testcase"):
        name = case.get("name") or ""
        file = _rel(root, case.get("file") or "")
        cls = case.get("classname") or ""
        mod = file[:-3].replace("/", ".") if file.endswith(".py") else ""
        inner = cls[len(mod) + 1:] if mod and cls.startswith(mod + ".") else ""
        tid = "::".join(p for p in (file or cls, *inner.split(".")) if p) + f"::{name}"
        status, message = "passed", ""
        for kind in ("failure", "error"):
            el = case.find(kind)
            if el is not None:
                status = "failed"
                message = "\n".join(x for x in (el.get("message"), el.text) if x)
                break
        sk = case.find("skipped")
        if status == "passed" and sk is not None:
            status, message = "skipped", sk.get("message") or ""
        line = case.get("line")
        out.append(_result("pytest", tid, " › ".join(p for p in (*inner.split("."), name) if p),
                           status, file=file, line=int(line) + 1 if line and line.isdigit() else 0,
                           message=message, duration=float(case.get("time") or 0)))
    return out


def parse_go_json(text: str) -> List[Dict[str, Any]]:
    """`go test -json`: one event a line; a test's output gathered for its failure."""
    output: Dict[Tuple[str, str], List[str]] = {}
    out = []
    for row in (text or "").splitlines():
        try:
            ev = json.loads(row)
        except ValueError:
            continue
        if not isinstance(ev, dict) or not ev.get("Test"):
            continue
        key = (str(ev.get("Package") or ""), str(ev["Test"]))
        act = ev.get("Action")
        if act == "output":
            output.setdefault(key, []).append(str(ev.get("Output") or ""))
        elif act in ("pass", "fail", "skip"):
            text_out = "".join(output.pop(key, []))
            m = re.search(r"\s(\w[\w.-]*_test\.go):(\d+):", text_out)
            out.append(_result("go", f"{key[0]}::{key[1]}", key[1],
                               {"pass": "passed", "fail": "failed", "skip": "skipped"}[act],
                               file=m.group(1) if m else key[0], line=int(m.group(2)) if m else 0,
                               message=text_out if act != "pass" else "",
                               duration=float(ev.get("Elapsed") or 0)))
    return out


def parse_cargo_text(text: str) -> List[Dict[str, Any]]:
    """`cargo test`'s plain lines: `test a::b ... ok|FAILED|ignored`, then each
    failure's output under `---- a::b stdout ----`."""
    status: Dict[str, str] = {}
    for m in re.finditer(r"^test (\S+) \.\.\. (ok|FAILED|ignored)", text or "", re.M):
        status[m.group(1)] = {"ok": "passed", "FAILED": "failed", "ignored": "skipped"}[m.group(2)]
    messages: Dict[str, str] = {}
    for m in re.finditer(r"^---- (\S+) stdout ----\n(.*?)(?=^---- |^failures:|^test result:|\Z)",
                         text or "", re.M | re.S):
        messages[m.group(1)] = m.group(2).strip()
    out = []
    for name, st in status.items():
        msg = messages.get(name, "")
        loc = re.search(r"(src/\S+\.rs|tests/\S+\.rs):(\d+):", msg)
        out.append(_result("cargo", name, name, st, file=loc.group(1) if loc else "",
                           line=int(loc.group(2)) if loc else 0, message=msg))
    return out


def parse_jest_json(text: str, runner: str, root: str) -> List[Dict[str, Any]]:
    """The JSON report jest writes with `--json`, and vitest with `--reporter=json`."""
    try:
        doc = json.loads(text)
    except ValueError as e:
        raise TestsError(502, f"The test report could not be read: {e}") from e
    out = []
    for f in doc.get("testResults") or [] if isinstance(doc, dict) else []:
        file = _rel(root, str(f.get("name") or f.get("testFilePath") or ""))
        cases = f.get("assertionResults") or f.get("testResults") or []
        if not cases and f.get("status") == "failed":
            out.append(_result(runner, f"{file}::", file, "failed", file=file,
                               message=str(f.get("message") or f.get("failureMessage") or "")))
        for c in cases:
            full = str(c.get("fullName") or c.get("title") or "")
            st = c.get("status")
            loc = c.get("location") or {}
            out.append(_result(runner, f"{file}::{full}", full,
                               "passed" if st == "passed" else "failed" if st == "failed" else "skipped",
                               file=file, line=int(loc.get("line") or 0) if isinstance(loc, dict) else 0,
                               message="\n".join(str(x) for x in c.get("failureMessages") or []),
                               duration=float(c.get("duration") or 0) / 1000.0))
    return out


def _split(ids: List[str]) -> Dict[str, List[str]]:
    by: Dict[str, List[str]] = {}
    for i in ids:
        runner, _, tid = str(i).partition(":")
        if runner in RUNNERS and tid:
            by.setdefault(runner, []).append(tid)
    return by


def _js_files_and_name(tids: List[str]) -> Tuple[List[str], str]:
    files = sorted({t.partition("::")[0] for t in tids if t.partition("::")[0]})
    names = {t.partition("::")[2] for t in tids if t.partition("::")[2]}
    pattern = ""
    if names and len(names) <= IDS_MAX:
        pattern = "^(" + "|".join(re.escape(n) for n in sorted(names)) + ")$"
    return files, pattern


def run_command(runner: str, cmd: str, tids: List[str], files: List[str], out: str) -> str:
    """The shell line that runs `tids` (or `files`, or everything) and writes
    the report to `out` where the runner can."""
    q = shlex.quote(cmd)
    pick = [shlex.quote(t) for t in tids[:IDS_MAX]]
    if runner == "pytest":
        targets = pick or [shlex.quote(f) for f in files]
        return (f"{q} -m pytest -q -p no:cacheprovider -o junit_family=xunit1 "
                f"--junitxml={shlex.quote(out)} " + " ".join(targets)).strip()
    if runner == "go":
        if tids:
            pkgs = sorted({t.partition("::")[0] for t in tids})
            names = sorted({t.partition("::")[2] for t in tids})
            return (f"{q} test -json -run " + shlex.quote("^(" + "|".join(names) + ")$") + " "
                    + " ".join(shlex.quote(p) for p in pkgs))
        return f"{q} test -json " + (" ".join(shlex.quote("./" + posixpath.dirname(f) or ".")
                                             for f in files) or "./...")
    if runner == "cargo":
        return f"{q} test --no-fail-fast -- --exact " + " ".join(pick) if tids else \
            f"{q} test --no-fail-fast"
    js_files, pattern = _js_files_and_name(tids) if tids else (files, "")
    targets = " ".join(shlex.quote(f) for f in js_files)
    name = f" -t {shlex.quote(pattern)}" if pattern else ""
    if runner == "vitest":
        return f"{q} run --reporter=json --outputFile={shlex.quote(out)} {targets}{name}".strip()
    return f"{q} --json --outputFile={shlex.quote(out)} {targets}{name}".strip()


_LAST: Dict[Tuple[str, str], Dict[str, Any]] = {}


async def run(client, account: str, root: str, *, ids: Optional[List[str]] = None,
              files: Optional[List[str]] = None, by: str = "person") -> Dict[str, Any]:
    """Run the tests named by `ids` (from `discover`), or those in `files`, or
    every test of every runner; the results test by test."""
    found = await runners(client, account, root)
    if not found:
        raise TestsError(404, "No test runner was found for this project in the workstation "
                              "(pytest, go test, cargo test, vitest or jest).")
    chosen = _split(ids or [])
    if ids and not chosen:
        raise TestsError(400, "None of those tests is one this window listed.")
    files = [f for f in (files or []) if isinstance(f, str) and f and ".." not in f.split("/")][:IDS_MAX]
    plan: List[Tuple[str, List[str], List[str]]] = []
    for runner, cmd in found.items():
        if chosen:
            if runner in chosen:
                plan.append((runner, chosen[runner], []))
        elif files:
            mine = [f for f in files if _runner_for_file(runner, f)]
            if mine:
                plan.append((runner, [], mine))
        else:
            plan.append((runner, [], []))
    if not plan:
        raise TestsError(404, "No test runner here runs those files.")
    started = time.time()
    results: List[Dict[str, Any]] = []
    outputs: Dict[str, str] = {}
    codes: Dict[str, Any] = {}
    for runner, tids, fs in plan:
        line = run_command(runner, found[runner], tids, fs, "$PANTHEON_REPORT")
        # The report goes in a folder only the person can read, made for this run
        # in their home: the workstation reads files there and nowhere else.
        script = ('d=$(mktemp -d "$HOME/.pantheon-tests.XXXXXX") || exit 97; '
                  'export PANTHEON_REPORT="$d/report"; '
                  + line.replace("'$PANTHEON_REPORT'", '"$PANTHEON_REPORT"')
                  + '; rc=$?; printf "\\nPANTHEON-REPORT %s\\n" "$PANTHEON_REPORT" >&2; exit $rc')
        got = await client.exec(account, script, shell="bash", cwd=root, timeout_s=RUN_TIMEOUT_S)
        stdout, stderr = str(got.get("stdout") or ""), str(got.get("stderr") or "")
        codes[runner] = got.get("exit_code")
        outputs[runner] = (stdout + stderr).replace("\r", "")[-OUTPUT_TAIL:]
        # The last such line is the script's own; one a test printed earlier is
        # not trusted with a read, or with the `rm -rf` below.
        marks = re.findall(r"^PANTHEON-REPORT (/\S+/\.pantheon-tests\.\w+/report)$", stderr, re.M)
        report_path = marks[-1] if marks else ""
        report = ""
        if report_path and runner in ("pytest", "vitest", "jest"):
            try:
                got_file = await client.read(account, report_path, max_bytes=REPORT_MAX)
                report = got_file["data"].decode("utf-8", "replace")
            except Exception as e:  # noqa: BLE001 — a run with no report says so in its output
                logger.info("tests: no report from %s: %s", runner, e)
                outputs[runner] = (f"Pantheon could not read the {runner} report: {e}\n"
                                   + outputs[runner])[-OUTPUT_TAIL:]
            finally:
                await client.exec(account, "rm -rf -- " + shlex.quote(posixpath.dirname(report_path)),
                                  shell="bash", timeout_s=30)
        try:
            if runner == "pytest":
                got_results = parse_junit(report, root) if report else []
            elif runner == "go":
                got_results = parse_go_json(stdout)
            elif runner == "cargo":
                got_results = parse_cargo_text(stdout + "\n" + stderr)
            else:
                got_results = parse_jest_json(report, runner, root) if report else []
        except TestsError as e:
            outputs[runner] = (e.message + "\n" + outputs[runner])[-OUTPUT_TAIL:]
            got_results = []
        results += got_results
    counts = {k: sum(1 for r in results if r["status"] == k) for k in ("passed", "failed", "skipped")}
    out = {"results": results[:TESTS_MAX], "total": len(results), "counts": counts,
           "exit_codes": codes, "output": outputs, "ran_at": time.time(),
           "seconds": round(time.time() - started, 2), "by": by,
           "scope": "chosen" if chosen else "files" if files else "all"}
    _LAST[(account, root)] = out
    return out


def _runner_for_file(runner: str, path: str) -> bool:
    ext = posixpath.splitext(path)[1].lower()
    return {"pytest": ext == ".py", "go": ext == ".go", "cargo": ext == ".rs",
            "vitest": ext in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx"),
            "jest": ext in (".js", ".mjs", ".cjs", ".ts", ".mts", ".cts", ".jsx", ".tsx")}[runner]


def last(account: str, root: str) -> Optional[Dict[str, Any]]:
    return _LAST.get((account, root))


def failure_text(result: Dict[str, Any]) -> str:
    """A failed test as the agent is handed it: which, where, and why."""
    where = f"{result['file']}:{result['line']}" if result.get("line") else result.get("file") or ""
    msg = (result.get("message") or "").strip()
    return (f"The test {result['name']} ({result['runner']}{', ' + where if where else ''}) failed."
            + (f"\n\n```\n{msg[-3000:]}\n```" if msg else ""))
