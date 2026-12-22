// SPDX-License-Identifier: AGPL-3.0-or-later
// The Code surface's editor, as one ES module (`code-ide` P2).
//
// CodeMirror 6 publishes ES modules that import each other by package name;
// a browser with no bundler cannot resolve those names, so this file is
// bundled once by esbuild into static/lib/codemirror/codemirror.min.js and
// that file is what ships. The bytes are pinned in
// .pantheon/check-vendored-versions.py and the packages in
// .pantheon/vendored-builds/codemirror.json; rebuilding is
//   cd scripts/codemirror && npm ci && npm run build
// Each package is exported whole, under its own name, so later phases (the
// review pane on `merge`, language servers on `lsp`) need no rebuild.
export * as state from '@codemirror/state';
export * as view from '@codemirror/view';
export * as commands from '@codemirror/commands';
export * as language from '@codemirror/language';
export * as search from '@codemirror/search';
export * as autocomplete from '@codemirror/autocomplete';
export * as lint from '@codemirror/lint';
export * as merge from '@codemirror/merge';
export * as lsp from '@codemirror/lsp-client';
// `code-ide` P13: editing one file together (`static/js/codeLive.js`).
export * as collab from '@codemirror/collab';
export * as highlight from '@lezer/highlight';
export { vim, Vim, getCM } from '@replit/codemirror-vim';
export { emacs } from '@replit/codemirror-emacs';

// Languages with a full parser.
export { javascript } from '@codemirror/lang-javascript';
export { python } from '@codemirror/lang-python';
export { html } from '@codemirror/lang-html';
export { css } from '@codemirror/lang-css';
export { json } from '@codemirror/lang-json';
export { markdown } from '@codemirror/lang-markdown';
// `B2489`: GitHub's tables, task lists and strikethrough, for the documents
// editor's Visual view (`static/js/mdLiveEditor.js`). Handed to `markdown()`
// as parser extensions; `@lezer/markdown` is already in the bundle under
// lang-markdown, so this adds no package.
import { Table, TaskList, Strikethrough } from '@lezer/markdown';
export const gfm = { Table, TaskList, Strikethrough };
export { rust } from '@codemirror/lang-rust';
export { cpp } from '@codemirror/lang-cpp';
export { java } from '@codemirror/lang-java';
export { go } from '@codemirror/lang-go';
export { php } from '@codemirror/lang-php';
export { sql } from '@codemirror/lang-sql';
export { xml } from '@codemirror/lang-xml';
export { yaml } from '@codemirror/lang-yaml';
// `code-ide` P33: languages that parse, not just colour (MIT, checked by
// .pantheon/check-licences.py like every vendored build).
export { vue } from '@codemirror/lang-vue';
export { angular } from '@codemirror/lang-angular';
export { sass } from '@codemirror/lang-sass';
export { less } from '@codemirror/lang-less';
export { jinja } from '@codemirror/lang-jinja';
export { liquid } from '@codemirror/lang-liquid';
export { svelte } from '@replit/codemirror-lang-svelte';

// Languages CodeMirror 5's modes still cover better than nothing.
import { shell } from '@codemirror/legacy-modes/mode/shell';
import { toml } from '@codemirror/legacy-modes/mode/toml';
import { dockerFile } from '@codemirror/legacy-modes/mode/dockerfile';
import { ruby } from '@codemirror/legacy-modes/mode/ruby';
import { lua } from '@codemirror/legacy-modes/mode/lua';
import { swift } from '@codemirror/legacy-modes/mode/swift';
import { kotlin, csharp, scala, dart } from '@codemirror/legacy-modes/mode/clike';
import { powerShell } from '@codemirror/legacy-modes/mode/powershell';
import { diff } from '@codemirror/legacy-modes/mode/diff';
import { properties } from '@codemirror/legacy-modes/mode/properties';
import { nginx } from '@codemirror/legacy-modes/mode/nginx';
import { perl } from '@codemirror/legacy-modes/mode/perl';
import { r } from '@codemirror/legacy-modes/mode/r';
import { cmake } from '@codemirror/legacy-modes/mode/cmake';
import { protobuf } from '@codemirror/legacy-modes/mode/protobuf';
import { groovy } from '@codemirror/legacy-modes/mode/groovy';
// `code-ide` P33: F# and Visual Basic, named and coloured.
import { fSharp } from '@codemirror/legacy-modes/mode/mllike';
import { vb } from '@codemirror/legacy-modes/mode/vb';
export const legacy = {
  shell, toml, dockerFile, ruby, lua, swift, kotlin, csharp, scala, dart, powerShell,
  diff, properties, nginx, perl, r, cmake, protobuf, groovy, fSharp, vb,
};
