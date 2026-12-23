"""POST /connectors/<connector_id>/tier-object — a storage-tiering command for the Worker.

The asset service asks for it when a person (or a pipeline) moves a representation to
another storage class or retrieves offline bytes.
The connector's Worker, on its own role, does the S3 write; this service never touches
the bucket: bucket writes are made only by the connector's own Worker role.

Body: ``{"command", "key", "objectVersionId"?, "storageClass"?, "retrievalTier"?,
"days"?, "assetId", "representationId", "requestId"}`` where ``command`` is one of:

* ``restore_archived`` — ``RestoreObject`` for ``days`` at ``retrievalTier``. Writes no
  bytes, so it is allowed on a ``read_only`` connector.
* ``set_tier`` — tag the object ``medialake-tier=<storageClass>`` so the connector's
  Media Lake-managed lifecycle rule moves it. Needs ``read_write`` and the connector's
  ``tiering.enabled`` opt-in; refused ``TIERING_NOT_ENABLED`` otherwise.
* ``copy_class`` — copy the object onto itself with ``storageClass`` (restoring first
  when it is offline). Needs ``read_write``.

Answers 202 once the command is on the connector's queue.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from aws_lambda_powertools.metrics import MetricUnit
from domain.tiering import TIER_COMMANDS, tiering_settings
from domain.worker_settings import config_of
from pydantic import Field, model_validator
from shared_utilities import get_current_context, json_response
from shared_utilities.exceptions import MediaLakeError, NotFoundError
from shared_utilities.models import BaseRequest
from shared_utilities.sqs_send import send_message

from handler import _get_sqs_client, app, logger, metrics, repository, tracer


def _setting(item: dict, declared: str, legacy: str):
    """A declared setting from the record's ``config``, else the top-level field a record
    written before connector types declared their settings carries."""
    value = config_of(item).get(declared)
    return value if value is not None else item.get(legacy)


#: Commands that write bytes or tags on the bucket (need ``read_write``).
_WRITING_COMMANDS = frozenset({"set_tier", "copy_class"})


class TierObjectRequest(BaseRequest):
    command: str
    key: str = Field(..., min_length=1, max_length=1024)
    object_version_id: str | None = Field(default=None, min_length=1, max_length=1024)
    storage_class: str | None = Field(default=None, min_length=1, max_length=32)
    retrieval_tier: str | None = Field(default=None, min_length=1, max_length=16)
    days: int | None = Field(default=None, ge=1, le=365)
    asset_id: str = Field(..., min_length=1)
    representation_id: str = Field(..., min_length=1)
    request_id: str = Field(..., min_length=1, max_length=128)

    @model_validator(mode="after")
    def _shape(self) -> TierObjectRequest:
        if self.command not in TIER_COMMANDS:
            raise ValueError(f"command must be one of {sorted(TIER_COMMANDS)}")
        if self.command in _WRITING_COMMANDS and not self.storage_class:
            raise ValueError("storageClass is required for set_tier and copy_class")
        return self


@app.post("/connectors/<connector_id>/tier-object")
@tracer.capture_method
def tier_object(connector_id: str):
    ctx = get_current_context()
    raw = app.current_event.json_body or {}
    try:
        body = TierObjectRequest.model_validate(raw)
    except ValueError as exc:
        raise BadRequestError(str(exc)) from exc

    item = repository.get_connector(connector_id, ctx.tenant_id)
    if not item:
        raise NotFoundError(f"Connector {connector_id} not found")
    if (
        body.command in _WRITING_COMMANDS
        and _setting(item, "uploadPermission", "upload_permission") != "read_write"
    ):
        raise MediaLakeError(
            "this connector cannot write to its bucket (uploadPermission is read_only)",
            error_code="CONNECTOR_READ_ONLY",
            status_code=422,
            details={"connectorId": connector_id},
        )
    if body.command == "set_tier" and not tiering_settings(item).enabled:
        raise MediaLakeError(
            "this connector has not opted into Media Lake-managed lifecycle rules; "
            "enable tiering in the connector's settings",
            error_code="TIERING_NOT_ENABLED",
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

    message = {
        "_command": body.command,
        "bucket": _setting(item, "bucketName", "bucket_name"),
        "key": body.key,
        "objectVersionId": body.object_version_id,
        "storageClass": body.storage_class,
        "retrievalTier": body.retrieval_tier,
        "days": body.days,
        "assetId": body.asset_id,
        "representationId": body.representation_id,
        "requestId": body.request_id,
        "tenantId": ctx.tenant_id,
        "requestedBy": ctx.user_id,
    }
    send_message(
        queue_url,
        {k: v for k, v in message.items() if v is not None},
        tenant_id=ctx.tenant_id,
        client=_get_sqs_client(),
    )
    metrics.add_metric(name="TierObjectRequested", unit=MetricUnit.Count, value=1)
    logger.info(
        "tier-object command queued",
        extra={
            "connector_id": connector_id,
            "command": body.command,
            "key": body.key,
            "asset_id": body.asset_id,
            "request_id": body.request_id,
        },
    )
    return json_response(
        {
            "connectorId": connector_id,
            "command": body.command,
            "key": body.key,
            "requestId": body.request_id,
            "status": "queued",
        },
        status_code=202,
    )
