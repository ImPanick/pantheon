# SPDX-License-Identifier: AGPL-3.0-or-later
# src/settings.py
"""Centralized settings and features management.

Single source of truth for reading/writing data/settings.json and data/features.json.
All modules should import from here instead of accessing files directly.
"""

import copy
import functools
import json
import time
import logging
from typing import Any, Callable, Optional

from src.constants import SETTINGS_FILE, FEATURES_FILE
# `P22-11` / `P22-12`. The For-each cap's and the longest Wait's built-in
# defaults are the walker's, stated once in `src/workflow_runs.py` beside their
# ranges and imported here (`Law 7`; the merge held three copies). That module
# imports nothing of the product at load, so this adds no cycle.
from src.workflow_runs import FOREACH_MAX_ITEMS_DEFAULT, WAIT_MAX_HOURS_DEFAULT
# `B1857`. The most steps one workflow may hold, the same way.
from src.workflow_runs import MAX_STEPS_DEFAULT as WORKFLOW_MAX_STEPS_DEFAULT
# `B1883`. What an AI step's model is shown of the values it reads, the same way.
from src.workflow_runs import PROMPT_VALUES_MAX_CHARS_DEFAULT
# `B1861`. The trigger envelope's cap, stated once in `src/event_bus.py` beside
# its range. That module imports nothing of the product at load but
# `src.constants`, so this adds no cycle either.
from src.event_bus import TRIGGER_PAYLOAD_MAX_CHARS_DEFAULT

logger = logging.getLogger(__name__)

# Keys retained in the raw settings store for compatibility and rollback, but
# deliberately unavailable through generic settings APIs or agent tools.  They
# must stay in ``DEFAULT_SETTINGS`` so old files continue to load without data
# loss; callers that present or mutate settings should use this set as a
# tombstone boundary.
RETIRED_SETTING_KEYS = frozenset({"default_model_fallbacks"})

# Keys that are written from a browser and never read back into one — not even
# an admin's. `P20-02`: `workstation_token` drives the workstation, and the
# panel needs to know only whether one is present and where it came from
# (`src/workstation_access.settings_view`). `scrub_settings` masks secrets for
# a non-admin; this goes further and leaves the key out of every settings
# answer, so no page can round-trip a masked value back over the real one.
# Write-only, not unwritable: `POST /api/auth/settings` still accepts it.
#
# `B958` (owner's call, `D-2026-10-01-01`). **The backup is a browser download
# too**, so `GET /api/export` leaves these out and `POST /api/import` never
# writes them — a file from before this change carries `"workstation_token":
# ""`, and restoring it would have blanked a token set by hand. That makes the
# rule for joining this set *"re-pairs on its own"*: a key here does not survive
# a restore, so only one that comes back without the backup may be here. The
# workstation's does — the daemon writes it into the pairing volume, and
# `workstation_client.resolve_token` reads it from there when no setting is
# saved. `netagent_token` does not (the installer keeps only its hash), and the
# provider API keys do not, so they stay in the backup and the export says so.
# The value is what an import's answer calls the key it left alone.
WITHHELD_SETTING_LABELS = {"workstation_token": "the workstation's pairing key"}
WITHHELD_SETTING_KEYS = frozenset(WITHHELD_SETTING_LABELS)

# What the store keeps per mail account: each person's own writing style and
# away message. Their owner reads and writes them through the mail routes, which
# ask whose account it is; the settings answer is the whole instance's, so they
# are left out of it. They stay in the backup, which restores them.
PER_ACCOUNT_SETTING_KEYS = frozenset({
    "email_writing_styles_by_account",
    "email_auto_reply_by_account",
})

# Tiny TTL cache for settings/features. get_setting() is called on hot paths
# (every chat, every preprocess); without this it re-parses the JSON each call.
# Picks up edits within _CACHE_TTL seconds, which is fine for human-edited config.
#
# `B957`. **The cache is never handed out.** `load_settings` and `load_features`
# return a copy the caller owns, and `get_setting` copies the one value it
# returns when that value is a dict or a list. Until 2026-10-01 both loaders
# returned the cached dict itself, and nearly every writer here is
# `s = load_settings(); s[k] = v; save_settings(s)` — eight functions in six
# modules, measured by AST and then driven — so a writer that assigned and then
# raised, refused or failed to save had already changed the answer every other
# reader got for up to `_CACHE_TTL`, and the next unrelated save in that window
# wrote it to disk. (The row counted seventeen: its AST walk also counted the
# six `setup_*_routes` functions enclosing the route writers, and three more
# writers read the file through their own `_load_settings` and never saw this
# cache — `B988` sent those through this module too.) `P20-02` found it on `POST /api/auth/settings`, where a refusal is
# the designed path, and fixed that one caller; this fixes the source.
_CACHE_TTL = 2.0
_settings_cache: tuple[float, dict] | None = None
_features_cache: tuple[float, dict] | None = None

# Values a copy may share: nothing reachable through them can be assigned into.
_SHAREABLE = (str, int, float, bool, type(None))


def _owned_copy(value: Any) -> Any:
    """A copy of a settings value that shares nothing mutable with `value`.

    Settings are JSON on disk and JSON-shaped in `DEFAULT_SETTINGS`, so dicts
    and lists are walked by hand and anything else falls back to
    `copy.deepcopy`. Measured on `DEFAULT_SETTINGS` (131 keys, 12 of them a dict
    or a list), 2026-10-01: **~23µs** per whole-dict copy this way against ~90µs
    for `copy.deepcopy` and ~0.5µs for `dict()`. A shallow `dict()` was the
    row's first suggestion and is not enough: `set_builtin_override` assigns
    into the nested `builtin_tool_overrides` map before it saves, and the
    unreadable-file path's `dict(DEFAULT_SETTINGS)` shared every nested default
    with the module constant itself.
    """
    if isinstance(value, _SHAREABLE):
        return value
    if type(value) is dict:
        return {k: _owned_copy(v) for k, v in value.items()}
    if type(value) is list:
        return [_owned_copy(v) for v in value]
    return copy.deepcopy(value)

# Distinguishes "caller passed no default" from "caller passed None", which is
# a real default for several keys. See `setting_is_explicit`.
_UNSET = object()

# Moves on every save, so a read that began before one doesn't put
# what it read back in the cache after it: the setting just changed then
# answered its old value for `_CACHE_TTL`.
_saves = 0

def _invalidate_caches():
    global _settings_cache, _features_cache, _saves
    _saves += 1
    _settings_cache = None
    _features_cache = None

# ── Default values ──

