"""The worker's rows in its connector's own partition of the connectors table.

``PK = CONNECTOR_STATE_PK`` is the only partition the connector's role may touch. Beside
the connector record live:

* ``SK = FILE#{sha256(name)}``: one row per object the connector has met: ``name`` (the
  object's name, which is also the copy's key in the landing bucket), ``version_id`` (the
  version last seen), ``size``, ``status`` (``queued``, ``copied``, ``failed``, ``removed``),
  ``queued_version_id``, ``queued_at``, ``copied_version_id``, ``copied_at``,
  ``seen_scan`` (the listing that last saw it), ``asset_id``, the retry fields and
  ``asset_update_error``.
* ``SK = FACTS#{fileId}``: a marker that the object's facts still have to be reported to its
  asset (the asset may not be registered yet).
* ``SK = COPY#{copyId}``: the copy engine's ledger (``shared_utilities.remote_copy``).
* ``SK = LIST#{jobId}``: a listing in progress, so it resumes after a stop.
* ``SK = SYNCJOB#{syncId}``: the counters of a sync the platform asked for.
* ``SK = STREAM#``: the worker's own marks: ``closing_until`` (a delete is under way),
  ``last_hint_at`` (the time the last hint for this connector's bucket arrived),
  ``last_event_at``, ``first_copy_at`` (a first copy has listed the bucket once),
  ``last_full_check_at``, ``paused``, ``relist_due`` and the tick's ``lock_until``.

``SWEPT_PREFIXES`` lists every kind the worker writes; the delete cleanup removes them all,
so a row kind added here is swept without another change.

Every write is an ``UpdateItem`` of the fields it changes, so the control worker and the
copy function never overwrite each other's fields.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

FILE_PREFIX = "FILE#"
FACTS_PREFIX = "FACTS#"
LIST_PREFIX = "LIST#"
JOB_PREFIX = "SYNCJOB#"
STREAM_SK = "STREAM#"
COPY_PREFIX = "COPY#"  # the copy engine's ledger (DynamoCopyLedger's default prefix)
#: Every kind of row the worker writes, in the order a delete removes them. ``STREAM#`` goes
#: last, as the closing marker, and is removed by its TTL.
SWEPT_PREFIXES = (COPY_PREFIX, FILE_PREFIX, FACTS_PREFIX, LIST_PREFIX, JOB_PREFIX)

QUEUED = "queued"
COPIED = "copied"
FAILED = "failed"
REMOVED = "removed"
#: The store said the object cannot be copied (``skip_reason``); it is tried again only when
#: its version changes.
SKIPPED = "skipped"


def file_id_of(name: str) -> str:
    """The object's id here and in the copy tags: the SHA-256 of its name, in hex. An object
    name does not fit a tag value (256 of ``[A-Za-z0-9._:@+=-]``), a hash does."""
    return hashlib.sha256(name.encode("utf-8")).hexdigest()


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).isoformat().replace("+00:00", "Z")


def parse_time(value: Any) -> datetime | None:
    """A stored ISO time, or ``None`` when absent or unreadable."""
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def native(value: Any) -> Any:
    """A stored value with JSON-native numbers (DynamoDB hands back Decimals)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [native(v) for v in value]
    return value


