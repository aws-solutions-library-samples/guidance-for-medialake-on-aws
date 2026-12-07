"""AWS reads and writes behind the sync live view (Sync History tab).

Queue depths come from SQS; the age of the oldest message from CloudWatch (SQS has
no attribute for it); the consumer's settings from its event source mapping and
function; recent logs from the intake, consumer and engine log groups, filtered to
one job id. Reads never raise: a part that cannot be read comes back as ``None``.

Live consumer changes are applied straight to the event source and function and
stay until changed again: a deploy updates them only when deploy-config
``connector_sync`` itself changes.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime, timedelta
from typing import Any

from botocore.exceptions import ClientError

#: Job ids are UUIDs; anything else could widen the CloudWatch Logs filter pattern.
_JOB_ID = re.compile(r"^[A-Za-z0-9-]{1,64}$")


#: Fields of a structured log line worth showing; the rest is Lambda context.
_LOG_FIELDS = ("objects", "queued", "new", "skipped", "error", "retry", "refused", "key", "reason")


def compact_log_message(raw: str) -> str:
    """A structured (JSON) log line as ``LEVEL message k=v ...``; others unchanged."""
    text = raw.strip()
    start = text.find("{")
    if start < 0:
        return text
    try:
        data = json.loads(text[start:])
    except ValueError:
        return text
    if not isinstance(data, dict) or "message" not in data:
        return text
    parts = [str(data.get("level", "")).strip(), str(data["message"])]
    parts += [f"{k}={data[k]}" for k in _LOG_FIELDS if data.get(k) not in (None, "", 0)]
    return " ".join(p for p in parts if p)


#: Pages of log events followed per log group (newest wins).
_LOG_PAGES = 10


class SyncPipelineGateway:
    def __init__(
        self,
        *,
        work_queue_url: str,
        work_dlq_url: str,
        consumer_function: str,
        consumer_mapping_uuid: str,
        log_groups: dict[str, str],
        sqs: Any,
        cloudwatch: Any,
        lambda_: Any,
        logs: Any,
    ) -> None:
        self.work_queue_url = work_queue_url
        self.work_dlq_url = work_dlq_url
        self.consumer_function = consumer_function
        self.consumer_mapping_uuid = consumer_mapping_uuid
        self.log_groups = log_groups
        self._sqs = sqs
        self._cw = cloudwatch
        self._lambda = lambda_
        self._logs = logs

    @property
    def sqs(self) -> Any:
        return self._sqs

    # -- queues ---------------------------------------------------------------

    def queue_state(self, queue_url: str, *, now: datetime | None = None) -> dict[str, int] | None:
        if not queue_url:
            return None
        now = now or datetime.now(UTC)
        try:
            attrs = self._sqs.get_queue_attributes(
                QueueUrl=queue_url,
                AttributeNames=[
                    "ApproximateNumberOfMessages",
                    "ApproximateNumberOfMessagesNotVisible",
                    "ApproximateNumberOfMessagesDelayed",
                ],
            )["Attributes"]
        except ClientError:
            return None
        oldest = 0
        try:
            points = self._cw.get_metric_statistics(
                Namespace="AWS/SQS",
                MetricName="ApproximateAgeOfOldestMessage",
                Dimensions=[{"Name": "QueueName", "Value": queue_url.rsplit("/", 1)[-1]}],
                StartTime=now - timedelta(minutes=10),
                EndTime=now,
                Period=60,
                Statistics=["Maximum"],
            )["Datapoints"]
            oldest = int(max((p["Maximum"] for p in points), default=0))
        except ClientError:
            pass
        return {
            "visible": int(attrs.get("ApproximateNumberOfMessages", 0)),
            "inFlight": int(attrs.get("ApproximateNumberOfMessagesNotVisible", 0)),
            "delayed": int(attrs.get("ApproximateNumberOfMessagesDelayed", 0)),
            "oldestAgeSeconds": oldest,
        }

    def recent_rate_per_second(
        self, *, now: datetime | None = None, minutes: int = 5
    ) -> float | None:
        """Objects the consumer finished per second, over the last few minutes."""
        now = now or datetime.now(UTC)
        try:
            points = self._cw.get_metric_statistics(
                Namespace="AWS/SQS",
                MetricName="NumberOfMessagesDeleted",
                Dimensions=[{"Name": "QueueName", "Value": self.work_queue_url.rsplit("/", 1)[-1]}],
                StartTime=now - timedelta(minutes=minutes),
                EndTime=now,
                Period=60,
                Statistics=["Sum"],
            )["Datapoints"]
        except ClientError:
            return None
        return sum(p["Sum"] for p in points) / (minutes * 60)

    # -- consumer -------------------------------------------------------------

    def consumer_settings(self) -> dict[str, Any] | None:
        try:
            esm = self._lambda.get_event_source_mapping(UUID=self.consumer_mapping_uuid)
            conc = self._lambda.get_function_concurrency(FunctionName=self.consumer_function)
            env = (
                self._lambda.get_function_configuration(FunctionName=self.consumer_function)
                .get("Environment", {})
                .get("Variables", {})
            )
        except ClientError:
            return None
        return {
            "maxConcurrency": int(
                (esm.get("ScalingConfig") or {}).get("MaximumConcurrency") or 1000
            ),
            "batchSize": int(esm.get("BatchSize") or 10),
            "batchingWindowSeconds": int(esm.get("MaximumBatchingWindowInSeconds") or 0),
            "reservedConcurrency": conc.get("ReservedConcurrentExecutions"),
            "lookupConcurrency": int(env.get("SYNC_CHUNK_CONCURRENCY") or 8),
            "enabled": esm.get("State") in ("Enabled", "Enabling", "Updating"),
        }

    def apply_consumer_settings(self, before: dict[str, Any], after: dict[str, Any]) -> None:
        """Apply only what changed. The reservation goes first when it grows, last
        when it shrinks, so the consumer is never asked to run above it."""
        esm: dict[str, Any] = {}
        if after["batchSize"] != before["batchSize"]:
            esm["BatchSize"] = after["batchSize"]
        if after["batchingWindowSeconds"] != before["batchingWindowSeconds"]:
            esm["MaximumBatchingWindowInSeconds"] = after["batchingWindowSeconds"]
        if after["maxConcurrency"] != before["maxConcurrency"]:
            esm["ScalingConfig"] = {"MaximumConcurrency": after["maxConcurrency"]}

        def _reservation() -> None:
            if after["reservedConcurrency"] == before["reservedConcurrency"]:
                return
            if after["reservedConcurrency"] is None:
                self._lambda.delete_function_concurrency(FunctionName=self.consumer_function)
            else:
                self._lambda.put_function_concurrency(
                    FunctionName=self.consumer_function,
                    ReservedConcurrentExecutions=after["reservedConcurrency"],
                )

        growing = (after["reservedConcurrency"] or 0) > (before["reservedConcurrency"] or 0)
        if growing:
            _reservation()
        if esm:
            self._lambda.update_event_source_mapping(UUID=self.consumer_mapping_uuid, **esm)
        if not growing:
            _reservation()
        if after["lookupConcurrency"] != before["lookupConcurrency"]:
            env = (
                self._lambda.get_function_configuration(FunctionName=self.consumer_function)
                .get("Environment", {})
                .get("Variables", {})
            )
            self._lambda.update_function_configuration(
                FunctionName=self.consumer_function,
                Environment={
                    "Variables": {**env, "SYNC_CHUNK_CONCURRENCY": str(after["lookupConcurrency"])}
                },
            )

    # -- intake ---------------------------------------------------------------

    def intake_state(self, name: str | None) -> dict[str, Any] | None:
        if not name:
            return None
        try:
            conc = self._lambda.get_function_concurrency(FunctionName=name)
        except ClientError as err:
            if err.response.get("Error", {}).get("Code") == "ResourceNotFoundException":
                return {"name": name, "reservedConcurrency": None, "exists": False}
            return None
        return {
            "name": name,
            "reservedConcurrency": conc.get("ReservedConcurrentExecutions"),
            "exists": True,
        }

    # -- logs -----------------------------------------------------------------

    def recent_logs(self, job_id: str, *, since_ms: int, limit: int = 200) -> list[dict[str, Any]]:
        """This job's log lines from the intake, consumer, engine and completion monitor, oldest first."""
        if not _JOB_ID.match(job_id or ""):
            raise ValueError("job id must be a UUID")
        lines: list[dict[str, Any]] = []
        for source, group in self.log_groups.items():
            if not group:
                continue
            # filter_log_events returns the oldest matches first: follow the pages
            # (bounded) and keep the newest ``limit``.
            events: list[dict[str, Any]] = []
            token: str | None = None
            try:
                for _ in range(_LOG_PAGES):
                    kwargs: dict[str, Any] = {
                        "logGroupName": group,
                        "startTime": since_ms,
                        "filterPattern": f'"{job_id}"',
                        "limit": limit,
                    }
                    if token:
                        kwargs["nextToken"] = token
                    resp = self._logs.filter_log_events(**kwargs)
                    events = (events + resp.get("events", []))[-limit:]
                    token = resp.get("nextToken")
                    if not token:
                        break
            except ClientError:
                continue
            for ev in events:
                lines.append(
                    {
                        "timestamp": ev["timestamp"],
                        "source": source,
                        "message": compact_log_message(ev["message"]),
                    }
                )
        lines.sort(key=lambda line: line["timestamp"])
        return lines[-limit:]
