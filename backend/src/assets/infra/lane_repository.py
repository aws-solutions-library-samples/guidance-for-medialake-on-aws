"""The chunk-keyed, patch-versioned segment lane (live-source-read-efficiency).

One partition per (asset, namespace): production is one item per chunk, history is kept
only where rows were replaced, and a version is a patch applied with a per-chunk
compare-and-swap and numbered when it applies. Every write touches only its chunks;
every read is a range of chunks. Spec:
the design notes.

Items (sort keys in ``infra.keys``):

* ``STATE`` — ``latest`` (version counter), ``chunk_ms`` (``None`` = whole), ``origin_ns``,
  ``head_ms``, ``max_span_ms``, ``production_count``, ``pending_count``, ``erasure_epoch``,
  ``purged_at``.
* ``C#{c}`` — ``rows`` (a map keyed by segment id, each ``{start_ms, end_ms, payload, ver,
  created_by, created_by_type, run_id}``), ``rev`` (change counter), ``ver`` (the newest
  version that wrote the chunk), ``created_ver``, ``purge_at`` (finite retention only).
* ``C#{c}#P{i}`` — continuation parts ``1..k`` of a chunk whose rows do not fit one item
  (``CHUNK_BYTES_LIMIT``): only ``rows`` and ``purge_at``. The base item carries the
  counters and the first rows; a write puts base and parts in one transaction, and a read
  joins them, so a crowded chunk is never refused for its size. Only a single row larger
  than an item is (:class:`LaneTooLarge`).
* ``H#{c}#{n}`` — the chunk's ``rows``/``rev``/``ver`` as they were before version ``n``
  replaced or removed rows in it, with ``H#{c}#{n}#P{i}`` parts the same way.
* ``V#{n}`` — an edit / replace / promote / revert / restore / copy: ``kind``, ``outcome``,
  ``span`` (chunks), ``bases`` (``{chunk: rev}``), ``author``, ``provenance``.
* ``VA#{n}`` — an append (a window that only added rows in new time): ``span``, ``provenance``.
* ``LANE#{ns}`` on the ASSET partition — the directory row, mirrored from ``STATE``.

Version numbering: a write allocates ``n`` from ``STATE.latest`` just before it applies;
every chunk write conditions on the chunk's ``ver < n``, so a chunk's versions only grow
and a read at version ``v`` is exact. A direct write conditions on the chunk's ``rev`` as
it read it and the caller re-reads on :class:`LaneConflict`.

Pending versions (``P#``/``PENDING#``), split commits, summaries and erasure follow in
later steps of task 2.2; this module is complete for the live window path and the
curated-lane path (range replace, read at version, history).
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from decimal import Decimal
from typing import TYPE_CHECKING, Any

import boto3
from boto3.dynamodb.conditions import Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError
from domain import lane_time
from domain.lane_time import (
    LaneTimeError,
    chunk_index,
    chunk_start_ms,
    chunks_meeting,
)
from infra import keys

if TYPE_CHECKING:
    from collections.abc import Callable

_serializer = TypeSerializer()

#: Items a chunk write puts in one transaction besides the chunks: STATE, V#, LANE#.
_CONTROL_ITEMS = 3
#: DynamoDB's TransactWriteItems item ceiling. The byte budget is
#: ``lane_time.TRANSACTION_BYTES``.
_TRANSACTION_ITEMS = 100
#: The widest fields a split commit stages a chunk with, to measure it before writing.
_SPLIT_STAGE_FIELDS_PROBE = {"rev": 10**12, "exists": True, "purge_at": 10**12}
#: The widest fields a held write stages a chunk with.
_HELD_STAGE_FIELDS_PROBE = {
    "from_ms": 10**15,
    "to_ms": 10**15,
    "base_digest": "0" * 16,
    "rev": 10**12,
}
#: Chunks per Query page when reading a range.
_RANGE_PAGE = 64
#: Rows an erasure writes back per UpdateItem (the expression is limited to 4 KB).
_REDACT_BATCH = 40


class LaneConflict(Exception):
    """A chunk changed under this write (its ``rev`` or ``ver`` condition failed), or the
    lane's STATE moved; the caller re-reads and retries. ``ranges`` names the chunks."""

    def __init__(self, message: str, ranges: list[tuple[int, int]] | None = None):
        super().__init__(message)
        self.ranges = ranges or []


class LaneNotFound(Exception):
    """No STATE for this lane (never written, or purged)."""


class LaneTooLarge(Exception):
    """A single row would exceed :data:`CHUNK_BYTES_LIMIT`; rows are never split across items."""


class LaneChunkIncomplete(Exception):
    """A chunk's base item names continuation parts the read did not find. Writes put a
    chunk's items in one transaction, so outside retention (whose TTL removes items one at
    a time) this cannot happen; the read refuses rather than return half a chunk."""


class LaneTransactionTooLarge(Exception):
    """More chunks changed than one transaction holds; the caller splits the commit."""


def _coerce(v: Any) -> Any:
    if isinstance(v, dict):
        return {k: _coerce(x) for k, x in v.items() if x is not None}
    if isinstance(v, list):
        return [_coerce(x) for x in v]
    if isinstance(v, bool):
        return v
    if isinstance(v, float):
        return Decimal(str(v))
    return v


