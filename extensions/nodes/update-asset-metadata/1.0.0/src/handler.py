"""Main handler for the update-asset-metadata pipeline node (3.2.0).

3.2.0 (feature): ``passThroughInput``. With it on, the step's output is its input
data with the write result laid over it, so a step placed after a routing step can
hand that step's data on to the steps after it. A live hour fans its lanes out from
the interview lane write, and the story lane and voice store read the decision's
data; without this they read only the lane's write result. Off by default, so every
existing pipeline's output is unchanged.

3.1.0 (feature): SLICE writes for the segments grain. ``timeOffsetSeconds`` moves
items a producer timed against a clip onto the asset's timeline, and
``sliceStartSeconds``/``sliceEndSeconds`` clip them to one slice and ask the Asset
Service to publish the lane's other items plus these (``replaceRange``), conditioned
on production not moving — so a live producer publishes window by window without
each window replacing the ones before it, and still never reads before it writes.

2.1.1 (fix, carries 2.0.1 onto the 2.1 line): the segments grain — single call, every assembly chunk and the
commit — now records the same prompt/model attribution
(``producedBy.generatedBy``) the asset grain always did.

One of exactly TWO nodes allowed to perform scope-owner metadata writes
(with ``update-entity-metadata``; enforced by the packaging lint).

2.0.0 exposes the timeline metadata model as CHOICES (spec R9): a ``grain``
selector decides what the step writes, and the namespace is picked from the
Schema Service's live registry filtered to that grain — no hand-typed JSON
blobs, no guessing key names.

* **asset** — the versioned, gated write into an asset-whole namespace
  via :meth:`MetadataWriteClient.write_asset_metadata` (``PATCH
  /v1/assets/{id}/metadata``), carrying ``createdByRunId = ctx.node_run_id``
   and the optional per-node ``writeModeOverride``.

* **segments** — a whole timeline lane, from EITHER an inline list
  (``itemsSourcePath``) or a run artifact reference (``itemsSourceUri``),
  exactly one of the two. The list becomes a new VERSION of the segment-grain
  namespace, validated strictly against its bound schema (any invalid item
  rejects that batch with EVERY failure named — nothing half-publishes) and
  made visible by a single alias flip. A single segment is a batch of one on
  the same route. This replaces the deleted ``SegmentBatchExtracted`` event
  path — a rejection now reaches this step's output instead of a DLQ.

* **representation** — updates a representation's technical metadata
  (targeting by literal ``representationId`` or by resolving a ``purpose``),
  optionally also persisting the payload as an embedded standards block
  (``EmbeddedMetadataExtracted`` → the Embedded tab).

**What 2.0.0 breaks, and why.** The segments grain gains ``itemsSourceUri``
beside ``itemsSourcePath``, and the two are mutually exclusive — configuring
both is an error rather than a precedence rule, because a silent winner
between two wired sources is how a lane gets written from the stale one. An
inline list is the right shape for a transcript's few hundred cues; it is not
the right shape for 7,327 face detections, which cannot cross a Step Functions
task payload at all (256 KiB, ``States.DataLimitExceeded``). So bulk producers
hand over a **reference** to an immutable, checksummed run artifact
 and this node streams it.

**Bounded assembly.** ``POST /assets/{id}/segments`` caps one call at 1,000
items / 5 MiB. An artifact holding more is written as a multi-call assembly:
the first call omits ``version`` and stages with ``commit=False``, which
allocates the version; every later chunk echoes that version; one
``POST /segments/commit`` publishes the lot with a single alias flip. Rows
tagged for an uncommitted version are invisible to readers, so this is
all-or-nothing from any reader's perspective — and that is what makes a
mid-stream artifact integrity failure safe: the assembly is simply never
committed, the prior lane version stays live, and the step fails loudly. An
artifact small enough for one chunk degenerates to the single ``commit=True``
call 1.1.0 made, because ``commit=True`` with no ``version`` *is* that call.

``fail_on_invalid`` (default ``True``) controls whether a governed-write VALUE-validation
422 fails the step or is recorded in the output and absorbed. A namespace refusal (no block
claims the namespace, or the block has no usable major) always fails the step, and a 503 from
an unavailable schema service is retried by the node middleware.

Output keys ``asset_updated`` / ``segments_written`` /
``representation_updated`` are ALWAYS present (null when not the chosen
grain) — an absent key is substituted into a downstream template as literal
``{{...}}`` text.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from collections.abc import Iterable, Iterator
from typing import Any

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402
from node_middleware.artifact_io import (  # noqa: E402
    ArtifactIntegrityError,
    ArtifactReference,
    read_artifact,
)
from node_middleware.metadata_write import (  # noqa: E402
    MetadataWriteClient,
    MetadataWriteRejected,
)
from node_middleware.provenance import resolve_contributions  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

# Journal event names
JOURNAL_ASSET_METADATA_UPDATED = "UPDATE_ASSET_METADATA_ASSET_UPDATED"
JOURNAL_SEGMENTS_WRITTEN = "UPDATE_ASSET_METADATA_SEGMENTS_WRITTEN"
JOURNAL_REPRESENTATION_TECHNICAL_UPDATED = "UPDATE_ASSET_METADATA_REPRESENTATION_UPDATED"

VALID_GRAINS = ("asset", "segments", "representation")

#: Per-call chunk bounds for the segments route. The route enforces
#: ``MAX_ITEMS = 1000`` and ``MAX_BODY_BYTES = 5 * 1024 * 1024`` and answers a
#: breach with a 400 naming the assembly as the remedy — so these are the
#: remedy, applied pre-emptively.
#:
#: The byte budget sits a megabyte under the route's cap rather than at it. The
#: gap covers what this side cannot measure exactly: the request envelope
#: (namespace, version, producedBy) and the difference between the compact
#: serialisation used to size an item here and the client's own ``json=``
#: encoding. Chunking to the exact cap would turn every rounding difference
#: into a 400 on a batch that is, by our own count, legal.
SEGMENT_CHUNK_MAX_ITEMS = 1000
SEGMENT_CHUNK_MAX_BYTES = 4 * 1024 * 1024


def _seconds_param(config: dict[str, Any], name: str) -> float | None:
    """A seconds value from config: a number, a numeric string, or unset.

    Text-typed in the manifest so a template can wire it (``{{nodes.x.output.y}}``
    keeps a number's type on a full-string match, but a text field is what accepts
    the reference at save time). Anything else is a named error, never a silent 0.
    """
    raw = config.get(name)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise ValueError(f"'{name}' must be a number of seconds, not a boolean")
    try:
        value = float(raw)
    except (TypeError, ValueError):
        raise ValueError(f"'{name}' must be a number of seconds; got {raw!r}") from None
    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError(f"'{name}' must be a finite number of seconds; got {raw!r}")
    return value


def _slice_config(config: dict[str, Any]) -> tuple[float, tuple[float, float] | None]:
    """``(offset_seconds, (slice_start, slice_end) | None)`` for a segments write."""
    offset = _seconds_param(config, "timeOffsetSeconds") or 0.0
    start = _seconds_param(config, "sliceStartSeconds")
    end = _seconds_param(config, "sliceEndSeconds")
    if (start is None) != (end is None):
        raise ValueError("'sliceStartSeconds' and 'sliceEndSeconds' are set together or not at all")
    if start is None or end is None:
        return offset, None
    if start < 0 or end <= start:
        raise ValueError(
            f"the slice must be [start, end) with 0 <= start < end; got [{start}, {end})"
        )
    return offset, (start, end)


def _place_item(
    item: dict[str, Any], offset: float, span: tuple[float, float] | None
) -> dict[str, Any] | None:
    """Move one item onto the asset timeline and clip it to the slice.

    ``None`` when nothing of the item lies inside the slice (a transcript cue in the
    padding a window was staged with belongs to the neighbouring window). Each rational
    keeps its own rate, so a frame-rate producer stays frame-timed.
    """
    time_range = item["timeRange"]
    start_key = "startTime" if "startTime" in time_range else "start_time"
    start_rt = time_range.get(start_key)
    duration_rt = time_range.get("duration")
    if not isinstance(start_rt, dict) or not isinstance(duration_rt, dict):
        raise ValueError("a segment timeRange needs start_time and duration rationals")
    start_rate = float(start_rt.get("rate") or 1.0)
    duration_rate = float(duration_rt.get("rate") or 1.0)
    start = float(start_rt["value"]) / start_rate + offset
    end = start + float(duration_rt["value"]) / duration_rate
    low, high = span if span is not None else (0.0, float("inf"))
    start, end = max(start, low), min(end, high)
    if end <= start:
        return None
    placed = dict(item)
    placed["timeRange"] = {
        start_key: {"value": round(start * start_rate, 6), "rate": start_rate},
        "duration": {"value": round((end - start) * duration_rate, 6), "rate": duration_rate},
    }
    return placed


def _extract(data: dict[str, Any], source_path: str | None) -> Any:
    """Dot-path walk into ``data``, returning the dict or LIST at the path.

    a configured path that resolves to anything else — missing, scalar,
    None — raises a NAMED error instead of returning ``{}``. The silent-empty
    behaviour was a data-loss bug: the caller saw success and no data. For the
    segments grain the list IS the payload, so this is load-bearing.

    ``source_path is None`` (not configured) still returns ``{}`` — absence of
    config is not an error.
    """
    if not source_path:
        return {}
    node: Any = data
    for part in source_path.split("."):
        if not isinstance(node, dict):
            raise ValueError(
                f"sourcePath '{source_path}' does not resolve: '{part}' reached a "
                f"non-object value ({type(node).__name__})"
            )
        node = node.get(part)
    if isinstance(node, (dict, list)):
        return node
    raise ValueError(
        f"sourcePath '{source_path}' resolved to {type(node).__name__}, expected an "
        "object or a list — an upstream step may not have produced its output"
    )


def _normalize_segment_item(entry: Any, *, origin: str, index: int) -> dict[str, Any]:
    """Coerce one upstream row into the route's item shape.

    Accepts the route's own shape ``{timeRange, payload, id?}`` or the flatter
    producer shape ``{timeRange|time_range, ...payload fields}`` where
    everything except the range and id IS the payload.

    ``origin`` names where the row came from (a dot-path or an artifact URI) so
    a malformed row in part 3 of a 7,000-row artifact is locatable.
    """
    if not isinstance(entry, dict):
        raise ValueError(f"{origin}[{index}] is not an object")
    time_range = entry.get("timeRange") or entry.get("time_range")
    if time_range is None:
        raise ValueError(f"{origin}[{index}] carries no timeRange")
    if "payload" in entry and isinstance(entry.get("payload"), dict):
        payload = dict(entry["payload"])
    else:
        payload = {k: v for k, v in entry.items() if k not in ("timeRange", "time_range", "id")}
    item: dict[str, Any] = {"timeRange": time_range, "payload": payload}
    if entry.get("id"):
        item["id"] = entry["id"]
    return item


def _normalize_segment_items(raw: Any, source_path: str) -> list[dict[str, Any]]:
    """Coerce an inline upstream list into the route's item shape."""
    if not isinstance(raw, list):
        raise ValueError(
            f"itemsSourcePath '{source_path}' must resolve to a LIST of segments; "
            f"got {type(raw).__name__}"
        )
    origin = f"itemsSourcePath '{source_path}'"
    return [
        _normalize_segment_item(entry, origin=origin, index=index)
        for index, entry in enumerate(raw)
    ]


