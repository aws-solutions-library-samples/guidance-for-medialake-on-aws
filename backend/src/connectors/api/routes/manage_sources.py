"""The sources a connector watches, and the generic read of a source's media.

A connector whose version declares the ``sources`` capability watches a set of sources
(:mod:`domain.sources`). These routes manage that set and dispatch the source actions to
the connector's own worker (:mod:`infra.worker_dispatch`), which knows the remote system:

* ``GET /connectors/{id}/sources`` — the watched sources, each with the worker's last
  observation (``assetId``, ``liveness``, ``head``, ``observedAt``, ``error``);
* ``PUT /connectors/{id}/sources/{sourceRef}`` — watch one (body ``{label?, config?}``;
  ``config`` is the source's settings, validated against the declaration's
  ``source_parameters`` with defaults applied), then ask
  the worker to ``observe`` it asynchronously (the next tick observes it anyway);
* ``DELETE /connectors/{id}/sources/{sourceRef}`` — stop watching; the asset is kept,
  and so is the worker's state row (see :meth:`ConnectorRepository.unwatch_source`);
  the worker is asked (asynchronously) to ``release`` it: complete the asset's timeline
  at the last reported head;
* ``GET /connectors/{id}/sources/available`` — ``list_available_sources`` on the worker
  (``q`` → ``query``, ``cursor``, ``limit`` 1–100, default 50, and ``parent`` for a type that
  lists a tree, such as the folders inside one Box folder);
* ``POST /connectors/{id}/sources/{sourceRef}/read`` — ``read_range`` on the worker;
  service callers holding ``connectors.sources:read-range`` only (the media service); a
  watched source, or an unwatched one whose asset this connector holds;
* ``PUT /connectors/{id}/sources/{sourceRef}/scope`` — the scope a complete renditions
  snapshot read (``{source_ids, flow_ids, playing_external_id, playing_flow_ids}``,
  live-source), stored on the source's ``SOURCESTATE#`` row for
  the worker's translator and poller; service callers holding
  ``connectors.source-scope:write`` only (the ``live-source-node`` identity of the TAMS
  pipelines' nodes), for a watched source of this tenant's connector;
* ``POST /connectors/{id}/sources/{sourceRef}/republish`` — "Process again from"
  (``{since}``): the worker publishes one ``TamsFlowSegmentsAdded`` with
  the stored head and ``reprocess_from``; ``connectors:update``, for a connector whose
  version declares ``publish_events``.

Every route refuses a connector whose capabilities lack ``sources`` (409
``CAPABILITY_NOT_DECLARED``); the read also requires ``read_range``. A worker's refusal
passes through with its own status and code.
"""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote

from aws_lambda_powertools.metrics import MetricUnit
from domain import box_watch
from domain.declaration import ConfigInvalid
from domain.sources import (
    MAX_LABEL_LENGTH,
    MAX_SOURCE_REF_LENGTH,
    WATCHING,
    SourceRefInvalid,
    normalize_source_ref,
    source_wire,
)
from infra.worker_dispatch import WorkerCallFailed, invoke_worker
from shared_utilities import (
    error_response,
    get_current_context,
    json_response,
    no_content_response,
)
from shared_utilities.exceptions import NotFoundError
from shared_utilities.tams import TOPOLOGY_MAX_FLOWS, TOPOLOGY_MAX_SOURCES

from handler import (
    app,
    declaration_for,
    logger,
    metrics,
    repository,
    tracer,
)
from provisioning_guard import refuse_while_provisioning

#: The service capability the read route requires (granted to ``media-service`` only).
READ_RANGE_PERMISSION = "connectors.sources:read-range"
#: The service capability the scope route requires (granted to ``live-source-node`` only).
SOURCE_SCOPE_PERMISSION = "connectors.source-scope:write"
#: A store id in a scope report: a TAMS UUID.
_TAMS_ID = re.compile(r"^[0-9a-fA-F]{8}-([0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}$")
#: A media position in nanoseconds, as a decimal string.
_NS = re.compile(r"^(0|[1-9][0-9]{0,24})$")
SCOPE_FIELDS = ("source_ids", "flow_ids", "playing_external_id", "playing_flow_ids")
#: At most this many playing flows: the video carrier and the first audio carrier.
MAX_PLAYING_FLOWS = 2

