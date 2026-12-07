"""DynamoDB repository for download jobs (the ``download-jobs`` table).

Single-table layout, one partition per job::

    PK = TENANT#{tenant}#DLJOB#{job}
      SK = META                         the job (state, counts, volumes)
      SK = FILE#{index:05d}             one row per file (sidecars included)
      SK = CRC#{index:05d}#{range:05d}  one row per CRC range result (in-process tier)
      SK = CRCB#{index:05d}#{range:05d} one row per CRC message's ranges (fan-out tier)
      SK = PART#{volume:03d}#{n:05d}    one row per uploaded part (fan-in)
      SK = RENDER#{index:05d}           one row per settled segment render (fan-in)

    GSI1  TENANT#{tenant}#OWNER#{user} / {created:012d}#{job}   "my downloads", newest first
    GSI2  RESTORE_WAIT / {next_check:012d}#…  on FILE rows waiting for a restore
          PROCESSING   / {tenant}#{job}       on META rows of jobs being zipped
          RENDERING    / {tenant}#{job}       on META rows of jobs rendering segment clips

GSI2 is the only cross-tenant read, and it is a Query on a fixed partition holding
only in-flight work (rows leave it the moment they stop waiting), never a scan.
Every row carries ``expires_at`` (the table's TTL attribute), so a job and its
bookkeeping disappear together.
"""

from __future__ import annotations

import base64
import json
import random
import time
from typing import Any

import boto3
from boto3.dynamodb.conditions import Attr, Key
from boto3.dynamodb.types import TypeSerializer
from botocore.exceptions import ClientError

from shared_utilities.tenant_keys import tenant_pk

_META = "META"
_GSI2_RESTORE = "RESTORE_WAIT"
_GSI2_PROCESSING = "PROCESSING"
_GSI2_RENDERING = "RENDERING"
_PROCESSING_STATES = frozenset({"queued", "hashing", "assembling"})


def _gsi2_partition(state: str | None) -> str | None:
    """The in-flight GSI2 partition a job in ``state`` belongs to, if any."""
    if state in _PROCESSING_STATES:
        return _GSI2_PROCESSING
    if state == "rendering":
        return _GSI2_RENDERING
    return None


_KEY_ATTRS = ("PK", "SK", "GSI1PK", "GSI1SK", "GSI2PK", "GSI2SK")

_dynamodb: Any = None


def _resource() -> Any:
    global _dynamodb
    if _dynamodb is None:
        _dynamodb = boto3.resource("dynamodb")
    return _dynamodb


def job_pk(tenant_id: str, job_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#DLJOB#{job_id}"


def owner_gsi1pk(tenant_id: str, user_id: str) -> str:
    return f"{tenant_pk(tenant_id)}#OWNER#{user_id}"


def _file_sk(index: int) -> str:
    return f"FILE#{int(index):05d}"


def _strip(item: dict | None) -> dict | None:
    if item is None:
        return None
    return {k: _plain(v) for k, v in item.items() if k not in _KEY_ATTRS}


def _plain(value: Any) -> Any:
    """Decimal → int/float, recursively (DynamoDB returns numbers as Decimal)."""
    from decimal import Decimal

    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, list):
        return [_plain(v) for v in value]
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    return value


def _number(value: float) -> Any:
    """A float as the exact decimal it was written as (boto3 refuses floats).

    ``repr`` is the shortest decimal that round-trips the double, which is the decimal the
    JSON carried: an extent's ``10.01`` is stored as ``10.01`` and read back as the same
    float, so its canonical ref key does not change on the way through the table.
    """
    from decimal import Decimal

    if value != value or value in (float("inf"), float("-inf")):
        raise ValueError("cannot store a non-finite number")
    return Decimal(repr(value))


def _clean(item: dict) -> dict:
    """Drop ``None`` values — DynamoDB rejects empty sets and the reader treats absent as None."""
    out: dict = {}
    for key, value in item.items():
        if value is None:
            continue
        out[key] = _clean_value(value)
    return out


