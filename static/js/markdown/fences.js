// SPDX-License-Identifier: AGPL-3.0-or-later
// static/js/markdown/fences.js
//
// Code fences a model wrote badly, put right before they are drawn.
//
// The owner's chat, 2026-12-08: a local model wrote a pytest file and the reply
// came out as
//
//     ```pythonimport pytest@pytest.fixturedef target_url(): ...yield target_url
//     ```
//
//     ---
//
//     ### `sqlite_sqli_tests.py` — SQLite-specific payloads
//
//     ```pythonimport pytestfrom requests import post ...
//
// The model's single line breaks never reached Pantheon (the stream carries the
// text JSON-escaped and nothing on the way strips a newline), so the language
// tag was glued to the first line of code. `mdToHtml`'s fence pattern needed a
// newline straight after the tag, did not see an opener there, and paired the
// NEXT two fences instead: the code read as prose and the separator and the
// heading between the two files went into a code box. Pairing inverted.
//
// This module is model-agnostic and works on text only. It never changes a
// character of code inside a fence; it moves fences onto lines of their own:
//
//   * code glued to an opener's language tag goes to the next line
//     (`pythonimport` is `python` + `import`, by the longest known tag);
//   * an opener written at the end of a sentence (`Here it is:```py`) goes to a
//     line of its own;
//   * a closer glued to the end of the last code line (`yield url```) goes to a
//     line of its own;
//   * prose glued after a closer (```` ```Next, ```` ) goes to the next line;
//   * with `close` (the default) a fence still open at the end is closed, so a
//     reply cut off mid-block, or streaming, still draws a code box;
//   * ~~~ fences are fences too, paired the same way (closer of the same
//     character, at least as long).
//
// Line breaks a model never sent are not invented: code that arrived on one
// line stays on one line, inside a box, which is where it belongs.

// Language tags a fence may open with. Used for two things only: telling a tag
// from glued code (`pythonimport`), and telling an opener written mid-sentence
// from prose that merely mentions three backticks. Lower case.
const KNOWN_LANGS = [
  'python', 'py', 'python3', 'py3', 'pycon', 'ipython',
  'javascript', 'js', 'jsx', 'mjs', 'cjs', 'node', 'typescript', 'ts', 'tsx',
  'bash', 'sh', 'shell', 'zsh', 'fish', 'ksh', 'console', 'shell-session', 'shellsession', 'terminal',
  'powershell', 'ps1', 'pwsh', 'ps', 'bat', 'cmd', 'batch', 'dos',
  'json', 'jsonc', 'json5', 'jsonl', 'ndjson', 'yaml', 'yml', 'toml', 'ini', 'cfg', 'conf', 'env', 'dotenv', 'properties',
  'xml', 'html', 'htm', 'xhtml', 'svg', 'css', 'scss', 'sass', 'less',
  'sql', 'mysql', 'postgresql', 'postgres', 'psql', 'pgsql', 'sqlite', 'plsql', 'tsql', 'mssql',
  'graphql', 'gql', 'kql', 'kusto', 'spl',
  'c', 'cpp', 'c++', 'cxx', 'cc', 'h', 'hpp', 'hxx', 'csharp', 'cs', 'c#', 'fsharp', 'f#',
  'java', 'kotlin', 'kt', 'kts', 'scala', 'groovy', 'gradle',
  'go', 'golang', 'rust', 'rs', 'ruby', 'rb', 'php', 'perl', 'pl', 'lua', 'r', 'swift',
  'objc', 'objective-c', 'objectivec', 'dart', 'elixir', 'ex', 'exs', 'erlang', 'erl',
  'haskell', 'hs', 'clojure', 'clj', 'ocaml', 'ml', 'nim', 'zig', 'julia', 'jl',
  'matlab', 'octave', 'vb', 'vbnet', 'vba', 'vbscript', 'asm', 'nasm', 'x86asm', 'armasm', 'wasm', 'wat',
  'solidity', 'sol', 'dockerfile', 'docker', 'makefile', 'make', 'cmake', 'nginx', 'apache',
  'proto', 'protobuf', 'hcl', 'terraform', 'tf', 'nix', 'ansible',
  'markdown', 'md', 'mdx', 'rst', 'tex', 'latex', 'text', 'txt', 'plaintext', 'plain',
  'diff', 'patch', 'log', 'csv', 'tsv', 'mermaid', 'http', 'regex', 'vim',
  'jinja', 'jinja2', 'twig', 'handlebars', 'hbs', 'vue', 'svelte', 'astro', 'prisma',
  'yara', 'sigma', 'snort', 'suricata', 'nmap',
];
const LANG_SET = new Set(KNOWN_LANGS);
// Longest first, so `pythonimport` splits as `python` and not `py`. One-letter
// tags are left out: `c` + `obol` is not a split anyone wants.
const PREFIX_LANGS = KNOWN_LANGS.filter((l) => l.length >= 2).sort((a, b) => b.length - a.length);

