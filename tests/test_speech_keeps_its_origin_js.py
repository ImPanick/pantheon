# SPDX-License-Identifier: AGPL-3.0-or-later
"""B3301: queued speech retains provenance and uses a device-local browser voice."""
import shutil

import pytest

from tests.helpers.voice_call_sandbox import build, run

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is required")


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    return build(tmp_path_factory.mktemp("speech-origin"))


def test_the_origin_is_captured_when_server_speech_is_queued(box):
    result = run(box, """
      const { CallSpeaker } = await import('./voiceCall.js');
      let origin = 'source-chat';
      let privateTurn = true;
      globalThis.document = { getElementById: () => ({ checked: privateTurn }) };
      const sent = [];
      const player = { play: async () => {}, pause() {} };
      const speaker = new CallSpeaker({ mode: 'server', player, sessionId: () => origin,
        fetchImpl: async (url, opts) => { sent.push(JSON.parse(opts.body)); return { ok: true, blob: async () => ({}) }; },
        createUrl: () => 'blob:fixture', revokeUrl() {},
      });
      speaker.enqueue(['A fixture sentence.']);
      origin = 'later-chat'; privateTurn = false;
      await flush();
      out.sent = sent;
      speaker.stop();
    """)
    assert result["sent"][0]["session_id"] == "source-chat"
    assert result["sent"][0]["incognito"] is True


def test_restricted_browser_speech_uses_a_device_local_voice(box):
    result = run(box, """
      const { CallSpeaker } = await import('./voiceCall.js');
      const spoken = [], asked = [];
      const voices = [{ name: 'Cloud', localService: false }, { name: 'Device', localService: true }];
      const synth = { getVoices: () => voices, speak: (u) => spoken.push(u.voice.name) };
      const speaker = new CallSpeaker({ mode: 'browser', synth, Utterance: class { constructor(text) { this.text = text; } },
        voiceName: 'Cloud', sessionId: () => 'private-chat',
        fetchImpl: async (url) => { asked.push(url); return { ok: true, json: async () => ({ local_only: true }) }; },
      });
      speaker.enqueue(['A fixture sentence.']);
      await flush();
      out.spoken = spoken; out.asked = asked;
      speaker.stop();
    """)
    assert result["spoken"] == ["Device"]
    assert result["asked"] == ["/api/tts/policy?session_id=private-chat"]


def test_a_restricted_browser_with_no_local_voice_sends_no_words(box):
    result = run(box, """
      const { CallSpeaker } = await import('./voiceCall.js');
      const spoken = [], errors = [];
      const synth = { getVoices: () => [{ name: 'Cloud', localService: false }], speak: (u) => spoken.push(u.text) };
      const speaker = new CallSpeaker({ mode: 'browser', synth, Utterance: class {},
        sessionId: () => 'private-chat', onFailure: (why) => errors.push(why),
        fetchImpl: async () => ({ ok: true, json: async () => ({ local_only: true }) }),
      });
      speaker.enqueue(['A fixture sentence.']);
      await flush();
      out.spoken = spoken; out.errors = errors;
      speaker.stop();
    """)
    assert result["spoken"] == []
    assert any("device-local" in message for message in result["errors"])
