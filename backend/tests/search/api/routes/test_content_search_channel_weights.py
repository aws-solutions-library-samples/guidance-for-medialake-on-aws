"""Channel weighting at the route — the seam a query-understanding router plugs into.

The resolution logic itself is covered exhaustively by
``tests/search/domain/test_channel_weighting.py``. What is worth asserting HERE is the
wiring, because the two things that can silently go wrong are both plumbing:

* the channel ids handed to the resolver must be the ones actually FUSING, not the ones
  declared — a channel that retrieved nothing does not get a weight, and sourcing the
  ids from the profile instead would hand ``rrf`` a weight for a list it never received;
* the plan must report the weights that ORDERED the page, which means the resolved map
  has to win over ``FusionSettings.as_dict()``'s stored one. A plan that echoed the
  stored value would make a per-request weighting undiagnosable — the exact failure mode
  the fusion plan exists to prevent.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.channel_weighting import (
    WEIGHT_SOURCE_EVEN,
    WEIGHT_SOURCE_PROFILE,
    WEIGHT_SOURCE_ROUTER,
)
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    FusionSettings,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
)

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


def _two_channel_profile(**kw) -> SearchProfile:
    """Two lexical channels, one per projection.

    Two channels is the minimum at which weighting can change an ordering at all —
    below it ``rrf`` scales every row by the same factor and the multiplier cancels.
    """
    base = {
        "profile_id": "sp-two",
        "tenant_id": "tnt_0000000000000001",
        "name": "Two",
        "status": ProfileStatus.PUBLISHED,
        "revision": 1,
        "targets": ("assets", "segments"),
        "channels": (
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
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=2.0),),
            ),
        ),
    }
    base.update(kw)
    return SearchProfile(**base)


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


#: Mutable so a test can swap the profile AFTER the fixture wired the store.
_profile_holder: list = [None]


@pytest.fixture
def wired():
    _profile_holder[0] = _two_channel_profile()
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.side_effect = lambda *_a, **_k: [_profile_holder[0]]
        store.get_default_profile_id.return_value = "sp-two"
        store.latest_binding_projection.side_effect = lambda _t, projection: _bindings(projection)
        stub_channel_fanout(gateway, _result, store=result_store)
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway


def _search(body: dict | None = None):
    from handler import app

    return app.resolve(_api_event(body or {"q": "asset"}), None)


def _plan(response) -> dict:
    assert response["statusCode"] == 200, response["body"]
    return json.loads(response["body"])["data"]["searchPlan"]


def _route_module():
    from routes import content_search

    return content_search


class TestThePlanReportsWhatOrderedThePage:
    def test_an_unweighted_profile_reports_even(self, wired):
        """`even` rather than an omitted key or a null.

        A reader cannot tell "nothing weighted this" from "the weighting report is
        missing" unless the neutral case is stated, and those two lead to opposite next
        actions when a hybrid ordering looks wrong.
        """
        fusion = _plan(_search())["fusion"]
        assert fusion["weightSource"] == WEIGHT_SOURCE_EVEN
        assert fusion["channelWeights"] == {"assets": 1.0, "segments": 1.0}

    def test_a_weighted_profile_reports_profile_and_its_weights(self, wired):
        _profile_holder[0] = _two_channel_profile(
            fusion=FusionSettings(channel_weights={"segments": 3.0})
        )
        fusion = _plan(_search())["fusion"]
        assert fusion["weightSource"] == WEIGHT_SOURCE_PROFILE
        assert fusion["channelWeights"]["segments"] == 3.0
        # Complete, not sparse: an unweighted channel is reported at 1.0 so "unweighted"
        # is distinguishable from "not considered".
        assert fusion["channelWeights"]["assets"] == 1.0

    def test_the_weights_reported_are_the_weights_fused_with(self, wired):
        """The plan is only worth reading if it is the same object `rrf` received.

        Two independent reads of the profile could drift; asserting the identity here is
        what makes every other weighting assertion in this file evidence about fusion
        rather than about a second copy of the settings.
        """
        _profile_holder[0] = _two_channel_profile(
            fusion=FusionSettings(channel_weights={"segments": 3.0})
        )
        route = _route_module()
        seen: dict = {}
        real_rrf = route.rrf

        def _capture(channel_hits, **kw):
            seen.update(kw)
            return real_rrf(channel_hits, **kw)

        with patch.object(route, "rrf", _capture):
            fusion = _plan(_search())["fusion"]
        assert seen["weights"] == fusion["channelWeights"]


class TestTheResolverReceivesTheFusingChannels:
    def test_the_ids_come_from_what_fused_not_from_the_profile(self, wired):
        """A declared channel that retrieved nothing must not be weighted.

        Sourcing the ids from ``profile.channels`` would hand ``rrf`` a weight for a
        ranked list it never received — inert, and reported as though it applied.
        """
        route = _route_module()
        from domain.channel_weighting import resolve_channel_weights as real

        with patch.object(route, "resolve_channel_weights", side_effect=real) as resolver:
            _search()
        assert resolver.call_count == 1
        # Profile order, because fusion tie-breaks on it.
        assert list(resolver.call_args.kwargs["channel_ids"]) == ["assets", "segments"]

    def test_the_profiles_static_weights_are_what_is_passed_as_the_fallback(self, wired):
        _profile_holder[0] = _two_channel_profile(
            fusion=FusionSettings(channel_weights={"segments": 3.0})
        )
        route = _route_module()
        from domain.channel_weighting import resolve_channel_weights as real

        with patch.object(route, "resolve_channel_weights", side_effect=real) as resolver:
            _search()
        assert resolver.call_args.kwargs["profile_weights"] == {"segments": 3.0}

    def test_no_router_weights_are_supplied_yet(self, wired):
        """Pins the seam as UNUSED rather than absent.

        The router is a later phase. Passing `None` today is what makes the resolver's
        "fall back to the profile" branch the live one, and a stray non-None here would
        mean some caller is already weighting per request without a source.
        """
        route = _route_module()
        from domain.channel_weighting import resolve_channel_weights as real

        with patch.object(route, "resolve_channel_weights", side_effect=real) as resolver:
            _search()
        assert resolver.call_args.kwargs["router_weights"] is None


class TestPerRequestWeightsWinOverTheProfile:
    def test_a_router_weight_set_reaches_rrf_and_the_plan(self, wired):
        """The seam itself: weights supplied per request win over the stored ones.

        Driven through ``_materialize``'s parameter because nothing produces router
        weights yet. What this pins is that when something does, the value travels to
        ``rrf`` and is reported — rather than being accepted and dropped, which is a
        200 with a plausible ordering nobody can attribute.
        """
        _profile_holder[0] = _two_channel_profile(
            fusion=FusionSettings(channel_weights={"assets": 5.0})
        )
        route = _route_module()
        seen: dict = {}
        real_rrf = route.rrf
        original = route._materialize

        def _capture(channel_hits, **kw):
            seen.update(kw)
            return real_rrf(channel_hits, **kw)

        def _with_router_weights(**kwargs):
            kwargs["channel_weights"] = {"assets": 0.25, "segments": 0.75}
            return original(**kwargs)

        with (
            patch.object(route, "rrf", _capture),
            patch.object(route, "_materialize", _with_router_weights),
        ):
            fusion = _plan(_search())["fusion"]

        # Rescaled to mean 1.0, so a channel the router did not weight would sit
        # neutrally BETWEEN these two rather than out-weighing both.
        assert seen["weights"] == {"assets": 0.5, "segments": 1.5}
        assert fusion["weightSource"] == WEIGHT_SOURCE_ROUTER
        assert fusion["channelWeights"] == {"assets": 0.5, "segments": 1.5}
        # The profile's stored 5.0 did NOT order this page, so it must not be reported.
        assert fusion["channelWeights"]["assets"] != 5.0

    def test_an_unknown_channel_degrades_and_still_returns_a_page(self, wired):
        """Per request, a stale channel name must cost that weight — not the search.

        The publish-time gate blocks a profile naming a channel it does not fuse. Here
        the same mistake arrives mid-request, where refusing would trade a good ordering
        for none, so it degrades and says so.
        """
        route = _route_module()
        original = route._materialize

        def _with_router_weights(**kwargs):
            kwargs["channel_weights"] = {"assets": 2.0, "gone": 9.0}
            return original(**kwargs)

        with patch.object(route, "_materialize", _with_router_weights):
            plan = _plan(_search())

        assert plan["fusion"]["weightUnknownChannels"] == ["gone"]
        reasons = [d["reason"] for d in plan["degradations"]]
        assert "channelWeightUnknownChannel" in reasons
        # The surviving weight still applied, and `segments` — unweighted by the router —
        # sits at the neutral 1.0 the rescale centres on.
        assert plan["fusion"]["channelWeights"] == {"assets": 1.0, "segments": 1.0}
