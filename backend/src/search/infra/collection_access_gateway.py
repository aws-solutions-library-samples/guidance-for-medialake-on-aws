"""May the caller read a collection? Asked of Collections, on the caller's behalf.

The ``collectionId`` filter narrows a search to one collection's members. Who may read a
collection is decided by Auth and Collections, never by Search, which does not read their
stores. So the route asks: a SigV4-signed ``GET /collections/{id}`` with the Search identity that
names the caller (``X-On-Behalf-Of-User``) and relays the caller's team ids and tenant-admin
flag (``X-On-Behalf-Of-Teams``, ``X-On-Behalf-Of-Admin``). The authorizer intersects the Search ceiling with the
permission the call names (``collections:read``), and Collections answers with the caller's own
access: 200 when they can read it, 404 when the collection is gone or hidden from them.

Every identity header is set before signing, so each is inside the signature
(:func:`shared_utilities.service_signing.sign_platform_request`).

Fail closed. Anything but a 200 (a 403 or 404, Collections down, a timeout, no API base on this
deployment, no human caller) means "not readable", and the filter then matches nothing, the same
as an empty collection. A positive answer is cached for the request (one
:class:`CollectionReadability` per request), so the channels of one search ask once.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from urllib.parse import quote

from aws_lambda_powertools import Logger

from shared_utilities.service_signing import on_behalf_of_context_headers
from shared_utilities.service_urls import ServicePaths, base_url_configured, service_url

logger = Logger(child=True)

#: The capability the call names, and the one the caller must hold for it to be made.
COLLECTIONS_READ = "collections:read"
#: The caller's tenant-admin capability, relayed as ``X-On-Behalf-Of-Admin`` (see ``identity_headers``).
COLLECTIONS_ADMIN = "collections:admin"
#: One check runs inside a search request; a slow Collections must not hold the search open.
TIMEOUT_SECONDS = 3.0

#: ``(method, url, headers, timeout) -> status``; raises on no answer. The test seam.
Send = Callable[[str, str, dict[str, str], float], int]


def identity_headers(
    tenant_id: str,
    user_id: str,
    *,
    teams: list[str] | tuple[str, ...] = (),
    is_tenant_admin: bool = False,
) -> dict[str, str]:
    """The headers that make the signed call an on-behalf-of call. Set before signing.

    Also relays the searching user's team ids and tenant-admin flag, taken from the search
    request's own authorizer context. The on-behalf-of call has no membership of its own, so
    without them a collection reached through a team grant, team ownership or the tenant-admin
    role would read as hidden. The authorizer honors them only because Search is an
    on-behalf-of service, and the admin flag only within Search's ceiling.
    """
    return {
        "X-Source-Service": "search-service",
        "X-Tenant-ID": tenant_id,
        "X-On-Behalf-Of-User": user_id,
        "X-On-Behalf-Of-Permissions": COLLECTIONS_READ,
        **on_behalf_of_context_headers(teams, is_tenant_admin=is_tenant_admin),
    }


def _signed_send(method: str, url: str, headers: dict[str, str], timeout: float) -> int:
    from infra.sigv4 import signed_request  # noqa: PLC0415 - lazy, like the other gateways

    return signed_request(method, url, headers=headers, timeout=timeout).status_code


class CollectionReadability:
    """The caller's readable-collection check for one request (``collection_readable``)."""

    def __init__(
        self,
        *,
        tenant_id: str,
        user_id: str | None,
        has_permission: Callable[[str], bool],
        teams: list[str] | tuple[str, ...] = (),
        send: Send = _signed_send,
        configured: Callable[[], bool] = base_url_configured,
    ) -> None:
        self._tenant_id = tenant_id
        self._user_id = (user_id or "").strip()
        self._has_permission = has_permission
        self._teams = tuple(teams)
        self._send = send
        self._configured = configured
        self._readable: set[str] = set()

    def __call__(self, collection_id: str) -> bool:
        if collection_id in self._readable:
            return True
        if self._ask(collection_id):
            self._readable.add(collection_id)
            return True
        return False

    def _ask(self, collection_id: str) -> bool:
        if not self._user_id or not self._has_permission(COLLECTIONS_READ):
            # Nobody to ask for, or a caller who could not read any collection by hand.
            return False
        if not self._configured():
            logger.warning("No platform API base; a collection filter matches nothing")
            return False
        url = service_url(ServicePaths.COLLECTIONS, f"/{quote(collection_id, safe='')}")
        headers = identity_headers(
            self._tenant_id,
            self._user_id,
            teams=self._teams,
            is_tenant_admin=self._has_permission(COLLECTIONS_ADMIN),
        )
        try:
            status = self._send("GET", url, headers, TIMEOUT_SECONDS)
        except Exception:  # noqa: BLE001 - every failure fails closed
            logger.warning("The collection access check failed in transport", exc_info=True)
            return False
        if status == 200:
            return True
        if status not in (403, 404):
            # 403 and 404 are answers about the caller. Anything else is an operator's problem
            # (a 401 is the Search ceiling missing collections:read).
            logger.warning(
                "The collection access check did not answer; filtering to nothing",
                extra={"status_code": status},
            )
        return False


def readability_for(ctx: Any) -> CollectionReadability:
    """The check for the current request's caller."""
    return CollectionReadability(
        tenant_id=ctx.tenant_id,
        user_id=getattr(ctx, "user_id", None),
        has_permission=ctx.has_permission,
        teams=[t for t in (getattr(ctx, "teams", None) or []) if isinstance(t, str)],
    )
