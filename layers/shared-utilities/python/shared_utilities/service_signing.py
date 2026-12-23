"""The ONE way a platform service signs a call to the Media Lake API.

A service-to-service request carries three things (signed service identity):

1. a verifiable caller identity — :data:`~shared_utilities.identity_proof.IDENTITY_PROOF_HEADER`,
   a presigned ``sts:GetCallerIdentity`` the custom authorizer redeems at STS for
   the caller's role (see :mod:`shared_utilities.identity_proof`);
2. the caller proof — ``X-ML-Caller-Proof`` (:mod:`shared_utilities.caller_proof`), which
   the authorizer uses to pin the role of the services it binds and requires from a
   service once that service's proofs are enforced; both proofs are made with the same
   credentials, so they name the same role;
3. a SigV4 ``Authorization`` header for ``execute-api``. API Gateway does not
   verify it on CUSTOM-authorized methods, but it is what routes the request to
   the authorizer's IAM strategy, and it keeps the request valid if a method is
   ever switched to AWS_IAM.

``X-Source-Service`` is no longer an identity: the authorizer resolves the caller
from the proof and uses the header only to pick among the service ids the signed
role is entitled to. ``X-Tenant-ID`` names the tenant a PLATFORM service acts in;
a tenant-scoped role (a pipeline or connector) gets its tenant from its own tags,
and a mismatching header is refused.

Use :func:`sign_platform_request` wherever a request used to be signed with
``SigV4Auth(credentials, "execute-api", region).add_auth(request)``. The proof is
added BEFORE signing so it sits inside ``SignedHeaders`` like every other header.
"""

from __future__ import annotations

import os
import re
from typing import Any
from urllib.parse import urlsplit

from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest

from shared_utilities.caller_proof import PROOF_HEADER, add_caller_proof
from shared_utilities.identity_proof import (
    IDENTITY_PROOF_HEADER,
    IdentityProofError,
    audience_for_url,
    mint_identity_proof,
)

__all__ = [
    "EXECUTE_API_SERVICE",
    "IDENTITY_PROOF_HEADER",
    "MAX_ON_BEHALF_OF_TEAMS",
    "ON_BEHALF_OF_ADMIN_HEADER",
    "ON_BEHALF_OF_TEAMS_HEADER",
    "IdentityProofError",
    "default_credentials",
    "execute_api_region",
    "on_behalf_of_context_headers",
    "parse_on_behalf_of_teams",
    "sign_platform_request",
    "signed_platform_headers",
]

EXECUTE_API_SERVICE = "execute-api"

#: The acting user's team ids, relayed by an on-behalf-of service (comma separated).
ON_BEHALF_OF_TEAMS_HEADER = "X-On-Behalf-Of-Teams"
#: ``true`` when the acting user is a tenant admin (holds ``collections:admin``).
ON_BEHALF_OF_ADMIN_HEADER = "X-On-Behalf-Of-Admin"
#: More team ids than this is refused by the authorizer; a header is not a membership store.
MAX_ON_BEHALF_OF_TEAMS = 50

_TEAM_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")

_EXECUTE_API_HOST = re.compile(r"^[a-z0-9]+\.execute-api\.([a-z0-9-]+)\.amazonaws\.com$")


def default_credentials() -> Any:
    """Frozen credentials from the default chain (the Lambda's execution role)."""
    import botocore.session

    credentials = botocore.session.Session().get_credentials()
    if credentials is None:
        raise IdentityProofError("AWS credentials are unavailable for service signing")
    return credentials.get_frozen_credentials()


def execute_api_region(url: str, fallback: str | None = None) -> str:
    """The region an ``execute-api`` signature must name for ``url``.

    The region in an ``*.execute-api.{region}.amazonaws.com`` host wins (a
    satellite calling the primary API signs for the primary's region); any other
    host (a custom domain) uses ``fallback`` or ``AWS_REGION``.
    """
    host = (urlsplit(url).hostname or "").lower()
    match = _EXECUTE_API_HOST.match(host)
    if match:
        return match.group(1)
    return (
        fallback
        or os.environ.get("AWS_REGION")
        or os.environ.get("AWS_DEFAULT_REGION")
        or ("us-east-1")
    )


