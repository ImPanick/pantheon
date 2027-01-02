# SPDX-License-Identifier: AGPL-3.0-or-later
"""`D-2026-10-07-02` §1 in the browser — the model menu, the composer and
Settings offer only what answered, and say so where something did not.

The owner, 2026-10-07: *"Pantheon will only ever show models successfully
enumerated."* and *"Started a chat with no model fails clearly, and states
why."*

Measured on `fcd559e` (the base):

  * an endpoint that was not answering kept its models in the menu, dimmed and
    clickable ("Click to try anyway") — `P23-04`'s CHAT-M-23 mark — and picking
    one failed in 0.2 s; there was no Retry;
  * a saved default the endpoint no longer listed opened the composer on it
    from the page's own copy (`pantheon-default-chat-cache`), and the boot
    check that found no default left that copy in place;
  * a refused send drew the raw body (`{"detail": …}`); with no model the
    composer said "No model yet." even to a member, whose door it is not;
  * Settings' model selects showed their first option when the saved model was
    not listed, as if that were the setting.

Driven (`Law 20`): each function cut out of the shipped module with the shared
extractor (`tests/helpers/js_source.js_definition`) and run in node against the
DOM shim (`tests/test_tool_effect_surfaces_js.py`).

`B2022` (ported from Odysseus `8532f460`, #6949): a new chat that had opened on
the first listed model, the page's stand-in when the default-chat read failed
or named no model at load, kept it after the configured default became known.
The default resolver returned for any pending chat that had a model, the
stand-in included, so the repaint that called it to replace the stand-in did
nothing; and when the page already held the default, that repaint painted its
own older model over the one the resolver had just put in.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest

from tests.helpers.js_source import js_definition
from tests.helpers.source_text import blank_text
from test_tool_effect_surfaces_js import _make_sandbox, _run

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_SHIM = r"""
import { installDom, Node } from './dom.js';
export const document = installDom();
export { Node };
globalThis.window = globalThis;
globalThis.CustomEvent = class CustomEvent { constructor(type, init) { this.type = type; this.detail = (init || {}).detail; } };
globalThis.__events = [];
globalThis.dispatchEvent = (e) => { globalThis.__events.push({ type: e.type, detail: e.detail }); return true; };
document.dispatchEvent = (e) => { globalThis.__events.push({ type: e.type, detail: e.detail }); return true; };
const store = {};
globalThis.localStorage = {
  getItem: (k) => (k in store ? store[k] : null),
  setItem: (k, v) => { store[k] = String(v); },
  removeItem: (k) => { delete store[k]; },
};
"""

_PRE = "import { document, Node } from './shim.js';\n"


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("modelmenu"), JS / "chatStreamErrors.js", _SHIM, {})


def _cut(path: Path, anchor: str) -> str:
    src = path.read_text(encoding="utf-8")
    code = blank_text(src, "js")
    assert code.count(anchor) == 1, anchor
    return js_definition(src, code.index(anchor)).replace("export function", "function", 1) \
        .replace("export async function", "async function", 1)


def _picker(anchor: str) -> str:
    return _cut(JS / "modelPicker.js", anchor)


# A node's words, its children's joined with `|` so a line and its button
# read as two things.
_TEXT = "(function t(n){ return n.childNodes.length ? n.childNodes.map(t).join('|') : (n.textContent || ''); })"

_ITEMS = """[
  { endpoint_id: 'live', endpoint_name: 'Office LLM', url: 'http://10.0.0.5:8000/v1/chat/completions',
    models: ['alpha-7b'], models_display: ['alpha-7b'], category: 'local' },
  { endpoint_id: 'gone', endpoint_name: 'Old box', url: 'http://10.0.0.6:8000/v1/chat/completions',
    models: [], offline: true, down_line: 'Old box is loading its model.', category: 'local' },
  { endpoint_id: 'probe', endpoint_name: 'GPU box', url: 'http://10.0.0.7:8000/v1/chat/completions',
    models: ['qwen-32b'], category: 'local' },
  { endpoint_id: 'sent', endpoint_name: 'Lab', url: 'http://10.0.0.8:8000/v1/chat/completions',
    models: ['lab-model'], category: 'local' },
]"""


def _read_picker_script(body: str) -> str:
    return """
        let _localProbe = { probe: { alive: false, error: 'connection refused' } };
        const _unansweredBases = new Set(['http://10.0.0.8:8000/v1']);
        const sortModelObjects = (x) => x;
        let items = %s;
        globalThis.window.modelsModule = {
          getCachedItems: () => items,
          refreshModels: async (force, opts) => { globalThis.__refreshed = { force, opts }; items = items.map((i) => i.endpoint_id === 'gone' ? { ...i, offline: false, models: ['back-model'], models_display: ['back-model'] } : i); },
        };
        %s
        %s
        %s
    """ % (_ITEMS, _picker("function _unansweredFor("), _picker("function _readPicker("), body)


def test_an_endpoint_that_is_not_answering_is_one_line_and_none_of_its_names(sandbox):
    out = _run(sandbox, _PRE, _read_picker_script("""
        const { models, down } = _readPicker();
        console.log(JSON.stringify({ models: models.map((m) => m.mid), down: down.map((d) => [d.endpointId, d.line]) }));
    """))
    assert out["models"] == ["alpha-7b"], "a model of an endpoint that is not answering was offered"
    assert out["down"] == [
        ["gone", "Old box is loading its model."],      # the server's line
        ["probe", "GPU box isn't answering."],           # its probe failed
        ["sent", "Lab isn't answering."],                # a send to it went unanswered
    ]


def test_the_menu_draws_each_line_with_retry_and_retry_asks_that_endpoint(sandbox):
    out = _run(sandbox, _PRE, _read_picker_script("""
        const menu = document.createElement('div');
        const listEl = document.createElement('div');
        const search = document.createElement('input');
        const searchRow = document.createElement('div');
        const BROWSE_ALL_LIMIT = 12, RECENT_MAX = 5;
        const _pickerModelKey = (m) => `${m.endpointId}::${m.mid}`;
        const _loadFavorites = () => [];
        const _loadRecent = () => [];
        const providerLogo = () => '';
        const _openPickerShortcut = () => {};
        let picked = null; const _pick = (m) => { picked = m.mid; };
        let updated = 0; const updateModelPicker = () => { updated += 1; };
        %s
        %s
        _populate('');
        const downRows = listEl.childNodes.filter((n) => n.className === 'model-switch-down');
        const modelRows = listEl.childNodes.filter((n) => n.className === 'model-switch-item');
        const before = { down: downRows.map(%s), models: modelRows.length, placeholder: search.placeholder };
        const retry = downRows[0].childNodes.find((n) => n.className === 'model-switch-down-retry');
        retry.listeners.click[0]({ stopPropagation() {} });
        await new Promise((r) => setTimeout(r, 0));
        const after = listEl.childNodes.filter((n) => n.className === 'model-switch-item').map(%s);
        console.log(JSON.stringify({ before, refreshed: globalThis.__refreshed, after, updated }));
    """ % (_picker("function _populate("), _picker("async function _retryEndpoint("), _TEXT, _TEXT)))
    assert out["before"]["down"] == [
        "Old box is loading its model.|Retry", "GPU box isn't answering.|Retry", "Lab isn't answering.|Retry"]
    assert out["before"]["models"] == 1 and out["before"]["placeholder"] == "Search models…"
    assert out["refreshed"] == {"force": True, "opts": {"retry": "gone"}}
    assert any(r.startswith("back-model") for r in out["after"]), out["after"]
    assert out["updated"] == 1


def test_with_every_endpoint_down_the_menu_says_so_and_offers_no_door_to_add(sandbox):
    out = _run(sandbox, _PRE, """
        let _localProbe = {};
        const _unansweredBases = new Set();
        const sortModelObjects = (x) => x;
        const items = [{ endpoint_id: 'gone', endpoint_name: 'Old box', url: 'u', models: [], offline: true,
                         down_line: "Old box isn't answering." }];
        globalThis.window.modelsModule = { getCachedItems: () => items };
        const menu = document.createElement('div'), listEl = document.createElement('div');
        const search = document.createElement('input'), searchRow = document.createElement('div');
        const BROWSE_ALL_LIMIT = 12, RECENT_MAX = 5;
        const _pickerModelKey = (m) => m.mid, _loadFavorites = () => [], _loadRecent = () => [];
        const providerLogo = () => '', _openPickerShortcut = () => {}, _pick = () => {};
        %s
        %s
        %s
        _populate('');
        console.log(JSON.stringify({ rows: listEl.childNodes.map((n) => n.className), placeholder: search.placeholder }));
    """ % (_picker("function _unansweredFor("), _picker("function _readPicker("), _picker("function _populate(")))
    assert out == {"rows": ["model-switch-down"], "placeholder": "No model answering"}


def test_a_member_with_no_models_is_told_who_adds_them(sandbox):
    out = _run(sandbox, _PRE, """
        const viewerRunsInstance = () => false;
        globalThis.window._isAdmin = false;
        let _localProbe = {};
        const _unansweredBases = new Set();
        const sortModelObjects = (x) => x;
        globalThis.window.modelsModule = { getCachedItems: () => [] };
        const menu = document.createElement('div'), listEl = document.createElement('div');
        const search = document.createElement('input'), searchRow = document.createElement('div');
        const _openPickerShortcut = () => {};
        %s
        %s
        %s
        _populate('');
        console.log(JSON.stringify({ rows: listEl.childNodes.map((n) => [n.className, n.textContent]) }));
    """ % (_picker("function _unansweredFor("), _picker("function _readPicker("), _picker("function _populate(")))
    assert out["rows"] == [["model-switch-empty", "An admin adds models in Settings → Added Models."]]


# ── the saved default ───────────────────────────────────────────────────────

def _update_script(items: str, body: str) -> str:
    return """
        const label = document.createElement('span'); label.id = 'model-picker-label'; document.body.appendChild(label);
        const wrap = document.createElement('div'); wrap.id = 'model-picker-wrap'; document.body.appendChild(wrap);
        let pending = null; let ensured = 0;
        const _deps = { getCurrentSessionId: () => null, getSessions: () => [],
                        getPendingChat: () => pending, setPendingChat: (v) => { pending = v; } };
        let _autoSelectingDefault = false;
        const providerLogo = () => '';
        const _ensureDefaultPendingChat = () => { ensured += 1; };
        globalThis.window.modelsModule = { getCachedItems: () => %s };
        %s
        %s
        %s
        %s
        %s
    """ % (items, _picker("function _modelExists("), _picker("function _notListedReason("),
           _picker("function _forgetDefaultChat("), _picker("function updateModelPicker("), body)


def test_a_cached_default_the_loaded_list_does_not_offer_is_not_used(sandbox):
    out = _run(sandbox, _PRE, _update_script(
        "[{ endpoint_id: 'office', endpoint_name: 'Office LLM', url: 'http://h/v1/chat/completions',"
        " models: ['alpha-7b'] }]", """
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(
          { endpoint_id: 'office', endpoint_url: 'http://h/v1/chat/completions', model: 'gone-70b' }));
        updateModelPicker();
        console.log(JSON.stringify({ label: label.textContent, title: label.title, pending, ensured,
          cache: localStorage.getItem('pantheon-default-chat-cache') }));
    """))
    assert out["label"] == "Select model" and out["pending"] is None
    assert out["title"] == "gone-70b isn't listed by Office LLM now. Pick another from the model menu."
    assert out["cache"] is None, "the page kept a default nothing lists"
    assert out["ensured"] == 0, "it went looking for another model in the default's place"


def test_a_cached_default_on_an_endpoint_that_is_not_answering_says_the_endpoints_line(sandbox):
    """The tooltip says what the send says — the endpoint's line — not that
    the model "isn't answering" (driven on 8751: the two disagreed)."""
    out = _run(sandbox, _PRE, _update_script(
        "[{ endpoint_id: 'demo', endpoint_name: 'Demo model', url: 'http://d/v1/chat/completions',"
        " models: [], offline: true, down_line: 'Demo model isn\\'t answering.' },"
        " { endpoint_id: 'office', endpoint_name: 'Office LLM', url: 'http://h/v1/chat/completions',"
        " models: ['alpha-7b'] }]", """
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(
          { endpoint_id: 'demo', endpoint_url: 'http://d/v1/chat/completions', model: 'scripted-demo' }));
        updateModelPicker();
        console.log(JSON.stringify({ label: label.textContent, title: label.title, pending }));
    """))
    assert out["label"] == "Select model" and out["pending"] is None
    assert out["title"] == "Demo model isn't answering. Pick another from the model menu."


def test_a_cached_default_that_is_listed_is_used(sandbox):
    out = _run(sandbox, _PRE, _update_script(
        "[{ endpoint_id: 'office', url: 'http://h/v1/chat/completions', models: ['alpha-7b'] }]", """
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(
          { endpoint_id: 'office', endpoint_url: 'http://h/v1/chat/completions', model: 'alpha-7b' }));
        updateModelPicker();
        console.log(JSON.stringify({ label: label.textContent, pending }));
    """))
    assert out["label"] == "alpha-7b" and out["pending"]["source"] == "default"


@pytest.mark.parametrize("items, expected", [
    ("[{ endpoint_id: 'demo', endpoint_name: 'Demo model', url: 'http://d/v1/chat/completions',"
     " models: [], offline: true, down_line: 'Demo model isn\\'t answering.' },"
     " { endpoint_id: 'office', endpoint_name: 'Office LLM', url: 'http://h/v1/chat/completions',"
     " models: ['alpha-7b'] }]",
     "Demo model isn't answering. Pick another from the model menu."),
    ("[{ endpoint_id: 'demo', endpoint_name: 'Demo model', url: 'http://d/v1/chat/completions',"
     " models: ['other-3b'] }]",
     "scripted-demo isn't listed by Demo model now. Pick another from the model menu."),
])
def test_a_default_already_chosen_that_the_list_stops_offering_says_why(sandbox, items, expected):
    """The composer opened on the saved default (a pending chat, `source:
    'default'`) and the model list that loads next does not offer it: it is
    dropped, nothing is put in its place, and the label's tooltip says why in
    the server's words — the endpoint's line, or that it no longer lists the
    model. (Closes the mutation survivor "pending-default path keeps the old
    words": only the page's cached copy was driven before.)"""
    out = _run(sandbox, _PRE, _update_script(items, """
        pending = { url: 'http://d/v1/chat/completions', modelId: 'scripted-demo', endpointId: 'demo', source: 'default' };
        updateModelPicker();
        console.log(JSON.stringify({ label: label.textContent, title: label.title, pending, ensured,
          reason: globalThis.window.__pantheonDefaultChatReason }));
    """))
    assert out["label"] == "Select model" and out["pending"] is None
    assert out["title"] == expected and out["reason"] == expected
    assert out["ensured"] == 0, "it went looking for another model in the default's place"


def test_the_boot_check_drops_the_pages_copy_when_the_server_says_the_default_is_not_listed(sandbox):
    out = _run(sandbox, _PRE, """
        let _defaultChat = null;
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify({ endpoint_url: 'u', model: 'gone-70b' }));
        globalThis.window.__pantheonDefaultChat = { endpoint_url: 'u', model: 'gone-70b' };
        globalThis.fetch = async () => ({ json: async () => ({ endpoint_id: 'office', endpoint_url: '', model: '',
          reason: "Office LLM isn't answering. Pick another from the model menu." }) });
        // `B1228`: app.js reads it through `appConfig.getDefaultChat` (its
        // sharing is `tests/test_app_config_shared_fetch_js.py`'s); here, the
        // one request it makes.
        const getDefaultChat = () => fetch('/api/default-chat').then((r) => r.json());
        %s
        await _refreshDefaultChat();
        console.log(JSON.stringify({ cache: localStorage.getItem('pantheon-default-chat-cache'),
          dc: globalThis.window.__pantheonDefaultChat, reason: globalThis.window.__pantheonDefaultChatReason,
          events: globalThis.__events.map((e) => [e.type, e.detail && e.detail.reason]) }));
    """ % _cut(ROOT / "static" / "app.js", "async function _refreshDefaultChat("))
    assert out["cache"] is None and out["dc"] is None
    assert out["reason"] == "Office LLM isn't answering. Pick another from the model menu."
    assert out["events"] == [["pantheon:default-chat-unusable",
                              "Office LLM isn't answering. Pick another from the model menu."]]


# ── the configured default after a fallback (`B2022`) ───────────────────────

_U = "http://h/v1/chat/completions"
_FALLBACK = {"url": _U, "modelId": "first", "endpointId": "office", "source": "fallback"}
_PREFERRED = {"endpoint_id": "office", "endpoint_url": _U, "model": "preferred"}
_UNLISTED = "preferred isn't listed by Office LLM now. Pick another from the model menu."


def _resolve_script(answer: dict, body: str) -> str:
    """The picker's own default resolver and repaint, cut from the shipped
    module, with the page's default-chat read (`appConfig.getDefaultChat`,
    `B1228`) answering `answer`. The one endpoint lists `first`, the model a
    fallback opens on, and `preferred`, the configured default."""
    return """
        const label = document.createElement('span'); label.id = 'model-picker-label'; document.body.appendChild(label);
        const wrap = document.createElement('div'); wrap.id = 'model-picker-wrap'; document.body.appendChild(wrap);
        const U = %s;
        const fallback = () => (%s);
        let pending = null; let session = null; let reads = 0; let onRead = () => {};
        const _deps = { getCurrentSessionId: () => session, getSessions: () => [],
                        getPendingChat: () => pending, setPendingChat: (v) => { pending = v; } };
        let _autoSelectingDefault = false; let _defaultChatPickInFlight = false; let _defaultPendingSeq = 0;
        const providerLogo = () => '';
        async function getDefaultChat() { reads += 1; onRead(); return %s; }
        globalThis.window.modelsModule = { getCachedItems: () => [
          { endpoint_id: 'office', endpoint_name: 'Office LLM', url: U, models: ['first', 'preferred'] }] };
        const settle = () => new Promise((r) => setTimeout(r, 0));
        %s
        %s
    """ % (json.dumps(_U), json.dumps(_FALLBACK), json.dumps(answer), "\n".join(_picker(anchor) for anchor in (
        "function _modelExists(", "function _firstAvailableModel(",
        "async function _ensureModelCacheForFallback(", "async function _ensureDefaultPendingChat(",
        "function _notListedReason(", "function _forgetDefaultChat(", "function updateModelPicker(",
    )), body)


def test_a_fallback_gives_way_to_the_configured_default_and_nothing_else_does(sandbox):
    """The first listed model, put in by the page when it had no default to
    open on, is a stand-in: once the configured default is known, the default
    takes its place. A model the person picked, a default already in place and
    an open chat are not the resolver's to change, and it does not ask the
    server about them."""
    out = _run(sandbox, _PRE, _resolve_script(_PREFERRED, """
        const out = {};
        for (const start of ['fallback', 'manual', 'default', 'open chat']) {
          reads = 0; session = start === 'open chat' ? 'chat-1' : null;
          pending = { ...fallback(), source: start === 'open chat' ? 'fallback' : start };
          globalThis.window.__pantheonDefaultChat = null;
          await _ensureDefaultPendingChat();
          out[start] = [pending.modelId, pending.source, reads, _defaultChatPickInFlight];
        }
        console.log(JSON.stringify(out));
    """))
    assert out["fallback"] == ["preferred", "default", 1, False], "the fallback kept the configured default out"
    assert out["manual"] == ["first", "manual", 0, False]
    assert out["default"] == ["first", "default", 0, False]
    assert out["open chat"] == ["first", "fallback", 0, False]


def test_a_model_picked_while_the_default_is_read_is_kept(sandbox):
    """The read of the default takes a moment. A model the person picks before
    it answers is theirs: the default that answers late does not replace it."""
    out = _run(sandbox, _PRE, _resolve_script(_PREFERRED, """
        pending = fallback();
        onRead = () => { pending = { url: U, modelId: 'chosen', endpointId: 'office', source: 'manual' }; };
        await _ensureDefaultPendingChat();
        console.log(JSON.stringify({ pending, reads }));
    """))
    assert out["reads"] == 1, "a fallback never asked which model is the configured default"
    assert out["pending"] == {"url": _U, "modelId": "chosen", "endpointId": "office", "source": "manual"}


@pytest.mark.parametrize("held", [True, False], ids=["the page holds the default", "the default is read"])
def test_the_picker_shows_the_default_that_took_the_fallbacks_place(sandbox, held):
    """The repaint that finds a fallback asks for the default. When the page
    already holds it, the answer comes at once and repaints the picker inside
    that repaint, which then painted its own older model over it: the label
    said `first` while the chat would open on `preferred`."""
    out = _run(sandbox, _PRE, _resolve_script(_PREFERRED, """
        if (%s) globalThis.window.__pantheonDefaultChat = { endpoint_url: U, endpoint_id: 'office', model: 'preferred' };
        pending = fallback();
        updateModelPicker();
        await settle();
        console.log(JSON.stringify({ label: label.textContent, title: label.title, pending, reads }));
    """ % ("true" if held else "false")))
    assert out["pending"] == {"url": _U, "modelId": "preferred", "endpointId": "office", "source": "default"}
    assert (out["label"], out["title"]) == ("preferred", "preferred"), "the picker names a model the chat will not use"
    assert out["reads"] == (0 if held else 1)


def test_a_fallback_stays_when_no_default_is_configured(sandbox):
    """The server names no default (`/api/default-chat` answers no model and
    no reason): the fallback is the convenience it was, kept as it is, neither
    cleared nor picked again."""
    out = _run(sandbox, _PRE, _resolve_script(
        {"endpoint_id": "", "endpoint_url": "", "model": "", "reason": ""}, """
        pending = fallback();
        updateModelPicker();
        await settle();
        console.log(JSON.stringify({ pending, reads, label: label.textContent }));
    """))
    assert out["reads"] == 1, "a fallback never asked which model is the configured default"
    assert out["pending"] == _FALLBACK and out["label"] == "first"


def test_a_default_that_is_not_listed_does_not_take_the_fallbacks_place(sandbox):
    """With `D-2026-10-07-02` §1. Asked while a fallback shows, the server says
    the saved default is not listed now: the page keeps the sentence that says
    why and drops its own copy of the default, and neither the default nor
    another model is put in. Whether the fallback already there should go too
    is the owner's call, not this fix's; either is allowed here."""
    out = _run(sandbox, _PRE, _resolve_script(
        {"endpoint_id": "office", "endpoint_url": "", "model": "", "reason": _UNLISTED}, """
        localStorage.setItem('pantheon-default-chat-cache', JSON.stringify(
          { endpoint_id: 'office', endpoint_url: U, model: 'preferred' }));
        pending = fallback();
        updateModelPicker();
        await settle();
        console.log(JSON.stringify({ pending, reads, reason: globalThis.window.__pantheonDefaultChatReason,
          cache: localStorage.getItem('pantheon-default-chat-cache') }));
    """))
    assert out["reads"] == 1, "a fallback never asked which model is the configured default"
    assert out["reason"] == _UNLISTED and out["cache"] is None
    assert out["pending"] in (None, _FALLBACK), "a model was put in the place of a default that is not listed"


# ── the composer ────────────────────────────────────────────────────────────

def _say(body: str) -> str:
    return """
        const box = document.createElement('div'); box.id = 'chat-history'; document.body.appendChild(box);
        const add = document.createElement('button'); add.id = 'model-picker-add-models-btn'; document.body.appendChild(add);
        const btn = document.createElement('button'); btn.id = 'model-picker-btn'; document.body.appendChild(btn);
        let opened = []; add.click = () => opened.push('add'); btn.click = () => opened.push('menu');
        const hideWelcomeScreen = () => {};
        const uiModule = { scrollHistory() {} };
        %s
        %s
    """ % (_cut(JS / "chat.js", "export function _sayNoModel("), body)


def test_a_default_that_is_not_listed_says_why_and_opens_the_menu(sandbox):
    out = _run(sandbox, _PRE, _say("""
        _sayNoModel(document, { reason: "Office LLM isn't answering. Pick another from the model menu." });
        const note = box.querySelector('.no-model-note');
        note.querySelector('.no-model-add').listeners.click[0]();
        console.log(JSON.stringify({ text: %s(note), opened }));
    """ % _TEXT))
    assert out["text"] == "Office LLM isn't answering. Pick another from the model menu.|Pick a model"
    assert out["opened"] == ["menu"]


def test_pick_a_model_leaves_the_menu_open(sandbox):
    """Driven on 8751 (Chromium, 1440 and 390): *Pick a model* removed the
    note and nothing opened. The press opened the menu, then went on up to the
    document, where the picker's outside-click closer (`modelPicker.js`
    `_initModelPickerDropdown`: a click outside `#model-picker-wrap` closes an
    open menu) shut it again. Modelled here: the press's event reaches that
    closer unless the note's handler stops it."""
    out = _run(sandbox, _PRE, _say("""
        let menuOpen = false;
        btn.click = () => { menuOpen = true; };
        const outsideClickCloses = () => { menuOpen = false; };
        _sayNoModel(document, { reason: "Office LLM isn't answering. Pick another from the model menu." });
        const ev = { stopped: false, stopPropagation() { this.stopped = true; } };
        box.querySelector('.no-model-add').listeners.click[0](ev);
        if (!ev.stopped) outsideClickCloses();   // it bubbled on to the document
        console.log(JSON.stringify({ menuOpen, note: !!box.querySelector('.no-model-note') }));
    """))
    assert out == {"menuOpen": True, "note": False}


def _pick_script(body: str) -> str:
    return """
        globalThis.Event = class Event { constructor(type, init) { this.type = type; this.bubbles = !!(init || {}).bubbles; } };
        globalThis.window.innerWidth = 1440;
        const ta = document.createElement('textarea'); ta.id = 'message'; ta.value = ''; document.body.appendChild(ta);
        const inputs = []; ta.addEventListener('input', () => inputs.push(ta.value));
        let pending = null; let created = [];
        // The real `createDirectChat` empties the box when it shows the
        // welcome again after the note hid it (`chatRenderer.showWelcomeScreen`).
        const _deps = { getCurrentSessionId: () => null, getSessions: () => [], getPendingChat: () => pending,
                        setPendingChat: (v) => { pending = v; },
                        createDirectChat: async (url, mid, ep) => { created.push(mid); ta.value = ''; } };
        let _defaultPendingSeq = 0;
        const API_BASE = '';
        const _pushRecent = () => {}; const _pickerModelKey = (m) => m.mid; const _close = () => {};
        const updateModelPicker = () => {};
        const uiModule = { showToast() {}, showError(e) { throw new Error(e); } };
        %s
        %s
    """ % (_picker("async function _pick("), body)


def test_picking_a_model_keeps_the_message_a_refused_send_kept(sandbox):
    """Driven on 8751: refused for want of a model, *Pick a model*, alpha-7b —
    and the message box was empty; Enter sent nothing. The note had hidden the
    welcome, and the new chat's welcome cleared the box as a stale draft."""
    out = _run(sandbox, _PRE, _pick_script("""
        ta.value = 'Say hello, and tell me the backup status';
        globalThis.window.__pantheonComposerUserEdited = true;
        await _pick({ mid: 'alpha-7b', url: 'http://h/v1/chat/completions', endpointId: 'office', display: 'alpha-7b' });
        console.log(JSON.stringify({ value: ta.value, inputs, created }));
    """))
    assert out["created"] == ["alpha-7b"]
    assert out["value"] == "Say hello, and tell me the backup status"
    assert out["inputs"] == ["Say hello, and tell me the backup status"], "the send button and the box's height were not told"


def test_picking_a_model_with_an_untouched_box_leaves_it_empty(sandbox):
    """Only what the person typed comes back: a box nobody edited (a restored
    draft from another chat, issue #1343's case) is left to the new chat's rule."""
    out = _run(sandbox, _PRE, _pick_script("""
        ta.value = 'left over';
        globalThis.window.__pantheonComposerUserEdited = false;
        await _pick({ mid: 'alpha-7b', url: 'http://h/v1/chat/completions', endpointId: 'office', display: 'alpha-7b' });
        console.log(JSON.stringify({ value: ta.value, inputs }));
    """))
    assert out == {"value": "", "inputs": []}


def _refused_send(status: int, detail: str) -> str:
    """The live send's refused-response arm (`handleChatSubmit`'s `if
    (!res.ok)` after its `/api/chat_stream` POST — not `resumeStream`'s look-
    alike), cut out whole and run with the shipped `readRefusal` (C-ERR)."""
    src = (JS / "chat.js").read_text(encoding="utf-8")
    code = blank_text(src, "js")
    start = code.index("export async function handleChatSubmit(")
    handler = js_definition(src, start)
    hcode = code[start:start + len(handler)]
    post = hcode.index("/api/chat_stream`")
    arm = js_definition(handler, hcode.index("if (!res.ok) {", post))
    refusal = (JS / "workbench" / "refusal.js").read_text(encoding="utf-8")
    refusal_fns = "\n".join(js_definition(refusal, refusal.index(h)).replace("export ", "", 1)
                            for h in ("export function refusalText(", "export async function readRefusal("))
    return """
        const said = []; const switched = [];
        const res = { ok: false, status: %d, headers: { get: () => 'application/json' },
                      json: async () => ({ detail: %s }), text: async () => JSON.stringify({ detail: %s }),
                      clone() { return this; } };
        const holder = { querySelector: () => ({}), remove() {} };
        const clearResponseTimeout = () => {};
        const sessionModule = { getSessions: () => [], getCurrentSessionId: () => null, loadSessions: async () => {} };
        globalThis.window.dispatchEvent = () => true;
        const agentBtn = { classList: { remove: () => switched.push('agent off'), add() {} }, closest: () => null };
        const chatBtn = { classList: { add: () => switched.push('chat on'), remove() {} } };
        document.getElementById = (id) => (id === 'mode-agent-btn' ? agentBtn : id === 'mode-chat-btn' ? chatBtn : null);
        const Storage = { KEYS: { TOGGLES: 't' }, getJSON: () => ({}), setJSON() {} };
        const typewriterInto = (_el, text) => said.push(text);
        const _sayRefused = (_doc, text) => said.push(text);   // `B1268`: the note a refusal is now
        const enableResearchBtn = () => {};
        %s
        async function run() { %s }
        await run();
        console.log(JSON.stringify({ said, switched }));
    """ % (status, json.dumps(detail), json.dumps(detail), refusal_fns, arm)


@pytest.mark.parametrize("status, detail", [
    (409, "qwen3-tool isn't listed by Office LLM now. Pick another from the model menu."),
    (503, "vllm-auto isn't answering. Pick another from the model menu."),
])
def test_a_refusal_naming_a_tool_or_auto_model_keeps_its_why(sandbox, status, detail):
    """The live send's old guess — any error holding "tool" or "auto" is a
    model that cannot take agent tools, so switch to Chat — swapped a model
    refusal's sentence for "This model doesn't support agent tools" and
    flipped the mode, whenever the model's or endpoint's name held either
    word."""
    out = _run(sandbox, _PRE, _refused_send(status, detail))
    assert out == {"said": [detail], "switched": []}


def test_a_tool_error_from_the_model_still_switches_to_chat(sandbox):
    """The guess stays for what it was for: a server that refuses tool calls."""
    out = _run(sandbox, _PRE, _refused_send(
        400, '"auto" tool choice requires --enable-auto-tool-choice and --tool-call-parser to be set'))
    assert out["said"] == ["This model doesn't support agent tools — switched to Chat mode. Try again."]
    assert out["switched"] == ["agent off", "chat on"]


def test_with_no_model_a_member_is_told_who_adds_one_and_given_no_door(sandbox):
    out = _run(sandbox, _PRE, _say("""
        globalThis.window._isAdmin = false;
        _sayNoModel(document);
        const note = box.querySelector('.no-model-note');
        console.log(JSON.stringify({ text: %s(note), buttons: note.querySelectorAll('.no-model-add').length }));
    """ % _TEXT))
    assert out == {"text": "No model yet. An admin adds models in Settings → Added Models.", "buttons": 0}


def test_with_no_model_an_admin_still_gets_the_door(sandbox):
    out = _run(sandbox, _PRE, _say("""
        globalThis.window._isAdmin = true;
        _sayNoModel(document);
        const note = box.querySelector('.no-model-note');
        note.querySelector('.no-model-add').listeners.click[0]();
        console.log(JSON.stringify({ text: %s(note), opened }));
    """ % _TEXT))
    assert out == {"text": "No model yet.|Add a model", "opened": ["add"]}


# ── Settings ────────────────────────────────────────────────────────────────

_SELECT = """
    function makeSelect(id) {
      const options = [];
      const sel = { id, options, _value: '',
        appendChild(o) { options.push(o); if (!this._value && !options.some((x) => x.value === '')) this._value = options[0].value; return o; },
        remove(i) { options.splice(i, 1); },
        get value() { return this._value; },
        set value(v) { this._value = options.some((o) => o.value === v) ? v : (options[0] ? options[0].value : ''); },
      };
      return sel;
    }
    globalThis.document.getElementById = () => null;
    const sortModelIds = (x) => x;
"""


def test_a_saved_model_that_is_not_listed_is_shown_as_such_where_it_is_set(sandbox):
    settings = JS / "settings.js"
    out = _run(sandbox, _PRE, _SELECT + """
        %s
        %s
        %s
        const sel = makeSelect('set-defaultModelSelect');
        _fillModelSelect(sel, ['alpha-7b', 'beta-13b'], 'gone-70b', false);
        const listed = makeSelect('set-taskModel');
        _fillModelSelect(listed, ['alpha-7b', 'beta-13b'], 'beta-13b', false);
        console.log(JSON.stringify({
          value: sel.value, labels: sel.options.map((o) => o.textContent),
          listedValue: listed.value, listedLabels: listed.options.map((o) => o.textContent) }));
    """ % (_cut(settings, "function _syncModelLogo("), _cut(settings, "function _appendUnlistedOption("),
           _cut(settings, "function _fillModelSelect(")))
    assert out["value"] == "gone-70b", "the select fell to another model and looked like the setting"
    assert out["labels"] == ["alpha-7b", "beta-13b", "gone-70b (not listed now)"]
    assert out["listedValue"] == "beta-13b" and out["listedLabels"] == ["alpha-7b", "beta-13b"]


def test_retry_asks_the_server_to_list_that_endpoint_now(sandbox):
    """`models.js` `refreshModels(true, { retry })` is `GET /api/models?retry=<id>`,
    and the answer replaces the cached list."""
    out = _run(sandbox, _PRE, """
        let API_BASE = '', _cachedItems = [{ endpoint_id: 'gone', offline: true, models: [] }];
        let _lastFetchTime = 0, _fetchInflight = null, _fetchSeq = 0;
        const _FETCH_CACHE_TTL = 30000;
        const asked = [];
        globalThis.fetch = async (url) => { asked.push(url);
          return { ok: true, json: async () => ({ items: [{ endpoint_id: 'gone', models: ['back-model'] }] }) }; };
        %s
        await refreshModels(true, { retry: 'gone' });
        console.log(JSON.stringify({ asked, items: _cachedItems }));
    """ % _cut(JS / "models.js", "export async function refreshModels("))
    assert out["asked"] == ["/api/models?retry=gone"]
    assert out["items"] == [{"endpoint_id": "gone", "models": ["back-model"]}]
