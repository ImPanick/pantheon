# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2514` — the Limits card's report (`P12-07`, re-opened).

`src/limit_panel.py` is what `GET /api/auth/settings/limit-sources` returns: one
row per `LIMIT_RANGES` key with the stored value, the effective value, the layer
that decided it, and the floor and ceiling. These tests ask it, and ask the
resolvers the enforcing code asks beside it, so a row that disagrees with what
the gate enforces fails here (`Law 20`: call the thing).
"""
import json
import re
from pathlib import Path

import pytest

import src.settings as S
import src.upload_limits as UL
from src.limit_panel import LIMIT_GROUPS, limit_label, limit_panel_report
from src.rate_limiter import RateLimiter

ROOT = Path(__file__).resolve().parent.parent
INDEX = ROOT / "static" / "index.html"


def _limiters():
    """The three the auth routes build, with the numbers they build them with."""
    return (
        RateLimiter(max_requests=15, window_seconds=60,
                    limit_key="auth_login_rate_limit",
                    window_key="auth_login_rate_window_seconds"),
        RateLimiter(max_requests=3, window_seconds=300,
                    limit_key="auth_signup_rate_limit",
                    window_key="auth_signup_rate_window_seconds"),
        RateLimiter(max_requests=3, window_seconds=300,
                    limit_key="auth_setup_rate_limit",
                    window_key="auth_setup_rate_window_seconds"),
    )


@pytest.fixture
def store(tmp_path, monkeypatch):
    """A settings file of our own — `tests/test_limits_are_policy.py`'s shape."""
    path = tmp_path / "settings.json"
    monkeypatch.setattr(S, "SETTINGS_FILE", str(path))

    def _store(**kw):
        path.write_text(json.dumps(kw), encoding="utf-8")
        S._invalidate_caches()

    _store()
    for env_name, _default in UL.BYTE_LIMITS.values():
        monkeypatch.delenv(env_name, raising=False)
    monkeypatch.delenv("PANTHEON_BACKUP_IMPORT_MAX_BYTES", raising=False)
    monkeypatch.delenv("PANTHEON_TTS_CACHE_MAX_BYTES", raising=False)
    yield _store
    S._invalidate_caches()


def _rows(**kw):
    return {r["key"]: r for r in limit_panel_report(auth_limiters=_limiters(), **kw)["rows"]}


# ── the shape ──────────────────────────────────────────────────────────────

def test_every_limit_key_is_one_row_with_the_servers_own_bounds(store):
    report = limit_panel_report(auth_limiters=_limiters())
    keys = [r["key"] for r in report["rows"]]
    assert sorted(keys) == sorted(S.LIMIT_RANGES), "a LIMIT_RANGES key is missing or extra"
    assert len(keys) == len(set(keys)), "a key has two rows, so two controls"
    assert [g["id"] for g in report["groups"]] == list(LIMIT_GROUPS)
    for row in report["rows"]:
        low, high = S.LIMIT_RANGES[row["key"]]
        assert (row["min"], row["max"]) == (low, high), row["key"]
        assert row["min"] >= 1, f"{row['key']} could reach 0"
        assert row["unit"] in {"bytes", "chars", "count", "seconds"}
        assert row["group"] in LIMIT_GROUPS
        assert row["label"] and row["label"] != row["key"], row["key"]
        assert row["error"] is None, (row["key"], row["error"])
        assert low <= row["effective"] <= high, row["key"]
        assert row["default"] is not None, row["key"]


def test_units_and_groups_read_one_way():
    report = limit_panel_report(auth_limiters=_limiters())
    by = {r["key"]: r for r in report["rows"]}
    for key, row in by.items():
        if key.endswith("_bytes"):
            assert (row["unit"], row["group"]) == ("bytes", "uploads"), key
        elif key.endswith("_chars"):
            assert (row["unit"], row["group"]) == ("chars", "message"), key
        elif key.endswith("_seconds"):
            assert row["unit"] == "seconds", key
    # Shown together, because a files-per-request above the rate limit 429s
    # part-way through a batch (`P12-02`).
    pace = [r["key"] for r in report["rows"] if r["group"] == "upload_pace"]
    assert pace == ["upload_rate_limit", "upload_rate_window_seconds",
                    "upload_max_files_per_request"]


# ── the source of each number ──────────────────────────────────────────────

