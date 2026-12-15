"""What each lifecycle event does to Collections' rows — pure Python over the ports.

Design: ``openwiki/records/specs/collections-redesign/design.md`` (Items → Lifecycle, Lifecycle
consumers). Every action here is a replay-safe loop over an index query:

* Candidates come from a key query on ``by-ref``, ``by-owner`` or ``by-grantee`` and are paged
  with the repository's resume token. Nothing scans, and nothing holds a whole result in memory.
* Each row is changed by its own conditional write (see the repositories). A row that no longer
  matches (already moved, already gone, changed by someone else) is skipped, so a redelivered
  event, a second event for the same subject and an index that lags behind the table all end in
  the same rows.
* The service publishes nothing. ``CollectionItemRemoved`` and ``CollectionOwnerChanged`` leave
  through the relay, which reads the row changes written here.
* A failure on one row raises after the loop has tried the rest of its page, so the event
  retries and only the rows still wrong are done again. ``should_stop`` lets the handler give
  up before the function times out (the event retries, the finished rows are skipped).
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field

from aws_lambda_powertools import Logger
from domain import lifecycle as cmd
from domain.errors import CollectionNotFoundError, VersionConflictError
from domain.models import GranteeKind, ItemKind, ItemRef, Owner, OwnerKind
from domain.ports import CoverFallback, FavoriteCleaner, LifecycleCollections, LifecycleItems

logger = Logger(child=True)

PAGE_SIZE = 100


class OutOfTimeError(RuntimeError):
    """The handler's time budget is spent. The event is retried; finished rows are skipped."""


class RowFailuresError(RuntimeError):
    """Some rows could not be changed. The event is retried for them."""

    def __init__(self, failures: list[str]) -> None:
        super().__init__(f"{len(failures)} rows failed: {failures[:5]}")
        self.failures = failures


@dataclass
class Summary:
    """What one event did, for logs and metrics."""

    counts: Counter[str] = field(default_factory=Counter)

    def add(self, name: str, n: int = 1) -> None:
        self.counts[name] += n


