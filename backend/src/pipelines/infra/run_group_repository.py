"""DynamoDB adapter for run-group records.

Key pattern (pipelines table, one item collection per run group):

  PK: TENANT#{tenant_id}  SK: RUNGROUP#{run_group_id}                    header
  PK: TENANT#{tenant_id}  SK: RUNGROUP#{run_group_id}#SUBJECT#{ref_key}  one per subject
  PK: BATCH#OPEN          SK: {created_at}#{tenant_id}#{run_group_id}    while unsettled

  GSI2 (header only): GSI2PK: TENANT#{tenant_id}#USER#{created_by}#RUNGROUPS
                      GSI2SK: {created_at}#{run_group_id}
  "My pipeline runs", newest first: the Bin's Activity list. Sparse: only headers
  carry the keys, and ``dismiss`` removes them, so a dismissed group leaves the list
  but stays readable by id. The table's GSI2 is shared with pipeline-name uniqueness
  (``TENANT#{t}#NAME``); the ``#USER#…#RUNGROUPS`` partition cannot collide with it.

The header holds the immutable run parameters and ``total_subjects``; each subject is its
own row, so a group's size is bounded by the deployment's ``max_run_group_subjects`` and
never by DynamoDB's 400 KB item limit. All of a group's subjects are one ``Query`` on
``begins_with(SK, "RUNGROUP#{id}#SUBJECT#")``; ``ordinal`` restores the request order
(the sort key orders by ref key).

Each per-subject transition is a single conditional ``UpdateItem`` on that subject's
row — the state machine (``pending→started`` / ``pending→failed_start`` /
``failed_start→pending``) is enforced by DynamoDB condition expressions, making
duplicate SQS deliveries harmless: a message whose subject is no longer ``pending``
fails its condition and is dropped.

Creation conditionally claims a ``writing`` header FIRST, then writes the subject rows
and changes the header to ``ready``: a colliding create cannot touch the winner's rows,
and ``get`` returns a group only once every row exists.

Writer ownership:
- ``create``               — run-group API (sole creator; conditional header put).
- ``transition_subject``   — trigger worker ONLY (sole transition writer).
- ``reset_failed_to_pending`` — retry-failed-starts API (the one non-worker
  transition, ``failed_start→pending``, still conditional).

Immutable run parameters are written once by ``create`` and never touched by
any update path.

"""

from __future__ import annotations

import base64
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from boto3.dynamodb.conditions import Key
from botocore.exceptions import ClientError
from domain.run_group import RunGroup, RunGroupAssetStatus, RunGroupSubject

from shared_utilities.time_utils import utc_iso

logger = Logger(child=True)

# Module-level singleton — reused across warm invocations
_dynamodb = boto3.resource("dynamodb")


#: Run-group header sort key; subject rows extend it with ``SUBJECT_INFIX``.
RUN_GROUP_PREFIX = "RUNGROUP#"
SUBJECT_INFIX = "#SUBJECT#"
HEADER_TYPE = "RUN_GROUP"
SUBJECT_TYPE = "RUN_GROUP_SUBJECT"


def run_group_sk(run_group_id: str) -> str:
    return f"{RUN_GROUP_PREFIX}{run_group_id}"


def subject_sk(run_group_id: str, ref_key: str) -> str:
    return f"{run_group_sk(run_group_id)}{SUBJECT_INFIX}{ref_key}"


def _subject_to_item(
    tenant_id: str, run_group_id: str, ordinal: int, subject: RunGroupSubject
) -> dict[str, Any]:
    item: dict[str, Any] = {
        "PK": f"TENANT#{tenant_id}",
        "SK": subject_sk(run_group_id, subject.ref_key),
        "type": SUBJECT_TYPE,
        "run_group_id": run_group_id,
        "ordinal": ordinal,
        # DynamoDB has no float type; a region subject's box is fractional.
        "ref": json.loads(json.dumps(subject.ref), parse_float=Decimal),
        "ref_key": subject.ref_key,
        "status": subject.status.value,
    }
    if subject.asset_type:
        item["asset_type"] = subject.asset_type
    if subject.entity_type:
        item["entity_type"] = subject.entity_type
    if subject.execution_id:
        item["execution_id"] = subject.execution_id
    if subject.error_class:
        item["error_class"] = subject.error_class
    return item


