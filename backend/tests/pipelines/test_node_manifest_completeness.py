"""Property test for node manifest config_schema completeness.

For any node manifest, every field declared in the fields array SHALL have a
corresponding property entry in the config_schema.properties object.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

# ---------------------------------------------------------------------------
# Manifest paths (relative to repo root)
# ---------------------------------------------------------------------------

_REPO_ROOT = Path(__file__).resolve().parents[3]

MANIFEST_PATHS = [
    _REPO_ROOT / "extensions" / "nodes" / "mediaconvert-submit" / "1.0.0" / "node-manifest.json",
    # wait-for-async-job is a pipeline NODE published by the node build system,
    # so its manifest lives under extensions/nodes like every other node. A stale
    # duplicate under backend/src/pipelines/workers/ was asserted here instead;
    # that copy was an older draft (different node_id, missing the dry_run
    # field), so this test was validating a manifest nothing deploys.
    _REPO_ROOT / "extensions" / "nodes" / "wait-for-async-job" / "1.0.0" / "node-manifest.json",
    _REPO_ROOT
    / "extensions"
    / "nodes"
    / "mediaconvert-proxy-finalize"
    / "1.0.0"
    / "node-manifest.json",
]


def _load_manifest(path: Path) -> dict:
    """Load and parse a node manifest JSON file."""
    with open(path) as f:
        return json.load(f)


def _manifest_id(path: Path) -> str:
    """Generate a readable test ID from the manifest path."""
    manifest = _load_manifest(path)
    return manifest.get("node_id", path.stem)


# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# (R4): configuration is declared once, as ``parameters``
# ---------------------------------------------------------------------------

from tests._support.node_manifests import config_schema_of, parameter_names  # noqa: E402


@pytest.mark.parametrize(
    "manifest_path",
    MANIFEST_PATHS,
    ids=[_manifest_id(p) for p in MANIFEST_PATHS],
)
def test_parameters_validate_and_generate_a_matching_schema(manifest_path: Path) -> None:
    """Every manifest's parameters parse, and the derived schema mirrors them.

    The old checked that hand-written ``fields`` and ``config_schema``
    agreed. They are one declaration now, so agreement holds by construction; what
    can still fail is a parameter that does not validate.
    """
    manifest = json.loads(manifest_path.read_text())
    assert (
        "fields" not in manifest
        and "config_schema" not in manifest
        and "default_values" not in manifest
    )
    schema = config_schema_of(manifest)
    assert set(schema["properties"]) == parameter_names(manifest)


@pytest.mark.parametrize(
    "manifest_path",
    MANIFEST_PATHS,
    ids=[_manifest_id(p) for p in MANIFEST_PATHS],
)
def test_manifest_has_required_top_level_keys(manifest_path: Path) -> None:
    """Every manifest declares the keys the seeder and canvas rely on."""
    manifest = json.loads(manifest_path.read_text())
    required_keys = {
        "node_id",
        "version",
        "runtime",
        "category",
        "title",
        "description",
        "execution_pattern",
        "connections",
        "parameters",
        "tags",
    }
    missing = required_keys - set(manifest)
    assert not missing, (
        f"Manifest '{manifest.get('node_id')}' missing top-level keys: {sorted(missing)}"
    )
