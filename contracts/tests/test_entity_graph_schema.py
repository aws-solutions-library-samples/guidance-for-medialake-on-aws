"""The entity-graph neighborhood READ-PAYLOAD schema, in the package that owns it.

Its own file rather than a row in ``conftest.EVENT_CONTRACTS`` for the same reason
``test_entity_view_definition_schema.py`` is: that registry enumerates event
envelopes and `test_schema_validation.py` enforces *open content* on them
(``additionalProperties: false`` forbidden, unknown fields must pass). A read
payload is the opposite kind of contract — it is closed on purpose, because a
field the renderer silently ignores is a field nobody knows is dead.

What is pinned here is the property the whole entity graph rests on: the shape is
CLOSED everywhere, and there is no property-bag passthrough anywhere in it. The
pre-2.1 route forwarded Neptune's ``properties`` verbatim, which put ``tenantId``
on the wire; a future editor reintroducing an open object or a ``properties`` key
would reopen that leak, and no positive example would reveal it.

The backend keeps a byte-identical copy at
``backend/src/entities/domain/graph_schema.json`` (the Lambda cannot read this
directory). That identity is asserted here too: it is the one property that makes
"the contract" a single thing.

"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

_REPO = Path(__file__).resolve().parents[2]
_CONTRACT = _REPO / "contracts" / "entity-graph" / "graph.schema.json"
_BACKEND_COPY = _REPO / "backend" / "src" / "entities" / "domain" / "graph_schema.json"
_FIXTURE = _REPO / "contracts" / "entity-graph" / "fixtures" / "graph.valid.json"


@pytest.fixture(scope="module")
def schema() -> dict:
    return json.loads(_CONTRACT.read_text())


@pytest.fixture(scope="module")
def validator(schema: dict) -> Draft202012Validator:
    Draft202012Validator.check_schema(schema)
    return Draft202012Validator(schema)


def _walk(node: object):
    """Every mapping in the schema tree, so 'closed everywhere' can be asserted."""
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from _walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from _walk(item)


class TestSchemaIsWellFormed:
    def test_it_is_a_valid_2020_12_schema(self, schema: dict):
        Draft202012Validator.check_schema(schema)

    def test_it_declares_the_conventional_id_and_title(self, schema: dict):
        assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
        assert (
            schema["$id"]
            == "https://example.com/contracts/entity-graph/graph.schema.json"
        )
        assert schema["title"] == "EntityGraphNeighborhood"

    def test_the_description_names_the_route_it_pins(self, schema: dict):
        assert "GET /v1/entities/{id}/graph" in schema["description"]


class TestClosedShape:
    """Rule 1 + rule 4 — closed everywhere, and no property-bag passthrough."""

    def test_every_object_in_the_tree_is_closed(self, schema: dict):
        open_objects = [
            mapping
            for mapping in _walk(schema)
            if mapping.get("type") == "object" and "additionalProperties" not in mapping
        ]
        assert open_objects == [], (
            "every object on a read-payload contract must set "
            "additionalProperties — an unset one silently accepts anything"
        )

    def test_no_object_permits_additional_properties(self, schema: dict):
        permissive = [
            mapping
            for mapping in _walk(schema)
            if mapping.get("additionalProperties") not in (False, None)
        ]
        assert permissive == []

    def test_there_is_no_property_bag_anywhere(self, schema: dict):
        """The pre-2.1 leak: `properties` forwarded verbatim from Neptune."""
        node_fields = set(
            schema["properties"]["nodes"]["items"]["properties"]
        )
        edge_fields = set(
            schema["properties"]["edges"]["items"]["properties"]
        )
        assert "properties" not in node_fields
        assert "properties" not in edge_fields
        assert "tenantId" not in node_fields
        assert "tenantId" not in edge_fields


class TestTruncationIsAlwaysReportable:
    """Rule 6 — truncation is never silent, so its fields cannot be optional."""

    def test_the_truncation_block_is_required(self, schema: dict):
        assert "truncation" in schema["required"]

    def test_every_truncation_count_is_required(self, schema: dict):
        counts = schema["properties"]["truncation"]["properties"]["nodes"]
        assert set(counts["required"]) == {"loaded", "total", "cap", "truncated"}

    def test_undisplayed_edge_count_is_required_on_every_node(self, schema: dict):
        required = schema["properties"]["nodes"]["items"]["required"]
        assert "undisplayedEdgeCount" in required


class TestFixtureConformance:
    def test_the_valid_fixture_validates(self, validator: Draft202012Validator):
        errors = sorted(validator.iter_errors(json.loads(_FIXTURE.read_text())), key=str)
        assert errors == [], [error.message for error in errors]

    def test_an_unknown_top_level_field_is_refused(self, validator):
        payload = json.loads(_FIXTURE.read_text())
        payload["surprise"] = True
        assert list(validator.iter_errors(payload)), (
            "a closed contract must refuse an unknown field"
        )

    def test_a_node_property_bag_is_refused(self, validator):
        """Reintroducing the leak must fail the contract, not pass silently."""
        payload = json.loads(_FIXTURE.read_text())
        payload["nodes"][0]["properties"] = {"tenantId": "tenant-1"}
        assert list(validator.iter_errors(payload))

    def test_a_node_missing_its_undisplayed_count_is_refused(self, validator):
        payload = json.loads(_FIXTURE.read_text())
        del payload["nodes"][0]["undisplayedEdgeCount"]
        assert list(validator.iter_errors(payload))

    def test_an_unknown_node_kind_is_refused(self, validator):
        payload = json.loads(_FIXTURE.read_text())
        payload["nodes"][0]["kind"] = "collection"
        assert list(validator.iter_errors(payload))


class TestBackendCopyParity:
    def test_the_bundled_copy_is_byte_identical(self):
        contract = _CONTRACT.read_bytes()
        bundled = _BACKEND_COPY.read_bytes()
        assert contract == bundled, (
            f"{_BACKEND_COPY.relative_to(_REPO)} has drifted from "
            f"{_CONTRACT.relative_to(_REPO)} — edit the contract first, then copy "
            f"it over. contract={hashlib.sha256(contract).hexdigest()[:12]} "
            f"bundled={hashlib.sha256(bundled).hexdigest()[:12]}"
        )
