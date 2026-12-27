# SPDX-License-Identifier: AGPL-3.0-or-later
# src/constants.py
"""Application-wide constants and configuration values."""
import os

from src.env_flags import env_flag
from src.runtime_paths import get_app_root, get_default_data_dir

# `B450`. The one version string this project has. `/api/version`,
# `/api/readiness`, the `pantheon_build_info` metric, the diagnostic bundle,
# OTLP's `service.version` and `docker-publish.yml`'s image tag all read this
# and nothing else — do not add a second one anywhere (`Law 14`);
# `tests/test_one_version_string.py` fails if you do.
#
# It read `"1.0.3"` until 2026-09-17, which was **Odysseus's** version, not
# Pantheon's: last moved by an upstream maintainer in `3f2ad23`
# ("chore(release): align dev version with 1.0.3", cherry-picked from upstream
# `e71f8ce`), carried across the fork, and never touched since. Two different
# programs reported the same number, and a Pantheon 619 rows of divergence past
# the fork point answered `/api/version` with the number of an Odysseus release
# it has nothing to do with.
#
# `0.x` is a claim and not modesty: `SECURITY.md` supports `main` and nothing
# else, and the rows that stand between this public repository and a stranger
# relying on it are `.pantheon/SHIP-LINE.md`'s (the sentence said "the public
# flip is gated" until 2026-10-02 — the repository is public, `D-2026-10-02-03`;
# `B1146`). `1.0.0` is the first release that is public, tagged and supported.
# The scheme, and how this string, the git tag and `CHANGELOG.md`'s newest
# heading are kept equal, are in `CHANGELOG.md` § Versions.
#
# `0.2.0` since 2026-10-02 (`D-2026-10-02-04` §1): `0.1.0` was never tagged and
# `P20`–`P22` landed after its heading, so this release is the next minor. The
# tag waits for the owner's word. `scripts/_lib/cli.py` carries the same string.
#
# `0.3.0` since 2026-12-25 (`D-2026-12-25-05`): the release being prepared, not
# one that is out. It said `0.2.0` for 2,448 commits after `v0.2.0`, so compose
# ran that release's image on this tree's data. `.pantheon/check-release.py`
# refuses that now, and `.pantheon/cut-release.py next` moves every copy.
APP_VERSION = "0.3.0"


#: `B453`. Which commit this instance was built from — a label beside
#: `APP_VERSION`, never a second version: the version answers *which release
#: line*, this answers *which commit*, and everybody tracking `main` sits on a
#: commit between tags. `.git` is not in the image, so a build stamps it
#: (`Dockerfile`'s `ARG`, set by `docker-publish.yml`, `scripts/pantheon-deploy`
#: and the compose files) and the process reads it here. `Law 16`: a label, it
#: reaches nothing.
BUILD_COMMIT_ENV = "PANTHEON_BUILD_COMMIT"


def build_commit():
    """The commit this build was stamped with, or None when it was not.

    Only a hex object name (7–40 characters) is an answer. Anything else —
    unset, empty, a branch name, a typo — is `None`: an unstamped build says so
    rather than reporting whatever text happened to be in the environment."""
    raw = (os.environ.get("PANTHEON_BUILD_COMMIT") or "").strip().lower()
    if 7 <= len(raw) <= 40 and all(c in "0123456789abcdef" for c in raw):
        return raw
    return None

# Base paths
BASE_DIR = os.path.join(get_app_root(), "")
STATIC_DIR = os.path.join(BASE_DIR, "static")
DATA_DIR = os.getenv("PANTHEON_DATA_DIR", get_default_data_dir())

