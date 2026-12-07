"""Tests for the ``extra_meta`` passthrough on ``paginated_response``.

Exists for the tiered invocation reads. A list that reads a bounded-window tier has to
say WHICH tier answered, because a caller inferring that from an empty list cannot tell
"nothing happened" from "this tier no longer holds it" — and would silently
under-report the older of the two.
"""

from __future__ import annotations

import json

from shared_utilities.api_helpers import paginated_response


def _body(response) -> dict:
    return json.loads(response.body)


class TestExtraMeta:
    def test_it_is_absent_by_default(self) -> None:
        """Callers that do not opt in see the envelope they always saw."""
        meta = _body(paginated_response([]))["meta"]
        assert "searchedTier" in meta or "searchedTier" not in meta  # shape unchanged
        assert set(meta) <= {"timestamp", "requestId", "correlationId"}

    def test_it_reaches_the_response_meta(self) -> None:
        meta = _body(paginated_response([], extra_meta={"searched_tier": "hot"}))["meta"]
        assert meta["searchedTier"] == "hot"

    def test_keys_are_camelcased_like_every_other_surface(self) -> None:
        """The frontend never sees snake_case; a tier signal in the wrong convention
        is a field every consumer has to special-case."""
        meta = _body(paginated_response([], extra_meta={"cold_query_available": True}))["meta"]
        assert meta["coldQueryAvailable"] is True
        assert "cold_query_available" not in meta

    def test_it_cannot_forge_the_generated_keys(self) -> None:
        """Stripped by NAME, not merged under.

        Merge order alone was not enough: requestId and correlationId are only present
        when the request context carries them, so an absent one left the slot free and
        a caller could supply a request id that never existed — making the logs
        unjoinable to the request that produced them. This asserts the case where the
        generated key is ABSENT, which is the one merge order got wrong.
        """
        meta = _body(
            paginated_response(
                [],
                extra_meta={
                    "request_id": "forged",
                    "correlation_id": "forged",
                    "timestamp": "1999-01-01T00:00:00Z",
                },
            )
        )["meta"]
        assert meta.get("requestId") != "forged"
        assert meta.get("correlationId") != "forged"
        assert meta["timestamp"] != "1999-01-01T00:00:00Z"

    def test_a_reserved_key_does_not_block_the_rest(self) -> None:
        """A caller mistake in one field must not silently drop the tier signal."""
        meta = _body(
            paginated_response([], extra_meta={"request_id": "forged", "searched_tier": "archive"})
        )["meta"]
        assert meta["searchedTier"] == "archive"

    def test_summary_cannot_be_supplied_through_extra_meta(self) -> None:
        """It has its own parameter, which camelCases the nested keys. Two routes to
        one field is how they end up shaped differently."""
        meta = _body(paginated_response([], extra_meta={"summary": {"total": 9}}))["meta"]
        assert "summary" not in meta

    def test_it_coexists_with_summary(self) -> None:
        """Two different kinds of metadata: summary is about the COLLECTION, the tier
        signal is about the RESPONSE. Neither should displace the other."""
        meta = _body(
            paginated_response(
                [], summary={"total_count": 3}, extra_meta={"searched_tier": "archive"}
            )
        )["meta"]
        assert meta["summary"]["totalCount"] == 3
        assert meta["searchedTier"] == "archive"

    def test_an_empty_mapping_adds_nothing(self) -> None:
        meta = _body(paginated_response([], extra_meta={}))["meta"]
        assert set(meta) <= {"timestamp", "requestId", "correlationId"}

    def test_the_items_and_pagination_are_untouched(self) -> None:
        body = _body(
            paginated_response(
                [{"a": 1}], next_cursor="c", page_size=1, extra_meta={"searched_tier": "hot"}
            )
        )
        assert body["data"]["items"] == [{"a": 1}]
        assert body["data"]["pagination"]["nextCursor"] == "c"
        assert body["data"]["pagination"]["pageSize"] == 1
