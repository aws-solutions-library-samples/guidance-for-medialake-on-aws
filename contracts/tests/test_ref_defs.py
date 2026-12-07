"""Conformance tests for the `ref` / `extent` / `subjectInput` shared $defs.

The reference is the one shape every surface uses for "the thing I act on" — an asset,
an entity, or an asset segment (asset + extent). This suite pins three things:

1. the $defs are well-formed draft 2020-12;
2. every golden vector's `ref` validates, and every `invalid` vector that the schema can
   express as invalid is rejected (`schemaAccepts: true` marks the semantic rules — positive
   duration, page order, box inside the rect — that only the typed parsers enforce);
3. a `subjectInput` carrying provenance and a metadata selection validates. Contracts are
   open-content, so refusing a namespace or a URI on a ref is the typed parsers' rule, not
   the schema's; those refusals are pinned in the Python and TypeScript suites.

The golden KEYS are asserted by the Python and TypeScript implementations' own suites
(`layers/shared-utilities/tests/test_refs.py`, `frontend/src/shared/types/__tests__/ref.test.ts`);
this file owns the schema half so a vector cannot be well-keyed yet ill-formed.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator, ValidationError

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
COMMON_DEFS = CONTRACTS_DIR / "events" / "common.defs.schema.json"
GOLDEN = CONTRACTS_DIR / "events" / "fixtures" / "ref-key.golden.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _validator_for(def_name: str) -> Draft202012Validator:
    defs = _load(COMMON_DEFS)
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": f"#/$defs/{def_name}",
        "$defs": defs["$defs"],
    }
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def test_common_defs_still_a_valid_draft2020_document():
    Draft202012Validator.check_schema(_load(COMMON_DEFS))


def test_new_defs_present():
    defs = _load(COMMON_DEFS)["$defs"]
    for name in (
        "rationalTime",
        "timeRange",
        "regionBox",
        "extent",
        "ref",
        "provenance",
        "metadataSelection",
        "subjectInput",
    ):
        assert name in defs, name


_GOLDEN = _load(GOLDEN)


@pytest.mark.parametrize("vector", _GOLDEN["valid"], ids=lambda v: v["name"])
def test_golden_valid_refs_conform(vector: dict):
    _validator_for("ref").validate(vector["ref"])


@pytest.mark.parametrize(
    "vector",
    [v for v in _GOLDEN["invalid"] if not v.get("schemaAccepts")],
    ids=lambda v: v["name"],
)
def test_golden_invalid_refs_are_rejected_by_schema(vector: dict):
    with pytest.raises(ValidationError):
        _validator_for("ref").validate(vector["ref"])


@pytest.mark.parametrize(
    "vector",
    [v for v in _GOLDEN["invalid"] if v.get("schemaAccepts")],
    ids=lambda v: v["name"],
)
def test_semantic_only_invalids_are_documented_as_schema_accepted(vector: dict):
    """These pass the schema on purpose; the typed parsers own the rule. Pinned so a
    future schema tightening flips the marker rather than silently changing coverage."""
    _validator_for("ref").validate(vector["ref"])


def test_subject_input_with_provenance_and_selection_conforms():
    _validator_for("subjectInput").validate(
        {
            "ref": {
                "kind": "asset_segment",
                "assetId": "ast_1",
                "extent": {
                    "kind": "time_range",
                    "timeRange": {
                        "start_time": {"value": 1200, "rate": 1000},
                        "duration": {"value": 4500, "rate": 1000},
                    },
                },
            },
            "provenance": [{"namespace": "editorial.stories", "version": 7, "rowId": "seg_3"}],
            "metadata": {
                "include": ["audio.transcript", "technical.video"],
                "versions": {"editorial.stories": 7, "audio.transcript": 4},
            },
        }
    )


def test_subject_input_is_open_content_like_every_contract():
    """Unknown keys pass the SCHEMA (must-ignore). Refusing a URI or a namespace on a
    subject is the typed parsers' job, pinned in their own suites."""
    _validator_for("subjectInput").validate(
        {"ref": {"kind": "asset", "assetId": "a"}, "x_future": "ignored"}
    )


def test_metadata_selection_all_is_the_literal_all():
    _validator_for("metadataSelection").validate({"include": "all"})
    with pytest.raises(ValidationError):
        _validator_for("metadataSelection").validate({"include": "everything"})


def test_golden_keys_are_unique_except_declared_aliases():
    """Two vectors share a key only when one declares `aliasOf` the other — the same
    instant written two ways (seconds vs milliseconds; a decimal rate vs its integer form)."""
    first_by_key: dict[str, str] = {}
    for vector in _GOLDEN["valid"]:
        key, name = vector["key"], vector["name"]
        if key in first_by_key:
            assert vector.get("aliasOf") == first_by_key[key], (name, key)
        else:
            assert "aliasOf" not in vector, name
            first_by_key[key] = name
