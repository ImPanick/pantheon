# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2518` — emoji in the chat and its reactions are real emoji, drawn by the
system's own emoji font.

The owner, 2026-12-11: *"elevate the 'Emoji' reactions etc.. Map them to real
emojis. System fonts include them most of the time on modern machines
(including phones) so they should map cleanly."*

**What it was.** Every `\\p{Extended_Pictographic}` character in a reply and
every reaction (👍 ❤️ 😂 🎉 🤔 👎) was swapped for a one-colour OpenMoji line
drawing, masked in the text colour: a 🎉 read as a thin outline the size of a
letter, and the six reactions in the palette as six near-identical squiggles.

**Now.** An emoji is the character itself, in a span that asks for the
platform's colour emoji face (Apple Color Emoji, Segoe UI Emoji, Noto Color
Emoji) at a size that sits with the text. Characters that are text by default
(©, ™, ↔, a ❤ without its emoji selector, anything with U+FE0E) stay plain
text, as every other app shows them. The line drawings are still there for
whoever wants them, as *Line-icon Emojis* in Appearance; *Text-only Emojis*
is unchanged. Code is never touched.
"""
import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.helpers.markdown_harness import harness_import

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _render(markdown, body_class=""):
    script = textwrap.dedent(r"""
        __IMPORT__
        const cls = new Set(process.argv[2] ? [process.argv[2]] : []);
        globalThis.window = { location: { origin: 'http://localhost' }, katex: null };
        globalThis.document = {
          readyState: 'loading', addEventListener() {},
          body: { classList: { contains: (c) => cls.has(c) } },
          createElement() { return { content: { querySelectorAll() { return []; } }, innerHTML: '' }; },
        };
        globalThis.MutationObserver = class { observe() {} };
        const mod = await importMarkdown();
        console.log(JSON.stringify({ html: mod.mdToHtml(process.argv[1]) }));
    """).replace("__IMPORT__", harness_import("importMarkdown"))
    out = subprocess.run(["node", "--input-type=module", "-e", script, markdown, body_class],
                         capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])["html"]


def test_an_emoji_in_a_reply_is_the_real_emoji():
    html = _render("Shipped it 🎉 and the tests pass 👍")
    assert '<span class="emoji-sys">🎉</span>' in html
    assert '<span class="emoji-sys">👍</span>' in html
    assert "/api/emoji/" not in html


def test_a_sequence_stays_one_emoji():
    html = _render("Love it ❤️ and 👩‍💻 and 👍🏽 and 1️⃣")
    for emoji in ("❤️", "👩‍💻", "👍🏽", "1️⃣"):
        assert f'<span class="emoji-sys">{emoji}</span>' in html, emoji


def test_characters_that_are_text_by_default_stay_text():
    html = _render("Brand™ © 2026, a → b ↔ c, I ❤ plain, a star ☆ and ☻︎")
    assert "emoji-sys" not in html and "/api/emoji/" not in html
    assert "™" in html and "©" in html and "↔" in html and "❤" in html


def test_a_shortcode_the_model_wrote_is_the_real_emoji_too():
    assert '<span class="emoji-sys">🎉</span>' in _render("done :tada:")


def test_code_is_never_touched():
    html = _render("`🎉` and\n\n```\nprint('🎉')\n```")
    assert "emoji-sys" not in html


def test_the_line_icons_are_still_there_when_chosen():
    html = _render("Shipped 🎉", body_class="line-emojis")
    assert "--em:url('/api/emoji/1f389.svg')" in html and "emoji-sys" not in html


def test_text_only_emojis_is_unchanged():
    html = _render("Shipped 🎉", body_class="text-emojis")
    assert "🎉" in html and "emoji-sys" not in html and "/api/emoji/" not in html


# ── the wiring: the reactions, the setting, the face ─────────────────────────

def _read(rel):
    return (ROOT / rel).read_text(encoding="utf-8")


def test_reactions_draw_through_the_same_path():
    src = _read("static/js/reactions.js")
    assert "function glyph(emoji) {\n  return svgifyEmoji(" in src
    assert "monochrome line glyphs" not in src


def test_the_emoji_face_is_the_systems_colour_font():
    css = _read("static/style.css")
    rule = css[css.index(".emoji-sys {"):]
    rule = rule[:rule.index("}")]
    for face in ('"Apple Color Emoji"', '"Segoe UI Emoji"', '"Noto Color Emoji"'):
        assert face in rule, face
    assert "font-variant-emoji: emoji" in rule


def test_line_icon_emojis_is_a_setting_off_by_default_and_applied():
    assert 'data-ui-key="line-emojis"' in _read("static/index.html")
    assert "'line-emojis'" in _read("static/js/ui_visibility.js").split("UI_VIS_DEFAULT_OFF")[1].split("\n")[0]
    app = _read("static/app.js")
    assert "classList.toggle('line-emojis'" in app
    assert "restyleEmoji(" in app   # the chat already on screen follows the switch


def _restyle(mode, nodes):
    """Run `restyleEmoji` over stand-in nodes and return what each became."""
    script = textwrap.dedent(r"""
        __IMPORT__
        const cls = new Set(process.argv[2] ? [process.argv[2]] : []);
        const made = [];
        const doc = {
          createElement(tag) {
            const props = {}; const attrs = {};
            const el = { tag, attrs, props, setAttribute(k, v) { attrs[k] = String(v); },
                         style: { setProperty(k, v) { props[k] = v; } } };
            Object.defineProperty(el, 'innerHTML', { set() { throw new Error('innerHTML used'); } });
            return el;
          },
          createTextNode(t) { return { text: t }; },
        };
        globalThis.window = { location: { origin: 'http://localhost' }, katex: null };
        globalThis.document = {
          readyState: 'loading', addEventListener() {},
          body: { classList: { contains: (c) => cls.has(c) } },
          createElement: doc.createElement,
        };
        globalThis.MutationObserver = class { observe() {} };
        const mod = await importMarkdown();
        const els = JSON.parse(process.argv[1]).map((n) => ({
          ownerDocument: doc, textContent: n.text,
          getAttribute: (k) => (k === 'aria-label' ? n.label : null),
          replaceWith(x) {
            if (x.text !== undefined) { made.push({ text: x.text }); return; }
            const a = { ...x.attrs };
            made.push({ className: x.className, textContent: x.textContent ?? null,
                        attrs: a, props: x.props });
          },
        }));
        mod.restyleEmoji({ querySelectorAll: () => els });
        console.log(JSON.stringify(made));
    """).replace("__IMPORT__", harness_import("importMarkdown"))
    out = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(nodes), mode],
                         capture_output=True, text=True, timeout=60, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout.strip().splitlines()[-1])


def test_switching_to_line_icons_redraws_the_chat_on_screen_without_markup():
    made = _restyle("line-emojis", [{"text": "🎉"}])
    assert made == [{"className": "emoji", "textContent": None,
                     "attrs": {"role": "img", "aria-label": "🎉"},
                     "props": {"--em": "url('/api/emoji/1f389.svg')"}}]


def test_switching_back_to_system_emoji_sets_the_character_as_text():
    made = _restyle("", [{"label": "👍"}, {"label": "<img src=x onerror=alert(1)>"}])
    assert made[0]["className"] == "emoji-sys" and made[0]["textContent"] == "👍"
    assert made[1] == {"text": "<img src=x onerror=alert(1)>"}   # never read back as HTML
