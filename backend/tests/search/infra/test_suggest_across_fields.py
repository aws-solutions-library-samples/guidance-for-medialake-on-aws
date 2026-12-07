"""Multi-field value suggestion — the value-first half of the inline value picker.

A user types ``@mp4`` and the picker says which field that value belongs to, instead of
making them name ``fld-system-asset-format`` first. Field ids are opaque minted ids that
nobody types from memory, so this is the completion people actually reach for.

It is only affordable as **one** request. A profile may declare a dozen suggestible fields,
and a call per field would put a dozen requests behind every debounce interval, per user —
which is what makes value-first completion unaffordable rather than merely slower. So the
assertion that carries this module is `test_issues_exactly_one_search`.

"""

from __future__ import annotations

from unittest.mock import MagicMock, patch

import pytest
from infra import search_gateway
from infra.search_gateway import FgacDenialError, OpenSearchError

_GATEWAY = "infra.search_gateway"

FORMAT = "fld-system-asset-format"
TAGS = "fld-system-asset-tags"
SHOT = "fld-system-segment-shot-type"

FIELDS = {FORMAT: "format", TAGS: "tags.keyword"}


_T = "tnt_0000000000000001"


def _client(aggregations: dict, *more: dict) -> MagicMock:
    """One ``msearch`` answer per kind read; by default only the first carries buckets."""
    client = MagicMock()
    client.msearch.return_value = {
        "responses": [{"aggregations": aggregations}, *({"aggregations": m} for m in more)]
    }
    return client


def _body(client: MagicMock) -> dict:
    """The first sub-request's body (every kind gets the same aggregations)."""
    return client.msearch.call_args.kwargs["body"][1]


def _buckets(*keys: str) -> dict:
    return {"buckets": [{"key": k, "doc_count": 1} for k in keys]}


def _call(client: MagicMock, **over):
    kwargs = {"tenant_id": "tnt_0000000000000001", "physical_fields": FIELDS, **over}
    with patch(f"{_GATEWAY}._client", return_value=client):
        return search_gateway.suggest_values_across_fields(**kwargs)


class TestOneRoundTrip:
    def test_issues_exactly_one_msearch(self):
        """The whole reason this function exists rather than a loop over `suggest_values`."""
        client = _client({FORMAT: _buckets("mp4"), TAGS: _buckets("live")})
        _call(client)
        assert client.msearch.call_count == 1

    def test_sends_one_terms_aggregation_per_field(self):
        client = _client({})
        _call(client)
        body = _body(client)
        assert set(body["aggs"]) == {FORMAT, TAGS}
        assert body["aggs"][FORMAT]["terms"]["field"] == "format"
        assert body["aggs"][TAGS]["terms"]["field"] == "tags.keyword"

    def test_fetches_no_documents(self):
        client = _client({})
        _call(client)
        assert _body(client)["size"] == 0

    def test_short_circuits_without_touching_opensearch_when_no_fields_are_bound(self):
        client = _client({})
        assert _call(client, physical_fields={}) == {}
        assert client.msearch.call_count == 0


class TestTenantIsolation:
    def test_filters_on_the_caller_tenant_and_each_kind(self):
        client = _client({})
        _call(client, tenant_id="tnt_0000000000000042")
        payload = client.msearch.call_args.kwargs["body"]
        assert payload[0] == {"index": "assets_tnt_0000000000000042_read"}
        for body in payload[1::2]:
            assert {"term": {"tenant_id": "tnt_0000000000000042"}} in body["query"]["bool"][
                "filter"
            ]

    def test_an_invalid_tenant_never_reaches_opensearch(self):
        from shared_utilities.content_indexes import InvalidTenantError

        client = _client({})
        with pytest.raises(InvalidTenantError):
            _call(client, tenant_id="t-42")
        assert client.msearch.call_count == 0


