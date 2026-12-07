"""Service-to-service reader for one asset's segment lane.

The rollup worker lives in the Entity Service, is triggered by an **Asset**
Service event, and must read the lane the event names. Segment events are
identifiers-only by design — tenant, asset, namespace, version, alias, count,
actor — so the payloads it needs to aggregate are not on the event and it has to
go and get them.

It goes through the Asset Service's public API rather than reading the assets
table, for the reason the platform reads any other domain that way: the segment
plane's version/alias semantics (which version is production, which rows belong
to it) live in that service, and a second implementation of them here would drift
the first time the plane changes.

Signed with this worker's own IAM identity and named to the authorizer as
``entities-rollup-worker``, whose registry entry grants exactly ``assets:read``.
The tenant rides the ``X-Tenant-ID`` header, so results stay tenant-scoped even
though the caller is a service.

"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: Base URL of the shared REST API.
ASSETS_API_URL = os.environ.get("ASSETS_API_URL", "")

#: Names this caller to the authorizer's IAM strategy → ``SERVICE#entities-rollup-worker``.
SOURCE_SERVICE = "entities-rollup-worker"

_TIMEOUT_SECONDS = 15

#: The segments route caps a page; the worker walks the cursor. A lane can be
#: large — a two-hour broadcast produced 7,327 face rows — so paging is the normal
#: case rather than an edge one.
_PAGE_SIZE = 500


class SegmentsUnavailableError(RuntimeError):
    """The lane could not be read.

    Raised rather than returning an empty list, because the two are not the same
    and the difference is expensive: an unreadable lane treated as "no
    appearances" would fold an aggregate to zero and *overwrite the real total*.
    An SQS retry is the correct response; a silently emptied rollup is not.
    """


def _sign(url: str, tenant_id: str) -> dict[str, str]:
    from botocore.awsrequest import AWSRequest
    from botocore.session import Session as BotocoreSession

    from shared_utilities.service_signing import sign_platform_request

    headers = {
        "Content-Type": "application/json",
        "X-Tenant-ID": tenant_id,
        "X-Source-Service": SOURCE_SERVICE,
    }
    request = AWSRequest(method="GET", url=url, headers=headers)
    credentials = BotocoreSession().get_credentials()
    if credentials is None:
        raise SegmentsUnavailableError("no AWS credentials available for SigV4 signing")
    sign_platform_request(
        request,
        credentials=credentials.get_frozen_credentials(),
        region=os.environ.get("AWS_REGION", "us-east-1"),
    )
    return dict(request.headers)


def fetch_segment_rows(
    tenant_id: str, asset_id: str, namespace: str, *, alias: str = "production"
) -> list[dict[str, Any]]:
    """Every row of one namespace at *alias*, following the cursor.

    Reads the **named alias** rather than a version number. The event carries the
    version it committed, but by the time this runs a later version may be
    production — and the aggregate must describe what the platform currently
    serves, not what one run happened to write.
    """
    if not ASSETS_API_URL:
        raise SegmentsUnavailableError("ASSETS_API_URL is not set")

    rows: list[dict[str, Any]] = []
    cursor: str | None = None
    base = f"{ASSETS_API_URL.rstrip('/')}/assets/{urllib.parse.quote(asset_id)}/segments"

    while True:
        params = {"namespace": namespace, "alias": alias, "pageSize": str(_PAGE_SIZE)}
        if cursor:
            params["cursor"] = cursor
        url = f"{base}?{urllib.parse.urlencode(params)}"
        try:
            request = urllib.request.Request(  # noqa: S310  # nosec B310
                url, headers=_sign(url, tenant_id), method="GET"
            )
            with urllib.request.urlopen(request, timeout=_TIMEOUT_SECONDS) as response:  # noqa: S310  # nosec B310
                body = json.loads(response.read().decode())
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                # The lane genuinely has no record — distinct from "cannot read".
                # Nothing to aggregate, and no reason to retry.
                logger.info(
                    "Segment lane not found; nothing to aggregate",
                    extra={"asset_id": asset_id, "namespace": namespace},
                )
                return []
            raise SegmentsUnavailableError(
                f"GET segments for {asset_id}/{namespace} failed: HTTP {exc.code}"
            ) from exc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError) as exc:
            raise SegmentsUnavailableError(
                f"GET segments for {asset_id}/{namespace} failed: {exc}"
            ) from exc

        page, cursor = _page_of(body)
        rows.extend(page)
        if not cursor:
            break

    return rows


def _page_of(body: dict[str, Any]) -> tuple[list[dict[str, Any]], str | None]:
    """``(rows, next_cursor)`` from one ``GET /assets/{id}/segments`` response.

    With ``namespace`` set the route answers ``{"data": {"groups": ..., "segments":
    {"namespace", "alias", "version", "items", "pagination"}}}`` — the rows and the
    cursor are one level down, under ``segments``. This used to read ``data.items or
    data.segments``, which found no ``items`` and then extended the row list with the
    ``segments`` DICT, i.e. with its KEYS: every rollup died on
    ``'str' object has no attribute 'get'``, and the cursor was read from a level
    that has none, so a lane past one page would have been silently truncated.

    A response of any other shape raises: an unreadable lane must fail the SQS record
    and keep the previous aggregate, never fold to a smaller total (see
    :class:`SegmentsUnavailableError`).
    """
    data = body.get("data")
    lane = data.get("segments") if isinstance(data, dict) else None
    if not isinstance(lane, dict):
        raise SegmentsUnavailableError(
            "segments response carries no data.segments lane object; refusing to fold "
            "an aggregate from a response this reader does not understand"
        )
    items = lane.get("items")
    if not isinstance(items, list) or not all(isinstance(row, dict) for row in items):
        raise SegmentsUnavailableError("segments response data.segments.items is not a row list")
    pagination = lane.get("pagination") or {}
    return items, pagination.get("nextCursor") or None
