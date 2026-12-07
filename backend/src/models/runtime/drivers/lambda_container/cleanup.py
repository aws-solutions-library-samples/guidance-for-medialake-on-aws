"""The ``lambda-container`` cleanup adapter.

Two registered resource types, deleted in this order: the function (``DeleteFunction``
removes every version, the ``live`` alias and the reserved concurrency with it), then
its log group. Deleting either when it is already gone is success; the existence probes
confirm a delete before the driver deregisters the row.

The function's VPC network interfaces are released by Lambda after the delete; they are
not this driver's resources and are not registered.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, ClassVar

from botocore.exceptions import ClientError

from shared_utilities.runtime_registry import ResourceType

from ..base import CleanupAdapter, RegistryRow
from .clients import LambdaClients, call_with_retry, is_not_found

__all__ = ["CLEANUP_ORDER", "LambdaCleanup", "describe_log_group"]

CLEANUP_ORDER: tuple[str, ...] = (ResourceType.LAMBDA.value, ResourceType.LOG_GROUP.value)


def describe_log_group(clients: LambdaClients, name: str) -> dict[str, Any] | None:
    """The log group named exactly ``name``, or ``None`` (``DescribeLogGroups`` is a prefix match)."""
    resp = clients.logs.describe_log_groups(logGroupNamePrefix=name, limit=50)
    return next((g for g in resp.get("logGroups", []) if g.get("logGroupName") == name), None)


class LambdaCleanup(CleanupAdapter):
    resource_types: ClassVar[tuple[str, ...]] = CLEANUP_ORDER

    def __init__(self, clients: LambdaClients, *, sleep: Callable[[int], None]) -> None:
        self.clients = clients
        self._sleep = sleep

    def delete(self, row: RegistryRow) -> None:
        try:
            if row.resource_type == ResourceType.LAMBDA.value:
                call_with_retry(
                    self.clients.lambda_.delete_function,
                    sleep=self._sleep,
                    FunctionName=row.physical_id,
                )
            elif row.resource_type == ResourceType.LOG_GROUP.value:
                self.clients.logs.delete_log_group(logGroupName=row.physical_id)
            else:
                raise ValueError(f"lambda-container does not own {row.resource_type}")
        except ClientError as exc:
            if not is_not_found(exc):
                raise

    def exists(self, row: RegistryRow) -> bool:
        if row.resource_type == ResourceType.LAMBDA.value:
            try:
                call_with_retry(
                    self.clients.lambda_.get_function_configuration,
                    sleep=self._sleep,
                    FunctionName=row.physical_id,
                )
            except ClientError as exc:
                if is_not_found(exc):
                    return False
                raise
            return True
        if row.resource_type == ResourceType.LOG_GROUP.value:
            return describe_log_group(self.clients, row.physical_id) is not None
        raise ValueError(f"lambda-container does not own {row.resource_type}")

    def list_names(self, prefix: str) -> list[str] | None:
        names: list[str] = []
        marker: str | None = None
        while True:
            kwargs: dict[str, Any] = {"MaxItems": 50}
            if marker:
                kwargs["Marker"] = marker
            resp = call_with_retry(self.clients.lambda_.list_functions, sleep=self._sleep, **kwargs)
            names += [
                f["FunctionName"]
                for f in resp.get("Functions", [])
                if str(f.get("FunctionName", "")).startswith(prefix)
            ]
            marker = resp.get("NextMarker")
            if not marker:
                return sorted(names)
