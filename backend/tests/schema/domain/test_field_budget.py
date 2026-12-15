"""The content-index field budget (SCHEMA-067, design 7.6).

The seeded catalog must fit its system reserve, the budget numbers must equal the infra
constants the alarms use, and a publish that would overflow is refused.
"""

from __future__ import annotations

import ast
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest
from domain.content_mappings import document_kind, mapping_item
from domain.field_budget import (
    BASELINE_RESERVE,
    SYSTEM_RESERVE,
    TOTAL_FIELDS_LIMIT,
    budget_for,
    check_budget,
)
from domain.vocabulary import Origin
from infra.constants import SYSTEM_TENANT_ID
from infra.record_repository import RecordRepository
from workers.seed_catalog.handler import seed

from shared_utilities.content_mapping import FAMILY_BY_KIND, Family, derivation_from_mapping
from tests.schema.workers.test_seed_catalog import _FakeDynamo, _FakeTable

_INFRA_CONSTANTS = (
    Path(__file__).resolve().parents[4] / "infra" / "constants" / "_services" / "content_index.py"
)


def _infra_value(name: str) -> Any:
    tree = ast.parse(_INFRA_CONSTANTS.read_text())
    for node in ast.walk(tree):
        if isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            if any(isinstance(t, ast.Name) and t.id == name for t in targets):
                return ast.literal_eval(
                    ast.unparse(node.value)
                    .replace("FAMILY_ASSETS", "'assets'")
                    .replace("FAMILY_ENTITIES", "'entities'")
                )
    raise AssertionError(f"{name} not found in {_INFRA_CONSTANTS}")


def test_the_numbers_equal_the_infra_constants() -> None:
    assert _infra_value("TOTAL_FIELDS_LIMIT") == TOTAL_FIELDS_LIMIT
    assert _infra_value("BASELINE_RESERVE") == {f.value: n for f, n in BASELINE_RESERVE.items()}
    assert _infra_value("SYSTEM_RESERVE") == {f.value: n for f, n in SYSTEM_RESERVE.items()}


def test_a_tenant_gets_what_is_left() -> None:
    assert budget_for(Family.ASSETS, system=False) == 11300
    assert budget_for(Family.ENTITIES, system=False) == 11500


def _mapping(fields: int) -> dict[str, Any]:
    return {
        "type": "object",
        "dynamic": False,
        "properties": {f"f{i}": {"type": "keyword"} for i in range(fields)},
    }


def test_an_overflowing_publish_is_refused() -> None:
    existing = [("custom.big", "asset", _mapping(11290))]
    check = check_budget(
        namespace="custom.rights",
        kind="asset",
        mapping=_mapping(20),
        existing=existing,
        system=False,
    )
    assert check.exceeded
    assert check.family is Family.ASSETS


def test_other_families_and_its_own_earlier_majors_are_not_double_counted() -> None:
    existing = [("custom.big", "entity", _mapping(11290)), ("custom.rights", "asset", _mapping(20))]
    check = check_budget(
        namespace="custom.rights",
        kind="asset",
        mapping=_mapping(20),
        existing=existing,
        system=False,
    )
    assert not check.exceeded


def test_a_block_written_on_no_document_is_free() -> None:
    check = check_budget(
        namespace="x.y", kind=None, mapping=_mapping(5000), existing=(), system=False
    )
    assert not check.exceeded


@pytest.fixture(scope="module")
def seeded() -> RecordRepository:
    repo = RecordRepository(table_name="fake", dynamodb_resource=_FakeDynamo(_FakeTable()))
    with patch("workers.seed_catalog.handler.record_event"):
        seed(repo)
    return repo


@pytest.mark.parametrize("family", [Family.ASSETS, Family.ENTITIES])
def test_the_seeded_catalog_fits_its_system_reserve(seeded: RecordRepository, family) -> None:
    used = 0
    for block in seeded.list_blocks(SYSTEM_TENANT_ID):
        kind = document_kind(block)
        if kind is None or block.origin is not Origin.SYSTEM or FAMILY_BY_KIND[kind] is not family:
            continue
        item = mapping_item(
            block, kind, seeded.list_block_versions(SYSTEM_TENANT_ID, block.block_id)
        )
        if item is not None:
            used += derivation_from_mapping(item["namespace"], kind, item["mapping"]).field_count
    assert 0 < used <= budget_for(family, system=True), (family, used)
