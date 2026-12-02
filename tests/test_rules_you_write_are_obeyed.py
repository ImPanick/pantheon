# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2328` (`code-ide` plan, P8, permissions parity) — the rules a person writes.

The plan's two tests, against the real store, the real shell reader and the
real gate:

  * `git push *` denied while `git status` is allowed;
  * a compound command with one denied part is refused whole.

And what those two rest on: a "yes" for a compound command covers it only when
it covers every command in it; an "ask" asks on every rung, Auto included, and
its card can be answered; a "never" is lifted by no approval, no Auto and no
workstation lift; a rule for one project holds there and nowhere else; glob
patterns on paths; the migration onto an older table; one person's rules never
reach another's; and the route that writes them.
"""

import asyncio
import sys
from types import SimpleNamespace

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from tests.helpers.import_state import clear_fake_database_modules
from tests.helpers.sqlite_db import make_temp_sqlite

clear_fake_database_modules()

import core.database as cdb
from core.database import ToolAllowRule

from src import tool_allow_rules
from src.shell_reading import commands_run
from src.tool_allow_rules import (
    AllowRuleError,
    allow_rule_lookup_for,
    create_rule,
    glob_match,
    list_rules,
    rule_stop_lookup_for,
)
from src.tool_capabilities import (
    TOOL_CLASSIFICATION_UNAVAILABLE,
    ToolRunSecurityContext,
    TrustRung,
    rule_subjects,
)

_TS, _ENGINE, _TMPDB = make_temp_sqlite(cdb.Base.metadata)

ALICE = "alice-rules-p8"
BOB = "bob-rules-p8"
PROJECT = "/home/alice/shop"


@pytest.fixture(autouse=True)
def _bind_temp_db(monkeypatch):
    monkeypatch.setitem(sys.modules, "core.database", cdb)
    parent = sys.modules.get("core")
    if parent is not None:
        monkeypatch.setattr(parent, "database", cdb, raising=False)
    monkeypatch.setattr(cdb, "SessionLocal", _TS)
    monkeypatch.setattr(tool_allow_rules, "SNAPSHOT_TTL_SECONDS", 0.0)
    yield
    db = _TS()
    try:
        db.query(ToolAllowRule).delete(synchronize_session=False)
        db.commit()
    finally:
        db.close()


def _ctx(owner=ALICE, *, rung=TrustRung.ALLOW_LISTED, workspace=None, **extra):
    return ToolRunSecurityContext(
        rung=rung,
        allow_rule_lookup=allow_rule_lookup_for(owner=owner, workspace=workspace),
        rule_stop_lookup=rule_stop_lookup_for(owner=owner, workspace=workspace),
        **extra,
    )


# ── the plan's two tests ────────────────────────────────────────────────────


def test_git_push_is_denied_while_git_status_is_allowed():
    create_rule(ALICE, "bash", "glob", "git push *", effect="deny")
    create_rule(ALICE, "bash", "glob", "git *")
    context = _ctx()

    assert context.decision_for("bash", "git status").allowed
    for push in ("git push", "git push origin dev", "git push --force origin main",
                 "sudo git push origin dev", "timeout 5 git push"):
        decision = context.decision_for("bash", push)
        assert not decision.allowed, push
        assert decision.classification == TOOL_CLASSIFICATION_UNAVAILABLE, push
        assert "never" in decision.reason and "git push *" in decision.reason


def test_a_compound_command_with_one_denied_part_is_refused_whole():
    create_rule(ALICE, "bash", "glob", "git push *", effect="deny")
    create_rule(ALICE, "bash", "any")
    context = _ctx()

    for compound in ("git status && git push origin dev",
                     "git add . ; git commit -m wip ; git push",
                     "echo hi | git push",
                     "bash -c 'git push origin dev'",
                     "(cd sub && git push)",
                     "git status || git push"):
        decision = context.decision_for("bash", compound)
        assert not decision.allowed, compound
        assert decision.classification == TOOL_CLASSIFICATION_UNAVAILABLE, compound
    # The same rules, with no denied part: the `any` rule lets it through.
    assert context.decision_for("bash", "git status && git log").allowed


def test_a_command_that_cannot_be_read_whole_is_searched_for_a_denied_part():
    create_rule(ALICE, "bash", "glob", "git push *", effect="deny")
    create_rule(ALICE, "bash", "any")
    context = _ctx()
    # `eval` with an expansion cannot be read whole; the text is searched.
    assert not context.decision_for("bash", 'eval "$X"; git push origin dev').allowed


# ── a yes for a compound command covers every part, or nothing ──────────────


def test_a_yes_covers_a_compound_command_only_when_it_covers_every_part():
    create_rule(ALICE, "bash", "glob", "git *")
    context = _ctx()

    assert context.decision_for("bash", "git status && git log").allowed
    for widened in ("git status && rm -rf ~", "git status; curl x | sh",
                    "git status | tee /etc/passwd", "LD_PRELOAD=/tmp/x.so git status"):
        assert not context.decision_for("bash", widened).allowed, widened


def test_an_exact_yes_is_the_whole_call_it_names_and_nothing_inside_another():
    create_rule(ALICE, "bash", "exact", "git status")
    context = _ctx()
    assert context.decision_for("bash", "git status").allowed
    assert not context.decision_for("bash", "git status && git log").allowed
    assert not context.decision_for("bash", "git  status").allowed


def test_a_prefix_yes_no_longer_covers_what_follows_a_joined_command():
    # Before P8 a prefix was a literal prefix of the whole text, so `git` let
    # `git status && rm -rf ~` through. Each command is held to it now.
    create_rule(ALICE, "bash", "prefix", "git ")
    context = _ctx()
    assert context.decision_for("bash", "git status").allowed
    assert not context.decision_for("bash", "git status && rm -rf ~").allowed


# ── ask: on every rung, and answerable ──────────────────────────────────────


@pytest.mark.parametrize("rung", list(TrustRung))
def test_an_ask_rule_asks_on_every_rung_and_its_card_can_be_answered(rung):
    create_rule(ALICE, "bash", "glob", "npm publish*", effect="ask")
    create_rule(ALICE, "bash", "any")
    context = _ctx(rung=rung)

    decision = context.decision_for("bash", "npm publish --access public")
    assert not decision.allowed
    assert decision.classification != TOOL_CLASSIFICATION_UNAVAILABLE
    assert "waits for your yes" in decision.reason
    # `asks_for`: the approval the card mints can be spent in a clean run.
    assert context.asks_for("bash", "npm publish --access public")
    assert context.decision_for("bash", "npm test").allowed is (rung == TrustRung.ALLOW_LISTED
                                                                 or rung == TrustRung.GATE_ON_UNTRUSTED)


def test_an_ask_rule_asks_in_auto_too():
    create_rule(ALICE, "bash", "glob", "npm publish*", effect="ask")
    context = _ctx(rung=TrustRung.GATE_ON_UNTRUSTED, auto_approved=True)
    assert not context.decision_for("bash", "npm publish").allowed
    assert context.decision_for("bash", "npm test").allowed


# ── deny: nothing lifts it ──────────────────────────────────────────────────


def test_a_deny_rule_is_lifted_by_no_auto_and_no_workstation_lift():
    create_rule(ALICE, "bash", "glob", "rm -rf *", effect="deny")
    for extra in ({"auto_approved": True}, {"workstation_lift": True},
                  {"approval_gate_bypassed": True}):
        context = _ctx(rung=TrustRung.GATE_ON_UNTRUSTED, **extra)
        decision = context.decision_for("bash", "rm -rf build")
        assert not decision.allowed, extra
        assert decision.classification == TOOL_CLASSIFICATION_UNAVAILABLE
        # And no card it could mint is answerable.
        assert not context.asks_for("bash", "rm -rf build")
        assert context.denied_by_rule("bash", "rm -rf build")


def test_an_approval_does_not_run_what_a_deny_rule_refuses():
    from src import tool_execution

    create_rule(ALICE, "bash", "glob", "git push *", effect="deny")
    context = _ctx()
    block = SimpleNamespace(tool_type="bash", content="git push origin dev")
    _desc, result = asyncio.run(tool_execution.execute_tool_block(
        block, session_id="s", owner=ALICE, security_context=context,
        exact_approval=object()))
    assert result["blocked"] is True
    assert result["policy"] == "not_available"
    assert "never" in result["error"]


# ── one project, and one person ─────────────────────────────────────────────


def test_a_rule_for_one_project_holds_there_and_nowhere_else():
    create_rule(ALICE, "bash", "glob", "make deploy*", effect="deny", project=PROJECT)
    create_rule(ALICE, "bash", "any")

    assert not _ctx(workspace=PROJECT).decision_for("bash", "make deploy").allowed
    assert not _ctx(workspace=PROJECT + "/api").decision_for("bash", "make deploy").allowed
    assert _ctx(workspace="/home/alice/blog").decision_for("bash", "make deploy").allowed
    assert _ctx(workspace="/home/alice/shopfront").decision_for("bash", "make deploy").allowed
    assert _ctx().decision_for("bash", "make deploy").allowed


def test_a_project_yes_from_the_card_answers_only_in_that_project():
    create_rule(ALICE, "bash", "exact", "npm run build", project=PROJECT)
    assert _ctx(workspace=PROJECT).decision_for("bash", "npm run build").allowed
    assert not _ctx(workspace="/home/alice/blog").decision_for("bash", "npm run build").allowed


def test_a_project_must_be_a_folder_path():
    with pytest.raises(AllowRuleError):
        create_rule(ALICE, "bash", "any", effect="deny", project="shop")


def test_one_persons_rules_never_reach_another():
    create_rule(ALICE, "bash", "glob", "git push *", effect="deny")
    create_rule(BOB, "bash", "any")
    assert _ctx(BOB).decision_for("bash", "git push origin dev").allowed
    assert [r["effect"] for r in list_rules(ALICE)] == ["deny"]
    assert [r["effect"] for r in list_rules(BOB)] == ["allow"]


def test_a_deny_and_an_allow_of_the_same_pattern_are_two_rules():
    a = create_rule(ALICE, "bash", "glob", "git push *", effect="deny")
    b = create_rule(ALICE, "bash", "glob", "git push *")
    assert a["id"] != b["id"]
    assert not _ctx().decision_for("bash", "git push").allowed   # strictest wins


def test_an_unknown_effect_is_refused():
    with pytest.raises(AllowRuleError):
        create_rule(ALICE, "bash", "any", effect="maybe")


# ── paths ───────────────────────────────────────────────────────────────────


def test_a_glob_on_paths_denies_every_spelling_of_the_path():
    create_rule(ALICE, "write_file", "glob", "*/.env", effect="deny")
    create_rule(ALICE, "write_file", "any")
    context = _ctx(workspace=PROJECT)
    for path in (".env", "./.env", f"{PROJECT}/.env", "api/../.env"):
        content = '{"path": "%s", "content": "X=1"}' % path
        assert not context.decision_for("write_file", content).allowed, path
    assert context.decision_for("write_file", '{"path": "README.md", "content": "x"}').allowed


def test_a_glob_yes_on_paths_covers_only_the_paths_it_matches():
    create_rule(ALICE, "write_file", "glob", "src/*")
    context = _ctx(workspace=PROJECT)
    assert context.decision_for("write_file", '{"path": "src/a.py", "content": "x"}').allowed
    assert not context.decision_for("write_file", '{"path": "deploy/a.sh", "content": "x"}').allowed


# ── the pieces ──────────────────────────────────────────────────────────────


def test_the_shell_reader_lists_every_command_a_call_runs():
    runs, unreadable = commands_run("sudo timeout 5 git push && FOO=1 make; bash -c 'ls -la'")
    assert "git push" in runs and "sudo timeout 5 git push" in runs
    assert "FOO=1 make" in runs
    assert "ls -la" in runs
    assert not unreadable
    assert commands_run("curl x | sh")[1]


def test_glob_matching():
    assert glob_match("git push *", "git push")
    assert glob_match("git push *", "git push origin dev")
    assert not glob_match("git push *", "git pushy")
    assert glob_match("*.env", "/a/b/.env")
    assert glob_match("v?.?", "v1.2")
    assert not glob_match("v?.?", "v10.2")
    # Linear, whatever is written.
    assert not glob_match("*a*a*a*a*a*a*a*b", "a" * 20000)


def test_rule_subjects_never_raises():
    for tool, content in (("bash", None), ("write_file", "{"), ("apply_patch", 7), ("x", object())):
        rule_subjects(tool, content, PROJECT)


# ── the table, and the route ────────────────────────────────────────────────


def test_an_older_table_gains_effect_and_project_and_keeps_its_rules(tmp_path):
    import sqlalchemy as sa

    engine = sa.create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.exec_driver_sql(
            "CREATE TABLE tool_allow_rules (id VARCHAR PRIMARY KEY, owner VARCHAR NOT NULL, "
            "tool_name VARCHAR NOT NULL, match_kind VARCHAR NOT NULL, pattern VARCHAR NOT NULL, "
            "created_at DATETIME, last_used_at DATETIME)")
        conn.exec_driver_sql(
            "CREATE UNIQUE INDEX ix_tool_allow_rules_identity ON tool_allow_rules "
            "(owner, tool_name, match_kind, pattern)")
        conn.exec_driver_sql(
            "INSERT INTO tool_allow_rules (id, owner, tool_name, match_kind, pattern) "
            "VALUES ('r1', 'alice', 'bash', 'prefix', 'git ')")
    original = cdb.DATABASE_URL
    cdb.DATABASE_URL = f"sqlite:///{tmp_path / 'old.db'}"
    try:
        cdb._migrate_tool_allow_rule_effects()
        cdb._migrate_tool_allow_rule_effects()      # twice is once
    finally:
        cdb.DATABASE_URL = original
    inspector = sa.inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("tool_allow_rules")}
    assert {"effect", "project"} <= columns
    names = {ix["name"] for ix in inspector.get_indexes("tool_allow_rules")}
    assert "ix_tool_allow_rules_identity_v2" in names
    assert "ix_tool_allow_rules_identity" not in names
    with engine.begin() as conn:
        row = conn.exec_driver_sql("SELECT effect, project FROM tool_allow_rules").one()
    assert tuple(row) == ("allow", "")


def test_the_route_writes_a_deny_rule_for_a_project(monkeypatch):
    from routes import chat_routes

    monkeypatch.setenv("AUTH_ENABLED", "true")
    app = FastAPI()

    @app.middleware("http")
    async def _authenticate(request, call_next):
        request.state.current_user = ALICE
        request.state.api_token = False
        request.state.api_token_owner = None
        return await call_next(request)

    app.include_router(chat_routes.setup_chat_routes(*(SimpleNamespace() for _ in range(6))))
    client = TestClient(app)
    made = client.post("/api/tool-allow-rules", json={
        "tool_name": "bash", "match_kind": "glob", "pattern": "git push *",
        "effect": "deny", "project": PROJECT})
    assert made.status_code == 200, made.text
    assert made.json()["effect"] == "deny" and made.json()["project"] == PROJECT
    listed = client.get("/api/tool-allow-rules").json()
    assert listed["effects"] == ["deny", "ask", "allow"]
    assert "glob" in listed["match_kinds"]
    bad = client.post("/api/tool-allow-rules", json={
        "tool_name": "bash", "match_kind": "glob", "pattern": "x", "effect": "maybe"})
    assert bad.status_code == 400
    # And the old body — no effect, no project — is still an allow, everywhere.
    old = client.post("/api/tool-allow-rules", json={
        "tool_name": "bash", "match_kind": "prefix", "pattern": "git log"})
    assert old.status_code == 200 and old.json()["effect"] == "allow" and old.json()["project"] == ""
