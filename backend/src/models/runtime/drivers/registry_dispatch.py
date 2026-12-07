"""Resolve a registry driver to its control adapter class.

The deploy worker and target agents never import a driver by name: they ask the
registry, and only an installable entry yields code. An unregistered ID is
``DRIVER_UNKNOWN``; a state that does not allow installation in this deployment is
``DRIVER_NOT_ACCEPTED``; an entry whose ``control_adapter`` does not import as a
:class:`RuntimeDriver` for that ID is ``REGISTRY_INVALID``.
"""

from __future__ import annotations

import importlib
from collections.abc import Collection

from ..driver_registry import DriverEntry, DriverRegistry, require_install
from ..errors import ErrorCode, RegistryError
from .base import RuntimeDriver

__all__ = ["RUNTIME_PACKAGE", "control_adapter_class", "import_control_adapter"]

#: The package a leading-dot ``control_adapter`` is relative to (``models.runtime`` in a
#: checkout; whatever root a bundle unpacks the package at).
RUNTIME_PACKAGE = __package__.rsplit(".", 1)[0] if __package__ else "runtime"


def import_control_adapter(entry: DriverEntry) -> type[RuntimeDriver]:
    """Import ``entry.control_adapter`` without any acceptance check (CI uses this)."""
    if entry.control_adapter is None:
        raise RegistryError(ErrorCode.REGISTRY_INVALID, f"{entry.label} has no control adapter")
    module_name, _, class_name = entry.control_adapter.partition(":")
    try:
        if module_name.startswith("."):
            module = importlib.import_module(module_name, package=RUNTIME_PACKAGE)
        else:
            module = importlib.import_module(module_name)
        cls = getattr(module, class_name)
    except (ImportError, AttributeError) as exc:
        raise RegistryError(
            ErrorCode.REGISTRY_INVALID,
            f"{entry.label}: control adapter {entry.control_adapter} does not import: {exc}",
        ) from exc
    if not (isinstance(cls, type) and issubclass(cls, RuntimeDriver)):
        raise RegistryError(
            ErrorCode.REGISTRY_INVALID,
            f"{entry.label}: {entry.control_adapter} is not a RuntimeDriver",
        )
    if getattr(cls, "driver_id", None) != entry.id:
        raise RegistryError(
            ErrorCode.REGISTRY_INVALID,
            f"{entry.label}: {class_name}.driver_id is {getattr(cls, 'driver_id', None)!r}",
        )
    return cls


def control_adapter_class(
    registry: DriverRegistry,
    driver_id: str,
    version_range: str,
    *,
    environment: str,
    experimental_drivers: Collection[str] = (),
) -> tuple[DriverEntry, type[RuntimeDriver]]:
    """The exact entry and its control adapter class, only if installable here."""
    entry = registry.resolve(driver_id, version_range)
    require_install(entry, environment, experimental_drivers)
    return entry, import_control_adapter(entry)
