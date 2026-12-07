"""Entity search filters live and final interviews.

The entity index carries ``analysis_status`` as its own keyword (``live`` while an
interview from a live source is still analysed, ``final`` after). The default profile
exposes ``entity.analysisStatus`` as a facet so a reader's selection is applied rather
than reported as ``fieldNotExposedByProfile``. The selection is a positive ``terms``
clause: an interview that is live is returned under ``live`` and absent under ``final``,
and an entity without the field is only excluded once the reader picks a value.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from domain.field_binding import BindingProjection, FieldBinding, Operation
from domain.grammar import parse
from domain.profile import (
    ChannelKind,
    FacetBinding,
    KeywordFieldBinding,
    SearchChannel,
    SearchProfile,
)
from domain.query_builder import build_query

ANALYSIS_STATUS = "entity.analysisStatus"
NAME = "entity.name"

_DOCS = [
    {"entity_id": "e-live", "entity_type_id": "interview", "analysis_status": "live"},
    {"entity_id": "e-final", "entity_type_id": "interview", "analysis_status": "final"},
    {"entity_id": "e-person", "entity_type_id": "person"},
]


def _bindings() -> BindingProjection:
    return BindingProjection(
        projection="entity",
        revision=3,
        manifest_hash="h1",
        bindings={
            NAME: FieldBinding(
                field_id=NAME,
                projection="entity",
                projection_revision=3,
                mapping_type="text",
                operation_fields={Operation.KEYWORD: "name"},
            ),
            ANALYSIS_STATUS: FieldBinding(
                field_id=ANALYSIS_STATUS,
                projection="entity",
                projection_revision=3,
                mapping_type="keyword",
                operation_fields={
                    Operation.FACET: "analysis_status",
                    Operation.FILTER: "analysis_status",
                },
            ),
        },
    )


def _profile() -> SearchProfile:
    return SearchProfile(
        profile_id="sp-1",
        tenant_id="t-1",
        name="Content",
        channels=(
            SearchChannel(
                channel_id="entities",
                projection="entity",
                kind=ChannelKind.LEXICAL,
                keyword_fields=(KeywordFieldBinding(field_id=NAME, boost=3.0),),
            ),
        ),
        facets=(FacetBinding(field_id=ANALYSIS_STATUS),),
    )


def _status_clauses(selection: list[str]) -> list[dict[str, Any]]:
    built = build_query(
        tenant_id="t-1",
        parsed=parse(""),
        profile=_profile(),
        bindings=_bindings(),
        facet_selections={ANALYSIS_STATUS: selection},
    )
    assert not [d for d in built.plan.degradations if d.field_id == ANALYSIS_STATUS], (
        built.plan.degradations
    )
    return [
        clause
        for clause in built.body["query"]["bool"]["filter"]
        if "analysis_status" in str(clause)
    ]


def _matches(doc: dict[str, Any], clause: dict[str, Any]) -> bool:
    """Evaluate the clause shapes the builder emits for a keyword selection.

    ``terms`` for exact values, a case-insensitive ``term`` for one cased string, and a
    ``bool.should`` of those for several.
    """
    value = doc.get("analysis_status")
    if "terms" in clause:
        return value in clause["terms"]["analysis_status"]
    if "term" in clause:
        wanted = clause["term"]["analysis_status"]
        return isinstance(value, str) and value.lower() == str(wanted["value"]).lower()
    if "bool" in clause:
        return any(_matches(doc, inner) for inner in clause["bool"]["should"])
    raise AssertionError(f"unexpected clause shape for a keyword selection: {clause}")


def _selected(selection: list[str]) -> set[str]:
    clauses = _status_clauses(selection)
    assert clauses, "the selection must compile into a filter clause"
    return {d["entity_id"] for d in _DOCS if all(_matches(d, c) for c in clauses)}


def test_a_live_interview_is_returned_by_the_live_filter():
    assert _selected(["live"]) == {"e-live"}


def test_a_live_interview_is_absent_under_final():
    assert _selected(["final"]) == {"e-final"}


_ENTITIES_BASELINE = (
    Path(__file__).resolve().parents[4] / "contracts" / "indexes" / "entities.baseline.json"
)


def test_the_entity_index_maps_the_field_as_a_keyword():
    baseline = json.loads(_ENTITIES_BASELINE.read_text(encoding="utf-8"))
    entity = baseline["kinds"]["entity"]["mappings"]["properties"]
    assert entity["analysis_status"] == {"type": "keyword"}
