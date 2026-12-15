"""The FGAC identities of Search's saved-match workers: own roles, own index, least privilege."""

from __future__ import annotations

import pytest

from constants import SearchService, ServiceIdentity


@pytest.fixture(scope="module")
def categories() -> dict:
    from stacks.data_plane_stack import search_saved_match_fgac_categories

    return {c.name: c for c in search_saved_match_fgac_categories()}


def test_one_category_per_worker(categories):
    assert set(categories) == set(SearchService.FGAC_CATEGORIES_SAVED_MATCH)
    assert len(categories) == 2


def test_both_are_tagged_for_the_search_stack():
    for name in SearchService.FGAC_CATEGORIES_SAVED_MATCH:
        assert ServiceIdentity.BY_OPENSEARCH_CATEGORY[name] == "SearchServiceStack"


def test_they_reach_only_the_saved_match_indexes(categories):
    for name, category in categories.items():
        assert category.index_patterns == ["saved-matches_*"], name
        assert category.read_only_index_patterns == [], name
        assert not category.content_index_patterns, name


def test_they_create_write_and_read_but_never_manage(categories):
    for name, category in categories.items():
        assert category.allowed_actions == ["create_index", "write", "read"], name
        assert "manage" not in category.allowed_actions, name


def test_they_own_no_templates_or_indices(categories):
    for category in categories.values():
        assert category.index_templates == [] and category.indices == []


def test_the_pattern_matches_the_name_the_backend_builds_and_no_other_pattern_does():
    import re
    from fnmatch import fnmatch
    from pathlib import Path

    source = (
        Path(__file__).resolve().parents[3] / "backend/src/search/infra/saved_match_mapping.py"
    ).read_text()
    prefix = re.search(r'INDEX_PREFIX = "([^"]+)"', source).group(1)
    assert f"{prefix}*" == SearchService.SAVED_MATCH_INDEX_PATTERN

    name = f"{prefix}tnt_0123456789abcdef"
    assert fnmatch(name, SearchService.SAVED_MATCH_INDEX_PATTERN)
    # The query path's `search-*` and the content families must not reach it.
    for other in ("search-*", "assets_*", "segments_*", "entities_*", "vectors_*"):
        assert not fnmatch(name, other), other


class TestTheEvaluatorIdentity:
    @pytest.fixture(scope="class")
    def category(self):
        from stacks.data_plane_stack import search_saved_match_evaluator_fgac_category

        return search_saved_match_evaluator_fgac_category()

    def test_it_is_tagged_for_the_search_stack(self):
        name = SearchService.FGAC_CATEGORY_SAVED_MATCH_EVALUATE
        assert ServiceIdentity.BY_OPENSEARCH_CATEGORY[name] == "SearchServiceStack"

    def test_it_reads_the_percolator_index_and_nothing_it_can_write(self, category):
        assert category.index_patterns == ["saved-matches_*"]
        assert category.allowed_actions == ["read"]
        assert not category.content_index_patterns
        assert category.index_templates == [] and category.indices == []

    def test_it_reads_the_assets_and_entities_read_aliases_only(self, category):
        assert category.read_only_index_patterns == ["assets_*_read", "entities_*_read"]
        from fnmatch import fnmatch

        for physical in ("assets_tnt_0123456789abcdef_r001", "vectors_tnt_0123456789abcdef_read"):
            assert not any(fnmatch(physical, p) for p in category.read_only_index_patterns)
        assert (
            any(
                fnmatch("segments_tnt_0123456789abcdef_read", p)
                for p in category.read_only_index_patterns
            )
            is False
        )

    def test_it_is_distinct_from_the_registration_workers(self):
        assert SearchService.FGAC_CATEGORY_SAVED_MATCH_EVALUATE not in (
            SearchService.FGAC_CATEGORIES_SAVED_MATCH
        )


def test_the_backfill_worker_reads_only_the_content_read_aliases():
    from fnmatch import fnmatch

    from stacks.data_plane_stack import search_saved_match_backfill_fgac_categories

    (category,) = search_saved_match_backfill_fgac_categories()
    assert category.name == SearchService.FGAC_CATEGORY_SAVED_MATCH_BACKFILL
    assert ServiceIdentity.BY_OPENSEARCH_CATEGORY[category.name] == "SearchServiceStack"
    assert category.allowed_actions == ["read"]
    assert sorted(category.index_patterns) == [
        "assets_*_read",
        "entities_*_read",
        "segments_*_read",
    ]
    assert category.read_only_index_patterns == [] and not category.content_index_patterns
    assert category.index_templates == [] and category.indices == []

    def reaches(name: str) -> bool:
        return any(fnmatch(name, pattern) for pattern in category.index_patterns)

    assert reaches("assets_tnt_0123456789abcdef_read")
    assert reaches("entities_tnt_0123456789abcdef_read")
    # Not a write alias, a physical index, vectors, or the percolator index.
    for name in (
        "assets_tnt_0123456789abcdef_write",
        "assets_tnt_0123456789abcdef_r0001",
        "vectors_tnt_0123456789abcdef_read",
        "saved-matches_tnt_0123456789abcdef",
    ):
        assert not reaches(name), name


class TestTheErasureIdentity:
    """Search's tenant-erasure worker deletes percolator indexes and does nothing else there."""

    @pytest.fixture(scope="class")
    def category(self):
        from stacks.data_plane_stack import search_saved_match_erasure_fgac_category

        return search_saved_match_erasure_fgac_category()

    def test_it_is_tagged_for_the_search_stack(self):
        name = SearchService.FGAC_CATEGORY_SAVED_MATCH_ERASURE
        assert ServiceIdentity.BY_OPENSEARCH_CATEGORY[name] == "SearchServiceStack"

    def test_it_holds_delete_on_the_percolator_indexes_and_nothing_else(self, category):
        assert category.index_patterns == ["saved-matches_*"]
        # The ``create_index``, ``write`` and ``read`` groups carry no ``indices:admin/delete``,
        # and ``manage`` carries every ``indices:admin/*``: the one action is named.
        assert category.allowed_actions == ["indices:admin/delete"]
        assert not category.read_only_index_patterns
        assert not category.content_index_patterns
        assert category.index_templates == [] and category.indices == []

    def test_it_is_not_one_of_the_registrars_so_their_roles_stay_without_delete(self, category):
        assert category.name not in SearchService.FGAC_CATEGORIES_SAVED_MATCH

    def test_it_is_registered_in_the_data_plane(self):
        from pathlib import Path

        source = (
            Path(__file__).resolve().parents[2] / "stacks" / "data_plane_stack.py"
        ).read_text()
        assert "search_saved_match_erasure_fgac_category()" in source
