"""retrieve-offline-media 1.0.0 — make an offline representation readable before the next step.

A processing node that resolves a Glacier or Deep Archive file fails fast with
``SubjectArchivedError``. Put this node in front of it: it reads the representation's
storage facts (``GET /assets/{id}/storage``), passes straight through when the bytes
answer a plain read now, and otherwise asks the asset service for a retrieval
(``POST /assets/{id}/representations/{rep}/retrieve``) and parks the run on its task
token until ``ArchiveRetrievalCompleted`` arrives for that request
(``submit_async_job(job_type="media-lake.assets", external_ref=request_id)``, resumed by
the async-job completion router; ``StorageTierRequestFailed`` fails it).

The node acts AS THE SERVICE: a scheduled run has no "who
clicked this", and ``assets:restore`` is in the ``pipeline-node`` ceiling. The retrieval's
``requested_by`` is the service identity; the execution id travels in the request metadata.

The representation is picked by the shared ``items`` / ``scope`` / ``purposes`` /
``representation_ids`` settings (``medialake_node_core.targets``); by default the source
file. Exactly one representation must resolve: more fail the step (use Map Items), and
nothing falls back silently.

Pass-through on a ``task_token`` state: Step Functions waits for ``SendTaskSuccess``
whatever the Lambda returns, so when nothing needs retrieving the node writes its own
output envelope and sends the success itself (the same ``{payload_uri, status}`` the
router sends), then returns the same output for the middleware to record.
"""

from __future__ import annotations

import json
import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.async_jobs import DuplicateAsyncJobError, submit_async_job  # noqa: E402
from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.targets import resolve_targets  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeTransientError,
    node_handler,
)
from node_middleware.assets import StorageTierRefusedError  # noqa: E402

__all__ = ["handler", "timeout_seconds_for"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})
JOB_TYPE = "media-lake.assets"
#: The high end of AWS's documented waits, in minutes, by (storage family, speed).
_WAIT_HIGH_MINUTES: dict[tuple[str, str], int] = {
    ("GLACIER", "Expedited"): 5,
    ("GLACIER", "Standard"): 300,
    ("GLACIER", "Bulk"): 720,
    ("DEEP_ARCHIVE", "Standard"): 720,
    ("DEEP_ARCHIVE", "Bulk"): 2880,
    ("INTELLIGENT_TIERING", "Expedited"): 5,
    ("INTELLIGENT_TIERING", "Standard"): 300,
    ("INTELLIGENT_TIERING", "Bulk"): 2880,
}
_EXTRA_MINUTES = 60

_sfn_client: Any = None


def _get_sfn_client() -> Any:
    global _sfn_client
    if _sfn_client is None:
        import boto3

        _sfn_client = boto3.client("stepfunctions")
    return _sfn_client


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def timeout_seconds_for(config: dict[str, Any], *, storage_class: str, retrieval_tier: str) -> int:
    """``timeout_minutes`` when set, else the documented high end for the class and speed
    plus an hour, in seconds."""
    raw = config.get("timeout_minutes")
    if raw not in (None, ""):
        return max(1, int(raw)) * 60
    high = _WAIT_HIGH_MINUTES.get((storage_class.upper(), retrieval_tier), 2880)
    return (high + _EXTRA_MINUTES) * 60


def _pick_representation(storage: dict[str, Any], rep_id: str) -> dict[str, Any]:
    for rep in storage.get("representations") or []:
        if isinstance(rep, dict) and rep.get("representationId") == rep_id:
            return rep
    raise NodePermanentError(f"Representation {rep_id!r} is not on this asset.")


def _output(rep: dict[str, Any], *, asset_id: str, waited: bool, request_id: str) -> dict[str, Any]:
    return {
        "asset_id": asset_id,
        "representation_id": str(rep.get("representationId") or ""),
        "readable": True,
        "waited": waited,
        "request_id": request_id,
        "storage_class": str(rep.get("storageClass") or ""),
        "storage_tier": str(rep.get("storageTier") or ""),
        "restore_expiry": rep.get("restoreExpiry"),
    }