def _plain(value: Any) -> Any:
    """DynamoDB returns ``Decimal``; a ref wants JSON numbers back."""
    if isinstance(value, Decimal):
        return int(value) if value % 1 == 0 else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _subject_from_item(item: dict[str, Any]) -> RunGroupSubject:
    return RunGroupSubject(
        ref=_plain(dict(item["ref"])),
        ref_key=item["ref_key"],
        asset_type=item.get("asset_type"),
        entity_type=item.get("entity_type"),
        status=RunGroupAssetStatus(item.get("status", "pending")),
        execution_id=item.get("execution_id"),
        error_class=item.get("error_class"),
        outcome=item.get("outcome"),
    )


#: Suffix of the per-user GSI2 partition, after ``TENANT#{t}#USER#{u}``.
USER_RUN_GROUPS_SUFFIX = "#RUNGROUPS"


def user_run_groups_gsi2pk(tenant_id: str, user_id: str) -> str:
    """The GSI2 partition listing one user's run groups in one tenant."""
    return f"TENANT#{tenant_id}#USER#{user_id}{USER_RUN_GROUPS_SUFFIX}"


def user_run_groups_gsi2sk(created_at: str, run_group_id: str) -> str:
    """``{created_at}#{id}`` with the time at fixed microsecond width, so it sorts.

    ``isoformat`` drops ``.000000`` when the microseconds are zero, and ``…:05Z``
    would then sort after ``…:05.1Z``.
    """
    try:
        moment = datetime.fromisoformat(created_at.replace("Z", "+00:00"))
        created_at = moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")
    except ValueError:
        pass
    return f"{created_at}#{run_group_id}"


def _header_to_item(run_group: RunGroup, *, manifest_state: str = "ready") -> dict[str, Any]:
    created_at = run_group.created_at or utc_iso()
    listing: dict[str, str] = {}
    if run_group.created_by:
        # The user's run list (GSI2). A group with no creator is not anyone's to list.
        listing = {
            "GSI2PK": user_run_groups_gsi2pk(run_group.tenant_id, run_group.created_by),
            "GSI2SK": user_run_groups_gsi2sk(created_at, run_group.run_group_id),
        }
    return {
        **listing,
        "PK": f"TENANT#{run_group.tenant_id}",
        "SK": run_group_sk(run_group.run_group_id),
        "type": HEADER_TYPE,
        # ``writing`` is an invisible creation claim; ``ready`` publishes the group.
        "manifest_state": manifest_state,
        "run_group_id": run_group.run_group_id,
        "tenant_id": run_group.tenant_id,
        "pipeline_id": run_group.pipeline_id,
        "pipeline_name": run_group.pipeline_name,
        # Immutable run parameters — written once, never updated.
        "pipeline_version_id": run_group.pipeline_version_id,
        "environment_id": run_group.environment_id,
        # Floats become Decimal (DynamoDB refuses float): a trigger value may carry them,
        # such as an unsaved crop plan's span confidence from the Reframe editor.
        "trigger_form_values": json.loads(
            json.dumps(run_group.trigger_form_values), parse_float=Decimal
        ),
        "total_subjects": len(run_group.subjects),
        "created_by": run_group.created_by,
        "created_at": created_at,
        "permissions_snapshot": list(run_group.permissions_snapshot),
        "terminal_count": 0,
        "batch_state": "open",
    }


def _run_group_from_items(header: dict[str, Any], subjects: list[dict[str, Any]]) -> RunGroup:
    ordered = sorted(subjects, key=lambda item: (int(item.get("ordinal", 0)), item["ref_key"]))
    return RunGroup(
        run_group_id=header["run_group_id"],
        tenant_id=header["tenant_id"],
        pipeline_id=header["pipeline_id"],
        pipeline_name=header.get("pipeline_name", ""),
        pipeline_version_id=header.get("pipeline_version_id", ""),
        environment_id=header.get("environment_id", ""),
        trigger_form_values=_plain(dict(header.get("trigger_form_values") or {})),
        subjects=[_subject_from_item(item) for item in ordered],
        created_by=header.get("created_by", ""),
        created_at=header.get("created_at", ""),
        permissions_snapshot=[str(p) for p in header.get("permissions_snapshot") or []],
        terminal_count=int(header.get("terminal_count", 0) or 0),
        settled_at=str(header.get("settled_at") or ""),
        batch_state=str(header.get("batch_state") or "open"),
    )