def _plain(v: Any) -> Any:
    """Decimals back to ints/floats for callers."""
    if isinstance(v, dict):
        return {k: _plain(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_plain(x) for x in v]
    if isinstance(v, Decimal):
        return int(v) if v == v.to_integral_value() else float(v)
    return v


def row_digest(row: dict) -> str:
    """A digest of a row's times and payload: what edits and staged patches base on.

    The payload is canonicalised the way the table round-trips it (floats that are
    whole become ints, ``None`` values drop), so a row read back digests the same as
    the row that was written."""
    body = json.dumps(
        {
            "s": int(row["start_ms"]),
            "e": int(row["end_ms"]),
            "p": _plain(_coerce(row.get("payload") or {})),
        },
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(body.encode()).hexdigest()[:16]


def _same_content(a: dict, b: dict) -> bool:
    return row_digest(a) == row_digest(b)


def _rows_equal(before: dict[str, dict], after: dict[str, dict]) -> bool:
    if set(before) != set(after):
        return False
    return all(_same_content(before[k], after[k]) for k in before)


def _item_bytes(item: dict) -> int:
    return len(json.dumps(_plain(item), separators=(",", ":"), default=str))


def _split_into_items(
    base: dict, part: Callable[[int, dict[str, dict]], dict], rows: dict[str, dict]
) -> list[dict]:
    """``base`` (an item without ``rows``) followed by continuation parts, holding every
    row of ``rows`` with each item at most ``CHUNK_BYTES_LIMIT`` bytes.

    Rows are packed in time order, so the same rows always land in the same items, and
    a row is never split: one that alone passes the limit raises :class:`LaneTooLarge`.
    ``part(i, held)`` builds continuation item ``i`` (``1..k``) holding ``held``."""
    first_room = lane_time.CHUNK_BYTES_LIMIT - _item_bytes({**base, "rows": {}})
    part_room = lane_time.CHUNK_BYTES_LIMIT - _item_bytes(part(1, {}))
    groups: list[dict[str, dict]] = [{}]
    used = 0
    ordered = sorted(rows.items(), key=lambda kv: (int(kv[1].get("start_ms") or 0), kv[0]))
    for sid, row in ordered:
        # key, colon, value and the comma after it
        need = (
            len(json.dumps(sid))
            + len(json.dumps(_plain(row), separators=(",", ":"), default=str))
            + 2
        )
        room = first_room if len(groups) == 1 else part_room
        if need > min(first_room, part_room):
            raise LaneTooLarge(
                f"segment {sid} is {need} bytes stored, larger than the {lane_time.CHUNK_BYTES_LIMIT}-byte "
                "limit of one stored item, and a segment is never split across items; make "
                "the segment smaller (a shorter text or fewer extra payload fields)"
            )
        if used + need > room and groups[-1]:
            groups.append({})
            used = 0
        groups[-1][sid] = row
        used += need
    if len(groups) > lane_time.CHUNK_ITEMS_LIMIT:
        raise LaneTooLarge(
            f"the rows of chunk {base.get('chunk')} need {len(groups)} stored items, over the "
            f"{lane_time.CHUNK_ITEMS_LIMIT}-item limit of one chunk (about "
            f"{lane_time.CHUNK_ITEMS_LIMIT * lane_time.CHUNK_BYTES_LIMIT // 1024} KiB); write fewer or smaller "
            "segments in this time span"
        )
    # The base names its parts, so a read can tell a whole chunk from one whose parts
    # retention's TTL has started to remove.
    first = {**base, "rows": groups[0], "parts": len(groups) - 1}
    return [first, *(part(i, g) for i, g in enumerate(groups[1:], 1))]


@dataclass
class LaneState:
    latest: int
    chunk_ms: int | None
    origin_ns: int | None
    head_ms: int
    max_span_ms: int
    production_count: int
    pending_count: int
    erasure_epoch: int
    purged_at: str | None
    created_at: str
    #: The namespace's granularity (coalescing) policy, pinned at the lane's creation —
    #: the indexer builds a chunk's retrieval units with it.
    granularity: dict | None = None
    #: A review's hold on the lane (``{review_id, version, held_at}``): while it stands,
    #: promote and revert/restore are gated on that review's verdict.
    review_hold: dict | None = None

    @classmethod
    def from_item(cls, item: dict) -> LaneState:
        item = _plain(item)
        return cls(
            review_hold=item.get("review_hold")
            if isinstance(item.get("review_hold"), dict)
            else None,
            granularity=item.get("granularity")
            if isinstance(item.get("granularity"), dict)
            else None,
            latest=int(item.get("latest") or 0),
            chunk_ms=None if item.get("chunk_ms") is None else int(item["chunk_ms"]),
            origin_ns=None if item.get("origin_ns") is None else int(item["origin_ns"]),
            head_ms=int(item.get("head_ms") or 0),
            max_span_ms=int(item.get("max_span_ms") or 0),
            production_count=int(item.get("production_count") or 0),
            pending_count=int(item.get("pending_count") or 0),
            erasure_epoch=int(item.get("erasure_epoch") or 0),
            purged_at=item.get("purged_at"),
            created_at=str(item.get("created_at") or ""),
        )

    def chunk_of(self, ms: int) -> int:
        return 0 if self.chunk_ms is None else chunk_index(ms, self.chunk_ms)

    def chunks_for(self, start_ms: int, end_ms: int) -> range:
        if self.chunk_ms is None:
            return range(0, 1) if end_ms > start_ms else range(0)
        return chunks_meeting(start_ms, end_ms, self.chunk_ms)


@dataclass
class WriteResult:
    version: int
    kind: str  # append | replace
    chunks: list[int]
    ranges: list[tuple[int, int]]
    segment_count: int
    segment_ids: list[str]
    changed: bool = True


@dataclass
class Chunk:
    index: int
    rows: dict[str, dict]
    rev: int
    ver: int
    purge_at: int | None = None
    exists: bool = True
    #: How many continuation items (``C#{c}#P{i}``) the stored chunk has.
    parts: int = 0

    @classmethod
    def empty(cls, index: int) -> Chunk:
        return cls(index=index, rows={}, rev=0, ver=0, exists=False)


@dataclass
class RangeRead:
    rows: list[dict]
    chunk_revs: dict[int, int] = field(default_factory=dict)
    version: int | None = None


class LaneRepository:
    """Storage for chunk-keyed lanes on the assets table."""

    def __init__(
        self,
        table_name: str | None = None,
        *,
        dynamodb=None,
        finisher: Callable[[SplitCommitRef], None] | None = None,
        applying_stale_seconds: int | None = None,
    ) -> None:
        self._table_name = table_name or os.environ.get("ASSETS_TABLE_NAME", "")
        #: How long a version may sit at ``applying`` before it counts as dead (see
        #: :func:`is_stale_applying`). Deploy setting ``lane_applying_stale_seconds``,
        #: handed in as ``LANE_APPLYING_STALE_SECONDS``.
        self.applying_stale_seconds = (
            applying_stale_seconds
            if applying_stale_seconds is not None
            else _stale_seconds_from_env()
        )
        self._dynamodb = dynamodb
        self._table_obj = None
        self._client = None
        #: Called with the version a split commit stages, before the first transaction
        #: applies, so a crash mid-way is finished (or rolled back) out of band. ``None``
        #: means no finisher is wired — the write still applies in-request.
        self._finisher = finisher

    @property
    def _table(self):
        if self._table_obj is None:
            resource = self._dynamodb or boto3.resource("dynamodb")
            self._table_obj = resource.Table(self._table_name)
        return self._table_obj

    @property
    def _ll_client(self):
        if self._client is None:
            region = self._table.meta.client.meta.region_name
            self._client = boto3.client("dynamodb", region_name=region)
        return self._client

    def _marshal(self, item: dict) -> dict:
        return {k: _serializer.serialize(v) for k, v in _coerce(item).items()}

    # ------------------------------------------------------------------ lane

    def create_lane(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        *,
        chunk_ms: int | None,
        origin_ns: int | None,
        now: str,
        granularity: dict | None = None,
    ) -> LaneState:
        """One transaction: ``STATE`` (create-only), the asset's ``LANE#`` directory row,
        and a check that the asset's core exists and is not deleted. A lane that already
        exists is returned as it is (the create-only put fails, nothing else changes)."""
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        state = {
            "PK": pk,
            "SK": keys.sk_lane_state(),
            "entity_type": "lane_state",
            "tenant_id": tenant_id,
            "asset_id": asset_id,
            "namespace": namespace,
            "latest": 0,
            "chunk_ms": chunk_ms,
            "origin_ns": origin_ns,
            "head_ms": 0,
            "max_span_ms": 0,
            "production_count": 0,
            "pending_count": 0,
            "erasure_epoch": 0,
            "granularity": _coerce(granularity) if granularity else None,
            "created_at": now,
        }
        directory = self._directory_item(tenant_id, asset_id, namespace, state)
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": self._marshal(state),
                            "ConditionExpression": "attribute_not_exists(PK)",
                        }
                    },
                    {"Put": {"TableName": self._table_name, "Item": self._marshal(directory)}},
                    {
                        "ConditionCheck": {
                            "TableName": self._table_name,
                            "Key": self._marshal(
                                {
                                    "PK": keys.asset_pk(tenant_id, asset_id),
                                    "SK": keys.sk_meta_core(),
                                }
                            ),
                            "ConditionExpression": (
                                "attribute_exists(PK) AND NOT (#st IN (:trashed, :purging))"
                            ),
                            "ExpressionAttributeNames": {"#st": "status"},
                            "ExpressionAttributeValues": {
                                ":trashed": {"S": "trashed"},
                                ":purging": {"S": "purging"},
                            },
                        }
                    },
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            codes = [r.get("Code") for r in reasons]
            if codes and codes[0] == "ConditionalCheckFailed":
                existing = self.get_state(tenant_id, asset_id, namespace)
                if existing is not None:
                    return existing
            if len(codes) > 2 and codes[2] == "ConditionalCheckFailed":
                raise LaneNotFound(f"asset {asset_id} does not exist or is deleted") from exc
            raise
        return LaneState.from_item(state)

    def _directory_item(self, tenant_id: str, asset_id: str, namespace: str, state: dict) -> dict:
        return {
            "PK": keys.asset_pk(tenant_id, asset_id),
            "SK": keys.sk_lane_directory(namespace),
            "entity_type": "lane_directory",
            "tenant_id": tenant_id,
            "namespace": namespace,
            "chunk_ms": state.get("chunk_ms"),
            "latest": state.get("latest", 0),
            "head_ms": state.get("head_ms", 0),
            "production_count": state.get("production_count", 0),
            "pending_count": state.get("pending_count", 0),
            "updated_at": state.get("updated_at") or state.get("created_at"),
        }

    def get_state(self, tenant_id: str, asset_id: str, namespace: str) -> LaneState | None:
        resp = self._table.get_item(
            Key={"PK": keys.lane_pk(tenant_id, asset_id, namespace), "SK": keys.sk_lane_state()},
            ConsistentRead=True,
        )
        item = resp.get("Item")
        return None if item is None else LaneState.from_item(item)

    def _require_state(self, tenant_id: str, asset_id: str, namespace: str) -> LaneState:
        state = self.get_state(tenant_id, asset_id, namespace)
        if state is None or state.purged_at:
            raise LaneNotFound(f"namespace {namespace!r} has no lane on asset {asset_id}")
        return state

    def list_lanes(self, tenant_id: str, asset_id: str) -> list[dict]:
        """The asset's ``LANE#`` directory rows (the alias map's unit): one small item per
        lane, never a lane's rows."""
        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(keys.asset_pk(tenant_id, asset_id))
            & Key("SK").begins_with(keys.sk_lane_directory_prefix()),
            ConsistentRead=True,
        )
        return [
            _plain({k: v for k, v in i.items() if k not in ("PK", "SK")})
            for i in resp.get("Items") or []
        ]

    def list_lane_states(self, tenant_id: str, asset_id: str) -> list[dict]:
        """The directory rows with each lane's live ``STATE`` merged in (one
        ``BatchGetItem`` for all of them): the alias map's and marker bars' read. The
        directory row is mirrored only on replaces; appends and pending changes move
        ``STATE`` alone, so counts come from there."""
        lanes = self.list_lanes(tenant_id, asset_id)
        if not lanes:
            return []
        keys_ = [
            {
                "PK": keys.lane_pk(tenant_id, asset_id, str(lane["namespace"])),
                "SK": keys.sk_lane_state(),
            }
            for lane in lanes
        ]
        states: dict[str, dict] = {}
        for i in range(0, len(keys_), 100):
            request = {self._table_name: {"Keys": keys_[i : i + 100], "ConsistentRead": True}}
            while request:
                resp = self._table.meta.client.batch_get_item(RequestItems=request)
                for item in resp.get("Responses", {}).get(self._table_name, []):
                    item = _plain(item)
                    states[str(item.get("namespace"))] = item
                request = resp.get("UnprocessedKeys") or {}
        return [{**lane, **states.get(str(lane["namespace"]), {})} for lane in lanes]

    def set_review_hold(
        self, tenant_id: str, asset_id: str, namespace: str, hold: dict, *, now: str
    ) -> None:
        """Put a review hold (``{review_id, version, held_at}``) on the lane's ``STATE``.

        Kept on ``STATE``, never on the ``LANE#`` directory row: the directory row is
        re-put on every replace and would drop it, while ``STATE`` is only updated after
        creation. The lane must exist, since the reviewed version is on it.
        """
        self._table.update_item(
            Key={"PK": keys.lane_pk(tenant_id, asset_id, namespace), "SK": keys.sk_lane_state()},
            UpdateExpression="SET review_hold = :h, updated_at = :now",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":h": _coerce(hold), ":now": now},
        )

    def clear_review_hold(
        self, tenant_id: str, asset_id: str, namespace: str, review_id: str
    ) -> None:
        """Remove the hold, only if it is still the one ``review_id`` placed."""
        try:
            self._table.update_item(
                Key={
                    "PK": keys.lane_pk(tenant_id, asset_id, namespace),
                    "SK": keys.sk_lane_state(),
                },
                UpdateExpression="REMOVE review_hold",
                ConditionExpression="review_hold.review_id = :r",
                ExpressionAttributeValues={":r": review_id},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    # ------------------------------------------------------------------ versions

    def _allocate(
        self, tenant_id: str, asset_id: str, namespace: str, *, head_ms: int | None, now: str
    ) -> int:
        """``latest + 1``; moves ``head_ms`` forward only; refuses a purged lane."""
        update = "SET latest = latest + :one, updated_at = :now"
        values: dict = {":one": 1, ":now": now}
        if head_ms is not None:
            update += ", head_ms = if_not_exists(head_ms, :zero)"
            values[":zero"] = 0
        try:
            resp = self._table.update_item(
                Key={
                    "PK": keys.lane_pk(tenant_id, asset_id, namespace),
                    "SK": keys.sk_lane_state(),
                },
                UpdateExpression=update,
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(purged_at)",
                ExpressionAttributeValues=values,
                ReturnValues="UPDATED_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise LaneNotFound(
                    f"namespace {namespace!r} has no lane on asset {asset_id}"
                ) from exc
            raise
        n = int(resp["Attributes"]["latest"])
        if head_ms is not None:
            self._move_head(tenant_id, asset_id, namespace, head_ms)
        return n

    def _move_head(self, tenant_id: str, asset_id: str, namespace: str, head_ms: int) -> None:
        """``head_ms`` forward only — a separate conditional update, so a late window (or a
        promote of an older patch) can never pull it back."""
        try:
            self._table.update_item(
                Key={
                    "PK": keys.lane_pk(tenant_id, asset_id, namespace),
                    "SK": keys.sk_lane_state(),
                },
                UpdateExpression="SET head_ms = :h",
                ConditionExpression="head_ms < :h",
                ExpressionAttributeValues={":h": head_ms},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    # ------------------------------------------------------------------ chunks

    def read_chunks(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        chunks: range | list[int],
        *,
        consistent: bool,
    ) -> dict[int, Chunk]:
        """The production chunk items for ``chunks`` (a contiguous range: one Query), empty
        placeholders for chunks that have none. Parts of a ``whole`` lane are joined."""
        chunks = list(chunks)
        out: dict[int, Chunk] = {c: Chunk.empty(c) for c in chunks}
        if not chunks:
            return out
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        low, high = keys.sk_chunk(min(chunks)), keys.sk_chunk_part(max(chunks), 999)
        kwargs: dict = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").between(low, high),
            "ConsistentRead": consistent,
            "Limit": _RANGE_PAGE,
        }
        bases: dict[int, dict] = {}
        parts: dict[int, dict[int, dict]] = {}
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items") or []:
                c = keys.chunk_of_sk(item["SK"])
                if c not in out:
                    continue
                item = _plain(item)
                if keys.is_chunk_base_sk(item["SK"]):
                    bases[c] = item
                else:
                    parts.setdefault(c, {})[keys.part_of_sk(item["SK"])] = item
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        now = int(time.time())
        for c, base in bases.items():
            found = parts.get(c, {})
            declared = int(base.get("parts") or 0)
            missing = [i for i in range(1, declared + 1) if i not in found]
            if missing:
                purge_at = base.get("purge_at")
                if purge_at is not None and int(purge_at) <= now:
                    continue  # past retention and being removed: gone, not half a chunk
                raise LaneChunkIncomplete(
                    f"chunk {c} of namespace {namespace!r} names {declared} continuation "
                    f"item(s) and {missing} are missing"
                )
            rows = dict(base.get("rows") or {})
            for i in range(1, declared + 1):
                rows.update(found[i].get("rows") or {})
            out[c] = Chunk(
                index=c,
                rows=rows,
                rev=int(base.get("rev") or 0),
                ver=int(base.get("ver") or 0),
                purge_at=base.get("purge_at"),
                # every part stored, declared or a leftover, so a rewrite deletes them all
                parts=max([declared, *found]),
            )
        # A part whose base is gone (retention removed the base first) is not a chunk.
        return out

    def _chunk_images(
        self,
        pk: str,
        chunk: int,
        rows: dict[str, dict],
        *,
        rev: int,
        ver: int,
        created_ver: int,
        purge_at: int | None,
    ) -> list[dict]:
        """The items that hold chunk ``chunk`` with ``rows``: the base ``C#{c}`` first, then
        its continuation parts when the rows do not fit one item."""
        base: dict = {
            "PK": pk,
            "SK": keys.sk_chunk(chunk),
            "entity_type": "lane_chunk",
            "chunk": chunk,
            "rev": rev,
            "ver": ver,
            "created_ver": created_ver,
        }
        if purge_at is not None:
            base["purge_at"] = purge_at

        def part(i: int, held: dict[str, dict]) -> dict:
            item: dict = {
                "PK": pk,
                "SK": keys.sk_chunk_part(chunk, i),
                "entity_type": "lane_chunk_part",
                "chunk": chunk,
                "rows": held,
            }
            if purge_at is not None:
                item["purge_at"] = purge_at
            return item

        return _split_into_items(base, part, rows)

    def _history_images(self, pk: str, chunk: int, version: int, cur: Chunk) -> list[dict]:
        """The ``H#{c}#{n}`` image of ``cur`` (the chunk as it was before version
        ``version`` replaced rows in it), with its parts when the rows do not fit one item."""
        base: dict = {
            "PK": pk,
            "SK": keys.sk_history(chunk, version),
            "entity_type": "lane_history",
            "chunk": chunk,
            "replaced_by": version,
            "rev": cur.rev,
            "ver": cur.ver,
        }
        if cur.purge_at:
            base["purge_at"] = cur.purge_at

        def part(i: int, held: dict[str, dict]) -> dict:
            item: dict = {
                "PK": pk,
                "SK": keys.sk_history_part(chunk, version, i),
                "entity_type": "lane_history_part",
                "chunk": chunk,
                "rows": held,
            }
            if cur.purge_at:
                item["purge_at"] = cur.purge_at
            return item

        return _split_into_items(base, part, cur.rows)

    def _check_fits(self, pk: str, c: int, cur: Chunk, rows: dict[str, dict], latest: int) -> None:
        """Raise :class:`LaneTooLarge` when chunk ``c`` holding ``rows`` would not fit.

        Measured with a version number wider than any this write can take, so a chunk that
        fits here also fits when it is written under its real number."""
        probe = (latest + 1) * 1_000_000
        held = {
            sid: (
                cur.rows[sid]
                if sid in cur.rows and _same_content(cur.rows[sid], r)
                else self._row(r, ver=probe)
            )
            for sid, r in rows.items()
        }
        self._chunk_images(
            pk, c, held, rev=cur.rev + 1, ver=probe, created_ver=probe, purge_at=cur.purge_at
        )
        # a write past one transaction stages the whole chunk first (``_split_commit``)
        self._staging_images(pk, probe, c, held, _SPLIT_STAGE_FIELDS_PROBE, purge_at=cur.purge_at)

    def _delete_history(self, pk: str, chunk: int, version: int) -> None:
        """Delete the ``H#{chunk}#{version}`` image and its parts."""
        sk = keys.sk_history(chunk, version)
        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(pk) & Key("SK").between(sk, sk + "#P~"),
            ConsistentRead=True,
        )
        for item in resp.get("Items") or []:
            self._table.delete_item(Key={"PK": pk, "SK": item["SK"]})

    def _count_rows(self, pk: str, delta: int, now: str) -> dict:
        """The ``STATE`` update that moves ``production_count`` by ``delta`` rows. Every
        write that adds or removes production rows puts it in the SAME transaction as the
        chunk items it changes, so the count is the stored rows by construction: a write
        that fails part-way has counted exactly the chunks it stored."""
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": self._marshal({"PK": pk, "SK": keys.sk_lane_state()}),
                "UpdateExpression": (
                    "SET production_count = if_not_exists(production_count, :zero) + :delta, "
                    "updated_at = :now"
                ),
                "ConditionExpression": "attribute_not_exists(purged_at)",
                "ExpressionAttributeValues": {
                    ":zero": {"N": "0"},
                    ":delta": {"N": str(int(delta))},
                    ":now": {"S": now},
                },
            }
        }

    def _staging_images(
        self,
        pk: str,
        p: int,
        chunk: int,
        rows: dict[str, dict],
        fields: dict,
        *,
        purge_at: int | None,
    ) -> list[dict]:
        """The items that stage ``rows`` for chunk ``chunk`` of version ``p`` (a held write,
        an assembly or a split commit): ``P#{p}#{c}`` with ``fields``, then continuation
        parts ``#P{i}``, packed and capped like a chunk (:func:`_split_into_items`)."""
        base: dict = {
            "PK": pk,
            "SK": keys.sk_pending_rows(p, chunk),
            "entity_type": "lane_pending_rows",
            "pending": p,
            "chunk": chunk,
            **fields,
        }
        if purge_at is not None:
            base["purge_at"] = purge_at

        def part(i: int, held: dict[str, dict]) -> dict:
            item: dict = {
                "PK": pk,
                "SK": keys.sk_pending_rows_part(p, chunk, i),
                "entity_type": "lane_pending_rows_part",
                "pending": p,
                "chunk": chunk,
                "rows": held,
            }
            if purge_at is not None:
                item["purge_at"] = purge_at
            return item

        return _split_into_items(base, part, rows)

    def _write_staging(self, images: list[dict], *, stale: list[str] = ()) -> None:
        """Put one chunk's staging items and delete its leftover parts in ONE transaction,
        so a chunk is staged whole or not at all. One item with nothing to delete is a
        single put, which is already all or nothing."""
        pk = images[0]["PK"]
        if len(images) == 1 and not stale:
            self._table.put_item(Item=_coerce(images[0]))
            return
        self._ll_client.transact_write_items(
            TransactItems=[
                *(self._put(i) for i in images),
                *(
                    {
                        "Delete": {
                            "TableName": self._table_name,
                            "Key": self._marshal({"PK": pk, "SK": sk}),
                        }
                    }
                    for sk in stale
                ),
            ]
        )

    def _put(self, item: dict, *, condition: str | None = None, values: dict | None = None) -> dict:
        put: dict = {"TableName": self._table_name, "Item": self._marshal(item)}
        if condition:
            put["ConditionExpression"] = condition
        if values:
            put["ExpressionAttributeValues"] = values
        return {"Put": put}

    @staticmethod
    def _row(row: dict, *, ver: int) -> dict:
        return _coerce(
            {
                "start_ms": int(row["start_ms"]),
                "end_ms": int(row["end_ms"]),
                "payload": row.get("payload") or {},
                "ver": ver,
                "created_by": row.get("created_by"),
                "created_by_type": row.get("created_by_type"),
                "run_id": row.get("run_id"),
                "copied_from": row.get("copied_from"),
            }
        )

    # ------------------------------------------------------------------ write

    def write_range(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        rows: list[dict],
        *,
        start_ms: int,
        end_ms: int,
        author: dict,
        provenance: dict | None,
        now: str,
        kind: str = "replace",
        block_version: str | None = None,
    ) -> WriteResult:
        """Replace the rows that start in ``[start_ms, end_ms)`` with ``rows``.

        New time (the range starts at or past the lane's head and none of its chunks
        has rows) is an **append**: ``VA#n`` plus create-only chunk puts (or
        ``SET rows.#id`` into a head chunk other windows share), no history, no
        transaction. Otherwise a **replace**: one ``TransactWriteItems`` of the changed
        chunks (``rev`` as read, ``ver < n``) with their ``H#`` images, ``STATE``, ``V#n``
        and the directory row. Chunks whose rows come out identical are not written; a
        write that changes nothing allocates no version and answers ``changed=False``,
        except an empty write at or past the head, which is an empty append (version,
        ``VA#n`` range and head moved, no chunk) so a silent window counts as covered.

        Raises :class:`LaneConflict` when a chunk moved under the write (re-read and
        retry), :class:`LaneTransactionTooLarge` when more chunks changed than one
        transaction holds.
        """
        if end_ms <= start_ms:
            raise LaneTimeError("end_ms must be after start_ms")
        for row in rows:
            if not start_ms <= int(row["start_ms"]) < end_ms:
                raise LaneTimeError(
                    f"segment {row.get('segment_id')} starts outside the range it replaces"
                )
        state = self._require_state(tenant_id, asset_id, namespace)
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        touched = list(state.chunks_for(start_ms, end_ms))
        current = self.read_chunks(tenant_id, asset_id, namespace, touched, consistent=True)

        by_chunk: dict[int, dict[str, dict]] = {c: {} for c in touched}
        for row in rows:
            by_chunk[state.chunk_of(int(row["start_ms"]))][str(row["segment_id"])] = row
        after: dict[int, dict[str, dict]] = {}
        for c in touched:
            kept = {
                sid: r
                for sid, r in current[c].rows.items()
                if not start_ms <= int(r["start_ms"]) < end_ms
            }
            after[c] = {**kept, **by_chunk[c]}
        changed = [c for c in touched if not _rows_equal(current[c].rows, after[c])]
        # Refuse an oversize chunk before a version number is taken or anything is put:
        # an append writes its VA# record first, and a refusal after it would leave the
        # head covering rows that were never stored.
        for c in changed:
            self._check_fits(pk, c, current[c], after[c], state.latest)
        segment_ids = [str(r["segment_id"]) for r in rows]
        if not changed and not rows and kind == "replace" and start_ms >= state.head_ms:
            # A processed window that produced nothing (a silent last minute) is still
            # new time: record it as an empty append so the head covers it. A coverage
            # wait reads the head from the append history, and without this it would
            # stall one window short until its maximum. A redelivery of the same empty
            # window starts behind the moved head and falls through to the no-op below.
            return self._append(
                tenant_id,
                asset_id,
                namespace,
                state,
                pk,
                [],
                by_chunk,
                rows,
                start_ms=start_ms,
                end_ms=end_ms,
                author=author,
                provenance=provenance,
                block_version=block_version,
                now=now,
                max_span=state.max_span_ms,
            )
        if not changed:
            return WriteResult(
                version=state.latest,
                kind=kind,
                chunks=[],
                ranges=[],
                segment_count=len(rows),
                segment_ids=segment_ids,
                changed=False,
            )

        # New time: nothing stored starts inside the range and the range is at or past
        # the head. The chunks may exist (a 10 s window joining a 60 s chunk); the rows
        # are only added, so no history is owed.
        append = (
            kind == "replace"
            and start_ms >= state.head_ms
            and all(
                not any(start_ms <= int(r["start_ms"]) < end_ms for r in current[c].rows.values())
                for c in changed
            )
        )
        max_span = max([int(r["end_ms"]) - int(r["start_ms"]) for r in rows] + [state.max_span_ms])
        if append:
            return self._append(
                tenant_id,
                asset_id,
                namespace,
                state,
                pk,
                changed,
                by_chunk,
                rows,
                start_ms=start_ms,
                end_ms=end_ms,
                author=author,
                provenance=provenance,
                block_version=block_version,
                now=now,
                max_span=max_span,
            )
        return self._replace(
            tenant_id,
            asset_id,
            namespace,
            state,
            pk,
            changed,
            current,
            after,
            start_ms=start_ms,
            end_ms=end_ms,
            author=author,
            provenance=provenance,
            block_version=block_version,
            now=now,
            kind=kind,
            max_span=max_span,
            segment_ids=segment_ids,
        )

    def _append(
        self,
        tenant_id,
        asset_id,
        namespace,
        state: LaneState,
        pk,
        changed,
        new_by_chunk,
        rows,
        *,
        start_ms,
        end_ms,
        author,
        provenance,
        now,
        max_span,
        block_version=None,
    ) -> WriteResult:
        # The number first (every chunk carries it), the record and the head LAST: a write
        # that fails part-way leaves no VA# claiming its range and no head covering rows it
        # never stored, and each chunk it did store counted itself (``_count_rows``).
        n = self._allocate(tenant_id, asset_id, namespace, head_ms=None, now=now)
        for c in changed:
            new_rows = {sid: self._row(r, ver=n) for sid, r in new_by_chunk[c].items()}
            if not new_rows:
                continue
            base, *parts = self._chunk_images(
                pk, c, new_rows, rev=1, ver=n, created_ver=n, purge_at=None
            )
            client = self._ll_client
            try:
                client.transact_write_items(
                    TransactItems=[
                        self._put(base, condition="attribute_not_exists(PK)"),
                        *(self._put(p) for p in parts),
                        self._count_rows(pk, len(new_rows), now),
                    ]
                )
            except client.exceptions.TransactionCanceledException as exc:
                reasons = exc.response.get("CancellationReasons", []) or []
                if not reasons or reasons[0].get("Code") != "ConditionalCheckFailed":
                    raise
                if parts:
                    # rows this dense cannot be added to a chunk another writer created
                    # first; the caller re-reads and replaces it with a compare-and-swap
                    raise LaneConflict(
                        f"chunk {c} was created by another write first; retry",
                        [(chunk_start_ms(c, state.chunk_ms or 1), 0)],
                    ) from exc
                # another window of this chunk landed first (a 10 s lane): add our rows
                self._append_into(tenant_id, asset_id, namespace, pk, c, new_rows, n, state, now)
        self._table.put_item(
            Item=_coerce(
                {
                    "PK": pk,
                    "SK": keys.sk_append(n),
                    "entity_type": "lane_append",
                    "version": n,
                    "kind": "append",
                    "span": changed,
                    "range": [start_ms, end_ms],
                    "author": author,
                    "provenance": provenance,
                    **_block_version_attr(block_version),
                    "segment_count": len(rows),
                    "created_at": now,
                }
            )
        )
        self._move_head(tenant_id, asset_id, namespace, end_ms)
        self._raise_max_span(pk, max_span, now)
        return WriteResult(
            version=n,
            kind="append",
            chunks=changed,
            ranges=[(start_ms, end_ms)],
            segment_count=len(rows),
            segment_ids=[str(r["segment_id"]) for r in rows],
        )

    def _append_into(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        pk: str,
        chunk: int,
        new_rows: dict[str, dict],
        n: int,
        state: LaneState,
        now: str,
    ) -> None:
        """Add an append's rows to a chunk another append created. While the chunk is one
        item with room, ``SET rows.#id`` per row; otherwise the chunk is put again whole,
        continued in parts, with a compare-and-swap on its ``rev``. An append owes no
        history, so none is written."""
        cur = self.read_chunks(tenant_id, asset_id, namespace, [chunk], consistent=True)[chunk]
        if set(new_rows) <= set(cur.rows):
            return  # a redelivered window
        merged = {**cur.rows, **new_rows}
        base, *parts = self._chunk_images(
            pk,
            chunk,
            merged,
            rev=cur.rev + 1,
            ver=n,
            created_ver=cur.ver,
            purge_at=cur.purge_at,
        )
        added = len(merged) - len(cur.rows)
        if not parts and not cur.parts:
            self._add_rows(pk, chunk, new_rows, n, state, added=added, now=now)
            return
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    self._put(
                        base,
                        condition="rev = :rev AND ver < :n",
                        values={":rev": {"N": str(cur.rev)}, ":n": {"N": str(n)}},
                    ),
                    *(self._put(p) for p in parts),
                    *(
                        {
                            "Delete": {
                                "TableName": self._table_name,
                                "Key": self._marshal(
                                    {"PK": pk, "SK": keys.sk_chunk_part(chunk, i)}
                                ),
                            }
                        }
                        for i in range(len(parts) + 1, cur.parts + 1)
                    ),
                    self._count_rows(pk, added, now),
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            raise LaneConflict(
                f"chunk {chunk} received a later version before this append; retry",
                [(chunk_start_ms(chunk, state.chunk_ms or 1), 0)],
            ) from exc

    def _add_rows(
        self,
        pk: str,
        chunk: int,
        new_rows: dict[str, dict],
        n: int,
        state: LaneState,
        *,
        added: int,
        now: str,
    ) -> None:
        """``SET rows.#id = :row`` for each row, into a chunk another append created;
        conditioned on ``ver < n`` (a chunk's versions only grow) and on the first row
        being absent (a redelivered window is a no-op). The rows are counted in the same
        transaction."""
        names = {f"#r{i}": sid for i, sid in enumerate(new_rows)}
        values = {f":r{i}": row for i, row in enumerate(new_rows.values())}
        sets = ", ".join(f"#rows.{k} = {v}" for k, v in zip(names, values, strict=True))
        first = next(iter(names))
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    {
                        "Update": {
                            "TableName": self._table_name,
                            "Key": self._marshal({"PK": pk, "SK": keys.sk_chunk(chunk)}),
                            "UpdateExpression": f"SET {sets}, ver = :n, rev = rev + :one",
                            "ConditionExpression": (
                                f"ver < :n AND attribute_not_exists(#rows.{first})"
                            ),
                            "ExpressionAttributeNames": {**names, "#rows": "rows"},
                            "ExpressionAttributeValues": self._marshal(
                                {**_coerce(values), ":n": n, ":one": 1}
                            ),
                        }
                    },
                    self._count_rows(pk, added, now),
                ]
            )
        except client.exceptions.TransactionCanceledException as exc:
            raise LaneConflict(
                f"chunk {chunk} received a later version before this append; retry",
                [(chunk_start_ms(chunk, state.chunk_ms or 1), 0)],
            ) from exc

    def _raise_max_span(self, pk: str, max_span: int, now: str) -> None:
        """``max_span_ms`` forward only (a range read reaches back by it). A concurrent
        write that already raised it further is not an error."""
        try:
            self._table.update_item(
                Key={"PK": pk, "SK": keys.sk_lane_state()},
                UpdateExpression="SET max_span_ms = :span, updated_at = :now",
                ConditionExpression="attribute_not_exists(max_span_ms) OR max_span_ms < :span",
                ExpressionAttributeValues={":span": max_span, ":now": now},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise

    def _replace(
        self,
        tenant_id,
        asset_id,
        namespace,
        state: LaneState,
        pk,
        changed,
        current,
        after,
        *,
        start_ms,
        end_ms,
        author,
        provenance,
        now,
        kind,
        max_span,
        segment_ids,
        block_version=None,
    ) -> WriteResult:
        n = self._allocate(tenant_id, asset_id, namespace, head_ms=end_ms, now=now)
        items: list[dict] = []
        widths: dict[int, int] = {}
        total_bytes = 0
        before_count = after_count = 0
        new_rows_by_chunk: dict[int, dict[str, dict]] = {}
        for c in changed:
            cur = current[c]
            new_rows = {
                sid: (
                    cur.rows[sid]
                    if sid in cur.rows and _same_content(cur.rows[sid], r)
                    else self._row(r, ver=n)
                )
                for sid, r in after[c].items()
            }
            new_rows_by_chunk[c] = new_rows
            before_count += len(cur.rows)
            after_count += len(new_rows)
            puts, nbytes = self._chunk_puts(pk, c, cur, new_rows, n)
            widths[c] = len(puts)
            items.extend(puts)
            total_bytes += nbytes
        delta = after_count - before_count
        if (
            len(items) + _CONTROL_ITEMS > _TRANSACTION_ITEMS
            or total_bytes > lane_time.TRANSACTION_BYTES
        ):
            # Past one transaction: stage every chunk, then apply a transaction at a time
            # . Readers may see a mix of old and new chunks while
            # the version applies — the stated trade-off for a very large re-run.
            return self._split_commit(
                tenant_id,
                asset_id,
                namespace,
                state,
                pk,
                n,
                changed,
                current,
                new_rows_by_chunk,
                start_ms=start_ms,
                end_ms=end_ms,
                author=author,
                provenance=provenance,
                block_version=block_version,
                now=now,
                kind=kind,
                max_span=max_span,
                segment_ids=segment_ids,
            )
        version_item = {
            "PK": pk,
            "SK": keys.sk_version(n),
            "entity_type": "lane_version",
            "version": n,
            "kind": kind,
            "outcome": "production",
            "span": changed,
            "range": [start_ms, end_ms],
            "bases": {str(c): current[c].rev for c in changed},
            "author": author,
            "provenance": provenance,
            **_block_version_attr(block_version),
            "segment_count": len(segment_ids),
            "created_at": now,
            "committed_at": now,
        }
        items.append({"Put": {"TableName": self._table_name, "Item": self._marshal(version_item)}})
        items.append(
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": self._marshal({"PK": pk, "SK": keys.sk_lane_state()}),
                    "UpdateExpression": (
                        "SET production_count = if_not_exists(production_count, :zero) + :delta, "
                        "max_span_ms = :span, updated_at = :now"
                    ),
                    "ConditionExpression": "attribute_not_exists(purged_at)",
                    "ExpressionAttributeValues": {
                        ":zero": {"N": "0"},
                        ":delta": {"N": str(delta)},
                        ":span": {"N": str(max_span)},
                        ":now": {"S": now},
                    },
                }
            }
        )
        items.append(
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": self._marshal(
                        {
                            "PK": keys.asset_pk(tenant_id, asset_id),
                            "SK": keys.sk_lane_directory(namespace),
                        }
                    ),
                    "UpdateExpression": "SET latest = :n, updated_at = :now, head_ms = if_not_exists(head_ms, :zero)",
                    "ExpressionAttributeValues": {
                        ":n": {"N": str(n)},
                        ":now": {"S": now},
                        ":zero": {"N": "0"},
                    },
                }
            }
        )
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=items)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            failed = [i for i, r in enumerate(reasons) if r.get("Code") == "ConditionalCheckFailed"]
            chunk_ms = state.chunk_ms or 1
            ranges = []
            for i in failed:
                c_index = self._chunk_at_transaction_index(i, changed, widths)
                if c_index is not None:
                    ranges.append(
                        (chunk_start_ms(c_index, chunk_ms), chunk_start_ms(c_index + 1, chunk_ms))
                    )
            raise LaneConflict(
                f"{len(ranges) or len(failed)} chunk(s) changed under this write; re-read and retry",
                ranges,
            ) from exc
        return WriteResult(
            version=n,
            kind=kind,
            chunks=changed,
            ranges=[(start_ms, end_ms)],
            segment_count=len(segment_ids),
            segment_ids=segment_ids,
        )

    @staticmethod
    def _chunk_at_transaction_index(
        i: int, changed: list[int], widths: dict[int, int]
    ) -> int | None:
        """The chunk whose items hold transaction index ``i``; ``widths`` is how many
        transaction items each changed chunk put (the chunks come first, in order)."""
        pos = 0
        for c in changed:
            if pos <= i < pos + widths[c]:
                return c
            pos += widths[c]
        return None

    def _chunk_puts(
        self, pk: str, c: int, cur: Chunk, new_rows: dict[str, dict], n: int
    ) -> tuple[list[dict], int]:
        """The transaction items that replace chunk ``c`` under version ``n``: the new
        chunk image conditioned on ``rev`` as read and ``ver < n``, plus its ``H#`` image
        when the chunk existed (a create-only put otherwise), then the continuation parts
        of each image and a delete for every part the old chunk had and the new one does
        not. The base image is always first. Answers the items and the bytes they weigh
        against the transaction's budget."""
        base, *parts = self._chunk_images(
            pk,
            c,
            new_rows,
            rev=cur.rev + 1,
            ver=n,
            created_ver=cur.ver if cur.exists else n,
            purge_at=cur.purge_at,
        )
        if not cur.exists:
            puts = [
                self._put(base, condition="attribute_not_exists(PK)"),
                *(self._put(p) for p in parts),
            ]
            return puts, sum(_item_bytes(i) for i in [base, *parts])
        history, *history_parts = self._history_images(pk, c, n, cur)
        puts = [
            self._put(
                base,
                condition="rev = :rev AND ver < :n",
                values={":rev": {"N": str(cur.rev)}, ":n": {"N": str(n)}},
            ),
            self._put(history),
            *(self._put(p) for p in [*parts, *history_parts]),
            *(
                {
                    "Delete": {
                        "TableName": self._table_name,
                        "Key": self._marshal({"PK": pk, "SK": keys.sk_chunk_part(c, i)}),
                    }
                }
                for i in range(len(parts) + 1, cur.parts + 1)
            ),
        ]
        written = [base, history, *parts, *history_parts]
        return puts, sum(_item_bytes(i) for i in written)

    # ------------------------------------------------------------------ read

    def read_range(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        start_ms: int,
        end_ms: int,
        *,
        version: int | None = None,
        consistent: bool = False,
        now_ms: int | None = None,
    ) -> RangeRead:
        """Rows whose ``[start, end)`` meets ``[start_ms, end_ms)``, in start order, at
        production or at ``version``. Reads the chunks of the range plus the one before
        (rows shorter than a chunk that reach in); a longer ``max_span_ms`` widens that
        by as many chunks as it needs. Items past their ``purge_at`` are dropped."""
        state = self._require_state(tenant_id, asset_id, namespace)
        if state.chunk_ms is None:
            chunks: range | list[int] = range(0, 1)
        else:
            first = state.chunk_of(start_ms)
            back = max(1, -(-state.max_span_ms // state.chunk_ms)) if state.max_span_ms else 1
            last = state.chunk_of(max(start_ms, end_ms - 1))
            chunks = range(max(0, first - back), last + 1)
        current = self.read_chunks(tenant_id, asset_id, namespace, chunks, consistent=consistent)
        out: list[dict] = []
        revs: dict[int, int] = {}
        for c in chunks:
            chunk = current[c]
            if not chunk.exists:
                continue
            if (
                now_ms is not None
                and chunk.purge_at is not None
                and int(chunk.purge_at) * 1000 <= now_ms
            ):
                continue  # past its retention: gone to the reader before TTL deletes it
            rows = chunk.rows
            if version is not None and chunk.ver > version:
                rows = self._rows_at_version(tenant_id, asset_id, namespace, c, version, chunk)
            revs[c] = chunk.rev
            for sid, row in rows.items():
                s, e = int(row["start_ms"]), int(row["end_ms"])
                if s < end_ms and e > start_ms:
                    out.append({"segment_id": sid, **row, "digest": row_digest(row), "chunk": c})
        out.sort(key=lambda r: (int(r["start_ms"]), r["segment_id"]))
        return RangeRead(rows=out, chunk_revs=revs, version=version)

    def _rows_at_version(
        self, tenant_id, asset_id, namespace, chunk: int, version: int, current: Chunk
    ) -> dict:
        """The chunk's rows as of ``version``: the newest ``H#`` image written by a version
        above ``version`` (if any replaced rows since) with rows of a later ``ver`` left
        out — appends write no history, their rows are told apart by ``ver``."""
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        resp = self._table.query(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").between(
                keys.sk_history(chunk, version + 1), keys.sk_history_prefix(chunk) + "~"
            ),
            Limit=1,
            ConsistentRead=True,
        )
        items = resp.get("Items") or []
        rows = (
            _history_image_rows(self, pk, chunk, int(items[0]["replaced_by"]))
            if items
            else dict(current.rows)
        )
        return {sid: r for sid, r in rows.items() if int(r.get("ver") or 0) <= version}

    def list_versions(
        self,
        tenant_id: str,
        asset_id: str,
        namespace: str,
        *,
        limit: int = 50,
        cursor: str | None = None,
        appends: bool = False,
    ) -> tuple[list[dict], str | None]:
        """``V#`` records newest first (``appends=True``: ``VA#`` records instead), paged."""
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        prefix = keys.sk_append_prefix() if appends else keys.sk_version_prefix()
        kwargs: dict = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(prefix),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        if cursor:
            kwargs["ExclusiveStartKey"] = json.loads(cursor)
        resp = self._table.query(**kwargs)
        rows = [
            _plain({k: v for k, v in i.items() if k not in ("PK", "SK")})
            for i in resp.get("Items") or []
        ]
        lek = resp.get("LastEvaluatedKey")
        return rows, (json.dumps(_plain(lek), sort_keys=True) if lek else None)

    def get_version(
        self, tenant_id: str, asset_id: str, namespace: str, version: int
    ) -> dict | None:
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        for sk in (keys.sk_version(version), keys.sk_append(version)):
            item = self._table.get_item(Key={"PK": pk, "SK": sk}, ConsistentRead=True).get("Item")
            if item:
                return _plain({k: v for k, v in item.items() if k not in ("PK", "SK")})
        return None


__all__ = [
    "Chunk",
    "LaneConflict",
    "LaneNotFound",
    "LaneRepository",
    "LaneState",
    "LaneChunkIncomplete",
    "LaneTooLarge",
    "LaneTransactionTooLarge",
    "RangeRead",
    "WriteResult",
    "row_digest",
]


# ---------------------------------------------------------------------------
# Pending versions: held (gated) writes, open assemblies, promote and reject
# ---------------------------------------------------------------------------


def _block_version_attr(block_version: str | None) -> dict:
    """The version stamp as a row attribute: the full ``MAJOR.MINOR.PATCH`` of the block
    artifact the rows were checked against, beside ``author`` and ``provenance`` and absent on
    a row written without one."""
    return {"block_version": block_version} if block_version else {}


def _subrange_digest(rows: dict[str, dict], start_ms: int, end_ms: int) -> str:
    """A digest of the rows of a chunk that start in ``[start_ms, end_ms)``: what a
    staged patch is based on, and what promote re-checks."""
    parts = sorted(
        f"{sid}:{row_digest(r)}"
        for sid, r in rows.items()
        if start_ms <= int(r["start_ms"]) < end_ms
    )
    return hashlib.sha256("|".join(parts).encode()).hexdigest()[:16]


class PendingConflict(LaneConflict):
    """The rows a pending version was built on changed since; names the ranges."""


class NotPending(Exception):
    """The version is not held or open (``SEGMENT_VERSION_NOT_PENDING``)."""


class AssemblyExpired(Exception):
    """An open assembly outlived :data:`ASSEMBLY_TTL_SECONDS`: its staged rows are gone
    (or going) by TTL, so a further call or a commit answers ``410 ASSEMBLY_EXPIRED``."""


#: How long an open assembly (``commit=false``) may stay open before its staged rows
#: expire. A writer that never closes must not pin chunks of a live lane forever.
ASSEMBLY_TTL_SECONDS = 86_400


def _stage_pending(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    rows: list[dict],
    *,
    start_ms: int,
    end_ms: int,
    author: dict,
    provenance: dict | None,
    now: str,
    kind: str = "edit",
    outcome: str = "pending",
    pending: int | None = None,
    block_version: str | None = None,
) -> int:
    """Stage ``rows`` as a pending version over ``[start_ms, end_ms)``: ``P#{p}#{c}`` per
    touched chunk (the sub-range, its base digest and the chunk's ``rev`` as read),
    ``PENDING#{p}`` and ``V#{p}`` with ``outcome`` (``pending`` = held by the gate, ``open``
    = an assembly still being written). ``pending`` continues an open assembly: later
    calls merge their rows into its ``P#`` items. Production is untouched. Answers ``p``."""
    if end_ms <= start_ms:
        raise LaneTimeError("end_ms must be after start_ms")
    state = self._require_state(tenant_id, asset_id, namespace)
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    touched = list(state.chunks_for(start_ms, end_ms))
    current = self.read_chunks(tenant_id, asset_id, namespace, touched, consistent=True)
    # An open assembly expires: its staged rows carry a TTL (`purge_at`, the table's TTL
    # attribute) and its records the same instant as `expires_at`, so a writer that never
    # closes does not pin a live lane's chunks forever (`410 ASSEMBLY_EXPIRED`).
    expires_at = int(time.time()) + ASSEMBLY_TTL_SECONDS if outcome == "open" else None
    publish: list[dict] = []
    if pending is None:
        # Refuse staging that would not fit before a number is taken (see write_range).
        for c in touched:
            probe_rows = {
                str(r["segment_id"]): self._row(r, ver=(state.latest + 1) * 1_000_000)
                for r in rows
                if state.chunk_of(int(r["start_ms"])) == c
            }
            self._staging_images(pk, 0, c, probe_rows, _HELD_STAGE_FIELDS_PROBE, purge_at=10**12)
        # The number now, the version LAST: its rows are staged first, then the version,
        # its pending pointer and pending_count land in one transaction. A stage that fails
        # part-way leaves no pending version (nothing to review or promote, no count).
        p = self._allocate(tenant_id, asset_id, namespace, head_ms=None, now=now)
        publish = [
            self._put(
                {
                    "PK": pk,
                    "SK": keys.sk_pending(p),
                    "entity_type": "lane_pending",
                    "version": p,
                    "kind": kind,
                    "outcome": outcome,
                    "author": author,
                    "created_at": now,
                    "expires_at": expires_at,
                }
            ),
            self._put(
                {
                    "PK": pk,
                    "SK": keys.sk_version(p),
                    "entity_type": "lane_version",
                    "version": p,
                    "kind": kind,
                    "outcome": outcome,
                    "span": touched,
                    "range": [start_ms, end_ms],
                    # rows staged so far — the pending list shows it; promote replaces it
                    # with the rows actually applied
                    "segment_count": len(rows),
                    "author": author,
                    "provenance": provenance,
                    **_block_version_attr(block_version),
                    "created_at": now,
                    "expires_at": expires_at,
                }
            ),
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": self._marshal({"PK": pk, "SK": keys.sk_lane_state()}),
                    "UpdateExpression": (
                        "SET pending_count = if_not_exists(pending_count, :zero) + :one"
                    ),
                    "ConditionExpression": "attribute_not_exists(purged_at)",
                    "ExpressionAttributeValues": {":zero": {"N": "0"}, ":one": {"N": "1"}},
                }
            },
        ]
    else:
        p = pending
        existing = self.get_version(tenant_id, asset_id, namespace, p)
        if existing is None or existing.get("outcome") not in ("open", "pending"):
            raise NotPending(f"version {p} of namespace {namespace!r} is not open")
        expires_at = existing.get("expires_at")
        if expires_at is not None and int(expires_at) <= int(time.time()):
            raise AssemblyExpired(
                f"assembly {p} of namespace {namespace!r} expired; start a new one"
            )
    by_chunk: dict[int, dict[str, dict]] = {c: {} for c in touched}
    for row in rows:
        by_chunk[state.chunk_of(int(row["start_ms"]))][str(row["segment_id"])] = row
    newly_staged = 0
    for c in touched:
        staged = {sid: self._row(r, ver=p) for sid, r in by_chunk[c].items()}
        from_ms, to_ms, stale = start_ms, end_ms, []
        if pending is not None:
            # an assembly's later call: merge rows into the chunk's staged rows, widening
            # their sub-range (and re-basing the digest on the current rows of the widened
            # range) so the commit replaces everything the assembly wrote in the chunk
            if not staged:
                continue  # this call has no rows for the chunk; an earlier one may have
            existing = _staged_chunk(self, pk, p, c)
            if existing is not None:
                newly_staged += len(set(staged) - set(existing["rows"]))
                from_ms = min(int(existing["from_ms"]), start_ms)
                to_ms = max(int(existing["to_ms"]), end_ms)
                staged = {**existing["rows"], **staged}
                stale = existing["item_sks"]
            else:
                newly_staged += len(staged)
        images = self._staging_images(
            pk,
            p,
            c,
            staged,
            {
                "from_ms": from_ms,
                "to_ms": to_ms,
                "base_digest": _subrange_digest(current[c].rows, from_ms, to_ms),
                "rev": current[c].rev,
            },
            purge_at=expires_at,
        )
        written = {i["SK"] for i in images}
        self._write_staging(images, stale=[sk for sk in stale if sk not in written])
    if publish:
        self._ll_client.transact_write_items(TransactItems=publish)
    if pending is not None and newly_staged:
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_version(p)},
            UpdateExpression="ADD segment_count :n",
            ExpressionAttributeValues={":n": newly_staged},
        )
    return p