DEFAULT_AVAILABLE_LIMIT = 50
MAX_AVAILABLE_LIMIT = 100
MAX_QUERY_LENGTH = 256
MAX_CURSOR_LENGTH = 4096
WINDOW_KINDS = ("live", "range")


def _invalid(message: str, field: str | None = None):
    return error_response(400, "VALIDATION_ERROR", message, field=field)


def _refused(failure: WorkerCallFailed):
    return error_response(failure.status, failure.code, failure.message)


def _connector(
    connector_id: str, *capabilities: str, guard: bool = True
) -> tuple[dict | None, Any]:
    """``(item, None)`` for this tenant's connector declaring every capability, else
    ``(None, <error response>)``. A missing or deleted connector is a 404."""
    item = repository.get_connector(connector_id, get_current_context().tenant_id)
    if not item or item.get("status") == "deleted":
        raise NotFoundError(f"Connector {connector_id} not found")
    if guard and (blocked := refuse_while_provisioning(item)) is not None:
        return None, blocked
    declaration = declaration_for(item)
    for capability in ("sources", *capabilities):
        if not declaration.supports(capability):
            return None, error_response(
                409,
                "CAPABILITY_NOT_DECLARED",
                f"Connector {connector_id} runs {item.get('deployed_version') or 'a version'} "
                f"that does not declare {capability!r}",
            )
    return item, None


def _source_ref(raw: str) -> str:
    return normalize_source_ref(unquote(raw or ""))


def _body() -> dict | None:
    """The JSON object body, ``{}`` when empty, None when it is not an object."""
    raw = app.current_event.body
    if raw in (None, ""):
        return {}
    try:
        body = app.current_event.json_body
    except Exception:  # noqa: BLE001 — malformed JSON is a 400, not a 500
        return None
    return body if isinstance(body, dict) else None


@app.get("/connectors/<connector_id>/sources")
@tracer.capture_method
def list_sources(connector_id: str):
    """The connector's watched sources, each merged with its state row."""
    metrics.add_metric(name="ListConnectorSources", unit=MetricUnit.Count, value=1)
    item, refused = _connector(connector_id, guard=False)
    if refused is not None:
        return refused
    now = datetime.now(UTC)
    rows = repository.list_sources(item["tenant_id"], connector_id)
    items = [source_wire(source, state, now=now) for source, state in rows]
    return json_response({"items": items}, convert_case=False)


@app.get("/connectors/<connector_id>/sources/available")
@tracer.capture_method
def list_available_sources(connector_id: str):
    """What the remote system offers to watch, from the connector's worker."""
    metrics.add_metric(name="ListAvailableSources", unit=MetricUnit.Count, value=1)
    event = app.current_event
    query = (event.get_query_string_value("q") or "").strip()
    cursor = event.get_query_string_value("cursor") or ""
    raw_limit = event.get_query_string_value("limit")
    parent = (event.get_query_string_value("parent") or "").strip()
    if len(parent) > MAX_SOURCE_REF_LENGTH:
        return _invalid(f"parent is at most {MAX_SOURCE_REF_LENGTH} characters", "parent")
    if len(query) > MAX_QUERY_LENGTH:
        return _invalid(f"q is at most {MAX_QUERY_LENGTH} characters", "q")
    if len(cursor) > MAX_CURSOR_LENGTH:
        return _invalid("cursor is too long", "cursor")
    limit = DEFAULT_AVAILABLE_LIMIT
    if raw_limit not in (None, ""):
        try:
            limit = int(raw_limit)
        except ValueError:
            return _invalid("limit must be an integer", "limit")
        if not 1 <= limit <= MAX_AVAILABLE_LIMIT:
            return _invalid(f"limit must be between 1 and {MAX_AVAILABLE_LIMIT}", "limit")

    item, refused = _connector(connector_id)
    if refused is not None:
        return refused
    payload: dict[str, Any] = {"limit": limit}
    if query:
        payload["query"] = query
    if cursor:
        payload["cursor"] = cursor
    if parent:
        # A tree picker (a type declaring ``browse``): the entries inside one parent.
        payload["parent"] = parent
    try:
        result = invoke_worker(item, "list_available_sources", payload)
    except WorkerCallFailed as failure:
        return _refused(failure)
    if not isinstance(result, dict) or not isinstance(result.get("items"), list):
        return error_response(
            502, "WORKER_RESPONSE_INVALID", "The connector's worker listed no items"
        )
    items = []
    for entry in result["items"]:
        if not isinstance(entry, dict) or not isinstance(entry.get("sourceRef"), str):
            continue
        # The same lower-case ref the watched list serves, so a client can match them.
        items.append({**entry, "sourceRef": entry["sourceRef"].strip().lower()})
    next_cursor = result.get("nextCursor")
    return json_response(
        {"items": items, "nextCursor": next_cursor if isinstance(next_cursor, str) else None},
        convert_case=False,
    )


