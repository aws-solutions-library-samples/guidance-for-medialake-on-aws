"""``EntityRepository.create`` must convert floats before writing to DynamoDB.

Found by seeding a real deployment, and by nothing else.

DynamoDB has no float type. boto3 raises ``TypeError: Float types are not supported.
Use Decimal types instead.`` for a bare Python float — and because that is a
``TypeError`` rather than a ``ClientError``, nothing in the handler chain catches it: it
escapes as an unhandled 500 whose entire body is ``{"message": "Internal server
error"}``. The caller cannot tell a malformed payload from an outage.

``create`` was the ONE write path in this repository missing ``_to_decimal`` — the
update, relationship-instance and projection paths all applied it — so **any entity
whose metadata carried a non-integral number failed to create**, while integers and
strings succeeded. It surfaced when seeding a Location with a ``geoPoint``: WGS-84
coordinates are always fractional, so a geo-typed field cannot avoid it. The defect is
general to any ``number`` field with a decimal value and predates geo entirely.

These rows assert on the items handed to ``TransactWriteItems`` (after boto3's own
serializer) rather than on a moto round-trip on purpose: moto's serializer is more
permissive than boto3's, so a moto-backed test passes against the broken code. That is
precisely how this reached a deployment. Metadata is no longer stored on ``CORE``; the
assertions read it from the namespace alias rows the same transaction writes.

Found during deployment verification
"""

from __future__ import annotations

from decimal import Decimal
from unittest.mock import MagicMock, patch

import pytest

from tests._support.activity import make_test_ctx


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")


@pytest.fixture
def mock_table():
    client = MagicMock()
    with patch("infra.entity_writes._client", return_value=client):
        yield client


def _repo():
    from infra.repositories import EntityRepository

    return EntityRepository()


def _written(mock_client) -> dict:
    """The CORE item as written, with ``metadata`` rebuilt from the alias rows."""
    from boto3.dynamodb.types import TypeDeserializer

    assert mock_client.transact_write_items.called, "create() never wrote an item"
    deserialize = TypeDeserializer().deserialize
    puts = [
        {k: deserialize(v) for k, v in i["Put"]["Item"].items()}
        for i in mock_client.transact_write_items.call_args.kwargs["TransactItems"]
        if "Put" in i
    ]
    core = next(p for p in puts if p["SK"] == "CORE")
    aliases = {p["namespace"]: p["production_value"] for p in puts if p["SK"].startswith("META#A#")}
    return {**core, **({"metadata": aliases} if aliases else {})}


class TestFloatsAreConvertedOnCreate:
    def test_a_geo_point_survives_as_decimals(self, mock_table):
        """The exact payload that 500'd on a dev environment: a location's WGS-84 coordinate."""
        _repo().create(
            {
                "tenant_id": "default",
                "entity_id": "entity-1",
                "name": "Estudio Tejo",
                "metadata": {"core": {"coordinates": {"lat": 38.7038, "lon": -9.1766}}},
            },
            ctx=make_test_ctx(),
        )
        coords = _written(mock_table)["metadata"]["core"]["coordinates"]
        assert coords == {"lat": Decimal("38.7038"), "lon": Decimal("-9.1766")}
        assert not any(isinstance(v, float) for v in coords.values())

    def test_a_bare_decimal_number_field_survives(self, mock_table):
        """Not geo-specific — any `number` field with a fractional value."""
        _repo().create(
            {"tenant_id": "t", "entity_id": "e", "metadata": {"core": {"confidence": 0.87}}},
            ctx=make_test_ctx(),
        )
        assert _written(mock_table)["metadata"]["core"]["confidence"] == Decimal("0.87")

    def test_floats_nested_in_lists_are_converted(self, mock_table):
        _repo().create(
            {"tenant_id": "t", "entity_id": "e", "metadata": {"core": {"track": [1.5, 2.25]}}},
            ctx=make_test_ctx(),
        )
        assert _written(mock_table)["metadata"]["core"]["track"] == [
            Decimal("1.5"),
            Decimal("2.25"),
        ]

    def test_no_float_remains_anywhere_in_the_written_item(self, mock_table):
        """The general property, so a future nesting shape cannot slip through."""
        _repo().create(
            {
                "tenant_id": "t",
                "entity_id": "e",
                "metadata": {
                    "core": {"coordinates": {"lat": 1.5, "lon": -2.5}, "score": 0.1},
                    "extra": [{"deep": [{"deeper": 9.99}]}],
                },
            },
            ctx=make_test_ctx(),
        )

        def floats(node):
            if isinstance(node, float):
                yield node
            elif isinstance(node, dict):
                for v in node.values():
                    yield from floats(v)
            elif isinstance(node, list):
                for v in node:
                    yield from floats(v)

        assert list(floats(_written(mock_table))) == []


class TestTheConversionDoesNotDamageOtherTypes:
    def test_integers_stay_integers(self, mock_table):
        """`_to_decimal` must not sweep ints into Decimal."""
        _repo().create({"tenant_id": "t", "entity_id": "e", "rank": 3}, ctx=make_test_ctx())
        item = _written(mock_table)
        assert item["rank"] == 3
        assert item["core_version"] == 1

    def test_booleans_are_not_treated_as_numbers(self, mock_table):
        """`bool` is an `int` subclass but not a `float`; it must serialize as BOOL."""
        _repo().create(
            {"tenant_id": "t", "entity_id": "e", "is_favorited": True}, ctx=make_test_ctx()
        )
        value = _written(mock_table)["is_favorited"]
        assert value is True
        assert isinstance(value, bool)

    def test_strings_and_none_pass_through(self, mock_table):
        _repo().create(
            {"tenant_id": "t", "entity_id": "e", "name": "Ana Duarte", "thumbnail": None},
            ctx=make_test_ctx(),
        )
        item = _written(mock_table)
        assert item["name"] == "Ana Duarte"
        assert item["thumbnail"] is None
