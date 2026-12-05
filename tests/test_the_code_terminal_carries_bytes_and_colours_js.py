# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P3 (`B2322`) — the Code window's terminal panel
(`static/js/codeTerminal.js`) against the vendored xterm.js bundle
(`static/lib/xterm/xterm.min.js`), driven under node.

xterm's core needs no page to parse output, so the bytes a workstation
terminal sends are written into a real `Terminal` and read back from its
buffer. What is pinned, and why each is a defect if it breaks:

  * what a person types (any script, any emoji) reaches the workstation as
    its UTF-8 bytes, and a large paste survives the trip whole — a paste cut
    or garbled at 32 KB is a command run wrong;
  * the bytes read back from the workstation draw as the text they are,
    including a character split across two reads and wide characters, which
    is why the panel hands xterm bytes and never decodes them itself;
  * xterm's binary input (mouse reports in some programs) keeps its bytes;
  * the colours follow the app's theme: a dark background gets the ANSI set
    made for dark, a light one the set made for light, and the background,
    text and cursor are the app's own;
  * the bundle exports exactly what the panel imports.
"""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")

SCRIPT = r"""
import * as T from './codeTerminal.js';
import * as X from './xterm.min.js';
const out = {};
const dec = new TextDecoder();
const typed = 'héllo wörld ✓ 日本 🙂\r';
out.typed = dec.decode(T.b64ToBytes(T.textToB64(typed))) === typed;
const big = 'x'.repeat(200000) + '✓';
out.bigLen = T.b64ToBytes(T.textToB64(big)).length;
out.binary = Array.from(T.b64ToBytes(T.binaryToB64('\x1b[M \x21\xff')));

const term = new X.Terminal({ cols: 40, rows: 6, allowProposedApi: true });
term.loadAddon(new X.Unicode11Addon());
term.unicode.activeVersion = '11';
const bytes = new TextEncoder().encode('ok ✓ 日本\r\n\x1b[31mred\x1b[0m done');
const cut = 5;   // inside the three bytes of ✓
await new Promise((r) => term.write(T.b64ToBytes(T.bytesToB64(bytes.subarray(0, cut))), r));
await new Promise((r) => term.write(T.b64ToBytes(T.bytesToB64(bytes.subarray(cut))), r));
out.line0 = term.buffer.active.getLine(0).translateToString(true);
out.line1 = term.buffer.active.getLine(1).translateToString(true);
out.redFg = term.buffer.active.getLine(1).getCell(0).getFgColor();

const dark = T.themeFrom({ background: 'rgb(22, 24, 29)', foreground: 'rgb(212, 215, 220)', accent: '#7aa2f7' });
const light = T.themeFrom({ background: 'rgb(249, 249, 249)', foreground: 'rgb(43, 43, 43)' });
const none = T.themeFrom({});
out.dark = { dark: dark.dark, bg: dark.theme.background, fg: dark.theme.foreground, cursor: dark.theme.cursor, red: dark.theme.red };
out.light = { dark: light.dark, bg: light.theme.background, red: light.theme.red, cursor: light.theme.cursor };
out.none = { dark: none.dark, keys: Object.keys(none.theme).length };
out.lum = [T.luminance('#000000'), T.luminance('rgb(255,255,255)'), T.luminance('nonsense')];
out.exports = Object.keys(X).sort();
console.log(JSON.stringify(out));
"""


@pytest.fixture(scope="module")
def result(tmp_path_factory):
    d = tmp_path_factory.mktemp("code-terminal")
    shutil.copy(ROOT / "static" / "js" / "codeTerminal.js", d / "codeTerminal.js")
    shutil.copy(ROOT / "static" / "lib" / "xterm" / "xterm.min.js", d / "xterm.min.js")
    # The panel copies through the app's clipboard helper; nothing here copies.
    (d / "ui.js").write_text("export default { copyToClipboard() {} };\n", encoding="utf-8")
    (d / "run.mjs").write_text(SCRIPT, encoding="utf-8")
    done = subprocess.run(["node", "run.mjs"], cwd=d, capture_output=True, text=True, timeout=120)
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout.strip().splitlines()[-1])


def test_what_is_typed_and_pasted_reaches_the_workstation_as_its_utf8(result):
    assert result["typed"] is True
    assert result["bigLen"] == 200000 + 3
    assert result["binary"] == [0x1B, 0x5B, 0x4D, 0x20, 0x21, 0xFF]


def test_what_the_workstation_prints_draws_as_text_even_split_mid_character(result):
    assert result["line0"] == "ok ✓ 日本"
    assert result["line1"] == "red done"
    assert result["redFg"] == 1   # ANSI red, by number, for the theme to colour


def test_the_colours_follow_the_apps_theme(result):
    assert result["dark"] == {"dark": True, "bg": "rgb(22, 24, 29)", "fg": "rgb(212, 215, 220)",
                              "cursor": "#7aa2f7", "red": "#f0717a"}
    assert result["light"]["dark"] is False and result["light"]["bg"] == "rgb(249, 249, 249)"
    assert result["light"]["red"] == "#c2232f" and result["light"]["cursor"] == "rgb(43, 43, 43)"
    assert result["none"]["dark"] is True and result["none"]["keys"] == 5 + 16
    assert result["lum"][0] == 0 and result["lum"][1] == 1 and result["lum"][2] is None


def test_the_bundle_exports_what_the_panel_uses(result):
    assert result["exports"] == ["FitAddon", "SearchAddon", "Terminal", "Unicode11Addon", "WebglAddon"]
    panel = (ROOT / "static" / "js" / "codeTerminal.js").read_text(encoding="utf-8")
    for name in result["exports"]:
        assert f"lib.{name}" in panel, name
