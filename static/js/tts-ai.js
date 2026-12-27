// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/tts-ai.js
// AI Text-to-Speech Module — supports server TTS and browser Web Speech API

import { getSettings } from './appConfig.js';
import { playIcon, stopIcon } from './icons.js';
import { markUnreached, quietIfUnreached } from './presets.js';   // `B1256`
import { speakableText, speechRequiresLocalVoice } from './speechText.js';   // `B1718`

// Apollo's orb (phase 6) ripples while a reply is read aloud: it hears that
// here. `pantheon:speaking` says when a voice starts and stops, with the audio
// element when there is one, so the orb can follow its loudness.
function speechContext(context = {}) {
    return {
        sessionId: context.sessionId ?? window.sessionModule?.getCurrentSessionId?.() ?? '',
        incognito: context.incognito ?? !!document.getElementById('incognito-toggle')?.checked,
    };
}

function _speaking(active, audio = null) {
    try {
        window.dispatchEvent(new CustomEvent('pantheon:speaking', { detail: { active: !!active, audio } }));
    } catch (_) { /* a listener that throws is its own problem */ }
}

/** Tell the orb when `audio` plays and stops. */
export function watchSpeaking(audio) {
    if (!audio || typeof audio.addEventListener !== 'function') return audio;
    audio.addEventListener('playing', () => _speaking(true, audio));
    for (const t of ['pause', 'ended', 'error']) audio.addEventListener(t, () => _speaking(false));
    return audio;
}

/** The same for the browser's own voice. */
export function watchUtterance(u) {
    if (!u) return u;
    const was = { start: u.onstart, end: u.onend, error: u.onerror };
    if (typeof u.addEventListener === 'function') {
        u.addEventListener('start', () => _speaking(true));
        u.addEventListener('end', () => _speaking(false));
        u.addEventListener('error', () => _speaking(false));
    } else {
        u.onstart = (e) => { _speaking(true); if (was.start) was.start(e); };
    }
    return u;
}

class AITTSManager {
    constructor() {
        this._speechGeneration = 0;
        this.currentAudio = null;
        this.isPlaying = false;
        this.available = false;
        this.useBrowserTTS = false;
        this.browserVoice = '';
        this.playbackSpeed = 1;
        this._provider = 'disabled';
        this.autoPlay = false;
        // `B1730`. Whether a voice can speak to this person at all (`speaks`),
        // apart from the read-aloud button under each reply (`available`,
        // which an admin switches): Conversation needs only the first. `off`
        // is speech turned off on the server; `reason` says why it cannot;
        // `checked` is that the server has been asked once.
        this.speaks = false;
        this.off = false;
        this.reason = '';
        this.checked = false;
        this.voiceKey = '';
        this.cache = new Map(); // Client-side audio cache

        // Queue for sequential auto-play
        this._queue = [];       // Array of { text, button, resetFn }
        this._processing = false;

        // Streaming sentence-by-sentence TTS state
        this._streamSentencesSent = 0;  // chars of plain text already queued
        this._streamActive = false;
        this._streamButton = null;
        this._streamResetFn = null;
        this._streamDebounceTimer = null;

        // Check if TTS service is available
        this.checkAvailability();
    }

