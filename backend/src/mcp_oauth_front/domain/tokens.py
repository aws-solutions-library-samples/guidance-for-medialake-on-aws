"""Signed and sealed values the front round-trips through browsers and clients.

Three kinds, none of which is a credential for anything:

* **state** (MACed): rides through Cognito's ``state`` parameter and back; binds the
  sign-in to the browser (nonce cookie), the client, the redirect and the client's state.
* **DCR client id** (MACed): a stateless registration, ``dcr.<payload>.<mac>``.
* **wrapped code** (sealed): the Cognito authorization code, bound to the client and
  redirect it was issued for, handed to the client as *its* code. Only the front can open
  it, and only the holder of the PKCE verifier can redeem what is inside.

The signer and sealer are injected (KMS in production, a local key in tests), so this
module stays pure.
"""

from __future__ import annotations

import base64
import json
import time
from dataclasses import dataclass
from typing import Any, Protocol


class Signer(Protocol):
    def mac(self, data: bytes) -> bytes: ...
    def verify(self, data: bytes, mac: bytes) -> bool: ...


class Sealer(Protocol):
    def seal(self, data: bytes, context: str) -> bytes: ...
    def unseal(self, blob: bytes, context: str) -> bytes | None: ...


def _b64e(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def _b64d(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass(frozen=True)
class Tokens:
    signer: Signer
    sealer: Sealer

    # --- MACed blobs -------------------------------------------------------
    def sign(self, payload: dict[str, Any], ttl_ms: int) -> str:
        body = dict(payload, exp=now_ms() + ttl_ms)
        p = _b64e(json.dumps(body, separators=(",", ":"), sort_keys=True).encode())
        return f"{p}.{_b64e(self.signer.mac(p.encode()))}"

    def open_signed(self, token: str | None) -> dict[str, Any] | None:
        """The payload, or ``None`` when the MAC is wrong or the blob expired."""
        if not token or token.count(".") != 1:
            return None
        p, m = token.split(".")
        try:
            if not self.signer.verify(p.encode(), _b64d(m)):
                return None
            body = json.loads(_b64d(p))
        except (ValueError, json.JSONDecodeError):
            return None
        if not isinstance(body, dict) or body.get("exp", 0) < now_ms():
            return None
        return body

    # --- sealed blobs --------------------------------------------------------
    #: The code handed to the client after consent.
    CODE_CONTEXT = "mcp-oauth-code"
    #: The Cognito code held in the consent form while the user decides. A different
    #: KMS encryption context from the client code, so a held value pasted into
    #: ``/token`` does not redeem: consent is a step, not a formality.
    HELD_CONTEXT = "mcp-oauth-held"

    def wrap_code(
        self, payload: dict[str, Any], ttl_ms: int, *, context: str = CODE_CONTEXT
    ) -> str:
        body = dict(payload, exp=now_ms() + ttl_ms)
        raw = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
        return _b64e(self.sealer.seal(raw, context))

    def unwrap_code(
        self, code: str | None, *, context: str = CODE_CONTEXT
    ) -> dict[str, Any] | None:
        if not code:
            return None
        try:
            raw = self.sealer.unseal(_b64d(code), context)
            if raw is None:
                return None
            body = json.loads(raw)
        except (ValueError, json.JSONDecodeError):
            return None
        if not isinstance(body, dict) or body.get("exp", 0) < now_ms():
            return None
        return body


# --- DCR client ids ----------------------------------------------------------

DCR_PREFIX = "dcr."


def make_dcr_client_id(
    tokens: Tokens, family: str, redirect_uris: list[str], client_name: str
) -> str:
    # No expiry on a registration: ``exp`` far in the future keeps one code path.
    return DCR_PREFIX + tokens.sign(
        {"f": family, "r": sorted(redirect_uris), "n": client_name[:64], "iat": now_ms()},
        ttl_ms=10 * 365 * 24 * 3600 * 1000,
    )


def open_dcr_client_id(tokens: Tokens, client_id: str) -> dict[str, Any] | None:
    if not client_id.startswith(DCR_PREFIX):
        return None
    return tokens.open_signed(client_id[len(DCR_PREFIX) :])
