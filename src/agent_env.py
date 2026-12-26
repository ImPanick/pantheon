# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2470`. The environment a shell or script the agent starts on this machine gets.

Until this, the agent's host bash and python, and its background jobs, ran
with Pantheon's own environment (`{**os.environ, ...}`), so one `env` printed
every secret the server was started with: the admin password, the OAuth
client secrets, the provider and search API keys, the GitHub and workstation
tokens. A Docker install passes `.env` in exactly that way.

So a child gets only what a shell needs to run: the names on
`_PASSED`, never one whose name reads like a credential (a person who names a
variable `PATH_TOKEN` still does not hand it on), and a proxy only when its
address carries no user name or password. What a caller adds on purpose
(`TERM`, `HOME`, `$PANTHEON_PROJECTS`) is added after, by the caller.
"""

from __future__ import annotations

import os
import re
from typing import Dict, Mapping, Optional
from urllib.parse import urlsplit

# What a shell or a Python script needs from the machine to run at all.
_PASSED = frozenset({
    # POSIX
    "PATH", "LANG", "LANGUAGE", "LC_ALL", "LC_CTYPE", "LC_MESSAGES", "LC_NUMERIC",
    "LC_TIME", "LC_COLLATE", "TZ", "USER", "LOGNAME", "SHELL", "TMPDIR", "TEMP", "TMP",
    "XDG_RUNTIME_DIR", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME",
    "LD_LIBRARY_PATH",
    # Python and virtualenvs
    "PYTHONPATH", "PYTHONHOME", "PYTHONIOENCODING", "PYTHONUTF8", "VIRTUAL_ENV",
    # Windows (Git Bash and python need these to start)
    "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "OS",
    "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS",
    "USERPROFILE", "USERNAME", "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA",
    "ALLUSERSPROFILE", "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)",
    "PROGRAMW6432", "COMMONPROGRAMFILES", "COMMONPROGRAMFILES(X86)",
    # Certificates an operator's network needs
    "SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE",
    "NODE_EXTRA_CA_CERTS",
})

# Passed only when the address holds no credentials.
_PROXIES = frozenset({"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"})

# A name like this is never passed on, even when it is on `_PASSED`.
_CREDENTIAL_NAME = re.compile(
    r"KEY|TOKEN|SECRET|PASSW|PASSPHRASE|_PASS\b|_PWD\b|AUTH|CREDENTIAL|PRIVATE|COOKIE|SESSION|DATABASE_URL|DSN",
    re.IGNORECASE,
)


def _proxy_has_credentials(value: str) -> bool:
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            parts = urlsplit(part if "://" in part else "http://" + part)
        except ValueError:
            return True
        if parts.username or parts.password or "@" in (parts.netloc or ""):
            return True
    return False


def proxy_settings() -> Dict[str, str]:
    """The server's proxies as they are set, with the user name and password one
    may need. For a command of Pantheon's own that has to reach a host, never for
    one a model wrote."""
    return {name: value for name, value in os.environ.items() if name.upper() in _PROXIES}


def reads_like_a_credential(name: str) -> bool:
    """Whether a variable's NAME says its value is a secret: the one test, for
    what a child is started with and for what may be shown of its settings."""
    return bool(_CREDENTIAL_NAME.search(name or ""))


def agent_subprocess_env(extra: Optional[Mapping[str, str]] = None,
                         source: Optional[Mapping[str, str]] = None) -> Dict[str, str]:
    """The environment for a child the agent starts here.

    `source` is the parent's environment (`os.environ` when not given);
    `extra` is what the caller sets on purpose and is added last, as given.
    """
    src = os.environ if source is None else source
    env: Dict[str, str] = {}
    for name, value in src.items():
        upper = name.upper()
        if upper in _PROXIES:
            if not _proxy_has_credentials(value):
                env[name] = value
            continue
        if upper not in _PASSED or _CREDENTIAL_NAME.search(upper):
            continue
        env[name] = value
    if extra:
        env.update(extra)
    return env
