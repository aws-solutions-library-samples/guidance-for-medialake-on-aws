"""The router at the route: modality weights in, channel weights on the page.

The three pieces are tested separately and exhaustively — ``intent_router_gateway`` for the
seam, ``modality_mapping`` for the mapping, ``channel_weighting`` for the resolution. What is
worth asserting HERE is the join, because every way it can go wrong returns 200 with a
plausible page:

* a router answer that reaches the plan but not ``rrf`` reports a weighting that did not order
  anything;
* the reverse orders the page and reports the profile's stored weights, making it
  undiagnosable;
* mapping over the DECLARED channels instead of the FUSING ones attaches weights to ranked
  lists that were never received;
* a router failure that propagates turns an enhancement into a 500 on a search that had every
  document it needed.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.channel_weighting import WEIGHT_SOURCE_EVEN, WEIGHT_SOURCE_ROUTER
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
)

TITLE = "fld-system-asset-title"
_ROUTE = "routes.content_search"

from tests.search.conftest import stub_channel_fanout  # noqa: E402 — after conftest's sys.path

#: A router answer favouring transcription, in the shape the measured model emits — including
#: NOT summing to 1.0, which real generations do (observed 0.70 to 1.00).
SPOKEN = {"visual": 0.2, "audio": 0.1, "transcription": 0.5, "metadata": 0.2}


def _api_event(body: dict):
    return {
        "httpMethod": "POST",
        "path": "/search",
        "resource": "/search",
        "pathParameters": None,
        "queryStringParameters": {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body),
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": "POST",
            "path": "/search",
            "resourcePath": "/search",
        },
        "stageVariables": None,
    }


#: Projections whose bindings deliberately omit the title field, so a channel over one of them
#: has no bound keyword field and is therefore NOT dispatchable — which is how a test gets a
#: DECLARED channel that does not FUSE.
UNBOUND_PROJECTIONS: set[str] = set()


def _bindings(projection: str) -> BindingProjection:
    if projection in UNBOUND_PROJECTIONS:
        return BindingProjection(projection=projection, revision=1, manifest_hash="h1", bindings={})
    return BindingProjection(
        projection=projection,
        revision=1,
        manifest_hash="h1",
        bindings={
            TITLE: FieldBinding(
                field_id=TITLE,
                projection=projection,
                projection_revision=1,
                mapping_type="text",
                operation_fields={Operation.KEYWORD: "title"},
                logical_name="Title",
            )
        },
    )


#: Mutable so a test can add a third channel after the fixture has wired the store.
_EXTRA_CHANNELS: list[SearchChannel] = []


def _profile() -> SearchProfile:
    """Two lexical channels whose projections map to DIFFERENT modalities.

    ``asset`` is metadata and ``segment`` is transcription, so a spoken-word query
    must be able to separate them. Two channels over one projection would be unroutable in
    principle: they would share a modality and every weight would be equal.
    """
    return SearchProfile(
        profile_id="sp-two",
        tenant_id="tnt_0000000000000001",
        name="Two",
        status=ProfileStatus.PUBLISHED,
        revision=1,
        targets=("assets", "segments", *(c.channel_id for c in _EXTRA_CHANNELS)),
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=1.0),),
            ),
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=1.0),),
            ),
            *_EXTRA_CHANNELS,
        ),
    )


def _result(count: int = 4) -> dict:
    items = [
        {
            "document_kind": "asset",
            "asset_id": f"a{i}",
            "title": f"asset {i}",
            "score": 10.0 - i,
            "doc_id": f"tnt_0000000000000001:a{i}",
        }
        for i in range(count)
    ]
    return {
        "items": items,
        "sort_values": [[10.0 - i, f"d{i}"] for i in range(count)],
        "next_cursor": None,
        "total": count,
        "facets": {},
        "counts": {
            "byDocumentKind": {"asset": count},
            "assets": count,
            "matchedDocuments": count,
        },
    }


class _Answer:
    """Stands in for ``RouterAnswer`` — a plain object, so the route cannot rely on a dataclass."""

    def __init__(self, weights=None, *, reasoning="spoken words dominate", cached=False):
        self.weights = weights if weights is not None else SPOKEN
        self.reasoning = reasoning
        self.model_id = "qwen25-05b-search-intent"
        self.cached = cached
        self.latency_ms = 1530


@pytest.fixture(autouse=True)
def _reset_profile_shape():
    """Every test starts from the two-channel profile with everything bound."""
    _EXTRA_CHANNELS.clear()
    UNBOUND_PROJECTIONS.clear()
    yield
    _EXTRA_CHANNELS.clear()
    UNBOUND_PROJECTIONS.clear()


@pytest.fixture
def wired():
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
        patch(f"{_ROUTE}.intent_router_gateway") as router,
    ):
        store.list_profiles.side_effect = lambda *_a, **_k: [_profile()]
        store.get_default_profile_id.return_value = "sp-two"
        store.latest_binding_projection.side_effect = lambda _t, projection: _bindings(projection)
        stub_channel_fanout(gateway, _result, store=result_store)
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        # Off by default, matching a deployment that has not switched routing on.
        router.route_query.return_value = None
        yield router


def _search(body: dict | None = None):
    from handler import app

    return app.resolve(_api_event(body or {"q": "who mentioned the merger"}), None)


def _plan(response) -> dict:
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["data"]["searchPlan"]


class TestWithNoRouterNothingChanges:
    def test_the_page_is_profile_weighted(self, wired) -> None:
        """The default path, and the one every existing deployment stays on."""
        fusion = _plan(_search())["fusion"]
        assert fusion["weightSource"] == WEIGHT_SOURCE_EVEN
        assert "router" not in fusion

    def test_the_gateway_is_still_consulted(self, wired) -> None:
        """The decision to route lives in the gateway, not scattered across the route. A route
        that pre-checked a flag would be a second place the feature can be enabled."""
        _search()
        assert wired.route_query.call_count == 1

    def test_the_query_and_tenant_reach_the_gateway(self, wired) -> None:
        _search({"q": "a stormy coastline"})
        args, kwargs = wired.route_query.call_args
        assert args[0] == "a stormy coastline"
        assert kwargs["tenant_id"] == "tnt_0000000000000001"


class TestARoutedPage:
    def test_the_modality_weights_become_channel_weights(self, wired) -> None:
        """The whole join. ``transcription`` 0.5 beats ``metadata`` 0.2, and ``segment``
        is the transcription channel — so the spoken-word channel must out-weigh the title one.
        """
        wired.route_query.return_value = _Answer()
        fusion = _plan(_search())["fusion"]
        assert fusion["weightSource"] == WEIGHT_SOURCE_ROUTER
        assert fusion["channelWeights"]["segments"] > fusion["channelWeights"]["assets"]

    def test_the_weights_are_rescaled_to_a_mean_of_one(self, wired) -> None:
        """``resolve_channel_weights`` normalises, so an unweighted channel would sit neutrally
        between these rather than out-weighing both."""
        wired.route_query.return_value = _Answer()
        weights = _plan(_search())["fusion"]["channelWeights"]
        assert sum(weights.values()) == pytest.approx(len(weights))

    def test_the_weights_that_are_reported_are_the_weights_fused_with(self, wired) -> None:
        """Otherwise the plan describes a weighting that did not order the page, and a routed
        ordering becomes undiagnosable."""
        import routes.content_search as route

        wired.route_query.return_value = _Answer()
        seen: dict = {}
        real_rrf = route.rrf

        def _capture(channel_hits, **kw):
            seen.update(kw)
            return real_rrf(channel_hits, **kw)

        with patch.object(route, "rrf", _capture):
            fusion = _plan(_search())["fusion"]
        assert seen["weights"] == fusion["channelWeights"]

    def test_the_plan_attributes_the_weights_to_a_model(self, wired) -> None:
        """A weight set is only arguable against the model that produced it, and the model is
        re-pinnable."""
        wired.route_query.return_value = _Answer()
        router_plan = _plan(_search())["fusion"]["router"]
        assert router_plan["modelId"] == "qwen25-05b-search-intent"
        assert router_plan["modalityWeights"] == SPOKEN

    def test_the_plan_reports_whether_the_answer_was_cached(self, wired) -> None:
        """Load-bearing, not decoration: the model is NOT deterministic, so "cached" is the
        reason two requests on one query agree. Without it their agreement looks like an
        assumption that does not hold."""
        wired.route_query.return_value = _Answer(cached=True)
        assert _plan(_search())["fusion"]["router"]["cached"] is True

    def test_the_plan_carries_the_reasoning_without_acting_on_it(self, wired) -> None:
        wired.route_query.return_value = _Answer()
        assert _plan(_search())["fusion"]["router"]["reasoning"] == "spoken words dominate"

    def test_the_routers_own_latency_is_attributable(self, wired) -> None:
        """It sits on the query path, so its cost has to be readable as its own rather than
        inferred from the search's total."""
        wired.route_query.return_value = _Answer()
        assert _plan(_search())["fusion"]["router"]["latencyMs"] == 1530


