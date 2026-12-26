# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2741`: an API token has an end date.

A token worked until somebody remembered to revoke it. A new one lasts 90 days
unless its maker says 30, a year or no end; a paired phone and a metrics or
alerts sender get a year; an admin may set the longest any may last. Tokens
from before this have no date and go on working. The date is asked of the clock
on every request, the caller is told it ended rather than that it is unknown,
and the self check says so two weeks ahead.
"""
import json
from datetime import timedelta

import pytest

from core import api_tokens
from src.utc_clock import utcnow_naive
from tests.helpers.gated_app import gated_app_probe
from tests.helpers.sqlite_db import make_temp_sqlite


@pytest.fixture
def db(monkeypatch):
    import core.database as cdb
    SessionLocal, engine, _ = make_temp_sqlite(cdb.Base.metadata)
    monkeypatch.setattr(cdb, "SessionLocal", SessionLocal)
    session = SessionLocal()
    yield session
    session.close()
    engine.dispose()


def _days_left(row):
    return None if row.expires_at is None else round((row.expires_at - utcnow_naive()).total_seconds() / 86400)


@pytest.mark.parametrize("scopes, asked, lasts", [
    ("chat", None, 90), ("chat,todos:read", None, 90),
    ("metrics:read", None, 365), ("alerts:write", None, 365), ("chat,metrics:read", None, 90),
    ("chat", 30, 30), ("chat", 365, 365), ("chat", 0, None),
])
def test_how_long_a_new_one_lasts(db, scopes, asked, lasts):
    row, raw = api_tokens.mint_token(db, owner="ada", name="t", scopes=scopes, days=asked)
    assert _days_left(row) == lasts and raw.startswith("pan_")


def test_an_admins_longest_holds_every_new_one(db, monkeypatch):
    monkeypatch.setattr(api_tokens, "longest_token_days", lambda: 60)
    for asked, lasts in ((None, 60), (30, 30), (365, 60), (0, 60)):
        row, _ = api_tokens.mint_token(db, owner="ada", name="t", scopes="chat", days=asked)
        assert _days_left(row) == lasts
    with pytest.raises(ValueError):
        api_tokens.expiry_for(99999)


def test_the_phone_and_the_agents_own_tool_mint_with_a_date(db, monkeypatch):
    import asyncio

    from companion import pairing
    from core.database import ApiToken
    from src.agent_tools.admin_tools import do_manage_tokens
    pairing.mint_token("ada")
    said = asyncio.run(do_manage_tokens(json.dumps({"action": "create", "name": "script"}), owner="ada"))
    assert "until" in json.dumps(said)
    db.expire_all()
    assert sorted(_days_left(r) for r in db.query(ApiToken)) == [90, 365]


def test_a_database_from_before_this_gains_the_column_and_its_tokens_keep_no_date(tmp_path, monkeypatch):
    import sqlite3

    import core.database as cdb
    from sqlalchemy import create_engine
    path = tmp_path / "old.db"
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE api_tokens (id VARCHAR PRIMARY KEY, owner VARCHAR, name VARCHAR NOT NULL, "
                "token_hash VARCHAR NOT NULL, token_prefix VARCHAR NOT NULL, scopes VARCHAR NOT NULL DEFAULT 'chat', "
                "is_active BOOLEAN DEFAULT 1, last_used_at DATETIME, created_at DATETIME, updated_at DATETIME)")
    con.execute("INSERT INTO api_tokens (id, owner, name, token_hash, token_prefix) "
                "VALUES ('old1', 'ada', 'phone', 'h', 'pan_abcd')")
    con.commit()
    con.close()
    engine = create_engine(f"sqlite:///{path}")
    monkeypatch.setattr(cdb, "engine", engine)
    monkeypatch.setattr(cdb, "DATABASE_URL", f"sqlite:///{path}")
    cdb._migrate_add_api_token_scopes_column()
    cdb._migrate_add_api_token_scopes_column()   # twice is once
    con = sqlite3.connect(path)
    assert con.execute("SELECT name, expires_at FROM api_tokens").fetchall() == [("phone", None)]
    con.close()
    engine.dispose()


def test_a_postgres_from_before_this_gains_it_too():
    """There the model is compared with the tables (`_migrate_add_missing_columns`):
    a nullable column with no default is one it can add by itself."""
    from core.database import ApiToken
    col = ApiToken.__table__.c.expires_at
    assert col.nullable and col.server_default is None and col.default is None


def test_the_real_app_stops_at_the_date_says_so_and_can_be_given_longer(tmp_path):
    out = gated_app_probe(tmp_path, '''
        from datetime import timedelta
        from core.database import SessionLocal, ApiToken
        from src.utc_clock import utcnow_naive
        ada = client(ADMIN)
        make = lambda **f: ada.post("/api/tokens", data={"name": "t", "scopes": "chat", **f}).json()
        use = lambda raw: client(None).get("/api/companion/ping", headers={"Authorization": "Bearer " + raw})
        new, forever = make(), make(expires_in_days="0")
        RESULT["new"], RESULT["forever"] = bool(new["expires_at"]), forever["expires_at"]
        RESULT["silly"] = ada.post("/api/tokens", data={"name": "t", "expires_in_days": "-3"}).status_code
        RESULT["works"] = [use(new["token"]).status_code, use(forever["token"]).status_code]
        # The clock moves on; nothing tells the token map, which still holds the row.
        import core.api_tokens as at, src.utc_clock as clock
        real = clock.utcnow_naive
        clock.utcnow_naive = lambda: real() + timedelta(days=91)
        late = use(new["token"])
        RESULT["late"] = [late.status_code, late.json()["error"]]
        RESULT["unknown"] = use(new["token"][:-4] + "AAAA").json().get("error")
        RESULT["forever_late"] = use(forever["token"]).status_code
        listed = {t["id"]: t["expired"] for t in ada.get("/api/tokens").json()}
        RESULT["listed"] = [listed[new["id"]], listed[forever["id"]]]
        longer = ada.patch("/api/tokens/" + new["id"], json={"expires_in_days": 30}).json()
        RESULT["longer"] = [longer["expired"], use(new["token"]).status_code]
        RESULT["not_a_number"] = ada.patch("/api/tokens/" + new["id"], json={"expires_in_days": "soon"}).status_code
        RESULT["renamed_keeps_it"] = ada.patch("/api/tokens/" + new["id"], json={"name": "x"}).json()["expires_at"] == longer["expires_at"]
        RESULT["profiles"] = ada.get("/api/tokens/profiles").json()["days"]
    ''')
    assert out["new"] and out["forever"] is None and out["silly"] == 400
    assert out["works"] == [200, 200]
    assert out["late"][0] == 401 and "expired" in out["late"][1]
    assert "expired" not in (out["unknown"] or "")
    assert out["forever_late"] == 200 and out["listed"] == [True, False]
    assert out["longer"] == [False, 200] and out["not_a_number"] == 400 and out["renamed_keeps_it"]
    assert out["profiles"] == {"choices": [30, 90, 365, 0], "default": 90, "longest": 0}


def test_the_self_check_says_so_two_weeks_ahead_and_after(db):
    from src.self_checks import api_tokens_ending
    for name, days in (("later", 60), ("soon", 5), ("gone", 90), ("never", 0)):
        row, _ = api_tokens.mint_token(db, owner="ada", name=name, scopes="chat", days=days)
        if name == "gone":
            row.expires_at = utcnow_naive() - timedelta(days=1)
    db.commit()
    said = json.dumps(api_tokens_ending(), default=str)
    assert "soon" in said and "gone" in said and "later" not in said and "never" not in said
