"""Channel-rank capture at the route: the fusion INPUT, recorded faithfully.

This is the only place the capture can be verified as a whole, because everything that
makes it correct or useless happens at the join:

* capturing after the depth cut, or from ``fused``, would record the ANSWER — an offline
  harness replaying it could never reproduce a different weighting, which is the one
  thing it exists to do;
* capturing without the channel's kind/projection/representation ids records a fusion
  nobody can re-weight, since modality mapping derives a channel's meaning from those;
* capturing the DECLARED channels rather than the FUSING ones records ranked lists that
  were never received;
* and a capture that could raise would turn an operator diagnostic into a 500 on a
  search that had every document it needed.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.eval_run import (
    SPEC_VERSION,
    RunSpecError,
    parse_run,
    query_from_captured_plan,
    score_run,
)
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.fusion import JOIN_KEY_SEPARATOR
from domain.profile import (
    ChannelKind,
    FusionSettings,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
)
from infra.diagnostics import CHANNEL_RANKS_ENV

TITLE = "fld-system-asset-title"
_ROUTE = "routes.content_search"

from tests.search.conftest import stub_channel_fanout  # noqa: E402 — after conftest's sys.path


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


def _bindings(projection: str) -> BindingProjection:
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


def _profile() -> SearchProfile:
    """Two lexical channels over projections with DIFFERENT modalities.

    ``asset`` is metadata, ``segment`` is transcription — so a captured run
    is actually re-weightable rather than having every channel share one modality.
    """
    return SearchProfile(
        profile_id="sp-two",
        tenant_id="tnt_0000000000000001",
        name="Two",
        status=ProfileStatus.PUBLISHED,
        revision=1,
        targets=("assets", "segments"),
        fusion=FusionSettings(depth=_FUSION_DEPTH),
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
        ),
    )


#: Deliberately more documents than the fused page keeps, so a capture that recorded the
#: TRUNCATED output instead of the input is visible as a short ranked list.
_RETRIEVED = 6

#: Below ``_RETRIEVED`` on purpose. The default is 300, which would never truncate six
#: documents — and with no truncation the "full list, not the fused page" assertion below
#: cannot fail, which a mutation proved: filtering the capture to fused rows kept all six
#: and every test still passed.
_FUSION_DEPTH = 2


def _result(count: int = _RETRIEVED) -> dict:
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
        router.route_query.return_value = None
        yield router


@pytest.fixture
def captured(monkeypatch):
    monkeypatch.setenv(CHANNEL_RANKS_ENV, "true")


def _search(body: dict | None = None):
    from handler import app

    return app.resolve(_api_event(body or {"q": "who mentioned the merger"}), None)


def _plan(response) -> dict:
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["data"]["searchPlan"]


class TestCaptureIsOffByDefault:
    def test_the_plan_carries_no_channel_ranks(self, wired) -> None:
        """The compatibility guarantee: a deployment that has not opted in sees the same
        response it saw before the field existed."""
        assert "channelRanks" not in _plan(_search())

    def test_the_request_still_succeeds_and_returns_a_page(self, wired) -> None:
        response = _search()
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["items"]


class TestCaptureRecordsTheFusionInput:
    def test_one_entry_per_fusing_channel_in_fusion_order(self, wired, captured) -> None:
        """Order matters: `rrf` documents that channel order decides tie-breaks, so a
        replay must fuse in the same order the service did."""
        ranks = _plan(_search())["channelRanks"]
        assert [entry["channelId"] for entry in ranks] == ["assets", "segments"]

    def test_the_ranked_keys_are_the_full_retrieved_list_not_the_fused_page(
        self, wired, captured
    ) -> None:
        """The assertion that would catch capturing `fused` instead of `channel_hits`.

        Fusion applies the weights and the depth cut; recording its output would record
        the answer, and a harness replaying it could never produce a DIFFERENT ordering
        under different weights — which is the only thing the harness does.
        """
        plan = _plan(_search())
        # Precondition: fusion really did truncate. Without this the assertion below
        # cannot fail, and a mutation capturing `fused` would pass unnoticed.
        assert plan["fusion"]["rowsFused"] == _FUSION_DEPTH < _RETRIEVED
        for entry in plan["channelRanks"]:
            assert len(entry["rankedKeys"]) == _RETRIEVED

    def test_the_keys_are_rendered_join_keys(self, wired, captured) -> None:
        ranks = _plan(_search())["channelRanks"]
        for entry in ranks:
            for key in entry["rankedKeys"]:
                assert isinstance(key, str)
                assert JOIN_KEY_SEPARATOR in key

    def test_each_key_has_a_score_beside_it(self, wired, captured) -> None:
        """`rankedScores`: the convex path reads scores, so a replay
        can only compare it with RRF if the capture carries them, same order as the keys."""
        plan = _plan(_search())
        for entry in plan["channelRanks"]:
            assert len(entry["rankedScores"]) == len(entry["rankedKeys"])
            assert all(isinstance(s, (int, float)) for s in entry["rankedScores"]), (
                "the gateway attaches `score` to every document; a None here means the route "
                "dropped it on the way to fusion"
            )

    def test_the_channel_facts_needed_to_re_weight_are_captured(self, wired, captured) -> None:
        """Keys alone would be unusable: modality mapping derives a channel's meaning
        from `representation_ids` for a vector channel and `projection` for a lexical
        one, so a capture without them records a fusion nobody can re-weight."""
        by_id = {entry["channelId"]: entry for entry in _plan(_search())["channelRanks"]}
        assert by_id["assets"]["projection"] == "asset"
        assert by_id["segments"]["projection"] == "segment"
        assert by_id["assets"]["kind"] == "lexical"
        assert by_id["segments"]["kind"] == "lexical"

    def test_channel_modalities_are_captured(self, wired, captured) -> None:
        """A vector `text` representation maps to transcription or metadata by the
        channel's source modality; a capture without it replays `video-text` wrongly."""
        for entry in _plan(_search())["channelRanks"]:
            assert "modalities" in entry and isinstance(entry["modalities"], list)

    def test_the_served_fused_order_is_captured(self, wired, captured) -> None:
        plan = _plan(_search())
        assert plan["fusedKeys"], "the served order is what a replay must reproduce"
        assert len(plan["fusedKeys"]) <= plan["fusion"]["rowsFused"]

    def test_the_rest_of_the_plan_is_untouched(self, wired, captured) -> None:
        """Capture adds a field; it must not alter the fusion it observes."""
        with_capture = _plan(_search())
        assert with_capture["fusion"]["rowsFused"] > 0
        assert "channelWeights" in with_capture["fusion"]


