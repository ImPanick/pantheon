# SPDX-License-Identifier: AGPL-3.0-or-later
r"""`B2638` — with ElevenLabs as the voice, a voice chat plays each sentence
as it arrives.

The owner, 2026-12-21: *"Add ElevenLabs"*. ElevenLabs makes the sound on its
own servers, so a voice chat asks for each sentence with
`POST /api/tts/stream` (still two ahead of the one playing) and plays the
address it answers, while the rest of the sound arrives. Every other voice is
asked for whole, as before. Driven under node over
`tests/helpers/voice_call_sandbox.py`, as the other voice call cases are.
"""
from __future__ import annotations

import shutil

import pytest

from tests.helpers.voice_call_sandbox import build, run

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node binary not on PATH")


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return build(tmp_path_factory.mktemp("voicecall-stream"))


REPLY = "It is sunny in Paris today. Bring sunglasses. The river walk is lovely."


def _case(tts: dict) -> str:
    import json
    return """
        const h = setup({ tts: %s });
        await h.vc.start();
        await h.frames(SILENT, 25);
        h.setBusy(true);
        h.reply('start');
        h.reply('text', { text: %s });
        await flush();
        out.firstSrc = h.player.src;
        h.reply('end', { text: %s });
        h.setBusy(false);
        await flush();
        const srcs = [h.player.src];
        for (let i = 0; i < 6 && h.vc._call.speaker.busy; i++) { h.player.finish(); await flush(); srcs.push(h.player.src); }
        out.srcs = srcs.filter(Boolean);
        out.said = h.said;
        out.streamed = h.streamed;
        out.asked = h.log.filter((u) => u.startsWith('/api/tts/s') && !u.startsWith('/api/tts/stats'));
        h.vc.end('Voice chat ended.');
    """ % (json.dumps(tts), json.dumps(REPLY[:40] + " "), json.dumps(REPLY))


def test_with_elevenlabs_each_sentence_plays_from_the_address_the_server_streams_it_at(box):
    o = run(box, _case({"provider": "elevenlabs", "available": True, "streams": True}))
    assert " ".join(o["said"]) == REPLY and len(o["said"]) >= 2, "said a sentence at a time"
    assert o["streamed"] == o["said"], "every sentence was asked for as a stream"
    assert set(o["asked"]) == {"/api/tts/stream"}, "and none was fetched whole"
    assert o["srcs"][0] == "/api/tts/stream/t1", "the audio element plays the streamed address itself"
    assert all(s.startswith("/api/tts/stream/t") for s in o["srcs"])


def test_without_a_key_elevenlabs_is_fetched_whole_as_any_voice(box):
    # No key: the server's own voice speaks for it, a sentence at a time and whole.
    o = run(box, _case({"provider": "elevenlabs", "available": True, "streams": False}))
    assert o["streamed"] == []
    assert set(o["asked"]) == {"/api/tts/synthesize"}
    assert o["srcs"][0].startswith("blob:")


def test_another_voice_is_not_streamed(box):
    o = run(box, _case({"provider": "kokoro", "available": True, "streams": True}))
    assert o["streamed"] == []
    assert set(o["asked"]) == {"/api/tts/synthesize"}
