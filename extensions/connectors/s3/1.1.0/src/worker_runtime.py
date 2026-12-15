"""Worker configuration, AWS clients and per-record context shared by every job.

Everything here is read from the environment once, at import. Other modules read the
settings as ``worker_runtime.NAME`` so one reassignment (a test, or a reload) is seen by all."""

import contextvars
import json
import os
from typing import Any

import boto3
from aws_lambda_powertools import Logger, Metrics, Tracer

logger = Logger()


tracer = Tracer()


metrics = Metrics()


CONNECTOR_ID = os.environ.get("CONNECTOR_ID", "")


TENANT_ID = os.environ.get("TENANT_ID", "")


DEPLOYED_VERSION = os.environ.get("DEPLOYED_VERSION", "1.1.0")


# Connector-scoped metric identity. Every metric this Worker emits carries its
# deploy-time connector + tenant as default dimensions (under the MediaLake/Connectors
# namespace set via POWERTOOLS_METRICS_NAMESPACE by the provisioner), so metrics are
# structurally addressable per connector rather than swept from an unscoped account-wide
# search. Guarded on non-empty so local/test invocations (no env) keep the bare namespace
# and CloudWatch never sees an empty dimension value.
if CONNECTOR_ID and TENANT_ID:
    metrics.set_default_dimensions(ConnectorId=CONNECTOR_ID, TenantId=TENANT_ID)


ASSET_SERVICE_URL = os.environ.get("ASSET_SERVICE_URL", "")


EVENT_BUS_NAME = os.environ["EVENT_BUS_NAME"]


# Client timeout (seconds) for synchronous Asset Service calls. This MUST be larger
# than API Gateway's integration timeout (hard max 29s) so the connector waits for and
# observes the REAL response (2xx / 4xx / 5xx) instead of tripping its own read timeout
# first and misreporting a slow-but-alive Asset Service as "unavailable". The ingest
# Lambda's own function timeout is 300s and the SQS visibility timeout is 6x that, so a
# 30s default leaves ample headroom. Override via the ASSET_SERVICE_TIMEOUT env var.
ASSET_SERVICE_TIMEOUT = int(os.environ.get("ASSET_SERVICE_TIMEOUT", "30"))


def _load_connector_config() -> dict[str, Any] | None:
    """The connector's validated settings, or None when ``CONNECTOR_CONFIG`` is unusable.

    None is not "no settings": the connectors service always sets the variable, so its
    absence is a misconfiguration and ``handler()`` refuses the batch rather than
    ingesting everything with no key filter.
    """
    raw = os.environ.get("CONNECTOR_CONFIG", "")
    if not raw:
        return None
    try:
        value = json.loads(raw)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) else None


CONNECTOR_CONFIG = _load_connector_config()


# The connector's effective version retention,
# computed by the Connectors API and pushed here. Sent with every registration so the
# Asset Service prunes history to it. Absent: the Asset Service's deploy default.
try:
    VERSION_RETENTION = json.loads(os.environ.get("VERSION_RETENTION", "{}")) or None
except (json.JSONDecodeError, TypeError):
    VERSION_RETENTION = None


_s3_client = None


_events_client = None


def _get_s3_client() -> Any:
    global _s3_client  # noqa: PLW0603
    if _s3_client is None:
        _s3_client = boto3.client("s3")
    return _s3_client


def _get_events_client() -> Any:
    global _events_client  # noqa: PLW0603
    if _events_client is None:
        _events_client = boto3.client("events")
    return _events_client


#: EventsV2 bus ARN, injected by the connector provisioner where the Region runs
#: EventsV2. When set, connector events go there instead of the classic bus.
EVENT_BUS_ARN = os.environ.get("EVENT_BUS_ARN", "")


#: Identity of the S3 event being handled (bucket, key, version id, sequencer), set by
#: ``route_event`` for the duration of one record. ``_publish_connector_event`` derives
#: each published event's EventsV2 ``DeduplicationId`` from it, so an SQS redelivery of
#: the same S3 event publishes ``DEDUPLICATED`` instead of starting every matching
#: pipeline a second time. ``None`` when the event
#: carries neither a version id nor a sequencer: then two distinct events could look
#: alike, and no deduplication id is better than a wrong one.
_current_s3_identity: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "current_s3_identity", default=None
)


#: Older S3 versions of the object being handled, from a sync history import (the
#: relay's ``_history``, oldest first). Sent with the registration and applied by the
#: Asset Service only when it mints the asset.
_current_history: contextvars.ContextVar[list | None] = contextvars.ContextVar(
    "current_history", default=None
)


#: The SQS message being handled and the queue it came from, so a version the Asset
#: Service holds (``hash_pending``) can be sent back here once its checksum is known.
_current_message: contextvars.ContextVar[tuple[dict, str] | None] = contextvars.ContextVar(
    "current_message", default=None
)


#: The CRC64NVME the checksum worker computed for a held version (``_checksum`` on the
#: returned message). ``{"unavailable": True}`` when it could not compute one, so the
#: event is registered rather than held again.
_current_replay_checksum: contextvars.ContextVar[dict | None] = contextvars.ContextVar(
    "current_replay_checksum", default=None
)


def _s3_event_identity(bucket: str, obj: Any) -> str | None:
    version_id = getattr(obj, "versionId", None)
    sequencer = getattr(obj, "sequencer", None)
    if not version_id and not sequencer:
        return None
    return f"{bucket}|{obj.key}|{version_id or ''}|{sequencer or ''}"


_sqs_client = None


def _get_sqs_client() -> Any:
    global _sqs_client  # noqa: PLW0603
    if _sqs_client is None:
        _sqs_client = boto3.client("sqs")
    return _sqs_client