# Data file paths
# Single source of truth: every persisted file/dir lives under DATA_DIR, which
# is the ONLY place PANTHEON_DATA_DIR is read. Import these constants instead of
# re-deriving paths from __file__ or a relative "data" literal.
SESSIONS_FILE = os.path.join(DATA_DIR, "sessions.json")
MEMORY_FILE = os.path.join(DATA_DIR, "memory.json")
PERSONAL_DIR = os.path.join(DATA_DIR, "personal_docs")
RUNBOOK_DIR = os.path.join(PERSONAL_DIR, "runbook")
UPLOAD_DIR = os.path.join(DATA_DIR, "uploads")
FEATURES_FILE = os.path.join(DATA_DIR, "features.json")
SETTINGS_FILE = os.path.join(DATA_DIR, "settings.json")
AUTH_FILE = os.path.join(DATA_DIR, "auth.json")
USER_PREFS_FILE = os.path.join(DATA_DIR, "user_prefs.json")
PRESETS_FILE = os.path.join(DATA_DIR, "presets.json")
INTEGRATIONS_FILE = os.path.join(DATA_DIR, "integrations.json")
CONTACTS_FILE = os.path.join(DATA_DIR, "contacts.json")
APP_KEY_FILE = os.path.join(DATA_DIR, ".app_key")
EMBEDDING_ENDPOINT_FILE = os.path.join(DATA_DIR, "embedding_endpoint.json")
COOKBOOK_STATE_FILE = os.path.join(DATA_DIR, "cookbook_state.json")
BG_JOBS_FILE = os.path.join(DATA_DIR, "bg_jobs.json")
# Outbound cooldowns that must survive a restart (`P15-09`). Wall-clock
# deadlines, not monotonic readings — see the note in src/rate_limiter.py.
OUTBOUND_STATE_FILE = os.path.join(DATA_DIR, "outbound_state.json")
# The mail server certificates each member's accounts trust, by SHA-256 (`B2096`,
# `src/mail_tls.py`): the only record of what a private mail server looked like.
MAIL_TLS_PINS_FILE = os.path.join(DATA_DIR, "mail_tls_pins.json")
VAULT_FILE = os.path.join(DATA_DIR, "vault.json")
TIDY_CALENDAR_STATE_FILE = os.path.join(DATA_DIR, "tidy_calendar_state.json")
SKILLS_FILE = os.path.join(DATA_DIR, "skills.json")
APP_DB = os.path.join(DATA_DIR, "app.db")
SCHEDULED_EMAILS_DB = os.path.join(DATA_DIR, "scheduled_emails.db")
EMAIL_CACHE_DB = os.path.join(DATA_DIR, "email_cache.db")

# Data subdirectories
PERSONAL_UPLOADS_DIR = os.path.join(DATA_DIR, "personal_uploads")
EMOJI_CACHE_DIR = os.path.join(DATA_DIR, "emoji_cache")
RAG_DIR = os.path.join(DATA_DIR, "rag")
CHROMA_DIR = os.path.join(DATA_DIR, "chroma")
BG_JOBS_DIR = os.path.join(DATA_DIR, "bg_jobs")
DEEP_RESEARCH_DIR = os.path.join(DATA_DIR, "deep_research")
MCP_OAUTH_DIR = os.path.join(DATA_DIR, "mcp_oauth")
GENERATED_IMAGES_DIR = os.path.join(DATA_DIR, "generated_images")
TTS_CACHE_DIR = os.path.join(DATA_DIR, "tts_cache")
EMAIL_URGENCY_CACHE_DIR = os.path.join(DATA_DIR, "email_urgency_cache")
SKILLS_DIR = os.path.join(DATA_DIR, "skills")
GALLERY_DIR = os.path.join(DATA_DIR, "gallery")
GALLERY_UPLOADS_DIR = os.path.join(DATA_DIR, "gallery_uploads")
MEMORY_VECTORS_DIR = os.path.join(DATA_DIR, "memory_vectors")

# Paths with an intentional dedicated env override, defaulting under DATA_DIR.
MAIL_ATTACHMENTS_DIR = os.getenv("PANTHEON_MAIL_ATTACHMENTS_DIR", os.path.join(DATA_DIR, "mail-attachments"))
# `or` (not os.getenv's default arg) so a PRESENT-but-EMPTY value falls back to
# the default. docker-compose.yml injects `FASTEMBED_CACHE_PATH=${FASTEMBED_CACHE_PATH:-}`,
# which sets the var to "" when the host hasn't defined it. os.getenv(name, default)
# only returns the default when the var is ABSENT, so the empty string would win →
# os.makedirs("") raises [Errno 2] No such file or directory: '' → FastEmbed fails to
# init and all vector features (RAG, semantic memory, tool index) silently degrade.
FASTEMBED_CACHE_DIR = os.getenv("FASTEMBED_CACHE_PATH") or os.path.join(DATA_DIR, "fastembed_cache")

# Agent tool output limits (single source of truth — imported by tool_execution.py,
# tool_implementations.py, agent_tools.py, and any other module that needs them)
MAX_OUTPUT_CHARS = 10_000       # cap for bash/python/web_search output
MAX_READ_CHARS = 20_000         # cap for read_file / document preview

