"""Rows of the tenant face-cluster registry on ``entities-control`` (person-faces).

Every row lives under ``PK = TENANT#{tenant_id}`` with a sort key from
:mod:`infra.identity_keys` (``FACECLUSTER#``, ``FACECONTRIB#``, ``FACEVEC#`` …). The
properties the registry depends on are enforced here, as the voice registry's are:

* **A mint is one transaction**: the face's ``FACEHOURREF#`` row is created
  conditionally together with the cluster, its contribution, its membership and the
  asset pointers, so a retried resolve finds the ref row and converges instead of
  minting a second cluster. The vectors are indexed after it, with ``vector_pending``
  set until their ``FACEVEC#`` rows exist.
* **Cluster rows update conditionally** on ``revision``; three lost races raise
  :class:`FaceRegistryConflict`.
* **Cannot-link rows are written in both directions**, so a cluster's rows are one
  prefix query and a merge can carry them to the survivor.

Rekognition face ids and crop keys are biometric references: every deletion path removes
the vectors first and the rows second.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Iterator
from decimal import Decimal
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError

from shared_utilities import entity_keys as ek

from . import identity_keys as keys
from . import proposal_outbox
from .voice_registry_repository import (
    _cancelled_on_condition,
    _conditional_failed,
    _dec,
    _marshal,
    now_iso,
    plain,
)

__all__ = [
    "MOVE_PAGE",
    "RECENT_MINT_SECONDS",
    "FaceRegistryConflict",
    "FaceRegistryRepository",
    "face_proposal_id",
    "now_iso",
    "plain",
]

_resource: Any = None
_plain_client: Any = None

#: Rows per merge or split page (a put and a delete per row in one transaction; 25 is
#: the TransactWriteItems ceiling of 100 actions with room to spare).
MOVE_PAGE = 25
#: Conditional cluster updates attempted before :class:`FaceRegistryConflict`.
REVISION_ATTEMPTS = 3
#: How long a minted cluster stays on the lease row's recent-mints list (seconds).
RECENT_MINT_SECONDS = 120.0


class FaceRegistryConflict(RuntimeError):
    """A cluster row kept changing under a conditional update."""


def _dynamodb() -> Any:
    global _resource  # noqa: PLW0603
    if _resource is None:
        _resource = boto3.resource("dynamodb")
    return _resource


def _control() -> Any:
    return _dynamodb().Table(ek.control_table_name())


def _client() -> Any:
    global _plain_client  # noqa: PLW0603
    if _plain_client is None:
        _plain_client = boto3.client("dynamodb")
    return _plain_client


def _pk(tenant_id: str) -> str:
    return ek.tenant_pk(tenant_id)


def face_proposal_id(kind: str, *parts: str) -> str:
    """A deterministic face proposal id, so raising one question twice is one proposal."""
    digest = hashlib.sha256("|".join((kind, *parts)).encode("utf-8")).hexdigest()
    return f"fp{digest[:22]}"


def _ref_fields(scope: str, assignment_id: str, face: str) -> dict[str, str]:
    return {"scope_asset_id": scope, "assignment_id": assignment_id, "hour_face_id": face}


class FaceRegistryRepository:
    """The registry's rows. Every method takes the tenant; keys never cross tenants."""

    # ------------------------------------------------------------------ reads

    def _query(self, tenant_id: str, prefix: str, **extra: Any) -> Iterator[dict[str, Any]]:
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
        return self._get(tenant_id, keys.face_cluster_sk(cluster_id))

    def get_clusters(self, tenant_id: str, cluster_ids: list[str]) -> dict[str, dict[str, Any]]:
        wanted = list(dict.fromkeys(c for c in cluster_ids if c))
        found: dict[str, dict[str, Any]] = {}
        table = _control()
        for start in range(0, len(wanted), 100):
            request = {
                table.name: {
                    "Keys": [
                        {"PK": _pk(tenant_id), "SK": keys.face_cluster_sk(c)}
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
        from domain.face_registry import TOMBSTONE_HOPS  # noqa: PLC0415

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

    def refs(self, tenant_id: str, scope: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.face_hour_ref_prefix(scope)))

    def get_ref(
        self, tenant_id: str, scope: str, assignment_id: str, face: str
    ) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.face_hour_ref_sk(scope, assignment_id, face))

    def contributions(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.face_contrib_prefix(cluster_id)))

    def get_contribution(
        self, tenant_id: str, cluster_id: str, scope: str, assignment_id: str, face: str
    ) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.face_contrib_sk(cluster_id, scope, assignment_id, face))

    def members(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.fc_member_prefix(cluster_id)))

    def get_member(
        self, tenant_id: str, cluster_id: str, scope: str, assignment_id: str, face: str
    ) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.fc_member_sk(cluster_id, scope, assignment_id, face))

    def vector_cluster(self, tenant_id: str, face_id: str) -> str:
        row = self._get(tenant_id, keys.face_vec_sk(face_id)) or {}
        return str(row.get("cluster_id") or "")

    def vector_clusters(self, tenant_id: str, face_ids: list[str]) -> dict[str, str]:
        """``{face id: cluster id}`` through ``FACEVEC#`` (BatchGetItem pages of 100)."""
        wanted = list(dict.fromkeys(f for f in face_ids if f))
        found: dict[str, str] = {}
        table = _control()
        for start in range(0, len(wanted), 100):
            request = {
                table.name: {
                    "Keys": [
                        {"PK": _pk(tenant_id), "SK": keys.face_vec_sk(f)}
                        for f in wanted[start : start + 100]
                    ],
                    "ConsistentRead": True,
                }
            }
            while request:
                response = _dynamodb().batch_get_item(RequestItems=request)
                for item in response.get("Responses", {}).get(table.name, []):
                    found[str(item["face_id"])] = str(item.get("cluster_id") or "")
                request = response.get("UnprocessedKeys") or {}
        return found

    def all_vectors(self, tenant_id: str) -> set[str]:
        return {
            str(row.get("face_id") or "")
            for row in self._query(tenant_id, keys.FACEVEC, ProjectionExpression="face_id")
        }

    def person_clusters(self, tenant_id: str, person_id: str) -> list[str]:
        return [
            str(row["cluster_id"])
            for row in self._query(tenant_id, keys.face_person_prefix(person_id))
        ]

    def asset_pointers(self, tenant_id: str, asset_id: str) -> list[dict[str, Any]]:
        return list(self._query(tenant_id, keys.face_asset_prefix(asset_id)))

    def clusters(self, tenant_id: str) -> Iterator[dict[str, Any]]:
        return self._query(tenant_id, keys.FACECLUSTER)

    def blocked(self, tenant_id: str, cluster_a: str, cluster_b: str) -> str:
        """``cooccurred``, ``not_same`` or ``""``."""
        if self._get(tenant_id, keys.face_cooc_sk(cluster_a, cluster_b)) is not None:
            return "cooccurred"
        if self._get(tenant_id, keys.face_notsame_sk(cluster_a, cluster_b)) is not None:
            return "not_same"
        return ""

    def not_person(self, tenant_id: str, cluster_id: str) -> set[str]:
        return {
            str(row.get("person_id") or "")
            for row in self._query(tenant_id, keys.face_notperson_prefix(cluster_id))
        }

    def counters(self, tenant_id: str) -> dict[str, Any]:
        return self._get(tenant_id, keys.face_counter_sk()) or {}

    # ------------------------------------------------------------------ counter

    def next_number(self, tenant_id: str) -> int:
        response = _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_counter_sk()},
            UpdateExpression="ADD #n :one SET item_type = :type, tenant_id = :tenant",
            ExpressionAttributeNames={"#n": "n"},
            ExpressionAttributeValues={":one": 1, ":type": "face_counter", ":tenant": tenant_id},
            ReturnValues="UPDATED_NEW",
        )
        return int(response["Attributes"]["n"])

    def add_active(self, tenant_id: str, delta: int) -> None:
        _control().update_item(
            Key={"PK": _pk(tenant_id), "SK": keys.face_counter_sk()},
            UpdateExpression="ADD active :d SET item_type = :type, tenant_id = :tenant",
            ExpressionAttributeValues={
                ":d": int(delta),
                ":type": "face_counter",
                ":tenant": tenant_id,
            },
        )

    # ------------------------------------------------------------------ the mint lease

    def acquire_lease(
        self, tenant_id: str, *, owner: str, now_epoch: float, lease_seconds: float
    ) -> bool:
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_cluster_lease_sk()},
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
                    ":type": "face_cluster_lease",
                    ":tenant": tenant_id,
                },
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        return True

    def release_lease(self, tenant_id: str, *, owner: str) -> None:
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_cluster_lease_sk()},
                UpdateExpression="SET expires_at_epoch = :zero",
                ConditionExpression="#owner = :owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":owner": owner, ":zero": Decimal("0")},
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    def recent_mints(self, tenant_id: str, *, now_epoch: float) -> list[dict[str, str]]:
        """``[{cluster_id, crop_key}]`` minted in the last :data:`RECENT_MINT_SECONDS`."""
        row = self._get(tenant_id, keys.face_cluster_lease_sk()) or {}
        cutoff = now_epoch - RECENT_MINT_SECONDS
        return [
            {"cluster_id": str(e.get("cluster_id")), "crop_key": str(e.get("crop_key") or "")}
            for e in row.get("recent") or []
            if float(e.get("minted_at_epoch") or 0) >= cutoff and e.get("cluster_id")
        ]

    def record_recent_mints(
        self, tenant_id: str, *, owner: str, mints: list[dict[str, str]], now_epoch: float
    ) -> None:
        if not mints:
            return
        row = self._get(tenant_id, keys.face_cluster_lease_sk()) or {}
        cutoff = now_epoch - RECENT_MINT_SECONDS
        recent = [
            e for e in row.get("recent") or [] if float(e.get("minted_at_epoch") or 0) >= cutoff
        ]
        recent += [
            {
                "cluster_id": m["cluster_id"],
                "crop_key": m.get("crop_key") or "",
                "minted_at_epoch": Decimal(str(round(now_epoch, 3))),
            }
            for m in mints
        ]
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_cluster_lease_sk()},
                UpdateExpression="SET recent = :recent",
                ConditionExpression="#owner = :owner",
                ExpressionAttributeNames={"#owner": "owner"},
                ExpressionAttributeValues={":recent": recent, ":owner": owner},
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    # ------------------------------------------------------------------ items

    def ref_item(
        self,
        tenant_id: str,
        *,
        scope: str,
        assignment_id: str,
        face: str,
        cluster_id: str,
        frames: list[int],
        source_asset_id: str,
    ) -> dict[str, Any]:
        return {
            "PK": _pk(tenant_id),
            "SK": keys.face_hour_ref_sk(scope, assignment_id, face),
            "item_type": "face_hour_ref",
            "tenant_id": tenant_id,
            **_ref_fields(scope, assignment_id, face),
            "cluster_id": cluster_id,
            "frames": sorted({int(f) for f in frames}),
            "source_asset_id": source_asset_id,
            "status": "active",
            "updated_at": now_iso(),
        }

    def contribution_item(
        self,
        tenant_id: str,
        *,
        cluster_id: str,
        scope: str,
        assignment_id: str,
        face: str,
        face_ids: list[str],
        crop_keys: list[str],
        screen_ms: int,
        frames: list[int],
        source_asset_id: str,
        seen_at: str,
    ) -> dict[str, Any]:
        return {
            "PK": _pk(tenant_id),
            "SK": keys.face_contrib_sk(cluster_id, scope, assignment_id, face),
            "item_type": "face_contribution",
            "tenant_id": tenant_id,
            "cluster_id": cluster_id,
            **_ref_fields(scope, assignment_id, face),
            "face_ids": list(face_ids),
            "crop_keys": list(crop_keys),
            "screen_ms": int(screen_ms),
            "frames": sorted({int(f) for f in frames})[:2000],
            "source_asset_id": source_asset_id,
            "seen_at": seen_at,
        }

    def member_item(
        self,
        tenant_id: str,
        *,
        cluster_id: str,
        scope: str,
        assignment_id: str,
        face: str,
        source_asset_id: str,
        seen_at: str,
    ) -> dict[str, Any]:
        return {
            "PK": _pk(tenant_id),
            "SK": keys.fc_member_sk(cluster_id, scope, assignment_id, face),
            "item_type": "face_member",
            "tenant_id": tenant_id,
            "cluster_id": cluster_id,
            **_ref_fields(scope, assignment_id, face),
            "source_asset_id": source_asset_id,
            "seen_at": seen_at,
        }

    def pointer_items(
        self, tenant_id: str, *, scope: str, assignment_id: str, face: str, source: str
    ) -> list[dict[str, Any]]:
        return [
            {
                "PK": _pk(tenant_id),
                "SK": keys.face_asset_sk(asset_id, scope, assignment_id, face),
                "item_type": "face_asset_pointer",
                "tenant_id": tenant_id,
                "asset_id": asset_id,
                **_ref_fields(scope, assignment_id, face),
                "source_asset_id": source,
            }
            for asset_id in dict.fromkeys(a for a in (scope, source) if a)
        ]

    def vector_item(
        self,
        tenant_id: str,
        *,
        face_id: str,
        cluster_id: str,
        scope: str,
        assignment_id: str,
        face: str,
    ) -> dict[str, Any]:
        return {
            "PK": _pk(tenant_id),
            "SK": keys.face_vec_sk(face_id),
            "item_type": "face_vector",
            "tenant_id": tenant_id,
            "face_id": face_id,
            "cluster_id": cluster_id,
            **_ref_fields(scope, assignment_id, face),
        }

    # ------------------------------------------------------------------ writes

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

    def resolve_rows(
        self,
        *,
        cluster: dict[str, Any] | None,
        ref: dict[str, Any],
        contribution: dict[str, Any],
        member: dict[str, Any],
        pointers: list[dict[str, Any]],
    ) -> bool:
        """Write a mint (``cluster`` given) or a join in one transaction, all or nothing.

        ``False`` when the face was already resolved under this assignment (a retry):
        nothing was written.
        """
        actions: list[dict[str, Any]] = [
            {"Put": {"Item": ref, "ConditionExpression": "attribute_not_exists(SK)"}},
            {"Put": {"Item": contribution}},
            {"Put": {"Item": member}},
            *({"Put": {"Item": item}} for item in pointers),
        ]
        if cluster is not None:
            actions.insert(
                1, {"Put": {"Item": cluster, "ConditionExpression": "attribute_not_exists(SK)"}}
            )
        try:
            self._transact(actions)
        except ClientError as exc:
            if _cancelled_on_condition(exc):
                return False
            raise
        return True

    def put_row(self, item: dict[str, Any]) -> None:
        _control().put_item(Item=_dec(item))

    def put_rows(self, items: list[dict[str, Any]]) -> None:
        with _control().batch_writer() as batch:
            for item in items:
                batch.put_item(Item=_dec(item))

    def has_prefix(self, tenant_id: str, prefix: str) -> bool:
        """Whether any row of the tenant's partition has an SK starting with *prefix*."""
        response = _control().query(
            KeyConditionExpression=Key("PK").eq(_pk(tenant_id)) & Key("SK").begins_with(prefix),
            ProjectionExpression="SK",
            Limit=1,
        )
        return bool(response.get("Items"))

    def delete_row(self, tenant_id: str, sk: str) -> None:
        _control().delete_item(Key={"PK": _pk(tenant_id), "SK": sk})

    def delete_rows(self, tenant_id: str, sks: list[str]) -> None:
        with _control().batch_writer() as batch:
            for sk in dict.fromkeys(sks):
                batch.delete_item(Key={"PK": _pk(tenant_id), "SK": sk})

    def set_ref(
        self, tenant_id: str, scope: str, assignment_id: str, face: str, **fields: Any
    ) -> None:
        """Update a ref row's fields (frames, cluster, status) if the row exists."""
        names = {f"#f{i}": name for i, name in enumerate(fields)}
        values = {f":v{i}": _dec(value) for i, value in enumerate(fields.values())}
        sets = ", ".join(f"#f{i} = :v{i}" for i in range(len(fields)))
        try:
            _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_hour_ref_sk(scope, assignment_id, face)},
                UpdateExpression=f"SET {sets}, updated_at = :now",
                ConditionExpression="attribute_exists(SK)",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues={**values, ":now": now_iso()},
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    def mark_ref_deleted(self, tenant_id: str, scope: str, assignment_id: str, face: str) -> None:
        """Keep the face as a marker ``{status: deleted}`` so labels answer ``deleted``."""
        _control().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": keys.face_hour_ref_sk(scope, assignment_id, face),
                "item_type": "face_hour_ref",
                "tenant_id": tenant_id,
                **_ref_fields(scope, assignment_id, face),
                "status": "deleted",
                "updated_at": now_iso(),
            }
        )

    def update_cluster(
        self,
        tenant_id: str,
        cluster_id: str,
        mutate: Callable[[dict[str, Any]], dict[str, Any] | None],
    ) -> dict[str, Any] | None:
        """Read, mutate and write a cluster row conditionally on its ``revision``."""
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
        raise FaceRegistryConflict(f"face cluster {cluster_id} kept changing")

    def move_rows(
        self, rows: list[dict[str, Any]], rekey: Callable[[dict[str, Any]], dict[str, Any]]
    ) -> int:
        """Move rows in pages: each page puts ``rekey(row)`` and deletes ``row`` together.

        Replay-safe: a replayed page finds the loser's rows gone and moves nothing.
        """
        moved = 0
        page = max(1, MOVE_PAGE // 2)
        for start in range(0, len(rows), page):
            actions: list[dict[str, Any]] = []
            for row in rows[start : start + page]:
                new = rekey(dict(row))
                if new["SK"] == row["SK"]:
                    self.put_row(new)
                    continue
                actions.append({"Put": {"Item": new}})
                actions.append({"Delete": {"Key": {"PK": row["PK"], "SK": row["SK"]}}})
            if actions:
                self._transact(actions)
                moved += len(actions) // 2
        return moved

    def repoint_vectors(self, tenant_id: str, face_ids: list[str], cluster_id: str) -> int:
        """Point ``FACEVEC#`` rows at *cluster_id*, in pages of 25. Idempotent."""
        moved = 0
        ids = list(dict.fromkeys(f for f in face_ids if f))
        for start in range(0, len(ids), MOVE_PAGE):
            actions = [
                {
                    "Update": {
                        "Key": {"PK": _pk(tenant_id), "SK": keys.face_vec_sk(face_id)},
                        "UpdateExpression": "SET cluster_id = :c",
                        "ConditionExpression": "attribute_exists(SK)",
                        "ExpressionAttributeValues": {":c": cluster_id},
                    }
                }
                for face_id in ids[start : start + MOVE_PAGE]
            ]
            try:
                self._transact(actions)
                moved += len(actions)
            except ClientError as exc:
                if not _cancelled_on_condition(exc):
                    raise
                for face_id in ids[start : start + MOVE_PAGE]:
                    try:
                        _control().update_item(
                            Key={"PK": _pk(tenant_id), "SK": keys.face_vec_sk(face_id)},
                            UpdateExpression="SET cluster_id = :c",
                            ConditionExpression="attribute_exists(SK)",
                            ExpressionAttributeValues={":c": cluster_id},
                        )
                        moved += 1
                    except ClientError as inner:
                        if not _conditional_failed(inner):
                            raise
        return moved

    def put_person(self, tenant_id: str, person_id: str, cluster_id: str) -> None:
        _control().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": keys.face_person_sk(person_id, cluster_id),
                "item_type": "face_person",
                "tenant_id": tenant_id,
                "person_id": person_id,
                "cluster_id": cluster_id,
            }
        )

    def delete_person(self, tenant_id: str, person_id: str, cluster_id: str) -> None:
        self.delete_row(tenant_id, keys.face_person_sk(person_id, cluster_id))

    def put_not_person(
        self, tenant_id: str, cluster_id: str, person_id: str, *, decided_by: str
    ) -> None:
        _control().put_item(
            Item={
                "PK": _pk(tenant_id),
                "SK": keys.face_notperson_sk(cluster_id, person_id),
                "item_type": "face_not_person",
                "tenant_id": tenant_id,
                "cluster_id": cluster_id,
                "person_id": person_id,
                "decided_by": decided_by,
                "created_at": now_iso(),
            }
        )

    def _put_link(
        self,
        tenant_id: str,
        builder: Callable[[str, str], str],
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
                        "SK": builder(low, high),
                        "item_type": kind,
                        "tenant_id": tenant_id,
                        "cluster_id": low,
                        "other_cluster_id": high,
                        "created_at": now_iso(),
                        **extra,
                    }
                )
            )

    def put_cooc(self, tenant_id: str, a: str, b: str, *, scope: str) -> None:
        """Record that two clusters' faces were seen in one frame (both directions)."""
        if a == b or self._get(tenant_id, keys.face_cooc_sk(a, b)) is not None:
            return
        self._put_link(tenant_id, keys.face_cooc_sk, a, b, "face_cooc", {"scope": scope})

    def put_notsame(self, tenant_id: str, a: str, b: str, *, decided_by: str, reason: str) -> None:
        if a == b:
            return
        self._put_link(
            tenant_id,
            keys.face_notsame_sk,
            a,
            b,
            "face_notsame",
            {"decided_by": decided_by, "reason": reason},
        )

    def links(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        rows = list(self._query(tenant_id, keys.face_cooc_prefix(cluster_id)))
        rows += list(self._query(tenant_id, keys.face_notsame_prefix(cluster_id)))
        return rows

    def delete_links(self, tenant_id: str, cluster_id: str) -> list[dict[str, Any]]:
        """Delete every cannot-link row of the cluster, both directions; returns its own."""
        rows = self.links(tenant_id, cluster_id)
        for row in rows:
            other = str(row.get("other_cluster_id") or "")
            builder = keys.face_cooc_sk if row["item_type"] == "face_cooc" else keys.face_notsame_sk
            self.delete_row(tenant_id, row["SK"])
            if other:
                self.delete_row(tenant_id, builder(other, cluster_id))
        for row in list(self._query(tenant_id, keys.face_notperson_prefix(cluster_id))):
            self.delete_row(tenant_id, row["SK"])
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
        evidence_refs: list[dict[str, Any]] | None = None,
        identity: tuple[str, ...] = (),
        corroborated: bool = False,
        subjects: list[dict[str, Any]] | None = None,
    ) -> str | None:
        """Raise a face proposal once (deterministic id). Returns its id, or ``None``.

        ``kind`` is the short face kind (``match``, ``same_face``, ``bind_conflict``,
        ``name_conflict``, ``voice_bind``); the row carries ``proposal_kind: face.{kind}``.
        """
        pid = face_proposal_id(kind, *(identity or tuple(sorted(x for x in (a, b) if x))))
        item = _dec(
            {
                "PK": _pk(tenant_id),
                "SK": keys.face_proposal_sk(pid),
                "item_type": "face_proposal",
                "proposal_kind": f"face.{kind}",
                "tenant_id": tenant_id,
                "proposal_id": pid,
                "kind": kind,
                "a": a,
                "b": b or None,
                "score": score,
                "evidence": evidence or None,
                "evidence_refs": list(evidence_refs or [])[:24] or None,
                "corroborated": bool(corroborated) or None,
                "subjects": list(subjects or [])[:4] or None,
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
        proposal_outbox.publish_open(tenant_id, item)
        return pid

    def list_proposals(
        self, tenant_id: str, *, status: str | None = "open"
    ) -> list[dict[str, Any]]:
        extra: dict[str, Any] = {}
        if status:
            extra = {"FilterExpression": Attr("status").eq(status)}
        rows = list(self._query(tenant_id, keys.FACEPROPOSAL, **extra))
        return sorted(rows, key=lambda r: str(r.get("created_at") or ""))

    def get_proposal(self, tenant_id: str, pid: str) -> dict[str, Any] | None:
        return self._get(tenant_id, keys.face_proposal_sk(pid))

    def decide_proposal(self, tenant_id: str, pid: str, *, status: str, decided_by: str) -> bool:
        """Close an open face proposal; publishes ``IdentityProposalClosed`` (outbox)."""
        try:
            response = _control().update_item(
                Key={"PK": _pk(tenant_id), "SK": keys.face_proposal_sk(pid)},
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
            "SK": keys.face_proposal_sk(pid),
            "proposal_id": pid,
            "item_type": "face_proposal",
        }
        proposal_outbox.publish_close_and_confirm(tenant_id, closed, status, decided_by=decided_by)
        return True

    def expire_oldest(self, tenant_id: str, *, keep: int) -> int:
        """Close the oldest open ``same_face`` proposals until at most ``keep`` stay open."""
        open_rows = self.list_proposals(tenant_id)
        excess = len(open_rows) - keep
        expired = 0
        for row in open_rows:
            if excess <= 0:
                break
            if row.get("kind") != "same_face":
                continue
            if self.decide_proposal(
                tenant_id, str(row["proposal_id"]), status="expired", decided_by="face-registry"
            ):
                expired += 1
                excess -= 1
        return expired

    # ------------------------------------------------------------------ purge

    def delete_prefixes(self, tenant_id: str, prefixes: tuple[str, ...]) -> int:
        deleted = 0
        with _control().batch_writer() as batch:
            for prefix in prefixes:
                for row in list(self._query(tenant_id, prefix, ProjectionExpression="PK, SK")):
                    batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
                    deleted += 1
        return deleted
