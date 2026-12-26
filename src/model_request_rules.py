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
_CLAUDE_NAME_RE = re.compile(r"^(?:[a-z]{2,6}\.)?(?:anthropic\.)?claude[-_.]")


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
_OPENAI_COMPLETION_RE = re.compile(r"(?:^|/)(?:o\d|gpt-4\.5|gpt-(?:[5-9]|\d\d))(?![0-9])")
_OPENAI_REASONS_RE = re.compile(r"(?:^|/)(?:o\d|gpt-(?:[5-9]|\d\d))(?![0-9])(?!.*[-_.]chat)")


def openai_takes_max_completion_tokens(model) -> bool:
    return bool(isinstance(model, str) and _OPENAI_COMPLETION_RE.search(model.lower()))


def openai_reasons_first(model) -> bool:
    return bool(isinstance(model, str) and _OPENAI_REASONS_RE.search(model.lower()))


_KIMI_RE = re.compile(r"^kimi-k(\d{1,2})(?:\.(\d))?(?:$|[-_:.])(?!\d)")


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

_LEARNED: Dict[Tuple[str, str], Set[str]] = {}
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
    (:func:`apply_learned` takes it out). A second refusal of the same request
    teaches nothing new and is the caller's to report."""
    if status not in (400, 422) or not isinstance(payload, dict):
        return False
    if isinstance(body, bytes):
        body = body.decode("utf-8", errors="replace")
    text = str(body or "")
    if not text:
        return False
    refused = _refused_fields(text, [f for f in SAMPLING_FIELDS if f in payload])
    # OpenAI: *"Unsupported parameter: 'max_tokens' is not supported with this
    # model. Use 'max_completion_tokens' instead."* Only where the answer names
    # the field to use: a model with no length field at all is not that.
    if _LENGTH in payload and _LENGTH_NEW in text and _refused_fields(text, [_LENGTH]):
        refused.add(_LENGTH)
    if not refused:
        return False
    with _LOCK:
        known = _LEARNED.setdefault(_key(target_url, model), set())
        if refused <= known:
            return False
        known |= refused
    return True


def learned(target_url: str, model: str) -> frozenset:
    """The fields this address has said `model` does not take."""
    return frozenset(_LEARNED.get(_key(target_url, model), ()))


def apply_learned(payload: Dict, target_url: str, model: str) -> Dict:
    """Take out of `payload`, in place, what this address refused before."""
    for field in learned(target_url, model):
        if field == _LENGTH:
            if _LENGTH in payload:
                payload[_LENGTH_NEW] = payload.pop(_LENGTH)
        elif field in payload:
            del payload[field]
    return payload


# ── room to reason ──────────────────────────────────────────────────────────

#: The least a request asks a model that reasons inside its reply's length. It
#: is a ceiling, not a target: a model that needs 40 tokens is billed for 40.
REASONING_ROOM = 16_000

_REASONS: Set[Tuple[str, str]] = set()


def reasons_in_the_reply(target_url: str, model: str, provider: str) -> bool:
    """Whether this model's reasoning is counted against `max_tokens`: by name
    where the provider documents it, or because it has answered so."""
    if _key(target_url, model) in _REASONS:
        return True
    if provider == "anthropic" or is_claude_name(model):
        return claude_thinks_first(model)
    return openai_reasons_first(model)


def with_reasoning_room(target_url: str, model: str, provider: str, asked):
    """`asked`, or the room a reasoning model needs to reach an answer that
    long. For a length Pantheon chose for a side call; a number a person set is
    their ceiling and is not passed here."""
    if not asked or asked < 0 or asked >= REASONING_ROOM:
        return asked
    return REASONING_ROOM if reasons_in_the_reply(target_url, model, provider) else asked


def learn_reasoning(target_url: str, model: str, sent) -> bool:
    """A reply cut at its length with nothing in it: this model spent `sent` on
    reasoning. True when asking again with room is new."""
    key = _key(target_url, model)
    if not sent or sent >= REASONING_ROOM or key in _REASONS:
        return False
    _REASONS.add(key)
    return True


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
    """Everything learned this run, dropped (a changed endpoint; tests)."""
    with _LOCK:
        _LEARNED.clear()
        _REASONS.clear()