def _pending_rows(self: LaneRepository, pk: str, p: int) -> list[dict]:
    """Version ``p``'s staged chunks, each its base item with every part's rows joined
    and ``item_sks`` naming all of its items (for deletes and TTL changes)."""
    return _read_staging(self, pk, keys.sk_pending_rows_prefix(p))


def _staged_chunk(self: LaneRepository, pk: str, p: int, chunk: int) -> dict | None:
    """One staged chunk of version ``p``, joined, or ``None``."""
    found = _read_staging(self, pk, keys.sk_pending_rows(p, chunk))
    return found[0] if found else None


def _read_staging(self: LaneRepository, pk: str, prefix: str) -> list[dict]:
    kwargs: dict = {
        "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(prefix),
        "ConsistentRead": True,
    }
    bases: dict[str, dict] = {}
    parts: dict[str, dict[int, dict]] = {}
    while True:
        resp = self._table.query(**kwargs)
        for item in resp.get("Items") or []:
            item = _plain(item)
            head, sep, tail = str(item["SK"]).rpartition("#P")
            if sep and tail.isdigit() and head.startswith("P#"):
                parts.setdefault(head, {})[int(tail)] = item
            else:
                bases[str(item["SK"])] = item
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    now = int(time.time())
    out: list[dict] = []
    for sk, base in sorted(bases.items()):
        found = parts.get(sk, {})
        declared = int(base.get("parts") or 0)
        missing = [i for i in range(1, declared + 1) if i not in found]
        if missing:
            purge_at = base.get("purge_at")
            if purge_at is not None and int(purge_at) <= now:
                continue  # an expiring assembly: gone, not half staged
            raise LaneChunkIncomplete(f"staged chunk {sk} is missing part(s) {missing}")
        rows = dict(base.get("rows") or {})
        for i in range(1, declared + 1):
            rows.update(found[i].get("rows") or {})
        out.append(
            {**base, "rows": rows, "item_sks": [sk, *(found[i]["SK"] for i in sorted(found))]}
        )
    return out


