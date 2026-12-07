"""Conformance tests for contracts/entity-workflow-launch.

Producer = the entity page renderer (browser, reader's own JWT); consumer = the launched
pipeline, which receives this document as its state-machine `input`.

The per-placement table in the AC — *header/section = entity; row = entity + target ref;
selection = entity + asset ids* — is the whole point of this family, so it is tested
exhaustively in BOTH directions: every placement rejects the fields it must not carry, and
accepts the ones it must. A schema that only rejected would pass with a `required` list
nobody could satisfy.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
LAUNCH_DIR = CONTRACTS_DIR / "entity-workflow-launch"
SCHEMA_PATH = LAUNCH_DIR / "entity-workflow-launch.schema.json"
FIXTURES_DIR = LAUNCH_DIR / "fixtures"

PLACEMENTS = ("header", "section", "row", "selection")

#: The AC's table, as data. Each placement maps to the optional blocks it MUST carry.
REQUIRED_BLOCKS: dict[str, tuple[str, ...]] = {
    "header": (),
    "section": ("sectionId",),
    "row": ("sectionId", "target"),
    "selection": ("sectionId", "assetIds"),
}

ALL_BLOCKS = ("sectionId", "target", "assetIds")


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def _schema() -> dict:
    return _load(SCHEMA_PATH)


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_schema())


def _block(name: str):
    """A well-formed value for one optional block."""
    return {
        "sectionId": "linked-assets",
        "target": {"kind": "asset", "id": "asset-1"},
        "assetIds": ["asset-1"],
    }[name]


def _payload(placement: str, blocks: tuple[str, ...]) -> dict:
    out = {
        "source": "entity-view",
        "slotId": f"{placement}:0",
        "placement": placement,
        "entity": {"entityId": "ent-1", "entityTypeId": "location"},
        "view": {"scope": "tenant", "version": 4},
    }
    for name in blocks:
        out[name] = _block(name)
    return out


def test_schema_is_valid_draft2020():
    schema = _schema()
    Draft202012Validator.check_schema(schema)
    assert schema["$schema"] == "https://json-schema.org/draft/2020-12/schema"
    assert "$id" in schema


@pytest.mark.parametrize(
    "fixture",
    sorted(p.name for p in FIXTURES_DIR.glob("*.valid.json")),
)
def test_every_fixture_conforms(fixture: str):
    _validator().validate(_load(FIXTURES_DIR / fixture))


def test_a_fixture_exists_for_every_placement():
    """A placement with no fixture is a placement nobody exercised."""
    covered = {_load(path)["placement"] for path in FIXTURES_DIR.glob("*.valid.json")}
    assert covered == set(PLACEMENTS)


@pytest.mark.parametrize("placement", PLACEMENTS)
def test_placement_accepts_exactly_its_required_blocks(placement: str):
    """The POSITIVE half of the AC's table."""
    assert not list(_validator().iter_errors(_payload(placement, REQUIRED_BLOCKS[placement])))


@pytest.mark.parametrize("placement", PLACEMENTS)
@pytest.mark.parametrize("block", ALL_BLOCKS)
def test_placement_rejects_a_block_it_must_not_carry(placement: str, block: str):
    """The NEGATIVE half. Skips the combinations the table permits."""
    if block in REQUIRED_BLOCKS[placement]:
        pytest.skip(f"{placement} legitimately carries {block}")
    payload = _payload(placement, REQUIRED_BLOCKS[placement] + (block,))
    assert list(_validator().iter_errors(payload)), (
        f"{placement} must not accept {block} — nothing in the offer describes it"
    )


@pytest.mark.parametrize("placement", PLACEMENTS)
@pytest.mark.parametrize("block", ALL_BLOCKS)
def test_placement_rejects_a_missing_required_block(placement: str, block: str):
    if block not in REQUIRED_BLOCKS[placement]:
        pytest.skip(f"{placement} does not require {block}")
    blocks = tuple(b for b in REQUIRED_BLOCKS[placement] if b != block)
    assert list(_validator().iter_errors(_payload(placement, blocks)))


def test_shape_is_closed():
    payload = _payload("header", ())
    payload["entityFields"] = {"name": "Studio 7"}
    assert list(_validator().iter_errors(payload)), (
        "identifiers only — resolved content must not be expressible"
    )


def test_source_discriminator_is_constant():
    payload = _payload("header", ())
    payload["source"] = "manual"
    assert list(_validator().iter_errors(payload))


def test_reserved_placement_is_not_launchable():
    """`relationship-contextual` is RESERVED, never evaluated, so never launched."""
    payload = _payload("header", ())
    payload["placement"] = "relationship-contextual"
    assert list(_validator().iter_errors(payload))


def test_empty_selection_is_rejected():
    payload = _payload("selection", REQUIRED_BLOCKS["selection"])
    payload["assetIds"] = []
    assert list(_validator().iter_errors(payload)), (
        "an empty selection has nothing to act on and must not reach a pipeline"
    )


def test_duplicate_asset_ids_are_rejected():
    payload = _payload("selection", REQUIRED_BLOCKS["selection"])
    payload["assetIds"] = ["asset-1", "asset-1"]
    assert list(_validator().iter_errors(payload))


def test_target_kind_is_a_closed_vocabulary():
    payload = _payload("row", REQUIRED_BLOCKS["row"])
    payload["target"]["kind"] = "relationship"
    assert list(_validator().iter_errors(payload))


def test_target_carries_the_edge_when_the_row_has_one():
    payload = _payload("row", REQUIRED_BLOCKS["row"])
    payload["target"]["relationshipId"] = "rel-1"
    payload["target"]["relationshipType"] = "depicts"
    assert not list(_validator().iter_errors(payload))


def test_page_entity_is_required_for_every_placement():
    for placement in PLACEMENTS:
        payload = _payload(placement, REQUIRED_BLOCKS[placement])
        del payload["entity"]
        assert list(_validator().iter_errors(payload)), (
            f"{placement} must still name the page entity"
        )


def test_typeless_entity_and_fallback_rung_are_representable():
    """A loose V1 record resolves to the generic fallback view and must stay launchable."""
    payload = _payload("header", ())
    payload["entity"]["entityTypeId"] = None
    payload["view"] = {"scope": None, "version": None}
    assert not list(_validator().iter_errors(payload))


def test_view_echo_scope_is_a_closed_vocabulary():
    payload = _payload("header", ())
    payload["view"]["scope"] = "global"
    assert list(_validator().iter_errors(payload))


def test_slot_id_is_required():
    payload = _payload("header", ())
    del payload["slotId"]
    assert list(_validator().iter_errors(payload))
