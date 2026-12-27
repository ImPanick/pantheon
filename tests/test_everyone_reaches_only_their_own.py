# SPDX-License-Identifier: AGPL-3.0-or-later
"""Every route, asked by one person for another's things.

Two members of the real app, each with a row in every table and something in
every store; one asks every route for the other's, whole and one value at a
time, and then the other's account ends and its name is given to somebody new.
Nothing of the first person's is shown or changed. `tests/helpers/two_people.py`
does it, from the app's own list of routes and tables, so a new one is held to
the same without being named here."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture(scope="module")
def found(tmp_path_factory):
    data = tmp_path_factory.mktemp("two_people") / "data"
    data.mkdir()
    env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
    env.update({"PANTHEON_DATA_DIR": str(data), "DATABASE_URL": f"sqlite:///{data / 'app.db'}",
                "CHROMADB_HOST": "127.0.0.1", "CHROMADB_PORT": "9", "CHROMADB_CONNECT_TIMEOUT": "0.01",
                "PANTHEON_DISABLE_MCP": "1", "PYTHON_DOTENV_DISABLED": "1", "PYTHONPATH": str(ROOT)})
    ran = subprocess.run([sys.executable, "-m", "tests.helpers.two_people"], cwd=ROOT, env=env,
                         capture_output=True, text=True, timeout=600, check=False)
    line = next((x for x in ran.stdout.splitlines() if x.startswith("RESULT=")), None)
    assert line, ran.stderr[-4000:]
    return json.loads(line.removeprefix("RESULT="))


def test_the_question_was_asked(found):
    assert found["unknown"] == [], "say in PATHS (tests/helpers/two_people.py) what each of these names"
    assert found["asked"] > 1200 and found["owner_reads"] > 90, found
    assert found["tools"] > 80, found["tools"]


def test_nothing_of_theirs_is_shown_to_somebody_else(found):
    assert found["shown"] == []


def test_nothing_of_theirs_is_answered_to_somebody_elses_agent(found):
    assert found["shown_by_a_tool"] == []


def test_two_people_asking_at_once_are_each_answered_their_own(found):
    assert found["both_at_once"] == []


def test_nothing_of_theirs_is_changed_by_somebody_else(found):
    assert found["changed"] == []


def test_the_next_account_of_their_name_finds_nothing_of_theirs(found):
    assert found["left"] == []
    assert found["next_of_that_name"] == []
