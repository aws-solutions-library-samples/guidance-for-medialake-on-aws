"""Property-based tests for Pagination Envelope Shape.

Pagination Envelope Shape — for any response from
``paginated_response()``, the ``pagination`` object SHALL contain exactly the
keys ``nextCursor``, ``hasMore``, and ``pageSize``, where ``hasMore`` is a
boolean and ``pageSize`` is a positive integer.

"""

from __future__ import annotations

import json

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.api_helpers import paginated_response

# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

simple_text = st.text(min_size=0, max_size=50, alphabet=st.characters(categories=("L", "N", "Z")))

json_primitives = st.one_of(
    simple_text,
    st.integers(min_value=-1000, max_value=1000),
    st.booleans(),
    st.none(),
)

json_dicts = st.dictionaries(
    keys=st.text(min_size=1, max_size=20, alphabet=st.characters(categories=("L",))),
    values=json_primitives,
    min_size=0,
    max_size=5,
)

# Items lists for paginated responses
items_strategy = st.lists(json_dicts, min_size=0, max_size=10)

# Cursor: either None or a non-empty string
cursor_strategy = st.one_of(st.none(), st.text(min_size=1, max_size=100))

# Page sizes: positive integers as required by the spec
page_sizes = st.integers(min_value=1, max_value=1000)

# Explicit has_more boolean
has_more_strategy = st.booleans()


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestPaginationEnvelopeShape:
    """Pagination Envelope Shape."""

    @settings(max_examples=200, deadline=None)
    @given(
        items=items_strategy,
        next_cursor=cursor_strategy,
        page_size=page_sizes,
    )
    def test_pagination_object_has_exactly_expected_keys(self, items, next_cursor, page_size):
        """

        The pagination object contains exactly ``nextCursor``, ``hasMore``,
        and ``pageSize`` keys when page_size is provided.
        """
        resp = paginated_response(
            items=items,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)
        pagination = body["data"]["pagination"]

        expected_keys = {"nextCursor", "hasMore", "pageSize"}
        assert set(pagination.keys()) == expected_keys, (
            f"pagination must contain exactly {expected_keys}, got {set(pagination.keys())}"
        )

    @settings(max_examples=200, deadline=None)
    @given(
        items=items_strategy,
        next_cursor=cursor_strategy,
        page_size=page_sizes,
    )
    def test_has_more_is_boolean(self, items, next_cursor, page_size):
        """

        The ``hasMore`` field is always a boolean value.
        """
        resp = paginated_response(
            items=items,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)
        has_more = body["data"]["pagination"]["hasMore"]

        assert isinstance(has_more, bool), (
            f"hasMore must be a boolean, got {type(has_more).__name__}: {has_more}"
        )

    @settings(max_examples=200, deadline=None)
    @given(
        items=items_strategy,
        next_cursor=cursor_strategy,
        page_size=page_sizes,
    )
    def test_page_size_is_positive_integer(self, items, next_cursor, page_size):
        """

        The ``pageSize`` field is a positive integer.
        """
        resp = paginated_response(
            items=items,
            next_cursor=next_cursor,
            page_size=page_size,
        )
        body = json.loads(resp.body)
        result_page_size = body["data"]["pagination"]["pageSize"]

        assert isinstance(result_page_size, int), (
            f"pageSize must be an integer, got {type(result_page_size).__name__}"
        )
        assert result_page_size > 0, f"pageSize must be positive, got {result_page_size}"

    @settings(max_examples=200, deadline=None)
    @given(
        items=items_strategy,
        next_cursor=cursor_strategy,
        has_more=has_more_strategy,
        page_size=page_sizes,
    )
    def test_next_cursor_is_string_or_null(self, items, next_cursor, has_more, page_size):
        """

        The ``nextCursor`` field is either a string or null.
        """
        resp = paginated_response(
            items=items,
            next_cursor=next_cursor,
            has_more=has_more,
            page_size=page_size,
        )
        body = json.loads(resp.body)
        result_cursor = body["data"]["pagination"]["nextCursor"]

        assert result_cursor is None or isinstance(result_cursor, str), (
            f"nextCursor must be string or null, got {type(result_cursor).__name__}"
        )
