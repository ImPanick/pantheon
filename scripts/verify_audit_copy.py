#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Check a copy of the audit trail kept outside Pantheon, and Pantheon
against it (`B2747`).

    python scripts/verify_audit_copy.py copy.jsonl
    docker compose exec -T pantheon python scripts/verify_audit_copy.py - --against-this-install < copy.jsonl

`copy.jsonl` is what your SIEM or log server received: one record a line, as
Pantheon sent it (Settings, Audit trail). A syslog line that has the JSON
record in it works as it is.

The first form needs nothing but the copy. It works out every row's hash
again and follows each trail from row to row, so a row edited in the copy, or
missing from the middle of it, is named.

The second also compares it with this install's own database: a row whose hash
differs there, or that is gone though a later one is still kept, was changed
here after it was sent. That is what an outside copy is for. Someone who can
write the whole database can make its own chain check out again; they cannot
change what already left.

Ends with 0 when everything holds and 1 when something does not.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from typing import Any, Dict, Iterable, List

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def read(lines: Iterable[str]) -> List[Dict[str, Any]]:
    """The records in `lines`, each once, by trail and in the order written."""
    found: Dict[Any, Dict[str, Any]] = {}
    for n, line in enumerate(lines, 1):
        start = line.find("{")
        if start < 0:
            continue
        try:
            rec, _ = json.JSONDecoder().raw_decode(line[start:])
        except ValueError:
            raise SystemExit(f"Line {n} holds no whole record.") from None
        if not isinstance(rec, dict) or "row_hash" not in rec or rec.get("kind") == "test":
            continue
        # At least once: a batch sent again is the same rows again.
        found[(rec["kind"], rec["id"], rec["row_hash"])] = rec
    return sorted(found.values(), key=lambda r: (r["kind"], r["id"]))


def check_copy(records: List[Dict[str, Any]]) -> List[str]:
    """What is wrong with the copy itself, in words."""
    from src.audit_chain import row_hash
    problems: List[str] = []
    prev: Dict[str, Dict[str, Any]] = {}
    for rec in records:
        where = f"{rec['kind']} row {rec['id']} ({rec['time']}, {rec['action']})"
        if not rec["row_hash"]:
            continue        # from before the sign-in trail was a chain
        if rec.get("payload") is not None and row_hash(
                rec["time"].removesuffix("Z"), rec["owner"], rec["session_id"], rec["payload"]) != rec["row_hash"]:
            problems.append(f"{where} was changed after Pantheon sent it.")
        before = prev.get(rec["kind"])
        if before is not None and rec["prev_hash"] != before["row_hash"]:
            problems.append(f"Rows are missing between {rec['kind']} row {before['id']} and {where}.")
        prev[rec["kind"]] = rec
    return problems


def check_install(records: List[Dict[str, Any]]) -> List[str]:
    """Where this install's database disagrees with the copy."""
    from sqlalchemy import func
    from core.database import Event, SessionLocal
    problems: List[str] = []
    db = SessionLocal()
    try:
        oldest = dict(db.query(Event.kind, func.min(Event.id)).group_by(Event.kind).all())
        for start in range(0, len(records), 500):
            chunk = records[start:start + 500]
            here = {i: (kind, detail) for i, kind, detail in db.query(Event.id, Event.kind, Event.detail)
                    .filter(Event.id.in_([r["id"] for r in chunk])).all()}
            for rec in chunk:
                if not rec["row_hash"]:
                    continue
                where = f"{rec['kind']} row {rec['id']} ({rec['time']}, {rec['action']})"
                kind, detail = here.get(rec["id"], (None, None))
                if kind != rec["kind"]:
                    if rec["kind"] in oldest and rec["id"] < oldest[rec["kind"]]:
                        continue        # retention took the oldest end
                    problems.append(f"{where} is in the copy and not here.")
                elif json.loads(detail or "{}").get("row_hash") != rec["row_hash"]:
                    problems.append(f"{where} is not here as it was sent.")
    finally:
        db.close()
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check an outside copy of Pantheon's audit trail.")
    ap.add_argument("copy", help="the records, one a line; - reads them from standard input")
    ap.add_argument("--against-this-install", action="store_true",
                    help="also compare them with this install's database")
    args = ap.parse_args(argv)
    if args.copy == "-":
        records = read(sys.stdin)
    else:
        with open(args.copy, encoding="utf-8") as f:
            records = read(f)
    if not records:
        print("No audit records found in the copy.")
        return 1
    problems = check_copy(records)
    if args.against_this_install:
        from src.audit_chain import verify_all
        problems += check_install(records)
        problems += [f"This install's {kind} trail breaks at row {c['broken_at']}: {c['why']}."
                     for kind, c in verify_all().items() if not c["ok"]]
    for p in problems:
        print(p)
    counts: Dict[str, int] = {}
    for r in records:
        counts[r["kind"]] = counts.get(r["kind"], 0) + 1
    print(f"{len(records)} rows ({', '.join(f'{v} {k}' for k, v in sorted(counts.items()))}): "
          + (f"{len(problems)} problem{'s' if len(problems) != 1 else ''}." if problems else "everything holds."))
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
