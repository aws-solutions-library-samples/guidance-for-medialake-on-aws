"""Every request input that changes membership or order keys the materialized ordering.

The domain test (``tests/search/domain/test_result_set.py``) proves the key
function hashes each argument; this proves the ROUTE passes each one, which is where the
gaps were: ``rerank`` was hashed but never passed, and ``mergeMoments`` was neither — so
page 2 of an unmerged list could be served from the merged ordering of the same query.

Each case posts a baseline body and a variant, captures the ``result_set_key`` call the
route makes, and asserts the variant does (or, for presentation-only inputs, does not)
change it.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest
from domain.result_set import result_set_key

from tests.search.api.routes.test_content_search_route import (
    TAGS,
    _post,
    _segments_profile,
    wired,  # noqa: F401 — pytest fixture
)

_BASE = {"q": "concert", "pageSize": 24}


def _key_for(body: dict) -> str:
    """The key the route derives for ``body`` — computed by the real function, captured."""
    with patch("routes.content_search.result_set_key", side_effect=result_set_key) as spy:
        resp = _post(body)
    assert resp["statusCode"] == 200, resp["body"]
    assert spy.call_count == 1, "the relevance path must derive exactly one key"
    return result_set_key(**spy.call_args.kwargs)


@pytest.fixture
def merging_profile(wired):  # noqa: F811
    store, _gateway = wired
    store.list_profiles.return_value = [_segments_profile()]
    return wired


class TestInputsThatChangeTheOrderingKeyIt:
    @pytest.mark.parametrize(
        "variant",
        [
            pytest.param({"q": "festival"}, id="q"),
            pytest.param({"filters": {"values": {TAGS: ["live"]}}}, id="filters"),
            pytest.param({"includeDeleted": True}, id="includeDeleted"),
        ],
    )
    def test_the_variant_gets_its_own_ordering(self, wired, variant):  # noqa: F811
        assert _key_for({**_BASE, **variant}) != _key_for(_BASE)

    def test_switching_moment_merging_off_gets_its_own_ordering(self, merging_profile):
        """Merging removes rows before fusion: the two lists have different members."""
        assert _key_for({**_BASE, "mergeMoments": False}) != _key_for(_BASE)

    def test_the_route_passes_the_profiles_rerank_stage(self, wired):  # noqa: F811
        with patch("routes.content_search.result_set_key", return_value="k") as key:
            _post(_BASE)
        assert "rerank" in key.call_args.kwargs
        assert key.call_args.kwargs["rerank"] is not None


class TestSemanticKeysOnTheResolvedRequest:
    def test_a_semantic_request_the_profile_cannot_honour_shares_the_lexical_ordering(
        self,
        wired,  # noqa: F811
    ):
        """The key hashes what RAN, not what was asked: this lexical-only profile offers no
        toggle, so `semantic: true` resolves off and runs the same lanes as the baseline."""
        assert _key_for({**_BASE, "semantic": True}) == _key_for(_BASE)


class TestPresentationOnlyInputsDoNot:
    """Paging within one materialized set is the reason the set exists."""

    @pytest.mark.parametrize(
        "variant",
        [
            pytest.param({"pageSize": 5}, id="pageSize"),
            # `fields` changes the payload, not the ordering. It stays in the FRONTEND query
            # key because the response differs; the backend set is shared.
            pytest.param({"fields": ["title"]}, id="fields"),
        ],
    )
    def test_the_variant_shares_the_ordering(self, wired, variant):  # noqa: F811
        assert _key_for({**_BASE, **variant}) == _key_for(_BASE)

    def test_empty_filter_members_share_the_ordering(self, wired):  # noqa: F811
        """`{"values": {}}` and no filters compile to the same query."""
        assert _key_for({**_BASE, "filters": {"values": {}, "ranges": {}}}) == _key_for(_BASE)
