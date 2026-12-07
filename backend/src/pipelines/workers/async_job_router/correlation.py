"""Correlation path extraction for the AsyncJobCompletionRouter.

Extracts job_id, status, and tenant_id from EventBridge completion events
using source-specific dot-path traversal.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Callable

# Correlation paths: maps event source to the dot-path for extracting job_id
CORRELATION_PATHS: dict[str, str] = {
    "aws.mediaconvert": "detail.jobId",
    "aws.transcribe": "detail.TranscriptionJobName",
    "aws.rekognition": "detail.jobId",
    "aws.bedrock": "detail.jobId",
    "media-lake.nodes": "detail.job_id",
    # Models Service async jobs (embedding, image generation). The Models Service
    # publishes ``ModelJobCompleted`` when a job reaches a terminal state; that
    # event — not ``ModelInvoked`` — is the control signal that resumes a paused
    # execution. ``ModelInvoked`` is a billing fact emitted for synchronous calls
    # too, so routing on it would try to resume executions that were never paused.
    "media-lake.models": "detail.job_id",
    # Asset storage retrievals: the Retrieve Offline Media
    # node parks with ``external_ref=request_id``; ``ArchiveRetrievalCompleted`` resumes
    # it and ``StorageTierRequestFailed`` fails it. The events carry no status field —
    # the detail-type IS the status — so the status path reads the envelope.
    "media-lake.assets": "detail.request_id",
    # A connector's multipart upload completing/aborting (wait-for-ingest). The id is
    # the ASSET, not one job: every run paused on the asset waits on it, so the
    # router resumes all of them (FANOUT_SOURCES).
    "media-lake.connectors": "detail.asset_id",
}

#: Sources whose correlation id names a SUBJECT many waiters share rather than one
#: job. A waiter registers ``job_id = "{correlation id}#{its own suffix}"`` (unique per
#: run and step, since pending_jobs holds one row per job id) and the router resumes
#: every row under that prefix. No completion buffer: a waiter that registers after
#: the event checks the subject's state itself (wait-for-ingest does).
FANOUT_SOURCES: frozenset[str] = frozenset({"media-lake.connectors"})

# Status paths: maps event source to the dot-path for extracting job status
STATUS_PATHS: dict[str, str] = {
    "aws.mediaconvert": "detail.status",
    "aws.transcribe": "detail.TranscriptionJobStatus",
    "aws.rekognition": "detail.status",
    "aws.bedrock": "detail.status",
    "media-lake.nodes": "detail.status",
    "media-lake.models": "detail.status",
    "media-lake.assets": "detail-type",
    "media-lake.connectors": "detail.ingest_status",
}

# Success values: maps event source to the set of status values indicating success
SUCCESS_VALUES: dict[str, set[str]] = {
    "aws.mediaconvert": {"COMPLETE"},
    "aws.transcribe": {"COMPLETED"},
    "aws.rekognition": {"SUCCEEDED"},
    "aws.bedrock": {"COMPLETED", "SUCCEEDED"},
    "media-lake.nodes": {"completed", "success", "COMPLETED", "SUCCESS"},
    "media-lake.models": {"completed", "succeeded", "COMPLETED", "SUCCEEDED"},
    "media-lake.assets": {"ArchiveRetrievalCompleted"},
    "media-lake.connectors": {"completed"},
}

# Failure values: maps event source to the set of status values indicating failure
FAILURE_VALUES: dict[str, set[str]] = {
    "aws.mediaconvert": {"ERROR", "CANCELED"},
    "aws.transcribe": {"FAILED"},
    "aws.rekognition": {"FAILED"},
    "aws.bedrock": {"FAILED", "ERROR"},
    # ABORTED/TIMED_OUT are distinct child-terminal states: an
    # aborted child propagates to the parent as an aborted-child failure —
    # never dropped as a "progress" event, never a generic timeout.
    "media-lake.nodes": {
        "failed",
        "error",
        "FAILED",
        "ERROR",
        "aborted",
        "ABORTED",
        "timed_out",
        "TIMED_OUT",
    },
    "media-lake.models": {"failed", "error", "FAILED", "ERROR"},
    "media-lake.assets": {"StorageTierRequestFailed"},
    "media-lake.connectors": {"aborted"},
}

# Tenant paths: maps event source to the dot-path for extracting tenant_id
#
# Not every provider echoes caller metadata on its completion event. Where the
# event carries no tenant at all, the source appears in TENANT_PARSERS below
# instead of here — see aws.transcribe.
TENANT_PATHS: dict[str, str] = {
    "aws.mediaconvert": "detail.userMetadata.tenant_id",
    "aws.rekognition": "detail.userMetadata.tenant_id",
    "aws.bedrock": "detail.userMetadata.tenant_id",
    "media-lake.nodes": "detail.tenant_id",
    "media-lake.models": "detail.tenant_id",
    "media-lake.assets": "detail.tenant_id",
    "media-lake.connectors": "detail.tenant_id",
}

# ── Tenant recovery for sources that carry no tenant on the event ──────
#
# A ``Transcribe Job State Change`` event's detail is only
# ``{TranscriptionJobName, TranscriptionJobStatus}`` plus ``FailureReason`` on
# failure. There is no ``userMetadata``, ``StartTranscriptionJob`` has no
# UserMetadata parameter, and resource tags are not echoed either — so unlike
# MediaConvert, the job NAME is the only correlation channel Transcribe offers.
# The Models Service therefore encodes the tenant into the name it generates
# (``backend/src/models/infra/transcribe-jobs.ts``), and this parser recovers it.
#
# The two must stay in step. If the name grammar changes on one side only, every
# completion event is dropped here and each execution hangs until the stale-job
# sweeper fails it at its deadline — a slow, silent failure.

_TRANSCRIBE_JOB_NAME_PREFIX = "mltx"
_TRANSCRIBE_JOB_UUID_RE = re.compile(r"^[0-9a-f]{32}$")


def _b64url_encode_nopad(value: str) -> str:
    """base64url without padding — the encoding used in a job name."""
    return base64.urlsafe_b64encode(value.encode("utf-8")).decode("ascii").rstrip("=")


def parse_tenant_from_transcribe_job_name(job_name: str) -> str | None:
    """Recover the tenant id encoded in a Media Lake Transcribe job name.

    The name is ``mltx.{base64url(tenant_id)}.{uuid4-hex}``. ``.`` is the
    separator precisely because it cannot appear in base64url, so the split is
    unambiguous.

    Returns None for any name this platform did not create. That matters: the
    EventBridge rule matches every ``aws.transcribe`` event in the account,
    including jobs started by something else entirely, and those must be ignored
    rather than misattributed to a tenant.
    """
    if not job_name:
        return None
    parts = job_name.split(".")
    if len(parts) != 3:
        return None
    prefix, encoded, uuid_part = parts
    if prefix != _TRANSCRIBE_JOB_NAME_PREFIX:
        return None
    if not _TRANSCRIBE_JOB_UUID_RE.match(uuid_part):
        return None
    if not re.fullmatch(r"[A-Za-z0-9_-]+", encoded):
        return None
    try:
        padded = encoded + "=" * (-len(encoded) % 4)
        tenant_id = base64.urlsafe_b64decode(padded.encode("ascii")).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return None
    # base64 decoding is lenient; require a clean round-trip so a name that only
    # resembles ours is rejected rather than yielding a mangled tenant id.
    if not tenant_id or _b64url_encode_nopad(tenant_id) != encoded:
        return None
    return tenant_id


def _tenant_from_transcribe_event(event: dict) -> str | None:
    job_name = _extract_nested(event, CORRELATION_PATHS["aws.transcribe"])
    if not job_name:
        return None
    return parse_tenant_from_transcribe_job_name(job_name)


# Sources whose tenant must be derived rather than read from a path.
TENANT_PARSERS: dict[str, Callable[[dict], str | None]] = {
    "aws.transcribe": _tenant_from_transcribe_event,
}


def _extract_nested(data: dict, dot_path: str) -> str | None:
    """Extract a value from a nested dict using dot-path notation.

    Args:
        data: The dict to traverse.
        dot_path: A dot-separated path like "detail.userMetadata.tenant_id".

    Returns:
        The extracted value as a string, or None if not found.
    """
    current = data
    for key in dot_path.split("."):
        if not isinstance(current, dict):
            return None
        current = current.get(key)
        if current is None:
            return None
    return str(current)


def extract_job_id(event: dict) -> str | None:
    """Extract job_id from an EventBridge event using source-specific correlation path.

    Args:
        event: The full EventBridge event dict containing 'source' and 'detail'.

    Returns:
        The extracted job_id as a string, or None if the source is unsupported
        or the path cannot be resolved.
    """
    source = event.get("source")
    if not source or source not in CORRELATION_PATHS:
        return None
    return _extract_nested(event, CORRELATION_PATHS[source])


def extract_status(event: dict) -> str | None:
    """Extract status from an EventBridge event using source-specific status path.

    Args:
        event: The full EventBridge event dict containing 'source' and 'detail'.

    Returns:
        The extracted status as a string, or None if the source is unsupported
        or the path cannot be resolved.
    """
    source = event.get("source")
    if not source or source not in STATUS_PATHS:
        return None
    return _extract_nested(event, STATUS_PATHS[source])


def extract_tenant_id(event: dict) -> str | None:
    """Extract tenant_id from an EventBridge event.

    Most sources echo the tenant in the event body, so a dot-path read suffices.
    A source in TENANT_PARSERS carries no tenant on the event at all and must
    derive it — see the aws.transcribe note above for why that is unavoidable.

    Args:
        event: The full EventBridge event dict containing 'source' and 'detail'.

    Returns:
        The extracted tenant_id as a string, or None if the source is unsupported
        or the tenant cannot be recovered.
    """
    source = event.get("source")
    if not source:
        return None
    parser = TENANT_PARSERS.get(source)
    if parser is not None:
        return parser(event)
    if source not in TENANT_PATHS:
        return None
    return _extract_nested(event, TENANT_PATHS[source])


def is_success(event_source: str, status: str) -> bool:
    """Check if a status value indicates success for the given event source.

    Args:
        event_source: The EventBridge source (e.g., "aws.mediaconvert").
        status: The status value extracted from the event.

    Returns:
        True if the status indicates success, False otherwise.
    """
    success_set = SUCCESS_VALUES.get(event_source)
    if not success_set:
        return False
    return status in success_set


def is_failure(event_source: str, status: str) -> bool:
    """Check if a status value indicates failure for the given event source.

    Args:
        event_source: The EventBridge source (e.g., "aws.mediaconvert").
        status: The status value extracted from the event.

    Returns:
        True if the status indicates failure, False otherwise.
    """
    failure_set = FAILURE_VALUES.get(event_source)
    if not failure_set:
        return False
    return status in failure_set
