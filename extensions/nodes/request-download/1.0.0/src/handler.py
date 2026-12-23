"""request-download 1.1.0 — ask for a download as the user who started the run.

The downloads service (``POST /downloads``) zips several files, hands one back
directly, and tracks the job on the user's Activity panel with the URL minted
when they click. It is owner-scoped: a job belongs to the user who asked. A
pipeline step has no user of its own, so this node acts ON BEHALF OF the run's
initiator through the authorizer's on-behalf-of contract:

* ``X-On-Behalf-Of-User`` names the initiator (``origin.triggeredBy`` on the
  trigger envelope — the batch creator for a settled batch, the user for a manual
  run);
* ``X-On-Behalf-Of-Permissions`` carries the scopes the batch recorded for that
  user at creation (``params.batch.permissions_snapshot``), so the effective
  permissions are the service ceiling INTERSECTED with what the user held — a
  snapshot can narrow, never widen.

The authorizer trusts the asserted scopes (bounded by the ceiling), so this node
asserts ONLY what the batch recorded. It never adds ``assets:download`` on its
own: a run without a snapshot (a direct manual Run, a schedule) asserts nothing,
which the authorizer refuses, and the message says why. Nor does a pipeline
author get to choose the actor: the initiator comes from the trigger envelope
the platform wrote, never from node configuration.

Both headers are set before SigV4 signing, so they are covered by the signature
(the authorizer refuses them otherwise). ``assets:download`` must be in the
``pipeline-node`` ceiling for this to work at all; it is.

What to download is picked by the shared ``items`` / ``scope`` / ``purposes`` /
``representation_ids`` settings (``medialake_node_core.targets``), usually
``params.batch.produced`` of a batch-settled-trigger. ``POST /downloads`` resolves one
file per item, so the node always sends explicit representation ids (and an item's
``version_id``): ``scope: asset`` expands to every file of the asset. ``always_job``
asks for a job row even for one hot file, because a step has nowhere to put a URL
minted now.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

sys.path.insert(0, os.path.dirname(__file__))

from medialake_node_core.flags import read_flag  # noqa: E402
from medialake_node_core.targets import resolve_targets  # noqa: E402
from node_middleware import (  # noqa: E402
    NodeContext,
    NodeInput,
    NodeOutput,
    NodePermanentError,
    NodeThrottledError,
    NodeTransientError,
    node_handler,
)

__all__ = ["handler", "resolve_actor"]

logger = logging.getLogger(__name__)

PRESENTATION_KEYS = frozenset({"label"})
MAX_ITEMS = 10_000

ON_BEHALF_OF_USER = "X-On-Behalf-Of-User"
ON_BEHALF_OF_PERMISSIONS = "X-On-Behalf-Of-Permissions"
#: Permission the downloads route requires. Named in messages only — never asserted
#: by this node on its own (see the module docstring).
DOWNLOAD_PERMISSION = "assets:download"

JOURNAL_DOWNLOAD_REQUESTED = "DOWNLOAD_REQUESTED"


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def resolve_actor(data: dict[str, Any]) -> tuple[str, list[str]]:
    """``(user_id, permissions)`` the download is requested as.

    Both come from what the platform wrote on the trigger envelope: the user is
    ``origin.triggeredBy`` (the batch creator, or a manual run's user) and the
    permissions are ``params.batch.permissions_snapshot`` — the creator's scopes
    when the batch was created. Nothing is added: the authorizer trusts the
    asserted scopes (bounded by the service ceiling), so asserting a scope the
    user never held would grant it. A run without a snapshot asserts nothing.
    """
    origin = data.get("origin") if isinstance(data.get("origin"), dict) else {}
    user = str(origin.get("triggeredBy") or origin.get("triggered_by") or "").strip()
    if not user:
        user = str(data.get("initiator_user_id") or data.get("triggered_by") or "").strip()
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    batch = params.get("batch") if isinstance(params.get("batch"), dict) else {}
    snapshot = batch.get("permissions_snapshot")
    permissions = (
        sorted({str(p) for p in snapshot if isinstance(p, str) and p})
        if isinstance(snapshot, list)
        else []
    )
    return user, permissions


def _archive_name(config: dict[str, Any], data: dict[str, Any], item_count: int) -> str | None:
    template = str(config.get("archive_name") or "").strip()
    if not template:
        return None
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    batch = params.get("batch") if isinstance(params.get("batch"), dict) else {}
    values = {
        "batch_id": str(batch.get("batch_id") or ""),
        "pipeline_name": str((batch.get("batch_source") or {}).get("pipeline_name") or ""),
        "count": str(item_count),
        "asset_id": str(data.get("assetId") or data.get("asset_id") or ""),
    }
    name = template
    for key, value in values.items():
        name = name.replace("{" + key + "}", value)
    return name[:180] or None


# ---------------------------------------------------------------------------
# Handler
# ---------------------------------------------------------------------------


def _asset_service_url() -> str:
    url = os.environ.get("ASSET_SERVICE_URL", "")
    if not url:
        raise NodePermanentError("ASSET_SERVICE_URL is not configured on the node.")
    return url.rstrip("/")


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Request a download of the run's items as the run's initiator."""
    log = ctx.logger if ctx.logger else logger
    config = {k: v for k, v in (ctx.config or {}).items() if k not in PRESENTATION_KEYS}
    data = inputs.data or {}

    quality = str(config.get("quality") or "viewing")

    assets = getattr(ctx, "assets", None)
    if assets is None:
        raise NodePermanentError("Asset accessor is not configured on the node context.")
    params = data.get("params") if isinstance(data.get("params"), dict) else {}
    batch = params.get("batch") if isinstance(params.get("batch"), dict) else None
    if (
        batch is not None
        and not config.get("items")
        and not batch.get("produced")
        and not data.get("representations")
    ):
        # A settled batch that produced nothing names nothing. Without this guard the
        # shared helper would fall back to the trigger's subject asset and download the
        # first member's original.
        targets = []
    else:
        targets = resolve_targets(
            config,
            data,
            assets,
            default_scope="representations",
            default_purposes=["source/original"],
            expand=True,
        )
    items: list[dict[str, Any]] = []
    for entry in (e for t in targets for e in t.entries()):
        item = {"assetId": entry["asset_id"], "representationId": entry["representation_id"]}
        if entry.get("version_id"):
            item["versionId"] = entry["version_id"]
        items.append(item)
    if not items:
        if read_flag(config, "fail_when_empty", True):
            raise NodePermanentError(
                "Nothing to download: 'items' is empty and the upstream payload names no "
                "asset. The batch's runs produced nothing, or 'items' points at an empty list."
            )
        return NodeOutput(
            data={"mode": "none", "item_count": 0, "download_job_id": "", "on_behalf_of": ""}
        )
    if len(items) > MAX_ITEMS:
        raise NodePermanentError(
            f"A download may hold at most {MAX_ITEMS} items; got {len(items)}."
        )

    user, permissions = resolve_actor(data)
    if not user:
        raise NodePermanentError(
            "This run has no human initiator (origin.triggeredBy is empty), so there is "
            "nobody to request the download for. Start the pipeline from the Asset Bin."
        )
    if not permissions:
        raise NodePermanentError(
            f"This run carries no permission snapshot for user {user!r} "
            "(params.batch.permissions_snapshot), so the download cannot be requested on "
            "their behalf: this node asserts only the scopes a batch recorded. Run it from a "
            "batch-settled-trigger pipeline."
        )

    archive_name = _archive_name(config, data, len(items))
    body: dict[str, Any] = {
        "items": items,
        "quality": quality,
        "includeMetadata": read_flag(config, "include_metadata"),
        "alwaysJob": read_flag(config, "always_job", True),
    }
    if archive_name:
        body["archiveName"] = archive_name

    http = getattr(ctx, "http", None)
    if http is None:
        raise NodePermanentError("Service HTTP client is not configured on the node context.")
    headers = {
        ON_BEHALF_OF_USER: user,
        ON_BEHALF_OF_PERMISSIONS: ",".join(permissions),
    }
    response = http.post(
        f"{_asset_service_url()}/v1/downloads",
        json=body,
        headers=headers,
        # Creating a job must not repeat blindly; the service's selection claim makes a
        # genuine retry hand the same job back, so a middleware retry is safe later.
        retry_on=frozenset(),
    )
    status = getattr(response, "status_code", 0)
    try:
        payload = response.json() or {}
    except Exception:  # noqa: BLE001
        payload = {}
    if status == 403:
        raise NodePermanentError(
            f"The downloads service refused to act for user {user!r}: the scopes recorded "
            f"for them when the batch started do not include {DOWNLOAD_PERMISSION}, or the "
            "service identity cannot act for them."
        )
    if status == 429:
        raise NodeThrottledError("The downloads service throttled the request.")
    if 400 <= status < 500:
        detail = (
            (payload.get("error") or {}).get("message", "") if isinstance(payload, dict) else ""
        )
        raise NodePermanentError(f"Download request refused with {status}: {detail}".strip())
    if not 200 <= status < 300:
        raise NodeTransientError(f"Download request failed with status {status}.")

    result = payload.get("data") if isinstance(payload, dict) and "data" in payload else payload
    result = result if isinstance(result, dict) else {}
    mode = str(result.get("mode") or "")
    job = result.get("job") if isinstance(result.get("job"), dict) else {}
    job_id = str(job.get("jobId") or job.get("job_id") or "")
    rejected = result.get("rejected") or []

    log.info(
        JOURNAL_DOWNLOAD_REQUESTED,
        extra={
            "journal_event": JOURNAL_DOWNLOAD_REQUESTED,
            "on_behalf_of": user,
            "mode": mode,
            "download_job_id": job_id,
            "item_count": len(items),
            "rejected_count": len(rejected),
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
        },
    )
    return NodeOutput(
        data={
            "mode": mode,
            "download_job_id": job_id,
            "job_state": str(job.get("state") or ""),
            "job_name": str(job.get("name") or archive_name or ""),
            "reused": bool(result.get("reused", False)),
            "item_count": len(items),
            "file_count": int(
                job.get("fileCount") or job.get("file_count") or result.get("file_count") or 0
            ),
            "rejected": rejected,
            "rejected_count": len(rejected),
            "on_behalf_of": user,
            "restore_required": mode == "restore_required",
        }
    )
