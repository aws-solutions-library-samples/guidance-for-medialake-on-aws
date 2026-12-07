"""POST/DELETE /media/access-session — mint, or expire, tenant-scoped CloudFront media cookies.

Thin shell over ``media.domain.access_session``: load the signing material (config +
parsed private key, cached per container — see ``signing``), then set the
``CloudFront-*`` cookies (scoped to the caller's tenant) on the response. The SPA calls
this after login and refreshes before expiry; the cookies authorize all ``/media/*``
reads.

"""

from __future__ import annotations

import json
import os
import time

from aws_lambda_powertools.event_handler import Response, content_types
from domain.access_session import build_session_payload, clear_cookie_headers
from handler import app, logger  # noqa: E402  (Lambda bundle root)
from signing import get_signing_material

from shared_utilities import get_current_context
from shared_utilities.request_context import require_tenant_id

ENV_TTL = "MEDIA_COOKIE_TTL_SECONDS"
#: Twelve hours: one working day per mint, so a returning user's first page already has
#: the cookies (the SPA remembers when they expire). Revocation is bounded by this: a
#: user whose access is removed can still read their tenant's /media/* until it lapses,
#: unless they signed out, which expires the cookies (DELETE below).
DEFAULT_TTL_SECONDS = 43200


def _media_not_configured() -> Response:
    """503 when the managed /media signing plane is not provisioned for this environment.

    Returned when the CloudFront domain / signing Key-Pair-Id / private-key secret ARN
    cannot be resolved (direct env var unset and the SSM parameter absent) — i.e. no
    signing public key has been provisioned, so ``/media/*`` is not served.
    """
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


@app.post("/media/access-session")
def create_access_session():
    """Mint the tenant-scoped CloudFront media cookies for the current session.

    No ``-> Response`` return annotation: with ``enable_validation=True`` the
    resolver would try to build a Pydantic schema from the annotation and fail
    on the Powertools ``Response`` type (matches the assets routes' pattern).
    """
    ctx = get_current_context()
    tenant_id = require_tenant_id(ctx)

    material = get_signing_material()
    if material is None:
        return _media_not_configured()
    ttl = int(os.environ.get(ENV_TTL, str(DEFAULT_TTL_SECONDS)))

    body, cookie_headers = build_session_payload(
        tenant_id=tenant_id,
        media_domain=material.media_domain,
        key_pair_id=material.key_pair_id,
        private_key_pem=material.private_key,
        ttl_seconds=ttl,
        now_epoch=int(time.time()),
    )
    logger.info(
        "Minted media access session",
        extra={"tenant_id": tenant_id, "expires_at": body["expiresAt"]},
    )
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps(body),
        headers={"Set-Cookie": cookie_headers},
    )


@app.delete("/media/access-session")
def end_access_session():
    """Expire the media cookies (sign-out). Idempotent: no cookies is not an error.

    Needs no signing material: deleting a cookie is the same headers in every
    environment, including one with no media plane.
    """
    require_tenant_id(get_current_context())
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        body=json.dumps({"ended": True}),
        headers={"Set-Cookie": clear_cookie_headers()},
    )