#: Single-partition index of UNSETTLED groups (``domain.batch_settlement``). Written at
#: create, deleted at settlement, queried by the settlement sweeper so a group whose
#: every start failed — which never receives a terminal execution event — still
#: settles. Bounded by the number of open groups, not by history.
OPEN_BATCH_PK = "BATCH#OPEN"


def open_batch_sk(created_at: str, tenant_id: str, run_group_id: str) -> str:
    return f"{created_at}#{tenant_id}#{run_group_id}"


@dataclass(frozen=True)
class RunGroupSummary:
    """One row of a user's run list: the header only, no subject rows."""

    run_group_id: str
    pipeline_id: str
    pipeline_name: str
    total_subjects: int
    created_at: str
    batch_state: str
    terminal_count: int
    settled_at: str


def _summary_from_header(item: dict[str, Any]) -> RunGroupSummary:
    return RunGroupSummary(
        run_group_id=str(item["run_group_id"]),
        pipeline_id=str(item.get("pipeline_id", "")),
        pipeline_name=str(item.get("pipeline_name", "")),
        total_subjects=int(item.get("total_subjects", 0) or 0),
        created_at=str(item.get("created_at", "")),
        batch_state=str(item.get("batch_state") or "open"),
        terminal_count=int(item.get("terminal_count", 0) or 0),
        settled_at=str(item.get("settled_at") or ""),
    )


class InvalidCursor(ValueError):
    """A list cursor this repository did not issue (or for another user's list)."""


def _encode_list_cursor(gsi2sk: str) -> str:
    return base64.urlsafe_b64encode(gsi2sk.encode()).decode().rstrip("=")


