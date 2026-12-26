# SPDX-License-Identifier: AGPL-3.0-or-later
"""Each sheet for a maker's gear is short, checked, and made of requests and
questions that Pantheon can really ask. `B2904`.

A wrong command on a switch is worse than none, so a sheet says which version of the
maker's documents it was read in, and nothing in it is a request the product would
refuse to send.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

from netagent import diag as D
from services.memory.skill_format import Skill
from services.memory.skill_lint import MAX_DESCRIPTION, unknown_toolsets
from src import infra_gear as G
from src import infra_request as R

SHEETS = {p.parent.name: p for p in sorted((Path(__file__).resolve().parents[1] / "library" / "pantheon" / "skills").glob("*/SKILL.md"))
          if re.search(r"^category: gear$", p.read_text(encoding="utf-8"), re.M)}
#: What a model of any size is given beside the person's words, twice over at most.
PROMPT_MAX = 3000
CODE = re.compile(r"`([^`]+)`")
DOCUMENTED = re.compile(r"\b(10\.0\.0\.\d+|10\.0\.\d\.\d+|192\.0\.2\.\d+|198\.51\.100\.\d+|203\.0\.113\.\d+|127\.0\.0\.1|0\.0\.0\.0|255\.\d+\.\d+\.\d+)")


def _requests(text: str):
    """Every request written in the sheet: `GET /path`, or `POST /path {json}`."""
    for code in CODE.findall(text):
        m = re.match(r"(GET|HEAD|POST|PUT|PATCH|DELETE) (/\S*)(?: (.+))?$", code)
        if m:
            yield m


@pytest.fixture(params=sorted(SHEETS))
def sheet(request):
    text = SHEETS[request.param].read_text(encoding="utf-8")
    return request.param, Skill.from_markdown(text), text


def test_it_is_a_sheet_the_product_can_hand_over(sheet):
    name, sk, text = sheet
    assert sk.name == name and sk.status == "published" and sk.source == "pantheon"
    assert sk.fits and all(re.fullmatch(r"[a-z0-9]+( [a-z0-9]+)*", w) for w in sk.fits), sk.fits
    assert sk.requires_toolsets and set(sk.requires_toolsets) <= {"infra", "host"} and not unknown_toolsets(sk.requires_toolsets)
    assert sk.description and len(sk.description) <= min(MAX_DESCRIPTION, 140) and sk.when_to_use and sk.procedure and sk.verification
    said = G.words_of([sk.to_dict()])
    assert len(said) <= PROMPT_MAX, f"{len(said)} characters: a small model reads all of it, every time the thing is named"


def test_it_says_which_documents_it_was_read_in(sheet):
    name, sk, text = sheet
    m = re.search(r"^Checked against (.+?), 20\d\d-\d\d-\d\d\.$", text, re.M)
    assert m, "ends with: Checked against <product and version>, <https links>, <date>."
    assert re.search(r"\d", m.group(1)) and re.search(r"https://\S+", m.group(1))


def test_every_request_in_it_is_one_pantheon_would_send(sheet):
    name, sk, text = sheet
    for m in _requests(text):
        method, path, body = m.groups()
        raw = {"request": f"{method} {path}"}
        if body:
            raw["body"] = json.loads(body) if body.lstrip()[:1] in "{[" else body
        assert not (body and method in R.READS), m.group(0)
        R.parse(raw)


def test_it_asks_for_no_secret_and_names_nobodys_network(sheet):
    name, sk, text = sheet
    for ip in re.findall(r"\b\d{1,3}(?:\.\d{1,3}){3}\b", text):
        assert DOCUMENTED.match(ip) or re.search(rf"(version|OS|ONTAP|DSM)[^\n]*{re.escape(ip)}", text), f"{ip} is not an address kept for examples"
    assert not re.search(r"--password[= ]\S|-u \w+:\w+|sshpass", text)


def test_every_question_it_sends_a_machine_is_in_the_table(sheet):
    name, sk, text = sheet
    for verb in re.findall(r"`diagnose ([a-z_]+)", text):
        assert verb in D.VERBS, verb




def _thing(name: str) -> dict:
    fits = next(f for n, f in G._shipped() if n == name)
    return {"name": "Quarry", "notes": fits[0], "kind": "", "shown_kind": "", "url": "https://192.0.2.1", "seen": None}


def _looks(entry: dict, m: "re.Match[str]") -> bool:
    method, path, body = m.groups()
    raw = {"request": f"{method} {path}"}
    if body:
        raw["body"] = json.loads(body) if body.lstrip()[:1] in "{[" else body
    forms = [raw, {**raw, "form": True}] if isinstance(raw.get("body"), dict) else [raw]
    return any(G.only_looks(entry, R.parse(r)) for r in forms)


def test_what_it_says_only_looks_does_and_what_it_says_changes_asks(sheet):
    """The two halves agree: `read` sends every question the sheet teaches, and no
    change the sheet teaches gets through `read`."""
    name, sk, text = sheet
    entry = _thing(name)
    assert G.gear(entry)[0] == name
    part = ""
    for line in text.splitlines():
        head = re.match(r"\d+\. \*\*(\w+)[^*]*\*\*|## (\w+)", line)
        part = (head.group(1) or head.group(2)) if head else part
        for m in _requests(line):
            if part in ("Look", "Verification"):
                assert _looks(entry, m), f"{part}: {m.group(0)}"
            elif part in ("Change", "Back") and m.group(1) not in R.READS:
                looks = _looks(entry, m)
                assert not looks or re.search(r"show|get|list|query|status|check|search", m.group(0), re.I), f"{part}: {m.group(0)}"
                if looks:
                    print("LOOK-IN-CHANGE", name, m.group(0)[:200])
