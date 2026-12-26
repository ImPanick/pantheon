# SPDX-License-Identifier: AGPL-3.0-or-later
"""What was changed, when, on whose yes, and how it was proved (`B2922`).

Two readings of what is written down already. `record` is one plan as a page a person can
file with the change it was for: what was planned, what each step did, what proved it, and
how it goes back. `history` is what changed lately, over plans and fixes, which is the
first question when something stopped working: *what changed before it did?*

Nothing is kept here that was not. A plan never holds a login, and what came back from a
step was scrubbed when it was written down (`infra_plan`).
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from src import infra as I
from src import infra_plan as P
from src.device_secrets import said as scrubbed

SHOWN_MAX = 40
DAYS = 14
STATE = {"done": "done", "put_back": "put back", "failed": "failed, and not all of it was put back", "stopped": "stopped partway", "running": "running now"}


def _stamp(at: Any) -> str:
    return at.strftime("%Y-%m-%d %H:%M UTC") if at else "not known"


def record(row: Any, owner: str) -> str:
    """One plan as Markdown. `row` is its `InfraPlan`."""
    plan, card = P._public(row), json.loads(row.card or "{}")
    results = plan["results"]
    out = [f"# {plan['title']}", "",
           f"- **State:** {STATE.get(plan['state'], plan['state'])}",
           f"- **Asked for and approved by:** {owner}, on the plan as it stands here",
           f"- **Begun:** {_stamp(row.created_at)}", f"- **Last written:** {_stamp(row.updated_at)}",
           f"- **Record of plan:** {row.id}", ""]
    if plan["said"]:
        out += [plan["said"], ""]
    if card.get("each"):
        out += [f"The same on each, one after the other: {', '.join(card['each'])}.", ""]
    ran = {r["step"]: r for r in results if r.get("step")}
    out += ["## What was done", ""]
    for n, s in enumerate(card.get("steps") or [], 1):
        r = ran.get(n)
        out.append(f"{n}. **{s['on']}**" + (f": {s['why']}" if s.get("why") else ""))
        out += [f"   - Do: `{s['command']}`" + (f" ({s['where']})" if s.get("where") else "")]
        out += [f"   - Way back: `{s['undo']}`"] if s.get("undo") else ["   - Way back: none was given"]
        out += [f"   - What became of it: {(r['state'].replace('_', ' ') if r else 'not run')}"
                + (f". {_one_line(r['said'])}" if r and r.get("said") and r["said"] != "done" else "")]
        if r and r.get("back"):
            out.append(f"   - Put back: {r['back']}")
    looks = [r for r in results if r.get("check")]
    out += ["", "## How it was proved", ""]
    out += [f"- {r['check']}, {r['what']}: {'good' if r.get('ok') else 'not good'}" + (f". {_one_line(r.get('said') or '')}" if r.get("said") else "") for r in looks] or [
        "- Nothing was checked." if not card.get("checks") else "- It did not get as far as its checks: " + "; ".join(card["checks"][:20])]
    if card.get("adds"):
        out += ["", "## New on the map", "", *(f"- {a['name']}" + (f", in {a['inside_name']}" if a.get("inside_name") else "") for a in card["adds"])]
    by_hand = (card.get("drawing") or {}).get("by_hand") or []
    if by_hand:
        out += ["", "## Left to do by hand", "", *(f"- {b}" for b in by_hand)]
    return scrubbed("\n".join(out)) + "\n"      # a page is handed on, and a command may hold a password


def _one_line(text: str) -> str:
    said = scrubbed(" ".join(str(text).split()))
    return said if len(said) <= 300 else said[:300] + " …"


def one(db, owner: str, plan_id: str) -> Dict[str, str]:
    from core.database import InfraPlan
    row = db.query(InfraPlan).filter(InfraPlan.account == I.account(owner), InfraPlan.id == plan_id).first()
    if row is None:
        raise I.InfraRefused("That plan is not there any more.", 404)
    day = row.created_at.strftime("%Y-%m-%d") if row.created_at else ""
    return {"name": f"{day} {row.title}".strip()[:80].replace("/", "-") + ".md", "text": record(row, owner)}


def history(owner: Optional[str], name: str = "", days: int = DAYS) -> str:
    """What changed lately, newest first, in lines a model of any size can read. Blocking."""
    from core.database import InfraPlan, SessionLocal
    from src.agent_tools.hosts_tools import _admin
    from src import hosts as H
    from src.utc_clock import utcnow_naive
    since = utcnow_naive() - timedelta(days=days)
    rows: List[Dict[str, Any]] = []
    db = SessionLocal()
    try:
        whole = I.entries(db, owner, admin=_admin(owner))
        about = I.pick(whole, name) if name else None
        if name and about is None:
            raise I.InfraRefused(f"“{name[:60]}” is not the name of a thing on the map.")
        ran = set()
        for p in db.query(InfraPlan).filter(InfraPlan.account == I.account(owner), InfraPlan.created_at >= since).all():
            seen = P._public(p)
            on = [s["on"] for s in seen["card"].get("steps") or []]
            ran.add(seen["id"])
            if about is None or about["name"] in on:
                things = list(dict.fromkeys(on))
                rows.append({"at": p.created_at, "text": f"{seen['title']}, on {', '.join(things[:6])}" + (f" and {len(things) - 6} more" if len(things) > 6 else "")
                             + f": {STATE.get(seen['state'], seen['state'])}. {_one_line(seen['said'])[:160]}".rstrip()})
    finally:
        db.close()
    for host in I.hosts_for(owner, admin=_admin(owner)) if owner else []:
        if about is not None and about.get("host") != host["name"]:
            continue
        for h in H.history(host, limit=60):
            at = _when(h["at"])
            if at is None or at < since or not h["command"] or h["plan"] in ran:        # a step of a plan that is told above
                continue
            by = "Autopilot" if "autopilot" in str(h["approved_by"]).lower() else h["approved_by"] or h["actor"]
            rows.append({"at": at, "text": f"`{_one_line(h['command'])[:160]}` on “{host['name']}”"
                         + (f": exit {h['exit_code']}" if h["exit_code"] is not None else "") + (", refused" if h["refused"] else "") + (f". Approved by {by}" if by else "")})
    whom = f" on “{about['name']}”" if about else ""
    if not rows:
        return (f"Pantheon changed nothing{whom} in the last {days} days. What somebody did there without it is not known here: a machine says "
                "who signed in (`host` `sign_ins`), and a switch what is different (`read` with “changed_since”).")
    rows.sort(key=lambda r: r["at"], reverse=True)
    out = [f"What Pantheon changed{whom} in the last {days} days, newest first:"] + [f"- {_stamp(r['at'])}: {r['text']}" for r in rows[:SHOWN_MAX]]
    if len(rows) > SHOWN_MAX:
        out.append(f"… and {len(rows) - SHOWN_MAX} before those.")
    return "\n".join(out)


def _when(raw: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None