def _pending_range(
    self: LaneRepository, tenant_id: str, asset_id: str, namespace: str, pending: int
) -> tuple[int, int] | None:
    """The span a pending version's staged chunks cover: ``(min from_ms, max to_ms)``, or
    ``None`` when nothing is staged."""
    staged = _pending_rows(self, keys.lane_pk(tenant_id, asset_id, namespace), pending)
    if not staged:
        return None
    return min(int(s["from_ms"]) for s in staged), max(int(s["to_ms"]) for s in staged)


def _promote(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    pending: int,
    *,
    author: dict,
    now: str,
) -> WriteResult:
    """Apply a pending version. It keeps its number when nothing was allocated since;
    otherwise it takes a fresh ``n`` and ``V#{n} {kind: promote, pending: p}`` records
    the move. Per staged chunk the rows of the patch's sub-range must still match its
    base digest (:class:`PendingConflict` names the ranges that do not, nothing is
    written); other rows of the chunk may have changed freely."""
    self._require_state(tenant_id, asset_id, namespace)
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    record = self.get_version(tenant_id, asset_id, namespace, pending)
    if record is None or record.get("outcome") not in ("pending", "open"):
        raise NotPending(f"version {pending} of namespace {namespace!r} is not pending")
    staged = _pending_rows(self, pk, pending)
    chunks = [int(s["chunk"]) for s in staged]
    current = (
        self.read_chunks(tenant_id, asset_id, namespace, chunks, consistent=True) if chunks else {}
    )
    conflicts: list[tuple[int, int]] = []
    for s in staged:
        cur = current[int(s["chunk"])]
        if _subrange_digest(cur.rows, int(s["from_ms"]), int(s["to_ms"])) != s["base_digest"]:
            conflicts.append((int(s["from_ms"]), int(s["to_ms"])))
    if conflicts:
        raise PendingConflict(
            f"the rows version {pending} was built on changed since; nothing was written",
            sorted(set(conflicts)),
        )
    # Refuse an oversize chunk before a number is taken (see write_range).
    latest = self._require_state(tenant_id, asset_id, namespace).latest
    for s in staged:
        c = int(s["chunk"])
        cur = current[c]
        from_ms, to_ms = int(s["from_ms"]), int(s["to_ms"])
        kept = {sid: r for sid, r in cur.rows.items() if not from_ms <= int(r["start_ms"]) < to_ms}
        self._check_fits(pk, c, cur, {**kept, **(s.get("rows") or {})}, latest)
    # the number: keep p if nothing was allocated since, else a fresh one
    try:
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_lane_state()},
            UpdateExpression="SET updated_at = :now",
            ConditionExpression="latest = :p",
            ExpressionAttributeValues={":p": pending, ":now": now},
        )
        n = pending
    except ClientError as exc:
        if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
            raise
        n = self._allocate(tenant_id, asset_id, namespace, head_ms=None, now=now)
    items: list[dict] = []
    span: list[int] = []
    delta = 0
    for s in staged:
        c = int(s["chunk"])
        cur = current[c]
        from_ms, to_ms = int(s["from_ms"]), int(s["to_ms"])
        kept = {sid: r for sid, r in cur.rows.items() if not from_ms <= int(r["start_ms"]) < to_ms}
        new_rows = {**kept, **{sid: {**r, "ver": n} for sid, r in (s.get("rows") or {}).items()}}
        if _rows_equal(cur.rows, new_rows):
            continue
        span.append(c)
        delta += len(new_rows) - len(cur.rows)
        puts, _ = self._chunk_puts(pk, c, cur, new_rows, n)
        items.extend(puts)
    if (
        len(items) + 5 > _TRANSACTION_ITEMS
        or sum(len(json.dumps(i, separators=(",", ":"))) for i in items)
        > lane_time.TRANSACTION_BYTES
    ):
        raise LaneTransactionTooLarge(f"{len(span)} chunks changed; split the commit")
    outcome = "production" if n == pending else "promoted"
    items.append(
        {
            "Update": {
                "TableName": self._table_name,
                "Key": self._marshal({"PK": pk, "SK": keys.sk_version(pending)}),
                "UpdateExpression": "SET outcome = :o, applied_as = :n, committed_at = :now, promoted_by = :a",
                "ExpressionAttributeValues": {
                    ":o": {"S": outcome},
                    ":n": {"N": str(n)},
                    ":now": {"S": now},
                    ":a": self._marshal({"a": author})["a"],
                },
            }
        }
    )
    if n != pending:
        items.append(
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": self._marshal(
                        {
                            "PK": pk,
                            "SK": keys.sk_version(n),
                            "entity_type": "lane_version",
                            "version": n,
                            "kind": "promote",
                            "outcome": "production",
                            "pending": pending,
                            "span": span,
                            "range": record.get("range"),
                            "author": author,
                            "provenance": record.get("provenance"),
                            **_block_version_attr(record.get("block_version")),
                            "created_at": now,
                            "committed_at": now,
                        }
                    ),
                }
            }
        )
    items.append(
        {
            "Delete": {
                "TableName": self._table_name,
                "Key": self._marshal({"PK": pk, "SK": keys.sk_pending(pending)}),
            }
        }
    )
    items.append(
        {
            "Update": {
                "TableName": self._table_name,
                "Key": self._marshal({"PK": pk, "SK": keys.sk_lane_state()}),
                "UpdateExpression": (
                    "SET pending_count = pending_count - :one, production_count = "
                    "if_not_exists(production_count, :zero) + :delta, updated_at = :now"
                ),
                "ConditionExpression": "attribute_not_exists(purged_at)",
                "ExpressionAttributeValues": {
                    ":one": {"N": "1"},
                    ":zero": {"N": "0"},
                    ":delta": {"N": str(delta)},
                    ":now": {"S": now},
                },
            }
        }
    )
    items.append(
        {
            "Update": {
                "TableName": self._table_name,
                "Key": self._marshal(
                    {
                        "PK": keys.asset_pk(tenant_id, asset_id),
                        "SK": keys.sk_lane_directory(namespace),
                    }
                ),
                "UpdateExpression": "SET latest = :n, updated_at = :now",
                "ExpressionAttributeValues": {":n": {"N": str(n)}, ":now": {"S": now}},
            }
        }
    )
    client = self._ll_client
    try:
        client.transact_write_items(TransactItems=items)
    except client.exceptions.TransactionCanceledException as exc:
        raise LaneConflict(f"a chunk changed while promoting version {pending}; retry", []) from exc
    if staged:
        self._move_head(tenant_id, asset_id, namespace, max(int(s["to_ms"]) for s in staged))
    # the held patch's staged rows are no longer needed (an assembly's expire by TTL anyway)
    _delete_staging(self, pk, staged)
    rng = record.get("range") or [0, 0]
    return WriteResult(
        version=n,
        kind="promote",
        chunks=span,
        ranges=[(int(rng[0]), int(rng[1]))],
        segment_count=sum(len(s.get("rows") or {}) for s in staged),
        segment_ids=[sid for s in staged for sid in (s.get("rows") or {})],
        changed=bool(span),
    )


