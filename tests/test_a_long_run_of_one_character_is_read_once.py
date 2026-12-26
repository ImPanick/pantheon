# SPDX-License-Identifier: AGPL-3.0-or-later
"""Text from a member, a model or a project's file is matched in time with its length.

`re` holds the interpreter for a whole match. A template on its way to everyone
is looked through for an address, a model's page is cleaned of its handlers,
and a project's agent file names tools with a star: in each, a run of one
character made the time grow with a power of its length.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src import code_agents, code_design, template_access

REPO = Path(__file__).resolve().parents[1]

RUNS = {
    "a template of one long word":
        "from src.template_access import _EMAIL as e; e.search('a' * 1_000_000)",
    "a page with a wide gap":
        "from src.code_design import clean_markup as c; c('<p>' + ' ' * 300_000 + 'x</p>')",
    "a page with a gap in a link":
        "from src.code_design import clean_markup as c; c('<a href=' + ' ' * 300_000 + 'x>y</a>')",
    "a tool named with stars":
        "from src.code_agents import agent_from as a; "
        "assert a('x.md', '---\\ntools:\\n  \"' + '*' * 60 + 'x\": false\\n---\\nWork.', source='s', path='p')",
}


@pytest.mark.parametrize("case", sorted(RUNS))
def test_the_time_follows_the_length(case):
    try:
        done = subprocess.run([sys.executable, "-c", RUNS[case]], cwd=REPO,
                              capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        pytest.fail(f"{case} was still being read after a minute")
    assert done.returncode == 0, done.stderr[-500:]


def test_what_is_found_is_what_was_found():
    for text, found in (("write to a.b+c@x.co now", True), ("éa@x.co", True), ("a@b", False),
                        ("@x.co", False), ("a@@x.co", False)):
        assert bool(template_access._EMAIL.search(text)) is found, text
    assert code_design.clean_markup('<p  onclick="a" onx=b id="c">t</p>') == '<p id="c">t</p>'
    assert code_design.clean_markup('<a href= " javascript:x">t</a>') == '<a href= "#">t</a>'
    for key, denied in (("web*", {"web_fetch", "web_search"}), ("web**", {"web_fetch", "web_search"}),
                        ("*fetch", {"web_fetch"}), ("b*h", {"bash"}), ("x*", set())):
        assert code_agents.tools_of({"tools": {key: False}})[1] == denied, key
