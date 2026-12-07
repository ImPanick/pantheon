# SPDX-License-Identifier: AGPL-3.0-or-later
"""Issue #1170 — the agent input-token budget adapts to the model context window.

Pins the pure budget computation and the explicit-override detection.
"""

import json

from src.context_budget import (
    compute_input_token_budget, DEFAULT_HARD_MAX, LEGACY_DEFAULT_HARD_MAX,
    agent_input_budget, hard_max_is_explicit,
)


def test_default_scales_to_context_window():
    # Not explicit, big window -> ~85% of the window (the old code capped at 6000).
    assert compute_input_token_budget(6000, 128000, explicit=False) == int(128000 * 0.85)


def test_default_follows_huge_windows_with_no_ceiling():
    # 2026-12-06: a 1M-context model was held to 200K by default. With no
    # ceiling set the budget is the window's 85%, for any size of window.
    assert DEFAULT_HARD_MAX == 0
    assert compute_input_token_budget(6000, 1_000_000, explicit=False) == 850_000
    assert compute_input_token_budget(6000, 2_000_000, explicit=False) == 1_700_000
    assert compute_input_token_budget(6000, 1_000_000, explicit=False, hard_max=0) == 850_000


def test_explicit_budget_is_honoured():
    # User explicitly chose 6000 -> keep it even on a 128K model.
    assert compute_input_token_budget(6000, 128000, explicit=True) == 6000
    # A larger explicit budget is honoured too, clamped to the window.
    assert compute_input_token_budget(50000, 128000, explicit=True) == 50000


def test_explicit_budget_clamped_to_window():
    assert compute_input_token_budget(200000, 32000, explicit=True) == 32000


def test_unknown_window_falls_back_to_configured():
    assert compute_input_token_budget(6000, 0, explicit=False) == 6000
    assert compute_input_token_budget(0, 0, explicit=False) == 6000  # default


def test_invalid_numeric_inputs_fall_back_cleanly():
    assert compute_input_token_budget("bad", "also bad", explicit=False) == 6000
    assert compute_input_token_budget("bad", 128000, explicit=True) == int(128000 * 0.85)


def test_is_setting_overridden_reads_raw_saved_file(tmp_path, monkeypatch):
    import src.settings as settings

    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"agent_input_token_budget": 12000}), encoding="utf-8")
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(f))
    assert settings.is_setting_overridden("agent_input_token_budget") is True
    assert settings.is_setting_overridden("some_unset_key") is False

    f.write_text(json.dumps({}), encoding="utf-8")
    assert settings.is_setting_overridden("agent_input_token_budget") is False


# ---------------------------------------------------------------------------
# Configurable hard_max — the ceiling on the auto-derived path is a setting
# (`agent_input_token_hard_max`), not a hidden constant. History: a reviewer
# required it on #1190, the merged #1230 shipped without it, and #1273 added it.
# This test pins the function-level override (the `hard_max` parameter); without
# a raisable ceiling, admins on 1M+ context APIs would be stuck at the 200K default.
# Since 2026-12-06 the default is no ceiling (0) and a set ceiling still holds.
# ---------------------------------------------------------------------------

def test_custom_hard_max_caps_the_auto_branch_when_set():
    """A caller-supplied hard_max holds the auto-derived budget under it."""
    assert compute_input_token_budget(6000, 1_000_000, explicit=False, hard_max=200_000) == 200_000
    # A ceiling above the window's share changes nothing: 1M ctx -> 850K.
    assert compute_input_token_budget(6000, 1_000_000, explicit=False, hard_max=900_000) == int(1_000_000 * 0.85)


def test_custom_hard_max_lowers_default_for_cost_paranoid_setups():
    """A lower ceiling caps the auto-derived budget below the default."""
    # 128K ctx, no ceiling -> 85% of 128K = 108800
    assert compute_input_token_budget(6000, 128_000, explicit=False) == int(128_000 * 0.85)
    # Same ctx, ceiling lowered to 50K -> capped at 50K instead
    assert compute_input_token_budget(6000, 128_000, explicit=False, hard_max=50_000) == 50_000


