"""Rerank at the route — the acceptance criteria, walked end to end.

Every test here is one of the six criteria or the reasoning that produced them:

1. rerank changes ORDER and not the row set, the counts, or the facets;
2. a model failure degrades and returns fused order — never a 5xx;
3. under a field sort, `applied: false` with a stated reason;
4. the position deltas reconcile with the returned order;
6. enabling it on a profile requires no deploy — the flip is the whole test that
   profile-level placement was right.

Criterion 5 (p95 latency at depth 100) is a load measurement, not a unit test, and is
recorded in the plan as such rather than faked here with a stopwatch around a mock.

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
    RerankSettings,
    SearchChannel,
    SearchProfile,
    SortBinding,
)
from domain.rerank import RerankSkipReason
from infra.rerank_gateway import RerankScores

TITLE = "fld-system-asset-title"
TAGS = "fld-system-asset-tags"
_ROUTE = "routes.content_search"
_MODEL = "mdl-rerank-1"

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


def _bindings(projection: str = "segment") -> BindingProjection:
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
                operation_fields={Operation.KEYWORD: "title", Operation.SORT: "title.keyword"},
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
    """ONE lexical channel, so the numbers are facts about the pipeline not the stub."""
    base = {
        "profile_id": "sp-content",
        "tenant_id": "tnt_0000000000000001",
        "name": "Content",
        "status": ProfileStatus.PUBLISHED,
        "revision": 3,
        "targets": ("segments",),
        "channels": (
            SearchChannel(
                channel_id="segments",
                projection="segment",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=1.0),),
            ),
        ),
        "facets": (FacetBinding(field_id=TAGS),),
        "sorts": (SortBinding(field_id=TITLE),),
        # Every asset distinct, so the diversity cap never fires and the ordering under test
        # is the rerank's alone.
        "max_rows_per_asset": 50,
    }
    base.update(kw)
    return SearchProfile(**base)


def _reranking(**kw) -> SearchProfile:
    settings = {"enabled": True, "model_ref": _MODEL, "depth": 10}
    settings.update(kw.pop("rerank", {}))
    return _profile(rerank=RerankSettings(**settings), **kw)


def _segment(index: int) -> dict:
    return {
        "document_kind": "segment",
        "asset_id": f"a{index}",
        "segment_id": f"s{index}",
        "namespace": "audio.transcript",
        "label": f"line {index}",
        "start_ms": index * 1000,
        "end_ms": index * 1000 + 900,
        "score": 10.0 - index,
        "doc_id": f"tnt_0000000000000001:a{index}:s{index}",
    }


_COUNTS = {"byDocumentKind": {"segment": 500}, "assets": 300, "matchedDocuments": 500}
_staged: list = [None]


def _result(count: int) -> dict:
    return {
        "items": [_segment(i) for i in range(count)],
        "sort_values": [[10.0 - i, f"d{i}"] for i in range(count)],
        "next_cursor": None,
        "total": _COUNTS["matchedDocuments"],
        "facets": {TAGS: {"control": "multiselect", "buckets": [{"value": "news", "count": 4}]}},
        "counts": dict(_COUNTS),
    }


@pytest.fixture
def wired():
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.result_set_store") as result_store,
        patch(f"{_ROUTE}.rerank_gateway") as rerank,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.side_effect = lambda _t, projection: _bindings(projection)
        _staged[0] = _result(5)
        stub_channel_fanout(gateway, lambda: _staged[0], store=result_store)
        # Reversing scores: the last fused row becomes the first reranked one, so any test
        # that fails to reorder is visibly wrong rather than coincidentally right.
        rerank.score_documents.side_effect = lambda **kw: RerankScores(
            ok=True,
            scores={index: float(index) for index, _text in kw["documents"]},
            elapsed_ms=42,
        )
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway, rerank, result_store


def _post(body: dict):
    from handler import app

    return app.resolve(_api_event(body), None)


def _data(body: dict) -> dict:
    return json.loads(_post(body)["body"])["data"]


def _ids(items) -> list[str]:
    return [i["segmentId"] for i in items]


class TestRerankIsOffUnlessTheProfileEnablesIt:
    def test_the_shipped_default_does_not_call_the_model(self, wired):
        """Criterion 6's other half. Nothing about a deployment turns this on."""
        _store, _gateway, rerank, _rs = wired
        _data({"q": "dividend"})
        assert rerank.score_documents.call_count == 0

    def test_the_plan_says_it_was_not_requested(self, wired):
        plan = _data({"q": "dividend"})["searchPlan"]
        assert plan["rerank"] == {
            "requested": False,
            "applied": False,
            "reason": RerankSkipReason.NOT_ENABLED,
        }

    def test_a_disabled_profile_reports_no_degradation(self, wired):
        """A profile running the shipped defaults is not degraded. Reporting it as one would
        put a permanent warning on every search a tenant ever runs."""
        plan = _data({"q": "dividend"})["searchPlan"]
        assert not [d for d in plan["degradations"] if d["feature"] == "rerank"]

    def test_enabling_it_is_a_profile_edit_and_nothing_else(self, wired):
        """Criterion 6. The same deployment, the same code path, one field on the profile —
        which is the whole test that profile-level placement was correct."""
        store, _gateway, rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]
        _data({"q": "dividend"})
        assert rerank.score_documents.call_count == 1


