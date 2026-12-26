# SPDX-License-Identifier: AGPL-3.0-or-later
"""A drawing is read once to check it and once to caption it.

`src/svg_runtime.py` reads files of up to 8 MB that somebody else made. A
pattern that starts again from every place it could begin takes the square of
the file's length, and a match holds the interpreter, so one drawing's preview
held up everyone. Each case here is a file with one thing repeated in it; the
work is measured in processor time, in a process that can be stopped.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from src import svg_runtime

REPO = Path(__file__).resolve().parents[1]
SIZE = 1_000_000
SECONDS = 20

REPEATED = {
    "letters": ("<svg>", "a", ""),
    "dashed names": ("<svg>", "on-", ""),
    "style openings": ("<svg>", "url(", ""),
    "spaced style openings": ("<svg>", "url( ", ""),
    "titles": ("<svg>", "<title>", ""),
    "unfinished titles": ("<svg>", "<title", ">"),
    "labels": ("<svg>", "<text>", ""),
    "brackets in a title": ("<svg><title>", "<", "</title>"),
    "spaces in a style": ("<svg><style>url(", " ", ""),
}

RUN = """
import sys, time
from src import svg_runtime as s
before, part, after, size = sys.argv[1:5]
size = int(size)
body = (before + part * (size // len(part)) + after).encode()
start = time.process_time()
s.svg_refusal_reason(body, s.MAX_PREVIEW_SVG_BYTES, allow_data_images=True, allow_hyperlinks=True)
s.svg_caption_text(body)
print(time.process_time() - start)
"""


@pytest.mark.parametrize("case", sorted(REPEATED))
def test_the_time_a_drawing_takes_follows_its_size(case):
    try:
        done = subprocess.run([sys.executable, "-c", RUN, *REPEATED[case], str(SIZE)],
                              cwd=REPO, capture_output=True, text=True, timeout=120)
    except subprocess.TimeoutExpired:
        pytest.fail(f"a 1 MB drawing of {case} was still being read after two minutes")
    assert done.returncode == 0, done.stderr[-500:]
    assert float(done.stdout) < SECONDS


@pytest.mark.parametrize("name, refused", [
    (b"onload=", True), (b"onload \n=", True), (b"data-onload=", True), (b"on-x=", True),
    (b"a-on-x=", True), (b"ONCLICK=", True), (b"a.onload=", True),
    (b"on=", False), (b"xonload=", False), (b"_onload=", False), (b"on-load ", False),
])
def test_a_handler_is_known_wherever_it_stands_in_a_name(name, refused):
    body = b"<svg><g " + name + b'"x"></g></svg>'
    want = svg_runtime.SVG_REFUSAL_ACTIVE_CONTENT if refused else None
    assert svg_runtime.svg_refusal_reason(body) == want


@pytest.mark.parametrize("style, refused", [
    ("url(#a)", False), ('url( "#a" )', False), ("url(#a) url(#b )", False), ("url(", False),
    ("url(#a) url(//h/x)", True), ("url( '//h/x' )", True), ("url(url(#a)", True),
    ("url('#a' url(//h/x)", True), ("url (//h/x)", True),
])
def test_every_address_in_a_style_is_looked_at(style, refused):
    body = f"<svg><style>.a{{fill:{style}}}</style></svg>".encode()
    want = svg_runtime.SVG_REFUSAL_EXTERNAL_REF if refused else None
    assert svg_runtime.svg_refusal_reason(body) == want


def test_a_caption_keeps_its_order_and_its_words():
    body = (b"<svg><desc>Two</desc><title id='t'>One <tspan>part</tspan></title>"
            b"<text x='1'>a &lt; b</text><title>never closed<text>last</text></svg>")
    assert svg_runtime.svg_caption_text(body) == "Two\nOne part\na < b last"
