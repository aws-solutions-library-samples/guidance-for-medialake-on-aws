"""Everything the worker is given to start with, read once into one object.

The Lambda environment is read here and nowhere else in the worker: the connector's
partition of the connectors table, its settings (``CONNECTOR_CONFIG``), the platform API
it calls, the webhook-mode variables and the platform bus. :class:`handler.Worker`
builds from a :class:`WorkerInput` (:meth:`handler.Worker.from_input`), so a test hands
it the same object a deployment would produce.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from platform_api import Platform
from webhook import HooksEnv

__all__ = ["WorkerInput"]


@dataclass(frozen=True)
class WorkerInput:
    """The worker's inputs: the declared environment (template ``environment``)."""

    #: The connectors table (``CONNECTORS_TABLE``) and this connector's partition in it
    #: (``CONNECTOR_STATE_PK``).
    table: Any
    pk: str
    #: ``CONNECTOR_CONFIG``: the validated settings as JSON (parsed per action).
    connector_config: str | None
    #: ``PLATFORM_API_BASE_URL``, ``TENANT_ID`` and ``CONNECTOR_ID``.
    platform: Platform
    #: ``DEPLOYMENT_NAME``.
    deployment: str = ""
    #: The invoked function's ARN, else ``AWS_LAMBDA_FUNCTION_NAME``: what the tick invokes.
    function_name: str | None = None
    #: ``HOOKS_QUEUE_URL``, ``WEBHOOK_KEY_SECRET_ARN`` and ``WEBHOOK_ENDPOINT_URL``.
    hooks_env: HooksEnv = field(default_factory=HooksEnv)
    #: ``EVENT_BUS_NAME``: the platform bus the TAMS events go to.
    event_bus_name: str = ""

    @classmethod
    def from_environment(
        cls, context: Any = None, *, env: Mapping[str, str] | None = None, table: Any = None
    ) -> WorkerInput:
        """Read the declared environment. ``table`` is the connectors table when the
        caller has one; otherwise the DynamoDB resource's table is opened."""
        env = os.environ if env is None else env
        if table is None:
            import boto3  # noqa: PLC0415 — only a deployed worker has no table to hand

            table = boto3.resource("dynamodb").Table(env["CONNECTORS_TABLE"])
        return cls(
            table=table,
            pk=env["CONNECTOR_STATE_PK"],
            connector_config=env.get("CONNECTOR_CONFIG"),
            platform=Platform(
                base_url=env["PLATFORM_API_BASE_URL"],
                tenant_id=env["TENANT_ID"],
                connector_id=env["CONNECTOR_ID"],
            ),
            deployment=env.get("DEPLOYMENT_NAME", ""),
            function_name=(
                getattr(context, "invoked_function_arn", None)
                or env.get("AWS_LAMBDA_FUNCTION_NAME")
            ),
            hooks_env=HooksEnv(
                queue_url=env.get("HOOKS_QUEUE_URL") or None,
                secret_arn=env.get("WEBHOOK_KEY_SECRET_ARN") or None,
                endpoint_url=env.get("WEBHOOK_ENDPOINT_URL") or None,
            ),
            event_bus_name=env["EVENT_BUS_NAME"],
        )