def _resolve_artifact_reference(value: Any) -> ArtifactReference:
    """Build an :class:`ArtifactReference` from the configured value.

    Two shapes are accepted because both are legitimate outputs of the config
    template resolver: a bare manifest URI string (``{{nodes.face-name.output.
    artifact.uri}}``) and the whole artifact block (``{{nodes.face-name.output.
    artifact}}``). The block carries ``sha256``, so wiring it gets the manifest
    itself checksum-verified rather than only the parts — strictly better, but
    a plain URI must keep working since that is the obvious thing to wire.
    """
    if isinstance(value, ArtifactReference):
        return value
    if isinstance(value, dict):
        return ArtifactReference.from_payload(value)
    if isinstance(value, str) and value.strip():
        return ArtifactReference(uri=value.strip())
    raise ValueError(
        "itemsSourceUri must be an artifact manifest s3:// URI (or the artifact "
        f"reference block itself); got {type(value).__name__}"
    )


def _chunk_segment_items(
    items: Iterable[dict[str, Any]],
    *,
    max_items: int = SEGMENT_CHUNK_MAX_ITEMS,
    max_bytes: int = SEGMENT_CHUNK_MAX_BYTES,
) -> Iterator[list[dict[str, Any]]]:
    """Group a stream of items into route-legal chunks.

    Lazy on purpose: the input may be a 7,000-row artifact stream, and
    materialising it to slice it would put the whole item set back in memory —
    the exact ceiling the artifact contract exists to avoid.

    A single item that alone exceeds ``max_bytes`` is still emitted as a
    one-item chunk. No chunking can help there, and the route's 400 naming the
    actual size is a better answer than a chunker that loops or silently drops
    the row.
    """
    chunk: list[dict[str, Any]] = []
    chunk_bytes = 0
    for item in items:
        size = len(json.dumps(item, separators=(",", ":")).encode("utf-8"))
        if chunk and (len(chunk) >= max_items or chunk_bytes + size > max_bytes):
            yield chunk
            chunk = []
            chunk_bytes = 0
        chunk.append(item)
        chunk_bytes += size
    if chunk:
        yield chunk


