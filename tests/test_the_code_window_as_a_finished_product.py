# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P17 (`B2337`) — the Code window as a finished product.

The plan's last phase: settings for the editor (keys including VS Code, Vim
and Emacs, its colours from the app's own themes, its font, format on save,
tab width), a welcome page with recent projects and "open folder", every
action in the command palette, a keyboard and screen-reader pass, and large
files and folders that stay quick.

What is held here:

  * the server keeps every new setting to what it may be, and the editor's
    defaults are the server's, key for key;
  * every editor setting can be changed from the palette as well as the
    dialog, and every key the window answers is listed in the palette;
  * the VS Code keys, the font and the editor's own theme reach the editor
    (with the real CodeMirror bundle), and the theme can set nothing but the
    syntax colours;
  * a large file is built without the extras it can't afford (minimap, sticky
    scroll, wrapping, bracket matching), and a small one keeps them;
  * focus goes back where it was when a palette or dialog closes, the tree
    says where each row sits, and a Tab completion is read out;
  * a folder of thousands draws a page of rows at a time;
  * format on save asks the file's language server first, and says once when
    no server formats that file.
"""
from __future__ import annotations

import json
import pathlib
import re
import shutil
import subprocess

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
JS = ROOT / "static" / "js"


def _src(name: str) -> str:
    return (JS / name).read_text(encoding="utf-8")


def _block(src: str, start: str) -> str:
    """The function that starts at `start`, to its closing line."""
    i = src.index(start)
    return src[i:src.index("\n}\n", i)]


def _frozen(src: str, start: str) -> str:
    """The `Object.freeze({…})` that starts at `start`."""
    i = src.index(start)
    return src[i:src.index("\n});", i)]


# ── the settings the server keeps ──────────────────────────────────────────


def test_the_new_settings_are_kept_to_what_they_may_be():
    from routes.code_routes import checked_settings

    ok = checked_settings({"keymap": "vscode", "font_family": "fira", "editor_theme": "midnight",
                           "format_on_save": True})
    assert (ok["keymap"], ok["font_family"], ok["editor_theme"], ok["format_on_save"]) == \
        ("vscode", "fira", "midnight", True)
    plain = checked_settings({})
    assert (plain["font_family"], plain["editor_theme"], plain["format_on_save"]) == ("default", "app", False)
    for bad in ({"keymap": "sublime"}, {"font_family": "comic"}, {"editor_theme": "Mid Night"},
                {"editor_theme": "x" * 41}, {"editor_theme": "<b>"}, {"editor_theme": 3},
                {"format_on_save": "yes"}):
        with pytest.raises(ValueError):
            checked_settings(bad)


def test_the_editors_defaults_are_the_servers_key_for_key():
    from routes.code_routes import DEFAULT_SETTINGS, SETTING_CHOICES

    ed = _src("codeEditor.js")
    block = _frozen(ed, "export const DEFAULTS = Object.freeze({")
    js_keys = set(re.findall(r"\b([a-z_]+):", block))
    assert js_keys == set(DEFAULT_SETTINGS) - {"recent_projects"}
    for key, value in DEFAULT_SETTINGS.items():
        if key == "recent_projects":
            continue
        want = {True: "true", False: "false"}.get(value, f"'{value}'" if isinstance(value, str) else str(value))
        assert re.search(rf"\b{key}: {re.escape(want)}[,\n]", block), key
    # The fonts the editor knows are the ones the server lets through.
    fonts = _frozen(ed, "export const FONT_STACKS = Object.freeze({")
    assert set(re.findall(r"^  ([a-z]+):", fonts, re.M)) == set(SETTING_CHOICES["font_family"])
    # Every stack falls back to a monospace that is always there.
    for line in re.findall(r"^  [a-z]+: (.+),$", fonts, re.M):
        assert "monospace" in line or "_MONO" in line, line


def test_every_setting_is_in_the_dialog_and_the_palette():
    from routes.code_routes import DEFAULT_SETTINGS, SETTING_CHOICES

    win = _src("codeWindow.js")
    form = win[win.index("const SETTING_FORM = ["):win.index("];", win.index("const SETTING_FORM = ["))]
    cmds = _block(win, "function _commands() {")
    # Set elsewhere than the dialog's rows: the mode switch, the projects list.
    other = {"follow_mode": "_setMode('watch')", "recent_projects": "_switchProject()"}
    for key in DEFAULT_SETTINGS:
        if key in other:
            assert other[key] in cmds, key
            continue
        assert f"['{key}'," in form, f"{key} is not in the settings dialog"
        if key == "tab_complete":
            assert "_toggleComplete()" in cmds
        elif key == "complete_model":
            assert "'Editor settings…'" in cmds   # the model list lives in the dialog
        else:
            assert f"flip('{key}')" in cmds or f"_pickSetting('{key}')" in cmds, \
                f"{key} can't be changed from the palette"
    # The dialog offers each choice the server takes, no more and no fewer.
    for key, choices in SETTING_CHOICES.items():
        if key == "follow_mode":
            continue
        row = form[form.index(f"['{key}',") + len(key) + 4:]
        row = row[:row.index("]],") + 2]
        assert set(re.findall(r"\['([a-z]+)', '", row)) == set(choices), key


def test_every_key_the_window_answers_is_listed_in_the_palette():
    win = _src("codeWindow.js")
    keys = _block(win, "function _keys(e) {")
    cmds = _block(win, "function _commands() {")

    def norm(chord: str) -> frozenset:
        return frozenset(p.strip().lower() for p in chord.split("+"))

    chords = []
    for m in re.finditer(r"if \((.*?)\) act = ", keys):
        cond = m.group(1)
        if "/^F" in cond:   # the debugger's F-keys, listed with their own commands
            continue
        parts = set()
        if re.search(r"(?<![!\w.])mod\b", cond) or re.search(r"(?<!!)e\.ctrlKey", cond):
            parts.add("ctrl")
        if re.search(r"(?<!!)e\.shiftKey", cond):
            parts.add("shift")
        if re.search(r"(?<!!)e\.altKey", cond):
            parts.add("alt")
        k = re.search(r"\bk === '(.+?)'", cond) or re.search(r"e\.key === '(.+?)'", cond)
        # `B2529`: a key read by its place (`e.code`), so AltGr still types.
        place = re.search(r"e\.code === '(\w+)'", cond)
        if k:
            parts.add(k.group(1).replace("\\\\", "\\").lower())
        else:
            parts.add({"Backslash": "\\"}[place.group(1)])
        chords.append(frozenset(parts))
    assert len(chords) >= 20
    listed = set()
    for m in re.finditer(r"\['[^']*', '([^']*)'", cmds):
        for d in m.group(1).split(", "):
            if d:
                listed.add(norm(d.replace("\\\\", "\\")))
    missing = ["+".join(sorted(c)) for c in chords if c not in listed]
    assert not missing, f"keys the window answers that the palette doesn't list: {missing}"
    # Ctrl+` and Ctrl+Shift+` (the terminal) are answered before the list.
    assert "'Toggle terminal', 'Ctrl+`'" in cmds and "'New terminal', 'Ctrl+Shift+`'" in cmds


# ── the editor, with the real CodeMirror bundle ────────────────────────────

_EDITOR = r"""
import * as cm from './cm.js';
import * as E from './codeEditor.js';
import { writeFileSync } from 'node:fs';
const out = {};
const { EditorState } = cm.state;
const { EditorView, keymap } = cm.view;
const attrs = (st) => st.facet(EditorView.editorAttributes);
const style = (st) => attrs(st).map((a) => a.style || '').join(';');
const keys = (st) => st.facet(keymap).flat().map((b) => b.key).filter(Boolean);
const make = (settings, doc = 'a\nbb\nccc\n', hooks = {}) => {
  const built = E.buildExtensions(cm, settings, [], hooks);
  return EditorState.create({ doc, extensions: built.extensions });
};