def test_with_nothing_configured_every_row_is_its_built_in_default(store):
    rows = _rows()
    for key, row in rows.items():
        assert row["stored"] is None, key
        assert row["source"] == "default", (key, row["source"])
    assert rows["chat_upload_max_bytes"]["effective"] == UL.BYTE_LIMITS["chat_upload_max_bytes"][1]
    assert rows["backup_import_max_bytes"]["effective"] == UL.DEFAULT_BACKUP_IMPORT_MAX_BYTES
    assert rows["tts_cache_max_bytes"]["effective"] == UL.DEFAULT_TTS_CACHE_MAX_BYTES
    assert rows["upload_rate_limit"]["effective"] == UL.DEFAULT_UPLOAD_RATE_LIMIT
    assert rows["upload_max_files_per_request"]["effective"] == UL.DEFAULT_MAX_FILES_PER_REQUEST
    assert rows["auth_login_rate_limit"]["effective"] == 15
    assert rows["auth_signup_rate_window_seconds"]["effective"] == 300


def test_a_stored_setting_is_reported_as_the_setting(store):
    store(gallery_upload_max_bytes=7 * 1024 * 1024, auth_login_rate_limit=40,
          upload_max_files_per_request=12, context_skill_body_chars=9000,
          upload_rate_window_seconds=90)
    rows = _rows()
    for key, value in (("gallery_upload_max_bytes", 7 * 1024 * 1024),
                       ("auth_login_rate_limit", 40),
                       ("upload_max_files_per_request", 12),
                       ("context_skill_body_chars", 9000),
                       ("upload_rate_window_seconds", 90)):
        assert rows[key]["stored"] == value, key
        assert rows[key]["effective"] == value, key
        assert rows[key]["source"] == "setting", key
    # And it is the number the enforcing code uses.
    assert UL.resolve_byte_limit("gallery_upload_max_bytes") == 7 * 1024 * 1024
    assert _limiters()[0].effective() == (40, 60)


def test_an_environment_variable_is_named(store, monkeypatch):
    monkeypatch.setenv("PANTHEON_CHAT_UPLOAD_MAX_BYTES", str(50 * 1024 * 1024))
    monkeypatch.setenv("PANTHEON_BACKUP_IMPORT_MAX_BYTES", str(30 * 1024 * 1024))
    rows = _rows()
    chat = rows["chat_upload_max_bytes"]
    assert (chat["effective"], chat["source"], chat["env_name"], chat["env_set"]) == (
        50 * 1024 * 1024, "env", "PANTHEON_CHAT_UPLOAD_MAX_BYTES", True)
    assert rows["backup_import_max_bytes"]["source"] == "env"
    assert rows["backup_import_max_bytes"]["effective"] == 30 * 1024 * 1024
    # A stored value beats the variable, and the row still says it is set.
    store(chat_upload_max_bytes=5 * 1024 * 1024)
    chat = _rows()["chat_upload_max_bytes"]
    assert (chat["effective"], chat["source"], chat["env_set"]) == (5 * 1024 * 1024, "setting", True)


def test_settings_only_keys_have_no_variable(store):
    rows = _rows()
    for key in ("upload_rate_limit", "upload_max_files_per_request",
                "auth_login_rate_limit", "context_attachment_total_chars"):
        assert rows[key]["env_name"] is None, key
        assert rows[key]["env_set"] is False, key


def test_a_per_file_budget_cut_to_the_message_total_says_so(store):
    store(context_attachment_total_chars=5000)
    rows = _rows()
    text = rows["context_text_file_chars"]
    assert text["effective"] == 5000
    assert text["held_to"] == "context_attachment_total_chars"
    assert rows["context_skill_index_chars"]["held_to"] is None


def test_a_bad_variable_is_reported_on_its_row_and_not_the_whole_card(store, monkeypatch):
    """The byte caps' env leg raises on a value that will not parse, by
    contract (`read_byte_limit_env`). One such value must not blank the card."""
    monkeypatch.setenv("PANTHEON_GALLERY_UPLOAD_MAX_BYTES", "lots")
    rows = _rows()
    bad = rows["gallery_upload_max_bytes"]
    assert bad["error"] and "PANTHEON_GALLERY_UPLOAD_MAX_BYTES" in bad["error"]
    assert bad["effective"] is None
    assert bad["source"] == "env"
    assert rows["chat_upload_max_bytes"]["error"] is None
    assert rows["auth_login_rate_limit"]["effective"] == 15