    async checkAvailability({ warm = false } = {}) {
        let readAloud = false;
        try {
            // Check user setting first — if TTS is disabled in settings, don't show buttons.
            // settings.js re-calls this right after saving TTS settings; it invalidates
            // the shared cache before doing so, so this still sees the new value.
            try {
                const settings = await getSettings();
                if (settings.tts_enabled === false || settings.tts_provider === 'disabled') {
                    this.available = false;
                    this.speaks = false;
                    this.off = true;
                    this.reason = 'Speech is turned off on this server (Settings → Voice).';
                    this._provider = 'disabled';
                    return;
                }
                // `B1718`: the button under each reply only while the
                // read-aloud switch is on (Settings → Voice). A voice chosen
                // for voice chat is not the owner asking for read-aloud back.
                // `B1730`: the voice is asked about either way, for
                // Conversation, which is each person's own.
                readAloud = settings.tts_read_aloud === true;
            } catch {}
            this.off = false;

            // `B1730`: the voice this person hears, theirs when they chose
            // one; `warm` loads it now, for a reply about to be said.
            const response = await markUnreached(fetch('/api/tts/stats' + ((warm || this.autoPlay) ? '?warm=1' : ''),
                                                       { credentials: 'same-origin' }));
            const stats = await response.json();
            this.speaks = !!(stats.available && stats.ready);
            this.reason = String(stats.unavailable_reason || '');
            this.playbackSpeed = stats.speed || 1;
            this._provider = stats.provider || 'disabled';

            if (stats.provider === 'browser') {
                this.useBrowserTTS = true;
                this.browserVoice = stats.voice || '';
                this.speaks = 'speechSynthesis' in window;
                if (!this.speaks) {
                    this.reason = 'This browser cannot speak.';
                    console.warn('TTS: browser mode selected but speechSynthesis not supported');
                }
            } else if (this.speaks) {
                this.useBrowserTTS = false;
            } else {
                console.warn('TTS: not available');
            }
            // A clip said in another voice is not this voice's.
            const key = [stats.provider, stats.voice, stats.speed].join('|');
            if (this.voiceKey && key !== this.voiceKey) this.clearCache();
            this.voiceKey = key;
            this.available = this.speaks && readAloud;
        } catch (error) {
            // `B1256`: offline is the page's news, said once (`presets.js`).
            if (!quietIfUnreached(error, 'Speech')) {
                console.error('Failed to check TTS availability:', error);
            }
            this.available = false;
            this.speaks = false;
        } finally {
            this.checked = true;
            // `B1730`. The Conversation chip and Settings → Conversation hear it.
            try {
                window.dispatchEvent(new CustomEvent('pantheon:speech', {
                    detail: { speaks: this.speaks, off: this.off, reason: this.reason, provider: this._provider },
                }));
            } catch (_) { /* no window to tell */ }
        }
    }

    extractPlainText(content) {
        // `B1718`. What a person reading the reply out would say, from
        // `speechText.js`, which the voice chat speaks with too. This parsed
        // the model's text as HTML in a detached <div>, where an
        // `<img onerror>` in a reply ran.
        return speakableText(String(content || ''));
    }

    getCacheKey(text) {
        // Simple hash function for cache key
        let hash = 0;
        for (let i = 0; i < text.length; i++) {
            const char = text.charCodeAt(i);
            hash = ((hash << 5) - hash) + char;
            hash = hash & hash;
        }
        return hash.toString(36);
    }

