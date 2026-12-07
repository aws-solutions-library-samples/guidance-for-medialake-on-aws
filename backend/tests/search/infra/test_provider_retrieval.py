"""The provider channel lane: KB segments → the same rows the vector lane produces."""

from __future__ import annotations

import pytest
from domain.channel_execution import ChannelFailureReason, ChannelSkipReason, ChannelState
from domain.moment_merge import MOMENT_KEY
from domain.profile import ChannelKind, SearchChannel, SemanticGranularity
from domain.search_provider import (
    PROVIDER_BEDROCK_MANAGED_KB,
    KbRerankMode,
    ProviderResources,
    ProviderStatus,
    SearchProvider,
)
from infra.bedrock_kb_gateway import RetrievedSegment, RetrieveOutcome
from infra.provider_retrieval import (
    file_types_for,
    hits_from_segments,
    retrieve_provider_channel,
    route_alias_for,
)

_INDEX = "asset-search-read"


def _provider(**overrides) -> SearchProvider:
    base = {
        "tenant_id": "t-1",
        "provider_id": "sp-1",
        "kind": PROVIDER_BEDROCK_MANAGED_KB,
        "name": "Marengo KB",
        "region": "us-east-1",
        "status": ProviderStatus.READY,
        "resources": ProviderResources(knowledge_base_id="KB1"),
    }
    base.update(overrides)
    return SearchProvider(**base)


def _channel(**overrides) -> SearchChannel:
    base = {
        "channel_id": "kb",
        "projection": "asset",
        "kind": ChannelKind.PROVIDER,
        "provider_id": "sp-1",
        "retrieve_depth": 20,
    }
    base.update(overrides)
    return SearchChannel(**base)


def _segment(asset: str, score: float, start=74000, end=81000, tenant="t-1", file_type="VIDEO"):
    return RetrievedSegment(
        s3_uri=f"s3://derived/tenant/{tenant}/assets/{asset}/representations/r1/v1/proxy.mp4",
        score=score,
        file_type=file_type,
        start_ms=start,
        end_ms=end,
    )


def _fetch(refs):
    return {doc_id: {"assetId": doc_id.split(":")[1], "title": "x"} for _, doc_id in refs}


class TestHitsFromSegments:
    def test_asset_id_and_interval_come_from_the_key(self):
        hits = hits_from_segments([_segment("a1", 0.9)], tenant_id="t-1")
        assert hits == [
            {
                "assetId": "a1",
                "score": 0.9,
                "startSeconds": 74.0,
                "endSeconds": 81.0,
                "representation": "visual",
                "key": "s3://derived/tenant/t-1/assets/a1/representations/r1/v1/proxy.mp4",
            }
        ]

    def test_another_tenants_object_is_refused(self):
        """The data source prefix is the primary confinement; this catches it failing."""
        hits = hits_from_segments(
            [_segment("a1", 0.9), _segment("a2", 0.8, tenant="t-OTHER")], tenant_id="t-1"
        )
        assert [h["assetId"] for h in hits] == ["a1"]

    def test_the_live_https_virtual_hosted_uri_form_joins(self):
        """Bedrock's real Retrieve response names the object as an https URL, not s3://."""
        seg = RetrievedSegment(
            s3_uri="https://m2-dev-search-kb-source-1234567-us-east-1.s3.amazonaws.com/kb-source/default/assets/a9/representations/rep-1/proxy.mp4",
            score=0.99,
            file_type="VIDEO",
            start_ms=0,
            end_ms=7000,
        )
        hits = hits_from_segments([seg], tenant_id="default")
        assert [h["assetId"] for h in hits] == ["a9"]
        seg2 = RetrievedSegment(
            s3_uri="https://bkt.s3.us-east-1.amazonaws.com/kb-source/t-1/assets/a1/representations/r/proxy.webp",
            score=0.5,
            file_type="IMAGE",
            start_ms=None,
            end_ms=None,
        )
        assert hits_from_segments([seg2], tenant_id="t-1")[0]["assetId"] == "a1"

    def test_a_non_derived_key_is_dropped(self):
        seg = RetrievedSegment(
            s3_uri="s3://somewhere/else.mp4", score=1.0, file_type="VIDEO", start_ms=0, end_ms=1
        )
        assert hits_from_segments([seg], tenant_id="t-1") == []

    @pytest.mark.parametrize(
        ("file_type", "representation"),
        [("VIDEO", "visual"), ("IMAGE", "visual"), ("AUDIO", "audio"), ("", "")],
    )
    def test_file_type_maps_to_the_representation_vocabulary(self, file_type, representation):
        hits = hits_from_segments([_segment("a1", 0.5, file_type=file_type)], tenant_id="t-1")
        assert hits[0]["representation"] == representation


class TestFileTypesFor:
    def test_no_modalities_means_no_filter(self):
        assert file_types_for(_channel()) == ()

    def test_modalities_map_to_bedrock_file_types(self):
        assert file_types_for(_channel(modalities=("video", "audio"))) == ("VIDEO", "AUDIO")
        assert file_types_for(_channel(modalities=("image",))) == ("IMAGE",)


