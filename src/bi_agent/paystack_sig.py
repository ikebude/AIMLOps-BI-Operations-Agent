"""Checking that a webhook call really came from Paystack.

Paystack signs webhooks two ways:

* ``Paystack-Signature: t=<unix seconds>,v1=<webhook id>:<hex>`` - HMAC-SHA512 over ``"<t>.<raw body>"``
  with the webhook signing secret (``whsec_...``) from the dashboard. Calls older than five minutes are
  refused, so a copied call can't be replayed later. Several ``v1`` entries may appear while a secret is
  being rotated; any one that matches is enough.
* The older ``x-paystack-signature: <hex>`` - HMAC-SHA512 over the raw body with the secret key. Paystack
  keeps sending it until the account's secret key is deleted, so it stays accepted as a fallback.

Pure Python, no dependencies, so every product can carry the same copy.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import List, Optional, Tuple

TOLERANCE_SECONDS = 300


def parse(header: str) -> Tuple[Optional[int], List[str]]:
    """The timestamp and the v1 signatures from a Paystack-Signature header."""
    stamp: Optional[int] = None
    sigs: List[str] = []
    for part in (header or "").split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            try:
                stamp = int(value)
            except ValueError:
                return None, []
        elif key == "v1" and value:
            sigs.append(value.rsplit(":", 1)[-1])  # "<webhook id>:<signature>"
    return stamp, sigs


def sign(raw_body: bytes, webhook_secret: str, stamp: int) -> str:
    return hmac.new(webhook_secret.encode(), f"{stamp}.".encode() + raw_body, hashlib.sha512).hexdigest()


def verify(raw_body: bytes, *, new_header: str = "", legacy_header: str = "", webhook_secret: str = "",
           secret_key: str = "", now: Optional[float] = None, tolerance: int = TOLERANCE_SECONDS) -> bool:
    if new_header and webhook_secret:
        stamp, sigs = parse(new_header)
        current = time.time() if now is None else now
        if stamp is not None and abs(current - stamp) <= tolerance:
            expected = sign(raw_body, webhook_secret, stamp)
            if any(hmac.compare_digest(expected, s) for s in sigs):
                return True
    if legacy_header and secret_key:
        expected = hmac.new(secret_key.encode(), raw_body, hashlib.sha512).hexdigest()
        return hmac.compare_digest(expected, legacy_header.strip())
    return False
