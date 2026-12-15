"""``GET /connectors/{id}/stats``: what a connector's worker says about its own state.

A type whose version declares the ``stats`` capability answers a bounded, read-only
``{"action": "stats"}``. The platform passes the worker's JSON through unread, so a type
decides what its page shows. The call is synchronous and short; a worker that fails or
does not answer in time is a 502 or a 504 with a code, never an empty page.
"""

from __future__ import annotations

import os
from typing import Any

from aws_lambda_powertools.metrics import MetricUnit
from infra.worker_dispatch import WorkerCallFailed, invoke_worker
from shared_utilities import error_response, get_current_context, json_response
from shared_utilities.exceptions import NotFoundError

from handler import app, declaration_for, metrics, repository, tracer

#: A stats read is a handful of bounded reads; a worker slower than this is failing the page.
STATS_TIMEOUT_SECONDS = 10

_client: Any = None


def _stats_client() -> Any:
    """A Lambda client whose read timeout is shorter than the generic synchronous one."""
    global _client
    if _client is None:
        import boto3
        from botocore.config import Config

        _client = boto3.client(
            "lambda",
            region_name=os.environ.get("AWS_REGION", "us-east-1"),
            config=Config(
                connect_timeout=3,
                read_timeout=STATS_TIMEOUT_SECONDS,
                retries={"max_attempts": 1, "mode": "standard"},
            ),
        )
    return _client


@app.get("/connectors/<connector_id>/stats")
@tracer.capture_method
def get_connector_stats(connector_id: str):
    """The worker's own summary of the connector."""
    metrics.add_metric(name="GetConnectorStats", unit=MetricUnit.Count, value=1)
    item = repository.get_connector(connector_id, get_current_context().tenant_id)
    if not item or item.get("status") == "deleted":
        raise NotFoundError(f"Connector {connector_id} not found")
    if not declaration_for(item).supports("stats"):
        return error_response(
            409,
            "CAPABILITY_NOT_DECLARED",
            f"Connector {connector_id} runs {item.get('deployed_version') or 'a version'} "
            "that does not declare 'stats'",
        )
    try:
        result = invoke_worker(item, "stats", lambda_client=_stats_client())
    except WorkerCallFailed as failure:
        # A refusal keeps the worker's own status; a failure to reach it is a gateway error.
        status = failure.status if failure.status in (502, 504) or failure.status < 500 else 502
        return error_response(status, failure.code, failure.message)
    if not isinstance(result, dict):
        return error_response(
            502, "WORKER_RESPONSE_INVALID", "The connector's worker answered no statistics"
        )
    return json_response(result, convert_case=False)
