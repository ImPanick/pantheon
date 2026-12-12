# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2401`. Where a model call sends a person's words, and the one guard that
holds a turn to local models.

**One answer to "does this leave the house".** `locality(url)` is ``"local"``
for a model server on this machine, the Docker host, a private address or the
tailnet, or an endpoint an admin marked Local; anything else, and anything it
cannot read, is ``"cloud"``. It is `model_context.is_local_endpoint`, the
strictest of the classifiers the repo already had, and it fails closed: an
unknown host is treated as one that keeps what it is sent. Apollo's budget
(`src/apollo/budget.billed`) asks it. Cost tracking (`endpoint_resolver.
endpoint_cost_tracked`) and the reachability probe (`model_routes.
_classify_endpoint`) ask other questions — "is this billed", "may this be
probed" — and their answers are pinned host by host in
`tests/test_one_list_of_local_names.py`, so they keep them.

**One guard for the turn.** A turn that must keep to local models (a chat in
an Apollo space pinned local today, a labeled chat later) runs inside
`guard_scope(RouteGuard(...))`. Every way a turn reaches a model asks it:

* the three `llm_core` entry points (`llm_call`, `llm_call_async`,
  `stream_llm`), so a fallback or a side job that got past the lists below
  is still refused at the door;
* picture generation and editing (`src/ai_interaction.py`) and embeddings
  (`src/embeddings.py`), which do not go through `llm_core`;
* the fallback list (`src/foreground_model_routing.py`) and the side-job
  resolver (`src/task_endpoint.resolve_side_job_endpoint`), which drop what
  the guard would refuse, so a fallback is never tried only to be refused.

The guard travels with the turn's context: a task or a worker thread started
inside inherits it, as the turn policy (`src/nobody_mode.py`) does.
"""
from __future__ import annotations

import asyncio
import contextvars
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Iterator, Optional, Set, Tuple

LOCAL = "local"
CLOUD = "cloud"


def locality(url: Optional[str]) -> str:
    """``"local"`` or ``"cloud"`` for an endpoint address. No address, or one
    that cannot be read, is ``"cloud"``: the cautious side."""
    text = str(url or "").strip()
    if not text:
        return CLOUD
    try:
        from src.model_context import is_local_endpoint
        return LOCAL if is_local_endpoint(text) else CLOUD
    except Exception:  # noqa: BLE001 — unknown is treated as leaving
        return CLOUD


#: `B2416`. How far a guard lets a turn reach, loosest first. A guard's
#: ``cloud`` is one of these; ``stricter`` keeps the later of two.
CLOUD_ORDER = ("allow", "notice", "baa_only", "local_only")


@dataclass(frozen=True)
class RouteGuard:
    """What a turn is held to, and the sentence the person reads when a call
    is refused (naming the space or the labels).

    * ``local_only`` refuses every cloud endpoint (an Apollo space pinned
      local; a label whose model locality is local only).
    * ``cloud="baa_only"`` lets a cloud endpoint through only where an admin
      marked it *BAA on file* (`B2417`).
    * ``cloud="notice"`` lets a cloud provider through once the chat's owner
      has read the notice naming it for this chat (`B2416`): a labeled chat
      whose labels allow the cloud.

    ``session_id``, ``owner`` and ``label_set`` say whose labeled chat the
    turn is, so a notice is looked up for that chat and audited to it."""

    local_only: bool = True
    sentence: str = "This chat keeps to local models, so nothing in it leaves this server."
    cloud: str = ""
    session_id: Optional[str] = None
    owner: Optional[str] = None
    label_set: Optional[str] = None
    #: `B2425`. Set when a label of the chat is locked (its strict key is
    #: missing or changed): the sentence the person reads, and the turn is
    #: refused before anything is kept or sent.
    locked: str = ""
    #: `B2427`. False when a label of the chat keeps it from reaching outside
    #: Pantheon (every air-gapped label ships that way): the web, MCP servers,
    #: email and every other tool with an outside effect are withheld from the
    #: turn (`src/nobody_mode.withheld_external`).
    external_tools: bool = True
    #: What this turn has already put in the label audit, so a turn of ten
    #: model calls writes one ``cloud_send`` per provider, not ten.
    audited: Set[Tuple[str, str]] = field(default_factory=set, compare=False, hash=False, repr=False)

    @property
    def reach(self) -> str:
        """The guard's place in `CLOUD_ORDER`."""
        if self.local_only:
            return "local_only"
        return self.cloud if self.cloud in CLOUD_ORDER else "allow"

    def stricter(self, other: Optional["RouteGuard"]) -> "RouteGuard":
        if other is None:
            return self
        pick = other if CLOUD_ORDER.index(other.reach) > CLOUD_ORDER.index(self.reach) else self
        lock = self.locked or other.locked
        reach_out = self.external_tools and other.external_tools
        if (lock and not pick.locked) or pick.external_tools != reach_out:
            from dataclasses import replace
            pick = replace(pick, locked=lock or pick.locked, external_tools=reach_out)
        return pick


class RouteRefused(RuntimeError):
    """A model call the turn's guard refused before anything was sent."""

    status = 409

    def __init__(self, sentence: str):
        super().__init__(sentence)
        self.sentence = sentence


class DisclosureRequired(RouteRefused):
    """`B2416`. A labeled chat's first call to a cloud provider, before its
    owner has read the notice naming that provider. ``notice`` is what the
    composer's card shows: the provider, its name, whether a BAA is on file."""

    def __init__(self, sentence: str, notice: dict):
        super().__init__(sentence)
        self.notice = notice


_guard: contextvars.ContextVar[Optional[RouteGuard]] = contextvars.ContextVar(
    "pantheon_route_guard", default=None
)


