# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2913`. The sheet for a command line is what a small model copies from, so every
line in it is held to the product: a look is one Pantheon types as a look, a change is
one a plan takes, and the sheet that comes with a switch is the one for what it is."""
import json
import re
from pathlib import Path

import pytest

from src import cli_dialects as D
from src import console_words as CW
from src import infra_gear as G

ROOT = Path(__file__).resolve().parents[1] / "library" / "pantheon" / "skills"
SHEET = {"ios": "cisco-ios-command-line", "eos": "arista-eos-command-line", "nxos": "cisco-nx-os-command-line", "aoscx": "aruba-cx-command-line",
         "junos": "juniper-junos-command-line", "comware": "comware-command-line", "plain": "other-switch-command-line"}


def text(kind):
    return (ROOT / SHEET[kind] / "SKILL.md").read_text(encoding="utf-8")


def test_there_is_one_for_each_way_a_change_is_known():
    assert set(SHEET) == set(D.BY_NAME)
    assert {p.name for p in ROOT.glob("*command-line")} == set(SHEET.values())


@pytest.mark.parametrize("kind", sorted(SHEET))
def test_every_look_in_it_is_typed_as_one(kind):
    d, looks = D.BY_NAME[kind], []
    for code in re.findall(r"`([^`]+)`", text(kind)):
        if code.split()[0] in ("show", "display") and " " in code:
            looks.append(code)
            assert CW.look(d.family, code), code
    assert len(looks) >= 5
    for said in re.findall(r'"say": "([^"]+)"', text(kind)):
        assert CW.look(d.family, said)


@pytest.mark.parametrize("kind", sorted(SHEET))
def test_every_change_in_it_is_one_a_plan_takes(kind):
    d = D.BY_NAME[kind]
    step = json.loads(re.search(r'\{"on": "NAME", "type": \[.*?\], "undo": \[.*?\]\}', text(kind))[0])
    for lines in (step["type"], step["undo"]):
        assert D.clean_lines(d, lines, "Step 1") == lines
    for code in re.findall(r"`([^`]+)`", text(kind).split("## Pitfalls")[0]):
        if re.match(r"(?:no |undo |set |delete )?(?:switchport|vlan|port|interfaces|shutdown)\b", code) and not CW.look(d.family, code):
            assert D.never(d, code) is None, code


@pytest.mark.parametrize("kind", sorted(SHEET))
def test_a_switch_gets_the_sheet_for_what_answered(kind):
    entry = {"name": "Core", "kind": "switch", "notes": "Cisco Catalyst 9300", "url": "",
             "cli": {"maker": D.BY_NAME[kind].says, "tested_at": "2026-12-26T00:00:00Z", "apollo": "change"}}
    sheets = [{"name": p.parent.name, "fits": re.search(r"^fits: \[(.*)\]$", p.read_text(encoding="utf-8"), re.M)[1].split(", ")}
              for p in ROOT.glob("*/SKILL.md") if "\nfits: [" in p.read_text(encoding="utf-8")]
    assert [s["name"] for s in G.sheets_for(entry, None, sheets)] == [SHEET[kind]]
    beside = [s["name"] for s in G.sheets_for({**entry, "url": "https://10.0.0.2"}, None, sheets)]
    assert beside[0] == SHEET[kind] and "cisco-ios-xe" in beside     # it has a web API too
    assert "cisco-ios-xe" in G.gear(entry) and SHEET[kind] not in G.gear(entry)


def test_one_that_was_not_tried_or_is_kept_off_brings_no_sheet():
    for cli in ({"maker": "", "tested_at": None, "apollo": "look"}, {"maker": "Arista EOS", "tested_at": "x", "apollo": "nothing"}):
        assert G.sheets_for({"name": "x", "cli": cli}, None, [{"name": "s", "fits": ["command line"]}]) == []
