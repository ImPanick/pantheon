# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2944`. A reply being written when Pantheon is told to stop is kept as far
as it got.

`docker stop` (a restart, an update, `docker compose up -d` after a rebuild)
sends SIGTERM and kills ten seconds later. With a page connected the server
waited for that page's stream, which ends when the reply does, so a long reply
met the kill with only the question saved. With the page closed the server
stopped in a second and a half and saved nothing either.

The real server, started as the image starts it, stopped as Docker stops it.
"""
import json
import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from http.cookiejar import CookieJar
from pathlib import Path

import pytest

from tests.helpers.streaming_model import MODEL, StreamingModel

ROOT = Path(__file__).resolve().parents[1]
DOCKERS_OWN_WAIT = 10.0

pytestmark = pytest.mark.skipif(os.name == "nt", reason="SIGTERM is Docker's, on Linux")


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Served:
    def __init__(self, data, model_url, extra=()):
        self.data, self.port = data, _free_port()
        env = dict(os.environ, PANTHEON_DATA_DIR=str(data), APP_PORT=str(self.port),
                   PANTHEON_DISABLE_MCP="1", PANTHEON_LOCAL_MODEL_GATE="0",   # four at once
                   DATABASE_URL=f"sqlite:///{data / 'app.db'}")
        self.log = open(data / "app.log", "w", encoding="utf-8")
        self.proc = subprocess.Popen(
            [sys.executable, "-m", "uvicorn", "app:app", "--host", "127.0.0.1", "--port", str(self.port), *extra],
            cwd=ROOT, env=env, stdout=self.log, stderr=subprocess.STDOUT, start_new_session=True)
        self.http = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(CookieJar()))
        self.url = f"http://127.0.0.1:{self.port}"
        end = time.monotonic() + 120
        while True:
            assert self.proc.poll() is None, (data / "app.log").read_text()[-3000:]
            try:
                self.http.open(self.url + "/login", timeout=2)
                break
            except OSError:
                assert time.monotonic() < end, "the app did not answer"
                time.sleep(0.3)
        creds = {"username": "ada", "password": "a-long-password-1"}
        self.json("/api/auth/setup", creds)
        self.json("/api/auth/login", creds)
        self.endpoint = self.form("/api/model-endpoints", name="m", base_url=model_url, skip_probe="true")["id"]

    def json(self, path, body):
        req = urllib.request.Request(self.url + path, json.dumps(body).encode(),
                                     {"content-type": "application/json"})
        return json.load(self.http.open(req, timeout=30))

    def form(self, path, **fields):
        return json.load(self.open(path, **fields))

    def open(self, path, **fields):
        try:
            return self.http.open(self.url + path, urllib.parse.urlencode(fields).encode(), timeout=60)
        except urllib.error.HTTPError as e:
            raise AssertionError(f"{path}: {e.code} {e.read()[:500]}") from e

    def ask(self, mode):
        """Start a reply; the chat's id and its open stream, a few words in."""
        got = self.form("/api/session", name="t", endpoint_id=self.endpoint, model=MODEL, skip_validation="true")
        sid = got.get("id") or got.get("session_id")
        stream = self.open("/api/chat_stream", message="write a long story", session=sid, mode=mode)
        words = 0
        while words < 5:
            line = stream.readline()
            assert line, "the stream ended before the reply began"
            words += line.startswith(b'data: {"delta"')
        return sid, stream

    def docker_stop(self):
        """SIGTERM, then SIGKILL after Docker's own wait. Whether it was killed."""
        os.killpg(self.proc.pid, signal.SIGTERM)
        try:
            self.proc.wait(DOCKERS_OWN_WAIT)
            return False
        except subprocess.TimeoutExpired:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(10)
            return True

    def saved(self, sid):
        with sqlite3.connect(self.data / "app.db") as db:
            return db.execute("select role, content, metadata from chat_messages where session_id = ? "
                              "order by timestamp", (sid,)).fetchall()

    def end(self):
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGKILL)
            self.proc.wait(10)
        self.log.close()


@pytest.fixture
def world(tmp_path):
    started = []

    def _start(extra=(), **pace):
        model = StreamingModel(**pace)
        url = model.start()
        served = Served(tmp_path, url + "/v1", extra)
        started.append((model, served))
        return served
    yield _start
    for model, served in started:
        served.end()
        model.stop()


def test_a_long_reply_is_kept_as_far_as_it_got(world):
    s = world(tokens=4000, delay=0.05)
    chats = {}
    for mode in ("chat", "agent"):
        for page in ("open", "closed"):
            sid, stream = s.ask(mode)
            chats[mode, page] = sid, stream
            if page == "closed":
                stream.close()
    time.sleep(1.0)
    s.docker_stop()
    for how, (sid, _stream) in chats.items():
        rows = s.saved(sid)
        assert [r[0] for r in rows] == ["user", "assistant"], how
        assert len(rows[1][1]) > 100, how
        # "Stopped · Continue" under it, so it reads as cut short and not as done.
        assert json.loads(rows[1][2])["stopped"] is True, how


def test_a_reply_about_to_end_ends_and_the_server_stops_in_time(world):
    # The command the image runs, bound included.
    s = world(extra=("--timeout-graceful-shutdown", "10"), tokens=60, delay=0.05)
    sid, stream = s.ask("chat")
    assert s.docker_stop() is False, "stopped by itself, with the page still connected"
    [_q, (role, words, meta)] = s.saved(sid)
    assert role == "assistant" and not json.loads(meta or "{}").get("stopped")
    from tests.helpers.streaming_model import answer_words
    assert words.strip() == "".join(answer_words(60)).strip()


def test_what_stops_the_container_waits_longer_than_pantheon_needs():
    """The image's bound on open connections, then the shutdown behind it."""
    import yaml
    from src.task_scheduler import TaskScheduler
    cmd = next(json.loads(line[4:]) for line in (ROOT / "Dockerfile").read_text().splitlines()
               if line.startswith("CMD ["))
    bound = int(cmd[cmd.index("--timeout-graceful-shutdown") + 1])
    needs = bound + TaskScheduler.STOP_WAITS_SECONDS + 10
    for name in ("docker-compose.yml", "docker-compose.gpu-amd.yml", "docker-compose.gpu-nvidia.yml"):
        app = yaml.safe_load((ROOT / name).read_text())["services"]["pantheon"]
        assert int(str(app["stop_grace_period"]).rstrip("s")) >= needs, name
