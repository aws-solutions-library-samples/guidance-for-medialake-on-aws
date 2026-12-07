"""Draft snapshots — a separate identity space.

A *draft* is an immutable snapshot of the canvas taken when a builder presses
Test. Drafts live in their own ``DRAFT#`` key family, **never** consuming the
monotonic version sequence, so:

* promotion candidate sets structurally cannot include drafts (a
  ``begins_with(PIPELINE#{id}#VERSION#)`` query can never match a
  ``PIPELINE#{id}#DRAFT#`` row — key-family exclusion, not filtering);
* version history / compare exclude drafts by default; the opt-in is a
  **second explicit query** over the ``DRAFT#`` family, never a filter flag
  on the main version query.

This module is pure domain logic: models, digest capture, and the retention
sweep decision function. No AWS imports, no I/O — persistence lives in
``infra.repositories.PipelineRepository`` and the sweep worker.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

from domain.digests import compute_pipeline_digest
from pydantic import Field

from shared_utilities.models import InternalModel

__all__ = [
    "DEFAULT_DRAFT_RETENTION_SECONDS",
    "PipelineDraft",
    "new_draft_id",
    "select_sweepable_drafts",
    "snapshot_draft",
]

# Config-driven default; the sweep worker reads DRAFT_RETENTION_SECONDS from
# the environment and falls back to this (7 days after the last test run).
DEFAULT_DRAFT_RETENTION_SECONDS = 7 * 24 * 3600


def new_draft_id() -> str:
    """Mint a draft id (``draft_`` + 12 hex chars) — clearly not a version number."""
    return f"draft_{uuid.uuid4().hex[:12]}"


class PipelineDraft(InternalModel):
    """An immutable canvas snapshot in the ``DRAFT#`` identity space.

    ``manifest`` is the full serialized :class:`~domain.models.PipelineConfiguration`
    dict as snapshotted — immutable once persisted (writes use a
    ``attribute_not_exists`` condition; there is no update path).
    ``pipeline_digest`` is the canonical content digest of that manifest and is
    the lineage identity component (``{pipelineId, manifestDigest, draftId}``) that survives the draft row being swept.
    """

    draft_id: str
    pipeline_id: str
    tenant_id: str
    pipeline_digest: str
    manifest: dict[str, Any] = Field(default_factory=dict)
    created_by: str | None = None
    created_at: str | None = None
    # Refreshed (monotonically) each time a test run starts from this draft —
    # the retention clock counts from the *last* test run.
    last_test_run_at: str | None = None


def snapshot_draft(
    *,
    tenant_id: str,
    pipeline_id: str,
    manifest: dict[str, Any],
    created_by: str | None = None,
    draft_id: str | None = None,
    created_at: str | None = None,
) -> PipelineDraft:
    """Build an immutable draft snapshot from the current canvas manifest.

    Computes ``pipeline_digest`` over the manifest so identical canvas states
    digest identically (useful for lineage keying and dedup diagnostics).
    """
    now = created_at or datetime.now(UTC).isoformat()
    return PipelineDraft(
        draft_id=draft_id or new_draft_id(),
        pipeline_id=pipeline_id,
        tenant_id=tenant_id,
        pipeline_digest=compute_pipeline_digest(manifest),
        manifest=manifest,
        created_by=created_by,
        created_at=now,
        last_test_run_at=now,
    )


def select_sweepable_drafts(
    drafts: list[PipelineDraft],
    *,
    now_iso: str,
    retention_seconds: int,
    hot_draft_ids: frozenset[str] | set[str],
) -> list[PipelineDraft]:
    """Return the drafts whose retention has elapsed AND that no hot execution references.

    The sweep decision:

    * a draft is *expired* when ``now - max(last_test_run_at, created_at)``
      exceeds ``retention_seconds``;
    * an expired draft is still **never** swept while any hot-window execution
      references it (``hot_draft_ids``) — deleting it would orphan the manifest
      the execution's as-ran view depends on.

    Pure function so the invariant is trivially property-testable; the worker
    supplies ``hot_draft_ids`` from the executions table.
    """
    now = datetime.fromisoformat(now_iso)
    sweepable: list[PipelineDraft] = []
    for draft in drafts:
        if draft.draft_id in hot_draft_ids:
            continue
        anchor_raw = draft.last_test_run_at or draft.created_at
        if not anchor_raw:
            # No timestamps at all — conservatively keep (cannot prove expiry).
            continue
        try:
            anchor = datetime.fromisoformat(anchor_raw)
        except ValueError:
            continue
        if (now - anchor).total_seconds() > retention_seconds:
            sweepable.append(draft)
    return sweepable
