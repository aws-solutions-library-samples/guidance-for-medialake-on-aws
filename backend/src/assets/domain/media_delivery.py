"""Delivery-plane selection for the resolver.

The delivery plane is a function of **where the bytes live**, not the purpose:

* **managed** Location (Derived/Display bucket, ``origin == "managed"``) → a
  **CloudFront** URL under ``/media/{kind}/{key}``. The client authorizes the
  request with its tenant-scoped signed cookie (view/stream) — the resolver
  does not presign managed bytes.
* **connector** Location (the source original in a customer/connector bucket) →
  a **presigned** S3 GET URL (same- or cross-account). Presigning is injected so
  this module stays pure and unit-testable.

A managed Location with no configured CloudFront domain degrades safely to a
presigned URL (MediaLake owns the Derived bucket, so same-account presign works).

"""

from __future__ import annotations

import os
from collections.abc import Callable

#: CloudFront path prefix the ``/media/*`` behaviors live under.
MEDIA_PATH_PREFIX = "media"
KIND_PROXY = "proxy"
KIND_THUMB = "thumb"

#: Env var carrying the CloudFront media domain value (set on the resolver Lambda).
MEDIA_DOMAIN_ENV = "MEDIA_CLOUDFRONT_DOMAIN"

#: Env var carrying the SSM *path* to the CloudFront media domain — the runtime
#: fallback used when :data:`MEDIA_DOMAIN_ENV` is unset (infra passes the path so the
#: resolver reads the value at runtime, independent of the UIStack deploy order).
MEDIA_DOMAIN_SSM_ENV = "MEDIA_CLOUDFRONT_DOMAIN_SSM_PARAM"

#: Delivery markers returned to the client so it knows how the URL is gated.
DELIVERY_CLOUDFRONT = "cloudfront"
DELIVERY_PRESIGNED = "presigned"

#: Purpose-TYPE prefix selecting the ``/media/thumb`` behavior. Spelled as a literal
#: rather than imported from :mod:`domain.purposes`, because this module is loaded
#: STANDALONE by file path from the media Lambda's test suite (which does not carry the
#: Asset Service layer) to check that both sides agree on these constants. A domain
#: import makes that load fail. ``test_media_delivery`` pins this against the registry,
#: so the duplication is asserted rather than assumed.
STILL_PURPOSE_PREFIX = "still/"


def parse_s3_uri(uri: str) -> tuple[str, str]:
    """Split ``s3://bucket/key`` into ``(bucket, key)``."""
    rest = uri[len("s3://") :] if uri.startswith("s3://") else uri
    bucket, _, key = rest.partition("/")
    return bucket, key


def is_managed(location: dict) -> bool:
    """True when the Location's bytes live in a managed (CloudFront-served) bucket."""
    return location.get("origin") == "managed"


def kind_for_purpose(purpose: str | None) -> str:
    """Map a resolve purpose to the CloudFront ``/media/{kind}`` behavior.

    Keyed on the purpose TYPE (``still/*``), not on a name prefix. The previous
    ``startswith("thumbnail")`` check silently stopped matching the moment purposes
    became ``type/subtype``, which would have routed every poster and filmstrip
    through the proxy behavior — a cache-key and cache-policy mismatch that serves
    bytes successfully and wrongly.
    """
    if purpose and purpose.startswith(STILL_PURPOSE_PREFIX):
        return KIND_THUMB
    return KIND_PROXY


def cloudfront_url(key: str, *, media_domain: str, kind: str) -> str:
    """Build the CloudFront media URL for an object ``key``."""
    return f"https://{media_domain}/{MEDIA_PATH_PREFIX}/{kind}/{key.lstrip('/')}"


def delivery_for(
    location: dict,
    *,
    purpose: str | None,
    presigner: Callable[[str, str], str],
    media_domain: str | None = None,
) -> tuple[str, str]:
    """Return ``(url, delivery)`` for a Location.

    ``delivery`` is :data:`DELIVERY_CLOUDFRONT` or :data:`DELIVERY_PRESIGNED` so
    the caller/client can tell whether the URL relies on the media session cookie.

    Args:
        location: The resolved Location row (dict).
        purpose: The resolve purpose (selects the CloudFront behavior kind).
        presigner: ``(bucket, key, *, version_id=None) -> presigned_url`` — injected for
            purity; ``version_id`` is passed only when the Location names one.
        media_domain: CloudFront media domain; defaults to the
            ``MEDIA_CLOUDFRONT_DOMAIN`` env var.
    """
    media_domain = (
        media_domain if media_domain is not None else os.environ.get(MEDIA_DOMAIN_ENV, "")
    )
    bucket, key = parse_s3_uri(location.get("uri", ""))
    if is_managed(location) and media_domain:
        return cloudfront_url(key, media_domain=media_domain, kind=kind_for_purpose(purpose)), (
            DELIVERY_CLOUDFRONT
        )
    # A Location that names an S3 object version is signed for that version: after an
    # overwrite at the same key, the key alone serves the newest bytes, not the ones a
    # historical representation version describes.
    version_id = location.get("object_version_id")
    if version_id:
        return presigner(bucket, key, version_id=version_id), DELIVERY_PRESIGNED
    return presigner(bucket, key), DELIVERY_PRESIGNED
