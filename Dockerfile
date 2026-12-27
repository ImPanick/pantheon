# ---- the base: one Python patch release, for every stage ----
# `B1667`. Every stage read `python:3.14-slim`, a minor line rather than a
# release, so a rebuild could swap the interpreter under the product with
# nothing in the tree saying so — `B445`'s class, which the compose files had
# already closed. Pinned to the patch release that tag resolved to when this
# was read from Docker Hub's tag list on 2026-10-29: `3.14-slim` and
# `3.14.10-slim` named the same amd64 (sha256:ec6a14df…697f2d) and arm64
# (sha256:29434a59…18ca1f) images, so this pins what a build was already
# getting. Dependabot's docker ecosystem proposes the next patch as a pull
# request; move every `FROM` together (`B1591`'s stage and the desktop client's
# share the base on purpose). tests/test_searxng_image_pinned.py holds every
# Dockerfile to it.
#
# `B3204`, 2026-12-22 (the monthly dependency audit): moved to 3.14.11, the
# newest 3.14 on Docker Hub that day (index sha256:f184ac05…19f76).
#
# `D-2026-11-24-03`. 3.14 stays the line, and 3.15 (#92, #281) is not
# taken: onnxruntime, which the embeddings and both CPU voices run on, has no
# wheel for 3.15 and no source to build one from (1.32.0, 2026-11-13). Move
# every `FROM` to 3.15 with the onnxruntime release that publishes cp315.

