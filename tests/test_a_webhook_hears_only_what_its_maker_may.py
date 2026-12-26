# SPDX-License-Identifier: AGPL-3.0-or-later
"""A webhook hears the chats its maker may hear, and goes where it was allowed.

Running the instance (`can_run_instance`) covers webhooks and does not cover
reading other people's chats, so a webhook added by a person who runs it and is
no admin hears that person's chats. One an admin added, and every one from
before this was recorded, hears every chat as it always has.

A webhook the agent added is checked as a public address when it is added, and
is held to that at each delivery; one a person typed may be on the LAN (`B692`).

Through the real app, its routes, its accounts and its database; only the
socket is a stand-in.
"""
import pytest

from tests.helpers.gated_app import gated_app_probe

_PROBE = r'''
import asyncio, json, threading
from core.database import SessionLocal, Webhook
import src.webhook_manager as W
from src.agent_tools.admin_tools import do_manage_webhooks

manager = app_module.webhook_manager
got = []

async def sent(self, url, body, headers, ip):
    got.append([url, json.loads(body)["event"], json.loads(body)["data"].get("text")])
    class Answer:
        status_code = 200
        headers = {}
    return Answer()
W.WebhookManager._send_request = sent

auth_manager = app_module.auth_manager
auth_manager.set_privileges(MEMBER, {"can_run_instance": True})
form = lambda name, url: {"name": name, "url": url, "events": "chat.message,chat.completed"}
RESULT["made"] = [client(MEMBER).post("/api/webhooks", data=form("theirs", "https://93.184.215.14/member")).status_code,
                  client(ADMIN).post("/api/webhooks", data=form("all", "https://93.184.215.15/admin")).status_code]
db = SessionLocal()
db.add(Webhook(id="older", name="older", url="https://93.184.215.16/older", events="chat.message", is_active=True))
db.commit(); db.close()

async def settle():
    for _ in range(200):
        await asyncio.sleep(0.01)
        if not manager._bg_tasks:
            break

def paths(text):
    return sorted(u.rsplit("/", 1)[1] for u, _e, t in got if t == text)

async def main():
    await manager.fire("chat.message", {"text": "the admin's words"}, owner=ADMIN)
    await manager.fire("chat.message", {"text": "the member's words"}, owner=MEMBER)
    await manager.fire("chat.message", {"text": "nobody named"})
    await settle()
asyncio.run(main())
for text in ("the admin's words", "the member's words", "nobody named"):
    RESULT[text] = paths(text)
RESULT["listed"] = {h["name"]: h["every_chat"] for h in client(ADMIN).get("/api/webhooks").json()}

# The agent's: a public name when it is added, a LAN one by the time it is used.
where = {"hook.example": "93.184.215.20"}
looked_up_on = set()
import ipaddress
def resolve(host):
    looked_up_on.add(threading.current_thread() is threading.main_thread())
    return [ipaddress.ip_address(where[host])]
W._resolve_hostname_ips = resolve
async def agents():
    r = await do_manage_webhooks(json.dumps({"action": "add", "name": "agents", "url": "https://hook.example/agent",
                                             "events": "chat.message"}), owner=ADMIN)
    looked_up_on.clear()
    r2 = await manager.fire("chat.message", {"text": "while public"}, owner=ADMIN)
    await settle()
    where["hook.example"] = "192.168.1.9"
    await manager.fire("chat.message", {"text": "after it moved"}, owner=ADMIN)
    await settle()
    return r
RESULT["agent_add"] = asyncio.run(agents())["exit_code"]
RESULT["while public"], RESULT["after it moved"] = paths("while public"), paths("after it moved")
RESULT["looked_up_on_the_loop"] = True in looked_up_on
typed = client(ADMIN).post("/api/webhooks", data=form("lan", "https://hook.example/typed"))
RESULT["typed"] = typed.status_code
async def lan():
    await manager.fire("chat.message", {"text": "to the lan"}, owner=ADMIN)
    await settle()
asyncio.run(lan())
RESULT["to the lan"] = paths("to the lan")
'''


@pytest.fixture(scope="module")
def answered(tmp_path_factory):
    return gated_app_probe(tmp_path_factory.mktemp("webhooks"), _PROBE)


def test_a_person_who_runs_the_instance_hears_their_own_chats(answered):
    assert answered["made"] == [200, 200]
    assert answered["the member's words"] == ["admin", "member", "older"]
    assert answered["the admin's words"] == ["admin", "older"]
    assert answered["nobody named"] == ["admin", "older"]
    assert answered["listed"] == {"theirs": False, "all": True, "older": True}


def test_a_webhook_the_agent_added_stays_on_the_public_internet(answered):
    assert answered["agent_add"] == 0
    assert answered["while public"] == ["admin", "agent", "older"]
    assert answered["after it moved"] == ["admin", "older"]


def test_a_webhook_an_admin_typed_may_be_on_the_lan(answered):
    assert answered["typed"] == 200
    assert "typed" in answered["to the lan"] and "agent" not in answered["to the lan"]


def test_a_delivery_looks_its_address_up_off_the_event_loop(answered):
    assert answered["looked_up_on_the_loop"] is False


def test_an_older_database_gets_the_two_columns_and_keeps_its_webhooks(tmp_path):
    from sqlalchemy import create_engine, inspect, text
    from core.database import _migrate_add_webhook_scope_columns
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    with engine.begin() as conn:
        conn.execute(text("CREATE TABLE webhooks (id VARCHAR PRIMARY KEY, name VARCHAR, url VARCHAR)"))
        conn.execute(text("INSERT INTO webhooks VALUES ('h', 'n', 'https://example.com')"))
    for _ in range(2):
        _migrate_add_webhook_scope_columns(engine)
    assert {"only_for_id", "public_only"} <= {c["name"] for c in inspect(engine).get_columns("webhooks")}
    with engine.begin() as conn:
        assert conn.execute(text("SELECT id, only_for_id, public_only FROM webhooks")).all() == [("h", None, None)]
