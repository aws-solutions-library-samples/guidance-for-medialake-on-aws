"""The shipped connector templates, for tests that need a real declaration.

The connectors service validates every connector's settings against its version's
declaration, so a test that creates, provisions or upgrades one needs a catalog entry
whose ``template`` declares settings. Reading the shipped ``template.yaml`` keeps those
tests on the real declarations rather than on copies that could drift.
"""

from __future__ import annotations

from functools import cache
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import yaml

_CONNECTORS = Path(__file__).resolve().parents[3] / "extensions" / "connectors"

#: The version a test means when it names none, and the one a connector with a single
#: release ships. S3 ships 1.1.0 beside it (a reorganised worker, same settings).
S3_VERSION = "1.0.0"
#: The version a test names that no directory ships (a made-up "4.0.0") reads this one.
SHIPPED_VERSION = "1.0.0"


@cache
def template(connector_type: str, version: str) -> dict[str, Any]:
    """A shipped ``template.yaml`` as the version catalog stores it.

    A version that ships is read as itself (S3 and TAMS have 1.0.0 and 1.1.0); a version
    no directory holds reads the 1.0.0 template, as every test did before a type had two.
    """
    path = _CONNECTORS / connector_type / version / "template.yaml"
    if not path.is_file():
        path = _CONNECTORS / connector_type / SHIPPED_VERSION / "template.yaml"
    if not path.is_file():
        # A type whose first version is not 1.0.0 (Box ships 2.0.0 only): its lowest one.
        shipped = sorted(
            (
                p
                for p in (_CONNECTORS / connector_type).iterdir()
                if (p / "template.yaml").is_file()
            ),
            key=lambda p: tuple(int(part) for part in p.name.split(".")),
        )
        path = shipped[0] / "template.yaml"
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def version_entry(connector_type: str = "s3", version: str | None = None, **fields: Any):
    """A version-catalog entry stand-in carrying the shipped template."""
    version = version or S3_VERSION
    entry = MagicMock(
        connector_type=connector_type,
        version=version,
        s3_bucket="artifact-bucket",
        s3_key=f"connectors/{connector_type}/{version}/handler.zip",
        status="available",
        template=template(connector_type, version),
    )
    for name, value in fields.items():
        setattr(entry, name, value)
    return entry