def _iter_chunks(
    first: list[dict[str, Any]],
    second: list[dict[str, Any]],
    rest: Iterator[list[dict[str, Any]]],
) -> Iterator[list[dict[str, Any]]]:
    """Re-join the two peeked chunks with the still-lazy remainder.

    The peek is what distinguishes a single-chunk write from an assembly, and
    it has to happen before the first call is made. This puts the peeked
    chunks back at the front without materialising ``rest``.
    """
    yield first
    yield second
    yield from rest


def _reject_unresolved(value: Any, where: str) -> Any:
    """Refuse a value that is still an unsubstituted ``{{...}}`` template.

    The middleware's ``{{nodes.*}}`` resolver logs a warning and returns the
    reference UNCHANGED when it cannot resolve it, so a handler that trusts its
    config sends the literal text onward. For an asset id that means a request to
    ``/v1/assets/{{nodes.x.output.asset_id}}/...``, which the Asset Service
    answers 403 — a permissions error for what is really an authoring error.

    The commonest cause by far: the reference names a TRIGGER node. A trigger runs
    no Lambda and writes no ``output.json``, so nothing downstream can read its
    output, and the reference can never resolve on any run.
    """
    if isinstance(value, str) and "{{" in value and "}}" in value:
        raise ValueError(
            f"{where} is still an unresolved template reference: {value!r}. Nothing "
            "substituted it, so it cannot be used as an asset id. If the reference "
            "names a trigger node, note that a trigger writes no output for a "
            "downstream node to read — omit 'assetId' entirely and this node will "
            "use the run's subject asset."
        )
    return value


