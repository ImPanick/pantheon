# SPDX-License-Identifier: AGPL-3.0-or-later
"""A board's project repository's issues, as cards (`B2465`, Boards phase four).

When a board's project folder is a git repository whose remote is on GitHub or
GitLab, its open issues come onto the board as cards in the Inbox, and they
stay in step: Apollo triages them like any other new card, and a person or an
agent works them like any other.

WHERE THE REPOSITORY COMES FROM.
The board's project folder's `origin` remote (the first remote when there is
no `origin`), read with git in the person's own shell: their workstation, or
this machine (`src.agent_tools.git_tools._Place`), exactly as the git tool
reads it. A person may name another repository instead (`owner/repo` or its
address); an agent may only link the project's own remote, so a model never
points a board at a repository the person didn't.

WHOSE TOKEN READS IT.
The token in Settings → Git of the person who linked the board, for that host
(`src.git_accounts.credential_for`). A public repository needs none. A board
shared with others shows its cards to them, so the token is the linker's own
choice of what to share, never the owner's by default.

WHICH WAY IT SYNCS, AND WHO WINS.
Forge to board, with one write back: the close. The owner's ruling,
2026-12-10: "when the test passes (actual QA) and the issue is confirmed done,
then the issue is closed. When closing a GH issue, we annotate the fix."

  * An issue's card closes its issue once both hold: a person moved the card to
    Done (Done is the person's call), and its QA passed (`qa.result`: the QA
    card's tester ended its report with "QA: pass", or, with no QA card, the
    builder Pantheon found can see did). Pantheon first comments on the issue
    with what changed (the builder's hand-off), where (the card's pull request
    or branch) and the QA verdict, then closes it as completed. Once per move
    to Done: an issue a person reopens upstream stays open until the card is
    moved to Done again.
  * Until QA passes the issue stays open, and the card says why, once.
  * The linker's token writes as it reads, so it needs write access to issues;
    when the forge turns it away the card says so, and the next round tries
    again.

  * The forge owns an imported card's title and description. An issue edited
    upstream rewrites them on the card; edit the issue to change them.
  * The board owns everything else: column, priority, kind, labels, assignee,
    checklist, plan, goal. Kind, priority and labels are set from the issue's
    labels once, when the card is made, and are the board's after that.
  * An issue closed upstream archives its card when no work on it has started
    (Inbox, Backlog or Ready, no goal, no agent holding it). A card that is
    being worked stays where it is, with a comment saying the issue closed, and
    a person decides whether it is Done.
  * An issue reopened upstream brings back a card the sync archived.
  * Closed issues are never imported; a pull request is never an issue.

NO SCHEMA CHANGE.
The link lives on the board's own feed: `issues_linked` and `issues_unlinked`
say whether a board is linked and to what, `issues_synced` records a sync that
changed something, and a card's `issue_closed` event with `closed_here` says
Pantheon closed it, for which move to Done (`done_at`). A card's `source` is `issue` and its `source_ref` is the
issue's address, which is how a later sync finds it. Issue text is someone
else's words: the board tool shows it to a model fenced as data
(`src.boards.tool._card_text`).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlsplit

from src.boards import service as S
from src.boards.errors import BoardRefused
from src.utc_clock import utcnow_naive

logger = logging.getLogger(__name__)

FORGES = {"github": "GitHub", "gitlab": "GitLab"}
LINK_KINDS = ("issues_linked", "issues_unlinked")
#: How often the pulse syncs a linked board on its own.
SYNC_EVERY = timedelta(minutes=15)
#: How far a later sync looks back past the last one, for clocks that disagree.
OVERLAP = timedelta(minutes=2)
PER_PAGE = 100
MAX_PAGES = 5
HTTP_TIMEOUT = 30.0
REPO_MAX = 200

_SCP = re.compile(r"^[A-Za-z0-9._-]+@([A-Za-z0-9.-]+):(.+)$")
_SHORT = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+$")
_PATH_OK = re.compile(r"^[A-Za-z0-9_.-]+(/[A-Za-z0-9_.-]+)+$")

_KIND_WORDS = {"bug": "bug", "defect": "bug", "regression": "bug", "crash": "bug",
               "security": "bug", "enhancement": "feature", "feature": "feature",
               "feature request": "feature", "documentation": "docs", "docs": "docs",
               "chore": "chore", "maintenance": "chore", "refactor": "chore",
               "research": "research", "question": "research", "investigation": "research",
               "idea": "idea", "proposal": "idea", "ops": "ops", "infra": "ops",
               "infrastructure": "ops", "ci": "ops", "seo": "seo"}
_PRIORITY_WORDS = {"urgent": "urgent", "critical": "urgent", "blocker": "urgent", "p0": "urgent",
                   "high": "high", "p1": "high", "important": "high",
                   "medium": "medium", "p2": "medium", "normal": "medium",
                   "low": "low", "p3": "low", "minor": "low", "p4": "low"}
_PRIORITY_ORDER = ("urgent", "high", "medium", "low")

#: Per board, in this copy: when the pulse last tried, where the next sync
#: starts, and the last failure's sentence (shown on the board, not the feed).
_tried: Dict[str, datetime] = {}
_cursor: Dict[str, datetime] = {}
_failed: Dict[str, str] = {}


# ── which repository ─────────────────────────────────────────────────────────

def parse_repo(text: Any) -> Optional[Dict[str, str]]:
    """`{forge, host, path}` for a GitHub or GitLab repository named as
    `owner/repo`, an https address or an scp-style remote; None otherwise.
    A bare `owner/repo` is GitHub's. Credentials in an address are dropped."""
    raw = str(text or "").strip()
    if not raw or len(raw) > REPO_MAX or any(c.isspace() for c in raw):
        return None
    host: Optional[str] = None
    path = ""
    m = _SCP.match(raw)
    if m:
        host, path = m.group(1).lower(), m.group(2)
    elif "://" in raw:
        try:
            parts = urlsplit(raw)
        except ValueError:
            return None
        if parts.scheme not in ("https", "http", "ssh", "git") or not parts.hostname:
            return None
        host, path = parts.hostname.lower(), parts.path
    elif _SHORT.match(raw) and raw.count("/") == 1:
        host, path = "github.com", raw
    else:
        return None
    path = path.strip("/")
    if path.endswith(".git"):
        path = path[:-4]
    if not _PATH_OK.match(path) or ".." in path.split("/"):
        return None
    if host == "github.com":
        if path.count("/") != 1:
            return None
        return {"forge": "github", "host": host, "path": path}
    if host == "gitlab.com" or host.startswith("gitlab."):
        return {"forge": "gitlab", "host": host, "path": path}
    return None


