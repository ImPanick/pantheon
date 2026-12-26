# SPDX-License-Identifier: AGPL-3.0-or-later
"""A custom theme's name is a word, and the theme page shows it as text.

The theme editor saves a name as letters, digits and dashes. A theme the
assistant makes (`create_theme`) is saved and synced the same way, so its name
is held to the same rule on the server, and the theme page escapes a name and
its colours into the swatch it draws, whoever saved them.
"""

import asyncio
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from src.ai_interaction import do_ui_control

_ROOT = Path(__file__).resolve().parents[1]
_THEME = (_ROOT / "static" / "js" / "theme.js").read_text(encoding="utf-8")
_ESC = (_ROOT / "static" / "js" / "util" / "escapeHtml.js").as_uri()
_COLOURS = "#101010 #eeeeee #202020 #303030 #cc4444"


@pytest.mark.parametrize("asked,saved", [
    ("Sea-Glass", "sea-glass"),
    ("été", "été"),
    ('sea"><b>glass', "seabglass"),
    ('"<>"', "custom"),
])
def test_a_theme_the_assistant_makes_is_named_with_a_word(asked, saved):
    out = asyncio.run(do_ui_control(f"create_theme {asked} {_COLOURS}"))
    assert out.get("theme_name") == saved, out


@pytest.mark.skipif(not shutil.which("node"), reason="node is not on PATH")
def test_a_saved_themes_swatch_shows_its_name_and_colours_as_text():
    start = _THEME.index("userGrid.innerHTML = customEntries.map(")
    drawn = _THEME[start:_THEME.index(".join('');", start) + len(".join('');")]
    run = subprocess.run(["node", "--input-type=module", "-e", f"""
        import {{ esc }} from '{_ESC}';
        const userGrid = {{}}, activeName = 'x';
        const customEntries = [['a"><i>b', {{ bg: 'red"><i>', panel: '#111111', fg: '#eeeeee', red: '#cc4444' }}]];
        {drawn}
        console.log(JSON.stringify(userGrid.innerHTML));
    """], capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr
    html = json.loads(run.stdout.strip())
    assert "<i>" not in html
    assert 'data-theme="a&quot;&gt;&lt;i&gt;b"' in html
    assert '<span class="theme-swatch-name">a&quot;&gt;&lt;i&gt;b</span>' in html
    assert re.search(r'background:#111111"', html)
