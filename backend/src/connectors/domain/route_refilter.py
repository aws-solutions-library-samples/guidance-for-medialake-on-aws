"""A connector's event routes: their pattern, and when they must be re-filtered.

A connector's route (a classic rule, or its EventsV2 subscribers) matches S3 events by
bucket, by ``prefix`` (the S3 key prefix) and by detail type. Two things re-filter it:

* **A connector update** that changes ``prefix`` or ``prefix_filter``
  (:func:`routes_need_refilter`). A change to ``prefix`` alone used to leave the route
  on the old prefix.
* **A platform change to the pattern itself** (:data:`ROUTE_PATTERN_VERSION`). Adding a
  detail type to :data:`S3_CONNECTOR_DETAIL_TYPES` changes no connector record, so
  existing routes would keep the old list forever.
  Each connector records the pattern version its route was built with
  (``route_pattern_version``; absent means stale) and the liveness probe re-filters stale
  ones a few per run (:func:`plan_route_reconcile`, :data:`RECONCILE_BUDGET_PER_RUN`).

Pacing matters because an EventsV2 subscriber accepts 24 filter changes per 24 hours
and the bus applies one subscriber create, update or delete at a time. One version bump
costs each subscriber one change.

Routes that live in another account (cross-account connectors, satellites) are
re-filtered through the satellite's provisioning role (``location: "remote"``): the
probe assumes it with the satellite's external id and puts the rule on that account's
bus. When the role cannot be assumed or the rule cannot be put, the connector stays
marked ``route_pattern_stale`` so it shows an update is required, and the next update
through its own provisioner rebuilds the pattern. A route with no known account or no
rule is only marked stale.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from shared_utilities.event_constants import S3_CONNECTOR_DETAIL_TYPES


def _setting(record: Mapping[str, Any], declared: str, legacy: str) -> Any:
    """A declared setting from the record's ``config``, else the top-level field a record
    written before connector types declared their settings carries."""
    config = record.get("config") if isinstance(record.get("config"), Mapping) else {}
    value = config.get(declared)
    return value if value is not None else record.get(legacy)


def part_ingest(record: Mapping[str, Any]) -> bool:
    """Whether the connector registers an object from the first part of its upload."""
    return bool(_setting(record, "partIngest", "part_ingest"))


#: S3's EventBridge detail-types for multipart-upload progress, added to the route of a
#: first-part-intake connector (``part_ingest``): one event per UploadPart, one per
#: AbortMultipartUpload. The S3 connector maps the same names
#: (``_EVENTBRIDGE_TO_S3_EVENT``). Kept out of :data:`S3_CONNECTOR_DETAIL_TYPES`, which
#: every connector's route and the shared EventsV2 ``aws.s3`` event source carry.
PART_INGEST_DETAIL_TYPES = (
    "Object Multipart Upload Part Created",
    "Object Multipart Upload Aborted",
)

#: Update fields that change what a connector's route must match.
ROUTE_FIELDS = frozenset({"prefix", "prefix_filter"})

#: Version of :func:`build_s3_event_pattern`. Bump it whenever its output changes for
#: an unchanged connector (a detail type added, a filter key added).
#:
#: 1: the ten object, restore, tag, tier and ACL detail types.
#: 2: adds ``Object Annotation Created`` / ``Removed`` (explicit version links).
ROUTE_PATTERN_VERSION = 2

#: Stale connectors re-filtered per probe run (the probe runs every 5 minutes).
RECONCILE_BUDGET_PER_RUN = 20

#: Record field holding the pattern version a connector's route was built with.
VERSION_FIELD = "route_pattern_version"
#: Record field set when a route in another account could not be re-filtered.
STALE_FIELD = "route_pattern_stale"


def routes_need_refilter(updates: Mapping[str, Any]) -> bool:
    """Whether ``updates`` (snake_case update fields) changes the route's pattern."""
    return not ROUTE_FIELDS.isdisjoint(updates)


def route_bucket_name(record: Mapping[str, Any]) -> str:
    """The bucket whose S3 events a connector's route matches, or ``""`` when unknown.

    A connector with its own landing bucket (``landing_bucket_name``) is fed by that
    bucket: its settings name a bucket in another cloud, or none at all. Any other
    connector is fed by the bucket it watches (``bucketName``).
    """
    landing = str(record.get("landing_bucket_name") or "")
    if landing:
        return landing
    return str(_setting(record, "bucketName", "bucket_name") or "")


def build_s3_event_pattern(
    bucket_name: str, prefix: str | None = None, *, part_ingest: bool = False
) -> str:
    """The EventBridge pattern for the S3 events a connector consumes.

    The single builder for every path: the classic same-account rule, the satellite
    rule, the rule on a customer's bus, and the EventsV2 subscriber filter. With
    ``part_ingest`` the pattern also matches :data:`PART_INGEST_DETAIL_TYPES`.

    Raises ``ValueError`` for an empty bucket name: such a pattern matches no event, so
    a route written with it silently stops the connector's intake. (Seen live: the
    route reconcile rebuilt a landing connector's filter from ``bucketName``, which that
    shape does not have, and the connector's copies never became assets.)
    """
    if not bucket_name:
        raise ValueError("a route needs the name of the bucket whose events it matches")
    pattern: dict[str, Any] = {
        "source": ["aws.s3"],
        "detail-type": list(S3_CONNECTOR_DETAIL_TYPES),
        "detail": {"bucket": {"name": [bucket_name]}},
    }
    if part_ingest:
        pattern["detail-type"] += list(PART_INGEST_DETAIL_TYPES)
    if prefix:
        pattern["detail"]["object"] = {"key": [{"prefix": prefix}]}
    return json.dumps(pattern)


