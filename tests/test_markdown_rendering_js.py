# SPDX-License-Identifier: AGPL-3.0-or-later
"""Regression coverage for the browser markdown renderer."""

import json
import shutil
import subprocess
import textwrap
from pathlib import Path

import pytest

from tests.helpers.markdown_harness import harness_import  # B882

_REPO = Path(__file__).resolve().parent.parent
_HAS_NODE = shutil.which("node") is not None


@pytest.fixture(scope="module")
def node_available():
    if not _HAS_NODE:
        pytest.skip("node binary not on PATH")


def _run_markdown_case(markdown: str, render_expr: str = "mod.mdToHtml(input)", with_katex: bool = False):
    script = textwrap.dedent(
        r"""
        __HARNESS_IMPORT__
        import fs from 'node:fs';

        globalThis.window = { location: { origin: 'http://localhost' }, katex: null };
        if (__WITH_KATEX__) {
          // Minimal stand-in for the CDN katex global: wraps the source so tests
          // can assert what was (or wasn't) handed to KaTeX.
          const katexStub = {
            renderToString(src, opts) {
              const display = !!(opts && opts.displayMode);
              return `<span class="katex" data-display="${display}">${src}</span>`;
            },
          };
          globalThis.window.katex = katexStub;
          globalThis.katex = katexStub;
        }
        globalThis.document = {
          readyState: 'loading',
          addEventListener() {},
          createElement(tag) {
            if (tag !== 'template') throw new Error(`unsupported element: ${tag}`);
            return {
              _html: '',
              content: { querySelectorAll() { return []; } },
              set innerHTML(value) { this._html = value; },
              get innerHTML() { return this._html; },
            };
          },
        };
        globalThis.MutationObserver = class { observe() {} };

        const mod = await importMarkdown();
        const input = JSON.parse(process.argv[1]);
        console.log(JSON.stringify({ html: __RENDER_EXPR__ }));
        """
    ).replace("__RENDER_EXPR__", render_expr).replace(
        "__WITH_KATEX__", "true" if with_katex else "false"
    ).replace("__HARNESS_IMPORT__", harness_import("importMarkdown").strip())
    result = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(markdown)],
        cwd=_REPO,
        capture_output=True,
        timeout=15,
        text=True,
    )
    if result.returncode != 0:
        raise AssertionError(f"node failed:\nSTDERR:\n{result.stderr}\nSTDOUT:\n{result.stdout}")
    return json.loads(result.stdout.splitlines()[-1])["html"]


def test_ordered_lists_render_as_one_unwrapped_ol(node_available):
    html = _run_markdown_case(
        "Before\n\n"
        "1. **Check against the home page** — that's the visual reference for how things should feel.\n"
        "2. **Open DevTools** and inspect the element — check fonts, colors, and spacing against this guide.\n"
        "3. **Flag it** — note the page, the section, what's wrong, and what CSS rule you suspect.\n"
        "4. **Small fixes** — if you know the fix (e.g. wrong CSS variable, wrong font), go ahead and change it in the CSS Module file.\n"
        "5. **Big changes** — Talk it through before making wide changes across many pages.\n\n"
        "After"
    )

    assert html.count("<ol>") == 1
    assert html.count("</ol>") == 1
    assert html.count("<li>") == 5
    assert "<ul>" not in html
    assert "<oli>" not in html
    assert "<uli>" not in html
    assert "<p><ol>" not in html
    assert "<p><li>" not in html
    assert "<p>Before</p>" in html
    assert "<p>After</p>" in html


def test_table_separator_row_not_rendered_as_data(node_available):
    html = _run_markdown_case("| A | B |\n|---|---|\n| 1 | 2 |")

    assert html.count("<tr>") == 2
    assert "<th" in html
    assert "<td" in html
    assert "---" not in html


def test_process_with_thinking_handles_gemma4_thought_channel(node_available):
    html = _run_markdown_case(
        "<|channel>thought\ninternal reasoning<channel|>Final answer.",
        "mod.processWithThinking(input)",
    )

    assert "thinking-section" in html
    assert "internal reasoning" in html
    assert "Final answer." in html
    assert "&lt;|channel&gt;" not in html
    assert "<|channel>" not in html


def test_process_with_thinking_strips_empty_gemma4_thought_channel(node_available):
    html = _run_markdown_case(
        "<|channel>thought\n<channel|>Final answer.",
        "mod.processWithThinking(input)",
    )

    assert "thinking-section" not in html
    assert "Final answer." in html
    assert "&lt;|channel&gt;" not in html
    assert "<|channel>" not in html


