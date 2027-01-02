# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pantheon Boards on the page: inside Apollo first, and a page of its own.

The owner's ask (2026-12-08): "Incorporate this into Apollo directly as a
product inside apollo.. but also give it standalone access/view as well...
Primarily though for/with apollo." Checked here:
  * the pure half (`boardsModel.js`), under node: the route of the page,
    the columns' cards in order with a filter, where a dropped card lands,
    a card's lamp and checklist, who may press what, the live feed's waits;
  * Apollo's deck lists the boards in its control pane and opens one in its
    centre, and a board open there is not drawn over by the deck's poll;
  * the page at `#/boards` hides the chat as the Code page does, and the
    chat's own router leaves its address alone;
  * the sidebar, the rail and the tools table carry Boards, behind Apollo's
    switch and privilege, as the routes are;
  * every `/api/boards` route the view calls is spelled out, so a route and
    its caller land in one merge.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"

needs_node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


def _run(expr: str):
    script = ("import * as B from './static/js/boardsModel.js';"
              f"console.log(JSON.stringify({expr}));")
    out = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


VIEW = {
    "columns": [
        {"id": "c1", "name": "Inbox", "kind": "inbox", "wip_limit": None},
        {"id": "c2", "name": "In progress", "kind": "in_progress", "wip_limit": 1},
    ],
    "cards": [
        {"id": "a", "ref": "PAN-1", "number": 1, "title": "Fix the login", "column_id": "c1", "rank": 2,
         "labels": ["auth"], "kind": "bug", "priority": "high", "assignee": "ada", "flag": None},
        {"id": "b", "ref": "PAN-2", "number": 2, "title": "Write docs", "column_id": "c1", "rank": 1,
         "labels": [], "kind": "docs", "priority": "low", "flag": "needs_you"},
        {"id": "c", "ref": "PAN-3", "number": 3, "title": "Ship boards", "column_id": "c2", "rank": 1,
         "labels": [], "kind": "feature", "priority": "none",
         "goal": {"id": "g", "state": "working", "state_words": "Working", "lead_agent": "ops"}},
        {"id": "d", "ref": "PAN-4", "number": 4, "title": "Second in progress", "column_id": "c2", "rank": 2,
         "labels": [], "kind": "task", "priority": "none"},
        {"id": "e", "ref": "PAN-5", "number": 5, "title": "Archived", "column_id": "c1", "rank": 0,
         "archived": True, "labels": []},
    ],
}


@needs_node
def test_the_page_route_reads_and_writes_a_board_and_a_card():
    assert _run("B.parseRoute('#/boards')") == {"board": "", "card": ""}
    assert _run("B.parseRoute('#/boards/PAN/PAN-12')") == {"board": "PAN", "card": "PAN-12"}
    assert _run("B.parseRoute('#/boards/%E0%A4%A')") == {"board": "", "card": ""}, "a mangled address opens the page"
    assert _run("B.parseRoute('#/boards/<script>')") == {"board": "", "card": ""}
    assert _run("B.parseRoute('#/code')") is None
    assert _run("B.routeFor('PAN', 'PAN-3')") == "#/boards/PAN/PAN-3"
    assert _run("B.routeFor()") == "#/boards"


@needs_node
def test_lanes_order_cards_by_rank_filter_them_and_flag_a_passed_wip_limit():
    lanes = _run(f"B.lanes({json.dumps(VIEW)})")
    assert [c["id"] for c in lanes[0]["cards"]] == ["b", "a"], "by rank, and the archived card left out"
    assert lanes[0]["count"] == 2 and not lanes[0]["over"]
    assert lanes[1]["count"] == 2 and lanes[1]["over"], "two cards in a column limited to one"
    by = lambda f, me="": [c["id"] for lane in _run(f"B.lanes({json.dumps(VIEW)}, {json.dumps(f)}, {json.dumps(me)})")
                           for c in lane["cards"]]
    assert by("login") == ["a"]
    assert by("#auth") == ["a"]
    assert by("!") == ["b"], "! keeps what waits on the person"
    assert by("@me", "ada") == ["a"]
    assert by("@me") == [], "no one to be"
    assert by("pan-3") == ["c"]


