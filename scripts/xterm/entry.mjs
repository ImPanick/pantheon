// SPDX-License-Identifier: AGPL-3.0-or-later
// The terminal the Code window draws (`code-ide` P3): xterm.js and the four
// addons it uses, one ES module the page imports. Built by `npm run build`;
// see .pantheon/vendored-builds/xterm.json.
export { Terminal } from '@xterm/xterm';
export { FitAddon } from '@xterm/addon-fit';
export { SearchAddon } from '@xterm/addon-search';
export { Unicode11Addon } from '@xterm/addon-unicode11';
export { WebglAddon } from '@xterm/addon-webgl';
