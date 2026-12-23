"""The shared webhook code reads a connector profile; it does not name a connector type.

The one place it holds a profile name is ``LEGACY_CONNECTOR_PROFILE``: what a stored
endpoint without a profile, or a request that names none, means. It must name a profile
in the table, and the shared modules must carry no other connector-type name.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from webhooks.domain import connector_profiles, models

_DOMAIN = Path(connector_profiles.__file__).resolve().parent
_SRC = _DOMAIN.parent

#: Modules that hold a connector type's own rules (a profile, or its notification).
_TYPE_MODULES = {
    "connector_profiles.py",
    "connector_notification.py",
    "box_notification.py",
    "gcs_notification.py",
    "azure_notification.py",
}


def test_the_legacy_profile_names_a_profile_in_the_table() -> None:
    assert models.LEGACY_CONNECTOR_PROFILE in connector_profiles.PROFILES
    assert connector_profiles.DEFAULT_PROFILE == models.LEGACY_CONNECTOR_PROFILE


def test_an_endpoint_without_a_profile_reads_as_the_legacy_profile() -> None:
    field = models.Endpoint.model_fields["connector_profile"]
    assert field.default == models.LEGACY_CONNECTOR_PROFILE


@pytest.mark.parametrize("name", sorted(connector_profiles.PROFILES))
def test_no_shared_module_names_a_connector_type(name: str) -> None:
    pattern = re.compile(rf"\b{re.escape(name)}\b", re.IGNORECASE)
    named = []
    for path in sorted(_SRC.rglob("*.py")):
        if path.name in _TYPE_MODULES:
            continue
        for number, line in enumerate(path.read_text().splitlines(), 1):
            if pattern.search(line) and "LEGACY_CONNECTOR_PROFILE = " not in line:
                named.append(f"{path.relative_to(_SRC)}:{number}: {line.strip()}")
    assert not named, named