def test_hard_max_has_no_effect_on_explicit_branch():
    """When the user set an explicit budget, hard_max must not silently cap it."""
    # User chose 900K explicitly; ctx is 1M; ceiling is 100K — user's choice wins.
    assert compute_input_token_budget(900_000, 1_000_000, explicit=True, hard_max=100_000) == 900_000


def test_default_settings_registers_hard_max_key():
    """Required so /api/auth/settings and manage_settings can persist the key."""
    from src.settings import DEFAULT_SETTINGS
    assert "agent_input_token_hard_max" in DEFAULT_SETTINGS
    assert DEFAULT_SETTINGS["agent_input_token_hard_max"] == DEFAULT_HARD_MAX


def test_alias_map_registers_friendly_names():
    """`manage_settings` should accept 'hard max' and friends.

    `B897` moved the alias map out of `do_manage_settings` into
    `src/settings_requests.py`, where the approval gate reads it too, so this
    asks the resolver both of them use instead of reading a source file."""
    from src.settings_requests import resolve_setting_key
    for alias in ("hard max", "token budget cap", "input budget cap", "Hard Max"):
        assert resolve_setting_key(alias) == "agent_input_token_hard_max", alias


def test_agent_loop_reads_hard_max_setting(tmp_path, monkeypatch):
    """End-to-end: a saved settings.json value for agent_input_token_hard_max
    must reach compute_input_token_budget on the real agent_loop call path."""
    import src.settings as settings
    # Point SETTINGS_FILE at a temp file with our override.
    f = tmp_path / "settings.json"
    f.write_text(json.dumps({"agent_input_token_hard_max": 750_000}), encoding="utf-8")
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(f))
    monkeypatch.setattr(settings, "_settings_cache", None)
    # Read via the same import path the agent loop uses.
    assert settings.get_setting("agent_input_token_hard_max", DEFAULT_HARD_MAX) == 750_000

    # Malformed value is read as no ceiling (`hard_max_is_explicit`).
    f.write_text(json.dumps({"agent_input_token_hard_max": "huge"}), encoding="utf-8")
    monkeypatch.setattr(settings, "_settings_cache", None)
    raw = settings.get_setting("agent_input_token_hard_max", DEFAULT_HARD_MAX)
    assert hard_max_is_explicit(raw) is False


# ---------------------------------------------------------------------------
# 2026-12-06. "When running a model with 1M it ... should scale with the
# context instead of hard capping at 200k." The panel read "~10.9K / 200K
# tokens · The agent keeps 200K of the model's 1M" on a proven 1M window.
# `agent_input_budget` is the one computation the loop trims to and the panel
# draws, so these drive it with the setting as an install actually stores it.
# ---------------------------------------------------------------------------

def _budget_with(monkeypatch, hard_max, window):
    import src.context_budget as cb
    from types import SimpleNamespace
    monkeypatch.setattr(cb, "resolve_agent_input_budget_setting",
                        lambda owner=None: SimpleNamespace(value=6000))
    stored = {} if hard_max is None else {"agent_input_token_hard_max": hard_max}
    return agent_input_budget(window, lambda k, d=None: stored.get(k, d))


def test_a_1m_window_is_not_held_to_200k(monkeypatch):
    # Before: 200,000. After: the window's 85%.
    assert _budget_with(monkeypatch, None, 1_000_000) == 850_000
    assert _budget_with(monkeypatch, 0, 1_000_000) == 850_000


def test_the_stored_old_default_reads_as_unset(monkeypatch):
    # Every settings save wrote 200,000 into settings.json; it is not a choice.
    assert hard_max_is_explicit(LEGACY_DEFAULT_HARD_MAX) is False
    assert _budget_with(monkeypatch, LEGACY_DEFAULT_HARD_MAX, 1_000_000) == 850_000


def test_a_ceiling_somebody_set_still_holds(monkeypatch):
    assert hard_max_is_explicit(199_999) is True
    assert _budget_with(monkeypatch, 199_999, 1_000_000) == 199_999
    assert _budget_with(monkeypatch, 500_000, 1_000_000) == 500_000
    # Under the window's share the ceiling changes nothing.
    assert _budget_with(monkeypatch, 500_000, 128_000) == int(128_000 * 0.85)


def test_an_unknown_window_still_keeps_the_conservative_6000(monkeypatch):
    assert _budget_with(monkeypatch, None, 0) == 6000