    async synthesize(text, onProgress = null, context = {}) {
        context = speechContext(context);
        // `B1730`: whenever a voice can speak, read-aloud button or not
        // (Conversation says replies without one).
        if (!this.speaks) {
            throw new Error(this.reason || 'AI TTS service not available');
        }

        const plainText = this.extractPlainText(text);

        if (!plainText) {
            throw new Error('No text to synthesize');
        }

        // Browser TTS doesn't use synthesize — handled directly in play()
        if (this.useBrowserTTS) {
            return '__browser_tts__';
        }

        const cacheKey = this.getCacheKey((context.sessionId || '') + '|' + plainText);

        // Check cache first
        if (this.cache.has(cacheKey)) {
            return this.cache.get(cacheKey);
        }

        try {
            if (onProgress) onProgress('synthesizing');

            const response = await fetch('/api/tts/synthesize', {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                },
                // `B2097`: a Nobody reply is spoken and not kept in the speech cache.
                body: JSON.stringify(Object.assign({
                    text: plainText,
                    session_id: context.sessionId || null,
                    format: 'audio'
                }, context.incognito ? { incognito: true } : {}))
            });

            if (!response.ok) {
                const error = await response.json();
                throw new Error(error.detail?.message || 'Synthesis failed');
            }

            const audioBlob = await response.blob();
            const audioUrl = URL.createObjectURL(audioBlob);

            // Cache the result
            this.cache.set(cacheKey, audioUrl);

            if (onProgress) onProgress('complete');

            return audioUrl;

        } catch (error) {
            if (onProgress) onProgress('error');
            throw error;
        }
    }

    _findBrowserVoice() {
        if (!this.browserVoice) return null;
        const voices = window.speechSynthesis.getVoices();
        const target = this.browserVoice.toLowerCase();
        // Try exact match first, then partial
        return voices.find(v => v.name.toLowerCase() === target) ||
               voices.find(v => v.name.toLowerCase().includes(target)) ||
               null;
    }

    async play(text, context = {}) {
        context = speechContext(context);
        // Stop current audio if playing
        this.stop();

        const plainText = this.extractPlainText(text);
        if (!plainText) return;

        if (this.useBrowserTTS) {
            return this._playBrowser(plainText, context);
        }

        try {
            const audioUrl = await this.synthesize(text, null, context);

            this.currentAudio = watchSpeaking(new Audio(audioUrl));
            await this.currentAudio.play();
            this.isPlaying = true;
            // Note: onended should be set by the caller (addAITTSButton)
            // to reset button state when audio finishes

        } catch (error) {
            console.error('Failed to play audio:', error);
            throw error;
        }
    }

    async _playBrowser(plainText, context = {}) {
        const generation = this._speechGeneration;
        const localOnly = await speechRequiresLocalVoice(context.sessionId);
        if (generation !== this._speechGeneration) return;
        const picked = this._findBrowserVoice();
        const voice = localOnly
            ? (picked?.localService ? picked : (window.speechSynthesis.getVoices() || []).find((v) => v.localService))
            : picked;
        if (localOnly && !voice) throw new Error('This chat needs a device-local voice. Choose a voice on this server.');
        return new Promise((resolve, reject) => {
            const utterance = watchUtterance(new SpeechSynthesisUtterance(plainText));
            if (voice) utterance.voice = voice;
            utterance.rate = this.playbackSpeed;

            utterance.onend = () => {
                this.isPlaying = false;
                resolve();
            };
            utterance.onerror = (e) => {
                this.isPlaying = false;
                reject(new Error('Browser TTS error: ' + e.error));
            };

            window.speechSynthesis.speak(utterance);
            this.isPlaying = true;
        });
    }

    stop() {
        this._speechGeneration += 1;
        // Cancel streaming TTS
        this._streamActive = false;
        if (this._streamDebounceTimer) {
            clearTimeout(this._streamDebounceTimer);
            this._streamDebounceTimer = null;
        }
        this._streamSentencesSent = 0;

        // Clear the entire queue and reset all queued buttons
        for (const item of this._queue) {
            if (item.resetFn) item.resetFn();
        }
        this._queue = [];
        this._processing = false;

        if (this.useBrowserTTS) {
            window.speechSynthesis.cancel();
            this.isPlaying = false;
        }
        if (this.currentAudio) {
            this.currentAudio.pause();
            this.currentAudio.currentTime = 0;
            this.currentAudio = null;
            this.isPlaying = false;
        }
    }

    /**
     * Enqueue a message for auto-play. Plays sequentially — each message
     * finishes before the next starts. Stopping any message clears the queue.
     */
    enqueue(text, button, resetFn, context = {}) {
        this._queue.push({ text, button, resetFn, context: speechContext(context) });
        if (!this._processing) {
            this._processQueue();
        }
    }

    async _processQueue() {
        if (this._processing) return;
        this._processing = true;

        while (this._queue.length > 0) {
            const item = this._queue[0];
            try {
                await this._playQueueItem(item);
            } catch (err) {
                console.error('TTS queue item error:', err);
            }
            if (this._queue.length > 0 && this._queue[0] === item) {
                this._queue.shift();
            }
            if (!this._processing) return;
        }

        this._processing = false;
    }

    async _playQueueItem(item) {
        const { text, button, resetFn, context } = item;
        const ICON_LOADING = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><circle cx="12" cy="12" r="9" stroke-dasharray="42" stroke-dashoffset="12" stroke-linecap="round"><animateTransform attributeName="transform" type="rotate" from="0 12 12" to="360 12 12" dur="0.8s" repeatCount="indefinite"/></circle></svg>';
        var ICON_STOP = stopIcon({ size: 14 });

        button.innerHTML = ICON_LOADING;
        button.classList.add('loading');
        button.style.color = '#ccc';
        button.title = 'Loading...';

        try {
            if (!this._processing) return;

            const audioUrl = await this.synthesize(text, null, context);

            if (!this._processing) return;

            button.innerHTML = ICON_STOP;
            button.classList.remove('loading');
            button.classList.add('playing');
            button.title = 'Stop';

            if (this.useBrowserTTS) {
                const plainText = this.extractPlainText(text);
                await this._playBrowser(plainText, context);
            } else {
                if (this.currentAudio) {
                    this.currentAudio.pause();
                    this.currentAudio = null;
                }

                await new Promise((resolve, reject) => {
                    const audio = watchSpeaking(new Audio(audioUrl));
                    if (this._provider === 'local' && this.playbackSpeed !== 1) {
                        audio.playbackRate = this.playbackSpeed;
                    }
                    this.currentAudio = audio;
                    audio.onended = () => {
                        this.isPlaying = false;
                        if (this.currentAudio === audio) this.currentAudio = null;
                        resolve();
                    };
                    audio.onerror = (e) => {
                        this.isPlaying = false;
                        if (this.currentAudio === audio) this.currentAudio = null;
                        reject(new Error('Audio playback error'));
                    };
                    audio.onpause = () => {
                        if (this.currentAudio !== audio) {
                            resolve();
                        }
                    };
                    audio.play().then(() => {
                        this.isPlaying = true;
                    }).catch(reject);
                });
            }
        } finally {
            if (resetFn) resetFn();
        }
    }

    // ── Streaming TTS (sentence-by-sentence) ──

    streamingStart(context = {}) {
        if (this._streamDebounceTimer) clearTimeout(this._streamDebounceTimer);
        this._streamDebounceTimer = null;
        this._streamContext = speechContext(context);
        this._streamSentencesSent = 0;
        this._streamActive = true;
        this._streamButton = null;
        this._streamResetFn = null;
        return this._streamContext;
    }

    streamingUpdate(accumulatedText, context = this._streamContext) {
        if (context !== this._streamContext) return;
        if (!this._streamActive || !this.speaks || !this.autoPlay) return;
        if (this._streamDebounceTimer) return;
        this._streamDebounceTimer = setTimeout(() => {
            if (context !== this._streamContext) return;
            this._streamDebounceTimer = null;
            this._processStreamingSentences(accumulatedText, context);
        }, 150);
    }

    _processStreamingSentences(accumulatedText, context = this._streamContext) {
        if (context !== this._streamContext) return;
        if (!this._streamActive) return;

        var text = accumulatedText
            .replace(/```[\s\S]*?```/g, '')
            .replace(/```[\s\S]*$/g, '');

        var plainText = this.extractPlainText(text);
        if (!plainText || plainText.length <= this._streamSentencesSent) return;

        var newRegion = plainText.substring(this._streamSentencesSent);

        var sentences = [];
        var current = '';
        for (var i = 0; i < newRegion.length; i++) {
            current += newRegion[i];
            var ch = newRegion[i];
            var next = newRegion[i + 1];
            if ((ch === '.' || ch === '!' || ch === '?') && next && /\s/.test(next)) {
                var lastWord = current.trim().split(/\s/).pop() || '';
                if (/^\d+\.$/.test(lastWord)) continue;
                if (/^[A-Z][a-z]?\.$/.test(lastWord)) continue;
                sentences.push(current.trim());
                current = '';
            }
        }

        if (sentences.length === 0) return;

        var advancedChars = 0;
        for (var j = 0; j < sentences.length; j++) {
            var sentence = sentences[j];
            if (sentence.length < 15) {
                advancedChars += sentence.length + 1;
                continue;
            }
            var btn = this._streamButton || this._createPlaceholderButton();
            var resetFn = this._streamResetFn || function() {};
            this.enqueue(sentence, btn, resetFn, this._streamContext);
            advancedChars += sentence.length + 1;
        }

        this._streamSentencesSent += advancedChars;
    }

    /** `B1730`. A button for a reply that has no read-aloud button of its
     *  own (the switch for it is off), so Conversation's queue has something
     *  to show its state on and stop with. */
    placeholderButton() {
        return this._createPlaceholderButton();
    }

    _createPlaceholderButton() {
        var btn = document.createElement('button');
        btn.style.display = 'none';
        btn.className = 'ai-tts-button streaming-placeholder';
        return btn;
    }

    streamingAttachButton(button, resetFn, context = this._streamContext) {
        if (context !== this._streamContext) return;
        this._streamButton = button;
        this._streamResetFn = resetFn;
        for (var i = 0; i < this._queue.length; i++) {
            if (this._queue[i].button && this._queue[i].button.classList.contains('streaming-placeholder')) {
                this._queue[i].button = button;
                this._queue[i].resetFn = resetFn;
            }
        }
    }

    streamingEnd(finalText, context = this._streamContext) {
        if (context !== this._streamContext) return;
        if (!this._streamActive) return;
        this._streamActive = false;
        if (this._streamDebounceTimer) {
            clearTimeout(this._streamDebounceTimer);
            this._streamDebounceTimer = null;
        }

        var text = finalText
            .replace(/```[\s\S]*?```/g, '')
            .replace(/```[\s\S]*$/g, '');

        var plainText = this.extractPlainText(text);
        if (!plainText) return;

        var remaining = plainText.substring(this._streamSentencesSent).trim();
        if (remaining.length >= 15) {
            var btn = this._streamButton || this._createPlaceholderButton();
            var resetFn = this._streamResetFn || function() {};
            this.enqueue(remaining, btn, resetFn, this._streamContext);
        }
        this._streamSentencesSent = 0;
    }

    clearCache() {
        for (const url of this.cache.values()) {
            URL.revokeObjectURL(url);
        }
        this.cache.clear();
    }
}