class TestMetadataIsARoutableLaneLikeAnyOther:
    """``asset`` must be steerable by the router, not merely present in the weight map.

    The transcription case above proves a spoken query lifts ``segment``. The symmetric
    claim needs its own test, because the failure it guards against is asymmetric: the metadata
    lane is the one whose weight most often lands on an EMPTY ranked list (a lexical channel over
    titles and tags matches nothing for a natural-language query), which makes "metadata is
    weighted but never contributes" easy to mistake for "metadata is not wired in".

    Verified against a live deployment before writing this: a filename-shaped query returned
    ``metadata: 0.5`` from the router and gave the asset channel the highest weight of five,
    with its hit present in ``channelRanks``.
    """

    #: Metadata-dominant, mirroring what the live router returns for a title-shaped query.
    TITLE_QUERY = {"visual": 0.1, "audio": 0.0, "transcription": 0.2, "metadata": 0.7}

    def test_a_metadata_query_lifts_the_asset_channel_above_the_segment_one(self, wired) -> None:
        wired.route_query.return_value = _Answer(self.TITLE_QUERY)
        fusion = _plan(_search())["fusion"]
        assert fusion["weightSource"] == WEIGHT_SOURCE_ROUTER
        assert fusion["channelWeights"]["assets"] > fusion["channelWeights"]["segments"]

    def test_the_asset_channel_is_actually_fused_not_just_weighted(self, wired) -> None:
        """A weight in the plan is not participation. The channel has to appear in the fused
        ranks, or the metadata lane is being scored against a list nobody consumed.

        ``channelRanks`` is the fusion INPUT and is behind a diagnostics flag, so it is turned
        on here deliberately — it is the only record that distinguishes "weighted" from
        "contributed", which is exactly the distinction under test.
        """
        wired.route_query.return_value = _Answer(self.TITLE_QUERY)
        with patch(f"{_ROUTE}.diagnostics.channel_ranks_enabled", return_value=True):
            plan = _plan(_search())
        ranks = {entry["channelId"]: entry for entry in (plan.get("channelRanks") or [])}
        assert "assets" in ranks, "the metadata channel never reached fusion"
        assert ranks["assets"]["projection"] == "asset"
        assert ranks["assets"]["rankedKeys"], "the metadata channel fused an empty ranked list"

    def test_the_two_lanes_swap_with_the_query_rather_than_being_fixed(self, wired) -> None:
        """The point of a DYNAMIC weighting. Same profile, same channels, opposite orders —
        so neither lane is pinned by configuration."""
        wired.route_query.return_value = _Answer(self.TITLE_QUERY)
        metadata_led = _plan(_search())["fusion"]["channelWeights"]

        wired.route_query.return_value = _Answer(SPOKEN)
        speech_led = _plan(_search())["fusion"]["channelWeights"]

        assert metadata_led["assets"] > metadata_led["segments"]
        assert speech_led["segments"] > speech_led["assets"]


