"""Purge old audit events — scheduled daily Lambda.

ISM policies handle OpenSearch index lifecycle automatically.
This worker only purges expired DynamoDB records.
"""

import os
from datetime import datetime, timedelta
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer
from aws_lambda_powertools.metrics import MetricUnit
from aws_lambda_powertools.utilities.typing import LambdaContext

from shared_utilities import background_middleware

logger = Logger()
tracer = Tracer()
metrics = Metrics()

_table_name = os.environ.get("AUDIT_TABLE_NAME", "")
_dynamodb = boto3.resource("dynamodb")


def _table():
    return _dynamodb.Table(_table_name)


def _purge_expired_dynamo_records(cutoff_epoch: int) -> int:
    """Scan and delete DynamoDB records whose expires_at is past cutoff."""
    deleted = 0
    # ``PK``/``SK`` uppercase, matching the table's key schema. Lowercase projected two
    # attributes that do not exist, so every item came back without the keys and the
    # delete raised ``KeyError`` — retention never ran.
    scan_kwargs: dict[str, Any] = {
        "FilterExpression": "expires_at <= :cutoff",
        "ExpressionAttributeValues": {":cutoff": cutoff_epoch},
        "ProjectionExpression": "PK, SK",
    }
    while True:
        resp = _table().scan(**scan_kwargs)
        items = resp.get("Items", [])
        for item in items:
            _table().delete_item(Key={"PK": item["PK"], "SK": item["SK"]})
            deleted += 1
        if "LastEvaluatedKey" not in resp:
            break
        scan_kwargs["ExclusiveStartKey"] = resp["LastEvaluatedKey"]
    return deleted


@background_middleware(logger, tracer, metrics)
def handler(event: dict[str, Any], context: LambdaContext) -> None:  # noqa: ARG001
    """Purge expired audit records from DynamoDB.

    OpenSearch index lifecycle is managed by ISM policies — no
    delete_by_query is needed here.
    """
    dynamo_retention = int(os.environ.get("AUDIT_DYNAMO_RETENTION_DAYS", "90"))

    dynamo_cutoff = datetime.utcnow() - timedelta(days=dynamo_retention)
    dynamo_cutoff_epoch = int(dynamo_cutoff.timestamp())
    dynamo_deleted = _purge_expired_dynamo_records(dynamo_cutoff_epoch)
    logger.info(
        "DynamoDB purge complete",
        extra={"deleted": dynamo_deleted, "cutoff": dynamo_cutoff.isoformat()},
    )
    metrics.add_metric(name="AuditDynamoEventsPurged", unit=MetricUnit.Count, value=dynamo_deleted)