def _refuse_box_folder(item: dict, ref: str):
    """The Box rules for a folder to watch (:mod:`domain.box_watch`), or ``None``.

    Fails closed: the folder's position in Box comes from the connector's worker, and a
    folder that cannot be placed is not watched, because the overlap rule could not be
    kept.
    """
    try:
        answer = invoke_worker(item, "check_watchable", {"sourceRef": ref})
    except WorkerCallFailed as failure:
        return _refused(failure)
    ancestors = (answer or {}).get("ancestors") if isinstance(answer, dict) else None
    if not isinstance(ancestors, list):
        return error_response(
            502, "WORKER_RESPONSE_INVALID", "The connector's worker did not place the folder"
        )
    integration = (item.get("config") or {}).get("integrationId")
    tenant_id = item["tenant_id"]
    watched: list[box_watch.BoxFolder] = []
    token = None
    while True:
        peers, token = repository.list_connectors(
            tenant_id=tenant_id, connector_type="box", limit=200, next_token=token
        )
        for peer in peers:
            if peer.get("status") == "deleted":
                continue
            if (peer.get("config") or {}).get("integrationId") != integration:
                continue
            watched += box_watch.folders_of(
                peer["connector_id"], repository.list_sources(tenant_id, peer["connector_id"])
            )
        if not token:
            break
    try:
        box_watch.check_watch(
            connector_id=item["connector_id"],
            ref=ref,
            ancestors=[str(a) for a in ancestors],
            watched=watched,
        )
    except box_watch.WatchRefused as refusal:
        return error_response(409, refusal.code, refusal.message)
    return None


