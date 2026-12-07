"""Fixtures for the runtime-model tests (backend/src/models/runtime)."""

from __future__ import annotations

import copy
from typing import Any

import pytest
import yaml

from models.runtime.driver_registry import DriverRegistry, load_registry

from .paths import MOSS_MANIFEST, REAL_REGISTRY, TEST_REGISTRY


@pytest.fixture(scope="session")
def real_registry() -> DriverRegistry:
    return load_registry(REAL_REGISTRY)


def as_experimental(registry: DriverRegistry, driver_id: str = "sagemaker-async") -> DriverRegistry:
    """The registry with ``driver_id`` set back to ``experimental``, to test that gate with
    a real driver after it was accepted)."""
    entries = tuple(
        e.model_copy(update={"acceptance": "experimental"}) if e.id == driver_id else e
        for e in registry.entries
    )
    return DriverRegistry(entries, registry.root)


@pytest.fixture(scope="session")
def experimental_registry(real_registry: DriverRegistry) -> DriverRegistry:
    return as_experimental(real_registry)


@pytest.fixture(scope="session")
def test_registry() -> DriverRegistry:
    return load_registry(TEST_REGISTRY)


@pytest.fixture(scope="session")
def _moss_data() -> dict[str, Any]:
    return yaml.safe_load(MOSS_MANIFEST.read_text(encoding="utf-8"))


@pytest.fixture()
def moss(_moss_data: dict[str, Any]) -> dict[str, Any]:
    """A fresh, mutable copy of the shipped MOSS manifest."""
    return copy.deepcopy(_moss_data)
