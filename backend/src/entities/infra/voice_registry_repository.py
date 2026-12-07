"""Rows of the tenant voice registry on ``entities-control``.

Every row lives under ``PK = TENANT#{tenant_id}`` with a sort key from
:mod:`infra.identity_keys` (``VOICECLUSTER#``, ``VOICECONTRIB#``, …). The registry's
correctness properties are enforced here:

* **A mint is one transaction** (record): the hour speaker's ``VOICEHOUR#`` row is
  created conditionally together with the cluster, its contribution, its membership and
  the asset pointers, so a retried resolve finds the hour row and converges instead of
  minting a second cluster.
* **Cluster rows update conditionally** on ``revision``; a lost race re-reads and
  re-applies (three attempts), then raises :class:`VoiceRegistryConflict`.
* **A merge page is idempotent**: each page puts the survivor's copy of a row and deletes
  the loser's in one transaction, so a replayed page is a no-op.
* **Cannot-link rows are written in both directions** (``VOICECOOC#{a}#{b}`` and
  ``VOICECOOC#{b}#{a}``), so a cluster's rows are one prefix query and a merge can carry
  them to the survivor.

Centroids are biometric data. They are stored only on contribution rows (256 float32 as
DynamoDB Binary, 1 KiB) and in the cluster index, and every deletion path removes them.
"""

from __future__ import annotations

import hashlib
import struct
from collections.abc import Callable, Iterator
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from shared_utilities import entity_keys as ek

from . import identity_keys as keys
from . import proposal_outbox

_resource: Any = None
_plain_client: Any = None
_serializer = TypeSerializer()

#: Rows per merge or split page: each page is one transaction of a put and a delete per row.
MOVE_PAGE = 12
#: Conditional cluster updates attempted before :class:`VoiceRegistryConflict`.
REVISION_ATTEMPTS = 3
#: How long a minted cluster stays on the lease row's recent-mints list (seconds).
RECENT_MINT_SECONDS = 120.0


class VoiceRegistryConflict(RuntimeError):
    """A cluster row kept changing under a conditional update."""


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def _client() -> Any:
    """A PLAIN DynamoDB client for hand-marshalled transactions (never the resource's,
    which would marshal the items a second time; see ``identity_repository._client``)."""
    global _plain_client  # noqa: PLW0603
    if _plain_client is None:
        _plain_client = boto3.client("dynamodb")
    return _plain_client


def _pk(tenant_id: str) -> str:
    """The tenant partition, through the validating helper (AGENTS.md backend rule 11).

    Some callers take the tenant id from an event detail (``AssetPermanentlyDeleted``
    in the erasure worker), so an empty id or one containing ``#`` must be refused here.
    """
    return ek.tenant_pk(tenant_id)


def now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _dec(value: Any) -> Any:
    """Floats as ``Decimal`` all the way down (DynamoDB refuses floats)."""
    if isinstance(value, float):
        return Decimal(str(round(value, 6)))
    if isinstance(value, dict):
        return {k: _dec(v) for k, v in value.items() if v is not None}
    if isinstance(value, (list, tuple)):
        return [_dec(v) for v in value]
    return value


