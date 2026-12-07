"""Unit tests for domain layer hash computation edge cases.

Tests edge cases for compute_domain_layer_hash() and domain_name_from_layer().
"""

import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent.parent / "build_config"))

from hash_layers import compute_domain_layer_hash, domain_name_from_layer


class TestMissingFiles:
    """Test error handling for missing required files."""

    def test_missing_pyproject_raises_file_not_found(self, tmp_path: Path):
        """Missing pyproject.toml raises FileNotFoundError."""
        layer_dir = tmp_path / "domain-test"
        layer_dir.mkdir()
        # No pyproject.toml created

        domain_src = tmp_path / "backend" / "src" / "test"
        domain_src.mkdir(parents=True)

        lock_path = tmp_path / "uv.lock"
        lock_path.write_text("lock content")

        with pytest.raises(FileNotFoundError, match="pyproject.toml"):
            compute_domain_layer_hash(layer_dir, domain_src, lock_path)

    def test_missing_uv_lock_raises_file_not_found(self, tmp_path: Path):
        """Missing uv.lock raises FileNotFoundError."""
        layer_dir = tmp_path / "domain-test"
        layer_dir.mkdir()
        (layer_dir / "pyproject.toml").write_text("[project]\nname = 'test'")

        domain_src = tmp_path / "backend" / "src" / "test"
        domain_src.mkdir(parents=True)

        lock_path = tmp_path / "uv.lock"
        # No uv.lock created

        with pytest.raises(FileNotFoundError, match="uv.lock"):
            compute_domain_layer_hash(layer_dir, domain_src, lock_path)


class TestPartialDirectoryStructures:
    """Test domains with partial directory structures."""

    def test_domain_only_no_infra(self, tmp_path: Path):
        """Domain with only domain/ dir (no infra/) computes hash successfully."""
        layer_dir = tmp_path / "domain-test"
        layer_dir.mkdir()
        (layer_dir / "pyproject.toml").write_text("[project]\nname = 'test'")

        domain_src = tmp_path / "backend" / "src" / "test"
        domain_dir = domain_src / "domain"
        domain_dir.mkdir(parents=True)
        (domain_dir / "models.py").write_text("class Asset: pass")

        lock_path = tmp_path / "uv.lock"
        lock_path.write_text("lock content")

        h = compute_domain_layer_hash(layer_dir, domain_src, lock_path)

        assert len(h) == 12
        assert all(c in "0123456789abcdef" for c in h)

    def test_infra_only_no_domain(self, tmp_path: Path):
        """Domain with only infra/ dir (no domain/) computes hash successfully."""
        layer_dir = tmp_path / "domain-test"
        layer_dir.mkdir()
        (layer_dir / "pyproject.toml").write_text("[project]\nname = 'test'")

        domain_src = tmp_path / "backend" / "src" / "test"
        infra_dir = domain_src / "infra"
        infra_dir.mkdir(parents=True)
        (infra_dir / "repositories.py").write_text("class Repo: pass")

        lock_path = tmp_path / "uv.lock"
        lock_path.write_text("lock content")

        h = compute_domain_layer_hash(layer_dir, domain_src, lock_path)

        assert len(h) == 12
        assert all(c in "0123456789abcdef" for c in h)

    def test_neither_domain_nor_infra(self, tmp_path: Path):
        """Domain with neither domain/ nor infra/ computes hash from pyproject + lock only."""
        layer_dir = tmp_path / "domain-test"
        layer_dir.mkdir()
        (layer_dir / "pyproject.toml").write_text("[project]\nname = 'test'")

        domain_src = tmp_path / "backend" / "src" / "test"
        domain_src.mkdir(parents=True)

        lock_path = tmp_path / "uv.lock"
        lock_path.write_text("lock content")

        h = compute_domain_layer_hash(layer_dir, domain_src, lock_path)

        assert len(h) == 12
        assert all(c in "0123456789abcdef" for c in h)

    def test_domain_only_differs_from_neither(self, tmp_path: Path):
        """Having domain/ files produces a different hash than having none."""
        pyproject = "[project]\nname = 'test'"
        lock = "lock content"

        # Setup without source dirs
        ld1 = tmp_path / "a" / "domain-test"
        ld1.mkdir(parents=True)
        (ld1 / "pyproject.toml").write_text(pyproject)
        ds1 = tmp_path / "a" / "backend" / "src" / "test"
        ds1.mkdir(parents=True)
        lp1 = tmp_path / "a" / "uv.lock"
        lp1.write_text(lock)

        # Setup with domain/ dir
        ld2 = tmp_path / "b" / "domain-test"
        ld2.mkdir(parents=True)
        (ld2 / "pyproject.toml").write_text(pyproject)
        ds2 = tmp_path / "b" / "backend" / "src" / "test"
        domain_dir = ds2 / "domain"
        domain_dir.mkdir(parents=True)
        (domain_dir / "models.py").write_text("class Asset: pass")
        lp2 = tmp_path / "b" / "uv.lock"
        lp2.write_text(lock)

        h1 = compute_domain_layer_hash(ld1, ds1, lp1)
        h2 = compute_domain_layer_hash(ld2, ds2, lp2)

        assert h1 != h2


class TestDomainNameFromLayerEdgeCases:
    """Test domain_name_from_layer with non-domain names."""

    def test_shared_utilities_raises_value_error(self):
        """shared-utilities is not a domain layer."""
        with pytest.raises(ValueError, match="Not a domain layer"):
            domain_name_from_layer("shared-utilities")

    def test_opensearch_client_raises_value_error(self):
        """opensearch-client is not a domain layer."""
        with pytest.raises(ValueError, match="Not a domain layer"):
            domain_name_from_layer("opensearch-client")

    def test_empty_string_raises_value_error(self):
        """Empty string raises ValueError."""
        with pytest.raises(ValueError, match="Not a domain layer"):
            domain_name_from_layer("")
