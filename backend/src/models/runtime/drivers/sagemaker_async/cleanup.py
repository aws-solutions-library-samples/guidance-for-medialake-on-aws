"""The ``sagemaker-async`` cleanup adapter.

The ``ResourceType`` values this driver registers, in the order they must be deleted —
the same chain ``resource_sweeper`` uses (``DELETION_ORDER`` 55–59): alarms, the
scalable target (its policies first), the endpoint (waiting until ``DescribeEndpoint``
is not found: it bills per instance-hour until then), the endpoint configs, the models.

Deleting something already gone is success, in BOTH SageMaker not-found shapes
(``ValidationException`` "Could not find …", or a not-found code; Application Auto
Scaling's ``ObjectNotFoundException``). The existence probes are what confirm a
delete before the driver deregisters the row.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Any, ClassVar

from shared_utilities.runtime_registry import ResourceType

from ..base import CleanupAdapter, RegistryRow
from . import scaling
from .clients import SageMakerClients, is_not_found
from .names import SCALABLE_DIMENSION, SERVICE_NAMESPACE, VARIANT_NAME, DeploymentNames

__all__ = ["CLEANUP_ORDER", "CleanupTimeout", "SageMakerCleanup", "target_extra"]

#: ResourceType values in delete order.
CLEANUP_ORDER: tuple[str, ...] = (
    ResourceType.CLOUDWATCH_ALARM.value,
    ResourceType.AUTOSCALING_TARGET.value,
    ResourceType.SAGEMAKER_ENDPOINT.value,
    ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value,
    ResourceType.SAGEMAKER_MODEL.value,
)


#: Endpoint states in which SageMaker rejects DeleteEndpoint until the change settles.
_IN_PROGRESS = frozenset({"Creating", "Updating", "SystemUpdating", "RollingBack"})
_IN_PROGRESS_REJECTION = "Cannot update in-progress endpoint"


class CleanupTimeout(RuntimeError):  # noqa: N818 — reads as the condition it reports
    """The endpoint was still present after the bounded wait: it may still be billing."""


def target_extra(endpoint_name: str) -> dict[str, str]:
    """``extra`` an ``autoscaling_target`` row MUST carry (the sweeper raises without it)."""
    return {
        "service_namespace": SERVICE_NAMESPACE,
        "resource_id": f"endpoint/{endpoint_name}/variant/{VARIANT_NAME}",
        "scalable_dimension": SCALABLE_DIMENSION,
        "endpoint_name": endpoint_name,
    }


def _target_names(row: RegistryRow) -> DeploymentNames:
    """Enough of a :class:`DeploymentNames` to address a target from its row's ``extra``."""
    extra = row.extra or {}
    missing = [
        k for k in ("service_namespace", "resource_id", "scalable_dimension") if not extra.get(k)
    ]
    if missing:
        raise ValueError(
            f"autoscaling_target {row.physical_id!r} is missing extra {', '.join(missing)}"
        )
    resource_id = extra["resource_id"]
    endpoint = extra.get("endpoint_name") or resource_id.split("/")[1]
    if resource_id != f"endpoint/{endpoint}/variant/{VARIANT_NAME}":
        raise ValueError(f"autoscaling_target {row.physical_id!r}: unexpected {resource_id!r}")
    return DeploymentNames(
        endpoint=endpoint,
        model="",
        endpoint_config="",
        scalable_target=row.physical_id,
        backlog_policy="",
        wake_policy="",
        idle_policy="",
        wake_alarm="",
        idle_alarm="",
    )


#: The longest one endpoint delete waits, in total: for a busy endpoint to settle and then
#: for it to be gone. The deploy worker runs for five minutes holding the Model lock and
#: keeps two of them for its own work after waiting for the lock; a wait past that killed
#: the invocation with the lock still held, which blocked the uninstall and every
#: follow-up for the lock's 15-minute lease (an endpoint still ``Creating`` while it
#: retried for GPU capacity, found live on dev). An endpoint that takes longer stays
#: ``cleanup_pending`` with its rows, and reconcile deletes it again.
DEFAULT_ENDPOINT_WAIT_SECONDS = 90