// Create global AI TTS manager instance
window.aiTTSManager = new AITTSManager();

// Function to add AI TTS button to a message element's action bar
export function addAITTSButton(messageElement, text, sessionId = null) {
    const context = speechContext({ sessionId: sessionId ?? window.sessionModule?.getCurrentSessionId?.() ?? '' });
    if (!window.aiTTSManager.available || window.aiTTSManager._provider === 'disabled') {
        return;
    }

    if (messageElement.querySelector('.ai-tts-button')) {
        return;
    }

    // Find the msg-actions container in the footer
    const actions = messageElement.querySelector('.msg-actions');
    if (!actions) return;

    var ICON_PLAY = playIcon({ size: 14 });
    var ICON_STOP = stopIcon({ size: 14 });
    var ICON_LOADING = '<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5"><circle cx="12" cy="12" r="9" stroke-dasharray="42" stroke-dashoffset="12" stroke-linecap="round"><animateTransform attributeName="transform" type="rotate" from="0 12 12" to="360 12 12" dur="0.8s" repeatCount="indefinite"/></circle></svg>';

    const playButton = document.createElement('button');
    playButton.className = 'ai-tts-button';
    playButton.type = 'button';
    playButton.title = 'Read aloud';
    playButton.innerHTML = ICON_PLAY;
    playButton.style.cssText = 'background:none;border:none;color:#6b7280;cursor:pointer;padding:2px 6px;border-radius:4px;transition:color .15s;line-height:1;display:inline-flex;align-items:center;';

    playButton.addEventListener('mouseenter', () => { playButton.style.color = '#ccc'; });
    playButton.addEventListener('mouseleave', () => {
        if (!playButton.classList.contains('playing') && !playButton.classList.contains('loading')) playButton.style.color = '#6b7280';
    });

    function resetButton() {
        playButton.innerHTML = ICON_PLAY;
        playButton.classList.remove('playing', 'loading');
        playButton.style.color = '#6b7280';
        playButton.title = 'Read aloud';
    }

    playButton.addEventListener('click', async (e) => {
        e.stopPropagation();
        const mgr = window.aiTTSManager;

        if (mgr.isPlaying || mgr._processing) {
            mgr.stop();
            resetButton();
            return;
        }

        mgr.enqueue(text, playButton, resetButton, context);
    });

    actions.appendChild(playButton);
}

// Stop audio when navigating away
window.addEventListener('beforeunload', () => {
    if (window.aiTTSManager) {
        window.aiTTSManager.stop();
    }
});

export { AITTSManager };

const ttsModule = { AITTSManager, addAITTSButton };
export default ttsModule;