def sign_platform_request(
    request: AWSRequest,
    *,
    credentials: Any = None,
    region: str | None = None,
) -> AWSRequest:
    """Attach the identity proof, then SigV4-sign ``request`` for ``execute-api``.

    Every identity header (``X-Source-Service``, ``X-Tenant-ID``,
    ``X-On-Behalf-Of-*``) must already be on ``request``: a header added after
    this call is outside the signature.

    Args:
        request: The request to sign, in place.
        credentials: Frozen credentials; the default chain when omitted.
        region: Override for the ``execute-api`` signing region (default: derived
            from the URL, see :func:`execute_api_region`). The proof is always
            presigned for the caller's own region.

    Returns:
        ``request``, for chaining.
    """
    creds = credentials if credentials is not None else default_credentials()
    # Exactly one of each proof. botocore's headers are an email Message, where an
    # assignment ADDS a header: a caller that had already set a proof ended up with
    # two, SigV4 signed both values, and the HTTP client sent one (a dict keeps one),
    # so API Gateway answered 403 INVALID_SIGNATURE. Found on the rates lookup.
    del request.headers[IDENTITY_PROOF_HEADER]
    del request.headers[PROOF_HEADER]
    request.headers[IDENTITY_PROOF_HEADER] = mint_identity_proof(
        audience=audience_for_url(request.url), credentials=creds
    )
    # The caller proof too (X-ML-Caller-Proof): the authorizer pins some services'
    # roles with it and refuses an unproven call once the service requires it.
    add_caller_proof(request, creds)
    SigV4Auth(creds, EXECUTE_API_SERVICE, region or execute_api_region(request.url)).add_auth(
        request
    )
    return request


def signed_platform_headers(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    body: bytes | str | None = None,
    credentials: Any = None,
    region: str | None = None,
) -> dict[str, str]:
    """The full header set (identity proof + SigV4) for sending with any HTTP client.

    For callers that send with ``requests``/``urllib`` rather than botocore: build
    the headers here, then send EXACTLY ``method``, ``url`` and ``body`` with them.
    """
    request = AWSRequest(method=method.upper(), url=url, data=body, headers=dict(headers or {}))
    sign_platform_request(request, credentials=credentials, region=region)
    return dict(request.headers.items())


def on_behalf_of_context_headers(
    teams: Any = None, *, is_tenant_admin: bool = False
) -> dict[str, str]:
    """The acting user's team ids and tenant-admin flag, for an on-behalf-of call.

    Taken by the calling service from its OWN authenticated request context and set before
    signing, so both headers sit inside the SigV4 signature. A service that relays its caller's
    context is trusted to relay it truthfully; the authorizer only honors the headers from
    services allowed to act on behalf of a user, and never beyond the service's ceiling.
    Team ids that could not be carried safely (see :func:`parse_on_behalf_of_teams`) are dropped
    here, so a bad id narrows the caller's reach instead of failing the call.
    """
    headers: dict[str, str] = {}
    ids: list[str] = []
    for team in teams or []:
        if isinstance(team, str) and _TEAM_ID.match(team) and team not in ids:
            ids.append(team)
    if ids:
        headers[ON_BEHALF_OF_TEAMS_HEADER] = ",".join(ids[:MAX_ON_BEHALF_OF_TEAMS])
    if is_tenant_admin:
        headers[ON_BEHALF_OF_ADMIN_HEADER] = "true"
    return headers


def parse_on_behalf_of_teams(raw: str) -> list[str]:
    """The team ids of an ``X-On-Behalf-Of-Teams`` value.

    Raises ``ValueError`` for an id outside the team-id alphabet or more than
    :data:`MAX_ON_BEHALF_OF_TEAMS` ids: the authorizer refuses such a call rather than guess.
    """
    ids: list[str] = []
    for part in (raw or "").split(","):
        team = part.strip()
        if not team:
            continue
        if not _TEAM_ID.match(team):
            raise ValueError("team id outside the allowed alphabet")
        if team not in ids:
            ids.append(team)
    if len(ids) > MAX_ON_BEHALF_OF_TEAMS:
        raise ValueError("too many team ids")
    return ids