@app.put("/connectors/<connector_id>/sources/<source_ref>")
@tracer.capture_method
def watch_source(connector_id: str, source_ref: str):
    """Watch a source (idempotent), then ask the worker to observe it now."""
    metrics.add_metric(name="WatchConnectorSource", unit=MetricUnit.Count, value=1)
    try:
        ref = _source_ref(source_ref)
    except SourceRefInvalid as exc:
        return _invalid(str(exc), "sourceRef")
    body = _body()
    if body is None:
        return _invalid("The body must be a JSON object")
    unknown = sorted(set(body) - {"label", "config"})
    if unknown:
        return _invalid(f"Unknown field(s): {', '.join(unknown)}", unknown[0])
    label = body.get("label")
    if label is not None:
        if not isinstance(label, str):
            return _invalid("label must be a string", "label")
        label = label.strip() or None
        if label is not None and len(label) > MAX_LABEL_LENGTH:
            return _invalid(f"label is at most {MAX_LABEL_LENGTH} characters", "label")

    item, refused = _connector(connector_id)
    if refused is not None:
        return refused
    # The source's settings: what the declaration's source_parameters say, with defaults.
    # A watch without a config keeps the stored one (or applies the defaults the first
    # time), so re-watching a source never silently resets how it is divided.
    config: dict | None = None
    if "config" in body or repository.get_source(item["tenant_id"], connector_id, ref) is None:
        raw = body.get("config")
        if raw is not None and not isinstance(raw, dict):
            return _invalid("config must be an object", "config")
        try:
            config = declaration_for(item).validate_source_config(raw or {})
        except ConfigInvalid as exc:
            return error_response(
                400,
                "INVALID_CONFIG",
                "The source's settings are invalid",
                details=[{"field": e["path"], "message": e["message"]} for e in exc.errors],
            )
    ctx = get_current_context()
    declared = declaration_for(item)
    if item.get("connector_type") == "box":
        refused = _refuse_box_folder(item, ref)
        if refused is not None:
            return refused
    if declared.supports("create_derived_asset_sources") or declared.supports("publish_events"):
        # A connector whose derived assets get their own sources in the store (written by
        # the worker, or by the TAMS pipelines for a version that publishes its events)
        # must not be asked to watch one of its own deployment's: that source already IS
        # an asset here. The worker knows (the source's tags); it answers 409 for such a
        # source. Only that refusal stops the watch — when the worker cannot be asked,
        # ``observe`` makes the same check before it registers anything.
        try:
            invoke_worker(item, "check_watchable", {"sourceRef": ref})
        except WorkerCallFailed as failure:
            if failure.status == 409:
                return _refused(failure)
            logger.warning(
                "Watch check not answered; observe checks the source",
                extra={"connector_id": connector_id, "source_ref": ref, "code": failure.code},
            )
    row = repository.watch_source(
        item["tenant_id"],
        connector_id,
        ref,
        label=label,
        config=config,
        added_by=ctx.user_id or "",
    )
    # The row is written first: the worker observes only a source whose row says
    # "watching". A failed nudge is not a failed watch — the next tick observes it.
    try:
        invoke_worker(item, "observe", {"sourceRef": ref}, asynchronous=True)
    except WorkerCallFailed as failure:
        logger.warning(
            "Observe not dispatched; the next tick observes the source",
            extra={"connector_id": connector_id, "source_ref": ref, "code": failure.code},
        )
    logger.info("Source watched", extra={"connector_id": connector_id, "source_ref": ref})
    return json_response(source_wire(row, None, now=datetime.now(UTC)), convert_case=False)


@app.delete("/connectors/<connector_id>/sources/<source_ref>")
@tracer.capture_method
def unwatch_source(connector_id: str, source_ref: str):
    """Stop watching a source. Idempotent; its asset is kept, completed at its last head."""
    metrics.add_metric(name="UnwatchConnectorSource", unit=MetricUnit.Count, value=1)
    try:
        ref = _source_ref(source_ref)
    except SourceRefInvalid as exc:
        return _invalid(str(exc), "sourceRef")
    item, refused = _connector(connector_id)
    if refused is not None:
        return refused
    removed = repository.unwatch_source(item["tenant_id"], connector_id, ref)
    # Nothing observes an unwatched source, so its worker ends the asset's timeline at
    # the last reported head (`release`); otherwise it would read as live, then
    # stalled, forever. A failed nudge leaves the timeline open: unwatching itself
    # already happened and is not undone.
    if removed:
        try:
            invoke_worker(item, "release", {"sourceRef": ref}, asynchronous=True)
        except WorkerCallFailed as failure:
            logger.warning(
                "Release not dispatched; the source's asset stays open",
                extra={"connector_id": connector_id, "source_ref": ref, "code": failure.code},
            )
    logger.info(
        "Source unwatched",
        extra={"connector_id": connector_id, "source_ref": ref, "was_watched": removed},
    )
    return no_content_response()