@needs_node
def test_a_dropped_card_lands_before_its_neighbour_or_after_the_last():
    cards = json.dumps([{"id": "x"}, {"id": "y"}, {"id": "z"}])
    assert _run(f"B.dropPlace({cards}, 'x', 'z')") == {"before": "z"}
    assert _run(f"B.dropPlace({cards}, 'z', '')") == {"after": "y"}, "never after itself"
    assert _run(f"B.dropPlace({cards}, 'q', '')") == {"after": "z"}
    assert _run("B.dropPlace([], 'q', '')") == {}


@needs_node
def test_a_card_shows_its_goal_its_checklist_and_who_holds_it():
    goal_card = json.dumps(VIEW["cards"][2])
    assert _run(f"B.lamp({goal_card})") == {"cls": "is-working", "words": "Working"}
    assert _run("B.lamp({flag: 'needs_you'})") == {"cls": "is-needs", "words": "Needs you"}
    assert _run("B.lamp({})") is None
    assert _run(f"B.holder({goal_card})") == "Led by ops"
    assert _run("B.holder({delegate: 'goal:g1'})") == "Held by goal g1"
    assert _run("B.initials('Ada Lovelace')") == "AL"
    ck = _run("B.checklist({acceptance: [{text: 'a', done: true}, {text: 'b', done: false}]})")
    assert ck["text"] == "1/2" and ck["share"] == 0.5
    assert _run("B.checklist({acceptance: []})") is None


@needs_node
def test_a_stuck_card_and_a_waiting_proposal_wait_on_the_person():
    # Phase two (`B2465`): Apollo flags a stalled goal Stuck and proposes a lead
    # for a new card; both count in Needs you and under the `!` filter.
    goal_card = json.dumps({**VIEW["cards"][2], "flag": "stuck"})
    assert _run(f"B.lamp({goal_card})") == {"cls": "is-stuck", "words": "Stuck: no progress lately"}
    assert _run("B.waitsOnMe({flag: 'stuck'})") is True
    assert _run("B.waitsOnMe({proposal: {lead_agent: 'ops'}, column: 'inbox'})") is True
    assert _run("B.waitsOnMe({proposal: {lead_agent: 'ops'}, column: 'done'})") is False
    assert _run("B.waitsOnMe({proposal: {}, goal: {state: 'working'}})") is False
    assert _run("B.waitsOnMe({flag: 'working'})") is False


@needs_node
def test_one_tap_raises_a_priority_a_step_and_stops_at_the_ends():
    assert _run("B.bump('none', 1)") == "low"
    assert _run("B.bump('high', 1)") == "urgent"
    assert _run("B.bump('urgent', 1)") == "urgent"
    assert _run("B.bump('low', -1)") == "none"
    assert _run("B.bump('none', -1)") == "none"
    assert _run("B.bump('nonsense', 1)") == "low", "an unknown priority reads as none"


def test_the_priority_chip_is_pressed_or_keyed_and_only_by_an_editor():
    view = (JS / "boardsView.js").read_text()
    assert "bumpPriority(c, t, e.shiftKey ? -1 : 1)" in view, "a tap raises, Shift lowers"
    assert "'+'" in view and "'-'" in view, "a focused card takes + and -"
    assert "is-still" in view, "a viewer sees the priority and can't press it"
    css = (ROOT / "static" / "cockpit.css").read_text()
    assert "html.cockpit .bd-pri {" in css and ".bd-lamp.is-stuck" in css


@needs_node
def test_a_viewer_presses_nothing_and_an_editor_starts_answers_or_stops():
    assert _run("B.actions({column: 'ready'}, 'viewer')") == []
    assert _run("B.actions({column: 'ready'}, 'editor')") == ["delegate"]
    assert _run("B.actions({column: 'ready', proposal: {lead_agent: 'ops'}}, 'owner')") == ["start"]
    assert _run("B.actions({column: 'in_progress', goal: {state: 'needs_you'}}, 'editor')") == ["answer", "stop"]
    assert _run("B.actions({column: 'done', goal: {state: 'done'}}, 'admin')") == []
    assert _run("B.may('owner', 'admin')") is True and _run("B.may('editor', 'admin')") is False


