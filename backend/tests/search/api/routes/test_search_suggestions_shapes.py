"""``POST /search/suggestions`` — two request shapes, one route.

- **``fieldId`` given** → values for that field. What a user gets after naming the field
  (``@format:``).
- **``fieldId`` omitted** → values for every suggestible field the profile declares, grouped.
  What a user gets from typing a value first (``@mp4``), which is the completion people
  actually reach for — field ids here are opaque minted ids (``fld-system-asset-format``) that
  nobody types from memory.

The broad form is deliberately reachable by OMITTING the key rather than by a separate route
or a magic value: it is the same question at a different precision, and splitting it would let
the two answers drift.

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
FORMAT = "fld-system-asset-format"
UNBOUND = "fld-system-asset-not-provisioned"
# Bound for FACET only, never SUGGEST: the shape of a real facet the profile filters on but
# does not list in `suggest_field_ids`.
STATUS = "fld-system-asset-status"
DURATION = "fld-system-asset-duration"
_ROUTE = "routes.content_search"


def _api_event(body: dict):
    path = "/search/suggestions"
    return {
        "httpMethod": "POST",
        "path": path,
        "resource": path,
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
            "path": path,
            "resourcePath": path,
        },
        "stageVariables": None,
    }


def _bindings() -> BindingProjection:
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
                operation_fields={Operation.KEYWORD: "title"},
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
            FORMAT: FieldBinding(
                field_id=FORMAT,
                projection="asset",
                projection_revision=1,
                mapping_type="keyword",
                operation_fields={
                    Operation.FACET: "format",
                    Operation.SUGGEST: "format",
                },
                logical_name="Format",
            ),
            STATUS: FieldBinding(
                field_id=STATUS,
                projection="asset",
                projection_revision=1,
                mapping_type="keyword",
                operation_fields={Operation.FACET: "status"},
                logical_name="Status",
            ),
            DURATION: FieldBinding(
                field_id=DURATION,
                projection="asset",
                projection_revision=1,
                mapping_type="double",
                operation_fields={Operation.FACET: "duration"},
                logical_name="Duration",
            ),
        },
    )


def _profile(
    *,
    suggest: tuple[str, ...] = (TAGS, FORMAT),
    facets: tuple[FacetBinding, ...] | None = None,
) -> SearchProfile:
    return SearchProfile(
        profile_id="sp-content",
        tenant_id="tnt_0000000000000001",
        name="Content",
        status=ProfileStatus.PUBLISHED,
        revision=3,
        targets=("assets",),
        channels=(
            SearchChannel(
                channel_id="assets",
                projection="asset",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=TITLE, boost=3.0),),
            ),
        ),
        facets=(
            (FacetBinding(field_id=TAGS), FacetBinding(field_id=FORMAT))
            if facets is None
            else facets
        ),
        suggest_field_ids=suggest,
    )


@pytest.fixture
def wired():
    with (
        patch(f"{_ROUTE}.profile_store") as store,
        patch(f"{_ROUTE}.search_gateway") as gateway,
        patch(f"{_ROUTE}.get_current_context") as ctx_fn,
    ):
        store.list_profiles.return_value = [_profile()]
        store.get_default_profile_id.return_value = "sp-content"
        store.latest_binding_projection.return_value = _bindings()
        gateway.suggest_values.return_value = []
        gateway.suggest_values_across_fields.return_value = {}
        ctx = MagicMock()
        ctx.tenant_id = "tnt_0000000000000001"
        ctx.user_id = "u-1"
        ctx.has_permission.return_value = True
        ctx_fn.return_value = ctx
        yield store, gateway


def _post(body: dict):
    from handler import app

    return app.resolve(_api_event(body), None)


def _data(resp: dict) -> dict:
    return json.loads(resp["body"])["data"]


class TestTheSingleFieldFormIsUnchanged:
    def test_returns_values_for_the_named_field(self, wired):
        _store, gateway = wired
        gateway.suggest_values.return_value = ["mp4", "mov"]
        resp = _post({"fieldId": FORMAT, "prefix": "m"})
        assert resp["statusCode"] == 200
        assert _data(resp) == {"fieldId": FORMAT, "values": ["mp4", "mov"], "degradations": []}

    def test_refuses_a_field_the_profile_does_not_declare_suggestible(self, wired):
        assert _post({"fieldId": TITLE})["statusCode"] == 400

    def test_an_explicit_empty_fieldId_is_a_400_not_the_broad_form(self, wired):
        """A caller that meant every field OMITS the key. Treating `""` as the broad form
        would silently widen a request that looks narrow."""
        _store, gateway = wired
        resp = _post({"fieldId": ""})
        assert resp["statusCode"] == 400
        assert gateway.suggest_values_across_fields.call_count == 0


class TestNamingAFacetIsEnoughToEnumerateIt:
    """`suggest_field_ids` is the BROAD form's fan-out budget, not the ceiling on what a
    single named field may answer.

    Every extra entry costs another aggregation on every keystroke of a bare `@mp4`, so that
    list stays deliberately short. Naming the field is the opposite trade: one aggregation on
    one field the profile already publishes as filterable. Gating both on the short list meant
    the search bar could enumerate values for 2 of the profile's 14 multiselect facets and
    answered VALIDATION_ERROR for the other 12, so "choose a value for Format" was not
    expressible at all and the UI had to divert the user to the filter modal.
    """

    def test_a_declared_facet_is_suggestible_without_being_in_suggest_field_ids(self, wired):
        store, gateway = wired
        store.list_profiles.return_value = [_profile(suggest=(TAGS,))]
        gateway.suggest_values.return_value = ["mp4", "mov"]
        resp = _post({"fieldId": FORMAT, "prefix": "m"})
        assert resp["statusCode"] == 200
        assert _data(resp)["values"] == ["mp4", "mov"]

    def test_a_facet_bound_only_for_FACET_is_queried_on_its_facet_field(self, wired):
        """The load-bearing half: a facet the profile never declares suggestible has no
        `Operation.SUGGEST` entry, so it can only be answered by falling back to the FACET
        binding — and the PHYSICAL field from that binding is what must reach OpenSearch."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(suggest=(TAGS,), facets=(FacetBinding(field_id=STATUS),))
        ]
        gateway.suggest_values.return_value = ["ready"]
        resp = _post({"fieldId": STATUS})
        assert resp["statusCode"] == 200
        assert _data(resp)["values"] == ["ready"]
        assert gateway.suggest_values.call_args.kwargs["physical_field"] == "status"

    def test_a_range_facet_stays_unsuggestible(self, wired):
        """Its values are bounds, not a term list. A terms aggregation over a continuous field
        returns a bucket per distinct number, so "not suggestible" is the honest answer for a
        control that is two number inputs."""
        store, gateway = wired
        store.list_profiles.return_value = [
            _profile(
                suggest=(TAGS,),
                facets=(FacetBinding(field_id=DURATION, control="range"),),
            )
        ]
        assert _post({"fieldId": DURATION})["statusCode"] == 400
        assert gateway.suggest_values.call_count == 0

    def test_a_field_that_is_neither_facet_nor_suggestible_is_still_refused(self, wired):
        store, _gateway = wired
        store.list_profiles.return_value = [_profile(suggest=(TAGS,))]
        assert _post({"fieldId": TITLE})["statusCode"] == 400

    def test_widening_the_named_form_leaves_the_broad_form_narrow(self, wired):
        """The whole point of keeping the two lists separate: the fan-out must NOT pick up the
        facets, or one keystroke of a bare value becomes 14 aggregations."""
        store, gateway = wired
        store.list_profiles.return_value = [_profile(suggest=(TAGS,))]
        gateway.suggest_values_across_fields.return_value = {TAGS: ["live"]}
        _post({"prefix": "m"})
        sent = gateway.suggest_values_across_fields.call_args.kwargs["physical_fields"]
        assert set(sent) == {TAGS}