class Rows:
    """Reads and writes of one connector's partition."""

    def __init__(self, table: Any, pk: str) -> None:
        self.table = table
        self.pk = pk

    # ------------------------------------------------------------- primitives

    def get(self, sk: str) -> dict[str, Any] | None:
        item = self.table.get_item(Key={"PK": self.pk, "SK": sk}, ConsistentRead=True).get("Item")
        return native(item) if item else None

    def query(self, prefix: str, *, limit: int | None = None) -> Iterator[dict[str, Any]]:
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self.pk) & Key("SK").begins_with(prefix),
            "ConsistentRead": True,
        }
        if limit is not None:
            kwargs["Limit"] = limit
        seen = 0
        while True:
            page = self.table.query(**kwargs)
            for item in page.get("Items", ()):
                yield native(item)
                seen += 1
                if limit is not None and seen >= limit:
                    return
            last = page.get("LastEvaluatedKey")
            if not last:
                return
            kwargs["ExclusiveStartKey"] = last

    def page(
        self, prefix: str, *, after: str | None = None, limit: int = 200
    ) -> tuple[list[dict[str, Any]], str | None]:
        """Up to ``limit`` rows of one kind after the sort key ``after``, and the last sort
        key read (``None`` when the kind has no more)."""
        from boto3.dynamodb.conditions import Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self.pk) & Key("SK").begins_with(prefix),
            "ConsistentRead": True,
            "Limit": limit,
        }
        if after:
            kwargs["ExclusiveStartKey"] = {"PK": self.pk, "SK": after}
        result = self.table.query(**kwargs)
        items = [native(item) for item in result.get("Items", ())]
        last = result.get("LastEvaluatedKey")
        return items, (str(last["SK"]) if last else None)

    def delete(self, sk: str) -> None:
        self.table.delete_item(Key={"PK": self.pk, "SK": sk})

    def update(
        self,
        sk: str,
        *,
        sets: Mapping[str, Any] | None = None,
        removes: Sequence[str] = (),
        adds: Mapping[str, int] | None = None,
        condition: str | None = None,
        condition_values: Mapping[str, Any] | None = None,
        condition_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """One ``UpdateItem`` of the named fields; answers the row as written. A conditional
        failure raises botocore's ``ClientError`` (``ConditionalCheckFailedException``)."""
        names: dict[str, str] = dict(condition_names or {})
        values: dict[str, Any] = dict(condition_values or {})
        set_parts: list[str] = []
        for index, (name, value) in enumerate((sets or {}).items()):
            names[f"#s{index}"] = name
            values[f":s{index}"] = value
            set_parts.append(f"#s{index} = :s{index}")
        remove_parts: list[str] = []
        for index, name in enumerate(removes):
            names[f"#r{index}"] = name
            remove_parts.append(f"#r{index}")
        add_parts: list[str] = []
        for index, (name, amount) in enumerate((adds or {}).items()):
            names[f"#a{index}"] = name
            values[f":a{index}"] = amount
            add_parts.append(f"#a{index} :a{index}")
        expression = ""
        if set_parts:
            expression += "SET " + ", ".join(set_parts) + " "
        if remove_parts:
            expression += "REMOVE " + ", ".join(remove_parts) + " "
        if add_parts:
            expression += "ADD " + ", ".join(add_parts)
        kwargs: dict[str, Any] = {
            "Key": {"PK": self.pk, "SK": sk},
            "UpdateExpression": expression.strip(),
            "ReturnValues": "ALL_NEW",
        }
        if names:
            kwargs["ExpressionAttributeNames"] = names
        if values:
            kwargs["ExpressionAttributeValues"] = values
        if condition:
            kwargs["ConditionExpression"] = condition
        return native(self.table.update_item(**kwargs)["Attributes"])

    # ------------------------------------------------------------------ files

    def file(self, file_id: str) -> dict[str, Any] | None:
        return self.get(f"{FILE_PREFIX}{file_id}")

    def update_file(
        self,
        file_id: str,
        sets: Mapping[str, Any] | None = None,
        *,
        removes: Sequence[str] = (),
        adds: Mapping[str, int] | None = None,
        condition: str | None = None,
        condition_values: Mapping[str, Any] | None = None,
        condition_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        return self.update(
            f"{FILE_PREFIX}{file_id}",
            sets={"file_id": file_id, **(sets or {})},
            removes=removes,
            adds=adds,
            condition=condition,
            condition_values=condition_values,
            condition_names=condition_names,
        )

    def queued_files(self) -> list[dict[str, Any]]:
        """Every file row whose copy is queued, oldest ``queued_at`` first (a row without one
        first of all). The filter runs in DynamoDB; the partition is still read."""
        from boto3.dynamodb.conditions import Attr, Key

        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(self.pk) & Key("SK").begins_with(FILE_PREFIX),
            "FilterExpression": Attr("status").eq(QUEUED),
            "ConsistentRead": True,
        }
        found: list[dict[str, Any]] = []
        while True:
            page = self.table.query(**kwargs)
            found.extend(native(item) for item in page.get("Items", ()))
            last = page.get("LastEvaluatedKey")
            if not last:
                break
            kwargs["ExclusiveStartKey"] = last
        return sorted(found, key=lambda row: str(row.get("queued_at") or ""))

    def open_copy(self, file_id: str, version_id: str) -> bool:
        """Whether the copy engine's ledger holds a ``running`` copy of this object version
        (any attempt: ``{file}-{version}`` and ``{file}-{version}-r{n}``)."""
        base = f"{file_id}-{version_id}"
        for row in self.query(f"{COPY_PREFIX}{base}"):
            copy_id = str(row["SK"])[len(COPY_PREFIX) :]
            tail = copy_id[len(base) :]
            if (tail == "" or (tail.startswith("-r") and tail[2:].isdigit())) and (
                row.get("status") == "running"
            ):
                return True
        return False

    def mark_facts(self, file_id: str, now: datetime | None = None) -> None:
        """The object's facts have to be reported (again). An earlier marker keeps its age."""
        from botocore.exceptions import ClientError

        try:
            self.table.put_item(
                Item={
                    "PK": self.pk,
                    "SK": f"{FACTS_PREFIX}{file_id}",
                    "file_id": file_id,
                    "since": now_iso(now),
                    "attempts": 0,
                },
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise

    # ---------------------------------------------------------------- streams

    def stream(self) -> dict[str, Any] | None:
        return self.get(STREAM_SK)

    def update_stream(
        self,
        sets: Mapping[str, Any],
        *,
        removes: Sequence[str] = (),
        condition: str | None = None,
        condition_values: Mapping[str, Any] | None = None,
        condition_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        return self.update(
            STREAM_SK,
            sets=sets,
            removes=removes,
            condition=condition,
            condition_values=condition_values,
            condition_names=condition_names,
        )

    def closing(self, now: datetime | None = None) -> bool:
        """Whether the connector is being deleted: the cleanup stamps ``closing_until`` on the
        ``STREAM#`` row, and every run that would write state stops while it is in the
        future. A delete that is abandoned stops counting after half an hour."""
        until = parse_time((self.stream() or {}).get("closing_until"))
        return until is not None and until > (now or datetime.now(UTC))

    def paused(self) -> bool:
        return bool((self.stream() or {}).get("paused"))

    # ---------------------------------------------------------------- listings

    def listing(self, job_id: str) -> dict[str, Any] | None:
        return self.get(f"{LIST_PREFIX}{job_id}")

    def listings(self) -> list[dict[str, Any]]:
        return list(self.query(LIST_PREFIX))

    def save_listing(self, job_id: str, fields: Mapping[str, Any]) -> None:
        self.update(f"{LIST_PREFIX}{job_id}", sets={"job_id": job_id, **fields})

    # -------------------------------------------------------------- sync jobs

    def sync_job(self, sync_id: str) -> dict[str, Any] | None:
        return self.get(f"{JOB_PREFIX}{sync_id}")

    # ------------------------------------------------------------------ sweeps

    def key_page(self, prefix: str, limit: int = 500) -> list[dict[str, str]]:
        """Up to ``limit`` keys (``PK``, ``SK``) of the rows under ``prefix``."""
        from boto3.dynamodb.conditions import Key

        page = self.table.query(
            KeyConditionExpression=Key("PK").eq(self.pk) & Key("SK").begins_with(prefix),
            ProjectionExpression="PK, SK",
            ConsistentRead=True,
            Limit=limit,
        )
        return [{"PK": item["PK"], "SK": item["SK"]} for item in page.get("Items", ())]

    def delete_keys(self, keys: Sequence[Mapping[str, str]]) -> None:
        """One ``DeleteItem`` each: the worker's role has no ``BatchWriteItem`` (the
        permissions boundary does not allow it)."""
        for key in keys:
            self.table.delete_item(Key={"PK": key["PK"], "SK": key["SK"]})