class TestPrefixMatching:
    def test_anchors_the_prefix_at_the_start(self):
        client = _client({})
        _call(client, prefix="mp")
        for agg in _body(client)["aggs"].values():
            assert agg["terms"]["include"] == "[mM][pP].*"

    def test_escapes_lucene_operators_in_the_prefix(self):
        """`include` is a Lucene regexp, not a Python one. An unescaped `@` is ANYSTRING, so
        a prefix of `john@` would match every value in the field — a wrong answer that looks
        like a working, if oddly generous, autocomplete."""
        client = _client({})
        _call(client, prefix="john@")
        include = _body(client)["aggs"][FORMAT]["terms"]["include"]
        assert include == "[jJ][oO][hH][nN]\\@.*"

    def test_matches_the_prefix_in_any_case(self):
        """`MP` must offer `mp4`: the reader should not need to know how a value is stored."""
        import re

        client = _client({})
        _call(client, prefix="MP4")
        include = _body(client)["aggs"][FORMAT]["terms"]["include"]
        assert include == "[mM][pP]4.*"
        # Lucene's character classes read like Python's here.
        assert all(re.fullmatch(include, v) for v in ("mp4", "MP4", "Mp4-hd"))
        assert not re.fullmatch(include, "mov")

    def test_omits_include_entirely_without_a_prefix(self):
        client = _client({})
        _call(client)
        assert "include" not in _body(client)["aggs"][FORMAT]["terms"]

    @pytest.mark.parametrize("limit", [1, 7, 50])
    def test_applies_the_limit_per_field(self, limit):
        client = _client({})
        _call(client, limit=limit)
        for agg in _body(client)["aggs"].values():
            assert agg["terms"]["size"] == limit


class TestTheResponseShape:
    def test_groups_values_by_field_id(self):
        client = _client({FORMAT: _buckets("mp4", "mov"), TAGS: _buckets("live")})
        assert _call(client) == {FORMAT: ["mp4", "mov"], TAGS: ["live"]}

    def test_omits_a_field_with_no_matching_values(self):
        """An empty list and an absent key mean the same thing to a caller, and the absent
        key is cheaper to render — the picker never has to filter out empty groups."""
        client = _client({FORMAT: _buckets("mp4"), TAGS: _buckets()})
        assert _call(client) == {FORMAT: ["mp4"]}

    def test_omits_a_field_the_response_did_not_answer_for(self):
        # A field mapped in no targeted index contributes no aggregation at all.
        client = _client({FORMAT: _buckets("mp4")})
        assert _call(client) == {FORMAT: ["mp4"]}

    def test_drops_a_null_bucket_key_rather_than_offering_it_as_a_value(self):
        client = _client({FORMAT: {"buckets": [{"key": None}, {"key": "mp4"}]}})
        assert _call(client) == {FORMAT: ["mp4"]}

    def test_returns_nothing_when_the_response_carries_no_aggregations(self):
        client = MagicMock()
        client.msearch.return_value = {"responses": [{}]}
        assert _call(client) == {}


class TestFieldsInDifferentKinds:
    """A `terms` aggregation over a field absent from a kind contributes no buckets rather
    than failing, which is what lets every kind be read in one ``msearch``."""

    def test_reads_the_kinds_the_caller_names(self):
        client = _client({}, {})
        _call(client, projections=("asset", "segment"))
        payload = client.msearch.call_args.kwargs["body"]
        assert payload[0::2] == [
            {"index": f"assets_{_T}_read"},
            {"index": f"segments_{_T}_read"},
        ]

    def test_reads_every_kind_by_default(self):
        client = _client({}, {}, {})
        _call(client)
        assert len(client.msearch.call_args.kwargs["body"]) == 6

    def test_a_segment_field_and_an_asset_field_merge_across_kinds(self):
        client = _client({FORMAT: _buckets("mp4")}, {SHOT: _buckets("wide")})
        out = _call(
            client,
            physical_fields={FORMAT: "format", SHOT: "shot_type"},
            projections=("asset", "segment"),
        )
        assert out == {FORMAT: ["mp4"], SHOT: ["wide"]}
        assert client.msearch.call_count == 1

    def test_an_unprovisioned_kind_contributes_nothing(self):
        client = MagicMock()
        client.msearch.return_value = {
            "responses": [
                {"aggregations": {FORMAT: _buckets("mp4")}},
                {"error": {"type": "index_not_found_exception"}, "status": 404},
            ]
        }
        out = _call(client, projections=("asset", "segment"))
        assert out == {FORMAT: ["mp4"]}


