"""Runtime EventsV2 subscribers for a connector's S3 events.

A same-account connector used one classic rule on the DEFAULT bus matching its
bucket's ``aws.s3`` events, with two targets: the connector's ingestion queue and
the queue-stats trigger (a static input). Where the deployment runs EventsV2 the
bus ingests ``aws.s3`` events through an event source, and the connector gets
one subscriber per target instead:

* ``…-rule`` delivers the classic envelope to the ingestion queue (the worker's
  body shape does not change);
* ``…-rule-stats`` delivers the static ``{"detail": {tenant_id, connector_id}}``
  nudge to the queue-stats trigger, the same body the classic input template
  produced.

Both are ``UNORDERED`` (standard queues), retried 185 times over 24 hours, with
failure records in the connector route DLQ. The bus applies one subscriber create
or delete at a time, so both retry ``ConcurrentModificationException``.

Cross-account and satellite connectors keep their classic rules: a subscriber's
target must be in the subscriber's own account.
"""

from __future__ import annotations

import json
import os
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from aws_lambda_powertools import Logger

logger = Logger(child=True)

#: Same expression as ``infra/constants/_events.py`` ENVELOPE_JSONATA; a test pins it.
ENVELOPE_JSONATA = (
    '{% $merge([{"version": "0", "id": $events.SystemMetadata.`aws:EventId`, '
    '"time": $events.SystemMetadata.`aws:IngestionTime`, "resources": []}, '
    "$events.Data]) %}"
)

MAX_RETRY_ATTEMPTS = 185
MAX_EVENT_AGE_SECONDS = 86_400
SERIALISATION_BUDGET_SECONDS = 120
_RETRYABLE = {"ConcurrentModificationException", "ThrottlingException", "TooManyRequestsException"}
_NOT_FOUND = {"ResourceNotFoundException", "NotFoundException"}


class ConnectorRouteError(RuntimeError):
    """A subscriber could not be created, updated or deleted."""


def _code(exc: Exception) -> str:
    return str(getattr(exc, "response", {}).get("Error", {}).get("Code", "")) or type(exc).__name__


@dataclass(frozen=True)
class ConnectorRouteConfig:
    """Env wiring from ConnectorServiceStack; empty fields disable the V2 path."""

    event_bus_arn: str
    delivery_role_arn: str
    dlq_arn: str

    @property
    def enabled(self) -> bool:
        return ":event-busv2/" in self.event_bus_arn and bool(self.delivery_role_arn)

    @staticmethod
    def from_env(env: dict[str, str] | None = None) -> ConnectorRouteConfig:
        env = dict(os.environ) if env is None else env
        return ConnectorRouteConfig(
            event_bus_arn=env.get("EVENT_BUS_ARN", ""),
            delivery_role_arn=env.get("CONNECTOR_DELIVERY_ROLE_ARN", ""),
            dlq_arn=env.get("CONNECTOR_ROUTE_DLQ_ARN", ""),
        )


def stats_transformer(tenant_id: str, connector_id: str) -> dict[str, Any]:
    """The queue-stats nudge: the classic rule's static input template, as JSONata."""
    body = json.dumps({"detail": {"tenant_id": tenant_id, "connector_id": connector_id}})
    return {"Type": "JSONATA", "JsonataConfiguration": {"Expression": "{% " + body + " %}"}}


def envelope_transformer() -> dict[str, Any]:
    return {"Type": "JSONATA", "JsonataConfiguration": {"Expression": ENVELOPE_JSONATA}}


class ConnectorRoutes:
    """Create, re-filter and delete a connector's subscribers."""

    def __init__(
        self,
        config: ConnectorRouteConfig,
        *,
        client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._client = client
        self._sleep = sleep
        self._clock = clock

    @property
    def v2(self) -> Any:
        if self._client is None:
            import boto3  # noqa: PLC0415

            self._client = boto3.client("eventbridgev2")
        return self._client

    def _serialised(self, what: str, call: Callable[[], Any]) -> Any:
        deadline = self._clock() + SERIALISATION_BUDGET_SECONDS
        attempt = 0
        while True:
            try:
                return call()
            except Exception as exc:
                if _code(exc) not in _RETRYABLE or self._clock() >= deadline:
                    raise
                attempt += 1
                self._sleep(random.uniform(0, min(8.0, 0.5 * 2**attempt)))  # noqa: S311
                logger.info("Retrying serialised subscriber call", extra={"what": what})

    def create(
        self,
        *,
        name: str,
        event_pattern: str,
        target_arn: str,
        transformer: dict[str, Any],
        tags: dict[str, str] | None = None,
    ) -> str:
        """Create subscriber ``name`` (adopting it if it already exists); return its ARN."""
        kwargs: dict[str, Any] = {
            "Name": name,
            "EventBusArn": self.config.event_bus_arn,
            "Description": "Media Lake connector S3 events (runtime, connector provisioner)",
            "Type": "UNORDERED",
            "FilterConfiguration": {"Filters": [{"Scope": "DATA", "Pattern": event_pattern}]},
            "InvokeConfiguration": {
                "TargetArn": target_arn,
                "RoleArn": self.config.delivery_role_arn,
            },
            "RetryPolicy": {
                "MaxRetryAttempts": MAX_RETRY_ATTEMPTS,
                "MaxEventAgeInSeconds": MAX_EVENT_AGE_SECONDS,
                "RetryStrategy": "ALL",
            },
            "LogConfiguration": {"Level": "ERROR", "IncludePayload": "ON_ERROR_ONLY"},
            "Transformer": transformer,
            "Tags": dict(tags or {}),
        }
        if self.config.dlq_arn:
            kwargs["OnFailureConfiguration"] = {"Arn": self.config.dlq_arn}
        try:
            response = self._serialised(
                f"create {name}", lambda: self.v2.create_subscriber(**kwargs)
            )
        except Exception as exc:
            if _code(exc) == "ResourceAlreadyExistsException":
                existing = self.find(name)
                if existing:
                    return existing
            raise ConnectorRouteError(f"Could not create subscriber {name}: {exc}") from exc
        return str(response["SubscriberArn"])

    def find(self, name: str) -> str | None:
        """The ARN of subscriber ``name`` on the bus, or ``None``."""
        token: str | None = None
        while True:
            kwargs: dict[str, Any] = {"EventBusArn": self.config.event_bus_arn, "NamePrefix": name}
            if token:
                kwargs["NextToken"] = token
            page = self.v2.list_subscribers(**kwargs)
            for sub in page.get("Subscribers") or []:
                if sub.get("Name") == name:
                    return str(sub["SubscriberArn"])
            token = page.get("NextToken")
            if not token:
                return None

    def update_filter(self, arn: str, event_pattern: str) -> None:
        self._serialised(
            f"update {arn}",
            lambda: self.v2.update_subscriber(
                SubscriberArn=arn,
                FilterConfiguration={"Filters": [{"Scope": "DATA", "Pattern": event_pattern}]},
            ),
        )

    def delete(self, arn: str) -> bool:
        """Delete by ARN; ``False`` when it was already gone."""
        try:
            self._serialised(f"delete {arn}", lambda: self.v2.delete_subscriber(SubscriberArn=arn))
        except Exception as exc:
            if _code(exc) in _NOT_FOUND:
                return False
            raise ConnectorRouteError(f"Could not delete subscriber {arn}: {exc}") from exc
        return True
