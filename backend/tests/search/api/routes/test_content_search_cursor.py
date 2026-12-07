"""The pagination cursor carries an OFFSET, and nothing else.

Two decisions are pinned here, and both are about what the cursor must NOT contain.

**Not a ``search_after`` tuple.** A fused ordering is not any index's sort order, so no
sort tuple from any channel can resume it — which is precisely why the relevance regime
materializes the ordering instead. A cursor that carried a sort tuple would
imply an index could resume a fused order.

**Not the cache key.** The key is always recomputed from the request. A cursor carrying it
would let a client page through an ordering whose key they did not derive, and since the key
hashes the tenant, a forged cursor would be a cross-tenant read. An offset is meaningless
outside the key it is used with, which is what makes it safe to hand out.

A malformed cursor serves page 1 rather than erroring: bookmarked and hand-edited URLs
exist, and a 400 on one is a worse outcome than starting over.

"""

from __future__ import annotations

from routes.content_search import _decode_offset

from shared_utilities import encode_cursor


class TestCursorRoundTrip:
    def test_a_cursor_this_endpoint_emits_decodes_back(self):
        assert _decode_offset(encode_cursor({"offset": 48})) == 48

    def test_an_absent_cursor_is_page_one(self):
        assert _decode_offset(None) == 0
        assert _decode_offset("") == 0

    def test_a_malformed_cursor_serves_page_one_instead_of_erroring(self):
        assert _decode_offset("not-a-real-cursor") == 0
        assert _decode_offset("!!!!") == 0

    def test_a_cursor_without_an_offset_is_page_one(self):
        assert _decode_offset(encode_cursor({"something": "else"})) == 0

    def test_a_numeric_string_offset_is_accepted(self):
        """JSON round-trips through a transport that may stringify numbers; refusing one
        would make page 2 unreachable for a client that did nothing wrong."""
        assert _decode_offset(encode_cursor({"offset": "48"})) == 48

    def test_a_non_numeric_offset_is_page_one(self):
        assert _decode_offset(encode_cursor({"offset": "not-a-number"})) == 0
        assert _decode_offset(encode_cursor({"offset": [1, 2]})) == 0

    def test_a_negative_offset_is_clamped_to_page_one(self):
        """Not an error: a hand-edited cursor must not 500, and page 1 is the honest
        interpretation of a nonsensical position."""
        assert _decode_offset(encode_cursor({"offset": -10})) == 0


class TestWhatTheCursorDoesNotCarry:
    def test_a_legacy_search_after_cursor_serves_page_one(self):
        """A cursor from the pre-fusion regime carries `after`, not `offset`. Serving page 1
        is correct: its sort tuple cannot resume a fused ordering, and pretending otherwise
        would page from a position that means nothing in the new order."""
        assert _decode_offset(encode_cursor({"after": [9.1, "d3"]})) == 0

    def test_a_cursor_carrying_a_key_is_ignored(self):
        """The key is recomputed from the request. Honouring one from the cursor would let a
        forged cursor name an ordering the caller never derived — and the key hashes the
        tenant."""
        assert _decode_offset(encode_cursor({"key": "someone-elses-ordering"})) == 0