def route_pattern_version(connector: Mapping[str, Any]) -> int:
    """The pattern version recorded on ``connector``; a record without one is 0 (stale)."""
    try:
        return int(connector.get(VERSION_FIELD) or 0)
    except (TypeError, ValueError):
        return 0


def _subscriber_arns(connector: Mapping[str, Any]) -> list[str]:
    raw = connector.get("event_bridge_subscriber_arns") or ""
    return [a for a in str(raw).split(",") if a]


def remote_account(connector: Mapping[str, Any], *, main_account: str) -> str:
    """The other account a connector's route lives in, or ``""``.

    A cross-account connector records ``deployment_account_id``; a satellite connector
    also records ``satellite_account_id``.
    """
    for field in ("deployment_account_id", "satellite_account_id"):
        account = str(connector.get(field) or "")
        if account and main_account and account != main_account:
            return account
    return ""


def route_location(connector: Mapping[str, Any], *, main_account: str) -> str:
    """Where a connector's route lives: ``v2``, ``classic``, ``remote``, ``external`` or ``none``.

    ``remote`` is a classic rule in another account (a satellite, or a cross-account
    connector served by one) that the primary re-filters by assuming the satellite's
    provisioning role. ``external`` is a route in another account or Region that cannot
    be reached that way (no known account, or no rule name); it can only be marked stale.
    """
    account = remote_account(connector, main_account=main_account)
    if account and connector.get("event_bridge_rule_name"):
        return "remote"
    if account or connector.get("satellite_region"):
        return "external"
    if _subscriber_arns(connector):
        return "v2"
    if connector.get("event_bridge_rule_name"):
        return "classic"
    return "none"


def plan_route_reconcile(
    connectors: list[Mapping[str, Any]],
    *,
    main_account: str,
    main_region: str,
    budget: int = RECONCILE_BUDGET_PER_RUN,
) -> tuple[list[dict[str, Any]], list[Mapping[str, Any]]]:
    """Choose which stale routes to re-filter this run.

    Returns ``(refilter, mark_stale)``. ``refilter`` holds at most ``budget`` entries
    ``{connector, location, pattern, rule_name, subscriber_arns, region, credentials}``.
    ``credentials`` is ``None`` for the primary account; for ``location == "remote"`` it
    is ``{"source": "satellite_directory", "tenant_id", "account_id"}``, naming where
    the role and external id to assume are read. Remote connectors not yet marked stale
    go first, so connectors that keep being denied cannot starve the rest of the budget.
    ``mark_stale`` holds external connectors not yet marked. Connectors already at
    :data:`ROUTE_PATTERN_VERSION`, or with no route, are left alone.
    """
    refilter: list[dict[str, Any]] = []
    mark_stale: list[Mapping[str, Any]] = []
    candidates: list[tuple[Mapping[str, Any], str]] = []
    for connector in connectors:
        if route_pattern_version(connector) >= ROUTE_PATTERN_VERSION:
            continue
        location = route_location(connector, main_account=main_account)
        if location == "none":
            continue
        if location == "external":
            if not connector.get(STALE_FIELD):
                mark_stale.append(connector)
            continue
        candidates.append((connector, location))
    # Stable: a remote route already marked stale was denied before; try the rest first.
    candidates.sort(key=lambda c: bool(c[0].get(STALE_FIELD)))
    # A route whose bucket is not on the record is left as it is: a filter rebuilt with no
    # bucket would match nothing and stop the connector's intake.
    candidates = [c for c in candidates if route_bucket_name(c[0])]
    for connector, location in candidates[:budget]:
        credentials = (
            {
                "source": "satellite_directory",
                "tenant_id": str(connector.get("tenant_id") or ""),
                "account_id": remote_account(connector, main_account=main_account),
            }
            if location == "remote"
            else None
        )
        refilter.append(
            {
                "connector": connector,
                "location": location,
                # part_ingest from the record, or the reconcile would strip a
                # first-part-intake connector's multipart-upload events from its route.
                "pattern": build_s3_event_pattern(
                    route_bucket_name(connector),
                    _setting(connector, "prefix", "prefix"),
                    part_ingest=part_ingest(connector),
                ),
                "rule_name": str(connector.get("event_bridge_rule_name") or ""),
                "subscriber_arns": _subscriber_arns(connector),
                "region": str(
                    connector.get("satellite_region")
                    or connector.get("deployment_region")
                    or _setting(connector, "bucketRegion", "bucket_region")
                    or main_region
                ),
                "credentials": credentials,
            }
        )
    return refilter, mark_stale
