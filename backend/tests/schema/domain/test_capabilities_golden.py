"""The capabilities document built from blocks matches the golden for system types.

`fixtures/capabilities-system-types.golden.json` was captured while the legacy type seeder
still existed (tasks.md): what `GET /schemas/capabilities` answered for `person`,
`location`, `asset` and `collection` on a tenant with no overrides. The same document is now
built on read from the seeded catalog blocks. Consumers (the mention composer, agents, the
entity UI) read it, so a key that disappeared or changed its flags is a behaviour change for
them.

Compared on the attributes consumers read — key name, `type`, `editable`, `searchable`,
`filterable`, `sortable` — plus the type-level labels, modulo the deltas accepted when
the ontology blocks reused canonical fields. Each delta is listed below, so a NEW difference
fails here instead of being absorbed.

"""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest
from domain.capabilities import build_capabilities_document
from infra.block_capabilities import BlockCapabilitiesPort
from infra.record_repository import RecordRepository
from workers.seed_catalog.handler import seed

from tests.schema.workers.test_seed_catalog import _FakeDynamo, _FakeTable

_GOLDEN = json.loads(
    (
        Path(__file__).resolve().parents[1] / "fixtures" / "capabilities-system-types.golden.json"
    ).read_text(encoding="utf-8")
)

_COMPARED = ("type", "editable", "searchable", "filterable", "sortable")

#: (type, key, attribute) -> (golden, now). The accepted deltas: the blocks reuse the
#: canonical `description` (a `text` field) and `role` (a free `string`, searchable and not
#: faceted) instead of the legacy seeder's own declarations.
_ACCEPTED_DELTAS: dict[tuple[str, str, str], tuple[object, object]] = {
    ("person", "description", "type"): ("string", "text"),
    ("location", "description", "type"): ("string", "text"),
    ("person", "role", "type"): ("enum", "string"),
    ("person", "role", "searchable"): (False, True),
    ("person", "role", "filterable"): (True, False),
}


@pytest.fixture(scope="module")
def document() -> dict:
    repository = RecordRepository(table_name="fake", dynamodb_resource=_FakeDynamo(_FakeTable()))
    with patch("workers.seed_catalog.handler.record_event"):
        seed(repository)
    return build_capabilities_document("tenant-golden", BlockCapabilitiesPort(repository))


#: Families the golden predates. `representation` lists the fields of the seeded
#: representation-scope blocks (the embedded facets), which the legacy seeder never had.
#: The three production-model entity types were added to the seeded set afterwards.
_NEW_FAMILIES = {"representation", "narrative-location", "character", "production-location"}


def test_the_same_families_are_listed(document):
    assert set(document["resolvableTypes"]) == set(_GOLDEN["resolvableTypes"]) | _NEW_FAMILIES
    assert document["grammar"] == _GOLDEN["grammar"]


@pytest.mark.parametrize("type_name", ["person", "location"])
def test_an_entity_type_keeps_its_labels(document, type_name):
    golden = _GOLDEN["resolvableTypes"][type_name]
    now = document["resolvableTypes"][type_name]
    for attribute in (
        "kind",
        "displayName",
        "pluralDisplayName",
        "displayField",
        "defaultKeyPolicy",
        "resolver",
    ):
        assert now.get(attribute) == golden.get(attribute), attribute
    assert "deprecated" not in now


@pytest.mark.parametrize("type_name", ["person", "location"])
def test_an_entity_type_keeps_every_key(document, type_name):
    golden = _GOLDEN["resolvableTypes"][type_name]["keys"]
    now = document["resolvableTypes"][type_name]["keys"]
    assert set(now) == set(golden)


@pytest.mark.parametrize("type_name", ["person", "location"])
def test_an_entity_type_keeps_its_capability_flags(document, type_name):
    golden = _GOLDEN["resolvableTypes"][type_name]["keys"]
    now = document["resolvableTypes"][type_name]["keys"]
    unexplained = []
    for key in sorted(golden):
        for attribute in _COMPARED:
            before, after = golden[key].get(attribute), now[key].get(attribute)
            if before == after:
                continue
            if _ACCEPTED_DELTAS.get((type_name, key, attribute)) == (before, after):
                continue
            unexplained.append(f"{type_name}.{key}.{attribute}: {before!r} -> {after!r}")
    assert not unexplained, unexplained


def test_every_accepted_delta_is_still_a_delta(document):
    """A delta that no longer differs is stale documentation; remove it."""
    for (type_name, key, attribute), (before, after) in _ACCEPTED_DELTAS.items():
        assert _GOLDEN["resolvableTypes"][type_name]["keys"][key][attribute] == before
        assert document["resolvableTypes"][type_name]["keys"][key][attribute] == after


def test_the_collection_family_is_unchanged(document):
    assert document["resolvableTypes"]["collection"] == _GOLDEN["resolvableTypes"]["collection"]


def test_the_asset_family_keeps_its_intrinsic_keys(document):
    """The golden asset family was its intrinsic kernel only (the legacy builder had no
    composition to resolve). It now ALSO carries the mounted asset fields — the documented
    accepted delta — and keeps every intrinsic key with its flags. `title` is the one intrinsic
    key a block declares too; the block's tuple answers for it and agrees."""
    golden = _GOLDEN["resolvableTypes"]["asset"]
    now = document["resolvableTypes"]["asset"]
    assert set(golden["keys"]) <= set(now["keys"])
    for key in golden["keys"]:
        for attribute in _COMPARED:
            assert now["keys"][key][attribute] == golden["keys"][key][attribute], (key, attribute)
    for attribute in ("kind", "displayName", "pluralDisplayName", "displayField", "resolver"):
        assert now.get(attribute) == golden.get(attribute), attribute
