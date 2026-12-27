# SPDX-License-Identifier: AGPL-3.0-or-later
"""*Let Apollo in*: a machine on a person's map, set up for host access with one
press. `B2729`.

The owner, 2026-12-25: *"This will allow a user something SO insanely simple to
use, it would be nearly a joke"*. Until now a machine was reached by adding it
under Host access, copying a script onto it and running that as root. This does
the same with a login the person already has for it: signs in once over SSH and
runs that very script (`host_ssh.setup_script`), which makes Pantheon's own
accounts there. From then on Apollo comes in with a certificate made for each
call and never with this login.

ONLY A PERSON, AND ONLY AFTER THEY SAW THE KEY. `look` reads the machine's host
keys and trusts none. `open_up` takes the key the person said yes to, pins it,
and gives the login to nothing else: strict host key checking, post-quantum key
exchange or no connection (`host_ssh.offered_kex`).

THE LOGIN IS USED ONCE. A password goes to `ssh` through its own askpass door, in
the environment of that one process, and to `sudo` on its standard input; a key
sits in a private folder for as long as the call takes. Neither is on a command
line, in a log or in an answer, and one typed here is not kept.

WHAT IT GRANTS is what the script grants, no more: diagnose questions, and
changes a person approves one by one, with root for exactly the lines listed.
When something fails on the way, a host this made is removed again.
"""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional

from src import host_ssh as S
from src import hosts as H

logger = logging.getLogger(__name__)

SETUP_SECONDS = S.SETUP_SECONDS
SAID_MAX = 600


class WayInRefused(ValueError):
    """A sentence for the person."""

    def __init__(self, sentence: str):
        super().__init__(sentence)
        self.sentence = sentence


def _named(name: str) -> str:
    """A host's name from a thing's: lower case, digits, dots and dashes."""
    text = re.sub(r"[^a-z0-9._-]+", "-", name.lower()).strip("-._")[:H.MAX_NAME_CHARS - 3].strip("-._")
    return text if text and text != H.LOCAL_NAME else "machine"


def _refused(address: str) -> Optional[str]:
    from src import oob
    from src.agent_tools.network_tools import _refusal
    return _refusal(address) or oob.look_refusal({"address": address})


def _mine(owner: str, entry: Dict[str, Any], admin: bool) -> Optional[Dict[str, Any]]:
    """The SSH host this machine already is, when it is this person's to set up."""
    return next((h for h in H.list_hosts(owner, admin=admin) if h["name"] == entry.get("host") and h["backend"] == "ssh"
                 and (admin or (h.get("owner") or "").lower() == owner.lower())), None)


async def look(owner: str, entry: Dict[str, Any], port: Any, *, admin: bool) -> Dict[str, Any]:
    """The machine's keys, for the person to compare, and what it may run as
    root now. Nothing is trusted yet."""
    address = entry["at"]
    refused = await asyncio.to_thread(_refused, address)
    if refused:
        raise WayInRefused(refused)
    try:
        host, number = H.ssh_target(address, port)
        keys = await S.scan(host, number)
        await asyncio.to_thread(S.offered_kex)
    except (H.HostError, S.SSHError) as e:
        raise WayInRefused(str(e)) from None
    there = await asyncio.to_thread(_mine, owner, entry, admin)
    options = (there or {}).get("options") or {}
    return {"keys": keys, "elevate": options.get("elevate") or [], "any_root": options.get("any_root") is True,
            # A machine nobody set up yet: the page offers it ticked, in sight.
            "root_reads": options.get("root_reads") is True if there else True}


# The script arrives on standard input, by its length, and then the password on a
# line of its own: `dd` one byte at a time reads exactly the script and no more.
_REMOTE = ('umask 077; d=$(mktemp -d) || exit 97; trap \'rm -rf "$d"\' EXIT; '
           'dd bs=1 count={size} of="$d/setup" 2>/dev/null; '
           'if [ "$(id -u)" = 0 ]; then sh "$d/setup"; '
           'elif command -v sudo >/dev/null 2>&1; then sudo -k; sudo -S -p "" sh "$d/setup"; '
           'else echo "This account is not root and there is no sudo here." >&2; exit 98; fi')