class TestTheValueFirstForm:
    def test_omitting_fieldId_aggregates_every_suggestible_field(self, wired):
        _store, gateway = wired
        gateway.suggest_values_across_fields.return_value = {FORMAT: ["mp4"], TAGS: ["live"]}
        resp = _post({"prefix": "m"})
        assert resp["statusCode"] == 200
        data = _data(resp)
        assert [f["fieldId"] for f in data["fields"]] == [TAGS, FORMAT]
        assert data["fields"][1]["values"] == ["mp4"]

    def test_makes_exactly_one_gateway_call(self, wired):
        """The reason the broad form exists at all: a call per field would put a request per
        field behind every debounce interval."""
        _store, gateway = wired
        _post({"prefix": "m"})
        assert gateway.suggest_values_across_fields.call_count == 1
        assert gateway.suggest_values.call_count == 0

    def test_passes_the_resolved_physical_fields_not_the_field_ids(self, wired):
        _store, gateway = wired
        _post({})
        kwargs = gateway.suggest_values_across_fields.call_args.kwargs
        assert kwargs["physical_fields"] == {TAGS: "tags.keyword", FORMAT: "format"}

    def test_orders_groups_by_the_profile_declaration_not_the_response(self, wired):
        """Stable groups between keystrokes: ordering by whatever came back would reshuffle
        the picker as fields drop in and out of the matches."""
        _store, gateway = wired
        # Returned in the opposite order to the profile's declaration.
        gateway.suggest_values_across_fields.return_value = {FORMAT: ["mp4"], TAGS: ["live"]}
        assert [f["fieldId"] for f in _data(_post({}))["fields"]] == [TAGS, FORMAT]

    def test_carries_the_binding_label_so_a_group_has_a_heading(self, wired):
        _store, gateway = wired
        gateway.suggest_values_across_fields.return_value = {TAGS: ["live"]}
        assert _data(_post({}))["fields"][0]["label"] == "Tags"

    def test_omits_a_field_with_no_matching_values(self, wired):
        _store, gateway = wired
        gateway.suggest_values_across_fields.return_value = {TAGS: ["live"]}
        assert [f["fieldId"] for f in _data(_post({}))["fields"]] == [TAGS]

    def test_an_unbound_declared_field_is_already_gone_by_the_time_we_query(self, wired):
        """The rule lives ONE place, upstream. `executable_view` checks every
        `suggest_field_ids` entry against `Operation.SUGGEST`, drops the failures and records
        a `fieldNotProvisioned` degradation that `GET /search/capabilities` reports — so this
        route neither sees the field nor restates the fact."""
        store, gateway = wired
        store.list_profiles.return_value = [_profile(suggest=(TAGS, UNBOUND))]
        gateway.suggest_values_across_fields.return_value = {TAGS: ["live"]}
        data = _data(_post({}))
        assert [f["fieldId"] for f in data["fields"]] == [TAGS]
        assert data["degradations"] == []
        sent = gateway.suggest_values_across_fields.call_args.kwargs["physical_fields"]
        assert UNBOUND not in sent

    def test_answers_empty_without_calling_opensearch_when_nothing_is_bound(self, wired):
        store, gateway = wired
        store.list_profiles.return_value = [_profile(suggest=(UNBOUND,))]
        assert _data(_post({}))["fields"] == []
        assert gateway.suggest_values_across_fields.call_count == 0

    def test_answers_empty_for_a_profile_that_declares_no_suggestible_field(self, wired):
        store, gateway = wired
        store.list_profiles.return_value = [_profile(suggest=())]
        assert _data(_post({}))["fields"] == []
        assert gateway.suggest_values_across_fields.call_count == 0

    @pytest.mark.parametrize("limit", [0, 51, "abc", []])
    def test_a_bad_limit_is_a_400_on_the_broad_form_too(self, wired, limit):
        assert _post({"limit": limit})["statusCode"] == 400


class TestCapabilitiesAdvertisesTheAffordance:
    """The client renders the value-first picker from the contract rather than probing for it
    and showing an empty popup when the profile declares no suggestible field."""

    def _capabilities(self):
        from handler import app

        path = "/search/capabilities"
        event = {
            "httpMethod": "GET",
            "path": path,
            "resource": path,
            "pathParameters": None,
            "queryStringParameters": {},
            "headers": {},
            "body": None,
            "isBase64Encoded": False,
            "requestContext": {
                "stage": "test",
                "requestId": "r",
                "identity": {"sourceIp": "127.0.0.1"},
                "httpMethod": "GET",
                "path": path,
                "resourcePath": path,
            },
            "stageVariables": None,
        }
        return _data(app.resolve(event, None))

    def test_true_when_the_profile_declares_suggestible_fields(self, wired):
        assert self._capabilities()["valueSuggestAvailable"] is True

    def test_false_when_it_does_not(self, wired):
        store, _gateway = wired
        store.list_profiles.return_value = [_profile(suggest=())]
        assert self._capabilities()["valueSuggestAvailable"] is False