DEFAULT_SETTINGS = {
    # Agent email safety: when True, the MCP send_email / reply_to_email
    # tools don't SMTP directly. They stage the composed message into the
    # scheduled_emails table with status='agent_draft' and return a
    # pending_id + the rendered email so the user can review and approve
    # (or cancel) before it actually goes out. Default ON because models
    # have been observed inventing signatures and sending to real
    # recipients without confirmation.
    "agent_email_confirm": True,
    # A GitHub personal access token, read-only/public scope is enough. Empty by
    # default. Unauthenticated api.github.com allows 60 requests an hour per IP;
    # with a token it is 5,000. The skill importer walks a repository tree, so
    # without this an operator gets a handful of imports an hour and then a 403.
    # NOTE: the env fallback in `skill_importer._github_credentials` is reachable
    # only because this default is falsy — see the note there before copying the
    # pattern to a setting whose default is not.
    "github_token": "",
    # May Pantheon fetch a model from a third party on its own? Ships False
    # (`Law 16`). Until 2026-09-01 the local embedding model was downloaded from
    # HuggingFace on the **first chat message** of a fresh install, because the
    # fastembed lane was built unconditionally even when a local embedding
    # server was already answering. This is the switch that permits it, and the
    # answer to "why is memory unavailable" on a machine with no local
    # embedding server and no network.
    #
    # `B90`. Ships `None`, not `False`, and the difference is the whole row.
    # `load_settings` merges this dict on every read, so a shipped `False` and a
    # stored `False` are the same byte to every reader — which is why
    # `bool(get_setting(k, False)) or <env truthy>` could not see an operator's
    # deliberate *no* and `PANTHEON_ALLOW_MODEL_DOWNLOAD=1` won over it.
    # Measured 2026-09-15: stored `False`, effective `True`. `None` is the third
    # value that lets the flat dict hold the difference; `bool(None)` is `False`,
    # so nothing that reads this key with `bool()` changes. See
    # `env_backed_flag`.
    "allow_model_download": None,
    # May the Forge reach Hugging Face and the Ollama library? (`B1229`, the
    # owner's ruling of 2026-10-07: *"hugging face should be toggleable inside
    # the admin settings"*.) Ships OFF. Measured on `299bd50`: opening the Forge
    # on a fresh install walked up to 40 pages of huggingface.co's collections
    # and fetched ollama.com's library list, with nothing switched on. Off, the
    # Forge lists the models it already knows and a download says where the
    # switch is; on, everything is paced by `OutboundHostLimiter` as before.
    # Read only through `src/model_hubs.py`; Settings → Forge is its control.
    #
    # A plain boolean, not `None` like the three above: there is no environment
    # variable beneath it, so a stored `False` and the shipped one mean the same
    # thing (`B90`'s third value exists for the layer this key does not have).
    # The agent may set it — `manage_settings` asks, as for every admin change,
    # and nothing it could reach here is out of reach of its own web tools.
    "forge_model_hubs": False,
    # `B2597`, phase 3 of the telemetry plan. Accept telemetry pushed at this
    # instance (`POST /api/v1/write`, `POST /v1/metrics`, each needing a
    # `metrics:write` token) into the bundled Prometheus, and let the agents
    # read it as the "Pantheon (received)" source. Off: both doors answer 404,
    # as `/metrics` does off. A plain boolean for the reason
    # `forge_model_hubs` gives; Settings → Telemetry → Receive is its control.
    "telemetry_receive": False,
    # `B2598`, phase 4. Which alerts open an Apollo goal whose temporary lead
    # looks into them: "off" (the default; alerts still fire the
    # `telemetry_alert` event), "critical", or "warning" (warning and
    # critical). Settings → Telemetry → Alerts is its control.
    "server_alert_goals": "off",
    # Where the diagnostic bundle's "report this" link points (`P16-14`).
    #
    # Ships EMPTY, deliberately, and the emptiness is load-bearing twice over.
    # `get_setting` merges DEFAULT_SETTINGS on every read, so the
    # PANTHEON_ISSUE_TRACKER_URL fallback in `routes/diagnostics_routes.py`
    # would be dead code beneath a truthy default (`H06`, `B20`, and `P16-05`
    # from the other side). And a company making this their own private stack
    # (`D-2026-09-01-01`) wants their tracker, not this repo's; shipping an
    # address decides that for them.
    #
    # Empty means "the client offers the project's own issues page as a link".
    # That link is navigation the person clicks, never a request this server
    # makes — no bundle is transmitted anywhere by anything Pantheon runs.
    "issue_tracker_url": "",
    # May a failed SearXNG search retry with this instance's DEFAULT engines?
    # (`P16-10`.) Ships off. Pinning engines is a choice about who sees the
    # query; the retry that dropped the pin handed it to Google, DuckDuckGo and
    # Brave on the third attempt, silently. Off keeps the choice; on is one
    # switch away and the switch says what it does.
    #
    # `None` rather than `False` — `B90`, and see `allow_model_download` above
    # for why the third value is needed to hold *no* apart from *unset*.
    "searxng_widen_engines": None,
    # How many days of the events table to keep (`P14-01`). 0 = keep everything.
    #
    # Finite by default, because an append-only table with no ceiling is a
    # defect on somebody's home server rather than a feature — and 90 days
    # answers every question this phase asks ("what did last month cost",
    # "did that change help") without becoming the largest thing in the
    # database. Keeping everything is a choice someone makes, not one they
    # inherit by nobody having thought about it.
    #
    # SETTINGS-ONLY — there is no PANTHEON_EVENTS_RETENTION_DAYS, and the
    # omission is deliberate. `get_setting` merges DEFAULT_SETTINGS on every
    # read, so an env fallback beneath a TRUTHY default can never run: it is
    # unreachable the moment the default is 90 rather than 0 or "". That shape
    # was found dead twice already (`H06`, `B20`) and turned on exactly this
    # distinction in `P16-05`. It was registered in the env and all three
    # compose files here before the same check caught it a fourth time, and
    # removed rather than left as decoration. Retention is not a boot-time
    # concern; Settings is the place to change it.
    "events_retention_days": 90,
    # `B685`. How many days of the auth audit trail (`P11-08`'s `kind="auth"`
    # rows: logins, role changes, refusals) to keep, when that should differ
    # from the window above. Unset (`None`) follows `events_retention_days`,
    # which is what every install did before this key; `0` keeps the audit
    # trail forever. A year of *who was made an admin* used to cost a year of
    # every model round, because one window pruned both.
    #
    # SETTINGS-ONLY for the reason above: no environment variable beneath it.
    "auth_events_retention_days": None,
    # ── `P12` · limits that were constants ──────────────────────────────────
    #
    # `P12-06`. The per-client upload burst gate: at most N uploads in the last
    # W seconds, refused with a 429. It shipped as `3` inside
    # `UploadHandler.__init__` and a `10.0` default argument on
    # `count_recent_uploads`, and the 429 called it a concurrency limit — which
    # it has never been, because nothing decrements when an upload finishes.
    #
    # Both resolve through `src/limit_policy.py`: role profile → this setting →
    # environment → built-in default, per request, so a change takes effect
    # without a restart. `POST /api/auth/settings` clamps both to the bounds in
    # `src/upload_limits.py`, so the stored number and the effective number are
    # the same number.
    #
    # Deliberately NOT in `_SELF_RESTRAINT_KEYS`: these are throttles with no
    # approval semantics, the same reasoning that keeps `agent_max_rounds` and
    # `agent_max_tool_calls` out of that set.
    "upload_burst_limit": 3,
    "upload_burst_window_seconds": 10,
    # `P12-10`. How long an approval card stays answerable before it closes as
    # **denied**. It was `DEFAULT_APPROVAL_TTL_SECONDS`, a ten-minute constant,
    # and expiry recorded one `expired` event and decided nothing.
    #
    # `FORBIDDEN.md` Part 2 keeps "the approval store's seal, TTL, single-use
    # consumption and owner binding". Making the TTL settable is not lifting
    # it, and the floor is what keeps that true: `0` here is not "no timeout",
    # it is clamped to `MIN_APPROVAL_TTL_SECONDS`. A setting that can be typed
    # into an off switch is the control with an off switch.
    #
    # This one IS in `_SELF_RESTRAINT_KEYS` (`B42`): a longer deadline is a
    # card that stays answerable instead of closing denied, and a gate whose
    # purpose is "a human must confirm" cannot be adjustable through the
    # channel the gate exists to distrust.
    "approval_timeout_seconds": 600,
    # `P14-07`. The two ceilings on document indexing, in MiB. `0` on either
    # means no ceiling, which is a choice an operator can make and not one they
    # inherit.
    #
    # Measured before this row: one 419 MB file in a documents folder took the
    # process from 185 MB to 1,384 MB of RSS while it was chunked — the decoded
    # string plus a chunk list that overlaps and is therefore bigger than the
    # file. That is the PandaOS crash `P14-07` cites, in this tree, and nothing
    # capped it. 32 MiB is about four times the largest file in any real
    # document set measured here and costs ~105 MB at the same multiplier.
    #
    # `index_budget_mb` is the other half: the keyword index holds every chunk
    # for the life of the process (105 MB of notes measured at 131,200 chunks
    # and 137 MB of RSS) and had no ceiling at all. Past it a file is still
    # listed, with the reason and this setting's name on it.
    #
    # SETTINGS-ONLY, for the reason spelled out at `events_retention_days`
    # above: an env fallback beneath a truthy default is unreachable code.
    "index_max_file_mb": 32,
    "index_budget_mb": 256,
    # `P15-08`. The floor under a schedulable task, in minutes. `0` turns it off.
    #
    # The cron field is free text and only its SYNTAX was checked, so
    # `* * * * *` was accepted: 1,440 runs a day, each able to open IMAP, walk
    # the search providers and call a model API. `P15` exists because this
    # product got its owner's IP soft-banned in an afternoon, and this is that
    # afternoon on a timer. The product's own `check_email_urgency` shipped at
    # `*/15` and had to be walked back to hourly with a migration, so the
    # failure is not hypothetical here either.
    #
    # Five minutes is a floor, not a recommendation — 288 runs a day is still
    # more than any job this product ships. An operator whose tasks only touch
    # their own machines can lower it; what they cannot do is get a
    # minute-by-minute provider poll by not thinking about it (`Law 1`).
    #
    # SETTINGS-ONLY, for the reason spelled out at `events_retention_days`.
    "min_task_interval_minutes": 5,
    # `P24-10` / `P24-15`. The Agents hall's two install-wide ceilings, admin
    # only (Settings → Agents) and refused to the agent's `manage_settings`
    # (`_SELF_RESTRAINT_KEYS`): an agent that could unpause agents, or raise how
    # many run at once, would be moving its own wall. *Pause all agents* skips
    # every hire's run with a sentence and keeps their schedules; the cap is
    # how many runs of any hire go at once — a run past it waits its turn.
    "agents_paused": False,
    "agents_max_concurrent": 2,
    # `P24-09`. The contract check's optional second half: after the code's
    # checks pass, the background-task model reads each delivery against what
    # the agent's file promises (`src/agents/runtime.judge_delivery`). Off as
    # shipped — opt-in, and only through models this install already has set
    # up. Read as `is True`; refused to the agent like the two above, since an
    # agent that could switch off the reading of its own work would be
    # grading itself.
    "agents_judge": False,
    # `B2510`. Smart model loading (`src/model_swap.py`, Settings → AI → Model
    # hand-offs). On: before a local call, Pantheon unloads the models a local
    # LM Studio or Ollama has loaded when the next one doesn't fit beside them,
    # or when the server has just refused to load it. Off: it only says so.
    # The memory is what that server may fill, in GB; unset, Pantheon measures
    # this machine when the server runs on it, and otherwise can't tell.
    "model_swap_unload": True,
    "model_swap_memory_gb": None,
    # `P22-07`. How much of what one workflow step was handed and what it made
    # is kept on its record, in characters, each. Past it the record keeps a
    # preview and says it was cut (`src/workflow_runs.py`). Resolves with the
    # step's owner, so a role may carry it (`role_limit_ranges`); the bounds
    # and the default belong to `src/workflow_runs.py` and the test that pins
    # this number to that one keeps them equal.
    #
    # SETTINGS-ONLY, for the reason spelled out at `events_retention_days`.
    "workflow_node_record_max_chars": 16000,
    # `P22-07`. How many days a workflow step's record (input, output, steps)
    # is kept. The run's own row in Activity is never touched; past the window
    # its steps say they were cleared and name this setting. Finite for the
    # reason `events_retention_days` is.
    #
    # SETTINGS-ONLY, for the reason spelled out at `events_retention_days`.
    "workflow_node_records_days": 30,
    # `P22-12`. How many items one For-each step may run (`src/workflow_runs.py`
    # owns the bounds). Over it the step is refused with this name; nothing is
    # cut silently. Resolves with the owner, so a role may carry it.
    "workflow_foreach_max_items": FOREACH_MAX_ITEMS_DEFAULT,
    # `B1861`. How much of what started a run — a webhook's request, an
    # event's payload, the step before this one — a run keeps, in characters
    # of JSON, the whole envelope (256 KB). Up to it the envelope keeps its
    # structure, so `{{ steps.start.data.json.issue.title }}` reads the title;
    # past it the envelope's text is cut first and the run's first line says
    # what was cut and names this setting. What a MODEL is shown of it is
    # capped separately, at the same numbers as before (`event_bus.
    # trigger_as_text`). Resolved without an owner: a trigger is built before
    # anyone's run starts. `src/event_bus.py` owns the default and the bounds.
    #
    # SETTINGS-ONLY, for the reason spelled out at `events_retention_days`.
    "trigger_payload_max_chars": TRIGGER_PAYLOAD_MAX_CHARS_DEFAULT,
    # `P22-11`. The longest a Wait step may wait, in hours (7 days;
    # `src/workflow_runs.py` owns the number and the bounds).
    "workflow_wait_max_hours": WAIT_MAX_HOURS_DEFAULT,
    # `B1857`. The most steps one workflow may hold (100; `src/workflow_runs.py`
    # owns the number and the bounds, 20 to 500). It was a constant, 20. Over
    # it a save is refused naming this setting and the number it is at, and a
    # run of a document over it is refused in the same words. Settings-only,
    # like the longest Wait: one number for the whole install.
    "workflow_max_steps": WORKFLOW_MAX_STEPS_DEFAULT,
    # `B1883`. How much of the values an AI step reads (its prompt's
    # references) its model is shown, in characters, together: 20,000
    # (`src/workflow_runs.py` owns the number and the bounds, 2,000 to
    # 1,000,000). Each was cut to 2,000 before, with nothing said. Past it the
    # longest values are cut first and the step's log names them and this
    # setting. Settings-only, like the longest Wait.
    "workflow_prompt_values_max_chars": PROMPT_VALUES_MAX_CHARS_DEFAULT,
    # `P22-17` (`D-2026-10-02-01` §1). How long a parked workflow step's
    # approval card waits for an answer: twelve hours, so an overnight
    # question is still answerable in the morning. Its own key, beside
    # `approval_timeout_seconds` and resolved the same four ways, held to the
    # store's bounds — so the TTL `FORBIDDEN.md` Part 2 keeps is moved for one
    # kind of card, never lifted. In `_SELF_RESTRAINT_KEYS` for the reason
    # that key is.
    "workflow_approval_timeout_seconds": 43200,
    # Serve GET /metrics for a Prometheus scrape (`P16-12`). Ships OFF.
    #
    # Off is not shyness about telemetry — `Law 16` clause 4 explicitly permits
    # it, and a scrape has no destination to permit. Off because a monitoring
    # endpoint nobody configured is attack surface nobody asked for, and because
    # the operator turning it on is the same act as pointing something at it.
    #
    # Falsy, so PANTHEON_METRICS_ENABLED is genuinely reachable beneath it.
    #
    # `None` rather than `False` — `B90`. Reachable was never the problem here;
    # *unbeatable* was. See `allow_model_download` above.
    "metrics_enabled": None,
    # Push the same readings to the operator's OWN collector (`P16-19`).
    #
    # SHIPS EMPTY, AND EMPTY IS ENFORCED, NOT MERELY INTENDED:
    # `.pantheon/check-destinations.py` fails the build if a destination-shaped
    # key is truthy. This is the first legitimate outbound address in the
    # product, so it is the first place a well-meant default could land.
    #
    # The address IS the switch — there is no separate on/off boolean, because a
    # second control can disagree with the first and the failure it enables
    # (enabled, blank, operator waiting) is worse than the one it prevents.
    #
    # Falsy, so PANTHEON_OTLP_ENDPOINT beneath it is genuinely reachable (H06,
    # B20). Either the base URL or the full `/v1/metrics` one; both are taken.
    "otlp_endpoint": "",
    # Where this instance's Corresponding Source lives (`P0-17`, AGPL-3.0 §13).
    #
    # SHIPS EMPTY, AND EMPTY MEANS "NOT SET HERE": `src/source_link.source_url`
    # then reads PANTHEON_SOURCE_URL, and beneath that `DEFAULT_SOURCE_URL` —
    # this repository (`D-2026-10-02-04` §2; until 2026-10-02 empty meant no link
    # at all, `D-2026-09-08-06`, while the repository was private). §13 obliges
    # whoever offers a *modified* version over a network, so a modified copy
    # sets this (or the variable) to its own source.
    #
    # The address is the only control (`D-2026-09-05-01`). Not a destination in
    # the `Law 16` sense — nothing here is fetched, it is an href the user's own
    # browser follows — and `.pantheon/check-destinations.py` names the one
    # default it allows, under this key and the variable, and reads it there.
    #
    # Falsy, so PANTHEON_SOURCE_URL beneath it is genuinely reachable (H06, B20).
    "source_url": "",
    # Seconds between pushes. Floored at 10 in code — the loop is the one
    # request in the product that fires whether or not anyone is watching, and
    # a one-second metrics tick is a self-inflicted rate limit (`P15`).
    "otlp_interval_seconds": 60,
    # Headers the operator's collector requires, e.g. an API key. Values are
    # never logged; a metrics exporter that prints its own credentials into the
    # application log has moved the secret somewhere handled less carefully than
    # the settings store it came from.
    "otlp_headers": {},
    # OTLP resource attributes, merged over `service.name` and `service.version`.
    # This is where `service.instance.id` goes if several Pantheons report to
    # one collector — the product does not invent an identity for the operator.
    "otlp_resource_attributes": {},
    # Named network segments (`P16-16`). Ships EMPTY, and empty means "behave
    # exactly as before": nothing is declared, nothing is scoped, and every
    # existing path runs unchanged.
    #
    # A network the operator NAMED is a network they linked, so this is `Law 16`
    # working as intended rather than an exception to it — the law is about
    # defaults, not capability.
    #
    # [{"name": "lab", "cidrs": ["10.9.0.0/24"], "hosts": ["lab-gpu.lan"],
    #   "trust": "trusted" | "untrusted", "enabled": true, "notes": "…"}]
    "networks": [],
    # `B1475`, `D-2026-10-25-04` §5. Whether each person may declare networks
    # of their own (Settings → My infrastructure), which direct their own runs beside
    # the install-wide list above. OFF: only that list exists, as always. An
    # admin sees every person's networks, and of a linked vault login only that
    # one is linked (`src/person_networks.py`).
    "networks_per_person": False,
    # `P17-01`. Where the network agent listens, and the credential Pantheon
    # presents to it. **Both ship empty and that is the whole default**: with no
    # address there is no agent, nothing is called, and this changes nothing
    # (`Law 16` — we drop external dependence unless the user explicitly links
    # it, and a process on your own host is still something you linked).
    #
    # `netagent_url` is destination-shaped, so `check-destinations.py` requires
    # it to ship empty regardless — consent makes a destination lawful to USE,
    # never lawful to SHIP (`D-2026-08-31-01`).
    #
    # `netagent_token` ends in "token", so `_is_secret` already classifies it:
    # the agent may read the setting name and may never write the value, and
    # `scrub_settings` masks it for a non-admin. That is inherited rather than
    # declared, which is the point of the suffix rule.
    "netagent_url": "",
    "netagent_token": "",
    # ── `P20-02` · the workstation (`D-2026-09-30-03`) ───────────────────────
    #
    # A separate Ubuntu machine the agent's shell, Python, files and screen
    # work run in — a container beside Pantheon, a VM, or any host running
    # `workstation/agentd.py`. **Unanswered (None) means "on when the stack
    # runs one"** (`B1720`, `D-2026-10-31-03`): on when the compose file put a
    # workstation address in Pantheon's environment, off otherwise — so an
    # install without one calls nothing and every tool runs exactly where it
    # always has (`Law 1`). An admin's on or off in Settings → Workstation
    # wins; `can_use_workstation` (`core/auth.py`) decides who else may use
    # it. A materialized None stays unanswered, the way `workstation_sudo`'s
    # does. Every key here is admin-only to write — `POST /api/auth/settings`
    # validates each one through `src/workstation_access.validate_setting`, and
    # the agent's own `manage_settings` may read them and may not write them
    # (`_SELF_RESTRAINT_KEYS`): switching the workstation off, or routing off,
    # moves the agent's shell back into the process that holds every key, and a
    # new address hands a stranger the token and every command.
    "workstation_enabled": None,
    # Where the daemon listens. Ships EMPTY: `check-destinations.py` requires a
    # destination-shaped key to, and the emptiness is what keeps the overlay's
    # `PANTHEON_WORKSTATION_URL` reachable beneath it (`H06`, `B20`) — the
    # overlay that starts the workstation sets that variable, so an admin who
    # switched it on types nothing. `src/workstation_client.resolve_base` holds
    # the order. **Not put through the SSRF validators, on purpose**: they guard
    # addresses that arrive from content, and this one is an admin's setting
    # whose request paths come from `workstation/protocol.ROUTES` — no parameter
    # through which a model can name where a request goes (the argument
    # `src/netagent_client.py` makes for `netagent_url`). Refused at the door if
    # it is not a plain http(s) origin, `P17-09`'s lesson.
    "workstation_url": "",
    # Ships EMPTY: the daemon writes its token into the pairing volume the two
    # services share and Pantheon reads it from there; `PANTHEON_WORKSTATION_TOKEN`
    # overrides that on both sides for a remote daemon. Set here only to pair
    # by hand. Ends in "token", so `_is_secret` and `scrub_settings` already
    # classify it — and it goes further than `netagent_token`: this value never
    # reaches a browser, not even an admin's (`WITHHELD_SETTING_KEYS`). The panel
    # is told whether there is one and where it came from.
    "workstation_token": "",
    # `B980`. The SHA-256 fingerprint of a remote workstation's certificate
    # (what `workstation/install.py` prints), beside the token: Pantheon then
    # trusts exactly that certificate for an `https://` address. Ships EMPTY —
    # `PANTHEON_WORKSTATION_CERT_SHA256` beneath it, then the system's trust
    # store — and `workstation_client.resolve_pin` holds the order. Not a
    # secret (a certificate's hash), so it is shown; admin-only to write, and
    # refused to the agent, because which certificate is trusted is where the
    # token and every command go. Stored as 64 hex digits
    # (`workstation_client.normalise_pin`); nothing it can hold turns
    # verification off.
    "workstation_tls_pin": "",
    # Which workstation Pantheon uses (`protocol.BACKEND_CHOICES`): `auto` — the
    # VM where this install has one on KVM, else the container
    # (`D-2026-10-25-04` §4) — or `container`, `vm`, `remote`. With both local
    # backends configured it decides which daemon Pantheon talks to, and with the
    # host's Docker it starts that one and stops the other (`B1478`,
    # `src/workstation_control.py`). It used to change only the panel's words.
    "workstation_backend": "auto",
    # May the agent use `sudo` inside the workstation? `None` (the shipped
    # default) means *by backend* (`D-2026-10-25-04` §4, `B1428`): ON in a VM,
    # where each person's machine is their own and root reaches nobody else;
    # OFF in the shared container, where root would read every person's home and
    # projects folder. True or False is the admin's own answer, either way. It
    # was ON everywhere (`D-2026-09-30-03`), and "no overlaps" could not hold.
    # The daemon enforces it — Pantheon pushes it through `config` whenever the
    # daemon's answer differs (`sync_config`).
    "workstation_sudo": None,
    # `protocol.NETWORK_MODES`: `full` (internet and LAN, the owner's choice),
    # `internet`, or `none`. Pushed with `sudo` on every sync (`P20-06`): held by
    # the overlay's network gate, outside the workstation, where its root cannot
    # lift it; by the daemon for accounts only where its machine lets it; and
    # the panel says which (`workstation_access.network_view`), never more.
    "workstation_network": "full",
    # The VM workstation's memory for each person's machine, in MiB. `None`
    # (the shipped default) is automatic: room for the phone on a host that can
    # spare it, else 2 GiB (`workstation/vm.auto_memory_mib`), unless the
    # operator set `PANTHEON_WORKSTATION_VM_MEMORY_MIB`. Pushed by `sync_config`
    # to a VM host only; every machine hands the memory its guest frees back to
    # the host, so a larger size costs the host what is used.
    "workstation_vm_memory_mib": None,
    # The processors the VM workstation makes available to each person's
    # machine: null (the shipped default) is every one its host may run on;
    # a number is a smaller pool. Each person chooses their own machine's count
    # inside it in Settings -> Workstation, else `PANTHEON_WORKSTATION_VM_CPUS`.
    # Pushed by `sync_config` to a VM host only.
    "workstation_vm_cpus_max": None,
    # Where a person's VM workstation is (the owner, 2026-11-17): `own`, a
    # machine of their own (shipped), or `shared`, an account on the one
    # machine several people share, with sudo off there and only Unix
    # permissions between them. This is the default for a person who has no
    # workstation yet; a person's workstation stays where it was made.
    "workstation_vm_placement": "own",
    # The admin's word for each person, by username: {"ana": "own", "bo":
    # "shared"}. Moving someone powers off the machine they leave, its files
    # kept for when they come back. VM backend only; pushed by `sync_config`.
    "workstation_vm_placement_people": {},
    # Images of your own (the owner, 2026-12-10): "Direct image upload, and
    # the link. For admin controls, admin only." An admin gives the VM host an
    # operating-system image (an ISO, a raw disk or a qcow2) in Settings ->
    # Workstation and chooses who runs one, by username: {"ana": "img-…"}. A
    # person named here gets that image, booted on a throwaway disk, as their
    # workstation machine; anyone else runs Pantheon's own desktop. VM backend
    # only; pushed by `sync_config` (`config`'s `own_images`).
    "workstation_own_image_people": {},
    # Pantheon's own cap on one image an admin adds, in GiB — under the VM
    # host's ceiling (`workstation/protocol.OWN_IMAGE_MAX_BYTES`, 128 GiB). An
    # upload or a link larger than this is refused before a byte is kept.
    "workstation_own_image_max_gib": 16,
    # When the workstation is on, do the agent's `bash`, `python` and file
    # tools run in it (`P20-03`)? ON: that is the point of the phase — a shell
    # stops being a key to the house. Off puts them back where they run today.
    "workstation_route_tools": True,
    # `P16-20` (`D-2026-10-25-02`). Whether the agent may reach the LOCAL
    # network at all: the `network` tool (list interfaces, check one host is
    # reachable — `D-2026-10-25-03`) and the LAN half of `web_fetch` (a router
    # page, a LAN service's API by URL). ON by default — local-first was always
    # the point. Off for a shared box that should stay on the public internet;
    # loopback and cloud-metadata are refused either way.
    "agent_lan_reach": True,
    # `B2502`. Commands only in a workstation: OFF by default, so an install
    # with no workstation runs its agent's shell where it always has. On, a
    # `bash`, `python`, `shell_with_login` or `git` call that would run on
    # this machine is refused, for admins too (`src/command_place.py`).
    "agent_commands_only_in_workstation": False,
    # `B2790`. Consoles over SSH or a serial cable, on the network an admin marked
    # out-of-band (`src/oob.py`, `src/consoles.py`). OFF by default: until an
    # admin turns it on, no console can be set up or opened. `consoles_stopped`
    # is the stop for everything there; anyone who may write settings can press
    # it, and only a person can lift it (`oob.person_only`).
    "consoles_enabled": False,
    "consoles_stopped": False,
    # How far to go for gear that can't do a post-quantum key exchange: "" not at
    # all, "ssh" a classical one, "clear" that and Telnet (`src/oob.old_gear`).
    "consoles_old_gear": "",
    # `P17-11`. **Your** list, beside the agent's. The agent's nuclear denylist
    # is compiled into it, on the host, and nothing here can widen it — that is
    # the boundary. These two narrow what Pantheon will even ASK for, and are
    # checked before a command leaves the container.
    #
    # Both are plain substring patterns matched against a normalised command,
    # not regexes — the same call `src/tool_allow_rules.py` made, for the same
    # reason: a typo in a regex widens a security-shaped rule silently, and `.*`
    # is a very easy typo.
    #
    # `host_exec_allowlist`, when non-empty, wins: only those leading binaries
    # may run, and the denylist still applies inside them. Empty means "no
    # opinion", which is the shipped state for both.
    "host_exec_denylist": [],
    "host_exec_allowlist": [],
    # Eval suites (`P14-03`). Ships empty; a suite is a name plus a list of
    # receipts to replay and what to expect of each:
    #
    # [{"name": "regressions", "cases": [
    #     {"run_id": "…", "label": "tool loop finishes",
    #      "expect": {"contains": ["done"], "max_tool_failures": 0}}]}]
    #
    # In settings rather than a table, following `networks` — a handful of ids
    # and strings, edited rarely. `P14-06` is the row that decides the store
    # when a suite outgrows this, which is a decision to make on evidence rather
    # than to pre-empt.
    "eval_suites": [],
    # What to do with images in content the user did not write — model output, a
    # RAG document, an email. `ask` (default) renders a placeholder naming the
    # host until someone clicks; `proxy` fetches through /api/img automatically,
    # so the browser still never talks to the third party; `block` never fetches.
    #
    # `ask` is the default because a proxy alone only moves the beacon one hop:
    # the request still leaves the machine for content nobody chose. Mail is
    # full of tracking pixels and this is the setting that answers them.
    "remote_images": "ask",
    # How many scheduled tasks may hold the model slot at once. 1 preserves the
    # behaviour this was hardcoded to; the resolver in src/task_scheduler.py
    # clamps to [1, 16] and reads this layer between the env var and the
    # built-in default. Raising it lets DIFFERENT tasks overlap — a single task
    # still never runs twice concurrently, which `_executing` guarantees
    # separately. See P6-08.
    "task_concurrency_cap": 1,
    # ── The ten byte caps (`P12-01`) and the four throttles (`P12-05b`) ──
    #
    # All fourteen ship `None`, and `None` is the only value that means
    # "nothing is stored here — let the environment or the built-in default
    # answer". `B90` established the third value for booleans; an integer needs
    # it for the same reason, because `load_settings` merges this dict on every
    # read and a shipped number would make every layer beneath it unreachable
    # (`H06`, `B20`). Resolution is `settings.resolve_limit`:
    # **role profile → instance setting → env → built-in default.**
    #
    # The built-in defaults are NOT repeated here. Each number belongs to the
    # module that enforces it — `src/upload_limits.py`, `routes/backup_routes.py`,
    # `services/tts/tts_service.py`, `routes/auth_routes.py`,
    # `src/upload_handler.py` — and writing them a second time here is the
    # defect `B63` names ("the number belongs to the code that uses it").
    #
    # Each key is spelled as its environment variable minus the `PANTHEON_`
    # prefix, lowercased, so an operator who already knows the variable can
    # find the setting (`Law 15`) and `.pantheon/check-env-declared.py` can
    # match the two.
    "gallery_upload_max_bytes": None,
    "gallery_transform_upload_max_bytes": None,
    "memory_import_max_bytes": None,
    "personal_upload_max_bytes": None,
    "email_compose_upload_max_bytes": None,
    "stt_max_audio_bytes": None,
    "ics_max_bytes": None,
    "chat_upload_max_bytes": None,
    "backup_import_max_bytes": None,
    "tts_cache_max_bytes": None,
    "font_upload_max_bytes": None,  # `P2-24`
    # The throttles. `P12-05b`: these were literals — `15/60`, `3/300`, `3/300`
    # in `routes/auth_routes.py` and `self.upload_rate_limit = 60` in
    # `src/upload_handler.py` — so after every other row in this phase landed,
    # an operator still could not change a throttle without a rebuild. That is
    # the thing the owner asked for by name ("adding admin controls, such as
    # throttling and such").
    #
    # SETTINGS-ONLY. No `PANTHEON_*` variable is added for any of them: none
    # exists today, so `Law 1` requires nothing, and a new variable is a new
    # place the same number can be set (`Law 13`). The reasoning is
    # `events_retention_days`'.
    #
    # **There is no value meaning "off".** `FORBIDDEN.md` Part 2 lists the auth
    # rate limiters as a control that never lifts, so `resolve_limit` is called
    # with `minimum=1` and the panel cannot be talked down to zero. Making the
    # number policy is not the same act as removing the limiter, and the floor
    # is what keeps the two apart. The agent may read these and may not write
    # them — see `_SELF_RESTRAINT_KEYS` in `src/agent_tools/admin_tools.py`:
    # a credential-stuffing throttle that prompt injection can raise is not a
    # throttle.
    # `B2741`. The longest a new or extended API token may last, in days; 0 is
    # no ceiling. In `_SELF_RESTRAINT_KEYS` too: a ceiling a prompt injection
    # can lift is not one.
    "api_token_max_days": 0,
    "auth_login_rate_limit": None,
    "auth_login_rate_window_seconds": None,
    "auth_signup_rate_limit": None,
    "auth_signup_rate_window_seconds": None,
    "auth_setup_rate_limit": None,
    "auth_setup_rate_window_seconds": None,
    "upload_rate_limit": None,
    "upload_rate_window_seconds": None,
    # ── The six character budgets (`P12-04`) ──────────────────────────────
    #
    # Re-measured 2026-09-18: seven budgets decide how much of a chat turn an
    # attachment may take, six of them character counts in
    # `src/document_processor.py` and the seventh the skill-injection count in
    # `src/agent_loop.py`. The six are here; the seventh is `skill_max_injected`
    # a few screens down, already a setting, and its only consumer is a file
    # this row does not own (`B750`).
    #
    # SETTINGS-ONLY for the reason the throttles above give: none of the six
    # had an environment variable, so `Law 1` requires nothing and a new
    # variable would be a new place the same number can be set (`Law 13`).
    #
    # The built-in defaults live in `src/context_budget.CONTEXT_BUDGETS`, beside
    # the resolver that applies them, and `document_processor`'s own constants
    # are read from there rather than written twice (`Law 7`).
    #
    # `context_attachment_total_chars` is the CEILING the row asks for: it is
    # the budget a whole turn has, and every per-file budget below is clamped to
    # it at read time, so raising one file's cap cannot hand one attachment more
    # than the turn holds.
    "context_attachment_total_chars": None,
    "context_text_file_chars": None,
    "context_log_file_chars": None,
    "context_pdf_extract_chars": None,
    "context_office_inline_chars": None,
    "context_pdf_inline_chars": None,
    # ── The prompt-assembly budget (`P8-21`) ──────────────────────────────
    #
    # The seventh thing that eats the window, and the first one that is not an
    # attachment: the skills catalogue `render_skill_index_block` puts in the
    # system prompt. Measured 2026-09-19 with the bundled library published —
    # 286 entries, 80,610 characters, 24,187 tokens, four times the default
    # `agent_input_token_budget` — against a row that estimated 15 tokens per
    # skill. It participated in no budget at all; now it participates in this
    # one. Settings-only, for the same reason the six above are.
    "context_skill_index_chars": None,
    # `B1362`. The eighth, and the catalogue's twin: the **bodies** of the
    # skills a turn matched, which `agent_loop` pasted into the prompt whole.
    # Measured on `0bd089d` — one long matched skill 23,606 characters / 7,085
    # tokens, twelve 257,813 / 77,347, against a 6,000-token default input
    # budget — bounded by nothing but the downstream trimmer, which cut the
    # person's own turns instead and said so to a log file. Settings-only, same
    # as the seven above.
    "context_skill_body_chars": None,
    # How many files one `POST /api/upload` may carry (`P12-02`). It was
    # `MAX_FILES_PER_REQUEST = 25` in `src/upload_handler.py`, a constant the
    # route closed over — the "files per request" the row names. The constant
    # survives as the built-in default (`Law 1`) and `tests/test_upload_multifile.py`
    # still pins it between the browser's `MAX_FILES` and `upload_rate_limit`.
    "upload_max_files_per_request": None,
    # How often the approval gate asks (P7-03). The values are `TrustRung` in
    # src/tool_capabilities.py; `resolve_trust_rung` in src/agent_loop.py reads
    # this layer and every run resolves it once at start. The default is what
    # every install already did — a clean run is never gated and the gate arms
    # once untrusted content enters — so shipping this key changes nothing until
    # someone moves it. A value that is not a rung resolves back to this default
    # rather than to the strictest rung; `coerce_trust_rung` argues that case.
    # Global, deliberately not in `_PER_USER_KEYS`: a per-user copy would let a
    # non-admin lower their own confirmation gate.
    "trust_rung": "gate_on_untrusted",
    "image_gen_enabled": False,
    "image_model": "",
    "image_quality": "medium",
    "vision_model": "",
    "vision_enabled": True,
    # Ordered fallback chain for the Vision model (image analysis, OCR, tagging).
    "vision_model_fallbacks": [],
    # Public base URL used to build clickable deep-links in outgoing alerts
    # (e.g., urgency alert email). Example: "https://chat.example.com"
    "app_public_url": "",
    "tts_enabled": True,
    # `B1728`. "Automatic": Chatterbox while its GPU sidecar answers, else
    # Kokoro on this server's processor (baked into the image), else Piper
    # (`services/tts/tts_service.py` `AUTO_ORDER`). It was "disabled", and no
    # page could choose another until `B1718`, where "None" also turns
    # `tts_enabled` off; a file holding the old default is read as this one
    # (`_tts_provider_as_it_was`).
    "tts_provider": "auto",
    "tts_model": "tts-1",
    "tts_voice": "alloy",
    "tts_speed": "1",
    # `B2636`. The ElevenLabs API key for `tts_provider` "elevenlabs", sealed
    # with the install's key (`src/secret_storage`); written from Settings →
    # Voice (`POST /api/tts/elevenlabs/key`); a page sees it sealed at most.
    "elevenlabs_api_key": "",
    "stt_enabled": False,
    "stt_provider": "disabled",
    "stt_model": "base",
    "stt_language": "",
    # `B1718`. Voice chat: talking with the agent in the open chat, heard by
    # speech-to-text above and answered in the voice above that. On by default
    # because it does nothing until someone presses the call button, and a
    # press with no speech-to-text set up says where to set it. `pause` is how
    # long a silence ends a turn (`static/js/voiceCapture.js` `PAUSES`);
    # `barge_in` lets the person talk over the agent to stop or correct it,
    # and off is taking turns, for a speaker the microphone hears too well.
    # Global and admin-written, like the speech settings beside them.
    "voice_chat_enabled": True,
    "voice_chat_pause": "normal",
    "voice_chat_barge_in": True,
    # `B1718`. The read-aloud button under each reply. It had no switch: it
    # showed whenever a voice was chosen, and choosing one for voice chat must
    # not bring it under every reply by itself. Off as shipped; an install
    # that chose a voice before this switch existed keeps its button
    # (`_read_aloud_as_it_was`).
    "tts_read_aloud": False,
    "search_provider": "searxng",
    # Empty by default as of 2026-08-31 (`Law 16`). This shipped as
    # `["duckduckgo"]` on the reasoning that it is free and needs no API key —
    # both true, and neither is the question. The question is whether a person
    # who installed a self-hosted product and typed a search expects the query
    # to leave their machine. On a native install SearXNG is not running at all,
    # so the primary provider always failed and **every search went to
    # DuckDuckGo** — scraped from an HTML endpoint under a spoofed desktop
    # user-agent, which is also how you get that IP blocked.
    #
    # Adding a fallback is one line in Settings and it is the user's line to add.
    "search_fallback_chain": [],
    "search_url": "",
    # Which outside engines SearXNG passes a search to (`B3080`): names as its
    # own /config lists them, comma-separated. Blank is SEARXNG_GENERAL_ENGINES,
    # then the shipped list. Settings → Search ticks them.
    "searxng_engines": "",
    "search_result_count": 5,
    # SafeSearch level applied to every provider that exposes one.
    # "strict"   — apply the provider's strongest filtering level (default;
    #              keeps unrelated low-quality/spam recommendations out)
    # "moderate" — provider-default filtering behavior
    # "off"      — disable filtering entirely (advanced users only)
    #
    # Providers that honor this setting (translated to each provider's native
    # param in src/search/providers.py:_safesearch_for):
    #     SearXNG       safesearch=0/1/2 (JSON API, HTML scrape, news fallback)
    #     Brave Search  safesearch=off/moderate/strict
    #     DuckDuckGo    safesearch=off/moderate/on (library + HTML kp param)
    #     Google PSE    safe=active (omitted for "off"; PSE has no middle tier)
    #     Serper.dev    safe=active (omitted for "off"; proxies Google's `safe`)
    # Providers NOT touched: Tavily (no SafeSearch knob; filters at index time)
    # and any custom backend reached via search_url — they keep whatever the
    # backend itself decides, so operators stay in control of self-hosted /
    # niche search instances.
    "search_safesearch": "strict",
    "brave_api_key": "",
    "google_pse_key": "",
    "google_pse_cx": "",
    "tavily_api_key": "",
    "serper_api_key": "",
    "you_com_api_key": "",   # `B2473`
    "research_endpoint_id": "",
    "research_model": "",
    # `DR-5`. The model for a run's light work (category, searches, reading
    # pages); empty, the run's own model does it all.
    "research_light_endpoint_id": "",
    "research_light_model": "",
    "research_search_provider": "",
    "research_max_tokens": 16384,
    "research_extraction_timeout_seconds": 90,
    # Lightweight planning/query LLM calls happen before any search starts.
    # Keep them separately tunable so slow local backends are not capped by
    # the old 30s/60s per-call defaults.
    "research_planning_timeout_seconds": 90,
    "research_query_timeout_seconds": 90,
    "research_extraction_concurrency": 3,
    # Hard wall-clock cap on a single deep-research run. The previous 600s
    # (10 min) default cut off slow local / edge LLMs mid-synthesis; 1800s
    # (30 min) is comfortable for most local setups while still bounding
    # runaway jobs. Set to 0 to disable the cap entirely (unlimited) — only
    # for very long deep-research runs, since a stalled job then runs an
    # unbounded model/API bill. Other values are bounded to [60, 86400].
    # Tune via Settings or by editing data/settings.json.
    "research_run_timeout_seconds": 1800,
    # `DR-1`. Check each cited sentence of a Deep Research report against the
    # quotes it cites, rewriting or cutting what they do not support. One
    # extra model call per section; off for a very slow model.
    "research_verify_report": True,
    # `DR-2`. Order search results by what they say about the question, on the
    # embedding lane already running (nothing is downloaded for it; no lane,
    # lexical order). Off only to save a slow CPU embedder the work.
    "research_semantic_rerank": True,
    # `DR-2`. Send each research query at once to the primary and to the
    # providers in the person's own fallback chain that need no key. A keyed
    # provider stays a fallback: fanning out to it would spend a paid quota.
    "research_search_fanout": True,
    # `DR-2`. Scholarly sources a run may search when the question wants
    # papers: any of "arxiv", "semantic_scholar", "pubmed". Each is a third
    # party, so the list ships EMPTY (`Law 16`) and the operator ticks them.
    "research_academic_sources": [],
    # `DR-2`. Read the person's own indexed documents beside the web. A run
    # from the research panel can switch it per run.
    "research_use_library": False,
    # `DR-3`. Researchers working one question at once: "off", "auto" or a
    # number (2, 3, 4, 6, 8). Auto is Off on a local model, whose calls queue
    # for one GPU anyway, and on an API model sizes the team to the question
    # within `agents_max_concurrent`.
    "research_parallel": "auto",
    # `DR-3`. The tokens a run on a paid model may spend before it stops its
    # extra researchers and finishes on one; 0 is no cap. Local runs are
    # never counted.
    "research_parallel_token_cap": 500000,
    "agent_max_tool_calls": 0,
    "agent_max_rounds": 20,  # per-message agent step cap (clamped 1..200)
    # `P3-21` / `D-2026-09-08-02`. The local-inference `max_tokens` ceiling:
    # how many tokens THIS MACHINE is willing to generate for one reply when
    # inference is local. It is a property of the hardware, not of the preset —
    # the owner's words: "This is the machines defined max_tokens integer — it
    # can change if I put everything on stronger hardware instead of my gaming
    # pc." Until this key existed it was a literal inside
    # `src/agent_loop._resolve_local_lifts`, so the only way to answer "what
    # does this box actually do" was to edit source.
    #
    # A preset's own `max_tokens` is a FLOOR, never a cap: the effective value
    # is `max(preset, this)`, so raising a preset above the ceiling still
    # works and lowering the ceiling never truncates a preset that asked for
    # more. Set 0 to turn the lift off entirely and run presets at their own
    # numbers. Clamped to [0, 10_000_000]. No effect on cloud endpoints, which
    # never get the lift at all.
    #
    # `B934`: a value a person typed is read on every door — chat mode, Agent
    # mode and `/api/chat` — and replaces the local MiniMax profile's 2048 where
    # a request names no length. Untyped, the chat doors and the 2048 are as
    # they were, and only the agent path lifts, to this default
    # (`src/llm_core.py`, `typed_local_max_tokens_ceiling`).
    "local_inference_max_tokens": 1_000_000,
    # Apollo. The admin's cap on one goal's tokens, which a person's own goal
    # budget sits under. It holds only on API-billed models; a local model has
    # no cap. 0 is no cap. (`src/apollo/budget.py`)
    "apollo_goal_token_cap": 2_000_000,
    # The Code window's own model calls (Ctrl+K, Tab completions): the tokens a
    # person may spend on API-billed models in a day. A local model has no
    # cap; 0 is no cap. (`src/code_assist.py`)
    "code_assist_daily_token_cap": 500_000,
    # `code-ide` P16 (`B2336`): the Code window's Tab completions for anyone
    # who hasn't picked a model of their own, as "endpoint id|model" (a shared
    # endpoint; `src/code_assist.py` `checked_default`). Empty: off until
    # each person picks one.
    "code_complete_default": "",
    # Soft input-token budget for the agent loop. The DEFAULT value (6000) is the
    # "auto" sentinel: it means "scale the budget to the model's context window"
    # (#1230) — so long-context models aren't capped at 6000. Set ANY OTHER value
    # to enforce an explicit cap (clamped to the window only — hard_max does not
    # apply to explicit budgets, #1230); set 0 to disable soft-trimming. The
    # default is treated as auto because the settings-save path materializes
    # defaults, so a persisted 6000 can't be told apart from a deliberate 6000 —
    # to pin a budget near the default, use a nearby value (e.g. 5999).
    "agent_input_token_budget": 6000,
    # Ceiling on the *auto-derived* input budget; a configurable setting since #1273
    # (the merged #1230 left it a module constant). No effect on an explicit budget
    # — a deliberate value is honoured (#1230). Default matches
    # `src.context_budget.DEFAULT_HARD_MAX`: 0, no ceiling — the budget follows
    # the model's own window, so a 1M-context model gets 85% of 1M. Set a number
    # to hold every auto budget under it (cost-paranoid setups). 200,000 was the
    # old shipped default and reads as unset (`context_budget.hard_max_is_explicit`);
    # to pin that size use 199,999. See `compute_input_token_budget`.
    "agent_input_token_hard_max": 0,
    "agent_stream_timeout_seconds": 300,
    # `B1755`. Ceiling, in tokens, on the tool definitions sent to a model
    # served locally (LM Studio, llama.cpp, Ollama, vLLM on this machine or
    # network). Past it the turn carries a core set plus what the request
    # names, and `find_tools` loads the rest. 0 = no ceiling (window share only).
    "local_tool_budget_tokens": 8000,
    # Extra directory roots that read_file / write_file may access, in
    # addition to the built-in project data/ and system temp dirs. Each
    # entry is an absolute path. Sensitive subpaths (.ssh, .gnupg, shell
    # rc files, SSH key files) are always blocked regardless of roots.
    # `H16`. `tool_path_extra_roots` IS declared and therefore settable
    # through the admin route — what it has never had is a control, and it is
    # not getting one. It widens where `read_file` / `write_file` may reach,
    # and `_resolve_tool_path` is one of the controls `FORBIDDEN.md` Part 2
    # says never lifts. The sensitive-basename block (`.ssh`, `.gnupg`, shell
    # rc files, key files) holds whatever roots are listed, so a UI would not
    # breach the boundary — but it would put "point the agent at my home
    # directory" one click away, and the row's own `Verify` allows
    # "documented as deliberately expert-only" for exactly this case. Edit
    # `data/settings.json`, or ask the agent, and know why you are doing it.
    "tool_path_extra_roots": [],
    # The four below were read by live code and **absent from this dict**, and
    # this dict is the allowlist: `POST /api/auth/settings` iterates
    # `for key in DEFAULT_SETTINGS`, so a key that is not here is silently
    # dropped from any save, and `manage_settings` refuses it. The only writer
    # was hand-editing JSON. Each is declared with the exact default its
    # reader already falls back to, so nothing changes behaviour today —
    # declaring them only makes them reachable. (`H16`)
    #
    # A fresh-context verifier that independently checks effectful turns
    # before accepting "done". Default OFF and staying off: on weak local
    # models it cannot judge from the action snapshot, false-rejects, and
    # forces a costly extra round on every effectful turn. Worth having on a
    # strong model, which is why it needs a switch.
    "agent_verifier_subagent": False,
    # The nightly skill audit: test and judge the least-recently-checked
    # skills, auto-fixing or escalating weak ones. Never deletes.
    "skill_audit_nightly": True,
    "skill_audit_hour": 2,      # local hour, spread across the following five minutes
    "skill_audit_batch": 8,     # skills per night; the library rotates
    "task_endpoint_id": "",
    "task_model": "",
    # `B2100`. Off: a built-in task that picked a model runs on it. On: the
    # Background Tasks model above runs every task, whatever it picked.
    "task_model_over_task_choice": False,
    # `B2241`. The reasoning cache's three models (`src/reasoning_cache/roles.py`):
    # the builder turns a finished run into an entry, the target pulls a
    # request's values out and answers an entry's small calls, the judge is the
    # second opinion. Empty falls back to Utility, then the default chat model.
    # Whether the cache is on is each person's own (`PUT /api/prefs/reasoning_cache`).
    "reasoning_cache_builder_endpoint_id": "",
    "reasoning_cache_builder_model": "",
    "reasoning_cache_target_endpoint_id": "",
    "reasoning_cache_target_model": "",
    "reasoning_cache_judge_endpoint_id": "",
    "reasoning_cache_judge_model": "",
    # How close a request must be to an entry's to consult it (cosine x 100),
    # and how many shadow agreements in a row put an entry live.
    "reasoning_cache_match_percent": 88,
    "reasoning_cache_agreements": 3,
    "default_endpoint_id": "",
    "default_model": "",
    # Optional prose style used only for normal document writing/editing.
    # Email replies use email_writing_style instead because greetings,
    # signatures, and mailbox identity rules are medium-specific.
    "document_writing_style": "",
    # Legacy ordered fallback chain for the default chat model. Values remain
    # stored for compatibility and rollback reference, but model routing no
    # longer reads this key.
    "default_model_fallbacks": [],
    # When True, non-admin users inherit the global default model/endpoint when
    # they have no personal defaults. When False, users only use their personal
    # defaults. Default is False.
    "utility_endpoint_id": "",
    "utility_model": "",
    # Ordered fallback chain for the Utility model (summarization, naming,
    # tidy actions, etc.).
    "utility_model_fallbacks": [],
    # `B2590`. Phone a friend: the model a stuck one phones ("" picks the best
    # other model this person can reach, local first), and whether a run that
    # is stuck phones one by itself. `teacher_enabled` is the separate, older
    # takeover of a turn that failed (`src/teacher_escalation.py`).
    "teacher_model": "",
    "friend_when_stuck": True,
    "teacher_enabled": False,
    "teacher_tier2_enabled": False,
    # Skills: minimum self-reported confidence for an auto-written (LLM-authored)
    # DRAFT skill to be injected into the agent prompt. Published skills always
    # qualify. Keeps low-confidence auto-skills out of context until they're
    # vetted/published. 0 disables the gate.
    "skill_autosave_min_confidence": 0.85,
    # Max relevant skills injected into the prompt for one request. The skills
    # library can grow beyond this; cleanup/retirement is an explicit review flow.
    #
    # `P2-09` / `B750`. **The seventh context budget, and now policy like the
    # other six.** It resolves role profile → instance setting → this default
    # through `context_budget.resolve_skill_injection`, whose ceiling of 12 used
    # to be written twice — `max(0, min(12, …))` in `src/agent_loop.py` and
    # `max="12"` in `static/index.html` — so raising this alone did nothing
    # above 12. The per-user pref of the same name now chooses WITHIN the
    # resolved number rather than beating it, and a pref of `0` is still the
    # documented off switch its own caption promises.
    "skill_max_injected": 3,
    # Reminders
    "reminder_channel": "browser",   # "browser" | "email" | "ntfy" | "webhook"
    "reminder_llm_synthesis": False,
    "reminder_llm_persona": "",
    "reminder_ntfy_topic": "Reminders",
    "reminder_email_to": "",
    # `B1461`. Which email account reminders are sent FROM, when there are
    # several (Settings → Reminders → *Send from*). Empty: the default account.
    # The picker saved this from the day it was drawn, and the save loop keeps
    # only keys named here — so the choice was dropped with a 200 and every
    # reminder went from the default account.
    "reminder_email_account_id": "",
    # Generic outbound webhook channel: pick any saved Integration as the
    # target and supply a JSON payload template. Use {{title}} and {{message}}
    # as placeholders — they are JSON-escaped before substitution, so the
    # rendered string is always valid JSON. Works with Discord, Slack, Teams,
    # ntfy (JSON mode), or any service that accepts a POST with a JSON body.
    "reminder_webhook_integration_id": "",
    "reminder_webhook_payload_template": "",
    # `B1137`. Minutes between two background looks at every configured
    # account's inbox, which is what fires "when mail arrives"
    # (`email_received`) for a person who never opens the Email window
    # (`routes/email_pollers._inbox_check_loop`). `0` turns it off, and then
    # only a listing fires the event, as before the check existed.
    #
    # Five minutes is a mail client's ordinary pace, and each look is one
    # login, one SEARCH and a header fetch of only what the message index has
    # not seen. A minute is allowed and is an operator's choice; nothing
    # here polls a provider every minute by nobody having thought about it
    # (`P15-08`'s argument).
    #
    # SETTINGS-ONLY, for the reason spelled out at `events_retention_days`:
    # an env fallback beneath a truthy default is unreachable code.
    "email_inbox_check_minutes": 5,
    # Email triage scanner rules. Running/paused state and schedule live in
    # Tasks via the built-in `check_email_urgency` task.
    "urgent_email_prompt": (
        "Flag as urgent: explicit deadlines, time-sensitive requests, "
        "work-blocking issues, messages from people I report to, or anything "
        "where a delayed reply costs money/trust. Someone waiting outside, "
        "at the door, locked out, or unable to get in is urgent now. "
        "Newsletters, marketing, automated digests, and FYI-only updates are "
        "NOT urgent."
    ),
    # Keyboard shortcuts (action: key combination).
    #
    # `P23-01` (NAV-M-20). The browser merges these OVER its registry
    # (`static/js/keyboard-shortcuts.js`, `KEYBIND_DEFAULTS`), so this table
    # decided: the sidebar key was Ctrl+B while the Shortcuts panel printed the
    # registry's Ctrl+Alt+B (measured: Ctrl+Alt+B did nothing on a fresh
    # install), and `star_session` / `admin_panel` were bound to no action at
    # all (`H19` named them invented). Each value here is now the registry's.
    "keybinds": {
        "search": "ctrl+k",
        "toggle_sidebar": "ctrl+alt+b",
        "new_session": "ctrl+alt+n",
        "delete_session": "ctrl+alt+d",
        "cancel": "escape",
    },
}