def test_the_tts_cache_says_it_kept_its_default(store, monkeypatch):
    """`B63`: the speech service keeps running on its default when its variable
    will not parse, so the row reports that number and the reason."""
    monkeypatch.setenv("PANTHEON_TTS_CACHE_MAX_BYTES", "lots")
    row = _rows()["tts_cache_max_bytes"]
    assert row["error"] and row["effective"] == UL.DEFAULT_TTS_CACHE_MAX_BYTES
    assert row["source"] == "default"


def test_a_sign_in_row_without_its_limiter_says_so(store):
    rows = {r["key"]: r for r in limit_panel_report()["rows"]}
    assert rows["auth_login_rate_limit"]["effective"] is None
    assert rows["auth_login_rate_limit"]["error"]
    assert rows["chat_upload_max_bytes"]["error"] is None


# ── RateLimiter.effective_detail ───────────────────────────────────────────

def test_effective_detail_is_what_effective_enforces(store):
    login = _limiters()[0]
    detail = login.effective_detail()
    assert (detail["max_requests"]["value"], detail["window_seconds"]["value"]) == login.effective()
    assert detail["max_requests"]["source"] == "built-in default"
    assert detail["max_requests"]["default"] == 15

    store(auth_login_rate_limit=7, auth_login_rate_window_seconds=999_999)
    detail = login.effective_detail()
    assert login.effective() == (7, 86_400)
    assert detail["max_requests"] == {"value": 7, "source": "instance setting",
                                      "clamped": False, "key": "auth_login_rate_limit",
                                      "default": 15}
    assert detail["window_seconds"]["value"] == 86_400
    assert detail["window_seconds"]["clamped"] is True


def test_a_limiter_with_no_keys_reports_its_constructor_numbers():
    plain = RateLimiter(max_requests=5, window_seconds=30)
    assert plain.effective() == (5, 30)
    detail = plain.effective_detail()
    assert detail["max_requests"]["source"] == "built-in default"
    assert detail["window_seconds"]["key"] is None


def test_the_bounds_the_limiter_holds_are_the_settings_routes(store):
    for limiter in _limiters():
        assert RateLimiter.MAX_REQUESTS_BOUNDS == S.LIMIT_RANGES[limiter.limit_key]
        assert RateLimiter.WINDOW_SECONDS_BOUNDS == S.LIMIT_RANGES[limiter.window_key]


# ── the upload pace resolves once ──────────────────────────────────────────

def test_the_upload_pace_row_is_the_handlers_answer(store):
    from src.upload_handler import UploadHandler

    handler = UploadHandler.__new__(UploadHandler)
    handler.upload_rate_limit = UL.DEFAULT_UPLOAD_RATE_LIMIT
    handler.upload_rate_window = UL.DEFAULT_UPLOAD_RATE_WINDOW_SECONDS
    rows = _rows()
    assert rows["upload_rate_limit"]["effective"] == handler.effective_upload_rate_limit()
    assert rows["upload_rate_window_seconds"]["effective"] == handler.effective_upload_rate_window()
    store(upload_rate_limit=500_000, upload_rate_window_seconds=120)
    rows = _rows()
    assert handler.effective_upload_rate_limit() == 100_000 == rows["upload_rate_limit"]["effective"]
    assert handler.effective_upload_rate_window() == 120 == rows["upload_rate_window_seconds"]["effective"]


# ── the markup the agent's refusal points at ───────────────────────────────

def test_the_sign_in_controls_in_the_markup_carry_the_reports_words():
    """The six sign-in rows are written in `static/index.html` (the agent's
    refusal names them by id), so their labels are a copy — held to the
    report's here, and to `_SELF_RESTRAINT_WHERE` by
    `tests/test_agent_cannot_loosen_its_own_gates.py`."""
    from src.agent_tools import admin_tools

    html = INDEX.read_text(encoding="utf-8")
    for key in (k for k in S.LIMIT_RANGES if k.startswith("auth_")):
        m = re.search(r'<label[^>]*for="set-limit-%s"[^>]*>([^<]*)</label>' % key, html)
        assert m, f"no label for #set-limit-{key}"
        assert m.group(1).strip() == limit_label(key), key
        assert admin_tools._SELF_RESTRAINT_WHERE[key] == ("System", limit_label(key), f"set-limit-{key}")
    assert html.count('id="settings-limits-rows"') == 1
