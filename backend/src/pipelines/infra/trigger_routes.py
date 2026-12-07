"""Pipeline trigger routes on EventsV2 and EventBridge Scheduler.

A pipeline trigger is a *route* that puts events on the pipeline's trigger queue.
Before EventsV2 every route was a classic EventBridge rule. This module owns the two
replacements:

* **Event triggers → EventsV2 subscribers.** One subscriber per ``TriggerRuleSpec``,
  ``Type=UNORDERED``, targeting the pipeline's **standard** trigger queue. The
  trigger queue stays standard by design: its back-pressure re-queues with a
  per-message delay, which FIFO queues reject. **Ordered triggers** (live-source) are the exception: a ``Type=FIFO`` subscriber targets the
  pipeline's FIFO trigger queue with ``MessageGroupId`` = the event's
  ``EventGroupId`` and ``MessageDeduplicationId`` = the bus's event id. Their gate
  holds a record by a batch item failure and never re-queues, so P-reason does
  not apply to them. The filter is the rule's pattern,
  unchanged (``DATA`` scope; the builders use no wildcards). Delivery uses a
  CDK-owned role (V2 subscribers authenticate with a role, not a queue policy), and
  failures land in one CDK-owned dead-letter queue that holds failure *records*.
* **Schedule triggers → EventBridge Scheduler.** Classic schedule rules are only
  valid on the default bus, so the old ``ScheduleExpression`` on the app bus never
  worked (defect P-1). A schedule targets the trigger queue directly, with the
  node's timezone, and sends the same envelope a manual start sends.

Both are runtime resources CloudFormation does not own, so the deploy worker
registers them for teardown (AGENTS.md rule 17).

What makes this harder than ``put_rule``:

* ``CreateSubscriber`` is not an upsert. :meth:`ensure_subscriber` looks the name up
  first, creates when absent, updates the filter only when it changed (a subscriber
  allows 24 filter changes per rolling 24 hours), and replaces only when the target
  changed — starting the replacement from the deploy's start time so the gap
  between delete and create loses nothing.
* EventBridge applies **one subscriber create or delete at a time per bus**, across
  every caller. A second call fails with ``ConcurrentModificationException``; every
  mutating call here retries it with jittered backoff, bounded by
  :data:`SERIALISATION_BUDGET_SECONDS`, then raises :class:`TriggerRouteError`.
"""

from __future__ import annotations

import json
import logging
import random
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

logger = logging.getLogger(__name__)

#: Subscriber retry, as for every platform subscriber: the V2 default of 5 attempts /
#: 300 s dead-letters during a six-minute SQS incident.
MAX_RETRY_ATTEMPTS = 185
MAX_EVENT_AGE_SECONDS = 86_400

#: Total time a mutating call may spend waiting out other creates/deletes on the bus.
SERIALISATION_BUDGET_SECONDS = 120.0
_BACKOFF_BASE = 0.5
_BACKOFF_CAP = 8.0

#: Error codes that mean "the thing is not there" for delete/describe.
_NOT_FOUND = {"ResourceNotFoundException", "NotFoundException"}

#: Retryable while waiting for the bus's single create/delete slot.
_SERIALISED = {"ConcurrentModificationException", "ThrottlingException"}


#: The classic envelope with ``id`` / ``time`` filled from the bus where the payload
#: lacks them. Same expression as ``infra/constants/_events.py`` ENVELOPE_JSONATA;
#: a test pins the two together.
ENVELOPE_JSONATA = (
    '{% $merge([{"version": "0", "id": $events.SystemMetadata.`aws:EventId`, '
    '"time": $events.SystemMetadata.`aws:IngestionTime`, "resources": []}, '
    "$events.Data]) %}"
)
ENVELOPE_TRANSFORMER: dict[str, Any] = {
    "Type": "JSONATA",
    "JsonataConfiguration": {"Expression": ENVELOPE_JSONATA},
}

#: A FIFO subscriber's SQS keys: the publisher's event group, and the id the bus gave
#: the stored event (the same on every delivery attempt). Same expressions as
#: ``infra/constants/_events.py`` SQS_GROUP_FROM_EVENT / SQS_DEDUP_FROM_EVENT; a test
#: pins them together.
SQS_GROUP_FROM_EVENT = "{% $events.SystemMetadata.EventGroupId %}"
SQS_DEDUP_FROM_EVENT = "{% $events.SystemMetadata.`aws:EventId` %}"
FIFO_SQS_PARAMETERS: dict[str, str] = {
    "MessageGroupId": SQS_GROUP_FROM_EVENT,
    "MessageDeduplicationId": SQS_DEDUP_FROM_EVENT,
}


