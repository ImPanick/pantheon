# SPDX-License-Identifier: AGPL-3.0-or-later
"""The secrets a machine shows when it is asked something else.

A switch prints its configuration with the hashes and community strings in it, an API
gives a container's environment, a log line holds the address a token was sent to. None
of that is a login of the vault, which `src/vault.py` takes out by its value: here it is
known by the words beside it. What a model reads may be read by whoever hosts that model,
so it is taken out before it gets there.

Best effort, by words: a secret with nothing beside it that says so is not caught.
"""

from __future__ import annotations

import re

from src import console_words as CW

HIDDEN = "••••"

#: The name of a field, a tag or a setting whose value is a secret.
NAME = re.compile(r"(pass(word|phrase|wd|code)?|secret|token|ticket|csrf|api[_-]?key|private[_-]?key|(?:pre)?[_-]?shared[_-]?key|(?:auth(?:entication)?|access|enc(?:ryption|rypted)?)"
                  r"[_-]?key|key[_-]?string|phash|wpa[\w-]{0,20}key|session(id)?|cookie|credential|authorization|jwt|bearer|psk|otp)", re.I)
#: SNMP's password. BGP has communities too, which are two numbers or a known word.
COMMUNITY = re.compile(r"(?:^|[_-])community(?:$|[_-](?:string|name|config))|communityString|(?:ro|rw)community", re.I)
_ROUTING = re.compile(r"\d+(?::\d+)+(?:[ ,]+\d+(?::\d+)+)*|no-\w+|internet|local-as|additive|blackhole|graceful-shutdown|\s*", re.I)

_KEY_BLOCK = re.compile(r"-----BEGIN [^-\n]{0,40}(?:PRIVATE|SECRET|Static)[^-\n]{0,40}-----.*?(?:-----END [^-\n]{1,80}-----|\Z)", re.S)
_CRYPT = re.compile(r"\$(?:\d{1,2}|sha\d{0,3}|y|2[aby])\$[^\s\"'<,;]+")
_LOUD = re.compile(r"((?:PASS|SECRET|TOKEN|API_?KEY|CREDENTIAL|PRIVATE_?KEY)[A-Z0-9_]{0,60}(?:=|:[ \t]{0,8}))(?!=)[^\s\"',;]+")
_SET = re.compile(r"((?:password|passwd|passphrase|secret|token|psk|(?:api|access|private|shared)[_-]?key)[\w-]{0,40}=)(?!=)([\"']?)[^\s\"',;&]+", re.I)
_OPTION = re.compile(r"(?<!\S)(--?[\w-]{0,40}(?:password|passwd|secret|token|api-?key)[ \t]{1,8})(?!-)\S+", re.I)
#: A name and a password in one word, where a program takes them that way.
_TOGETHER = re.compile(r"(\bcurl\b[^\n|;&]{0,300}?\s(?:-u|--user|--proxy-user)[ =]?[\"']?[^\s:\"']{1,64}:|\bmysql\w{0,20}\b[^\n|;&]{0,300}?\s-p"
                       r"|\bsshpass\s{1,4}-p\s{0,4}|://[^\s:/@\"']{1,64}:)(?!\s|//)[^\s\"'@]+")
_MAYBE = re.compile(r"\b(?:curl|mysql|sshpass)|://[^\s/@]{1,200}@")
_BEARER = re.compile(r"\b((?:Bearer|Basic)[ \t]{1,8})[A-Za-z0-9._~+/=-]{8,}")
_QUOTED = re.compile(r"(\"([^\"\\\n]{1,80})\"\s{0,8}:\s{0,8}\")((?:[^\"\\]|\\.)+)(?=\"|\Z)", re.S)
_TAGGED = re.compile(r"(<([\w:.-]{1,80})(?:\s[^<>]*)?>)([^<>]+)(?=</)")
#: A line somebody's log wrote: "Failed password for ada from 192.0.2.7" is what it is
#: read for, and holds none.
_LOGGED = re.compile(r"[^\n]{0,40}?\d{1,2}:\d{2}:\d{2}(?![\d:])")
#: How a line of a configuration begins, where one stands alone and is not a sentence.
_CONFIGURES = re.compile(r"\s*(?:no )?(?:enable|username|snmp|snmp-server|snmp-agent|tacacs-server|radius-server|key-string|crypto|neighbor|standby|ntp|set|/[a-z])\s", re.I)
_WIDE = re.compile(r"\s{30,}")


def said(text: str) -> str:
    """What a program or a log said, without the values that name themselves."""
    text = _CRYPT.sub(HIDDEN, _KEY_BLOCK.sub(HIDDEN, text))
    text = _SET.sub(r"\1\2" + HIDDEN, _LOUD.sub(r"\1" + HIDDEN, text))
    text = _TOGETHER.sub(r"\1" + HIDDEN, text) if _MAYBE.search(text) else text
    return _BEARER.sub(r"\1" + HIDDEN, _OPTION.sub(r"\1" + HIDDEN, text))


def shown(text: str) -> str:
    """What a device or its API gave as words: `said`, and every line of a
    configuration without what it keeps secret (`console_words.hide_secrets`), and a
    tag or a quoted name that says its value is one."""
    text = said(text)
    if "</" in text:
        text = _TAGGED.sub(lambda m: m[1] + HIDDEN if m[2].lower() == "key" or keeps(m[2], m[3]) else m[0], text)
    if '":' in text or '" :' in text:
        text = _QUOTED.sub(lambda m: m[1] + HIDDEN if keeps(m[2], m[3]) else m[0], text)
    if "\n" not in text and not _CONFIGURES.match(text):
        return text
    return "\n".join(ln if _LOGGED.match(ln) else CW.hide_secrets(_WIDE.sub(" " * 8, ln)) if _SPEAKS.search(ln) else ln for ln in text.split("\n"))


_SPEAKS = re.compile(r"pass(?:word|phrase|wd)|secret|community|key|psk|preshared|\bcak\b|\bpwd|snmp|authentication|\bmd5\b", re.I)


def keeps(name: str, value: str = "x") -> bool:
    """Whether what stands under `name` is a secret."""
    return bool(NAME.search(name)) or bool(COMMUNITY.search(name)) and not _ROUTING.fullmatch(value.strip())


__all__ = ["COMMUNITY", "HIDDEN", "NAME", "keeps", "said", "shown"]
