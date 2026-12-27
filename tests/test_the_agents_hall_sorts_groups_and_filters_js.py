# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2700`–`B2703` — more ways to look at the Agents hall, driven under node.

The owner, 2026-12-23: *"Sorting through the Agents in Pantheon is kind of a
pain at times, give us different sort options as well, not just per category
etc.. Be creative."*

The real `static/js/agents/agentsLens.js` and `agentsWindow.js`, in the hall
harness of `tests/test_the_agents_hall_js.py` (the real `modalManager.js`, a
recorded `fetch` answering in the shapes `routes/agent_routes.py` answers).

What is pinned, and why each is a defect if it breaks:

  * **the sorts** read only fields the hall carries — the release wave, the fit
    badge the server measured, the agent's own effects table, this person's
    hires' last runs — and a tie keeps the hall's order;
  * **the groupings** leave out a group nobody is in, and grouping by section
    is still the hall's sections in the server's order;
  * **the quick filters** all have to hold, *Summoned* and *Not summoned yet*
    never both, and every word of a search has to appear;
  * **the bar** sets each of them from the hall, says what is narrowed and
    clears it, lays the cards flat as a list, and keeps the choice for the
    next visit on this browser — and a stored value naming nothing falls back;
  * **the strip** of a person's own agents can be put in another order.