def _clean_value(value: Any) -> Any:
    if isinstance(value, dict):
        return _clean(value)
    if isinstance(value, list):
        return [_clean_value(v) for v in value if v is not None]
    if isinstance(value, float):
        return _number(value)
    return value


def _encode_cursor(key: dict | None) -> str | None:
    if not key:
        return None
    return base64.urlsafe_b64encode(json.dumps(key, default=str).encode()).decode()


def _decode_cursor(cursor: str | None) -> dict | None:
    if not cursor:
        return None
    try:
        return json.loads(base64.urlsafe_b64decode(cursor.encode()).decode())
    except (ValueError, TypeError):
        return None


#: Cancellation reasons that mean "nothing was written, try again" (shared META row).
_RETRYABLE = frozenset({"TransactionConflict", "ThrottlingError", "ProvisionedThroughputExceeded"})
#: Top-level error codes for partition throttling (after botocore's own retries).
_THROTTLE_CODES = frozenset(
    {"ThrottlingException", "ProvisionedThroughputExceededException", "RequestLimitExceeded"}
)
_CONFLICT_ATTEMPTS = 12
_CONFLICT_BASE_DELAY = 0.05
_CONFLICT_MAX_DELAY = 5.0
_sleep = time.sleep


class DownloadJobsRepository:
    """``JobsPort`` over DynamoDB."""

    def __init__(self, table_name: str) -> None:
        self._table_name = table_name
        self._table = _resource().Table(table_name)
        self._ll_client: Any = None

    @property
    def _client(self) -> Any:
        """A STANDALONE low-level client for ``TransactWriteItems``.

        The resource-derived client (``table.meta.client``) applies the document
        transforms a second time to pre-marshalled ``TransactItems`` and every
        transaction is cancelled with a ``TypeError`` (the same trap
        ``AssetRepository._ll_client`` documents).
        """
        if self._ll_client is None:
            region = self._table.meta.client.meta.region_name
            self._ll_client = boto3.client("dynamodb", region_name=region)
        return self._ll_client

    def _query_all(self, **kwargs) -> list[dict]:
        rows: list[dict] = []
        while True:
            resp = self._table.query(**kwargs)
            rows.extend(resp.get("Items", []))
            last = resp.get("LastEvaluatedKey")
            if not last:
                return rows
            kwargs["ExclusiveStartKey"] = last

    # ------------------------------------------------------------------
    # Jobs and files
    # ------------------------------------------------------------------

    def _meta_item(self, job: dict) -> dict:
        tenant_id, job_id = job["tenant_id"], job["job_id"]
        item = {
            **job,
            "PK": job_pk(tenant_id, job_id),
            "SK": _META,
            "entity_type": "download_job",
            "GSI1PK": owner_gsi1pk(tenant_id, job["owner_user_id"]),
            "GSI1SK": f"{int(job['created_at']):012d}#{job_id}",
        }
        partition = _gsi2_partition(job.get("state"))
        if partition:
            item["GSI2PK"] = partition
            item["GSI2SK"] = f"{tenant_id}#{job_id}"
        return _clean(item)

    def _file_item(self, tenant_id: str, job_id: str, file: dict, expires_at: int) -> dict:
        return _clean(
            {
                **file,
                "PK": job_pk(tenant_id, job_id),
                "SK": _file_sk(file["index"]),
                "entity_type": "download_file",
                "tenant_id": tenant_id,
                "job_id": job_id,
                "expires_at": expires_at,
            }
        )

    def put_job(self, job: dict, files: list[dict]) -> None:
        tenant_id, job_id = job["tenant_id"], job["job_id"]
        expires_at = int(job["expires_at"])
        with self._table.batch_writer() as batch:
            batch.put_item(Item=self._meta_item(job))
            for file in files:
                batch.put_item(Item=self._file_item(tenant_id, job_id, file, expires_at))

    def get_files(self, tenant_id: str, job_id: str, indexes: list[int]) -> list[dict]:
        pk = job_pk(tenant_id, job_id)
        wanted = sorted({int(i) for i in indexes})
        rows: list[dict] = []
        for start in range(0, len(wanted), 100):  # BatchGetItem's per-call limit
            keys = [{"PK": pk, "SK": _file_sk(i)} for i in wanted[start : start + 100]]
            request: dict = {self._table_name: {"Keys": keys, "ConsistentRead": True}}
            for attempt in range(_CONFLICT_ATTEMPTS):
                resp = _resource().batch_get_item(RequestItems=request)
                rows.extend(resp.get("Responses", {}).get(self._table_name, []))
                request = resp.get("UnprocessedKeys") or {}
                if not request:
                    break
                _sleep(min(_CONFLICT_MAX_DELAY, _CONFLICT_BASE_DELAY * 2**attempt))
            else:
                raise RuntimeError("DynamoDB left file rows unprocessed after retries")
        return [_strip(r) for r in rows]  # type: ignore[misc]

    def put_file(self, tenant_id: str, job_id: str, file: dict) -> None:
        job = self.get_job(tenant_id, job_id) or {}
        self._table.put_item(
            Item=self._file_item(tenant_id, job_id, file, int(job.get("expires_at") or 0))
        )

    def get_job(self, tenant_id: str, job_id: str) -> dict | None:
        resp = self._table.get_item(
            Key={"PK": job_pk(tenant_id, job_id), "SK": _META}, ConsistentRead=True
        )
        return _strip(resp.get("Item"))

    def list_files(self, tenant_id: str, job_id: str) -> list[dict]:
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(job_pk(tenant_id, job_id))
            & Key("SK").begins_with("FILE#"),
            ConsistentRead=True,
        )
        return [_strip(r) for r in rows]  # type: ignore[misc]

    def update_job(
        self,
        tenant_id: str,
        job_id: str,
        updates: dict,
        *,
        expect_states: set[str] | None = None,
        add: dict[str, int] | None = None,
    ) -> dict | None:
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        sets: list[str] = []
        removes: list[str] = []
        for i, (field, value) in enumerate(updates.items()):
            names[f"#u{i}"] = field
            if value is None:
                removes.append(f"#u{i}")
            else:
                values[f":u{i}"] = _clean_value(value)
                sets.append(f"#u{i} = :u{i}")
        state = updates.get("state")
        if state is not None:
            names["#g2pk"], names["#g2sk"] = "GSI2PK", "GSI2SK"
            partition = _gsi2_partition(state)
            if partition:
                values[":g2pk"] = partition
                values[":g2sk"] = f"{tenant_id}#{job_id}"
                sets += ["#g2pk = :g2pk", "#g2sk = :g2sk"]
            else:
                removes += ["#g2pk", "#g2sk"]
        adds: list[str] = []
        for i, (field, delta) in enumerate((add or {}).items()):
            names[f"#a{i}"] = field
            values[f":a{i}"] = int(delta)
            adds.append(f"#a{i} :a{i}")

        expression = ""
        if sets:
            expression += "SET " + ", ".join(sets)
        if adds:
            expression += " ADD " + ", ".join(adds)
        if removes:
            expression += " REMOVE " + ", ".join(removes)
        condition = "attribute_exists(PK)"
        if expect_states:
            names["#state"] = "state"
            placeholders = []
            for i, expected in enumerate(sorted(expect_states)):
                values[f":s{i}"] = expected
                placeholders.append(f":s{i}")
            condition += f" AND #state IN ({', '.join(placeholders)})"
        if not expression.strip():
            return self.get_job(tenant_id, job_id)
        kwargs: dict[str, Any] = {
            "Key": {"PK": job_pk(tenant_id, job_id), "SK": _META},
            "UpdateExpression": expression.strip(),
            "ConditionExpression": condition,
            "ExpressionAttributeNames": names,
            "ReturnValues": "ALL_NEW",
        }
        if values:
            kwargs["ExpressionAttributeValues"] = values
        try:
            resp = self._table.update_item(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return None
            raise
        return _strip(resp.get("Attributes"))

    def update_file(
        self,
        tenant_id: str,
        job_id: str,
        index: int,
        updates: dict,
        *,
        wait_until: int | None = None,
        clear_wait: bool = False,
    ) -> None:
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        sets: list[str] = []
        removes: list[str] = []
        for i, (field, value) in enumerate(updates.items()):
            names[f"#u{i}"] = field
            if value is None:
                removes.append(f"#u{i}")
            else:
                values[f":u{i}"] = _clean_value(value)
                sets.append(f"#u{i} = :u{i}")
        names["#g2pk"], names["#g2sk"] = "GSI2PK", "GSI2SK"
        if wait_until is not None:
            values[":g2pk"] = _GSI2_RESTORE
            values[":g2sk"] = f"{int(wait_until):012d}#{tenant_id}#{job_id}#{int(index):05d}"
            sets += ["#g2pk = :g2pk", "#g2sk = :g2sk"]
        elif clear_wait:
            removes += ["#g2pk", "#g2sk"]
        else:
            names.pop("#g2pk")
            names.pop("#g2sk")
        expression = ""
        if sets:
            expression += "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)
        if not expression:
            return
        kwargs: dict[str, Any] = {
            "Key": {"PK": job_pk(tenant_id, job_id), "SK": _file_sk(index)},
            "UpdateExpression": expression.strip(),
            "ConditionExpression": "attribute_exists(PK)",
            "ExpressionAttributeNames": names,
        }
        if values:
            kwargs["ExpressionAttributeValues"] = values
        try:
            self._table.update_item(**kwargs)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    # ------------------------------------------------------------------
    # Fan-in
    # ------------------------------------------------------------------

    def _record_and_count(
        self, tenant_id: str, job_id: str, *, sk: str, attrs: dict, counter: str
    ) -> tuple[bool, int]:
        """Write a result row and bump the job counter in ONE transaction.

        The result row is conditional on not existing, so a redelivered message cannot
        count twice; on that conditional failure the current counter is read back so
        the caller can still tell whether it was the last one.
        """
        pk = job_pk(tenant_id, job_id)
        job = self.get_job(tenant_id, job_id) or {}
        serializer = TypeSerializer()
        row = {
            "PK": pk,
            "SK": sk,
            "expires_at": int(job.get("expires_at") or 0),
            **attrs,
        }
        transact_items = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": {k: serializer.serialize(v) for k, v in row.items()},
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": {"PK": {"S": pk}, "SK": {"S": _META}},
                    "UpdateExpression": "ADD #c :one SET #h = :now",
                    "ExpressionAttributeNames": {"#c": counter, "#h": "updated_at"},
                    "ExpressionAttributeValues": {
                        ":one": {"N": "1"},
                        ":now": {"N": str(int(attrs.get("recorded_at") or 0))},
                    },
                    "ConditionExpression": "attribute_exists(PK)",
                }
            },
        ]
        # Every fan-out finisher bumps the SAME META row, so with dozens of concurrent
        # writers DynamoDB cancels some transactions with TransactionConflict, or
        # throttles the job's partition. Nothing was written and the expensive work (a
        # range read and its CRC, or a part copy) is done, so the WRITE is retried in
        # process. Surfacing it hands the message back to SQS after the 15-minute
        # visibility timeout and, three failures later, to the DLQ, which leaves the
        # job hashing forever (found on a test deployment with a 457-file zip).
        new = self._transact_with_retry(transact_items)
        current = self.get_job(tenant_id, job_id) or {}
        return new, int(current.get(counter) or 0)

    def record_render(
        self, tenant_id: str, job_id: str, index: int, *, ok: bool
    ) -> tuple[int, int]:
        """Count one settled render once (``render_done`` or ``render_failed``)."""
        import time

        self._record_and_count(
            tenant_id,
            job_id,
            sk=f"RENDER#{int(index):05d}",
            attrs={"index": int(index), "ok": bool(ok), "recorded_at": int(time.time())},
            counter="render_done" if ok else "render_failed",
        )
        job = self.get_job(tenant_id, job_id) or {}
        return int(job.get("render_done") or 0), int(job.get("render_failed") or 0)

    def delete_file(self, tenant_id: str, job_id: str, index: int) -> None:
        self._table.delete_item(Key={"PK": job_pk(tenant_id, job_id), "SK": _file_sk(index)})

    def rendering_jobs(self, before: int, *, limit: int) -> list[dict]:
        """RENDERING jobs not heard from since ``before`` (bounded by in-flight work)."""
        rows = self._query_all(
            IndexName="GSI2",
            KeyConditionExpression=Key("GSI2PK").eq(_GSI2_RENDERING),
            FilterExpression=Attr("updated_at").lt(int(before)),
        )
        return [_strip(r) for r in rows[:limit]]  # type: ignore[misc]

    def record_crc(
        self, tenant_id: str, job_id: str, index: int, range_index: int, crc: int, length: int
    ) -> tuple[bool, int]:
        import time

        return self._record_and_count(
            tenant_id,
            job_id,
            sk=f"CRC#{int(index):05d}#{int(range_index):05d}",
            attrs={
                "index": int(index),
                "range": int(range_index),
                "crc": int(crc),
                "length": int(length),
                "recorded_at": int(time.time()),
            },
            counter="crc_done",
        )

    def record_crcs(self, tenant_id: str, job_id: str, results: list[dict]) -> int:
        """Record a CRC message's ranges as ONE row plus one counter bump; return the count.

        Per-range rows put every range of a job on the job's single partition key: a
        9,124-range fan-out wrote ~18,000 WCU in seconds and DynamoDB throttled the
        partition, while per-range counter bumps conflicted on META (both found on
        a test deployment). A message's ranges are fixed by the plan, so the batch row is keyed by
        its first range and a redelivered message finds it already written: no double
        count, no partial overlap.
        """
        import time

        if not results:
            current = self.get_job(tenant_id, job_id) or {}
            return int(current.get("crc_done") or 0)
        pk = job_pk(tenant_id, job_id)
        job = self.get_job(tenant_id, job_id) or {}
        first = min(results, key=lambda r: (int(r["index"]), int(r["range"])))
        now = int(time.time())
        row = {
            "PK": pk,
            "SK": f"CRCB#{int(first['index']):05d}#{int(first['range']):05d}",
            "expires_at": int(job.get("expires_at") or 0),
            "ranges": [
                {
                    "index": int(r["index"]),
                    "range": int(r["range"]),
                    "crc": int(r["crc"]),
                    "length": int(r["length"]),
                }
                for r in results
            ],
            "recorded_at": now,
        }
        serializer = TypeSerializer()
        items = [
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": {k: serializer.serialize(v) for k, v in row.items()},
                    "ConditionExpression": "attribute_not_exists(SK)",
                }
            },
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": {"PK": {"S": pk}, "SK": {"S": _META}},
                    "UpdateExpression": "ADD #c :n SET #h = :now",
                    "ExpressionAttributeNames": {"#c": "crc_done", "#h": "updated_at"},
                    "ExpressionAttributeValues": {
                        ":n": {"N": str(len(results))},
                        ":now": {"N": str(now)},
                    },
                    "ConditionExpression": "attribute_exists(PK)",
                }
            },
        ]
        self._transact_with_retry(items)
        current = self.get_job(tenant_id, job_id) or {}
        return int(current.get("crc_done") or 0)

    def _transact_with_retry(self, items: list[dict]) -> bool:
        """Run a fan-in transaction; False when its result row already existed.

        Retries in process, with jittered backoff, on everything that means "nothing
        was written, try again": a TransactionConflict on META and partition throttling
        (botocore's own retries are exhausted by then). See _record_and_count.
        """
        for attempt in range(_CONFLICT_ATTEMPTS):
            try:
                self._client.transact_write_items(TransactItems=items)
                return True
            except ClientError as exc:
                code = exc.response.get("Error", {}).get("Code")
                if code == "TransactionCanceledException":
                    codes = [
                        (r or {}).get("Code") for r in exc.response.get("CancellationReasons") or []
                    ]
                    if codes and codes[0] == "ConditionalCheckFailed":
                        return False
                    failed = {c for c in codes if c not in (None, "None")}
                    retryable = bool(failed) and failed <= _RETRYABLE
                else:
                    retryable = code in _THROTTLE_CODES
                if not retryable or attempt == _CONFLICT_ATTEMPTS - 1:
                    raise
                _sleep(
                    min(_CONFLICT_MAX_DELAY, _CONFLICT_BASE_DELAY * 2**attempt)
                    * (0.5 + random.random())
                )
        return True  # pragma: no cover - the loop either returns or raises

    def list_crcs(self, tenant_id: str, job_id: str) -> list[dict]:
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(job_pk(tenant_id, job_id))
            & Key("SK").begins_with("CRC"),  # per-range CRC# rows and batch CRCB# rows
            ConsistentRead=True,
        )
        out: list[dict] = []
        for r in rows:
            plain = _strip(r) or {}
            if str(r.get("SK", "")).startswith("CRCB#"):
                out.extend(dict(x) for x in plain.get("ranges") or [])
            else:
                out.append(plain)
        return out

    def record_part(
        self, tenant_id: str, job_id: str, volume: int, number: int, etag: str
    ) -> tuple[bool, int]:
        import time

        return self._record_and_count(
            tenant_id,
            job_id,
            sk=f"PART#{int(volume):03d}#{int(number):05d}",
            attrs={
                "volume": int(volume),
                "number": int(number),
                "etag": etag,
                "recorded_at": int(time.time()),
            },
            counter="parts_done",
        )

    def list_parts(self, tenant_id: str, job_id: str, volume: int) -> list[tuple[int, str]]:
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(job_pk(tenant_id, job_id))
            & Key("SK").begins_with(f"PART#{int(volume):03d}#"),
            ConsistentRead=True,
        )
        return [(int(r["number"]), str(r["etag"])) for r in rows]

    def claim(self, tenant_id: str, job_id: str, flag: str) -> bool:
        try:
            self._table.update_item(
                Key={"PK": job_pk(tenant_id, job_id), "SK": _META},
                UpdateExpression="SET #f = :t",
                ConditionExpression="attribute_exists(PK) AND attribute_not_exists(#f)",
                ExpressionAttributeNames={"#f": f"claim_{flag}"},
                ExpressionAttributeValues={":t": True},
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def release(self, tenant_id: str, job_id: str, flag: str) -> None:
        """Drop a claim so the step it guarded can be retried."""
        try:
            self._table.update_item(
                Key={"PK": job_pk(tenant_id, job_id), "SK": _META},
                UpdateExpression="REMOVE #f",
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeNames={"#f": f"claim_{flag}"},
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    # ------------------------------------------------------------------
    # Listings
    # ------------------------------------------------------------------

    def list_by_owner(
        self, tenant_id: str, user_id: str, *, limit: int, cursor: str | None
    ) -> tuple[list[dict], str | None]:
        kwargs: dict[str, Any] = {
            "IndexName": "GSI1",
            "KeyConditionExpression": Key("GSI1PK").eq(owner_gsi1pk(tenant_id, user_id)),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        start = _decode_cursor(cursor)
        # A cursor is opaque but client-held: one for another listing (or garbage) is a
        # bad request, not a DynamoDB ValidationException surfacing as a 500.
        if cursor and (
            not isinstance(start, dict)
            or start.get("GSI1PK") != owner_gsi1pk(tenant_id, user_id)
            or set(start) - {"PK", "SK", "GSI1PK", "GSI1SK"}
        ):
            raise ValueError("cursor does not belong to this listing")
        if start:
            kwargs["ExclusiveStartKey"] = start
        resp = self._table.query(**kwargs)
        items = [_strip(r) for r in resp.get("Items", [])]
        return items, _encode_cursor(resp.get("LastEvaluatedKey"))  # type: ignore[return-value]

    def find_ready_by_hash(self, tenant_id: str, user_id: str, selection: str) -> dict | None:
        rows = self._query_all(
            IndexName="GSI1",
            KeyConditionExpression=Key("GSI1PK").eq(owner_gsi1pk(tenant_id, user_id)),
            FilterExpression=Attr("selection_hash").eq(selection) & Attr("state").eq("ready"),
            ScanIndexForward=False,
        )
        return _strip(rows[0]) if rows else None

    def due_restore_waits(self, now: int, *, limit: int) -> list[dict]:
        resp = self._table.query(
            IndexName="GSI2",
            KeyConditionExpression=Key("GSI2PK").eq(_GSI2_RESTORE)
            & Key("GSI2SK").lte(f"{int(now):012d}#\uffff"),
            Limit=limit,
        )
        return [_strip(r) for r in resp.get("Items", [])]  # type: ignore[misc]

    def stale_jobs(self, before: int, *, limit: int) -> list[dict]:
        """Processing jobs whose last heartbeat (``updated_at``) is older than ``before``.

        The PROCESSING partition holds only jobs being zipped right now, so reading it
        whole is bounded by in-flight work, not by history.
        """
        rows = self._query_all(
            IndexName="GSI2",
            KeyConditionExpression=Key("GSI2PK").eq(_GSI2_PROCESSING),
            FilterExpression=Attr("updated_at").lt(int(before)),
        )
        return [_strip(r) for r in rows[:limit]]  # type: ignore[misc]

    # ------------------------------------------------------------------
    # Selection claims: one live job per owner and selection
    # ------------------------------------------------------------------

    @staticmethod
    def _claim_key(tenant_id: str, user_id: str, key: str) -> dict:
        return {"PK": f"{tenant_pk(tenant_id)}#DLSEL#{user_id}#{key}", "SK": "CLAIM"}

    def get_selection_claim(self, tenant_id: str, user_id: str, key: str) -> str | None:
        resp = self._table.get_item(
            Key=self._claim_key(tenant_id, user_id, key), ConsistentRead=True
        )
        item = resp.get("Item")
        return str(item["job_id"]) if item and item.get("job_id") else None

    def claim_selection(
        self,
        tenant_id: str,
        user_id: str,
        key: str,
        job_id: str,
        *,
        expected: str | None,
        expires_at: int,
    ) -> bool:
        """Compare-and-set the claim row; it carries the TTL so it ages out with its job."""
        condition = Attr("PK").not_exists() if expected is None else Attr("job_id").eq(expected)
        try:
            self._table.put_item(
                Item={
                    **self._claim_key(tenant_id, user_id, key),
                    "entity_type": "download_selection_claim",
                    "job_id": job_id,
                    "expires_at": int(expires_at),
                },
                ConditionExpression=condition,
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise

    def delete_job(self, tenant_id: str, job_id: str) -> None:
        rows = self._query_all(
            KeyConditionExpression=Key("PK").eq(job_pk(tenant_id, job_id)),
            ProjectionExpression="PK, SK",
        )
        with self._table.batch_writer() as batch:
            for row in rows:
                batch.delete_item(Key={"PK": row["PK"], "SK": row["SK"]})
