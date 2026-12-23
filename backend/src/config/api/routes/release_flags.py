"""Release flag routes.

* ``POST /config/ofrep/v1/evaluate/flags``: OFREP bulk evaluation. Any signed-in user or
  service. The answer is the same for every caller and holds no tenant data, so the edge
  permission is ``None`` and nothing here reads the caller. The body is RAW OFREP (no
  ``{data, meta}`` envelope) because the official OFREP provider parses it.
* ``GET /config/release-flags``: the admin list. Platform operators only.
* ``PATCH /config/release-flags``: the admin write. Platform operators only.

The admin routes have no edge permission either: their real gate is
``_require_platform_admin`` (``platform.config:update``), the one ``PATCH /config/system``
uses. A tenant admin's ``*:*`` does not pass it.

Where the values live: the ``release_flags`` map of the ``default`` tenant's system settings
row. Only flags an admin has set are stored. The catalog is
``contracts/release-flags/flags.json``, mirrored by ``shared_utilities.release_flags``.
"""

import json
import os

from handler import app, tracer
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from aws_lambda_powertools.metrics import MetricUnit, Metrics
from domain.events import ReleaseFlagChanged
from models import UpdateReleaseFlagsRequest
from repository import ConfigRepository
from routes.system_settings import _require_platform_admin
from shared_utilities import json_response, parse_request_body, release_flags
from shared_utilities.events import publish_event
from shared_utilities.exceptions import (
    DependencyUnavailableError,
    RollbackFailedError,
    ValidationError,
)

logger = Logger(child=True)
metrics = Metrics()

#: How many times the record of one flip is offered to the event bus before the flip is undone.
_RECORD_ATTEMPTS = 2

TABLE_NAME = os.environ.get("CONFIG_TABLE_NAME", "")
repository = ConfigRepository(TABLE_NAME)

#: Release flags are the same for every tenant, so they live on the ``default`` tenant's row.
TENANT_ID = "default"

_SOURCE_STORED = "stored"
_SOURCE_DEFAULT = "default"


def _matches(if_none_match: str | None, etag: str) -> bool:
    """Whether an ``If-None-Match`` header value names ``etag`` (weak, listed or ``*``)."""
    if not if_none_match:
        return False
    for candidate in if_none_match.split(","):
        candidate = candidate.strip()
        if candidate == "*":
            return True
        if candidate.startswith("W/"):
            candidate = candidate[2:]
        if candidate == etag:
            return True
    return False


@app.post("/config/ofrep/v1/evaluate/flags")
@tracer.capture_method
def evaluate_release_flags():
    """OFREP bulk evaluation. The request context is ignored."""
    metrics.add_metric(name="EvaluateReleaseFlags", unit=MetricUnit.Count, value=1)
    flags = release_flags.resolve_flags(repository.read_release_flags(TENANT_ID))
    etag = release_flags.etag_for(flags)
    headers = {"ETag": etag, "Cache-Control": "no-store"}
    header = app.current_event.get_header_value("If-None-Match", case_sensitive=False)
    if _matches(header, etag):
        return Response(
            status_code=304, content_type=content_types.APPLICATION_JSON, headers=headers, body=""
        )
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        headers=headers,
        body=json.dumps(release_flags.ofrep_body(flags)),
    )


def _effective_flags() -> list[dict]:
    """Every catalog flag with its effective value, read fresh from storage."""
    return release_flags.resolve_flags(repository.read_release_flags(TENANT_ID))


@app.get("/config/release-flags")
@tracer.capture_method
def list_release_flags():
    """Every release flag with its effective value. Platform operators only."""
    metrics.add_metric(name="ListReleaseFlags", unit=MetricUnit.Count, value=1)
    _require_platform_admin()
    return json_response({"flags": _effective_flags()}, convert_case=False)


