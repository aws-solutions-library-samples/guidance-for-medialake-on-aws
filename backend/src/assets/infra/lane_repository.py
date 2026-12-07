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
* ``H#{c}#{n}`` — the chunk's ``rows``/``rev``/``ver`` as they were before version ``n``
  replaced or removed rows in it.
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
from domain.lane_time import (
    CHUNK_BYTES_LIMIT,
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
#: DynamoDB's TransactWriteItems ceilings: 100 items, 4 MB. The byte budget is kept
#: under the hard limit because the marshalled form and the per-item overhead are
#: larger than the JSON this module measures with.
_TRANSACTION_ITEMS = 100
_TRANSACTION_BYTES = 3_500_000
#: Chunks per Query page when reading a range.
_RANGE_PAGE = 64


class LaneConflict(Exception):
    """A chunk changed under this write (its ``rev`` or ``ver`` condition failed), or the
    lane's STATE moved; the caller re-reads and retries. ``ranges`` names the chunks."""

    def __init__(self, message: str, ranges: list[tuple[int, int]] | None = None):
        super().__init__(message)
        self.ranges = ranges or []


class LaneNotFound(Exception):
    """No STATE for this lane (never written, or purged)."""


class LaneTooLarge(Exception):
    """A chunk's rows would exceed :data:`CHUNK_BYTES_LIMIT` (``SEGMENT_CHUNK_TOO_LARGE``)."""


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
    ) -> None:
        self._table_name = table_name or os.environ.get("ASSETS_TABLE_NAME", "")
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
        while True:
            resp = self._table.query(**kwargs)
            for item in resp.get("Items") or []:
                c = keys.chunk_of_sk(item["SK"])
                if c not in out:
                    continue
                item = _plain(item)
                if keys.is_chunk_base_sk(item["SK"]):
                    out[c] = Chunk(
                        index=c,
                        rows=dict(item.get("rows") or {}),
                        rev=int(item.get("rev") or 0),
                        ver=int(item.get("ver") or 0),
                        purge_at=item.get("purge_at"),
                    )
                else:
                    out[c].rows.update(item.get("rows") or {})
            lek = resp.get("LastEvaluatedKey")
            if not lek:
                break
            kwargs["ExclusiveStartKey"] = lek
        return out

    def _chunk_item(
        self,
        pk: str,
        chunk: int,
        rows: dict[str, dict],
        *,
        rev: int,
        ver: int,
        created_ver: int,
        purge_at: int | None,
    ) -> dict:
        item: dict = {
            "PK": pk,
            "SK": keys.sk_chunk(chunk),
            "entity_type": "lane_chunk",
            "chunk": chunk,
            "rows": rows,
            "rev": rev,
            "ver": ver,
            "created_ver": created_ver,
        }
        if purge_at is not None:
            item["purge_at"] = purge_at
        if _item_bytes(item) > CHUNK_BYTES_LIMIT:
            raise LaneTooLarge(
                f"chunk {chunk} would hold {_item_bytes(item)} bytes of rows, over the "
                f"{CHUNK_BYTES_LIMIT}-byte limit; set a shorter chunking on the namespace"
            )
        return item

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
    ) -> WriteResult:
        n = self._allocate(tenant_id, asset_id, namespace, head_ms=end_ms, now=now)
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
                    "segment_count": len(rows),
                    "created_at": now,
                }
            )
        )
        for c in changed:
            new_rows = {sid: self._row(r, ver=n) for sid, r in new_by_chunk[c].items()}
            if not new_rows:
                continue
            item = self._chunk_item(pk, c, new_rows, rev=1, ver=n, created_ver=n, purge_at=None)
            try:
                self._table.put_item(
                    Item=_coerce(item), ConditionExpression="attribute_not_exists(PK)"
                )
            except ClientError as exc:
                if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                    raise
                # another window of this chunk landed first (a 10 s lane): add our rows
                self._add_rows(pk, c, new_rows, n, state)
        self._bump_counters(
            tenant_id, asset_id, namespace, rows_added=len(rows), max_span=max_span, now=now
        )
        return WriteResult(
            version=n,
            kind="append",
            chunks=changed,
            ranges=[(start_ms, end_ms)],
            segment_count=len(rows),
            segment_ids=[str(r["segment_id"]) for r in rows],
        )

    def _add_rows(
        self, pk: str, chunk: int, new_rows: dict[str, dict], n: int, state: LaneState
    ) -> None:
        """``SET rows.#id = :row`` for each row, into a chunk another append created;
        conditioned on ``ver < n`` (a chunk's versions only grow) and on the first row
        being absent (a redelivered window is a no-op)."""
        names = {f"#r{i}": sid for i, sid in enumerate(new_rows)}
        values = {f":r{i}": row for i, row in enumerate(new_rows.values())}
        sets = ", ".join(f"#rows.{k} = {v}" for k, v in zip(names, values, strict=True))
        first = next(iter(names))
        try:
            self._table.update_item(
                Key={"PK": pk, "SK": keys.sk_chunk(chunk)},
                UpdateExpression=f"SET {sets}, ver = :n, rev = rev + :one",
                ConditionExpression=f"ver < :n AND attribute_not_exists(#rows.{first})",
                ExpressionAttributeNames={**names, "#rows": "rows"},
                ExpressionAttributeValues={**_coerce(values), ":n": n, ":one": 1},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            raise LaneConflict(
                f"chunk {chunk} received a later version before this append; retry",
                [(chunk_start_ms(chunk, state.chunk_ms or 1), 0)],
            ) from exc

    def _bump_counters(
        self, tenant_id, asset_id, namespace, *, rows_added: int, max_span: int, now: str
    ) -> None:
        self._table.update_item(
            Key={"PK": keys.lane_pk(tenant_id, asset_id, namespace), "SK": keys.sk_lane_state()},
            UpdateExpression=(
                "SET production_count = if_not_exists(production_count, :zero) + :added, "
                "max_span_ms = :span, updated_at = :now"
            ),
            ConditionExpression="attribute_not_exists(max_span_ms) OR max_span_ms <= :span",
            ExpressionAttributeValues={
                ":zero": 0,
                ":added": rows_added,
                ":span": max_span,
                ":now": now,
            },
        )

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
    ) -> WriteResult:
        n = self._allocate(tenant_id, asset_id, namespace, head_ms=end_ms, now=now)
        items: list[dict] = []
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
            items.extend(puts)
            total_bytes += nbytes
        delta = after_count - before_count
        if len(items) + _CONTROL_ITEMS > _TRANSACTION_ITEMS or total_bytes > _TRANSACTION_BYTES:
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
                now=now,
                kind=kind,
                max_span=max_span,
                segment_ids=segment_ids,
                delta=delta,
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
                c_index = self._chunk_at_transaction_index(i, changed, current)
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
        i: int, changed: list[int], current: dict[int, Chunk]
    ) -> int | None:
        pos = 0
        for c in changed:
            width = 2 if current[c].exists else 1
            if pos <= i < pos + width:
                return c
            pos += width
        return None

    def _chunk_puts(
        self, pk: str, c: int, cur: Chunk, new_rows: dict[str, dict], n: int
    ) -> tuple[list[dict], int]:
        """The transaction items that replace chunk ``c`` under version ``n``: the new
        chunk image conditioned on ``rev`` as read and ``ver < n``, plus its ``H#`` image
        when the chunk existed (a create-only put otherwise). Answers the items and the
        bytes they weigh against the transaction's budget."""
        item = self._chunk_item(
            pk,
            c,
            new_rows,
            rev=cur.rev + 1,
            ver=n,
            created_ver=cur.ver if cur.exists else n,
            purge_at=cur.purge_at,
        )
        if not cur.exists:
            put = {
                "Put": {
                    "TableName": self._table_name,
                    "Item": self._marshal(item),
                    "ConditionExpression": "attribute_not_exists(PK)",
                }
            }
            return [put], _item_bytes(item)
        history = {
            "PK": pk,
            "SK": keys.sk_history(c, n),
            "entity_type": "lane_history",
            "chunk": c,
            "replaced_by": n,
            "rows": cur.rows,
            "rev": cur.rev,
            "ver": cur.ver,
            **({"purge_at": cur.purge_at} if cur.purge_at else {}),
        }
        puts = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": self._marshal(item),
                    "ConditionExpression": "rev = :rev AND ver < :n",
                    "ExpressionAttributeValues": {
                        ":rev": {"N": str(cur.rev)},
                        ":n": {"N": str(n)},
                    },
                }
            },
            {"Put": {"TableName": self._table_name, "Item": self._marshal(history)}},
        ]
        return puts, _item_bytes(item) + _item_bytes(history)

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
        rows = _plain(items[0].get("rows") or {}) if items else dict(current.rows)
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
    "LaneTooLarge",
    "LaneTransactionTooLarge",
    "RangeRead",
    "WriteResult",
    "row_digest",
]


