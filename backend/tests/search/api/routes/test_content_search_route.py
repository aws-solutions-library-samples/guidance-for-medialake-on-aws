"""``POST /search`` — one resource, one channel fan-out, per-kind counts.

The two routes this replaces could each be "correct" in isolation while the pair was
wrong: an asset's ``12.4`` and a moment's ``2.43`` came from different collections, so
no amount of testing either endpoint would surface the incomparability. What is
testable is the wiring — and every one of these assertions is for a failure that returns
200 with plausible-looking results:

* dispatching a channel against another projection's bindings would resolve every clause
  to a field that is not there;
* dropping ``include_score`` would leave the client to invent an order;
* letting a channel that did not run go unreported would hand back half a library
  looking like all of it;
* reporting a blended ``total`` would put a number on screen that answers nothing.

"""

from __future__ import annotations

import json
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from domain.channel_execution import AllChannelsUnavailable
from domain.exceptions import FgacDenialError
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    DEFAULT_FUSION_DEPTH,
    ChannelKind,
    FacetBinding,
    FusionSettings,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
)

TITLE = "fld-system-asset-title"
TAGS = "fld-system-asset-tags"
_ROUTE = "routes.content_search"

from tests.search.conftest import (  # noqa: E402 — after the sys.path setup conftest does
    dispatched_body,
    dispatched_request,
    stub_channel_fanout,
)

_TENANT = "tnt_0000000000000001"


def _api_event(method: str, path: str, *, body: dict | None = None, query: dict | None = None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": query or {},
        "headers": {"Content-Type": "application/json"},
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
        "requestContext": {
            "stage": "test",
            "requestId": "test-request-id",
            "identity": {"sourceIp": "127.0.0.1"},
            "httpMethod": method,
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _bindings(projection: str = "asset") -> BindingProjection:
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
                operation_fields={
                    Operation.KEYWORD: "title",
                    Operation.FACET: "title.keyword",
                    Operation.SORT: "title.keyword",
                },
                logical_name="Title",
            ),
            TAGS: FieldBinding(
                field_id=TAGS,
                projection=projection,
                projection_revision=1,
                mapping_type="text",
                operation_fields={Operation.FACET: "tags.keyword"},
                logical_name="Tags",
            ),
        },
    )


