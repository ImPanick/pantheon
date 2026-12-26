# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2754`. The host-access tests skip on a CI runner (no sshd, no OpenSSL 3.5,
not root), and a skipped test is a green one. Inside the shipped image
`PANTHEON_REQUIRE_EVERY_TEST=1` makes a skip a failure, so the job that runs
them there cannot pass by running nothing."""
from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
CASES = {
    "a mark on the file": "import pytest\npytestmark = pytest.mark.skipif(True, reason='no sshd')\n"
                          "def test_it(): pass\n",
    "a call in a fixture": "import pytest\n@pytest.fixture\ndef host(): pytest.skip('no sshd')\n"
                           "def test_it(host): pass\n",
    "a module that skips itself": "import pytest\npytest.skip('no sshd', allow_module_level=True)\n",
}


def _run(source: str, tmp_path: Path, **env: str) -> subprocess.CompletedProcess:
    """This suite's own conftest hooks, loaded over one small file."""
    case = tmp_path / "test_case.py"
    case.write_text(source, encoding="utf-8")
    conftest = (ROOT / "tests/conftest.py").read_text(encoding="utf-8")
    hooks = conftest[conftest.index("_NO_SKIPS = "):]
    (tmp_path / "conftest.py").write_text("import os\nimport pytest as _pytest\n" + hooks, encoding="utf-8")
    clean = {k: v for k, v in os.environ.items() if k != "PANTHEON_REQUIRE_EVERY_TEST"}
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           "-c", os.devnull, "--rootdir", str(tmp_path), str(case)],
                          cwd=tmp_path, env={**clean, **env}, capture_output=True, text=True,
                          timeout=120)


@pytest.mark.parametrize("how", CASES)
def test_a_skip_is_a_failure_only_where_every_test_must_run(how, tmp_path):
    here = _run(CASES[how], tmp_path)
    assert here.returncode in (0, 5), here.stdout      # 5: nothing was collected
    assert "1 skipped" in here.stdout
    required = _run(CASES[how], tmp_path, PANTHEON_REQUIRE_EVERY_TEST="1")
    assert required.returncode not in (0, 5), required.stdout
    assert "no sshd" in required.stdout


def test_a_known_failure_is_still_one(tmp_path):
    source = "import pytest\n@pytest.mark.xfail\ndef test_it(): assert False\n"
    assert _run(source, tmp_path, PANTHEON_REQUIRE_EVERY_TEST="1").returncode == 0
