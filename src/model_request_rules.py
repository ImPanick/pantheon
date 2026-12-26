# SPDX-License-Identifier: AGPL-3.0-or-later
"""What a hosted model will and will not take in a request (`B2941`).

A sampling field one model accepts, the next one from the same company answers
with HTTP 400: Anthropic takes no `temperature` from Claude 4.7 on, in every
family; OpenAI's reasoning models take no `max_tokens`; Moonshot fixes the
temperature of every Kimi from K2.5 on; xAI's reasoning models take no
penalties. Pantheon knew some of these by name, each in its own place, and a
name it did not know was a model that could not answer at all.

Two things live here, and nothing about any one provider's transport:

* **Names, read once** (`Law 7`): :func:`claude_version` and the few facts that
  follow from a version, asked by the payload builders, the effort ladder and
  the context table alike, so a new Claude is one rule and not four lists.
* **What a provider said** (:func:`learn_from_refusal`): a 400 that names a
  field this request carried, and says the model does not take it, is remembered
  for that address and model, and the request goes out again without it. A model
  released after this file was written needs no release of Pantheon to answer.
  The same move `openai_responses.learn_from_refusal` makes for a model served
  only by another API.

And the third way the same calls came back with nothing: a model that reasons
before it answers spends the reply's own `max_tokens` on the reasoning. A side
call that asks for a yes in 20 tokens got HTTP 200 and an empty string.
:func:`with_reasoning_room` leaves room for both.
"""
from __future__ import annotations

import re
import threading
import time
from typing import Dict, Optional, Set, Tuple

# ── names ───────────────────────────────────────────────────────────────────

# `(?<![a-z])` keeps "octopus-4-8" from being an Opus. Both numbers are capped
# at two digits with no digit after, so a snapshot date is never a version:
# `claude-opus-4-20250514` is 4.0, not 4.20250514.
_CLAUDE_RE = re.compile(
    r"(?<![a-z])(opus|sonnet|haiku|fable|mythos)[-_]?(\d{1,2})(?!\d)(?:[-_.](\d{1,2})(?!\d))?")
# The first numbering put the version before the family: `claude-3-5-sonnet`.
_CLAUDE_OLD_RE = re.compile(
    r"claude[-_](\d)(?:[-_.](\d))?[-_](opus|sonnet|haiku)(?![a-z])")
# A model *named* Claude, not one named after it: `anthropic/claude-opus-5` and
# `us.anthropic.claude-opus-5-v1:0`, not `Qwen3-Claude-Opus-4.7-Distill`.
_CLAUDE_NAME_RE = re.compile(r"^(?:[a-z]{2,6}(?:-[a-z]{2,4})?\.)?(?:anthropic\.)?claude[-_.]")


def _bare(model) -> str:
    return model.strip().lower().rsplit("/", 1)[-1] if isinstance(model, str) else ""


def is_claude_name(model) -> bool:
    """Whether this id names a Claude model, on any host that serves one."""
    return bool(_CLAUDE_NAME_RE.match(_bare(model)))


def claude_version(model) -> Optional[Tuple[str, Tuple[int, int]]]:
    """`("opus", (4, 7))` for a Claude id, or None when it names no version."""
    if not isinstance(model, str) or not model:
        return None
    m = model.lower()
    old = _CLAUDE_OLD_RE.search(m)
    if old:
        return old.group(3), (int(old.group(1)), int(old.group(2) or 0))
    new = _CLAUDE_RE.search(m)
    if new:
        return new.group(1), (int(new.group(2)), int(new.group(3) or 0))
    # The first of its line carries no number: `claude-mythos-preview`.
    if re.search(r"(?<![a-z])mythos[-_]preview", m):
        return "mythos", (5, 0)
    return None


def claude_takes_no_sampling(model) -> bool:
    """Claude 4.7 and later take no `temperature`, `top_p` or `top_k`.

    Anthropic: *"Setting temperature, top_p, or top_k returns a 400 error"*, of
    every model after 4.6. It was read here as Opus alone, so Sonnet 5, Haiku
    5.5 and Fable refused every call that carried a temperature: scheduled
    tasks, Deep Research and the endpoint test."""
    found = claude_version(model)
    return bool(found and found[1] >= (4, 7))