def _profile(**kw) -> SearchProfile:
    base = {
        "profile_id": "sp-content",
        "tenant_id": "tnt_0000000000000001",
        "name": "Content",
        "status": ProfileStatus.PUBLISHED,
        "revision": 3,
        "targets": ("assets", "segments"),
        "channels": (
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
        "facets": (FacetBinding(field_id=TAGS),),
    }
    base.update(kw)
    return SearchProfile(**base)


#: The result dict the stubbed gateway shapes its page from.
#:
#: A module-level holder rather than a fixture argument because a test stages its result
#: AFTER the fixture has wired the gateway — the fan-out stub reads through this on every
#: call, so staging a new result mid-test takes effect without re-patching.
_staged: list = [None]


def _gateway_result(**kw):
    result = {
        "items": [
            {
                "document_kind": "asset",
                "asset_id": "a1",
                "score": 9.1,
                "doc_id": "tnt_0000000000000001:a1",
            }
        ],
        "next_cursor": None,
        "total": 353,
        "facets": {TAGS: {"control": "multiselect", "buckets": []}},
        "counts": {
            "byDocumentKind": {"asset": 12, "chunk": 341},
            "assets": 40,
            "segments": 341,
            "matchedDocuments": 353,
        },
    }
    result.update(kw)
    return result


@pytest.fixture
def wired():
    """Patch the profile store, the gateway and the request context in one place."""
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.side_effect = lambda _tenant, projection: _bindings(
            projection
        )
        _staged[0] = _gateway_result()
        stub_channel_fanout(gateway, lambda: _staged[0], store=result_store)
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway


def _post(body: dict, path: str = "/search"):
    from handler import app

    return app.resolve(_api_event("POST", path, body=body), None)


def _body(resp) -> dict:
    return json.loads(resp["body"])


def _route_module():
    from routes import content_search

    return content_search


def _result_store():
    """The result-set store mock the `wired` fixture installed.

    Read off the module rather than yielded from the fixture so a test that only cares
    about the store does not have to unpack three values it will not use.
    """
    return _route_module().result_set_store


def _gateway_mock():
    return _route_module().search_gateway


class TestTheRouteIsTheOneSearchResource:
    def test_post_search_resolves(self, wired):
        resp = _post({"q": "concert"})
        assert resp["statusCode"] == 200

    def test_the_retired_routes_are_gone(self, wired):
        """Not deprecated — REMOVED. A registered `/search/query` would keep serving
        asset-only scores that cannot be compared with the ones `/search` returns, and
        nothing in either response would show that."""
        for path in ("/search/query", "/search/segments"):
            assert _post({"q": "x"}, path)["statusCode"] == 404

    def test_the_legacy_get_search_is_gone(self, wired):
        """It pointed at the unified index with guessed field names and no
        `document_kind` filter, so it returned MOMENTS shaped as assets — a 200 with
        rows the client would render as broken assets."""
        from handler import app

        assert app.resolve(_api_event("GET", "/search"), None)["statusCode"] == 404


class TestOneProjectionPerTargetedKind:
    def test_bindings_are_read_for_every_channels_projection(self, wired):
        """EVERY projection the channels read, not just the dispatched one.

        A field is bound in exactly one projection, so validating against a single one
        reports every other channel's fields as unbound, `executable_view` trims them, and a
        completely healthy blended profile is refused. Loading the set is what makes each
        channel answerable against the index it actually reads.
        """
        store, _gateway = wired
        _post({"q": "concert"})
        asked = sorted({c.args[1] for c in store.latest_binding_projection.call_args_list})
        assert asked == ["asset", "segment"]

    def test_the_dispatched_channel_compiles_against_its_own_projection(self, wired):
        """Loading every projection must not blur which one COMPILES the query. A clause
        built from another projection's bindings resolves to a physical field the queried
        index does not have."""
        _store, gateway = wired
        _post({"q": "concert"})
        assert dispatched_request(gateway).index == "assets_tnt_0000000000000001_read"

    def test_every_lexical_channel_is_dispatched(self, wired):
        """One body PER CHANNEL, each against its own index. Comma-joining the read aliases
        into one query would be structurally wrong rather than merely unfused: one logical
        field binds to DIFFERENT physical fields per projection, and `combined_fields` errors
        on a field unmapped in any queried index rather than skipping that clause."""
        _store, gateway = wired
        _post({"q": "concert"})
        requests = gateway.execute_channels.call_args.args[0]
        assert [r.index for r in requests if r.dispatchable] == [
            "assets_tnt_0000000000000001_read",
            "segments_tnt_0000000000000001_read",
        ]

    def test_each_channel_gets_its_own_compiled_body(self, wired):
        """Two channels, two bodies. Sharing one would compile the segment channel's clause
        against the asset projection's bindings."""
        _store, gateway = wired
        _post({"q": "concert"})
        bodies = [r.body for r in gateway.execute_channels.call_args.args[0] if r.dispatchable]
        assert len(bodies) == 2
        assert all(b is not None for b in bodies)

    def test_read_aliases_are_targeted_never_revision_indexes(self, wired):
        """Naming a physical revision is how a route keeps reading the old index after
        a rebuild has moved the alias. The tenant is the caller's, never another."""
        _store, gateway = wired
        _post({"q": "concert"})
        assert gateway.execute_channels.call_args.kwargs["tenant_id"] == _TENANT
        for request in gateway.execute_channels.call_args.args[0]:
            assert request.index.endswith(f"_{_TENANT}_read")
            assert "_r0" not in request.index

    def test_scores_are_always_requested(self, wired):
        """Still needed, for a narrower reason than before. The score no longer orders
        the merged list honestly — it is not comparable across indexes — but it is what
        explains ordering WITHIN a kind, and the client cannot render relevance without
        it."""
        _store, gateway = wired
        _post({"q": "concert"})
        assert gateway.execute_channels.call_args.kwargs["include_score"] is True

    def test_no_lexical_channel_is_reported_as_unavailable(self, wired):
        """`channelFusionNotEnabled` is GONE, and its absence is the point: the interim reason
        existed only while one channel of several was dispatched, and it was deliberately kept
        out of the permanent vocabulary so that deleting it would signal the gap closing."""
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        assert [d for d in plan["degradations"] if d["kind"] == "channelUnavailable"] == []
        assert "channelFusionNotEnabled" not in json.dumps(plan)

    def test_the_plan_accounts_for_every_declared_channel(self, wired):
        """A channel missing from the plan is indistinguishable from one that was never
        declared, so a lane dropping out of retrieval would look like a profile that
        never had it."""
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        assert [c["channelId"] for c in plan["channels"]] == ["assets", "segments"]
        assert [c["searched"] for c in plan["channels"]] == [True, True]

    def test_a_full_fan_out_is_not_partial(self, wired):
        """Stated as its own fact rather than left to be inferred from the channel list,
        because that inference is the kind every consumer redoes and one gets
        backwards."""
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        assert plan["partial"] is False

    def test_the_plan_reports_the_diversity_cap_and_what_it_removed(self, wired):
        """A cap that silently suppresses nothing is indistinguishable from a corpus that
        happened to be diverse, and the two lead to opposite next actions — so the plan
        reports the cap, that it RAN, and the rows it took.

        It now runs, where before it could not: it is applied at materialization, over the
        whole ordering. Applied per page the counter resets at every boundary and page 2
        shows exactly what page 1 suppressed."""
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        assert plan["diversity"] == {
            "maxRowsPerAsset": 3,
            "applied": True,
            "rowsSuppressed": 0,
            "assetsCapped": [],
        }

    def test_the_reported_cap_is_the_profiles_own(self, wired):
        store, _gateway = wired
        store.list_profiles.return_value = [_profile(max_rows_per_asset=7)]
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        assert plan["diversity"]["maxRowsPerAsset"] == 7


class TestTheResponseShape:
    def test_counts_are_returned_per_kind(self, wired):
        """Per-kind counts ADD across channels, but a distinct-asset total does not.

        Each projection holds exactly one kind, so `byDocumentKind` is a union and
        `matchedDocuments` a sum. A distinct ASSET count cannot be summed — an asset
        matching in both the asset and the segment lane would be counted twice — and a
        cross-index cardinality union is not expressible in one aggregation. So the asset
        figure is reported PER CHANNEL under `assetsByChannel` rather than as an invented
        fused total.
        """
        counts = _body(_post({"q": "concert"}))["data"]["counts"]
        assert "assets" not in counts
        assert counts["assetsByChannel"] == {"assets": 40, "segments": 40}
        # Doubled because the fan-out stub answers BOTH channels with the same staged
        # aggregation. In deployment each projection holds exactly one kind, so the two
        # lanes contribute disjoint keys and nothing overlaps; what this asserts is that
        # `byDocumentKind` is combined across channels rather than taken from whichever
        # channel happened to answer last.
        assert counts["byDocumentKind"] == {"asset": 24, "chunk": 682}

    def test_pagination_carries_no_blended_total(self, wired):
        """A single number over a mix of kinds answers neither "how many videos" nor
        "how many places to look", and it is the number a user quotes back. The raw
        tally survives as `counts.matchedDocuments`, summed over the channels that
        answered — here two, each staged with the same 353."""
        data = _body(_post({"q": "concert"}))["data"]
        assert "total" not in data["pagination"]
        assert data["counts"]["matchedDocuments"] == 706

    def test_the_plan_names_the_profile_and_the_projection(self, wired):
        """Physical index selection is never a user control, but hiding which
        projection answered makes an incident unexplainable."""
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        assert plan["profile"]["profileId"] == "sp-content"
        # `projection` is SINGULAR and is the first channel's — the plan is built from that
        # channel's compilation. It is not a claim that one index served a two-kind query:
        # every projection that answered is named per channel under `channels`, which is
        # where an incident is actually explained.
        assert plan["projection"]["projectionId"] == "asset"
        assert [c["channelId"] for c in plan["channels"]] == ["assets", "segments"]
        assert [c["index"] for c in plan["channels"]] == [
            "assets_tnt_0000000000000001_read",
            "segments_tnt_0000000000000001_read",
        ]

    def test_facets_carry_their_binding_label(self, wired):
        facets = _body(_post({"q": "concert"}))["data"]["facets"]
        assert facets[TAGS]["label"] == "Tags"

    def test_the_page_size_is_echoed(self, wired):
        data = _body(_post({"q": "concert", "pageSize": 10}))["data"]
        assert data["pagination"]["pageSize"] == 10


class TestRequestOptions:
    def test_no_version_clause_is_compiled(self, wired):
        _store, gateway = wired
        _post({"q": "concert"})
        body = dispatched_body(gateway)
        assert "is_latest_version" not in json.dumps(body)

    def test_an_oversized_page_is_a_client_error(self, wired):
        assert _post({"q": "x", "pageSize": 5000})["statusCode"] == 400

    def test_a_non_numeric_page_size_is_a_client_error_not_a_500(self, wired):
        """`int("abc")` raises, and an unhandled raise here reports a malformed
        request as a server fault — which sends the reader looking for an outage."""
        for bad in ("abc", "10.5", "1e3", {}, []):
            resp = _post({"q": "x", "pageSize": bad})
            assert resp["statusCode"] == 400, f"pageSize={bad!r} gave {resp['statusCode']}"

    def test_an_absent_or_empty_page_size_falls_back_to_the_default(self, wired):
        for absent in ({}, {"pageSize": None}, {"pageSize": ""}):
            resp = _post({"q": "x", **absent})
            assert resp["statusCode"] == 200, f"{absent} gave {resp['statusCode']}"

    def test_a_malformed_cursor_serves_page_one(self, wired):
        """A bookmarked or hand-edited cursor must not 400."""
        assert _post({"q": "x", "cursor": "!!!not-a-cursor"})["statusCode"] == 200


class TestChannelUnavailabilityReachesTheCaller:
    """A search that could not run must not answer 200 with an empty page."""

    def test_every_channel_failing_is_a_503_not_an_empty_page(self):
        from domain.channel_execution import channel_unavailable

        with (
            patch(f"{_ROUTE}.profile_store") as store,
            patch(f"{_ROUTE}.search_gateway") as gateway,
            patch(f"{_ROUTE}.result_set_store"),
            patch(f"{_ROUTE}.get_current_context") as ctx_fn,
        ):
            store.list_profiles.return_value = [_profile()]
            store.get_default_profile_id.return_value = "sp-content"
            store.latest_binding_projection.side_effect = lambda _t, p: _bindings(p)
            gateway.execute_channels.side_effect = AllChannelsUnavailable(
                [
                    channel_unavailable(
                        "assets", "assets_tnt_0000000000000001_read", reason="indexMissing"
                    ),
                    channel_unavailable(
                        "segments", "segments_tnt_0000000000000001_read", reason="indexMissing"
                    ),
                ]
            )
            ctx = MagicMock()
            ctx.tenant_id = "tnt_0000000000000001"
            ctx.has_permission.return_value = True
            ctx_fn.return_value = ctx

            resp = _post({"q": "concert"})

        assert resp["statusCode"] == 503
        body = _body(resp)
        assert body["error"]["code"] == "SEARCH_UNAVAILABLE"
        # Not "search is unavailable" alone: an operator needs to know WHICH lane.
        assert [d["field"] for d in body["error"]["details"]] == ["assets", "segments"]
        assert "indexMissing" in body["error"]["details"][0]["message"]

    def test_the_503_message_denies_being_an_empty_library(self):
        """The whole point. A caller shown an empty page concludes the library is empty;
        the wording has to close that reading off explicitly."""
        from domain.channel_execution import channel_unavailable

        with (
            patch(f"{_ROUTE}.profile_store") as store,
            patch(f"{_ROUTE}.search_gateway") as gateway,
            patch(f"{_ROUTE}.result_set_store"),
            patch(f"{_ROUTE}.get_current_context") as ctx_fn,
        ):
            store.list_profiles.return_value = [_profile()]
            store.get_default_profile_id.return_value = "sp-content"
            store.latest_binding_projection.side_effect = lambda _t, p: _bindings(p)
            gateway.execute_channels.side_effect = AllChannelsUnavailable(
                [
                    channel_unavailable(
                        "assets", "assets_tnt_0000000000000001_read", reason="indexMissing"
                    )
                ]
            )
            ctx = MagicMock()
            ctx.tenant_id = "tnt_0000000000000001"
            ctx.has_permission.return_value = True
            ctx_fn.return_value = ctx

            resp = _post({"q": "concert"})

        assert "not an empty library" in _body(resp)["error"]["message"]

    def test_an_fgac_denial_is_a_403(self, wired):
        _store, gateway = wired
        gateway.execute_channels.side_effect = FgacDenialError("no permissions")
        resp = _post({"q": "concert"})
        assert resp["statusCode"] == 403
        assert _body(resp)["error"]["code"] == "FORBIDDEN"


class TestEveryLexicalChannelDispatches:
    def test_a_vector_channel_is_never_dispatched_lexically(self, wired):
        """Its body is a KNN query, not a compiled `bool`. Dispatching it would either
        fail or, worse, silently send it a lexical body and return lexical rows from a
        lane the user believes is semantic."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(
                channels=(
                    SearchChannel(
                        channel_id="vectors",
                        projection="segment",
                        kind=ChannelKind.VECTOR,
                        index_id="idx-1",
                    ),
                    SearchChannel(
                        channel_id="assets",
                        projection="asset",
                        kind=ChannelKind.LEXICAL,
                        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                    ),
                )
            )
        ]
        _post({"q": "concert"})
        assert dispatched_request(gateway).channel_id == "assets"

    def test_the_skipped_vector_channel_says_why(self, wired):
        store, _gateway = wired
        store.list_profiles.return_value = [
            _profile(
                channels=(
                    SearchChannel(
                        channel_id="assets",
                        projection="asset",
                        kind=ChannelKind.LEXICAL,
                        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                    ),
                    SearchChannel(
                        channel_id="vectors",
                        projection="segment",
                        kind=ChannelKind.VECTOR,
                        index_id="idx-1",
                    ),
                )
            )
        ]
        plan = _body(_post({"q": "concert"}))["data"]["searchPlan"]
        vectors = next(c for c in plan["channels"] if c["channelId"] == "vectors")
        # Semantic was not requested: a choice, named as one, and not shown to the reader.
        assert vectors["reason"] == "semanticNotRequested"
        degradation = next(d for d in plan["degradations"] if d.get("channelId") == "vectors")
        assert degradation["userVisible"] is False

    def test_bindings_come_from_the_dispatched_channels_projection(self, wired):
        """The bindings that compile the query must be the ones for the index it runs
        against, or every clause resolves to a field that is not there."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(
                channels=(
                    SearchChannel(
                        channel_id="segments",
                        projection="segment",
                        kind=ChannelKind.LEXICAL,
                        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                    ),
                )
            )
        ]
        _post({"q": "concert"})
        assert store.latest_binding_projection.call_args.args[1] == "segment"
        assert dispatched_request(gateway).index == "segments_tnt_0000000000000001_read"

    def test_a_vector_only_profile_is_refused_not_answered_lexically(self, wired):
        """Answering it lexically would search an index the profile never asked for with
        a field set it never declared — returning the tenant's whole corpus in arbitrary
        order, looking like results."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(
                channels=(
                    SearchChannel(
                        channel_id="vectors",
                        projection="segment",
                        kind=ChannelKind.VECTOR,
                        index_id="idx-1",
                    ),
                )
            )
        ]

        resp = _post({"q": "concert"})

        assert resp["statusCode"] == 503
        body = _body(resp)
        assert body["error"]["code"] == "SEARCH_UNAVAILABLE"
        assert body["error"]["details"] == [
            {"field": "vectors", "message": "skipped: semanticRetrievalUnavailable"}
        ]
        # Nothing was dispatched, so nothing was compiled against the wrong bindings.
        assert gateway.execute_channels.call_count == 0


class TestNoProfileMeansNoGuessing:
    def test_no_available_profile_is_a_503(self, wired):
        """503, not an empty 200 and not a fallback field: with no profile there are no
        bindings, and guessing a default field is the unvalidated behaviour the binding
        model removes (plan E.4)."""
        store, gateway = wired
        store.list_profiles.return_value = []
        store.get_default_profile_id.return_value = None

        resp = _post({"q": "concert"})

        assert resp["statusCode"] == 503
        assert gateway.execute_channels.call_count == 0

    def test_capabilities_and_search_resolve_the_same_way(self, wired):
        """If they diverged, the UI would advertise controls the query path drops —
        which is how a facet over nothing looked like a working filter."""
        from handler import app

        store, _gateway = wired
        resp = app.resolve(_api_event("GET", "/search/capabilities"), None)
        data = _body(resp)["data"]

        assert data["profile"]["profileId"] == "sp-content"
        assert [f["fieldId"] for f in data["facets"]] == [TAGS]
        asked = {c.args[1] for c in store.latest_binding_projection.call_args_list}
        assert "asset" in asked

    def test_capabilities_names_each_facet_by_its_binding(self, wired):
        """The `@` picker finds a facet by name. A minted id (`fld-41b3…`) has no client-side
        translation, so without the binding's logical name a tenant-authored facet could
        only be shown — and matched — as its hex id."""
        from handler import app

        data = _body(app.resolve(_api_event("GET", "/search/capabilities"), None))["data"]
        assert data["facets"] == [{"fieldId": TAGS, "control": "multiselect", "label": "Tags"}]

    def test_capabilities_names_each_sort_by_its_binding(self, wired):
        """A sort menu built from the minted id read "Fld system asset title"."""
        from domain.profile import SortBinding
        from handler import app

        store, _gateway = wired
        store.list_profiles.return_value = [_profile(sorts=(SortBinding(field_id=TITLE),))]
        data = _body(app.resolve(_api_event("GET", "/search/capabilities"), None))["data"]
        assert data["sorts"] == [{"fieldId": TITLE, "defaultOrder": "desc", "label": "Title"}]

    def test_capabilities_reports_the_targeted_kinds(self, wired):
        """The client renders a heterogeneous list, so it needs to know which
        renderers it needs BEFORE the first page — inferring them from whatever page 1
        contained would leave a moment unrenderable on an all-asset page."""
        from handler import app

        data = _body(app.resolve(_api_event("GET", "/search/capabilities"), None))["data"]
        assert data["targets"] == ["assets", "segments"]


def _segment(
    segment_id: str,
    *,
    start: int,
    end: int,
    namespace: str,
    score: float,
    asset_id: str = "a1",
) -> dict:
    return {
        "document_kind": "segment",
        "asset_id": asset_id,
        "segment_id": segment_id,
        "namespace": namespace,
        "start_ms": start,
        "end_ms": end,
        "score": score,
        # The projections write `doc_id` into the body, and the read path needs it: the
        # materialized ordering stores row identities and fetches documents by id, so a row
        # without one is a row no page can render.
        "doc_id": f"tnt_0000000000000001:{asset_id}:{namespace}:1:{segment_id}",
    }


#: Three namespaces describing 0–7 s of one asset: the plan's G acceptance case, as the
#: gateway would hand it to the route.
_OVERLAPPING = [
    _segment("s1", start=0, end=7000, namespace="audio.transcript", score=4.0),
    _segment("s2", start=1000, end=6000, namespace="audio.speaker-turns", score=2.0),
    _segment("s3", start=2000, end=5000, namespace="video.scenes", score=1.0),
]


def _mergeable_result(**kw):
    kw.setdefault("items", list(_OVERLAPPING))
    kw.setdefault("sort_values", [[4.0, "s1"], [2.0, "s2"], [1.0, "s3"]])
    kw.setdefault("next_cursor", "cursor-past-the-last-FETCHED-document")
    return _gateway_result(**kw)


def _standalone(count: int, *, first_index: int = 0, one_asset: bool = False) -> list[dict]:
    """Segments far enough apart in time that none of them merge with any other.

    Args:
        count: How many to build.
        first_index: Where to start numbering, for building two disjoint batches.
        one_asset: Put every segment on the SAME asset. Off by default because the
            diversity cap is on by default at three rows per asset — a pagination test
            built on one asset would be measuring the cap, not the paging.
    """
    return [
        _segment(
            f"t{i}",
            # Offset past the overlapping trio so these never join it.
            start=1_000_000 * (i + 1),
            end=1_000_000 * (i + 1) + 5000,
            namespace="audio.transcript",
            score=0.5,
            asset_id="a1" if one_asset else f"a{i}",
        )
        for i in range(first_index, first_index + count)
    ]


def _sorts(count: int) -> list[list]:
    """One descending sort tuple per fetched document, as OpenSearch returns them."""
    return [[float(100 - i), f"d{i}"] for i in range(count)]


def _segments_profile(**kw) -> SearchProfile:
    """A profile with exactly ONE lexical channel.

    The two-channel default is right for fan-out tests, but it makes every number in a
    merge, fusion or pagination test a fact about the stub instead of the pipeline: the
    fan-out stub answers every channel with the same staged documents, so counts double and
    two identical rows arrive for fusion to dedupe. One channel keeps those numbers facts
    about the code under test.
    """
    kw.setdefault("targets", ("segments",))
    kw.setdefault(
        "channels",
        (
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
    )
    return _profile(**kw)


@pytest.fixture
def one_channel(wired):
    """`wired`, narrowed to a single lexical channel. Returns ``(store, gateway)``."""
    store, gateway = wired
    store.list_profiles.return_value = [_segments_profile()]
    return store, gateway


class TestMomentMerging:
    """Plan G at the route: overlapping segments arrive as three documents and leave as one
    row — and the merge now runs over each channel's WHOLE retrieved window, before fusion.

    Before fusion, because otherwise eight face segments covering one instant enter fusion as
    eight competing rows: the segment-count bias that inflates an asset for having been finely
    segmented. Merging afterwards cannot undo it — by then the eight have already crowded out
    other assets' rows.
    """

    def test_overlapping_segments_return_one_row(self, one_channel):
        _staged[0] = _mergeable_result()
        items = _body(_post({"q": "dividend"}))["data"]["items"]
        merged = [i for i in items if i.get("merged")]
        assert len(merged) == 1
        assert len(merged[0]["contributors"]) == 3

    def test_the_row_names_its_contributing_namespaces(self, one_channel):
        """The one-line answer to "why is this moment in my results"."""
        _staged[0] = _mergeable_result()
        items = _body(_post({"q": "dividend"}))["data"]["items"]
        merged = next(i for i in items if i.get("merged"))
        assert merged["contributingNamespaces"] == [
            "audio.speaker-turns",
            "audio.transcript",
            "video.scenes",
        ]

    def test_the_merge_report_is_scoped_to_the_RESULT_SET_not_a_page(self, one_channel):
        """The scope changed with the pipeline. Merging used to run over a page-sized window,
        so its numbers could only be page-scoped; it now runs over the whole retrieved window
        once, before fusion, so `rowsRemoved` is a fact about the ordering rather than about
        wherever the page boundary happened to fall."""
        _staged[0] = _mergeable_result()
        merge = _body(_post({"q": "dividend"}))["data"]["merge"]
        assert merge["applied"] is True
        assert merge["scope"] == "resultSet"
        assert merge["rowsRemoved"] == merge["contributors"] - merge["moments"]

    def test_the_report_makes_the_merge_falsifiable(self, one_channel):
        """`contributors - moments` is exactly how many rows it removed, and re-running with
        `mergeMoments: false` must return that many more."""
        _staged[0] = _mergeable_result()
        merged_page = _body(_post({"q": "dividend"}))["data"]
        removed = merged_page["merge"]["rowsRemoved"]

        _staged[0] = _mergeable_result()
        raw_page = _body(_post({"q": "dividend", "mergeMoments": False}))["data"]

        assert len(raw_page["items"]) == len(merged_page["items"]) + removed

    def test_disabling_the_merge_returns_the_raw_contributors(self, one_channel):
        _staged[0] = _mergeable_result()
        data = _body(_post({"q": "dividend", "mergeMoments": False}))["data"]
        assert len(data["items"]) == 3
        assert data["merge"]["applied"] is False

    def test_a_request_cannot_switch_merging_on(self, one_channel):
        """Defeat-only (plan G5). A profile with merging disabled never had its span validated
        at publish, and honouring an unvalidated span at query time is how a 0-second or
        hour-long span reaches the merge."""
        store, _gateway = one_channel
        store.list_profiles.return_value = [_segments_profile(merge_moments=False)]
        _staged[0] = _mergeable_result()
        data = _body(_post({"q": "dividend", "mergeMoments": True}))["data"]
        assert data["merge"]["applied"] is False
        assert len(data["items"]) == 3

    def test_the_profile_span_governs_the_merge(self, one_channel):
        """A span too short to bridge the trio leaves them separate, which proves the number
        reaching the merge is the profile's and not a constant."""
        store, _gateway = one_channel
        store.list_profiles.return_value = [_segments_profile(max_moment_span_seconds=0.5)]
        _staged[0] = _mergeable_result()
        data = _body(_post({"q": "dividend"}))["data"]
        assert data["merge"]["maxSpanSeconds"] == 0.5
        assert len(data["items"]) == 3

    def test_counts_are_unaffected_by_the_merge(self, one_channel):
        """Counts come from the channels' own aggregations over the whole filtered set, so
        they are independent of merging, fusion, the diversity cap and the pagination bound.
        A merge that changed them would be reporting the page as the corpus."""
        _staged[0] = _mergeable_result()
        data = _body(_post({"q": "dividend"}))["data"]
        assert data["counts"]["matchedDocuments"] == 353


