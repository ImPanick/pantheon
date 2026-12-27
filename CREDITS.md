# Credits

Pantheon stands on a great deal of other people's work. This file credits the
projects whose code, assets or design are included in or adapted by this
repository, and notes their licences.

If something here is mis-attributed or missing, please open an issue — it will be
corrected promptly.

> **Pantheon as a whole is licensed under the GNU Affero General Public License,
> version 3 or later.** See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE). The
> permissive licences named throughout this file are the licences of the
> individual third-party components listed beside them — they describe what
> Pantheon is *permitted to include*, not what Pantheon is *distributed under*.
> The two are not in tension and never were; see
> [Licence scope](#licence-scope--what-applies-to-what) below.

---

## Odysseus

**Pantheon is a fork of [Odysseus](https://github.com/pewdiepie-archdaemon/odysseus).**

Everything Pantheon is began as Odysseus. The agent loop, the tool layer, the
approval and untrusted-context security model, the window system, the theme
engine, the skills system, the task scheduler, the MCP integration, the email
client, the image editor, the research pipeline — all of it originates there.

Pantheon's contribution is elevation: surfacing what the backend already computed
and discarded, lighting what was already written, and building the authoring
surfaces the engines deserved. The hard parts were already solved.

- **Licence:** AGPL-3.0-or-later
- **Forked at:** `b4d1293`, which was committed upstream on 2026-08-20; the
  fork began on 2026-08-24 (UTC), with this repository's first commit of its
  own, `a4c44567`
- **Modifications:** see `CHANGELOG.md` and `NOTICE`

### Two upstream identities, and which is which

Odysseus is reachable under two GitHub identities, and this attribution names
both, because naming one of two would be an incomplete AGPL §5(a) notice.

| | Identity | What it is, verifiably |
|---|---|---|
| **Clone source** | [`pewdiepie-archdaemon/odysseus`](https://github.com/pewdiepie-archdaemon/odysseus) | The repository Pantheon was actually cloned from. It is the `origin` remote of the fork-point checkout, and `CHANGELOG.md` records the fork from it at `b4d1293` (branch `dev`). |
| **Referenced identity** | [`odysseus-dev/odysseus`](https://github.com/odysseus-dev/odysseus) | The identity Odysseus's **own** code and documentation point at. At commit `b4d1293` it appears **47 times across 16 files** — the README's `git clone` command, `CONTRIBUTING.md`, `package.json`'s `repository.url`, the four `.github/` issue and PR templates, `docs/`, and the outbound `HTTP-Referer` header set in `src/endpoint_resolver.py` and `src/llm_core.py`. |

*(Scope of the 47 / 16: case-insensitive literal `odysseus-dev` in tracked files
of the upstream tree at `b4d1293`, measured 2026-08-27.)*

Pantheon makes no claim about the relationship between the two — whether one
mirrors, renames or succeeds the other is upstream's business. What is on the
record here is what each one demonstrably is. Three of those upstream references
are deliberately preserved in Pantheon's tree, unswept, because they link to
specific upstream issues and discussions that are still the correct destination.

Pantheon is not affiliated with or endorsed by the Odysseus project, under
either identity. Please do not report Pantheon issues to them.

---

## KasmVNC — the live workstation

**The workstation's live desktop, and the agent's live browser, are
[KasmVNC](https://github.com/kasmtech/KasmVNC), made and published as open
source by [Kasm Technologies](https://kasmweb.com).**

It is one of the largest steps this project has taken. Before it, the
Workstation window showed still pictures of the agent's screen, taken every few
seconds, and the agent's browser was screenshots under Pantheon's own chrome.
With KasmVNC each person watches their workstation **live**: the desktop
streams as it happens, they take over the mouse and keyboard and hand them back,
the clipboard crosses in both directions, and the agent's Firefox runs on a
screen of its own that the person sees and drives as a real browser. Computer
Use (`D-2026-11-01-02`), where the agent works that screen like a person at a
computer, is built on it. Kasm Technologies did the hard part — a VNC server
and a browser client fast and polished enough to feel like the machine itself —
and gave it away.

KasmVNC stands, in turn, on the VNC lineage of
[TigerVNC](https://tigervnc.org/), TightVNC and RealVNC, and its browser client
is Kasm's fork of [noVNC](https://github.com/novnc/noVNC), by Joel Martin,
Solly Ross, Samuel Mannehed and Pierre Ossman (Cendio AB) and the noVNC
contributors. They are credited here with it.

- **Version:** 1.5.2, Kasm Technologies' own Ubuntu packages, pinned by sha256
  per architecture and run unmodified (`D-2026-10-31-01`, `D-2026-11-01-01`)
- **Licence:** the server GPL-2.0-or-later; the web client noVNC's terms
  (MPL-2.0 for its JavaScript core). The detail — what ships where, and what
  travels with it — is in
  [Docker images — the live workstation desktop](#docker-images--the-live-workstation-desktop)
- **Names:** "Kasm", "Kasm Workspaces" and "KasmVNC" are Kasm Technologies'
  names, and the logo inside their client is theirs. Pantheon uses KasmVNC; it
  is not affiliated with or endorsed by Kasm Technologies

### And the machine under it: QEMU and KVM

When the workstation is a virtual machine, that machine is
[QEMU](https://www.qemu.org/), accelerated by **KVM**, the Linux kernel's own
virtualisation — the two together are what make a whole Ubuntu machine per
person, reset to a starting point, fast enough to use. Credited with their
licences in
[Docker images — the workstation's virtual machines](#docker-images--the-workstations-virtual-machines).

---

## Licence scope — what applies to what

### Optional Android display runtime

The Mobile Emulator displays Android through
[scrcpy](https://github.com/Genymobile/scrcpy), by Romain Vimont and the
Genymobile contributors. Its source is Apache-2.0. The optional workstation
provisioner downloads an unmodified, checksum-pinned upstream Linux release,
keeping its client and Android server together. The release bundle's dependencies
retain their own licences and redistribution obligations; Pantheon's licence does
not replace them. Keep upstream notices with any redistributed runtime and meet
the corresponding source requirements of its dependencies where applicable.
Google's SDK tools and Android system images are separate downloads under their
own terms. See [Mobile Emulator setup](docs/setup.md) and the
[Android SDK License](https://developer.android.com/studio/terms).

### Pantheon's source and included assets

This section exists because the acknowledgements Pantheon inherited from
Odysseus opened their compatibility notes with *"the core ships fully permissive
(MIT-compatible)"*, and that sentence, read alone, contradicts the `LICENSE`
file. Stated plainly, so nothing has to be inferred:

1. **Pantheon as a whole — every file in this repository that is not separately
   marked — is AGPL-3.0-or-later.** That is the licence you receive it under,
   the licence you must pass on under, and the licence whose §13 network clause
   applies if you run a modified Pantheon where other people can reach it. It is
   inherited from Odysseus and it is deliberate.
2. **The third-party licences below belong to those components
   individually.** MIT, BSD-2/3-Clause, Apache-2.0, OFL-1.1 and — for OpenMoji's
   artwork — CC BY-SA 4.0 are what let Pantheon *include* those components at
   all, and they travel with the copies: their copyright and licence notices
   must be preserved in every redistribution, which is what this file and
   [`licenses/`](licenses/) are for. They do not relicense Pantheon and they
   never could.
3. **The original "MIT-compatible core" claim was about dependency hygiene, and
   that part of it stands.** It meant: no dependency on the core install path
   imposes copyleft, so a downstream who wanted to combine Pantheon's core code
   with permissively-licensed work is not blocked by a *dependency*. It never
   meant Pantheon is distributable under MIT, and this file no longer says
   anything that could be read that way.
4. **Ten third-party components are copyleft.** Three ship in every install,
   five more are in the Docker image by default (four of which can be built out
   of it), one is in the workstation's image, and one ships in neither. Each is
   copyleft in a *different* way, which is the part worth reading — "copyleft"
   on its own tells you almost nothing about what you owe.

   - **OpenMoji** — the emoji artwork, **CC BY-SA 4.0**, in
     [`library/emoji/`](library/emoji/). **Ships by default**: it is what every
     emoji in the product is made of. Share-alike binds *the artwork and
     adaptations of it*, and Pantheon's serve-time transform is an adaptation,
     so the vendored file is CC BY-SA 4.0 too. It does **not** reach the code
     that reads it — see the aggregation note below.
   - **Pyodide** — the in-browser Python runtime, **MPL-2.0**, in
     `static/lib/pyodide/`. **Ships by default** since 2026-09-01, when it
     stopped being fetched from a CDN. MPL is **file-level** copyleft: it binds
     those files and any modification of them, and §3.3 expressly permits
     shipping them inside a larger work under a secondary licence. Pantheon
     ships them **unmodified**, so what is owed is the notice and a pointer to
     the source, both of which are here. Change one of those files and you owe
     that file's source under MPL — the rest of Pantheon is unaffected.
   - **elkjs** — the Eclipse Layout Kernel compiled to JavaScript, offered as
     **EPL-2.0 or GPL-3.0-or-later**, inside `static/lib/mermaid.min.js`.
     **Ships by default** since Mermaid 12 (`B2220`, 2026-11-24), which bundles
     it and registers it as a layout. Pantheon asks Mermaid for `dagre`, so ELK
     runs only for a diagram whose own front matter asks for it. It is shipped
     unmodified inside upstream's own bundle; what is owed is the notice (the
     row above, and its EPL-2.0 text in [`licenses/`](licenses/)) and the
     source, at [kieler/elkjs](https://github.com/kieler/elkjs) 0.12.0 and the
     Eclipse ELK release it is built from. Either offer can be taken: EPL-2.0
     is file-level, like MPL; GPL-3.0-or-later combines with Pantheon as Piper
     does (GPLv3 §13, AGPLv3 §13). Which one this repository takes is recorded
     as an open question for the owner, not decided here.
   - **PyMuPDF** — **AGPL-3.0**, and ships in neither the default install nor
     the default image. See [PyMuPDF](#pymupdf--scope-and-licence).
   - **Piper** (`piper-tts`) — the voice this server speaks with on its own
     processor (`B1717`), **GPL-3.0-or-later**, because it carries espeak-ng
     for pronunciation. **In the Docker image by default** (`INSTALL_VOICE`);
     a native install has it only from `requirements-voice.txt`. Pantheon
     imports it as a library, so the two are combined in one process: GPLv3
     §13 and AGPLv3 §13 each expressly allow a GPLv3 work and an AGPLv3 work to
     be combined, each part keeping its own licence, with the AGPL's network
     clause applying to the combination. Piper is shipped unmodified from its
     published wheel; what is owed with the image is its notice (the wheel's
     `COPYING`) and its source, at
     [OHF-Voice/piper1-gpl](https://github.com/OHF-Voice/piper1-gpl) for the
     pinned version. `--build-arg INSTALL_VOICE=false` builds an image without
     it.
   - **FFmpeg**, inside PyAV (`av`, which faster-whisper decodes audio with) —
     **LGPL-3.0-or-later**, measured from the libraries PyAV's wheel carries
     (`avcodec_license()` answers *LGPL version 3 or later*; built
     `--enable-version3`, without `--enable-gpl`). In the image by default with
     the rest of speech, as shared libraries PyAV loads unmodified, so what is
     owed is FFmpeg's notice and the source of that build: upstream FFmpeg's
     release, built by PyAV's published scripts
     ([PyAV-Org/pyav-ffmpeg](https://github.com/PyAV-Org/pyav-ffmpeg)).
     `INSTALL_VOICE=false` leaves it out too.
   - **x264** and **x265**, the H.264 and H.265 video encoders, inside the same
     wheel — **GPL-2.0-or-later**. FFmpeg's own licence line does not say so,
     but that build links both (`--enable-libx264 --enable-libx265` in
     `avcodec_configuration()`; `libavcodec` names `libx264` and `libx265` as
     libraries it needs, and the wheel carries them), measured on PyAV 18.1.0,
     the version pinned. Speech never encodes video; they are loaded because
     `libavcodec` is. They come under GPLv3 by their "or later", and are
     combined with Pantheon as Piper is (GPLv3 §13, AGPLv3 §13). Shipped
     unmodified in the image by default; what is owed is their notices and
     the source of that build, from the same scripts. `INSTALL_VOICE=false`
     leaves them out with the rest of PyAV.
   - **KasmVNC's web client** — the live desktop's viewer
     (`D-2026-10-31-01`), noVNC's terms: **MPL-2.0** for its JavaScript core
     (file-level, like Pyodide) and **CC BY-SA 3.0** for its images, with the
     package it comes from declaring **GPL-2.0-or-later** for all its files.
     **In the Docker image by default**, unpacked unmodified from the pinned
     package and served to the browser as a separate program. What is owed is
     its notices, which the image carries beside it, and its source. See
     [the live workstation desktop](#docker-images--the-live-workstation-desktop).
   - **KasmVNC's X server** — **GPL-2.0-or-later**, in the **workstation's**
     image (and the VM's), not Pantheon's: a separate program on a separate
     machine, installed unmodified by apt with its own `copyright` file.

   This numbered point said "the one copyleft dependency is optional" until
   2026-09-01, and by then it had been wrong for as long as the product had been
   drawing emoji — which is to say, since before the fork. It was corrected when
   OpenMoji was finally attributed. The failure worth naming is not the sentence:
   it is that a *summary* of the licence position was maintained by hand, next to
   a detail section it was allowed to contradict. `.pantheon/check-licences.py`
   now fails the build if a copyleft entry is missing from this list.

Nothing in this repository restricts commercial use. AGPL §10 forbids adding
such a restriction and §7 lets any recipient strip one, so any statement of
preference you find in the README is exactly that — a preference, not a term.

**Why CC BY-SA 4.0 artwork can sit inside an AGPL-3.0 program.** The two
licences are not merged and neither one swallows the other. The emoji are a data
file that the program *reads* — glyph outlines in
`library/emoji/openmoji-black.json`, served as SVG — and no OpenMoji expression
is compiled into, linked against or derived from Pantheon's source. That is the
"aggregate" the AGPL describes in §5: separate and independent works distributed
on one medium, where including one does not extend its licence over the others.
So:

- Pantheon's code stays AGPL-3.0-or-later. CC BY-SA does not reach it.
- The emoji data stays CC BY-SA 4.0. The AGPL does not reach it either, and you
  may take that file, use it elsewhere and adapt it under CC BY-SA's own terms.
- **If you fork Pantheon and change the emoji artwork, share-alike applies to
  your changed artwork** — publish it under CC BY-SA 4.0 with attribution. If
  you replace the set entirely, you are simply not using OpenMoji any more.
- If you would rather ship no CC BY-SA material at all, `library/emoji/` is one
  directory and `routes/emoji_routes.py` degrades to blank glyphs without it.

Creative Commons has separately declared CC BY-SA 4.0 one-way compatible with
GPLv3, so relicensing the artwork *into* the program is also available if a
downstream ever wants it. Pantheon does not need that route and does not take
it — aggregation is the weaker claim and the true one.

---

## Adapted sources

Portions of this project were adapted from other open-source repositories.
Their original authors retain copyright over the adapted portions, under the
licences noted below. These are permissive licences, which permit this use
**as long as their original copyright and licence notices are preserved**. Full
texts are in [`licenses/`](licenses/).

| Project | Licence | Used for |
|---|---|---|
| [opencode](https://github.com/anomalyco/opencode) | MIT | Agent-loop and tool-execution patterns, UI concepts |
| [llmfit](https://github.com/AlexsJones/llmfit) | MIT | Hardware-fit calculation behind the Forge's model download / serve / "What Fits?" feature |
| [Tongyi DeepResearch](https://github.com/Alibaba-NLP/DeepResearch) | Apache-2.0 | Deep-research pipeline |
| [ECC](https://github.com/affaan-m/ECC) | MIT | The 286-skill library Pantheon ships with, in `library/ecc/` |
| [OpenMoji](https://openmoji.org) | **CC BY-SA 4.0** | Every emoji rendered in the product, in `library/emoji/` |

- **[OpenMoji](https://openmoji.org)** — the open-source emoji and icon project
  by the University of Applied Sciences Schwäbisch Gmünd (HfG). **Licensed
  CC BY-SA 4.0**, full text in
  [`licenses/OpenMoji-CC-BY-SA-4.0.txt`](licenses/OpenMoji-CC-BY-SA-4.0.txt).

  Every emoji you see in Pantheon is OpenMoji's black (monochrome line-art) set,
  4,147 glyphs, vendored under [`library/emoji/`](library/emoji/) and pinned in
  `MANIFEST.json`.

  **This attribution was missing until 2026-09-01, and the obligation was not
  new.** The product had been serving OpenMoji artwork through `/api/emoji/`
  since before the fork, fetched from a CDN, credited nowhere in the repository.
  CC BY-SA 4.0 requires attribution whether the bytes are proxied or bundled;
  vendoring them only made the omission easier to notice. It is recorded here in
  the same terms as the AGPL and MIT obligations rather than quietly fixed,
  because a licence you meet only once you are caught is not one you are
  meeting.

  **Share-alike applies to what we did to them.** The vendored JSON strips each
  SVG's wrapper and hoists the stroke attributes every glyph repeats onto one
  `<g>` at serve time. The artwork is unchanged, but that is an adaptation, so
  the adaptation is CC BY-SA 4.0 too — stated in `library/emoji/MANIFEST.json`
  as well as here.

- **[ECC](https://github.com/affaan-m/ECC)** — "the agent harness operating
  system" by Affaan Mustafa. Copyright © 2026 Affaan Mustafa. **MIT License**,
  full text in [`licenses/ECC-MIT.txt`](licenses/ECC-MIT.txt).

  Pantheon ships **286 skills** from it, vendored under
  [`library/ecc/`](library/ecc/) and pinned to a named upstream commit recorded
  in `library/ecc/MANIFEST.json`. They load as a **read-only** layer beneath the
  user's own skills, so a skill you write under a bundled name shadows it.

  **What is vendored and what is not.** The `SKILL.md` text only — 286 files,
  2.5 MB. ECC's scripts, assets and documentation are deliberately **not**
  included: they are third-party executables, and a product whose stated intent
  is to depend on nothing external should not ship code it has not read to
  execute on the user's machine. The skills are prose an agent reads. That is a
  different risk, and an auditable one.

  Six of the 286 name a commercial API in their own body — `videodb`,
  `nutrient-document-processing`, `social-publisher`, `ito-baskets`, `x-api`,
  `scientific-db-uspto-database`. Each is confined to a skill directory named
  after the thing it does, and none of them causes any traffic unless a person
  invokes that skill and supplies their own credentials. They are listed here
  rather than removed, because deleting a capability is not the same as
  defaulting it off, and the second is what the self-hosting rule asks for.

- **[opencode](https://github.com/anomalyco/opencode)** — open-source AI coding
  agent (originally [opencode-ai/opencode](https://github.com/opencode-ai/opencode),
  archived Sep 2025; now maintained at `anomalyco/opencode`). Copyright © the
  opencode authors. **MIT License.** Adapted for agent-loop / tool-execution
  patterns and UI concepts. Full text in
  [`licenses/opencode-MIT-LICENSE.txt`](licenses/opencode-MIT-LICENSE.txt).
- **[llmfit](https://github.com/AlexsJones/llmfit)** by **Alex Jones** — the
  engine behind the Forge's model download / serve / "What Fits?" feature.
  Copyright © Alex Jones. **MIT License.** Adapted in `services/hwfit/`
  (hardware detection, quant-aware fit scoring, model catalog),
  `routes/cookbook_*.py`, `routes/hwfit_routes.py`, `static/js/cookbook*.js`,
  and `scripts/pantheon-cookbook`. Full text in
  [`licenses/llmfit-MIT-LICENSE.txt`](licenses/llmfit-MIT-LICENSE.txt).
- **[Tongyi DeepResearch](https://github.com/Alibaba-NLP/DeepResearch)** by
  **Alibaba-NLP / Tongyi Lab** — the multi-step deep-research agent pipeline.
  Copyright © Alibaba-NLP / Tongyi Lab. **Apache-2.0.** Adapted for Pantheon's
  Deep Research feature (`src/research_handler.py`,
  `routes/research/research_routes.py`, `services/search/`). Full text in
  [`licenses/DeepResearch-Apache-2.0.txt`](licenses/DeepResearch-Apache-2.0.txt).

Apache-2.0 §4(b) requires modified files to carry a change notice. Five files
carry one at the top: the three under `routes/research/` and
`src/research_handler.py`, plus `src/deep_research.py` and
`src/goal_based_extractor.py`, which declare their Alibaba derivation in their
own docstrings. (Eight did as of 2026-08-27; the three under
`services/research/` — an unused copy of the research handler and a facade
over it — were deleted on 2026-10-25, `B1470`.)

**`services/search/` keeps its credit and carries no change notice — the
owner's ruling of 2026-10-02 (`D-2026-10-02-03`).** It appears in the path list
above because that is upstream Odysseus's own attribution, carried forward
verbatim — the copyright holder's words, not ours — and the attribution stays:
it costs nothing and errs toward crediting. No Apache-2.0 §4(b) notice goes on
its nine files. A §4(b) notice is owed by a file derived from Tongyi's work
that has been changed, and these contain no Tongyi DeepResearch expression to
have changed: zero matches for `Tongyi`, `DeepResearch`, `IterResearch` or
`Alibaba` across all nine files and 2,336 lines, measured 2026-10-02 (2,222
lines when first measured, 2026-08-27).

**They are no longer byte-identical to the fork point**, which is what this
paragraph said on 2026-08-27, and the ruling gave as its second reason. Pantheon
has since changed them as Odysseus's files: an SPDX licence line at the top of
all nine (`P0-18`), the rate-limit handling in `core.py` (`P15-04`), and the
outbound pacing and default search engines in `providers.py` (`P15-06`,
`P16-01`, `P16-02`, `P16-10`, `B90`). Those are modifications of Odysseus's
AGPL code, which `NOTICE` and `CHANGELOG.md` record under AGPL §5(a). None of
them changes anything of Tongyi's, so the ruling rests on the first reason, and
the second is corrected here so nobody leans on it.

**When the notices were written (2026-08-27), seven of the eight stamped files
were unchanged by Pantheon** — only `routes/research/research_routes.py`
differed from the fork point — and their notices say so: *"Changed by Odysseus.
Pantheon redistributes it unmodified."* Two of them have been changed by
Pantheon since and still say *unmodified*: `src/deep_research.py` (`P15-06`) and
`src/research_handler.py` (`P3-17`, `P8-23`). That is a defect in those two
headers, filed in the tracker on 2026-10-02 (`B1144`) and fixed the same day:
each of the eight notices now says what Pantheon changed — those two name their
rows, and the other five say Pantheon added the notice and the SPDX line and
nothing else. (All eight gained an SPDX line in `P0-18`, which is a comment.) §4(b) still applies to all eight: they are
modified files relative to Tongyi's original, and Pantheon redistributes them.

*Paths updated for this tree: the llmfit CLI is now `scripts/pantheon-cookbook`,
and the research routes moved to `routes/research/research_routes.py`
(`routes/research_routes.py` survives as an import shim).*

---

## Bundled via Docker Compose

These services are pulled as images by the project's `docker-compose.yml` and
run alongside Pantheon on `docker compose up`. They are not modified — just
composed.

| Service | Image | Purpose | Licence |
|---|---|---|---|
| [SearXNG](https://github.com/searxng/searxng) | `docker.io/searxng/searxng:2026.12.26-34c191342` (pinned tag; see compose) | Default metasearch backend | AGPL-3.0 |
| [ChromaDB](https://github.com/chroma-core/chroma) | `docker.io/chromadb/chroma:latest` | Vector store for memory / RAG | Apache-2.0 |
| [ntfy](https://github.com/binwiederhier/ntfy) | `docker.io/binwiederhier/ntfy` | Push notifications (self-hosted reminders) | Apache-2.0 / GPL-2.0 (dual) |
| [Prometheus](https://github.com/prometheus/prometheus) | `docker.io/prom/prometheus:v3.17.0` (profile `telemetry`, off by default) | The store for telemetry pushed at Pantheon (`B2597`) | Apache-2.0 |
| [snmp_exporter](https://github.com/prometheus/snmp_exporter) | `docker.io/prom/snmp-exporter:v0.31.0` (profile `telemetry`) | Polls SNMP devices for the store (`B2621`) | Apache-2.0 |
| [blackbox_exporter](https://github.com/prometheus/blackbox_exporter) | `docker.io/prom/blackbox-exporter:v0.30.0` (profile `telemetry`) | Ping, HTTP(S) and TCP probes for the store (`B2621`) | Apache-2.0 |
| [ipmi_exporter](https://github.com/prometheus-community/ipmi_exporter) | `docker.io/prometheuscommunity/ipmi-exporter:v1.11.1` (profile `telemetry`) | Polls server BMCs over IPMI (`B2621`) | MIT |
| [idrac_exporter](https://github.com/mrlhansen/idrac_exporter) | `ghcr.io/mrlhansen/idrac_exporter:3.1.0` (profile `telemetry`) | Polls server BMCs over Redfish: iDRAC, iLO, XClarity (`B2621`) | MIT |
| [prometheus-pve-exporter](https://github.com/prometheus-pve/prometheus-pve-exporter) | `docker.io/prompve/prometheus-pve-exporter:3.12.0` (profile `telemetry`) | Polls Proxmox VE through an API token (`B2621`) | Apache-2.0 |

*Image references measured from `docker-compose.yml:92, 107, 157` on 2026-08-27.
SearXNG is pinned rather than tracking `latest` because Pantheon waits on its
healthcheck.*

---

## Vendored libraries — `static/lib/`

Shipped byte-identical to the published upstream artifacts and served directly.
`.gitattributes` turns the whitespace check off for `static/lib/` so they stay
byte-identical. **Never reformat these** — reformatting is what strips an
embedded licence banner.

| Library | File | Purpose | Licence |
|---|---|---|---|
| [highlight.js](https://github.com/highlightjs/highlight.js) v11.13.0 | `highlight.min.js` | Code syntax highlighting | BSD-3-Clause ([`licenses/highlight.js-BSD-3-Clause.txt`](licenses/highlight.js-BSD-3-Clause.txt)) |
| [SheetJS / xlsx](https://github.com/SheetJS/sheetjs) v0.20.3 | `xlsx.full.min.js` | Spreadsheet (`.xlsx`) read/write | Apache-2.0 ([`licenses/SheetJS-Apache-2.0.txt`](licenses/SheetJS-Apache-2.0.txt)) |
| [docx](https://github.com/dolanmiu/docx) v9.21.0 | `docx.umd.min.js` (upstream's `dist/index.umd.cjs`, byte for byte; v8.5.0 through 2026-10-29, v9.7.1 through 2026-11-24) | Generate `.docx` documents | MIT ([`licenses/docx-MIT-LICENSE.txt`](licenses/docx-MIT-LICENSE.txt)) |
| [mammoth.js](https://github.com/mwilliamson/mammoth.js) v1.13.1 | `mammoth.browser.min.js` | Convert `.docx` → HTML | BSD-2-Clause ([`licenses/mammoth.js-BSD-2-Clause.txt`](licenses/mammoth.js-BSD-2-Clause.txt)) |
| [jsPDF](https://github.com/parallax/jsPDF) v4.2.1 | `jspdf.umd.min.js` (inside `html2pdf.bundle.min.js` at v4.0.0 through 2026-10-29) | The PDF a document exports as where the browser cannot print it — its own `html()` (`B421`) | MIT ([`licenses/jsPDF-MIT-LICENSE.txt`](licenses/jsPDF-MIT-LICENSE.txt)) |
| [html2canvas](https://github.com/niklasvh/html2canvas) v1.4.1 | `html2canvas.min.js` (inside `html2pdf.bundle.min.js` through 2026-10-29) | Lays the document out and draws it into jsPDF's canvas | MIT ([`licenses/html2canvas-MIT-LICENSE.txt`](licenses/html2canvas-MIT-LICENSE.txt)) |
| [DOMPurify](https://github.com/cure53/DOMPurify) v3.5.2 | `purify.min.js` (inside `html2pdf.bundle.min.js` at v3.3.1 through 2026-10-29) | Sanitises the HTML jsPDF's `html()` is handed | **Apache-2.0**, chosen from a dual offer (or MPL-2.0) — D-2026-09-07-01 ([`licenses/DOMPurify-Apache-2.0-or-MPL-2.0.txt`](licenses/DOMPurify-Apache-2.0-or-MPL-2.0.txt)) |
| [css-line-break](https://github.com/niklasvh/css-line-break) | bundled inside `html2canvas.min.js` | Line-break opportunities (UAX #14) inside html2canvas | MIT ([`licenses/css-line-break-MIT-LICENSE.txt`](licenses/css-line-break-MIT-LICENSE.txt)) |
| [text-segmentation](https://github.com/niklasvh/text-segmentation) | bundled inside `html2canvas.min.js` | Grapheme clusters (UAX #29) inside html2canvas | MIT ([`licenses/text-segmentation-MIT-LICENSE.txt`](licenses/text-segmentation-MIT-LICENSE.txt)) |
| [utrie](https://github.com/niklasvh/utrie) | bundled inside `html2canvas.min.js` | Unicode trie lookups behind the two above | MIT ([`licenses/utrie-MIT-LICENSE.txt`](licenses/utrie-MIT-LICENSE.txt)) |
| [base64-arraybuffer](https://github.com/niklasvh/base64-arraybuffer) | bundled inside `html2canvas.min.js` | Base64 ↔ `ArrayBuffer` behind `utrie` | MIT ([`licenses/base64-arraybuffer-MIT-LICENSE.txt`](licenses/base64-arraybuffer-MIT-LICENSE.txt)) |
| [tslib](https://github.com/Microsoft/tslib) | bundled inside `html2canvas.min.js` | TypeScript's runtime helpers | 0BSD ([`licenses/tslib-0BSD-LICENSE.txt`](licenses/tslib-0BSD-LICENSE.txt)) |
| [omggif](https://github.com/deanm/omggif) | bundled inside `jspdf.umd.min.js` (jsPDF carries it in its own source) | GIF decoding | MIT ([`licenses/omggif-MIT-LICENSE.txt`](licenses/omggif-MIT-LICENSE.txt)) |
| JPEGEncoder (Adobe Systems) | bundled inside `jspdf.umd.min.js` (jsPDF carries it in its own source) | JPEG encoding | BSD-3-Clause ([`licenses/JPEGEncoder-Adobe-BSD-3-Clause.txt`](licenses/JPEGEncoder-Adobe-BSD-3-Clause.txt)) |
| WebP decoder (Dominik Homberger, [webpjs](https://webpjs.appspot.com)) | bundled inside `jspdf.umd.min.js` (jsPDF carries it in its own source) | WebP decoding | MIT ([`licenses/webp-js-MIT-LICENSE.txt`](licenses/webp-js-MIT-LICENSE.txt)) |
| md5 (Joseph Myers) | bundled inside `jspdf.umd.min.js` (jsPDF carries it in its own source) | MD5, behind jsPDF's encryption | None stated — the notice in the file says *"Joseph Myers does not specify a particular license for his work"*; there is no text to ship |
| FPDF's RC4 protection script | bundled inside `jspdf.umd.min.js` (jsPDF carries it in its own source) | RC4, behind jsPDF's encryption | Permissive — the notice in the file says *"FPDF is released under a permissive license: there is no usage restriction"*; there is no text to ship |
| [html2pdf.js](https://github.com/eKoopmans/html2pdf.js) v0.14.0 | `html2pdf.bundle.min.js` **through 2026-10-29**; no longer shipped (`B421`) | HTML → PDF export, until jsPDF's own `html()` replaced it | MIT ([`licenses/html2pdf.js-MIT-LICENSE.txt`](licenses/html2pdf.js-MIT-LICENSE.txt)); bundle sidecar: [`licenses/html2pdf.bundle.min.js.LICENSE.txt`](licenses/html2pdf.bundle.min.js.LICENSE.txt) |
| [es6-promise](https://github.com/stefanpenner/es6-promise) v4.2.8 | bundled inside `html2pdf.bundle.min.js` **through 0.10.2**; not in 0.14.0 | Promise polyfill | MIT ([`licenses/es6-promise-MIT-LICENSE.txt`](licenses/es6-promise-MIT-LICENSE.txt)) |
| [@babel/runtime-corejs3](https://github.com/babel/babel) | bundled inside `html2pdf.bundle.min.js` **through 0.10.2**; not in 0.14.0 | Babel's runtime helpers, core-js-backed | MIT ([`licenses/babel-runtime-corejs3-MIT-LICENSE.txt`](licenses/babel-runtime-corejs3-MIT-LICENSE.txt)) |
| [canvg](https://github.com/canvg/canvg) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421` | SVG → canvas rendering | MIT ([`licenses/canvg-MIT-LICENSE.txt`](licenses/canvg-MIT-LICENSE.txt)) |
| [core-js](https://github.com/zloirock/core-js) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421` | ES polyfills (global) | MIT ([`licenses/core-js-MIT-LICENSE.txt`](licenses/core-js-MIT-LICENSE.txt)) |
| [core-js-pure](https://github.com/zloirock/core-js) | bundled inside `html2pdf.bundle.min.js` **through 0.10.2**; not in 0.14.0 | ES polyfills (non-global) | MIT ([`licenses/core-js-pure-MIT-LICENSE.txt`](licenses/core-js-pure-MIT-LICENSE.txt)) |
| [@babel/runtime](https://github.com/babel/babel) | bundled inside `jspdf.umd.min.js` (and inside `html2pdf.bundle.min.js` from 0.14.0 through 2026-10-29) | Babel's runtime helpers | MIT ([`licenses/babel-runtime-MIT-LICENSE.txt`](licenses/babel-runtime-MIT-LICENSE.txt)) |
| [fast-png](https://github.com/image-js/fast-png) | bundled inside `jspdf.umd.min.js` (and inside `html2pdf.bundle.min.js` from 0.14.0 through 2026-10-29) | PNG encode/decode, behind jsPDF 4's image path | MIT ([`licenses/fast-png-MIT-LICENSE.txt`](licenses/fast-png-MIT-LICENSE.txt)) |
| [iobuffer](https://github.com/image-js/iobuffer) | bundled inside `jspdf.umd.min.js` (and inside `html2pdf.bundle.min.js` from 0.14.0 through 2026-10-29) | Byte-level reader/writer used by fast-png | MIT ([`licenses/iobuffer-MIT-LICENSE.txt`](licenses/iobuffer-MIT-LICENSE.txt)) |
| [pako](https://github.com/nodeca/pako) | bundled inside `jspdf.umd.min.js` and, inside JSZip, `docx.umd.min.js` (through docx 9.7.1) and `mammoth.browser.min.js` (and inside `html2pdf.bundle.min.js` from 0.14.0 through 2026-10-29) | zlib in JavaScript, for PNG streams and the `.docx` zip | MIT ([`licenses/pako-MIT-LICENSE.txt`](licenses/pako-MIT-LICENSE.txt)) |
| [fflate](https://github.com/101arrowz/fflate) | bundled inside `jspdf.umd.min.js` and, from docx 9.16.0, `docx.umd.min.js` (and inside `html2pdf.bundle.min.js` through 2026-10-29) | DEFLATE, for PDF stream compression and the `.docx` zip container | MIT ([`licenses/fflate-MIT-LICENSE.txt`](licenses/fflate-MIT-LICENSE.txt)) |
| [performance-now](https://github.com/braveg1rl/performance-now) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421` | High-resolution timer shim | MIT ([`licenses/performance-now-MIT-LICENSE.txt`](licenses/performance-now-MIT-LICENSE.txt)) |
| [raf](https://github.com/chrisdickinson/raf) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421` | `requestAnimationFrame` shim | MIT ([`licenses/raf-MIT-LICENSE.txt`](licenses/raf-MIT-LICENSE.txt)) |
| [regenerator-runtime](https://github.com/facebook/regenerator) | bundled inside `html2pdf.bundle.min.js` **through 0.10.2**; not in 0.14.0. Its notice also rides on Babel's helpers inside `purify.min.js`, and inside `swagger-ui-bundle.js` from Swagger UI 5.36.0 (named by its sidecar) | Generator/async transpilation runtime | MIT ([`licenses/regenerator-runtime-MIT-LICENSE.txt`](licenses/regenerator-runtime-MIT-LICENSE.txt)) |
| [rgbcolor](https://github.com/canvg/rgbcolor) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421`; Stoyan Stefanov's RGBColor itself rides inside `jspdf.umd.min.js` | CSS colour parsing | MIT ([`licenses/rgbcolor-MIT-LICENSE.txt`](licenses/rgbcolor-MIT-LICENSE.txt)) |
| [stackblur-canvas](https://github.com/flozz/StackBlur) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421` | Canvas blur filter inside canvg | MIT ([`licenses/stackblur-canvas-MIT-LICENSE.txt`](licenses/stackblur-canvas-MIT-LICENSE.txt)) |
| [svg-pathdata](https://github.com/nfroidure/svg-pathdata) | bundled inside `html2pdf.bundle.min.js` **through 2026-10-29**; not shipped since `B421` | SVG path parsing inside canvg | MIT ([`licenses/svg-pathdata-MIT-LICENSE.txt`](licenses/svg-pathdata-MIT-LICENSE.txt)) |
| [node-qrcode](https://github.com/soldair/node-qrcode) v1.5.4 | `qrcode.min.js` **through 2026-09-17**; no longer shipped | Nothing. It was loaded by nothing, ever — see below | MIT ([`licenses/node-qrcode-MIT-LICENSE.txt`](licenses/node-qrcode-MIT-LICENSE.txt)) |
| [dijkstrajs](https://github.com/tcort/dijkstrajs) | bundled inside `qrcode.min.js` **through 2026-09-17**; no longer shipped | Shortest-path search, behind node-qrcode's segment optimiser | MIT ([`licenses/dijkstrajs-MIT-LICENSE.txt`](licenses/dijkstrajs-MIT-LICENSE.txt)) |
| [ieee754](https://github.com/feross/ieee754) | bundled inside `docx.umd.min.js` (through docx 9.7.1), `swagger-ui-bundle.js` and `mammoth.browser.min.js` (behind browserify's `buffer` shim) | IEEE-754 float read/write behind `Buffer` | BSD-3-Clause ([`licenses/ieee754-BSD-3-Clause.txt`](licenses/ieee754-BSD-3-Clause.txt)) |
| [buffer](https://github.com/feross/buffer) | bundled inside `docx.umd.min.js` (through docx 9.7.1), `swagger-ui-bundle.js` and `mammoth.browser.min.js` (browserify's own shim) | Node's `Buffer` for the browser | MIT ([`licenses/buffer-MIT-LICENSE.txt`](licenses/buffer-MIT-LICENSE.txt)) |
| [string.fromcodepoint](https://github.com/mathiasbynens/String.fromCodePoint) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | `String.fromCodePoint` polyfill inside `sax`, behind the XML reader | MIT ([`licenses/string.fromcodepoint-MIT-LICENSE.txt`](licenses/string.fromcodepoint-MIT-LICENSE.txt)) |
| [available-typed-arrays](https://github.com/inspect-js/available-typed-arrays) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/available-typed-arrays-MIT-LICENSE.txt`](licenses/available-typed-arrays-MIT-LICENSE.txt)) |
| [base64-js](https://github.com/beatgammit/base64-js) | bundled inside `docx.umd.min.js` (through docx 9.7.1) and `mammoth.browser.min.js` | Base64 behind `Buffer` | MIT ([`licenses/base64-js-MIT-LICENSE.txt`](licenses/base64-js-MIT-LICENSE.txt)) |
| [call-bind](https://github.com/ljharb/call-bind) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/call-bind-MIT-LICENSE.txt`](licenses/call-bind-MIT-LICENSE.txt)) |
| [call-bind-apply-helpers](https://github.com/ljharb/call-bind-apply-helpers) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/call-bind-apply-helpers-MIT-LICENSE.txt`](licenses/call-bind-apply-helpers-MIT-LICENSE.txt)) |
| [call-bound](https://github.com/ljharb/call-bound) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/call-bound-MIT-LICENSE.txt`](licenses/call-bound-MIT-LICENSE.txt)) |
| [define-data-property](https://github.com/ljharb/define-data-property) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/define-data-property-MIT-LICENSE.txt`](licenses/define-data-property-MIT-LICENSE.txt)) |
| [dunder-proto](https://github.com/es-shims/dunder-proto) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/dunder-proto-MIT-LICENSE.txt`](licenses/dunder-proto-MIT-LICENSE.txt)) |
| [es-define-property](https://github.com/ljharb/es-define-property) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/es-define-property-MIT-LICENSE.txt`](licenses/es-define-property-MIT-LICENSE.txt)) |
| [es-errors](https://github.com/ljharb/es-errors) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/es-errors-MIT-LICENSE.txt`](licenses/es-errors-MIT-LICENSE.txt)) |
| [es-object-atoms](https://github.com/ljharb/es-object-atoms) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/es-object-atoms-MIT-LICENSE.txt`](licenses/es-object-atoms-MIT-LICENSE.txt)) |
| [events](https://github.com/Gozala/events) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Node's `EventEmitter`, behind the stream polyfills | MIT ([`licenses/events-MIT-LICENSE.txt`](licenses/events-MIT-LICENSE.txt)) |
| [for-each](https://github.com/Raynos/for-each) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/for-each-MIT-LICENSE.txt`](licenses/for-each-MIT-LICENSE.txt)) |
| [function-bind](https://github.com/Raynos/function-bind) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/function-bind-MIT-LICENSE.txt`](licenses/function-bind-MIT-LICENSE.txt)) |
| [get-intrinsic](https://github.com/ljharb/get-intrinsic) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/get-intrinsic-MIT-LICENSE.txt`](licenses/get-intrinsic-MIT-LICENSE.txt)) |
| [get-proto](https://github.com/ljharb/get-proto) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/get-proto-MIT-LICENSE.txt`](licenses/get-proto-MIT-LICENSE.txt)) |
| [gopd](https://github.com/ljharb/gopd) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/gopd-MIT-LICENSE.txt`](licenses/gopd-MIT-LICENSE.txt)) |
| [has-property-descriptors](https://github.com/inspect-js/has-property-descriptors) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/has-property-descriptors-MIT-LICENSE.txt`](licenses/has-property-descriptors-MIT-LICENSE.txt)) |
| [has-symbols](https://github.com/inspect-js/has-symbols) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/has-symbols-MIT-LICENSE.txt`](licenses/has-symbols-MIT-LICENSE.txt)) |
| [has-tostringtag](https://github.com/inspect-js/has-tostringtag) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/has-tostringtag-MIT-LICENSE.txt`](licenses/has-tostringtag-MIT-LICENSE.txt)) |
| [hash.js](git@github.com:indutny/hash.js) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | SHA-1 ids for the images docx embeds | MIT ([`licenses/hash.js-MIT-LICENSE.txt`](licenses/hash.js-MIT-LICENSE.txt)) |
| [hasown](https://github.com/inspect-js/hasOwn) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/hasown-MIT-LICENSE.txt`](licenses/hasown-MIT-LICENSE.txt)) |
| [immediate](https://github.com/calvinmetcalf/immediate) | bundled inside `docx.umd.min.js` (through docx 9.7.1) and `mammoth.browser.min.js` (in JSZip's `dist/jszip.min.js`, in both) | Microtask scheduling behind `lie` | MIT ([`licenses/immediate-MIT-LICENSE.txt`](licenses/immediate-MIT-LICENSE.txt)) |
| [inherits](https://github.com/isaacs/inherits) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | `util.inherits` for the browser | ISC ([`licenses/inherits-ISC-LICENSE.txt`](licenses/inherits-ISC-LICENSE.txt)) |
| [is-arguments](https://github.com/inspect-js/is-arguments) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/is-arguments-MIT-LICENSE.txt`](licenses/is-arguments-MIT-LICENSE.txt)) |
| [is-callable](https://github.com/inspect-js/is-callable) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/is-callable-MIT-LICENSE.txt`](licenses/is-callable-MIT-LICENSE.txt)) |
| [is-generator-function](https://github.com/inspect-js/is-generator-function) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/is-generator-function-MIT-LICENSE.txt`](licenses/is-generator-function-MIT-LICENSE.txt)) |
| [is-typed-array](https://github.com/inspect-js/is-typed-array) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/is-typed-array-MIT-LICENSE.txt`](licenses/is-typed-array-MIT-LICENSE.txt)) |
| [jszip](https://github.com/Stuk/jszip) | bundled inside `docx.umd.min.js` (through docx 9.7.1), and inside `mammoth.browser.min.js` as 3.7.1's own `dist/jszip.min.js` | Wrote the `.docx` zip container (docx 9.16.0 uses `fflate`), and opens the one mammoth reads | MIT, chosen from a dual offer (or GPL-3.0-or-later) ([`licenses/jszip-MIT-or-GPL-3.0-LICENSE.txt`](licenses/jszip-MIT-or-GPL-3.0-LICENSE.txt)) |
| [lie](https://github.com/calvinmetcalf/lie) | bundled inside `docx.umd.min.js` (through docx 9.7.1) and `mammoth.browser.min.js` (in JSZip's `dist/jszip.min.js`, in both) | Promise polyfill inside JSZip's own build | MIT ([`licenses/lie-MIT-LICENSE.txt`](licenses/lie-MIT-LICENSE.txt)) |
| [math-intrinsics](https://github.com/es-shims/math-intrinsics) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/math-intrinsics-MIT-LICENSE.txt`](licenses/math-intrinsics-MIT-LICENSE.txt)) |
| [minimalistic-assert](https://github.com/calvinmetcalf/minimalistic-assert) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Assertions inside `hash.js` | ISC ([`licenses/minimalistic-assert-ISC-LICENSE.txt`](licenses/minimalistic-assert-ISC-LICENSE.txt)) |
| [nanoid](ai/nanoid) | bundled inside `docx.umd.min.js` | Unique ids for the parts docx writes | MIT ([`licenses/nanoid-MIT-LICENSE.txt`](licenses/nanoid-MIT-LICENSE.txt)) |
| [possible-typed-array-names](https://github.com/ljharb/possible-typed-array-names) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/possible-typed-array-names-MIT-LICENSE.txt`](licenses/possible-typed-array-names-MIT-LICENSE.txt)) |
| [process](https://github.com/shtylman/node-process) | bundled inside `docx.umd.min.js` (through docx 9.7.1) (in vite-plugin-node-polyfills' `process` shim) and `mammoth.browser.min.js` (browserify's own shim) | Node's `process`, as vite-plugin-node-polyfills' prebuilt shim | MIT ([`licenses/process-MIT-LICENSE.txt`](licenses/process-MIT-LICENSE.txt)) |
| [readable-stream](https://github.com/nodejs/readable-stream) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Node streams for the browser, behind `stream-browserify` | MIT ([`licenses/readable-stream-MIT-LICENSE.txt`](licenses/readable-stream-MIT-LICENSE.txt)) |
| [sax](https://github.com/isaacs/sax-js) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | XML parser behind `xml-js` | ISC ([`licenses/sax-ISC-LICENSE.txt`](licenses/sax-ISC-LICENSE.txt)) |
| [set-function-length](https://github.com/ljharb/set-function-length) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Part of the `es-*`/`is-*` shim family behind the `util` polyfill's type checks | MIT ([`licenses/set-function-length-MIT-LICENSE.txt`](licenses/set-function-length-MIT-LICENSE.txt)) |
| [setimmediate](YuzuJS/setImmediate) | bundled inside `docx.umd.min.js` (through docx 9.7.1) (in JSZip's `dist/jszip.min.js`) | `setImmediate` polyfill inside JSZip's own build | MIT ([`licenses/setimmediate-MIT-LICENSE.txt`](licenses/setimmediate-MIT-LICENSE.txt)) |
| [stream-browserify](https://github.com/browserify/stream-browserify) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Node's `stream` for the browser | MIT ([`licenses/stream-browserify-MIT-LICENSE.txt`](licenses/stream-browserify-MIT-LICENSE.txt)) |
| [string_decoder](https://github.com/nodejs/string_decoder) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Node's `string_decoder` for the browser | MIT ([`licenses/string-decoder-MIT-LICENSE.txt`](licenses/string-decoder-MIT-LICENSE.txt)) |
| [util](https://github.com/browserify/node-util) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Node's `util` for the browser | MIT ([`licenses/util-MIT-LICENSE.txt`](licenses/util-MIT-LICENSE.txt)) |
| [util-deprecate](https://github.com/TooTallNate/util-deprecate) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Node's `util.deprecate`, behind `readable-stream` | MIT ([`licenses/util-deprecate-MIT-LICENSE.txt`](licenses/util-deprecate-MIT-LICENSE.txt)) |
| [vite-plugin-node-polyfills](https://github.com/davidmyersdev/vite-plugin-node-polyfills) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | The `global` and `process` shims docx's build injects | MIT ([`licenses/vite-plugin-node-polyfills-MIT-LICENSE.txt`](licenses/vite-plugin-node-polyfills-MIT-LICENSE.txt)) |
| [which-typed-array](https://github.com/inspect-js/which-typed-array) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | Type check behind the `util` polyfill's `util.types` | MIT ([`licenses/which-typed-array-MIT-LICENSE.txt`](licenses/which-typed-array-MIT-LICENSE.txt)) |
| [xml](https://github.com/dylang/node-xml) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | XML writer behind the `word/*.xml` parts | MIT ([`licenses/xml-MIT-LICENSE.txt`](licenses/xml-MIT-LICENSE.txt)) |
| [xml-js](https://github.com/nashwaan/xml-js) | bundled inside `docx.umd.min.js` (through docx 9.7.1) | XML ↔ objects, behind docx's templates and patches | MIT ([`licenses/xml-js-MIT-LICENSE.txt`](licenses/xml-js-MIT-LICENSE.txt)) |
| [@xmldom/xmldom](https://github.com/xmldom/xmldom) v0.8.6 | bundled inside `mammoth.browser.min.js` | Reads the XML parts of a `.docx` | MIT ([`licenses/xmldom-xmldom-MIT-LICENSE.txt`](licenses/xmldom-xmldom-MIT-LICENSE.txt)) |
| [bluebird](https://github.com/petkaantonov/bluebird) v3.4.7 | bundled inside `mammoth.browser.min.js` up to mammoth 1.12.3; mammoth 1.13.0 uses native promises and no longer carries it (`B2216`) | Promises, throughout mammoth | MIT ([`licenses/bluebird-MIT-LICENSE.txt`](licenses/bluebird-MIT-LICENSE.txt)) |
| [dingbat-to-unicode](https://github.com/mwilliamson/dingbat-to-unicode) v1.0.1 | bundled inside `mammoth.browser.min.js` | Symbol and Wingdings characters, mapped to Unicode | BSD-2-Clause ([`licenses/dingbat-to-unicode-BSD-2-Clause.txt`](licenses/dingbat-to-unicode-BSD-2-Clause.txt)) |
| [isarray](https://github.com/juliangruber/isarray) v1.0.0 | bundled inside `mammoth.browser.min.js` | `Array.isArray`, behind browserify's `buffer` | MIT ([`licenses/isarray-MIT-LICENSE.txt`](licenses/isarray-MIT-LICENSE.txt)) |
| [lop](https://github.com/mwilliamson/lop) v0.4.2 | bundled inside `mammoth.browser.min.js` | The parser behind mammoth's style maps | BSD-2-Clause ([`licenses/lop-BSD-2-Clause.txt`](licenses/lop-BSD-2-Clause.txt)) |
| [option](https://github.com/mwilliamson/node-options) v0.2.4 | bundled inside `mammoth.browser.min.js` | Optional values, inside `lop` | BSD-2-Clause ([`licenses/option-BSD-2-Clause.txt`](licenses/option-BSD-2-Clause.txt)) |
| [set-immediate-shim](https://github.com/sindresorhus/set-immediate-shim) v1.0.1 | bundled inside `mammoth.browser.min.js` (in JSZip 3.7.1's `dist/jszip.min.js`) | `setImmediate` shim inside JSZip's own build | MIT ([`licenses/set-immediate-shim-MIT-LICENSE.txt`](licenses/set-immediate-shim-MIT-LICENSE.txt)) |
| [underscore](https://github.com/jashkenas/underscore) v1.13.1 | bundled inside `mammoth.browser.min.js` | Collection helpers, in mammoth and `lop` | MIT ([`licenses/underscore-MIT-LICENSE.txt`](licenses/underscore-MIT-LICENSE.txt)) |
| [xmlbuilder](https://github.com/oozcitak/xmlbuilder-js) v10.0.0 | bundled inside `mammoth.browser.min.js` | Writes XML, behind mammoth's style-map embedding | MIT ([`licenses/xmlbuilder-MIT-LICENSE.txt`](licenses/xmlbuilder-MIT-LICENSE.txt)) |
| [KaTeX](https://github.com/KaTeX/KaTeX) v0.19.3 | `katex/katex.min.{js,css}` + `katex/fonts/*.woff2` | Math typesetting | MIT ([`licenses/KaTeX-MIT-LICENSE.txt`](licenses/KaTeX-MIT-LICENSE.txt)) |
| [Mermaid](https://github.com/mermaid-js/mermaid) v12.3.0 | `mermaid.min.js` | Diagrams from text | MIT ([`licenses/Mermaid-MIT-LICENSE.txt`](licenses/Mermaid-MIT-LICENSE.txt)) |
| [vscode-languageserver](https://github.com/microsoft/vscode-languageserver-node) — `vscode-jsonrpc` v9.0.3, `vscode-languageserver-protocol` v3.18.4, `vscode-languageserver-types` v3.18.4 (v8.2.0, v3.17.5, v3.17.5 through Mermaid 11.17.2) | bundled inside `mermaid.min.js` | Language-server plumbing behind Mermaid's parsers | MIT ([`licenses/vscode-languageserver-MIT-LICENSE.txt`](licenses/vscode-languageserver-MIT-LICENSE.txt)) |
| [Lodash](https://github.com/lodash/lodash) (`lodash-es`) | bundled inside `mermaid.min.js` | Utility library behind Mermaid's config merge | MIT ([`licenses/lodash-MIT-LICENSE.txt`](licenses/lodash-MIT-LICENSE.txt)) |
| [Cytoscape](https://github.com/cytoscape/cytoscape.js) | bundled inside `mermaid.min.js` | Graph layout behind Mermaid's mindmap/architecture diagrams | MIT ([`licenses/cytoscape-MIT-LICENSE.txt`](licenses/cytoscape-MIT-LICENSE.txt)) |
| [elkjs](https://github.com/kieler/elkjs) v0.12.0 (the Eclipse Layout Kernel) | bundled inside `mermaid.min.js` from Mermaid 12.0 | The ELK graph layouts Mermaid 12 registers; Pantheon asks Mermaid for `dagre`, so ELK draws only a diagram whose own front matter asks for it | EPL-2.0 or GPL-3.0-or-later ([`licenses/elkjs-EPL-2.0-LICENSE.txt`](licenses/elkjs-EPL-2.0-LICENSE.txt); see *Licence scope*) |
| [CodeMirror](https://codemirror.net/) 6 — `@codemirror/view` v6.44.5 with state, commands, language, search, autocomplete, lint, merge, lsp-client, twenty language packs and legacy-modes; the Lezer parsers; `@replit/codemirror-vim`, `-emacs` and `-lang-svelte` (full list and versions in `.pantheon/vendored-builds/codemirror.json`) | `codemirror/codemirror.min.js`, built by esbuild from `scripts/codemirror/` | The Code surface's editor | MIT ([`licenses/codemirror-MIT-LICENSE.txt`](licenses/codemirror-MIT-LICENSE.txt)) |
| [marked](https://github.com/markedjs/marked) v18.4.0 | bundled inside `codemirror/codemirror.min.js` | Renders a language server's hover and completion docs (through `@codemirror/lsp-client`) | MIT ([`licenses/marked-MIT-LICENSE.txt`](licenses/marked-MIT-LICENSE.txt)) |
| [xterm.js](https://github.com/xtermjs/xterm.js) v6.0.0 with `@xterm/addon-fit`, `-search`, `-unicode11` and `-webgl` | `xterm/xterm.min.js`, built by esbuild from `scripts/xterm/`, and `xterm/xterm.css` | The Code surface's terminal | MIT ([`licenses/xterm-MIT-LICENSE.txt`](licenses/xterm-MIT-LICENSE.txt)) |
| [Pyodide](https://github.com/pyodide/pyodide) 314.0.8 | `pyodide/{pyodide.js,pyodide.asm.mjs,pyodide.asm.wasm,python_stdlib.zip,pyodide-lock.json}` | In-browser Python runtime for `” ```python ”` code blocks | MPL-2.0 ([`licenses/Pyodide-MPL-2.0.txt`](licenses/Pyodide-MPL-2.0.txt)) |
| [Swagger UI](https://github.com/swagger-api/swagger-ui) v5.36.0 | `swagger-ui/{swagger-ui.css,swagger-ui-bundle.js}` | The API browser at `/docs` | Apache-2.0 ([`licenses/SwaggerUI-Apache-2.0.txt`](licenses/SwaggerUI-Apache-2.0.txt), [`licenses/SwaggerUI-NOTICE.txt`](licenses/SwaggerUI-NOTICE.txt)); bundle sidecar: [`licenses/swagger-ui-bundle.js.LICENSE.txt`](licenses/swagger-ui-bundle.js.LICENSE.txt) |
| [React](https://github.com/facebook/react) — `react`, `react-dom`, `scheduler`, `use-sync-external-store` | bundled inside `swagger-ui-bundle.js` | Swagger UI is a React application | MIT ([`licenses/react-MIT-LICENSE.txt`](licenses/react-MIT-LICENSE.txt)) |
| [Immutable.js](https://github.com/immutable-js/immutable-js) | bundled inside `swagger-ui-bundle.js` | Persistent data structures behind Swagger UI's store | MIT ([`licenses/immutable-MIT-LICENSE.txt`](licenses/immutable-MIT-LICENSE.txt)) |
| [classnames](https://github.com/JedWatson/classnames) | bundled inside `swagger-ui-bundle.js` | Conditional CSS class joining | MIT ([`licenses/classnames-MIT-LICENSE.txt`](licenses/classnames-MIT-LICENSE.txt)) |
| [deep-extend](https://github.com/unclechu/node-deep-extend) | bundled inside `swagger-ui-bundle.js` | Recursive object merge | MIT ([`licenses/deep-extend-MIT-LICENSE.txt`](licenses/deep-extend-MIT-LICENSE.txt)) |
| [fast-json-patch](https://github.com/Starcounter-Jack/JSON-Patch) | bundled inside `swagger-ui-bundle.js` | RFC 6902 JSON Patch | MIT ([`licenses/fast-json-patch-MIT-LICENSE.txt`](licenses/fast-json-patch-MIT-LICENSE.txt)) |
| [repeat-string](https://github.com/jonschlinkert/repeat-string) | bundled inside `swagger-ui-bundle.js` | String repetition | MIT ([`licenses/repeat-string-MIT-LICENSE.txt`](licenses/repeat-string-MIT-LICENSE.txt)) |
| [safe-buffer](https://github.com/feross/safe-buffer) | bundled inside `swagger-ui-bundle.js` and `docx.umd.min.js` (through docx 9.7.1) | Safer `Buffer` constructor | MIT ([`licenses/safe-buffer-MIT-LICENSE.txt`](licenses/safe-buffer-MIT-LICENSE.txt)) |

**Swagger UI is here because of `/docs`, and it is two files out of a package
of fifty.** FastAPI generates that page itself and its HTML named
`cdn.jsdelivr.net` for the stylesheet and the bundle and `fastapi.tiangolo.com`
for a favicon — in the one part of the served surface a scan of `static/**`
cannot see, because the document does not exist until the request arrives
(`B212`). `static/lib/swagger-ui/` holds the stylesheet and the bundle with a
`MANIFEST.json` pinning each one's SHA-256; `scripts/fetch-swagger-ui.py`
re-verifies them and is how a version bump happens. The published package
unpacks to 11.7 MB — ES bundles, a standalone preset, source maps — and none of
the rest is served, so none of the rest ships. Apache-2.0 is permissive: the
obligation is the notice and the licence text, both above, and §4(d) is why
upstream's own `NOTICE` travels with it.

*Versions read out of the shipped bundles, not carried from a document:
`highlight.min.js` v11.13.0 from its own banner, `katex.min.js`
`version:"0.19.3"`, `mermaid.min.js` `12.3.0`. (Measured 2026-08-27; re-read
2026-09-16 after the bumps in `B331`, `B332`, `B334` and `B337`, and again
2026-09-17 after `B335`, 2026-11-24 after `B2217` and `B2220`, 2026-12-22 after `B3202`, and 2026-12-27 after its second pass.)*

**Every version in the table above is now checked against the shipped bytes.**
See [How these stay current](#how-these-stay-current) — the versions here are no
longer prose that a reader has to trust.

**Where each notice currently lives.** Two of the eight bundles carry their
notice inline — `highlight.min.js` opens with *"Highlight.js v11.13.0 (git:
8c9ed72808) (c) 2006-2026 Josh Goebel and other contributors License:
BSD-3-Clause"*, and `xlsx.full.min.js` opens with *"xlsx.js (C) 2013-present
SheetJS -- http://sheetjs.com"*. So do the three files the PDF export runs on
since 2026-10-29 (`B421`): `jspdf.umd.min.js` opens with jsPDF's own
`@license` banner (and carries twenty-seven more legal comments, each claimed
by an entry — see [What is inside a bundle](#what-is-inside-a-bundle-and-how-this-repository-knows)),
`html2canvas.min.js` with *"html2canvas 1.4.1 … Released under MIT License"*,
and `purify.min.js` with *"@license DOMPurify 3.4.17 …"*.
`html2pdf.bundle.min.js`, which they replaced, opened with *"For license
information please see html2pdf.bundle.min.js.LICENSE.txt"*; that sidecar is
still in
[`licenses/html2pdf.bundle.min.js.LICENSE.txt`](licenses/html2pdf.bundle.min.js.LICENSE.txt)
— fetched verbatim from html2pdf.js 0.14.0, not reconstructed — for the tags
that shipped it. **The other files carry no banner at all**: docx, mammoth.js,
KaTeX (`.js` and `.css`), Mermaid, node-qrcode (removed 2026-09-17, `B338`),
and — inside the html2pdf bundle, until it went — jsPDF and html2canvas. *(Measured 2026-09-01: zero `/*!` markers and zero occurrences of
"license" or "copyright" in the first 4 KB of each. An earlier version of this
paragraph named only five, which implied KaTeX and Mermaid had banners; they do
not.)* Their texts landed in [`licenses/`](licenses/) on 2026-08-27, each
fetched from upstream at the version actually vendored here.

MIT and both BSD variants require the notice to travel with redistributed
copies. Minifiers strip banners, so for seven of these files the *only* notice
in this repository is the one in [`licenses/`](licenses/) — which means copying
a single file out of `static/lib/` carries no notice with it, and whoever does
that has to bring the licence text along themselves. That is the reason the
texts are files here rather than a list in this one, and the reason
[`.pantheon/check-licences.py`](.pantheon/check-licences.py) fails if one goes
missing or stops being linked.

**The sidecar does not cover everything the bundle contains, and the rest is
now here.** `html2pdf.bundle.min.js` ships fifteen top-level packages; its
webpack-extracted `LICENSE.txt` carries a copyright notice for **three** of them
— `es6-promise`, `html2canvas` and `jspdf` at 0.10.2 — plus html2pdf.js itself.
The other twelve had no notice anywhere in this repository until 2026-09-07
(`P0-21b`). All of them are in the table above now, each with its own text in
[`licenses/`](licenses/): the three the sidecar happened to cover got one too,
so that no package's attribution depends on a minifier having chosen to keep a
comment.

*How the list was derived, since a minified blob cannot be read:* webpack leaves
`node_modules/<package>/` in the shipped bytes — 1,736 such paths at 0.10.2,
1,460 at 0.14.0 — and grouping them by package gives the list exactly.
[`.pantheon/check-licences.py`](.pantheon/check-licences.py) rule 7 re-derives it
on every run, from the file as shipped, so replacing the bundle cannot quietly
introduce a package with no notice. Not a guess and not a grep.

**Fifteen packages at 0.14.0 too — but not the same fifteen** (`B334`,
2026-09-16). Crossing jsPDF 2 → 4 brought in `fast-png`, `iobuffer`, `pako` and
`@babel/runtime`, and took out `@babel/runtime-corejs3`, `core-js-pure`,
`es6-promise` and `regenerator-runtime`. The four that arrived have licence
texts here now. **The four that left keep theirs**, and their rows above say
which version they were last in: they ship in every tag of this repository up to
0.10.2, and deleting the paperwork for bytes somebody can still `git checkout`
would rot attribution backwards. A count would not have caught any of this —
fifteen before, fifteen after — which is why the list is written down.

*On versions.* The 0.14.0 bundle states four of them in banners or `version`
assignments it kept — `html2pdf.js 0.14.0`, `html2canvas 1.4.1`, `jspdf 4.0.0`
(`M.version="4.0.0"` in the blob), `DOMPurify 3.3.1`, plus `core-js 3.47.0` —
and states none for the rest. Rather than guess, each of those had its `LICENSE`
fetched at **two** versions spanning the plausible range and compared byte for
byte; all are identical across the pair, so which one was bundled does not change
the notice that has to travel. The pairs are recorded in `P0-21b`'s and `B334`'s
roadmap entries.

**The deviation from upstream is gone, because the file was replaced** (`B45`,
closed by `B334`). Until 2026-09-16 the vendored 0.10.2 bundle differed from
upstream's published `dist/html2pdf.bundle.min.js` in exactly one string:
jsPDF's language table read `"sv-SV":"Swedish (SE)"` where upstream reads
`"sv-SV":"Swedish (Sweden)"`. It arrived at the fork baseline `fff72ec`, so it
was upstream Odysseus's edit and Pantheon inherited it. `B45` recorded it and
pinned it with a test precisely so that replacing the file would be a decision
rather than an accident — and that is what happened: the 0.14.0 refresh reverts
it, the pinning test was updated to record the new bundle, and the shipped bytes
are now byte-identical to upstream html2pdf.js 0.14.0's published artifact
(sha256 `9563c45f…`, checked against the registry's own `dist.integrity` for the
tarball they came out of). The language string reads `"Swedish (Sweden)"` now.

**DOMPurify is a choice, not a fetch.** Cure53 offers it under Apache-2.0
**or** MPL-2.0. Pantheon takes **Apache-2.0** (`DECISIONS.md` D-2026-09-07-01):
MPL-2.0 §3.2 would oblige us to make DOMPurify's own Source Code Form available
to everyone who receives the minified bundle — a real, ongoing obligation bought
for no benefit — while Apache-2.0 asks for attribution and carries an express
patent grant. The file in [`licenses/`](licenses/) is Cure53's `LICENSE`
**verbatim, with both texts in it**, because the honest record is what was
offered plus which half we took, not a trimmed copy of one branch. The decision
was recorded against 2.3.0 and is unchanged by the bundle moving to DOMPurify
3.3.1: it is a choice between two offers, and Cure53 still makes both.

**`mermaid.min.js` is a bundle too, and nobody knew** (`B46`, 2026-09-07).
The rule written for html2pdf derives *which* files are bundles from the tree
rather than from a list — a list can be emptied and nothing notices, which
mutation testing demonstrated by emptying it — and the first run turned up three
Microsoft packages inside Mermaid 11.16.1 with no notice anywhere here:
`vscode-jsonrpc` 8.2.0, `vscode-languageserver-protocol` 3.17.5 and
`vscode-languageserver-types` 3.17.5. Versions are not inferred: Mermaid is
built with pnpm, whose store layout writes them into the module paths
(`node_modules/.pnpm/vscode-jsonrpc@8.2.0/node_modules/vscode-jsonrpc/…`), and
they are in the shipped bytes. All three ship the same Microsoft MIT text byte
for byte, so one file in [`licenses/`](licenses/) covers all three and says so.

KaTeX and Mermaid are loaded on first use by `static/js/markdown.js` rather than
from `index.html`, so a session that renders no math and no diagram never
fetches either. Only the `.woff2` KaTeX fonts are shipped, matching
`static/fonts/`; the `.woff` and `.ttf` variants its stylesheet also lists are
never requested by a browser that supports `woff2`.

### SheetJS is 0.20.3 and npm says 0.18.5. npm is wrong.

Read this before "fixing" a scanner report about `xlsx`, and before running
`npm install xlsx` anywhere near this repository.

SheetJS left npm. Its releases are published on its own CDN,
`https://cdn.sheetjs.com/`, and **npm's `xlsx` package has not moved since
0.18.5, released 2022-03-24**. Pantheon ships **0.20.3**, from
`https://cdn.sheetjs.com/xlsx-0.20.3/`, which is newer than anything on npm and
is past both of the CVEs below.

Two consequences, both measured against OSV on 2026-09-16:

- **Every npm-based scanner reports Pantheon as vulnerable to
  CVE-2023-30533 (GHSA-4r6h-8v6p-xvw6, prototype pollution) and CVE-2024-22363
  (GHSA-5pgg-2g8v-p4x9, ReDoS), and every one of them is wrong.** The reason is
  mechanical rather than a matter of judgement: both advisories' npm range is
  `{"introduced": "0"}` with **no `fixed` event**, because the versions that fix
  them — 0.19.3 and 0.20.2 — were never published to npm for the range to close
  against. An unbounded range matches 0.20.3 the same way it matches 0.1.0.
  Querying `https://api.osv.dev/v1/query` for `xlsx@0.20.3` returns both.
- **`npm install xlsx` would downgrade this repository into both CVEs**, because
  npm's `dist-tags.latest` is 0.18.5 and that is four years older than what is
  in `static/lib/`. A well-meant "let's just pull it from npm like the others"
  is a security regression that every dashboard would score as a fix.

`.pantheon/check-vendored-versions.py` records `registry="sheetjs"` for this
entry for exactly that reason: the freshness workflow asks
`https://cdn.sheetjs.com/` what the current release is and never asks npm. The
same record is what the next person will find when a scanner shouts at them.

### `qrcode.min.js` was unidentifiable, was loaded by nothing, and is gone

Three findings, 2026-09-16 and 2026-09-17, all worth a stranger's time.

**It had no version, and that was not an oversight.** node-qrcode has published
no browser build to npm since 1.5.1 — `build/qrcode.js` is absent from the
1.5.2, 1.5.3 and 1.5.4 tarballs — so the file in `static/lib/` was never a copy
of a published artifact. It carried no version string, matched no npm or cdnjs
release at any version from 0.0.1 to 1.5.4, and could not be identified by
looking at it. It was identified by **reproducing it**: bundling node-qrcode's
`lib/browser.js` with

    esbuild lib/browser.js --bundle --minify --format=iife --global-name=QRCode

under esbuild 0.25.0 reproduces the old bytes exactly (24,853 bytes, sha256
`0935de51…`) at node-qrcode **1.5.1 and 1.5.3**, which are indistinguishable
because their `lib/` trees are byte-identical; 1.5.2 and 1.5.4 produce different
output, so those two are ruled out. The file now shipping is the same build at
**1.5.4** (24,303 bytes, sha256 `d59af15f…`), and the command that produces it
is recorded in `.pantheon/check-vendored-versions.py` beside the hash. That is
the difference between a file and a provenance.

**Nothing loaded it.** `static/index.html` had no `<script>` for it, no module
imported it, and `static/sw.js` did not precache it. The 2FA QR code a user
actually sees is produced **server-side** by the Python `qrcode[pil]` package
(`routes/auth_routes.py:268`) and delivered as a data URL. The table above said
"QR-code rendering (2FA setup)" until 2026-09-16 and that had never been true of
this file.

**So it is gone** (`B338`, 2026-09-17). `Law 1` is *we add, never subtract*, and
it is about **behaviour**: removing a working feature to make a fix simpler is a
defect. There was no behaviour here. What there was, in a repository about to go
public, was 24 KB of unreferenced third-party JavaScript in the served surface,
a `CREDITS.md` row describing a use that had never existed, and a second package
(`dijkstrajs`) bundled inside it that nothing in this repository had declared
until `B337` rebuilt the file to find out. The alternative — wiring it up so the
2FA page draws the code client-side — is a change to `static/js/settings.js` and
`static/index.html`, i.e. a feature somebody should decide to build rather than
a use invented to justify bytes already in the tree.

**The paperwork stays.** The `node-qrcode` and `dijkstrajs` rows above, their
licence texts in [`licenses/`](licenses/), and their `INVENTORY` entries are all
still here, with the file column saying *through 2026-09-17*. Those bytes ship
in every tag of this repository up to that date, and deleting the notice for
bytes somebody can still check out is how attribution rots backwards — the same
reasoning `B334` applied to the four packages that left the html2pdf bundle.
What did go is the *fingerprint*: `.pantheon/check-vendored-versions.py` records
the sha256 of what we serve, and a hash for a file that is not there is a hash
over nothing. Removing the record and leaving the notice is not an
inconsistency; they answer different questions.

### The html2pdf bundle carried an old jsPDF, and it is gone

**`B421`, 2026-10-29 — the owner's call (`D-2026-10-29-02` §2): "Use jsPDF's
own html()."** The bundle is out of `static/lib/`. The PDF a document exports
as where the browser cannot print it (`B1333`'s fallback, `_rasterisePdf` in
`static/js/document.js`) is drawn by jsPDF 4.2.1's `html()`, from three
published files loaded in order — `purify.min.js` (DOMPurify 3.4.17),
`html2canvas.min.js` (1.4.1), `jspdf.umd.min.js` (4.2.1) — each byte-identical
to a file in its registry tarball (checked against the registry's own
`dist.integrity`), each its own record in
[`.pantheon/check-vendored-versions.py`](.pantheon/check-vendored-versions.py),
each bumpable alone. All three return zero advisories (OSV, 2026-10-29). Option
(c) below — html2pdf's own three files — was measured on 2026-10-28 not to move
a single advisory, because html2pdf.js 0.14.0's non-bundle build still carries
jsPDF 4.0.0 and DOMPurify 3.3.1 inside it; that is why the owner was asked.

What changed for a person: the fallback file is **text**, not JPEG tiles — `html()`
hands html2canvas jsPDF's own canvas, whose 2D context writes PDF operators —
so it can be selected and searched, as the printed frame's can. And it
produces a file again: measured on the tree before this row, html2pdf and all,
a document with a fenced code block exported nothing — html2canvas copies the
live page's computed style onto every SVG it clones, the code block's icons
compute to `oklab(…)`, and its parser throws (`B1322`'s defect, one layer
down); the clone now drops any colour it cannot read. html2pdf's
link plugin, which Pantheon had on by default, is rebuilt (`_pdfLinkBoxes`): a
`http(s)`/`mailto` link in the document is a link in the file. Its page-break
plugin is not, because it had nothing to act on (measured in Chromium: zero
elements of an export carry a break rule; `static/style.css`'s one is inside
`@media print`). And one thing is lost, and said rather than hidden: `html()`
writes with the PDF's built-in fonts, which draw Windows-1252 and nothing else,
so Cyrillic, CJK and emoji come out wrong — the export tells the person which
characters, and that *Export as Word* keeps them. Driven end to end in
`tests/test_the_fallback_pdf_is_jspdfs_own_with_its_links_in_a_browser.py`.

The paperwork for what the bundle carried stays — its rows above say *through
2026-10-29* — for the reason `B334` and `B338` give. What follows is how
`B336` decided to wait, kept because it is the record of why the owner was
asked.

`B336`, decided 2026-09-17. **The decision was (a): stay on the published
artifact, and make the waiting machine-checked.**

The measurement first, because it is unflattering. `html2pdf.js` 0.14.0 is the
current release and has no advisory of its own. The bundle it publishes carries
**jsPDF 4.0.0** — nine open advisories, one CRITICAL — and **DOMPurify 3.3.1** —
eighteen. jsPDF 4.2.1 and DOMPurify 3.4.15 both return zero. So the file we
serve contains twenty-seven open advisories that a scanner will find, and saying
otherwise would be a lie by omission.

**None of them is reachable here, and that is a measurement rather than a
hope.** `static/js/document.js` calls `html2pdf().from(element)` — the *element*
branch — which is pinned by a test that drives the real call site rather than
reading it. DOMPurify is invoked in exactly one place inside html2pdf, the
string branch of `from()`, so on our path it is never invoked at all; the
bundle's other consumer is canvg, which our path does not reach. jsPDF's
injection advisories each require an API this application does not call —
`addJS`, `createAnnotation`, `addMetadata`, the AcroForm classes, `output()`
with a new-window option — and the two Node-only ones (`loadFile` LFI, the
`addJS` race) are structurally unreachable in a browser. Each of the
twenty-seven is written down, one per advisory id, in the record in
[`.pantheon/check-vendored-versions.py`](.pantheon/check-vendored-versions.py),
beside the version it excuses.

**Why not rebuild the bundle against current dependencies.** Because every file
in `static/lib/` except the one we just deleted is byte-identical to a published
upstream artifact, and that property is what lets a stranger verify our recorded
hashes against a registry instead of trusting us. A webpack rebuild of a 946 KB
bundle is not reproducible across terser and loader patch releases, so the hash
we recorded would be verifiable by nobody — and we would have traded a checkable
supply chain for zero reachable vulnerabilities. `B337` set the rule this
follows: we build a vendored file ourselves *only* when upstream publishes none.
Here upstream publishes one.

**Why not split the bundle into three published files** — `html2pdf.js`, `jspdf`
and `html2canvas`, each independently bumpable and each upstream's own bytes.
Because that is the right answer and it is not a `CREDITS.md` change: it needs
the loader in `static/js/document.js` to fetch three scripts in order. It is
filed as `B421`.

**What stops this being a note nobody reads.** The record now carries
`contains=`: each inner package, the version the bytes actually say, and a
literal witness string — `M.version="4.0.0"` in the bundle, `@license DOMPurify
3.3.1` in the sidecar. `check-vendored-versions.py` rule 6 reads those out of
the shipped file on every gate run, offline, so a replacement bundle carrying a
different jsPDF fails until somebody re-measures and re-checks every excuse
against the new version. And `.github/workflows/vendored-freshness.yml` now asks
OSV about the *inner* packages every week, so the day html2pdf.js publishes a
release built against jsPDF 4.2.1, the workflow says so.

### What is inside a bundle, and how this repository knows

`B339`, 2026-09-17. `check-licences.py` rule 7 derives a bundle's contents from
`node_modules/<package>/` paths left in the shipped bytes. That worked, and it
is how `B46` found three Microsoft `vscode-*` packages nobody knew were inside
`mermaid.min.js`. It has one input, and a bundler that does not leave module
paths makes a bundle indistinguishable from an ordinary one-library file — which
is how `dijkstrajs` shipped inside `qrcode.min.js`, undeclared, from before the
fork until somebody rebuilt the file to find out.

Rule 8 is the fix, and it is not a longer list. **Every vendored script now has
to say how its contents are known, there is no default, and each answer is
checked against the bytes:**

| answer | what it means | what is checked |
|---|---|---|
| `derived` | webpack/pnpm left module paths | derivation must still find packages — finding none is the alarm |
| `esbuild` | esbuild's own `Bundled license information:` block names them | the block must be there and name modules |
| `sidecar` | the bundler wrote the notices to a file and points at it from inside the bytes | the pointer, the file, and **every notice in it claimed by an entry** |
| `single` | upstream's own artifact for one package | derivation finds nothing **and** every legal comment in the file is claimed |
| `build` | we built it | a record under `.pantheon/vendored-builds/` naming the file, the command and the packages |

**Reading a bundle's own notices for the first time found eleven packages
shipping here with no notice anywhere.** `swagger-ui-bundle.js` carries no module
paths at all — rule 7 derived zero packages from 1.5 MB — and points at an
extracted sidecar that nothing had ever read against the inventory. Inside it:
**React** (`react`, `react-dom`, `scheduler`, `use-sync-external-store`),
`immutable`, `classnames`, `deep-extend`, `fast-json-patch`, `repeat-string`,
`safe-buffer`, `buffer` and `ieee754`. Reading esbuild's block in
`mermaid.min.js` found `lodash-es` and `cytoscape`. Reading the legal comments in
`docx.umd.min.js` found `buffer`, `ieee754` and `string.fromcodepoint`. Every one
of them now has a row in the table above, a licence text in
[`licenses/`](licenses/) and an `INVENTORY` entry. This is `P0-21b` again — a
sidecar present and unread — in the one bundle nobody had thought to look at.

**`B424`, 2026-10-29 (`D-2026-10-29-02` §4): docx 9.7.1, and forty-nine
packages declared.** docx 8.5.0's rollup build left no module paths, so it
answered `single`. 9.7.1's Vite build — upstream's own `dist/index.umd.cjs`,
shipped byte for byte as `docx.umd.min.js` — leaves a `//#region
node_modules/<pkg>/` marker for every module it took, so it answers `derived`
and rule 7 reads **45** packages out of it: `jszip`, `xml`, `xml-js`, `sax`,
`nanoid`, `hash.js`, the Node polyfills Vite injects (`buffer`, `events`,
`util`, `stream-browserify`, `readable-stream`, `string_decoder`, …) and the
`es-*`/`is-*` shim family behind `util.types`. They were in 8.5.0 too; that
build did not say so. Four more are inside files the build took whole, where
no marker reaches: JSZip's own browserify `dist/jszip.min.js` carries `lie`,
`immediate` and `setimmediate` (its module map names them), and
vite-plugin-node-polyfills' prebuilt `process` shim is `process`'s
`browser.js`. All forty-nine have a row above. Each text is the package's own,
from the release the registry resolves docx 9.7.1's ranges to as of its
publication (2026-05-27) — except `sax`, whose release was read off the code
instead (1.2.4: 1.3.0's `parsedEntity` is not there), because sax relicensed
from ISC to BlueOak-1.0.0 at 1.4.2 and the resolver would have said 1.6.0.
`hash.js` ships no LICENSE file; its text is its README's *LICENSE* section,
verbatim. JSZip is offered under MIT **or** GPLv3 and is taken under MIT; the
file in [`licenses/`](licenses/) carries both offers, as DOMPurify's does.

**`B2219`, 2026-11-24 (`D-2026-11-24-04`): docx 9.16.0, and two packages
inside it.** Between 9.7.1 and 9.16.0 docx replaced JSZip with `fflate` and
dropped its XML libraries and every Node polyfill Vite injected. The build now
marks its modules as `// src/…` and `// node_modules/<pkg>/…` comments rather
than `//#region`, and names two packages: `fflate` and `nanoid`, both already
declared. Fifty rows above now say *through docx 9.7.1* and keep
their texts, because every tag up to this one ships them (`B334`'s and `B338`'s
rule). Rule 8 counted packages to tell a readable bundle from one whose paths
were stripped, and two read as stripped; it now also counts the per-module
markers, which a stripped build would lose with the paths.

**`B421`, the same day: `single` was held to its notices three more times.**
`jspdf.umd.min.js` carries twenty-eight legal comments. Most are jsPDF's own
plugins in their authors' names; the rest are code jsPDF ships in its own
source from somebody else — `omggif`, Adobe's JPEG encoder, a WebP decoder,
`pako`, Joseph Myers' md5 (whose notice says he *"does not specify a particular
license"*), FPDF's RC4 (*"no usage restriction"*) and Stoyan Stefanov's
RGBColor — and each now has an entry. `html2canvas.min.js` carries Microsoft's
`tslib` header, and html2canvas's own four dependencies (`css-line-break`,
`text-segmentation`, `utrie`, `base64-arraybuffer`) are inside it with no
notice at all; all five have rows now. Inside the html2pdf bundle these were
either in a sidecar rule 8 did not read for a `derived` answer, or nowhere.

**`B1959`, 2026-11-07: what mammoth carries, read from its module maps.**
`mammoth.browser.min.js` is mammoth 1.12.3's own browserify build. Browserify
leaves no `node_modules/` paths for rule 7, and mammoth's build strips every
legal comment, so rule 8 sees one library and `single` passes. What browserify
does leave is one map per module, from each `require` string to the module that
answers it (`{"../utils":32,"readable-stream":16}`), and the keys that are not
relative paths name the packages inside: **eighteen**. Nine already had a text
here as contents of docx, jsPDF or Swagger UI, and their rows above now name
this file too: `base64-js`, `buffer`, `ieee754`, `immediate`, `jszip`, `lie`,
`pako` and `process` — but not `readable-stream`, whose key here is JSZip's
one-line shim re-exporting a `stream` the build mapped to nothing, so none of
its code ships in this file. The other nine had no notice anywhere:
`@xmldom/xmldom`, `bluebird`, `dingbat-to-unicode`, `isarray`, `lop`, `option`,
`set-immediate-shim`, `underscore` and `xmlbuilder`. Each now has a row, a text
and an `INVENTORY` entry. Each text is the package's own, at the release mammoth
1.12.3's lockfile resolves; where the published archive has no LICENSE file,
`isarray`'s text is its README's *License* section, verbatim,
`set-immediate-shim`'s is the `license` file at its repository's `v1.0.1` tag,
and `dingbat-to-unicode` (BSD-2-Clause by its `package.json`) carries the
`js/LICENSE` its repository added later. The checker does not read browserify
maps — teaching rule 7 to would make this a third derived bundle, a change of
its own — so `tests/test_bundled_package_notices.py` reads them out of the
shipped bytes and fails when a mammoth bump changes what is inside.

### How these stay current

The versions in the table above used to live in this file's prose and nowhere a
machine could read. [`.pantheon/check-licences.py`](.pantheon/check-licences.py)
checks *attribution* and is deliberately silent about which release the bytes
are, because attribution does not change when a library is upgraded. So the
versions drifted, and on 2026-09-16 the only way anyone learned how far behind
they were was that a person went and looked (`B330`).

There are now two checks, split along the one line that matters — whether the
network is required.

| | What it asks | Where it runs |
|---|---|---|
| [`.pantheon/check-vendored-versions.py`](.pantheon/check-vendored-versions.py) | Do the recorded version and hash match the shipped bytes, and does this file's prose carry that version? | The offline gate, and CI. **Never touches the network** (`Law 16`). |
| [`.github/workflows/vendored-freshness.yml`](.github/workflows/vendored-freshness.yml) | Is there a newer release upstream, and does OSV know an advisory affecting what we ship? | CI only, weekly and on demand. |

The offline checker does not own a second list of these files.
`check-licences.py`'s `INVENTORY` is the list; each version record is keyed by an
entry's name there, and the check fails if either side names something the other
does not. Pyodide and Swagger UI keep their hashes in the `MANIFEST.json` their
own fetch scripts write, and the checker reads those rather than copying them.

Run `python3 .pantheon/check-vendored-versions.py --report` for the table: every
vendored file, its library, its version, the date somebody last confirmed that
version against upstream, and its sha256 recomputed from the tree.

---

## Loaded at runtime from a CDN

**Nothing. This section is empty as of 2026-09-01, and that is the point.**

Pyodide was the last entry and is now vendored — see
[vendored libraries](#vendored-libraries--staticlib). With it went the final
`https://cdn.jsdelivr.net` allowance in the Content-Security-Policy, which had
been in `script-src`, `style-src` **and** `font-src`. Every byte the app loads
now comes from its own origin.

The heading stays rather than being deleted, because "we removed the CDN loads"
is a claim that needs somewhere to be falsified. If a library reappears here, it
belongs in this table with its licence, and `.pantheon/check-licences.py` will
not catch it — a CDN load ships no file, so rule 1 has nothing to see. That is a
known limit of the checker and this table is the compensating control.

*Measured 2026-08-27: `static/js/codeRunner.js:156,158` is the only third-party
CDN load left in the tree — Mermaid and KaTeX used to load this way and are now
vendored.*

**And the measurement above was of the tree, which is not the same as the
surface.** `B212`, 2026-09-16: FastAPI's `/docs` and `/redoc` were built by the
framework at request time and named the CDN host and two more —
`fonts.googleapis.com` for ReDoc's webfonts and `fastapi.tiangolo.com` for a
favicon — so a file scan of `static/**` found nothing and three hosts were in
the served HTML anyway. Nothing ever left: `default-src 'self'`, `font-src
'self'` and `img-src 'self' data: blob:` refused all five subresources. Swagger
UI is vendored now and `/docs` is served from this origin; ReDoc is not, and
`/redoc` says so rather than serving a page that names hosts it cannot reach.
The guard that would have caught it asks the running app for every page it
serves, not the directory the files are in
(`tests/test_no_cdn_anywhere_in_served_frontend.py`).

**Pyodide is MPL-2.0 and the paperwork landed with the bytes.** The five files
live in `static/lib/pyodide/` with a `MANIFEST.json` pinning each one's SHA-256.
MPL §3.2
attaches on *distribution* — pointing a browser at jsDelivr distributed nothing,
shipping the files does — so `P16-18` wrote this requirement onto the `P16-07`
row a commit before it came due, and `P16-07` paid it in the same commit that
vendored: licence text in [`licenses/`](licenses/), an `INVENTORY` entry in
[`.pantheon/check-licences.py`](.pantheon/check-licences.py), and the table row
above. MPL is **file-level** copyleft: it binds the covered files and their
modifications, and §3.3 expressly permits distributing them inside a larger work
under a secondary licence. Pantheon ships them **unmodified**, so the obligation
is the notice and the source pointer, both discharged here. It does not reach
Pantheon's own code, and the AGPL does not reach Pyodide's.

**[PDFObject](https://github.com/pipwerks/PDFObject) 2.1.1 (MIT)** was credited
by the acknowledgements Pantheon inherited, as a second CDN-loaded library for
inline PDF embedding. A case-insensitive search of the whole tree on 2026-08-27
finds it in no source file, no template and no stylesheet — the only match
outside this file is an unrelated identifier inside the html2pdf bundle. The
credit is kept on the record here rather than dropped silently, but this
repository does not appear to load PDFObject.

---

## Fonts

All shipped unmodified but one. **Do not subset or re-convert them** — that
produces a Modified Version and OFL §3's Reserved Font Name restriction then
applies. The one exception is Noto Sans CJK, below, which is subset on purpose
and whose Reserved Font Name the subset does not use.

| Font | Files | Licence | Author | Reserved Font Name |
|---|---|---|---|---|
| [Fira Code](https://github.com/tonsky/FiraCode) | `static/fonts/FiraCode-{Light,Regular,SemiBold}.woff2` | SIL Open Font License 1.1 ([`licenses/FiraCode-OFL.txt`](licenses/FiraCode-OFL.txt)) | Nikita Prokopov & contributors | none declared |
| [Geist](https://github.com/vercel/geist-font) via Fontsource 5.3.0 | `static/fonts/Geist-{Regular,Medium,SemiBold}.woff2`, `static/fonts/GeistMono-{Regular,Medium}.woff2` | SIL Open Font License 1.1 ([`licenses/Geist-OFL.txt`](licenses/Geist-OFL.txt)) | Vercel, with basement.studio | none declared |
| [Instrument Serif](https://github.com/Instrument/instrument-serif) via Fontsource 5.3.0 | `static/fonts/InstrumentSerif-Regular.woff2` | SIL Open Font License 1.1 ([`licenses/InstrumentSerif-OFL.txt`](licenses/InstrumentSerif-OFL.txt)) | The Instrument Serif Project Authors | none declared |
| [Inter](https://github.com/rsms/inter) v4.1 | `static/fonts/Inter-{Regular,Medium,SemiBold}.woff2`, `static/lib/pdf-fonts/Inter-{Regular,Bold,Italic,BoldItalic}.ttf` | SIL Open Font License 1.1 ([`licenses/Inter-OFL.txt`](licenses/Inter-OFL.txt)) | Rasmus Andersson | none declared |
| [Noto Sans CJK](https://github.com/notofonts/noto-cjk) SC v2.004, two subsets | `static/lib/pdf-fonts/NotoSansCJKsc-{Regular,Symbols}.subset.ttf` | SIL Open Font License 1.1 ([`licenses/NotoSansCJK-OFL.txt`](licenses/NotoSansCJK-OFL.txt)) | Adobe, for Google's Noto project | **yes — `Source`**, which the subset's name does not use |
| [OpenDyslexic](https://opendyslexic.org/) | `static/fonts/OpenDyslexic-{Regular,Bold}.woff2` | SIL Open Font License 1.1 ([`licenses/OpenDyslexic-OFL.txt`](licenses/OpenDyslexic-OFL.txt)) | Abbie Gonzalez | **yes — `OpenDyslexic`** |
| KaTeX (20 faces) v0.19.3 | `static/lib/katex/fonts/*.woff2` | SIL Open Font License 1.1 ([`licenses/KaTeX-fonts-OFL.txt`](licenses/KaTeX-fonts-OFL.txt)) | Design Science, Inc. and Khan Academy | **yes — every face** |

**The fallback PDF's faces (`B1674`, `D-2026-10-29-03` §3).** `static/lib/pdf-fonts/`
holds what *Print as PDF* embeds when the browser's print frame cannot print and
jsPDF draws the file instead — fetched only for a document that has characters
jsPDF's built-in (Windows-1252) fonts cannot draw. Inter's four `.ttf` faces are
the v4.1 release's `extras/ttf/` files byte for byte (`Inter-4.1.zip`; its
`extras/woff-hinted/` holds `static/fonts/`'s three `.woff2` byte for byte, which
is how their version was established). The CJK face is Noto Sans CJK SC's
variable TrueType at tag `Sans2.004`, cut by `scripts/build-pdf-cjk-font.py` to
the characters GB 2312, Big5, JIS X 0208 and KS X 1001 encode plus the kana,
CJK punctuation and fullwidth blocks (20,340 glyphs of 65,535), with its weight
fixed at Regular. jsPDF takes TrueType outlines, not the CFF of Noto CJK's
`.otf`s, which is why it is this file. The same build cuts a second face from
the same source (`B1691`): `NotoSansCJKsc-Symbols.subset.ttf`, 73 KB, the box
drawing, blocks, maths, enclosed numbers and dingbats it draws (and a few
small blocks outside the CJK face's) less what Windows-1252 and Inter draw —
532 characters, fetched for a Latin document's `├──` instead of the 6.4 MB
face. `.pantheon/check-vendored-versions.py` holds each file's sha256.

The 20 KaTeX faces are `KaTeX_AMS`, `KaTeX_Caligraphic`, `KaTeX_Fraktur`,
`KaTeX_Main`, `KaTeX_Math`, `KaTeX_SansSerif`, `KaTeX_Script`, `KaTeX_Size1–4`
and `KaTeX_Typewriter`, copyright Design Science, Inc. and Khan Academy.
*(Counted 2026-08-27: 20 `.woff2` files in `static/lib/katex/fonts/`.)*

> **A GohuFont credit was removed from this table on 2026-08-27, and the reason
> belongs on the record.** `static/fonts/custom/GohuFont.ttf` was credited to
> Hugo Chargois under the WTFPL. It was not GohuFont. Measured from the file
> before deleting it: 1,468 bytes, 13 sfnt tables, **3 glyphs**, and a `name`
> table reading `Untitled1` (family), `Copyright (c) 2025, Unknown` (copyright),
> `FontForge 2.0 : Untitled1 : 1-3-2025` — a FontForge scratch file, not a
> typeface. It was the one affirmatively false statement in this repository's
> attribution rather than a merely incomplete one, so the file and its credit
> row went together (`P0-23`, D-2026-08-26-06). Nothing rendered with it.

---

## Vendor marks — `static/icons/`

Two of the images in `static/icons/` are other projects' brand marks. They are
not code and carry no licence text, which is exactly why they went nine months
without an entry anywhere: an attribution audit looks for `LICENSE` files, and a
logo does not have one.

| Mark | Files | Project | Why it is here |
|---|---|---|---|
| Ollama | `static/icons/ollama-mark.png`, `static/icons/ollama-mark-crop.png` | [Ollama](https://github.com/ollama/ollama) (MIT) | Labels the Ollama backend in the Forge's model list, download and serve views |
| SGLang | `static/icons/sglang-mark.png`, `static/icons/sglang-logo.png` | [SGLang](https://github.com/sgl-project/sglang) (Apache-2.0) | Labels the SGLang backend in the same views |

**What Pantheon claims, and does not.** These marks are used **nominatively** —
to name the thing a row is about, the way a table of adapters is allowed to say
which adapter. Pantheon is not affiliated with, endorsed by or sponsored by
either project. The marks belong to their owners; a permissive software licence
covers a project's *code*, not its trademarks, so neither MIT nor Apache-2.0 is
what permits this and nothing in `licenses/` should suggest otherwise. Either
owner may ask for the mark to be removed, and the answer would be yes — they are
four PNGs behind a `background: currentColor` mask, and the UI degrades to text
labels without them.

**Both were already in the tree at `fff72ec`** — the baseline import of
cybertooth `c3b2120`, which is the earliest tree this was measured on, and not
the fork point, which is `b4d1293` — and neither was mentioned in Odysseus's
acknowledgements or in this file until 2026-09-01. They were found the same week as OpenMoji and for the
same reason: someone finally compared what is *on disk* against what this file
*says*. That comparison is now `.pantheon/check-licences.py`, and it runs in CI.

> The Ollama entry under [Companion services](#companion-services--interoperated-with-not-bundled)
> says those projects are "not distributed with this project". That is true of
> Ollama's *software* and was never true of its mark. The line stays where it
> is, because Ollama genuinely is a companion service; this section is the part
> that ships.

---

## Python dependencies

Core (`requirements.txt`) and optional (`requirements-optional.txt`). Licences
below were re-read from each distribution's own published metadata on
2026-08-27 rather than carried from the inherited acknowledgements. Voice
(`requirements-voice.txt`, which the Docker image installs by default) was
read the same way on 2026-10-31, with what its wheels carry inside them.

| Package | Where | Licence |
|---|---|---|
| FastAPI | core | MIT |
| Uvicorn | core | BSD-3-Clause |
| websockets | core — Uvicorn's WebSocket server, and the live desktop's stream from the workstation (`D-2026-10-31-01`) | BSD-3-Clause |
| python-multipart | core | Apache-2.0 |
| python-dotenv | core | BSD-3-Clause |
| HTTPX | core | BSD-3-Clause |
| **httpcore** | core | BSD-3-Clause |
| **certifi** | core — the CA bundle httpx and httpcore check HTTPS against, pinned past the eMudhra incident (`B1925`) | MPL-2.0 |
| **httpx2** | core — the MCP SDK's HTTP transports and `src/mcp_manager.py`'s MCP client (`B621`), and the test client | BSD-3-Clause |
| Pydantic / pydantic-settings | core | MIT |
| SQLAlchemy | core | MIT |
| pypdf | core | BSD-3-Clause |
| BeautifulSoup4 | core | MIT |
| charset-normalizer | core | MIT |
| NumPy | core | BSD-3-Clause (with bundled components under 0BSD, MIT, Zlib and CC0-1.0) |
| ChromaDB (`chromadb-client`) | core | Apache-2.0 |
| fastembed | core | Apache-2.0 |
| youtube-transcript-api | core | MIT |
| markdown | core | BSD-3-Clause |
| **nh3** | core | MIT |
| icalendar | core | BSD-2-Clause |
| **python-dateutil** | core | Dual — Apache-2.0 OR BSD-3-Clause |
| caldav | core | GPL-3.0-or-later OR Apache-2.0 (dual; used under Apache-2.0) |
| cryptography | core | Apache-2.0 OR BSD-3-Clause |
| bcrypt | core | Apache-2.0 |
| MCP (Model Context Protocol SDK, on the 2.x line since `B621`) | core | MIT |
| **mcp-types** | core — installed by the MCP SDK 2.x, which pins it to its own version | MIT |
| pyotp | core | MIT |
| qrcode\[pil] | core | BSD-3-Clause |
| croniter | core | MIT |
| pytest / pytest-asyncio | core | MIT / Apache-2.0 |
| faster-whisper | voice (`requirements-voice.txt`, in the Docker image by default) and optional — local speech-to-text | MIT |
| **CTranslate2** | voice — installed by faster-whisper; runs Whisper | MIT |
| **PyAV** (`av`) | voice — installed by faster-whisper, pinned below 19 (`B1716`); decodes a recording | BSD-3-Clause; its wheel carries FFmpeg's libraries, LGPL-3.0-or-later, and the x264 and x265 encoders, **GPL-2.0-or-later** (see *Licence scope*) |
| **piper-tts** | voice (`requirements-voice.txt`, in the Docker image by default) — the Piper voice | **GPL-3.0-or-later** (carries espeak-ng; see *Licence scope*) |
| **pathvalidate** | voice — installed by piper-tts, for its command line | MIT |
| kokoro | optional — local text-to-speech | Apache-2.0 |
| `soundfile` (python-soundfile) | optional — audio I/O for kokoro | BSD-3-Clause |
| **`ddgs`** | optional — DuckDuckGo search provider | MIT |
| markitdown\[docx,pptx,xlsx,xls] | optional — Office/EPUB text extraction | MIT |
| **PyMuPDF** | optional — see below | **AGPL-3.0** (dual: AGPL-3.0 or an Artifex commercial licence) |

**`duckduckgo-search` → `ddgs`.** The inherited acknowledgements credited
`duckduckgo-search`. That package was renamed by its author; this project
depends on **`ddgs`** (`requirements-optional.txt:28`) and imports it as
`from ddgs import DDGS` (`services/search/providers.py:418`). Both are MIT and
both are by deedy5; the credit here follows the package actually installed.

**`python-magic` — shipped in the Docker image, absent from `requirements.txt`.**
[python-magic](https://github.com/ahupp/python-magic) 0.4.27 (**MIT**, © Adam
Hupp) is pip-installed inside the Docker image only (`Dockerfile:84`), together
with the Debian `libmagic1` shared library it dlopens. It is deliberately absent
from `requirements.txt` because it resolves libmagic at import time and would
regress pip/venv installs on hosts without the library. It backs content-based
MIME sniffing in `src/upload_handler.py`.

---

## JavaScript dependencies

Pantheon has no bundler and no framework — ES modules load directly, and
everything a browser needs is vendored under `static/lib/` and credited above.
One npm entry ships, `@playwright/mcp` (the built-in browser server); the
others ship in nothing:

| Package | Where | Licence |
|---|---|---|
| [`@playwright/mcp`](https://github.com/microsoft/playwright-mcp) `0.0.88` | `package.json` — `dependencies` | Apache-2.0 |
| [`acorn`](https://github.com/acornjs/acorn) `8.19.2` | `package.json` — `dependencies` | MIT |
| [`@antithesishq/bombadil`](https://github.com/antithesishq/bombadil) `^0.9.0` | `package.json` — `devDependencies` | MIT |
| [`playwright`](https://github.com/microsoft/playwright) `1.66.1` | `package.json` — `devDependencies` | Apache-2.0 |

*`@playwright/mcp` (`B2632`) is the built-in Browser MCP server. The image
installs it with `npm ci --omit=dev --ignore-scripts` into
`/opt/pantheon/node/`, and the Windows and macOS launchers into the app's own
`node_modules/`, so it is on disk from the first boot and runs with node,
reaching no registry. Read on 2026-12-20 from the registry: 0.0.88, Apache-2.0,
its dependencies `playwright` and `playwright-core` 1.67.0-alpha-2026-12-17,
both Apache-2.0 (this release pins Playwright's own pre-release build); all
three pinned exactly, with their sha512s in `package-lock.json`. It drives the
image's Debian Chromium (`--executable-path`) and downloads no browser.*

*`acorn` is a build tool of the Docker image (`B1591`, `D-2026-10-29-02` §6):
the `js-without-comments` stage installs it with `npm ci --omit=dev` and runs
`scripts/strip-js-comments.mjs`, which uses its parser to take the comments out
of Pantheon's own modules. What the image copies out of that stage is those
modules; no byte of acorn reaches the image. Pinned exactly, with its sha512 in
`package-lock.json`; read on 2026-10-29 from the registry: MIT, no
dependencies, published 2026-10-05. The CI suite installs it the same way to
drive the stage's command.*

*`bombadil` re-read on 2026-12-22 (`B3207`, the monthly dependency audit) at
0.9.0: `npm view` still says MIT with no dependencies. Read on 2026-12-05
(`B2431`) from `package.json`, from
`package-lock.json`'s recorded `"license": "MIT"` for the pinned 0.8.1, and
from the registry's record of the 0.8.1 package (`npm view`: MIT, no
dependencies; first read on 2026-11-24, `B2213`, from the 0.8.0 tarball's own `package.json`) — still MIT, still zero runtime
dependencies, its JavaScript surface still types-only beside the fuzzer's
native binaries. The range in each row is the one `package.json` declares:
`check-licences.py` rule 9 fails when the two disagree, so a bump that moves
one side and not the other is red in CI (`B623`).*

*`playwright` (`B2604`, `code-ide` P38) drives a headless Chromium in the CI
job that opens the Code page in a real browser. Read on 2026-12-19 from the
registry: 1.66.1, Apache-2.0, its one dependency `playwright-core` 1.66.1, also
Apache-2.0; pinned exactly, with both sha512s in `package-lock.json`. It is a
dev dependency: the image installs with `--omit=dev`, so none of it ships, and
the browser it downloads exists only on the CI runner.*

---

## Docker image — pre-built third-party wheels

The image's first build stage (`Dockerfile:1-10`) runs
`docker/build-realesrgan-wheels.sh`, which downloads three unmaintained
dependencies of Real-ESRGAN, **patches their `setup.py`**, builds wheels from
the patched source, and pre-installs those wheels into the final image
(`Dockerfile:87-92`). The patch is a one-line fix to `get_version()`: these
packages read their version with `exec()` + `locals()['__version__']`, which
raises `KeyError` on Python 3.13+ under PEP 667.

**These wheels are redistributed inside the Pantheon image, and they are
modified copies**, so their notices travel with them and the Apache-2.0 change-
notice obligation applies to the two Apache components.

| Package | Version | Upstream | Licence |
|---|---|---|---|
| basicsr | 1.4.2 | [xinntao/BasicSR](https://github.com/xinntao/BasicSR) | Apache-2.0 |
| gfpgan | 1.3.8 | [TencentARC/GFPGAN](https://github.com/TencentARC/GFPGAN) | Apache-2.0 — © 2021 THL A29 Limited, a Tencent company; its `LICENSE` excepts the third-party components it lists |
| facexlib | 0.3.0 | [xinntao/facexlib](https://github.com/xinntao/facexlib) | MIT — © 2020 Xintao Wang |

*Licences read on 2026-08-27 from each project's own `LICENSE` file and, for
facexlib, from the `LICENSE` inside the exact `facexlib-0.3.0` sdist that this
build downloads. Note for anyone auditing: facexlib's PyPI metadata says
"Apache License 2.0" while the `LICENSE` file it actually ships says MIT. The
shipped file governs.*

**[Real-ESRGAN](https://github.com/xinntao/Real-ESRGAN) itself (BSD-3-Clause,
© 2021 Xintao Wang) is not distributed with Pantheon.** It powers the image
editor's Denoise and Upscale tools (`routes/gallery/gallery_routes.py`), and it
is installed on demand from the Forge's dependency list
(`routes/shell_routes.py`) — the three wheels above exist only so that
`pip install realesrgan` resolves without rebuilding sdists that fail on Python
3.14. Its model weights (`realesr-general-x4v3`, `RealESRGAN_x4plus`) are
downloaded at runtime from Real-ESRGAN's own GitHub releases and are likewise
not redistributed here.

---

## Docker image — speech models

The image bakes one speech-to-text model and one voice into
`/opt/pantheon/seed-models` while it is built (`BAKE_MODELS` with
`INSTALL_VOICE`, `B1716`, `B1717`), read in place at runtime and never copied
into the data volume. Neither is modified.

| Model | From | Licence |
|---|---|---|
| Whisper `base`, in CTranslate2's format (`WHISPER_SEED_MODEL`) | [`Systran/faster-whisper-base`](https://huggingface.co/Systran/faster-whisper-base), a conversion of OpenAI's [Whisper](https://github.com/openai/whisper) weights | MIT (OpenAI's weights, and the conversion) |
| Piper voice `en_US-ljspeech-medium` (`PIPER_SEED_VOICE`) | [`rhasspy/piper-voices`](https://huggingface.co/rhasspy/piper-voices), `en/en_US/ljspeech/medium/` | Trained on the [LJ Speech](https://keithito.com/LJ-Speech-Dataset/) recordings, which their authors put in the public domain; the voice's own terms are in its model card, baked beside it as `en_US-ljspeech-medium.MODEL_CARD` |
| Kokoro-82M v1.0 exported to ONNX, `kokoro-v1.0.onnx` (`B1728`), baked into `seed-models/kokoro/` | [`hexgrad/Kokoro-82M`](https://huggingface.co/hexgrad/Kokoro-82M)'s weights, as the [`kokoro-onnx`](https://github.com/thewh1teagle/kokoro-onnx) project exports and publishes them in its GitHub release `model-files-v1.0` | Apache-2.0 (the weights; the README of [`hexgrad/kokoro`](https://github.com/hexgrad/kokoro), Kokoro's own code: *"Apache-licensed weights"*). `kokoro-onnx`, which made the export, is MIT. Checked against its SHA-256 (`services/tts/kokoro_cpu.py` `KOKORO_FILES`) wherever it arrives |
| Kokoro's voices, `voices-v1.0.bin` (`B1728`) | the same release; Kokoro-82M's voice styles | Apache-2.0, as above; the same SHA-256 check |

*Not re-read from the source at the time of writing: this sandbox's proxy
refuses Hugging Face, so the image build that fetches both has not run here.
The voice's model card is baked with it so the terms travel with the copy; the
first build should read it against this row.*

*Kokoro's two files come from GitHub, which this sandbox can reach: they were
fetched, hashed and spoken with here on 2026-11-01, and `hexgrad/kokoro`'s
README and `kokoro-onnx`'s licence were read then.*

### Chatterbox, the voice for an NVIDIA GPU

Built from `voice/chatterbox/` (`B1729`) only by an operator who opts in with
`COMPOSE_PROFILES=chatterbox` beside the NVIDIA overlay; not part of
Pantheon's image, and not modified.

| Component | From | Licence |
|---|---|---|
| `chatterbox-tts` 0.1.7, the Chatterbox models' code | [`resemble-ai/chatterbox`](https://github.com/resemble-ai/chatterbox) (PyPI `chatterbox-tts`) | MIT |
| Chatterbox Turbo's weights, fetched while the image is built | [`ResembleAI/chatterbox-turbo`](https://huggingface.co/ResembleAI/chatterbox-turbo) | MIT, as Resemble AI publishes them (*not re-read here: the sandbox's proxy refuses Hugging Face; the first build should read the model card against this row*) |
| `resemble-perth`, the inaudible watermark every sentence carries | [`resemble-ai/Perth`](https://github.com/resemble-ai/Perth) (PyPI `resemble-perth`) | MIT |
| The base image, PyTorch 2.6.0 with CUDA 12.4 and cuDNN 9 | [`pytorch/pytorch`](https://hub.docker.com/r/pytorch/pytorch), pinned by digest in `voice/chatterbox/Dockerfile` | BSD-3-Clause (PyTorch); NVIDIA's CUDA and cuDNN libraries inside it are under NVIDIA's own licences |
| FastAPI, uvicorn and `huggingface-hub`, at the pins in `voice/chatterbox/requirements.txt` | PyPI | MIT, BSD-3-Clause and Apache-2.0 |

---

## Docker images — the live workstation desktop

`D-2026-10-31-01`. The Workstation window shows a person's desktop live through
[KasmVNC](https://github.com/kasmtech/KasmVNC) 1.5.2, Kasm Technologies' own
Ubuntu 24.04 packages, pinned by version and by sha256 per architecture in
`workstation/provision.sh` and refused on a mismatch. Two parts of it ship, in
two different images, and neither is modified.

| Part | Where it ships | Licence |
|---|---|---|
| The X server (`Xkasmvnc`, package `kasmvncserver`) — each person's display | The **workstation's** image and the VM's base image, installed by apt from the pinned package, with the package's own `copyright` file at `/usr/share/doc/kasmvncserver/` | GPL-2.0-or-later (KasmVNC, from TigerVNC, TightVNC and RealVNC; the file also lists the libraries the build links statically) |
| The web client (KasmVNC's fork of [noVNC](https://github.com/kasmtech/noVNC), built into the same package at `usr/share/kasmvnc/www`) | **Pantheon's** Docker image, unpacked from the pinned package in the `desktop-client` stage (`Dockerfile`) to `/opt/pantheon/kasmvnc/www` and served by Pantheon itself (`src/desktop_client.py`) | noVNC's own terms: the JavaScript core MPL-2.0; HTML and CSS BSD-2-Clause; the Orbitron font OFL-1.1; the images CC BY-SA 3.0. The package's `copyright` file declares GPL-2.0-or-later for every file it holds, the client included |

**What travels with the client.** Pantheon's image carries, beside it at
`/opt/pantheon/kasmvnc/LICENSES/`, the package's `copyright` file as it came and
the licence texts the client's own `LICENSE.txt` names, read from
[kasmtech/noVNC](https://github.com/kasmtech/noVNC) at commit `402c0c59` (the
one KasmVNC 1.5.2 was built from) and committed in
[`docker/kasmvnc-client/`](docker/kasmvnc-client/): `noVNC-LICENSE.txt`,
`noVNC-AUTHORS.txt`, and the MPL-2.0, BSD-2-Clause, BSD-3-Clause and OFL-1.1
texts. The source of both parts is KasmVNC's
[v1.5.2 release](https://github.com/kasmtech/KasmVNC/releases/tag/v1.5.2) and that
commit of the client.

**Why neither reaches Pantheon's licence, nor Pantheon theirs.** The server runs
in the workstation, a separate program that Pantheon only talks to over a
socket; the client is a separate program that Pantheon serves to a browser,
unchanged, and that talks to Pantheon over a websocket. Both are aggregation in
AGPLv3 §5's sense, like the composed services above. The client's images
include Kasm Technologies' logo, which is theirs; it is shown as part of their
client and nothing of Pantheon's uses it.

*Read on 2026-10-31 from the two pinned packages themselves (`dpkg-deb -x`) and
from the client's repository at that commit. `vendor/pako/LICENSE`, which the
client's `LICENSE.txt` also lists, is not in that commit; pako is MIT.*

### The workstation's desktop

`D-2026-10-31-02`. The desktop on that display is [XFCE](https://xfce.org/), with
[Papirus](https://github.com/PapirusDevelopmentTeam/papirus-icon-theme) icons
and the [Inter](https://rsms.me/inter/) and
[JetBrains Mono](https://www.jetbrains.com/lp/mono/) typefaces. All of them are
Ubuntu 24.04's own packages, installed by apt in the **workstation's** image
like the rest of its userland (`workstation/provision.sh`), each with its own
`copyright` file under `/usr/share/doc/`; Pantheon ships none of their files.
Their licences, for a reader: XFCE GPL-2.0-or-later and LGPL-2.0-or-later,
Papirus GPL-3.0, Inter and JetBrains Mono OFL-1.1. What Pantheon adds — the
window frames and the wallpaper that `scripts/make-workstation-theme.py` draws,
and the settings in the skeleton (`workstation/skel/.config/`) — is Pantheon's
own, AGPL-3.0-or-later, and the wallpaper's mark is Pantheon's
(`docs/brand/`).

---

## Docker images — the workstation's virtual machines

The VM workstation (`workstation/vm.Dockerfile`, `workstation/vm.py`) is a host
image that runs one virtual machine per person. Everything in it is a separate
program, installed unmodified, that Pantheon's daemon starts and talks to; none
of it is linked into Pantheon. Each package's own `copyright` file is under
`/usr/share/doc/` in that image.

| Part | Where it ships | Licence |
|---|---|---|
| [QEMU](https://www.qemu.org/) (`qemu-system-x86`, `qemu-utils`: the machine and its disk images) | The **VM host** image, from Ubuntu 24.04's packages by apt | GPL-2.0 (QEMU as a whole; parts are LGPL-2.1-or-later, BSD and MIT, as its `copyright` file lists) |
| **KVM**, the hardware acceleration QEMU uses | Not shipped: it is the Linux kernel of the machine you run on, reached through `/dev/kvm` | GPL-2.0 (the Linux kernel) |
| `genisoimage` (cdrkit), which writes each machine's first-boot settings disk | The **VM host** image, by apt | GPL-2.0 |
| [Ubuntu Server cloud image](https://cloud-images.ubuntu.com/) 24.04, each machine's base disk | The **VM host** image, fetched at build and checked against Canonical's signed checksum list | Each package in it under its own licence; "Ubuntu" is Canonical's trademark, and the image is used unmodified as Canonical publishes it |

---

## macOS MLX bridge — Swift packages

`swift/pantheon-mlx-image-bridge` builds two small executables
(`pantheon-mlx-inpaint`, `pantheon-mlx-colorize`) against two SwiftPM
dependencies declared at `swift/pantheon-mlx-image-bridge/Package.swift:12-13`.
They are resolved at build time, not vendored into this repository.

| Package | Products used | Licence |
|---|---|---|
| [mlx-lama-swift](https://github.com/xocialize/mlx-lama-swift) | `LaMa`, `MIGAN` — inpainting | MIT — Copyright (c) 2026 Xocialize |
| [mlx-ddcolor-swift](https://github.com/xocialize/mlx-ddcolor-swift) | `DDColor` — colorization | MIT — Copyright (c) 2026 Xocialize |

*Both licences fetched from each repository's `LICENSE` file on 2026-08-27.*

---

## PyMuPDF — scope and licence

**PyMuPDF is AGPL-3.0** (dual-licensed: AGPL-3.0, or a commercial licence sold
by Artifex that lifts the network clause) and is deliberately optional. It is
absent from the default install and the default Docker image — it lives in
`requirements-optional.txt:35`, and the image only installs that file when built
with `--build-arg INSTALL_OPTIONAL=true`. Every import is lazy and guarded
(`src/pdf_forms.py:17`, `src/pdf_runtime.py:12`), and each guard raises a clear
setup hint naming the licence rather than failing obscurely.

**Its scope is wider than form-filling, and the earlier "form-filling only"
description was wrong.** Scope of the measurement, stated: every `import fitz`
and every `src.pdf_forms` import in non-test Python, resolved through its call
graph to the enclosing route handler. Tree-wide, 2026-08-27 — **ten handlers
reach PyMuPDF**:

| Route | Reaches PyMuPDF via | Feature |
|---|---|---|
| `GET /api/document/{doc_id}/render-pages` | `_load_pdf_viewer_fitz()` | **PDF viewer — page render** |
| `GET /api/document/{doc_id}/page/{page_no}.png` | `_load_pdf_viewer_fitz()` | **PDF viewer — page render** |
| `POST /api/document/{doc_id}/ai-fill-annotations` | `import fitz` | **Annotation fill** |
| `POST /api/documents/import-pdf` | `has_form_fields`, `extract_fields` | Form detection / field extraction |
| `GET /api/document/{doc_id}/render-pdf` | `fill_fields`, `stamp_annotations` | Form filling |
| `GET /api/document/{doc_id}/export-pdf` | `fill_fields`, `stamp_signatures`, `stamp_annotations` | Form filling |
| `POST /api/document/{doc_id}/prepare-signed-reply` | `fill_fields`, `stamp_signatures`, `stamp_annotations` | Form filling |
| `POST …/attachment-as-doc/{uid}/{index}` (email) | `has_form_fields`, `extract_fields` | Form detection on a mail attachment |
| `POST /api/chat` | `build_user_content` → `has_form_fields`, `extract_fields` | Fillable-PDF detection on any chat attachment |
| `POST /api/chat_stream` | `build_user_content` → `has_form_fields`, `extract_fields` | Fillable-PDF detection on any chat attachment |

Three of these were missed by the description this section replaced: the
side-panel PDF viewer's page rendering and the annotation-fill endpoint are not
form-filling, and installing PyMuPDF is what turns them on.

**The last two were missed by the correction as well, and they are the two
busiest endpoints in the application.** The path is indirect, which is why a
two-file grep does not find it: `routes/chat_routes.py:738` and `:928` →
`routes/chat_helpers.py:336` `preprocess_message` → `src/chat_handler.py:284`
→ `src/document_processor.py:420` `build_user_content` → `:504`
`from src.pdf_forms import has_form_fields, extract_fields`. Attach a PDF to an
ordinary chat message and PyMuPDF is reached, if it is installed. That does not
change the licence position — the import is still lazy and still guarded — but
anyone reasoning about which features an AGPL dependency touches needs it on the
list.

**PDF *text* extraction does not use PyMuPDF and never requires it.** It goes
through **pypdf** (BSD-3-Clause) — `src/document_processor.py:140` and
`src/personal_docs.py:19`. Any documentation or docstring in this tree still
crediting PyMuPDF for text extraction is stale and is being corrected.

If you do install PyMuPDF, its AGPL network clause attaches to that feature for
your deployment. Since Pantheon as a whole is already AGPL-3.0-or-later, this
adds an upstream copyright holder rather than a new obligation class.

---

## Companion services — interoperated with, not bundled

Pantheon talks to these over the network or shells out to them. They are **not**
distributed with this project; their licences do not bind this codebase, but
they deserve credit:

- [Ollama](https://github.com/ollama/ollama) — local model serving (MIT)
- [Radicale](https://github.com/Kozea/Radicale) — CardDAV/CalDAV server (GPL-3.0)
- [Dovecot](https://www.dovecot.org/) — IMAP server
- [isync / mbsync](https://isync.sourceforge.io/) — IMAP mailbox sync (GPL-2.0)
- [tmux](https://github.com/tmux/tmux) — terminal multiplexer; the Forge shells
  out to it on Linux/macOS for background model downloads and serves (ISC)
- [OpenSSH](https://www.openssh.com/) (`ssh`, `ssh-keygen`, `ssh-copy-id`) — the
  Forge shells out to it to manage remote model servers and provision keys
  (BSD-style permissive)
- Model/API providers: Anthropic, OpenAI, Google (Gemini), DuckDuckGo

---

## Dependency-hygiene notes

These are the compatibility notes inherited from Odysseus's acknowledgements,
kept because the underlying facts are still true and still useful. They are
statements about **dependencies**, not about Pantheon's own licence — for that,
see [Licence scope](#licence-scope--what-applies-to-what).

- **PDF text extraction** uses **`pypdf`** (BSD-3-Clause) and **encoding
  detection** uses **`charset-normalizer`** (MIT). chardet (LGPL-2.1) has been
  removed entirely.
- **PyMuPDF (AGPL-3.0)** is not a core dependency. It is **optional**,
  lazy-imported and listed in `requirements-optional.txt`; the core install runs
  without it. Artifex also sells a commercial PyMuPDF licence that lifts the
  network clause. Its real feature surface is documented above.
- **`caldav`** (Python lib) is **dual-licensed GPL-3.0-or-later OR Apache-2.0**.
  Pantheon uses it under **Apache-2.0**.
- **`markitdown`** (Microsoft) is **MIT** and used only as an *optional*
  dependency for Office/EPUB text extraction (`src/markitdown_runtime.py`),
  lazy-imported with graceful fallback — the core runs without it. The cloud
  `az-doc-intel` extra is deliberately **not** installed, keeping extraction
  fully local.

---

## Thanks to

Inherited from Odysseus's own acknowledgements, and kept in full, because the
credit is theirs to have given and ours to preserve. In upstream's words: most
of Odysseus's code was written *with* AI models, not just by a human, and the
project would not exist without them.

- **gpt-oss-120b** — the legend that kicked this project off.
- **Qwen3-235B**
- **DeepSeek V3.1 · DeepSeek V4 Pro · DeepSeek V4 Flash**
- **Claude** (Anthropic)
- **Codex** (OpenAI)
- Friends, for helping debug.

---

## Licence

Pantheon is licensed under the **GNU Affero General Public License v3.0 or later**.
See [`LICENSE`](LICENSE) and [`NOTICE`](NOTICE).