class TestACapturedPlanReplaysThroughTheHarness:
    def test_it_becomes_a_run_spec_that_parses_and_scores(self, wired, captured) -> None:
        """The end-to-end point of the whole feature: a real request becomes a scoreable
        offline run without anyone transcribing anything."""
        plan = _plan(_search({"q": "who mentioned the merger"}))
        spec_query = query_from_captured_plan("who mentioned the merger", plan)
        run = parse_run({"version": SPEC_VERSION, "queries": [spec_query]})
        comparisons = score_run(run)
        assert len(comparisons) == 1
        # Unrouted capture, so the candidate weighting falls back to the profile's --
        # the harness reports that rather than inventing a router answer.
        assert comparisons[0].context["weightSource"] in {"profile", "even"}

    def test_the_replay_reproduces_the_served_order(self, wired, captured) -> None:
        """Parity: the recorded inputs, fused offline with the recorded weights, give
        exactly what the route served."""
        from domain.fusion_eval import parity

        plan = _plan(_search())
        spec_query = query_from_captured_plan("q", plan)
        assert spec_query["servedKeys"] == plan["fusedKeys"]
        run = parse_run({"version": SPEC_VERSION, "queries": [spec_query]})
        assert parity(run)[0].matches is True

    def test_the_replayed_channels_match_what_was_captured(self, wired, captured) -> None:
        plan = _plan(_search())
        spec_query = query_from_captured_plan("q", plan)
        assert [c["channelId"] for c in spec_query["channels"]] == ["assets", "segments"]
        assert all(len(c["hits"]) == _RETRIEVED for c in spec_query["channels"])

    def test_a_plan_without_capture_is_refused_with_a_useful_message(self, wired) -> None:
        """Rather than yielding a spec with no channels, which would be rejected later
        with a message that never mentions the flag."""
        plan = _plan(_search())
        with pytest.raises(RunSpecError, match=CHANNEL_RANKS_ENV):
            query_from_captured_plan("q", plan)

    def test_judgments_can_be_attached_to_a_captured_query(self, wired, captured) -> None:
        plan = _plan(_search())
        key = plan["channelRanks"][0]["rankedKeys"][0]
        spec_query = query_from_captured_plan("q", plan, judgments={key: 3})
        run = parse_run({"version": SPEC_VERSION, "queries": [spec_query]})
        comparison = score_run(run)[0]
        # A judged capture produces a real score rather than None.
        assert comparison.baseline_ndcg is not None