class LifecycleService:
    """The lifecycle use cases for one tenant."""

    def __init__(
        self,
        tenant_id: str,
        *,
        items: LifecycleItems,
        collections: LifecycleCollections,
        covers: CoverFallback,
        favorites: FavoriteCleaner,
        should_stop: Callable[[], bool] = lambda: False,
        page_size: int = PAGE_SIZE,
    ) -> None:
        self._tenant_id = tenant_id
        self._items = items
        self._collections = collections
        self._covers = covers
        self._favorites = favorites
        self._should_stop = should_stop
        self._page_size = page_size

    # --- dispatch ---

    def handle(self, command: cmd.Command) -> Summary:
        """Run one parsed event. Raises when any row failed or the time budget ran out."""
        if command.tenant_id != self._tenant_id:
            raise ValueError("command belongs to another tenant")
        if isinstance(command, cmd.AssetGone):
            return self.item_subject_gone(f"ASSET#{command.asset_id}", command)
        if isinstance(command, cmd.EntityGone):
            return self.item_subject_gone(f"ENTITY#{command.entity_id}", command)
        if isinstance(command, cmd.EntityMerged):
            return self.entity_merged(command)
        if isinstance(command, cmd.MemberRemoved):
            return self.member_removed(command)
        if isinstance(command, cmd.UserDeleted):
            return self.user_deleted(command)
        if isinstance(command, cmd.TeamDeleted):
            return self.team_deleted(command)
        raise TypeError(f"unhandled command {type(command).__name__}")

    def _check_time(self) -> None:
        if self._should_stop():
            raise OutOfTimeError("lifecycle time budget spent")

    # --- items ---

    def item_subject_gone(self, ref_key: str, command: cmd.Command) -> Summary:
        """Remove every item of an asset (the asset, its segments) or of an entity.

        Each removal is a repository ``purge``: the row is deleted whatever it holds, and the
        relay turns the change into ``CollectionItemRemoved`` when the item was present. For an
        asset, every collection that held it also gets the cover fallback, so a slot that showed
        the asset goes back to ``auto``.
        """
        summary = Summary()
        failures: list[str] = []
        touched: list[str] = []
        token = None
        while True:
            self._check_time()
            page = self._items.list_by_ref(ref_key, limit=self._page_size, token=token)
            for location in page.items:
                try:
                    result = self._items.purge(location.collection_id, location.ref_key)
                except Exception as exc:  # noqa: BLE001 - keep going, report the row
                    logger.warning("Item cleanup failed", exc_info=True)
                    failures.append(f"{location.collection_id}/{location.ref_key}: {exc}")
                    continue
                summary.add("items_removed" if result.changed else "items_already_gone")
                if location.collection_id not in touched:
                    touched.append(location.collection_id)
            token = page.next_token
            if token is None:
                break
        if ref_key.startswith("ASSET#"):
            asset_id = ref_key.removeprefix("ASSET#")
            for collection_id in touched:
                try:
                    slots = self._covers.asset_removed(collection_id, asset_id, actor=command.actor)
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Cover fallback failed", exc_info=True)
                    failures.append(f"{collection_id}/cover: {exc}")
                    continue
                summary.add("covers_reset", len(slots))
        if failures:
            raise RowFailuresError(failures)
        return summary

    def entity_merged(self, command: cmd.EntityMerged) -> Summary:
        """Point the merged-away entity's items at the surviving entity."""
        summary = Summary()
        failures: list[str] = []
        old_key = f"ENTITY#{command.merged_entity_id}"
        survivor = ItemRef(
            kind=ItemKind.ENTITY,
            ref_key=f"ENTITY#{command.canonical_entity_id}",
            ref={"kind": "entity", "entityId": command.canonical_entity_id},
        )
        token = None
        while True:
            self._check_time()
            page = self._items.list_by_ref(old_key, limit=self._page_size, token=token)
            for location in page.items:
                if location.ref_key != old_key:
                    continue
                try:
                    moved = self._items.merge_item(
                        location.collection_id, old_key, survivor, actor=command.actor
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Item merge failed", exc_info=True)
                    failures.append(f"{location.collection_id}/{old_key}: {exc}")
                    continue
                summary.add("items_repointed" if moved else "items_already_gone")
            token = page.next_token
            if token is None:
                break
        if failures:
            raise RowFailuresError(failures)
        return summary

    # --- owners and grants ---

    def _rehome(
        self, old: Owner, new: Owner, *, reason: str, actor: str, summary: Summary
    ) -> list[str]:
        """Give every collection ``old`` owns to ``new``. Returns the failures."""
        failures: list[str] = []
        token = None
        while True:
            self._check_time()
            page = self._collections.list_by_owner(old, limit=self._page_size, token=token)
            for collection_id in page.items:
                try:
                    self._collections.change_owner(
                        collection_id, new, updated_by=actor, expected_owner=old, reason=reason
                    )
                except CollectionNotFoundError:
                    summary.add("owners_skipped")
                except VersionConflictError:
                    # The owner guard failed: a replay, a lagging index, or a transfer made in
                    # between. Whoever owns it now stays the owner.
                    summary.add("owners_skipped")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Owner change failed", exc_info=True)
                    failures.append(f"{collection_id}/owner: {exc}")
                else:
                    summary.add("owners_changed")
            token = page.next_token
            if token is None:
                return failures

    def _drop_grants(
        self, kind: GranteeKind, grantee_id: str, *, actor: str, reason: str, summary: Summary
    ) -> list[str]:
        """Delete every grant held by ``grantee_id`` and its by-grantee rows."""
        failures: list[str] = []
        token = None
        while True:
            self._check_time()
            page = self._collections.list_by_grantee(grantee_id, limit=self._page_size, token=token)
            for collection_id in page.items:
                try:
                    removed = self._collections.remove_grant(
                        collection_id, kind, grantee_id, updated_by=actor, reason=reason
                    )
                    if removed:
                        summary.add("grants_removed")
                    else:
                        # The index row outlived its grant (an interrupted earlier write).
                        self._collections.remove_grantee_row(collection_id, grantee_id)
                        summary.add("grant_rows_cleaned")
                except CollectionNotFoundError:
                    self._collections.remove_grantee_row(collection_id, grantee_id)
                    summary.add("grant_rows_cleaned")
                except Exception as exc:  # noqa: BLE001
                    logger.warning("Grant cleanup failed", exc_info=True)
                    failures.append(f"{collection_id}/grant: {exc}")
            token = page.next_token
            if token is None:
                return failures

    def _tenant_owner(self) -> Owner:
        return Owner(kind=OwnerKind.TENANT, id=self._tenant_id)

    def member_removed(self, command: cmd.MemberRemoved) -> Summary:
        """The user's collections go to ``transfer_to`` / the remover; their grants and favorites go.

        With no usable new owner (none named, or it is the removed user) the collections become
        tenant-owned, exactly as for a deleted user.
        """
        summary = Summary()
        new_id = command.new_owner_id
        if not new_id or new_id == command.user_id:
            new = self._tenant_owner()
        else:
            new = Owner(kind=OwnerKind.USER, id=new_id)
        failures = self._rehome(
            Owner(kind=OwnerKind.USER, id=command.user_id),
            new,
            reason="member_removed",
            actor=command.actor,
            summary=summary,
        )
        failures += self._drop_grants(
            GranteeKind.USER,
            command.user_id,
            actor=command.actor,
            reason="member_removed",
            summary=summary,
        )
        summary.add("favorites_removed", self._favorites.delete_all(command.user_id))
        if failures:
            raise RowFailuresError(failures)
        return summary

    def user_deleted(self, command: cmd.UserDeleted) -> Summary:
        """Collections still owned by the user become tenant-owned (orphaned); their grants go.

        Grants held by other people on those collections stay.
        """
        summary = Summary()
        failures = self._rehome(
            Owner(kind=OwnerKind.USER, id=command.user_id),
            self._tenant_owner(),
            reason="user_deleted",
            actor=command.actor,
            summary=summary,
        )
        failures += self._drop_grants(
            GranteeKind.USER,
            command.user_id,
            actor=command.actor,
            reason="user_deleted",
            summary=summary,
        )
        summary.add("favorites_removed", self._favorites.delete_all(command.user_id))
        if failures:
            raise RowFailuresError(failures)
        return summary

    def team_deleted(self, command: cmd.TeamDeleted) -> Summary:
        """Collections owned by the team become tenant-owned; grants to the team are deleted."""
        summary = Summary()
        failures = self._rehome(
            Owner(kind=OwnerKind.TEAM, id=command.team_id),
            self._tenant_owner(),
            reason="team_deleted",
            actor=command.actor,
            summary=summary,
        )
        failures += self._drop_grants(
            GranteeKind.TEAM,
            command.team_id,
            actor=command.actor,
            reason="team_deleted",
            summary=summary,
        )
        if failures:
            raise RowFailuresError(failures)
        return summary