# The nullable integer limits, with the bounds every layer is held to.
#
# `P11-02` moved this here from a local inside `POST /api/auth/settings`, where
# it was spelled `_NULLABLE_INT_RANGES`, because a second reader arrived: a
# role is a named set of overrides and it has to refuse the same keys the
# settings route refuses, or an operator can put a byte cap in a role that the
# settings panel would have rejected. Two lists answering "which settings keys
# are limits" is the fork in the maintenance path `Law 14` exists to stop, and
# the route still validates through this dict under its own name.
#
# **The floor is 1 on every one of them and there is no value meaning *off*.**
# `FORBIDDEN.md` Part 2 keeps the upload caps and the auth rate limiters as
# controls that never lift; a cap of zero rejects every upload while reading as
# a configured limit. The ceilings are sanity rather than policy — a terabyte
# cap and a day-long throttle window are past the point where the number is a
# decision rather than a typo.
_GIB = 1024 ** 3
LIMIT_RANGES: dict[str, tuple[int, int]] = {
    "gallery_upload_max_bytes": (1, 1024 * _GIB),
    "gallery_transform_upload_max_bytes": (1, 1024 * _GIB),
    "memory_import_max_bytes": (1, 1024 * _GIB),
    "personal_upload_max_bytes": (1, 1024 * _GIB),
    "email_compose_upload_max_bytes": (1, 1024 * _GIB),
    "stt_max_audio_bytes": (1, 1024 * _GIB),
    "ics_max_bytes": (1, 1024 * _GIB),
    "chat_upload_max_bytes": (1, 1024 * _GIB),
    "backup_import_max_bytes": (1, 1024 * _GIB),
    "tts_cache_max_bytes": (1, 1024 * _GIB),
    "font_upload_max_bytes": (1, 1024 * _GIB),
    "auth_login_rate_limit": (1, 100_000),
    "auth_login_rate_window_seconds": (1, 86_400),
    "auth_signup_rate_limit": (1, 100_000),
    "auth_signup_rate_window_seconds": (1, 86_400),
    "auth_setup_rate_limit": (1, 100_000),
    "auth_setup_rate_window_seconds": (1, 86_400),
    "upload_rate_limit": (1, 100_000),
    "upload_rate_window_seconds": (1, 86_400),
    # `P12-04`. The six character budgets. The floor is 1 for the reason above
    # — a budget of zero drops every attachment while reading as a configured
    # number — and the ceiling is sanity: two million characters is past any
    # model's window and is a typo rather than a decision.
    "context_attachment_total_chars": (1, 2_000_000),
    "context_text_file_chars": (1, 2_000_000),
    "context_log_file_chars": (1, 2_000_000),
    "context_pdf_extract_chars": (1, 2_000_000),
    "context_office_inline_chars": (1, 2_000_000),
    "context_pdf_inline_chars": (1, 2_000_000),
    # `P8-21`. The skills catalogue. The floor is 200 rather than 1 because the
    # block's own heading and preamble are ~420 characters: a budget below that
    # would render a header promising a catalogue with nothing under it, which
    # tells the model the library is empty.
    "context_skill_index_chars": (200, 2_000_000),
    # `B1362`. The matched procedures. Same floor and the same reason: the
    # heading plus the preamble are ~300 characters, so a smaller budget would
    # ship a heading saying procedures were matched with none under it.
    "context_skill_body_chars": (200, 2_000_000),
    # `P12-02`. Files per request. The top is starlette's own form-parser cap,
    # which is the real ceiling underneath this one.
    "upload_max_files_per_request": (1, 1000),
}


