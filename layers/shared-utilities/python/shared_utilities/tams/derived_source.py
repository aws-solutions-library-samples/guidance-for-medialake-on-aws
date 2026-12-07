"""A derived asset's own store Source: created, appended to and closed by reference.

Ported from the TAMS connector's ``cut_store`` (``_plan``, ``_flow_document``,
``_create``, ``_append``, ``_copy_range``, ``_registered``, ``_close``) so the
``derived-source-write`` pipeline node, not the connector, does it (live-source).
The store operations are unchanged; what changed:

* no state row: where to continue is read from each Flow's latest segment (the store is
  the truth), and the plan is recomputed from the origin rendition every run;
* "cut" is gone from the tags: ``medialake.derived_start``, ``medialake.derived_end`` and
  ``medialake.role: derived`` (the others keep their names);
* the origin is a rendition (its root flow and the flows it lists), not a topology probe.

1. **Create.** One new Flow under one new Source per origin Flow of the rendition,
   mirroring it (format, codec, container, essence parameters, bit rates, segment
   duration). Members are PUT before their collector, and the copy never names a Flow
   Media Lake did not create.
2. **Append.** The origin's segments over ``[range start, range end)`` are registered on
   the new media Flows with the same ``object_id``, ``timerange`` and ``ts_offset``: no
   ``get_urls``, no media copied. At most :data:`POSTS_PER_RUN` posts of
   :data:`SEGMENTS_PER_POST` per run; the next run continues from each Flow's latest
   segment, so a batch that failed half-way is never posted twice.
3. **Close.** Once every media Flow covers the range's end (or the origin holds nothing
   more in range), ``flow_status`` becomes ``closed_complete`` on every Flow and Source.

Ids are UUIDv5 of the deployment, tenant, derived asset and origin, exactly as the connector's
computes them, so a retry converges on the same Sources and Flows. Every created Source
and Flow carries the ``medialake.*`` tags; ``medialake.deployment`` is how
:func:`created_by_this_deployment` knows a Source this deployment created. Segment reads
send ``accept_get_urls=`` (``get_segment_refs``); no URL, token or secret is logged.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from shared_utilities.tams.models import (
    TamsDeleteRequestStatus,
    TamsSegmentPostFailure,
    TamsSegmentRef,
    TamsTimeRange,
    TamsTimestamp,
)

#: The namespace every id is a UUIDv5 in. Fixed (the connector's): changing it would make every
#: retry create new Sources instead of finding the ones already written.
NAMESPACE = uuid.UUID("6b3a1c52-0f4e-4d7a-9c21-5e8f2a7d9b40")

TAG_ASSET_ID = "medialake.asset_id"
TAG_TENANT_ID = "medialake.tenant_id"
TAG_DEPLOYMENT = "medialake.deployment"
TAG_CONNECTOR_ID = "medialake.connector_id"
TAG_ORIGIN_SOURCE_ID = "medialake.origin_source_id"
TAG_ORIGIN_FLOW_ID = "medialake.origin_flow_id"
TAG_ORIGIN_LABEL = "medialake.origin_label"
TAG_DERIVED_START = "medialake.derived_start"
TAG_DERIVED_END = "medialake.derived_end"
TAG_ROLE = "medialake.role"
#: The store's own ingest-status tag.
TAG_FLOW_STATUS = "flow_status"
ROLE_DERIVED = "derived"
ROLE_MEMBER = "member"
INGESTING = "ingesting"
CLOSED = "closed_complete"

#: Origin flow fields a new Flow keeps. Everything else (created, timerange,
#: collected_by, read_only, the origin's tags) is the origin's own.
COPIED_FIELDS = (
    "format",
    "codec",
    "container",
    "essence_parameters",
    "avg_bit_rate",
    "max_bit_rate",
    "segment_duration",
)

#: Segments per bulk POST and bulk POSTs per derived asset per run (the connector's bounds: a
#: POST stays near 6 s at the store's measured 0.2-0.25 s per segment).
SEGMENTS_PER_POST = 25
POSTS_PER_RUN = 4
#: Origin segments read per page.
SEGMENT_PAGE = 300

_OVERLAP = "overlap"
_MISSING_OBJECT = "does not exist"


class DerivedSourceDeferredError(Exception):
    """A step that cannot succeed yet (the origin is unreadable); retry later."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


