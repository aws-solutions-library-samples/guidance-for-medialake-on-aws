"""A malformed request body must answer 400, not 500.

Raised in review. `POST /search` already stated the rule for `pageSize` and applied it,
but two other body values still went straight into a coercion:

* `min(int(body.get("limit") or 20), 50)` on `/search/suggestions` — `int("abc")` raises
  ValueError and `int([])` raises TypeError, both surfacing as a 500. The `min()` also
  bounds only the ceiling, so `limit: -5` stayed -5 and reached OpenSearch as a
  negative `size`.
* `body.get("filters") or {}` on `/search` — tolerant of a *falsy* wrong type only.
  `"filters": []` worked by accident; `"filters": [{"a": 1}]` reached `.get` on a list
  and raised AttributeError.

The distinction matters beyond tidiness: a 500 tells the caller the service is broken
and tells the operator to look at the service, when the fix is in the request. It also
lands in the 5xx error budget, so a client looping on a bad body reads as an outage.

"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest
from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.profile import (
    ChannelKind,
    FacetBinding,
    KeywordFieldBinding,
    ProfileStatus,
    SearchChannel,
    SearchProfile,
)

TITLE = "fld-system-asset-title"
TAGS = "fld-system-asset-tags"
_ROUTE = "routes.content_search"

from tests.search.conftest import (  # noqa: E402 — after the sys.path setup conftest does
    stub_channel_fanout,
)


def _api_event(method: str, path: str, *, body: dict | None = None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "pathParameters": None,
        "queryStringParameters": {},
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


def _bindings() -> BindingProjection:
    """TAGS carries SUGGEST as well as FACET, so it survives `executable_view`."""
    return BindingProjection(
        projection="asset",
        revision=1,
        manifest_hash="h1",
        bindings={
            TITLE: FieldBinding(
                field_id=TITLE,
                projection="asset",
                projection_revision=1,
                mapping_type="text",
                operation_fields={
                    Operation.KEYWORD: "title",
                    Operation.FACET: "title.keyword",
                },
                logical_name="Title",
            ),
            TAGS: FieldBinding(
                field_id=TAGS,
                projection="asset",
                projection_revision=1,
                mapping_type="keyword",
                operation_fields={
                    Operation.FACET: "tags.keyword",
                    Operation.SUGGEST: "tags.keyword",
                },
                logical_name="Tags",
            ),
        },
    )


def _profile() -> SearchProfile:
    return SearchProfile(
        profile_id="sp-content",
        tenant_id="tnt_0000000000000001",
        name="Content",
        status=ProfileStatus.PUBLISHED,
        revision=3,
        targets=("assets", "segments"),
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
        facets=(FacetBinding(field_id=TAGS),),
        suggest_field_ids=(TAGS,),
    )


@pytest.fixture
def wired():
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.return_value = _bindings()
        stub_channel_fanout(
            gateway,
            lambda: {
                "items": [],
                "next_cursor": None,
                "total": 0,
                "facets": {},
                "counts": {
                    "byDocumentKind": {},
                    "assets": 0,
                    "segments": 0,
                    "matchedDocuments": 0,
                },
            },
            store=result_store,
        )
        gateway.suggest_values.return_value = []
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway


def _post(body: dict, path: str = "/search"):
    from handler import app

    return app.resolve(_api_event("POST", path, body=body), None)


class TestTheRouteCompilesTheCanonicalFilterShape:
    """The canonical shape must reach OpenSearch as a real clause; the flat one is a 400.

    ``_split_filters`` is unit-tested in ``test_content_search_filter_shapes.py``. This is
    the end-to-end half. The assertion that matters is on the dispatched query body, not
    the status code: a flat ``filters`` once answered **200 with unfiltered results**.
    """

    @staticmethod
    def _dispatched_filter_clauses(gateway) -> list[dict]:
        """Every ``filter`` clause in the first dispatched channel request's query body."""
        call = gateway.execute_channels.call_args
        requests = call.kwargs.get("requests") if call.kwargs else None
        if requests is None:
            requests = call.args[0]
        dispatched = [r for r in requests if r.dispatchable]
        assert dispatched, "no channel was dispatchable, so there is no query to assert on"
        return dispatched[0].body["query"]["bool"]["filter"]

    def test_the_canonical_nested_filter_compiles(self, wired):
        _store, gateway = wired
        resp = _post({"q": "concert", "filters": {"values": {TAGS: ["live"]}}})
        assert resp["statusCode"] == 200
        assert {
            "term": {"tags.keyword": {"value": "live", "case_insensitive": True}}
        } in self._dispatched_filter_clauses(gateway)

    @pytest.mark.parametrize(
        "filters",
        [
            pytest.param({TAGS: ["live"]}, id="flat-list"),
            pytest.param({TAGS: "live"}, id="flat-scalar"),
            pytest.param({"values": {TAGS: ["live"]}, "assetType": ["video"]}, id="mixed"),
        ],
    )
    def test_a_flat_filter_is_a_400_and_never_dispatches(self, wired, filters):
        """Refused before any lane runs — not reinterpreted, not run unfiltered."""
        _store, gateway = wired
        resp = _post({"q": "concert", "filters": filters})
        assert resp["statusCode"] == 400
        assert "values" in resp["body"]
        gateway.execute_channels.assert_not_called()

    def test_an_unexposed_field_is_reported_rather_than_silently_dropped(self, wired):
        """Field validation stays in the query builder, which names the cause."""
        resp = _post({"q": "concert", "filters": {"values": {"fld-not-a-facet": ["x"]}}})
        assert resp["statusCode"] == 200
        plan = json.loads(resp["body"])["data"]["searchPlan"]
        reasons = {d.get("reason") for d in plan.get("degradations", [])}
        assert "fieldNotExposedByProfile" in reasons


