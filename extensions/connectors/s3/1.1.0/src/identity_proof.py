"""Signed caller identity for service-to-service calls (signed service identity).

Every Media Lake API method sits behind the custom REQUEST authorizer, and API
Gateway does not verify SigV4 on a CUSTOM-authorized method: the request's own
signature proves nothing to the authorizer, and the caller's role never reaches
it (``requestContext.identity.userArn`` is empty). Left there, a service caller
could only be identified by the unsigned ``X-Source-Service`` header — which
anyone able to reach the API can write.

So every service call also carries, in :data:`IDENTITY_PROOF_HEADER`, a
presigned ``sts:GetCallerIdentity`` request. The authorizer forwards it to STS,
STS verifies the signature and answers with the caller's role ARN, and the
authorizer resolves that role to a service record (or, for a provisioned
pipeline or connector role, to its tenant). This is the proof HashiCorp Vault's
AWS IAM auth and the Kubernetes aws-iam-authenticator use; it needs no IAM
permission on either side.

Audience binding. The presign covers an :data:`AUDIENCE_HEADER` whose value is
the host the call is sent to. The authorizer supplies the host IT was reached on
when it forwards the proof, so a proof minted for one API endpoint fails STS
verification at every other (another deployment, another account): STS is the
one that rejects it, on signature mismatch.

Lifetime. A proof is valid for :data:`PROOF_TTL_S` and is cached per credential
set, audience and region, refreshed :data:`REFRESH_MARGIN_S` before expiry — one
presign per container every few minutes, not one per call. Presigning is local
computation: no network call is made here.

The node middleware layer carries a byte-identical copy of this module
(``medialake_node_core/identity_proof.py``); ``test_identity_proof_parity`` pins
the two together.
"""

from __future__ import annotations

import hashlib
import os
import threading
import time
from collections.abc import Callable
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "AUDIENCE_HEADER",
    "IDENTITY_PROOF_HEADER",
    "PROOF_TTL_S",
    "REFRESH_MARGIN_S",
    "IdentityProofError",
    "audience_for_url",
    "clear_identity_proof_cache",
    "identity_proof_headers",
    "mint_identity_proof",
]

#: Request header carrying the presigned ``GetCallerIdentity`` query string.
IDENTITY_PROOF_HEADER = "X-ML-Identity-Proof"
#: Signed into the presign; its value is the target host (lower-cased).
AUDIENCE_HEADER = "x-ml-audience"
#: Seconds a minted proof stays valid (``X-Amz-Expires``). The authorizer refuses
#: anything longer than 900.
PROOF_TTL_S = 300
#: A cached proof is replaced this many seconds before it would expire, so a
#: proof is never sent with less than this much life left.
REFRESH_MARGIN_S = 60

_STS_QUERY = "Action=GetCallerIdentity&Version=2011-06-15"

_lock = threading.Lock()
#: (access key, token digest, audience, region) -> (proof, expires_at)
_cache: dict[tuple[str, str, str, str], tuple[str, float]] = {}


class IdentityProofError(RuntimeError):
    """No credentials to prove an identity with."""


def audience_for_url(url: str) -> str:
    """The audience a call to ``url`` must carry: its host, lower-cased, no port.

    The authorizer compares against the ``Host`` it was reached on, which API
    Gateway reports without a port.
    """
    host = (urlsplit(url).hostname or "").strip().lower()
    if not host:
        raise ValueError(f"cannot derive an identity-proof audience from {url!r}")
    return host


def _default_credentials() -> Any:
    import botocore.session

    credentials = botocore.session.Session().get_credentials()
    if credentials is None:
        raise IdentityProofError("AWS credentials are unavailable to prove the caller identity")
    return credentials.get_frozen_credentials()


def _region(region: str | None) -> str:
    return (
        region
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or ("us-east-1")
    )


def mint_identity_proof(
    *,
    audience: str,
    credentials: Any = None,
    region: str | None = None,
    clock: Callable[[], float] = time.time,
) -> str:
    """A presigned ``sts:GetCallerIdentity`` query string bound to ``audience``.

    Args:
        audience: The host the call is sent to (see :func:`audience_for_url`).
        credentials: Frozen botocore credentials; the default chain when omitted.
        region: The STS region to presign for. Any region works (the authorizer
            calls the region named in the proof's credential scope); the caller's
            own region keeps STS regional and avoids the global endpoint.
        clock: Test seam for the cache.
    """
    from botocore.auth import SigV4QueryAuth
    from botocore.awsrequest import AWSRequest

    audience = (audience or "").strip().lower()
    if not audience:
        raise ValueError("audience is required")
    creds = credentials if credentials is not None else _default_credentials()
    sts_region = _region(region)
    token = getattr(creds, "token", None) or ""
    key = (
        str(creds.access_key),
        hashlib.sha256(token.encode("utf-8")).hexdigest(),
        audience,
        sts_region,
    )
    now = clock()
    with _lock:
        cached = _cache.get(key)
        if cached is not None and cached[1] - REFRESH_MARGIN_S > now:
            return cached[0]

    host = f"sts.{sts_region}.amazonaws.com"
    request = AWSRequest(
        method="GET",
        url=f"https://{host}/?{_STS_QUERY}",
        headers={"host": host, AUDIENCE_HEADER: audience},
    )
    SigV4QueryAuth(creds, "sts", sts_region, expires=PROOF_TTL_S).add_auth(request)
    proof = urlsplit(request.url).query
    with _lock:
        if len(_cache) > 256:  # credential rotation leaves stale keys behind
            _cache.clear()
        _cache[key] = (proof, now + PROOF_TTL_S)
    return proof


def identity_proof_headers(
    url: str,
    *,
    credentials: Any = None,
    region: str | None = None,
) -> dict[str, str]:
    """``{X-ML-Identity-Proof: …}`` for a call to ``url``. Merge before signing."""
    return {
        IDENTITY_PROOF_HEADER: mint_identity_proof(
            audience=audience_for_url(url), credentials=credentials, region=region
        )
    }


def clear_identity_proof_cache() -> None:
    """Test seam: forget every cached proof."""
    with _lock:
        _cache.clear()
