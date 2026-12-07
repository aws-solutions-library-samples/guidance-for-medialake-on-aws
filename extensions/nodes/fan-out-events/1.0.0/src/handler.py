"""fan-out-events (1.2.0) — announce each item of a collection as its own event.

One EventBridge event per item on ``media-lake.fanout`` / ``FanOutItem``
(``shared_utilities.fan_out_events``). A pipeline that should process the items
subscribes with a Service Event Trigger on that source, narrowed to this node's
``topic`` by its detail filter, and runs once per item with the item as
``{{nodes.<trigger>.output.params.item.*}}``.

**This node does not wait.** It announces and returns; nothing here knows whether the
item pipelines ran or how they ended. Every child run is linked to this one (the
event names this execution as its cause), so ``GET /pipelines/executions?
causeExecutionId=<this execution>`` lists them, failed ones included.

Every item must name a subject — an asset or an entity — because a pipeline run is
always about one (the trigger worker refuses a subjectless event). ``subjectId`` is a
template, ``{{item.asset_id}}`` by default.

All items are rendered and checked before anything is published, so a bad item fails
the step with nothing sent. Publishing is batched (10 per ``PutEvents``) and retries
failed entries; if some still fail, the step fails with the counts. A step retry
publishes the same items again under the same item ids, and the trigger worker names
each child run from (pipeline, item id), so an item already started is not started
twice.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from typing import Any

from medialake_node_core.node_variable_resolver import resolve_reference_path
from shared_utilities.fan_out_events import (
    FANOUT_DETAIL_TYPE,
    FANOUT_SOURCE,
    RESERVED_DETAIL_KEYS,
)

try:
    from node_middleware import (
        NodeContext,
        NodeInput,
        NodeOutput,
        NodePermanentError,
        NodeTransientError,
        node_handler,
    )
except ImportError:  # pragma: no cover - only outside Lambda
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

DEFAULT_MAX_ITEMS = 100
#: Largest document read from ``itemsUri``.
MAX_ITEMS_URI_BYTES = 16 * 1024 * 1024
HARD_MAX_ITEMS = 1000
#: EventBridge caps an entry at 256 KB; an item's detail stays well under it.
MAX_DETAIL_BYTES = 64 * 1024
BATCH = 10
PUBLISH_ATTEMPTS = 3
SUBJECT_KINDS = ("asset", "entity")
_TOPIC = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}$")
_ITEM_REF = re.compile(r"\{\{\s*item((?:\.[A-Za-z0-9_]+|\[-?[0-9]+\])*)\s*\}\}")
_MISSING = object()

#: Indirection so tests do not wait.
_sleep = time.sleep


def fan_out_group_id(ctx: Any) -> str:
    """Stable per (execution, node, map item, redrive): the same on every step retry."""
    basis = ":".join(
        str(getattr(ctx, name, "") or "")
        for name in ("execution_id", "instance_id", "chunk_index", "redrive_epoch")
    )
    return "fo_" + hashlib.sha256(basis.encode("utf-8")).hexdigest()[:32]


def read_items(data: Any, path: str) -> list[Any]:
    """The collection at ``path`` in the upstream data (the data itself when empty)."""
    value = data if not path else resolve_reference_path(data, path)
    if value is None:
        raise NodePermanentError(
            f"fan-out-events: no collection at '{path}' in the upstream data; nothing was published"
        )
    if not isinstance(value, list):
        raise NodePermanentError(
            f"fan-out-events: '{path or '(upstream data)'}' is a {type(value).__name__}, not a list"
        )
    return value


def _lookup(item: Any, path: str) -> Any:
    path = path.lstrip(".")
    if not path:
        return item
    value = resolve_reference_path(item, path)
    return _MISSING if value is None else value


def render(template: Any, item: Any) -> Any:
    """``template`` with ``{{item.*}}`` filled from ``item``.

    A string that is one reference keeps the value's type; an embedded reference is
    text. A reference that resolves to nothing raises ``KeyError`` naming it.
    """
    if isinstance(template, dict):
        return {k: render(v, item) for k, v in template.items()}
    if isinstance(template, list):
        return [render(v, item) for v in template]
    if not isinstance(template, str):
        return template
    whole = _ITEM_REF.fullmatch(template.strip())
    if whole:
        value = _lookup(item, whole.group(1))
        if value is _MISSING:
            raise KeyError(template.strip())
        return value

    def embed(match: re.Match[str]) -> str:
        value = _lookup(item, match.group(1))
        if value is _MISSING:
            raise KeyError(match.group(0))
        return value if isinstance(value, str) else json.dumps(value, default=str)

    return _ITEM_REF.sub(embed, template)


def build_details(ctx: Any, config: dict[str, Any], items: list[Any]) -> list[dict[str, Any]]:
    """One detail per item, every one checked, before anything is sent."""
    topic = str(config.get("topic") or "").strip()
    if not _TOPIC.fullmatch(topic):
        raise NodePermanentError(
            "fan-out-events: topic must be 1–64 lower-case letters, digits, '.', '_' or '-'"
        )
    kind = str(config.get("subjectKind") or "asset")
    if kind not in SUBJECT_KINDS:
        raise NodePermanentError("fan-out-events: subjectKind must be asset or entity")
    subject_template = config.get("subjectId") or "{{item.asset_id}}"
    template = config.get("detailTemplate")
    template = template if template not in (None, "", {}) else "{{item}}"

    group = fan_out_group_id(ctx)
    total = len(items)
    details: list[dict[str, Any]] = []
    for index, item in enumerate(items):
        try:
            subject = render(subject_template, item)
            body = render(template, item)
        except KeyError as exc:
            raise NodePermanentError(
                f"fan-out-events: item {index} has no value for {exc.args[0]}; nothing was published"
            ) from None
        if not isinstance(subject, str) or not subject.strip():
            raise NodePermanentError(
                f"fan-out-events: item {index} names no {kind}; every item must name one, "
                "because each child run is about one. Nothing was published."
            )
        if not isinstance(body, dict):
            body = {"value": body}
        detail = {
            # Author data first, under its own key: no template can set anything below.
            "item": {k: v for k, v in body.items() if k not in RESERVED_DETAIL_KEYS},
            "tenant_id": ctx.tenant_id,
            f"{kind}_id": subject.strip(),
            "topic": topic,
            "fan_out_group_id": group,
            "fan_out_item_id": f"{group}:{index}",
            "fan_out_index": index,
            "fan_out_total": total,
            # The cause the trigger worker records: links each child run to this
            # execution and counts it against the trigger hop limit.
            "execution_id": ctx.execution_id,
            "created_by_run_id": getattr(ctx, "node_run_id", "") or "",
            "pipeline_id": ctx.pipeline_id,
            "event_id": f"{group}:{index}",
            "correlation_id": getattr(ctx, "correlation_id", "") or "",
        }
        size = len(json.dumps(detail, default=str).encode("utf-8"))
        if size > MAX_DETAIL_BYTES:
            raise NodePermanentError(
                f"fan-out-events: item {index}'s event is {size} bytes, over {MAX_DETAIL_BYTES}; "
                "send references (ids, S3 URIs), not content. Nothing was published."
            )
        details.append(detail)
    return details


def publish(client: Any, bus: str, details: list[dict[str, Any]]) -> tuple[int, list[int]]:
    """Publish in batches, retrying failed entries. Returns (emitted, failed indexes)."""
    pending = list(range(len(details)))
    for attempt in range(PUBLISH_ATTEMPTS):
        still: list[int] = []
        for start in range(0, len(pending), BATCH):
            chunk = pending[start : start + BATCH]
            entries = [
                {
                    "Source": FANOUT_SOURCE,
                    "DetailType": FANOUT_DETAIL_TYPE,
                    "Detail": json.dumps(details[i], default=str),
                    "EventBusName": bus,
                }
                for i in chunk
            ]
            try:
                response = client.put_events(Entries=entries)
            except Exception:  # noqa: BLE001 — the whole batch is retried below
                still.extend(chunk)
                continue
            for i, result in zip(chunk, response.get("Entries") or [], strict=False):
                if result.get("ErrorCode"):
                    still.append(i)
            # A short Entries list is a failure for the missing tail.
            still.extend(chunk[len(response.get("Entries") or []) :])
        pending = still
        if not pending:
            break
        if attempt + 1 < PUBLISH_ATTEMPTS:
            _sleep(0.5 * (2**attempt))
    return len(details) - len(pending), pending


def _events_client() -> Any:
    import boto3

    return boto3.client("events")


#: EventsV2 accepts up to 100 entries per PutEvents call.
V2_BATCH = 100


def _v2_metadata(detail: dict[str, Any]) -> dict[str, str]:
    """``EventGroupId`` / ``DeduplicationId`` for one item, as the shared publisher does.

    Grouped per fan-out (one group per announcing step), deduplicated on the item id,
    so a retried step's republish of the same items is suppressed by the bus.
    """
    tenant = str(detail.get("tenant_id") or "_")
    group = f"{tenant}:fan_out_group:{detail.get('fan_out_group_id', '')}"
    if len(group) > 128:
        digest = hashlib.sha256(group.encode()).hexdigest()[:40]
        group = f"{tenant[:64]}:fan_out_group:h:{digest}"[:128]
    unit = f"{FANOUT_SOURCE}|{FANOUT_DETAIL_TYPE}|{detail.get('fan_out_item_id', '')}"
    return {"EventGroupId": group, "DeduplicationId": hashlib.sha256(unit.encode()).hexdigest()}


def publish_v2(client: Any, bus_arn: str, details: list[dict[str, Any]]) -> tuple[int, list[int]]:
    """:func:`publish` on EventsV2. ``DEDUPLICATED`` is a success, not a failure."""
    pending = list(range(len(details)))
    for attempt in range(PUBLISH_ATTEMPTS):
        still: list[int] = []
        for start in range(0, len(pending), V2_BATCH):
            chunk = pending[start : start + V2_BATCH]
            entries = [
                {
                    "Source": FANOUT_SOURCE,
                    "DetailType": FANOUT_DETAIL_TYPE,
                    "Detail": json.dumps(details[i], default=str),
                    "SystemMetadata": _v2_metadata(details[i]),
                }
                for i in chunk
            ]
            try:
                response = client.put_events(EventBusArn=bus_arn, Entries=entries)
            except Exception:  # noqa: BLE001 — the whole batch is retried below
                still.extend(chunk)
                continue
            results = response.get("Entries") or []
            for i, result in zip(chunk, results, strict=False):
                if result.get("ErrorCode") and result.get("ErrorCode") != "DEDUPLICATED":
                    still.append(i)
            still.extend(chunk[len(results) :])
        pending = still
        if not pending:
            break
        if attempt + 1 < PUBLISH_ATTEMPTS:
            _sleep(0.5 * (2**attempt))
    return len(details) - len(pending), pending


def _events_v2_client() -> Any:
    import boto3

    return boto3.client("eventbridgev2")


def _v2_bus_arn() -> str:
    """The EventsV2 bus from ``EVENT_BUS_ARN``, or ``""`` (classic)."""
    arn = os.environ.get("EVENT_BUS_ARN", "")
    return arn if ":event-busv2/" in arn else ""


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    config = dict(ctx.config)
    try:
        max_items = int(config.get("maxItems") or DEFAULT_MAX_ITEMS)
    except (TypeError, ValueError) as exc:
        raise NodePermanentError("fan-out-events: maxItems must be a whole number") from exc
    if not 1 <= max_items <= HARD_MAX_ITEMS:
        raise NodePermanentError(f"fan-out-events: maxItems must be 1–{HARD_MAX_ITEMS}")

    uri = str(config.get("itemsUri") or "").strip()
    if uri:
        # A list another step wrote to S3 (HTTP Request / List Operations items_uri).
        # get_run_json refuses any object outside this execution.
        if not uri.startswith("s3://"):
            raise NodePermanentError(
                f"fan-out-events: itemsUri did not resolve to an s3:// URI (got {uri[:80]!r})"
            )
        try:
            document = ctx.s3.get_run_json(uri, max_bytes=MAX_ITEMS_URI_BYTES)
        except ValueError as exc:
            raise NodePermanentError(f"fan-out-events: {exc}") from exc
        items = read_items(document.get("items") if isinstance(document, dict) else document, "")
    else:
        path = str(config.get("itemsSourcePath") or "").strip()
        items = read_items(inputs.data, path)
    if len(items) > max_items:
        raise NodePermanentError(
            f"fan-out-events: {len(items)} items is more than maxItems ({max_items}); "
            "nothing was published. Raise maxItems or narrow the collection."
        )
    details = build_details(ctx, config, items)
    group = fan_out_group_id(ctx)
    topic = details[0]["topic"] if details else str(config.get("topic") or "")

    if details:
        bus_arn = _v2_bus_arn()
        bus = os.environ.get("EVENT_BUS_NAME", "")
        if bus_arn:
            emitted, failed = publish_v2(_events_v2_client(), bus_arn, details)
        else:
            if not bus:
                raise NodePermanentError("fan-out-events: EVENT_BUS_NAME is not set for this node")
            emitted, failed = publish(_events_client(), bus, details)
        if failed:
            raise NodeTransientError(
                f"fan-out-events: published {emitted} of {len(details)} items; "
                f"{len(failed)} failed (indexes {failed[:20]}). A retry publishes them again "
                "and does not start an item twice."
            )
    else:
        emitted = 0
    ctx.logger.info(
        "fan-out-events: announced",
        extra={"topic": topic, "fan_out_group_id": group, "emitted": emitted},
    )
    return NodeOutput(
        data={
            "fan_out_group_id": group,
            "topic": topic,
            "source": FANOUT_SOURCE,
            "detail_type": FANOUT_DETAIL_TYPE,
            "items_total": len(details),
            "emitted": emitted,
            "failed": 0,
            # The Executions Hub filtered to this group (?fanOutGroupId=): the runs
            # this step started, across its retries. A path, because nodes are not
            # told the console's origin.
            "executions_path": f"/workflows/executions?fanOutGroupId={group}",
        }
    )