def test_process_with_thinking_unwraps_gemma4_response_channel(node_available):
    html = _run_markdown_case(
        "<|channel>thought\ninternal reasoning<channel|><|channel>response\nFinal answer.<channel|>",
        "mod.processWithThinking(input)",
    )

    assert "thinking-section" in html
    assert "internal reasoning" in html
    assert "Final answer." in html
    assert "&lt;|channel&gt;" not in html
    assert "<|channel>" not in html


def test_extract_thinking_blocks_handles_thought_tag(node_available):
    result = _run_markdown_case(
        "<thought>internal reasoning</thought>Final answer.",
        "mod.extractThinkingBlocks(input)",
    )

    assert result["thinkingBlocks"] == ["internal reasoning"]
    assert result["content"] == "Final answer."


def test_url_inside_inline_code_is_not_autolinked(node_available):
    # A URL inside a backtick span is preceded by a space, so the bare-URL
    # autolink used to wrap it in an <a> tag (then swap it for an
    # ___ALLOWED_HTML_ placeholder), corrupting the command shown to the user.
    html = _run_markdown_case("Run `$j = irm http://127.0.0.1:3000/x` to fetch.")

    assert "<code>$j = irm http://127.0.0.1:3000/x</code>" in html
    assert "___ALLOWED_HTML_" not in html
    assert "<a " not in html
    assert 'href="http://127.0.0.1:3000/x"' not in html


def test_url_outside_inline_code_is_still_autolinked(node_available):
    # Inline code must not disable autolinking for bare URLs elsewhere in the
    # same line.
    html = _run_markdown_case("Use `irm` then visit https://example.com/page now.")

    assert "<code>irm</code>" in html
    assert 'href="https://example.com/page"' in html


def test_inline_code_content_is_html_escaped(node_available):
    # Inline code is now extracted before the global escape pass, so it must be
    # escaped at extraction time (matching the fenced-code-block handling).
    html = _run_markdown_case("Render `<b>$1 & 'q'</b>` literally.")

    assert "<code>&lt;b&gt;$1 &amp; &#39;q&#39;&lt;/b&gt;</code>" in html
    assert "<b>" not in html


def test_fenced_code_keeps_dollar_ampersand(node_available):
    # Issue #5663: the block-restore pass used a string replacement, so `$&` in a
    # restored block was read as "the matched text" and re-inserted the
    # placeholder. `perl -pe 's/world/$& again/'` rendered as
    # "s/world/___CODE_BLOCK_0___amp; again/" — the trailing "amp;" is the orphan
    # left behind after `$&` consumed the `$&` of the escaped `$&amp;`.
    html = _run_markdown_case(
        "```sh\necho \"hello world\" | perl -pe 's/world/$& again/'\n```"
    )

    assert "___CODE_BLOCK_" not in html
    assert "s/world/$&amp; again/" in html
    assert "amp; again" not in html.replace("$&amp; again", "")


def test_fenced_code_keeps_dollar_backtick_and_quote(node_available):
    # `` $` `` and `$'` splice the text before/after the placeholder into the
    # block. Unlike `$&` these leave no placeholder behind — the characters just
    # vanish — so assert the content survives verbatim.
    html = _run_markdown_case("```sh\nsed \"s/$`/x/\" && sed \"s/$'/y/\"\n```")

    assert "___CODE_BLOCK_" not in html
    assert "s/$`/x/" in html
    assert "s/$&#39;/y/" in html


