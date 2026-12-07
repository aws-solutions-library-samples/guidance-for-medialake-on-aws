"""Installations and installed resources on the imports table. DynamoDB adapter.

The single writer of :class:`~domain.installations.Installation` and
:class:`~domain.installations.InstalledResourceRecord` items.
Every write that changes who owns or uses a
shared resource is **conditional**, because the whole point of a shared record is that
two jobs may reach it at once:

* **lease** — a job that will CREATE or UPGRADE a resource takes its lease when the plan
  is frozen. Creating the record and taking the lease are one conditional write, so two
  imports of packages sharing a schema cannot both decide to create it.
* **land** — only the lease holder can make a resource live.
* **adopt** — adding a consumer is conditional on the resource still being live *at the
  version the plan resolved against*; a lost race fails that resource rather than
  attaching a consumer to a version it never agreed to.
* **release** — removing a consumer returns what remains, so the caller decides whether
  the resource now has no consumer and is a removal candidate.

"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
from typing import Any

from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.errors import ResourceBusyError
from domain.installations import (
    INSTALLATION_SK_PREFIX,
    ConsumerRecord,
    Installation,
    InstalledResourceRecord,
    RenderContext,
    installation_sk,
    installed_resource_sk,
)
from domain.resolution import ResourceScope, ResourceState
from domain.sharing import split_installation_key
from infra.repositories import _decimals_to_native

from shared_utilities.dynamo_utils import floats_to_decimal
from shared_utilities.runtime_registry import build_tenant_pk

logger = Logger(child=True)

__all__ = ["LEASE_SECONDS", "InstallationsRepository"]

#: How long a lease survives its job. A job that dies without releasing (a Lambda
#: killed mid-run) must not strand a shared resource forever, but a live job must never
#: lose its lease to expiry: a job parked awaiting bindings legitimately waits up to the
#: import machine's 30-day timeout (``templates_service_stack``). One day past that.
LEASE_SECONDS = 31 * 24 * 60 * 60

_BATCH_MAX = 100
_BATCH_ATTEMPTS = 3


def _dynamodb() -> Any:
    """The imports table's shared service resource — one per process, patched in tests.

    The same resource object the imports repository uses, because the two adapters
    address one table and must see the same endpoint and credentials.
    """
    from infra import imports_repository  # noqa: PLC0415 — the module imports this one

    return imports_repository._dynamodb


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(at: datetime | None = None) -> str:
    return (at or _now()).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _conditional_failed(exc: ClientError) -> bool:
    return exc.response.get("Error", {}).get("Code") == "ConditionalCheckFailedException"


class InstallationsRepository:
    def __init__(self, table_name: str, dynamodb_resource: Any = None) -> None:
        self._table_name = table_name
        self._resource = dynamodb_resource

    @property
    def _service(self) -> Any:
        return self._resource or _dynamodb()

    @property
    def table(self) -> Any:
        return self._service.Table(self._table_name)

    # ==================================================================
    # Installations
    # ==================================================================

    def get_installation(self, tenant_id: str, plane: str, entry_id: str) -> Installation | None:
        item = self.table.get_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": installation_sk(plane, entry_id)},
            ConsistentRead=True,
        ).get("Item")
        return self._installation(item) if item else None

    def list_installations(self, tenant_id: str) -> list[Installation]:
        items: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "KeyConditionExpression": "PK = :pk AND begins_with(SK, :sk)",
            "ExpressionAttributeValues": {
                ":pk": build_tenant_pk(tenant_id),
                ":sk": INSTALLATION_SK_PREFIX,
            },
        }
        while True:
            page = self.table.query(**kwargs)
            items.extend(page.get("Items", []))
            if not page.get("LastEvaluatedKey"):
                break
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]
        return [self._installation(i) for i in items]

    def installations_for(
        self, tenant_id: str, refs: Sequence[tuple[str, str]]
    ) -> dict[str, Installation]:
        """Batch-read installations for one catalog page, keyed ``plane:entry_id``."""
        sks = sorted({installation_sk(p, e) for p, e in refs if p and e})
        return {
            inst.key: inst
            for inst in (self._installation(i) for i in self._batch_get(tenant_id, sks))
        }

    def put_installation(self, tenant_id: str, installation: Installation) -> Installation:
        """Write an installation, conditional on the revision it was read at."""
        expected = installation.revision
        stored = installation.model_copy(update={"revision": expected + 1, "updated_at": _iso()})
        item = {
            "PK": build_tenant_pk(tenant_id),
            "SK": installation_sk(installation.plane, installation.entry_id),
            "entity_type": "Installation",
            **stored.model_dump(mode="json", exclude={"key", "installed"}, exclude_none=True),
        }
        condition = "attribute_not_exists(SK)" if expected == 0 else "revision = :expected"
        kwargs: dict[str, Any] = {"Item": floats_to_decimal(item), "ConditionExpression": condition}
        if expected:
            kwargs["ExpressionAttributeValues"] = {":expected": expected}
        self.table.put_item(**kwargs)
        return stored

    def delete_installation(self, tenant_id: str, plane: str, entry_id: str) -> None:
        self.table.delete_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": installation_sk(plane, entry_id)}
        )

    # ==================================================================
    # Installed resources
    # ==================================================================

    def get_resource(self, tenant_id: str, resource_key: str) -> InstalledResourceRecord | None:
        item = self.table.get_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
            ConsistentRead=True,
        ).get("Item")
        return self._resource_record(item) if item else None

    def get_resources(
        self, tenant_id: str, resource_keys: Iterable[str]
    ) -> dict[str, InstalledResourceRecord]:
        sks = sorted({installed_resource_sk(k) for k in resource_keys if k})
        records = (self._resource_record(i) for i in self._batch_get(tenant_id, sks))
        return {r.resource_key: r for r in records}

    def lease_for_create(
        self,
        tenant_id: str,
        *,
        resource_key: str,
        job_id: str,
        kind: str,
        resource_ref: str,
        destination: str,
        version: str,
        instance: str | None = None,
    ) -> None:
        """Create the ``pending`` record under this job's lease, or refuse.

        Succeeds when nothing exists yet, when this job already holds the pending
        record (a resubmission of the same plan), when another job's lease expired, or
        when the record is the marker of a resource its destination deleted.

        Raises:
            ResourceBusyError: ``TEMPLATE-034`` — another job holds it, or it exists.
        """
        now = _now()
        item = {
            "PK": build_tenant_pk(tenant_id),
            "SK": installed_resource_sk(resource_key),
            "entity_type": "InstalledResource",
            "resource_key": resource_key,
            "kind": kind,
            "resource_ref": resource_ref,
            "destination": destination,
            "version": version,
            "state": ResourceState.PENDING.value,
            "consumers": {},
            "lease_job_id": job_id,
            "lease_expires_at": _iso(now + timedelta(seconds=LEASE_SECONDS)),
            "created_by_job": job_id,
            "created_at": _iso(now),
            "updated_at": _iso(now),
            "revision": 1,
        }
        if instance:
            item["instance"] = instance
        try:
            self.table.put_item(
                Item=item,
                ConditionExpression=(
                    "attribute_not_exists(SK) OR #state = :removed OR "
                    "(#state = :pending AND (lease_job_id = :job OR lease_expires_at < :now))"
                ),
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":removed": ResourceState.REMOVED.value,
                    ":pending": ResourceState.PENDING.value,
                    ":job": job_id,
                    ":now": _iso(now),
                },
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
            raise ResourceBusyError(
                f"{resource_ref!r} is already installed or being installed by another job",
                resource_key=resource_key,
            ) from exc

    def lease_for_upgrade(
        self,
        tenant_id: str,
        *,
        resource_key: str,
        job_id: str,
        from_version: str,
        revive: bool = False,
    ) -> None:
        """Take the lease on a live resource still at ``from_version``, or refuse.

        With ``revive``, the record is instead a ``removed`` marker Templates retired and
        this upgrade brings back. The lease records that (``lease_revive``) so that giving
        it up without landing restores the marker rather than declaring live a resource
        whose destination copy is still retired.
        """
        if revive:
            self._lease_removed_for_revive(
                tenant_id, resource_key=resource_key, job_id=job_id, from_version=from_version
            )
            return
        now = _now()
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression=(
                    "SET lease_job_id = :job, lease_expires_at = :exp, #state = :upgrading, "
                    "updated_at = :now, revision = revision + :one"
                ),
                ConditionExpression=(
                    "#state IN (:live, :upgrading) AND version = :v AND "
                    "(attribute_not_exists(lease_job_id) OR lease_job_id = :job "
                    "OR lease_expires_at < :now)"
                ),
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":job": job_id,
                    ":exp": _iso(now + timedelta(seconds=LEASE_SECONDS)),
                    ":upgrading": ResourceState.UPGRADING.value,
                    ":live": ResourceState.LIVE.value,
                    ":v": from_version,
                    ":now": _iso(now),
                    ":one": 1,
                },
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
            raise ResourceBusyError(
                f"{resource_key!r} changed or is being changed by another job",
                resource_key=resource_key,
            ) from exc

    def _lease_removed_for_revive(
        self, tenant_id: str, *, resource_key: str, job_id: str, from_version: str
    ) -> None:
        now = _now()
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression=(
                    "SET lease_job_id = :job, lease_expires_at = :exp, #state = :upgrading, "
                    "lease_revive = :true, updated_at = :now, revision = revision + :one"
                ),
                # Also admits this job's own revive lease (a resubmission of the same plan)
                # and an expired one, exactly like an ordinary upgrade lease.
                ConditionExpression=(
                    "version = :v AND (#state = :removed OR (#state = :upgrading AND "
                    "lease_revive = :true AND (lease_job_id = :job OR lease_expires_at < :now)))"
                ),
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":job": job_id,
                    ":exp": _iso(now + timedelta(seconds=LEASE_SECONDS)),
                    ":upgrading": ResourceState.UPGRADING.value,
                    ":removed": ResourceState.REMOVED.value,
                    ":true": True,
                    ":v": from_version,
                    ":now": _iso(now),
                    ":one": 1,
                },
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
            raise ResourceBusyError(
                f"{resource_key!r} changed or is being changed by another job",
                resource_key=resource_key,
            ) from exc

    def land(
        self,
        tenant_id: str,
        *,
        resource_key: str,
        job_id: str,
        installation: str,
        consumer: ConsumerRecord,
        runtime_resource_id: str,
        version: str,
        render: RenderContext,
        destination_scope: str | None = None,
    ) -> InstalledResourceRecord:
        """Make a leased resource live at ``version``, add the consumer, drop the lease.

        Used for both a create that landed and an upgrade that landed.

        Raises:
            ResourceBusyError: when this job no longer holds the lease.
        """
        sets = [
            "#state = :live",
            "runtime_resource_id = :rid",
            "version = :v",
            "consumers.#inst = :consumer",
            "render = :render",
            "updated_at = :now",
            "revision = revision + :one",
        ]
        values: dict[str, Any] = {
            ":live": ResourceState.LIVE.value,
            ":rid": runtime_resource_id,
            ":v": version,
            ":consumer": consumer.model_dump(mode="json"),
            ":render": render.model_dump(mode="json"),
            ":now": _iso(),
            ":one": 1,
            ":job": job_id,
        }
        if destination_scope:
            sets.append("destination_scope = :dscope")
            values[":dscope"] = destination_scope
            # A resource authored into the deployment-wide partition is platform-managed:
            # tenant packages adopt it read-only and never delete it.
            sets.append("#scope = :scope")
            values[":scope"] = (
                ResourceScope.PLATFORM.value
                if destination_scope == "platform"
                else ResourceScope.TENANT.value
            )
        try:
            result = self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression="SET "
                + ", ".join(sets)
                # A landed resource is live, so whatever said why it had been removed, and
                # that this lease was reviving it, no longer applies.
                + " REMOVE lease_job_id, lease_expires_at, lease_revive, removed_reason",
                ConditionExpression="lease_job_id = :job",
                ExpressionAttributeNames={
                    "#state": "state",
                    "#inst": installation,
                    **({"#scope": "scope"} if destination_scope else {}),
                },
                # The render inputs carry the job's variables, and a fractional one is a
                # Python float that boto3 refuses ("Float types are not supported").
                # Without this the write raised, the caller logged it, finalize deleted
                # the still-pending record and the installation lost the resource.
                ExpressionAttributeValues=floats_to_decimal(values),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
            raise ResourceBusyError(
                f"job {job_id} no longer holds the lease on {resource_key!r}",
                resource_key=resource_key,
            ) from exc
        return self._resource_record(result["Attributes"])

    def adopt(
        self,
        tenant_id: str,
        *,
        resource_key: str,
        installation: str,
        consumer: ConsumerRecord,
        expected_version: str,
    ) -> InstalledResourceRecord:
        """Add a consumer to a live resource at the version the plan resolved against.

        Idempotent for the same installation. Re-adding updates the consumer's declared
        range, which is what an upgrade of the consuming entry does.

        Raises:
            ResourceBusyError: the resource is gone, changed version, or is not live.
        """
        try:
            result = self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression=(
                    "SET consumers.#inst = :consumer, updated_at = :now, revision = revision + :one"
                ),
                ConditionExpression="#state IN (:live, :upgrading) AND version = :v",
                ExpressionAttributeNames={"#state": "state", "#inst": installation},
                ExpressionAttributeValues={
                    ":consumer": consumer.model_dump(mode="json"),
                    ":live": ResourceState.LIVE.value,
                    ":upgrading": ResourceState.UPGRADING.value,
                    ":v": expected_version,
                    ":now": _iso(),
                    ":one": 1,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
            raise ResourceBusyError(
                f"{resource_key!r} is no longer live at {expected_version}; preview again",
                resource_key=resource_key,
            ) from exc
        return self._resource_record(result["Attributes"])

    def release_lease(self, tenant_id: str, *, resource_key: str, job_id: str) -> None:
        """Give up this job's lease without landing anything.

        A ``pending`` record (a create that never landed) is deleted outright; a resource
        that was being upgraded goes back to ``live`` at its unchanged version. A lease
        this job does not hold is left alone.
        """
        key = {"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)}
        try:
            self.table.delete_item(
                Key=key,
                ConditionExpression="#state = :pending AND lease_job_id = :job",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={":pending": ResourceState.PENDING.value, ":job": job_id},
            )
            return
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
        try:
            # A revive that did not land: the destination copy is still retired, so the
            # record goes back to being the marker it was, reason intact.
            self.table.update_item(
                Key=key,
                UpdateExpression=(
                    "SET #state = :removed, updated_at = :now "
                    "REMOVE lease_job_id, lease_expires_at, lease_revive"
                ),
                ConditionExpression="lease_job_id = :job AND lease_revive = :true",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":removed": ResourceState.REMOVED.value,
                    ":job": job_id,
                    ":true": True,
                    ":now": _iso(),
                },
            )
            return
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise
        try:
            self.table.update_item(
                Key=key,
                UpdateExpression=(
                    "SET #state = :live, updated_at = :now REMOVE lease_job_id, lease_expires_at"
                ),
                ConditionExpression="lease_job_id = :job",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":live": ResourceState.LIVE.value,
                    ":job": job_id,
                    ":now": _iso(),
                },
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                raise

    def remove_consumer(
        self, tenant_id: str, *, resource_key: str, installation: str
    ) -> InstalledResourceRecord | None:
        """Remove one installation's consumer row. Returns the record after, or ``None``.

        Idempotent: removing an absent consumer is a no-op that still returns the record.
        """
        try:
            result = self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression=(
                    "REMOVE consumers.#inst SET updated_at = :now, revision = revision + :one"
                ),
                ConditionExpression="attribute_exists(SK)",
                ExpressionAttributeNames={"#inst": installation},
                ExpressionAttributeValues={":now": _iso(), ":one": 1},
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return None
            raise
        return self._resource_record(result["Attributes"])

    def delete_resource(
        self, tenant_id: str, *, resource_key: str, require_unused: bool = True
    ) -> bool:
        """Delete the record. With ``require_unused``, only while it has no consumers."""
        kwargs: dict[str, Any] = {
            "Key": {"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
        }
        if require_unused:
            kwargs["ConditionExpression"] = (
                "attribute_not_exists(consumers) OR size(consumers) = :zero"
            )
            kwargs["ExpressionAttributeValues"] = {":zero": 0}
        try:
            self.table.delete_item(**kwargs)
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        return True

    def mark_retained(self, tenant_id: str, *, resource_key: str) -> None:
        """Keep a resource whose last consumer left but which the tenant modified."""
        self.table.update_item(
            Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
            UpdateExpression=(
                "SET #state = :retained, updated_at = :now REMOVE lease_job_id, lease_expires_at"
            ),
            ExpressionAttributeNames={"#state": "state"},
            ExpressionAttributeValues={":retained": ResourceState.RETAINED.value, ":now": _iso()},
        )

    def mark_removed(
        self,
        tenant_id: str,
        *,
        resource_key: str,
        runtime_resource_id: str,
        reason: str = "",
        keep_existing_reason: bool = False,
    ) -> bool:
        """Record that the destination deleted or archived the resource. Returns applied.

         The record is **kept** as a marker, with its consumers and render inputs, so a
         restore brings it back as the same shared resource and a reinstall can tell
         "archived, name still held" from "deleted, name free". Each consuming
         installation stops listing the runtime id, so "installed" follows liveness.
        Conditional on the runtime id, so a late event about an older copy cannot
         touch a newer one.

         ``reason`` (a ``domain.lineage`` reason) is stored as ``removed_reason``: whether
         Templates removed it or the tenant did decides whether a reinstall may bring it
         back.

         ``keep_existing_reason`` is for a removal learned from the destination's own event.
         A destination ECHOES Templates' removals: archiving a prompt on uninstall publishes
         ``PromptArchived``, and that event reaching the lifecycle consumer after the release
         relabelled the uninstall as the tenant's archive, so the reinstall blocked (found on
         a dev deployment). An event therefore records its reason only where none is recorded.
         A real tenant archive still lands: the resource is live, or restored (which clears
         the reason), when the tenant archives it.
        """
        try:
            result = self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression=(
                    "SET #state = :removed, "
                    + (
                        "removed_reason = if_not_exists(removed_reason, :reason), "
                        if keep_existing_reason
                        else "removed_reason = :reason, "
                    )
                    + "updated_at = :now, revision = if_not_exists(revision, :zero) + :one "
                    "REMOVE lease_job_id, lease_expires_at, lease_revive"
                ),
                ConditionExpression="runtime_resource_id = :rid",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":removed": ResourceState.REMOVED.value,
                    ":rid": runtime_resource_id,
                    ":reason": str(reason or ""),
                    ":now": _iso(),
                    ":one": 1,
                    ":zero": 0,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        for installation, consumer in (result["Attributes"].get("consumers") or {}).items():
            self._set_runtime_id(
                tenant_id, installation, str((consumer or {}).get("logical_id", "")), None
            )
        return True

    def mark_restored(self, tenant_id: str, *, resource_key: str, runtime_resource_id: str) -> bool:
        """Bring a removed resource back as live when its destination restores it.

        Only a marker for this exact runtime id is restored; a resource that was since
        created again under a new id is left alone. Each consuming installation lists
        the runtime id again.
        """
        try:
            result = self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installed_resource_sk(resource_key)},
                UpdateExpression=(
                    "SET #state = :live, updated_at = :now, "
                    "revision = if_not_exists(revision, :zero) + :one REMOVE removed_reason"
                ),
                ConditionExpression="#state = :removed AND runtime_resource_id = :rid",
                ExpressionAttributeNames={"#state": "state"},
                ExpressionAttributeValues={
                    ":live": ResourceState.LIVE.value,
                    ":removed": ResourceState.REMOVED.value,
                    ":rid": runtime_resource_id,
                    ":now": _iso(),
                    ":one": 1,
                    ":zero": 0,
                },
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _conditional_failed(exc):
                return False
            raise
        for installation, consumer in (result["Attributes"].get("consumers") or {}).items():
            self._set_runtime_id(
                tenant_id,
                installation,
                str((consumer or {}).get("logical_id", "")),
                runtime_resource_id,
            )
        return True

    def _set_runtime_id(
        self, tenant_id: str, installation: str, logical_id: str, runtime_id: str | None
    ) -> None:
        """Set (or, with ``None``, drop) one installation's runtime id. Never raises."""
        if not logical_id:
            return
        try:
            plane, entry_id = split_installation_key(installation)
        except ValueError:
            return
        if runtime_id is None:
            expression = "REMOVE runtime_ids.#lid SET updated_at = :now, revision = revision + :one"
            values: dict[str, Any] = {":now": _iso(), ":one": 1}
        else:
            expression = (
                "SET runtime_ids.#lid = :rid, updated_at = :now, revision = revision + :one"
            )
            values = {":rid": runtime_id, ":now": _iso(), ":one": 1}
        try:
            self.table.update_item(
                Key={"PK": build_tenant_pk(tenant_id), "SK": installation_sk(plane, entry_id)},
                UpdateExpression=expression,
                ConditionExpression="attribute_exists(SK)",
                ExpressionAttributeNames={"#lid": logical_id},
                ExpressionAttributeValues=values,
            )
        except ClientError as exc:
            if not _conditional_failed(exc):
                logger.exception(
                    "Could not update an installation's runtime id",
                    extra={"installation": installation},
                )

    # ==================================================================
    # Internals
    # ==================================================================

    def _batch_get(self, tenant_id: str, sks: Sequence[str]) -> list[dict[str, Any]]:
        pk = build_tenant_pk(tenant_id)
        out: list[dict[str, Any]] = []
        for start in range(0, len(sks), _BATCH_MAX):
            chunk = sks[start : start + _BATCH_MAX]
            pending: Mapping[str, Any] = {
                self._table_name: {
                    "Keys": [{"PK": pk, "SK": sk} for sk in chunk],
                    "ConsistentRead": True,
                }
            }
            for _ in range(_BATCH_ATTEMPTS):
                if not pending:
                    break
                response = self._service.batch_get_item(RequestItems=pending)
                out.extend(response.get("Responses", {}).get(self._table_name, []))
                pending = response.get("UnprocessedKeys") or {}
            if pending:
                logger.warning(
                    "Installation batch read left keys unprocessed",
                    extra={"tenant_id": tenant_id, "remaining": len(chunk)},
                )
        return out

    @staticmethod
    def _installation(item: dict[str, Any]) -> Installation:
        data = _decimals_to_native(dict(item))
        for drop in ("PK", "SK", "entity_type"):
            data.pop(drop, None)
        return Installation.model_validate(data)

    @staticmethod
    def _resource_record(item: dict[str, Any]) -> InstalledResourceRecord:
        data = _decimals_to_native(dict(item))
        for drop in ("PK", "SK", "entity_type"):
            data.pop(drop, None)
        return InstalledResourceRecord.model_validate(data)
