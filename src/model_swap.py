# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2510`. Smart model loading: a local model server makes room before a model
loads, and a hand-off says whether the model before it has to unload first.

The owner, 2026-12-10, on handing QA from the model that built something to a
model that can see: *"Can it pass on that the current model may need to be
unloaded for the next model to load? Depending on system limitations"*, and
*"we gotta make sure all of these features can use this function of
smart-loading LLM's"* (Apollo, the Code IDE, Boards).

**One door.** Every local model call already passes `llm_core._local_model_slot`,
which lets one local call run at a time, process wide. Once a call holds that
slot, `make_room` reads what the model server has loaded and unloads what has
to go for the next model to fit. Holding the slot is what makes the unload
safe: no other call from this Pantheon is using those models. Apollo's goals,
the IDE's agent and Boards' runs all reach a local model through it, so none
of them builds its own unload. (A second Pantheon copy on the same model
server, `swarm`, has its own slot; the switch below is how an operator who runs
that way keeps unloads off.)

**What fits, and how it is known.** The room is the memory the model server
may fill: the number an admin set in Settings → AI → *Model hand-offs*
(`model_swap_memory_gb`) when it is set, else this machine's GPU memory (or,
with no GPU, its RAM) measured by the Forge's hardware probe when the server is
on this machine and Pantheon is not inside a container, else unknown. A model's
size is what the server says: LM Studio's `size_bytes` on its native list
(`/api/v1/models`, 0.4 and later) and Ollama's `/api/tags`, each times
`LOAD_FACTOR` for the context cache and runtime, or Ollama's `/api/ps` size
for a model it has loaded, which is measured.

**What it does.** With the room and every size known, it unloads the models
Pantheon used longest ago (embedding models last) until the next one fits, and
nothing when they all fit. With the room or a size unknown it unloads nothing
ahead of time, because two models that would have fit would then swap on every
turn; when the server has just refused to load the model (`llm_core` keeps
that), it unloads the others and the call is tried again. A server that can't
unload on request (LM Studio before 0.4, llama.cpp, vLLM) is left alone and the
sentence says the person has to.

**What it passes on.** `plan` answers the same question without acting, and
`say` puts it in one sentence: Apollo's goal start, the IDE's model picker
(`GET /api/chat/model-room`) and a Boards QA hand-off read it.

`action` is an enum, not a yes/no (`Law 10`): `none`, `unload` (unload first),
or `unload_if_refused` (room unknown: unload only if the server refuses).
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

#: A model's weights on disk are not all it takes once loaded: the context
#: cache and the runtime come on top. A fifth more is the allowance; a model
#: the server has loaded is counted at what the server says it holds.
LOAD_FACTOR = 1.2
#: Room kept free of models on a measured GPU (or RAM): the desktop, the
#: browser and the server's own buffers live there too.
MEASURED_SHARE = 0.9
#: How long one reading of a server's models is reused. Every local call asks,
#: and a turn makes several.
VIEW_TTL = 10.0
READ_TIMEOUT = 1.0
UNLOAD_TIMEOUT = 15.0

ACTION_NONE = "none"
ACTION_UNLOAD = "unload"
ACTION_UNLOAD_IF_REFUSED = "unload_if_refused"

#: Why, for the sentence and for a caller that branches on it.
WHY_CLOUD = "not_local"
WHY_UNREAD = "server_unread"
WHY_LOADED = "already_loaded"
WHY_ALONE = "nothing_else_loaded"
WHY_FITS = "fits_beside"
WHY_TOO_BIG = "too_big_beside"
WHY_REFUSED = "server_refused"
WHY_UNKNOWN = "room_unknown"

#: Who unloads: Pantheon, or the person in the model server's own window.
BY_PANTHEON = "pantheon"
BY_PERSON = "person"

GB = 1024 ** 3


@dataclass
class Resident:
    """A model the server has loaded."""
    model: str
    size: Optional[int]           # bytes it takes, as near as the server says
    instances: Tuple[str, ...] = ()
    embedding: bool = False


@dataclass
class ServerView:
    server: str                   # "LM Studio" / "Ollama"
    root: str
    loaded: List[Resident] = field(default_factory=list)
    sizes: Dict[str, int] = field(default_factory=dict)   # model -> bytes on disk
    can_unload: bool = False


_lock = threading.Lock()
_views: Dict[str, Tuple[Optional[ServerView], float]] = {}
_last_used: Dict[Tuple[str, str], float] = {}


# ── settings ────────────────────────────────────────────────────────────────