def role_limit_ranges() -> dict[str, tuple[int, int]]:
    """Every limit a role may override, and the bounds each is held to.

    `LIMIT_RANGES` answers a narrower question than the role layer needs: *which
    settings keys are **nullable** integer limits*, which is what
    `POST /api/auth/settings` validates against. Four limits resolve through
    `resolve_limit` with an `owner` — so the role leg is consulted for them on
    every single call — and ship a real default rather than `None`, so they are
    not in that table and `P11-02`'s provider could never answer for them.
    `task_concurrency_cap` was the most visible: `P6-08` has spelled its source
    `"role profile"` since before roles existed.

    This is a derivation, not a third list (`Law 14`). Every bound comes from
    the module that owns the limit — `src/task_scheduler.py`,
    `src/tool_approvals.py`, `src/upload_limits.py` — imported here rather than
    restated, so the number a role is clamped to and the number the resolver
    enforces cannot drift apart. The imports are function-local because all
    three modules import this one.

    **A role is still not a way around `FORBIDDEN.md` Part 2.** The floor is 1
    on every key, `resolve_limit` applies the clamp to the role layer exactly as
    it does to the environment and the stored setting, and the role catalogue is
    admin-only (`require_admin`) with `/api/auth` refused to the agent's generic
    `app_api` tool — which is what keeps `approval_timeout_seconds` here from
    undoing `_SELF_RESTRAINT_KEYS`.
    """
    from src.task_scheduler import (
        TASK_CONCURRENCY_CAP_MAX,
        TASK_CONCURRENCY_CAP_SETTING,
    )
    from src.tool_approvals import (
        APPROVAL_TIMEOUT_SETTING,
        MAX_APPROVAL_TTL_SECONDS,
        MIN_APPROVAL_TTL_SECONDS,
    )
    from src.upload_limits import (
        MAX_UPLOAD_BURST_LIMIT,
        MAX_UPLOAD_BURST_WINDOW_SECONDS,
        MIN_UPLOAD_BURST_LIMIT,
        MIN_UPLOAD_BURST_WINDOW_SECONDS,
        UPLOAD_BURST_LIMIT_SETTING,
        UPLOAD_BURST_WINDOW_SETTING,
    )
    # `P2-09` / `B750`. The seventh context budget, and the fifth limit that
    # ships a real default and resolves with an `owner` — so it belongs in this
    # derivation for the same reason the four above it do. Bounds imported from
    # the module that owns it, never restated (`Law 7`).
    from src.context_budget import (
        AGENT_INPUT_BUDGET_SETTING,
        MAX_AGENT_INPUT_BUDGET,
        MAX_SKILL_INJECTION,
        MIN_SKILL_INJECTION,
        SKILL_INJECTION_LIMIT,
    )
    # `P22-07`. A workflow step's record cap resolves with the step's owner and
    # ships a real default — the sixth of that kind, here for the same reason.
    from src.workflow_runs import NODE_RECORD_MAX_CHARS_RANGE, NODE_RECORD_MAX_CHARS_SETTING
    # `P22-12` / `P22-17`. Two more of that kind: the For-each cap and a
    # parked step's card deadline, each resolved with the owner.
    from src.workflow_runs import (
        FOREACH_MAX_ITEMS_RANGE,
        FOREACH_MAX_ITEMS_SETTING,
        WORKFLOW_APPROVAL_TIMEOUT_SETTING,
    )

    ranges = dict(LIMIT_RANGES)
    ranges[NODE_RECORD_MAX_CHARS_SETTING] = NODE_RECORD_MAX_CHARS_RANGE
    ranges[FOREACH_MAX_ITEMS_SETTING] = FOREACH_MAX_ITEMS_RANGE
    ranges[WORKFLOW_APPROVAL_TIMEOUT_SETTING] = (
        MIN_APPROVAL_TTL_SECONDS, MAX_APPROVAL_TTL_SECONDS)
    ranges[TASK_CONCURRENCY_CAP_SETTING] = (1, TASK_CONCURRENCY_CAP_MAX)
    ranges[APPROVAL_TIMEOUT_SETTING] = (
        MIN_APPROVAL_TTL_SECONDS, MAX_APPROVAL_TTL_SECONDS)
    ranges[UPLOAD_BURST_LIMIT_SETTING] = (
        MIN_UPLOAD_BURST_LIMIT, MAX_UPLOAD_BURST_LIMIT)
    ranges[UPLOAD_BURST_WINDOW_SETTING] = (
        MIN_UPLOAD_BURST_WINDOW_SECONDS, MAX_UPLOAD_BURST_WINDOW_SECONDS)
    ranges[SKILL_INJECTION_LIMIT] = (MIN_SKILL_INJECTION, MAX_SKILL_INJECTION)
    # `B751`. The agent's input-token budget, which ships a real default and
    # resolves with an owner (`context_budget.resolve_agent_input_budget_setting`)
    # — `B750`'s shape, named beside it in `P12-04` and `P12-09`. A role's floor
    # is 1, as every key's here; the instance setting's 0 (*no trim*) is not a
    # role's to set.
    ranges[AGENT_INPUT_BUDGET_SETTING] = (1, MAX_AGENT_INPUT_BUDGET)
    # `B1755`. 0 switches the local tool ceiling off.
    ranges["local_tool_budget_tokens"] = (0, 200_000)
    return ranges