def _reject(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    pending: int,
    *,
    author: dict,
    now: str,
) -> None:
    """Drop a pending version: its staged rows and marker go, ``V#{p}`` is ``rejected``."""
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    record = self.get_version(tenant_id, asset_id, namespace, pending)
    if record is None or record.get("outcome") not in ("pending", "open"):
        raise NotPending(f"version {pending} of namespace {namespace!r} is not pending")
    staged = _pending_rows(self, pk, pending)
    self._table.update_item(
        Key={"PK": pk, "SK": keys.sk_version(pending)},
        UpdateExpression="SET outcome = :o, rejected_at = :now, rejected_by = :a",
        ConditionExpression="outcome IN (:p, :open)",
        ExpressionAttributeValues={
            ":o": "rejected",
            ":now": now,
            ":a": _coerce(author),
            ":p": "pending",
            ":open": "open",
        },
    )
    self._table.update_item(
        Key={"PK": pk, "SK": keys.sk_lane_state()},
        UpdateExpression="SET pending_count = pending_count - :one",
        ExpressionAttributeValues={":one": 1},
    )
    self._table.delete_item(Key={"PK": pk, "SK": keys.sk_pending(pending)})
    _delete_staging(self, pk, staged)


def _list_pending(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    *,
    limit: int = 50,
    cursor: str | None = None,
) -> tuple[list[dict], str | None]:
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    kwargs: dict = {
        "KeyConditionExpression": Key("PK").eq(pk)
        & Key("SK").begins_with(keys.sk_pending_prefix()),
        "ScanIndexForward": False,
        "Limit": limit,
    }
    if cursor:
        kwargs["ExclusiveStartKey"] = json.loads(cursor)
    resp = self._table.query(**kwargs)
    rows = [
        _plain({k: v for k, v in i.items() if k not in ("PK", "SK")})
        for i in resp.get("Items") or []
    ]
    # ``PENDING#`` is a thin index (who, when, kind); the version record ``V#`` holds the
    # rest — rows staged, range, provenance. One BatchGetItem per page merges them in,
    # so the pending list projects exactly like the history list.
    if rows:
        keys_ = [{"PK": pk, "SK": keys.sk_version(int(r["version"]))} for r in rows]
        records: dict[int, dict] = {}
        for i in range(0, len(keys_), 100):
            request = {self._table_name: {"Keys": keys_[i : i + 100], "ConsistentRead": True}}
            while request:
                got = self._table.meta.client.batch_get_item(RequestItems=request)
                for item in got.get("Responses", {}).get(self._table_name, []):
                    item = _plain({k: v for k, v in item.items() if k not in ("PK", "SK")})
                    records[int(item["version"])] = item
                request = got.get("UnprocessedKeys") or {}
        rows = [{**r, **records.get(int(r["version"]), {})} for r in rows]
    lek = resp.get("LastEvaluatedKey")
    return rows, (json.dumps(_plain(lek), sort_keys=True) if lek else None)