def plain(value: Any) -> Any:
    """``Decimal`` → int/float and ``Binary`` → bytes, all the way down."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [plain(v) for v in value]
    if hasattr(value, "value") and isinstance(getattr(value, "value", None), bytes):
        return value.value
    return value


def _marshal(item: dict[str, Any]) -> dict[str, Any]:
    return {k: _serializer.serialize(v) for k, v in _dec(item).items()}


def pack_centroid(vector: list[float]) -> bytes:
    return struct.pack(f"<{len(vector)}f", *[float(v) for v in vector])


def unpack_centroid(blob: Any) -> list[float] | None:
    raw = blob.value if hasattr(blob, "value") else blob
    if not isinstance(raw, (bytes, bytearray)) or not raw or len(raw) % 4:
        return None
    return list(struct.unpack(f"<{len(raw) // 4}f", bytes(raw)))


def proposal_id(kind: str, *parts: str) -> str:
    """A deterministic proposal id, so raising the same question twice is one proposal."""
    digest = hashlib.sha256("|".join((kind, *parts)).encode("utf-8")).hexdigest()
    return f"vp{digest[:22]}"


def _conditional_failed(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def _cancelled_on_condition(exc: ClientError) -> bool:
    if exc.response.get("Error", {}).get("Code") != "TransactionCanceledException":
        return False
    reasons = exc.response.get("CancellationReasons") or []
    return any((r or {}).get("Code") == "ConditionalCheckFailed" for r in reasons)


class VoiceRegistryRepository:
    """The registry's rows. Every method takes the tenant; keys never cross tenants."""

    # ------------------------------------------------------------------ reads

    def _query(self, tenant_id: str, prefix: str, **extra: Any) -> Iterator[dict[str, Any]]:
        """Every row under ``prefix``, paged to the end."""
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(_pk(tenant_id)) & Key("SK").begins_with(prefix),
            **extra,
        }
        while True:
            response = _control().query(**kwargs)
            yield from response.get("Items", [])
            last = response.get("LastEvaluatedKey")
            if not last:
                return
            kwargs["ExclusiveStartKey"] = last

    def _get(self, tenant_id: str, sk: str) -> dict[str, Any] | None:
        response = _control().get_item(Key={"PK": _pk(tenant_id), "SK": sk}, ConsistentRead=True)
        return response.get("Item")

    def get_cluster(self, tenant_id: str, cluster_id: str) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.voice_cluster_sk(cluster_id))

    def get_clusters(self, tenant_id: str, cluster_ids: list[str]) -> dict[str, dict[str, Any]]:
        """Cluster rows by id, in BatchGetItem pages of 100."""
        wanted = list(dict.fromkeys(c for c in cluster_ids if c))
        found: dict[str, dict[str, Any]] = {}
        table = _control()
        for start in range(0, len(wanted), 100):
            request = {
                table.name: {
                    "Keys": [
                        {"PK": _pk(tenant_id), "SK": keys.voice_cluster_sk(c)}
                        for c in wanted[start : start + 100]
                    ],
                    "ConsistentRead": True,
                }
            }
            while request:
                response = _dynamodb().batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(table.name, []):
                    found[str(item["cluster_id"])] = item
                request = response.get("UnprocessedKeys") or {}
        return found

    def resolve_chain(
        self, tenant_id: str, cluster_id: str, cache: dict[str, dict[str, Any]] | None = None
    ) -> tuple[str, dict[str, Any] | None]:
        """Follow ``merged_into`` tombstones (at most 10 hops) to the current cluster."""
        from domain.voice_registry import TOMBSTONE_HOPS

        rows = cache if cache is not None else {}
        current = cluster_id
        for _ in range(TOMBSTONE_HOPS + 1):
            if current not in rows:
                row = self.get_cluster(tenant_id, current)
                if row is None:
                    return current, None
                rows[current] = row
            row = rows[current]
            if str(row.get("status") or "") != "merged":
                return current, row
            current = str(row.get("merged_into") or "")
            if not current:
                return cluster_id, None
        return current, None

    def hour_rows(self, tenant_id: str, hour_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.voice_hour_prefix(hour_id)))

    def get_hour_row(
        self, tenant_id: str, hour_id: str, assignment_id: str, speaker: str
    ) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.voice_hour_sk(hour_id, assignment_id, speaker))

    def contributions(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.voice_contrib_prefix(cluster_id)))

    def contribution_summaries(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        """The cluster's contributions without their centroids (a read for display)."""
        fields = (
            "hour_asset_id",
            "assignment_id",
            "hour_speaker_id",
            "sentences",
            "speech_ms",
            "heard_at",
        )
        return list(
            self._query(
                tenant_id,
                keys.voice_contrib_prefix(cluster_id),
                ProjectionExpression=", ".join(f"#f{i}" for i in range(len(fields))),
                ExpressionAttributeNames={f"#f{i}": name for i, name in enumerate(fields)},
            )
        )

    def get_contribution(
        self, tenant_id: str, cluster_id: str, hour_id: str, assignment_id: str, speaker: str
    ) -> dict[str, Any] | None:
        return self._get(
            tenant_id, keys.voice_contrib_sk(cluster_id, hour_id, assignment_id, speaker)
        )

    def get_member(
        self, tenant_id: str, cluster_id: str, hour_id: str, assignment_id: str, speaker: str
    ) -> dict[str, Any] | None:
        return self._get(
            tenant_id, keys.voice_member_sk(cluster_id, hour_id, assignment_id, speaker)
        )

    def members(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.voice_member_prefix(cluster_id)))

    def person_clusters(self, tenant_id: str, person_id: str) -> list[str]:
        return [
            str(row["cluster_id"])
            for row in self._query(tenant_id, keys.voice_person_prefix(person_id))
        ]

    def asset_pointers(self, tenant_id: str, asset_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.voice_asset_prefix(asset_id)))

    def clusters(self, tenant_id: str) -> Iterator[dict[str, Any]]:
        """Every cluster row of the tenant (the sweeper's walk)."""
        return self._query(tenant_id, keys.VOICECLUSTER)

    def blocked(self, tenant_id: str, cluster_a: str, cluster_b: str) -> str:
        """``cooccurred``, ``not_same`` or ``""``: whether a cannot-link row joins the two."""
        if self._get(tenant_id, keys.voice_cooc_sk(cluster_a, cluster_b)) is not None:
            return "cooccurred"
        if self._get(tenant_id, keys.voice_notsame_sk(cluster_a, cluster_b)) is not None:
            return "not_same"
        return ""

    def counters(self, tenant_id: str) -> dict[str, Any]:
        return self._get(tenant_id, keys.voice_counter_sk()) or {}

    # ------------------------------------------------------------------ the counter

    def next_number(self, tenant_id: str) -> int:
        """The next tenant-wide cluster number (``ADD``, so concurrent mints never repeat)."""
        response = _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.voice_counter_sk()},
            UpdateExpression="ADD #n :one SET item_type = :type, tenant_id = :tenant",
            ExpressionAttributeNames={"#n": "n"},
            ExpressionAttributeValues={
                ":one": 1,
                ":type": "voice_counter",
                ":tenant": tenant_id,
            },
            ReturnValues="UPDATED_NEW",
        )
        return int(response["Attributes"]["n"])

    def add_active(self, tenant_id: str, delta: int) -> None:
        """Keep the active-cluster count the registry ceiling reads."""
        _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.voice_counter_sk()},
            UpdateExpression="ADD active :d SET item_type = :type, tenant_id = :tenant",
            ExpressionAttributeValues={
                ":d": int(delta),
                ":type": "voice_counter",
                ":tenant": tenant_id,
            },
        )

    # ------------------------------------------------------------------ the mint lease

    def acquire_lease(
        self, tenant_id: str, *, owner: str, now_epoch: float, lease_seconds: float
    ) -> bool:
        """Take the tenant's voice-mint lease if free or expired, keeping its recent list."""
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.voice_mint_lease_sk()},
                UpdateExpression=(
                    "SET #owner = :owner, expires_at_epoch = :exp, item_type = :type, "
                    "tenant_id = :tenant"
                ),
                ConditionExpression="attribute_not_exists(SK) OR expires_at_epoch < :now",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={
                    ":owner": owner,
                    ":exp": Decimal(str(round(now_epoch + lease_seconds, 3))),
                    ":now": Decimal(str(round(now_epoch, 3))),
                    ":type": "voice_mint_lease",
                    ":tenant": tenant_id,
                },
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        return True

    def release_lease(self, tenant_id: str, *, owner: str) -> None:
        """Release the lease only if this caller still holds it; the recent list stays."""
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.voice_mint_lease_sk()},
                UpdateExpression="SET expires_at_epoch = :zero",
                ConditionExpression="#owner = :owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":owner": owner, ":zero": Decimal("0")},
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    def recent_mints(self, tenant_id: str, *, now_epoch: float) -> list[str]:
        """Clusters minted in the last :data:`RECENT_MINT_SECONDS` (read-after-write guard)."""
        row = self._get(tenant_id, keys.voice_mint_lease_sk()) or {}
        cutoff = now_epoch - RECENT_MINT_SECONDS
        return [
            str(entry.get("cluster_id"))
            for entry in row.get("recent") or []
            if float(entry.get("minted_at_epoch") or 0) >= cutoff and entry.get("cluster_id")
        ]

    def record_recent_mints(
        self, tenant_id: str, *, owner: str, cluster_ids: list[str], now_epoch: float
    ) -> None:
        """Put this call's mints on the recent list, dropping entries past the window."""
        if not cluster_ids:
            return
        row = self._get(tenant_id, keys.voice_mint_lease_sk()) or {}
        cutoff = now_epoch - RECENT_MINT_SECONDS
        recent = [
            e for e in row.get("recent") or [] if float(e.get("minted_at_epoch") or 0) >= cutoff
        ]
        recent += [
            {"cluster_id": c, "minted_at_epoch": Decimal(str(round(now_epoch, 3)))}
            for c in cluster_ids
        ]
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.voice_mint_lease_sk()},
                UpdateExpression="SET recent = :recent",
                ConditionExpression="#owner = :owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":recent": recent, ":owner": owner},
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    # ------------------------------------------------------------------ writes

    def _hour_item(
        self,
        tenant_id: str,
        *,
        hour_id: str,
        assignment_id: str,
        speaker: str,
        cluster_id: str,
        windows: list[int],
        source_asset_id: str,
    ) -> dict[str, Any]:
        return {
            "PK": _pk(tenant_id),
            "SK": keys.voice_hour_sk(hour_id, assignment_id, speaker),
            "item_type": "voice_hour_speaker",
            "tenant_id": tenant_id,
            "hour_asset_id": hour_id,
            "assignment_id": assignment_id,
            "hour_speaker_id": speaker,
            "cluster_id": cluster_id,
            "windows": sorted({int(w) for w in windows}),
            "source_asset_id": source_asset_id,
            "status": "active",
            "updated_at": now_iso(),
        }

    def contribution_item(
        self,
        tenant_id: str,
        *,
        cluster_id: str,
        hour_id: str,
        assignment_id: str,
        speaker: str,
        centroid: list[float] | None,
        sentences: int,
        speech_ms: int,
        windows: list[int],
        source_asset_id: str,
        heard_at: str,
    ) -> dict[str, Any]:
        item: dict[str, Any] = {
            "PK": _pk(tenant_id),
            "SK": keys.voice_contrib_sk(cluster_id, hour_id, assignment_id, speaker),
            "item_type": "voice_contribution",
            "tenant_id": tenant_id,
            "cluster_id": cluster_id,
            "hour_asset_id": hour_id,
            "assignment_id": assignment_id,
            "hour_speaker_id": speaker,
            "sentences": int(sentences),
            "speech_ms": int(speech_ms),
            "windows": sorted({int(w) for w in windows}),
            "source_asset_id": source_asset_id,
            "heard_at": heard_at,
        }
        if centroid is not None:
            item["centroid"] = pack_centroid(centroid)
        return item

    def member_item(
        self,
        tenant_id: str,
        *,
        cluster_id: str,
        hour_id: str,
        assignment_id: str,
        speaker: str,
        source_asset_id: str,
        heard_at: str,
    ) -> dict[str, Any]:
        return {
            "PK": _pk(tenant_id),
            "SK": keys.voice_member_sk(cluster_id, hour_id, assignment_id, speaker),
            "item_type": "voice_member",
            "tenant_id": tenant_id,
            "cluster_id": cluster_id,
            "hour_asset_id": hour_id,
            "assignment_id": assignment_id,
            "hour_speaker_id": speaker,
            "source_asset_id": source_asset_id,
            "heard_at": heard_at,
        }

    def _pointer_items(
        self, tenant_id: str, *, hour_id: str, assignment_id: str, speaker: str, source: str
    ) -> list[dict[str, Any]]:
        out = []
        for asset_id in dict.fromkeys(a for a in (hour_id, source) if a):
            out.append(
                {
                    "PK": _pk(tenant_id),
                    "SK": keys.voice_asset_sk(asset_id, hour_id, assignment_id, speaker),
                    "item_type": "voice_asset_pointer",
                    "tenant_id": tenant_id,
                    "asset_id": asset_id,
                    "hour_asset_id": hour_id,
                    "assignment_id": assignment_id,
                    "hour_speaker_id": speaker,
                }
            )
        return out

    def _transact(self, actions: list[dict[str, Any]]) -> None:
        table = ek.control_table_name()
        items: list[dict[str, Any]] = []
        for action in actions:
            kind, body = next(iter(action.items()))
            entry = {"TableName": table, **body}
            if "Item" in entry:
                entry["Item"] = _marshal(entry["Item"])
            if "Key" in entry:
                entry["Key"] = _marshal(entry["Key"])
            if "ExpressionAttributeValues" in entry:
                entry["ExpressionAttributeValues"] = _marshal(entry["ExpressionAttributeValues"])
            items.append({kind: entry})
        _client().transact_write_items(TransactItems=items)

    def mint(
        self,
        tenant_id: str,
        *,
        cluster_id: str,
        number: int,
        hour_id: str,
        assignment_id: str,
        speaker: str,
        centroid: list[float],
        sentences: int,
        speech_ms: int,
        windows: list[int],
        source_asset_id: str,
        evidence_names: list[str],
    ) -> bool:
        """Mint one cluster for one hour speaker, all or nothing. ``False`` when the hour
        speaker was already resolved (a retry): nothing was written."""
        now = now_iso()
        cluster = {
            "PK": _pk(tenant_id),
            "SK": keys.voice_cluster_sk(cluster_id),
            "item_type": "voice_cluster",
            "tenant_id": tenant_id,
            "cluster_id": cluster_id,
            "number": int(number),
            "status": "active",
            "evidence_names": sorted(set(evidence_names)),
            "sentences": int(sentences),
            "speech_ms": int(speech_ms),
            "contribution_count": 1,
            "member_count": 1,
            "first_heard_at": now,
            "last_heard_at": now,
            "vector_pending": True,
            "revision": 1,
            "created_at": now,
        }
        actions: list[dict[str, Any]] = [
            {
                "Put": {
                    "Item": self._hour_item(
                        tenant_id,
                        hour_id=hour_id,
                        assignment_id=assignment_id,
                        speaker=speaker,
                        cluster_id=cluster_id,
                        windows=windows,
                        source_asset_id=source_asset_id,
                    ),
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            {"Put": {"Item": cluster, "ConditionExpression": "attribute_not_exists(SK)"}},
            {
                "Put": {
                    "Item": self.contribution_item(
                        tenant_id,
                        cluster_id=cluster_id,
                        hour_id=hour_id,
                        assignment_id=assignment_id,
                        speaker=speaker,
                        centroid=centroid,
                        sentences=sentences,
                        speech_ms=speech_ms,
                        windows=windows,
                        source_asset_id=source_asset_id,
                        heard_at=now,
                    )
                }
            },
            {
                "Put": {
                    "Item": self.member_item(
                        tenant_id,
                        cluster_id=cluster_id,
                        hour_id=hour_id,
                        assignment_id=assignment_id,
                        speaker=speaker,
                        source_asset_id=source_asset_id,
                        heard_at=now,
                    )
                }
            },
            *(
                {"Put": {"Item": item}}
                for item in self._pointer_items(
                    tenant_id,
                    hour_id=hour_id,
                    assignment_id=assignment_id,
                    speaker=speaker,
                    source=source_asset_id,
                )
            ),
        ]
        try:
            self._transact(actions)
        except ClientError as exc:
            if _cancelled_on_condition(exc):
                return False
            raise
        return True

    def join(
        self,
        tenant_id: str,
        *,
        cluster_id: str,
        hour_id: str,
        assignment_id: str,
        speaker: str,
        centroid: list[float],
        sentences: int,
        speech_ms: int,
        windows: list[int],
        source_asset_id: str,
    ) -> bool:
        """Resolve a new hour speaker into an existing cluster. ``False`` on a retry."""
        now = now_iso()
        actions: list[dict[str, Any]] = [
            {
                "Put": {
                    "Item": self._hour_item(
                        tenant_id,
                        hour_id=hour_id,
                        assignment_id=assignment_id,
                        speaker=speaker,
                        cluster_id=cluster_id,
                        windows=windows,
                        source_asset_id=source_asset_id,
                    ),
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            {
                "Put": {
                    "Item": self.contribution_item(
                        tenant_id,
                        cluster_id=cluster_id,
                        hour_id=hour_id,
                        assignment_id=assignment_id,
                        speaker=speaker,
                        centroid=centroid,
                        sentences=sentences,
                        speech_ms=speech_ms,
                        windows=windows,
                        source_asset_id=source_asset_id,
                        heard_at=now,
                    )
                }
            },
            {
                "Put": {
                    "Item": self.member_item(
                        tenant_id,
                        cluster_id=cluster_id,
                        hour_id=hour_id,
                        assignment_id=assignment_id,
                        speaker=speaker,
                        source_asset_id=source_asset_id,
                        heard_at=now,
                    )
                }
            },
            *(
                {"Put": {"Item": item}}
                for item in self._pointer_items(
                    tenant_id,
                    hour_id=hour_id,
                    assignment_id=assignment_id,
                    speaker=speaker,
                    source=source_asset_id,
                )
            ),
        ]
        try:
            self._transact(actions)
        except ClientError as exc:
            if _cancelled_on_condition(exc):
                return False
            raise
        return True

    def put_row(self, item: dict[str, Any]) -> None:
        """Put one registry row as given (keys included)."""
        _control().put_item(Item=_dec(item))

    def delete_row(self, tenant_id: str, sk: str) -> None:
        _control().delete_item(Key={"PK": _pk(tenant_id), "SK": sk})

    def put_hour_windows(
        self, tenant_id: str, hour_id: str, assignment_id: str, speaker: str, windows: list[int]
    ) -> None:
        """Refresh a resolved hour speaker's windows (never resurrects a deleted marker)."""
        try:
            _control().update_item(
                Key={
                    "PK": _pk(tenant_id),
                    "SK": keys.voice_hour_sk(hour_id, assignment_id, speaker),
                },
                UpdateExpression="SET windows = :w, updated_at = :now",
                ConditionExpression="attribute_exists(SK) AND #s = :active",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":w": sorted({int(w) for w in windows}),
                    ":now": now_iso(),
                    ":active": "active",
                },
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    def set_hour_cluster(
        self, tenant_id: str, hour_id: str, assignment_id: str, speaker: str, cluster_id: str
    ) -> None:
        _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.voice_hour_sk(hour_id, assignment_id, speaker)},
            UpdateExpression="SET cluster_id = :c, updated_at = :now",
            ExpressionAttributeValues={":c": cluster_id, ":now": now_iso()},
        )

    def mark_hour_deleted(
        self, tenant_id: str, hour_id: str, assignment_id: str, speaker: str
    ) -> None:
        """Keep the hour speaker as a marker ``{status: deleted}``: windows go, so nothing
        biometric or behavioural remains, and the labels read can still answer ``deleted``."""
        _control().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": keys.voice_hour_sk(hour_id, assignment_id, speaker),
                "item_type": "voice_hour_speaker",
                "tenant_id": tenant_id,
                "hour_asset_id": hour_id,
                "assignment_id": assignment_id,
                "hour_speaker_id": speaker,
                "status": "deleted",
                "updated_at": now_iso(),
            }
        )

    def delete_hour_row(
        self, tenant_id: str, hour_id: str, assignment_id: str, speaker: str
    ) -> None:
        self.delete_row(tenant_id, keys.voice_hour_sk(hour_id, assignment_id, speaker))

    def update_cluster(
        self,
        tenant_id: str,
        cluster_id: str,
        mutate: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> dict[str, Any] | None:
        """Read, mutate and write a cluster row conditionally on its ``revision``.

        ``mutate`` returns the new row, or ``None`` to write nothing. Raises
        :class:`VoiceRegistryConflict` after :data:`REVISION_ATTEMPTS` lost races.
        """
        for _ in range(REVISION_ATTEMPTS):
            row = self.get_cluster(tenant_id, cluster_id)
            if row is None:
                return None
            revision = int(row.get("revision") or 0)
            updated = mutate(dict(row))
            if updated is None:
                return row
            updated["revision"] = revision + 1
            updated["updated_at"] = now_iso()
            try:
                _control().put_item(
                    Item=_dec(updated),
                    ConditionExpression="#r = :r",
                    ExpressionAttributeNames={"#r": "revision"},
                    ExpressionAttributeValues={":r": revision},
                )
            except ClientError as exc:
                if _conditional_failed(exc):
                    continue
                raise
            return updated
        raise VoiceRegistryConflict(f"voice cluster {cluster_id} kept changing")

    def move_rows(
        self,
        rows: list[dict[str, Any]],
        rekey: Callable[[dict[str, Any]], dict[str, Any]],
    ) -> int:
        """Move rows in pages: each page puts ``rekey(row)`` and deletes ``row`` together.

        Takes no tenant: every row already carries its tenant partition key.
        """
        moved = 0
        for start in range(0, len(rows), MOVE_PAGE):
            actions: list[dict[str, Any]] = []
            for row in rows[start : start + MOVE_PAGE]:
                new = rekey(dict(row))
                if new["SK"] == row["SK"]:
                    continue
                actions.append({"Put": {"Item": new}})
                actions.append({"Delete": {"Key": {"PK": row["PK"], "SK": row["SK"]}}})
            if actions:
                self._transact(actions)
                moved += len(actions) // 2
        return moved

    def put_person(self, tenant_id: str, person_id: str, cluster_id: str) -> None:
        _control().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": keys.voice_person_sk(person_id, cluster_id),
                "item_type": "voice_person",
                "tenant_id": tenant_id,
                "person_id": person_id,
                "cluster_id": cluster_id,
            }
        )

    def delete_person(self, tenant_id: str, person_id: str, cluster_id: str) -> None:
        self.delete_row(tenant_id, keys.voice_person_sk(person_id, cluster_id))

    def _put_link(
        self,
        tenant_id: str,
        prefix_sk: Callable[[str, str], str],
        a: str,
        b: str,
        kind: str,
        extra: dict[str, Any],
    ) -> None:
        for low, high in ((a, b), (b, a)):
            _control().put_item(
                Item=_dec(
                    {
                        "PK": _pk(tenant_id),
                        "SK": prefix_sk(low, high),
                        "item_type": kind,
                        "tenant_id": tenant_id,
                        "cluster_id": low,
                        "other_cluster_id": high,
                        "created_at": now_iso(),
                        **extra,
                    }
                )
            )

    def put_cooc(self, tenant_id: str, a: str, b: str, *, hour_id: str) -> None:
        """Record that two clusters' hour speakers shared a window (both directions)."""
        if a == b or self._get(tenant_id, keys.voice_cooc_sk(a, b)) is not None:
            return
        self._put_link(tenant_id, keys.voice_cooc_sk, a, b, "voice_cooc", {"hour": hour_id})

    def put_notsame(self, tenant_id: str, a: str, b: str, *, decided_by: str, reason: str) -> None:
        """Record a "keep distinct" decision or a split (both directions)."""
        if a == b:
            return
        self._put_link(
            tenant_id,
            keys.voice_notsame_sk,
            a,
            b,
            "voice_notsame",
            {"decided_by": decided_by, "reason": reason},
        )

    def links(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        """The cluster's cannot-link rows (its own direction of each pair)."""
        rows = list(self._query(tenant_id, keys.voice_cooc_prefix(cluster_id)))
        rows += list(self._query(tenant_id, keys.voice_notsame_prefix(cluster_id)))
        return rows

    def delete_links(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        """Delete every cannot-link row of the cluster, both directions; returns its own."""
        rows = self.links(tenant_id, cluster_id)
        for row in rows:
            other = str(row.get("other_cluster_id") or "")
            builder = (
                keys.voice_cooc_sk if row["item_type"] == "voice_cooc" else keys.voice_notsame_sk
            )
            self.delete_row(tenant_id, row["SK"])
            if other:
                self.delete_row(tenant_id, builder(other, cluster_id))
        return rows

    # ------------------------------------------------------------------ proposals

    def put_proposal(
        self,
        tenant_id: str,
        *,
        kind: str,
        a: str,
        b: str = "",
        score: float | None = None,
        evidence: dict[str, Any] | None = None,
        identity: tuple[str, ...] = (),
    ) -> str | None:
        """Raise a proposal once (deterministic id). Returns its id, or ``None`` if open already."""
        pid = proposal_id(kind, *(identity or tuple(sorted(x for x in (a, b) if x))))
        item = _dec(
            {
                "PK": _pk(tenant_id),
                "SK": keys.voice_proposal_sk(pid),
                "item_type": "voice_proposal",
                "tenant_id": tenant_id,
                "proposal_id": pid,
                "kind": kind,
                "a": a,
                "b": b or None,
                "score": score,
                "evidence": evidence or None,
                "status": "open",
                "created_at": now_iso(),
            }
        )
        try:
            _control().put_item(Item=item, ConditionExpression="attribute_not_exists(SK)")
        except ClientError as exc:
            if _conditional_failed(exc):
                return None
            raise
        # person-faces the review queue learns of every new proposal, whichever
        # route or worker raised it. Never raises; sweeper pass 8 retries a failed publish.
        proposal_outbox.publish_open(tenant_id, item)
        return pid

    def list_proposals(
        self, tenant_id: str, *, status: str | None = "open"
    ) -> list[dict[str, Any]]:
        extra: dict[str, Any] = {}
        if status:
            extra = {"FilterExpression": Attr("status").eq(status)}
        rows = list(self._query(tenant_id, keys.VOICEPROPOSAL, **extra))
        return sorted(rows, key=lambda r: str(r.get("created_at") or ""))

    def get_proposal(self, tenant_id: str, pid: str) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.voice_proposal_sk(pid))

    def decide_proposal(self, tenant_id: str, pid: str, *, status: str, decided_by: str) -> bool:
        """Close an open proposal. ``False`` when it was already closed.

        person-faces a successful close publishes ``IdentityProposalClosed`` with the
        new status as its outcome, so expiry (``expire_oldest``) and a decision on the
        voices route both close the review item.
        """
        try:
            response = _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.voice_proposal_sk(pid)},
                # close_pending until IdentityProposalClosed is published (outbox).
                UpdateExpression=(
                    "SET #s = :s, decided_by = :by, decided_at = :now, close_pending = :t"
                ),
                ConditionExpression="#s = :open",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues={
                    ":s": status,
                    ":by": decided_by,
                    ":now": now_iso(),
                    ":open": "open",
                    ":t": True,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        closed = response.get("Attributes") or {
            "PK": _pk(tenant_id),
            "SK": keys.voice_proposal_sk(pid),
            "proposal_id": pid,
            "item_type": "voice_proposal",
        }
        proposal_outbox.publish_close_and_confirm(tenant_id, closed, status, decided_by=decided_by)
        return True

    def expire_oldest(self, tenant_id: str, *, keep: int) -> int:
        """Close the oldest open ``same_voice`` proposals until at most ``keep`` stay open."""
        open_rows = self.list_proposals(tenant_id)
        excess = len(open_rows) - keep
        expired = 0
        for row in open_rows:
            if excess <= 0:
                break
            if row.get("kind") != "same_voice":
                continue
            if self.decide_proposal(
                tenant_id, str(row["proposal_id"]), status="expired", decided_by="voice-registry"
            ):
                expired += 1
                excess -= 1
        return expired

    # ------------------------------------------------------------------ purge

    def delete_prefixes(self, tenant_id: str, prefixes: tuple[str, ...]) -> int:
        """Delete every row of the tenant under each prefix. Returns how many."""
        deleted = 0
        with _control().batch_writer() as batch:
            for prefix in prefixes:
                for row in list(self._query(tenant_id, prefix, ProjectionExpression="PK, SK")):
                    batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                    deleted += 1
        return deleted
