#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""`code-ide` P20 (`B2434`). Pantheon's Code page for an MCP client that only
starts programs (stdio): each line it writes is posted to Pantheon's MCP
server, and each answer is written back as a line.

Python's standard library only, so it runs wherever Python 3.9+ does, Windows
included, with nothing to install:

    python pantheon_mcp_bridge.py --url http://pantheon.local:8000

The token is read from the environment (`PANTHEON_TOKEN`), never from the
command line, so it is not in the process list. `--insecure` is not offered:
point it at an `https://` Pantheon with a certificate the machine trusts, or
at `http://` on your own network.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request

PATH = "/api/mcp/code"
TIMEOUT_S = 600


def _post(url: str, token: str, line: str):
    req = urllib.request.Request(url, data=line.encode("utf-8"), method="POST", headers={
        "Content-Type": "application/json", "Accept": "application/json, text/event-stream",
        "Authorization": f"Bearer {token}", "User-Agent": "pantheon-mcp-bridge"})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT_S) as resp:
            body = resp.read().decode("utf-8")
            return resp.status, body
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace")


def _fail(message_id, text: str) -> str:
    return json.dumps({"jsonrpc": "2.0", "id": message_id,
                       "error": {"code": -32000, "message": text}})


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Pantheon's Code page over MCP stdio.")
    ap.add_argument("--url", default=os.environ.get("PANTHEON_URL", "http://localhost:8000"),
                    help="Pantheon's address (or PANTHEON_URL).")
    args = ap.parse_args(argv)
    token = os.environ.get("PANTHEON_TOKEN", "").strip()
    if not token:
        print("Set PANTHEON_TOKEN to an API token with the code_ide profile.", file=sys.stderr)
        return 2
    url = args.url.rstrip("/") + PATH
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg_id = json.loads(line).get("id")
        except (ValueError, AttributeError):
            msg_id = None
        try:
            status, body = _post(url, token, line)
        except OSError as e:
            if msg_id is not None:
                print(_fail(msg_id, f"Pantheon at {args.url} did not answer: {e}"), flush=True)
            continue
        if status == 202 or not body.strip():
            continue
        if status >= 400 and not body.lstrip().startswith("{"):
            if msg_id is not None:
                print(_fail(msg_id, f"Pantheon answered {status}: {body[:300]}"), flush=True)
            continue
        try:
            answer = json.loads(body)
        except ValueError:
            if msg_id is not None:
                print(_fail(msg_id, f"Pantheon answered {status} with something that is not JSON."),
                      flush=True)
            continue
        if isinstance(answer, dict) and "jsonrpc" not in answer and msg_id is not None:
            answer = json.loads(_fail(msg_id, str(answer.get("detail") or answer.get("error")
                                                  or f"Pantheon answered {status}.")))
        for one in (answer if isinstance(answer, list) else [answer]):
            print(json.dumps(one), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