def _read_range_with_pending(
    self: LaneRepository,
    tenant_id,
    asset_id,
    namespace,
    start_ms,
    end_ms,
    *,
    pending: int,
    consistent: bool = True,
) -> RangeRead:
    """Production with pending version ``pending`` applied — the review view."""
    base = self.read_range(tenant_id, asset_id, namespace, start_ms, end_ms, consistent=consistent)
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    staged = _pending_rows(self, pk, pending)
    rows = {r["segment_id"]: r for r in base.rows}
    for s in staged:
        from_ms, to_ms = int(s["from_ms"]), int(s["to_ms"])
        for sid in [
            sid
            for sid, r in rows.items()
            if from_ms <= int(r["start_ms"]) < to_ms and int(r["chunk"]) == int(s["chunk"])
        ]:
            del rows[sid]
        for sid, r in (s.get("rows") or {}).items():
            if int(r["start_ms"]) < end_ms and int(r["end_ms"]) > start_ms:
                rows[sid] = {
                    "segment_id": sid,
                    **r,
                    "digest": row_digest(r),
                    "chunk": int(s["chunk"]),
                    "pending": pending,
                }
    out = sorted(rows.values(), key=lambda r: (int(r["start_ms"]), r["segment_id"]))
    return RangeRead(rows=out, chunk_revs=base.chunk_revs, version=None)


LaneRepository.stage_pending = _stage_pending  # type: ignore[attr-defined]
LaneRepository.promote = _promote  # type: ignore[attr-defined]
LaneRepository.pending_range = _pending_range  # type: ignore[attr-defined]
LaneRepository.reject = _reject  # type: ignore[attr-defined]
LaneRepository.list_pending = _list_pending  # type: ignore[attr-defined]
LaneRepository.read_range_with_pending = _read_range_with_pending  # type: ignore[attr-defined]

__all__ += ["ASSEMBLY_TTL_SECONDS", "AssemblyExpired", "NotPending", "PendingConflict"]


# ---------------------------------------------------------------------------
# Summaries (SUM#H per hour, SUM#D per day) and retention (purge_at)
# ---------------------------------------------------------------------------

from domain.lane_time import MS_PER_DAY, MS_PER_HOUR, day_index, hour_index  # noqa: E402


def _summarise_chunks(
    self: LaneRepository,
    pk: str,
    chunks: dict[int, Chunk],
    chunk_ms: int | None,
    *,
    retention_ms: int | None = None,
) -> None:
    """Set each written chunk's entry in its hour's ``SUM#H`` (``{rows, first_ms,
    last_end_ms, rev}``) and the hour's entry in its day's ``SUM#D``. Conditioned on the
    chunk's ``rev`` not having moved past what was written, so a retried or replayed write
    cannot set an older picture over a newer one. Overview reads (hours to months) read
    these instead of the chunks (``summary=hour|day``)."""
    if chunk_ms is None:
        return
    hours_touched: dict[int, tuple[int, int]] = {}
    for c, chunk in chunks.items():
        start = chunk_start_ms(c, chunk_ms)
        hour = hour_index(start)
        rows = chunk.rows
        entry = {
            "rows": len(rows),
            "first_ms": min((int(r["start_ms"]) for r in rows.values()), default=start),
            "last_end_ms": max((int(r["end_ms"]) for r in rows.values()), default=start),
            "rev": chunk.rev,
        }
        names = {"#e": "entries", "#c": str(c), "#hour": "hour"}
        values: dict = {":e": entry, ":rev": chunk.rev, ":one": 1, ":zero": 0, ":h": hour}
        update = "SET #e.#c = :e, hrev = if_not_exists(hrev, :zero) + :one, #hour = :h"
        if retention_ms is not None:
            values[":p"] = ((hour + 1) * MS_PER_HOUR + retention_ms) // 1000
            update += ", purge_at = :p"
        # the summary item and its map first (idempotent), then the entry
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_sum_hour(hour)},
            UpdateExpression="SET #e = if_not_exists(#e, :empty), entity_type = :t",
            ExpressionAttributeNames={"#e": "entries"},
            ExpressionAttributeValues={":empty": {}, ":t": "lane_summary_hour"},
        )
        try:
            self._table.update_item(
                Key={"PK": pk, "SK": keys.sk_sum_hour(hour)},
                UpdateExpression=update,
                ConditionExpression="attribute_not_exists(#e.#c) OR #e.#c.rev < :rev",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=_coerce(values),
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
        hours_touched[hour] = (hour, c)
    for hour in hours_touched:
        item = (
            self._table.get_item(
                Key={"PK": pk, "SK": keys.sk_sum_hour(hour)}, ConsistentRead=True
            ).get("Item")
            or {}
        )
        entries = _plain(item.get("entries") or {})
        if not entries:
            continue
        day = day_index(hour * MS_PER_HOUR)
        entry = {
            "rows": sum(int(e["rows"]) for e in entries.values()),
            "first_ms": min(int(e["first_ms"]) for e in entries.values()),
            "last_end_ms": max(int(e["last_end_ms"]) for e in entries.values()),
            "hrev": int(item.get("hrev") or 0),
        }
        values = {":e": entry, ":t": "lane_summary_day", ":d": day}
        update = "SET #e.#h = :e, entity_type = :t, #day = :d"
        if retention_ms is not None:
            values[":p"] = ((day + 1) * MS_PER_DAY + retention_ms) // 1000
            update += ", purge_at = :p"
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_sum_day(day)},
            UpdateExpression="SET #e = if_not_exists(#e, :empty)",
            ExpressionAttributeNames={"#e": "entries"},
            ExpressionAttributeValues={":empty": {}},
        )
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_sum_day(day)},
            UpdateExpression=update,
            ExpressionAttributeNames={"#e": "entries", "#h": str(hour), "#day": "day"},
            ExpressionAttributeValues=_coerce(values),
        )


def _read_summaries(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    start_ms: int,
    end_ms: int,
    *,
    level: str = "hour",
) -> list[dict]:
    """The ``SUM#H`` (``level="hour"``) or ``SUM#D`` items whose span meets the range, oldest
    first: ``{index, entries}`` — an overview reads these, never the chunks."""
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    if level == "day":
        low, high = (
            keys.sk_sum_day(day_index(start_ms)),
            keys.sk_sum_day(day_index(max(start_ms, end_ms - 1))),
        )
    else:
        low, high = (
            keys.sk_sum_hour(hour_index(start_ms)),
            keys.sk_sum_hour(hour_index(max(start_ms, end_ms - 1))),
        )
    out: list[dict] = []
    kwargs: dict = {"KeyConditionExpression": Key("PK").eq(pk) & Key("SK").between(low, high)}
    while True:
        resp = self._table.query(**kwargs)
        for item in resp.get("Items") or []:
            plain = _plain(item)
            out.append(
                {
                    "index": int(plain.get("day" if level == "day" else "hour") or 0),
                    "entries": plain.get("entries") or {},
                }
            )
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    return out


