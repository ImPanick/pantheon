# SPDX-License-Identifier: AGPL-3.0-or-later
"""A stand-in outside agent for `tests/test_an_outside_agent_asks_as_pantheon_does.py`.

It speaks the Agent Client Protocol on stdin and stdout, one JSON-RPC message
per line, as OpenCode or Claude Agent do, and does what each message says:

  write PATH TEXT      fs/write_text_file
  read PATH            fs/read_text_file
  edit PATH TEXT       session/request_permission (kind edit), then the write
  run COMMAND          session/request_permission (kind execute)

and says what came back, as an agent message, before it ends the turn.
"""
import json
import sys

_next = [1000]


def send(msg):
    msg["jsonrpc"] = "2.0"
    sys.stdout.write(json.dumps(msg) + "\n")
    sys.stdout.flush()


def ask(method, params):
    _next[0] += 1
    rid = _next[0]
    send({"id": rid, "method": method, "params": params})
    while True:
        line = sys.stdin.readline()
        if not line:
            sys.exit(0)
        msg = json.loads(line)
        if msg.get("id") == rid and "method" not in msg:
            return msg
        if msg.get("method") == "session/cancel":
            continue


def say(sid, text):
    send({"method": "session/update", "params": {"sessionId": sid, "update": {
        "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": text}}}})


OPTIONS = [{"optionId": "always", "name": "Always", "kind": "allow_always"},
           {"optionId": "once", "name": "Once", "kind": "allow_once"},
           {"optionId": "no", "name": "No", "kind": "reject_once"}]


def work(sid, text):
    verb, _, rest = text.partition(" ")
    if verb == "write":
        path, _, body = rest.partition(" ")
        got = ask("fs/write_text_file", {"sessionId": sid, "path": path, "content": body})
        say(sid, "wrote" if "error" not in got else "refused: " + got["error"]["message"])
    elif verb == "read":
        got = ask("fs/read_text_file", {"sessionId": sid, "path": rest})
        say(sid, "read: " + got["result"]["content"] if "result" in got
            else "refused: " + got["error"]["message"])
    elif verb == "edit":
        path, _, body = rest.partition(" ")
        got = ask("session/request_permission", {"sessionId": sid, "options": OPTIONS, "toolCall": {
            "toolCallId": "t1", "title": "Edit " + path, "kind": "edit",
            "locations": [{"path": path}]}})
        outcome = got["result"]["outcome"]
        say(sid, "permission: " + json.dumps(outcome))
        if outcome.get("optionId") in ("once", "always"):
            w = ask("fs/write_text_file", {"sessionId": sid, "path": path, "content": body})
            say(sid, "wrote" if "error" not in w else "refused: " + w["error"]["message"])
    elif verb == "run":
        got = ask("session/request_permission", {"sessionId": sid, "options": OPTIONS, "toolCall": {
            "toolCallId": "t2", "title": "Run " + rest, "kind": "execute",
            "rawInput": {"command": rest}}})
        say(sid, "permission: " + json.dumps(got["result"]["outcome"]))
    else:
        say(sid, "hello")


def main():
    for line in sys.stdin:
        msg = json.loads(line)
        method, rid = msg.get("method"), msg.get("id")
        p = msg.get("params") or {}
        if method == "initialize":
            send({"id": rid, "result": {"protocolVersion": 1, "agentCapabilities": {},
                                        "agentInfo": {"name": "fake", "version": "0.1"}}})
        elif method == "session/new":
            if sys.argv[1:] == ["needs-login"]:
                send({"id": rid, "error": {"code": -32000, "message": "Authentication required"}})
            else:
                send({"id": rid, "result": {"sessionId": "s-1"}})
        elif method == "session/prompt":
            work(p["sessionId"], p["prompt"][0]["text"])
            send({"id": rid, "result": {"stopReason": "end_turn"}})


if __name__ == "__main__":
    main()