def _read_request(body: dict) -> dict | str:
    """The worker payload for a read, or the reason the body is refused."""
    unknown = sorted(set(body) - {"window", "tracks"})
    if unknown:
        return f"Unknown field(s): {', '.join(unknown)}"
    window = body.get("window")
    if not isinstance(window, dict) or window.get("kind") not in WINDOW_KINDS:
        return "window must be an object whose kind is 'live' or 'range'"
    payload: dict[str, Any] = {"window": window}
    if "tracks" in body and body["tracks"] is not None:
        tracks = body["tracks"]
        if not isinstance(tracks, list) or not all(isinstance(t, str) and t for t in tracks):
            return "tracks must be a list of track names"
        payload["tracks"] = tracks
    return payload


@app.post("/connectors/<connector_id>/sources/<source_ref>/read")
@tracer.capture_method
def read_source_range(connector_id: str, source_ref: str):
    """A live or ranged window of a watched source's media, from the connector's worker.

    The answer is the worker's read result verbatim (camelCase, as the design states
    it), so segment URLs are never logged or rewritten here.
    """
    metrics.add_metric(name="ReadSourceRange", unit=MetricUnit.Count, value=1)
    ctx = get_current_context()
    if ctx.is_service is not True or not ctx.has_permission(READ_RANGE_PERMISSION):
        return error_response(
            403, "FORBIDDEN", f"Reading a source range requires {READ_RANGE_PERMISSION}"
        )
    try:
        ref = _source_ref(source_ref)
    except SourceRefInvalid as exc:
        return _invalid(str(exc), "sourceRef")
    body = _body()
    if body is None:
        return _invalid("The body must be a JSON object")
    payload = _read_request(body)
    if isinstance(payload, str):
        return _invalid(payload)

    item, refused = _connector(connector_id, "read_range")
    if refused is not None:
        return refused
    # A watched source, or one this connector has an asset for: unwatching completes the
    # asset (`release`) and keeps the worker's state row, and the complete asset still
    # plays on demand through this route.
    source = repository.get_source(item["tenant_id"], connector_id, ref)
    if not source or source.get("status") != WATCHING:
        state = repository.get_source_state(item["tenant_id"], connector_id, ref)
        if not state or not state.get("asset_id"):
            return error_response(
                404,
                "SOURCE_NOT_WATCHED",
                f"Connector {connector_id} neither watches {ref} nor holds its asset",
            )
    try:
        result = invoke_worker(item, "read_range", {"sourceRef": ref, **payload})
    except WorkerCallFailed as failure:
        logger.info(
            "Source read refused",
            extra={
                "connector_id": connector_id,
                "source_ref": ref,
                "status": failure.status,
                "code": failure.code,
            },
        )
        return _refused(failure)
    if not isinstance(result, dict):
        return error_response(
            502, "WORKER_RESPONSE_INVALID", "The connector's worker answered no read result"
        )
    return json_response(result, convert_case=False)


def _scope_request(body: dict, source_ref: str) -> dict | str:
    """The validated scope report, or the reason it is refused."""
    unknown = sorted(set(body) - set(SCOPE_FIELDS))
    if unknown:
        return f"Unknown field(s): {', '.join(unknown)}"
    out: dict[str, Any] = {}
    for name, limit in (
        ("source_ids", TOPOLOGY_MAX_SOURCES),
        ("flow_ids", TOPOLOGY_MAX_FLOWS),
        ("playing_flow_ids", MAX_PLAYING_FLOWS),
    ):
        value = body.get(name)
        if (
            not isinstance(value, list)
            or not 1 <= len(value) <= limit
            or not all(isinstance(v, str) and _TAMS_ID.fullmatch(v) for v in value)
        ):
            return f"{name} must be 1 to {limit} TAMS ids"
        out[name] = list(dict.fromkeys(v.lower() for v in value))
    playing = body.get("playing_external_id")
    if not isinstance(playing, str) or not _TAMS_ID.fullmatch(playing):
        return "playing_external_id must be a TAMS id"
    out["playing_external_id"] = playing.lower()
    flows = set(out["flow_ids"])
    if not set(out["playing_flow_ids"]) <= flows:
        return "playing_flow_ids must be among flow_ids"
    if out["playing_external_id"] not in flows:
        return "playing_external_id must be among flow_ids"
    if source_ref not in out["source_ids"]:
        return "source_ids must include the watched Source"
    return out


