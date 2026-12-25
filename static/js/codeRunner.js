// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/codeRunner.js

import * as uiModule from './ui.js';
import { failureOf, failureExplanationHtml } from './agentThread.js';   // `B2340`

/**
 * In-browser code runner for Python (Pyodide), JavaScript, and HTML
 */


/**
 * Get or create an output panel below the <pre> element
 */
function getOrCreatePanel(pre) {
  let panel = pre.nextElementSibling;
  if (panel && panel.classList.contains('code-runner-output')) {
    panel.innerHTML = '';
    panel.style.display = 'block';
    return panel;
  }
  panel = document.createElement('div');
  panel.className = 'code-runner-output';
  // Read out when the run's result arrives.
  panel.setAttribute('role', 'status');
  pre.parentNode.insertBefore(panel, pre.nextSibling);
  return panel;
}

/**
 * Show a loading message in the panel
 */
function showLoading(panel, msg) {
  panel.innerHTML = `<div class="code-runner-loading">${msg}</div>`;
}

/**
 * Show output text in the panel
 */
function showOutput(panel, text, isError) {
  const el = document.createElement('pre');
  el.className = isError ? 'code-runner-pre code-runner-error' : 'code-runner-pre';
  el.textContent = text;
  panel.innerHTML = '';
  panel.appendChild(el);
  // Copy button — visible labeled pill at the top-right of the panel
  // itself (no separate footer / divider, no tiny icon corner).
  if (text) {
    const cbtn = document.createElement('button');
    cbtn.type = 'button';
    cbtn.className = 'code-runner-copy-inline';
    cbtn.innerHTML = '<svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" style="vertical-align:-2px;margin-right:4px;"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>Copy';
    cbtn.addEventListener('click', async (e) => {
      e.stopPropagation();
      e.preventDefault();
      // `B59`. This file argued the right order in a comment and implemented
      // it twice; the mechanism is now one function and the comment moved with
      // it.
      const ok = await uiModule.copyText(text);
      if (uiModule.showToast) uiModule.showToast(ok ? 'Copied' : 'Copy failed');
      const orig = cbtn.innerHTML;
      cbtn.textContent = ok ? 'Copied!' : 'Copy failed';
      setTimeout(() => { cbtn.innerHTML = orig; }, 1500);
    });
    // Button lives directly in the panel — no wrapping bar. The panel is
    // position:relative so the button can sit absolute-top-right of it.
    panel.appendChild(cbtn);
  }
  // `B2522`: an error stays until the code is run again. It used to vanish
  // after seven seconds, before a screen reader (or a slow reader) got to it.
}

/**
 * Legacy absolute-positioned copy button — replaced by the inline bar in
 * showOutput. Kept here as no-op so any earlier callers don't crash.
 */
function addCopyBtn_unused(panel, text) {
  if (!text) return;
  const btn = document.createElement('button');
  btn.type = 'button';  // Default <button> type is 'submit' — explicit "button" avoids any accidental form submission.
  btn.className = 'code-runner-copy';
  btn.title = 'Copy output';
  btn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2"/><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"/></svg>';
  btn.addEventListener('click', async (e) => {
    e.stopPropagation();
    e.preventDefault();
    // `B59`. The argument this comment used to make is now made in `ui.js`,
    // where every caller can benefit from it: synchronous `execCommand` first
    // so the copy happens inside the user's gesture, the clipboard API only as
    // a backup. This was the file that had it right, and having it right in
    // one file is what `Law 14` calls the problem.
    const ok = await uiModule.copyText(text);
    if (uiModule && uiModule.showToast) {
      uiModule.showToast(ok ? 'Copied' : 'Copy failed');
    }
    const _orig = btn.innerHTML;
    btn.innerHTML = '<svg width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.5" stroke-linecap="round" stroke-linejoin="round"><polyline points="20 6 9 17 4 12"/></svg>';
    btn.classList.add('copied');
    setTimeout(() => { btn.innerHTML = _orig; btn.classList.remove('copied'); }, 1500);
  });
  panel.prepend(btn);
}

/**
 * Add a collapse/close button to the panel.
 * Disabled \u2014 the run-output panel is now closed via the unified Code\u2194Run
 * toggle in the editor footer, so a separate X was redundant + cluttered.
 */
function addCloseBtn(_panel) { /* no-op */ }

/**
 * `B1474`. Python in the person's own browser, for anyone without the server
 * shell (`/api/shell/exec` is an admin's). Pyodide is vendored at
 * `/static/lib/pyodide/` (`P16-07`) and had never run: this used to load it
 * into the app's own page, where a block could `import js` and act as the
 * person in this app. It runs in `/python-sandbox` now — an opaque
 * origin with no cookie and no reach into this window, on a Worker of its own
 * — kept warm between runs, and a run that overstays is stopped by removing
 * the frame, which the old in-page runner could not do at all.
 */
