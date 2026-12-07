"""``/downloads`` routes — download jobs owned by the caller.

Every route is owner-scoped in the service: another user's job reads as 404. URLs are
only ever returned by ``POST /downloads/{id}/url``, minted at that moment, so a job
that waited hours for a restore never hands out a link that already expired.
"""

from __future__ import annotations

from aws_lambda_powertools.event_handler.exceptions import BadRequestError
from domain.download_service import DownloadError
from handler import app, tracer
from infra.download_http import (
    ConfirmRestoreRequest,
    CreateDownloadRequest,
    error_from,
    result_status,
)
from infra.download_wiring import download_service

from shared_utilities import get_current_context, json_response, parse_request_body

#: An extent is a ``Ref`` part in its own wire form (``timeRange``, ``start_time``):
#: case conversion would hand the UI a shape no parser accepts.
_OPAQUE = frozenset({"extent"})


def _int_param(name: str, default: int) -> int:
    raw = (app.current_event.query_string_parameters or {}).get(name)
    if raw in (None, ""):
        return default
    try:
        return int(raw)
    except ValueError as exc:
        raise BadRequestError(f"{name} must be an integer") from exc


@app.post("/downloads")
@tracer.capture_method
def create_download():
    ctx = get_current_context()
    req = parse_request_body(app, CreateDownloadRequest)
    try:
        result = download_service().start(
            ctx,
            [item.to_item(req.quality) for item in req.items],
            include_metadata=req.include_metadata,
            archive_name=req.archive_name,
            restore_tier=req.restore_tier,
            always_job=req.always_job,
        )
    except DownloadError as exc:
        return error_from(exc)
    return json_response(preserve_keys=_OPAQUE, data=result, status_code=result_status(result))


@app.get("/downloads")
@tracer.capture_method
def list_downloads():
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    try:
        result = download_service().list(
            ctx, limit=_int_param("limit", 20), cursor=params.get("cursor") or None
        )
    except DownloadError as exc:
        return error_from(exc)
    return json_response(preserve_keys=_OPAQUE, data=result)


@app.get("/downloads/<job_id>")
@tracer.capture_method
def get_download(job_id: str):
    ctx = get_current_context()
    params = app.current_event.query_string_parameters or {}
    include_files = str(params.get("includeFiles", "")).lower() == "true"
    try:
        return json_response(
            preserve_keys=_OPAQUE,
            data=download_service().get(ctx, job_id, include_files=include_files),
        )
    except DownloadError as exc:
        return error_from(exc)


@app.post("/downloads/<job_id>/url")
@tracer.capture_method
def mint_download_urls(job_id: str):
    ctx = get_current_context()
    try:
        return json_response(preserve_keys=_OPAQUE, data=download_service().mint_urls(ctx, job_id))
    except DownloadError as exc:
        return error_from(exc)


@app.post("/downloads/<job_id>/restore")
@tracer.capture_method
def confirm_download_restore(job_id: str):
    ctx = get_current_context()
    body = app.current_event.json_body or {}
    req = parse_request_body(app, ConfirmRestoreRequest) if body else ConfirmRestoreRequest()
    try:
        job = download_service().confirm_restore(ctx, job_id, tier=req.tier)
    except DownloadError as exc:
        return error_from(exc)
    return json_response(preserve_keys=_OPAQUE, data={"job": job}, status_code=202)


@app.delete("/downloads/<job_id>")
@tracer.capture_method
def cancel_download(job_id: str):
    ctx = get_current_context()
    try:
        return json_response(preserve_keys=_OPAQUE, data=download_service().cancel(ctx, job_id))
    except DownloadError as exc:
        return error_from(exc)
