#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in for an outside agent that works with its own tools, as Claude
Agent and Codex do (`tests/test_an_outside_agents_own_writes_are_reviewed.py`).

It speaks the Agent Client Protocol, but writes files itself and tells the
client only that a step finished. Each message is a JSON list of steps, done in
order:

  ["write", PATH, TEXT]   writes the file, says an edit step completed
  ["quiet", PATH, TEXT]   writes the file and says nothing at all
  ["client", PATH, TEXT]  asks the client to write it (`fs/write_text_file`)
  ["rm", PATH]            removes it, says a step completed
  ["wait", PATH]          waits until PATH exists
  ["die"]                 stops, as a crash does

The modes it offers and starts in are read from `acp-modes.json` beside it, and
every mode it is put in is written to `acp-mode-set` there.
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def send(msg):
    sys.stdout.write(json.dumps({"jsonrpc": "2.0", **msg}) + "\n")
    sys.stdout.flush()


def put(path, text):
    os.makedirs(os.path.dirname(os.path.join(os.getcwd(), path)), exist_ok=True)
    with open(path, "w") as f:
        f.write(text)


def update(sid, n, **what):
    send({"method": "session/update", "params": {"sessionId": sid, "update": {
        "toolCallId": f"t{n}", **what}}})


def work(sid, steps):
    for n, (verb, *rest) in enumerate(steps):
        if verb in ("write", "rm"):
            update(sid, n, sessionUpdate="tool_call", title=f"{verb} {rest[0]}", kind="edit", status="in_progress")
            put(*rest) if verb == "write" else os.remove(rest[0])
            update(sid, n, sessionUpdate="tool_call_update", status="completed")
        elif verb == "quiet":
            put(*rest)
        elif verb == "client":
            send({"id": 900 + n, "method": "fs/write_text_file", "params": {
                "sessionId": sid, "path": rest[0], "content": rest[1]}})
            sys.stdin.readline()
        elif verb == "wait":
            while not os.path.exists(rest[0]):
                time.sleep(0.02)
        elif verb == "die":
            os._exit(3)


def modes():
    try:
        with open(os.path.join(HERE, "acp-modes.json")) as f:
            return json.load(f)
    except OSError:
        return {}


def main():
    for line in iter(sys.stdin.readline, ""):
        msg = json.loads(line)
        method, rid, p = msg.get("method"), msg.get("id"), msg.get("params") or {}
        if method == "initialize":
            send({"id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {}}})
        elif method == "session/new":
            send({"id": rid, "result": {"sessionId": "s-1", **modes()}})
        elif method == "session/set_mode":
            with open(os.path.join(HERE, "acp-mode-set"), "a") as f:
                f.write(p["modeId"] + "\n")
            if modes().get("refuses"):
                send({"id": rid, "error": {"code": -32602, "message": "No."}})
            else:
                send({"id": rid, "result": {}})
        elif method == "session/prompt":
            work(p["sessionId"], json.loads(p["prompt"][0]["text"]))
            send({"id": rid, "result": {"stopReason": "end_turn"}})


if __name__ == "__main__":
    main()
