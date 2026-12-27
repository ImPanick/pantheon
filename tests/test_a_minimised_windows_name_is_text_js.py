# SPDX-License-Identifier: AGPL-3.0-or-later
"""A minimised window's chip shows the window's name as the text it is.

A window can be named for what it holds — a task's chat is *Task: …*, with a
title a person or an agent wrote. The chip is built as markup, so the name is
escaped into it, like the chip's own tooltip and spoken name already were.
"""

import json
import shutil

import pytest

from tests.test_the_workbench_window_js import _DOCK_PREAMBLE, dock  # noqa: F401 - the real modalManager.js
from test_tool_effect_surfaces_js import _run

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is not on PATH")


@pytest.mark.parametrize("name,drawn", [
    ("Task: Fix <b> in the header", "Task: Fix &lt;b&gt; in the header"),
    ('Task: "R&D"', "Task: &quot;R&amp;D&quot;"),
    ("Task: Plan the week", "Task: Plan the week"),
])
def test_the_chip_draws_the_name_as_text(dock, name, drawn):  # noqa: F811
    o = _run(dock, _DOCK_PREAMBLE, """
        const modal = document.body.appendChild(new Node('div'));
        modal.setAttribute('id', 'task-chat-1');
        modal.className = 'modal';
        const content = modal.appendChild(new Node('div'));
        content.className = 'modal-content';
        content.appendChild(new Node('div')).className = 'modal-header';
        Modals.register('task-chat-1', { label: %s, icon: '', restoreFn() {}, closeFn() {} });
        Modals.minimize('task-chat-1');
        const chip = document.getElementById('minimized-dock').querySelectorAll('.minimized-dock-chip')
          .find((c) => c.dataset.modalId === 'task-chat-1');
        console.log(JSON.stringify({ html: chip.querySelector('.minimized-dock-restore')._writtenHtml, title: chip.title }));
    """ % json.dumps(name))
    assert f'<span class="minimized-dock-label">{drawn}</span>' in o["html"]
    assert o["title"] == f"Restore {name}"