class TestFailureModes:
    def test_a_missing_index_yields_nothing_rather_than_failing(self):
        """Same deliberate asymmetry as the single-field path: an empty typeahead does not
        change what a user concludes about their library, whereas an empty result set does."""
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.msearch.side_effect = OpenSearchException(404, "index_not_found_exception")
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert (
                search_gateway.suggest_values_across_fields(
                    tenant_id="tnt_0000000000000001", physical_fields=FIELDS
                )
                == {}
            )

    def test_an_fgac_denial_is_raised_not_swallowed(self):
        """Tolerating a missing index must not become tolerating an authorization failure —
        those answer different questions and one of them is a 403."""
        from opensearchpy.exceptions import AuthorizationException

        client = MagicMock()
        client.msearch.side_effect = AuthorizationException(403, "forbidden")
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(FgacDenialError):
                search_gateway.suggest_values_across_fields(
                    tenant_id="tnt_0000000000000001", physical_fields=FIELDS
                )

    def test_any_other_opensearch_error_is_raised(self):
        from opensearchpy.exceptions import OpenSearchException

        client = MagicMock()
        client.msearch.side_effect = OpenSearchException(429, "circuit_breaking_exception")
        with patch(f"{_GATEWAY}._client", return_value=client):
            with pytest.raises(OpenSearchError):
                search_gateway.suggest_values_across_fields(
                    tenant_id="tnt_0000000000000001", physical_fields=FIELDS
                )


class TestRecordTelemetry:
    """The write is fire-and-forget, and that tolerance is the whole contract.

    `record_telemetry` is called from a route that has ALREADY served the user's request. An
    unwritable event must cost the event, not the response — so every failure path returns
    `False` rather than raising, and the caller reports `recorded: false` honestly instead of
    claiming a success.

    The same tolerance is why the index mapping is `dynamic: strict` and why the provisioner
    converges the live write index: a silent write means a rejected document is invisible, so the
    shape has to be wrong loudly at deploy time or not at all.
    """

    _ALIAS = "search-telemetry-write"

    def _env(self, monkeypatch, alias=_ALIAS):
        if alias is None:
            monkeypatch.delenv("SEARCH_TELEMETRY_WRITE_ALIAS", raising=False)
        else:
            monkeypatch.setenv("SEARCH_TELEMETRY_WRITE_ALIAS", alias)

    def test_writes_to_the_write_alias_not_a_concrete_index(self, monkeypatch):
        # ISM rolls the stream; a pinned index name would keep writing to a rolled-over
        # generation until someone noticed.
        self._env(monkeypatch)
        client = MagicMock()
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.record_telemetry({"kind": "impression"}) is True
        assert client.index.call_args.kwargs["index"] == self._ALIAS

    def test_requests_no_refresh(self, monkeypatch):
        """Nothing reads this back to serve a request, so a refresh per event would be latency
        spent on an index only bulk analysis reads."""
        self._env(monkeypatch)
        client = MagicMock()
        with patch(f"{_GATEWAY}._client", return_value=client):
            search_gateway.record_telemetry({"kind": "click"})
        assert "refresh" not in client.index.call_args.kwargs

    def test_does_nothing_when_the_stream_is_not_provisioned(self, monkeypatch):
        """A developer environment without the telemetry index is a supported posture, and
        warning once per search would be noise."""
        self._env(monkeypatch, alias=None)
        client = MagicMock()
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.record_telemetry({"kind": "impression"}) is False
        assert client.index.call_count == 0

    def test_an_empty_alias_is_treated_as_unprovisioned(self, monkeypatch):
        self._env(monkeypatch, alias="")
        client = MagicMock()
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.record_telemetry({"kind": "impression"}) is False
        assert client.index.call_count == 0

    @pytest.mark.parametrize(
        "error",
        [
            pytest.param(RuntimeError("boom"), id="unexpected"),
            pytest.param(ValueError("bad doc"), id="value-error"),
        ],
    )
    def test_never_raises_whatever_goes_wrong(self, monkeypatch, error):
        self._env(monkeypatch)
        client = MagicMock()
        client.index.side_effect = error
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.record_telemetry({"kind": "impression"}) is False

    def test_does_not_raise_when_the_client_itself_cannot_be_built(self, monkeypatch):
        # A missing OpenSearch endpoint must not turn a search that already succeeded into a 500.
        self._env(monkeypatch)
        with patch(f"{_GATEWAY}._client", side_effect=RuntimeError("no endpoint")):
            assert search_gateway.record_telemetry({"kind": "impression"}) is False

    def test_an_fgac_denial_is_swallowed_too(self, monkeypatch):
        """Unlike the read paths: a 403 on telemetry is an operator problem to find in logs, not
        something to fail a served request over."""
        from opensearchpy.exceptions import AuthorizationException

        self._env(monkeypatch)
        client = MagicMock()
        client.index.side_effect = AuthorizationException(403, "forbidden")
        with patch(f"{_GATEWAY}._client", return_value=client):
            assert search_gateway.record_telemetry({"kind": "impression"}) is False