class DerivedSourceFailedError(Exception):
    """A step a retry cannot fix as things are (the store refused a segment)."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code, self.message = code, message


@dataclass(frozen=True)
class DerivedSourceContext:
    """Who is writing: this deployment, the connector's tenant and the connector."""

    deployment: str
    tenant_id: str
    connector_id: str


@dataclass(frozen=True)
class DerivedRangeSpec:
    """The derived asset whose own store Source is written, and its range (ns)."""

    asset_id: str
    start: int
    end: int
    source_ref: str
    label: str | None = None
    origin_label: str | None = None


@dataclass(frozen=True)
class DerivedFlow:
    """One Flow of a derived asset's own store Source and the origin Flow it mirrors."""

    origin_flow_id: str
    flow_id: str
    source_id: str
    #: Whether this Flow carries segments (the origin's media-bearing Flow).
    media: bool
    #: Whether this Flow collects the others (the Source's top Flow).
    collector: bool = False
    #: The end of the last segment registered on it (ns), read from the store.
    registered_until: int | None = None


@dataclass
class AppendResult:
    flows: list[DerivedFlow]
    covered: bool
    segments: int = 0
    gap_ns: int = 0
    posts: int = 0


@dataclass(frozen=True)
class PlannedFlow:
    document: Mapping[str, Any]
    media: bool
    top: bool
    role: str | None = None


# ------------------------------------------------------------------------ identity


def _uuid(*parts: str) -> str:
    return str(uuid.uuid5(NAMESPACE, "|".join(parts)))


def derived_source_id(ctx: DerivedSourceContext, asset_id: str) -> str:
    """The derived asset's top Source: the one it plays from."""
    return _uuid(ctx.deployment, ctx.tenant_id, asset_id)


def member_source_id(ctx: DerivedSourceContext, asset_id: str, origin_source_id: str) -> str:
    return _uuid(ctx.deployment, ctx.tenant_id, asset_id, "source", origin_source_id)


def derived_flow_id(ctx: DerivedSourceContext, asset_id: str, origin_flow_id: str) -> str:
    return _uuid(ctx.deployment, ctx.tenant_id, asset_id, "flow", origin_flow_id)


def _tag(tags: Mapping[str, Any] | None, name: str) -> str | None:
    value = (tags or {}).get(name)
    if isinstance(value, list | tuple):
        value = value[0] if value else None
    return value if isinstance(value, str) and value else None


def created_by_this_deployment(source: Any, deployment: str) -> bool:
    """Whether ``source`` (a Source or a Flow) is one this deployment wrote, any role.

    Matched on ``medialake.deployment``: a Source another Media Lake deployment wrote
    carries that deployment's name and is an ordinary Source here.
    """
    tags = getattr(source, "tags", None)
    if tags is None and isinstance(source, Mapping):
        tags = source.get("tags")
    return (
        bool(deployment)
        and _tag(tags, TAG_ASSET_ID) is not None
        and _tag(tags, TAG_DEPLOYMENT) == deployment
    )


def origin_label_of(source: Any) -> str:
    """The origin a derived Source names (``medialake.origin_label``), for refusals."""
    tags = getattr(source, "tags", None)
    return _tag(tags, TAG_ORIGIN_LABEL) or _tag(tags, TAG_ORIGIN_SOURCE_ID) or "another source"


def derived_tags(
    spec: DerivedRangeSpec,
    ctx: DerivedSourceContext,
    *,
    origin_source_id: str,
    origin_flow_id: str,
    role: str,
) -> dict[str, str]:
    """The tags on one created Flow (and, copied by the store, on its new Source)."""
    return {
        TAG_ASSET_ID: spec.asset_id,
        TAG_TENANT_ID: ctx.tenant_id,
        TAG_DEPLOYMENT: ctx.deployment,
        TAG_CONNECTOR_ID: ctx.connector_id,
        TAG_ORIGIN_SOURCE_ID: origin_source_id,
        TAG_ORIGIN_FLOW_ID: origin_flow_id,
        TAG_ORIGIN_LABEL: spec.origin_label or spec.source_ref,
        TAG_DERIVED_START: str(TamsTimestamp(spec.start)),
        TAG_DERIVED_END: str(TamsTimestamp(spec.end)),
        TAG_ROLE: role,
        TAG_FLOW_STATUS: INGESTING,
    }


