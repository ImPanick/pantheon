# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2660` — Apollo asks a person's own hosts how they are (host-access phase H1).

The owner, 2026-12-19: *"Is there a way to link shell access securely for a
users infrastructure? So that way Apollo can read the telemetry, diagnose any
potential issues flagged, and then triage as needed"*; on the plan, *"Why not
options for all 3?"*; his go, 2026-12-22: *"Knock them out"*.

**Measured before this file:** one host only (`netagent_url`), reached through
`host_shell`, which runs any command the denylist lets through and so always
asks. Nothing could ask a machine a read-only question without a card, and an
alert's goal had no way to ask the machine the alert was about.

Driven: the real network agent on loopback with its real diagnose table, a
real SQLite hosts table with the real sealing, the real `host` tool and the
real routes over HTTP.
"""

from __future__ import annotations

import asyncio
import json
import platform
import subprocess
import threading
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker
from sqlalchemy.pool import NullPool

from netagent import diag as D
from netagent import server as S
from src import hosts as H
from src.agent_tools import hosts_tools as HT

ROOT = Path(__file__).resolve().parents[1]


def _run(coro):
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


# ── the host's own table ─────────────────────────────────────────────────────

def test_every_verb_is_a_fixed_program_with_no_shell_on_linux():
    for name, verb in D.VERBS.items():
        arg = {"unit": "nginx.service", "container": "web", "disk": "sda", "since": "6h", "word": "timeout",
               "interface": "eth0", "target": "10.0.0.5", "address:port": "10.0.0.5:443", "folder": "var",
               "config": "nginx", "door": "10.0.0.5:443", None: ""}[verb.arg]
        argv = D.check(name, arg, system="Linux")
        assert isinstance(argv, list) and argv and all(isinstance(a, str) for a in argv), name
        assert argv[0] not in ("sh", "bash", "/bin/sh", "env", "sudo"), (name, argv)
        if arg:
            said = {"since": "6 hours ago", "door": "10.0.0.5 443"}.get(verb.arg, arg)
            assert said in " ".join(argv), (name, argv)


@pytest.mark.parametrize("verb,arg", [
    ("service", "nginx; rm -rf /"), ("service", "--vacuum-time=1s"), ("journal", "a b"),
    ("journal", "$(id)"), ("container_logs", "-f"), ("smart", "../../etc/passwd"),
    ("smart", "sda1"), ("errors", "1y"), ("errors", "--since"), ("uptime", "x"),
    ("rm", ""), ("exec", "ls"), ("", ""),
])
def test_anything_but_a_verb_and_one_plain_word_is_refused_at_the_host(verb, arg):
    with pytest.raises(D.Refusal):
        D.check(verb, arg, system="Linux")


def test_a_verb_that_needs_its_word_says_which_word():
    with pytest.raises(D.Refusal, match="needs a service name"):
        D.check("journal", "", system="Linux")


def test_a_question_runs_without_a_shell_and_with_its_own_environment(monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen.update(kw, argv=argv)
        return subprocess.CompletedProcess(argv, 0, stdout="ok\n", stderr="")

    monkeypatch.setenv("PANTHEON_SECRET_KEY", "never-sent")
    out = D.run("journal", "nginx", runner=fake) if platform.system() == "Linux" else D.run("uptime", runner=fake)
    assert out["allowed"] and out["output"] == "ok\n"
    assert seen["shell"] is False and isinstance(seen["argv"], list)
    assert "PANTHEON_SECRET_KEY" not in seen["env"]


def test_a_missing_program_and_a_slow_one_are_said_in_words():
    def missing(argv, **kw):
        raise FileNotFoundError(argv[0])

    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 20)

    assert "is not installed" in D.run("uptime", runner=missing)["stderr"]
    late = D.run("uptime", runner=slow)
    assert late["timed_out"] is True and "did not answer" in late["stderr"]


def test_the_forced_command_reads_one_question_from_ssh(monkeypatch, capsys):
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "uptime extra words")
    assert D.main([]) == 2
    assert "at most one argument" in json.loads(capsys.readouterr().out)["error"]
    monkeypatch.setenv("SSH_ORIGINAL_COMMAND", "")
    assert D.main([]) == 0
    assert {v["verb"] for v in json.loads(capsys.readouterr().out)["verbs"]} == set(D.VERBS)


# ── the agent's route ────────────────────────────────────────────────────────

@pytest.fixture()
def live(tmp_path, monkeypatch):
    """The agent with a known token, and the base address it answers on."""
    import netagent.tokens as tok
    raw = "pan_" + "a" * 40
    monkeypatch.setattr(S, "load_or_create", lambda state: (tok.hash_token(raw), None))

    def make(diag_enabled=True):
        httpd = S.serve(bind="127.0.0.1", port=0, state_dir=tmp_path, serve_forever=False,
                        diag_enabled=diag_enabled)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        live.made.append(httpd)
        return f"http://127.0.0.1:{httpd.server_address[1]}", raw
    live.made = []
    yield make
    for h in live.made:
        h.shutdown()
        h.server_close()


def _host(base, raw, name="r430"):
    return {"id": "x", "name": name, "backend": "netagent", "address": base, "secret": raw}


def test_the_route_is_off_until_the_operator_turns_it_on(live):
    from src import netagent_client as N
    base, raw = live(diag_enabled=False)
    out = _run(N.diag(_host(base, raw), "uptime"))
    assert out["exit_code"] == 1 and "--allow-diag" in out["error"]


def test_the_agent_answers_a_named_question_and_refuses_anything_else(live):
    from src import netagent_client as N
    base, raw = live()
    listed = _run(N.diag(_host(base, raw), ""))
    assert {v["verb"] for v in listed["verbs"]} == set(D.VERBS)
    answer = _run(N.diag(_host(base, raw), "os"))
    assert answer["allowed"] is True and answer["exit_code"] == 0 and answer["output"]
    bad = _run(N.diag(_host(base, raw), "service", "x;id"))
    assert bad["refused"] is True and "not a service name" in bad["error"]
    wrong = _run(N.diag(_host(base, "pan_" + "b" * 40), "os"))
    assert "refused its token" in wrong["error"]


def test_where_a_question_goes_is_the_host_row_and_never_the_question(monkeypatch):
    """The host's address is the owner's; nothing the model sends moves it."""
    from src import netagent_client as N
    from src import paced_http
    seen = {}

    class R:
        status_code = 200

        @staticmethod
        def json():
            return {"allowed": True, "exit_code": 0, "output": "fine"}

    async def fake_get(url, **kw):
        seen["url"] = url
        seen["auth"] = kw.get("headers", {}).get("Authorization")
        return R()

    monkeypatch.setattr(paced_http, "get", fake_get)
    for verb, arg in [("http://169.254.169.254/", ""), ("os", "&verb=x#@evil.example.com")]:
        _run(N.diag(_host("http://10.0.0.5:7010", "tok"), verb, arg))
        assert seen["url"].startswith("http://10.0.0.5:7010/diag?"), seen["url"]
        assert "evil.example.com/" not in seen["url"].split("?")[0]
        assert seen["auth"] == "Bearer tok"


# ── the hosts table ──────────────────────────────────────────────────────────

@pytest.fixture()
def world(tmp_path, monkeypatch):
    import core.database as cdb
    import src.secret_storage as ss
    engine = create_engine(f"sqlite:///{tmp_path / 'h.db'}", connect_args={"check_same_thread": False},
                           poolclass=NullPool)
    cdb.Base.metadata.create_all(engine, tables=[cdb.ManagedHost.__table__, cdb.Group.__table__,
                                                 cdb.GroupMember.__table__])
    factory = sessionmaker(bind=engine, autoflush=False, autocommit=False)
    monkeypatch.setattr(cdb, "SessionLocal", factory)
    monkeypatch.setattr(ss, "_KEY_PATH", tmp_path / ".app_key")
    monkeypatch.setattr(ss, "_ring", None)
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: "")
    monkeypatch.setattr(H, "_groups_of", lambda user: {"cy": ["g1"]}.get(user, []))
    factory.engine = engine
    return factory


def test_a_host_is_refused_in_words_when_it_is_not_one(world):
    for data, words in [({"name": "R 430", "address": "http://a:1", "secret": "t"}, "lower-case"),
                        ({"name": "r430", "address": "ftp://a", "secret": "t"}, "network agent's address"),
                        ({"name": "r430", "address": "http://u:p@a:1", "secret": "t"}, "network agent's address"),
                        ({"name": "r430", "address": "http://a:1"}, "Paste the token"),
                        ({"name": "this-host", "address": "http://a:1", "secret": "t"}, "pick another"),
                        ({"name": "r430", "address": "http://a:1", "secret": "t", "backend": "ftp"}, "way in"),
                        ({"name": "r430", "address": "http://a:1", "secret": "t", "owner": "ada",
                          "group_id": "g1"}, "not both"),
                        ({"name": "r430", "address": "http://a:1", "secret": "t", "instances": "a b c d e f g h i j k l m n o p q"},
                         "at most")]:
        with pytest.raises(H.HostError, match=words):
            H.save_host(data)


def test_the_token_is_sealed_at_rest_and_never_listed_and_a_blank_one_keeps_it(world):
    saved = H.save_host({"name": "r430", "address": "http://10.0.0.5:7010/", "secret": "pan_secret",
                         "owner": "ada", "instances": "10.0.0.5:9100, r430.lan"})
    assert saved["address"] == "http://10.0.0.5:7010" and saved["has_secret"]
    assert "pan_secret" not in json.dumps(H.list_hosts("ada"))
    with world.engine.connect() as c:
        raw = c.exec_driver_sql("select secret from managed_hosts").scalar()
    assert "pan_secret" not in raw
    H.save_host({"address": "http://10.0.0.6:7010"}, saved["id"])
    assert H.load(saved["id"])["secret"] == "pan_secret"
    with pytest.raises(H.HostError, match="already called"):
        H.save_host({"name": "r430", "address": "http://b:1", "secret": "t"})


def test_a_person_reaches_their_own_and_their_groups_hosts_and_an_admin_every_one(world):
    H.save_host({"name": "mine", "address": "http://a:1", "secret": "t", "owner": "ada"})
    H.save_host({"name": "team", "address": "http://b:1", "secret": "t", "group_id": "g1"})
    H.save_host({"name": "theirs", "address": "http://c:1", "secret": "t", "owner": "bob"})
    names = lambda who, admin=False: [h["name"] for h in H.list_hosts(who, admin=admin)]  # noqa: E731
    assert names("ada") == ["mine"]
    assert names("cy") == ["team"]
    assert names("root", admin=True) == ["mine", "team", "theirs"]
    with pytest.raises(H.HostError, match="No host you may reach is called"):
        H.pick("theirs", "ada", admin=False)
    assert H.pick("mine", "ada", admin=False)["secret"] == "t"


def test_the_local_agent_is_listed_from_its_settings_for_an_admin_only(world, monkeypatch):
    from src import netagent_client as N
    monkeypatch.setattr(N, "_setting", lambda key: {"netagent_url": "http://127.0.0.1:7010",
                                                     "netagent_token": "tok"}.get(key, ""))
    assert [h["name"] for h in H.list_hosts("root", admin=True)] == ["this-host"]
    assert H.list_hosts("ada") == []
    assert H.load(H.LOCAL_ID)["secret"] == "tok"
    with pytest.raises(H.HostError, match="Settings → Networks"):
        H.save_host({"address": "http://x:1"}, H.LOCAL_ID)


def test_an_alerts_instance_finds_the_host_it_is_about(world):
    H.save_host({"name": "r430", "address": "http://a:1", "secret": "t", "instances": "10.0.0.5:9100"})
    H.save_host({"name": "nas", "address": "http://b:1", "secret": "t"})
    assert [h["name"] for h in H.for_instance("10.0.0.5:9100", everyone=True)] == ["r430"]
    assert [h["name"] for h in H.for_instance("10.0.0.5", everyone=True)] == ["r430"]
    assert [h["name"] for h in H.for_instance("nas.lan:9100", everyone=True)] == ["nas"]
    assert H.for_instance("10.0.0.9:9100", everyone=True) == []


def test_an_alerts_goal_names_the_host_and_its_lead_may_ask_it(world):
    from src import telemetry_alerts as A
    H.save_host({"name": "r430", "address": "http://a:1", "secret": "t", "instances": "10.0.0.5:9100"})
    alert = {"labels": {"alertname": "DiskFilling", "instance": "10.0.0.5:9100"}, "source": "prom",
             "since": "now", "summary": "s", "description": "d", "fingerprint": "f",
             "instance": "10.0.0.5:9100"}
    brief = A.goal_brief(alert)
    assert "host tool (host “r430”)" in brief and "Diagnosing only reads" in brief
    assert "host" in A.LEAD["tools"]
    alert["instance"] = alert["labels"]["instance"] = "elsewhere:9100"
    assert "host tool" not in A.goal_brief(alert)


# ── the tool ─────────────────────────────────────────────────────────────────

@pytest.fixture()
def may(monkeypatch):
    allowed = {"ada": True, "root": True}
    monkeypatch.setattr(H, "may_use", lambda user, privilege=H.PRIVILEGE:
                        privilege == H.PRIVILEGE and allowed.get(user, False))
    monkeypatch.setattr(HT, "_admin", lambda owner: owner == "root")
    return allowed


def test_the_tool_asks_the_host_and_reads_its_answer(world, live, may):
    base, raw = live()
    H.save_host({"name": "r430", "address": base, "secret": raw, "owner": "ada"})
    listed = _run(HT.run_host({"action": "hosts"}, owner="ada"))
    assert "“r430”" in listed["output"] and raw not in listed["output"]
    verbs = _run(HT.run_host({"action": "verbs", "host": "r430"}, owner="ada"))
    assert "- journal [unit:" in verbs["output"]
    out = _run(HT.run_host("diagnose r430 os", owner="ada"))
    assert out["exit_code"] == 0 and out["output"].startswith("“r430” answered os:")
    refused = _run(HT.run_host({"action": "diagnose", "host": "r430", "verb": "service",
                                "arg": "x;id"}, owner="ada"))
    assert refused["exit_code"] == 1 and "not a service name" in refused["error"]


def test_a_person_without_the_grant_or_the_host_is_refused(world, may):
    H.save_host({"name": "r430", "address": "http://127.0.0.1:9", "secret": "t", "owner": "ada"})
    assert "may not reach hosts" in _run(HT.run_host({"action": "hosts"}, owner="bob"))["error"]
    assert HT.withheld_because("bob") == "privilege"
    assert HT.withheld_because("ada") is None
    H.delete_host(H.list_hosts("ada")[0]["id"])
    assert HT.withheld_because("ada") == "feature"


@pytest.mark.parametrize("content,words", [
    ('{"action": "run"}', "not a `host` action"),
    ('{"action": "diagnose", "host": "r430"}', "needs “verb”"),
    ('{"action": "diagnose", "verb": "journal", "arg": "a b"}', "one word"),
    ("{not json", "JSON object"),
])
def test_bad_arguments_are_refused_before_anything_is_asked(content, words):
    args, problem = HT.parse_args(content)
    assert problem and words in problem


def test_the_tool_is_wired_through_every_surface():
    from src.agent_tools import TOOL_HANDLERS, TOOL_TAGS
    from src.tool_schemas import FUNCTION_TOOL_SCHEMAS
    from src.tool_index import BUILTIN_TOOL_DESCRIPTIONS
    from src.tool_capabilities import _ACTION_CAPABILITIES, ToolEffect
    from src.tool_security import PLAN_MODE_READONLY_TOOLS
    import src.agent_loop as loop
    assert "host" in TOOL_HANDLERS and "host" in TOOL_TAGS
    schema = next(s for s in FUNCTION_TOOL_SCHEMAS if s["function"]["name"] == "host")
    assert schema["function"]["parameters"]["properties"]["action"]["enum"] == list(HT.ACTIONS)
    assert "host" in BUILTIN_TOOL_DESCRIPTIONS and "host" in loop.TOOL_SECTIONS
    assert set(_ACTION_CAPABILITIES["host"]) == set(HT.ACTIONS)
    assert "host" in PLAN_MODE_READONLY_TOOLS
    # `B2673`: every action but `fix` is a diagnose question. A fix is the
    # widest kind, and plan mode refuses it at the dispatcher.
    for action in HT.ACTIONS:
        if action in HT.CHANGES:
            continue
        caps = _ACTION_CAPABILITIES["host"][action]
        assert not ({ToolEffect.WRITE_PRIVATE, ToolEffect.EXTERNAL_SIDE_EFFECT,
                     ToolEffect.DESTRUCTIVE, ToolEffect.EXECUTE_CODE} & set(caps.effects))
    from core.auth import DEFAULT_PRIVILEGES
    assert DEFAULT_PRIVILEGES["can_use_hosts"] is False


# ── the routes ───────────────────────────────────────────────────────────────

@pytest.fixture()
def client(world, may, monkeypatch):
    from fastapi import FastAPI, HTTPException
    from fastapi.testclient import TestClient
    import routes.host_routes as R
    import src.auth_helpers as AH

    def admin_only(request):
        if request.headers.get("x-user") != "root":
            raise HTTPException(403, "Admin only")
    monkeypatch.setattr(R, "require_admin", admin_only)
    monkeypatch.setattr(AH, "get_current_user", lambda request: request.headers.get("x-user"))
    app = FastAPI()
    app.include_router(R.setup_host_routes())
    return TestClient(app)


def test_a_person_sets_up_their_own_hosts_and_only_an_admin_gives_one_away(client, live):
    base, raw = live()
    ada, root, bob = {"x-user": "ada"}, {"x-user": "root"}, {"x-user": "bob"}
    assert client.get("/api/hosts", headers=bob).status_code == 403
    # `B2675`: a group's host is set up by the group's owner or a manager;
    # ada runs no group, so naming one is refused rather than dropped.
    refused = client.post("/api/hosts", headers=ada, json={"name": "r430", "address": base, "secret": raw,
                                                           "group_id": "g9"})
    assert refused.status_code == 403
    r = client.post("/api/hosts", headers=ada, json={"name": "r430", "address": base, "secret": raw,
                                                      "owner": "bob"})
    assert r.status_code == 200, r.text
    host = r.json()["host"]
    assert host["owner"] == "ada" and host["group_id"] == ""
    listed = client.get("/api/hosts", headers=ada).json()
    assert listed["admin"] is False and raw not in json.dumps(listed)
    said = client.post(f"/api/hosts/{host['id']}/test", headers=ada).json()
    assert said["ok"] is True and f"answers {len(D.VERBS)} diagnose questions" in said["sentence"]
    given = client.post("/api/hosts", headers=root, json={"name": "team", "address": base,
                                                           "secret": raw, "group_id": "g1"})
    assert given.json()["host"]["group_id"] == "g1"
    assert client.patch(f"/api/hosts/{given.json()['host']['id']}", headers=ada,
                        json={"enabled": False}).status_code == 404
    assert [h["name"] for h in client.get("/api/hosts", headers=root).json()["hosts"]] == ["r430", "team"]
    assert client.delete(f"/api/hosts/{host['id']}", headers=ada).json() == {"removed": True}


def test_a_token_cannot_set_up_a_host(client):
    """A host is set up by a person at a screen: a bearer token is refused
    before anything is read, whoever it names."""
    from starlette.middleware.base import BaseHTTPMiddleware

    async def as_token(request, call_next):
        request.state.api_token = True
        return await call_next(request)
    client.app.add_middleware(BaseHTTPMiddleware, dispatch=as_token)
    r = client.get("/api/hosts", headers={"x-user": "root"})
    assert r.status_code == 403 and "not a token" in r.json()["detail"]


def test_settings_has_a_host_access_panel_its_module_draws():
    html = (ROOT / "static/index.html").read_text(encoding="utf-8")
    js = (ROOT / "static/js/hostsSettings.js").read_text(encoding="utf-8")
    registry = (ROOT / "static/js/settings/registry.js").read_text(encoding="utf-8")
    settings_js = (ROOT / "static/js/settings.js").read_text(encoding="utf-8")
    assert 'data-settings-panel="hosts"' in html and "id: 'hosts'" in registry
    assert "import('./hostsSettings.js')" in settings_js
    for path in ("'/api/hosts'", "`/api/hosts/${encodeURIComponent(host.id)}/test`"):
        assert path in js
    import re
    for el_id in set(re.findall(r"\$\('([a-z-]+)'\)", js)):
        assert f'id="{el_id}"' in html, el_id