# `B1403`. `web_fetch` had its own 10,000 and it was the wrong number, because
# a fetched page is not tool *output* — it is the document the person pointed
# at, and the only reason the turn is happening.
#
# Measured from the owner's LM Studio request logs (2026-10-16): they pasted an
# official news URL and asked for the raid's mobs and rewards. Pantheon fetched
# it correctly and injected **10,116 characters** — 10,000 of page plus the
# header — and the cut landed before the article's own `Loot` section. So what
# reached the model was a table of contents that *promised* loot, 10 KB of
# release-date preamble, and `[...truncated]` as the last four words. It then
# invented a reward currency and presented it as sourced.
#
# A local 32k-window model cannot be handed an arbitrarily large page, so this
# is a budget rather than a removal: 30,000 characters is roughly 7,500 tokens,
# three times the old room, and enough for the long-form articles this tool is
# pointed at. A page past it is still cut — and `B1403`'s other half is that
# the notice now *leads* the output and says what to do, because a marker at
# the end of 10 KB is a marker nobody reads.
#
# `read_file`'s 20,000 is deliberately lower and stays: a file is on disk and
# can be re-read in ranges, whereas a fetch costs a network round trip and the
# model cannot ask for "the rest of page 2".
MAX_FETCH_OUTPUT_CHARS = 30_000
MAX_DIFF_LINES = 400            # cap for edit_file unified-diff display

# web_fetch response-size policy (#3812). MAX_OUTPUT_CHARS above only trims
# what the agent SEES; these caps bound what the server downloads, parses,
# and writes to the content cache. The soft cap is the default download
# budget; the agent can raise it per call (full/max_bytes) but never past
# the hard cap, so a model can't decide to pull a multi-GB file.
WEB_FETCH_SOFT_MAX_BYTES = 2_000_000    # default download budget (2 MB)
WEB_FETCH_HARD_MAX_BYTES = 20_000_000   # absolute ceiling, even with override (20 MB)

# API Configuration
MAX_CONTEXT_MESSAGES = 90
REQUEST_TIMEOUT = 20
OPENAI_COMPAT_PATH = "/v1/chat/completions"

# `P15-07`, `D-2026-10-26-01` §7. The one name Pantheon gives an API it calls
# for a model — its own, and its version — where a service asks for one.
PANTHEON_USER_AGENT = f"Pantheon/{APP_VERSION}"

# Outbound UA for web_fetch / web_search scraping; common desktop UA so pages serve normal HTML.
WEB_FETCH_USER_AGENT = os.environ.get(
    "WEB_FETCH_USER_AGENT",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/148.0.0.0 Safari/537.36",
)

# Environment variables with defaults
DEFAULT_HOST = os.getenv("LLM_HOST", "localhost")
LLM_HOSTS = [h.strip() for h in os.getenv("LLM_HOSTS", "").split(",") if h.strip()]
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")
SEARXNG_INSTANCE = os.getenv("SEARXNG_INSTANCE", "http://localhost:8080")


# Cleanup configuration
# `B91`. This was the one site of 38 that never called `.strip()`, so
# `CLEANUP_ENABLED=" true"` — a trailing space in a `.env` file — silently
# disabled cleanup. Measured 2026-09-15.
from src.env_flags import env_flag
CLEANUP_ENABLED = env_flag("CLEANUP_ENABLED", True)
CLEANUP_INTERVAL_HOURS = int(os.getenv("CLEANUP_INTERVAL_HOURS", "24"))

# Auth policy
PASSWORD_MIN_LENGTH = 8
# `B1812`. bcrypt reads at most 72 bytes of a password, and bcrypt 5 refuses
# a longer one with a ValueError. Counted in UTF-8 bytes, not characters.
PASSWORD_MAX_BYTES = 72
# `B1901`. The longest name a NEW account may be given, in characters
# (`core.auth.username_error`); an account that already has a longer one keeps it.
USERNAME_MAX_LENGTH = 64

# Default parameters
DEFAULT_TEMPERATURE = 1.0
DEFAULT_MAX_TOKENS = 0


def internal_api_base() -> str:
    """Base URL for in-process loopback calls to Pantheon's own API.

    Agent tools and background jobs reach admin-gated routes by calling the
    running server over HTTP. Resolution order:
      1. PANTHEON_INTERNAL_BASE  - explicit override (e.g. behind a TLS proxy).
      2. APP_PORT                - http://127.0.0.1:$APP_PORT (docker-compose).
      3. Fallback http://127.0.0.1:7000 - legacy default.

    127.0.0.1 (not "localhost") avoids IPv6/DNS ambiguity for a strictly-local
    call. Without this, loopback tools fail with "All connection attempts
    failed" whenever the server is not on port 7000.
    """
    override = os.environ.get("PANTHEON_INTERNAL_BASE")
    if override:
        return override.rstrip("/")
    return f"http://127.0.0.1:{os.environ.get('APP_PORT', '7000')}"