# ---------------------------------------------------------------------------
# Pending versions: held (gated) writes, open assemblies, promote and reject
# ---------------------------------------------------------------------------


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
    if pending is None:
        p = self._allocate(tenant_id, asset_id, namespace, head_ms=None, now=now)
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_lane_state()},
            UpdateExpression="SET pending_count = if_not_exists(pending_count, :zero) + :one",
            ExpressionAttributeValues={":zero": 0, ":one": 1},
        )
        self._table.put_item(
            Item=_coerce(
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
            )
        )
        self._table.put_item(
            Item=_coerce(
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
                    "created_at": now,
                    "expires_at": expires_at,
                }
            )
        )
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
        item = {
            "PK": pk,
            "SK": keys.sk_pending_rows(p, c),
            "entity_type": "lane_pending_rows",
            "pending": p,
            "chunk": c,
            "from_ms": start_ms,
            "to_ms": end_ms,
            "base_digest": _subrange_digest(current[c].rows, start_ms, end_ms),
            "rev": current[c].rev,
            "rows": staged,
            "purge_at": expires_at,
        }
        if pending is None:
            self._table.put_item(Item=_coerce(item))
        else:
            # an assembly's later call: merge rows into the chunk's staged item, widening
            # its sub-range (and re-basing its digest on the current rows of the widened
            # range) so the commit replaces everything the assembly wrote in the chunk
            if not staged:
                continue  # this call has no rows for the chunk; an earlier one may have
            existing_item = self._table.get_item(
                Key={"PK": pk, "SK": keys.sk_pending_rows(p, c)}, ConsistentRead=True
            ).get("Item")
            if existing_item is None:
                self._table.put_item(Item=_coerce(item))
                newly_staged += len(staged)
                continue
            newly_staged += len(set(staged) - set(existing_item.get("rows") or {}))
            from_ms = min(int(existing_item["from_ms"]), start_ms)
            to_ms = max(int(existing_item["to_ms"]), end_ms)
            names = {f"#r{i}": sid for i, sid in enumerate(staged)}
            values = {f":r{i}": r for i, r in enumerate(staged.values())}
            sets = ", ".join(f"#rows.{k} = {v}" for k, v in zip(names, values, strict=True))
            self._table.update_item(
                Key={"PK": pk, "SK": keys.sk_pending_rows(p, c)},
                UpdateExpression=f"SET {sets}, from_ms = :f, to_ms = :t, base_digest = :d, rev = :rev",
                ExpressionAttributeNames={**names, "#rows": "rows"},
                ExpressionAttributeValues=_coerce(
                    {
                        **values,
                        ":f": from_ms,
                        ":t": to_ms,
                        ":d": _subrange_digest(current[c].rows, from_ms, to_ms),
                        ":rev": current[c].rev,
                    }
                ),
            )
    if pending is not None and newly_staged:
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_version(p)},
            UpdateExpression="ADD segment_count :n",
            ExpressionAttributeValues={":n": newly_staged},
        )
    return p