def current_guard() -> Optional[RouteGuard]:
    """The guard of the work running now, made stricter by the labels an
    Apollo run has read so far (`B2429`, `src/apollo/label_scope.py`)."""
    guard = _guard.get()
    from src.apollo.label_scope import held_guard
    held = held_guard()
    if held is None:
        return guard
    return held.stricter(guard)


@contextmanager
def guard_scope(guard: Optional[RouteGuard]) -> Iterator[None]:
    """Run the work inside held to *guard*, made stricter than any guard it is
    already under (``None`` adds nothing)."""
    held = current_guard()
    wanted = guard.stricter(held) if guard is not None else held
    token = _guard.set(wanted)
    try:
        yield
    finally:
        try:
            _guard.reset(token)
        except ValueError:
            # Ended in another context (a streamed reply's generator closed
            # elsewhere); that context's copy goes with it.
            pass


def provider_of(url: Optional[str]) -> str:
    """`B2416`. The provider a cloud call goes to, as one stable key: the
    endpoint's host, lower case. Two endpoints at one provider share it."""
    try:
        from urllib.parse import urlparse
        return (urlparse(str(url or "")).hostname or "").lower()
    except Exception:  # noqa: BLE001
        return ""


def provider_label(url: Optional[str]) -> str:
    """The provider's name as a person reads it."""
    try:
        from src.llm_core import _provider_label
        label = _provider_label(str(url or ""))
    except Exception:  # noqa: BLE001
        label = ""
    label = (label or provider_of(url) or "this provider").strip()
    return label[:1].upper() + label[1:]


def _verdict(guard: Optional[RouteGuard], url: Optional[str]):
    """``(sentence, notice)`` for a call to *url* under *guard*: both ``None``
    when it may go; a sentence when it is refused; a notice too when what is
    missing is the owner reading which provider it goes to. Reads the
    configured endpoints and the chat's notices, so async callers run it on a
    worker thread."""
    if guard is None or guard.reach == "allow":
        return None, None
    if locality(url) != CLOUD:
        return None, None
    if guard.reach == "local_only":
        return guard.sentence, None
    if guard.reach == "baa_only":
        from src.model_context import endpoint_baa_on_file
        if endpoint_baa_on_file(url):
            return None, None
        return f"{provider_label(url)} has no BAA on file. {guard.sentence}", None
    # notice
    provider = provider_of(url)
    from src.chat_disclosures import acknowledged, notice_sentence
    if guard.session_id and acknowledged(guard.session_id, provider, person=guard.owner):
        return None, None
    from src.model_context import endpoint_baa_on_file
    notice = {
        "provider": provider,
        "provider_label": provider_label(url),
        "baa_on_file": bool(endpoint_baa_on_file(url)),
        "session_id": guard.session_id,
        "url": str(url or ""),
    }
    notice["sentence"] = notice_sentence(notice)
    return (f"{notice['provider_label']} hasn't been named to you for this chat yet. "
            "Send to it from the notice above the message box, or switch to a local model."), notice


def _audit_once(guard: RouteGuard, action: str, url: Optional[str]) -> None:
    """`B2416`. One label-audit row per turn, action and provider: what left
    (``cloud_send``) or was stopped (``local_only_refused``). Only for a
    labeled chat's guard; never the message, only where it was going."""
    if not guard.label_set:
        return
    provider = provider_of(url) or "unknown"
    if (action, provider) in guard.audited:
        return
    guard.audited.add((action, provider))
    try:
        from src.events import record_label_audit
        from src.label_policy import parse_set
        record_label_audit(action, owner=guard.owner, session_id=guard.session_id,
                           labels=parse_set(guard.label_set), actor=guard.owner,
                           detail={"provider": provider, "reach": guard.reach})
    except Exception:  # noqa: BLE001 — the audit never decides a send
        pass


def screen(guard: Optional[RouteGuard], url: Optional[str]):
    """`_verdict` at a door that sends: the same answer, and the label audit
    of what went to the cloud or was refused. Reads the database: off the
    event loop."""
    sentence, notice = _verdict(guard, url)
    if guard is not None and guard.label_set and locality(url) == CLOUD:
        if sentence is None:
            _audit_once(guard, "cloud_send", url)
        elif notice is None:
            _audit_once(guard, "local_only_refused", url)
    return sentence, notice


def refusal(url: Optional[str]) -> Optional[str]:
    """The sentence a call to *url* is refused with under the current guard,
    or ``None`` when it may go. For a door that sends (a picture): audited."""
    return screen(current_guard(), url)[0]


def allowed(url: Optional[str]) -> bool:
    """Whether the current guard lets *url* through: for lists that choose
    what to try (fallbacks, side jobs), so nothing is audited."""
    return _verdict(current_guard(), url)[0] is None


def _raise(sentence: Optional[str], notice: Optional[dict]) -> None:
    if notice is not None:
        raise DisclosureRequired(sentence or "", notice)
    if sentence:
        raise RouteRefused(sentence)


def check_route(url: Optional[str]) -> None:
    """Raise `RouteRefused` (or `DisclosureRequired`) when the current guard
    refuses *url*."""
    _raise(*screen(current_guard(), url))


async def check_route_async(url: Optional[str]) -> None:
    """`check_route` for the async doors to a model. Telling a local endpoint
    from a cloud one can read the configured endpoints from the database, so
    that read runs on a worker thread (with this context's guard), never on
    the event loop. With no guard, or one that allows the cloud, nothing is
    read at all."""
    guard = current_guard()
    if guard is None or guard.reach == "allow":
        return
    _raise(*await asyncio.to_thread(screen, guard, url))
