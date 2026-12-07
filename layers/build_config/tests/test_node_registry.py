"""The node build set is derived from manifests."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

BUILD_CONFIG = Path(__file__).resolve().parents[1]
REPO_ROOT = BUILD_CONFIG.parents[1]
if str(BUILD_CONFIG) not in sys.path:
    sys.path.insert(0, str(BUILD_CONFIG))

from node_registry import (  # noqa: E402
    DerivationError,
    derive_build_entries,
    emit_build_manifest,
)

NODES = REPO_ROOT / "extensions" / "nodes"


def _manifests_with_build() -> set[tuple[str, str]]:
    out = set()
    for path in NODES.glob("*/*/node-manifest.json"):
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("build") is not None:
            out.add((data["node_id"], data["version"]))
    return out


class TestDerivation:
    def test_build_set_is_exactly_the_manifests_with_a_build_block(self) -> None:
        derived = {(e.node_id, e.version) for e in derive_build_entries(REPO_ROOT)}
        assert derived == _manifests_with_build()

    def test_every_source_path_exists_and_is_repo_relative(self) -> None:
        root = REPO_ROOT.resolve()
        for e in derive_build_entries(REPO_ROOT):
            assert not e.source_path.startswith("/")
            resolved = (REPO_ROOT / e.source_path).resolve()
            assert resolved.is_relative_to(root), e
            assert resolved.exists(), e

    def test_buildless_nodes_are_declared_by_omission(self) -> None:
        """A trigger / hand-off node has no build block and is not in the set."""
        derived = {(e.node_id, e.version) for e in derive_build_entries(REPO_ROOT)}
        assert ("manual-trigger", "1.0.0") not in derived
        assert ("s3-copy", "1.0.0") in derived

    def test_emit_has_the_legacy_document_shape(self) -> None:
        doc = emit_build_manifest(REPO_ROOT)
        assert set(doc) == {"nodes"}
        first = doc["nodes"][0]
        assert {"node_id", "version", "runtime", "source_path"} <= set(first)


class TestIdentity:
    def test_directory_and_manifest_identity_agree(self, tmp_path: Path) -> None:
        """G5: a manifest whose node_id/version disagree with its directory is refused."""
        node = tmp_path / "extensions" / "nodes" / "alpha" / "1.0.0"
        (node / "src").mkdir(parents=True)
        (node / "node-manifest.json").write_text(
            json.dumps(
                {"node_id": "beta", "version": "1.0.0", "runtime": "python3.13", "build": {}}
            )
        )
        with pytest.raises(DerivationError, match="G5"):
            derive_build_entries(tmp_path)

    def test_missing_source_path_is_an_error_not_a_skip(self, tmp_path: Path) -> None:
        node = tmp_path / "extensions" / "nodes" / "alpha" / "1.0.0"
        node.mkdir(parents=True)
        (node / "node-manifest.json").write_text(
            json.dumps(
                {
                    "node_id": "alpha",
                    "version": "1.0.0",
                    "runtime": "python3.13",
                    "build": {"source_path": "src"},
                }
            )
        )
        with pytest.raises(DerivationError, match="does not exist"):
            derive_build_entries(tmp_path)


class TestPackaging:
    def test_unknown_packaging_is_refused_not_zipped(self, tmp_path: Path) -> None:
        """The buildspec derives from raw JSON; a typo must not quietly become a zip build."""
        node = tmp_path / "extensions" / "nodes" / "alpha" / "1.0.0"
        (node / "src").mkdir(parents=True)
        (node / "node-manifest.json").write_text(
            json.dumps(
                {
                    "node_id": "alpha",
                    "version": "1.0.0",
                    "runtime": "python3.13",
                    "build": {"packaging": "contianer", "dockerfile": "Dockerfile"},
                }
            )
        )
        with pytest.raises(DerivationError, match="packaging"):
            derive_build_entries(tmp_path)

    def test_source_path_that_leaves_the_version_directory_is_refused(self, tmp_path: Path) -> None:
        outside = tmp_path / "extensions" / "nodes" / "alpha" / "shared-src"
        outside.mkdir(parents=True)
        node = tmp_path / "extensions" / "nodes" / "alpha" / "1.0.0"
        node.mkdir(parents=True)
        (node / "node-manifest.json").write_text(
            json.dumps(
                {
                    "node_id": "alpha",
                    "version": "1.0.0",
                    "runtime": "python3.13",
                    "build": {"source_path": "../shared-src"},
                }
            )
        )
        with pytest.raises(DerivationError, match="leaves the version directory"):
            derive_build_entries(tmp_path)