// The VS Code keys, and only with that keymap.
const vs = make({ keymap: 'vscode' });
const std = make({});
out.vsKeys = ['Mod-l', 'Shift-Mod-Enter', 'Mod-u', 'Shift-Alt-a', 'Mod-F2'].map((k) => keys(vs).includes(k));
out.stdHasModL = keys(std).includes('Mod-l');
// Ctrl+L selects the line; Ctrl+Shift+Enter opens a line above, indented as this one.
const run = (st, key) => {
  const b = st.facet(keymap).flat().find((x) => x.key === key);
  let now = st;
  b.run({ state: now, dispatch: (tr) => { now = now.update(tr).state; } });
  return now;
};
let s1 = EditorState.create({ doc: 'one\n    two\nthree', selection: { anchor: 9 }, extensions: E.buildExtensions(cm, { keymap: 'vscode' }, []).extensions });
const sel = run(s1, 'Mod-l').selection.main;
out.selectLine = [sel.from, sel.to];
const above = run(s1, 'Shift-Mod-Enter');
out.above = { doc: above.doc.toString(), head: above.selection.main.head };

// The font reaches the editor; one it doesn't know is the default.
out.fira = style(make({ font_family: 'fira' }));
out.unknownFont = style(make({ font_family: 'comic' }));