def claude_thinks_first(model) -> bool:
    """Claude models that reason before answering when nothing is asked of them:
    every one from 5.0 on. 4.6 to 4.8 do so only when a request says so."""
    found = claude_version(model)
    return bool(found and found[1] >= (5, 0))


#: What a request that sets no length asks a Claude for. The API has no "as long
#: as it takes": it wants a number. 4,096 was that number for every model, and
#: from 5.0 on the reasoning comes out of it first.
CLAUDE_UNSET_LENGTH = 4096
CLAUDE_UNSET_LENGTH_LONG = 32_000


def claude_unset_length(model) -> int:
    """The `max_tokens` for a Claude when nobody chose one. Every model from 4.6
    on writes up to 128,000 tokens in a 1M window; an older one keeps the number
    it had, because there the length is taken out of a 200K window."""
    found = claude_version(model)
    return CLAUDE_UNSET_LENGTH_LONG if found and found[1] >= (4, 6) else CLAUDE_UNSET_LENGTH


def claude_window(model) -> Optional[int]:
    """The input window of a model *named* Claude: 1M from 4.6 on, 200K before."""
    if not is_claude_name(model):
        return None
    found = claude_version(model)
    if not found:
        return None
    return 1_000_000 if found[1] >= (4, 6) else 200_000


# OpenAI's own ids. `gpt-4.5` is no reasoning model and still takes only
# `max_completion_tokens`; `gpt-5-chat` and its kind answer without reasoning.
# Azure writes 3.5 as `gpt-35-turbo` and some gateways 4.1 as `gpt-41`, so a
# two-digit number is a version only from 10 to 29.
GPT_NEW = r"gpt-(?:[5-9]|[12]\d)(?!\d)"
_OPENAI_COMPLETION_RE = re.compile(r"(?:^|/)(?:o\d(?!\d)|gpt-4\.5(?!\d)|" + GPT_NEW + ")")
_OPENAI_REASONS_RE = re.compile(r"(?:^|/)(?:o\d(?!\d)|" + GPT_NEW + r")(?!.*[-_.]chat)")


def openai_takes_max_completion_tokens(model) -> bool:
    return bool(isinstance(model, str) and _OPENAI_COMPLETION_RE.search(model.lower()))


def openai_reasons_first(model) -> bool:
    return bool(isinstance(model, str) and _OPENAI_REASONS_RE.search(model.lower()))


_KIMI_RE = re.compile(r"^kimi-k(\d{1,2})(?:\.(\d)(?!\d))?(?:$|[-_:.])")


def kimi_fixes_sampling(model) -> bool:
    """Moonshot's own API fixes the sampling of every Kimi from K2.5 on and
    refuses any other value: 1.0 while thinking, 0.6 for K2.5/K2.6 without."""
    found = _KIMI_RE.match(_bare(model))
    return bool(found and (int(found.group(1)), int(found.group(2) or 0)) >= (2, 5))


# ── what a provider said ────────────────────────────────────────────────────

#: The fields a request can go without and still ask the same thing.
SAMPLING_FIELDS = ("temperature", "top_p", "top_k", "min_p", "typical_p",
                   "repeat_penalty", "repetition_penalty",
                   "presence_penalty", "frequency_penalty", "stop", "seed")

_LENGTH, _LENGTH_NEW = "max_tokens", "max_completion_tokens"

# "This model does not take it", in the words providers use. A value out of
# range is a different refusal ("must be between 0 and 2"): the field is taken,
# the person's number is wrong, and dropping it silently would hide that.
_NOT_TAKEN = re.compile(
    r"unsupported|not support|n't support|deprecated|not (?:permitted|allowed|available|accepted)"
    r"|only (?:the )?default|only [\d.]+ is|extra (?:inputs|fields)"
    r"|unknown (?:parameter|argument|field|name)|unrecogni[sz]ed|unexpected (?:keyword|field|parameter)"
    r"|no longer|removed|cannot both|can(?:not|'t) be (?:set|used|specified)|may only be set|is fixed", re.I)
_OUT_OF_RANGE = re.compile(
    r"between|less than|greater than|at (?:most|least)|in (?:the )?range|out of range|[<>]=?|[≤≥]", re.I)
