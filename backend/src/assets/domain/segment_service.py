"""Segment plane domain logic — the timeline metadata model.

Two concepts and one mechanism:

* **Namespace** — a segment-grain namespace (``audio.transcript``,
  ``structure.shots``) IS the timeline lane. It carries the schema binding,
  write mode, alias policy and display metadata on its Schema Service record;
  this module never sees a "layer", "kind" or "section" — those concepts are
  deleted, not renamed.
* **Segment** — ``{id, timeRange, payload, producedBy}``, existing only under
  a segment-grain namespace. Rows are immutable and version-keyed.
* **Version + alias** at ``(asset, namespace)`` — a version is a complete set
  of segments written by copy; the alias flip is the commit and the only
  mutation a reader can observe. Publishing is atomic to every reader without
  a transaction: rows tagged ``n+1`` are invisible until the alias moves.

Authorship is lane-grained by design: publishing a namespace means
writing every segment it should contain. Editing one segment is expressible —
republish with the edit applied — but not optimised; per-segment versioning is
the recorded deferred feature that would make it cheap.

Validation is strict by default: any invalid segment rejects the whole
batch with EVERY failure named, and nothing is written. A version silently
missing rejected segments would be data loss wearing a success code.

Segments within a version MAY overlap in time. The old per-layer overlap guard
protected a mutable lane edited row-by-row; a version is produced whole by one
author, and legitimately-overlapping namespaces exist (highlights, music
sections). Cross-namespace relations use time overlap at read
(:func:`segments_overlap`) — the house interval-join idiom.
"""

from __future__ import annotations

import uuid
from typing import Any

from domain.source_renditions import is_rendition

from shared_utilities.provenance import model_ids_of, normalize_stamp, prompt_ids_of

# ---------------------------------------------------------------------------
# OTIO time helpers (R2 — unchanged contract: {start_time, duration}, each a
# RationalTime {value, rate}; half-open [start, end) matches OTIO semantics)
# ---------------------------------------------------------------------------