def _pending_rows(self: LaneRepository, pk: str, p: int) -> list[dict]:
    resp = self._table.query(
        KeyConditionExpression=Key("PK").eq(pk)
        & Key("SK").begins_with(keys.sk_pending_rows_prefix(p)),
        ConsistentRead=True,
    )
    return [_plain(i) for i in resp.get("Items") or []]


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
        item = self._chunk_item(
            pk,
            c,
            new_rows,
            rev=cur.rev + 1,
            ver=n,
            created_ver=cur.ver if cur.exists else n,
            purge_at=cur.purge_at,
        )
        if cur.exists:
            items.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": self._marshal(item),
                        "ConditionExpression": "rev = :rev AND ver < :n",
                        "ExpressionAttributeValues": {
                            ":rev": {"N": str(cur.rev)},
                            ":n": {"N": str(n)},
                        },
                    }
                }
            )
            items.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": self._marshal(
                            {
                                "PK": pk,
                                "SK": keys.sk_history(c, n),
                                "entity_type": "lane_history",
                                "chunk": c,
                                "replaced_by": n,
                                "rows": cur.rows,
                                "rev": cur.rev,
                                "ver": cur.ver,
                            }
                        ),
                    }
                }
            )
        else:
            items.append(
                {
                    "Put": {
                        "TableName": self._table_name,
                        "Item": self._marshal(item),
                        "ConditionExpression": "attribute_not_exists(PK)",
                    }
                }
            )
    if len(items) + 5 > _TRANSACTION_ITEMS:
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
    with self._table.batch_writer() as batch:
        for s in staged:
            batch.delete_item(Key={"PK": pk, "SK": keys.sk_pending_rows(pending, int(s["chunk"]))})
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
    with self._table.batch_writer() as batch:
        batch.delete_item(Key={"PK": pk, "SK": keys.sk_pending(pending)})
        for s in staged:
            batch.delete_item(Key={"PK": pk, "SK": keys.sk_pending_rows(pending, int(s["chunk"]))})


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
            self._table.update_item(
                Key={"PK": pk, "SK": keys.sk_chunk(c)},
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
    item = self._table.get_item(
        Key={"PK": pk, "SK": keys.sk_history(chunk, version)}, ConsistentRead=True
    ).get("Item")
    return None if item is None else _plain(item.get("rows") or {})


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
    kwargs: dict = {"KeyConditionExpression": Key("PK").eq(pk), "ConsistentRead": True}
    while True:
        resp = self._table.query(**kwargs)
        for item in resp.get("Items") or []:
            sk = str(item["SK"])
            if not sk.startswith(prefixes):
                continue
            if sk.startswith(keys.sk_chunk_prefix()) and not keys.is_chunk_base_sk(sk):
                continue  # a continuation part; its base item carries the rows map
            items_examined += 1
            rows = _plain(item.get("rows") or {})
            touched = 0
            for row in rows.values():
                payload = row.get("payload") or {}
                if str(payload.get(field)) == value and field in payload:
                    payload.pop(field, None)
                    row["payload"] = payload
                    row["redacted_at"] = now
                    row["erasure_id"] = erasure_id
                    touched += 1
            if not touched:
                continue
            self._table.update_item(
                Key={"PK": pk, "SK": sk},
                UpdateExpression="SET #rows = :rows, redacted_at = :now, erasure_id = :e",
                ExpressionAttributeNames={"#rows": "rows"},
                ExpressionAttributeValues=_coerce({":rows": rows, ":now": now, ":e": erasure_id}),
            )
            items_redacted += 1
            rows_redacted += touched
            per_item.append({"sk": sk, "rows": touched})
        lek = resp.get("LastEvaluatedKey")
        if not lek:
            break
        kwargs["ExclusiveStartKey"] = lek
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
    for item in _pending_rows(self, pk, pending):
        self._table.update_item(
            Key={"PK": pk, "SK": keys.sk_pending_rows(pending, int(item["chunk"]))},
            UpdateExpression="REMOVE purge_at",
        )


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
    delta: int,
) -> WriteResult:
    self._table.put_item(
        Item=_coerce(
            {
                "PK": pk,
                "SK": keys.sk_version(n),
                "entity_type": "lane_version",
                "version": n,
                "kind": kind,
                "outcome": "applying",
                "span": changed,
                "applied": [],
                "range": [start_ms, end_ms],
                "bases": {str(c): current[c].rev for c in changed},
                "author": author,
                "provenance": provenance,
                "segment_count": len(segment_ids),
                "count_delta": delta,
                "max_span_ms": max_span,
                "created_at": now,
            }
        )
    )
    with self._table.batch_writer() as batch:
        for c in changed:
            cur = current[c]
            batch.put_item(
                Item=_coerce(
                    {
                        "PK": pk,
                        "SK": keys.sk_pending_rows(n, c),
                        "entity_type": "lane_split_rows",
                        "pending": n,
                        "chunk": c,
                        "rows": new_rows_by_chunk[c],
                        "rev": cur.rev,
                        "exists": cur.exists,
                    }
                )
            )
    if self._finisher is not None:
        self._finisher(SplitCommitRef(tenant_id, asset_id, namespace, n))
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
        nbytes = 0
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
            if batch and (
                len(items) + len(puts) + 4 > _TRANSACTION_ITEMS or nbytes + b > _TRANSACTION_BYTES
            ):
                break
            batch.append(c)
            items.extend(puts)
            nbytes += b
        last = len(batch) == len(remaining)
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
                            ":delta": {"N": str(int(record.get("count_delta") or 0))},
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
                c_index = self._chunk_at_transaction_index(i, batch, current)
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