def _decode_list_cursor(cursor: str) -> str:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        value = base64.urlsafe_b64decode(padded.encode()).decode()
    except (ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursor("Invalid cursor") from exc
    created_at, sep, run_group_id = value.rpartition("#")
    if not sep or not created_at or not run_group_id:
        raise InvalidCursor("Invalid cursor")
    return value


class RunGroupRepository:
    """DynamoDB repository for ``RUNGROUP#`` headers and their subject rows."""

    class ConditionalCheckFailed(Exception):
        """A conditional write lost its race (state already transitioned)."""

    def __init__(self, table_name: str) -> None:
        self._table = _dynamodb.Table(table_name)

    @staticmethod
    def _key(tenant_id: str, run_group_id: str) -> dict[str, str]:
        return {"PK": f"TENANT#{tenant_id}", "SK": run_group_sk(run_group_id)}

    @staticmethod
    def _subject_key(tenant_id: str, run_group_id: str, ref_key: str) -> dict[str, str]:
        return {"PK": f"TENANT#{tenant_id}", "SK": subject_sk(run_group_id, ref_key)}

    def _subject_items(self, tenant_id: str, run_group_id: str) -> list[dict[str, Any]]:
        """Every subject row of one group (paginated ``Query`` on its item collection)."""
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(f"TENANT#{tenant_id}")
            & Key("SK").begins_with(f"{run_group_sk(run_group_id)}{SUBJECT_INFIX}"),
            "ConsistentRead": True,
        }
        items: list[dict[str, Any]] = []
        while True:
            resp = self._table.query(**kwargs)
            items.extend(resp.get("Items", []))
            if "LastEvaluatedKey" not in resp:
                return items
            kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]

    # ------------------------------------------------------------------
    # Creation (run-group API — sole creator)
    # ------------------------------------------------------------------

    def create(self, run_group: RunGroup) -> RunGroup:
        """Claim the header, write subjects, then publish the group ``ready``.

        Claiming the header FIRST closes the get-then-write race: a colliding create
        cannot touch the winning group's subject rows. ``get`` hides a ``writing``
        header, so a group is never readable with a partial manifest. On a write error,
        rows and the claim are removed best-effort.
        """
        tenant_id, run_group_id = run_group.tenant_id, run_group.run_group_id
        try:
            self._table.put_item(
                Item=_header_to_item(run_group, manifest_state="writing"),
                ConditionExpression="attribute_not_exists(PK) AND attribute_not_exists(SK)",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                raise ValueError(f"Run group {run_group_id} already exists") from exc
            raise

        try:
            with self._table.batch_writer() as batch:
                for ordinal, subject in enumerate(run_group.subjects):
                    batch.put_item(Item=_subject_to_item(tenant_id, run_group_id, ordinal, subject))
                batch.put_item(
                    Item={
                        "PK": OPEN_BATCH_PK,
                        "SK": open_batch_sk(
                            run_group.created_at or utc_iso(), tenant_id, run_group_id
                        ),
                        "type": "BATCH_OPEN",
                        "tenant_id": tenant_id,
                        "run_group_id": run_group_id,
                        "created_at": run_group.created_at or utc_iso(),
                    }
                )
            self._table.update_item(
                Key=self._key(tenant_id, run_group_id),
                UpdateExpression="SET manifest_state = :ready",
                ConditionExpression="manifest_state = :writing",
                ExpressionAttributeValues={":ready": "ready", ":writing": "writing"},
            )
        except Exception:
            self._delete_subject_rows(tenant_id, run_group_id, run_group.subjects)
            try:
                self._table.delete_item(
                    Key=self._key(tenant_id, run_group_id),
                    ConditionExpression="manifest_state = :writing",
                    ExpressionAttributeValues={":writing": "writing"},
                )
            except ClientError:
                logger.warning(
                    "Could not remove an unpublished run-group header",
                    extra={"run_group_id": run_group_id},
                )
            raise
        return run_group

    def _delete_subject_rows(
        self, tenant_id: str, run_group_id: str, subjects: list[RunGroupSubject]
    ) -> None:
        try:
            with self._table.batch_writer() as batch:
                for subject in subjects:
                    batch.delete_item(
                        Key=self._subject_key(tenant_id, run_group_id, subject.ref_key)
                    )
        except ClientError:
            logger.warning(
                "Could not remove the subject rows of an unwritten run group",
                extra={"run_group_id": run_group_id, "subject_count": len(subjects)},
            )

    def get(self, tenant_id: str, run_group_id: str) -> RunGroup | None:
        """The header plus every subject row, scoped to the tenant partition."""
        resp = self._table.get_item(Key=self._key(tenant_id, run_group_id), ConsistentRead=True)
        header = resp.get("Item")
        if not header or header.get("manifest_state", "ready") != "ready":
            return None
        return _run_group_from_items(header, self._subject_items(tenant_id, run_group_id))

    # ------------------------------------------------------------------
    # The user's run list (GSI2) — the Bin's Activity side
    # ------------------------------------------------------------------

    def list_for_user(
        self, tenant_id: str, user_id: str, *, limit: int, cursor: str | None = None
    ) -> tuple[list[RunGroupSummary], str | None]:
        """The user's run groups in the tenant, newest first, one page at a time.

        The cursor carries only the last row's GSI2 sort key; the start key is rebuilt
        here from the CALLER's partition, so a cursor cannot page into another user's
        or tenant's list. Unpublished (``writing``) headers are skipped. A page may be
        short when those are dropped; ``next_cursor`` is ``None`` only at the end.
        """
        pk = user_run_groups_gsi2pk(tenant_id, user_id)
        kwargs: dict[str, Any] = {
            "IndexName": "GSI2",
            "KeyConditionExpression": Key("GSI2PK").eq(pk),
            "ScanIndexForward": False,
            "Limit": limit,
        }
        if cursor:
            gsi2sk = _decode_list_cursor(cursor)
            run_group_id = gsi2sk.rpartition("#")[2]
            kwargs["ExclusiveStartKey"] = {
                "GSI2PK": pk,
                "GSI2SK": gsi2sk,
                "PK": f"TENANT#{tenant_id}",
                "SK": run_group_sk(run_group_id),
            }
        resp = self._table.query(**kwargs)
        rows = [
            _summary_from_header(item)
            for item in resp.get("Items", [])
            if item.get("type") == HEADER_TYPE and item.get("manifest_state", "ready") == "ready"
        ]
        last = resp.get("LastEvaluatedKey")
        next_cursor = _encode_list_cursor(str(last["GSI2SK"])) if last else None
        return rows, next_cursor

    def dismiss(self, tenant_id: str, run_group_id: str, user_id: str) -> bool:
        """Take the group off its creator's run list (every device). Idempotent.

        Only the creator can: ``False`` when the group does not exist or is someone
        else's (the caller cannot tell which). The group and its runs are untouched.
        """
        try:
            self._table.update_item(
                Key=self._key(tenant_id, run_group_id),
                UpdateExpression="REMOVE GSI2PK, GSI2SK SET dismissed_at = if_not_exists(dismissed_at, :now)",
                ConditionExpression="attribute_exists(SK) AND created_by = :user AND #type = :header",
                ExpressionAttributeNames={"#type": "type"},
                ExpressionAttributeValues={
                    ":user": user_id,
                    ":header": HEADER_TYPE,
                    ":now": utc_iso(),
                },
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        return True

    # ------------------------------------------------------------------
    # Per-subject transitions (trigger worker — sole transition writer)
    # ------------------------------------------------------------------

    def transition_subject(
        self,
        tenant_id: str,
        run_group_id: str,
        ref_key: str,
        *,
        to_status: RunGroupAssetStatus,
        expected_status: RunGroupAssetStatus = RunGroupAssetStatus.PENDING,
        execution_id: str | None = None,
        error_class: str | None = None,
    ) -> bool:
        """Conditionally transition one subject's start status.

        Returns ``True`` when the transition was applied, ``False`` when the
        condition failed (the subject was not in ``expected_status`` — e.g. a
        duplicate SQS delivery after the first one already moved it). Callers
        MUST treat ``False`` as "drop the message", never as an error.
        """
        expr_parts = ["#status = :to"]
        names = {"#status": "status"}
        values: dict[str, Any] = {
            ":to": to_status.value,
            ":expected": expected_status.value,
        }
        if execution_id is not None:
            expr_parts.append("#exec = :exec")
            names["#exec"] = "execution_id"
            values[":exec"] = execution_id
        if error_class is not None:
            expr_parts.append("#err = :err")
            names["#err"] = "error_class"
            values[":err"] = error_class

        try:
            self._table.update_item(
                Key=self._subject_key(tenant_id, run_group_id, ref_key),
                UpdateExpression="SET " + ", ".join(expr_parts),
                ConditionExpression="attribute_exists(SK) AND #status = :expected",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                logger.info(
                    "Run-group subject transition dropped (not in expected state)",
                    extra={
                        "run_group_id": run_group_id,
                        "subject_key": ref_key,
                        "to_status": to_status.value,
                        "expected_status": expected_status.value,
                    },
                )
                return False
            raise
        return True

    # ------------------------------------------------------------------
    # Settlement (domain.batch_settlement) — outcome per member, once
    # ------------------------------------------------------------------

    def record_outcome(
        self,
        tenant_id: str,
        run_group_id: str,
        *,
        execution_id: str | None = None,
        ref_key: str | None = None,
        outcome: str,
    ) -> int | None:
        """Record how one member's run ended; return the new terminal count, or ``None``.

        The member is found by ``ref_key`` or, for a terminal execution event, by
        the ``execution_id`` the start transition stamped on it. The write is
        conditional on no outcome being recorded yet, so a redelivered event
        (EventBridge is at-least-once) or a ``failed_start`` that later also
        reports a terminal state counts once. Only a winning write increments the
        header's ``terminal_count``; ``None`` says nothing changed.
        """
        if ref_key is None:
            ref_key = self._ref_key_for_execution(tenant_id, run_group_id, execution_id or "")
            if ref_key is None:
                logger.info(
                    "Settlement outcome for an unknown member; dropped",
                    extra={"run_group_id": run_group_id, "execution_id": execution_id},
                )
                return None
        try:
            self._table.update_item(
                Key=self._subject_key(tenant_id, run_group_id, ref_key),
                UpdateExpression="SET #outcome = :outcome, #finished = :now",
                ConditionExpression="attribute_exists(SK) AND attribute_not_exists(#outcome)",
                ExpressionAttributeNames={"#outcome": "outcome", "#finished": "finished_at"},
                ExpressionAttributeValues={":outcome": outcome, ":now": utc_iso()},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return None
            raise
        resp = self._table.update_item(
            Key=self._key(tenant_id, run_group_id),
            UpdateExpression="ADD #count :one",
            ConditionExpression="attribute_exists(SK)",
            ExpressionAttributeNames={"#count": "terminal_count"},
            ExpressionAttributeValues={":one": 1},
            ReturnValues="UPDATED_NEW",
        )
        return int(resp.get("Attributes", {}).get("terminal_count", 0))

    def _ref_key_for_execution(
        self, tenant_id: str, run_group_id: str, execution_id: str
    ) -> str | None:
        if not execution_id:
            return None
        for item in self._subject_items(tenant_id, run_group_id):
            if item.get("execution_id") == execution_id:
                return str(item["ref_key"])
        return None

    def claim_settlement(self, tenant_id: str, run_group_id: str, *, state: str) -> bool:
        """Mark the group settled exactly once. ``False`` when another writer already did."""
        try:
            resp = self._table.update_item(
                Key=self._key(tenant_id, run_group_id),
                UpdateExpression="SET #settled = :now, #state = :state",
                ConditionExpression="attribute_exists(SK) AND attribute_not_exists(#settled)",
                ExpressionAttributeNames={"#settled": "settled_at", "#state": "batch_state"},
                ExpressionAttributeValues={":now": utc_iso(), ":state": state},
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return False
            raise
        created_at = str((resp.get("Attributes") or {}).get("created_at") or "")
        if created_at:
            # Best-effort: a leftover index row is re-read by the sweeper and found settled.
            try:
                self._table.delete_item(
                    Key={
                        "PK": OPEN_BATCH_PK,
                        "SK": open_batch_sk(created_at, tenant_id, run_group_id),
                    }
                )
            except ClientError:
                logger.warning(
                    "Could not remove the open-batch index row",
                    extra={"run_group_id": run_group_id},
                )
        return True

    def list_open(
        self, *, older_than: str | None = None, limit: int = 200
    ) -> list[tuple[str, str]]:
        """``(tenant_id, run_group_id)`` of unsettled groups, oldest first.

        ``older_than`` (an ISO timestamp) bounds the scan to groups created before it,
        so the sweeper never races a group whose runs are still starting.
        """
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": Key("PK").eq(OPEN_BATCH_PK)
            if older_than is None
            else Key("PK").eq(OPEN_BATCH_PK) & Key("SK").lt(older_than),
            "Limit": limit,
        }
        resp = self._table.query(**kwargs)
        return [
            (str(item["tenant_id"]), str(item["run_group_id"]))
            for item in resp.get("Items", [])
            if item.get("tenant_id") and item.get("run_group_id")
        ]

    # ------------------------------------------------------------------
    # Retry failed starts (run-group API — failed_start→pending only)
    # ------------------------------------------------------------------

    def reset_failed_to_pending(self, tenant_id: str, run_group_id: str) -> list[str]:
        """Transition every ``failed_start`` subject back to ``pending``.

        Each reset is an individual conditional write (``failed_start →
        pending``) so a concurrent worker transition can never be clobbered.
        Returns the subject keys actually reset — exactly the set the caller
        must re-enqueue from the record's FROZEN parameters.
        """
        run_group = self.get(tenant_id, run_group_id)
        if run_group is None:
            raise ValueError(f"Run group {run_group_id} not found")

        reset: list[str] = []
        for subject in run_group.subjects:
            if subject.status is not RunGroupAssetStatus.FAILED_START:
                continue
            applied = self.transition_subject(
                tenant_id,
                run_group_id,
                subject.ref_key,
                to_status=RunGroupAssetStatus.PENDING,
                expected_status=RunGroupAssetStatus.FAILED_START,
            )
            if applied:
                reset.append(subject.ref_key)
                if subject.outcome and not run_group.is_settled:
                    # Settlement had already counted this member as failed_start. The
                    # retry gives it a real run whose terminal event must count instead,
                    # so hand the outcome back; the terminal count follows.
                    self._clear_outcome(tenant_id, run_group_id, subject.ref_key)
        return reset

    def _clear_outcome(self, tenant_id: str, run_group_id: str, ref_key: str) -> None:
        """Undo one recorded outcome (a retried failed start), conditionally."""
        try:
            self._table.update_item(
                Key=self._subject_key(tenant_id, run_group_id, ref_key),
                UpdateExpression="REMOVE #outcome, #finished",
                ConditionExpression="attribute_exists(#outcome)",
                ExpressionAttributeNames={"#outcome": "outcome", "#finished": "finished_at"},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] == "ConditionalCheckFailedException":
                return
            raise
        self._table.update_item(
            Key=self._key(tenant_id, run_group_id),
            UpdateExpression="ADD #count :minus",
            ConditionExpression="attribute_exists(SK) AND #count > :zero",
            ExpressionAttributeNames={"#count": "terminal_count"},
            ExpressionAttributeValues={":minus": -1, ":zero": 0},
        )