@app.put("/connectors/<connector_id>/sources/<source_ref>/scope")
@tracer.capture_method
def put_source_scope(connector_id: str, source_ref: str):
    """Store the scope a live-source node's complete renditions read reported.

    The translator maps store hints to watched sources through ``flow_ids`` and the scope
    Sources, the poller reads the ``playing_flow_ids``, and the store webhook's filters
    follow the scope Sources (live-source). A service caller with
    ``connectors.source-scope:write`` only, for a watched source of a connector of its own
    tenant; the authorizer binds that caller to its tenant.
    """
    metrics.add_metric(name="PutConnectorSourceScope", unit=MetricUnit.Count, value=1)
    ctx = get_current_context()
    if ctx.is_service is not True or not ctx.has_permission(SOURCE_SCOPE_PERMISSION):
        return error_response(
            403, "FORBIDDEN", f"Reporting a source's scope requires {SOURCE_SCOPE_PERMISSION}"
        )
    try:
        ref = _source_ref(source_ref)
    except SourceRefInvalid as exc:
        return _invalid(str(exc), "sourceRef")
    body = _body()
    if body is None:
        return _invalid("The body must be a JSON object")
    scope = _scope_request(body, ref)
    if isinstance(scope, str):
        return _invalid(scope)
    item, refused = _connector(connector_id)
    if refused is not None:
        return refused
    source = repository.get_source(item["tenant_id"], connector_id, ref)
    if not source or source.get("status") != WATCHING:
        return error_response(
            404, "SOURCE_NOT_WATCHED", f"Connector {connector_id} does not watch {ref}"
        )
    repository.put_source_scope(item["tenant_id"], connector_id, ref, **scope)
    logger.info(
        "Source scope reported",
        extra={
            "connector_id": connector_id,
            "source_ref": ref,
            "sources": len(scope["source_ids"]),
            "flows": len(scope["flow_ids"]),
        },
    )
    return json_response(
        {"sourceRef": ref, "playingExternalId": scope["playing_external_id"]},
        convert_case=False,
    )


@app.post("/connectors/<connector_id>/sources/<source_ref>/republish")
@tracer.capture_method
def republish_source(connector_id: str, source_ref: str):
    """ "Process again from": the worker publishes one ``TamsFlowSegmentsAdded`` with the
    stored head and ``reprocess_from = since``. Synchronous, so the
    administrator sees a refusal (no published media, ``since`` after the head)."""
    metrics.add_metric(name="RepublishConnectorSource", unit=MetricUnit.Count, value=1)
    try:
        ref = _source_ref(source_ref)
    except SourceRefInvalid as exc:
        return _invalid(str(exc), "sourceRef")
    body = _body()
    if body is None:
        return _invalid("The body must be a JSON object")
    unknown = sorted(set(body) - {"since"})
    if unknown:
        return _invalid(f"Unknown field(s): {', '.join(unknown)}", unknown[0])
    since = body.get("since")
    if not isinstance(since, str) or not _NS.fullmatch(since):
        return _invalid("since must be a media position in nanoseconds", "since")
    item, refused = _connector(connector_id, "publish_events")
    if refused is not None:
        return refused
    source = repository.get_source(item["tenant_id"], connector_id, ref)
    if not source or source.get("status") != WATCHING:
        return error_response(
            404, "SOURCE_NOT_WATCHED", f"Connector {connector_id} does not watch {ref}"
        )
    context = getattr(app, "lambda_context", None)
    request_id = str(getattr(context, "aws_request_id", "") or "")
    try:
        result = invoke_worker(
            item,
            "republish",
            {"sourceRef": ref, "since": since, **({"requestId": request_id} if request_id else {})},
        )
    except WorkerCallFailed as failure:
        return _refused(failure)
    if not isinstance(result, dict):
        return error_response(
            502, "WORKER_RESPONSE_INVALID", "The connector's worker answered no result"
        )
    logger.info("Source republished", extra={"connector_id": connector_id, "source_ref": ref})
    return json_response(result, convert_case=False)