def _rollback_split(self: LaneRepository, pk: str, n: int, record: dict, *, now: str) -> None:
    """Put every applied chunk back from its ``H#{c}#{n}`` image, each conditioned on the
    chunk still being as ``n`` left it (``ver = n``); a chunk another writer has since
    moved is left as that writer made it. The version ends ``conflicted``."""
    rolled: list[int] = []
    for c in (int(x) for x in record.get("applied") or []):
        hist = self._table.get_item(
            Key={"PK": pk, "SK": keys.sk_history(c, n)}, ConsistentRead=True
        ).get("Item")
        if hist is None:
            continue
        hist = _plain(hist)
        item = {
            "PK": pk,
            "SK": keys.sk_chunk(c),
            "entity_type": "lane_chunk",
            "chunk": c,
            "rows": hist.get("rows") or {},
            # rev moves on so a reader's CAS sees the change; ver stays n so a chunk's
            # versions never go backwards
            "rev": int(hist.get("rev") or 0) + 2,
            "ver": n,
            "created_ver": int(hist.get("created_ver") or hist.get("ver") or n),
            **({"purge_at": hist["purge_at"]} if hist.get("purge_at") else {}),
        }
        try:
            self._table.put_item(
                Item=_coerce(item),
                ConditionExpression="ver = :n",
                ExpressionAttributeValues={":n": n},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            continue
        self._table.delete_item(Key={"PK": pk, "SK": keys.sk_history(c, n)})
        rolled.append(c)
    self._table.update_item(
        Key={"PK": pk, "SK": keys.sk_version(n)},
        UpdateExpression="SET outcome = :c, conflicted_at = :now, rolled_back = :r",
        ExpressionAttributeValues={":c": "conflicted", ":now": now, ":r": rolled},
    )
    _clear_split_stage(self, pk, n)


def _clear_split_stage(self: LaneRepository, pk: str, n: int) -> None:
    with self._table.batch_writer() as batch:
        for item in _pending_rows(self, pk, n):
            batch.delete_item(Key={"PK": pk, "SK": keys.sk_pending_rows(n, int(item["chunk"]))})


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
    try:
        _apply_split(self, tenant_id, asset_id, namespace, pk, version, state, now=now)
    except LaneConflict:
        return "conflicted"
    return "production"


LaneRepository._split_commit = _split_commit  # type: ignore[attr-defined]
LaneRepository._apply_split = _apply_split  # type: ignore[attr-defined]
LaneRepository.finish_split_commit = _finish_split_commit  # type: ignore[attr-defined]
__all__ += ["SplitCommitRef"]
