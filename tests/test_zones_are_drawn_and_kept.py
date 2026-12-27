# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2797`-`B2799`, `B2786`: zones drawn on the Network page, what may talk to what, and
Apollo held to it.

The owner, 2026-12-25: *"need to be able to build the network stuff around adding
additional labeled networks... so we have isolated zones like DMZ"*. His DMZ is an
example: the zones here are called whatever the test calls them.

**Measured before this file:** a network could be named and trusted or not; two
of them could not be kept from each other, and a plan that opened one to the
other looked like any other plan.

Driven: the real routes, settings, map, tool and card; the tries in `check` are
the network agent's own verb, run for real against loopback addresses.
"""
from __future__ import annotations

import json
import socket

import pytest

from netagent import diag
from src import hosts as H
from src import infra as I
from src import infra_plan as P
from src import networks as N
from src import oob
from src import zones as Z
from src.agent_tools import infra_tools as T
from test_a_person_maps_their_infrastructure import _run, web, world  # noqa: F401  (fixtures)
from test_apollo_carries_out_a_plan_on_the_infrastructure import timer  # noqa: F401  (fixture)

HOME, SHOW, LAB = "Home", "Front of house", "Bench"


@pytest.fixture()
def drawn(world, monkeypatch):  # noqa: F811
    """Three zones and what is in them, drawn by an admin, and settings kept in
    memory."""
    import src.settings as S
    settings = {"networks": [], "networks_per_person": True, "agent_lan_reach": True}
    monkeypatch.setattr(S, "get_setting", lambda k, d=None: settings.get(k, d))
    monkeypatch.setattr(S, "load_settings", lambda: json.loads(json.dumps(settings)))
    monkeypatch.setattr(S, "save_settings", lambda s: (settings.clear(), settings.update(s)))
    Z.add("ada", {"name": HOME, "range": "10.1.0.0/24", "kept": "open"}, admin=True)
    Z.add("ada", {"name": SHOW, "range": "10.2.0.x"}, admin=True)
    Z.add("ada", {"name": LAB, "range": ["10.3.0.0/24", "fd00:3::/64"]}, admin=True)
    db = world()
    I.add(db, "ada", {"name": "Desk", "address": "10.1.0.5"})
    I.add(db, "ada", {"name": "Shop", "address": "10.2.0.5", "port": 443})
    I.add(db, "ada", {"name": "Edge", "address": "10.1.0.1", "kind": "firewall"})
    # Apollo is let into all of them; what a command does there is not this file's.
    monkeypatch.setattr(I, "hosts_for", lambda owner, **kw: [
        {"name": n.lower(), "address": a, "backend": "ssh", "options": {}} for n, a in
        (("Desk", "10.1.0.5"), ("Shop", "10.2.0.5"), ("Edge", "10.1.0.1"))])
    monkeypatch.setattr(H, "may_change", lambda h, owner, **kw: True)
    monkeypatch.setattr("src.agent_tools.hosts_tools._admin", lambda owner: True)
    monkeypatch.setattr("src.tool_execution.get_tool_person", lambda: "ada")
    yield db, settings
    db.close()


def _nets():
    return {n.name: n for n in N.declared_networks(owner="ada")}


def _may(a, b):
    nets = _nets()
    return Z.may(nets.get(a), nets.get(b))


def _card(*steps):
    return T.card_summary(json.dumps({"action": "change", "title": "x", "steps": [
        {"on": on, "do": do, "undo": "logger undone"} for on, do in steps]}), "ada")


# ── drawing ──────────────────────────────────────────────────────────────────

def test_nothing_crosses_an_edge_but_where_a_line_is_drawn(drawn):
    assert not _may(HOME, SHOW) and not _may(SHOW, HOME) and not _may(SHOW, LAB)
    assert not _may("the internet", SHOW) and _may(HOME, None) and _may(SHOW, SHOW)
    said = Z.line("ada", HOME.lower(), SHOW, True, admin=True)
    assert said == f"“{HOME}” may start connections to “{SHOW}” now."
    assert _may(HOME, SHOW) and not _may(SHOW, HOME)                 # one way
    Z.line("ada", "internet", SHOW, True, admin=True)
    assert _may(None, SHOW) and not _may(SHOW, None)
    Z.line("ada", HOME, SHOW, False, admin=True)
    assert not _may(HOME, SHOW)


def test_an_ordinary_network_stays_as_open_as_it_was(drawn):
    Z.add("ada", {"name": "Attic", "range": "10.9.0.0/24", "kept": "open"}, admin=True)
    assert _may(HOME, "Attic") and _may("Attic", HOME)
    with pytest.raises(Z.ZoneRefused, match="Neither of them is kept apart"):
        Z.line("ada", HOME, "Attic", True, admin=True)
    assert N.untrusted_network_of("10.9.0.4") is None


def test_a_new_name_keeps_its_lines_and_a_gone_one_takes_them(drawn):
    db, settings = drawn
    Z.line("ada", HOME, SHOW, True, admin=True)
    Z.update("ada", HOME, {"name": "House"}, admin=True)
    assert _may("House", SHOW)
    Z.remove("ada", "House", admin=True)
    Z.add("ada", {"name": "House", "range": "10.8.0.0/24"}, admin=True)
    assert not _may("House", SHOW)                                   # a new one of that name is not let in
    # The same in Settings, where the list is saved whole.
    Z.line("ada", "House", SHOW, True, admin=True)
    nets = settings["networks"]
    nets[-1].update(name="Cellar", was="House")
    settings["networks"] = Z.tidy(nets)
    assert _may("Cellar", SHOW) and "was" not in json.dumps(settings["networks"])
    assert Z.tidy([{"name": "a", "to": ["gone", "internet"]}]) == [{"name": "a", "to": ["internet"]}]


def test_things_go_in_by_dropping_them(drawn):
    db, _ = drawn

    def entry(name):
        return next(e for e in I.entries(db, "ada", admin=True) if e["name"] == name)
    assert entry("Shop")["network"]["name"] == SHOW                  # its address says so
    assert f"still in “{SHOW}”" in Z.put("ada", entry("Shop"), LAB, admin=True)
    assert entry("Shop")["network"]["name"] == SHOW and entry("Shop")["drawn"] == LAB      # drawn is not there yet
    Z.put("ada", entry("Shop"), SHOW, admin=True)
    assert entry("Shop")["drawn"] is None
    with pytest.raises(Z.ZoneRefused, match="the network it should move to"):
        Z.put("ada", entry("Shop"), None, admin=True)
    I.add(db, "ada", {"name": "Relay"})                              # no address yet
    assert "no address yet" in Z.put("ada", entry("Relay"), LAB, admin=True)
    assert entry("Relay")["network"]["name"] == LAB
    I.update(db, "ada", "Relay", {"address": "10.1.0.77"})           # its address is where it is
    assert entry("Relay")["network"]["name"] == HOME and entry("Relay")["drawn"] == LAB
    I.update(db, "ada", "Relay", {"address": "10.3.0.77"})           # and now it has arrived
    assert entry("Relay")["network"]["name"] == LAB and entry("Relay")["drawn"] is None
    assert not _nets()[LAB].things
    Z.add("ada", {"name": "Rented"}, admin=True)                     # a zone made of addresses
    I.add(db, "ada", {"name": "Far", "address": "203.0.113.9"})
    Z.put("ada", entry("Far"), "Rented", admin=True)
    assert N.network_for("203.0.113.9") == "Rented"
    Z.put("ada", entry("Far"), None, admin=True)
    assert entry("Far")["network"] is None


@pytest.mark.parametrize("data,words", [
    ({"name": ""}, "a name"), ({"name": "x" * 41}, "a name"), ({"name": SHOW.upper()}, "repeats"),
    ({"name": "internet"}, "Name this network something else"), ({"name": "x", "range": "10.1.0.300"}, "not a range"),
    ({"name": "x", "range": "0.0.0.0/0"}, "too wide"), ({"name": "x", "range": "127.0.0.0/8"}, "too wide"),
    ({"name": "x", "kept": "out-of-band"}, "needs its address range"), ({"name": "x", "kept": "secret"}, "is kept")])
def test_what_is_no_zone_is_said(drawn, data, words):
    before = json.dumps(drawn[1])
    with pytest.raises(Z.ZoneRefused, match=words):
        Z.add("ada", data, admin=True)
    assert json.dumps(drawn[1]) == before


def test_an_out_of_band_network_takes_no_line(drawn):
    Z.update("ada", LAB, {"kept": "out-of-band"}, admin=True)
    for a, b in ((HOME, LAB), (LAB, "internet")):
        with pytest.raises(Z.ZoneRefused, match="Nothing is let in or out"):
            Z.line("ada", a, b, True, admin=True)
    assert not _may(HOME, LAB) and oob.marked()[0].name == LAB
    Z.update("ada", LAB, {"kept": "apart"}, admin=True)
    assert not oob.marked() and not _may(HOME, LAB)


# ── whose ────────────────────────────────────────────────────────────────────

def test_a_person_draws_their_own_and_never_opens_an_admins(drawn):
    from src import person_networks as PN
    db, settings = drawn
    PN.forget()
    assert Z.drawer("bo", admin=False) == "mine"
    Z.add("bo", {"name": "Desk drawer", "range": "10.50.0.0/24"}, admin=False)
    assert "Desk drawer" not in json.dumps(settings)
    with pytest.raises(Z.ZoneRefused) as no:
        Z.line("bo", "Desk drawer", SHOW, True, admin=False)
    assert no.value.status == 403
    with pytest.raises(Z.ZoneRefused):
        Z.update("bo", SHOW, {"apollo": True}, admin=False)
    Z.line("bo", HOME, "Desk drawer", True, admin=False)             # an open network, into their own
    # Written past the door, a person's own line still opens nothing of an admin's.
    row = db.query(__import__("core.database", fromlist=["x"]).PersonNetworks).one()
    own = json.loads(row.networks)
    own[0]["to"] = [SHOW]
    row.networks = json.dumps(own)
    db.commit()
    PN.forget()
    nets = {n.name: n for n in N.declared_networks(owner="bo")}
    assert not Z.may(nets["Desk drawer"], nets[SHOW]) and Z.may(nets[HOME], nets["Desk drawer"])
    settings["networks_per_person"] = False
    PN.forget()
    assert Z.drawer("bo", admin=False) == ""
    with pytest.raises(Z.ZoneRefused, match="An admin draws"):
        Z.add("bo", {"name": "z"}, admin=False)


def test_no_agent_and_no_token_opens_one(drawn):
    _, settings = drawn
    now = settings["networks"]

    def with_(name, **kw):
        return [{**n, **kw} if n["name"] == name else n for n in now]
    for wanted in (with_(SHOW, apollo=True), with_(SHOW, apart=False), with_(SHOW, to=[HOME]), with_(SHOW, enabled=False),
                   with_(HOME, to=[SHOW]), with_(SHOW, cidrs=["10.200.0.0/24"]), [n for n in now if n["name"] != SHOW]):
        assert "Only a person" in (oob.person_only("networks", wanted) or ""), wanted
        assert "Only a person" in (oob.person_only("networks", json.dumps(wanted)) or "")
    assert oob.person_only("networks", now + [{"name": "New", "cidrs": ["10.4.0.0/24"]}]) is None


# ── what Pantheon itself does there ──────────────────────────────────────────

def test_a_zone_apollo_is_not_let_into_is_closed_to_it(drawn):
    assert "10.2.0.0/24" in N.closed_ranges() and "10.1.0.0/24" not in N.closed_ranges()
    assert "Apollo may go there" in N.untrusted_refusal("10.2.0.5")
    assert "a zone kept apart" in oob.call_refusal("bash", "curl http://10.2.0.5/")
    assert "a zone kept apart" in oob.call_refusal("bash", "curl http://167903237/")         # 10.2.0.5, as one number
    assert oob.call_refusal("bash", "curl http://10.1.0.5/") is None
    Z.update("ada", SHOW, {"apollo": True}, admin=True)
    assert "10.2.0.0/24" not in N.closed_ranges() and N.untrusted_refusal("10.2.0.5") is None
    assert oob.call_refusal("bash", "curl http://10.2.0.5/") is None
    assert not _may(HOME, SHOW)                                      # which lets nothing else in


# ── a plan ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("on,do", [
    ("Shop", "curl http://10.1.0.5/"), ("Shop", "ssh ops@10.1.0.5 true"), ("Desk", "rsync -a /srv/ 10.2.0.5:/srv/"),
    ("Shop", "true; nc 10.1.0.5 22"), ("Shop", "echo x > /dev/tcp/10.1.0.5/22"), ("Shop", "ping -c1 fd00:3::9"),
    ("Edge", "iptables -A FORWARD -s 10.2.0.0/24 -d 10.1.0.0/24 -j ACCEPT"),
    ("Edge", "iptables -A FORWARD -d 10.1.0.5 -s 10.2.0.5 -p tcp --dport 22 -j ACCEPT"),
    ("Edge", "nft add rule inet filter forward ip saddr 10.2.0.0/24 ip daddr 10.1.0.0/24 accept"),
    ("Edge", "ufw route allow from 10.2.0.5 to 10.1.0.5"),
    ("Edge", "echo ok; iptables -I FORWARD -s 10.2.0.5 -d 10.3.0.5 -j ACCEPT"),
    ("Edge", "iptables -D FORWARD -s 10.2.0.0/24 -d 10.1.0.0/24 -j DROP")])
def test_a_step_across_an_edge_is_no_plan(drawn, on, do):
    card = _card((on, do))
    assert "no line" in card["problem"] and "draw" in card["problem"], card
    got = _run(T.run_infra(json.dumps({"action": "change", "title": "x", "steps": [{"on": on, "do": do, "undo": "logger undone"}]}),
                           owner="ada", session_id="c", agent_id=None, shown=card))
    assert got["exit_code"] == 1 and "no line" in str(got)
    # Nor by the doors that show no plan: a fix, a playbook, Autopilot.
    where = {"Shop": "10.2.0.5", "Desk": "10.1.0.5", "Edge": "10.1.0.1"}[on]
    got = _run(H.change({"name": on, "address": where, "backend": "ssh"}, do))
    assert got.get("refused") and "no line" in got["error"]


def test_a_path_the_drawing_has_shows_on_the_card(drawn):
    Z.line("ada", HOME, SHOW, True, admin=True)
    rule = "iptables -A FORWARD -s 10.1.0.0/24 -d 10.2.0.5 -p tcp --dport 443 -j ACCEPT"
    card = _card(("Edge", rule), ("Desk", "curl https://10.2.0.5/"))
    assert not card.get("problem") and card["steps"][0]["paths"] == [f"Opens “{HOME}” to “{SHOW}”, as you drew it."]
    assert card["steps"][1]["paths"] == []
    back = "iptables -A FORWARD -s 10.2.0.5 -d 10.1.0.0/24 -j ACCEPT"
    assert "no line" in _card(("Edge", back))["problem"]            # not the other way


@pytest.mark.parametrize("do,words", [
    ("iptables -A FORWARD -d 10.2.0.5 -p tcp --dport 443 -j ACCEPT", f"Opens anything to “{SHOW}”"),
    ("iptables -A FORWARD -s 10.2.0.5 -j ACCEPT", f"Opens “{SHOW}” to anything"),
    ("iptables -P FORWARD ACCEPT", "can't tell what it opens"), ("systemctl stop firewalld", "can't tell what it opens"),
    ("nft flush ruleset", "can't tell what it opens"),
    ("firewall-cmd --zone=Bench --add-service=http", f"what goes in or out of “{LAB}”"),
    ("iptables -A FORWARD -s 10.0.0.0/8 -d 10.2.0.0/24 -j ACCEPT", f"Opens anything to “{SHOW}”")])
def test_what_cannot_be_read_to_the_end_says_so(drawn, do, words):
    card = _card(("Edge", do))
    assert not card.get("problem") and any(words in s for s in card["steps"][0]["paths"]), card


@pytest.mark.parametrize("do", [
    "iptables -A FORWARD -s 10.2.0.0/24 -d 10.1.0.0/24 -j DROP", "ufw route deny from 10.2.0.5 to 10.1.0.5",
    "grep 10.2.0.5 /etc/hosts", "systemctl restart nginx",
    "nft add rule inet f forward ip saddr 10.2.0.0/24 ip daddr 10.1.0.0/24 drop"])
def test_what_closes_or_only_reads_says_nothing(drawn, do):
    card = _card(("Edge", do))
    assert not card.get("problem") and not any("Opens" in s or "Changes a" in s for s in card["steps"][0]["paths"]), card


def test_a_request_and_a_consoles_lines_are_read_too():
    nets = [N.Network("in", cidrs=["10.1.0.0/24"]), N.Network("out", cidrs=["10.2.0.0/24"], apart=True)]
    body = 'POST /api/firewall/rules {"action": "pass", "source": "10.2.0.0/24", "destination": "10.1.0.5"}'
    assert "“out” to “in”" in Z.filter_change(body, nets)["refused"]
    assert Z.filter_change(body.replace("pass", "block"), nets)["refused"] is None
    acl = "ip access-list extended x\npermit ip 10.2.0.0 0.0.0.255 10.1.0.0 0.0.0.255"
    assert "“out” to “in”" in Z.filter_change(acl, nets)["refused"]
    assert "“in” to “out”" in Z.filter_change("permit tcp 10.1.0.0 255.255.255.0 10.2.0.0 255.255.255.0", nets)["refused"]
    assert Z.filter_change("deny ip 10.2.0.0 0.0.0.255 any", nets)["says"] == ["Closes “out” to anything."]
    assert Z.filter_change(acl, [N.Network("in", cidrs=["10.1.0.0/24"])])["says"] == []       # nothing kept apart


def test_with_nothing_kept_apart_nothing_is_different(drawn):
    for name in (SHOW, LAB):
        Z.update("ada", name, {"kept": "open"}, admin=True)
    card = _card(("Shop", "curl http://10.1.0.5/"), ("Edge", "iptables -P FORWARD ACCEPT"))
    assert not card.get("problem") and not any(s["paths"] for s in card["steps"])


def test_the_drawing_is_asked_again_when_it_runs(drawn):
    Z.line("ada", HOME, SHOW, True, admin=True)
    body = {"action": "change", "title": "x", "steps": [{"on": "Desk", "do": "curl https://10.2.0.5/", "undo": "true"}]}
    card = T.card_summary(json.dumps(body), "ada")
    assert not card.get("problem")
    Z.line("ada", HOME, SHOW, False, admin=True)
    got = _run(T.run_infra(json.dumps(body), owner="ada", session_id="c", agent_id=None, shown=card))
    assert got["exit_code"] == 1 and "no line" in str(got)


@pytest.mark.parametrize("on,do", [
    ("Edge", "iptables -A FORWARD -d 10.2.0.5 -j ACCEPT"), ("Edge", "iptables -A FORWARD -s 10.2.0.0/24 -j DROP"),
    ("Edge", "nft flush ruleset"), ("Edge", "systemctl restart anything"), ("Edge", "/root/setup.sh"),
    ("Desk", "ip route add 10.2.0.0/24 via 10.1.0.1"), ("Desk", "iptables -P FORWARD ACCEPT"),
    ("Desk", "docker network connect front web"), ("Desk", "sed -i s/a/10.2.0.9/ /etc/dnsmasq.conf"),
    ("Desk", "qm set 100 --net0 virtio,bridge=vmbr0,tag=20"), ("Desk", "vconfig add eth0 20; echo vlan"),
    ("Desk", "echo x; sh -c 'nft add rule ip f c accept'")])
def test_no_edge_changes_outside_a_plan_the_person_said_yes_to(drawn, on, do):
    """`hosts.change` is the one door of a fix, a playbook, Autopilot and an
    any-root host."""
    where = {"Desk": "10.1.0.5", "Edge": "10.1.0.1"}[on]
    got = _run(H.change({"name": on, "address": where, "backend": "ssh", "options": {"any_root": True}}, do, root=True))
    assert got.get("refused") and "a plan the person says yes to" in got["error"], got
    assert _run(H.change({"name": on, "address": where, "backend": "ssh"}, "@guarded " + json.dumps({"do": do, "undo": "true"})))["refused"]


def test_the_gear_edges_are_on_is_reached_through_the_plan_alone(drawn, monkeypatch):
    for tool in ("bash", "shell_with_login", "agent_browser", "mcp__x__y", "web_fetch"):
        assert "gear the edges" in oob.call_refusal(tool, "https://10.1.0.1/api/rules"), tool
    assert oob.call_refusal("bash", "ssh ops@10.1.0.1 'x'") and oob.call_refusal("bash", "echo 10.1.0.11") is None
    assert oob.call_refusal("infra", "10.1.0.1") is None
    # A connected service, whose address no call names.
    from src import integrations
    fw = {"id": "f", "name": "fw", "base_url": "https://10.1.0.1", "enabled": True, "owner": "ada", "shared": False}
    monkeypatch.setattr(integrations, "_find_integration", lambda *a, **k: dict(fw))
    monkeypatch.setattr(integrations, "calls_from_server", lambda i: True)
    got = _run(integrations.execute_api_call("f", "POST", "/api/rules", owner="ada"))
    assert "gear the edges" in str(got), got
    assert Z.integration_refusal("GET", "https://10.1.0.1/x") is None


def test_a_rule_that_cannot_be_read_waits_for_a_card(drawn):
    edge = {"name": "edge", "address": "10.1.0.1", "backend": "ssh"}
    guarded = "@guarded " + json.dumps({"id": "0" * 32, "do": "nc 10.2.0.5 1", "undo": "true", "seconds": 60})
    assert "no line" in Z.host_refusal(edge, guarded)


def test_apollo_is_told_the_edge(drawn):
    Z.line("ada", HOME, SHOW, True, admin=True)
    db, _ = drawn
    whole = I.entries(db, "ada", admin=True, for_agent=True)
    said = T.about(next(e for e in whole if e["name"] == "Shop"), whole)
    assert f"“{SHOW}”, a zone kept apart" in said and "may start only to nothing" in said and f"only from “{HOME}”" in said
    assert "zone" not in T.about(next(e for e in whole if e["name"] == "Desk"), whole)


# ── the real network ─────────────────────────────────────────────────────────

def test_the_try_is_one_connection_and_a_persons(drawn):
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        assert diag.run("open", f"127.0.0.1:{port}")["output"].strip() == "open"
        conn, _ = s.accept()
        assert conn.recv(10) == b""                                  # nothing was sent
        conn.close()
    assert diag.run("open", f"127.0.0.1:{port}")["output"].strip() == "refused"
    for bad in ("", "10.0.0.1", "10.0.0.1:", "a.example:80", "10.0.0.1:80 -x", "10.0.0.1:80;id"):
        assert diag.run("open", bad)["allowed"] is False
    got = _run(H.diagnose({"name": "x", "backend": "ssh"}, "open", "10.0.0.1:80"))
    assert "asked by a person" in got["error"]
    from src.agent_tools.hosts_tools import verbs_text
    assert not [ln for ln in verbs_text("x", diag.verbs()).splitlines() if ln.lstrip("- ").startswith("open")]


def test_checking_the_drawing_says_what_got_through(drawn, monkeypatch):
    db, _ = drawn
    answers = {"10.1.0.5:443": "open", "10.2.0.5:443": "silent", "10.1.0.1:22": "refused", "10.1.0.5:22": "refused"}
    asked = []

    async def diagnose(host, verb, arg="", *, person=False):
        asked.append((host["name"], verb, arg, person))
        return {"output": answers[arg] + "\n", "exit_code": 0}
    monkeypatch.setattr(H, "diagnose", diagnose)
    monkeypatch.setattr(H, "pick", lambda name, owner, **kw: {"name": name})
    got = _run(Z.check("ada", admin=True))
    assert all(v == "open" and p for _, v, _, p in asked)
    ways = {(r["a"], r["b"], r["from"], r["to"]): r["state"] for r in got["tried"]}
    assert ways[(SHOW, HOME, "Shop", "Desk")] == "through" and ways[(HOME, SHOW, "Desk", "Shop")] == "unknown"
    assert any(LAB in s for s in got["not_tried"]) and "your own firewall" in got["words"]
    assert not any(r["a"] == r["b"] for r in got["tried"])


def test_the_page_draws_them(web, world, monkeypatch):  # noqa: F811
    import src.settings as S
    settings = {"networks": [], "networks_per_person": True}
    monkeypatch.setattr(S, "get_setting", lambda k, d=None: settings.get(k, d))
    monkeypatch.setattr(S, "load_settings", lambda: json.loads(json.dumps(settings)))
    monkeypatch.setattr(S, "save_settings", lambda s: (settings.clear(), settings.update(s)))
    base = "/api/infrastructure/zones"
    web.headers.update({"x-user": "ada"})
    got = web.post(base, json={"name": "Guests", "range": "10.7.0.0/24", "at": [40.4, 60]}).json()
    assert got["zone"] == "Guests" and got["zones"] in ("install", "mine")
    zone = got["networks"][0]
    assert zone["apart"] and zone["at"] == [40, 60] and zone["yours"] and zone["to"] == [] and not zone["apollo"]
    entry = web.post("/api/infrastructure", json={"name": "Kiosk"}).json()["entry"]
    got = web.put(f"{base}/thing", json={"id": entry, "zone": "Guests"}).json()
    assert got["entries"][0]["network"]["name"] == "Guests"
    got = web.put(f"{base}/line", json={"from": "Guests", "to": "internet"}).json()
    assert got["networks"][0]["to"] == ["internet"]
    assert web.put(base, json={"zone": "Guests", "name": "Visitors"}).json()["networks"][0]["name"] == "Visitors"
    assert web.put(base, json={"zone": "nope"}).status_code == 404
    assert web.post(f"{base}/check").json()["tried"] == []
    for method, path in (("POST", base), ("PUT", base), ("PUT", f"{base}/line"), ("POST", f"{base}/check"), ("PUT", f"{base}/thing")):
        assert web.request(method, path, json={"zone": "Visitors"}, headers={"x-token": "1"}).status_code == 403
    got = web.post(f"{base}/remove", json={"zone": "Visitors"}).json()
    assert got["networks"] == [] and len(got["entries"]) == 1


# ── the drawing is what the person wants ─────────────────────────────────────

def _diff(db):
    return Z.difference(db, "ada", I.entries(db, "ada", admin=True), admin=True)


def _stand(db):
    d = _diff(db)
    return {k: v["state"] for k, v in Z.standing(db, "ada", d, admin=True).items()}


def test_what_is_drawn_and_not_so_shows_until_it_is(drawn):
    db, _ = drawn
    texts = [d["text"] for d in _diff(db)]
    assert any(f"“{SHOW}” is new. It may be reached from nothing" in t for t in texts) and not any(HOME in t for t in texts)
    assert _stand(db) == {SHOW: "not_yet", LAB: "not_yet"}
    Z.accept(db, "ada", None, admin=True)                            # "it is like this already"
    assert _diff(db) == [] and _stand(db) == {SHOW: "unchecked", LAB: "unchecked"}      # which proves nothing
    # A change is a difference, and taking it back leaves none.
    Z.line("ada", HOME, SHOW, True, admin=True)
    assert [d["kind"] for d in _diff(db)] == ["lines"] and _stand(db)[LAB] == "unchecked"
    Z.line("ada", HOME, SHOW, False, admin=True)
    assert _diff(db) == []
    # A thing drawn where it is not.
    desk = next(e for e in I.entries(db, "ada", admin=True) if e["name"] == "Desk")
    Z.put("ada", desk, SHOW, admin=True)
    assert [d["text"] for d in _diff(db)] == [f"“Desk” is drawn in “{SHOW}” and is still in “{HOME}”, at 10.1.0.5."]
    Z.accept(db, "ada", None, admin=True)
    assert [d["kind"] for d in _diff(db)] == ["move"]                # nobody's word moves a machine
    Z.put("ada", desk, HOME, admin=True)
    Z.remove("ada", LAB, admin=True)
    assert [(d["zone"], d["kind"]) for d in _diff(db)] == [(LAB, "gone")]       # what was made for it is still there
    Z.accept(db, "ada", [LAB], admin=True)
    assert _diff(db) == []


def test_drift_shows(drawn):
    db, _ = drawn
    Z.accept(db, "ada", None, admin=True)
    row = {"a": SHOW, "b": HOME, "from": "Shop", "to": "Desk", "port": 22, "state": "through", "says": ""}
    Z._keep_state(db, "", found={"tried": [row], "at": "2026-12-25T00:00:00Z"})
    assert _stand(db)[SHOW] == "leaks" and "got through to “Desk”" in _diff(db)[0]["text"]
    Z.line("ada", SHOW, HOME, True, admin=True)                      # drawn now, so it is no leak
    assert [d["kind"] for d in _diff(db)] == ["lines"]
    Z.line("ada", SHOW, HOME, False, admin=True)
    Z._keep_state(db, "", found={"tried": [{**row, "state": "held"}], "at": "2026-12-25T00:00:00Z"})
    assert _stand(db)[SHOW] == "holds" and _diff(db) == []


MOVE = {"action": "change", "title": "Put the desk in the front", "drawing": [SHOW], "by_hand": ["Set port 7 of the switch to VLAN 20"],
        "steps": [{"on": "Edge", "do": "iptables -A FORWARD -s 10.2.0.0/24 -d 10.1.0.0/24 -j DROP", "undo": "logger undone"},
                  {"on": "Desk", "do": "ip addr add 10.2.0.77/24 dev eth0", "undo": "ip addr add 10.1.0.5/24 dev eth0",
                   "moves": {"address": "10.2.0.77"}}], "check": ["Desk"]}


def test_a_plan_for_the_drawing_moves_checks_and_goes_back(drawn, monkeypatch):
    """The whole way, with a stand-in for what the machines do."""
    db, _ = drawn
    ran, answers = [], {"open": "silent"}

    async def change(host, command, *, root=False, planned=False, job=None):
        ran.append((host["address"], command))
        return {"output": "", "exit_code": 0}

    async def guarded(host, command, undo, *, root=False, planned=False, then="", seconds=None):
        ran.append((host["address"], command, then))
        return {"output": "", "exit_code": 0, "kept": True}

    async def diagnose(host, verb, arg="", *, person=False):
        return {"output": answers[verb], "exit_code": 0}

    async def ok(*a, **k):
        return None
    at = {"desk": "10.1.0.5", "shop": "10.2.0.5", "edge": "10.1.0.1"}
    monkeypatch.setattr(H, "pick", lambda name, owner, **kw: {"id": name, "name": name, "address": at[name], "backend": "netagent"})
    monkeypatch.setattr(H, "set_address", lambda i, a: at.update({i: a}))
    monkeypatch.setattr(I, "hosts_for", lambda owner, **kw: [{"name": n, "address": a, "backend": "ssh", "options": {}} for n, a in at.items()])
    for name, fn in (("change", change), ("change_guarded", guarded), ("diagnose", diagnose), ("guard_problem", ok)):
        monkeypatch.setattr(H, name, fn)
    monkeypatch.setattr("src.agent_tools.hosts_tools._audit", lambda *a, **k: None)
    seen = []

    async def up(place, entry):
        seen.append(entry["at"])
        return {"state": "up", "said": "ok"}

    class Here:
        def __init__(self, *a):
            pass
        open = ok
    monkeypatch.setattr("src.infra_check.From", Here)
    monkeypatch.setattr("src.infra_check._one", up)
    desk = next(e for e in I.entries(db, "ada", admin=True) if e["name"] == "Desk")
    Z.accept(db, "ada", None, admin=True)
    Z.put("ada", desk, SHOW, admin=True)
    Z.line("ada", "internet", SHOW, True, admin=True)

    card = T.card_summary(json.dumps(MOVE), "ada")
    assert not card.get("problem"), card
    assert card["drawing"]["zones"] == [SHOW] and len(card["drawing"]["says"]) == 2 and "Set port 7" in card["drawing"]["by_hand"][0]
    assert "“Desk” is at 10.2.0.77 after this, and was at 10.1.0.5." in card["steps"][1]["paths"]

    def go(shown):
        db.expire_all()
        return _run(T.run_infra(json.dumps(MOVE), owner="ada", session_id="c", agent_id=None, shown=shown))
    Z.line("ada", HOME, SHOW, True, admin=True)                      # drawn on after the card was shown
    assert "another one than when you saw" in str(go(card)) and ran == []
    Z.line("ada", HOME, SHOW, False, admin=True)
    got = go(card)
    assert got["exit_code"] == 0, got
    assert ran == [("10.1.0.1", "sudo -n " + MOVE["steps"][0]["do"], ""), ("10.1.0.5", "sudo -n " + MOVE["steps"][1]["do"], "10.2.0.77")]
    assert seen == ["10.2.0.77"] and at["desk"] == "10.2.0.77"
    db.expire_all()
    now = next(e for e in I.entries(db, "ada", admin=True) if e["name"] == "Desk")
    assert now["at"] == "10.2.0.77" and now["network"]["name"] == SHOW and now["drawn"] is None
    assert "Still the person's to do: Set port 7" in got["output"]
    assert _stand(db)[SHOW] == "not_yet" and Z.standing(db, "ada", _diff(db), admin=True)[SHOW]["by_hand"]      # until they did it
    ran.clear()
    _run(P.put_back("ada", got["infra_plan"]))
    assert ran == [("10.2.0.77", "sudo -n " + MOVE["steps"][1]["undo"], "10.1.0.5"), ("10.1.0.1", "logger undone")] and at["desk"] == "10.1.0.5"
    db.expire_all()
    assert next(e for e in I.entries(db, "ada", admin=True) if e["name"] == "Desk")["at"] == "10.1.0.5"


@pytest.mark.parametrize("bad,words", [
    ({"drawing": ["nothing like it"]}, "nothing to bring"),
    ({"steps": [{**MOVE["steps"][1], "undo": None}]}, "undo"),
    ({"steps": [{**MOVE["steps"][1], "moves": {"address": "10.2.0.5"}}]}, "which “Shop” has"),
    ({"steps": [{**MOVE["steps"][1], "moves": {"on": "Nobody", "address": "10.2.0.9"}}]}, "not a thing on the map"),
    ({"steps": [{**MOVE["steps"][1], "moves": "not an address!"}]}, "“moves” is")])
def test_a_plan_for_the_drawing_that_does_not_fit_is_none(drawn, bad, words):
    body = json.dumps({**MOVE, **bad})
    args, problem = T.parse_args(body)
    said = problem or T.card_summary(body, "ada")["problem"]
    assert words in said, said


def test_a_rule_that_only_closes_the_out_of_band_network_may_name_it(drawn):
    Z.update("ada", LAB, {"kept": "out-of-band"}, admin=True)
    edge = {"name": "Edge", "address": "10.1.0.1", "backend": "ssh"}
    close = "iptables -A FORWARD -d 10.3.0.0/24 -j DROP"
    assert oob.host_refusal(edge, close, planned=True) is None and oob.host_refusal(edge, close)
    for bad in ("iptables -A FORWARD -d 10.3.0.0/24 -j ACCEPT", "iptables -D FORWARD -d 10.3.0.0/24 -j DROP",
                f"{close}; nc 10.3.0.9 22", "ping 10.3.0.9"):
        assert oob.host_refusal(edge, bad, planned=True), bad
        assert _card(("Edge", bad)).get("problem"), bad
    assert not _card(("Edge", close)).get("problem")


def test_apollo_is_told_what_is_drawn_and_how_to_plan_it(drawn):
    db, _ = drawn
    said = _run(T.run_infra(json.dumps({"action": "zones"}), owner="ada", session_id="c", agent_id=None))["output"]
    assert "Drawn, and not so yet:" in said and "“Edge”, a firewall" in said and "“moves”" in said and "“by_hand”" in said
    Z.accept(db, "ada", None, admin=True)
    said = _run(T.run_infra(json.dumps({"action": "zones"}), owner="ada", session_id="c", agent_id=None))["output"]
    assert "the network is what is drawn" in said and "“moves”" not in said


@pytest.mark.parametrize("lands,kept", [("10.2.0.77", True), ("10.2.0.99", False)])
def test_a_machine_that_moves_is_kept_where_it_lands_or_puts_itself_back(timer, monkeypatch, tmp_path, lands, kept):  # noqa: F811
    """The machine's own timer, for real; the network is a file that says which
    address answers. The connection the move was sent over hangs, as one does when
    its address goes away."""
    import asyncio
    C, _, _ = timer
    net = tmp_path / "address"
    net.write_text("10.1.0.5")

    async def change(host, line, *, root=False, planned=False, job=None):
        if net.read_text().strip() != host["address"]:
            await asyncio.sleep(0.05)
            return {"error": "no route", "exit_code": 1}
        got = await asyncio.to_thread(C.run, line)
        if line.startswith("@guarded"):
            await asyncio.sleep(3600)
        return got
    monkeypatch.setattr(H, "change", change)
    for name, value in (("MOVE_SECONDS", 0.5), ("GUARD_RETRY_SECONDS", 0.2), ("GUARD_RETRY_MOST", 0.4), ("GUARD_GRACE_SECONDS", 6)):
        monkeypatch.setattr(H, name, value)
    host = {"name": "x", "address": "10.1.0.5"}
    got = _run(H.change_guarded(host, f"echo {'10.2.0.77' if kept else '10.2.0.13'} > {net}", f"echo 10.1.0.5 > {net}",
                                seconds=3, planned=True, then=lands))
    if kept:
        assert got["kept"] is True and got["exit_code"] == 0 and "error" not in got and net.read_text().strip() == "10.2.0.77"
    else:
        assert got["put_back"] is True and got["exit_code"] == 1 and net.read_text().strip() == "10.1.0.5"


def test_the_way_in_moves_with_the_machine():
    assert H.moved_to({"address": "http://10.1.0.5:7010"}, "10.2.0.9")["address"] == "http://10.2.0.9:7010"
    assert H.moved_to({"address": "10.1.0.5"}, "fd00::9")["address"] == "fd00::9"
    assert H.moved_to({"address": "https://[fd00::1]:7010"}, "fd00::9")["address"] == "https://[fd00::9]:7010"


def test_a_zone_that_stops_holding_is_told_once(drawn, monkeypatch):
    db, _ = drawn
    from src import notifications
    told, says = [], ["silent"]

    async def diagnose(host, verb, arg="", *, person=False):
        return {"output": says[0], "exit_code": 0}
    monkeypatch.setattr(H, "diagnose", diagnose)
    monkeypatch.setattr(H, "pick", lambda name, owner, **kw: {"name": name})
    monkeypatch.setattr(notifications, "file", lambda who, **kw: told.append(kw["body"]))
    monkeypatch.setattr("src.owner_ids.account_id_of", lambda owner: owner)
    assert _run(Z.watch()) == 0                                      # nobody pressed Check it, so nothing is tried
    _run(Z.check("ada", admin=True))
    assert _run(Z.watch()) == 0                                      # and not again at once
    monkeypatch.setattr(Z, "RECHECK_HOURS", -1)
    assert _run(Z.watch()) == 1 and told == []
    says[0] = "open"
    _run(Z.watch())
    _run(Z.watch())
    assert len(told) == 1 and "got through to" in told[0]
    assert _stand(db)[SHOW] == "leaks"
