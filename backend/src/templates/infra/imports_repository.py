"""Import jobs repository — ``{prefix}-{env}-template-imports``. DynamoDB adapter.

``PK=TENANT#{tenantId}`` on every item, built with the bare
``runtime_registry.build_tenant_pk``. Sort keys:

    Import job      SK=IMPORTJOB#{sortableId}   (time-sortable ⇒ newest-first native)
    Concurrency     SK=IMPORTCONTROL            (one row; the atomic concurrency counter)

Later stories add ``LINEAGE#{destination}#{runtimeResourceId}`` and
``IMPORTEDENTRY#{entryId}`` here. **No Streams and no projector** — the
imports list is a base-table query, so there is no read model to keep in step.

Three invariants this module exists to enforce, none of which survive being left
to callers:

1. **Creation is atomic with the concurrency check.** ``TransactWriteItems`` of the
   job item plus a conditional counter increment, so the 10-import cap is a
   guarantee rather than advice. A count-then-create is non-atomic against the
   creator write and turns the PRD's hard limit into a race.
2. **Every transition is conditional on the expected prior state *and* the item's
   ``version``.** The state half stops an illegal transition; the version half
   stops a lost update between two legal ones.
3. **``ttl`` is written at the terminal transition and at no other point.** Setting
   it at creation would expire a job parked in ``awaiting_bindings`` while a human
   is still being waited on.

"""

from __future__ import annotations

import os
import time
from collections.abc import Iterable, Sequence
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.errors import ConcurrencyLimitError, JobNotFoundError, JobStateConflictError
from domain.import_job import (
    IMPORT_CONTROL_SK,
    IMPORT_JOB_SK_PREFIX,
    ImportJob,
    RunParameters,
    job_sk,
)
from domain.import_state import (
    ActiveAction,
    JobKind,
    JobState,
    assert_transition,
    is_terminal,
)
from domain.lineage import (
    LINEAGE_SK_PREFIX,
    ResourceLineage,
    lineage_rows_for_job,
    lineage_sk,
)
from infra.installations_repository import InstallationsRepository

# Same-domain sibling: the numeric-normalization policy for opaque JSON round-tripped
# through DynamoDB lives with the repository that first needed it. See `_hydrate`.
from infra.repositories import _decimals_to_native

from shared_utilities.dynamo_utils import floats_to_decimal
from shared_utilities.id_utils import new_sortable_id
from shared_utilities.runtime_registry import build_tenant_pk

logger = Logger(child=True)

_dynamodb = boto3.resource("dynamodb")

#: Hard cap on concurrent imports per tenant. Parked jobs count toward it;
#: cancel is the release valve and park expiry the backstop.
MAX_CONCURRENT_IMPORTS_PER_TENANT = 10

#: Retention window for a *terminal* job. The number is deferred to product +
#: compliance (PRD OQ5); the field and its write point are not. Overridable so the
#: decision, when it lands, is a config change rather than a code change.
DEFAULT_JOB_TTL_DAYS = 90

#: Bounds on a **filtered** imports listing. DynamoDB applies a `FilterExpression`
#: after the read and counts `Limit` against items read, so a filtered page is short
#: unless it reads wider and keeps going. All three numbers exist to make that loop
#: terminate rather than to tune it:
#:
#: * read this many times the page size per round, so an ordinary mixed history fills
#:   a page in one trip;
#: * never read more than this many items in one trip, so a large page size cannot
#:   turn into an unbounded read;
#: * give up after this many rounds and return a short page with a live cursor — a
#:   filter matching nothing must not walk an entire history inside one request.
_FILTER_READ_FACTOR = 4
_MAX_FILTER_READ = 200
_MAX_FILTER_ROUNDS = 5


def _ttl_days() -> int:
    raw = os.environ.get("IMPORT_JOB_TTL_DAYS", "").strip()
    try:
        days = int(raw)
    except ValueError:
        return DEFAULT_JOB_TTL_DAYS
    return days if days > 0 else DEFAULT_JOB_TTL_DAYS


def _now_iso() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


#: Per-resource error text ceiling. One item holds the plan plus up to 100 resource
#: entries against DynamoDB's 400 KB limit, and a destination's verbose
#: payload is what blows that budget. Truncate rather than fail: losing detail is
#: recoverable, losing the state transition is not. The full text is in the
#: correlated log.
MAX_ERROR_MESSAGE_CHARS = 300


#: DynamoDB's hard ceiling on one ``BatchGetItem`` request. The catalog's own page
#: size caps at 100, so the largest allowed page is exactly one round trip — and a
#: future larger page degrades into more round trips rather than into an exception.
BATCH_GET_MAX_KEYS = 100

#: One retry of whatever throughput backpressure left unprocessed. Enough for a
#: page-sized read; leaving it unhandled would silently drop badges under load, and a
#: dropped badge reads as "not imported" rather than as an error.
BATCH_GET_ATTEMPTS = 2


def _bounded(message: str) -> str:
    text = " ".join(str(message).split())
    if len(text) <= MAX_ERROR_MESSAGE_CHARS:
        return text
    return text[: MAX_ERROR_MESSAGE_CHARS - 1] + "…"