@needs_node
def test_the_live_feed_comes_back_at_once_after_news_and_slower_after_failures():
    assert _run("B.nextWait('news')") == 0
    assert _run("B.nextWait('quiet')") == 250
    assert _run("B.nextWait('failed', 1)") == 4000
    assert _run("B.nextWait('failed', 99)") == 60000
    assert _run("B.touches([{card_id: 'a'}], 'a')") is True
    assert _run("B.touches([{card_id: 'a'}], '')") is False


def test_the_kinds_and_columns_the_view_offers_are_the_servers():
    from src.boards import service as S
    model = (JS / "boardsModel.js").read_text()
    for k in S.CARD_KINDS:
        assert f"'{k}'" in model, k
    for k in S.COLUMN_KINDS:
        assert f"'{k}'" in model, k
    for k in S.PRIORITIES:
        assert f"'{k}'" in model, k


def test_apollo_lists_boards_and_opens_one_in_its_centre():
    deck = (JS / "apolloDeck.js").read_text()
    assert "apo-ctl-boards" in deck and "_drawBoards()" in deck
    assert "export async function openBoard(" in deck and "createBoardView(_deck.board" in deck
    assert "if (_boardOn) return;" in deck, "the deck's poll leaves an open board alone"
    assert "_closeBoard();" in deck.split("export async function openGoal(")[1].split("\n}\n")[0], \
        "opening a goal takes the board down"
    assert "export async function openApolloBoard(" in deck and "export async function openApolloGoal(" in deck
    assert "_pending" in deck.split("export function mountDeck(")[1], "a board asked for before the deck mounts opens once it does"


def test_the_view_reads_the_board_live_and_never_writes_server_text_as_markup():
    view = (JS / "boardsView.js").read_text()
    assert "/watch?since=" in view and "BM.nextWait(" in view
    assert "drawer.contains(document.activeElement)" in view, "a drawer being typed in is not redrawn"
    # The only innerHTML is the view's own icons.
    assert view.count(".innerHTML") == 1 and "i.innerHTML = ICONS[name]" in view
    for route in ("/answer`", "/claim`", "/release`", "/delegate`", "/propose`", "/stop`", "/links`",
                  "/comments`", "/move`", "/columns`", "/events?card="):
        assert route in view, route


def test_the_page_hides_the_chat_and_the_chats_router_leaves_its_address_alone():
    page = (JS / "boardsPage.js").read_text()
    assert "'boards-paged'" in page and "export const HOST_ID = 'boards-page'" in page
    css = (ROOT / "static" / "cockpit.css").read_text()
    assert "html.boards-paged #chat-container" in css and "html.boards-paged #boards-page" in css
    sessions = (JS / "sessions.js").read_text()
    assert sessions.count("backStack.isPageHash('#' + hashId)") == 2, "one list of the pages (`B3000`)"
    assert "isPageHash(hash)" in (JS / "init.js").read_text()
    app = (ROOT / "static" / "app.js").read_text()
    assert "import('./js/boardsPage.js')" in app and "deck.openBoard(board ? board.id : deck.openBoardId())" in app


def test_the_sidebar_the_rail_and_the_tools_table_carry_boards_behind_apollos_switch():
    html = (ROOT / "static" / "index.html").read_text()
    assert 'id="tool-boards-btn"' in html and 'id="rail-boards"' in html
    assert html.index('id="rail-assistant"') < html.index('id="rail-boards"') < html.index('id="rail-calendar"')
    app = (ROOT / "static" / "app.js").read_text()
    assert "'rail-boards':    'tool-boards-btn'" in app
    vis = (JS / "ui_visibility.js").read_text()
    assert "'tool-boards':         '#boards-section, #rail-boards'" in vis
    assert "label: 'Boards', doors: ['boards-section', 'rail-boards']" in vis
    entry = vis.split("boards: _tool({")[1].split("}),")[0]
    assert "feature: 'assistant'" in entry and "privilege: 'can_use_assistant'" in entry
    assert "['rail-boards', 'board', 'Boards']" in (JS / "cockpit.js").read_text()


