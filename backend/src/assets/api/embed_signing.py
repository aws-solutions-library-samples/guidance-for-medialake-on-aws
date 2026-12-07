"""CloudFront signing material for the asset service's player embed.

The media service has the long-standing loader (``backend/src/media/api/signing.py``,
with its parallel fetch tuned for the sign-in path). This one is for a single route that
signs at most two URLs per call, so it reads sequentially and caches per container.

Configuration comes from the same SSM parameters and secret the media service uses,
read at runtime: they are written by the media plane after this stack deploys, and an
unprovisioned plane is a normal state (``None``: the route returns the link without an
embed).
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

import boto3

ENV_KEY_PAIR_ID_SSM = "MEDIA_SIGNING_KEY_PAIR_ID_SSM_PARAM"
ENV_SIGNING_KEY_ARN_SSM = "MEDIA_SIGNING_KEY_SECRET_ARN_SSM_PARAM"
ENV_DOMAIN_SSM = "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM"
#: Reuse what was loaded for five minutes, the media service's own cache window.
TTL_SECONDS = 300


@dataclass(frozen=True)
class EmbedSigning:
    media_domain: str
    key_pair_id: str
    private_key: Any  # rsa.RSAPrivateKey, parsed once


_cache: tuple[EmbedSigning, float] | None = None


def clear_cache() -> None:
    global _cache
    _cache = None


def get_embed_signing() -> EmbedSigning | None:
    """Domain, Key-Pair-Id and parsed key, or ``None`` when the media plane is not set up."""
    global _cache
    if _cache is not None and time.monotonic() - _cache[1] < TTL_SECONDS:
        return _cache[0]
    paths = {
        "media_domain": os.environ.get(ENV_DOMAIN_SSM, "").strip(),
        "key_pair_id": os.environ.get(ENV_KEY_PAIR_ID_SSM, "").strip(),
        "secret_arn": os.environ.get(ENV_SIGNING_KEY_ARN_SSM, "").strip(),
    }
    if not all(paths.values()):
        return None
    ssm = boto3.client("ssm")
    found = {
        p["Name"]: str(p.get("Value") or "").strip()
        for p in ssm.get_parameters(Names=list(paths.values())).get("Parameters", [])
    }
    values = {field: found.get(path, "") for field, path in paths.items()}
    if not all(values.values()):
        return None
    from shared_utilities.cloudfront_signer import load_private_key

    secret = boto3.client("secretsmanager").get_secret_value(SecretId=values["secret_arn"])
    material = EmbedSigning(
        media_domain=values["media_domain"],
        key_pair_id=values["key_pair_id"],
        private_key=load_private_key(secret["SecretString"]),
    )
    _cache = (material, time.monotonic())
    return material
