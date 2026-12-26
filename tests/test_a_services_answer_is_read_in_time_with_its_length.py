# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a service on the map answers is searched for secrets before it is shown
(`infra_request.redact`), in about as long as it is, whatever it says."""
import time

import pytest

from src import infra_request as R


@pytest.mark.parametrize("answer", ["PASS" * 50_000, "TOKEN_" * 30_000 + "=", "A" * 200_000])
def test_a_long_answer_is_read_in_a_moment(answer):
    began = time.perf_counter()
    R.redact(answer)
    assert time.perf_counter() - began < 1


@pytest.mark.parametrize("said,shown", [
    ("DB_PASSWORD=hunter2 HOME=/root", "DB_PASSWORD=•••• HOME=/root"), ("MY_API_KEY: abc,X=1", "MY_API_KEY: ••••,X=1"),
    ("AWS_SECRET_ACCESS_KEY=a/b+c", "AWS_SECRET_ACCESS_KEY=••••"), ("PRIVATEKEY=x PATH=/bin", "PRIVATEKEY=•••• PATH=/bin"),
    ("A=1 TOKEN=2", "A=1 TOKEN=••••"), ("PORT=80:TOKEN=2", "PORT=80:TOKEN=••••")])
def test_it_takes_out_what_it_did(said, shown):
    assert R.redact(said) == shown