class ImportsRepository:
    """Adapter over the import-jobs table."""

    def __init__(self, table_name: str, dynamodb_resource: Any = None) -> None:
        self._table_name = table_name
        self._resource = dynamodb_resource

    @property
    def table(self) -> Any:
        resource = self._resource or _dynamodb
        return resource.Table(self._table_name)

    @property
    def _client(self) -> Any:
        """Low-level client — ``TransactWriteItems`` has no resource-level API."""
        return self.table.meta.client

    @property
    def _service(self) -> Any:
        """Service resource — ``batch_get_item`` is not a table-level operation."""
        return self._resource or _dynamodb

    # ==================================================================
    # Creation — the API is the sole creator
    # ==================================================================

    def create_job(
        self,
        *,
        tenant_id: str,
        run_parameters: RunParameters,
        resource_states: dict[str, dict[str, Any]],
        performed_by: str,
        system_actor: bool = False,
        active_action: str = ActiveAction.IMPORT.value,
        max_concurrent: int = MAX_CONCURRENT_IMPORTS_PER_TENANT,
        warnings: list[str] | None = None,
        kind: str = JobKind.IMPORT.value,
        job_id: str | None = None,
    ) -> ImportJob:
        """Create a job and claim a concurrency slot in one transaction.

        ``job_id`` may be minted by the caller, which is what lets a submission take
        its shared-resource leases under the job's id before the job exists, so a
        refused lease never leaves a job behind.

        The counter increment is conditional on ``active_imports < max_concurrent``
        and shares a transaction with the job's own conditional put, so either both
        land or neither does. Raises ``TEMPLATE-020`` when the slot is unavailable.

        The lock is claimed here rather than by a later write: creation *is* the
        start of the import, and a job that exists with an unclaimed lock is a
        window in which a concurrent action's own guard passes.

        An **update** is created through this same call (``kind="update"``), which is
        the point of making it a first-class job: it inherits the
        concurrency cap, the single-flight lock, the audit trail and the recovery
        machinery with no second implementation. It also inherits the cap deliberately —
        an update does the same volume of destination work as an import and should be
        counted against the same budget.
        """
        job = ImportJob(
            job_id=job_id or new_sortable_id(),
            tenant_id=tenant_id,
            kind=str(kind),
            run_parameters=run_parameters,
            resource_states=resource_states,
            performed_by=performed_by,
            system_actor=system_actor,
            active_action=active_action,
            warnings=list(warnings or []),
            created_at=_now_iso(),
            updated_at=_now_iso(),
        )

        pk = build_tenant_pk(tenant_id)
        item = {
            "PK": pk,
            "SK": job_sk(job.job_id),
            "entity_type": "ImportJob",
            **job.model_dump(
                mode="json",
                # ``tenant_id`` is a projection of ``PK`` and the two computed
                # fields are derived on read — persisting any of them would be a
                # second copy of a fact that can then disagree with the first.
                exclude={"tenant_id", "terminal", "settled"},
                exclude_none=True,
            ),
        }
        # ``run_parameters.variables`` is opaque caller JSON, so a FRACTIONAL supplied
        # variable arrives here as a Python float — which boto3 refuses outright
        # ("Float types are not supported. Use Decimal types instead."), failing the
        # submission with a botocore TypeError that names neither the variable nor the
        # template. ``mode="json"`` does not help: JSON has one number type and a float
        # stays a float. This is the write-side pair of the Decimal conversion in
        # ``_hydrate``, and it uses the same shared helper the templates repository uses
        # for author-supplied bodies.
        item = floats_to_decimal(item)

        try:
            self._client.transact_write_items(
                TransactItems=[
                    {
                        "Put": {
                            "TableName": self._table_name,
                            "Item": item,
                            "ConditionExpression": "attribute_not_exists(SK)",
                        }
                    },
                    {
                        "Update": {
                            "TableName": self._table_name,
                            "Key": {"PK": pk, "SK": IMPORT_CONTROL_SK},
                            "UpdateExpression": (
                                "SET active_imports = if_not_exists(active_imports, :zero) + :one, "
                                "entity_type = :et, updated_at = :now"
                            ),
                            # An absent counter is zero, which is why the guard has
                            # to admit both shapes: the first import a tenant ever
                            # submits has no control item yet.
                            "ConditionExpression": (
                                "attribute_not_exists(active_imports) OR active_imports < :max"
                            ),
                            "ExpressionAttributeValues": {
                                ":zero": 0,
                                ":one": 1,
                                ":max": max_concurrent,
                                ":et": "ImportControl",
                                ":now": _now_iso(),
                            },
                        }
                    },
                ]
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "TransactionCanceledException":
                reasons = [r.get("Code") for r in exc.response.get("CancellationReasons", [])]
                logger.warning(
                    "Import job creation transaction cancelled",
                    extra={"tenant_id": tenant_id, "reasons": reasons},
                )
                # The counter leg is the only one a caller can legitimately trip;
                # the job-put leg guards against a sortable-id collision, which is
                # not a client error and must not be reported as a rate limit.
                if len(reasons) > 1 and reasons[1] == "ConditionalCheckFailed":
                    raise ConcurrencyLimitError(
                        f"tenant is already running the maximum of {max_concurrent} "
                        "concurrent imports; cancel one or wait for it to finish"
                    ) from exc
            raise

        return job

    # ==================================================================
    # Reads — DynamoDB is the sole authority, consistently
    # ==================================================================

    def get_job(self, tenant_id: str, job_id: str) -> ImportJob | None:
        """Point-read a job with ``ConsistentRead``.

        Strong consistency is not an optimization here: an eventually-consistent
        read can move an operational surface *backwards*, rendering a state that
        already stopped holding.
        """
        result = self.table.get_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
            ConsistentRead=True,
        )
        item = result.get("Item")
        return self._hydrate(item) if item else None

    def erase_tenant(self, tenant_id: str) -> int:
        """Delete every item in the tenant's partition. Returns the number deleted.

        The tenant cascade delete (``TenantDeletionRequested``): installations,
        installed-resource records and leases, import jobs, lineage, imported-entry
        aggregates and the import-control row all live under ``TENANT#{tenant_id}``,
        so one partition walk reaches all of them. Keys only are read; the batch
        writer handles the 25-item limit and unprocessed-item retries.
        """
        deleted = 0
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk",
            "ExpressionAttributeValues": {":pk": build_tenant_pk(tenant_id)},
            "ProjectionExpression": "PK, SK",
        }
        with self.table.batch_writer() as batch:
            while True:
                page = self.table.query(**kwargs)
                for item in page.get("Items", []):
                    batch.delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
                    deleted += 1
                marker = page.get("LastEvaluatedKey")
                if not marker:
                    break
                kwargs["ExclusiveStartKey"] = marker
        return deleted

    def list_jobs(
        self,
        tenant_id: str,
        *,
        limit: int = 20,
        cursor: dict[str, Any] | None = None,
        states: Iterable[str] = (),
    ) -> tuple[list[ImportJob], dict[str, Any] | None]:
        """Newest-first page of a tenant's jobs — a base-table query.

        Newest-first needs no index and no sort field: the sort key embeds a
        millisecond timestamp, so ``ScanIndexForward=False`` is the ordering.

        ``states`` filters **inside the query and across rounds**, which is the whole
        reason it lives here rather than in the route. The route used to fetch one page
        and then drop the non-matching rows, and DynamoDB's ``Limit`` counts items *read*
        — so "show me failed imports" on a tenant with twenty completed ones returned an
        empty page beside ``hasMore: true``, and the history read as if the tenant had
        never had a failure. Found by reading the route, not by a test: every fixture had
        fewer jobs than one page.

        So a filtered read keeps querying until it has a full page or the partition is
        exhausted, and it is **bounded** — a filter matching nothing must not walk an
        unbounded history inside one request. On hitting the bound it returns a short
        page with a live cursor, which is honest: there may be more, ask again.

        The returned cursor is derived from the last row actually **returned**, not from
        DynamoDB's ``LastEvaluatedKey``: over-collecting and then trimming would
        otherwise skip every row between the two on the next page.
        """
        wanted = {str(state) for state in states}
        if not wanted:
            jobs, last_key, _ = self._query_jobs_page(tenant_id, limit=limit, cursor=cursor)
            return jobs, last_key

        collected: list[ImportJob] = []
        keys: list[dict[str, Any]] = []
        next_key = cursor
        for _ in range(_MAX_FILTER_ROUNDS):
            page, next_key, page_keys = self._query_jobs_page(
                tenant_id,
                # Read wider than the page: the filter is applied after the read, so
                # asking for exactly `limit` guarantees a short page whenever anything
                # is filtered out.
                limit=min(limit * _FILTER_READ_FACTOR, _MAX_FILTER_READ),
                cursor=next_key,
                states=wanted,
            )
            collected.extend(page)
            keys.extend(page_keys)
            if len(collected) >= limit or next_key is None:
                break

        if len(collected) > limit:
            # Trim, and resume from the last row the caller is actually getting.
            next_key = keys[limit - 1]
            collected = collected[:limit]
        return collected, next_key

    def _query_jobs_page(
        self,
        tenant_id: str,
        *,
        limit: int,
        cursor: dict[str, Any] | None,
        states: set[str] | None = None,
    ) -> tuple[list[ImportJob], dict[str, Any] | None, list[dict[str, Any]]]:
        """One round trip. Returns the hydrated jobs, the next key, and each row's key."""
        params: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "ExpressionAttributeValues": {
                ":pk": build_tenant_pk(tenant_id),
                ":sk": IMPORT_JOB_SK_PREFIX,
            },
            "ScanIndexForward": False,
            "Limit": limit,
            "ConsistentRead": True,
        }
        if states:
            # Sorted so the expression is deterministic — an unordered set would make
            # two identical requests produce two different expressions.
            ordered = sorted(states)
            placeholders = {f":st{index}": state for index, state in enumerate(ordered)}
            params["FilterExpression"] = "#state IN (" + ", ".join(placeholders) + ")"
            params["ExpressionAttributeNames"] = {"#state": "state"}
            params["ExpressionAttributeValues"].update(placeholders)
        if cursor:
            params["ExclusiveStartKey"] = cursor
        result = self.table.query(**params)
        items = result.get("Items", [])
        jobs = [self._hydrate(item) for item in items]
        keys = [{"PK": item["PK"], "SK": item["SK"]} for item in items]
        return jobs, result.get("LastEvaluatedKey"), keys

    def active_import_count(self, tenant_id: str) -> int:
        """Read the concurrency counter.

        The list ``summary`` reads this same item, so the number enforcement uses
        and the number the UI shows are the same by construction rather than by
        two agreeing implementations.
        """
        result = self.table.get_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": IMPORT_CONTROL_SK},
            ConsistentRead=True,
        )
        item = result.get("Item") or {}
        return int(item.get("active_imports", 0))

    # ==================================================================
    # Transitions — conditional on prior state AND version
    # ==================================================================

    def transition(
        self,
        *,
        tenant_id: str,
        job_id: str,
        from_state: str,
        to_state: str,
        expected_version: int,
        active_action: str | None = None,
        active_execution_arn: str | None = None,
        task_token: str | None = None,
        clear_task_token: bool = False,
    ) -> ImportJob:
        """Write one job-state transition, or raise.

        The transition must be declared in ``ALLOWED_TRANSITIONS`` — checked in the
        pure domain first, so an undeclared transition cannot even be *attempted*
        against the table, and the error names what is legal.

        Reaching a terminal state does three further things **in the same write**:
        stamps ``ttl`` (and only here), releases the ``active_action`` lock, and —
        when nothing is still in flight, i.e. the job also becomes *settled* —
        decrements the concurrency counter exactly once.

        Raises:
            JobStateConflictError: (``TEMPLATE-021``) the prior state or version did
                not match — a concurrent action got there first.
        """
        assert_transition(from_state, to_state)

        terminal = is_terminal(to_state)
        was_terminal = is_terminal(from_state)
        # A terminal transition is the last write of a run, so by the time
        # it lands `in_flight_tasks` is authoritative for whether the job settles.
        current = self.get_job(tenant_id, job_id)
        if current is None:
            raise JobNotFoundError(f"import job {job_id} not found")

        # **A job occupies a concurrency slot exactly while it is unsettled**, and that
        # is the whole accounting: claimed at creation, released the first time the job
        # settles, re-claimed if it ever leaves a terminal state, released again.
        #
        # `was_terminal` is what makes it balance, and it is not a refinement. Without
        # it a terminal→terminal transition — which every rollback finalize is — would
        # decrement a slot the job had already given back. The counter's own
        # `active_imports > 0` guard then fails the *whole transaction*, so the finalize
        # does not merely miscount: it raises, and a rollback that has just deleted the
        # tenant's resources cannot record that it finished.
        settles = terminal and current.in_flight_tasks == 0 and not was_terminal
        # The mirror. A retry re-opens a settled job, so the job is occupying a slot
        # again and its own finalize will release one. Deliberately **not** capped: the
        # cap is a gate on *starting new work*, and refusing a recovery on a job
        # that already exists would leave real debris uncleanable at exactly the moment
        # a tenant is at their limit.
        reopens = was_terminal and not terminal

        sets = [
            "#state = :to",
            "version = :next_version",
            "updated_at = :now",
        ]
        removes: list[str] = []
        names = {"#state": "state"}
        values: dict[str, Any] = {
            ":to": str(to_state),
            ":from": str(from_state),
            ":expected_version": expected_version,
            ":next_version": expected_version + 1,
            ":now": _now_iso(),
        }

        if terminal:
            sets.append("#ttl = :ttl")
            names["#ttl"] = "ttl"
            values[":ttl"] = int(time.time()) + _ttl_days() * 86400
            # The machine holding the lock releases it on its own terminal write.
            # `StopExecution` never releases it; the drain does.
            sets.append("active_action = :lock")
            values[":lock"] = ActiveAction.NONE.value
        elif active_action is not None:
            sets.append("active_action = :lock")
            values[":lock"] = str(active_action)

        if active_execution_arn is not None:
            sets.append("active_execution_arn = :arn")
            values[":arn"] = active_execution_arn
        if clear_task_token:
            removes.append("task_token")
        elif task_token is not None:
            sets.append("task_token = :token")
            values[":token"] = task_token

        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)

        pk = build_tenant_pk(tenant_id)
        job_update = {
            "TableName": self._table_name,
            "Key": {"PK": pk, "SK": job_sk(job_id)},
            "UpdateExpression": expression,
            "ConditionExpression": "#state = :from AND version = :expected_version",
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": values,
        }

        slot_change: dict[str, Any] | None = None
        if settles:
            # Releasing the slot must happen exactly once — so it rides the same
            # conditional write that settles the job. A separate decrement could be
            # retried and would drift the counter below zero, silently raising the
            # tenant's real concurrency ceiling.
            slot_change = {
                "TableName": self._table_name,
                "Key": {"PK": pk, "SK": IMPORT_CONTROL_SK},
                "UpdateExpression": (
                    "SET active_imports = active_imports - :one, updated_at = :now"
                ),
                # Never below zero: a counter that can go negative is a counter that
                # stops enforcing anything.
                "ConditionExpression": "active_imports > :zero",
                "ExpressionAttributeValues": {":one": 1, ":zero": 0, ":now": _now_iso()},
            }
        elif reopens:
            slot_change = {
                "TableName": self._table_name,
                "Key": {"PK": pk, "SK": IMPORT_CONTROL_SK},
                "UpdateExpression": (
                    "SET active_imports = if_not_exists(active_imports, :zero) + :one, "
                    "entity_type = :et, updated_at = :now"
                ),
                "ExpressionAttributeValues": {
                    ":one": 1,
                    ":zero": 0,
                    ":et": "ImportControl",
                    ":now": _now_iso(),
                },
            }

        if slot_change is None:
            try:
                self.table.update_item(**{k: v for k, v in job_update.items() if k != "TableName"})
            except ClientError as exc:
                self._raise_conflict(exc, job_id, from_state, to_state)
        else:
            try:
                self._client.transact_write_items(
                    TransactItems=[{"Update": job_update}, {"Update": slot_change}]
                )
            except ClientError as exc:
                self._raise_conflict(exc, job_id, from_state, to_state)

        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")

        return updated

    # ==================================================================
    # Per-resource axes — attribute-scoped, one writing machine each
    # ==================================================================

    def set_resource_state(
        self,
        *,
        tenant_id: str,
        job_id: str,
        resource_logical_id: str,
        create_status: str | None = None,
        rollback_status: str | None = None,
        update_status: str | None = None,
        runtime_resource_id: str | None = None,
        destination_scope: str | None = None,
        seed_version: str | None = None,
        possibly_created: bool | None = None,
        activated: bool | None = None,
        error_code: str | None = None,
        error_message: str | None = None,
        note: str | None = None,
        clear_error: bool = False,
        create_attempted: bool | None = None,
        waiting_for_models: Sequence[str] | None = None,
    ) -> ImportJob:
        """Write one resource's axes without touching the job state or other rows.

        ``waiting_for_models`` names the self-hosted models a resource is held back for
        (its activation, or on an upgrade its update, runs once they are ready). An empty
        sequence removes the attribute.

        ``create_attempted`` marks that a create request has been sent for the row. A
        later attempt that is told the identity is already held can then tell "an earlier
        attempt of mine may have created it" from "something else holds it".

        **Attribute-scoped on purpose.** A full-item write would make two resources
        in the same parallel level clobber each other, and the surviving write would
        look perfectly valid. The update addresses exactly
        ``resource_states.{logical_id}.{attribute}``, so concurrent creations inside
        one topological level are independent.

        ``create_status`` and ``rollback_status`` are separate parameters because they
        have separate writing machines — the import machine never writes a
        rollback outcome and vice versa. Passing both is a caller error rather than a
        supported combination, and is refused.

        ``update_status`` is the third axis and has its own machine again. It is
        **not** mutually exclusive with ``create_status``: an update's ``ADD``
        disposition goes through the create path and legitimately writes both — one
        recording that the resource came into existence, the other that it did so as
        part of this update. It *is* refused alongside ``rollback_status``, because
        updating and removing the same resource in one write is incoherent.

        Error detail is **bounded** to a code plus one short line: the item
        holds up to 100 of these against DynamoDB's 400 KB limit, and unbounded
        destination text is how that budget gets blown in production rather than in
        test. A message that would exceed the bound is truncated rather than dropped
        — losing detail is recoverable, losing the state transition is not.

        ``note`` is the counterpart for an outcome that **succeeded and still needs
        explaining** — "the target version changes nothing here", "kept this tenant's
        version". Bounded the same way and by the same argument. It is a separate
        attribute from ``error_message`` rather than the same one under a null code,
        because a surface that reads one field and infers severity from a sibling gets it
        wrong exactly once and then shows a correct outcome as a failure.

        ``clear_error`` removes both error attributes, for the one case that needs it: a
        resource recovering from ``created_inactive`` becomes live, and its recorded
        refusal is then a caption on a resource that no longer has that problem. A
        REMOVE rather than empty strings, so "no error" is the *absence* of the keys on
        the way out — one truthiness test on the client instead of two.

        ``destination_scope`` records **which partition of the destination the resource
        landed in**, for a destination that has more than one (today: entity-views,
        whose lifecycle routes take a ``?scope=`` partition selector). It rides here
        beside ``runtime_resource_id`` because it is the same kind of fact — part of
        the created resource's address — and because the later phases that need it
        (activate, rollback's observe and delete) read this row and do not have the
        authored body in hand. Absent means the caller's own tenant partition, which is
        both every other destination's only partition and the safe answer.

        ``seed_version`` records the **version the publish (seed) step minted**, for a
        destination whose activation sets a default-version pointer that must *name* it
        (today: agents and skills, whose ``PUT …/default-version`` and
        ``PATCH …/skills/{id}`` take the version in the body). It rides here for exactly
        the reason ``destination_scope`` does: the ``activate`` phase runs separately,
        reads this row, and does not have the publish response in hand. The version is
        service-minted (``readOnly`` in the API contract), so it is read back rather than known by
        construction. Absent means "no version to carry" — every other destination,
        whose activation addresses the version in the path or is a bare trigger.
        """
        if create_status is not None and rollback_status is not None:
            raise ValueError(
                "create_status and rollback_status have separate writing machines; set one per call"
            )
        if update_status is not None and rollback_status is not None:
            raise ValueError(
                "updating and removing the same resource in one write is incoherent; "
                "set one per call"
            )
        if clear_error and (error_code is not None or error_message is not None):
            raise ValueError("clear_error cannot be combined with an error_code or error_message")

        base = "resource_states.#rid"
        sets: list[str] = []
        removes: list[str] = []
        names: dict[str, str] = {"#rid": resource_logical_id}
        values: dict[str, Any] = {}

        def assign(attribute: str, value: Any) -> None:
            placeholder = f":{attribute}"
            names[f"#{attribute}"] = attribute
            sets.append(f"{base}.#{attribute} = {placeholder}")
            values[placeholder] = value

        if create_status is not None:
            assign("create_status", str(create_status))
        if rollback_status is not None:
            assign("rollback_status", str(rollback_status))
        if update_status is not None:
            assign("update_status", str(update_status))
        if runtime_resource_id is not None:
            assign("runtime_resource_id", runtime_resource_id)
        if destination_scope is not None:
            assign("destination_scope", str(destination_scope))
        if seed_version is not None:
            assign("seed_version", str(seed_version))
        if possibly_created is not None:
            assign("possibly_created", bool(possibly_created))
        if create_attempted is not None:
            assign("create_attempted", bool(create_attempted))
        if activated is not None:
            # Orthogonal to both status axes, so it is NOT covered by the
            # create/rollback mutual exclusion above: activation is a third phase.
            assign("activated", bool(activated))
        if error_code is not None:
            assign("error_code", str(error_code))
        if error_message is not None:
            assign("error_message", _bounded(error_message))
        if note is not None:
            assign("note", _bounded(note))
        if clear_error:
            for attribute in ("error_code", "error_message"):
                names[f"#{attribute}"] = attribute
                removes.append(f"{base}.#{attribute}")
        if waiting_for_models is not None:
            if waiting_for_models:
                assign("waiting_for_models", sorted({str(m) for m in waiting_for_models}))
            else:
                names["#waiting_for_models"] = "waiting_for_models"
                removes.append(f"{base}.#waiting_for_models")

        if not sets and not removes:
            raise ValueError("set_resource_state requires at least one attribute")

        sets.append("version = version + :one")
        sets.append("updated_at = :now")
        values[":one"] = 1
        values[":now"] = _now_iso()

        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)

        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=expression,
                # The row must already exist — it is created with the job, so an
                # absent one means the plan and the write disagree about the
                # resource set, which must fail loudly rather than add a row.
                ConditionExpression=f"attribute_exists({base})",
                ExpressionAttributeNames=names,
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobStateConflictError(
                    f"resource {resource_logical_id!r} is not part of job {job_id}"
                ) from exc
            raise

        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")

        if runtime_resource_id and create_status is not None:
            # Lineage's reverse direction, recorded the moment the resource becomes
            # addressable. Scoped to the row just written rather than folding the whole
            # job, so a create in a parallel level does not rewrite its sibling's
            # lineage.
            self._project_lineage(updated, resource_logical_id)

        return updated

    def _project_lineage(self, job: ImportJob, resource_logical_id: str) -> None:
        """Record one resource's provenance, never raising outward.

        Same isolation as the imported-entry projection and for the same reason: the
        creation record is the authority, and a failed projection must not turn a
        successful create into a failed one — which would then be *retried*, and a
        retried create of a resource that exists is the one outcome idempotency is
        there to prevent.
        """
        try:
            rows = [
                row
                for row in lineage_rows_for_job(
                    entry=dict(job.run_parameters.entry or {}),
                    resource_states=job.resource_states,
                    plan=dict(job.run_parameters.plan or {}),
                    job_id=job.job_id,
                    at=job.updated_at or _now_iso(),
                )
                if row.resource_logical_id == resource_logical_id
            ]
            self.put_lineage(tenant_id=job.tenant_id, rows=rows)
        except Exception:  # noqa: BLE001 — a projection must not fail a creation
            logger.exception(
                "Failed to project resource lineage",
                extra={
                    "job_id": job.job_id,
                    "resource_logical_id": resource_logical_id,
                    "tenant_id": job.tenant_id,
                },
            )

    def claim_action(
        self,
        *,
        tenant_id: str,
        job_id: str,
        action: str,
        expected_state: str,
        expected_version: int,
    ) -> ImportJob:
        """Take the single-flight lock **without** changing the job's state.

        Rollback needs this and retry does not: a retry moves the job back to
        ``in_progress``, so its lock rides that transition, while a rollback deliberately
        **leaves the state alone** — the job keeps its ``partial_failed`` or ``cancelled``
        pill while per-resource rows tick through deletion, because the outcome of the
        import has not changed and overwriting it would lose the record of what happened.

        Conditional on the lock being free, on the state being what the caller decided
        against, and on the item version. All three, because the three failures are
        different: another action already running, a job that moved underneath the
        eligibility check, and a lost update between two legal writes.

        Raises:
            JobStateConflictError: (``TEMPLATE-022``) — the concurrent-action refusal.
        """
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=(
                    "SET active_action = :action, version = version + :one, updated_at = :now"
                ),
                ConditionExpression=(
                    "active_action = :free AND #state = :state AND version = :expected_version"
                ),
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":action": str(action),
                    ":free": ActiveAction.NONE.value,
                    # The state the *caller's* eligibility decision was made against, not
                    # a state read here — reading it inside the write would make the guard
                    # trivially true and it would stop guarding anything.
                    ":state": str(expected_state),
                    ":expected_version": expected_version,
                    ":one": 1,
                    ":now": _now_iso(),
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobStateConflictError(
                    f"import job {job_id} already has an action in flight, or changed "
                    "underneath this request"
                ) from exc
            raise
        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")
        return updated

    def set_task_token(self, *, tenant_id: str, job_id: str, task_token: str) -> ImportJob:
        """Store the resume credential on a **parked** job.

        Attribute-scoped and conditional on the job still being parked. The condition is
        the point: a token stored on a job that has since been cancelled would be a live
        callback against a terminal record, and the only thing standing between that and
        a resumed-after-cancel import is this guard.

        Not part of the parking transition, because the transition is written by the plan
        phase and the token is issued to the *next* state — the waiting one. Two writes is
        the honest shape; folding them would mean the plan phase inventing a token it
        does not have.

        **Either park qualifies.** The condition named only ``awaiting_bindings``, so an
        update parked on conflicts could never store its credential — the write was refused
        and ``resolve_conflicts`` would then find no token to resume. The park handler has
        always accepted both states; this is the write it delegates to, and the two have to
        agree on what "parked" means.
        """
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=(
                    "SET task_token = :token, version = version + :one, updated_at = :now"
                ),
                ConditionExpression="#state IN (:bindings, :conflicts)",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":token": task_token,
                    ":bindings": JobState.AWAITING_BINDINGS.value,
                    ":conflicts": JobState.AWAITING_CONFLICT_RESOLUTION.value,
                    ":one": 1,
                    ":now": _now_iso(),
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobStateConflictError(
                    f"import job {job_id} is no longer parked; refusing to store a "
                    "resume credential on it"
                ) from exc
            raise
        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")
        return updated

    def set_model_states(
        self,
        *,
        tenant_id: str,
        job_id: str,
        model_states: dict[str, dict[str, Any]],
        wait_started_at: str | None = None,
        reset_wait: bool = False,
    ) -> ImportJob:
        """Write the job's model states, whole, and optionally its wait clock.

        Written only by the job's own ``ensure_models`` and ``check_models`` steps, which
        run one at a time in one execution, so the whole map is the unit. ``reset_wait``
        clears the clock (a new request starts a new wait); ``wait_started_at`` stamps it,
        and is a no-op when it is already set, so a retried check never restarts the clock.
        """
        sets = ["model_states = :states", "version = version + :one", "updated_at = :now"]
        values: dict[str, Any] = {":states": model_states, ":one": 1, ":now": _now_iso()}
        removes: list[str] = []
        if reset_wait:
            removes.append("models_wait_started_at")
        elif wait_started_at is not None:
            sets.append("models_wait_started_at = if_not_exists(models_wait_started_at, :started)")
            values[":started"] = wait_started_at
        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=expression,
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobNotFoundError(f"import job {job_id} not found") from exc
            raise
        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")
        return updated

    def set_bindings(
        self, *, tenant_id: str, job_id: str, bindings: dict[str, Any], expected_version: int
    ) -> ImportJob:
        """Record binding answers on a parked job — the one post-creation write to
        ``run_parameters``.

        ``run_parameters`` is otherwise written once and never rewritten, because
        it is the audit answer to "what did this import run with". Bindings are the single
        exception the design carves out, and it is scoped to exactly that attribute:
        ``run_parameters.bindings``, never the whole map, so the plan, the variables and
        the actor permissions cannot be touched by this path even by accident.

        Conditional on the job still being parked **and** on the item version, so two
        submissions racing to answer the same park cannot interleave into a half-merged
        answer set.
        """
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=(
                    "SET run_parameters.#bindings = :bindings, "
                    "version = version + :one, updated_at = :now"
                ),
                ConditionExpression="#state = :parked AND version = :expected_version",
                ExpressionAttributeNames={"#state": "state", "#bindings": "bindings"},
                ExpressionAttributeValues={
                    ":bindings": bindings,
                    ":parked": JobState.AWAITING_BINDINGS.value,
                    ":expected_version": expected_version,
                    ":one": 1,
                    ":now": _now_iso(),
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobStateConflictError(
                    f"import job {job_id} was not parked at the expected version; "
                    "another submission changed it first"
                ) from exc
            raise
        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")
        return updated

    def set_update_choices(
        self, *, tenant_id: str, job_id: str, choices: dict[str, str], expected_version: int
    ) -> ImportJob:
        """Record conflict decisions on a parked update.

        The update's counterpart to :meth:`set_bindings`, and scoped just as narrowly:
        exactly ``run_parameters.update.choices``, never the whole ``update`` map. The
        frozen plan sits beside it and must not be reachable from this path — a write
        that could touch it would let a resolution rewrite the very document it is being
        judged against.

        Conditional on the job still being parked **and on its version**, exactly as
        ``set_bindings`` is. The parked check alone is not enough now that the route merges:
        it reads the existing choices, unions its own in, and writes the result, so two
        callers answering the same park both see ``{a}``, both write a union, and the second
        silently drops the first's answer. Both are parked throughout, so only the version
        catches it.
        """
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=(
                    "SET run_parameters.#update.#choices = :choices, "
                    "version = version + :one, updated_at = :now"
                ),
                ConditionExpression=(
                    "#state = :parked AND version = :expected_version "
                    "AND attribute_exists(run_parameters.#update)"
                ),
                ExpressionAttributeNames={
                    "#state": "state",
                    "#update": "update",
                    "#choices": "choices",
                },
                ExpressionAttributeValues={
                    ":choices": dict(choices),
                    ":parked": JobState.AWAITING_CONFLICT_RESOLUTION.value,
                    ":expected_version": expected_version,
                    ":one": 1,
                    ":now": _now_iso(),
                },
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                raise JobStateConflictError(
                    f"update job {job_id} is not parked on conflicts; "
                    "another submission changed it first"
                ) from exc
            raise
        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")
        return updated

    def record_pre_update_snapshot(
        self, *, tenant_id: str, job_id: str, resource_logical_id: str, snapshot: dict[str, Any]
    ) -> bool:
        """Store the pre-update values of the fields an update is about to overwrite.

        For the one destination with no version axis (agents): ``PATCH``
        mutates in place, so without this the prior state is simply gone and "undo that"
        has no answer. Bounded to the touched fields by the caller, because this is
        tenant content in a job record and the smallest sufficient copy is the only
        defensible amount.

        Written to ``run_parameters.update.pre_update_snapshots``, which is the second
        and last carve-out from the rule "``run_parameters`` is written once" — the same
        shape as ``set_bindings``, and scoped to exactly one attribute so the frozen plan
        beside it stays unreachable from this path.

        Best-effort: a failure here is logged, reported to the caller and swallowed. The
        alternative is refusing an update the user approved because a *revert aid* could
        not be stored, which trades a certain loss of function for a possible one. The
        return value exists so the caller can say so on the resource row — a silently
        missing snapshot is an undo button that is not there and was never mentioned.

        Returns ``True`` when the snapshot is stored (or there was nothing to store).
        """
        if not snapshot:
            return True
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
                UpdateExpression=(
                    "SET run_parameters.#update.#snapshots.#rid = :snapshot, "
                    "version = version + :one, updated_at = :now"
                ),
                ConditionExpression="attribute_exists(run_parameters.#update)",
                ExpressionAttributeNames={
                    "#update": "update",
                    "#snapshots": "pre_update_snapshots",
                    "#rid": resource_logical_id,
                },
                ExpressionAttributeValues={
                    ":snapshot": snapshot,
                    ":one": 1,
                    ":now": _now_iso(),
                },
            )
        except ClientError:
            logger.exception(
                "Could not store a pre-update snapshot; this resource will not be revertible",
                extra={"job_id": job_id, "resource_logical_id": resource_logical_id},
            )
            return False
        return True

    def attach_execution(self, *, tenant_id: str, job_id: str, execution_arn: str) -> ImportJob:
        """Record the execution handle without touching job state.

        Deliberately not part of the creating transaction: the job must be durable
        *before* the execution starts, or a start that succeeds against a write that
        failed leaves an orphan execution mutating a job that does not exist. So the
        arn is attached afterwards, and a job briefly without one is a normal state.
        """
        self.table.update_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
            UpdateExpression=(
                "SET active_execution_arn = :arn, version = version + :one, updated_at = :now"
            ),
            ConditionExpression="attribute_exists(SK)",
            ExpressionAttributeValues={
                ":arn": execution_arn,
                ":one": 1,
                ":now": _now_iso(),
            },
        )
        updated = self.get_job(tenant_id, job_id)
        if updated is None:  # pragma: no cover — the write above just succeeded
            raise JobNotFoundError(f"import job {job_id} not found")
        return updated

    def adjust_in_flight(self, *, tenant_id: str, job_id: str, delta: int) -> int:
        """Increment or decrement ``in_flight_tasks`` and return the new value.

        The in-flight counter. Incremented when a task is dispatched, decremented by that
        task's own write, and ``settled`` is derived from it — so a job that goes
        terminal while this is non-zero keeps its concurrency slot until the
        straggler lands.

        The decrement is floored at zero by a conditional guard rather than by
        arithmetic: a negative in-flight count would make ``settled`` true forever
        and release the slot twice.
        """
        expression = "SET in_flight_tasks = if_not_exists(in_flight_tasks, :zero) + :delta"
        condition = None
        if delta < 0:
            condition = "in_flight_tasks > :zero"
        params: dict[str, Any] = {
            "Key": {"PK": build_tenant_pk(tenant_id), "SK": job_sk(job_id)},
            "UpdateExpression": expression,
            "ExpressionAttributeValues": {":zero": 0, ":delta": int(delta)},
            "ReturnValues": "UPDATED_NEW",
        }
        if condition:
            params["ConditionExpression"] = condition
        try:
            result = self.table.update_item(**params)
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                logger.warning(
                    "Refused an in-flight decrement that would go negative",
                    extra={"job_id": job_id, "delta": delta},
                )
                return 0
            raise
        return int(result.get("Attributes", {}).get("in_flight_tasks", 0))

    # ==================================================================
    # The imported-entry aggregate — one item per (tenant, catalog entry)
    # ==================================================================

    def record_update(
        self,
        *,
        tenant_id: str,
        job_id: str,
        from_version: str,
        to_version: str,
        updated: Sequence[tuple[str, str]] = (),
        orphaned: Sequence[tuple[str, str]] = (),
        at: str | None = None,
    ) -> None:
        """Move an entry's recorded version to the update's target.

        **This is what makes the stale chip clear.** Currency compares the
        aggregate's ``last_version`` against the newest version the tenant may see. An
        update changes resources in place, so unless ``last_version`` moves, the entry
        keeps reporting ``update_available`` after the very update that answered it —
        which is precisely what the fresh-import path does today (importing a newer pipeline release leaves the old row stale forever and doubles
        the tenant's resources).

        Three writes, and each is deliberately *not* something else:

        * the aggregate's version moves, with ``template_updated_from`` / ``template_updated_by_job``
          recorded beside it. Currency then needs **no special-casing** — it reads
          ``last_version``, computes ``current``, and the provenance is here for anyone
          who asks;
        * each updated resource's lineage row moves its ``entry_version`` too, because
          the runtime id did **not** change and per-resource currency reads the row.
          Leaving it behind would make the resource report stale while the entry
          reports current, which is worse than either being wrong alone;
        * orphaned rows are **marked, never removed** — the product rules out uninstall and
          the tenant may now depend on the resource. The mark is the only honest way to
          distinguish an unmaintained resource from a maintained one.

        ``live`` is never written here. Liveness has exactly one owner and an
        update is not a liveness event: nothing was created and nothing was removed.

        ``updated`` and ``orphaned`` are ``(destination, runtime_resource_id)`` pairs —
        the lineage key — because that is what the caller has from the plan, and
        re-deriving it here would be a second place the key is built.

        Both branches stamp ``template_updated_at``. The orphaned branch is not a lesser event:
        "this resource stopped being maintained by its template" is a fact with a date,
        and answering *when* from ``template_updated_by_job`` would mean a job lookup per row.
        """
        stamp = at or _now_iso()
        pk = build_tenant_pk(tenant_id)

        for destination, runtime_id in updated:
            if not destination or not runtime_id:
                continue
            try:
                self.table.update_item(
                    Key={"PK": pk, "SK": lineage_sk(destination, runtime_id)},
                    UpdateExpression=(
                        "SET entry_version = :to_version, template_updated_from = :from_version, "
                        "template_updated_by_job = :job_id, template_updated_at = :at, updated_at = :at"
                    ),
                    # The row must exist. An absent one means the plan pointed at a
                    # resource with no provenance, which is a fault to surface rather
                    # than a row to invent — inventing it would claim this job created
                    # something it only updated.
                    ConditionExpression="attribute_exists(SK)",
                    ExpressionAttributeValues={
                        ":to_version": to_version,
                        ":from_version": from_version,
                        ":job_id": job_id,
                        ":at": stamp,
                    },
                )
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise
                logger.warning(
                    "No lineage row for an updated resource; provenance not moved",
                    extra={
                        "job_id": job_id,
                        "destination": destination,
                        "runtime_resource_id": runtime_id,
                    },
                )

        for destination, runtime_id in orphaned:
            if not destination or not runtime_id:
                continue
            try:
                self.table.update_item(
                    Key={"PK": pk, "SK": lineage_sk(destination, runtime_id)},
                    UpdateExpression=(
                        "SET orphaned_by_template_update = :true, template_updated_by_job = :job_id, "
                        "template_updated_at = :at, updated_at = :at"
                    ),
                    ConditionExpression="attribute_exists(SK)",
                    ExpressionAttributeValues={":true": True, ":job_id": job_id, ":at": stamp},
                )
            except ClientError as exc:
                if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                    raise

    # ==================================================================
    # Per-resource lineage — the reverse direction
    # ==================================================================

    def put_lineage(self, *, tenant_id: str, rows: Sequence[ResourceLineage]) -> None:
        """Record the source of each runtime resource an import created.

        Written when the runtime id first lands, not at the terminal transition, for
        two reasons that both bite in production:

        * a deletion event for a resource created early in a long import would
          otherwise find no item to mark, and
        * a resource created by a job that never reaches a clean terminal state — a
          cancel with a straggler — would have no provenance at all.

        **Never resurrects.** ``live`` is written with ``if_not_exists``, so
        re-recording lineage for a resource the tenant has since deleted leaves it
        removed. The activate phase legitimately re-writes the same runtime id, so
        this is not a hypothetical.
        """
        pk = build_tenant_pk(tenant_id)
        for row in rows:
            self.table.update_item(
                Key={"PK": pk, "SK": lineage_sk(row.destination, row.runtime_resource_id)},
                UpdateExpression=(
                    "SET entity_type = :et, destination = :destination, "
                    "runtime_resource_id = :runtime_id, #plane = :plane, "
                    "entry_id = :entry_id, entry_version = :entry_version, "
                    "resource_logical_id = :logical_id, job_id = :job_id, "
                    "resource_key = :resource_key, "
                    "created_at = if_not_exists(created_at, :at), "
                    "live = if_not_exists(live, :live), updated_at = :at"
                ),
                ExpressionAttributeNames={"#plane": "plane"},
                ExpressionAttributeValues={
                    ":et": "ResourceLineage",
                    ":destination": row.destination,
                    ":runtime_id": row.runtime_resource_id,
                    ":plane": row.plane,
                    ":entry_id": row.entry_id,
                    ":entry_version": row.entry_version,
                    ":logical_id": row.resource_logical_id,
                    ":resource_key": row.resource_key,
                    ":job_id": row.job_id,
                    ":at": row.created_at or _now_iso(),
                    ":live": True,
                },
            )

    def get_lineage(
        self, tenant_id: str, *, destination: str, runtime_resource_id: str
    ) -> ResourceLineage | None:
        """Resolve one runtime resource back to its source."""
        result = self.table.get_item(
            Key={
                "PK": build_tenant_pk(tenant_id),
                "SK": lineage_sk(destination, runtime_resource_id),
            },
            ConsistentRead=True,
        )
        item = result.get("Item")
        return self._hydrate_lineage(item) if item else None

    def live_lineage_for_resource(
        self, tenant_id: str, *, destination: str, resource_key: str
    ) -> list[ResourceLineage]:
        """Every live runtime resource of ``destination`` minted for ``resource_key``.

        A partition query over one destination's lineage rows, filtered on the key and
        paged to the end (a filtered page is one page, not one match). Read only when a
        create is told its identity is taken, to tell this installation's own earlier
        copy from a resource no template manages.
        """
        rows: list[ResourceLineage] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :prefix)",
            "FilterExpression": "resource_key = :key AND live = :live",
            "ExpressionAttributeValues": {
                ":pk": build_tenant_pk(tenant_id),
                ":prefix": f"{LINEAGE_SK_PREFIX}{destination}#",
                ":key": resource_key,
                ":live": True,
            },
            "ConsistentRead": True,
        }
        while True:
            page = self.table.query(**kwargs)
            rows.extend(self._hydrate_lineage(item) for item in page.get("Items") or [])
            if not page.get("LastEvaluatedKey"):
                return rows
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def record_destination_baseline(
        self,
        *,
        tenant_id: str,
        destination: str,
        runtime_resource_id: str,
        observed_updated_at: str,
        observed_revision: int | None = None,
    ) -> bool:
        """Record what the destination itself reports, as the modification baseline.

        Called once per landed resource at the end of an import, after creation *and*
        activation have both finished writing. Records two things: the destination's
        ``updatedAt``, and its edit counter where it publishes one. The counter is the
        signal that survives our own later writes — see
        ``DestinationSpec.revision_field`` — and the timestamp is the fallback for
        destinations that publish no counter.

        **Write-once** (``if_not_exists``), and that is the conservative direction on
        purpose. A later run that activates the resource again — a reactivation, a retry —
        would otherwise move the baseline *past* an edit the tenant made in between, and
        the resource would read as untouched and become deletable. Keeping the first
        baseline means such a resource reads as modified and is retained: wrong in the
        harmless direction.

        Conditional on the item existing, so a read-back for a resource with no lineage
        row writes nothing rather than conjuring provenance — the same rule
        :meth:`record_lifecycle` follows. Returns whether anything was written.
        """
        if not observed_updated_at and observed_revision is None:
            return False

        sets = ["updated_at = :at"]
        values: dict[str, Any] = {":at": _now_iso()}
        if observed_updated_at:
            sets.append("destination_updated_at = if_not_exists(destination_updated_at, :observed)")
            values[":observed"] = observed_updated_at
        if observed_revision is not None:
            sets.append("destination_revision = if_not_exists(destination_revision, :revision)")
            values[":revision"] = observed_revision

        try:
            self.table.update_item(
                Key={
                    "PK": build_tenant_pk(tenant_id),
                    "SK": lineage_sk(destination, runtime_resource_id),
                },
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression="attribute_exists(PK)",
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                logger.info(
                    "No lineage item to baseline",
                    extra={"destination": destination, "runtime_resource_id": runtime_resource_id},
                )
                return False
            raise

    def advance_destination_baseline(
        self,
        *,
        tenant_id: str,
        destination: str,
        runtime_resource_id: str,
        observed_updated_at: str,
        observed_revision: int | None,
        expected_revision: int | None,
        expected_updated_at: str,
    ) -> bool:
        """Move the modification baseline to an in-place upgrade's own write.

        The counterpart :meth:`record_destination_baseline` cannot be: that write is
        once-only on purpose, so an upgrade that wrote to an existing resource left the
        baseline at the import, and the next uninstall read our own upgrade as a tenant
        edit. Only called once :func:`domain.rollback.upgrade_baseline_may_advance` has
        established there was no tenant edit to protect.

        **Optimistic.** The write is conditional on the baseline still being the one that
        decision was made against (``expected_*``; absent stays absent), so a concurrent
        baseline write — or a decision made from a stale read — writes nothing rather than
        jumping over it. Returns whether anything was written.
        """
        if not observed_updated_at and observed_revision is None:
            return False

        sets = ["updated_at = :at"]
        values: dict[str, Any] = {":at": _now_iso()}
        conditions = ["attribute_exists(PK)"]
        if observed_updated_at:
            sets.append("destination_updated_at = :observed")
            values[":observed"] = observed_updated_at
        if observed_revision is not None:
            sets.append("destination_revision = :revision")
            values[":revision"] = observed_revision
        if expected_revision is None:
            conditions.append("attribute_not_exists(destination_revision)")
        else:
            conditions.append("destination_revision = :expected_revision")
            values[":expected_revision"] = expected_revision
        if expected_updated_at:
            conditions.append("destination_updated_at = :expected_updated_at")
            values[":expected_updated_at"] = expected_updated_at
        else:
            conditions.append("attribute_not_exists(destination_updated_at)")

        try:
            self.table.update_item(
                Key={
                    "PK": build_tenant_pk(tenant_id),
                    "SK": lineage_sk(destination, runtime_resource_id),
                },
                UpdateExpression="SET " + ", ".join(sets),
                ConditionExpression=" AND ".join(conditions),
                ExpressionAttributeValues=values,
            )
            return True
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException":
                logger.info(
                    "Lineage baseline not advanced: missing, or moved since it was read",
                    extra={"destination": destination, "runtime_resource_id": runtime_resource_id},
                )
                return False
            raise

    def record_lifecycle(
        self,
        *,
        tenant_id: str,
        destination: str,
        runtime_resource_id: str,
        live: bool,
        reason: str,
        event_id: str,
        at: str | None = None,
    ) -> ResourceLineage | None:
        """Apply one destination lifecycle event to a lineage item.

        The **single** liveness write. Returns ``None`` — writing nothing —
        when either:

        * **no lineage item exists.** This is the common case, not the exception:
          Templates sees every destination deletion on the bus and most of them are of
          resources it never created. Conjuring an item would invent provenance.
        * **this event has already been applied.** Deduplicated on ``event_id`` by the
          conditional write itself, so at-least-once delivery costs a refused write
          rather than a second one. The dedupe is per *last* event; a redelivery
          interleaved with a newer event can re-apply, which is harmless because the
          effect is idempotent (a set add/remove and a fixed timestamp) — the guard
          exists so the audit trail is not littered, not to make the effect safe.

        **The job item is never touched.** A terminal job is immutable apart from its
        ``ttl``: a deletion months later must not rewrite what the import did.
        """
        stamp = at or _now_iso()
        sets = [
            "live = :live",
            "last_event_id = :event_id",
            "updated_at = :at",
        ]
        removes: list[str] = []
        values: dict[str, Any] = {
            ":live": bool(live),
            ":event_id": str(event_id),
            ":at": stamp,
        }
        if live:
            # A restored resource has no removal, and leaving the old pair behind
            # would read as "removed, and also live".
            removes.extend(["removed_at", "removed_reason"])
        else:
            sets.append("removed_at = :at")
            sets.append("removed_reason = :reason")
            values[":reason"] = str(reason)

        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)

        try:
            self.table.update_item(
                Key={
                    "PK": build_tenant_pk(tenant_id),
                    "SK": lineage_sk(destination, runtime_resource_id),
                },
                UpdateExpression=expression,
                ConditionExpression=(
                    "attribute_exists(SK) AND "
                    "(attribute_not_exists(last_event_id) OR last_event_id <> :event_id)"
                ),
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
                raise
            logger.debug(
                "Lifecycle event not applied: unknown resource or already seen",
                extra={
                    "destination": destination,
                    "runtime_resource_id": runtime_resource_id,
                    "event_id": event_id,
                },
            )
            return None

        lineage = self.get_lineage(
            tenant_id, destination=destination, runtime_resource_id=runtime_resource_id
        )
        if lineage is not None and lineage.resource_key:
            # The shared record follows its destination: removed (deleted or archived)
            # becomes a marker, restored becomes live again. Both conditional on the
            # runtime id, so a late event about an older copy cannot touch a newer one.
            try:
                installations = InstallationsRepository(self._table_name, self._resource)
                if live:
                    installations.mark_restored(
                        tenant_id,
                        resource_key=lineage.resource_key,
                        runtime_resource_id=runtime_resource_id,
                    )
                else:
                    # The release that removed it states its own reason explicitly right
                    # after this call; a destination event arriving later must not relabel
                    # that removal as the tenant's (see `mark_removed`).
                    installations.mark_removed(
                        tenant_id,
                        resource_key=lineage.resource_key,
                        runtime_resource_id=runtime_resource_id,
                        reason=reason,
                        keep_existing_reason=True,
                    )
            except Exception:  # noqa: BLE001 — liveness is recorded; the record is a projection
                logger.exception(
                    "Could not carry liveness to a shared resource",
                    extra={"resource_key": lineage.resource_key},
                )
        return lineage

    # ==================================================================
    # Helpers
    # ==================================================================

    @staticmethod
    def _hydrate_lineage(item: dict[str, Any]) -> ResourceLineage:
        """Build the model, destination and runtime id read from the key."""
        remainder = str(item.get("SK", ""))[len(LINEAGE_SK_PREFIX) :]
        destination, _, runtime_resource_id = remainder.partition("#")
        return ResourceLineage(
            destination=destination,
            runtime_resource_id=runtime_resource_id,
            plane=str(item.get("plane", "")),
            entry_id=str(item.get("entry_id", "")),
            entry_version=str(item.get("entry_version", "")),
            resource_logical_id=str(item.get("resource_logical_id", "")),
            resource_key=str(item.get("resource_key", "")),
            job_id=str(item.get("job_id", "")),
            created_at=str(item.get("created_at", "")),
            destination_updated_at=str(item.get("destination_updated_at", "")),
            destination_revision=(
                int(item["destination_revision"])
                if item.get("destination_revision") is not None
                else None
            ),
            live=bool(item.get("live", True)),
            removed_at=item.get("removed_at"),
            removed_reason=str(item.get("removed_reason", "")),
            last_event_id=item.get("last_event_id"),
            template_updated_from=str(item.get("template_updated_from", "")),
            template_updated_by_job=str(item.get("template_updated_by_job", "")),
            template_updated_at=str(item.get("template_updated_at", "")),
            orphaned_by_template_update=bool(item.get("orphaned_by_template_update", False)),
            updated_at=str(item.get("updated_at", "")),
        )

    @staticmethod
    def _hydrate(item: dict[str, Any]) -> ImportJob:
        """Stamp ``tenant_id`` from the partition, then validate.

        The partition is the fact; the field is its projection. Doing it here means
        no read path can produce a job whose tenant disagrees with the key it came
        from.
        """
        pk = str(item.get("PK", ""))
        item = dict(item)
        item["tenant_id"] = pk.split("#", 1)[1] if "#" in pk else ""
        # DynamoDB numbers hydrate as Decimal; the model wants ints.
        for numeric in ("in_flight_tasks", "version", "ttl"):
            if numeric in item and item[numeric] is not None:
                item[numeric] = int(item[numeric])
        # ``run_parameters`` is OPAQUE caller JSON — the supplied variables, the plan and
        # the bindings — so unlike the three scalars above its numbers cannot be
        # enumerated. Every one of them hydrates as ``Decimal``, and a Decimal that
        # survives this far reaches ``destinations._send``, whose ``json.dumps(body)`` has
        # no encoder for it: the import then fails with a bare
        # "Object of type Decimal is not JSON serializable" naming neither the variable
        # nor the template.
        #
        # That is not a theoretical path. It is what happens whenever an importer SUPPLIES
        # a numeric variable — a template whose numbers all come from manifest defaults
        # never hits it, because a manifest default is authored as a string. Found by
        # importing shot-detection-pipeline with `coarse_fps: 4`.
        #
        # Reuses the templates repository's converter rather than growing a second one:
        # its docstring carries the reasoning (integral Decimal → int, fractional →
        # float, matching the shared response serializer) and two copies of a numeric
        # normalization policy is precisely the kind of pair that drifts.
        if isinstance(item.get("run_parameters"), dict):
            item["run_parameters"] = _decimals_to_native(item["run_parameters"])
        return ImportJob.model_validate(item)

    def _raise_conflict(
        self, exc: ClientError, job_id: str, from_state: str, to_state: str
    ) -> None:
        code = exc.response.get("Error", {}).get("Code")
        cancelled = code == "TransactionCanceledException"
        reasons = [r.get("Code") for r in exc.response.get("CancellationReasons", [])]
        if code == "ConditionalCheckFailedException" or (
            cancelled and "ConditionalCheckFailed" in reasons
        ):
            logger.warning(
                "Job transition rejected by its conditional write",
                extra={
                    "job_id": job_id,
                    "from_state": from_state,
                    "to_state": to_state,
                    "reasons": reasons,
                },
            )
            raise JobStateConflictError(
                f"import job {job_id} was not in state {from_state!r} at the expected "
                "version; another action changed it first"
            ) from exc
        raise exc
