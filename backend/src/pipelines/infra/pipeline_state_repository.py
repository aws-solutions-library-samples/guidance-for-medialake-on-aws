"""Platform-side access to the pipeline state store (spec pipeline-state-live-entities).

The store is the ``pipeline-trigger-state`` table (key layout in
:mod:`domain.state_keys`) plus the ``pipeline-state/{t}/{p}/`` prefix of the
pipeline data bucket for documents over 128 KiB. Nodes read and write their
state through ``ctx.state`` in the node middleware, under their own pipeline role;
this module is what the platform Lambdas use:

- the pipelines API's read-only inspection routes (group listing with the
  ``{shard, after_gk}`` cursor, document listing, one document with its overflow
  body);
- the deploy worker's lifecycle sweeps: an old epoch's namespace and the step rows
  of node instances removed from the graph, each bounded by a deadline;
- erasure: one pipeline (undeploy with ``final_status == "deleted"``) and
  one tenant.

Nothing here writes a state document: the platform only reads and deletes them.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from botocore.exceptions import ClientError
from domain.state_keys import (
    AFTER_GROUP,
    MAX_PARTITIONS,
    SCOPE_EXECUTION,
    SCOPE_PIPELINE,
    SCOPE_STEP,
    execution_doc_prefix,
    overflow_prefix,
    pipeline_doc_prefix,
    pipeline_group_prefix,
    shard_for,
    state_pk,
    state_pks,
    step_doc_prefix,
    step_group_prefix,
    trigger_pk,
)

#: Above every character a group key or name may hold (``DEL``), so
#: ``BETWEEN :lo AND prefix + _HIGH`` stays inside one prefix.
_HIGH = "\x7f"
#: A ``Query`` page while listing groups (rows, not groups).
_GROUP_PAGE_ROWS = 200
#: ``BatchWriteItem`` takes at most 25 requests.
_BATCH = 25
#: Unprocessed-item retries before a batch is given up as incomplete.
_BATCH_RETRIES = 5
#: ``DeleteObjects`` takes at most 1,000 keys.
_S3_DELETE_BATCH = 1000
#: The leftover pass of a tenant erasure.
_ERASE_SCAN_SEGMENTS = 4


class StateCursorError(ValueError):
    """A cursor that does not decode, or names rows outside the addressed scope."""


class StateOverflowError(RuntimeError):
    """An overflow body is missing or fails its checksum."""


@dataclass
class GroupSummary:
    """One group of the pipeline or step scope, as the inspection API lists it."""

    gk: str
    group: str
    documents: int = 0
    updated_at: str = ""


@dataclass
class SweepResult:
    """What a sweep or erasure deleted, and whether it finished inside its budget."""

    rows: int = 0
    objects: int = 0
    complete: bool = True
    errors: list[str] = field(default_factory=list)

    def merge(self, other: SweepResult) -> None:
        self.rows += other.rows
        self.objects += other.objects
        self.complete = self.complete and other.complete
        self.errors.extend(other.errors)


def _now_epoch() -> int:
    return int(time.time())


def _is_expired(item: dict[str, Any], now: int) -> bool:
    """TTL deletion lags by days; a row past its ``ttl`` reads as absent."""
    ttl = item.get("ttl")
    try:
        return ttl is not None and int(ttl) <= now
    except (TypeError, ValueError):
        return False


def _gk_of(item: dict[str, Any], prefix: str) -> str:
    gk = item.get("gk")
    if gk:
        return str(gk)
    rest = str(item.get("SK", ""))[len(prefix) :]
    return rest.split("#", 1)[0]


class PipelineStateRepository:
    """Reads, sweeps and erases pipeline state rows and their overflow objects."""

    def __init__(
        self,
        table_name: str,
        *,
        bucket: str = "",
        dynamodb_resource: Any = None,
        s3_client: Any = None,
    ) -> None:
        if not table_name:
            raise ValueError("TRIGGER_STATE_TABLE is not configured")
        region = os.environ.get("AWS_REGION", "us-east-1")
        resource = dynamodb_resource or boto3.resource("dynamodb", region_name=region)
        self._table = resource.Table(table_name)
        self._bucket = bucket
        self._s3_client = s3_client

    @property
    def _s3(self) -> Any:
        if self._s3_client is None:
            self._s3_client = boto3.client("s3")
        return self._s3_client

    # ------------------------------------------------------------------
    # Inspection (read-only API)
    # ------------------------------------------------------------------

    def list_groups(
        self,
        tenant_id: str,
        pipeline_id: str,
        *,
        partitions: int,
        scope: str,
        ns: str,
        instance_id: str = "",
        limit: int = 25,
        cursor: dict[str, Any] | None = None,
        now: int | None = None,
    ) -> tuple[list[GroupSummary], dict[str, Any] | None]:
        """Groups of the pipeline or step scope, ``limit`` groups per page.

        Shards are read in order ``0 … partitions-1``. A group's rows are
        contiguous in the sort key, so the reader de-duplicates by ``gk`` while it
        pages and keeps paging until it holds ``limit`` groups or the last shard
        ends. The cursor ``{shard, after_gk}`` resumes after the last group
        returned (``SK > …#G#{after_gk}#~``), so a group is never repeated or split.
        Group order is by ``gk`` within a shard, not global.
        """
        if scope == SCOPE_PIPELINE:
            prefix = pipeline_group_prefix(ns)
        elif scope == SCOPE_STEP:
            if not instance_id:
                raise ValueError("the step scope needs an instance id")
            prefix = step_group_prefix(ns, instance_id)
        else:
            raise ValueError(f"scope {scope!r} has no groups")
        now = _now_epoch() if now is None else now
        shard = int((cursor or {}).get("shard", 0))
        after_gk = str((cursor or {}).get("after_gk", "") or "")
        if not 0 <= shard < max(1, partitions):
            raise StateCursorError("cursor shard is outside this pipeline's partitions")

        groups: list[GroupSummary] = []
        while shard < partitions:
            low = f"{prefix}{after_gk}#{AFTER_GROUP}" if after_gk else prefix
            kwargs: dict[str, Any] = {
                "KeyConditionExpression": Key("PK").eq(state_pk(tenant_id, pipeline_id, shard))
                & Key("SK").between(low, f"{prefix}{_HIGH}"),
                "ConsistentRead": True,
                "Limit": _GROUP_PAGE_ROWS,
                "ProjectionExpression": "SK, gk, #g, updated_at, #t",
                "ExpressionAttributeNames": {"#g": "group", "#t": "ttl"},
            }
            current: GroupSummary | None = groups[-1] if groups else None
            while True:
                resp = self._table.query(**kwargs)
                for item in resp.get("Items", []):
                    if _is_expired(item, now):
                        continue
                    gk = _gk_of(item, prefix)
                    if current is None or current.gk != gk:
                        if len(groups) == limit:
                            # A (limit+1)-th group: the page is full and complete.
                            return groups, {"shard": shard, "after_gk": groups[-1].gk}
                        current = GroupSummary(gk=gk, group=str(item.get("group") or gk))
                        groups.append(current)
                    current.documents += 1
                    current.updated_at = max(current.updated_at, str(item.get("updated_at", "")))
                last = resp.get("LastEvaluatedKey")
                if not last:
                    break
                kwargs["ExclusiveStartKey"] = last
            shard += 1
            after_gk = ""
            if len(groups) == limit:
                return groups, ({"shard": shard, "after_gk": ""} if shard < partitions else None)
        return groups, None

    def list_documents(
        self,
        tenant_id: str,
        pipeline_id: str,
        *,
        partitions: int,
        scope: str,
        ns: str,
        gk: str = "",
        instance_id: str = "",
        execution_id: str = "",
        prefix: str = "",
        limit: int = 25,
        exclusive_start_key: dict[str, Any] | None = None,
        now: int | None = None,
    ) -> tuple[list[dict[str, Any]], dict[str, Any] | None]:
        """Document rows of one group (or one execution, or the trigger partition).

        Returns the raw rows (summaries are shaped by the route) and DynamoDB's
        ``LastEvaluatedKey``. Expired rows are dropped.
        """
        pk, sk_prefix = self.address(
            tenant_id,
            pipeline_id,
            partitions=partitions,
            scope=scope,
            ns=ns,
            gk=gk,
            instance_id=instance_id,
            execution_id=execution_id,
        )
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix + prefix),
            "ConsistentRead": True,
            "Limit": limit,
        }
        if exclusive_start_key:
            kwargs["ExclusiveStartKey"] = exclusive_start_key
        resp = self._table.query(**kwargs)
        now = _now_epoch() if now is None else now
        items = [i for i in resp.get("Items", []) if not _is_expired(i, now)]
        return items, resp.get("LastEvaluatedKey")

    def get_document(
        self,
        tenant_id: str,
        pipeline_id: str,
        *,
        partitions: int,
        scope: str,
        ns: str,
        name: str,
        gk: str = "",
        instance_id: str = "",
        execution_id: str = "",
        trigger_sk: str = "",
        now: int | None = None,
    ) -> dict[str, Any] | None:
        """One row (``None`` when absent or expired)."""
        if scope == "trigger":
            key = {"PK": trigger_pk(tenant_id, pipeline_id), "SK": trigger_sk}
        else:
            pk, sk_prefix = self.address(
                tenant_id,
                pipeline_id,
                partitions=partitions,
                scope=scope,
                ns=ns,
                gk=gk,
                instance_id=instance_id,
                execution_id=execution_id,
            )
            key = {"PK": pk, "SK": sk_prefix + name}
        item = self._table.get_item(Key=key, ConsistentRead=True).get("Item")
        if not item or _is_expired(item, _now_epoch() if now is None else now):
            return None
        return item

    def read_overflow(self, overflow_uri: str, expected_sha256: str) -> dict[str, Any]:
        """The JSON body of an overflowed document, checksum-verified."""
        if not overflow_uri.startswith("s3://"):
            raise StateOverflowError("overflow uri is not an s3 uri")
        bucket, _, key = overflow_uri[len("s3://") :].partition("/")
        try:
            body = self._s3.get_object(Bucket=bucket, Key=key)["Body"].read()
        except ClientError as exc:
            raise StateOverflowError(f"overflow body unreadable: {exc}") from exc
        if expected_sha256 and hashlib.sha256(body).hexdigest() != expected_sha256:
            raise StateOverflowError("overflow body does not match its checksum")
        value = json.loads(body)
        if not isinstance(value, dict):
            raise StateOverflowError("overflow body is not a JSON object")
        return value

    @staticmethod
    def address(
        tenant_id: str,
        pipeline_id: str,
        *,
        partitions: int,
        scope: str,
        ns: str,
        gk: str = "",
        instance_id: str = "",
        execution_id: str = "",
    ) -> tuple[str, str]:
        """``(PK, SK prefix)`` of the documents of one group / execution / trigger."""
        if scope == SCOPE_PIPELINE:
            return state_pk(tenant_id, pipeline_id, shard_for(gk, partitions)), (
                pipeline_doc_prefix(ns, gk)
            )
        if scope == SCOPE_STEP:
            return state_pk(tenant_id, pipeline_id, shard_for(gk, partitions)), (
                step_doc_prefix(ns, instance_id, gk)
            )
        if scope == SCOPE_EXECUTION:
            return state_pk(tenant_id, pipeline_id, shard_for(execution_id, partitions)), (
                execution_doc_prefix(execution_id)
            )
        if scope == "trigger":
            return trigger_pk(tenant_id, pipeline_id), "TS#"
        raise ValueError(f"unknown state scope {scope!r}")

    # ------------------------------------------------------------------
    # Lifecycle sweeps (deploy worker)
    # ------------------------------------------------------------------

    def sweep_namespace(
        self, tenant_id: str, pipeline_id: str, ns: str, *, deadline: float
    ) -> SweepResult:
        """Delete every pipeline- and step-scope row of ``ns`` and their overflow bodies.

        Queries all 16 possible shards: the shard count may have changed with the
        epoch. ``deadline`` is on :func:`time.monotonic`'s scale; whatever is left
        when it passes expires by TTL and is unreachable meanwhile, because no
        compiled context names the old namespace.
        """
        prefixes = (f"PS#{ns}#", f"SS#{ns}#")
        return self._sweep_prefixes(tenant_id, pipeline_id, prefixes, deadline=deadline)

    def sweep_step_instances(
        self,
        tenant_id: str,
        pipeline_id: str,
        ns: str,
        instance_ids: Iterable[str],
        *,
        deadline: float,
    ) -> SweepResult:
        """Delete the step-scope rows of node instances no longer in the graph."""
        prefixes = tuple(f"SS#{ns}#I#{iid}#" for iid in sorted(set(instance_ids)) if iid)
        if not prefixes:
            return SweepResult()
        return self._sweep_prefixes(tenant_id, pipeline_id, prefixes, deadline=deadline)

    def _sweep_prefixes(
        self,
        tenant_id: str,
        pipeline_id: str,
        prefixes: tuple[str, ...],
        *,
        deadline: float,
    ) -> SweepResult:
        result = SweepResult()
        for pk in state_pks(tenant_id, pipeline_id, MAX_PARTITIONS):
            for sk_prefix in prefixes:
                if time.monotonic() >= deadline:
                    result.complete = False
                    return result
                condition = Key("PK").eq(pk) & Key("SK").begins_with(sk_prefix)
                result.merge(self._delete_query(condition, deadline=deadline))
                if not result.complete:
                    return result
        return result

    # ------------------------------------------------------------------
    # Erasure
    # ------------------------------------------------------------------

    def erase_pipeline(
        self, tenant_id: str, pipeline_id: str, *, deadline: float | None = None
    ) -> SweepResult:
        """Delete the trigger partition, every possible state shard and the S3 prefix.

        All 16 shards, not the declared count: an earlier epoch may have used a
        different ``partitions``, and an empty shard costs one tiny ``Query``.
        """
        deadline = float("inf") if deadline is None else deadline
        result = SweepResult()
        partitions = [trigger_pk(tenant_id, pipeline_id)] + state_pks(
            tenant_id, pipeline_id, MAX_PARTITIONS
        )
        for pk in partitions:
            result.merge(self._delete_query(Key("PK").eq(pk), deadline=deadline))
            if not result.complete:
                return result
        result.merge(self._delete_s3_prefix(overflow_prefix(tenant_id, pipeline_id), deadline))
        return result

    def erase_tenant(
        self, tenant_id: str, pipeline_ids: Iterable[str], *, deadline: float | None = None
    ) -> SweepResult:
        """Erase every pipeline id the tenant ever had, then a leftover pass.

        ``pipeline_ids`` must include deleted pipelines (their ids survive in the
        pipelines table's name-history tombstones). The leftover pass is a
        tenant-filtered parallel ``Scan`` plus a listing of ``pipeline-state/{t}/``:
        the completeness check, not the main path.
        """
        deadline = float("inf") if deadline is None else deadline
        result = SweepResult()
        for pipeline_id in sorted({p for p in pipeline_ids if p}):
            result.merge(self.erase_pipeline(tenant_id, pipeline_id, deadline=deadline))
            if not result.complete:
                return result
        for segment in range(_ERASE_SCAN_SEGMENTS):
            result.merge(self._delete_scan_segment(tenant_id, segment, deadline=deadline))
            if not result.complete:
                return result
        result.merge(self._delete_s3_prefix(f"pipeline-state/{tenant_id}/", deadline))
        return result

    # ------------------------------------------------------------------
    # Delete helpers
    # ------------------------------------------------------------------

    def _delete_query(self, condition: Any, *, deadline: float) -> SweepResult:
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": condition,
            "ProjectionExpression": "PK, SK, overflow_uri",
        }
        return self._delete_pages(self._pages(self._table.query, kwargs), deadline=deadline)

    def _delete_scan_segment(self, tenant_id: str, segment: int, *, deadline: float) -> SweepResult:
        """One segment of the tenant-filtered leftover pass of :meth:`erase_tenant`."""
        return self._delete_pages(self._tenant_scan_pages(tenant_id, segment), deadline=deadline)

    def _tenant_scan_pages(self, tenant_id: str, segment: int) -> Iterator[list[dict[str, Any]]]:
        start: dict[str, Any] | None = None
        while True:
            resp = self._table.scan(
                FilterExpression=Attr("tenant_id").eq(tenant_id),
                ProjectionExpression="PK, SK, overflow_uri",
                Segment=segment,
                TotalSegments=_ERASE_SCAN_SEGMENTS,
                **({"ExclusiveStartKey": start} if start else {}),
            )
            yield resp.get("Items", [])
            start = resp.get("LastEvaluatedKey")
            if not start:
                return

    @staticmethod
    def _pages(op: Any, kwargs: dict[str, Any]) -> Iterator[list[dict[str, Any]]]:
        while True:
            resp = op(**kwargs)
            yield resp.get("Items", [])
            last = resp.get("LastEvaluatedKey")
            if not last:
                return
            kwargs = {**kwargs, "ExclusiveStartKey": last}

    def _delete_pages(
        self, pages: Iterator[list[dict[str, Any]]], *, deadline: float
    ) -> SweepResult:
        result = SweepResult()
        for items in pages:
            if not items:
                continue
            keys = [{"PK": i["PK"], "SK": i["SK"]} for i in items]
            uris = [str(i["overflow_uri"]) for i in items if i.get("overflow_uri")]
            for start in range(0, len(keys), _BATCH):
                if time.monotonic() >= deadline:
                    result.complete = False
                    return result
                if not self._batch_delete(keys[start : start + _BATCH]):
                    result.complete = False
                    result.errors.append("unprocessed items after retries")
                    return result
                result.rows += len(keys[start : start + _BATCH])
            # Rows first, then their bodies: a body without a row is an orphan the
            # bucket expiration removes; a row without its body would read as an
            # unavailable document.
            result.merge(self._delete_s3_uris(uris))
        return result

    def _batch_delete(self, keys: list[dict[str, str]]) -> bool:
        client = self._table.meta.client
        requests = {self._table.name: [{"DeleteRequest": {"Key": k}} for k in keys]}
        for attempt in range(_BATCH_RETRIES):
            resp = client.batch_write_item(RequestItems=requests)
            unprocessed = resp.get("UnprocessedItems") or {}
            if not unprocessed.get(self._table.name):
                return True
            requests = unprocessed
            time.sleep(min(2.0, 0.1 * (2**attempt)))
        return False

    def _delete_s3_uris(self, uris: list[str]) -> SweepResult:
        result = SweepResult()
        by_bucket: dict[str, list[str]] = {}
        for uri in uris:
            if not uri.startswith("s3://"):
                continue
            bucket, _, key = uri[len("s3://") :].partition("/")
            by_bucket.setdefault(bucket, []).append(key)
        for bucket, keys in by_bucket.items():
            result.merge(self._delete_s3_keys(bucket, keys))
        return result

    def _delete_s3_keys(self, bucket: str, keys: list[str]) -> SweepResult:
        result = SweepResult()
        for start in range(0, len(keys), _S3_DELETE_BATCH):
            chunk = keys[start : start + _S3_DELETE_BATCH]
            try:
                resp = self._s3.delete_objects(
                    Bucket=bucket,
                    Delete={"Objects": [{"Key": k} for k in chunk], "Quiet": True},
                )
            except ClientError as exc:
                result.complete = False
                result.errors.append(f"s3 delete failed: {exc}")
                return result
            failed = resp.get("Errors") or []
            result.objects += len(chunk) - len(failed)
            if failed:
                result.complete = False
                result.errors.append(f"{len(failed)} overflow objects not deleted")
        return result

    def _delete_s3_prefix(self, prefix: str, deadline: float) -> SweepResult:
        result = SweepResult()
        if not self._bucket:
            return result
        token: str | None = None
        while True:
            if time.monotonic() >= deadline:
                result.complete = False
                return result
            kwargs: dict[str, Any] = {"Bucket": self._bucket, "Prefix": prefix}
            if token:
                kwargs["ContinuationToken"] = token
            try:
                resp = self._s3.list_objects_v2(**kwargs)
            except ClientError as exc:
                result.complete = False
                result.errors.append(f"s3 list failed: {exc}")
                return result
            keys = [o["Key"] for o in resp.get("Contents", [])]
            if keys:
                result.merge(self._delete_s3_keys(self._bucket, keys))
            if not resp.get("IsTruncated"):
                return result
            token = resp.get("NextContinuationToken")
