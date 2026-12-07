"""``POST /search`` reads exactly one filter shape, and every first-party caller sends it.

The shape::

    {"values": {fieldId: [...]}, "ranges": {fieldId: {"gte", "lte"}},
     "presence": {fieldId: "exists" | "missing"}}

Callers: the frontend (``buildContentSearchBody`` in
``frontend/src/features/search/api/index.ts``) and the interface agent, whose tool surface
AgentCore parses **straight from** ``extensions/agents/interface-agent/gateway/
medialake-openapi.json`` with no transform layer. A flat ``{fieldId: [...]}`` alias existed
for the agent; it was refused by name once the spec moved to this shape, because the flat
names the spec taught (``assetType``) were never the profile's field ids
(``asset.assetType``) — accepted, then degraded to ``fieldNotExposedByProfile``, then
answered with unfiltered rows.

The gates below read the spec file rather than restating its property names, so a future
edit to the spec's ``filters`` block is checked against the splitter AND the seeded
profile's field ids instead of drifting past either.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest
from routes.content_search import _split_filters

from shared_utilities.exceptions import ValidationError

_REPO = Path(__file__).resolve().parents[5]
_SPEC = _REPO / "extensions/agents/interface-agent/gateway/medialake-openapi.json"
_SEED = _REPO / "infra/custom_resources/seed_search_profile/handler.py"


def _spec_filters() -> dict:
    doc = json.loads(_SPEC.read_text(encoding="utf-8"))
    schema = doc["paths"]["/search"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    return schema["properties"]["filters"]


def _seeded_facet_field_ids() -> set[str]:
    """Field ids the seeded profile exposes as facets — what an example must name to filter."""
    spec = importlib.util.spec_from_file_location("_seed_profile_for_spec_gate", _SEED)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    facets = module._profile_item("t-spec-gate")["facets"]
    return {f.get("field_id") or f.get("fieldId") for f in facets}


class TestTheSpecAndTheRouteAgree:
    def test_the_spec_declares_exactly_the_canonical_members(self) -> None:
        filters = _spec_filters()
        assert sorted(filters["properties"]) == ["entities", "presence", "ranges", "values"]
        # Closed: anything else is a 400, and the spec must say so rather than invite it.
        assert filters.get("additionalProperties") is False

    def test_the_spec_example_body_survives_the_split(self) -> None:
        field_ids = sorted(_spec_filters()["properties"]["values"]["properties"])
        assert len(field_ids) >= 3, "guard the parse: no examples would make this vacuous"
        body = {"values": {fid: ["x"] for fid in field_ids}}
        values, ranges, presence = _split_filters(body)
        assert values == body["values"]
        assert ranges == {} and presence == {}

    def test_every_example_field_id_is_one_the_seeded_profile_exposes(self) -> None:
        """The defect the flat spec had: example names that filter nothing.

        An agent copies the spec's examples. If they are not field ids the default profile
        exposes, every filter it sends degrades to ``fieldNotExposedByProfile`` and the agent
        reports unfiltered rows as a filtered answer.
        """
        advertised = set(_spec_filters()["properties"]["values"]["properties"])
        unknown = sorted(advertised - _seeded_facet_field_ids())
        assert not unknown, f"the Gateway spec advertises filter ids the profile lacks: {unknown}"


class TestTheCanonicalShape:
    def test_values_ranges_and_presence_pass_through(self) -> None:
        assert _split_filters(
            {
                "values": {"asset.format": ["mp4"]},
                "ranges": {"duration": {"gte": "10"}},
                "presence": {"tags": "missing"},
            }
        ) == ({"asset.format": ["mp4"]}, {"duration": {"gte": "10"}}, {"tags": "missing"})

    def test_every_member_may_be_absent(self) -> None:
        assert _split_filters({"values": {"f": ["a"]}}) == ({"f": ["a"]}, {}, {})
        assert _split_filters({"ranges": {"d": {"lte": "9"}}}) == ({}, {"d": {"lte": "9"}}, {})
        assert _split_filters({"presence": {"t": "missing"}}) == ({}, {}, {"t": "missing"})

    def test_an_empty_filters_object_yields_nothing(self) -> None:
        assert _split_filters({}) == ({}, {}, {})

    @pytest.mark.parametrize("member", ["values", "ranges", "presence"])
    def test_a_malformed_member_raises(self, member: str) -> None:
        with pytest.raises(ValidationError):
            _split_filters({member: [{"a": 1}]})


class TestTheFlatShapeIsRefused:
    """A 400 naming the allowed keys — never a reinterpretation the caller cannot see."""

    @pytest.mark.parametrize(
        "body",
        [
            {"assetType": ["video"]},
            {"format": "mp4"},
            {"duration": {"gte": "10"}},
            {"tags": {"presence": "missing"}},
            # Mixed: a canonical member does not license a flat key beside it.
            {"values": {"asset.format": ["mp4"]}, "assetType": ["video"]},
        ],
    )
    def test_any_key_outside_the_three_members_is_a_400(self, body: dict) -> None:
        with pytest.raises(ValidationError) as excinfo:
            _split_filters(body)
        message = str(excinfo.value)
        assert "values" in message and "ranges" in message and "presence" in message


class TestUnboundFieldsAreNotRejectedHere:
    """Field validation stays in ``_facet_filters``, which names both causes.

    ``fieldNotExposedByProfile`` is fixed by editing the profile and
    ``projectionBindingMissing`` by activating a revision; re-checking in the splitter
    would collapse that distinction.
    """

    def test_an_unknown_field_id_is_passed_through_for_the_compiler_to_report(self) -> None:
        values, _r, _p = _split_filters({"values": {"totallyMadeUpField": ["x"]}})
        assert values == {"totallyMadeUpField": ["x"]}


class TestPresenceModeValidation:
    """An unknown mode is a **400**, unlike an unknown field id.

    A field id is a per-tenant question only binding resolution can answer, so it is a
    degradation. The operator vocabulary is fixed by this contract, so the caller can fix it.
    """

    @pytest.mark.parametrize("mode", ["EXISTS", "present", "true", True, None, 1, ""])
    def test_an_unknown_mode_is_rejected(self, mode) -> None:
        from routes.content_search import _validate_presence_modes

        with pytest.raises(ValidationError):
            _validate_presence_modes({"tags": mode})

    @pytest.mark.parametrize("mode", ["exists", "missing"])
    def test_the_two_supported_modes_pass(self, mode) -> None:
        from routes.content_search import _validate_presence_modes

        _validate_presence_modes({"tags": mode})

    def test_the_message_names_the_field_and_the_allowed_values(self) -> None:
        from routes.content_search import _validate_presence_modes

        with pytest.raises(ValidationError) as excinfo:
            _validate_presence_modes({"tags": "nope"})
        message = str(excinfo.value)
        assert "tags" in message
        assert "exists" in message and "missing" in message
