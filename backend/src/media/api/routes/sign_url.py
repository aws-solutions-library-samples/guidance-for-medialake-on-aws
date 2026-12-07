"""POST /media/sign-url — mint a short-TTL CloudFront signed URL for one object.

Companion to ``POST /media/access-session`` (the session cookie). The cookie is
first-party and only works when the SPA is served from the same CloudFront
domain as ``/media/*``; a **signed URL** carries its policy/signature in the
query string and therefore works for a cross-origin client too (e.g. the local
dev server, or an ``<video>`` element pointed at the media domain from another
origin). The SPA resolves a managed representation to its bare ``/media`` URL
(``POST /assets/{id}/resolve`` → ``location.signedUrl`` with
``delivery == "cloudfront"``) and exchanges it here for a playable signed URL.

Security: the URL is only signed when it targets this CloudFront media domain
**and** the caller's own tenant path (``/media/*/tenant/{t}/*``), so a caller
can never mint a URL for another tenant's bytes.

"""

from __future__ import annotations

import json
import os
import time
from urllib.parse import urlparse

from aws_lambda_powertools.event_handler import Response, content_types
from domain.cloudfront_signer import signed_url
from handler import app, logger  # noqa: E402  (Lambda bundle root)
from pydantic import Field
from signing import get_signing_material

from shared_utilities import get_current_context, parse_request_body
from shared_utilities.models import BaseRequest
from shared_utilities.request_context import require_tenant_id

#: CloudFront path prefix and behaviors, mirrored from
#: ``assets.domain.media_delivery``. Mirrored rather than imported: that module ships in
#: the Asset Service's own layer and this Lambda does not carry it. A parity test keeps
#: the two honest, because a disagreement here mints URLs CloudFront will not serve.
MEDIA_PATH_PREFIX = "media"
KIND_PROXY = "proxy"
KIND_THUMB = "thumb"
MEDIA_KINDS = frozenset({KIND_PROXY, KIND_THUMB})

# The signing config and key are loaded (and cached per container) by ``signing``,
# shared with the access-session route.
ENV_TTL = "MEDIA_URL_TTL_SECONDS"
DEFAULT_TTL_SECONDS = 3600


class SignUrlRequest(BaseRequest):
    """Body for ``POST /media/sign-url`` — exactly one of ``url`` or ``key``.

    ``url`` is the original form: the caller resolved a representation and holds the bare
    ``/media`` URL the resolver handed back.

    ``key`` is for a caller that holds a derived-bucket **object key** and no Location
    row — a face crop or a review evidence crop. Those are
    published by a pipeline node to ``tenants/{tenant}/faces/…`` and are never registered
    as a representation, so there is nothing to resolve and no URL to hand back. Signing
    from the key is also strictly *safer* than signing a URL: the caller cannot choose the
    host or the path prefix, because this route builds both.
    """

    url: str = Field("", description="A bare /media CloudFront URL to sign.")
    key: str = Field("", description="A derived-bucket object key to sign, e.g. a face crop.")
    kind: str = Field(
        KIND_THUMB,
        description=f"CloudFront behavior for a key: {KIND_PROXY} or {KIND_THUMB}.",
    )


def _tenant_scoped(path: str, tenant_id: str) -> bool:
    """Whether a ``/media`` path targets the caller's own tenant.

    Two conventions are live, and both are the same statement:

    * ``/tenant/{t}/`` — the managed representation layout the resolver produces;
    * ``tenants/{t}/`` — the per-tenant layout the run-artifact and face-crop prefixes
      use.

    The second is not a loosening. It is the same "the caller's own tenant path" check
    applied to a prefix that did not exist when the first was written — and omitting it
    would mean a face crop could never be displayed to the reviewer being asked to name
    the person in it.

    **A ``..`` segment is refused outright**, before either convention is considered.
    ``…/tenants/tenant-1/../tenant-2/crop.jpg`` contains the caller's own tenant prefix
    and would pass a substring check, while anything that normalises the path — and
    CloudFront's normalisation is not a behaviour to bet a tenant boundary on — resolves
    it to another tenant's object. No legitimate key needs one, so the whole question is
    closed rather than reasoned about.
    """
    if ".." in path.split("/"):
        return False
    return f"/tenant/{tenant_id}/" in path or f"/tenants/{tenant_id}/" in path


def _forbidden(message: str) -> Response:
    return Response(
        status_code=403,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"data": None, "error": {"code": "FORBIDDEN", "message": message}}),
    )


def _media_not_configured() -> Response:
    """503 when the managed /media signing plane is not provisioned for this environment."""
    return Response(
        status_code=503,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(
            {
                "data": None,
                "error": {
                    "code": "MEDIA_DELIVERY_NOT_CONFIGURED",
                    "message": "Managed media delivery is not configured for this environment.",
                },
            }
        ),
    )


@app.post("/media/sign-url")
def sign_media_url():
    """Return a short-TTL CloudFront signed URL for a managed ``/media`` object."""
    ctx = get_current_context()
    tenant_id = require_tenant_id(ctx)
    req = parse_request_body(app, SignUrlRequest)

    material = get_signing_material()
    if material is None:
        return _media_not_configured()
    media_domain = material.media_domain

    url = req.url.strip()
    key = req.key.strip()
    if bool(url) == bool(key):
        return _forbidden(
            "Supply exactly one of 'url' or 'key'. Both, or neither, is ambiguous about "
            "what is being signed."
        )

    if key:
        if req.kind not in MEDIA_KINDS:
            return _forbidden(f"kind must be one of {sorted(MEDIA_KINDS)}.")
        # Built here, not accepted from the caller: the host and the /media/{kind}
        # prefix are ours, so a key-form request cannot aim at another domain or
        # smuggle a path prefix. The tenant check below still applies to the key.
        url = f"https://{media_domain}/{MEDIA_PATH_PREFIX}/{req.kind}/{key.lstrip('/')}"

    # Only sign first-party managed /media URLs scoped to the caller's tenant.
    # Validate the scheme/host/PATH explicitly — never substring-match the whole
    # URL. A query string such as ``?x=/tenant/<caller>/`` would otherwise smuggle
    # another tenant's object path past the tenant check while CloudFront still
    # serves the (attacker-chosen) path component.
    parsed = urlparse(url)
    path = parsed.path
    if parsed.scheme != "https" or parsed.netloc != media_domain or not path.startswith("/media/"):
        return _forbidden("Only managed /media URLs on this domain may be signed.")
    if not _tenant_scoped(path, tenant_id):
        return _forbidden("URL is not scoped to the caller's tenant.")

    ttl = int(os.environ.get(ENV_TTL, str(DEFAULT_TTL_SECONDS)))
    expires = int(time.time()) + ttl
    su = signed_url(
        url=url,
        expires_epoch=expires,
        key_pair_id=material.key_pair_id,
        private_key_pem=material.private_key,
    )
    logger.info("Minted media signed URL", extra={"tenant_id": tenant_id, "expires_at": expires})
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"data": {"url": su, "expiresAt": expires}, "error": None}),
    )
