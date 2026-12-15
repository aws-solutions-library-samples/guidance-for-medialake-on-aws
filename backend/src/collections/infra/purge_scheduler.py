"""One-shot purge schedules in EventBridge Scheduler (the real :class:`PurgeScheduler`).

A root deletion creates one schedule in the purge group for ``deletedAt + 30 days``. It targets
the purge worker's SQS queue, not the function, so a delivery that cannot be made is retried
and dead-lettered like every other message here, and the worker keeps the partial-batch
contract. The message body is ``{"tenant_id": ..., "collection_id": ...}``.

* The name is a digest of the tenant and the collection id, under the group's own name (the
  Deprovision sweeper's grant matches ``schedule/*/{prefix}-{env}-*``), so create, replace
  and delete all address the same schedule and a repeat is harmless.
* Each schedule is registered with ``RuntimeResourceRegistry`` in the Collections table (with
  its group, which the sweeper needs) and deregistered when it is deleted. Registration is
  best-effort bookkeeping: the schedule is what matters and it already exists.
* The schedule deletes itself after it fires (``ActionAfterCompletion``); the worker deletes it
  and its registry row as well when the purge ends or finds the root recovered.
"""

from __future__ import annotations

import hashlib
import json
import os
from datetime import UTC, datetime
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError

from shared_utilities.runtime_registry import ResourceType, RuntimeResourceRegistry

logger = Logger(child=True)

SERVICE = "collections"
#: EventBridge Scheduler's limit on a schedule name.
SCHEDULE_NAME_MAX = 64
#: Shortest digest allowed (64 bits) before a group name is refused as too long.
_MIN_DIGEST = 16

GROUP_ENV = "COLLECTIONS_PURGE_SCHEDULE_GROUP"
QUEUE_ARN_ENV = "COLLECTIONS_PURGE_QUEUE_ARN"
ROLE_ARN_ENV = "COLLECTIONS_PURGE_DELIVERY_ROLE_ARN"
TABLE_ENV = "COLLECTIONS_TABLE_NAME"


def schedule_name(group_name: str, tenant_id: str, collection_id: str) -> str:
    """The schedule's name: the group's name, then a digest of the tenant and the collection.

    Deterministic, and it starts with the group's ``{prefix}-{env}-`` so it falls inside every
    prefix-scoped grant and teardown sweep. Scheduler names are capped at 64 characters; the
    digest takes what the group name leaves.
    """
    room = SCHEDULE_NAME_MAX - len(group_name) - 1
    if room < _MIN_DIGEST:
        raise ValueError(f"purge group name {group_name!r} leaves no room for a schedule name")
    digest = hashlib.sha256(f"{tenant_id}\x00{collection_id}".encode()).hexdigest()[:room]
    return f"{group_name}-{digest}"


def at_expression(moment: datetime) -> str:
    """``at(YYYY-MM-DDTHH:MM:SS)`` in UTC. A naive ``moment`` is refused."""
    if moment.tzinfo is None:
        raise ValueError("a purge time needs a timezone")
    return f"at({moment.astimezone(UTC).strftime('%Y-%m-%dT%H:%M:%S')})"


class SchedulerPurgeScheduler:
    """Creates and deletes the purge schedules of deleted roots. Both calls are idempotent."""

    def __init__(
        self,
        *,
        group_name: str,
        queue_arn: str,
        role_arn: str,
        table_name: str,
        client: Any = None,
        registry: RuntimeResourceRegistry | None = None,
    ) -> None:
        self._group = group_name
        self._queue_arn = queue_arn
        self._role_arn = role_arn
        self._table_name = table_name
        self._client = client
        self._registry = registry

    @classmethod
    def from_env(cls, **overrides: Any) -> SchedulerPurgeScheduler:
        return cls(
            group_name=os.environ[GROUP_ENV],
            queue_arn=os.environ[QUEUE_ARN_ENV],
            role_arn=os.environ[ROLE_ARN_ENV],
            table_name=os.environ[TABLE_ENV],
            **overrides,
        )

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = boto3.client("scheduler")
        return self._client

    @property
    def registry(self) -> RuntimeResourceRegistry:
        if self._registry is None:
            self._registry = RuntimeResourceRegistry(table_name=self._table_name)
        return self._registry

    def schedule(self, tenant_id: str, collection_id: str, run_at: datetime) -> None:
        """Create the schedule, or move an existing one (a delete after a recover whose cancel
        failed) to ``run_at``."""
        name = schedule_name(self._group, tenant_id, collection_id)
        params = {
            "Name": name,
            "GroupName": self._group,
            "ScheduleExpression": at_expression(run_at),
            "ScheduleExpressionTimezone": "UTC",
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "Target": {
                "Arn": self._queue_arn,
                "RoleArn": self._role_arn,
                "Input": json.dumps({"tenant_id": tenant_id, "collection_id": collection_id}),
            },
            "ActionAfterCompletion": "DELETE",
        }
        try:
            self.client.create_schedule(**params)
        except ClientError as error:
            if _code(error) != "ConflictException":
                raise
            self.client.update_schedule(**params)
        self._register(tenant_id, collection_id, name)

    def cancel(self, tenant_id: str, collection_id: str) -> None:
        """Delete the schedule. A schedule that is not there (fired, or never created) is fine."""
        name = schedule_name(self._group, tenant_id, collection_id)
        try:
            self.client.delete_schedule(Name=name, GroupName=self._group)
        except ClientError as error:
            if _code(error) != "ResourceNotFoundException":
                raise
        self._deregister(tenant_id, name)

    def _register(self, tenant_id: str, collection_id: str, name: str) -> None:
        try:
            self.registry.register(
                tenant_id=tenant_id,
                service=SERVICE,
                resource_type=ResourceType.SCHEDULER_SCHEDULE,
                physical_id=name,
                parent_entity_id=collection_id,
                # The sweeper addresses a schedule in a non-default group only with its group.
                extra={"group_name": self._group},
            )
        except Exception:  # noqa: BLE001 - bookkeeping must not fail the delete
            logger.exception(
                "Could not record the purge schedule for teardown",
                extra={"schedule_name": name, "collection_id": collection_id},
            )

    def _deregister(self, tenant_id: str, name: str) -> None:
        try:
            self.registry.deregister(
                tenant_id=tenant_id,
                service=SERVICE,
                resource_type=ResourceType.SCHEDULER_SCHEDULE,
                physical_id=name,
            )
        except Exception:  # noqa: BLE001 - a stale row is found absent by the sweeper
            logger.exception(
                "Could not deregister the purge schedule", extra={"schedule_name": name}
            )


def _code(error: ClientError) -> str:
    return str(error.response.get("Error", {}).get("Code", ""))