def _complete_now(ctx: NodeContext, output: NodeOutput) -> None:
    """Resume the parked state at once: the bytes are already readable.

    Writes the node-IO envelope the downstream step reads, then ``SendTaskSuccess`` with
    the same ``{payload_uri, status}`` the completion router sends. The middleware writes
    the identical envelope again when the handler returns.
    """
    if not ctx.task_token:
        return  # a dry run or a direct invocation: nothing is parked
    uri = ctx.s3.node_output_uri(ctx.instance_id)
    ctx.s3.put_json(
        uri,
        {
            "data": dict(output.data),
            "source_instance_id": ctx.instance_id,
            "source_handle": "",
            "artifacts": {},
        },
    )
    _get_sfn_client().send_task_success(
        taskToken=ctx.task_token,
        output=json.dumps({"payload_uri": uri, "status": "completed"}),
    )


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Pass through readable media; retrieve offline media and wait for it."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    data = inputs.data or {}
    assets = getattr(ctx, "assets", None)
    if assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")
    # expand=True so that scope "asset" counts every file of the asset, not one bare entry.
    targets = resolve_targets(
        config,
        data,
        assets,
        default_scope="representations",
        default_purposes=["source/original"],
        expand=True,
    )
    entries = [e for t in targets for e in t.entries()]
    if not entries:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError(
                "No asset to retrieve: 'items' is empty and the upstream payload carries no "
                "assetId (and no subject.assetId)."
            )
        output = NodeOutput(
            data={
                "asset_id": "",
                "representation_id": "",
                "readable": False,
                "waited": False,
                "request_id": "",
                "storage_class": "",
                "storage_tier": "",
                "restore_expiry": None,
            }
        )
        _complete_now(ctx, output)
        return output
    if len(entries) > 1:
        raise NodePermanentError(
            f"{len(entries)} representations were picked; this node makes exactly one readable. "
            "Put it behind Map Items to run it once per representation."
        )
    asset_id = entries[0]["asset_id"]
    wanted_rep = entries[0]["representation_id"]

    try:
        storage = assets.get_storage(asset_id)
    except StorageTierRefusedError as exc:
        raise NodePermanentError(f"Could not read storage for {asset_id!r}: {exc}") from exc
    rep = _pick_representation(storage, wanted_rep)
    rep_id = str(rep.get("representationId") or "")
    readability = str(rep.get("readability") or "readable")

    if readability in ("readable", "retrieved"):
        output = NodeOutput(data=_output(rep, asset_id=asset_id, waited=False, request_id=""))
        _complete_now(ctx, output)
        log.info(
            "retrieve-offline-media: already readable",
            extra={"asset_id": asset_id, "representation_id": rep_id},
        )
        return output

    retrieval_tier = str(config.get("retrieval_tier") or "Standard")
    days_raw = config.get("days")
    days = int(days_raw) if days_raw not in (None, "") else 7
    options = {str(o.get("retrievalTier")): o for o in rep.get("retrievalOptions") or []}
    if options and retrieval_tier not in options:
        offered = ", ".join(sorted(options)) or "none"
        raise NodePermanentError(
            f"{retrieval_tier} retrieval is not offered for {rep.get('storageClass')!r} "
            f"(offered: {offered})."
        )
    takes_days = bool((options.get(retrieval_tier) or {}).get("takesDays", True))
    try:
        request = assets.request_retrieval(
            asset_id,
            rep_id,
            retrieval_tier=retrieval_tier,
            days=days if takes_days else None,
        )
    except StorageTierRefusedError as exc:
        raise NodePermanentError(f"The retrieval was refused ({exc.code}): {exc}") from exc
    except RuntimeError as exc:
        raise NodeTransientError(str(exc)) from exc

    if request.get("status") == "already_readable":
        output = NodeOutput(data=_output(rep, asset_id=asset_id, waited=False, request_id=""))
        _complete_now(ctx, output)
        return output

    request_id = str(request.get("requestId") or "")
    if not request_id:
        raise NodeTransientError("The asset service accepted the retrieval but named no request.")
    timeout_s = timeout_seconds_for(
        config,
        storage_class=str(rep.get("storageClass") or ""),
        retrieval_tier=str(request.get("retrievalTier") or retrieval_tier),
    )
    try:
        submit_async_job(
            ctx,
            job_type=JOB_TYPE,
            external_ref=request_id,
            timeout_s=timeout_s,
            metadata={
                "asset_id": asset_id,
                "representation_id": rep_id,
                "retrieval_tier": request.get("retrievalTier"),
                "days": request.get("days"),
                "execution_id": ctx.execution_id,
                "readable_output": _output(
                    rep, asset_id=asset_id, waited=True, request_id=request_id
                ),
            },
        )
    except DuplicateAsyncJobError:
        # A retry of this step after the park landed: the registration stands.
        log.info("retrieval already registered", extra={"request_id": request_id})
    log.info(
        "retrieve-offline-media: waiting for retrieval",
        extra={
            "asset_id": asset_id,
            "representation_id": rep_id,
            "request_id": request_id,
            "retrieval_tier": request.get("retrievalTier"),
            "timeout_s": timeout_s,
            "duplicate": bool(request.get("duplicate")),
        },
    )
    output = NodeOutput(
        data={
            **_output(rep, asset_id=asset_id, waited=True, request_id=request_id),
            "readable": False,
            "estimated_wait_minutes": request.get("estimatedWaitMinutes"),
        }
    )
    return output