def _after_production_change(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    chunks: list[int],
    *,
    retention_ms: int | None = None,
) -> None:
    """Refresh the summaries of ``chunks`` and, with a finite retention, stamp their
    ``purge_at`` (chunk end + retention, epoch seconds). Called after every production
    change; each step is idempotent and safe to repeat."""
    state = self._require_state(tenant_id, asset_id, namespace)
    if not chunks:
        return
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    current = self.read_chunks(tenant_id, asset_id, namespace, list(chunks), consistent=True)
    present = {c: ch for c, ch in current.items() if ch.exists}
    if retention_ms is not None and state.chunk_ms is not None:
        for c in present:
            purge_at = (chunk_start_ms(c + 1, state.chunk_ms) + retention_ms) // 1000
            for sk in (
                keys.sk_chunk(c),
                *(keys.sk_chunk_part(c, i) for i in range(1, present[c].parts + 1)),
            ):
                self._table.update_item(
                    Key={"PK": pk, "SK": sk},
                    UpdateExpression="SET purge_at = :p",
                    ExpressionAttributeValues={":p": purge_at},
                )
            present[c].purge_at = purge_at
    _summarise_chunks(self, pk, present, state.chunk_ms, retention_ms=retention_ms)


LaneRepository.read_summaries = _read_summaries  # type: ignore[attr-defined]
LaneRepository.after_production_change = _after_production_change  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Revert, restore and erasure on the lane
# ---------------------------------------------------------------------------


class VersionNotApplied(Exception):
    """A revert named a version that never reached production (or does not exist)."""


def _history_rows(self: LaneRepository, pk: str, chunk: int, version: int) -> dict | None:
    """The ``H#{chunk}#{version}`` image's rows, or ``None`` when version created the chunk
    (an append writes no history)."""
    return _history_image_rows(self, pk, chunk, version)


def _history_image_rows(self: LaneRepository, pk: str, chunk: int, version: int) -> dict | None:
    """Every row of the ``H#{chunk}#{version}`` image, parts joined; ``None`` when absent."""
    sk = keys.sk_history(chunk, version)
    resp = self._table.query(
        KeyConditionExpression=Key("PK").eq(pk) & Key("SK").between(sk, sk + "#P~"),
        ConsistentRead=True,
    )
    found = {str(i["SK"]): _plain(i) for i in resp.get("Items") or []}
    base = found.get(sk)
    if base is None:
        return None
    rows: dict = dict(base.get("rows") or {})
    for i in range(1, int(base.get("parts") or 0) + 1):
        rows.update((found.get(keys.sk_history_part(chunk, version, i)) or {}).get("rows") or {})
    return rows


def _revert(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    version: int,
    *,
    author: dict,
    now: str,
) -> WriteResult:
    """A new version that puts back, in each chunk ``version`` changed, the rows its
    history image holds for the version's range (an append's rows are removed). Refused
    with :class:`LaneConflict` when a row in that range is newer than ``version``."""
    state = self._require_state(tenant_id, asset_id, namespace)
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    record = self.get_version(tenant_id, asset_id, namespace, version)
    if record is None or record.get("outcome") not in (None, "production"):
        raise VersionNotApplied(
            f"version {version} of namespace {namespace!r} is not in production"
        )
    span = [int(c) for c in record.get("span") or []]
    if record.get("range"):
        start_ms, end_ms = int(record["range"][0]), int(record["range"][1])
    elif span and state.chunk_ms is not None:
        start_ms = chunk_start_ms(span[0], state.chunk_ms)
        end_ms = chunk_start_ms(span[-1] + 1, state.chunk_ms)
    else:
        start_ms, end_ms = 0, max(state.head_ms, 1)
    current = self.read_range(
        tenant_id, asset_id, namespace, start_ms, end_ms, consistent=True
    ).rows
    in_range = [r for r in current if start_ms <= int(r["start_ms"]) < end_ms]
    newer = [
        (int(r["start_ms"]), int(r["end_ms"]))
        for r in in_range
        if int(r.get("ver") or 0) > version and int(r["chunk"]) in span
    ]
    if newer:
        raise LaneConflict(
            f"rows in the range version {version} wrote were changed by a later version",
            sorted(set(newer)),
        )
    rows: list[dict] = [r for r in in_range if int(r["chunk"]) not in span]
    for c in span:
        before = _history_rows(self, pk, c, version) or {}
        rows.extend(
            {"segment_id": sid, **r}
            for sid, r in before.items()
            if start_ms <= int(r["start_ms"]) < end_ms
        )
    return self.write_range(
        tenant_id,
        asset_id,
        namespace,
        rows,
        start_ms=start_ms,
        end_ms=end_ms,
        author=author,
        provenance={"reverts": version},
        now=now,
        kind="revert",
    )


def _redact_field(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    *,
    field: str,
    value: str,
    erasure_id: str,
    now: str,
) -> dict:
    """Clear ``payload[field]`` where it equals ``value`` in every ``C#``, ``H#`` and ``P#``
    item of the lane, stamping each touched item and bumping ``STATE.erasure_epoch``.

    The one whole-lane read on purpose (erasure is allowlisted) — erasure
    must reach every image of the row, and history is where a rollback would find it.
    """
    state = self._require_state(tenant_id, asset_id, namespace)
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    prefixes = (keys.sk_chunk_prefix(), "H#", "P#")
    items_examined = items_redacted = rows_redacted = 0
    per_item: list[dict] = []
    parts_touched: set[int] = set()
    kwargs: dict = {"KeyConditionExpression": Key("PK").eq(pk), "ConsistentRead": True}
    while True:
        resp = self._table.query(**kwargs)
        for item in resp.get("Items") or []:
            sk = str(item["SK"])
            if not sk.startswith(prefixes):
                continue
            items_examined += 1
            rows = _plain(item.get("rows") or {})
            redacted: dict[str, dict] = {}
            for sid, row in rows.items():
                payload = row.get("payload") or {}
                if str(payload.get(field)) == value and field in payload:
                    payload.pop(field, None)
                    row["payload"] = payload
                    row["redacted_at"] = now
                    row["erasure_id"] = erasure_id
                    redacted[sid] = row
            touched = len(redacted)
            if not touched:
                continue
            # Only the redacted rows are written back, a batch at a time: an item near the
            # size limit is never sent whole, and a row another write changed meanwhile in
            # an item of this lane is not overwritten by a stale copy of the map.
            ids = list(redacted)
            for at in range(0, len(ids), _REDACT_BATCH):
                batch_ids = ids[at : at + _REDACT_BATCH]
                names = {f"#r{i}": sid for i, sid in enumerate(batch_ids)}
                values = {f":r{i}": redacted[sid] for i, sid in enumerate(batch_ids)}
                sets = ", ".join(f"#rows.{k} = {v}" for k, v in zip(names, values, strict=True))
                self._table.update_item(
                    Key={"PK": pk, "SK": sk},
                    UpdateExpression=f"SET {sets}, redacted_at = :now, erasure_id = :e",
                    ExpressionAttributeNames={**names, "#rows": "rows"},
                    ExpressionAttributeValues=_coerce({**values, ":now": now, ":e": erasure_id}),
                )
            items_redacted += 1
            rows_redacted += touched
            per_item.append({"sk": sk, "rows": touched})
            if sk.startswith(keys.sk_chunk_prefix()) and not keys.is_chunk_base_sk(sk):
                parts_touched.add(keys.chunk_of_sk(sk))
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
    # The search projection reacts to a chunk's base item only, so a chunk redacted in a
    # continuation part has its base written too, and the chunk is projected again.
    for c in sorted(parts_touched):
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_chunk(c)},
            UpdateExpression="SET redacted_at = :now, erasure_id = :e",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues={":now": now, ":e": erasure_id},
        )
    if rows_redacted:
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_lane_state()},
            UpdateExpression="SET erasure_epoch = if_not_exists(erasure_epoch, :z) + :one, "
            "updated_at = :now",
            ExpressionAttributeValues={":z": 0, ":one": 1, ":now": now},
        )
    return {
        "items_examined": items_examined,
        "items_redacted": items_redacted,
        "rows_redacted": rows_redacted,
        "per_item": per_item,
        "erasure_epoch": state.erasure_epoch + (1 if rows_redacted else 0),
    }


LaneRepository.revert = _revert  # type: ignore[attr-defined]
LaneRepository.redact_field = _redact_field  # type: ignore[attr-defined]

__all__ += ["NotPending", "PendingConflict", "VersionNotApplied"]


def _hold_pending(
    self: LaneRepository, tenant_id: str, asset_id: str, namespace: str, pending: int, *, now: str
) -> None:
    """An open assembly whose commit the gate held: it stays staged as a pending version
    (``outcome`` ``open`` → ``pending``) for a reviewer to promote or reject."""
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    record = self.get_version(tenant_id, asset_id, namespace, pending)
    expires_at = (record or {}).get("expires_at")
    if expires_at is not None and int(expires_at) <= int(time.time()):
        raise AssemblyExpired(
            f"assembly {pending} of namespace {namespace!r} expired; start a new one"
        )
    for sk in (keys.sk_version(pending), keys.sk_pending(pending)):
        self._table.update_item(
            Key={"PK": pk, "SK": sk},
            UpdateExpression="SET outcome = :p, held_at = :now REMOVE expires_at",
            ConditionExpression="outcome = :open",
            ExpressionAttributeValues={":p": "pending", ":open": "open", ":now": now},
        )
    # A held version is kept for its reviewer: its staged rows no longer expire.
    for staged in _pending_rows(self, pk, pending):
        for sk in staged["item_sks"]:
            self._table.update_item(Key={"PK": pk, "SK": sk}, UpdateExpression="REMOVE purge_at")


LaneRepository.hold_pending = _hold_pending  # type: ignore[attr-defined]


def _purge_lanes(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    *,
    now: str,
    namespaces: list[str] | None = None,
) -> int:
    """Delete every lane of an asset. Per lane: mark ``STATE`` purged first —
    a write conditions on it, so a window racing the purge is refused, and the stream
    record withdraws the lane's search documents — then delete the lane's items. The
    ``LANE#`` directory rows go with the asset partition. Returns items deleted.

    The whole-lane Query is the allowlisted purge read. A second sweep 15
    minutes later (an SQS message delayed 900 s, ``lane_maintenance``) catches a chunk a
    straggling writer put back between the mark and the delete; it names the lanes in
    ``namespaces`` because the directory is gone by then.
    """
    deleted = 0
    if namespaces is None:
        namespaces = [
            str(lane.get("namespace") or "") for lane in self.list_lanes(tenant_id, asset_id)
        ]
    for namespace in namespaces:
        if not namespace:
            continue
        pk = keys.lane_pk(tenant_id, asset_id, namespace)
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_lane_state()},
            UpdateExpression="SET purged_at = if_not_exists(purged_at, :now), updated_at = :now",
            ExpressionAttributeValues={":now": now},
        )
        kwargs: dict = {
            "KeyConditionExpression": Key("PK").eq(pk),
            "ProjectionExpression": "PK, SK",
            "ConsistentRead": True,
        }
        with self._table.batch_writer() as batch:
            while True:
                resp = self._table.query(**kwargs)
                for item in resp.get("Items") or []:
                    if item["SK"] == keys.sk_lane_state():
                        continue  # the tombstone stays until the second sweep
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
                    deleted += 1
                lek = resp.get("LastEvaluatedKey")
                if not lek:
                    break
                kwargs["ExclusiveStartKey"] = lek
        # The tombstone expires by TTL a day later (the table's `purge_at` attribute).
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_lane_state()},
            UpdateExpression="SET purge_at = :ttl",
            ExpressionAttributeValues={":ttl": int(time.time()) + 86_400},
        )
    return deleted


LaneRepository.purge_lanes = _purge_lanes  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Split commits: a replace that does not fit one transaction.
#
# The version record ``V#n`` starts at ``outcome: applying`` with its chunk list; every
# chunk's new image is staged in ``P#{n}#{c}`` with the ``rev`` it was built on; the
# finisher is told about ``n``; then one transaction at a time applies a batch of chunks
# (chunk + ``H#`` images, conditioned on ``rev``) and appends them to ``V#n.applied``.
# The last batch sets ``outcome: production``, moves the counters and clears the stage.
# A crash leaves ``applying`` + ``applied``: the finisher resumes from there. A conflict
# in any batch rolls every applied chunk back from its ``H#{c}#{n}`` (conditioned on the
# chunk still being as ``n`` left it), ends the version ``conflicted`` naming the chunks,
# clears the stage and raises :class:`LaneConflict` so the caller retries on a fresh base.
# ---------------------------------------------------------------------------


#: Mirror of the ``lane_applying_stale_seconds`` deploy default (``infra/config/limits.py``),
#: used only when the environment variable is absent (tests, a local run).
DEFAULT_APPLYING_STALE_SECONDS = 1800
STALE_APPLYING_REASON = "the write stopped before it finished and was not recovered in time"


def _stale_seconds_from_env() -> int:
    return int(os.environ.get("LANE_APPLYING_STALE_SECONDS", str(DEFAULT_APPLYING_STALE_SECONDS)))