class TestRerankChangesOrderAndNothingElse:
    def test_the_order_changes(self, wired):
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]
        assert _ids(_data({"q": "dividend", "pageSize": 5})["items"]) == [
            "s4",
            "s3",
            "s2",
            "s1",
            "s0",
        ]

    def test_the_row_set_is_unchanged(self, wired):
        """Criterion 1. Rerank sits after every stage that decides membership precisely so
        that it cannot disturb any of them."""
        store, _gateway, _rerank, _rs = wired
        fused = _ids(_data({"q": "dividend", "pageSize": 5})["items"])

        store.list_profiles.return_value = [_reranking()]
        _staged[0] = _result(5)
        reranked = _ids(_data({"q": "dividend", "pageSize": 5})["items"])

        assert sorted(reranked) == sorted(fused)

    def test_the_counts_are_unchanged(self, wired):
        store, _gateway, _rerank, _rs = wired
        fused = _data({"q": "dividend"})["counts"]

        store.list_profiles.return_value = [_reranking()]
        _staged[0] = _result(5)
        assert _data({"q": "dividend"})["counts"] == fused

    def test_the_facets_are_unchanged(self, wired):
        """They come from the channels' own aggregations over the whole filtered set, so no
        reordering of rows can touch them."""
        store, _gateway, _rerank, _rs = wired
        fused = _data({"q": "dividend"})["facets"]

        store.list_profiles.return_value = [_reranking()]
        _staged[0] = _result(5)
        assert _data({"q": "dividend"})["facets"] == fused


class TestTheStageIsReportedAsAStage:
    def test_the_plan_names_the_model_the_depth_and_the_reach(self, wired):
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]

        rerank = _data({"q": "dividend"})["searchPlan"]["rerank"]

        assert rerank["requested"] is True
        assert rerank["applied"] is True
        assert rerank["model"] == _MODEL
        assert rerank["depth"] == 5
        assert rerank["rerankedThrough"] == 5

    def test_the_position_deltas_reconcile_with_the_returned_order(self, wired):
        """Criterion 4. A cross-encoder score does not decompose into field boosts, so the
        move IS the explanation — and a move that does not match the page is a fiction in the
        shape of one."""
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]

        data = _data({"q": "dividend", "pageSize": 5})
        landed = {row: position + 1 for position, row in enumerate(_ids(data["items"]))}
        deltas = data["searchPlan"]["rerank"]["positionDeltas"]

        assert deltas
        for delta in deltas:
            segment_id = delta["id"].rsplit(":", 1)[-1]
            assert landed[segment_id] == delta["to"]

    def test_the_elapsed_time_is_reported(self, wired):
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]
        assert _data({"q": "dividend"})["searchPlan"]["rerank"]["elapsedMs"] == 42


