# SPDX-License-Identifier: AGPL-3.0-or-later
"""`B2628`. Whether this install's TLS connections get post-quantum key exchange.

The owner, 2026-12-20: *"All encryption should incorporate post-quantum btw...
since pantheon will be able to process confidential/HIPAA."*

**What carries it.** Python's `ssl` uses the OpenSSL it was built against.
OpenSSL 3.5 and later offer the hybrid group X25519MLKEM768 (ML-KEM-768, FIPS
203, with X25519) first in every default context, so a connection to a server
that supports it is safe against someone who records it today and decrypts it
later with a quantum computer, and one to a server that does not falls back to
X25519. Nothing in Pantheon narrows the default groups
(`tests/test_connections_offer_post_quantum_key_exchange.py` holds that). The
image (`python:3.14-slim`, Debian trixie) ships OpenSSL 3.5; a native install
has whatever its interpreter was built with, which is why this is measured and
shown on Admin > Keys rather than assumed. The test is one statement, in
`workstation/protocol.py`, because the workstation's installer asks it too.

**What it does not cover.** Signatures (certificates, VAPID, an identity
provider's tokens) stay classical until certificates and libraries carry
ML-DSA: a signature cannot be recorded now and broken later, so key exchange
moves first. Web Push payloads are encrypted with P-256 by the standard every
browser implements (RFC 8291), and inbound HTTPS ends at the operator's
reverse proxy; `docs/hipaa-ready.md` says what to set there.
"""
from __future__ import annotations

import ssl
from typing import Any, Dict

from workstation.protocol import HYBRID_GROUP, hybrid_key_exchange


def report() -> Dict[str, Any]:
    """For Admin > Keys: the TLS library and whether key exchange is hybrid."""
    hybrid = hybrid_key_exchange()
    return {"library": ssl.OPENSSL_VERSION, "hybrid": hybrid,
            "group": HYBRID_GROUP if hybrid else None}
