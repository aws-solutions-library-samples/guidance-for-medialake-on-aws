"""Default implementations of the lifecycle consumer's own ports."""

from __future__ import annotations

from infra.repositories import CollectionRepository


class ConditionalCoverFallback:
    """Rewrites the cover slots that show a deleted asset to ``auto``.

    One conditional update per slot (see ``CollectionRepository.reset_cover_slots``). The cover
    ticket may replace this with an implementation that also reclaims upload objects.
    """

    def __init__(self, collections: CollectionRepository) -> None:
        self._collections = collections

    def asset_removed(self, collection_id: str, asset_id: str, *, actor: str) -> list[str]:
        return self._collections.reset_cover_slots(collection_id, asset_id, updated_by=actor)
