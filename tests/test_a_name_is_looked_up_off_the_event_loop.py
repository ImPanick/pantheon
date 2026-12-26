# SPDX-License-Identifier: AGPL-3.0-or-later
"""Checking where an address leads does not keep everybody else waiting.

An address somebody typed is resolved to decide whether it may be reached, and
a name server that does not answer holds its caller for seconds. On the event
loop, one person saving a calendar whose name is slow to resolve was every
person's page standing still.

The calendar's doors through their real handlers; the rest by reading the tree.
"""
import ast
import socket
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import routes.calendar_routes as calendar_routes

ROOT = Path(__file__).resolve().parent.parent

#: What resolves a name before it answers.
LOOKS_A_NAME_UP = {
    "validate_caldav_url", "validate_webhook_url", "validate_public_http_url", "is_public_http_url",
    "check_outbound_url", "is_lan_destination", "_resolve_hostname_ips", "_validated_public_ips",
}


def test_no_async_function_calls_one_of_them_itself():
    found = []

    def look(node, inside, path):
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.FunctionDef, ast.Lambda, ast.AsyncFunctionDef)):
                continue
            if isinstance(child, ast.Call):
                name = getattr(child.func, "attr", None) or getattr(child.func, "id", None)
                if name in LOOKS_A_NAME_UP:
                    found.append(f"{path.relative_to(ROOT)}:{child.lineno} {inside}: {name}")
            look(child, inside, path)
    for folder in ("src", "routes", "services", "core"):
        for path in (ROOT / folder).rglob("*.py"):
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.AsyncFunctionDef):
                    look(node, node.name, path)
    assert not found, "run these with asyncio.to_thread:\n" + "\n".join(found)


@pytest.fixture
def calendar(monkeypatch):
    import asyncio
    kept = []
    where = []
    monkeypatch.setattr(calendar_routes, "_require_user", lambda request: "rowan", raising=False)
    monkeypatch.setattr("src.caldav_sync._load_caldav_accounts", lambda owner: [dict(a) for a in kept])
    monkeypatch.setattr("routes.prefs_routes._load_for_user", lambda owner: {})
    monkeypatch.setattr("routes.prefs_routes._save_for_user",
                        lambda owner, prefs: kept.__setitem__(slice(None), prefs["caldav_accounts"]))

    def resolve(host, *a, **k):
        try:
            asyncio.get_running_loop()
            where.append("on the loop")
        except RuntimeError:
            where.append("beside it")
        during = resolve.during.pop(0) if resolve.during else None
        if during:
            during()
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", 0))]
    resolve.during = []
    monkeypatch.setattr("src.caldav_sync.socket.getaddrinfo", resolve)
    monkeypatch.setattr("src.secret_storage.encrypt", lambda v: "sealed:" + v)
    app = FastAPI()
    app.include_router(calendar_routes.setup_calendar_routes())
    return TestClient(app), kept, where, resolve


def test_saving_a_calendar_looks_its_name_up_beside_the_loop(calendar):
    client, kept, where, _ = calendar
    made = client.post("/api/calendar/config/accounts", json={
        "url": "https://dav.example.org/rowan", "username": "rowan", "password": "word", "label": "Work"})
    assert made.status_code == 200, made.text
    changed = client.put(f"/api/calendar/config/accounts/{made.json()['id']}",
                         json={"url": "https://dav.example.org/other"})
    assert changed.status_code == 200, changed.text
    assert [(a["label"], a["url"]) for a in kept] == [("Work", "https://dav.example.org/other")]
    assert where and set(where) == {"beside it"}, where


@pytest.mark.parametrize("door", ["one account", "the first account"])
def test_an_account_saved_while_a_name_is_looked_up_is_kept(calendar, door):
    client, kept, _, resolve = calendar
    kept.append({"id": "a1", "label": "Work", "url": "https://old.example.org", "username": "rowan"})
    resolve.during.append(lambda: kept.append(
        {"id": "a2", "label": "Home", "url": "https://home.example.org", "username": "rowan"}))
    body = {"url": "https://new.example.org", "username": "rowan"}
    if door == "one account":
        answer = client.put("/api/calendar/config/accounts/a1", json=body)
    else:
        answer = client.post("/api/calendar/config", json=body)
    assert answer.status_code == 200, answer.text
    assert [(a["id"], a["url"]) for a in kept] == [
        ("a1", "https://new.example.org"), ("a2", "https://home.example.org")]
