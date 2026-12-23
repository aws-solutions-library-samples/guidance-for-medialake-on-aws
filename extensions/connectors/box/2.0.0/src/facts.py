"""What only Box knows about a copy, reported to the asset.

The Assets service records a file's name, path, owner, dates and description as the
asset's source facts, and applies the effects of a removal itself (keep the asset and mark
it, or move it to the trash), so this worker needs no right to change or delete an asset.
Only the worker of the connector recorded as the asset's source may report.

The asset is registered by the connector's ingest function after the copy lands, so a report can be due
before there is an asset. A ``FACTS#{fileId}`` marker holds it until there is: each tick
looks the asset up by the copy's key and reports, or tries again later.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterable
from datetime import datetime, timedelta
from typing import Any

import config as cfg
import scope
from botocore.exceptions import ClientError
from box_api import ITEM_FIELDS
from box_errors import BoxGone, BoxNotFound
from context import Ctx
from state import FACTS_PREFIX, FILE_PREFIX, REMOVED, now_iso

logger = logging.getLogger(__name__)

FACT_FIELDS = f"{ITEM_FIELDS},created_at"
#: Markers worked per tick, so a rename of a big folder is spread over ticks.
MAX_PER_TICK = 50
#: A marker still unreported after this long is dropped (the asset was never registered:
#: the duplicate review rejected the copy, say).
GIVE_UP_AFTER = timedelta(days=2)
#: Waits between tries while the asset is not registered yet (seconds, by attempts).
_BACKOFF = (0, 30, 60, 120, 300, 600)
#: The ``FILE#`` field that records an asset update that gave up: ``{code, message, at}``.
#: It is removed when a later report succeeds or when the update is retried.
ERROR_FIELD = "asset_update_error"
#: Why an update gave up: the asset was never found, or reporting kept failing.
ASSET_NOT_FOUND = "ASSET_NOT_FOUND"
ASSET_UPDATE_FAILED = "ASSET_UPDATE_FAILED"
#: The most given-up updates one ``asset_update_retry`` action queues again.
MAX_RETRIES_PER_CALL = 200


def _owner(meta: dict[str, Any]) -> str | None:
    owner = meta.get("owned_by")
    if not isinstance(owner, dict):
        return None
    value = owner.get("name") or owner.get("login")
    return str(value)[:512] if value else None


def _sequence(meta: dict[str, Any]) -> int | None:
    raw = meta.get("sequence_id")
    return int(raw) if isinstance(raw, (str, int)) and str(raw).isdigit() else None


def _parse(value: str | None) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")) if value else None
    except ValueError:
        return None


def parse_time(value: str | None) -> datetime | None:
    """A stored ISO time, or ``None`` when absent or unreadable."""
    return _parse(value)


def facts_body(meta: dict[str, Any], row: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
    """The report for a file that is in Box (camelCase, as the route takes it)."""
    path_entries = [
        str(e.get("name") or "")
        for e in (meta.get("path_collection") or {}).get("entries") or []
        if str(e.get("id")) != "0"
    ]
    body: dict[str, Any] = {
        "fileId": str(meta["id"]),
        "name": str(meta.get("name") or row.get("name") or ""),
        "path": "/" + "/".join(path_entries),
        "followName": settings.on_source_rename == cfg.FOLLOW,
    }
    version = (meta.get("file_version") or {}).get("id")
    if row.get("copied_version_id"):
        body["versionId"] = str(row["copied_version_id"])
    elif version:
        body["versionId"] = str(version)
    for source_key, wire_key in (
        ("created_at", "sourceCreatedAt"),
        ("modified_at", "sourceModifiedAt"),
    ):
        if meta.get(source_key):
            body[wire_key] = meta[source_key]
    owner = _owner(meta)
    if owner:
        body["owner"] = owner
    if meta.get("description"):
        body["description"] = str(meta["description"])[:8192]
    sequence = _sequence(meta)
    if sequence is not None:
        body["sequence"] = sequence
    if row.get("removed_reported"):
        body["removedAtSource"] = False  # it came back: clear the mark
    body["location"] = original_location(
        str(meta["id"]), str(body.get("versionId") or ""), "available"
    )
    return body


def original_location(file_id: str, version_id: str, state: str) -> dict[str, str]:
    """The ``location`` block of a report: where the file is in Box (``files/{fileId}``), the
    Box file version, and whether Box still has it. The Assets service writes the asset's
    Original location from it."""
    location = {"key": scope.original_key(file_id), "state": state}
    if version_id:
        location["versionId"] = version_id
    return location


def removal_body(row: dict[str, Any], settings: cfg.Settings) -> dict[str, Any]:
    file_id = str(row["file_id"])
    return {
        "fileId": file_id,
        "removedAtSource": True,
        "onRemoved": settings.on_source_delete,
        "location": original_location(file_id, str(row.get("copied_version_id") or ""), "deleted"),
    }


def report_pending(ctx: Ctx, platform: Any, *, limit: int = MAX_PER_TICK) -> dict[str, int]:
    """Report the facts of up to ``limit`` marked files."""
    counts = {"reported": 0, "waiting": 0, "dropped": 0}
    now = ctx.now()
    worked = 0
    for marker in ctx.rows.query(FACTS_PREFIX):
        if worked >= limit:
            break
        file_id = str(marker["file_id"])
        sk = f"{FACTS_PREFIX}{file_id}"
        row = ctx.rows.file(file_id)
        since = _parse(marker.get("since")) or now
        if row is None or not row.get("copied_version_id"):
            ctx.rows.delete(sk)
            counts["dropped"] += 1
            continue
        attempts = int(marker.get("attempts") or 0)
        due = _parse(marker.get("next_at"))
        if due is not None and now < due:
            counts["waiting"] += 1
            continue
        worked += 1
        outcome, code = attempt_report(ctx, platform, row)
        if outcome == "done":
            ctx.rows.delete(sk)
            counts["reported"] += 1
        elif now - since >= GIVE_UP_AFTER:
            give_up(ctx, file_id, code)
            counts["dropped"] += 1
        else:
            wait = _BACKOFF[min(attempts, len(_BACKOFF) - 1)]
            ctx.rows.update(
                sk,
                sets={
                    "attempts": attempts + 1,
                    "next_at": now_iso(now + timedelta(seconds=wait)),
                },
            )
            counts["waiting"] += 1
    return counts


def attempt_report(ctx: Ctx, platform: Any, row: dict[str, Any]) -> tuple[str, str]:
    """One try to report a file: ``("done", "")`` or ``("retry", code)``, ``code`` being what
    a give-up would record (:data:`ASSET_NOT_FOUND`, or :data:`ASSET_UPDATE_FAILED` when the
    try raised). Never raises."""
    try:
        outcome = _report_one(ctx, platform, row)
    except Exception as exc:  # noqa: BLE001 — tried again, later
        logger.warning(
            "Facts not reported",
            extra={"file_id": str(row.get("file_id")), "error_type": type(exc).__name__},
        )
        return "retry", ASSET_UPDATE_FAILED
    return outcome, ("" if outcome == "done" else ASSET_NOT_FOUND)


def give_up(ctx: Ctx, file_id: str, code: str) -> None:
    """Stop trying: drop the marker and leave the reason on the ``FILE#`` row (``code`` and
    the time), where ``stats`` counts it and ``asset_update_retry`` finds it."""
    ctx.rows.delete(f"{FACTS_PREFIX}{file_id}")
    try:
        ctx.rows.update_file(
            file_id,
            {
                ERROR_FIELD: {
                    "code": code,
                    "message": _MESSAGES.get(code, code),
                    "at": now_iso(ctx.now()),
                }
            },
            condition="attribute_exists(PK)",
        )
    except ClientError as exc:
        if exc.response.get("Error", {}).get("Code") != "ConditionalCheckFailedException":
            raise
    logger.warning("Facts dropped: no asset to report to", extra={"file_id": file_id, "code": code})


_MESSAGES = {
    ASSET_NOT_FOUND: "The asset was not found after 2 days, so its Box facts were not reported.",
    ASSET_UPDATE_FAILED: "Reporting the Box facts to the asset kept failing for 2 days.",
}


def report_now(ctx: Ctx, platform: Any, file_ids: Iterable[str]) -> dict[str, int]:
    """Report at once the files whose facts are marked and whose row already holds the asset
    id (a rename, move, trash or restore met by a webhook). A failure keeps the marker, so
    the scheduled check and the report function still try."""
    counts = {"reported": 0, "kept": 0}
    for file_id in dict.fromkeys(str(f) for f in file_ids):
        row = ctx.rows.file(file_id)
        if row is None or not row.get("asset_id") or not row.get("copied_version_id"):
            continue
        if ctx.rows.get(f"{FACTS_PREFIX}{file_id}") is None:
            continue
        outcome, _code = attempt_report(ctx, platform, row)
        if outcome == "done":
            ctx.rows.delete(f"{FACTS_PREFIX}{file_id}")
            counts["reported"] += 1
        else:
            counts["kept"] += 1
    return counts


def retry_given_up(
    ctx: Ctx,
    send_report: Callable[[dict[str, Any], int], None] | None,
    *,
    limit: int = MAX_RETRIES_PER_CALL,
) -> dict[str, Any]:
    """Queue the given-up asset updates again: clear each row's error, mark its facts anew
    (a fresh 2 days) and, when there is a report queue, send it a message at once."""
    queued = 0
    more = False
    for row in ctx.rows.query(FILE_PREFIX):
        if not isinstance(row.get(ERROR_FIELD), dict):
            continue
        if queued >= limit:
            more = True
            break
        file_id = str(row["file_id"])
        ctx.rows.mark_facts(file_id, ctx.now())
        ctx.rows.update_file(file_id, {}, removes=(ERROR_FIELD,))
        if send_report is not None:
            send_report({"fileId": file_id, "attempt": 0}, 0)
        queued += 1
    return {"requeued": queued, "more": more}


def _report_one(ctx: Ctx, platform: Any, row: dict[str, Any]) -> str:
    """``done`` or ``retry``."""
    file_id = str(row["file_id"])
    # The copy is registered under this connector's own root (its landing bucket's), so the
    # asset is found by this connector's own id and the copy's key.
    asset_id = row.get("asset_id") or platform.find_asset(platform.connector_id, str(row["key"]))
    if not asset_id:
        return "retry"
    removed = row.get("status") == REMOVED
    if removed:
        body = removal_body(row, ctx.settings)
    else:
        try:
            meta = ctx.client.get_file(file_id, FACT_FIELDS)
        except (BoxNotFound, BoxGone):
            body = removal_body(row, ctx.settings)
            removed = True
        else:
            if str(meta.get("item_status") or "active") != "active":
                body = removal_body(row, ctx.settings)
                removed = True
            else:
                body = facts_body(meta, row, ctx.settings)
    result = platform.put_source_facts(str(asset_id), body)
    if result == "missing":
        return "retry"
    sets: dict[str, Any] = {"asset_id": str(asset_id)}
    removes: list[str] = []
    if removed:
        sets["removed_reported"] = True
    elif row.get("removed_reported"):
        removes.append("removed_reported")
    if row.get(ERROR_FIELD):
        removes.append(ERROR_FIELD)
    ctx.rows.update_file(file_id, sets, removes=removes)
    return "done"