@needs_node
def test_a_card_that_closes_never_takes_the_address_back():
    """A card's drawer says it closed a moment after it does. When the address
    already names another board by then, the old board's was written over it and
    the page stayed where it was (`tests/test_a_board_plans_in_a_browser.py`
    timed out on it in CI, 2026-12-25)."""
    script = """
    import { createBoardsPage } from './static/js/boardsPage.js';
    const names = new Set();
    const host = { hidden: false, setAttribute() {} };
    const doc = { getElementById: () => host,
      documentElement: { classList: { contains: (c) => names.has(c), add: (c) => names.add(c), remove: (c) => names.delete(c) } } };
    const win = { location: { hash: '#/boards/SHOP' }, history: { state: null, replaceState(_s, _t, to) { win.location.hash = to; } } };
    let follow, open; const loaded = [];
    const page = createBoardsPage({ doc, win, loadView: async () => ({ createBoardView: (_h, o) => {
      follow = o.onRoute; open = o.board; loaded.push(open); follow({ board: open });
      return { boardId: () => open, cardId: () => '', openCard: async () => {}, destroy() {},
        load: async (b) => { open = b; loaded.push(b); follow({ board: b }); } };
    } }) });
    const out = {};
    await page.route();
    follow({ board: 'SHOP', card: 'SHOP-3' }); out.card = win.location.hash;      // a card opened here
    follow({ board: 'SHOP' }); out.closed = win.location.hash;                    // and closed here
    follow({ board: 'SHOP', card: 'SHOP-3' });
    win.location.hash = '#/boards/MOVE';                                          // somebody goes elsewhere
    follow({ board: 'SHOP' }); out.kept = win.location.hash;                      // before the card says it closed
    await page.route(); out.there = win.location.hash; out.loaded = loaded;
    follow({ board: 'MOVE', card: 'MOVE-1' }); out.next = win.location.hash;      // and the page follows again
    console.log(JSON.stringify(out));
    """
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == {
        "card": "#/boards/SHOP/SHOP-3", "closed": "#/boards/SHOP", "kept": "#/boards/MOVE",
        "there": "#/boards/MOVE", "loaded": ["SHOP", "MOVE"], "next": "#/boards/MOVE/MOVE-1"}