# `B1539`. Whole-number settings in `int_setting_ranges` whose shipped value is
# `None`, and for which `None` (or a blank) is a value a person can choose:
# *unset — follow the setting this one defaults to*. `auth_events_retention_days`
# follows `events_retention_days` until an operator gives the audit trail its
# own window (`B685`), so clearing the field must store `None`, not refuse it.
INT_SETTINGS_UNSET_BY_NULL = frozenset({"auth_events_retention_days", "model_swap_memory_gb"})


def _code_assist_cap_range() -> tuple[int, int]:
    from src.code_assist import CAP_RANGE
    return CAP_RANGE


def _own_image_gib_range() -> tuple[int, int]:
    from workstation import protocol as P
    return (1, P.OWN_IMAGE_MAX_BYTES // 1024 ** 3)


def _apollo_cap_range() -> tuple[int, int]:
    from src.apollo.budget import CAP_RANGE
    return CAP_RANGE


def int_setting_ranges() -> dict[str, tuple[int, int]]:
    """The whole-number settings that must sit in a range, and the range.

    `B931`. This was `_INT_RANGES`, a local inside `POST /api/auth/settings`,
    which made the settings route the only door that held these numbers to
    their bounds. The agent's `manage_settings` is the other door to the same
    store and coerced with `int()` and stored whatever it got — measured:
    `set agent_max_rounds -5` stored `-5`, which the chat route reads as 1 and
    the settings panel shows as -5, and `set skill_audit_hour 25` stored the
    hour `H16` clamps because `next_daily_run` waits for it forever. A table
    only one door can read is a rule only one door keeps, so it lives here and
    both doors validate through `clamp_int_setting` (`Law 7`). It is
    `LIMIT_RANGES`' move (`P11-02`) for the same reason, and the route still
    reads it under its old name.

    Bounds owned by another module are imported from it rather than restated,
    function-locally because those modules import this one.
    """
    from src.run_limits import AGENT_MAX_ROUNDS_RANGE, AGENT_MAX_TOOL_CALLS_RANGE
    from src.tool_approvals import (
        MAX_APPROVAL_TTL_SECONDS,
        MIN_APPROVAL_TTL_SECONDS,
    )
    from src.workflow_runs import (
        FOREACH_MAX_ITEMS_RANGE,
        FOREACH_MAX_ITEMS_SETTING,
        NODE_RECORD_MAX_CHARS_RANGE,
        NODE_RECORD_MAX_CHARS_SETTING,
        NODE_RECORDS_DAYS_RANGE,
        NODE_RECORDS_DAYS_SETTING,
        PROMPT_VALUES_MAX_CHARS_RANGE,
        PROMPT_VALUES_MAX_CHARS_SETTING,
        WAIT_MAX_HOURS_RANGE,
        WAIT_MAX_HOURS_SETTING,
        WORKFLOW_APPROVAL_TIMEOUT_SETTING,
    )
    from src.workflow_runs import MAX_STEPS_RANGE as WORKFLOW_MAX_STEPS_RANGE
    from src.workflow_runs import MAX_STEPS_SETTING as WORKFLOW_MAX_STEPS_SETTING
    from src.upload_limits import (
        MAX_UPLOAD_BURST_LIMIT,
        MAX_UPLOAD_BURST_WINDOW_SECONDS,
        MIN_UPLOAD_BURST_LIMIT,
        MIN_UPLOAD_BURST_WINDOW_SECONDS,
    )
    from core.api_tokens import MAX_DAYS_RANGE as API_TOKEN_MAX_DAYS_RANGE
    from src.events import RETENTION_DAYS_RANGE
    from src.research_workers import CAP_RANGE as RESEARCH_PARALLEL_CAP_RANGE
    from src.research_workers import CAP_SETTING as RESEARCH_PARALLEL_CAP_SETTING
    from src.event_bus import (
        TRIGGER_PAYLOAD_MAX_CHARS_RANGE,
        TRIGGER_PAYLOAD_MAX_CHARS_SETTING,
    )
    # Per-key validation for numeric settings: coerce to int and clamp to a
    # sane range so a bad value can't disable the agent or let it run away.
    #
    # `P12`'s three limits import their bounds rather than restating them,
    # so the number the route stores and the number the resolver enforces
    # cannot drift into a settings page that lies about itself.
    return {
        # `B1539`. The two retention windows (`P14-01`, `B685`), from the
        # module that prunes on them. `0` keeps everything; the audit
        # trail's may also be unset (`INT_SETTINGS_UNSET_BY_NULL`).
        "events_retention_days": RETENTION_DAYS_RANGE,
        "auth_events_retention_days": RETENTION_DAYS_RANGE,
        "api_token_max_days": API_TOKEN_MAX_DAYS_RANGE,
        # `P12-06`. The per-client upload burst gate — N uploads per W
        # seconds, not N uploads in flight, whatever it used to be called.
        "upload_burst_limit": (
            MIN_UPLOAD_BURST_LIMIT, MAX_UPLOAD_BURST_LIMIT,
        ),
        "upload_burst_window_seconds": (
            MIN_UPLOAD_BURST_WINDOW_SECONDS, MAX_UPLOAD_BURST_WINDOW_SECONDS,
        ),
        # `P12-10`. How long an approval card stays answerable before it
        # closes as denied. The floor is not decoration: `0` here would be
        # an approval that never lapses, and `FORBIDDEN.md` Part 2 keeps
        # this store's TTL.
        "approval_timeout_seconds": (
            MIN_APPROVAL_TTL_SECONDS, MAX_APPROVAL_TTL_SECONDS,
        ),
        # `P7-10`. The same two ranges `src/run_limits.py` states for the
        # chat route's reading and the composer's pre-run limits.
        "agent_max_rounds": AGENT_MAX_ROUNDS_RANGE,
        "agent_max_tool_calls": AGENT_MAX_TOOL_CALLS_RANGE,  # 0 = unlimited
        # `P3-21`. 0 means "no lift — run presets at their own numbers",
        # which is a reachable, documented value rather than a disabled
        # setting. The top is a machine ceiling, not a budget: ten million
        # tokens is past any local context window and stops a typo from
        # becoming an unbounded generation.
        "local_inference_max_tokens": (0, 10_000_000),
        # Apollo's per-goal token cap, from the module that holds goals to it.
        "apollo_goal_token_cap": _apollo_cap_range(),
        "code_assist_daily_token_cap": _code_assist_cap_range(),
        # `P16-19`. The exporter floors this itself; clamping here too keeps
        # the STORED value and the EFFECTIVE value the same number, so the
        # settings page never shows a `1` that is really a `10`.
        "otlp_interval_seconds": (10, 86400),
        # `H16`. Both feed a `while True` loop at startup. An hour of 25
        # makes `next_daily_run` compute a delay for a time that never
        # comes; a batch of 0 runs an audit that audits nothing, every
        # night, forever. Clamped here so the stored value and the
        # effective value are the same number.
        "skill_audit_hour": (0, 23),
        "skill_audit_batch": (1, 100),
        # `B2241`. Below 70 unrelated requests match; 100 is an exact copy only.
        "reasoning_cache_match_percent": (70, 100),
        "reasoning_cache_agreements": (1, 20),
        # `P14-07`. The two ceilings on document indexing, in MiB. `0` is a
        # real answer on both — no ceiling — so the floor of the range is 0
        # and not 1. The tops are sanity, not policy: a 4 GiB single file
        # and a 16 GiB in-memory index are past the point where the number
        # is a decision rather than a typo. Clamped here for the reason
        # stated above: `index_walk` falls back to the default on a value it
        # cannot use, and a stored number that is not the effective one is
        # the settings page lying about itself.
        "index_max_file_mb": (0, 4096),
        "index_budget_mb": (0, 16384),
        # `P15-08`. The floor under a schedulable task, in minutes. `0`
        # turns it off, which an operator whose tasks only touch their own
        # LAN is entitled to; a day is the top, because past that the floor
        # is not a floor, it is the schedule.
        "min_task_interval_minutes": (0, 1440),
        # `P24-10`. At least one agent run at a time, or the cap would be a
        # second *Pause all agents*; sixteen is past what one served model
        # answers without every run slowing the rest.
        "agents_max_concurrent": (1, 16),
        # `DR-3`. A paid research run's token cap for parallel researchers,
        # from the module that enforces it (`Law 7`); `0` is no cap.
        RESEARCH_PARALLEL_CAP_SETTING: RESEARCH_PARALLEL_CAP_RANGE,
        # Images of your own: Pantheon's cap on one image, in GiB, held under
        # the VM host's own ceiling (`workstation/protocol.py`), from which
        # the top is read rather than restated.
        "workstation_own_image_max_gib": _own_image_gib_range(),
        # `B2510`. The memory a local model server may fill, in GB: one is a
        # small model on a small card, and 4096 is past any one machine.
        "model_swap_memory_gb": (1, 4096),
        # `B1137`. The background inbox check, in minutes: `0` is off and a
        # day is the top, for the reason the line above gives.
        "email_inbox_check_minutes": (0, 1440),
        # `P22-07`. A workflow step's record cap and how long records are
        # kept, imported from the module that owns them (`Law 7`).
        NODE_RECORD_MAX_CHARS_SETTING: NODE_RECORD_MAX_CHARS_RANGE,
        NODE_RECORDS_DAYS_SETTING: NODE_RECORDS_DAYS_RANGE,
        # `P22-11` / `P22-12` / `P22-17`, the same way.
        FOREACH_MAX_ITEMS_SETTING: FOREACH_MAX_ITEMS_RANGE,
        WAIT_MAX_HOURS_SETTING: WAIT_MAX_HOURS_RANGE,
        # `B1857`. The most steps one workflow may hold.
        WORKFLOW_MAX_STEPS_SETTING: WORKFLOW_MAX_STEPS_RANGE,
        # `B1883`. What an AI step's model is shown of the values it reads.
        PROMPT_VALUES_MAX_CHARS_SETTING: PROMPT_VALUES_MAX_CHARS_RANGE,
        WORKFLOW_APPROVAL_TIMEOUT_SETTING: (
            MIN_APPROVAL_TTL_SECONDS, MAX_APPROVAL_TTL_SECONDS,
        ),
        # `B1861`. The trigger envelope's cap, from `src/event_bus.py`.
        TRIGGER_PAYLOAD_MAX_CHARS_SETTING: TRIGGER_PAYLOAD_MAX_CHARS_RANGE,
    }


def clamp_int_setting(key: str, value: Any, ranges: dict | None = None) -> Any:
    """`value` as a whole-number setting is stored: `int()` it, then hold it to
    the key's range in `int_setting_ranges()`. `B931`.

    A key with no range is returned unchanged. A value `int()` refuses raises
    `TypeError` / `ValueError`, and each door says that in its own words — the
    settings route as a 400, `manage_settings` as a reply. `ranges` lets a
    caller that validates many keys at once read the table once.
    """
    table = int_setting_ranges() if ranges is None else ranges
    if key not in table:
        return value
    if key in INT_SETTINGS_UNSET_BY_NULL and (
            value is None or (isinstance(value, str) and not value.strip())):
        return None   # `B1539`: unset, as it ships
    low, high = table[key]
    return max(low, min(int(value), high))


def clamp_limit_setting(key: str, value: Any) -> Any:
    """`value` as a nullable limit (`LIMIT_RANGES`) is stored. `B1027`.

    The settings route's rule for these keys, moved here so the agent's
    `manage_settings` reads it too (`clamp_int_setting`'s move, `B931`, for the
    sibling table): `None` or a blank string UNSETS the key — let the
    environment or the built-in default answer — a boolean is refused (`True`
    is an int in Python, and a cap of one byte or one request is not what
    anyone meant), and anything else is `int()`-ed and held to the key's
    range. Measured before, through the agent's door: `set
    chat_upload_max_bytes abc` stored `"abc"`, `set context_skill_index_chars 5`
    stored 5 under the floor of 200, `set upload_max_files_per_request -3`
    stored -3.

    A key not in `LIMIT_RANGES` is returned unchanged. A value that is not a
    whole number raises `ValueError` carrying the sentence each door shows —
    the route as a 400, `manage_settings` as its error.
    """
    if key not in LIMIT_RANGES:
        return value
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool):
        what = "seconds" if key.endswith("_seconds") else (
            "characters" if key.endswith("_chars") else "bytes, files or requests")
        raise ValueError(f"{key} must be a whole number of {what}, "
                         f"or null to use the default")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{key} must be an integer, or null to let the "
                         f"environment or the built-in default decide") from None
    low, high = LIMIT_RANGES[key]
    return max(low, min(number, high))