def _contributions(
    data: dict[str, Any],
    inputs: NodeInput | None = None,
    ctx: NodeContext | None = None,
) -> list[dict[str, Any]]:
    """Generation contributions for the value this node writes, at EVERY grain.

    Delegates to the middleware's shared resolver
    (``node_middleware.provenance.resolve_contributions``): every model call whose
    output reached this write — carried on the envelopes along the path the data
    took, plus this node's own calls — as the provenance contract's list. A value
    merged from two prompts records both; nothing is invented, and when the chain
    was broken upstream the list is empty and the owner stamps the run alone.
    """
    contributions, truncated = resolve_contributions(data, inputs=inputs, ctx=ctx)
    if truncated:
        logging.getLogger(__name__).warning(
            "generation contributions truncated; the recorded list is incomplete",
            extra={"recorded": len(contributions)},
        )
    return contributions


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Write governed metadata; with ``passThroughInput``, hand the input data on too.

    The write result's keys win over the input's: they are this step's documented
    output, and a downstream reference to ``segments_written`` must read this write.
    """
    result = _write(ctx, inputs)
    if not _flag(ctx.config.get("passThroughInput")):
        return result
    data_in = inputs.data if isinstance(inputs.data, dict) else {}
    result.data = {**data_in, **(result.data or {})}
    return result


def _flag(value: Any) -> bool:
    """A boolean parameter that may arrive as text from a template variable."""
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


def _write(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Write governed metadata at the configured grain.

    Flow:
        1. Resolve ``asset_id`` (config → ``inputs.data.detail.asset_id``
           → ``inputs.data.asset_id`` → the run's subject asset). An
           unresolved ``{{...}}`` reference is rejected, not used.
        2. Dispatch on ``grain`` (asset | segments | representation).
        3. Honour ``fail_on_invalid`` for governed-write rejections.

    Returns:
        NodeOutput whose ``data`` dict always carries ``asset_id``,
        ``asset_updated``, ``segments_written`` and ``representation_updated``
        (null for grains not chosen).

    Raises:
        ValueError: Missing/invalid configuration (unresolvable asset id,
            unknown grain, missing namespace/items, bad source paths).
        MetadataWriteRejected: A governed write was rejected 422 and
            ``fail_on_invalid`` is ``True`` (the default).
    """
    log = ctx.logger if ctx.logger else logger
    config = ctx.config

    # --- Resolve asset_id -------------------------------------------------
    # An UNRESOLVED "{{...}}" is rejected rather than used. It used to travel
    # straight into the request path — POST /v1/assets/{{nodes.x.output.asset_id}}
    # /segments/... — and the Asset Service answered 403 Access denied, which sent
    # a reader looking for a permissions problem that did not exist. The middleware
    # only WARNS on an unresolvable {{nodes.*}} reference and hands the literal
    # string on, so the guard has to be here.
    asset_id: str | None = _reject_unresolved(config.get("assetId"), "config 'assetId'")
    if not asset_id:
        data = inputs.data or {}
        detail = data.get("detail") or {}
        asset_id = detail.get("asset_id") or data.get("asset_id")
    if not asset_id:
        # The run's SUBJECT — what the pipeline is running on. Stable for the whole
        # execution, independent of what any upstream node emitted, and populated
        # whether or not this node declares `consumes` (it is identity, not bytes,
        # which is the documented use for these ids). This is what makes a
        # trigger-started run work: the trigger envelope names the asset and no
        # upstream node has to re-emit it.
        subject_ids = getattr(ctx, "subject_asset_ids", None) or []
        if len(subject_ids) == 1:
            asset_id = str(subject_ids[0])
            log.info(
                "asset_id taken from the run's subject",
                extra={"asset_id": asset_id},
            )
        elif len(subject_ids) > 1:
            # Refused rather than taking [0]: writing one asset's metadata and
            # reporting success is how the others silently go unwritten.
            raise ValueError(
                "This execution carries several subject assets "
                f"({', '.join(str(s) for s in subject_ids)}) and no explicit "
                "'assetId', so which one to write is ambiguous. Set 'assetId', or "
                "start one execution per asset (a run group does this)."
            )
    if not asset_id:
        raise ValueError(
            "Missing asset_id: provide 'assetId' in config, or ensure "
            "inputs.data.detail.asset_id or inputs.data.asset_id is present, "
            "or start the run with a subject asset."
        )

    grain: str = config.get("grain") or "asset"
    if grain not in VALID_GRAINS:
        raise ValueError(f"Unknown grain '{grain}'. Must be one of: {', '.join(VALID_GRAINS)}.")

    fail_on_invalid: bool = config.get("fail_on_invalid", True)
    data_payload = inputs.data or {}

    asset_updated: dict[str, Any] | None = None
    segments_written: dict[str, Any] | None = None
    representation_updated: dict[str, Any] | None = None

    # The one sanctioned metadata-write client. createdByRunId /
    # producedBy.runId is stamped from ctx.node_run_id — the join
    # invariant; identity itself always derives from the authenticated
    # context server-side.
    client = MetadataWriteClient(
        http_client=ctx.http,
        node_run_id=getattr(ctx, "node_run_id", "") or "",
    )

    # --- Asset grain -------------------------------------------------------
    if grain == "asset":
        namespace: str | None = config.get("namespace")
        if not namespace:
            raise ValueError("grain=asset requires 'namespace' (pick one from the registry).")
        static_metadata: dict[str, Any] = config.get("metadata") or {}
        extracted = _extract(data_payload, config.get("sourcePath"))
        if not isinstance(extracted, dict):
            raise ValueError(
                "grain=asset sourcePath must resolve to an object (a namespace "
                "value is one dict) — got a list; use grain=segments for lists"
            )
        metadata_payload: dict[str, Any] = {**static_metadata, **extracted}

        log.info(
            "update-asset-metadata: versioned asset metadata write",
            extra={
                "asset_id": asset_id,
                "namespace": namespace,
                "node_run_id": getattr(ctx, "node_run_id", ""),
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        try:
            result = client.write_asset_metadata(
                asset_id,
                namespace=namespace,
                value=metadata_payload,
                confidence=config.get("confidence"),
                compliance_status=config.get("complianceStatus"),
                write_mode_override=config.get("writeModeOverride"),
                # Generation contributions of an AI-produced value (provenance).
                contributions=_contributions(data_payload, inputs, ctx),
            )
            log.info(
                JOURNAL_ASSET_METADATA_UPDATED,
                extra={
                    "journal_event": JOURNAL_ASSET_METADATA_UPDATED,
                    "asset_id": asset_id,
                    "namespace": namespace,
                    "meta_version": result.get("meta_version"),
                    "alias": result.get("alias"),
                    "gate_reason": result.get("gate_reason"),
                    "tenant_id": ctx.tenant_id,
                    "execution_id": ctx.execution_id,
                },
            )
            asset_updated = {
                "namespace": namespace,
                "meta_version": result.get("meta_version"),
                "alias": result.get("alias"),
                "held_candidate": result.get("alias") == "candidate",
                "effective_write_mode": result.get("effective_write_mode"),
                "gate_reason": result.get("gate_reason"),
                "compliance_status": result.get("compliance_status"),
                "validation_errors": result.get("validation_errors", []),
            }
        except MetadataWriteRejected as exc:
            if fail_on_invalid or exc.is_namespace_refusal:
                raise
            log.warning(
                "update-asset-metadata: metadata validation failed (fail_on_invalid=False)",
                extra={
                    "asset_id": asset_id,
                    "namespace": namespace,
                    "validation_errors": exc.validation_errors,
                    "tenant_id": ctx.tenant_id,
                },
            )
            asset_updated = {
                "namespace": namespace,
                "meta_version": None,
                "alias": None,
                "held_candidate": False,
                "compliance_status": "invalid",
                "validation_errors": exc.validation_errors,
            }

    # --- Segments grain (the timeline lane) --------------------------------
    elif grain == "segments":
        seg_namespace: str | None = config.get("segmentsNamespace")
        if not seg_namespace:
            raise ValueError(
                "grain=segments requires 'segmentsNamespace' (pick a timeline "
                "namespace from the registry)."
            )
        items_path: str | None = config.get("itemsSourcePath")
        items_uri: Any = config.get("itemsSourceUri")
        # Exactly-one-of, not a precedence rule. Two wired sources with a silent
        # winner is how a lane gets published from the stale one.
        if items_path and items_uri:
            raise ValueError(
                "grain=segments takes EITHER 'itemsSourcePath' (an inline list in "
                "inputs.data) OR 'itemsSourceUri' (a run artifact manifest "
                "reference) — both are configured, and picking one silently would "
                "let a lane be written from the wrong source."
            )
        if not items_path and not items_uri:
            raise ValueError(
                "grain=segments requires 'itemsSourcePath' (dot-path to an inline "
                "LIST of segments) or 'itemsSourceUri' (an artifact manifest "
                "reference for a bulk producer)."
            )

        commit: bool = config.get("commit", True)
        # A/B (several producers of one lane): "propose" holds the version for review
        # beside every other producer's proposal; "publish" (default) lets the lane's
        # write mode decide, as before.
        propose = str(config.get("publishMode") or "publish").strip().lower() == "propose"
        # The label is presentation only — never identity: the owner's provenance
        # stamp (verified writer run + contributions) is what tells producers apart.
        producer = {"label": str(config.get("producerLabel") or "").strip() or None}

        if items_uri:
            reference = _resolve_artifact_reference(items_uri)
            items_origin = f"itemsSourceUri '{reference.uri}'"
            if getattr(ctx, "s3", None) is None:
                raise ValueError(
                    "itemsSourceUri requires the S3 helper on the node context; "
                    "the artifact cannot be read without it."
                )
            item_stream: Iterator[dict[str, Any]] = (
                _normalize_segment_item(row, origin=items_origin, index=index)
                for index, row in enumerate(read_artifact(ctx.s3.client, reference))
            )
        else:
            items_origin = f"itemsSourcePath '{items_path}'"
            item_stream = iter(
                _normalize_segment_items(_extract(data_payload, items_path), items_path)
            )

        offset, span = _slice_config(config)
        if offset or span is not None:
            placed_stream = (_place_item(item, offset, span) for item in item_stream)
            item_stream = (item for item in placed_stream if item is not None)

        if span is not None:
            if propose or not commit:
                raise ValueError(
                    "a slice write publishes in one committed call — it cannot be "
                    "proposed (publishMode=propose) or left open (commit=false)"
                )
            slice_items = list(item_stream)
            if len(slice_items) > SEGMENT_CHUNK_MAX_ITEMS:
                raise ValueError(
                    f"a slice is one call of at most {SEGMENT_CHUNK_MAX_ITEMS} items; "
                    f"{items_origin} placed {len(slice_items)} inside "
                    f"[{span[0]}, {span[1]})"
                )
            try:
                seg_result = client.write_segments(
                    asset_id,
                    namespace=seg_namespace,
                    items=slice_items,
                    commit=True,
                    confidence=config.get("confidence"),
                    write_mode_override=config.get("writeModeOverride"),
                    producer=producer,
                    contributions=_contributions(data_payload, inputs, ctx),
                    replace_range=span,
                )
            except MetadataWriteRejected as exc:
                if fail_on_invalid or exc.is_namespace_refusal:
                    raise
                log.warning(
                    "update-asset-metadata: slice rejected (fail_on_invalid=False)",
                    extra={
                        "asset_id": asset_id,
                        "namespace": seg_namespace,
                        "validation_errors": exc.validation_errors,
                        "tenant_id": ctx.tenant_id,
                    },
                )
                seg_result = None
                rejected = exc.validation_errors
            else:
                rejected = []
            log.info(
                JOURNAL_SEGMENTS_WRITTEN,
                extra={
                    "journal_event": JOURNAL_SEGMENTS_WRITTEN,
                    "asset_id": asset_id,
                    "namespace": seg_namespace,
                    "slice_start": span[0],
                    "slice_end": span[1],
                    "items": len(slice_items),
                    "version": (seg_result or {}).get("version"),
                    "tenant_id": ctx.tenant_id,
                    "execution_id": ctx.execution_id,
                },
            )
            segments_written = {
                "namespace": seg_namespace,
                "version": (seg_result or {}).get("version"),
                "alias": (seg_result or {}).get("alias"),
                "segment_count": (seg_result or {}).get("segment_count") or 0,
                "segment_ids": list((seg_result or {}).get("segment_ids") or []),
                "chunk_count": 1 if seg_result else 0,
                "assembled": False,
                "committed": bool(seg_result),
                "held_candidate": False,
                "gate_reason": ((seg_result or {}).get("gate_reason") or "validation_rejected"),
                "compliance_status": ((seg_result or {}).get("compliance_status") or "invalid"),
                "validation_errors": rejected,
                "slice": {
                    "start_seconds": span[0],
                    "end_seconds": span[1],
                    "offset_seconds": offset,
                    "items_written": len(slice_items),
                },
            }
            return NodeOutput(
                data={
                    "asset_id": asset_id,
                    "grain": grain,
                    "asset_updated": asset_updated,
                    "segments_written": segments_written,
                    "representation_updated": representation_updated,
                }
            )

        chunks = _chunk_segment_items(item_stream)
        first_chunk = next(chunks, None)

        if first_chunk is None:
            # An empty item set is ambiguous: for a producer whose empty result
            # is legitimate (a transcribe step on a music bed emits zero cues and
            # SKIPS rather than fails), `skipIfEmpty` records the no-op honestly.
            # Without it, empty stays a named error — a version is a complete
            # lane, and publishing nothing would be a delete, which this node
            # does not do.
            if config.get("skipIfEmpty", False):
                log.info(
                    "update-asset-metadata: no segments to write (skipIfEmpty)",
                    extra={
                        "asset_id": asset_id,
                        "namespace": seg_namespace,
                        "items_source": items_origin,
                        "tenant_id": ctx.tenant_id,
                        "execution_id": ctx.execution_id,
                    },
                )
                segments_written = {
                    "namespace": seg_namespace,
                    "version": None,
                    "alias": None,
                    "segment_count": 0,
                    "segment_ids": [],
                    "chunk_count": 0,
                    "assembled": False,
                    "committed": False,
                    "held_candidate": False,
                    "gate_reason": "skipped_empty_items",
                    "compliance_status": "unvalidated",
                    "validation_errors": [],
                }
                return NodeOutput(
                    data={
                        "asset_id": asset_id,
                        "grain": grain,
                        "asset_updated": asset_updated,
                        "segments_written": segments_written,
                        "representation_updated": representation_updated,
                    }
                )
            raise ValueError(
                f"{items_origin} resolved to an empty item set — a version is a "
                "complete lane; publishing nothing is a delete, which this node "
                "does not do (set 'skipIfEmpty' to record an empty producer "
                "result as a no-op instead)"
            )

        # Pulling the second chunk decides the shape of the write. When there
        # is none, the whole item set is in hand — for an artifact that means
        # its stream ran to completion and every checksum verified — so this
        # degenerates to 1.1.0's single `commit=True` call with no version.
        second_chunk = next(chunks, None)
        assembled = second_chunk is not None

        log.info(
            "update-asset-metadata: segment lane write",
            extra={
                "asset_id": asset_id,
                "namespace": seg_namespace,
                "items_source": items_origin,
                "assembled": assembled,
                "commit": commit,
                "node_run_id": getattr(ctx, "node_run_id", ""),
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )
        # Resolved once for the lane: every chunk and the commit carry the same
        # block, so an assembly's version is attributed however it was staged.
        lane_contributions = _contributions(data_payload, inputs, ctx)
        try:
            if not assembled:
                seg_result = client.write_segments(
                    asset_id,
                    namespace=seg_namespace,
                    items=first_chunk,
                    commit=commit,
                    confidence=config.get("confidence"),
                    write_mode_override=config.get("writeModeOverride"),
                    producer=producer,
                    propose=propose,
                    contributions=lane_contributions,
                )
                segment_count = seg_result.get("segment_count") or len(first_chunk)
                segment_ids = list(seg_result.get("segment_ids", []))
                chunk_count = 1
                version = seg_result.get("version")
                alias = seg_result.get("alias")
                committed = seg_result.get("committed")
                gate_reason = seg_result.get("gate_reason")
                compliance_status = seg_result.get("compliance_status")
            else:
                version = None
                segment_count = 0
                segment_ids = []
                chunk_count = 0
                alias = None
                compliance_status = None
                # Every chunk stages with commit=False. An ArtifactIntegrityError
                # raised part-way through this loop propagates BEFORE the commit
                # below, so the assembly is never published: staged rows for an
                # uncommitted version are invisible to readers and the prior lane
                # version stays live. That is why streaming is safe here — the
                # atomicity comes from the alias flip, not from buffering.
                for chunk in _iter_chunks(first_chunk, second_chunk, chunks):
                    chunk_result = client.write_segments(
                        asset_id,
                        namespace=seg_namespace,
                        items=chunk,
                        version=version,
                        commit=False,
                        confidence=config.get("confidence"),
                        write_mode_override=config.get("writeModeOverride"),
                        contributions=lane_contributions,
                        # The version is allocated by the FIRST chunk, which is where
                        # its producer is recorded.
                        producer=producer if version is None else None,
                    )
                    chunk_count += 1
                    segment_count += len(chunk)
                    segment_ids.extend(chunk_result.get("segment_ids", []))
                    alias = chunk_result.get("alias")
                    compliance_status = chunk_result.get("compliance_status")
                    if version is None:
                        version = chunk_result.get("version")
                        if version is None:
                            raise RuntimeError(
                                "the segments route staged the first chunk without "
                                "returning a version; the remaining chunks cannot "
                                "be threaded onto the same assembly, so the lane "
                                "would be written in fragments"
                            )

                if commit:
                    commit_result = client.commit_segments(
                        asset_id,
                        namespace=seg_namespace,
                        version=int(version),
                        confidence=config.get("confidence"),
                        write_mode_override=config.get("writeModeOverride"),
                        propose=propose,
                        contributions=lane_contributions,
                        producer=producer,
                    )
                    alias = commit_result.get("alias")
                    gate_reason = commit_result.get("gate_reason")
                    committed = True
                    if commit_result.get("segment_count") is not None:
                        segment_count = commit_result["segment_count"]
                else:
                    # A deliberately open assembly: the caller commits it later
                    # (a further node, or a second pass over more artifacts).
                    gate_reason = "assembly_open"
                    committed = False

            log.info(
                JOURNAL_SEGMENTS_WRITTEN,
                extra={
                    "journal_event": JOURNAL_SEGMENTS_WRITTEN,
                    "asset_id": asset_id,
                    "namespace": seg_namespace,
                    "version": version,
                    "alias": alias,
                    "segment_count": segment_count,
                    "chunk_count": chunk_count,
                    "assembled": assembled,
                    "gate_reason": gate_reason,
                    "tenant_id": ctx.tenant_id,
                    "execution_id": ctx.execution_id,
                },
            )
            segments_written = {
                "namespace": seg_namespace,
                "version": version,
                "alias": alias,
                "segment_count": segment_count,
                "segment_ids": segment_ids,
                "chunk_count": chunk_count,
                "assembled": assembled,
                "committed": committed,
                "held_candidate": alias == "candidate",
                "gate_reason": gate_reason,
                "compliance_status": compliance_status,
                "validation_errors": [],
            }
        except MetadataWriteRejected as exc:
            if fail_on_invalid or exc.is_namespace_refusal:
                raise
            log.warning(
                "update-asset-metadata: segment batch rejected (fail_on_invalid=False)",
                extra={
                    "asset_id": asset_id,
                    "namespace": seg_namespace,
                    "items_source": items_origin,
                    "validation_errors": exc.validation_errors,
                    "tenant_id": ctx.tenant_id,
                },
            )
            # No commit is attempted on this path, so a rejection part-way
            # through an assembly leaves the prior lane version live.
            segments_written = {
                "namespace": seg_namespace,
                "version": None,
                "alias": None,
                "segment_count": 0,
                "segment_ids": [],
                "chunk_count": 0,
                "assembled": assembled,
                "committed": False,
                "held_candidate": False,
                "gate_reason": "validation_rejected",
                "compliance_status": "invalid",
                "validation_errors": exc.validation_errors,
            }
        except ArtifactIntegrityError as exc:
            # NEVER absorbed, whatever `fail_on_invalid` says. That flag governs
            # schema rejections — a producer emitting rows the namespace refuses.
            # This is different in kind: the artifact on S3 is not what the
            # producer wrote, so the item set is of unknown completeness, and
            # absorbing it would report a partial lane as a successful one.
            log.error(
                "update-asset-metadata: artifact integrity failure — assembly not committed",
                extra={
                    "asset_id": asset_id,
                    "namespace": seg_namespace,
                    "items_source": items_origin,
                    "error": str(exc),
                    "tenant_id": ctx.tenant_id,
                    "execution_id": ctx.execution_id,
                },
            )
            raise

    # --- Representation grain ---------------------------------------------
    elif grain == "representation":
        rep_id_literal: str | None = config.get("representationId")
        purpose: str | None = config.get("purpose")

        if rep_id_literal:
            rep_id = rep_id_literal
        elif purpose:
            log.info(
                "update-asset-metadata: finding representation by purpose",
                extra={
                    "asset_id": asset_id,
                    "purpose": purpose,
                    "tenant_id": ctx.tenant_id,
                },
            )
            rep_id = ctx.assets.find_representation(asset_id, purpose=purpose)
            if rep_id is None:
                raise ValueError(
                    f"No representation found for asset {asset_id!r} with "
                    f"purpose {purpose!r}. Cannot update representation technical metadata."
                )
        else:
            raise ValueError(
                "grain=representation requires either 'representationId' or "
                "'purpose' to identify the target representation."
            )

        static_technical: dict[str, Any] = config.get("technical") or {}
        extracted_technical = _extract(data_payload, config.get("technicalSourcePath"))
        if not isinstance(extracted_technical, dict):
            raise ValueError("grain=representation technicalSourcePath must resolve to an object")
        technical_payload: dict[str, Any] = {**static_technical, **extracted_technical}

        # `embedOnly`: the payload is raw tags for the embedded block (EXIF), not
        # measured facts, so it is kept out of the representation's `technical`.
        embed_only = bool(config.get("embedOnly"))
        if embed_only and not config.get("embedStandard"):
            raise ValueError("embedOnly requires embedStandard: there is nowhere else to put it.")

        log.info(
            "update-asset-metadata: updating representation technical",
            extra={
                "asset_id": asset_id,
                "representation_id": rep_id,
                "tenant_id": ctx.tenant_id,
                "pipeline_id": ctx.pipeline_id,
                "execution_id": ctx.execution_id,
                "correlation_id": ctx.correlation_id,
            },
        )

        if embed_only:
            # Nothing on the representation changes: the payload goes to the embedded block
            # alone. The Asset Service refuses a change request that changes nothing (400),
            # so no request is sent; the block is written to the file's current version.
            result = {
                "representation_id": rep_id,
                "technical_changed": False,
                "version_id": _current_version_id(ctx, asset_id, rep_id),
            }
        else:
            result = ctx.assets.reclassify_representation(
                asset_id=asset_id,
                representation_id=rep_id,
                add_purposes=[],
                technical=(technical_payload or None),
            )

        log.info(
            JOURNAL_REPRESENTATION_TECHNICAL_UPDATED,
            extra={
                "journal_event": JOURNAL_REPRESENTATION_TECHNICAL_UPDATED,
                "asset_id": asset_id,
                "representation_id": result.get("representation_id", rep_id),
                "technical_changed": result.get("technical_changed"),
                "tenant_id": ctx.tenant_id,
                "execution_id": ctx.execution_id,
            },
        )

        representation_updated = {
            "representation_id": result.get("representation_id", rep_id),
            "technical_changed": result.get("technical_changed", False),
        }

        # --- Embedded standards block (representation metadata type) --------
        embed_standard: str | None = config.get("embedStandard")
        if embed_standard and technical_payload:
            rep_version = result.get("version_id")
            publisher = getattr(ctx, "events", None)
            if publisher is None:
                raise ValueError(
                    "embedStandard requires the events publisher "
                    "(EVENT_BUS_NAME) — the embedded block write would be "
                    "silently lost."
                )
            if rep_version is None:
                raise ValueError(
                    "embedStandard requires the representation version id from "
                    "reclassify_representation; the Asset Service response "
                    "omitted 'version_id'."
                )
            publisher.publish(
                "EmbeddedMetadataExtracted",
                {
                    "tenant_id": ctx.tenant_id,
                    "asset_id": asset_id,
                    "representation_id": result.get("representation_id", rep_id),
                    "version_id": str(rep_version),
                    "standards": {embed_standard: technical_payload},
                    "execution_id": ctx.execution_id,
                    "node_id": ctx.node_id,
                },
            )
            log.info(
                "update-asset-metadata: embedded standards block published",
                extra={
                    "asset_id": asset_id,
                    "representation_id": result.get("representation_id", rep_id),
                    "version_id": rep_version,
                    "standard": embed_standard,
                    "tenant_id": ctx.tenant_id,
                    "execution_id": ctx.execution_id,
                },
            )
            representation_updated["embedded_standard"] = embed_standard
            representation_updated["embedded_version_id"] = str(rep_version)

    return NodeOutput(
        data={
            "asset_id": asset_id,
            "grain": grain,
            # ALL grain keys are always present (null when unused) so a
            # downstream template reference never resolves to literal
            # placeholder text — an absent key is substituted verbatim as
            # "{{nodes...}}" by the resolver.
            "asset_updated": asset_updated,
            "segments_written": segments_written,
            "representation_updated": representation_updated,
        }
    )


def _current_version_id(ctx: NodeContext, asset_id: str, representation_id: str) -> str:
    """The id of the representation's current file version, read from the asset.

    Raises:
        ValueError: the representation is not on the asset, or it has no current version.
            The embedded block is keyed by file version, so without one the tags would be
            written nowhere.
    """
    for representation in ctx.assets.list_representations(asset_id):
        if representation.get("representationId") == representation_id:
            version_id = representation.get("currentVersionId")
            if version_id:
                return str(version_id)
            break
    raise ValueError(
        f"Representation {representation_id!r} of asset {asset_id!r} has no current version; "
        "the embedded block is stored per file version, so it cannot be written."
    )


def _int_or_none(value: Any) -> int | None:
    """An integer config value, or None (a template that resolved to nothing)."""
    if value in (None, ""):
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None