"""
from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from test_the_agents_hall_js import _PREAMBLE, _SHIM  # noqa: E402
from test_the_workstation_screen_window_js import _STUBS as _WS_STUBS  # noqa: E402
from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

# Three more facts per agent, as `list_agents` sends them: a wave, a fit, an
# effects table, a budget, triggers and a role. Written onto the harness's hall.
_FACTS = """
const facts = {
  'inbox-triage': { wave: 1, fit: { badge: 'runs-slowly', words: 'Runs, slowly' },
    effects: { read_private: 'allow', write_private: 'allow', external_side_effect: 'ask' },
    budget: { max_minutes: 20 }, triggers: [{ on: 'daily', at: '07:00' }], tools: ['a', 'b', 'c'],
    department: 'support', role: 'worker' },
  'meeting-catcher': { wave: 3, fit: { badge: 'runs-well', words: 'Runs well' },
    effects: { read_private: 'allow' }, budget: { max_minutes: 5 },
    triggers: [{ on: 'event', event: 'calendar_event_soon' }], tools: ['a'], department: '', role: 'lead' },
  'topic-watcher': { wave: 2, fit: { badge: 'not-measured', words: 'Not measured' },
    effects: { brokered_network_read: 'allow', execute_code: 'allow', destructive: 'allow' },
    budget: { max_minutes: 10 }, triggers: [{ on: 'hand' }], tools: ['a', 'b'],
    department: 'marketing', role: 'reviewer' },
};
for (const a of hall.agents) Object.assign(a, facts[a.id] || {});
const ids = (xs) => xs.map((a) => a.id);
const L = await import('./agents/agentsLens.js');
"""


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    d = tmp_path_factory.mktemp("agents-lens")
    _make_sandbox(d, JS / "workstationScreen.js", _SHIM, _WS_STUBS)
    for rel in ("agents/agentsWindow.js", "agents/agentsApi.js", "agents/agentsLens.js", "workbench/refusal.js", "accessAsk.js", "infraStore.js"):
        (d / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(JS / rel, d / rel)
    return d


def _hall(sandbox, script):
    return _run(sandbox, _PREAMBLE + _FACTS, script)


# ── the pure parts ──────────────────────────────────────────────────────────

def test_each_sort_reads_a_field_the_hall_carries(sandbox):
    out = _hall(sandbox, """
        hall.hires = [{ ...hireOf('topic-watcher'), last_run: { status: 'success', started_at: '2026-12-20T08:00:00Z' } },
                      { ...hireOf('inbox-triage'), last_run: { status: 'success', started_at: '2026-12-22T08:00:00Z' } },
                      { ...hireOf('meeting-catcher', 'bob'), last_run: { status: 'success', started_at: '2026-12-23T08:00:00Z' } }];
        const index = L.indexAgents(hall);
        const by = (id) => ids(L.sortAgents(hall.agents, id, { index }));
        out({
          hall: by('hall'), name: by('name'), back: by('name-desc'), newest: by('newest'),
          starred: by('starred'), fit: by('fit'), recent: by('recent'), summoned: by('summoned'),
          cautious: by('cautious'), handsoff: by('handsoff'), quick: by('quick'), toolkit: by('toolkit'),
          shuffleHolds: JSON.stringify(ids(L.sortAgents(hall.agents, 'shuffle', { index, seed: 7 })))
            === JSON.stringify(ids(L.sortAgents(hall.agents, 'shuffle', { index, seed: 7 }))),
          untouched: ids(hall.agents),
        });
    """)
    assert out["hall"] == ["inbox-triage", "meeting-catcher", "topic-watcher"]
    assert out["name"] == ["inbox-triage", "meeting-catcher", "topic-watcher"]
    assert out["back"] == ["topic-watcher", "meeting-catcher", "inbox-triage"]
    assert out["newest"] == ["meeting-catcher", "topic-watcher", "inbox-triage"], "latest wave first"
    assert out["starred"][0] == "inbox-triage"
    assert out["fit"] == ["meeting-catcher", "inbox-triage", "topic-watcher"], "the measured badge, best first"
    # Bob's hire of the meeting catcher ran last, and is not this person's.
    assert out["recent"] == ["inbox-triage", "topic-watcher", "meeting-catcher"]
    assert out["summoned"] == ["inbox-triage", "topic-watcher", "meeting-catcher"]
    assert out["cautious"] == ["meeting-catcher", "inbox-triage", "topic-watcher"]
    assert out["handsoff"] == ["topic-watcher", "inbox-triage", "meeting-catcher"]
    assert out["quick"] == ["meeting-catcher", "topic-watcher", "inbox-triage"]
    assert out["toolkit"] == ["inbox-triage", "topic-watcher", "meeting-catcher"]
    assert out["shuffleHolds"] is True, "a shuffle holds still until it is pressed again"
    assert out["untouched"] == ["inbox-triage", "meeting-catcher", "topic-watcher"], "the hall's own list is not reordered"


def test_each_grouping_leaves_out_an_empty_group(sandbox):
    out = _hall(sandbox, """
        const index = L.indexAgents(hall);
        const g = (id) => L.groupAgents(hall.agents, id, { sections: hall.sections, families: hall.families, index })
          .map((x) => [x.id, x.label, ids(x.agents)]);
        out({ section: g('section'), start: g('start'), power: g('power'), role: g('role'),
              department: g('department'), letter: g('letter'), none: g('none'), fit: g('fit') });
    """)
    assert out["section"] == [["email", "Email & Inbox", ["inbox-triage", "meeting-catcher"]],
                              ["research", "Research & Intelligence", ["topic-watcher"]]]
    assert out["start"] == [["schedule", "On a schedule", ["inbox-triage"]],
                            ["event", "When something happens", ["meeting-catcher"]],
                            ["hand", "When you run it", ["topic-watcher"]]]
    assert [x[0] for x in out["power"]] == ["0", "1", "3"], "reads only, writes, deletes — no empty runs-commands row"
    assert out["power"][2][2] == ["topic-watcher"]
    assert [x[1] for x in out["role"]] == ["Leads", "Workers", "Reviewers"]
    assert [x[1] for x in out["department"]] == ["Marketing", "Support", "No department"]
    assert [x[0] for x in out["letter"]] == ["I", "M", "T"]
    assert out["none"] == [["all", "All agents", ["inbox-triage", "meeting-catcher", "topic-watcher"]]]
    assert [x[1] for x in out["fit"]] == ["Runs well", "Runs, slowly", "Not measured"]


def test_quick_filters_all_hold_and_every_word_of_a_search_counts(sandbox):
    out = _hall(sandbox, """
        hall.hires = [hireOf('meeting-catcher')];
        const index = L.indexAgents(hall);
        const f = (facets, query = '') => ids(L.findAgents(hall.agents, { query, facets, index }));
        out({
          summoned: f(['summoned']), not: f(['unsummoned']), auto: f(['auto']),
          gentle: f(['gentle']), both: f(['auto', 'unsummoned']),
          words: f([], 'job topic'), wordsOut: f([], 'topic inbox'), byDept: f([], 'marketing'),
          toggled: L.toggleFacet(['summoned', 'starred'], 'unsummoned'),
          off: L.toggleFacet(['starred'], 'starred'),
          clean: L.cleanLens({ sort: 'nope', group: 'role', view: 'tiles', facets: ['starred', 'x', 'starred'], hireSort: 'next' }),
          blank: L.cleanLens('{broken'),
        });
    """)
    assert out["summoned"] == ["meeting-catcher"] and out["not"] == ["inbox-triage", "topic-watcher"]
    assert out["auto"] == ["inbox-triage", "meeting-catcher"], "a schedule or an event, not by hand alone"
    assert out["gentle"] == ["meeting-catcher"], "only reads without asking"
    assert out["both"] == ["inbox-triage"]
    assert out["words"] == ["topic-watcher"] and out["wordsOut"] == []
    assert out["byDept"] == ["topic-watcher"], "a department is searched too"
    assert out["toggled"] == ["unsummoned", "starred"], "summoned and not summoned are never both ticked"
    assert out["off"] == []
    assert out["clean"] == {"sort": "hall", "group": "role", "view": "cards", "facets": ["starred"], "hireSort": "next"}
    assert out["blank"]["sort"] == "hall" and out["blank"]["group"] == "section"


def test_the_hire_strip_orders(sandbox):
    out = _hall(sandbox, """
        const a = { ...hireOf('topic-watcher'), status: 'paused', next_run: null,
                    last_run: { status: 'success', started_at: '2026-12-22T08:00:00Z' } };
        const b = { ...hireOf('inbox-triage'), status: 'on', attention: 'Waiting for your answer', next_run: '2026-12-24T07:00:00Z' };
        const c = { ...hireOf('meeting-catcher'), status: 'on', next_run: '2026-12-23T09:00:00Z' };
        const s = (id) => L.sortHires([a, b, c], id).map((h) => h.agent_id);
        out({ added: s('added'), newest: s('newest'), attention: s('attention'), recent: s('recent'),
              next: s('next'), name: s('name') });
    """)
    assert out["added"] == ["topic-watcher", "inbox-triage", "meeting-catcher"]
    assert out["newest"] == ["meeting-catcher", "inbox-triage", "topic-watcher"]
    assert out["attention"] == ["inbox-triage", "meeting-catcher", "topic-watcher"]
    assert out["recent"][0] == "topic-watcher"
    assert out["next"] == ["meeting-catcher", "inbox-triage", "topic-watcher"], "no next run goes last"
    assert out["name"] == ["inbox-triage", "meeting-catcher", "topic-watcher"]


# ── the bar ─────────────────────────────────────────────────────────────────

def test_the_bar_sorts_groups_filters_and_remembers(sandbox):
    out = _hall(sandbox, """
        await mod.openAgents(); await settle(30);
        const cards = () => q('.agents-card').filter((c) => c.dataset.agent).map((c) => c.dataset.agent);
        const lens = (key) => q('.agents-lens').find((w) => w.dataset.lens === key);
        const pick = async (key, option) => {
          await press(lens(key).querySelectorAll('.agents-lens-btn')[0]);
          const opt = lens(key).querySelectorAll('.agents-lens-opt').find((o) => o.dataset.option === option);
          await press(opt);
        };
        const bar = { keys: q('.agents-lens').map((w) => w.dataset.lens),
                      labels: texts(body(), 'agents-lens-k'), values: texts(body(), 'agents-lens-v') };
        // The menu says what each sort does.
        await press(lens('sort').querySelectorAll('.agents-lens-btn')[0]);
        const menu = { open: lens('sort').querySelectorAll('.agents-lens-menu').length,
                       expanded: lens('sort').querySelectorAll('.agents-lens-btn')[0].getAttribute('aria-expanded'),
                       hint: lens('sort').querySelectorAll('.agents-lens-opt-hint').length,
                       checked: lens('sort').querySelectorAll('.agents-lens-opt')
                         .filter((o) => o.getAttribute('aria-checked') === 'true').map((o) => o.dataset.option) };
        await press(lens('sort').querySelectorAll('.agents-lens-btn')[0]);
        await pick('sort', 'name-desc');
        const zToA = { cards: cards(), value: lens('sort').querySelectorAll('.agents-lens-v')[0].textContent,
                       closed: lens('sort').querySelectorAll('.agents-lens-menu').length };
        await pick('sort', 'quick');
        const notes = texts(body(), 'agents-card-lens');
        await pick('group', 'start');
        const grouped = q('.agents-section').map((s) => s.dataset.group);
        const noSection = q('.agents-section').filter((s) => s.dataset.section).length;
        await pick('show', 'starred');
        const starred = { cards: cards(), badge: texts(body(), 'agents-lens-n'), summary: texts(body(), 'agents-lens-summary') };
        await press(q('.agents-lens-summary')[0].querySelectorAll('.agents-link')[0]);
        const cleared = { cards: cards().length, summary: q('.agents-lens-summary').length };
        await press(q('.agents-lens-seg-btn').find((b) => b.dataset.view === 'list'));
        const listed = { list: q('.agents-list').length,
                         pressed: q('.agents-lens-seg-btn').filter((b) => b.getAttribute('aria-pressed') === 'true').map((b) => b.dataset.view) };
        await press(q('.agents-lens-shuffle')[0]);
        const kept = JSON.parse(localStorage.getItem(mod.LENS_KEY));
        out({ bar, menu, zToA, notes, grouped, noSection, starred, cleared, listed, kept,
              state: mod._test.state().lens });
    """)
    assert out["bar"]["keys"] == ["sort", "group", "show"]
    assert out["bar"]["labels"][:3] == ["Sort", "Group", "Show"]
    assert out["bar"]["values"] == ["Hall order", "Section", "Everything"], "a fresh hall looks as it always did"
    assert out["menu"] == {"open": 1, "expanded": "true", "hint": 13, "checked": ["hall"]}
    assert out["zToA"] == {"cards": ["meeting-catcher", "inbox-triage", "topic-watcher"],
                           "value": "Name, Z to A", "closed": 0}, "sorted within each section"
    assert out["notes"] == ["Up to 5 min a run", "Up to 20 min a run", "Up to 10 min a run"], \
        "the card says the fact it is sorted by"
    assert out["grouped"] == ["schedule", "event", "hand"] and out["noSection"] == 0
    assert out["starred"]["cards"] == ["inbox-triage"] and out["starred"]["badge"] == ["1"]
    assert out["starred"]["summary"] == ["Showing 1 of 3 agentsClear"]
    assert out["cleared"] == {"cards": 3, "summary": 0}
    assert out["listed"] == {"list": 3, "pressed": ["list"]}
    assert out["kept"] == {"sort": "shuffle", "group": "start", "view": "list", "facets": [], "hireSort": "added"}
    assert out["state"] == out["kept"]


def test_a_filter_with_nothing_left_says_which_to_undo(sandbox):
    out = _hall(sandbox, """
        await mod.openAgents(); await settle(30);
        const lens = (key) => q('.agents-lens').find((w) => w.dataset.lens === key);
        await press(lens('show').querySelectorAll('.agents-lens-btn')[0]);
        const opt = (id) => lens('show').querySelectorAll('.agents-lens-opt').find((o) => o.dataset.option === id);
        await press(opt('starred'));
        await press(opt('summoned'));
        const stillOpen = lens('show').querySelectorAll('.agents-lens-menu').length;
        const ticked = lens('show').querySelectorAll('.agents-lens-opt')
          .filter((o) => o.getAttribute('aria-checked') === 'true').map((o) => o.dataset.option);
        out({ stillOpen, ticked, empty: texts(q('.agents-catalogue')[0], 'agents-empty') });
    """)
    assert out["stillOpen"] == 1, "ticking several keeps the menu open"
    assert out["ticked"] == ["summoned", "starred"]
    assert out["empty"] == ["No agent passes every filter you ticked. Untick one."]


def test_the_strip_takes_an_order(sandbox):
    out = _hall(sandbox, """
        hall.hires = [hireOf('topic-watcher'), hireOf('inbox-triage'), hireOf('meeting-catcher')];
        await mod.openAgents(); await settle(30);
        const strip = () => q('.agents-strip')[0];
        const order = () => strip().querySelectorAll('.agents-card').map((c) => c.dataset.hire);
        const before = order();
        const w = strip().querySelectorAll('.agents-lens').find((x) => x.dataset.lens === 'hire-sort');
        await press(w.querySelectorAll('.agents-lens-btn')[0]);
        await press(w.querySelectorAll('.agents-lens-opt').find((o) => o.dataset.option === 'name'));
        out({ before, after: order(), kept: mod._test.state().lens.hireSort });
    """)
    assert out["before"] == ["h-topic-watcher", "h-inbox-triage", "h-meeting-catcher"]
    assert out["after"] == ["h-inbox-triage", "h-meeting-catcher", "h-topic-watcher"]
    assert out["kept"] == "name"
