"""Offset paging for the V2 catalog list routes.

The property that matters is the one whose absence shipped: ``nextCursor`` and ``hasMore`` must
never disagree. All five catalog list routes reported ``hasMore`` from a slice and passed no
cursor, so a caller received ``{"nextCursor": null, "hasMore": true}`` — "there is more and there
is no way to ask for it". On a fresh deployment the seeded catalog is 59 fields against a default
page size of 50, so nine platform fields were unreachable through the API from the moment the
environment came up, and the response looked well-formed while saying it.

"""

from __future__ import annotations

import pytest
from paging import OFFSET_CURSOR_KEY, decode_offset, offset_page

from shared_utilities import encode_cursor
from shared_utilities.exceptions import ValidationError

_ITEMS = [f"i{n}" for n in range(59)]


class TestTheCursorAndHasMoreCanNeverDisagree:
    def test_a_full_page_with_more_behind_it_carries_a_cursor(self):
        page, cursor, has_more = offset_page(_ITEMS, offset=0, page_size=50)
        assert len(page) == 50
        assert has_more is True
        assert cursor is not None

    def test_the_cursor_resumes_exactly_where_the_page_ended(self):
        """The nine fields that used to be unreachable."""
        _page, cursor, _ = offset_page(_ITEMS, offset=0, page_size=50)
        page2, cursor2, has_more2 = offset_page(_ITEMS, offset=decode_offset(cursor), page_size=50)
        assert page2 == _ITEMS[50:]
        assert len(page2) == 9
        assert has_more2 is False
        assert cursor2 is None

    def test_paging_all_the_way_through_yields_every_item_exactly_once(self):
        seen: list[str] = []
        cursor = None
        for _ in range(20):  # bounded so a non-terminating cursor fails rather than hangs
            page, cursor, has_more = offset_page(_ITEMS, offset=decode_offset(cursor), page_size=7)
            seen.extend(page)
            if not has_more:
                break
        assert seen == _ITEMS

    def test_a_final_exact_page_reports_no_more(self):
        """`offset + len(page) < len(items)` rather than `len(page) == page_size`: a list whose
        length is an exact multiple of the page size would otherwise advertise a page that turns
        out to be empty."""
        page, cursor, has_more = offset_page(_ITEMS[:14], offset=7, page_size=7)
        assert len(page) == 7
        assert has_more is False
        assert cursor is None

    def test_an_empty_list_has_no_cursor(self):
        assert offset_page([], offset=0, page_size=50) == ([], None, False)

    def test_an_offset_past_the_end_is_an_empty_final_page(self):
        """A caller holding a cursor into a list that has since shrunk should see "no more
        rows", not a failure."""
        assert offset_page(_ITEMS, offset=500, page_size=50) == ([], None, False)


class TestDecodeOffset:
    def test_no_cursor_is_the_first_page(self):
        assert decode_offset(None) == 0
        assert decode_offset("") == 0

    def test_a_round_trip(self):
        assert decode_offset(encode_cursor({OFFSET_CURSOR_KEY: 42})) == 42

    def test_undecodable_is_refused(self):
        with pytest.raises(ValidationError):
            decode_offset("not-base64-@@@")

    def test_a_foreign_cursor_is_refused_rather_than_read_as_zero(self):
        """A DynamoDB key cursor decodes fine as JSON. Defaulting it to 0 would serve page 1
        forever, and a client looping on `nextCursor` would never terminate or learn why."""
        with pytest.raises(ValidationError):
            decode_offset(encode_cursor({"PK": "TENANT#t-1", "SK": "FIELD#fld-1"}))

    @pytest.mark.parametrize("bad", [-1, "3", 1.5, True, None])
    def test_a_non_negative_integer_offset_is_required(self, bad):
        """`True` included deliberately: it is an `int` in Python, and accepting it would make
        a boolean cursor payload read as offset 1."""
        with pytest.raises(ValidationError):
            decode_offset(encode_cursor({OFFSET_CURSOR_KEY: bad}))
