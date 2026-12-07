"""The per-tenant content-index baselines (``contracts/indexes/``, design 7.9).

Each ``{family}.baseline.json`` must match ``mapping.schema.json`` and fit the family's
``BASELINE_RESERVE``: the fields a baseline maps are charged against
``index.mapping.total_fields.limit`` before any block field, so a baseline that outgrows
its reserve eats the tenant's field budget that Schema promises at publish (``SCHEMA-067``).
"""

from __future__ import annotations

import importlib.util
import json
from collections.abc import Mapping
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from conftest import CONTRACTS_DIR

INDEXES_DIR = CONTRACTS_DIR / "indexes"
_CONSTANTS = CONTRACTS_DIR.parent / "infra" / "constants" / "_services" / "content_index.py"
FAMILIES = ("assets", "entities", "vectors")


def _content_index_constants() -> Any:
    # Loaded by path: the module has no imports, and the infra package needs CDK.
    spec = importlib.util.spec_from_file_location("_content_index_constants", _CONSTANTS)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ContentIndex


def _load(name: str) -> Mapping[str, Any]:
    return json.loads((INDEXES_DIR / name).read_text(encoding="utf-8"))


def _count(properties: Mapping[str, Any]) -> int:
    # Mirrors shared_utilities.content_mapping.count_mapped_fields: a leaf, each
    # multi-field and each object parent count one, as OpenSearch charges them.
    return sum(
        1 + len(value.get("fields", {})) + _count(value.get("properties", {}))
        for value in properties.values()
    )


def _union(document: Mapping[str, Any]) -> dict[str, Any]:
    # The kinds of a family share one physical index, so a shared name counts once.
    merged: dict[str, Any] = {}

    def merge(target: dict[str, Any], source: Mapping[str, Any]) -> None:
        for name, value in source.items():
            if name not in target:
                target[name] = json.loads(json.dumps(value))
            elif "properties" in value:
                merge(target[name].setdefault("properties", {}), value["properties"])

    for kind in document["kinds"].values():
        merge(merged, kind["mappings"]["properties"])
    return merged


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    Draft202012Validator.check_schema(_load("mapping.schema.json"))


@pytest.mark.parametrize("family", FAMILIES)
def test_the_baseline_matches_the_schema(family: str) -> None:
    validator = Draft202012Validator(_load("mapping.schema.json"))
    document = _load(f"{family}.baseline.json")
    errors = sorted(validator.iter_errors(document), key=lambda e: list(e.path))
    assert not errors, [f"{list(e.path)}: {e.message}" for e in errors]
    assert document["family"] == family


@pytest.mark.parametrize("family", ("assets", "entities"))
def test_the_baseline_fits_its_reserve(family: str) -> None:
    reserve = _content_index_constants().BASELINE_RESERVE[family]
    assert _count(_union(_load(f"{family}.baseline.json"))) <= reserve


def test_every_baseline_file_names_a_family() -> None:
    files = {p.name for p in INDEXES_DIR.glob("*.baseline.json")}
    assert files == {f"{family}.baseline.json" for family in FAMILIES}


def test_the_bundled_copies_are_byte_identical() -> None:
    bundled = CONTRACTS_DIR.parent / "backend" / "src" / "indexes" / "infra" / "baselines"
    for family in FAMILIES:
        name = f"{family}.baseline.json"
        assert (bundled / name).read_bytes() == (INDEXES_DIR / name).read_bytes(), name
