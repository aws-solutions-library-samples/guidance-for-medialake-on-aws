"""One multi-search across every channel — and what happens when one of them fails.

The gateway is where the dangerous conversion happens: an OpenSearch sub-response error
is *already* shaped like an empty result set (it just has no ``hits``), so the default
behaviour of any naive reader is to treat a broken channel as an empty one. Every test
here pins the conversion in the other direction.

Two request-shape assertions look pedantic and are not:

* the URL must be the **top-level** ``/_msearch``, because qualifying it with the joined
  index list makes ONE missing index 404 the WHOLE call — collapsing per-channel
  granularity into the all-or-nothing answer the fan-out exists to avoid;
* ``ignore_unavailable`` must be absent, because it converts a missing index into a
  successful response with zero hits, which is precisely the disguise being stripped.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from domain.channel_execution import AllChannelsUnavailable, ChannelState
from domain.exceptions import FgacDenialError, OpenSearchError
from infra import search_gateway
from infra.search_gateway import ChannelRequest

_GATEWAY = "infra.search_gateway"
_T = "tnt_0000000000000001"
_ASSETS = f"assets_{_T}_read"
_SEGMENTS = f"segments_{_T}_read"


def _execute(requests, **kwargs):
    return search_gateway.execute_channels(requests, tenant_id=_T, **kwargs)


def _scoped(kind: str, body: dict) -> dict:
    """A channel body as content_indexes sends it: tenant and kind terms around it."""
    out = {k: v for k, v in body.items() if k != "query"}
    clauses = {"filter": [{"term": {"tenant_id": _T}}, {"term": {"document_kind": kind}}]}
    if "query" in body:
        clauses["must"] = [body["query"]]
    out["query"] = {"bool": clauses}
    return out


def _hit(doc_id: str, *, score: float = 9.1, sort: list | None = None) -> dict:
    return {
        "_source": {"doc_id": doc_id, "document_kind": "asset", "asset_id": doc_id},
        "_score": score,
        "sort": sort if sort is not None else [score, doc_id],
    }


def _ok_response(*doc_ids: str, total: int = 0, aggregations: dict | None = None) -> dict:
    return {
        "hits": {
            "hits": [_hit(d) for d in doc_ids],
            "total": {"value": total or len(doc_ids)},
        },
        **({"aggregations": aggregations} if aggregations else {}),
    }


def _error_response(error_type: str, reason: str = "", *, status: int = 404) -> dict:
    return {"error": {"type": error_type, "reason": reason}, "status": status}


def _asset_request(body: dict | None = None) -> ChannelRequest:
    return ChannelRequest(
        channel_id="assets",
        projection="asset",
        index=_ASSETS,
        body=body or {"size": 10, "query": {}},
    )


def _segment_request(body: dict | None = None) -> ChannelRequest:
    return ChannelRequest(
        channel_id="segments",
        projection="segment",
        index=_SEGMENTS,
        body=body or {"size": 10, "query": {}},
    )


def _client_returning(*responses):
    client = MagicMock()
    client.msearch.return_value = {"responses": list(responses)}
    return client


class TestOneRoundTrip:
    def test_all_channels_go_in_one_msearch(self):
        """N channels, ONE network hop. The cluster runs the sub-requests concurrently,
        which is the only reason fan-out is affordable at all."""
        client = _client_returning(_ok_response("a1"), _ok_response("s1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            _execute([_asset_request(), _segment_request()])
        assert client.msearch.call_count == 1
        assert client.search.call_count == 0

    def test_the_payload_interleaves_header_and_body_in_request_order(self):
        client = _client_returning(_ok_response("a1"), _ok_response("s1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            _execute([_asset_request({"size": 7}), _segment_request({"size": 9})])
        payload = client.msearch.call_args.kwargs["body"]
        # Each channel reads its own kind through the tenant's alias, scoped by
        # content_indexes to the tenant and the kind.
        assert payload == [
            {"index": _ASSETS},
            _scoped("asset", {"size": 7}),
            {"index": _SEGMENTS},
            _scoped("segment", {"size": 9}),
        ]

    def test_the_url_is_not_index_qualified(self):
        """A joined index in the URL makes one missing index fail the whole call, which
        is exactly the all-or-nothing outcome per-channel reporting removes. The search
        API Lambda runs as the ``search`` FGAC category role, granted domain-wide, so the
        top-level path is permitted."""
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            _execute([_asset_request()])
        assert "index" not in client.msearch.call_args.kwargs

    def test_ignore_unavailable_is_never_set(self):
        """It would turn a missing index into a successful empty response — the disguise
        this whole path exists to strip off."""
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            _execute([_asset_request()])
        payload = client.msearch.call_args.kwargs["body"]
        for entry in payload:
            assert "ignore_unavailable" not in entry


class TestOutcomeExtraction:
    def test_documents_scores_sorts_and_total_are_extracted(self):
        client = _client_returning(_ok_response("a1", "a2", total=57))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert [d["asset_id"] for d in outcome.documents] == ["a1", "a2"]
        assert outcome.scores == (9.1, 9.1)
        assert outcome.sort_values == ([9.1, "a1"], [9.1, "a2"])
        assert outcome.total == 57

    def test_aggregations_are_carried(self):
        client = _client_returning(
            _ok_response("a1", aggregations={"fld-tags": {"buckets": [{"key": "x"}]}})
        )
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert outcome.aggregations == {"fld-tags": {"buckets": [{"key": "x"}]}}

    def test_the_score_rides_on_the_document_by_default(self):
        """RRF ignores scores, but a fused row whose per-channel scores are unknowable is
        unfalsifiable, and the score is what explains ordering WITHIN a channel."""
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert outcome.documents[0]["score"] == 9.1

    def test_include_score_false_leaves_the_source_untouched(self):
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()], include_score=False)
        assert "score" not in outcome.documents[0]

    def test_a_highlight_is_carried(self):
        response = _ok_response("a1")
        response["hits"]["hits"][0]["highlight"] = {"title": ["<em>concert</em>"]}
        client = _client_returning(response)
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert outcome.documents[0]["highlight"] == {"title": ["<em>concert</em>"]}

    def test_an_empty_channel_is_ok_not_unavailable(self):
        """Zero rows from a healthy index is an ANSWER. Marking it unavailable would
        report an empty library as an outage."""
        client = _client_returning(_ok_response())
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert outcome.state is ChannelState.OK
        assert outcome.documents == ()


class TestAFailedChannelIsNamedNotEmptied:
    def test_a_missing_index_is_reported_per_channel(self):
        """The failure this whole story exists for: the other channel returns rows, the
        response looks healthy, and recall has silently halved."""
        client = _client_returning(
            _ok_response("a1"),
            _error_response(
                "index_not_found_exception", "no such index [segments_tnt_0000000000000001_read]"
            ),
        )
        with patch(f"{_GATEWAY}._client", return_value=client):
            assets, segments = _execute([_asset_request(), _segment_request()])
        assert assets.searched is True
        assert segments.searched is False
        assert segments.reason == "indexMissing"
        assert segments.documents == ()

    def test_a_security_exception_is_distinguished_from_a_missing_index(self):
        """They share a status family and have opposite fixes: an incomplete deploy
        versus a misgranted role."""
        client = _client_returning(
            _ok_response("a1"),
            _error_response(
                "security_exception", "no permissions for [indices:data/read]", status=403
            ),
        )
        with patch(f"{_GATEWAY}._client", return_value=client):
            _assets, segments = _execute([_asset_request(), _segment_request()])
        assert segments.reason == "channelForbidden"

    def test_any_other_error_is_reported_as_a_channel_error(self):
        client = _client_returning(
            _ok_response("a1"),
            _error_response(
                "search_phase_execution_exception", "field [x] is not text", status=400
            ),
        )
        with patch(f"{_GATEWAY}._client", return_value=client):
            _assets, segments = _execute([_asset_request(), _segment_request()])
        assert segments.reason == "channelErrored"
        assert "not text" in segments.detail

    def test_an_error_status_without_an_error_object_still_fails(self):
        client = _client_returning(_ok_response("a1"), {"status": 500})
        with patch(f"{_GATEWAY}._client", return_value=client):
            _assets, segments = _execute([_asset_request(), _segment_request()])
        assert segments.searched is False
        assert segments.detail == "status 500"

    def test_a_non_dict_response_fails_that_channel(self):
        client = _client_returning(_ok_response("a1"), "unexpected")
        with patch(f"{_GATEWAY}._client", return_value=client):
            _assets, segments = _execute([_asset_request(), _segment_request()])
        assert segments.searched is False
        assert "str" in segments.detail


class TestPositionalAttribution:
    def test_outcomes_come_back_in_request_order(self):
        """Not completion order and not dict order. Fusion tie-breaks on channel order,
        so two identical requests fused in different orders would paginate differently."""
        client = _client_returning(_ok_response("s1"), _ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            outcomes = _execute([_segment_request(), _asset_request()])
        assert [o.channel_id for o in outcomes] == ["segments", "assets"]

    def test_a_short_response_array_fails_the_unanswered_channels(self):
        """Responses are matched to channels POSITIONALLY. Consuming a short array would
        attribute one channel's hits to another — a plausible, wrong answer."""
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            assets, segments = _execute([_asset_request(), _segment_request()])
        assert assets.searched is True
        assert segments.reason == "responseMissing"

    def test_a_long_response_array_is_refused_outright(self):
        """More responses than requests breaks the only thing tying a response to a
        channel. Guessing which to drop is worse than failing."""
        client = _client_returning(_ok_response("a1"), _ok_response("s1"), _ok_response("x1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(OpenSearchError, match="positionally"):
                _execute([_asset_request(), _segment_request()])

    def test_a_missing_responses_array_is_refused(self):
        client = MagicMock()
        client.msearch.return_value = {}
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(OpenSearchError, match="responses"):
                _execute([_asset_request()])


class TestSkippedChannels:
    def test_a_skipped_channel_is_never_dispatched(self):
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            _execute(
                [
                    _asset_request(),
                    ChannelRequest(
                        channel_id="vectors",
                        projection="segment",
                        index=_SEGMENTS,
                        skip_reason="semanticRetrievalUnavailable",
                    ),
                ]
            )
        payload = client.msearch.call_args.kwargs["body"]
        assert payload == [{"index": _ASSETS}, _scoped("asset", {"size": 10, "query": {}})]

    def test_a_skipped_channel_keeps_its_position(self):
        """A skipped channel absent from the plan is indistinguishable from one that was
        never declared."""
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            outcomes = _execute(
                [
                    ChannelRequest(
                        channel_id="vectors",
                        projection="segment",
                        index=_SEGMENTS,
                        skip_reason="semanticOff",
                    ),
                    _asset_request(),
                ]
            )
        assert [o.channel_id for o in outcomes] == ["vectors", "assets"]
        assert outcomes[0].state is ChannelState.SKIPPED

    def test_no_dispatch_at_all_skips_the_round_trip(self):
        client = MagicMock()
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(AllChannelsUnavailable):
                _execute(
                    [
                        ChannelRequest(
                            channel_id="v",
                            projection="segment",
                            index="i",
                            skip_reason="semanticOff",
                        )
                    ]
                )
        assert client.msearch.call_count == 0

    def test_a_channel_that_is_neither_runnable_nor_explained_is_a_bug(self):
        """It would vanish from the plan silently, which is the one thing a plan must
        never do."""
        with pytest.raises(ValueError, match="no body and no skip reason"):
            _execute([ChannelRequest(channel_id="mystery", projection="asset", index=_ASSETS)])


class TestNothingSearchedRaises:
    def test_every_channel_failing_inside_a_successful_msearch_raises(self):
        client = _client_returning(
            _error_response("index_not_found_exception", "no such index"),
            _error_response("index_not_found_exception", "no such index"),
        )
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(AllChannelsUnavailable) as exc:
                _execute([_asset_request(), _segment_request()])
        assert exc.value.reasons == ("indexMissing", "indexMissing")

    def test_a_transport_failure_marks_every_channel_then_raises(self):
        """A total outage and a total set of channel failures reach the caller as ONE
        condition, so a caller cannot get two different responses for the same
        user-visible situation."""
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.msearch.side_effect = OpenSearchException("connection refused")
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(AllChannelsUnavailable) as exc:
                _execute([_asset_request(), _segment_request()])
        assert exc.value.reasons == ("transportFailed", "transportFailed")
        assert [o.channel_id for o in exc.value.outcomes] == ["assets", "segments"]

    def test_a_top_level_authorization_failure_is_not_a_channel_fact(self):
        """The role was refused outright. Reporting it as "these channels degraded" would
        name the wrong problem and send an operator to look at index provisioning."""
        from opensearchpy.exceptions import AuthorizationException

        client = MagicMock()
        client.msearch.side_effect = AuthorizationException(403, "forbidden")
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(FgacDenialError):
                _execute([_asset_request()])


class TestResultShapingIsSharedWithTheSingleIndexPath:
    def test_result_of_produces_the_query_path_dict(self):
        client = _client_returning(_ok_response("a1", "a2", total=57))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        result = search_gateway.result_of(outcome, page_size=2)
        assert set(result) == {"items", "next_cursor", "sort_values", "total", "facets", "counts"}
        assert result["total"] == 57
        assert [i["asset_id"] for i in result["items"]] == ["a1", "a2"]

    def test_a_full_page_emits_a_cursor(self):
        client = _client_returning(_ok_response("a1", "a2"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert search_gateway.result_of(outcome, page_size=2)["next_cursor"]

    def test_a_short_page_emits_no_cursor(self):
        client = _client_returning(_ok_response("a1"))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        assert search_gateway.result_of(outcome, page_size=2)["next_cursor"] is None

    def test_facets_are_shaped_identically_to_the_single_index_path(self):
        """Two copies of the distinct-asset correction would drift, and the same query
        would then report two different numbers depending on how it was routed."""
        from domain.query_builder import FACET_ASSET_COUNT_AGG

        aggregations = {
            "fld-tags": {
                "buckets": [{"key": "concert", "doc_count": 9, FACET_ASSET_COUNT_AGG: {"value": 3}}]
            }
        }
        client = _client_returning(_ok_response("a1", aggregations=aggregations))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        bucket = search_gateway.result_of(outcome, page_size=1)["facets"]["fld-tags"]["buckets"][0]
        assert bucket["count"] == 3
        assert bucket["documentCount"] == 9

    def test_a_boolean_bucket_offers_true_and_false_not_one_and_zero(self):
        """A boolean `terms` agg keys its buckets 1/0; only `key_as_string` says true/false.

        The bucket value is what the panel sends back as a selection, and a boolean field
        refuses `"1"`, so offering the numeric key made every boolean facet unselectable.
        """
        from domain.query_builder import FACET_ASSET_COUNT_AGG

        aggregations = {
            "fld-flag": {
                "buckets": [
                    {"key": 1, "key_as_string": "true", "doc_count": 4},
                    {"key": 0, "key_as_string": "false", "doc_count": 2},
                ]
            },
            # A date bucket carries `key_as_string` too, and keeps its key: switching it
            # would change the value every existing date facet sends.
            "fld-day": {
                "buckets": [
                    {
                        "key": 1760659200000,
                        "key_as_string": "2025-10-17T00:00:00.000Z",
                        "doc_count": 1,
                        FACET_ASSET_COUNT_AGG: {"value": 1},
                    }
                ]
            },
        }
        client = _client_returning(_ok_response("a1", aggregations=aggregations))
        with patch(f"{_GATEWAY}._client", return_value=client):
            (outcome,) = _execute([_asset_request()])
        facets = search_gateway.result_of(outcome, page_size=1)["facets"]
        assert [b["value"] for b in facets["fld-flag"]["buckets"]] == ["true", "false"]
        assert facets["fld-day"]["buckets"][0]["value"] == 1760659200000


class TestTheSingleIndexQueryPathIsRetired:
    def test_execute_query_is_gone(self):
        """It had no caller left once the route fanned out, and it carried a branch that
        returned an empty page for a missing index — defensible with one index and
        indefensible now. Keeping it would leave a second, more forgiving way into the
        same query path."""
        assert not hasattr(search_gateway, "execute_query")

    def test_a_missing_index_on_the_only_channel_is_a_failure_not_an_empty_page(self):
        """The behaviour that replaced the tolerant branch. A freshly provisioned
        environment now reads as a provisioning failure naming the index, which is what it
        is — rather than as an empty corpus, which is what it looked like."""
        client = _client_returning(
            _error_response(
                "index_not_found_exception", "no such index [assets_tnt_0000000000000001_read]"
            )
        )
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(AllChannelsUnavailable) as exc:
                _execute([_asset_request()])
        assert exc.value.reasons == ("indexMissing",)

    def test_suggestions_still_tolerate_a_missing_index(self):
        """Deliberate asymmetry: an empty typeahead does not change what a user concludes
        about their library, whereas an empty result set does. Failing the filter picker
        closed on a fresh environment would cost usability for no gain in honesty."""
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.msearch.side_effect = OpenSearchException("index_not_found_exception")
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.suggest_values(tenant_id=_T, physical_field="tags_kw") == []


class TestFetchingPageDocumentsById:
    """The other half of a materialized result set: the cache stores identities, so a HIT
    has ids and has to fetch the documents to render a page.

    One ``ids`` search per kind on the read alias, never ``mget``: a cached page then
    cannot render a document of another tenant or kind, or a trashed one.
    """

    def _client(self, *responses):
        client = MagicMock()
        client.search.side_effect = [{"hits": {"hits": list(hits)}} for hits in responses]
        return client

    @staticmethod
    def _hit(doc_id: str, source: dict | None = None) -> dict:
        hit: dict = {"_id": doc_id}
        hit["_source"] = source if source is not None else {"asset_id": doc_id}
        return hit

    def test_documents_come_back_keyed_by_id(self):
        client = self._client([self._hit("d1"), self._hit("d2")])
        with patch(f"{_GATEWAY}._client", return_value=client):
            found = search_gateway.fetch_documents([(_ASSETS, "d1"), (_ASSETS, "d2")])
        assert set(found) == {"d1", "d2"}
        assert found["d1"]["asset_id"] == "d1"

    def test_one_ids_search_per_kind_scoped_to_tenant_kind_and_lifecycle(self):
        client = self._client([self._hit(f"d{i}") for i in range(5)])
        with patch(f"{_GATEWAY}._client", return_value=client):
            search_gateway.fetch_documents([(_ASSETS, f"d{i}") for i in range(5)])
        assert client.search.call_count == 1
        assert client.mget.call_count == 0
        call = client.search.call_args.kwargs
        assert call["index"] == _ASSETS
        query = call["body"]["query"]["bool"]
        assert query["filter"][:2] == [
            {"term": {"tenant_id": _T}},
            {"term": {"document_kind": "asset"}},
        ]
        assert query["must"] == [{"ids": {"values": [f"d{i}" for i in range(5)]}}]
        # Trash and purging documents are never rendered from a cached page.
        assert query["must_not"]

    def test_a_heterogeneous_page_reads_each_kind_from_its_own_alias(self):
        client = self._client([self._hit("a1")], [self._hit("s1")])
        with patch(f"{_GATEWAY}._client", return_value=client):
            found = search_gateway.fetch_documents([(_ASSETS, "a1"), (_SEGMENTS, "s1")])
        assert set(found) == {"a1", "s1"}
        searched = [
            (c.kwargs["index"], c.kwargs["body"]["query"]["bool"]["filter"][1])
            for c in client.search.call_args_list
        ]
        assert searched == [
            (_ASSETS, {"term": {"document_kind": "asset"}}),
            (_SEGMENTS, {"term": {"document_kind": "segment"}}),
        ]

    def test_duplicate_refs_are_requested_once(self):
        client = self._client([self._hit("d1")])
        with patch(f"{_GATEWAY}._client", return_value=client):
            search_gateway.fetch_documents([(_ASSETS, "d1"), (_ASSETS, "d1")])
        ids = client.search.call_args.kwargs["body"]["query"]["bool"]["must"][0]["ids"]
        assert ids == {"values": ["d1"]}

    def test_an_empty_request_makes_no_call(self):
        client = MagicMock()
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.fetch_documents([]) == {}
        assert client.search.call_count == 0

    def test_a_ref_outside_the_content_indexes_is_refused(self):
        """Refs are built from a channel's alias; any other name is a bug, not a miss."""
        with pytest.raises(OpenSearchError, match="not a tenant's content read alias"):
            search_gateway.fetch_documents([("asset-search-read", "d1")])

    def test_a_missing_document_is_omitted_not_faked(self):
        """A row cached ten minutes ago whose document has been deleted genuinely no longer
        exists. Rendering it would show a deleted asset; a placeholder would be worse. The
        page is short and the CALLER names the difference."""
        client = self._client([self._hit("d1")])
        with patch(f"{_GATEWAY}._client", return_value=client):
            found = search_gateway.fetch_documents([(_ASSETS, "d1"), (_ASSETS, "gone")])
        assert set(found) == {"d1"}
        assert isinstance(found, dict)

    def test_include_score_states_that_the_fetch_does_not_score(self):
        client = self._client([self._hit("d1")])
        with patch(f"{_GATEWAY}._client", return_value=client):
            found = search_gateway.fetch_documents([(_ASSETS, "d1")], include_score=True)
        assert found["d1"]["score"] is None

    def test_a_missing_index_returns_nothing_rather_than_raising(self):
        """A cached ordering whose index has since been rebuilt is a stale-cache event, and
        re-running the pipeline is the right answer."""
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.search.side_effect = OpenSearchException("index_not_found_exception")
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.fetch_documents([(_ASSETS, "d1")]) == {}

    def test_another_opensearch_error_raises(self):
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.search.side_effect = OpenSearchException("cluster_block_exception")
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(OpenSearchError):
                search_gateway.fetch_documents([(_ASSETS, "d1")])

    def test_a_forbidden_fetch_is_an_fgac_denial(self):
        from opensearchpy.exceptions import AuthorizationException

        client = MagicMock()
        client.search.side_effect = AuthorizationException(403, "forbidden")
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(FgacDenialError):
                search_gateway.fetch_documents([(_ASSETS, "d1")])