// The editor's own theme: the syntax colours only, and "app" or an unknown name sets none.
E.setThemeSource((name) => (name === 'midnight'
  ? { '--hl-bg': '#0d1117', '--hl-keyword': '#ff7b72', '--bg': '#ffffff', '--evil': 'url(x)' } : null));
out.themed = style(make({ editor_theme: 'midnight' }));
out.themedClass = attrs(make({ editor_theme: 'midnight' })).some((a) => a.class === 'cde-own-theme');
out.app = style(make({ editor_theme: 'app' }));
out.unknownTheme = style(make({ editor_theme: 'nosuch' }));

// Large files: measured once, and built without the extras.
const big = (n, line) => cm.state.Text.of(Array.from({ length: n }, () => line));
out.large = {
  small: E.isLarge(cm.state.Text.of(['a', 'b'])),
  lines: E.isLarge(big(E.LARGE.lines + 1, 'x')),
  chars: E.isLarge(big(20, 'y'.repeat(60000))),
  oneLongLine: E.isLarge(cm.state.Text.of(['short', 'z'.repeat(E.LARGE.line + 1)])),
};
const want = { minimap: true, sticky_scroll: true, word_wrap: true, bracket_matching: true, whitespace: 'all' };
out.forSmall = E.forSize(want, cm.state.Text.of(['a']));
out.forLarge = E.forSize(want, big(E.LARGE.lines + 1, 'x'));
const wraps = (st) => st.facet(EditorView.contentAttributes).some((a) => /cm-lineWrapping/.test(a.class || ''));
const smallDoc = cm.state.Text.of(['a']);
const largeDoc = big(E.LARGE.lines + 1, 'x');
out.wrapSmall = wraps(make({ word_wrap: true }, smallDoc, { doc: smallDoc }));
out.wrapLarge = wraps(make({ word_wrap: true }, largeDoc, { doc: largeDoc }));
// Settings changed on an open large file keep its limits too.
const st = make({ word_wrap: false }, largeDoc, { doc: largeDoc });
out.effects = E.settingsEffects(cm, E.buildExtensions(cm, {}, [], { doc: largeDoc }).slots, { word_wrap: true }, largeDoc).length > 0;
writeFileSync('out.json', JSON.stringify(out));
"""


@pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")
def test_the_keys_font_theme_and_large_files_reach_the_real_editor(tmp_path):
    shutil.copy(ROOT / "static" / "lib" / "codemirror" / "codemirror.min.js", tmp_path / "cm.js")
    shutil.copy(JS / "codeEditor.js", tmp_path / "codeEditor.js")
    shutil.copy(JS / "codeFeel.js", tmp_path / "codeFeel.js")
    (tmp_path / "run.mjs").write_text(_EDITOR, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=tmp_path, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    out = json.loads((tmp_path / "out.json").read_text(encoding="utf-8"))
    assert out["vsKeys"] == [True] * 5 and out["stdHasModL"] is False
    assert out["selectLine"] == [4, 12]
    assert out["above"] == {"doc": "one\n    \n    two\nthree", "head": 8}
    assert "--cde-font: 'Fira Code'" in out["fira"]
    assert "--cde-font: var(--font-mono" in out["unknownFont"]
    assert "--hl-bg: #0d1117" in out["themed"] and "--hl-keyword: #ff7b72" in out["themed"]
    assert "--evil" not in out["themed"] and "--bg:" not in out["themed"].replace("--hl-bg:", "")
    assert out["themedClass"] is True
    assert "--hl-" not in out["app"] and "--hl-" not in out["unknownTheme"]
    assert out["large"] == {"small": False, "lines": True, "chars": True, "oneLongLine": True}
    assert out["forSmall"]["minimap"] is True and out["forSmall"]["word_wrap"] is True
    for k in ("minimap", "sticky_scroll", "word_wrap", "bracket_matching"):
        assert out["forLarge"][k] is False, k
    assert out["forLarge"]["whitespace"] == "none"
    assert out["wrapSmall"] is True and out["wrapLarge"] is False
    assert out["effects"] is True


def test_the_window_builds_and_restyles_each_file_for_its_size():
    win = _src("codeWindow.js")
    assert "doc: sized," in win and "EditorState.create({ doc: sized," in win
    assert win.count("E.settingsEffects(_cm, g.reuse.slots, _settings, g.view.state.doc)") == 2
    assert "E.settingsEffects(_cm, g.reuse.slots, _settings)" not in win
    # The editor wears one of the app's themes on request, from the theme module.
    assert "E.setThemeSource(syntaxVarsFor);" in win
    theme = _src("theme.js")
    assert "export function syntaxVarsFor(name)" in theme and "export function themeChoices()" in theme


# ── the welcome page ───────────────────────────────────────────────────────


def test_the_welcome_page_has_recent_projects_and_the_ways_in():
    win = _src("codeWindow.js")
    host = _block(win, "function _emptyHost(g) {")
    for want in ("_settings.recent_projects", "_pickProject()", "_quickOpen()",
                 "_newEntry('new_file')", "_palette('>')", "_openSettings()", "_projectList('Recent projects', recent)"):
        assert want in host, want
    # P18 (`B2432`): the list is drawn by one helper, for recent projects and the workstation's own.
    assert "_setProject(p)" in _block(win, "function _projectList(heading, paths, names = null) {")
    # The current project isn't offered as a recent one, and the page follows a settings change.
    # P19 (`B2433`): nor is a folder that holds projects.
    assert "filter((p) => p !== _project && !_isHolder(p))" in host
    apply = _block(win, "function _applySettings(value) {")
    # `B2529`: through `_emptyPane`, which is the welcome page when the editor is not split.
    assert "_emptyPane(g)" in apply
    assert "if (_groups.length < 2) { _emptyHost(g); return; }" in _block(win, "function _emptyPane(g) {")
    css = (ROOT / "static" / "style.css").read_text(encoding="utf-8")
    for cls in (".cde-welcome-acts", ".cde-welcome-recent", ".cde-welcome-proj", ".cde-welcome-path"):
        assert cls in css, cls


# ── keyboard and screen readers ────────────────────────────────────────────


def test_focus_goes_back_where_it_was_when_a_palette_or_dialog_closes():
    win = _src("codeWindow.js")
    close = _block(win, "function _closeLayer() {")
    assert "back.focus(" in close and "back.isConnected" in close
    opener = _block(win, "function _openLayer(layer) {")
    assert "layer._back" in opener
    # Every palette, menu and dialog opens the layer the one way.
    assert win.count("_openLayer(layer);") >= 4
    assert win.count("layer.hidden = false;") == 1   # inside `_openLayer` itself


def test_the_tree_says_where_each_row_sits_and_completions_are_read_out():
    win = _src("codeWindow.js")
    tree = _block(win, "function _renderTree() {")
    for attr in ("aria-level", "aria-setsize", "aria-posinset", "aria-selected"):
        assert f"'{attr}'" in tree, attr
    assert "aria-live" in win and "a11y-visually-hidden" in win
    assert "announce: (text) => _announce(" in win
    cc = _src("codeComplete.js")
    assert "if (deps.announce) deps.announce(text);" in cc
    # The ghost itself stays hidden from screen readers (it is announced instead).
    assert "span.setAttribute('aria-hidden', 'true');" in cc


# ── large folders ──────────────────────────────────────────────────────────


def test_a_folder_of_thousands_draws_a_page_at_a_time():
    win = _src("codeWindow.js")
    assert re.search(r"const TREE_PAGE = (\d+);", win)
    page = int(re.search(r"const TREE_PAGE = (\d+);", win).group(1))
    assert 100 <= page <= 1000
    tree = _block(win, "function _renderTree() {")
    assert "node.entries.slice(0, node.shown || TREE_PAGE)" in tree
    assert "node.shown = page.length + TREE_PAGE;" in tree
    assert "for (const e of node.entries)" not in tree


# ── format on save ─────────────────────────────────────────────────────────


def test_format_on_save_asks_the_files_server_first_and_says_when_none_can():
    win = _src("codeWindow.js")
    save = _block(win, "async function _save(doc) {")
    fmt = save.index("await _formatForSave(doc)")
    assert fmt < save.index("const st = _textState(doc);"), "the text saved is read after formatting"
    body = _block(win, "async function _formatForSave(doc) {")
    assert "_lspAsk(view, 'format', doc, 0)" in body
    assert "saidNoFormat" in body and "_say(" in body
    # A person who typed while the server worked keeps what they typed.
    assert "view.state.doc !== was" in body
