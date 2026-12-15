"""Connector version discovery (infra/connector_versions.py).

A connector version directory with no template.yaml used to reach the connector
CodeBuild job and fail it about 20 minutes into a deploy ("No such file or directory:
'template.yaml'"), rolling ConnectorBuildStack back. This is what a removed version
leaves in a working copy: git does not delete a directory that holds only
``src/__pycache__``, so it survives a checkout of the commit that removed the version.
"""

from __future__ import annotations

from pathlib import Path

import pytest

import connector_versions
from connector_versions import ConnectorVersionError, discover

REPO = Path(__file__).resolve().parents[3]


def _version(base: Path, name: str, *, files=("template.yaml", "release.yaml"), src=True) -> None:
    d = base / name
    d.mkdir(parents=True)
    for f in files:
        (d / f).write_text("x: 1\n")
    if src:
        (d / "src").mkdir()


@pytest.fixture
def base(tmp_path: Path) -> Path:
    path = tmp_path / "extensions" / "connectors" / "s3"
    path.mkdir(parents=True)
    return path


def test_newest_first_and_capped(base):
    for v in ("1.0.0", "1.0.1", "1.0.10", "1.0.9"):
        _version(base, v)
    # Numeric, not string, order: 1.0.10 is newest.
    assert discover(base, 3) == ["1.0.10", "1.0.9", "1.0.1"]


def test_leftover_directory_is_skipped_with_a_warning(base):
    _version(base, "1.0.0")
    leftover = base / "1.0.1" / "src" / "__pycache__"
    leftover.mkdir(parents=True)
    (leftover / "classifier.cpython-313.pyc").write_bytes(b"")
    warnings: list[str] = []
    assert discover(base, 5, warn=warnings.append) == ["1.0.0"]
    assert len(warnings) == 1
    assert "s3/1.0.1" in warnings[0] and "template.yaml" in warnings[0]


def test_leftover_never_counts_against_the_cap(base):
    _version(base, "1.0.0")
    (base / "1.0.9").mkdir()
    assert discover(base, 1, warn=lambda m: None) == ["1.0.0"]


@pytest.mark.parametrize(
    ("kwargs", "missing"),
    [
        ({"files": ("template.yaml",)}, "release.yaml"),
        ({"src": False}, "src/"),
    ],
)
def test_version_missing_build_inputs_fails_synth(base, kwargs, missing):
    _version(base, "1.0.0", **kwargs)
    with pytest.raises(ConnectorVersionError, match=missing):
        discover(base, 5)


def test_non_version_entries_are_ignored(base):
    _version(base, "1.0.0")
    (base / "README.md").write_text("docs")
    (base / "shared").mkdir()
    (base / "1.0").mkdir()
    assert discover(base, 5, warn=pytest.fail) == ["1.0.0"]


def test_missing_connector_type_directory(tmp_path):
    assert discover(tmp_path / "nope", 5) == []


def test_every_shipped_connector_version_is_buildable():
    """Every version directory in the repo passes discovery without a warning."""
    warnings: list[str] = []
    for base in sorted((REPO / "extensions" / "connectors").iterdir()):
        if base.is_dir():
            discover(base, 100, warn=warnings.append)
    assert warnings == []


def test_s3_ships_1_1_0_beside_1_0_0_and_both_build():
    """S3 1.1.0 (the worker split into modules) sits next to 1.0.0: both are buildable, newest first."""
    assert discover(REPO / "extensions" / "connectors" / "s3", 100, warn=pytest.fail) == [
        "1.1.0",
        "1.0.0",
    ]


def test_app_uses_the_shared_discovery():
    app_src = (REPO / "infra" / "app.py").read_text()
    assert "connector_versions.discover(" in app_src
    assert connector_versions.MARKER == "template.yaml"
