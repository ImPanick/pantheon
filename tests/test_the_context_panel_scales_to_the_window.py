# SPDX-License-Identifier: AGPL-3.0-or-later
"""2026-12-06 — the context panel follows the model's whole window, and its
numbers add up.

**What was wrong**, as the owner photographed it on a 1M-context model
(qwen4-35b-a3b-balanced, Agent mode): *"~10.9K / 200K tokens · The agent keeps
200K of the model's 1M"*, *"5.5% full"* over rows of 1.7% + 0.9% + 1.4% + 1.4%
(5.4%) and *"Free space 189K · 95%"* — 100.5% in all. His words: *"It should
scale with the context instead of hard capping at 200k."*

  * The 200K was `agent_input_token_hard_max`, a shipped ceiling on the auto
    budget. It is 0 now (no ceiling): the budget is 85% of the proven window,
    so 1M gives 850K, and a ceiling an operator set still holds
    (`tests/test_context_budget.py` drives `agent_input_budget`).
  * Each share was rounded on its own. `contextUsage.panelShares` rounds them
    together, in tenths of a percent, so the rows add up to the header and the
    whole panel to 100%.
  * The attachment allowance was read once at start-up, before a chat was
    current, so it said "Pantheon's shipped default: 24,000 characters". The
    panel asks again for this chat when it opens.
"""

import re
import shutil
from pathlib import Path

import pytest

from src.context_budget import DEFAULT_HEADROOM, compute_input_token_budget
from test_tool_effect_surfaces_js import _make_sandbox, _run  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"
CONTEXT_USAGE = JS / "contextUsage.js"

node = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

_SHIM = r"""
import { installDom, Node } from './dom.js';
export const document = installDom();
export { Node };
export function read(panel) {
  const text = (n, sel) => { const x = n.querySelector(sel); return x ? x.textContent : null; };
  return {
    pct: text(panel, '.ctx-usage-pct'),
    sub: text(panel, '.ctx-usage-sub'),
    note: text(panel, '.ctx-usage-budget'),
    rows: panel.querySelectorAll('.ctx-usage-cat').map((r) => ({
      key: r.dataset.key || 'free',
      tokens: text(r, '.ctx-usage-cat-tokens'),
      share: text(r, '.ctx-usage-cat-share'),
    })),
  };
}
"""
_PREAMBLE = "import { document, read } from './shim.js';\nconst cu = await import('./contextUsage.js');\n"

# The photographed chat: four measured parts, 10,900 tokens between them.
_PARTS = [
    {"key": "system", "label": "System prompt", "tokens": 3456, "measured": True},
    {"key": "tools", "label": "Tool definitions", "tokens": 1880, "count": 8, "measured": True},
    {"key": "retrieved", "label": "Retrieved context", "tokens": 2790, "measured": True},
    {"key": "conversation", "label": "Chat", "tokens": 2774, "measured": True},
]
_USED = sum(p["tokens"] for p in _PARTS)
MODEL_WINDOW = 1_000_000


def _payload(window):
    pct = round(_USED / window * 100, 1)
    return {
        "model": "qwen4-35b-a3b-balanced", "mode": "agent", "window_known": True,
        "context_length": MODEL_WINDOW, "window_tokens": window, "agent_budget": window,
        "used_tokens": _USED, "context_percent": pct, "messages": 7,
        "auto_compact_threshold": 85,
        "breakdown": {"categories": _PARTS, "total_tokens": _USED, "used_tokens": _USED,
                      "context_percent": pct, "source": "last_request", "uncounted": []},
    }


@pytest.fixture(scope="module")
def sandbox(tmp_path_factory):
    return _make_sandbox(tmp_path_factory.mktemp("ctxscale"), CONTEXT_USAGE, _SHIM, {})


def _panel(sandbox, data):
    import json
    return _run(sandbox, _PREAMBLE, """
        const panel = cu.buildUsagePanel(document, %s, {});
        console.log(JSON.stringify(read(panel)));
    """ % json.dumps(data))


def _pct(text):
    if text.startswith("<"):
        return 0.0
    return float(text.rstrip("%"))


def test_the_window_the_panel_is_drawn_against_is_the_models_share():
    # Before: min(850K, 200K) = 200K. After: 850K.
    assert compute_input_token_budget(6000, MODEL_WINDOW, explicit=False) == int(MODEL_WINDOW * DEFAULT_HEADROOM)


@node
def test_a_1m_model_is_drawn_against_850k_not_200k(sandbox):
    window = compute_input_token_budget(6000, MODEL_WINDOW, explicit=False)
    out = _panel(sandbox, _payload(window))
    assert out["sub"] == "~10.9K / 850K tokens", out["sub"]
    assert out["note"] == "The agent keeps 850K of the model's 1M.", out["note"]
    free = next(r for r in out["rows"] if r["key"] == "free")
    assert free["tokens"] == "839K", free


@node
@pytest.mark.parametrize("window", [200_000, 850_000, 128_000, 8_000])
def test_the_rows_add_up_to_the_header_and_the_panel_to_100(sandbox, window):
    out = _panel(sandbox, _payload(window))
    header = _pct(out["pct"].replace(" full", ""))
    rows = [r for r in out["rows"] if r["key"] != "free"]
    free = next(r for r in out["rows"] if r["key"] == "free")
    named = round(sum(_pct(r["share"]) for r in rows), 1)
    assert named == header, (out["pct"], [r["share"] for r in rows])
    assert round(named + _pct(free["share"]), 1) == 100.0, (out["pct"], free["share"])
    for r in out["rows"]:
        assert re.fullmatch(r"<0\.1%|\d+\.\d%", r["share"]), r["share"]


@node
def test_the_photographed_numbers_now_add_up(sandbox):
    # Before: 5.5% full, rows 1.7 + 0.9 + 1.4 + 1.4, Free space 95% (100.5%).
    out = _panel(sandbox, _payload(200_000))
    shares = {r["key"]: r["share"] for r in out["rows"]}
    assert out["pct"] == "5.5% full"
    assert shares["free"] == "94.5%"
    assert round(sum(_pct(shares[k]) for k in ("system", "tools", "retrieved", "conversation")), 1) == 5.5


@node
def test_used_tokens_no_row_names_are_not_handed_to_a_row(sandbox):
    # The server's `used` can sit above the rows' sum; the rows do not grow to
    # cover it, and Free space is still the rest of the header.
    out = _run(sandbox, _PREAMBLE, """
        const s = cu.panelShares([{key: 'conversation', tokens: 1000, measured: true}], 2000, 10000, 20);
        console.log(JSON.stringify(s));
    """)
    assert out == {"header": "20.0%", "rows": {"conversation": "10.0%"}, "free": "80.0%"}, out


def test_the_panel_reads_the_allowance_again_when_it_opens():
    chat = (JS / "chat.js").read_text(encoding="utf-8")
    start = chat.index("function _openContextPanel(")
    body = chat[start:chat.index("popup.classList.add('chat-context-popup')", start)]
    assert "refreshContextMeter(" in body
