"""POST /connectors/<connector_id>/restore-object — copy an older object version back.

The asset service asks for it when a person restores a representation version. The
connector's Worker, on its own role, runs ``CopyObject`` from
that object version, which writes a new object version and deletes nothing; the storage
event registers the copy as the next catalog version. Offered only when the connector
can write (``uploadPermission: read_write``) to a versioned bucket; a managed root is
not a connector.

Body: ``{"key", "objectVersionId", "assetId", "representationId", "versionId"}``.
Answers 202 once the command is on the connector's queue.
"""

from __future__ import annotations

import json

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain.worker_settings import config_of
from pydantic import Field
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.models import BaseRequest

from handler import _get_sqs_client, app, logger, metrics, repository, tracer


def _setting(item: dict, declared: str, legacy: str):
    """A declared setting from the record's ``config``, else the top-level field a record
    written before connector types declared their settings carries."""
    value = config_of(item).get(declared)
    return value if value is not None else item.get(legacy)


class RestoreObjectRequest(BaseRequest):
    key: str = Field(..., min_length=1, max_length=1024)
    object_version_id: str = Field(..., min_length=1, max_length=1024)
    asset_id: str = Field(..., min_length=1)
    representation_id: str = Field(..., min_length=1)
    version_id: str = Field(..., min_length=1)


@app.post("/connectors/<connector_id>/restore-object")
@tracer.capture_method
def restore_object(connector_id: str):
    ctx = get_current_context()
    raw = app.current_event.json_body or {}
    try:
        body = RestoreObjectRequest.model_validate(raw)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if _setting(item, "uploadPermission", "upload_permission") != "read_write":
        raise MediaLakeError(
            "this connector cannot write to its bucket (uploadPermission is read_only)",
            error_code="CONNECTOR_READ_ONLY",
            status_code=422,
            details={"connectorId": connector_id},
        )
    queue_url = item.get("sqs_queue_url")
    if not queue_url or not _setting(item, "bucketName", "bucket_name"):
        raise MediaLakeError(
            "the connector has no ingestion queue to command",
            error_code="CONNECTOR_NOT_PROVISIONED",
            status_code=409,
            details={"connectorId": connector_id},
        )
    prefix = (_setting(item, "prefix", "prefix") or "").strip("/")
    if prefix and not body.key.startswith(prefix + "/") and body.key != prefix:
        raise MediaLakeError(
            "the key is outside the connector's prefix",
            error_code="LOCATION_OUTSIDE_ROOT",
            status_code=422,
            details={"connectorId": connector_id, "key": body.key},
        )

    _get_sqs_client().send_message(
        QueueUrl=queue_url,
        MessageBody=json.dumps(
            {
                "_command": "restore_version",
                "bucket": _setting(item, "bucketName", "bucket_name"),
                "key": body.key,
                "objectVersionId": body.object_version_id,
                "assetId": body.asset_id,
                "representationId": body.representation_id,
                "versionId": body.version_id,
                "requestedBy": ctx.user_id,
            }
        ),
    )
    metrics.add_metric(name="RestoreObjectRequested", unit=MetricUnit.Count, value=1)
    logger.info(
        "restore_version command queued",
        extra={
            "connector_id": connector_id,
            "key": body.key,
            "object_version_id": body.object_version_id,
            "asset_id": body.asset_id,
        },
    )
    return json_response(
        {
            "connectorId": connector_id,
            "key": body.key,
            "objectVersionId": body.object_version_id,
            "status": "queued",
        },
        status_code=202,
    )