class TestRetrieveProviderChannel:
    def _run(self, provider, outcome, channel=None, granularity=SemanticGranularity.SEGMENT):
        calls = []

        def _retrieve(**kwargs):
            calls.append(kwargs)
            return outcome

        result = retrieve_provider_channel(
            channel or _channel(),
            provider,
            query_text="penalty kick",
            tenant_id="t-1",
            index=_INDEX,
            k=20,
            retrieve=_retrieve,
            fetch_documents=_fetch,
            granularity=granularity,
            max_clips_per_asset=3,
        )
        return result, calls

    def test_no_provider_is_a_skip_naming_the_gap(self):
        result, calls = self._run(None, RetrieveOutcome(ok=True))
        assert result.state is ChannelState.SKIPPED
        assert result.reason == ChannelSkipReason.SEMANTIC_RETRIEVAL_UNAVAILABLE.value
        assert "sp-1" in result.detail and calls == []

    @pytest.mark.parametrize(
        "status", [ProviderStatus.PROVISIONING, ProviderStatus.INITIAL_SYNC, ProviderStatus.FAILED]
    )
    def test_a_provider_that_is_not_queryable_is_a_skip(self, status):
        result, calls = self._run(_provider(status=status), RetrieveOutcome(ok=True))
        assert result.state is ChannelState.SKIPPED
        assert status.value in result.detail and calls == []

    def test_a_gateway_failure_is_unavailable_not_empty(self):
        result, _ = self._run(_provider(), RetrieveOutcome(ok=False, error="ThrottlingException"))
        assert result.state is ChannelState.UNAVAILABLE
        assert result.reason == ChannelFailureReason.CHANNEL_ERRORED.value
        assert "ThrottlingException" in result.detail

    def test_the_call_carries_the_providers_settings(self):
        provider = _provider(rerank=KbRerankMode.COHERE_RERANK_3_5, retrieve_depth=10)
        _, calls = self._run(
            provider, RetrieveOutcome(ok=True), channel=_channel(modalities=("video",))
        )
        assert calls == [
            {
                "knowledge_base_id": "KB1",
                "query_text": "penalty kick",
                "number_of_results": 10,  # min(k=20, provider.retrieve_depth=10)
                "rerank": KbRerankMode.COHERE_RERANK_3_5,
                "file_types": ("VIDEO",),
                "region": "us-east-1",
            }
        ]

    def test_segments_become_moment_rows_on_the_asset_document(self):
        outcome = RetrieveOutcome(
            ok=True,
            segments=(_segment("a1", 0.9), _segment("a1", 0.7, 81000, 87000), _segment("a2", 0.8)),
        )
        result, _ = self._run(_provider(), outcome)
        assert result.state is ChannelState.OK
        assert result.total == 3
        docs = list(result.documents)
        # Ranked by score across assets, one row per clip.
        assert [(d["assetId"], d["score"]) for d in docs] == [("a1", 0.9), ("a2", 0.8), ("a1", 0.7)]
        first = docs[0]
        assert first["start_ms"] == 74000 and first["end_ms"] == 81000
        assert first[MOMENT_KEY]["routeAlias"] == route_alias_for(_provider())
        assert first[MOMENT_KEY]["representation"] == "visual"
        assert first[MOMENT_KEY]["clipCount"] == 2  # a1 matched twice
        assert list(result.scores) == [0.9, 0.8, 0.7]

    def test_asset_granularity_collapses_to_the_best_clip(self):
        outcome = RetrieveOutcome(
            ok=True, segments=(_segment("a1", 0.9), _segment("a1", 0.7, 81000, 87000))
        )
        result, _ = self._run(_provider(), outcome, granularity=SemanticGranularity.ASSET)
        assert result.total == 1
        (doc,) = result.documents
        assert doc["score"] == 0.9 and doc[MOMENT_KEY]["clipCount"] == 2

    def test_an_empty_corpus_is_an_ok_empty_lane(self):
        result, _ = self._run(_provider(), RetrieveOutcome(ok=True, segments=()))
        assert result.state is ChannelState.OK and result.total == 0

    def test_a_hit_whose_asset_is_gone_is_dropped_not_substituted(self):
        outcome = RetrieveOutcome(ok=True, segments=(_segment("a1", 0.9), _segment("gone", 0.8)))
        result = retrieve_provider_channel(
            _channel(),
            _provider(),
            query_text="q",
            tenant_id="t-1",
            index=_INDEX,
            k=20,
            retrieve=lambda **_: outcome,
            fetch_documents=lambda refs: {"t-1:a1": {"assetId": "a1"}},
        )
        assert result.total == 1 and result.documents[0]["assetId"] == "a1"

    def test_a_document_fetch_failure_is_unavailable(self):
        def _boom(refs):
            raise RuntimeError("opensearch down")

        result = retrieve_provider_channel(
            _channel(),
            _provider(),
            query_text="q",
            tenant_id="t-1",
            index=_INDEX,
            k=20,
            retrieve=lambda **_: RetrieveOutcome(ok=True, segments=(_segment("a1", 0.9),)),
            fetch_documents=_boom,
        )
        assert result.state is ChannelState.UNAVAILABLE
        assert "opensearch down" in result.detail