// The language word at the start of an info string.
const LANG_WORD_RE = /^[A-Za-z0-9_+#.-]+/;
// What may follow a language tag on an opener without being code: `{...}`
// attributes, `key=value` pairs, or a single file name (`main.py`).
// The tokens are read one at a time rather than with a repeated group, because
// a repeated group lets `-=!-=!-=…` split many ways and backtrack for ever.
// A token is a `key=value` pair, a line-number flag or a file name.
const INFO_BRACES_RE = /^\{[^}]*\}$/;
const INFO_TOKEN_RE = /(?:[\w-]+=(?:"[^"]*"|'[^']*'|[^\s"']\S*)|showLineNumbers|linenums|line-?numbers|numberLines|no-?line-?numbers|nolinenums|[\w./-]+\.\w+)(?=\s|$)/iy;

function isInfoAttrs(text) {
  if (INFO_BRACES_RE.test(text)) return true;
  let i = 0;
  while (i < text.length) {
    INFO_TOKEN_RE.lastIndex = i;
    if (!INFO_TOKEN_RE.exec(text)) return false;
    i = INFO_TOKEN_RE.lastIndex;
    while (i < text.length && /\s/.test(text[i])) i++;
  }
  return true;
}

/**
 * Split an opener's info string into the language tag and any code glued to it.
 *
 * @returns {{lang: string, code: string, known: boolean}}
 *   `code` is '' when the info string is a tag (with or without attributes).
 *   `known` says the tag is one of `KNOWN_LANGS`.
 */
export function splitFenceInfo(info) {
  const text = String(info || '').replace(/^[ \t]+/, '');
  if (!text.trim()) return { lang: '', code: '', known: false };
  const m = LANG_WORD_RE.exec(text);
  if (!m) return { lang: '', code: text, known: false };
  const word = m[0];
  const rest = text.slice(word.length);
  const restTrim = rest.trim();
  const lower = word.toLowerCase();
  if (LANG_SET.has(lower)) {
    if (!restTrim || isInfoAttrs(restTrim)) return { lang: word, code: '', known: true };
    return { lang: word, code: rest.replace(/^[ \t]/, ''), known: true };
  }
  if (restTrim) {
    // Something follows the word on the opener line. If the word starts with a
    // known tag, the rest of the word is code the model glued to it.
    for (const p of PREFIX_LANGS) {
      if (lower.length > p.length && lower.startsWith(p)) {
        return { lang: word.slice(0, p.length), code: word.slice(p.length) + rest, known: true };
      }
    }
    if (isInfoAttrs(restTrim)) return { lang: word, code: '', known: false };
    return { lang: word, code: rest.replace(/^[ \t]/, ''), known: false };
  }
  return { lang: word, code: '', known: false };
}

// An opener: three or more backticks, or three or more tildes, then an info
// string. Both kinds are fences (CommonMark) and are treated alike here; a
// closer uses the opener's character.
const OPENER_RE = /^([ \t]*)(`{3,}|~{3,})(.*)$/;

function run(ch, n) {
  return (ch === '`' ? '`' : '~') + '{' + n + ',}';
}

/**
 * Put every code fence in `src` on a line of its own, and (with `close`) close
 * one left open at the end. Idempotent: a normalized text comes back unchanged.
 *
 * `close: false` is for the streaming segmenter, which must see a fence that is
 * still arriving as open (`streamingRenderer.js` streams it in append mode).
 *
 * @param {string} src
 * @param {{close?: boolean}} [opts]
 * @returns {string}
 */
export function normalizeCodeFences(src, opts) {
  if (src == null) return src;
  const text = String(src);
  if (text.indexOf('```') < 0 && text.indexOf('~~~') < 0) return text;
  const close = !opts || opts.close !== false;
  const lines = text.replace(/\r\n?/g, '\n').split('\n');
  const out = [];
  let fence = null; // the open fence: its character and count; null at top level

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];

    if (!fence) {
      const m = OPENER_RE.exec(line);
      if (m) {
        const [, indent, ticks, info] = m;
        const ch = ticks[0];
        const n = ticks.length;
        const closeAt = info.search(new RegExp(run(ch, n)));
        if (closeAt >= 0) {
          // `` ```x``` `` on one line. Prose after it means an inline span;
          // nothing after it means a block the model wrote on one line.
          const after = info.slice(closeAt).replace(ch === '`' ? /^`+/ : /^~+/, '');
          if (after.trim()) { out.push(line); continue; }
          const { lang, code } = splitFenceInfo(info.slice(0, closeAt));
          out.push(indent + ticks + lang);
          if (code) out.push(code);
          out.push(indent + ticks);
          continue;
        }
        // A backtick fence's info string has no backticks (CommonMark).
        if (ch === '`' && info.indexOf('`') >= 0) { out.push(line); continue; }
        const { lang, code } = splitFenceInfo(info);
        if (code) {
          out.push(indent + ticks + lang);
          lines.splice(i + 1, 0, code); // read again as a line inside the fence
        } else {
          out.push(line);
        }
        fence = { ch, n };
        continue;
      }
      // An opener at the end of a sentence: `Here is the file:```python`.
      const mid = /`{3,}/.exec(line);
      if (mid && line.slice(0, mid.index).trim()) {
        const before = line.slice(0, mid.index);
        const rest = line.slice(mid.index + mid[0].length);
        const spansInline = rest.indexOf('```') >= 0 || /`$/.test(before);
        if (!spansInline) {
          const split = splitFenceInfo(rest);
          const opens = rest.trim()
            ? split.known
            : /:\s*$/.test(before);
          if (opens) {
            out.push(before.replace(/[ \t]+$/, ''));
            lines.splice(i + 1, 0, mid[0] + rest);
            continue;
          }
        }
      }
      out.push(line);
      continue;
    }

    // Inside a fence.
    const closer = new RegExp('^([ \\t]*)(' + run(fence.ch, fence.n) + ')(.*)$').exec(line);
    if (closer) {
      const after = closer[3];
      if (!after.trim()) { out.push(line); fence = null; continue; }
      // ```python inside a block is the block's own content (a nested example);
      // ```Next or ```--- is a closer with the following text glued on.
      if (splitFenceInfo(after).known || after.indexOf(fence.ch) >= 0) { out.push(line); continue; }
      out.push(closer[1] + closer[2]);
      fence = null;
      lines.splice(i + 1, 0, after.replace(/^[ \t]+/, ''));
      continue;
    }
    // A closer glued to the end of the last code line: `yield target_url```.
    const glued = new RegExp('^(.*?[^' + fence.ch + '\\s])[ \\t]*(' + run(fence.ch, fence.n) + ')[ \\t]*$').exec(line);
    if (glued) {
      out.push(glued[1]);
      out.push(glued[2]);
      fence = null;
      continue;
    }
    out.push(line);
  }

  if (fence && close) {
    // A lone `` ` `` or ```` `` ```` on the last line is a closer still arriving.
    const partial = fence.ch === '`' ? /^[ \t]*`{1,2}$/ : /^[ \t]*~{1,2}$/;
    if (partial.test(out[out.length - 1])) out.pop();
    out.push(fence.ch.repeat(fence.n));
  }
  return out.join('\n');
}

/**
 * Replace every fenced block in `src` with `fn(lang, code, info)`'s return value,
 * pairing fences the way `normalizeCodeFences` does: an opener is a line of
 * three or more backticks or tildes and an info string, the closer a line of at
 * least as many of the same character and nothing else. Run on normalized text; a fence left open
 * is kept as text.
 *
 * @param {string} src
 * @param {(lang: string, code: string, info: string) => string} fn  `info` is
 *   the whole info string, for what follows the language (a file name).
 * @returns {string}
 */
export function replaceFencedBlocks(src, fn) {
  const text = String(src == null ? '' : src);
  if (text.indexOf('```') < 0 && text.indexOf('~~~') < 0) return text;
  const lines = text.split('\n');
  const out = [];
  for (let i = 0; i < lines.length; i++) {
    const m = OPENER_RE.exec(lines[i]);
    if (!m || (m[2][0] === '`' && m[3].indexOf('`') >= 0)) { out.push(lines[i]); continue; }
    const [, indent, ticks, info] = m;
    const closeRe = new RegExp('^[ \\t]*' + run(ticks[0], ticks.length) + '[ \\t]*$');
    let j = i + 1;
    while (j < lines.length && !closeRe.test(lines[j])) j++;
    if (j >= lines.length) { out.push(lines[i]); continue; }
    const lang = (LANG_WORD_RE.exec(info.trim()) || [''])[0];
    out.push(indent + fn(lang, lines.slice(i + 1, j).join('\n'), info.trim()));
    i = j;
  }
  return out.join('\n');
}

/**
 * The owner's chat, 2026-12-08, second screenshot: a block's first line read
 * ` import pytest`, one space in, and every other line at the margin. Models
 * whose tokenizer joins a space to the word after a newline emit it; it is
 * not the code's indentation (Python refuses a first line indented by one).
 * Drop that one space when the first line has it and no other line is
 * indented by exactly one space. Anything else is left exactly as written.
 */
export function dropStrayFirstLineSpace(code) {
  const text = String(code == null ? '' : code);
  if (!/^ [^ \t\n]/.test(text)) return text;
  const rest = text.split('\n').slice(1);
  if (!rest.some((l) => l.trim())) return text;
  if (rest.some((l) => /^ [^ \t]/.test(l))) return text;
  return text.slice(1);
}