#: How far from the field's name the words may stand. A server that echoes the
#: whole request back in its error names every field; only the one the sentence
#: is about sits beside the words.
_NEAR = 90

# A refusal that hangs on the rest of the request, not on the model alone.
_CONDITIONAL = re.compile(r"\b(?:when|while|if|unless|together|with (?:extended )?thinking)\b|cannot both|can't both|both\b", re.I)
_BOTH = re.compile(r"\bboth\b|only one of", re.I)

# `"temperature": 0.3`, `temperature=0.3`: a request read back, not a sentence
# about the field; unless it lists what is not supported, as LiteLLM does.
_READ_BACK = re.compile(r"[\s\\'\"`]*[:=]\s*(?:-?\d|null|true|false|none)", re.I)
_LISTED = re.compile(r"support\w*\s+(?:\w+\s+)?param\w*\s*:?\s*[\[{(][^\])]*$", re.I)

#: How long a refusal is believed. A server can be given another model under the
#: same name or a newer version, and a person can edit an endpoint: asking again
#: costs one refused request. One that hung on the rest of the request is kept
#: only for the request that goes again.
LEARNED_FOR_S = 60 * 60.0
CONDITIONAL_FOR_S = 30.0

#: `(address, model)` -> field -> when it stops being believed (monotonic).
_LEARNED: Dict[Tuple[str, str], Dict[str, float]] = {}
_LOCK = threading.Lock()


def _key(target_url: str, model: str) -> Tuple[str, str]:
    return (target_url or "").rstrip("/"), str(model or "")


def _camel(field: str) -> str:
    head, *rest = field.split("_")
    return head + "".join(part.title() for part in rest)


def _refused_fields(text: str, sent) -> Set[str]:
    """The fields of `sent` that `text` says this model does not take."""
    out: Set[str] = set()
    for field in sent:
        # "stop" and "seed" are also words, so those two count only when quoted.
        names = {field, _camel(field)}
        if field in ("stop", "seed"):
            pattern = r"[`'\"\\]" + field + r"[`'\"\\]"
        else:
            pattern = r"(?<![A-Za-z_])(?:" + "|".join(re.escape(n) for n in sorted(names)) + r")(?![A-Za-z_])"
        for hit in re.finditer(pattern, text):
            if _READ_BACK.match(text, hit.end()) and not _LISTED.search(text[max(0, hit.start() - _NEAR): hit.start()]):
                continue
            around = text[max(0, hit.start() - _NEAR): hit.end() + _NEAR]
            words = _NOT_TAKEN.search(around)
            if words and not (_OUT_OF_RANGE.search(around)
                              and not re.search(r"only|unsupported|not support|deprecated", around, re.I)):
                out.add(field)
                break
    return out


def learn_from_refusal(target_url: str, model: str, status: int, body, payload) -> bool:
    """Remember the fields a 400 says this model does not take. True when the
    answer named one this request carried, so the request is worth sending again
    (:func:`apply_learned` takes it out first, which is what ends it: the next
    refusal cannot name it). True as well for a field another request learned a
    moment ago: this one was already on its way with it."""
    if status not in (400, 422) or not isinstance(payload, dict):
        return False
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    text = str(body or "")
    if not text:
        return False
    refused = _refused_fields(text, [f for f in SAMPLING_FIELDS if f in payload])
    if len(refused) > 1 and _BOTH.search(text):   # either one is fine: the first stays
        refused.discard(next(f for f in SAMPLING_FIELDS if f in refused))
    key, now = _key(target_url, model), time.monotonic()
    with _LOCK:
        known = _LEARNED.setdefault(key, {})
        # OpenAI: *"Unsupported parameter: 'max_tokens' is not supported with
        # this model. Use 'max_completion_tokens' instead."* Only where the
        # answer names the field to use. And the other way round, for a server
        # older than the new name; never back and forth.
        if _LENGTH in payload and _LENGTH_NEW in text and known.get(_LENGTH_NEW, 0) <= now \
                and _refused_fields(text, [_LENGTH]):
            refused.add(_LENGTH)
        elif _LENGTH_NEW in payload and known.get(_LENGTH, 0) <= now and _refused_fields(text, [_LENGTH_NEW]):
            refused.add(_LENGTH_NEW)
        lasts = CONDITIONAL_FOR_S if _CONDITIONAL.search(text) else LEARNED_FOR_S
        for field in refused:
            known[field] = max(known.get(field, 0), now + lasts)
    return bool(refused)


