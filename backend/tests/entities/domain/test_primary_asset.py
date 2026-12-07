"""Table tests for the primary-asset selection rules (domain/primary_asset.py).

Pure functions over ``list_relationships`` output: which rows count as asset
links, which asset gets promoted when the primary is unlinked, and what counts
as "linked" for the explicit-set validation.

"""

from domain.primary_asset import (
    asset_link_rows,
    choose_promoted_asset,
    linked_asset_ids,
    promotion_candidates,
)


def _asset_link(asset_id: str, created_at: str, relationship_id: str = "rel-x") -> dict:
    return {
        "relationship_id": relationship_id,
        "relationship_type": "depicts",
        "source_id": asset_id,
        "source_type": "asset",
        "target_id": "e-1",
        "target_type": "person",
        "direction": "incoming",
        "created_at": created_at,
    }


def _entity_link(source_id: str = "e-2") -> dict:
    return {
        "relationship_id": "rel-e",
        "relationship_type": "memberOf",
        "source_id": source_id,
        "source_type": "person",
        "target_id": "e-1",
        "target_type": "organization",
        "direction": "incoming",
        "created_at": "2026-01-01T00:00:00+00:00",
    }


class TestAssetLinkRows:
    def test_filters_to_asset_sourced_rows_only(self):
        rows = [_entity_link(), _asset_link("a-1", "2026-01-02T00:00:00+00:00")]
        assert [r["source_id"] for r in asset_link_rows(rows)] == ["a-1"]

    def test_empty_listing_yields_empty(self):
        assert asset_link_rows([]) == []


class TestChoosePromotedAsset:
    def test_oldest_link_wins(self):
        rows = [
            _asset_link("a-new", "2026-03-01T00:00:00+00:00"),
            _asset_link("a-old", "2026-01-01T00:00:00+00:00"),
            _asset_link("a-mid", "2026-02-01T00:00:00+00:00"),
        ]
        assert choose_promoted_asset(rows) == "a-old"

    def test_relationship_id_breaks_created_at_ties_deterministically(self):
        same_instant = "2026-01-01T00:00:00+00:00"
        rows = [
            _asset_link("a-b", same_instant, relationship_id="rel-b"),
            _asset_link("a-a", same_instant, relationship_id="rel-a"),
        ]
        assert choose_promoted_asset(rows) == "a-a"

    def test_entity_links_never_promote(self):
        assert choose_promoted_asset([_entity_link()]) is None

    def test_no_remaining_links_clears(self):
        assert choose_promoted_asset([]) is None


class TestLinkedAssetIds:
    def test_distinct_asset_ids(self):
        rows = [
            _asset_link("a-1", "2026-01-01T00:00:00+00:00", relationship_id="rel-1"),
            _asset_link("a-1", "2026-01-02T00:00:00+00:00", relationship_id="rel-2"),
            _asset_link("a-2", "2026-01-03T00:00:00+00:00", relationship_id="rel-3"),
            _entity_link(),
        ]
        assert linked_asset_ids(rows) == {"a-1", "a-2"}


class TestChoosePromotedAssetExcludesTheDeletedLink:
    """The unlink path lists remaining links AFTER the delete commits.

    That Query is eventually consistent, so the deleted row can still be in the
    result — and being the primary's own link it is often the OLDEST, so it wins
    the selection. The conditional re-point then asks for ``expected == new`` and
    succeeds, leaving the entity pointing at a link that no longer exists. Both
    automatic writers refuse to touch a primary they did not set, so nothing ever
    repairs it. This needs no concurrency, only a stale read.
    """

    def test_the_stale_deleted_row_is_not_promoted(self):
        # Exactly the shape a stale read returns: the just-deleted oldest link is
        # still present alongside the survivor.
        rows = [
            _asset_link("a-unlinked", "2026-01-01T00:00:00+00:00", relationship_id="rel-gone"),
            _asset_link("a-survivor", "2026-01-02T00:00:00+00:00", relationship_id="rel-keep"),
        ]

        # Without the exclusion the oldest — the deleted one — wins.
        assert choose_promoted_asset(rows) == "a-unlinked"
        # With it, the survivor is promoted.
        assert choose_promoted_asset(rows, exclude_relationship_id="rel-gone") == "a-survivor"

    def test_clears_when_the_stale_row_was_the_only_link(self):
        rows = [_asset_link("a-only", "2026-01-01T00:00:00+00:00", relationship_id="rel-gone")]

        # `None` clears the primary. Returning "a-only" here is the bug in its
        # purest form: the entity would point at its own deleted link.
        assert choose_promoted_asset(rows, exclude_relationship_id="rel-gone") is None

    def test_excludes_by_RELATIONSHIP_id_not_by_asset_id(self):
        """One asset, two links, one removed — the asset is still linked.

        Excluding by asset id would clear a primary that is still perfectly
        valid, which is a different bug in the opposite direction.
        """
        rows = [
            _asset_link("a-twice", "2026-01-01T00:00:00+00:00", relationship_id="rel-gone"),
            _asset_link("a-twice", "2026-01-05T00:00:00+00:00", relationship_id="rel-keep"),
        ]

        assert choose_promoted_asset(rows, exclude_relationship_id="rel-gone") == "a-twice"

    def test_absent_or_empty_exclusion_is_a_no_op(self):
        rows = [_asset_link("a-1", "2026-01-01T00:00:00+00:00", relationship_id="rel-1")]

        assert choose_promoted_asset(rows) == "a-1"
        assert choose_promoted_asset(rows, exclude_relationship_id=None) == "a-1"
        assert choose_promoted_asset(rows, exclude_relationship_id="") == "a-1"