def repo_words(repo: Dict[str, str]) -> str:
    host = "" if repo["host"] in ("github.com", "gitlab.com") else f" on {repo['host']}"
    return f"{repo['path']}{host}"


async def project_remote(owner: str, project_path: Optional[str]) -> Tuple[Optional[str], str]:
    """The project folder's remote address (`origin`, else the first), read
    in the person's own shell; `(None, why)` when there isn't one."""
    if not project_path:
        return None, "This board has no project folder, so it has no repository to read issues from."
    from src.agent_tools.git_tools import TIMEOUT_S, _git, _GitProblem, _Place
    place = _Place(owner, None)
    opened = await place.open()
    if opened:
        return None, str(opened.get("error") or "Your workstation isn't reachable just now.")
    try:
        cwd = place.resolve(project_path)
    except _GitProblem as problem:
        return None, str(problem)
    got = await place.run(_git(None, "remote"), cwd, {}, TIMEOUT_S)
    if got.get("exit_code") != 0:
        return None, f"{project_path} isn't a git repository."
    names = [n.strip() for n in (got.get("stdout") or "").splitlines() if n.strip()]
    if not names:
        return None, f"{project_path} is a git repository with no remote."
    name = "origin" if "origin" in names else names[0]
    got = await place.run(_git(None, "remote", "get-url", "--", name), cwd, {}, TIMEOUT_S)
    url = (got.get("stdout") or "").strip().splitlines()
    if got.get("exit_code") != 0 or not url:
        return None, f"Couldn't read the {name} remote of {project_path}."
    return url[0], ""


# ── the link, read from the board's feed ─────────────────────────────────────

def _events(db, board, kinds) -> Any:
    from core.database import CardEvent
    return (db.query(CardEvent).filter(CardEvent.board_id == board.id, CardEvent.kind.in_(kinds))
            .order_by(CardEvent.seq.desc()))


def _data(ev) -> Dict[str, Any]:
    try:
        got = json.loads(ev.data or "{}")
    except (TypeError, ValueError):
        return {}
    return got if isinstance(got, dict) else {}


def link_of(db, board) -> Optional[Dict[str, Any]]:
    """The repository the board is linked to and who linked it, or None."""
    ev = _events(db, board, LINK_KINDS).first()
    if ev is None or ev.kind != "issues_linked":
        return None
    d = _data(ev)
    repo = parse_repo(f"https://{d.get('host')}/{d.get('path')}") if d.get("host") else None
    if repo is None:
        return None
    return {**repo, "by": d.get("by") or board.owner, "at": ev.created_at}