def unloading_on() -> bool:
    """Settings → AI → *Model hand-offs* → *Unload a model to make room*
    (`model_swap_unload`, on as shipped)."""
    try:
        from src.settings import get_setting
        return get_setting("model_swap_unload", True) is not False
    except Exception:
        return True


def _set_memory_gb() -> Optional[int]:
    try:
        from src.settings import get_setting
        value = get_setting("model_swap_memory_gb", None)
        return int(value) if value not in (None, "") and int(value) > 0 else None
    except Exception:
        return None


# ── reading the server ──────────────────────────────────────────────────────

def _root(url: str) -> str:
    parsed = urlparse(url or "")
    host = parsed.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    authority = host if parsed.port is None else f"{host}:{parsed.port}"
    return f"{parsed.scheme or 'http'}://{authority}"


def _same(a: str, b: str) -> bool:
    """One model, however the server and the endpoint list spell it (an
    Ollama `:latest`, an LM Studio publisher prefix)."""
    from src.model_context import _same_model
    return _same_model(str(a or "").removesuffix(":latest"), str(b or "").removesuffix(":latest"))


def _auth(url: str) -> Optional[Dict[str, str]]:
    try:
        from src.model_context import _endpoint_auth_headers
        return _endpoint_auth_headers(url) or None
    except Exception:
        return None


def _get_json(url: str, headers) -> Any:
    from src import paced_http
    try:
        r = paced_http.get_sync(url, timeout=READ_TIMEOUT, headers=headers,
                                follow_redirects=False, reuse=True)
        return r.json() if r.is_success else None
    except Exception:
        return None


def _read_lmstudio(root: str, headers) -> Optional[ServerView]:
    payload = _get_json(f"{root}/api/v1/models", headers)
    models = payload.get("models") if isinstance(payload, dict) else None
    if isinstance(models, list) and models and isinstance(models[0], dict) and "key" in models[0]:
        view = ServerView("LM Studio", root, can_unload=True)
        for m in models:
            if not isinstance(m, dict):
                continue
            key = str(m.get("key") or "")
            size = m.get("size_bytes") if isinstance(m.get("size_bytes"), int) else None
            if key and size:
                view.sizes[key] = size
            ids = tuple(str(i.get("id") or "") for i in (m.get("loaded_instances") or [])
                        if isinstance(i, dict) and i.get("id"))
            if ids:
                view.loaded.append(Resident(
                    key, int(size * LOAD_FACTOR) if size else None, ids,
                    embedding=str(m.get("type") or "").lower() == "embedding"))
        return view
    # LM Studio before 0.4: its list says what is loaded but not how big, and
    # it has no unload on request.
    payload = _get_json(f"{root}/api/v0/models", headers)
    models = payload.get("data") if isinstance(payload, dict) else None
    if isinstance(models, list) and models and isinstance(models[0], dict) and "state" in models[0]:
        view = ServerView("LM Studio", root, can_unload=False)
        for m in models:
            if isinstance(m, dict) and str(m.get("state") or "").lower() == "loaded":
                view.loaded.append(Resident(str(m.get("id") or ""), None,
                                            embedding=str(m.get("type") or "") == "embeddings"))
        return view
    return None


def _read_ollama(root: str, headers) -> Optional[ServerView]:
    payload = _get_json(f"{root}/api/ps", headers)
    running = payload.get("models") if isinstance(payload, dict) else None
    if not isinstance(running, list):
        return None
    view = ServerView("Ollama", root, can_unload=True)
    for m in running:
        if isinstance(m, dict) and (m.get("name") or m.get("model")):
            name = str(m.get("name") or m.get("model"))
            size = m.get("size") if isinstance(m.get("size"), int) else None
            fam = " ".join(str(x) for x in ((m.get("details") or {}).get("families") or []))
            view.loaded.append(Resident(name, size, (name,), embedding="bert" in fam.lower()))
    tags = _get_json(f"{root}/api/tags", headers)
    for m in (tags.get("models") if isinstance(tags, dict) else None) or []:
        if isinstance(m, dict) and isinstance(m.get("size"), int):
            view.sizes[str(m.get("name") or m.get("model") or "")] = m["size"]
    return view