# -------------------------------------------------------------------------- create


def plan_flows(
    client: Any,
    *,
    root_flow_id: str,
    rendition_flow_ids: Collection[str],
    media_flow_ids: Collection[str],
) -> list[PlannedFlow]:
    """The origin Flows to mirror, members first, the root last.

    ``rendition_flow_ids`` are the Flows the origin rendition lists (its components and
    entries); a root collection member outside them (another ladder rung) is not copied.
    ``media_flow_ids`` are the rendition's components: the Flows that carry segments.
    """
    top_doc = client.get_flow_document(root_flow_id)
    if top_doc is None:
        raise DerivedSourceDeferredError(
            "ORIGIN_FLOW_MISSING", "The origin's Flow could not be read"
        )
    wanted = set(rendition_flow_ids)
    media = set(media_flow_ids)
    members = top_doc.get("flow_collection") or [
        {"id": member_id} for member_id in client.get_flow_collection(root_flow_id)
    ]
    plan: list[PlannedFlow] = []
    for member in members:
        member_id = str(member.get("id") or "")
        if not member_id or member_id not in wanted:
            continue
        doc = client.get_flow_document(member_id)
        if doc is None:
            continue  # a collection member the store no longer has is not copied
        # A collection names each member's role; the format's essence when it does not.
        role = member.get("role") or str(doc.get("format") or "").rsplit(":", 1)[-1] or None
        plan.append(PlannedFlow(doc, member_id in media, False, role))
    plan.append(PlannedFlow(top_doc, root_flow_id in media, True, None))
    return plan


def flow_document(
    origin: Mapping[str, Any],
    *,
    flow_id: str,
    source_id: str,
    spec: DerivedRangeSpec,
    tags: Mapping[str, str],
    collection: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "id": flow_id,
        "source_id": source_id,
        "label": spec.label or spec.origin_label or spec.asset_id,
        "description": f"Media Lake derived asset of {spec.origin_label or spec.source_ref}",
        "tags": dict(tags),
    }
    for name in COPIED_FIELDS:
        if origin.get(name) is not None:
            document[name] = origin[name]
    if collection:
        document["flow_collection"] = [dict(member) for member in collection]
    return document


def create(
    client: Any,
    plan: Sequence[PlannedFlow],
    *,
    spec: DerivedRangeSpec,
    ctx: DerivedSourceContext,
) -> list[DerivedFlow]:
    """PUT every planned Flow (members before their collector) and repair Source tags.

    Idempotent: the ids are deterministic, so a repeated run replaces the same Flows.
    """
    top_origin_source = str(plan[-1].document.get("source_id") or "")
    sources: dict[str, str] = {top_origin_source: derived_source_id(ctx, spec.asset_id)}
    flows: list[DerivedFlow] = []
    collection: list[dict[str, Any]] = []
    source_tags: dict[str, dict[str, str]] = {}
    for planned in plan:
        doc = planned.document
        origin_flow = str(doc["id"])
        origin_source = str(doc.get("source_id") or "")
        source_id = sources.setdefault(
            origin_source, member_source_id(ctx, spec.asset_id, origin_source)
        )
        flow_id = derived_flow_id(ctx, spec.asset_id, origin_flow)
        tags = derived_tags(
            spec,
            ctx,
            origin_source_id=origin_source,
            origin_flow_id=origin_flow,
            role=ROLE_DERIVED if planned.top else ROLE_MEMBER,
        )
        client.put_flow(
            flow_document(
                doc,
                flow_id=flow_id,
                source_id=source_id,
                spec=spec,
                tags=tags,
                collection=collection if planned.top else (),
            )
        )
        if not planned.top:
            collection.append({"id": flow_id, **({"role": planned.role} if planned.role else {})})
        source_tags.setdefault(source_id, tags)
        flows.append(
            DerivedFlow(
                origin_flow_id=origin_flow,
                flow_id=flow_id,
                source_id=source_id,
                media=planned.media,
                collector=planned.top,
            )
        )
    # The store copies a new Flow's tags onto the Source it creates; a Source made by an
    # earlier, failed attempt is repaired here.
    for source_id, tags in source_tags.items():
        _ensure_source_tags(client, source_id, tags)
    return flows