class TestTheMaterializedOrdering:
    """The relevance regime: the ordering is computed once and paged from."""

    def test_the_ordering_is_materialized_and_stored(self, one_channel):
        # `pageSize: 1` so a NEXT page exists. The store is written only when a later page
        # can ask for it — a set that fits in one page issues no cursor, and the only reader
        # is the pagination path, so storing it would be a write nothing can ever read.
        _staged[0] = _gateway_result(items=_standalone(3))
        _post({"q": "dividend", "pageSize": 1})
        result_store = _result_store()
        assert result_store.save.call_count == 1
        stored = result_store.save.call_args.args[0]
        assert stored.tenant_id == "tnt_0000000000000001"
        assert stored.rows

    def test_the_stored_set_is_bounded_at_the_profiles_fusion_depth(self, one_channel):
        """`bounded_at` is stored rather than recomputed, so a profile edited mid-paging
        cannot change what "past the end" means for a set that is already fixed."""
        _staged[0] = _gateway_result(items=_standalone(3))
        _post({"q": "dividend", "pageSize": 1})
        assert _result_store().save.call_args.args[0].bounded_at == DEFAULT_FUSION_DEPTH

    def test_a_set_that_fits_one_page_is_not_stored(self, one_channel):
        """The write is skipped when no later page can ever ask for it.

        `page_of` issues no cursor once the set is exhausted, and `load` is gated on a
        non-zero offset — so the only reader is the pagination path. Storing a single-page
        set serialised up to `bounded_at` rows into DynamoDB where nothing could read them,
        and thanks to the per-asset diversity cap that is the COMMON case on a blended
        query, not an edge.
        """
        _staged[0] = _gateway_result(items=_standalone(3))
        _post({"q": "dividend", "pageSize": 50})
        assert _result_store().save.call_count == 0

    def test_page_one_does_not_read_the_cache(self, one_channel):
        """There is nothing to resume, so reading would cost a round trip to learn what the
        request already implies."""
        _staged[0] = _mergeable_result()
        _post({"q": "dividend"})
        assert _result_store().load.call_count == 0

    def test_the_cursor_is_an_offset_not_a_sort_tuple(self, one_channel):
        """A fused ordering is not any index's sort order, so no sort tuple can resume it."""
        from shared_utilities import decode_cursor

        _staged[0] = _mergeable_result(items=_standalone(30), sort_values=_sorts(30))
        data = _body(_post({"q": "dividend", "pageSize": 10}))["data"]
        assert data["pagination"]["hasMore"] is True
        assert decode_cursor(data["pagination"]["nextCursor"]) == {"offset": 10}

    def test_page_two_reads_the_cache_rather_than_re_fusing(self, one_channel):
        """Re-running fusion per page would be O(page x depth) work with an ordering that
        could shift under it."""
        from shared_utilities import encode_cursor

        _staged[0] = _mergeable_result(items=_standalone(30), sort_values=_sorts(30))
        _post({"q": "dividend", "pageSize": 10})
        result_store = _result_store()
        materialized = result_store.save.call_args.args[0]

        result_store.load.return_value = materialized
        _gateway_mock().execute_channels.reset_mock()
        data = _body(
            _post({"q": "dividend", "pageSize": 10, "cursor": encode_cursor({"offset": 10})})
        )["data"]

        assert result_store.load.call_count == 1
        assert _gateway_mock().execute_channels.call_count == 0
        assert len(data["items"]) == 10

    def test_a_cache_miss_re_materializes_rather_than_emptying_the_page(self, one_channel):
        """A miss is a latency event, never an empty page — and the re-run produces the same
        ordering, because fusion's ordering is total and reproducible."""
        from shared_utilities import encode_cursor

        _staged[0] = _mergeable_result(items=_standalone(30), sort_values=_sorts(30))
        _result_store().load.return_value = None
        data = _body(
            _post({"q": "dividend", "pageSize": 10, "cursor": encode_cursor({"offset": 10})})
        )["data"]
        assert len(data["items"]) == 10

    def test_paging_to_the_end_never_repeats_or_skips_a_row(self, one_channel):
        """Acceptance criterion 3, walked rather than spot-checked: a repeat or a skip is
        invisible on any single page."""
        _staged[0] = _mergeable_result(items=_standalone(23), sort_values=_sorts(23))
        _post({"q": "dividend", "pageSize": 5})
        materialized = _result_store().save.call_args.args[0]
        _result_store().load.return_value = materialized

        seen: list[str] = []
        cursor = None
        for _ in range(10):
            request = {"q": "dividend", "pageSize": 5}
            if cursor:
                request["cursor"] = cursor
            data = _body(_post(request))["data"]
            seen.extend(i["segmentId"] for i in data["items"])
            cursor = data["pagination"]["nextCursor"]
            if not cursor:
                break

        assert len(seen) == len(set(seen)) == 23

    def test_the_documents_are_fetched_by_id_for_a_cached_page(self, one_channel):
        """The cache stores row IDENTITIES, never documents: the ordering is the expensive,
        unrepeatable part, while a document can go stale independently of it."""
        from shared_utilities import encode_cursor

        _staged[0] = _mergeable_result(items=_standalone(30), sort_values=_sorts(30))
        _post({"q": "dividend", "pageSize": 10})
        _result_store().load.return_value = _result_store().save.call_args.args[0]
        gateway = _gateway_mock()
        gateway.fetch_documents.reset_mock()

        _post({"q": "dividend", "pageSize": 10, "cursor": encode_cursor({"offset": 10})})

        refs = gateway.fetch_documents.call_args.args[0]
        assert len(refs) == 10
        assert all(index.endswith(f"_{_TENANT}_read") for index, _doc_id in refs)

    def test_a_merged_rows_synthesis_survives_the_round_trip(self, one_channel):
        """A merged row's `doc_id` is its REPRESENTATIVE contributor's, so fetching by id
        returns ONE of the three segments. The widened span and the contributor list are
        outputs of the merge that no stored document holds — carried on the row, or the
        moment silently degrades into a plain single hit on every page after the first."""
        from shared_utilities import encode_cursor

        # Two unmergeable rows first so the merged moment lands on page TWO, which is the
        # only page rendered from the cache.
        _staged[0] = _mergeable_result(
            items=_standalone(2) + list(_OVERLAPPING),
            sort_values=_sorts(5),
        )
        _post({"q": "dividend", "pageSize": 2})
        _result_store().load.return_value = _result_store().save.call_args.args[0]

        page_two = _body(
            _post({"q": "dividend", "pageSize": 2, "cursor": encode_cursor({"offset": 2})})
        )["data"]["items"]

        assert len(page_two) == 1
        moment = page_two[0]
        assert moment["merged"] is True
        assert len(moment["contributors"]) == 3
        assert moment["contributingNamespaces"] == [
            "audio.speaker-turns",
            "audio.transcript",
            "video.scenes",
        ]
        # The span is the widened one, not the representative contributor's own.
        assert (moment["startMs"], moment["endMs"]) == (0, 7000)


