"""CloudWatch Logs Insights gateway for the Worker invocation stream.

Queries the connector Worker's log group for its structured per-object invocation summaries
(``worker.invocation`` lines carrying ``invocation_object_key`` / ``_origin`` / ``_outcome`` /
``_error_code`` / ``_duration_ms``), then hands the raw rows to the pure ``domain.invocations``
pipeline for failure-first shaping. Degrades gracefully (returns []), never raising into the
Debug Console read.
"""

from __future__ import annotations

import os
import time
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger
from botocore.exceptions import ClientError
from domain.invocations import shape_invocations
from domain.naming import ConnectorResourceNames

logger = Logger(child=True)

_WINDOW_SECONDS = {"1h": 3600, "6h": 21600, "24h": 86400, "7d": 604800}
_FIELDS = (
    "invocation_object_key",
    "invocation_origin",
    "invocation_outcome",
    "invocation_error_code",
    "invocation_duration_ms",
)


class InvocationsGateway:
    """Fetch recent Worker invocations for a connector via CloudWatch Logs Insights."""

    # Bounded poll for the async query so the Debug Console read stays responsive.
    _POLL_ATTEMPTS = 10
    _POLL_INTERVAL_SECONDS = 0.3

    def __init__(self, logs_client: Any = None, region: str | None = None) -> None:
        self._region = region or os.environ.get("AWS_REGION", "us-east-1")
        self._logs = logs_client
        self._names = ConnectorResourceNames.from_env()

    @property
    def logs(self) -> Any:
        if self._logs is None:
            self._logs = boto3.client("logs", region_name=self._region)
        return self._logs

    def get_recent_invocations(
        self,
        connector: dict,
        *,
        window: str = "24h",
        limit: int = 200,
        outcome: str | None = None,
        origin: str | None = None,
        error_class: str | None = None,
        object_key_search: str | None = None,
    ) -> list[dict[str, Any]]:
        """Return the connector's recent invocations, failure-first + filtered + bounded."""
        # The worker the provisioner created: ``{base}-poll`` for a poll connector, so the
        # ingest name would read a log group that does not exist.
        function_name = connector.get("lambda_function_name") or self._names.ingest_lambda(
            connector.get("connector_id", "")
        )
        log_group = f"/aws/lambda/{function_name}"
        seconds = _WINDOW_SECONDS.get(window, _WINDOW_SECONDS["24h"])
        end = datetime.now(UTC)
        start = end - timedelta(seconds=seconds)

        field_list = ", ".join(_FIELDS)
        query = (
            f"fields @timestamp, {field_list} "
            "| filter ispresent(invocation_object_key) "
            "| sort @timestamp desc "
            f"| limit {min(max(limit, 1), 1000)}"
        )

        rows = self._run_query(log_group, query, start, end)
        return shape_invocations(
            rows,
            outcome=outcome,
            origin=origin,
            error_class=error_class,
            object_key_search=object_key_search,
            limit=limit,
        )

    def _run_query(
        self, log_group: str, query: str, start: datetime, end: datetime
    ) -> list[dict[str, str]]:
        """Run a Logs Insights query + poll for completion; return rows as {field: value} maps."""
        try:
            started = self.logs.start_query(
                logGroupName=log_group,
                startTime=int(start.timestamp()),
                endTime=int(end.timestamp()),
                queryString=query,
            )
            query_id = started["queryId"]
        except ClientError as exc:
            # Missing log group (never invoked) / access issue → empty stream, not a 500.
            logger.warning("Logs Insights start_query failed", extra={"error": str(exc)})
            return []

        for _ in range(self._POLL_ATTEMPTS):
            try:
                resp = self.logs.get_query_results(queryId=query_id)
            except ClientError as exc:
                logger.warning("Logs Insights get_query_results failed", extra={"error": str(exc)})
                return []
            status = resp.get("status")
            if status == "Complete":
                return [
                    {col["field"]: col["value"] for col in row} for row in resp.get("results", [])
                ]
            if status in ("Failed", "Cancelled", "Timeout"):
                return []
            time.sleep(self._POLL_INTERVAL_SECONDS)
        return []  # still running past the bounded poll — degrade to empty