def _ensure_source_tags(client: Any, source_id: str, tags: Mapping[str, str]) -> None:
    source = client.get_source(source_id)
    held = dict(getattr(source, "tags", None) or {})
    for name, value in tags.items():
        if _tag(held, name) != value:
            client.put_source_tag(source_id, name, value)


# -------------------------------------------------------------------------- append


def _ns(stamp: Any) -> int:
    return stamp.total_nanoseconds


def append(
    client: Any,
    flows: Sequence[DerivedFlow],
    *,
    spec: DerivedRangeSpec,
    head: int,
    source_complete: bool,
    budget: int = POSTS_PER_RUN,
) -> AppendResult:
    """Register the origin's segments up to ``min(head, range end)`` on each media Flow.

    Continues from each Flow's latest segment. ``covered`` is true once every media Flow
    reaches the range's end, or the origin holds nothing more in range and never will
    (``source_complete``, or the head is past the range): the rest is a gap.
    """
    result = AppendResult(flows=list(flows), covered=True)
    left = budget
    for index, flow in enumerate(result.flows):
        if not flow.media:
            continue
        latest = client.get_latest_segment(flow.flow_id)
        registered = _ns(latest.timerange.end) if latest is not None else flow.registered_until
        flow = replace(flow, registered_until=registered)
        result.flows[index] = flow
        if registered is not None and registered >= spec.end:
            continue
        start = registered if registered is not None else spec.start
        until = min(head, spec.end)
        registered, left, exhausted = _copy_range(
            client, flow, spec, start=start, until=until, budget=left, result=result
        )
        result.flows[index] = replace(flow, registered_until=registered)
        if registered >= spec.end:
            continue
        if exhausted and (source_complete or head >= spec.end):
            result.gap_ns += spec.end - registered
            continue
        result.covered = False
    result.posts = budget - left
    return result


def _copy_range(
    client: Any,
    flow: DerivedFlow,
    spec: DerivedRangeSpec,
    *,
    start: int,
    until: int,
    budget: int,
    result: AppendResult,
) -> tuple[int, int, bool]:
    """``(registered until, POSTs left, whether every origin segment in range was read)``."""
    registered = start
    if start >= until:
        return registered, budget, True
    window = TamsTimeRange(start=TamsTimestamp(start), end=TamsTimestamp(until))
    pending: list[TamsSegmentRef] = []
    page: str | None = None
    while True:
        answer = client.get_segment_refs(flow.origin_flow_id, window, page=page, limit=SEGMENT_PAGE)
        for segment in answer.items:
            seg_start, seg_end = _ns(segment.timerange.start), _ns(segment.timerange.end)
            if seg_end <= spec.start or seg_start >= spec.end or seg_end <= registered:
                continue
            pending.append(segment)
        page = answer.next_page
        while len(pending) >= SEGMENTS_PER_POST or (page is None and pending):
            if budget <= 0:
                return registered, budget, False
            batch, pending = pending[:SEGMENTS_PER_POST], pending[SEGMENTS_PER_POST:]
            failures = client.post_segments(flow.flow_id, batch)
            budget -= 1
            registered = _registered(batch, failures, registered, result)
        if page is None:
            return registered, budget, True


def _registered(
    batch: Sequence[TamsSegmentRef],
    failures: Iterable[TamsSegmentPostFailure],
    registered: int,
    result: AppendResult,
) -> int:
    """How far ``batch`` registered the Flow; a refusal a retry cannot fix fails the run."""
    refused = {failure.object_id: failure for failure in failures}
    for segment in batch:
        seg_start, seg_end = _ns(segment.timerange.start), _ns(segment.timerange.end)
        failure = refused.get(segment.object_id)
        if seg_start > registered:
            result.gap_ns += seg_start - registered
        if failure is None:
            result.segments += 1
        elif _MISSING_OBJECT in failure.summary.casefold():
            # The origin's object is gone (store retention): the origin has no media here.
            result.gap_ns += seg_end - seg_start
        elif _OVERLAP not in failure.summary.casefold():
            raise DerivedSourceFailedError(
                "SEGMENTS_REFUSED", f"The store refused a segment: {failure.summary}"
            )
        # An overlap: the Flow already holds this time, which is what a retry wants.
        registered = max(registered, seg_end)
    return registered