def test_a_quoted_html_sample_keeps_its_code_and_leaks_no_placeholder(node_available):
    # `B634`/`B890`. Ported from `tests/markdown_codefence_placeholder_regression.mjs`,
    # which nothing ran and which had not parsed since `markdown.js` gained its
    # `icons.js` import (it stripped three of six imports by regex — a fifth
    # private copy of the harness `B882` made one of). The defect it guards:
    # an allowed-HTML placeholder captured as code inside a fenced block in a
    # blockquote, and never restored in the final `<pre><code>`.
    html = _run_markdown_case("\n".join([
        "> ```html",
        "> <script>",
        ">   newWindow.addEventListener('click', () => {",
        ">     desktop.appendChild(newWindow);",
        ">   });",
        "> </script>",
        "> ```",
    ]))

    assert "___ALLOWED_HTML_" not in html
    assert "appendChild" in html

    # The `.mjs`'s sample holds nothing the allowed-HTML pass extracts, so on
    # today's renderer it could not fail. The same sample with a link and a
    # `<details>` in it — what an HTML sample in a reply often holds — is the
    # one whose code becomes placeholders when the fence is not taken first.
    html = _run_markdown_case("\n".join([
        "> ```html",
        "> <details><summary>More</summary>",
        '> <a href="https://example.org/docs">docs</a>',
        "> </details>",
        "> <script>",
        ">   desktop.appendChild(newWindow);",
        "> </script>",
        "> ```",
    ]))

    assert "___ALLOWED_HTML_" not in html
    assert "appendChild" in html
    assert "&lt;a href=" in html, "the sample's link is code to read, not a link to follow"
    assert "<details" not in html, "the sample's <details> is code, not a live element"


def test_fenced_code_keeps_double_dollar(node_available):
    # `$$` collapsed to a single `$` in the restored block.
    html = _run_markdown_case('```sh\necho "$$USD and $$"\n```')

    assert "$$USD and $$" in html


def test_mermaid_block_keeps_dollar_ampersand(node_available):
    # The mermaid restore site had the same hazard: a node label containing `$&`
    # re-inserted the ___MERMAID_BLOCK_n___ placeholder into the diagram source,
    # which then fails to parse. The math and allowed-HTML sites are fixed the
    # same way; they need KaTeX/sanitizer conditions this harness doesn't set up.
    html = _run_markdown_case('```mermaid\ngraph TD; A["$&"] --> B;\n```')

    assert "___MERMAID_BLOCK_" not in html
    assert "$&amp;" in html


def test_currency_dollar_amounts_are_not_rendered_as_math(node_available):
    # "$5 to $10" used to pair the two dollar signs as inline-math delimiters
    # and render "5 to" through KaTeX. Pandoc-style rules now reject it: the
    # closing $ is preceded by a space and followed by a digit.
    html = _run_markdown_case(
        "The price rose from $5 to $10 overnight.", with_katex=True
    )

    assert 'class="katex"' not in html
    assert "$5" in html
    assert "$10" in html


def test_inline_math_still_renders_through_katex(node_available):
    html = _run_markdown_case("Pythagoras: $x^2 + y^2 = z^2$ holds.", with_katex=True)

    assert '<span class="katex" data-display="false">x^2 + y^2 = z^2</span>' in html
    assert "$" not in html


def test_display_math_still_renders_through_katex(node_available):
    html = _run_markdown_case("$$\\frac{a}{b}$$", with_katex=True)

    assert 'data-display="true"' in html
    assert "$$" not in html


def test_dotted_python_import_paths_are_not_autolinked(node_available):
    html = _run_markdown_case(
        "from imblearn.combine import SMOTETomek\n"
        "from sklearn.metrics import f1_score\n"
        "from sklearn.compose import ColumnTransformer\n\n"
        "See example.com/docs for normal domain autolinking."
    )

    assert "___ALLOWED_HTML_" not in html
    assert "imblearn.combine" in html
    assert "sklearn.metrics" in html
    assert "sklearn.compose" in html
    assert 'href="https://imblearn.com' not in html
    assert 'href="https://sklearn.me' not in html
    assert 'href="https://example.com/docs"' in html


# ----------------------------------------------------------------------
# Code a model fenced badly still draws inside a code box.
#
# The owner's chat, 2026-12-08. A local model wrote two pytest files and the
# reply reached the renderer as
#
#     ```pythonimport pytest@pytest.fixturedef target_url(): ...yield target_url
#     ```
#
#     ---
#
#     ### `sqlite_sqli_tests.py` — SQLite-specific payloads
#
#     ```pythonimport pytestfrom requests import post ...
#
# `mdToHtml`'s fence pattern wanted a newline straight after the language tag, so
# the first opener was not one: the code read as prose and the next two fences
# paired up around the `---` and the heading. `static/js/markdown/fences.js`
# puts every fence on a line of its own before the renderer pairs them, never
# changing a character of code. These cases fail on the renderer before it.

_FENCES = (_REPO / "static" / "js" / "markdown" / "fences.js").as_uri()

_needs_node = pytest.mark.skipif(not _HAS_NODE, reason="node binary not on PATH")