async def _sign_in(host: Dict[str, Any], login: Dict[str, str], script: str) -> Dict[str, Any]:
    """Run `script` on `host` as root, signed in with `login`, once."""
    secret = login["secret"]
    by_key = "PRIVATE KEY-----" in secret
    kex = await asyncio.to_thread(S.offered_kex)
    tmp = Path(await asyncio.to_thread(tempfile.mkdtemp, "", "pantheon-way-in-"))
    try:
        (tmp / "known_hosts").write_text(S._known_hosts_line(host) + "\n")
        env = S._clean_env()
        if by_key:
            S._write_private(tmp / "id", secret.strip() + "\n")
            how = ["-o", "BatchMode=yes", "-o", "PubkeyAuthentication=yes", "-o", f"IdentityFile={tmp / 'id'}",
                   "-o", "PasswordAuthentication=no", "-o", "KbdInteractiveAuthentication=no"]
        else:
            ask = tmp / "ask"
            ask.write_text("#!/bin/sh\nprintf '%s\\n' \"$PANTHEON_ASK\"\n")
            ask.chmod(0o700)
            env.update(SSH_ASKPASS=str(ask), SSH_ASKPASS_REQUIRE="force", DISPLAY=":0", PANTHEON_ASK=secret)
            how = ["-o", "PubkeyAuthentication=no", "-o", "NumberOfPasswordPrompts=1",
                   "-o", "PreferredAuthentications=password,keyboard-interactive"]
        body = script.encode()
        port = int((host.get("options") or {}).get("port") or 22)
        argv = [S._bin("ssh") or "ssh", "-F", os.devnull, "-T", "-o", "IdentitiesOnly=yes", "-o", "IdentityAgent=none", *how,
                "-o", f"UserKnownHostsFile={tmp / 'known_hosts'}", "-o", f"GlobalKnownHostsFile={os.devnull}",
                "-o", f"HostKeyAlias=pantheon-{host['id']}", "-o", "StrictHostKeyChecking=yes", "-o", "UpdateHostKeys=no",
                "-o", "CheckHostIP=no", "-o", f"KexAlgorithms={','.join(kex)}", "-o", "ForwardAgent=no",
                "-o", "ForwardX11=no", "-o", "ClearAllForwardings=yes", "-o", "PermitLocalCommand=no",
                "-o", f"ConnectTimeout={S.CONNECT_SECONDS}", "-o", "LogLevel=INFO", "-p", str(port),
                "-l", login["username"], "--", str(host["address"]),
                "sh -c " + shlex.quote(_REMOTE.format(size=len(body)))]
        proc = await asyncio.create_subprocess_exec(*argv, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, env=env)
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(body + (b"" if by_key else secret.encode() + b"\n")), timeout=SETUP_SECONDS)
        except asyncio.TimeoutError:
            proc.kill()
            await proc.wait()
            return {"code": 124, "said": f"It did not finish within {SETUP_SECONDS} seconds."}
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    from src.vault import scrub
    said = scrub(err.decode(errors="replace") + "\n" + out.decode(errors="replace"), [secret])
    return {"code": proc.returncode, "said": said.strip()}


def _why(name: str, who: str, code: int, said: str, host: Dict[str, Any]) -> str:
    low = said.lower()
    if code == 255:
        if "permission denied" in low or "too many authentication" in low:
            return (f"“{name}” did not take that login for “{who}”. Some machines let nobody sign in with a password, or "
                    "not as root.")
        return S._say_failure(code, "\n".join(ln for ln in said.splitlines() if "permanently added" not in ln.lower()), host)
    if "incorrect password" in low or "a password is required" in low or "sorry, try again" in low:
        return f"“{who}” got in, and sudo there wants another password or does not allow it."
    if "not in the sudoers" in low or code == 98:
        return f"“{who}” got in, but may not act as root there, which the setup needs once."
    last = next((ln for ln in reversed(said.splitlines()) if ln.strip()), "it gave no reason")
    return f"The setup stopped on “{name}”: {last[:SAID_MAX]}"