# --------------------------------------------------------------------------- close


def close(client: Any, flows: Sequence[DerivedFlow]) -> None:
    """Mark every Flow and Source ``closed_complete``."""
    for flow in flows:
        client.put_flow_tag(flow.flow_id, TAG_FLOW_STATUS, CLOSED)
    for source_id in dict.fromkeys(flow.source_id for flow in flows):
        client.put_source_tag(source_id, TAG_FLOW_STATUS, CLOSED)


# -------------------------------------------------------------------------- delete


@dataclass
class DeleteResult:
    """What :func:`delete_source` did for one purged derived asset."""

    #: The derived asset's top Source did not exist (nothing to delete).
    missing: bool = False
    #: Flows deleted at once (no segments) or by a delete request.
    deleted: int = 0
    #: Flows left in place because their tags do not name this deployment and asset.
    refused: int = 0
    #: The store's delete requests still to finish.
    requests: list[str] | None = None


def _flow_tags_match(document: Mapping[str, Any], asset_id: str, deployment: str) -> bool:
    tags = document.get("tags") or {}
    return _tag(tags, TAG_ASSET_ID) == asset_id and _tag(tags, TAG_DEPLOYMENT) == deployment


def delete_source(client: Any, ctx: DerivedSourceContext, asset_id: str) -> DeleteResult:
    """Delete a purged derived asset's own store Source: its Flows, collector first.

    The Source id is recomputed (UUIDv5), never read from state. Only Flows whose
    ``medialake.asset_id`` and ``medialake.deployment`` tags name this asset and this
    deployment are deleted (the connector's ``forget`` rule); media objects are never
    deleted, because the origin's segments reference them. A Flow with segments is
    deleted by a store delete request, returned in ``requests`` to be followed. A Source
    that does not exist is success.
    """
    result = DeleteResult(requests=[])
    top = derived_source_id(ctx, asset_id)
    source = client.get_source(top)
    if source is None:
        result.missing = True
        return result
    collectors = [flow.id for flow in client.list_flows(source_id=top)]
    members: list[str] = []
    for collector in collectors:
        members.extend(client.get_flow_collection(collector))
    for flow_id in dict.fromkeys([*collectors, *members]):
        document = client.get_flow_document(flow_id)
        if document is None:
            continue  # already gone
        if not _flow_tags_match(document, asset_id, ctx.deployment):
            result.refused += 1
            continue
        request = client.delete_flow(flow_id)
        result.deleted += 1
        if request:
            result.requests.append(request)
    return result


def pending_deletes(client: Any, request_ids: Iterable[str]) -> list[str]:
    """The delete requests the store has not finished; an errored one fails the step."""
    pending: list[str] = []
    for request_id in request_ids:
        request = client.get_delete_request(request_id)
        if request is None or request.status is TamsDeleteRequestStatus.DONE:
            continue
        if request.status is TamsDeleteRequestStatus.ERROR:
            raise DerivedSourceFailedError(
                "STORE_DELETE_FAILED", "The store could not delete a Flow"
            )
        pending.append(request_id)
    return pending


__all__ = [
    "CLOSED",
    "NAMESPACE",
    "POSTS_PER_RUN",
    "ROLE_DERIVED",
    "ROLE_MEMBER",
    "SEGMENTS_PER_POST",
    "AppendResult",
    "DeleteResult",
    "DerivedFlow",
    "DerivedRangeSpec",
    "DerivedSourceContext",
    "DerivedSourceDeferredError",
    "DerivedSourceFailedError",
    "PlannedFlow",
    "append",
    "close",
    "create",
    "created_by_this_deployment",
    "delete_source",
    "derived_flow_id",
    "derived_source_id",
    "derived_tags",
    "flow_document",
    "member_source_id",
    "origin_label_of",
    "pending_deletes",
    "plan_flows",
]