const PY_LOAD_TIMEOUT_MS = 120000;  // the first run loads ~10 MB
const PY_RUN_TIMEOUT_MS = 10000;
let _pySandbox = null;
let _pyRunSeq = 0;

function _pythonSandbox() {
  if (_pySandbox) return _pySandbox;
  const iframe = document.createElement('iframe');
  iframe.sandbox = 'allow-scripts';
  iframe.style.display = 'none';
  iframe.setAttribute('aria-hidden', 'true');
  iframe.src = '/python-sandbox';
  const ready = new Promise((resolve) => {
    const onReady = (e) => {
      if (e.source !== iframe.contentWindow || !e.data || e.data.type !== 'ready') return;
      window.removeEventListener('message', onReady);
      resolve();
    };
    window.addEventListener('message', onReady);
  });
  document.body.appendChild(iframe);
  _pySandbox = { iframe, ready };
  return _pySandbox;
}

function _stopPythonSandbox() {
  if (_pySandbox && _pySandbox.iframe.parentNode) _pySandbox.iframe.remove();
  _pySandbox = null;
}

/**
 * Run Python code in the sandboxed Pyodide frame.
 */
export async function runPython(code, panel) {
  showLoading(panel, 'Loading Python runtime (first time ~10 MB)...');
  const box = _pythonSandbox();
  const id = ++_pyRunSeq;
  const outcome = await new Promise((resolve) => {
    let timer = setTimeout(() => finish({ error: 'The Python runtime did not load.' }), PY_LOAD_TIMEOUT_MS);
    function finish(result) {
      clearTimeout(timer);
      window.removeEventListener('message', onMessage);
      window.removeEventListener('message', onFailed);
      resolve(result);
    }
    function onMessage(e) {
      if (e.source !== box.iframe.contentWindow || !e.data || e.data.id !== id) return;
      if (e.data.type === 'started') {
        showLoading(panel, 'Running...');
        clearTimeout(timer);
        timer = setTimeout(() => {
          _stopPythonSandbox();
          finish({ error: `Execution timed out (${PY_RUN_TIMEOUT_MS / 1000} s) — the Python runtime was stopped.` });
        }, PY_RUN_TIMEOUT_MS);
      } else if (e.data.type === 'result') {
        finish(e.data);
      }
    }
    function onFailed(e) {
      if (e.source !== box.iframe.contentWindow || !e.data || e.data.type !== 'failed') return;
      window.removeEventListener('message', onFailed);
      _stopPythonSandbox();
      finish({ error: e.data.error || 'The Python runtime failed to start.' });
    }
    window.addEventListener('message', onMessage);
    window.addEventListener('message', onFailed);
    box.ready.then(() => box.iframe.contentWindow.postMessage({ type: 'run', id, code }, '*'));
  });
  panel.innerHTML = '';
  if (outcome.error) showOutput(panel, outcome.error, true);
  else if (outcome.stderr) showOutput(panel, (outcome.stdout || '') + outcome.stderr, true);
  else showOutput(panel, outcome.stdout || '(no output)', false);
  addCloseBtn(panel);
}

/** Python runs on the server for an admin, in the browser for everyone else. */
export function runPythonBlock(code, panel) {
  if (typeof window !== 'undefined' && window._isAdmin === true) return runServer(code, panel, 'python');
  return runPython(code, panel);
}

/**
 * Run JavaScript code in a sandboxed iframe
 */
export function runJavaScript(code, panel) {
  showLoading(panel, 'Running...');

  const iframe = document.createElement('iframe');
  iframe.style.display = 'none';
  iframe.sandbox = 'allow-scripts';
  document.body.appendChild(iframe);

  let settled = false;
  const cleanup = () => {
    if (iframe.parentNode) iframe.remove();
  };

  const failsafe = setTimeout(() => {
    if (!settled) {
      settled = true;
      showOutput(panel, 'Execution timed out (10 s)', true);
      addCloseBtn(panel);
      cleanup();
    }
  }, 15000);

  const onMessage = (e) => {
    if (e.source !== iframe.contentWindow) return;
    if (settled) return;
    settled = true;
    clearTimeout(failsafe);
    window.removeEventListener('message', onMessage);

    const data = e.data;
    panel.innerHTML = '';
    if (data.error) {
      showOutput(panel, data.error, true);
    } else if (data.logs && data.logs.length > 0) {
      showOutput(panel, data.logs.join('\n'), false);
    } else {
      showOutput(panel, '(no output)', false);
    }
    addCloseBtn(panel);
    cleanup();
  };

  window.addEventListener('message', onMessage);

  const wrappedCode = `
<!DOCTYPE html><html><body><script>
var _logs = [];
var _origLog = console.log;
console.log = function() { _logs.push([].map.call(arguments, function(a) { try { return typeof a === 'object' ? JSON.stringify(a) : String(a); } catch(e) { return String(a); } }).join(' ')); };
console.warn = function() { _logs.push('[warn] ' + [].map.call(arguments, String).join(' ')); };
console.error = function() { _logs.push('[error] ' + [].map.call(arguments, String).join(' ')); };
try {
  var _timer = setTimeout(function() { parent.postMessage({error:'Execution timed out (10 s)'},'*'); }, 10000);
  ${code.replace(/<\/script>/gi, '<\\/script>')}
  clearTimeout(_timer);
  parent.postMessage({logs: _logs}, '*');
} catch(e) {
  parent.postMessage({error: e.toString()}, '*');
}
<\/script></body></html>`;

  iframe.srcdoc = wrappedCode;
}

