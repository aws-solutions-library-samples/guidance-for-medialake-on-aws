"""S3 1.1.0 is 1.0.0 with the worker reorganised: same declaration, so it upgrades in place.

An upgrade keeps every resource name and setting name only if the new template declares
exactly what the old one did. The settings, immutable settings, capabilities, runtime,
environment variables and IAM permissions are compared here, in the form the connectors
service reads them. ``test_manage_versions`` runs the upgrade route over both templates.
"""

from __future__ import annotations

from pathlib import Path

import yaml

from connectors.domain.declaration import declaration_of
from tests._support.connector_templates import template

S3 = Path(__file__).resolve().parents[3] / "extensions" / "connectors" / "s3"

#: What may differ between the two templates: the version and the release flag.
RELEASE_FIELDS = {"version", "breaking"}


def _declared(version: str) -> dict:
    return {k: v for k, v in template("s3", version).items() if k not in RELEASE_FIELDS}


def test_1_1_0_declares_what_1_0_0_declares() -> None:
    assert template("s3", "1.1.0")["version"] == "1.1.0"
    assert template("s3", "1.0.0")["version"] == "1.0.0"
    assert _declared("1.1.0") == _declared("1.0.0")


def test_the_declaration_the_service_reads_is_the_same() -> None:
    old = declaration_of(template("s3", "1.0.0"))
    new = declaration_of(template("s3", "1.1.0"))
    assert [p.name for p in new.parameters] == [p.name for p in old.parameters]
    assert new.immutable_parameters == old.immutable_parameters
    assert new.capabilities == old.capabilities
    # A connector's stored settings validate identically against both versions.
    config = {"bucketName": "media-bucket"}
    assert new.validate_config(config) == old.validate_config(config)


def test_1_1_0_is_a_feature_release_that_supersedes_1_0_0() -> None:
    release = yaml.safe_load((S3 / "1.1.0" / "release.yaml").read_text())
    assert (release["change_kind"], release["breaking"], release["supersedes"]) == (
        "feature",
        False,
        "1.0.0",
    )
    assert yaml.safe_load((S3 / "1.0.0" / "release.yaml").read_text())["change_kind"] == "feature"