def read(url: str, *, fresh: bool = False) -> Optional[ServerView]:
    """What the model server at `url` has loaded and how big its models are,
    or None when no LM Studio or Ollama answers there."""
    root = _root(url)
    now = time.monotonic()
    with _lock:
        hit = _views.get(root)
    if hit is not None and not fresh and hit[1] > now:
        return hit[0]
    try:
        from src.model_capability_readers import (VENDOR_GENERIC_OPENAI, VENDOR_LMSTUDIO,
                                                  VENDOR_OLLAMA, detect_vendor)
        vendor = detect_vendor(url)
    except Exception:
        vendor = ""
    headers = _auth(url)
    view = None
    if vendor == VENDOR_OLLAMA:
        view = _read_ollama(root, headers)
    elif vendor in (VENDOR_LMSTUDIO, VENDOR_GENERIC_OPENAI):
        # A local OpenAI-compatible server on another port may be either.
        view = _read_lmstudio(root, headers) or (
            _read_ollama(root, headers) if vendor == VENDOR_GENERIC_OPENAI else None)
    with _lock:
        _views[root] = (view, now + VIEW_TTL)
    return view


def forget(url: str) -> None:
    with _lock:
        _views.pop(_root(url), None)


# ── the room ────────────────────────────────────────────────────────────────

def room(url: str) -> Tuple[Optional[int], str]:
    """`(bytes, basis)`: the memory the model server at `url` may fill.
    `basis` is `set` (an admin's number), `measured` (this machine, probed),
    or `unknown`."""
    gb = _set_memory_gb()
    if gb:
        return gb * GB, "set"
    host = (urlparse(url or "").hostname or "").lower()
    from src.local_hosts import LOCAL_SERVER_NAMES
    if host not in LOCAL_SERVER_NAMES:
        return None, "unknown"
    try:
        from services.hwfit.hardware import detect_system
        system = detect_system()
    except Exception:
        return None, "unknown"
    if not isinstance(system, dict) or system.get("error") or system.get("containerized"):
        return None, "unknown"
    total = system.get("gpu_vram_gb") if system.get("has_gpu") else system.get("total_ram_gb")
    if not total:
        return None, "unknown"
    return int(float(total) * MEASURED_SHARE * GB), "measured"


# ── the decision ────────────────────────────────────────────────────────────

def _short(model: str) -> str:
    return str(model or "").rstrip("/").split("/")[-1] or str(model or "")


def _gb(value: Optional[int]) -> Optional[float]:
    return round(value / GB, 1) if value else None


def touch(url: str, model: str) -> None:
    """The model a call is about to use, for "used longest ago"."""
    with _lock:
        _last_used[(_root(url), str(model or ""))] = time.monotonic()


def _used_at(root: str, model: str) -> float:
    with _lock:
        return max((t for (r, m), t in _last_used.items() if r == root and _same(m, model)),
                   default=0.0)


def _size_of(view: ServerView, model: str) -> Optional[int]:
    for key, size in view.sizes.items():
        if _same(key, model):
            return int(size * LOAD_FACTOR)
    return None


def plan(url: str, model: str, *, refused: bool = False,
         view: Optional[ServerView] = None) -> Dict[str, Any]:
    """Whether `model` on the server at `url` needs other models unloaded
    first, without unloading anything. `refused`: the server has just refused
    to load it. The answer's `say` is the sentence to pass on."""
    out: Dict[str, Any] = {"model": model, "action": ACTION_NONE, "why": WHY_CLOUD,
                           "by": None, "server": None, "unload": [], "loaded": [],
                           "need_gb": None, "room_gb": None, "basis": None}
    try:
        from src.model_context import is_local_endpoint
        local = is_local_endpoint(url)
    except Exception:
        local = False
    if not local or not model:
        out["say"] = say(out)
        return out
    view = view if view is not None else read(url)
    if view is None:
        out["why"] = WHY_UNREAD
        out["say"] = say(out)
        return out
    out["server"] = view.server
    out["by"] = BY_PANTHEON if view.can_unload else BY_PERSON
    out["loaded"] = [{"model": r.model, "gb": _gb(r.size)} for r in view.loaded]
    if any(_same(r.model, model) for r in view.loaded):
        out["why"] = WHY_LOADED
        out["say"] = say(out)
        return out
    others = list(view.loaded)
    if not others:
        out["why"] = WHY_ALONE
        out["say"] = say(out)
        return out
    need = _size_of(view, model)
    space, basis = room(url)
    out.update(need_gb=_gb(need), room_gb=_gb(space), basis=basis)
    # Used longest ago first; an embedding model (small, and asked for on
    # every search) last.
    order = sorted(others, key=lambda r: (r.embedding, _used_at(view.root, r.model)))
    if refused:
        out.update(action=ACTION_UNLOAD, why=WHY_REFUSED,
                   unload=[r.model for r in order if not r.embedding] or [r.model for r in order])
    elif space and need and all(r.size for r in others):
        used = sum(r.size for r in others)
        if used + need <= space:
            out["why"] = WHY_FITS
        else:
            go = []
            for r in order:
                if used + need <= space:
                    break
                go.append(r)
                used -= r.size
            out.update(action=ACTION_UNLOAD, why=WHY_TOO_BIG, unload=[r.model for r in go])
    else:
        out.update(action=ACTION_UNLOAD_IF_REFUSED, why=WHY_UNKNOWN,
                   unload=[r.model for r in order if not r.embedding])
        if not out["unload"]:
            out.update(action=ACTION_NONE)
    out["say"] = say(out)
    return out