def learned(target_url: str, model: str) -> frozenset:
    """The fields this address has said `model` does not take."""
    now = time.monotonic()
    with _LOCK:
        return frozenset(f for f, until in _LEARNED.get(_key(target_url, model), {}).items() if until > now)


def apply_learned(payload: Dict, target_url: str, model: str) -> Dict:
    """Take out of `payload`, in place, what this address refused before."""
    for field in learned(target_url, model):
        if field in (_LENGTH, _LENGTH_NEW):
            if field in payload:
                payload[_LENGTH_NEW if field == _LENGTH else _LENGTH] = payload.pop(field)
        elif field in payload:
            del payload[field]
    return payload


# ── room to reason ──────────────────────────────────────────────────────────

#: The least a request asks a model that reasons inside its reply's length. It
#: is a ceiling, not a target: a model that needs 40 tokens is billed for 40.
REASONING_ROOM = 16_000

#: What a model was given room for, where asking showed it: `REASONING_ROOM`, a
#: smaller number its server stated, or 0 where the server takes no more than
#: it was asked. Until then a name may say so (`reasons_in_the_reply`).
_ROOM: Dict[Tuple[str, str], int] = {}

# "supports at most 8192 completion tokens", "must be less than or equal to
# `8192`", "the valid range of max_tokens is [1, 8192]".
_STATED_CAP = re.compile(
    r"(?:at most|less than or equal to|no more than|up to|maximum (?:value )?(?:of|is|allowed)|<=|≤|\[\s*[01]\s*,)"
    r"\D{0,24}(\d{2,6})(?!\d)", re.I)


def reasons_in_the_reply(target_url: str, model: str, provider: str) -> bool:
    """Whether this model's reasoning is counted against `max_tokens`: by name
    where the provider documents it, or because it has answered so."""
    if _ROOM.get(_key(target_url, model)):
        return True
    if provider == "anthropic" or is_claude_name(model):
        return claude_thinks_first(model)
    return openai_reasons_first(model)


def with_reasoning_room(target_url: str, model: str, provider: str, asked):
    """`asked`, or the room a reasoning model needs to reach an answer that
    long. For a length Pantheon chose for a side call; a number a person set is
    their ceiling and is not passed here."""
    if not asked or asked < 0 or not reasons_in_the_reply(target_url, model, provider):
        return asked
    return max(asked, _ROOM.get(_key(target_url, model), REASONING_ROOM))


def give_room(payload: Dict, room: int) -> None:
    """Set this payload's own length field, whatever it is called, to `room`."""
    for field in (_LENGTH, _LENGTH_NEW, "max_output_tokens"):
        if field in payload:
            payload[field] = room


def learn_room(target_url: str, model: str, room: int) -> None:
    """Asked with `room`, this model answered."""
    _ROOM[_key(target_url, model)] = room


def room_refused(target_url: str, model: str, body, sent: int, asked: int, servable=None) -> int:
    """The length to send instead, now that `sent`, which Pantheon had raised
    from `asked`, came back refused: what the server says it can serve, or what
    was asked. Kept, so the next side call is not refused as well."""
    room = int(servable or 0)
    if not room:
        stated = [int(n) for n in _STATED_CAP.findall(str(body or ""))]
        room = max((n for n in stated if n < sent), default=0)
    if room <= asked:
        room = 0
    _ROOM[_key(target_url, model)] = room
    return room or asked


def cut_before_answering(data) -> bool:
    """Whether a finished, non-streamed answer stopped at its length."""
    if not isinstance(data, dict):
        return False
    if data.get("stop_reason") == "max_tokens":
        return True
    choices = data.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    return isinstance(first, dict) and str(first.get("finish_reason") or "").lower() in ("length", "max_tokens")


def forget() -> None:
    """Everything learned this run, dropped (an endpoint was changed; tests)."""
    with _LOCK:
        _LEARNED.clear()
        _ROOM.clear()