def without_retired_settings(settings: dict) -> dict:
    """Return a shallow copy suitable for generic settings interfaces."""
    if not isinstance(settings, dict):
        return {}
    return {
        key: value
        for key, value in settings.items()
        if key not in RETIRED_SETTING_KEYS
    }


def without_withheld_settings(settings: dict) -> dict:
    """`settings` less `WITHHELD_SETTING_KEYS` — the keys that never leave the
    server. The backup's view (`B958`): retired keys stay in a backup, which
    exists to restore what was there."""
    if not isinstance(settings, dict):
        return {}
    return {
        key: value
        for key, value in settings.items()
        if key not in WITHHELD_SETTING_KEYS
    }


def for_browser(settings: dict) -> dict:
    """What a settings answer may carry to a page: the generic view, less the
    keys that are written from a browser and never read back into one
    (`WITHHELD_SETTING_KEYS`, `P20-02`) and what belongs to one person's mail
    account (`PER_ACCOUNT_SETTING_KEYS`)."""
    return {key: value
            for key, value in without_withheld_settings(without_retired_settings(settings)).items()
            if key not in PER_ACCOUNT_SETTING_KEYS}

# `P2-18`. Every switch ships ON, and `deep_research` was the one that did not.
#
# **Flipped 2026-09-19, and it means something now that it did not mean when
# the row was written.** `P2-CORRECTED` measured the old default as costing
# nothing — the frontend hid the buttons and un-hid them one line later, and no
# server route read any flag — so `deep_research: False` was a label. `H05`
# then made all eight flags real in three layers: the agent's denylist
# (`tool_security.feature_disabled_tools` removes `trigger_research` and
# `manage_research`), the HTTP surface (`require_feature` as a router
# dependency), and the UI precedence fix. From that commit onward the shipped
# default genuinely took Deep Research away from every fresh install, and
# `tests/test_feature_flags_real.py` recorded it as *"the one flag that ships
# off"* without asking why.
#
# Nothing chose it. `DEFAULT_PRIVILEGES["can_use_research"]` is `True`
# (`core/auth.py`), so the product shipped a per-user privilege granting
# research to everybody and an instance flag taking it from everybody — and the
# instance flag won. `Law 16` is satisfied either way: `search_fallback_chain`
# ships `[]`, so a fresh install with no provider configured reaches nobody
# when this is on; what it reaches is the admin panel `P2-20` built, where an
# operator can switch it off on purpose.
DEFAULT_FEATURES = {
    "web_search": True,
    "web_fetch": True,
    "deep_research": True,
    "memory": True,
    "document_editor": True,
    "rag": True,
    "sensitive_filter": True,
    "gallery": True,
    # `B1488`, the owner's ruling: the eight Tools entries `B1191` gave a
    # person's switch get one for everyone too, on like the rest. What each
    # takes is `src/tool_privileges.py`'s (`TOOL_FEATURES`).
    "assistant": True,
    "calendar": True,
    "compare": True,
    "email": True,
    "notes": True,
    "tasks": True,
    "theme": True,
    "workbench": True,
}


# ── Settings (data/settings.json) ──

