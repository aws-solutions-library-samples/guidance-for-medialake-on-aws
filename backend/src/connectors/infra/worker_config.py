"""Give a running connector worker its settings and its concurrency.

A connector's settings reach its worker as ``CONNECTOR_CONFIG``
(:mod:`domain.worker_settings`). Provisioning sets it; this module pushes it again when
the settings change or the worker is upgraded, against the worker wherever it runs —
the primary account, another region, or a satellite account — through the same client
resolution the event-source toggle uses (:func:`infra.connector_event_source.lambda_client_for`).

Both pushes raise on failure, so a caller can say the record and the worker diverged
rather than report a change that never reached the worker.
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Mapping
from typing import Any

from aws_lambda_powertools import Logger
from domain.worker_settings import check_environment, environment_with_settings

from infra.connector_event_source import lambda_client_for
from shared_utilities.sdk_retry import with_sdk_retry_env

logger = Logger(child=True)

ClientResolver = Callable[[Mapping[str, Any]], Any]

#: Lambda refuses a configuration change while another is in progress; wait it out.
_WAIT = {"Delay": 2, "MaxAttempts": 30}


def push_worker_config(
    connector_item: Mapping[str, Any],
    config: Mapping[str, Any] | None,
    *,
    lambda_client_resolver: ClientResolver | None = None,
    set_variables: Mapping[str, str] | None = None,
    remove_variables: Collection[str] = (),
    pre_wait: Mapping[str, int] | None = None,
) -> bool:
    """Merge into the connector's worker environment. False when it has no worker yet.

    A settings push (``config``) goes to the control function and then to every function
    in the record's ``worker_function_names``; the variables go to the control function
    only.

    With ``config``, ``CONNECTOR_CONFIG`` is set from it and the variables that carried
    settings before the declared model are removed
    (:data:`domain.worker_settings.RETIRED_VARIABLES`); with ``None`` it is left as it
    is. ``set_variables`` are set and ``remove_variables`` removed (webhook mode's
    hooks variables). Every other variable is kept: the current environment is read
    right before the write, never replaced by a newly built map. ``pre_wait`` bounds
    the wait for an update already in progress (the default waits up to 60 s). An
    environment Lambda would refuse raises ``ConfigInvalid`` before anything changes.
    """
    function_name = str(connector_item.get("lambda_function_name") or "")
    if not function_name:
        return False
    client = (lambda_client_resolver or lambda_client_for)(dict(connector_item))
    _merge(
        client,
        function_name,
        connector_item,
        config,
        set_variables=set_variables or {},
        remove_variables=remove_variables,
        pre_wait=pre_wait,
    )
    if config is not None:
        # A type's other functions (its copy and report functions) read the same settings
        # from their own environment. Seen on a real Azure connector: the client id typed
        # after the deployment reached the control function only, so no copy could sign in.
        # The hooks variables are the control function's alone and are not pushed here.
        for name in worker_function_names(connector_item):
            if name != function_name:
                _merge(client, name, connector_item, config, pre_wait=pre_wait)
    return True


def worker_function_names(connector_item: Mapping[str, Any]) -> list[str]:
    """The connector's declared worker functions, as its record lists them (``a,b``)."""
    return [n for n in str(connector_item.get("worker_function_names") or "").split(",") if n]


def _merge(
    client: Any,
    function_name: str,
    connector_item: Mapping[str, Any],
    config: Mapping[str, Any] | None,
    *,
    set_variables: Mapping[str, str] | None = None,
    remove_variables: Collection[str] = (),
    pre_wait: Mapping[str, int] | None = None,
) -> None:
    """Merge into one function's environment; everything not named is kept."""
    waiter = client.get_waiter("function_updated_v2")
    waiter.wait(FunctionName=function_name, WaiterConfig=dict(pre_wait or _WAIT))
    current = client.get_function_configuration(FunctionName=function_name)
    variables = dict((current.get("Environment") or {}).get("Variables") or {})
    environment = environment_with_settings(variables, config) if config is not None else variables
    for name in remove_variables:
        environment.pop(name, None)
    environment.update({name: str(value) for name, value in (set_variables or {}).items()})
    # Also brings a Worker created before the SDK retry policy onto it.
    environment = with_sdk_retry_env(environment, current.get("Timeout"))
    check_environment(environment)
    client.update_function_configuration(
        FunctionName=function_name,
        Environment={"Variables": environment},
    )
    waiter.wait(FunctionName=function_name, WaiterConfig=_WAIT)
    logger.info(
        "Worker environment merged",
        extra={
            "function_name": function_name,
            "connector_id": connector_item.get("connector_id"),
            "settings": config is not None,
            "set": sorted(set_variables or {}),
            "removed": sorted(remove_variables),
        },
    )


def worker_variables(
    connector_item: Mapping[str, Any],
    *,
    lambda_client_resolver: ClientResolver | None = None,
) -> dict[str, str]:
    """The worker's environment as Lambda reports it now (read-back after a merge)."""
    function_name = str(connector_item.get("lambda_function_name") or "")
    if not function_name:
        return {}
    client = (lambda_client_resolver or lambda_client_for)(dict(connector_item))
    current = client.get_function_configuration(FunctionName=function_name)
    return dict((current.get("Environment") or {}).get("Variables") or {})


def set_worker_max_concurrency(
    connector_item: Mapping[str, Any],
    max_concurrency: int | None,
    *,
    lambda_client_resolver: ClientResolver | None = None,
) -> bool:
    """Cap (or uncap, with None) the worker's event-source concurrency.

    False when the connector has no event-source mapping (a scheduled worker).
    """
    uuid = str(connector_item.get("event_source_mapping_uuid") or "")
    if not uuid:
        return False
    client = (lambda_client_resolver or lambda_client_for)(dict(connector_item))
    # An empty ScalingConfig removes the cap (Lambda API ScalingConfig).
    scaling = {"MaximumConcurrency": int(max_concurrency)} if max_concurrency else {}
    client.update_event_source_mapping(UUID=uuid, ScalingConfig=scaling)
    logger.info(
        "Worker concurrency set",
        extra={"esm_uuid": uuid, "max_concurrency": max_concurrency},
    )
    return True