@needs_node
@pytest.mark.parametrize("name", ["boardsModel.js", "boardsView.js", "boardsPage.js", "boardsSidebar.js", "apolloDeck.js"])
def test_each_module_parses(name):
    out = subprocess.run(["node", "--input-type=module", "--check"], input=(JS / name).read_text(),
                         cwd=ROOT, capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr


@needs_node
@pytest.mark.parametrize("mode", ["same", "card", "load-fails", "card-fails", "leave-load", "leave-card", "newer-route", "user-card", "ready-card"])
def test_a_resolved_warm_route_keeps_its_card_and_never_follows_a_failed_or_old_request(mode):
    script = r"""
    import { createBoardsPage } from './static/js/boardsPage.js';
    const mode = MODE;
    const names = new Set(), writes = [], calls = [];
    const doc = {getElementById:()=>({hidden:false}), documentElement:{classList:{
      contains:c=>names.has(c), add:c=>names.add(c), remove:c=>names.delete(c)}}};
    const win = {location:{hash:'#/boards/SHOP'}, history:{state:{marker:1},replaceState(s,_t,to){
      if(s.marker!==1) throw Error('history state lost'); writes.push(to); win.location.hash=to;
    }}};
    let id='shop-id', selected=mode==='ready-card'?'new-card':'old-card', release, followUser;
    const barrier=new Promise(r=>release=r); let entered;
    const started=new Promise(r=>entered=r);
    const page=createBoardsPage({doc,win,loadView:async()=>({createBoardView:(_h,o)=>{
      followUser=o.onRoute; o.onRoute({board:id});
      return {boardId:()=>id,cardId:()=>selected,cardReady:c=>mode==='ready-card'&&c===selected,destroy(){calls.push(['destroy']);},
        async load(b,opts){calls.push(['load',b,opts]);
          if(mode==='load-fails')return undefined;
          if((mode==='leave-load'||mode==='newer-route'||mode==='user-card')&&b==='SHOP'){entered();await barrier;}
          id=b==='MOVE'?'move-id':'shop-id'; return {id};
        },
        closeCard(opts){calls.push(['close',opts]);selected='';},
        async openCard(c,opts){calls.push(['card',c,opts]);selected=c;
          if(mode==='card-fails')return undefined;
          if(mode==='leave-card'){entered();await barrier;}
          return {id:c};
        }};
    }})});
    await page.route(); writes.length=0;
    const wantsCard=['card','card-fails','leave-card','ready-card'].includes(mode);
    const incoming='#/boards/SHOP'+(wantsCard?'/new-card':'');
    win.location.hash=incoming; const pending=page.route();
    if(['leave-load','leave-card','newer-route','user-card'].includes(mode)){
      await started;
      if(mode==='user-card') {followUser({board:id,card:'user-card'});release();await pending;}
      else {win.location.hash=mode==='newer-route'?'#/boards/MOVE':'#/network';
        const next=page.route(); release(); await pending; await next;}
    }else await pending;
    console.log(JSON.stringify({hash:win.location.hash,writes,calls}));
    """.replace("MODE", json.dumps(mode))
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    out = json.loads(got.stdout)
    expected = {"same": "#/boards/shop-id", "card": "#/boards/shop-id/new-card",
                "load-fails": "#/boards/SHOP", "card-fails": "#/boards/SHOP/new-card",
                "leave-load": "#/network", "leave-card": "#/network", "newer-route": "#/boards/move-id", "user-card": "#/boards/shop-id/user-card", "ready-card": "#/boards/shop-id/new-card"}[mode]
    assert out["hash"] == expected
    assert all(c[2] == ({"follow": False, "join": True} if c[0] == "card" else {"follow": False})
               for c in out["calls"] if c[0] in ("load", "card"))
    assert all("old-card" not in w for w in out["writes"])
    if mode in ("load-fails", "card-fails", "leave-load", "leave-card"):
        assert out["writes"] == []
    if mode == "ready-card":
        assert not [c for c in out["calls"] if c[0] == "card"], "a verified open drawer retains in-progress edits"
    if mode == "same":
        assert [c for c in out["calls"] if c[0] == "close"] == [["close", {"follow": False}]]
    if mode == "user-card":
        assert out["writes"] == ["#/boards/shop-id/user-card"], "a newer click wins even before its route event runs"
    if mode == "newer-route":
        assert out["writes"] == ["#/boards/move-id"], "the old load never replaces the newer route"


@needs_node
@pytest.mark.parametrize("follow,status,switched", [(False,200,False),(False,200,True),(True,200,True),(False,500,False),(False,404,False)])
@pytest.mark.parametrize("seat", ["page", "apollo"])
def test_the_real_view_load_reports_success_and_defers_routes_to_its_page(follow, status, switched, seat):
    source = (JS / "boardsView.js").read_text()
    load = source[source.index("  async function load("):source.index("  async function reload(")]
    script = r"""
    const seat=SEAT, follow=FOLLOW, responseStatus=STATUS, switched=SWITCHED;
    const status={textContent:''}, boards=[{id:'first',key:'SHOP'}], viewBefore={id:switched?'old':'first'};
    let view=viewBefore, lastSig='old', dead=false, openCardId='old-card', routes=0, watches=0, opened=0, attempts=0;
    const toast=()=>{}, drawNone=()=>{}, drawHead=()=>{}, drawLanes=()=>{}, _route=()=>routes++, watch=()=>watches++;
    const openCard=()=>opened++, readBoards=async()=>boards;
    const api=async()=>{attempts++;if(responseStatus!==200&&attempts===1){const e=Error('read failed');e.status=responseStatus;throw e;}return {id:'first'};};
    LOAD
    const got=await load(responseStatus===404?'missing':'SHOP',{follow});
    console.log(JSON.stringify({success:!!got,routes,watches,opened,attempts,status:status.textContent,id:view?.id}));
    """.replace("SEAT", json.dumps(seat)).replace("FOLLOW", json.dumps(follow)).replace("STATUS", str(status)).replace("SWITCHED", json.dumps(switched)).replace("LOAD", load)
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    out = json.loads(got.stdout)
    assert out["success"] is (status != 500)
    assert out["routes"] == int(follow and switched)
    assert out["opened"] == int(follow)
    if status == 500:
        assert out["status"] == "read failed" and out["id"] == "first"
    if status == 404:
        assert out["attempts"] == 2 and out["routes"] == 0, "fallback preserves page-owned routing"


@needs_node
@pytest.mark.parametrize("follow", [False, True])
def test_a_delayed_close_for_the_old_drawer_never_closes_a_new_card(follow):
    source = (JS / "boardsView.js").read_text()
    start = source.index("  function closeCard(")
    close = source[start:source.index("  /** Raise or lower", start)]
    start = source.index("  drawer.addEventListener('close',")
    listener = source[start:source.index("  drawer.addEventListener('click',", start)]
    script = r"""
      let dead=false, openCardId='old-card', pendingSilentCloses=0, cardRequest=0, cardRead=null, routes=0, onClose;
      const _route=()=>routes++;
      const drawer={open:true,addEventListener(_type,fn){onClose=fn;},close(){this.open=false;}};
      LISTENER
      CLOSE
      closeCard({follow:FOLLOW});
      openCardId='new-card'; onClose();
      const kept={card:openCardId,routes,pending:pendingSilentCloses};
      drawer.open=true;drawer.close();onClose();
      console.log(JSON.stringify({kept,normal:{card:openCardId,routes}}));
    """.replace("LISTENER", listener).replace("CLOSE", close).replace("FOLLOW", json.dumps(follow))
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == {"kept": {"card": "new-card", "routes": int(follow), "pending": 0},
                                     "normal": {"card": "", "routes": int(follow) + 1}}


@needs_node
def test_only_the_resolved_open_drawer_is_ready_not_a_pending_or_other_boards_card():
    source = (JS / "boardsView.js").read_text()
    start = source.index("  function cardReady(")
    ready = source[start:source.index("  /** A board-only address", start)]
    script = r"""
      let dead=false, openCardId='c1', card=null, view={id:'b1'};
      const drawer={open:true};
      READY
      const pending=cardReady('c1'); card={id:'c1',ref:'PAN-1',board:{id:'b1'}};
      const settled=cardReady('c1');openCardId='PAN-1';const reference=cardReady('PAN-1');
      card.board.id='b2';const wrongBoard=cardReady('PAN-1');card.board.id='b1';
      drawer.open=false;const closed=cardReady('PAN-1');drawer.open=true;dead=true;
      console.log(JSON.stringify({pending,settled,reference,wrongBoard,closed,dead:cardReady('PAN-1')}));
    """.replace("READY", ready)
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == {"pending": False, "settled": True, "reference": True,
                                     "wrongBoard": False, "closed": False, "dead": False}


@needs_node
@pytest.mark.parametrize("mode", ["echo", "refresh", "refresh-fails", "retry", "closed"])
def test_a_canonical_echo_joins_the_pending_card_read_and_latest_refresh(mode):
    source = (JS / "boardsView.js").read_text()
    start = source.index("  async function openCard(")
    functions = source[start:source.index("  /** Pending intent", start)]
    script = r"""
      const mode=MODE;
      let dead=false, openCardId='', card=null, view={id:'b1'}, cardRequest=0, cardRead=null;
      let paints=0, text='', routes=0; const requests=[];
      const api=()=>new Promise((resolve,reject)=>requests.push({resolve,reject}));
      const _fail=()=>{}, _route=()=>routes++, drawCard=()=>{paints++;text=card.title;};
      const load=async()=>view, root={querySelectorAll:()=>[],querySelector:()=>null}, CSS={escape:s=>s};
      const drawer={open:false,showModal(){this.open=true;},setAttribute(){this.open=true;},close(){this.open=false;}};
      const closeCard=()=>{openCardId='';cardRequest++;cardRead=null;drawer.close();};
      FUNCTIONS
      const reply=title=>({id:'c1',title,board:{id:'b1'}});
      const fail=()=>Object.assign(Error('unavailable'),{status:500});
      const initial=openCard('c1',{quiet:true});
      const page=openCard('c1',{follow:false,join:true});
      const joinedCount=requests.length;
      let second, pageResult, oldResult;
      if(mode==='refresh'||mode==='refresh-fails'){
        second=openCard('c1',{quiet:true});
        if(mode==='refresh-fails')requests[1].reject(fail());else requests[1].resolve(reply('fresh'));
        await second; text='user edit'; requests[0].resolve(reply('old'));
        oldResult=await initial;pageResult=await page;
      }else if(mode==='retry'){
        requests[0].reject(fail());await initial;const failed=await page;
        if(failed)throw Error('failed read claimed success');
        second=openCard('c1',{follow:false,join:true});requests[1].resolve(reply('retry'));
        pageResult=await second;
      }else if(mode==='closed'){
        closeCard();requests[0].resolve(reply('old'));await initial;pageResult=await page;
      }else{
        requests[0].resolve(reply('first'));await initial;text='user edit';
        if(requests[1])requests[1].resolve(reply('late duplicate'));
        pageResult=await page;
      }
      console.log(JSON.stringify({joinedCount,requests:requests.length,paints,text,routes,
        result:pageResult?.title??null,old:oldResult?.title??null}));
    """.replace("MODE", json.dumps(mode)).replace("FUNCTIONS", functions)
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    out = json.loads(got.stdout)
    assert out["joinedCount"] == 1 and out["routes"] == 0
    assert out["old"] is None
    if mode == "echo":
        assert (out["requests"], out["paints"], out["text"], out["result"]) == (1, 1, "user edit", "first")
    elif mode == "refresh":
        assert (out["requests"], out["paints"], out["text"], out["result"]) == (2, 1, "user edit", "fresh")
    elif mode == "refresh-fails":
        assert out["requests"] == 2 and out["paints"] == 0 and out["result"] is None
    elif mode == "retry":
        assert (out["requests"], out["paints"], out["result"]) == (2, 1, "retry")
    else:
        assert out["paints"] == 0 and out["result"] is None


@needs_node
def test_a_destroyed_drawers_delayed_close_never_follows_over_its_replacement():
    source = (JS / "boardsView.js").read_text()
    start = source.index("  drawer.addEventListener('close',")
    listener = source[start:source.index("  drawer.addEventListener('click',", start)]
    script = r"""
      let dead=true, openCardId='old-card', pendingSilentCloses=0, cardRequest=0, cardRead=null;
      let hash='#/boards/replacement'; const _route=()=>hash='#/boards/old';let onClose;
      const drawer={addEventListener(_type,fn){onClose=fn;}};
      LISTENER
      onClose();console.log(JSON.stringify({hash}));
    """.replace("LISTENER", listener)
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == {"hash": "#/boards/replacement"}


@needs_node
@pytest.mark.parametrize("seat", ["page", "apollo"])
def test_a_cross_board_card_read_uses_the_real_loader_without_superseding_itself(seat):
    source = (JS / "boardsView.js").read_text()
    start = source.index("  async function load(")
    load = source[start:source.index("  async function reload(", start)]
    start = source.index("  async function openCard(")
    cards = source[start:source.index("  /** Pending intent", start)]
    script = r"""
      let dead=false, openCardId='', card=null, view={id:'old'}, cardRequest=0, cardRead=null;
      let lastSig='', paints=0, cardReads=0, routes=0, text='previous card';
      const seat=SEAT, status={textContent:''}, boards=[{id:'old',key:'OLD'},{id:'new',key:'NEW'}];
      const toast=()=>{}, drawNone=()=>{}, drawHead=()=>{}, drawLanes=()=>{}, watch=()=>{}, readBoards=async()=>boards;
      const _fail=()=>{}, _route=()=>routes++, drawCard=()=>{paints++;text=card.title;};
      const root={querySelectorAll:()=>[],querySelector:()=>null}, CSS={escape:s=>s};
      const drawer={open:true,showModal(){this.open=true;},setAttribute(){this.open=true;},close(){this.open=false;}};
      const closeCard=()=>{openCardId='';cardRequest++;cardRead=null;drawer.close();};
      const api=async path=>{
        if(path.includes('/cards/')){cardReads++;if(cardReads>1)throw Object.assign(Error('redundant refresh failed'),{status:500});
          return {id:'c1',title:'requested card',board:{id:'new'}};}
        if(path==='/api/boards/new')return {id:'new'};
        throw Error('unexpected path '+path);
      };
      LOAD
      CARDS
      const got=await openCard('c1');
      console.log(JSON.stringify({success:got?.id,paints,cardReads,routes,text,board:view.id}));
    """.replace("SEAT", json.dumps(seat)).replace("LOAD", load).replace("CARDS", cards)
    got = subprocess.run(["node", "--input-type=module", "-e", script], cwd=ROOT,
                         capture_output=True, text=True, timeout=60)
    assert got.returncode == 0, got.stderr
    assert json.loads(got.stdout) == {"success": "c1", "paints": 1, "cardReads": 1,
                                     "routes": 2, "text": "requested card", "board": "new"}