class TestTheBoundIsNamedNeverAnEmptyPage:
    def test_reaching_the_bound_names_the_reason(self, one_channel):
        """An empty page reads as "no more matches", which is false: there are more matches
        and this service chose not to rank them."""
        store, _gateway = one_channel
        store.list_profiles.return_value = [_segments_profile(fusion=FusionSettings(depth=3))]
        _staged[0] = _mergeable_result(items=_standalone(3), sort_values=_sorts(3))

        plan = _body(_post({"q": "dividend", "pageSize": 3}))["data"]["searchPlan"]

        bounded = [d for d in plan["degradations"] if d["reason"] == "resultsBoundedByFusionDepth"]
        assert bounded
        assert bounded[0]["userVisible"] is True
        assert bounded[0]["feature"] == "pagination"

    def test_a_result_set_short_of_its_bound_reports_nothing(self, one_channel):
        """That set genuinely ended, so claiming a bound would invent a limitation."""
        _staged[0] = _mergeable_result(items=_standalone(2), sort_values=_sorts(2))
        plan = _body(_post({"q": "dividend", "pageSize": 10}))["data"]["searchPlan"]
        assert "resultsBoundedByFusionDepth" not in json.dumps(plan)


class TestTheDiversityCapNowRuns:
    def test_it_is_applied_at_materialization(self, one_channel):
        """It could not be applied per page: the counter resets at every boundary, so page 2
        would show exactly the rows page 1 suppressed."""
        _staged[0] = _mergeable_result(
            items=_standalone(10, one_asset=True), sort_values=_sorts(10)
        )
        plan = _body(_post({"q": "dividend"}))["data"]["searchPlan"]
        assert plan["diversity"]["applied"] is True
        assert plan["diversity"]["maxRowsPerAsset"] == 3

    def test_it_caps_one_assets_rows_and_reports_what_it_removed(self, one_channel):
        """Ten separate moments of one asset is not a defect in the data — but a first page
        made of them answers "which asset" when the user asked "which assets"."""
        _staged[0] = _mergeable_result(
            items=_standalone(10, one_asset=True), sort_values=_sorts(10)
        )
        data = _body(_post({"q": "dividend", "pageSize": 20}))["data"]
        assert len(data["items"]) == 3
        assert data["searchPlan"]["diversity"]["rowsSuppressed"] == 7
        assert data["searchPlan"]["diversity"]["assetsCapped"] == ["a1"]

    def test_a_deeper_cap_keeps_more_rows(self, one_channel):
        store, _gateway = one_channel
        store.list_profiles.return_value = [_segments_profile(max_rows_per_asset=6)]
        _staged[0] = _mergeable_result(
            items=_standalone(10, one_asset=True), sort_values=_sorts(10)
        )
        data = _body(_post({"q": "dividend", "pageSize": 20}))["data"]
        assert len(data["items"]) == 6