def load_settings() -> dict:
    """Load settings merged with defaults. Always returns a complete dict, and
    the caller owns it: assigning into it changes nothing anyone else reads
    until it is passed to `save_settings` (`B957`), which writes what the
    caller changed and nothing else."""
    return _as_read(_cached_settings())


def _as_read(merged: dict) -> dict:
    """The caller's own copy of what a store holds, with the store's
    own beside it, so the save can tell what the caller changed. The original
    is only ever replaced, never assigned into (`B957`), so it needs no copy."""
    from core.shared_store import Read
    owned = Read(_owned_copy(merged))
    owned.as_read = merged
    return owned


def _keeping_others_changes(store: Callable[[], str], read: Callable[[], dict]):
    """Around a save: one writer at a time, across threads and other
    copies on the same files, and only the keys the caller changed since its
    `load_*` go onto what the file holds now. Twenty callers write these two
    files with `s = load(); s[k] = v; save(s)`, some with an `await` or a model
    call between, and the later one used to put its whole older copy back over
    whatever had been saved meanwhile. A plain dict (no `load_*` behind it) is
    written as it is."""
    def around(save):
        @functools.wraps(save)
        def held(values: dict):
            from core.shared_store import holding, merged
            with holding(store()):
                as_read = getattr(values, "as_read", None)
                if as_read is not None:
                    _invalidate_caches()      # what the file says, not what it said
                    values = merged(as_read, values, read())
                return save(values)
        return held
    return around


def _read_aloud_as_it_was(saved: dict) -> bool:
    """`B1718`. Whether a settings file written before `tts_read_aloud`
    existed had the read-aloud button: a voice chosen and speech not switched
    off. The first save writes the answer down (`POST /api/auth/settings`
    writes the whole merged dict), so choosing a voice after that is not
    taken for asking for the button."""
    provider = str(saved.get("tts_provider") or "disabled")
    return saved.get("tts_enabled", True) is not False and provider != "disabled"


def _tts_provider_as_it_was(saved: dict) -> Optional[str]:
    """`B1728`. The voice a settings file written before "Automatic" means:
    "disabled" with speech left on is the old default written down by a save
    of the whole dict, never a choice (no page could choose a voice before
    `B1718`, and its "None" saves `tts_enabled: false`), so it reads as
    "auto". `None` when the file says what it means."""
    if saved.get("tts_provider") == "disabled" and saved.get("tts_enabled", True) is not False:
        return "auto"
    return None


def _cached_settings() -> dict:
    """The merged settings this process is serving — **never returned to a
    caller outside this module.** `load_settings` copies it; `get_setting`
    copies only the value it hands back. `B957`."""
    global _settings_cache
    now, saves = time.monotonic(), _saves
    if _settings_cache and (now - _settings_cache[0]) < _CACHE_TTL:
        return _settings_cache[1]
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if not isinstance(saved, dict):
            raise ValueError("settings must be an object")
        merged = {**DEFAULT_SETTINGS, **saved}
        if "tts_read_aloud" not in saved:
            merged["tts_read_aloud"] = _read_aloud_as_it_was(saved)
        if _tts_provider_as_it_was(saved):
            merged["tts_provider"] = _tts_provider_as_it_was(saved)
    except FileNotFoundError:
        merged = dict(DEFAULT_SETTINGS)
    except (PermissionError, json.JSONDecodeError, ValueError) as exc:
        # `P3-16`. The file is there and could not be read, which is a
        # different thing from "no settings have been saved yet" — and the
        # difference matters because nearly every writer in this codebase is
        # `s = load_settings(); s[key] = value; save_settings(s)`. Returning
        # defaults from here and letting that run persists the defaults over
        # the operator's real configuration, credentials included. Callers keep
        # working on defaults so the app stays up; `save_settings` refuses to
        # write while the file is in this state.
        #
        # Deliberately not cached. A two-second-old set of defaults that
        # outlives the operator's repair is exactly long enough for the next
        # save to find a readable file and write the defaults into it.
        logger.error(
            "settings.json exists but could not be read (%s: %s) — running on "
            "defaults, and saves are refused until it can be read",
            exc.__class__.__name__, exc,
        )
        return dict(DEFAULT_SETTINGS)
    if saves == _saves:
        _settings_cache = (now, merged)
    return merged


# `load_settings` as this module defined it. `_serving_settings` compares
# against it so a replaced loader is still the one every read goes through.
_LOAD_SETTINGS = load_settings


def _serving_settings() -> dict:
    """What a read is answered from, without copying it: the cache — or, when
    `load_settings` has been replaced, whatever the replacement returns.

    `load_settings` is the one door every settings read has gone through, and
    thirteen test files steer `get_setting` by replacing it (measured
    2026-10-01, `B957`). Reading the cache directly is what keeps
    `get_setting` cheap; honouring a replaced loader is what keeps that door
    the only one (`Law 7`). Callers outside this module never see this dict."""
    if load_settings is not _LOAD_SETTINGS:
        return load_settings()
    return _cached_settings()


@_keeping_others_changes(lambda: SETTINGS_FILE, lambda: _cached_settings())
def save_settings(settings: dict):
    """Persist settings to disk (atomic; see core.atomic_io).

    `preserve_unreadable`: this file holds credentials a person typed and is
    written by ~20 read-modify-write call sites. `P3-16`.
    """
    from core.atomic_io import atomic_write_json
    before = _stored(SETTINGS_FILE, DEFAULT_SETTINGS)
    atomic_write_json(SETTINGS_FILE, settings, indent=2, preserve_unreadable=True)
    _invalidate_caches()
    _note_change("settings", before, {**DEFAULT_SETTINGS, **settings})


def _stored(path: str, defaults: dict) -> dict | None:
    """`B2746`. What `path` holds now, over the defaults, for the audit row
    that says what a save changed; None when it cannot be read."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            saved = json.load(f)
        return {**defaults, **saved} if isinstance(saved, dict) else None
    except FileNotFoundError:
        return dict(defaults)
    except (OSError, ValueError):
        return None


def _note_change(store: str, before: dict | None, after: dict) -> None:
    """`B2746`. The one place settings and features are saved is the one place
    that says which of them changed and who did it (`src/settings_audit.py`)."""
    if before is None:
        return
    try:
        from src.settings_audit import note
        note(store, before, after)
    except Exception:  # noqa: BLE001 — the save is done; its record never undoes it
        logger.warning("a %s change was saved and not recorded", store, exc_info=True)


def get_setting(key: str, default: Any = None) -> Any:
    """Read a single setting value.

    The hot path: it reads the cache directly instead of copying the whole
    dict the way `load_settings` does, and copies only a dict or list value it
    returns, so a caller that appends to `get_setting("networks")` edits its
    own list and not the process's (`B957`). A scalar costs one `isinstance`.
    A missing key returns `default` itself — that object is the caller's."""
    settings = _serving_settings()
    if key not in settings:
        return default
    return _owned_copy(settings[key])


def setting_is_explicit(key: str, *, default: Any = _UNSET) -> bool:
    """True if ``key`` in the saved file is a deliberate operator choice.

    This is the two-signal version of the question `is_setting_overridden` and
    `context_budget.budget_is_explicit` each answer with one signal, and it
    exists because neither signal is sufficient on its own:

    * **Presence** alone is wrong *after* a save. `POST /api/auth/settings`
      does `current = load_settings()` — which merges `DEFAULT_SETTINGS` — and
      writes the whole dict back, so one admin save materialises **every**
      default into `settings.json`. Every key is then "present", including the
      ones nobody has ever looked at. (`H06` and this docstring both said
      "~200"; `B20` re-drove it on an empty data directory and counted 89 —
      the count that matters is `len(DEFAULT_SETTINGS)`, which a test now
      asserts rather than a comment claiming a number that rots.)
    * **Value** alone is wrong *before* a save. With no file at all,
      `get_setting(key, None)` still returns the shipped default, because the
      merge happens on every read. A caller comparing to the default cannot
      tell "no file" from "someone typed the default".

    Presence AND a non-default value is the honest answer: it is true only when
    the file says something, and says something other than what we ship.

    The cost is stated rather than hidden: **an operator who deliberately
    chooses the default value is indistinguishable from a materialised
    default**, and a lower layer will win. That is a property of storing
    settings as a flat merged dict, not of this function, and it is the same
    limit `agent_input_token_budget` documents in `DEFAULT_SETTINGS` ("to pin a
    budget near the default, use a nearby value"). It only bites when a lower
    layer is *also* configured — i.e. the operator set an env var and then
    picked the default in the UI — and in that case honouring the environment
    is the better of two guesses, because the environment is the only one of
    the two we know was typed on purpose.

    ``default`` may be passed for keys outside ``DEFAULT_SETTINGS``; otherwise
    the shipped default is used, and an unknown key with no default is never
    explicit.
    """
    if default is _UNSET:
        if key not in DEFAULT_SETTINGS:
            return False
        default = DEFAULT_SETTINGS[key]
    if not is_setting_overridden(key):
        return False
    return _serving_settings().get(key) != default


def env_backed(settings: dict, key: str, env_name: str, default: str = "") -> str:
    """A stored string, falling back to the environment when it is *blank*.

    `settings.get(key, os.environ.get(env, ""))` is the idiom this replaces and
    it does not do this: a dict default fires only on **absence**, and the UI
    writes `""` for a cleared field rather than dropping the key. One save of a
    blank box therefore masks the environment permanently, with no error and
    nothing in the settings file that looks wrong — the operator sees their own
    empty string.

    Blank means unset here. An operator who wants a credential *off* on a host
    whose environment still defines it should unset it in the environment,
    which is where it was set; the UI cannot unset a variable in the process
    environment and must not pretend it can.

    Takes the dict rather than reading it so the callers that parse
    `settings.json` themselves (contacts, email) can use the same rule as the
    ones going through `load_settings`.
    """
    import os
    stored = settings.get(key)
    if isinstance(stored, str) and stored.strip():
        return stored
    if not isinstance(stored, str) and stored not in (None, ""):
        # A non-string that is not empty (an int port, a bool) is a real value.
        return stored
    return os.environ.get(env_name) or default


_warned_stored_no: set[str] = set()


def _warn_stored_no_beats_env(key: str, env_name: str) -> None:
    """Say so, once, when a stored `False` is the reason an env var lost.

    `B90`'s `Law 1` cost, made visible rather than argued away. Before
    2026-09-15 these keys shipped `False`, so one admin save materialised a
    `False` that nobody chose, and the environment beat it. Now a stored `False`
    wins — which is the fix — but on an install carrying such a materialised
    `False` **and** a truthy variable, the behaviour changes at upgrade.

    That is exactly the pair this fires on, so it is silent on every install
    that is not affected. A migration would have been the alternative and there
    is no mechanism for one: `data/settings.json` carries no schema version, and
    a materialised `False` is byte-identical to a chosen one, so a rewrite would
    have had to guess at intent for the one case where intent is the question.
    Telling the operator which layer answered is the honest half of the
    `public_origin.source_of` answer `B90` weighed, kept where it costs nothing.
    """
    if key in _warned_stored_no:
        return
    from src.env_flags import env_truthy
    import os
    if env_truthy(os.environ.get(env_name)) is not True:
        return
    _warned_stored_no.add(key)
    logger.warning(
        "%s is set in the environment and %s is stored false in settings.json — "
        "the stored value wins (`B90`). Before 2026-09-15 the environment won "
        "here, including over a false nobody chose. To let %s decide again, "
        "remove %s from data/settings.json.",
        env_name, key, env_name, key,
    )


def env_backed_flag(settings: dict, key: str, env_name: str,
                    default: bool = False) -> bool:
    """`env_backed` for a boolean: stored choice → environment → default.

    `B90`. Three keys resolved as `bool(get_setting(K, False)) or <env truthy>`
    and an `or` is one-way: `metrics_enabled`, `searxng_widen_engines` and
    `allow_model_download` all stored `False` and all three measured effective
    `True` on a host whose environment set them. The operator's *off* was not
    overridden loudly — it was not read at all.

    `setting_is_explicit` is the wrong tool and that is not a defect in it: the
    stored `False` **was** the shipped default, so presence-and-a-non-default-
    value is correctly `False`. The fix had to be in the storage shape, and it
    is: those three keys now ship `None`. `env_backed` already resolves stored →
    environment → default in exactly the order the rest of this tree documents,
    and already returns a stored `False` in preference to the environment — this
    is that function with the one thing it cannot do, which is decide what an
    environment *string* means. `bool("false")` is `True`; the coercion belongs
    to `env_flags.env_truthy` and not to an eleventh inline spelling (`B91`).

    So this is not a third layering rule. It is `env_backed` plus the shared
    vocabulary, and the reason it is a function rather than two lines at each of
    its call sites is that two lines at each call site is how
    this row was written in the first place (`Law 13`).
    """
    return _resolve_env_backed_flag(settings, key, env_name, default)[0]


def _resolve_env_backed_flag(settings: dict, key: str, env_name: str,
                             default: bool) -> tuple[bool, str]:
    """The one resolution. Returns `(effective, source)`.

    Private because callers want one or the other and asking for both by name
    reads better at the call site; it is one function so the value and the
    story about the value can never disagree (`B95`).
    """
    from src.env_flags import env_flag, env_truthy
    stored = settings.get(key)
    if isinstance(stored, bool):
        # A stored bool is a typed choice out of `settings.json`. It outranks
        # the environment — the order every other layer pair in this tree
        # documents, and the one `env_backed` already implements for strings.
        if not stored:
            _warn_stored_no_beats_env(key, env_name)
        return stored, "settings"
    if stored is not None and not isinstance(stored, str):
        return bool(stored), "settings"
    # A string in a boolean slot is somebody hand-editing the file. Judge it by
    # the same vocabulary the environment is judged by rather than by
    # truthiness, or `"false"` reads as yes.
    answer = env_truthy(stored) if isinstance(stored, str) else None
    if answer is not None:
        return answer, "settings"
    import os
    if env_truthy(os.environ.get(env_name)) is not None:
        return env_flag(env_name, default), "environment"
    return env_flag(env_name, default), "default"


# The keys whose value is `stored choice → environment → default`, with the
# variable that answers for each and the shipped answer when nothing does.
#
# `B95`. A registry rather than three pairs of strings repeated at three call
# sites and then a fourth time in the panel: the panel has to enumerate them —
# it cannot ask "which settings are env-backed flags?" of a flat dict — and an
# enumeration that lives in JavaScript is the layering rule in a second place
# (`Law 13`). The three resolvers keep spelling their own key and variable at
# the call site, because a resolver that looked its own name up in a table
# would be harder to read than the pair it replaced; this table is checked
# against them by a test rather than by being their only source.
ENV_BACKED_FLAGS = {
    "allow_model_download": ("PANTHEON_ALLOW_MODEL_DOWNLOAD", False),
    "searxng_widen_engines": ("SEARXNG_WIDEN_ENGINES", False),
    "metrics_enabled": ("PANTHEON_METRICS_ENABLED", False),
}


