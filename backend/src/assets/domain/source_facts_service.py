"""Apply what a copying connector reports about an asset's source file.

The route (``PUT /assets/{id}/source-facts``) is the only caller. Order matters for
retries: the lifecycle effects run first and the facts are written last, so a report that
dies half way is simply sent again and every step is a no-op or completes:

1. Check the report against the stored facts (identity and age).
2. A removal that is newly reported, with ``onRemoved: trash``, moves the asset to trash
   through the existing trash command with cause ``source_removed`` (reversible, no purge
   date). ``keep`` only marks the asset.
3. A restore at the source restores the asset only when it is trashed with that same
   cause: a person's own trash stays trashed.
4. When ``followName`` is on and the asset is active, the source name becomes the title
   (the existing rename command).
5. The facts are written under their own revision; a lost race re-reads and redoes 1 to 5.

The returned :class:`SourceFactsResult` carries the events recorded by steps 2 to 4 for
the route to publish.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from domain import source_facts as sf
from domain.lifecycle import (
    LifecycleRefused,
    LifecycleState,
    TrashCause,
    lifecycle_of,
    state_of,
)
from domain.services import (
    AssetNotFoundForTrash,
    TrashResult,
    move_to_trash,
    rename_asset,
    restore_from_trash,
)

from shared_utilities.time_utils import utc_iso

#: Re-reads after a lost race on the facts' revision.
ATTEMPTS = 4


class SourceFactsForbidden(Exception):
    """The caller is not the connector the asset was copied by."""


class SourceFactsNotFound(Exception):
    """No such asset (or it is being purged)."""


class SourceFactsRaceLost(Exception):
    """The facts kept changing under this write."""


@dataclass
class SourceFactsResult:
    facts: dict
    changed: bool
    #: What the lifecycle steps did, for the route to publish: ``trashed``,
    #: ``restored``, ``renamed``.
    applied: list[str] = field(default_factory=list)
    results: list[TrashResult] = field(default_factory=list)


def apply_source_facts(
    repo: Any,
    tenant_id: str,
    asset_id: str,
    *,
    caller_connector_id: str | None,
    report: Mapping[str, Any],
    raced: type[Exception],
    now_iso: str | None = None,
) -> SourceFactsResult:
    """Apply ``report`` (snake_case keys, present only when reported) to the asset.

    ``raced`` is the repository's lost-race exception. Raises
    :class:`SourceFactsForbidden`, :class:`SourceFactsNotFound`,
    :class:`sf.SourceFactsStale`, :class:`sf.SourceFactsIdentityMismatch` or
    :class:`SourceFactsRaceLost`.
    """
    for _ in range(ATTEMPTS):
        core = repo.find_meta_core(tenant_id, asset_id)
        if core is None or state_of(core) is LifecycleState.PURGING:
            raise SourceFactsNotFound(asset_id)
        owner = sf.source_connector_id(core)
        if not caller_connector_id or owner != caller_connector_id:
            raise SourceFactsForbidden(asset_id)
        stored = core.get(sf.CORE_KEY)
        now = now_iso or utc_iso()
        merged, changed = sf.merge_source_facts(stored, report, now_iso=now)

        applied: list[str] = []
        results: list[TrashResult] = []
        actor = f"connector:{caller_connector_id}"
        was_removed = bool((stored or {}).get("removed_at_source"))
        removed = merged.get("removed_at_source")

        if removed and not was_removed and merged.get("on_removed") == sf.ON_REMOVED_TRASH:
            if state_of(core) in (LifecycleState.ACTIVE, LifecycleState.ARCHIVED):
                result = _trash(repo, tenant_id, asset_id, actor)
                if result is not None and result.changed:
                    applied.append("trashed")
                    results.append(result)
        elif report.get("removed_at_source") is False and _trashed_by_source(core):
            result = _restore(repo, tenant_id, asset_id, actor)
            if result is not None and result.changed:
                applied.append("restored")
                results.append(result)

        name = merged.get("name")
        if merged.get("follow_name") and name:
            result = _rename(repo, tenant_id, asset_id, actor, name)
            if result is not None and result.changed:
                applied.append("renamed")
                results.append(result)

        if changed:
            try:
                repo.put_source_facts(
                    tenant_id,
                    asset_id,
                    merged,
                    expected_revision=_revision(core),
                )
            except raced:
                continue
        return SourceFactsResult(facts=merged, changed=changed, applied=applied, results=results)
    raise SourceFactsRaceLost(asset_id)


def _revision(core: Mapping[str, Any]) -> int | None:
    value = core.get(sf.REVISION_KEY)
    return None if value is None else int(value)


def _trashed_by_source(core: Mapping[str, Any]) -> bool:
    return (
        state_of(core) is LifecycleState.TRASHED
        and lifecycle_of(core).get("cause") == TrashCause.SOURCE_REMOVED.value
    )


def _trash(repo, tenant_id: str, asset_id: str, actor: str) -> TrashResult | None:
    try:
        return move_to_trash(
            repo,
            tenant_id,
            asset_id,
            actor,
            reason="removed_at_source",
            cause=TrashCause.SOURCE_REMOVED,
        )
    except (AssetNotFoundForTrash, LifecycleRefused):
        # Gone or purging between the read and the command: nothing to trash.
        return None


def _restore(repo, tenant_id: str, asset_id: str, actor: str) -> TrashResult | None:
    try:
        return restore_from_trash(
            repo, tenant_id, asset_id, actor, only_cause=TrashCause.SOURCE_REMOVED
        )
    except (AssetNotFoundForTrash, LifecycleRefused):
        return None


def _rename(repo, tenant_id: str, asset_id: str, actor: str, title: str) -> TrashResult | None:
    """Make ``title`` the asset's title; a no-op unless the asset is active and differs."""
    try:
        return rename_asset(repo, tenant_id, asset_id, actor, expected_rev=None, title=title)
    except (AssetNotFoundForTrash, LifecycleRefused):
        # Not active (archived, trashed): the name is applied when the asset is active
        # again, by the next report or the restore.
        return None