@app.patch("/config/release-flags")
@tracer.capture_method
def update_release_flags():
    """Set (``true``/``false``) or reset (``null``) release flags. Platform operators only.

    A key outside the catalog is a 400 and nothing is written. One ``ReleaseFlagChanged``
    event is published per key whose effective value or stored state changed. That event is
    the record of the flip (the audit service indexes it). A flip whose event the bus does
    not take is put back and the request answers 503, so no flip is left unrecorded.
    """
    metrics.add_metric(name="UpdateReleaseFlags", unit=MetricUnit.Count, value=1)
    ctx = _require_platform_admin()
    request = parse_request_body(app, UpdateReleaseFlagsRequest)

    known = {flag.key for flag in release_flags.RELEASE_FLAGS}
    unknown = sorted(set(request.flags) - known)
    if unknown:
        raise ValidationError(f"Unknown release flag: {', '.join(unknown)}", field="flags")

    actor = getattr(ctx, "user_id", None) or getattr(ctx, "username", None) or ""
    previous = repository.update_release_flags(TENANT_ID, dict(request.flags), actor=actor or None)
    defaults = {flag.key: flag.default for flag in release_flags.RELEASE_FLAGS}

    unrecorded: list[str] = []
    for key, new_stored in request.flags.items():
        old_stored = previous.get(key)
        old_stored = old_stored if isinstance(old_stored, bool) else None
        old_source = _SOURCE_STORED if old_stored is not None else _SOURCE_DEFAULT
        new_source = _SOURCE_STORED if new_stored is not None else _SOURCE_DEFAULT
        old_value = defaults[key] if old_stored is None else old_stored
        new_value = defaults[key] if new_stored is None else new_stored
        if (old_value, old_source) == (new_value, new_source):
            continue
        change = {
            "key": key,
            "old_value": old_value,
            "new_value": new_value,
            "old_source": old_source,
            "new_source": new_source,
            "actor": actor,
        }
        if not _record(change):
            unrecorded.append(key)

    if unrecorded:
        _undo(unrecorded, previous, actor)

    _remove_values_of_flags_that_left_the_catalog(previous, known)
    return json_response({"flags": _effective_flags()}, convert_case=False)


def _record(change: dict) -> bool:
    """Publish the record of one flip. ``True`` only when the bus took it.

    ``publish_event`` answers ``None`` when the bus did not take the event (it does not
    raise for that), so its answer is read, not only its exceptions. One more try covers a
    passing fault.
    """
    for attempt in range(1, _RECORD_ATTEMPTS + 1):
        try:
            if publish_event(ReleaseFlagChanged(tenant_id=TENANT_ID, **change)):
                return True
            logger.error(
                "ReleaseFlagChanged was not accepted by the event bus",
                extra={"flag": change["key"], "attempt": attempt},
            )
        except Exception:
            logger.exception(
                "Failed to publish ReleaseFlagChanged",
                extra={"flag": change["key"], "attempt": attempt},
            )
    return False


def _undo(keys: list[str], previous: dict, actor: str) -> None:
    """Put ``keys`` back to what they were before this request, then refuse the request.

    A flip with no record is worse than no flip: nobody could say who turned a feature on.
    Flags whose record was published stay changed. Always raises: 503 when the flags are
    back as they were, 500 when the undo itself failed and they are changed but unrecorded.
    """
    names = ", ".join(keys)
    before = {key: (previous[key] if isinstance(previous.get(key), bool) else None) for key in keys}
    try:
        repository.update_release_flags(TENANT_ID, before, actor=actor or None)
    except Exception as exc:
        logger.exception(
            "Release flags changed with no record, and the undo failed", extra={"flags": keys}
        )
        raise RollbackFailedError(
            f"Release flags changed but the change was not recorded: {names}", str(exc)
        ) from exc
    logger.error("Release flag change undone because it could not be recorded: %s", names)
    raise DependencyUnavailableError(
        "event bus",
        f"Not saved, because the change could not be recorded: {names}. Try again.",
    )


def _remove_values_of_flags_that_left_the_catalog(previous: dict, known: set[str]) -> None:
    """Drop stored values whose flag is no longer in the catalog. Never fails the request.

    A flag leaves the catalog when its feature is released. Its stored value is never read
    again, but it would apply at once if the key were ever reused. ``previous`` is the map
    as the write found it, so the usual request, with nothing to drop, costs no extra call.
    """
    gone = sorted(key for key in previous if key not in known)
    if not gone:
        return
    try:
        repository.update_release_flags(TENANT_ID, dict.fromkeys(gone))
        logger.info("Removed stored values of release flags that left the catalog: %s", gone)
    except Exception:
        logger.warning("Could not remove stored values of retired release flags", exc_info=True)
