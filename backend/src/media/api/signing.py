"""Signing material for the media routes: config, the private key, and their cache.

Both routes sign with the same three things — the CloudFront media domain, the
Key-Pair-Id and the RSA private key — and none of them changes unless the signing key
is re-provisioned. So a container loads them ONCE and reuses them for
:data:`TTL_SECONDS`.

## Why this module exists

Measured on a test deployment with X-Ray, ``POST /media/access-session`` did this on EVERY call:

* three ``ssm:GetParameter`` reads, one after another (cached for 5 min);
* one uncached ``secretsmanager:GetSecretValue`` (60–100 ms);
* a fresh PEM parse. ``cryptography`` validates the RSA key on load, which took
  250–700 ms on a 512 MB Lambda — a hundred times the ~5 ms signature it was for.

A warm call cost 0.3–0.8 s; a cold one 2.8–3.5 s. The SPA's first render loses the race
against that cookie, which is why every photo right after sign-in was a 403.

## What a cold load does now

Two lanes, in parallel — the only I/O in this path that does not depend on another:

* **config** — ONE ``ssm:GetParameters`` for whichever of the three values the
  environment does not already carry;
* **key** — ``secretsmanager:GetSecretValue`` for the private key, addressed by its
  ARN when the environment carries it, otherwise by its deterministic NAME.

The parameter store's published ARN stays the authority: a key fetched by name is used
only when its ARN matches. On a mismatch or a failure the key is re-read by the
published ARN — the old sequential path, so a renamed secret costs one round trip, not
an outage.

The PEM is parsed once, with validation kept on: it now runs once per container per
TTL rather than once per request.

Threads, not processes: this is network wait, which Python overlaps fine on one core.
The CPU-bound parts (imports, the parse) are serial under the GIL whatever the memory
size, which is why the function's extra memory buys a faster core, not more of them.

"""

from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from typing import Any

import boto3
from cryptography.hazmat.primitives.asymmetric import rsa
from domain.cloudfront_signer import load_private_key

# Direct value env vars (preferred; used by tests and any caller that injects values).
ENV_DOMAIN = "MEDIA_CLOUDFRONT_DOMAIN"
ENV_KEY_PAIR_ID = "MEDIA_SIGNING_KEY_PAIR_ID"
ENV_SIGNING_KEY_ARN = "MEDIA_SIGNING_KEY_SECRET_ARN"
# Fallback SSM parameter *paths*. Infra passes these — not deploy-time-resolved values —
# so the signing config is read at runtime. That decouples this Lambda from the
# UIStack/MediaDelivery deploy order and tolerates an unconfigured /media plane (no
# signing key -> the parameters are never created).
ENV_DOMAIN_SSM = "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM"
ENV_KEY_PAIR_ID_SSM = "MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM"
ENV_SIGNING_KEY_ARN_SSM = "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM"
#: The private key's deterministic secret NAME — what lets the key be read in parallel
#: with the parameter lookup that publishes its ARN.
ENV_SIGNING_KEY_NAME = "MEDIA_SIGNING_KEY_SECRET_NAME"

#: How long a container reuses what it loaded. Five minutes is the SSM cache these
#: routes already had, so a re-provisioned key is picked up no later than before.
TTL_SECONDS = 300

_FIELDS = (
    ("media_domain", ENV_DOMAIN, ENV_DOMAIN_SSM),
    ("key_pair_id", ENV_KEY_PAIR_ID, ENV_KEY_PAIR_ID_SSM),
    ("secret_arn", ENV_SIGNING_KEY_ARN, ENV_SIGNING_KEY_ARN_SSM),
)

#: Two lanes. Never shut down: Lambda freezes the container between invocations and the
#: pool holds no work across them.
_POOL = ThreadPoolExecutor(max_workers=2, thread_name_prefix="media-signing")


@dataclass(frozen=True)
class SigningMaterial:
    """Everything a route needs to sign — already parsed."""

    media_domain: str
    key_pair_id: str
    private_key: rsa.RSAPrivateKey


_cache: tuple[SigningMaterial, float] | None = None
_clients_cache: tuple[Any, Any] | None = None


def _now() -> float:
    return time.monotonic()


def _clients() -> tuple[Any, Any]:
    """``(ssm, secretsmanager)``, created on the calling thread.

    The default boto3 session is not thread-safe, so both clients are built here —
    on the request thread — before either lane starts. The clients themselves are.
    """
    global _clients_cache
    if _clients_cache is None:
        _clients_cache = (boto3.client("ssm"), boto3.client("secretsmanager"))
    return _clients_cache


def _read_parameters(ssm: Any, paths: list[str]) -> dict[str, str]:
    """One ``GetParameters`` round trip. Missing or blank parameters are simply absent."""
    if not paths:
        return {}
    response = ssm.get_parameters(Names=paths)
    return {
        p["Name"]: str(p.get("Value") or "").strip()
        for p in response.get("Parameters", [])
        if str(p.get("Value") or "").strip()
    }


def _read_secret(secrets: Any, secret_id: str) -> dict[str, Any]:
    return secrets.get_secret_value(SecretId=secret_id)


def clear_cache() -> None:
    """Forget the loaded material. For tests."""
    global _cache, _clients_cache
    _cache = None
    _clients_cache = None


def get_signing_material() -> SigningMaterial | None:
    """The domain, Key-Pair-Id and parsed private key, or ``None`` if not configured.

    ``None`` means the /media signing plane is not provisioned here (a value is set
    neither directly nor in the parameter store). It is never cached, so a plane that
    is provisioned later is picked up on the next call.
    """
    global _cache
    if _cache is not None and _now() - _cache[1] < TTL_SECONDS:
        return _cache[0]

    direct = {field: os.environ.get(env, "").strip() for field, env, _ in _FIELDS}
    ssm_paths = {
        field: os.environ.get(ssm_env, "").strip()
        for field, _, ssm_env in _FIELDS
        if not direct[field]
    }
    ssm_paths = {field: path for field, path in ssm_paths.items() if path}

    ssm, secrets = _clients()
    # The key lane: by ARN when it is already known, else by the deterministic name.
    secret_id = direct["secret_arn"] or os.environ.get(ENV_SIGNING_KEY_NAME, "").strip()
    config_lane = _POOL.submit(_read_parameters, ssm, list(ssm_paths.values()))
    key_lane = _POOL.submit(_read_secret, secrets, secret_id) if secret_id else None

    try:
        found = config_lane.result()
    except Exception:
        # Unreadable parameters are "not configured", as they always were here — the
        # SPA's cue to stop minting rather than retry a plane that is not there.
        found = {}
        if key_lane is not None:
            key_lane.cancel()
        key_lane = None
    values = {
        field: direct[field] or found.get(ssm_paths.get(field, ""), "") for field, _, _ in _FIELDS
    }
    if not all(values.values()):
        if key_lane is not None:
            key_lane.cancel()
        return None

    secret: dict[str, Any] | None = None
    if key_lane is not None:
        try:
            secret = key_lane.result()
        except Exception:  # noqa: BLE001 — a failed guess falls back to the published ARN
            secret = None
    if secret is None or secret.get("ARN") != values["secret_arn"]:
        # Not fetched, fetched under a different ARN, or failed: the parameter store's
        # ARN is the authority. This raises on a real failure, as the route always did.
        secret = _read_secret(secrets, values["secret_arn"])

    material = SigningMaterial(
        media_domain=values["media_domain"],
        key_pair_id=values["key_pair_id"],
        private_key=load_private_key(secret["SecretString"]),
    )
    _cache = (material, _now())
    return material