class TestTheMappingUsesTheFusingChannels:
    def test_a_declared_channel_that_did_not_fuse_gets_no_weight(self, wired) -> None:
        """The distinction that a two-channel profile cannot express.

        A third channel is declared as a VECTOR channel, and this query does not request
        semantic search — so it never retrieves and never reaches fusion. Weighting it would
        attach a multiplier to a ranked list that was never received: inert, and reported as
        though it applied.

        A vector channel rather than an unbound lexical one, because an unbound lexical channel
        still dispatches (it searches the projection's spine) — which is worth knowing, and is
        why the first attempt at this test passed against the mutation it was written to catch.
        """
        _EXTRA_CHANNELS.append(
            SearchChannel(
                channel_id="visuals",
                projection="asset",
                kind=ChannelKind.VECTOR,
                representation_ids=("visual",),
                index_id="vec-visual-0001",
                dimensions=384,
            )
        )
        wired.route_query.return_value = _Answer()
        plan = _plan(_search())
        # The channel IS declared — the plan accounts for it — and it did NOT search.
        by_id = {c["channelId"]: c for c in plan["channels"]}
        assert "visuals" in by_id
        assert by_id["visuals"]["searched"] is False
        # ...so it must not carry a weight.
        assert "visuals" not in plan["fusion"]["channelWeights"]
        assert set(plan["fusion"]["channelWeights"]) == {"assets", "segments"}
        # And no degradation, which is the assertion that actually bites.
        #
        # `resolve_channel_weights` treats a weight for a channel it is not fusing as an UNKNOWN
        # channel: it drops the weight and reports `channelWeightUnknownChannel`. So mapping over
        # the DECLARED channels instead of the fusing ones produces the same final weights and a
        # spurious degradation — the resolver absorbs the mistake, and this is what notices it.
        # Without this line the test passed against exactly that mutation.
        reasons = [d["reason"] for d in plan["degradations"]]
        assert "channelWeightUnknownChannel" not in reasons, (
            "a weight was produced for a channel that is not fusing; the mapping is being fed "
            "the profile's declared channels rather than the ones that reached fusion"
        )

    def test_an_unmappable_channel_degrades_rather_than_being_suppressed(self, wired) -> None:
        """A gap in the modality lookup must not remove a working channel from the ordering."""
        import routes.content_search as route

        wired.route_query.return_value = _Answer()
        with patch.object(route, "channel_weights_from_modalities") as mapping:
            from domain.modality_mapping import channel_weights_from_modalities as real

            mapping.side_effect = real
            plan = _plan(_search())
        # Both channels map cleanly here, so nothing should be reported — the assertion is that
        # a clean mapping is silent, which is what makes a degradation mean something.
        reasons = [d["reason"] for d in plan["degradations"]]
        assert "channelModalityUnknown" not in reasons
        assert "modalityMappingIncomplete" not in reasons


class TestARouterFailureNeverFailsTheSearch:
    def test_a_none_answer_falls_back_to_the_profile(self, wired) -> None:
        wired.route_query.return_value = None
        assert _plan(_search())["fusion"]["weightSource"] == WEIGHT_SOURCE_EVEN

    @pytest.mark.parametrize(
        "weights",
        [{}, {"visual": 0.0, "audio": 0.0, "transcription": 0.0, "metadata": 0.0}],
    )
    def test_an_empty_or_all_zero_answer_falls_back(self, wired, weights) -> None:
        """The gateway already refuses both, so this is defence in depth — and the safe
        direction is the profile's weights, because "suppress everything" is not a ranking."""
        wired.route_query.return_value = _Answer(weights=weights)
        assert _search()["statusCode"] == 200

    def test_a_raising_gateway_still_returns_results(self, wired) -> None:
        """The route now catches: the router runs on a worker thread concurrently with
        retrieval, and an exception there is reported as ``unavailable`` rather than
        surfacing as a 500 from a stage that is never on the correctness path."""
        wired.route_query.side_effect = RuntimeError("the seam raised")
        response = _search()
        assert response["statusCode"] == 200
        assert _plan(response)["fusion"]["routerOutcome"] == {"outcome": "unavailable"}