async def open_up(owner: str, entry: Dict[str, Any], *, key: str, port: Any, login: Dict[str, str], elevate: List[str],
                  origin: str, admin: bool, any_root: bool = False, root_reads: bool = False) -> Dict[str, Any]:
    """Set up `entry`'s machine with `login`, once: `{host, sentence}`, or
    `WayInRefused` with nothing left behind."""
    if not login.get("username") or not login.get("secret"):
        raise WayInRefused("It needs the user name and the password (or private key) of an account on that machine.")
    refused = await asyncio.to_thread(_refused, entry["at"])
    if refused:
        raise WayInRefused(refused)
    if admin and not await asyncio.to_thread(S.trusted_ca_lines):
        await asyncio.to_thread(S.make_ca)      # the install's own certificate authority, as SSH's setup makes it
    there = await asyncio.to_thread(_mine, owner, entry, admin)
    made = there is None
    before = None if made else {"backend": "ssh", "address": there["address"], "port": there["options"].get("port"),
                                "host_key": there["options"].get("host_key"),
                                "elevate": there["options"].get("elevate") or [],
                                # Taking it back holds, whatever became of the setup.
                                "any_root": any_root and there["options"].get("any_root") is True,
                                "root_reads": root_reads and there["options"].get("root_reads") is True}
    try:
        data = {"backend": "ssh", "address": entry["at"], "port": port, "host_key": key, "elevate": elevate, "any_root": any_root,
                "root_reads": root_reads}
        if made:
            taken = {h["name"] for h in await asyncio.to_thread(H.list_hosts, None, admin=True)}
            base, n = _named(entry["name"]), 2
            name = base
            while name in taken:
                name, n = f"{base}-{n}", n + 1
            host = await asyncio.to_thread(H.save_host, {**data, "name": name, "owner": owner})
        else:
            host = await asyncio.to_thread(H.save_host, data, there["id"])
        script = await asyncio.to_thread(S.setup_script, host, origin)
    except (H.HostError, S.SSHError) as e:
        raise WayInRefused(str(e)) from None
    try:
        got = await _sign_in(host, login, script)
        if got["code"] != 0:
            raise WayInRefused(_why(entry["name"], login["username"], got["code"], got["said"], host))
        answered = await H.verbs(host)
        if answered.get("error"):
            raise WayInRefused(f"The setup ran, and “{entry['name']}” does not answer yet: {answered['error']}")
    except (WayInRefused, S.SSHError, OSError) as e:
        if made:
            await asyncio.to_thread(H.delete_host, host["id"])
        else:       # the way in it had is the way in it keeps
            kept = await asyncio.to_thread(H.save_host, before, there["id"])
            await asyncio.to_thread(H.audit_root, owner, kept, there)
        raise WayInRefused(str(e) if isinstance(e, (WayInRefused, S.SSHError)) else "SSH could not start here.") from None
    await asyncio.to_thread(H._audit, "host_registered" if made else "host_changed", owner, host,
                            detail={"backend": "ssh", "how": "let in from the map, with a login used once"})
    await asyncio.to_thread(H.audit_root, owner, host, there)
    changes = await asyncio.to_thread(H.may_change, host, owner, admin=admin)
    return {"host": host["name"], "made": made, "sentence": f"Apollo is in. It answers {len(answered.get('verbs') or [])} questions about “{entry['name']}”"
            + (", and runs a command there only when you say yes to it." if changes else
               ". It can look and not change anything: an admin turns on “Fix hosts” for your account.")}


__all__ = ["WayInRefused", "look", "open_up"]
