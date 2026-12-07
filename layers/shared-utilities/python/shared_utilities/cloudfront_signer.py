"""CloudFront signed-cookie / signed-URL generation for the managed media plane.

Pure domain logic (no AWS calls): given a CloudFront signing **private key**
(PEM), a **key-pair id** (the CloudFront public-key id registered in the trusted
key group), and a policy, produce the ``CloudFront-Policy`` / ``CloudFront-
Signature`` / ``CloudFront-Key-Pair-Id`` cookie set or a signed URL.

Two surfaces:

* **Signed cookie** (session-scoped, **tenant-scoped**) — one artifact covers
  every ``/media/*/tenant/{t}/*`` request (thumbnail grids, progressive-MP4
  range requests). Uses a *custom* policy whose ``Resource`` is the tenant glob.
* **Signed URL** (short-TTL) — a single object download, optionally with
  ``response-content-disposition`` for an attachment filename. Uses a *custom*
  policy whose ``Resource`` is the exact URL.

CloudFront mandates **RSA-SHA1** signatures and a URL-safe base64 variant that
translates ``+ = /`` → ``- _ ~``.

Lives in ``shared_utilities`` so every signer uses one implementation: the media
service's cookie and sign-url routes, and the asset service's player embed for MCP
clients (``POST /assets/{id}/playback-link``). ``cryptography`` is NOT a dependency of the
shared-utilities layer; a Lambda that imports this module gets it from its domain layer
(``layers/domain-media``, ``layers/domain-assets``).

"""

from __future__ import annotations

import base64
import json
from urllib.parse import quote, urlencode

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa

# CloudFront cookie names.
COOKIE_POLICY = "CloudFront-Policy"
COOKIE_SIGNATURE = "CloudFront-Signature"
COOKIE_KEY_PAIR_ID = "CloudFront-Key-Pair-Id"

# Standard base64 → CloudFront URL-safe base64 character translation.
_CF_B64_TRANSLATION = str.maketrans({"+": "-", "=": "_", "/": "~"})


def _cf_b64(data: bytes) -> str:
    """Base64-encode ``data`` using CloudFront's URL-safe alphabet (+=/ → -_~)."""
    return base64.b64encode(data).decode("ascii").translate(_CF_B64_TRANSLATION)


def load_private_key(private_key_pem: str | bytes) -> rsa.RSAPrivateKey:
    """Parse a PEM RSA private key.

    Expensive on purpose: ``cryptography`` validates the key's RSA structure on load,
    which measured 250-700 ms on a 512 MB Lambda — a hundred times the signature it is
    loaded for. Callers that sign repeatedly should parse once and pass the returned key
    to :func:`signed_cookies` / :func:`signed_url` instead of the PEM.
    """
    pem = private_key_pem.encode("ascii") if isinstance(private_key_pem, str) else private_key_pem
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, rsa.RSAPrivateKey):
        msg = "CloudFront signing key must be an RSA private key"
        raise ValueError(msg)
    return key


def _as_private_key(private_key: rsa.RSAPrivateKey | str | bytes) -> rsa.RSAPrivateKey:
    """The key itself when the caller already parsed it; otherwise parse the PEM."""
    if isinstance(private_key, rsa.RSAPrivateKey):
        return private_key
    return load_private_key(private_key)


def build_custom_policy(resource: str, expires_epoch: int) -> str:
    """Return the compact custom-policy JSON for ``resource`` valid until ``expires_epoch``.

    Compact (no whitespace) because the policy is signed and transported verbatim.
    """
    policy = {
        "Statement": [
            {
                "Resource": resource,
                "Condition": {"DateLessThan": {"AWS:EpochTime": int(expires_epoch)}},
            }
        ]
    }
    return json.dumps(policy, separators=(",", ":"))


def _sign_sha1(private_key: rsa.RSAPrivateKey, message: bytes) -> bytes:
    """RSA-SHA1 (PKCS#1 v1.5) signature — the algorithm CloudFront requires."""
    # nosec B303 - RSA-SHA1 is mandated by the CloudFront signed-URL/cookie
    # protocol; the hash choice is fixed by AWS, not a security decision here.
    return private_key.sign(message, padding.PKCS1v15(), hashes.SHA1())  # nosec B303  # nosemgrep: insecure-hash-algorithm-sha1 -- RSA-SHA1 mandated by the CloudFront signed-URL protocol


def signed_cookies(
    *,
    resource: str,
    expires_epoch: int,
    key_pair_id: str,
    private_key_pem: rsa.RSAPrivateKey | str | bytes,
) -> dict[str, str]:
    """Return the three CloudFront signed-cookie name→value pairs for a custom policy.

    Args:
        resource: The policy ``Resource`` — for a tenant session this is the
            tenant glob, e.g. ``https://<domain>/media/*/tenant/{tenantId}/*``.
        expires_epoch: Unix expiry (cookie/session TTL).
        key_pair_id: The CloudFront public-key id (Key-Pair-Id).
        private_key_pem: The RSA signing private key — PEM, or a key already parsed
            with :func:`load_private_key` (the fast path for repeated signing).
    """
    policy = build_custom_policy(resource, expires_epoch)
    signature = _sign_sha1(_as_private_key(private_key_pem), policy.encode("utf-8"))
    return {
        COOKIE_POLICY: _cf_b64(policy.encode("utf-8")),
        COOKIE_SIGNATURE: _cf_b64(signature),
        COOKIE_KEY_PAIR_ID: key_pair_id,
    }


def signed_url(
    *,
    url: str,
    expires_epoch: int,
    key_pair_id: str,
    private_key_pem: rsa.RSAPrivateKey | str | bytes,
    content_disposition: str | None = None,
) -> str:
    """Return a CloudFront signed URL (custom policy) for a single-object download.

    Args:
        url: The base CloudFront URL (``https://<domain>/media/...``).
        expires_epoch: Unix expiry (short TTL for downloads).
        key_pair_id: The CloudFront public-key id (Key-Pair-Id).
        private_key_pem: The RSA signing private key — PEM, or a key already parsed
            with :func:`load_private_key`.
        content_disposition: Optional ``response-content-disposition`` value
            (e.g. ``attachment; filename="clip.mp4"``) baked into the signed URL
            so the download streams as an attachment.
    """
    if content_disposition is not None:
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}" + urlencode({"response-content-disposition": content_disposition})
    policy = build_custom_policy(url, expires_epoch)
    signature = _sign_sha1(_as_private_key(private_key_pem), policy.encode("utf-8"))
    params = {
        "Policy": _cf_b64(policy.encode("utf-8")),
        "Signature": _cf_b64(signature),
        "Key-Pair-Id": key_pair_id,
    }
    sep = "&" if "?" in url else "?"
    # CloudFront's URL-safe base64 is already URL-safe; don't re-encode it.
    query = "&".join(f"{k}={quote(v, safe='-_~')}" for k, v in params.items())
    return f"{url}{sep}{query}"