def _fence_node(body: str, arg) -> object:
    script = textwrap.dedent(
        """
        __HARNESS__
        import * as fences from '__FENCES__';
        globalThis.window = { location: { origin: 'http://localhost' }, katex: null };
        globalThis.document = {
          readyState: 'loading',
          addEventListener() {},
          createElement() {
            return { _html: '', content: { querySelectorAll() { return []; } },
                     set innerHTML(v) { this._html = v; }, get innerHTML() { return this._html; } };
          },
        };
        globalThis.MutationObserver = class { observe() {} };
        const mod = await importMarkdown();
        const input = JSON.parse(process.argv[1]);
        const result = (() => { __BODY__ })();
        console.log(JSON.stringify({ result }));
        """
    ).replace("__HARNESS__", harness_import("importMarkdown").strip()).replace(
        "__FENCES__", _FENCES).replace("__BODY__", body)
    proc = subprocess.run(
        ["node", "--input-type=module", "-e", script, json.dumps(arg)],
        cwd=_REPO, capture_output=True, text=True, timeout=30,
    )
    if proc.returncode != 0:
        raise AssertionError(f"node failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.splitlines()[-1])["result"]


def _fence_render(markdown: str) -> str:
    return _fence_node("return mod.processWithThinking(mod.squashOutsideCode(input));", markdown)


def _fence_blocks(html: str):
    """Each code block's language and its code text, HTML-unescaped."""
    import html as _h
    import re
    out = []
    for m in re.finditer(r'<code class="language-([^"]+)" data-lang="[^"]*">([\s\S]*?)</code>(?:<button[^>]*>[^<]*</button>)?</pre>|<code data-lang="">([\s\S]*?)</code>(?:<button[^>]*>[^<]*</button>)?</pre>', html):
        out.append((m.group(1) or "", _h.unescape(m.group(2) if m.group(1) else m.group(3))))
    return out


# The reply in the screenshot, shortened: single line breaks gone, the double
# ones around the separator and the heading kept.
_SCREENSHOT_REPLY = (
    "I'll help you set up a **SQL injection regression test suite**.\n\n"
    "---\n\n"
    "### `conftest.py` — shared fixtures (configure once)\n\n"
    "```pythonimport pytest@pytest.fixturedef target_url():    return \"http://localhost:8000\""
    "  # <- change me    yield target_url\n```\n\n"
    "---\n\n"
    "### `sqlite_sqli_tests.py` — SQLite-specific payloads\n\n"
    "```pythonimport pytestfrom requests import post# --- Boolean-based blind SQLi ---"
)


@_needs_node
def test_the_screenshot_draws_two_python_boxes_and_the_heading_between_them():
    html = _fence_render(_SCREENSHOT_REPLY)
    blocks = _fence_blocks(html)
    assert [lang for lang, _ in blocks] == ["python", "python"], html
    assert blocks[0][1].startswith("import pytest@pytest.fixture"), blocks[0][1]
    assert blocks[1][1].startswith("import pytestfrom requests import post"), blocks[1][1]
    # The separator and the heading are prose again, outside every box.
    assert "<h3><code>sqlite_sqli_tests.py</code> — SQLite-specific payloads</h3>" in html
    for _, code in blocks:
        assert "###" not in code and "---\n" not in code
    # No fence characters leak into the prose.
    assert "```" not in html


@_needs_node
def test_glued_closer_and_mid_sentence_opener():
    html = _fence_render("Here is the file:```py\nx = 1\ny = 2```\n\nDone.")
    assert _fence_blocks(html) == [("py", "x = 1\ny = 2")]
    assert "<p>Here is the file:</p>" in html and "<p>Done.</p>" in html


@_needs_node
def test_prose_glued_after_a_closer_goes_back_to_prose():
    html = _fence_render("```sh\nls -la\n```Next, run the tests.")
    assert _fence_blocks(html) == [("sh", "ls -la")]
    assert "<p>Next, run the tests.</p>" in html


@_needs_node
def test_a_fence_left_open_still_draws_a_box():
    html = _fence_render("Partial:\n\n```js\nconst a = 1;\nconst b = 2;")
    assert _fence_blocks(html) == [("js", "const a = 1;\nconst b = 2;")]


@_needs_node
def test_triple_backticks_inside_a_string_do_not_close_the_block():
    code = 'fence = "```python"\nprint(fence + "```")'
    html = _fence_render(f"```py\n{code}\n```\n\nAfter.")
    assert _fence_blocks(html) == [("py", code)]
    assert "<p>After.</p>" in html


@_needs_node
def test_four_backtick_and_tilde_fences_hold_a_markdown_example():
    inner = "# Title\n\n```py\nprint(1)\n```"
    for fence in ("````", "~~~"):
        html = _fence_render(f"{fence}md\n{inner}\n{fence}\n\nAfter.")
        assert _fence_blocks(html) == [("md", inner)], (fence, html)
        assert "<p>After.</p>" in html


@_needs_node
def test_tilde_and_backtick_fences_draw_alike():
    assert _fence_render("~~~python\nimport os\n~~~") == _fence_render("```python\nimport os\n```")


@_needs_node
def test_a_stray_space_before_the_first_line_is_dropped_and_real_indent_kept():
    html = _fence_render("```python\n import pytest\nfrom requests import post\n```")
    assert _fence_blocks(html) == [("python", "import pytest\nfrom requests import post")]
    # Every line indented by one space is the code's own indentation.
    html = _fence_render("```text\n a\n b\n```")
    assert _fence_blocks(html) == [("text", " a\n b")]


@_needs_node
def test_an_inline_triple_backtick_span_is_left_alone():
    html = _fence_render("Use ```x``` inline, and ``` on its own means nothing here.")
    assert _fence_blocks(html) == []


@_needs_node
def test_normalizing_never_changes_code_and_is_idempotent():
    cases = [
        _SCREENSHOT_REPLY,
        "Here is the file:```py\nx = 1\ny = 2```\n\nDone.",
        "```sh\nls -la\n```Next.",
        "~~~md\n```py\nprint(1)\n```\n~~~",
        "no fences at all\r\nkept as is",
    ]
    out = _fence_node(
        "return input.map((t) => { const a = fences.normalizeCodeFences(t);"
        " return [a, fences.normalizeCodeFences(a)]; });",
        cases,
    )
    for (once, twice), src in zip(out, cases):
        assert once == twice, src
    # Every character of the original survives, in order; only line breaks
    # and closing fences are added.
    for (once, _), src in zip(out, cases):
        if "```" not in src and "~~~" not in src:
            assert once == src
            continue
        it = iter(once)
        assert all(ch in it for ch in src.replace("\r\n", "\n").replace(" ```", "```")), src


@_needs_node
def test_streaming_leaves_an_arriving_fence_open():
    out = _fence_node("return fences.normalizeCodeFences(input, { close: false });",
                "```pythonimport os")
    assert out == "```python\nimport os"


# ----------------------------------------------------------------------
# The owner, 2026-12-08: "a light expansion of the Markdown capabilities...
# Maximize what's available for... beautiful markdown." What the renderer did
# not draw before `static/js/markdown/extras.js`: each case below fails on the
# renderer before it.

def _strip_svg(html: str) -> str:
    import re
    return re.sub(r"<svg\b[\s\S]*?</svg>", "<svg/>", html)


@_needs_node
def test_nested_lists_nest_and_numbers_count_on():
    html = _fence_render(
        "- one\n  - nested a\n  - nested b\n    1. deep\n- two\n+ plus\n\n3. three\n4) four")
    assert ("<ul><li>one<ul><li>nested a</li><li>nested b<ol><li>deep</li></ol></li></ul></li>"
            "<li>two</li><li>plus</li></ul>") in html
    assert '<ol start="3"><li>three</li><li>four</li></ol>' in html
    assert "  - nested" not in html


@_needs_node
def test_a_task_list_keeps_plan_modes_markup():
    html = _fence_render("- [ ] todo\n- [x] done")
    box = '<span class="task-check" role="checkbox" tabindex="0" aria-checked="{}" aria-label="Done"></span>'
    assert ('<ul><li class="task-item">' + box.format("false")
            + '<span class="task-text">todo</span></li><li class="task-item task-done">'
            + box.format("true")) in html


@_needs_node
def test_callouts_draw_with_their_kind_and_title():
    html = _strip_svg(_fence_render("> [!WARNING]\n> Back up first.\n>\n> Then **run** it."))
    assert html.startswith('<blockquote class="md-callout md-callout-warning">'
                           '<p class="md-callout-title"><span class="md-callout-icon"><svg/></span>Warning</p>')
    assert "<p>Back up first.</p>" in html and "<strong>run</strong>" in html
    assert "<p><p>" not in html and "[!WARNING]" not in html
    titled = _strip_svg(_fence_render("> [!TIP] Shortcut\n> Use `ls`."))
    assert "md-callout-tip" in titled and "</span>Shortcut</p>" in titled
    plain = _fence_render("> just a quote\n> second line")
    assert plain == "<blockquote><p>just a quote</p><p>second line</p></blockquote>"


@_needs_node
def test_footnotes_are_numbered_and_listed_at_the_end():
    html = _fence_render("Claim one[^a] and two[^b], one again[^a].\n\n[^b]: Second.\n[^a]: First *note*.")
    assert '<sup class="md-fnref" title="First note.">1</sup>' in html
    assert '<sup class="md-fnref" title="Second.">2</sup>' in html
    assert html.count(">1</sup>") == 2
    assert html.endswith('<section class="md-footnotes"><ol><li>First <em>note</em>.</li><li>Second.</li></ol></section>')
    assert "[^" not in html
    # A reference with no note is left as written.
    assert "[^z]" in _fence_render("Nothing to cite[^z].")


@_needs_node
def test_table_columns_follow_their_alignment_row_and_are_not_in_a_paragraph():
    html = _fence_render("| L | C | R |\n|:--|:-:|--:|\n| 1 | 2 | 3 |")
    assert "text-align: left;" in html and "text-align: center;" in html and "text-align: right;" in html
    assert html.startswith("<table")


@_needs_node
def test_highlight_marks_text_but_not_a_comparison():
    assert _fence_render("This is ==important== but a == b stays.") == \
        "<p>This is <mark>important</mark> but a == b stays.</p>"


@_needs_node
def test_a_code_block_names_its_file():
    for src, name in (("```py app.py\nx = 1\n```", "app.py"),
                      ('```js title="src/a.js"\nconst a = 1;\n```', "src/a.js"),
                      ("```python conftest.py\nimport pytest\n```", "conftest.py")):
        html = _fence_render(src)
        assert f'<span class="code-block-file" title="{name}">{name}</span>' in html, src
        assert name not in _fence_blocks(html)[0][1]
    assert "code-block-file" not in _fence_render("```py\nx = 1\n```")


@_needs_node
def test_a_long_block_gets_line_numbers_outside_its_code():
    code = "\n".join(f"x{i} = {i}" for i in range(13))
    html = _fence_render(f"```py\n{code}\n```")
    assert '<pre class="has-gutter">' in html
    assert '<span class="code-gutter" aria-hidden="true">' + "\n".join(str(n) for n in range(1, 14)) + "</span>" in html
    assert _fence_blocks(html) == [("py", code)]
    assert "has-gutter" not in _fence_render("```py\nx = 1\ny = 2\n```")
    assert "has-gutter" in _fence_render("```py showLineNumbers\nx = 1\n```")
    assert "has-gutter" not in _fence_render(f"```py nolinenums\n{code}\n```")


@_needs_node
def test_an_opener_full_of_dash_equals_does_not_hang():
    # A run of `-=!` after the tag split many ways under the old attribute
    # regex, so each extra `!-=` doubled the time (CodeQL js/redos).
    info = "-=" + "!-=" * 40 + ' "'
    out = _fence_node(
        "const t = Date.now(); const r = fences.splitFenceInfo(input);"
        " return { ms: Date.now() - t, lang: r.lang };",
        "python " + info)
    assert out["lang"] == "python"
    assert out["ms"] < 500, out


@_needs_node
def test_opener_attributes_and_file_names_still_read_as_attributes():
    for info, lang in (("js {1,3}", "js"), ("py title=\"a b.py\" hl=2", "py"),
                       ("py app.py", "py"), ("sh a=1 b='x y'", "sh"),
                       ("py app.py showLineNumbers hl=2", "py")):
        out = _fence_node("return fences.splitFenceInfo(input);", info)
        assert out["code"] == "" and out["lang"] == lang, (info, out)


# ── 2026-12-09: "Maybe some things like graphs as well." ─────────────────────
# Charts, code block tools, folded callouts, ticks and a few inline tags.

_CHARTS = (_REPO / "static" / "js" / "markdown" / "charts.js").as_uri()


def _chart(spec) -> str:
    return _fence_render("```chart\n" + json.dumps(spec) + "\n```")


@_needs_node
def test_a_chart_block_draws_a_chart_not_code():
    html = _chart({"type": "bar", "title": "Signups <b>", "labels": ["Mon", "Tue", "Wed"],
                   "series": [{"name": "2025", "data": [3, 5, 4]}, {"name": "2026", "data": [6, 8, 7]}]})
    assert html.startswith('<figure class="md-chart md-chart-bar"><figcaption class="md-chart-title">Signups &lt;b&gt;</figcaption>')
    assert "<pre" not in html and "<p>" not in html
    assert html.count('<rect class="md-chart-mark') == 6
    assert '<title>2026 · Tue: 8</title>' in html
    assert '<span class="md-chart-key"><i class="md-chart-s0"></i>2025</span>' in html
    assert '<span class="md-chart-key"><i class="md-chart-s1"></i>2026</span>' in html


@_needs_node
def test_every_chart_type_draws():
    for spec, mark in (
        ({"type": "line", "labels": ["a", "b", "c"], "series": [{"name": "x", "data": [1, 3, 2]}]}, 'class="md-chart-line md-chart-s0"'),
        ({"type": "area", "labels": ["a", "b"], "series": [{"data": [1, 2]}]}, 'class="md-chart-area md-chart-s0"'),
        ({"type": "bar", "stacked": True, "labels": ["a"], "series": [{"data": [1]}, {"data": [2]}]}, '<title>a: 2</title>'),
        ({"type": "bar", "horizontal": True, "labels": ["a", "b"], "values": [4, 9]}, '<title>b: 9</title>'),
        ({"type": "pie", "labels": ["Yes", "No"], "values": [3, 1]}, '<title>Yes: 3 (75%)</title>'),
        ({"type": "donut", "labels": ["A"], "values": [5], "unit": "$"}, '>$5</text>'),
        ({"type": "scatter", "series": [{"name": "s", "data": [[1, 2], [3, 4]]}]}, '<title>s: (3, 4)</title>'),
    ):
        html = _chart(spec)
        assert html.startswith(f'<figure class="md-chart md-chart-{spec["type"]}">'), spec
        assert mark in html, (spec, html[:600])


@_needs_node
def test_a_chart_that_is_not_one_stays_code_and_says_why():
    # Half a spec, as while it streams: plain code, no complaint.
    half = _fence_render('```chart\n{"type": "bar", "labels": ["a"\n```')
    assert "md-chart" not in half and "code-block-note" not in half
    assert _fence_blocks(half) == [("chart", '{"type": "bar", "labels": ["a"')]
    wrong = _fence_render('```chart\n{"type": "radar", "values": [1]}\n```')
    assert '<span class="code-block-note">Chart not drawn: &quot;radar&quot; is not a chart type' in wrong
    bad = _fence_render('```chart\n{"values": [1, "x"]}\n```')
    assert "Chart not drawn: chart values must be numbers" in bad


def _chart_node(body: str, arg) -> object:
    script = ("import * as c from '" + _CHARTS + "';\n"
              "const input = JSON.parse(process.argv[1]);\n"
              "console.log(JSON.stringify({ result: (() => { " + body + " })() }));")
    proc = subprocess.run(["node", "--input-type=module", "-e", script, json.dumps(arg)],
                          cwd=_REPO, capture_output=True, text=True, timeout=30)
    if proc.returncode != 0:
        raise AssertionError(f"node failed:\n{proc.stderr}\n{proc.stdout}")
    return json.loads(proc.stdout.splitlines()[-1])["result"]


@_needs_node
def test_chart_text_is_escaped_and_numbers_read_well():
    html, ticks, k, m = _chart_node(
        "const r = c.parseChartSpec(JSON.stringify(input));"
        " return [c.chartHtml(r.spec), c.niceTicks(0, 97), c.compactNumber(12500), c.compactNumber(2500000)];",
        {"type": "bar", "labels": ["<img src=x onerror=alert(1)>"], "values": [1200], "xLabel": "\"x\""})
    assert "<img" not in html and "&lt;img" in html and "&quot;x&quot;" in html
    assert ticks == [0, 20, 40, 60, 80, 100] and k == "12.5k" and m == "2.5M"
    assert "1,200" in html


@_needs_node
def test_a_chart_spec_has_limits():
    errors = _chart_node(
        "return input.map((spec) => c.parseChartSpec(JSON.stringify(spec)).error || '');",
        [{"series": [{"data": [1]}] * 9},
         {"values": list(range(201))},
         {"type": "pie", "values": [1, -1]},
         {"type": "scatter", "series": [{"data": [1, 2]}]},
         [1, 2],
         {"type": "line", "labels": ["a"], "values": [1]}])
    assert errors[0] == "a chart takes at most 8 series"
    assert errors[1] == "a series takes at most 200 points"
    assert errors[2] == "pie values cannot be negative"
    assert errors[3] == "scatter points must be [x, y] numbers"
    assert errors[4] == "the chart must be a JSON object"
    assert errors[5] == ""


@_needs_node
def test_code_blocks_carry_wrap_and_download():
    html = _fence_render("```py app.py\nx = 1\n```")
    assert 'class="code-tool wrap-code"' in html and 'aria-pressed="false"' in html
    assert 'class="code-tool save-code" data-file="app.py"' in html
    assert 'data-file="snippet.py"' in _fence_render("```python\nx = 1\n```")
    assert 'data-file="snippet.txt"' in _fence_render("```\nplain\n```")
    assert 'data-file="Dockerfile"' in _fence_render("```dockerfile\nFROM x\n```")
    assert _fence_blocks(html) == [("py", "x = 1")]


@_needs_node
def test_a_very_long_block_opens_folded_and_a_short_one_does_not():
    code = "\n".join(f"x{i} = {i}" for i in range(55))
    html = _fence_render(f"```py\n{code}\n```")
    assert '<pre class="has-gutter is-folded">' in html
    assert html.endswith('</code><button type="button" class="code-unfold" aria-expanded="false" data-lines="55">Show all 55 lines</button></pre>')
    assert _fence_blocks(html) == [("py", code)]
    short = _fence_render("```py\n" + "\n".join(f"y{i}" for i in range(40)) + "\n```")
    assert "is-folded" not in short and "code-unfold" not in short


@_needs_node
def test_a_diagram_carries_its_tools_and_source():
    html = _fence_render("```mermaid\ngraph TD\n  A --> B\n```")
    assert '<div class="mermaid-container"><div class="mermaid-tools code-block-actions">' in html
    assert 'class="code-tool mermaid-show-source"' in html and 'class="code-tool mermaid-save"' in html
    assert 'class="code-tool copy-code" data-code="graph TD\n  A --&gt; B"' in html
    assert '<pre class="mermaid-source" hidden><code class="nohighlight" data-lang="mermaid">graph TD\n  A --&gt; B</code></pre></div>' in html
    assert html.count('<pre class="mermaid" id=') == 1


@_needs_node
def test_a_callout_folds_shut_or_open():
    shut = _strip_svg(_fence_render("> [!TIP]- Shortcut\n> Use **ls**."))
    assert shut == ('<details class="md-callout md-callout-tip md-callout-fold"><summary class="md-callout-title">'
                    '<span class="md-callout-icon"><svg/></span>Shortcut</summary><p>Use <strong>ls</strong>.</p></details>')
    opened = _strip_svg(_fence_render("> [!NOTE]+\n> Body"))
    assert opened.startswith('<details class="md-callout md-callout-note md-callout-fold" open><summary class="md-callout-title">')
    assert "</span>Note</summary><p>Body</p></details>" in opened
    assert "<p><details" not in opened


@_needs_node
def test_keys_sub_and_superscripts_and_cell_breaks_draw():
    html = _fence_render("Press <kbd>Ctrl</kbd>+<kbd>C</kbd>. H<sub>2</sub>O, x<sup>2</sup>, <mark>this</mark>.")
    assert "<kbd>Ctrl</kbd>+<kbd>C</kbd>" in html and "H<sub>2</sub>O" in html
    assert "x<sup>2</sup>" in html and "<mark>this</mark>" in html
    table = _fence_render("| a | b |\n|---|---|\n| one<br>two | x |")
    assert "one<br>two" in table
    # Anything else stays text: attributes, other tags, and tags inside code.
    evil = _fence_render('<kbd onclick="x()">k</kbd> <kbd><script>x</script></kbd> `<kbd>k</kbd>`')
    assert "<kbd " not in evil and "<script" not in evil and "<kbd><" not in evil
    assert "<code>&lt;kbd&gt;k&lt;/kbd&gt;</code>" in evil


def test_chat_handles_every_new_tool():
    src = (_REPO / "static" / "js" / "chat.js").read_text()
    for cls in (".wrap-code", ".save-code", ".code-unfold", ".mermaid-show-source", ".mermaid-save",
                '.task-check[role="checkbox"]'):
        assert cls in src, cls
    # Plan steps keep their own ticks.
    assert "li.classList.contains('plan-step')" in src
