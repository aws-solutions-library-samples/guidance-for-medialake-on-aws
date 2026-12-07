"""The batch operation registry and the authorizer's route table agree.

A batch operation must need exactly what its single route needs; otherwise a batch
becomes a way to do something the caller could not do one request at a time.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from domain.operations import BATCH_EDGE_PERMISSION, OPERATIONS

_ROUTES = (
    Path(__file__).resolve().parents[3]
    / "src"
    / "auth"
    / "custom_authorizer"
    / "route_permissions.py"
)


def _route_table() -> dict:
    spec = importlib.util.spec_from_file_location("_route_permissions", _ROUTES)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.ROUTE_PERMISSIONS


@pytest.mark.parametrize("name", sorted(OPERATIONS))
def test_each_operation_needs_its_single_routes_permission(name):
    spec = OPERATIONS[name]
    assert _route_table()[spec.route] == spec.permission


def test_the_batch_edge_needs_update():
    assert _route_table()[("POST", "entities/batch")] == BATCH_EDGE_PERMISSION


def test_versioned_operations_are_the_core_changing_ones():
    assert {n for n, s in OPERATIONS.items() if s.versioned} == {"updateCore", "setPrimaryAsset"}