class TestSearchFiltersMustBeAnObject:
    @pytest.mark.parametrize(
        "filters",
        [
            pytest.param([{"a": 1}], id="non-empty-list"),
            pytest.param("tags", id="string"),
            pytest.param(7, id="number"),
        ],
    )
    def test_a_non_object_filters_is_a_400(self, wired, filters):
        resp = _post({"q": "concert", "filters": filters})
        assert resp["statusCode"] == 400

    @pytest.mark.parametrize(
        "sub_key",
        ["values", "ranges"],
    )
    def test_a_non_object_filters_member_is_a_400(self, wired, sub_key):
        """`filters.values`/`filters.ranges` reach `.items()` in the query builder."""
        resp = _post({"q": "concert", "filters": {sub_key: [{"a": 1}]}})
        assert resp["statusCode"] == 400

    @pytest.mark.parametrize(
        "filters",
        [
            pytest.param(None, id="absent"),
            pytest.param({}, id="empty-object"),
            pytest.param([], id="empty-list-stays-tolerated"),
        ],
    )
    def test_an_empty_filters_still_succeeds(self, wired, filters):
        """The guard must not turn "no filters" into an error."""
        resp = _post({"q": "concert", "filters": filters})
        assert resp["statusCode"] == 200


class TestSearchPageSizeIsValidated:
    @pytest.mark.parametrize(
        "page_size",
        [
            pytest.param("abc", id="non-numeric"),
            pytest.param([10], id="list"),
            pytest.param(0, id="zero"),
            pytest.param(-5, id="negative"),
            pytest.param(101, id="above-ceiling"),
        ],
    )
    def test_it_is_a_400(self, wired, page_size):
        assert _post({"q": "c", "pageSize": page_size})["statusCode"] == 400

    @pytest.mark.parametrize("page_size", [None, "", 1, 24, 100])
    def test_a_valid_page_size_succeeds(self, wired, page_size):
        assert _post({"q": "c", "pageSize": page_size})["statusCode"] == 200


class TestSuggestionsLimitIsValidated:
    @pytest.mark.parametrize(
        "limit",
        [
            pytest.param("abc", id="non-numeric"),
            pytest.param([10], id="list"),
            pytest.param(0, id="zero"),
            # The `min(..., 50)` form let this through as a negative OpenSearch size.
            pytest.param(-5, id="negative"),
            pytest.param(51, id="above-ceiling"),
        ],
    )
    def test_it_is_a_400(self, wired, limit):
        resp = _post({"fieldId": TAGS, "limit": limit}, path="/search/suggestions")
        assert resp["statusCode"] == 400

    @pytest.mark.parametrize("limit", [None, "", 1, 20, 50])
    def test_a_valid_limit_reaches_the_gateway(self, wired, limit):
        _store, gateway = wired
        resp = _post({"fieldId": TAGS, "limit": limit}, path="/search/suggestions")
        assert resp["statusCode"] == 200
        passed = gateway.suggest_values.call_args.kwargs["limit"]
        assert passed == (20 if limit in (None, "") else limit)
        assert 1 <= passed <= 50
