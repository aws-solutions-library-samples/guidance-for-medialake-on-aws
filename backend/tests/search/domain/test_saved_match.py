"""Saved match identity, record and percolator document."""

from __future__ import annotations

import pytest
from domain.rule_document import RuleTarget, validate_rule_document
from domain.saved_match import (
    SavedMatchRecord,
    canonical_rule,
    parse_owner_ref,
    percolator_document,
    registration_hash,
    saved_match_id,
)
from infra.rule_catalog import rule_catalog

from shared_utilities.exceptions import ValidationError

_T = "tnt_0000000000000001"
_RULE = {
    "schemaVersion": 1,
    "target": "asset",
    "match": {"field": "asset_type", "op": "in", "value": ["video"]},
}


@pytest.mark.parametrize(
    "ref",
    ["collection:c1:rule:r1", "collection:3f9c-2a_71:rule:Rule-9"],
)
def test_a_well_formed_owner_ref_parses(ref):
    assert parse_owner_ref(ref) == (ref.split(":")[1], ref.split(":")[3])


@pytest.mark.parametrize(
    "ref",
    [
        "",
        "collection:c1",
        "collection:c1:rule:",
        "rule:r1:collection:c1",
        "collection:a:b:rule:r",
        "collection:c1:rule:r1:x",
        "collection::rule:r1",
        "collection:c 1:rule:r1",
        "collection:c1:rule:r/1",
    ],
)
def test_a_malformed_owner_ref_is_a_validation_error(ref):
    with pytest.raises(ValidationError):
        parse_owner_ref(ref)


def test_the_id_is_stable_and_per_tenant():
    ref = "collection:c1:rule:r1"
    assert saved_match_id(_T, ref) == saved_match_id(_T, ref)
    assert saved_match_id(_T, ref) != saved_match_id("tnt_0000000000000002", ref)
    assert saved_match_id(_T, ref) != saved_match_id(_T, "collection:c1:rule:r2")
    assert saved_match_id(_T, ref).startswith("sm_")


def test_canonical_rule_ignores_key_order():
    assert canonical_rule({"a": 1, "b": 2}) == canonical_rule({"b": 2, "a": 1})


def test_the_percolator_document_filters_on_the_target_and_carries_the_tenant():
    rule = canonical_rule(_RULE)
    record = SavedMatchRecord(_T, "collection:c1:rule:r1", "sm_x", "asset", 3, rule)
    document = validate_rule_document(_RULE, rule_catalog(RuleTarget.ASSET))
    doc = percolator_document(record, document, "2026-01-01T00:00:00.000Z", "sig")
    assert doc["query"]["bool"]["filter"][0] == {"term": {"document_kind": "asset"}}
    assert doc["query"]["bool"]["filter"][1] == {"term": {"asset_type": "video"}}
    assert doc["tenant_id"] == _T
    assert doc["saved_match_version"] == 3
    assert doc["owner_ref"] == "collection:c1:rule:r1"
    assert doc["registration_hash"] == registration_hash(doc["query"], "sig")


def test_the_hash_changes_with_the_query_and_with_the_mapping():
    base = registration_hash({"term": {"a": 1}}, "sig")
    assert base == registration_hash({"term": {"a": 1}}, "sig")
    assert base != registration_hash({"term": {"a": 2}}, "sig")
    assert base != registration_hash({"term": {"a": 1}}, "sig2")


def test_a_rule_naming_removed_fields_is_classified_field_removed():
    from domain.rule_document import RuleViolation, ViolationCode
    from domain.saved_match import classify_failure

    violations = [
        RuleViolation(ViolationCode.UNKNOWN_FIELD, "$.a", "m", "media_type"),
        RuleViolation(ViolationCode.UNKNOWN_FIELD, "$.b", "m", "media_format"),
        RuleViolation(ViolationCode.UNKNOWN_FIELD, "$.c", "m", "media_type"),
    ]
    assert classify_failure(violations) == ("FIELD_REMOVED", ("media_format", "media_type"))


def test_any_other_violation_is_classified_rule_invalid():
    from domain.rule_document import RuleViolation, ViolationCode
    from domain.saved_match import classify_failure

    assert classify_failure([RuleViolation(ViolationCode.INVALID_VALUE, "$", "m")]) == (
        "RULE_INVALID",
        (),
    )
