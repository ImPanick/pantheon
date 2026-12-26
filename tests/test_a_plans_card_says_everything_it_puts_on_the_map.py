# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a plan adds to a person's map is on its card, whole.

The map keeps a new thing's note, address and connections as the person's own
words, and later turns read them so. What they have not said themselves they
read on the card before they press Go, in letters they can see.

Driven: the plan's parser and card, and the card's own drawing under node.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from src import infra_plan as P

ROOT = Path(__file__).resolve().parents[1]
RACK = {"id": "r", "name": "Rack", "address": "10.0.0.5", "at": "10.0.0.5", "port": None, "scheme": "", "path": "",
        "inside": None, "inside_names": [], "kind": "", "shown_kind": "server", "links": [], "seen": None, "notes": "",
        "network": None, "host": "rack", "host_changes": True, "host_root": False, "login": None, "url": ""}


def _plan(**new):
    return {"title": "A wiki", "steps": [{"on": "Rack", "do": "touch /srv/wiki"}], "add": [{"name": "Wiki", **new}]}


def test_a_new_things_address_page_line_and_note_are_on_the_card():
    card = P.card(P.parse(_plan(address="10.0.0.9", port=8080, path="/start", inside="Rack",
                                connects=[{"to": "Rack", "label": "backup"}], notes="Restart it on Mondays")), [RACK])
    says = card["adds"][0]["says"]
    for words in ("10.0.0.9:8080", "/start", "connected to “Rack” (backup)", "note: “Restart it on Mondays”"):
        assert words in says, says
    assert P.card(P.parse(_plan(inside="Rack")), [RACK])["adds"][0]["says"] == ""


@pytest.mark.skipif(not shutil.which("node"), reason="node draws the card")
def test_the_card_draws_what_a_new_thing_says():
    card = P.card(P.parse(_plan(notes="Restart it on Mondays")), [RACK])
    script = """
      const made = [];
      globalThis.document = { createElement: (tag) => { const n = { tag, kids: [], textContent: '', append(...k) { n.kids.push(...k); },
        appendChild(k) { n.kids.push(k); }, addEventListener() {} }; made.push(n); return n; } };
      const { planCard } = await import(process.argv[1]);
      planCard({ card: JSON.parse(process.argv[2]) });
      console.log(made.map((n) => n.textContent).join('\\n'));
    """
    done = subprocess.run(["node", "--input-type=module", "-e", script, (ROOT / "static/js/infraPlan.js").as_uri(),
                           json.dumps(card)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "New on your map: Wiki (note: “Restart it on Mondays”)" in done.stdout


@pytest.mark.parametrize("plan", [
    _plan(notes="Fine\u202e"), _plan(kind="web\u200b"), {**_plan(), "add": [{"name": "Wi\u2066ki"}]},
    {**_plan(), "steps": [{"on": "Rack", "do": "touch /srv/wiki\u3164"}]},
    {**_plan(), "steps": [{"on": "Rack", "do": "touch /srv/a\u00a0/srv/b"}]},
])
def test_a_plan_with_letters_nobody_can_see_is_refused(plan):
    with pytest.raises(P.PlanRefused):
        P.parse(plan)