def _names(models: List[str]) -> str:
    names = [_short(m) for m in models]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def say(p: Dict[str, Any]) -> str:
    """One sentence for a hand-off, a goal's line or the IDE's picker; empty
    when there is nothing to pass on."""
    nxt, server = _short(p.get("model") or ""), p.get("server") or "the model server"
    if p.get("action") == ACTION_UNLOAD:
        gone = _names(p.get("unload") or [])
        verb = "unloads" if len(p.get("unload") or []) == 1 else "unload"
        if p.get("why") == WHY_REFUSED:
            why = f"{server} couldn't load it beside {'it' if verb == 'unloads' else 'them'}"
        else:
            why = (f"the two don't fit in the {p.get('room_gb')} GB {server} may use"
                   if p.get("room_gb") else "they don't fit together")
        if p.get("by") == BY_PERSON:
            return f"{gone} has to be unloaded in {server} before {nxt} loads: {why}."
        return f"{gone} {verb} first so {nxt} has room: {why}."
    if p.get("action") == ACTION_UNLOAD_IF_REFUSED:
        gone = _names(p.get("unload") or [])
        then = (f"Pantheon unloads {gone} and tries again" if p.get("by") == BY_PANTHEON
                else f"unload {gone} in {server} first")
        return (f"{nxt} may not fit beside {gone}: Pantheon can't see how much memory "
                f"{server} may use (Settings, AI, Model hand-offs). If {server} won't "
                f"load it, {then}.")
    return ""


# ── acting ──────────────────────────────────────────────────────────────────

def _unload(view: ServerView, model: str, url: str) -> bool:
    from src import paced_http
    headers = _auth(url)
    ok = True
    for r in view.loaded:
        if r.model != model:
            continue
        for instance in r.instances or (r.model,):
            if view.server == "LM Studio":
                target, body = f"{view.root}/api/v1/models/unload", {"instance_id": instance}
            else:
                target, body = f"{view.root}/api/generate", {"model": instance, "keep_alive": 0}
            try:
                res = paced_http.post_sync(target, json=body, headers=headers,
                                           timeout=UNLOAD_TIMEOUT, follow_redirects=False)
                ok = ok and bool(res.is_success)
            except Exception:
                ok = False
    return ok


def make_room(url: str, model: str, *, refused: bool = False) -> Optional[Dict[str, Any]]:
    """Unload what has to go for `model` to load on the server at `url`, and
    say what was done. Called inside `llm_core._local_model_slot` only, where
    no other call from this Pantheon is using the server. None when unloading
    is switched off or there is nothing to read."""
    touch(url, model)
    if not unloading_on():
        return None
    p = plan(url, model, refused=refused)
    if p["action"] != ACTION_UNLOAD or p["by"] != BY_PANTHEON:
        return p
    view = read(url)
    done = []
    for name in p["unload"]:
        if view is not None and _unload(view, name, url):
            done.append(name)
    forget(url)
    p["unloaded"] = done
    if done:
        logger.info("[model-swap] %s: unloaded %s so %s has room (%s)",
                    p["server"], ", ".join(done), model, p["why"])
    return p


def is_loaded(url: str, model: str) -> Optional[bool]:
    """`B2580`. Whether the model server at `url` says `model` is loaded now,
    read fresh (a cached reading may be from before it loaded); None when no
    LM Studio or Ollama answers there. Asked before a model the server once
    refused is refused again: a model it has loaded since is never skipped."""
    view = read(url, fresh=True)
    if view is None:
        return None
    return any(_same(r.model, model) for r in view.loaded)


def may_make_room(url: str, model: str) -> bool:
    """Whether a refused load is worth trying again: the server can unload on
    request and has another model loaded."""
    if not unloading_on():
        return False
    view = read(url)
    return bool(view and view.can_unload and any(not _same(r.model, model) for r in view.loaded))