def last_synced(db, board) -> Optional[datetime]:
    ev = _events(db, board, ("issues_linked", "issues_synced")).first()
    return ev.created_at if ev is not None else None


def status(db, actor: S.Actor, board_id: Any) -> Dict[str, Any]:
    board = S.board_for(db, actor, board_id)
    link = link_of(db, board)
    out: Dict[str, Any] = {"board_id": board.id, "linked": link is not None,
                           "project_path": board.project_path}
    if link:
        from core.database import Card
        open_cards = (db.query(Card).filter(Card.board_id == board.id, Card.source == "issue",
                                            Card.archived == False).count())  # noqa: E712
        when = _cursor.get(board.id) or last_synced(db, board)
        out.update({"forge": link["forge"], "forge_name": FORGES[link["forge"]],
                    "host": link["host"], "repo": link["path"], "repo_words": repo_words(link),
                    "url": f"https://{link['host']}/{link['path']}/issues",
                    "linked_by": link["by"], "last_sync": S._iso(when),
                    "cards": open_cards, "problem": _failed.get(board.id)})
    return out


# ── fetching ─────────────────────────────────────────────────────────────────

def _iso_z(when: datetime) -> str:
    return when.replace(microsecond=0).isoformat() + "Z"


def _issue_from(forge: str, raw: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """One issue in the board's words, or None for a pull request."""
    if not isinstance(raw, dict):
        return None
    if forge == "github":
        if "pull_request" in raw:
            return None
        labels = [l.get("name") if isinstance(l, dict) else l for l in raw.get("labels") or []]
        return {"number": raw.get("number"), "title": raw.get("title") or "",
                "body": raw.get("body") or "", "labels": [str(l) for l in labels if l],
                "open": raw.get("state") == "open", "url": raw.get("html_url") or "",
                "author": ((raw.get("user") or {}).get("login") or "")}
    return {"number": raw.get("iid"), "title": raw.get("title") or "",
            "body": raw.get("description") or "", "labels": [str(l) for l in raw.get("labels") or [] if l],
            "open": raw.get("state") == "opened", "url": raw.get("web_url") or "",
            "author": ((raw.get("author") or {}).get("username") or "")}


#: The forges' own hosts. Any other host is a self-hosted GitLab, asked only
#: when the linker saved a token for it in Settings → Git: a host a person
#: types is never fetched from the server on its own say (request forgery).
FORGE_HOSTS = {"github": "github.com", "gitlab": "gitlab.com"}


def api_host(repo: Dict[str, str], saved: List[str]) -> str:
    """The host to ask for `repo`'s issues: the forge's own, or a self-hosted
    GitLab's as the linker saved it in Settings → Git. Refuses any other."""
    own = FORGE_HOSTS[repo["forge"]]
    if repo["host"] == own:
        return own
    for host in saved:
        if host == repo["host"]:
            return host
    raise BoardRefused(f"{repo['host']} is a self-hosted GitLab. Save a token for it in Settings → Git "
                       "first, so Pantheon knows it's yours to ask.", 400)


async def fetch(repo: Dict[str, str], token: Optional[str], *,
                since: Optional[datetime]) -> List[Dict[str, Any]]:
    """The repository's issues: the open ones on a first sync, and every one
    updated since `since` after that. Pull requests are left out."""
    from src import paced_http
    forge, host, path = repo["forge"], repo["host"], repo["path"]
    if forge == "github":
        url = f"https://api.github.com/repos/{path}/issues"
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        params: Dict[str, Any] = {"per_page": PER_PAGE, "sort": "updated", "direction": "asc",
                                  "state": "all" if since else "open"}
        if since:
            params["since"] = _iso_z(since)
    else:
        url = f"https://{host}/api/v4/projects/{quote(path, safe='')}/issues"
        headers = {"PRIVATE-TOKEN": token} if token else {}
        params = {"per_page": PER_PAGE, "order_by": "updated_at", "sort": "asc",
                  "state": "all" if since else "opened"}
        if since:
            params["updated_after"] = _iso_z(since)
    out: List[Dict[str, Any]] = []
    name = FORGES[forge]
    for page in range(1, MAX_PAGES + 1):
        try:
            r = await paced_http.get(url, headers=headers, params={**params, "page": page},
                                     authenticated=bool(token), timeout=HTTP_TIMEOUT)
        except Exception as exc:  # noqa: BLE001 — an unreachable host is a sentence
            raise BoardRefused(f"{name} didn't answer ({type(exc).__name__}); the next sync tries again.", 502)
        if r.status_code in (401, 403):
            raise BoardRefused(f"{name} turned the token away for {path}. Check the token for "
                               f"{host} in Settings → Git.", 403)
        if r.status_code == 404:
            raise BoardRefused(f"{name} has no repository {path} that this account can see. A private "
                               f"repository needs a token for {host} in Settings → Git.", 404)
        if r.status_code != 200:
            raise BoardRefused(f"{name} refused the issue list ({r.status_code}).", 502)
        try:
            rows = r.json()
        except ValueError:
            raise BoardRefused(f"{name} sent something that isn't an issue list.", 502)
        if not isinstance(rows, list):
            raise BoardRefused(f"{name} sent something that isn't an issue list.", 502)
        out += [i for i in (_issue_from(forge, row) for row in rows) if i and i["url"]]
        if len(rows) < PER_PAGE:
            break
    return out


# ── applying ─────────────────────────────────────────────────────────────────

def kind_from(labels: List[str]) -> str:
    for label in labels:
        word = label.strip().lower().split(":")[-1].strip()
        if word in _KIND_WORDS:
            return _KIND_WORDS[word]
    return "task"


def priority_from(labels: List[str]) -> str:
    found = set()
    for label in labels:
        word = re.sub(r"^(priority|prio|severity|sev)\s*[:/-]?\s*", "", label.strip().lower())
        if word in _PRIORITY_WORDS:
            found.add(_PRIORITY_WORDS[word])
    for p in _PRIORITY_ORDER:
        if p in found:
            return p
    return "none"


def _labels_for(labels: List[str]) -> List[str]:
    out: List[str] = []
    for label in labels:
        word = " ".join(str(label).split())[:S.LABEL_MAX]
        if word and word.lower() not in {o.lower() for o in out}:
            out.append(word)
    return out[:S.LABELS_MAX]


def _title(issue: Dict[str, Any]) -> str:
    title = " ".join(str(issue["title"]).split()) or f"Issue #{issue['number']}"
    return title[:S.TITLE_MAX]


def _body(issue: Dict[str, Any], forge: str) -> str:
    by = f", opened by @{issue['author']}" if issue.get("author") else ""
    foot = f"From issue #{issue['number']} on {FORGES[forge]}{by}."
    text = str(issue.get("body") or "").strip()
    room = S.BODY_MAX - len(foot) - 4
    if len(text) > room:
        text = text[:room - 2].rstrip() + " …"
    return f"{text}\n\n{foot}" if text else foot


def _issue_state(db, card) -> Tuple[Optional[str], bool]:
    """What the sync last said of this card's issue (closed, open or None),
    and whether the sync itself archived the card when it closed."""
    from core.database import CardEvent
    ev = (db.query(CardEvent).filter(CardEvent.card_id == card.id,
                                     CardEvent.kind.in_(("issue_closed", "issue_reopened")))
          .order_by(CardEvent.seq.desc()).first())
    if ev is None:
        return None, False
    if ev.kind == "issue_reopened":
        return "open", False
    return "closed", bool(_data(ev).get("archived_by_sync"))


def apply(db, board, repo: Dict[str, str], issues: List[Dict[str, Any]]) -> Dict[str, int]:
    """Bring `issues` onto `board` by the rules above. Counts what changed."""
    from core.database import Card
    actor = S.Actor(person=board.owner, system=True)
    forge = repo["forge"]
    have = {c.source_ref: c for c in db.query(Card).filter(Card.board_id == board.id,
                                                           Card.source == "issue").all()}
    got = {"added": 0, "updated": 0, "closed": 0, "reopened": 0, "held": 0}
    full = False
    for issue in issues:
        card = have.get(issue["url"])
        title, body = _title(issue), _body(issue, forge)
        if card is None:
            if not issue["open"]:
                continue
            if full:
                got["held"] += 1
                continue
            try:
                card = S.add_card(db, actor, board.id, title=title, body=body,
                                  kind=kind_from(issue["labels"]), priority=priority_from(issue["labels"]),
                                  labels=_labels_for(issue["labels"]), column="inbox",
                                  source="issue", source_ref=issue["url"])
            except BoardRefused as refused:
                # The Inbox is at its limit: the rest wait for room, and the
                # board says how many (`held`); nothing is dropped.
                logger.info("issues: %s held: %s", board.id, refused.sentence)
                full = True
                got["held"] += 1
                continue
            have[issue["url"]] = card
            got["added"] += 1
            continue
        changed = {}
        if card.title != title:
            changed["title"] = title
        if (card.body or "") != body:
            changed["body"] = body
        if changed:
            S.update_card(db, actor, card.id, changed)
            got["updated"] += 1
        said, by_sync = _issue_state(db, card)
        if not issue["open"] and said != "closed":
            col = S._column_kind(db, card)
            untouched = col in S.TRIAGE_REACH and not card.goal_id and not card.delegate
            archiving = untouched and not card.archived
            if archiving:
                S.update_card(db, actor, card.id, {"archived": True})
            elif not untouched and col != "done" and not card.archived:
                S.comment(db, actor, card.id, f"The issue was closed on {FORGES[forge]}. Move this "
                                              "card to Done when its work is done here too.")
            S.record(db, board, card, "issue_closed", actor, archived_by_sync=archiving)
            got["closed"] += 1
        elif issue["open"] and said == "closed":
            if card.archived and by_sync:
                S.update_card(db, actor, card.id, {"archived": False})
            S.record(db, board, card, "issue_reopened", actor)
            got["reopened"] += 1
    return got


def summary(repo: Dict[str, str], got: Dict[str, int]) -> str:
    bits = []
    for key, one, many in (("added", "new card", "new cards"), ("updated", "card updated", "cards updated"),
                           ("closed", "closed upstream", "closed upstream"),
                           ("reopened", "reopened", "reopened")):
        n = got.get(key) or 0
        if n:
            bits.append(f"{n} {one if n == 1 else many}")
    said = f"Synced {repo_words(repo)}: " + (", ".join(bits) if bits else "nothing new") + "."
    if got.get("held"):
        said += (f" {got['held']} more wait{'s' if got['held'] == 1 else ''} for room in the Inbox "
                 "(its WIP limit).")
    return said


# ── one sync ─────────────────────────────────────────────────────────────────

def _in_db(fn):
    from core.database import SessionLocal
    db = SessionLocal()
    try:
        out = fn(db)
        db.commit()
        return out
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


async def sync_board(actor: S.Actor, board_id: Any, *, repo: Any = None) -> Dict[str, Any]:
    """Link the board (when it isn't, or when a person names a repository)
    and bring its issues on. A person links with admin rights on the board,
    and syncs with editor's; an agent links only the project's own remote."""
    named = parse_repo(repo) if repo else None
    if repo and named is None:
        raise BoardRefused("Name a GitHub or GitLab repository as owner/repo or its address.")
    if named and actor.is_agent:
        raise BoardRefused("An agent links a board only to its project folder's own repository; "
                           "a person names another one on the board's page.", 403)

    def look(db):
        board = S.board_for(db, actor, board_id, need="editor")
        return {"id": board.id, "owner": board.owner, "project_path": board.project_path,
                "link": link_of(db, board), "admin": S._RANK[S.role_of(board, actor.person)] >= S._RANK["admin"]}
    seen = await asyncio.to_thread(_in_db, look)
    link = seen["link"]
    linking = named is not None or link is None
    if linking and not actor.system and not seen["admin"]:
        raise BoardRefused("Linking a board to a repository is for its owner or an admin.", 403)
    if named:
        target = named
    elif link:
        target = {k: link[k] for k in ("forge", "host", "path")}
    else:
        url, why = await project_remote(seen["owner"], seen["project_path"])
        if url is None:
            raise BoardRefused(why + " Name the repository on the board's page instead.", 409)
        target = parse_repo(url)
        if target is None:
            from src.agent_tools.git_tools import host_of
            raise BoardRefused(f"The project's remote is on {host_of(url) or 'a host'}; issues come from "
                               "GitHub and GitLab only.", 409)
    same = link is not None and (named is None or all(link[k] == named[k] for k in named))
    by = link["by"] if (link and same) else actor.person
    since = None
    if same:
        last = _cursor.get(seen["id"]) or (link or {}).get("at")
        since = (last - OVERLAP) if last else None

    def token_of(db):
        from src.git_accounts import credential_for, hosts
        got = credential_for(db, by, target["host"])
        return (got[1] if got else None), [h["host"] for h in hosts(db, by)]
    token, saved = await asyncio.to_thread(_in_db, token_of)
    started = utcnow_naive()
    try:
        asked = {**target, "host": api_host(target, saved)}
        issues = await fetch(asked, token, since=since)
    except BoardRefused as refused:
        _failed[seen["id"]] = refused.sentence
        raise

    def write(db):
        board = S.board_for(db, actor, board_id, need="editor")
        if not same:
            S.record(db, board, None, "issues_linked", actor, forge=target["forge"], host=target["host"],
                     path=target["path"], by=by)
        got = apply(db, board, target, issues)
        if same and any(got.values()):
            S.record(db, board, None, "issues_synced", actor, **got)
        return got
    got = await asyncio.to_thread(_in_db, write)
    _cursor[seen["id"]] = started
    _failed.pop(seen["id"], None)
    if got.get("added") or got.get("reopened"):
        from src.boards.pulse import nudge
        nudge()         # new Inbox cards are triaged now, not at the next round
    return {"board_id": seen["id"], "linked": True, **got, "repo": repo_words(target),
            "said": summary(target, got)}


def unlink(db, actor: S.Actor, board_id: Any) -> Dict[str, Any]:
    """Stop syncing. The cards stay, as the board's own."""
    if actor.is_agent:
        raise BoardRefused("Unlinking a board's repository is the person's, on the board's page.", 403)
    board = S.board_for(db, actor, board_id, need="admin")
    link = link_of(db, board)
    if link is None:
        return {"board_id": board.id, "linked": False, "said": "This board isn't linked to a repository."}
    S.record(db, board, None, "issues_unlinked", actor, host=link["host"], path=link["path"])
    _cursor.pop(board.id, None)
    _failed.pop(board.id, None)
    return {"board_id": board.id, "linked": False,
            "said": f"Stopped syncing {repo_words(link)}. Its cards stay on the board."}


# ── on its own ───────────────────────────────────────────────────────────────

def _linked_boards() -> List[Tuple[str, str]]:
    from core.database import Board

    def read(db):
        out = []
        for board in db.query(Board).filter(Board.archived == False).all():  # noqa: E712
            link = link_of(db, board)
            if link is not None:
                out.append((board.id, link["by"]))
        return out
    return _in_db(read)


async def sync_due(*, now: Optional[datetime] = None) -> int:
    """Sync every linked board whose last try is `SYNC_EVERY` old, each on
    its own, as Pantheon for the person who linked it. Returns how many ran."""
    now = now or utcnow_naive()
    ran = 0
    for board_id, by in await asyncio.to_thread(_linked_boards):
        last = _tried.get(board_id)
        if last is not None and now - last < SYNC_EVERY:
            continue
        _tried[board_id] = now
        try:
            await sync_board(S.Actor(person=by, system=True), board_id)
            ran += 1
        except BoardRefused as refused:
            logger.info("issues: board %s didn't sync: %s", board_id, refused.sentence)
        except Exception as err:  # noqa: BLE001 — one board's failure is that board's
            logger.warning("issues: board %s didn't sync: %s", board_id, err)
    return ran


# ── closing, once QA passes ──────────────────────────────────────────────────

#: Pantheon commented on the issue for this move to Done (`done_at`).
NOTED_EVENT = "issue_fix_noted"
#: The card said why its issue stays open, for this move to Done.
HELD_EVENT = "issue_close_held"
NOTE_MAX = 6000
PART_MAX = 1800
_NUMBER = re.compile(r"/issues/(\d+)/?$")
_PARTS = re.compile(r"^[ \t>#*_-]*(what changed|how to run it|what to check)\b[ \t*_:]*",
                    re.IGNORECASE | re.MULTILINE)
_close_tried: Dict[str, datetime] = {}


def issue_number(card) -> Optional[int]:
    found = _NUMBER.search(str(card.source_ref or ""))
    return int(found.group(1)) if found else None


def _stamp(card) -> str:
    return card.done_at.isoformat() if card.done_at else ""


def _this_move(db, card, kind: str, **match) -> bool:
    """Whether `kind` was recorded on the card for its current move to Done."""
    from core.database import CardEvent
    stamp = _stamp(card)
    for ev in db.query(CardEvent).filter(CardEvent.card_id == card.id, CardEvent.kind == kind).all():
        data = _data(ev)
        if data.get("done_at") == stamp and all(data.get(k) == v for k, v in match.items()):
            return True
    return False


def closing_due(db, board) -> List[Any]:
    """The board's issue cards in Done whose issue is open, and that Pantheon
    hasn't closed for this move to Done."""
    from core.database import Card
    done = [c.id for c in S.columns_of(db, board) if c.kind == "done"]
    if not done:
        return []
    rows = (db.query(Card).filter(Card.board_id == board.id, Card.archived == False,  # noqa: E712
                                  Card.source == "issue", Card.column_id.in_(done))
            .order_by(Card.number).all())
    out = []
    for card in rows:
        if issue_number(card) is None or _issue_state(db, card)[0] == "closed":
            continue
        if _this_move(db, card, "issue_closed", closed_here=True):
            continue
        out.append(card)
    return out


def _part(text: str, name: str) -> str:
    """One part of a QA hand-off (What changed, How to run it, What to check)."""
    marks = list(_PARTS.finditer(text or ""))
    for i, m in enumerate(marks):
        if m.group(1).lower() == name:
            end = marks[i + 1].start() if i + 1 < len(marks) else len(text)
            return text[m.end():end].strip()
    return ""


def _cut(text: str, room: int = PART_MAX) -> str:
    text = str(text or "").strip()
    return text if len(text) <= room else text[:room - 2].rstrip() + " …"


def fix_note(db, board, card, qa: Dict[str, Any]) -> str:
    """The comment that closes the issue: what fixed it, where, and the QA."""
    from src.boards import qa as Q
    seen = Q.noted(db, card) or {}
    handoff = str(seen.get("handoff") or "")
    changed = _part(handoff, "what changed")
    if not changed:
        goal = Q._goal(db, card)
        changed = str(getattr(goal, "outcome", "") or "").strip() or card.title
    lines = ["Fixed, and QA passed.", "", "What changed:", _cut(changed)]
    where = card.pr_url or (f"branch `{card.branch}`" if card.branch else "")
    if where:
        lines += ["", f"Where: {where}"]
    tester = qa.get("by") or "the tester"
    said = _VERDICT_LINE.sub("", str(qa.get("report") or "")).strip()
    lines += ["", f"QA: {tester} ran it and checked it by eye"
                  + (f" ({qa['ref']})" if qa.get("ref") else "") + ". Every check passed."]
    if said:
        lines += ["", _cut(said)]
    lines += ["", f"Closed from the Pantheon board \u201c{board.name}\u201d, card {board.key}-{card.number}, "
                  "once QA passed and the card was moved to Done."]
    return "\n".join(lines)[:NOTE_MAX]


_VERDICT_LINE = re.compile(r"^[ \t>#*_-]*QA(?:[ \t]+verdict)?[ \t*_]*[:\u2013\u2014-][ \t*_]*(?:pass|fail)\w*[^\n]*\n?",
                           re.IGNORECASE | re.MULTILINE)


def _issue_api(repo: Dict[str, str], number: int, token: Optional[str]) -> Tuple[str, Dict[str, str]]:
    if repo["forge"] == "github":
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        return f"https://api.github.com/repos/{repo['path']}/issues/{number}", headers
    return (f"https://{repo['host']}/api/v4/projects/{quote(repo['path'], safe='')}/issues/{number}",
            {"PRIVATE-TOKEN": token} if token else {})


def _refusal(repo: Dict[str, str], number: int, status: int, doing: str) -> BoardRefused:
    name = FORGES[repo["forge"]]
    if status in (401, 403, 404):
        return BoardRefused(f"{name} turned the token away when {doing} #{number}. The token for "
                            f"{repo['host']} in Settings → Git needs write access to issues.", 403)
    return BoardRefused(f"{name} refused {doing} #{number} ({status}); the next round tries again.", 502)


async def _send(method: str, url: str, headers: Dict[str, str], body: Dict[str, Any]):
    from src import paced_http
    return await paced_http.request(method, url, headers=headers, json=body, authenticated=True,
                                    timeout=HTTP_TIMEOUT)


async def _write(repo: Dict[str, str], token: Optional[str], number: int, doing: str,
                 method: str, suffix: str, body: Dict[str, Any]) -> None:
    if not token:
        raise BoardRefused(f"{doing.capitalize()} #{number} needs a token for {repo['host']} in "
                           "Settings → Git with write access to issues.", 403)
    url, headers = _issue_api(repo, number, token)
    try:
        r = await _send(method, url + suffix, headers, body)
    except Exception as exc:  # noqa: BLE001 — an unreachable host is a sentence
        raise BoardRefused(f"{FORGES[repo['forge']]} didn't answer ({type(exc).__name__}); the next "
                           "round tries again.", 502)
    if r.status_code not in (200, 201):
        raise _refusal(repo, number, r.status_code, doing)


async def note_fix(repo: Dict[str, str], token: Optional[str], number: int, note: str) -> None:
    """Comment `note` on the issue. Raises BoardRefused with a sentence."""
    await _write(repo, token, number, "commenting on", "POST",
                 "/comments" if repo["forge"] == "github" else "/notes", {"body": note})


async def close_issue(repo: Dict[str, str], token: Optional[str], number: int) -> None:
    """Close the issue as completed. Raises BoardRefused with a sentence."""
    if repo["forge"] == "github":
        await _write(repo, token, number, "closing", "PATCH", "",
                     {"state": "closed", "state_reason": "completed"})
    else:
        await _write(repo, token, number, "closing", "PUT", "", {"state_event": "close"})


def _hold(db, board, card, why: str, actor: S.Actor) -> None:
    """Say once per move to Done why the issue stays open."""
    if _this_move(db, card, HELD_EVENT, why=why):
        return
    S.comment(db, actor, card.id, f"The issue stays open on {FORGES[link_of(db, board)['forge']]}: "
                                  f"{why} It closes on its own once QA passes.")
    S.record(db, board, card, HELD_EVENT, actor, done_at=_stamp(card), why=why)


def _ready_to_close(board_id: str) -> List[Dict[str, Any]]:
    """For one linked board: the cards whose issue closes now, with their
    note and the token, after saying why on the ones that wait."""
    from core.database import Board
    from src.boards import qa as Q

    def read(db):
        board = db.query(Board).filter(Board.id == board_id).first()
        link = link_of(db, board) if board is not None else None
        if link is None:
            return []
        actor = S.Actor(person=link["by"], system=True)
        repo = {k: link[k] for k in ("forge", "host", "path")}
        out = []
        for card in closing_due(db, board):
            got = Q.result(db, card)
            if got["verdict"] != "pass":
                _hold(db, board, card, got["why"], actor)
                continue
            noted_already = _this_move(db, card, NOTED_EVENT)
            out.append({"card": card.id, "ref": f"{board.key}-{card.number}", "number": issue_number(card),
                        "done_at": _stamp(card), "repo": repo, "by": link["by"],
                        "note": None if noted_already else fix_note(db, board, card, got)})
        if out:
            from src.git_accounts import credential_for, hosts
            saved = [h["host"] for h in hosts(db, link["by"])]
            host = api_host(repo, saved)
            token = credential_for(db, link["by"], repo["host"])
            for item in out:
                item["repo"] = {**repo, "host": host}
                item["token"] = token[1] if token else None
        return out
    return _in_db(read)


async def close_done(*, now: Optional[datetime] = None) -> int:
    """Close every linked board's issues whose card is in Done and passed
    QA, with a note on the fix. A refusal waits `SYNC_EVERY` before the next
    try. Returns how many closed."""
    now = now or utcnow_naive()
    closed = 0
    for board_id, _by in await asyncio.to_thread(_linked_boards):
        try:
            ready = await asyncio.to_thread(_ready_to_close, board_id)
        except BoardRefused as refused:
            logger.info("issues: board %s can't close issues: %s", board_id, refused.sentence)
            continue
        except Exception as err:  # noqa: BLE001 — one board's failure is that board's
            logger.warning("issues: board %s close check failed: %s", board_id, err)
            continue
        for item in ready:
            last = _close_tried.get(item["card"])
            if last is not None and now - last < SYNC_EVERY:
                continue
            _close_tried[item["card"]] = now
            said, noted = "", False
            try:
                if item["note"] is not None:
                    await note_fix(item["repo"], item["token"], item["number"], item["note"])
                    noted = True
                await close_issue(item["repo"], item["token"], item["number"])
            except BoardRefused as refused:
                said = refused.sentence
            await asyncio.to_thread(_in_db, lambda db, i=item, w=said, n=noted: _closed(db, board_id, i, w, n))
            if not said:
                closed += 1
                _close_tried.pop(item["card"], None)
    return closed


def _closed(db, board_id: str, item: Dict[str, Any], said: str, noted: bool) -> None:
    """Record what the close did on the card."""
    from core.database import Board, Card
    board = db.query(Board).filter(Board.id == board_id).first()
    card = db.query(Card).filter(Card.id == item["card"]).first()
    if board is None or card is None:
        return
    actor = S.Actor(person=item["by"], system=True)
    forge = FORGES[item["repo"]["forge"]]
    if said:
        if noted:
            S.record(db, board, card, NOTED_EVENT, actor, done_at=item["done_at"])
        if not _this_move(db, card, HELD_EVENT, why=said):
            S.comment(db, actor, card.id, f"QA passed, but the issue is still open: {said}")
            S.record(db, board, card, HELD_EVENT, actor, done_at=item["done_at"], why=said)
        return
    if noted:
        S.record(db, board, card, NOTED_EVENT, actor, done_at=item["done_at"])
    S.comment(db, actor, card.id, f"QA passed, so Pantheon closed issue #{item['number']} on {forge} "
                                  "with a note on the fix.")
    S.record(db, board, card, "issue_closed", actor, closed_here=True, done_at=item["done_at"])

