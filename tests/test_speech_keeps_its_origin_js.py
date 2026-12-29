# SPDX-License-Identifier: AGPL-3.0-or-later
"""B3301: queued speech retains provenance and uses a device-local browser voice."""
import shutil
from pathlib import Path

import pytest

from tests.helpers.voice_call_sandbox import build, run

pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="node is required")


@pytest.fixture(scope="module")
def box(tmp_path_factory):
    box = build(tmp_path_factory.mktemp("speech-origin"))
    source = Path(__file__).resolve().parents[1] / "static" / "js"
    (box / "tts-ai.js").write_text((source / "tts-ai.js").read_text())
    # Cosmetic/settings dependencies only; the manager and its queue are real.
    (box / "appConfig.js").write_text("export const getSettings = () => ({});\n")
    (box / "icons.js").write_text("export const playIcon = () => ''; export const stopIcon = () => '';\n")
    (box / "presets.js").write_text("export const markUnreached = () => {}; export const quietIfUnreached = () => false;\n")
    return box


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


def test_pausing_while_policy_is_read_does_not_resume_native_speech(box):
    result = run(box, """
      const { CallSpeaker } = await import('./voiceCall.js');
      let release, resumes = 0;
      const queued = [];
      const synth = { paused: false, getVoices: () => [], pause() { this.paused = true; },
        resume() { resumes += 1; this.paused = false; }, speak(u) { queued.push(this.paused); }, cancel() {} };
      const speaker = new CallSpeaker({ mode: 'browser', synth, Utterance: class {},
        fetchImpl: () => new Promise((resolve) => { release = () => resolve({ ok: true, json: async () => ({ local_only: false }) }); }),
      });
      speaker.enqueue(['A fixture sentence.']); speaker.pause(); release();
      await flush();
      out.before = resumes; out.queued = queued;
      speaker.resume(); out.after = resumes;
      speaker.stop();
    """)
    assert result == {"before": 0, "queued": [True], "after": 1}


def test_overlapping_streams_do_not_relabel_delayed_text(box):
    result = run(box, """
      globalThis.window = { addEventListener() {}, dispatchEvent() {}, sessionModule: { getCurrentSessionId: () => '' } };
      globalThis.document = { getElementById: () => null };
      globalThis.fetch = async () => ({ ok: true, json: async () => ({ provider: 'disabled', available: false }) });
      const { AITTSManager } = await import('./tts-ai.js');
      await flush();
      const manager = window.aiTTSManager;
      manager.speaks = true; manager.autoPlay = true;
      manager._createPlaceholderButton = () => ({});
      const sent = [], ticks = [];
      manager.enqueue = (text, button, reset, context) => sent.push({ text, origin: context.sessionId });
      globalThis.setTimeout = (fn) => { ticks.push(fn); return ticks.length; };
      globalThis.clearTimeout = () => {};
      const privateTurn = manager.streamingStart({ sessionId: 'private-chat' });
      manager.streamingUpdate('A private fixture sentence waits for its timer.', privateTurn);
      const plainTurn = manager.streamingStart({ sessionId: 'plain-chat' });
      manager.streamingUpdate('An ordinary fixture sentence belongs to this chat. More is coming', plainTurn);
      // A callback that was already queued is still held to its old stream.
      ticks.forEach((fn) => fn());
      manager.streamingUpdate('A late private fixture sentence.', privateTurn);
      manager.streamingEnd('A private final fixture sentence.', privateTurn);
      out.sent = sent;
    """)
    assert result["sent"]
    assert all(item["origin"] == "plain-chat" for item in result["sent"])
    assert all("private fixture" not in item["text"] for item in result["sent"])
