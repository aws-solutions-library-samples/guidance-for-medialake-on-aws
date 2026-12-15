"""The connector's rows in its own connectors-table partition.

``PK = CONNECTOR_STATE_PK`` is the only partition the connector's role may touch. Beside
the connector record live:

* ``SK = SOURCE#{folderId}``: written by the connectors API (the watched folder, its
  ``config`` with ``importExisting`` and ``recursive``). Read here only.
* ``SK = SOURCESTATE#{folderId}``: written by the worker and read by the connector's
  health and the sources list: ``observed_at``, ``report_interval`` (seconds),
  ``error`` (``{code, message}``), ``succeeded_at``, ``failure_count``, plus
  ``folder_name``, ``ancestors`` (the ids of the folders that contain the watched one,
  which the sources API compares across connectors) and ``initial_walk_at``.
* ``SK = FILE#{boxFileId}``: one row per Box file the connector has met: its current
  ``name``, ``key`` (the copy's key, fixed at the first copy), ``version_id``,
  ``copied_version_id``, ``status`` (``baseline``, ``queued``, ``copied``, ``failed``,
  ``removed``), ``source_ref``, ``ancestors``, ``parent_id``, ``folder_path``,
  ``asset_id`` and the retry fields.
* ``SK = FOLDER#{folderId}``: a folder that holds, or sits above, a file the connector has
  met, so a change to a folder that holds none costs no scan of the file rows.
* ``SK = FACTS#{boxFileId}``: a marker that the file's facts still have to be reported to
  the asset (the asset may not be registered yet).
* ``SK = COPY#{copyId}``: the copy engine's ledger (``shared_utilities.remote_copy``).
* ``SK = STREAM#``: the change list position, the tick's lock and the last full sync.
* ``SK = WALK#{jobId}``: a folder walk in progress, so it resumes after a stop.
* ``SK = SYNCJOB#{syncId}``: the counters of a sync the platform asked for.
* ``SK = WEBHOOK#``: webhook mode only. The connector's webhook as a whole, in the shape the
  connectors service reads (``state``, ``checked_at``, ``last_delivery_at``, ``repaired_at``,
  ``last_error``, ``paused``): the service commits it ``pending`` to ``active`` when the
  subscription is set up and deletes it when it is turned off, so the worker only ever
  updates a row that exists (:meth:`Rows.update_webhook_row`). The Box webhook of each watched
  folder is on that folder's ``SOURCESTATE#`` row (``webhook_id``, ``webhook_error``).

``SWEPT_PREFIXES`` lists every kind the worker writes; the delete cleanup (:mod:`cleanup`)
removes them all, so a row kind added here is swept without another change.

Every write is an ``UpdateItem`` of the fields it changes, so the control worker and the
copy function never overwrite each other's fields.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping, Sequence
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

SOURCE_PREFIX = "SOURCE#"
STATE_PREFIX = "SOURCESTATE#"
FILE_PREFIX = "FILE#"
FACTS_PREFIX = "FACTS#"
FOLDER_PREFIX = "FOLDER#"
WALK_PREFIX = "WALK#"
JOB_PREFIX = "SYNCJOB#"
STREAM_SK = "STREAM#"
#: The webhook row of webhook mode. The connectors service owns its life (``pending`` to
#: ``active``, deleted on deactivation), so it is not in :data:`SWEPT_PREFIXES`.
WEBHOOK_SK = "WEBHOOK#"
COPY_PREFIX = "COPY#"  # the copy engine's ledger (DynamoCopyLedger's default prefix)
#: Every kind of row the worker writes, in the order a delete removes them. ``SOURCE#`` is
#: the Connectors API's own; ``STREAM#`` goes last, as the closing marker.
SWEPT_PREFIXES = (
    COPY_PREFIX,
    FILE_PREFIX,
    FACTS_PREFIX,
    FOLDER_PREFIX,
    WALK_PREFIX,
    JOB_PREFIX,
    STATE_PREFIX,
)
WATCHING = "watching"

#: The ``WEBHOOK#`` row's states the worker reads or writes. In ``EFFECTIVE_WEBHOOK_STATES``
#: the connector is in webhook mode (the same list the connectors service uses).
WEBHOOK_PENDING = "pending"
WEBHOOK_ACTIVE = "active"
WEBHOOK_REPAIRING = "repairing"
WEBHOOK_DEGRADED = "degraded"
EFFECTIVE_WEBHOOK_STATES = frozenset({WEBHOOK_ACTIVE, WEBHOOK_REPAIRING, WEBHOOK_DEGRADED})

BASELINE = "baseline"
QUEUED = "queued"
COPIED = "copied"
FAILED = "failed"
REMOVED = "removed"


def now_iso(now: datetime | None = None) -> str:
    return (now or datetime.now(UTC)).astimezone(UTC).isoformat().replace("+00:00", "Z")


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
        """One ``UpdateItem`` of the named fields; answers the row as written.

        A conditional failure raises botocore's ``ClientError``
        (``ConditionalCheckFailedException``).
        """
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

    # ---------------------------------------------------------------- sources

    def watched(self) -> dict[str, dict[str, Any]]:
        """``{folderId: SOURCE# row}`` of every folder whose status is ``watching``."""
        out: dict[str, dict[str, Any]] = {}
        for row in self.query(SOURCE_PREFIX):
            if str(row.get("status") or "") == WATCHING:
                out[source_ref_of(row)] = row
        return out

    def source_state(self, ref: str) -> dict[str, Any]:
        return self.get(f"{STATE_PREFIX}{ref}") or {}

    def source_states(self) -> dict[str, dict[str, Any]]:
        return {str(row["SK"])[len(STATE_PREFIX) :]: row for row in self.query(STATE_PREFIX)}

    def set_source_state(
        self, ref: str, sets: Mapping[str, Any], removes: Sequence[str] = ()
    ) -> None:
        self.update(
            f"{STATE_PREFIX}{ref}",
            sets={"source_ref": ref, **sets},
            removes=removes,
        )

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
        """Whether the copy engine's ledger holds a ``running`` copy of this file version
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

    def note_folder(self, folder_id: str) -> None:
        """Record that a folder holds, or sits above, files this connector has met."""
        self.update(f"{FOLDER_PREFIX}{folder_id}", sets={"folder_id": folder_id})

    def has_folder(self, folder_id: str) -> bool:
        return self.get(f"{FOLDER_PREFIX}{folder_id}") is not None

    def files_under(self, folder_id: str) -> Iterator[dict[str, Any]]:
        """Every file row whose ``ancestors`` include ``folder_id`` (a scan of the file rows)."""
        for row in self.query(FILE_PREFIX):
            if folder_id in (row.get("ancestors") or ()):
                yield row

    def mark_facts(self, file_id: str, now: datetime | None = None) -> None:
        """The file's facts have to be reported (again). An earlier marker keeps its age."""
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

    # ---------------------------------------------------------------- webhook

    def webhook_row(self) -> dict[str, Any] | None:
        return self.get(WEBHOOK_SK)

    def put_pending_webhook_row(self, fields: Mapping[str, Any]) -> bool:
        """Write the ``pending`` row of an activation. ``False`` when a row already exists
        (the service removes an earlier attempt's before it starts one)."""
        from botocore.exceptions import ClientError

        try:
            self.table.put_item(
                Item={"PK": self.pk, "SK": WEBHOOK_SK, **fields, "state": WEBHOOK_PENDING},
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    def update_webhook_row(
        self,
        sets: Mapping[str, Any],
        removes: Sequence[str] = (),
        *,
        states: frozenset[str] | None = None,
    ) -> bool:
        """Update the ``WEBHOOK#`` row only if it exists (and, with ``states``, is in one of
        them): an update must never create a stub the connectors service would read as a
        subscription. ``False`` when the condition failed."""
        from botocore.exceptions import ClientError

        condition = "attribute_exists(PK)"
        names: dict[str, str] = {}
        values: dict[str, Any] = {}
        if states:
            names["#wst"] = "state"
            holders = []
            for index, name in enumerate(sorted(states)):
                values[f":wst{index}"] = name
                holders.append(f":wst{index}")
            condition += f" AND #wst IN ({', '.join(holders)})"
        try:
            self.update(
                WEBHOOK_SK,
                sets=sets,
                removes=removes,
                condition=condition,
                condition_names=names,
                condition_values=values,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                return False
            raise
        return True

    # ------------------------------------------------------------------ walks

    def walk(self, job_id: str) -> dict[str, Any] | None:
        return self.get(f"{WALK_PREFIX}{job_id}")

    def walks(self) -> list[dict[str, Any]]:
        return list(self.query(WALK_PREFIX))

    def save_walk(self, job_id: str, fields: Mapping[str, Any]) -> None:
        self.update(f"{WALK_PREFIX}{job_id}", sets={"job_id": job_id, **fields})

    # -------------------------------------------------------------- sync jobs

    def sync_job(self, sync_id: str) -> dict[str, Any] | None:
        return self.get(f"{JOB_PREFIX}{sync_id}")

    # ---------------------------------------------------------------- closing

    def closing(self, now: datetime | None = None) -> bool:
        """Whether the connector is being deleted: the cleanup stamps ``closing_until`` on the
        ``STREAM#`` row, and every run that would write state stops while it is in the
        future. A delete that is abandoned stops counting after half an hour."""
        until = (self.stream() or {}).get("closing_until")
        if not until:
            return False
        try:
            then = datetime.fromisoformat(str(until).replace("Z", "+00:00"))
        except ValueError:
            return False
        return then > (now or datetime.now(UTC))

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


def source_ref_of(row: Mapping[str, Any]) -> str:
    return str(row.get("source_ref") or str(row["SK"]).split("#", 1)[1])