class TestPerChannelRetrievalDepth:
    def test_each_channel_asks_for_its_own_declared_depth(self, wired):
        """Per channel because a lane of millions of transcript units and a lane of thousands
        of assets do not need the same depth to contribute their best rows."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(
                channels=(
                    SearchChannel(
                        channel_id="assets",
                        projection="asset",
                        kind=ChannelKind.LEXICAL,
                        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                        retrieve_depth=40,
                    ),
                    SearchChannel(
                        channel_id="segments",
                        projection="segment",
                        kind=ChannelKind.LEXICAL,
                        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                        retrieve_depth=250,
                    ),
                )
            )
        ]
        _staged[0] = _mergeable_result()
        _post({"q": "dividend"})
        sizes = [
            r.body["size"] for r in gateway.execute_channels.call_args.args[0] if r.dispatchable
        ]
        assert sizes == [40, 250]

    def test_a_channel_cannot_retrieve_deeper_than_the_fused_set_holds(self, wired):
        """Retrieving deeper spends cluster work on rows discarded before they can be paged
        to."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(
                fusion=FusionSettings(depth=50),
                channels=(
                    SearchChannel(
                        channel_id="assets",
                        projection="asset",
                        kind=ChannelKind.LEXICAL,
                        keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
                        retrieve_depth=900,
                    ),
                ),
            )
        ]
        _staged[0] = _mergeable_result()
        _post({"q": "dividend"})
        assert dispatched_request(gateway).body["size"] == 50


