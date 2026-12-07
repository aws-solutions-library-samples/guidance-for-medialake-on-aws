"""resource_ids — the one minter, and what it refuses to accept as an identity."""

from __future__ import annotations

import pytest
from shared_utilities.resource_ids import (
    KIND_PREFIXES,
    InvalidResourceIdError,
    accept_supplied_id,
    is_minted_id,
    is_opaque_id,
    new_resource_id,
    prefix_for,
)


def test_minted_id_shape_and_kind_binding() -> None:
    value = new_resource_id("block")
    assert value.startswith("blk_") and len(value) == 30
    assert is_minted_id(value) and is_minted_id(value, "block")
    assert not is_minted_id(value, "pipeline")


def test_minted_ids_sort_by_creation() -> None:
    first = new_resource_id("pipeline")
    second = new_resource_id("pipeline")
    assert first < second


def test_every_contract_kind_has_a_prefix() -> None:
    assert set(KIND_PREFIXES) == {
        "prompt",
        "pipeline",
        "node",
        "model",
        "block",
        "connector",
        "asset",
        "entity",
        "collection",
        "user",
        "api_key",
        "service",
    }
    assert len(set(KIND_PREFIXES.values())) == len(KIND_PREFIXES), "prefixes must be distinct"
    assert all(len(p) == 3 and p.isalpha() and p.islower() for p in KIND_PREFIXES.values())


def test_unknown_kind_is_an_error() -> None:
    with pytest.raises(KeyError):
        prefix_for("lane")


@pytest.mark.parametrize(
    "value",
    [
        "blk_01M3Q0A4V8B2C6D0E4F8G2H6J0",
        "blk-0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9",  # pre-ULID seeded catalog
        "0a1b2c3d-4e5f-6071-8293-a4b5c6d7e8f9",
        "01M3DPF5QVE85DQ512P6KMSZPW",
        "0123456789abcdef0123456789abcdef",
    ],
)
def test_opaque_shapes_are_accepted(value: str) -> None:
    assert is_opaque_id(value)
    assert accept_supplied_id(value, kind="block") == value


@pytest.mark.parametrize(
    "value",
    ["editorial.stories", "Story (Pegasus)", "update-asset-metadata", "blk_story", "", "blk_"],
)
def test_human_strings_are_refused(value: str) -> None:
    assert not is_opaque_id(value)
    with pytest.raises(InvalidResourceIdError):
        accept_supplied_id(value, kind="block")
