"""derived-source-write 1.0.3: each derived asset with write-back gets its own store Source,
filled by reference (live-source, decision 35).

After ``live-source-timeline`` on the Default TAMS Pipeline. For each derived asset in its
output with ``write_back`` that is **due** under ``appendBatchSegments``:

1. **Credentials**: the connector's write integration, which must reach the read
   integration's store with read, write and delete and without admin.
2. **Ensure** its own Source and Flows: ids are UUIDv5 of the deployment, tenant, derived
   asset and origin flow, so a retry converges; when the top Source does not exist yet
   every Flow of the origin rendition is PUT (members before their collector) and
   ``TamsDerivedSourceCreated`` is published. The origin rendition is the one on the
   edge (``origin_external_id``), read from the source asset's renditions, else from the
   store with the same snapshot read the refresh node runs.
3. **Append** from each Flow's latest segment: at most 4 posts of 25 segments a run,
   segments registered by reference (no media copied). An overlap is "already holds
   this time".
4. **Close** every Flow and Source ``closed_complete`` once the range is closed and
   covered.

**Batching.** ``appendBatchSegments`` 1 (the default) appends on every run. A higher value
N appends only when the range opens, when it closes, or when the head has crossed an
N-segment boundary since the stored head; an asset that is not due makes no store
request and no credential resolve, and is output ``skipped: batching``. The rule keeps no
state: the next due run appends everything waiting, from each Flow's latest segment.

**Recovery** (1.0.1, bounded and isolated in 1.0.2 and 1.0.3). A ``recovered`` item
(``live-source-timeline`` 1.0.1 or later found a closed range without an attached own
store Source) is written after every live item and gets up to :data:`RECOVERY_POSTS`
posts in this run instead of 4. A failure on it does not fail the run:

* a transient one (the store or the platform did not answer, the origin could not be
  read whole) is output as ``deferred``; each later recovery check that finds the range
  resumes from each Flow's latest segment until it is covered, closed and attached;
* a permanent one (a refusal, a malformed range, an unusable write integration) is
  output as ``failed`` with its reason instead of being reported as waiting for the
  next check. Nothing is stored for it: a later recovery check that finds the range
  tries it again and, until an operator fixes the cause, outputs ``failed`` again.

Both are logged at WARNING and counted in ``DerivedSourceRecoveriesUnwritten{Outcome}``.
1.0.3 applies the same rule to the work before the first write (credentials, the
origin rendition) when every due item is recovered, so a run with no live append due
never fails the step, and is never retried, for a back-fill. When a live append is due
in the same run, that work fails the run as before, because the live append needs it.
A successful back-fill still lengthens the run by up to about 70 s.

The output lists every asset's outcome and ``any_covered`` for the branch to
``derived-source-attach``. Ids and counts only.
"""

from __future__ import annotations

import os
from typing import Any, NoReturn