class TestTheSemanticMomentReachesTheClientUnderItsPublicName:
    """The clip evidence is renamed at the one place a row becomes an API item.

    The document carries it as ``_semanticMoment``, where the leading underscore says
    "computed by retrieval, never stored" — worth signalling on a dict that also holds real
    projection fields. But the envelope's camelisation leaves a leading underscore ALONE
    (``start_ms`` becomes ``startMs``; ``_semanticMoment`` stays ``_semanticMoment``), so
    shipping the internal name would force every client to know an internal convention to
    read its own results.

    This is the last hop in a chain that has already broken twice in this feature — the key
    was computed and dropped at the row cache, and clip rows collided at fusion — so the
    rename gets a test rather than a comment.
    """

    def test_the_underscored_internal_name_does_not_reach_the_item(self, wired) -> None:
        module = _route_module()
        rows = [
            SimpleNamespace(
                doc_id="a-1",
                document_kind="asset",
                score=0.031,
                matched_by=("video-visual",),
                overlay={
                    module.MOMENT_KEY: {"startSeconds": 12.5, "endSeconds": 18.25},
                    "start_ms": 12_500,
                    "end_ms": 18_250,
                },
            )
        ]
        module.search_gateway.fetch_documents.side_effect = lambda refs, **_kw: {
            "a-1": {"asset_id": "a-1", "doc_id": "a-1", "document_kind": "asset"}
        }

        items, missing = module._documents_for(rows, tenant_id=_TENANT)

        assert missing == 0
        assert module.MOMENT_KEY not in items[0], "the internal name must not ship"
        assert items[0][module.PUBLIC_MOMENT_KEY] == {
            "startSeconds": 12.5,
            "endSeconds": 18.25,
        }

    def test_the_public_name_survives_the_envelopes_camelisation(self) -> None:
        """``semanticMoment`` is already camelCase, so it passes through untouched — while
        the span it travels with is converted. Both halves have to arrive under the names
        the client declares, and they come from different mechanisms."""
        from shared_utilities import to_camel_case_dict

        module = _route_module()
        converted = to_camel_case_dict(
            {
                "asset_id": "a-1",
                "start_ms": 12_500,
                "end_ms": 18_250,
                module.PUBLIC_MOMENT_KEY: {"startSeconds": 12.5},
            }
        )

        assert module.PUBLIC_MOMENT_KEY in converted
        assert converted["startMs"] == 12_500
        assert converted["endMs"] == 18_250

    def test_several_moments_of_one_asset_each_get_their_own_evidence(self, wired) -> None:
        """The rows share a ``doc_id`` and re-fetch ONE document, so the per-row overlay is
        the only thing that distinguishes them. A rename that mutated the shared fetched
        document instead of each item would give every moment the last one's evidence."""
        module = _route_module()
        rows = [
            SimpleNamespace(
                doc_id="a-1",
                document_kind="asset",
                score=0.03,
                matched_by=("video-visual",),
                overlay={
                    module.MOMENT_KEY: {"startSeconds": start},
                    "start_ms": int(start * 1000),
                },
            )
            for start in (0.0, 20.0)
        ]
        module.search_gateway.fetch_documents.side_effect = lambda refs, **_kw: {
            "a-1": {"asset_id": "a-1", "doc_id": "a-1", "document_kind": "asset"}
        }

        items, _missing = module._documents_for(rows, tenant_id=_TENANT)

        assert [i[module.PUBLIC_MOMENT_KEY]["startSeconds"] for i in items] == [0.0, 20.0]