class TriggerRouteError(RuntimeError):
    """A trigger route could not be created, updated or deleted."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def route_kind(arn: str) -> str:
    """``"subscriber"`` | ``"schedule"`` | ``"rule"`` for a recorded route ARN."""
    if ":subscriber/" in arn:
        return "subscriber"
    if ":scheduler:" in arn and ":schedule/" in arn:
        return "schedule"
    return "rule"


def split_schedule_arn(arn: str) -> tuple[str, str]:
    """``arn:…:schedule/{group}/{name}`` → ``(group, name)``."""
    path = arn.split(":schedule/", 1)[-1]
    group, _, name = path.partition("/")
    return (group, name) if name else ("default", group)


def _error_code(exc: Exception) -> str:
    response = getattr(exc, "response", None) or {}
    return str((response.get("Error") or {}).get("Code") or type(exc).__name__)


def _canonical_pattern(pattern: dict[str, Any] | str) -> str:
    if isinstance(pattern, str):
        pattern = json.loads(pattern)
    return json.dumps(pattern, sort_keys=True, separators=(",", ":"))


@dataclass(frozen=True)
class TriggerRouteConfig:
    """Deploy-time wiring for trigger routes (all from the deploy worker's env).

    Attributes:
        event_bus_arn: The EventsV2 bus. Empty → event triggers stay classic rules.
        delivery_role_arn: CDK role EventBridge (subscribers) and Scheduler assume to
            send to a pipeline trigger queue.
        dlq_arn: CDK dead-letter queue for undeliverable subscriber/schedule events.
        schedule_group: CDK schedule group. Empty → schedule triggers stay classic.
    """

    event_bus_arn: str = ""
    delivery_role_arn: str = ""
    dlq_arn: str = ""
    schedule_group: str = ""

    @property
    def subscribers_enabled(self) -> bool:
        return ":event-busv2/" in self.event_bus_arn and bool(self.delivery_role_arn)

    @property
    def scheduler_enabled(self) -> bool:
        return bool(self.schedule_group and self.delivery_role_arn)


# CreateSubscriber rejects a POINT_IN_TIME start less than 5 minutes old
# ("StartingPoint must be at least 5 minutes in the past"). A deploy passes its
# own start time, seconds old, so the start is pulled back to this lag. The extra
# minutes replay harmlessly: the trigger is idempotent per execution name.
MIN_REPLAY_LAG = timedelta(minutes=6)


def replay_start(replay_from: datetime, now: datetime | None = None) -> datetime:
    """``replay_from``, or ``MIN_REPLAY_LAG`` before now if that is earlier."""
    latest = (now or datetime.now(UTC)) - MIN_REPLAY_LAG
    return min(replay_from, latest)


class TriggerRoutes:
    """Create, reconcile and delete EventsV2 subscribers and Scheduler schedules."""

    def __init__(
        self,
        config: TriggerRouteConfig,
        *,
        region: str,
        eventsv2_client: Any = None,
        scheduler_client: Any = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config
        self._region = region
        self._v2 = eventsv2_client
        self._scheduler = scheduler_client
        self._sleep = sleep
        self._clock = clock

    # -- clients ------------------------------------------------------------

    @property
    def v2(self) -> Any:
        if self._v2 is None:
            import boto3  # noqa: PLC0415 — lazy: most deploys of a classic env never need it

            self._v2 = boto3.client("eventbridgev2", region_name=self._region)
        return self._v2

    @property
    def scheduler(self) -> Any:
        if self._scheduler is None:
            import boto3  # noqa: PLC0415

            self._scheduler = boto3.client("scheduler", region_name=self._region)
        return self._scheduler

    # -- serialisation ------------------------------------------------------

    def _serialised(self, what: str, call: Callable[[], Any]) -> Any:
        """Run ``call``, waiting out the bus's single create/delete slot."""
        deadline = self._clock() + SERIALISATION_BUDGET_SECONDS
        attempt = 0
        while True:
            try:
                return call()
            except Exception as exc:
                code = _error_code(exc)
                if code not in _SERIALISED or self._clock() >= deadline:
                    raise
                attempt += 1
                window = min(_BACKOFF_CAP, _BACKOFF_BASE * (2 ** (attempt - 1)))
                delay = random.uniform(0, window)  # noqa: S311 — spreading contention
                logger.info(
                    "Waiting for the bus's subscriber slot",
                    extra={"what": what, "attempt": attempt, "delay": round(delay, 2)},
                )
                self._sleep(delay)

    # -- subscribers ----------------------------------------------------------

    def find_subscriber(self, name: str) -> dict[str, Any] | None:
        """The subscriber called ``name`` on the bus (full description), or ``None``."""
        kwargs: dict[str, Any] = {"EventBusArn": self.config.event_bus_arn, "NamePrefix": name}
        while True:
            page = self.v2.list_subscribers(**kwargs)
            for summary in page.get("Subscribers", []):
                if summary.get("Name") == name:
                    return self.v2.describe_subscriber(SubscriberArn=summary["SubscriberArn"])
            token = page.get("NextToken")
            if not token:
                return None
            kwargs["NextToken"] = token

    def ensure_subscriber(
        self,
        *,
        name: str,
        event_pattern: dict[str, Any],
        queue_arn: str,
        tags: dict[str, str] | None = None,
        replay_from: datetime | None = None,
        fifo: bool = False,
    ) -> str:
        """Create or reconcile the subscriber ``name``; return its ARN.

        ``fifo``: a ``Type=FIFO`` subscriber (an ordered trigger's FIFO queue). Type is
        create-only, so a subscriber of the other type is replaced like a target change.

        ``replay_from``: when the subscriber has to be REPLACED (its target or type changed),
        the replacement starts at this time, so events published between deleting
        the old one and creating the new one are still delivered. The trigger is
        idempotent per execution name, so the overlap is safe.
        """
        pattern = _canonical_pattern(event_pattern)
        existing = self.find_subscriber(name)
        if existing is not None:
            current_target = (existing.get("InvokeConfiguration") or {}).get("TargetArn")
            current_type = existing.get("Type") or "UNORDERED"
            wanted_type = "FIFO" if fifo else "UNORDERED"
            if current_target == queue_arn and current_type == wanted_type:
                filters = (existing.get("FilterConfiguration") or {}).get("Filters") or []
                current = _canonical_pattern(filters[0]["Pattern"]) if filters else ""
                if current != pattern:
                    # Filter changes update in place; budgeted at 24 per day per
                    # subscriber, so only when the pattern really changed.
                    self._serialised(
                        f"update {name}",
                        lambda: self.v2.update_subscriber(
                            SubscriberArn=existing["SubscriberArn"],
                            FilterConfiguration=self._filters(pattern),
                        ),
                    )
                    logger.info("Updated subscriber filter", extra={"subscriber": name})
                return str(existing["SubscriberArn"])
            # Target and type are create-only: replace, replaying from the deploy start.
            self.delete_subscriber(str(existing["SubscriberArn"]))
            return self._create_subscriber(
                name=name,
                pattern=pattern,
                queue_arn=queue_arn,
                tags=tags,
                replay_from=replay_from or datetime.now(UTC),
                fifo=fifo,
            )
        # A NEW subscriber starts at LATEST: there is no gap to cover, and a point-in-time
        # start is a replay, which the bus caps per bus. Creating every new trigger as a
        # replay exhausted that cap when a package imported several pipelines at once
        # ("The event bus has reached its limit of concurrent replays").
        return self._create_subscriber(
            name=name, pattern=pattern, queue_arn=queue_arn, tags=tags, replay_from=None, fifo=fifo
        )

    def _filters(self, pattern: str) -> dict[str, Any]:
        return {"Filters": [{"Scope": "DATA", "Pattern": pattern}]}

    def _create_subscriber(
        self,
        *,
        name: str,
        pattern: str,
        queue_arn: str,
        tags: dict[str, str] | None,
        replay_from: datetime | None,
        fifo: bool = False,
    ) -> str:
        invoke: dict[str, Any] = {
            "TargetArn": queue_arn,
            "RoleArn": self.config.delivery_role_arn,
        }
        if fifo:
            invoke["SqsParameters"] = dict(FIFO_SQS_PARAMETERS)
        kwargs: dict[str, Any] = {
            "Name": name,
            "EventBusArn": self.config.event_bus_arn,
            "Description": "Media Lake pipeline trigger (runtime, deploy worker)",
            "Type": "FIFO" if fifo else "UNORDERED",
            "FilterConfiguration": self._filters(pattern),
            "InvokeConfiguration": invoke,
            "RetryPolicy": {
                "MaxRetryAttempts": MAX_RETRY_ATTEMPTS,
                "MaxEventAgeInSeconds": MAX_EVENT_AGE_SECONDS,
                "RetryStrategy": "ALL",
            },
            "LogConfiguration": {"Level": "ERROR", "IncludePayload": "ON_ERROR_ONLY"},
            # The classic envelope with ``id`` / ``time`` always present: the
            # trigger worker falls back to the envelope ``id`` for correlation.
            "Transformer": ENVELOPE_TRANSFORMER,
            "Tags": dict(tags or {}),
        }
        if self.config.dlq_arn:
            kwargs["OnFailureConfiguration"] = {"Arn": self.config.dlq_arn}
        if replay_from is not None:
            kwargs["StartingPosition"] = "POINT_IN_TIME"
            kwargs["PointInTimeConfiguration"] = {
                "PointType": "TIMESTAMP",
                "StartingPoint": replay_start(replay_from),
            }
        try:
            response = self._serialised(
                f"create {name}", lambda: self.v2.create_subscriber(**kwargs)
            )
        except Exception as exc:
            if _error_code(exc) == "ResourceAlreadyExistsException":
                # Another deploy of the same pipeline won the race; adopt its result.
                existing = self.find_subscriber(name)
                if existing is not None:
                    return str(existing["SubscriberArn"])
            raise TriggerRouteError(
                "PIPE_SUBSCRIBER_CREATE", f"Could not create subscriber {name}: {exc}"
            ) from exc
        logger.info("Created subscriber", extra={"subscriber": name})
        return str(response["SubscriberArn"])

    def delete_subscriber(self, arn: str) -> bool:
        """Delete a subscriber; ``False`` when it was already gone."""
        try:
            self._serialised(f"delete {arn}", lambda: self.v2.delete_subscriber(SubscriberArn=arn))
        except Exception as exc:
            if _error_code(exc) in _NOT_FOUND:
                return False
            raise TriggerRouteError(
                "PIPE_SUBSCRIBER_DELETE", f"Could not delete subscriber {arn}: {exc}"
            ) from exc
        return True

    def count_subscribers(self) -> int:
        """Subscribers on the bus (every owner), for the quota check."""
        count = 0
        kwargs: dict[str, Any] = {"EventBusArn": self.config.event_bus_arn}
        while True:
            page = self.v2.list_subscribers(**kwargs)
            count += len(page.get("Subscribers", []))
            token = page.get("NextToken")
            if not token:
                return count
            kwargs["NextToken"] = token

    # -- schedules ------------------------------------------------------------

    def ensure_schedule(
        self,
        *,
        name: str,
        expression: str,
        timezone: str | None,
        queue_arn: str,
        message: dict[str, Any],
        enabled: bool = True,
    ) -> str:
        """Create or update the schedule ``name``; return its ARN (upsert)."""
        kwargs: dict[str, Any] = {
            "Name": name,
            "GroupName": self.config.schedule_group,
            "ScheduleExpression": expression,
            "FlexibleTimeWindow": {"Mode": "OFF"},
            "State": "ENABLED" if enabled else "DISABLED",
            "Description": "Media Lake pipeline schedule trigger (runtime, deploy worker)",
            "Target": {
                "Arn": queue_arn,
                "RoleArn": self.config.delivery_role_arn,
                "Input": json.dumps(message, default=str),
                "RetryPolicy": {"MaximumEventAgeInSeconds": MAX_EVENT_AGE_SECONDS},
            },
        }
        if timezone:
            kwargs["ScheduleExpressionTimezone"] = timezone
        if self.config.dlq_arn:
            kwargs["Target"]["DeadLetterConfig"] = {"Arn": self.config.dlq_arn}
        try:
            response = self.scheduler.create_schedule(**kwargs)
        except Exception as exc:
            if _error_code(exc) != "ConflictException":
                raise TriggerRouteError(
                    "PIPE_SCHEDULE_CREATE", f"Could not create schedule {name}: {exc}"
                ) from exc
            response = self.scheduler.update_schedule(**kwargs)
        return str(response["ScheduleArn"])

    def set_schedule_state(self, arn: str, *, enabled: bool) -> None:
        """Enable or disable a schedule (pipeline activate/deactivate)."""
        group, name = split_schedule_arn(arn)
        current = self.scheduler.get_schedule(Name=name, GroupName=group)
        update = {
            k: current[k]
            for k in (
                "Name",
                "GroupName",
                "ScheduleExpression",
                "ScheduleExpressionTimezone",
                "FlexibleTimeWindow",
                "Target",
                "Description",
            )
            if k in current
        }
        update["State"] = "ENABLED" if enabled else "DISABLED"
        self.scheduler.update_schedule(**update)

    def delete_schedule(self, arn: str) -> bool:
        """Delete a schedule by ARN; ``False`` when it was already gone."""
        group, name = split_schedule_arn(arn)
        try:
            self.scheduler.delete_schedule(Name=name, GroupName=group)
        except Exception as exc:
            if _error_code(exc) in _NOT_FOUND:
                return False
            raise TriggerRouteError(
                "PIPE_SCHEDULE_DELETE", f"Could not delete schedule {arn}: {exc}"
            ) from exc
        return True


def trigger_route_config_from_env(env: dict[str, str]) -> TriggerRouteConfig:
    """The deploy worker's route wiring, read once from its environment."""
    return TriggerRouteConfig(
        event_bus_arn=env.get("EVENT_BUS_ARN", ""),
        delivery_role_arn=env.get("PIPELINE_TRIGGER_DELIVERY_ROLE_ARN", ""),
        dlq_arn=env.get("PIPELINE_TRIGGER_ROUTE_DLQ_ARN", ""),
        schedule_group=env.get("PIPELINE_SCHEDULE_GROUP", ""),
    )