/**
 * Run code server-side via POST /api/shell/exec
 */
export async function runServer(code, panel, lang) {
  showLoading(panel, 'Running on server...');
  // Base64-encode the script so newlines survive the shell quoting intact.
  // JSON.stringify turns \n into literal \\n which python3 -c sees as backslash-n;
  // base64 avoids every quoting/escaping pitfall.
  const b64 = btoa(unescape(encodeURIComponent(code)));
  var command;
  if (lang === 'python' || lang === 'py') {
    command = `python3 -c "import base64; exec(base64.b64decode('${b64}').decode('utf-8'))"`;
  } else {
    command = `python3 -c "import base64, subprocess, sys; sys.exit(subprocess.run(['bash','-c',base64.b64decode('${b64}').decode('utf-8')]).returncode)"`;
  }
  try {
    var res = await fetch('/api/shell/exec', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ command: command }),
    });
    var data = await res.json();
    panel.innerHTML = '';
    if (data.stderr && data.stderr.trim()) {
      showOutput(panel, data.stderr, true);
      if (data.stdout && data.stdout.trim()) {
        var stdoutEl = document.createElement('pre');
        stdoutEl.className = 'code-runner-pre';
        stdoutEl.textContent = data.stdout;
        panel.appendChild(stdoutEl);
      }
    } else if (data.stdout && data.stdout.trim()) {
      showOutput(panel, data.stdout, false);
    } else {
      showOutput(panel, '(no output)' + (data.exit_code ? ' — exit code ' + data.exit_code : ''), !data.exit_code ? false : true);
    }
    if (data.exit_code && data.exit_code !== 0) {
      var exitEl = document.createElement('div');
      exitEl.style.cssText = 'font-size:0.75rem;opacity:0.5;padding:2px 8px;';
      var why = failureOf(data);
      exitEl.textContent = 'Exit code: ' + data.exit_code + (why ? ' · ' + why.meaning : '');
      panel.appendChild(exitEl);
      // `B2340`. What the code means, the likely cause and what to try.
      if (why) {
        var whyEl = document.createElement('div');
        whyEl.innerHTML = failureExplanationHtml(why);
        if (whyEl.firstChild) panel.appendChild(whyEl.firstChild);
      }
    }
  } catch (e) {
    showOutput(panel, 'Execution failed: ' + e.message, true);
  }
  addCloseBtn(panel);
}

/**
 * Run HTML code in its own popup window
 */
export function runHTML(code, panel) {
  panel.innerHTML = '';

  const win = window.open('', '_blank', 'width=800,height=600,menubar=no,toolbar=no,location=no,status=no');
  if (!win) {
    showOutput(panel, 'Popup blocked — please allow popups for this site.', true);
    addCloseBtn(panel);
    return;
  }
  try { win.opener = null; } catch (_) {}
  // The window is this app's own origin, and the page in it was written by a
  // model or another person: a script or a form in it would act as the person
  // signed in here. So it is drawn in a frame of no origin, with what the
  // document editor's preview of the same page may do.
  const doc = win.document;
  doc.title = 'Preview';
  doc.body.style.margin = '0';
  const frame = doc.createElement('iframe');
  frame.setAttribute('sandbox', 'allow-scripts allow-modals');
  frame.style.cssText = 'position:fixed;inset:0;width:100%;height:100%;border:0;background:#fff';
  frame.srcdoc = code;
  doc.body.appendChild(frame);

  showOutput(panel, 'Opened in new window', false);
  addCloseBtn(panel);
}

/**
 * Main entry point — called when a Run button is clicked
 */
export function run(btn) {
  const code = btn.getAttribute('data-code');
  const lang = (btn.getAttribute('data-lang') || '').toLowerCase();
  if (!code) return;

  const pre = btn.closest('pre');
  if (!pre) return;

  const panel = getOrCreatePanel(pre);

  if (lang === 'bash' || lang === 'sh' || lang === 'shell' || lang === 'zsh') {
    runServer(code, panel, 'bash');
  } else if (lang === 'python' || lang === 'py') {
    runPythonBlock(code, panel);
  } else if (lang === 'javascript' || lang === 'js') {
    runJavaScript(code, panel);
  } else if (lang === 'html') {
    runHTML(code, panel);
  }
}

const codeRunnerModule = { run, runPython, runPythonBlock, runJavaScript, runHTML, runServer };
export default codeRunnerModule;