def _rational_seconds(rational: dict | None) -> float | None:
    """A RationalTime's value in seconds, or None when malformed."""
    if not isinstance(rational, dict):
        return None
    try:
        value = float(rational.get("value"))  # type: ignore[arg-type]
        rate = float(rational.get("rate"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if rate <= 0:
        return None
    return value / rate


def _range_seconds(time_range: dict) -> tuple[float, float]:
    """(start_seconds, duration_seconds) from an OTIO TimeRange dict.

    Raises ValueError with a caller-facing message when the shape is not the
    OTIO contract — the write path surfaces these as named per-item failures.
    """
    start = _rational_seconds((time_range or {}).get("start_time"))
    duration = _rational_seconds((time_range or {}).get("duration"))
    if start is None or duration is None:
        raise ValueError(
            "timeRange must be an OTIO TimeRange: {start_time: {value, rate}, "
            "duration: {value, rate}} with positive rates"
        )
    return start, duration


_DURATION_KEYS = ("duration_seconds", "durationSeconds")


def _positive_seconds(raw: Any) -> float | None:
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    return value if value > 0 else None


def _duration_in(block: Any) -> float | None:
    """A duration from one technical block: flat, under ``general``, or on ``video``
    (the shared shape's one video object; a list written before it is read too)."""
    if not isinstance(block, dict):
        return None
    for key in _DURATION_KEYS:
        found = _positive_seconds(block.get(key))
        if found is not None:
            return found
    general = block.get("general")
    if isinstance(general, dict):
        for key in _DURATION_KEYS:
            found = _positive_seconds(general.get(key))
            if found is not None:
                return found
    video = block.get("video")
    for track in [video] if isinstance(video, dict) else video or []:
        if isinstance(track, dict):
            for key in _DURATION_KEYS:
                found = _positive_seconds(track.get(key))
                if found is not None:
                    return found
    return None


#: How far a decoded duration may exceed the container header before it wins. Proxies and
#: analysis audio re-encode with their own padding, so a few tens of milliseconds over the
#: header is normal and the header is kept; 2 % over is a header that undercounts.
DECODED_DURATION_TOLERANCE = 0.02


def resolve_asset_duration_seconds(core: dict, representations: Any = None) -> float | None:
    """The asset's media duration — the upper bound segment time ranges are checked against.

    Read in the same order as the node SDK's ``AssetAccessor.get_duration_seconds``, so
    a producer that clamps to the SDK's answer is never rejected by this one:

    1. the ``technical.general`` metadata namespace (mirror key ``"technical.general"``,
       or the older nested ``metadata.technical.general``);
    2. the representations' technical blocks, ``source/original`` first (the asset's own
       duration), then any ``proxy/*``, then the rest.

    This used to read only the nested path. The namespaced mirror stores dotted keys, and
    many ingest paths record the duration only on representations, so the bound was
    ``None`` for effectively every asset and the "segment must not start beyond the media"
    rule never ran.

    The header answer is then checked against the DECODED renditions (every representation
    that is not ``source/original``: proxies, analysis audio, transcripts). When the longest
    of them exceeds the header by more than ``DECODED_DURATION_TOLERANCE``, the decoded
    length wins. The container header of a test programme said 1960.607 s while every
    decode (proxy 2562.02 s, transcript 2561.985 s) said 2562 s, so speaker turns at
    2558.8 s were rejected as past the end of the media. This answer is never smaller than
    the SDK's, so the invariant above still holds: a producer clamped to the SDK's answer
    is never rejected here.
    """
    # A source rendition's duration describes one store run, never the asset's media
    # (the stopped run of a weeks-long live source is days long): its span is the
    # media timeline, so renditions are skipped and a live asset's bound stays None.
    reps = [r for r in (representations or []) if isinstance(r, dict) and not is_rendition(r)]
    header = _header_duration(core, reps)
    decoded = max(
        (
            found
            for rep in reps
            if "source/original" not in [str(p) for p in rep.get("purposes") or []]
            and (found := _duration_in(rep.get("technical"))) is not None
        ),
        default=None,
    )
    if decoded is not None and (
        header is None or decoded > header * (1 + DECODED_DURATION_TOLERANCE)
    ):
        return decoded
    return header


def _header_duration(core: dict, reps: list[dict]) -> float | None:
    """The SDK-order answer: the metadata namespace, else the ranked representations."""
    metadata = (core or {}).get("metadata") or {}
    for general in (
        metadata.get("technical.general"),
        (metadata.get("technical") or {}).get("general")
        if isinstance(metadata.get("technical"), dict)
        else None,
    ):
        found = _duration_in(general)
        if found is not None:
            return found

    def _rank(rep: dict) -> int:
        purposes = [str(p) for p in rep.get("purposes") or []]
        if "source/original" in purposes:
            return 0
        if any(p.startswith("proxy/") for p in purposes):
            return 1
        return 2

    for rep in sorted(reps, key=_rank):
        found = _duration_in(rep.get("technical"))
        if found is not None:
            return found
    return None


def validate_segment_range(time_range: dict, asset_duration_seconds: float | None = None) -> None:
    """Validate one segment's OTIO range (non-negative, inside the asset).

    ``duration == 0`` is a legal instantaneous marker (OTIO allows it). When
    the asset duration is known, the segment must not start beyond it; the end
    may exceed it by a small tolerance (producers clamp, probes disagree by
    frames).
    """
    start, duration = _range_seconds(time_range)
    if start < 0:
        raise ValueError("timeRange.start_time must be >= 0")
    if duration < 0:
        raise ValueError("timeRange.duration must be >= 0")
    if (
        asset_duration_seconds is not None
        and asset_duration_seconds > 0
        and start > asset_duration_seconds
    ):
        raise ValueError(
            f"segment starts at {start:.3f}s, beyond the asset duration "
            f"({asset_duration_seconds:.3f}s)"
        )


def range_to_ms(time_range: dict) -> tuple[int, int]:
    """Derived (start_ms, end_ms) for SK ordering and overlap joins.

    Derived, non-authoritative (the OTIO range is the truth); half-open.
    """
    start, duration = _range_seconds(time_range)
    return int(round(start * 1000)), int(round((start + duration) * 1000))


def max_row_duration_ms(rows: list[dict]) -> int:
    """The longest row in a version, from its derived ``start_ms``/``end_ms``.

    Recorded on the SEGVER meta row at commit so an overlap read
    can bound how far before an extent a row may start and still overlap it. 0 for an
    empty version.
    """
    longest = 0
    for row in rows:
        try:
            span = int(row.get("end_ms") or 0) - int(row.get("start_ms") or 0)
        except (TypeError, ValueError):
            continue
        longest = max(longest, span)
    return longest


def overlapping_rows_ms(rows: list[dict], *, start_ms: int, end_ms: int | None) -> list[dict]:
    """Rows overlapping ``[start_ms, end_ms)`` — or containing ``start_ms`` when
    ``end_ms`` is ``None`` (a time point). Half-open, on the derived millisecond
    projections, which is what the bounded query returned.
    """
    out: list[dict] = []
    for row in rows:
        r_start = int(row.get("start_ms") or 0)
        r_end = int(row.get("end_ms") or 0)
        if end_ms is None:
            if r_start <= start_ms < r_end or (r_start == r_end == start_ms):
                out.append(row)
        elif r_start < end_ms and start_ms < r_end:
            out.append(row)
    return out


def segments_overlap(range_a: dict, range_b: dict) -> bool:
    """Half-open interval overlap over the shared OTIO timebase.

    The read-time join idiom: relating two namespaces' segments —
    transcript lines to speaker turns, shots to scenes measured separately —
    is a containment/overlap test, never a stored pointer.
    """
    a_start, a_dur = _range_seconds(range_a)
    b_start, b_dur = _range_seconds(range_b)
    return a_start < b_start + b_dur and b_start < a_start + a_dur


# ---------------------------------------------------------------------------
# Errors
# ---------------------------------------------------------------------------


class SegmentVersionConflict(Exception):
    """A write or commit named a version that is not the open candidate.

    Two concurrent assemblies get distinct versions; the loser's commit lands
    here and the route maps it to 409 — never a silent overwrite or interleave.
    """


class SegmentBaseMoved(Exception):
    """The base alias moved between the freshness check and the commit.

    Distinct from :class:`SegmentVersionConflict` because the two are different
    facts with different remedies. A version conflict means "someone else is
    assembling this namespace, start again". A moved base means "the content you
    edited is no longer what production holds, and your rewrite would have
    deleted theirs" — the way out is the diff, so the route answers with
    ``SEGMENT_STALE_BASE`` and its comparison URL rather than a bare 409.

    Carries the version the alias actually holds so the route can report it
    without a second read.
    """

    def __init__(self, message: str, *, current: int | None):
        super().__init__(message)
        self.current = current


class SegmentCandidateMoved(Exception):
    """The candidate precondition changed before an edit allocated its version."""

    def __init__(self, message: str, *, current: int | None):
        super().__init__(message)
        self.current = current


class SegmentNamespaceRequired(Exception):
    """The segment plane REQUIRES the namespace record.

    Deliberately unlike the asset-whole plane's ungoverned-404 behaviour: the
    record is load-bearing (grain, schema binding, display), and the plane is
    greenfield so there is nothing ungoverned to preserve. Routes map this to
    their own 404.
    """


class SegmentGrainMismatch(Exception):
    """The namespace resolved with a grain other than ``segment`` — 422."""


# ---------------------------------------------------------------------------
# Deterministic ids
# ---------------------------------------------------------------------------


def deterministic_segment_id(namespace: str, payload: dict, mount_path: str | None = None) -> str:
    """Content-addressed ``uuid5`` over ``(namespace, mount_path, payload)``.

    Idempotency rests on this: a retried call writes identical keys with
    identical values and is a no-op; server-minted random ids would duplicate the
    whole batch on every retry. Content addressing (canonical JSON, sorted keys)
    rather than the batch index also keeps ids stable across a MULTI-CALL assembly
    — index-based ids would collide between the calls that build one
    version, since each call's items start at index 0. Two byte-identical segments
    in one version collapse to one row, which is correct: a true duplicate carries
    no information.

    ``mount_path`` IS IN THE SEED, AND THAT IS A1
    --------------------------------------------------------
    Without it, two **lanes** of one block collide. A block mounted at
    ``segments.audio.transcript.asr`` and again at
    ``segments.audio.transcript.human`` shares one namespace, so an ASR cue and a
    human-authored cue with identical text over an identical span derived the
    **same** id — and one silently overwrote the other. That is not a hypothetical:
    it is reproducible against this function, and the whole reason two lanes exist
    is that the two answers differ and both matter.

    ``mount_path`` is the right discriminator rather than "lane" or a label,
    because the mount *is* what makes the two occurrences distinct: same block,
    same namespace, same policy, different placement.

    **Omitting it reproduces the pre-A1 seed exactly.** A caller with no mount
    context — every V1 caller, and every already-stored row — gets
    ``{namespace}:{canonical}`` unchanged. Adding the component unconditionally
    would re-derive the id of every stored segment, moving its sort key
    (``SEGMENT#{ns}#VER#{n}#{start_ms}#{seg_id}``) and orphaning its search
    document, for rows that are immutable by design.

    THE VERSION IS DELIBERATELY *NOT* IN THE SEED
    ---------------------------------------------
    It used to be (``{namespace}:{version}:{canonical}``), which made every id
    version-scoped and quietly destroyed the version diff. Because no id could
    ever appear in two versions, ``diff_segment_versions``'s intersection was
    always empty: its ``changed`` list was unreachable dead code, and re-running a
    pipeline that produced byte-identical output reported every row as removed AND
    every row as added. On a 3000-cue transcript that is 6000 spurious entries
    describing a no-op.

    Version scoping was never needed for uniqueness. The row key is
    ``SEGMENT#{ns}#VER#{n:012d}#{start_ms}#{seg_id}`` and the search document id
    takes the version as its own component, so the same id in two versions is two
    distinct rows and two distinct documents in both stores.

    With the version gone, identity means what it should: unchanged content keeps
    its id across versions, so a diff reports only what actually moved. ``mount_path``
    does not reintroduce the problem, because a mount does not change per version —
    it is part of *where* the lane is, not *when* it was written.

    IDENTITY THROUGH AN EDIT IS *CARRIED*, NOT DERIVED
    --------------------------------------------------
    Content addressing alone still cannot express "this row changed" — edit the
    content and the derived id changes with it, so the row reads as one removal
    plus one addition. That is honest for a machine rewrite, where nothing knows
    the two rows are the same thing.

    An editor DOES know. So a writer that is modifying a known row passes its
    existing id (``item.id`` on the batch, ``segment_id=`` here), and identity
    survives the content change — which is what makes ``changed`` reachable and
    what a per-marker edit needs.

    LEGACY ROWS
    -----------
    Rows written before this change keep their version-scoped ids: they are
    immutable, and re-deriving them would move their sort keys. A diff spanning
    the change boundary therefore still reports total churn — the same answer it
    gave before, so nothing regresses — and any two versions written after it diff
    correctly.
    """
    import json

    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    seed = f"{namespace}:{mount_path}:{canonical}" if mount_path else f"{namespace}:{canonical}"
    return str(uuid.uuid5(uuid.NAMESPACE_URL, seed))


# ---------------------------------------------------------------------------
# Row build + projection
# ---------------------------------------------------------------------------

#: DynamoDB internals never carried into projections.
_ROW_INTERNALS = ("PK", "SK", "GSI1PK", "GSI1SK", "entity_type", "tenant_id")


def build_segment_row(
    *,
    namespace: str,
    version: int,
    payload: dict,
    produced_by: dict | None,
    created_by: str,
    created_by_type: str,
    now: str,
    segment_id: str | None = None,
    mount_path: str | None = None,
) -> dict:
    """Build one immutable segment row for version ``version``.

    ``payload`` is the schema-validated value INCLUDING the injected OTIO
    ``timerange`` (one validation call covers the time range and the
    author fields — there is no separate boundary axis). ``start_ms``/``end_ms``
    are derived for SK ordering and joins, never authoritative.

    ``mount_path`` both **seeds the derived id** and is **stored
    on the row**. Storing it is not redundant with seeding it: the id is a one-way
    hash, so without the stored value nothing downstream — the indexer's
    projection key, a lane-scoped read, a diff — can tell which lane a row belongs
    to. It is omitted from the row entirely when absent, so an un-mounted write
    produces the same item shape it always did.

    The typed actor rides every row of the version identically — the
    version is the unit of authorship, so promote-time distinct-promoter
    checks can read any row (or the version meta, which carries the same).
    """
    time_range = payload.get("timerange") or {}
    start_ms, end_ms = range_to_ms(time_range)
    seg_id = segment_id or deterministic_segment_id(namespace, payload, mount_path)
    row: dict[str, Any] = {
        "segment_id": seg_id,
        "namespace": namespace,
        "version": version,
        "time_range": time_range,
        "start_ms": start_ms,
        "end_ms": end_ms,
        "payload": payload,
        "created_by": created_by,
        "created_by_type": created_by_type,
        "created_at": now,
    }
    if mount_path:
        row["mount_path"] = mount_path
    if produced_by:
        if produced_by.get("run_id"):
            row["created_by_run_id"] = produced_by["run_id"]
        if produced_by.get("execution_id"):
            row["execution_id"] = produced_by["execution_id"]
    # Provenance lives on the version meta (one stamp per version); a row only
    # references its version, so the stamp can never drift across rows.
    return row


def project_segment_row(row: dict) -> dict:
    """Public per-segment projection — Decimal-safe, no internals leakage.

    Every row in this table is a SOURCE FACT. Coalescing into search units moved
    to the indexer, which derives them in memory from the whole lane, so no
    derived row is ever stored and there is nothing here for a discriminator to
    discriminate between. The former ``documentKind`` field is gone rather than
    pinned to a constant: a field with one possible value tells a reader nothing
    and invites a filter that silently passes everything.
    """
    return {
        "id": row.get("segment_id"),
        "timeRange": row.get("time_range"),
        "startMs": int(row.get("start_ms") or 0),
        "endMs": int(row.get("end_ms") or 0),
        "payload": row.get("payload") or {},
        "createdBy": row.get("created_by"),
        "createdByType": row.get("created_by_type"),
        "createdByRunId": row.get("created_by_run_id"),
        "executionId": row.get("execution_id"),
        "createdAt": row.get("created_at"),
    }


def project_version_meta(row: dict) -> dict:
    """Public projection of a SEGVER meta row (version history entries).

    The ``provenance`` stamp is the record; ``producerLabel`` / ``promptId`` /
    ``promptVersion`` / ``promptName`` / ``modelId`` / ``pipelineId`` are
    projections OF it for list views (one prompt → that prompt; several → the
    first, with ``promptCount`` saying how many). Nothing is looked up.
    """
    stamp = normalize_stamp(row.get("provenance"))
    contributions = (stamp or {}).get("contributions") or []
    first_prompt = next((c["prompt"] for c in contributions if c.get("prompt")), None)
    writer = (stamp or {}).get("writerRun") or {}
    prompt_ids = prompt_ids_of(stamp)
    model_ids = model_ids_of(stamp)
    return {
        "version": int(row.get("version") or 0),
        "state": row.get("state"),
        "segmentCount": int(row.get("segment_count") or 0),
        "createdBy": row.get("created_by"),
        "createdByType": row.get("created_by_type"),
        "createdByRunId": row.get("created_by_run_id"),
        "executionId": row.get("execution_id"),
        "allocatedAt": row.get("allocated_at"),
        "committedAt": row.get("committed_at"),
        "gateReason": row.get("gate_reason"),
        "provenance": stamp,
        # Projections of the stamp for list views.
        "producerLabel": (stamp or {}).get("producerLabel"),
        "promptId": first_prompt["id"] if first_prompt else None,
        "promptVersion": first_prompt.get("version") if first_prompt else None,
        "promptName": (first_prompt or {}).get("nameAtWrite") or None,
        "promptCount": len(prompt_ids),
        "modelId": model_ids[0] if model_ids else None,
        "pipelineId": ((writer.get("pipeline") or {}).get("id")) or None,
        "pipelineName": ((writer.get("pipeline") or {}).get("nameAtWrite")) or None,
    }


# ---------------------------------------------------------------------------
# Batch validation (strict, every failure named)
# ---------------------------------------------------------------------------


def validate_batch_items(
    items: list[dict],
    *,
    asset_duration_seconds: float | None,
    validate_payload,
) -> tuple[list[dict], list[dict]]:
    """Validate every item; return (normalized_payloads, named_failures).

    Strict by default: the CALLER rejects the whole batch when ``failures`` is
    non-empty — nothing here persists anything. Each item's payload is the
    wire ``payload`` dict with ``timeRange`` normalised under the schema's
    ``timerange`` key (the wire is camelCase; the compiled schema's field name
    is the injected ``timerange``).

    Args:
        items: Wire items — ``{id?, timeRange, payload?}``.
        asset_duration_seconds: For range validation, when known.
        validate_payload: ``(payload: dict) -> list[dict]`` returning
            schema-validation errors (empty when compliant). The compiled
            artifact was resolved ONCE per request by the caller.
    """
    normalized: list[dict] = []
    failures: list[dict] = []
    for index, item in enumerate(items):
        item_id = item.get("id") or f"[{index}]"
        payload = dict(item.get("payload") or {})
        time_range = item.get("timeRange") or item.get("time_range") or payload.get("timerange")
        if time_range is not None:
            payload["timerange"] = time_range
        try:
            validate_segment_range(payload.get("timerange") or {}, asset_duration_seconds)
        except ValueError as exc:
            failures.append(
                {"index": index, "id": item_id, "rule": "timerange", "message": str(exc)}
            )
            normalized.append(payload)
            continue
        for err in validate_payload(payload) or []:
            failures.append(
                {
                    "index": index,
                    "id": item_id,
                    "rule": err.get("rule", "schema"),
                    "field": err.get("field"),
                    "message": err.get("message", "schema validation failed"),
                }
            )
        normalized.append(payload)
    return normalized, failures


#: The key the platform sets on every segment payload from the item's ``timeRange``.
PLATFORM_TIMERANGE_KEY = "timerange"


def block_checked_payload(payload: dict, block_property_names) -> dict:
    """Return the part of a segment payload its block is asked about.

    ``timerange`` is the platform's key: :func:`validate_batch_items` sets it from the
    item's ``timeRange`` and :func:`validate_segment_range` checks it. A block does not
    declare it, and a closed block refuses a key it does not declare, so asking the block
    about the whole payload refused every segment written to a closed block. The block is
    asked about the author's keys only, unless the block itself names ``timerange``.

    The payload passed in is not changed: the stored row keeps its time range.

    Args:
        payload: The normalised segment payload, time range included.
        block_property_names: The property names the block's compiled schema declares.
    """
    if PLATFORM_TIMERANGE_KEY in block_property_names:
        return payload
    return {key: value for key, value in payload.items() if key != PLATFORM_TIMERANGE_KEY}


# ---------------------------------------------------------------------------
# Reference integrity (two forms, validated at write time)
# ---------------------------------------------------------------------------


def validate_reference_integrity(
    payloads: list[dict],
    *,
    namespace: str,
    reference_fields: list[str],
    batch_ids: set[str],
    staged_ids: set[str],
    version_exists,
) -> list[dict]:
    """Semantic checks on ``reference``-typed payload fields; named failures.

    Two runtime forms (the schema-level ``{targetSchema, targetField}`` form
    carries no runtime target and passes through):

    * **Sibling** ``{segmentId}``: referrer and target are
      same-version by construction, so the target must exist WITHIN the
      assembly — among this batch's client-supplied ids or the ids already
      staged on the open version. Content-addressed derived ids cannot be
      known by a caller in advance, so declared hierarchy uses explicit ids.
    * **Cross-namespace pin** ``{namespace, version, segmentId?}``:
      the pin is REQUIRED (a ``namespace`` without an integer ``version``
      is rejected here with a precise message even though the compiled
      schema's ``oneOf`` also rejects the shape), and the pinned version
      must exist — ``version_exists(ref_namespace, ref_version) -> bool``
      supplied by the caller (I/O stays out of the domain). A self-pin to
      the writing namespace is rejected: within a namespace the sibling
      form is the integrity-bearing one.

    Args:
        payloads: Normalized item payloads (parallel to the wire items).
        namespace: The namespace being written.
        reference_fields: Field names typed ``reference`` on the bound schema.
        batch_ids: Client-supplied ids present in this call's items.
        staged_ids: Ids already staged on the open assembly version.
        version_exists: ``(namespace: str, version: int) -> bool``.

    Returns:
        Failure dicts (empty when clean) in the same shape as
        :func:`validate_batch_items` failures.
    """
    if not reference_fields:
        return []
    known_sibling_ids = batch_ids | staged_ids
    failures: list[dict] = []
    for index, payload in enumerate(payloads):
        for field in reference_fields:
            value = payload.get(field)
            if not isinstance(value, dict):
                continue
            if "targetSchema" in value:
                continue  # schema-level pointer — no runtime target to check
            ref_namespace = value.get("namespace")
            if ref_namespace is None:
                target = value.get("segmentId")
                if target not in known_sibling_ids:
                    failures.append(
                        {
                            "index": index,
                            "id": target,
                            "rule": "reference_integrity",
                            "field": field,
                            "message": (
                                f"sibling reference names segment '{target}' which is "
                                "neither in this batch nor staged on the open version"
                            ),
                        }
                    )
                continue
            version = value.get("version")
            if not isinstance(version, int):
                failures.append(
                    {
                        "index": index,
                        "id": None,
                        "rule": "reference_unpinned",
                        "field": field,
                        "message": (
                            f"cross-namespace reference to '{ref_namespace}' must pin "
                            "the referenced version — an unpinned reference dangles on "
                            "the next republish"
                        ),
                    }
                )
                continue
            if ref_namespace == namespace:
                failures.append(
                    {
                        "index": index,
                        "id": None,
                        "rule": "reference_integrity",
                        "field": field,
                        "message": (
                            "a reference within the namespace carries only segmentId "
                            "(same-version by construction); a version pin cannot "
                            "reach another version of the lane being written"
                        ),
                    }
                )
                continue
            if not version_exists(str(ref_namespace), version):
                failures.append(
                    {
                        "index": index,
                        "id": None,
                        "rule": "reference_integrity",
                        "field": field,
                        "message": (
                            f"reference pins version {version} of '{ref_namespace}', "
                            "which does not exist on this asset"
                        ),
                    }
                )
    return failures


# ---------------------------------------------------------------------------
# Grouped read assembly
# ---------------------------------------------------------------------------


def derive_group(namespace: str) -> str:
    """Dotted-prefix fallback group: ``audio.transcript`` → ``audio``.

    A DEFAULT the namespace record's ``group`` overrides client-side — the
    Schema Service record is the authority; this keeps the API useful when a
    record has no display metadata.
    """
    return namespace.split(".", 1)[0] if namespace else ""


def group_alias_map(alias_rows: list[dict]) -> list[dict]:
    """Assemble the grouped namespace map from SEGALIAS rows (no segment I/O).

    One entry per namespace carrying the alias state and counts — the tab's
    lane list. Sorted by (group, namespace) for stable rendering; the
    frontend re-orders by the namespace records' groupOrder/order overlay.
    """
    groups: list[dict] = []
    for row in alias_rows:
        namespace = row.get("namespace") or ""
        production = row.get("production")
        candidate = row.get("candidate")
        groups.append(
            {
                "namespace": namespace,
                "group": derive_group(namespace),
                "production": int(production) if production is not None else None,
                "candidate": int(candidate) if candidate is not None else None,
                "latest": int(row.get("latest") or 0),
                "productionCount": int(row.get("production_count") or 0),
                "candidateCount": int(row.get("candidate_count") or 0),
                "updatedAt": row.get("updated_at"),
                # The review a lane is held for, if any: production then moves
                # only to this version, once the review approves it.
                "reviewHold": (
                    {
                        "reviewId": str(hold.get("review_id") or ""),
                        "version": int(hold.get("version") or 0),
                    }
                    if isinstance(hold := row.get("review_hold"), dict) and hold.get("review_id")
                    else None
                ),
            }
        )
    groups.sort(key=lambda g: (g["group"], g["namespace"]))
    return groups


# ---------------------------------------------------------------------------
# Version diff
# ---------------------------------------------------------------------------


def diff_segment_versions(rows_a: list[dict], rows_b: list[dict]) -> dict:
    """Set diff of two versions' rows by segment id (added/removed/changed).

    ``changed`` compares payloads (which include the time range — a moved boundary
    is a change like any other).

    This only says anything useful because ids are no longer version-scoped. While
    the version was part of the id seed the intersection below was always empty, so
    ``changed`` could never be populated and a re-run producing byte-identical
    output reported every row twice — once as removed, once as added. See
    :func:`deterministic_segment_id`.

    DERIVED CHUNK ROWS NO LONGER EXIST
    ----------------------------------
    This diff once partitioned rows into authored observations and derived chunk
    rows, excluding the latter and reporting them as counts under ``chunks``. Both
    the partition and the counts are gone, because the thing they discriminated on
    is gone: coalescing moved to the indexer, the assets-plane
    ``document_kind`` column was deleted with it, and every stored row is now a
    source fact.

    The partition therefore survived as a predicate that always passed — every row
    fell to the authored side and ``chunks`` was three zeroes on every call. That is
    worse than not having it, and for the same reason the marker-bar filter
    was deleted rather than left in place: a caller reading ``chunks: {added: 0}``
    is told re-chunking did not happen, when the truth is that the question can no
    longer be asked.

    What each list means:

    * ``added`` / ``removed`` — rows that genuinely appeared or disappeared, AND
      rows a machine rewrite replaced (a pipeline re-run has no way to know its new
      cue is "the same" cue, so a content change surfaces as a removal plus an
      addition — the honest answer when nothing carried identity).
    * ``changed`` — a row whose identity was CARRIED through a content change,
      which happens when the writer knew which row it was editing and passed the
      existing id. That is the per-marker edit case.
    * absent from all three — unchanged. Two identical versions now diff to three
      empty lists, which is the point.

    Rows written before ids stopped being version-scoped keep their old ids, so a
    diff spanning that boundary still reports total churn. No worse than before,
    and self-correcting once both sides post-date the change.
    """
    return _diff_by_id(rows_a, rows_b)


def _diff_by_id(rows_a: list[dict], rows_b: list[dict]) -> dict:
    """added / removed / changed for one kind of row, keyed on ``segment_id``."""
    by_id_a = {r.get("segment_id"): r for r in rows_a}
    by_id_b = {r.get("segment_id"): r for r in rows_b}
    added = sorted(set(by_id_b) - set(by_id_a))
    removed = sorted(set(by_id_a) - set(by_id_b))
    changed = sorted(
        seg_id
        for seg_id in set(by_id_a) & set(by_id_b)
        if (by_id_a[seg_id].get("payload") or {}) != (by_id_b[seg_id].get("payload") or {})
    )
    return {"added": added, "removed": removed, "changed": changed}