class TestOnlyTheDepthIsReranked:
    def test_rows_past_the_depth_keep_their_fused_places(self, wired):
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking(rerank={"depth": 3})]
        _staged[0] = _result(6)

        items = _ids(_data({"q": "dividend", "pageSize": 10})["items"])

        assert items[:3] == ["s2", "s1", "s0"]
        assert items[3:] == ["s3", "s4", "s5"]

    def test_the_model_is_only_sent_the_window(self, wired):
        """Reranking rows the page will never reach spends model budget scoring text nobody
        sees."""
        store, _gateway, rerank, _rs = wired
        store.list_profiles.return_value = [_reranking(rerank={"depth": 3})]
        _staged[0] = _result(6)

        _data({"q": "dividend"})

        assert len(rerank.score_documents.call_args.kwargs["documents"]) == 3

    def test_the_reach_is_the_window_not_the_configured_depth(self, wired):
        """A set shorter than the depth is reranked to its end. Reporting 100 would claim rows
        that do not exist were considered."""
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking(rerank={"depth": 100})]
        _staged[0] = _result(4)

        plan = _data({"q": "dividend"})["searchPlan"]["rerank"]
        assert plan["rerankedThrough"] == 4


class TestAFailureDegradesAndNeverFails:
    @pytest.mark.parametrize(
        "reason",
        [RerankSkipReason.TIMED_OUT, RerankSkipReason.MODEL_ERROR],
    )
    def test_a_failure_returns_200_with_the_fused_order(self, wired, reason):
        """Criterion 2. The fused order is already a good answer, so there is no rerank failure
        worth trading a result for."""
        store, _gateway, rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]
        rerank.score_documents.side_effect = None
        rerank.score_documents.return_value = RerankScores(ok=False, reason=reason, detail="d")

        response = _post({"q": "dividend", "pageSize": 5})

        assert response["statusCode"] == 200
        assert _ids(json.loads(response["body"])["data"]["items"]) == [
            "s0",
            "s1",
            "s2",
            "s3",
            "s4",
        ]

    def test_a_failure_is_a_user_visible_degradation_naming_the_reason(self, wired):
        """Silence would leave "why do these results look different today" unanswerable — the
        rows are correct either way, which is exactly why it is a degradation and not an
        error."""
        store, _gateway, rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]
        rerank.score_documents.side_effect = None
        rerank.score_documents.return_value = RerankScores(
            ok=False, reason=RerankSkipReason.TIMED_OUT, detail="over budget"
        )

        plan = _data({"q": "dividend"})["searchPlan"]

        named = [d for d in plan["degradations"] if d["reason"] == RerankSkipReason.TIMED_OUT]
        assert named and named[0]["userVisible"] is True
        assert named[0]["kind"] == "rerankUnavailable"
        assert plan["rerank"]["applied"] is False
        assert plan["rerank"]["requested"] is True

    def test_an_empty_query_skips_the_model_entirely(self, wired):
        """A cross-encoder scores `(query, document)` relevance. With no query there is no
        relevance to score, and the model would order a browse listing by similarity to the
        empty string."""
        store, _gateway, rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]

        data = _data({"q": ""})

        assert rerank.score_documents.call_count == 0
        assert data["searchPlan"]["rerank"]["reason"] == RerankSkipReason.NO_RENDERABLE_ROWS


class TestRerankIsSkippedUnderAFieldSort:
    def test_it_does_not_run_and_says_so(self, wired):
        """Criterion 3. The user gave an explicit order, so reordering by model score would
        override the instruction they typed — and would read as the sort being broken rather
        than overridden."""
        store, _gateway, rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]

        data = _data({"q": "dividend", "sort": TITLE})

        assert rerank.score_documents.call_count == 0
        assert data["searchPlan"]["rerank"] == {
            "requested": True,
            "applied": False,
            "reason": RerankSkipReason.NOT_RELEVANCE_SORT,
        }

    def test_a_profile_with_the_stage_on_is_told_the_skip_happened(self, wired):
        store, _gateway, _rerank, _rs = wired
        store.list_profiles.return_value = [_reranking()]

        plan = _data({"q": "dividend", "sort": TITLE})["searchPlan"]

        named = [
            d for d in plan["degradations"] if d["reason"] == RerankSkipReason.NOT_RELEVANCE_SORT
        ]
        assert named and named[0]["userVisible"] is True

    def test_a_profile_without_the_stage_is_not_warned_about_it(self, wired):
        """A tenant who never enabled reranking must not be told a field sort skipped it."""
        plan = _data({"q": "dividend", "sort": TITLE})["searchPlan"]
        assert plan["rerank"]["requested"] is False
        assert not [d for d in plan["degradations"] if d["feature"] == "rerank"]