from medialake_node_core import redaction
from medialake_node_core.events import EventPublisher
from medialake_node_core.service_urls import get_base_url
from shared_utilities.event_constants import EventTypes
from shared_utilities.tams.derived_source import (
    POSTS_PER_RUN,
    DerivedFlow,
    DerivedRangeSpec,
    DerivedSourceContext,
    DerivedSourceDeferredError,
    DerivedSourceFailedError,
    append,
    close,
    create,
    derived_flow_id,
    derived_source_id,
    plan_flows,
)
from shared_utilities.tams.nodes import (
    NodeMetrics,
    OriginRendition,
    Platform,
    PlatformCallError,
    StoreAccessError,
    append_batch_segments,
    append_due,
    deployment_name,
    ns,
    open_store,
    optional_ns,
    origin_from_asset,
    origin_from_snapshot,
    store_failure,
)
from shared_utilities.tams.renditions import SnapshotError, read_snapshot

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda, without the layer on the path
    import sys
    from pathlib import Path

    sys.path.insert(
        0, str(Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python")
    )
    from node_middleware import (  # noqa: E402
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )

#: Where ``TamsDerivedSourceCreated`` is published from (its contract's source).
PIPELINES_SOURCE = "media-lake.pipelines"
SKIPPED_BATCHING = "batching"
#: Posts of 25 segments a ``recovered`` range gets in one run (shared by its media Flows).
#: A live store took 8-9 s per POST (a test deployment, so 8 posts are about 70 s,
#: well inside the node's 300 s timeout: the gate execution that holds the source's
#: ordered group waits at most that long for a back-fill. An hour of 7 s segments on a
#: video and an audio Flow (about 42 posts) takes about 6 recovery checks.
RECOVERY_POSTS = 8
OUTCOME_DEFERRED = "deferred"
OUTCOME_FAILED = "failed"


def _raise(exc: PlatformCallError, what: str) -> NoReturn:
    message = f"{what}: {exc.status} {exc.code} {exc.message}"
    if exc.retryable:
        raise NodeTransientError(message) from None
    raise NodePermanentError(message) from None


def _raise_store(exc: BaseException, what: str) -> NoReturn:
    if isinstance(exc, DerivedSourceDeferredError):
        raise NodeTransientError(f"{what}: {exc.code} {exc.message}") from None
    if isinstance(exc, DerivedSourceFailedError):
        raise NodePermanentError(f"{what}: {exc.code} {exc.message}") from None
    if isinstance(exc, PlatformCallError):
        _raise(exc, what)
    failure = store_failure(exc)
    if failure is None:
        raise exc
    error = NodeTransientError if failure.retryable else NodePermanentError
    raise error(f"{what}: {failure.code} {failure.message}") from None


def _register_secret(value: str) -> None:
    red = redaction.current()
    if red is not None:
        red.register(value, label="tams-integration")


def _origin(
    platform: Platform, client: Any, *, source_asset_id: str, source_ref: str, external_id: str
) -> OriginRendition:
    try:
        source_asset = platform.get_asset(source_asset_id)
    except PlatformCallError as exc:
        _raise(exc, f"source asset {source_asset_id} could not be read")
    origin = origin_from_asset(source_asset, external_id)
    if origin is not None:
        return origin
    # Before the source asset's first snapshot: the same read and mapping, done here. A
    # read that is not complete fails the run; the pipeline retries it (rule).
    try:
        snapshot = read_snapshot(client, source_ref)
    except SnapshotError as exc:
        raise NodeTransientError(f"the origin could not be read whole: {exc.code}") from None
    origin = origin_from_snapshot(snapshot.renditions, external_id)
    if origin is None:
        raise NodeTransientError(
            f"ORIGIN_RENDITION_MISSING: the source has no rendition {external_id} to mirror"
        )
    return origin


def _flows(ctx: DerivedSourceContext, asset_id: str, origin: OriginRendition) -> list[DerivedFlow]:
    """The Flows an existing derived Source has, from the ids alone (no store read)."""
    media = set(origin.media_flow_ids)
    return [
        DerivedFlow(
            origin_flow_id=flow_id,
            flow_id=derived_flow_id(ctx, asset_id, flow_id),
            source_id="",
            media=flow_id in media,
            collector=flow_id == origin.root_flow_id,
        )
        for flow_id in origin.flow_ids
    ]


def _with_sources(client: Any, flows: list[DerivedFlow]) -> list[DerivedFlow]:
    """``flows`` with each one's Source id read from its document (only for the close)."""
    out = []
    for flow in flows:
        if flow.source_id:
            out.append(flow)
            continue
        document = client.get_flow_document(flow.flow_id) or {}
        source_id = str(document.get("source_id") or "")
        if not source_id:
            raise DerivedSourceDeferredError("DERIVED_FLOW_MISSING", "A derived Flow is missing")
        out.append(
            DerivedFlow(
                origin_flow_id=flow.origin_flow_id,
                flow_id=flow.flow_id,
                source_id=source_id,
                media=flow.media,
                collector=flow.collector,
            )
        )
    return out


def _announce(ctx: NodeContext, detail: dict[str, Any]) -> None:
    """``TamsDerivedSourceCreated`` (informational; a failure to publish never fails the run)."""
    bus = os.environ.get("EVENT_BUS_NAME", "")
    if not bus:
        return
    try:
        EventPublisher(
            event_bus_name=bus, correlation_id=ctx.correlation_id, source=PIPELINES_SOURCE
        ).publish(EventTypes.TAMS_DERIVED_SOURCE_CREATED, detail)
    except Exception:  # noqa: BLE001 — informational: audit misses one line, the run goes on
        ctx.logger.warning(
            "derived-source-write: TamsDerivedSourceCreated not published",
            extra={"asset_id": detail.get("asset_id")},
        )


def _unwritten(
    ctx: NodeContext,
    metrics: NodeMetrics,
    item: dict[str, Any],
    exc: NodeTransientError | NodePermanentError,
) -> dict[str, Any]:
    """The outcome of a recovered item this run did not write: ``deferred`` for a
    transient failure (the next recovery check resumes it), ``failed`` with its reason
    for a permanent one. Logged at WARNING and counted either way, never raised: a
    back-fill is never retried by a step retry that holds the source's ordered group."""
    outcome = OUTCOME_FAILED if isinstance(exc, NodePermanentError) else OUTCOME_DEFERRED
    reason = str(exc)
    ctx.logger.warning(
        "derived-source-write: recovered range failed"
        if outcome == OUTCOME_FAILED
        else "derived-source-write: recovered range deferred to the next check",
        extra={"asset_id": item["asset_id"], "outcome": outcome, "reason": reason},
    )
    metrics.recovery_unwritten(outcome)
    return {
        "asset_id": item["asset_id"],
        "outcome": outcome,
        "recovered": True,
        "reason": reason,
    }


def _prepare(
    ctx: NodeContext,
    *,
    connector_id: str,
    source_ref: str,
    source_asset_id: str,
    external_id: str,
    metrics: NodeMetrics,
) -> tuple[Any, DerivedSourceContext, OriginRendition]:
    """``(store, context, origin)``: what every due item's write needs. Raises only the
    node's typed errors."""
    if not external_id:
        raise NodeTransientError(
            "the source has no playing rendition yet, so there is no origin to mirror"
        )
    deployment = deployment_name(
        os.environ.get("RESOURCE_PREFIX", ""), os.environ.get("ENVIRONMENT", "")
    )
    if not deployment:
        raise NodePermanentError("RESOURCE_PREFIX and ENVIRONMENT are not set on this node")
    try:
        platform = Platform(ctx.http, get_base_url(), connector_id=connector_id)
    except (RuntimeError, PlatformCallError) as exc:
        raise NodePermanentError(f"this node cannot reach the platform API: {exc}") from None
    try:
        store = open_store(
            platform, platform.get_connector(), write=True, register=_register_secret
        )
    except StoreAccessError as exc:
        metrics.write_failure("credentials")
        raise NodePermanentError(f"{exc.code}: {exc.message}") from None
    except PlatformCallError as exc:
        metrics.write_failure("credentials")
        _raise(exc, "the connector's write integration could not be used")
    dctx = DerivedSourceContext(
        deployment=deployment, tenant_id=ctx.tenant_id, connector_id=connector_id
    )
    try:
        origin = _origin(
            platform,
            store.client,
            source_asset_id=source_asset_id,
            source_ref=source_ref,
            external_id=external_id,
        )
    except (NodeTransientError, NodePermanentError):
        raise
    except Exception as exc:  # noqa: BLE001 — classified, never swallowed
        _raise_store(exc, "the origin rendition could not be read")
    return store, dctx, origin


def _write_one(
    ctx: NodeContext,
    client: Any,
    item: dict[str, Any],
    *,
    origin: OriginRendition,
    dctx: DerivedSourceContext,
    source_ref: str,
    source_asset_id: str,
    host: str,
    metrics: NodeMetrics,
) -> dict[str, Any]:
    asset_id = str(item["asset_id"])
    rng = item.get("range") or {}
    try:
        spec = DerivedRangeSpec(
            asset_id=asset_id,
            start=ns(rng.get("start"), "range.start"),
            end=ns(rng.get("end"), "range.end"),
            source_ref=source_ref,
        )
        head = ns(item.get("head"), "head")
    except ValueError as exc:
        raise NodePermanentError(f"live-source-timeline's output is malformed: {exc}") from None
    closed = bool(item.get("closed"))
    top = derived_source_id(dctx, asset_id)
    created = False
    kind = "create"
    try:
        if client.get_source(top) is None:
            plan = plan_flows(
                client,
                root_flow_id=origin.root_flow_id,
                rendition_flow_ids=origin.flow_ids,
                media_flow_ids=origin.media_flow_ids,
            )
            flows = create(client, plan, spec=spec, ctx=dctx)
            created = True
        else:
            flows = _flows(dctx, asset_id, origin)
        kind = "append"
        recovered = bool(item.get("recovered"))
        result = append(
            client,
            flows,
            spec=spec,
            head=head,
            source_complete=closed,
            budget=RECOVERY_POSTS if recovered else POSTS_PER_RUN,
        )
        covered = closed and result.covered
        if covered:
            kind = "close"
            close(client, _with_sources(client, result.flows))
    except Exception as exc:  # noqa: BLE001 — classified below, never swallowed
        metrics.write_failure(kind)
        _raise_store(exc, f"derived asset {asset_id}'s own source could not be written")
    if created:
        _announce(
            ctx,
            {
                "tenant_id": ctx.tenant_id,
                "connector_id": dctx.connector_id,
                "asset_id": asset_id,
                "source_asset_id": source_asset_id,
                "derived_source_id": top,
                "flow_ids": [f.flow_id for f in flows][:24],
                "origin_external_id": origin.external_id,
                "store": host,
            },
        )
    metrics.segments_appended(result.segments)
    return {
        "asset_id": asset_id,
        "outcome": "written",
        "derived_source_id": top,
        "root_flow_id": derived_flow_id(dctx, asset_id, origin.root_flow_id),
        "origin_external_id": origin.external_id,
        "created": created,
        "segments": result.segments,
        "posts": result.posts,
        "gap_seconds": round(result.gap_ns / 1_000_000_000, 3),
        "closed": closed,
        "covered": covered,
        "recovered": bool(item.get("recovered")),
        "range": {"start": str(spec.start), "end": str(spec.end)},
        "rule_id": item.get("rule_id"),
        "method": item.get("method"),
    }


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    data = inputs.data if isinstance(inputs.data, dict) else {}
    connector_id = str(data.get("connector_id") or "")
    source_ref = str(data.get("source_ref") or "")
    source_asset_id = str(data.get("source_asset_id") or "")
    external_id = str(data.get("origin_external_id") or "")
    if not (connector_id and source_ref and source_asset_id):
        raise NodePermanentError(
            "derived-source-write reads live-source-timeline's output: wire it after that node"
        )
    try:
        every = append_batch_segments((ctx.config or {}).get("appendBatchSegments"))
    except ValueError as exc:
        raise NodePermanentError(str(exc)) from None
    metrics = NodeMetrics(connector_id)

    outcomes: list[dict[str, Any]] = []
    due: list[dict[str, Any]] = []
    for item in data.get("derived") or []:
        if not isinstance(item, dict) or not item.get("asset_id"):
            continue
        if not item.get("write_back"):
            outcomes.append({"asset_id": item["asset_id"], "skipped": "no_write_back"})
            continue
        try:
            is_due = append_due(
                every=every,
                opened=bool(item.get("opened")),
                closed=bool(item.get("closed")),
                previous_head=optional_ns(item.get("previous_head"), "previous_head"),
                head=ns(item.get("head"), "head"),
                range_start=ns(item.get("range_start"), "range_start"),
                segment_duration_seconds=item.get("segment_duration"),
            )
        except ValueError as exc:
            malformed = NodePermanentError(f"live-source-timeline's output is malformed: {exc}")
            if not item.get("recovered"):
                raise malformed from None
            outcomes.append(_unwritten(ctx, metrics, item, malformed))
            continue
        if is_due:
            due.append(item)
        else:
            outcomes.append({"asset_id": item["asset_id"], "skipped": SKIPPED_BATCHING})
    metrics.appends_skipped(sum(1 for o in outcomes if o.get("skipped") == SKIPPED_BATCHING))

    if due:
        # Live items first: a recovered back-fill never delays this run's live appends.
        due.sort(key=lambda i: bool(i.get("recovered")))
        try:
            store, dctx, origin = _prepare(
                ctx,
                connector_id=connector_id,
                source_ref=source_ref,
                source_asset_id=source_asset_id,
                external_id=external_id,
                metrics=metrics,
            )
        except (NodeTransientError, NodePermanentError) as exc:
            if not due[0].get("recovered"):
                raise  # a live append is due and needs this; it fails the run as before
            outcomes.extend(_unwritten(ctx, metrics, item, exc) for item in due)
        else:
            for item in due:
                try:
                    outcome = _write_one(
                        ctx,
                        store.client,
                        item,
                        origin=origin,
                        dctx=dctx,
                        source_ref=source_ref,
                        source_asset_id=source_asset_id,
                        host=store.host,
                        metrics=metrics,
                    )
                except (NodeTransientError, NodePermanentError) as exc:
                    if not item.get("recovered"):
                        raise
                    outcome = _unwritten(ctx, metrics, item, exc)
                outcomes.append(outcome)

    ctx.logger.info(
        "derived-source-write: done",
        extra={
            "connector_id": connector_id,
            "written": sum(1 for o in outcomes if o.get("outcome") == "written"),
            "deferred": sum(1 for o in outcomes if o.get("outcome") == OUTCOME_DEFERRED),
            "failed": sum(1 for o in outcomes if o.get("outcome") == OUTCOME_FAILED),
            "skipped_batching": sum(1 for o in outcomes if o.get("skipped") == SKIPPED_BATCHING),
            "append_batch_segments": every,
        },
    )
    return NodeOutput(
        data={
            "connector_id": connector_id,
            "source_ref": source_ref,
            "source_asset_id": source_asset_id,
            "origin_external_id": external_id or None,
            "append_batch_segments": every,
            "assets": outcomes,
            "segments": sum(int(o.get("segments") or 0) for o in outcomes),
            "any_covered": any(o.get("covered") for o in outcomes),
        }
    )


__all__ = ["handler"]