class TestPromotionCandidates:
    """The full preference order the tombstone/repair paths walk.

    Unlike ``choose_promoted_asset`` they cannot take a single answer: the
    preferred candidate may itself be dead (trashed earlier, purged, or a
    fabricated id), and only the caller can check liveness — so the pure
    function returns every candidate, oldest link first, and the caller
    promotes the first live one.
    """

    def test_orders_distinct_assets_oldest_link_first(self):
        rows = [
            _asset_link("a-new", "2026-03-01T00:00:00+00:00", relationship_id="rel-3"),
            _asset_link("a-old", "2026-01-01T00:00:00+00:00", relationship_id="rel-1"),
            _asset_link("a-mid", "2026-02-01T00:00:00+00:00", relationship_id="rel-2"),
        ]
        assert promotion_candidates(rows) == ["a-old", "a-mid", "a-new"]

    def test_an_asset_linked_twice_appears_once_ranked_by_its_oldest_link(self):
        rows = [
            _asset_link("a-twice", "2026-01-05T00:00:00+00:00", relationship_id="rel-2"),
            _asset_link("a-other", "2026-01-03T00:00:00+00:00", relationship_id="rel-3"),
            _asset_link("a-twice", "2026-01-01T00:00:00+00:00", relationship_id="rel-1"),
        ]
        assert promotion_candidates(rows) == ["a-twice", "a-other"]

    def test_excludes_by_ASSET_id_every_link_at_once(self):
        """The dual of choose_promoted_asset's by-relationship exclusion.

        When the asset ITSELF is tombstoned, both of its links are equally
        unpromotable — excluding one relationship would leave the other to win.
        """
        rows = [
            _asset_link("a-dead", "2026-01-01T00:00:00+00:00", relationship_id="rel-1"),
            _asset_link("a-dead", "2026-01-02T00:00:00+00:00", relationship_id="rel-2"),
            _asset_link("a-live", "2026-01-03T00:00:00+00:00", relationship_id="rel-3"),
        ]
        assert promotion_candidates(rows, exclude_asset_id="a-dead") == ["a-live"]

    def test_relationship_id_breaks_created_at_ties(self):
        same_instant = "2026-01-01T00:00:00+00:00"
        rows = [
            _asset_link("a-b", same_instant, relationship_id="rel-b"),
            _asset_link("a-a", same_instant, relationship_id="rel-a"),
        ]
        assert promotion_candidates(rows) == ["a-a", "a-b"]

    def test_entity_links_never_appear(self):
        assert promotion_candidates([_entity_link()]) == []

    def test_first_candidate_agrees_with_choose_promoted_asset(self):
        """The two selection functions must never diverge on the preferred pick."""
        rows = [
            _asset_link("a-new", "2026-03-01T00:00:00+00:00", relationship_id="rel-3"),
            _asset_link("a-old", "2026-01-01T00:00:00+00:00", relationship_id="rel-1"),
        ]
        assert promotion_candidates(rows)[0] == choose_promoted_asset(rows)

    def test_empty_and_fully_excluded_yield_empty(self):
        assert promotion_candidates([]) == []
        rows = [_asset_link("a-only", "2026-01-01T00:00:00+00:00")]
        assert promotion_candidates(rows, exclude_asset_id="a-only") == []