# ---- builder: patch + build wheels for Real-ESRGAN's broken-on-3.14 deps ----
# basicsr/gfpgan/facexlib read their version via exec()+locals()['__version__'],
# which raises KeyError on Python 3.13+ (PEP 667). Build patched wheels here so
# the final image / the Forge never has to compile the broken sdists. See
# docker/build-realesrgan-wheels.sh for the full rationale.
FROM python:3.14.11-slim AS realesrgan-wheels
RUN apt-get update && apt-get install -y --no-install-recommends curl \
    && rm -rf /var/lib/apt/lists/*
COPY docker/build-realesrgan-wheels.sh /usr/local/bin/build-realesrgan-wheels.sh
RUN bash /usr/local/bin/build-realesrgan-wheels.sh /wheels

# ---- js-without-comments: Pantheon's own JavaScript, served without comments ----
# `B1591` (`D-2026-10-29-02` §6). The repository's modules keep every comment
# (`Law 1`); the image serves them without, which took the 244 modules from
# 2,648 KB to 1,674 KB gzipped when it was measured. scripts/strip-js-comments.mjs
# finds the comments with acorn's parser (a regular expression is never read as
# a comment, nor a division as a regular expression), keeps every token on its
# line and column so a stack trace still points into the repository's file,
# keeps the licence notices, never touches static/lib/ (vendored), and proves
# each file is the same token stream before it writes it — a file it cannot
# prove stops the build. acorn is the `dependencies` entry it needs, at an
# exact version whose sha512 `npm ci` checks (`@playwright/mcp`, the other one,
# is installed again in the app's stage, `B2632`). The
# stage runs on the base the other two use, with Debian's node (the one the
# app's stage installs below), so no new image enters the build.
FROM python:3.14.11-slim AS js-without-comments
RUN apt-get update && apt-get install -y --no-install-recommends nodejs npm \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /build
COPY package.json package-lock.json ./
RUN npm ci --omit=dev --ignore-scripts --no-audit --no-fund
COPY scripts/strip-js-comments.mjs scripts/
COPY static/ static/
RUN node scripts/strip-js-comments.mjs /build /out

# ---- desktop-client: the live desktop's web client, unpacked, never run ----
# `D-2026-10-31-01`. The Workstation window draws a person's desktop with
# KasmVNC's web client, and Pantheon serves that client itself
# (`src/desktop_client.py`): the workstation is where agents run as root, so
# script a browser runs under Pantheon's origin never comes from there. This
# stage takes it from the same KasmVNC package the workstation installs —
# `workstation/provision.sh client`, which downloads the pinned release, refuses
# it unless its sha256 matches the one committed there, and unpacks it with
# `dpkg-deb -x` (files only: nothing in the package runs). Only the unpacked
# web client and its licence texts reach the image: the client's own copyright
# file from the package, and the licences its files name
# (`docker/kasmvnc-client/`, read from the client's source at the commit that
# release was cut from). The optional BuildKit secret `build-ca` is the
# workstation image's (`workstation/Dockerfile`), for a builder whose proxy
# re-signs TLS.
# `D-2026-11-01-01`: the stage also fetches that release's X server for Debian
# 13, this base's own, into /server (`provision.sh server`: pinned, checked,
# refused on a mismatch), for the final stage to install — the screen Pantheon's
# own browser runs on for a person without a workstation, which the same
# client draws.
FROM python:3.14.11-slim AS desktop-client
RUN apt-get update && apt-get install -y --no-install-recommends ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
COPY workstation/provision.sh /build/provision.sh
COPY docker/kasmvnc-client/ /out/LICENSES/
RUN --mount=type=secret,id=build-ca,required=false,mode=0444 \
    sh /build/provision.sh client /out \
    && sh /build/provision.sh server /server \
    && rm -f /out/LICENSES/README.md

FROM python:3.14.11-slim

# P0-18. A published image is a distribution, and this one declared no licence
# anywhere in its metadata — the same failure class as P0-30, where the desktop
# builds shipped a dozen libraries with their attribution stripped because the
# payload was listed by hand. `docker inspect` now answers the question.
# `org.opencontainers.image.source` is deliberately absent: it has to point at
# a repository a reader can actually open, and that waits on P0-17.
LABEL org.opencontainers.image.licenses="AGPL-3.0-or-later"

# System deps. tmux is required by the Forge for background downloads/serves.
# openssh-client is required for Forge remote server tests, setup, probes,
# downloads, and serves from Docker installs.
# git/cmake are required when the Forge builds llama.cpp on first llama.cpp
# launch inside Docker.
# nodejs/npm provide npx for the built-in Browser MCP server.
# chromium provides the actual browser binary used by that MCP server.
# firefox-esr is the agent browser for a person without a workstation — their
# own headless Firefox, which they watch and take over in the app and the
# agent drives (`src/local_browser.py`, over WebDriver BiDi like the
# workstation's); fonts-dejavu-core gives its pages letters to draw, and
# fontconfig's fc-cache registers the CJK face linked after `COPY . .` (`B1982`).
# `D-2026-11-01-01`: KasmVNC's X server (the package the `desktop-client` stage
# fetched and checked) gives that browser a screen of its own, which the person
# watches live and takes over, and xdotool fits Firefox's window to it; the
# browser runs headless where neither is.
# gosu lets the entrypoint drop privileges cleanly so signals still reach
# uvicorn directly (no extra shell layer like `su`/`sudo` would add).
COPY --from=desktop-client /server/kasmvncserver.deb /tmp/kasmvncserver.deb
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential \
    cmake \
    curl \
    git \
    nodejs \
    npm \
    chromium \
    firefox-esr \
    fonts-dejavu-core \
    fontconfig \
    tmux \
    openssh-client \
    gosu \
    libgl1 \
    libglib2.0-0t64 \
    libxcb1 \
    libmagic1 \
    xdotool \
    tesseract-ocr \
    /tmp/kasmvncserver.deb \
    && rm -rf /var/lib/apt/lists/* /tmp/kasmvncserver.deb \
    && install -d -m 1777 /tmp/.X11-unix

# `B2632`. The built-in Browser MCP server, installed from the lockfile at the
# version `package.json` pins (`@playwright/mcp`), so it is on disk from the
# first boot. Before this nothing installed it, `BROWSER_MCP_REQUIRE_CACHE`
# (`Law 16`) would not fetch it at boot, and every fresh container skipped the
# built-in browser. It lives outside /app, which compose may bind-mount over;
# `src/builtin_mcp.py` finds it through PANTHEON_NODE_MODULES and runs it with
# node, so a running container reaches no registry. The build reaching npm is
# the build reaching PyPI.
COPY package.json package-lock.json /opt/pantheon/node/
RUN npm ci --prefix /opt/pantheon/node --omit=dev --ignore-scripts --no-audit --no-fund \
    && test -f /opt/pantheon/node/node_modules/@playwright/mcp/cli.js \
    && chmod -R a+rX /opt/pantheon/node
ENV PANTHEON_NODE_MODULES=/opt/pantheon/node/node_modules

# `G3` (`D-2026-11-01-04`). tesseract-ocr reads the text on a workstation
# screenshot that the desktop's accessibility tree does not describe, so the
# agent's numbered marks cover it too (`src/screen_marks.py`). Its English model
# is the package's own (tesseract-ocr-eng, a dependency): nothing is fetched.
#
# libgl1/libglib2.0-0t64/libxcb1 are runtime shared libs (libGL.so.1,
# libglib-2.0/libgthread, libxcb.so.1) that opencv-python (cv2) loads. The
# slim base omits them, so the Forge's "install realesrgan" path imports cv2
# and dies with `libxcb.so.1: cannot open shared object file` despite a clean
# pip install. Using full opencv-python (not -headless) because basicsr/gfpgan/
# facexlib/realesrgan all depend on the `opencv-python` distribution by name.
#
# libmagic1 is the shared lib (libmagic.so.1) that python-magic dlopens for
# content-based MIME sniffing in src/upload_handler.py. We install both here
# (libmagic1 + the python-magic wrapper, below) rather than in requirements.txt
# because python-magic resolves libmagic at import time: where the lib is
# absent the import can block or raise, so keeping it image-only avoids
# regressing pip/venv installs on hosts without libmagic. Debian always has the
# lib here, so the import is instant and detection actually works.

# Docker CLI (client only — daemon stays on the host via the
# /var/run/docker.sock mount). The Debian `docker.io` package ships
# dockerd but not the client binary on slim, so grab the static client
# tarball from download.docker.com instead.
#
# `B3205`, 2026-12-22 (the monthly dependency audit): 29.10.2, and the tarball is
# checked against its SHA-256 before it is unpacked. Until now this was the one
# download in the image taken on the word of the connection alone. Docker
# publishes no checksum file beside the static tarballs, so the two hashes are
# the bytes download.docker.com served on 2026-12-22; move the version and both
# hashes together.
ARG DOCKER_CLI_VERSION=29.10.2
ARG DOCKER_CLI_SHA256_AMD64=6813af07af22b513006ef8c5a06ce9de8e19342274fdd300999ebd11ef5501d9
ARG DOCKER_CLI_SHA256_ARM64=99b00c61e432feedd1c723fb95c9d8b639e7d46948d527346764f467611d205f
RUN ARCH="$(dpkg --print-architecture)" \
    && case "$ARCH" in \
         amd64) DARCH=x86_64; DSHA="$DOCKER_CLI_SHA256_AMD64" ;; \
         arm64) DARCH=aarch64; DSHA="$DOCKER_CLI_SHA256_ARM64" ;; \
         *) echo "unsupported arch $ARCH"; exit 1 ;; \
       esac \
    && curl -fsSL "https://download.docker.com/linux/static/stable/${DARCH}/docker-${DOCKER_CLI_VERSION}.tgz" \
       -o /tmp/docker.tgz \
    && printf '%s  %s\n' "${DSHA}" /tmp/docker.tgz > /tmp/docker.tgz.sha256 \
    && sha256sum -c /tmp/docker.tgz.sha256 \
    && tar -xzf /tmp/docker.tgz -C /tmp \
    && install -m 0755 /tmp/docker/docker /usr/local/bin/docker \
    && rm -rf /tmp/docker /tmp/docker.tgz /tmp/docker.tgz.sha256

WORKDIR /app

# Install Python deps first (layer cache). Optional extras (PyMuPDF AGPL, etc.)
# are opt-in so the default image stays MIT-core; see requirements-optional.txt.
ARG INSTALL_OPTIONAL=false
# `B1716`, `B1717`. Speech on this server's own processor, installed by
# default: Whisper hears (faster-whisper, CTranslate2) and Piper speaks (ONNX
# Runtime), so a voice chat works on a fresh install with no GPU and no
# service linked. Both are wheels on this Python; Kokoro, the GPU voice, is
# not (see requirements-optional.txt). `--build-arg INSTALL_VOICE=false`
# leaves them out, and a voice chat then uses the browser's own speech or an
# endpoint added under Added Models. Installed in the same step as the core
# requirements, after them: it adds five packages and moves no core pin
# (measured on this image's base; `pip check` clean).
ARG INSTALL_VOICE=true
COPY requirements.txt requirements-optional.txt requirements-image.txt requirements-voice.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && if [ "$INSTALL_OPTIONAL" = "true" ]; then pip install --no-cache-dir -r requirements-optional.txt; fi \
    && if [ "$INSTALL_VOICE" = "true" ]; then pip install --no-cache-dir -r requirements-voice.txt; fi

# python-magic powers content-based MIME sniffing in src/upload_handler.py.
# Image-only (not in requirements.txt) because it needs the libmagic1 system
# lib installed above; see the apt note near the top of this stage.
#
# `B321`. The version used to be written inline here, where Dependabot and the
# dependency audit could not see it. It now lives in requirements-image.txt for
# exactly that reason — same package, same pin, visible to the tooling.
RUN pip install --no-cache-dir -r requirements-image.txt

# Pre-install the patched basicsr/gfpgan/facexlib wheels built in the
# realesrgan-wheels stage (--no-deps keeps the image lean — torch & friends are
# pulled only when realesrgan is actually installed). With these dists already
# satisfied, the Forge's plain `pip install realesrgan` resolves them from
# wheels instead of rebuilding the sdists that fail on Python 3.14.
COPY --from=realesrgan-wheels /wheels/ /tmp/pantheon-wheels/
RUN pip install --no-cache-dir --no-deps /tmp/pantheon-wheels/*.whl \
    && rm -rf /tmp/pantheon-wheels

# `B1712`. The default local embedding model, fetched while the image is built
# so that memory and document search are semantic on a fresh install. Without
# it the in-process index had no model, Pantheon will not fetch one on its own
# (`allow_model_download`, `Law 16`), and every search fell back to keywords.
# Fetching here is the build reaching Hugging Face the way `pip install` reaches
# PyPI: a running install still reaches nobody. Kept outside /app/data and
# /app/.cache/huggingface, which compose bind-mounts over, and copied into the
# data volume by `docker/entrypoint.sh` (`seed_model_cache`) when that holds
# no model yet. The seed is fastembed's own cache layout, which it opens
# offline first. `--build-arg BAKE_MODELS=false` leaves it out.
ARG BAKE_MODELS=true
ARG FASTEMBED_SEED_MODEL=sentence-transformers/all-MiniLM-L6-v2
ENV PANTHEON_SEED_MODELS=/opt/pantheon/seed-models \
    PANTHEON_FASTEMBED_SEED_MODEL=${FASTEMBED_SEED_MODEL}
RUN if [ "$BAKE_MODELS" = "true" ]; then \
        python -c "import sys; from fastembed import TextEmbedding; TextEmbedding(sys.argv[1], cache_dir=sys.argv[2])" \
            "$FASTEMBED_SEED_MODEL" "$PANTHEON_SEED_MODELS/fastembed" \
        && test -n "$(find "$PANTHEON_SEED_MODELS/fastembed" -name '*.onnx' -print -quit)" \
        && chmod -R a+rX "$PANTHEON_SEED_MODELS"; \
    fi

# `B1716`, `B1717`. The voice chat's two models, baked the same way and for
# the same reason: Whisper `base` in CTranslate2's format (OpenAI's weights,
# MIT) and the Piper voice `en_US-ljspeech-medium` (trained on LJ Speech, which
# its authors put in the public domain), with the voice's model card. Unlike
# the embedding model they are read where they are — `PANTHEON_SEED_MODELS/
# whisper/<size>` by `services/stt/stt_service.py`, `PANTHEON_SEED_MODELS/
# piper` by `services/tts/tts_service.py` — so the data volume holds only a
# model someone chose to fetch. Only with the voice packages installed.
ARG WHISPER_SEED_MODEL=base
ARG PIPER_SEED_VOICE=en_US-ljspeech-medium
COPY docker/bake_piper_voice.py /tmp/bake_piper_voice.py
RUN if [ "$BAKE_MODELS" = "true" ] && [ "$INSTALL_VOICE" = "true" ]; then \
        python -c "import sys; from faster_whisper.utils import download_model; download_model(sys.argv[1], output_dir=sys.argv[2])" \
            "$WHISPER_SEED_MODEL" "$PANTHEON_SEED_MODELS/whisper/$WHISPER_SEED_MODEL" \
        && test -f "$PANTHEON_SEED_MODELS/whisper/$WHISPER_SEED_MODEL/model.bin" \
        && python /tmp/bake_piper_voice.py "$PIPER_SEED_VOICE" "$PANTHEON_SEED_MODELS/piper" \
        && test -f "$PANTHEON_SEED_MODELS/piper/$PIPER_SEED_VOICE.onnx" \
        && test -f "$PANTHEON_SEED_MODELS/piper/$PIPER_SEED_VOICE.onnx.json" \
        && rm -rf "$PANTHEON_SEED_MODELS/whisper/$WHISPER_SEED_MODEL/.cache" \
        && chmod -R a+rX "$PANTHEON_SEED_MODELS"; \
    fi \
    && rm -f /tmp/bake_piper_voice.py

# `B1728`. Kokoro, the realistic voice on this server's own processor
# (Kokoro-82M exported to ONNX, Apache-2.0, weights and voices), baked the
# same way and read where it is (`PANTHEON_SEED_MODELS/kokoro`, by
# `services/tts/kokoro_cpu.py`), so the "Automatic" voice speaks with it on a
# fresh install with nothing fetched at run time. About 350 MB. Each file is
# checked against the size and SHA-256 that module holds, which is copied
# beside the script for it. It speaks through ONNX Runtime and the espeak-ng
# Piper carries, so only with the voice packages installed.
COPY docker/bake_kokoro.py /tmp/kokoro-bake/bake_kokoro.py
COPY services/tts/kokoro_cpu.py /tmp/kokoro-bake/kokoro_cpu.py
RUN if [ "$BAKE_MODELS" = "true" ] && [ "$INSTALL_VOICE" = "true" ]; then \
        python /tmp/kokoro-bake/bake_kokoro.py "$PANTHEON_SEED_MODELS/kokoro" \
        && test -f "$PANTHEON_SEED_MODELS/kokoro/kokoro-v1.0.onnx" \
        && test -f "$PANTHEON_SEED_MODELS/kokoro/voices-v1.0.bin" \
        && chmod -R a+rX "$PANTHEON_SEED_MODELS"; \
    fi \
    && rm -rf /tmp/kokoro-bake

# `D-2026-10-31-01`. The live desktop's web client and its licences, from the
# `desktop-client` stage above, where `src/desktop_client.py` serves them.
COPY --from=desktop-client /out/ /opt/pantheon/kasmvnc/
ENV PANTHEON_DESKTOP_CLIENT_DIR=/opt/pantheon/kasmvnc/www

# Copy app code
COPY . .

# `B1591`. Pantheon's own modules as the image serves them — the files `COPY .
# .` just wrote, without their comments (the `js-without-comments` stage above)
# — and `js-without-comments.json`, the record of which git blob each was made
# from, which `scripts/pantheon-deploy`'s byte check reads. The record is
# outside `static/`, so it is never served.
COPY --from=js-without-comments /out/ ./

# `B1982`. Chinese, Japanese and Korean text drew as boxes in both built-in
# browsers (Firefox above, the Browser MCP's Chromium): no face in the image
# had those glyphs. The Noto Sans CJK SC face the fallback PDF already ships
# (`B1674`) is linked where fontconfig looks, and each browser falls back to it
# glyph by glyph, so Latin text keeps DejaVu. A link, not a copy: the image
# gains no font bytes, and `static/lib/` is read, never changed. Only this face
# is linked; Inter and the symbols subset stay the PDF's.
RUN install -d /usr/local/share/fonts/pantheon \
    && ln -s /app/static/lib/pdf-fonts/NotoSansCJKsc-Regular.subset.ttf /usr/local/share/fonts/pantheon/ \
    && fc-cache -f /usr/local/share/fonts

# `B453`. The commit this image was built from, read by `GET /api/version`
# (`src/constants.build_commit`). `.git` is not copied in, so the build has to
# say it: `docker-publish.yml` passes `github.sha`, `scripts/pantheon-deploy`
# passes the checkout's HEAD, and a plain `docker compose build` passes
# whatever `PANTHEON_BUILD_COMMIT` holds in its environment — nothing, by
# default, and the app then answers `commit: null` rather than guessing.
# Declared after `COPY . .` so a new commit does not bust the dependency layers.
ARG PANTHEON_BUILD_COMMIT=""
ENV PANTHEON_BUILD_COMMIT=${PANTHEON_BUILD_COMMIT}

# Create data directory (mount a volume here for persistence)
RUN mkdir -p data logs services/cache/search

# Entrypoint that drops to PUID/PGID (default 1000:1000) and repairs
# ownership on the bind-mounted /app/data and /app/logs. Without this,
# the container runs as root and writes root-owned files into host
# bind mounts — any later non-root run (or a host user trying to
# update them) silently fails on EPERM, breaking skill extraction,
# prefs persistence, mail attachments, etc.
COPY docker/entrypoint.sh /usr/local/bin/entrypoint.sh
RUN chmod +x /usr/local/bin/entrypoint.sh

EXPOSE 7000

ENTRYPOINT ["/usr/local/bin/entrypoint.sh"]
# uvicorn reads FORWARDED_ALLOW_IPS itself: the addresses whose X-Forwarded-For
# and X-Forwarded-Proto it believes (default 127.0.0.1). Compose, the Swarm stack
# and the Helm chart set it so the router in front of more than one copy is
# believed (`B2464`, docs/deployment.md).
# A stopping server waits this long for the connections it holds (a page keeps
# one open for as long as it is up), then closes them and shuts down: the same
# bound `python app.py` runs with (`GRACEFUL_SHUTDOWN_SECONDS`, `B1595`).
CMD ["uvicorn", "app:app", "--host", "0.0.0.0", "--port", "7000", "--timeout-graceful-shutdown", "10"]