def is_stale_applying(
    record: dict | None, stale_seconds: int, *, now_s: float | None = None
) -> bool:
    """A version still ``applying`` whose write began more than ``stale_seconds`` ago. A record
    with no start time (never written by a split commit) is not stale."""
    if not record or record.get("outcome") != "applying":
        return False
    started = record.get("applying_at")
    if started is None:
        return False
    return (time.time() if now_s is None else now_s) - float(started) > stale_seconds


def present_version(record: dict, stale_seconds: int, *, now_s: float | None = None) -> dict:
    """What a reader is shown for ``record``: a stale ``applying`` reads as ``failed`` with the
    reason, so nothing reports a dead write as still running. Storage is untouched; the
    maintenance worker settles it for good."""
    if not is_stale_applying(record, stale_seconds, now_s=now_s):
        return record
    return {**record, "outcome": "failed", "failed_reason": STALE_APPLYING_REASON, "stale": True}


@dataclass(frozen=True)
class SplitCommitRef:
    """What the finisher needs to resume a split commit."""

    tenant_id: str
    asset_id: str
    namespace: str
    version: int


def _split_commit(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    state: LaneState,
    pk: str,
    n: int,
    changed: list[int],
    current: dict[int, Chunk],
    new_rows_by_chunk: dict[int, dict[str, dict]],
    *,
    start_ms: int,
    end_ms: int,
    author: dict,
    provenance: dict | None,
    now: str,
    kind: str,
    max_span: int,
    segment_ids: list[str],
    block_version: str | None = None,
) -> WriteResult:
    # The finisher is told BEFORE anything is written: a request that dies between the
    # version record and the message would otherwise leave an `applying` nobody looks at.
    # The message is delayed, and a finisher that arrives while the stage is still being
    # written waits (see ``_finish_split_commit``).
    if self._finisher is not None:
        self._finisher(SplitCommitRef(tenant_id, asset_id, namespace, n))
    self._table.put_item(
        Item=_coerce(
            {
                "PK": pk,
                "SK": keys.sk_version(n),
                "entity_type": "lane_version",
                "version": n,
                "kind": kind,
                "outcome": "applying",
                "applying_at": int(time.time()),
                "span": changed,
                "applied": [],
                "range": [start_ms, end_ms],
                "bases": {str(c): current[c].rev for c in changed},
                "author": author,
                "provenance": provenance,
                **_block_version_attr(block_version),
                "segment_count": len(segment_ids),
                "max_span_ms": max_span,
                "created_at": now,
            }
        )
    )
    # Each chunk's staging lands in its own transaction, base and parts together.
    for c in changed:
        cur = current[c]
        self._write_staging(
            self._staging_images(
                pk,
                n,
                c,
                new_rows_by_chunk[c],
                {"rev": cur.rev, "exists": cur.exists},
                purge_at=None,
            )
        )
    self._apply_split(tenant_id, asset_id, namespace, pk, n, state, now=now)
    return WriteResult(
        version=n,
        kind=kind,
        chunks=changed,
        ranges=[(start_ms, end_ms)],
        segment_count=len(segment_ids),
        segment_ids=segment_ids,
    )


def _apply_split(
    self: LaneRepository,
    tenant_id: str,
    asset_id: str,
    namespace: str,
    pk: str,
    n: int,
    state: LaneState,
    *,
    now: str,
) -> None:
    record = self.get_version(tenant_id, asset_id, namespace, n)
    if record is None or record.get("outcome") != "applying":
        return
    applied = {int(c) for c in record.get("applied") or []}
    staged = {
        int(i["chunk"]): i for i in _pending_rows(self, pk, n) if int(i["chunk"]) not in applied
    }
    remaining = sorted(staged)
    chunk_ms = state.chunk_ms or 1
    while remaining:
        # one Query between the first and last chunk still to apply (bounded: the version's
        # own span), consistent so the rev check is against what is there now
        current = self.read_chunks(tenant_id, asset_id, namespace, remaining, consistent=True)
        batch: list[int] = []
        items: list[dict] = []
        widths: dict[int, int] = {}
        nbytes = 0
        batch_delta = 0
        for c in remaining:
            cur = current[c]
            if cur.rev != int(staged[c]["rev"]):
                # moved since it was staged: a conflict before any write of this batch
                _rollback_split(self, pk, n, record, now=now)
                raise LaneConflict(
                    f"chunk {c} changed while version {n} was applying; re-read and retry",
                    [(chunk_start_ms(c, chunk_ms), chunk_start_ms(c + 1, chunk_ms))],
                )
            puts, b = self._chunk_puts(pk, c, cur, dict(staged[c].get("rows") or {}), n)
            widths[c] = len(puts)
            if batch and (
                len(items) + len(puts) + 4 > _TRANSACTION_ITEMS
                or nbytes + b > lane_time.TRANSACTION_BYTES
            ):
                break
            batch.append(c)
            items.extend(puts)
            nbytes += b
            # each batch counts the rows it changes, so the count is right after any batch
            batch_delta += len(staged[c].get("rows") or {}) - len(cur.rows)
        last = len(batch) == len(remaining)
        if not last:
            items.append(self._count_rows(pk, batch_delta, now))
        items.append(
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": self._marshal({"PK": pk, "SK": keys.sk_version(n)}),
                    "UpdateExpression": (
                        "SET applied = list_append(applied, :cs)"
                        + (", outcome = :prod, committed_at = :now" if last else "")
                    ),
                    "ConditionExpression": "outcome = :applying",
                    "ExpressionAttributeValues": {
                        ":cs": self._marshal({"v": batch})["v"],
                        ":applying": {"S": "applying"},
                        **({":prod": {"S": "production"}, ":now": {"S": now}} if last else {}),
                    },
                }
            }
        )
        if last:
            items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": self._marshal({"PK": pk, "SK": keys.sk_lane_state()}),
                        "UpdateExpression": (
                            "SET production_count = if_not_exists(production_count, :zero) + :delta, "
                            "max_span_ms = :span, updated_at = :now"
                        ),
                        "ConditionExpression": "attribute_not_exists(purged_at)",
                        "ExpressionAttributeValues": {
                            ":zero": {"N": "0"},
                            ":delta": {"N": str(batch_delta)},
                            ":span": {
                                "N": str(int(record.get("max_span_ms") or state.max_span_ms))
                            },
                            ":now": {"S": now},
                        },
                    }
                }
            )
            items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": self._marshal(
                            {
                                "PK": keys.asset_pk(tenant_id, asset_id),
                                "SK": keys.sk_lane_directory(namespace),
                            }
                        ),
                        "UpdateExpression": "SET latest = :n, updated_at = :now, head_ms = if_not_exists(head_ms, :zero)",
                        "ExpressionAttributeValues": {
                            ":n": {"N": str(n)},
                            ":now": {"S": now},
                            ":zero": {"N": "0"},
                        },
                    }
                }
            )
        client = self._ll_client
        try:
            client.transact_write_items(TransactItems=items)
        except client.exceptions.TransactionCanceledException as exc:
            reasons = exc.response.get("CancellationReasons", []) or []
            failed = [i for i, r in enumerate(reasons) if r.get("Code") == "ConditionalCheckFailed"]
            ranges = []
            for i in failed:
                c_index = self._chunk_at_transaction_index(i, batch, widths)
                if c_index is not None:
                    ranges.append(
                        (chunk_start_ms(c_index, chunk_ms), chunk_start_ms(c_index + 1, chunk_ms))
                    )
            _rollback_split(self, pk, n, record, now=now)
            raise LaneConflict(
                f"{len(ranges) or len(failed)} chunk(s) changed while version {n} was applying; "
                "re-read and retry",
                ranges,
            ) from exc
        record["applied"] = [*(record.get("applied") or []), *batch]
        remaining = remaining[len(batch) :]
    _clear_split_stage(self, pk, n)


def _rollback_split(
    self: LaneRepository,
    pk: str,
    n: int,
    record: dict,
    *,
    now: str,
    outcome: str = "conflicted",
    reason: str | None = None,
) -> None:
    """Put every applied chunk back from its ``H#{c}#{n}`` image, each conditioned on the
    chunk still being as ``n`` left it (``ver = n``); a chunk another writer has since
    moved is left as that writer made it. The version ends ``conflicted``."""
    rolled: list[int] = []
    staged_rows = {int(i["chunk"]): dict(i.get("rows") or {}) for i in _pending_rows(self, pk, n)}
    for c in (int(x) for x in record.get("applied") or []):
        hist = self._table.get_item(
            Key={"PK": pk, "SK": keys.sk_history(c, n)}, ConsistentRead=True
        ).get("Item")
        if hist is None:
            continue
        hist = _plain(hist)
        rows = _history_image_rows(self, pk, c, n) or {}
        # rev moves on so a reader's CAS sees the change; ver stays n so a chunk's
        # versions never go backwards
        base, *parts = self._chunk_images(
            pk,
            c,
            rows,
            rev=int(hist.get("rev") or 0) + 2,
            ver=n,
            created_ver=int(hist.get("created_ver") or hist.get("ver") or n),
            purge_at=hist.get("purge_at"),
        )
        found = self._table.query(
            KeyConditionExpression=Key("PK").eq(pk)
            & Key("SK").begins_with(keys.sk_chunk_parts_prefix(c)),
            ConsistentRead=True,
        ).get("Items")
        stale = [str(i["SK"]) for i in found or [] if keys.part_of_sk(str(i["SK"])) > len(parts)]
        # the chunk holds what n staged for it (the put below conditions on ver = n)
        applied_rows = staged_rows.get(c, {})
        client = self._ll_client
        try:
            client.transact_write_items(
                TransactItems=[
                    self._put(base, condition="ver = :n", values={":n": {"N": str(n)}}),
                    self._count_rows(pk, len(rows) - len(applied_rows), now),
                    *(self._put(p) for p in parts),
                    *(
                        {
                            "Delete": {
                                "TableName": self._table_name,
                                "Key": self._marshal({"PK": pk, "SK": sk}),
                            }
                        }
                        for sk in stale
                    ),
                ]
            )
        except client.exceptions.TransactionCanceledException:
            continue
        self._delete_history(pk, c, n)
        rolled.append(c)
    self._table.update_item(
        Key={"PK": pk, "SK": keys.sk_version(n)},
        UpdateExpression=(
            "SET outcome = :c, conflicted_at = :now, rolled_back = :r"
            + (", failed_reason = :why" if reason else "")
        ),
        ExpressionAttributeValues={
            ":c": outcome,
            ":now": now,
            ":r": rolled,
            **({":why": reason} if reason else {}),
        },
    )
    _clear_split_stage(self, pk, n)


def _clear_split_stage(self: LaneRepository, pk: str, n: int) -> None:
    _delete_staging(self, pk, _pending_rows(self, pk, n))


def _delete_staging(self: LaneRepository, pk: str, staged: list[dict]) -> None:
    """Delete every item (base and parts) of the staged chunks ``staged``."""
    with self._table.batch_writer() as batch:
        for s in staged:
            for sk in s["item_sks"]:
                batch.delete_item(Key={"PK": pk, "SK": sk})


def _finish_split_commit(
    self: LaneRepository, tenant_id: str, asset_id: str, namespace: str, version: int, *, now: str
) -> str:
    """The finisher's entry: resume version ``version`` if it is still ``applying``.
    Answers the version's outcome afterwards (``production``, ``conflicted``, or what it
    already was); ``missing`` when there is no such version or lane."""
    state = self.get_state(tenant_id, asset_id, namespace)
    if state is None:
        return "missing"
    record = self.get_version(tenant_id, asset_id, namespace, version)
    if record is None:
        return "missing"
    if record.get("outcome") != "applying":
        return str(record.get("outcome"))
    pk = keys.lane_pk(tenant_id, asset_id, namespace)
    if is_stale_applying(record, self.applying_stale_seconds):
        # Too old to be a write in flight and not finished by the finisher either: undo what
        # it applied and end it `failed`, so a re-run (Resume) writes again.
        _rollback_split(
            self,
            pk,
            version,
            record,
            now=now,
            outcome="failed",
            reason=STALE_APPLYING_REASON,
        )
        return "failed"
    applied = {int(c) for c in record.get("applied") or []}
    staged = {int(i["chunk"]) for i in _pending_rows(self, pk, version)}
    if {int(c) for c in record.get("span") or []} - applied - staged:
        # The request is still staging (or died while staging): not complete, so not applied.
        # The worker asks again until it completes or goes stale.
        return "staging"
    try:
        _apply_split(self, tenant_id, asset_id, namespace, pk, version, state, now=now)
    except LaneConflict:
        return "conflicted"
    return "production"


LaneRepository._split_commit = _split_commit  # type: ignore[attr-defined]
LaneRepository._apply_split = _apply_split  # type: ignore[attr-defined]
LaneRepository.finish_split_commit = _finish_split_commit  # type: ignore[attr-defined]
__all__ += [
    "DEFAULT_APPLYING_STALE_SECONDS",
    "STALE_APPLYING_REASON",
    "SplitCommitRef",
    "is_stale_applying",
    "present_version",
]