class SageMakerCleanup(CleanupAdapter):
    resource_types: ClassVar[tuple[str, ...]] = CLEANUP_ORDER

    def __init__(
        self,
        clients: SageMakerClients,
        *,
        sleep: Callable[[int], None] = time.sleep,
        endpoint_wait_seconds: int = DEFAULT_ENDPOINT_WAIT_SECONDS,
        poll_seconds: int = 15,
    ) -> None:
        self._clients = clients
        self._sleep = sleep
        self._wait_seconds = endpoint_wait_seconds
        self._poll_seconds = poll_seconds

    # -- delete ------------------------------------------------------------------

    def delete(self, row: RegistryRow) -> None:
        handler: dict[str, Callable[[RegistryRow], None]] = {
            ResourceType.CLOUDWATCH_ALARM.value: self._delete_alarm,
            ResourceType.AUTOSCALING_TARGET.value: self._delete_target,
            ResourceType.SAGEMAKER_ENDPOINT.value: self._delete_endpoint,
            ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value: self._delete_endpoint_config,
            ResourceType.SAGEMAKER_MODEL.value: self._delete_model,
        }
        fn = handler.get(row.resource_type)
        if fn is None:
            raise ValueError(f"sagemaker-async does not own {row.resource_type!r} rows")
        fn(row)

    def _delete_alarm(self, row: RegistryRow) -> None:
        scaling.delete_alarms(self._clients, [row.physical_id])

    def _delete_target(self, row: RegistryRow) -> None:
        scaling.deregister_target(self._clients, _target_names(row))

    def _delete_endpoint(self, row: RegistryRow) -> None:
        sm = self._clients.sagemaker
        name = row.physical_id
        waited = 0  # shared with the wait for it to be gone: one bound for the whole delete
        while True:
            try:
                sm.delete_endpoint(EndpointName=name)
                break
            except Exception as exc:
                if is_not_found(exc):
                    return
                status = self._endpoint_status(name)
                if status is None:
                    return
                # A second DeleteEndpoint on an endpoint already Deleting is rejected; wait it out.
                if status == "Deleting":
                    break
                # An endpoint mid-update (an async endpoint scaling in is ``Updating``) rejects
                # DeleteEndpoint "Cannot update in-progress endpoint": wait for it to settle,
                # within the same bound as the delete itself, then delete again.
                busy = status in _IN_PROGRESS or _IN_PROGRESS_REJECTION in str(exc)
                if not busy or waited >= self._wait_seconds:
                    raise
                self._sleep(self._poll_seconds)
                waited += self._poll_seconds
        self.wait_endpoint_gone(name, already_waited=waited)

    def _delete_endpoint_config(self, row: RegistryRow) -> None:
        self._ignore_not_found(
            lambda: self._clients.sagemaker.delete_endpoint_config(
                EndpointConfigName=row.physical_id
            )
        )

    def _delete_model(self, row: RegistryRow) -> None:
        self._ignore_not_found(
            lambda: self._clients.sagemaker.delete_model(ModelName=row.physical_id)
        )

    @staticmethod
    def _ignore_not_found(call: Callable[[], Any]) -> None:
        try:
            call()
        except Exception as exc:
            if not is_not_found(exc):
                raise

    # -- wait ----------------------------------------------------------------------

    def _endpoint_status(self, name: str) -> str | None:
        try:
            return str(
                self._clients.sagemaker.describe_endpoint(EndpointName=name)["EndpointStatus"]
            )
        except Exception as exc:
            if is_not_found(exc):
                return None
            raise

    def wait_endpoint_gone(self, name: str, *, already_waited: int = 0) -> None:
        """Poll ``DescribeEndpoint`` until not found; bounded, with the injected sleep.

        ``already_waited`` is time the caller has spent on this endpoint already, so the
        whole delete stays within ``endpoint_wait_seconds``.
        """
        waited = already_waited
        while self._endpoint_status(name) is not None:
            if waited >= self._wait_seconds:
                raise CleanupTimeout(
                    f"endpoint {name!r} still present after {waited}s; it may still be billing"
                )
            self._sleep(self._poll_seconds)
            waited += self._poll_seconds

    # -- existence -------------------------------------------------------------------

    def list_names(self, prefix: str) -> list[str]:
        """Every endpoint whose name starts with ``prefix`` (orphan report).

        ``NameContains`` narrows server-side; the ``startswith`` check keeps a name that
        merely contains the prefix out. Paged to the end; any error raises (fail closed).
        """
        sm = self._clients.sagemaker
        names: list[str] = []
        kwargs: dict[str, Any] = {"NameContains": prefix, "MaxResults": 100}
        while True:
            page = sm.list_endpoints(**kwargs)
            names += [
                e["EndpointName"]
                for e in page.get("Endpoints", [])
                if str(e.get("EndpointName", "")).startswith(prefix)
            ]
            token = page.get("NextToken")
            if not token:
                return sorted(names)
            kwargs["NextToken"] = token

    def exists(self, row: RegistryRow) -> bool:
        sm = self._clients.sagemaker
        probes: dict[str, Callable[[], Any]] = {
            ResourceType.CLOUDWATCH_ALARM.value: lambda: (
                row.physical_id in scaling.alarms_present(self._clients, [row.physical_id])
            ),
            ResourceType.AUTOSCALING_TARGET.value: lambda: scaling.target_exists(
                self._clients, _target_names(row)
            ),
            ResourceType.SAGEMAKER_ENDPOINT.value: lambda: sm.describe_endpoint(
                EndpointName=row.physical_id
            ),
            ResourceType.SAGEMAKER_ENDPOINT_CONFIG.value: lambda: sm.describe_endpoint_config(
                EndpointConfigName=row.physical_id
            ),
            ResourceType.SAGEMAKER_MODEL.value: lambda: sm.describe_model(
                ModelName=row.physical_id
            ),
        }
        probe = probes.get(row.resource_type)
        if probe is None:
            raise ValueError(f"sagemaker-async does not own {row.resource_type!r} rows")
        try:
            return bool(probe())
        except Exception as exc:
            if is_not_found(exc):
                return False
            raise