def env_backed_flag_report(settings: dict | None = None) -> dict:
    """Every tri-state flag, with the layer that answered and what it answered.

    `B95`. One call for the whole panel, because three round trips to learn
    three answers to the same question is three chances to render half of them.
    `env_set` is reported separately from `source`: a host can define the
    variable and still be answered by `settings`, and an operator deciding
    whether to clear their stored choice needs to know what is underneath it.
    """
    import os
    if settings is None:
        settings = load_settings()
    out = {}
    for key, (env_name, default) in ENV_BACKED_FLAGS.items():
        effective, source = _resolve_env_backed_flag(settings, key, env_name, default)
        from src.env_flags import env_truthy
        raw = os.environ.get(env_name)
        out[key] = {
            "effective": effective,
            "source": source,
            "env_name": env_name,
            "env_set": env_truthy(raw) is not None,
            "env_says": env_truthy(raw),
            "default": default,
            "stored": settings.get(key),
        }
    return out


def is_setting_overridden(key: str) -> bool:
    """True if ``key`` is explicitly present in the saved settings file.

    ``load_settings`` merges DEFAULT_SETTINGS with the saved file, so a value
    equal to its default is indistinguishable from "never set" via get_setting.
    Callers that must distinguish an explicit user choice from a default read
    the raw saved file via this. (Note: a materialized default is also "present",
    so value-sensitive callers should compare against the default — see
    ``context_budget.budget_is_explicit``.)
    """
    try:
        with open(SETTINGS_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        return isinstance(saved, dict) and key in saved
    except (FileNotFoundError, json.JSONDecodeError):
        return False


# ── Layered numeric limits (`P12-01`) ──────────────────────────────────────
#
# **role profile → instance setting → env → built-in default.** That order is
# `P12-01`'s, and `FORBIDDEN.md` Part 2 restates it over the upload byte caps
# ("the environment variable is the *override*, not the place a new limit
# goes"). It already existed once, spelled out by hand in
# `src/task_scheduler.resolve_task_concurrency_cap` for a single key; this is
# that resolution lifted to where the settings store lives, so the second,
# third and eleventh limit extend one rule instead of copying it (`Law 14`).
#
# Three things are deliberate here and each cost something to learn:
#
# * **`setting_is_explicit`, never `get_setting(key) is not None`.** `H06`:
#   `load_settings` merges `DEFAULT_SETTINGS` on *every* read, so a truthy
#   shipped default makes every layer below it unreachable code. That is how
#   `PANTHEON_TASK_CONCURRENCY_CAP` never worked on any install.
# * **A limit key ships `None`.** `B90`, applied to integers: `None` is the
#   third value a flat merged dict needs to tell *unset* from *an operator
#   typed this*. It also keeps the env leg genuinely reachable, which is what
#   `.pantheon/check-env-declared.py` fails the build over.
# * **A value that will not parse falls through with a warning; it does not
#   raise.** These resolve per request. The import-time constants in
#   `src/upload_limits.py` still fail fast on a bad environment value, so a
#   broken env var stops the process at boot rather than at an upload — this
#   leg is what answers once the process is already up.
#
# `minimum` is a floor, not decoration: `FORBIDDEN.md` Part 2 lists the auth
# rate limiters as a control that never lifts, so the throttle keys resolve
# through here with `minimum=1` and there is no value meaning *off*.

# The role layer is a registered function rather than a body to be filled in.
# `P11-02` builds roles as named overlays on `DEFAULT_PRIVILEGES`; when it
# lands it calls `set_role_limit_provider` once at start-up and every limit in
# the product inherits the layer in that one edit. The alternative — adding the
# layer at each call site once roles exist — is the second scaffolding `Law 14`
# exists to prevent, and `P12-02` (limit profiles attached to roles) is the row
# that fills this in.
#
# A registry rather than a constant `None` because it is also how a test drives
# the layer: the layer being unreachable and the layer answering `None` are two
# different states, and only one of them can be verified.

RoleLimitProvider = Callable[[str, Any], Any]

_role_limit_provider: RoleLimitProvider | None = None


def set_role_limit_provider(provider: RoleLimitProvider | None) -> None:
    """Install the function that answers "what does this owner's role say?".

    Nothing installs one today, which is the honest state of the layer and is
    said out loud on the `P12` rows rather than left for a reader to discover:
    **every limit here is resolvable per role and no role can currently set
    one**, because there are no roles.
    """
    global _role_limit_provider
    _role_limit_provider = provider


def clear_role_limit_provider() -> None:
    """Remove the provider. Tests use this; so does a role system being torn
    down. It differs from `set_role_limit_provider(None)` only in saying what
    it means at the call site."""
    set_role_limit_provider(None)


def role_limit_provider() -> RoleLimitProvider | None:
    """The installed provider, or `None`."""
    return _role_limit_provider


def role_limit(key: str, owner: str | None = None) -> Any:
    """What this owner's role profile says about `key`, or `None`.

    Never raises: a role system that throws must not take an upload route or an
    approval card down with it. The layer below answers instead.

    `owner` is the authenticated username, the same argument `get_user_setting`
    takes, so the eventual lookup has what it needs without a signature change.
    """
    provider = _role_limit_provider
    if provider is None:
        return None
    try:
        return provider(str(key or ""), owner)
    except Exception as exc:
        logger.warning("role limit provider failed for %s: %s", key, exc)
        return None


def _coerce_limit(raw: Any, *, source: str, minimum: int,
                  maximum: int | None, label: str) -> tuple[int, bool] | None:
    """Parse one candidate into `(value, was_clamped)`.

    `None` means 'not set / unusable — try the next layer'.
    """
    if raw is None:
        return None
    if isinstance(raw, bool):
        # `True` is an int in Python and a byte cap of 1 is not what anyone
        # meant. Refuse rather than silently cap every upload at one byte.
        logger.warning("Ignoring %s %s %r — not an integer", source, label, raw)
        return None
    if isinstance(raw, str):
        raw = raw.strip()
        if not raw:
            return None
    try:
        value = int(raw)
    except (TypeError, ValueError):
        logger.warning("Ignoring %s %s %r — not an integer", source, label, raw)
        return None
    clamped = max(minimum, value if maximum is None else min(value, maximum))
    if clamped != value:
        logger.warning(
            "%s %d from %s clamped to %d (allowed %d..%s)",
            label, value, source, clamped, minimum,
            "unbounded" if maximum is None else maximum,
        )
    # The flag rather than only the number, because "30 because you asked for
    # 30" and "30 because you asked for 0 and the floor is 30" are two
    # different answers and an operator setting a limit is entitled to know
    # which one they got (`Law 10`).
    return clamped, clamped != value


def resolve_limit(key: str, default: int, *, env_name: str | None = None,
                  owner: str | None = None, minimum: int = 1,
                  maximum: int | None = None,
                  label: str | None = None) -> tuple[int, str]:
    """Return `(value, source)` for one numeric limit.

    `source` is `"role profile"`, `"instance setting"`, the environment
    variable's own name, or `"built-in default"` — the same four answers
    `resolve_task_concurrency_cap` has returned since `P6-08`, because a
    caller that has to translate between two vocabularies will eventually
    translate one of them wrong.

    `env_name` is optional. A limit with no environment variable is not an
    oversight: `events_retention_days`, `index_max_file_mb` and
    `min_task_interval_minutes` all ship settings-only on the reasoning in
    `DEFAULT_SETTINGS`, and a new variable is a new place the same number can
    be set (`Law 13`). Pass one only where the variable already exists and
    `Law 1` requires it to keep working.
    """
    value, source, _clamped = resolve_limit_detail(
        key, default, env_name=env_name, owner=owner, minimum=minimum,
        maximum=maximum, label=label)
    return value, source


def resolve_limit_detail(key: str, default: int, *,
                         env_name: str | None = None,
                         owner: str | None = None, minimum: int = 1,
                         maximum: int | None = None,
                         label: str | None = None) -> tuple[int, str, bool]:
    """`resolve_limit`, plus whether the answer was clamped to the bounds.

    One implementation, two arities. Most callers want the number and do not
    care that 0 became 1; the settings route and the approval store do care,
    because *"saved"* and *"saved as something else"* are different things to
    tell an operator. Splitting it into a second resolver would be the second
    form of one thing (`Law 14`), so the detail is the implementation and
    `resolve_limit` drops the third value.
    """
    import os
    label = label or key
    role = _coerce_limit(role_limit(key, owner), source="role profile",
                         minimum=minimum, maximum=maximum, label=label)
    if role is not None:
        return role[0], "role profile", role[1]

    try:
        if setting_is_explicit(key):
            stored = _coerce_limit(get_setting(key),
                                   source="instance setting", minimum=minimum,
                                   maximum=maximum, label=label)
            if stored is not None:
                return stored[0], "instance setting", stored[1]
    except Exception:
        logger.debug("%s: settings read failed", label, exc_info=True)

    if env_name:
        from_env = _coerce_limit(os.environ.get(env_name), source=env_name,
                                 minimum=minimum, maximum=maximum, label=label)
        if from_env is not None:
            return from_env[0], env_name, from_env[1]

    # The built-in default goes through the same bounds as every other layer.
    # It has never been out of them, and a default that silently sits below its
    # own floor is exactly the kind of thing this tracker finds two rows later.
    fallback = _coerce_limit(default, source="built-in default",
                             minimum=minimum, maximum=maximum, label=label)
    if fallback is None:
        raise ValueError(f"{key}: built-in default must be an integer")
    return fallback[0], "built-in default", fallback[1]


# Per-user settings (user prefs override the global admin default). Used for
# keys that a user is allowed to choose individually — currently the vision
# model + image-generation model. The owner argument is the authed username
# resolved by FastAPI deps; an empty/None owner falls through to the global.
_PER_USER_KEYS = {
    # `B1465`. `vision_model`, `vision_enabled`, `image_model`,
    # `image_gen_enabled` and `image_quality` were listed here too, and every
    # reader of them asks `get_setting` — the global value — so a per-user copy
    # could never take effect; nothing wrote one either. The vision fallback
    # chain IS resolved per person (`endpoint_resolver._resolve_fallback_candidates`).
    "vision_model_fallbacks",
    # Default chat endpoint / model — without per-user resolution every new
    # account inherited whatever the most-recent admin picked, which then
    # got injected into the chat composer on first open.
    "default_endpoint_id", "default_model",
    "utility_endpoint_id", "utility_model", "utility_model_fallbacks",
    "research_endpoint_id", "research_model",
    "research_light_endpoint_id", "research_light_model",   # `DR-5`
}


def get_user_setting(key: str, owner: str = "", default: Any = None) -> Any:
    """Resolve `key` from the caller's per-user prefs first, falling back to
    the global setting. Only the small whitelist in `_PER_USER_KEYS` is
    eligible — for any other key this is equivalent to `get_setting(key)`.

    Falls back gracefully if the prefs module can't be imported (cycle/early
    boot) — admin-global settings keep working.
    """
    if owner and key in _PER_USER_KEYS:
        try:
            from routes.prefs_routes import _load_for_user
            prefs = _load_for_user(owner) or {}
            if key in prefs and prefs[key] not in (None, ""):
                return prefs[key]
        except Exception:
            pass
    return get_setting(key, default)


def get_user_setting_pair(endpoint_key: str, model_key: str, owner: str = "",
                          settings: Optional[dict] = None) -> tuple:
    """`B1479`, `D-2026-10-25-04` §2. An `(endpoint_id, model)` pair, read
    from ONE layer: the person's own when they picked an endpoint, else the
    install's — the admin's Default, which is the platform's default.

    Never the person's endpoint with the install's model: `get_user_setting`
    answers key by key, and a pair assembled that way names a model the
    person's endpoint may not serve. One rule for every reader — the
    composer's `/api/models/default-chat` and `endpoint_resolver` alike
    (`Law 7`); the `share_defaults_with_users` switch, which only the composer
    asked, is retired.
    """
    if settings is None:
        settings = load_settings()
    if owner and endpoint_key in _PER_USER_KEYS:
        try:
            from routes.prefs_routes import _load_for_user
            prefs = _load_for_user(owner) or {}
            ep = str(prefs.get(endpoint_key) or "").strip()
            if ep:
                return ep, str(prefs.get(model_key) or "").strip()
        except Exception:
            pass
    return (str(settings.get(endpoint_key) or "").strip(),
            str(settings.get(model_key) or "").strip())


# ── Features (data/features.json) ──

def load_features() -> dict:
    """Load feature flags merged with defaults. The caller owns the dict it
    gets back — the same defect as `load_settings` had, on the same cache
    (`B957`): `POST /api/import` updates what this returns before it saves."""
    return _as_read(_cached_features())


def _cached_features() -> dict:
    """The merged feature flags; never returned outside this module (`B957`)."""
    global _features_cache
    now, saves = time.monotonic(), _saves
    if _features_cache and (now - _features_cache[0]) < _CACHE_TTL:
        return _features_cache[1]
    try:
        with open(FEATURES_FILE, "r", encoding="utf-8") as f:
            saved = json.load(f)
        if not isinstance(saved, dict):
            raise ValueError("features must be an object")
        merged = {**DEFAULT_FEATURES, **saved}
    except FileNotFoundError:
        merged = dict(DEFAULT_FEATURES)
    except (PermissionError, json.JSONDecodeError, ValueError) as exc:
        # `P3-16`, same reasoning as `load_settings`. An admin who has switched
        # features off has expressed something that defaults cannot reproduce,
        # and `H05` is this project's record of what happens when a feature the
        # admin disabled comes back on by itself.
        logger.error(
            "features.json exists but could not be read (%s: %s) — running on "
            "defaults, and saves are refused until it can be read",
            exc.__class__.__name__, exc,
        )
        return dict(DEFAULT_FEATURES)
    if saves == _saves:
        _features_cache = (now, merged)
    return merged


@_keeping_others_changes(lambda: FEATURES_FILE, lambda: _cached_features())
def save_features(features: dict):
    """Persist feature flags to disk (atomic). `preserve_unreadable`: `P3-16`."""
    from core.atomic_io import atomic_write_json
    before = _stored(FEATURES_FILE, DEFAULT_FEATURES)
    atomic_write_json(FEATURES_FILE, features, indent=2, preserve_unreadable=True)
    _invalidate_caches()
    _note_change("features", before, {**DEFAULT_FEATURES, **features})