class TestACachedPageReportsTheRerankThatProducedIt:
    def test_page_two_describes_the_same_stage_as_page_one(self, wired):
        """The stage summary travels WITH the ordering. A later page must describe the pipeline
        that produced the rows it is showing, not the one a fresh run would produce now."""
        from shared_utilities import encode_cursor

        store, _gateway, rerank, result_store = wired
        store.list_profiles.return_value = [_reranking(rerank={"depth": 10})]
        _staged[0] = _result(6)

        first = _data({"q": "dividend", "pageSize": 3})["searchPlan"]["rerank"]
        result_store.load.return_value = result_store.save.call_args.args[0]
        rerank.score_documents.reset_mock()

        second = _data({"q": "dividend", "pageSize": 3, "cursor": encode_cursor({"offset": 3})})

        assert second["searchPlan"]["rerank"] == first
        # And the model is NOT called again: the ordering already exists.
        assert rerank.score_documents.call_count == 0

    def test_the_cached_rows_are_in_the_reranked_order(self, wired):
        from shared_utilities import encode_cursor

        store, _gateway, _rerank, result_store = wired
        store.list_profiles.return_value = [_reranking(rerank={"depth": 10})]
        _staged[0] = _result(6)

        _data({"q": "dividend", "pageSize": 3})
        result_store.load.return_value = result_store.save.call_args.args[0]

        second = _data({"q": "dividend", "pageSize": 3, "cursor": encode_cursor({"offset": 3})})

        # Scores reverse the order, so rows 3..5 of the reranked set are the fused head.
        assert _ids(second["items"]) == ["s2", "s1", "s0"]


# ---------------------------------------------------------------------------
# Malformed request shapes are the CALLER's error, never a 500
# ---------------------------------------------------------------------------


class TestSortIsParsedAsValidation:
    """`sort` is a field id — a plain string.

    A sort control naturally suggests the object shape
    ``{"fieldId": ..., "direction": ...}``, and passing it used to reach
    ``sort_key not in INTRINSIC_SORT_KEYS`` as a dict and raise ``TypeError: unhashable
    type: 'dict'``, which surfaces as a 500. Found by an end-to-end request against a
    real deployment. `pageSize` already had this guard and documented exactly why; `sort`
    did not.
    """

    def test_a_dict_is_refused_by_name_and_type(self):
        from api.routes.content_search import _required_str

        from shared_utilities.exceptions import ValidationError

        with pytest.raises(ValidationError) as exc:
            _required_str({"fieldId": "asset.createdAt"}, name="sort", default="relevance")
        assert "sort" in str(exc.value)
        assert "dict" in str(exc.value)

    def test_absent_and_empty_take_the_default(self):
        from api.routes.content_search import _required_str

        assert _required_str(None, name="sort", default="relevance") == "relevance"
        assert _required_str("", name="sort", default="relevance") == "relevance"

    def test_a_string_passes_through_unchanged(self):
        from api.routes.content_search import _required_str

        assert (
            _required_str("asset.createdAt", name="sort", default="relevance") == "asset.createdAt"
        )

    def test_it_never_coerces_with_str(self):
        """`str({...})` would yield a field id nothing binds, turning a clear 400 into a
        silent empty page — the failure mode this whole refactor keeps refusing."""
        from api.routes.content_search import _required_str

        from shared_utilities.exceptions import ValidationError

        for bad in ({"a": 1}, ["asset.createdAt"], 42, True):
            with pytest.raises(ValidationError):
                _required_str(bad, name="sort", default="relevance")
